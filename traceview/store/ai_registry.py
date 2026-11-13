"""AI provider 配置注册表 —— 我们自己调模型用的模型/key/协议（D1）。

★ 与 MCP 工具面**完全无关**：MCP 是「别人的 AI 来调我们」，provider 是
  「我们的服务去调模型」。把 provider 塞进 MCP 工具面会造出"AI 调 AI"的环，
  档位语义也会失效（见 ai-locator-plan.md D1）。

为什么落库而不是进 ``settings.py``（D3）：换模型/换 key 是运营需求，写成
常量就变成"改环境变量 + 重启"。同构先例是 :mod:`traceview.store.mcp_registry`
—— 代码只提供 ``SEED_*`` 默认值、**只在表为空时写**，之后改库即生效。
env 只留一个逃生舱 ``TRACEVIEW_AI_PROVIDER=none``，用于"这台机器不该有
AI 能力"的部署。

★ 为什么不"缺行就补"：自动补齐会把运维**故意删掉/停用**的配置写回去，
  那是一种静默改变。宁可让"表空"被 :func:`seed_defaults` 显式处理，
  让"没配好"被 :func:`active_config` 如实报告。

``api_key`` 明文存 —— 这不是疏忽，是用途决定的：它要显示给人复制
（与 ``mcp_default_token`` 同理），而 OAuth token 一律只存 sha256。
边界在 :func:`public_config`：对外只给 ``sk-…c9f2`` 掩码，全 key 不进
日志、不进 proposal、不进 error message（§8.3）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from traceview.store.db import connect

#: 首次初始化写入的一行。``enabled=0`` 是刻意的：没有 key 时 AI 能力应当
#: 显式开启，而不是"装好就自动往外发请求"。表非空后不再动它。
SEED_DEFAULT: dict[str, Any] = {
    "id": "default",
    "protocol": "claude",
    "base_url": "",
    "model": "claude-sonnet-4-20250514",
    "api_key": "",
    "max_tokens": 4096,
    "temperature": 0.2,
    "timeout_s": 120,
    "enabled": 0,
    "vision": 1,
}

#: 两家协议的默认 base。留空表示用这里的值；带 ``/v1`` 结尾的 base
#: 由 provider 侧 ``_api_url`` 处理（不重复拼），见 §8.2。
DEFAULT_BASES: dict[str, str] = {
    "chatgpt": "https://api.openai.com/v1",
    "claude": "https://api.anthropic.com/v1",
}

_FIELDS = (
    "id", "protocol", "base_url", "model", "api_key", "max_tokens",
    "temperature", "timeout_s", "enabled", "vision", "updated_at",
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_defaults(conn: sqlite3.Connection | None = None) -> bool:
    """表为空时写入 seed 行，返回是否真的写了。

    判据是 ``ai_providers`` 的**行数**，不是逐字段 upsert：
    "已经有人配置过"这件事只能由"表非空"表达。与
    :func:`traceview.store.mcp_registry.seed_defaults` 同一手法。
    """
    c = connect(conn)
    if int(c.execute("SELECT COUNT(*) FROM ai_providers").fetchone()[0]) > 0:
        return False
    row = {**SEED_DEFAULT, "updated_at": _now()}
    with c:
        c.execute(
            "INSERT INTO ai_providers (id, protocol, base_url, model, api_key,"
            " max_tokens, temperature, timeout_s, enabled, vision, updated_at)"
            " VALUES (:id, :protocol, :base_url, :model, :api_key, :max_tokens,"
            " :temperature, :timeout_s, :enabled, :vision, :updated_at)",
            row,
        )
    return True


def get_config(
    config_id: str = "default", conn: sqlite3.Connection | None = None
) -> dict | None:
    """取一条配置（含明文 key）。**仅供服务端内部使用**，不要直接返回给 HTTP。"""
    c = connect(conn)
    row = c.execute(
        "SELECT * FROM ai_providers WHERE id = ?", (config_id,)
    ).fetchone()
    return dict(row) if row else None


def active_config(conn: sqlite3.Connection | None = None) -> dict | None:
    """当前启用的配置；没有就返回 ``None``（调用方据此给 503 ai_disabled）。"""
    c = connect(conn)
    row = c.execute(
        "SELECT * FROM ai_providers WHERE enabled = 1 ORDER BY id LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def base_url_for(config: dict) -> str:
    """空 base_url → 用协议默认；非空原样返回（``/v1`` 去重交给 provider）。"""
    base = str(config.get("base_url") or "").strip()
    return base or DEFAULT_BASES.get(str(config.get("protocol") or ""), "")


def save_config(
    config_id: str, changes: dict, conn: sqlite3.Connection | None = None
) -> dict:
    """局部更新一条配置（改库即生效）。返回更新后的完整行。

    ★ 白名单字段：调用方传什么就写什么会变成"任意列注入"。
      ``updated_at`` 由本函数自己写，不接受外部传。
    """
    c = connect(conn)
    allowed = set(_FIELDS) - {"id", "updated_at"}
    clean = {k: v for k, v in changes.items() if k in allowed}
    if not clean:
        return get_config(config_id, conn) or {}
    if "protocol" in clean and clean["protocol"] not in DEFAULT_BASES:
        raise ValueError(f"protocol 非法：{clean['protocol']}")
    # enabled / vision 用 0/1，避免把 "false" 这种字符串写成真值
    for flag in ("enabled", "vision"):
        if flag in clean:
            clean[flag] = int(bool(clean[flag]))
    sets = ", ".join(f"{k} = ?" for k in clean)
    with c:
        c.execute(
            f"UPDATE ai_providers SET {sets}, updated_at = ? WHERE id = ?",
            (*clean.values(), _now(), config_id),
        )
    return get_config(config_id, conn) or {}


def public_config(
    config_id: str = "default", conn: sqlite3.Connection | None = None
) -> dict | None:
    """``GET /api/ai/config`` 的形状：key 只给 ``sk-…c9f2`` 掩码（§8.4）。

    首 3 + 尾 4；太短的 key（≤7）只保留首字符，避免掩码反而泄露全文。
    """
    row = get_config(config_id, conn)
    if row is None:
        return None
    out = dict(row)
    key = str(out.get("api_key") or "")
    out["api_key"] = mask_key(key)
    out["base_url_effective"] = base_url_for(row)
    return out


def mask_key(key: str) -> str:
    """``sk-abcdefghijkl…c9f2`` → ``sk-…c9f2``；短 key 不泄露。"""
    if not key:
        return ""
    if len(key) <= 7:
        return key[0] + "…"
    return f"{key[:3]}…{key[-4:]}"


__all__ = [
    "SEED_DEFAULT",
    "DEFAULT_BASES",
    "seed_defaults",
    "get_config",
    "active_config",
    "base_url_for",
    "save_config",
    "public_config",
    "mask_key",
]
