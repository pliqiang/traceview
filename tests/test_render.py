"""HTML 渲染层测试。

这里每条断言都对应一个"页面看起来坏了"的真实症状，而不是"函数跑通了"。
"""
from __future__ import annotations

from traceview.view import render


def _ctx(**kw):
    base = dict(
        trace_key="tk",
        frame_url="https://app.test/user/login",
        viewport_w=1920,
        frame_html={},
        url_index={},
        _rendering=set(),
    )
    base.update(kw)
    return render.RenderCtx(**base)


def _doc(html_tree, **kw):
    return render.render({"html": html_tree, "frameUrl": "https://app.test/user/login"}, ctx=_ctx(**kw))


# ---------------------------------------------------------------------------
# 安全：快照来自被测页面，不能在我们的 origin 下执行任何东西
# ---------------------------------------------------------------------------


def test_scripts_are_stripped():
    out = _doc(["HTML", {}, ["BODY", {}, ["SCRIPT", {}, "alert(1)"], ["P", {}, "hi"]]])
    assert "alert(1)" not in out
    assert "<script" not in out


def test_event_handlers_dropped_including_leading_space():
    out = _doc(["HTML", {}, ["BODY", {}, ["DIV", {"onclick": "x()", " onload": "y()"}, "t"]]])
    assert "onclick" not in out
    assert "onload" not in out


def test_javascript_urls_dropped():
    out = _doc(["HTML", {}, ["BODY", {}, ["A", {"href": "javascript:evil()"}, "x"]]])
    assert "javascript:" not in out


def test_csp_meta_removed():
    out = _doc(
        ["HTML", {}, ["HEAD", {}, ["META", {"http-equiv": "Content-Security-Policy", "content": "x"}]],
         ["BODY", {}]]
    )
    assert "Content-Security-Policy" not in out


# ---------------------------------------------------------------------------
# 结构 / 文本
# ---------------------------------------------------------------------------


def test_text_is_escaped():
    out = _doc(["HTML", {}, ["BODY", {}, ["P", {}, "a<b&c"]]])
    assert "a&lt;b&amp;c" in out


def test_viewport_rewritten_to_snapshot_size():
    """★ 不改 viewport，1920 宽页面在预览框里会被压成一列。"""
    out = _doc(["HTML", {}, ["HEAD", {}, ["META", {"name": "viewport", "content": "width=device-width"}]],
                ["BODY", {}]])
    assert "width=1920" in out
    assert "device-width" not in out


def test_charset_not_duplicated():
    out = _doc(["HTML", {}, ["HEAD", {}, ["META", {"charset": "utf-8"}]], ["BODY", {}]])
    assert out.lower().count("charset") == 1


def test_base_tag_removed():
    out = _doc(["HTML", {}, ["HEAD", {}, ["BASE", {"href": "https://x/"}]], ["BODY", {}]])
    assert "<base" not in out.lower()


# ---------------------------------------------------------------------------
# 资源改写
# ---------------------------------------------------------------------------


def test_image_src_rewritten_to_resource_endpoint():
    out = _doc(
        ["HTML", {}, ["BODY", {}, ["IMG", {"src": "/static/logo.png"}]]],
        url_index={"/static/logo.png": "abc123"},
    )
    assert "/api/resources/tk/abc123" in out


def test_unmatched_external_image_blanked():
    """跨域资源匹配不上时置空，而不是保留原 URL —— 否则 sandbox iframe 会刷 ORB 报错。"""
    out = _doc(["HTML", {}, ["BODY", {}, ["IMG", {"src": "https://cdn.other/x.png"}]]])
    assert "cdn.other" not in out


def test_relative_path_kept_when_unmatched():
    out = _doc(["HTML", {}, ["BODY", {}, ["IMG", {"src": "/local/x.png"}]]])
    assert "/local/x.png" in out


def test_stylesheet_inlined():
    """★ 不内联 CSS，sandbox iframe 取不到样式，页面变纯文本。"""
    out = _doc(
        ["HTML", {}, ["HEAD", {}, ["LINK", {"rel": "stylesheet", "href": "/a.css"}]], ["BODY", {}]],
        url_index={"/a.css": "css001"},
        frame_html={"__css__": {"css001": ".x{color:red}"}},
    )
    assert "<style>" in out
    assert "color:red" in out
    assert "rel=\"stylesheet\"" not in out


def test_css_url_rewritten():
    out = _doc(
        ["HTML", {}, ["HEAD", {}, ["STYLE", {}, ".a{background:url(/bg.png)}"]], ["BODY", {}]],
        url_index={"/bg.png": "bg001"},
    )
    assert "/api/resources/tk/bg001" in out


# ---------------------------------------------------------------------------
# iframe 嵌套
# ---------------------------------------------------------------------------


def test_iframe_rendered_as_srcdoc():
    """★ iframe 的 src 是 /snapshot/frame@...，直接引用加载不出来。"""
    out = _doc(
        ["HTML", {}, ["BODY", {}, ["IFRAME", {"src": "/snapshot/frame@child"}]]],
        frame_html={"frame@child": {"html": ["HTML", {}, ["BODY", {}, ["P", {}, "inner"]]]}},
    )
    assert "srcdoc=" in out
    assert "inner" in out


def test_iframe_recursion_guarded():
    """帧互相引用时不能无限递归。"""
    out = _doc(
        ["HTML", {}, ["BODY", {}, ["IFRAME", {"src": "/snapshot/frame@self"}]]],
        frame_html={"frame@self": {"html": ["HTML", {}, ["BODY", {}, ["IFRAME", {"src": "/snapshot/frame@self"}]]]}},
    )
    assert out.count("srcdoc=") <= 1


def test_iframe_without_child_keeps_placeholder():
    out = _doc(["HTML", {}, ["BODY", {}, ["IFRAME", {"src": "/snapshot/frame@missing"}]]])
    assert "<iframe" in out
    assert "srcdoc=" not in out


def test_iframe_positioned_by_bounding_rect():
    """没有 bounding rect，嵌套帧会挤成默认 300×150 且位置全错。"""
    import json as _json

    rect = _json.dumps({"left": 10, "top": 20, "right": 210, "bottom": 120})
    out = _doc(
        ["HTML", {}, ["BODY", {}, ["IFRAME", {"src": "/snapshot/frame@c",
                                              "__playwright_bounding_rect__": rect}]]],
        frame_html={"frame@c": {"html": ["HTML", {}, ["BODY", {}]]}},
    )
    assert "width:200.0px" in out
    assert "height:100.0px" in out


# ---------------------------------------------------------------------------
# 边界
# ---------------------------------------------------------------------------


def test_empty_dom_returns_placeholder_document():
    out = render.render({"html": None}, ctx=_ctx())
    assert "没有 DOM 内容" in out


def test_document_has_single_root():
    out = _doc(["HTML", {}, ["BODY", {}, ["P", {}, "x"]]])
    assert out.lower().count("<html") == 1
    assert out.lower().count("<body") == 1
