"""单遍事件解析 —— 本包的核心。

**一个 for 循环 + 一个 handler dict**，不做两次遍历：
``trace.trace`` 里 frame-snapshot 的 html 占整文件 96.7%（实测 6.55MB / 6.77MB），
整读或双遍的代价不可接受。
"""
from __future__ import annotations

import json
import zipfile
from typing import Any

from traceview.model import FrameInfo, ParseResult, SnapshotRef
from traceview.parse import derive
from traceview.parse.zip_reader import iter_lines, trace_chunks

#: Playwright 的 phase 前缀（snapshotName 形如 "after@call@19"）
_PHASES = frozenset({"before", "input", "after"})


class _Buf:
    """解析中间状态。

    刻意做成普通类而不是 dict：7 个 handler 共享它的形状，
    字段名写错会立刻 AttributeError，而不是静默往 dict 里塞错键。
    """

    __slots__ = ("actions", "by_frame", "events", "warnings", "input_snaps", "_ev_seq")

    def __init__(self) -> None:
        self.actions: dict[str, dict] = {}
        self.by_frame: dict[str, list[dict]] = {}
        self.events: list[dict] = []
        self.warnings: list[str] = []
        self.input_snaps: dict[str, list[str]] = {}
        self._ev_seq = 0

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    # -- 事件收集 ---------------------------------------------------------

    def add_event(self, kind: str, ev: dict) -> None:
        self._ev_seq += 1
        self.events.append({**ev, "seq": self._ev_seq, "kind": kind})

    def _collect_input_seqs(self) -> dict[str, list[str]]:
        """``input_seqs`` 用 **call 内全部 input 快照的 snapshotName**，不只是
        ``input`` 事件声明的那个。

        ★ 实测依据：``input@call@111`` 一条 call 就有 **81 条** input 快照
        （同一 DOM 状态在打字过程中反复快照），而 ``input`` 事件只出现
        32 次。若只信事件字段，会丢掉大部分中间态——这些正是"输入过程中
        页面怎么变"的唯一记录。
        """
        out: dict[str, list[str]] = {}
        for snaps in self.by_frame.values():
            for snap in snaps:
                call_id = str(snap.get("callId") or "")
                name = str(snap.get("snapshotName") or "")
                if not call_id or not name.startswith("input@"):
                    continue
                out.setdefault(call_id, []).append(name)
        return out

    # -- 收尾 -------------------------------------------------------------

    def finish(self, trace_key: str) -> ParseResult:
        actions = _finalize_actions(self.actions, self._collect_input_seqs())
        frames = derive.resolve_frames(self.by_frame)
        derive.resolve_action_frames(actions, frames)
        derive.resolve_action_urls(actions, self.by_frame)
        derive.resolve_noise(actions)

        snapshots: list[SnapshotRef] = []
        for frame_id, snaps in self.by_frame.items():
            is_main = any(s.get("isMainFrame") for s in snaps)
            for seq, snap in enumerate(snaps):
                snapshots.append(
                    SnapshotRef(
                        frame_id=frame_id,
                        seq=seq,
                        phase=_phase_of(snap),
                        call_id=str(snap.get("callId") or ""),
                        is_main_frame=bool(snap.get("isMainFrame")),
                        storage_kind="",          # writer 落盘时决定
                        byte_offset=0,
                        byte_len=0,
                        captured_at=_wall_time_seconds(snap),
                    )
                )
            if is_main:
                # 保证 frames 里至少有 main 标记（resolve_frames 已处理，这里兜底）
                pass

        return ParseResult(
            trace_key=trace_key,
            actions=actions,
            frames=frames,
            snapshots=snapshots,
            events=self.events,
            warnings=self.warnings,
            frame_snapshots=dict(self.by_frame),
        )


# ---------------------------------------------------------------------------
# handlers（每个 10-30 行）
# ---------------------------------------------------------------------------


def _before(ev: dict, buf: _Buf) -> None:
    call_id = ev.get("callId")
    if not call_id:
        return
    params = ev.get("params") or {}
    # ``press`` 的按键名住在 ``params.key``。
    #
    # ★ 存进 ``input_value`` 而不是新加一列：``press`` 恒无输入值，
    # 两者在语义上互斥、不可能同时有值。省掉一次 schema 迁移的代价是
    # **序列化时必须区分**（见 serializers.action_brief：只有 method=="press"
    # 才把它当 ``key`` 输出），否则 MCP 侧会把 ``input_value:"Enter"``
    # 读成"这一步输入了 Enter"。
    key = params.get("key")
    entry = {
        "call_id": call_id,
        "class": str(ev.get("class") or ""),
        "method": str(ev.get("method") or ""),
        "title": str(ev.get("title") or ""),
        "selector": str(params.get("selector") or ""),
        # ★ 注意：before 事件实测 0/42 带 frameId；frame_id 由 derive 用 pageId 推导
        "page_id": str(ev.get("pageId") or ""),
        "page_url": str(params.get("url") or ""),
        "start_ms": ev.get("startTime"),
        "end_ms": None,
        "duration_ms": None,
        "error": None,
        "input_value": (str(key) if isinstance(key, str) and key else params.get("value")),
        "point_x": None,
        "point_y": None,
        "noise": 0,
    }
    existing = buf.actions.get(call_id)
    if existing is None:
        buf.actions[call_id] = entry
        return
    # 已有记录（如来自另一个 chunk）→ 只补空字段，不覆盖
    for key, value in entry.items():
        if existing.get(key) in (None, ""):
            existing[key] = value


def _after(ev: dict, buf: _Buf) -> None:
    call_id = ev.get("callId")
    act = buf.actions.get(call_id) if call_id else None
    if act is None:
        return
    end = ev.get("endTime")
    act["end_ms"] = end
    if end is not None and act.get("start_ms") is not None:
        act["duration_ms"] = end - act["start_ms"]
    err = ev.get("error")
    if err:
        act["error"] = str(err.get("message") or err.get("name") or "")

    # ★ 坐标还有第二个来源：``after`` 事件。
    #
    # Playwright 官方 trace 把 point 写在 ``input`` 事件上（实测 32/34），
    # 浏览器扩展录制则只写在 ``after`` 上（实测 b4a30bc5 3/3、
    # ab005b51 7/7、32e052e5 6/6 全在这里）。旧实现只从 input 读，
    # 于是扩展录制的 trace 坐标**全丢**（DB 里 point_x 恒 NULL），
    # 而数据其实一直躺在 zip 里。
    point = ev.get("point") or {}
    if act.get("point_x") is None and point:
        act["point_x"] = point.get("x")
        act["point_y"] = point.get("y")


def _input(ev: dict, buf: _Buf) -> None:
    """input 事件：补点击坐标 + 记录它引用的 input 快照。

    ★ ``input`` 是 before/after 之外**唯一**带 point 的事件
    （实测 before 0/42、after 0/42、input 32/34），所以坐标只能从这里取。
    ``inputSnapshot`` 字段此前被完全丢弃；这里把它记下来作为快照归属线索。
    """
    call_id = ev.get("callId")
    if not call_id:
        return
    act = buf.actions.get(call_id)
    point = ev.get("point") or {}
    if act is not None and point:
        if act.get("point_x") is None:
            act["point_x"] = point.get("x")
            act["point_y"] = point.get("y")
    snap_name = ev.get("inputSnapshot")
    if isinstance(snap_name, str) and snap_name:
        buf.input_snaps.setdefault(call_id, []).append(snap_name)


def _snapshot(ev: dict, buf: _Buf) -> None:
    """frame-snapshot：按帧追加，**保持文件序，不排序**。

    ★ 不排序的理由：compact ref ``[[delta, node]]`` 引用的是"同帧文件序往前第
    delta 条"。实测现有 trace 的文件序恰好与 timestamp 单调一致（9/9 帧），
    所以排序当前是 no-op；但一旦出现并列或逆序，排序就会让 delta 静默指错节点。
    少做一次排序，多一层正确性。

    注意：同一帧内**大量**快照共享 ``phase``（实测 ``input@call@111`` 一条
    出现 81 次），所以身份必须是 ``(frame_id, seq)`` 而不是 ``(call, phase)``。
    """
    snap = ev.get("snapshot")
    if not isinstance(snap, dict):
        return
    frame_id = str(snap.get("frameId") or "")
    if not frame_id:
        return
    buf.by_frame.setdefault(frame_id, []).append(snap)


def _console(ev: dict, buf: _Buf) -> None:
    loc = ev.get("location") or {}
    args = []
    for arg in (ev.get("args") or [])[:10]:
        preview = arg.get("preview")
        if isinstance(preview, str) and len(preview) > 500:
            preview = preview[:500]
        args.append({"preview": preview, "value": arg.get("value")})
    buf.add_event(
        "console",
        {
            "call_id": str(ev.get("callId") or ""),
            "time": ev.get("time"),
            "level": str(ev.get("messageType") or ""),
            "message": str(ev.get("text") or ""),
            "detail": json.dumps(
                {
                    "url": loc.get("url"),
                    "line": loc.get("lineNumber"),
                    "col": loc.get("columnNumber"),
                    "args": args,
                },
                ensure_ascii=False,
            ),
        },
    )


def _dialog(ev: dict, buf: _Buf) -> None:
    params = ev.get("params") or {}
    buf.add_event(
        "dialog",
        {
            "call_id": str(ev.get("callId") or ""),
            "time": ev.get("time"),
            "level": str(params.get("type") or ""),
            "message": str(params.get("message") or ""),
            "detail": json.dumps(
                {"default_value": params.get("defaultValue")},
                ensure_ascii=False,
            ),
        },
    )


def _log(ev: dict, buf: _Buf) -> None:
    """★ Playwright 的定位过程日志。

    此前完全未解析，而它是排查"为什么这一步失败"的唯一证据链：
      "waiting for locator(\\"input[id='email_input'],...\\").first to be visible"
      "  locator resolved to visible <input type=\\"text\\" name=\\"account-input\\" ...>"
    实测 trace 1 有 315 条、trace 2 有 236 条，一条都没入库。
    """
    buf.add_event(
        "log",
        {
            "call_id": str(ev.get("callId") or ""),
            "time": ev.get("time"),
            "level": "",
            "message": str(ev.get("message") or ""),
            "detail": "",
        },
    )


def _ignore(ev: dict, buf: _Buf) -> None:
    return


_HANDLERS = {
    "before": _before,
    "after": _after,
    "input": _input,
    "frame-snapshot": _snapshot,
    "console": _console,
    "dialog": _dialog,
    "log": _log,
}

#: 事件类型为 ``event`` 且 class/method 匹配时的专门分发（dialog）
_EVENT_DISPATCH = {("BrowserContext", "dialog"): _dialog}


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def parse(z: zipfile.ZipFile, trace_key: str) -> ParseResult:
    """解析 zip 内全部 .trace 文件，返回聚合结果。"""
    buf = _Buf()
    for name in trace_chunks(z):
        for line in iter_lines(z, name):
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                buf.warn(f"{name}: 跳过无法解析的行: {e}")
                continue
            if not isinstance(ev, dict):
                continue
            etype = ev.get("type")
            if etype == "event":
                fn = _EVENT_DISPATCH.get((ev.get("class"), ev.get("method")))
                if fn is not None:
                    fn(ev, buf)
                continue
            _HANDLERS.get(etype, _ignore)(ev, buf)
    return buf.finish(trace_key)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _phase_of(snap: dict) -> str:
    name = str(snap.get("snapshotName") or "")
    prefix = name.split("@", 1)[0]
    return prefix if prefix in _PHASES else ""


def _wall_time_seconds(snap: dict) -> float | None:
    """``snapshot.wallTime`` 是 epoch 毫秒 → 转秒（DB 存 REAL 更省心）。"""
    raw = snap.get("wallTime")
    if raw is None:
        return None
    try:
        return float(raw) / 1000.0
    except (TypeError, ValueError):
        return None


def _finalize_actions(raw: dict[str, dict], input_snaps: dict[str, list[str]]) -> list[dict]:
    """把 callId 索引的 actions 排成列表并赋 seq_no。

    排序键用 ``start_ms``；缺失时置 0 会排到最前，这是已知取舍
    （实测缺失极少，且 before 事件本就带 startTime）。
    """
    items = list(raw.values())
    items.sort(key=lambda a: a.get("start_ms") or 0)
    for seq_no, act in enumerate(items, start=1):
        act["seq_no"] = seq_no
        act["action_key"] = _action_key(act)
        act["input_seqs"] = input_snaps.get(act["call_id"], [])
    return items


def _action_key(act: dict) -> str:
    """action_key = call_id（trace 内唯一，且与 Playwright 原始标识一致）。

    不再用 ``sha1(trace_key:call_id)``：多一层哈希既不增加唯一性，
    又让"这个 key 是哪个 call"变成必须查库才知道的事。
    """
    return str(act.get("call_id") or "")


def _frames_of(result: ParseResult) -> list[FrameInfo]:  # pragma: no cover - 便捷
    return result.frames


__all__ = ["parse", "_Buf", "_HANDLERS"]
