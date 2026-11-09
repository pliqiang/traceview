"""URL 级页面存储：身份派生、块合并语义、几何按归档分记、级联删除。

这一组测试盯的是**语义**而不是实现：几何为什么必须按归档分记、删块为什么要
连带删标注并回报条数、删归档为什么保留名字却清掉几何。这些都是"看起来能跑、
但在第二份快照上会给出错误答案"的地方。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_locators, services_pages, services_regions
from traceview.model import NotFound
from traceview.store import layout


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    yield tmp_path / "data"
    settings.reset_settings()


def _write_page(page_key: str, regions: list[dict], locators: list[dict] | None = None) -> None:
    layout.page_regions(page_key).parent.mkdir(parents=True, exist_ok=True)
    layout.page_regions(page_key).write_text(
        json.dumps(
            {
                "page_key": page_key,
                "regions_version": "regions/2",
                "revision": 1,
                "saved_at": "2026-01-01T00:00:00Z",
                "source": "manual",
                "regions": regions,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if locators is not None:
        services_locators._write(  # noqa: SLF001 - 测试直接布数据
            {
                "page_key": page_key,
                "locators_version": "locators/2",
                "saved_at": "2026-01-01T00:00:00Z",
                "locators": locators,
            },
            layout.page_locators(page_key),
        )


# ---------------------------------------------------------------------------
# page_key
# ---------------------------------------------------------------------------


def test_page_key_is_stable_and_path_safe():
    a = services_pages.page_key_for("console.example.com", "/v/list/:id")
    b = services_pages.page_key_for("console.example.com", "/v/list/:id")
    assert a == b
    assert a.startswith("p") and len(a) == 16
    # 会直接拼进文件系统路径，必须过同一套白名单
    assert services_materialize_safe(a)


def services_materialize_safe(value: str) -> bool:
    from traceview.api import services_materialize

    return bool(services_materialize._SAFE_NAME.match(value))  # noqa: SLF001


def test_page_key_differs_by_host_and_pattern():
    same_pattern = services_pages.page_key_for("a.example.com", "/v/list/:id")
    assert same_pattern != services_pages.page_key_for("b.example.com", "/v/list/:id")
    assert same_pattern != services_pages.page_key_for("a.example.com", "/v/list/:id/x")


def test_key_for_url_splits_host_out_of_identity():
    key, host, pattern = services_pages.key_for_url("https://console.example.com/v/list/9")
    assert host == "console.example.com"
    assert pattern.startswith("/v/list/")
    assert key == services_pages.page_key_for(host, pattern)


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------


def test_missing_page_is_404_not_empty(data_root):
    """页面不存在要 404 —— 与"这一页还没有块"是两件事。"""
    with pytest.raises(NotFound):
        services_pages.read_meta("pdeadbeefdeadbee")


def test_missing_regions_returns_empty_skeleton(data_root):
    """页面存在但没标注过 → 空列表，不是 404。"""
    assert services_regions.read_regions("p0000000000000001")["regions"] == []


# ---------------------------------------------------------------------------
# 几何按归档分记（核心语义）
# ---------------------------------------------------------------------------


def test_box_is_recorded_per_archive(data_root):
    page_key = "p0000000000000001"
    services_regions.save_regions(
        page_key,
        {
            "archive_key": "aaaa1111",
            "viewport": {"w": 1000, "h": 800},
            "scroll": {"x": 0, "y": 0},
            "regions": [
                {"id": "r1", "name": "左栏", "kind": "left_rail", "sel": "#left",
                 "box": {"x": 0, "y": 0, "w": 200, "h": 800}},
            ],
        },
    )
    # 第二份快照：同一块（同 id、同 signature），框不同
    services_regions.save_regions(
        page_key,
        {
            "archive_key": "bbbb2222",
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r1", "name": "左栏", "kind": "left_rail", "sel": "#left",
                 "box": {"x": 0, "y": 0, "w": 240, "h": 800}},
            ],
        },
    )

    region = services_regions.read_regions(page_key)["regions"][0]
    assert set(region["boxes"]) == {"aaaa1111", "bbbb2222"}
    assert region["boxes"]["aaaa1111"]["w"] == 200
    assert region["boxes"]["bbbb2222"]["w"] == 240
    # **块只有一块**，不是两份
    assert len(services_regions.read_regions(page_key)["regions"]) == 1


def test_saving_without_box_keeps_other_archives_geometry(data_root):
    """改名字不该顺手抹掉别的快照的框 —— 编辑者没看过那一屏。"""
    page_key = "p0000000000000002"
    services_regions.save_regions(
        page_key,
        {
            "archive_key": "aaaa1111",
            "viewport": {"w": 1000, "h": 800},
            "regions": [{"id": "r1", "kind": "block", "sel": "#a",
                         "box": {"x": 0, "y": 0, "w": 100, "h": 100}}],
        },
    )
    services_regions.save_regions(
        page_key,
        {
            "archive_key": "bbbb2222",
            "viewport": {"w": 1000, "h": 800},
            "regions": [{"id": "r1", "kind": "block", "sel": "#a",
                         "box": {"x": 0, "y": 0, "w": 120, "h": 100}}],
        },
    )
    # 只改名，不传 box
    services_regions.save_regions(
        page_key,
        {
            "archive_key": "bbbb2222",
            "viewport": {"w": 1000, "h": 800},
            "regions": [{"id": "r1", "name": "改过的名字", "kind": "block", "sel": "#a"}],
        },
    )

    region = services_regions.read_regions(page_key)["regions"][0]
    assert region["name"] == "改过的名字"
    assert set(region["boxes"]) == {"aaaa1111", "bbbb2222"}
    assert region["boxes"]["aaaa1111"]["w"] == 100


def test_regions_view_reports_missing_box_instead_of_guessing(data_root):
    """没有该归档的几何 → ``box: null`` + 原因，**不补一个框**。"""
    page_key = "p0000000000000003"
    _write_page(
        page_key,
        [
            {"id": "r1", "name": "列表", "kind": "block", "signature": "s1", "sel": "#l",
             "boxes": {"aaaa1111": {"x": 1, "y": 2, "w": 3, "h": 4,
                                    "viewport": {"w": 1000, "h": 800}}}},
        ],
        locators=[],
    )
    have = services_pages.regions_view(page_key, "aaaa1111")
    # 存储里那一份原样（HTTP 面要它来核对框对不对，所以不在这里裁）
    assert have[0]["range"]["x"] == 1
    assert have[0]["range"]["w"] == 3
    assert have[0]["range"]["viewport"] == {"w": 1000, "h": 800}

    # MCP 面才裁剪
    assert services_pages.brief_range(have[0]["range"]) == {"x": 1, "y": 2, "w": 3, "h": 4}
    assert services_pages.brief_range(None) is None

    missing = services_pages.regions_view(page_key, "cccc3333")
    assert missing[0]["range"] is None
    assert missing[0]["why"] == "not_annotated_in_archive"
    assert missing[0]["archives"] == ["aaaa1111"]


# ---------------------------------------------------------------------------
# 删除语义
# ---------------------------------------------------------------------------


def test_deleting_a_region_orphans_its_elements_instead_of_dropping_them(data_root):
    """删块 → 归属它的标注被标成"失去容器"，**不删除**。

    ★ 这条断言改过一次，原因是旧的理由更站得住脚：标注是"人挑出来的判断
      依据"（selector + 人起的名字 + 备注），块只是容器。删容器就把判断一起
      删掉是不可逆的损失；而"容器没了"本身是可表达、可修复的状态。
      但也不能静默保留一个指向不存在块的 ``region_id`` —— 所以清空归属并
      打 ``orphaned`` 标记，同时**回报条数**。
    """
    page_key = "p0000000000000004"
    _write_page(
        page_key,
        [
            {"id": "r1", "name": "A", "kind": "block", "signature": "s1", "sel": "#a",
             "boxes": {"aaaa1111": {"x": 0, "y": 0, "w": 10, "h": 10,
                                    "viewport": {"w": 1000, "h": 800}}}},
            {"id": "r2", "name": "B", "kind": "block", "signature": "s2", "sel": "#b",
             "boxes": {"aaaa1111": {"x": 0, "y": 0, "w": 10, "h": 10,
                                    "viewport": {"w": 1000, "h": 800}}}},
        ],
        locators=[
            {"id": "l1", "selector": "#x", "region_id": "r1", "name": "人起的名字"},
            {"id": "l2", "selector": "#y", "region_id": "r1", "name": ""},
            {"id": "l3", "selector": "#z", "region_id": "r2", "name": ""},
        ],
    )

    saved = services_regions.save_regions(
        page_key,
        {
            "archive_key": "aaaa1111",
            "viewport": {"w": 1000, "h": 800},
            "regions": [{"id": "r2", "name": "B", "kind": "block", "signature": "s2",
                         "sel": "#b"}],
        },
    )
    assert saved["removed_regions"] == ["r1"]
    assert saved["orphaned_elements"] == 2

    locs = {l["id"]: l for l in services_locators.read_locators(page_key)["locators"]}
    assert set(locs) == {"l1", "l2", "l3"}       # 一条都没被删
    assert locs["l1"]["name"] == "人起的名字"     # 人的判断保住
    assert locs["l1"]["region_id"] == ""          # 归属清空，不再指向不存在的块
    assert locs["l1"]["orphaned"] is True
    assert locs["l3"]["region_id"] == "r2"        # 别的块不受影响
    assert "orphaned" not in locs["l3"]


def test_prune_archive_clears_boxes_but_keeps_regions(data_root):
    page_key = "p0000000000000005"
    _write_page(
        page_key,
        [
            {"id": "r1", "name": "名字还在", "kind": "block", "signature": "s1", "sel": "#a",
             "boxes": {"aaaa1111": {"x": 0, "y": 0, "w": 10, "h": 10,
                                    "viewport": {"w": 1000, "h": 800}},
                       "bbbb2222": {"x": 0, "y": 0, "w": 10, "h": 10,
                                    "viewport": {"w": 1000, "h": 800}}}},
        ],
        locators=[],
    )
    assert services_regions.prune_archive("aaaa1111") == 1
    region = services_regions.read_regions(page_key)["regions"][0]
    assert set(region["boxes"]) == {"bbbb2222"}
    assert region["name"] == "名字还在"


def test_drop_archive_geometry_keeps_name_but_marks_unknown(data_root):
    page_key = "p0000000000000006"
    _write_page(
        page_key,
        [{"id": "r1", "name": "A", "kind": "block", "signature": "s1", "sel": "#a",
          "boxes": {"aaaa1111": {"x": 0, "y": 0, "w": 10, "h": 10,
                                 "viewport": {"w": 1000, "h": 800}}}}],
        locators=[
            {"id": "l1", "selector": "#x", "region_id": "r1", "name": "人起的名字",
             "observed_in": "aaaa1111",
             "local_box": {"x": 1, "y": 2, "w": 3, "h": 4},
             "page_box": {"x": 1, "y": 2, "w": 3, "h": 4}},
        ],
    )
    assert services_locators.drop_archive_geometry(page_key, "aaaa1111") == 1
    loc = services_locators.read_locators(page_key)["locators"][0]
    assert loc["name"] == "人起的名字"      # 人的判断保留
    assert loc["observed_in"] == ""
    assert loc["local_box"] is None         # 几何随快照消失
    assert loc["geometry_unknown"] is True


# ---------------------------------------------------------------------------
# 标注
# ---------------------------------------------------------------------------


def test_collect_does_not_overwrite_human_fields(data_root):
    page_key = "p0000000000000007"
    _write_page(
        page_key,
        [{"id": "r1", "name": "A", "kind": "block", "signature": "s1", "sel": "#a",
          "boxes": {"aaaa1111": {"x": 10, "y": 20, "w": 100, "h": 100,
                                 "viewport": {"w": 1000, "h": 800}}}}],
        locators=[],
    )
    services_locators.collect(
        page_key, "r1",
        {"items": [{"selector": "#btn", "tag": "button", "text": "保存",
                    "local_box": {"x": 1, "y": 2, "w": 30, "h": 10}}]},
        archive_key="aaaa1111",
    )
    loc = services_locators.read_locators(page_key)["locators"][0]
    assert loc["page_box"] == {"x": 11, "y": 22, "w": 30, "h": 10}  # 局部 + 区域左上角
    services_locators.update_locator(page_key, loc["id"], {"name": "保存按钮"})

    # 再采集一次：只补事实
    services_locators.collect(
        page_key, "r1",
        {"items": [{"selector": "#btn", "tag": "button", "text": "保存(已改)"}]},
        archive_key="aaaa1111",
    )
    loc = services_locators.read_locators(page_key)["locators"][0]
    assert loc["name"] == "保存按钮"      # 人填的不被覆盖
    assert loc["text"] == "保存(已改)"    # 事实被更新
    assert loc["page_box"]["x"] == 11     # 没传 local_box 就保持原值
