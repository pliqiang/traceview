"""在**真实 DOM 树**上求值 CSS 选择器 —— target 的 L2b 兜底。

为什么需要单独一层
====================

``view/project.py`` 的投影只保留「可交互元素 + iframe 容器」，而真实 trace 里
大量点击落在纯展示节点上（``<span>快速开始</span>``、无 id 的 ``<div>``）。
这些节点**根本不在** ``elements[]`` 里，所以 ``view/target.py`` 的 L2 永远
找不到它们 —— 表现为「前端红框画得出来（浏览器在真实 DOM 求值），AI 却说
not_found」。同一份数据给出两个相反答案，比单纯慢更糟。

实测（6 个真实 trace、L1 未命中且有非 XPath selector 的 19 条）：
L2 命中 6（32%），本模块补上 9 条 → 15（79%），现有命中被否掉 0 条。

为什么不复用 ``Element``
========================

``Element.nth`` 是「最近**交互**父 + tag」下的序号（0-based），
``Element.parent_i`` 指向最近**交互**祖先 —— 两者都不是 CSS 需要的
「真实 DOM 父 / 同父同 tag 兄弟序」。直接拿它们算 ``>`` 与
``:nth-of-type`` 会静默指错节点，所以这里从 ``frame-snapshot.html``
重建一份轻量节点表，用完即弃（不进 View、不序列化、不缓存）。

刻意**不**支持的：XPath、``text=`` / ``:has-text()`` 等 Playwright 专有
语法、兄弟选择器 ``+ ~``。这些要么由 ``target.py`` 的上游分支处理，
要么诚实返回「没找到」，不能编一个近似答案。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: 单个 selector 段：tag 可选，后跟任意个 #id / .cls / [attr]。
#: 与 ``target._SIMPLE_SUM_RE`` 的区别是第二段用 ``*``（允许 0 个）——
#: 实测真实 selector 里 ``div`` / ``span`` / ``a`` 这类**裸 tag** 极常见，
#: 旧正则要求「至少一段 .#[]」，会让它们的 L2 匹配全部失效。
_SIMPLE = re.compile(r"^([a-zA-Z][\w-]*)?((?:[.#][\w-]+|\[[^\]]+\])*)$")
_ATTR = re.compile(r"\[([\w-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]")
_NTH_TYPE = re.compile(r":nth-of-type\((\d+)\)")
_NTH_SUFFIX = re.compile(r"^nth=(\d+)$")

#: 浏览器能直接求值、但本模块求不了的 Playwright 文本语法。
#: L2 已在 L2b 之前尝试过；这里再挡一次，避免拿一段 CSS 前缀去误命中。
_TEXT_SYNTAX = re.compile(r"text=|:has-text\(|:text-is\(|:text\(|internal:", re.I)

#: DOM 深度上限（与 ``view/expand.py`` 一致，防病态输入）。
_MAX_DEPTH = 200


@dataclass
class DomNode:
    """重建出的一个 DOM 元素节点。"""

    tag: str
    attrs: dict
    #: 同父、同 tag 的兄弟序，**1-based**（CSS ``:nth-of-type`` 语义）。
    nth_of_type: int
    parent: "DomNode | None"
    raw: list
    children: list = field(default_factory=list)
    i: int = 0
    #: 祖先节点 i 的集合，后代选择器用 O(1) 判定。
    ancestor_ids: frozenset = field(default_factory=frozenset)

    @property
    def text(self) -> str:
        """该元素子树里的可见文本（截断），用于填 ``TargetResult.text``。"""
        parts: list[str] = []
        _collect_text(self.raw, parts, 0, 120)
        return " ".join(parts)


def _collect_text(node: object, out: list[str], depth: int, budget: int) -> None:
    """有界地收集文本：深度与总长度都有上限，避免在大快照上失控。"""
    if depth > 6 or sum(len(p) for p in out) > budget:
        return
    if isinstance(node, str):
        t = " ".join(node.split())
        if t:
            out.append(t)
        return
    if not isinstance(node, list) or not node or not isinstance(node[0], str):
        return
    if str(node[0]).lower() in {"style", "script", "head", "noscript"}:
        return
    for child in node[2:]:
        _collect_text(child, out, depth + 1, budget)


# ---------------------------------------------------------------------------
# 建树
# ---------------------------------------------------------------------------


def build_nodes(html: object) -> list[DomNode]:
    """从已展开的 node-array 重建轻量 DOM 节点表（文档序）。

    ``nth_of_type`` 按 ``(父节点, tag)`` 计数 —— 这就是 CSS 的定义，
    与投影层的 ``Element.nth`` 不是一回事。
    """
    nodes: list[DomNode] = []
    counters: dict[tuple[int, str], int] = {}

    def walk(raw: object, parent: DomNode | None, depth: int) -> None:
        if depth > _MAX_DEPTH:
            return
        if not isinstance(raw, list) or not raw or not isinstance(raw[0], str):
            return
        tag = str(raw[0]).lower()
        key = (id(parent), tag)
        n = counters.get(key, 0) + 1
        counters[key] = n
        attrs = raw[1] if len(raw) > 1 and isinstance(raw[1], dict) else {}
        node = DomNode(
            tag=tag,
            attrs=attrs,
            nth_of_type=n,
            parent=parent,
            raw=raw,
            i=len(nodes),
            ancestor_ids=(
                parent.ancestor_ids | {parent.i} if parent is not None else frozenset()
            ),
        )
        nodes.append(node)
        if parent is not None:
            parent.children.append(node)
        for child in raw[2:]:
            walk(child, node, depth + 1)

    walk(html, None, 0)
    return nodes


# ---------------------------------------------------------------------------
# selector 解析
# ---------------------------------------------------------------------------


@dataclass
class _Step:
    tag: str = ""
    ids: set[str] = field(default_factory=set)
    classes: set[str] = field(default_factory=set)
    #: value 为 None 表示「只要求属性存在」（``[disabled]``）。
    attrs: dict[str, str | None] = field(default_factory=dict)
    #: ``:nth-of-type(n)``，1-based。
    nth_of_type: int | None = None


def _parse_step(step: str) -> _Step | None:
    """解析 ``tag#id.cls[attr=val]:nth-of-type(n)``。裸 tag 合法。"""
    step = step.strip()
    nth = None
    m = _NTH_TYPE.search(step)
    if m:
        nth = int(m.group(1))
        step = step[: m.start()] + step[m.end() :]
    if step == "*":
        return _Step(tag="*")
    b = _SIMPLE.match(step)
    if not b:
        return None
    tag = (b.group(1) or "").lower()
    rest = b.group(2) or ""
    if not tag and not rest:
        return None
    ids: set[str] = set()
    classes: set[str] = set()
    attrs: dict[str, str | None] = {}
    for p in re.finditer(r"([.#])([\w-]+)", rest):
        (ids if p.group(1) == "#" else classes).add(p.group(2))
    for p in _ATTR.finditer(rest):
        attrs[p.group(1)] = p.group(2)  # None = 只要求存在
    return _Step(tag=tag, ids=ids, classes=classes, attrs=attrs, nth_of_type=nth)


def _step_matches(node: DomNode, s: _Step) -> bool:
    if s.tag and s.tag != "*" and node.tag != s.tag:
        return False
    for want in s.ids:
        if str(node.attrs.get("id") or "") != want:
            return False
    if s.classes:
        have = set(str(node.attrs.get("class") or "").split())
        if not s.classes <= have:
            return False
    for key, want in s.attrs.items():
        if want is None:
            if key not in node.attrs:
                return False
        elif str(node.attrs.get(key) or "") != want:
            return False
    if s.nth_of_type is not None and node.nth_of_type != s.nth_of_type:
        return False
    return True


def split_selector_group(selector: str) -> list[str]:
    """按顶层逗号切分选择器组（忽略属性值/伪类里的逗号）。"""
    if "," not in selector:
        return [selector]
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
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


def _split_chain(selector: str) -> list[tuple[str | None, str]]:
    """``#root > div > span`` → ``[(None,'#root'),('>','div'),('>','span')]``。

    ★ 组合符只在「方括号外、引号外」生效：``[title="a > b"]`` 里的 ``>``
    和空格是属性值，不是层级关系。``>`` 后跟空白不会把组合符降级为后代。
    """
    out: list[tuple[str | None, str]] = []
    buf: list[str] = []
    comb: str | None = None
    quote = ""
    depth = 0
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
        if ch == "[":
            depth += 1
            buf.append(ch)
            continue
        if ch == "]":
            depth = max(0, depth - 1)
            buf.append(ch)
            continue
        if depth == 0 and ch == ">":
            if buf:
                out.append((comb, "".join(buf).strip()))
                buf = []
            comb = ">"
            continue
        if depth == 0 and ch.isspace():
            if buf:
                out.append((comb, "".join(buf).strip()))
                buf = []
                comb = " "
            continue
        buf.append(ch)
    if buf:
        out.append((comb, "".join(buf).strip()))
    return out


def _eval_chain(steps: list[tuple[str | None, _Step]], nodes: list[DomNode]) -> list[DomNode]:
    """逐级筛选。``>`` 只看直接子，空格看任意后代。"""
    if not steps:
        return []
    cur = [n for n in nodes if _step_matches(n, steps[0][1])]
    for comb, step in steps[1:]:
        nxt: list[DomNode] = []
        for n in cur:
            if comb == ">":
                nxt.extend(c for c in n.children if _step_matches(c, step))
            else:
                nxt.extend(
                    c
                    for c in nodes
                    if c.i > n.i and n.i in c.ancestor_ids and _step_matches(c, step)
                )
        cur = nxt
        if not cur:
            return []
    return cur


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def match_dom_css_all(
    selector: str, html: object, *, nodes: list[DomNode] | None = None
) -> list[DomNode] | None:
    """在真实 DOM 树上求值，返回**全部**命中节点（文档序，已去重）。

    返回 ``None`` 表示"这个 selector 本模块求不了"（含 Playwright 专有语法），
    与"求了但一个没命中"（返回 ``[]``）是**两件事** —— 前者要说"不支持"，
    后者要说"没有"。混成同一个返回值会让调用方把"不支持"报成"元素消失了"。

    ★ ``nodes`` 可以传进**已建好的节点表**。不传就现建（``build_nodes``）。
      建树是这里唯一的重量级开销：实测 2529 节点约 70 ms，而单次求值不到
      1 ms。批量场景（一次请求 75 条）不传的话会把 70 ms 乘 75 遍。

    ★ 与 :func:`match_dom_css` 的分工：那个接口按契约只给"第一个"，
      是给 ``view/target`` 的兜底用的；指纹要的是**唯一性判定**，
      必须能看见"命中几个"，所以单独一个入口，不改变既有语义。
    """
    if not isinstance(html, list) or not html:
        return None

    chain = [p.strip() for p in selector.split(">>") if p.strip()]
    if chain and _NTH_SUFFIX.match(chain[-1]):
        # ``nth=N`` 是 Playwright 语法，本模块不支持；由调用方处理
        return None
    if not chain:
        return None
    css = chain[-1]
    if _TEXT_SYNTAX.search(css):
        return None

    if nodes is None:
        nodes = build_nodes(html)
    out: list[DomNode] = []
    seen: set[int] = set()
    for part in split_selector_group(css):
        parsed: list[tuple[str | None, _Step]] = []
        ok = True
        for comb, step_str in _split_chain(part):
            s = _parse_step(step_str)
            if s is None:
                ok = False
                break
            parsed.append((comb, s))
        if not ok or not parsed:
            continue
        for h in _eval_chain(parsed, nodes):
            if h.i not in seen:
                seen.add(h.i)
                out.append(h)
    # 选择器组的不同分支可能命中同一节点 → 按文档序去重后返回
    out.sort(key=lambda n: n.i)
    return out


def match_dom_css(selector: str, html: object) -> DomNode | None:
    """在真实 DOM 树上求值 CSS 选择器，返回首个命中的节点。

    返回的是 ``DomNode``（**不是** ``Element``）：它往往不在投影后的
    ``elements[]`` 里，没有 ``i`` 可给。调用方应把它当作「浏览器能直接
    求值的 selector 命中了」这一事实，而不是一个可反查的元素下标。
    """
    if not isinstance(html, list) or not html:
        return None

    # 拆 Playwright 的 >> 链：末尾 nth=N 单独消费，取最后一个真 CSS 段。
    # （enter-frame / xpath 由调用方 target.resolve 提前排除，这里不处理。）
    chain = [p.strip() for p in selector.split(">>") if p.strip()]
    nth_index: int | None = None
    if chain:
        m = _NTH_SUFFIX.match(chain[-1])
        if m:
            nth_index = int(m.group(1))
            chain = chain[:-1]
    if not chain:
        return None
    css = chain[-1]
    if _TEXT_SYNTAX.search(css):
        return None

    nodes = build_nodes(html)
    for part in split_selector_group(css):
        parsed: list[tuple[str | None, _Step]] = []
        ok = True
        for comb, step_str in _split_chain(part):
            s = _parse_step(step_str)
            if s is None:
                ok = False
                break
            parsed.append((comb, s))
        if not ok or not parsed:
            continue
        hits = _eval_chain(parsed, nodes)
        if not hits:
            continue
        # 不同起点可能汇到同一节点 → 按文档序去重
        seen: set[int] = set()
        uniq: list[DomNode] = []
        for h in hits:
            if h.i not in seen:
                seen.add(h.i)
                uniq.append(h)
        if nth_index is not None:
            return uniq[nth_index] if nth_index < len(uniq) else None
        return uniq[0]
    return None


__all__ = [
    "DomNode",
    "build_nodes",
    "match_dom_css",
    "match_dom_css_all",
    "split_selector_group",
]
