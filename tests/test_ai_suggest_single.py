"""层级③ 单元素分析：落盘分区必须与整块分开。

真实风险：后端 ``_persist`` 的分区键是 ``f"{archive_key}:{region_id}"``，
而 ``write_partition`` 是「读整份 → 赋一个键 → **整份覆盖**」。
单元素分析（v3 §12.4「单元素可重复生成」）如果与整块同键，
它那条**只有 1 个元素**的分区会把整块刚生成的 N 条整份盖掉 ——
用户点了一条的「AI 识别」，另外 N-1 条全没了，而且没有任何报错。

修法：``store_suffix`` 让分区键变成 ``archive_key:region_id@one``，
两个分区并存，聚合视图能看到全部。
"""
from __future__ import annotations

import pytest

from traceview.api import services_ai_suggest as S
from traceview.api import services_ai_suggest_store as ST
from traceview.api.locks import reset_locks


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    """与 ``test_ai_suggest_store.py`` 同一份夹具（数据根隔离 + 锁复位）。

    ★ 必须重置 ``settings`` 缓存：``TRACE_DATA_ROOT`` 改了但 settings 可能是
      上一次的值，那样测试会写到真实数据根里去。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    reset_locks()
    yield tmp_path / "data"
    settings.reset_settings()
    reset_locks()


@pytest.fixture()
def page_key() -> str:
    return "p0123456789abcdef"


def test_partition_key_suffix_keeps_batch_key_intact():
    """不加 suffix 时键形状一个字都不能变（整块分析的兼容性）。"""
    assert S.partition_key("arch1", "r-left") == "arch1:r-left"


def test_partition_key_with_suffix_is_distinct():
    """加 suffix 后必须与整块不同 —— 否则覆盖就会发生。"""
    batch = S.partition_key("arch1", "r-left")
    single = S.partition_key("arch1", "r-left", suffix="one")
    assert batch != single
    assert single == "arch1:r-left@one"
    assert single.startswith(batch), "后缀必须是追加，不能改写原键"


def test_single_partition_does_not_clobber_batch(data_root, page_key):
    """★ 核心回归：先写整块 3 条，再写单条 1 条，两条分区都要在。

    改造前（没有 suffix）：第二次写会把第一次的 3 条整份覆盖成 1 条。
    """
    arch = "arch-single"
    batch_key = S.partition_key(arch, "r-left")
    single_key = S.partition_key(arch, "r-left", suffix="one")

    ST.write_partition(page_key, batch_key, {
        "items": [
            {"key": "r-left:0", "identity_sel": "#a", "selector": "#a"},
            {"key": "r-left:1", "identity_sel": "#b", "selector": "#b"},
            {"key": "r-left:2", "identity_sel": "#c", "selector": "#c"},
        ],
        "unverified_items": [], "rejected": [], "gave_up": [], "unverified": [],
        "written": 3, "requested": 3, "region_id": "r-left",
    })
    ST.write_partition(page_key, single_key, {
        "items": [
            {"key": "r-left:single", "identity_sel": "#a", "selector": "#a2"},
        ],
        "unverified_items": [], "rejected": [], "gave_up": [], "unverified": [],
        "written": 1, "requested": 1, "region_id": "r-left",
    })

    # 两个分区各自完整
    assert len((ST.read_partition(page_key, batch_key) or {}).get("items") or []) == 3
    assert len((ST.read_partition(page_key, single_key) or {}).get("items") or []) == 1

    # 聚合视图含全部 4 条（key 不同，不会被去重吃掉）
    merged = ST.merged_partition(page_key, arch) or {}
    keys = sorted(str(i.get("key")) for i in (merged.get("items") or []))
    assert keys == ["r-left:0", "r-left:1", "r-left:2", "r-left:single"], keys


def test_store_suffix_does_not_leak_into_region_id():
    """``region_id`` 必须原样 —— 它要拿去做 ``read_region`` 严格匹配。

    ⚠️ 曾经想把后缀拼进 ``region_id``（``r-left@one``），但那会让
       ``read_region`` 找不到块、直接 404。后缀只能进**存储键**。
    """
    region_id = "r-left"
    key = S.partition_key("arch1", region_id, suffix="one")
    assert key.endswith("@one")
    # key 里的块 id 部分仍是原值（只是外层包了 archive 前缀与后缀）
    assert f":{region_id}@" in key
