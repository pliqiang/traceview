"""``services_ai_provider``（P2-2，§8）：两协议、5 类 error_kind、usage、脱敏。

全部用 monkeypatch 替掉 ``httpx.post``，不发真实网络请求。
"""
from __future__ import annotations

import json

import httpx
import pytest

from traceview.api import services_ai_provider as p

SCHEMA = {
    "type": "object",
    "properties": {"kind": {"type": "string"}, "selector": {"type": "string"}},
    "required": ["kind", "selector"],
}


def _cfg(protocol: str, **kw) -> dict:
    base = {
        "protocol": protocol, "model": "test-model", "api_key": "sk-secretkey1234567890",
        "max_tokens": 1024, "temperature": 0.2, "base_url": "",
    }
    base.update(kw)
    return base


class _Resp:
    def __init__(self, status: int = 200, data: dict | None = None, text: str | None = None):
        self.status_code = status
        self._data = data
        self.text = text if text is not None else json.dumps(data or {}, ensure_ascii=False)

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


def _claude_ok(content: dict | None = None) -> dict:
    return {
        "model": "test-model",
        "content": [{
            "type": "tool_use", "name": p.TOOL_NAME,
            "input": content or {"kind": "single", "selector": "#btn"},
        }],
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def _oai_ok(content: dict | None = None) -> dict:
    return {
        "model": "test-model",
        "choices": [{"message": {
            "content": json.dumps(content or {"kind": "single", "selector": "#btn"}),
        }}],
        "usage": {"prompt_tokens": 111, "completion_tokens": 22},
    }


@pytest.fixture()
def no_net(monkeypatch):
    """统一拦截 httpx.post，各用例自行 setattr 返回值。"""
    calls: dict = {}

    def fake_post(url, *, json=None, headers=None, timeout=None, **kw):
        calls.update(url=url, body=json, headers=headers, timeout=timeout)
        if "exc" in calls:
            raise calls["exc"]
        return calls["resp"]

    monkeypatch.setattr(p.httpx, "post", fake_post)
    return calls


# ---------------------------------------------------------------------------
# 拼 URL / 工厂 / 解析
# ---------------------------------------------------------------------------


def test_api_url_avoids_duplicate_v1():
    assert p._api_url("https://api.deepseek.com/v1", "", "chat/completions") == \
        "https://api.deepseek.com/v1/chat/completions"
    assert p._api_url("https://api.deepseek.com", "", "chat/completions") == \
        "https://api.deepseek.com/v1/chat/completions"
    assert p._api_url("", p.DEFAULT_BASES["claude"], "messages") == \
        "https://api.anthropic.com/v1/messages"


def test_factory_rejects_unknown_protocol():
    assert isinstance(p.create_provider(_cfg("claude")), p.ClaudeProvider)
    assert isinstance(p.create_provider(_cfg("chatgpt")), p.ChatGptProvider)
    with pytest.raises(ValueError):
        p.create_provider(_cfg("gemini"))


def test_parse_json_handles_fences_and_ignores_shape():
    """provider 只抠 JSON，不代替 pydantic 校验形状。"""
    obj, reason = p._parse_json_object('```json\n{"kind":"weird"}\n```', [])
    assert reason == "" and obj == {"kind": "weird"}   # 形状不合法也照交
    obj, reason = p._parse_json_object("no json here", [])
    assert obj is None and "没有 JSON" in reason


# ---------------------------------------------------------------------------
# 两协议 happy path
# ---------------------------------------------------------------------------


def test_claude_happy_path(no_net):
    no_net["resp"] = _Resp(200, _claude_ok())
    out = p.create_provider(_cfg("claude")).chat(
        system="sys", user="usr", schema=SCHEMA, timeout=30.0)
    assert out.ok and out.content["selector"] == "#btn"
    assert out.usage.input_tokens == 100 and out.usage.output_tokens == 20
    assert out.usage.model == "test-model"
    assert no_net["url"].endswith("/v1/messages")
    body = no_net["body"]
    assert body["tool_choice"] == {"type": "tool", "name": p.TOOL_NAME}
    assert body["tools"][0]["name"] == p.TOOL_NAME
    assert no_net["headers"]["x-api-key"] == "sk-secretkey1234567890"
    assert no_net["timeout"] == 30.0


def test_chatgpt_happy_path(no_net):
    no_net["resp"] = _Resp(200, _oai_ok())
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="sys", user="usr", schema=SCHEMA, timeout=30.0)
    assert out.ok and out.content["selector"] == "#btn"
    assert out.usage.input_tokens == 111 and out.usage.output_tokens == 22
    assert no_net["url"].endswith("/v1/chat/completions")
    body = no_net["body"]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert no_net["headers"]["Authorization"].startswith("Bearer ")


def test_chatgpt_schema_is_strict_compliant(no_net):
    """★ 发给 OpenAI 的 schema 必须满足 strict 模式的两条硬性前置。

    回归（本次评审发现，blocker）：原先原样透传
    ``Proposal.model_json_schema()``，而它 ``required`` 只有
    ``["kind","why"]``（其余 5 个字段有默认值）、``additionalProperties``
    干脆不出现 —— OpenAI 直接 400 ``Invalid schema for response_format``，
    也就是 ``protocol=chatgpt`` 的**每一次**实盘调用都失败。
    单测全是 mock，所以一条都没测出来。

    旧断言 ``assert schema == SCHEMA`` 恰恰把"未适配"固化成了期望行为。
    """
    no_net["resp"] = _Resp(200, _oai_ok())
    p.create_provider(_cfg("chatgpt")).chat(
        system="sys", user="usr", schema=SCHEMA, timeout=30.0)
    sent = no_net["body"]["response_format"]["json_schema"]["schema"]

    def check(node, path="root"):
        if not isinstance(node, dict):
            return
        if "properties" in node:
            props = set(node["properties"])
            req = set(node.get("required") or [])
            assert node.get("additionalProperties") is False, (
                f"{path} 缺 additionalProperties:false，OpenAI 会 400")
            assert props == req, (
                f"{path} 的 required 未覆盖全部 properties，缺 {sorted(props - req)}")
        for key, sub in node.items():
            if key in ("properties", "$defs"):
                for name, child in (sub or {}).items():
                    check(child, f"{path}.{name}")
            elif key == "items":
                check(sub, f"{path}[]")

    check(sent)

    # ★ 上面那个 SCHEMA 是手写的最小样例（全字段 required），
    #   要验证"可选字段放宽成 null / 必填字段不放宽"，用真实的
    #   proposal_schema() 才有可选字段（selector 等 5 个有默认值）。
    from traceview.api.services_ai_contract import proposal_schema

    real_sent = p.to_strict_schema(proposal_schema())
    check(real_sent)
    assert real_sent["properties"]["kind"]["type"] != ["string", "null"], (
        "kind 是必填字段，不该被放宽成可 null")
    assert "null" in real_sent["properties"]["selector"]["type"], (
        "selector 是可选字段，strict 模式下必须放宽成可 null")
    assert "null" in real_sent["properties"]["members"]["type"]
    # 原 schema 未被就地改动（Claude 仍用通用形态）
    assert proposal_schema().get("additionalProperties") is None


def test_claude_falls_back_to_text_then_reports_schema_error(no_net):
    """模型没走 tool_use 且文本不是 JSON → schema 错误，不伪装成功。"""
    no_net["resp"] = _Resp(200, {"content": [{"type": "text", "text": "我觉得是第二个"}],
                                 "usage": {}})
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert not out.ok and out.error_kind == "schema"


# ---------------------------------------------------------------------------
# 5 类 error_kind（§8.3）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status,expected", [
    (401, "auth"), (403, "auth"), (429, "rate"),
    (500, "upstream"), (503, "upstream"),
])
def test_http_status_maps_to_error_kind(no_net, status, expected):
    no_net["resp"] = _Resp(status, text="upstream failure")
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == expected and not out.ok
    assert p.ERROR_MESSAGES[expected] in out.error


@pytest.mark.parametrize("status", [400, 404, 413, 422])
def test_config_errors_are_not_reported_as_upstream(no_net, status):
    """★ 4xx（400/404/413/422）是**我们发错请求**，不能报成"上游不可用，稍后重试"。

    回归（本次评审发现，high）：旧实现把除 401/403/429/5xx 外的一切都归
    ``upstream``，文案是"上游不可用，稍后重试"。而 400 的典型成因是
    schema 不被 strict 接受、model 名写错、中转不支持 response_format；
    404 是 base_url 路径错 —— 重试永远不会成功。用户照文案重试只是浪费钱，
    还掩盖了真正的配置问题。
    """
    no_net["resp"] = _Resp(status, text="some config problem")
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "bad_request", (
        f"{status} 被归类成 {out.error_kind}，会让用户去重试一个必然失败的操作")
    assert out.error_kind != "upstream"
    assert "重试" in out.error and "检查" in out.error


def test_bad_request_maps_to_422_not_502():
    """``bad_request`` → HTTP 422 + ai_config_error（不是 502 upstream_error）。"""
    from traceview.api import services_ai_contract as contract

    res = p.ChatResult(content=None, raw="", usage=p.ChatUsage(),
                       error="请求被拒绝｜HTTP 400", error_kind="bad_request")
    err = contract.for_chat_result(res)
    assert err.status == 422
    assert err.error == "ai_config_error"

    # 真正的上游故障仍是 502
    res2 = p.ChatResult(content=None, raw="", usage=p.ChatUsage(),
                        error="上游不可用｜HTTP 503", error_kind="upstream")
    err2 = contract.for_chat_result(res2)
    assert err2.status == 502 and err2.error == "upstream_error"


def test_temperature_zero_is_not_silently_changed():
    """★ 显式 ``temperature: 0``（确定性输出）必须原样保留。

    回归：``float(cfg.get("temperature") or 0.2)`` —— 0 是 falsy，
    于是"要求确定性"被静默改成 0.2，输出不再可复现。
    """
    prov = p.create_provider({**_cfg("claude"), "temperature": 0})
    assert prov.temperature == 0.0, f"temperature 被改成了 {prov.temperature}"
    # 缺省时仍用 0.2
    assert p.create_provider(_cfg("claude")).temperature == 0.2


def test_quota_keyword_maps_to_rate(no_net):
    no_net["resp"] = _Resp(400, text="quota exceeded")
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "rate"


def test_network_error(no_net):
    no_net["exc"] = httpx.ConnectError("connection refused")
    no_net["resp"] = None
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "network" and "ConnectError" in out.error


def test_timeout_is_network(no_net):
    """超时单独确认（httpx.TimeoutException 是 RequestError 子类）。"""
    no_net["exc"] = httpx.TimeoutException("timed out")
    no_net["resp"] = None
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=0.1)
    assert out.error_kind == "network" and "TimeoutException" in out.error


def test_schema_error_on_bad_json(no_net):
    no_net["resp"] = _Resp(200, text="not json at all")
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    assert out.error_kind == "schema"


# ---------------------------------------------------------------------------
# 脱敏（§8.3）：key 永远不进 error / raw
# ---------------------------------------------------------------------------


def test_key_never_leaks_into_error_or_raw(no_net):
    key = "sk-secretkey1234567890"
    no_net["resp"] = _Resp(401, text=f"bad key {key} and Bearer {key}")
    out = p.create_provider(_cfg("claude")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    blob = json.dumps({"error": out.error, "raw": out.raw}, ensure_ascii=False)
    assert key not in blob
    assert "<redacted>" in blob or "…" in blob


def test_key_not_in_success_result(no_net):
    key = "sk-secretkey1234567890"
    no_net["resp"] = _Resp(200, _oai_ok({"kind": "single", "selector": key}))
    out = p.create_provider(_cfg("chatgpt")).chat(
        system="s", user="u", schema=SCHEMA, timeout=1.0)
    # raw 里若恰好含 key（模型把它当 selector 抄回来）也必须擦掉
    assert key not in out.raw


def test_redact_helper():
    assert p.redact("Bearer abcdefghijklmnop", []) == "Bearer <redacted>"
    assert p.redact("x sk-abcdefghijklmnop y", []) == "x sk-…<redacted> y"
    assert "secretkey1234567890" not in p.redact(
        "sk-secretkey1234567890", ["sk-secretkey1234567890"])
