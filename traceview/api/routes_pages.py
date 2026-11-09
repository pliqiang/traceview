"""URL 级页面的 HTTP 面：树 / 详情 / 切块 / 元素标注 / 截图。

这一层只做三件事：校验参数 → 调 service → 返回。所有语义都在
``services_pages``（聚合）/ ``services_regions``（块）/ ``services_locators``
（标注）/ ``services_shot``（截图）里。

★ 为什么 ``host`` 不出现在任何响应里
====================================

对外的主键是**归一化路径**（``/v/micro/collaboration/:id/:id``）：它才是
"这是哪个页面"的可读答案，而 host 属于部署环境（内网域名、测试环境 IP），
暴露它对人没有增量信息、对日志是隐私负担。``page_key`` 里已经把它哈希进去了，
分组照样成立。

契约
====
```
GET    /api/pages/tree                          左栏 URL 目录（含计数与孤儿页面）
POST   /api/pages/migrate                       显式迁移旧的归档级区域/标注
GET    /api/pages/{pk}                          四件事：url / DOM / 切块 / 截图地址
GET    /api/pages/{pk}/regions                  块（以某份归档为视角）
PUT    /api/pages/{pk}/regions                  整体替换块集合
GET    /api/pages/{pk}/regions/{rid}/elements   元素：名称 + 范围
POST   /api/pages/{pk}/regions/{rid}/elements   批量增改（只补事实）
PATCH  /api/pages/{pk}/elements/{lid}           改人填字段
DELETE /api/pages/{pk}/elements/{lid}           删除
GET    /api/pages/{pk}/regions/{rid}/shot       直接返回 PNG
```
"""
from __future__ import annotations

import gzip
import json
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.status import HTTP_304_NOT_MODIFIED

from traceview.api import (
    services_locators,
    services_materialize,
    services_pages,
    services_regions,
    services_shot,
)
from traceview.model import NotFound
from traceview.store import layout

router = APIRouter(prefix="/api", tags=["pages"])

#: 与 ``services_materialize._SAFE_NAME`` 同一判据。读端点被打得更频繁，
#: 它必须自己能守门，不依赖写路径的内部常量。
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def _safe(value: str, what: str) -> str:
    if not _SAFE.match(value):
        raise NotFound(f"{what} {value} 不存在")
    return value


def _page(page_key: str) -> dict:
    """校验 key 并确认页面存在。"""
    _safe(page_key, "页面")
    return services_pages.read_meta(page_key)


# ---------------------------------------------------------------------------
# 迁移
# ---------------------------------------------------------------------------
#
# ``GET /api/pages/tree`` **不在这里**：它已经在 ``routes_archives.py`` 里，
# 而且本来就调 ``services_materialize.page_tree()``（本次已扩成带 page_key 与
# 计数的版本）。同一条路径写两遍会让 FastAPI 报 duplicate operation id，
# 而"两个都注册、谁先谁生效"是靠注册顺序决定的行为 —— 那种顺序依赖是隐患。


class MigrateBody(BaseModel):
    """迁移请求。

    ``dry_run`` 默认 **True**：迁移是改数据的动作，要显式说"确认执行"。
    默认就写盘的接口，一次好奇的点击就会动掉别人辛苦标的块。
    """

    dry_run: bool = Field(default=True, description="只算不写；确认无误后传 false")
    backup: bool = Field(default=True, description="迁移前给旧文件留 .bak（已存在则不覆盖）")


@router.post("/pages/migrate")
def post_migrate(body: MigrateBody):
    """把归档级 ``regions/1`` + ``locators/1`` 搬到 URL 级。

    合并规则是**按 signature 合并块、按 selector 合并标注**，返回体里
    ``name_conflicts`` 会列出"同签名不同名字"的情况——那是启发式可能出错的地方，
    宁可让人看见也不猜。
    """
    manifests = services_materialize.list_archives()
    backup_made: list[str] = []
    if not body.dry_run and body.backup:
        backup_made = services_pages.backup_legacy(manifests)

    report = services_pages.migrate(manifests, dry_run=body.dry_run)
    report["backup_files"] = backup_made
    return report


# ---------------------------------------------------------------------------
# 页面详情：一次给齐四件事
# ---------------------------------------------------------------------------


@router.get("/pages/{page_key}")
def get_page(
    page_key: str,
    archive_key: str = "",
    include_dom: str = "outline",
    elements_limit: int = 120,
):
    """一个 URL 的完整画像。

    四件事一次返回，因为调用方（MCP 工具、页面详情）总是同时需要它们：
    - ``url``：归一化路径（**不含 host**）
    - ``dom``：DOM 信息（来自冻结视图，不是重新解析）
    - ``regions``：切块（以 ``archive_key`` 那份归档为视角）
    - 每块的 ``shot``：可读取的截图地址

    ``archive_key`` 留空 = 取该页最新归档。
    """
    meta = _page(page_key)
    manifests = services_materialize.list_archives()
    owned = services_pages.archives_of(page_key, manifests)
    if not owned:
        raise NotFound(f"页面 {page_key} 名下没有归档")

    chosen = None
    if archive_key:
        _safe(archive_key, "归档")
        chosen = next(
            (m for m in owned if str(m.get("archive_key")) == archive_key), None
        )
        if chosen is None:
            raise NotFound(f"归档 {archive_key} 不属于页面 {page_key}")
    else:
        chosen = owned[-1]

    chosen_key = str(chosen.get("archive_key"))
    locators = services_locators.read_locators(page_key)["locators"]
    regions = services_pages.regions_view(page_key, chosen_key, locators=locators)

    if include_dom not in ("none", "outline", "elements"):
        raise HTTPException(
            status_code=422,
            detail={
                "error": "bad_arguments",
                "argument": "include_dom",
                "expect": "none | outline | elements",
            },
        )

    dom = _dom_info(chosen_key, include_dom, max(0, min(elements_limit, 400)))

    return {
        "page_key": page_key,
        "url": services_pages.url_of(meta),
        "url_kind": "pattern",
        "archive_count": len(owned),
        "region_count": len(regions),
        "locator_count": len(locators),
        "archive_key": chosen_key,
        "archives": [
            {
                "archive_key": str(m.get("archive_key")),
                "label": m.get("label") or "",
                "created_at": m.get("created_at") or "",
                "viewport": {
                    "w": m.get("viewport_w"),
                    "h": m.get("viewport_h"),
                },
                "resource_count": m.get("resource_count") or 0,
                "missing_resource_count": m.get("missing_resource_count") or 0,
                "box_count": sum(
                    1 for r in regions if chosen_key in (r.get("archives") or [])
                ),
            }
            for m in owned
        ],
        "dom": dom,
        "regions": regions,
    }


def _dom_info(archive_key: str, mode: str, limit: int) -> dict:
    """DOM 信息。

    ★ 数据来源是**冻结视图**（``view.json.gz``），不是重新解析 zip：归档一旦
      脱离源 trace，"当时元素是什么样"只能靠这份冻结数据回答，而它已经与
      ``/view`` 完全同形。重新解析会得到"今天重跑一遍会是什么样"，那是两件事。
    """
    path = layout.archive_view_json(archive_key)
    base: dict = {"source": "frozen_view", "archive_key": archive_key}
    if not path.is_file():
        return {**base, "available": False, "why": "no_view"}
    try:
        view = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, json.JSONDecodeError, gzip.BadGzipFile):
        return {**base, "available": False, "why": "view_corrupt"}

    elements = view.get("elements") or []
    base["available"] = True
    base["viewport"] = view.get("viewport")
    base["total_elements"] = view.get("total_elements") or len(elements)
    if mode == "none":
        return base

    flat = _flatten(elements)
    by_tag: dict[str, int] = {}
    for item in flat:
        tag = str(item.get("tag") or "")
        by_tag[tag] = by_tag.get(tag, 0) + 1
    base["by_tag"] = dict(sorted(by_tag.items(), key=lambda kv: -kv[1])[:20])
    base["interactive"] = sum(
        1 for item in flat if str(item.get("tag") or "") in _INTERACTIVE_TAGS
    )
    base["outline"] = _outline(elements, depth=2)

    if mode == "elements":
        base["elements"] = [_lite(item) for item in flat[:limit]]
        base["returned"] = min(len(flat), limit)
        base["has_more"] = len(flat) > limit
    return base


_INTERACTIVE_TAGS = frozenset({"a", "button", "input", "select", "textarea", "label"})


def _flatten(elements: list[dict]) -> list[dict]:
    out: list[dict] = []
    stack = list(reversed(elements))
    while stack:
        item = stack.pop()
        out.append(item)
        children = item.get("children") or []
        stack.extend(reversed(children))
    return out


def _lite(item: dict) -> dict:
    """``lite`` 投影：只留 ``i/tag/depth/sel/text``。

    与 ``serializers.element_to_dict(lite=True)`` 同一口径 —— 但那边吃的是
    ``Element`` 对象，这边是冻结好的 dict，所以不能直接复用。**投影规则**必须
    一致，测试里两边对齐。
    """
    return {
        key: item[key]
        for key in ("i", "tag", "depth", "sel", "text")
        if item.get(key) not in (None, "")
    }


def _outline(elements: list[dict], depth: int) -> list[dict]:
    """结构摘要：深度 ≤ ``depth`` 的骨架。

    只给 tag/sel/text/children 计数，不给 children 实体 —— 调用方要的是
    "这页怎么切的"，不是"这页每个节点"。
    """
    if depth <= 0:
        return []
    out: list[dict] = []
    for item in elements:
        node = {
            "tag": item.get("tag"),
            "sel": item.get("sel"),
        }
        if item.get("text"):
            node["text"] = str(item["text"])[:60]
        children = item.get("children") or []
        if children:
            node["children"] = _outline(children, depth - 1)
            node["child_count"] = len(children)
        out.append(node)
    return out


# ---------------------------------------------------------------------------
# 切块
# ---------------------------------------------------------------------------


class RegionBoxBody(BaseModel):
    x: int = Field(ge=0, le=20_000)
    y: int = Field(ge=0, le=20_000)
    w: int = Field(ge=1, le=20_000)
    h: int = Field(ge=1, le=20_000)


class ViewportBody(BaseModel):
    """视口尺寸。``ge=100`` 是下界：比 100px 还小的视口不是真实浏览器。"""

    w: int = Field(ge=100, le=20_000)
    h: int = Field(ge=100, le=20_000)


class ScrollBody(BaseModel):
    """滚动偏移。下界是 **0**（滚不到负数），不是 100。"""

    x: int = Field(ge=0, le=20_000)
    y: int = Field(ge=0, le=20_000)


class RegionMemberBody(BaseModel):
    sel: str = Field(default="", max_length=500)
    tag: str = Field(default="", max_length=32)


class RegionBody(BaseModel):
    id: str = Field(default="", max_length=32, description="页面内唯一；新块可留空")
    name: str = Field(default="", max_length=80)
    kind: str = Field(default="block")
    signature: str = Field(default="", max_length=300)
    sel: str = Field(default="", max_length=500)
    box: RegionBoxBody | None = Field(
        default=None,
        description="只对这一份 archive_key 生效；不传 = 不动该块已记录的几何",
    )
    members: list[RegionMemberBody] | None = Field(default=None, max_length=32)


class RegionsSaveBody(BaseModel):
    """保存块集合。

    ★ ``archive_key`` **必填**：几何必须落在某一份快照上。给它默认值会让
      "在前端改个名字"顺手把框写到另一屏，而编辑者从没看过那一屏。
    """

    archive_key: str = Field(min_length=1, max_length=128)
    viewport: ViewportBody
    scroll: ScrollBody | None = None
    source: str = Field(default="manual", description="manual|auto|edited")
    regions: list[RegionBody] = Field(default_factory=list, max_length=64)


@router.get("/pages/{page_key}/regions")
def get_page_regions(page_key: str, archive_key: str = ""):
    """块的原始记录（含每块的 ``boxes``）。

    ``archive_key`` 给了就额外返回"以该归档为视角"的投影（``view``），
    不给就只返回真身 —— 真身里没有"当前框"这个概念，那取决于看哪一屏。
    """
    _page(page_key)
    data = services_regions.read_regions(page_key)
    if not archive_key:
        return data
    _safe(archive_key, "归档")
    return {
        **data,
        "archive_key": archive_key,
        "view": services_pages.regions_view(page_key, archive_key),
    }


@router.put("/pages/{page_key}/regions")
def put_page_regions(page_key: str, body: RegionsSaveBody):
    """整体替换**块集合**，几何只 upsert 本次 ``archive_key`` 那一份。

    返回体带 ``removed_regions`` / ``removed_elements``：删除是整体替换的
    副作用，必须说出来。
    """
    _page(page_key)
    _safe(body.archive_key, "归档")
    return services_regions.save_regions(page_key, body.model_dump())


# ---------------------------------------------------------------------------
# 元素标注
# ---------------------------------------------------------------------------


class ElementItemBody(BaseModel):
    selector: str = Field(min_length=1, max_length=500)
    tag: str = Field(default="", max_length=32)
    text: str = Field(default="", max_length=200)
    local_box: LocatorLocalBoxBody | None = None


class LocatorLocalBoxBody(BaseModel):
    x: int = Field(ge=-20_000, le=20_000)
    y: int = Field(ge=-20_000, le=20_000)
    w: int = Field(ge=0, le=20_000)
    h: int = Field(ge=0, le=20_000)


class CollectBody(BaseModel):
    items: list[ElementItemBody] = Field(min_length=1, max_length=128)
    archive_key: str = Field(default="", description="这批几何来自哪份快照")


class ElementPatchBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    desc: str | None = Field(default=None, max_length=500)
    note: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


@router.get("/pages/{page_key}/regions/{region_id}/elements")
def get_region_elements(page_key: str, region_id: str, archive_key: str = ""):
    """一块区域里的元素：**名称 + 元素范围**。

    刻意**不返回 selector**：这个接口回答的是"这块里有什么、各自占多大地方"，
    给人看、给模型看结构。要操作元素走 MCP 的 ``annotate_element``（它需要
    ``element_id``），不给 selector 是为了让"拿到 selector 就能点"这条捷径
    只存在于已明确鉴权的那一面。

    ``box`` 的可用性取决于 ``observed_in`` 与 ``archive_key`` 是否同一份快照：
    不同快照里元素位置未知，标 ``geometry_unknown`` 而不是给旧坐标。
    """
    _page(page_key)
    _safe(region_id, "区域")
    region = next(
        (
            r
            for r in services_regions.read_regions(page_key).get("regions") or []
            if str(r.get("id")) == region_id
        ),
        None,
    )
    if region is None:
        raise NotFound(f"区域 {region_id} 不存在")

    locators = [
        l
        for l in services_locators.read_locators(page_key)["locators"]
        if str(l.get("region_id")) == region_id
    ]

    boxes = region.get("boxes") or {}
    view = archive_key or (
        max(boxes, key=lambda k: str(boxes[k].get("observed_at") or "")) if boxes else ""
    )
    box = boxes.get(view) if view else None

    elements = []
    unnamed = 0
    for loc in locators:
        name = str(loc.get("name") or "")
        if not name:
            unnamed += 1
        item: dict = {"id": loc.get("id"), "name": name, "tag": loc.get("tag") or ""}
        if loc.get("text"):
            item["text"] = loc.get("text")
        if loc.get("observed_in") and view and loc.get("observed_in") == view and loc.get(
            "local_box"
        ):
            item["box"] = loc["local_box"]
        elif loc.get("local_box"):
            item["why"] = "geometry_from_other_snapshot"
            item["observed_in"] = loc.get("observed_in") or ""
        elements.append(item)

    out = {
        "page_key": page_key,
        "region": {
            "id": region.get("id"),
            "name": region.get("name") or "",
            "kind": region.get("kind") or "block",
            "box": (
                {k: box.get(k) for k in ("x", "y", "w", "h")} if box else None
            ),
        },
        "archive_key": view,
        "total": len(elements),
        "unnamed": unnamed,
        "elements": elements,
    }
    if region.get("members"):
        out["members"] = region["members"]
    if box is None:
        out["region"]["why"] = "not_annotated_in_archive"
    return out


@router.post("/pages/{page_key}/regions/{region_id}/elements")
def post_collect_elements(page_key: str, region_id: str, body: CollectBody):
    """把一批元素采集进这块区域（按 selector 去重，不动人填字段）。"""
    _page(page_key)
    _safe(region_id, "区域")
    return services_locators.collect(
        page_key, region_id, body.model_dump(), archive_key=body.archive_key, actor="human"
    )


@router.patch("/pages/{page_key}/elements/{locator_id}")
def patch_element(page_key: str, locator_id: str, body: ElementPatchBody):
    _page(page_key)
    _safe(locator_id, "标注")
    return services_locators.update_locator(
        page_key, locator_id, body.model_dump(exclude_unset=True)
    )


@router.delete("/pages/{page_key}/elements/{locator_id}")
def delete_element(page_key: str, locator_id: str):
    _page(page_key)
    _safe(locator_id, "标注")
    return services_locators.delete_locator(page_key, locator_id)


# ---------------------------------------------------------------------------
# 截图
# ---------------------------------------------------------------------------


@router.get("/pages/{page_key}/regions/{region_id}/shot")
def get_region_shot(page_key: str, region_id: str, archive_key: str, request: Request):
    """切块截图。**直接返回 PNG 字节**，不是 JSON 里套 base64。

    ETag 由 ``hash8``（框 + 视口 + 渲染器版本）算：框变了 ETag 就变，
    浏览器与 MCP 都不会拿到旧图。
    """
    _page(page_key)
    _safe(region_id, "区域")
    _safe(archive_key, "归档")

    manifest = services_materialize.read_manifest(archive_key)
    regions = services_regions.read_regions(page_key)
    region = next(
        (r for r in regions.get("regions") or [] if str(r.get("id")) == region_id), None
    )
    if region is None:
        raise NotFound(f"区域 {region_id} 不存在")

    box = (region.get("boxes") or {}).get(archive_key)
    if box is None:
        others = sorted((region.get("boxes") or {}))
        raise HTTPException(
            status_code=404,
            detail={
                "error": "not_annotated_in_archive",
                "detail": f"区域 {region_id} 在归档 {archive_key} 里没有几何",
                "annotated_in": others,
            },
        )

    shot = services_shot.render(archive_key, region_id, box, manifest)
    if shot.get("png") is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": shot.get("reason") or "renderer_unavailable",
                "detail": shot.get("detail") or "",
            },
        )

    etag = f'"{shot["hash8"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=HTTP_304_NOT_MODIFIED)

    return Response(
        content=shot["png"],
        media_type="image/png",
        headers={
            "ETag": etag,
            "Cache-Control": "no-cache",
            # 渲染器版本与资源缺失一起回：图有问题时能从响应头直接解释
            "X-Shot-Version": str(shot.get("shot_version") or ""),
            "X-Resource-Missing": str(manifest.get("missing_resource_count") or 0),
        },
    )


__all__ = ["router"]
