"""M5 两阶段回归测试：模型有工具就无限调用时的兜底。

背景（真实缺陷）：``deepseek-v4-flash`` 有 tools 可用时**从不主动给最终答案**，
一直调 ``check_selectors``。实测 ``max_turns`` 提到 4 仍然是 4 轮全 ``tool_calls``、
``final`` 恒空，26 个元素全落 unverified（页面显示「AI 生成 0 个」）。

v3 §6A.1「不强制 ``tool_choice`` 让模型能提前给答案」的前提对这个模型不成立。

修法：两阶段 —— 第 1 阶段给 tools 跑一次工具往返，之后改用**不带 tools** 的
``provider.chat()`` 把最终答案逼出来。
"""
from __future__ import annotations

import lxml.html
import pytest

from traceview.api import services_ai_suggest as S
from traceview.api.services_ai_provider import (
    STOP_MAX_TURNS,
    ChatResult,
    ChatUsage,
    ToolChatResult,
)
from traceview.view.dom_lxml import DomTree

#: 与 ``test_ai_suggest_loop.py`` 同一份最小页面：8 个 ``div[title]``，
#: ``title`` 各自唯一 —— 这样 ``check_selectors`` 能真的判出 hit。
_HTML = """<html><body>
<div title="T1" class="a">一</div>
<div title="T2" class="a">二</div>
<div title="T3" class="a">三</div>
<div title="T4" class="a">四</div>
<div title="T5" class="a">五</div>
<div title="T6" class="a">六</div>
<div title="T7" class="a">七</div>
<div title="T8" class="a">八</div>
</body></html>"""


@pytest.fixture()
def tree() -> DomTree:
    return DomTree(lxml.html.fromstring(_HTML))


@pytest.fixture()
def targets(tree) -> dict:
    return {f"e{i + 1}": tree.css(f'div[title="T{i + 1}"]')[0] for i in range(8)}


class _LoopingProvider:
    """模拟「有 tools 就一直调、没 tools 才给答案」的模型。"""

    def __init__(self, *, final_results, tool_hits=None):
        self.final_results = final_results
        self.tool_hits = tool_hits or []
        self.tool_calls = 0
        self.chat_calls = 0
        self.chat_users: list[str] = []
        self.chat_systems: list[str] = []

    # ---- 第 1 阶段：永远调工具，从不给 final ----
    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        self.tool_calls += 1
        run_tool("check_selectors", {"checks": self.tool_hits})
        return ToolChatResult(
            final=None,
            turns=1,
            trace=[{"turn": 1, "tool_calls": self.tool_hits, "usage": {}}],
            usage=ChatUsage(input_tokens=10, output_tokens=5),
            stop_reason=STOP_MAX_TURNS,
        )

    # ---- 第 2 阶段：不给 tools，必须给答案 ----
    def chat(self, *, system, user, schema, timeout):
        self.chat_calls += 1
        self.chat_users.append(user)
        self.chat_systems.append(system)
        return ChatResult(
            content={"results": self.final_results},
            raw="{}",
            usage=ChatUsage(input_tokens=7, output_tokens=3),
        )


def _ident(key: str) -> str:
    """`e3` -> `div[title="T3"]`（与 _HTML 对应）。"""
    return f'div[title="T{key[1:]}"]'


def _el(key, sel):
    return {"key": key, "identity_sel": sel, "tag": "div", "text": "",
            "frontend_candidates": []}


def test_looping_provider_still_produces_results(tree, targets):
    """核心回归：有工具就无限调用的模型，两阶段后仍能产出结果。

    ★ 这是真实缺陷的复现。改造前：``accepted`` 为空、全部 unverified。
    """
    key = next(iter(targets))
    ident = _ident(key)
    provider = _LoopingProvider(final_results=[
        {"key": key, "selector": _ident(key), "kind": "css", "why": "ok"},
    ], tool_hits=[{"key": key, "selector": "div"}])

    out = S.run_tool_loop(
        [_el(key, ident)], tree, targets,
        provider=provider, max_turns=2, tool_turns=1, timeout=5,
    )

    assert provider.tool_calls >= 1, "第 1 阶段没跑工具"
    assert provider.chat_calls >= 1, "没走第 2 阶段（chat）"
    assert out["accepted"], f"两阶段后仍无成果：{out}"
    assert out["stop_reason"] == S.STOP_ALL_HIT


def test_second_phase_prompt_carries_system_instruction(tree, targets):
    """第 2 阶段的 system 必须明确「不要再调用工具」。"""
    key = next(iter(targets))
    provider = _LoopingProvider(final_results=[
        {"key": key, "selector": _ident(key), "kind": "css", "why": "ok"},
    ])

    S.run_tool_loop([_el(key, _ident(key))], tree, targets,
                    provider=provider, max_turns=2, tool_turns=1, timeout=5)

    assert provider.chat_systems, "没调用 chat()"
    assert "不要再调用任何工具" in provider.chat_systems[0]


def test_second_phase_prompt_contains_failure_feedback(tree, targets):
    """第 2 阶段要把第 1 阶段的失败明细带进 user prompt，否则模型不知道改什么。"""
    key = next(iter(targets))
    provider = _LoopingProvider(
        final_results=[{"key": key, "selector": _ident(key), "kind": "css", "why": "ok"}],
        tool_hits=[{"key": key, "selector": "div"}],   # 故意给一个会 multi 的
    )

    S.run_tool_loop([_el(key, _ident(key))], tree, targets,
                    provider=provider, max_turns=2, tool_turns=1, timeout=5)

    assert provider.chat_users, "没调用 chat()"
    # 重试轮模板里有「未通过校验」/失败明细
    assert ("未通过" in provider.chat_users[0]
            or "失败" in provider.chat_users[0]
            or key in provider.chat_users[0])


def test_provider_without_chat_degrades_gracefully(tree, targets):
    """极简假 provider（没有 chat）→ 退回改造前行为，不抛异常。

    ★ 向后兼容：既有测试里的假 provider 大多只实现 ``chat_with_tools``。
      两阶段是**增量**能力，不能因此让它们全部失效。
    """
    key = next(iter(targets))

    class _NoChat:
        def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
            return ToolChatResult(
                final=None, turns=1, trace=[], usage=ChatUsage(),
                stop_reason=STOP_MAX_TURNS,
            )

    out = S.run_tool_loop([_el(key, _ident(key))], tree, targets,
                          provider=_NoChat(), max_turns=2, tool_turns=1, timeout=5)
    # 不抛、且剩余全部 unverified（不丢）
    assert out["stop_reason"] == S.STOP_MAX_TURNS
    assert out["unverified_keys"] == [key]


def test_second_phase_error_becomes_stop_error(tree, targets):
    """第 2 阶段 ``chat()`` 报错 → 整体 STOP_ERROR，剩余 unverified（不丢）。"""
    key = next(iter(targets))

    class _FailChat(_LoopingProvider):
        def chat(self, *, system, user, schema, timeout):
            return ChatResult(content=None, raw="", error="boom", error_kind="upstream")

    out = S.run_tool_loop([_el(key, _ident(key))], tree, targets,
                          provider=_FailChat(final_results=[]),
                          max_turns=2, tool_turns=1, timeout=5)

    assert out["stop_reason"] == S.STOP_ERROR
    assert out["error_kind"] == "upstream"
    assert out["unverified_keys"] == [key]


def test_compliant_provider_never_reaches_second_phase(tree, targets):
    """★ 回归：模型第 1 轮就给 final（Claude 风格）→ 不走第 2 阶段。

    两阶段不能把「本来就能正常收敛」的模型拖慢一倍。
    """
    key = next(iter(targets))

    class _Compliant:
        def __init__(self):
            self.chat_calls = 0

        def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
            return ToolChatResult(
                final={"results": [{"key": key, "selector": _ident(key),
                                    "kind": "css", "why": "ok"}]},
                turns=1, trace=[], usage=ChatUsage(),
                stop_reason=S.STOP_ALL_HIT,
            )

        def chat(self, *, system, user, schema, timeout):
            self.chat_calls += 1
            return ChatResult(content={"results": []}, raw="{}")

    p = _Compliant()
    out = S.run_tool_loop([_el(key, _ident(key))], tree, targets,
                          provider=p, max_turns=2, tool_turns=1, timeout=5)

    assert p.chat_calls == 0, "正常模型不该走第 2 阶段"
    assert out["accepted"]
