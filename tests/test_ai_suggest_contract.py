"""``services_ai_contract`` 的切块契约：``SuggestItem`` / ``SuggestResult`` / ``validate_batch``。

这一组盯的是**契约**，不是实现（T5-1 / T5-2）：

- ``{"results": []}`` **必须**校验失败（``min_length=1``）—— 否则模型什么都没返回
  会被当成成功，这是 §6.0.1 实测到的最危险的静默失败；
- 多余字段 **必须**失败（``extra="forbid"``）—— 模型多返一个字段说明它没读 schema；
- ``kind="js"`` **必须**失败（``Literal``）—— 声明的价值是结构层就挡掉，
  而不是流到业务层再猜；
- ``validate_batch`` **逐条容错**：30 条里 3 条坏必须保住 27 条，
  且 3 条坏条带 ``index``（模型只看到自己的输出，按下标才能对上它写的那条）。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from traceview.api import services_ai_contract as contract

# ---------------------------------------------------------------------------
# T5-1 契约模型
# ---------------------------------------------------------------------------


def test_suggest_item_accepts_minimal_valid_item():
    item = contract.SuggestItem.model_validate(
        {"key": "e1", "selector": 'div[title="V11"]', "kind": "css"}
    )
    assert item.key == "e1"
    assert item.kind == "css"
    assert item.why == ""          # 默认空串


def test_empty_results_fails_min_length():
    """``{"results": []}`` 必须失败 —— 否则"什么都没返回"会静默成功。"""
    with pytest.raises(ValidationError) as exc:
        contract.SuggestResult.model_validate({"results": []})
    assert "results" in str(exc.value)


def test_extra_field_is_forbidden():
    """多余字段 → 失败。模型多返字段说明它没读 schema。"""
    with pytest.raises(ValidationError):
        contract.SuggestItem.model_validate(
            {"key": "e1", "selector": "div", "kind": "css", "extra": 1}
        )
    with pytest.raises(ValidationError):
        contract.SuggestResult.model_validate(
            {"results": [{"key": "e1", "selector": "div", "kind": "css"}], "extra": 1}
        )


@pytest.mark.parametrize("kind", ["js", "JS", "", "text", "playwright"])
def test_kind_must_be_css_or_xpath(kind):
    with pytest.raises(ValidationError):
        contract.SuggestItem.model_validate(
            {"key": "e1", "selector": "div", "kind": kind}
        )


def test_key_and_selector_length_bounds():
    """``key`` 1..64、``selector`` 1..MAX_SELECTOR：空串与超长都必须拒。"""
    with pytest.raises(ValidationError):
        contract.SuggestItem.model_validate({"key": "", "selector": "div", "kind": "css"})
    with pytest.raises(ValidationError):
        contract.SuggestItem.model_validate({"key": "x" * 65, "selector": "div", "kind": "css"})
    with pytest.raises(ValidationError):
        contract.SuggestItem.model_validate({"key": "e1", "selector": "", "kind": "css"})
    with pytest.raises(ValidationError):
        contract.SuggestItem.model_validate(
            {"key": "e1", "selector": "d" * (contract.MAX_SELECTOR + 1), "kind": "css"}
        )


def test_give_up_keys_defaults_empty_and_has_cap():
    result = contract.SuggestResult.model_validate(
        {"results": [{"key": "e1", "selector": "div", "kind": "css"}]}
    )
    assert result.give_up_keys == []
    with pytest.raises(ValidationError):
        contract.SuggestResult.model_validate({
            "results": [{"key": "e1", "selector": "div", "kind": "css"}],
            "give_up_keys": ["k"] * (contract.MAX_BATCH_ITEMS + 1),
        })


def test_result_schema_is_json_serializable_and_strict_convertible():
    """``result_schema()`` 能被 provider 的 strict 转换器处理（T5-3 的验收点）。"""
    import json

    from traceview.api.services_ai_provider import to_strict_schema

    schema = contract.result_schema()
    json.dumps(schema)                       # 必须可序列化（要发给模型）
    strict = to_strict_schema(schema)
    assert strict["additionalProperties"] is False
    assert set(strict["required"]) == {"results", "give_up_keys"}


# ---------------------------------------------------------------------------
# T5-2 validate_batch 逐条容错
# ---------------------------------------------------------------------------


def test_validate_batch_keeps_good_items_when_some_are_bad():
    """30 条里 3 条坏 → 27 好 + 3 坏，**明确断言没有整批丢弃**。"""
    good = [{"key": f"e{i}", "selector": f"div[title=\"V{i}\"]", "kind": "css"}
            for i in range(27)]
    bad = [
        {"key": "b1", "selector": "div", "kind": "js"},              # kind 非法
        {"key": "b2", "selector": "div", "kind": "css", "oops": 1},  # 多余字段
        {"key": "", "selector": "div", "kind": "css"},               # key 空
    ]
    ok, rejected = contract.validate_batch({"results": good + bad})

    assert len(ok) == 27, "好条必须全部保住（整批丢弃就是丢了 27 条）"
    assert len(rejected) == 3
    # 形状坏的三条都不带 key（``validate_batch`` 只在能定位条目时才带 key）
    assert [r.get("key") for r in rejected] == [None, None, None]
    # index 是**原始数组下标** —— 模型只看到自己的输出，按下标才能对上
    assert [r["index"] for r in rejected] == [27, 28, 29]
    assert all(r["reason"] == "shape" for r in rejected)
    assert all(r["detail"] for r in rejected)


def test_validate_batch_non_list_results_returns_shape_error():
    ok, rejected = contract.validate_batch({"results": "not-a-list"})
    assert ok == []
    assert rejected == [{"reason": "shape", "detail": "results 不是数组"}]


@pytest.mark.parametrize("content", [None, "plain", 5, [], {"results": 5}])
def test_validate_batch_never_raises_on_malformed(content):
    """畸形输入一律返回 ``([], [...])``，**不抛** —— 抛会升级成 500。"""
    ok, rejected = contract.validate_batch(content)
    assert ok == []
    assert rejected and rejected[0]["reason"] == "shape"


def test_validate_batch_reports_field_path_in_detail():
    """``detail`` 必须指出**哪个字段**坏（只说 msg 不知道是 kind 还是别的）。"""
    _ok, rejected = contract.validate_batch(
        {"results": [{"key": "e1", "selector": "div", "kind": "js"}]}
    )
    assert rejected[0]["detail"].startswith("kind")


# ---------------------------------------------------------------------------
# give_up_keys_of：只留合法字符串
# ---------------------------------------------------------------------------


def test_give_up_keys_of_rejects_string_form():
    """``{"give_up_keys": "e1"}`` 不能被逐字符拆成 ``{'e','1'}``。"""
    assert contract.give_up_keys_of({"give_up_keys": "e1"}) == []
    assert contract.give_up_keys_of({"give_up_keys": None}) == []
    assert contract.give_up_keys_of({}) == []
    assert contract.give_up_keys_of("plain") == []


def test_give_up_keys_of_filters_non_strings_and_empties():
    assert contract.give_up_keys_of({"give_up_keys": ["e1", 5, "", None, "e2"]}) == [
        "e1",
        "e2",
    ]


# ---------------------------------------------------------------------------
# 不回归：Proposal / proposal_schema 一个字节都没变
# ---------------------------------------------------------------------------


def test_proposal_schema_unchanged_by_new_models():
    """新增两个模型**不得**改动 ``Proposal`` 的 schema（老调用方零影响）。

    ``required`` 是 ``["kind"]``（``why`` 有默认值，pydantic 不把它算 required）——
      这是**基线值**，直接对 ``git show HEAD`` 那份跑出来的一致。
      断言它是有意义的：给 ``Proposal`` 加字段最典型的副作用就是 required 变长。
    """
    schema = contract.proposal_schema()
    props = schema["properties"]
    assert "results" not in props
    assert "give_up_keys" not in props
    assert set(props) == {"kind", "selector", "members", "container", "confidence",
                          "why", "unknown"}
    assert schema["required"] == ["kind"]
