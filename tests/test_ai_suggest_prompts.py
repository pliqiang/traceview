"""``services_ai_prompts``：系统提示词的硬约束与每轮差异（T5-3 / T5-3b / T5-4）。

为什么对**词**做断言
====================

提示词是契约的一部分，而这些词每一个背后都有一条实测事故：

- ``>>`` —— ``build_view`` 的 ``sel`` 有 65% 带它，模型照抄必然 invalid；
- ``data-v-`` —— Vue scoped CSS 哈希，用了必然 multi（实测 37 种 / 18% 元素）；
- ``翻译`` / ``逐字符`` / ``照抄`` —— 归档里 7 个 ``file-name`` 兄弟**唯一的区别
  就是中文 title**，翻译掉就再也无法区分（T5-3b 的整节理由）；
- ``不要强行生成`` —— 配 ``give_up_keys``：一条错的定位比"没给出"更有害；
- ``唯一`` —— 成功判据是 ``hits == 1 && same_target``；
- ``key`` —— 抄错 key = 该条作废（模型没有别的对号方式）。

它们被删掉时不会有任何测试变红，直到线上命中率掉下来 —— 所以在这里钉住。
"""
from __future__ import annotations

import pytest

from traceview.api import services_ai_prompts as prompts

# ---------------------------------------------------------------------------
# T5-3 关键词
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("word", [">>", "data-v-", "key", "give_up_keys", "唯一"])
def test_system_prompt_contains_required_keywords(word):
    assert word in prompts.SYSTEM_COVERAGE, f"SYSTEM_COVERAGE 必须包含 {word!r}"


def test_system_prompt_covers_all_six_hard_constraints():
    """§10.2 的 6 条硬约束逐条可查（不是"大概提了一下"）。"""
    text = prompts.SYSTEM_COVERAGE
    # 1. 必须回填 key
    assert "必须回填" in text
    # 2. 只接受 CSS / XPath 1.0
    assert "标准 CSS" in text and "XPath 1.0" in text
    # 3. 禁止 >> 链语法
    assert "禁止 `>>` 链语法" in text
    # 4. 黑名单属性（构建产物）
    assert "data-reactid" in text and "css-*" in text and "sc-*" in text
    # 5. 优先锚点
    assert "data-testid" in text and "aria-label" in text
    # 6. 必须唯一命中
    assert "必须唯一命中" in text


def test_system_prompt_explains_trap_and_family():
    """trap 说明与同族元素提醒都要在（事前预警压轮数，§6A.2.4）。"""
    text = prompts.SYSTEM_COVERAGE
    assert "trap.naive" in text and "trap.use" in text
    assert "同族元素" in text


def test_retry_template_has_candidates_placeholder():
    """失败反馈模板必须留 ``candidates`` —— 只说「命中 11 个」模型无从修正。"""
    assert "candidates" in prompts.RETRY_TEMPLATE
    assert "{failures}" in prompts.RETRY_TEMPLATE


def test_result_schema_is_strict_convertible():
    """``result_schema()`` 能被 ``to_strict_schema`` 处理（T5-3 验收点）。"""
    from traceview.api.services_ai_provider import to_strict_schema

    schema = prompts.result_schema()
    strict = to_strict_schema(schema)
    assert strict["additionalProperties"] is False
    assert set(strict["required"]) == {"results", "give_up_keys"}


# ---------------------------------------------------------------------------
# T5-3b 禁止翻译 / 逐字符照抄
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("word", ["翻译", "逐字符", "照抄"])
def test_system_prompt_forbids_translation(word):
    assert word in prompts.SYSTEM_COVERAGE


def test_system_prompt_forbids_fabrication():
    """「不要强行生成」必须点名（与 ``give_up_keys`` 配套）。"""
    assert "不要强行生成" in prompts.SYSTEM_COVERAGE


def test_system_prompt_names_give_up_keys_explicitly():
    assert "give_up_keys" in prompts.SYSTEM_COVERAGE
    # 要有"怎么用"的说明，不只是提一个字段名
    assert "put" in prompts.SYSTEM_COVERAGE or "放进" in prompts.SYSTEM_COVERAGE


def test_system_prompt_mentions_real_chinese_attribute_case():
    """点名真实的中文 title 场景（T5-3b 的实测依据，不是泛泛而谈）。"""
    text = prompts.SYSTEM_COVERAGE
    assert "信创V8" in text
    assert "Open" not in text or "开放平台" in text


def test_system_prompt_warns_about_whitespace_preservation():
    """4 个空格的 placeholder 是实测样本，必须点名"不要压缩"。"""
    assert "搜索    (Ctrl+F)" in prompts.SYSTEM_COVERAGE
    assert "压缩" in prompts.SYSTEM_COVERAGE


# ---------------------------------------------------------------------------
# T5-4 build_user_prompt 的轮次差异
# ---------------------------------------------------------------------------


def _elements(n: int) -> list[dict]:
    return [
        {
            "key": f"e{i}",
            "identity_sel": f"div:nth-of-type({i + 1})",
            "tag": "div",
            "text": f"V{i}",
            "attrs": {"title": f"V{i}"},
        }
        for i in range(n)
    ]


def test_turn0_prompt_contains_all_keys():
    els = _elements(30)
    text = prompts.build_user_prompt(els, turn=0)
    for el in els:
        assert f'"{el["key"]}"' in text, f"turn 0 必须含全部 key，缺 {el['key']}"


def test_turn1_prompt_contains_only_failed_keys():
    """turn > 0 **只含失败条目**：重发全量 = 3 倍输入 token（§10.0）。"""
    failed = _elements(3)
    text = prompts.build_user_prompt(failed, turn=1, feedback={"results": []})
    for el in failed:
        assert f'"{el["key"]}"' in text
    # 已通过的 27 个 key 不能出现
    for i in range(3, 30):
        assert f'"e{i}"' not in text


def test_turn1_prompt_contains_candidates():
    """失败反馈里 ``candidates`` 不能省（§6A.4 实测）。"""
    els = _elements(1)
    feedback = {
        "results": [
            {"key": "e0", "status": "multi", "hits": 11,
             "candidates": [{"text": "V11", "attrs": {"title": "V11"}}]},
        ]
    }
    text = prompts.build_user_prompt(els, turn=1, feedback=feedback)
    assert "candidates" in text
    assert "V11" in text


def test_turn0_prompt_includes_block_info():
    text = prompts.build_user_prompt(_elements(2), turn=0,
                                     block={"sel": "#page-left", "hint": "div"})
    assert "#page-left" in text


def test_build_user_prompt_never_raises_on_malformed_feedback():
    """反馈形状畸形不该让整批失败（它只影响提示词可读性）。"""
    els = _elements(2)
    for feedback in (None, "plain", 5, [], {}, {"results": "x"}, {"results": [None, 1]}):
        text = prompts.build_user_prompt(els, turn=1, feedback=feedback)
        assert isinstance(text, str) and text


def test_failure_lines_renders_wrong_target_both_sides():
    """``wrong_target`` 必须两侧对照（「你命中的」vs「目标应该是」）。"""
    text = prompts.failure_lines({
        "results": [{
            "key": "e7", "status": "wrong_target",
            "you_matched": [{"text": "V9", "attrs": {"title": "V9"}}],
            "target_is": [{"text": "V11", "attrs": {"title": "V11"}}],
        }]
    })
    assert "你命中的" in text and "目标应该是" in text
    assert "V9" in text and "V11" in text


def test_failure_lines_renders_invalid_rule():
    text = prompts.failure_lines({
        "results": [{"key": "e3", "status": "invalid_syntax",
                     "rule": '不接受 Playwright 链语法 ">>"'}]
    })
    assert "e3" in text
    assert ">>" in text


def test_failure_lines_handles_every_feedback_shape():
    row = {"key": "e1", "status": "multi", "hits": 3}
    assert "e1" in prompts.failure_lines({"results": [row]})
    assert "e1" in prompts.failure_lines([row])
    assert "e1" in prompts.failure_lines({"e1": row})
    assert prompts.failure_lines(None) == ""
    assert prompts.failure_lines("plain") == ""
