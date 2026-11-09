"""跨快照块级 diff：只按 signature 配对，不猜；改造不了的地方明说。

★ 这一批测试的重点不是"能算出差值"，而是**边界**：

1. 低于阈值不算变化（像素抖动不是变化）。把阈值调成 0 就能过 → 测不出东西，
   所以这里用"差 7px 不动 / 差 8px 算动"卡住它。
2. 只在一侧有几何 → ``one_side``，**不是** "新增块 / 删除块"。
   块是页面级的，它一直都在；把"这一屏没标框"叫成"新增"，等于编了一个不存在的历史。
3. ``limits`` 必须存在：这份 diff 做不了元素级对比，不说就是让人误以为做了。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_diff


@pytest.fixture()
def page_db(tmp_path, monkeypatch):
    """一个页面 + 两份归档 manifest（不复制 HTML/资源）。

    ★ 必须真的建归档目录：``compare`` 会校验两份归档**属于这个页面**，
      不建就会走到 404。那条校验本身是重要的（否则可以拿 A 页的快照去跟 B 页
      比，得出一个完全没意义的 diff），所以不能为了省事把它绕开。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview.settings import reset_settings

    reset_settings()
    from traceview.api import services_pages, services_regions
    from traceview.store import layout

    pk = services_pages.page_key_for("h.test", "/p/:id")
    services_pages.ensure_meta(pk, "h.test", "/p/:id")

    for archive_key, created in ((LEFT, "2026-01-01T00:00:00Z"),
                                 (RIGHT, "2026-02-01T00:00:00Z")):
        layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
        layout.archive_manifest(archive_key).write_text(
            json.dumps({
                "archive_key": archive_key,
                "label": archive_key,
                "host": "h.test",
                "path_pattern": "/p/:id",
                "created_at": created,
                "viewport_w": 2048,
                "viewport_h": 1031,
                "source_phase": "after",
                "source_seq": 1,
            }),
            encoding="utf-8",
        )

    def write(regions: list[dict]) -> None:
        services_regions._write_json(  # noqa: SLF001
            layout.page_regions(pk),
            {
                "page_key": pk,
                "regions_version": "regions/2",
                "revision": 1,
                "saved_at": "2026-01-01T00:00:00Z",
                "source": "manual",
                "regions": regions,
            },
        )

    try:
        yield pk, write
    finally:
        reset_settings()


def _region(rid: str, sig: str, boxes: dict, name: str = "", kind: str = "block") -> dict:
    return {
        "id": rid,
        "name": name or rid,
        "kind": kind,
        "signature": sig,
        "sel": sig.split("|")[0],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "boxes": boxes,
    }


def _box(x: int, y: int, w: int, h: int) -> dict:
    return {"x": x, "y": y, "w": w, "h": h,
            "viewport": {"w": 2048, "h": 1031},
            "scroll": {"x": 0, "y": 0},
            "observed_at": "2026-01-01T00:00:00Z"}


LEFT = "aaaa1111aaaa1111"
RIGHT = "bbbb2222bbbb2222"


# ---------------------------------------------------------------------------
# 阈值
# ---------------------------------------------------------------------------


def test_move_just_under_threshold_is_same(page_db):
    pk, write = page_db
    write([
        _region("r1", "#a|block", {
            LEFT: _box(0, 0, 100, 100),
            RIGHT: _box(0, services_diff.MOVE_THRESHOLD - 1, 100, 100),
        }),
    ])
    out = services_diff.compare(pk, LEFT, RIGHT)
    assert out["blocks"][0]["status"] == "same"
    # 差值本身照样给出（"没到阈值"和"没有差"是两件事）
    assert out["blocks"][0]["delta"]["dy"] == services_diff.MOVE_THRESHOLD - 1


def test_move_at_threshold_counts(page_db):
    pk, write = page_db
    write([
        _region("r1", "#a|block", {
            LEFT: _box(0, 0, 100, 100),
            RIGHT: _box(0, services_diff.MOVE_THRESHOLD, 100, 100),
        }),
    ])
    out = services_diff.compare(pk, LEFT, RIGHT)
    assert out["blocks"][0]["status"] == "moved"
    assert out["summary"]["changed"] == 1


def test_resize_and_move_are_distinguished(page_db):
    """撑高一行和挪个位置是两件事，状态要分开 —— 合成一个 "changed" 就没信息了。"""
    pk, write = page_db
    write([
        _region("r1", "#a|block", {
            LEFT: _box(0, 0, 100, 100),
            RIGHT: _box(0, 0, 100, 100 + services_diff.SIZE_THRESHOLD),
        }),
        _region("r2", "#b|block", {
            LEFT: _box(0, 0, 100, 100),
            RIGHT: _box(services_diff.MOVE_THRESHOLD, 0, 100, 100),
        }),
        _region("r3", "#c|block", {
            LEFT: _box(0, 0, 100, 100),
            RIGHT: _box(services_diff.MOVE_THRESHOLD, 0, 100, 100 + services_diff.SIZE_THRESHOLD),
        }),
    ])
    by_id = {b["id"]: b["status"] for b in services_diff.compare(pk, LEFT, RIGHT)["blocks"]}
    assert by_id["r1"] == "resized"
    assert by_id["r2"] == "moved"
    assert by_id["r3"] == "moved+resized"


# ---------------------------------------------------------------------------
# 一侧没有几何
# ---------------------------------------------------------------------------


def test_one_side_is_not_reported_as_added_or_removed(page_db):
    """块只在右侧有框 → ``one_side``，**不是** "新增"。

    块是页面级的：它在两份快照里都存在（同一个 id / signature / name）。
    把"这一屏没标框"叫成"新增一块"，等于编了一个不存在的历史 ——
    而读的人没法从响应里看出来那是编的。
    """
    pk, write = page_db
    write([_region("r1", "#a|block", {RIGHT: _box(0, 0, 100, 100)})])
    out = services_diff.compare(pk, LEFT, RIGHT)
    block = out["blocks"][0]
    assert block["status"] == "one_side"
    assert block["left"] is None
    assert block["right"]["w"] == 100
    # delta 必须是 None 而不是 0：0 会被读成"没变"
    assert block["delta"] is None
    # 只有一侧有几何 → 只给那一侧的截图地址
    assert "left_shot" not in block
    assert "right_shot" in block
    assert "added" not in block and "removed" not in block


def test_no_geometry_on_either_side_is_its_own_state(page_db):
    pk, write = page_db
    write([_region("r1", "#a|block", {})])
    out = services_diff.compare(pk, LEFT, RIGHT)
    assert out["blocks"][0]["status"] == "no_geometry"


def test_delta_is_none_when_either_side_missing(page_db):
    assert services_diff._delta(None, {"x": 0, "y": 0, "w": 1, "h": 1}) is None
    assert services_diff._delta({"x": 0, "y": 0, "w": 1, "h": 1}, None) is None
    assert services_diff._delta(None, None) is None


# ---------------------------------------------------------------------------
# 方向
# ---------------------------------------------------------------------------


def test_delta_sign_follows_left_to_right(page_db):
    """``delta = right - left``。方向错了会得出**相反**的结论，而且不会报错。"""
    pk, write = page_db
    write([_region("r1", "#a|block", {
        LEFT: _box(100, 100, 50, 50),
        RIGHT: _box(120, 90, 50, 50),
    })])
    d = services_diff.compare(pk, LEFT, RIGHT)["blocks"][0]["delta"]
    assert d == {"dx": 20, "dy": -10, "dw": 0, "dh": 0}


def test_same_archive_is_rejected(page_db):
    pk, write = page_db
    write([])
    with pytest.raises(Exception) as err:
        services_diff.compare(pk, LEFT, LEFT)
    assert "same_archive" in str(getattr(err.value, "detail", ""))


def test_foreign_archive_is_rejected(page_db):
    pk, write = page_db
    write([])
    with pytest.raises(Exception) as err:
        services_diff.compare(pk, LEFT, "cccc3333cccc3333")
    assert "archive_not_in_page" in str(getattr(err.value, "detail", ""))


# ---------------------------------------------------------------------------
# 诚实性
# ---------------------------------------------------------------------------


def test_limits_are_reported(page_db):
    """做不了的事必须逐条写出来。

    ★ 没有 ``limits`` 的话，调用方会自己去解释"为什么元素数没变"，
      而它猜出来的答案一定是错的（这里根本没算元素）。
    """
    pk, write = page_db
    write([_region("r1", "#a|block", {LEFT: _box(0, 0, 10, 10),
                                      RIGHT: _box(0, 0, 10, 10)})])
    out = services_diff.compare(pk, LEFT, RIGHT)
    limits = "\n".join(out["limits"])
    assert "元素" in limits
    assert "像素" in limits
    assert "signature" in limits


def test_changed_blocks_sort_first(page_db):
    """这份响应的用途是"先看哪里不一样"，没变的排最后。"""
    pk, write = page_db
    write([
        _region("same", "#same|block", {LEFT: _box(0, 0, 10, 10),
                                        RIGHT: _box(0, 0, 10, 10)}),
        _region("moved", "#moved|block", {LEFT: _box(0, 0, 10, 10),
                                          RIGHT: _box(40, 40, 10, 10)}),
    ])
    order = [b["id"] for b in services_diff.compare(pk, LEFT, RIGHT)["blocks"]]
    assert order.index("moved") < order.index("same")


def test_observed_at_alone_does_not_count_as_change(page_db):
    """重新保存一次（observed_at 变了、框没变）不该显示"这块变了"。"""
    pk, write = page_db
    left = _box(0, 0, 100, 100)
    right = dict(_box(0, 0, 100, 100), observed_at="2027-12-31T23:59:59Z")
    write([_region("r1", "#a|block", {LEFT: left, RIGHT: right})])
    assert services_diff.compare(pk, LEFT, RIGHT)["blocks"][0]["status"] == "same"
