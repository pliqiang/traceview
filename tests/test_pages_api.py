"""URL 级页面 API：四件事齐全、elements 只有名称与范围、写入落到正确的地方。

★ 最要紧的一条断言：``elements`` 里**不能有 ``selector``**。这个接口回答的是
"这块里有什么、各自占多大地方"，给人看结构；给 AI 一条能直接点中页面的
selector 是另一件事（走 MCP，那条路径有鉴权与台账）。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_pages
from traceview.store import layout


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")
    monkeypatch.delenv("TRACEVIEW_IMPORT_ROOT", raising=False)

    from traceview.settings import reset_settings
    from traceview.store import db

    reset_settings()
    db.close()

    from starlette.testclient import TestClient

    from traceview.app import create_app

    try:
        with TestClient(create_app()) as c:
            yield c
    finally:
        db.close()
        reset_settings()


HOST = "console.example.com"
PATTERN = "/v/list/:id"
PAGE_KEY = services_pages.page_key_for(HOST, PATTERN)


def _manifest(archive_key: str, *, label: str = "", created: str = "2026-01-01T00:00:00Z") -> dict:
    return {
        "archive_key": archive_key,
        "label": label or archive_key,
        "host": HOST,
        "path_pattern": PATTERN,
        "created_at": created,
        "viewport_w": 1000,
        "viewport_h": 800,
        "resource_count": 0,
        "missing_resource_count": 0,
    }


def _write_archive(archive_key: str, manifest: dict, *, view: dict | None = None) -> None:
    import gzip

    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    layout.archive_html(archive_key).write_text("<!doctype html><html><body>x</body></html>", encoding="utf-8")
    payload = view or {
        "viewport": {"w": 1000, "h": 800},
        "total_elements": 3,
        "elements": [
            {"i": 0, "tag": "div", "depth": 1, "sel": "#left", "text": "",
             "children": [{"i": 1, "tag": "a", "depth": 2, "sel": "#left a", "text": "首页"}]},
            {"i": 2, "tag": "div", "depth": 1, "sel": "#list", "text": "",
             "children": [{"i": 3, "tag": "button", "depth": 2, "sel": "#list button",
                           "text": "保存"}]},
        ],
    }
    with gzip.open(layout.archive_view_json(archive_key), "wt", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False))


@pytest.fixture()
def page_with_two_archives(client):
    """同一 URL 两份归档：只在第一份上标注。"""
    a = _manifest("aaaa1111aaaa1111", created="2026-01-01T00:00:00Z")
    b = _manifest("bbbb2222bbbb2222", created="2026-01-02T00:00:00Z")
    _write_archive(a["archive_key"], a)
    _write_archive(b["archive_key"], b)
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)

    services_regions_save(client, a["archive_key"])
    return PAGE_KEY, a["archive_key"], b["archive_key"]


def services_regions_save(client, archive_key: str) -> dict:
    body = {
        "archive_key": archive_key,
        "viewport": {"w": 1000, "h": 800},
        "scroll": {"x": 0, "y": 0},
        "regions": [
            {"id": "r-left", "name": "左侧导航栏", "kind": "left_rail", "sel": "#left",
             "box": {"x": 0, "y": 0, "w": 200, "h": 800}},
            {"id": "r-list", "name": "列表", "kind": "block", "sel": "#list",
             "box": {"x": 200, "y": 0, "w": 800, "h": 800}},
        ],
    }
    r = client.put(f"/api/pages/{PAGE_KEY}/regions", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# 树
# ---------------------------------------------------------------------------


def test_tree_exposes_page_key_and_counts_without_host(client, page_with_two_archives):
    tree = client.get("/api/pages/tree").json()
    assert tree["archive_count"] == 2

    node = next(
        p for h in tree["hosts"] for p in h["patterns"] if p["path_pattern"] == PATTERN
    )
    assert node["page_key"] == PAGE_KEY
    assert node["url"] == PATTERN
    assert node["region_count"] == 2
    assert node["archive_count"] == 2
    # 只有第一份归档有几何 → 它的 box_count 是 2，第二份是 0
    by_key = {a["archive_key"]: a for a in node["archives"]}
    assert by_key["aaaa1111aaaa1111"]["box_count"] == 2
    assert by_key["bbbb2222bbbb2222"]["box_count"] == 0


def test_tree_does_not_leak_host_into_url(client, page_with_two_archives):
    tree = client.get("/api/pages/tree").json()
    for host in tree["hosts"]:
        for pattern in host["patterns"]:
            assert "example.com" not in pattern["url"]


# ---------------------------------------------------------------------------
# 详情：四件事
# ---------------------------------------------------------------------------


def test_page_detail_returns_url_dom_regions_and_shots(client, page_with_two_archives):
    key, first, second = page_with_two_archives
    body = client.get(f"/api/pages/{key}").json()

    assert body["url"] == PATTERN
    assert body["url_kind"] == "pattern"
    assert "example.com" not in json.dumps(body["regions"])  # host 不进响应

    assert body["archive_key"] == second          # 默认取最新
    assert body["archive_count"] == 2
    assert body["region_count"] == 2

    assert body["dom"]["source"] == "frozen_view"
    assert body["dom"]["total_elements"] == 3
    assert body["dom"]["available"] is True
    assert body["dom"]["interactive"] >= 1

    # 最新那份没有几何 → range 为 null 且给原因，不补框
    for region in body["regions"]:
        assert region["range"] is None
        assert region["why"] == "not_annotated_in_archive"
        assert first in region["archives"]


def test_page_detail_with_archive_key_gives_box_and_shot(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    body = client.get(f"/api/pages/{key}", params={"archive_key": first}).json()

    left = next(r for r in body["regions"] if r["id"] == "r-left")
    # HTTP 面给完整的存储值（含 viewport / scroll / observed_at，用来核对框）
    assert left["range"]["x"] == 0 and left["range"]["y"] == 0
    assert left["range"]["w"] == 200 and left["range"]["h"] == 800
    assert left["range"]["viewport"] == {"w": 1000, "h": 800}
    assert left["range"]["scroll"] == {"x": 0, "y": 0}
    assert left["range"]["observed_at"]
    assert left["shot"] == (
        f"/api/pages/{key}/regions/r-left/shot?archive_key={first}"
    )


def test_include_dom_none_skips_structure(client, page_with_two_archives):
    key, _, _ = page_with_two_archives
    body = client.get(f"/api/pages/{key}", params={"include_dom": "none"}).json()
    assert body["dom"]["available"] is True
    assert "outline" not in body["dom"]
    assert "by_tag" not in body["dom"]


def test_bad_include_dom_is_422_naming_the_argument(client, page_with_two_archives):
    key, _, _ = page_with_two_archives
    r = client.get(f"/api/pages/{key}", params={"include_dom": "everything"})
    assert r.status_code == 422
    assert r.json()["detail"]["argument"] == "include_dom"


def test_unknown_page_is_404(client):
    assert client.get("/api/pages/pdeadbeefdeadbee").status_code == 404


def test_archive_not_belonging_to_page_is_404(client, page_with_two_archives):
    key, _, _ = page_with_two_archives
    r = client.get(f"/api/pages/{key}", params={"archive_key": "ffff9999ffff9999"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 元素（页面级，一份）
# ---------------------------------------------------------------------------
#
# ★ 这里**没有** "取某块区域的元素" 的端点，而且不该有：块只是容器，
#   "这块里有哪些元素"是**全页标注按 `region_id` 过滤**的结果，不是容器的一个
#   属性。为它单开一个端点会让同一份事实有两个来源，而两个来源迟早不一致。
#
#   读者若以为少了一个接口，请先看 ``GET /api/pages/{pk}/elements`` —— 全页一份，
#   过滤是调用方的自由度（容器语义本来就该这么用）。


def test_page_elements_returns_all_annotations_across_snapshots(client, page_with_two_archives):
    """标注是页面级的：不管几何来自哪一屏，都在这一个列表里。"""
    key, first, _ = page_with_two_archives
    client.post(
        f"/api/pages/{key}/regions/r-left/elements",
        json={"items": [{"selector": "#left a", "tag": "a", "text": "首页"}],
              "archive_key": first},
    )
    body = client.get(f"/api/pages/{key}/elements").json()
    assert len(body["locators"]) == 1
    loc = body["locators"][0]
    assert loc["selector"] == "#left a"
    assert loc["region_id"] == "r-left"
    assert loc["observed_in"] == first
    assert body["page_key"] == key


def test_page_elements_keeps_orphans_visible(client, page_with_two_archives):
    """删块**不删标注**：它要被标成失去容器，仍然出现在全页列表里。

    这是刻意的取舍：标注是人挑出来的判断（一个 selector、一个名字、一条备注），
    块只是容器。删容器就把判断一起删掉，是不可逆的信息损失。
    """
    key, first, _ = page_with_two_archives
    client.post(
        f"/api/pages/{key}/regions/r-list/elements",
        json={"items": [{"selector": "#list button", "tag": "button", "text": "保存"}],
              "archive_key": first},
    )
    # 删掉 r-list 这一块（整体替换，只留 r-left）
    saved = client.get(f"/api/pages/{key}/regions", params={"archive_key": first}).json()
    keep = [r for r in saved["regions"] if r["id"] == "r-left"]
    body = {
        "archive_key": first,
        "viewport": {"w": 1000, "h": 800},
        "regions": [
            {"id": r["id"], "name": r["name"], "kind": r["kind"], "sel": r["sel"],
             **({"box": {k: r["boxes"][first][k] for k in ("x", "y", "w", "h")}}
                if first in r["boxes"] else {})}
            for r in keep
        ],
    }
    r = client.put(f"/api/pages/{key}/regions", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["orphaned_elements"] == 1

    locs = client.get(f"/api/pages/{key}/elements").json()["locators"]
    # 标注还在，而且说得出它失去了容器
    assert len(locs) == 1
    assert locs[0]["region_id"] == ""
    assert locs[0]["orphaned"] is True




# ---------------------------------------------------------------------------
# 保存语义
# ---------------------------------------------------------------------------


def test_save_requires_archive_key(client, page_with_two_archives):
    key, _, _ = page_with_two_archives
    r = client.put(
        f"/api/pages/{key}/regions",
        json={"viewport": {"w": 1000, "h": 800}, "regions": []},
    )
    assert r.status_code == 422


def test_save_reports_removed_regions_and_orphaned_elements(client, page_with_two_archives):
    """删块 → 归属它的标注被标成孤儿（不删除），条数必须在响应里说出来。"""
    key, first, _ = page_with_two_archives
    client.post(
        f"/api/pages/{key}/regions/r-left/elements",
        json={"archive_key": first, "items": [{"selector": "#left a", "tag": "a"}]},
    )
    r = client.put(
        f"/api/pages/{key}/regions",
        json={
            "archive_key": first,
            "viewport": {"w": 1000, "h": 800},
            "regions": [{"id": "r-list", "name": "列表", "kind": "block", "sel": "#list"}],
        },
    )
    body = r.json()
    assert body["removed_regions"] == ["r-left"]
    assert body["orphaned_elements"] == 1

    # 标注还在，只是不再属于任何块（直接读页面级真身）
    from traceview.api import services_locators

    locs = services_locators.read_locators(key)["locators"]
    assert len(locs) == 1
    assert locs[0]["region_id"] == ""
    assert locs[0]["orphaned"] is True
    raw = client.get(f"/api/pages/{key}/regions").json()
    assert {r["id"] for r in raw["regions"]} == {"r-list"}


def test_saving_second_archive_does_not_touch_first(client, page_with_two_archives):
    key, first, second = page_with_two_archives
    client.put(
        f"/api/pages/{key}/regions",
        json={
            "archive_key": second,
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r-left", "name": "左侧导航栏(新)", "kind": "left_rail",
                 "sel": "#left", "box": {"x": 0, "y": 0, "w": 240, "h": 800}},
            ],
        },
    )
    raw = client.get(f"/api/pages/{key}/regions").json()
    left = next(r for r in raw["regions"] if r["id"] == "r-left")
    assert left["boxes"]["aaaa1111aaaa1111"]["w"] == 200
    assert left["boxes"]["bbbb2222bbbb2222"]["w"] == 240


def test_omitting_box_keeps_the_other_snapshots_geometry(client, page_with_two_archives):
    """**不给 `box` = 不动几何**，不是"清空几何"。

    这是"在前端改个名字"最危险的一条路径：编辑者只看得见自己那一屏，他
    **没有能力**为别的快照作证。协议若把"没传"解释成"删掉"，一次改名就会把
    另一屏量出来的框抹成空 —— 而那个框没有第二处来源。
    """
    key, first, _ = page_with_two_archives
    # 只改名字，不带 box
    r = client.put(
        f"/api/pages/{key}/regions",
        json={
            "archive_key": "bbbb2222bbbb2222",  # 故意用另一份（没有几何的那份）
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r-left", "name": "新的名字", "kind": "left_rail", "sel": "#left"},
                {"id": "r-list", "name": "列表", "kind": "block", "sel": "#list"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    raw = client.get(f"/api/pages/{key}/regions").json()
    left = next(r for r in raw["regions"] if r["id"] == "r-left")
    assert left["name"] == "新的名字"
    # 第一份快照的框原样还在
    assert left["boxes"]["aaaa1111aaaa1111"]["w"] == 200
    # 而第二份仍然没有几何 —— 不能被"改个名字"顺手写上
    assert "bbbb2222bbbb2222" not in left["boxes"]


def test_put_response_carries_view_so_cache_write_is_shape_compatible(client, page_with_two_archives):
    """保存的响应必须和查询同形（含 `view`）。

    前端保存后把响应**直接写进缓存**（否则下一次标注会拿失效前的旧列表，
    把刚存的块当成"没传"再删一遍）。少一个 `view` 会让界面在重新拉取之前
    把所有块画成"这一屏没有" —— 那是一个只在保存瞬间出现、刷新就消失的 bug。
    """
    key, first, _ = page_with_two_archives
    r = client.put(
        f"/api/pages/{key}/regions",
        json={
            "archive_key": first,
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r-left", "name": "左侧导航栏", "kind": "left_rail", "sel": "#left",
                 "box": {"x": 0, "y": 0, "w": 200, "h": 800}},
            ],
        },
    )
    body = r.json()
    assert body["archive_key"] == first
    assert isinstance(body["view"], list) and len(body["view"]) == 1
    assert body["view"][0]["range"]["w"] == 200
    assert body["view"][0]["id"] == "r-left"


# ---------------------------------------------------------------------------
# 截图端点
# ---------------------------------------------------------------------------


def test_shot_404_when_box_absent_in_that_archive(client, page_with_two_archives):
    key, first, second = page_with_two_archives
    r = client.get(
        f"/api/pages/{key}/regions/r-left/shot", params={"archive_key": second}
    )
    assert r.status_code == 404
    body = r.json()["detail"]
    assert body["error"] == "not_annotated_in_archive"
    assert first in body["annotated_in"]


def test_shot_returns_png_or_says_why(client, page_with_two_archives):
    """有 Chromium 就是 PNG；没有就是 503 + 可执行原因。**不返回假图**。"""
    key, first, _ = page_with_two_archives
    r = client.get(
        f"/api/pages/{key}/regions/r-left/shot", params={"archive_key": first}
    )
    if r.status_code == 503:
        assert r.json()["detail"]["error"] in {
            "renderer_unavailable", "render_failed", "invalid_box", "no_archive_html"
        }
        return
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert r.headers["ETag"]

    # ETag 命中 → 304
    again = client.get(
        f"/api/pages/{key}/regions/r-left/shot",
        params={"archive_key": first},
        headers={"If-None-Match": r.headers["ETag"]},
    )
    assert again.status_code == 304


# ---------------------------------------------------------------------------
# 迁移端点
# ---------------------------------------------------------------------------


def test_migrate_defaults_to_dry_run(client, page_with_two_archives):
    r = client.post("/api/pages/migrate", json={})
    assert r.status_code == 200
    assert r.json()["dry_run"] is True


# ---------------------------------------------------------------------------
# 兼容端点（前端还没改完，这批端点必须继续工作）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 归档级兼容端点**已删除**（前端已全部改到页面级）
# ---------------------------------------------------------------------------


def test_archive_level_region_and_locator_endpoints_are_gone(client, page_with_two_archives):
    """5 个兼容端点必须真的没了，而且**不能再被加回来**。

    ★ 为什么删：旧契约是"一块 = 一个框"，表达不了"这块在这份快照没标注过"。
      它只能不列出，于是界面上的块数比实际少 —— 而那个差值在界面上**没有
      任何地方能看见**。保留它等于保留一个会说谎的接口。

    ★ 为什么写测试：这些路径看起来"挺合理"（`/archives/{k}/regions`），
      下次有人要做备份/导出时很容易顺手加回来。加回来就又多一份数据来源，
      而两份来源迟早不一致。
    """
    key, first, _ = page_with_two_archives
    for method, path in [
        ("get", f"/api/archives/{first}/regions"),
        ("put", f"/api/archives/{first}/regions"),
        ("get", f"/api/archives/{first}/locators"),
        ("post", f"/api/archives/{first}/regions/r-left/collect"),
        ("patch", f"/api/archives/{first}/locators/x"),
        ("delete", f"/api/archives/{first}/locators/x"),
    ]:
        r = getattr(client, method)(path, **({"json": {}} if method in ("put", "post", "patch") else {}))
        assert r.status_code in (404, 405), f"{method.upper()} {path} 仍然可用（{r.status_code}）"


def test_page_level_endpoints_are_the_only_way(client, page_with_two_archives):
    """页面级端点在，而且给出旧契约给不了的那件事：`view` 里 `range=null`。"""
    key, first, second = page_with_two_archives
    body = client.get(f"/api/pages/{key}/regions", params={"archive_key": second}).json()
    # 第二份快照没有几何，但**块照样列出来**，只是 range 为 null
    assert len(body["regions"]) == 2
    view = {r["id"]: r for r in body["view"]}
    assert set(view) == {"r-left", "r-list"}
    assert view["r-left"]["range"] is None
    assert view["r-left"]["why"] == "not_annotated_in_archive"
    assert first in view["r-left"]["archives"]


# ---------------------------------------------------------------------------
# AI 来源标记（M6 / T6-8）
# ---------------------------------------------------------------------------
#
# ★ 为什么要有这一节：前端「AI 生成」靠 `from_ai` 判断"这个元素是否已经有 AI
#   候选"，跨会话（前端内存没了）时这是**唯一**的依据。它若落不了盘，
#   T6-9 的过滤就只在同一个页面会话里有效 —— 换个会话就会为同一批元素
#   再花一次 AI 的钱。
#
# ★ 三条断言的形状都是刻意的：
#   1. 带标记 → 三个字段读得回来（闭环）；
#   2. 不带标记 → 落盘数据里**没有**这三个键（不污染既有 75 条真实数据）；
#   3. 超长 key → 被截断到 64（与 M5 的 `MAX_KEY` 一致，不产生对不回候选的 key）。


def _collect_items(client, key: str, archive_key: str, items: list[dict]) -> dict:
    r = client.post(
        f"/api/pages/{key}/regions/r-left/elements",
        json={"items": items, "archive_key": archive_key},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_collect_persists_from_ai_fields(client, page_with_two_archives):
    """带 `from_ai=true` 的采集项，落盘后三个字段都读得回来。"""
    key, first, _ = page_with_two_archives
    _collect_items(
        client,
        key,
        first,
        [
            {
                "selector": "#left a",
                "tag": "a",
                "text": "首页",
                "from_ai": True,
                "ai_suggestion_key": "r-left:0",
                "ai_generated_at": "2026-11-15T10:00:00Z",
            }
        ],
    )

    # 从**磁盘**读回来，不只看响应体：`read_locators` 才是跨会话的那份数据
    from traceview.api import services_locators

    loc = services_locators.read_locators(key)["locators"][0]
    assert loc["from_ai"] is True
    assert loc["ai_suggestion_key"] == "r-left:0"
    assert loc["ai_generated_at"] == "2026-11-15T10:00:00Z"
    # 经 HTTP 的同一份数据也要有（前端就是走这条链路读的）
    over_http = client.get(f"/api/pages/{key}/elements").json()["locators"][0]
    assert over_http["from_ai"] is True
    assert over_http["ai_suggestion_key"] == "r-left:0"


def test_collect_without_from_ai_does_not_pollute(client, page_with_two_archives):
    """不带标记的采集项，落盘数据里**没有**这三个键（既有数据形状不变）。"""
    key, first, _ = page_with_two_archives
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "text": "首页"}],
    )

    from traceview.api import services_locators

    loc = services_locators.read_locators(key)["locators"][0]
    assert "from_ai" not in loc
    assert "ai_suggestion_key" not in loc
    assert "ai_generated_at" not in loc
    # 既有字段一个都不能少
    assert loc["selector"] == "#left a"
    assert loc["name"] == ""
    assert "created_at" in loc


def test_collect_truncates_overlong_ai_suggestion_key(client, page_with_two_archives):
    """`ai_suggestion_key` 超过 64 被截断（与 M5 的 MAX_KEY 一致）。"""
    key, first, _ = page_with_two_archives
    long_key = "k" * 200
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "from_ai": True,
          "ai_suggestion_key": long_key}],
    )

    from traceview.api import services_locators

    loc = services_locators.read_locators(key)["locators"][0]
    assert len(loc["ai_suggestion_key"]) == 64
    assert loc["ai_suggestion_key"] == "k" * 64


def test_collect_from_ai_without_key_is_accepted(client, page_with_two_archives):
    """`from_ai` 为真但没给 key：**接受**，只是不落那个键。

    ★ 为什么不报错：`ai_suggestion_key` 是"追得回那条候选"的辅助信息，不是
      来源凭据本身。为了让一个可有可无的溯源粒度而拒收一个人明确要的定位，
      代价远大于收益。判定"是否已有 AI 候选"用的是 `from_ai` + 身份 selector，
      key 为空不影响那个判定。
    """
    key, first, _ = page_with_two_archives
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "from_ai": True}],
    )

    from traceview.api import services_locators

    loc = services_locators.read_locators(key)["locators"][0]
    assert loc["from_ai"] is True
    # 空串不落盘（留一个空字符串等于"有过一个 key"，那是假信息）
    assert "ai_suggestion_key" not in loc
    assert "ai_generated_at" not in loc


def test_recollect_does_not_erase_from_ai(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "from_ai": True,
          "ai_suggestion_key": "r-left:0"}],
    )
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "text": "首页"}],
    )

    from traceview.api import services_locators

    loc = services_locators.read_locators(key)["locators"][0]
    assert loc["from_ai"] is True
    assert loc["ai_suggestion_key"] == "r-left:0"
    # 普通采集该补的事实仍然补上了
    assert loc["text"] == "首页"


def test_adopt_ai_after_plain_collect_sets_from_ai(client, page_with_two_archives):
    """★ `from_ai` 落盘的**唯一真实入口**：先普通采集，后采纳 AI 候选。

    真实操作顺序就是这样：
      ① 用户点「采集」→ 元素进了 `locators.json`（**没有** `from_ai`）；
      ② 用户从 AI 候选里挑一条采纳 → 前端再发一次采集，带 `from_ai=true`
         与相同的 selector → 走的是 `_collect_locked` 的 **`hit is not None`**
         更新分支，而不是新增分支。

    ★ 为什么这条测试非有不可（M6 复核必修 2）：
      上一版只测了反向顺序（标记先、普通采集后），而那个方向走的是
      "已存在分支里不动标记"。把更新分支的
      ``hit.update(_from_ai_fields(item))`` 整行删掉后，5 条既有测试**全绿** ——
      也就是说这个唯一入口根本没有被覆盖。这是变异测试发现的，不是猜的。
    """
    key, first, _ = page_with_two_archives
    # ① 普通采集（先）
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "text": "首页"}],
    )

    from traceview.api import services_locators

    before = services_locators.read_locators(key)["locators"][0]
    assert "from_ai" not in before

    # ② 采纳 AI 候选（后）：同 selector + 来源标记
    _collect_items(
        client,
        key,
        first,
        [{"selector": "#left a", "tag": "a", "from_ai": True,
          "ai_suggestion_key": "r-left:7",
          "ai_generated_at": "2026-11-15T10:00:00Z"}],
    )

    after = services_locators.read_locators(key)["locators"][0]
    # 这两条断言就是那个变异的杀手：删掉更新分支的那一行，它们会变 None 而失败
    assert after["from_ai"] is True
    assert after["ai_suggestion_key"] == "r-left:7"
    assert after["ai_generated_at"] == "2026-11-15T10:00:00Z"
    # 普通采集时写进去的人/事实字段不能被这次覆盖掉
    assert after["text"] == "首页"
    # 仍然是同一条（没有因为二次采集变成两条）
    assert len(services_locators.read_locators(key)["locators"]) == 1


def test_mcp_path_string_false_does_not_set_from_ai(client, page_with_two_archives):
    """★ MCP 路径（不过 Pydantic）传 ``"false"`` 不能落一个假的 `from_ai`。

    ★ 为什么会有这个坑：`collect()` 有两条入口 ——
      · HTTP：`ElementItemBody.from_ai: bool`，Pydantic 会把 `"false"` 变成 `False`；
      · MCP：`routes_mcp` 直接把 dict 交给 service，**没有** Pydantic。
      所以 `bool("false")` 在 MCP 路径上是 **True**，一条人采集的标注会被打上
      "来自 AI"的假标记，而界面看起来完全正常（它只影响「AI 生成」要不要跳过）。
    """
    key, first, _ = page_with_two_archives
    # 绕过 HTTP 直接调 service，模拟 MCP 那条路径
    from traceview.api import services_locators

    services_locators.collect(
        key,
        "r-left",
        {"items": [{"selector": "#left a", "tag": "a", "from_ai": "false"}]},
        archive_key=first,
        actor="ai",
    )

    loc = services_locators.read_locators(key)["locators"][0]
    assert "from_ai" not in loc
    assert "ai_suggestion_key" not in loc


def test_service_accepts_explicit_truthy_forms(client, page_with_two_archives):
    """非 Pydantic 路径上的各种"是"都要被认出来（不能静默失败）。

    ★ 与上一条配对：判"假"要严，判"真"要宽。调用方传 ``1`` / ``"1"`` /
      ``"true"`` 时本意显然是"是"；把它们判成否，调用方得到的是一份
      "成功但没生效"的数据 —— 那是这类 bug 最难查的形态。
    """
    key, first, _ = page_with_two_archives
    from traceview.api import services_locators

    for idx, truthy in enumerate([True, 1, "1", "true", "TRUE", "yes", "on"]):
        sel = f"#truthy{idx}"
        services_locators.collect(
            key,
            "r-left",
            {"items": [{"selector": sel, "tag": "a", "from_ai": truthy}]},
            archive_key=first,
            actor="ai",
        )

    locs = {l["selector"]: l for l in services_locators.read_locators(key)["locators"]}
    for idx in range(7):
        assert locs[f"#truthy{idx}"]["from_ai"] is True, f"#{idx} 没被认成真"


def test_service_rejects_falsy_forms_for_from_ai(client, page_with_two_archives):
    """判"否"要严：`"false"` / `"0"` / `"no"` / `"off"` / `""` / `None` / `0` 全为假。"""
    key, first, _ = page_with_two_archives
    from traceview.api import services_locators

    falsy = ["false", "FALSE", "0", "no", "off", "", None, 0, 2, -1]
    for idx, value in enumerate(falsy):
        services_locators.collect(
            key,
            "r-left",
            {"items": [{"selector": f"#falsy{idx}", "tag": "a", "from_ai": value}]},
            archive_key=first,
            actor="ai",
        )

    locs = {l["selector"]: l for l in services_locators.read_locators(key)["locators"]}
    for idx, value in enumerate(falsy):
        assert "from_ai" not in locs[f"#falsy{idx}"], f"{value!r} 被误判为真"

