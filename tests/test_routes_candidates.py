"""``POST/GET /api/pages/{pk}/candidates`` 的形状与错误码。

这一层只做三件事：校验参数 → 调 service → 返回。所以断言集中在**契约**上：

- POST 收什么、回什么、遇到坏输入是 422 还是 200（**不猜**）；
- GET 给 archive_key 与不给 archive_key 返回**两种形状**；
- 两个端点都**不碰** ``locators.json`` / ``regions.json``（硬约束）。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_pages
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


def _manifest(archive_key: str, *, created: str = "2026-01-01T00:00:00Z") -> dict:
    return {
        "archive_key": archive_key,
        "label": archive_key,
        "host": HOST,
        "path_pattern": PATTERN,
        "created_at": created,
        "viewport_w": 1000,
        "viewport_h": 800,
        "resource_count": 0,
        "missing_resource_count": 0,
    }


def _write_archive(archive_key: str, *, created: str = "2026-01-01T00:00:00Z") -> None:
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps(_manifest(archive_key, created=created), ensure_ascii=False),
        encoding="utf-8",
    )
    layout.archive_html(archive_key).write_text(
        "<!doctype html><html><body>x</body></html>", encoding="utf-8"
    )


@pytest.fixture()
def page(client):
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A)
    _write_archive(ARCHIVE_B, created="2026-02-01T00:00:00Z")
    return PAGE_KEY


def _body(**overrides) -> dict:
    body = {
        "archive_key": ARCHIVE_A,
        "source": "collect",
        "elements": [
            {
                "selector": "#uniq",
                "tag": "div",
                "text": "示例",
                "candidates": [
                    {"locator": "#uniq", "confidence": 90, "basis": "id", "why": "唯一 id"}
                ],
            }
        ],
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# POST
# ---------------------------------------------------------------------------


def test_post_stores_and_returns_counts(client, page):
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body())
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["page_key"] == PAGE_KEY
    assert payload["archive_key"] == ARCHIVE_A
    assert payload["source"] == "collect"
    assert payload["stored"] == 1
    assert payload["revision"] == 1
    assert payload["saved_at"]


def test_post_does_not_touch_locators_or_regions(client, page):
    """★ 硬约束：两个端点都**不写** ``locators.json`` / ``regions.json``。

    ★ 断言"文件根本不存在"而不是"内容没变"：第一次上报之前这两份文件本来
      就不存在（页面刚建）。它们若被创建，就是"顺手写入正式层"的证据。
    """
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body())
    assert not layout.page_locators(PAGE_KEY).exists()
    assert not layout.page_regions(PAGE_KEY).exists()


def test_post_accepts_empty_elements(client, page):
    """空 ``elements`` → 200 且存一个空分区。

    ★ 一次采集可能"全是重复元素"整批丢掉（``Pages.tsx`` 的 ``fresh.length === 0``
      分支），那时没有新元素要上报 —— 但**不该**因此报错。上报是尽力而为的
      附加动作，不是一次事务。
    """
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body(elements=[]))
    assert response.status_code == 200, response.text
    assert response.json()["stored"] == 0


def test_post_rejects_missing_archive_key(client, page):
    """``archive_key`` 缺失 → 422（Pydantic ``min_length=1``）。

    ★ 必填的理由：候选是"这一屏上这个元素的写法"，换一屏就是另一组。给默认值会
      让"在任何快照上采集都写到同一个分区"。
    """
    body = _body()
    body.pop("archive_key")
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=body)
    assert response.status_code == 422


def test_post_rejects_unknown_source(client, page):
    """``source`` 只收 ``collect``；``recompute`` 由服务端自己写。"""
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body(source="recompute"))
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["error"] == "bad_arguments"
    assert detail["argument"] == "source"


def test_post_rejects_confidence_out_of_range(client, page):
    """``confidence`` 越界 → 422（Pydantic ``ge/le``）。

    ★ 这里与 store 的 ``clean_candidates`` 分工不同：HTTP 层对**显式给定的**
      越界值报 422（调用方写错了），store 层对夹取负责（防御性）。两层都不猜。
    """
    body = _body()
    body["elements"][0]["candidates"][0]["confidence"] = 500
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=body)
    assert response.status_code == 422


def test_post_rejects_empty_locator(client, page):
    body = _body()
    body["elements"][0]["candidates"][0]["locator"] = ""
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=body)
    assert response.status_code == 422


def test_post_rejects_unknown_page(client, page):
    response = client.post("/api/pages/nosuchpage/candidates", json=_body())
    assert response.status_code == 404


def test_post_rejects_unsafe_archive_key(client, page):
    """归档 key 必须过 ``_safe``（与其它端点同一判据）—— 不允许路径分隔符。"""
    response = client.post(
        f"/api/pages/{PAGE_KEY}/candidates", json=_body(archive_key="../escape")
    )
    assert response.status_code == 404


def test_post_merges_by_selector_within_same_archive(client, page):
    """同一归档重报 → **按 selector 合并**：新键追加、同键替换。

    ★ 契约在 R2 之后变了（原来整分区覆盖），但这条测试**原来想守的东西没变**：
      "同一归档反复上报不该无限累加"。判据从"整个分区只剩这一条"变成
      "同一个 selector 只有一条、不同 selector 各占一条"。

    ★ 为什么必须改成合并：前端 ``Pages.tsx`` 每次保存**只上报当前 1 个元素**。
      整分区覆盖会让"采 10 条存 10 次 → 只剩最后 1 条有候选"，而工具照常
      200、数量也"非零"，看不出任何异常。真实缺陷就是这么发生的。
    """
    first = _body()
    first["elements"][0]["selector"] = "#uniq"
    first["elements"][0]["candidates"][0]["locator"] = "#uniq"
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=first)

    # 上报另一个元素 → 两条都在（这是 R2 的修复点）
    second = _body()
    second["elements"][0]["selector"] = "#other"
    second["elements"][0]["candidates"][0]["locator"] = "#other"
    response = client.post(f"/api/pages/{PAGE_KEY}/candidates", json=second)
    assert response.status_code == 200
    data = json.loads(layout.page_candidates(PAGE_KEY).read_text(encoding="utf-8"))
    assert list(data["by_archive"][ARCHIVE_A]["by_selector"]) == ["#uniq", "#other"]

    # 重报**同一个** selector → 替换，不是变成两条
    third = _body()
    third["elements"][0]["selector"] = "#uniq"
    third["elements"][0]["candidates"][0]["locator"] = "#uniq-v2"
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=third)
    data = json.loads(layout.page_candidates(PAGE_KEY).read_text(encoding="utf-8"))
    by_selector = data["by_archive"][ARCHIVE_A]["by_selector"]
    assert list(by_selector) == ["#uniq", "#other"], "同键不能被追加成两条"
    assert by_selector["#uniq"]["candidates"][0]["locator"] == "#uniq-v2"


def test_post_different_archive_keeps_both_partitions(client, page):
    """不同归档各占一个分区（合并只发生在**同一分区内**）。"""
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body())
    other = _body(archive_key=ARCHIVE_B)
    other["elements"][0]["selector"] = "#in-b"
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=other)

    data = json.loads(layout.page_candidates(PAGE_KEY).read_text(encoding="utf-8"))
    assert set(data["by_archive"]) == {ARCHIVE_A, ARCHIVE_B}
    assert list(data["by_archive"][ARCHIVE_A]["by_selector"]) == ["#uniq"]
    assert list(data["by_archive"][ARCHIVE_B]["by_selector"]) == ["#in-b"]


# ---------------------------------------------------------------------------
# GET
# ---------------------------------------------------------------------------


def test_get_without_archive_returns_partition_index(client, page):
    """不给 ``archive_key`` → **分区索引**（不是某一份候选）。

    ★ 不"猜最新归档"：猜一个会让调用方拿到一批与自己问的快照无关的候选，
      而且看起来完全正常。索引列出哪些归档有候选，让调用方自己挑。
    """
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body())
    response = client.get(f"/api/pages/{PAGE_KEY}/candidates")
    assert response.status_code == 200
    payload = response.json()
    assert payload["archive_key"] == ""
    rows = payload["partitions"]
    assert len(rows) == 1
    assert rows[0]["archive_key"] == ARCHIVE_A
    assert rows[0]["element_count"] == 1
    assert rows[0]["source"] == "collect"
    # ★ 索引里**不能**有候选全文（会让响应膨胀一个数量级）
    assert "by_selector" not in rows[0]


def test_get_with_archive_returns_partition_and_source(client, page):
    client.post(f"/api/pages/{PAGE_KEY}/candidates", json=_body())
    response = client.get(f"/api/pages/{PAGE_KEY}/candidates?archive_key={ARCHIVE_A}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "cached"
    assert payload["partition_source"] == "collect"
    assert payload["generated_at"]
    entry = payload["by_selector"]["#uniq"]
    assert entry["tag"] == "div"
    assert entry["candidates"][0]["locator"] == "#uniq"


def test_get_recomputes_when_never_reported(client, page):
    """从没上报过 → 复算（``source == "recompute"``）。

    ★ 这是"后端复算兜底"的可观察证据。这个夹具的归档没有 ``view.json.gz``，
      所以复算结果必为空 —— 断言的是**流程**走了复算，而不是候选内容。
    """
    response = client.get(f"/api/pages/{PAGE_KEY}/candidates?archive_key={ARCHIVE_A}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "recompute"
    assert payload["by_selector"] == {}


def test_get_rejects_unknown_page(client, page):
    response = client.get("/api/pages/nosuchpage/candidates")
    assert response.status_code == 404


def test_get_does_not_create_formal_layer(client, page):
    """GET 也不写正式层（复算只读 locators.json）。"""
    client.get(f"/api/pages/{PAGE_KEY}/candidates?archive_key={ARCHIVE_A}")
    assert not layout.page_locators(PAGE_KEY).exists()
    assert not layout.page_regions(PAGE_KEY).exists()


def test_get_corrupt_file_is_404_with_page_key(client, page):
    """损坏的候选文件 → 404 且说清哪一页（不是 500）。"""
    path = layout.page_candidates(PAGE_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    response = client.get(f"/api/pages/{PAGE_KEY}/candidates?archive_key={ARCHIVE_A}")
    assert response.status_code == 404
    assert PAGE_KEY in str(response.json()["detail"])
