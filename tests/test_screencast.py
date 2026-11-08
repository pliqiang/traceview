"""screencast 截图：抽帧、对时、挑帧。

这些断言守的是"给人/给 AI 看的那一屏对不对"，而不是"函数跑通了"：
挑错帧的后果是**画面是操作之后的状态却当成操作前**，比没有截图更误导。
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from traceview.parse import screencast


def _frame(ts: float, name: str = "f.jpeg", w: int = 1920, h: int = 960) -> dict:
    return {"ts": ts, "name": name, "width": w, "height": h}


# ---------------------------------------------------------------------------
# 挑帧
# ---------------------------------------------------------------------------


def test_pick_nearest_goes_to_the_closest_frame():
    frames = [_frame(100), _frame(200), _frame(300)]
    assert screencast.pick_frame(frames, 210)["ts"] == 200
    assert screencast.pick_frame(frames, 299)["ts"] == 300


def test_pick_nearest_can_look_forward():
    """实测 call@85：动作完成于 35030ms，最近帧在 35095ms（+64ms）。

    那一帧里"企业"已经选中——正是要的状态。所以默认允许往后取，
    不能死守"只取之前的帧"。
    """
    frames = [_frame(34524), _frame(35095)]
    picked = screencast.pick_frame(frames, 35030.8)
    assert picked["ts"] == 35095
    assert screencast.delta_ms(picked, 35030.8) == 64.2


def test_pick_before_never_takes_a_later_frame():
    """before 相位绝不能取到操作之后才画的帧。"""
    frames = [_frame(100), _frame(200), _frame(300)]
    picked = screencast.pick_frame(frames, 250, mode="before")
    assert picked["ts"] == 200


def test_pick_before_falls_back_to_first_when_all_later():
    frames = [_frame(400), _frame(500)]
    assert screencast.pick_frame(frames, 100, mode="before")["ts"] == 400


def test_pick_without_target_takes_last():
    frames = [_frame(100), _frame(900)]
    assert screencast.pick_frame(frames, None)["ts"] == 900


def test_pick_empty_is_none():
    assert screencast.pick_frame([], 100) is None
    assert screencast.delta_ms(_frame(1), None) is None


# ---------------------------------------------------------------------------
# 抽帧
# ---------------------------------------------------------------------------


def _zip_with(lines: list[str]) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("trace.trace", "\n".join(lines) + "\n")
    buf.seek(0)
    return zipfile.ZipFile(buf)


def test_iter_frames_reads_screencast_only():
    lines = [
        json.dumps({"type": "before", "callId": "call@1", "startTime": 1.0}),
        json.dumps({"type": "frame-snapshot", "snapshotName": "before@call@1"}),
        json.dumps({"type": "screencast-frame", "sha1": "a.jpeg", "width": 1920,
                    "height": 960, "timestamp": 12.5}),
        # 名字里带 screencast-frame 但不是事件：不能被当成帧
        json.dumps({"type": "log", "message": "screencast-frame ignored"}),
        json.dumps({"type": "screencast-frame", "sha1": "b.jpeg", "width": 1280,
                    "height": 720, "timestamp": 20.0}),
    ]
    with _zip_with(lines) as z:
        frames = screencast.list_frames(z)
    assert [f["name"] for f in frames] == ["a.jpeg", "b.jpeg"]
    assert frames[0] == {"ts": 12.5, "name": "a.jpeg", "width": 1920, "height": 960}


def test_iter_frames_skips_broken_lines_without_dying():
    lines = [
        "{not json",
        json.dumps({"type": "screencast-frame", "sha1": "ok.jpeg", "timestamp": 5.0}),
    ]
    with _zip_with(lines) as z:
        frames = screencast.list_frames(z)
    assert [f["name"] for f in frames] == ["ok.jpeg"]


def test_iter_frames_tolerates_missing_size():
    lines = [json.dumps({"type": "screencast-frame", "sha1": "x.jpeg", "timestamp": 1.0})]
    with _zip_with(lines) as z:
        frames = screencast.list_frames(z)
    assert frames[0]["width"] == 0 and frames[0]["height"] == 0


# ---------------------------------------------------------------------------
# MIME
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "head,want",
    [
        (b"\xff\xd8\xff\xe0", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"not-an-image", "application/octet-stream"),
    ],
)
def test_image_mime(head, want):
    from traceview.api.services import _image_mime

    assert _image_mime(head) == want


# ---------------------------------------------------------------------------
# 三个相位的取帧时刻
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phase,want",
    [
        ("before", 1000.0),
        ("after", 1400.0),
        # input 落在动作窗口**中间**：Playwright 的 input 快照是"正在输入时"的
        # DOM，用窗口端点会把它说成"操作前"或"操作后"，都不对。
        ("input", 1200.0),
    ],
)
def test_phase_timestamp(phase, want):
    from traceview.api.services import _phase_timestamp

    action = {"start_ms": 1000.0, "end_ms": 1400.0}
    assert _phase_timestamp(action, phase) == want


def test_phase_timestamp_tolerates_missing_times():
    from traceview.api.services import _phase_timestamp

    assert _phase_timestamp({}, "after") is None
    # 缺一端时 input 退化成可用的一端，而不是抛错（有的旧 trace 没记 end_ms）
    assert _phase_timestamp({"start_ms": 5.0}, "input") == 5.0
