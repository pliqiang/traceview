"""**真实归档**上的复算 smoke 测试（parity 之外的第二类证据）。

为什么单独一个文件
==================

``tests/test_candidates_parity.py`` 证明的是「**算法**与前端逐字一致」——
它用自建 HTML 夹具、真值来自真实 Chromium。但那个夹具是**我造的小页面**，
它证明不了"真实归档上产出非空"。

这两种证据缺一不可：

===============  ==============================  ==========================
                parity（夹具）                  本文件（真实归档）
===============  ==============================  ==========================
证明            算法与前端一致                  功能在真实数据上**不是死的**
数据            38 个元素的迷你页面              6 份真实归档（4–2513 节点）
挡住的失败      "分数/顺序/候选集漂移"           "复算恒为空但测试全绿"
===============  ==============================  ==========================

★ 第二条正是本次复审发现缺口的形状：算法完全正确、parity 全绿，而真实归档上
  ``by_selector`` **恒为空**（因为旧实现只遍历 ``locators.json``，而实测 6 个
  真实页面的 ``locators.json`` 全是 0 条）。没有这个文件，那种失败不会被任何
  测试拦住。

数据来源
========

``traceview_data/``（6 份归档）。**必须**设 ``TRACE_DATA_ROOT`` 才能跑；
没有该目录时整文件 skip（CI 里可能没有这份数据，不该让门禁红）。

★ skip 而不是"用一个空目录装作跑过"：一条永远绿的假测试比没有测试更糟。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

#: 仓库内的真实数据目录。与 ``traceview/settings.py`` 的默认值一致。
REAL_DATA = Path(__file__).resolve().parents[1] / "traceview_data"


def _real_archives() -> list[dict]:
    """真实归档清单（读 manifest）。**不初始化 DB**（归档本来没有表）。"""
    if not (REAL_DATA / "archives").is_dir():
        return []
    from traceview.api import services_materialize

    try:
        return services_materialize.list_archives()
    except Exception:  # noqa: BLE001 —— 数据目录不可读就当没有
        return []


ARCHIVES = _real_archives()

pytestmark = pytest.mark.skipif(
    not ARCHIVES,
    reason=(
        f"没有真实归档数据（{REAL_DATA / 'archives'} 不存在或为空）。"
        " 这份数据不在 git 里，需要本机跑过导入；缺数据时**跳过**而不是伪造一份"
        " —— 一条永远绿的假测试比没有测试更糟。"
    ),
)


@pytest.fixture(scope="module", autouse=True)
def _data_root():
    """让整套用例指向 ``traceview_data``。"""
    previous = os.environ.get("TRACE_DATA_ROOT")
    os.environ["TRACE_DATA_ROOT"] = str(REAL_DATA)
    from traceview.settings import reset_settings

    reset_settings()
    yield
    if previous is None:
        os.environ.pop("TRACE_DATA_ROOT", None)
    else:
        os.environ["TRACE_DATA_ROOT"] = previous
    reset_settings()


@pytest.mark.parametrize(
    "archive",
    ARCHIVES,
    ids=[f"{item.get('archive_key')}" for item in ARCHIVES] or None,
)
def test_real_archive_recompute_is_not_empty(archive, tmp_path, monkeypatch):
    """★ 每份真实归档复算出的 ``by_selector`` 都**非空**（有元素的前提下）。

    这是"功能在真实数据上不是死的"的直接证据。旧实现（只遍历 ``locators.json``）
    在这里 6/6 全红 —— 而那正是复审发现的缺口。
    """
    from traceview.api import services_candidates, services_pages, services_fingerprint

    archive_key = str(archive.get("archive_key") or "")
    page_key = services_pages.archive_page_key(archive)

    nodes = services_fingerprint.TreeCache().nodes(archive_key)
    if not nodes:
        pytest.skip(f"归档 {archive_key} 读不到冻结视图，无法复算")
    if len(nodes) <= 4:
        # 只有 html/head/body 之类骨架：没有可成候选的元素，"空"是正确结论
        pytest.skip(f"归档 {archive_key} 只有 {len(nodes)} 个节点，没有可成候选的元素")

    part = services_candidates.compute_partition(page_key, archive_key)
    assert part["source"] == "recompute"
    assert part["by_selector"], (
        f"真实归档 {archive_key}（{len(nodes)} 个节点）复算出的 by_selector 为空。"
        " 这不是「没有候选」，而是「复算范围/求值链断了」—— 旧实现只遍历"
        " locators.json 时就是这个现象"
    )
    # 每个出现的键都必须真的带候选（空数组不该进分区）
    for key, entry in part["by_selector"].items():
        assert entry["candidates"], f"{key} 出现但没有候选"
        assert entry["tag"], f"{key} 缺 tag"
        for candidate in entry["candidates"]:
            assert candidate["locator"]
            assert 0 <= candidate["confidence"] <= 100
            assert candidate["basis"]


def test_real_archive_keys_resolve_to_nodes(tmp_path, monkeypatch):
    """★ 分区里的每个键都能在**同一棵树**上求到节点。

    这条挡的是"键写进去了但读侧求不到"——那会让候选在 MCP 上永远配不上，
    而看起来像"这个元素没有候选"。

    ★ 用 ``compute_partition`` 的产出反查，而不是直接看视图：验的是
      "写出去的东西读得回来"，这才是有意义的不变量。
    """
    from traceview.api import services_candidates, services_pages, services_fingerprint
    from traceview.view import candidates as view_candidates

    checked = 0
    for archive in ARCHIVES:
        archive_key = str(archive.get("archive_key") or "")
        nodes = services_fingerprint.TreeCache().nodes(archive_key)
        if not nodes:
            continue
        part = services_candidates.compute_partition(
            services_pages.archive_page_key(archive), archive_key
        )
        for key in list(part["by_selector"])[:20]:  # 每份归档抽查 20 条
            hits = view_candidates.evaluate_on(nodes, key)
            assert hits, f"{archive_key} 的键 {key!r} 在同一棵树上求不到"
            checked += 1
    assert checked > 0, "一条都没抽查到 —— 数据或复算有问题"


def test_real_archive_contains_nth_style_selectors():
    """真实归档里确实有 ``>> nth=N`` 形态的视图 ``sel``，且它们能求到。

    ★ 这是"为什么必须支持 ``nth=``"的**数据证据**：实测某份归档 193 个元素里
      124 个是这种形态。不支持它们时，那些元素的候选会**整片消失**，
      而 parity 夹具里一个 ``nth=`` 都没有 —— 只有真实数据能证明这条必要。
    """
    from traceview.api import services_candidates, services_fingerprint

    total_nth = 0
    for archive in ARCHIVES:
        archive_key = str(archive.get("archive_key") or "")
        nodes = services_fingerprint.TreeCache().nodes(archive_key)
        if not nodes:
            continue
        pairs = services_candidates.iter_view_elements(archive_key, nodes)
        nth = [(sel, node) for sel, node in pairs if "nth=" in sel]
        total_nth += len(nth)
        if nth:
            # 抽查：带 nth 的键必须真的求到节点（否则它不该出现在 pairs 里）
            for sel, node in nth[:5]:
                assert node is not None, sel
    assert total_nth > 0, (
        "真实归档里一条 `>> nth=N` 视图 sel 都没有 —— 那份支持可能已经不需要了，"
        " 但更可能是 iter_view_elements 的取数链断了"
    )


def test_real_archive_recompute_perf_is_acceptable():
    """最大那份归档的复算耗时必须在**秒级**（它跑在 GET / MCP 的同步路径上）。

    ★ 这条是性能回归的门禁。实测数字（同一台机器）：

      ==========================  ==========
      实现                        最大归档耗时
      ==========================  ==========
      逐元素各建一份上下文        32 s
      复用 Document（当前）       1.3 s
      ==========================  ==========

      阈值取 15s（远高于 1.3s、远低于 32s）：机器慢一档也不会误红，
      而"又掉回逐元素重建"一定会红。
    """
    import time

    from traceview.api import services_candidates, services_pages, services_fingerprint

    biggest = None
    biggest_size = 0
    for archive in ARCHIVES:
        archive_key = str(archive.get("archive_key") or "")
        nodes = services_fingerprint.TreeCache().nodes(archive_key)
        size = len(nodes) if nodes else 0
        if size > biggest_size:
            biggest, biggest_size = archive, size
    if biggest is None:
        pytest.skip("没有可复算的归档")

    archive_key = str(biggest.get("archive_key"))
    started = time.perf_counter()
    part = services_candidates.compute_partition(
        services_pages.archive_page_key(biggest), archive_key
    )
    elapsed = time.perf_counter() - started
    assert part["by_selector"], "最大归档复算为空，性能断言没有意义"
    assert elapsed < 15.0, (
        f"归档 {archive_key}（{biggest_size} 节点）复算耗时 {elapsed:.1f}s，"
        " 超过 15s 阈值。多半是又变成了「每个元素各建一份 Document」"
        " （求值上下文没有复用），那会让 GET / MCP 卡住"
    )
