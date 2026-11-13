"""``routes_ai``（P2-4，§9）：五个端点、错误映射、挂载位置、config 掩码。

★ analyze 会真调模型，用 monkeypatch 把 ``analyze_step`` 换成可控桩；
  真正的内核行为由 test_services_ai.py 覆盖，这里只验 HTTP 契约。
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

from traceview import settings
from traceview.api import services_ai, services_proposals
from traceview.store import ai_registry, db

PAGE_KEY = "p000000000000000a"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", tempfile.mkdtemp())
    monkeypatch.delenv("TRACEVIEW_AI_PROVIDER", raising=False)
    settings.reset_settings()
    db.close()
    from traceview.app import create_app

    with TestClient(create_app()) as c:
        yield c
    db.close()
    settings.reset_settings()


def _stub(monkeypatch, result=None, exc=None):
    def fake(trace_id, action_key, **kw):
        if exc:
            raise exc
        return result if result is not None else {
            "proposal": {"id": "a-x", "status": "proposed"}, "warnings": []}

    monkeypatch.setattr(services_ai, "analyze_step", fake)


# ---------------------------------------------------------------------------
# 挂载位置（§9 / §12 P2-4 验收）
# ---------------------------------------------------------------------------


def test_ai_routes_are_registered_and_before_mount():
    """★ 必须在 app.mount('/') 之前：Mount 会吞掉所有未匹配路径。"""
    from traceview.app import create_app

    app = create_app()
    paths = set(app.openapi()["paths"])
    for p in ("/api/ai/analyze", "/api/ai/analyze-batch", "/api/ai/proposals",
              "/api/ai/proposals/{proposal_id}/approve",
              "/api/ai/proposals/{proposal_id}/reject",
              "/api/ai/jobs/{job_id}", "/api/ai/config"):
        assert p in paths, f"{p} 没注册（可能被 Mount 吞了）"
    # 真发一个请求，确认不是只出现在 schema 里
    from starlette.testclient import TestClient

    with TestClient(app) as c:
        r = c.get("/api/ai/proposals", params={"page_key": PAGE_KEY})
        assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# 9.1 analyze：成功 + 5 类错误映射
# ---------------------------------------------------------------------------


def test_analyze_success(client, monkeypatch):
    _stub(monkeypatch, result={"proposal": {"id": "a-1", "status": "proposed"},
                               "warnings": ["w"]})
    r = client.post("/api/ai/analyze", json={"trace_id": 3, "action_key": "call@21"})
    assert r.status_code == 200
    assert r.json()["proposal"]["id"] == "a-1"
    assert r.json()["warnings"] == ["w"]


@pytest.mark.parametrize("error,status,extra", [
    ("no_archive", 409, ""),
    ("ai_disabled", 503, ""),
    ("invalid_output", 422, "RAW_SUMMARY"),
    ("upstream_error", 502, ""),
])
def test_analyze_error_mapping(client, monkeypatch, error, status, extra):
    _stub(monkeypatch, exc=services_ai.AIError(error, "人可读原因",
                                               status=status, raw=extra))
    r = client.post("/api/ai/analyze", json={"trace_id": 3, "action_key": "call@21"})
    assert r.status_code == status
    body = r.json()
    assert body["error"] == error
    if extra:
        assert body["detail"].startswith("人可读原因")
        assert body["detail"].endswith(f"raw={extra}")
    else:
        assert body["detail"] == "人可读原因"


def test_analyze_invalid_output_truncates_raw(client, monkeypatch):
    _stub(monkeypatch, exc=services_ai.AIError(
        "invalid_output", "两次都不合", status=422, raw="x" * 2000))
    r = client.post("/api/ai/analyze", json={"trace_id": 3, "action_key": "call@21"})
    body = r.json()
    assert body["error"] == "invalid_output"
    assert body["detail"].count("x") == 500   # raw 截断到 500


def test_analyze_requires_action_key(client):
    r = client.post("/api/ai/analyze", json={"trace_id": 3})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# 9.3 / 9.4 提案与审批
# ---------------------------------------------------------------------------


def test_list_proposals_uses_brief(client):
    import json

    from traceview.store import layout

    layout.page_proposals(PAGE_KEY).parent.mkdir(parents=True, exist_ok=True)
    layout.page_proposals(PAGE_KEY).write_text(json.dumps({
        "page_key": PAGE_KEY, "proposals_version": "proposals/1", "revision": 1,
        "saved_at": "", "items": [{
            "id": "a-1", "seq": 0, "status": "proposed", "created_at": "2026-01-01",
            "created_by": "ai", "model": "m", "trace_id": 3, "action_key": "call@1",
            "archive_key": "ak", "proposal": {"kind": "single", "selector": "#x",
                                              "confidence": 0.9, "why": "因为文本匹配"},
            "verification": {"evaluated": True, "status": "hit", "hits": 1,
                             "members_checked": 0, "extra": "不该出现在 brief"},
            "decided_by": None, "decided_at": None,
            "applied_locator_id": None, "failure_reason": None,
        }]}, ensure_ascii=False), encoding="utf-8")

    r = client.get("/api/ai/proposals", params={"page_key": PAGE_KEY})
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert "why" not in item["proposal"]
    assert set(item["verification"]) == {"evaluated", "status", "hits"}
    assert "同一 page_key" in r.json()["limits"][0]


def test_approve_failure_is_still_200(client):
    """§9.4：apply_failed 是业务结果，HTTP 仍是 200。"""
    import json

    from traceview.store import layout

    layout.page_proposals(PAGE_KEY).parent.mkdir(parents=True, exist_ok=True)
    layout.page_proposals(PAGE_KEY).write_text(json.dumps({
        "page_key": PAGE_KEY, "proposals_version": "proposals/1", "revision": 1,
        "saved_at": "", "items": [{
            "id": "a-1", "seq": 0, "status": "approved", "created_at": "2026-01-01",
            "created_by": "ai", "model": "m", "trace_id": 3, "action_key": "call@1",
            "archive_key": "ak", "proposal": {"kind": "none", "selector": ""},
            "verification": {}, "decided_by": "human",
            "decided_at": "2026-01-01", "applied_locator_id": None,
            "failure_reason": None,
        }]}, ensure_ascii=False), encoding="utf-8")
    # 没有 regions.json → 兜底块找不到 → apply_failed
    r = client.post(f"/api/ai/proposals/a-1/approve",
                    params={"page_key": PAGE_KEY}, json={"decided_by": "human"})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["status"] == "apply_failed"
    assert r.json()["locator"] is None


def test_reject(client):
    import json

    from traceview.store import layout

    layout.page_proposals(PAGE_KEY).parent.mkdir(parents=True, exist_ok=True)
    layout.page_proposals(PAGE_KEY).write_text(json.dumps({
        "page_key": PAGE_KEY, "proposals_version": "proposals/1", "revision": 1,
        "saved_at": "", "items": [{
            "id": "a-1", "seq": 0, "status": "proposed", "created_at": "2026-01-01",
            "created_by": "ai", "model": "m", "trace_id": 3, "action_key": "call@1",
            "archive_key": "ak", "proposal": {}, "verification": {},
            "decided_by": None, "decided_at": None,
            "applied_locator_id": None, "failure_reason": None,
        }]}, ensure_ascii=False), encoding="utf-8")
    r = client.post("/api/ai/proposals/a-1/reject",
                    params={"page_key": PAGE_KEY}, json={"decided_by": "human"})
    assert r.status_code == 200 and r.json()["item"]["status"] == "rejected"


# ---------------------------------------------------------------------------
# 9.2 batch / jobs
# ---------------------------------------------------------------------------


def test_batch_requires_page_key_for_page_scope(client):
    r = client.post("/api/ai/analyze-batch", json={"trace_id": 3, "scope": "page"})
    assert r.status_code == 422


def test_batch_returns_202_and_job_progress(client, monkeypatch):
    _stub(monkeypatch, result={"proposal": {"id": "a-x"}, "warnings": []})
    r = client.post("/api/ai/analyze-batch", json={
        "trace_id": 3, "scope": "trace", "action_keys": ["call@1"], "limit": 20})
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    assert r.json()["total"] == 1
    # 等后台线程跑完（同步桩，很快）
    import time

    for _ in range(50):
        j = client.get(f"/api/ai/jobs/{job_id}").json()
        if j["status"] != "running":
            break
        time.sleep(0.01)
    assert j["status"] == "done" and j["done"] == 1
    assert j["proposals"] == ["a-x"]


def test_job_not_found(client):
    r = client.get("/api/ai/jobs/j-nope")
    assert r.status_code == 404
    # 顶层形状（旧断言读 detail["error"] 其实是在固化嵌套 bug）
    assert r.json()["error"] == "not_found"


def test_batch_single_failure_does_not_abort(client, monkeypatch):
    calls = {"n": 0}

    def fake(tid, ak, **kw):
        calls["n"] += 1
        if ak == "call@1":
            raise services_ai.AIError("no_archive", "无归档", status=409)
        return {"proposal": {"id": "a-2"}, "warnings": []}

    monkeypatch.setattr(services_ai, "analyze_step", fake)
    r = client.post("/api/ai/analyze-batch", json={
        "trace_id": 3, "scope": "trace", "action_keys": ["call@1", "call@2"]})
    import time

    jid = r.json()["job_id"]
    for _ in range(50):
        j = client.get(f"/api/ai/jobs/{jid}").json()
        if j["status"] != "running":
            break
        time.sleep(0.01)
    assert calls["n"] == 2, "单步失败不该中断整批"
    assert j["done"] == 2 and j["failed"] == 1 and j["proposals"] == ["a-2"]


# ---------------------------------------------------------------------------
# config 掩码（§8.4）
# ---------------------------------------------------------------------------


def test_list_proposals_by_trace_for_inspector(client):
    """§12 P3-3 的数据面：Inspector 只有 trace_id + action_key，没有 pageKey。"""
    import json

    from traceview.store import layout

    pk = "p000000000000000b"
    layout.page_proposals(pk).parent.mkdir(parents=True, exist_ok=True)
    def item(i, trace_id, action_key, status="proposed"):
        return {"id": f"a-{i}", "seq": i, "status": status,
                "created_at": f"2026-01-0{i+1}", "created_by": "ai", "model": "m",
                "trace_id": trace_id, "action_key": action_key, "archive_key": "ak",
                "proposal": {"kind": "single", "selector": "#x"},
                "verification": {}, "decided_by": None, "decided_at": None,
                "applied_locator_id": None, "failure_reason": None}
    layout.page_proposals(pk).write_text(json.dumps({
        "page_key": pk, "proposals_version": "proposals/1", "revision": 1,
        "saved_at": "", "items": [item(0, 3, "call@1"), item(1, 3, "call@2"),
                                  item(2, 9, "call@1")]}, ensure_ascii=False),
        encoding="utf-8")

    r = client.get("/api/ai/proposals", params={"trace_id": 3, "action_key": "call@1"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1 and body["items"][0]["id"] == "a-0"

    # 不带 page_key 也不带 trace_id → 422
    assert client.get("/api/ai/proposals").status_code == 422
    # 原契约 ?page_key= 仍然有效
    assert client.get("/api/ai/proposals", params={"page_key": pk}).status_code == 200


def test_batch_same_request_twice_gets_distinct_jobs(client, monkeypatch):
    """★ 同参数重复提交必须是**两个** job，不能覆盖正在跑的那个。

    回归：job_id 曾只由请求参数哈希派生，第二次提交算出同一个 id 并把
    仍在跑的 job 字典整份覆盖 —— 两个线程往同一份计数累加，实测
    done=4/total=2、两批 proposals 混在一起，前端进度条超过 100%。
    """
    import time

    calls = {"n": 0}

    def slow(tid, ak, **kw):
        calls["n"] += 1
        time.sleep(0.25)
        return {"proposal": {"id": f"a-{calls['n']}"}, "warnings": []}

    monkeypatch.setattr(services_ai, "analyze_step", slow)
    body = {"trace_id": 3, "scope": "trace", "action_keys": ["call@1", "call@2"]}
    j1 = client.post("/api/ai/analyze-batch", json=body).json()["job_id"]
    j2 = client.post("/api/ai/analyze-batch", json=body).json()["job_id"]
    assert j1 != j2, "同参数重复提交必须得到不同的 job_id"

    for _ in range(80):
        a = client.get(f"/api/ai/jobs/{j1}").json()
        b = client.get(f"/api/ai/jobs/{j2}").json()
        if a["status"] != "running" and b["status"] != "running":
            break
        time.sleep(0.02)

    # 两个 job 各自独立计数，都不该超过自己的 total
    for job in (a, b):
        assert job["done"] == job["total"] == 2, job
        assert len(job["proposals"]) == 2, job


def test_jobs_table_is_bounded(monkeypatch):
    """★ ``_JOBS`` 必须是有界的；否则长期运行只增不减。"""
    from traceview.api import routes_ai

    monkeypatch.setattr(routes_ai, "_MAX_FINISHED_JOBS", 3)
    with routes_ai._JOBS_LOCK:
        routes_ai._JOBS.clear()
        for i in range(10):
            routes_ai._JOBS[f"j-old{i}"] = {
                "job_id": f"j-old{i}", "status": "done", "total": 1,
                "done": 1, "failed": 0, "proposals": [],
            }
        routes_ai._prune_jobs_locked()
        left = list(routes_ai._JOBS)
    assert len(left) == 3, f"只该保留 3 条已完成的：{left}"
    assert left == ["j-old7", "j-old8", "j-old9"], f"应丢最旧的：{left}"


def test_prune_never_drops_running_job(monkeypatch):
    """运行中的 job 绝不能丢 —— 丢了后台线程会 KeyError。"""
    from traceview.api import routes_ai

    monkeypatch.setattr(routes_ai, "_MAX_FINISHED_JOBS", 1)
    with routes_ai._JOBS_LOCK:
        routes_ai._JOBS.clear()
        for i in range(5):
            routes_ai._JOBS[f"j-done{i}"] = {
                "job_id": f"j-done{i}", "status": "done", "total": 1,
                "done": 1, "failed": 0, "proposals": [],
            }
        routes_ai._JOBS["j-live"] = {
            "job_id": "j-live", "status": "running", "total": 5,
            "done": 0, "failed": 0, "proposals": [],
        }
        routes_ai._prune_jobs_locked()
        left = set(routes_ai._JOBS)
    assert "j-live" in left, "运行中的 job 被 prune 掉了"
    assert len([k for k in left if k.startswith("j-done")]) == 1


@pytest.mark.parametrize("method,path,body,status,error", [
    ("post", "/api/ai/analyze-batch", {"trace_id": 3, "scope": "page"}, 422,
     "bad_arguments"),
    ("get", "/api/ai/jobs/j-does-not-exist", None, 404, "not_found"),
    ("get", "/api/ai/proposals", None, 422, "bad_arguments"),
])
def test_every_error_body_has_top_level_error(client, method, path, body, status, error):
    """★ 所有错误体必须是**顶层** ``{"error","detail"}``，不能嵌在 detail 里。

    回归：``routes_ai`` 里有 4 处用了 ``HTTPException(detail={...})``，
    FastAPI 会再包一层变成 ``{"detail": {"error": ...}}``。而前端
    ``client.ts::request`` 只读顶层 ``body.error``，嵌套之后它读不到机器码，
    还会把 dict ``JSON.stringify`` 成一坨字符串甩给用户。同一个文件里
    两套错误形状是最难查的那种不一致。
    """
    r = getattr(client, method)(path, **({"json": body} if body else {}))
    assert r.status_code == status, r.text
    payload = r.json()
    assert "error" in payload, f"顶层没有 error，实际形状：{payload}"
    assert payload["error"] == error
    # detail 必须是人可读字符串，不是嵌套 dict
    assert isinstance(payload["detail"], str), (
        f"detail 应是字符串（人话），实际 {type(payload['detail']).__name__}: {payload['detail']}")


def test_service_layer_errors_also_have_top_level_error(client):
    """★ service 层抛的 HTTPException 也要被重包成顶层形状。

    回归：``services_proposals`` 沿用项目既有约定抛 ``HTTPException``，
    产出的是 ``{"detail": "提案 a-x 不存在"}`` —— 没有 ``error``。
    前端 client.ts 只读顶层 ``body.error``，于是这些错误退化成
    ``http_404`` 之类的兜底码。路由层的 ``_fail`` 只管了自己 raise 的，
    从 service 漏出来的这些没被覆盖。
    """
    # 提案不存在 → 404
    r = client.get("/api/ai/proposals/a-does-not-exist",
                   params={"page_key": PAGE_KEY})
    assert r.status_code == 404
    body = r.json()
    assert "error" in body and body["error"] == "not_found", body
    assert isinstance(body["detail"], str)

    # status 非法 → 422
    r2 = client.get("/api/ai/proposals",
                    params={"page_key": PAGE_KEY, "status": "nonsense"})
    assert r2.status_code == 422
    assert r2.json()["error"] == "bad_arguments", r2.json()

    # 批准不存在的提案 → 404
    r3 = client.post("/api/ai/proposals/a-nope/approve",
                     params={"page_key": PAGE_KEY}, json={"decided_by": "human"})
    assert r3.status_code == 404
    assert r3.json()["error"] == "not_found", r3.json()


def test_config_masks_key(client):
    ai_registry.save_config("default", {"api_key": "sk-abcdefghijklmnopqrst"}, None)
    r = client.get("/api/ai/config")
    assert r.status_code == 200
    body = r.json()
    assert body["config"]["api_key"] == "sk-…qrst"
    assert "sk-abcdefghijklmnopqrst" not in str(body)
    assert body["disabled_by_env"] is False


def test_config_reports_env_disabled(client, monkeypatch):
    monkeypatch.setenv("TRACEVIEW_AI_PROVIDER", "none")
    settings.reset_settings()
    r = client.get("/api/ai/config")
    assert r.json()["disabled_by_env"] is True
    settings.reset_settings()
