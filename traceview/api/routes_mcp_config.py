"""MCP 配置面：矩阵、默认身份、上传接口的 MCP 工具声明。

★ 为什么单独一个文件而不塞进 ``routes_mcp.py``：那是 **HTTP 工具面**
（``/mcp/ai`` 的 tools/list + tools/call），这是 **配置面**（``/api/mcp/*``）。
两者生命周期不同——前者是给 AI/curl 的调用契约，后者是给配置页和运维的
管理契约。合并会让"改一个展示字段"和"改工具入参"变成同一个文件的改动。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Query

from traceview.api.mcp import oauth as mcp_oauth
from traceview.api.mcp import tiers
from traceview.settings import get_settings
from traceview.store import mcp_registry, oauth_store

router = APIRouter(prefix="/api/mcp", tags=["mcp"])

#: 由 ``app.py`` 在装配时填。用模块级变量而不是 import 那个对象：
#: 子应用构建可能失败（缺 SDK），此时配置面**仍要能工作**并如实报告原因。
_APP_STATE: dict = {"app": None, "error": ""}


def attach(app, error: str = "") -> None:
    _APP_STATE["app"] = app
    _APP_STATE["error"] = error


def _unavailable_reason() -> str:
    if _APP_STATE["app"] is not None:
        return ""
    if _APP_STATE["error"]:
        return _APP_STATE["error"]
    return "MCP 子应用未构建（可能是缺少 mcp 2.x SDK，或 TRACEVIEW_MCP_URL 不是 https/回环地址）"


# ---------------------------------------------------------------------------
# 配置快照
# ---------------------------------------------------------------------------


@router.get("/config")
def get_config() -> dict:
    """档位 × 工具矩阵 + 鉴权状态 + 默认身份。

    ``available=false`` 时**仍然返回完整矩阵**：档位数据在数据库里，
    与"能不能跑 MCP 服务"是两件事。让页面能把该显示的都显示出来，
    只在顶部标一条"当前不可用及原因"。
    """
    settings = get_settings()
    snapshot = tiers.matrix()
    app = _APP_STATE["app"]

    default = mcp_registry.get_default_token(preferred=settings.mcp_default_token)
    default_info = None
    if default is not None:
        default_info = {
            "token": default["token"],
            "tier_id": default["tier_id"],
            "tier_label": tiers.tier_label(default["tier_id"]),
            "created_at": default["created_at"],
            "source": default["source"],
            "scopes": mcp_registry.scopes_for_tier(default["tier_id"]),
        }

    return {
        "available": app is not None,
        "reason": _unavailable_reason(),
        "endpoint": settings.mcp_endpoint,
        "auth": {
            "oauth_enabled": settings.mcp_oauth_enabled,
            "issuer": settings.mcp_public_url,
            "authorize_url": f"{settings.mcp_public_url}/authorize",
            "register_url": f"{settings.mcp_public_url}/register",
            "metadata_url": f"{settings.mcp_public_url}/.well-known/oauth-authorization-server",
            "consent_path": "/oauth/consent",
        },
        "sdk_version": mcp_oauth.sdk_version(),
        "source": "database",
        "tiers": snapshot["tiers"],
        "tools": snapshot["tools"],
        "warnings": snapshot["warnings"],
        "default_identity": default_info,
        "token_stats": oauth_store.count_tokens(),
    }


# ---------------------------------------------------------------------------
# 默认身份
# ---------------------------------------------------------------------------


@router.post("/default-token")
def create_default_token(tier_id: str = Query(default="", description="留空用默认全档")):
    """生成/确保默认身份存在。已存在则原样返回（幂等）。"""
    settings = get_settings()
    tier = tier_id or mcp_registry.SEED_DEFAULT_TIER
    if mcp_registry.get_tier(tier) is None:
        raise HTTPException(
            status_code=422,
            detail={"error": "bad_arguments", "argument": "tier_id", "expect": "已存在的档位 id"},
        )
    entry = mcp_registry.ensure_default_token(preferred=settings.mcp_default_token, tier_id=tier)
    return {**entry, "tier_label": tiers.tier_label(entry["tier_id"])}


@router.post("/default-token/rotate")
def rotate_default_token(tier_id: str = Query(default="")):  # noqa: D401
    """换一个新 token（旧的立刻失效）。用于怀疑泄漏或想换档位。"""
    tier = tier_id or mcp_registry.SEED_DEFAULT_TIER
    if mcp_registry.get_tier(tier) is None:
        raise HTTPException(
            status_code=422,
            detail={"error": "bad_arguments", "argument": "tier_id", "expect": "已存在的档位 id"},
        )
    settings = get_settings()
    if settings.mcp_default_token:
        # 环境变量优先：库里换了也没用，必须改环境变量 → 明确告诉调用方，
        # 而不是返回一个"换了但没生效"的假象。
        raise HTTPException(
            status_code=409,
            detail={
                "error": "env_override",
                "detail": "当前 token 来自 TRACEVIEW_MCP_DEFAULT_TOKEN 环境变量，"
                          "rotating 数据库里的值不会生效。请改环境变量后重启。",
            },
        )
    entry = mcp_registry.rotate_default_token(tier_id=tier)
    return {**entry, "tier_label": tiers.tier_label(entry["tier_id"])}


# ---------------------------------------------------------------------------
# 调用统计
# ---------------------------------------------------------------------------

#: 窗口 → (秒, 桶宽秒)。放在**这一层**而不是 store：这是 URL 契约，
#: 属于 HTTP 面的决定，不是"数据怎么存"的一部分。
_WINDOWS: dict[str, tuple[int, int]] = {
    "1h": (3600, 60),
    "6h": (6 * 3600, 300),
    "24h": (24 * 3600, 1800),
    "7d": (7 * 24 * 3600, 10800),
    "30d": (30 * 24 * 3600, 43200),
}
#: ``window=all`` 时从这些步长里挑最小的、使点数 ≤120 的那个。
_ALL_STEPS = (60, 300, 900, 1800, 3600, 10800, 21600, 43200, 86400)

#: 自定义区间的最长跨度。再长就是"看历史"，用 ``granularity=month`` 更合适，
#: 而一天一桶拉 3 年（1095 个点）既画不清也没人看。
MAX_CUSTOM_SPAN_S = 366 * 24 * 3600


@router.get("/stats")
def get_stats(
    window: str = Query(default="24h", description="1h|6h|24h|7d|30d|all|custom"),
    granularity: str = Query(
        default="auto",
        description="auto|day|week|month（auto = 沿用窗口自带的固定桶宽）",
    ),
    since: float | None = Query(default=None, description="epoch 秒；给了就覆盖 window"),
    until: float | None = Query(default=None, description="epoch 秒；缺省为 now"),
):
    """窗口内的调用统计：次数、逐工具占比与分位、时间序列、失败分类。

    ★ ``totals`` 里**只有次数**，没有跨工具合并的均值/分位。不同工具耗时
    差两个数量级（``list_steps`` 15ms vs ``get_view`` 冷启动 2.5s），
    合并出来的平均值不描述任何一次真实调用。分位只在单工具内计算。

    ★ ``granularity`` 默认 ``auto`` = 原来的行为（窗口 → 固定桶宽），
    所以老调用方的响应**逐字段不变**。``day/week/month`` 改用日历边界：
    「每一天」和「每 86400 秒」在跨 DST 的那天不是一回事。
    """
    from traceview.store import call_stats

    now = time.time()

    # ---- 显式区间优先 -----------------------------------------------------
    if since is not None:
        if until is None:
            until = now
        if until <= since:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "bad_arguments",
                    "argument": "until",
                    "expect": "必须大于 since",
                },
            )
        if until - since > MAX_CUSTOM_SPAN_S:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "bad_arguments",
                    "argument": "since",
                    "expect": f"跨度不得超过 {MAX_CUSTOM_SPAN_S // 86400} 天",
                },
            )
        window = "custom"
        eff_since, eff_until = float(since), float(until)
        span = max(1.0, eff_until - eff_since)
        bucket_s = next((s for s in _ALL_STEPS if span / s <= 120), _ALL_STEPS[-1])
    elif window == "all":
        oldest = call_stats.oldest_at()
        eff_since = oldest if oldest is not None else now
        eff_until = now
        span = max(1.0, now - eff_since)
        bucket_s = next((s for s in _ALL_STEPS if span / s <= 120), _ALL_STEPS[-1])
    else:
        if window not in _WINDOWS:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "bad_arguments",
                    "argument": "window",
                    "expect": " | ".join([*_WINDOWS, "all"]),
                },
            )
        span_s, bucket_s = _WINDOWS[window]
        eff_since, eff_until = now - span_s, now

    if granularity != "auto" and granularity not in call_stats.CALENDAR_GRAINS:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "bad_arguments",
                "argument": "granularity",
                "expect": " | ".join(["auto", *call_stats.CALENDAR_GRAINS]),
            },
        )

    snapshot = tiers.matrix()
    tools = [t["name"] for t in snapshot["tools"]]
    tier_of = {t["name"]: (t["tier_id"] or "") for t in snapshot["tools"]}

    body = call_stats.summary(
        since=eff_since,
        bucket_s=bucket_s,
        tools=tools,
        tier_of=tier_of,
        now=eff_until,
        granularity=granularity,
    )
    body["window"] = window
    body["since"] = eff_since
    body["until"] = eff_until
    body["bucket_s"] = bucket_s
    body["source"] = "database"
    return body


@router.delete("/stats")
def clear_stats():
    """清空调用台账，返回删掉的条数（页面上的「清空统计」）。"""
    from traceview.store import call_stats

    return {"cleared": call_stats.clear()}


@router.get("/stats/samples")
def get_samples(
    tool: str = Query(min_length=1, description="工具名"),
    window: str = Query(default="24h", description="1h|6h|24h|7d|30d|all|custom"),
    since: float | None = Query(default=None),
    until: float | None = Query(default=None),
):
    """某个工具在窗口内的**全部**耗时样本（单方法耗时图用）。

    ★ 为什么单开一个端点，而不复用 `/stats` 里的 `recent`：`recent` 是
    「最近 30 条**跨工具**」的记录，筛出某个工具往往只剩几条。界面上于是
    出现「这个方法 6 次调用」而明细表说「12 次」——同一个数两个值打架。

    ★ 超过上限时**如实截断**并给出 `total`，调用方必须显示"只画了 N / 共 M 条"。
    """
    from traceview.store import call_stats

    now = time.time()
    if since is not None:
        eff_until = float(until) if until is not None else now
        if eff_until <= since:
            raise HTTPException(
                status_code=422,
                detail={"error": "bad_arguments", "argument": "until", "expect": "必须大于 since"},
            )
        eff_since = float(since)
    elif window == "all":
        oldest = call_stats.oldest_at()
        eff_since = oldest if oldest is not None else now
    else:
        if window not in _WINDOWS:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "bad_arguments",
                    "argument": "window",
                    "expect": " | ".join([*_WINDOWS, "all"]),
                },
            )
        eff_since = now - _WINDOWS[window][0]

    items, total = call_stats.tool_samples(tool, since=eff_since)
    return {
        "tool": tool,
        "items": items,
        "total": total,
        "returned": len(items),
        "truncated": total > len(items),
        "limit": call_stats.MAX_SAMPLES,
        "since": eff_since,
    }


__all__ = ["router", "attach"]
