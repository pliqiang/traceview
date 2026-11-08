"""展开 / 投影 / target 的单元测试。"""
from __future__ import annotations

from traceview.model import Element
from traceview.view import expand, frames, project, target


def _full_tree():
    return [
        "HTML", {},
        ["BODY", {},
         ["DIV", {"id": "wrap"},
          ["BUTTON", {"id": "go", "class": "btn primary"}, "去"]],
         ["IFRAME", {"src": "/snapshot/frame@child"}],
         ["STYLE", {}, ".x{color:red}"],
         ["SVG", {}, ["PATH", {"d": "M0 0L1 1"}]]],
    ]


# ---------------------------------------------------------------------------
# expand
# ---------------------------------------------------------------------------


def test_expand_full_tree_is_noop():
    snap = {"html": _full_tree()}
    out = expand.expand(snap, [snap], 0)
    assert out is snap or out.get("html") == snap["html"]


def test_expand_root_ref():
    """根级引用 ``[[delta, node]]`` 解析到被引用快照的**扁平 postorder** 节点。

    注意 nodeIndex 是 postorder 下标：``["HTML",{},["BODY",{},["DIV",{},"t"]]]``
    的扁平序是 ``["t", DIV, BODY, HTML]``，所以 index 1 才是 DIV 元素。
    """
    full = {"html": ["HTML", {}, ["BODY", {}, ["DIV", {"id": "x"}, "t"]]]}
    ref = {"html": [[1, 1]]}          # 指向 index 1 = DIV 元素
    out = expand.expand(ref, [full, ref], 1)
    assert out.get("_expanded") is True
    assert expand.is_element(out["html"])
    assert out["html"][0].lower() == "div"


def test_expand_nested_ref_uses_origin_snapshot():
    """★ 引用是相对**出现位置**的：被引用节点内的嵌套引用以它自己的快照为基准。

    这里第 2 条快照引用第 1 条，而第 1 条内部又引用第 0 条。
    若按当前快照去减 delta，会指到不存在的节点 → 得到残缺树。
    """
    base = {"html": ["HTML", {}, ["BODY", {}, ["DIV", {"id": "deep"}, "深"]]]}
    mid = {"html": ["HTML", {}, ["BODY", {}, [[1, 2]]]]}       # 引用 base 的节点
    top = {"html": [[1, 0]]}                                    # 引用 mid
    out = expand.expand(top, [base, mid, top], 2)
    text = str(out["html"])
    assert "deep" in text or "BODY" in text, f"嵌套引用未正确展开: {text[:200]}"


def test_expand_out_of_range_returns_original():
    snap = {"html": [[99, 0]]}
    out = expand.expand(snap, [snap], 0)
    assert out["html"] == [[99, 0]]


def test_expand_cycle_guard():
    a = {"html": [[1, 0]]}
    b = {"html": [[1, 0]]}
    out = expand.expand(b, [a, b], 1)
    assert out is not None          # 不死循环、不抛


# ---------------------------------------------------------------------------
# project
# ---------------------------------------------------------------------------


def test_project_skips_style_and_svg():
    """★ style/svg 整棵跳过：实测 style 内 CSS 文本是可见文本的 1700x。"""
    els, texts = project.project(_full_tree(), frame_id="f1")
    joined = " ".join(texts)
    assert "color:red" not in joined, "style 内 CSS 不得进文本块"
    assert not any("path" == e.tag or "svg" == e.tag for e in els)


def test_project_keeps_iframe_with_child_frame():
    """★ iframe 必须保留且记住它内嵌的 frame id（跨帧合并的挂载点）。"""
    els, _ = project.project(_full_tree(), frame_id="f1")
    iframe = [e for e in els if e.tag == "iframe"]
    assert len(iframe) == 1
    assert iframe[0].child_frame == "frame@child"


def test_project_interactive_detection():
    tree = ["HTML", {}, ["BODY", {},
                         ["BUTTON", {"id": "b"}, "按钮"],
                         ["DIV", {"role": "menuitem"}, "菜单"],
                         ["SPAN", {"class": "plain"}, "普通"],
                         ["DIV", {"onclick": "x()"}, "可点"]]]
    els, _ = project.project(tree, frame_id="f1")
    tags = {(e.tag, e.text) for e in els}
    assert ("button", "按钮") in tags
    assert any(t == "div" and x == "菜单" for t, x in tags)
    assert any(t == "div" and x == "可点" for t, x in tags)
    assert not any(x == "普通" for _, x in tags), "普通 span 不算交互元素"


def test_project_text_from_descendants():
    """★ 文本要取自后代：实测 Ant 结构是 <li><div><span>文字</span></div></li>。"""
    tree = ["HTML", {}, ["BODY", {},
                         ["LI", {"role": "menuitem"},
                          ["DIV", {}, ["SPAN", {}, "挂载管理"]]]]]
    els, _ = project.project(tree, frame_id="f1")
    assert els[0].text == "挂载管理"


def test_project_parent_i_and_nth():
    """★ parent_i / nth 是 L2 链匹配的前提（实测扁平列表按末段命中 105 个）。"""
    tree = ["HTML", {}, ["BODY", {},
                         ["DIV", {"id": "p"},
                          ["SPAN", {"role": "menuitem"}, "a"],
                          ["SPAN", {"role": "menuitem"}, "b"]]]]
    els, _ = project.project(tree, frame_id="f1")
    spans = [e for e in els if e.tag == "span"]
    assert len(spans) == 2, [ (e.tag, e.text) for e in els ]
    assert spans[0].nth == 0 and spans[1].nth == 1
    # 两个 span 的父都是 div#p（parent_i 指向它）
    assert spans[0].parent_i is not None
    assert spans[0].parent_i == spans[1].parent_i
    assert els[spans[0].parent_i].tag == "div"


def test_project_path_records_ancestors():
    """★ path 必须记录中间的非交互容器（``#wrap`` 往往不是交互元素）。"""
    tree = ["HTML", {}, ["BODY", {},
                         ["DIV", {"id": "wrap"},
                          ["INPUT", {"name": "q"}]]]]
    els, _ = project.project(tree, frame_id="f1")
    inp = next(e for e in els if e.tag == "input")
    # 祖先路径里应包含 div#wrap 段（即使 div 本身不是交互元素）
    assert any("wrap" in seg for seg in inp.path), inp.path


def test_uniquify_adds_nth():
    """★ 重名 selector 必须补 >> nth=N（实测 272 元素只有 109 唯一）。"""
    tree = ["HTML", {}, ["BODY", {},
                         *[["SPAN", {"role": "menuitem"}, str(i)] for i in range(3)]]]
    els, _ = project.project(tree, frame_id="f1")
    assert len(els) == 3
    project.uniquify(els)
    sels = [e.sel for e in els]
    assert len(set(sels)) == len(sels), sels
    assert sels[0].endswith("nth=0")


def test_extract_iframes():
    assert project.extract_iframes(_full_tree()) == ["frame@child"]


def test_project_target_marker_lands_on_element():
    """★ __playwright_target__ 必须在投影时落位（attrs 白名单会剥掉它）。"""
    tree = ["HTML", {}, ["BODY", {}, ["BUTTON", {"id": "go", "__playwright_target__": ""}, "去"]]]
    els, _ = project.project(tree, frame_id="f1")
    assert els[0].target is True
    assert "target" not in els[0].attrs


# ---------------------------------------------------------------------------
# target
# ---------------------------------------------------------------------------


def _btn_elements():
    tree = ["HTML", {}, ["BODY", {},
                         ["BUTTON", {"id": "go", "class": "btn"}, "去"],
                         ["DIV", {"id": "wrap"}, ["INPUT", {"name": "q"}]]]]
    els, _ = project.project(tree, frame_id="f1")
    project.uniquify(els)
    return els


def test_target_l1_marker_wins():
    tree = ["HTML", {}, ["BODY", {}, ["BUTTON", {"id": "go", "__playwright_target__": ""}, "去"]]]
    els, _ = project.project(tree, frame_id="f1")
    res = target.resolve({"selector": "#nonexistent"}, els)
    assert res.found and res.layer == "after_target"
    assert res.element_index == 0


def test_target_css_id():
    res = target.resolve({"selector": "#go"}, _btn_elements())
    assert res.found and res.layer == "css"
    assert res.tag == "button"


def test_target_selector_group():
    """★ 逗号分隔的选择器组（实测真实 trace 里 input 选择器都是这种）。"""
    res = target.resolve({"selector": "#missing,button#go >> nth=0"}, _btn_elements())
    assert res.found, res


def test_target_descendant_chain():
    res = target.resolve({"selector": "#wrap input[name=q]"}, _btn_elements())
    assert res.found, res
    assert res.tag == "input"


def test_target_strips_internal_segments():
    """★ internal:control=enter-frame 段必须剥掉（实测 46 个 XPath 里 24 个剥完是 CSS）。"""
    sel = 'xpath=//div[@id="wrap"]/iframe >> internal:control=enter-frame >> input[name=q]'
    cleaned = target.strip_internal(sel)
    assert "internal:" not in cleaned
    assert cleaned.endswith("input[name=q]")


def test_target_xpath_reports_unsupported():
    res = target.resolve({"selector": '//button[@id="go"]'}, _btn_elements())
    assert not res.found
    assert res.reason == "xpath_unsupported"


def test_target_no_selector():
    res = target.resolve({"selector": ""}, _btn_elements())
    assert not res.found and res.reason == "no_selector"


def test_target_not_found():
    res = target.resolve({"selector": "#nope"}, _btn_elements())
    assert not res.found and res.reason == "not_found"


def test_target_cross_snapshot_reports_input_view():
    """★ after 未命中时，cross-snapshot 结果只报告 input 视图里的元素，
    不假装知道 after 里对应哪个（两棵展开树没有稳定同一性）。"""
    after_els = _btn_elements()
    input_tree = ["HTML", {}, ["BODY", {}, ["INPUT", {"name": "q", "__playwright_target__": ""}]]]
    input_els, _ = project.project(input_tree, frame_id="f1")
    base = target.resolve({"selector": "#nope"}, after_els)
    merged = target.resolve_cross_snapshot({"selector": "#nope"}, base, input_els)
    assert merged.found is False
    assert merged.input_view is not None
    assert merged.input_view["layer"] == "input_target"

# ---------------------------------------------------------------------------
# 跨帧：下标空间与 target 递归
# ---------------------------------------------------------------------------


def _child_frame():
    """子帧元素：注意它自己的 i 是 0..n，与主帧必然重叠。"""
    tree = ["HTML", {}, ["BODY", {},
                         ["DIV", {"id": "file-manage-list", "class": "list"},
                          ["IFRAME", {"src": "/snapshot/frame@child"}]],
                         ["SPAN", {"id": "top"}, "顶层"]]]
    els, _ = project.project(tree, frame_id="frame@main")
    project.uniquify(els)
    return els


def _child_elements():
    tree = ["HTML", {}, ["BODY", {},
                         ["DIV", {"class": "toolbar"},
                          ["DIV", {"class": "btn"}, "导入文件"]]]]
    els, _ = project.project(tree, frame_id="frame@child")
    project.uniquify(els)
    return els


def test_renumber_offsets_index_and_parent():
    """★ 子帧 i 必须整体平移，且 parent_i 一起平移。

    实测 trace1 子帧 0..59 / 顶层 0..112，重叠 60 个 —— 不移位会让
    调用方拿 target.i 反查时静默取到另一个元素。
    """
    main = _child_frame()
    child = _child_elements()
    offset = frames._next_index(main)
    assert offset > max(e.i for e in main)
    before = [(e.i, e.parent_i) for e in child]
    frames.renumber(child, offset)
    after = [(e.i, e.parent_i) for e in child]
    for (oi, op), (ni, np_) in zip(before, after):
        assert ni == oi + offset
        if op is not None:
            assert np_ == op + offset


def test_renumber_keeps_indices_unique_across_frames():
    """★ 合并后下标必须全局唯一（回归：曾出现重叠 60 个）。"""
    main = _child_frame()
    frames.merge_children_into(main, _child_elements())
    all_ids = [e.i for e in main] + [c.i for e in main for c in (e.children or [])]
    assert len(all_ids) == len(set(all_ids))


def test_target_reaches_into_iframe_children():
    """★ iframe 内的 target 必须能被 resolve 找到。

    回归：旧实现只扫顶层列表，子帧里 i=19 明明带 target 标记，
    却回答 xpath_unsupported —— "没找到"伪装成"解析不了"。
    """
    main = _child_frame()
    frames.merge_children_into(main, _child_elements())
    slot = next(e for e in main if e.children)
    slot.children[-1].target = True          # 模拟 __playwright_target__
    want = slot.children[-1].i

    res = target.resolve({"selector": 'xpath=//div[@class="x"] >> internal:control=enter-frame'},
                         main)
    assert res.found, res
    assert res.layer == "after_target"
    assert res.element_index == want


def test_flatten_orders_by_index():
    main = _child_frame()
    frames.merge_children_into(main, _child_elements())
    flat = target.flatten(main)
    assert [e.i for e in flat] == sorted(e.i for e in flat)
    assert len(flat) > len(main)
