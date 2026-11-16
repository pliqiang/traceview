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
    (r / "pages").mkdir(parents=True, exist_ok=True)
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


def archive_legacy_regions(archive_key: str) -> Path:
    """**旧版**归档级区域（``regions/1``）：只读，等迁移。

    ★ 名字带 ``legacy`` 是刻意的：新代码不该再写这个文件。区域已经改成
    URL 级（见 :func:`page_regions`），这里留着只是为了迁移与回滚。
    """
    return archive_dir(archive_key) / "regions.json"


def archive_legacy_locators(archive_key: str) -> Path:
    """**旧版**归档级定位（``locators/1``）：只读，等迁移。"""
    return archive_dir(archive_key) / "locators.json"


def archive_shots_dir(archive_key: str) -> Path:
    """切块截图的磁盘缓存。

    放在 ``archives/{key}/`` 之下而不是 ``pages/`` 之下，因为它**依赖归档的
    像素**：同一个块在不同归档里的截图不同，而且归档一删截图就该跟着消失。
    历史版本清不掉也就是几 KB，比一个跨目录的清扫器便宜得多。
    """
    return archive_dir(archive_key) / "shots"


def archive_shot(archive_key: str, filename: str) -> Path:
    return archive_shots_dir(archive_key) / filename


# ---------------------------------------------------------------------------
# URL 级页面（区域与元素标注挂在这里，不挂归档）
# ---------------------------------------------------------------------------


def pages_root() -> Path:
    return root() / "pages"


def page_dir(page_key: str) -> Path:
    return pages_root() / page_key


def page_meta(page_key: str) -> Path:
    """页面身份（host + 归一化路径）+ 计数。

    ★ host **存在这里**但**不出现在任何响应里**：分组需要它，展示不需要。
    """
    return page_dir(page_key) / "page.json"


def page_regions(page_key: str) -> Path:
    """URL 级区域：块只存一份，几何按归档分记（``regions/2``）。"""
    return page_dir(page_key) / "regions.json"


def page_locators(page_key: str) -> Path:
    """URL 级元素标注（``locators/2``）。"""
    return page_dir(page_key) / "locators.json"


def page_suggestions(page_key: str) -> Path:
    """AI 定位候选的**非正式层**（``ai-suggestions/1``）。

    与同目录另外两份文件的分工：

    - ``page_locators``（``locators.json``）是**正式保存**的定位：人点保存才写，
      是"这个元素怎么找"的权威答案；
    - 本函数指向的 ``ai_suggestions.json`` 是 AI 的**待审候选**：模型跑完就落盘，
      用户尚未认可，因此**必须独立成文件**。上一版把 AI 候选塞进正式数据里，
      结果"未审"和"已存"两套状态互相污染，整层被推翻重做；
    - 曾有过 ``page_proposals``（``proposals/1`` 审批状态机），已随提案层移除；
      AI 候选现在只以本文件为准，不再有第二份状态。

    ★ 这三个文件**并存**而不是合并：读 ``locators.json`` 的路径不该看见
      未审候选，反之亦然。所以本函数返回的是一个**独立文件**，任何写入
      都不得顺手改 ``locators.json``。
    """
    return page_dir(page_key) / "ai_suggestions.json"


#: 候选文件的**文件名**（唯一事实源）。
#:
#: ★ 为什么要单独暴露这个名字：删归档时要"扫全部页面找候选文件"，而
#:   ``page_key`` 是 ``host/path_pattern`` 形态（**含** ``/``），
#:   ``pages/console.example.com/_v_list__id/candidates.json`` 是两层目录 ——
#:   按目录层级去猜 page_key 会得到主机名，然后一条都删不掉而函数"正常返回"。
#:   所以那条路径按**文件名**递归找；把字面量写两次就会有一处忘改。
PAGE_CANDIDATES_NAME = "candidates.json"


def page_candidates(page_key: str) -> Path:
    """定位候选的**非正式层**（``locator-candidates/1``）。

    与同目录另外三份文件的分工：

    - ``page_locators``（``locators.json``）是**正式保存**的定位：人点保存才写，
      是"这个元素怎么找"的权威答案；
    - ``page_suggestions``（``ai_suggestions.json``）是**模型**给的待审候选；
    - 本函数指向的 ``candidates.json`` 是**前端生成器**给的一批候选
      （``locatorCandidates()`` 的产物）：采集那一刻就算好了、人还没挑选，
      所以同样属于"非正式"。

    ★ 为什么独立成一个文件、而不是塞进 ``regions.json``
    ====================================================
    ``regions.json`` 的写路径是**整体替换**（``PUT /regions`` 一次写完整份
    ``regions[]``，见 ``services_regions.save_regions``）。把候选挂在块或元素
    下面，任何一次"改块名 + 保存"都会整份覆盖，候选跟着一起消失 —— 而那次
    保存跟候选毫无关系。独立文件才可能与正式层各写各的。

    ★ 也不能塞进 ``locators.json``：那是另一个阶段的事（改它的形状要动存储
      契约 + 向后兼容 + 后端测试，见 ``docs/locator-strategy-review.md`` §7）。
      本层刻意对 ``locators.json`` **只读不写**。

    ★ 为什么不像 ``ai_suggestions.json`` 那样按 ``archive_key:region_id`` 细分：
      候选是**元素级**的（一个元素的几种独立写法），它描述的是"这个元素怎么找"，
      与"属于哪一块"无关；而且生成时手上就有元素，按块细分只会引入一个
      聚合问题（同一元素在两个块里被各算一次）。分区粒度到归档为止。
    """
    return page_dir(page_key) / PAGE_CANDIDATES_NAME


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
