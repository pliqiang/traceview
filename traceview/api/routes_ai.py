"""AI 定位的 HTTP 入口（``api/routes_ai.py``，§9）。

★ 一个内核、两个入口、MCP 零改动（D1 / §2 第 6 问）：
  ``services_ai.analyze_step`` 是唯一内核，这里只是「参数校验 → 调 service
  → 返回」的薄层。``analyze_step`` 不进 ``_SPECS``，也不进 ``mcp_tool_tiers``。

全部挂在 ``/api/ai`` 下，**include_router 必须排在 app.mount("/") 之前**
（Mount 会吞掉所有未匹配路径，app.py 已有这条注释）。

错误映射（§9.1）：``AIError`` 在这里转成对应状态码的 JSON；
``NotFound`` 由 app.py 的全局处理器映射成 404 ``not_found``。
"""
from __future__ import annotations

import hashlib
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from traceview.api import services_ai, services_proposals
from traceview.settings import get_settings
from traceview.store import ai_registry, db, index_db

router = APIRouter(prefix="/api/ai", tags=["ai"])


def _fail(status: int, error: str, detail: str) -> JSONResponse:
    """所有非 ``AIError`` 的错误都走这里，保证**顶层**形状一致。

    ★ 为什么不直接 ``raise HTTPException(detail={...})``：FastAPI 会把整个
      dict 再包一层，变成 ``{"detail": {"error": ..., "detail": ...}}``，
      而前端 ``client.ts::request`` 只读顶层的 ``body.error`` / ``body.detail``。
      嵌套之后它读不到机器码，还会把 dict ``JSON.stringify`` 成一坨字符串
      甩给用户。同一个文件里两套错误形状是最难查的那种不一致 ——
      所以 ``_error``（AIError 路径）与本函数必须产出一模一样的形状。
    """
    return JSONResponse(
        status_code=status, content={"error": error, "detail": detail}
    )


def _error(exc: services_ai.AIError) -> JSONResponse:
    """``AIError`` → HTTP 错误体（§9.1 表格）。形状见 :func:`_fail`。"""
    detail: Any = exc.detail
    if exc.error == "invalid_output" and exc.raw:
        # §9.1：带原始输出摘要，方便排查模型到底吐了什么
        detail = f"{exc.detail}｜raw={exc.raw[:500]}"
    return _fail(exc.status, exc.error, detail)


#: ``services_proposals`` 抛 ``HTTPException`` 时的状态码 → 机器码。
#: ★ 服务层沿用项目既有的"抛 HTTPException"，但它产出的响应体是
#:   ``{"detail": "..."}``（没有 `error`），与 AI 端点约定的顶层形状不一致。
#:   前端 client.ts 只读顶层 `body.error`，于是这些错误退化成 ``http_422``
#:   之类的兜底码。路由层统一重包，比让服务层认识 HTTP 形状更分层清晰。
_STATUS_ERROR = {
    400: "bad_arguments", 404: "not_found", 409: "conflict", 422: "bad_arguments",
}


def _from_http(exc: HTTPException) -> JSONResponse:
    detail = exc.detail
    # 服务层已给结构化 detail（{"error","detail"}）就直接用，否则按状态码推
    if isinstance(detail, dict) and "error" in detail:
        return _fail(exc.status_code, str(detail["error"]),
                     str(detail.get("detail") or ""))
    return _fail(
        exc.status_code,
        _STATUS_ERROR.get(exc.status_code, f"http_{exc.status_code}"),
        str(detail),
    )


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------


class AnalyzeBody(BaseModel):
    trace_id: int
    action_key: str = Field(min_length=1)
    archive_key: str = ""
    model: str = ""


class BatchBody(BaseModel):
    trace_id: int
    scope: str = Field(default="page", pattern="^(page|trace)$")
    page_key: str = ""
    action_keys: list[str] = Field(default_factory=list)
    limit: int = Field(default=20, ge=1, le=100)


class DecideBody(BaseModel):
    decided_by: str = "human"


# ---------------------------------------------------------------------------
# 9.1 单步分析
# ---------------------------------------------------------------------------


@router.post("/analyze")
def analyze(body: AnalyzeBody):
    """单 step 的 AI 定位分析 → 一条 ``proposed`` 提案（等人审批）。"""
    try:
        return services_ai.analyze_step(
            body.trace_id, body.action_key,
            archive_key=body.archive_key, model=body.model,
        )
    except services_ai.AIError as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# 9.2 批量扫描（后台 job）
# ---------------------------------------------------------------------------

#: 进程内 job 表。与 ``store/call_stats.py`` 同一形态：单进程、
#: ``threading.Thread(daemon=True)``。**不用 asyncio.create_task** ——
#: ``analyze_step`` 是同步的、跑在 anyio.to_thread 里，没有事件循环可用。
_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()

#: 已完成 job 的保留上限。``_JOBS`` 是纯内存表，不设上限就是**无界增长**：
#: 每个不同的 (trace, scope, page, action_keys) 组合都留一份，长期跑下去
#: 只增不减。超出时按插入顺序丢最旧的已完成项（dict 保序），
#: 仍在 ``running`` 的一律不丢 —— 丢掉正在写的那条会让后台线程 KeyError。
_MAX_FINISHED_JOBS = 64


def _prune_jobs_locked() -> None:
    """丢弃最旧的已完成 job。**调用方必须已持 ``_JOBS_LOCK``。**"""
    finished = [jid for jid, j in _JOBS.items() if j.get("status") != "running"]
    for jid in finished[: max(0, len(finished) - _MAX_FINISHED_JOBS)]:
        _JOBS.pop(jid, None)


def _pick_actions(body: BatchBody) -> list[str]:
    """按 scope 自动挑 action_keys（§9.2：空 = 自动挑选）。"""
    if body.action_keys:
        return list(dict.fromkeys(body.action_keys))[: body.limit]
    if body.scope == "trace":
        rows = index_db.list_actions(body.trace_id) or []
        return [str(r.get("action_key") or "") for r in rows
                if str(r.get("action_key") or "")][: body.limit]

    # page 级：只挑"该页有归档"的 action。归档 manifest 存了
    # source_trace_id / host / path_pattern，用现成的 archive_page_key
    # 派生比较即可（不建第二份索引，也不反查 page.json）。
    from traceview.api import services_materialize, services_pages

    keys: list[str] = []
    for m in services_materialize.list_archives():
        if int(m.get("source_trace_id") or -1) != body.trace_id:
            continue
        if services_pages.archive_page_key(m) != body.page_key:
            continue
        ak = str(m.get("source_action_key") or "")
        if ak and ak not in keys:
            keys.append(ak)
    return keys[: body.limit]


def _run_batch(job_id: str, body: BatchBody, action_keys: list[str]) -> None:
    """后台逐个调内核。**单步失败不中断整批**（记 failed + 继续）。"""
    for ak in action_keys:
        try:
            out = services_ai.analyze_step(body.trace_id, ak, model="")
            pid = out["proposal"]["id"]
        except Exception:  # noqa: BLE001
            # 每步都要推进 done，否则前端进度条会永久停在 running（§9.2）
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job is None:      # 已被 prune：线程自己收尾退出
                    return
                job["failed"] += 1
                job["done"] += 1
            continue
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job is None:
                return
            job["proposals"].append(pid)
            job["done"] += 1
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:          # 被 prune 过就没必要再收尾
            job["status"] = "failed" if job["failed"] and not job["proposals"] else "done"


@router.post("/analyze-batch", status_code=202)
def analyze_batch(body: BatchBody) -> dict:
    """整页 / 整包扫描 → 202 + job_id，进度查 ``GET /jobs/{id}``。"""
    if body.scope == "page" and not body.page_key:
        return _fail(422, "bad_arguments", "scope=page 时 page_key 必填")
    action_keys = _pick_actions(body)
    # ★ job_id 必须**每次唯一**，不能只由请求参数派生：同参数重复提交会算出
    #   同一个 id，第二次的 ``_JOBS[job_id] = {...}`` 会把**仍在跑**的第一个
    #   job 覆盖掉，于是两个线程往同一份计数里累加 —— 实测 done=4/total=2、
    #   proposals 混进两批，前端进度条超过 100% 且无法区分是哪一次。
    #   保留参数哈希做前缀（便于人眼关联"这是哪一类扫描"），加序号保证唯一。
    base = hashlib.sha1(
        f"{body.trace_id}|{body.scope}|{body.page_key}|{action_keys}".encode()
    ).hexdigest()[:6]
    with _JOBS_LOCK:
        job_id = f"j-{base}"
        n = 1
        while job_id in _JOBS:      # 撞了就加后缀，绝不覆盖已有 job
            job_id = f"j-{base}-{n}"
            n += 1
        _JOBS[job_id] = {
            "job_id": job_id, "status": "running", "total": len(action_keys),
            "done": 0, "failed": 0, "proposals": [],
        }
        _prune_jobs_locked()
    t = threading.Thread(target=_run_batch, args=(job_id, body, action_keys),
                         name=f"ai-batch-{job_id}", daemon=True)
    t.start()
    return {"job_id": job_id, "total": len(action_keys)}


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return _fail(404, "not_found", f"job {job_id} 不存在")
        # ★ 深拷贝一份再出锁：``proposals`` 是 list，浅拷贝会让序列化阶段
        #   读到后台线程正在 append 的同一个对象（RuntimeError 或半截列表）。
        return {**job, "proposals": list(job.get("proposals") or [])}


# ---------------------------------------------------------------------------
# 9.3 提案列表
# ---------------------------------------------------------------------------


@router.get("/proposals")
def list_proposals(
    page_key: str = Query(default=""),
    status: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    trace_id: int | None = Query(default=None),
    action_key: str = Query(default=""),
) -> dict:
    """提案列表（§9.3）。

    ``page_key`` 是主入口。另有两个可选的**只读筛选**：
    ``trace_id``（跨页聚合，供 Inspector 的只读 tab 用）与 ``action_key``。
    它们是实现期对 §9.3 的小幅扩展：Inspector 只有 trace_id + action_key，
    没有 page_key，而方案 §12 P3-3 要求"单 step 预览"。不给 page_key 时
    扫 ``pages/`` 下所有 proposals.json 并按 trace_id 聚合 —— 目录很小，
    不需要建第二份索引。
    """
    if page_key:
        try:
            return services_proposals.list_proposals(
                page_key, status=status, limit=limit)
        except HTTPException as exc:
            return _from_http(exc)
    if trace_id is None:
        return _fail(422, "bad_arguments", "page_key 或 trace_id 必填其一")

    import json

    from traceview.store import layout

    items: list[dict] = []
    root = layout.pages_root()
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.endswith(".tmp"):
                continue
            path = layout.page_proposals(child.name)
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            for it in data.get("items") or []:
                if int(it.get("trace_id") or -1) != trace_id:
                    continue
                if action_key and str(it.get("action_key") or "") != action_key:
                    continue
                if status and str(it.get("status") or "") != status:
                    continue
                items.append(it)
    items.sort(key=lambda i: (int(i.get("seq") or 0),
                              str(i.get("created_at") or "")), reverse=True)
    total = len(items)
    return {
        "page_key": "",
        "total": total,
        "returned": len(items[:limit]),
        "items": items[:limit],
        "limits": ["按 trace_id 跨页聚合（Inspector 只读预览用）；跨页请分别查"],
    }


@router.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: str, page_key: str = Query(..., min_length=1)):
    try:
        return services_proposals.get_proposal(page_key, proposal_id)
    except HTTPException as exc:
        return _from_http(exc)


# ---------------------------------------------------------------------------
# 9.4 审批
# ---------------------------------------------------------------------------


@router.post("/proposals/{proposal_id}/approve")
def approve(proposal_id: str, body: DecideBody,
            page_key: str = Query(..., min_length=1)):
    """批准 → merge。**失败仍 200**（业务结果，不是传输故障，§9.4）。"""
    try:
        return services_proposals.approve_proposal(
            page_key, proposal_id, decided_by=body.decided_by)
    except HTTPException as exc:
        return _from_http(exc)


@router.post("/proposals/{proposal_id}/reject")
def reject(proposal_id: str, body: DecideBody,
           page_key: str = Query(..., min_length=1)):
    try:
        return {"item": services_proposals.reject_proposal(
            page_key, proposal_id, decided_by=body.decided_by)}
    except HTTPException as exc:
        return _from_http(exc)


# ---------------------------------------------------------------------------
# 配置（§8.4 的掩码边界）
# ---------------------------------------------------------------------------


@router.get("/config")
def get_config():
    """返回掩码后的配置。**全 key 绝不出现在这里**。"""
    db.init_schema()   # 端点自保：表可能还没建
    pub = ai_registry.public_config("default")
    if pub is None:
        return _fail(404, "not_found", "没有 AI provider 配置")
    return {
        "config": pub,
        "disabled_by_env": str(get_settings().ai_provider or "").lower() == "none",
    }


__all__ = ["router"]
