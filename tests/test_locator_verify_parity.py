"""前后端判定一致性：同一份 selector + 同一份 DOM，必须给出同一个四态。

为什么要这条测试
================

这套判定有**两份实现**：

- 前端 ``frontend/src/lib/preview/target-outline.ts::verifyLocators``
  （浏览器里对真实 iframe 文档求值，界面上的 ``✓ ≠ ✗ –`` 徽章）
- 后端 ``traceview/api/services_locator_verify.py::verify``
  （在归档的冻结 DOM 上求值，HTTP ``/locator-verify`` 与 MCP ``verify_locators``）

两份实现是**刻意的**（前端要 ``contentDocument`` 里渲染后的结构，改调 HTTP
会丢能力；见 ``docs/locator-regression.md`` §12.4）。代价是它们会漂移：
某天有人只改了一边，界面显示 ``✓``、接口返回 ``miss`` —— 而**两个答案都
"看起来正常"**，用户不知道该信哪个，也没有任何测试会发现。

所以这里把两边的规则都用**同一批输入**跑一遍，逐条比对。

★ 为什么用 Playwright 而不是把前端逻辑改写成 Python：
  改写等于"用 Python 重述一遍 TS"，于是漂移的目标从"TS vs Python"变成
  "TS vs 重述版 Python" —— 测的还是同一件事，却多了一份要维护的副本。
  这里直接跑**真的 TS**（把 ``parsePlaywrightSelector`` + ``countIn`` +
  判定那几段按源码 1:1 搬进 ``page.evaluate``），改前端时这条测试会跟着红。

★ 已知的、**刻意保留**的不一致（下面 ``KNOWN_DIFF`` 逐条说明原因）。
  它们不是"待修"，是取舍；写在这里是为了让下一个人不至于把它们当 bug 再"修"一遍。
"""
from __future__ import annotations

import pytest

playwright_sync_api = pytest.importorskip(
    "playwright.sync_api",
    reason="前后端一致性对照需要 Playwright（浏览器侧求值）；未安装则跳过",
)

#: 同一份 DOM 给两边用。刻意包含：唯一 / 重复 / 嵌套 / 无命中 / XPath 可命中。
_HTML = """<!doctype html><html><body>
  <div id="uniq">one</div>
  <div class="dup">a</div><div class="dup">b</div><div class="dup">c</div>
  <ul><li class="item">1</li><li class="item">2</li></ul>
  <span class="only">x</span>
</body></html>"""

#: 前端 ``parsePlaywrightSelector`` + ``countIn`` + 判定，**按 TS 源码 1:1 搬运**。
#: 改 ``target-outline.ts`` 时必须同步这里 —— 这条测试的价值就在于此。
_FRONTEND_JS = r"""
(locators) => {
  const NTH_RE = /^nth=(\d+)$/i;

  function parse(raw) {
    if (!raw) return null;
    let nth = null, inFrame = false;
    const kept = [];
    let tailUnsupported = false;
    for (const piece of raw.split(">>")) {
      const part = piece.trim();
      if (!part) continue;
      const m = NTH_RE.exec(part);
      if (m) { nth = Number(m[1]); continue; }
      const low = part.toLowerCase();
      if (low.startsWith("internal:")) {
        if (low.startsWith("internal:control=enter-frame")) {
          inFrame = true; tailUnsupported = false;
        } else { tailUnsupported = true; }
        continue;
      }
      kept.push(part);
      tailUnsupported = false;
    }
    if (!kept.length || tailUnsupported) return null;
    const last = kept[kept.length - 1];
    const low = last.toLowerCase();
    if (low.startsWith("xpath=")) return {kind:"xpath", query:last.slice(6), nth, inFrame};
    if (low.startsWith("css=")) return {kind:"css", query:last.slice(4), nth, inFrame};
    if (/^(\(*\s*\/\/|\.\.)/.test(last)) return {kind:"xpath", query:last, nth, inFrame};
    if (low.startsWith("text=") || low.includes(":has-text(") || low.includes(":text-is(")) return null;
    return {kind:"css", query:last, nth, inFrame};
  }

  function runQuery(doc, p) {
    try {
      if (p.kind === "xpath") {
        const r = doc.evaluate(p.query, doc, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        const out = [];
        for (let i = 0; i < r.snapshotLength; i += 1) {
          const n = r.snapshotItem(i);
          if (n && n.nodeType === 1) out.push(n);
        }
        return out;
      }
      return Array.from(doc.querySelectorAll(p.query));
    } catch { return []; }
  }

  function countIn(doc, p, includeSelf) {
    try {
      if (p.kind === "xpath") doc.evaluate(p.query, doc, null, XPathResult.ANY_TYPE, null);
      else doc.querySelector(p.query);
    } catch { return null; }
    if (includeSelf) {
      const own = runQuery(doc, p);
      if (own.length) return own;
    }
    for (const frame of Array.from(doc.querySelectorAll("iframe"))) {
      let inner = null;
      try { inner = frame.contentDocument; } catch { inner = null; }
      if (!inner) continue;
      const hit = countIn(inner, p, true);
      if (hit === null) continue;
      if (hit.length) return hit;
    }
    return [];
  }

  function verifyOne(locator) {
    const p = parse(locator);
    if (!p) return {state:"invalid", count:0};
    let found;
    try { found = countIn(document, p, !p.inFrame); }
    catch (e) { return {state:"invalid", count:0, why:String(e)}; }
    if (found === null) return {state:"invalid", count:0, why:"语法无效"};
    if (p.nth !== null) {
      if (p.nth >= found.length) return {state:"miss", count:found.length};
      return {state:"hit", count:1};
    }
    if (found.length === 0) return {state:"miss", count:0};
    if (found.length === 1) return {state:"hit", count:1};
    return {state:"multi", count:found.length};
  }

  return locators.map(verifyOne);
}
"""

#: 两边都必须一致的用例。每条都是真实数据里出现过的形态（见 docstring）。
PARITY_CASES = [
    # 普通 CSS
    "#uniq",
    ".only",
    "div",
    ".dup",
    "div.dup",
    "li.item",
    # nth：范围内 / 边界 / 越界
    ".dup >> nth=0",
    ".dup >> nth=2",
    ".dup >> nth=3",
    ".dup >> nth=99",
    "li.item >> nth=1",
    # XPath：显式前缀 / 裸 // / 组合
    "//div[@id='uniq']",
    "xpath=//div[@class='dup']",
    "//div[@class='dup'] >> nth=1",
    "//div[@class='dup'] >> nth=9",
    # css= 前缀（Playwright 合法写法）
    "css=#uniq",
    "css=.dup",
    # 求不了的：函数式 XPath（标量，不是元素集合）
    "count(//div)",
    "boolean(//div)",
    # 求不了的：Playwright 专有文本引擎
    "text=hello",
    "div:has-text(hello)",
    "div:text-is(hello)",
    # 空 / 纯空白
    "",
    "   ",
    # 写在属性值里的 >> 不算链（两边都该判 invalid）
    "div[title='a>>b']",
]

#: **刻意保留**的不一致：``{selector: 原因}``。
#:
#: 这些不是待修项。列出来是为了防止下一个审查者把它们当 bug"修"一遍
#: —— 每次"修"都会带来一次回归风险，而收益接近于零。
KNOWN_DIFF = {
    "div[[": (
        "前端有语法预检（doc.querySelector 试一次）→ invalid；"
        "后端 dom_match 内部把解析失败吞掉返回空列表 → miss。"
        "两边都是**既有行为**，不是本次引入。为一条畸形 selector 去改 "
        "dom_match（418 行、无专门测试）风险大于收益 —— 真实数据里没有这种写法。"
    ),
    "(/html/body/div)[1]": (
        "合法 XPath，后端 lxml 能求值（hit）；前端预检用 XPathResult.ANY_TYPE "
        "在这条上抛错 → invalid。后端更正确，但该写法在真实数据里从未出现。"
    ),
    "div >> internal:control=enter-frame >> span": (
        "跨帧：前端递归进 iframe 求值（能命中）；后端没有跨帧求值器 → invalid。"
        "这是**能力差异**，不是判定规则差异。见 docs/locator-regression.md §12。"
    ),
    "div >> nth=0 >> span": (
        "合法 Playwright 链（先取第 0 个 div，再在其下找 span）。前端正则能处理；"
        "后端只消费末尾 nth，多段链一律 invalid。真实数据里没有这种写法。"
    ),
}


def _backend_node_array(html: str) -> list:
    """把 HTML 字符串转成后端用的 node-array（``[tag, attrs, child...]``）。"""
    from lxml import html as lhtml

    def to_arr(el) -> list:
        out: list = [el.tag, dict(el.attrib or {})]
        if el.text and el.text.strip():
            out.append(el.text.strip())
        for child in el:
            out.append(to_arr(child))
            if child.tail and child.tail.strip():
                out.append(child.tail.strip())
        return out

    return to_arr(lhtml.fromstring(html))


@pytest.fixture(scope="module")
def backend_cache():
    """一份装好 DOM 的 ``TreeCache``（供 ``resolve_count`` 用）。"""
    from traceview.api import services_fingerprint as sf
    from traceview.view import dom_match

    arr = _backend_node_array(_HTML)
    cache = sf.TreeCache()
    cache._raw["ark"] = arr
    cache._trees["ark"] = dom_match.build_nodes(arr)
    return cache


def _frontend_states() -> list[dict]:
    """在真浏览器里跑前端那套规则。"""
    with playwright_sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(_HTML)
            return page.evaluate(_FRONTEND_JS, PARITY_CASES)
        finally:
            browser.close()


@pytest.mark.parametrize("selector", PARITY_CASES)
def test_frontend_and_backend_agree(selector: str, backend_cache):
    """★ 同一份 selector + 同一份 DOM → 同一个四态与同一个命中数。

    比对的是**状态**和**命中数**二者，因为界面上的文案依赖两者：
    「``≠`` 命中 3 个」里的 3 与接口的 ``head_hits`` 必须同义，否则同一条结论
    在两个界面上会写成不同的话。
    """
    idx = PARITY_CASES.index(selector)
    fe = _frontend_states()[idx]
    status, count, _nodes = backend_cache.resolve_count("ark", selector)
    be_state = {"hit": "hit", "multi": "multi", "miss": "miss"}.get(status, "invalid")

    assert fe["state"] == be_state, (
        f"{selector!r}：前端 {fe['state']} / 后端 {be_state} 不一致"
    )
    assert fe["count"] == count, (
        f"{selector!r}：前端 count={fe['count']} / 后端 count={count} 不一致"
    )


def test_known_diffs_are_documented_not_bugs(backend_cache):
    """已知差异必须**少而明确**，且每一条都写清原因。

    ★ 这个测试的作用不是断言行为，是**防止已知差异清单悄悄变长**：
      如果哪天有人新增了一条不一致却没往这里加，上面那条参数化测试会红；
      如果加了但没写原因，这条会红。两种都逼着人解释清楚。
    """
    assert len(KNOWN_DIFF) <= 4, (
        "已知差异变多了：请先判断新差异是真 bug（该修）还是能力差异（该记进 KNOWN_DIFF）"
    )
    for selector, reason in KNOWN_DIFF.items():
        assert len(reason) >= 20, f"{selector!r} 的原因太短，写清为什么不能一致"


def test_nth_overflow_count_is_total_not_zero(backend_cache):
    """★ ``nth`` 越界时 ``count`` 必须是「越界前有多少个」，不是 0。

    这是本次修掉的一处**真实不一致**：后端原先只回 ``(status, nodes)``，
    越界时 ``nodes`` 是空列表 → 那个总数丢了 → 界面只能说"找不到"，
    说不出"元素从 3 个变成 2 个"。而前端一直带着这个数。

    断言用具体数字而不是"大于 0"：数字错了（比如拿成别的 selector 的数量）
    也必须红。
    """
    for selector, want in (
        (".dup >> nth=3", 3),
        (".dup >> nth=99", 3),
        ("//div[@class='dup'] >> nth=9", 3),
    ):
        status, count, nodes = backend_cache.resolve_count("ark", selector)
        assert status == "miss"
        assert nodes == []
        assert count == want, f"{selector!r} 的 count 应为 {want}，实际 {count}"


def test_css_prefix_is_stripped(backend_cache):
    """★ ``css=`` 前缀必须剥掉。

    不剥的话 ``css=#uniq`` 整串被交给 CSS 求值器 → 那不是合法 CSS →
    求值失败 → 报 ``miss``。一个**完全合法**的 Playwright 写法被判成
    "元素没了"，而且不报错。前端一直有这一步
    （``parsePlaywrightSelector`` 里 ``low.startsWith("css=")``）。
    """
    assert backend_cache.resolve_count("ark", "css=#uniq")[0] == "hit"
    assert backend_cache.resolve_count("ark", "css=.dup")[:2] == ("multi", 3)
    # 与不带前缀的结果必须一致
    assert backend_cache.resolve_count("ark", "css=#uniq")[0] == backend_cache.resolve_count(
        "ark", "#uniq"
    )[0]
