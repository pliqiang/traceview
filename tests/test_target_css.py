"""L2b（真实 DOM 结构匹配）的单元测试 —— target 与前端答案不一致的那一类。

为什么单独一个文件
==================

L2（在投影后的元素清单上匹配）只能看到「可交互元素 + iframe 容器」，而真实
trace 里大量点击落在**纯展示节点**上（``<span>快速开始</span>``、无 id 的
``<div>``）。这些节点不在 ``elements[]`` 里，L2 永远找不到 —— 表现为
「前端红框画得出来（浏览器在真实 DOM 求值），AI 却说 not_found」。

同一份数据给出两个相反答案，比单纯的"慢"严重得多。本文件锁住 L2b 的四类
选择器构造（裸 tag / ``>`` / 后代 / ``:nth-of-type``）与三条负向边界。

实测依据（6 个真实 trace、L1 未命中且有非 XPath selector 的 19 条）：
L2 命中 6（32%）→ 加 L2b 后 15（79%），现有命中被否掉 **0** 条。
"""
from __future__ import annotations

import pytest

from traceview.view import dom_match, target
from traceview.view import project as project_view
from traceview.view.project import uniquify


#: 一棵典型的真实页面骨架：导航里三层嵌套 + 三个同 tag 兄弟。
#: ``nav`` 下第一个 div 里再套 div 包 span —— 就是扩展录制产出的那种
#: ``#root > div > div > nav > div:nth-of-type(1) > …`` 形态。
TREE = [
    "HTML",
    {},
    [
        "BODY",
        {},
        [
            "DIV",
            {"id": "root"},
            [
                "DIV",
                {"class": "shell"},
                [
                    "NAV",
                    {},
                    [
                        "DIV",
                        {"class": "group"},
                        ["DIV", {"class": "item"}, ["SPAN", {}, "快速开始"]],
                        ["DIV", {"class": "item"}, ["SPAN", {}, "安装"]],
                        ["DIV", {"class": "item"}, ["SPAN", {}, "配置"]],
                    ],
                ],
                ["BUTTON", {"id": "go"}, "提交"],
            ],
        ],
    ],
]


# ---------------------------------------------------------------------------
# 基础求值
# ---------------------------------------------------------------------------


def test_bare_tag_matches():
    """裸 tag（``span``）必须能匹配。

    这是 L2 的真实盲区：``target._SIMPLE_SUM_RE`` 要求「至少一段 . # [」，
    所以 ``_parse_simple("span")`` 返回 None，裸 tag 的 L2 匹配全部失效。
    真实 selector 里这种形态极常见。
    """
    hit = dom_match.match_dom_css("span", TREE)
    assert hit is not None
    assert hit.tag == "span"
    assert hit.text == "快速开始"


def test_child_combinator_is_not_descendant():
    """``>`` 只看**直接子**，不能退化成后代。

    退化会让 ``#root > button`` 命中 ``#root`` 里任意深度的 button ——
    看起来"找到了"，实际指错节点。
    """
    assert dom_match.match_dom_css("#root > button", TREE) is None
    hit = dom_match.match_dom_css("#root > div > button", TREE)
    assert hit is not None and hit.tag == "button"


def test_descendant_combinator_matches_any_depth():
    hit = dom_match.match_dom_css("#root span", TREE)
    assert hit is not None and hit.text == "快速开始"


def test_nth_of_type_is_real_sibling_index():
    """``:nth-of-type`` 是**DOM 同父同 tag 兄弟序**（1-based）。

    不能拿投影层的 ``Element.nth`` 代替：那个是「最近**交互**父 + tag」下的
    序号，两者在真实页面上必然分叉。
    """
    second = dom_match.match_dom_css(
        "#root > div > nav > div:nth-of-type(1) > div:nth-of-type(2) > span", TREE
    )
    assert second is not None
    assert second.text == "安装"

    third = dom_match.match_dom_css(
        "#root > div > nav > div:nth-of-type(1) > div:nth-of-type(3) > span", TREE
    )
    assert third is not None
    assert third.text == "配置"


def test_comma_group_tries_each_branch():
    """逗号组逐个尝试，返回首个命中的。

    真实 selector 里最常见的就是 ``input[id='a'],input[name='b']``。
    """
    hit = dom_match.match_dom_css("#nope, #root > div > button", TREE)
    assert hit is not None and hit.tag == "button"


def test_nth_suffix_selects_among_matches():
    """Playwright 的末段 ``>> nth=N`` 在多命中时选第 N 个。"""
    first = dom_match.match_dom_css("#root div.item >> nth=0", TREE)
    second = dom_match.match_dom_css("#root div.item >> nth=1", TREE)
    assert first is not None and second is not None
    assert first.text == "快速开始"
    assert second.text == "安装"
    assert dom_match.match_dom_css("#root div.item >> nth=9", TREE) is None


def test_split_chain_ignores_combinator_inside_attr_value():
    """属性值里的 ``>`` 与空格不是层级关系。

    ``[title="a > b"]`` 若被当成分隔符，整条链会碎成两段错误的 step。
    """
    steps = dom_match._split_chain('[title="a > b"] > span')
    assert steps == [(None, '[title="a > b"]'), (">", "span")]


def test_attr_existence_only():
    """``[disabled]``（无值）只要求属性存在。"""
    tree = ["HTML", {}, ["BODY", {}, ["BUTTON", {"disabled": ""}, "x"]]]
    assert dom_match.match_dom_css("button[disabled]", tree) is not None
    assert dom_match.match_dom_css("button[enabled]", tree) is None


# ---------------------------------------------------------------------------
# 负向边界：求不了就必须返回 None，不能编一个近似答案
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "selector",
    [
        "text=快速开始",
        "span:has-text('快速开始')",
        "span:text-is('快速开始')",
        "//span",
        "xpath=//span",
    ],
)
def test_unsupported_syntax_returns_none(selector):
    """文本语法与 XPath 一律返回 None（交给上游 L2/L1 或如实报 unsupported）。"""
    assert dom_match.match_dom_css(selector, TREE) is None


def test_empty_tree_returns_none():
    assert dom_match.match_dom_css("span", None) is None
    assert dom_match.match_dom_css("span", []) is None


# ---------------------------------------------------------------------------
# 与 target.resolve 的接线
# ---------------------------------------------------------------------------


def _elements():
    els, _ = project_view.project(TREE, frame_id="f1")
    uniquify(els)
    return els


def test_resolve_without_html_keeps_old_behaviour():
    """不传 ``html`` 时行为与旧版一致 —— 既有调用方不受影响。"""
    els = _elements()
    res = target.resolve({"selector": "#root span"}, els)
    assert res.found is False
    assert res.layer == ""


def test_resolve_with_html_uses_l2b():
    """传了 ``html`` 时启用 L2b：命中纯展示节点，``i`` 为 None、``sel`` 有值。"""
    els = _elements()
    res = target.resolve({"selector": "#root span"}, els, TREE)
    assert res.found is True
    assert res.layer == "css_dom"
    # 目标不在 elements[] 里 → 没有 i 可给，只能给 selector
    assert res.element_index is None
    assert res.sel == "#root span"
    assert res.tag == "span"


def test_l1_wins_over_l2b():
    """L1（快照自带标记）优先于任何 selector 匹配。"""
    tree = [
        "HTML",
        {},
        ["BODY", {}, ["BUTTON", {"id": "go", "__playwright_target__": ""}, "去"]],
    ]
    els, _ = project_view.project(tree, frame_id="f1")
    res = target.resolve({"selector": "#root span"}, els, tree)
    assert res.found and res.layer == "after_target"


def test_l2_wins_over_l2b():
    """能在投影元素里找到时用 L2（能给出 ``i``），不降级到 L2b。"""
    els = _elements()
    res = target.resolve({"selector": "#go"}, els, TREE)
    assert res.found and res.layer == "css"
    assert res.element_index is not None


def test_enter_frame_selector_does_not_use_l2b():
    """含 ``internal:control=enter-frame`` 时不走 L2b。

    那意味着目标在**子帧**里，主帧 DOM 里必然找不到；用主帧结构去"兜底"
    只会命中同形但错误的节点。
    """
    els = _elements()
    res = target.resolve(
        {"selector": "div >> internal:control=enter-frame >> #root span"}, els, TREE
    )
    assert res.layer != "css_dom"


def test_xpath_still_reports_unsupported_with_html():
    """XPath 即使在有 DOM 的情况下也必须如实报 unsupported（不做近似）。"""
    els = _elements()
    res = target.resolve({"selector": "//span"}, els, TREE)
    assert res.found is False
    assert res.reason == "xpath_unsupported"


def test_dom_node_nth_of_type_matches_css_definition():
    """``build_nodes`` 的 ``nth_of_type`` 必须是 CSS 语义（1-based，同父同 tag）。"""
    nodes = dom_match.build_nodes(TREE)
    items = [n for n in nodes if "item" in str(n.attrs.get("class") or "").split()]
    assert [n.nth_of_type for n in items] == [1, 2, 3]
    assert len({id(n.parent) for n in items}) == 1


def test_dom_node_ancestor_ids_are_complete():
    """后代判定靠 ``ancestor_ids``，漏一层就会少命中一层深度。"""
    nodes = dom_match.build_nodes(TREE)
    span = next(n for n in nodes if n.tag == "span")
    tags = {n.tag for n in nodes if n.i in span.ancestor_ids}
    assert {"html", "body", "div", "nav"} <= tags
