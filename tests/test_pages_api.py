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

    # 最新那份没有几何 → box 为 null 且给原因，不补框
    for region in body["regions"]:
        assert region["box"] is None
        assert region["why"] == "not_annotated_in_archive"
        assert first in region["archives"]


def test_page_detail_with_archive_key_gives_box_and_shot(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    body = client.get(f"/api/pages/{key}", params={"archive_key": first}).json()

    left = next(r for r in body["regions"] if r["id"] == "r-left")
    assert left["box"] == {"x": 0, "y": 0, "w": 200, "h": 800}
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
# 元素：名称 + 范围，**不给 selector**
# ---------------------------------------------------------------------------


def test_elements_carry_name_and_box_but_never_selector(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    r = client.post(
        f"/api/pages/{key}/regions/r-left/elements",
        json={
            "archive_key": first,
            "items": [
                {"selector": "#left a", "tag": "a", "text": "首页",
                 "local_box": {"x": 4, "y": 10, "w": 100, "h": 20}},
            ],
        },
    )
    assert r.status_code == 200, r.text

    body = client.get(
        f"/api/pages/{key}/regions/r-left/elements", params={"archive_key": first}
    ).json()

    assert body["region"]["name"] == "左侧导航栏"
    assert body["region"]["box"] == {"x": 0, "y": 0, "w": 200, "h": 800}
    assert body["total"] == 1
    assert body["unnamed"] == 1          # 名字为空 → 计数，不拿 selector 冒充

    element = body["elements"][0]
    assert element["name"] == ""
    assert element["box"] == {"x": 4, "y": 10, "w": 100, "h": 20}
    assert "selector" not in element
    assert "selector" not in json.dumps(body)


def test_elements_from_other_snapshot_report_unknown_geometry(client, page_with_two_archives):
    key, first, second = page_with_two_archives
    client.post(
        f"/api/pages/{key}/regions/r-left/elements",
        json={
            "archive_key": first,
            "items": [{"selector": "#left a", "tag": "a",
                       "local_box": {"x": 4, "y": 10, "w": 100, "h": 20}}],
        },
    )
    body = client.get(
        f"/api/pages/{key}/regions/r-left/elements", params={"archive_key": second}
    ).json()
    element = body["elements"][0]
    assert element["why"] == "geometry_from_other_snapshot"
    assert element["observed_in"] == first
    assert "box" not in element          # 不把旧坐标当当前事实


def test_element_patch_and_delete(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    client.post(
        f"/api/pages/{key}/regions/r-left/elements",
        json={"archive_key": first, "items": [{"selector": "#left a", "tag": "a"}]},
    )
    loc_id = client.get(
        f"/api/pages/{key}/regions/r-left/elements", params={"archive_key": first}
    ).json()["elements"][0]["id"]

    patched = client.patch(
        f"/api/pages/{key}/elements/{loc_id}", json={"name": "首页入口"}
    )
    assert patched.status_code == 200
    assert patched.json()["locators"][0]["name"] == "首页入口"

    assert client.delete(f"/api/pages/{key}/elements/{loc_id}").status_code == 200
    left = client.get(
        f"/api/pages/{key}/regions/r-left/elements", params={"archive_key": first}
    ).json()
    assert left["total"] == 0


def test_elements_for_unknown_region_is_404(client, page_with_two_archives):
    key, _, _ = page_with_two_archives
    assert client.get(f"/api/pages/{key}/regions/r-nope/elements").status_code == 404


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

    # 标注还在，只是不再属于任何块
    remaining = client.get(f"/api/pages/{key}/regions/r-list/elements", params={"archive_key": first}).json()
    assert remaining["total"] == 0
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


def test_legacy_archive_endpoints_read_the_same_page_level_data(client, page_with_two_archives):
    """旧端点读到的就是页面级数据 —— 不存在两份事实。"""
    key, first, _ = page_with_two_archives
    legacy = client.get(f"/api/archives/{first}/regions").json()
    assert {r["id"] for r in legacy["regions"]} == {"r-left", "r-list"}
    left = next(r for r in legacy["regions"] if r["id"] == "r-left")
    assert left["box"] == {"x": 0, "y": 0, "w": 200, "h": 800}   # 扁平化回旧形状

    # 另一份归档：没有几何 → 旧契约无法表达，如实少列
    other = client.get(f"/api/archives/bbbb2222bbbb2222/regions").json()
    assert other["regions"] == []


def test_legacy_put_writes_page_level_and_shows_up_in_page_api(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    r = client.put(
        f"/api/archives/{first}/regions",
        json={
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r-left", "name": "改后的名字", "kind": "left_rail",
                 "sel": "#left", "box": {"x": 0, "y": 0, "w": 210, "h": 800}},
            ],
        },
    )
    assert r.status_code == 200, r.text

    page = client.get(f"/api/pages/{key}", params={"archive_key": first}).json()
    assert {r["id"] for r in page["regions"]} == {"r-left"}
    left = page["regions"][0]
    assert left["name"] == "改后的名字"
    assert left["box"]["w"] == 210


def test_legacy_locators_endpoint_reads_page_level(client, page_with_two_archives):
    key, first, _ = page_with_two_archives
    client.post(
        f"/api/archives/{first}/regions/r-left/collect",
        json={"items": [{"selector": "#left a", "tag": "a", "text": "首页"}]},
    )
    legacy = client.get(f"/api/archives/{first}/locators").json()
    assert len(legacy["locators"]) == 1
    assert legacy["archive_key"] == first
    assert legacy["locators"][0]["selector"] == "#left a"
