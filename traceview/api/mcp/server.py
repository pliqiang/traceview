"""真 MCP 协议门面：把 ``_SPECS`` 注册成 MCP 工具，并在两处按档位门禁。

★ **不写第二份工具定义**。``routes_mcp._SPECS`` 已经是工具的唯一定义
（名称/标题/描述/JSON Schema/实现函数）。这里做的是把它"翻译"成 MCP SDK
要的形态：SDK 要求工具函数有**真实签名**（它靠 `inspect` + Pydantic 生成
入参模型并校验），而 ``_SPECS`` 里只有 JSON Schema。

所以有个小桥：``_signature_from_schema()`` 把 Schema 反推成 `inspect.Signature`
（用 `Annotated[T, Field(description=…)]`）。实测这条路能保真往返：
integer/string/boolean/enum/default/description 都还原，enum 仍是强约束，
必填项缺失仍报错。

★ 为什么门禁要写两处（``list_tools`` 和 ``call_tool``）：
只拦 ``list_tools`` 会留一个洞 —— 客户端在授权前就缓存了工具列表、
或干脆手工构造 ``tools/call``，照样能调通。列表只是"告知"，调用才是"放行"。
"""
from __future__ import annotations

import base64
import functools
import inspect
import json
from typing import Annotated, Any, Literal

from pydantic import Field

from fastapi import HTTPException
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import TextContent

from traceview.api.mcp import telemetry, tiers
from traceview.model import NotFound, ParseError
from traceview.store import mcp_registry

#: JSON Schema 的 ``type`` → Python 注解。缺省 ``string``：MCP 参数里
#: 未声明类型的实际情况就是字符串，兜底成 str 比猜一个更安全。
_TYPES: dict[str, Any] = {
    "integer": int,
    "number": float,
    "boolean": bool,
    "string": str,
}


def _annotation(prop: dict) -> Any:
    """一个属性 → 一个类型注解（带 description）。枚举用 Literal，校验才生效。

    ★ ``array`` / ``object`` 必须有分支，不能落到 ``_TYPES.get(..., str)`` 的
      缺省上。否则 ``{"type":"array"}`` 会拿到 ``str`` 注解，SDK 于是按字符串
      校验入参 —— 声明里写着 array，实际传 list 被拒、传 JSON 字符串又被
      业务层拒（``_annotate_element`` 要的是真 list）。这是 ``annotate_element``
      批量形态在 ``/mcp`` 面上**两条路都死**的根因，见 ``docs/ai-locator-plan.md``
      §11.1。

    这里刻意**不动** :func:`_signature_from_schema` 的主体：给全部嵌套 object
    建 Pydantic 模型等于重做 SDK 的活，且会动到其余 11 个工具。数组元素只按
    ``items.type`` 分两档（object → ``list[dict]``，其余 → ``list``），
    够表达本工具面现有的全部 array 声明。
    """
    if "enum" in prop:
        base: Any = Literal[tuple(prop["enum"])]
    elif prop.get("type") == "array":
        item_type = (prop.get("items") or {}).get("type")
        base = list[dict] if item_type == "object" else list
    elif prop.get("type") == "object":
        base = dict
    else:
        base = _TYPES.get(prop.get("type") or "string", str)
    desc = prop.get("description")
    return Annotated[base, Field(description=desc)] if desc else base


def _signature_from_schema(schema: dict) -> inspect.Signature:
    """JSON Schema → ``inspect.Signature``。

    全部声明成 KEYWORD_ONLY：MCP 传参永远是具名对象，位置参数毫无意义，
    而 keyword-only 让"多传一个未声明的键"变成明确的 TypeError。
    """
    required = set(schema.get("required") or [])
    params: list[inspect.Parameter] = []
    for name, prop in (schema.get("properties") or {}).items():
        ann = _annotation(prop)
        if name in required:
            params.append(
                inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=ann)
            )
            continue
        default = prop.get("default")
        if default is None and prop.get("type", "string") == "string" and "enum" not in prop:
            # 可选字符串缺省给 "" 而不是 None：调用方（_opt_str）本来就按
            # "空串 = 不传"处理，这里保持同一套语义，少一层 None 判断。
            default = ""
        params.append(
            inspect.Parameter(
                name, inspect.Parameter.KEYWORD_ONLY, annotation=ann, default=default
            )
        )
    return inspect.Signature(params)


def _make_tool_fn(spec: dict):
    """把 ``_SPECS`` 的一项变成 SDK 能注册的函数。

    ``functools.wraps`` 不适用（原始实现是 ``fn(args: dict)``，签名完全不同），
    所以手工设 ``__name__``/``__doc__``/``__signature__`` 三样——SDK 只读这三样。

    ★ **图片桥**：工具返回体里带 ``{"image": {"data": <base64>, "mime": ...}}``
      时，这里把它拆成"去掉 data 的 JSON 文本 + 真正的 ``ImageContent``"。

      为什么要拆：MCP 的图片不是"JSON 里的一个字段"，而是独立的 content block。
      把 base64 塞在 JSON 里让模型读，等于让它读几万个小写字母 —— 又贵又没用。
      SDK 的 ``_convert_to_content`` 认 ``Image`` 对象，所以这里用 ``Image(data=…)``。

      为什么不拆掉 HTTP 那一面：``/mcp/ai`` 是给 curl/脚本用的，它只会解析
      JSON，所以那边保留 base64。**一份契约两种渲染**，不是两套数据。
    """
    inner = spec["fn"]
    schema = spec["inputSchema"]

    def bridged(**kwargs: Any) -> Any:
        try:
            result = inner(kwargs)
        except HTTPException as exc:
            # HTTP 状态码对 MCP 客户端没有意义（它看 isError），但错误语义有意义。
            # 把 404/422 翻成一句话，别让 AI 看到 "HTTPException(422)" 这种实现细节。
            detail = exc.detail
            if isinstance(detail, dict):
                message = detail.get("detail") or detail.get("error") or str(detail)
                if detail.get("argument"):
                    message = f"{message}（参数 {detail['argument']}，期望 {detail.get('expect', '')}）"
            else:
                message = str(detail)
            raise ToolError(f"{exc.status_code}: {message}") from None
        except NotFound as exc:
            # ★ ``_SPECS`` 里的实现直接抛的是 ``NotFound``（不是 HTTPException）：
            # 那是 model 层的语义异常，由 FastAPI 的 handler 转 404。MCP 这一侧
            # 没有那个 handler，不显式翻就会变成 ``UnexpectedToolError`` ——
            # 客户端只看到 "Error executing tool"，真正的原因（trace 不存在）丢了。
            raise ToolError(f"404: {exc}") from None
        except ParseError as exc:
            raise ToolError(f"422: {exc}") from None
        return _unwrap_image(result)

    bridged.__name__ = spec["name"]
    bridged.__doc__ = spec["description"]
    bridged.__signature__ = _signature_from_schema(schema)  # type: ignore[attr-defined]
    return bridged


def _unwrap_image(result: Any) -> Any:
    """结果里的 ``image`` 字段 → 真正的 MCP 图片内容。

    没有 ``image`` 就原样返回（绝大多数工具）。有的话返回
    ``[TextContent(文本), ImageContent(图)]`` —— 顺序是刻意的：先文字（含 url、
    尺寸、"这张图缺了几张资源"），后图。反过来的话模型先看图、再看解释，
    容易把"图是破的"归因成截图失败。
    """
    if not isinstance(result, dict) or "image" not in result:
        return result

    image = result.get("image") or {}
    data = image.get("data")
    if not isinstance(data, str) or not data:
        # 声明了 image 却没有数据 → 当作普通结果返回，不假装有图
        return {k: v for k, v in result.items() if k != "image"}

    from mcp.server.mcpserver.utilities.types import Image

    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        return {**{k: v for k, v in result.items() if k != "image"}, "image_error": "invalid_base64"}

    text = {k: v for k, v in result.items() if k != "image"}
    text["image_bytes"] = len(raw)
    return [
        TextContent(type="text", text=json.dumps(text, ensure_ascii=False, indent=2)),
        Image(data=raw, format=(image.get("mime") or "image/png").split("/")[-1]),
    ]


# ---------------------------------------------------------------------------
# 当前请求的身份
# ---------------------------------------------------------------------------


def current_scopes() -> set[str]:
    """本次请求的 scope 集合。

    三种来源，优先级从高到低：

    1. SDK 的 ``get_access_token()`` —— 走 OAuth 或默认 token 的 Bearer；
    2. 都没有（未启用 OAuth 的直连）→ **最高档的全部 scope**。

    第 2 条不是"放松"，是配置的直白表达：``mcp_oauth_enabled=false`` 的语义
    就是"本机不加闸门"。此时假装有闸门只会让人困惑。
    """
    token = get_access_token()
    if token is not None and token.scopes:
        return set(token.scopes)
    return {t["scope"] for t in mcp_registry.enabled_tiers()}


def current_identity() -> dict:
    """给工具/诊断用的身份摘要（不返回 token 原文）。"""
    token = get_access_token()
    if token is None:
        return {"kind": "anonymous", "client_id": None, "scopes": sorted(current_scopes())}
    return {
        "kind": "default" if token.client_id == "default" else "oauth",
        "client_id": token.client_id,
        "scopes": sorted(token.scopes),
    }


# ---------------------------------------------------------------------------
# 门面
# ---------------------------------------------------------------------------


class TieredMCP(MCPServer):
    """按 token 的 scope 过滤工具列表，并拒绝越档调用。

    两个 override 就是全部定制——没有中间件栈、没有钩子注册，
    因为"哪些工具对谁可见"这个判断只需要读一次数据库。

    ★ ``call_tool`` 同时是**调用埋点的唯一采集点**（对应参考实现里
    ``registry.py`` 用 ``track_tool_call`` 统一包裹全部工具的做法）。
    在这里采集而不是逐个包工具函数的理由：档位拒绝与 SDK 参数校验失败都
    发生在进入工具函数之前，包装工具函数根本看不见——而这两类失败恰恰是
    最该被统计的（客户端反复撞同一堵墙）。
    """

    async def list_tools(self):  # type: ignore[override]
        tools = await super().list_tools()
        allowed = set(tiers.tools_for_scopes(current_scopes()))
        return [t for t in tools if t.name in allowed]

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None):  # type: ignore[override]
        with telemetry.track_call("mcp", name, arguments) as record:
            scopes = current_scopes()
            if not tiers.allows(name, scopes):
                message = tiers.deny_message(name, scopes)
                # 拒绝也要留痕：它不是异常类型能表达的失败，必须显式标记。
                record.fail("denied", message)
                # 抛 ToolError → JSON-RPC result.isError=true（HTTP 仍是 200）。
                # 不改成 HTTP 403：MCP 客户端看 isError，改状态码会被当成传输故障去重试。
                raise ToolError(message)
            return await super().call_tool(name, arguments, context)


def build_server(name: str = "traceview", version: str = "0.1.0", **kwargs: Any) -> TieredMCP:
    """建一个注册了全部 ``_SPECS`` 工具的 ``TieredMCP``。

    门禁不在这里做：注册是"全量注册"，可见性由 ``list_tools`` 决定。
    先注册后过滤的好处是——档位改动不需要重建 server 实例。
    """
    server = TieredMCP(name, version=version, **kwargs)
    for spec in tiers.tool_specs():
        server.add_tool(
            _make_tool_fn(spec),
            name=spec["name"],
            title=spec["title"],
            description=spec["description"],
        )
    return server


__all__ = [
    "TieredMCP",
    "build_server",
    "current_scopes",
    "current_identity",
    "_signature_from_schema",
    "_make_tool_fn",
]
