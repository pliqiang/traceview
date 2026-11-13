"""视觉输入（``api/services_ai_vision.py``，§7）。

**给，但默认关、按需开，只当消歧证据，不当主证据**（§7.1）。

三条实测理由：6 个真实样本里 3 个 screencast 帧数为 0；像素里没有 CSS，
图片产不出 selector；1920×960 一帧 ≈ 2457 视觉 token，是 12KB evidence 的一半。
所以 **evidence 是主证据，图片是消歧证据**，selector 只能来自 evidence（§7.8）。

四个档位（§7.3，按 token 从小到大）：

| 档 | 内容 | 尺寸 | ≈token |
|---|---|---|---|
| L0 | 不给图（**默认**） | — | 0 |
| L1 | 以 ``point_x/point_y`` 为中心裁 400×300 | 400×300 | ≈160 |
| L2 | 整屏缩放（长边 1024） | 1024×512 | ≈699 |
| L3 | 整屏原尺寸 | 1920×960 | ≈2457 |

★ 坐标系三个坑（§7.5，最容易错）：
1. **screencast 帧的像素尺寸 ≠ 归档 viewport**（实测 1920×960 vs 2048×1031）。
   裁剪前只用**帧自己的** ``width/height``，绝不读 ``manifest.viewport_w/h``。
2. ``point`` 是 CSS 像素；要在帧上裁窗，缩放比 = ``frame.width / 该快照 viewport.w``。
   拿不准就**退回整屏** —— 裁偏比不给图更糟（模型看着正确的位置得出错误结论）。
3. ``point`` 已含滚动，screencast 帧也是当时那一屏，两者可直接对；
   区域裁剪另算（本期不做，见下）。

★ 本期边界（按 §7.7 与"单次最多 1 张图"收敛）：
- 只走 **screencast 真实帧**，不调 ``services_shot.render``（那条要 Chromium），
  也不做元素级裁剪（冻结视图元素无 rect，§7.2 已实测）。
- §7.4 触发条件里依赖 **模型输出**的两条（``verification.status=="multi"`` /
  ``kind=="region"``）在一期不触发二次调用：那需要"出结果后再带图问一次"，
  会突破「单次 analyze 最多 1 张图」。故档位决策只看 **evidence 侧**的
  四个条件 + 前端显式请求。
- 缩放/裁剪依赖 **PIL**；缺失时降级为「不给图」+ ``warnings``，
  **不让整个分析失败**（§7.7，rebuild 依赖由环境提供，无锁文件）。
"""
from __future__ import annotations

import base64
import io
from typing import Any

from traceview.api import services
from traceview.model import NotFound
from traceview.store import index_db

#: 档位（§7.3）。L0 是默认。
LEVELS = ("L0", "L1", "L2", "L3")

#: L1 裁窗尺寸（§7.3）。以点击点为中心。
CROP_W, CROP_H = 400, 300
#: L2 整屏缩放的长边（§7.3）。
L2_LONG_EDGE = 1024

#: 单次 analyze 最多附图张数（§7.7）。
MAX_IMAGES = 1


# ---------------------------------------------------------------------------
# 档位决策（纯函数，不碰 IO —— 好测，且"写死不让人猜"）
# ---------------------------------------------------------------------------


def decide(
    evidence: dict,
    *,
    vision_enabled: bool = True,
    force_level: str = "",
    images_used: int = 0,
) -> tuple[str, str]:
    """决定给不给图、给哪一档。返回 ``(level, reason)``，L0 = 不给图。

    ``reason`` 写进 warnings / ``unknown``，让人知道**为什么**没给图 ——
    §7.4 的触发条件写死，不让人猜。

    ★ 反面清单优先于正面条件：证据已闭环 / vision=0 / 预算用尽时，
      即使正面条件命中也不开图。
    """
    if images_used >= MAX_IMAGES:
        return "L0", "budget_exhausted"
    if not vision_enabled:
        return "L0", "vision_disabled"
    if force_level:
        lv = force_level.upper()
        if lv not in LEVELS:
            return "L0", f"unknown_level:{force_level}"
        # ★ "L0" 也是显式请求，必须被尊重。旧写法 ``if lv != "L0"`` 会让
        #   显式的"不要图"落进下面的自动判定 —— 证据不足时又变成 L1，
        #   照样烧 160~2457 视觉 token，而调用方明确说了不要。
        return lv, "explicit_request"

    target = evidence.get("target") or {}
    trunc = evidence.get("elements_truncated") or {}
    total, returned = int(trunc.get("total") or 0), int(trunc.get("returned") or 0)

    # ① 证据已闭环：加图只是花钱再确认一遍（§7.4 反面清单第一条）
    if target.get("found") and target.get("sel"):
        return "L0", "evidence_closed"

    # ② 目标不确定 / XPath 不可解析 / 没命中 → 需要眼看
    reason = str(target.get("reason") or "")
    if not target.get("found") and reason in ("xpath_unsupported", "not_found", "no_selector"):
        return "L1", f"target_{reason}"

    # ③ 元素被截掉一半以上，目标可能还在图上
    if total > 0 and returned / total < 0.5:
        return "L2", "elements_truncated"

    # ④ 其余（含 found=true 但没 sel）→ 默认 L0
    return "L0", "default_off"


# ---------------------------------------------------------------------------
# 取帧 / 裁窗
# ---------------------------------------------------------------------------


def _pil():
    """惰性取 PIL；缺失返回 ``None``（§7.7 降级，不让分析失败）。"""
    try:
        from PIL import Image  # noqa: PLC0415

        return Image
    except Exception:  # noqa: BLE001
        return None


def _full_action(trace_id: int, evidence: dict) -> dict | None:
    """取这一步的**完整** action 行（含 ``start_ms`` / ``end_ms``）。

    ★ 这是"附图是不是当时那一屏"的关键。``evidence["action"]`` 是
      ``serializers.action_brief()`` 的产物，**不含 start_ms / end_ms**
      （它只给 UI 看的摘要字段）。直接把它喂给 ``services.screenshot()``
      会让 ``_phase_timestamp()`` 恒返回 ``None``，而
      ``pick_frame(frames, None)`` 的语义是**取最后一帧** ——
      于是附上去的是"整个 trace 的最后一帧"，不是这一步的画面。
      实测：帧 ts=[100,500,1200,9000,20000]、动作 end_ms=1500，
      传 None 选到 20000，正确应选 1200。除"被分析动作恰好是最后一步"
      外，所有附图都是错的时刻，而模型据此消歧必然出错（违反 §7.5 前提）。

    ★ 回查失败就返回 ``None``（= 不附图），**不退回 brief** ——
      退回 brief 等于明知会选错帧还照做，比不给图更糟。
    """
    ek = str(evidence.get("action_key") or "")
    if not ek:
        return None
    try:
        return index_db.get_action(trace_id, ek)
    except Exception:  # noqa: BLE001
        return None


def _shot(trace_id: int, action: dict | None, phase: str) -> dict | None:
    """取一帧真实 screencast。0 帧 / 资源缺失一律返回 ``None``，不重试。

    ★ 帧数为 0 时**不重试**（§7.4）：重试是和一个不存在的资源较劲，
      只会把"没有截图"伪装成"截图失败"。
    """
    try:
        return services.screenshot(trace_id, action, phase)
    except NotFound:
        return None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# 图片来源抽象（让裁剪/注入与「在哪一层分析」解耦）
# ---------------------------------------------------------------------------

#: 一个图片来源：给定 evidence，返回一帧 ``shot`` 字典或 ``None``。
#:
#: shot 必须含 ``data``（图片字节）、``width``/``height``（**该图自己的像素
#: 尺寸**，§7.5 坑 1：绝不能拿归档 manifest 的 viewport 冒充）、
#: ``total_frames``（0 表示"没有可用图"）。
#: 可选 ``ts`` / ``delta_ms`` 用于说明这一帧与动作的时间关系。
FrameSource = "Callable[[dict], dict | None]"


def screencast_source(trace_id: int) -> Any:
    """单 step 形态的图片来源：从 trace 的 screencast 取这一步那一帧。

    ★ 必须回查**完整 action 行**（含 ``start_ms``/``end_ms``）才能选对帧，
      见 :func:`_full_action` 的说明：用 evidence 里的 brief 会恒取最后一帧。
    """
    def _src(evidence: dict) -> dict | None:
        full_action = _full_action(trace_id, evidence)
        phase = str(evidence.get("phase_hint") or "after")
        return _shot(trace_id, full_action, phase)

    return _src


def static_source(shot: dict) -> Any:
    """把一帧现成的图包装成来源（页面 / 切块 / 单元素用）。

    调用方（页面或块级别的分析）自己决定图从哪来 —— 归档页渲染截图、
    区域裁剪、元素 bbox 裁剪都行 —— 本模块只负责"给定一帧怎么裁怎么发"。
    """
    def _src(_evidence: dict) -> dict | None:
        return shot

    return _src


def _crop_or_resize(
    shot: dict, level: str, point: list[Any] | None, viewport_w: int | None
) -> tuple[bytes | None, str, list[str]]:
    """裁窗 / 缩放，返回 ``(jpeg_bytes, mime, warnings)``。

    ★ **只用帧自己的 ``width/height``**（§7.5 坑 1），绝不读归档 manifest 的
      viewport。``point`` 是 CSS 像素，缩放比 = ``frame.width / viewport.w``
      （§7.5 坑 2）；**拿不准就退回整屏**，不裁偏。
    """
    Image = _pil()
    if Image is None:
        return None, "", ["PIL 不可用，视觉输入降级为不给图（分析继续）"]
    try:
        im = Image.open(io.BytesIO(shot["data"]))
        im.load()
        fw, fh = int(shot["width"]), int(shot["height"])
        if fw <= 0 or fh <= 0:
            return None, "", ["帧尺寸非法，视觉输入降级为不给图"]

        if level == "L1":
            # 换算是否可信：point 与 viewport 都必须是有效数字，且缩放比
            # 不能离谱（>4 或 <0.25 说明坐标系对不上）。任何一项不满足
            # 就退回整屏 —— 裁偏比不给图更糟。
            px, py = (point or [None, None])[:2]
            scale = None
            if (isinstance(px, (int, float)) and isinstance(py, (int, float))
                    and viewport_w and viewport_w > 0):
                s = fw / float(viewport_w)
                if 0.25 <= s <= 4:
                    scale = s
            if scale is None:
                return _resize_only(im, L2_LONG_EDGE), "image/jpeg", [
                    "点击点坐标换算不可信，退回整屏缩放（L2）而不是裁偏"
                ]
            cx, cy = int(px * scale), int(py * scale)
            left = max(0, min(fw - 1, cx - CROP_W // 2))
            top = max(0, min(fh - 1, cy - CROP_H // 2))
            right = min(fw, left + CROP_W)
            bottom = min(fh, top + CROP_H)
            # 贴边时把裁窗往回推，保证尺寸稳定是 400×300（能算准 token）
            left = max(0, right - CROP_W)
            top = max(0, bottom - CROP_H)
            im = im.convert("RGB").crop((left, top, right, bottom))
        elif level == "L2":
            return _resize_only(im, L2_LONG_EDGE), "image/jpeg", []
        elif level == "L3":
            return _resize_only(im, None), "image/jpeg", []
        else:
            return None, "", []

        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=80)
        return buf.getvalue(), "image/jpeg", []
    except Exception:  # noqa: BLE001
        return None, "", ["图片处理失败，视觉输入降级为不给图（分析继续）"]


def _resize_only(im, long_edge: int | None) -> bytes | None:
    """整屏缩放（长边约束）；``long_edge=None`` 表示原尺寸（L3）。"""
    Image = _pil()
    if Image is None:
        return None
    im = im.convert("RGB")
    if long_edge:
        w, h = im.size
        if max(w, h) > long_edge:
            r = long_edge / max(w, h)
            im = im.resize((max(1, int(w * r)), max(1, int(h * r))))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 组装 evidence.shot + 两级协议的图片注入（§7.6）
# ---------------------------------------------------------------------------


def attach(
    trace_id: int | None,
    evidence: dict,
    *,
    vision_enabled: bool = True,
    force_level: str = "",
    images_used: int = 0,
    frame_source: FrameSource | None = None,
) -> tuple[dict, list[str], dict | None]:
    """给 evidence 挂上 ``shot``，返回 ``(evidence, warnings, image_payload)``。

    ``image_payload`` 给 provider 用（§7.6 的 base64 结构由
    :func:`inject` 按协议组装）；``None`` 表示没图（L0）。

    ★ **不修改入参**：返回一份浅拷贝，避免调用方拿着被改过的 evidence
      去做确定性复核时产生"图和数不一致"的错觉。

    ★ **``frame_source`` 让本模块与「在哪一层分析」解耦**（2026-11-13）：
      原来取帧硬绑 ``trace_id + action_key → services.screenshot``，
      只适用于「单 step」这一种形态。现在四层级（trace 包 / DOM 页面 /
      切块 / 单元素）各有自己的图片来源：

      - 单 step：``screencast_source(trace_id)``（原来的行为）
      - 页面 / 切块：归档页截图（``services_shot`` 渲染后裁）
      - 单元素：同上，按元素 bbox 裁

      不传 ``frame_source`` 时按 ``trace_id`` 走原路径，老调用方不受影响。
      裁剪、缩放、协议注入、降级这些**与来源无关**的逻辑全部共用。
    """
    level, reason = decide(
        evidence, vision_enabled=vision_enabled,
        force_level=force_level, images_used=images_used,
    )
    out = dict(evidence)
    warnings: list[str] = []

    if level == "L0":
        unknown = list(out.get("unknown") or [])
        if reason == "vision_disabled":
            unknown.append("vision_disabled")
        # ★ 只有**确实取不到帧**才记 no_screenshot。旧写法用白名单排除 4 个
        #   reason、其余一律记 no_screenshot，于是 ``unknown_level:xxx`` 这类
        #   "参数写错了"被伪装成"这张图不存在"（D4 要求 unknown 必须如实，
        #   而 §7.4 的诊断口径是"0 帧不重试"—— 两者混在一起就查不动）。
        if reason.startswith("unknown_level:"):
            unknown.append(reason)
        out["unknown"] = unknown
        out["shot"] = None
        return out, warnings, None

    # ★ 取帧走 frame_source：给了就用它（页面/切块/单元素各用自己的图），
    #   没给则按 trace_id 走 screencast 的老路径（单 step 形态）。
    if frame_source is not None:
        shot = frame_source(out)
    elif trace_id is not None:
        shot = screencast_source(trace_id)(out)
    else:
        shot = None
    # 裁剪只要**点击坐标**，而它就在 evidence 的 brief 里（point）。
    # 回查失败时仍能用 brief 的坐标 —— 坐标不依赖时序，这点比取帧宽松。
    brief_action = out.get("action") if isinstance(out.get("action"), dict) else None
    if shot is None or int(shot.get("total_frames") or 0) == 0:
        unknown = list(out.get("unknown") or [])
        if "no_screenshot" not in unknown:
            unknown.append("no_screenshot")
        out["unknown"] = unknown
        out["shot"] = None
        warnings.append("没有可用的图片帧，按 L0 处理（不重试）")
        return out, warnings, None

    # ★ 用 evidence 里"该快照的 viewport.w"（§7.5 坑 2），不是归档 manifest
    #   的 viewport_w/h —— 后者是页面坐标系，和帧像素尺寸差一个 dpr。
    vp = out.get("viewport")
    viewport_w = int(vp["w"]) if isinstance(vp, dict) and vp.get("w") else None
    data, mime, warns = _crop_or_resize(
        shot, level,
        (brief_action or {}).get("point"),
        viewport_w,
    )
    warnings.extend(warns)
    if data is None:
        out["shot"] = None
        return out, warnings, None

    # ★ 只解一次 JPEG：旧写法在同一个 dict 里调了两次 _jpeg_size(data)，
    #   每张图多一次完整解码（1920×960 也不便宜），而这是热点路径。
    jw, jh = _jpeg_size(data)
    out["shot"] = {
        "level": level,
        "width": jw,
        "height": jh,
        "anchor": (brief_action or {}).get("point"),
        "source": "screencast",
        "frame_ts": shot.get("ts"),
        "delta_ms": shot.get("delta_ms"),
        "frame_width": shot.get("width"),     # ★ 帧自己的尺寸（§7.5）
        "frame_height": shot.get("height"),
    }
    return out, warnings, {
        "b64": base64.b64encode(data).decode("ascii"),
        "mime": mime or "image/jpeg",
        "width": out["shot"]["width"],
        "height": out["shot"]["height"],
        "level": level,
    }


def _jpeg_size(data: bytes) -> tuple[int, int]:
    Image = _pil()
    if Image is None:
        return 0, 0
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return 0, 0


def inject(protocol: str, text: str, image: dict | None) -> Any:
    """按协议把"文字在前、图在后"组装好（§7.6）。

    ★ 顺序是刻意的（MCP 侧 ``_unwrap_image`` 的 docstring 解释过）：
      反过来模型先看图、再看解释，容易把"图是破的"归因成截图失败。

    - ``claude``：``content: [text, image(source=base64)]``
    - ``chatgpt``：``messages[].content: [text, image_url(data:…)]``
    - 没图时返回**纯字符串**（两种协议都接受），不造一个只有一项的数组。
    """
    if image is None:
        return text
    p = (protocol or "").lower()
    if p == "claude":
        return [
            {"type": "text", "text": text},
            {"type": "image", "source": {
                "type": "base64", "media_type": image["mime"],
                "data": image["b64"],
            }},
        ]
    # chatgpt / 其它 OpenAI 兼容协议
    return [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {
            "url": f"data:{image['mime']};base64,{image['b64']}",
        }},
    ]


__all__ = [
    "LEVELS",
    "CROP_W",
    "CROP_H",
    "L2_LONG_EDGE",
    "MAX_IMAGES",
    "decide",
    "attach",
    "inject",
]
