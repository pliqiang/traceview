"""读取层：按 ``(frame_id, seq)`` 随机读快照。

两条路径，按 ``storage_kind`` 分支：

- ``"line"`` → ``seek(byte_offset)`` + ``readline``     实测 0.27–12ms
- ``"gzip"`` → ``gzip.decompress(整文件)``               实测 +30ms

**不缓存**：缓存由 ``store.cache`` 管，这里只做纯 IO。
"""
from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path

from traceview.model import ParseError, SnapshotRef
from traceview.store import layout


def read_snapshot(trace_key: str, ref: SnapshotRef) -> dict:
    """按 ref 读出一条快照 dict。"""
    if ref.storage_kind == "gzip":
        path = layout.big_snapshot_gz(trace_key, ref.frame_id, ref.seq)
        if not path.is_file():
            raise ParseError(f"大快照文件缺失: {path.name}")
        raw = gzip.decompress(path.read_bytes())
        return json.loads(raw)

    path = layout.frames_jsonl(trace_key, ref.frame_id)
    if not path.is_file():
        raise ParseError(f"帧文件缺失: {path.name}")
    with path.open("rb") as fh:
        fh.seek(ref.byte_offset)
        line = fh.readline()
    if len(line) > ref.byte_len:
        line = line[: ref.byte_len]
    try:
        return json.loads(line)
    except json.JSONDecodeError as e:      # 索引与文件不一致 = 数据损坏，不静默
        raise ParseError(f"快照行损坏 {ref.frame_id}#{ref.seq}: {e}") from e


def read_frame(trace_key: str, refs: list[SnapshotRef]) -> list[dict]:
    """按 seq 顺序读出整帧的快照列表（展开 delta 需要整帧上下文）。

    混合存储时（部分小、部分大）按 seq 逐条走对应分支。
    小快照集中时用一次顺序读，避免 N 次 seek。
    """
    if not refs:
        return []

    ordered = sorted(refs, key=lambda r: r.seq)
    line_refs = [r for r in ordered if r.storage_kind == "line"]
    by_seq: dict[int, dict] = {}

    if line_refs:
        path = layout.frames_jsonl(trace_key, ordered[0].frame_id)
        by_offset = {r.byte_offset: r for r in line_refs}
        if path.is_file():
            with path.open("rb") as fh:
                for ref in line_refs:
                    fh.seek(ref.byte_offset)
                    line = fh.readline()
                    try:
                        by_seq[ref.seq] = json.loads(line)
                    except json.JSONDecodeError as e:
                        raise ParseError(
                            f"快照行损坏 {ref.frame_id}#{ref.seq}: {e}"
                        ) from e

    for ref in ordered:
        if ref.storage_kind == "gzip":
            by_seq[ref.seq] = read_snapshot(trace_key, ref)

    return [by_seq[r.seq] for r in ordered if r.seq in by_seq]


# ---------------------------------------------------------------------------
# raw zip 直读
# ---------------------------------------------------------------------------


def open_raw_zip(trace_key: str) -> zipfile.ZipFile:
    path = layout.raw_zip(trace_key)
    if not path.is_file():
        raise ParseError(f"原始 zip 缺失: {trace_key[:12]}")
    return zipfile.ZipFile(path)


__all__ = ["read_snapshot", "read_frame", "open_raw_zip"]
