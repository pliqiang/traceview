"""``services_ai_tools.check_selectors``：唯一的工具（T5-7）与 M1 的复用。

这一组**不重测 M1**（``test_dom_lxml`` 已经覆盖求值/反馈），只测本模块的职责：

- 把 ``{"checks": [...]}`` 映射到 M1 的调用，逐条产出六态；
- 四条验收场景：3 条全 hit、multi 带 ``candidates``、wrong_target 带两侧对照、
  ``>>`` 判 ``invalid_syntax``；
- 黑名单判废（§8.2 的第一种用途）；
- **任何畸形入参都不抛**（工具炸掉会让整批 30 个元素全丢）。
"""
from __future__ import annotations

import pytest

from traceview.api import services_ai_tools as tools
from traceview.view.dom_lxml import DomTree

#: 一棵能覆盖四种失败场景的小树：
#:
#: .. code-block:: html
#:
#:    <html><body>
#:      <div id="page-left">
#:        <div title="信创V8" class="file-name">信创V8</div>
#:        <div title="开放平台" class="file-name">开放平台</div>
#:        <div title="License平台" class="file-name">License平台</div>
#:        <span title="最近访问">最近访问</span>
#:        <div data-v-2e98c9ce="" title="哈希元素">哈希元素</div>
#:      </div>
#:    </body></html>
_HTML = """
<html><body>
  <div id="page-left">
    <div title="信创V8" class="file-name">信创V8</div>
    <div title="开放平台" class="file-name">开放平台</div>
    <div title="License平台" class="file-name">License平台</div>
    <span title="最近访问">最近访问</span>
    <div data-v-2e98c9ce="" title="哈希元素">哈希元素</div>
  </div>
</body></html>
"""


@pytest.fixture()
def tree() -> DomTree:
    import lxml.html

    return DomTree(lxml.html.fromstring(_HTML))


@pytest.fixture()
def targets(tree) -> dict:
    """三个 file-name 兄弟 + span + 哈希元素。"""
    names = ["信创V8", "开放平台", "License平台"]
    out = {}
    for i, name in enumerate(names):
        out[f"e{i + 1}"] = tree.css(f'div[title="{name}"]')[0]
    out["e4"] = tree.css("span")[0]
    out["e5"] = tree.css('div[title="哈希元素"]')[0]
    return out


# ---------------------------------------------------------------------------
# 三个全 hit
# ---------------------------------------------------------------------------


def test_all_hit_reports_passed_three(tree, targets):
    out = tools.check_selectors(
        {
            "checks": [
                {"key": "e1", "selector": 'div[title="信创V8"]'},
                {"key": "e2", "selector": 'div[title="开放平台"]'},
                {"key": "e3", "selector": 'div[title="License平台"]'},
            ]
        },
        tree,
        targets,
    )
    assert out["passed"] == 3
    assert [r["status"] for r in out["results"]] == ["hit", "hit", "hit"]
    assert all(r["hits"] == 1 for r in out["results"])


# ---------------------------------------------------------------------------
# multi 必须带 candidates
# ---------------------------------------------------------------------------


def test_multi_returns_candidates(tree, targets):
    """``div.file-name`` 命中 3 个 → multi，且带 candidates（否则模型无从修正）。"""
    out = tools.check_selectors(
        {"checks": [{"key": "e1", "selector": "div.file-name"}]}, tree, targets
    )
    row = out["results"][0]
    assert row["status"] == "multi"
    assert row["hits"] == 3
    assert len(row["candidates"]) == 3
    assert {c["attrs"].get("title") for c in row["candidates"]} == {
        "信创V8", "开放平台", "License平台"
    }
    assert out["passed"] == 0


# ---------------------------------------------------------------------------
# wrong_target 必须两侧对照
# ---------------------------------------------------------------------------


def test_wrong_target_returns_both_sides(tree, targets):
    out = tools.check_selectors(
        {"checks": [{"key": "e1", "selector": 'div[title="开放平台"]'}]}, tree, targets
    )
    row = out["results"][0]
    assert row["status"] == "wrong_target"
    assert row["you_matched"][0]["attrs"]["title"] == "开放平台"
    assert row["target_is"][0]["attrs"]["title"] == "信创V8"


# ---------------------------------------------------------------------------
# >> 判 invalid_syntax
# ---------------------------------------------------------------------------


def test_playwright_chain_is_invalid_syntax(tree, targets):
    out = tools.check_selectors(
        {"checks": [{"key": "e1", "selector": "div.file-name >> nth=0"}]}, tree, targets
    )
    row = out["results"][0]
    assert row["status"] == "invalid_syntax"
    assert ">>" in row["rule"]
    assert out["passed"] == 0


def test_blacklisted_attr_is_rejected_even_when_unique(tree, targets):
    """``div[data-v-...]`` 唯一命中目标也要判废（构建产物，§8.2）。"""
    out = tools.check_selectors(
        {"checks": [{"key": "e5", "selector": 'div[data-v-2e98c9ce]'}]}, tree, targets
    )
    row = out["results"][0]
    assert row["status"] == "invalid_syntax"
    assert "构建哈希" in row["rule"]
    assert row["hits"] == 1        # 如实报"它确实唯一命中"，但依然判废


# ---------------------------------------------------------------------------
# 其余状态
# ---------------------------------------------------------------------------


def test_miss_reports_zero_hits(tree, targets):
    out = tools.check_selectors(
        {"checks": [{"key": "e1", "selector": 'div[title="不存在的"]'}]}, tree, targets
    )
    row = out["results"][0]
    assert row["status"] == "miss"
    assert row["hits"] == 0
    assert row["hint"]


def test_unknown_key_is_not_silently_hit(tree, targets):
    """模型给了一个不在本批里的 key → ``unknown_key``，不能判 hit。"""
    out = tools.check_selectors(
        {"checks": [{"key": "nope", "selector": "div"}]}, tree, targets
    )
    assert out["results"][0]["status"] == "unknown_key"
    assert out["passed"] == 0


# ---------------------------------------------------------------------------
# 畸形入参不抛
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("checks", [None, "plain", 5, [], {}, {"checks": "x"},
                                    {"checks": [None, 1, "x"]}])
def test_malformed_checks_never_raise(tree, targets, checks):
    out = tools.check_selectors(checks, tree, targets)
    assert isinstance(out, dict)
    assert isinstance(out["results"], list)
    assert isinstance(out["passed"], int)


def test_missing_key_or_selector_reports_invalid(tree, targets):
    out = tools.check_selectors(
        {"checks": [{"selector": "div"}, {"key": "e1"}]}, tree, targets
    )
    assert [r["status"] for r in out["results"]] == ["invalid_syntax", "invalid_syntax"]


def test_check_selectors_does_not_mutate_args(tree, targets):
    """``run_tool`` 必须当纯函数写（M4 契约）—— 本实现不改入参。"""
    args = {"checks": [{"key": "e1", "selector": 'div[title="信创V8"]'}]}
    snapshot = {"checks": [{"key": "e1", "selector": 'div[title="信创V8"]'}]}
    tools.check_selectors(args, tree, targets)
    assert args == snapshot


# ---------------------------------------------------------------------------
# ToolSpec 与适配器
# ---------------------------------------------------------------------------


def test_toolspec_declares_only_check_selectors():
    """只给一个工具（D4）：工具越多越难预测轮数。"""
    assert tools.CHECK_SELECTORS.name == "check_selectors"
    params = tools.CHECK_SELECTORS.parameters
    assert params["required"] == ["checks"]
    assert params["additionalProperties"] is False
    item = params["properties"]["checks"]["items"]
    assert item["required"] == ["key", "selector"]
    assert item["additionalProperties"] is False


def test_toolspec_is_strict_convertible():
    from traceview.api.services_ai_provider import to_strict_schema

    strict = to_strict_schema(tools.CHECK_SELECTORS.parameters)
    assert strict["additionalProperties"] is False


def test_make_check_selectors_binds_tree_and_targets(tree, targets):
    tool = tools.make_check_selectors(tree, targets)
    out = tool({"checks": [{"key": "e1", "selector": 'div[title="信创V8"]'}]})
    assert out["passed"] == 1


def test_make_run_tool_rejects_unknown_tool_name(tree, targets):
    """未知工具名回 ``{"error": ...}`` 而不是抛（抛=整批全丢）。"""
    run = tools.make_run_tool(tree, targets)
    out = run("some_other_tool", {})
    assert "error" in out
    assert tools.CHECK_SELECTORS_NAME in out["error"]


def test_make_run_tool_dispatches_check_selectors(tree, targets):
    run = tools.make_run_tool(tree, targets)
    out = run("check_selectors", {"checks": [{"key": "e1", "selector": "div.file-name"}]})
    assert out["results"][0]["status"] == "multi"


def test_make_check_selectors_sees_targets_added_later(tree, targets):
    """闭包共享同一份 ``targets``：之后解析出的元素自动可见。"""
    tool = tools.make_check_selectors(tree, {})
    assert tool({"checks": [{"key": "late", "selector": "span"}]})["results"][0][
        "status"
    ] == "unknown_key"
    targets2 = {}
    tool2 = tools.make_check_selectors(tree, targets2)
    targets2["late"] = tree.css("span")[0]
    assert tool2({"checks": [{"key": "late", "selector": "span"}]})["passed"] == 1
