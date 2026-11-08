"""磁盘路径计算的唯一来源。

**没有其它模块可以自己拼路径**——所有目录/文件名都在这里定义，
这样"数据放在哪"只有一处需要改。
"""
from __future__ import annotations

from pathlib import Path

from traceview.settings import get_settings


def root() -> Path:
    return get_settings().data_root


def ensure_root() -> Path:
    r = root()
    (r / "raw").mkdir(parents=True, exist_ok=True)
    (r / "traces").mkdir(parents=True, exist_ok=True)
    return r


def index_db() -> Path:
    return root() / "index.db"


def raw_zip(trace_key: str) -> Path:
    """原始 zip 是**唯一权威源**：所有派生数据都能从它重建。"""
    return root() / "raw" / f"{trace_key}.zip"


def trace_dir(trace_key: str) -> Path:
    return root() / "traces" / trace_key


def partial_dir(trace_key: str) -> Path:
    """导入进行中的临时目录。全部写完 + DB 提交后才 rename 成正式目录。"""
    return root() / "traces" / f"{trace_key}.partial"


def meta_json(trace_key: str) -> Path:
    return trace_dir(trace_key) / "meta.json"


def frames_dir(trace_key: str) -> Path:
    return trace_dir(trace_key) / "frames"


def frames_jsonl(trace_key: str, frame_id: str) -> Path:
    """小快照（< 64KB）存在这里，按字节偏移随机读（实测 0.27–12ms）。"""
    return frames_dir(trace_key) / f"{_safe(frame_id)}.jsonl"


def big_snapshot_gz(trace_key: str, frame_id: str, seq: int) -> Path:
    """大快照（>= 64KB）单独 gzip。

    依据：实测 ab005b51 的 trace.trace 是 106MB（15 个 ~7MB 全量树快照，
    无 delta），未压缩落盘 = zip 的 6.43x；gzip 后 2.00x（压缩率 5.4x）。
    代价是单次读取 +30ms，可接受。
    """
    return frames_dir(trace_key) / _safe(frame_id) / f"{seq}.json.gz"


def _safe(frame_id: str) -> str:
    """frame_id 形如 ``frame@d04e5b5a...``，``@`` 在部分文件系统上不可靠。"""
    return frame_id.replace("@", "__").replace("/", "_")


def render_cache_json(trace_key: str) -> Path:
    """渲染用的 URL→sha1 索引 + CSS 包缓存。

    渲染一屏要扫 394 行 ``trace.network``（13ms）并读最多 40 个 CSS。
    这两个产物与具体快照无关、与 trace 同生命周期，所以单独缓存成一个
    文件，trace 删除时随目录一起消失。
    """
    return trace_dir(trace_key) / "render_index.json"
