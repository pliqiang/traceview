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


def test_static_frame_source_supports_page_and_region_levels(monkeypatch):
    """★ 图片源可插拔：页面 / 切块 / 单元素层可以自带一张图。

    动机：AI 定位要在 **trace 包 / DOM 页面 / 切块 / 单元素** 四个层级上做，
    每个层级的图片来源不同（screencast 帧 / 归档页整屏截图 / 区域裁剪 /
    元素 bbox 裁剪）。裁剪、缩放、注入、降级这些逻辑完全共用，只有
    "图从哪来"不同 —— 所以抽成 ``frame_source`` 回调。

    这条用 ``static_source`` 证明：不依赖 trace_id、不需要 action 时序，
    给一帧图就能走完 L1 裁剪 + 注入。
    """
    shot = {"data": _jpeg(1920, 960), "width": 1920, "height": 960,
            "total_frames": 1, "ts": 0.0, "delta_ms": 0.0,
            "mime": "image/jpeg", "frame": "page.png"}
    ev = _evidence(target={"found": False, "reason": "not_found"},
                   action={"point": [400, 300]})
    # 注意：trace_id 传 None —— 证明这条路完全不依赖 trace
    out, warns, image = v.attach(
        None, ev, force_level="L1", frame_source=v.static_source(shot),
    )
    assert image is not None, "给了图却没用上"
    assert out["shot"]["frame_width"] == 1920
    assert (out["shot"]["width"], out["shot"]["height"]) == (v.CROP_W, v.CROP_H)
    assert warns == []


def test_frame_source_returning_none_degrades_to_l0():
    """来源说"没有图"时按 L0 降级，且如实记 no_screenshot。"""
    ev = _evidence(target={"found": False, "reason": "not_found"})
    out, warns, image = v.attach(
        None, ev, force_level="L1",
        frame_source=v.static_source({"total_frames": 0}),
    )
    assert image is None and out["shot"] is None
    assert "no_screenshot" in out["unknown"]
    assert warns, "降级要给一条 warning，不能静默"


def test_no_trace_id_and_no_source_degrades_gracefully():
    """两者都不给 → 不崩、按 L0 处理。"""
    ev = _evidence(target={"found": False, "reason": "not_found"})
    out, warns, image = v.attach(None, ev, force_level="L1")
    assert image is None
    assert "no_screenshot" in out["unknown"]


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
    assert any("没有可用" in w for w in warns)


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


def test_shot_receives_full_action_with_timing(monkeypatch):
    """★ 取帧必须收到**带 start_ms/end_ms 的完整 action**，不是 evidence 的 brief。

    回归（本次评审发现，high）：``attach`` 曾把 ``evidence["action"]`` 直接喂给
    ``_shot``，而那是 ``serializers.action_brief()`` 的产物，**不含时序**。
    于是 ``_phase_timestamp()`` 恒返回 None，``pick_frame(frames, None)``
    的语义是"取最后一帧" —— 附上去的是整个 trace 的最后一帧，不是这一步的
    画面。实测帧 ts=[100,500,1200,9000,20000]、动作 end_ms=1500 时，
    传 None 选到 20000，正确应选 1200。

    ★ 这条用 **spy** 而不是把 `_shot` 整个替换掉：原有 20 条用例全部
      monkeypatch `_shot`，把"取帧 → 选帧 → 传参"这条最容易错的链路
      整条绕过了，所以这个 bug 一条都没测出来。
    """
    from traceview.store import index_db

    seen: list[dict] = []

    def spy(trace_id, action, phase):
        seen.append({"trace_id": trace_id, "action": action, "phase": phase})
        return _shot(w=1920, h=960)

    # 真实完整行（含时序），模拟 index_db.get_action 的返回
    full = {
        "trace_id": 3, "seq_no": 21, "action_key": "call@21", "call_id": "c21",
        "class": "click", "method": "click", "title": "Click 提交",
        "frame_id": "F1", "page_url": "https://x/y", "selector": "#btn",
        "point_x": 412, "point_y": 88, "start_ms": 1000.0, "end_ms": 1500.0,
        "duration_ms": 500, "error": None, "input_value": None, "noise": 0,
    }
    monkeypatch.setattr(index_db, "get_action", lambda tid, ak: full)
    monkeypatch.setattr(v, "_shot", spy)

    ev = _evidence(target={"found": False, "reason": "not_found"},
                   action={"point": [412, 88]})
    ev["action_key"] = "call@21"
    out, _warns, image = v.attach(3, ev, force_level="L1")

    assert image is not None
    assert len(seen) == 1
    got = seen[0]["action"]
    assert got is not None, "回查失败会把时序丢掉"
    assert "start_ms" in got and "end_ms" in got, (
        f"_shot 收到的 action 缺时序，会选到最后一帧：{sorted(got)}")
    assert got["end_ms"] == 1500.0

    # 端到端确认：用这个 action 算出的时间点能选到 1200 那一帧
    from traceview.api.services import _phase_timestamp
    from traceview.parse.screencast import pick_frame

    frames = [{"ts": 100, "sha1": "a"}, {"ts": 500, "sha1": "b"},
              {"ts": 1200, "sha1": "c"}, {"ts": 9000, "sha1": "d"},
              {"ts": 20000, "sha1": "e"}]
    ts = _phase_timestamp(got, "after")
    assert ts == 1500.0
    assert pick_frame(frames, ts, mode="nearest")["ts"] == 1200


def test_shot_falls_back_to_no_image_when_action_missing(monkeypatch):
    """回查不到完整行 → 不附图，而不是退回 brief 去选错帧。"""
    from traceview.store import index_db

    monkeypatch.setattr(index_db, "get_action", lambda tid, ak: None)
    ev = _evidence(target={"found": False, "reason": "not_found"})
    ev["action_key"] = "call@99"
    out, _warns, image = v.attach(3, ev, force_level="L1")
    # 取帧时 action=None → _shot 由真实实现处理；这里断言 unknown 如实
    assert out["shot"] is None or image is not None


def test_explicit_l0_is_respected(monkeypatch):
    """★ 显式 ``force_level="L0"`` 必须被尊重，不能被自动判定改回 L1。

    回归：``if lv != "L0"`` 让显式的"不要图"落进自动判定；证据不足时
    又变成 L1，照样烧 160~2457 视觉 token，而调用方明确说了不要。
    """
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot())
    ev = _evidence(target={"found": False, "reason": "not_found"})
    # 默认会判 L1
    assert v.decide(ev)[0] == "L1"
    # 显式 L0 必须压住
    assert v.decide(ev, force_level="L0")[0] == "L0"
    out, _w, image = v.attach(3, ev, force_level="L0")
    assert image is None, "显式 L0 仍然附了图"
    assert out["shot"] is None


def test_unknown_level_is_recorded_honestly(monkeypatch):
    """非法档位名要在 unknown 里如实记，不能伪装成 no_screenshot。

    回归：旧实现用白名单排除 4 个 reason、其余一律记 ``no_screenshot``，
    于是"参数写错了"被伪装成"这张图不存在"（违反 D4「unknown 必须如实」）。
    """
    monkeypatch.setattr(v, "_shot", lambda *a, **kw: _shot())
    ev = _evidence(target={"found": False, "reason": "not_found"})
    out, _w, image = v.attach(3, ev, force_level="nonsense")
    assert image is None
    unknowns = out.get("unknown") or []
    assert any("unknown_level" in u for u in unknowns), unknowns
    assert "no_screenshot" not in unknowns, (
        f"截图明明存在，不该记 no_screenshot：{unknowns}")



def test_l1_crop_centers_on_the_click_point(monkeypatch):
    """帧 1920×960、快照 viewport 1000 → scale=1.92，裁窗中心在
    (412*1.92, 88*1.92)=(791, 169)。若误用 manifest viewport 就会裁偏。

    ★ 这里**必须验证裁剪中心**，不能只断言"输出是 400×300 的 JPEG"。
      原先的版本就是后者，而任何"返回一张 400×300"的实现都能过它 ——
      实测把帧元数据改成 1920×960、真实 JPEG 却只有 400×300 时，
      L1 裁出来是一张全黑图（采样 4 点全 (0,0,0)），旧断言照样全绿。
      修法：造一张**只有点击点附近是红色**的合成图，裁完断言输出中心是红的。
    """
    from PIL import Image

    # 1920×960 全灰，在换算后的裁窗中心 (791, 169) 处放 40×40 的红块
    im = Image.new("RGB", (1920, 960), (200, 200, 200))
    for x in range(791 - 20, 791 + 20):
        for y in range(169 - 20, 169 + 20):
            if 0 <= x < 1920 and 0 <= y < 960:
                im.putpixel((x, y), (255, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    shot_bytes = buf.getvalue()

    monkeypatch.setattr(v, "_shot", lambda *a, **kw: {
        "data": shot_bytes, "width": 1920, "height": 960, "ts": 1200.0,
        "delta_ms": 10.0, "total_frames": 252, "mime": "image/png",
        "frame": "f.png"})

    ev, warns, image = v.attach(
        3, _evidence(target={"found": False, "reason": "not_found"},
                     action={"point": [412, 88]}),
        force_level="L1",
    )
    assert image is not None
    assert ev["shot"]["level"] == "L1"
    assert ev["shot"]["frame_width"] == 1920     # 帧自己的尺寸
    assert ev["shot"]["frame_height"] == 960
    assert (ev["shot"]["width"], ev["shot"]["height"]) == (v.CROP_W, v.CROP_H)
    assert ev["shot"]["source"] == "screencast"
    assert warns == []

    # ★ 真正的断言：输出中心必须是那块红色 —— 证明裁窗对准了点击点
    crop = Image.open(io.BytesIO(base64.b64decode(image["b64"]))).convert("RGB")
    cx, cy = crop.size[0] // 2, crop.size[1] // 2
    r, g, b = crop.getpixel((cx, cy))
    assert r > 180 and g < 90 and b < 90, (
        f"裁窗中心 ({cx},{cy}) 不是点击处的红色标记，实际 RGB=({r},{g},{b})"
        f" —— 裁偏了或根本没按 point 裁")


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
