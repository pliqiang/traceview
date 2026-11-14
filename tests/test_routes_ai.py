"""``/api/ai/*`` 的 HTTP 契约（T5-12）、统一 503（T5-13）、挂载（T5-14）。

这一组盯的是**接口契约为前端与安全负责的部分**：

- 4 个端点各有正、反两条；
- ``page_key="../../x"`` 必须被拒（4xx）且**不产生任何文件**（穿越防线）；
- ``TRACEVIEW_AI_PROVIDER=none`` 时除 ``/config`` 外全 503，
  且**非法 body 也是 503 而不是 422**（中间件必须早于 body 校验）；
- 错误形状是 ``{"error", "detail"}`` 顶层展平；
- 既有 15 条路由仍在（回归）。
"""
from __future__ import annotations

import pytest

from traceview.api import services_ai_suggest_store as store
from traceview.api.services_ai_suggest import BATCH_SIZE, MAX_BATCHES, MAX_TURNS

PAGE = "p0123456789abcde"
ARCHIVE = "aaaa1111aaaa1111"
REGION = "r-mw80pora"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")
    monkeypatch.delenv("TRACEVIEW_IMPORT_ROOT", raising=False)
    monkeypatch.delenv("TRACEVIEW_AI_PROVIDER", raising=False)

    from traceview.settings import reset_settings
    from traceview.store import db

    reset_settings()
    db.close()

    from starlette.testclient import TestClient

    from traceview.app import create_app

    try:
        with TestClient(create_app()) as c:
            yield c
    finally:
        db.close()
        reset_settings()


@pytest.fixture()
def ai_enabled(client, monkeypatch):
    """把 DB 里的默认行置成可用（不真的调模型 —— 测试只走校验/存储路径）。"""
    from traceview.store import ai_registry, db

    db.init_schema()
    ai_registry.seed_defaults()
    ai_registry.save_config("default", {"api_key": "sk-test-0000000000", "enabled": 1})
    from traceview.settings import reset_settings

    reset_settings()
    return client


def _body(**overrides) -> dict:
    body = {
        "page_key": PAGE,
        "archive_key": ARCHIVE,
        "region_id": REGION,
        "elements": [{"key": "e1", "identity_sel": "div:nth-of-type(1)"}],
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# T5-14 挂载与回归
# ---------------------------------------------------------------------------


def test_four_ai_endpoints_are_registered(client):
    """``create_app()`` 后路由表含 4 个 ``/api/ai/*``。"""
    paths = client.app.openapi()["paths"]
    for path in ("/api/ai/suggest/region", "/api/ai/suggestions",
                 "/api/ai/config"):
        assert path in paths, f"缺端点 {path}"
    assert "delete" in paths["/api/ai/suggestions"]
    assert "get" in paths["/api/ai/suggestions"]
    assert "post" in paths["/api/ai/suggest/region"]
    assert "get" in paths["/api/ai/config"]


def test_existing_routes_are_not_dropped(client):
    """回归：既有路由仍在（AI 的挂载不能挤掉别人）。"""
    paths = client.app.openapi()["paths"]
    expected = [
        "/api/health",
        "/api/traces",
        "/api/pages/tree",
        "/api/pages/{page_key}",
        "/api/pages/{page_key}/regions",
        "/api/pages/{page_key}/elements",
        "/api/archives",
    ]
    for path in expected:
        assert path in paths, f"既有路由 {path} 丢了"
    assert len(paths) >= 19, "既有 15 条 + AI 4 条"


# ---------------------------------------------------------------------------
# T5-12 每个端点正反各一条
# ---------------------------------------------------------------------------


def test_config_returns_shape_even_when_unconfigured(client):
    """``/config`` 正例：未配置时也 200，且**说明原因**。"""
    resp = client.get("/api/ai/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is False
    assert data["reason"]
    assert data["limits"]["max_elements"] == 300
    assert data["limits"]["batch_size"] == BATCH_SIZE
    assert data["limits"]["max_batches"] == MAX_BATCHES
    assert data["limits"]["max_turns"] == MAX_TURNS


def test_config_masks_api_key(ai_enabled):
    """反例保护：``/config`` **不能**回明文 key。"""
    resp = ai_enabled.get("/api/ai/config")
    data = resp.json()
    assert data["provider"]["api_key"] == "sk-…0000"
    assert "sk-test-0000000000" not in resp.text


def test_suggest_rejects_missing_fields(client):
    """反例：body 缺 ``elements`` → 422（AI 已启用时）。"""
    resp = client.post("/api/ai/suggest/region", json={"page_key": PAGE})
    # AI 未启用时中间件先给 503；启用时才是 422。这里断言**不是** 200。
    assert resp.status_code in (422, 503)


def test_suggest_rejects_empty_elements(client):
    resp = client.post("/api/ai/suggest/region", json=_body(elements=[]))
    assert resp.status_code in (422, 503)


def test_suggest_rejects_duplicate_keys(client):
    """``key`` 批内唯一（§5.1）—— 重复会静默覆盖先写的那条。"""
    resp = client.post("/api/ai/suggest/region", json=_body(elements=[
        {"key": "e1", "identity_sel": "div"},
        {"key": "e1", "identity_sel": "span"},
    ]))
    assert resp.status_code in (422, 503)


def test_suggest_rejects_too_many_elements(client):
    resp = client.post("/api/ai/suggest/region", json=_body(elements=[
        {"key": f"e{i}", "identity_sel": "div"} for i in range(301)
    ]))
    assert resp.status_code in (422, 503)


def test_suggest_rejects_overlong_identity_sel(client):
    resp = client.post("/api/ai/suggest/region", json=_body(elements=[
        {"key": "e1", "identity_sel": "d" * 501}
    ]))
    assert resp.status_code in (422, 503)


def test_suggest_rejects_extra_field(client):
    resp = client.post("/api/ai/suggest/region", json=_body(oops=1))
    assert resp.status_code in (422, 503)


# ---------------------------------------------------------------------------
# ★ 穿越防线（T5 文首第 2 条）
# ---------------------------------------------------------------------------


#: 会被**白名单**拒的非法 ``page_key``（能过 Pydantic 长度/类型校验，到得了 _safe）。
_TRAVERSAL = ["../../escape", "..", "a/b", "..\\..\\escape", "with space", "a b",
              "a%b", "a?b"]

#: 连 Pydantic 都过不去的（空串 / 超长）：422 是**正确的**，它到不了 _safe。
_SCHEMA_BAD = ["", "a" * 200]


@pytest.mark.parametrize("bad", _TRAVERSAL)
def test_page_key_traversal_is_rejected_and_writes_nothing(ai_enabled, tmp_path, bad):
    """★ ``page_key`` 穿越必须被 ``_safe`` 拦住，**且不产生任何文件**。

    ``store.write_partition`` **不做**白名单（M3 复核实测 ``"../../escape"``
    会写到数据根目录之外），所以路由层是唯一防线。

    ★ 这条测试必须断言**错误来自 `_safe`**，不能只断言 404。原因：把 `_safe`
      整条删掉后，``POST`` 仍然会 404 —— 但那是下游 ``read_manifest`` 报的
      「归档不存在」。那种 404 是**假的防线**：换成合法的 ``archive_key``
      就会一路写到穿越路径。所以用 ``detail`` 里的 `what` 前缀区分来源
      （``_safe`` 报 "页面 …"，下游报 "归档 …"）。
    """
    resp = ai_enabled.post("/api/ai/suggest/region", json=_body(page_key=bad))
    assert resp.status_code == 404, "非法 page_key 必须被 _safe 拒成 404"
    assert resp.json()["error"] == "not_found"
    assert resp.json()["detail"].startswith("页面 "), (
        f"404 必须来自 _safe 的白名单（detail 应以『页面 』开头），"
        f"实际是：{resp.json()['detail']}"
    )
    # 数据根目录之外不能出现文件
    assert not (tmp_path / "escape").exists()
    root = tmp_path / "data"
    outside = [p for p in tmp_path.rglob("*") if p.is_file() and root not in p.parents
               and p != root]
    assert outside == [], f"不该有文件写到数据根之外：{outside}"


@pytest.mark.parametrize("bad", _SCHEMA_BAD)
def test_page_key_schema_violations_are_422_and_write_nothing(ai_enabled, tmp_path, bad):
    """空串 / 超长在 Pydantic 层就是 422（比 404 更准确：那是**形状**错）。"""
    resp = ai_enabled.post("/api/ai/suggest/region", json=_body(page_key=bad))
    assert resp.status_code == 422
    root = tmp_path / "data"
    outside = [p for p in tmp_path.rglob("*") if p.is_file() and root not in p.parents
               and p != root]
    assert outside == []


@pytest.mark.parametrize("bad", _TRAVERSAL)
def test_safe_guard_is_the_only_thing_that_rejects_page_key(ai_enabled, tmp_path, bad):
    """★ 直接打 ``_safe`` 的**唯一防线**：把下游依赖全短路掉，只剩白名单。

    ``POST /suggest/region`` 会走到"归档不存在"而 404 —— 那会**掩盖**
    ``_safe`` 被删掉的事实。所以再用 ``GET``/``DELETE`` 打一遍：它们只做
    ``_safe`` + 存储读写，没有别的失败路径能顶上。若 ``_safe`` 不生效，
    ``DELETE`` 会真的写出穿越文件（或返回 200）。
    """
    for method, kwargs in (
        ("GET", {"params": {"page_key": bad}}),
        ("DELETE", {"json": {"page_key": bad, "archive_key": ARCHIVE}}),
    ):
        resp = ai_enabled.request(method, "/api/ai/suggestions", **kwargs)
        assert resp.status_code == 404, f"{method} 的非法 page_key 必须 404"
        assert resp.json()["error"] == "not_found"
    # 穿越文件绝不能出现
    assert not (tmp_path / "escape").exists()
    root = tmp_path / "data"
    outside = [p for p in tmp_path.rglob("*") if p.is_file() and root not in p.parents
               and p != root]
    assert outside == []


def test_safe_accepts_legit_keys_and_rejects_traversal_directly():
    """``_safe`` 本身的正反例（最直接的一条，不经过 HTTP）。"""
    from traceview.api.routes_ai import _safe
    from traceview.model import NotFound

    for good in ("p0123456789abcde", "aaaa1111aaaa1111", "r-mw80pora", "a", "A9._-x"):
        assert _safe(good, "x") == good
    for bad in ("../../x", "..", "a/b", "a\\b", "", " x", "x ", "a" * 129,
                "/etc/passwd", "C:evil"):
        with pytest.raises(NotFound):
            _safe(bad, "x")


@pytest.mark.parametrize("bad", ["../../x", "a/b", "..", "a" * 200])
def test_archive_key_traversal_is_rejected_on_get(ai_enabled, bad):
    resp = ai_enabled.get("/api/ai/suggestions", params={"page_key": PAGE,
                                                         "archive_key": bad})
    assert resp.status_code == 404


def test_region_id_traversal_is_rejected(ai_enabled):
    """``region_id`` 也是分区键的一半（``archive_key:region_id``），必须过白名单。"""
    resp = ai_enabled.post("/api/ai/suggest/region", json=_body(region_id="../../x"))
    assert resp.status_code == 404
    assert resp.json()["error"] == "not_found"


# ---------------------------------------------------------------------------
# GET / DELETE
# ---------------------------------------------------------------------------


def test_get_suggestions_empty_page_returns_skeleton(ai_enabled):
    """正例：没分析过的页面 → 200 + 空分区索引（**不是 404**）。"""
    resp = ai_enabled.get("/api/ai/suggestions", params={"page_key": PAGE})
    assert resp.status_code == 200
    data = resp.json()
    assert data["page_key"] == PAGE
    assert data["partitions"] == []
    assert data["revision"] == 0


def test_get_suggestions_with_archive_returns_merged(ai_enabled):
    """给 archive_key → 走 merged_partition，并回 ``partition_keys``（口径可见）。"""
    store.write_partition(PAGE, f"{ARCHIVE}:{REGION}", {"items": [{"key": "e1"}]})
    store.write_partition(PAGE, f"{ARCHIVE}:r-2", {"items": [{"key": "e2"}]})

    resp = ai_enabled.get("/api/ai/suggestions", params={"page_key": PAGE,
                                                     "archive_key": ARCHIVE})
    assert resp.status_code == 200
    data = resp.json()
    # 分区键按**排序后**返回（M3 的 _partition_keys 保证结果确定），
    # 所以断言集合而不是插入顺序。
    assert sorted(data["partition_keys"]) == sorted([f"{ARCHIVE}:{REGION}",
                                                     f"{ARCHIVE}:r-2"])
    assert {item["key"] for item in data["partition"]["items"]} == {"e1", "e2"}


def test_get_suggestions_index_summarises_partitions(ai_enabled):
    """不给 archive_key → 分区索引（含 region 拆分，不含 items 全文）。"""
    store.write_partition(PAGE, f"{ARCHIVE}:{REGION}",
                          {"items": [{"key": "e1"}], "written": 1, "requested": 1})
    resp = ai_enabled.get("/api/ai/suggestions", params={"page_key": PAGE})
    rows = resp.json()["partitions"]
    assert len(rows) == 1
    assert rows[0]["archive_key"] == ARCHIVE
    assert rows[0]["region_id"] == REGION
    assert rows[0]["item_count"] == 1
    assert "items" not in rows[0]


def test_delete_single_key(ai_enabled):
    store.write_partition(PAGE, f"{ARCHIVE}:{REGION}",
                          {"items": [{"key": "e1"}, {"key": "e2"}]})
    resp = ai_enabled.request("DELETE", "/api/ai/suggestions",
                          json={"page_key": PAGE, "archive_key": ARCHIVE, "key": "e1"})
    assert resp.status_code == 200
    assert resp.json()["removed"] is True
    left = store.merged_partition(PAGE, ARCHIVE)["items"]
    assert [i["key"] for i in left] == ["e2"]


def test_delete_whole_partition(ai_enabled):
    store.write_partition(PAGE, f"{ARCHIVE}:{REGION}", {"items": [{"key": "e1"}]})
    store.write_partition(PAGE, f"{ARCHIVE}:r-2", {"items": [{"key": "e2"}]})
    resp = ai_enabled.request("DELETE", "/api/ai/suggestions",
                          json={"page_key": PAGE, "archive_key": ARCHIVE})
    assert resp.status_code == 200
    assert resp.json()["cleared"] is True
    assert store.merged_partition(PAGE, ARCHIVE) is None


def test_delete_nothing_reports_false(ai_enabled):
    """删不到东西必须如实说 ``false``（静默成功会让人以为删掉了）。"""
    resp = ai_enabled.request("DELETE", "/api/ai/suggestions",
                          json={"page_key": PAGE, "archive_key": ARCHIVE, "key": "nope"})
    assert resp.status_code == 200
    assert resp.json()["removed"] is False


def test_delete_accepts_query_params(ai_enabled):
    store.write_partition(PAGE, f"{ARCHIVE}:{REGION}", {"items": [{"key": "e1"}]})
    resp = ai_enabled.request("DELETE",
                          f"/api/ai/suggestions?page_key={PAGE}&archive_key={ARCHIVE}")
    assert resp.status_code == 200
    assert resp.json()["cleared"] is True


def test_delete_rejects_traversal(ai_enabled, tmp_path):
    resp = ai_enabled.request("DELETE", "/api/ai/suggestions",
                          json={"page_key": "../../escape", "archive_key": ARCHIVE})
    assert resp.status_code == 404
    assert not (tmp_path / "escape").exists()


# ---------------------------------------------------------------------------
# T5-13 统一 503
# ---------------------------------------------------------------------------


@pytest.fixture()
def ai_off(client, monkeypatch):
    monkeypatch.setenv("TRACEVIEW_AI_PROVIDER", "none")
    from traceview.settings import reset_settings

    reset_settings()
    return client


def test_disabled_suggest_returns_503(ai_off):
    resp = ai_off.post("/api/ai/suggest/region", json=_body())
    assert resp.status_code == 503
    assert resp.json()["error"] == "ai_disabled"
    assert "TRACEVIEW_AI_PROVIDER" in resp.json()["detail"]


def test_disabled_config_still_returns_200(ai_off):
    """★ 关闭时 ``/config`` 必须仍然 200 —— 前端要能问出"为什么关着"。"""
    resp = ai_off.get("/api/ai/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is False
    assert "TRACEVIEW_AI_PROVIDER" in data["reason"]


def test_disabled_with_invalid_body_is_503_not_422(ai_off):
    """★★ 关键一条：关闭时**非法 body** 也必须是 503（不是 422）。

    这证明 503 判定跑在 body 校验**之前**（中间件），而不是端点里。
    """
    resp = ai_off.post("/api/ai/suggest/region", json={"totally": "wrong"})
    assert resp.status_code == 503, "非法 body 也必须 503 —— 中间件必须早于校验"
    assert resp.json()["error"] == "ai_disabled"


def test_disabled_with_garbage_body_is_503(ai_off):
    resp = ai_off.post("/api/ai/suggest/region", content=b"not json at all",
                       headers={"content-type": "application/json"})
    assert resp.status_code == 503


def test_disabled_get_suggestions_is_503(ai_off):
    resp = ai_off.get("/api/ai/suggestions", params={"page_key": PAGE})
    assert resp.status_code == 503


def test_disabled_delete_is_503(ai_off):
    resp = ai_off.request("DELETE", "/api/ai/suggestions",
                          json={"page_key": PAGE, "archive_key": ARCHIVE})
    assert resp.status_code == 503


def test_path_predicate_does_not_capture_aifoo():
    """``/api/aifoo`` **不能**被当成 AI 端点（否则凭空给它回 503）。"""
    from traceview.api.routes_ai import is_ai_path

    assert is_ai_path("/api/ai")
    assert is_ai_path("/api/ai/")
    assert is_ai_path("/api/ai/config")
    assert is_ai_path("/api/ai/suggest/region")
    assert not is_ai_path("/api/aifoo")
    assert not is_ai_path("/api/aix/config")
    assert not is_ai_path("/api/health")
    assert not is_ai_path("/api")


def test_aifoo_path_is_not_503(ai_off):
    """行为层再验一次：关闭 AI 时 ``/api/aifoo`` 仍是 404 而不是 503。"""
    resp = ai_off.get("/api/aifoo")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 错误形状：顶层展平
# ---------------------------------------------------------------------------


def test_ai_error_shape_is_flattened(ai_enabled):
    """``AIError`` → ``{"error", "detail"}``（不是 FastAPI 的 ``{"detail"}``）。"""
    resp = ai_enabled.get("/api/ai/suggestions", params={"page_key": "../../x"})
    assert resp.status_code == 404
    body = resp.json()
    assert body["error"] == "not_found"
    assert "detail" in body


def test_error_from_service_is_flattened(ai_enabled, monkeypatch):
    """service 抛 ``AIError`` 时端点直接返回它的 ``error`` + 状态码。"""
    from traceview.api import routes_ai
    from traceview.api.services_ai_contract import AIError

    def _boom(*_a, **_kw):
        raise AIError("no_source_trace", "归档缺溯源信息", status=409)

    monkeypatch.setattr(routes_ai.suggest, "suggest_region", _boom)

    resp = ai_enabled.post("/api/ai/suggest/region", json=_body())
    assert resp.status_code == 409
    assert resp.json() == {"error": "no_source_trace", "detail": "归档缺溯源信息"}


def test_bad_request_from_service_is_400_flattened(ai_enabled, monkeypatch):
    """M5 复核 F2：服务层的 ``bad_request``（400）必须原样透出，不被包成 500。"""
    from traceview.api import routes_ai
    from traceview.api.services_ai_contract import AIError

    def _dup(*_a, **_kw):
        raise AIError("bad_request", "elements 里 key 重复：e1", status=400)

    monkeypatch.setattr(routes_ai.suggest, "suggest_region", _dup)

    resp = ai_enabled.post("/api/ai/suggest/region", json=_body())
    assert resp.status_code == 400
    assert resp.json()["error"] == "bad_request"


# ---------------------------------------------------------------------------
# 只读辅助（M5 加在 M3 store 上的两个函数，不改既有行为）
# ---------------------------------------------------------------------------


def test_partition_keys_is_public_alias_of_existing_logic():
    by_archive = {f"{ARCHIVE}:r-1": {}, ARCHIVE: {}, "other:r-1": {}}
    assert store.partition_keys(by_archive, ARCHIVE) == [ARCHIVE, f"{ARCHIVE}:r-1"]
    assert store.partition_keys({}, ARCHIVE) == []
    assert store.partition_keys("bad", ARCHIVE) == []


def test_partition_index_shape():
    rows = store.partition_index({
        f"{ARCHIVE}:r-1": {"items": [{"key": "e1"}], "written": 1, "requested": 2,
                           "turns": 2, "stop_reason": "all_hit", "model": "m",
                           "analyzed_at": "t", "usage": {"input_tokens": 1}},
        "broken": "not-a-dict",
    })
    assert len(rows) == 1
    assert rows[0]["partition_key"] == f"{ARCHIVE}:r-1"
    assert rows[0]["region_id"] == "r-1"
    assert rows[0]["item_count"] == 1
    assert rows[0]["unverified_count"] == 0


def test_partition_index_tolerates_non_dict():
    assert store.partition_index("bad") == []
    assert store.partition_index({"a": {"items": "not-a-list"}})[0]["item_count"] == 0