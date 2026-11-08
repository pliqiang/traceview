"""解析层测试：9 种病态形态各一条断言。

每个测试都对应"现状会出错"的场景，而不是"代码能跑通"。
"""
from __future__ import annotations

import json
import zipfile

import pytest

import fixtures as make_zip
from traceview.parse import events
from traceview.parse.zip_reader import open_zip, trace_chunks


def _parse(path):
    z = open_zip(path)
    try:
        return events.parse(z, path.stem)
    finally:
        z.close()


def test_repeated_input_snapshots_all_kept(tmp_path):
    """★ 形态 1：81 条同名 input 快照必须**全部**保留。

    现状 UNIQUE(trace_key, action_key, phase, frame_id) 会压成 1 条（实测
    真实 trace 240 条丢 78 条）。新实现身份是 (frame_id, seq)。
    """
    path = make_zip.repeated_input_snapshots(tmp_path / "a.zip", repeats=81)
    result = _parse(path)
    phases = [r.phase for r in result.snapshots]
    assert phases.count("input") == 81, f"input 快照应保留 81 条，实际 {phases.count('input')}"
    # 身份唯一
    keys = {(r.frame_id, r.seq) for r in result.snapshots}
    assert len(keys) == len(result.snapshots)


def test_iframe_child_frame_and_parent_link(tmp_path):
    """★ 形态 2：子帧存在且父子关系正确。"""
    path = make_zip.iframe_target(tmp_path / "b.zip")
    result = _parse(path)
    ids = {f.frame_id for f in result.frames}
    assert {"frame@main", "frame@child1"} <= ids
    child = next(f for f in result.frames if f.frame_id == "frame@child1")
    assert child.parent_frame_id == "frame@main"
    assert child.is_main is False


def test_multi_chunk_numeric_order(tmp_path):
    """★ 形态 4：chunk 必须按数值序（trace-10 不能在 trace-2 前）。"""
    path = make_zip.multi_chunk(tmp_path / "c.zip")
    with zipfile.ZipFile(path) as z:
        names = trace_chunks(z)
    assert names == ["trace.trace", "trace-1.trace", "trace-2.trace", "trace-10.trace"]
    result = _parse(path)
    # seq_no 按 start_ms 排，四步都应在
    assert len(result.actions) == 4


def test_frame_id_derived_from_page_id(tmp_path):
    """★ 形态 5：before 无 frameId 时，靠 pageId 推导（实测真实数据 41/42）。"""
    path = make_zip.no_frame_id_in_before(tmp_path / "d.zip")
    result = _parse(path)
    assert result.actions[0]["frame_id"] == "frame@main"


def test_log_events_parsed(tmp_path):
    """★ 形态 8：log 事件必须入库（现状一条不进）。"""
    path = make_zip.logs_and_console(tmp_path / "e.zip")
    result = _parse(path)
    kinds = [e["kind"] for e in result.events]
    assert kinds.count("log") == 2
    assert kinds.count("console") == 1
    assert kinds.count("dialog") == 1
    assert any("locator resolved" in e["message"] for e in result.events if e["kind"] == "log")


def test_console_args_truncated(tmp_path):
    """console args 最多 10 个 / preview 最多 500 字符（防爆内存）。"""
    args = [{"preview": "p" * 2000} for _ in range(20)]
    path = make_zip.build_zip(tmp_path / "f.zip", chunks={"trace.trace": [
        {"type": "console", "messageType": "log", "text": "t", "args": args,
         "location": {"url": "u"}, "time": 1.0, "pageId": "p"},
    ]})
    result = _parse(path)
    detail = json.loads(result.events[0]["detail"])
    assert len(detail["args"]) == 10
    assert len(detail["args"][0]["preview"]) == 500


def test_broken_json_does_not_abort(tmp_path):
    """★ 形态 9：坏 JSON 行应跳过并记 warning，不中断解析。"""
    path = make_zip.broken_json_and_oversize(tmp_path / "g.zip")
    result = _parse(path)
    assert len(result.actions) == 1
    assert result.snapshots, "坏行不应让整个解析失败"
    assert result.warnings, "坏 JSON 必须有 warning"


def test_noise_classification(tmp_path):
    """噪声只标恒噪声；断言类动作不标（实测 50% vs 15% 的取舍）。"""
    events_list: list[dict] = []
    for idx, method in enumerate(
        ["waitForTimeout", "screenshot", "click", "waitForSelector", "isVisible"]
    ):
        events_list.append({
            "type": "before", "callId": f"call@{idx}", "class": "Frame",
            "method": method, "params": {}, "pageId": "page@p1",
            "startTime": float(idx),
        })
    path = make_zip.build_zip(tmp_path / "h.zip", chunks={"trace.trace": events_list})
    result = _parse(path)
    by_method = {a["method"]: a["noise"] for a in result.actions}
    assert by_method["waitForTimeout"] == 1
    assert by_method["screenshot"] == 1
    assert by_method["click"] == 0
    assert by_method["waitForSelector"] == 0, "断言类动作不判噪声"
    assert by_method["isVisible"] == 0


def test_input_seqs_collected_from_snapshots(tmp_path):
    """★ input_seqs 应来自**全部** input 快照，而不只是 input 事件的字段。"""
    path = make_zip.repeated_input_snapshots(tmp_path / "i.zip", repeats=5)
    result = _parse(path)
    action = result.actions[0]
    assert len(action["input_seqs"]) == 5


def test_missing_trace_file_raises(tmp_path):
    from traceview.model import ParseError

    dest = tmp_path / "j.zip"
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("readme.txt", "nothing")
    z = open_zip(dest)
    with pytest.raises(ParseError):
        events.parse(z, "k")
    z.close()
