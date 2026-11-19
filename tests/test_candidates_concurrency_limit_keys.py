"""t3 的三组回归：并发复算只算一次 / ``limit`` 不静默丢数据 / 两套键可分辨。

每条都对应一个**实测过的真实缺陷**，不是假想的边界：

- P1：6 线程并发读同一未缓存归档 → 6 次全量复算（11.2 秒）；
- P2：``selectors`` 给 2 个 + ``limit=1`` → 第二个元素既不返回也不进 ``missing``；
- P3：同一元素同时以 ``collect`` / ``recompute`` 两种键存在，``best`` 可能不同。

★ P2/P3 一律**走真实 MCP 工具入口**（``POST /mcp/ai``），不测 store 层函数：
  上一轮的教训是"测函数不测调用点"——接线错误恰好活在调用点那一侧。
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from traceview.api import services_candidates, services_candidates_store, services_pages
from traceview.api.locks import reset_locks
from traceview.store import layout

HOST = "t3.example.com"
PATTERN = "/v/t3"
ARCHIVE = "eeee6666eeee6666"


def _page_key() -> str:
    return services_pages.page_key_for(HOST, PATTERN)


def _element(selector: str, locators: list[tuple[str, int, str]]) -> dict:
    return {
        "selector": selector,
        "tag": "div",
        "text": f"文本 {selector}",
        "candidates": [
            {"locator": locator, "confidence": score, "basis": basis, "why": basis}
            for locator, score, basis in locators
        ],
    }


def _seed(elements: list[dict], *, source: str = "collect", archive_key: str = ARCHIVE) -> None:
    page_key = _page_key()
    part = services_candidates_store.clean_partition(page_key, archive_key, source, elements)
    # ★ merge=True 是上报路径的语义（分区合并）；这里刻意用它，
    #   因为 P3 的重复键场景正是"上报并入复算分区"造成的。
    services_candidates_store.write_partition(page_key, archive_key, part, merge=True)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    from traceview.settings import reset_settings

    reset_settings()
    reset_locks()
    yield
    reset_locks()
    reset_settings()


@pytest.fixture()
def client():
    from starlette.testclient import TestClient

    from traceview.app import create_app

    services_pages.ensure_meta(_page_key(), HOST, PATTERN)
    layout.archive_dir(ARCHIVE).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(ARCHIVE).write_text(
        json.dumps(
            {
                "archive_key": ARCHIVE,
                "label": ARCHIVE,
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    with TestClient(create_app()) as c:
        yield c


def _call(client, arguments: dict) -> dict:
    response = client.post(
        "/mcp/ai",
        json={"tool": "get_locator_candidates", "arguments": arguments},
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


# ---------------------------------------------------------------------------
# P1：并发复算只算一次（cache stampede）
# ---------------------------------------------------------------------------


def test_concurrent_reads_compute_once(tmp_path, monkeypatch):
    """★ 6 线程同时读**同一未缓存归档** → 只复算一次。

    这条拦的是 cache stampede：原实现是"读缓存 → 没有就算 → 写回"，
    **计算过程无锁**，于是 N 个并发请求各算一遍（实测 6 线程 11.2 秒）。

    ★ 用 monkeypatch 计数 ``compute_partition`` 的调用次数，而不是看
      ``source``：``source`` 是返回值的一部分，实现改一下就可能"报 cached
      但其实算过"。计数是**行为**层面的证据。

    ★ 刻意用一个耗时一点的假实现（sleep）：不这样的话 6 个线程可能恰好
      被 GIL 串行化而"碰巧"只算一次，测试变成偶然绿。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    from traceview.settings import reset_settings

    reset_settings()
    reset_locks()

    calls: list[str] = []
    calls_lock = threading.Lock()

    def slow_compute(page_key: str, archive_key: str) -> dict:
        with calls_lock:
            calls.append(archive_key)
        time.sleep(0.15)  # 让并发窗口足够大，否则测试可能偶然通过
        return {
            "generated_at": "2026-01-01T00:00:00Z",
            "source": "recompute",
            "by_selector": {
                "#computed": {
                    "tag": "div",
                    "text": "",
                    "candidates": [
                        {"locator": "#computed", "confidence": 90, "basis": "id"}
                    ],
                    "source": "recompute",
                }
            },
        }

    monkeypatch.setattr(services_candidates, "compute_partition", slow_compute)

    n = 6
    barrier = threading.Barrier(n)
    sources: list[str] = []
    errors: list[BaseException] = []
    out_lock = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait()
            result = services_candidates.ensure_candidates(_page_key(), ARCHIVE)
            with out_lock:
                sources.append(result["source"])
        except BaseException as exc:
            with out_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - started

    assert not errors, errors[:2]
    assert len(calls) == 1, f"只该复算 1 次，实际 {len(calls)} 次"
    assert sources.count("recompute") == 1
    assert sources.count("cached") == n - 1
    # 6 个线程各睡 150ms 串行的话是 0.9s+；只算一次应当接近单次
    assert elapsed < 1.0, f"总耗时 {elapsed:.2f}s —— 看起来是排队各算了一遍"


def test_second_read_hits_cache_without_lock(tmp_path, monkeypatch):
    """缓存已存在时**走快路径**：``compute_partition`` 一次都不该被调用。"""
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    from traceview.settings import reset_settings

    reset_settings()
    reset_locks()

    calls: list[str] = []

    def spy(page_key: str, archive_key: str) -> dict:  # pragma: no cover - 不该被调用
        calls.append(archive_key)
        return {"generated_at": "", "source": "recompute", "by_selector": {}}

    monkeypatch.setattr(services_candidates, "compute_partition", spy)
    _seed([_element("#a", [("#a", 90, "id")])])

    result = services_candidates.ensure_candidates(_page_key(), ARCHIVE)

    assert result["source"] == "cached"
    assert calls == [], "缓存命中时不该进计算路径"


# ---------------------------------------------------------------------------
# P2：limit 不许静默丢数据（一律走真实 MCP 入口）
# ---------------------------------------------------------------------------


def test_named_selectors_are_never_truncated(client):
    """★ ``selectors`` 点名时**忽略 limit** —— N 个要么全回、要么全在 missing。

    实测的缺陷（``selectors`` 2 个 + ``limit=1``）：

        returned=1, missing=None
        ★ 'input[data-auto="onClick"]' 既没返回、也没进 missing

    调用方看到 ``returned=1, missing=None`` 会认为"我只问到一个存在的元素"，
    于是以为那个元素没有候选 —— 而它其实有。模型会转而猜或放弃。

    ★ 这条**必须走真实工具入口**：缺陷在 ``routes_mcp`` 的截断那一行，
      store 层根本不涉及 limit。
    """
    _seed(
        [
            _element("#one", [("#one", 90, "id")]),
            _element("#two", [("#two", 90, "id")]),
        ]
    )

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": ["#one", "#two"],
            "limit": 1,
        },
    )

    returned = [item["selector"] for item in result["elements"]]
    missing = result.get("missing") or []
    # 硬要求：点名的每个 selector 都必须出现在"返回"或"missing"里
    assert set(returned) | set(missing) == {"#one", "#two"}, (
        f"有 selector 静默消失了：returned={returned} missing={missing}"
    )
    assert returned == ["#one", "#two"], "点名时不该被 limit 截断"
    assert result["returned"] == 2


@pytest.mark.parametrize("limit", [0, 1, 2, 3, 200])
def test_named_selectors_survive_any_limit(client, limit):
    """★ ``limit`` 取各种值，点名的 3 个元素**一个都不能消失**。

    ★ 参数化到 0/1/N-1/N/上限，因为原测试只测了 0 和 9999 —— **中间值从未
      被测过**，而真实调用用的是默认 40，正好落在中间。
    """
    selectors = ["#s0", "#s1", "#s2"]
    _seed([_element(sel, [(sel, 90, "id")]) for sel in selectors])

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": selectors,
            "limit": limit,
        },
    )

    returned = [item["selector"] for item in result["elements"]]
    missing = result.get("missing") or []
    accounted = set(returned) | set(missing)
    assert accounted == set(selectors), (
        f"limit={limit} 时有 selector 静默消失：returned={returned} missing={missing}"
    )


def test_unnamed_limit_still_truncates(client):
    """★ 不点名时 ``limit`` **照旧生效**（这条防止修复过头）。

    点名的语义是"我列了清单，全给我"；不点名时调用方没有清单，
    "前 N 个"才是它唯一能预期的语义 —— 而那时 ``total`` 会如实给出总数，
    调用方据此知道被截断了。
    """
    _seed([_element(f"#n{i}", [(f"#n{i}", 90, "id")]) for i in range(10)])

    result = _call(client, {"page_key": _page_key(), "archive_key": ARCHIVE, "limit": 3})

    assert result["returned"] == 3
    assert result["total"] == 10, "total 必须如实（它是调用方判断被截断的唯一依据）"
    assert len(result["elements"]) == 3


def test_unnamed_limit_zero_keeps_total(client):
    """``limit=0`` 且不点名 → 空列表但 ``total`` 如实。"""
    _seed([_element("#z0", [("#z0", 90, "id")]), _element("#z1", [("#z1", 90, "id")])])

    result = _call(client, {"page_key": _page_key(), "archive_key": ARCHIVE, "limit": 0})

    assert result["returned"] == 0
    assert result["elements"] == []
    assert result["total"] == 2


def test_too_many_selectors_is_rejected_visibly(client):
    """点名的数量超过闸 → **明确报错**，不是静默截断。

    ★ 为什么需要这道闸：点名忽略 ``limit``，若无上限就等于把
      ``_CANDIDATES_LIMIT_MAX`` 这道"别挤爆上下文"的硬闸整个绕过去。
      闸住"一次能问多少"而不是"能回多少"。

    ★ 报错而不是静默截断：静默截断**正是 P2 这个缺陷本身的形状**。
    """
    from traceview.api.routes_mcp import _CANDIDATES_SELECTORS_MAX

    too_many = [f"#x{i}" for i in range(_CANDIDATES_SELECTORS_MAX + 1)]
    response = client.post(
        "/mcp/ai",
        json={
            "tool": "get_locator_candidates",
            "arguments": {
                "page_key": _page_key(),
                "archive_key": ARCHIVE,
                "selectors": too_many,
            },
        },
    )
    assert response.status_code == 422, response.text


# ---------------------------------------------------------------------------
# P3：两套键下的同一元素可分辨
# ---------------------------------------------------------------------------


def test_same_element_under_both_keys_is_distinguishable(client):
    """★ 同一元素以两种键存在时，每条都带 ``key_kind`` 说明它从哪来。

    两套键并存是**刻意的**（``docs/locator-candidates.md`` §2.2）：``collect`` 键
    与 ``locators.json`` 同串，``recompute`` 键与 ``get_page`` 同串。代价是同一
    元素可能有两条记录、候选不同、``best`` 不同 —— 调用方必须能分辨，
    否则它不知道自己手上这条是"浏览器当时算的"还是"服务端刚算的"。
    """
    # 复算那条（冻结视图 ``sel`` 形态的键）
    _seed(
        [_element('aside[data-auto="callback"]', [("a1", 90, "id"), ("a2", 70, "class")])],
        source="recompute",
    )
    # 上报那条（``stableSelector()`` 形态的键，**同一个元素**）
    _seed([_element("aside.callback-aside", [("b1", 60, "scoped")])], source="collect")

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": ['aside[data-auto="callback"]', "aside.callback-aside"],
        },
    )

    by_selector = {item["selector"]: item for item in result["elements"]}
    assert set(by_selector) == {'aside[data-auto="callback"]', "aside.callback-aside"}

    # ★ 两条都在（不去重：去掉任何一套都会让某一类调用方查不到东西）
    assert by_selector['aside[data-auto="callback"]']["key_kind"] == "recompute"
    assert by_selector["aside.callback-aside"]["key_kind"] == "collect"
    # ★ 两条记录的候选数不同、``best`` 也不同 —— 这就是 §2.2 说的"代价"
    assert len(by_selector['aside[data-auto="callback"]']["candidates"]) == 2
    assert len(by_selector["aside.callback-aside"]["candidates"]) == 1
    assert (
        by_selector['aside[data-auto="callback"]']["best"]["confidence"]
        != by_selector["aside.callback-aside"]["best"]["confidence"]
    )


def test_key_kind_distinguishes_collect_from_recompute(client):
    """``key_kind`` 必须真的区分两条路（不能恒为同一个值）。"""
    _seed([_element("#from-browser", [("x", 90, "id")])], source="collect")
    _seed([_element("#from-server", [("y", 70, "class")])], source="recompute")

    result = _call(client, {"page_key": _page_key(), "archive_key": ARCHIVE})

    kinds = {item["selector"]: item.get("key_kind") for item in result["elements"]}
    assert kinds["#from-browser"] == "collect"
    assert kinds["#from-server"] == "recompute"


def test_key_kind_is_absent_for_legacy_records(client):
    """老文件（没记元素级来源）→ **不带** ``key_kind``，而不是瞎猜一个。

    ★ 为什么不能按分区 ``source`` 回填：分区是合并的，分区 source 只代表
      最后一次写入。回填会把早先那条**错标**成后来的来源 —— 那比"未知"更糟，
      因为调用方无法从"错标"里看出来。
    """
    page_key = _page_key()
    path = layout.page_candidates(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "page_key": page_key,
                "candidates_version": "locator-candidates/1",
                "revision": 1,
                "saved_at": "",
                "by_archive": {
                    ARCHIVE: {
                        "generated_at": "2026-01-01T00:00:00Z",
                        "source": "collect",
                        "by_selector": {
                            "#legacy": {
                                "tag": "div",
                                "text": "",
                                "candidates": [
                                    {"locator": "#legacy", "confidence": 90, "basis": "id"}
                                ],
                            }
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    result = _call(client, {"page_key": page_key, "archive_key": ARCHIVE})

    item = result["elements"][0]
    assert item["selector"] == "#legacy"
    assert "key_kind" not in item, "老文件不该被回填一个猜出来的 key_kind"


def test_collect_merge_preserves_earlier_element_source(client):
    """★ 合并时**早先那条元素的来源不被改写**。

    这正是"元素级 source"存在的理由：分区级 source 会被后来的写入覆盖，
    若只用它，``#first``（collect）在复算并入之后会被错标成 recompute。
    """
    _seed([_element("#first", [("a", 90, "id")])], source="collect")
    _seed([_element("#second", [("b", 70, "class")])], source="recompute")

    result = _call(client, {"page_key": _page_key(), "archive_key": ARCHIVE})

    kinds = {item["selector"]: item.get("key_kind") for item in result["elements"]}
    assert kinds["#first"] == "collect", "早先那条的来源被合并覆盖了"
    assert kinds["#second"] == "recompute"
