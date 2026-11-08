"""三层 target 解析 —— 回答"这一步操作点的是哪个元素"。

此前完全没有这个能力：AI 拿到 272 个元素后，只能自己把 ``actions.selector``
与元素清单做字符串比对，而两者格式从来不同（实测精确匹配率 ≈ 0）。

三层按成本递增、覆盖率递减排列（实测 123 个 action）：

| 层 | 依据 | 覆盖率 | 成本 |
|---|---|---:|---|
| L1 | 快照自带的 ``__playwright_target__`` | **22%** | 零（投影时已落位） |
| L2 | CSS / ``>`` 链 / nth / text= | **11%** | 低 |
| L3 | XPath | 12% | **不做**，诚实返回 unsupported |
| — | 无 selector | 54.5% | — |
"""
from __future__ import annotations

import re

from traceview.model import Element, TargetResult
from traceview.view.dom_match import match_dom_css

#: ``>>`` 链里的控制段（``internal:control=enter-frame`` 等）。
#: 实测：46 个 XPath 形态里 **24 个剥掉这些段后是普通 CSS/文本**，
#: 所以"不支持 XPath"的实际影响只有 12% 而不是 25%。
_INTERNAL_RE = re.compile(r"^internal:")

_NTH_SUFFIX_RE = re.compile(r"^nth=(\d+)$")
_XPATH_RE = re.compile(r"^(?:xpath=)?\s*(?:\(?\s*)?/")
_TEXT_PREFIX_RE = re.compile(r"^text=(.*)$", re.S)
_HAS_TEXT_RE = re.compile(r"^([a-zA-Z][\w-]*)?:has-text\(\s*[\"'](.*)[\"']\s*\)$", re.S)
_TEXT_IS_RE = re.compile(r"^([a-zA-Z][\w-]*)?:text-is\(\s*[\"'](.*)[\"']\s*\)$", re.S)
_TEXT_PLAIN_RE = re.compile(r"^([a-zA-Z][\w-]*)?:text\(\s*[\"'](.*)[\"']\s*\)$", re.S)
#: tag 可选：``#create-file`` / ``.btn`` 这类纯 id/class 选择器实测很常见
#: ``tag`` 与 ``#id/.cls/[attr]`` 两段**各自可选**，但不能同时为空。
_SIMPLE_SUM_RE = re.compile(r"^([a-zA-Z][\w-]*)?((?:[.#][\w-]+|\[[^\]]+\])+)$")
_ATTR_PART_RE = re.compile(r"\[([\w-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]")


def resolve(
    action: dict | None,
    elements: list[Element],
    html: object = None,
) -> TargetResult:
    """为 action 找出目标元素在 ``elements`` 中的下标。

    只做**本快照内**的解析。跨快照（after 视图里没有、但 input 视图里有）
    由 ``/context`` 单独处理，见 :func:`resolve_cross_snapshot`。

    ★ 必须递归进 ``children``：iframe 内的元素挂在容器元素的子列表里，
    只在顶层列表里找会漏掉**全部** iframe 目标 —— 实测 trace1 的
    ``click >> enter-frame >> text=导入文件`` 子帧里 ``i=19`` 明明带
    target 标记，旧实现却回答 ``xpath_unsupported``（"没找到"伪装成
    "解析不了"，调用方会去换一种提问方式，永远问不到答案）。

    ``html`` 是**已展开**的快照 DOM 树（``expand.expand()`` 的产物）。
    传入时启用 L2b：在真实 DOM 结构上求值 CSS 选择器作为最后的兜底。
    不传（默认）时行为与旧版完全一致 —— 所有既有调用方与测试不受影响。
    """
    if not elements:
        return TargetResult(found=False, reason="not_found")

    flat = flatten(elements)

    # L1：投影阶段已标好
    for elem in flat:
        if elem.target:
            return TargetResult(
                found=True, layer="after_target", element_index=elem.i,
                tag=elem.tag, text=elem.text,
            )

    selector = str((action or {}).get("selector") or "").strip()
    if not selector:
        return TargetResult(found=False, reason="no_selector")

    cleaned = strip_internal(selector)
    if not cleaned:
        return TargetResult(found=False, reason="no_selector")

    if _XPATH_RE.match(cleaned):
        return TargetResult(found=False, reason="xpath_unsupported")

    # L2：在投影后的元素清单上做 CSS 子集匹配
    hit = match_css(cleaned, flat)
    if hit is not None:
        return TargetResult(
            found=True, layer="css", element_index=hit.i,
            tag=hit.tag, text=hit.text,
        )

    # L2b：在真实 DOM 结构上求值。
    #
    # 为什么需要它：投影只保留"可交互元素 + iframe 容器"，而真实 trace 里
    # 大量点击落在纯展示节点上（`<span>快速开始</span>`、无 id 的 `<div>`）。
    # 这类元素**根本不在 elements[] 里**，L2 永远找不到 —— 于是出现
    # "前端红框画得出来（浏览器在真实 DOM 求值），AI 却说 not_found"的
    # 相反答案。同一份数据给出两个结论，比单纯慢更糟。
    #
    # 实测（6 个真实 trace、L1 未命中且有非 XPath selector 的 19 条）：
    # L2 命中 6（32%）→ L2b 补上 9 条 → 15（79%）；现有命中被否掉 0 条。
    #
    # 三条边界（都是实测踩出来的）：
    # - selector 含 ``internal:control=enter-frame`` → 目标在子帧，主帧
    #   DOM 里必然找不到，整体回退（交给 L1 / 现有跨帧逻辑，不伪造答案）；
    # - XPath 已在上面判过并 return，这里不会遇到；
    # - 纯文本语法（text=/:has-text/...）浏览器能求值、我们的 DOM 求值器
    #   不能，交给现有的 L2（它在 L2b 之前跑）处理，不重复实现。
    if html is not None and "internal:control=enter-frame" not in selector:
        dom_hit = match_dom_css(cleaned, html)
        if dom_hit is not None:
            return TargetResult(
                found=True,
                layer="css_dom",
                element_index=None,     # 真实 DOM 节点不在 elements[]，无 i 可给
                tag=dom_hit.tag,
                text=dom_hit.text,
                sel=cleaned,            # 原 selector 即浏览器可直接求值的 locator
            )

    return TargetResult(found=False, reason="not_found")


def flatten(elements: list[Element]) -> list[Element]:
    """展开 iframe 嵌套，按 ``i`` 升序返回。

    跨帧合并时已把子帧下标平移到主帧空间（见 ``frames.renumber``），
    所以这里的 ``i`` 全局唯一，调用方可以放心用下标反查。
    """
    out: list[Element] = []
    stack = list(reversed(elements))
    while stack:
        e = stack.pop()
        out.append(e)
        if e.children:
            stack.extend(reversed(e.children))
    out.sort(key=lambda x: x.i)
    return out


def resolve_cross_snapshot(
    action: dict | None,
    after_result: TargetResult,
    input_elements: list[Element],
) -> TargetResult:
    """``/context`` 专用：after 未命中时，到 input 视图里再找一次。

    ★ 刻意**不**把 input 视图里的元素映射回 after 视图的 ``i``：
    两棵展开树之间没有稳定同一性（DOM 结构可能已经变了），
    假装能映射就是给出错误答案。这里只如实报告"在 input 视图里找到了哪个"。
    """
    if after_result.found:
        return after_result
    for elem in input_elements:
        if elem.target:
            return TargetResult(
                found=False,
                reason=after_result.reason or "not_found",
                input_view={
                    "layer": "input_target",
                    "element_index": elem.i,
                    "tag": elem.tag,
                    "text": elem.text,
                    "sel": elem.sel,
                },
            )
    return after_result


def strip_internal(selector: str) -> str:
    """剥掉 ``>>`` 链里的 ``internal:*`` 段与帧切换段。

    例：``xpath=//div/iframe >> internal:control=enter-frame >> a[title="x"]``
      → ``a[title="x"]``
    """
    parts = [p.strip() for p in selector.split(">>")]
    kept = [p for p in parts if p and not _INTERNAL_RE.match(p)]
    if not kept:
        return ""
    # 末尾若是 nth=N，单独保留（match_css 会消费它）——但先取最后一个非 nth 段
    return " >> ".join(kept)


def match_css(selector: str, elements: list[Element]) -> Element | None:
    """按 CSS 子集匹配元素；不支持则返回 None。

    支持：``#id`` / ``.cls`` / ``tag`` / ``[attr=val]`` / 多类拼接 /
    ``:nth-of-type(n)`` / 末尾 ``>> nth=N`` / ``text=`` / ``:has-text()`` / ``:text-is()``
    / **逗号分隔的选择器组**（逐个尝试）/ **后代链（空格分隔，靠 parent_i 上溯）**。
    **不支持**：``+``/``~`` 兄弟选择器、完整 XPath。
    """
    chain = [p.strip() for p in selector.split(">>") if p.strip()]
    nth_index: int | None = None
    if chain and _NTH_SUFFIX_RE.match(chain[-1]):
        nth_index = int(_NTH_SUFFIX_RE.match(chain[-1]).group(1))
        chain = chain[:-1]
    if not chain:
        return None

    target_sel = chain[-1]

    # 逗号分隔的选择器组：逐个尝试，返回首个命中的
    for part in _split_selector_group(target_sel):
        hit = _match_one(part, elements, nth_index)
        if hit is not None:
            return hit
    return None


def _split_selector_group(selector: str) -> list[str]:
    """按顶层逗号切分选择器组（忽略属性值/伪类里的逗号）。"""
    if "," not in selector:
        return [selector]
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    quote = ""
    for ch in selector:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            continue
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return [p for p in parts if p] or [selector]


def _match_one(selector: str, elements: list[Element], nth_index: int | None) -> Element | None:
    # 文本语法
    text_hit = _match_text(selector, elements)
    if text_hit:
        return text_hit

    # 后代链（空格分隔，靠 parent_i 上溯）
    steps = [s for s in selector.split() if s]
    if len(steps) > 1:
        return _match_descendant_chain(steps, elements, nth_index)

    parsed = _parse_simple(selector)
    if parsed is None:
        return None
    tag, ids, classes, attrs, nth_of_type = parsed

    candidates = [
        e for e in elements
        if _elem_matches(e, tag, ids, classes, attrs, nth_of_type)
    ]
    if not candidates:
        return None
    if nth_index is not None:
        return candidates[nth_index] if nth_index < len(candidates) else None
    return candidates[0]


def _match_descendant_chain(
    steps: list[str], elements: list[Element], nth_index: int | None
) -> Element | None:
    """``.wrap .inner input`` → 从末段（最具体）出发，校验祖先路径。

    ★ 用 ``Element.path``（根到父的 selector 段），不能用 ``parent_i`` 上溯：
    ``parent_i`` 只连"交互元素的父"，而 ``#wrap`` 这类容器往往不是交互元素，
    沿着它会直接断链（实测这条 bug 让 ``#wrap input[name=q]`` 匹配失败）。

    祖先校验放宽为"子序列匹配"：CSS 后代选择器只要求祖先存在且顺序正确，
    不要求相邻。
    """
    last = _parse_simple(steps[-1])
    if last is None:
        return None

    candidates = [
        e for e in elements
        if _elem_matches(e, last[0], last[1], last[2], last[3], last[4])
    ]
    if not candidates:
        return None
    if len(steps) == 1:
        if nth_index is not None:
            return candidates[nth_index] if nth_index < len(candidates) else None
        return candidates[0]

    ancestors = steps[:-1]
    matched = [e for e in candidates if _path_satisfies(e.path, ancestors)]
    if not matched:
        return None
    if nth_index is not None:
        return matched[nth_index] if nth_index < len(matched) else None
    return matched[0]


def _path_satisfies(path: tuple[str, ...], ancestors: list[str]) -> bool:
    """祖先段是否按顺序出现在 path 里（子序列匹配）。"""
    if not path:
        return False
    idx = 0
    for seg in path:
        want = ancestors[idx]
        if _seg_matches(want, seg):
            idx += 1
            if idx == len(ancestors):
                return True
    return False


def _seg_matches(want: str, have: str) -> bool:
    """单个 selector 段是否等价（宽松：want 的每个约束 have 都满足）。"""
    parsed = _parse_simple(want)
    if parsed is None:
        return False
    tag, ids, classes, attrs, _ = parsed
    if tag and tag != "*" and not have.lower().startswith(tag):
        return False
    for i in ids:
        if f"#{i}" not in have:
            return False
    for c in classes:
        if f".{c}" not in have:
            return False
    for key in attrs:
        if f"{key}=" not in have:
            return False
    return True


def _match_text(selector: str, elements: list[Element]) -> Element | None:
    m = _TEXT_PREFIX_RE.match(selector)
    if m:
        needle = m.group(1).strip().strip("\"'")
        return _first_by_text(elements, needle, exact=False)
    for regex, exact in ((_HAS_TEXT_RE, False), (_TEXT_IS_RE, True), (_TEXT_PLAIN_RE, False)):
        m = regex.match(selector)
        if m:
            tag = (m.group(1) or "").lower()
            return _first_by_text(elements, m.group(2), exact=exact, tag=tag)
    return None


def _first_by_text(
    elements: list[Element], needle: str, *, exact: bool, tag: str = ""
) -> Element | None:
    needle_norm = _norm(needle)
    for elem in elements:
        if tag and elem.tag != tag:
            continue
        text = _norm(elem.text)
        if (text == needle_norm) if exact else (needle_norm and needle_norm in text):
            return elem
    return None


def _norm(value: str) -> str:
    return " ".join((value or "").split()).strip()


def _parse_simple(
    selector: str,
) -> tuple[str, list[str], list[str], dict[str, str], int | None] | None:
    """解析 ``tag#id.cls[attr=val]:nth-of-type(n)`` 形态。"""
    nth_of_type: int | None = None
    m = re.search(r":nth-of-type\((\d+)\)", selector)
    if m:
        nth_of_type = int(m.group(1)) - 1          # CSS 是 1-based
        selector = selector[: m.start()] + selector[m.end():]

    base = _SIMPLE_SUM_RE.match(selector)
    if not base:
        return None
    tag = (base.group(1) or "").lower()
    rest = base.group(2) or ""

    ids: list[str] = []
    classes: list[str] = []
    attrs: dict[str, str] = {}

    for part in re.finditer(r"([.#])([\w-]+)", rest):
        (ids if part.group(1) == "#" else classes).append(part.group(2))
    for part in _ATTR_PART_RE.finditer(rest):
        if part.group(2) is not None:
            attrs[part.group(1)] = part.group(2)
    return tag, ids, classes, attrs, nth_of_type


def _elem_matches(
    elem: Element,
    tag: str,
    ids: list[str],
    classes: list[str],
    attrs: dict[str, str],
    nth_of_type: int | None,
) -> bool:
    if tag and tag != "*" and elem.tag != tag:
        return False
    eattrs = elem.attrs or {}
    for want in ids:
        if eattrs.get("id") != want:
            return False
    if classes:
        have = set(str(eattrs.get("class") or "").split())
        if not set(classes) <= have:
            return False
    for key, want in attrs.items():
        if str(eattrs.get(key) or "") != want:
            return False
    if nth_of_type is not None and elem.nth != nth_of_type:
        return False
    return True


def reason_of(selector: str) -> str:
    """给调用方一个可读的原因（无 selector / 不支持 / 找不到）。"""
    selector = (selector or "").strip()
    if not selector:
        return "no_selector"
    cleaned = strip_internal(selector)
    if not cleaned:
        return "no_selector"
    if _XPATH_RE.match(cleaned):
        return "xpath_unsupported"
    return "not_found"


__all__ = [
    "resolve", "resolve_cross_snapshot", "strip_internal", "match_css",
    "reason_of", "flatten",
]
