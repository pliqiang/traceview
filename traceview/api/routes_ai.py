"""``/api/ai/*`` 的 HTTP 面：4 个端点 + 统一 503（M5 / T5-12、T5-13）。

这一层只做四件事：**校验参数 → 调 service → 展平错误 → 返回**。
所有语义都在 ``services_ai_suggest`` / ``services_ai_suggest_store`` /
``store.ai_registry`` 里。

★ 为什么 ``page_key`` / ``archive_key`` 必须**自己**校验（T5 文首第 2 条）
=====================================================================
``services_ai_suggest_store`` **不做** path 白名单（与既有 ``services_locators``
一致，校验统一放在路由层）。实测 ``write_partition("../../escape", part)`` 会把
文件写到数据根目录**之外** —— 这个接口能创建任意目录下的文件。

所以 4 个端点全部先走 :func:`_safe`，判据与 ``routes_pages._SAFE``
（``[A-Za-z0-9][A-Za-z0-9._-]{0,127}``）**逐字一致**。不自己发明正则：
两套白名单迟早会漂移，而"哪一套更严"在安全问题上不能靠猜。

★ 为什么 503 用**中间件**而不是依赖注入（T5-13）
==============================================
``TRACEVIEW_AI_PROVIDER=none`` 时除 ``/config`` 外全部 503。
若放在端点里做，FastAPI 会**先**校验 body（Pydantic）—— 于是非法请求拿到
422 而不是 503，前端会以为"参数错了"而去改参数，而真相是"这台机器没有 AI"。
中间件跑在路由与 body 校验**之前**，所以哪怕 body 是垃圾也能得到 503。

路径判定用 ``path == "/api/ai" or path.startswith("/api/ai/")``：
``startswith("/api/ai")`` 会把 ``/api/aifoo`` 也误判成 AI 端点。

★ 错误形状统一**展平到顶层**
============================
``{"error": "...", "detail": "..."}``。FastAPI 默认把 ``HTTPException`` 包成
``{"detail": ...}``，前端要处理的形状就变成两种。这里挂一个 handler 统一。
"""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from traceview.api import services_ai_suggest as suggest
from traceview.api import services_ai_suggest_store as store
from traceview.api.services_ai_contract import MAX_SELECTOR, AIError
from traceview.model import NotFound
from traceview.settings import get_settings
from traceview.store import ai_registry

router = APIRouter(prefix="/api/ai", tags=["ai"])

#: 与 ``routes_pages._SAFE`` / ``services_materialize._SAFE_NAME`` **逐字一致**。
#: 名字里出现 ``..`` 或路径分隔符都会失配 —— 这就是穿越防线。
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")

#: 一次请求最多的元素数（§5.1：1..300）。
MAX_ELEMENTS = 300

#: 前端候选每条/每元素的上限（§5.1：每条 ≤500 字符、最多 8 条）。
MAX_CANDIDATES = 8


def _safe(value: str, what: str) -> str:
    """白名单校验，不合法就当"不存在"（404）。

    ★ 用 404 而不是 422：``page_key`` 是**路径身份**，非法值在语义上就是
      "没有这一页"。回 422 会让攻击者知道"这个值被校验了"，也会让正常用户
      在拼接出错时去翻参数格式而不是发现自己拿错了 id。
    """
    if not _SAFE.match(value or ""):
        raise NotFound(f"{what} {value} 不存在")
    return value


# ---------------------------------------------------------------------------
# 请求模型（T5-12）
# ---------------------------------------------------------------------------


class ElementIn(BaseModel):
    """一条前端草稿（§5.1 的 ``elements[]``）。"""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64)
    identity_sel: str = Field(min_length=1, max_length=500)
    tag: str = Field(default="", max_length=32)
    text: str = Field(default="", max_length=400)
    frontend_candidates: list[dict] = Field(default_factory=list, max_length=MAX_CANDIDATES)


class SuggestRegionBody(BaseModel):
    """``POST /api/ai/suggest/region`` 的请求体。"""

    model_config = ConfigDict(extra="forbid")

    page_key: str = Field(min_length=1, max_length=128)
    archive_key: str = Field(min_length=1, max_length=128)
    region_id: str = Field(min_length=1, max_length=32)
    no_image: bool = False
    model: str = Field(default="", max_length=128)
    elements: list[ElementIn] = Field(min_length=1, max_length=MAX_ELEMENTS)
    #: 落盘分区子键。空 = 整块分析（层级①），`"one"` = 单元素分析（层级③）。
    #:
    #: ★ 单元素分析必须与整块**分开落盘**：分区键是 `archive_key:region_id`，
    #:   而 `write_partition` 是整份覆盖 —— 同键时 1 条结果会盖掉整块的 N 条，
    #:   且没有任何报错。加了子键后两者并存。
    #: ★ 不拼进 `region_id`：那个值要拿去做 `read_region` 严格匹配，会 404。
    store_suffix: str = Field(default="", max_length=8)

    @model_validator(mode="after")
    def _keys_unique(self) -> SuggestRegionBody:
        """``key`` 批内唯一（§5.1）—— 重复时后写的会静默盖掉先写的。"""
        seen: set[str] = set()
        for el in self.elements:
            if el.key in seen:
                raise ValueError(f"elements 里 key 重复：{el.key}")
            seen.add(el.key)
        return self


class DiscardBody(BaseModel):
    """``DELETE`` 的 body（不给 ``key`` = 清空分区）。"""

    model_config = ConfigDict(extra="forbid")

    page_key: str = Field(min_length=1, max_length=128)
    archive_key: str = Field(min_length=1, max_length=128)
    region_id: str = Field(default="", max_length=32)
    key: str = Field(default="", max_length=64)


# ---------------------------------------------------------------------------
# 错误形状
# ---------------------------------------------------------------------------


def _error(exc: AIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content={"error": exc.error, "detail": exc.detail},
    )


async def ai_error_handler(_req: Request, exc: AIError) -> JSONResponse:
    """``AIError`` → ``{"error", "detail"}`` 展平（注册在 ``app.py``）。

    ★ 不用 ``HTTPException``：那会被 FastAPI 包成 ``{"detail": ...}``，
      前端拿不到机器码 ``error``，只能靠猜文本分支。
    """
    return _error(exc)


# ---------------------------------------------------------------------------
# 503 中间件（T5-13）
# ---------------------------------------------------------------------------


def is_ai_path(path: str) -> bool:
    """是不是 ``/api/ai`` 或 ``/api/ai/...``。

    ★ 必须这么判，不能 ``path.startswith("/api/ai")`` —— 那会把
      ``/api/aifoo`` 也算进来，凭空给一个不存在的路径回 503。
    """
    return path == "/api/ai" or path.startswith("/api/ai/")


#: 即使 AI 关闭也要能访问的路径（前端靠它判断开关状态）。
_ALWAYS_ALLOWED = frozenset({"/api/ai/config"})


def ai_enabled() -> tuple[bool, str]:
    """AI 能力当前能不能用。返回 ``(ok, reason)``。

    两条关闭方式：环境变量 ``TRACEVIEW_AI_PROVIDER=none``（部署级），
    以及 DB 里没有启用行（配置级）。两条都如实给原因 —— "AI 不可用"这种话
    对排查没有价值。
    """
    if str(get_settings().ai_provider or "").strip().lower() == "none":
        return False, (
            "AI 能力已被环境变量 TRACEVIEW_AI_PROVIDER=none 关闭（这台机器不启用 AI）"
        )
    if ai_registry.active_config() is None:
        return False, (
            "还没有启用任何 AI provider 配置（在 ai_providers 表里填 key 并置 enabled=1）"
        )
    return True, ""


async def ai_disabled_middleware(request: Request, call_next: Any):
    """AI 关闭时，除 ``/config`` 外全部 503（**早于 body 校验**）。

    ★ 这是 T5-13 的第三条验收：非法 body 的 ``suggest`` 也必须 503 而不是 422。
      中间件跑在路由与 Pydantic 校验之前，天然满足。

    ★ 排除 ``/config``：前端要在开关关闭时**问出**关着的原因，
      而不是拿到一个 503（那它连"AI 未配置"都显示不出来）。
    """
    path = request.url.path
    if is_ai_path(path) and path not in _ALWAYS_ALLOWED:
        ok, reason = _ai_enabled_cached()
        if not ok:
            return JSONResponse(
                status_code=503,
                content={"error": "ai_disabled", "detail": reason},
            )
    return await call_next(request)


def _ai_enabled_cached() -> tuple[bool, str]:
    """``ai_enabled`` 的**不抛**版本：DB 读失败也归"不可用"并说明原因。

    ★ 中间件里抛异常会变成 500，而"AI 表坏了"在语义上是"AI 不可用"（503）。
    """
    try:
        return ai_enabled()
    except Exception as exc:  # noqa: BLE001 —— 配置读失败不等于服务崩了
        return False, f"AI 配置读取失败：{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------


@router.post("/suggest/region")
def post_suggest_region(body: SuggestRegionBody):
    """层级① 生成（T5-12）；带 ``store_suffix`` 时是层级③ 单元素分析。"""
    _safe(body.page_key, "页面")
    _safe(body.archive_key, "归档")
    _safe(body.region_id, "块")
    if body.store_suffix:
        _safe(body.store_suffix, "落盘子键")
    payload = [el.model_dump() for el in body.elements]
    try:
        return suggest.suggest_region(
            body.page_key, body.archive_key, body.region_id, payload,
            model=body.model, no_image=body.no_image,
            store_suffix=body.store_suffix,
        )
    except AIError as exc:
        return _error(exc)


@router.get("/suggestions")
def get_suggestions(page_key: str, archive_key: str = ""):
    """读 AI 候选（T5-12）。

    - 给 ``archive_key``：返回**该归档所有 region 分区聚合后**的一份（走
      ``merged_partition``，因为分区键是 ``archive_key:region_id``）；
    - 不给：返回分区索引（每个分区一行元数据，不含 items 全文）。
    """
    _safe(page_key, "页面")
    if archive_key:
        _safe(archive_key, "归档")
        part = store.merged_partition(page_key, archive_key)
        doc = store.read_suggestions(page_key)
        return {
            "page_key": page_key,
            "archive_key": archive_key,
            # ★ 分区索引必须给：口径是复合键，调用方要能看见"这次覆盖了哪些 region"
            "partition_keys": store.partition_keys(doc["by_archive"], archive_key),
            "revision": int(doc.get("revision") or 0),
            "partition": part,
        }
    doc = store.read_suggestions(page_key)
    return {
        "page_key": page_key,
        "revision": int(doc.get("revision") or 0),
        "partitions": store.partition_index(doc["by_archive"]),
    }


#: ``DELETE`` 的 body 默认值（``None`` = 请求方走查询参数）。
#:
#: ★ 提到模块级是为了满足 ruff B008（默认值里不做函数调用）。FastAPI 的
#:   ``Body()`` 只是个标记对象，模块级共享一份完全安全 —— 它不持有请求状态。
_DELETE_BODY: Any = Body(default=None)


@router.delete("/suggestions")
def delete_suggestions(body: DiscardBody | None = _DELETE_BODY,
                      page_key: str = "", archive_key: str = "",
                      key: str = ""):
    """丢弃 AI 候选（T5-12）。

    两种调用形态都支持：

    - JSON body：``{page_key, archive_key, region_id?, key?}``（前端用这个）；
    - 查询参数：``?page_key=..&archive_key=..&key=..``（便于 curl/调试）。

    ★ 给 ``key`` = 丢一条；不给 = 清空该归档的**所有**分区（含 ``:region`` 细分）。
      两者都必须说明**真的删到了没有** —— 静默返回成功会让人以为删掉了。
    """
    page = body.page_key if body is not None else page_key
    archive = body.archive_key if body is not None else archive_key
    item_key = body.key if body is not None else key
    _safe(page, "页面")
    _safe(archive, "归档")
    if item_key:
        removed = store.drop_item(page, archive, item_key)
        return {"page_key": page, "archive_key": archive, "key": item_key,
                "removed": removed}
    cleared = store.clear_partition(page, archive)
    return {"page_key": page, "archive_key": archive, "cleared": cleared}


@router.get("/config")
def get_config():
    """配置状态（供前端判开关）。

    ``api_key`` 只给 ``sk-…c9f2`` 掩码（``ai_registry.public_config``）。
    ★ 这个端点**永不 503**：关闭状态本身就是要给前端看的信息。
    """
    ok, reason = _ai_enabled_cached()
    public = ai_registry.public_config() or {}
    return {
        "enabled": bool(ok and public.get("enabled")),
        "available": ok,
        "reason": reason,
        "provider": {
            "id": public.get("id"),
            "protocol": public.get("protocol"),
            "model": public.get("model"),
            "base_url": public.get("base_url_effective") or public.get("base_url"),
            "api_key": public.get("api_key"),
            "max_tokens": public.get("max_tokens"),
            "temperature": public.get("temperature"),
            "timeout_s": public.get("timeout_s"),
            "vision": public.get("vision"),
        },
        # 能力与限制（前端据此决定按钮的 title 与上限）
        "limits": {
            "max_elements": MAX_ELEMENTS,
            "batch_size": suggest.BATCH_SIZE,
            "max_batches": suggest.MAX_BATCHES,
            "max_turns": suggest.MAX_TURNS,
            "max_selector": MAX_SELECTOR,
        },
    }


__all__ = [
    "MAX_CANDIDATES",
    "MAX_ELEMENTS",
    "DiscardBody",
    "ElementIn",
    "SuggestRegionBody",
    "ai_disabled_middleware",
    "ai_enabled",
    "ai_error_handler",
    "is_ai_path",
    "router",
]
