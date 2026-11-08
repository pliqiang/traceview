"""构造病态 trace.zip —— 现状测试永远没覆盖的形态。

现状 1777 个测试全绿却漏掉全部主线缺陷，根因就是夹具失真：
自造的迷你 trace 格式永远"刚好正确"，而真实 Playwright trace 的关键特征
（同 call 同 phase 重复快照、紧凑引用、enter-frame）一条都没有。

这里每个构造函数对应一条**曾经导致错误结果**的形态。
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path


def _line(**kw) -> str:
    return json.dumps(kw, ensure_ascii=False)


def _snap(call_id: str, name: str, frame_id: str, html, *, main: bool = True, page="page@p1", url="https://x.test/", ts=1.0) -> dict:
    return {
        "type": "frame-snapshot",
        "snapshot": {
            "callId": call_id, "snapshotName": name, "frameId": frame_id,
            "pageId": page, "frameUrl": url, "isMainFrame": main,
            "html": html, "timestamp": ts, "wallTime": int(ts * 1000),
            "viewport": {"width": 1280, "height": 720},
        },
    }


def build_zip(
    dest: Path,
    *,
    chunks: dict[str, list[dict]] | None = None,
    extra_entries: dict[str, bytes] | None = None,
) -> Path:
    chunks = chunks or {"trace.trace": []}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as z:
        for name, events in chunks.items():
            z.writestr(name, "\n".join(_line(**e) for e in events) + "\n")
        for name, data in (extra_entries or {}).items():
            z.writestr(name, data)
    return dest


# ---------------------------------------------------------------------------
# 7 种病态形态
# ---------------------------------------------------------------------------


def repeated_input_snapshots(dest: Path, *, repeats: int = 81) -> Path:
    """★ 形态 1：同一 call 同一 phase 有 N 条快照（实测真实 trace 里 81 条）。

    现状的 ``UNIQUE(trace_key, action_key, phase, frame_id)`` 会把 81 条
    覆盖成 1 条；新实现用 ``(frame_id, seq)`` 应保留全部。
    """
    events: list[dict] = [
        {"type": "before", "callId": "call@1", "class": "Frame", "method": "fill",
         "params": {"selector": "#name"}, "pageId": "page@p1", "startTime": 1.0},
    ]
    html = ["HTML", {}, ["BODY", {}, ["INPUT", {"id": "name"}, "v0"]]]
    events.append(_snap("call@1", "before@call@1", "frame@f1", html, ts=1.0))
    for i in range(repeats):
        events.append(_snap("call@1", f"input@call@1", "frame@f1", html, ts=2.0 + i * 0.1))
    events.append({"type": "after", "callId": "call@1", "endTime": 3.0})
    events.append(_snap("call@1", "after@call@1", "frame@f1", html, ts=20.0))
    return build_zip(dest, chunks={"trace.trace": events})


def iframe_target(dest: Path) -> Path:
    """★ 形态 2：目标元素在 iframe 内（实测 trace 2 有 62% 的 action 如此）。"""
    main_html = [
        "HTML", {}, ["BODY", {},
                     ["DIV", {"id": "root"},
                      ["IFRAME", {"src": "/snapshot/frame@child1"}]],
                     ["BUTTON", {"id": "outer"}, "外层按钮"]],
    ]
    child_html = ["HTML", {}, ["BODY", {}, ["BUTTON", {"id": "inner"}, "内层按钮"]]]
    events: list[dict] = [
        {"type": "before", "callId": "call@1", "class": "Frame", "method": "click",
         "params": {"selector": 'xpath=//div[@id="root"]/iframe >> internal:control=enter-frame >> #inner'},
         "pageId": "page@p1", "startTime": 1.0},
        _snap("call@1", "before@call@1", "frame@main", main_html, main=True, ts=1.0),
        _snap("call@1", "before@call@1", "frame@child1", child_html, main=False,
              url="https://x.test/child", ts=1.0),
        {"type": "after", "callId": "call@1", "endTime": 2.0},
        _snap("call@1", "after@call@1", "frame@main", main_html, main=True, ts=2.0),
        _snap("call@1", "after@call@1", "frame@child1", child_html, main=False,
              url="https://x.test/child", ts=2.0),
    ]
    return build_zip(dest, chunks={"trace.trace": events})


def playwright_target_marker(dest: Path, *, with_marker: bool = True) -> Path:
    """★ 形态 3：快照节点带 / 不带 ``__playwright_target__``。"""
    btn_attrs = {"id": "go"}
    if with_marker:
        btn_attrs["__playwright_target__"] = ""
    html = ["HTML", {}, ["BODY", {}, ["BUTTON", btn_attrs, "去"]]]
    events: list[dict] = [
        {"type": "before", "callId": "call@1", "class": "Frame", "method": "click",
         "params": {"selector": "#go"}, "pageId": "page@p1", "startTime": 1.0},
        {"type": "after", "callId": "call@1", "endTime": 2.0},
        _snap("call@1", "after@call@1", "frame@f1", html, ts=2.0),
    ]
    return build_zip(dest, chunks={"trace.trace": events})


def multi_chunk(dest: Path) -> Path:
    """★ 形态 4：多 chunk 文件（``trace.trace`` + ``trace-1`` + ``trace-2`` + ``trace-10``）。

    现状用 ``sorted()`` 会把 ``trace-10`` 排在 ``trace-2`` 之前。
    """
    chunks: dict[str, list[dict]] = {}
    for idx, name in enumerate(["trace.trace", "trace-1.trace", "trace-2.trace", "trace-10.trace"]):
        call = f"call@{idx + 1}"
        chunks[name] = [
            {"type": "before", "callId": call, "class": "Frame", "method": "click",
             "params": {"selector": f"#b{idx}"}, "pageId": "page@p1",
             "startTime": float(idx + 1)},
            _snap(call, f"after@{call}", "frame@f1",
                  ["HTML", {}, ["BODY", {}, ["BUTTON", {"id": f"b{idx}"}, str(idx)]]],
                  ts=float(idx + 1)),
            {"type": "after", "callId": call, "endTime": float(idx + 1) + 0.5},
        ]
    return build_zip(dest, chunks=chunks)


def no_frame_id_in_before(dest: Path) -> Path:
    """★ 形态 5：``before`` 事件**不带** frameId（实测 42/42 都如此）。

    frame_id 只能靠 ``pageId → isMainFrame=1 的帧`` 推导。
    """
    html = ["HTML", {}, ["BODY", {}, ["A", {"id": "link"}, "点我"]]]
    events: list[dict] = [
        {"type": "before", "callId": "call@1", "class": "Frame", "method": "click",
         "params": {"selector": "#link"}, "pageId": "page@p1", "startTime": 1.0},
        _snap("call@1", "after@call@1", "frame@main", html, main=True, ts=1.0),
        {"type": "after", "callId": "call@1", "endTime": 2.0},
    ]
    return build_zip(dest, chunks={"trace.trace": events})


def same_name_across_frames(dest: Path) -> Path:
    """★ 形态 6：同名快照跨主帧 + 2 子帧（实测最多 3 处同名）。

    这是 ``(trace_key, snapshot_name)`` 不唯一的来源，也是
    "按名字反查帧"会歧义的原因。
    """
    main_html = ["HTML", {}, ["BODY", {},
                              ["IFRAME", {"src": "/snapshot/frame@c1"}],
                              ["IFRAME", {"src": "/snapshot/frame@c2"}],
                              ["BUTTON", {"id": "m"}, "主"]]]
    child_html = ["HTML", {}, ["BODY", {}, ["DIV", {"id": "c"}, "子"]]]
    events: list[dict] = [
        {"type": "before", "callId": "call@1", "class": "Frame", "method": "click",
         "params": {"selector": "#m"}, "pageId": "page@p1", "startTime": 1.0},
        {"type": "after", "callId": "call@1", "endTime": 2.0},
        _snap("call@1", "after@call@1", "frame@main", main_html, main=True, ts=2.0),
        _snap("call@1", "after@call@1", "frame@c1", child_html, main=False, ts=2.0),
        _snap("call@1", "after@call@1", "frame@c2", child_html, main=False, ts=2.0),
    ]
    return build_zip(dest, chunks={"trace.trace": events})


def big_snapshot_full_tree(dest: Path, *, snapshots: int = 6, filler: int = 4000) -> Path:
    """★ 形态 7：大快照全量树（每个 ~几百 KB，无 delta）。

    对应实测的 ``ab005b51``：trace.trace 106MB、15 个 ~7MB 全量树快照，
    未压缩落盘 6.43x zip；分层 gzip 后 2.00x。
    """
    def full(i: int) -> list:
        rows = [
            ["DIV", {"class": f"row-{i}-{j}", "id": f"r{i}-{j}"}, f"文本{i}-{j}"]
            for j in range(filler)
        ]
        return ["HTML", {}, ["BODY", {}, ["DIV", {"id": f"app{i}"}, *rows]]]

    events: list[dict] = []
    for i in range(snapshots):
        call = f"call@{i + 1}"
        events.append({"type": "before", "callId": call, "class": "Frame", "method": "click",
                       "params": {"selector": f"#r{i}-0"}, "pageId": "page@p1",
                       "startTime": float(i + 1)})
        events.append(_snap(call, f"after@{call}", "frame@f1", full(i), ts=float(i + 1)))
        events.append({"type": "after", "callId": call, "endTime": float(i + 1) + 0.5})
    return build_zip(dest, chunks={"trace.trace": events})


def logs_and_console(dest: Path) -> Path:
    """形态 8：``log`` / ``console`` / ``dialog`` 事件（现状 log 全丢）。"""
    html = ["HTML", {}, ["BODY", {}, ["DIV", {"id": "x"}, "内容"]]]
    events: list[dict] = [
        {"type": "before", "callId": "call@1", "class": "Frame", "method": "click",
         "params": {"selector": "#x"}, "pageId": "page@p1", "startTime": 1.0},
        {"type": "log", "callId": "call@1", "time": 1.5,
         "message": 'waiting for locator("#x").first to be visible'},
        {"type": "log", "callId": "call@1", "time": 1.6,
         "message": '  locator resolved to visible <div id="x">内容</div>'},
        {"type": "console", "messageType": "error", "text": "boom",
         "args": [{"preview": "x"}], "location": {"url": "https://x.test/", "lineNumber": 3},
         "time": 1.7, "pageId": "page@p1"},
        {"type": "event", "class": "BrowserContext", "method": "dialog",
         "params": {"type": "alert", "message": "hi", "defaultValue": ""}, "time": 1.8},
        {"type": "after", "callId": "call@1", "endTime": 2.0},
        _snap("call@1", "after@call@1", "frame@f1", html, ts=2.0),
    ]
    return build_zip(dest, chunks={"trace.trace": events})


def broken_json_and_oversize(dest: Path) -> Path:
    """形态 9：坏 JSON 行 + 超长行（防炸）。"""
    html = ["HTML", {}, ["BODY", {}, ["DIV", {"id": "ok"}, "ok"]]]
    good = [
        _line(type="before", callId="call@1", **{"class": "Frame"}, method="click",
              params={"selector": "#ok"}, pageId="page@p1", startTime=1.0),
        _line(**{"type": "after", "callId": "call@1", "endTime": 2.0}),
        _line(**{"type": "frame-snapshot", "snapshot": {
            "callId": "call@1", "snapshotName": "after@call@1", "frameId": "frame@f1",
            "pageId": "page@p1", "isMainFrame": True, "html": html,
            "timestamp": 2.0, "wallTime": 2000,
        }}),
    ]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("trace.trace", "\n".join(good) + "\n"
                   + '{"type": "before", "callId": ' + "\n"      # 坏 JSON
                   + '{"type":"log","message":"' + "x" * 5000 + '"}\n')
    return dest


ALL_BUILDERS = [
    repeated_input_snapshots,
    iframe_target,
    playwright_target_marker,
    multi_chunk,
    no_frame_id_in_before,
    same_name_across_frames,
    big_snapshot_full_tree,
    logs_and_console,
    broken_json_and_oversize,
]
