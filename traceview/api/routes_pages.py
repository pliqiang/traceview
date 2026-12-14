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
GET    /api/pages/{pk}                          四件事：url / DOM / 切块（含名称+范围）/ 截图地址
GET    /api/pages/{pk}/diff                     两份快照的块级对比（left=之前，right=现在）
GET    /api/pages/{pk}/regions                  块（以某份归档为视角）
PUT    /api/pages/{pk}/regions                  整体替换块集合
GET    /api/pages/{pk}/elements                 这一页的全部标注（跨快照一份）
POST   /api/pages/{pk}/regions/{rid}/elements   批量增改（只补事实）
PATCH  /api/pages/{pk}/elements/{lid}           改人填字段
DELETE /api/pages/{pk}/elements/{lid}           删除
GET    /api/pages/{pk}/regions/{rid}/shot       直接返回 PNG
```

★ 没有"单独取切块元素"的端点：切块的**名称 + 范围**就在
``GET /api/pages/{pk}`` 的 ``regions[]`` 里（``name`` + ``range``，``range`` 是
存储里 ``boxes[archive_key]`` 的原样）。要元素清单就走
``GET /api/pages/{pk}/elements``（全页一份）后按 ``region_id`` 过滤 ——
"这块里有哪些元素"是**容器的过滤结果**，不是容器的一个属性，为它单开端点
会让同一份事实有两个来源。MCP 侧的 ``annotate_element(action=list)`` 做的就是这件事。
"""
from __future__ import annotations

import gzip
import json
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, model_validator
from starlette.status import HTTP_304_NOT_MODIFIED

from traceview.api import (
    services_candidates,
    services_candidates_store,
    services_diff,
    services_liveness,
    services_locator_verify,
    services_locators,
    services_materialize,
    services_pages,
    services_regions,
    services_shot,
    services_snapshot_ref,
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
    regions = services_pages.regions_view(page_key, chosen_key)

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


@router.get("/pages/{page_key}/diff")
def get_page_diff(page_key: str, left: str, right: str):
    """同一页面的两份快照，**块级**对比。

    ``left`` 是基准（"之前"），``right`` 是后来（"现在"）。两个都必填：
    给它默认值就意味着"拿最新的当基准"或"拿第一份当基准"，两种猜测都会让人
    看反方向（``delta`` 的符号全错），而看反了不会报错、只会得到相反结论。

    ★ 返回体里的 ``limits`` 必须一并读：这份 diff **只有块级**（元素级做不到，
      理由写在里面）。跳过它就会误以为"元素数没变等于页面没变"。
    """
    _page(page_key)
    # ★ 不能再用 `_safe()`：它守的是 archive_key（`[A-Za-z0-9._-]`），
    #   而快照引用里有点号冒号（`trc:5:frame@main:2:after`）—— 会被判非法。
    #   引用的合法性由 `parse_ref` 判，`services_diff.compare` 里还会再解析一次
    #   （它是所有入口的公共层，不能指望路由替它把关）。
    return services_diff.compare(page_key, left, right)


@router.get("/pages/{page_key}/locator-verify")
def get_locator_verify(
    page_key: str,
    base: str,
    head: str,
    source: str = "both",
    limit: int = 1000,
):
    """把**旧屏**的定位拿到**新屏**上验证还匹配得上吗。

    ``base`` 是基准（"改造前"），``head`` 是后来（"改造后"）。两个都必填，
    理由与 ``/diff`` 完全相同：给默认值必然要猜一个方向，而看反了不报错。

    ``source``：``saved``（只看已保存定位）/ ``collected``（只看采集候选）/
    ``both``（默认，已保存在前）。

    ★ 与 ``/liveness`` 的分工：那个回答"在**这一屏**上还指得准吗"（只读已保存
      定位、比对指纹、四态是 ok/gone/ambiguous/mismatch/unsupported）。
      本接口回答"**换了一屏**还匹配吗"，要把定位在**两份**快照上各求一次，
      说出**转移**（ok/regressed/recovered/changed/invalid）。
      两个问题、两套输入、两种失败模式 —— 合并会让 ``status`` 字段的含义
      取决于调用方式。

    ★ ``GET`` 而不是 ``POST``：纯只读、可缓存，与 ``/diff`` 同口径。
      这个接口不写任何东西。

    ★ 返回体的 ``limits`` 必须一并读：本接口**只从旧屏取定位**，
      新屏新增的元素不在范围内 —— 跳过它会以为"四态是完整判断"。
    """
    _page(page_key)
    # ★ 这里**不能**用 `_safe()`：它是 archive_key 的守卫（`[A-Za-z0-9._-]`），
    #   而快照引用里有点号冒号（`trc:5:frame@main:2:after`）—— 会被判非法，
    #   于是每个虚拟引用都 404，看起来像"这份快照不存在"。
    #   引用的合法性由 `parse_ref` 自己判，它给出的错误信息也更具体。
    try:
        # 解析一次就够：这里只借它做**校验**（非法引用要 422，而不是让
        # 下游去猜）。真实的解析发生在 `verify` 内部，它拿到的仍是原文。
        services_snapshot_ref.parse_ref(base)
        services_snapshot_ref.parse_ref(head)
    except services_snapshot_ref.RefError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "ref_invalid",
                "message": exc.message,
                "valid": [
                    "arc:<archive_key>（或裸 archive_key）",
                    "trc:<trace_id>:<frame_id>:<seq>:<phase>",
                ],
            },
        ) from None
    if base == head:
        # 同一份快照自己比自己，每一条都会是 ok —— 那不是结论，是没做事。
        # 与 ``/diff`` 一样在入口挡住，别让它产出一份看起来正常的空转结果。
        raise HTTPException(
            status_code=422, detail="base 与 head 是同一份快照，无法对比"
        )
    if source not in services_locator_verify.VALID_SOURCES:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "source_invalid",
                "got": source,
                "valid": list(services_locator_verify.VALID_SOURCES),
            },
        )
    if limit <= 0:
        raise HTTPException(status_code=422, detail="limit 必须大于 0")
    return services_locator_verify.verify(
        page_key, base, head, source=source, limit=limit
    )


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
    """跨同级元素标注时的一个成员元素。

    ★ 必须有 ``box``：成员的框是拖框标注时**当场量出来**的唯一真值，
      没有第二处来源（只能重渲染再量一次，而那是另一个数）。少了这个字段，
      请求体能过 Pydantic 校验、框被静默丢掉，最后存成"成员只有 sel/tag"
      —— 而读侧完全看不出来是"没传"还是"被吃了"。
    """

    sel: str = Field(default="", max_length=500)
    tag: str = Field(default="", max_length=32)
    box: RegionBoxBody | None = Field(
        default=None,
        description="本快照量出来的框；不传 = 不动该成员已记录的几何",
    )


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

    ★ 还带 ``view``：与 ``GET .../regions?archive_key=`` 同形。前端保存后要把
      响应直接写进缓存（否则下一次标注会拿失效前的旧列表，把刚存进去的块
      当成"没传"再删一遍），而缓存里的形状必须和查询一致 —— 少一个 ``view``
      会让界面在重新拉取之前**把所有块画成不存在**。
    """
    _page(page_key)
    _safe(body.archive_key, "归档")
    saved = services_regions.save_regions(page_key, body.model_dump())
    return {
        **saved,
        "archive_key": body.archive_key,
        "view": services_pages.regions_view(page_key, body.archive_key),
    }


# ---------------------------------------------------------------------------
# 元素标注
# ---------------------------------------------------------------------------


class ElementItemBody(BaseModel):
    """一条采集进来的元素。

    ★ 后三个字段是**来源标记**：这条标注是从 AI 候选采纳的（M6 / T6-8）。

      · 三个字段**全部有默认值**，所以老客户端（不带它们）完全不受影响 ——
        既不用改请求，也不会因为缺字段拿到 422。
      · 这个模型刻意**不**设 ``extra="forbid"``（与全文件一致）：前端将来多传
        一个字段不该让一次采集整体失败。
      · 只有 ``from_ai`` 为真时，后两个字段才会被写进 ``locators.json``
        （见 ``services_locators._clean_item``）—— 普通采集项的落盘数据里
        **不会**多出三个空字段，既有数据的形状一点不变。
    """

    selector: str = Field(min_length=1, max_length=500)
    tag: str = Field(default="", max_length=32)
    text: str = Field(default="", max_length=200)
    local_box: LocatorLocalBoxBody | None = None

    #: 这条是从 AI 候选采纳的。`False`（默认）= 人采集的。
    from_ai: bool = False
    #: 采纳的是哪一条 AI 候选（`ai_suggestions.json` 里那条的 `key`）。
    #:
    #: ★ 这里**故意不设 `max_length=64`**，虽然 M5 的 ``MAX_KEY = 64`` 是同一个
    #:   概念。理由是这个字段的收口方式应当与同文件里 `text`（`<=200` 在
    #:   ``_clean_item`` 里**截断**而不是拒收）保持一致：它是一条**溯源注记**，
    #:   不是请求语义的一部分 —— 为一个超长的辅助字段让整次采集 422，
    #:   等于让人因为"AI 的 key 长了点"而丢掉一个他明确要的定位。
    #:   截断到 64 的动作在 ``services_locators._clean_item`` 里做，判据只有一份。
    ai_suggestion_key: str = Field(default="", max_length=512)
    #: 采纳时间（ISO 时间戳）。同上：宽松收、按 40 截断。
    ai_generated_at: str = Field(default="", max_length=512)


class LocatorLocalBoxBody(BaseModel):
    x: int = Field(ge=-20_000, le=20_000)
    y: int = Field(ge=-20_000, le=20_000)
    w: int = Field(ge=0, le=20_000)
    h: int = Field(ge=0, le=20_000)


class CollectBody(BaseModel):
    items: list[ElementItemBody] = Field(min_length=1, max_length=128)
    archive_key: str = Field(default="", description="这批几何来自哪份快照")


class TemplateVariableBody(BaseModel):
    """变量模板里的「变量」定义。

    ★ 只有两个字段，因为**取值位置不再由人选择**：
      「文本还是属性」「从哪个节点取」表达式自己已经说清楚了
      （``[normalize-space()="{{name}}"]`` 取文本、``[@title="{{name}}"]``
      取 title），多存一份就必然出现"人填的属性名和表达式里比较的属性不是
      同一个"这种不可能自查的错误。前端 ``deriveValueExpr`` 从表达式反推，
      推不出来就如实报"判不了"。

    ★ ``pattern`` 可以**留空** = 不额外过滤，整族都算命中。
      这条不变量是"留空"而不是"必填"，因为：
      · 表达式本身已经能唯一描述这一族（``div.file-name[title="{{name}}"]``
        里 base 已经收窄到这一族了）；
      · 强制填正则会让"我只想圈出这一族、不想再按值筛"变成必须写 `^.+$`——
        一个形式主义的字段，而它会让人以为"不写正则就不成立"。
      实测踩到：新建模板默认 pattern 为空，后端 min_length=1 → **保存直接 422**，
      而界面上没有任何提示。留空合法才是诚实的契约。

    ★ ``desc`` 也允许留空：前端会用「取值位置 + base」自动派生出
      ``title 上的 name`` 这类说明。它只是给人看的注释，不是匹配条件 ——
      拿它当必填，等于让一个纯注释字段阻断保存。
    """

    name: str = Field(min_length=1, max_length=32)
    #: 取值来源的**语义说明**（原来叫 label）。留空 → 前端自动派生。
    desc: str = Field(default="", max_length=80)
    #: 正则源码（JS 语法）。留空 = 不额外过滤，整族都算命中。
    pattern: str = Field(default="", max_length=200)

    model_config = {"extra": "forbid"}


class TemplateBody(BaseModel):
    """一条标注的**可选附加模板层**：一个表达式 + 一个命名变量 → 一组同模板元素。

    ``expression`` 是唯一真源（人可编辑，含且仅含一个 ``{{name}}``）；
    ``base`` 是派生的集合选择器；``syntax`` 决定服务端能否对它做自动检测。
    三者都由前端 ``composeTemplate`` 导出，这里不重算。

    ★ 为什么 ``{{name}}`` 必须恰好一次：重复或缺失会让「绑定取值」失去唯一
      含义，而界面只会显示一个变量 —— 一个会说谎的表单比没有更糟。
    ★ 服务端**只校验最小不变量**，不重复实现「末尾方括号组」解析：那条规则
      属于前端唯一真源。这里若再解析一遍，两处对「合法表达式」的定义必然漂移。
    """

    expression: str = Field(min_length=1, max_length=500)
    base: str = Field(min_length=1, max_length=500)
    syntax: str = Field(pattern=r"^(css|xpath)$")
    variable: TemplateVariableBody

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def _check_placeholder(self) -> "TemplateBody":
        token = "{{" + self.variable.name + "}}"
        if self.expression.count(token) != 1:
            raise ValueError(f"expression 里 {token} 必须恰好出现一次")
        if "{{" in self.base or "}}" in self.base:
            raise ValueError("base 是集合选择器，不能含 {{...}} 占位符")
        return self


class ElementPatchBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    desc: str | None = Field(default=None, max_length=500)
    note: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None
    #: ``template: null`` = 清除模板；字段缺省 = 不动（``exclude_unset`` 语义）。
    template: TemplateBody | None = None


@router.post("/pages/{page_key}/regions/{region_id}/elements")
def post_collect_elements(page_key: str, region_id: str, body: CollectBody):
    """把一批元素采集进这块区域（按 selector 去重，不动人填字段）。"""
    _page(page_key)
    _safe(region_id, "区域")
    return services_locators.collect(
        page_key, region_id, body.model_dump(), archive_key=body.archive_key, actor="human"
    )


@router.post("/pages/{page_key}/elements/collect-all")
def post_collect_whole_page(page_key: str, body: CollectBody):
    """整页采集：把元素收进本页定位库，**不归属任何块**。

    ★ 为什么单独一条路由，而不是让上面那条接受空 ``region_id``：
      那条的 ``region_id`` 在**路径里**（``/regions/{region_id}/elements``），
      空串会拼成 ``/regions//elements`` —— 那是非法路径，实际会 404，
      不会变成"整页"。路径形态决定了这两种语义必须分开。

    ★ 落盘的 ``region_id`` 是空串，和 ``orphan_regions`` 清空后的状态
      同形 —— "没有容器的标注"本来就是合法状态（见 ``get_page_elements``
      的说明），所以读侧不需要新增分支。
    """
    _page(page_key)
    return services_locators.collect(
        page_key, "", body.model_dump(), archive_key=body.archive_key, actor="human"
    )


@router.get("/pages/{page_key}/elements")
def get_page_elements(page_key: str):
    """这一页的**全部**标注（页面级真身，跨快照共用一份）。

    ★ 这是"这个 URL 有哪些标注"，**不是**"这块区域有哪些元素"。后者不是
      切块的属性：块只是容器，按块看就在调用方按 ``region_id`` 过滤（容器语义
      本来就该这么用），不需要第二套数据来源、也不需要按区域切分的端点。

    ★ 失去容器的标注（``region_id == ""``，块被删过）**也在这里**：它们是人的
      判断，不能因为没有容器就从列表里消失。
    """
    _page(page_key)
    return services_locators.read_locators(page_key)


@router.get("/pages/{page_key}/liveness")
def get_page_liveness(page_key: str, archive_key: str = "", region_id: str = ""):
    """这一页（或**这一块**）的已保存定位在**某份快照**上还指得准吗。

    ``archive_key`` 不给就用这一页最新的归档。这是 ③（修复）的**检测**一步：
    只说"哪几条坏了、坏在哪"，**不自动改**任何东西。

    ``region_id`` 给了就只查这块。界面面板是块尺度的（标题上的「定位 29」
    就是这块的条数），结论也必须是块尺度的 —— 否则会出现"面板 7 条、
    检查 75 条"这种两个都对却互相打脸的数字。

    ★ 为什么不做成自动修复：实测（75 条标注 / 426 候选池）位置类相似度
      在页面位移 400px 后只剩 40/75 能配对，而 class 权重几乎无区分力
      （69/75 个目标的 class 集合完全相同）。一个会说谎的自动修复
      比不修更糟 —— 它会静默把资产指向错元素，还回报"已修复"。
    """
    _page(page_key)
    data = services_locators.read_locators(page_key)
    locators = data.get("locators") or []
    if not locators:
        return {
            "archive_key": archive_key,
            "scope": "region" if region_id else "page",
            "region_id": region_id,
            "total": 0,
            "page_total": 0,
            "counts": {},
            "broken": [],
            "undetermined": [],
            "ok": [],
        }

    target = archive_key.strip()
    if not target:
        # 没指定就挑这一页最新的归档：检测要跑在"现在长什么样"的那一屏上
        target = _latest_archive_for_page(page_key)
    _safe(target, "归档") if target else None
    if not target:
        raise NotFound("这一页还没有任何归档，无法检测")

    return services_liveness.check_page(locators, target, region_id=region_id.strip())


def _latest_archive_for_page(page_key: str) -> str:
    """这一页最新的归档 key（按 manifest 的 created_at）。没有就返回空串。"""
    try:
        for archive in services_materialize.list_archives():
            if archive.get("page_key") == page_key:
                return str(archive.get("archive_key") or "")
    except Exception:  # noqa: BLE001
        return ""
    return ""


class BackfillBody(BaseModel):
    """补算指纹的请求。

    ``dry_run`` 默认 **True**：它会写 ``locators.json``。默认就写盘的接口，
    一次好奇的点击就会动掉别人辛苦标的判断依据。
    """

    archive_key: str = Field(default="", description="在哪份快照上补算；空=最新归档")
    dry_run: bool = Field(default=True, description="只算不写；确认后传 false")
    only_missing: bool = Field(default=True, description="只补没有指纹的（默认且推荐）")


@router.post("/pages/{page_key}/fingerprints/backfill")
def post_backfill_fingerprints(page_key: str, body: BackfillBody):
    """给没有指纹的历史标注补算指纹。

    ★ 为什么需要这个动作：指纹是这一版才有的能力，已存的标注全都没有。
      不补的话，检测会把它们永远报成 ``unsupported`` ——
      新功能上了，历史数据一条都用不上。
    """
    _page(page_key)
    target = body.archive_key.strip() or _latest_archive_for_page(page_key)
    if not target:
        raise NotFound("这一页还没有任何归档，无处补算")
    _safe(target, "归档")

    if body.dry_run:
        # 只读预演：走同一条算路，但不落盘。用 dry_run 复用 check_page 的取数，
        # 返回"能补几何条"，让人在写盘前就能看出值不值得做。
        from traceview.api import services_fingerprint

        tree = services_fingerprint.TreeCache()
        data = services_locators.read_locators(page_key)
        locators = data.get("locators") or []
        would_fill = 0
        would_miss = 0
        for loc in locators:
            if loc.get("fingerprint"):
                continue
            # ★ 与真实补算同一条判据：模板行会被跳过，不能算进 would_fill
            #   （否则 dryRun 说"能补 3 条"，真跑只补了 2 条 —— 一个会说谎的预演）。
            if isinstance(loc.get("template"), dict):
                would_miss += 1
                continue
            selector = str(loc.get("selector") or "").strip()
            status, nodes = tree.resolve(target, selector) if selector else ("miss", [])
            if status == "hit" and nodes:
                would_fill += 1
            else:
                would_miss += 1
        return {
            "dry_run": True,
            "archive_key": target,
            "total": len(locators),
            "already_had": sum(1 for loc in locators if loc.get("fingerprint")),
            "would_fill": would_fill,
            "would_skip": would_miss,
            "written": False,
        }

    return services_liveness.backfill_fingerprints(page_key, target)


@router.patch("/pages/{page_key}/elements/{locator_id}")
def patch_element(page_key: str, locator_id: str, body: ElementPatchBody):
    _page(page_key)
    _safe(locator_id, "标注")
    # ★ 标量字段用 exclude_unset：没传的 name/desc/note/enabled 不许被覆盖。
    payload = body.model_dump(exclude_unset=True, exclude={"template"})
    if "template" in body.model_fields_set:
        tpl = body.template
        # ★ 模板**整块替换**，不能用 exclude_unset：嵌套模型会继承外层的
        #   exclude_unset，把带默认值的字段一起丢掉，落盘就成了一个缺字段的
        #   半截对象。这里显式 dump 全部字段，保证 variable 的 name/desc/pattern
        #   都写进去。
        # ★ 不再需要 by_alias：去掉 ``from_``（它当时是为了 ``from`` 这个
        #   Python 关键字）之后，模型里已经没有别名了。
        payload["template"] = tpl.model_dump(mode="json") if tpl is not None else None
    return services_locators.update_locator(page_key, locator_id, payload)


@router.delete("/pages/{page_key}/elements/{locator_id}")
def delete_element(page_key: str, locator_id: str):
    _page(page_key)
    _safe(locator_id, "标注")
    return services_locators.delete_locator(page_key, locator_id)


# ---------------------------------------------------------------------------
# 定位候选（非正式层：`pages/{page_key}/candidates.json`）
# ---------------------------------------------------------------------------
#
# 这两个端点是**采集路径的附加上报**，不是保存路径的一部分：
# 前端在 `locators.json` 写成功之后才调 POST，失败只 warn（`Pages.tsx` 那边
# 明确不阻断保存）。所以这里刻意**不做任何"顺手写入正式层"的事** ——
# 本组端点对 `locators.json` / `regions.json` 一行都不会写。


class CandidateBody(BaseModel):
    """一条候选。

    ★ 四个字段与前端 ``LocatorCandidate``（``locator.ts`` :103）同名同序。
      ``confidence`` 就是前端的分数（0–100），不是另一个概念。
    """

    locator: str = Field(min_length=1, max_length=500)
    confidence: int = Field(ge=0, le=100)
    basis: str = Field(min_length=1, max_length=32)
    why: str = Field(default="", max_length=200)


class CandidateElementBody(BaseModel):
    """一个元素（按**身份 selector** 索引）的候选集合。

    ★ ``selector`` 是**身份 selector**（``stableSelector()`` 的结果），不是候选里
      的任何一条 —— 它与 ``locators.json`` 里那条标注的 ``selector`` 是同一个
      字符串，这正是"采集前后能配上"的唯一依据（见
      ``services_candidates_store`` 模块头）。

    ★ ``tag`` / ``text`` 只是给人看的路标，允许为空：读侧拿它们显示"这条候选
      属于哪个元素"，真正的键是 selector。
    """

    selector: str = Field(min_length=1, max_length=500)
    tag: str = Field(default="", max_length=32)
    text: str = Field(default="", max_length=200)
    candidates: list[CandidateBody] = Field(default_factory=list, max_length=16)


class CandidatesPutBody(BaseModel):
    """前端采集后上报的一批候选。

    ★ ``archive_key`` **必填**：候选是"这一屏上这个元素的几种写法"，换一屏就是
      另一组。给它默认值会让"在任何快照上采集都写到同一个分区"，而那正是
      ``docs/ai-locator-v3-plan.md`` §5.4 说的"跨快照复用不够格"。
    """

    archive_key: str = Field(min_length=1, max_length=128)
    #: ``collect``（前端上报）| ``recompute``（服务端复算）。
    #: 这里只接受 ``collect``：复算那条路由由服务端自己写，不该由客户端伪造。
    source: str = Field(default="collect")
    elements: list[CandidateElementBody] = Field(default_factory=list, max_length=512)


@router.post("/pages/{page_key}/candidates")
def post_page_candidates(page_key: str, body: CandidatesPutBody):
    """上报一批候选（前端采集后调用）。**不触碰任何正式层**。

    ★ 为什么允许 ``elements`` 为空：一次采集可能被"全是重复元素"整批丢掉
      （``Pages.tsx`` 的 ``fresh.length === 0`` 分支），那时没有新元素要上报，
      但**不该**因此报错 —— 上报是尽力而为的附加动作，不是一次事务。

    ★ 为什么 ``source`` 只收 ``collect``：见 :class:`CandidatesPutBody` 的说明。
      ``recompute`` 是服务端的结论，客户端没有资格声明。
    """
    _page(page_key)
    _safe(body.archive_key, "归档")
    if body.source != "collect":
        raise HTTPException(
            status_code=422,
            detail={
                "error": "bad_arguments",
                "argument": "source",
                "expect": "collect（recompute 由服务端自己写）",
            },
        )
    elements = [item.model_dump() for item in body.elements]
    part = services_candidates_store.clean_partition(
        page_key, body.archive_key, "collect", elements
    )
    # ★ merge=True：前端**每次保存只上报当前 1 个元素**（"一条一条保存"是刻意的
    #   交互）。整分区覆盖会让"采 10 条存 10 次 → 只剩最后 1 条有候选"，
    #   而工具照常 200、数量也"非零"，看不出任何异常。
    #   合并语义 = 新键追加、同键替换（见 services_candidates_store._merge_by_selector）。
    data = services_candidates_store.write_partition(
        page_key, body.archive_key, part, merge=True
    )
    return {
        "page_key": page_key,
        "archive_key": body.archive_key,
        "source": "collect",
        "stored": len(part["by_selector"]),
        "revision": data.get("revision"),
        "saved_at": data.get("saved_at"),
    }


@router.get("/pages/{page_key}/candidates")
def get_page_candidates(page_key: str, archive_key: str = ""):
    """读候选。

    - 给 ``archive_key``：返回该归档的完整分区 + ``source``（``cached``/``recompute``）。
    - 不给：返回**分区索引**（每行一条元数据，不含候选全文）。

    ★ 不给 ``archive_key`` 时不"猜最新归档"：候选是"这一屏上这个元素的写法"，
      猜一个会让调用方拿到一批与自己问的快照无关的候选，而且看起来完全正常。
      索引里列出哪些归档有候选，让调用方自己挑。

    ★ ``source`` 字段必须回给前端/调用方：``cached`` 可能是上次复算的结果，
      也可能是人当时上报的那份（``partition.source`` 说明是哪一种）。
      两者在"保存前后候选不一样"的追问里是两个不同答案。
    """
    _page(page_key)
    if not archive_key:
        return {
            "page_key": page_key,
            "archive_key": "",
            "partitions": services_candidates_store.archive_index(page_key),
        }
    _safe(archive_key, "归档")
    result = services_candidates.ensure_candidates(page_key, archive_key)
    part = result["partition"]
    return {
        "page_key": page_key,
        "archive_key": archive_key,
        "source": result["source"],
        "generated_at": part.get("generated_at") or "",
        "partition_source": part.get("source") or "",
        "by_selector": part.get("by_selector") or {},
    }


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
