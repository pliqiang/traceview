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
"""
from __future__ import annotations

import gzip
import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.status import HTTP_304_NOT_MODIFIED

from traceview.api import (
    services_locators,
    services_materialize,
    services_pages,
    services_regions,
)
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
# 区域（人工标注）：整体替换，不做增量合并
# ---------------------------------------------------------------------------


class RegionViewport(BaseModel):
    w: int = Field(ge=100, le=20_000, description="标注时的视口宽")
    h: int = Field(ge=100, le=20_000, description="标注时的视口高")


class RegionBoxBody(BaseModel):
    x: int = Field(ge=0, le=20_000)
    y: int = Field(ge=0, le=20_000)
    w: int = Field(ge=1, le=20_000)
    h: int = Field(ge=1, le=20_000)


class RegionMemberBody(BaseModel):
    """跨同级元素标注时的一个成员元素。"""

    sel: str = Field(default="", max_length=500)
    tag: str = Field(default="", max_length=32)
    box: RegionBoxBody


class RegionBody(BaseModel):
    id: str = Field(default="", max_length=32, description="本次切分内唯一")
    name: str = Field(default="", max_length=80, description="显示名，留空用 selector")
    kind: str = Field(
        default="block",
        description="left_rail|right_rail|top_bar|bottom_bar|block|overlay",
    )
    signature: str = Field(default="", max_length=300, description="跨快照身份，不含坐标")
    sel: str = Field(default="", max_length=500, description="区域锚点元素的选择器")
    box: RegionBoxBody
    members: list[RegionMemberBody] | None = Field(
        default=None,
        max_length=32,
        description="跨同级元素时的成员清单；单元素区域不传（老数据也没有这个字段）",
    )


class RegionsBody(BaseModel):
    """保存区域。语义是**整体替换**：没传的块 = 删掉。"""

    viewport: RegionViewport
    source: str = Field(default="manual", description="manual|auto|edited")
    regions: list[RegionBody] = Field(default_factory=list, max_length=64)


def _page_key_of(archive_key: str) -> str:
    """归档 → 它所属页面的 key（区域与标注现在挂在页面上）。"""
    return services_pages.archive_page_key(services_materialize.read_manifest(archive_key))


def _regions_as_archive_view(page_key: str, archive_key: str) -> dict:
    """页面级块 → 旧版 ``regions/1`` 形状。

    用 ``services_pages.regions_view()`` 的投影，因为它已经处理了
    "成员框按快照补"和"这块在本次快照没标注过"。

    ★ 这一层是**适配器**，不是第二份事实：数据只在
      ``pages/{pk}/regions.json`` 里，这里每次读都现投影。存在理由只有一个 ——
      前端还在用旧契约，而现在就删端点会立刻把界面打坏。等前端那批改完，
      这整段连同 5 个端点一起删。
    """
    data = services_regions.read_regions(page_key)
    view = services_pages.regions_view(page_key, archive_key)
    # 没有几何时视口回落到 manifest：前端标注要靠它对齐坐标，
    # 给 {0,0} 会让"还没标注过"的归档算出全零的框。
    manifest = services_materialize.read_manifest(archive_key)
    viewport = {
        "w": int(manifest.get("viewport_w") or 0),
        "h": int(manifest.get("viewport_h") or 0),
    }

    regions: list[dict] = []
    for region in view:
        box = region.get("range")
        if box is None:
            # 旧契约没有"这块在这份快照没标注过"的表达，只能不列出。
            # 这是适配层的固有损失：页面上"块数比实际少"就是它导致的。
            continue
        viewport = box.get("viewport") or viewport
        item = {
            "id": region["id"],
            "name": region["name"],
            "kind": region["kind"],
            "signature": region["signature"],
            "sel": region["sel"],
            # 旧契约是扁平的 box（只有 x/y/w/h）
            "box": {k: box.get(k) for k in ("x", "y", "w", "h")},
        }
        if region.get("members"):
            # 旧契约的成员带 box；成员没有独立几何时用区域框（旧版就是这么存的）
            item["members"] = [
                {
                    "sel": m.get("sel") or "",
                    "tag": m.get("tag") or "",
                    "box": (
                        {k: m["range"].get(k) for k in ("x", "y", "w", "h")}
                        if m.get("range")
                        else item["box"]
                    ),
                }
                for m in region["members"]
            ]
        regions.append(item)

    return {
        **data,
        # ★ 版本号回写成 **旧值**：这是一条旧契约的端点，调用方会拿它判断
        #   "读到的数据是不是我认识的那一版"。把 /2 报给一个只会解析 /1 的
        #   客户端，等于让它按 /1 的规则读 /2 的数据 —— 那才是真的错。
        "regions_version": services_regions.LEGACY_VERSION,
        "archive_key": archive_key,
        "viewport": {
            "w": int(viewport.get("w") or 0),
            "h": int(viewport.get("h") or 0),
        },
        "regions": regions,
    }


@router.get("/archives/{archive_key}/regions")
def get_archive_regions(archive_key: str):
    """**兼容端点**：归档视角的块（页面级数据的投影）。"""
    _safe(archive_key, "归档")
    return _regions_as_archive_view(_page_key_of(archive_key), archive_key)


@router.put("/archives/{archive_key}/regions")
def put_archive_regions(archive_key: str, body: RegionsBody):
    """**兼容端点**：按旧契约保存 → 写进页面级存储。

    ``archive_key`` 从这个端点自身取，所以旧前端不需要多传一个字段。
    """
    _safe(archive_key, "归档")
    page_key = _page_key_of(archive_key)
    payload = body.model_dump()
    payload["archive_key"] = archive_key
    saved = services_regions.save_regions(page_key, payload)
    return _regions_as_archive_view(page_key, archive_key) | {
        "removed_regions": saved.get("removed_regions") or [],
        "removed_elements": saved.get("removed_elements") or 0,
    }


# ---------------------------------------------------------------------------
# 定位（从区域里采集的元素标识）：逐条编辑，不做整体替换
# ---------------------------------------------------------------------------


class LocatorLocalBoxBody(BaseModel):
    """区域局部坐标（相对区域左上角）。"""

    x: int = Field(ge=-20_000, le=20_000)
    y: int = Field(ge=-20_000, le=20_000)
    w: int = Field(ge=0, le=20_000)
    h: int = Field(ge=0, le=20_000)


class LocatorItemBody(BaseModel):
    selector: str = Field(min_length=1, max_length=500)
    tag: str = Field(default="", max_length=32)
    text: str = Field(default="", max_length=200)
    local_box: LocatorLocalBoxBody | None = None


class CollectBody(BaseModel):
    """采集一批元素进这块区域。只补事实，不删未见项。"""

    items: list[LocatorItemBody] = Field(min_length=1, max_length=128)


class LocatorPatchBody(BaseModel):
    """改人填的字段。全部可选：只改传上来的那几个。"""

    name: str | None = Field(default=None, max_length=80)
    desc: str | None = Field(default=None, max_length=500)
    note: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


@router.get("/archives/{archive_key}/locators")
def get_archive_locators(archive_key: str):
    """**兼容端点**：归档视角的标注（页面级数据的投影）。"""
    _safe(archive_key, "归档")
    page_key = _page_key_of(archive_key)
    data = services_locators.read_locators(page_key)
    return {
        **data,
        # 旧契约的版本号（同 regions 的理由：别让只认 /1 的调用方按 /1 读 /2）
        "locators_version": services_locators.LEGACY_VERSION,
        "archive_key": archive_key,
    }


@router.post("/archives/{archive_key}/regions/{region_id}/collect")
def post_collect_locators(archive_key: str, region_id: str, body: CollectBody):
    """**兼容端点**：把一批元素采集进这块区域（按 selector 去重）。"""
    _safe(archive_key, "归档")
    _safe(region_id, "区域")
    page_key = _page_key_of(archive_key)
    return services_locators.collect(
        page_key, region_id, body.model_dump(), archive_key=archive_key, actor="human"
    )


@router.patch("/archives/{archive_key}/locators/{locator_id}")
def patch_archive_locator(archive_key: str, locator_id: str, body: LocatorPatchBody):
    _safe(archive_key, "归档")
    _safe(locator_id, "定位")
    page_key = _page_key_of(archive_key)
    return services_locators.update_locator(page_key, locator_id, body.model_dump(exclude_unset=True))


@router.delete("/archives/{archive_key}/locators/{locator_id}")
def delete_archive_locator(archive_key: str, locator_id: str):
    _safe(archive_key, "归档")
    _safe(locator_id, "定位")
    page_key = _page_key_of(archive_key)
    return services_locators.delete_locator(page_key, locator_id)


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
