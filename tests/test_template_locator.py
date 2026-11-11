"""变量模板定位：后端契约（校验 / 落盘 / 检测 / 补算 / 向后兼容）。

★ 这一层测试的不是"模板好不好用"（那是浏览器里的事），而是**四条不变量**：

1. 模板是**人确认的资产**：只有 PATCH 能写，``collect`` 重采不许覆盖或抹掉。
2. 服务端**不冒充有能力**：XPath 模板在服务端求不了 → 如实 ``unsupported``；
   CSS 模板只能回答"集合选择器还在不在"，变量取值必须指向详情列现验。
   任何模板都不许报 ``ok``（那等于用"没检查"冒充"检查通过"）。
3. ``broken`` 与 ``undetermined`` 分开：CSS 的 base 命中 0 才是真的 ``gone``。
4. 老数据（无 ``template`` 字段）读取/检测/补算逐字不变 —— 附加字段不能
   悄悄改变既有语义。

反向验证：每个"应当拒绝/应当报 unsupported"的断言，都对应一个把规则改坏
就立刻变绿的成对用例（见各 ``*_rejects`` 与 ``test_liveness_*`` 里的反向断言）。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_locators, services_liveness as slv
from traceview.api.routes_pages import ElementPatchBody
from traceview.store import layout
from traceview.view.dom_match import DomNode


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    yield tmp_path / "data"
    settings.reset_settings()


PAGE_KEY = "p" + "a" * 15  # 16 位，过 _safe 白名单


def _seed(data_root, locators: list[dict]) -> None:  # noqa: ANN001
    # collect() 会先校验区域存在（_region_of）；布一份最小 regions.json。
    rp = layout.page_regions(PAGE_KEY)
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(
        json.dumps(
            {
                "page_key": PAGE_KEY,
                "regions_version": "regions/2",
                "revision": 1,
                "saved_at": "2026-01-01T00:00:00Z",
                "source": "manual",
                "regions": [{"id": "r-list", "name": "列表", "kind": "block",
                             "signature": "sig", "sel": "div", "boxes": {}}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    services_locators._write(  # noqa: SLF001 - 测试直接布数据
        {
            "page_key": PAGE_KEY,
            "locators_version": "locators/2",
            "saved_at": "2026-01-01T00:00:00Z",
            "locators": locators,
        },
        layout.page_locators(PAGE_KEY),
    )


def _loc(**extra) -> dict:  # noqa: ANN003
    return {
        "id": "l1-aaaaaa",
        "name": "",
        "desc": "",
        "note": "",
        "enabled": True,
        "selector": "div:nth-of-type(1) > a:nth-of-type(1)",
        "tag": "a",
        "text": "V11",
        "region_id": "r-list",
        "signature": "",
        "local_box": None,
        "page_box": None,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        **extra,
    }


def _tpl(**over) -> dict:  # noqa: ANN003
    """一个合法的模板（XPath 文本类）。"""
    t = {
        "expression": '//a[normalize-space()="{{name}}"]',
        "base": "//a",
        "syntax": "xpath",
        "variable": {
            "name": "name",
            "desc": "文件名",
            "pattern": r"^V\d+$",
        },
    }
    t.update(over)
    return t


class _FakeTree:
    """替身：只实现 ``resolve``。key 是 selector 字符串。"""

    def __init__(self, table: dict[str, tuple[str, list[DomNode]]]):
        self._table = table

    def resolve(self, archive_key: str, selector: str):  # noqa: ANN001
        return self._table.get(selector, ("miss", []))


def _node(tag="a", text=""):  # noqa: ANN001
    return DomNode(
        tag=tag, attrs={}, nth_of_type=1, parent=None,
        raw=[tag, {}, *([text] if text else [])], i=0,
    )


# ---------------------------------------------------------------------------
# 1. 请求体校验：最小不变量，不重算 base
# ---------------------------------------------------------------------------


def test_template_body_dumps_every_variable_field():
    """落盘时 ``variable`` 的每个字段都要在。

    ★ 为什么这条重要：嵌套模型会继承外层的 ``exclude_unset``，把带默认值的
      字段一起丢掉，落盘就成了一个缺字段的半截对象。去掉 ``from_`` 别名之后
      不再需要 ``by_alias``，但「显式 dump 全字段」这条必须仍然成立。
    """
    b = ElementPatchBody.model_validate({"template": _tpl()})
    patch = b.model_dump(exclude_unset=True, exclude={"template"})
    patch["template"] = b.template.model_dump(mode="json")
    v = patch["template"]["variable"]
    assert v == {"name": "name", "desc": "文件名", "pattern": r"^V\d+$"}


@pytest.mark.parametrize(
    "mutate,why",
    [
        (lambda t: t.update(expression='//a[text()="{{name}}"][x="{{name}}"]'), "占位符两次"),
        (lambda t: t.update(expression='//a[text()="V11"]'), "占位符缺失"),
        (lambda t: t.update(base='//a[text()="{{name}}"]'), "base 含占位符"),
        (lambda t: t.update(syntax="playwright"), "syntax 非法"),
        (lambda t: t["variable"].update(name=""), "name 空"),
        (lambda t: t["variable"].update(pattern="x" * 201), "pattern 超长"),
        (lambda t: t.update(expression="x" * 501), "expression 超长"),
        # ★ 已删掉的字段必须仍然被拒：``extra="forbid"`` 是这里唯一能证明
        #   "人填的属性名和表达式里比较的属性不是同一个"这类错误进不来的守卫。
        (lambda t: t["variable"].update(kind="text"), "已删除的 kind 必须被拒"),
        (lambda t: t["variable"].update(label="文件名"), "旧字段 label 必须被拒"),
    ],
)
def test_template_body_rejects_bad_shapes(mutate, why):  # noqa: ANN001
    """★ 反向验证：把任意一条规则放宽，对应的参数化用例会立刻变红。"""
    t = _tpl()
    mutate(t)
    with pytest.raises(Exception):
        ElementPatchBody.model_validate({"template": t})


def test_empty_desc_and_pattern_are_legal():
    """``desc`` / ``pattern`` 留空**必须被接受**。

    ★ 这条是回归守卫，不是风格偏好：它们曾经是 ``min_length=1``，而前端
      新建模板时两者都是空串 —— 结果**点保存直接 422**，界面上看不出任何
      原因（表达式和候选都正常显示）。用户截图里的状态正是这个。
    ★ 语义上留空也说得通：
      · ``desc`` 只是给人看的注释，展示时回退成 ``{{}}`` 里的变量名；
      · ``pattern`` 留空 = 不额外过滤，整族都算命中（表达式本身已经收窄了集合）。
      拿一个纯注释字段阻断保存，是那次 bug 的根。
    """
    t = _tpl()
    t["variable"]["desc"] = ""
    t["variable"]["pattern"] = ""
    got = ElementPatchBody.model_validate({"template": t})
    assert got.template is not None
    assert got.template.variable.desc == ""
    assert got.template.variable.pattern == ""


def test_template_null_is_distinguishable_from_absent():
    """``template: null`` = 清除；字段缺省 = 不动。两者必须能分开。"""
    assert "template" in ElementPatchBody.model_validate({"template": None}).model_fields_set
    assert "template" not in ElementPatchBody.model_validate({"name": "x"}).model_fields_set


def test_name_token_is_per_variable():
    """占位符按 ``variable.name`` 拼，不是硬编码 ``{{name}}``。"""
    t = _tpl()
    t["variable"]["name"] = "file"
    t["expression"] = '//a[normalize-space()="{{file}}"]'
    assert ElementPatchBody.model_validate({"template": t}).template.variable.name == "file"


# ---------------------------------------------------------------------------
# 2. 落盘：PATCH 写 / null 清 / 老字段不动 / collect 不覆盖
# ---------------------------------------------------------------------------


def test_patch_writes_template_and_can_clear_it(data_root):  # noqa: ANN001
    _seed(data_root, [_loc()])

    services_locators.update_locator(PAGE_KEY, "l1-aaaaaa", {"template": _tpl()})
    got = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert got["template"]["variable"]["desc"] == "文件名"
    assert got["template"]["variable"]["pattern"] == r"^V\d+$"
    assert got["name"] == "" and got["selector"].startswith("div:")

    services_locators.update_locator(PAGE_KEY, "l1-aaaaaa", {"template": None})
    assert "template" not in services_locators.read_locators(PAGE_KEY)["locators"][0]


def test_patch_does_not_touch_fields_it_was_not_given(data_root):  # noqa: ANN001
    _seed(data_root, [_loc(name="旧名字", desc="旧描述")])
    services_locators.update_locator(PAGE_KEY, "l1-aaaaaa", {"template": _tpl()})
    got = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert got["name"] == "旧名字" and got["desc"] == "旧描述"


def test_bad_template_shape_does_not_get_written(data_root):  # noqa: ANN001
    _seed(data_root, [_loc()])
    with pytest.raises(Exception):
        services_locators.update_locator(PAGE_KEY, "l1-aaaaaa", {"template": ["not", "a", "dict"]})
    assert "template" not in services_locators.read_locators(PAGE_KEY)["locators"][0]


def test_collect_does_not_overwrite_template(data_root):  # noqa: ANN001
    """★ 核心：采集只补事实，模板是人的判断，不许被重采抹掉。

    反向验证：若 ``collect`` 里把整条 loc 用新 dict 重建，这条会变红。
    """
    tpl = _tpl()
    _seed(data_root, [_loc(template=tpl)])
    services_locators.collect(
        PAGE_KEY, "r-list",
        {"items": [{"selector": "div:nth-of-type(1) > a:nth-of-type(1)", "tag": "a",
                    "text": "V12", "local_box": None}], "archive_key": ""},
    )
    got = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert got["template"] == tpl, "模板必须原样保留"
    assert got["text"] == "V12", "事实字段照常更新"


def test_old_locators_json_without_template_keeps_its_shape(data_root):  # noqa: ANN001
    """★ 向后兼容：PATCH 一个标量字段后，老条目的字段集合完全不变。

    E2E 的 byte-exact 恢复依赖「读侧不擅自增删字段」这条性质 —— 加一个
    ``template: null`` 或把缺省字段补出来，都会让恢复后的文件对不上。
    """
    raw = {
        "page_key": PAGE_KEY,
        "locators_version": "locators/2",
        "saved_at": "2026-01-01T00:00:00Z",
        "locators": [_loc()],
    }
    path = layout.page_locators(PAGE_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    services_locators.update_locator(PAGE_KEY, "l1-aaaaaa", {"name": "改名"})

    before_fields = set(raw["locators"][0])
    after = json.loads(path.read_text(encoding="utf-8"))
    assert "template" not in after["locators"][0], "不许凭空补出 template"
    # ★ 基线只断言「模板相关字段没被加进来」：``update_locator`` 本来就会写
    #   updated_at / actor 这类审计字段，那是既有行为，不是这次改动引入的。
    #   拿整个字段集合比会把一个既有事实当成回归。
    assert before_fields <= set(after["locators"][0]), "老字段一个都不能少"
    assert set(after["locators"][0]) - before_fields <= {"actor"}, "不许冒出别的新字段"
    assert after["locators"][0]["name"] == "改名"
    assert after["locators_version"] == "locators/2", "不升版本"


# ---------------------------------------------------------------------------
# 3. 失效检测：按 syntax 分两档，绝不冒充 ok
# ---------------------------------------------------------------------------


def test_xpath_template_is_unsupported_and_points_to_detail_panel():
    """服务端没有 XPath 求值器 → 如实说判不了，并让人去详情列现验。"""
    cache = _FakeTree({"//a": ("hit", [_node()])})
    report = slv.check_page([_loc(template=_tpl())], "ark", cache=cache)
    assert report["counts"][slv.STATUS_UNSUPPORTED] == 1
    assert report["counts"][slv.STATUS_OK] == 0
    assert report["broken"] == []
    assert "详情列" in report["undetermined"][0]["why"]
    # 反向验证：XPath 求值器若被误加，这条 reason 会变，测试立刻变红
    assert "XPath" in report["undetermined"][0]["why"]


def test_css_template_base_hit_is_undetermined_not_ok():
    """CSS base 命中多个 ≠ 正常。能诚实回答的只有"集合还在"，取值需现验。"""
    tpl = _tpl(syntax="css", expression='a.display-name[title="{{name}}"]', base="a.display-name")
    cache = _FakeTree({"a.display-name": ("multi", [_node(), _node(), _node()])})
    report = slv.check_page([_loc(template=tpl)], "ark", cache=cache)
    assert report["counts"][slv.STATUS_OK] == 0
    assert report["counts"][slv.STATUS_UNSUPPORTED] == 1
    assert report["broken"] == []
    row = report["undetermined"][0]
    assert row["hits"] == 3 and "现验" in row["why"]


def test_css_template_base_miss_is_gone():
    """唯一能自动判的坏情形：集合选择器一个都没命中。"""
    tpl = _tpl(syntax="css", expression='a.display-name[title="{{name}}"]', base="a.display-name")
    cache = _FakeTree({"a.display-name": ("miss", [])})
    report = slv.check_page([_loc(template=tpl)], "ark", cache=cache)
    assert report["counts"][slv.STATUS_GONE] == 1
    assert [r["id"] for r in report["broken"]] == ["l1-aaaaaa"]
    assert report["counts"][slv.STATUS_UNSUPPORTED] == 0
    assert "集合选择器" in report["broken"][0]["why"]


def test_css_template_dom_unreadable_is_separate_from_gone():
    """DOM 读不到 ≠ 元素消失。压平会把一次工具故障显示成页面改版。"""
    tpl = _tpl(syntax="css", expression='a.display-name[title="{{name}}"]', base="a.display-name")
    cache = _FakeTree({"a.display-name": ("unsupported", [])})
    report = slv.check_page([_loc(template=tpl)], "ark", cache=cache)
    assert report["counts"][slv.STATUS_GONE] == 0
    assert report["counts"][slv.STATUS_UNSUPPORTED] == 1
    assert "读不到 DOM" in report["undetermined"][0]["why"]


def test_malformed_template_is_undetermined_with_actionable_why():
    """手工写坏的数据：不崩、不猜、给可操作的提示。"""
    report = slv.check_page(
        [_loc(template={"syntax": "wat"})], "ark", cache=_FakeTree({})
    )
    assert report["counts"][slv.STATUS_UNSUPPORTED] == 1
    assert "重新保存" in report["undetermined"][0]["why"]


def test_template_rows_do_not_change_plain_row_results(data_root):  # noqa: ANN001
    """混在同一页里：模板行走自己的分支，普通行的结论一字不变。"""
    node = _node("a", "V11")
    from traceview.view import fingerprint as fp

    cache = _FakeTree({"#a": ("hit", [node]), "a.display-name": ("miss", [])})
    locs = [
        _loc(id="plain", selector="#a", fingerprint=fp.fingerprint_of(node)),
        _loc(
            id="tpl", selector="#b",
            template=_tpl(syntax="css", expression='a.display-name[title="{{name}}"]',
                          base="a.display-name"),
        ),
    ]
    report = slv.check_page(locs, "ark", cache=cache)
    assert report["counts"][slv.STATUS_OK] == 1
    assert report["counts"][slv.STATUS_GONE] == 1
    assert [r["id"] for r in report["ok"]] == ["plain"]
    assert [r["id"] for r in report["broken"]] == ["tpl"]


# ---------------------------------------------------------------------------
# 4. 补算：模板行跳过，dry_run 不虚报
# ---------------------------------------------------------------------------


def test_backfill_skips_template_rows_and_counts_still_missing(monkeypatch):
    """集合没有单一指纹；写第一个命中节点是"错误元素的权威描述"。"""
    cache = _FakeTree({"//a": ("hit", [_node()])})
    stored = [
        _loc(id="plain", selector="//a"),
        _loc(id="tpl", selector="//a", template=_tpl()),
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
    assert result["still_missing"] == 1
    assert result["skipped"][0]["id"] == "tpl"
    assert "一组元素" in result["skipped"][0]["why"]
    tpl_written = next(l for l in written["locators"] if l["id"] == "tpl")
    assert "fingerprint" not in tpl_written, "一个字都不该写"
    plain_written = next(l for l in written["locators"] if l["id"] == "plain")
    assert "fingerprint" in plain_written


def test_dryrun_does_not_promise_to_fill_template_rows(monkeypatch):
    """★ dry_run 与真实补算必须同一条判据。

    否则预演说"能补 2 条"、真跑只补 1 条 —— 一个会说谎的预演比没有更糟。
    """
    from traceview.api import routes_pages

    class _Cache:
        def resolve(self, archive_key, selector):  # noqa: ANN001
            return ("hit", [_node()])

    # 直接测路由函数：它只依赖 _page / _safe / 取数 / TreeCache。
    # ★ 不用 TestClient：那个函数本身就是一个普通 Python 函数，起一整套 app
    #   反而把「同一条判据」这个断言淹没在无关的装置里。
    monkeypatch.setattr(routes_pages, "_page", lambda pk: {})
    monkeypatch.setattr(
        routes_pages.services_locators, "read_locators",
        lambda pk: {"locators": [_loc(id="plain", selector="#a"),
                                _loc(id="tpl", selector="#a", template=_tpl())]},
    )
    monkeypatch.setattr(
        "traceview.api.services_fingerprint.TreeCache", lambda: _Cache()
    )
    body = routes_pages.BackfillBody(archive_key="ark", dry_run=True)
    out = routes_pages.post_backfill_fingerprints(PAGE_KEY, body)
    assert out["would_fill"] == 1
    assert out["would_skip"] == 1
    assert out["written"] is False
