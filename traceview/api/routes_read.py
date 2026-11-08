"""对外 HTTP 读取端点。

本文件只做"收参数 → 调 services → 用 serializers 序列化"。
业务逻辑在 ``services.py``，字段契约在 ``serializers.py``。
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import Response

from traceview.api import serializers, services, services_html
from traceview.model import NotFound
from traceview.parse.zip_reader import read_resource
from traceview.store import index_db, reader

router = APIRouter(prefix="/api/traces", tags=["read"])
resource_router = APIRouter(prefix="/api/resources", tags=["resources"])


# ---------------------------------------------------------------------------
# actions / events
# ---------------------------------------------------------------------------


@router.get("/{trace_id}/actions")
def list_actions(
    trace_id: int,
    include_noise: bool = Query(default=False, description="是否包含框架噪声动作"),
    with_frames: bool = Query(default=True),
):
    """操作列表。默认过滤噪声（实测噪声占 50%）。

    ``with_frames=true`` 时每项内联该 action 的快照 seq，省掉"先查列表
    再查快照清单"的第二次调用。

    这里刻意**不**内联"每步的目标元素"：那份数据在 ``/view`` 里本来就有
    （而且不额外花钱，投影时顺带算出来了），而为了在没有打开任何一步时先
    扫一遍就得把 42 步全解析一次 —— 实测 148–474ms，换回来一列准确率只有
    50–70% 的摘要（点 ``<span>`` 这类非可交互元素时是 0%）。
    """
    trace = index_db.get_trace(trace_id)
    items = index_db.list_actions(trace_id, include_noise=include_noise)
    if with_frames:
        for item in items:
            item["frames"] = services.snapshot_slots(trace_id, item)
    return {
        "trace_id": trace_id,
        "trace_key": trace["trace_key"],
        "total": len(items),
        "items": items,
    }


@router.get("/{trace_id}/events")
def list_events(
    trace_id: int,
    call_id: str = Query(default=""),
    kind: str = Query(default="", description="console | dialog | log"),
    limit: int = Query(default=200, ge=1, le=2000),
):
    index_db.get_trace(trace_id)
    return {
        "trace_id": trace_id,
        "items": index_db.list_events(
            trace_id, call_id=call_id or None, kind=kind or None, limit=limit
        ),
    }


# ---------------------------------------------------------------------------
# view —— AI 主接口
# ---------------------------------------------------------------------------


@router.get("/{trace_id}/view")
def get_view(
    trace_id: int,
    frame_id: str = Query(default=""),
    seq: int = Query(default=-1),
    action_key: str = Query(default=""),
    phase: str = Query(default="after"),
    mode: str = Query(default="full", pattern="^(full|interactive|lite)$"),
    include_children: bool = Query(default=True),
):
    """一个快照里"有什么可操作的元素"——AI 定位的主接口。

    ``mode`` 三档，差别只在**返回多少**（元素构造完全相同，见 ``view.project``）：

    - ``full``：元素 + 文本块 + 全部字段（``path`` / ``attrs`` / ``parent_i``）。
    - ``interactive``：同上，但不带文本块。
    - ``lite``：**给 MCP 用**。不带文本块，且每个元素只留
      ``i / tag / depth / sel / text``（跨帧时才多一个 ``frame``）。
      同一快照实测 89KB → 约 17KB，而 ``sel``（含 ``>> nth=N``）和
      ``target`` 一样完整——省的全是 AI 事后用不上的结构字段。

    ``target`` 在 ``lite`` 下额外带 ``sel``，调用方拿到的就是一条可直接用的
    locator，不必再按 ``target.i`` 去 ``elements[]`` 里反查。
    """
    index_db.get_trace(trace_id)
    frames = index_db.list_frames(trace_id)
    action = index_db.get_action(trace_id, action_key) if action_key else None

    ref = services.resolve_ref(trace_id, frames, frame_id, seq, action, phase)
    view = services.build_view(
        trace_id=trace_id,
        ref=ref,
        frames=frames,
        action=action,
        mode=mode,
        include_children=include_children,
    )
    return serializers.view_to_dict(view)


@router.get("/{trace_id}/context/{action_key}")
def get_context(
    trace_id: int,
    action_key: str,
    include_views: bool = Query(
        default=True,
        description="是否内联 before/after 两份完整视图（前端要用；MCP 请设 false）",
    ),
    mode: str = Query(default="full", pattern="^(full|interactive|lite)$"),
    limit: int = Query(default=20, ge=0, le=200, description="差异每类最多返回几条"),
):
    """一步操作的上下文：before/after 差异 + log + 网络 + 相邻步。

    ``include_views=false`` 时不返回两棵树，只留 ``changes`` 和证据——
    这是 MCP 侧的默认调用方式：AI 要的是"这步之后页面变了什么"，
    不是"页面长什么样"（后者用 ``/view``）。
    """
    index_db.get_trace(trace_id)
    action = index_db.get_action(trace_id, action_key)
    if action is None:
        raise NotFound(f"action {action_key} 不存在")
    frames = index_db.list_frames(trace_id)
    payload = services.step_context(
        trace_id,
        action,
        frames,
        include_views=include_views,
        mode=mode,
        limit=limit,
    )
    # 三个相位各自有多少快照 —— 前端据此决定哪些页签可点。
    # 实测 input 不是每个动作都有（trace 5：8/42，trace 7：0/8），
    # 全部放开会让用户点进一个空视图却不知道为什么。
    payload["phases"] = {
        ph: services.count_phase(trace_id, action, ph)
        for ph in ("before", "input", "after")
    }
    return payload


# ---------------------------------------------------------------------------
# 截图 —— 给 AI 看"人眼看到的那一屏"
# ---------------------------------------------------------------------------


@router.get("/{trace_id}/screenshot")
def get_screenshot(
    trace_id: int,
    action_key: str = Query(default=""),
    phase: str = Query(default="after", pattern="^(before|input|after)$"),
    meta: bool = Query(default=False, description="只返回元信息（不返回图片字节）"),
):
    """这一步（或当前状态）的真实截图，直接返回图片字节。

    图片来自 trace 里 Playwright 自己录的 ``screencast-frame``，**不是**把
    ``/html`` 渲染一遍再截：screencast 是当时那一屏的真实像素（字体/图片/抗锯齿
    都在），而且从 zip 直读，不需要 Chromium，单帧约 24KB。

    ``after`` 取动作完成时刻最近的一帧（实测 ``call@85`` 差 +64ms，那一帧里
    "企业"已经选中）；``before`` 只用不晚于动作开始时刻的帧，避免把操作后
    才画出来的画面当成操作前。

    没有录屏的 trace 返回 404 + ``no_screencast``（实测 6 个样本里 3 个是这种）。
    """
    index_db.get_trace(trace_id)
    action = index_db.get_action(trace_id, action_key) if action_key else None
    if action_key and action is None:
        raise NotFound(f"action {action_key} 不存在")

    shot = services.screenshot(trace_id, action, phase)
    info = {
        "trace_id": trace_id,
        "action_key": action_key or None,
        "phase": phase,
        "mime": shot["mime"],
        "width": shot["width"],
        "height": shot["height"],
        "bytes": len(shot["data"]),
        "ts_ms": shot["ts"],
        "delta_ms": shot["delta_ms"],
        "total_frames": shot["total_frames"],
        "frame": shot["frame"],
        "entry": shot["entry"],
    }
    if meta:
        return info

    return Response(
        content=shot["data"],
        media_type=shot["mime"],
        headers={
            "Cache-Control": "private, max-age=300",
            # 元信息放头里：拿图的人不用再发一次 meta=1
            "X-Screencast-Ts": str(shot["ts"]),
            "X-Screencast-Delta": str(shot["delta_ms"]),
            "X-Screencast-Frames": str(shot["total_frames"]),
            "X-Screencast-Size": f"{shot['width']}x{shot['height']}",
            "X-Screencast-Entry": shot["entry"],
        },
    )


# ---------------------------------------------------------------------------
# 接口请求（trace.network）
# ---------------------------------------------------------------------------


@router.get("/{trace_id}/network")
def list_network(
    trace_id: int,
    q: str = Query(default="", description="在 url / 路由 / 方法 / 类型里做子串匹配"),
    resource_type: str = Query(default="", description="xhr | fetch | document | script | … | other"),
    only_api: bool = Query(default=False, description="只要 xhr + fetch"),
    only_errors: bool = Query(default=False, description="只要 4xx/5xx 或请求失败"),
    limit: int = Query(default=0, ge=0, le=1000, description="0 = 全部（前端需要全量做本地过滤）"),
):
    """这份 trace 调过哪些接口 —— 按开始时间排好的请求清单 + 汇总。

    ★ 为什么不和 ``/context`` 的 ``related_network`` 合并：那个是"某一步附近
    的几条"，回答"这步点了之后有没有发请求"；这里是"整个 trace 的请求全景"，
    回答"这个页面调了哪些接口、哪个慢、哪个报错"。两者的筛选维度不同
    （时间窗 vs 路由/类型/状态），合在一起会变成一个四不像的端点。

    数据来自 ``trace.network``，与 ``trace.trace`` 无关：实测有 trace 只有前者
    没有后者（``ab005b51`` 没有网络文件，``b4a30bc5`` 有 29 条但没有请求头），
    所以这里可能返回 ``total=0`` —— 那是数据属性，不是错误。
    """
    index_db.get_trace(trace_id)
    return services.network_list(
        trace_id,
        q=q,
        resource_type=resource_type,
        only_api=only_api,
        only_errors=only_errors,
        limit=limit,
    )


@router.get("/{trace_id}/network/{seq_no}")
def get_network_detail(
    trace_id: int,
    seq_no: int,
    body_limit: int = Query(
        default=256 * 1024,
        ge=0,
        le=4 * 1024 * 1024,
        description="响应体最多返回多少字节（0 = 不返回正文）",
    ),
):
    """一条请求的完整信息：请求/响应头、请求体、响应体。

    响应体按需从 zip 里读那一条资源，且**只读前 ``body_limit`` 字节**：
    实测 tid 5 的响应体合计 31MB（单个打包 JS 几 MB），而接口 JSON 通常在
    几百字节到几十 KB。
    """
    index_db.get_trace(trace_id)
    return services.network_detail(trace_id, seq_no, body_limit=body_limit)


# ---------------------------------------------------------------------------
# 页面 HTML（人眼看的那一栏）
# ---------------------------------------------------------------------------


@router.get("/{trace_id}/html")
def get_html(
    trace_id: int,
    frame_id: str = Query(default=""),
    seq: int = Query(default=-1),
    action_key: str = Query(default=""),
    phase: str = Query(default="after"),
    include_children: bool = Query(default=True),
    inline_css: bool = Query(default=True),
):
    """把一个快照渲染成可直接放进 iframe 的完整 HTML 文档。

    与 ``/view`` 是**同一套定位逻辑**（所以元素树和渲染结果必然指向同一快照），
    只是最后一步分叉：那边投影成元素给 AI，这边渲染成页面给人眼。
    """
    index_db.get_trace(trace_id)
    frames = index_db.list_frames(trace_id)
    action = index_db.get_action(trace_id, action_key) if action_key else None
    ref = services.resolve_ref(trace_id, frames, frame_id, seq, action, phase)
    html = services_html.build_html(
        trace_id=trace_id, ref=ref, include_children=include_children,
        inline_css=inline_css,
    )
    return Response(
        content=html,
        media_type="text/html",
        headers={"Cache-Control": "private, max-age=300"},
    )


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------


@router.get("/{trace_id}/frames")
def list_frames(trace_id: int):
    """帧清单 + 每帧的快照槽位。

    前端 Frames 屏靠它列出"可以手点哪些 (frame_id, seq)"，
    与 /actions 内联的 ``frames`` 字段互补：那里只给某 action 的槽位，
    这里给全量。
    """
    index_db.get_trace(trace_id)
    out = []
    for f in index_db.list_frames(trace_id):
        refs = index_db.list_snapshots_of_frame(trace_id, f.frame_id)
        out.append({
            "frame_id": f.frame_id,
            "is_main": f.is_main,
            "page_id": f.page_id,
            "url": f.url,
            "parent_frame_id": f.parent_frame_id,
            "snapshot_count": len(refs),
            "slots": [
                {
                    "seq": r.seq,
                    "phase": r.phase,
                    "call_id": r.call_id,
                    "storage_kind": r.storage_kind,
                    "captured_at": r.captured_at,
                }
                for r in refs
            ],
        })
    return {"trace_id": trace_id, "items": out}


# ---------------------------------------------------------------------------
# resources
# ---------------------------------------------------------------------------


@resource_router.get("/{trace_key}/{sha1}")
def get_resource(trace_key: str, sha1: str) -> Response:
    """从 raw zip 直读资源。

    刻意不落盘副本、也不做字节缓存：本阶段 AI 路径（投影/文本/context）
    不读二进制资源，为不存在的消费者做缓存是浪费。实测直读代价
    1.4x（复用句柄）/ 5.8x（重开句柄），推迟到 HTML 渲染阶段再优化。
    """
    z = reader.open_raw_zip(trace_key)
    try:
        got = read_resource(z, sha1)
    finally:
        z.close()
    if got is None:
        raise NotFound(f"资源 {sha1} 不存在")
    data, name = got
    return Response(content=data, media_type=_guess_media(name, data))


_MEDIA = {
    "css": "text/css",
    "js": "application/javascript",
    "json": "application/json",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "svg": "image/svg+xml",
    "webp": "image/webp",
    "ico": "image/x-icon",
    "woff": "font/woff",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "html": "text/html",
}


def _guess_media(name: str, data: bytes) -> str:
    """先看扩展名，再按魔术字节兜底。

    ★ 不能只信扩展名：Playwright 会把部分 PNG 存成
    ``resources/{sha1}.bin``（实测 trace1 里的 logo 就是），
    按扩展名给 ``application/octet-stream`` 浏览器就**不当图片渲染**，
    页面左上角出现一个破图标 + 尺寸文字。这正是"人眼看不到页面"的
    最后一个坑。
    """
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    hit = _MEDIA.get(suffix)
    if hit:
        return hit
    return _sniff(data) or "application/octet-stream"


def _sniff(data: bytes) -> str | None:
    """按魔术字节识别常见资源类型（只覆盖 trace 里会出现的）。"""
    head = data[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    if head.startswith((b"wOFF", b"wOF2")):
        return "font/woff" if head.startswith(b"wOFF") else "font/woff2"
    # 文本类：前 512 字节能解成 utf-8 且不含 NUL
    probe = data[:512]
    if b"\x00" not in probe:
        try:
            text = probe.decode("utf-8")
        except UnicodeDecodeError:
            return None
        low = text.lstrip().lower()
        if low.startswith("<?xml") and "<svg" in low[:400]:
            return "image/svg+xml"
        if low.startswith(("@charset", "/*", ":root", "html", "body", ".", "#")):
            return "text/css"
        if "<svg" in low[:400]:
            return "image/svg+xml"
        if "<!doctype html" in low[:200] or low.startswith("<html"):
            return "text/html"
        if low.startswith(("{", "[")):
            return "application/json"
    return None


def resource_media(trace_key: str, sha1: str, data: bytes) -> str:
    """给渲染器与资源端点共用的 MIME 推断入口。"""
    return _guess_media(sha1, data)


__all__ = ["router", "resource_router", "resource_media"]
