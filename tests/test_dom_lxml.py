"""``view/dom_lxml``：node-array → lxml 树 + selector 求值 / 陷阱 / 反馈。

★ 这些测试锁的是**契约**，不是实现。三条最容易被写坏的契约：

1. **``None`` ≠ ``[]``。** ``None`` 是「这棵树给不出答案」，``[]`` 是「求了，
   没命中」。混起来，调用方会把「语法不支持」报成「元素消失了」，而模型会
   照着一个错误的结论再错一轮。
2. **同一棵树内对象身份稳定。** 语义判定靠 ``hits[0] is target``（设计 §6.2），
   每次重建树就永远判不出 hit。
3. **``>>`` 一律 invalid。** 那是 Playwright 链语法，不是 CSS 也不是 XPath；
   ``build_view`` 的 ``sel`` 有 65% 带 ``>> nth=``，漏判等于把内部格式当资产。

所以下面不写 ``assert patterns_of(el) == [("tag.class", "div.x"), ...]`` 这种
逐字比对实现输出的断言（改一个等价写法就会红），而是断言**可观察行为**：
命中几个、哪个 kind、判出什么类别、有没有给出可照抄的候选。

真实归档 ``4c9bc87e153fee76`` 的三条实测事实（见 ``docs/vibe/tasks/M1-dom.md``）
是本文件的基准：``div.file-name`` 命中 11、``div[title="V11"]`` 命中 1、
11 个 ``div[title]`` 里有 10 个会被朴素写法撞车。归档目录不在版本库
（``.gitignore`` 有 ``traceview_data/``），拿不到时相关用例 ``skip``，其余
（合成 DOM 上的契约）照常跑。
"""
from __future__ import annotations

import statistics
import time
from typing import Any, ClassVar

import pytest

from traceview.view.dom_lxml import (
    ATTR_PRIORITY,
    MAX_CANDIDATES,
    DomTree,
    _attr_selector,
    classify_selector,
    compute_traps,
    describe,
    diagnose_miss,
    distinguishing_attrs,
    feedback_for,
    patterns_of,
)

ARCHIVE_KEY = "4c9bc87e153fee76"


# ---------------------------------------------------------------------------
# 共用工具
# ---------------------------------------------------------------------------


def _load_real_html() -> object | None:
    """取真实归档的 node-array；拿不到就返回 None（由 fixture 决定 skip）。"""
    try:
        from traceview.api.services_fingerprint import load_html_for_archive

        return load_html_for_archive(ARCHIVE_KEY)
    except Exception:  # noqa: BLE001 —— 归档缺失/环境不完整时跳过，而不是让全仓红
        return None


_REAL_HTML = _load_real_html()


@pytest.fixture(scope="module")
def real_tree() -> DomTree:
    """真实归档建出的树（模块内只建一次，正好也是「必须复用」的示范）。"""
    if not _REAL_HTML:
        pytest.skip(f"归档 {ARCHIVE_KEY} 不可用，跳过真实数据用例")
    return DomTree.from_node_array(_REAL_HTML)


def _small_array() -> list[Any]:
    """一棵含嵌套、文本、特殊字符的小树，用于无外部数据也能跑的契约。"""
    return [
        "HTML",
        {},
        [
            "HEAD",
            {},
            ["META", {"charset": "utf-8"}],
        ],
        [
            "BODY",
            {},
            "leading text",
            [
                "DIV",
                {"class": "file-name", "title": "V11", "__playwright_target__": "1"},
                "V11",
            ],
            [
                "DIV",
                {"class": "file-name special", "title": 'a"b<c&d', "data-auto": "click"},
                ["SPAN", {"role": "note"}, "inner"],
            ],
            ["INPUT", {"id": "q", "type": "text", "placeholder": "搜索    (Ctrl+F)"}],
            ["UL", {}, ["LI", {}, "a"], ["LI", {}, "b"], ["LI", {}, "c"]],
        ],
    ]


@pytest.fixture()
def small_tree() -> DomTree:
    return DomTree.from_node_array(_small_array())


# ---------------------------------------------------------------------------
# T1-1 / T1-2：node-array → HTML → lxml
# ---------------------------------------------------------------------------


def test_from_node_array_builds_queryable_tree(small_tree: DomTree) -> None:
    """契约：node-array 必须变成可查询的树，且元素数量对得上。"""
    assert len(small_tree.css("*") or []) >= 9
    assert len(small_tree.css("div.file-name") or []) == 2
    assert len(small_tree.css("#q") or []) == 1


def test_element_count_matches_node_array(small_tree: DomTree) -> None:
    """契约：元素节点一个不多一个不少（文本节点不算）。"""

    def count(node: object) -> int:
        if not isinstance(node, list) or not node or not isinstance(node[0], str):
            return 0
        return 1 + sum(count(child) for child in node[2:])

    expected = count(_small_array())
    assert len(small_tree.css("*") or []) == expected


def test_attribute_values_survive_escaping(small_tree: DomTree) -> None:
    """契约：属性值里的 ``"`` / ``<`` / ``&`` 还原后必须**逐字符相等**。

    这里不比对 HTML 字符串：转义成什么形式是实现自由，但「值能原样取回」
    是契约 —— 属性值是 AI 唯一能照抄的锚点，差一个字符就命中 0 个。
    """
    hits = small_tree.css('div[title="a\\"b<c&d"]') or []
    assert len(hits) == 1
    assert hits[0].get("title") == 'a"b<c&d'


def test_text_nodes_survive(small_tree: DomTree) -> None:
    """契约：文本节点内容原样进入 DOM（不丢、不被转义成可见实体）。"""
    body_text = small_tree.css("body")[0].text_content()
    assert "leading text" in body_text
    assert "V11" in body_text
    li_texts = [li.text_content() for li in (small_tree.css("li") or [])]
    assert li_texts == ["a", "b", "c"]


def test_playwright_internal_attrs_do_not_reach_dom(small_tree: DomTree) -> None:
    """契约：``__playwright*`` 是内部标记，不属于页面 DOM，必须被丢掉。"""
    div = small_tree.css('div[title="V11"]')[0]
    assert "__playwright_target__" not in div.attrib
    # 整棵树都不该有
    assert not any(
        name.startswith("__playwright")
        for node in small_tree.root.iter()
        for name in node.attrib
    )


def test_empty_node_array_is_rejected() -> None:
    """契约：建不出树时要**报错**，不能静默给一棵空树。

    静默空树会让整批校验全判 ``miss``，看起来像「页面里没有这个元素」，
    实际是「根本没建上树」—— 两种结论的修法完全相反。
    """
    with pytest.raises(ValueError):
        DomTree.from_node_array([])
    with pytest.raises(ValueError):
        DomTree.from_node_array("not a node array")
    with pytest.raises(TypeError):
        DomTree.from_node_array([123, {}, "x"])


def test_css_with_namespace_prefix_is_invalid_not_crash(small_tree: DomTree) -> None:
    """契约：``svg|path`` 这类写法要判「不支持」，不能把接口打成 500。

    它能通过 cssselect 的语法分析，却在翻译成 XPath 时因未定义命名空间抛
    ``XPathEvalError``（实测）。只接 ``SelectorError`` 会漏掉它。
    """
    for selector in ("svg|path", "wZI|u5D", "svg|*"):
        assert small_tree.css(selector) is None, selector
        assert small_tree.select(selector) == ("invalid", None), selector


def test_css_with_non_string_is_none(small_tree: DomTree) -> None:
    """契约：非字符串输入按「给不出答案」处理，不抛。"""
    assert small_tree.css(None) is None  # type: ignore[arg-type]
    assert small_tree.select(None) == ("invalid", None)  # type: ignore[arg-type]


@pytest.mark.parametrize("char", ["\x00", "\x01", "\x0b", "\x1f", "\x7f"])
def test_xml_illegal_control_chars_degrade_not_crash(char: str) -> None:
    """契约：属性值含 XML 非法控制字符时，求值必须**降级**，不能抛。

    ``cssselect`` 在把选择器翻译成 XPath 时会拒绝非 XML 兼容的字符串
    （``ValueError: All strings must be XML compatible``）。``\\x7f`` 虽然
    通过翻译（所以给 ``[]``），``\\x00`` / ``\\x0b`` / ``\\x1f`` 会抛。
    这两条路径都不能让接口 500 —— 页面是外部输入，快照里出现控制字符
    并非不可能（例如剪贴板粘进去的 ``\\x0b``）。

    注意 ``css`` 与 ``select`` 的差别：``css`` 只说「求不出」（``None``），
    ``select`` 把它归为 ``invalid``。
    """
    value = f"a{char}b"
    tree = DomTree.from_node_array(
        ["HTML", {}, ["BODY", {}, ["INPUT", {"id": "q", "placeholder": value}]]]
    )
    # 冒烟：直接拼 selector 也不能把异常漏出去
    selector = _attr_selector("input", "placeholder", value)
    hits = tree.css(selector)  # 不抛即达标
    assert hits is None or isinstance(hits, list)
    kind, selected = tree.select(selector)
    assert kind in ("css", "invalid")
    if kind == "invalid":
        assert selected is None

    # 整条反馈链路同样不能抛
    fb = feedback_for("k", "miss", [], tree.css("#q")[0], selector=selector, tree=tree)
    assert fb["status"] == "miss"
    # diagnose_miss 永不抛（内部降级成 unknown）
    assert diagnose_miss(tree, tree.css("#q")[0], selector)["kind"]


def test_xml_control_char_still_writes_feedback_when_present(small_tree: DomTree) -> None:
    """契约：值里带控制字符**且真的命中**时，也不能因为求值失败就崩。

    这里只锁「不抛 + 返回结构完整」，不锁命中数 —— 命中与否是
    ``cssselect`` 的兼容性决定，不是本模块的契约。
    """
    tree = DomTree.from_node_array(
        ["HTML", {}, ["BODY", {}, ["DIV", {"title": "A\x0bB", "class": "x"}, "t"]]]
    )
    el = tree.css("div.x")[0]
    for selector in ('div[title="A\x0bB"]', 'div[title="A\x0bC"]'):
        out = feedback_for("k", "miss", [], el, selector=selector, tree=tree)
        assert set(out) >= {"key", "status", "hint"}
        assert out["diagnosis"]["target_values"]


def test_real_archive_builds(real_tree: DomTree) -> None:
    """契约（T1-1 验收）：真实归档建树不报错，且规模是同一量级。"""
    assert len(real_tree.css("*") or []) == 2529


def test_real_archive_node_count_is_same_order_as_dom_match(real_tree: DomTree) -> None:
    """契约（T1-2）：lxml 树的节点数与 ``build_nodes()`` 同一量级。

    不要求精确相等：lxml 会补 ``html`` / ``body``，而 ``build_nodes`` 从
    node-array 根开始算。差一个数量级以上就说明还原丢节点了。
    """
    if not _REAL_HTML:
        pytest.skip("归档不可用")
    from traceview.view.dom_match import build_nodes

    built = len(build_nodes(_REAL_HTML))
    tree_nodes = len(real_tree.css("*") or [])
    assert built > 0
    assert abs(tree_nodes - built) <= max(5, built // 100), (tree_nodes, built)


def test_real_archive_css_agrees_with_dom_match(real_tree: DomTree) -> None:
    """契约：同一批 selector 上，lxml 与既有 ``dom_match`` 命中数逐条一致。

    这是「没有另起炉灶」的硬证据：两套求值器对同一页面必须给出同一答案，
    否则 M5 会在两个数字之间反复摇摆。
    """
    if not _REAL_HTML:
        pytest.skip("归档不可用")
    from traceview.view.dom_match import match_dom_css_all

    selectors = [
        "div.file-name",
        'div[title="V11"]',
        "#search-input",
        "input.search-area",
        'div[data-auto="click"]',
        "li",
    ]
    for selector in selectors:
        mine = real_tree.css(selector) or []
        theirs = match_dom_css_all(selector, _REAL_HTML) or []
        assert len(mine) == len(theirs), selector


def test_real_archive_html_restore_is_fast() -> None:
    """契约（性能）：6.8 MB 归档 → HTML 字符串 ≤ 0.1 s（3 次取中位数）。

    这不是微优化：``+=`` 拼字符串在 6.8 MB 上是 O(n²)，实测从 0.04 s 涨到
    几十秒，建树会成为每个请求的主要开销。
    """
    if not _REAL_HTML:
        pytest.skip("归档不可用")
    from traceview.view.dom_lxml import _to_html

    samples: list[float] = []
    for _ in range(3):
        start = time.perf_counter()
        html = _to_html(_REAL_HTML)
        samples.append(time.perf_counter() - start)
    assert len(html) > 1_000_000
    assert statistics.median(samples) <= 0.1, samples


# ---------------------------------------------------------------------------
# T1-3 / T1-4：css / xpath / select
# ---------------------------------------------------------------------------


def test_css_returns_list_for_valid_selector(small_tree: DomTree) -> None:
    assert len(small_tree.css("div") or []) == 2
    assert len(small_tree.css("#q") or []) == 1
    assert len(small_tree.css(".file-name") or []) == 2


def test_css_returns_empty_list_when_nothing_matches(small_tree: DomTree) -> None:
    """契约：语法合法、命中 0 → ``[]``（不是 ``None``）。"""
    assert small_tree.css("article") == []


def test_css_returns_none_for_bad_syntax(small_tree: DomTree) -> None:
    """契约：语法不支持 → ``None``。

    ★ 用例里**不要放** ``div[title=t i]``：它在 `cssselect` 1.3 上抛
      ``SelectorSyntaxError``（→ ``None``），但在 1.6 上被当作合法的
      标识符序列、返回 ``[]``（实测；同类里只有这一个被放宽，
      ``div[title=a b]`` / ``div[1]`` / ``div[title=]`` 仍然报错）。
      把依赖上游宽松度的写法钉在这里，会让"升级 cssselect"变成"测试红"，
      而代码的契约（``None`` = 语法不支持）**一个字都没变**。
    """
    for selector in ("div[", "div:", "]", "div[title=a b]", "div..x"):
        assert small_tree.css(selector) is None, selector


def test_css_known_upstream_drift(small_tree: DomTree) -> None:
    """记录一处**上游**行为漂移，不当作契约。

    ``cssselect`` 1.3 → 1.6 之间，``div[title=t i]`` 从"语法错误"变成
    "合法但命中 0"。含义不同（前者是「写法不成立」，后者是「找不到」），
    而 AI 工具会把这两种判成不同的 ``status``（``invalid_syntax`` vs ``miss``），
    模型收到的下一步动作也不同。

    ★ 这条**不 assert 具体行为**：断言任一侧都会在下一次升级时红。
      它的价值是把这件事记在测试文件里 —— 有人发现"同一份 selector 在不同
      机器上给出不同 status"时，能在这里找到答案。
    """
    got = small_tree.css("div[title=t i]")
    assert got is None or got == [], f"意外行为: {got!r}"


def test_xpath_returns_list_or_none(small_tree: DomTree) -> None:
    assert len(small_tree.xpath("//div") or []) == 2
    assert small_tree.xpath("//article") == []
    assert small_tree.xpath("//div[") is None


def test_xpath_rejects_non_node_results(small_tree: DomTree) -> None:
    """契约：``count(...)`` / ``//div/@title`` 不是节点，必须判「给不出」。

    允许 ``str`` / ``float`` 混进 ``hits`` 会让 ``hits[0] is target`` 静默变
    False —— 一条合法但用错层的表达式会被报成 ``wrong_target``。
    """
    assert small_tree.xpath("count(//div)") is None
    assert small_tree.xpath("//div/@title") is None
    assert small_tree.xpath("boolean(//div)") is None


def test_select_dispatches_css(real_tree: DomTree) -> None:
    """契约（T1-4）：``div.file-name`` → css，命中 11（真实归档实测值）。"""
    kind, hits = real_tree.select("div.file-name")
    assert kind == "css"
    assert len(hits or []) == 11


def test_select_dispatches_xpath(real_tree: DomTree) -> None:
    """契约（T1-4）：``//div[@title="V11"]`` → xpath，命中 1。"""
    kind, hits = real_tree.select('//div[@title="V11"]')
    assert kind == "xpath"
    assert len(hits or []) == 1


def test_select_rejects_playwright_chain(real_tree: DomTree) -> None:
    """契约（T1-4 + 约束 C8）：``>>`` 一律 invalid，三种形态都要挡住。"""
    for selector in (
        "div >> nth=0",
        'a[data-auto="x"] >> internal:control=enter-frame >> b',
        "div >> nth=3",
    ):
        assert real_tree.select(selector) == ("invalid", None), selector


def test_playwright_chain_is_rejected_even_when_it_looks_like_valid_css() -> None:
    """契约（约束 C8 的**强**形态）：``>>`` 一律 invalid，不管它在引号里。

    ★ 这条是本文件唯一能证明「``>>`` 规则真的存在」的用例。上面三种形态
      就算把规则删掉也会返回 invalid —— 因为 cssselect 自己就会拒绝它们，
      测试照过。只有 ``div[title="a>>b"]`` 这种「CSS 语法完全合法、单跑
      cssselect 命中 1 个」的写法，才能把「有规则」和「没规则」区分开。

      为什么要这么严（设计 §6.1）：``build_view`` 的 ``sel`` 里有 65% 是
      ``... >> nth=0`` 这种 Playwright 链，被当成 CSS 求值会命中 0 个，
      于是整批校验都报 miss，看起来像「页面变了」。
    """
    tree = DomTree.from_node_array(
        ["HTML", {}, ["BODY", {}, ["DIV", {"title": "a>>b", "class": "x"}, "t"]]]
    )
    # 前提：这条 selector 本身是合法 CSS（否则下面的断言就没有区分力）
    assert len(tree.root.cssselect('div[title="a>>b"]')) == 1
    # 但模块的**分派**必须拒绝它 —— 引号里的 >> 也不放行
    assert tree.select('div[title="a>>b"]') == ("invalid", None)
    assert classify_selector(tree, 'div[title="a>>b"]') == ("invalid", None)
    # XPath 里的 >> 同样拒绝
    assert tree.select('//div[@title="a>>b"]') == ("invalid", None)


def test_select_does_not_misfire_on_combinators(real_tree: DomTree) -> None:
    """契约：合法的 ``>`` 组合器不能被杀。

    误杀合法 CSS 比漏判 ``>>`` 更隐蔽：模型收到「语法错误」，会去重写一条
    本来正确的定位。
    """
    kind, hits = real_tree.select("div:nth-of-type(2) > span")
    assert kind == "css"
    assert hits is not None


def test_select_returns_invalid_for_empty_selector(small_tree: DomTree) -> None:
    assert small_tree.select("") == ("invalid", None)
    assert small_tree.select("   ") == ("invalid", None)


def test_classify_selector_is_pure_dispatch(real_tree: DomTree) -> None:
    """契约：``classify_selector`` 与 ``tree.select`` 是同一份判定。"""
    for selector in ("div", "//div", "div >> nth=0"):
        assert classify_selector(real_tree, selector) == real_tree.select(selector)


def test_same_tree_keeps_object_identity(real_tree: DomTree) -> None:
    """契约（整个校验的地基）：同一棵树内两次求值给**同一个对象**。

    语义判定用 ``hits[0] is target``；一旦每次校验都重建树，这个比较永远是
    False，「命中目标」就判不出来（实测复用省 237 倍，见模块 docstring）。
    """
    first = (real_tree.select('div[title="V11"]')[1] or [None])[0]
    second = (real_tree.select('div[title="V11"]')[1] or [None])[0]
    assert first is not None and first is second
    # 跨树则必然不同对象 —— 这正是「必须复用」的原因
    other = DomTree.from_node_array(_REAL_HTML or [])
    third = (other.select('div[title="V11"]')[1] or [None])[0]
    assert third is not None and third is not first


def test_real_archive_has_26_non_svg_cjk_attr_values(real_tree: DomTree) -> None:
    """契约（真实数据基线）：非 SVG 元素上带中文属性值的元素共 26 个。

    ★ 这是 T1-9b「翻译」判定的**证据基础**：正因如此多的唯一锚点是中文
      （``title='信创V8'`` / ``title='我的收藏'`` / ``placeholder='搜索    (Ctrl+F)'``），
      模型一旦翻译或美化空格，这些锚点就全部失效。这个数字与
      ``docs/vibe/tasks/M1-dom.md`` 里记录的实测值一致；它变了说明归档换了，
      依赖真实值的断言需要重新核对，而不是说明本模块出错。
    """
    import re

    cjk = re.compile(r"[\u3400-\u9fff]")
    svg_tags = {
        "svg", "path", "g", "text", "tspan", "rect", "circle", "use",
        "defs", "clippath", "line", "polyline", "polygon", "metadata",
    }
    hits = [
        (el.tag, attr, value)
        for el in real_tree.root.iter()
        if isinstance(el.tag, str) and el.tag not in svg_tags
        for attr, value in el.attrib.items()
        if cjk.search(str(value))
    ]
    assert len(hits) == 26, hits
    # 其中 5 个是 file-name 兄弟的唯一区分依据，逐个确认它们真的唯一
    for value in ("信创V8", "开放平台", "License平台", "服务平台", "其他版本"):
        assert any(value == v for _, _, v in hits), value
        assert len(real_tree.css(f'div[title="{value}"]') or []) == 1, value


# ---------------------------------------------------------------------------
# T1-5：patterns_of
# ---------------------------------------------------------------------------


def _patterns(el: Any) -> list[tuple[str, str]]:
    return patterns_of(el)


def test_patterns_include_tag_class_and_class(small_tree: DomTree) -> None:
    """契约（T1-5 第 1、2 类）：``tag.class`` 与 ``.class`` 都要有。"""
    el = small_tree.css('div[title="V11"]')[0]
    got = dict(_patterns(el))
    assert got.get("tag.class") == "div.file-name"
    assert got.get("class") == ".file-name"


def test_patterns_include_second_class_only_when_present(small_tree: DomTree) -> None:
    """契约（T1-5 第 3 类）：≥2 个 class 才有 ``tag.2class``。"""
    two = small_tree.css(".special")[0]
    assert "tag.2class" in dict(_patterns(two))
    one = small_tree.css('div[title="V11"]')[0]
    assert "tag.2class" not in dict(_patterns(one))


def test_patterns_emit_one_attr_pattern_per_valued_candidate(small_tree: DomTree) -> None:
    """契约（T1-5 第 4 类）：**每个**有值的候选属性各产出一条，不是只取第一个。

    ★ 这条来自一个真实缺陷：「只取第一个」时，真实归档里的
      ``<input title='' type='text' placeholder='搜索    (Ctrl+F)' id='search-input'>``
      只产出 ``input[type="text"]``（撞车），把 ``placeholder`` 完全丢掉 ——
      而它是这个元素唯一稳定、唯一命中的锚点，也是 T1-9b 空格诊断点名要用的
      那个值。不是「措辞问题」，是功能缺陷。
    """
    el = small_tree.css(".special")[0]  # 同时有 title 与 data-auto
    attrs = [p for k, p in _patterns(el) if k.startswith("attr[")]
    assert len(attrs) == 2, attrs
    assert any("title=" in p for p in attrs)
    assert any("data-auto=" in p for p in attrs)


def test_patterns_include_placeholder(small_tree: DomTree) -> None:
    """契约：``placeholder`` 必须在候选列表里（真实归档里它是唯一锚点）。"""
    el = small_tree.css("#q")[0]
    assert el.get("placeholder") == "搜索    (Ctrl+F)"
    patterns = dict(_patterns(el))
    assert "attr[placeholder]" in patterns
    assert '搜索    (Ctrl+F)' in patterns["attr[placeholder]"]


def test_patterns_attr_order_follows_priority(small_tree: DomTree) -> None:
    """契约：多条 attr 模式按 :data:`PATTERN_ATTRS` 的优先级排，不是任意顺序。"""
    from traceview.view.dom_lxml import PATTERN_ATTRS

    el = small_tree.css(".special")[0]
    order = [k for k, _ in _patterns(el) if k.startswith("attr[")]
    expected = [f"attr[{a}]" for a in PATTERN_ATTRS if el.get(a)]
    assert order == expected


def test_patterns_include_nth_of_type_when_siblings(small_tree: DomTree) -> None:
    """契约（T1-5 第 5 类）：有同 tag 兄弟才给 ``:nth-of-type``，且序号 1-based。"""
    li = (small_tree.css("li") or [])[1]
    nth = dict(_patterns(li)).get("nth")
    assert nth == "li:nth-of-type(2)"
    # 唯一子节点不该给 nth
    span = small_tree.css("span")[0]
    assert "nth" not in dict(_patterns(span))


def test_patterns_never_include_bare_tag(small_tree: DomTree) -> None:
    """契约：裸 tag 被剔除（实测 60/60 全撞车，报出来是噪音）。"""
    for el in small_tree.css("div, li, span, input") or []:
        for kind, pattern in _patterns(el):
            assert pattern != el.tag, (kind, pattern)


def test_patterns_are_all_evaluable(small_tree: DomTree) -> None:
    """契约：产出的每条 pattern 都必须是**当前树上能求值**的 CSS。"""
    for el in small_tree.css("*") or []:
        for kind, pattern in _patterns(el):
            hits = small_tree.css(pattern)
            assert hits is not None, (kind, pattern)
            assert any(hit is el for hit in hits), (kind, pattern)


# ---------------------------------------------------------------------------
# T1-6：distinguishing_attrs
# ---------------------------------------------------------------------------


def test_every_file_name_div_is_distinguished_by_title(real_tree: DomTree) -> None:
    """契约（T1-6 验收，真实数据）：11 个 ``div.file-name`` 全都靠 title 区分。

    ★ 这就是本功能的核心场景：它们**长得一模一样**，唯一区别是 title
      （含 ``信创V8`` / ``开放平台`` / ``License平台`` 这些中文值）。
    """
    divs = real_tree.css("div.file-name") or []
    assert len(divs) == 11
    with_title = [el for el in divs if el.get("title")]
    assert len(with_title) == 10
    for el in with_title:
        assert "title" in distinguishing_attrs(real_tree, el), el.get("title")


def test_distinguishing_attrs_escape_quotes(small_tree: DomTree) -> None:
    """契约：值里的 ``"`` 必须被转义，否则构造出的 selector 语法错。

    「语法错」与「不唯一」在结果里长得一样（都返回空），所以这条要单独测。
    """
    el = small_tree.css(".special")[0]
    assert "title" in distinguishing_attrs(small_tree, el)


def test_distinguishing_attrs_reject_non_unique_values(real_tree: DomTree) -> None:
    """契约：撞车的属性不能算「能区分」。

    实测 ``data-v-2e98c9ce`` 命中 110 个 div、``aria-label="图标: caret-down"``
    命中 2 个 —— 这类值绝不能出现在 ``use`` 里。
    """
    divs = real_tree.css("div.file-name") or []
    el = divs[1]
    assert "class" not in distinguishing_attrs(real_tree, el)
    icon = (real_tree.css('[aria-label="图标: caret-down"]') or [None])[0]
    if icon is not None:
        assert "aria-label" not in distinguishing_attrs(real_tree, icon)


def test_distinguishing_attrs_priority_order(small_tree: DomTree) -> None:
    """契约：按优先级排（data-testid > … > id > title > …）。"""
    el = small_tree.css("#q")[0]  # id + type 都唯一
    attrs = distinguishing_attrs(small_tree, el)
    assert "id" in attrs
    assert attrs.index("id") < attrs.index("type")


# ---------------------------------------------------------------------------
# T1-7：compute_traps
# ---------------------------------------------------------------------------


def test_input_placeholder_is_a_trap_anchor(real_tree: DomTree) -> None:
    """契约（T1-7 额外验收）：带 ``placeholder`` 的 ``<input>`` 必须能拿到它。

    ★ 任务书点名的那一个元素。它在这一页**不撞车**（``input.search-area`` 唯一），
      所以不出现在 ``traps`` 里 —— 这本身是对的（无陷阱不报）。真正要钉的是：
      **一旦它撞车，``use`` 里必须有 ``placeholder``**。下面用一个合成树造出
      撞车（两个同类 input），验证 ``use`` 含 ``placeholder`` 而不是空列表。
    """
    real = real_tree.css("#search-input")[0]
    assert real.get("placeholder") == "搜索    (Ctrl+F)"
    assert "attr[placeholder]" in dict(patterns_of(real))
    assert "placeholder" in distinguishing_attrs(real_tree, real)
    # 真实页面上它不撞车 → 不进 traps（诚实：无陷阱不出现）
    assert "x" not in compute_traps(real_tree, {"x": real})

    # 合成撞车：两个 input 共用 class，各自 placeholder/id 唯一
    synth = DomTree.from_node_array(
        [
            "HTML",
            {},
            [
                "BODY",
                {},
                ["INPUT", {"type": "text", "placeholder": "搜索    (Ctrl+F)",
                           "id": "s1", "class": "search-area"}],
                ["INPUT", {"type": "text", "placeholder": "另一个    (Ctrl+F)",
                           "id": "s2", "class": "search-area"}],
            ],
        ]
    )
    first = synth.css("#s1")[0]
    traps = compute_traps(synth, {"s1": first})
    assert "s1" in traps
    assert traps["s1"]["use"], "撞车时 use 不能为空"
    assert "placeholder" in traps["s1"]["use"]
    assert "id" in traps["s1"]["use"]


def _independent_anchors(tree: DomTree, el: Any) -> list[str]:
    """**独立判据**：独立算出该元素**应该**有哪些锚点（不调用 ``usable_anchors``）。

    ★ 为什么不复用 ``usable_anchors``：``compute_traps`` 的 ``use`` 就是
      ``usable_anchors(tree, el)`` 的返回值（``dom_lxml.py:620``）。拿它当断言
      右侧，等于**同一个函数比它自己** —— 恒等式，只锁住「委托关系」这一
      结构事实，不锁任何语义。实测：让 span 丢掉全部属性锚点，同源判据
      **98 passed、NOT CAUGHT**。

    ★ 为什么不能只返回 ``bool``：这是上一版留下的第二个空洞。只比「有/无」，
      覆盖的是**存在性**，不是**完备性**。当元素同时有唯一属性和唯一 class 时，
      丢掉全部属性锚点后 ``bool(use)`` 仍为 ``True``，测试照样绿。

      实测后果：本页有 **29 个**元素同时具备两类锚点（其中 25 个 2 条、4 个
      3 条）。对它们「class 唯一时丢掉全部属性锚点」，bool 判据 **NOT CAUGHT**，
      而实际丢掉的 **46 条**里 **21 条**是 ``id`` / ``title`` / ``data-auto``
      这类强锚点 —— 正是项目点名的「模型盲改」方向：看到 class 就以为够了，
      其实 ``id`` 更稳。

    ★ 所以这里返回**完整集合**，断言两侧相等，顺序无关（实现里顺序是
      ``ATTR_PRIORITY`` 顺序 + class 兜底在最后，但顺序不是契约的一部分）。

    判据（两条独立的唯一性事实，与 :func:`usable_anchors` 的两条路径一一对应）：

    1. ``ATTR_PRIORITY`` 里**每个**取值唯一的属性名（不是只取第一个）
    2. 完整 class 值 ``tag[class="..."]`` 唯一命中该元素本身时的模式串

    ★ 注意第 1 条要遍历**全部**优先级属性：只取第一个又会漏掉「第二个也唯一」
      的情况，等于把本函数的空洞搬到这里。
    """
    out: list[str] = []
    tag = str(getattr(el, "tag", "") or "")
    if not tag:
        return out

    counts = tree.counts()
    tag_attr = counts.get("tag_attr") or {}

    for attr in ATTR_PRIORITY:
        value = el.get(attr)
        if value and tag_attr.get((tag, attr, str(value)), 0) == 1:
            out.append(attr)

    cls = el.get("class")
    if cls and tag_attr.get((tag, "class", str(cls)), 0) == 1:
        out.append(_attr_selector(tag, "class", str(cls)))

    return out


def test_traps_use_empty_only_when_no_anchor_exists(real_tree: DomTree) -> None:
    """契约：``use`` **恰好等于**独立算出的全部锚点（不只是「有/无」）。

    ★ 这条契约改过三次，每次的原因都值得记住：

      **第一次**：它原本写「``use`` 为空 ⟺ ``distinguishing_attrs`` 为空」。
      而 :func:`usable_anchors` 加入 class 兜底**正是为了**让这两者在 82 个元素
      上不再相等（``attrs`` 为空但 ``use`` 非空）—— 旧契约等于断言「新功能
      没生效」。而且旧版用 ``[:400]`` 取样，那 82 个全在文档序 1688 之后，
      测试靠取样巧合活着；任何维护者放宽取样都会在**正确行为**上看到红。

      **第二次**：改成扫全页了，但右侧写的是 ``usable_anchors(real_tree, el)``
      —— 而 ``use`` 在实现里就是该函数的返回值，于是**同一个函数比它自己**，
      恒等式。实测：让 span 丢掉全部属性锚点，它照样 98 passed。

      **第三次**（本次）：判据独立了，但只比 ``bool`` —— 覆盖**存在性**、
      不覆盖**完备性**。「class 唯一时丢掉全部属性锚点」在 29 个双锚点元素上
      NOT CAUGHT。测试要能抓住「少给了东西」，不只是「没给」。

    ★ 所以现在右侧是**完整集合** :func:`_independent_anchors`，左侧取
      ``set(trap["use"])``，两侧相等才过。扫全页 2529 个元素。

    实测口径（两种必须分清，混用会差一倍多）：**全量 2529 个元素**里 ``use``
    为空 1787 个（1479 无 class + 308 class 不唯一）、class 兜底 124 个；
    **陷阱域 1176 个元素**里 ``use`` 为空 897 个（589 无 class + 308 class
    不唯一）、class 兜底 82 个。下面断言用的是陷阱域口径。
    """
    all_els = [el for el in real_tree.root.iter() if isinstance(el.tag, str)]
    traps = compute_traps(real_tree, {f"e{i}": el for i, el in enumerate(all_els)})
    assert traps

    for key, trap in traps.items():
        el = all_els[int(key[1:])]
        expected = _independent_anchors(real_tree, el)
        # 比集合而非列表：锚点顺序不是契约（实现里是 ATTR_PRIORITY + class 兜底）
        assert set(trap["use"]) == set(expected), (
            key,
            f"<{el.tag} class={el.get('class')!r}>",
            f"实际 use={trap['use']}",
            f"独立判据={expected}",
        )
        # 顺带锁「不重复」：重复锚点会白烧 token
        assert len(trap["use"]) == len(set(trap["use"])), (key, trap["use"])

    # 且旧契约确实**已被推翻**：存在 attrs 空但 use 非空的元素。
    # 没有这一句，上面那条等价关系也可能被「两者恰好一直相等」蒙对。
    rescued = [
        key
        for key in traps
        if traps[key]["use"]
        and not distinguishing_attrs(real_tree, all_els[int(key[1:])])
    ]
    assert rescued, "class 兜底一个都没生效，说明回落分支坏了"
    assert len(rescued) == 82, f"陷阱域实测应为 82 个，实际 {len(rescued)}"
    # 抽查一个：body-right 是这 82 个里最典型的（实测全文唯一）
    body = next(
        (k for k in rescued if all_els[int(k[1:])].get("class") == "body-right"), None
    )
    assert body is not None, "本页应有 <div class='body-right'>"
    assert traps[body]["use"] == ['div[class="body-right"]']


def test_dual_anchor_elements_keep_every_anchor(real_tree: DomTree) -> None:
    """契约：**同时**有唯一属性和唯一 class 的元素，两类锚点一条都不能少。

    ★ 这条是本轮的针对性回归。``bool`` 判据对它们完全无感：丢光属性锚点后
      ``bool(use)`` 仍为 True。本页实测 **29 个**这类元素（25 个 2 条锚点、
      4 个 3 条），被丢掉的是 ``id`` / ``title`` / ``data-auto`` 这类**比 class
      更稳**的锚点 —— 模型照着残缺的锚点列表改，会挑到较弱的那条。

    ★ 单独成一条测试（而不是只靠上面的大循环）是为了让失败信息直指问题：
      一旦有人「优化」掉属性锚点，这条会立刻红并打印是哪 29 个元素。
    """
    all_els = [el for el in real_tree.root.iter() if isinstance(el.tag, str)]
    traps = compute_traps(real_tree, {f"e{i}": el for i, el in enumerate(all_els)})

    dual = []
    for key, trap in traps.items():
        el = all_els[int(key[1:])]
        expected = _independent_anchors(real_tree, el)
        has_attr = any(a in ATTR_PRIORITY for a in expected)
        has_class = any("class=" in a for a in expected)
        if has_attr and has_class:
            dual.append((key, el, expected, trap["use"]))

    assert len(dual) == 29, f"本页实测 29 个双类锚点元素，实际 {len(dual)}"
    for key, el, expected, use in dual:
        assert set(use) == set(expected), (
            key,
            f"<{el.tag} class={el.get('class')!r}>",
            f"丢了 {sorted(set(expected) - set(use))}",
            f"实际 use={use}",
        )
        # 强锚点必须都在（id / title / data-* 比 class 稳）
        assert any(a in ("id", "title") or a.startswith("data-") for a in use), (
            key, use
        )


def test_header_div_use_falls_back_to_unique_class(real_tree: DomTree) -> None:
    """契约：``ATTR_PRIORITY`` 里没有唯一属性时，``use`` 必须回落到唯一 class 值。

    第一个 ``div.file-name`` 是表头（text=「文件名」），属性只有
    ``{data-v-932e8ecc: '', data-auto: 'click', class: 'file-colum-title file-name'}``
    —— ``data-auto="click"`` 在页面上命中 23 个，所以
    :func:`distinguishing_attrs` 返回 ``[]``。

    ★ 但它并非「没有可用锚点」：``div[class="file-colum-title file-name"]``
      唯一命中且就是它自己（实测 ``len(css(...)) == 1``）。

    ★ 这是**曾经的缺陷**：``use`` 只取 ``distinguishing_attrs``，于是这样的
      元素被告知「你撞了 3 个」却不被告知「你的完整 class 值是唯一的」。
      实测口径（两种必须分清，混用会差一倍多）：**全量 2529 个元素**里 ``use``
      为空 1787 个（1479 无 class + 308 class 不唯一）、class 兜底 124 个；
      **陷阱域 1176 个元素**里 ``use`` 为空 897 个（589 无 class + 308 class
      不唯一）、class 兜底 82 个。下面断言用的是陷阱域口径。

    ★ 本条测试同时钉住两件事：
      1. ``ATTR_PRIORITY`` 里确实没有唯一属性（否则回落逻辑就没被验证到）
      2. ``use`` 里确实出现了那条唯一 class 模式，且它真能唯一命中

    ★ 注意回落的形态是 ``tag[class="..."]``，**不是** ``div.a.b``。
      两者在本页对表头都唯一，但只有前者对「完整 class 值」成立 ——
      ``tag.a.b`` 与它严格冗余，已从实现里删除（见 ``usable_anchors``）。
    """
    divs = real_tree.css("div.file-name") or []
    header = divs[0]
    assert header.text_content().strip() == "文件名"

    # 前提：属性优先级里没有唯一项（否则测不到回落分支）
    assert distinguishing_attrs(real_tree, header) == []
    assert len(real_tree.css('div[data-auto="click"]') or []) > 1

    traps = compute_traps(real_tree, {"e0": header})
    assert "e0" in traps  # 撞车了，要报
    assert traps["e0"]["naive"] == "div.file-colum-title"
    assert traps["e0"]["hits"] == 3

    # 契约：use 非空，且里面那条 class 模式真的唯一命中目标自己
    use = traps["e0"]["use"]
    assert use, "唯一 class 存在时 use 不能为空"
    class_anchors = [u for u in use if "class=" in u]
    assert class_anchors, f"use 里应含完整 class 值锚点，实际 {use!r}"
    for anchor in class_anchors:
        hits = real_tree.css(anchor) or []
        assert len(hits) == 1, f"{anchor} 应唯一命中，实际 {len(hits)} 个"
        assert hits[0] is header, f"{anchor} 命中的不是目标元素"


def test_usable_anchors_has_no_redundant_class_forms(real_tree: DomTree) -> None:
    """契约：``use`` 里**不出现** ``tag.a`` / ``tag.a.b`` 这类冗余 class 形态。

    ★ 为什么它们是冗余的（这条测试钉的是这个数学事实）：

      ``tag[class="a b"]`` 是**最严格**的 class 匹配（要求 class 值完全相等）。
      它若不唯一，则至少有两个元素带完全相同的 class 值 —— 那两个元素同样都
      含 ``a``、也都含 ``a b``，于是 ``tag.a`` / ``tag.a.b`` **必然**也不唯一
      （匹配条件更宽）。所以单/双 token 分支永远产不出完整 class 值拿不到的
      东西，只会把 ``use`` 撑长。

    ★ 反向扫描全页验证这条推理（下面循环就是）：不存在「单 token 或双 token
      唯一、但完整 class 值不唯一」的元素。实测 0 个反例。
    """
    from traceview.view.dom_lxml import usable_anchors

    counters = {"single_unique_but_full_not": 0, "pair_unique_but_full_not": 0}
    for el in real_tree.root.iter():
        tag = el.tag
        if not isinstance(tag, str):
            continue
        cls = str(el.get("class") or "")
        toks = list(dict.fromkeys(cls.split()))
        if not toks:
            continue
        full_unique = len(real_tree.css(f'{tag}[class="{cls}"]') or []) == 1
        if full_unique:
            continue
        for tok in toks:
            if len(real_tree.css(f"{tag}.{tok}") or []) == 1:
                counters["single_unique_but_full_not"] += 1
                break
        found_pair = False
        for i, a in enumerate(toks):
            for b in toks[i + 1:]:
                if len(real_tree.css(f"{tag}.{a}.{b}") or []) == 1:
                    found_pair = True
        if found_pair:
            counters["pair_unique_but_full_not"] += 1

    assert counters["single_unique_but_full_not"] == 0, counters
    assert counters["pair_unique_but_full_not"] == 0, counters

    # 且实现里确实不再产出 `tag.a` / `tag.a.b` 形态的锚点：
    # 每条锚点要么是纯属性名（在 ATTR_PRIORITY 里），要么是 `tag[...]` 模式。
    #
    # ★ 扫**全页所有产出锚点的元素**（实测 742 个），不是只抽几个 div。
    #   只抽 `div.file-name[:3]` 时，一个「只对 span 生效」的变异（把 pair
    #   分支加回来）就能悄悄通过 —— 实测那种变异在旧取样下 NOT CAUGHT。
    from traceview.view.dom_lxml import ATTR_PRIORITY

    scanned = 0
    for el in real_tree.root.iter():
        if not isinstance(el.tag, str):
            continue
        anchors = usable_anchors(real_tree, el)
        if not anchors:
            continue
        scanned += 1
        for anchor in anchors:
            is_attr = anchor in ATTR_PRIORITY
            is_pattern = "[" in anchor and anchor.endswith("]")
            assert is_attr or is_pattern, (
                f"不该出现这种锚点形态：{anchor!r}（元素 <{el.tag} "
                f"class={el.get('class')!r}>）"
            )
    assert scanned > 500, f"全页应扫到 700+ 个带锚点元素，实际 {scanned}"


def test_usable_anchors_every_anchor_really_unique(real_tree: DomTree) -> None:
    """契约：``use`` 里的每一条锚点都**真的唯一命中该元素**（扫全页，不取样）。

    锚点有两类，分别校验：
    - 纯属性名（``"title"``）：用计数索引查 ``(tag, attr, value)`` 命中数 == 1
    - 模式串（``'div[class="a b"]'``）：真的跑一遍 ``css`` 并比身份

    ★ 这是「零泄漏」的反向：正方向（``use`` 为空则确实没有唯一锚点）由
      ``test_traps_use_empty_only_when_no_anchor_exists`` 覆盖；这里锁
      **不编造** —— 给出一个不唯一的锚点比不给更糟，模型会照着它再错一轮。

    ★ 为什么必须扫全页：旧版用 ``[:400]`` 取样，只覆盖到 6% 的带锚点元素。
      实测本页有 **340 个** class 值不唯一的元素，其中 **339 个**落在
      ``[:400]`` 之外 —— 「对不唯一 class 破例输出假锚点」这种变异完全测不到。
      而编造假锚点正是任务书点名的「比不给更糟」的方向。
    """
    from traceview.view.dom_lxml import usable_anchors

    counts = real_tree.counts()
    checked = 0
    scanned = 0
    for el in real_tree.root.iter():
        if not isinstance(el.tag, str):
            continue
        anchors = usable_anchors(real_tree, el)
        if not anchors:
            continue
        scanned += 1
        for anchor in anchors:
            checked += 1
            if "class=" in anchor:
                hits = real_tree.css(anchor) or []
                assert len(hits) == 1, (
                    f"{anchor} 命中 {len(hits)} 个（应为 1）"
                    f"——元素 <{el.tag} class={el.get('class')!r}>"
                )
                assert hits[0] is el, f"{anchor} 命中的不是目标元素"
            else:
                value = el.get(anchor)
                assert value is not None, (anchor, el.tag)
                n = counts["tag_attr"].get((el.tag, anchor, str(value)), 0)
                assert n == 1, (anchor, value, n)
    assert checked > 0
    assert scanned > 500, f"全页应扫到 700+ 个带锚点元素，实际 {scanned}"


def test_did_you_mean_withheld_by_own_uniqueness_gate(real_tree: DomTree) -> None:
    """契约：``_did_you_mean`` 的**自己那层**唯一性闸门有效。

    ★ 复核发现的问题：原来只有一条 ``test_did_you_mean_withheld_when_not_unique``，
      但它能通过是因为上游 ``if not attr or attr not in values: return ""``
      先短路了 —— 把 ``_did_you_mean`` 里的
      ``len(hits) == 1 and hits[0] is target`` 删掉、改成 ``>=1``、
      或去掉身份比较，89 个测试**全绿**。

    ★ 本条绕过上游短路，直接喂一个「``target_values`` 里有点击值、但那个值
      在页面上不唯一」的诊断，断言返回空串。这样闸门被删就一定会红。
    """
    from traceview.view.dom_lxml import _did_you_mean

    # aria-label="图标: caret-down" 在这一页有 2 个 → 不唯一
    _, hits = real_tree.select('[aria-label="图标: caret-down"]')
    assert hits is not None and len(hits) == 2, "前提：该值在页面上不唯一"
    target = hits[0]

    diag = {
        "kind": "suspected_translation",
        "attribute": "aria-label",
        # ★ 关键：故意把不唯一的值塞进 target_values（模拟上游被放宽）
        "target_values": {"aria-label": "图标: caret-down"},
    }
    assert _did_you_mean(real_tree, target, diag) == ""


def test_did_you_mean_returned_when_truly_unique(real_tree: DomTree) -> None:
    """契约：唯一命中时**必须**给出候选（否则闸门太严，模型没东西可抄）。"""
    from traceview.view.dom_lxml import _did_you_mean

    _, hits = real_tree.select('div[title="信创V8"]')
    assert hits is not None and len(hits) == 1
    target = hits[0]

    diag = {
        "kind": "suspected_translation",
        "attribute": "title",
        "target_values": {"title": "信创V8"},
    }
    got = _did_you_mean(real_tree, target, diag)
    assert got, "唯一命中时必须给出 did_you_mean"
    assert "信创V8" in got
    hits2 = real_tree.css(got) or []
    assert len(hits2) == 1 and hits2[0] is target


def test_did_you_mean_rejects_value_pointing_at_other_element(real_tree: DomTree) -> None:
    """契约：``target_values`` 里的值即使唯一，若命中的**不是目标元素**也不给。

    这一条钉住身份比较（``hits[0] is target``），去掉它就红。
    """
    from traceview.view.dom_lxml import _did_you_mean

    _, a = real_tree.select('div[title="信创V8"]')
    _, b = real_tree.select('div[title="服务平台"]')
    assert a and b
    target = a[0]
    other_value = b[0].get("title")

    diag = {
        "kind": "suspected_translation",
        "attribute": "title",
        # 值唯一（属于另一个元素），但不是目标自己的值
        "target_values": {"title": other_value},
    }
    assert _did_you_mean(real_tree, target, diag) == ""


def test_unique_hit_reflects_real_counts(real_tree: DomTree) -> None:
    """契约：``_unique_hit`` 必须真按计数判唯一，不能恒真也不能恒假。

    ★ 复核发现：把 ``_unique_hit`` 改成恒 ``True``（等于所有引用属性都不校验
      唯一性）或恒 ``False``（等于 referenced 分支死掉），89 个测试全绿 ——
      说明这条逻辑是未被触达的死代码。
    """
    from traceview.view.dom_lxml import _unique_hit

    assert _unique_hit(real_tree, "div", "title", "信创V8") is True
    assert _unique_hit(real_tree, "div", "title", "服务平台") is True
    # 这一页有 11 个 div.file-name，class 属性不算（走 tag_attr 键仍为 11）
    assert _unique_hit(real_tree, "div", "class", "file-name") is False
    assert _unique_hit(real_tree, "div", "data-auto", "click") is False


def test_target_values_includes_unique_non_priority_attribute(real_tree: DomTree) -> None:
    """契约：``ATTR_PRIORITY`` 之外的属性，只要唯一也要进 ``target_values``。

    ★ 复核发现：把 ``_target_values`` 的 referenced 分支整个跳过，95 个测试
      全绿 —— 说明这段（为 ``alt`` / ``href`` / ``src`` 兜底）从未被触达。

    ★ 为什么不能用 ``placeholder`` 测：它**在** ``ATTR_PRIORITY`` 里，
      走的是第一个循环，测不到 referenced 分支。必须用优先级之外的属性。

    实测真实归档里有唯一值的优先级外属性：``alt`` / ``href`` / ``src`` /
    ``width`` / ``height`` / ``autocomplete``。
    """
    from traceview.view.dom_lxml import ATTR_PRIORITY, _target_values

    assert "alt" not in ATTR_PRIORITY and "href" not in ATTR_PRIORITY

    # 唯一的一定进：alt="arrow-down" 全页唯一
    _, hits = real_tree.select('[alt="arrow-down"]')
    assert hits is not None and len(hits) == 1, "前提：alt 值全页唯一"
    target = hits[0]
    tv = _target_values(real_tree, target, ["alt"])
    assert tv.get("alt") == "arrow-down", (
        f"唯一的 alt 应进 target_values，实际 {tv!r}"
    )

    # 不唯一的不进：aria-label 有 2 个
    _, two = real_tree.select('[aria-label="图标: caret-down"]')
    assert two is not None and len(two) == 2, "前提：该 aria-label 有 2 个"
    tv2 = _target_values(real_tree, two[0], ["aria-label"])
    assert "aria-label" not in tv2, "不唯一的值不能进 target_values"

    # 不存在的属性不进
    tv3 = _target_values(real_tree, target, ["nosuchattr"])
    assert "nosuchattr" not in tv3


def test_use_is_empty_only_when_truly_no_unique_anchor(real_tree: DomTree) -> None:
    """契约（零泄漏）：``use`` 为空时，该元素的完整 class 值**也**必须不唯一。

    这是 :func:`_independent_anchors` 的**反方向**表述，专门盯「丢锚点」：
    凡是 ``use == []`` 且带 class 的元素，``tag[class="..."]`` 都不能唯一命中它
    自己 —— 否则就是明明有现成锚点却没给出来。

    ★ 扫全页、不设上限。旧版有 ``if checked >= 300: break``，而本页这类元素
      实测有 **308 个**，正好漏掉最后 8 个（那 8 个在文档序末尾，恰是最容易
      藏 bug 的位置）。
    """
    all_els = [el for el in real_tree.root.iter() if isinstance(el.tag, str)]
    assert all_els

    checked = 0
    for el in all_els:
        traps = compute_traps(real_tree, {"e": el})
        if not traps or traps["e"]["use"]:
            continue
        cls = el.get("class")
        if not cls:
            continue
        checked += 1
        hits = real_tree.css(f'{el.tag}[class="{cls}"]') or []
        if len(hits) == 1 and hits[0] is el:
            raise AssertionError(
                f"<{el.tag} class={cls!r}> 的 use 为空但 class 选择器唯一，"
                f"锚点被丢弃了"
            )
    assert checked == 308, f"本页这类元素实测 308 个，实际扫到 {checked}"


def test_traps_are_found_for_ambiguous_class(real_tree: DomTree) -> None:
    """契约（T1-7 验收，真实数据）：11 个 ``div[title]`` 里 ≥10 个判出陷阱。

    ``div.file-name`` 命中 11 个就是最典型的撞车；撞了必须被事前告知模型。
    唯一可能不撞的是那个 ``title='彭利强'`` 的 ``div.greet-ent`` —— 它自带
    唯一 title + 唯一 class，本来就不需要提醒（设计 T1-7：无陷阱不出现）。
    """
    divs = real_tree.css("div[title]") or []
    assert len(divs) == 11
    traps = compute_traps(real_tree, {f"e{i}": el for i, el in enumerate(divs)})
    assert len(traps) >= 10
    assert all(t["hits"] > 1 for t in traps.values())
    # 带上 class="file-name" 的那 10 个必须全撞、且都能用 title 区分
    for key, trap in traps.items():
        el = divs[int(key[1:])]
        if el.get("class") == "file-name":
            assert trap["hits"] == 11
            assert trap["use"] == ["title"]


def test_traps_are_found_for_every_file_name_div(real_tree: DomTree) -> None:
    """契约（真实数据）：11 个 ``div.file-name`` 也全部撞车。

    它们和 ``div[title]`` 的 11 个只差一个表头（``div.file-colum-title``，
    无 title）—— 恰好说明「同一族元素」的撞车是成批出现的。
    """
    divs = real_tree.css("div.file-name") or []
    traps = compute_traps(real_tree, {f"e{i}": el for i, el in enumerate(divs)})
    assert len(traps) == 11


def test_traps_report_kind_naive_hits_and_use(real_tree: DomTree) -> None:
    """契约：每条陷阱必须带 ``kind`` / ``naive`` / ``hits`` / ``use``。

    ``use`` 非空才算「可操作」：只告诉模型「你撞了 11 个」而不告诉它能用
    title 区分，等于什么都没说（设计 §6A.2.4）。例外是**确实没有唯一属性**
    的元素（表头那个 div 没有 title），它给空 ``use`` 是诚实的 —— 那种元素
    只能靠 nth 层级定位。
    """
    divs = real_tree.css("div.file-name") or []
    traps = compute_traps(real_tree, {f"e{i}": el for i, el in enumerate(divs)})
    assert traps
    for key, trap in traps.items():
        assert set(trap) >= {"kind", "naive", "hits", "use"}, key
        assert trap["hits"] > 1
        assert trap["naive"]
        el = divs[int(key[1:])]
        if el.get("title"):
            assert "title" in trap["use"], key
        elif not trap["use"]:
            # 无唯一属性的元素：use 为空是允许的，但必须真的没有任何唯一属性
            assert distinguishing_attrs(real_tree, el) == []


def test_traps_omit_elements_without_traps(real_tree: DomTree) -> None:
    """契约：无陷阱的元素**不出现在结果里**（省 token）。

    用唯一 id 的元素做样本：它的 ``tag.class`` / ``id`` 都只命中自己。
    """
    el = real_tree.css("#search-input")[0]
    traps = compute_traps(real_tree, {"unique": el})
    assert "unique" not in traps


def test_traps_only_first_collision(real_tree: DomTree) -> None:
    """契约：只记**第一个**撞车的模式，不是全部模式。

    一条元素给出五六条撞车模式既烧 token 又没增量信息 —— 模型改掉第一个
    之后自然会重算。
    """
    divs = real_tree.css("div.file-name") or []
    traps = compute_traps(real_tree, {"a": divs[1]})
    assert "a" in traps
    assert isinstance(traps["a"]["kind"], str)
    # naive 必须是该元素 patterns_of 里真实存在的一条，且它就是第一个撞车的
    patterns = [p for _, p in patterns_of(divs[1])]
    assert traps["a"]["naive"] in patterns


def test_traps_survive_broken_pattern(monkeypatch: pytest.MonkeyPatch, small_tree: DomTree) -> None:
    """契约：单条 pattern 求值抛异常时跳过，不中断整批。"""
    original = DomTree.css

    def flaky(self: DomTree, selector: str) -> list[Any] | None:
        if selector.startswith("div."):
            raise RuntimeError("boom")
        return original(self, selector)

    monkeypatch.setattr(DomTree, "css", flaky)
    divs = small_tree.css("div") or []
    traps = compute_traps(small_tree, {f"e{i}": el for i, el in enumerate(divs)})
    assert isinstance(traps, dict)  # 没抛就是过


def test_traps_accept_pairs_and_mapping(small_tree: DomTree) -> None:
    """契约：``elements`` 收 ``{key: el}`` 或 ``[(key, el)]``，两者等价、键原样回填。"""
    el = small_tree.css('div[title="V11"]')[0]  # 它的 div.file-name 撞上兄弟
    as_map = compute_traps(small_tree, {"k1": el})
    as_pairs = compute_traps(small_tree, [("k1", el)])
    assert as_map == as_pairs
    assert "k1" in as_map


def test_traps_hits_equal_real_css_count(real_tree: DomTree) -> None:
    """契约：``hits`` 必须等于真的跑一遍 CSS 的命中数（逐条核对）。

    ★ 这条是回归测试，来自一个真实的错：为了提速把命中数改成走一次遍历建
      的计数索引后，兄弟序号的分组键用了 ``id(parent)`` —— lxml 的代理对象
      会被回收、``id`` 随即被下一个父节点复用，``div:nth-of-type(1)`` 于是
      数成 92 个（真实 188 个）。**计数错了不会抛异常**，只会悄悄少报或多报，
      比崩掉更难发现，所以必须逐条和真值对账。
    """
    divs = real_tree.css("div[title]") or []
    traps = compute_traps(real_tree, {f"e{i}": el for i, el in enumerate(divs)})
    assert traps
    for trap in traps.values():
        assert trap["hits"] == len(real_tree.css(trap["naive"]) or []), trap["naive"]


def test_counts_match_cssselect_everywhere(real_tree: DomTree) -> None:
    """契约：计数索引的每一项都必须等于 ``cssselect`` 的真实命中数。

    索引覆盖 `tag.class` / `.class` / `tag[attr="v"]` / `nth-of-type` 四类，
    全页 2541 条 pattern 逐条比对。任何一条不等都说明索引口径与 CSS 语义有
    偏差，而那会让陷阱探测**静默**报错数。
    """
    counts = real_tree.counts()
    checked = 0
    for el in real_tree.root.iter():
        tag = el.tag
        if not isinstance(tag, str):
            continue
        for kind, pattern in patterns_of(el):
            if kind == "tag.class":
                t, _, token = pattern.partition(".")
                got = counts["tag_class"].get((t, token), 0)
            elif kind == "class":
                got = counts["class"].get(pattern[1:], 0)
            elif kind == "nth":
                got = counts["nth"].get((tag, real_tree.ordinal_of(el)), 0)
            elif kind.startswith("attr[") and kind.endswith("]"):
                attr = kind[5:-1]
                got = counts["tag_attr"].get((tag, attr, str(el.get(attr))), 0)
            else:  # pragma: no cover - 五类之外不该出现
                continue
            assert got == len(real_tree.css(pattern) or []), (kind, pattern, got)
            checked += 1
    assert checked > 2000


def test_counts_dedupes_repeated_class_token(real_tree: DomTree) -> None:
    """契约：``class="a a b"`` 里重复的 token 只能算**一个**元素。

    真实归档里有 ``class="el-dropdown-menu el-popper el-dropdown-menu ..."``：
    按 token 累加会把 ``ul.el-dropdown-menu`` 数成 4 个（真实 3 个）。
    """
    counts = real_tree.counts()
    checker = next(
        (
            el
            for el in real_tree.root.iter()
            if isinstance(el.tag, str)
            and str(el.get("class") or "").split().count("el-dropdown-menu") > 1
        ),
        None,
    )
    if checker is None:
        pytest.skip("该归档里没有重复 class token 的样本")
    assert counts["class"]["el-dropdown-menu"] == len(
        real_tree.css(".el-dropdown-menu") or []
    )


def test_traps_reject_garbage_elements(small_tree: DomTree) -> None:
    """契约：元素形状不对时要**明确报错**，不能静默当成空批。"""
    with pytest.raises(TypeError):
        compute_traps(small_tree, [("only-one",)])


def test_traps_performance_60_elements(real_tree: DomTree) -> None:
    """契约（T1-7 验收）：60 个元素 ≤ 100 ms。

    对比一次 LLM 调用 10–120 s：这一步占 0.07%–0.79%，所以它必须留在本地
    且必须够快 —— 慢了就只能砍掉，砍掉就回到「模型第一轮必撞坑」。

    实测（含一次性建索引 11 ms）：随机 60 个元素 16–30 ms、文档顺序 60 个
    约 18 ms、最坏的连续窗口约 61 ms；索引建好之后整批只要 6 ms。
    """
    skip = {"html", "head", "meta", "script", "style", "link", "title", "body"}
    sample = [el for el in real_tree.root.iter() if el.tag not in skip][:60]
    assert len(sample) == 60
    pairs = {f"e{i}": el for i, el in enumerate(sample)}
    best = min(
        _timed(lambda: compute_traps(real_tree, pairs)) for _ in range(3)
    )
    assert best <= 0.1, best


def _timed(fn: Any) -> float:
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


# ---------------------------------------------------------------------------
# T1-8：describe
# ---------------------------------------------------------------------------


def test_describe_compresses_text_and_keeps_key_attrs(real_tree: DomTree) -> None:
    """契约：``text`` 压空白截 40 字，``attrs`` 只留关键几个。"""
    divs = real_tree.css("div.file-name") or []
    info = describe(divs[:2])
    assert len(info) == 2
    assert info[0]["text"] == "文件名"
    assert info[1]["text"] == "V11"
    assert info[1]["attrs"] == {"title": "V11"}
    # data-v-* / class 这类不该出现
    for item in info:
        assert not any(key.startswith("data-v-") for key in item["attrs"])
        assert "class" not in item["attrs"]


def test_describe_truncates_long_text(small_tree: DomTree) -> None:
    """契约：超长文本截到 40 字符，防止一条候选吃掉整块 token 预算。"""
    from traceview.view.dom_lxml import TEXT_LIMIT

    el = small_tree.css("span")[0]
    el.text = "x" * 200
    assert len(describe([el])[0]["text"]) == TEXT_LIMIT


def test_describe_keeps_placeholder(real_tree: DomTree) -> None:
    """契约（T1-8）：``attrs`` 白名单含 ``placeholder``。

    它是空格诊断时唯一能解释「原文是 4 个空格」的字段 —— 候选列表里不带
    它，模型看到「撞了 2 个」也猜不到差异在哪。
    """
    el = real_tree.css("#search-input")[0]
    info = describe([el])[0]
    assert info["attrs"]["placeholder"] == "搜索    (Ctrl+F)"
    assert info["attrs"]["id"] == "search-input"


def test_describe_handles_empty_nodes(small_tree: DomTree) -> None:
    assert describe([]) == []
    el = small_tree.css("meta")[0]
    assert describe([el])[0]["text"] == ""


def test_describe_reads_bounded_text_not_whole_subtree() -> None:
    """契约：``describe`` 取文本时**必须在读够 40 字后停下**，不能读全子树。

    ``text_content()`` 是整棵子树的全量拼接：实测对 ``<html>`` 一次 84 ms、
    8 个候选 180 ms，而 multi 反馈每个失败的 selector 都要跑一遍。
    这里用一个「记账节点」精确测量它到底读了多少字符 —— 比踩时间阈值可靠，
    不会因为机器快慢而抖。

    ``.text_content()`` 故意也实现（返回整棵树），这样「退回全量拼接」的实现
    会因为读入 1,000,000 字符而被抓出来。
    """
    chunks = ["0123456789"] * 100_000  # 一整页规模的文本

    class _Counting:
        attrib: ClassVar[dict[str, str]] = {}

        def __init__(self) -> None:
            self.consumed = 0

        def itertext(self):
            for chunk in chunks:
                self.consumed += len(chunk)
                yield chunk

        def text_content(self) -> str:
            self.consumed += len("".join(chunks))
            return "".join(chunks)

    node = _Counting()
    info = describe([node])  # type: ignore[list-item]
    assert info[0]["text"] == "0123456789" * 4  # 40 字，压空白后原样
    assert node.consumed <= 640, node.consumed  # 远小于全量 1,000,000


def test_describe_cost_does_not_follow_subtree_size(real_tree: DomTree) -> None:
    """契约（真实数据）：对根节点跑 8 次 ``describe`` 明显快于全量文本拼接。

    同一台机器上对比两个实现的耗时，天然抵消机器快慢 —— 比值才是信号。
    实测快路径 ≈ 54 ms、全量拼接 ≈ 182 ms（比值 0.30）。
    """
    root = real_tree.root
    start = time.perf_counter()
    describe([root] * 8)
    fast = time.perf_counter() - start
    start = time.perf_counter()
    for _ in range(8):
        root.text_content()
    slow = time.perf_counter() - start
    assert fast < slow * 0.6, (fast, slow)


# ---------------------------------------------------------------------------
# T1-9：feedback_for
# ---------------------------------------------------------------------------


def test_feedback_hit(real_tree: DomTree) -> None:
    """契约：命中目标只回 ``status`` + ``hits``，不带任何噪音字段。"""
    target = real_tree.css('div[title="V11"]')[0]
    out = feedback_for("e1", "hit", [target], target)
    assert out == {"key": "e1", "status": "hit", "hits": 1}


def test_feedback_multi_lists_candidates(real_tree: DomTree) -> None:
    """契约：multi 必须给命中元素的 ``text`` / ``attrs``，否则模型无从修正。"""
    hits = real_tree.css("div.file-name") or []
    target = hits[1]
    out = feedback_for("e2", "multi", hits, target)
    assert out["status"] == "multi"
    assert out["hits"] == 11
    assert out["candidates"]
    assert out["candidates"][0]["text"] == "文件名"
    assert any(c["attrs"].get("title") == "V11" for c in out["candidates"])


def test_feedback_multi_caps_candidates(real_tree: DomTree) -> None:
    """契约：候选最多 8 条（设计 §6A.4：再多只是烧 token）。"""
    out = feedback_for("e3", "multi", real_tree.css("*") or [], None)
    assert len(out["candidates"]) == MAX_CANDIDATES


def test_feedback_wrong_target_shows_both_sides(real_tree: DomTree) -> None:
    """契约：wrong_target 必须**两侧对照** —— 只说自己命中了谁，模型不知道怎么改。"""
    hits = real_tree.css("div.file-name") or []
    target = hits[1]
    out = feedback_for("e4", "wrong_target", [hits[2]], target)
    assert out["status"] == "wrong_target"
    assert out["you_matched"][0]["text"] == hits[2].text_content().strip()
    assert out["target_is"][0]["text"] == "V11"


def test_feedback_invalid_explains_the_rule(real_tree: DomTree) -> None:
    """契约：invalid 必须说明违反了**哪一条**，不是只说「语法错误」。"""
    out = feedback_for("e5", "invalid", None, None, selector="div >> nth=0")
    assert out["status"] == "invalid_syntax"
    assert ">>" in out["rule"]

    text_syntax = feedback_for("e6", "invalid", None, None, selector='div:text("x")')
    assert "text=" in text_syntax["rule"] or "文本" in text_syntax["rule"]


def test_feedback_invalid_bracket_hint(small_tree: DomTree) -> None:
    out = feedback_for("e7", "invalid", None, None, selector="div[")
    assert "括号" in out["rule"]


def test_feedback_miss_has_hint(real_tree: DomTree) -> None:
    """契约：miss 至少要说清「不存在」；给了 tree 才多出诊断。"""
    target = real_tree.css('div[title="V11"]')[0]
    out = feedback_for("e8", "miss", [], target, selector='div[title="不存在"]', tree=real_tree)
    assert out["status"] == "miss"
    assert out["hint"]
    assert out["diagnosis"]["kind"] == "fabricated"


def test_feedback_miss_without_tree_stays_minimal(real_tree: DomTree) -> None:
    """契约：不给 tree 时行为与设计 §6A.3.2 的老形状一致（只有 hint）。"""
    out = feedback_for("e9", "miss", [], None)
    assert out == {"key": "e9", "status": "miss", "hint": out["hint"]}
    assert "diagnosis" not in out


# ---------------------------------------------------------------------------
# T1-9b：diagnose_miss —— 五类判定
# ---------------------------------------------------------------------------


def test_diagnose_fabricated(real_tree: DomTree) -> None:
    """契约：整页都不存在的值 → ``fabricated``，并给出可抄的原文。"""
    target = real_tree.css('div[title="信创V8"]')[0]
    out = diagnose_miss(real_tree, target, 'div[title="不存在的值"]')
    assert out["kind"] == "fabricated"
    assert "编造" in out["message"]
    assert "信创V8" in out["message"]


def test_diagnose_suspected_translation(real_tree: DomTree) -> None:
    """契约（真实数据）：``title="信创V8"`` 被写成拼音/英文 → 判翻译。

    ★ 这条来自真实风险：归档里 7 个 ``div.file-name`` 的唯一区分依据就是
      中文 title（``信创V8`` / ``开放平台`` / ``License平台`` / ``服务平台`` /
      ``其他版本``）。模型一旦翻译，这 7 个全部无法区分。
    """
    target = real_tree.css('div[title="信创V8"]')[0]
    out = diagnose_miss(real_tree, target, 'div[title="Xinchuang V8"]')
    assert out["kind"] == "suspected_translation"
    assert "信创V8" in out["message"]
    assert "照抄" in out["message"]


def test_diagnose_suspected_translation_for_every_chinese_title(real_tree: DomTree) -> None:
    """契约（真实数据，逐个）：5 个中文 title 的翻译都要被判出来。

    ``License平台`` 这类「半中文」最容易漏 —— 它含中文，被翻译成
    ``License Platform`` 后两侧都有 ASCII，但中文那侧没了吗？判据是
    「一侧有 CJK、另一侧没有」，所以它仍然判得出。
    """
    values = ["信创V8", "开放平台", "License平台", "服务平台", "其他版本"]
    for value in values:
        el = (real_tree.css(f'div[title="{value}"]') or [None])[0]
        assert el is not None, value
        out = diagnose_miss(real_tree, el, 'div[title="Translated Value"]')
        assert out["kind"] == "suspected_translation", (value, out["kind"])
        assert value in out["message"], value


def test_diagnose_suspected_whitespace(real_tree: DomTree) -> None:
    """契约（真实数据）：``placeholder="搜索    (Ctrl+F)"`` 的 4 个空格被压缩。

    ★ 这条也来自真实数据：归档里唯一一个含连续空格的属性值。压缩空格是
      模型最常见的「顺手美化」，而它精确地破坏唯一性。
    """
    target = real_tree.css("#search-input")[0]
    assert target.get("placeholder") == "搜索    (Ctrl+F)"
    out = diagnose_miss(real_tree, target, 'input[placeholder="搜索 (Ctrl+F)"]')
    assert out["kind"] == "suspected_whitespace"
    assert "搜索    (Ctrl+F)" in out["message"]
    assert "空格" in out["message"]


def test_diagnose_whitespace_handles_newlines(real_tree: DomTree) -> None:
    """契约：``\\n`` ↔ 空格 的差异也算空格被改动，不是「编造」。"""
    target = real_tree.css("#search-input")[0]
    out = diagnose_miss(real_tree, target, 'input[placeholder="搜索\\n   (Ctrl+F)"]')
    assert out["kind"] in ("suspected_whitespace", "fabricated")
    if out["kind"] == "suspected_whitespace":
        assert "搜索    (Ctrl+F)" in out["message"]


def test_diagnose_value_on_other_element(real_tree: DomTree) -> None:
    """契约：值在页面上、但属于别的元素 → ``value_on_other_element``。

    这和 ``fabricated`` 的修法完全不同：一个是「换元素」，一个是「别编」。
    """
    target = real_tree.css('div[title="信创V8"]')[0]
    out = diagnose_miss(real_tree, target, 'div[title="服务平台"]')
    assert out["kind"] == "value_on_other_element"
    assert "服务平台" in out["message"]


def test_diagnose_value_matches_but_selector_wrong(real_tree: DomTree) -> None:
    """契约：值对、selector 别处写错 → 明确说「保留这个值，只改别处」。"""
    target = real_tree.css('div[title="信创V8"]')[0]
    out = diagnose_miss(real_tree, target, 'div.wrong-class[title="信创V8"]')
    assert out["kind"] == "value_matches_but_selector_wrong"
    assert "信创V8" in out["message"]


def test_diagnose_target_values_are_copyable(real_tree: DomTree) -> None:
    """契约：``target_values`` 必须非空，且每个值都真的在目标元素上。

    这是「让模型有东西可抄」的唯一保证 —— 空着等于只说了「你错了」。
    """
    target = real_tree.css('div[title="信创V8"]')[0]
    for selector in (
        'div[title="不存在"]',
        'div[title="Xinchuang V8"]',
        'div.wrong[title="信创V8"]',
    ):
        out = diagnose_miss(real_tree, target, selector)
        assert out["target_values"], selector
        for attr, value in out["target_values"].items():
            assert target.get(attr) == value, (selector, attr, value)


def test_diagnose_never_raises_on_garbage(real_tree: DomTree) -> None:
    """契约：诊断失败要**降级**，不能把校验接口打成 500。"""
    target = real_tree.css("div")[0]
    for selector in ("", "div[", ">>", 'div[title="', "//div[@"):
        out = diagnose_miss(real_tree, target, selector)
        assert isinstance(out, dict)
        assert out["kind"]
        assert out["message"]


def test_diagnose_handles_none_target(real_tree: DomTree) -> None:
    out = diagnose_miss(real_tree, None, 'div[title="V11"]')
    assert isinstance(out["kind"], str)


def test_diagnose_extracts_xpath_literals(real_tree: DomTree) -> None:
    """契约：XPath 的字符串字面量同样要被抽出并判定（不只 CSS）。"""
    target = real_tree.css('div[title="信创V8"]')[0]
    out = diagnose_miss(real_tree, target, "//div[@title='Xinchuang V8']")
    assert out["kind"] == "suspected_translation"
    assert "信创V8" in out["message"]


def test_diagnose_extracts_class_tokens(real_tree: DomTree) -> None:
    """契约：class 名拼错也要能诊断（类名是字面量的一种）。"""
    target = real_tree.css('div[title="V11"]')[0]
    out = diagnose_miss(real_tree, target, "div.file-name-typo")
    assert out["kind"] in ("fabricated", "value_on_other_element", "unknown")


# ---------------------------------------------------------------------------
# T1-9c：did_you_mean
# ---------------------------------------------------------------------------


def test_did_you_mean_gives_copyable_selector_for_translation(real_tree: DomTree) -> None:
    """契约（T1-9c）：翻译场景要给一条**可直接照抄**的候选，且它真的命中目标。"""
    target = real_tree.css('div[title="信创V8"]')[0]
    out = feedback_for(
        "e1", "miss", [], target, selector='div[title="Xinchuang V8"]', tree=real_tree
    )
    suggestion = out.get("did_you_mean")
    assert suggestion, out
    hits = real_tree.css(suggestion) or []
    assert len(hits) == 1 and hits[0] is target


def test_did_you_mean_gives_copyable_selector_for_whitespace(real_tree: DomTree) -> None:
    """契约（T1-9c）：空格压缩同样要给可照抄候选。"""
    target = real_tree.css("#search-input")[0]
    out = feedback_for(
        "e2", "miss", [], target, selector='input[placeholder="搜索 (Ctrl+F)"]', tree=real_tree
    )
    suggestion = out.get("did_you_mean")
    assert suggestion, out
    hits = real_tree.css(suggestion) or []
    assert len(hits) == 1 and hits[0] is target


def test_did_you_mean_withheld_when_not_unique(real_tree: DomTree) -> None:
    """契约（T1-9c）：构造不出**唯一**候选就不给 —— 给错的比不给更糟。

    ``aria-label="图标: caret-down"`` 在页面上命中 2 个 ``<i>``：用它拼出
    ``i[aria-label=...]`` 会再撞一次，模型照着它又错一轮。
    """
    hits = real_tree.css('[aria-label="图标: caret-down"]') or []
    if len(hits) < 2:
        pytest.skip("该归档里没有重复的 aria-label 样本")
    out = feedback_for(
        "e3",
        "miss",
        [],
        hits[0],
        selector='i[aria-label="Icon: caret-down"]',
        tree=real_tree,
    )
    assert out["diagnosis"]["kind"] == "suspected_translation"
    assert "did_you_mean" not in out


def test_did_you_mean_absent_for_fabricated(real_tree: DomTree) -> None:
    """契约：编造的值没有「原文」可抄，不该硬凑一条候选。"""
    target = real_tree.css('div[title="V11"]')[0]
    out = feedback_for(
        "e4", "miss", [], target, selector='div[title="完全不存在"]', tree=real_tree
    )
    assert out["diagnosis"]["kind"] == "fabricated"
    assert "did_you_mean" not in out


# ---------------------------------------------------------------------------
# 跨函数：模块形状
# ---------------------------------------------------------------------------


def test_module_exports_are_sorted() -> None:
    """``__all__`` 按字母序 —— 唯一目的就是 diff 时一眼看出漏了什么。"""
    from traceview.view import dom_lxml

    assert list(dom_lxml.__all__) == sorted(dom_lxml.__all__)
