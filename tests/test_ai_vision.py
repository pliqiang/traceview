"""``services_ai_vision``（P2-6，§7）：档位决策、裁窗、注入、降级。

★ 不连真实 screencast：``attach`` 里的 ``_shot`` 用 monkeypatch 注入
  帧字节（PIL 现造一张内存 JPEG），才能精确验证「裁窗用帧尺寸」和
  「0 帧不重试」这两条。
"""
from __future__ import annotations

import base64
import io
import json

import pytest

from traceview.api import services_ai_vision as v


def _jpeg(w: int, h: int) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (w, h), (200, 200, 200))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def _shot(*, w=1920, h=960, frames=252, ts=4991.9, delta=64.0):
    return {"data": _jpeg(w, h), "width": w, "height": h, "ts": ts,
            "delta_ms": delta, "total_frames": frames, "mime": "image/jpeg",
            "frame": "f.jpg"}


def _evidence(**kw) -> dict:
    ev = {
        "target": {"found": True, "sel": "#btn"},
        "elements_truncated": {"total": 113, "returned": 90},
        "action": {"point": [412, 88]},
        "phase_hint": "after",
        "viewport": {"w": 1000, "h": 800},
        "unknown": [],
    }
    ev.update(kw)
    return ev


# ---------------------------------------------------------------------------
# §7.4 档位决策（写死，不让人猜）
# ---------------------------------------------------------------------------


def test_default_is_l0():
    level, reason = v.decide(_evidence())
    assert level == "L0" and reason == "evidence_closed"


@pytest.mark.parametrize("reason,expected", [
    ("xpath_unsupported", "L1"), ("not_found", "L1"), ("no_selector", "L1"),
])
def test_target_failure_opens_l1(reason, expected):
    level, why = v.decide(_evidence(target={"found": False, "reason": reason}))
    assert level == expected and why == f"target_{reason}"


def test_heavy_truncation_opens_l2():
    level, why = v.decide(_evidence(
        target={"found": False, "reason": "weird"},
        elements_truncated={"total": 113, "returned": 40}))
    assert level == "L2" and why == "elements_truncated"


def test_vision_disabled_forces_l0():
    level, why = v.decide(
        _evidence(target={"found": False, "reason": "not_found"}),
        vision_enabled=False)
    assert level == "L0" and why == "vision_disabled"


def test_budget_exhausted_forces_l0():
    level, why = v.decide(
        _evidence(target={"found": False, "reason": "not_found"}),
        images_used=v.MAX_IMAGES)
    assert level == "L0" and why == "budget_exhausted"


def test_explicit_request_overrides():
    level, why = v.decide(_evidence(), force_level="L2")
    assert level == "L2" and why == "explicit_request"
    assert v.decide(_evidence(), force_level="L0")[0] == "L0"
    assert v.decide(_evidence(), force_level="nonsense")[1].startswith("unknown_level")


# ---------------------------------------------------------------------------
# §12 验收：0 帧 → L0 + no_screenshot，不重试
# ---------------------------------------------------------------------------


def test_zero_frames_is_l0_with_no_screenshot(monkeypatch):
    calls = {"n": 0}

    def fake_shot(*a, **kw):
        calls["n"] += 1
        return None

    monkeypatch.setattr(v, "_shot", fake_shot)
    ev, warns, image = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"}),
    )
    assert ev["shot"] is None and image is None
    assert "no_screenshot" in ev["unknown"]
    assert calls["n"] == 1, "0 帧不重试（不和一个不存在的资源较劲）"
    assert any("没有 screencast" in w for w in warns)


def test_zero_total_frames_also_l0(monkeypatch):
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot(frames=0))
    ev, _, image = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"}))
    assert ev["shot"] is None and image is None
    assert "no_screenshot" in ev["unknown"]


def test_vision_disabled_marks_unknown(monkeypatch):
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("vision=0 时根本不该去取帧")))
    ev, _, image = v.attach(3, _evidence(), vision_enabled=False)
    assert image is None and "vision_disabled" in ev["unknown"]


# ---------------------------------------------------------------------------
# §7.5 裁窗：只用帧尺寸，不用 manifest viewport
# ---------------------------------------------------------------------------


def test_l1_crop_uses_frame_size_and_snapshot_viewport(monkeypatch):
    """帧 1920×960、快照 viewport 1000 → scale=1.92，裁窗中心在
    (412*1.92, 88*1.92)=(791, 169)。若误用 manifest viewport 就会裁偏。
    """
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot(w=1920, h=960))
    ev, warns, image = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"}),
        force_level="L1",
    )
    assert image is not None
    assert ev["shot"]["level"] == "L1"
    assert ev["shot"]["frame_width"] == 1920     # 帧自己的尺寸
    assert ev["shot"]["frame_height"] == 960
    assert (ev["shot"]["width"], ev["shot"]["height"]) == (v.CROP_W, v.CROP_H)
    assert ev["shot"]["source"] == "screencast"
    assert base64.b64decode(image["b64"]).startswith(b"\xff\xd8")
    assert warns == []


def test_l1_without_viewport_falls_back_to_fullscreen(monkeypatch):
    """拿不准换算就退回整屏 —— 裁偏比不给图更糟（§7.5 一句话）。"""
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot(w=1920, h=960))
    ev, warns, image = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"},
                     viewport=None),
        force_level="L1",
    )
    assert image is not None
    assert ev["shot"]["width"] == 1024          # 退回 L2 整屏缩放
    assert any("退回整屏" in w for w in warns)


def test_unreliable_scale_falls_back(monkeypatch):
    """缩放比离谱（帧小、viewport 巨大）→ 退回整屏，不裁偏。"""
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot(w=100, h=100))
    ev, warns, _ = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"},
                     viewport={"w": 100000, "h": 800}),
        force_level="L1",
    )
    assert any("退回整屏" in w for w in warns)


def test_l2_and_l3_sizes(monkeypatch):
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot(w=1920, h=960))
    ev2, _, _ = v.attach(3, _evidence(), force_level="L2")
    assert ev2["shot"]["width"] == 1024
    ev3, _, _ = v.attach(3, _evidence(), force_level="L3")
    assert (ev3["shot"]["width"], ev3["shot"]["height"]) == (1920, 960)


def test_attach_does_not_mutate_input(monkeypatch):
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: None)
    original = _evidence(target={"found": False, "reason": "not_found"})
    snapshot = json.dumps(original, sort_keys=True)
    v.attach(3, original)
    assert json.dumps(original, sort_keys=True) == snapshot


# ---------------------------------------------------------------------------
# §7.6 两级协议注入：文字在前、图在后
# ---------------------------------------------------------------------------


def test_inject_no_image_is_plain_string():
    assert v.inject("claude", "hello", None) == "hello"
    assert v.inject("chatgpt", "hello", None) == "hello"


def test_inject_claude_text_before_image():
    img = {"b64": "QUJD", "mime": "image/jpeg"}
    out = v.inject("claude", "SYS", img)
    assert out[0] == {"type": "text", "text": "SYS"}
    assert out[1]["type"] == "image"
    assert out[1]["source"]["data"] == "QUJD"
    assert out[1]["source"]["media_type"] == "image/jpeg"


def test_inject_chatgpt_text_before_image():
    img = {"b64": "QUJD", "mime": "image/jpeg"}
    out = v.inject("chatgpt", "SYS", img)
    assert out[0] == {"type": "text", "text": "SYS"}
    assert out[1]["type"] == "image_url"
    assert out[1]["image_url"]["url"] == "data:image/jpeg;base64,QUJD"


# ---------------------------------------------------------------------------
# §7.7 PIL 缺失降级：不让整个分析失败
# ---------------------------------------------------------------------------


def test_no_pil_degrades_to_l0(monkeypatch):
    monkeypatch.setattr(v, "_pil", lambda: None)
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot())
    ev, warns, image = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"}),
        force_level="L1",
    )
    assert image is None and ev["shot"] is None
    assert any("PIL 不可用" in w for w in warns)
    # 关键：没有抛异常，分析能继续
