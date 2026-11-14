"""M4 模型协议层（§4.4 / §6.0.2 / §6A.1 / §16.3 第 3、4 处）。

分四块，对应任务清单 T4-1..T4-9：

1. ``truncated`` 错误类型（T4-1）+ 既有 6 类文案逐字回归；
2. 截断检测：Claude ``stop_reason`` / ChatGPT ``finish_reason``（T4-2/3）；
3. ``ToolSpec`` / ``ToolChatResult`` / ``ToolProvider``（T4-4/5）；
4. **报文形状断言**（T4-8，最重要）+ 循环行为（T4-6/7）+ ``chat()`` 回归（T4-9）。

★ 全部用 monkeypatch 替掉 ``httpx.post``，不发真实网络请求。
★ 报文形状断言是唯一能把「协议接错」暴露出来的手段（§14 / T4-8），
  所以一律**捕获实际发出的 body** 再断言，不测内部函数返回值。
"""
from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest

from traceview.api import services_ai_provider as p

SCHEMA = {
    "type": "object",
    "properties": {"kind": {"type": "string"}, "selector": {"type": "string"}},
    "required": ["kind", "selector"],
}

TOOL = p.ToolSpec(
    name="check_selectors",
    description="在页面 DOM 上校验你给出的定位",
    parameters={
        "type": "object",
        "properties": {
            "checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "selector": {"type": "string"},
                    },
                    "required": ["key", "selector"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["checks"],
        "additionalProperties": False,
    },
)


def _cfg(protocol: str, **kw) -> dict:
    base = {
        "protocol": protocol, "model": "test-model",
        "api_key": "sk-secretkey1234567890",
        "max_tokens": 1024, "temperature": 0.2, "base_url": "",
    }
    base.update(kw)
    return base


class _Resp:
    def __init__(self, status: int = 200, data: dict | None = None,
                 text: str | None = None):
        self.status_code = status
        self._data = data
        self.text = text if text is not None else json.dumps(data or {},
                                                              ensure_ascii=False)

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


class _RawResp:
    """真实 httpx.Response 的替身：``.json()`` 真的去解析**原始字节**。

    ★ 为什么需要它：``_Resp`` 直接返回那个 dict，所以**永远造不出
      "顶层是 [] / 'x' / 5 / true / null" 的合法 JSON** —— 那正是
      「顶层非对象」这条路径此前一条测试都没有的原因（复核者指出的缺口）。
    """

    def __init__(self, raw: bytes, status: int = 200):
        self.status_code = status
        self.content = raw
        self.text = raw.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)


class _Recorder:
    """按顺序返回预设响应，并记录**每一次**实际发出的 body。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.bodies: list[dict] = []
        self.urls: list[str] = []
        self.headers: list[dict] = []
        self.timeouts: list[float] = []

    def __call__(self, url, *, json=None, headers=None, timeout=None, **kw):
        # ★ 深拷贝：实现里 body 持有的是**同一个** messages 列表引用，
        #   后续轮次会往里 append。httpx 在调用时立刻序列化，所以线上没问题，
        #   但录制必须留下"这一刻真正发出去的东西"，否则断言会看到未来状态。
        self.bodies.append(deepcopy(json) if json is not None else json)
        self.urls.append(url)
        self.headers.append(headers or {})
        self.timeouts.append(timeout)
        if not self.responses:
            raise AssertionError(
                f"第 {len(self.bodies)} 次请求没有预备响应 —— "
                f"循环次数超出预期（body={json}）")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture()
def rec(monkeypatch):
    def _make(responses):
        r = _Recorder(responses)
        monkeypatch.setattr(p.httpx, "post", r)
        return r
    return _make


def _run_tool_ok(name: str, args: dict) -> dict:
    return {"results": [{"key": "e1", "status": "hit"}], "passed": 1}


# ---------------------------------------------------------------------------
# T4-1 错误类型
# ---------------------------------------------------------------------------


def test_error_kinds_has_seven_members():
    """``ERROR_KINDS`` 的 7 个成员（§6.0.2 要求 ``truncated`` 成为独立一类）。

    注意：``bad_request`` 自 P1 起就由 ``_classify_status`` 产出，却一直
    没进这个集合 —— 集合此前**没有任何读者**（全仓 grep 只有定义处与
    ``__all__``），所以补齐它对既有行为零影响。
    """
    assert p.ERROR_KINDS == frozenset(
        {"auth", "rate", "upstream", "schema", "network", "bad_request", "truncated"})
    assert len(p.ERROR_KINDS) == 7


def test_every_error_kind_has_a_message():
    for kind in p.ERROR_KINDS:
        assert kind in p.ERROR_MESSAGES, f"{kind} 缺用户文案"
        assert p.ERROR_MESSAGES[kind].strip()


def test_legacy_six_error_messages_are_byte_identical():
    """★ 回归（T4-1）：既有 6 类的文案与语义**逐字未变**。

    文案是用户唯一能看到的错误说明，改一个字都可能改变人的处置动作
    （例如把「重试不会成功」改成「稍后重试」就会让人白烧钱）。
    """
    assert p.ERROR_MESSAGES["auth"] == "检查 API key 是否有效、是否过期"
    assert p.ERROR_MESSAGES["rate"] == "稍后重试或检查账户额度"
    assert p.ERROR_MESSAGES["upstream"] == "上游不可用，稍后重试"
    assert p.ERROR_MESSAGES["schema"] == "模型没按格式返回；已附原始错误"
    assert p.ERROR_MESSAGES["network"] == "检查 base_url 与网络"
    assert p.ERROR_MESSAGES["bad_request"] == (
        "请求被拒绝（检查 base_url、model 名、以及该中转是否支持 "
        "response_format / tools）；重试不会成功")
    # truncated 是新成员，语义必须指向「减半批量」而不是「检查格式」
    assert "max_tokens" in p.ERROR_MESSAGES["truncated"]
    assert "截断" in p.ERROR_MESSAGES["truncated"]


# ---------------------------------------------------------------------------
# T4-2 / T4-3 截断检测
# ---------------------------------------------------------------------------


def test_claude_max_tokens_is_truncated_not_schema(rec):
    """``stop_reason == "max_tokens"`` → ``truncated``，**不是** ``schema``。

    ★ 这两类必须分开（§6.0.2）：截断可重试且重试方式是「减半批量」；
    schema 错则是「原样重发」。判错就整批丢弃且不重试。
    """
    rec([_Resp(200, {
        "stop_reason": "max_tokens",
        "content": [{"type": "text", "text": '{"results": [{"key": "e1", "sel'}],
        "usage": {"input_tokens": 500, "output_tokens": 1024},
    })])
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "truncated"
    assert out.error_kind != "schema"
    assert not out.ok
    assert p.ERROR_MESSAGES["truncated"] in out.error
    # 被截断的半截输出要留在 raw 里（诊断用），且 usage 不能被丢掉
    assert "results" in out.raw
    assert out.usage.output_tokens == 1024


def test_chatgpt_length_is_truncated_not_schema(rec):
    """``finish_reason == "length"`` → ``truncated``，**不是** ``schema``。"""
    rec([_Resp(200, {
        "choices": [{
            "finish_reason": "length",
            "message": {"content": '{"results": [{"key": "e1"'},
        }],
        "usage": {"prompt_tokens": 500, "completion_tokens": 1024},
    })])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "truncated"
    assert out.error_kind != "schema"
    assert p.ERROR_MESSAGES["truncated"] in out.error
    assert out.usage.output_tokens == 1024


@pytest.mark.parametrize("stop_reason", ["end_turn", "stop_sequence", "", None, "tool_use"])
def test_claude_non_max_tokens_goes_down_original_path(rec, stop_reason):
    """回归：其它 ``stop_reason`` 一律走原路径（这里是 happy path）。"""
    data = {
        "content": [{"type": "tool_use", "name": p.TOOL_NAME,
                     "input": {"kind": "single", "selector": "#btn"}}],
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }
    if stop_reason is not None:
        data["stop_reason"] = stop_reason
    rec([_Resp(200, data)])
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.ok and out.content["selector"] == "#btn"
    assert out.error_kind is None


@pytest.mark.parametrize("finish", ["stop", "", None])
def test_chatgpt_non_length_goes_down_original_path(rec, finish):
    data = {
        "choices": [{"message": {"content": json.dumps(
            {"kind": "single", "selector": "#btn"})}}],
        "usage": {"prompt_tokens": 111, "completion_tokens": 22},
    }
    if finish is not None:
        data["choices"][0]["finish_reason"] = finish
    rec([_Resp(200, data)])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.ok and out.content["selector"] == "#btn"
    assert out.error_kind is None


def test_missing_finish_reason_does_not_raise(rec):
    """中转站不返回 ``choices`` / ``finish_reason`` 时不能抛 IndexError。

    截断检测是新插入的判定，最容易在这里引入 IndexError 让 500 逃出去。
    """
    rec([_Resp(200, {"choices": [], "usage": {}})])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "schema"        # 空内容仍是 schema，不是 truncated


# ---------------------------------------------------------------------------
# T4-4 / T4-5 数据结构与协议
# ---------------------------------------------------------------------------


def test_toolspec_is_frozen_and_typed():
    spec = p.ToolSpec(name="t", description="d", parameters={"type": "object"})
    assert (spec.name, spec.description, spec.parameters) == (
        "t", "d", {"type": "object"})
    with pytest.raises(AttributeError):   # frozen dataclass：赋属性即抛
        spec.name = "other"          # 防止跨轮被就地改
    # 中性形态：不带任何一家的包装字段
    assert "input_schema" not in spec.__dict__


def test_toolchatresult_defaults():
    r = p.ToolChatResult()
    assert r.final is None and r.turns == 0 and r.trace == []
    assert isinstance(r.usage, p.ChatUsage)
    assert r.error is None and r.error_kind is None and r.stop_reason == ""
    assert not r.ok                    # 没有 final 就不算成功（防静默成功）
    assert p.ToolChatResult(final={"a": 1}).ok


def test_stop_reasons_constants():
    assert p.STOP_ALL_HIT == "all_hit"
    assert p.STOP_MAX_TURNS == "max_turns"
    assert p.STOP_ERROR == "error"
    assert p.STOP_REASONS == {"all_hit", "max_turns", "error"}


@pytest.mark.parametrize("cls", [p.ClaudeProvider, p.ChatGptProvider])
def test_both_providers_satisfy_tool_provider(cls):
    """T4-5：两个实现类都满足 ``ToolProvider`` 协议。"""
    assert isinstance(cls(_cfg("claude")), p.ToolProvider)
    assert not isinstance(object(), p.ToolProvider)


# ---------------------------------------------------------------------------
# T4-8 报文形状断言（最重要）
# ---------------------------------------------------------------------------


def test_claude_round2_message_shape_and_id_correlation(rec):
    """★ Claude 第 2 轮的 messages 必须带 ``tool_result`` 且 id 逐字对应。

    形状（§6A.1）：
    - 第 1 轮响应 ``content[].tool_use.id`` = "toolu_01"
    - 第 2 轮请求 messages[1] = {role: assistant, content: [tool_use...]}
    - 第 2 轮请求 messages[2] = {role: user, content: [tool_result...]}
      其中 ``tool_use_id`` 必须等于 ``toolu_01``，否则 Anthropic 直接 400。
    """
    r = rec([
        _Resp(200, {
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": "toolu_01", "name": "check_selectors",
                         "input": {"checks": [{"key": "e1", "selector": "div.a"}]}}],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }),
        _Resp(200, {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(
                {"results": [{"key": "e1", "selector": "div.a"}]})}],
            "usage": {"input_tokens": 20, "output_tokens": 7},
        }),
    ])
    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="sys", user="usr", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=30.0)

    assert out.ok and out.turns == 2 and out.stop_reason == "all_hit"
    assert out.final == {"results": [{"key": "e1", "selector": "div.a"}]}

    first, second = r.bodies
    assert r.urls[0].endswith("/v1/messages")
    # ① 工具声明是 input_schema（不是 function.parameters）
    assert first["tools"][0]["input_schema"] == TOOL.parameters
    assert "function" not in first["tools"][0]
    assert first["tools"][0]["name"] == "check_selectors"
    # ② 第 1 轮只有一条消息：{role: user}
    assert first["messages"] == [{"role": "user", "content": "usr"}]
    # 两轮 system 一致；temperature/max_tokens 来自配置
    assert second["system"] == "sys" == first["system"]
    assert second["max_tokens"] == 1024 and second["temperature"] == 0.2

    # ③ 第 2 轮 messages 的结构
    assert len(second["messages"]) == 3
    assert second["messages"][0] == {"role": "user", "content": "usr"}
    assistant = second["messages"][1]
    assert assistant["role"] == "assistant"
    assert [b["type"] for b in assistant["content"]] == ["tool_use"]
    assert assistant["content"][0]["id"] == "toolu_01"

    back = second["messages"][2]
    assert back["role"] == "user"
    assert isinstance(back["content"], list) and len(back["content"]) == 1
    block = back["content"][0]
    assert block["type"] == "tool_result"
    # ★ 核心断言：回灌 id 与上一轮 tool_use.id 逐字对应
    assert block["tool_use_id"] == assistant["content"][0]["id"] == "toolu_01"
    assert block["is_error"] is False
    # 工具返回值序列化成字符串
    assert isinstance(block["content"], str)
    assert json.loads(block["content"])["passed"] == 1

    # usage 逐轮相加
    assert out.usage.input_tokens == 30 and out.usage.output_tokens == 12
    assert out.trace[0]["tool_calls"][0]["id"] == "toolu_01"
    assert out.trace[0]["tool_calls"][0]["input"] == {
        "checks": [{"key": "e1", "selector": "div.a"}]}


def test_chatgpt_round2_message_shape_and_id_correlation(rec):
    """★ ChatGPT 第 2 轮必须有 ``role: tool`` 且 ``tool_call_id`` 逐字对应。

    形状（§6A.1）：
    - 第 1 轮响应 ``tool_calls[0].id`` = "call_abc"
    - 第 2 轮请求 messages 里 assistant 带 ``tool_calls``，
      紧接着一条 ``{"role":"tool","tool_call_id":"call_abc"}``
    另外 **``arguments`` 是 JSON 字符串**，必须 ``json.loads`` 之后才用。
    """
    r = rec([
        _Resp(200, {"choices": [{
            "finish_reason": "tool_calls",
            "message": {
                "content": None,
                "tool_calls": [{
                    "id": "call_abc", "type": "function",
                    "function": {
                        "name": "check_selectors",
                        # ★ JSON 字符串，不是 object
                        "arguments": json.dumps(
                            {"checks": [{"key": "e1", "selector": "div.a"}]}),
                    },
                }],
            },
        }], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}),
        _Resp(200, {"choices": [{
            "finish_reason": "stop",
            "message": {"content": json.dumps(
                {"results": [{"key": "e1", "selector": "div.a"}]})},
        }], "usage": {"prompt_tokens": 20, "completion_tokens": 7}}),
    ])
    seen: list[tuple[str, dict]] = []

    def run_tool(name, args):
        seen.append((name, args))
        return {"results": [{"key": "e1", "status": "hit"}], "passed": 1}

    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="sys", user="usr", tools=[TOOL], run_tool=run_tool,
        max_turns=4, timeout=30.0)

    assert out.ok and out.turns == 2 and out.stop_reason == "all_hit"
    assert r.urls[0].endswith("/v1/chat/completions")

    first, second = r.bodies
    # ① 工具声明是 function.parameters（不是 input_schema），且 strict 合规
    fn = first["tools"][0]["function"]
    assert first["tools"][0]["type"] == "function"
    assert "parameters" in fn and "input_schema" not in fn
    assert fn["name"] == "check_selectors"
    params = fn["parameters"]
    assert params["additionalProperties"] is False
    assert params["required"] == ["checks"]
    inner = params["properties"]["checks"]["items"]
    assert inner["additionalProperties"] is False
    # ② 不强制指定某个 function（否则模型永远无法停止调用工具）
    assert first["tool_choice"] == "auto"
    # ③ 第 1 轮 messages：system + user
    assert first["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "usr"},
    ]

    # ④ 第 2 轮 messages 结构：assistant(tool_calls) + role:tool
    assert len(second["messages"]) == 4
    assistant = second["messages"][2]
    assert assistant["role"] == "assistant"
    assert assistant["tool_calls"][0]["id"] == "call_abc"
    assert assistant["tool_calls"][0]["function"]["name"] == "check_selectors"

    back = second["messages"][3]
    assert back["role"] == "tool"
    # ★ 核心断言：tool_call_id 与上一轮 tool_calls[0].id 逐字对应
    assert back["tool_call_id"] == assistant["tool_calls"][0]["id"] == "call_abc"
    assert isinstance(back["content"], str)
    assert json.loads(back["content"])["passed"] == 1
    # role=tool 的消息**不能**带 name 以外多余字段之外的东西（OpenAI 严格）
    assert set(back) == {"role", "tool_call_id", "content"}

    # ⑤ arguments 是字符串 → 已 json.loads 成 dict 再交给 run_tool
    assert seen == [("check_selectors",
                     {"checks": [{"key": "e1", "selector": "div.a"}]})]
    assert out.usage.input_tokens == 30 and out.usage.output_tokens == 12


def test_claude_protocols_do_not_leak_openai_fields(rec):
    """两协议各自的报文互不串味（一句断言能挡住整类接错）。"""
    r = rec([
        _Resp(200, {"stop_reason": "end_turn", "content": [
            {"type": "text", "text": '{"ok": 1}'}], "usage": {}}),
    ])
    p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    body = r.bodies[0]
    assert "response_format" not in body      # 那是 ChatGPT 的
    assert "input_schema" in body["tools"][0]
    assert "tool_choice" not in body          # 循环里刻意不强制


def test_chatgpt_protocols_do_not_leak_claude_fields(rec):
    r = rec([
        _Resp(200, {"choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"ok": 1}'}}], "usage": {}}),
    ])
    p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    body = r.bodies[0]
    assert "input_schema" not in body["tools"][0]
    assert "function" in body["tools"][0]
    # 循环里**不用** response_format：结构化产出靠工具或裸文本，
    # 与 chat() 那条一次性路径刻意不同（强制 json_schema 会禁掉 tool_calls）
    assert "response_format" not in body


# ---------------------------------------------------------------------------
# T4-6 / T4-7 循环行为
# ---------------------------------------------------------------------------


def test_claude_ends_in_one_turn(rec):
    r = rec([_Resp(200, {"stop_reason": "end_turn", "content": [
        {"type": "text", "text": '{"results": []}'}], "usage": {}})])
    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert out.turns == 1 and out.stop_reason == "all_hit"
    assert len(r.bodies) == 1 and out.trace[0]["tool_calls"] == []


def test_chatgpt_ends_in_one_turn(rec):
    r = rec([_Resp(200, {"choices": [{"finish_reason": "stop",
                                      "message": {"content": '{"results": []}'}}],
                            "usage": {}})])
    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert out.turns == 1 and out.stop_reason == "all_hit"
    assert len(r.bodies) == 1


def test_claude_max_turns_is_not_an_error(rec):
    """3 轮仍未给出最终答案 → ``max_turns``，**不是** error。

    §6A.3.4：到点就停，剩余条目标 ``unverified`` 落盘，不丢已拿到的成果。
    """
    reused = _Resp(200, {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "toolu_01", "name": "check_selectors",
         "input": {"checks": []}}], "usage": {"input_tokens": 1, "output_tokens": 1}})
    r = rec([reused, reused, reused])
    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=3, timeout=1.0)
    assert out.stop_reason == "max_turns"
    assert out.final is None and out.error is None and out.error_kind is None
    assert not out.ok                  # 没拿到结果，不能算成功
    assert out.turns == 3 and len(r.bodies) == 3
    assert out.usage.input_tokens == 3 and out.usage.output_tokens == 3


def test_chatgpt_max_turns_is_not_an_error(rec):
    reused = _Resp(200, {"choices": [{
        "finish_reason": "tool_calls",
        "message": {"content": None, "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "check_selectors", "arguments": "{}"}}]},
    }], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    r = rec([reused, reused, reused])
    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=3, timeout=1.0)
    assert out.stop_reason == "max_turns" and out.turns == 3
    assert out.error is None and out.final is None
    assert len(r.bodies) == 3


@pytest.mark.parametrize("provider_cls", [p.ClaudeProvider, p.ChatGptProvider])
def test_http_error_inside_loop_is_classified(rec, provider_cls):
    """循环里的 HTTP 失败 → ``error`` + 对应 ``error_kind``（不抛异常）。"""
    proto = "claude" if provider_cls is p.ClaudeProvider else "chatgpt"
    rec([_Resp(429, text="slow down")])
    out = provider_cls(_cfg(proto)).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert out.stop_reason == "error" and out.error_kind == "rate"
    assert p.ERROR_MESSAGES["rate"] in out.error
    assert out.final is None and not out.ok


@pytest.mark.parametrize("provider_cls", [p.ClaudeProvider, p.ChatGptProvider])
def test_truncation_inside_loop_is_truncated(rec, provider_cls):
    """循环里的截断同样判 ``truncated``（M5 据此减半批量重试）。"""
    proto = "claude" if provider_cls is p.ClaudeProvider else "chatgpt"
    if proto == "claude":
        data = {"stop_reason": "max_tokens", "content": [
            {"type": "text", "text": '{"results": ['}], "usage": {}}
    else:
        data = {"choices": [{"finish_reason": "length",
                             "message": {"content": '{"results": ['}}], "usage": {}}
    rec([_Resp(200, data)])
    out = provider_cls(_cfg(proto)).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert out.error_kind == "truncated" and out.error_kind != "schema"
    assert out.stop_reason == "error"


@pytest.mark.parametrize("provider_cls", [p.ClaudeProvider, p.ChatGptProvider])
def test_network_exception_inside_loop_is_network(rec, provider_cls):
    proto = "claude" if provider_cls is p.ClaudeProvider else "chatgpt"
    rec([httpx.ConnectError("refused")])
    out = provider_cls(_cfg(proto)).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert out.error_kind == "network" and "ConnectError" in out.error


@pytest.mark.parametrize("provider_cls", [p.ClaudeProvider, p.ChatGptProvider])
def test_key_never_leaks_from_tool_loop(rec, provider_cls):
    """工具循环同样必须脱敏（§8.3）：key 不进 error / trace。"""
    key = "sk-secretkey1234567890"
    proto = "claude" if provider_cls is p.ClaudeProvider else "chatgpt"
    rec([_Resp(401, text=f"bad key {key} Bearer {key}")])
    out = provider_cls(_cfg(proto)).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    blob = json.dumps({"error": out.error, "trace": out.trace}, ensure_ascii=False)
    assert key not in blob


def test_run_tool_exception_is_reported_back_to_model(rec):
    """工具自己炸了 → 收敛成 ``{"error":...}`` 回灌，且 ``is_error=True``。

    冒泡会让 M5 的整批 30 个元素全丢；回灌则让模型自己改。
    """
    def boom(name, args):
        raise RuntimeError("DOM 没了")

    r = rec([
        _Resp(200, {"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "check_selectors",
             "input": {"checks": []}}], "usage": {}}),
        _Resp(200, {"stop_reason": "end_turn", "content": [
            {"type": "text", "text": '{"ok": 1}'}], "usage": {}}),
    ])
    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=boom,
        max_turns=4, timeout=1.0)
    assert out.ok
    block = r.bodies[1]["messages"][2]["content"][0]
    assert block["is_error"] is True
    assert "DOM 没了" in json.loads(block["content"])["error"]
    assert out.trace[0]["tool_calls"][0]["is_error"] is True


def test_bad_arguments_json_is_reported_not_raised(rec):
    """OpenAI 的 ``arguments`` 不是合法 JSON → 回灌错误，不抛、不必崩整批。"""
    r = rec([
        _Resp(200, {"choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "check_selectors", "arguments": "{not json"}}]},
        }], "usage": {}}),
        _Resp(200, {"choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"ok": 1}'}}], "usage": {}}),
    ])
    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL],
        run_tool=lambda n, a: pytest.fail("arguments 坏了就不该调工具"),
        max_turns=4, timeout=1.0)
    assert out.ok
    back = r.bodies[1]["messages"][3]
    assert back["role"] == "tool" and back["tool_call_id"] == "c1"
    assert "arguments" in json.loads(back["content"])["error"]


def test_tool_args_accepts_dict_and_json_string():
    """``_tool_args`` 的三种输入（Claude 给 dict、OpenAI 给字符串）。"""
    assert p._tool_args({"a": 1}) == ({"a": 1}, "")
    assert p._tool_args('{"a": 1}') == ({"a": 1}, "")
    assert p._tool_args(None) == ({}, "")
    args, err = p._tool_args("[1,2]")
    assert args == {} and "不是 JSON 对象" in err
    args, err = p._tool_args("nope")
    assert args == {} and "不是合法 JSON" in err
    args, err = p._tool_args(5)
    assert args == {} and "类型不支持" in err


def test_final_not_json_reports_schema(rec):
    """模型说完了但给的不是 JSON → ``schema``（与 chat() 同语义）。"""
    rec([_Resp(200, {"stop_reason": "end_turn", "content": [
        {"type": "text", "text": "我觉得是第二个"}], "usage": {}})])
    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert out.error_kind == "schema" and out.stop_reason == "error"


# ---------------------------------------------------------------------------
# T4-9 chat() 回归：发出的 body 与改动前**逐字节一致**
# ---------------------------------------------------------------------------
#
# ★ 下面两个常量是**从 HEAD（fb3fb5c）版本的 chat() 实测捕获**的请求体，
#   不是手写的期望值。取法：把 HEAD 的 services_ai_provider.py 原样加载，
#   monkeypatch httpx.post，用同样输入跑一遍，把 body 用
#   ``json.dumps(sort_keys=True, ensure_ascii=True)`` 序列化存下来。
#   这样任何未知字段的增删/改名/顺序变化都会失败。

CLAUDE_BODY_GOLDEN = (
    '{"max_tokens": 1024, "messages": [{"content": "usr", "role": "user"}], '
    '"model": "test-model", "system": "sys", "temperature": 0.2, '
    '"tool_choice": {"name": "propose_locator", "type": "tool"}, '
    '"tools": [{"description": "\\u63d0\\u4ea4\\u4e00\\u6b21\\u5b9a\\u4f4d'
    '\\u63d0\\u6848\\uff08\\u552f\\u4e00\\u5141\\u8bb8\\u7684\\u4ea7\\u51fa'
    '\\u5f62\\u5f0f\\uff09", "input_schema": {"properties": {"kind": '
    '{"type": "string"}, "selector": {"type": "string"}}, "required": '
    '["kind", "selector"], "type": "object"}, "name": "propose_locator"}]}'
)

OAI_BODY_GOLDEN = (
    '{"max_tokens": 1024, "messages": [{"content": "sys", "role": "system"}, '
    '{"content": "usr", "role": "user"}], "model": "test-model", '
    '"response_format": {"json_schema": {"name": "propose_locator", "schema": '
    '{"additionalProperties": false, "properties": {"kind": {"type": "string"}, '
    '"selector": {"type": "string"}}, "required": ["kind", "selector"], '
    '"type": "object"}, "strict": true}, "type": "json_schema"}, '
    '"temperature": 0.2}'
)


def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=True)


def test_claude_chat_body_byte_identical_to_head(rec):
    """T4-9：``chat()`` 对 Claude 发出的 body 与 HEAD **逐字节一致**。"""
    r = rec([_Resp(200, {
        "model": "test-model",
        "content": [{"type": "tool_use", "name": p.TOOL_NAME,
                     "input": {"kind": "single", "selector": "#btn"}}],
        "usage": {"input_tokens": 100, "output_tokens": 20},
    })])
    out = p.create_provider(_cfg("claude")).chat(
        system="sys", user="usr", schema=SCHEMA, timeout=30.0)
    assert out.ok
    assert _canon(r.bodies[0]) == CLAUDE_BODY_GOLDEN
    assert r.urls[0] == "https://api.anthropic.com/v1/messages"
    assert r.headers[0] == {
        "x-api-key": "sk-secretkey1234567890",
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    assert r.timeouts[0] == 30.0


def test_chatgpt_chat_body_byte_identical_to_head(rec):
    """T4-9：``chat()`` 对 ChatGPT 发出的 body 与 HEAD **逐字节一致**。"""
    r = rec([_Resp(200, {
        "model": "test-model",
        "choices": [{"message": {"content": json.dumps(
            {"kind": "single", "selector": "#btn"})}}],
        "usage": {"prompt_tokens": 111, "completion_tokens": 22},
    })])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="sys", user="usr", schema=SCHEMA, timeout=30.0)
    assert out.ok
    assert _canon(r.bodies[0]) == OAI_BODY_GOLDEN
    assert r.urls[0] == "https://api.openai.com/v1/chat/completions"
    assert r.headers[0] == {
        "Authorization": "Bearer sk-secretkey1234567890",
        "content-type": "application/json",
    }


def test_chat_body_with_image_user_unchanged(rec):
    """``user`` 是 content 数组（附图）时，body 同样与 HEAD 一致。"""
    image_user = [
        {"type": "text", "text": "look"},
        {"type": "image", "source": {
            "type": "base64", "media_type": "image/jpeg", "data": "AAA"}},
    ]
    r = rec([_Resp(200, {
        "model": "test-model",
        "content": [{"type": "tool_use", "name": p.TOOL_NAME,
                     "input": {"kind": "single", "selector": "#btn"}}],
        "usage": {},
    })])
    p.create_provider(_cfg("claude")).chat(
        system="sys", user=image_user, schema=SCHEMA, timeout=30.0)
    assert r.bodies[0]["messages"] == [
        {"role": "user", "content": image_user}]


def test_chat_does_not_send_tool_loop_fields(rec):
    """★ 反向保护：``chat()`` 的 body 里不能出现工具循环才有的字段。

    将来若有人把两边的请求构造"顺手合并"，这条会先红。
    """
    r = rec([_Resp(200, {
        "choices": [{"message": {"content": '{"kind":"single","selector":"#b"}'}}],
        "usage": {},
    })])
    p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    body = r.bodies[0]
    assert "tools" not in body and "tool_choice" not in body
    assert body["response_format"]["json_schema"]["strict"] is True


def test_chat_and_chat_with_tools_have_separate_bodies(rec):
    """两条路径的 body 互相独立：``chat_with_tools`` 不改 ``_body`` 的产物。"""
    r = rec([
        _Resp(200, {"choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"ok": 1}'}}], "usage": {}}),
        _Resp(200, {"choices": [{"message": {"content":
                                             '{"kind":"single","selector":"#b"}'}}],
                    "usage": {}}),
    ])
    prov = p.create_provider(_cfg("chatgpt"))
    prov.chat_with_tools(system="s", user="u", tools=[TOOL],
                         run_tool=_run_tool_ok, max_turns=2, timeout=1.0)
    prov.chat(system="sys", user="usr", schema=SCHEMA, timeout=30.0)
    loop_body, chat_body = r.bodies
    assert _canon(chat_body) == OAI_BODY_GOLDEN       # 仍是那份 golden
    assert "tools" in loop_body and "response_format" not in loop_body


# ---------------------------------------------------------------------------
# 复核必修 1：截断检测不能抢在既有 _extract 兜底之前抛异常
# ---------------------------------------------------------------------------
#
# ★ 回归（复核者 blocker）：新插入的截断判定用 ``data.get("choices") or [{}]``，
#   那个 ``or`` 只兜住**假值**。``choices`` 是真值但非 list-of-dict 时，
#   ``_choices[0].get(...)`` 直接抛 AttributeError / TypeError / KeyError，
#   而基线靠 ``_extract`` 的 ``except (KeyError, IndexError, TypeError)`` 兜成
#   ``schema``。于是本来归 schema 的响应变成 FastAPI 500。

#: 会让「读 choices」的方式直接爆炸的畸形形状（复核者实测 6 条回归）。
BROKEN_CHOICES = [
    ({'choices': "abc"}, 'AttributeError'),
    ({'choices': 5}, 'TypeError'),
    ({'choices': 1.5}, 'TypeError'),
    ({'choices': {"a": 1}}, 'KeyError'),
    ({'choices': True}, 'TypeError'),
    ({'choices': ["x"]}, 'AttributeError'),
    ({'choices': [{"message": "str"}]}, 'TypeError'),
    ({'choices': [{"message": {"tool_calls": "x"}}]}, 'TypeError'),
]


@pytest.mark.parametrize("data,would_raise", BROKEN_CHOICES)
def test_chat_survives_malformed_choices_like_baseline(rec, data, would_raise):
    """畸形 ``choices`` 必须报 ``schema`` 且**不抛**（与 HEAD 基线一致）。"""
    rec([_Resp(200, data)])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    # 走到这里就说明没抛；断言错误分类与基线一致
    assert out.error_kind == "schema", (
        f"{data} 被归类成 {out.error_kind}（应 schema），"
        f"畸形 choices 会抛 {would_raise} 的那个坑又回来了")
    assert out.error_kind != "truncated"
    assert not out.ok


@pytest.mark.parametrize("data", [{'choices': "abc"}, {'choices': 5},
                                  {'choices': {"a": 1}}, {'choices': ["x"]},
                                  {'choices': True}])
def test_truncation_never_fires_on_malformed_choices(rec, data):
    """畸形 ``choices`` 不能被误判成 ``truncated``（那会导致无谓的减半重试）。"""
    rec([_Resp(200, data)])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind != "truncated"


def test_length_still_detected_after_hardening(rec):
    """收紧判定后，正常的 ``finish_reason == "length"`` 仍然要能判截断。"""
    rec([_Resp(200, {"choices": [{"finish_reason": "length",
                                  "message": {"content": '{"a": 1'}}], "usage": {}})])
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "truncated"


# ---------------------------------------------------------------------------
# 复核必修 2：chat_with_tools 的解包不能抛（M5 没有 try/except）
# ---------------------------------------------------------------------------
#
# ★ 后果比必修 1 更重：M5 的 run_tool_loop 按 result.ok / stop_reason 分流，
#   没有 try/except —— 这里抛出会让**整批 30 个元素**的结果全丢。


@pytest.mark.parametrize("data", [
    {'choices': "abc"},
    {'choices': 5},
    {'choices': {"a": 1}},
    {'choices': ["x"]},
    {'choices': [{"message": "str"}]},
    {'choices': [{"message": {"tool_calls": "x"}}]},
    {'usage': "bad"},
    {'choices': None},
    {},
])
def test_chat_with_tools_never_raises_on_malformed_response(rec, data):
    """九条畸形响应在 ``chat_with_tools`` 里都必须安全收敛成 schema。"""
    rec([_Resp(200, data)])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert res.stop_reason == "error"
    assert res.error_kind == "schema", (
        f"{data} 收敛成 {res.error_kind!r}，应 schema（不能抛、不能静默成功）")
    assert not res.ok


@pytest.mark.parametrize("data", [
    {'content': "abc"},
    {'content': 5},
    {'content': [1, 2]},
    {'content': [{"type": 5}]},
    {'usage': "bad"},
])
def test_claude_chat_with_tools_survives_malformed_content(rec, data):
    """Claude 侧畸形 ``content`` / ``usage`` 同样不能抛。"""
    rec([_Resp(200, data)])
    res = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert res.stop_reason == "error" and res.error_kind == "schema"


def test_malformed_usage_inside_loop_is_zeroed_not_raised(rec):
    """``usage`` 畸形时统计归 0，主流程继续（统计坏了不该毁掉整批）。"""
    r = rec([
        _Resp(200, {"choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"ok": 1}'}}],
                    "usage": "bad"}),
    ])
    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert out.ok and out.stop_reason == "all_hit"
    assert out.usage.input_tokens == 0 and out.usage.output_tokens == 0
    assert len(r.bodies) == 1


# ---------------------------------------------------------------------------
# 复核必修 3：_tool_err 的 raw 必须真的落进结果（截断诊断的唯一线索）
# ---------------------------------------------------------------------------


def test_tool_err_keeps_redacted_raw():
    """``_tool_err(raw=...)`` → ``ToolChatResult.raw``（脱敏后），不是死参数。"""
    out = p._tool_err("truncated", "输出被 max_tokens 截断",
                      raw='{"results": [sk-secretkey1234567890',
                      secrets=["sk-secretkey1234567890"])
    assert out.error_kind == "truncated"
    assert out.raw, "_tool_err 的 raw 参数又被丢掉了"
    assert "results" in out.raw             # 半截模型输出保留下来
    assert "sk-secretkey1234567890" not in out.raw
    assert "<redacted>" in out.raw


def test_truncation_inside_loop_exposes_raw_evidence(rec):
    """循环里截断时，那半截输出必须能在 ``result.raw`` 里看到。"""
    rec([_Resp(200, {"choices": [{"finish_reason": "length",
                                  "message": {"content": '{"results": [{"key": "e1"'}}],
                            "usage": {}})])
    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert out.error_kind == "truncated"
    assert "results" in out.raw, "截断证据丢了，M5 没法判断切在哪"


def test_toolchatresult_has_raw_field_defaulting_empty():
    """``raw`` 与 ``ChatResult.raw`` 对齐，默认空串。"""
    assert p.ToolChatResult().raw == ""


# ---------------------------------------------------------------------------
# 复核必修 4：run_tool 就地改 args 不得污染已发出的 assistant 轮
# ---------------------------------------------------------------------------
#
# ★ 复核者实测：工具里做 ``args["POLLUTED"]=True`` + ``args["checks"].append()``
#   之后，第 2 轮发出的 assistant 轮里 tool_use.input 被改了 ——
#   发给模型的「你自己上一轮说了什么」被工具篡改。


def test_tool_mutating_args_does_not_pollute_sent_assistant_turn(rec):
    """★ 工具就地改 args → 已发出的 assistant 轮必须保持原值。"""
    r = rec([
        _Resp(200, {"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "check_selectors",
             "input": {"checks": [{"key": "e1", "selector": "div.a"}]}}],
            "usage": {}}),
        _Resp(200, {"stop_reason": "end_turn", "content": [
            {"type": "text", "text": '{"ok": 1}'}], "usage": {}}),
    ])

    def mutating_run_tool(name, args):
        args["POLLUTED"] = True                       # 就地改顶层
        args["checks"].append({"injected": True})     # 就地改嵌套
        return {"passed": 1}

    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=mutating_run_tool,
        max_turns=2, timeout=1.0)
    assert out.ok

    assistant = r.bodies[1]["messages"][1]
    assert assistant["role"] == "assistant"
    sent_input = assistant["content"][0]["input"]
    assert sent_input == {"checks": [{"key": "e1", "selector": "div.a"}]}, (
        f"已发出的 assistant 轮被工具篡改了：{sent_input}")
    assert "POLLUTED" not in sent_input
    assert len(sent_input["checks"]) == 1
    # trace 里记的是**调用时**的入参快照，同样不该有工具注入的东西
    assert out.trace[0]["tool_calls"][0]["input"] == {
        "checks": [{"key": "e1", "selector": "div.a"}]}


def test_tool_mutating_args_does_not_pollute_offered_dict(rec):
    """不仅 messages：``_tool_args`` 对 dict 也要返回副本，不交回同一个对象。"""
    original = {"checks": [{"key": "e1"}]}
    args, err = p._tool_args(original)
    assert err == ""
    args["POLLUTED"] = True
    args["checks"].append({"injected": True})
    assert original == {"checks": [{"key": "e1"}]}, (
        f"``_tool_args`` 把同一个 dict 交出去了，调用方的入参被就地改了：{original}")


def test_chatgpt_tool_mutation_also_isolated(rec):
    """ChatGPT 侧同样不能因为工具改 args 而改动已发出的报文。"""
    r = rec([
        _Resp(200, {"choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "check_selectors",
                             "arguments": '{"checks": [{"key": "e1"}]}'}}]},
        }], "usage": {}}),
        _Resp(200, {"choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"ok": 1}'}}], "usage": {}}),
    ])

    def mutating_run_tool(name, args):
        args["POLLUTED"] = True
        return {"passed": 1}

    out = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=mutating_run_tool,
        max_turns=2, timeout=1.0)
    assert out.ok
    sent = r.bodies[1]["messages"][2]["tool_calls"][0]["function"]["arguments"]
    # arguments 是字符串，工具改不到它；这里断言"字符串仍是原来那份"
    assert sent == '{"checks": [{"key": "e1"}]}'
    assert "POLLUTED" not in sent


def test_tool_mutating_args_does_not_pollute_trace_across_turns(rec):
    """多轮时，第 1 轮 trace 的 input 不能被第 2 轮的工具再改。"""
    r = rec([
        _Resp(200, {"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "check_selectors",
             "input": {"checks": [{"key": "e1"}]}}], "usage": {}}),
        _Resp(200, {"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t2", "name": "check_selectors",
             "input": {"checks": [{"key": "e2"}]}}], "usage": {}}),
        _Resp(200, {"stop_reason": "end_turn", "content": [
            {"type": "text", "text": '{"ok": 1}'}], "usage": {}}),
    ])
    shared: list[dict] = []

    def mutating_run_tool(name, args):
        shared.append(args)          # 留住引用，稍后还能改
        return {}

    out = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=mutating_run_tool,
        max_turns=3, timeout=1.0)
    assert out.ok and out.turns == 3
    # 工具事后回头改自己拿到的对象，不能影响已经记下的 trace
    shared[0]["LATE"] = True
    shared[0]["checks"].append({"late": True})
    assert out.trace[0]["tool_calls"][0]["input"] == {"checks": [{"key": "e1"}]}
    assert out.trace[1]["tool_calls"][0]["input"] == {"checks": [{"key": "e2"}]}
    assert len(r.bodies) == 3


# ---------------------------------------------------------------------------
# 复核二轮必修：嵌套解包的兄弟字段（function）不能再逃逸
# ---------------------------------------------------------------------------
#
# ★ 回归（复核者 blocker）：上一轮的 try 只包到解包阶段（choices/message/
#   tool_calls），而**调度循环里**的嵌套解包 ``call.get("function") or {}``
#   在保护圈外。``or`` 只兜住假值 —— function 是真值但非 dict 时
#   ``fn.get(...)`` 抛 AttributeError，穿透 M5 的 run_tool_loop（无 try/except）
#   → FastAPI 500 → 整批 30 个元素结果全丢。
#
#   复核者实测：function × id 各 13 种共 169 组，GPT 侧 91 组 AttributeError；
#   Claude 侧 0 组、function 的**子字段**（arguments/name）0 组。
#   结论：只有 function 这个容器漏了。
#
# ★ 教训：加固时只想到主要路径，漏了同一结构的**兄弟字段**。
#   修法用方案 B（整个调度循环纳入同一个 try），而不是给 function 打单点补丁
#   —— 将来再加兄弟字段也不会重犯。

TRUTHY_NON_DICT = ["x", 5, 1.5, True, [1]]


def _gpt_payload_with_function(fn_value):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"id": "c1", "function": fn_value}]}}], "usage": {}}


@pytest.mark.parametrize("fv", TRUTHY_NON_DICT)
def test_malformed_function_field_converges_to_schema(rec, fv):
    """★ ``function`` 是真值但非 dict → ``schema``，且**不抛**（blocker 回归）。"""
    rec([_Resp(200, _gpt_payload_with_function(fv))])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert res.stop_reason == "error", f"function={fv!r} 没有收敛成错误"
    assert res.error_kind == "schema", (
        f"function={fv!r} 收敛成 {res.error_kind!r}，应 schema")
    assert not res.ok
    assert res.raw, "结构畸形的证据要留在 raw 里"


@pytest.mark.parametrize("fv", [None, "", 0])
def test_falsy_function_field_still_tolerated(rec, fv):
    """``function`` 是假值时仍按 ``{}`` 处理（不因加固改变既有行为）。

    ★ 钉住修复边界：只卡「真值非 dict」，假值路径保持原样 ——
      否则 ``function: null`` 这种中转站常见形态也会被判成 schema。
    """
    rec([_Resp(200, _gpt_payload_with_function(fv))])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=1, timeout=1.0)
    assert res.error_kind is None, f"function={fv!r} 被误判成 {res.error_kind!r}"
    assert res.stop_reason == "max_turns"


def test_legal_function_field_unaffected(rec):
    """合法 ``function`` dict 必须照常工作（别把好报文也判空了）。"""
    r = rec([
        _Resp(200, {"choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "check_selectors",
                "arguments": json.dumps({"checks": [{"key": "e1"}]})}}]}}],
            "usage": {}}),
        _Resp(200, {"choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"ok": 1}'}}], "usage": {}}),
    ])
    seen: list[tuple[str, dict]] = []

    def run_tool(name, args):
        seen.append((name, args))
        return {"passed": 1}

    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=run_tool,
        max_turns=2, timeout=1.0)
    assert res.ok and res.turns == 2
    assert seen == [("check_selectors", {"checks": [{"key": "e1"}]})]
    assert len(r.bodies) == 2


@pytest.mark.parametrize("bad_id", ["x", 5, 1.5, True, [1], {"a": 1}, None, ""])
def test_malformed_tool_call_id_never_raises(rec, bad_id):
    """``id`` 畸形**不逃逸**（复核者实测确认），用断言钉住这个"干净"。

    纯取值字段：畸形 id 不影响流程，关键是**不许抛**。
    ``max_turns=1`` 让它只跑一轮（这一轮有 tool_calls 但轮数用完）→ max_turns。
    """
    rec([_Resp(200, {"choices": [{"finish_reason": "tool_calls", "message": {
        "tool_calls": [{"id": bad_id, "function": {
            "name": "check_selectors", "arguments": "{}"}}]}}], "usage": {}})])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=1, timeout=1.0)
    assert res.error_kind is None, f"id={bad_id!r} 被误判成 {res.error_kind!r}"
    assert res.stop_reason == "max_turns", f"id={bad_id!r} 意外中断"


@pytest.mark.parametrize("field", ["id", "name", "text", "extra"])
@pytest.mark.parametrize("bad", ["x", 5, [1], {"a": 1}, None])
def test_claude_block_field_malformation_never_raises(rec, field, bad):
    """Claude 侧 content block 的兄弟字段畸形同样不许抛（守护它的"干净"）。"""
    block = {"type": "tool_use", "id": "t1", "name": "check_selectors",
             "input": {"checks": []}}
    block[field] = bad
    rec([_Resp(200, {"stop_reason": "tool_use", "content": [block], "usage": {}})])
    res = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=1, timeout=1.0)
    assert res.error_kind is None, (
        f"claude {field}={bad!r} 被误判成 {res.error_kind!r}")
    assert res.stop_reason == "max_turns"


@pytest.mark.parametrize("bad_input", ["x", 5, [1], {"a": 1}, None])
def test_claude_malformed_input_never_raises(rec, bad_input):
    """Claude 的 ``input`` 畸形时 ``_tool_args`` 收敛，不抛。"""
    rec([_Resp(200, {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t1", "name": "check_selectors",
         "input": bad_input}], "usage": {}})])
    res = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=1, timeout=1.0)
    assert res.error_kind is None, f"input={bad_input!r} 被误判成 {res.error_kind!r}"


def test_tool_calls_element_not_dict_is_filtered_not_fatal(rec):
    """``tool_calls`` 里混入非 dict 元素 → 被过滤，不抛。

    全被过滤后等于"没有工具调用"，于是按终止处理（内容是空的、不是 JSON）
    → schema。关键是不抛。
    """
    rec([_Resp(200, {"choices": [{"finish_reason": "tool_calls", "message": {
        "tool_calls": ["x", 5, None]}}], "usage": {}})])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert res.error_kind == "schema"
    assert res.stop_reason == "error"


def test_malformed_function_on_second_turn_keeps_first_turn_trace(rec):
    """第 2 轮才出现畸形 function：报 schema，且**第 1 轮的 trace 不丢**。

    ★ 这条守的是"别因为新代码出错就把已拿到的成果全扔了"（§6A.3.1 超限处理
      同一精神：剩余条目标 unverified 落盘，不丢弃部分成果）。
    """
    rec([
        _Resp(200, {"choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "check_selectors", "arguments": "{}"}}]}}], "usage": {}}),
        _Resp(200, _gpt_payload_with_function("not-a-dict")),
    ])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=3, timeout=1.0)
    assert res.error_kind == "schema"
    assert res.turns == 2
    assert len(res.trace) == 1, "第 1 轮的 trace 不该因为第 2 轮畸形而丢"
    assert res.trace[0]["turn"] == 1
    assert res.trace[0]["tool_calls"][0]["id"] == "c1"


# ---------------------------------------------------------------------------
# 复核三轮必修：顶层 JSON **非对象**必须被显式锁住
# ---------------------------------------------------------------------------
#
# ★ 缺口（复核者 blocker 级测试缺口）：``resp.json()`` 可以合法返回
#   ``[]`` / ``"x"`` / ``5`` / ``true`` / ``null``。代码行为**当时是对的**
#   （靠 except 元组里的 AttributeError 兜住），但**一条测试都没有**：
#   此前所有用例的顶层都是 dict（``{'choices': "abc"}``），而 ``_Resp``
#   直接返回那个 dict，根本造不出"顶层非对象"。
#
#   复核者实测：把外层 except 收窄成 ``except (TypeError,)`` 之后，
#   149 个测试**全绿**，而真实行为已经抛 AttributeError 逃出。
#   也就是说保护完全依赖"没人动 except 元组"这一假设。
#
#   修法两条都做：
#   A. 加 ``_json_object()`` 结构守卫（不依赖异常路径）；
#   B. 补这一组测试（唯一验收标准：收窄 except 后必须变红）。

#: 合法的非对象 JSON —— ``json.loads`` 都成功，但都不是 dict。
NON_DICT_JSON = [b"[]", b"[1]", b'"x"', b"5", b"true", b"null", b"0", b'""']


@pytest.mark.parametrize("raw", NON_DICT_JSON, ids=lambda b: b.decode())
def test_chatgpt_chat_with_tools_never_raises_on_non_dict_top_level(rec, raw):
    """★ 顶层非对象 → ``("error", "schema")``，**绝不抛**（两协议各一组）。"""
    rec([_RawResp(raw)])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert res.stop_reason == "error", f"{raw!r} 没有收敛成错误"
    assert res.error_kind == "schema", (
        f"{raw!r} 收敛成 {res.error_kind!r}，应 schema")
    assert not res.ok
    assert res.raw, "结构畸形的证据要留在 raw 里"


@pytest.mark.parametrize("raw", NON_DICT_JSON, ids=lambda b: b.decode())
def test_claude_chat_with_tools_never_raises_on_non_dict_top_level(rec, raw):
    """Claude 侧同样：顶层非对象 → schema，不抛。"""
    rec([_RawResp(raw)])
    res = p.ClaudeProvider(_cfg("claude")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=2, timeout=1.0)
    assert res.stop_reason == "error", f"{raw!r} 没有收敛成错误"
    assert res.error_kind == "schema", (
        f"{raw!r} 收敛成 {res.error_kind!r}，应 schema")
    assert not res.ok


@pytest.mark.parametrize("raw", NON_DICT_JSON, ids=lambda b: b.decode())
def test_non_dict_top_level_does_not_consume_extra_turns(rec, raw):
    """顶层非对象是**致命**的：第 1 轮就该停，不能白烧后续轮次的钱。"""
    r = rec([_RawResp(raw)])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=4, timeout=1.0)
    assert res.turns == 1, f"{raw!r} 用掉了 {res.turns} 轮"
    assert len(r.bodies) == 1


def test_json_object_helper_contract():
    """``_json_object`` 的直接契约：只有 dict 才算对象。"""
    assert p._json_object({"a": 1}) == {"a": 1}
    assert p._json_object({}) == {}
    for not_object in ([], [1], "x", 5, 1.5, True, None, b"x", (1,)):
        assert p._json_object(not_object) is None, (
            f"{not_object!r} 被误判成 JSON 对象")


@pytest.mark.parametrize("raw", [b"[]", b"null", b'"x"'])
def test_non_dict_top_level_on_second_turn_keeps_trace(rec, raw):
    """第 2 轮才变成顶层非对象：报 schema，第 1 轮成果不丢。"""
    rec([
        _Resp(200, {"choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "check_selectors", "arguments": "{}"}}]}}], "usage": {}}),
        _RawResp(raw),
    ])
    res = p.ChatGptProvider(_cfg("chatgpt")).chat_with_tools(
        system="s", user="u", tools=[TOOL], run_tool=_run_tool_ok,
        max_turns=3, timeout=1.0)
    assert res.error_kind == "schema"
    assert res.turns == 2
    assert len(res.trace) == 1 and res.trace[0]["turn"] == 1


#: chat_with_tools 的结构解包保护区必须覆盖的异常类型。
#:
#: ★ 这不是"风格检查"，是**契约的组成部分**：``chat_with_tools`` 的最高优先级
#:   契约是"永不抛异常"（M5 的 run_tool_loop 没有 try/except，一抛整批 30 个
#:   元素全丢）。而畸形 JSON 的结构错误会以 AttributeError（list/str 上 .get）、
#:   TypeError（对 int 下标）、KeyError（dict 取不存在的 key）、IndexError
#:   （空 list 取 [0]）四种形态出现 —— 少任何一个都是缺口。
#:
#:   复核者实测：把这里收窄成 ``except (TypeError,)`` 后，此前 149 个测试全绿，
#:   而真实行为已经抛 AttributeError 逃出。有了 `_json_object` 守卫之后，
#:   单收窄 except 会被守卫掩盖（守卫生效），所以这条元测试直接钉住
#:   "两者至少有一个是完整的"：**要么守卫在，要么 except 宽**，不能都没有。
REQUIRED_STRUCT_EXCEPTIONS = ("AttributeError", "TypeError", "KeyError", "IndexError")

_STRUCT_GUARD = 'if _json_object(data) is None:'


def _chat_with_tools_sources() -> dict[str, str]:
    """取两个 chat_with_tools 的源码文本（按 class 名索引）。"""
    import inspect
    return {
        "ClaudeProvider": inspect.getsource(p.ClaudeProvider.chat_with_tools),
        "ChatGptProvider": inspect.getsource(p.ChatGptProvider.chat_with_tools),
    }


@pytest.mark.parametrize("cls_name", ["ClaudeProvider", "ChatGptProvider"])
def test_struct_protection_has_both_guard_and_wide_except(cls_name):
    """★ 结构保护必须是**双保险**：``_json_object`` 守卫 **且** 宽 ``except``。

    ★ 为什么要"两者都要"，而不是"两者有其一"：
      - 只有宽 ``except``（本轮之前的写法）：顶层非对象靠异常路径兜。
        复核者实测把它收窄成 ``except (TypeError,)`` 后，**149 个测试全绿
        而真实行为已抛 AttributeError 逃出** —— 保护完全依赖"没人动
        except 元组"这个假设。这是本轮要修的缺口。
      - 只有守卫：``data`` 是 dict 之后、更深层（function / blocks /
        tool_calls[i]）的畸形仍要靠 except 兜；那些是**同一性质**的解包，
        上一轮的 blocker 正是它们。

      所以两条防线都必须在位，任何一条被单独移除都要有测试尖叫。
      这条测试就是为"未来某次收窄/删除"准备的绊脚线。
    """
    src = _chat_with_tools_sources()[cls_name]
    has_guard = _STRUCT_GUARD in src

    import re as _re
    # ★ 只认**结构解包保护区**那一个 except：chat_with_tools 里还有 HTTP 网络
    #   错误的 except（httpx.HTTPError / InvalidURL / UnicodeEncodeError /
    #   ValueError），它不是结构保护，不能拿来充数。特征：以 `as exc:` 结尾
    #   且元组里含结构异常名。
    struct_excepts = []
    for m in _re.finditer(r"except \(([^)]*)\) as exc:", src):
        names = {n.strip() for n in m.group(1).split(",")}
        if names & set(REQUIRED_STRUCT_EXCEPTIONS):
            struct_excepts.append(names)
    assert struct_excepts, (
        f"{cls_name} 里找不到结构解包保护区（含 "
        f"{list(REQUIRED_STRUCT_EXCEPTIONS)} 的 except）")

    problems = []
    if not has_guard:
        problems.append(
            "缺 _json_object 守卫：顶层非对象 JSON（[] / \"x\" / 5 / null）"
            "会依赖 except 元组的宽度，一旦被收窄就重新逃逸")
    for covered in struct_excepts:
        missing = set(REQUIRED_STRUCT_EXCEPTIONS) - covered
        if missing:
            problems.append(
                f"结构 protect 的 except 只覆盖 {sorted(covered)}，"
                f"缺 {sorted(missing)}：深层结构畸形（list/str 上 .get、"
                f"int 下标、空 list 取 [0]）会穿透到 M5 → 整批 30 个元素全丢")
    assert not problems, f"{cls_name}: " + "；".join(problems)


@pytest.mark.parametrize("cls_name", ["ClaudeProvider", "ChatGptProvider"])
def test_top_level_guard_precedes_first_data_get(cls_name):
    """守卫必须出现在**第一个** ``data.get(...)`` 之前，不能是马后炮。"""
    src = _chat_with_tools_sources()[cls_name]
    guard_at = src.find(_STRUCT_GUARD)
    first_get = src.find('data.get(')
    assert guard_at >= 0, f"{cls_name} 缺 _json_object 守卫"
    assert first_get >= 0
    assert guard_at < first_get, (
        f"{cls_name} 的守卫在第 {guard_at} 字符、第一个 data.get 在第 "
        f"{first_get} 字符 —— 守卫必须在前面，否则已经抛了")
