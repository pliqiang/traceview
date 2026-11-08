"""接口请求（``trace.network``）：解析、筛选、详情、汇总、MCP 表述。

这些断言守的是"这份 trace 到底调了哪些接口"这个答案的**诚实度**，而不是
函数跑通了没有。真实数据的三个形态在这里都必须成立：

1. 完整格式（tid 5/4）：394 / 306 条，带头带体；
2. 老格式（``b4a30bc5``）：29 条，**只有 URL 和状态**，没有头也没有 body；
3. 没有网络文件（``ab005b51`` / ``32e052e5``）：0 条。

第 2、3 种如果被当成"解析失败"去报错，用户看到的就不是"这份 trace 没记
请求头"，而是"接口坏了"。
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from traceview.parse import network as net

# ---------------------------------------------------------------------------
# 造 trace.network
# ---------------------------------------------------------------------------


def _snapshot(
    url: str,
    *,
    method: str = "GET",
    status: int = 200,
    mime: str = "application/json",
    rtype: str | None = "xhr",
    t: float | None = 10.0,
    sha1: str | None = None,
    size: int = 100,
    duration: float | None = 12.5,
    req_headers: list[dict] | None = None,
    resp_headers: list[dict] | None = None,
    post: dict | None = None,
    query: list[dict] | None = None,
) -> dict:
    snap: dict = {
        "request": {"method": method, "url": url},
        "response": {
            "status": status,
            "statusText": "OK" if status < 400 else "ERR",
            "content": {"mimeType": mime, "size": size},
        },
        "time": duration,
    }
    if rtype is not None:
        snap["_resourceType"] = rtype
    if t is not None:
        snap["_monotonicTime"] = t
    if sha1 is not None:
        snap["response"]["content"]["_sha1"] = sha1
    if req_headers is not None:
        snap["request"]["headers"] = req_headers
    if resp_headers is not None:
        snap["response"]["headers"] = resp_headers
    if post is not None:
        snap["request"]["postData"] = post
    if query is not None:
        snap["request"]["queryString"] = query
    return snap


def _zip(snaps: list[dict], *, name: str = "trace.network", extra: dict[str, bytes] | None = None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        lines = [json.dumps({"type": "resource-snapshot", "snapshot": s}) for s in snaps]
        # 夹一条别的类型：不能被当成请求
        lines.insert(0, json.dumps({"type": "context-options", "browserName": "chromium"}))
        zf.writestr(name, "\n".join(lines) + "\n")
        for entry, data in (extra or {}).items():
            zf.writestr(entry, data)
    buf.seek(0)
    return zipfile.ZipFile(buf)


# ---------------------------------------------------------------------------
# 清单
# ---------------------------------------------------------------------------


def test_list_sorts_by_time_and_numbers_from_one():
    snaps = [
        _snapshot("https://a.test/3", t=30.0),
        _snapshot("https://a.test/1", t=10.0),
        _snapshot("https://a.test/2", t=20.0),
    ]
    with _zip(snaps) as z:
        items = net.list_requests(z)

    assert [i["url"] for i in items] == [
        "https://a.test/1", "https://a.test/2", "https://a.test/3",
    ]
    assert [i["seq_no"] for i in items] == [1, 2, 3], "seq_no 必须是详情端点的 key，从 1 起且连续"
    assert [i["rel_ms"] for i in items] == [0.0, 10.0, 20.0], (
        "rel_ms 相对首个请求：原始单调时钟跨进程无意义，用户要看的是隔了多久"
    )


def test_requests_without_time_go_last_and_carry_no_rel():
    """缺时间的请求既不能排在最前冒充"第一个请求"，也不能被丢掉。"""
    snaps = [_snapshot("https://a.test/notime", t=None), _snapshot("https://a.test/at10", t=10.0)]
    with _zip(snaps) as z:
        items = net.list_requests(z)

    assert [i["url"] for i in items] == ["https://a.test/at10", "https://a.test/notime"]
    assert items[0]["rel_ms"] == 0.0
    assert items[1]["rel_ms"] is None
    assert items[1]["seq_no"] == 2


def test_recorded_resource_type_wins():
    with _zip([_snapshot("https://a.test/x.css", mime="text/css", rtype="xhr")]) as z:
        items = net.list_requests(z)
    assert items[0]["resource_type"] == "xhr", "trace 里记录的 _resourceType 是权威，不要用扩展名猜"
    assert items[0]["is_api"] is True


@pytest.mark.parametrize(
    "url,mime,want",
    [
        ("https://a.test/app.js", "", "script"),
        ("https://a.test/app.css", "text/css", "stylesheet"),
        ("https://a.test/logo.svg", "image/svg+xml", "image"),
        ("https://a.test/f.woff2", "", "font"),
        ("https://a.test/api/x", "application/json;charset=utf-8", "fetch"),
    ],
)
def test_missing_resource_type_falls_back_by_mime_or_extension(url, mime, want):
    """老格式（``b4a30bc5``）没有 ``_resourceType``，29 条全靠兜底分类。"""
    with _zip([_snapshot(url, mime=mime, rtype=None)]) as z:
        assert net.list_requests(z)[0]["resource_type"] == want


def test_unknown_type_is_other_not_fetch():
    """★ 判不出来就如实说 other。

    谎称 fetch 的后果是界面上"接口请求 29 条"变成假消息 —— 而那 29 条
    其实全是 svg / css / 字体，一个接口都没有。
    """
    with _zip([_snapshot("https://a.test/mystery.bin", mime="", rtype=None)]) as z:
        item = net.list_requests(z)[0]
    assert item["resource_type"] == "other"
    assert item["is_api"] is False


def test_multiple_network_chunks_are_all_read():
    """多 chunk trace 会切成 trace-1.network / trace-2.network。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        half1 = [json.dumps({"type": "resource-snapshot", "snapshot": _snapshot("https://a.test/1", t=1.0)})]
        half2 = [json.dumps({"type": "resource-snapshot", "snapshot": _snapshot("https://a.test/2", t=2.0)})]
        zf.writestr("trace.network", "\n".join(half1) + "\n")
        zf.writestr("trace-1.network", "\n".join(half2) + "\n")
    buf.seek(0)
    with zipfile.ZipFile(buf) as z:
        items = net.list_requests(z)
    assert [i["url"] for i in items] == ["https://a.test/1", "https://a.test/2"]


def test_no_network_file_yields_empty_list():
    """实测 ``ab005b51`` / ``32e052e5`` 根本没这个文件 —— 0 条不是错误。"""
    with _zip([], name="trace.trace") as z:
        assert net.network_files(z) == []
        assert net.list_requests(z) == []


def test_broken_lines_are_skipped_without_dying():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "trace.network",
            '{"type":"resource-snapshot","snapshot":\n'      # 坏行
            + json.dumps({"type": "resource-snapshot",
                          "snapshot": _snapshot("https://a.test/ok", t=1.0)}) + "\n",
        )
    buf.seek(0)
    with zipfile.ZipFile(buf) as z:
        items = net.list_requests(z)
    assert [i["url"] for i in items] == ["https://a.test/ok"]


# ---------------------------------------------------------------------------
# 路由归一
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,want",
    [
        ("https://a.test/v2/users/1234/orders", "/v2/users/:id/orders"),
        ("https://a.test/v2/users/9f1c2d3e-1111-2222-3333-444455556666", "/v2/users/:id"),
        ("https://a.test/static/ab12cd34ef", "/static/:id"),
        ("https://a.test/v2/config/deploy_mode?x=1", "/v2/config/deploy_mode"),
        ("https://a.test/", "/"),
        ("https://a.test", "/"),
        ("https://a.test/v2/manage/user/role/", "/v2/manage/user/role"),
    ],
)
def test_normalize_route(url, want):
    """聚合靠它：37 条 ``/v5/ai-meta/get-*`` 不归一就没法数。

    ★ 只替换"整段都是 id"的段。``/v2/config/deploy_mode`` 里的
    ``deploy_mode`` 绝不能变成 ``:id`` —— 那是在猜。
    """
    assert net.normalize_route(url) == want


# ---------------------------------------------------------------------------
# 详情
# ---------------------------------------------------------------------------


def test_detail_reads_headers_query_and_body():
    snap = _snapshot(
        "https://a.test/v2/user/auth",
        method="POST",
        status=401,
        sha1="body1.json",
        req_headers=[{"name": "Accept", "value": "application/json"}],
        resp_headers=[{"name": "Content-Type", "value": "application/json"}],
        query=[{"name": "t", "value": "1"}],
        post={"text": '{"user":"a"}'},
    )
    with _zip([snap], extra={"resources/body1.json": b'{"code":"Invalid session"}'}) as z:
        detail = net.request_detail(z, net.get_snapshot(z, 1), seq_no=1)

    assert detail["method"] == "POST"
    assert detail["status"] == 401
    assert detail["request_headers"] == [{"name": "Accept", "value": "application/json"}]
    assert detail["response_headers"] == [{"name": "Content-Type", "value": "application/json"}]
    assert detail["query"] == [{"name": "t", "value": "1"}]
    assert detail["request_body"] == '{"user":"a"}'
    assert detail["response_body"] == '{"code":"Invalid session"}'
    assert detail["response_body_truncated"] is False
    assert detail["response_body_encoding"] == "utf-8"


def test_detail_joins_post_params_when_no_text():
    snap = _snapshot(
        "https://a.test/form", method="POST",
        post={"params": [{"name": "a", "value": "1"}, {"name": "b", "value": "2"}]},
    )
    with _zip([snap]) as z:
        detail = net.request_detail(z, net.get_snapshot(z, 1), seq_no=1)
    assert detail["request_body"] == "a=1&b=2"


def test_detail_truncates_body_and_says_so():
    snap = _snapshot("https://a.test/big", sha1="big.bin")
    payload = b"x" * 500
    with _zip([snap], extra={"resources/big.bin": payload}) as z:
        detail = net.request_detail(z, net.get_snapshot(z, 1), seq_no=1, body_limit=100)

    assert len(detail["response_body"]) == 100
    assert detail["response_body_truncated"] is True


def test_detail_binary_body_is_reported_not_rendered_as_garbage():
    """字体/图片的 body 解不成 utf-8 时要说"binary"，不能吐一串问号。"""
    snap = _snapshot("https://a.test/f.woff2", mime="font/woff2", sha1="f.bin")
    with _zip([snap], extra={"resources/f.bin": b"\x00\x01\x02\xff\xfe"}) as z:
        detail = net.request_detail(z, net.get_snapshot(z, 1), seq_no=1)

    assert detail["response_body"] == ""
    assert detail["response_body_encoding"] == "binary"
    assert detail["response_body_bytes"] == 5


def test_detail_without_sha1_has_no_body_and_no_error():
    with _zip([_snapshot("https://a.test/redirect", status=302, sha1=None, size=-1)]) as z:
        detail = net.request_detail(z, net.get_snapshot(z, 1), seq_no=1)
    assert detail["response_body"] is None
    assert detail["response_body_bytes"] == 0
    assert detail["has_body"] is False


def test_get_snapshot_out_of_range_is_none():
    with _zip([_snapshot("https://a.test/1", t=1.0)]) as z:
        assert net.get_snapshot(z, 0) is None
        assert net.get_snapshot(z, 2) is None
        assert net.get_snapshot(z, 1) is not None


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------


def test_summarize_aggregates_routes_and_slowest():
    items = [
        {"seq_no": 1, "method": "GET", "url": "https://a.test/v2/u/1", "route": "/v2/u/:id",
         "host": "a.test", "status": 200, "resource_type": "xhr", "is_api": True,
         "duration_ms": 100.0, "size": 10},
        {"seq_no": 2, "method": "GET", "url": "https://a.test/v2/u/2", "route": "/v2/u/:id",
         "host": "a.test", "status": 500, "resource_type": "xhr", "is_api": True,
         "duration_ms": 300.0, "size": 20},
        {"seq_no": 3, "method": "GET", "url": "https://a.test/app.js", "route": "/app.js",
         "host": "a.test", "status": 200, "resource_type": "script", "is_api": False,
         "duration_ms": 50.0, "size": -1},
    ]
    s = net.summarize(items)

    assert s["total"] == 3
    assert s["api_count"] == 2
    assert s["error_count"] == 1
    assert s["error_rate"] == pytest.approx(0.333, abs=1e-3)
    assert s["total_size"] == 30, "size=-1（重定向无正文）不能把总量算成负数"
    assert s["by_type"] == {"xhr": 2, "script": 1}
    assert s["hosts"] == ["a.test"]

    route = s["routes"][0]
    assert route["route"] == "/v2/u/:id"
    assert route["count"] == 2
    assert route["methods"] == ["GET"]
    assert route["error_count"] == 1
    assert route["avg_ms"] == 200.0
    assert route["max_ms"] == 300.0

    assert [r["seq_no"] for r in s["slowest"]] == [2, 1, 3]


def test_summarize_empty_is_all_zero_not_error():
    s = net.summarize([])
    assert s["total"] == 0 and s["api_count"] == 0
    assert s["avg_ms"] is None and s["p95_ms"] is None
    assert s["routes"] == [] and s["slowest"] == []
    assert s["error_rate"] == 0.0


# ---------------------------------------------------------------------------
# 服务层（真实临时数据根 + 一张 trace 记录）
# ---------------------------------------------------------------------------


@pytest.fixture()
def trace_with_network(tmp_path, monkeypatch):
    """把 data_root 指到 tmp、落一份合成 zip、插一条 trace 记录。

    ★ 刻意走真实的 ``layout.raw_zip`` 路径而不是 monkeypatch 读函数：
    "网络请求从哪个文件读"这件事本身也是要守的（它只认 raw zip，
    不依赖导入时落盘的任何衍生文件）。
    """
    from traceview import settings
    from traceview.store import cache, db, index_db, layout

    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    settings.reset_settings()
    db.close()
    db.init_schema()
    cache.clear()

    key = "a" * 40
    path = layout.raw_zip(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    snaps = [
        _snapshot("https://a.test/v2/user/info", t=100.0, duration=40.0, size=20,
                  sha1="info.json",
                  req_headers=[{"name": "Accept", "value": "application/json"}],
                  resp_headers=[{"name": "Content-Type", "value": "application/json"}]),
        _snapshot("https://a.test/app.js", mime="application/javascript", rtype=None,
                  t=150.0, duration=5.0, size=1000),
        _snapshot("https://a.test/v2/order/77", method="POST", status=500, t=400.0,
                  duration=300.0, size=0, post={"text": "{}"}),
        _snapshot("https://a.test/f.woff2", mime="font/woff2", rtype=None, t=450.0, duration=2.0),
    ]
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "trace.network",
            "\n".join(
                json.dumps({"type": "resource-snapshot", "snapshot": s}) for s in snaps
            ) + "\n",
        )
        zf.writestr("resources/info.json", b'{"name":"x"}')

    trace_id = index_db.insert_trace(
        trace_key=key, original_name="t.zip", status="ready",
        action_count=0, snapshot_count=0, warning_count=0, frame_count=0,
        parser_version="test",
    )
    yield trace_id

    db.close()
    cache.clear()
    monkeypatch.undo()
    settings.reset_settings()


def test_service_list_numbers_and_summary(trace_with_network):
    from traceview.api import services

    d = services.network_list(trace_with_network)

    assert d["total"] == 4 and d["matched"] == 4
    assert [i["seq_no"] for i in d["items"]] == [1, 2, 3, 4]
    assert d["summary"]["api_count"] == 2, "两个 xhr 是真接口，js 和字体不是"
    assert d["summary"]["error_count"] == 1
    assert d["summary"]["by_type"]["script"] == 1


def test_service_index_is_cached_per_trace(trace_with_network):
    """``/context`` 每点一步就问一次网络 —— 必须命中缓存，否则每一步都要扫 zip。"""
    from traceview.api import services

    first = services.network_requests(trace_with_network)
    assert services.network_requests(trace_with_network) is first


def test_cache_clear_drops_network_index(trace_with_network):
    """★ 删 trace 走的是 ``cache.clear(trace_key)`` —— 清单必须一起失效。

    这条守的是"缓存挂在正确的生命周期上"：如果清单自己存一份 dict，
    删除 trace 后它会一直躺在内存里（394 条约 200KB），而且没人知道该清它。
    """
    from traceview.api import services
    from traceview.store import cache, index_db

    first = services.network_requests(trace_with_network)
    key = index_db.get_trace(trace_with_network)["trace_key"]

    cache.clear(key)
    assert services.network_requests(trace_with_network) is not first, "清了就该重算"


def test_service_filters(trace_with_network):
    from traceview.api import services

    tid = trace_with_network
    assert services.network_list(tid, only_api=True)["matched"] == 2
    assert services.network_list(tid, only_errors=True)["matched"] == 1
    assert services.network_list(tid, resource_type="font")["matched"] == 1
    # other = "以上都不是"，必须与前端 chip 的语义一致
    assert services.network_list(tid, resource_type="other")["matched"] == 0
    assert services.network_list(tid, q="order")["matched"] == 1
    assert services.network_list(tid, q="ORDER")["matched"] == 1, "搜索不区分大小写"
    assert services.network_list(tid, limit=2)["matched"] == 4, "limit 只截返回条数，不改 matched"


def test_service_detail_matches_list_rel_ms(trace_with_network):
    """列表说"这条请求在第 300ms"，详情必须说同一个数。"""
    from traceview.api import services

    tid = trace_with_network
    listed = services.network_list(tid)["items"][2]
    detail = services.network_detail(tid, listed["seq_no"])

    assert detail["rel_ms"] == listed["rel_ms"] == 300.0
    assert detail["status"] == 500
    assert detail["request_body"] == "{}"
    assert "response_body_bytes" in detail


def test_service_detail_missing_seq_is_404(trace_with_network):
    from traceview.api import services
    from traceview.model import NotFound

    with pytest.raises(NotFound):
        services.network_detail(trace_with_network, 99)


def test_related_network_uses_cached_index_and_carries_seq_no(trace_with_network):
    """``/context`` 的相关请求要能直接跳到详情，所以必须带 seq_no。

    时间窗是 ``[start-500ms, end+500ms]``：动作 900ms 只覆盖 400/450 两条。
    """
    from traceview.api import services

    hits = services.related_network(trace_with_network, {"start_ms": 900.0})

    assert [h["seq_no"] for h in hits] == [3, 4]
    assert hits[0]["route"] == "/v2/order/:id"
    assert hits[0]["is_api"] is True
    assert hits[1]["is_api"] is False


def test_mcp_list_drops_repeated_fields(trace_with_network):
    """工具响应的字节数直接计费，``host`` / ``mime`` / ``start_ms`` 都该省。"""
    from traceview.api import routes_mcp

    out = routes_mcp._list_network_requests({"trace_id": trace_with_network, "limit": 2})
    assert out["total"] == 4
    assert out["returned"] == 2
    assert len(out["items"]) == 2
    assert set(out["items"][0]) <= set(routes_mcp._NETWORK_BRIEF_KEYS) | {"failure"}
    for dropped in ("host", "mime", "start_ms", "has_body", "is_api"):
        assert dropped not in out["items"][0]
    assert out["summary"]["api_count"] == 2


def test_mcp_detail_returns_full_request_with_capped_body(trace_with_network):
    """★ 清单与详情是**两个工具**：清单不带头/正文，详情才给。

    合并成一个带 ``seq_no`` 开关的工具时，模型容易在只想列清单时误带上
    seq_no（或反之），响应体积在 3KB 与 40KB 之间跳 —— 拆开之后两者的
    输入契约各自独立，选错的代价更小。
    """
    from traceview.api import routes_mcp

    detail = routes_mcp._get_network_request(
        {"trace_id": trace_with_network, "seq_no": 1}
    )["request"]
    assert detail["url"] == "https://a.test/v2/user/info"
    assert detail["request_headers"] == [{"name": "Accept", "value": "application/json"}]
    assert detail["response_body"] == '{"name":"x"}'
    assert len(detail["response_body"]) <= routes_mcp._MCP_BODY_LIMIT


def test_mcp_detail_requires_seq_no(trace_with_network):
    from fastapi import HTTPException

    from traceview.api import routes_mcp

    with pytest.raises(HTTPException) as exc:
        routes_mcp._get_network_request({"trace_id": trace_with_network})
    assert exc.value.status_code == 422
    assert exc.value.detail["argument"] == "seq_no"


def test_mcp_detail_body_limit_is_capped(trace_with_network):
    """``body_limit`` 可以调大，但封顶 256KB —— 否则一次调用能吃光上下文。"""
    from traceview.api import routes_mcp

    detail = routes_mcp._get_network_request(
        {"trace_id": trace_with_network, "seq_no": 1, "body_limit": 10_000_000}
    )["request"]
    assert detail["response_body"] == '{"name":"x"}'
    assert routes_mcp._MCP_BODY_LIMIT_MAX == 256 * 1024


def test_mcp_only_errors_filter(trace_with_network):
    from traceview.api import routes_mcp

    out = routes_mcp._list_network_requests(
        {"trace_id": trace_with_network, "only_errors": True}
    )
    assert out["matched"] == 1
    assert out["items"][0]["status"] == 500
