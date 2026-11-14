"""切块层（层级①）的 **evidence 组装**（``api/services_ai_evidence.py``，M5 / T5-5、T5-6）。

这是**薄层**，只做四件事：取上下文 → 求子树 → 逐元素取事实 → 挂截图。
它**不**重新实现投影（``view/project.py``）、不重写序列化
（``api/serializers.py``）、不自己建 HTML（``dom_lxml._to_html``）。

★ 为什么不读 ``page.html``（6.8 MB）
====================================
``build_view(mode="interactive")`` 已经把 DOM 投影成「给 AI 看什么」，
再读一遍 6.8 MB 的渲染 HTML 去解析两次没有意义（proposal §6 技术约束）。
元素的**逐条事实**（tag / text / attrs / 兄弟数）取自 lxml 节点本身 ——
那是同一份快照的另一条读法，不是第二套投影。

★ ``build_view`` 在这里的确切用途（T5-5 的验收点）
================================================
1. 视口（``viewport``）：截图换算与 evidence 都靠它；
2. 块级统计（``total_elements`` / ``returned``）：让模型知道「这一屏一共多少元素」，
   而不只是拿到自己那 30 条 —— 「同族元素」提醒要有量级感才有用；
3. 块提示（``hint``）：由块内投影元素的 tag 分布推出来（单一 tag → 该 tag 名，
   混合 → ``mixed``），供模型判断这是列表还是表单。

一次请求**只调一次** ``build_view``（建树/投影各 76 ms，重复调用纯浪费）。
测试直接断言调用次数 == 1（``tests/test_ai_suggest_evidence.py``）。

★ 分区键口径（见 ``docs/vibe/tasks/M5-orchestration.md`` 文首）
=============================================================
本模块产出的 ``block`` 里带 ``archive_key`` 与 ``region_id``，两者由
``services_ai_suggest`` 拼成 ``f"{archive_key}:{region_id}"`` 作为**分区键**。
``region_id`` 不进分区值内部 —— 否则同归档第二个 region 的写会整份覆盖第一个。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from traceview.api import (
    serializers,
    services,
    services_ai_vision,
    services_materialize,
    services_pages,
    services_regions,
    services_shot,
)
from traceview.api.services_ai_contract import AIError
from traceview.model import NotFound, SnapshotRef
from traceview.store import index_db
from traceview.view.dom_lxml import (
    DomTree,
    classify_selector,
    compute_traps,
    describe,
    distinguishing_attrs,
)

#: evidence 的层级标识（与前端 ``level: "region"`` 对齐）。
LEVEL_REGION = "region"

#: ``path`` 里最多保留几级祖先。**展示用**，不是定位用 ——
#: 模型需要的是"这在页面什么位置"（左侧栏 / 列表里），不是完整 26 层链。
MAX_PATH = 6

#: 单元素 ``attrs`` 最多带几个键。``describe`` 已经只给 8 个候选键，这里再夹一道 ——
#: 中文 title 之类的**值**不动（那是唯一区分依据），只限制条数。
MAX_ATTRS = 8

#: 前端候选最多带几条（v3 §5.1：``frontend_candidates`` 每条 ≤500 字符，最多 8 条）。
MAX_CANDIDATES = 8


@dataclass
class Evidence:
    """一轮对话的完整输入（§10.1 的 ``level`` / ``block`` / ``elements`` / ``screenshot``）。

    ``budget`` 记录**元素数量账**：``requested``（前端要几个）、``included``
    （真正进了 evidence 的）、``excluded``（求不到目标节点的，已被如实剔除）。
    只有 ``requested`` 一个数的时候，"丢了几个"这件事看不出来。

    ``excluded`` 单独一个字段（不只是塞进 ``budget``）：编排层要靠它把
    这些 key 记进 ``rejected``，否则响应里的
    ``written + rejected + gave_up + unverified == requested`` 对不上。
    """

    level: str = LEVEL_REGION
    block: dict = field(default_factory=dict)
    elements: list[dict] = field(default_factory=list)
    screenshot: dict | None = None
    budget: dict = field(default_factory=dict)
    viewport: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    #: 求不到目标节点的元素：``[{"key": ..., "reason": "target_not_found"}]``
    excluded: list[dict] = field(default_factory=list)
    #: 图片注入结果（``services_ai_vision.attach`` 的第三返回值），给 provider 用。
    image: dict | None = None

    def as_prompt_input(self) -> dict:
        """给提示词用的形状（不含 ``image`` / ``warnings`` —— 那些不进模型上下文）。"""
        return {
            "level": self.level,
            "block": self.block,
            "screenshot": self.screenshot,
            "elements": self.elements,
        }


# ---------------------------------------------------------------------------
# 上下文：归档 → 快照 ref
# ---------------------------------------------------------------------------


def resolve_archive_context(page_key: str, archive_key: str) -> tuple[SnapshotRef, dict]:
    """归档 → ``(SnapshotRef, manifest)``（T5-9 第 1 步）。

    错误分三类，都带机器码：

    - 归档不存在 / 归档不属于该页面 → ``not_found``（404）
    - manifest 缺 ``source_trace_id`` 等溯源字段 → ``no_source_trace``（409）
    - 溯源字段指向的快照已不存在 → ``no_source_trace``（409）

    ★ 为什么必须校验「归档属于该页面」：``archive_key`` 与 ``page_key`` 都来自
      请求体。两者不对应时若照常跑，就会把 A 页的候选写进 B 页的
      ``ai_suggestions.json`` —— 分区键是 ``archive_key``，写入侧完全不会发现。
    """
    try:
        manifest = services_materialize.read_manifest(archive_key)
    except NotFound as exc:
        raise AIError("not_found", f"归档 {archive_key} 不存在", status=404) from exc

    try:
        owner = services_pages.archive_page_key(manifest)
    except (KeyError, TypeError, ValueError):
        owner = ""
    if owner and owner != page_key:
        raise AIError(
            "not_found",
            f"归档 {archive_key} 属于页面 {owner}，不属于 {page_key}",
            status=404,
        )

    trace_id = manifest.get("source_trace_id")
    frame_id = str(manifest.get("source_frame_id") or "")
    seq = manifest.get("source_seq")
    phase = str(manifest.get("source_phase") or "after")
    bad_trace = (
        not isinstance(trace_id, int)
        or isinstance(trace_id, bool)
        or not frame_id
        or not isinstance(seq, int)
        or isinstance(seq, bool)
    )
    if bad_trace:
        raise AIError(
            "no_source_trace",
            f"归档 {archive_key} 缺少溯源信息（source_trace_id / source_frame_id / "
            "source_seq），无法重建 DOM —— 请重新归档这一屏",
            status=409,
        )
    try:
        ref = services.resolve_ref(
            int(trace_id), [], frame_id, int(seq), None, phase  # type: ignore[arg-type]
        )
    except NotFound as exc:
        raise AIError(
            "no_source_trace",
            f"归档 {archive_key} 指向的快照已不存在"
            f"（trace {trace_id} / {frame_id}#{seq}）：{exc}",
            status=409,
        ) from exc
    return ref, manifest


def read_region(page_key: str, region_id: str) -> dict:
    """取该页面下的一块；不存在 → ``not_found``（404）。

    ★ 块不存在是**请求指错了**（前端拿着过期的 region_id），不是"DOM 上找不到"，
      所以是 404 而不是 409 —— 后者会让人以为是页面结构变了，
      跑去重新标注一个本来还在的块。
    """
    data = services_regions.read_regions(page_key)
    for region in data.get("regions") or []:
        if isinstance(region, dict) and str(region.get("id") or "") == region_id:
            return region
    raise AIError("not_found", f"块 {region_id} 不在页面 {page_key} 上", status=404)


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def build_region_evidence(
    page_key: str,
    archive_key: str,
    region_id: str,
    elements: list[dict],
    *,
    tree: DomTree | None = None,
    targets: dict[str, Any] | None = None,
    region: dict | None = None,
    ref: SnapshotRef | None = None,
    manifest: dict | None = None,
    no_image: bool = False,
) -> Evidence:
    """组装一块的 evidence（T5-5 + T5-6）。

    ``elements`` 是**前端请求里的原始草稿**：``key`` / ``identity_sel`` /
    ``tag`` / ``text`` / ``frontend_candidates``。本函数把它们与真实 DOM 对齐，
    并把前端候选原样带进 evidence（§10.1：``frontend_candidates`` 仅供参考，
    模型可以不同意）。

    调用方可以预置 ``tree`` / ``targets`` / ``ref`` / ``region`` 复用
    （``services_ai_suggest`` 一次请求只建一次树、只求一次目标节点）。
    """
    warnings: list[str] = []

    if ref is None or manifest is None:
        ref, manifest = resolve_archive_context(page_key, archive_key)
    if region is None:
        region = read_region(page_key, region_id)
    region_sel = str(region.get("sel") or "")

    if tree is None:
        tree = tree_for_archive(archive_key)
    region_nodes, block_error = _region_nodes(tree, region_sel)
    if block_error is not None:
        raise block_error

    view_dict = _region_view_dict(ref, manifest)
    viewport = _as_dict(view_dict.get("viewport"))

    # 块根：整块归属判断都相对它做（同时持有引用，保证 lxml 代理存活，
    # 见 _inside 的说明 —— 身份比较要求两个名字指向同一个 Python 对象）。
    region_root = region_nodes[0]
    keep: list[Any] = [region_root]
    if targets is None:
        targets = {}

    per_element: list[dict] = []
    excluded: list[dict] = []
    for raw in elements:
        item = _one_element(raw, tree, targets, region_root, keep)
        if item is None:
            excluded.append(
                {"key": str(raw.get("key") or ""), "reason": "target_not_found"}
            )
            continue
        per_element.append(item)
    if excluded:
        warnings.append(
            f"{len(excluded)} 个元素在当前 DOM 上找不到目标节点"
            "（身份 selector 命中 0 个/多个，或不在该块内），已从本次分析中剔除"
        )

    trap_map = compute_traps(
        tree, {el["key"]: targets[el["key"]] for el in per_element if el["key"] in targets}
    )
    for el in per_element:
        trap = trap_map.get(el["key"])
        if trap:
            # 只在 hits > 1 时出现（compute_traps 已保证）。
            # ``use`` 是 usable_anchors 的完整清单（含 class 兜底），比
            # distinguishing_attrs 多出 82 个真实可用锚点。
            el["trap"] = {
                "kind": trap.get("kind"),
                "naive": trap.get("naive"),
                "hits": trap.get("hits"),
                "use": trap.get("use") or [],
            }

    block = {
        "sel": region_sel,
        "hint": _block_hint(view_dict, region_sel),
        "element_count": len(per_element),
        "name": str(region.get("name") or ""),
        "kind": str(region.get("kind") or ""),
        "archive_key": archive_key,
        "region_id": region_id,
        "viewport": viewport,
    }
    evidence = Evidence(
        level=LEVEL_REGION,
        block=block,
        elements=per_element,
        screenshot=None,
        budget={
            "requested": len(elements),
            "included": len(per_element),
            "excluded": len(excluded),
            "total_elements": _int(view_dict.get("total_elements")),
            "returned": _int(view_dict.get("returned")),
            "traps": len(trap_map),
        },
        viewport=viewport,
        warnings=warnings,
        excluded=excluded,
    )

    # ---- T5-6：截图（失败只记 warning，不影响主流程）----
    _attach_shot(evidence, archive_key, region_id, region, manifest, no_image=no_image)
    return evidence


# ---------------------------------------------------------------------------
# 内部：建树 / 视图 / 子树
# ---------------------------------------------------------------------------


def tree_for_archive(archive_key: str) -> DomTree:
    """归档 → DomTree（**一次**）。失败转成可读的 409。

    ★ 与 ``services_fingerprint.TreeCache`` 同一取数口径
      （``load_html_for_archive``），不另读 ``page.html``。
    """
    from traceview.api import services_fingerprint as sf

    node_array = sf.load_html_for_archive(archive_key)
    if node_array is None:
        raise AIError(
            "no_source_trace",
            f"归档 {archive_key} 的 DOM 读不出来（快照缺失或损坏）",
            status=409,
        )
    try:
        return DomTree.from_node_array(node_array)
    except (ValueError, TypeError) as exc:
        raise AIError(
            "no_source_trace",
            f"归档 {archive_key} 的 DOM 无法建树：{exc}",
            status=409,
        ) from exc


def _region_nodes(tree: DomTree, region_sel: str) -> tuple[list[Any], AIError | None]:
    """块的 ``sel`` 在 DOM 上求子树。0 命中 / 多命中 / 语法不支持都是 409。

    ★ ``classify_selector`` 返回 ``None`` 表示**语法不支持**（不是 0 命中）。
      两者都归 ``region_not_found`` 但 detail 必须分开写 —— 前者要人重标块，
      后者可能只是页面变了。
    """
    if not region_sel.strip():
        return [], AIError("region_not_found", "该块没有 sel，无法定位它的范围", status=409)
    kind, hits = classify_selector(tree, region_sel)
    if kind == "invalid" or hits is None:
        return [], AIError(
            "region_not_found",
            "块的 sel 不是合法的 CSS/XPath（可能含 Playwright 链语法 '>>'）："
            f"{region_sel}",
            status=409,
        )
    if not hits:
        return [], AIError(
            "region_not_found",
            f"块的 sel 在当前 DOM 上命中 0 个元素：{region_sel}",
            status=409,
        )
    if len(hits) > 1:
        return [], AIError(
            "region_ambiguous",
            f"块的 sel 命中 {len(hits)} 个元素（应唯一）：{region_sel}",
            status=409,
        )
    return list(hits), None


def _region_view_dict(ref: SnapshotRef, manifest: dict) -> dict:
    """调一次 ``build_view`` + ``view_to_dict``（**唯一**的视图来源）。

    ``trace_id`` 从 manifest 取：``SnapshotRef`` 不带它（ref 是"帧内位置"）。
    ``frames`` 传真实帧列表，让 ``include_children`` 的 iframe 合并能照常工作
    （块在 iframe 里时，元素统计不该凭空少一截）。
    """
    trace_id = _int(manifest.get("source_trace_id"))
    try:
        frames = index_db.list_frames(trace_id) if trace_id else []
    except Exception:  # noqa: BLE001 —— 列帧失败不该让 evidence 组装失败
        frames = []
    view = services.build_view(
        trace_id=trace_id,
        ref=ref,
        frames=frames,
        action=None,
        mode="interactive",
        include_children=True,
    )
    return serializers.view_to_dict(view)


def _block_hint(view_dict: dict, region_sel: str) -> str:
    """块提示：块内投影元素若同 tag → 该 tag；混合 → ``mixed``；无 → ``unknown``。

    ★ 用 ``sel`` 做前缀判断是**近似**（两套 selector 算法不同），所以这里只是
      「给模型一个量级感」的提示，不参与任何校验。判断不出来就 ``unknown``，
      不猜。
    """
    elements = view_dict.get("elements")
    if not isinstance(elements, list) or not elements:
        return "unknown"
    tags: set[str] = set()
    matched = 0
    for el in elements:
        if not isinstance(el, dict):
            continue
        sel = str(el.get("sel") or "")
        if region_sel and not sel.startswith(region_sel):
            continue
        matched += 1
        tag = str(el.get("tag") or "")
        if tag:
            tags.add(tag)
    if not matched:
        return "unknown"
    if len(tags) == 1:
        return next(iter(tags))
    return "mixed"


def _inside(node: Any, root: Any) -> bool:
    """``node`` 是否在 ``root`` 这棵子树内（沿祖先链上溯，与块根做**身份**比较）。

    这就是任务书说的「用 path 前缀过滤块内元素」：DOM 里"在子树内"等价于
    "祖先链包含子树根"。比字符串前缀比较可靠 —— 两套 selector 算法产出的
    ``sel`` 字符串本来就不相等（v3 §5.1 明写）。

    ★ 必须是「从 node 往上找 root」而不是「node 的祖先集合与 root 的祖先集合
      有交集」：后者看起来等价，实际会把**整页**判成块内 —— 因为 ``root`` 的
      祖先集合里有 ``body`` / ``html``，而它们在每个元素的祖先链上都有。
      这个错误的表现是"块外元素一条都没被剔除"，很安静。

    ★ 用 ``is`` 比较：``root`` 由调用方持有引用（``keep``），lxml 的代理在存活
      期间是同一个 Python 对象，所以身份比较成立 —— 这与 ``dom_lxml`` 里
      ``hits[0] is target`` 是同一条依据。
    """
    if node is None or root is None:
        return False
    current = node
    while current is not None:
        if current is root:
            return True
        current = current.getparent()
    return False


# ---------------------------------------------------------------------------
# 内部：逐元素
# ---------------------------------------------------------------------------


def _one_element(
    raw: dict,
    tree: DomTree,
    targets: dict[str, Any],
    region_root: Any,
    keep: list[Any],
) -> dict | None:
    """一条前端草稿 → 一条 evidence 元素；求不到目标节点返回 ``None``。

    ★ ``targets`` 是**副作用**参数：把解析到的 lxml 节点登记进去，
      供 ``check_selectors`` 与最终语义判定复用（身份比较必须用同一棵树，
      见 ``dom_lxml`` 模块头）。同一个 key 已在别处解析过就复用那份。

    ``identity_sel`` 命中 **0 个或多个** 都返回 ``None``（被如实剔除）：
    命中多个时无法判断哪一个是"目标"，猜一个会让后续所有校验都建立在错的
    基准上 —— 而错基准产出的 `hit` 比 `unverified` 危险得多。
    """
    key = str(raw.get("key") or "").strip()
    if not key:
        return None
    identity = str(raw.get("identity_sel") or "").strip()

    target = targets.get(key)
    if target is None and identity:
        _kind, hits = classify_selector(tree, identity)
        if hits and len(hits) == 1:
            target = hits[0]
            targets[key] = target
    if target is None:
        return None
    if not _inside(target, region_root):
        # 目标节点不在这一块里：前端草稿与块对不上，如实剔除（不静默塞进去）。
        return None
    keep.append(target)

    described = describe([target])[0]
    attrs = dict(list((described.get("attrs") or {}).items())[:MAX_ATTRS])
    siblings = 0
    parent = target.getparent()
    if parent is not None:
        tag = str(getattr(target, "tag", "") or "")
        siblings = sum(1 for child in parent if str(child.tag) == tag)

    item: dict = {
        "key": key,
        "identity_sel": identity,
        "tag": str(getattr(target, "tag", "") or ""),
        "text": str(described.get("text") or raw.get("text") or ""),
        "attrs": attrs,
        "path": _display_path(target),
        "siblings_same_tag": siblings,
    }
    # 前端已算好的候选：原样带进去（模型可不同意，§10.1）
    candidates = raw.get("frontend_candidates")
    if isinstance(candidates, list) and candidates:
        item["frontend_candidates"] = candidates[:MAX_CANDIDATES]
    # 能唯一命中的锚点（属性名），对模型是最直接的提示
    anchors = distinguishing_attrs(tree, target)
    if anchors:
        item["use"] = anchors
    return item


def _display_path(node: Any) -> list[str]:
    """从根到父的**展示用**短链（``div.main-wrapper`` / ``#page-left``）。

    ★ 这不是 ``project`` 的 ``path``（那个是身份 selector 的一部分，由投影层
      产出）。这里只给模型"这在页面什么位置"的语感，取法与 id/class 首 token
      一致，**不参与任何校验**。所以两者即使看起来不同也无害 —— 把它们混用
      才是错的：身份在 ``identity_sel``，这里只是上下文。
    """
    chain: list[str] = []
    current = node.getparent() if node is not None else None
    while current is not None and len(chain) < MAX_PATH:
        tag = str(getattr(current, "tag", "") or "")
        if not tag or not isinstance(tag, str) or tag.startswith(("#", "{")):
            # 注释 / 处理指令 / lxml 的函数节点：跳过但不中断
            current = current.getparent()
            continue
        ident = current.get("id")
        classes = [c for c in str(current.get("class") or "").split() if c]
        if ident:
            label = f"#{ident}"
        elif classes:
            label = f"{tag}.{classes[0]}"
        else:
            label = tag
        chain.append(label)
        current = current.getparent()
    chain.reverse()
    return chain


# ---------------------------------------------------------------------------
# T5-6：截图（复用 services_shot + services_ai_vision）
# ---------------------------------------------------------------------------


def _attach_shot(
    evidence: Evidence,
    archive_key: str,
    region_id: str,
    region: dict,
    manifest: dict,
    *,
    no_image: bool,
) -> None:
    """取块截图并注入 evidence（T5-6）。

    三条降级路径，**都不让分析失败**（§7.7）：

    - ``no_image=True`` → 直接跳过，记一条 warning 说明是**调用方要求的**；
    - 渲染器不可用 / 该块没有几何 → ``services_shot.render`` 返回 ``png=None``
      + 可执行原因，记一条 warning 然后继续；
    - 图片处理失败 → ``attach`` 自己记 warning 并退回 L0。

    ★ ``frame_source=static_source(shot)``：块截图的图**不是**从 screencast 来的，
      是重渲染的。``services_ai_vision`` 与本层通过 ``frame_source`` 解耦，
      不传就默认走 screencast（那会对块级分析取错图）。

    ★ ``force_level="L2"``（整屏缩放）：块级分析要的是"这一块在页面上的样子"，
      而 L1 的 400×300 是围绕**某次点击**裁的，块级没有那个点。
    """
    if no_image:
        evidence.warnings.append("no_image=true：本次未请求块截图")
        return

    box = region_box(region, archive_key)
    if box is None:
        evidence.warnings.append(
            "该块在这一份归档上没有几何（box），本次未附图 —— 请重新圈一次这块"
        )
        return

    try:
        shot = services_shot.render(archive_key, region_id, box, manifest)
    except Exception as exc:  # noqa: BLE001 —— 渲染是增值能力，任何异常都降级
        evidence.warnings.append(
            f"块截图渲染异常，本次未附图：{type(exc).__name__}: {exc}"
        )
        return

    png = shot.get("png")
    if not png:
        reason = str(shot.get("detail") or shot.get("reason") or "未知原因")
        evidence.warnings.append(f"块截图不可用（{reason}），本次未附图")
        return

    frame = {
        "data": png,
        "width": int(shot.get("width") or 0),
        "height": int(shot.get("height") or 0),
        "total_frames": 1,
    }
    view, warns, image = services_ai_vision.attach(
        None,
        _as_attach_input(evidence),
        force_level="L2",
        frame_source=services_ai_vision.static_source(frame),
    )
    evidence.warnings.extend(warns)
    shot_meta = _as_dict(view.get("shot"))
    if shot_meta or image is not None:
        evidence.screenshot = {**shot_meta, "attached": image is not None}
    evidence.image = image


def _as_attach_input(evidence: Evidence) -> dict:
    """``attach`` 要的 evidence dict：只要 ``viewport`` / ``target`` / ``unknown``。

    ★ 不做 ``dataclasses.asdict``：那会把逐元素 attrs 也深拷一遍（300 条 × 8 个
      属性），而 ``attach`` 只用上面三个键。``target`` 给一个明确的"未收敛"，
      避免 ``decide()`` 走 ``evidence_closed`` 分支把图关掉 —— 块级分析里
      "目标元素"这个概念不存在，缺省空 dict 会被当成"没找到目标"。
    """
    return {
        "viewport": evidence.viewport,
        "target": {"found": False, "reason": "no_selector"},
        "unknown": [],
    }


def region_box(region: dict, archive_key: str) -> dict | None:
    """该块在这份归档上的框（``regions/{page}/boxes[archive_key]``）。

    ``services_regions`` 存的是 ``{x,y,w,h,viewport,scroll}``，而
    ``services_shot.render`` 要 ``box`` + 读 ``box.scroll`` —— 形状天然对得上。
    """
    boxes = region.get("boxes")
    if not isinstance(boxes, dict):
        return None
    box = boxes.get(archive_key)
    if not isinstance(box, dict):
        return None
    if not all(isinstance(box.get(k), int) for k in ("x", "y", "w", "h")):
        return None
    return box


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


__all__ = [
    "LEVEL_REGION",
    "MAX_ATTRS",
    "MAX_CANDIDATES",
    "MAX_PATH",
    "Evidence",
    "build_region_evidence",
    "read_region",
    "region_box",
    "resolve_archive_context",
    "tree_for_archive",
]
