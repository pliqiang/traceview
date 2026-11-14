"""FastAPI 组装 —— 全项目唯一的应用入口。

刻意保持极薄：这里只做"把 router 挂上去 + 把异常映射成 HTTP 码 + 挂 MCP 子应用"。
没有中间件栈、没有 DI 容器、没有生命周期管理器。

★ MCP 是可选的：缺 SDK 或 config 不合法时**服务照常启动**，
``/api/mcp/config`` 如实报 ``available:false`` + 原因。把可选功能做成硬依赖，
会让"trace 解析"因为"OAuth 配置写错了"而不可用——这是最不该发生的耦合。
"""
from __future__ import annotations

from contextlib import asynccontextmanager, nullcontext

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from traceview import __version__
from traceview.api import (
    routes_ai,
    routes_archives,
    routes_extension,
    routes_import,
    routes_mcp,
    routes_mcp_config,
    routes_pages,
    routes_read,
)
from traceview.api.mcp import oauth as mcp_oauth
from traceview.api.services_ai_contract import AIError
from traceview.api.services_import import ImportRejected, TooLarge
from traceview.model import AlreadyImporting, NotFound, ParseError
from traceview.settings import get_settings
from traceview.store import cache, call_stats, db, index_db, mcp_registry


def _build_mcp():
    """构建 MCP 子应用，返回 ``(app|None, error_message)``。"""

    def _missing(reason: str):
        from traceview.api import routes_mcp_config as cfg

        cfg.attach(None, reason)
        return None, reason

    try:
        settings = get_settings()
    except Exception as exc:  # pragma: no cover
        return _missing(f"读取配置失败：{exc}")

    try:
        import mcp  # noqa: F401  # 先探测 SDK 是否存在，好给出可读原因
    except ImportError:
        return _missing("未安装 MCP SDK（需要 mcp>=2.1,<3）")

    app = mcp_oauth.build_mcp_app(settings)
    if app is None:
        return _missing(
            "MCP 子应用构建失败。常见原因：TRACEVIEW_MCP_URL 必须是 https 或回环地址"
            "（OAuth issuer 的强制要求），详细堆栈见服务日志。"
        )

    routes_mcp_config.attach(app)
    return app, ""


def create_app() -> FastAPI:
    mcp_app, mcp_error = _build_mcp()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        db.init_schema()
        # 默认身份：没有就生成一个并落库，让"开箱即用"成立。
        # 为什么在启动时而不是首次访问时生成：首次访问可能是别人，
        # 让它顺手把凭据创建出来、又立刻返回给未鉴权的调用方，很怪。
        # 环境变量优先（见 get_default_token 的说明：env 赢，且不覆盖库里的值）。
        mcp_registry.ensure_default_token(preferred=get_settings().mcp_default_token)
        # 调用台账的写入线程。★ 必须在 init_schema() 之后：它一启动就可能
        # 开始写 mcp_calls，表不存在会一直报错。
        call_stats.start()
        # MCP 的 session_manager 必须包住整个生命周期，否则每个 /mcp 请求
        # 都会报 "Task group is not initialized"（只在使用时才暴露的错误）。
        async with (mcp_app.lifespan() if mcp_app is not None else nullcontext()):
            yield
        # 先停采集线程并 flush 队列，再关数据库连接：反过来会丢掉最后几条。
        try:
            call_stats.shutdown()
        except Exception:  # pragma: no cover - 退出路径，不该影响关闭
            pass
        db.close()
        cache.clear()

    app = FastAPI(
        title="traceview",
        version=__version__,
        description="Playwright trace 解析 + AI 定位视图",
        lifespan=_lifespan,
    )
    app.include_router(routes_import.router)
    app.include_router(routes_read.router)
    app.include_router(routes_read.resource_router)
    app.include_router(routes_archives.router)
    # ★ pages 必须在 archives 之后注册：archives 里有 ``/api/pages/tree``
    #   （旧的 URL 目录树端点），pages 里也有同路径的新实现。先注册的那个
    #   生效 —— 而这里两者其实是同一个函数（routes_archives 直接调
    #   services_materialize.page_tree()），所以顺序不改变行为，但保持
    #   "archives 先、pages 后"能让前者作为兜底存在。
    app.include_router(routes_pages.router)
    app.include_router(routes_extension.router)
    # ★ /api/ai/* 放在既有 router 之后、oauth 之前：四件事的注册顺序无关
    #   匹配（路径各不相同），但把它放在「业务 router 全部就位之后」能保证
    #   `/api/ai/config` 不会被别的 prefix 抢走；oauth 的 consent 路由是
    #   最后一块「人的界面」，AI 属于业务面，排在它前面。
    app.include_router(routes_ai.router)
    app.include_router(routes_mcp.router)
    app.include_router(routes_mcp_config.router)
    app.include_router(mcp_oauth.consent_router(get_settings()))

    # ------------------------------------------------------------------
    # AI 总开关（§11.3 / T5-13）
    # ------------------------------------------------------------------
    # ★ 用中间件而不是端点内判断：中间件跑在路由与 body 校验**之前**，所以
    #   AI 关闭时**非法 body 也拿到 503**。放在端点里做时 FastAPI 会先校验
    #   body，非法请求变成 422 —— 前端会去改参数，而真相是"这台机器没有 AI"。
    app.middleware("http")(routes_ai.ai_disabled_middleware)

    # ------------------------------------------------------------------
    # 异常映射
    # ------------------------------------------------------------------

    @app.exception_handler(NotFound)
    async def _not_found(_req: Request, exc: NotFound):
        return JSONResponse(status_code=404, content={"error": "not_found", "detail": str(exc)})

    @app.exception_handler(AlreadyImporting)
    async def _conflict(_req: Request, exc: AlreadyImporting):
        return JSONResponse(status_code=409, content={"error": "already_importing", "detail": str(exc)})

    @app.exception_handler(TooLarge)
    async def _too_large(_req: Request, exc: TooLarge):
        # 413 而不是 422：客户端据此知道"改小再传"有效，而 422 会被当成格式错
        return JSONResponse(status_code=413, content={"error": "too_large", "detail": str(exc)})

    @app.exception_handler(ImportRejected)
    async def _rejected(_req: Request, exc: ImportRejected):
        return JSONResponse(status_code=422, content={"error": "import_rejected", "detail": str(exc)})

    @app.exception_handler(ParseError)
    async def _bad_zip(_req: Request, exc: ParseError):
        return JSONResponse(status_code=422, content={"error": "parse_error", "detail": str(exc)})

    #: AI 的业务错误统一**展平**成 ``{"error", "detail"}``（§11.3 末句）。
    #: 不走 ``HTTPException``：那会被 FastAPI 包成 ``{"detail": ...}``，
    #: 前端拿不到机器码，只能按文本猜分支。
    #: ★ ``add_exception_handler`` 的签名要求 ``Callable[[Request, Exception], ...]``，
    #:   而 handler 收窄成 ``AIError`` —— 这是 Starlette 类型的经典窄化问题。
    #:   ``type: ignore`` 比把 handler 签名放宽成 ``Exception`` 更好：放宽之后
    #:   函数体里就得自己判类型，等于把类型安全换成注解好看。
    app.add_exception_handler(AIError, routes_ai.ai_error_handler)  # type: ignore[arg-type]

    @app.get("/api/health")
    def health():
        """健康检查。``mcp`` 字段如实报告子应用状态（不可用不是"不健康"）。

        整体 ``ok`` 只看 trace 侧能不能用：MCP 是附加能力，
        它挂了不该让监控把整个服务判死。
        """
        try:
            db.init_schema()
            n = index_db.list_traces(page=1, page_size=1)["total"]
            db_ok = True
        except Exception as e:  # pragma: no cover - 运行期诊断
            return {"ok": False, "db": False, "error": str(e)}

        default = mcp_registry.get_default_token(preferred=get_settings().mcp_default_token)
        return {
            "ok": True,
            "db": db_ok,
            "version": __version__,
            "trace_count": n,
            "cache": cache.stats(),
            "mcp": {
                "available": mcp_app is not None,
                "reason": mcp_error,
                "endpoint": get_settings().mcp_endpoint,
                "oauth_enabled": get_settings().mcp_oauth_enabled,
                "default_identity": bool(default),
                "sdk_version": mcp_oauth.sdk_version(),
                # 采集侧的健康度：dropped > 0 说明统计在丢数据，页面会显示。
                "stats": {
                    "written": call_stats.written_total(),
                    "dropped": call_stats.dropped_total(),
                },
            },
        }

    # ★ 必须最后挂：Mount 会吞掉所有未匹配路径。
    # 放在 include_router 之前，/api/* 就全 404 了（实测过）。
    if mcp_app is not None:
        app.mount("/", mcp_app.starlette)

    return app


app = create_app()

__all__ = ["app", "create_app"]
