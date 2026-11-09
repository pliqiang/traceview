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


def archives_root() -> Path:
    """DOM 页面归档的根目录。

    ★ 刻意**不在** ``traces/`` 之下：归档是"完全物化"的独立副本，
    删 trace 时 ``delete_files`` 会整目录 rmtree ``traces/{key}``，
    放进那里就等于把归档一起删了 —— 那正好否定了归档存在的理由。
    """
    return root() / "archives"


def archive_dir(archive_key: str) -> Path:
    return archives_root() / archive_key


def archive_partial_dir(archive_key: str) -> Path:
    """归档写入中的临时目录（与 ``traces/{key}.partial`` 同一手法）。"""
    return archives_root() / f"{archive_key}.partial"


def archive_html(archive_key: str) -> Path:
    return archive_dir(archive_key) / "page.html"


def archive_view_json(archive_key: str) -> Path:
    """冻结的视图（``serializers.view_to_dict`` 的形状，gzip）。

    存**与 ``/view`` 完全相同的契约**而不是自造一份 elements.json：
    归档一旦脱离源文件，"当时元素是什么样"就只能靠这份冻结数据回答，
    而它必须能被现有的前端 ``View`` 类型直接消费，否则就是第二套契约。
    """
    return archive_dir(archive_key) / "view.json.gz"


def archive_manifest(archive_key: str) -> Path:
    return archive_dir(archive_key) / "manifest.json"


def archive_regions(archive_key: str) -> Path:
    """人工标注的区域（可变元数据；与 page.html 同目录，删归档一起走）。"""
    return archive_dir(archive_key) / "regions.json"


def archive_locators(archive_key: str) -> Path:
    """从区域里采集到的定位（元素标识的地基）。

    与 ``regions.json`` 同目录、同生命周期：它们都是"归档之后的编辑"，
    删归档就该一起消失；而物化产物（page.html / view）是不可变的另一回事。
    """
    return archive_dir(archive_key) / "locators.json"


def archive_resources_dir(archive_key: str) -> Path:
    return archive_dir(archive_key) / "resources"


def archive_resource(archive_key: str, sha1: str) -> Path:
    return archive_resources_dir(archive_key) / sha1


def render_cache_json(trace_key: str) -> Path:
    """渲染用的 URL→sha1 索引 + CSS 包缓存。

    渲染一屏要扫 394 行 ``trace.network``（13ms）并读最多 40 个 CSS。
    这两个产物与具体快照无关、与 trace 同生命周期，所以单独缓存成一个
    文件，trace 删除时随目录一起消失。
    """
    return trace_dir(trace_key) / "render_index.json"
