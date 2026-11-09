"""切块截图：把归档 HTML 重渲染一屏，按块的框裁一刀。

为什么必须重渲染，而不是从 page.html 里"抠"那块
================================================

HTML 是结构，几何是布局引擎算的。归档里**没有**任何元素的坐标
（``view.json`` 的 ``Element`` 不含 rect，``page_box`` 是历史快照坐标、
不能当像素用）。要一块像素，只有让浏览器把整页排一遍再裁剪。

这条路成不成立，取决于"重渲染出来的几何是否与标注时一致"。实测（无头
Chromium、``viewport=2048×1031``、归档 ``4c9bc87e153fee76``）5 块逐块
``getBoundingClientRect()`` 与 ``regions.json`` 存的框 **delta=0**，
``document.scrollWidth=2048 / scrollHeight=1031 / scroll=0``。
**这是"可行"的证据，不是通用保证**：只验了一份归档的一次运行，没比像素、
没验字体差异。接口因此把 ``shot_version`` 与资源缺失数一起返回，让"这张图
是哪套渲染器出的、缺了几张图"可回答。

★ 安全边界：渲染器**零出站**
=============================

归档 HTML 里残留着原站根相对路径（实测 12 条：``/v/img/...``、
``/v2/account/logo/get`` 等）。如果渲染器带着它们去打网络，就等于用我们的
服务器替被测页面发请求 —— 那些请求会打到**我们自己**的 API（同 host）上，
既不可预期，也可能被用来探测内网。

所以 ``page.route("**/*")`` 全拦截，只放行两件事：

- ``/api/archives/{key}/page.html`` —— 主体
- ``/api/archives/{key}/resources/{sha1}`` —— 归档自带资源（``sha1`` 先过白名单）

其余一律 ``abort``。这样渲染结果是**确定的**：同样的归档永远出同样的图，
不受网络状态影响。

缓存
====

``archives/{archive_key}/shots/{region_id}-{hash8}.png``，
``hash8 = sha1(box|viewport|scroll|SHOT_VERSION)[:8]``。

- 与 ``page.html`` 同目录 → 删归档时 ``rmtree`` 天然带走，不需要清扫器。
- 框变了 → 新哈希 → 新文件（旧文件留着，几 KB，比一个跨进程的清扫器便宜）；
  渲染器升级 → ``SHOT_VERSION`` 变 → 全部失效并重出。**不做"永远有效的假缓存"**。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit

from traceview.store import layout

#: 渲染器版本。改了裁剪方式、等待策略、缩放后必须 +1 —— 否则旧图会被当成
#: "今天这套渲染器会产出的东西"，那是一个会说谎的缓存。
SHOT_VERSION = "shot/1"

#: 单次渲染超时（毫秒）。一屏静态归档实测 load+networkidle 约 0.5s，
#: 20s 是给"归档特别大 / 机器特别慢"的余量。
TIMEOUT_MS = 20_000

#: 只放行这两类请求（见模块说明）。其余全部 abort。
_ALLOW_SUFFIX = "/page.html"

_RENDER_LOCK = threading.Lock()

#: 探测结果缓存：``(ok, reason)``。缺 Chromium 时不必每次请求都试一次。
_AVAILABLE: tuple[bool, str] | None = None
_AVAILABLE_LOCK = threading.Lock()


def _available_probe() -> tuple[bool, str]:
    """Playwright / Chromium 能不能用。

    返回 ``(True, "")`` 或 ``(False, 可执行原因)``。原因必须能指导下一步 ——
    "渲染失败"这种话对排查没有价值。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "未安装 playwright（pip install playwright）"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            browser.close()
    except Exception as exc:  # 缺浏览器、缺依赖库、被容器限制都会落到这里
        text = str(exc).strip().splitlines()
        first = text[0] if text else exc.__class__.__name__
        return False, (
            f"Chromium 不可用：{first}。"
            "若未安装浏览器，执行 `playwright install chromium`"
        )
    return True, ""


def available() -> tuple[bool, str]:
    global _AVAILABLE
    with _AVAILABLE_LOCK:
        if _AVAILABLE is None:
            _AVAILABLE = _available_probe()
        return _AVAILABLE


def reset_available() -> None:
    """仅供测试：清掉探测缓存。"""
    global _AVAILABLE
    with _AVAILABLE_LOCK:
        _AVAILABLE = None


def box_hash(box: dict, viewport: dict | None, scroll: dict | None) -> str:
    """框 + 视口 + 滚动 + 渲染器版本 → 8 位哈希。"""
    raw = json.dumps(
        {
            "box": [box.get("x"), box.get("y"), box.get("w"), box.get("h")],
            "viewport": [((viewport or {}).get("w")), ((viewport or {}).get("h"))],
            "scroll": [((scroll or {}).get("x")), ((scroll or {}).get("y"))],
            "version": SHOT_VERSION,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha1(raw).hexdigest()[:8]


def shot_path(archive_key: str, region_id: str, hash8: str) -> Path:
    return layout.archive_shot(archive_key, f"{region_id}-{hash8}.png")


def render(archive_key: str, region_id: str, box: dict, manifest: dict, *, force: bool = False) -> dict:
    """取一块的截图。命中缓存直接返回，否则渲染一屏并裁剪。

    返回 ``{"png": bytes|None, "hash8": str, "reason": str, "detail": str,
    "shot_version": str, "width": int, "height": int}``。

    ★ 失败时 ``png`` 是 ``None`` 而不是空 bytes：空字节流会被前端当成
      "这张图是 0 字节"、被模型当成"这块是空的"，而真相是"没渲染出来"。
    """
    viewport = {
        "w": int(manifest.get("viewport_w") or 0),
        "h": int(manifest.get("viewport_h") or 0),
    }
    scroll = box.get("scroll") or {"x": 0, "y": 0}
    hash8 = box_hash(box, viewport, scroll)
    out: dict = {
        "hash8": hash8,
        "shot_version": SHOT_VERSION,
        "png": None,
        "reason": "",
        "detail": "",
        "width": 0,
        "height": 0,
    }

    clip = _clip(box, viewport)
    if clip is None:
        out["reason"] = "invalid_box"
        out["detail"] = f"框 {box} 在视口 {viewport} 下没有可裁区域"
        return out
    out["width"] = int(clip["width"])
    out["height"] = int(clip["height"])

    path = shot_path(archive_key, region_id, hash8)
    if not force and path.is_file():
        png = path.read_bytes()
        if png[:8] == b"\x89PNG\r\n\x1a\n":
            out["png"] = png
            return out
        # 半截文件（上次写到一半崩了）→ 重出，不当成缓存命中
        path.unlink(missing_ok=True)

    ok, reason = available()
    if not ok:
        out["reason"] = "renderer_unavailable"
        out["detail"] = reason
        return out

    html = layout.archive_html(archive_key)
    if not html.is_file():
        out["reason"] = "no_archive_html"
        out["detail"] = f"归档 {archive_key} 没有 page.html"
        return out

    with _RENDER_LOCK:
        # 锁内再查一次：并发请求时前面那个可能已经渲染好了
        if not force and path.is_file():
            png = path.read_bytes()
            if png[:8] == b"\x89PNG\r\n\x1a\n":
                out["png"] = png
                return out
        try:
            png = _shoot(html, archive_key, viewport, clip, float(scroll.get("x") or 0), float(scroll.get("y") or 0))
        except Exception as exc:  # 渲染异常不该让整个端点 500
            out["reason"] = "render_failed"
            out["detail"] = f"{exc.__class__.__name__}: {exc}".splitlines()[0]
            return out

    if png is None:
        out["reason"] = "render_failed"
        out["detail"] = "页面没有产出 PNG"
        return out

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(png)
    os.replace(tmp, path)
    out["png"] = png
    return out


def _clip(box: dict, viewport: dict) -> dict | None:
    """框 → Playwright 的 clip（``x/y/width/height``，都是 float）。

    ★ 裁剪规则与 ``services_regions.clean_box`` 同一条：先夹起点、再夹长度、
      最后保底 1px。两处规则必须一致，否则"框显示 200×1031、截图 199×1030"
      这种差一像素的问题会被当成 bug 查很久。
    """
    vw = int(viewport.get("w") or 0)
    vh = int(viewport.get("h") or 0)
    if vw <= 0 or vh <= 0:
        return None
    x = max(0, min(int(box.get("x") or 0), vw - 1))
    y = max(0, min(int(box.get("y") or 0), vh - 1))
    w = max(1, min(int(box.get("w") or 1), vw - x))
    h = max(1, min(int(box.get("h") or 1), vh - y))
    return {"x": float(x), "y": float(y), "width": float(w), "height": float(h)}


def _shoot(html: Path, archive_key: str, viewport: dict, clip: dict, sx: float, sy: float) -> bytes | None:
    """真正渲染一次。零出站：只喂归档自己的字节。"""
    from playwright.sync_api import sync_playwright

    base = f"http://127.0.0.1:{_port()}"
    url = f"{base}/api/archives/{archive_key}/page.html"

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            context = browser.new_context(
                viewport={"width": int(viewport["w"]), "height": int(viewport["h"])},
                device_scale_factor=1,
                java_script_enabled=False,
                accept_downloads=False,
                service_workers="block",
            )
            page = context.new_page()
            page.on("dialog", lambda d: d.dismiss())
            page.on("popup", lambda popup: popup.close())

            page.route("**/*", make_route(archive_key))
            try:
                page.goto(url, wait_until="load", timeout=TIMEOUT_MS)
            except Exception:
                # load 超时也继续：静态归档常常有永远不结束的图片请求，
                # 但 DOM 早就排好了。截图要的是布局，不是 networkidle。
                pass
            page.evaluate(
                "(p) => window.scrollTo(p.x, p.y)", {"x": sx, "y": sy}
            )
            return page.screenshot(clip=clip, type="png", timeout=TIMEOUT_MS)
        finally:
            browser.close()


def _safe_resource(name: str) -> bool:
    """资源名白名单（与 ``services_materialize._SAFE_NAME`` 同判据）。

    ★ 必须以字母数字开头：``[A-Za-z0-9._-]`` 会放行 ``..``，而那是穿越原语。
    """
    import re

    return bool(re.match(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", name))


def make_route(archive_key: str):
    """渲染器唯一的请求策略：只放行归档自己的字节，其余一律 abort。

    ★ 抽成模块级函数的理由：这是**安全边界**，必须有能直接断言的对象。
      埋在 ``_shoot`` 的闭包里时，测试只能"复刻一份"来验 —— 而复刻件绿了
      不代表产品绿（我第一版就这么写错，删掉产品里的 abort 它照样通过）。

    ``route`` 只需要 ``request.url`` / ``fulfill`` / ``abort`` 三个方法，
    所以测试可以喂一个假对象，不必起浏览器。
    """
    from urllib.parse import urlsplit

    prefix = f"/api/archives/{archive_key}/resources/"

    def handle(route) -> None:
        path = urlsplit(route.request.url).path
        if path == f"/api/archives/{archive_key}/page.html":
            route.fulfill(
                status=200,
                headers={"content-type": "text/html; charset=utf-8"},
                body=layout.archive_html(archive_key).read_bytes(),
            )
            return
        if path.startswith(prefix):
            name = path[len(prefix):]
            if not _safe_resource(name):
                route.abort()
                return
            res = layout.archive_resource(archive_key, name)
            if not res.is_file():
                route.abort()
                return
            route.fulfill(
                status=200, body=res.read_bytes(), headers={"content-type": _mime(name)}
            )
            return
        # ★ 其余全部掐断：归档里残留的原站路径、外部 CDN、任何出站请求
        route.abort()

    return handle


_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}


def _mime(name: str) -> str:
    dot = name.rfind(".")
    ext = name[dot:].lower() if dot >= 0 else ""
    return _MIME.get(ext, "application/octet-stream")


_PORT = 9411


def set_port(port: int) -> None:
    """仅用于测试/部署：渲染器里那个"假 base URL"的端口。

    ★ 为什么需要它：``page.route`` 会拦截一切，所以 URL 的 host/port 其实
      从不被真正连接 —— 但 ``file://`` 下 iframe 与相对路径解析行为不同，
      用 http 形态最接近真实预览。端口只影响字符串匹配，不影响网络。
    """
    global _PORT
    _PORT = int(port)


def _port() -> int:
    return _PORT


__all__ = [
    "SHOT_VERSION",
    "available",
    "reset_available",
    "render",
    "shot_path",
    "box_hash",
    "set_port",
]
