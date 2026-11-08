"""调用埋点 —— 一次 MCP 工具调用 → 一条 ``mcp_calls`` 记录。

## 采集点在哪

参考实现（``actionview-mcp-feature-3.0``）在 ``registry.py`` 里用
``mcp.tool()(track_tool_call(func))`` 统一包裹，工具作者零改动。FastMCP 没有
可 override 的 ``call_tool``，装饰器是它唯一的统一入口。

本项目相反：``MCPServer`` 有 ``call_tool``，我们在 ``TieredMCP`` 里 override 了它
（档位门禁就在那儿）。所以**那个 override 就是等价的统一包裹点**——一处包裹、
全部工具生效、``_SPECS`` 零改动。而且它能捕获装饰器捕获不到的两类失败：

- **档位拒绝**：发生在进工具函数之前，装饰器根本看不到；
- **SDK 的参数校验失败**：发生在 ``super().call_tool()`` 内部。

这两类恰恰是最该被看见的——客户端反复撞同一堵墙，页面上必须留下痕迹。

## 为什么是 contextmanager 而不是装饰器

工具实现是**同步**的、跑在 ``anyio.to_thread`` 的 worker 线程里。装饰器包同步
函数没什么问题，但我们需要在**异常发生前**就拿到 handle（为的是显式标记
``denied`` 这类"不是异常类型能表达"的失败）。contextmanager 天然提供了这个
中间态，装饰器要绕一圈。

## 参数摘要的边界

参考实现用 ``_safe_params``：敏感键打码、长值截断 500 字、排除 ``ctx``。
原则照搬，规则按本项目的参数集重写（见 ``_summarize``）。三条硬规则：

1. ``url`` 只留 ``scheme://host/path`` —— query 里常带 token，不能落库；
2. ``path`` 只留 basename —— 完整路径会暴露服务器目录结构；
3. 键名命中 ``token|secret|password|cookie|session|authorization`` 一律 ``***``。
"""
from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urlsplit

from traceview.store import call_stats

log = logging.getLogger(__name__)

#: 摘要里保留原值的键。这些是**分析维度**（哪一步、哪个模式、翻到第几页），
#: 不含用户数据，留着才能回答"这个工具是被人用的还是被脚本刷的"。
_KEEP_SCALARS = frozenset({
    "trace_id", "seq_no", "phase", "mode", "limit", "body_limit",
    "api_only", "only_errors", "include_noise", "inline", "resource_type",
    "include_children", "include_views",
})
#: 保留但必须截断的键。``action_key`` 是 ``call@85`` 这种，本身无害；
#: ``q`` 是用户输入的搜索词，可能带敏感内容，只留前 64 字。
_TRUNCATE = {"action_key": 64, "q": 64, "frame_id": 64, "original_name": 64}
#: 键名命中这些词就整段打码（不看值——值是 token 才需要打码，但键名
#: 已经足够说明意图，而误打码的代价远小于泄漏）。
_SENSITIVE = ("token", "secret", "password", "passwd", "cookie", "session", "authorization", "api_key", "apikey")

_SUMMARY_MAX = 500
_ERROR_MAX = 200


def _summarize(arguments: dict[str, Any]) -> str:
    """入参 → 脱敏摘要（JSON 字符串，≤500 字）。

    不在白名单里的键**不记值**，只记「存在 + 类型 + 长度」。理由：入参值属于
    用户数据，落库没有分析价值，而"有没有传这个参数"是有价值的。
    """
    if not arguments:
        return ""
    out: dict[str, Any] = {}
    for key, value in arguments.items():
        low = key.lower()
        if any(word in low for word in _SENSITIVE):
            out[key] = "***"
            continue
        if key in _KEEP_SCALARS:
            if isinstance(value, (int, float, bool)) or value is None:
                out[key] = value
            else:
                out[key] = str(value)[:64]
            continue
        if key in _TRUNCATE:
            out[key] = str(value)[: _TRUNCATE[key]]
            continue
        if key == "url":
            # 只留 scheme://host/path：query 里常带 token / 签名
            try:
                parts = urlsplit(str(value))
                out[key] = f"{parts.scheme}://{parts.netloc}{parts.path}"[:200]
            except ValueError:
                out[key] = "(unparsable url)"
            continue
        if key == "path":
            # 只留 basename：完整路径会暴露服务器目录结构
            raw = str(value).replace("\\", "/")
            out[key] = raw.rsplit("/", 1)[-1][:120]
            continue
        size = len(str(value))
        out[key] = f"<{type(value).__name__} {size}B>"

    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    return text[:_SUMMARY_MAX]


def _args_bytes(arguments: dict[str, Any]) -> int:
    """入参序列化后的字节数。量级小（几个键），这点开销可忽略。"""
    if not arguments:
        return 0
    try:
        return len(json.dumps(arguments, ensure_ascii=False, default=str).encode())
    except (TypeError, ValueError):
        return 0


def _identity_snapshot() -> dict[str, str]:
    """快照当前请求的身份。**必须在 submit 之前调用**。

    ★ 后台写入线程没有请求 contextvar：``get_access_token()`` 在那里取不到，
    只有调用线程里有。所以身份在**进入** contextmanager 时就固定下来。

    惰性 import + try：``/mcp/ai`` 要在没装 MCP SDK 的机器上照常可用，
    而 ``server.py`` 顶层 import 了 ``mcp``。
    """
    try:
        from traceview.api.mcp import server as mcp_server

        info = mcp_server.current_identity()
        scopes = info.get("scopes") or []
        client_id = info.get("client_id") or ""
        return {
            "identity": str(info.get("kind") or "anonymous"),
            "client_id": str(client_id),
            # 没有账号系统，session_id 只能是客户端标识的短哈希。
            # 不伪造一个"用户名"出来。
            "session_id": str(abs(hash(client_id)) % (10**16)).zfill(16) if client_id else "",
            "scopes": " ".join(scopes),
        }
    except Exception:  # noqa: BLE001 - 采集失败绝不影响调用
        return {"identity": "anonymous", "client_id": "", "session_id": "", "scopes": ""}


def _classify(exc: BaseException) -> str:
    """异常 → 粗分类。

    ★ 这是**粗**分类，原始消息才是一等依据（``error_message`` 字段）。
    分类只用于分组统计，不用于判断"这是什么错"。

    ``HTTPException`` 特意往下挖一层 ``detail.error``：``_bad()`` 已经给出了
    ``bad_arguments`` 这种精确语义，笼统记成 ``http_error`` 会让统计里
    "参数写错"和"真的 500 了"混成一类。
    """
    name = type(exc).__name__
    if name == "ToolError":
        text = str(exc)
        if text.startswith("404:"):
            return "not_found"
        if text.startswith("422:"):
            return "bad_arguments"
        return "tool_error"
    if name == "HTTPException":
        detail = getattr(exc, "detail", None)
        if isinstance(detail, dict):
            kind = detail.get("error")
            if isinstance(kind, str) and kind:
                return kind
        return "http_error"
    return {
        "NotFound": "not_found",
        "ParseError": "bad_arguments",
        "ToolExecutionError": "tool_error",
        "UnexpectedToolError": "tool_error",
        "ValidationError": "bad_arguments",
    }.get(name, name)


class Handle:
    """一次调用的可变句柄。``fail()`` 显式标记失败。"""

    __slots__ = ("_error_type", "_message")

    def __init__(self) -> None:
        self._error_type = ""
        self._message = ""

    def fail(self, error_type: str, message: str = "") -> None:
        """显式标记这次调用失败（用于异常类型表达不了的场景，如档位拒绝）。"""
        self._error_type = error_type
        self._message = message

    @property
    def error_type(self) -> str:
        return self._error_type


@contextmanager
def track_call(source: str, tool_name: str, arguments: dict[str, Any] | None = None) -> Iterator[Handle]:
    """记录一次工具调用。进入时快照身份，退出时写一行。

    **永不因为采集而改变调用的结果**：内部所有异常都被吞掉并记 warning，
    ``yield`` 出来的异常原样 ``raise``。

    ``source``：``mcp``（真 MCP 协议）或 ``http``（``/mcp/ai`` 调试面）。
    """
    arguments = arguments or {}
    handle = Handle()
    started_at = time.time()
    t0 = time.perf_counter()
    ident = _identity_snapshot()
    summary = _summarize(arguments)
    nbytes = _args_bytes(arguments)
    trace_id = arguments.get("trace_id")
    if not isinstance(trace_id, int):
        try:
            trace_id = int(trace_id)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            trace_id = None

    error_type = ""
    message = ""
    try:
        yield handle
        error_type = handle.error_type
        message = handle._message  # noqa: SLF001 - 同模块
    except BaseException as exc:
        # 未显式标记的失败 → 按异常类型分类
        error_type = handle.error_type or _classify(exc)
        message = handle._message or str(exc)  # noqa: SLF001
        raise
    finally:
        try:
            duration_ms = (time.perf_counter() - t0) * 1000
            call_stats.submit({
                "source": source,
                "tool_name": tool_name,
                "started_at": started_at,
                "duration_ms": round(duration_ms, 3),
                "result": "error" if error_type else "success",
                "error_type": error_type,
                "error_message": (message or "")[:_ERROR_MAX],
                "identity": ident["identity"],
                "client_id": ident["client_id"],
                "session_id": ident["session_id"],
                "scopes": ident["scopes"],
                "trace_id": trace_id,
                "args_bytes": nbytes,
                "args_summary": summary,
            })
        except Exception as exc:  # noqa: BLE001 - 采集绝不影响调用
            log.warning("mcp_calls 记录失败：%s", exc)


__all__ = ["track_call", "Handle"]
