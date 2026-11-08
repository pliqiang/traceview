"""DOM 节点树 → AI 视图。

这是"给 AI 看到什么"的唯一决定处，四个关键决策都在这里：

1. **剥掉什么**：``style`` / ``script`` / ``head`` 整棵子树必须跳过。
   实测 <style> 内 CSS 文本 **2,366,884 字符**，而真正可见文本只有
   **1,398 字符**（1700x）。不跳过就等于让 AI 花 80KB context 换 1.8KB 内容。
2. **留什么**：可交互元素 + 层级骨架 + **iframe 容器**。
   iframe 不是交互标签，但它是跨帧合并的唯一挂载点，必须留且必须编号。
3. **文本单独成块**：AI 需要"这一页有哪些字"时不该去翻元素 attrs。
4. **target 随投影落位**：``__playwright_target__`` 在 attrs 白名单外，
   投影时若不落位，任何后续匹配都无从谈起（标记本身也在此剥掉）。
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from traceview.model import Element
from traceview.view.expand import is_element

#: 整棵子树跳过。
#: 依据：<style> 内 CSS 文本实测 2,366,884 字符 vs 可见文本 1,398 字符（1700x）。
_SKIP_SUBTREE = frozenset({"style", "script", "head", "noscript"})

#: 叶子跳过（图标/矢量路径，对"定位哪个元素"无意义）。
#: 注意 iframe **不在**这里——跨帧合并需要它。
_SKIP_LEAF = frozenset({
    "path", "g", "defs", "symbol", "clippath", "circle", "rect", "line",
    "polygon", "polyline", "use", "pattern", "mask", "lineargradient",
    "radialgradient", "stop", "filter", "feblend", "femerge", "foreignobject",
})

#: 属性白名单：只留对"识别控件"有用的。
#: 实测 272 个元素里仅 24% 有可读标识（id/name/aria/placeholder），
#: 其余靠 class 线索，所以 class 保留但截断。
_ATTR_WHITELIST = (
    "id", "name", "type", "role", "placeholder", "aria-label", "title",
    "class", "data-auto", "data-testid", "value", "href", "alt",
)

#: 交互标签（HTML 原生）
_INTERACTIVE_TAGS = frozenset({
    "a", "button", "input", "textarea", "select", "label", "option", "summary",
})

#: 交互 role（ARIA）——实测 Ant Design 菜单/树/标签页全靠 role 才算得出交互
_INTERACTIVE_ROLES = frozenset({
    "button", "link", "menuitem", "menuitemcheckbox", "menuitemradio",
    "treeitem", "tab", "option", "checkbox", "radio", "switch",
    "combobox", "searchbox", "textbox", "spinbutton", "slider", "listbox",
})

#: 类名关键词（兜底：既不原生也不带 role 的可点元素，Ant/element-ui 常见）
_INTERACTIVE_CLASS_HINTS = frozenset({
    "btn", "clickable", "cursor-pointer", "menu-item", "menuitem", "submenu",
    "tabs-tab", "tab-item", "dropdown-item", "switch", "toggle", "sorter",
    "nav-link", "select-trigger", "tree-node", "pager", "pagination",
})

#: ★ 补充交互判定：实测真实页面里大量可点元素既非原生标签、无 role、
#: 也不在 class 关键词表里（Ant/element-ui 的自定义组件），
#: 靠"有文本且带 id/name/title/data-*"兜底。
#: 不加这条会漏掉大量真实控件（实测 trace1 的元素数从 73 掉到 45）。
_IDENT_ATTRS = ("id", "name", "title", "data-auto", "data-testid",
                "aria-label", "placeholder")

_IFRAME_SRC_RE = re.compile(r"/snapshot/(frame@[^\"'\s/?#]+)")
_ATTR_MAX_LEN = 80
_ATTR_SKIP_KEYS = frozenset({"__playwright_target__"})


class _Walker:
    """一趟 walk 同时产出元素列表、可见文本、parent_i 链与 target 标记。

    ``parent_i`` / ``nth`` 必须在这一趟里算：二次遍历等于把成本翻倍，
    而它们只是 L2 selector 匹配的辅助字段。
    """

    __slots__ = ("elements", "texts", "frame_id", "mode", "_nth_counters", "depth_limit")

    def __init__(self, frame_id: str, mode: str) -> None:
        self.elements: list[Element] = []
        self.texts: list[str] = []
        self.frame_id = frame_id
        self.mode = mode
        #: 每层的 (parent_i, tag) → 已出现次数，用来算 nth-of-type
        self._nth_counters: Counter[tuple[int | None, str]] = Counter()
        self.depth_limit = 200

    def walk(
        self,
        node: Any,
        depth: int = 0,
        parent_i: int | None = None,
        path: tuple[str, ...] = (),
    ) -> None:
        if depth > self.depth_limit:
            return
        if isinstance(node, str):
            text = " ".join(node.split())
            if text:
                self.texts.append(text)
            return
        if not is_element(node):
            return

        tag = str(node[0]).lower()
        if tag in _SKIP_SUBTREE or tag in _SKIP_LEAF:
            return

        attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
        is_iframe = tag == "iframe"
        is_target = "__playwright_target__" in attrs
        interactive = (
            is_iframe
            or tag in _INTERACTIVE_TAGS
            or str(attrs.get("role") or "").lower() in _INTERACTIVE_ROLES
            or _class_hint(attrs)
            or bool(attrs.get("onclick"))
            or any(attrs.get(k) for k in _IDENT_ATTRS)
            or is_target
        )

        # 本节点的 selector 段（用于给子节点记祖先路径）
        seg = _build_sel(tag, _clean_attrs(attrs))
        child_path = (path + (seg,))[-8:]      # 只留最近 8 段，避免超长

        my_i: int | None = None
        if interactive:
            nth_key = (parent_i, tag)
            nth = self._nth_counters[nth_key]
            self._nth_counters[nth_key] = nth + 1

            clean = _clean_attrs(attrs)
            text = _direct_text(node)
            child_frame = ""
            if is_iframe:
                # src 不在对外 attrs 白名单里，但跨帧合并必须知道它内嵌了哪个帧
                m = _IFRAME_SRC_RE.search(str(attrs.get("src") or ""))
                child_frame = m.group(1) if m else ""
            elem = Element(
                i=len(self.elements),
                tag=tag,
                depth=depth,
                sel=seg,
                frame_id=self.frame_id,
                text=text[:120],
                attrs=clean,
                parent_i=parent_i,
                nth=nth,
                path=path,
                target=is_target,
                child_frame=child_frame,
            )
            self.elements.append(elem)
            my_i = elem.i

        for child in node[2:]:
            self.walk(child, depth + 1, my_i if my_i is not None else parent_i, child_path)


def project(
    html: Any,
    *,
    frame_id: str = "",
    mode: str = "full",
) -> tuple[list[Element], list[str]]:
    """投影一棵已展开的 DOM 树。

    ``mode``:
      - ``"full"``（默认）：元素 + 层级骨架 + 文本块。实测 2.5MB DOM → 约 17KB。
      - ``"interactive"``：只留元素（不含文本块），更省 token。
      - ``"lite"``：只留元素、不含文本块，**且**由序列化层裁掉 ``path`` /
        ``attrs`` / ``parent_i`` / ``nth``（见 ``api/serializers.py``）。

    ★ 三种模式在这里的差别**只有文本块**：字段裁剪刻意留给序列化层。
    ``path`` / ``nth`` / ``attrs`` 是 ``target.resolve()`` 的匹配输入，
    在投影阶段就丢掉会让 L2/L3 定位直接失效——而 target 恰恰是本项目的核心产出。
    构造出来的 ``Element`` 是一致的，只有"给出去多少"不同。
    """
    walker = _Walker(frame_id, mode)
    walker.walk(html)
    texts = walker.texts if mode == "full" else []
    return walker.elements, texts


def _clean_attrs(attrs: dict) -> dict:
    out: dict = {}
    for key in _ATTR_WHITELIST:
        if key not in attrs:
            continue
        value = attrs[key]
        if not isinstance(value, str) or not value or value.startswith("__"):
            continue
        out[key] = value[:_ATTR_MAX_LEN]
    # 剥掉一切 __playwright_* 内部标记（不作为信息暴露给 AI）
    for key in list(out):
        if key.startswith("__playwright"):
            out.pop(key)
    return out


def _class_hint(attrs: dict) -> bool:
    classes = attrs.get("class")
    if not isinstance(classes, str) or not classes:
        return False
    lower = classes.lower()
    return any(hint in lower for hint in _INTERACTIVE_CLASS_HINTS)


def _direct_text(node: list) -> str:
    """取该元素的**全部后代**文本（截断）。

    为什么不能只取直接子文本：实测 Ant/element-ui 的结构是
    ``<li><div><span>挂载管理</span></div></li>``，直接子只有 div，
    文本在孙辈。只看一层会让大量按钮文本变空（实测 59% 元素无文本）。
    """
    parts: list[str] = []
    _collect_text(node, parts, 0, budget=200)
    return " ".join(parts)


def _collect_text(node: Any, out: list[str], depth: int, budget: int) -> None:
    if depth > 6 or sum(len(p) for p in out) > budget:
        return
    if isinstance(node, str):
        t = " ".join(node.split())
        if t:
            out.append(t)
        return
    if not is_element(node):
        return
    tag = str(node[0]).lower()
    if tag in _SKIP_SUBTREE or tag in _SKIP_LEAF:
        return
    for child in node[2:]:
        _collect_text(child, out, depth + 1, budget)


_CSS_ESCAPE_RE = re.compile(r'([!"#$%&\'()*+,./:;<=>?@\[\\\]\^`{|}~])')


def _build_sel(tag: str, attrs: dict) -> str:
    """生成 selector。**唯一化由调用方补 ``>> nth=N``**（见 :func:`uniquify`）。

    优先用稳定标识（id → data-auto → name → role+title），
    没有才退化到 class 拼接。实测 272 个元素只产出 109 个唯一 selector，
    所以唯一化不是可选项。
    """
    if attrs.get("id"):
        return f"#{_css_escape(attrs['id'])}"
    for key in ("data-auto", "data-testid"):
        if attrs.get(key):
            return f'{tag}[{key}="{attrs[key]}"]'
    if attrs.get("name"):
        return f'{tag}[name="{attrs["name"]}"]'
    if attrs.get("role"):
        base = f'{tag}[role="{attrs["role"]}"]'
        if attrs.get("title"):
            return f'{base}[title="{attrs["title"]}"]'
        return base
    sel = tag
    classes = attrs.get("class") or ""
    if classes:
        for cls in classes.split()[:3]:       # 最多 3 个类，避免超长
            sel += f".{_css_escape(cls)}"
    return sel


def _css_escape(value: str) -> str:
    return _CSS_ESCAPE_RE.sub(r"\\\1", value)


def uniquify(elements: list[Element]) -> None:
    """给重名 selector 补 ``>> nth=N``（原地修改）。

    实测 272 个元素 → 109 个唯一 selector，18 个 selector 指向多个节点
    （最多 x19）。不唯一化的话，"标注这个元素"就指向一堆元素。

    实现：先统计原始 sel 出现次数，再按出现顺序给重名者编号。
    必须在 ``project()`` 之后、``target.resolve()`` 之前调用。
    """
    counts = Counter(e.sel for e in elements)
    seen: Counter[str] = Counter()
    for elem in elements:
        base = elem.sel
        if counts[base] > 1:
            elem.sel = f"{base} >> nth={seen[base]}"
        seen[base] += 1


def extract_iframes(html: Any) -> list[str]:
    """收集树里全部 iframe 的 frame id（跨帧合并用）。"""
    out: list[str] = []
    _walk_iframes(html, out)
    return out


def _walk_iframes(node: Any, out: list[str], depth: int = 0) -> None:
    if depth > 200 or not is_element(node):
        return
    if str(node[0]).lower() == "iframe":
        attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
        m = _IFRAME_SRC_RE.search(str(attrs.get("src") or ""))
        if m:
            out.append(m.group(1))
    for child in node[2:]:
        _walk_iframes(child, out, depth + 1)


__all__ = ["project", "uniquify", "extract_iframes"]
