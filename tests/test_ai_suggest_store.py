"""``api/services_ai_suggest_store.py``：AI 候选的独立存储层。

这一组盯的是**契约**，不是实现：

- 落盘文件是 ``ai_suggestions.json``，且**永远不碰** ``locators.json``
  —— 上一版就是 AI 候选和正式数据混在一起被推翻的，T3-8 守着这条线；
- ``revision`` 由服务端从当前文件递增，调用方传什么都不作数（否则并发
  写会拿旧值覆盖，静默丢更新）；
- 损坏文件抛 404 而**不是**被写侧当成"新文件"从 0 覆盖 —— 那会永久丢掉
  用户旧数据，同时让读侧对同一文件继续报 404；
- 并发写不丢更新：两个线程写不同归档两条都在，写同一归档是覆盖而不是
  产生半截结构。
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import HTTPException

from traceview.api import services_ai_suggest_store as store
from traceview.api.locks import reset_locks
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


def _part(*keys: str, **extra) -> dict:
    """一个最小可用分区：items 只带 ``key``，其余字段按需补。"""
    return {"items": [{"key": k} for k in keys], **extra}


# ---------------------------------------------------------------------------
# T3-1 路径
# ---------------------------------------------------------------------------


def test_page_suggestions_path(data_root):
    """路径是 ``pages/{page_key}/ai_suggestions.json``，且与 locators 不同文件。"""
    path = layout.page_suggestions("p56cbaf7efe9fccd")
    assert path == layout.page_dir("p56cbaf7efe9fccd") / "ai_suggestions.json"
    assert path.name == "ai_suggestions.json"
    # 同一个目录、不同文件 —— 这是"独立存储"的最小前提
    assert path.parent == layout.page_locators("p56cbaf7efe9fccd").parent
    assert path != layout.page_locators("p56cbaf7efe9fccd")


# ---------------------------------------------------------------------------
# T3-2 空骨架
# ---------------------------------------------------------------------------


def test_empty_suggestions_skeleton():
    """骨架字段完整：revision 从 0 起、分区为空、版本号写死。"""
    data = store.empty_suggestions("p1")
    assert data["page_key"] == "p1"
    assert data["suggestions_version"] == store.SUGGESTIONS_VERSION
    assert store.SUGGESTIONS_VERSION == "ai-suggestions/1"
    assert data["revision"] == 0
    assert data["by_archive"] == {}
    assert "saved_at" in data


# ---------------------------------------------------------------------------
# T3-3 读：不存在 / 损坏 / 正常
# ---------------------------------------------------------------------------


def test_read_missing_returns_skeleton_not_404(data_root):
    """没分析过 → 空骨架，**不是 404**（与 read_locators 同口径）。"""
    data = store.read_suggestions("p_none")
    assert data["revision"] == 0
    assert data["by_archive"] == {}
    assert data["page_key"] == "p_none"


def test_read_corrupt_json_raises_404(data_root):
    """非法 JSON → 404，且 detail 说清是哪一页。"""
    page_key = "p_broken1"
    path = layout.page_suggestions(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")

    with pytest.raises(HTTPException) as exc:
        store.read_suggestions(page_key)
    assert exc.value.status_code == 404
    assert page_key in exc.value.detail


def test_read_non_dict_json_raises_404(data_root):
    """合法 JSON 但不是对象（数组）→ 也是 404，不是静默当成空骨架。"""
    page_key = "p_broken2"
    path = layout.page_suggestions(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")

    with pytest.raises(HTTPException) as exc:
        store.read_suggestions(page_key)
    assert exc.value.status_code == 404


def test_read_illegal_bytes_raises_404_not_500(data_root):
    """非法 UTF-8 字节 → UnicodeDecodeError 必须被接住，404 而不是 500。"""
    page_key = "p_broken3"
    path = layout.page_suggestions(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"page_key": "\xff\xfe\x00"}')

    with pytest.raises(HTTPException) as exc:
        store.read_suggestions(page_key)
    assert exc.value.status_code == 404


def test_read_fills_missing_fields(data_root):
    """老/手写文件缺字段 → setdefault 补齐，不报错。"""
    page_key = "p_old"
    path = layout.page_suggestions(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"page_key": "p_old"}), encoding="utf-8")

    data = store.read_suggestions(page_key)
    assert data["revision"] == 0
    assert data["by_archive"] == {}
    assert data["suggestions_version"] == store.SUGGESTIONS_VERSION
    assert data["saved_at"] == ""


# ---------------------------------------------------------------------------
# T3-4 原子写 + revision 自增 + 损坏不覆盖
# ---------------------------------------------------------------------------


def test_revision_increments_from_file(data_root):
    """连续写三次 → revision 1 → 2 → 3，且从文件读回一致。"""
    page_key = "p_rev"
    assert store.write_partition(page_key, "a1", _part("e1"))["revision"] == 1
    assert store.write_partition(page_key, "a2", _part("e2"))["revision"] == 2
    assert store.write_partition(page_key, "a2", _part("e3"))["revision"] == 3
    assert store.read_suggestions(page_key)["revision"] == 3


def test_revision_ignores_caller_supplied_value(data_root):
    """调用方在分区里塞 revision 也不影响顶层计数（否则并发会丢更新）。"""
    page_key = "p_rev2"
    store.write_partition(page_key, "a1", {"revision": 99, "items": [{"key": "e1"}]})
    data = store.write_partition(page_key, "a2", {"revision": 99, "items": []})
    assert data["revision"] == 2
    assert store.read_suggestions(page_key)["revision"] == 2


def test_write_does_not_overwrite_corrupt_file(data_root):
    """★ 损坏文件不被静默覆盖：写入抛 404，磁盘上的坏内容原样保留。"""
    page_key = "p_keep"
    path = layout.page_suggestions(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    broken = "{ definitely broken"
    path.write_text(broken, encoding="utf-8")

    with pytest.raises(HTTPException) as exc:
        store.write_partition(page_key, "a1", _part("e1"))
    assert exc.value.status_code == 404
    # 原始内容还在 —— 没有被"空骨架 + revision=1"顶掉
    assert path.read_text(encoding="utf-8") == broken


def test_write_leaves_no_tmp_file(data_root):
    """写完不残留 ``.tmp``（残留会让下一次覆盖捡到半截文件）。"""
    page_key = "p_tmp"
    store.write_partition(page_key, "a1", _part("e1"))
    leftovers = list(layout.page_dir(page_key).glob("*.tmp"))
    assert leftovers == []


def test_write_failure_keeps_old_content_and_no_half_file(data_root, monkeypatch):
    """★ 原子性：tmp 只写了一半就失败 → 目标文件仍是**旧**内容，且无半截文件。

    在真实磁盘上 ``os.replace`` 是原子的，风险在它**之前**：tmp 写崩会留下
    一个残缺文件，若此时有人直接 replace 就会得到半截 JSON。这里让 tmp 的
    一次写只落一半再抛 OSError，确认目标文件与目录都没有被污染。
    """
    page_key = "p_atomic"
    first = store.write_partition(page_key, "a1", _part("e1"))
    before = layout.page_suggestions(page_key).read_text(encoding="utf-8")

    real_write_text = Path.write_text

    def half_write(self, text, *args, **kwargs):
        if self.name.endswith(".tmp"):
            real_write_text(self, str(text)[: len(text) // 2], *args, **kwargs)
            raise OSError("disk full (simulated)")
        return real_write_text(self, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", half_write)
    with pytest.raises(OSError):
        store.write_partition(page_key, "a2", _part("e2"))

    path = layout.page_suggestions(page_key)
    assert path.read_text(encoding="utf-8") == before
    assert list(layout.page_dir(page_key).glob("*.tmp")) == []
    # 旧内容仍可解析，且 revision 没有被"涨"过
    assert store.read_suggestions(page_key)["revision"] == first["revision"]
    assert list(store.read_suggestions(page_key)["by_archive"]) == ["a1"]


# ---------------------------------------------------------------------------
# T3-5 分区读写
# ---------------------------------------------------------------------------


def test_write_partition_isolates_archives(data_root):
    """写 A 归档不影响 B 归档。"""
    page_key = "p_iso"
    store.write_partition(page_key, "archA", _part("e1", "e2"))
    store.write_partition(page_key, "archB", _part("e9"))

    a = store.read_partition(page_key, "archA")
    b = store.read_partition(page_key, "archB")
    assert [i["key"] for i in a["items"]] == ["e1", "e2"]
    assert [i["key"] for i in b["items"]] == ["e9"]

    # 再改 A，B 必须一动不动
    store.write_partition(page_key, "archA", _part("e3"))
    assert [i["key"] for i in store.read_partition(page_key, "archA")["items"]] == ["e3"]
    assert [i["key"] for i in store.read_partition(page_key, "archB")["items"]] == ["e9"]


def test_write_partition_second_write_overwrites_not_appends(data_root):
    """同一归档二次写入是**覆盖**，不是追加。"""
    page_key = "p_over"
    store.write_partition(page_key, "archA", _part("e1", "e2", "e3"))
    store.write_partition(page_key, "archA", _part("e9"))
    keys = [i["key"] for i in store.read_partition(page_key, "archA")["items"]]
    assert keys == ["e9"]


def test_read_partition_missing_returns_none(data_root):
    assert store.read_partition("p_no", "archX") is None


def test_write_partition_rejects_bad_input(data_root):
    with pytest.raises(HTTPException):
        store.write_partition("p_bad", "", _part("e1"))
    with pytest.raises(HTTPException):
        store.write_partition("p_bad", "a1", "not a dict")  # type: ignore[arg-type]
    with pytest.raises(HTTPException):
        store.write_partition("p_bad", "a1", {"items": "nope"})


# ---------------------------------------------------------------------------
# T3-6 聚合 / 删条 / 清空
# ---------------------------------------------------------------------------


def test_merged_partition_aggregates_region_partitions(data_root):
    """跨该归档的所有分区聚合 items（存储可能按 region_id 细分）。"""
    page_key = "p_merge"
    store.write_partition(page_key, "archA:r1", _part("e1", "e2", turns=2))
    store.write_partition(page_key, "archA:r2", _part("e3", turns=1))
    store.write_partition(page_key, "archB:r1", _part("e9", turns=5))

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    assert [i["key"] for i in merged["items"]] == ["e1", "e2", "e3"]
    # 成本可加：账单要能按归档合计
    assert merged["turns"] == 3
    # B 归档不该被卷进来
    assert "e9" not in [i["key"] for i in merged["items"]]


def test_merged_partition_prefers_newer_item_for_same_key(data_root):
    """同名 key 出现在两个分区 → 后写的胜出，且不产生重复条目。"""
    page_key = "p_merge2"
    old = {"items": [{"key": "e1", "selector": "#old"}]}
    new = {"items": [{"key": "e1", "selector": "#new"}]}
    store.write_partition(page_key, "archA:r1", old)
    store.write_partition(page_key, "archA:r2", new)

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    assert len(merged["items"]) == 1
    assert merged["items"][0]["selector"] == "#new"


def test_merged_partition_multi_in_non_first_region(data_root):
    """★ BLOCKER 的最小复现：multi 只在**第二个** region 里 → 旧实现返回空。

    ★ 这才是那个 bug 的精确形状：``merged`` 从 ``deepcopy(base)`` 起手，
      ``base`` 是排序后的**第一个**分区。只要 ``unverified_items`` 不被重置
      也不被聚合，结果就等于"第一个分区的 unverified_items"。
      实测（旧代码）：
        - r-a 有 multi、r-b 没有 → 侥幸正确（base 里正好有）
        - r-a 没有 multi、r-b 有 → **空数组**，multi 完全消失
      所以这条测试必须让 multi 落在**非 base** 的分区上，否则它抓不住 bug
      （第一版测试就是这么写的，跑变异时发现抓不住，已改）。
    """
    page_key = "p_merge_nonfirst"
    # r-a 排序在前，且没有 multi
    store.write_partition(page_key, "archA:r-a", {"items": [_entry("a1", "hit")]})
    # r-b 有 multi
    store.write_partition(page_key, "archA:r-b", {
        "items": [_entry("b1", "hit")],
        "unverified_items": [_entry("b2", "multi", hits=4)],
    })

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    # 旧实现在这一行返回 [] —— 这就是界面上"永远看不到 multi"的后端成因
    assert [i["key"] for i in merged["unverified_items"]] == ["b2"]
    assert merged["unverified_items"][0]["verified"]["hits"] == 4
    assert sorted(i["key"] for i in merged["items"]) == ["a1", "b1"]


def test_merged_partition_missing_returns_none(data_root):
    assert store.merged_partition("p_no", "archX") is None


# ---------------------------------------------------------------------------
# 聚合必须覆盖 unverified_items（M6 复核 BLOCKER）
# ---------------------------------------------------------------------------
#
# ★ 背景：`multi`（命中多个）按设计住在 `unverified_items` 里 —— 它已落盘、
#   带真实 `hits`，是 M6 语义 #1 用来显示「命中 N 个」的唯一数据来源。
#   上一版 `merged_partition` 只重置/聚合了 `items`，`unverified_items`
#   直接继承 `deepcopy(base)` 的内容（base 只是**一个**分区）。
#   后果：只要这块不是该归档里第一个被分析的 region，`multi` 就永远看不到。
#
# ★ 下面这几条测试是照着那个 bug 的实际形状写的，不是照着实现写的。


def _entry(key: str, status: str, *, hits: int = 1, selector: str = "") -> dict:
    """一条最小可用的候选条目（形状与 `_item_entry` / `_unverified_entry` 对齐）。"""
    return {
        "key": key,
        "selector": selector or f"#{key}",
        "verified": {"evaluated": True, "status": status, "hits": hits,
                     "same_target": status == "hit"},
    }


def test_merged_partition_aggregates_unverified_items(data_root):
    """★ BLOCKER 回归：两个 region 各含 multi → 聚合结果必须含两条 multi。

    ★ 断言 `items` 也要完整：复核者复现时发现 r-a 的 hit **同样**丢了，
      因为 base 是排序后的第一个分区（`archA:r-a`），而 `items` 被重置后
      只从……—— 总之两条都要钉住，不然修一半也算过。
    """
    page_key = "p_merge_multi"
    store.write_partition(page_key, "archA:r-a", {
        "items": [_entry("a1", "hit")],
        "unverified_items": [_entry("a2", "multi", hits=8)],
    })
    store.write_partition(page_key, "archA:r-b", {
        "items": [_entry("b1", "hit")],
        "unverified_items": [],
    })

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None

    # multi 必须跨 region 活下来（这就是上一版丢掉的那条）
    unverified = merged["unverified_items"]
    assert [i["key"] for i in unverified] == ["a2"]
    assert unverified[0]["verified"]["status"] == "multi"
    assert unverified[0]["verified"]["hits"] == 8

    # hit 也必须全在（复核者报告 r-a 的 hit 也丢了）
    assert sorted(i["key"] for i in merged["items"]) == ["a1", "b1"]


def test_merged_partition_does_not_inherit_base_unverified_items(data_root):
    """base 分区的 unverified_items **不能**被原样带出来（必须真的聚合）。

    ★ 用一个"base 里没有、另一个分区里有"的形状：如果实现退化成
      `deepcopy(base)` 不重置，这条会看到空数组 —— 正是修复前的行为。
    """
    page_key = "p_merge_base"
    # 主分区（archA 恰好存在）= 空
    store.write_partition(page_key, "archA", {"items": [_entry("x1", "hit")]})
    # 细分分区里才有 multi
    store.write_partition(page_key, "archA:r-z", {
        "unverified_items": [_entry("z1", "multi", hits=3)],
    })

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    assert [i["key"] for i in merged["unverified_items"]] == ["z1"]


def test_merged_partition_key_appears_exactly_once_across_buckets(data_root):
    """同一个 key 在 r-a 是 multi、在 r-b 是 hit → 结果里**只出现一次**。

    ★ 为什么必须定这个不变量：两个桶若各去各的，同一个元素会同时出现在
      `items` 与 `unverified_items` 里，前端就为它渲染两行（一行黄一行绿）。
      那比"丢掉 multi"更难自查 —— 界面上有两个"看起来都对"的结论。
    ★ 后者胜出：用户重新分析后结论从 multi 变 hit，要整体搬到 `items`。
    """
    page_key = "p_merge_dup"
    store.write_partition(page_key, "archA:r-a", {
        "unverified_items": [_entry("same", "multi", hits=5)],
    })
    store.write_partition(page_key, "archA:r-b", {
        "items": [_entry("same", "hit")],
    })

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    in_items = [i["key"] for i in merged["items"]]
    in_unverified = [i["key"] for i in merged["unverified_items"]]
    assert in_items == ["same"]
    assert in_unverified == []
    assert merged["items"][0]["verified"]["status"] == "hit"


def test_merged_partition_aggregates_rejected_and_key_lists(data_root):
    """`rejected` / `gave_up` / `unverified` 同样是契约的一部分，不该只剩 base 的。"""
    page_key = "p_merge_rej"
    store.write_partition(page_key, "archA:r-a", {
        "items": [_entry("a1", "hit")],
        "rejected": [{"key": "a2", "reason": "miss"}],
        "gave_up": ["a3"],
        "unverified": ["a4"],
        "warnings": ["w-a"],
        "requested": 4,
        "written": 1,
    })
    store.write_partition(page_key, "archA:r-b", {
        "items": [_entry("b1", "hit")],
        "rejected": [{"key": "b2", "reason": "wrong_target"}],
        "gave_up": ["b3"],
        "unverified": ["b4"],
        "warnings": ["w-b"],
        "requested": 3,
        "written": 1,
    })

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    assert sorted(r["key"] for r in merged["rejected"]) == ["a2", "b2"]
    assert sorted(merged["gave_up"]) == ["a3", "b3"]
    assert sorted(merged["unverified"]) == ["a4", "b4"]
    assert sorted(merged["warnings"]) == ["w-a", "w-b"]
    # 分子与分母必须来自同一批分区：items 有 2 条，requested 就得是 4+3
    assert merged["requested"] == 7
    assert merged["written"] == 2


def test_merged_partition_same_key_rejected_is_deduped(data_root):
    """`rejected` 同名 key 后者覆盖，不产生两条。"""
    page_key = "p_merge_rej2"
    store.write_partition(page_key, "archA:r-a",
                          {"items": [], "rejected": [{"key": "d1", "reason": "miss"}]})
    store.write_partition(page_key, "archA:r-b",
                          {"items": [], "rejected": [{"key": "d1", "reason": "invalid_syntax"}]})

    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    assert len(merged["rejected"]) == 1
    assert merged["rejected"][0]["reason"] == "invalid_syntax"


def test_drop_item_removes_one_and_reports_hit(data_root):
    """删单条：返回 True；删不存在的返回 False 且不抬 revision。"""
    page_key = "p_drop"
    store.write_partition(page_key, "archA", _part("e1", "e2"))

    assert store.drop_item(page_key, "archA", "e1") is True
    assert [i["key"] for i in store.read_partition(page_key, "archA")["items"]] == ["e2"]

    rev = store.read_suggestions(page_key)["revision"]
    assert store.drop_item(page_key, "archA", "e404") is False
    assert store.read_suggestions(page_key)["revision"] == rev
    # 另一条没被误删
    assert [i["key"] for i in store.read_partition(page_key, "archA")["items"]] == ["e2"]


def test_drop_item_removes_key_across_region_partitions(data_root):
    """同名 key 散在多个 region 分区里 → 聚合视图里必须彻底消失。"""
    page_key = "p_drop2"
    store.write_partition(page_key, "archA:r1", _part("e1", "e2"))
    store.write_partition(page_key, "archA:r2", _part("e1"))

    assert store.drop_item(page_key, "archA", "e1") is True
    merged = store.merged_partition(page_key, "archA")
    assert merged is not None
    assert [i["key"] for i in merged["items"]] == ["e2"]


def test_clear_partition(data_root):
    """清空该归档分区：返回 True；再清一次返回 False；别的归档不受影响。"""
    page_key = "p_clear"
    store.write_partition(page_key, "archA", _part("e1"))
    store.write_partition(page_key, "archB", _part("e2"))

    assert store.clear_partition(page_key, "archA") is True
    assert store.read_partition(page_key, "archA") is None
    assert store.read_partition(page_key, "archB") is not None
    assert store.clear_partition(page_key, "archA") is False


# ---------------------------------------------------------------------------
# T3-7 并发与 round-trip
# ---------------------------------------------------------------------------


def test_concurrent_write_different_archives_keeps_both(data_root):
    """两个线程同时写不同归档 → 两条都在，revision=2（谁也没覆盖谁）。"""
    page_key = "p_conc1"

    def one(archive_key: str, key: str):
        return store.write_partition(page_key, archive_key, _part(key))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(one, "archA", "e1"), pool.submit(one, "archB", "e2")]
        for f in futures:
            f.result(timeout=10)

    data = store.read_suggestions(page_key)
    assert set(data["by_archive"]) == {"archA", "archB"}
    assert data["revision"] == 2
    assert store.read_partition(page_key, "archA")["items"][0]["key"] == "e1"
    assert store.read_partition(page_key, "archB")["items"][0]["key"] == "e2"


def test_concurrent_write_same_archive_keeps_structure(data_root):
    """两个线程同时写**同一**归档 → 覆盖（最后一个赢），但结构完整、revision=2。

    ``revision`` 必须是 2 而不是 1：如果两次写各自读到旧的 revision 0，
    后写的那次会把计数压回 1 —— 那正是"丢更新"的指纹，只是这次丢的是计数。
    """
    page_key = "p_conc2"

    def one(keys: tuple[str, ...]):
        return store.write_partition(page_key, "archA", _part(*keys))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(one, ("e1", "e2")), pool.submit(one, ("e3",))]
        for f in futures:
            f.result(timeout=10)

    data = store.read_suggestions(page_key)
    assert data["revision"] == 2
    keys = [i["key"] for i in data["by_archive"]["archA"]["items"]]
    assert keys in (["e1", "e2"], ["e3"])          # 整份胜利，不是半merge
    # 文件结构完整：顶层字段齐全，没有半截 JSON
    assert data["suggestions_version"] == store.SUGGESTIONS_VERSION
    assert data["saved_at"]


def test_concurrent_writes_many_archives_round_trip(data_root):
    """16 个归档并发写 → 全部读回，revision 恰好 16（One write = one bump）。"""
    page_key = "p_conc3"

    def one(i: int):
        store.write_partition(page_key, f"arch{i:02d}", _part(f"e{i}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one, range(16)))

    data = store.read_suggestions(page_key)
    assert len(data["by_archive"]) == 16
    assert data["revision"] == 16
    for i in range(16):
        part = store.read_partition(page_key, f"arch{i:02d}")
        assert part is not None
        assert part["items"][0]["key"] == f"e{i}"


def test_round_trip_preserves_document(data_root):
    """写一大堆细节字段后完整读回（不锁精确结构，只锁"写进去什么读出什么"）。"""
    page_key = "p_round"
    part = {
        "analyzed_at": "2026-11-14T12:00:00Z",
        "model": "claude-sonnet-4-20250514",
        "region_id": "r-mw80pora",
        "turns": 2,
        "stop_reason": "all_hit",
        "usage": {"input_tokens": 18240, "output_tokens": 3210},
        "trace": [{"turn": 0, "proposed": 30, "passed": 27}],
        "items": [
            {
                "key": "e1",
                "selector": 'div[title="V11"]',
                "kind": "css",
                "confidence": 80,
                "verified": {"evaluated": True, "status": "hit", "hits": 1},
                "level": "region",
                "turns_used": 1,
            }
        ],
    }
    store.write_partition(page_key, "4c9bc87e153fee76", part)

    back = store.read_partition(page_key, "4c9bc87e153fee76")
    assert back == part
    assert store.read_suggestions(page_key)["revision"] == 1


# ---------------------------------------------------------------------------
# T3-8 铁律：不碰 locators.json
# ---------------------------------------------------------------------------


def test_store_never_writes_locators_json(data_root):
    """★ 调用**所有** store 函数后，``locators.json`` 必须仍不存在。

    为什么这条是结构性的：``locators.json`` 是**正式保存**的定位（人点保存
    才写）。AI 候选是待审的非正式层，一旦往那边写，用户就会看到"没点保存
    却出现了定位"，而且 AI 的猜测会顶掉人的历史标注。上一版正是因为两者
    混在一个文件里才被整层推翻，所以这里把它钉成断言而不是注释。
    """
    page_key = "p_noloc"
    parts = [
        store.empty_suggestions(page_key),
        store.read_suggestions(page_key),
        store.read_partition(page_key, "archA"),
        store.merged_partition(page_key, "archA"),
    ]
    store.write_partition(page_key, "archA", _part("e1", "e2"))
    store.write_partition(page_key, "archA:r1", _part("e3"))
    parts.append(store.read_suggestions(page_key))
    parts.append(store.merged_partition(page_key, "archA"))
    store.drop_item(page_key, "archA", "e1")
    store.clear_partition(page_key, "archB")     # 不存在的分区：False 分支
    store.clear_partition(page_key, "archA")

    assert not layout.page_locators(page_key).exists(), (
        "M3 存储层写了 locators.json —— 那是正式保存层，人点保存才写；"
        "AI 候选只能落在 ai_suggestions.json"
    )
    assert layout.page_suggestions(page_key).exists()
    assert parts  # 用掉了，免得被 lint 判为无用


def test_store_module_does_not_reference_locator_file():
    """★ 源码级守卫：模块里根本不该出现 ``page_locators``。

    行为断言只能覆盖"当前调用路径"；有人在某个分支里偷偷写一行
    ``layout.page_locators``，上面那条测试可能测不到。这条直接读源码。
    """
    source = Path(store.__file__).read_text(encoding="utf-8")
    assert "page_locators" not in source, (
        "services_ai_suggest_store 出现了 page_locators：M3 不允许读写 locators.json"
    )
    # 也不许绕过 layout 自己拼路径
    assert 'locators.json"' not in source and "locators.json'" not in source
