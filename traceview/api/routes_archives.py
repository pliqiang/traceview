"""DOM 页面归档的 HTTP 面：候选 / 物化 / 树 / 列表 / 读内容 / 删除。

设计要点
========

- **没有数据库表**：归档 = ``archives/{archive_key}/`` 目录 + ``manifest.json``。
  列表靠扫目录，删除靠 rmtree。少一张表就少一层 repo、少一层迁移。
- **内容寻址**：``archive_key = sha256(trace_key|frame_id|seq)[:16]``，
  重复归档返回既有结果，不重复占磁盘。
- **路径参数一律过白名单**：``archive_key`` / ``sha1`` 直接拼进文件系统路径，
  而 ``sha1`` 来自**被测页面写的 HTML** —— 不校验就是目录穿越。
- 404 统一抛 :class:`traceview.model.NotFound`，由 ``app.py`` 映射成
  ``{"error": "not_found", "detail": …}``，这里不自己造错误格式。

★ 这里**没有**块与标注的端点
=============================

块（切块）与元素标注属于 **URL**，不属于某一份快照 —— 它们的读写全在
``routes_pages.py``。这一层只负责"归档这个物化副本"本身：物化、列出、
读内容、删除。曾经有过 5 个 ``/api/archives/{k}/regions|locators`` 兼容端点，
前端改到页面级之后已删除（理由见下方那段注释）。
"""
from __future__ import annotations

import gzip
import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.status import HTTP_304_NOT_MODIFIED

from traceview.api import services_materialize
from traceview.api.routes_read import resource_media
from traceview.model import NotFound
from traceview.store import layout

router = APIRouter(prefix="/api", tags=["archives"])

#: 与 ``services_materialize._SAFE_NAME`` 同一判据。这里再写一遍是刻意的：
#: 读端点被打得更频繁，它必须自己能守门，不能依赖写路径的内部常量。
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def _safe(value: str, what: str) -> str:
    if not _SAFE.match(value):
        raise NotFound(f"{what} {value} 不存在")
    return value


# ---------------------------------------------------------------------------
# 选择弹框：候选 / 目录树
# ---------------------------------------------------------------------------


@router.get("/snapshot-candidates")
def get_snapshot_candidates():
    """跨全部 trace 的可归档快照，按 trace → action 分组（选择弹框数据源）。"""
    return services_materialize.snapshot_candidates()


@router.get("/pages/tree")
def get_page_tree():
    """按 host → 归一化路径聚合的归档树（左栏 URL 目录树数据源）。

    节点**由归档产生**：有归档才有节点，不存在空壳页面。
    """
    return services_materialize.page_tree()


# ---------------------------------------------------------------------------
# 物化
# ---------------------------------------------------------------------------


class MaterializeBody(BaseModel):
    """物化请求。

    定位方式与 ``/html``、``/view`` 一致：显式 ``frame_id + seq`` →
    ``action_key + phase`` → 主帧最后一个 after。全留空也能成功，
    与页面上"没选任何一步时看到的那一屏"一致。
    """

    frame_id: str = Field(default="", description="帧 id（留空则按 action_key/phase 定位）")
    seq: int = Field(default=-1, description="该帧内的快照序号；-1 = 自动")
    action_key: str = Field(default="", description="用某一步的快照（call@N）")
    phase: str = Field(default="after", pattern="^(before|input|after)$")
    label: str = Field(default="", description="显示名，留空自动生成")


@router.post("/traces/{trace_id}/archives")
def create_archive(trace_id: int, body: MaterializeBody):
    """把一个快照完全物化成独立副本。

    ``def`` 而非 ``async def``：渲染 + 复制资源是同步 IO（几十到几百毫秒），
    写成 async 只会占住事件循环；Starlette 会把同步端点丢进线程池。
    """
    return services_materialize.materialize(
        trace_id,
        frame_id=body.frame_id,
        seq=body.seq,
        action_key=body.action_key,
        phase=body.phase,
        label=body.label,
    )


# ---------------------------------------------------------------------------
# 列表 / 详情 / 删除
# ---------------------------------------------------------------------------


@router.get("/archives")
def list_archives():
    items = services_materialize.list_archives()
    return {"total": len(items), "items": items}


@router.get("/archives/{archive_key}")
def get_archive(archive_key: str):
    _safe(archive_key, "归档")
    return services_materialize.read_manifest(archive_key)


# ---------------------------------------------------------------------------
# 区域 / 标注：**这里没有端点**
# ---------------------------------------------------------------------------
#
# 块与标注属于 URL，不属于某一份快照 —— 它们的读写全在 ``routes_pages.py``：
#
#   GET|PUT /api/pages/{pk}/regions                 块（PUT 只 upsert 本快照那份几何）
#   GET     /api/pages/{pk}/elements                全页标注
#   POST    /api/pages/{pk}/regions/{rid}/elements  采集一批元素进某块
#   PATCH|DELETE /api/pages/{pk}/elements/{lid}     改 / 删一条
#
# ★ 这里曾有 5 个 ``/api/archives/{k}/regions|locators`` 兼容端点，用途是让
#   没改完的前端继续能用。前端已全部改到页面级（E2E 里直接断言“不再请求
#   归档级端点”），于是它们只剩坏处：**旧契约表达不了“这块在这份快照没标注过”**，
#   只能不列出，于是界面上的块数会比实际少 —— 一个看不出来的谎。删掉它，
#   “少列”这条路就不存在了。
#
# 保留在这里的只有 ``DELETE /api/archives/{k}``：删归档是归档自己的事
#（同时会级联清掉该快照在页面级块里的几何，见 ``services_materialize.delete_archive``）。

# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------


@router.delete("/archives/{archive_key}")
def delete_archive(archive_key: str):
    services_materialize.delete_archive(archive_key)
    return {"deleted": archive_key}


# ---------------------------------------------------------------------------
# 读内容（删掉源 trace 之后这三条仍然可用）
# ---------------------------------------------------------------------------


@router.get("/archives/{archive_key}/page.html")
def get_archive_html(archive_key: str, request: Request):
    """归档的静态页面。

    ETag 用 ``mtime + size``（旧系统同款手法）：同一 archive_key 重新归档会
    覆盖 page.html，所以**不能** immutable；但要支持 304 避免整页重传。
    """
    _safe(archive_key, "归档")
    path = layout.archive_html(archive_key)
    if not path.is_file():
        raise NotFound(f"归档 {archive_key} 不存在")

    stat = path.stat()
    etag = f'"{archive_key}-{int(stat.st_mtime)}-{stat.st_size}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=HTTP_304_NOT_MODIFIED)

    return Response(
        content=path.read_text(encoding="utf-8"),
        media_type="text/html",
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


@router.get("/archives/{archive_key}/view")
def get_archive_view(archive_key: str):
    """冻结视图，形状与 ``GET /api/traces/{id}/view`` 完全相同。"""
    _safe(archive_key, "归档")
    path = layout.archive_view_json(archive_key)
    if not path.is_file():
        raise NotFound(f"归档 {archive_key} 没有视图数据")
    try:
        return json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotFound(f"归档 {archive_key} 的视图数据损坏：{exc}") from exc


@router.get("/archives/{archive_key}/resources/{sha1}")
def get_archive_resource(archive_key: str, sha1: str):
    """归档内的资源字节（内容寻址 → 可永久缓存）。"""
    _safe(archive_key, "归档")
    _safe(sha1, "资源")

    path = layout.archive_resource(archive_key, sha1)
    if not path.is_file():
        raise NotFound(f"资源 {sha1} 不在归档 {archive_key} 里")

    data = path.read_bytes()
    # 复用 /api/resources 的 MIME 推断（扩展名 + 魔术字节双判）：
    # Playwright 会把部分 PNG 存成 .bin，只看扩展名浏览器就不当图片渲染。
    return Response(
        content=data,
        media_type=resource_media(archive_key, sha1, data),
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


__all__ = ["router"]
