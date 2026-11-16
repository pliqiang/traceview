"""``api/services_candidates_store``：原子写、分区隔离、损坏容错、并发。

这一层的核心不是"能读写"，而是**四个不会自己说话的失败模式**：

1. 写了一半的文件（进程被杀 / 磁盘满）—— 下一次读会拿到半个 JSON；
2. 两个归档互相覆盖 —— 写 A 时把 B 丢了；
3. 坏文件被静默覆盖 —— 用户的数据永久消失，而读侧仍然 404；
4. ``revision`` 不自增 —— 并发检测（"我读的是旧值"）从此失效。

★ 每一条在实现里都有一个刻意的选择（临时文件 + ``os.replace`` / 分区粒度
  覆盖 / 损坏即 404 / 读出后 +1），这里逐条钉住**行为**，不钉内部结构。
"""
from __future__ import annotations

import json
import threading

import pytest
from fastapi import HTTPException

from traceview.api import services_candidates_store as store
from traceview.api.locks import reset_locks
from traceview.store import layout


@pytest.fixture(autouse=True)
def _data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview.settings import reset_settings

    reset_settings()
    reset_locks()
    yield
    reset_settings()
    reset_locks()


PAGE = "pk-test"
ARCHIVE_A = "aaaa1111aaaa1111"
ARCHIVE_B = "bbbb2222bbbb2222"


def _element(selector: str = "#a", *, locator: str = "#a", score: int = 90) -> dict:
    return {
        "selector": selector,
        "tag": "div",
        "text": "示例",
        "candidates": [
            {"locator": locator, "confidence": score, "basis": "id", "why": "唯一 id"}
        ],
    }


def _part(*elements: dict, source: str = "collect") -> dict:
    return store.clean_partition(PAGE, ARCHIVE_A, source, list(elements))


# ---------------------------------------------------------------------------
# 读：空 / 损坏
# ---------------------------------------------------------------------------


def test_missing_file_is_empty_skeleton_not_404():
    """没上报过 → 空骨架（与 ``read_locators`` 同一口径）。

    ★ 不能返回 404：那会让"这个页面还没有候选"和"这个页面不存在"混成一个，
      而前端/调用方对它们的处理完全不同（前者正常、后者要报错）。
    """
    data = store.read_candidates(PAGE)
    assert data["page_key"] == PAGE
    assert data["by_archive"] == {}
    assert data["revision"] == 0
    assert data["candidates_version"] == store.CANDIDATES_VERSION


@pytest.mark.parametrize(
    "payload",
    [
        b"{not json",  # 语法错
        b"[1, 2, 3]",  # 顶层不是对象
        b'{"by_archive": []}',  # 分区不是对象
        b"\xff\xfe\x00bad",  # 非法字节（UnicodeDecodeError）
    ],
)
def test_corrupt_file_is_404_not_500(payload: bytes):
    """损坏一律 404 且**说清是哪一页**，不是 500。

    ★ ``UnicodeDecodeError`` 必须被捕获：它是 ``ValueError`` 的子类但不是
      ``JSONDecodeError``，漏掉就变成 500，而承诺给调用方的是 404「数据损坏」。
    """
    path = layout.page_candidates(PAGE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    with pytest.raises(HTTPException) as exc:
        store.read_candidates(PAGE)
    assert exc.value.status_code == 404
    assert PAGE in str(exc.value.detail)


def test_corrupt_revision_is_404_not_reset_to_zero():
    """``revision`` 被写坏成字符串 → 404，**不从 0 重来**。

    ★ 静默当成 0 会让下一次写把 revision 重置成 1，而 revision 存在的唯一理由
      就是"发现我读的是旧值"——重置它等于把这个能力静默关掉。
    """
    path = layout.page_candidates(PAGE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"revision": "12"}), encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        store.write_partition(PAGE, ARCHIVE_A, _part(_element()))
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# 写：原子性
# ---------------------------------------------------------------------------


def test_write_is_atomic_no_tmp_left_behind():
    """写完不留 ``.tmp``，且内容可被完整读回。

    ★ ``os.replace`` 的语义是"要么旧内容要么新内容"，实现必须先把 tmp 写完整。
      残留的 ``.tmp`` 本身不是数据错，但它是"上一次写被打断"的证据 ——
      这里断言它不存在，等于顺带验证"tmp 是被 replace 消费掉的，不是被遗忘的"。
    """
    store.write_partition(PAGE, ARCHIVE_A, _part(_element()))
    path = layout.page_candidates(PAGE)
    assert path.is_file()
    assert not path.with_name(path.name + ".tmp").exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert ARCHIVE_A in data["by_archive"]


def test_revision_increments_from_disk_not_from_caller():
    """``revision`` 每次写 +1，且**不从调用方传入**。

    ★ 为什么：两个调用方各自拿着同一份旧 revision 写回来，后写的会静默盖掉
      先写的更新。"+1 由写路径自己算"是唯一不需要调用方协作的做法。
    """
    first = store.write_partition(PAGE, ARCHIVE_A, _part(_element()))
    second = store.write_partition(PAGE, ARCHIVE_A, _part(_element("#b")))
    assert first["revision"] == 1
    assert second["revision"] == 2


def test_write_failure_does_not_leave_partial_file(monkeypatch):
    """内容序列化/写入失败时，目标文件保持**旧内容**。

    ★ 用 monkeypatch 让 ``Path.write_text`` 抛 OSError：真实磁盘满就是这个形状。
      断言旧文件仍然可读、且没有半截 tmp 让下一次 ``os.replace`` 捡走。
    """
    store.write_partition(PAGE, ARCHIVE_A, _part(_element()))
    before = layout.page_candidates(PAGE).read_text(encoding="utf-8")

    def boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("pathlib.Path.write_text", boom)
    with pytest.raises(OSError):
        store.write_partition(PAGE, ARCHIVE_A, _part(_element("#c")))

    monkeypatch.undo()
    after = layout.page_candidates(PAGE).read_text(encoding="utf-8")
    assert after == before, "写失败不能改动已有内容"
    path = layout.page_candidates(PAGE)
    assert not path.with_name(path.name + ".tmp").exists(), "失败要清掉 tmp"


# ---------------------------------------------------------------------------
# 分区隔离
# ---------------------------------------------------------------------------


def test_partitions_are_isolated():
    """写 A 不影响 B，写 B 不影响 A。

    ★ 这是"按归档分区"的全部意义。共用一份候选会让"这份快照的元素写法"
      在另一屏上被当成真的（跨快照复用实测只有 63.6% 匹配）。
    """
    store.write_partition(PAGE, ARCHIVE_A, _part(_element("#a")))
    store.write_partition(
        PAGE, ARCHIVE_B, store.clean_partition(PAGE, ARCHIVE_B, "collect", [_element("#b")])
    )
    part_a = store.read_partition(PAGE, ARCHIVE_A)
    part_b = store.read_partition(PAGE, ARCHIVE_B)
    assert part_a is not None and "#a" in part_a["by_selector"]
    assert part_b is not None and "#b" in part_b["by_selector"]
    assert "#b" not in part_a["by_selector"]
    assert "#a" not in part_b["by_selector"]


def test_rewrite_same_partition_replaces_not_merges():
    """同一归档重写是**覆盖**，不是按 selector 合并。

    ★ 合并会让上一次的条目永久残留：前端把某个元素删了、重采一次，
      旧候选还在列表里 —— 而它指向的元素可能早就不在这一屏了。
    """
    store.write_partition(PAGE, ARCHIVE_A, _part(_element("#a"), _element("#b")))
    store.write_partition(PAGE, ARCHIVE_A, _part(_element("#a")))
    part = store.read_partition(PAGE, ARCHIVE_A)
    assert part is not None
    assert list(part["by_selector"]) == ["#a"]


def test_missing_partition_is_none_not_empty_dict():
    """没上报过的归档 → ``None``（**不是**空 dict）。

    ★ 两者在读侧是两个分支：``None`` 要触发复算，``{}`` 是"算了但没有"。
      混成一个会让"元素都不在这一屏"表现为"每次读都重新复算一遍"。
    """
    assert store.read_partition(PAGE, "nope") is None


def test_drop_archive_removes_only_that_partition():
    store.write_partition(PAGE, ARCHIVE_A, _part(_element("#a")))
    store.write_partition(
        PAGE, ARCHIVE_B, store.clean_partition(PAGE, ARCHIVE_B, "collect", [_element("#b")])
    )
    assert store.drop_archive(PAGE, ARCHIVE_A) is True
    assert store.read_partition(PAGE, ARCHIVE_A) is None
    assert store.read_partition(PAGE, ARCHIVE_B) is not None


def test_drop_archive_is_noop_when_absent():
    """删不到东西就不写 —— 一次无意义的写会白白抬 revision。

    ★ revision 的变化会让前端以为候选变过而重新拉取。
    """
    store.write_partition(PAGE, ARCHIVE_A, _part(_element("#a")))
    first = store.read_candidates(PAGE)["revision"]
    assert store.drop_archive(PAGE, "nope") is False
    assert store.read_candidates(PAGE)["revision"] == first


# ---------------------------------------------------------------------------
# 校验：不猜
# ---------------------------------------------------------------------------


def test_clean_candidates_drops_bad_items_instead_of_failing_whole_batch():
    """单条候选坏了只丢那一条，**不是整批 422**。

    ★ 候选是增值信息，不是权威数据。为一个元素算崩了而让另外 74 条一起丢掉，
      是把"局部坏"放大成"全丢"。
    """
    cleaned = store.clean_candidates(
        [
            {"locator": "#ok", "confidence": 90, "basis": "id", "why": "唯一 id"},
            {"locator": "", "confidence": 90, "basis": "id"},  # 空 locator
            {"locator": "#bad", "confidence": "70", "basis": "id"},  # 字符串分数
            {"locator": "#nan", "confidence": True, "basis": "id"},  # bool 不是 int
            {"locator": "#nobasis", "confidence": 70},  # 缺 basis
            "not a dict",  # 完全不是对象
        ],
        "elements[0]",
    )
    assert [item["locator"] for item in cleaned] == ["#ok"]


def test_clean_candidates_does_not_coerce_string_confidence():
    """``"70"`` **不**被 ``int()`` 兜底成 70。

    ★ 悄悄转换会把"前端算错了"变成一条看起来正常的数据 —— 那是把 bug 藏起来。
    """
    cleaned = store.clean_candidates(
        [{"locator": "#a", "confidence": "70", "basis": "class"}], "e"
    )
    assert cleaned == []


def test_clean_candidates_clamps_confidence_into_range():
    """分数夹到 0–100（生成器保证在这区间，但这是外部可写层）。"""
    cleaned = store.clean_candidates(
        [
            {"locator": "#hi", "confidence": 500, "basis": "id"},
            {"locator": "#lo", "confidence": -5, "basis": "id"},
        ],
        "e",
    )
    assert [item["confidence"] for item in cleaned] == [100, 0]


def test_clean_candidates_caps_per_element():
    """单元素候选数有上限（外部可写层的硬闸）。"""
    many = [
        {"locator": f"#a{i}", "confidence": 50, "basis": "class"}
        for i in range(store.MAX_CANDIDATES_PER_ELEMENT + 5)
    ]
    cleaned = store.clean_candidates(many, "e")
    assert len(cleaned) == store.MAX_CANDIDATES_PER_ELEMENT


@pytest.mark.parametrize(
    "kwargs,expect",
    [
        ({"archive_key": ""}, "archive_key"),
        ({"source": "made-up"}, "source"),
    ],
)
def test_clean_partition_rejects_bad_envelope(kwargs, expect: str):
    payload = {"archive_key": ARCHIVE_A, "source": "collect", "elements": []}
    payload.update(kwargs)
    with pytest.raises(HTTPException) as exc:
        store.clean_partition(PAGE, payload["archive_key"], payload["source"], payload["elements"])
    assert exc.value.status_code == 422
    assert expect in str(exc.value.detail)


def test_clean_partition_rejects_too_many_elements():
    """超过 ``MAX_ELEMENTS_PER_PUT`` → 422。

    ★ 这是外部可写的非正式层，不设上限就是提供一个"随便写多大文件"的接口。
      这里是**拒绝**而不是截断：截断会让人以为"都存进去了"。
    """
    elements = [_element(f"#e{i}") for i in range(store.MAX_ELEMENTS_PER_PUT + 1)]
    with pytest.raises(HTTPException) as exc:
        store.clean_partition(PAGE, ARCHIVE_A, "collect", elements)
    assert exc.value.status_code == 422


def test_clean_partition_duplicate_selector_last_wins():
    """同一次上报里重复 selector → 后者覆盖（并保留首次出现的位置）。

    ★ "后者胜出"与 ``ai_suggestions`` 的合并口径一致：重复意味着前端出了重复，
      取最后一条比合并更诚实（合并会造出一条两边都没有的候选）。
    """
    part = store.clean_partition(
        PAGE,
        ARCHIVE_A,
        "collect",
        [_element("#dup", locator="#first"), _element("#dup", locator="#second")],
    )
    assert list(part["by_selector"]) == ["#dup"]
    assert part["by_selector"]["#dup"]["candidates"][0]["locator"] == "#second"


# ---------------------------------------------------------------------------
# 并发
# ---------------------------------------------------------------------------


def test_concurrent_writes_to_different_archives_do_not_lose_each_other():
    """8 个线程各写各的归档 → 8 个分区都在。

    ★ 锁包住的是"读整份 → 改一个键 → 整份覆盖"这段，不是只包写。只锁写等于
      白锁：两个线程会读到同一份旧数据，然后依次把各自的结果覆盖上去。
    """
    keys = [f"archive{i:04d}" for i in range(8)]
    errors: list[BaseException] = []

    def work(key: str) -> None:
        try:
            store.write_partition(
                PAGE, key, store.clean_partition(PAGE, key, "collect", [_element(f"#{key}")])
            )
        except BaseException as exc:  # noqa: BLE001 —— 收集后统一断言
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(key,)) for key in keys]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    data = store.read_candidates(PAGE)
    assert set(data["by_archive"]) == set(keys)
    assert data["revision"] == len(keys), "每次写都该抬 revision，且一次都没丢"


def test_concurrent_writes_to_same_archive_end_with_one_winner():
    """同一归档并发写 → 最终是**某一次**的完整内容（不是两次的混合）。

    ★ 断言的是"内容自洽"，不是"哪一次赢"：last-write-wins 在分区粒度上是
      明确的设计（单进程锁 + 整份覆盖），但绝不允出现"一半 A 一半 B"。
    """
    def work(index: int) -> None:
        store.write_partition(
            PAGE,
            ARCHIVE_A,
            store.clean_partition(
                PAGE, ARCHIVE_A, "collect", [_element("#same", locator=f"#v{index}")]
            ),
        )

    threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    part = store.read_partition(PAGE, ARCHIVE_A)
    assert part is not None
    assert list(part["by_selector"]) == ["#same"]
    assert part["by_selector"]["#same"]["candidates"][0]["locator"] in {
        f"#v{i}" for i in range(6)
    }


# ---------------------------------------------------------------------------
# 索引
# ---------------------------------------------------------------------------


def test_archive_index_lists_counts_without_full_candidates():
    """索引只给条数，**不含候选全文**。

    ★ 索引是"这一页哪些归档有候选"用的。塞全文会让响应膨胀一个数量级，
      而调用方拿到索引后必然还要按需拉某一份。
    """
    store.write_partition(PAGE, ARCHIVE_A, _part(_element("#a"), _element("#b")))
    rows = store.archive_index(PAGE)
    assert len(rows) == 1
    row = rows[0]
    assert row["archive_key"] == ARCHIVE_A
    assert row["element_count"] == 2
    assert row["source"] == "collect"
    assert "by_selector" not in row
