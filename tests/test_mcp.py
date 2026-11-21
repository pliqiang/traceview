"""``mode=lite`` 的字段裁剪、``/context`` 的差异摘要、``/mcp/ai`` 的工具契约。

这三样都是**契约**，改动的后果不是崩溃而是"调用方拿到的东西悄悄变少了"
（对应的老 bug 是 ``bg-raised`` 被删后按钮静默没底色）。所以每条裁剪都
正反两面断言：该留的必须在，该省的必须没有。
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from traceview.api import routes_mcp, serializers, services
from traceview.model import Element, TargetResult, View

# ---------------------------------------------------------------------------
# 造视图
# ---------------------------------------------------------------------------


def _elem(i, tag, *, sel=None, text="", depth=1, frame="frame@main", **kw):
    return Element(
        i=i,
        tag=tag,
        depth=depth,
        sel=sel or f"{tag}.c{i}",
        frame_id=frame,
        text=text,
        **kw,
    )


def _view(mode, elements, *, target=None, text=None):
    return View(
        trace_id=1,
        frame_id="frame@main",
        seq=7,
        phase="after",
        viewport={"w": 1280, "h": 800},
        frames=[{"frame_id": "frame@main", "is_main": True, "seq": 7}],
        action={"seq_no": 3, "method": "click", "title": "Click"},
        target=target or TargetResult(),
        elements=elements,
        text=text if text is not None else ["登录"],
        total_elements=len(elements),
        mode=mode,
    )


# ---------------------------------------------------------------------------
# lite：元素裁剪
# ---------------------------------------------------------------------------


def test_lite_drops_structure_fields_keeps_locator():
    sub = _elem(
        9, "button", sel="button.确定", text="确定", depth=12,
        parent_i=3, nth=2, path=("div.shell", "div.modal"),
        attrs={"class": "btn", "placeholder": "请输入"},
    )
    d = serializers.element_to_dict(sub, lite=True, home_frame="frame@main")
    assert set(d) == {"i", "tag", "depth", "sel", "text", "attrs"}
    # sel 是唯一能直接用的定位串，必须原样（含 uniquify 补的 nth）
    assert d["sel"] == "button.确定"
    assert d["attrs"] == {"placeholder": "请输入"}, "只保留 sel 里没有的那几个属性"


def test_full_keeps_structure_fields():
    sub = _elem(
        9, "button", sel="button.确定", text="确定",
        parent_i=3, nth=2, path=("div.shell",), attrs={"class": "btn"},
    )
    d = serializers.element_to_dict(sub)
    for key in ("parent_i", "nth", "path", "attrs", "frame"):
        assert key in d, f"full 模式必须保留 {key}"


def test_lite_omits_repeated_frame_but_keeps_cross_frame():
    """★ 每元素都写一遍 frame（64 字符）占元素体积 11%，而一页里 99% 是同一个值。"""
    same = _elem(1, "a", sel="a.x", frame="frame@main")
    other = _elem(2, "a", sel="a.y", frame="frame@child")

    assert "frame" not in serializers.element_to_dict(same, lite=True, home_frame="frame@main")
    assert serializers.element_to_dict(other, lite=True, home_frame="frame@main")["frame"] == "frame@child"


def test_lite_recurses_into_iframe_children_and_keeps_mount_point():
    child = _elem(5, "input", sel='input[name="q"]', text="", frame="frame@child")
    iframe = _elem(
        4, "iframe", sel="iframe.embed", frame="frame@main",
        child_frame="frame@child", children=[child],
    )
    d = serializers.element_to_dict(iframe, lite=True, home_frame="frame@main")
    assert d["frame_id"] == "frame@child", "iframe 容器必须给出要进去的帧"
    assert d["children"][0]["sel"] == 'input[name="q"]'
    assert d["children"][0]["frame"] == "frame@child", "子帧元素必须能区分来源"

    lite_child = serializers.element_to_dict(child, lite=True, home_frame="frame@child")
    assert "frame" not in lite_child


# ---------------------------------------------------------------------------
# lite：视图裁剪
# ---------------------------------------------------------------------------


def _target_on(elements, i):
    return TargetResult(found=True, layer="after_target", element_index=i,
                        tag=elements[i].tag, text=elements[i].text)


def test_lite_view_drops_text_blocks_and_frames():
    els = [_elem(0, "button", text="登录"), _elem(1, "input", text="")]
    lite = serializers.view_to_dict(_view("lite", els, target=_target_on(els, 1)))

    assert "text" not in lite, "小页面上文本块占 80%，定位用不到"
    assert "frames" not in lite, "帧清单与元素上的 frame 字段重复"
    assert "has_more" not in lite
    assert {"trace_id", "frame_id", "seq", "phase", "viewport", "action",
            "target", "elements", "total_elements", "returned"} == set(lite)


def test_full_view_keeps_text_blocks():
    els = [_elem(0, "button", text="登录")]
    full = serializers.view_to_dict(_view("full", els, target=_target_on(els, 0)))
    assert full["text"] == ["登录"]
    assert "frames" in full


def test_lite_target_carries_usable_locator():
    """调用方应该能直接拿 target.sel 用，不必按 i 回 elements[] 反查。"""
    els = [_elem(0, "button", text="登录"), _elem(1, "span", text="企业")]
    lite = serializers.view_to_dict(_view("lite", els, target=_target_on(els, 1)))
    assert lite["target"]["sel"] == els[1].sel
    assert lite["target"]["i"] == 1


def test_target_sel_is_found_through_iframe_children():
    """i 在跨帧合并后是全局唯一的，反查必须递归进 children。"""
    child = _elem(9, "span", sel="span.企业", text="企业", frame="frame@child")
    iframe = _elem(3, "iframe", frame="frame@main", child_frame="frame@child",
                   children=[child])
    target = TargetResult(found=True, layer="after_target", element_index=9,
                          tag="span", text="企业")
    d = serializers.view_to_dict(_view("lite", [iframe], target=target))
    assert d["target"]["sel"] == "span.企业"


def test_index_by_i_covers_nested():
    child = _elem(9, "a", frame="frame@child")
    parent = _elem(0, "iframe", child_frame="frame@child", children=[child])
    idx = serializers.index_by_i([parent])
    assert sorted(idx) == [0, 9]


# ---------------------------------------------------------------------------
# /context 的差异摘要
# ---------------------------------------------------------------------------


def test_diff_reports_added_removed_and_text_change():
    before = _view("full", [
        _elem(0, "button", sel="button.login", text="登录"),
        _elem(1, "div", sel="div.tip", text="旧提示"),
        _elem(2, "a", sel="a.old", text="要消失"),
    ])
    after = _view("full", [
        _elem(0, "button", sel="button.login", text="登录中…"),
        _elem(1, "div", sel="div.tip", text="新提示"),
        _elem(3, "a", sel="a.new", text="新出现"),
    ])
    d = services.diff_views(before, after)

    assert d["ok"] is True
    assert d["counts"] == {"before": 3, "after": 3}
    assert [e["sel"] for e in d["added"]] == ["a.new"]
    assert [e["sel"] for e in d["removed"]] == ["a.old"]
    changed = {c["sel"]: (c["from"], c["to"]) for c in d["text_changed"]}
    assert changed == {"button.login": ("登录", "登录中…"), "div.tip": ("旧提示", "新提示")}


def test_diff_missing_side_is_not_ok():
    d = services.diff_views(None, _view("full", [_elem(0, "a")]))
    assert d["ok"] is False
    assert d["reason"] == "no_before_snapshot"

    d = services.diff_views(_view("full", [_elem(0, "a")]), None)
    assert d["reason"] == "no_after_snapshot"


def test_diff_truncates_but_reports_remainder():
    before = _view("full", [_elem(0, "a", sel="a.keep", text="x")])
    after = _view("full", [_elem(0, "a", sel="a.keep", text="x")]
                  + [_elem(n, "b", sel=f"b.{n}") for n in range(1, 8)])
    d = services.diff_views(before, after, limit=3)
    assert len(d["added"]) == 3
    assert d["truncated"]["added"] == 4


def test_diff_reaches_into_iframe_children():
    """before 里没有 iframe 内容、after 里有 → 子帧元素必须算进 added，
    否则"点了按钮弹出一个 iframe"这种最常见的变化会被完全漏报。"""
    child = _elem(9, "span", sel="span.modal", text="确认", frame="frame@child")
    iframe = _elem(3, "iframe", frame="frame@main", child_frame="frame@child",
                   children=[child])
    d = services.diff_views(_view("full", []), _view("full", [iframe]))
    assert [e["sel"] for e in d["added"]] == ["iframe.c3", "span.modal"]


# ---------------------------------------------------------------------------
# /mcp/ai 契约
# ---------------------------------------------------------------------------


def test_manifest_lists_tools_with_schema():
    d = routes_mcp.list_tools()
    names = [t["name"] for t in d["tools"]]
    assert names == [
        "list_steps", "get_view", "get_step_context", "get_screenshot",
        "list_network_requests", "get_network_request", "trace_upload",
        "list_pages", "get_page", "annotate_element", "get_region_screenshot",
        "compare_snapshots", "get_locator_candidates", "verify_locators",
    ]
    for tool in d["tools"]:
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        # 例外：这两类工具**本来就没有必填参数**，不是漏写。
        #  - trace_upload：url / path 二选一，JSON Schema 表达不了"至少给一个"，
        #    由实现里报 422；
        #  - list_pages：纯目录入口，"一个参数都不给"就是"列全部"。
        if tool["name"] not in ("trace_upload", "list_pages"):
            assert schema["required"], f"{tool['name']} 必须声明必填参数"
            for arg in schema["required"]:
                assert arg in schema["properties"]
        assert tool["description"], "描述是 LLM 选工具的唯一依据，不能空"


def test_get_view_defaults_to_lite():
    """MCP 侧默认必须是 lite —— 完整视图 89KB，一次调用吃掉半个上下文。"""
    schema = routes_mcp._TOOLS["get_view"]["inputSchema"]
    mode = schema["properties"]["mode"]
    assert mode["default"] == "lite"
    assert set(mode["enum"]) == {"lite", "full", "interactive"}


def test_step_context_defaults_to_no_views():
    schema = routes_mcp._TOOLS["get_step_context"]["inputSchema"]
    assert schema["properties"]["include_views"]["default"] is False


def test_unknown_tool_is_404():
    with pytest.raises(HTTPException) as exc:
        routes_mcp.call_tool(routes_mcp.ToolCall(tool="nope", arguments={}))
    assert exc.value.status_code == 404
    assert exc.value.detail["error"] == "unknown_tool"


def test_bad_argument_names_the_argument():
    with pytest.raises(HTTPException) as exc:
        routes_mcp.call_tool(routes_mcp.ToolCall(tool="get_view", arguments={"trace_id": "abc"}))
    assert exc.value.status_code == 422
    assert exc.value.detail["argument"] == "trace_id"


def test_bad_enum_lists_allowed_values():
    with pytest.raises(HTTPException) as exc:
        routes_mcp.call_tool(
            routes_mcp.ToolCall(
                tool="get_view", arguments={"trace_id": 1, "mode": "tiny"}
            )
        )
    assert exc.value.status_code == 422
    assert "lite" in exc.value.detail["expect"]


def test_step_brief_omits_redundant_and_empty_fields():
    row = {
        "trace_id": 1, "seq_no": 4, "action_key": "call@9", "call_id": "call@9",
        "class": "Frame", "method": "click", "title": "Click",
        "frame_id": "frame@x", "page_url": "https://a/b", "selector": "button.go",
        "point_x": None, "point_y": None, "start_ms": 100.0, "end_ms": 120.0,
        "duration_ms": 20.0, "error": None, "input_value": None, "noise": 0,
    }
    brief = routes_mcp._step_brief(row)
    for dropped in ("trace_id", "call_id", "noise", "start_ms", "end_ms", "error",
                    "input_value", "point", "frame_id"):
        assert dropped not in brief, f"{dropped} 是恒等或空值，不该计费"
    assert brief["action_key"] == "call@9"
    assert brief["page_url"] == "https://a/b"
    assert brief["duration_ms"] == 20.0


# ---------------------------------------------------------------------------
# 日志合并
# ---------------------------------------------------------------------------


def _log(seq, message, *, time=1.0, level="", detail=None):
    return {
        "trace_id": 1, "seq": seq, "kind": "log", "call_id": "call@9",
        "time": time, "level": level, "message": message, "detail": detail,
    }


def test_logs_brief_merges_repeats_and_drops_constant_fields():
    rows = [
        _log(1, "waiting for locator", time=10.0),
        _log(2, "waiting for locator", time=10.5),
        _log(3, "done", time=11.0, detail="x"),
    ]
    out = routes_mcp._logs_brief(rows)

    assert [r["message"] for r in out] == ["waiting for locator", "done"]
    assert out[0]["times"] == 2
    assert out[0]["time"] == 10.0, "保留首次出现时间，先后关系不能丢"
    assert out[1]["times"] == 1
    # 恒等字段（trace_id / call_id / kind / seq）一律不输出
    assert set(out[0]) == {"time", "message", "times"}
    assert out[1]["detail"] == "x"


def test_logs_brief_truncates_long_messages():
    long_message = "x" * 5000
    out = routes_mcp._logs_brief([_log(1, long_message)])
    assert len(out[0]["message"]) == routes_mcp._LOG_MESSAGE_MAX


def test_logs_brief_keeps_same_message_with_different_level():
    rows = [_log(1, "boom", level="error"), _log(2, "boom", level="warning")]
    out = routes_mcp._logs_brief(rows)
    assert [r["level"] for r in out] == ["error", "warning"]
