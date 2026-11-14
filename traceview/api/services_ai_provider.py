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
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx

#: 两协议的默认 base（§8.4 的 ``base_url=''`` 时用）。
#: 注意都以 ``/v1`` 结尾 —— :func:`_api_url` 会据此避免重复拼。
DEFAULT_BASES: dict[str, str] = {
    "chatgpt": "https://api.openai.com/v1",
    "claude": "https://api.anthropic.com/v1",
}

#: ``error_kind`` 的五种取值（§8.3）。写成常量而不是裸字符串，
#: 让 ``analyze_step`` 到 HTTP 状态码的映射有唯一依据。
#: ★ M4 起是 **7 种**：补入 ``bad_request``（``_classify_status`` 自 P1 就在
#:   产出它，却一直没进这个集合）与 ``truncated``（输出被 max_tokens 截断，
#:   §6.0.2）。集合此前**没有任何读者**（全仓 grep 只有定义处与 ``__all__``），
#:   所以补成员对既有行为零影响。
#:   ``truncated`` 必须与 ``schema`` 分开：截断可重试且重试方式是「减半批量」，
#:   schema 错则是「原样重发」；混在一起会让整批结果被丢弃且不重试。
ERROR_KINDS = frozenset({"auth", "rate", "upstream", "schema", "network", "bad_request", "truncated"})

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
    # ★ 与 schema 分开：截断是**输出太长被切**，可重试（做法是减半批量），
    #   不是格式错。文案直接指向"减少批量"，别让人跑去查 schema。
    "truncated": "模型输出被 max_tokens 截断（减少批量后重试）",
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


#: ``ToolChatResult.stop_reason`` 的取值（M4 / §6A.3.4）。写成常量，M5 据此分流。
#: ``all_hit`` = 模型自己表明完成（给出最终结构化结果）；
#: ``max_turns`` = 轮数硬闸用完（**不是错误**，剩余条目由 M5 标 unverified）；
#: ``error`` = HTTP / 解析失败（配 ``error_kind``）。
STOP_ALL_HIT = "all_hit"
STOP_MAX_TURNS = "max_turns"
STOP_ERROR = "error"
STOP_REASONS = frozenset({STOP_ALL_HIT, STOP_MAX_TURNS, STOP_ERROR})


@dataclass(frozen=True)
class ToolSpec:
    """一个工具声明（§4.4 / §6A.3.2）。

    只有三样东西：名字、给模型看的说明、以及 ``parameters``（JSON Schema）。
    两协议对它的**包装不同**（Claude ``tools[].input_schema`` /
    OpenAI ``tools[].function.parameters``），所以这里存**中性形态**，
    由各自的 :meth:`chat_with_tools` 在发包时按自己的协议包装。
    """

    name: str
    description: str
    parameters: dict


@dataclass
class ToolChatResult:
    """``chat_with_tools`` 的唯一返回类型（§4.4）。

    ``final`` 是**模型自己给出的最终结构化结果**（最后一个"不再调用工具"
    的轮次里，把文本块解析成的 dict）。每轮工具调用的产物在 ``trace`` 里，
    不在 ``final`` 里 —— 服务端判定用的数据由 ``run_tool`` 的返回值决定，
    provider 层不代替业务层判定（与 ``ChatResult`` 同一分工）。

    ``error=None`` 且 ``final`` 非空才算成功（见 :attr:`ok`）。

    ``raw`` 是**出错那一轮的原始文本**（已脱敏），与 :class:`ChatResult.raw`
    对齐。★ 它不是为了好看：截断时那半截模型输出是 M5 判断「是不是真的
    被切了、切在哪」的唯一线索，也是减半重试的诊断依据。
    """

    final: dict | None = None
    turns: int = 0
    trace: list[dict] = field(default_factory=list)
    usage: ChatUsage = field(default_factory=ChatUsage)
    error: str | None = None
    error_kind: str | None = None
    stop_reason: str = ""
    raw: str = ""

    @property
    def ok(self) -> bool:
        """成功 = 没有错误**且**拿到了最终结构化结果（防静默成功）。"""
        return self.error is None and self.final is not None


@runtime_checkable
class ToolProvider(Protocol):
    """带工具循环的 provider（§4.4 / T4-5）。

    ``run_tool(name, args) -> dict`` 是**调用方注入的回调**：provider 只负责
    报文与轮次，工具的语义（校验 selector、查 DOM）与它无关。这样 M5 可以
    用假的 ``run_tool`` 做纯协议测试，也不必让 provider 依赖 lxml。
    """

    def chat_with_tools(
        self, *, system: str, user: str | list,
        tools: list[ToolSpec], run_tool: Callable[[str, dict], dict],
        max_turns: int, timeout: float,
    ) -> ToolChatResult: ...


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
        # ★ M4 / §6.0.2 第 0 层：传输层截断检测。**纯新增**，不碰既有分支：
        #   模型被 max_tokens 切断时 Anthropic 返回 ``stop_reason="max_tokens"``。
        #   必须单独归类成 ``truncated`` 而不是落进下面的 ``schema`` ——
        #   截断可重试（做法是减半批量），schema 错不能这么重试。
        if str(data.get("stop_reason") or "") == "max_tokens":
            return _err("truncated", "输出被 max_tokens 截断",
                        raw=self._extract(data), secrets=secrets, usage=usage)
        raw = self._extract(data)
        content, reason = _parse_json_object(raw, secrets)
        if content is None:
            return _err("schema", reason, raw=raw, secrets=secrets, usage=usage)
        return ChatResult(content=content, raw=redact(raw, secrets), usage=usage)

    # -- 工具循环（M4）：独立实现，请求构造不共享上面 chat() 的 _body -------

    def chat_with_tools(
        self, *, system: str, user: str | list,
        tools: list[ToolSpec], run_tool: Callable[[str, dict], dict],
        max_turns: int, timeout: float,
    ) -> ToolChatResult:
        """多轮 tool 循环（Anthropic ``/v1/messages``，§6A.3）。

        报文要点（与 ``chat()`` 的 5 处差异之一）：
        - 工具声明用 **``input_schema``**（不是 OpenAI 的 ``function.parameters``）；
        - ``messages`` 自己累积：助手轮塞 ``content:[{type:"tool_use",...}]``，
          回灌塞 ``{"role":"user","content":[{type:"tool_result",tool_use_id,...}]}``；
        - 终止信号是「content 里没有 ``tool_use`` block」（不是 HTTP 状态）。
        """
        secrets = [self.api_key]
        # messages 逐轮累积；第一轮就是调用方给的 user（可能是带图的 content 数组）
        messages: list[dict] = [{"role": "user", "content": user}]
        declarations = [
            # ★ input_schema：Anthropic 的字段名，写成 function.parameters 会 400
            {"name": t.name, "description": t.description, "input_schema": t.parameters}
            for t in tools
        ]
        usage_total = ChatUsage(model=self.model)
        trace: list[dict] = []
        rounds = max(1, int(max_turns))

        for turn in range(rounds):
            body = {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "temperature": self.temperature,
                "system": system,
                "messages": messages,
                "tools": declarations,
                # ★ 刻意**不发** tool_choice：chat() 那边强制 {"type":"tool"} 是为了
                #   一次性抠 JSON；这里强制就等于永远不给模型"停止调用工具"的机会，
                #   每轮都必然回 tool_use，循环只能靠 max_turns 硬闸结束。
                #   不强制（Anthropic 默认 auto）→ 模型能提前给出最终答案。
            }
            try:
                resp = httpx.post(self._url(), json=body, headers=self._headers(),
                                  timeout=timeout)
            # 与 chat() 同一口径（§9.1）：一律映射成 network，绝不让异常逃出
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError, ValueError) as exc:
                return _tool_err("network", f"{type(exc).__name__}: {exc}",
                                 secrets=secrets, usage=usage_total,
                                 turns=turn, trace=trace)

            if resp.status_code != 200:
                kind = _classify_status(resp.status_code)
                # 与 chat() 同一兜底口径：只有状态码没给出明确分类时才看关键字
                if kind in ("upstream", "bad_request") and resp.status_code < 500:
                    low = resp.text.lower()
                    if "quota" in low:
                        kind = "rate"
                    elif "overloaded" in low:
                        kind = "upstream"
                return _tool_err(kind, f"HTTP {resp.status_code}", raw=resp.text,
                                 secrets=secrets, usage=usage_total,
                                 turns=turn, trace=trace)

            try:
                data = resp.json()
            except (ValueError, json.JSONDecodeError):
                return _tool_err("schema", "响应不是 JSON", raw=resp.text,
                                 secrets=secrets, usage=usage_total,
                                 turns=turn, trace=trace)
            # ★ 顶层必须是 JSON 对象（见 _json_object 的说明）：不依赖 except
            #   元组宽度，任何形式的顶层非对象都直接收敛成 schema。
            if _json_object(data) is None:
                return _tool_err("schema", "响应顶层不是 JSON 对象",
                                 raw=resp.text, secrets=secrets,
                                 usage=usage_total, turns=turn + 1, trace=trace)

            round_usage = _round_usage(self, data, self.model)
            usage_total = ChatUsage(
                input_tokens=usage_total.input_tokens + round_usage.input_tokens,
                output_tokens=usage_total.output_tokens + round_usage.output_tokens,
                model=round_usage.model or usage_total.model,
            )
            # ★ 解包必须整体加固：M5 的 run_tool_loop 没有 try/except，
            #   这里抛出会让**整批 30 个元素**的结果全丢。畸形 content
            #   （字符串、数字、list 里的非 dict）会抛 AttributeError/TypeError。
            try:
                raw_blocks = data.get("content")
                blocks = raw_blocks if isinstance(raw_blocks, list) else []
                stop_reason = str(data.get("stop_reason") or "")
            except (AttributeError, TypeError, KeyError, IndexError) as exc:
                return _tool_err("schema", f"响应结构异常：{type(exc).__name__}: {exc}",
                                 raw=str(getattr(resp, "text", "") or "")[:2000],
                                 secrets=secrets, usage=usage_total,
                                 turns=turn + 1, trace=trace)

            # 截断：与 chat() 同一判定，同样不归 schema（截断可重试）
            if stop_reason == "max_tokens":
                return _tool_err("truncated", "输出被 max_tokens 截断",
                                 raw=_claude_text_blocks(blocks), secrets=secrets,
                                 usage=usage_total, turns=turn + 1, trace=trace)

            tool_uses = [b for b in blocks
                         if isinstance(b, dict) and b.get("type") == "tool_use"]
            if not tool_uses:
                # ★ 终止信号：没有 tool_use block → 这轮的文本块就是最终答案
                text = _claude_text_blocks(blocks)
                final_entry = {"turn": turn + 1, "tool_calls": [],
                               "usage": _usage_dict(round_usage)}
                final, reason = _parse_json_object(text, secrets)
                if final is None:
                    trace.append(final_entry)
                    # 模型说完了但给的不是 JSON：报 schema（与 chat() 同语义）
                    return _tool_err("schema", reason, raw=text, secrets=secrets,
                                     usage=usage_total, turns=turn + 1, trace=trace)
                trace.append(final_entry)
                return ToolChatResult(final=final, turns=turn + 1, trace=trace,
                                      usage=usage_total, stop_reason=STOP_ALL_HIT)

            # 助手轮：原样回传这一轮的 content（含 tool_use 的 id），再逐条回灌
            # ★ deepcopy 是必须的：``run_tool`` 是调用方注入的回调，就地改 args
            #   很常见（加字段、往 checks 里 append）。若直接把 ``blocks`` 的
            #   同一对象塞进 messages，工具一改就篡改了「模型自己上一轮说了
            #   什么」—— 模型会基于一份它没写过的入参自我纠错，trace 里的事故
            #   现场也不可信（复核者实测：args["POLLUTED"]=True 会出现在第 2 轮
            #   发出的 assistant 轮里）。ChatGPT 侧天然没这问题（arguments 是
            #   字符串，每次 json.loads 都是新对象），不能因此两协议行为不一致。
            messages.append({"role": "assistant", "content": deepcopy(blocks)})
            results: list[dict] = []
            entry: dict = {"turn": turn + 1, "tool_calls": [],
                           "usage": _usage_dict(round_usage)}
            # ★ 与 ChatGPT 侧同一条纪律（方案 B）：整个调度循环纳入保护区。
            #   Claude 侧今天实测无逃逸（块级解包都有 isinstance 守卫，
            #   _tool_args 对任意类型都收敛），但同一结构的兄弟字段随时会长出来，
            #   两协议保持同一种加固形状，避免下次只补一边。
            #   同样：循环体里唯一的用户代码 run_tool 已被 _safe_run_tool 全量包住，
            #   这里 except 抓到的一定是结构解包错误，不会吞工具的真 bug。
            try:
                for block in tool_uses:
                    name = str(block.get("name") or "")
                    # 同样 deepcopy：交给工具的 args 与 messages 里已发出的那份隔离，
                    # 并让 trace 记录的 input 是**调用时**的值（不被后续修改回写）。
                    args, args_err = _tool_args(deepcopy(block.get("input")))
                    # ★ 快照必须取在 run_tool **之前**：工具就地改 args 很常见，
                    #   事后再拷就录到改过的值了。
                    args_snapshot = deepcopy(args)
                    if args_err:
                        payload: Any = {"error": args_err}
                        failed = True
                    else:
                        payload, failed = _safe_run_tool(run_tool, name, args, secrets)
                    entry["tool_calls"].append({
                        "id": block.get("id"), "name": name,
                        "input": args_snapshot, "is_error": failed,
                    })
                    results.append({
                        "type": "tool_result",
                        # ★ 必须与上一轮 tool_use.id **逐字对应**，否则 Anthropic 400
                        "tool_use_id": block.get("id"),
                        "content": _dump_tool_payload(payload),
                        "is_error": failed,
                    })
            except (AttributeError, TypeError, KeyError, IndexError) as exc:
                return _tool_err("schema", f"响应结构异常：{type(exc).__name__}: {exc}",
                                 raw=str(getattr(resp, "text", "") or "")[:2000],
                                 secrets=secrets, usage=usage_total,
                                 turns=turn + 1, trace=trace)
            trace.append(entry)
            messages.append({"role": "user", "content": results})

        # 轮数用完：不是错误（M5 会把剩余条目标 unverified），别报 error_kind
        return ToolChatResult(final=None, turns=rounds, trace=trace,
                              usage=usage_total, stop_reason=STOP_MAX_TURNS)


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
        # ★ M4 / §6.0.2 第 0 层：传输层截断检测。**纯新增**，不碰既有分支：
        #   OpenAI 兼容协议用 ``choices[0].finish_reason == "length"`` 表示输出
        #   被 max_tokens 切断。必须单独归类成 ``truncated`` 而不是落进下面的
        #   ``schema`` —— 截断可重试（做法是减半批量），schema 错不能。
        # ★ 只读**确实存在且是 dict** 的那一项：本判定插在 ``_extract`` **之前**
        #   执行，而 `_extract` 靠 ``except (KeyError, IndexError, TypeError)``
        #   兜住畸形的 choices。这里要是读得比它宽，就会抢在兜底前面抛，
        #   把本来归 ``schema`` 的响应变成 500（实测：choices 为 "abc"/5/1.5/
        #   {"a":1}/True/["x"] 六种输入会抛 AttributeError/TypeError/KeyError）。
        _choices = data.get("choices")
        _first = _choices[0] if isinstance(_choices, list) and _choices else None
        if isinstance(_first, dict) and str(_first.get("finish_reason") or "") == "length":
            return _err("truncated", "输出被 max_tokens 截断",
                        raw=self._extract(data), secrets=secrets, usage=usage)
        raw = self._extract(data)
        content, reason = _parse_json_object(raw, secrets)
        if content is None:
            return _err("schema", reason, raw=raw, secrets=secrets, usage=usage)
        return ChatResult(content=content, raw=redact(raw, secrets), usage=usage)

    # -- 工具循环（M4）：独立实现，请求构造不共享上面 chat() 的 _body -------

    def chat_with_tools(
        self, *, system: str, user: str | list,
        tools: list[ToolSpec], run_tool: Callable[[str, dict], dict],
        max_turns: int, timeout: float,
    ) -> ToolChatResult:
        """多轮 tool 循环（OpenAI 兼容 ``/v1/chat/completions``，§6A.3）。

        报文要点（与 ``chat()`` 的 5 处差异之一）：
        - 工具声明用 **``tools[].function.parameters``**（不是 Claude 的
          ``input_schema``），且要过 :func:`to_strict_schema`（OpenAI strict）；
        - 助手轮塞 ``tool_calls: [{id, function:{name, arguments}}]``，
          回灌塞 ``{"role":"tool","tool_call_id":...,"content":...}``
          （**一条消息一个工具结果**，不能像 Claude 那样塞进一个数组）；
        - ``arguments`` 是 **JSON 字符串**，必须 ``json.loads`` 后才能用；
        - 终止信号是 message 里**没有 ``tool_calls``**（此时 ``finish_reason``
          通常为 ``"stop"``）；``finish_reason == "length"`` 是截断。
        """
        secrets = [self.api_key]
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        declarations = [{
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                # ★ function.parameters：OpenAI 的字段名；schema 必须 strict 合规
                "parameters": to_strict_schema(t.parameters),
            },
        } for t in tools]
        usage_total = ChatUsage(model=self.model)
        trace: list[dict] = []
        rounds = max(1, int(max_turns))

        for turn in range(rounds):
            body = {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "temperature": self.temperature,
                "messages": messages,
                "tools": declarations,
                # ★ 写明 auto（等价于缺省）：模型才能在最后一轮停止调用工具、
                #   给出结构化答案。强制指定某个 function 会让循环只能靠
                #   max_turns 硬闸结束。见 §6A.1 差异表「无 / auto」。
                "tool_choice": "auto",
            }
            try:
                resp = httpx.post(self._url(), json=body, headers=self._headers(),
                                  timeout=timeout)
            # 与 chat() 同一口径（§9.1）：一律映射成 network，绝不让异常逃出
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError, ValueError) as exc:
                return _tool_err("network", f"{type(exc).__name__}: {exc}",
                                 secrets=secrets, usage=usage_total,
                                 turns=turn, trace=trace)

            if resp.status_code != 200:
                kind = _classify_status(resp.status_code)
                if kind in ("upstream", "bad_request") and resp.status_code < 500:
                    low = resp.text.lower()
                    if "quota" in low:
                        kind = "rate"
                    elif "overloaded" in low:
                        kind = "upstream"
                return _tool_err(kind, f"HTTP {resp.status_code}", raw=resp.text,
                                 secrets=secrets, usage=usage_total,
                                 turns=turn, trace=trace)

            try:
                data = resp.json()
            except (ValueError, json.JSONDecodeError):
                return _tool_err("schema", "响应不是 JSON", raw=resp.text,
                                 secrets=secrets, usage=usage_total,
                                 turns=turn, trace=trace)
            # ★ 顶层必须是 JSON 对象（同 Claude 侧，见 _json_object 的说明）
            if _json_object(data) is None:
                return _tool_err("schema", "响应顶层不是 JSON 对象",
                                 raw=resp.text, secrets=secrets,
                                 usage=usage_total, turns=turn + 1, trace=trace)

            round_usage = _round_usage(self, data, self.model)
            usage_total = ChatUsage(
                input_tokens=usage_total.input_tokens + round_usage.input_tokens,
                output_tokens=usage_total.output_tokens + round_usage.output_tokens,
                model=round_usage.model or usage_total.model,
            )
            # ★ 解包必须整体加固：M5 的 run_tool_loop 没有 try/except，
            #   这里抛出会让**整批 30 个元素**的结果全丢。实测畸形的
            #   choices / message / tool_calls（字符串、数字、list 里的非 dict）
            #   会抛 AttributeError / TypeError / KeyError。
            try:
                choices = data.get("choices")
                choice = choices[0] if isinstance(choices, list) and choices else {}
                if not isinstance(choice, dict):
                    raise TypeError(f"choices[0] 是 {type(choice).__name__}")
                message = choice.get("message") or {}
                if not isinstance(message, dict):
                    raise TypeError("message 不是 dict")
                raw_calls = message.get("tool_calls") or []
                if not isinstance(raw_calls, list):
                    raise TypeError("tool_calls 不是 list")
                tool_calls = [c for c in raw_calls if isinstance(c, dict)]
            except (AttributeError, TypeError, KeyError, IndexError) as exc:
                # 结构畸形时把能拿到的原始字节留下（resp.text 可能很长，截断）
                return _tool_err("schema", f"响应结构异常：{type(exc).__name__}: {exc}",
                                 raw=str(getattr(resp, "text", "") or "")[:2000],
                                 secrets=secrets, usage=usage_total,
                                 turns=turn + 1, trace=trace)
            text = str(message.get("content") or "")

            # 截断：与 chat() 同一判定，同样不归 schema（截断可重试）
            if str(choice.get("finish_reason") or "") == "length":
                return _tool_err("truncated", "输出被 max_tokens 截断",
                                 raw=text, secrets=secrets, usage=usage_total,
                                 turns=turn + 1, trace=trace)

            if not tool_calls:
                # ★ 终止信号：没有 tool_calls → 这轮的 content 就是最终答案
                final_entry = {"turn": turn + 1, "tool_calls": [],
                               "usage": _usage_dict(round_usage)}
                final, reason = _parse_json_object(text, secrets)
                if final is None:
                    trace.append(final_entry)
                    return _tool_err("schema", reason, raw=text, secrets=secrets,
                                     usage=usage_total, turns=turn + 1, trace=trace)
                trace.append(final_entry)
                return ToolChatResult(final=final, turns=turn + 1, trace=trace,
                                      usage=usage_total, stop_reason=STOP_ALL_HIT)

            # 助手轮：把 content + tool_calls 原样回传（含每个 tool_call 的 id）
            # ★ deepcopy 与 Claude 侧同理：tool_calls 里 arguments 是字符串
            #   （天然隔离），但整个 call dict 仍与 trace / 调用方的对象同源，
            #   复制一份保证「已发出的报文」永不随后续处理变化。
            messages.append({
                "role": "assistant",
                "content": text or None,
                "tool_calls": deepcopy(tool_calls),
            })
            entry: dict = {"turn": turn + 1, "tool_calls": [],
                           "usage": _usage_dict(round_usage)}
            # ★ 整个调度循环都在同一个结构解包保护区里（方案 B）。
            #   上一版只包到上面的 choices/message/tool_calls，于是**同一性质的**
            #   嵌套解包（tool_calls[i].function）裸露在外：`call.get("function")
            #   or {}` 只兜住假值，function 是真值但非 dict（"x" / 5 / [1] /
            #   True / 1.5）时 `fn.get(...)` 抛 AttributeError，穿透 M5 的
            #   run_tool_loop（无 try/except）→ 整批 30 个元素结果全丢。
            #   把循环整体纳入保护区，才是"解包必须整体加固"这句话的真正兑现；
            #   将来再加兄弟字段也不会重犯。
            #
            #   安全性说明：循环体内唯一的用户代码是 run_tool，它已被
            #   `_safe_run_tool` 全量 try/except 包住（连 Exception 都收），
            #   所以这里的 except 抓到的一定是**结构解包错误**，不会吞掉工具的真 bug。
            try:
                for call in tool_calls:
                    fn = call.get("function") or {}
                    # ★ `or {}` 只兜得住**假值**（None / '' / 缺失）。真值但非 dict
                    #   （"x" / 5 / [1] / True / 1.5）会穿过去，随后 fn.get() 抛
                    #   AttributeError —— 这正是上一版漏在外面那处。显式判类型，
                    #   让它走 except 收敛成 schema，而不是穿透到 M5。
                    #   注意：假值仍照旧当 {} 处理，不改动既有行为。
                    if not isinstance(fn, dict):
                        raise TypeError(
                            f"tool_calls[i].function 是 {type(fn).__name__}")
                    call_id = call.get("id")
                    name = str(fn.get("name") or "")
                    args, args_err = _tool_args(deepcopy(fn.get("arguments")))
                    # ★ 快照取在 run_tool 之前（理由同 Claude 侧）
                    args_snapshot = deepcopy(args)
                    if args_err:
                        payload: Any = {"error": args_err}
                        failed = True
                    else:
                        payload, failed = _safe_run_tool(run_tool, name, args, secrets)
                    entry["tool_calls"].append({
                        "id": call_id, "name": name,
                        "input": args_snapshot, "is_error": failed,
                    })
                    messages.append({
                        "role": "tool",
                        # ★ 必须与上一轮 tool_calls[i].id **逐字对应**，否则 400
                        "tool_call_id": call_id,
                        "content": _dump_tool_payload(payload),
                    })
            except (AttributeError, TypeError, KeyError, IndexError) as exc:
                return _tool_err("schema", f"响应结构异常：{type(exc).__name__}: {exc}",
                                 raw=str(getattr(resp, "text", "") or "")[:2000],
                                 secrets=secrets, usage=usage_total,
                                 turns=turn + 1, trace=trace)
            trace.append(entry)

        # 轮数用完：不是错误（M5 会把剩余条目标 unverified），别报 error_kind
        return ToolChatResult(final=None, turns=rounds, trace=trace,
                              usage=usage_total, stop_reason=STOP_MAX_TURNS)


# ---------------------------------------------------------------------------
# 工具循环（M4 / §6A.3）—— 与上面两个 chat() **完全独立实现**
# ---------------------------------------------------------------------------
#
# ★ 铁律（§16.3 第 4 处，风险最高）：下面这一整块**不复用** ``chat()`` 的
#   ``_body`` / ``_headers`` / ``_url`` 之外的任何请求构造。宁可重复几十行，
#   也不让新代码的 bug 有机会污染老路径。这里只复用**纯函数**
#   （``to_strict_schema`` / ``_parse_json_object`` / ``_classify_status`` /
#   ``redact`` / ``_to_int``）—— 它们没有状态、也不会因为多轮语义而改变。
#
# ★ 与 ``chat()`` 的关键语义差异（不是笔误）：
#   - ``chat()`` 对 Claude 用 ``tool_choice={"type":"tool"}`` **强制**一次性
#     吐 JSON；工具循环里**不能**强制 —— 强制之后模型永远无法"停止调用工具"
#     来给出最终答案，循环只能靠 max_turns 硬闸结束，白白多烧一轮钱。
#     所以循环里 Claude **不发** ``tool_choice``（Anthropic 缺省即 auto）；
#     OpenAI 兼容协议发 ``"auto"``（§6A.1 差异表那一侧本来就是「无 / auto」）。
#     两者语义相同：都**不强制**某个函数，模型可以随时停止调用工具。
#   - 终止信号：Claude 看「content 里没有 tool_use block」；
#     OpenAI 看「message 里没有 tool_calls」（配合 ``finish_reason == "stop"``）。


def _tool_err(
    kind: str, detail: str, *, raw: str = "", secrets: list[str] | None = None,
    usage: ChatUsage | None = None, turns: int = 0, trace: list[dict] | None = None,
) -> ToolChatResult:
    """构造一个失败的工具循环结果（与 ``_err`` 同口径，但返回类型不同）。

    ★ ``raw`` 与 :func:`_err` 一样**脱敏后真的落进结果**（``ToolChatResult.raw``），
      不是收下就丢：截断时那半截模型输出是 M5 判断「是不是真被切了、切在哪」
      和决定减半重试的唯一线索。
    """
    secrets = secrets or []
    return ToolChatResult(
        final=None,
        turns=turns,
        trace=list(trace or []),
        usage=usage or ChatUsage(),
        error=f"{ERROR_MESSAGES.get(kind, kind)}｜{redact(detail, secrets)}",
        error_kind=kind,
        stop_reason=STOP_ERROR,
        raw=redact(raw, secrets),
    )


def _usage_dict(usage: ChatUsage) -> dict:
    """``ChatUsage`` → 可 JSON 序列化的 dict（``trace`` 要落盘/回显）。"""
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "model": usage.model,
    }


def _json_object(data: Any) -> dict | None:
    """**顶层**响应必须是 JSON 对象；不是就返回 ``None``（调用方转 schema）。

    ★ 为什么单独加这一层，而不是靠 ``except`` 元组里的 ``AttributeError``：
      ``resp.json()`` 合法返回 ``[]`` / ``"x"`` / ``5`` / ``true`` / ``null``
      这类**非对象** JSON 时，后面第一个 ``data.get(...)`` 会抛
      ``AttributeError: 'list' object has no attribute 'get'``。抓到它确实
      也能收敛，但那样保护就**依赖 except 元组的宽度** —— 任何人日后把
      ``except (AttributeError, TypeError, KeyError, IndexError)`` 收窄成
      ``except TypeError``（看起来"更精确"），就会带着一屏绿测试重新引入
      「穿透 M5 → 整批 30 个元素全丢」的 blocker。

      显式判类型让这条契约**不依赖异常路径**，也让错误信息直接说清原因
      （"响应顶层不是 JSON 对象" 比 "list has no attribute get" 有用得多）。
    """
    return data if isinstance(data, dict) else None


def _safe_usage(read: Callable[[], ChatUsage]) -> ChatUsage:
    """调既有 ``_usage()``，**结算统计失败也不让异常逃出聊天循环**。

    ★ 为什么必须有这层：``ClaudeProvider._usage`` / ``ChatGptProvider._usage``
      是既有代码，响应里 ``usage`` 或 ``model`` 畸形时它们会抛
      （例如 ``{"usage": "bad"}`` → ``AttributeError``）。``chat()`` 那边那是
      存量问题（基线同样抛，不在 M4 范围），但 ``chat_with_tools()`` 是**新代码**，
      而 M5 的 ``run_tool_loop`` 没有 try/except —— 抛出会让整批 30 个元素全丢。
      统计值本身就是"有则记之"，坏了一律归 0，不影响主流程。
    """
    try:
        return read()
    except (AttributeError, TypeError, KeyError, IndexError):
        return ChatUsage()


def _round_usage(
    provider: Any, data: Any, model: str,
) -> ChatUsage:
    """取本轮 usage 的**安全**调用点。

    ★ 独立成具名函数而不是在循环里写 ``lambda: self._usage(data, ...)``：
      后者会让闭包捕获**循环变量** ``data``（ruff B023），可读性也更差。
      这里把 ``data`` 绑成参数，每次调用都是当轮的那份。
    """
    return _safe_usage(lambda: provider._usage(data, model))


def _dump_tool_payload(payload: Any) -> str:
    """工具返回值 → 回灌给模型的文本。

    ★ 两协议都接受**字符串**形态的工具结果（Claude 的
      ``tool_result.content`` / OpenAI 的 ``role=tool.content``），
      统一序列化成 JSON 文本，模型侧解析成本最低。
      工具返回了不可序列化的东西也不抛 —— 退回 ``str()``，
      接口约定是 ``-> dict``，这里只是兜底。
    """
    try:
        return json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(payload)


def _tool_args(raw: Any) -> tuple[dict, str]:
    """OpenAI 的 ``function.arguments`` 是 **JSON 字符串**，要 ``json.loads``。

    返回 ``(args, 错误原因)``。解析失败**不抛**：把它当作一次"工具调用失败"
    回灌给模型，让它自己改（比整团失败更省一轮钱）。
    Claude 侧 ``input`` 已经是 dict，本函数对它也成立（原样返回**副本**）。

    ★ 一定返回**新 dict**：``run_tool`` 是调用方注入的，就地改 args 很常见。
      若对 dict 直接 ``return raw``，工具一改就污染了调用方传进来的那份
      （Claude 侧那份正是已经发给模型的 tool_use.input 的同源对象）。
    """
    if isinstance(raw, dict):
        # ★ 必须 deepcopy 而不是 dict(raw)：浅拷贝只隔离顶层，嵌套的
        #   ``checks`` 列表仍与调用方共享 —— 工具一 append 就污染了源头。
        return deepcopy(raw), ""
    if raw is None or raw == "":
        return {}, ""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {}, f"arguments 不是合法 JSON：{exc}"
        if not isinstance(parsed, dict):
            return {}, "arguments 不是 JSON 对象"
        return parsed, ""
    return {}, f"arguments 类型不支持：{type(raw).__name__}"


def _claude_text_blocks(blocks: Any) -> str:
    """把 Claude ``content[]`` 里的文本块拼起来（截断时要留证据）。"""
    return "".join(
        str(b.get("text") or "") for b in (blocks or [])
        if isinstance(b, dict) and b.get("type") == "text"
    )


def _safe_run_tool(
    run_tool: Callable[[str, dict], dict], name: str, args: dict, secrets: list[str],
) -> tuple[dict, bool]:
    """调调用方注入的 ``run_tool``，返回 ``(payload, 是否失败)``。

    ★ 为什么不让异常冒泡：工具是本地校验（查 DOM、判黑名单），单个工具炸掉
      不该毁掉整批 —— 模型看到 ``{"error": ...}`` 还能改进下一轮；而冒泡
      会让 M5 的整批 30 个元素全丢。消息统一脱敏后再回灌，并把
      ``is_error`` 置真（两协议都认这个信号，模型据此换写法）。
    """
    try:
        out = run_tool(name, args)
    except Exception as exc:  # noqa: BLE001 —— 工具是外部注入的，什么都能抛
        return {"error": redact(f"{type(exc).__name__}: {exc}", secrets)}, True
    return (out if isinstance(out, dict) else {"result": out}), False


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
    "DEFAULT_BASES",
    "ERROR_KINDS",
    "ERROR_MESSAGES",
    "STOP_ALL_HIT",
    "STOP_ERROR",
    "STOP_MAX_TURNS",
    "STOP_REASONS",
    "TOOL_NAME",
    "ChatGptProvider",
    "ChatResult",
    "ChatUsage",
    "ClaudeProvider",
    "Provider",
    "ToolChatResult",
    "ToolProvider",
    "ToolSpec",
    "_api_url",
    "create_provider",
    "redact",
]
