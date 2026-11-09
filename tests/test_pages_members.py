"""回归：迁移必须保住成员的框。

我第一版迁移把成员的 `box` 丢了（判断"成员框每个快照不同，不存"），
结果真实数据里 `r-mw8lhdgg` 的两个成员 `range` 成了 null —— 而那是有真值的
（260×23 / 144×885），且**没有第二处来源**（只能重渲染再量一次，那是另一个数）。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_pages, services_regions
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


def _write_legacy(archive_key: str, regions: list[dict]) -> None:
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_legacy_regions(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "regions_version": "regions/1",
                "revision": 1,
                "saved_at": "2026-01-02T00:00:00Z",
                "source": "manual",
                "viewport": {"w": 1000, "h": 800},
                "regions": regions,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_migration_keeps_member_boxes(data_root):
    _write_legacy(
        "aaaa1111",
        [
            {
                "id": "r-rail",
                "name": "右侧栏",
                "kind": "right_rail",
                "signature": "div#rail|right_rail|g2:abc",
                "sel": "div#rail",
                "box": {"x": 800, "y": 0, "w": 200, "h": 800},
                "members": [
                    {"sel": "div#rail > div:nth-of-type(1)", "tag": "div",
                     "box": {"x": 800, "y": 0, "w": 200, "h": 23}},
                    {"sel": "div#rail > div:nth-of-type(2)", "tag": "div",
                     "box": {"x": 830, "y": 23, "w": 144, "h": 700}},
                ],
            }
        ],
    )

    report = services_pages.migrate([_manifest("aaaa1111")], dry_run=False)
    page_key = report["pages"][0]["page_key"]

    region = services_regions.read_regions(page_key)["regions"][0]
    members = region["members"]
    assert len(members) == 2
    boxes = members[0]["boxes"]["aaaa1111"]
    assert (boxes["x"], boxes["y"], boxes["w"], boxes["h"]) == (800, 0, 200, 23)
    assert boxes["observed_at"]  # 来自旧 regions.json 的 saved_at
    boxes2 = members[1]["boxes"]["aaaa1111"]
    assert (boxes2["w"], boxes2["h"]) == (144, 700)


def test_regions_view_exposes_member_range_per_archive(data_root):
    _write_legacy(
        "aaaa1111",
        [
            {
                "id": "r-rail", "name": "右侧栏", "kind": "right_rail",
                "signature": "s1", "sel": "div#rail",
                "box": {"x": 800, "y": 0, "w": 200, "h": 800},
                "members": [
                    {"sel": "div#rail > div:nth-of-type(1)", "tag": "div",
                     "box": {"x": 800, "y": 0, "w": 200, "h": 23}},
                ],
            }
        ],
    )
    report = services_pages.migrate([_manifest("aaaa1111")], dry_run=False)
    page_key = report["pages"][0]["page_key"]

    view = services_pages.regions_view(page_key, "aaaa1111")
    assert view[0]["members"][0]["range"]["h"] == 23
    assert view[0]["members_range_available"] is True

    # 另一份没标注过的归档：成员范围未知，但**不拿区域框冒充**
    other = services_pages.regions_view(page_key, "zzzz9999")
    assert other[0]["members"][0]["range"] is None
    assert other[0]["members_range_available"] is False


def test_brief_range_drops_internal_fields(data_root):
    full = {
        "x": 1, "y": 2, "w": 3, "h": 4,
        "viewport": {"w": 1000, "h": 800},
        "scroll": {"x": 0, "y": 0},
        "observed_at": "2026-01-01T00:00:00Z",
    }
    assert services_pages.brief_range(full) == {"x": 1, "y": 2, "w": 3, "h": 4}
    assert services_pages.brief_range(None) is None
