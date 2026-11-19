"""t4 复审的 5 条：``selectors`` 入参边界 + ``missing`` 口径 + 文档语义。

全部**走真实 MCP 工具入口**（``POST /mcp/ai``）—— 缺陷都在 ``routes_mcp``
的入参解析与响应组装那一侧，store 层根本不涉及。

| 编号 | 缺陷形状（实测） |
|---|---|
| F1 | 同一 selector × 200 → `returned=200`，响应 111.5 KB（pre-t3 是 40 条 / 9.9 KB） |
| F3 | 300 个 dict → 过滤成空 → **退化成不点名**，回 40 条调用方没问的元素 |
| F5 | `selectors=[]` → `returned=40`（调用方说"要这 0 个"，拿到 40 个） |
| F2 | 点名 130（50 存在 + 80 不存在）→ `missing` 列表 50、`missing_count` 80，30 个两边都没有 |
| F4 | 文档把 `key_kind` 说成"键的形态"，实现记的是"写入路径" |
"""

from __future__ import annotations

import json

import pytest

from traceview.api import services_candidates_store, services_pages
from traceview.api.locks import reset_locks
from traceview.store import layout

HOST = "t4.example.com"
PATTERN = "/v/t4"
ARCHIVE = "ffff7777ffff7777"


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


def _seed(elements: list[dict], *, source: str = "collect") -> None:
    page_key = _page_key()
    part = services_candidates_store.clean_partition(page_key, ARCHIVE, source, elements)
    services_candidates_store.write_partition(page_key, ARCHIVE, part, merge=True)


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


def _call_raw(client, arguments: dict):
    return client.post(
        "/mcp/ai",
        json={"tool": "get_locator_candidates", "arguments": arguments},
    )


# ---------------------------------------------------------------------------
# F1 [medium] 重复项绕过 selectors 上限（t3 引入的回归）
# ---------------------------------------------------------------------------


def test_duplicate_selectors_are_deduped_before_cap(client):
    """★ 同一个 selector × 200 → 去重后只有 1 个问题，只该回 1 条。

    缺陷形状：上限检查在**去重前**数原始条目数，于是 200 个重复项通过检查，
    响应被撑成 200 条同样的元素（实测 111.5 KB，pre-t3 同一请求 9.9 KB）。

    ★ 这是"闸住一次能问多少"被"能回多少"绕过 —— 我自己设计的闸被自己绕过。
    """
    _seed([_element("#dup", [("#dup", 90, "id")])])

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": ["#dup"] * 200,
        },
    )

    assert result["returned"] == 1, "重复项必须先去重，只回 1 条"
    assert [item["selector"] for item in result["elements"]] == ["#dup"]
    assert result["total"] == 1


def test_duplicate_selectors_response_size_is_small(client):
    """★ 体积也要断言 —— 只看 ``returned`` 抓不到"响应被撑大"这个危害。

    缺陷时响应是 ~111 KB；去重后应当是一个正常的小响应。
    阈值取 4 KB：远高于 1 条元素的真实体积，远低于 200 条的 111 KB。
    """
    _seed([_element("#dup", [("#dup", 90, "id")])])

    response = _call_raw(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": ["#dup"] * 200,
        },
    )
    assert response.status_code == 200
    body = response.content
    assert len(body) < 4096, f"响应 {len(body) / 1024:.1f} KB —— 重复项把响应撑大了"


def test_dedup_preserves_order(client):
    """★ 去重必须**保序**（``by_selector`` 的顺序语义是"页面从上到下"）。

    ★ 用 ``dict.fromkeys`` 而不是 ``set``：后者会把顺序打乱，
      而顺序是调用方读"页面从上到下"的唯一依据。
    """
    _seed(
        [
            _element("#a", [("#a", 90, "id")]),
            _element("#b", [("#b", 90, "id")]),
            _element("#c", [("#c", 90, "id")]),
        ]
    )

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            # 打乱的顺序 + 重复：去重后应保留**首次出现**的次序
            "selectors": ["#c", "#a", "#c", "#b", "#a"],
        },
    )

    assert [item["selector"] for item in result["elements"]] == ["#c", "#a", "#b"]


def test_dedup_happens_before_cap_so_duplicates_do_not_trip_it(client):
    """★ 去重必须在**上限检查之前**：重复 200 次不该被当成"问了 200 个"。

    ★ 否则等于"用一个过严的方式挡住了本来只有一个问题的输入" —— 调用方会
      收到一条与实际内容不符的错误（"最多 200 个"），而它只问了 1 个。
    """
    _seed([_element("#one", [("#one", 90, "id")])])

    response = _call_raw(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            # 恰好等于上限的重复次数：去重后是 1，不该报错
            "selectors": ["#one"] * 200,
        },
    )
    assert response.status_code == 200, response.text


# ---------------------------------------------------------------------------
# F3 [medium] 非字符串清单被静默忽略并退化成"不点名"
# ---------------------------------------------------------------------------


def test_non_string_selectors_are_rejected_not_ignored(client):
    """★ ``selectors`` 里有非字符串 → **明确 422**，不能静默过滤。

    缺陷形状：300 个 dict 被 ``isinstance(x, str)`` 过滤成空列表，于是
    ``selectors or list(by_selector)`` 退化成**全量** —— 调用方问的是它自己给的
    300 个东西，拿回的是 40 个它**没问**的元素。

    这与 P2 立的"不许静默改写调用方意图"是同一条原则。
    """
    _seed([_element(f"#e{i}", [(f"#e{i}", 90, "id")]) for i in range(5)])

    response = _call_raw(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": [{"sel": "#e0"}] * 300,
        },
    )

    assert response.status_code == 422, f"必须 422，实际 {response.status_code}"
    detail = json.dumps(response.json(), ensure_ascii=False)
    assert "selectors" in detail


@pytest.mark.parametrize(
    "bad_item",
    [{"sel": "#a"}, 123, None, True, "", ["#a"]],
    ids=["dict", "int", "None", "bool", "empty-str", "list"],
)
def test_each_kind_of_bad_selector_is_rejected(client, bad_item):
    """各种非字符串（含空串）都要报错，一个都不能被静默丢掉。"""
    _seed([_element("#a", [("#a", 90, "id")])])

    response = _call_raw(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": ["#a", bad_item],
        },
    )
    assert response.status_code == 422, f"{bad_item!r} 被静默接受了：{response.text}"


def test_omitting_selectors_still_means_all(client):
    """★ 只有**不传** ``selectors`` 才是不点名（回全量）。"""
    _seed([_element(f"#n{i}", [(f"#n{i}", 90, "id")]) for i in range(3)])

    result = _call(client, {"page_key": _page_key(), "archive_key": ARCHIVE})

    assert result["returned"] == 3
    assert result["total"] == 3


# ---------------------------------------------------------------------------
# F5 [low] selectors=[] 等同"不点名"
# ---------------------------------------------------------------------------


def test_explicit_empty_selectors_returns_empty(client):
    """★ 显式空清单 = "我要这 0 个" → **回 0 个**，不是全量。

    缺陷形状：``selectors=[]`` → ``returned=40, total=124``。
    调用方说"我要这 0 个"，得到 40 个 —— 它的意图被静默改写了。

    ★ 根因与 F3 同源：``selectors or list(by_selector)`` 里的 ``or`` 把
      "空"与"没给"当成同一件事。
    """
    _seed([_element(f"#z{i}", [(f"#z{i}", 90, "id")]) for i in range(5)])

    result = _call(
        client,
        {"page_key": _page_key(), "archive_key": ARCHIVE, "selectors": []},
    )

    assert result["returned"] == 0, "显式空清单必须回 0 条"
    assert result["elements"] == []
    assert result["total"] == 0, "total 也必须是 0（你问了 0 个，不是整份分区条数）"


def test_empty_selectors_is_distinguishable_from_omitted(client):
    """★ 空清单与不传**必须**有不同结果（这条钉住三态判据）。"""
    _seed([_element("#x", [("#x", 90, "id")]), _element("#y", [("#y", 90, "id")])])

    omitted = _call(client, {"page_key": _page_key(), "archive_key": ARCHIVE})
    explicit = _call(
        client, {"page_key": _page_key(), "archive_key": ARCHIVE, "selectors": []}
    )

    assert omitted["returned"] == 2
    assert explicit["returned"] == 0
    assert omitted["returned"] != explicit["returned"]


# ---------------------------------------------------------------------------
# F2 [low] missing[:50] 与 missing_count 口径不一
# ---------------------------------------------------------------------------


def test_missing_list_matches_missing_count(client):
    """★ ``missing`` 列表长度必须等于 ``missing_count``（一个口径）。

    缺陷形状：点名 130（50 存在 + 80 不存在）→ ``missing`` 只回 50 条、
    ``missing_count`` 是 80，于是 30 个 selector **既不在 elements 也不在
    missing 列表**里。调用方得自己拿清单算差集才能发现。

    ★ 现在能放心回全量：``_CANDIDATES_SELECTORS_MAX = 200`` 已兜住体积。
    """
    present = [f"#p{i}" for i in range(50)]
    _seed([_element(sel, [(sel, 90, "id")]) for sel in present])
    absent = [f"#absent{i}" for i in range(80)]

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": present + absent,
        },
    )

    assert result["returned"] == 50
    assert result["missing_count"] == 80
    assert len(result["missing"]) == 80, (
        f"missing 列表 {len(result['missing'])} 条、missing_count "
        f"{result['missing_count']} —— 两个口径必须一致"
    )
    # 最强的断言：点名的每个 selector 都必须能被归到"返回"或"missing"
    accounted = {item["selector"] for item in result["elements"]} | set(result["missing"])
    assert accounted == set(present) | set(absent)


def test_missing_and_elements_partition_the_named_set(client):
    """点名的集合必须被 `elements` ∪ `missing` **完整划分**（不重不漏）。"""
    found = ["#f0", "#f1"]
    not_found = ["#nf0", "#nf1", "#nf2"]
    _seed([_element(sel, [(sel, 90, "id")]) for sel in found])

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": found + not_found,
        },
    )

    returned = {item["selector"] for item in result["elements"]}
    missing = set(result["missing"])
    assert returned == set(found)
    assert missing == set(not_found)
    assert not (returned & missing), "同一条不能既返回又 missing"


# ---------------------------------------------------------------------------
# F4 [low] 文档 key_kind 的语义（代码侧只能断言"记的是写入路径"）
# ---------------------------------------------------------------------------


def test_key_kind_records_write_path_not_key_shape(client):
    """★ ``key_kind`` 记的是**写入路径**，不是键的形态。

    verifier 给的反例：一个 **view-sel 形态**的键（`#first-loading`，简单 id，
    两套生成器都会产出同一个字符串）以 ``source=collect`` 写入 →
    ``key_kind == 'collect'``，而它看起来像 recompute 键。

    这条测试的价值：它把"两者不等价"这件事钉成**可执行**的，而不是只写在文档里
    （文档已经改成"来源 / 写入路径"并写明什么情况下不重合）。
    """
    # 简单 id 形态：两套生成器产出的字符串相同，但写入路径是 collect
    _seed([_element("#first-loading", [("#first-loading", 90, "id")])], source="collect")

    result = _call(
        client,
        {
            "page_key": _page_key(),
            "archive_key": ARCHIVE,
            "selectors": ["#first-loading"],
        },
    )

    item = result["elements"][0]
    assert item["key_kind"] == "collect", (
        "key_kind 必须是写入路径（collect），不能按键的形态推断"
    )
    # 而这个键的形态看起来是"view sel 那种简单 id"—— 说明两者不可互推
    assert item["selector"] == "#first-loading"
