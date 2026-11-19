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

from traceview.api import services_candidates_store as store
from traceview.api import services_fingerprint
from traceview.store import layout
from traceview.view import candidates as view_candidates
from traceview.view import dom_match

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
    """按 selector 在节点表上求元素。

    ★ 用 ``view_candidates.evaluate_on(nodes, selector)``（本仓库自己的求值器，
      在**已建好的节点表**上工作），不用 ``dom_match.match_dom_css``：
      后者内部 ``build_nodes(html)`` **每次重建一套 DomNode**，而
      ``view/candidates`` 的唯一性验证按 ``id(node)`` 比对 —— 一个不属于这棵树的
      节点永远比不中，结果是**每个元素都算出零条候选**。实测踩到：
      ``compute_partition`` 恒返回空分区，而同样的 DOM 直接调 ``candidates_of``
      有三条候选，且不报任何错。对 193 个元素各重建一次 2500 节点的表也是纯浪费。

    ★ 也不求唯一：视图 ``sel`` 已带 ``>> nth=N`` 消歧；没有 ``nth`` 时取第一个
      （与前端 ``queryInDocumentTree`` 的 ``nodes[0]`` 一致）。
    ★ 任何解析异常都当"求不到"：这是外部数据，一个怪选择器让整个复算抛异常，
      等于这一页再也取不到候选。
    """
    if not selector or not nodes:
        return None
    try:
        hits = view_candidates.evaluate_on(nodes, selector)
    except Exception:
        return None
    return hits[0] if hits else None


def compute_partition(page_key: str, archive_key: str) -> dict:
    """在该归档的冻结视图上复算候选，返回一个**归档分区**（不落盘）。

    覆盖范围 = **冻结视图里的页面元素**（``view.json.gz`` 的 ``elements[]`` 摊平），
    不是 ``locators.json`` 里的已保存标注。

    ★ 为什么是"页面元素"而不是"已保存定位"（这是本模块最要紧的一条判断）
    ====================================================================
    用户的原话是「返回给 MCP 的**页面元素**和定位是否默认附加采集后的候选定位」。
    问的是**页面元素**。而 ``get_page(include_dom="elements")`` 返回的正是冻结
    视图摊平后的元素（实测真实归档 193 个），其中**绝大多数没有** ``locators.json``
    条目 —— 实测 6 个真实页面全是 0 条标注（数据重建后人工标注丢了），
    按"只算已保存定位"复算，``by_selector`` **必然恒为空**，
    功能在任何真实数据上都是死的。

    退一步说，即使有人标满 100 条，"另外 93 个元素拿不到候选"依然成立；
    而"候选"的本意就是「这个元素有哪几种独立写法」，与「人有没有把它存成定位」
    毫无关系。把两者绑在一起，等于要求"先保存才能看见候选" —— 顺序正好反了：
    人正是**看着候选**才决定要不要保存。

    ★ 身份键用视图的 ``sel``（不是 ``stableSelector()``）
    ====================================================
    两个理由：

    1. 它就是 ``get_page`` / ``get_view`` 里调用方已经看得到的那个字符串 ——
       "拿 ``elements[].sel`` 去问候选"必须能配上，否则 MCP 上无法把两者关联；
    2. 它是冻结视图的一部分（随快照一起落盘），所以复算结果对同一份归档**稳定**。

    代价：视图 ``sel`` 与前端采集用的 ``stableSelector()`` 是两套写法（前者可能
    带 ``>> nth=N``）。**这两套键并存是刻意的**：前端上报的分区用
    ``stableSelector()`` 的键（那样才能与 ``locators.json`` 的 ``selector`` 配上，
    见 ``services_candidates_store`` 模块头），复算的分区用视图 ``sel``。
    读侧（MCP / HTTP）两种键都如实返回，调用方按自己手上有哪种键来查。

    ★ 性能：193 个元素 × 每元素几毫秒。**必须**全程复用同一个
      ``view_candidates.Document``（tag 索引 + class 缓存 + 求值记忆化）：
      逐元素各建一个上下文时实测真实归档（2513 节点）要 **32 秒**，
      而复用后约 1.7 秒 —— 差的 20 倍全是重复劳动（同一个节点的 class 被切了
      1200 万次、同一条候选被验了两次）。
    """
    nodes = _tree(archive_key, None)
    elements: list[dict] = []
    if not nodes:
        return store.clean_partition(page_key, archive_key, "recompute", elements)
    doc = view_candidates.Document(nodes)
    for sel, target in iter_view_elements(archive_key, nodes):
        found = view_candidates.candidates_of(nodes, target, doc)
        if not found:
            continue
        elements.append(
            {
                "selector": sel,
                "tag": target.tag,
                "text": view_candidates.text_of(target),
                "candidates": found,
            }
        )
    return store.clean_partition(page_key, archive_key, "recompute", elements)


def iter_view_elements(
    archive_key: str, nodes: list[dom_match.DomNode] | None = None
) -> list[tuple[str, dom_match.DomNode]]:
    """冻结视图里的 ``(sel, 节点)`` 对，**只含能求到节点的那些**。

    ``sel`` 空 / 求不到 → 该元素不出现（**绝不造候选**，与
    ``docs/dom-regions.md`` §6.4.2 同一条规矩）。

    ★ 单独抽出来是为了让读侧（MCP 的 ``selectors`` 过滤、诊断脚本）用**同一套**
      口径判断"这个视图元素对应哪棵树上的节点"，而不是各自重写一遍解析。
    """
    view = _read_view(archive_key)
    if not view or not nodes:
        return []
    out: list[tuple[str, dom_match.DomNode]] = []
    seen: set[str] = set()
    for item in _flatten(view.get("elements") or []):
        if not isinstance(item, dict):
            continue
        sel = item.get("sel")
        if not isinstance(sel, str) or not sel or sel in seen:
            continue
        seen.add(sel)
        target = _resolve(nodes, sel)
        if target is None:
            continue
        out.append((sel, target))
    return out


def _flatten(elements: list) -> list:
    """把视图的元素树摊平成文档序（与 ``routes_pages._flatten`` 同一口径）。"""
    out: list = []
    stack = list(reversed(elements))
    while stack:
        item = stack.pop()
        if not isinstance(item, dict):
            continue
        out.append(item)
        stack.extend(reversed(item.get("children") or []))
    return out


def _read_view(archive_key: str) -> dict | None:
    """读冻结视图（``view.json.gz``）；读不到返回 ``None``。

    ★ 与 ``routes_pages._dom_info`` 用同一份数据、同一套容错（坏 gzip / 坏 JSON
      → ``None``，让调用方说"没有视图"而不是 500）。
    """
    import gzip
    import json

    path = layout.archive_view_json(archive_key)
    if not path.is_file():
        return None
    try:
        data = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError, gzip.BadGzipFile):
        return None
    return data if isinstance(data, dict) else None


def ensure_candidates(page_key: str, archive_key: str) -> dict:
    """读候选；磁盘没有就复算并写回。返回 ``{"partition", "source", "bad_partition"}``。

    ``source`` 取值：

    - ``"cached"``：磁盘上有这个归档的分区（可能是前端上报的，也可能是上次复算的）；
    - ``"recompute"``：这次现算的（刚写回磁盘）。

    ``bad_partition`` 为真表示**磁盘上那份结构是坏的**（``by_selector`` 不是对象，
    或某条 ``candidates`` 不是数组），``partition`` 是**降级后**的可用子集。
    读侧据此报 ``why=bad_partition``，而不是让坏结构一路走到 500。

    ★ 为什么返回值里要带 ``source``：MCP 工具的响应必须能让调用方知道"这批候选
      是哪来的"。上报的那份代表"人当时看到的",复算的那份代表"服务端现在算的",
      两者不一致时调用方要能自己判断该信哪个 —— 而不是我们悄悄选一个。

    ★ 坏分区**不触发复算**（只在**没有**分区时才复算）：复算会覆盖掉那份数据，
      而"覆盖坏文件"与"覆盖好文件"在用户看来是同一种不可逆操作。宁可降级读，
      让人看见 ``why=bad_partition`` 之后自己决定（重新上报会正常覆盖）。

    ★ ``archive_key`` 为空时**不猜**"最新归档"：候选是"这一屏上这个元素的写法"，
      换一屏就是另一组。猜一个会让调用方拿到一批与自己问的快照无关的候选，
      而且看起来完全正常。路由层负责把"留空"翻译成一个明确的 key。

    ★ 并发：**双重检查 + per-archive 复算锁**（这是实测修过的缺陷）
    ===============================================================
    原实现是"读缓存 → 没有就算 → 写回"，**计算过程无锁**。6 个线程同时读同一
    未缓存归档时，6 个都发现缓存为空，于是**各算一遍**：单次 1.86 秒 × 6 线程
    互相争抢 GIL → 实测总耗时 **11.2 秒**（`write_partition` 里的 `page_lock`
    只保护写入，不保护计算 —— 这就是 cache stampede）。

    现在的顺序：

    1. **快路径**：先不加锁读一次缓存。命中就直接返回（绝大多数调用走这条，
       零额外开销，也不会有锁竞争）。
    2. **慢路径**：取 ``compute_lock(page_key, archive_key)``，然后**再读一次**
       缓存（双重检查）。若已经被别的线程填好 → 直接返回 ``source="cached"``。
    3. 仍然没有才真算，算完写回。

    ★ 第 2 步的"再读一次"是**整个修复的关键**，不是冗余：只在锁外读一次的话，
      等锁的 N-1 个线程依次拿到锁后仍然各自计算（它们手里的判断来自进锁**之前**），
      于是从"同时算"变成"排队算"—— 单次耗时不变、总耗时也不变，而更糟
      （本来能并行等待，现在串行占着 CPU）。

    ★ 锁粒度是 ``(page_key, archive_key)`` 而不是整页：复算一份 193 元素的归档
      要 1.9 秒，同页其它归档的读取不该被它阻塞（见 ``locks.compute_lock``）。
    """
    cached = _read_cached(page_key, archive_key)
    if cached is not None:
        return cached

    # ★ 慢路径：只有真需要算的线程才付锁的代价
    from traceview.api import locks

    with locks.compute_lock(page_key, archive_key):
        # ★ 双重检查：等锁期间别人可能已经算完并写回了。没有这一次重读，
        #   这里就会变成"排队各算一遍"（见 docstring 最后一段）。
        cached = _read_cached(page_key, archive_key)
        if cached is not None:
            return cached

        computed = compute_partition(page_key, archive_key)
        # ★ 写回就算"这个归档算过了"，即使是空分区 —— 否则每次读都会重算一遍
        #   （一页 75 条标注 ≈ 几秒），而"这个归档里的元素都不在这一屏"是稳定结论。
        store.write_partition(page_key, archive_key, computed)
        return {"partition": computed, "source": "recompute", "bad_partition": False}


def _read_cached(page_key: str, archive_key: str) -> dict | None:
    """读磁盘上那份分区并归一；没有 → ``None``。

    ★ 抽出来是为了让"快路径"和"双重检查"用**同一段判据**。两处各写一遍
      必然出现"快路径认为是缓存命中、锁内却认为没有"这类分歧 —— 那种分歧
      只会在并发下暴露，而且表现为"锁没生效"，极难查。
    """
    raw = store.read_candidates(page_key)["by_archive"].get(archive_key)
    if raw is None:
        return None
    usable = store.partition_is_usable(raw)
    part = store.normalize_partition(raw)
    return {
        "partition": part or {"generated_at": "", "source": "", "by_selector": {}},
        "source": "cached",
        # 只有"分区在、但结构坏了"才算 bad；分区是 dict 且 by_selector 是
        # dict 时即便某几条被丢弃也不算（那是局部降级，不是整体结构错）
        "bad_partition": not usable,
    }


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
