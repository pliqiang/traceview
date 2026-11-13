"""我们自己调模型用的 provider（``api/services_ai_provider.py``，§8）。

★ 与 MCP 工具面**完全无关**（D1）：MCP 是「别人的 AI 来调我们」，
  provider 是「我们的服务去调模型」。所以这里不进 ``_SPECS``、
  不进 ``mcp_tool_tiers``，也不复用 MCP 的 ``_signature_from_schema``
  反推桥（那层桥连 array 分支都没有，见 §11.1）。

结构照 V2 ``ai_provider.py``（``_api_url`` / ``ChatUsage`` / 两协议），
但**实现重写**：V2 带 project/plugin 语义、暴露工具循环；这里按 D5
「一次调用、一次回灌」只暴露 :meth:`Provider.chat` 一个方法，
多轮由 ``services_ai.analyze_step`` 自己控制（最多 3 轮）。

错误必须脱敏（§8.3）：key 永远不进日志、不进 proposal、不进 error message。
HTTP 响应体可能把 key 回显（有些中转会这么做），所以 :func:`redact`
对「构造请求时用过的那个 key」做定点擦除，而不是猜一串正则。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

#: 两协议的默认 base（§8.4 的 ``base_url=''`` 时用）。
#: 注意都以 ``/v1`` 结尾 —— :func:`_api_url` 会据此避免重复拼。
DEFAULT_BASES: dict[str, str] = {
    "chatgpt": "https://api.openai.com/v1",
    "claude": "https://api.anthropic.com/v1",
}

#: ``error_kind`` 的五种取值（§8.3）。写成常量而不是裸字符串，
#: 让 ``analyze_step`` 到 HTTP 状态码的映射有唯一依据。
ERROR_KINDS = frozenset({"auth", "rate", "upstream", "schema", "network"})

#: 各类错误给用户的话（§8.3 表格右列）。**不含 key、不含堆栈**。
ERROR_MESSAGES: dict[str, str] = {
    "auth": "检查 API key 是否有效、是否过期",
    "rate": "稍后重试或检查账户额度",
    "upstream": "上游不可用，稍后重试",
    "schema": "模型没按格式返回；已附原始错误",
    "network": "检查 base_url 与网络",
    # ★ 与 upstream 分开：这是**我们的请求**不被接受，重试不会成功，
    #   要用户改配置（base_url / model / 中转是否支持 response_format）。
    "bad_request": "请求被拒绝（检查 base_url、model 名、以及该中转是否支持 "
                   "response_format / tools）；重试不会成功",
}

#: ``propose_locator`` 是 provider 侧 tool-use schema 的函数名（§16.2）。
#: 它**不是** MCP 工具，不进 ``_SPECS``。两家协议都用它当强制 JSON 的把手。
TOOL_NAME = "propose_locator"


@dataclass
class ChatUsage:
    """一次调用的 token 用量。

    两家协议字段名不同：Anthropic ``input_tokens``/``output_tokens``、
    OpenAI ``prompt_tokens``/``completion_tokens``。拆开记而不是只记 total，
    因为输入/输出单价不同（§8.1）。provider 返回 usage 时原样落库（§7.7）。
    """

    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


@dataclass
class ChatResult:
    """``Provider.chat`` 的唯一返回类型（§8.1）。

    ``content`` 是**解析后的 dict（schema 校验前）**：可能形状不对，
    那由 ``analyze_step`` 的 pydantic 模型去判；provider 只负责
    "把 JSON 抠出来并解析"，不代替业务层校验。

    ``raw`` 是原始文本，用于回灌与诊断（已脱敏）。``error=None`` = 成功。
    """

    content: dict | None = None
    raw: str = ""
    usage: ChatUsage = field(default_factory=ChatUsage)
    error: str | None = None
    error_kind: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.content is not None


class Provider(Protocol):
    """只暴露 ``chat()``，不暴露工具循环（D5）。

    ``user`` 放宽为 ``str | list``：纯文本是 ``str``；附图时是 §7.6 的
    content 数组（文字在前、图在后）。两种协议都接受这两种形态，
    老调用方传字符串的行为完全不变。
    """

    def chat(
        self, *, system: str, user: str | list, schema: dict, timeout: float
    ) -> ChatResult: ...


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def to_strict_schema(node: Any) -> Any:
    """递归把 JSON Schema 改写成 OpenAI strict 模式可接受的形状。

    两条硬性前置（不满足就 400 ``Invalid schema for response_format``）：

    1. **每个 object 都必须有 ``additionalProperties: false``**；
    2. **``required`` 必须覆盖该 object 的全部 ``properties``** ——
       可选字段不能省，只能把类型放宽成 ``[T, "null"]``。

    ★ 为什么必须做这一步：``Proposal.model_json_schema()`` 生成的
      ``required`` 只有 ``["kind", "why"]``（其余 5 个字段有默认值），
      ``additionalProperties`` 干脆不出现。原样透传给 ``strict: true``
      会让 ``protocol=chatgpt`` 的**每一次**调用都 400 —— 而单测全是 mock，
      看不出来。§5.2 的 pydantic 两层校验仍在，这里只负责"让请求被接受"。

    ★ ``$defs`` / ``$ref`` 保留：OpenAI 支持 ``$ref``，不必内联展开。
      ``default`` 一并去掉 —— strict 模式下它与 required 语义冲突，
      去掉后由模型决定，仍由 pydantic 决定最终合法性。
    """
    if isinstance(node, list):
        return [to_strict_schema(x) for x in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("properties", "$defs"):
            out[key] = {k: to_strict_schema(v) for k, v in (value or {}).items()}
        elif key == "items":
            out[key] = to_strict_schema(value)
        elif key == "default":
            continue          # strict 模式不要 default
        else:
            out[key] = value

    props = out.get("properties")
    if isinstance(props, dict) and props:
        out["additionalProperties"] = False
        # 只有**原本是可选的**字段才放宽成可 null；原本就 required 的
        # （kind / why）保持原类型 —— 给它们加 null 等于主动邀请模型
        # 输出 null，而 pydantic 那边会拒（触发一次无谓的回灌）。
        originally_required = set(node.get("required") or [])
        for name, sub in list(props.items()):
            if name in originally_required:
                continue
            if isinstance(sub, dict) and "anyOf" not in sub and "$ref" not in sub:
                t = sub.get("type")
                if isinstance(t, str) and t != "null":
                    props[name] = {**sub, "type": [t, "null"]}
                elif isinstance(t, list) and "null" not in t:
                    props[name] = {**sub, "type": [*t, "null"]}
        # strict 要求 required 覆盖全部 properties（排序只为输出稳定）
        out["required"] = sorted(props)
    return out

def _api_url(base: str, default_base: str, resource: str) -> str:
    """拼端点，避免重复的 ``/v1``（§8.2，照 V2 ``ai_provider._api_url``）。

    实测口径：``https://api.deepseek.com/v1`` + ``chat/completions``
    → ``https://api.deepseek.com/v1/chat/completions``（不再插一段 /v1）；
    ``https://api.deepseek.com`` → ``.../v1/chat/completions``。
    """
    root = (base or default_base).rstrip("/")
    resource = resource.lstrip("/")
    if root.endswith("/v1"):
        return f"{root}/{resource}"
    return f"{root}/v1/{resource}"


def _to_int(value: Any) -> int:
    """宽松转 int：usage 形态异常一律归 0，绝不因统计抛错。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def redact(text: str, secrets: list[str]) -> str:
    """脱敏：把用过的 key 从任意文本里定点擦掉（§8.3）。

    ★ 为什么是"定点擦除"而不是正则猜 ``sk-``：中转服务可能把请求头原样
      回显在错误体里，而 key 的形态由用户配置决定（不一定是 sk- 开头）。
      只有"这次构造请求时实际用过的那个值"是确定的。

      空串 / 过短的 secret 不参与擦除，否则会把正常文本清空。
    """
    out = str(text or "")
    for secret in secrets:
        if secret and len(secret) >= 8:
            out = out.replace(secret, "<redacted>")
    # 兜底：常见的 Bearer / sk- 形态，防"日志里带了一整段 Authorization"
    out = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]{16,}", r"\1<redacted>", out)
    out = re.sub(r"sk-[A-Za-z0-9._\-]{16,}", "sk-…<redacted>", out)
    return out


def _classify_status(status: int) -> str:
    """HTTP 状态码 → ``error_kind``（§8.3）。比文本正则硬。

    ★ 4xx 里的 400/404/413/422 **不是**"上游不可用"，而是**我们自己发错了
      请求**：400 常见于 schema 不被 strict 接受、模型名写错、中转不支持
      ``response_format``；404 是 ``base_url`` 路径错；413 是请求体过大。
      重试永远不会成功，而旧实现把它们全归 ``upstream``，文案说"上游不可用，
      稍后重试"，用户照着重试只是浪费钱，还掩盖了真正的原因。
      所以单列 ``bad_request``，文案指向"检查配置"。
    """
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate"
    if status >= 500:
        return "upstream"
    if status in (400, 404, 405, 406, 413, 415, 422):
        return "bad_request"
    return "upstream"


def _err(
    kind: str, detail: str, *, raw: str = "", secrets: list[str] | None = None,
    usage: ChatUsage | None = None,
) -> ChatResult:
    """构造一个失败结果：人可读的话 + 已脱敏的原始文本，不抛异常。"""
    secrets = secrets or []
    return ChatResult(
        content=None,
        raw=redact(raw, secrets),
        usage=usage or ChatUsage(),
        error=f"{ERROR_MESSAGES.get(kind, kind)}｜{redact(detail, secrets)}",
        error_kind=kind,
    )


def _parse_json_object(raw: str, secrets: list[str]) -> tuple[dict | None, str]:
    """把模型输出解析成 dict。失败返回 ``(None, 原因)``，不抛。

    ★ 只做"抠出 JSON 并解析"，**不校验形状** —— 那是 pydantic 的职责
      （§5.2）。模型偶尔会包一层 ```json 围栏或前后带解释文字，这里
      做最小的容错：找第一个 ``{`` 到最后一个 ``}``。
    """
    text = (raw or "").strip()
    if not text:
        return None, "模型返回空内容"
    # 去掉 markdown 代码围栏
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None, redact(f"模型输出里没有 JSON 对象：{text[:200]}", secrets)
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        return None, redact(f"JSON 解析失败：{exc}", secrets)
    if not isinstance(obj, dict):
        return None, "模型输出不是 JSON 对象"
    return obj, ""


# ---------------------------------------------------------------------------
# Claude（Anthropic Messages API）
# ---------------------------------------------------------------------------


class ClaudeProvider:
    """``/v1/messages`` + ``tools:[propose_locator]`` + 强制 tool_choice（§8.2）。"""

    def __init__(self, config: dict) -> None:
        self.api_key = str(config.get("api_key") or "")
        self.model = str(config.get("model") or "")
        _mt = _to_int(config.get("max_tokens"))
        self.max_tokens = _mt if _mt > 0 else 4096
        # ★ 0 是合法取值（确定性输出），不能用 ``or 0.2`` —— 那会把显式
        #   的 0 静默改成 0.2，输出不可复现。只对 None / 缺失用默认值。
        _t = config.get("temperature")
        self.temperature = float(_t) if _t is not None else 0.2
        self.base_url = str(config.get("base_url") or "")

    def _url(self) -> str:
        return _api_url(self.base_url, DEFAULT_BASES["claude"], "messages")

    def _headers(self) -> dict:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def _body(self, *, system: str, user: str | list, schema: dict) -> dict:
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "tools": [{
                "name": TOOL_NAME,
                "description": "提交一次定位提案（唯一允许的产出形式）",
                "input_schema": schema,
            }],
            "tool_choice": {"type": "tool", "name": TOOL_NAME},
        }

    @staticmethod
    def _extract(data: dict) -> str:
        """从 content[] 里取 tool_use.input（序列化成 JSON 文本）。"""
        for block in data.get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == TOOL_NAME:
                return json.dumps(block.get("input") or {}, ensure_ascii=False)
        # 没走 tool_use 时退回文本块，让 parse 阶段如实报 schema 错误
        return "".join(
            b.get("text") or "" for b in (data.get("content") or [])
            if b.get("type") == "text"
        )

    @staticmethod
    def _usage(data: dict, model: str) -> ChatUsage:
        u = data.get("usage") or {}
        return ChatUsage(
            input_tokens=_to_int(u.get("input_tokens")),
            output_tokens=_to_int(u.get("output_tokens")),
            model=str(data.get("model") or model),
        )

    def chat(
        self, *, system: str, user: str | list, schema: dict, timeout: float
    ) -> ChatResult:
        secrets = [self.api_key]
        body = self._body(system=system, user=user, schema=schema)
        try:
            resp = httpx.post(self._url(), json=body, headers=self._headers(),
                              timeout=timeout)
        # ★ 必须够宽：`httpx.InvalidURL` 的 MRO 是 InvalidURL -> Exception
        #   （不是 RequestError），而 key 含非 ASCII 时 headers 编码会抛
        #   UnicodeEncodeError。这两类曾直接逃出 chat()，绕过脱敏与错误分类，
        #   在 FastAPI 侧变成 500 + 堆栈（§9.1 要求一律映射成 network）。
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError, ValueError) as exc:
            return _err("network", f"{type(exc).__name__}: {exc}", secrets=secrets)

        if resp.status_code != 200:
            kind = _classify_status(resp.status_code)
            # 429 无条件就是 rate，别被响应体的措辞覆盖掉。
            # 只有"状态码没给出明确分类"时才看 quota / overloaded 关键字。
            # ★ 兜底也覆盖 bad_request：400 上回显 "quota exceeded" /
            #   "overloaded" 是常见形态，那是额度/容量问题而不是我们发错请求。
            if kind in ("upstream", "bad_request") and resp.status_code < 500:
                low = resp.text.lower()
                if "quota" in low:
                    kind = "rate"
                elif "overloaded" in low:
                    kind = "upstream"
            return _err(kind, f"HTTP {resp.status_code}", raw=resp.text,
                        secrets=secrets)
        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError):
            return _err("schema", "响应不是 JSON", raw=resp.text, secrets=secrets)

        usage = self._usage(data, self.model)
        raw = self._extract(data)
        content, reason = _parse_json_object(raw, secrets)
        if content is None:
            return _err("schema", reason, raw=raw, secrets=secrets, usage=usage)
        return ChatResult(content=content, raw=redact(raw, secrets), usage=usage)


# ---------------------------------------------------------------------------
# ChatGPT（OpenAI 兼容 Chat Completions）
# ---------------------------------------------------------------------------


class ChatGptProvider:
    """``/v1/chat/completions`` + ``response_format: json_schema``（§8.2）。"""

    def __init__(self, config: dict) -> None:
        self.api_key = str(config.get("api_key") or "")
        self.model = str(config.get("model") or "")
        _mt = _to_int(config.get("max_tokens"))
        self.max_tokens = _mt if _mt > 0 else 4096
        # ★ 0 是合法取值（确定性输出），不能用 ``or 0.2`` —— 那会把显式
        #   的 0 静默改成 0.2，输出不可复现。只对 None / 缺失用默认值。
        _t = config.get("temperature")
        self.temperature = float(_t) if _t is not None else 0.2
        self.base_url = str(config.get("base_url") or "")

    def _url(self) -> str:
        return _api_url(self.base_url, DEFAULT_BASES["chatgpt"], "chat/completions")

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
        }

    def _body(self, *, system: str, user: str | list, schema: dict) -> dict:
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": TOOL_NAME,
                    "strict": True,
                    # ★ 必须转成 strict 合规形状，否则 OpenAI 直接 400
                    #   ``Invalid schema for response_format``：
                    #   pydantic 生成的 schema 缺 ``additionalProperties:false``，
                    #   且 ``required`` 只含 kind/why（其余字段有默认值）。
                    #   见 ``to_strict_schema`` 的说明。
                    "schema": to_strict_schema(schema),
                },
            },
        }

    @staticmethod
    def _extract(data: dict) -> str:
        try:
            return str(data["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError):
            return ""

    @staticmethod
    def _usage(data: dict, model: str) -> ChatUsage:
        u = data.get("usage") or {}
        return ChatUsage(
            input_tokens=_to_int(u.get("prompt_tokens")),
            output_tokens=_to_int(u.get("completion_tokens")),
            model=str(data.get("model") or model),
        )

    def chat(
        self, *, system: str, user: str | list, schema: dict, timeout: float
    ) -> ChatResult:
        secrets = [self.api_key]
        body = self._body(system=system, user=user, schema=schema)
        try:
            resp = httpx.post(self._url(), json=body, headers=self._headers(),
                              timeout=timeout)
        # ★ 必须够宽：`httpx.InvalidURL` 的 MRO 是 InvalidURL -> Exception
        #   （不是 RequestError），而 key 含非 ASCII 时 headers 编码会抛
        #   UnicodeEncodeError。这两类曾直接逃出 chat()，绕过脱敏与错误分类，
        #   在 FastAPI 侧变成 500 + 堆栈（§9.1 要求一律映射成 network）。
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError, ValueError) as exc:
            return _err("network", f"{type(exc).__name__}: {exc}", secrets=secrets)

        if resp.status_code != 200:
            kind = _classify_status(resp.status_code)
            # 与 Claude 分支同一口径：429 无条件 rate；只有"状态码没给出
            # 明确分类"时才看 quota / overloaded 关键字。
            # ★ 兜底也覆盖 bad_request：400 上回显 "quota exceeded" /
            #   "overloaded" 是常见形态，那是额度/容量问题而不是我们发错请求。
            if kind in ("upstream", "bad_request") and resp.status_code < 500:
                low = resp.text.lower()
                if "quota" in low:
                    kind = "rate"
                elif "overloaded" in low:
                    kind = "upstream"
            return _err(kind, f"HTTP {resp.status_code}", raw=resp.text,
                        secrets=secrets)
        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError):
            return _err("schema", "响应不是 JSON", raw=resp.text, secrets=secrets)

        usage = self._usage(data, self.model)
        raw = self._extract(data)
        content, reason = _parse_json_object(raw, secrets)
        if content is None:
            return _err("schema", reason, raw=raw, secrets=secrets, usage=usage)
        return ChatResult(content=content, raw=redact(raw, secrets), usage=usage)


# ---------------------------------------------------------------------------
# 工厂
# ---------------------------------------------------------------------------


def create_provider(config: dict) -> Provider:
    """按 ``protocol`` 造一个 provider（§8.4 的配置行直接喂进来）。

    ★ 与 V2 的 ``create_provider`` 同名同职责，但**不搬它的实现**：
      V2 那个带 project/plugin 语义与循环依赖解耦，rebuild 没有。
    """
    protocol = str(config.get("protocol") or "").strip().lower()
    if protocol == "claude":
        return ClaudeProvider(config)
    if protocol == "chatgpt":
        return ChatGptProvider(config)
    raise ValueError(f"未知的 AI provider 协议：{protocol!r}")


__all__ = [
    "ChatUsage",
    "ChatResult",
    "Provider",
    "ClaudeProvider",
    "ChatGptProvider",
    "DEFAULT_BASES",
    "ERROR_KINDS",
    "ERROR_MESSAGES",
    "TOOL_NAME",
    "create_provider",
    "_api_url",
    "redact",
]
