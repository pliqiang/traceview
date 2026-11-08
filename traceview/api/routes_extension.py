"""扩展分发端点 —— 让"部署了这个服务"的人能把扩展发出去。

只有两个端点，都是**只读**的：

- ``GET /api/extension``      → 能不能下载 / 版本 / 大小 / 预填的平台地址
- ``GET /api/extension/zip``  → 预配置好的扩展包（可直接解压上传到浏览器）

``server`` 查询参数可覆盖预填地址：反代没透传 ``X-Forwarded-*`` 时，
``request.base_url`` 会是内网地址，这时用它显式指定对外地址。
"""
from __future__ import annotations

import hashlib
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response

from traceview.api import services_extension as ext

router = APIRouter(prefix="/api/extension", tags=["extension"])


def _server_of(request: Request, override: str) -> tuple[str, str]:
    """解析"使用者该把 trace 传到哪个地址"。返回 ``(地址, 错误原因)``。"""
    raw = (override or "").strip() or str(request.base_url)
    raw = raw.rstrip("/")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "", f"平台地址必须是有 host 的 http(s) URL，收到：{raw!r}"
    return raw, ""


@router.get("")
def extension_info(request: Request, server: str = Query(default="")):
    """扩展包是否可用 + 会被预填成哪个地址。"""
    resolved, error = _server_of(request, server)
    if error:
        return JSONResponse(status_code=400, content={"error": "bad_server", "detail": error})
    return ext.describe(resolved)


@router.get("/zip")
def extension_zip(request: Request, server: str = Query(default="")):
    """下载预配置的扩展包。

    ``404`` 表示**服务端没带扩展目录**（部署时只拷了 ``traceview/``）。
    这是配置问题，不是使用者的问题，所以如实说清楚缺什么。
    """
    resolved, error = _server_of(request, server)
    if error:
        return JSONResponse(status_code=400, content={"error": "bad_server", "detail": error})
    try:
        data = ext.build_zip(resolved)
    except ext.ExtensionPackError as exc:
        return JSONResponse(
            status_code=404, content={"error": "extension_unavailable", "detail": str(exc)}
        )
    name = f"trace-recorder-{ext.version()}.zip"
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "content-disposition": f'attachment; filename="{name}"',
            # 说明这个包是为哪个地址预配置的，排障时一眼能看出来
            "x-extension-server": resolved,
            "etag": f'"{hashlib.sha256(data).hexdigest()[:16]}"',
            "cache-control": "no-cache",
        },
    )


__all__ = ["router"]
