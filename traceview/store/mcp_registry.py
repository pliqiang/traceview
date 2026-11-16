"""MCP 档位注册表 —— 档位与工具归属的**唯一事实源**（在数据库里）。

为什么不是 Python 常量：档位与"哪个工具属于哪档"是会变的策略。写成常量
意味着改一次权限要改代码 + 重启，而这类改动本来就该发生在数据层。
代码只负责**首次初始化**（:func:`seed_defaults`），之后不自动修补任何东西。

★ 为什么不"缺就补"：自动补齐会把运维**故意删掉**的归属重新写回去，
那是一种静默改变。宁可让新工具停在"未分配 → 不可用 + 界面标红"，
让它被看见。重置默认值的方式就是清空表再重启（README 有写）。

档位是**阶梯**：``sort_order`` 越大权限越大，高档的 scope 集合 ⊇ 低档。
所以工具只记一个"最低档"，可用性由 scope 蕴含推出，不需要
(工具 × 档位) 的笛卡尔积。授权时给 token 写入"该档 + 所有更低档"的 scope。
"""
from __future__ import annotations

import hmac
import json
import secrets
import sqlite3

from traceview.store.db import connect

#: 首次初始化写入的档位。之后**只在表为空时**使用（见 :func:`seed_defaults`）。
SEED_TIERS: tuple[dict, ...] = (
    {
        "tier_id": "read",
        "label": "只读 · 最精简",
        "scope": "trace:read",
        "blurb": "只解决「哪一步、点哪个」",
        "sort_order": 0,
    },
    {
        "tier_id": "full",
        "label": "全部工具",
        "scope": "trace:full",
        "blurb": "加上解释性证据：前后差异、日志、截图、接口正文",
        "sort_order": 10,
    },
)

#: 首次初始化写入的工具归属（**最低**档）。
#: ``tests/test_mcp_registry.py`` 断言这里的键集合 == ``routes_mcp._SPECS`` 的名字集合，
#: 少一个就红 —— 否则新工具会静默地"不可用且没人发现"。
SEED_TOOL_TIERS: dict[str, str] = {
    # 定位入口 / 出口：没有这两步，任何后续工具都无从下手
    "list_steps": "read",
    "get_view": "read",
    # 解释性证据：响应大（前后两棵树 / 24KB 图 / 接口正文），归全档
    "get_step_context": "full",
    "get_screenshot": "full",
    "list_network_requests": "full",
    "get_network_request": "full",
    # 写盘类：能改变服务状态（新增磁盘占用、触发整份解析），只给全档。
    # 读数类工具最坏情况是"多花 token"，这个是"多花磁盘和 CPU"。
    "trace_upload": "full",
    # URL 级页面：读三件（目录 / 画像 / 元素）+ 写一件（增改删标注）+ 图一件。
    # ★ 前三个与 list_steps/get_view 同级：它们只读、只花 token，是"看清楚"的
    #   最小集合，放进只读档才有意义 —— 否则 AI 拿不到页面上下文就无从定位。
    "list_pages": "read",
    "get_page": "read",
    # 写 + 读标注：同一个工具四动作（list/add/update/delete），
    # 因为 add 与 update 是同一件事的两半，拆开会让参数表教两遍。
    "annotate_element": "full",
    # 图：要起浏览器渲染，是"多花 CPU"的操作，与 get_screenshot 同类。
    "get_region_screenshot": "full",
    # 跨快照对比：只读，但响应里带走整页逐块的左右框与 delta，比 get_page 大一截，
    # 而且只有"真的在查回归"的人需要。归全档，与 get_step_context（前后差异）同类。
    "compare_snapshots": "full",
    # 定位候选：只读、只花 token，与 list_pages / get_page 同级。
    # ★ 它**会**在非正式层（candidates.json）写回复算结果，但那不改变任何正式
    #   数据（locators.json 一行不写）。判据是"最坏情况是什么"：读数类工具最坏
    #   是多花 token，写盘类（trace_upload / annotate_element）最坏是多花磁盘和
    #   CPU 或者改掉人的标注 —— 这条属于前者。
    "get_locator_candidates": "read",
}

#: 默认身份的档位。给到全档是因为默认 token 只在回环用（方便自动化），
#: 而"方便"的实际含义就是"能直接调通任意工具"。需要收窄就改一行 SQL。
SEED_DEFAULT_TIER = "full"


# ---------------------------------------------------------------------------
# 初始化
# ---------------------------------------------------------------------------


def seed_defaults(conn: sqlite3.Connection | None = None) -> bool:
    """表为空时写入默认档位与归属，返回是否真的写了。

    判据是 ``mcp_tiers`` 的行数，不是逐行 upsert：
    "已经有人配置过"这件事，只能由"表非空"来表达。
    """
    c = connect(conn)
    if int(c.execute("SELECT COUNT(*) FROM mcp_tiers").fetchone()[0]) > 0:
        return False

    with c:
        for tier in SEED_TIERS:
            c.execute(
                "INSERT INTO mcp_tiers (tier_id, label, scope, blurb, sort_order, enabled)"
                " VALUES (?,?,?,?,?,1)",
                (
                    tier["tier_id"], tier["label"], tier["scope"],
                    tier["blurb"], tier["sort_order"],
                ),
            )
        for tool_name, tier_id in SEED_TOOL_TIERS.items():
            c.execute(
                "INSERT INTO mcp_tool_tiers (tool_name, tier_id) VALUES (?,?)",
                (tool_name, tier_id),
            )
    return True


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------


def ordered_tiers(conn: sqlite3.Connection | None = None) -> list[dict]:
    """全部档位，按 ``sort_order`` 升序（低权限在前）。

    **包含已停用的档位**：调用方需要看到"有这个档位但被停用了"，
    而不是看到它凭空消失（那会让人以为配置丢了）。
    """
    rows = connect(conn).execute(
        "SELECT tier_id, label, scope, blurb, sort_order, enabled"
        " FROM mcp_tiers ORDER BY sort_order, tier_id"
    ).fetchall()
    return [
        {
            "tier_id": r["tier_id"],
            "label": r["label"],
            "scope": r["scope"],
            "blurb": r["blurb"],
            "sort_order": r["sort_order"],
            "enabled": bool(r["enabled"]),
        }
        for r in rows
    ]


def enabled_tiers(conn: sqlite3.Connection | None = None) -> list[dict]:
    return [t for t in ordered_tiers(conn) if t["enabled"]]


def get_tier(tier_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    for tier in ordered_tiers(conn):
        if tier["tier_id"] == tier_id:
            return tier
    return None


def scopes_for_tier(tier_id: str, conn: sqlite3.Connection | None = None) -> list[str]:
    """该档位 + 所有**更低**档位的 scope。

    阶梯的落地：拿到 ``full`` 的 token 必须同时带 ``trace:read``，
    否则"高档 ⊇ 低档"就只是文档里的一句话，而 ``tools/list`` 会漏掉低档工具。
    """
    tiers = ordered_tiers(conn)
    target = next((t for t in tiers if t["tier_id"] == tier_id), None)
    if target is None or not target["enabled"]:
        return []
    return [t["scope"] for t in tiers if t["enabled"] and t["sort_order"] <= target["sort_order"]]


def tier_for_scopes(scopes: set[str] | frozenset[str], conn: sqlite3.Connection | None = None) -> str | None:
    """反查：这组 scope 等价于哪一档（取能覆盖的最高档）。

    ``oauth_tokens`` 只存 scope 不存档位，因为 scope 才是 OAuth 的语义单位；
    界面要显示"这一档"时才用本函数反查。反查不到（例如档位后来被改过）
    返回 ``None``，由调用方显示原始 scope 列表 —— 不猜。
    """
    best: tuple[int, str] | None = None
    for tier in enabled_tiers(conn):
        needed = set(scopes_for_tier(tier["tier_id"], conn))
        if needed <= set(scopes):
            if best is None or tier["sort_order"] > best[0]:
                best = (tier["sort_order"], tier["tier_id"])
    return best[1] if best else None


def tool_tier_map(conn: sqlite3.Connection | None = None) -> dict[str, str]:
    """工具名 → 最低档位。没有分配的工具**不在结果里**（调用方据此判不可用）。"""
    rows = connect(conn).execute(
        "SELECT tool_name, tier_id FROM mcp_tool_tiers"
    ).fetchall()
    return {r["tool_name"]: r["tier_id"] for r in rows}


# ---------------------------------------------------------------------------
# 默认身份
# ---------------------------------------------------------------------------


def get_default_token(
    conn: sqlite3.Connection | None = None,
    *,
    preferred: str = "",
) -> dict | None:
    """取默认身份的 token，返回 ``{token, tier_id, created_at}`` 或 ``None``。

    ``preferred``（来自环境变量）优先于库里的值，但**不写回**库：
    环境变量是运维的显式选择，库里那条是"没配时自动生成的那一个"。
    两者并存时不打架的方式就是——环境变量赢，且不覆盖。
    """
    c = connect(conn)
    row = c.execute(
        "SELECT token, tier_id, created_at FROM mcp_default_token WHERE id = 1"
    ).fetchone()
    if preferred:
        return {
            "token": preferred,
            "tier_id": (row["tier_id"] if row else SEED_DEFAULT_TIER),
            "created_at": (row["created_at"] if row else ""),
            "source": "env",
        }
    if row is None:
        return None
    return {
        "token": row["token"],
        "tier_id": row["tier_id"],
        "created_at": row["created_at"],
        "source": "database",
    }


def ensure_default_token(
    conn: sqlite3.Connection | None = None,
    *,
    preferred: str = "",
    tier_id: str = SEED_DEFAULT_TIER,
) -> dict:
    """确保默认身份存在，返回它（必要时生成并落库）。

    生成的形态是 ``tv_`` + 32 字节 urlsafe —— 前缀让它在日志/配置里
    一眼可辨（和 OAuth 随机 token 区分开），也便于将来的泄漏扫描。
    """
    existing = get_default_token(conn, preferred=preferred)
    if existing is not None:
        return existing

    c = connect(conn)
    token = "tv_" + secrets.token_urlsafe(32)
    with c:
        c.execute(
            "INSERT INTO mcp_default_token (id, token, tier_id) VALUES (1, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET token=excluded.token, tier_id=excluded.tier_id",
            (token, tier_id),
        )
    return get_default_token(conn) or {"token": token, "tier_id": tier_id, "created_at": "", "source": "database"}


def rotate_default_token(
    conn: sqlite3.Connection | None = None,
    *,
    tier_id: str = SEED_DEFAULT_TIER,
) -> dict:
    """换一个新 token（旧值立刻失效）。档位可同时调整。"""
    c = connect(conn)
    token = "tv_" + secrets.token_urlsafe(32)
    with c:
        c.execute(
            "INSERT INTO mcp_default_token (id, token, tier_id) VALUES (1, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET token=excluded.token, tier_id=excluded.tier_id,"
            " created_at=datetime('now')",
            (token, tier_id),
        )
    return get_default_token(conn) or {"token": token, "tier_id": tier_id, "created_at": "", "source": "database"}


def matches_default_token(
    raw: str,
    conn: sqlite3.Connection | None = None,
    *,
    preferred: str = "",
) -> bool:
    """常量时间比较 —— 逐字符比较会让 token 可被计时侧信道暴力猜。

    ``hmac.compare_digest`` 要求两侧同为 ASCII 或同为 bytes；token 是
    urlsafe base64（纯 ASCII），但仍先 encode 一次以覆盖任意输入。
    """
    entry = get_default_token(conn, preferred=preferred)
    if entry is None or not raw:
        return False
    return hmac.compare_digest(entry["token"].encode(), raw.encode())


def default_token_scopes(
    conn: sqlite3.Connection | None = None,
    *,
    preferred: str = "",
) -> list[str]:
    entry = get_default_token(conn, preferred=preferred)
    if entry is None:
        return []
    return scopes_for_tier(entry["tier_id"], conn)


# ---------------------------------------------------------------------------
# 供配置页使用的 json 序列化辅助
# ---------------------------------------------------------------------------


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(raw: str | None, default: object) -> object:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


__all__ = [
    "SEED_TIERS",
    "SEED_TOOL_TIERS",
    "SEED_DEFAULT_TIER",
    "seed_defaults",
    "ordered_tiers",
    "enabled_tiers",
    "get_tier",
    "scopes_for_tier",
    "tier_for_scopes",
    "tool_tier_map",
    "get_default_token",
    "ensure_default_token",
    "rotate_default_token",
    "matches_default_token",
    "default_token_scopes",
]
