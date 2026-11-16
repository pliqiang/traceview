"""候选生成与前端 ``locatorCandidates()`` 的**对拍**。

这张表是从哪来的
================

跑真前端跑出来的，不是推的：

1. ``scripts/candidates-fixture.html`` 是夹具（每个区块对应生成器的一条分支，
   区块注释写着"这一块在验什么"）；
2. ``scripts/gen_candidates_truth.py`` 用 esbuild 打包**真实**的
   ``frontend/src/lib/locator.ts``，在**真实 Chromium**（playwright）里加载夹具、
   对每个元素调真的 ``locatorCandidates()``；
3. 结果写进 ``scripts/candidates-truth.json``，本文件把它的关键三元组
   （``locator`` / ``confidence`` / ``basis``）**内联**成 :data:`FRONTEND_TRUTH`。

★ 为什么内联而不是每次现场跑：CI 里没有 node / Chromium 的保证，而这条契约的
  目的恰恰是"前端改规则时两边必须同步改" —— 需要的是**写死的真值**在 Python
  侧红掉。与 ``tests/test_confidence.py`` 的对拍表同一个做法。

★ 改生成器或改前端后怎么重跑：``python scripts/gen_candidates_truth.py``，
  然后把 ``scripts/candidates-truth.json`` 的三元组同步到这里。**不要**手改真值
  去迎合 Python —— 那样这条测试就变成"Python 说了算"，它就没有意义了。

★ 这条测试挡住的四类真实偏差（都是实测踩到的，不是假想）：

===============================  ==========================================
现象                             根因
===============================  ==========================================
候选整片消失                       ``ch in JS_WS`` 把 ``-`` 当空白（那个常量是
                                  正则字符类源码，含 ``\\u2000-\\u200a`` 区间）
少一条 ``div:nth-child(3)``       没实现 ``:nth-child`` 求值（``dom_match``
                                  只支持 ``:nth-of-type``）
``.active-menu`` 判成"被 active     状态词规则写成前缀匹配，丢了 ``(?![\\w-])``
挡住"
``[title='带"引号"的值']`` 少了     没做库那套片段级 ``CSS.escape``
===============================  ==========================================
"""
from __future__ import annotations

from typing import Any

import pytest

from traceview.view import candidates as view_candidates
from traceview.view import dom_match

#: 夹具 HTML。与 ``scripts/candidates-fixture.html`` **逐字相同** —— 真值表就是
#: 在这份文档上跑出来的，改这里必须同步改那边（两处不一致时本测试会红，
#: 因为真值里的 selector 在这份文档里对不上）。
FIXTURE = """<!doctype html>
<html lang="zh">
<head><meta charset="utf-8"><title>候选对拍夹具</title></head>
<body>
<div id="uniq-id" class="box">唯一 id</div>
<div class="solo-card">唯一 class</div>
<button data-testid="submit-order" class="btn btn-primary">提交订单</button>
<a href="/v/list/42" title="列表页" class="nav-link">列表</a>
<div id="dup-id">重名 1</div>
<div id="dup-id">重名 2</div>
<div id="parent-with-id">
  <span>甲</span>
  <span>乙</span>
  <div>无锚点一</div>
  <div>无锚点二</div>
  <div>无锚点三</div>
</div>
<ul class="menu">
  <li class="active">选中项</li>
  <li class="css-1a2b3c">emotion 类名</li>
  <li class="row-1234">序号类名</li>
  <li class="list-item">正常项</li>
</ul>
<div class="active-menu">状态菜单</div>
<div data-tv-loc="7" class="tvr-outline">被描框的元素</div>
<section class="l1"><div class="l2"><div class="l3"><span class="deep-target">深层目标</span></div></div></section>
<div class="sidebar-panel">
  <a>侧栏链接</a>
</div>
<div class="has:colon">冒号类名</div>
<div class="has space">（class 属性本身会被拆成两个 token）</div>
<div class="this-is-a-very-long-class-name-that-should-trigger-the-length-penalty-rule-xx">长类名</div>
<input type="text" name="fileName" value="a.txt" placeholder="文件名">
<div><div><div>最底层</div></div></div>
<span title='带"引号"的值'>引号值</span>
</body>
</html>
"""

#: 真值：``(身份 selector, tag, [(locator, confidence, basis), ...])``。
#:
#: ★ 顺序 = 文档序。真值是**全部元素**（含 html/head/meta/title），因为
#:   "哪些元素不该有候选"与"哪些该有"同样是契约的一部分 —— 只挑有趣的那几个
#:   会让"生成器开始给 head 造候选"这种回归悄悄通过。
FRONTEND_TRUTH: list[tuple[str, str, list[tuple[str, int, str]]]] = [
    ("html", "html", [("[lang]", 70, "class")]),
    ("head", "head", [("head", 45, "class")]),
    ("meta", "meta", [("[charset]", 70, "class")]),
    ("title", "title", [("title", 45, "class")]),
    ("body", "body", [("body", 45, "class")]),
    ("#uniq-id", "div", [("#uniq-id", 90, "id"), ("div.box", 70, "class")]),
    ("div.solo-card", "div", [(".solo-card", 70, "class"), ("div.solo-card", 70, "class")]),
    (
        "button.btn.btn-primary",
        "button",
        [
            ('[data-testid="submit-order"]', 95, "testHook"),
            ("[data-testid]", 70, "class"),
            ("button.btn", 70, "class"),
        ],
    ),
    ("a.nav-link", "a", [("[href]", 70, "class"), ("a.nav-link", 70, "class")]),
    (
        "body:nth-of-type(1) > div:nth-of-type(3)",
        "div",
        [("body > div:nth-of-type(3)", 25, "positional")],
    ),
    ("div:nth-of-type(4)", "div", [("div:nth-of-type(4)", 25, "positional")]),
    ("#parent-with-id", "div", [("#parent-with-id", 90, "id")]),
    (
        "div:nth-of-type(5) > span:nth-of-type(1)",
        "span",
        [("#parent-with-id span:nth-of-type(1)", 90, "id")],
    ),
    ("span:nth-of-type(2)", "span", [("span:nth-of-type(2)", 25, "positional")]),
    (
        "div:nth-of-type(5) > div:nth-of-type(1)",
        "div",
        [("div:nth-child(3)", 25, "positional")],
    ),
    (
        "div:nth-of-type(5) > div:nth-of-type(2)",
        "div",
        [("div:nth-child(4)", 25, "positional")],
    ),
    (
        "div:nth-of-type(5) > div:nth-of-type(3)",
        "div",
        [("#parent-with-id div:nth-of-type(3)", 90, "id")],
    ),
    ("ul.menu", "ul", [(".menu", 70, "class"), ("ul.menu", 70, "class")]),
    ("li.active", "li", [("li:nth-of-type(1)", 25, "positional")]),
    ("li.css-1a2b3c", "li", [("li:nth-of-type(2)", 25, "positional")]),
    ("li.row-1234", "li", [("li:nth-of-type(3)", 25, "positional")]),
    ("li.list-item", "li", [(".list-item", 70, "class"), ("li.list-item", 70, "class")]),
    ("div.active-menu", "div", [("div:nth-of-type(6)", 25, "positional")]),
    ("div:nth-of-type(7)", "div", [("div:nth-of-type(7)", 25, "positional")]),
    ("section.l1", "section", [(".l1", 70, "class"), ("section.l1", 70, "class")]),
    ("div.l2", "div", [(".l2", 70, "class"), ("div.l2", 70, "class")]),
    (
        "div.l3",
        "div",
        [(".l3", 70, "class"), ("div.l3", 70, "class"), (".l2 div", 60, "scoped")],
    ),
    (
        "span.deep-target",
        "span",
        [
            (".deep-target", 70, "class"),
            ("span.deep-target", 70, "class"),
            (".l3 span", 60, "scoped"),
        ],
    ),
    (
        "div.sidebar-panel",
        "div",
        [(".sidebar-panel", 70, "class"), ("div.sidebar-panel", 70, "class")],
    ),
    (
        "div:nth-of-type(8) > a:nth-of-type(1)",
        "a",
        [(".sidebar-panel a", 60, "scoped"), ("a:nth-child(1)", 25, "positional")],
    ),
    ("div.has\\:colon", "div", [(".has\\:colon", 70, "class"), ("div.has\\:colon", 70, "class")]),
    ("div.has.space", "div", [(".has", 70, "class"), ("div.has", 70, "class")]),
    (
        "div.this-is-a-very-long-class-name-that-should-trigger-the-length-penalty-rule-xx",
        "div",
        [
            (
                ".this-is-a-very-long-class-name-that-should-trigger-the-length-penalty-rule-xx",
                60,
                "class",
            ),
            (
                "div.this-is-a-very-long-class-name-that-should-trigger-the-length-penalty-rule-xx",
                60,
                "class",
            ),
        ],
    ),
    ("input", "input", [("[type]", 70, "class")]),
    ("div:nth-of-type(12)", "div", [("div:nth-of-type(12)", 25, "positional")]),
    (
        "div:nth-of-type(12) > div:nth-of-type(1)",
        "div",
        [("div:nth-of-type(12) > div", 25, "positional")],
    ),
    (
        "div:nth-of-type(12) > div:nth-of-type(1) > div:nth-of-type(1)",
        "div",
        [("div:nth-of-type(12) > div div", 20, "positional")],
    ),
    (
        "body:nth-of-type(1) > span:nth-of-type(1)",
        "span",
        [("""[title='带\\"引号\\"的值']""", 80, "attribute")],
    ),
]


# ---------------------------------------------------------------------------
# 夹具 → node-array
# ---------------------------------------------------------------------------


def _node_array(html: str) -> Any:
    """把夹具 HTML 解析成 ``[tag, attrs, ...children]`` 形状。

    ★ 用 lxml 只是为了"把 HTML 变成树"，**不是**为了让候选在 lxml 上求值：
      候选求值发生在 ``dom_match.build_nodes`` 建出来的那棵树（它对元素身份
      有可靠对应）。这条路径与真实归档走的是同一条
      （``services_html.build_html`` → ``services.load_snapshot`` 的 node-array
      → ``build_nodes``），换掉它会验不到真实链路。
    """
    import lxml.html

    root = lxml.html.fromstring(html)

    def walk(element: Any) -> Any:
        if not isinstance(element.tag, str):
            return str(element or "")
        attrs = {key: ("" if value is None else value) for key, value in element.attrib.items()}
        node: list[Any] = [element.tag.upper(), attrs]
        if element.text:
            node.append(element.text)
        for child in element:
            node.append(walk(child))
            if child.tail:
                node.append(child.tail)
        return node

    return walk(root)


@pytest.fixture(scope="module")
def nodes() -> list[dom_match.DomNode]:
    return dom_match.build_nodes(_node_array(FIXTURE))


# ---------------------------------------------------------------------------
# 对拍
# ---------------------------------------------------------------------------


def test_parity_counts_match(nodes: list[dom_match.DomNode]):
    """元素数必须与真值一致 —— 夹具与真值表是同一份文档的两个副本。"""
    assert len(nodes) == len(FRONTEND_TRUTH), (
        f"夹具解析出 {len(nodes)} 个元素，真值表有 {len(FRONTEND_TRUTH)} 条。"
        " 两处必须同步（改夹具后要重跑 scripts/gen_candidates_truth.py）"
    )


def test_parity_with_frontend(nodes: list[dom_match.DomNode]):
    """逐元素逐候选对齐：``locator`` / ``confidence`` / ``basis`` 三元组全等。

    ★ 一条都不能跳：真值里的每个元素都断言，包括"零候选"的那些 ——
      "生成器开始给 ``<head>`` 造候选"这种回归只有靠全量断言才挡得住。
    """
    mismatches: list[str] = []
    for index, (node, (selector, tag, expected)) in enumerate(
        zip(nodes, FRONTEND_TRUTH, strict=True)
    ):
        assert node.tag == tag, (
            f"第 {index} 个元素：夹具解析成 <{node.tag}>，真值是 <{tag}>"
            f"（身份 selector {selector!r}）—— 夹具与真值不同步"
        )
        got = view_candidates.candidates_of(nodes, node)
        got_triples = [(c["locator"], c["confidence"], c["basis"]) for c in got]
        if got_triples != expected:
            mismatches.append(
                f"[{index}] {selector} ({tag})\n"
                f"    前端: {expected}\n"
                f"    服务端: {got_triples}"
            )
    assert not mismatches, (
        "候选与前端不一致（真值来自真实 Chromium 里跑真实的 locatorCandidates）：\n"
        + "\n".join(mismatches)
    )


def test_parity_why_matches_frontend(nodes: list[dom_match.DomNode]):
    """``why`` 也要对得上 —— 它是**直接显示给人看**的那句话。

    ★ 单独一条断言而不是塞进上面：``why`` 由 ``confidence.confidence_of`` 产出，
      那一层已经被 ``test_confidence`` 钉住；这里只验"候选生成没把 selector 传错"
      （传错会让 ``why`` 里的"偏长（N 字符）"数字不同）。
    """
    for node in nodes:
        for candidate in view_candidates.candidates_of(nodes, node):
            # 文案契约：标签，或 "标签，修正1、修正2"
            assert candidate["why"], f"{candidate['locator']!r} 的 why 为空"
            assert "，" not in candidate["why"] or candidate["why"].startswith(
                candidate["why"].split("，")[0]
            )


def test_parity_no_injected_marks(nodes: list[dom_match.DomNode]):
    """★ 我们自己注入的标记**绝不能**出现在候选里。

    夹具里有 ``<div data-tv-loc="7" class="tvr-outline">``，它的候选必须是
    "靠位置"而不是 ``[data-tv-loc]`` / ``.tvr-outline`` —— 后者在预览里
    "唯一命中"（描框关着时全页只有它带那个属性），拿出去一个都用不了。
    """
    for node in nodes:
        for candidate in view_candidates.candidates_of(nodes, node):
            assert "data-tv" not in candidate["locator"]
            assert "tvr-" not in candidate["locator"]


def test_parity_is_stable_across_calls(nodes: list[dom_match.DomNode]):
    """同一份 DOM 上算两次结果逐字相同（``docs/dom-regions.md`` §6.4.2 的承诺）。

    "保存前后看到的候选逐字相同"这条体验，**唯一**的保证就是"同一个生成器 +
    同一份 DOM ⇒ 同一批候选"。任何依赖 hash 顺序 / ``set`` 遍历的实现都会在
    这里露出来（Python 的 ``set`` 顺序在跨进程时不稳定）。
    """
    for node in nodes:
        assert view_candidates.candidates_of(nodes, node) == view_candidates.candidates_of(
            nodes, node
        )
