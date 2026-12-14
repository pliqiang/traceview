"""定位跨版本验证：四态、转移结论、引擎分流。

★ 这一层测试的重点不是"函数能跑"，而是**四个边界不被压平**：

1. ``miss``（元素没了）与 ``invalid``（我们求不了）必须是两种结论。
   混在一起，"工具读不到 DOM"会显示成"页面全改版了"。
2. ``nth`` 越界是 ``miss`` 而不是 ``invalid`` —— 越界说明元素个数变了，
   那正是这个功能要报出来的结论。
3. XPath 不能被当成 CSS 求值（``view_candidates.evaluate_on`` 不拒绝 XPath，
   直接用它会把每条 XPath 定位误报成 miss）。
4. ``regressed`` 只在"旧屏准、新屏不准"时出现。旧屏本来就坏的（数据问题）
   必须能与改版导致的失效分开 —— 否则"要修哪些"这个问题没有答案。
"""
from __future__ import annotations

import pytest

from traceview.api import services_locator_verify as slv

# node-array 形状：``[tag, attrs, child..., child...]``（children 直接展开）
BASE_HTML = [
    "html",
    {},
    [
        "body",
        {},
        ["div", {"class": "stay", "id": "keep"}, "稳定"],
        ["div", {"class": "goes", "id": "gone"}, "会消失"],
        ["div", {"class": "dup", "id": "d0"}, "a"],
        ["div", {"class": "dup", "id": "d1"}, "b"],
        ["div", {"class": "dup", "id": "d2"}, "c"],
        ["span", {"class": "unique"}, "唯一"],
    ],
]

# 新屏：``.goes`` 没了、``.dup`` 只剩两个、``.unique`` 变成两个
HEAD_HTML = [
    "html",
    {},
    [
        "body",
        {},
        ["div", {"class": "stay", "id": "keep"}, "稳定"],
        ["div", {"class": "dup", "id": "d0"}, "a"],
        ["div", {"class": "dup", "id": "d1"}, "b"],
        ["span", {"class": "unique"}, "唯一"],
        ["span", {"class": "unique"}, "新增的"],
    ],
]


def _cache(html: list):
    """一份**对任何 key 都返回同一份 DOM** 的 ``TreeCache``（不读盘）。

    ★ 为什么不再硬编码 key：``verify`` 现在用**引用原文**当缓存 key
      （``arc:base`` / ``trc:5:frame@main:2:after`` …），因为同一次请求里
      两侧可能是不同种类的引用。硬编码 ``"base"`` 会让所有行都落到
      "读不到 DOM" 分支 → 全判 ``invalid``，而那看起来像是判定逻辑坏了。

    ★ 做法是覆盖 ``attach``（``_prepare`` 统一走它的那个入口）：无论问哪个
      key，都把这份 DOM 装上。比"猜 key 长什么样"稳 —— 以后 key 规则再变，
      这条测试不用跟着改。

    ★ 覆盖 ``ready`` 不够：``_prepare`` 为归档那条路也只调 ``attach``
      （装填与查询必须同一个 key）。只覆盖 ``ready`` 会让归档侧 key 装不上。
    """
    from traceview.api import services_fingerprint as sf
    from traceview.view import dom_match

    cache = sf.TreeCache()
    built = dom_match.build_nodes(html)

    def attach(key: str, _html: object = None) -> bool:  # noqa: ANN001
        cache._raw[key] = html  # noqa: SLF001
        cache._trees[key] = built  # noqa: SLF001
        return built is not None

    cache.attach = attach  # type: ignore[method-assign]
    return cache


# ---------------------------------------------------------------------------
# 转移结论
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base", "head", "want"),
    [
        (slv.STATE_HIT, slv.STATE_HIT, slv.VERDICT_OK),
        # 旧屏准、新屏不准 → 改版导致失效（最该修的一类）
        (slv.STATE_HIT, slv.STATE_MISS, slv.VERDICT_REGRESSED),
        (slv.STATE_HIT, slv.STATE_MULTI, slv.VERDICT_REGRESSED),
        # 旧屏本来就不准、新屏准了 → 数据被修好了，不是回归
        (slv.STATE_MISS, slv.STATE_HIT, slv.VERDICT_RECOVERED),
        # 两边都不准但不是"从好变坏" → 既不是回归也不是修复
        (slv.STATE_MISS, slv.STATE_MULTI, slv.VERDICT_CHANGED),
        (slv.STATE_MULTI, slv.STATE_MISS, slv.VERDICT_CHANGED),
        # ★ 任一侧求不了 → invalid，绝不能落进 regressed
        (slv.STATE_INVALID, slv.STATE_MISS, slv.VERDICT_INVALID),
        (slv.STATE_HIT, slv.STATE_INVALID, slv.VERDICT_INVALID),
        (slv.STATE_INVALID, slv.STATE_INVALID, slv.VERDICT_INVALID),
    ],
)
def test_verdict_matrix(base: str, head: str, want: str):
    """★ 转移矩阵逐格断言。

    最容易写错的是 ``invalid`` 的优先级：若把它算进 ``regressed``，
    一次"归档读不出来"会显示成"页面改版导致 N 条定位失效"，
    然后有人照着这个结论去修定位 —— 而定位根本没坏。
    """
    assert slv._verdict(base, head) == want


def test_resolve_status_maps_to_four_states():
    """``TreeCache.resolve`` 的四态 → 本模块的四态（``unsupported`` 叫 ``invalid``）。"""
    assert slv._to_state("hit") == slv.STATE_HIT
    assert slv._to_state("multi") == slv.STATE_MULTI
    assert slv._to_state("miss") == slv.STATE_MISS
    assert slv._to_state("unsupported") == slv.STATE_INVALID
    # 未知状态不能静默变成 miss（那会把"新出现的问题"谎报成"元素没了"）
    assert slv._to_state("wat") == slv.STATE_INVALID


# ---------------------------------------------------------------------------
# verify：真实 DOM 上的四态
# ---------------------------------------------------------------------------


def _patch_caches(monkeypatch, base_html, head_html):
    """让 ``verify`` 内部 new 出来的两个 cache 都读到我们的夹具。

    ★ 按**创建顺序**分配：第一个 `TreeCache()` 是 base，第二个是 head。
      这个顺序是 `verify` 里的实现细节，但把它显式写在这里比让两个 cache
      各自去猜 DOM 更可控 —— 猜错的话两侧读到同一份 DOM，
      所有行都会是 `ok`，而那种"全绿"最难发现是错的。

    ★ 还要把 `services_snapshot_ref.load_html` 也替掉：`_prepare` 现在会先
      调它取 DOM 再 `attach`。不替的话这条单测会去真读盘（这份测试的
      全部意义就是"不读盘、只验判定逻辑"），而读不到就整批 `invalid`。
      按引用种类分流：`trc:` → 用 head 夹具，归档 → base 夹具。
    """
    calls = {"n": 0}
    base_c = _cache(base_html)
    head_c = _cache(head_html)

    def fake_cls():
        calls["n"] += 1
        return base_c if calls["n"] == 1 else head_c

    monkeypatch.setattr(
        "traceview.api.services_fingerprint.TreeCache", fake_cls
    )

    from traceview.api import services_snapshot_ref as sref

    def fake_load_html(ref):  # noqa: ANN001
        # 两侧都在 `_prepare` 里调用；用"是否已分配过 base"来区分不够稳，
        # 因此按 kind 判：虚拟引用只可能是 head（本文件里 base 都是归档）。
        return head_html if ref.is_trace else base_html

    monkeypatch.setattr(sref, "load_html", fake_load_html)


def _run_verify(monkeypatch, rows, base_html=BASE_HTML, head_html=HEAD_HTML, **kw):
    """跑一次 ``verify``，把定位清单换成 ``rows``。"""
    from traceview.api import services_locator_verify as mod

    monkeypatch.setattr(mod, "collect_locators", lambda *a, **k: list(rows))
    _patch_caches(monkeypatch, base_html, head_html)
    return mod.verify("pk", "base", "head", **kw)


def test_verify_reports_all_four_states(monkeypatch):
    """四态在同一份结果里都能出现，且每一态的判断都对。"""
    rows = [
        {"selector": ".stay", "source": "saved", "tag": "div", "text": "稳定"},
        {"selector": ".goes", "source": "saved", "tag": "div", "text": "会消失"},
        {"selector": ".dup", "source": "saved", "tag": "div", "text": ""},
        {"selector": "div >> nth=1 >> span", "source": "saved", "tag": "", "text": ""},
    ]
    got = _run_verify(monkeypatch, rows)
    by_sel = {r["selector"]: r for r in got["rows"]}

    # 两边都在、都唯一
    assert by_sel[".stay"]["head"] == "hit"
    assert by_sel[".stay"]["verdict"] == "ok"

    # 旧屏在、新屏没了 → 这是"改版导致失效"
    assert by_sel[".goes"]["base"] == "hit"
    assert by_sel[".goes"]["head"] == "miss"
    assert by_sel[".goes"]["verdict"] == "regressed"

    # 两边都多个 → changed
    assert by_sel[".dup"]["base"] == "multi"
    assert by_sel[".dup"]["head"] == "multi"
    assert by_sel[".dup"]["verdict"] == "changed"

    # 多段 >> 链 → invalid（不是 miss）
    assert by_sel["div >> nth=1 >> span"]["head"] == "invalid"
    assert by_sel["div >> nth=1 >> span"]["verdict"] == "invalid"


def test_verify_unique_becomes_multi(monkeypatch):
    """旧屏唯一、新屏变成两个 → regressed（指不准是哪一个，不能当成功）。"""
    rows = [{"selector": ".unique", "source": "collected", "tag": "span", "text": "唯一"}]
    got = _run_verify(monkeypatch, rows)
    row = got["rows"][0]
    assert row["base"] == "hit"
    assert row["head"] == "multi"
    assert row["head_hits"] == 2
    assert row["verdict"] == "regressed"


def test_verify_nth_in_range_is_hit_and_overflow_is_miss(monkeypatch):
    """``nth`` 边界：``nth == len-1`` 是 hit，``nth == len`` 是 **miss**。

    ★ 越界判 miss 是这个功能的核心语义之一：它说明元素个数变了。
      判成 invalid 会把结论藏起来，判成 hit 则是谎报。
    """
    rows = [
        # 新屏 .dup 只有 2 个（下标 0,1）
        {"selector": ".dup >> nth=1", "source": "saved", "tag": "", "text": ""},
        {"selector": ".dup >> nth=2", "source": "saved", "tag": "", "text": ""},
        {"selector": ".dup >> nth=99", "source": "saved", "tag": "", "text": ""},
    ]
    got = _run_verify(monkeypatch, rows)
    by_sel = {r["selector"]: r for r in got["rows"]}
    assert by_sel[".dup >> nth=1"]["head"] == "hit"
    assert by_sel[".dup >> nth=2"]["head"] == "miss"
    assert by_sel[".dup >> nth=99"]["head"] == "miss"
    # 旧屏有 3 个 .dup：nth=2 在旧屏是 hit
    assert by_sel[".dup >> nth=2"]["base"] == "hit"
    assert by_sel[".dup >> nth=2"]["verdict"] == "regressed"


def test_verify_xpath_is_not_reported_as_miss(monkeypatch):
    """★ XPath 必须走 XPath 求值器。

    ``view_candidates.evaluate_on`` 认 nth，但它**词法上不拒绝 XPath** ——
    实测 ``//div`` 会被当成 CSS tag 解析后返回 0 个。若 ``resolve`` 把 XPath
    交给它，每条 XPath 定位都会被静默报成"元素找不到了"，而它们好好在那。
    真实数据里 XPath 占 11/64，所以这条必须逐个断言。
    """
    rows = [
        {"selector": "//div[@class='stay']", "source": "saved", "tag": "", "text": ""},
        {"selector": "//div[@class='dup'] >> nth=0", "source": "saved", "tag": "", "text": ""},
        {"selector": "count(//div)", "source": "saved", "tag": "", "text": ""},
    ]
    got = _run_verify(monkeypatch, rows)
    by_sel = {r["selector"]: r for r in got["rows"]}
    assert by_sel["//div[@class='stay']"]["head"] == "hit"
    assert by_sel["//div[@class='dup'] >> nth=0"]["head"] == "hit"
    # 标量表达式求不了 → invalid（不是 miss）
    assert by_sel["count(//div)"]["head"] == "invalid"


def test_verify_unreadable_head_makes_everything_invalid(monkeypatch):
    """新屏读不到 DOM → 全部 invalid，**不是**全部 miss。

    这条是"工具故障不许显示成页面改版"的直接断言。
    """
    rows = [{"selector": ".stay", "source": "saved", "tag": "", "text": ""}]
    from traceview.api import services_locator_verify as mod

    monkeypatch.setattr(mod, "collect_locators", lambda *a, **k: list(rows))

    class _Dead:
        """读不到 DOM 的替身。

        ★ 必须同时提供 ``attach``：``_prepare`` 现在统一走它（装填与查询
          用同一个 key，见那里的注释）。只实现 ``ready`` 会在调用处抛
          ``AttributeError`` —— 那看起来像实现坏了，其实只是替身缺一个方法。
        """

        def ready(self, k):  # noqa: ANN001, ANN201
            return False

        def attach(self, k, html):  # noqa: ANN001, ANN201
            return False

        def resolve(self, k, s):  # noqa: ANN001, ANN201
            return "unsupported", []

        def resolve_count(self, k, s):  # noqa: ANN001, ANN201
            return "unsupported", 0, []

    monkeypatch.setattr("traceview.api.services_fingerprint.TreeCache", _Dead)
    got = mod.verify("pk", "base", "head")
    assert got["rows"][0]["head"] == "invalid"
    assert got["rows"][0]["verdict"] == "invalid"
    assert got["summary"]["head_states"]["invalid"] == 1
    assert got["summary"]["head_states"]["miss"] == 0
    # limits 必须说明"新屏读不到"
    assert any("新屏读不到" in x for x in got["limits"])


def test_verify_limit_truncates_and_says_how_many(monkeypatch):
    """截断必须报出被截了多少 —— 只给前 N 条会让人以为就这么多。"""
    rows = [
        {"selector": f".s{i}", "source": "saved", "tag": "", "text": ""} for i in range(5)
    ]
    got = _run_verify(monkeypatch, rows, limit=2)
    assert got["summary"]["total"] == 2
    assert got["summary"]["truncated"] == 3
    assert any("截断" in x for x in got["limits"])


def test_verify_rejects_bad_source_and_limit():
    with pytest.raises(ValueError):
        slv.verify("pk", "base", "head", source="wat")
    with pytest.raises(ValueError):
        slv.verify("pk", "base", "head", limit=0)


def test_verify_empty_locators_is_normal_not_an_error(monkeypatch):
    """页面还没有任何定位 → 空结果，**不是**错误。

    现库里 ``locators.json`` 全是 0 条，把它当异常会让所有"还没标注的页面"
    看起来是坏的。
    """
    got = _run_verify(monkeypatch, [])
    assert got["summary"]["total"] == 0
    assert got["rows"] == []
    assert got["summary"]["head_states"]["miss"] == 0


def test_limits_always_say_what_this_cannot_prove():
    """``limits`` 必须始终包含"只从旧屏取定位"与"不做元素配对"。

    ★ 这两条是这个接口最容易被误用的地方：调用方看到 ``hit`` 会以为
      "这个元素在新屏就是那一个"，而本接口只说了"命中的数量"。
    """
    got = slv._limits(
        base_ready=True, head_ready=True, truncated=0, source="both"
    )
    joined = " ".join(got)
    assert "只从旧屏取定位" in joined
    assert "不判断命中元素是不是当初那一个" in joined
    assert "跨帧" in joined


# ---------------------------------------------------------------------------
# collect_locators：两个来源
# ---------------------------------------------------------------------------


def test_collect_only_takes_one_candidate_per_element(monkeypatch):
    """★ 一个元素只取**一条**代表候选（confidence 最高那条）。

    ``by_selector`` 的键是元素**身份**（``li[...] >> nth=3``，位置式），
    新屏多一行就漂移；候选才是锚点式写法。一个元素有多种写法是正常的
    （见 ``dom_lxml.patterns_of``），而"这个元素还在不在"是元素级问题。
    """
    from traceview.api import services_candidates

    monkeypatch.setattr(
        "traceview.api.services_locators.read_locators", lambda pk: {"locators": []}
    )
    monkeypatch.setattr(
        services_candidates,
        "ensure_candidates",
        lambda pk, ak: {
            "partition": {
                "by_selector": {
                    "#identity": {
                        "tag": "li",
                        "text": "组织管理",
                        "candidates": [
                            {"locator": "[title='组织管理']", "confidence": 0.9},
                            {"locator": "li >> nth=3", "confidence": 0.4},
                        ],
                    }
                }
            },
            "source": "cached",
        },
    )
    rows = slv.collect_locators("pk", "ark", source="collected")
    assert [r["selector"] for r in rows] == ["[title='组织管理']"]
    assert rows[0]["source"] == "collected"
    assert rows[0]["tag"] == "li"


def test_collect_saved_first_and_deduped(monkeypatch):
    """已保存的在前（人的判断优先），同一写法只留一条。"""
    from traceview.api import services_candidates

    monkeypatch.setattr(
        "traceview.api.services_locators.read_locators",
        lambda pk: {
            "locators": [
                {"selector": "#a", "tag": "div", "text": "A"},
                {"selector": "#a", "tag": "div", "text": "A"},  # 重复
                {"selector": "", "tag": "div", "text": "空"},   # 空 selector 丢掉
            ]
        },
    )
    monkeypatch.setattr(
        services_candidates,
        "ensure_candidates",
        lambda pk, ak: {
            "partition": {
                "by_selector": {
                    "#a": {"tag": "div", "text": "A", "candidates": [{"locator": "#a"}]},
                    "#b": {"tag": "span", "text": "B", "candidates": [{"locator": ".b"}]},
                }
            },
            "source": "cached",
        },
    )
    rows = slv.collect_locators("pk", "ark", source="both")
    assert [r["selector"] for r in rows] == ["#a", ".b"]
    assert [r["source"] for r in rows] == ["saved", "collected"]
