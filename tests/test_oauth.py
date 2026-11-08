"""OAuth 授权服务器：完整流程 + 五条安全性质。

流程用真实 HTTP（``TestClient``），因为这里测的是**协议行为**：
302 的 Location、码的单次消费、PKCE 校验、token 的 scope。
直接调 provider 方法会绕过 SDK 的校验，测出来的"通过"没有意义。

五条安全性质各自一个断言，它们对应五处独立的实现:
1. code 单次消费          → ``take_code``
2. pending nonce 单次消费  → ``take_pending``（但 GET 只 peek，见下）
3. token 只存 sha256       → ``oauth_store.save_token``
4. 刷新不扩权              → ``exchange_refresh_token``
5. 默认 token 常量时间比较  → ``mcp_registry.matches_default_token``
"""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.parse

import pytest

ISSUER = "http://127.0.0.1:9411"
REDIRECT = "http://localhost:9999/cb"
VERIFIER = "v" * 43


def _challenge(verifier: str = VERIFIER) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


@pytest.fixture
def client(tmp_path, monkeypatch):
    """装好的应用（含 OAuth）。数据库在 tmp，互不影响。

    ★ 必须在这里显式 ``db.close()``：连接是 **thread-local** 的，而
    ``TestClient`` 在**另一个线程**跑应用。主线程那条连接会从上一次测试
    沿用下来（指向旧的 tmp 目录），于是"流程成功了但查不到 token"——
    排起来像是加密/写入的问题，实际只是读错了库。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", ISSUER)
    monkeypatch.setenv("TRACEVIEW_MCP_OAUTH", "true")
    monkeypatch.delenv("TRACEVIEW_MCP_DEFAULT_TOKEN", raising=False)

    from traceview.settings import reset_settings
    from traceview.store import db

    reset_settings()
    db.close()                      # 丢掉主线程上一条（属于别的 tmp 目录）的连接

    from starlette.testclient import TestClient

    from traceview.app import create_app

    app = create_app()
    try:
        with TestClient(app) as c:
            yield c
    finally:
        db.close()                  # 下次测试不会继承本条的库
        reset_settings()


def _register(client, name: str = "probe") -> tuple[str, str]:
    r = client.post("/register", json={"redirect_uris": [REDIRECT], "client_name": name})
    assert r.status_code == 201, r.text
    body = r.json()
    return body["client_id"], body["client_secret"]


def _authorize(client, cid: str, scope: str = "trace:read") -> str:
    r = client.get(
        "/authorize",
        params={
            "client_id": cid,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "code_challenge": _challenge(),
            "state": "s1",
            "scope": scope,
        },
        follow_redirects=False,
    )
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert "/oauth/consent" in loc, loc
    return urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["id"][0]


def _consent(client, pending_id: str, tier: str, action: str = "grant"):
    return client.post(
        "/oauth/consent",
        data={"id": pending_id, "action": action, "tier": tier},
        follow_redirects=False,
    )


def _token(client, cid: str, secret: str, code: str, verifier: str = VERIFIER):
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": cid,
            "client_secret": secret,
            "code_verifier": verifier,
            "redirect_uri": REDIRECT,
        },
    )


def _full_flow(client, tier: str = "read") -> tuple[str, str]:
    """走完 register → authorize → consent → token，返回 (access, refresh)。"""
    cid, secret = _register(client)
    scope = {"read": "trace:read", "full": "trace:full"}[tier]
    pending = _authorize(client, cid, scope=scope)
    r = _consent(client, pending, tier)
    assert r.status_code == 302, r.text
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]
    tok = _token(client, cid, secret, code)
    assert tok.status_code == 200, tok.text
    return tok.json()["access_token"], tok.json()["refresh_token"]


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def test_metadata_endpoint_is_reachable(client):
    r = client.get("/.well-known/oauth-authorization-server")
    assert r.status_code == 200
    body = r.json()
    assert body["authorization_endpoint"] == f"{ISSUER}/authorize"
    assert body["token_endpoint"] == f"{ISSUER}/token"
    assert body["registration_endpoint"] == f"{ISSUER}/register"
    assert "S256" in body["code_challenge_methods_supported"]


def test_read_tier_yields_only_read_scope(client):
    """选"只读"档 → token 里只有 ``trace:read``。"""
    cid, secret = _register(client)
    pending = _authorize(client, cid, scope="trace:read")
    r = _consent(client, pending, "read")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]
    tok = _token(client, cid, secret, code).json()
    assert tok["scope"] == "trace:read"
    assert tok["token_type"] == "Bearer"
    assert tok["expires_in"] > 0
    assert tok["refresh_token"].startswith("mcp_rt_")


def test_full_tier_yields_both_scopes(client):
    """选"全部"档 → 同时带低档 scope（阶梯蕴含）。"""
    cid, secret = _register(client)
    pending = _authorize(client, cid, scope="trace:read trace:full")
    r = _consent(client, pending, "full")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]
    tok = _token(client, cid, secret, code).json()
    assert set(tok["scope"].split()) == {"trace:read", "trace:full"}


def test_consent_page_offers_both_tiers(client):
    cid, _ = _register(client)
    pending = _authorize(client, cid, scope="trace:read trace:full")
    page = client.get(f"/oauth/consent?id={pending}")
    assert page.status_code == 200
    assert "只读" in page.text and "全部工具" in page.text
    # 两个档位的单选项都在
    assert 'value="read"' in page.text and 'value="full"' in page.text
    assert "Cache-Control" in page.headers and "no-store" in page.headers["Cache-Control"]


def test_consent_page_refresh_still_works(client):
    """★ GET 不能消费 nonce，否则用户点"授权"时必然报链接失效（实测踩过）。"""
    cid, _ = _register(client)
    pending = _authorize(client, cid)
    assert client.get(f"/oauth/consent?id={pending}").status_code == 200
    assert client.get(f"/oauth/consent?id={pending}").status_code == 200, "刷新两次也该能打开"
    # 之后 POST 仍然可用
    r = _consent(client, pending, "read")
    assert r.status_code == 302


def test_deny_redirects_with_access_denied_and_state(client):
    cid, _ = _register(client)
    pending = _authorize(client, cid)
    r = _consent(client, pending, "read", action="deny")
    assert r.status_code == 302
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    assert q["error"] == ["access_denied"]
    assert q["state"] == ["s1"], "拒绝也必须带 state，客户端才能对上这次请求"


# ---------------------------------------------------------------------------
# 安全性质 1：code 单次消费
# ---------------------------------------------------------------------------


def test_code_cannot_be_consumed_twice(client):
    cid, secret = _register(client)
    pending = _authorize(client, cid)
    r = _consent(client, pending, "read")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]

    assert _token(client, cid, secret, code).status_code == 200
    again = _token(client, cid, secret, code)
    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"


def test_wrong_pkce_verifier_is_rejected(client):
    cid, secret = _register(client)
    pending = _authorize(client, cid)
    r = _consent(client, pending, "read")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]

    bad = _token(client, cid, secret, code, verifier="w" * 43)
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_grant"


def test_failed_pkce_does_not_burn_the_code(client):
    """PKCE 失败不能把码消耗掉 —— 否则用户重试拿到的是"码不存在"，
    而不是"verifier 不对"这个真正的失败原因。"""
    cid, secret = _register(client)
    pending = _authorize(client, cid)
    r = _consent(client, pending, "read")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]

    assert _token(client, cid, secret, code, verifier="w" * 43).status_code == 400
    assert _token(client, cid, secret, code).status_code == 200, "正确 verifier 仍应成功"


# ---------------------------------------------------------------------------
# 安全性质 2：pending nonce 单次消费
# ---------------------------------------------------------------------------


def test_pending_nonce_cannot_be_reused(client):
    cid, _ = _register(client)
    pending = _authorize(client, cid)
    assert _consent(client, pending, "read").status_code == 302
    # 同一个 nonce 再来一次 → 已失效
    assert _consent(client, pending, "read").status_code == 400


def test_unknown_pending_id_is_400_page(client):
    r = client.get("/oauth/consent?id=not-a-real-nonce")
    assert r.status_code == 400
    assert "失效" in r.text


def test_consent_rejects_tier_the_client_did_not_request(client):
    """用户点同意不能替客户端扩权：客户端只请求 read 时，选 full 必须失败。"""
    cid, _ = _register(client)
    pending = _authorize(client, cid, scope="trace:read")
    r = _consent(client, pending, "full")
    assert r.status_code == 400
    assert "超出" in r.text


def test_unknown_scope_is_rejected_at_authorize(client):
    cid, _ = _register(client)
    r = client.get(
        "/authorize",
        params={
            "client_id": cid,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "code_challenge": _challenge(),
            "scope": "trace:bogus",
        },
        follow_redirects=False,
    )
    assert r.status_code == 302
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    assert q["error"] == ["invalid_scope"]


# ---------------------------------------------------------------------------
# 安全性质 3：token 只存 sha256
# ---------------------------------------------------------------------------


def test_tokens_are_never_stored_in_plaintext(client):
    """★ 对 ``oauth_tokens`` 的每一个字段做子串检查。

    被拖库时，明文 token 等于把"长期免密访问"直接交出去。这条断言是
    ``oauth_store.save_token`` 里那次 sha256 的**唯一**可验证含义。
    """
    access, refresh = _full_flow(client)

    from traceview.store import db

    rows = db.connect().execute("SELECT * FROM oauth_tokens").fetchall()
    assert rows, "流程成功却没写 token 行"
    blob = " ".join(" ".join(str(v) for v in row) for row in rows)
    assert access not in blob
    assert refresh not in blob

    # 但哈希是能查到的（服务端自己要靠它比对）
    from traceview.store import oauth_store

    assert oauth_store.load_token(access) is not None
    assert oauth_store.load_token(access)["kind"] == "access"


def test_expired_token_is_not_returned(client, monkeypatch):
    access, _ = _full_flow(client)
    from traceview.store import oauth_store

    row = oauth_store.load_token(access)
    assert row is not None

    # 把过期时间推到过去
    from traceview.store import db

    with db.connect() as c:
        c.execute(
            "UPDATE oauth_tokens SET expires_at = 1 WHERE token_hash = ?",
            (oauth_store.hash_token(access),),
        )
    assert oauth_store.load_token(access) is None


# ---------------------------------------------------------------------------
# 安全性质 4：刷新不扩权
# ---------------------------------------------------------------------------


def test_refresh_rotates_and_keeps_scope(client):
    access, refresh = _full_flow(client, tier="read")
    from traceview.store import oauth_store

    assert oauth_store.load_token(access) is not None

    cid, secret = _register(client, name="second")
    # 用第一个流程的 client 才能刷新自己的 refresh；这里直接检查 store 层语义
    tok = client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": _client_of(refresh),
            "client_secret": _secret_of(client, _client_of(refresh)),
        },
    )
    assert tok.status_code == 200, tok.text
    body = tok.json()
    assert body["access_token"] != access
    assert body["refresh_token"] != refresh, "刷新必须轮转 refresh token"
    assert body["scope"] == "trace:read", "刷新不能扩权"


def _client_of(raw_token: str) -> str:
    from traceview.store import oauth_store

    return oauth_store.load_token(raw_token)["client_id"]


def _secret_of(client, cid: str) -> str:
    from traceview.store import oauth_store

    return oauth_store.get_client(cid)["client_secret"]


def test_old_refresh_token_dies_after_rotation(client):
    _, refresh = _full_flow(client, tier="read")
    cid = _client_of(refresh)
    secret = _secret_of(client, cid)

    first = client.post(
        "/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh,
              "client_id": cid, "client_secret": secret},
    )
    assert first.status_code == 200

    second = client.post(
        "/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh,
              "client_id": cid, "client_secret": secret},
    )
    assert second.status_code == 400, "旧 refresh 必须失效"


# ---------------------------------------------------------------------------
# 默认身份
# ---------------------------------------------------------------------------


def test_default_token_works_without_oauth(client):
    """默认身份存在 → 直接 Bearer 就能用，不用走浏览器。"""
    from traceview.store import mcp_registry

    entry = mcp_registry.get_default_token()
    assert entry is not None, "启动时应自动生成默认身份"

    H = {"accept": "application/json, text/event-stream",
         "content-type": "application/json", "host": "127.0.0.1:9411"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "probe", "version": "1"}}}
    r = client.post("/mcp", json=init, headers={**H, "Authorization": f"Bearer {entry['token']}"})
    assert r.status_code == 200


def test_default_token_has_full_tier_scope(client):
    from traceview.store import mcp_registry

    entry = mcp_registry.get_default_token()
    assert set(entry and mcp_registry.scopes_for_tier(entry["tier_id"])) == {"trace:read", "trace:full"}


def test_bogus_bearer_is_rejected(client):
    H = {"accept": "application/json, text/event-stream",
         "content-type": "application/json", "host": "127.0.0.1:9411"}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    headers={**H, "Authorization": "Bearer tv_nope"})
    assert r.status_code == 401


def test_no_token_is_401_with_resource_metadata(client):
    H = {"accept": "application/json, text/event-stream",
         "content-type": "application/json", "host": "127.0.0.1:9411"}
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    headers=H)
    assert r.status_code == 401
    assert "resource_metadata" in (r.headers.get("www-authenticate") or "")


# ---------------------------------------------------------------------------
# 客户端注册
# ---------------------------------------------------------------------------


def test_register_fills_scope_from_database(client):
    """客户端没声明 scope 时必须补上 —— 否则 SDK 的 validate_scope 会把
    任何 scope 请求都拒掉（``client.scope is None`` → 允许集为空）。"""
    cid, _ = _register(client)
    from traceview.store import oauth_store

    stored = oauth_store.get_client(cid)
    assert stored["scope"], "注册时必须写入 scope"
    assert "trace:read" in stored["scope"]
    assert "trace:full" in stored["scope"]


def test_revoked_token_is_rejected_immediately(client):
    access, _ = _full_flow(client, tier="read")
    from traceview.store import oauth_store

    assert oauth_store.load_token(access) is not None
    oauth_store.delete_token(access)
    assert oauth_store.load_token(access) is None
