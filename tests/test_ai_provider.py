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
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert no_net["headers"]["Authorization"].startswith("Bearer ")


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
