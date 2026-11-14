"""``run_tool_loop``：多轮循环的**四个控制点**（T5-8）。

这是本模块风险最高的地方。四个点任何一个写错，整个功能就废了，所以每一点
都有**独立**测试（不是只测"跑通"）：

1. 每轮只把 ``failed`` 推进下一轮（已 hit 的**锁定**，不会被模型改坏）
2. 停止由**服务端**判（``passed == len(pending)``），不听模型自述
3. ``max_turns`` 是硬闸 → 剩余标 ``unverified_keys``（**不是丢弃**）
4. ``give_up_keys`` 从 pending 移除

外加语义 1 的另一半：provider 侧 ``max_turns``（``ok=False`` 且 ``error=None``）
**不是错误**，不能当失败处理。

测试用假 provider（不碰 HTTP），树用一棵 8 个 ``file-name`` 兄弟的小页面 ——
那正是真实归档里最需要 AI 区分的场景。
"""
from __future__ import annotations

import lxml.html
import pytest

from traceview.api import services_ai_suggest as suggest
from traceview.api.services_ai_provider import (
    STOP_ALL_HIT,
    STOP_ERROR,
    STOP_MAX_TURNS,
    ChatUsage,
    ToolChatResult,
)
from traceview.view.dom_lxml import DomTree

#: 8 个 ``div.file-name`` 兄弟，title 各不相同（真实归档 `4c9bc87e153fee76` 的形状）。
#: ``div.file-name`` 会命中 8 个 → 朴素写法必然 multi，必须用中文 title 才能区分。
_TITLES = ["信创V8", "开放平台", "License平台", "服务平台", "其他版本", "正式环境",
           "测试环境", "预发环境"]
_HTML = "<html><body><div id='page-left'>{}</div></body></html>".format(
    "".join(f'<div class="file-name" title="{t}">{t}</div>' for t in _TITLES)
)


@pytest.fixture()
def tree() -> DomTree:
    return DomTree(lxml.html.fromstring(_HTML))


@pytest.fixture()
def targets(tree) -> dict:
    """``{key: 元素}``，key 是 ``e1..e8``（与前端 ``${regionId}:${index}`` 同形状）。"""
    return {
        f"e{i + 1}": tree.css(f'div[title="{title}"]')[0]
        for i, title in enumerate(_TITLES)
    }


def _batch(n: int = 8) -> list[dict]:
    return [
        {
            "key": f"e{i + 1}",
            "identity_sel": f'div[title="{_TITLES[i]}"]',
            "tag": "div",
            "text": _TITLES[i],
        }
        for i in range(n)
    ]


def _good(key: str, title: str) -> dict:
    return {"key": key, "selector": f'div[title="{title}"]', "kind": "css", "why": ""}


class _Scripted:
    """按脚本逐轮返回结果的假 provider。

    脚本里每个元素是某轮的 ``final``（``None`` 表示 provider 内部轮数用尽），
    或一个 ``ToolChatResult``（用于模拟 error / 特殊 stop_reason）。
    """

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.calls: list[dict] = []

    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        self.calls.append({"system": system, "user": user, "tools": tools,
                           "max_turns": max_turns})
        if not self.script:
            return ToolChatResult(final=None, turns=0, stop_reason=STOP_MAX_TURNS)
        step = self.script.pop(0)
        if isinstance(step, ToolChatResult):
            return step
        if step is None:
            return ToolChatResult(final=None, turns=max_turns, stop_reason=STOP_MAX_TURNS)
        return ToolChatResult(
            final=step, turns=1, stop_reason=STOP_ALL_HIT, usage=ChatUsage(10, 5, "m")
        )


# ---------------------------------------------------------------------------
# 控制点 2：2 轮全 hit → turns == 2、stop_reason == all_hit
# ---------------------------------------------------------------------------


def test_two_rounds_all_hit(tree, targets):
    """第 1 轮 5 好 + 3 个会 multi 的；第 2 轮把那 3 个改对 → turns==2。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(5)]
    first += [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
              for i in range(5, 8)]
    second = [_good(f"e{i + 1}", _TITLES[i]) for i in range(5, 8)]
    provider = _Scripted([{"results": first}, {"results": second}])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider)

    assert out["turns"] == 2
    assert out["stop_reason"] == STOP_ALL_HIT
    assert out["unverified_keys"] == []
    assert len(out["accepted"]) == 8
    assert all(status == "hit" for status in
               (v["status"] for v in out["verdicts"].values()))


# ---------------------------------------------------------------------------
# 控制点 1：只推失败 —— 第 2 轮的 prompt 不含已通过的 key
# ---------------------------------------------------------------------------


def test_second_round_prompt_excludes_already_passed_keys(tree, targets):
    """★ 只推失败：第 2 轮 prompt **不能**含已通过的 5 个 key（否则白烧 token）。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(5)]
    first += [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
              for i in range(5, 8)]
    second = [_good(f"e{i + 1}", _TITLES[i]) for i in range(5, 8)]
    provider = _Scripted([{"results": first}, {"results": second}])

    suggest.run_tool_loop(_batch(), tree, targets, provider=provider)

    assert len(provider.calls) == 2
    round2 = provider.calls[1]["user"]
    for i in range(5):
        assert f'"e{i + 1}"' not in round2, f"第 2 轮不该含已通过的 e{i + 1}"
    for i in range(5, 8):
        assert f'"e{i + 1}"' in round2, f"第 2 轮必须含失败的 e{i + 1}"


def test_already_hit_keys_are_locked(tree, targets):
    """★ 锁定：第 2 轮若把已通过的改写坏了，最终结果**仍然是**第 1 轮那份。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(7)]
    first.append({"key": "e8", "selector": "div.file-name", "kind": "css", "why": ""})
    # 第 2 轮故意把 e1 改成会 multi 的写法（模拟模型"改坏了"）
    second = [
        {"key": "e1", "selector": "div.file-name", "kind": "css", "why": "改坏了"},
        _good("e8", _TITLES[7]),
    ]
    provider = _Scripted([{"results": first}, {"results": second}])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider)

    assert "e1" in out["accepted"]
    item, turn_used = out["accepted"]["e1"]
    assert turn_used == 1, "e1 是第 1 轮命中的，锁定后不能被第 2 轮改写"
    assert item.selector == f'div[title="{_TITLES[0]}"]'
    assert out["verdicts"]["e1"]["status"] == "hit"


# ---------------------------------------------------------------------------
# 控制点 2（反面）：模型说"完成了"但校验不过 → 继续循环
# ---------------------------------------------------------------------------


def test_model_claims_done_but_check_fails_loop_continues(tree, targets):
    """★ 服务端判停：模型每轮都声称完成（``STOP_ALL_HIT``），但 selector 过不了
    → 循环必须**继续**，直到轮数用尽。"""
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(8)]
    provider = _Scripted([{"results": bad} for _ in range(4)])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider, max_turns=4)

    assert len(provider.calls) == 4, "模型说完成但校验不过时不能停"
    assert out["stop_reason"] == STOP_MAX_TURNS
    assert sorted(out["unverified_keys"]) == [f"e{i + 1}" for i in range(8)]


def test_server_side_stop_needs_full_pass_not_partial(tree, targets):
    """7/8 通过也不算停：``passed == len(pending)`` 是全或无。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(7)]
    first.append({"key": "e8", "selector": "div.file-name", "kind": "css", "why": ""})
    provider = _Scripted([{"results": first}, {"results": first}])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider, max_turns=2)

    assert out["stop_reason"] == STOP_MAX_TURNS
    assert out["unverified_keys"] == ["e8"]


# ---------------------------------------------------------------------------
# 控制点 3：4 轮仍失败 → turns == 4、unverified_keys 正确
# ---------------------------------------------------------------------------


def test_max_turns_is_hard_stop(tree, targets):
    """★ 轮数硬闸：4 轮都错 → turns==4、stop_reason==max_turns、unverified 正确。"""
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(8)]
    provider = _Scripted([{"results": bad} for _ in range(10)])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider, max_turns=4)

    assert out["turns"] == 4
    assert out["stop_reason"] == STOP_MAX_TURNS
    assert sorted(out["unverified_keys"]) == [f"e{i + 1}" for i in range(8)]


def test_max_turns_keeps_partial_success(tree, targets):
    """★ 轮数用尽**不丢部分成果**：已 hit 的在 ``accepted`` 里，剩余才 unverified。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(5)]
    first += [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
              for i in range(5, 8)]
    provider = _Scripted([{"results": first}] + [
        {"results": [{"key": f"e{i + 1}", "selector": "div.file-name",
                      "kind": "css", "why": ""} for i in range(5, 8)]}
        for _ in range(3)
    ])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider, max_turns=4)

    assert out["stop_reason"] == STOP_MAX_TURNS
    assert sorted(out["accepted"]) == [f"e{i + 1}" for i in range(5)]
    assert sorted(out["unverified_keys"]) == ["e6", "e7", "e8"]


# ---------------------------------------------------------------------------
# 控制点 4：give_up_keys 生效
# ---------------------------------------------------------------------------


def test_give_up_keys_removed_from_pending(tree, targets):
    """★ ``give_up_keys`` 从 pending 移除：放弃的 key 不再进下一轮 prompt。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(3)]
    first += [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
              for i in range(3, 6)]
    first_result = {"results": first, "give_up_keys": ["e4", "e5"]}
    second = [_good("e6", _TITLES[5])]
    provider = _Scripted([first_result, {"results": second}])

    out = suggest.run_tool_loop(_batch(6), tree, targets, provider=provider, max_turns=4)

    assert sorted(out["gave_up"]) == ["e4", "e5"]
    assert out["stop_reason"] == STOP_ALL_HIT
    # e4/e5 既不在 accepted（没通过），也不在 unverified（模型主动放弃）
    assert "e4" not in out["accepted"] and "e5" not in out["accepted"]
    assert "e4" not in out["unverified_keys"]
    assert "e5" not in out["unverified_keys"]
    # 第 2 轮 prompt 不含放弃的 key
    round2 = provider.calls[1]["user"]
    assert '"e4"' not in round2 and '"e5"' not in round2


def test_give_up_all_pending_ends_loop_early(tree, targets):
    """放弃全部剩余 → 循环立刻停（不再空烧一轮）。"""
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(4)]
    provider = _Scripted([{"results": bad, "give_up_keys": [f"e{i + 1}" for i in range(4)]}])

    out = suggest.run_tool_loop(_batch(4), tree, targets, provider=provider, max_turns=4)

    assert len(provider.calls) == 1
    assert sorted(out["gave_up"]) == ["e1", "e2", "e3", "e4"]
    assert out["unverified_keys"] == []


def test_give_up_cannot_cancel_an_accepted_key(tree, targets):
    """已 hit 的 key 即使出现在 ``give_up_keys`` 里也不能被撤销。"""
    first = [_good("e1", _TITLES[0])]
    first.append({"key": "e2", "selector": "div.file-name", "kind": "css", "why": ""})
    provider = _Scripted([{"results": first, "give_up_keys": ["e1", "e2"]}])

    out = suggest.run_tool_loop(_batch(2), tree, targets, provider=provider)

    assert "e1" in out["accepted"], "已通过的不能被模型用 give_up 撤销"
    assert out["gave_up"] == ["e2"]


# ---------------------------------------------------------------------------
# 语义 1：provider 的 max_turns（ok=False、error=None）不是错误
# ---------------------------------------------------------------------------


def test_provider_max_turns_is_not_error(tree, targets):
    """★ ``ok=False`` 但 ``error=None`` 的轮次不能当失败：本轮跳过、外层继续。

    ★ 断言里**必须包含 ``error_kind`` 为空**：否则"把它当 STOP_ERROR"的实现
      也能通过前两条（它同样会在第 2 轮成功、turns 同样是 2），只是多写了一对
      无用的 ``error``/``error_kind``，而且 ``accepted`` 会**丢掉第 1 轮**的成果。
      下面第三个断言（``accepted`` 保留）才是真正区分两者的地方。
    """
    provider = _Scripted([
        None,                                     # provider 内部轮数用尽
        {"results": [_good(f"e{i + 1}", _TITLES[i]) for i in range(3)]},
    ])

    out = suggest.run_tool_loop(_batch(3), tree, targets, provider=provider, max_turns=4)

    assert out["stop_reason"] == STOP_ALL_HIT
    assert out["error"] == "" and out["error_kind"] == ""
    assert len(out["accepted"]) == 3
    assert out["turns"] == 2
    # ★ 第 1 轮没有产出，所以第 2 轮的 prompt 仍然要给**全部 3 个** key
    #   （把它们当成"已处理"会让这 3 个元素再也没机会被生成）。
    assert '"e1"' in provider.calls[1]["user"]
    assert '"e2"' in provider.calls[1]["user"]
    assert '"e3"' in provider.calls[1]["user"]


def test_provider_max_turns_keeps_pending_intact(tree, targets):
    """provider 轮数用尽时 **pending 不能缩小** —— 缩小就是静默丢元素。"""
    provider = _Scripted([
        None, None,                               # 连续两轮 provider 内部用尽
        {"results": [_good(f"e{i + 1}", _TITLES[i]) for i in range(2)]},
    ])

    out = suggest.run_tool_loop(_batch(2), tree, targets, provider=provider, max_turns=4)

    assert out["stop_reason"] == STOP_ALL_HIT
    assert sorted(out["accepted"]) == ["e1", "e2"]
    assert out["unverified_keys"] == []
    # 第 3 轮的 prompt 仍含全部 key
    assert '"e1"' in provider.calls[2]["user"]


def test_provider_max_turns_on_last_turn_yields_unverified_not_error(tree, targets):
    """★ 全程 provider 内部用尽 → 报 max_turns + unverified，**不是 error**。

    这是语义 1 的极端形态：``ok`` 全程为 False、``error`` 全程为 None。
    """
    provider = _Scripted([None, None, None, None])

    out = suggest.run_tool_loop(_batch(4), tree, targets, provider=provider, max_turns=4)

    assert out["stop_reason"] == STOP_MAX_TURNS
    assert out["error"] == "" and out["error_kind"] == ""
    assert sorted(out["unverified_keys"]) == ["e1", "e2", "e3", "e4"]
    assert out["accepted"] == {}


def test_provider_error_is_reported_and_keeps_partial(tree, targets):
    """真 error（STOP_ERROR）才上报；**部分成果仍在 accepted 里**。"""
    first = [_good(f"e{i + 1}", _TITLES[i]) for i in range(3)]
    first.append({"key": "e4", "selector": "div.file-name", "kind": "css", "why": ""})
    provider = _Scripted([
        {"results": first},
        ToolChatResult(final=None, turns=1, stop_reason=STOP_ERROR,
                       error="HTTP 500", error_kind="upstream"),
    ])

    out = suggest.run_tool_loop(_batch(4), tree, targets, provider=provider, max_turns=4)

    assert out["stop_reason"] == STOP_ERROR
    assert out["error_kind"] == "upstream"
    assert sorted(out["accepted"]) == ["e1", "e2", "e3"], "已通过的不该因后续失败丢失"
    assert out["unverified_keys"] == ["e4"]


# ---------------------------------------------------------------------------
# 结构容错：坏条 / 未知 key / 漏条
# ---------------------------------------------------------------------------


def test_shape_bad_item_does_not_kill_batch(tree, targets):
    """一条形状坏不毁整批：好的照样 hit，坏的留在 pending 下一轮。"""
    first = [_good("e1", _TITLES[0]), {"key": "e2", "selector": "div", "kind": "js"}]
    provider = _Scripted([{"results": first}, {"results": [_good("e2", _TITLES[1])]}])

    out = suggest.run_tool_loop(_batch(2), tree, targets, provider=provider)

    assert out["stop_reason"] == STOP_ALL_HIT
    assert sorted(out["accepted"]) == ["e1", "e2"]


def test_unknown_key_from_model_is_ignored(tree, targets):
    """模型回了一个不在批里的 key → 不算 hit，也不污染结果。"""
    first = [_good("e1", _TITLES[0]), _good("zzz", _TITLES[1])]
    provider = _Scripted([{"results": first}])

    out = suggest.run_tool_loop(_batch(1), tree, targets, provider=provider)

    assert sorted(out["accepted"]) == ["e1"]
    assert "zzz" not in out["accepted"]


def test_missing_key_stays_pending_and_is_recorded(tree, targets):
    """模型漏条 → 该 key 记进 ``missing`` 且仍留在 pending。"""
    provider = _Scripted([
        {"results": [_good("e1", _TITLES[0])]},
        {"results": [_good("e2", _TITLES[1])]},
    ])

    out = suggest.run_tool_loop(_batch(2), tree, targets, provider=provider)

    assert out["stop_reason"] == STOP_ALL_HIT
    assert "e2" in out["missing"]
    assert sorted(out["accepted"]) == ["e1", "e2"]


def test_duplicate_key_keeps_first(tree, targets):
    """同一 key 回多次 → 保留第一条。"""
    dup = _good("e1", _TITLES[0])
    dup2 = {"key": "e1", "selector": "div.file-name", "kind": "css", "why": "第二条"}
    provider = _Scripted([{"results": [dup, dup2]}])

    out = suggest.run_tool_loop(_batch(1), tree, targets, provider=provider)

    assert out["accepted"]["e1"][0].selector == f'div[title="{_TITLES[0]}"]'


def test_usage_accumulates_across_turns(tree, targets):
    """成本必须累计（账单异常时要能定位，§6A.3.5）。"""
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(8)]
    provider = _Scripted([{"results": bad} for _ in range(2)])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider, max_turns=2)

    assert out["usage"].input_tokens == 20   # 每轮 10
    assert out["usage"].output_tokens == 10  # 每轮 5


def test_trace_records_every_turn(tree, targets):
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(8)]
    provider = _Scripted([{"results": bad} for _ in range(3)])

    out = suggest.run_tool_loop(_batch(), tree, targets, provider=provider, max_turns=3)

    assert len(out["trace"]) == 3
    assert [row["turn"] for row in out["trace"]] == [0, 1, 2]
    assert all(row["proposed"] == 8 for row in out["trace"])
    assert all(row["passed"] == 0 for row in out["trace"])


def test_empty_batch_returns_all_hit_without_calling_provider(tree, targets):
    provider = _Scripted([])
    out = suggest.run_tool_loop([], tree, targets, provider=provider)
    assert out["stop_reason"] == STOP_ALL_HIT
    assert out["turns"] == 0
    assert provider.calls == []


def test_loop_passes_only_one_tool_to_provider(tree, targets):
    """只给一个工具（D4）。"""
    provider = _Scripted([{"results": [_good("e1", _TITLES[0])]}])
    suggest.run_tool_loop(_batch(1), tree, targets, provider=provider)
    names = [t.name for t in provider.calls[0]["tools"]]
    assert names == ["check_selectors"]