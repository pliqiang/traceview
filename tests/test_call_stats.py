"""调用台账：采集、背压、脱敏、聚合分位。

★ 这个文件里最重要的不是"能记录"，而是三条**失败时的行为**：

1. 队列满 → 丢弃并计数，工具调用照常成功；
2. 写库失败 → 丢弃并计数，工具调用照常成功；
3. 分位样本不足 → 返回 ``None``，而不是拿 3 个样本算一个假 P95。

前两条保证「统计没有能力打断被测请求」，第三条保证「指标不说谎」。
"""
from __future__ import annotations

import sqlite3
import time

import pytest


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")

    from traceview.settings import reset_settings
    from traceview.store import call_stats, db

    reset_settings()
    db.close()
    call_stats.shutdown()

    from starlette.testclient import TestClient

    from traceview.app import create_app

    try:
        with TestClient(create_app()) as c:
            yield c
    finally:
        call_stats.shutdown()
        db.close()
        reset_settings()


def _settle(seconds: float = 0.4) -> None:
    """等写入线程把队列消化掉。线程是异步的，断言前必须给它时间。"""
    time.sleep(seconds)


def _rows(client) -> list[dict]:
    return client.get("/api/mcp/stats?window=all").json()["recent"]


# ---------------------------------------------------------------------------
# 采集
# ---------------------------------------------------------------------------


def test_successful_call_is_recorded(app_client):
    r = app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 1}})
    assert r.status_code in (200, 404)  # trace 1 可能不存在，但调用本身被记录
    _settle()
    body = app_client.get("/api/mcp/stats?window=all").json()
    assert body["totals"]["calls"] == 1
    row = body["recent"][0]
    assert row["tool"] == "list_steps"
    assert row["duration_ms"] > 0
    assert row["trace_id"] == 1, "trace_id 应从入参提取"


def test_failed_call_records_error_type(app_client):
    app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 999999}})
    _settle()
    body = app_client.get("/api/mcp/stats?window=all").json()
    assert body["totals"]["error"] == 1
    assert body["error_types"].get("not_found") == 1
    assert body["recent"][0]["result"] == "error"


def test_unknown_tool_is_recorded_with_its_own_kind(app_client):
    app_client.post("/mcp/ai", json={"tool": "no_such_tool", "arguments": {}})
    _settle()
    body = app_client.get("/api/mcp/stats?window=all").json()
    assert body["error_types"].get("unknown_tool") == 1
    assert body["recent"][0]["tool"] == "no_such_tool"


def test_http_source_is_distinguished(app_client):
    app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 1}})
    _settle()
    from traceview.store import call_stats

    c = sqlite3.connect(str(__import__("traceview.store.layout", fromlist=["index_db"]).index_db()))
    try:
        sources = {r[0] for r in c.execute("SELECT DISTINCT source FROM mcp_calls")}
    finally:
        c.close()
    assert sources == {"http"}, "这一条走的是 /mcp/ai，应记为 http"
    assert call_stats.count() >= 1


# ---------------------------------------------------------------------------
# 脱敏
# ---------------------------------------------------------------------------


def test_url_query_is_stripped_from_summary():
    from traceview.api.mcp.telemetry import _summarize

    summary = _summarize({"url": "https://ci.example.com/a/b.zip?token=SEKRET&sig=x", "path": ""})
    assert "SEKRET" not in summary, "query 里的 token 绝不能落库"
    assert "https://ci.example.com/a/b.zip" in summary


def test_path_keeps_only_basename():
    from traceview.api.mcp.telemetry import _summarize

    summary = _summarize({"path": "D:\\data\\secret_dir\\trace.zip"})
    assert "trace.zip" in summary
    assert "secret_dir" not in summary, "完整路径会暴露服务器目录结构"


def test_sensitive_keys_are_masked():
    from traceview.api.mcp.telemetry import _summarize

    summary = _summarize({"token": "abc", "Authorization": "Bearer x", "client_secret": "s"})
    assert "abc" not in summary
    assert "Bearer x" not in summary
    assert summary.count("***") == 3


def test_summary_is_bounded():
    from traceview.api.mcp.telemetry import _summarize

    summary = _summarize({f"key_{i}": "x" * 200 for i in range(50)})
    assert len(summary) <= 500


def test_analysis_dimensions_are_kept():
    from traceview.api.mcp.telemetry import _summarize

    summary = _summarize(
        {"trace_id": 7, "mode": "full", "phase": "before", "limit": 20, "api_only": True}
    )
    # 这些是分析维度：留着才能回答"这个工具是被人用的还是被脚本刷的"
    assert '"trace_id":7' in summary
    assert '"mode":"full"' in summary
    assert '"limit":20' in summary


# ---------------------------------------------------------------------------
# 背压 / 失败隔离
# ---------------------------------------------------------------------------


def test_full_queue_drops_and_counts_without_raising(app_client, monkeypatch):
    """队列满 → submit 返回 False、dropped 增加，且**不抛异常**。"""
    from traceview.store import call_stats

    monkeypatch.setattr(call_stats, "QUEUE_MAX", 1)
    call_stats.shutdown()
    call_stats.start()

    # 把写入线程卡住：先关掉它拿不到队列的机会，直接往队列塞
    before = call_stats.dropped_total()
    accepted = [call_stats.submit({"tool_name": "x"}) for _ in range(50)]
    assert call_stats.dropped_total() > before
    assert not all(accepted), "队列满时必须拒绝一部分"


def test_write_failure_does_not_break_the_tool_call(app_client, monkeypatch):
    """写库抛错时，工具调用必须照常返回（工具侧完全无感）。"""
    from traceview.store import call_stats

    def boom(*_a, **_kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(call_stats, "_write_batch", boom)

    r = app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 1}})
    assert r.status_code in (200, 404), "统计写失败绝不能打断工具调用"
    _settle()
    assert call_stats.dropped_total() > 0, "写失败要如实计入 dropped"


def test_lifespan_flushes_queue_on_shutdown(tmp_path, monkeypatch):
    """关服务时队列里剩下的记录要被写掉，不能丢。"""
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")

    from traceview.settings import reset_settings
    from traceview.store import call_stats, db

    reset_settings()
    db.close()
    call_stats.shutdown()

    from starlette.testclient import TestClient

    from traceview.app import create_app

    with TestClient(create_app()) as c:
        for i in range(5):
            c.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": i or 1}})
    # 退出 TestClient = 走完 lifespan 的 shutdown
    assert call_stats.count() >= 1, "shutdown 必须 flush 队列"

    call_stats.shutdown()
    db.close()
    reset_settings()


# ---------------------------------------------------------------------------
# 聚合
# ---------------------------------------------------------------------------


def test_zero_call_tools_still_appear(app_client):
    body = app_client.get("/api/mcp/stats?window=all").json()
    names = {t["tool"] for t in body["by_tool"]}
    assert "trace_upload" in names
    upload = next(t for t in body["by_tool"] if t["tool"] == "trace_upload")
    assert upload["calls"] == 0
    assert upload["p50_ms"] is None


def test_percentiles_need_enough_samples():
    from traceview.store.call_stats import _percentile

    few = [10.0, 20.0, 30.0]
    assert _percentile(few, 50, 5) is None, "3 个样本的 P50 只是中间那个数，不描述分布"
    assert _percentile(few, 95, 20) is None


def test_percentile_is_nearest_rank():
    from traceview.store.call_stats import _percentile

    values = [float(i) for i in range(1, 101)]  # 1..100
    assert _percentile(values, 50, 5) == 50.0
    assert _percentile(values, 95, 20) == 95.0


def test_series_pads_empty_buckets(app_client):
    body = app_client.get("/api/mcp/stats?window=1h").json()
    assert body["bucket_s"] == 60
    assert len(body["series"]) == 61, "1 小时 / 60 秒桶 = 61 个点（含两端）"
    assert all("calls" in p and "error" in p and "label" in p for p in body["series"])


def test_unknown_tool_names_are_separated(app_client):
    """★ 调用方写错的工具名不能混进真实方法的占比里。

    `by_tool` 仍保留这一行（否则数据像丢了），但 `known=false`；
    另外单独给 `unknown_tools` 汇总，前端据此把它从扇形图与主表挪走。
    """
    app_client.post("/mcp/ai", json={"tool": "no_such_tool", "arguments": {}})
    app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 1}})
    _settle()
    body = app_client.get("/api/mcp/stats?window=all").json()

    row = {t["tool"]: t for t in body["by_tool"]}
    assert row["no_such_tool"]["known"] is False
    assert row["list_steps"]["known"] is True
    assert row["trace_upload"]["known"] is True, "0 次调用的真实方法也算 known"

    u = body["unknown_tools"]
    assert u["calls"] == 1
    assert u["names"] == ["no_such_tool"]
    assert abs(u["share"] - 0.5) < 0.001


def test_share_adds_up(app_client):
    app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 1}})
    app_client.post("/mcp/ai", json={"tool": "get_view", "arguments": {"trace_id": 1}})
    _settle()
    body = app_client.get("/api/mcp/stats?window=all").json()
    total = sum(t["calls"] for t in body["by_tool"])
    assert total == body["totals"]["calls"]
    assert abs(sum(t["share"] for t in body["by_tool"]) - 1.0) < 0.01


def test_bad_window_is_422(app_client):
    r = app_client.get("/api/mcp/stats?window=nope")
    assert r.status_code == 422
    assert r.json()["detail"]["argument"] == "window"


def test_bare_function_call_does_not_pollute_the_ledger(monkeypatch, tmp_path):
    """★ 回归：``tests/test_mcp.py`` 的三条负向用例直接调 ``call_tool()``。

    旧版 ``submit()`` 会"用到就自动启动写入线程"，于是**每次跑 pytest 都往
    真实业务库写三条失败记录**（nope / trace_id:"abc" / mode:"tiny"）。
    表现是统计页看起来"一半都在报错"，而实际上工具全是好的。

    修法：采集默认关闭，只有应用 lifespan 的 ``start()`` 打开。这里在
    **没有 TestClient** 的情况下直接调函数，断言一条都不写。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")

    from traceview.settings import reset_settings
    from traceview.store import call_stats, db

    reset_settings()
    db.close()
    call_stats.shutdown()
    db.init_schema()

    from fastapi import HTTPException

    from traceview.api import routes_mcp

    for tool, args in (
        ("nope", {}),
        ("get_view", {"trace_id": "abc"}),
        ("get_view", {"trace_id": 1, "mode": "tiny"}),
    ):
        try:
            routes_mcp.call_tool(routes_mcp.ToolCall(tool=tool, arguments=args))
        except HTTPException:
            pass

    time.sleep(0.3)
    assert call_stats.count() == 0, "裸函数调用绝不能写统计库"
    assert call_stats.dropped_total() == 0, "也不该计入 dropped（不是丢弃，是没启用）"

    db.close()
    reset_settings()


def test_clear_empties_the_table(app_client):
    app_client.post("/mcp/ai", json={"tool": "list_steps", "arguments": {"trace_id": 1}})
    _settle()
    r = app_client.delete("/api/mcp/stats")
    assert r.status_code == 200
    assert r.json()["cleared"] >= 1
    assert app_client.get("/api/mcp/stats?window=all").json()["totals"]["calls"] == 0


def test_prune_keeps_table_bounded(app_client, monkeypatch):
    from traceview.store import call_stats

    monkeypatch.setattr(call_stats, "MAX_ROWS", 20)
    # 裁剪按"每写 PRUNE_EVERY 条"触发，测试里必须把它也调小，
    # 否则要写 1000 条才会裁剪一次，这条测试就测不到真东西。
    monkeypatch.setattr(call_stats, "_PRUNE_EVERY", 5)
    for i in range(40):
        call_stats.submit({
            "source": "http", "tool_name": "list_steps", "started_at": time.time(),
            "duration_ms": 1.0, "result": "success", "error_type": "",
            "error_message": "", "identity": "anonymous", "client_id": "",
            "session_id": "", "scopes": "", "trace_id": 1, "args_bytes": 0,
            "args_summary": "",
        })
    _settle(1.2)
    assert call_stats.count() <= 20, "裁剪后行数不得超过上限"


def test_health_reports_collector_state(app_client):
    body = app_client.get("/api/health").json()
    assert "stats" in body["mcp"]
    assert body["mcp"]["stats"]["dropped"] == 0
