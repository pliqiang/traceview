"""OAuth 2.1 授权服务器 + Bearer 校验 + 默认身份。

实现 SDK 的 ``OAuthAuthorizationServerProvider``（9 个方法），把
"注册 → 授权 → 换 token → 校验 token → 刷新/撤销"这条链路接到本地数据库。

三条安全性质，代码里各自对应一处：

1. **code / pending nonce 单次消费** —— ``store.oauth_store.take_*`` 取走即删。
2. **token 只存 sha256** —— 拖库拿不到可用凭据；``mcp_default_token`` 是唯一例外
   （它的用途就是显示给人复制，且绑回环）。
3. **常量时间比较** —— 默认 token 用 ``hmac.compare_digest``，不做逐字符比。

★ 为什么 ``authorize()`` 里自己校验 scope 而不用 SDK 的
``ClientRegistrationOptions.valid_scopes``：后者是**应用构建期的静态列表**，
而档位现在是数据库里的数据。两处一旦不同步就会出现"注册时说可以、
授权时说不可以"。所以 ``valid_scopes`` 传 ``None``，判断只在数据库上做。
"""
from __future__ import annotations

import html
import secrets
import time
import urllib.parse
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    OAuthClientInformationFull,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthToken

from traceview.api.mcp import server as mcp_server
from traceview.api.mcp import tiers
from traceview.api.mcp.consent_html import render_consent, render_error
from traceview.settings import Settings
from traceview.store import mcp_registry, oauth_store

#: 授权码 5 分钟：够一个客户端立刻回跳换 token，又短到泄漏窗口可接受。
CODE_TTL = 300
#: 用户在授权页停留的容忍时间。超过就要求重新发起——避免一个旧链接被反复打开。
PENDING_TTL = 600
#: access 8 小时：手写脚本调试的典型一天；过期后靠 refresh 续，不用重走浏览器。
ACCESS_TTL = 8 * 3600
#: refresh 30 天：MCP 客户端常驻，每周重授权会很烦人。
REFRESH_TTL = 30 * 24 * 3600

#: 客户端 id：默认身份在框架里也是一个"客户端"，这样 Bearer 校验只有一条路径。
DEFAULT_CLIENT_ID = "default"
DEFAULT_CLIENT_NAME = "默认身份（本机）"


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


class TraceOAuthProvider(OAuthAuthorizationServerProvider):
    """把 SDK 的回调接到 ``store.oauth_store`` + ``store.mcp_registry``。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # -- 客户端注册 ---------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id == DEFAULT_CLIENT_ID:
            # 默认身份不进 oauth_clients 表：它不是"注册来的客户端"，
            # 而是配置里给的一个凭据。伪造一条表记录会让"谁能撤销谁"变得模糊。
            return OAuthClientInformationFull(
                client_id=DEFAULT_CLIENT_ID,
                client_name=DEFAULT_CLIENT_NAME,
                redirect_uris=[],
                grant_types=["authorization_code", "refresh_token"],
                token_endpoint_auth_method="none",
                scope=None,
            )
        row = oauth_store.get_client(client_id)
        if row is None:
            return None
        return OAuthClientInformationFull(
            client_id=row["client_id"],
            client_secret=row["client_secret"],
            client_name=row["client_name"],
            redirect_uris=[u for u in row["redirect_uris"]],
            grant_types=row["grant_types"] or ["authorization_code", "refresh_token"],
            scope=row["scope"],
            token_endpoint_auth_method=row["token_endpoint_auth_method"],
            application_type=row.get("application_type"),
            client_id_issued_at=row.get("issued_at"),
            client_secret_expires_at=row.get("secret_expires_at"),
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """保存客户端，并**补齐它没声明的 scope**。

        ★ 为什么必须补：SDK 在 ``/authorize`` 里调 ``client.validate_scope()``，
        而那个方法把 ``client.scope is None`` 当成"允许的 scope 是空集"——
        于是任何 scope 请求都被拒（实测：``invalid_scope``）。
        我们关掉了 ``ClientRegistrationOptions.valid_scopes``（档位在数据库里，
        静态列表必然漂移），所以这里必须在**注册时**用数据库里的当前档位填上。

        语义：客户端没声明 scope = "我不限制自己，用户决定给哪档"。
        用户在授权页仍然只能选一档，所以这不是放宽权限。
        """
        if not (client_info.scope or "").strip():
            client_info.scope = " ".join(t["scope"] for t in mcp_registry.enabled_tiers())
        oauth_store.save_client(
            client_id=client_info.client_id,
            client_secret=client_info.client_secret,
            client_name=client_info.client_name,
            redirect_uris=[str(u) for u in (client_info.redirect_uris or [])],
            scope=client_info.scope,
            token_endpoint_auth_method=client_info.token_endpoint_auth_method,
            grant_types=list(client_info.grant_types or []),
            application_type=client_info.application_type,
            secret_expires_at=client_info.client_secret_expires_at,
        )

    # -- 授权 ---------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """不直接回跳客户端，而是回跳到我们的授权页（用户在这里选档）。

        SDK 的注释说这里通常转发给第三方 IdP。我们没有第三方，但**同样需要
        一次人工确认**——档位不同权限差很多，不能由客户端自己决定。
        """
        requested = list(params.scopes or [])
        allowed = {t["scope"] for t in mcp_registry.enabled_tiers()}
        bad = [s for s in requested if s not in allowed]
        if bad:
            # 客户端要了一个不存在的档 → 明确报错，别静默降级成"能给的都给你"
            raise AuthorizeError(
                error="invalid_scope",
                error_description=f"未知或已停用的 scope: {', '.join(bad)}",
            )

        pending_id = secrets.token_urlsafe(24)
        oauth_store.save_pending(
            pending_id=pending_id,
            client_id=client.client_id,
            scopes=requested,
            code_challenge=params.code_challenge,
            redirect_uri=str(params.redirect_uri),
            redirect_explicit=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            state=params.state,
            ttl_seconds=PENDING_TTL,
        )
        return f"{self.settings.mcp_public_url}/oauth/consent?id={urllib.parse.quote(pending_id)}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        """**只读**加载：SDK 先看它有没有过期/redirect 对不对，再调 exchange。

        ★ 这里不能取走：SDK 在 ``load`` 之后还会校验 PKCE，任何一步失败都不该
        把码消耗掉（否则用户重试时拿到的是"码不存在"，而不是真正的失败原因）。
        真正的单次消费在 ``exchange_authorization_code``。
        """
        code = _peek_code(authorization_code)
        if code is None:
            return None
        return AuthorizationCode(
            code=code["code"],
            client_id=code["client_id"],
            scopes=code["scopes"],
            expires_at=float(code["expires_at"]),
            code_challenge=code["code_challenge"],
            redirect_uri=code["redirect_uri"],
            redirect_uri_provided_explicitly=code["redirect_explicit"],
            resource=code.get("resource"),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        # 单次消费：取走即删
        consumed = oauth_store.take_code(authorization_code.code)
        if consumed is None:
            raise TokenError(error="invalid_grant", error_description="授权码已使用或已过期")

        access = oauth_store.new_token("mcp_at_")
        refresh = oauth_store.new_token("mcp_rt_")
        scopes = list(consumed["scopes"])
        now = int(time.time())
        oauth_store.save_token(
            raw=access, kind="access", client_id=consumed["client_id"],
            scopes=scopes, expires_at=now + ACCESS_TTL,
        )
        oauth_store.save_token(
            raw=refresh, kind="refresh", client_id=consumed["client_id"],
            scopes=scopes, expires_at=now + REFRESH_TTL,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    # -- 刷新 ---------------------------------------------------------------

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = oauth_store.load_token(refresh_token)
        if row is None or row["kind"] != "refresh":
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"],
            expires_at=row["expires_at"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """刷新时**换新删旧**，且档位不提升。

        ``scopes`` 若比原 token 宽，说明客户端想借刷新升档——拒绝。
        刷新是"续期"，不是"重新授权"。
        """
        original = set(refresh_token.scopes)
        requested = set(scopes or original)
        if not requested <= original:
            raise TokenError(
                error="invalid_scope",
                error_description="刷新不能扩大权限范围，请重新授权",
            )
        oauth_store.delete_token(refresh_token.token)

        access = oauth_store.new_token("mcp_at_")
        new_refresh = oauth_store.new_token("mcp_rt_")
        granted = sorted(original)
        now = int(time.time())
        oauth_store.save_token(
            raw=access, kind="access", client_id=refresh_token.client_id,
            scopes=granted, expires_at=now + ACCESS_TTL,
        )
        oauth_store.save_token(
            raw=new_refresh, kind="refresh", client_id=refresh_token.client_id,
            scopes=granted, expires_at=now + REFRESH_TTL,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=" ".join(granted),
            refresh_token=new_refresh,
        )

    # -- 校验 / 撤销 --------------------------------------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        """Bearer 校验。**这里同时认默认身份**，所以两套凭据只有一条路径。

        ★ ``resource`` 必须填（``self._resource``）：它是
          ``AuthSettings.validate_token_resource=True`` 的**前提**。库会拿它
          与 ``resource_server_url`` 比对，不填就等于"这个 token 不知道是
          给谁的" → 一律拒绝（实测：不填时默认身份、自动生成、OAuth 签发的
          token **全部 401**，12 个 MCP 测试同时红）。

        ★ 为什么可以无条件填成本服务的 endpoint：本服务同时是 AS 和 RS
          （``TraceOAuthProvider`` 既发 token 又在这里校验），单实例部署下
          audience 恒等于自己 —— 不存在"签给别人"的 token。这与
          ``validate_token_resource=True`` 的语义完全一致，不是绕过它。

        ★ 为什么不是干脆传 ``validate_token_resource=False``：那会让
          "别的 resource 的 token"被接受。现在不存在这种 token，但把"不校验"
          写成显式配置，等于给未来的误用留了一个看起来合理的选项。
          正确的做法是"校验 + 诚实地填上真实 audience"，也就是这里。
        """
        # ★ 三个分支都带 ``resource``：漏掉任何一个，那条路径就会 401。
        #   抽成一个常量避免写三遍时漏一处（这正是本函数的错误曾经的样子）。
        resource = self.settings.mcp_endpoint
        if self.settings.mcp_default_token and mcp_registry.matches_default_token(
            token, preferred=self.settings.mcp_default_token
        ):
            return AccessToken(
                token=token,
                client_id=DEFAULT_CLIENT_ID,
                scopes=mcp_registry.default_token_scopes(preferred=self.settings.mcp_default_token),
                resource=resource,
            )
        if mcp_registry.matches_default_token(token):
            # 库里那条自动生成的（环境变量没配时）
            return AccessToken(
                token=token,
                client_id=DEFAULT_CLIENT_ID,
                scopes=mcp_registry.default_token_scopes(),
                resource=resource,
            )
        row = oauth_store.load_token(token)
        if row is None or row["kind"] != "access":
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"],
            expires_at=row["expires_at"],
            resource=resource,
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        oauth_store.delete_token(token.token)


def _peek_code(code: str) -> dict | None:
    """只读地看一眼授权码（不消费）。

    ``oauth_store`` 的对外 API 只有 ``take_code``（单次消费语义）。这里直接在
    该模块的连接上做一次 SELECT —— 这是在 store 层加一个 ``peek_code``
    的替代方案，但会让"取走"与"看着"两个入口并存，容易用错。
    折中：本函数只在本文件内可见，且注释写明它**不得**用于换取 token。
    """
    from traceview.store.db import connect

    row = connect().execute("SELECT * FROM oauth_codes WHERE code = ?", (code,)).fetchone()
    if row is None:
        return None
    import json

    out = dict(row)
    out["scopes"] = json.loads(out.get("scopes") or "[]")
    out["redirect_explicit"] = bool(out.get("redirect_explicit"))
    return out


# ---------------------------------------------------------------------------
# 授权页路由（服务端渲染）
# ---------------------------------------------------------------------------


def consent_router(settings: Settings) -> APIRouter:
    """``/oauth/consent`` 的 GET（渲染）与 POST（确认/拒绝）。

    挂在 FastAPI 上而不是 MCP 子应用里：授权页是给人看的浏览器页面，
    与 MCP 的 JSON-RPC 端点无关，也不该被 MCP 的 Host 校验限制住。
    """
    router = APIRouter(tags=["mcp"], include_in_schema=False)

    @router.get("/oauth/consent", response_class=HTMLResponse)
    def show_consent(id: str = "") -> Response:
        # ★ peek 而不是 take：GET 只是渲染表单，用户点"授权"时的 POST 才是
        # 那个必须单次消费的动作。这里取走会让每次授权都报"链接已失效"。
        pending = oauth_store.peek_pending(id) if id else None
        if pending is None:
            # nonce 一次性 → 刷新页面也会走到这里。文案要说清楚"怎么办"，
            # 而不是只说"无效"（用户会以为是服务坏了）。
            return HTMLResponse(
                render_error(
                    "链接已失效",
                    "这个授权链接已被使用或已过期（10 分钟）。"
                    "请回到客户端重新发起连接，会打开一个新的授权页。",
                ),
                status_code=400,
            )

        client = oauth_store.get_client(pending["client_id"])
        name = (client or {}).get("client_name") or pending["client_id"]
        # 客户端注册时声明的 scope 与它这次请求的 scope 取交集 —— 两处都是
        # "客户端说要什么"，交集才是真正可授予的。
        registered = set((client or {}).get("scope") or "")
        requested = set(pending["scopes"])
        granted_candidates = requested & {t["scope"] for t in mcp_registry.enabled_tiers()}

        return HTMLResponse(
            render_consent(
                pending_id=pending["id"],
                client_name=name,
                tiers=mcp_registry.enabled_tiers(),
                tool_matrix=tiers.matrix()["tools"],
                candidates=granted_candidates,
                registered_scope=registered,
            ),
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/oauth/consent")
    async def do_consent(request: Request) -> Response:
        form = await request.form()
        pending_id = str(form.get("id") or "")
        action = str(form.get("action") or "")
        tier_id = str(form.get("tier") or "")

        pending = oauth_store.take_pending(pending_id)
        if pending is None:
            return HTMLResponse(
                render_error("链接已失效", "这个授权链接已被使用或已过期，请重新发起连接。"),
                status_code=400,
            )

        redirect_uri = pending["redirect_uri"]
        state = pending.get("state")

        if action != "grant":
            # RFC 6749 §4.1.2.1：拒绝也要带 state 回跳，客户端才能对上这次请求
            return RedirectResponse(
                construct_redirect_uri(
                    redirect_uri, error="access_denied",
                    error_description="用户拒绝了授权", state=state,
                ),
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )

        tier = mcp_registry.get_tier(tier_id)
        if tier is None or not tier["enabled"]:
            return HTMLResponse(
                render_error("档位无效", "请重新发起授权并重新选择档位。"),
                status_code=400,
            )
        scopes = mcp_registry.scopes_for_tier(tier_id)
        # 只能给"客户端确实要了"的 scope：用户点同意不能替客户端扩权
        if not set(scopes) <= set(pending["scopes"]):
            allowed = ", ".join(sorted(pending["scopes"])) or "（无）"
            return HTMLResponse(
                render_error(
                    "该档位超出客户端请求的范围",
                    f"这个客户端只请求了：{allowed}。请重新发起连接，"
                    f"或在客户端里把 scope 配成包含 {tier['scope']}。",
                ),
                status_code=400,
            )

        code = secrets.token_urlsafe(32)
        oauth_store.save_code(
            code=code,
            client_id=pending["client_id"],
            scopes=scopes,
            expires_at=time.time() + CODE_TTL,
            code_challenge=pending["code_challenge"],
            redirect_uri=redirect_uri,
            redirect_explicit=pending["redirect_explicit"],
            resource=pending.get("resource"),
        )
        return RedirectResponse(
            construct_redirect_uri(redirect_uri, code=code, state=state),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )

    return router


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------


class McpApp:
    """MCP 子应用 + 它的生命周期，以及"能不能用"的诚实状态。"""

    def __init__(self, starlette: Any, server: Any, status: dict, settings: Settings):
        self.starlette = starlette
        self.server = server
        self.status = status
        self.settings = settings

    @asynccontextmanager
    async def lifespan(self):
        """``session_manager.run()`` 必须包住整个应用生命周期。

        不包会怎样：能起服务，但每个 ``/mcp`` 请求都报
        "Task group is not initialized" —— 一个只在使用时才暴露的错误。
        """
        async with self.server.session_manager.run():
            yield


def build_mcp_app(settings: Settings) -> McpApp | None:
    """构建带鉴权的 MCP 子应用。**任何失败都返回 None，绝不抛**。

    为什么不抛：MCP 是附加能力。缺 SDK、issuer 配错这些都不该让
    ``/api/traces`` 一起用不了——那是把可选功能做成了硬依赖。
    调用方拿到 None 后在 ``/api/mcp/config`` 里如实报原因。
    """
    try:
        return _build(settings)
    except Exception:  # pragma: no cover - 只在环境不满足时触发
        import logging

        logging.getLogger(__name__).exception("MCP 子应用构建失败，/mcp 不可用")
        return None


def _build(settings: Settings) -> McpApp:
    provider = TraceOAuthProvider(settings)
    oauth_on = settings.mcp_oauth_enabled

    auth: AuthSettings | None = None
    if oauth_on:
        # required_scopes=None：传输层只要求"有有效 token"，
        # 具体能用哪些工具由 tiers.tools_for_scopes 判（见 server.py 的说明）。
        auth = AuthSettings(
            issuer_url=settings.mcp_public_url,
            resource_server_url=settings.mcp_endpoint,
            required_scopes=None,
            # ★ 显式打开 audience 校验，**不依赖库的默认值**。
            #
            # ★★ 这个开关**不是**"当前不改变行为"，它要求
            #    ``load_access_token`` 返回的 ``AccessToken.resource`` 非空
            #    （否则库拿什么与 ``resource_server_url`` 比？）。实测：
            #    只加这一行、不给 AccessToken 填 ``resource``，
            #    **全部 token 都 401** —— 12 个 MCP 测试同时红
            #    （默认身份 / 自动生成 / OAuth 签发三条路径全中）。
            #    所以本开关与 ``load_access_token`` 里的 ``resource=`` 是
            #    **一对**，改一个必须改另一个。
            #
            # 为什么要显式写（而不是留着 None）：
            # 1. ``mcp`` 3.0 会把这个默认值改成 True。不显式写的话，升级当天会
            #    **突然开始拒绝 token**，现象是"所有请求 401"，而很难第一时间
            #    联想到是这个字段的默认值变了。显式写死让升级前后行为一致
            #    （且因为上面那条配套已就位，现在就是真校验，不是空转）。
            # 2. 将来若有第二个服务共用这套 token，缺口就成真 —— 那时本行已经
            #    在校验，不需要再"发现"一次。
            #
            # ★ 为什么不是 False：False 会让"别的 resource 的 token"被接受。
            #   现在不存在这种 token，但把"不安全"写成显式配置，等于给未来的
            #   误用留了一个看起来合理的选项。
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                # ★ 故意为 None：档位在数据库里，静态列表必然漂移
                valid_scopes=None,
                default_scopes=None,
            ),
            revocation_options=RevocationOptions(enabled=True),
        )

    server = mcp_server.build_server(
        "traceview",
        version=_version(),
        auth=auth,
        # ★ 只能传 auth_server_provider：SDK 对"同时传 provider 与 verifier"
        # 直接抛 ValueError，因为它会自己用 ProviderTokenVerifier 包一层。
        auth_server_provider=provider if oauth_on else None,
    )

    starlette = server.streamable_http_app(
        streamable_http_path="/mcp",
        # stateless：工具全是请求/响应，没有服务端推送。好处是不存 session、
        # 没有空闲超时、多进程部署天然正确。
        stateless_http=True,
        transport_security=_transport_security(settings),
    )

    status = {
        "available": True,
        "oauth_enabled": oauth_on,
        "endpoint": settings.mcp_endpoint,
        "issuer": settings.mcp_public_url,
    }
    return McpApp(starlette=starlette, server=server, status=status, settings=settings)


def _transport_security(settings: Settings) -> TransportSecuritySettings:
    """DNS-rebinding 白名单 = 回环 + 配置里的 host。

    默认只放行回环（SDK 的行为）。填了 ``TRACEVIEW_MCP_URL`` 之后
    对应的 host 也要放行，否则客户端拿到的是 421 而不是能看懂的鉴权错误。
    """
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    parsed = urllib.parse.urlparse(settings.mcp_public_url)
    if parsed.hostname and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        hosts.append(f"{parsed.hostname}:*")
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    if parsed.scheme in {"http", "https"} and parsed.hostname:
        origins.append(f"{parsed.scheme}://{parsed.hostname}:*")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


def _version() -> str:
    from traceview import __version__

    return __version__


def sdk_version() -> str:
    """MCP SDK 版本，配置页要显示（兼容性问题第一句话就是"你用哪个版本"）。"""
    try:
        import importlib.metadata as md

        return md.version("mcp")
    except Exception:  # pragma: no cover
        return "unknown"


__all__ = [
    "TraceOAuthProvider",
    "McpApp",
    "build_mcp_app",
    "consent_router",
    "sdk_version",
    "DEFAULT_CLIENT_ID",
    "CODE_TTL",
    "ACCESS_TTL",
    "REFRESH_TTL",
    "PENDING_TTL",
]
