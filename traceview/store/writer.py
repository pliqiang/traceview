"""落盘：原子写 + 分层存储 + 幂等。

**原子性的实现只有两件事**：
1. 全部写入 ``{trace_key}.partial/``，目录用 ``mkdir(exist_ok=False)`` 独占创建
   （失败即"另一个导入正在进行"，返回 409）；
2. 写完 + DB 事务提交后，``os.rename`` 到正式目录（同目录 rename 是原子的）。

**提交点 = DB 事务提交**。崩溃后残留的 ``.partial`` 目录若没有对应 DB 行，
视为垃圾，下次导入同 key 时直接清掉重写。
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
from pathlib import Path

from traceview.model import AlreadyImporting, ParseError, ParseResult, SnapshotRef
from traceview.settings import get_settings
from traceview.store import db, index_db, layout

PARSER_VERSION = "traceview/1"


def write_trace(result: ParseResult, original_name: str) -> dict:
    """把解析结果落盘并写索引，返回 trace 概要（含 trace_id）。

    调用方负责先确认幂等（见 :func:`is_complete`）。
    """
    trace_key = result.trace_key
    final_dir = layout.trace_dir(trace_key)
    partial = layout.partial_dir(trace_key)
    layout.ensure_root()

    # 崩溃残留：无 DB 行的 partial 目录是垃圾
    if partial.exists():
        existing = index_db.get_trace_by_key(trace_key)
        if existing is not None:
            raise AlreadyImporting(f"trace {trace_key[:12]} 正在导入或已完成")
        shutil.rmtree(partial, ignore_errors=True)

    try:
        partial.mkdir(parents=True, exist_ok=False)
    except FileExistsError as e:
        raise AlreadyImporting(f"trace {trace_key[:12]} 正在导入") from e

    try:
        frames_dir = partial / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        refs = _write_frames(trace_key, result, frames_dir)
        _write_meta(partial, result)

        status = "ready"
        conn = db.connect()
        trace_id = index_db.insert_trace(
            trace_key=trace_key,
            original_name=original_name,
            status=status,
            action_count=len(result.actions),
            snapshot_count=len(refs),
            warning_count=len(result.warnings),
            frame_count=len(result.frames),
            parser_version=PARSER_VERSION,
            conn=conn,
        )
        with conn:                     # 单事务：全部索引行一次提交（= 提交点）
            # ★ 先清子行——让"重复写同一个 trace"成为**真幂等**。
            # 不清的话，insert_* 的 ON CONFLICT 只会更新少数几列，
            # 新解析出的 point / page_url 会被**静默丢弃**。实测这条
            # 正是"修好解析器但存量 trace 没变"的根因。
            index_db.delete_trace_children(trace_id, conn=conn)
            index_db.insert_actions(trace_id, result.actions, conn=conn)
            index_db.insert_snapshots(trace_id, refs, conn=conn)
            index_db.insert_events(trace_id, result.events, conn=conn)
            index_db.insert_frames(trace_id, result.frames, conn=conn)
        # 正式目录已存在（重导入）→ 先清再 rename（rename 到已存在目录会失败）
        if final_dir.exists():
            shutil.rmtree(final_dir, ignore_errors=True)
        os.rename(partial, final_dir)
        return index_db.get_trace(trace_id)
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise


def is_complete(trace_key: str) -> bool:
    """同 key 幂等判定：meta.json 存在 **且** DB 有行。

    两者缺一都视为不完整——只有 meta 没有 DB 行是崩溃残留，
    只有 DB 行没有目录则文件已经丢了，都需要重写。
    """
    return layout.meta_json(trace_key).is_file() and index_db.get_trace_by_key(trace_key) is not None


def _write_frames(trace_key: str, result: ParseResult, frames_dir: Path) -> list[SnapshotRef]:
    """按大小分流写帧，返回带真实偏移的 SnapshotRef 列表。

    - 单行 < 64KB → ``frames/{frame_id}.jsonl``，记 ``(byte_offset, byte_len)``
      （实测随机读 0.27–12ms）
    - 单行 >= 64KB → ``frames/{frame_id}/{seq}.json.gz``
      （实测 ab005b51 未压缩是 zip 的 6.43x，gzip 后 2.00x）
    """
    threshold = get_settings().big_snapshot_threshold
    ref_index: dict[tuple[str, int], SnapshotRef] = {
        (r.frame_id, r.seq): r for r in result.snapshots
    }
    out: list[SnapshotRef] = []

    for frame_id, snaps in result.frame_snapshots.items():
        safe = layout._safe(frame_id)  # noqa: SLF001 - 同包内复用命名规则
        jsonl_path = frames_dir / f"{safe}.jsonl"
        big_dir = frames_dir / safe
        offset = 0
        with jsonl_path.open("wb") as fh:
            for seq, snap in enumerate(snaps):
                line = json.dumps(snap, ensure_ascii=False).encode()
                base = ref_index.get((frame_id, seq))
                if base is None:
                    continue
                if len(line) >= threshold:
                    big_dir.mkdir(parents=True, exist_ok=True)
                    gz_path = big_dir / f"{seq}.json.gz"
                    gz_path.write_bytes(gzip.compress(line, 6))
                    out.append(
                        SnapshotRef(
                            frame_id=frame_id, seq=seq, phase=base.phase,
                            call_id=base.call_id, is_main_frame=base.is_main_frame,
                            storage_kind="gzip", byte_offset=0, byte_len=len(line),
                            captured_at=base.captured_at,
                        )
                    )
                else:
                    fh.write(line + b"\n")
                    out.append(
                        SnapshotRef(
                            frame_id=frame_id, seq=seq, phase=base.phase,
                            call_id=base.call_id, is_main_frame=base.is_main_frame,
                            storage_kind="line", byte_offset=offset,
                            byte_len=len(line), captured_at=base.captured_at,
                        )
                    )
                    offset += len(line) + 1
    out.sort(key=lambda r: (r.frame_id, r.seq))
    return out


def _write_meta(partial: Path, result: ParseResult) -> None:
    meta = {
        "trace_key": result.trace_key,
        "parser_version": PARSER_VERSION,
        "action_count": len(result.actions),
        "snapshot_count": len(result.snapshots),
        "frame_count": len(result.frames),
        "event_count": len(result.events),
        "warnings": result.warnings,
    }
    (partial / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def read_meta(trace_key: str) -> dict:
    p = layout.meta_json(trace_key)
    if not p.is_file():
        raise ParseError(f"trace {trace_key[:12]} 的 meta.json 不存在")
    return json.loads(p.read_text(encoding="utf-8"))


def delete_files(trace_key: str) -> None:
    """删除某 trace 的全部磁盘数据（正式目录 + raw zip）。"""
    shutil.rmtree(layout.trace_dir(trace_key), ignore_errors=True)
    shutil.rmtree(layout.partial_dir(trace_key), ignore_errors=True)
    layout.raw_zip(trace_key).unlink(missing_ok=True)


__all__ = ["PARSER_VERSION", "write_trace", "is_complete", "read_meta", "delete_files"]
