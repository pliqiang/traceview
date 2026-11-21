"""``get_locator_candidates`` 这个 MCP 工具。

这一层要钉住的东西与路由层不同：MCP 的响应直接计入 AI 上下文，所以

- **形状**（``page_key`` / ``archive_key`` / ``source`` / ``generated_at`` /
  ``returned`` / ``total`` / ``elements[]{selector,tag,text,candidates,best}``）
  是契约，少一个字段调用方就得猜；
- **``selectors`` 留空 = 全部**，给了就只回这些，求不到的进 ``missing``
  （**绝不造一条假候选**）；
- ``limit`` 默认 40、上限 200 —— 它是"别挤爆上下文"的硬闸；
- **不改任何既有工具的形状**（``get_page`` / ``list_pages`` 一字不动）。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_candidates_store, services_pages
from traceview.store import layout

HOST = "console.example.com"
PATTERN = "/v/list/:id"
PAGE_KEY = services_pages.page_key_for(HOST, PATTERN)
ARCHIVE_A = "aaaa1111aaaa1111"
ARCHIVE_B = "bbbb2222bbbb2222"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")
    monkeypatch.delenv("TRACEVIEW_IMPORT_ROOT", raising=False)

    from traceview.settings import reset_settings
    from traceview.store import db

    reset_settings()
    db.close()
    from traceview.api.locks import reset_locks

    reset_locks()

    from starlette.testclient import TestClient

    from traceview.app import create_app

    try:
        with TestClient(create_app()) as c:
            yield c
    finally:
        db.close()
        reset_settings()


def _write_archive(archive_key: str, *, created: str = "2026-01-01T00:00:00Z") -> None:
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "label": archive_key,
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": created,
                "viewport_w": 1000,
                "viewport_h": 800,
                "resource_count": 0,
                "missing_resource_count": 0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    layout.archive_html(archive_key).write_text(
        "<!doctype html><html><body>x</body></html>", encoding="utf-8"
    )


def _seed(page_key: str, archive_key: str, elements: list[dict], *, source: str = "collect") -> None:
    part = services_candidates_store.clean_partition(page_key, archive_key, source, elements)
    services_candidates_store.write_partition(page_key, archive_key, part)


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


@pytest.fixture()
def page_with_candidates(client):
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A)
    _write_archive(ARCHIVE_B, created="2026-02-01T00:00:00Z")
    _seed(
        PAGE_KEY,
        ARCHIVE_A,
        [
            _element("#a", [(".a", 70, "class"), ("#a", 90, "id")]),
            _element("#b", [("div.b", 70, "class")]),
        ],
    )
    _seed(PAGE_KEY, ARCHIVE_B, [_element("#only-b", [("#only-b", 90, "id")])])
    return PAGE_KEY


def _call(client, arguments: dict) -> dict:
    response = client.post("/mcp/ai", json={"tool": "get_locator_candidates", "arguments": arguments})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    return payload["result"]


# ---------------------------------------------------------------------------
# 形状
# ---------------------------------------------------------------------------


def test_tool_is_registered_with_read_tier(client):
    """工具出现在 ``tools/list`` 里，且档位是 ``read``。"""
    listing = client.get("/mcp/ai").json()
    tool = next(item for item in listing["tools"] if item["name"] == "get_locator_candidates")
    assert tool["tier"] == "read"
    assert tool["inputSchema"]["required"] == ["page_key"]
    assert tool["inputSchema"]["properties"]["limit"]["default"] == 40


def test_response_shape_is_complete(client, page_with_candidates):
    """响应字段一个不少（少一个调用方就得猜）。"""
    result = _call(client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A})
    assert set(result) >= {
        "page_key",
        "archive_key",
        "source",
        "generated_at",
        "returned",
        "total",
        "elements",
    }
    assert result["page_key"] == page_with_candidates
    assert result["archive_key"] == ARCHIVE_A
    assert result["source"] == "cached"
    assert result["returned"] == 2
    assert result["total"] == 2
    element = result["elements"][0]
    assert set(element) >= {"selector", "tag", "text", "candidates", "best"}
    assert element["selector"] == "#a"
    assert set(element["candidates"][0]) == {"locator", "confidence", "basis", "why"}


def test_best_is_highest_confidence(client, page_with_candidates):
    """``best`` = 置信度最高那条（方便直接取用）。"""
    result = _call(client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A})
    element = next(item for item in result["elements"] if item["selector"] == "#a")
    assert element["best"]["locator"] == "#a"
    assert element["best"]["confidence"] == 90


def test_best_follows_list_order_on_ties(client, page_with_candidates):
    """同分时 ``best`` 是**列表里靠前**的那条（不重新排序）。

    ★ 重新排会让"``elements[0].candidates[0]``"与 ``best`` 不同 —— 那种不一致
      最难解释（调用方会以为其中一个是错的）。
    """
    _seed(
        PAGE_KEY,
        ARCHIVE_A,
        [_element("#tie", [(".tie-a", 70, "class"), (".tie-b", 70, "class")])],
    )
    result = _call(client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A})
    element = next(item for item in result["elements"] if item["selector"] == "#tie")
    assert element["best"]["locator"] == element["candidates"][0]["locator"]


# ---------------------------------------------------------------------------
# selectors / limit
# ---------------------------------------------------------------------------


def test_selectors_empty_returns_all_in_document_order(client, page_with_candidates):
    """``selectors`` 留空 = 该归档全部，且**保序**（写入顺序 = 文档序）。"""
    result = _call(client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A})
    assert [item["selector"] for item in result["elements"]] == ["#a", "#b"]


def test_selectors_filter_in_requested_order(client, page_with_candidates):
    """给了 ``selectors`` 就按**请求顺序**只回这些。"""
    result = _call(
        client,
        {
            "page_key": page_with_candidates,
            "archive_key": ARCHIVE_A,
            "selectors": ["#b", "#a"],
        },
    )
    assert [item["selector"] for item in result["elements"]] == ["#b", "#a"]
    assert result["total"] == 2


def test_unknown_selector_is_reported_in_missing_not_faked(client, page_with_candidates):
    """★ 求不到的 selector 进 ``missing``，**绝不造一条假候选**。

    ★ 静默跳过会让调用方以为"我问的都算过了"。而造一条假候选会换来一个恒亮的
      绿勾（``docs/dom-regions.md`` §6.4.2）。
    """
    result = _call(
        client,
        {
            "page_key": page_with_candidates,
            "archive_key": ARCHIVE_A,
            "selectors": ["#nope", "#a"],
        },
    )
    assert [item["selector"] for item in result["elements"]] == ["#a"]
    assert result["missing"] == ["#nope"]
    assert result["missing_count"] == 1


def test_limit_defaults_to_40_and_caps_at_200(client, page_with_candidates):
    """``limit`` 默认 40、上限 200。

    ★ 上限是硬闸，不是"建议值"：真实分区可能有几百个元素（
      ``MAX_ELEMENTS_PER_PUT = 512``），全给会挤爆上下文。
    """
    many = [_element(f"#e{i}", [(f"#e{i}", 90, "id")]) for i in range(60)]
    _seed(PAGE_KEY, ARCHIVE_A, many)
    result = _call(client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A})
    assert result["returned"] == 40
    assert result["total"] == 60
    assert len(result["elements"]) == 40

    capped = _call(
        client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A, "limit": 9999}
    )
    assert capped["returned"] == 60, "上限 200 大于实际条数时按实际条数回"

    _seed(PAGE_KEY, ARCHIVE_A, [_element(f"#h{i}", [(f"#h{i}", 90, "id")]) for i in range(300)])
    hard = _call(
        client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A, "limit": 9999}
    )
    assert hard["returned"] == 200, "上限必须是 200"


def test_limit_zero_returns_nothing_but_keeps_total(client, page_with_candidates):
    """``limit=0`` → 空列表但 ``total`` 如实（不是"没有数据"）。"""
    result = _call(
        client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A, "limit": 0}
    )
    assert result["returned"] == 0
    assert result["elements"] == []
    assert result["total"] == 2


# ---------------------------------------------------------------------------
# archive_key 留空 / 复算
# ---------------------------------------------------------------------------


def test_archive_key_blank_picks_latest_archive(client, page_with_candidates):
    """``archive_key`` 留空 → **明确**取这一页最新的归档（不是把空串往下传）。

    ★ 空串会让下层无从判断该读哪一份分区（候选是"这一屏上这个元素的写法"）。
    """
    result = _call(client, {"page_key": page_with_candidates})
    assert result["archive_key"] == ARCHIVE_B
    assert [item["selector"] for item in result["elements"]] == ["#only-b"]


def test_blank_archive_key_with_no_archives_reports_why(client):
    """页面没有任何归档 → ``source=none`` + ``why=no_archive``（说得清，不报错）。

    ★ 这不是失败：一个刚建好、还没归档快照的页面就是没有候选。用 5xx 表示
      会让调用方以为工具坏了。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    result = _call(client, {"page_key": PAGE_KEY})
    assert result["source"] == "none"
    assert result["why"] == "no_archive"
    assert result["returned"] == 0
    assert result["elements"] == []


def test_recompute_source_is_reported(client):
    """从没上报过 → ``source=recompute``（复算兜底的可观察证据）。"""
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A)
    result = _call(client, {"page_key": PAGE_KEY, "archive_key": ARCHIVE_A})
    assert result["source"] == "recompute"
    assert result["returned"] == 0


def test_no_view_is_reported_distinctly(client):
    """归档没有冻结视图 → ``why=no_view``（与"元素求不到"分开）。

    ★ 这两件事对调用方的含义完全不同：前者是"归档不完整，换个归档试试"，
      后者是"这一屏真的没有这些元素"。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    layout.archive_dir(ARCHIVE_A).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(ARCHIVE_A).write_text(
        json.dumps(
            {
                "archive_key": ARCHIVE_A,
                "label": ARCHIVE_A,
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": "2026-01-01T00:00:00Z",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = _call(client, {"page_key": PAGE_KEY, "archive_key": ARCHIVE_A})
    assert result["why"] == "no_view"
    assert "view.json.gz" in result["detail"]


# ---------------------------------------------------------------------------
# 参数校验 / 不变量
# ---------------------------------------------------------------------------


def test_missing_page_key_is_422(client):
    response = client.post("/mcp/ai", json={"tool": "get_locator_candidates", "arguments": {}})
    assert response.status_code == 422
    assert response.json()["detail"]["argument"] == "page_key"


def test_selectors_must_be_array(client, page_with_candidates):
    response = client.post(
        "/mcp/ai",
        json={
            "tool": "get_locator_candidates",
            "arguments": {"page_key": page_with_candidates, "selectors": "#a"},
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["argument"] == "selectors"


def test_unknown_page_is_404(client):
    response = client.post(
        "/mcp/ai",
        json={"tool": "get_locator_candidates", "arguments": {"page_key": "nosuchpage"}},
    )
    assert response.status_code == 404


def test_tool_does_not_mutate_locators_or_regions(client, page_with_candidates):
    """★ 这个工具是只读的：不改 ``locators.json`` / ``regions.json``。

    ★ 它**会**在非正式层写回复算结果，那是设计的一部分（见档位注释）；
      但正式层一行都不能动。
    """
    _call(client, {"page_key": page_with_candidates, "archive_key": ARCHIVE_A})
    assert not layout.page_locators(PAGE_KEY).exists()
    assert not layout.page_regions(PAGE_KEY).exists()


def test_existing_tools_unchanged(client, page_with_candidates):
    """★ ``get_page`` / ``list_pages`` 的形状**一字不动**（硬约束）。

    ★ 断言的是"新工具没有顺手往别人的响应里塞东西"：``get_page`` 的顶层键集合
      必须与它自己的契约一致，不能因为候选层而多出一个 ``candidates`` 字段。
    """
    page_result = _call(client, {"page_key": page_with_candidates})
    assert "candidates" not in page_result
    assert "by_selector" not in page_result

    response = client.post("/mcp/ai", json={"tool": "get_page", "arguments": {"page_key": PAGE_KEY}})
    assert response.status_code == 200, response.text
    body = response.json()["result"]
    assert "candidates" not in body
    assert set(body) >= {"page_key", "url", "dom", "regions", "archives"}

    listing = client.get("/mcp/ai").json()
    names = [item["name"] for item in listing["tools"]]
    assert "get_locator_candidates" in names
    assert "verify_locators" in names
    # 既有 13 个工具一个不少（本轮新增 verify_locators）
    assert len(names) == 14
