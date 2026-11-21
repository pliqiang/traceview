"""指纹与失效检测：纯计算 + 服务层。

★ 这一层测试的重点不是"函数能不能跑"，而是**四条判据不被压平**：

1. ``unsupported``（我们没能力判）和 ``gone``（找不到）必须是两种结论。
   混在一起，"工具读不到 DOM"会显示成"页面全改版了"。
2. ``mismatch``（匹配到但指错）必须能报出来。这是**唯一不报错的失效**，
   也是"定位作为资产"最容易烂掉的地方。
3. 指纹比对必须**分字段**说清变了什么，不能合成一个 similarity 分数 ——
   修复方向完全取决于"变的是 class 还是文本"。
4. 更弱的观测**不能**覆盖更强的（``is_weaker``）。

实测口径（见 ``docs/locator-strategy-review.md`` 与本仓库 75 条标注）：
纯 selector 在另一路由上"命中" 33 条，其中 4 条实际指错 ——
``mismatch`` 就是照这个场景建的。
"""
from __future__ import annotations

import pytest

from traceview.view import fingerprint as fp
from traceview.view.dom_match import DomNode


def _node(
    tag: str = "span",
    attrs: dict | None = None,
    children: list | None = None,
    *,
    nth: int = 1,
    parent: DomNode | None = None,
) -> DomNode:
    """手搭一个 ``DomNode``（``fingerprint_of`` 只用 raw/attrs/tag/nth/parent）。"""
    raw = [tag, dict(attrs or {})] + list(children or [])
    return DomNode(
        tag=tag,
        attrs=dict(attrs or {}),
        nth_of_type=nth,
        parent=parent,
        raw=raw,
        i=0,
    )


# ---------------------------------------------------------------------------
# 指纹本身
# ---------------------------------------------------------------------------


def test_fingerprint_carries_own_text_not_the_subtree_text():
    """自己文本 vs 子树文本。

    ★ 这是指纹最关键的一条：容器元素的 ``text_content`` 会把整棵子树的
      文字都算进来。拿它当身份，任何一处子文案改动都会让指纹失配 ——
      等于用"最容易变的聚合值"当"这个元素是谁"。
    """
    child = _node("span", children=["子元素文字"])
    node = _node("div", children=["自己的文字", child])

    f = fp.fingerprint_of(node)
    assert f["own_text"] == "自己的文字"
    assert "子元素文字" not in f["own_text"]


def test_state_classes_are_dropped_but_real_classes_survive():
    """``active``/``open`` 这类状态类必须剔除。

    它们点击后就变 —— 存进指纹等于给未来埋一个必然对不上的字段。
    """
    node = _node("a", {"class": "menu-item active open is-selected"})
    f = fp.fingerprint_of(node)
    assert f["classes"] == ["menu-item"]


def test_hash_like_and_framework_classes_are_dropped():
    node = _node("div", {"class": "css-1x2y3z sc-bdVaJa file-name el-col-24"})
    f = fp.fingerprint_of(node)
    # file-name（语义）和 el-col-24（Element UI 栅格，位数少）要留下
    assert "file-name" in f["classes"]
    assert "el-col-24" in f["classes"]
    assert "css-1x2y3z" not in f["classes"]


def test_pointer_attrs_keep_href_and_data_auto_but_drop_inline_icons():
    """指向性属性：``href``/``data-auto`` 有价值，内联 base64 图标没有。

    实测：13/75 条标注 id/class/文本全空，基本是图标 ``<img>``；
    其中 ``data:image/svg+xml;base64,...`` 换皮肤就全变，存下来只会在
    重绘时假失配。
    """
    node = _node(
        "img",
        {
            "src": "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
            "href": "/list/self",
            "data-auto": "download",
            "alt": "下载",
        },
    )
    f = fp.fingerprint_of(node)
    assert "src" not in f["ptr"], "内联 base64 图标不该进指纹"
    assert f["ptr"]["href"] == "/list/self"
    assert f["ptr"]["data-auto"] == "download"
    assert f["ptr"]["alt"] == "下载"


def test_root_path_href_is_treated_as_noise():
    node = _node("a", {"href": "/"})
    assert fp.fingerprint_of(node)["ptr"] == {}


def test_path_is_ancestor_tag_chain_without_self_and_without_indices():
    """祖先链只记 tag —— 序号会因增删兄弟整体错位。"""
    root = _node("div", parent=None)
    mid = _node("section", parent=root)
    leaf = _node("span", parent=mid)
    f = fp.fingerprint_of(leaf)
    assert f["path"] == ["div", "section"]
    assert f["tag"] == "span"
    assert all(":" not in step and ">" not in step for step in f["path"])


# ---------------------------------------------------------------------------
# 比对：分字段，不合成分数
# ---------------------------------------------------------------------------


def test_compare_reports_changed_fields_not_a_score():
    old = {"tag": "span", "id": "", "classes": ["file-name"], "own_text": "V11",
           "text_len": 3, "path": ["div"], "ptr": {}}
    new = {"tag": "span", "id": "", "classes": ["filelist-item"], "own_text": "",
           "text_len": 0, "path": ["div"], "ptr": {}}

    diff = fp.compare(old, new)
    assert diff.status == "changed"
    assert "classes" in diff.fields
    assert "own_text" in diff.fields
    assert "tag" not in diff.fields, "tag 没变就不该出现在 fields 里"
    # 人能读到"变了什么"，而不是一个数字
    assert "file-name" in diff.why and "filelist-item" in diff.why


def test_compare_says_identical_when_all_fields_match():
    old = {"tag": "span", "id": "", "classes": [], "own_text": "最近访问",
           "text_len": 4, "path": ["div"], "ptr": {}}
    assert fp.compare(old, dict(old)).status == "same"


def test_compare_names_the_pointer_key_that_changed():
    """``data-auto`` 变了基本等于换了功能，和 ``src`` 换了张图不是一回事。"""
    old = {"tag": "img", "id": "", "classes": [], "own_text": "", "text_len": 0,
           "path": [], "ptr": {"data-auto": "download"}}
    new = {"tag": "img", "id": "", "classes": [], "own_text": "", "text_len": 0,
           "path": [], "ptr": {"data-auto": "share"}}
    diff = fp.compare(old, new)
    assert "ptr" in diff.fields
    assert "data-auto" in diff.why


def test_compare_missing_when_no_fingerprint_stored():
    assert fp.compare(None, {"tag": "div"}).status == "missing"
    assert fp.compare({"tag": "div"}, None).status == "missing"


# ---------------------------------------------------------------------------
# 更弱的观测不许覆盖更强的
# ---------------------------------------------------------------------------


def test_weaker_observation_does_not_override_a_richer_one():
    """采到一半（异步没渲染完）算出的指纹信息更少，不许覆盖旧的。

    覆盖就等于主动丢信息：旧指纹还能让人看见"原来的判断依据",
    新指纹只剩一个 tag，比对时会把所有字段都报成"变了"。
    """
    rich = {"classes": ["file-name"], "own_text": "V11", "ptr": {"title": "V11"}}
    poor = {"classes": [], "own_text": "", "ptr": {}}
    assert fp.is_weaker(rich, poor) is True


def test_partial_loss_is_not_considered_weaker():
    """只少了一样不算更弱 —— 否则正常的"文本内容换了"永远存不进去。"""
    rich = {"classes": ["file-name"], "own_text": "V11", "ptr": {"title": "V11"}}
    partial = {"classes": ["file-name"], "own_text": "", "ptr": {"title": "V11"}}
    assert fp.is_weaker(rich, partial) is False


# ---------------------------------------------------------------------------
# 服务层：四态
# ---------------------------------------------------------------------------


def test_resolve_distinguishes_unsupported_from_miss():
    """★ 这条是 ③ 的地基。

    "读不到 DOM / 求不了这个 selector"（``unsupported``）与"树读到了但
    没命中"（``miss``）必须是两种结论。压平的话，一次工具故障会显示成
    "元素消失了"，进而触发一次不该发生的修复。
    """
    from traceview.api import services_fingerprint as sf

    cache = sf.TreeCache()
    # 没有任何归档 → 读不到 DOM
    status, nodes = cache.resolve("nosucharchive", "div")
    assert status == "unsupported"
    assert nodes == []


def test_liveness_separates_broken_from_undetermined():
    """检测结果里 ``broken`` 和 ``undetermined`` 必须分开列。

    ``undetermined`` = 我们判不了（没存指纹 / 读不到 DOM）。
    把它并进 ``broken``，等于用"没检查"冒充"检查出不通过"。
    """
    from traceview.api import services_liveness as slv

    cache = _FakeTree({"#a": ("miss", [])})
    report = slv.check_page(
        [{"id": "l1", "selector": "#a", "fingerprint": {"tag": "div"}}],
        "ark",
        cache=cache,
    )
    assert report["counts"][slv.STATUS_GONE] == 1
    assert [r["id"] for r in report["broken"]] == ["l1"]
    assert report["undetermined"] == []


def test_liveness_reports_ambiguous_rather_than_picking_the_first():
    """命中多个时必须报 ``ambiguous``。

    挑第一个画出来的框指的可能不是那条定位指的那个元素 ——
    一个会说谎的"成功"比一个明确的失败更糟。
    """
    from traceview.api import services_liveness as slv

    cache = _FakeTree({"#a": ("multi", [_node("div"), _node("div")])})
    report = slv.check_page(
        [{"id": "l1", "selector": "#a", "fingerprint": {"tag": "div"}}], "ark", cache=cache
    )
    assert report["counts"][slv.STATUS_AMBIGUOUS] == 1
    assert report["broken"][0]["hits"] == 2


def test_liveness_says_undetermined_when_no_fingerprint_was_stored():
    """老数据（没有 fingerprint 字段）不能报 ok。

    报 ok 就是拿"没检查"冒充"检查通过" —— 而这批恰恰是最需要人
    重新看一眼的（它们的判断依据从来没被记下来）。
    """
    from traceview.api import services_liveness as slv

    cache = _FakeTree({"#a": ("hit", [_node("span")])})
    report = slv.check_page([{"id": "l1", "selector": "#a"}], "ark", cache=cache)
    assert report["counts"][slv.STATUS_OK] == 0
    assert report["counts"][slv.STATUS_UNSUPPORTED] == 1
    assert "没有存指纹" in report["undetermined"][0]["why"]


def test_liveness_flags_mismatch_when_selector_lands_on_another_element():
    """★ 核心场景：selector 命中了，但命中的是**另一个**元素。

    实测原型：``span.file-name`` 在另一路由上命中了
    ``div.filelist-item-inner-blocks``，纯 selector 会说"找到了"。
    """
    from traceview.api import services_liveness as slv

    stored = fp.fingerprint_of(_node("span", {"class": "file-name"}, ["V11"]))
    landed = _node("div", {"class": "filelist-item-inner-blocks"}, [])
    cache = _FakeTree({"#a": ("hit", [landed])})

    report = slv.check_page(
        [{"id": "l1", "selector": "#a", "fingerprint": stored}], "ark", cache=cache
    )
    assert report["counts"][slv.STATUS_MISMATCH] == 1
    broken = report["broken"][0]
    assert broken["status"] == slv.STATUS_MISMATCH
    assert "classes" in broken["fields"]
    assert "file-name" in broken["why"]


def test_liveness_passes_when_fingerprint_matches():
    from traceview.api import services_liveness as slv

    node = _node("span", {"class": "file-name"}, ["V11"])
    cache = _FakeTree({"#a": ("hit", [node])})
    report = slv.check_page(
        [{"id": "l1", "selector": "#a", "fingerprint": fp.fingerprint_of(node)}],
        "ark",
        cache=cache,
    )
    assert report["counts"][slv.STATUS_OK] == 1
    assert report["broken"] == []


def test_liveness_scoped_to_one_region_reports_block_scale():
    """★ 传 ``region_id`` 就只查这块，并且**自报尺度**。

    上一版面板标题写「定位 7」、检查横幅写「全部 75 条都还能对上」——
    两个数字都对，但尺子不一样，用户只能得出结论"这检查错了"。
    采集在切块内，验证也在切块内。
    """
    from traceview.api import services_liveness as slv

    node = _node("span", {"class": "file-name"}, ["V11"])
    cache = _FakeTree({"#a": ("hit", [node]), "#b": ("miss", [])})
    locators = [
        {"id": "a", "selector": "#a", "region_id": "r-left", "fingerprint": fp.fingerprint_of(node)},
        {"id": "b", "selector": "#b", "region_id": "r-list", "fingerprint": {"tag": "div"}},
    ]

    scoped = slv.check_page(locators, "ark", region_id="r-left", cache=cache)
    assert scoped["scope"] == "region"
    assert scoped["region_id"] == "r-left"
    assert scoped["total"] == 1, "块尺度只该数这块的条数"
    assert scoped["page_total"] == 2, "整页条数要单独给出，供界面说明尺度"
    assert [r["id"] for r in scoped["broken"]] == [], "#b 在别的块，不该出现在这块的结论里"

    whole = slv.check_page(locators, "ark", cache=cache)
    assert whole["scope"] == "page"
    assert whole["total"] == 2
    assert [r["id"] for r in whole["broken"]] == ["b"]


def test_liveness_scoped_to_empty_region_is_empty_not_page_wide():
    """没有已保存定位的块：结论必须是"0 条"，不能退回整页。"""
    from traceview.api import services_liveness as slv

    cache = _FakeTree({"#a": ("miss", [])})
    locators = [{"id": "a", "selector": "#a", "region_id": "r-list"}]
    scoped = slv.check_page(locators, "ark", region_id="r-drafts-only", cache=cache)
    assert scoped["total"] == 0
    assert scoped["broken"] == [] and scoped["ok"] == [] and scoped["undetermined"] == []


class _FakeTree:
    """替身：只实现检测用到的 ``resolve``，不碰真实归档。"""

    def __init__(self, table: dict[str, tuple[str, list[DomNode]]]):
        self._table = table

    def resolve(self, archive_key: str, selector: str):
        return self._table.get(selector, ("miss", []))


# ---------------------------------------------------------------------------
# 补算：老数据不能永远停在 unsupported
# ---------------------------------------------------------------------------


def test_backfill_fills_only_missing_and_keeps_existing(monkeypatch):
    """★ 已有指纹的条目不碰。

    那是**当时那份快照**上的观测。现在补算出来的可能来自另一份快照
    （页面已经变了），覆盖等于篡改历史判断依据。
    """
    from traceview.api import services_liveness as slv

    node = _node("span", {"class": "file-name"}, ["V11"])
    keep = fp.fingerprint_of(_node("span", {"class": "other"}, ["X"]))
    cache = _FakeTree({"#a": ("hit", [node])})

    stored = [
        {"id": "l1", "selector": "#a"},  # 没指纹 → 该补
        {"id": "l2", "selector": "#a", "fingerprint": keep},  # 有指纹 → 不动
    ]
    written: dict = {}

    monkeypatch.setattr(
        "traceview.api.services_locators.read_locators",
        lambda pk: {"locators": [dict(x) for x in stored]},
    )
    monkeypatch.setattr(
        "traceview.api.services_locators._write",
        lambda data, path: written.update(data),
    )

    result = slv.backfill_fingerprints("pk", "ark", cache=cache)

    assert result["filled"] == 1
    assert result["already_had"] == 1
    assert result["still_missing"] == 0
    # l2 的指纹原样保留
    kept = next(l for l in written["locators"] if l["id"] == "l2")
    assert kept["fingerprint"] == keep


def test_backfill_does_not_write_when_selector_is_ambiguous(monkeypatch):
    """命中多个时**不写**。

    挑哪个都是猜的；写进去的指纹会成为"一个错误元素的权威描述"，
    比没有更糟 —— 之后每次检测都会拿它当基准，指错也看不出来。
    """
    from traceview.api import services_liveness as slv

    cache = _FakeTree({"#a": ("multi", [_node("div"), _node("div")])})
    written: dict = {}
    monkeypatch.setattr(
        "traceview.api.services_locators.read_locators",
        lambda pk: {"locators": [{"id": "l1", "selector": "#a"}]},
    )
    monkeypatch.setattr(
        "traceview.api.services_locators._write",
        lambda data, path: written.update(data),
    )

    result = slv.backfill_fingerprints("pk", "ark", cache=cache)

    assert result["filled"] == 0
    assert result["still_missing"] == 1
    assert result["written"] is False
    assert "匹配到 2 个" in result["skipped"][0]["why"]
    assert written == {}, "一个字都不该写"


def test_backfill_reports_still_missing_so_nobody_thinks_it_is_complete(monkeypatch):
    """★ 只报 filled 会让人以为全补上了。

    这个接口的返回体必须能回答"补完了没有"，所以 `still_missing` 是必需的。
    """
    from traceview.api import services_liveness as slv

    cache = _FakeTree({"#a": ("hit", [_node("span")])})
    monkeypatch.setattr(
        "traceview.api.services_locators.read_locators",
        lambda pk: {
            "locators": [
                {"id": "l1", "selector": "#a"},      # 能补
                {"id": "l2", "selector": "#gone"},   # 找不到
            ]
        },
    )
    monkeypatch.setattr(
        "traceview.api.services_locators._write", lambda data, path: None
    )

    result = slv.backfill_fingerprints("pk", "ark", cache=cache)
    assert result["filled"] == 1
    assert result["still_missing"] == 1


# ---------------------------------------------------------------------------
# ``>> nth=N``：后端求值器与前端对齐
# ---------------------------------------------------------------------------

_FAKE_HTML = [
    "html",
    {},
    [
        "body",
        {},
        ["div", {"class": "dup", "id": "d0"}, "a"],
        ["div", {"class": "dup", "id": "d1"}, "b"],
        ["div", {"class": "dup", "id": "d2"}, "c"],
        ["span", {"class": "one"}, "only"],
        ["a", {"href": "/x"}, "link"],
    ],
]


def _real_cache() -> object:
    """一个已经装好 DOM 的 ``TreeCache``（不读盘）。

    ★ 直接填 ``_raw`` / ``_trees`` 而不是 monkeypatch ``load_html_for_archive``：
      这个缓存类的**契约**就是这两个字典（见它的模块注释），
      预填等于"这份归档已经读好了"，语义与真实路径完全一致，
      而且不会绕过 `ready()` 的判断逻辑。
    """
    from traceview.api import services_fingerprint as sf
    from traceview.view import dom_match

    cache = sf.TreeCache()
    cache._raw["ark"] = _FAKE_HTML  # noqa: SLF001
    cache._trees["ark"] = dom_match.build_nodes(_FAKE_HTML)  # noqa: SLF001
    return cache


def test_resolve_supports_nth_suffix():
    """★ ``>> nth=N`` 必须能求值。

    冻结视图里 63.9% 的元素 ``sel`` 是这种形态（实测 424 条里 271 条）。
    后端原先走 ``dom_match``，它对 Playwright 语法一律返回 ``None`` →
    整批报 ``unsupported``。而前端早就能求值 —— 同一个系统里同一条 selector
    前端能判、后端判不了，这个不一致会让"页面级巡检"漏掉大半定位。
    """
    from traceview.api import services_fingerprint as sf  # noqa: F401

    cache = _real_cache()
    status, nodes = cache.resolve("ark", "div.dup >> nth=1")
    assert status == "hit"
    assert len(nodes) == 1
    # nth 是 0-based 第几个：nth=1 → 第二个 div
    assert nodes[0].attrs.get("id") == "d1"


def test_resolve_nth_overflow_is_miss_not_unsupported():
    """``nth`` 越界 = ``miss``（元素个数变了），**不是** ``unsupported``。

    ★ 这条边界最容易错：越界时若返回 ``unsupported``，界面会说"我们判不了"
      —— 而真相是"这一屏里元素数量变了"，那正是用户要知道的结论。
      若返回 ``hit`` 则是更糟的谎报。
    """
    cache = _real_cache()
    status, nodes = cache.resolve("ark", "div.dup >> nth=99")
    assert status == "miss"
    assert nodes == []


def test_resolve_nth_boundary():
    """边界两侧都要对：``nth == len-1`` 是 hit，``nth == len`` 是 miss。"""
    cache = _real_cache()
    # 3 个 div.dup → 合法下标 0,1,2
    assert cache.resolve("ark", "div.dup >> nth=2")[0] == "hit"
    assert cache.resolve("ark", "div.dup >> nth=3")[0] == "miss"


def test_resolve_still_reports_unsupported_for_cross_frame():
    """多段 ``>>`` 链（跨帧）仍然是 ``unsupported``，不许退化。

    ★ 这是"修缺口"时最容易顺手破坏的地方：为了认 ``nth`` 而把整条 ``>>``
      链都交给一个宽松的求值器，跨帧就会拿前缀去误命中 ——
      结果是"框到错的元素"并且不报错。
    """
    cache = _real_cache()
    for sel in (
        "div >> internal:control=enter-frame >> div",
        "div >> nth=0 >> span",
        "iframe >> div",
    ):
        status, nodes = cache.resolve("ark", sel)
        assert status == "unsupported", sel
        assert nodes == []


def test_resolve_xpath_is_never_reported_as_miss():
    """★ XPath 必须走 XPath 求值器，不能被当成 CSS 报 ``miss``。

    这是本次改动最危险的坑：``view_candidates.evaluate_on`` 是认 Nth 的求值器，
    但它**词法上不拒绝 XPath** —— 实测 ``//div`` 会当成 CSS tag 解析后返回 0 个。
    若把 ``resolve`` 整体改成 ``evaluate_on``，每条 XPath 定位都会被静默报成
    "元素找不到了"，而它们其实好好地在那。

    XPath 在真实数据里占 11/64（本轮实测），所以这里必须逐条区分。
    """
    cache = _real_cache()
    status, nodes = cache.resolve("ark", "//div[@class='dup']")
    assert status == "multi", "XPath 应命中 3 个 div.dup"
    assert len(nodes) == 3

    # 而"求不了"的 XPath（标量表达式）仍然是 unsupported，不是 miss
    status, _ = cache.resolve("ark", "count(//div)")
    assert status == "unsupported"

def test_resolve_xpath_with_nth():
    """XPath 与 ``nth`` 组合也要对（两种后缀都可能同时出现）。"""
    cache = _real_cache()
    status, nodes = cache.resolve("ark", "//div[@class='dup'] >> nth=0")
    assert status == "hit"
    assert nodes[0].attrs.get("id") == "d0"


def test_resolve_plain_css_unchanged():
    """不带 ``>>`` 的普通 selector：行为必须与改动前**逐字一致**。

    ★ 这条是"不许退化"的基线。库里现有的每一条 selector 都走这条路，
      而 ``dom_match`` 有 418 行、几乎没有专门测试 —— 所以改动时只许在旁边
      加分支，不许替换它。

    ★ 语法非法的 CSS（``div[[``）在 ``dom_match`` 里返回的是**空列表**
      而不是 ``None``（它内部 ``_parse_step`` 失败就跳过该组），
      所以既有语义是 ``miss``。这里断言的就是**现状**，不是理想值 ——
      本次改动不负责改变它，改了会让既有定位的判定整体漂移。
    """
    cache = _real_cache()
    assert cache.resolve("ark", ".one")[0] == "hit"
    assert cache.resolve("ark", "div.dup")[0] == "multi"
    assert cache.resolve("ark", "nosuchtag")[0] == "miss"
    # 语法非法：既有语义就是 miss（保持现状，见 docstring）
    assert cache.resolve("ark", "div[[")[0] == "miss"
    # 空串是"求不了"（与"没有"分开）
    assert cache.resolve("ark", "")[0] == "unsupported"

