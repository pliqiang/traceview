"""``api/locks.py``：按 page_key 串行化「读 → 算 → 整份覆盖」。

这一组盯的是**并发会静默丢数据**的地方，不是"函数能不能跑通"：

- ``collect`` 是读整份 → 改 → 整份覆盖。没锁时两个线程都读到同一份旧数据，
  后写的整个盖掉先写的 —— 两次调用都返回 200，没有任何异常，只是少了一条标注。
- ``save_regions`` 持锁后会调 ``orphan_regions``，后者按约定也要取同一把锁。
  普通 ``threading.Lock`` 在这里**同线程自死锁**，而且没有异常、没有日志，
  只有请求超时 —— 所以锁必须是 ``RLock``。
- ``prune_archive`` 遍历所有页面目录，锁必须在循环内逐页取。

★ 单进程边界不在这里测：跨 worker 的正确解是换存储，不是加文件锁
（见 ``api/locks.py`` 模块头与 README 部署说明）。
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from traceview.api import services_locators, services_pages, services_regions
from traceview.api.locks import page_lock, reset_locks
from traceview.store import layout


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    reset_locks()
    yield tmp_path / "data"
    settings.reset_settings()
    reset_locks()


def _seed(page_key: str, *, region_id: str = "r1") -> None:
    """一页 + 一块 + 该块在某归档上的几何。"""
    layout.page_regions(page_key).parent.mkdir(parents=True, exist_ok=True)
    layout.page_regions(page_key).write_text(
        json.dumps(
            {
                "page_key": page_key,
                "regions_version": "regions/2",
                "revision": 1,
                "saved_at": "2026-01-01T00:00:00Z",
                "source": "manual",
                "regions": [
                    {
                        "id": region_id,
                        "name": "块",
                        "kind": "block",
                        "signature": "s1",
                        "sel": "#a",
                        "boxes": {
                            "aaaa1111": {"x": 0, "y": 0, "w": 100, "h": 100,
                                         "viewport": {"w": 1000, "h": 800}}
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 锁本身
# ---------------------------------------------------------------------------


def test_page_lock_is_one_lock_per_page_and_reentrant(data_root):
    """同一 page_key 恒为同一把锁；不同页面互不阻塞；同线程可重入。"""
    a = page_lock("p0000000000000001")
    b = page_lock("p0000000000000001")
    c = page_lock("p0000000000000002")
    assert a is b
    assert a is not c

    # 普通 Lock 会在这里自死锁；RLock 允许重入
    with a:
        with a:
            pass

    # 别名仍在（__all__ 与 docs/dom-regions.md 按这个名字引用）
    assert services_pages.page_lock("p0000000000000001") is a


def test_concurrent_collect_keeps_both_batches(data_root):
    """两批 collect 并发 → 两条都在，谁也没盖掉谁（P0-1 验收）。"""
    page_key = "p0000000000000003"
    _seed(page_key)

    def one(sel: str):
        return services_locators.collect(
            page_key,
            "r1",
            {"items": [{"selector": sel, "tag": "button", "text": sel}]},
            archive_key="aaaa1111",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(one, f"#btn-{i}") for i in range(2)]
        for f in futures:
            f.result(timeout=10)

    sels = {l["selector"] for l in services_locators.read_locators(page_key)["locators"]}
    assert sels == {"#btn-0", "#btn-1"}


def test_many_concurrent_collects_keep_every_one(data_root):
    """放大到 16 条：让"读到同一份旧数据"这个窗口更容易撞上。"""
    page_key = "p0000000000000004"
    _seed(page_key)

    def one(i: int):
        services_locators.collect(
            page_key,
            "r1",
            {"items": [{"selector": f"#b{i}", "tag": "span", "text": str(i)}]},
            archive_key="aaaa1111",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one, range(16)))

    locs = services_locators.read_locators(page_key)["locators"]
    assert len(locs) == 16
    assert {l["selector"] for l in locs} == {f"#b{i}" for i in range(16)}


# ---------------------------------------------------------------------------
# 嵌套链：save_regions → orphan_regions（RLock 的真正理由）
# ---------------------------------------------------------------------------


def test_save_regions_nested_orphan_regions_does_not_deadlock(data_root):
    """删块要连带把标注标成 orphaned —— 这段嵌套链持的是同一把锁。"""
    page_key = "p0000000000000005"
    _seed(page_key)
    services_locators.collect(
        page_key, "r1", {"items": [{"selector": "#x", "tag": "span", "text": "x"}]},
        archive_key="aaaa1111",
    )

    # 把 r1 换成 r2：save_regions 持锁 → orphan_regions 再取锁 → refresh_counts 再重入
    saved = services_regions.save_regions(
        page_key,
        {
            "archive_key": "aaaa1111",
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r2", "name": "B", "kind": "block", "sel": "#b",
                 "box": {"x": 0, "y": 0, "w": 10, "h": 10}}
            ],
        },
    )
    assert saved["removed_regions"] == ["r1"]
    assert saved["orphaned_elements"] == 1
    loc = services_locators.read_locators(page_key)["locators"][0]
    assert loc["orphaned"] is True


# ---------------------------------------------------------------------------
# prune_archive：锁在循环内逐页取
# ---------------------------------------------------------------------------


def test_prune_archive_clears_every_page(data_root):
    """遍历多页时每页都真的清了该归档的框（锁在循环内，不是外层一把）。"""
    for i in range(3):
        _seed(f"p{i:015d}")

    assert services_regions.prune_archive("aaaa1111") == 3
    for i in range(3):
        region = services_regions.read_regions(f"p{i:015d}")["regions"][0]
        assert "aaaa1111" not in (region.get("boxes") or {})
