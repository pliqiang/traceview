"""OAuth 授权服务器所需的四张表的全部 SQL。

放在 store 层而不是 api 层：**这些是持久化事实**（谁注册过、发过哪些码、
哪些 token 还有效），它们的生命周期与进程无关。放 api 层会让"重启后
所有已授权客户端失效"，那是很难受的体验，而且是靠代码结构意外造成的。

★ token 只存 ``sha256(raw)``。被拖库拿不到可用凭据；服务端也不需要原文
（比对时对收到的 token 哈希一次即可）。唯一例外是默认身份那条
（``mcp_default_token``），因为它的用途就是"显示给人复制"。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time

from traceview.store.db import connect

# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def new_token(prefix: str = "mcp_") -> str:
    """前缀让 token 在日志/配置里可辨认来源（不是安全措施，是可读性）。"""
    return prefix + secrets.token_urlsafe(32)


def _loads(raw: str | None, default: object) -> object:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# 客户端（RFC 7591 动态注册）
# ---------------------------------------------------------------------------


def save_client(
    *,
    client_id: str,
    client_secret: str | None,
    client_name: str | None,
    redirect_uris: list[str],
    scope: str | None,
    token_endpoint_auth_method: str | None,
    grant_types: list[str],
    application_type: str | None,
    secret_expires_at: int | None,
    conn: sqlite3.Connection | None = None,
) -> None:
    """写一个客户端。**幂等 upsert**：同 client_id 重注册时覆盖。"""
    c = connect(conn)
    with c:
        c.execute(
            """INSERT INTO oauth_clients
                 (client_id, client_secret, client_name, redirect_uris, scope,
                  token_endpoint_auth_method, grant_types, application_type,
                  issued_at, secret_expires_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(client_id) DO UPDATE SET
                 client_secret=excluded.client_secret,
                 client_name=excluded.client_name,
                 redirect_uris=excluded.redirect_uris,
                 scope=excluded.scope,
                 token_endpoint_auth_method=excluded.token_endpoint_auth_method,
                 grant_types=excluded.grant_types,
                 application_type=excluded.application_type,
                 issued_at=excluded.issued_at,
                 secret_expires_at=excluded.secret_expires_at""",
            (
                client_id, client_secret, client_name,
                json.dumps(redirect_uris), scope,
                token_endpoint_auth_method, json.dumps(grant_types),
                application_type, int(time.time()), secret_expires_at,
            ),
        )


def get_client(client_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    row = connect(conn).execute(
        "SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)
    ).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["redirect_uris"] = _loads(out.get("redirect_uris"), [])
    out["grant_types"] = _loads(out.get("grant_types"), [])
    return out


def delete_client(client_id: str, conn: sqlite3.Connection | None = None) -> int:
    c = connect(conn)
    with c:
        n = c.execute("DELETE FROM oauth_clients WHERE client_id = ?", (client_id,)).rowcount
        c.execute("DELETE FROM oauth_tokens WHERE client_id = ?", (client_id,))
    return int(n)


# ---------------------------------------------------------------------------
# 授权请求中间态（/authorize ↔ 用户点同意）
# ---------------------------------------------------------------------------


def save_pending(
    *,
    pending_id: str,
    client_id: str,
    scopes: list[str],
    code_challenge: str,
    redirect_uri: str,
    redirect_explicit: bool,
    resource: str | None,
    state: str | None,
    ttl_seconds: int,
    conn: sqlite3.Connection | None = None,
) -> None:
    c = connect(conn)
    now = int(time.time())
    with c:
        c.execute(
            """INSERT OR REPLACE INTO oauth_pending
                 (id, client_id, scopes, code_challenge, redirect_uri,
                  redirect_explicit, resource, state, created_at, expires_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                pending_id, client_id, json.dumps(scopes), code_challenge,
                redirect_uri, int(redirect_explicit), resource, state,
                now, now + ttl_seconds,
            ),
        )


def take_pending(pending_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """**取走**（单次消费）。过期返回 ``None`` 并顺手删掉。

    一次性是安全要求：nonce 若能重复使用，一个泄漏的授权页 URL
    就能被别人反复用来换新 code。
    """
    c = connect(conn)
    row = c.execute("SELECT * FROM oauth_pending WHERE id = ?", (pending_id,)).fetchone()
    if row is None:
        return None
    with c:
        c.execute("DELETE FROM oauth_pending WHERE id = ?", (pending_id,))
    out = dict(row)
    out["scopes"] = _loads(out.get("scopes"), [])
    out["redirect_explicit"] = bool(out.get("redirect_explicit"))
    if int(out.get("expires_at") or 0) < int(time.time()):
        return None
    return out


def peek_pending(pending_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """**只读**地看一个授权请求（不消费）。

    ★ 为什么 GET 与 POST 要用不同的用法：授权页是"GET 渲染表单 → POST 提交"。
    如果 GET 就取走 nonce，那么用户在页面上点"授权"时 POST 必然拿到
    ``None``——表现就是"每次授权都提示链接已失效"（实测踩过）。
    单次消费的真正位置是 POST：那一击才是"授权"这个动作本身。
    """
    row = connect(conn).execute(
        "SELECT * FROM oauth_pending WHERE id = ?", (pending_id,)
    ).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["scopes"] = _loads(out.get("scopes"), [])
    out["redirect_explicit"] = bool(out.get("redirect_explicit"))
    if int(out.get("expires_at") or 0) < int(time.time()):
        return None
    return out


def purge_pending(conn: sqlite3.Connection | None = None) -> int:
    c = connect(conn)
    with c:
        return int(
            c.execute("DELETE FROM oauth_pending WHERE expires_at < ?", (int(time.time()),)).rowcount
        )


# ---------------------------------------------------------------------------
# 授权码
# ---------------------------------------------------------------------------


def save_code(
    *,
    code: str,
    client_id: str,
    scopes: list[str],
    expires_at: float,
    code_challenge: str,
    redirect_uri: str,
    redirect_explicit: bool,
    resource: str | None,
    conn: sqlite3.Connection | None = None,
) -> None:
    c = connect(conn)
    with c:
        c.execute(
            """INSERT OR REPLACE INTO oauth_codes
                 (code, client_id, scopes, expires_at, code_challenge,
                  redirect_uri, redirect_explicit, resource, subject)
               VALUES (?,?,?,?,?,?,?,?,NULL)""",
            (
                code, client_id, json.dumps(scopes), expires_at,
                code_challenge, redirect_uri, int(redirect_explicit), resource,
            ),
        )


def take_code(code: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """**取走**（单次消费）。RFC 6749 §4.1.2：码被用过一次就必须失效。

    过期码同样取走并返回 ``None``——留着会被下一次调用当作"已使用"，
    那和"过期"在语义上没区别，都不该成功。
    """
    c = connect(conn)
    row = c.execute("SELECT * FROM oauth_codes WHERE code = ?", (code,)).fetchone()
    if row is None:
        return None
    with c:
        c.execute("DELETE FROM oauth_codes WHERE code = ?", (code,))
    out = dict(row)
    out["scopes"] = _loads(out.get("scopes"), [])
    out["redirect_explicit"] = bool(out.get("redirect_explicit"))
    if float(out.get("expires_at") or 0) < time.time():
        return None
    return out


def purge_codes(conn: sqlite3.Connection | None = None) -> int:
    c = connect(conn)
    with c:
        return int(c.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (time.time(),)).rowcount)


# ---------------------------------------------------------------------------
# 令牌
# ---------------------------------------------------------------------------


def save_token(
    *,
    raw: str,
    kind: str,
    client_id: str,
    scopes: list[str],
    expires_at: int | None,
    conn: sqlite3.Connection | None = None,
) -> None:
    c = connect(conn)
    with c:
        c.execute(
            "INSERT OR REPLACE INTO oauth_tokens"
            " (token_hash, kind, client_id, scopes, expires_at, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                hash_token(raw), kind, client_id, json.dumps(scopes),
                expires_at, int(time.time()),
            ),
        )


def load_token(raw: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """按原文查 token（内部哈希后查）。过期返回 ``None`` 并**不删除**：

    删除会让"这个 token 过期了"和"这个 token 从不存在"看起来一样；
    而调用方（SDK 的 verifier）两者都返回 ``None``，所以留着无副作用，
    留着才能让诊断脚本分辨。
    """
    row = connect(conn).execute(
        "SELECT * FROM oauth_tokens WHERE token_hash = ?", (hash_token(raw),)
    ).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["scopes"] = _loads(out.get("scopes"), [])
    if out.get("expires_at") and int(out["expires_at"]) < int(time.time()):
        return None
    return out


def delete_token(raw: str, conn: sqlite3.Connection | None = None) -> int:
    c = connect(conn)
    with c:
        return int(
            c.execute("DELETE FROM oauth_tokens WHERE token_hash = ?", (hash_token(raw),)).rowcount
        )


def delete_tokens_of_client(client_id: str, conn: sqlite3.Connection | None = None) -> int:
    c = connect(conn)
    with c:
        return int(c.execute("DELETE FROM oauth_tokens WHERE client_id = ?", (client_id,)).rowcount)


def count_tokens(conn: sqlite3.Connection | None = None) -> dict:
    rows = connect(conn).execute(
        "SELECT kind, COUNT(*) AS n FROM oauth_tokens GROUP BY kind"
    ).fetchall()
    return {r["kind"]: int(r["n"]) for r in rows}


def purge_tokens(conn: sqlite3.Connection | None = None) -> int:
    c = connect(conn)
    now = int(time.time())
    with c:
        return int(
            c.execute(
                "DELETE FROM oauth_tokens WHERE expires_at IS NOT NULL AND expires_at < ?",
                (now,),
            ).rowcount
        )


__all__ = [
    "hash_token",
    "new_token",
    "save_client",
    "get_client",
    "delete_client",
    "save_pending",
    "take_pending",
    "peek_pending",
    "purge_pending",
    "save_code",
    "take_code",
    "purge_codes",
    "save_token",
    "load_token",
    "delete_token",
    "delete_tokens_of_client",
    "count_tokens",
    "purge_tokens",
]
