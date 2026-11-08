"""档位 × 工具矩阵 —— 把"数据库里的档位"和"代码里的工具"合成一张表。

**这是本子包里唯一知道两边形状的地方**：``_SPECS``（代码）与
``mcp_tiers``/``mcp_tool_tiers``（数据）在别处从不直接混用。

三条判定规则，全项目只在这里实现一次：

1. 工具的**最低档**来自数据库：``mcp_tool_tiers.tool_name → tier_id``；
   没有行 = 没有分配 = **不可用**（不猜默认档）。
2. 归属指向不存在或已停用的档位 = 不可用。
3. 可用性 = ``该档 scope ⊆ token scopes``。因为档位是阶梯且
   ``scopes_for_tier`` 会把低档 scope 一起给，所以"高档里也能用"自动成立。

★ 没有"缺就补"：见 ``store/mcp_registry`` 的模块说明。这里的职责是把
偏离**说出来**（``warnings``），而不是悄悄修正它。
"""
from __future__ import annotations

import sqlite3

from traceview.store import mcp_registry


def tool_specs() -> list[dict]:
    """取 ``routes_mcp`` 的工具声明。

    惰性 import：``routes_mcp`` 在模块级构造 router，反过来它会 import 本模块
    做 manifest 组装 —— 顶层互相 import 会成环。
    """
    from traceview.api import routes_mcp

    return routes_mcp._SPECS  # noqa: SLF001 - 同包内唯一的数据源


def _params(schema: dict) -> list[dict]:
    """JSON Schema → 配置页要的扁平参数表（名称/类型/必填/说明）。"""
    required = set(schema.get("required") or [])
    out: list[dict] = []
    for name, prop in (schema.get("properties") or {}).items():
        type_name = prop.get("type") or ("enum" if "enum" in prop else "string")
        item = {
            "name": name,
            "type": type_name,
            "required": name in required,
            "description": prop.get("description") or "",
        }
        if "enum" in prop:
            item["enum"] = list(prop["enum"])
        if "default" in prop:
            item["default"] = prop["default"]
        out.append(item)
    return out


def matrix(conn: sqlite3.Connection | None = None) -> dict:
    """完整配置快照：档位、工具行（含逐档可用性）、偏离告警。

    返回结构直接就是 ``GET /api/mcp/config`` 的 ``tiers``/``tools``/``warnings``。
    """
    tiers = mcp_registry.ordered_tiers(conn)
    tool_map = mcp_registry.tool_tier_map(conn)
    enabled = {t["tier_id"] for t in tiers if t["enabled"]}

    warnings: list[str] = []
    specs = tool_specs()
    known_tools = {spec["name"] for spec in specs}

    # 偏离 2：库里有归属，代码里没有这个工具
    for orphan in sorted(set(tool_map) - known_tools):
        warnings.append(f"`{orphan}` 的档位归属已失效（代码里没有这个工具）")

    rows: list[dict] = []
    for spec in specs:
        name = spec["name"]
        tier_id = tool_map.get(name)
        available: dict[str, bool] = {}

        if tier_id is None:
            # 偏离 1：未分配 → 默认拒绝（不是"默认可用"）
            warnings.append(f"`{name}` 未分配档位，已默认不可用")
            available = {t["tier_id"]: False for t in tiers}
        elif tier_id not in enabled:
            # 偏离 3：指向不存在或已停用的档
            warnings.append(f"`{name}` 的档位 `{tier_id}` 不存在或已停用，已默认不可用")
            available = {t["tier_id"]: False for t in tiers}
        else:
            for tier in tiers:
                if not tier["enabled"]:
                    available[tier["tier_id"]] = False
                    continue
                # 阶梯：我的档位 sort_order <= 目标档位 sort_order 才可用
                mine = mcp_registry.get_tier(tier_id, conn)
                available[tier["tier_id"]] = bool(
                    mine and tier["sort_order"] >= mine["sort_order"]
                )

        rows.append(
            {
                "name": name,
                "title": spec["title"],
                "description": spec["description"],
                "tier_id": tier_id,
                "available_in": available,
                "params": _params(spec["inputSchema"]),
            }
        )

    tier_rows = []
    for tier in tiers:
        count = sum(1 for r in rows if r["available_in"].get(tier["tier_id"]))
        tier_rows.append({**tier, "tool_count": count})

    return {"tiers": tier_rows, "tools": rows, "warnings": warnings}


def tools_for_scopes(scopes: set[str] | frozenset[str], conn: sqlite3.Connection | None = None) -> list[str]:
    """这组 scope 能看到哪些工具（按 ``_SPECS`` 的声明顺序）。

    ``tools/list`` 与配置页都走它 —— 两处判据只能有一份，
    否则会出现"页面说能用、实际不给用"。
    """
    granted = set(scopes)
    tiers = {t["tier_id"]: t for t in mcp_registry.enabled_tiers(conn)}
    tool_map = mcp_registry.tool_tier_map(conn)

    out: list[str] = []
    for spec in tool_specs():
        tier_id = tool_map.get(spec["name"])
        tier = tiers.get(tier_id) if tier_id else None
        if tier is None:
            continue
        # 该档 scope + 所有更低档 scope 都得有（scopes_for_tier 已含低档）
        needed = set(mcp_registry.scopes_for_tier(tier_id, conn))
        if needed <= granted:
            out.append(spec["name"])
    return out


def allows(name: str, scopes: set[str] | frozenset[str], conn: sqlite3.Connection | None = None) -> bool:
    return name in tools_for_scopes(scopes, conn)


def tier_label(tier_id: str | None, conn: sqlite3.Connection | None = None) -> str:
    """档位显示名。反查不到时返回 ``None`` 的占位，**不猜**一个出来。"""
    if not tier_id:
        return "（未知档位）"
    tier = mcp_registry.get_tier(tier_id, conn)
    return tier["label"] if tier else f"（{tier_id}，已不存在）"


def deny_message(name: str, scopes: set[str] | frozenset[str], conn: sqlite3.Connection | None = None) -> str:
    """越档调用的**可执行**错误文案：说明缺哪一档、现在是什么档。

    给 AI 看的错误必须自带下一步。只说"权限不足"会让它反复重试同一个调用。
    """
    tool_map = mcp_registry.tool_tier_map(conn)
    tier_id = tool_map.get(name)
    if tier_id is None:
        return f"工具 `{name}` 未分配档位，当前不可用（检查 mcp_tool_tiers 表）"
    need = tier_label(tier_id, conn)
    have = mcp_registry.tier_for_scopes(set(scopes), conn)
    have_label = tier_label(have, conn) if have else "（未授权任何档位）"
    return (
        f"工具 `{name}` 需要「{need}」档，当前 token 是「{have_label}」。"
        f"请重新授权并选择该档位。"
    )


__all__ = [
    "tool_specs",
    "matrix",
    "tools_for_scopes",
    "allows",
    "tier_label",
    "deny_message",
]
