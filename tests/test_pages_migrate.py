"""迁移：``regions/1`` + ``locators/1``（归档级）→ ``regions/2`` + ``locators/2``（URL 级）。

为什么这些断言值得写
====================

迁移是**一次性不可逆**的动作（虽然有 ``.bak``）。它最容易出错的不是"搬不动"，
而是搬得**看起来成功、实际少了东西**：同一 URL 的两份快照没合并、第二份的框
盖掉第一份、旧文件被改写导致回滚不了。所以这里逐条盯住：

1. 同 signature 的两块合成一块，几何各记一份（不是两块、也不是一个框）；
2. 二次运行幂等（不会因为"已经迁过"再搬一遍或把 id 换掉）；
3. 旧文件**一个字节都没动**，且 ``.bak`` 存在；
4. ``dry_run`` 真的不写盘。
"""
from __future__ import annotations

import hashlib
import json

import pytest

from traceview.api import services_locators, services_pages, services_regions
from traceview.store import layout


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    yield tmp_path / "data"
    settings.reset_settings()


HOST = "console.example.com"
PATTERN = "/v/list/:id"


def _manifest(archive_key: str) -> dict:
    return {
        "archive_key": archive_key,
        "host": HOST,
        "path_pattern": PATTERN,
        "viewport_w": 1000,
        "viewport_h": 800,
        "created_at": "2026-01-01T00:00:00Z",
    }


def _write_legacy(archive_key: str, regions: list[dict], locators: list[dict]) -> None:
    """造一份 ``regions/1`` + ``locators/1``（旧版归档级格式）。"""
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_legacy_regions(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "regions_version": "regions/1",
                "revision": 3,
                "saved_at": "2026-01-02T00:00:00Z",
                "source": "manual",
                "viewport": {"w": 1000, "h": 800},
                "regions": regions,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    layout.archive_legacy_locators(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "locators_version": "locators/1",
                "saved_at": "2026-01-02T00:00:00Z",
                "locators": locators,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _legacy_pair() -> list[dict]:
    """两份同 URL 归档：同 signature 的块，框不同；各自带标注。"""
    _write_legacy(
        "aaaa1111",
        [
            {"id": "r-old-a", "name": "左侧导航栏", "kind": "left_rail",
             "signature": "#left|left_rail", "sel": "#left",
             "box": {"x": 0, "y": 0, "w": 200, "h": 800}},
            {"id": "r-old-b", "name": "列表", "kind": "block",
             "signature": "#list|block", "sel": "#list",
             "box": {"x": 200, "y": 0, "w": 800, "h": 800}},
        ],
        [
            {"id": "l-old-1", "selector": "#nav-item-1", "region_id": "r-old-a",
             "signature": "#left|left_rail", "tag": "a", "text": "首页",
             "name": "首页入口", "desc": "", "note": "", "enabled": True,
             "local_box": {"x": 4, "y": 10, "w": 100, "h": 20},
             "page_box": {"x": 4, "y": 10, "w": 100, "h": 20},
             "created_at": "2026-01-02T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z"},
        ],
    )
    _write_legacy(
        "bbbb2222",
        [
            # 同 signature、同 kind，但框变宽了（第二份快照里导航变宽）
            {"id": "r-old-c", "name": "左侧导航栏", "kind": "left_rail",
             "signature": "#left|left_rail", "sel": "#left",
             "box": {"x": 0, "y": 0, "w": 240, "h": 800}},
        ],
        [
            {"id": "l-old-2", "selector": "#nav-item-1", "region_id": "r-old-c",
             "signature": "#left|left_rail", "tag": "a", "text": "首页",
             "name": "", "desc": "", "note": "", "enabled": True,
             "local_box": {"x": 4, "y": 10, "w": 120, "h": 20},
             "page_box": {"x": 4, "y": 10, "w": 120, "h": 20},
             "created_at": "2026-01-03T00:00:00Z", "updated_at": "2026-01-03T00:00:00Z"},
        ],
    )
    return [_manifest("aaaa1111"), _manifest("bbbb2222")]


# ---------------------------------------------------------------------------
# 干跑
# ---------------------------------------------------------------------------


def test_dry_run_writes_nothing_and_still_reports(data_root):
    manifests = _legacy_pair()
    before = _sha(layout.archive_legacy_regions("aaaa1111"))

    report = services_pages.migrate(manifests, dry_run=True)

    assert report["archives_with_legacy"] == 2
    assert report["page_count"] == 1
    assert report["regions_migrated"] == 3      # 3 块（其中 2 块同签名）
    assert report["locators_migrated"] == 2
    assert not layout.page_regions(report["pages"][0]["page_key"]).is_file()
    assert _sha(layout.archive_legacy_regions("aaaa1111")) == before


# ---------------------------------------------------------------------------
# 真迁移
# ---------------------------------------------------------------------------


def test_migrate_merges_same_signature_and_keeps_both_boxes(data_root):
    manifests = _legacy_pair()
    report = services_pages.migrate(manifests, dry_run=False)
    page_key = report["pages"][0]["page_key"]

    regions = services_regions.read_regions(page_key)["regions"]
    # 同 signature 合并 → 2 块（左栏 + 列表），不是 3 块
    assert len(regions) == 2
    left = next(r for r in regions if r["signature"] == "#left|left_rail")
    # 几何各记一份，互不覆盖
    assert set(left["boxes"]) == {"aaaa1111", "bbbb2222"}
    assert left["boxes"]["aaaa1111"]["w"] == 200
    assert left["boxes"]["bbbb2222"]["w"] == 240
    # 名字来自第一份（后一份同名，不算冲突）
    assert left["name"] == "左侧导航栏"
    assert report["name_conflicts"] == []


def test_migrate_merges_locators_by_selector_and_keeps_human_name(data_root):
    manifests = _legacy_pair()
    report = services_pages.migrate(manifests, dry_run=False)
    page_key = report["pages"][0]["page_key"]

    locators = services_locators.read_locators(page_key)["locators"]
    # 同一个 #nav-item-1 → 只留一条
    assert len(locators) == 1
    loc = locators[0]
    assert loc["name"] == "首页入口"       # 人填的名字保住（第二份为空，不覆盖）
    assert loc["region_id"]                 # 归属到合并后的块（不是旧 id）
    region = services_regions.read_regions(page_key)["regions"]
    assert loc["region_id"] in {r["id"] for r in region}
    assert loc["observed_in"] == "aaaa1111"  # 首个见到的快照
    assert loc["actor"] == "migrate"


def test_migrate_is_idempotent(data_root):
    manifests = _legacy_pair()
    first = services_pages.migrate(manifests, dry_run=False)
    page_key = first["pages"][0]["page_key"]
    regions_before = services_regions.read_regions(page_key)
    locators_before = services_locators.read_locators(page_key)

    services_pages.migrate(manifests, dry_run=False)

    regions_after = services_regions.read_regions(page_key)
    locators_after = services_locators.read_locators(page_key)
    # 块数与 id 不变、几何不重复
    assert len(regions_after["regions"]) == len(regions_before["regions"])
    assert [r["id"] for r in regions_after["regions"]] == [
        r["id"] for r in regions_before["regions"]
    ]
    assert len(locators_after["locators"]) == len(locators_before["locators"])
    for left, right in zip(regions_before["regions"], regions_after["regions"]):
        assert set(left["boxes"]) == set(right["boxes"])


def test_legacy_files_are_untouched_and_backed_up(data_root):
    manifests = _legacy_pair()
    reg_path = layout.archive_legacy_regions("aaaa1111")
    loc_path = layout.archive_legacy_locators("aaaa1111")
    reg_before, loc_before = _sha(reg_path), _sha(loc_path)

    made = services_pages.backup_legacy(manifests)
    services_pages.migrate(manifests, dry_run=False)

    assert _sha(reg_path) == reg_before      # 旧文件一个字节都没动
    assert _sha(loc_path) == loc_before
    assert any(name.endswith("regions.json.bak") for name in made)
    assert any(name.endswith("locators.json.bak") for name in made)
    assert reg_path.with_name("regions.json.bak").is_file()


def test_backup_does_not_overwrite_existing_bak(data_root):
    """再跑一次迁移时，``.bak`` 必须还是**最初那一份**。"""
    manifests = _legacy_pair()
    services_pages.backup_legacy(manifests)
    bak = layout.archive_legacy_regions("aaaa1111").with_name("regions.json.bak")
    original = bak.read_bytes()

    # 模拟"迁移后旧文件被改过"（正常不会，但这正是 .bak 的意义）
    layout.archive_legacy_regions("aaaa1111").write_text('{"changed": true}', encoding="utf-8")
    services_pages.backup_legacy(manifests)

    assert bak.read_bytes() == original


def test_name_conflict_is_reported_not_guessed(data_root):
    """同签名不同名字 → 列出来，不猜哪个对。"""
    _write_legacy(
        "aaaa1111",
        [{"id": "r1", "name": "左栏", "kind": "left_rail",
          "signature": "#left|left_rail", "sel": "#left",
          "box": {"x": 0, "y": 0, "w": 200, "h": 800}}],
        [],
    )
    _write_legacy(
        "bbbb2222",
        [{"id": "r2", "name": "导航栏", "kind": "left_rail",
          "signature": "#left|left_rail", "sel": "#left",
          "box": {"x": 0, "y": 0, "w": 220, "h": 800}}],
        [],
    )
    report = services_pages.migrate([_manifest("aaaa1111"), _manifest("bbbb2222")], dry_run=True)
    assert len(report["name_conflicts"]) == 1
    conflict = report["name_conflicts"][0]
    assert conflict["signature"] == "#left|left_rail"
    assert {conflict["kept"], conflict["also_seen"]} == {"左栏", "导航栏"}


def test_archive_without_legacy_is_skipped(data_root):
    layout.archive_dir("cccc3333").mkdir(parents=True, exist_ok=True)
    report = services_pages.migrate([_manifest("cccc3333")], dry_run=True)
    assert report["archives_with_legacy"] == 0
    assert report["page_count"] == 0


def test_two_different_urls_stay_separate(data_root):
    """不同 URL 不能被合并到同一页 —— page_key 必须真的区分。"""
    _write_legacy(
        "aaaa1111",
        [{"id": "r1", "name": "A", "kind": "block", "signature": "s-a", "sel": "#a",
          "box": {"x": 0, "y": 0, "w": 10, "h": 10}}],
        [],
    )
    other = _manifest("dddd4444") | {"path_pattern": "/v/other/:id"}
    _write_legacy(
        "dddd4444",
        [{"id": "r2", "name": "B", "kind": "block", "signature": "s-b", "sel": "#b",
          "box": {"x": 0, "y": 0, "w": 10, "h": 10}}],
        [],
    )
    report = services_pages.migrate(
        [_manifest("aaaa1111"), other], dry_run=False
    )
    assert report["page_count"] == 2
    keys = {entry["page_key"] for entry in report["pages"]}
    assert len(keys) == 2


def test_migrate_leaves_correct_counts_in_page_json(data_root):
    """迁移后 ``page.json`` 的计数必须是真的。

    ★ 这条是回归测试：最初 ``_write_migrated`` 先 ``refresh_counts()`` 再拿
      一个**过期的 meta 副本**去写 ``last_migrated_at``，把刚算好的计数覆盖回 0。
      表现是树上一片 ``regions=0`` 而 ``boxes=5`` —— 一个会说谎的指标。
    """
    manifests = _legacy_pair()
    report = services_pages.migrate(manifests, dry_run=False)
    page_key = report["pages"][0]["page_key"]

    meta = services_pages.read_meta(page_key)
    assert meta["region_count"] == 2      # 合并后 2 块
    assert meta["locator_count"] == 1     # 同一 selector 合并后 1 条
    assert meta.get("last_migrated_at")
