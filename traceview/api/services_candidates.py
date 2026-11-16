"""定位候选的**取数 + 复算**服务（``ensure_candidates``）。

分工
====

``view/candidates.py`` 只做纯计算（给一个 ``DomNode`` 算候选）；
``api/services_candidates_store.py`` 只做落盘；
本模块负责**取数**：从 ``archive_key`` 找到那份快照的 DOM 树、按身份 selector
求到元素、算候选、必要时写回。

有磁盘就读，没有就复算
======================

「有磁盘就读」比"每次都算"重要得多：

- 前端上报的候选来自**真实浏览器**（当时那一屏、那一个元素），而复算是在
  服务端用**归档 HTML 重渲染**出来的树上算的。两者在多数情况下相同，但一旦不同
  （资源缺失、脚本没跑、DOM 序列化有损），**上报的那份才是真的** —— 它记录了
  "人当时看到的是什么"。
- 复算一次要建 2500 节点的树（实测 ~70ms）+ 逐元素算候选。一页 75 条标注
  就是几秒，而 `get_locator_candidates` 会被反复调用。

★ 所以顺序是"读 → 没有就复算 → 写回"，而不是"总是复算"或"总是读"。

元素求不到时该 selector 不出现
==============================

**绝不造候选**（``docs/dom-regions.md`` §6.4.2 明文禁止）。元素在冻结视图里求不到
就有三种可能：它是别的快照的元素、归档 HTML 坏了、或者选择器本身就是坏的。
三种情况都**没有**"可以推出的候选"——造一条假的会换来一个恒亮的绿勾。

所以 :func:`compute_partition` 对求不到的元素**直接跳过**，返回的
``by_selector`` 里根本没有那个键。读侧（路由 / MCP）据此如实报"这个元素没有
候选"，而不是报一个空数组（空数组的含义是"算过，一条都没有"）。

为什么复算要按**已保存的标注**挑元素
====================================

候选的键是身份 selector。复算时"有哪些 selector 值得算"只能从两个来源来：

1. ``locators.json`` 里已保存的标注（``selector`` 就是身份 selector）；
2. 前端上报时带的那批（但那正是"没有磁盘数据"时要补的东西）。

所以复算以 ``locators.json`` 为准，**只读**它。这也是复算兜底能成立的前提：
"人保存过的每一条定位，都能拿到它的候选"，而保存这个动作正是写入
``locators.json`` 的那个动作。
"""
from __future__ import annotations

import logging

from traceview.store import layout
from traceview.view import candidates as view_candidates
from traceview.view import dom_match

from traceview.api import (
    services_candidates_store as store,
    services_fingerprint,
    services_locators,
)

log = logging.getLogger(__name__)


def _tree(archive_key: str, cache: services_fingerprint.TreeCache | None):
    """该归档的节点表；拿不到返回 ``None``。

    ★ 复用 ``services_fingerprint.TreeCache`` 而不是自己读一遍：
      ``load_html_for_archive`` 里那套"归档 → trace → frame → seq → node-array"
      的解析链只该有一份（它同时被指纹与存活检测用）。本模块若各读一份，
      "页面上看到的元素"和"候选描述的元素"就可能来自不同快照版本。

    ★ 只取 ``nodes``（公开方法），**不碰** ``cache._raw``：那是它的私有缓存，
      而且 ``DomNode.raw`` 已经带着同一个 node-array 引用 —— 需要它时从
      ``nodes[0].raw`` 拿，比伸手去掏别人的缓存可靠。
    """
    tree = cache or services_fingerprint.TreeCache()
    return tree.nodes(archive_key)


def _resolve(
    nodes: list[dom_match.DomNode], selector: str
) -> dom_match.DomNode | None:
    """按**身份 selector** 在节点表上求元素。

    ★ 必须用 ``match_dom_css_all(..., nodes=nodes)`` 并**自己取第一个**，不能用
      ``match_dom_css``：后者内部会 ``build_nodes(html)`` **重新建一套 DomNode**，
      而 ``view/candidates`` 的唯一性验证是按 ``id(node)`` 比对的 —— 一个不属于
      这棵树的节点永远比不中，结果是**每个元素都算出零条候选**。
      实测踩到：``compute_partition`` 恒返回空分区，而同样的 DOM 直接调
      ``candidates_of`` 有三条候选 —— 那种偏差不会报任何错，只表现为
      "这一页没有候选"。

    ★ 用 ``match_dom_css_all`` 而不是 ``view/candidates`` 里那个只为"生成器产出的
      文法"写的小求值器：身份 selector 是 ``stableSelector()`` 的产物，可以含
      ``>> nth=N`` 与选择器组，也可能被旧数据带到 Playwright 语法。用能力更全的
      那个才不会把"求不了"误报成"元素不在了"。

    ★ 不求唯一：身份 selector 的定义就是"唯一命中"，但历史数据里可能有
      ``nth`` 语法或重名 id。命中多个时取**第一个**（与前端
      ``queryInDocumentTree`` 的 ``nodes[0]`` 一致）。
    ★ 任何解析异常都当"求不到"：这是外部数据（``locators.json`` 可能来自
      别的版本），一个怪选择器让整个复算抛异常等于这一页再也取不到候选。
    """
    if not selector or not nodes:
        return None
    try:
        hits = dom_match.match_dom_css_all(selector, nodes[0].raw, nodes=nodes)
    except Exception:  # noqa: BLE001 —— 外部数据，任何解析异常都当"求不到"
        return None
    return hits[0] if hits else None


def compute_partition(page_key: str, archive_key: str) -> dict:
    """在该归档的冻结视图上复算候选，返回一个**归档分区**（不落盘）。

    对 ``locators.json`` 里每一条标注的 ``selector``（身份 selector）求元素，
    **求到才算**；算出来一条候选都没有的元素也不出现在结果里。

    ★ 为什么"一条候选都没有"也不出现：空数组与"没有这个键"在读侧必须能区分
      —— 前者是"算过、确实没有"（那需要人能看见"这个元素没候选"这个结论），
      后者是"没有算"（读侧会去触发复算）。混成一个会让每次读都重新复算一遍。
      但注意：**算过且为空**在复算里也是"没有这个键"，因为复算只处理
      ``locators.json`` 里的元素，而读侧对"磁盘里有分区"就该停止复算 ——
      这个区分由分区是否存在承担，不由单个元素承担。
    """
    locators = services_locators.read_locators(page_key)["locators"]
    nodes = _tree(archive_key, None)
    elements: list[dict] = []
    if nodes:
        for loc in locators:
            selector = str(loc.get("selector") or "")
            if not selector:
                continue
            target = _resolve(nodes, selector)
            if target is None:
                # ★ 元素求不到 → 该 selector **不出现**。绝不造候选。
                continue
            found = view_candidates.candidates_of(nodes, target)
            if not found:
                continue
            elements.append(
                {
                    "selector": selector,
                    "tag": target.tag,
                    "text": view_candidates.text_of(target),
                    "candidates": found,
                }
            )
    return store.clean_partition(page_key, archive_key, "recompute", elements)


def ensure_candidates(page_key: str, archive_key: str) -> dict:
    """读候选；磁盘没有就复算并写回。返回 ``{"partition", "source"}``。

    ``source`` 取值：

    - ``"cached"``：磁盘上有这个归档的分区（可能是前端上报的，也可能是上次复算的）；
    - ``"recompute"``：这次现算的（刚写回磁盘）。

    ★ 为什么返回值里要带 ``source``：MCP 工具的响应必须能让调用方知道"这批候选
      是哪来的"。上报的那份代表"人当时看到的",复算的那份代表"服务端现在算的",
      两者不一致时调用方要能自己判断该信哪个 —— 而不是我们悄悄选一个。

    ★ ``archive_key`` 为空时**不猜**"最新归档"：候选是"这一屏上这个元素的写法"，
      换一屏就是另一组。猜一个会让调用方拿到一批与自己问的快照无关的候选，
      而且看起来完全正常。路由层负责把"留空"翻译成一个明确的 key。
    """
    part = store.read_partition(page_key, archive_key)
    if part is not None:
        return {"partition": part, "source": "cached"}

    computed = compute_partition(page_key, archive_key)
    # ★ 写回就算"这个归档算过了"，即使是空分区 —— 否则每次读都会重算一遍
    #   （一页 75 条标注 ≈ 几秒），而"这个归档里的元素都不在这一屏"是稳定结论。
    store.write_partition(page_key, archive_key, computed)
    return {"partition": computed, "source": "recompute"}


def page_archive_keys(page_key: str) -> list[str]:
    """这一页名下的归档 key，**按 manifest 的创建时间升序**。

    只给路由层把"``archive_key`` 留空"翻译成明确 key 用。顺序决定"留空时取哪
    一份"（取最后一个 = 最新）。

    ★ 不能用 ``manifest["page_key"]`` 过滤：``services_materialize.list_archives``
      返回的 manifest **没有这个键**（它是 ``_commit`` 之后由
      ``services_pages.archive_page_key(manifest)`` 现算出来的）。按一个不存在的
      字段过滤的结果是**恒为空** —— 而那会让"留空取最新归档"永远报
      ``no_archive``，看起来像"这一页没有归档"，而归档明明在。
      、所以在这里用同一个函数重算 page_key，判据只有一份。
    """
    from traceview.api import services_materialize, services_pages

    out: list[str] = []
    for item in services_materialize.list_archives():
        if services_pages.archive_page_key(item) != page_key:
            continue
        key = str(item.get("archive_key") or "")
        if key:
            out.append(key)
    return out


def view_available(archive_key: str) -> bool:
    """这份归档有没有冻结视图（没有就**复算不了**）。

    ★ 路由层要能**先说清楚**为什么没有候选：``view.json.gz`` 缺失是"归档不完整"，
      而不是"这个元素没候选"。两种情况在响应里必须分开
      （与 ``get_page`` 的 ``dom.available/why`` 同一口径）。
    """
    return layout.archive_view_json(archive_key).is_file()


__all__ = [
    "compute_partition",
    "ensure_candidates",
    "page_archive_keys",
    "view_available",
]
