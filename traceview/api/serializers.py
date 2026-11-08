"""视图序列化：``View`` / ``Element`` → JSON 友好的 dict。

从 ``routes_read.py`` 拆出的原因：路由层应只负责"参数 → 调函数 → 返回"，
而"字段怎么命名、哪些字段省略"是**契约**，改动频率与路由不同。

两种契约，由 ``view.mode`` 决定：

- ``full`` / ``interactive``：完整字段（``path`` 祖先链、``attrs``、``parent_i``、
  ``nth``）。给"要还原结构 / 要自己算 selector"的调用方。
- ``lite``：只留 ``i / tag / depth / sel / text``。给 MCP —— 响应直接进 AI
  上下文，按 token 计费。实测同一快照 89KB → 约 17KB，而**可定位性一点没丢**
  （``sel`` 里已经带了 ``>> nth=N``，``path`` / ``parent_i`` 只服务于
  ``target.resolve`` 的内部匹配，事后给 AI 看没有增量信息）。
"""
from __future__ import annotations

from traceview.model import Element, TargetResult, View

#: ``lite`` 里仍然保留的属性。
#:
#: 为什么只留这三个：其余属性（id / name / class / role / data-*）**已经编进
#: ``sel`` 了**，再给一遍是重复计费。真正不在 ``sel`` 里、却能区分控件的只剩
#: 输入框的 placeholder、纯图标按钮的 alt / aria-label。
_LITE_ATTRS = ("placeholder", "aria-label", "alt")


def element_to_dict(e: Element, *, lite: bool = False, home_frame: str = "") -> dict:
    """单个元素。

    ``children`` 只出现在 iframe 容器上（跨帧合并结果），
    其余元素不带该键——省 token 也避免调用方误判层级。

    ``lite`` 里有个反直觉的点：``frame`` **只在跨帧时才写**。完整契约里每个
    元素都带一行 ``"frame": "frame@d88fd8cc..."``（64 字符），实测占元素体积
    11%，而一页 113 个元素里 112 个都是同一个值——纯重复。
    """
    if lite:
        return _element_to_lite(e, home_frame)

    out = {
        "i": e.i,
        "tag": e.tag,
        "depth": e.depth,
        "sel": e.sel,
        "frame": e.frame_id,
        "text": e.text,
        "parent_i": e.parent_i,
        "nth": e.nth,
    }
    if e.path:
        out["path"] = list(e.path)
    if e.attrs:
        out["attrs"] = e.attrs
    if e.target:
        out["target"] = True
    if e.child_frame:
        out["frame_id"] = e.child_frame
    if e.children:
        out["children"] = [element_to_dict(c) for c in e.children]
    return out


def _element_to_lite(e: Element, home_frame: str) -> dict:
    out: dict = {"i": e.i, "tag": e.tag, "depth": e.depth, "sel": e.sel}
    if e.frame_id and e.frame_id != home_frame:
        out["frame"] = e.frame_id
    if e.text:
        out["text"] = e.text
    attrs = {k: e.attrs[k] for k in _LITE_ATTRS if k in e.attrs}
    if attrs:
        out["attrs"] = attrs
    if e.child_frame:
        # iframe 容器：告诉调用方"往哪个帧里找"
        out["frame_id"] = e.child_frame
    if e.target:
        out["target"] = True
    if e.children:
        out["children"] = [_element_to_lite(c, home_frame) for c in e.children]
    return out


def target_to_dict(t: TargetResult, hit: Element | None = None) -> dict:
    """target 结果。

    未命中时 ``reason`` 必须给出（no_selector / xpath_unsupported / not_found），
    否则调用方无法区分"没数据"和"解析不了"——实测这层区别直接决定
    AI 该不该换个方式问。

    两种命中都给 ``target.sel``（一条可直接用的 locator），来源不同：
    - L1 / L2：把命中元素的 ``sel`` 抄过来（传 ``hit``）；
    - L2b（``css_dom``）：命中的是真实 DOM 里的纯展示节点，**不在**
      ``elements[]``、没有 ``i``，所以用 ``t.sel``（原 selector）。
      调用方看到 ``i: null`` + ``sel`` 有值，就知道该拿 selector 去浏览器求值，
      而不是去 ``elements[]`` 里反查 —— 反查必然查不到。
    """
    out = {
        "found": t.found,
        "layer": t.layer,
        "i": t.element_index,
        "tag": t.tag,
        "text": t.text,
    }
    if hit is not None:
        out["sel"] = hit.sel
    elif t.sel:
        out["sel"] = t.sel
    if t.reason:
        out["reason"] = t.reason
    if t.input_view:
        out["input_view"] = t.input_view
    return out


def action_brief(action: dict | None) -> dict | None:
    """action 摘要。

    ``point`` 来自 ``input`` 或 ``after`` 事件，都没有时不输出该键 ——
    让调用方一眼看出"这里没有坐标"，而不是拿到 ``[null, null]``。

    ``key`` 与 ``input_value`` **互斥**：``press`` 的按键名在解析层被存进
    ``input_value`` 列（省一次 schema 迁移），但对外必须还原成 ``key`` ——
    否则 "press Enter" 会显示成 "input_value: Enter"，读起来是"输入了
    Enter"，这是两个完全不同的动作。
    """
    if not action:
        return None
    point = None
    if action.get("point_x") is not None:
        point = [action.get("point_x"), action.get("point_y")]
    is_press = str(action.get("method") or "") == "press"
    value = action.get("input_value")
    out = {
        "seq_no": action.get("seq_no"),
        "class": action.get("class"),
        "method": action.get("method"),
        "title": action.get("title"),
        "selector": action.get("selector"),
        "point": point,
        "noise": bool(action.get("noise")),
        "error": action.get("error"),
    }
    if is_press:
        if value:
            out["key"] = value
    else:
        out["input_value"] = value
    return out


def index_by_i(elements: list[Element]) -> dict[int, Element]:
    """``i`` → 元素（含 iframe 子元素，递归）。"""
    out: dict[int, Element] = {}
    stack = list(elements)
    while stack:
        e = stack.pop()
        out[e.i] = e
        if e.children:
            stack.extend(e.children)
    return out


def view_to_dict(view: View) -> dict:
    lite = getattr(view, "mode", "full") == "lite"
    hit = None
    if view.target.found and view.target.element_index is not None:
        hit = index_by_i(view.elements).get(view.target.element_index)
    target = target_to_dict(view.target, hit)

    if lite:
        return {
            "trace_id": view.trace_id,
            "frame_id": view.frame_id,
            "seq": view.seq,
            "phase": view.phase,
            "viewport": view.viewport,
            "action": action_brief(view.action),
            "target": target,
            "elements": [
                _element_to_lite(e, view.frame_id) for e in view.elements
            ],
            "total_elements": view.total_elements,
            "returned": len(view.elements),
        }

    return {
        "trace_id": view.trace_id,
        "frame_id": view.frame_id,
        "seq": view.seq,
        "phase": view.phase,
        "viewport": view.viewport,
        "frames": view.frames,
        "action": action_brief(view.action),
        "target": target,
        "elements": [element_to_dict(e) for e in view.elements],
        "text": view.text,
        "total_elements": view.total_elements,
        "returned": len(view.elements),
        "has_more": view.has_more,
    }


__all__ = [
    "element_to_dict", "target_to_dict", "action_brief", "index_by_i", "view_to_dict",
]
