"""MCP 工具面（``/mcp/ai``）—— 还没接 MCP 协议，先把手搓 HTTP 契约定下来。

为什么要这一层：MCP 客户端真正需要的是**工具清单 + 工具调用**两件事
（``tools/list`` 与 ``tools/call``）。这里就用两个最朴素的 HTTP 动作把它们
表达出来::

    GET  /mcp/ai   → 工具清单（含 JSON Schema）
    POST /mcp/ai   → {"tool": "...", "arguments": {...}} → {"ok": true, "result": ...}

好处是 MCP 侧落地时只是个**转发适配器**（MCP tools/list → GET，
tools/call → POST），不用再实现一遍业务；而现阶段没有 MCP 客户端也能用
curl/HTTP 直接验证，不会出现"接上 MCP 才发现契约不对"。

六个工具的分工不是"数据不同"，是**问题不同**：

- ``list_steps``：这个 trace 有哪些步骤、每步点了什么 → 决定看哪一步
- ``get_view``：那一刻页面上有哪些可操作元素、locator 是什么 → 决定操作谁
- ``get_step_context``：这一步前后变了什么、有没有报错 → 解释/排障
- ``get_screenshot``：当时那一屏长什么样 → 版式/遮挡/弹窗层级
- ``list_network_requests``：这份 trace 调了哪些接口、哪个慢哪个报错 → 接口层排障
- ``get_network_request``：某一条请求的头 / 参数 / 正文 → 接口层对账
- ``trace_upload``：把一份 trace.zip 交给服务解析 → **入口**

★ 档位归属**不在这里写**：它是数据库里的数据（``store/mcp_registry``）。
这个文件只声明"有哪些工具、怎么调"，外加一个 ``tier`` 字段的**只读投影**
（由 ``api/mcp/tiers.py`` 在运行时注入），保证 MCP 门面与配置页同源。

刻意**不**把 ``/actions`` / ``/view`` / ``/context`` 原样搬到 MCP：
它们的响应是给人/前端看的（端点返回 25KB，其中大段是重复的 ``trace_id``、
``call_id``、``noise=false``、``error=null``）。工具响应直接计入 AI 上下文的
token，所以这里做的是"同一份数据的最小表述"，字段名保持一致以免出现第二套
词汇表。
"""
from __future__ import annotations

import base64
from typing import Any, Callable
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from traceview import __version__
from traceview.api import serializers, services
from traceview.model import NotFound
from traceview.store import index_db

router = APIRouter(prefix="/mcp/ai", tags=["mcp"])


class ToolCall(BaseModel):
    """一次工具调用。

    ``arguments`` 用 ``dict`` 而不是 union 模型：工具参数各不相同，
    为每个工具建一个 Pydantic 模型会让"加一个可选参数"变成改三处
    （schema 常量 / 模型 / 读取代码），而这里参数本来就少。
    参数校验在 ``_arg_*`` 里做，出错返回 422 并指明是哪个参数。
    """

    tool: str = Field(min_length=1, description="工具名，取自 GET /mcp/ai")
    arguments: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# 参数读取（唯一校验入口）
# ---------------------------------------------------------------------------


def _bad(name: str, expect: str) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"error": "bad_arguments", "argument": name, "expect": expect},
    )


def _req_int(args: dict, name: str) -> int:
    value = args.get(name)
    if value is None:
        raise _bad(name, "integer（必填）")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise _bad(name, "integer") from None


def _opt_int(args: dict, name: str, default: int) -> int:
    value = args.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise _bad(name, "integer") from None


def _opt_str(args: dict, name: str, default: str = "") -> str:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, str):
        raise _bad(name, "string")
    return value


def _opt_bool(args: dict, name: str, default: bool) -> bool:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _bad(name, "boolean")
    return value


def _enum(args: dict, name: str, allowed: tuple[str, ...], default: str) -> str:
    value = _opt_str(args, name, default)
    if value not in allowed:
        raise _bad(name, " | ".join(allowed))
    return value


# ---------------------------------------------------------------------------
# 工具 1：list_steps
# ---------------------------------------------------------------------------


def _list_steps(args: dict) -> dict:
    trace_id = _req_int(args, "trace_id")
    include_noise = _opt_bool(args, "include_noise", False)

    trace = index_db.get_trace(trace_id)
    rows = index_db.list_actions(trace_id, include_noise=include_noise)
    steps = [_step_brief(row) for row in rows]
    return {
        "trace_id": trace_id,
        "trace_key": trace["trace_key"],
        "total": len(steps),
        "steps": steps,
    }


def _step_brief(row: dict) -> dict:
    """一步的最小表述。

    省掉四个字段，每一个都是**恒等或空**的：``trace_id``（外层已给）、
    ``call_id``（== ``action_key``）、``noise``（默认已过滤，恒 false）、
    ``start_ms`` / ``end_ms``（相对时钟，跨进程无意义；保留 ``duration_ms``）。
    空串 / None 的键一律不输出——一个 ``"error": null`` 在 42 步里就是
    42 × 16 字节的纯噪声。

    ★ ``press`` 的按键名以 ``key`` 输出（解析层存在 ``input_value`` 列里）。
    不区分就会让 AI 把 "按 Enter" 读成 "输入了 Enter"。
    """
    out: dict = {"seq_no": row.get("seq_no"), "action_key": row.get("action_key")}
    for key in ("class", "method", "title", "selector", "page_url"):
        value = row.get(key)
        if value:
            out[key] = value
    is_press = str(row.get("method") or "") == "press"
    value = row.get("input_value")
    if value:
        out["key" if is_press else "input_value"] = value
    if row.get("point_x") is not None:
        out["point"] = [row.get("point_x"), row.get("point_y")]
    if row.get("duration_ms") is not None:
        out["duration_ms"] = row["duration_ms"]
    if row.get("error"):
        out["error"] = row["error"]
    return out


# ---------------------------------------------------------------------------
# 工具 2：get_view
# ---------------------------------------------------------------------------


def _get_view(args: dict) -> dict:
    trace_id = _req_int(args, "trace_id")
    action_key = _opt_str(args, "action_key")
    phase = _enum(args, "phase", ("before", "after", "input"), "after")
    mode = _enum(args, "mode", ("lite", "full", "interactive"), "lite")
    include_children = _opt_bool(args, "include_children", True)
    frame_id = _opt_str(args, "frame_id")
    seq = _opt_int(args, "seq", -1)

    index_db.get_trace(trace_id)
    frames = index_db.list_frames(trace_id)
    action = index_db.get_action(trace_id, action_key) if action_key else None
    if action_key and action is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "detail": f"action {action_key} 不存在"},
        )

    ref = services.resolve_ref(trace_id, frames, frame_id, seq, action, phase)
    view = services.build_view(
        trace_id=trace_id,
        ref=ref,
        frames=frames,
        action=action,
        mode=mode,
        include_children=include_children,
    )
    return serializers.view_to_dict(view)


# ---------------------------------------------------------------------------
# 工具 3：get_step_context
# ---------------------------------------------------------------------------


def _get_step_context(args: dict) -> dict:
    trace_id = _req_int(args, "trace_id")
    action_key = _opt_str(args, "action_key")
    if not action_key:
        raise _bad("action_key", "string（必填，取自 list_steps）")
    include_views = _opt_bool(args, "include_views", False)
    mode = _enum(args, "mode", ("lite", "full", "interactive"), "lite")
    limit = _opt_int(args, "limit", 20)

    index_db.get_trace(trace_id)
    action = index_db.get_action(trace_id, action_key)
    if action is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "detail": f"action {action_key} 不存在"},
        )
    frames = index_db.list_frames(trace_id)
    payload = services.step_context(
        trace_id,
        action,
        frames,
        include_views=include_views,
        mode=mode,
        limit=max(0, min(limit, 200)),
    )
    # HTTP 的 /context 保持原始 200 条日志（人排查要完整时间线）；
    # 工具响应里合并同内容，见 _logs_brief 的实测数据。
    payload["logs"] = _logs_brief(payload.get("logs") or [])
    return payload


_LOG_MESSAGE_MAX = 400
_LOG_DETAIL_MAX = 200


def _logs_brief(rows: list[dict]) -> list[dict]:
    """合并"同一句话重复 N 遍"的日志，并丢掉恒定字段。

    ★ 实测依据：``call@111``（一次 dblclick）挂了 **200 条** log，去重后只有
    **8 条不同内容**——Playwright 的可操作性重试循环把同样 8 句打印了 25 遍。
    原样返回 40KB，合并后约 1KB，而信息量**一点没少**（重复次数反而显式了）。

    同时丢掉 ``trace_id`` / ``call_id`` / ``kind`` / ``seq``：这四项在整个
    响应里恒等（已经按 action 和 kind='log' 查过了），实测占日志体积 33%。

    ``time`` 保留**首次**出现时间；``times`` 是出现次数。顺序按首次出现排，
    这样"先等待、后成功"的先后关系还在。
    """
    out: list[dict] = []
    index: dict[tuple[str, str], dict] = {}
    for row in rows:
        message = str(row.get("message") or "")[:_LOG_MESSAGE_MAX]
        key = (str(row.get("level") or ""), message)
        seen = index.get(key)
        if seen is not None:
            seen["times"] += 1
            continue
        item: dict = {"time": row.get("time"), "message": message, "times": 1}
        level = row.get("level")
        if level:
            item["level"] = level
        detail = row.get("detail")
        if detail:
            item["detail"] = str(detail)[:_LOG_DETAIL_MAX]
        index[key] = item
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# 工具 5：list_network_requests（清单 + 汇总）
# ---------------------------------------------------------------------------

#: 列表里每条请求保留的字段。
#:
#: 砍掉 ``host`` / ``mime`` / ``start_ms`` / ``has_body`` / ``is_api``：
#: 前两个在同一个站点内高度重复（``route`` 才是聚合维度），``start_ms`` 是
#: 单调时钟（跨进程无意义，``rel_ms`` 已经表达了先后），后两个都能由
#: ``resource_type`` 与 ``status`` 推出。
_NETWORK_BRIEF_KEYS = (
    "seq_no", "method", "url", "route", "status",
    "resource_type", "duration_ms", "size", "rel_ms",
)

#: MCP 侧响应体上限。给 AI 看正文是为了读字段，不是为了把整段 HTML 塞进上下文。
_MCP_BODY_LIMIT = 8 * 1024
#: 调用方可以要更多，但封顶 —— 一份 256KB 正文足够挤爆上下文。
_MCP_BODY_LIMIT_MAX = 256 * 1024


def _network_brief(item: dict) -> dict:
    out = {k: item[k] for k in _NETWORK_BRIEF_KEYS if item.get(k) is not None}
    if item.get("failure"):
        out["failure"] = item["failure"]
    return out


def _list_network_requests(args: dict) -> dict:
    trace_id = _req_int(args, "trace_id")
    q = _opt_str(args, "q")
    resource_type = _opt_str(args, "resource_type")
    api_only = _opt_bool(args, "api_only", False)
    only_errors = _opt_bool(args, "only_errors", False)
    limit = _opt_int(args, "limit", 40)

    index_db.get_trace(trace_id)
    payload = services.network_list(
        trace_id,
        q=q,
        resource_type=resource_type,
        only_api=api_only,
        only_errors=only_errors,
        limit=0,
    )
    items = payload["items"]
    keep = max(0, limit)
    return {
        "trace_id": trace_id,
        "total": payload["total"],
        "matched": payload["matched"],
        "summary": payload["summary"],
        "returned": min(len(items), keep),
        "items": [_network_brief(i) for i in items[:keep]],
    }


# ---------------------------------------------------------------------------
# 工具 6：get_network_request（单条完整信息）
# ---------------------------------------------------------------------------


def _get_network_request(args: dict) -> dict:
    """一条请求的全部信息：头、query、cookie、请求体、响应体、失败原因。

    ``seq_no`` 取自 ``list_network_requests`` 的 ``items[].seq_no``。
    """
    trace_id = _req_int(args, "trace_id")
    seq_no = _req_int(args, "seq_no")
    body_limit = min(max(0, _opt_int(args, "body_limit", _MCP_BODY_LIMIT)), _MCP_BODY_LIMIT_MAX)

    index_db.get_trace(trace_id)
    detail = services.network_detail(trace_id, seq_no, body_limit=body_limit or None)
    return {"found": True, "request": detail}


def _get_screenshot(args: dict) -> dict:
    trace_id = _req_int(args, "trace_id")
    action_key = _opt_str(args, "action_key")
    phase = _enum(args, "phase", ("before", "after"), "after")
    inline = _opt_bool(args, "inline", False)

    index_db.get_trace(trace_id)
    action = index_db.get_action(trace_id, action_key) if action_key else None
    if action_key and action is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "detail": f"action {action_key} 不存在"},
        )

    try:
        shot = services.screenshot(trace_id, action, phase)
    except NotFound as exc:
        # 没有录屏不是"出错"，是这个 trace 的属性 —— 返回结构化结果而不是异常
        return {"found": False, "reason": "no_screencast", "detail": str(exc)}

    query = f"phase={phase}"
    if action_key:
        query += f"&action_key={quote(action_key, safe='')}"
    out: dict = {
        "found": True,
        "url": f"/api/traces/{trace_id}/screenshot?{query}",
        "mime": shot["mime"],
        "width": shot["width"],
        "height": shot["height"],
        "bytes": len(shot["data"]),
        "ts_ms": shot["ts"],
        "delta_ms": shot["delta_ms"],
        "total_frames": shot["total_frames"],
    }
    if inline:
        out["base64"] = base64.b64encode(shot["data"]).decode("ascii")
    return out


# ---------------------------------------------------------------------------
# 工具 7：trace_upload（把 zip 交给服务解析）
# ---------------------------------------------------------------------------


def _trace_upload(args: dict) -> dict:
    """把一份 trace.zip 交给服务解析，返回可用的 ``trace_id``。

    ★ 为什么 MCP 需要这个工具：所有其它工具的第一个参数都是 ``trace_id``，
    但 AI 客户端拿不到这个 id 的途径——它既不能上传也不能列 trace。
    缺了这一个，整个工具面在"新 trace"上就断了。

    两种来源（二选一，都不给就报错）::

        {"url": "http://ci/.../trace.zip"}   远端下载
        {"path": "/data/traces/t.zip"}       服务器本地（需 TRACEVIEW_IMPORT_ROOT）

    刻意**不支持 base64 内联**：一份 9MB 的 trace 变成 12MB 文本塞进
    JSON-RPC，会先撞上传输层与上下文窗口，而不是撞上磁盘。真要内联，
    走 HTTP 的 multipart 端点。
    """
    url = _opt_str(args, "url")
    path = _opt_str(args, "path")
    original_name = _opt_str(args, "original_name")

    if bool(url) == bool(path):
        raise _bad("url/path", "二者必填其一（url 或 path）")

    from traceview.api import services_import

    if url:
        trace = services_import.ingest_url(url, original_name or None)
    else:
        from pathlib import Path

        trace = services_import.ingest_file(Path(path), original_name or None)

    return {
        "trace_id": trace["trace_id"],
        "trace_key": trace["trace_key"],
        "status": trace["status"],
        "action_count": trace["action_count"],
        "snapshot_count": trace["snapshot_count"],
        "next": f"用 trace_id={trace['trace_id']} 调 list_steps",
    }


# ---------------------------------------------------------------------------
# 工具 8：list_pages（URL 目录入口）
# ---------------------------------------------------------------------------


def _list_pages(args: dict) -> dict:
    """列出所有带标注的 URL 页面。

    ★ 返回的是**归一化路径**，不含 host：对外的主键是"哪个页面"，host 属于
      部署环境，暴露它对人没有增量信息。
    """
    q = _opt_str(args, "q").lower()
    limit = max(0, _opt_int(args, "limit", 50))

    from traceview.api import services_pages
    from traceview.store import db

    db.init_schema()
    tree = services_pages_pages_tree()

    items: list[dict] = []
    for node in tree:
        if q and q not in str(node.get("url") or "").lower():
            continue
        items.append(node)

    return {
        "total": len(items),
        "returned": min(len(items), limit),
        "pages": items[:limit],
        "next": "用 page_key 调 get_page 拿 DOM、切块与截图地址",
    }


def services_pages_pages_tree() -> list[dict]:
    """把 ``page_tree()`` 摊平成"一页一项"。

    树是 ``host → pattern``，而 MCP 调用方要的是"有哪些页面"的平表 ——
    它没有 host 的概念（也不该有）。摊平在这里做一次，别让每个调用方各摊一遍。
    """
    from traceview.api import services_materialize

    tree = services_materialize.page_tree()
    out: list[dict] = []
    for host in tree.get("hosts") or []:
        for pattern in host.get("patterns") or []:
            out.append(
                {
                    "page_key": pattern.get("page_key"),
                    "url": pattern.get("url") or pattern.get("path_pattern"),
                    "archive_count": pattern.get("archive_count") or 0,
                    "region_count": pattern.get("region_count") or 0,
                    "locator_count": pattern.get("locator_count") or 0,
                }
            )
    return out


# ---------------------------------------------------------------------------
# 工具 9：get_page（一个 URL 的完整画像）
# ---------------------------------------------------------------------------


def _get_page(args: dict) -> dict:
    page_key = _opt_str(args, "page_key")
    if not page_key:
        raise _bad("page_key", "string（必填，取自 list_pages）")
    archive_key = _opt_str(args, "archive_key")
    include_dom = _enum(args, "include_dom", ("none", "outline", "elements"), "outline")
    limit = _opt_int(args, "elements_limit", 60)

    from traceview.api import routes_pages, services_pages

    # 直接复用 HTTP 端点的实现：两处判据只能有一份
    body = routes_pages.get_page(
        page_key,
        archive_key=archive_key,
        include_dom=include_dom,
        elements_limit=max(0, min(limit, 400)),
    )

    # ★ 只在这一层裁剪 range：AI 问"这块在哪、多大"，答案是 x/y/w/h。
    #   viewport / scroll / observed_at 是**还原像素与核对截图**用的内部字段，
    #   每块多占 4 行、对判断没有增量。HTTP 面保留完整那份（人要核对框对不对）。
    #   两个面用途不同，所以不加参数开关，各给各的。
    for region in body.get("regions") or []:
        region["range"] = services_pages.brief_range(region.get("range"))
        for member in region.get("members") or []:
            member["range"] = services_pages.brief_range(member.get("range"))
    return body


# ---------------------------------------------------------------------------
# 工具 10：annotate_element（增 / 改 / 删标注）
# ---------------------------------------------------------------------------


def _annotate_element(args: dict) -> dict:
    """在切块上增/改/删/看元素标注。

    ★ 这是**写**操作：会改变归档旁边的页面级数据，所以归「全部工具」档，
      并进调用台账（``mcp_calls``，``actor="mcp"``）。

    ★ 为什么多一个 ``list`` 动作：切块的**名称 + 范围**在 ``get_page`` 的
      ``regions[]`` 里就够了（那是"这块在哪、多大"），但"这块里有哪些元素、
      各自 id 是什么"是改/删的前提。为它单开一个只读工具会让工具面变宽，
      而它和增改删是同一件事的四个动作 —— 合在一个工具里，参数表也只教一次。
    """
    action = _enum(args, "action", ("list", "add", "update", "delete"), "add")
    page_key = _opt_str(args, "page_key")
    if not page_key:
        raise _bad("page_key", "string（必填，取自 list_pages）")

    from traceview.api import services_locators, services_regions

    # 页面必须存在（不自动创建：让 AI 顺手造出空页面会污染目录树）
    from traceview.api import services_pages

    services_pages.read_meta(page_key)

    if action == "list":
        return _list_elements(page_key, args)

    if action == "add":
        region_id = _opt_str(args, "region_id")
        if not region_id:
            raise _bad("region_id", "string（必填，取自 get_page 的 regions[].id）")
        selector = _opt_str(args, "selector")
        if not selector:
            raise _bad("selector", "string（必填，页面内唯一的 CSS 选择器）")
        items = args.get("items")
        if items is not None and not isinstance(items, list):
            raise _bad("items", "array")
        payload_items = items or [
            {"selector": selector, "tag": _opt_str(args, "tag"), "text": _opt_str(args, "text")}
        ]
        result = services_locators.collect(
            page_key,
            region_id,
            {"items": payload_items},
            archive_key=_opt_str(args, "archive_key"),
            actor="mcp",
        )
        return {
            "action": "add",
            "added": result.get("added"),
            "updated": result.get("updated"),
            "total": result.get("total"),
            "written_to": {"page_key": page_key, "region_id": region_id},
        }

    # update / delete：两者都要 element_id
    locator_id = _opt_str(args, "element_id")
    if not locator_id:
        raise _bad(
            "element_id",
            "string（必填，取自 action=list 的 elements[].id，或 action=add 的返回）",
        )

    if action == "update":
        patch: dict = {}
        for key in ("name", "desc", "note"):
            value = args.get(key)
            if isinstance(value, str):
                patch[key] = value
        enabled = args.get("enabled")
        if isinstance(enabled, bool):
            patch["enabled"] = enabled
        if not patch:
            raise _bad("name/desc/note/enabled", "至少给一个要改的字段")
        data = services_locators.update_locator(page_key, locator_id, patch, actor="mcp")
        hit = next((l for l in data["locators"] if l.get("id") == locator_id), None)
        return {
            "action": "update",
            "element": _element_brief(hit),
            "written_to": {"page_key": page_key, "element_id": locator_id},
        }

    services_locators.delete_locator(page_key, locator_id)
    return {
        "action": "delete",
        "deleted": locator_id,
        "written_to": {"page_key": page_key, "element_id": locator_id},
    }


def _element_brief(loc: dict | None) -> dict:
    """一条标注的最小表述（不含 selector：它不是只读输出的内容）。"""
    if not loc:
        return {}
    return {
        key: loc[key]
        for key in ("id", "name", "desc", "note", "enabled", "tag", "text", "region_id")
        if loc.get(key) not in (None, "")
    }


def _list_elements(page_key: str, args: dict) -> dict:
    """列出某块（或整页）的元素标注：**名称 + 范围 + id**。

    ``range`` 就是存储里 ``local_box`` 的原样；``observed_in`` 说明这份几何来自
    哪一屏 —— 别的快照里位置未知，标 ``why`` 而不是给旧坐标。

    刻意**不返回 selector**：这个动作是"看清楚 + 拿到 id"，能不能点页面是
    另一回事（``selector`` 只在写入那一侧用得到，且不进只读输出）。
    """
    from traceview.api import services_locators, services_pages, services_regions

    region_id = _opt_str(args, "region_id")
    archive_key = _opt_str(args, "archive_key")

    regions = services_regions.read_regions(page_key)
    if region_id:
        region = next(
            (r for r in regions.get("regions") or [] if str(r.get("id")) == region_id),
            None,
        )
        if region is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "detail": f"区域 {region_id} 不存在"},
            )
    else:
        region = None

    locators = services_locators.read_locators(page_key)["locators"]
    if region_id:
        locators = [
            l for l in locators if str(l.get("region_id") or "") == region_id
        ]

    elements: list[dict] = []
    unnamed = 0
    for loc in locators:
        name = str(loc.get("name") or "")
        if not name:
            unnamed += 1
        item: dict = {
            "id": loc.get("id"),
            "name": name,
            "tag": loc.get("tag") or "",
            "region_id": loc.get("region_id") or "",
            # 与 get_page 同一口径：只给 x/y/w/h
            "range": services_pages.brief_range(loc.get("local_box")),
            "observed_in": loc.get("observed_in") or "",
        }
        if loc.get("text"):
            item["text"] = loc.get("text")
        if loc.get("orphaned"):
            item["orphaned"] = True
        # 几何只在"看同一份快照"时才算现在的位置
        if archive_key and item["observed_in"] and item["observed_in"] != archive_key:
            item["why"] = "geometry_from_other_snapshot"
        elements.append(item)

    out: dict = {
        "action": "list",
        "page_key": page_key,
        "archive_key": archive_key,
        "total": len(elements),
        "unnamed": unnamed,
        "elements": elements,
    }
    if region is not None:
        boxes = region.get("boxes") or {}
        out["region"] = {
            "id": region.get("id"),
            "name": region.get("name") or "",
            "kind": region.get("kind") or "block",
            "range": (
                services_pages.brief_range(boxes.get(archive_key))
                if archive_key
                else None
            ),
        }
        if archive_key and archive_key not in boxes:
            out["region"]["why"] = "not_annotated_in_archive"
            out["region"]["annotated_in"] = sorted(boxes)
    return out


# ---------------------------------------------------------------------------
# 工具 11：get_region_screenshot（切块截图）
# ---------------------------------------------------------------------------


def _compare_snapshots(args: dict) -> dict:
    """同一页面的两份快照，块级对比。

    ★ 直接复用 ``services_diff.compare``（HTTP 的 ``/diff`` 也调它）：
      两处的阈值、分类、``one_side`` 语义只能有一份实现 —— 否则 MCP 与页面
      会对"这块变没变"给出不同答案，而那种分歧最难查（两个界面各说各话）。

    ★ 不裁剪 ``limits``：它是这份 diff 的**使用说明**。MCP 调用方最容易跳过它，
      然后把"块几何没变"读成"页面没变"。
    """
    page_key = _opt_str(args, "page_key")
    left = _opt_str(args, "left")
    right = _opt_str(args, "right")
    if not page_key:
        raise _bad("page_key", "string（必填，取自 list_pages）")
    if not left or not right:
        raise _bad(
            "left/right",
            "string（两个都必填：left 是基准「之前」，right 是「现在」）",
        )

    from traceview.api import services_diff

    return services_diff.compare(page_key, left, right)


def _verify_locators(args: dict) -> dict:
    """把**旧屏**的定位拿到**新屏**上验证还匹配得上吗。

    ★ 直接复用 ``services_locator_verify.verify``（HTTP 的 ``/locator-verify``
      也调它）：四态判定与转移结论只能有一份实现 —— 否则 MCP 与页面会对
      "这条定位还准不准"给出不同答案，而那种分歧最难查（两个界面各说各话）。

    ★ 不裁剪 ``limits``：调用方最容易跳过它，然后把「只从旧屏取定位」
      读成「等于元素级全量 diff」。

    ★ 与 ``compare_snapshots`` 的分工要在描述里说清：那个比**块几何**，
      这个比**定位能不能匹配**。两者互补，不是替代。
    """
    page_key = _opt_str(args, "page_key")
    base = _opt_str(args, "base")
    head = _opt_str(args, "head")
    if not page_key:
        raise _bad("page_key", "string（必填，取自 list_pages）")
    if not base or not head:
        raise _bad(
            "base/head",
            "string（两个都必填：base 是基准「改造前」，head 是「改造后」）",
        )
    if base == head:
        raise _bad(
            "base/head",
            "两份不同的 archive_key（同一份自己比自己，每条都会是 ok，那不是结论）",
        )
    source = _opt_str(args, "source") or "both"
    if source not in ("saved", "collected", "both"):
        raise _bad("source", "saved | collected | both（默认 both）")
    limit = args.get("limit", 1000)
    try:
        limit_n = int(limit)
    except (TypeError, ValueError):
        raise _bad("limit", "integer（默认 1000，必须大于 0）") from None
    if limit_n <= 0:
        raise _bad("limit", "integer（必须大于 0）")

    from traceview.api import services_locator_verify, services_pages

    services_pages.read_meta(page_key)
    return services_locator_verify.verify(
        page_key, base, head, source=source, limit=limit_n
    )


def _get_region_screenshot(args: dict) -> dict:
    """取一块区域的真实截图。

    ``inline=true`` 时返回 ``{"image": {...}}``：MCP 那一层（``mcp/server.py``）
    会把它翻成真正的 ``ImageContent``，模型能直接看；HTTP 工具面则保留 base64。
    """
    page_key = _opt_str(args, "page_key")
    region_id = _opt_str(args, "region_id")
    if not page_key:
        raise _bad("page_key", "string（必填，取自 list_pages）")
    if not region_id:
        raise _bad("region_id", "string（必填，取自 get_page 的 regions[].id）")
    inline = _opt_bool(args, "inline", False)
    archive_key = _opt_str(args, "archive_key")

    from traceview.api import services_materialize, services_pages, services_regions, services_shot
    from traceview.settings import get_settings

    services_pages.read_meta(page_key)

    regions = services_regions.read_regions(page_key)
    region = next(
        (r for r in regions.get("regions") or [] if str(r.get("id")) == region_id), None
    )
    if region is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "detail": f"区域 {region_id} 不存在"},
        )

    boxes = region.get("boxes") or {}
    if not archive_key:
        # 取最近标注过的那份快照
        archive_key = (
            max(boxes, key=lambda k: str(boxes[k].get("observed_at") or "")) if boxes else ""
        )
    if not archive_key or archive_key not in boxes:
        return {
            "found": False,
            "reason": "not_annotated_in_archive",
            "detail": "这块区域在没有几何的快照上",
            "annotated_in": sorted(boxes),
        }

    manifest = services_materialize.read_manifest(archive_key)
    box = boxes[archive_key]
    shot = services_shot.render(archive_key, region_id, box, manifest)

    path = services_pages.shot_url(page_key, region_id, archive_key)
    out: dict = {
        "found": shot.get("png") is not None,
        # ★ 两个地址都给：
        #   ``url`` 是绝对地址，取自 ``TRACEVIEW_MCP_URL``（部署配置）。它**只是
        #     配置值的投影**，不保证对本机以外可达 —— 配置写的是 9411、服务实际
        #     跑在别的端口时，这个地址就是打不开的。所以同时给 ``url_path``：
        #     知道自己 base 的调用方可以从相对路径重建出能用的地址。
        #   宁可多给一个字段，也不要让调用方拿着一个"看起来对、实际连不上"
        #   的 URL 去猜。
        "url": f"{get_settings().mcp_public_url.rstrip('/')}{path}",
        "url_path": path,
        "mime": "image/png",
        "width": shot.get("width"),
        "height": shot.get("height"),
        "shot_version": shot.get("shot_version"),
        "archive_key": archive_key,
        "region": {"id": region.get("id"), "name": region.get("name") or ""},
        "resource_count": manifest.get("resource_count") or 0,
        "missing_resource_count": manifest.get("missing_resource_count") or 0,
    }
    if shot.get("png") is None:
        out["reason"] = shot.get("reason") or "render_failed"
        out["detail"] = shot.get("detail") or ""
        return out

    out["bytes"] = len(shot["png"])
    if inline:
        out["image"] = {
            "data": base64.b64encode(shot["png"]).decode("ascii"),
            "mime": "image/png",
        }
    return out


# ---------------------------------------------------------------------------
# 工具 13：get_locator_candidates（定位候选）
# ---------------------------------------------------------------------------


#: ``limit`` 的默认与上限。
#:
#: ★ 默认 40 与 ``list_network_requests`` 同一口径：一个元素通常 1–6 条候选，
#:   40 条 ≈ 十来个元素，够 AI 判断"这批里哪条能拿去用"，又不会一次吃掉几千 token。
#:   上限 200 是硬闸：``MAX_ELEMENTS_PER_PUT = 512`` 意味着真实分区可能有几百个
#:   元素，全给会把上下文挤爆。
_CANDIDATES_LIMIT_DEFAULT = 40
_CANDIDATES_LIMIT_MAX = 200

#: ``selectors`` 一次最多点名多少个（用满时与 ``_CANDIDATES_LIMIT_MAX`` 同量级）。
#:
#: ★ 为什么点名也必须有闸：点名**忽略** ``limit``（见 ``_get_locator_candidates``
#:   的说明），如果 selectors 本身不设上限，"忽略 limit"就等于把
#:   ``_CANDIDATES_LIMIT_MAX`` 这道硬闸整个绕过去了 —— 调用方传 5000 个
#:   selector 就能拿到 5000 个元素，而那道闸存在的理由（别挤爆上下文）依然成立。
#:   所以闸住"一次能问多少"，而不是"能回多少"。
_CANDIDATES_SELECTORS_MAX = 200


def _best_candidate(candidates: list[dict]) -> dict | None:
    """置信度最高的一条，方便调用方直接取用。

    ★ 不在响应里**替调用方选**（例如只回 best 不回列表）：候选的意义就在于
      "同一个元素有几种互相独立的写法，失效条件不同"。只给一条等于把
      "挑选"这个判断藏起来，而挑错的代价是拿一条用不了的定位去写脚本。

    ★ 同分取**列表里靠前**的那条（不重新排序）：列表本身已按 confidence 降序
      且稳定，再排一次只会让"列表第一条"与 ``best`` 不同 —— 那种不一致最难解释。
    """
    if not candidates:
        return None
    best = candidates[0]
    for item in candidates[1:]:
        if item.get("confidence", 0) > best.get("confidence", 0):
            best = item
    return best


def _get_locator_candidates(args: dict) -> dict:
    """一个页面在某份快照上的**元素定位候选**（前端同名生成器的服务端版本）。

    ★ 这是**只读**工具：只读 ``candidates.json`` 与它复算所需的两份既有文件
      （``locators.json`` 的 selector 列表、归档冻结视图），**不写任何东西**
      —— 除了"磁盘上没有候选时把复算结果写回候选层"。那一写落在非正式层
      （``candidates.json``），不会改 ``locators.json``、不改 ``get_page`` 的
      任何响应形状，所以档位定 ``read``（只花 token，与 ``list_pages``/
      ``get_page`` 同级）。

    ★ ``selectors`` 留空 = 该归档全部。给了一组 selector 时就只回这些 ——
      调用方通常从 ``get_page`` / ``annotate_element`` 拿到具体某几条，
      全量返回会让 AI 在一堆自己没问的元素里找。
    """
    page_key = _opt_str(args, "page_key")
    if not page_key:
        raise _bad("page_key", "string（必填，取自 list_pages）")
    archive_key = _opt_str(args, "archive_key")

    # ---------------------------------------------------------------------
    # ``selectors`` 的三种状态必须**分开**（F3/F5 就是混在一起的后果）
    # ---------------------------------------------------------------------
    # - **没传**（``None`` / 键不存在）→ 不点名，回该归档全部；
    # - **显式空清单**（``[]``）→ 调用方说"我要这 0 个"，就该回 0 个。
    #   旧实现把 ``[]`` 当成"不点名"（``wanted = selectors or list(by_selector)``
    #   的 ``or`` 让空列表落到右边），于是调用方要 0 个、拿到 40 个；
    # - **点名**（非空清单）→ 只回这些。
    #
    # ★ 这个三态**不能**用 ``selectors or ...`` 表达：``or`` 把"空"和"没给"
    #   当成同一件事，而那正是 F3/F5 两条缺陷的共同根因。
    selectors_raw = args.get("selectors")
    named = selectors_raw is not None  # 是否**显式给了** selectors（含空清单）
    if selectors_raw is None:
        selectors: list[str] = []
    elif isinstance(selectors_raw, list):
        # ★ 非字符串/空串**明确报错**，不静默过滤（F3）。
        #
        # 旧实现是 ``[x for x in raw if isinstance(x, str) and x]`` —— 300 个 dict
        # 过滤后就成了空列表，于是 ``selectors or list(by_selector)`` 退化成
        # **回全量**：调用方问的是 300 个自己给的东西，拿回的是 40 个它没问的元素。
        # 这与 P2 立的"不许静默改写调用方意图"是同一条原则 —— P2 那一侧做对了，
        # 这里漏了。
        bad_items = [
            index
            for index, item in enumerate(selectors_raw)
            if not isinstance(item, str) or not item
        ]
        if bad_items:
            raise _bad(
                "selectors",
                f"array<string>（第 {bad_items[0]} 项不是非空字符串；"
                f"共 {len(bad_items)} 项非法）",
            )
        # ★ **保序去重**（F1）：上限的意义是"别把响应撑爆"，而去重前数条数
        #   会让"同一个 selector 重复 200 次"通过检查、最后撑出 200 条一样的元素
        #   （实测 111.5 KB vs 9.9 KB）。去重后只是 1 个元素，本来就该只回 1 条。
        #   ``dict.fromkeys`` 保序，而顺序语义是"页面从上到下"（不能换成 set）。
        #
        #   ★ 去重必须在下限检查**之前**：否则光是"重复 200 次"就能拒绝一个
        #     实际只有 1 个问题的请求，那等于用错误的方式挡住了错误的输入。
        selectors = list(dict.fromkeys(selectors_raw))
        if len(selectors) > _CANDIDATES_SELECTORS_MAX:
            # ★ 超了**明确报错**而不是静默截断：静默截断正是这个工具原本的
            #   缺陷形状（P2）。报错让调用方自己决定"分两批问"，
            #   而它一次能问多少是有上限的这件事必须可见。
            raise _bad("selectors", f"array<string>（最多 {_CANDIDATES_SELECTORS_MAX} 个）")
    else:
        raise _bad("selectors", "array<string>")
    limit = max(0, min(_opt_int(args, "limit", _CANDIDATES_LIMIT_DEFAULT), _CANDIDATES_LIMIT_MAX))

    from traceview.api import services_candidates, services_pages

    # 页面必须存在（不自动创建：候选不属于一个不存在的页面）
    services_pages.read_meta(page_key)

    # ★ ``archive_key`` 留空时**明确**挑这一页最新的归档，而不是把空串往下传：
    #   候选是"这一屏上这个元素的写法"，空串会让下层无从判断该读哪一份分区。
    if not archive_key:
        keys = services_candidates.page_archive_keys(page_key)
        if not keys:
            return {
                "page_key": page_key,
                "archive_key": "",
                "source": "none",
                "generated_at": "",
                "returned": 0,
                "total": 0,
                "elements": [],
                "why": "no_archive",
                "detail": "这一页还没有任何归档，没有可复算候选的快照",
            }
        archive_key = keys[-1]

    result = services_candidates.ensure_candidates(page_key, archive_key)
    part = result["partition"]
    # ★ 到这一步 part 已被 services_candidates_store.normalize_partition 规整过
    #   （by_selector 一定是 dict、每条 candidates 一定是 list），所以下面
    #   ``.get()`` 与 ``[0]`` 都是安全的。这一层不做第二次类型判断 ——
    #   类型守卫只在存储层写一次，否则必然漏一处（实测那处漏点就是 500）。
    by_selector = part.get("by_selector") or {}

    # ★ 分区结构本来是坏的（外部改坏 / 旧版本写的）→ 200 + 明确的 why。
    #   MCP 的调用方是 AI：它拿到 500 只会重试或换工具，永远不知道数据坏了；
    #   而 ``why=bad_partition`` 是可执行的信息（"别信这一页的候选，重采一次"）。
    bad_partition = result.get("bad_partition") is True

    # ★ 保序：``by_selector`` 的键顺序就是"写入时的顺序"，而那就是前端采集/复算
    #   时元素的文档序。用 ``sorted()`` 会把它变成字典序 —— 调用方按顺序读
    #   "页面从上到下的元素"这件事会静默失效。
    #
    # ★ 用 ``named`` 而不是 ``selectors or ...``：后者把"显式空清单"与"没传"
    #   当成同一件事（F5：调用方要 0 个、拿到 40 个）。三态的判据在函数开头
    #   已经算好，这里只消费它。
    wanted = selectors if named else list(by_selector)
    elements: list[dict] = []
    missing: list[str] = []
    for selector in wanted:
        entry = by_selector.get(selector)
        if not isinstance(entry, dict):
            # ★ 元素求不到 / 没上报过 → **不在 elements 里出现**，但要在 ``missing``
            #   里如实说出来。静默跳过会让调用方以为"我问的 selector 都算过了"。
            missing.append(selector)
            continue
        candidates = entry.get("candidates") or []
        item: dict = {
            "selector": selector,
            "tag": entry.get("tag") or "",
            "text": entry.get("text") or "",
            "candidates": candidates,
        }
        # ★ P3：这一条来自哪条路 —— ``collect``（前端上报）/ ``recompute``
        #   （服务端复算）/ 空串（老文件没记，来源未知）。
        #
        # 为什么需要它：两套键并存是**刻意的**（``docs/locator-candidates.md``
        # §2.2），代价是同一个元素可能同时以两种键存在，各带一批候选，而
        # ``best`` 可能不同。调用方查到哪条取决于它手上的键来自哪里
        # （``locators.json`` → collect 键；``get_page`` 的 ``sel`` → recompute 键）。
        # 没有这个字段时，它无法判断"我拿到的这条是浏览器当时算的，还是服务端
        # 刚算的" —— 而两者不一致时该信哪个是它自己要做的判断。
        #
        # ★ 用元素级 ``source``（写入时记的），**不用分区级** ``source``：
        #   分区是合并的，分区 source 只代表最后一次写入。
        key_kind = entry.get("source") or ""
        if key_kind:
            item["key_kind"] = key_kind
        best = _best_candidate(candidates)
        if best is not None:
            item["best"] = best
        elements.append(item)

    # ★ 用 ``named`` 而非 ``selectors``：显式空清单时 ``total`` 应当是 0
    #   （"你问了 0 个"），而不是整份分区的条数。
    total = len(wanted) if named else len(by_selector)

    # ★ P2：``limit`` 只在**没有点名**时生效。
    #
    # 为什么点名时忽略 limit（而不是把被截掉的塞进 missing）
    # ====================================================
    # 缺陷形状（实测）：``selectors`` 给 2 个、``limit=1`` →
    # ``returned=1``、``missing=None``。第二个元素**既没返回、也没进 missing**，
    # 调用方看到 "returned=1, missing=None" 会认为"我只问到一个存在的元素"，
    # 于是以为那个元素没有候选 —— 而它其实有。模型会转而猜或放弃。
    #
    # 两条路里选"忽略 limit"：
    # - ``limit`` 的本意是"别挤爆上下文"（``MAX_ELEMENTS_PER_PUT = 512`` 意味着一页
    #   可能有几百个元素）。而**点名是数量可控的**：调用方自己列的清单，
    #   且现在有 ``_CANDIDATES_SELECTORS_MAX`` 这道闸兜住，上限与 limit 的上限同量级。
    #   所以"点名"场景下没有需要防的膨胀。
    # - 复用 ``missing`` 表达"截断"会**污染它的语义**：``missing`` 现在专指
    #   "这个 selector 求不到"（元素不在这一屏 / 没上报过）。把"求得到但没返回"
    #   混进去，调用方就分不清"没有候选"和"有候选但这次没给我"—— 而这两者的
    #   下一步动作完全相反（前者该重采，后者该调大 limit）。
    # - 加 ``truncated`` 字段也不如直接不截断：调用方为了拿到已经点名要的东西，
    #   还得再发一次请求，而那次请求的结果与第一次拼起来才是完整答案。
    #
    # 不点名时照旧截断：那时调用方没有明确清单，"前 N 个"是它唯一能预期的语义。
    #
    # ★ 写成三元表达式（ruff SIM108 的建议）：这里两个分支都只是选一个值，
    #   没有副作用，用 if/else 块反而把"两个分支语义对等"这件事写散了 ——
    #   而这正是本条修复的要点（点名 vs 不点名只是选取规则不同，不是两种流程）。
    page = elements if named else elements[:limit]

    out: dict = {
        "page_key": page_key,
        "archive_key": archive_key,
        "source": result["source"],
        "generated_at": part.get("generated_at") or "",
        "returned": len(page),
        "total": total,
        "elements": page,
    }
    if missing:
        # ★ **回全量**，不截断（F2）。
        #
        # 原来只回前 50 条但 ``missing_count`` 给全量，于是点名 130 个
        # （50 存在 + 80 不存在）时，有 30 个 selector **既不在 elements 也不在
        # missing 列表**里。这本身不算静默丢失（``missing_count`` 说得出总数，
        # 调用方手上有清单也能算差集），但"清单被截一半、计数却是全量"是两个
        # 口径混在一起，调用方要自己推。
        #
        # 现在能放心回全量：``selectors`` 有 ``_CANDIDATES_SELECTORS_MAX = 200``
        # 兜住，所以最多 200 条字符串，体积可控。而"回全量"让 ``missing``
        # 与 ``missing_count`` 严格一致 —— 一个口径，不用推。
        out["missing"] = missing
        out["missing_count"] = len(missing)
    if bad_partition:
        # ★ 优先于下面的 no_view / no_elements：先告诉调用方"数据本身坏了"，
        #   而不是让它以为"这一屏没有元素"（那会让人去重采，而真正该做的是
        #   重报/删除坏文件）。
        out["why"] = "bad_partition"
        out["detail"] = (
            "candidates.json 里这个归档的分区结构损坏（by_selector 不是对象，"
            "或某条 candidates 不是数组），已降级为空结果。"
            "重新采集并上报一次即可覆盖"
        )
    elif not by_selector:
        # ★ 说得清"为什么一个都没有"：这与"元素在这一屏求不到"是两件事。
        out["why"] = "no_view" if not services_candidates.view_available(archive_key) else "no_elements"
        out["detail"] = (
            "这份归档没有冻结视图（view.json.gz），无法复算候选"
            if not services_candidates.view_available(archive_key)
            else "这一屏上这条标注的元素都求不到，因此没有候选（**不会造候选**）"
        )
    return out


# ---------------------------------------------------------------------------
# 工具清单
# ---------------------------------------------------------------------------

_SCHEMA_LIST_STEPS = {
    "type": "object",
    "properties": {
        "trace_id": {"type": "integer", "description": "trace 数字 ID"},
        "include_noise": {
            "type": "boolean",
            "default": False,
            "description": "是否包含框架噪声动作（waitForFunction / route 等，实测占 50%）",
        },
    },
    "required": ["trace_id"],
}

_SCHEMA_GET_VIEW = {
    "type": "object",
    "properties": {
        "trace_id": {"type": "integer", "description": "trace 数字 ID"},
        "action_key": {
            "type": "string",
            "description": "步骤标识（如 call@85），取自 list_steps。与 frame_id+seq 二选一",
        },
        "phase": {
            "type": "string",
            "enum": ["before", "after", "input"],
            "default": "after",
            "description": "操作前 / 操作后那一帧。定位点击目标时两者都可能命中，after 更常见",
        },
        "mode": {
            "type": "string",
            "enum": ["lite", "full", "interactive"],
            "default": "lite",
            "description": "lite 只给 i/tag/depth/sel/text（推荐）；full 额外给祖先链与全部属性",
        },
        "include_children": {
            "type": "boolean",
            "default": True,
            "description": "是否把 iframe 里的元素合并进来（关掉会看不到内嵌页面的元素）",
        },
        "frame_id": {"type": "string", "description": "直接指定帧（配合 seq 使用）"},
        "seq": {"type": "integer", "default": -1, "description": "该帧内的快照序号（配合 frame_id 使用）"},
    },
    "required": ["trace_id"],
}

_SCHEMA_STEP_CONTEXT = {
    "type": "object",
    "properties": {
        "trace_id": {"type": "integer", "description": "trace 数字 ID"},
        "action_key": {"type": "string", "description": "步骤标识，取自 list_steps"},
        "include_views": {
            "type": "boolean",
            "default": False,
            "description": "是否附带 before/after 两份完整视图（每份可达 89KB，通常不需要）",
        },
        "mode": {
            "type": "string",
            "enum": ["lite", "full", "interactive"],
            "default": "lite",
            "description": "仅在 include_views=true 时影响视图详略",
        },
        "limit": {"type": "integer", "default": 20, "description": "差异每类最多返回条数"},
    },
    "required": ["trace_id", "action_key"],
}

_SCHEMA_SCREENSHOT = {
    "type": "object",
    "properties": {
        "trace_id": {"type": "integer", "description": "trace 数字 ID"},
        "action_key": {
            "type": "string",
            "description": "步骤标识，取自 list_steps。留空则取最近一帧",
        },
        "phase": {
            "type": "string",
            "enum": ["before", "after"],
            "default": "after",
            "description": "after 取操作完成后最近的一帧；before 只取不晚于操作开始时刻的帧",
        },
        "inline": {
            "type": "boolean",
            "default": False,
            "description": "把图片 base64 内联进响应（MCP 的图片内容需要）。24KB 图约 33KB 文本",
        },
    },
    "required": ["trace_id"],
}

_SCHEMA_LIST_NETWORK = {
    "type": "object",
    "properties": {
        "trace_id": {"type": "integer", "description": "trace 数字 ID"},
        "q": {"type": "string", "description": "在 url / 路由 / 方法 / 类型里做子串过滤，如 /v2/user"},
        "resource_type": {
            "type": "string",
            "enum": ["xhr", "fetch", "document", "script", "stylesheet", "image", "font", "other"],
            "description": "按资源类型过滤；排查接口时通常用 api_only 代替",
        },
        "api_only": {
            "type": "boolean",
            "default": False,
            "description": "只要 xhr + fetch（真正的接口调用，排除 js/css/图片）",
        },
        "only_errors": {
            "type": "boolean",
            "default": False,
            "description": "只要 4xx/5xx 或网络失败的请求",
        },
        "limit": {"type": "integer", "default": 40, "description": "清单最多返回多少条"},
    },
    "required": ["trace_id"],
}

_SCHEMA_NETWORK_REQUEST = {
    "type": "object",
    "properties": {
        "trace_id": {"type": "integer", "description": "trace 数字 ID"},
        "seq_no": {
            "type": "integer",
            "description": "请求序号，取自 list_network_requests 的 items[].seq_no（从 1 开始）",
        },
        "body_limit": {
            "type": "integer",
            "default": _MCP_BODY_LIMIT,
            "description": (
                "响应体最多返回多少字节（默认 8KB，上限 256KB）。"
                "只要状态码和头时可以传 0"
            ),
        },
    },
    "required": ["trace_id", "seq_no"],
}

_SCHEMA_TRACE_UPLOAD = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "description": "远端 trace.zip 的 http/https 地址"},
        "path": {
            "type": "string",
            "description": "服务器本地 zip 路径（必须位于 TRACEVIEW_IMPORT_ROOT 内）",
        },
        "original_name": {
            "type": "string",
            "description": "trace 列表里显示的名字，留空则用 URL 末段或文件名",
        },
    },
    "required": [],
}

_SCHEMA_LIST_PAGES = {
    "type": "object",
    "properties": {
        "q": {"type": "string", "description": "在归一化路径里做子串过滤，如 /v/list"},
        "limit": {"type": "integer", "default": 50, "description": "最多返回多少页"},
    },
    "required": [],
}

_SCHEMA_GET_PAGE = {
    "type": "object",
    "properties": {
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "archive_key": {
            "type": "string",
            "description": "以哪份快照为视角（决定几何与截图）；留空取该页最新归档",
        },
        "include_dom": {
            "type": "string",
            "enum": ["none", "outline", "elements"],
            "default": "outline",
            "description": "DOM 信息详略：none 只给计数；outline 给深度≤2 的结构；elements 给扁平元素清单",
        },
        "elements_limit": {
            "type": "integer",
            "default": 60,
            "description": "include_dom=elements 时最多返回多少元素（上限 400）",
        },
    },
    "required": ["page_key"],
}

_SCHEMA_REGION_ELEMENTS = {
    "type": "object",
    "properties": {
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "region_id": {"type": "string", "description": "切块 id，取自 get_page 的 regions[].id"},
        "archive_key": {
            "type": "string",
            "description": "看哪份快照里的位置；留空取这块最近标注过的快照",
        },
    },
    "required": ["page_key", "region_id"],
}

_SCHEMA_VERIFY_LOCATORS = {
    "type": "object",
    "properties": {
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "base": {
            "type": "string",
            "description": "基准快照 archive_key（取自 get_page 的 archives[]）—— 「改造前」那一屏",
        },
        "head": {
            "type": "string",
            "description": "要验证的目标快照 archive_key —— 「改造后」那一屏",
        },
        "source": {
            "type": "string",
            "enum": ["saved", "collected", "both"],
            "description": (
                "验哪批定位：saved=已保存的（locators.json）／"
                "collected=采集候选／both=两批都要（默认，已保存在前）"
            ),
        },
        "limit": {
            "type": "integer",
            "description": "最多验多少条（默认 1000）；超出会在 summary.truncated 报被截了多少",
        },
    },
    "required": ["page_key", "base", "head"],
}

_SCHEMA_ANNOTATE = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["list", "add", "update", "delete"],
            "default": "add",
            "description": "list 列出现有标注（拿 element_id）；add 采集/新增；update 改人填字段；delete 删除",
        },
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "region_id": {"type": "string", "description": "add 必填：采集进哪一块"},
        "selector": {"type": "string", "description": "add 必填：页面内唯一的 CSS 选择器"},
        "tag": {"type": "string", "description": "add 可选：元素标签名"},
        "text": {"type": "string", "description": "add 可选：元素文本（≤200 字）"},
        "items": {
            "type": "array",
            "description": "add 批量形态：[{selector, tag, text}]（给了它就不看 selector/tag/text）",
            "items": {"type": "object"},
        },
        "element_id": {
            "type": "string",
            "description": "update/delete 必填：取自 get_region_elements 的 elements[].id",
        },
        "name": {"type": "string", "description": "update：人起的名字（≤80）"},
        "desc": {"type": "string", "description": "update：描述（≤500）"},
        "note": {"type": "string", "description": "update：备注（≤500）"},
        "enabled": {"type": "boolean", "description": "update：是否启用"},
        "archive_key": {"type": "string", "description": "add 可选：这批几何来自哪份快照"},
    },
    "required": ["action", "page_key"],
}

_SCHEMA_COMPARE = {
    "type": "object",
    "properties": {
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "left": {
            "type": "string",
            "description": "基准快照的 archive_key（取自 get_page 的 archives[]）——「之前」那一屏",
        },
        "right": {
            "type": "string",
            "description": "要对比的快照 archive_key ——「现在」那一屏",
        },
    },
    "required": ["page_key", "left", "right"],
}

_SCHEMA_REGION_SHOT = {
    "type": "object",
    "properties": {
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "region_id": {"type": "string", "description": "切块 id，取自 get_page 的 regions[].id"},
        "archive_key": {"type": "string", "description": "哪份快照的截图；留空取最近标注过的"},
        "inline": {
            "type": "boolean",
            "default": False,
            "description": "把图片本体交给多模态模型（MCP 的 ImageContent）；只要地址就不传",
        },
    },
    "required": ["page_key", "region_id"],
}

_SCHEMA_LOCATOR_CANDIDATES = {
    "type": "object",
    "properties": {
        "page_key": {"type": "string", "description": "页面标识，取自 list_pages"},
        "archive_key": {
            "type": "string",
            "description": "看哪份快照的候选；留空取该页最新归档",
        },
        "selectors": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "只回这些身份 selector（取自 get_page / annotate_element 的落盘值）；"
                "留空 = 该归档全部"
            ),
        },
        "limit": {
            "type": "integer",
            "default": _CANDIDATES_LIMIT_DEFAULT,
            "description": f"最多返回多少个元素（上限 {_CANDIDATES_LIMIT_MAX}）",
        },
    },
    "required": ["page_key"],
}

_SPECS: list[dict] = [
    {
        "name": "list_steps",
        "title": "列出操作步骤",
        "fn": _list_steps,
        "description": (
            "列出 trace 里每一步用户操作（click/fill/navigate…）。这是定位任务的入口："
            "先用它确定要看哪一步，再拿 action_key 调 get_view 拿到那一步的完整页面元素"
            "与目标定位。默认过滤框架噪声。"
            "返回 steps[]，每项含 seq_no、action_key、method、selector、page_url、error。"
        ),
        "inputSchema": _SCHEMA_LIST_STEPS,
    },
    {
        "name": "get_view",
        "title": "某一步的页面元素",
        "fn": _get_view,
        "description": (
            "取某个快照里所有可操作元素及其 locator —— 回答「这一刻页面上有什么、该点哪个」。"
            "给 action_key 就取该步的快照（默认 after）；也可直接给 frame_id+seq。"
            "元素带全局唯一的 i 和唯一的 sel（重名已补 >> nth=N，可直接当 locator）。"
            "target 标出这一步操作的目标元素。"
        ),
        "inputSchema": _SCHEMA_GET_VIEW,
    },
    {
        "name": "get_step_context",
        "title": "某一步的前后变化与证据",
        "fn": _get_step_context,
        "description": (
            "解释这一步到底干了什么：给出 before→after 的元素差异（added / removed / "
            "text_changed）、console log、相关网络请求、相邻步骤。"
            "判断顺序建议 text_changed 优先（例如按钮从「登录」变成「登录中…」）；"
            "added/removed 会受 selector 里 nth 位置号平移影响，可能成对出现。"
            "logs 已按内容合并，times 是该句重复出现的次数（重试循环会产生大量重复）。"
            "默认不返回完整视图，需要页面本身请用 get_view。"
        ),
        "inputSchema": _SCHEMA_STEP_CONTEXT,
    },
    {
        "name": "get_screenshot",
        "title": "某一步的页面截图",
        "fn": _get_screenshot,
        "description": (
            "返回这一步当时那一屏的**真实截图**（Playwright 录的 screencast 帧，不是我们重排的）。"
            "DOM 只能告诉你结构，截图能告诉你版式、遮挡、弹窗层级、图文是否错位。"
            "默认只给 url 与元信息；要直接把图片交给多模态模型就传 inline=true。"
            "有的 trace 没开 screenshots，此时 found=false / reason=no_screencast。"
        ),
        "inputSchema": _SCHEMA_SCREENSHOT,
    },
    {
        "name": "list_network_requests",
        "title": "trace 调过的接口请求清单",
        "fn": _list_network_requests,
        "description": (
            "回答「这份 trace 调了哪些接口、哪个慢、哪个报错」。"
            "返回汇总（按路由聚合的次数/耗时/错误率、慢请求 Top、类型分布）"
            "与清单，每条带 seq_no、method、url、route（数字段已归一成 :id）、"
            "status、duration_ms；要看某一条的头和正文，用它的 seq_no 调 "
            "get_network_request。排查 5xx 或慢接口时用 only_errors / api_only / q 收窄。"
            "有的 trace 没记录网络（total=0），或只记了 URL 没记请求头（老格式），"
            "那都是数据属性不是错误。"
        ),
        "inputSchema": _SCHEMA_LIST_NETWORK,
    },
    {
        "name": "get_network_request",
        "title": "单条请求的完整信息",
        "fn": _get_network_request,
        "description": (
            "拿一条请求的全部信息：请求头、query 参数、cookie、请求体、响应头、"
            "响应体前 8KB、HTTP 版本与服务器 IP、网络失败原因。"
            "seq_no 取自 list_network_requests 的 items[].seq_no。"
            "响应体默认只给前 8KB 是为了不挤爆上下文，需要更多用 body_limit 调大（上限 256KB）；"
            "二进制正文（字体/图片/打包资源）只报字节数，不给乱码。"
        ),
        "inputSchema": _SCHEMA_NETWORK_REQUEST,
    },
    {
        "name": "trace_upload",
        "title": "上传一份 trace.zip",
        "fn": _trace_upload,
        "description": (
            "把一份 trace.zip 交给服务解析，拿到后续所有工具都要用的 trace_id。"
            "这是工具面的入口：其它工具的第一个参数都是 trace_id，而 AI 客户端"
            "没有别的途径得到新 trace 的 id。"
            "两种来源二选一：url（远端 http/https 下载）或 path（服务器本地文件，"
            "受 TRACEVIEW_IMPORT_ROOT 白名单限制）。同一份文件重复上传是幂等的，"
            "直接返回已有 trace。解析是同步的，9MB 的 trace 约 70ms。"
        ),
        "inputSchema": _SCHEMA_TRACE_UPLOAD,
    },
    {
        "name": "list_pages",
        "title": "列出已归档的 URL 页面",
        "fn": _list_pages,
        "description": (
            "列出所有已归档的 URL 页面（一个页面 = 一个归一化路径，不含 host）。"
            "回答「我有哪些页面可以看」。每个页面带 page_key、url、archive_count、"
            "region_count（切块数）、locator_count（元素标注数）。"
            "这是页面侧任务的入口：后续的 get_page / get_region_elements / "
            "annotate_element / get_region_screenshot 都要 page_key。"
        ),
        "inputSchema": _SCHEMA_LIST_PAGES,
    },
    {
        "name": "get_page",
        "title": "一个 URL 的完整画像",
        "fn": _get_page,
        "description": (
            "一次拿到一个 URL 的四件事：归一化路径（**不含 host**）、DOM 信息、"
            "该页的切块清单、归档清单。"
            "每个切块带 name（名称）与 range（范围，即存储里 boxes[archive_key] 的原样："
            "x/y/w/h + viewport + scroll + observed_at）以及可读取的截图地址。"
            "切块的几何按快照分记：默认以最新归档为视角，某块在那份快照没标注过时 "
            "range=null 且 why=not_annotated_in_archive（**不会补一个框**）。"
            "include_dom 控制 DOM 详略；要结构又不想花太多 token 就用 outline。"
        ),
        "inputSchema": _SCHEMA_GET_PAGE,
    },
    {
        "name": "annotate_element",
        "title": "增/改/删/看切块里的元素标注",
        "fn": _annotate_element,
        "description": (
            "切块里元素标注的四个动作，一个工具（参数表只教一次）。"
            "action=list：列出这块（或整页，不给 region_id）的元素标注——每项给 "
            "id、name、range（存储里 local_box 的原样）、observed_in，不给 selector。"
            "action=add：把一个 selector 采集进 region_id 这块（按 selector 去重，"
            "只补事实，不动人填的 name/desc/note，也不删本次没传的旧标注）。"
            "action=update：按 element_id 改 name/desc/note/enabled。"
            "action=delete：按 element_id 删除一条。"
            "响应里的 written_to 说明这次写到哪（page_key + region_id/element_id），"
            "不猜、不静默写到别的页面。"
        ),
        "inputSchema": _SCHEMA_ANNOTATE,
    },
    {
        "name": "get_region_screenshot",
        "title": "切块的真实截图",
        "fn": _get_region_screenshot,
        "description": (
            "返回一块区域的**真实像素截图**（服务端把归档 HTML 重渲染一屏后按框裁剪），"
            "不是重排的示意图。DOM 告诉你结构，截图告诉你版式、遮挡、图文是否错位。"
            "默认只给可访问的绝对 URL 与宽高；要直接把图交给多模态模型就传 inline=true。"
            "渲染器不可用时 found=false + reason=renderer_unavailable（**不返回假图**）；"
            "这块在那份快照没有几何时 reason=not_annotated_in_archive 并列出哪些快照有。"
            "响应带 resource_count / missing_resource_count：归档资源本身缺失时图会是破的，"
            "那是归档的属性，不是截图失败。"
        ),
        "inputSchema": _SCHEMA_REGION_SHOT,
    },
    {
        "name": "compare_snapshots",
        "title": "跨快照对比（块级）",
        "fn": _compare_snapshots,
        "description": (
            "同一页面的两份快照，逐块比几何：位移（≥8px）/ 缩放（≥4px）/ 没变 / "
            "这一侧没框。返回每块的 left、right、delta{d x,dy,dw,dh} 与 left_shot/right_shot。"
            "left 是基准（之前），right 是现在 —— 方向决定 delta 的符号，看反了不会报错、"
            "只会得到相反结论，所以两个都必填。"
            "★ 只有块级：块的名字/类型是页面级一份，两份快照之间不可能不同。"
            "元素级的增删与文本对比**没做**，也因为标注 selector 与冻结视图 sel 是两套写法"
            "（实测真实页面 75 条标注命中 0 条），响应里的 limits 会逐条说明。"
            "一侧没有几何时状态是 one_side —— 那是「这块这一屏没标框」，不是「新增/删除块」。"
        ),
        "inputSchema": _SCHEMA_COMPARE,
    },
    {
        "name": "get_locator_candidates",
        "title": "元素的定位候选",
        "fn": _get_locator_candidates,
        "description": (
            "回答「这个元素还有哪些写法能选中它」——每个元素给一组**来源不同**的"
            "定位候选（标准 CSS），每条带 confidence（0–100）、basis（靠什么成立："
            "测试钩子/唯一 id/受控属性/唯一 class/祖先作用域/只能靠位置）与 why。"
            "候选来自前端生成器 locatorCandidates()：采集时会落盘到非正式层"
            "（pages/{page_key}/candidates.json），没落过盘就在冻结视图上复算 —— "
            "source 字段说是哪一种（cached / recompute）。"
            "每条元素带 best = 置信度最高那条，方便直接取用。"
            "★ selectors 留空 = 该归档全部；给一组就按序只回这些，"
            "求不到的 selector 会进 missing（**绝不会造一条假候选**）。"
            "★ 这是只读工具：不改 locators.json、不改 get_page 的响应形状。"
            "代价与 list_pages/get_page 同级（只花 token），所以归只读档。"
        ),
        "inputSchema": _SCHEMA_LOCATOR_CANDIDATES,
    },
    {
        "name": "verify_locators",
        "title": "定位跨版本验证",
        "fn": _verify_locators,
        "description": (
            "回答「页面改版后，我存的这些定位还认不认得元素」。"
            "把**旧屏（base）**的定位拿到**新屏（head）**的 DOM 上各求值一次，"
            "每条给 base/head 两个状态（hit 唯一命中 / multi 命中多个 / miss 找不到 / "
            "invalid 求不了）与 verdict：ok（两边都准）/ regressed（旧准新不准，"
            "**这才是改版导致的失效**）/ recovered / changed / invalid。"
            "★ 方向固定：只从旧屏取定位。反过来没有意义（新屏的定位在旧屏没有参照物），"
            "所以 base 与 head 都必填，看反了不会报错、只会得到相反结论。"
            "★ 判 regressed 之前会先看 base：旧屏本来就 miss 的属于**数据问题**，"
            "与改版无关 —— 混在一起会让「该修哪些」没有答案。"
            "★ miss 与 invalid 严格分开：前者是元素真没了，后者是我们没能力判"
            "（多段 >> 跨帧链、语法非法、归档读不到）。合并会把一次工具故障"
            "显示成「页面全改版了」。"
            "★ >> nth=N 支持，且**越界判 miss**（元素个数变了，那正是要报的结论）。"
            "source 可选 saved / collected / both：采集候选还没被人确认，"
            "恰恰是最需要提前知道「改版后还认不认」的一批。"
            "★ 与 compare_snapshots 分工：那个比**块几何**，这个比**定位能不能匹配**。"
            "两者互补；响应里的 limits 会逐条说明本接口做不到什么。"
            "代价：要读两份归档 DOM 并逐条求值（实测 29 条 × 2 屏约 0.3 秒）。"
        ),
        "inputSchema": _SCHEMA_VERIFY_LOCATORS,
    },
]

_TOOLS: dict[str, dict] = {spec["name"]: spec for spec in _SPECS}


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------


@router.get("")
def list_tools() -> dict:
    """工具清单（MCP ``tools/list`` 的原料）。

    ★ 这一面**不带鉴权**（本机 curl 调试用）。每个工具多一个 ``tier`` 字段，
    值来自数据库，与 ``/mcp`` 的可用性判断同源——所以它能如实告诉你
    "这个工具要哪一档"，而不会自己编一个。
    """
    from traceview.api.mcp import tiers
    from traceview.store import db, mcp_registry

    # 与 /api/traces 的列表端点一致：入口自己保证 schema 存在。
    # 不把"表可能不存在"的容错下沉到 store 层 —— 那会让真实的 schema
    # 问题变成"档位都是空的"这种更难查的现象。
    db.init_schema()
    tool_map = mcp_registry.tool_tier_map()
    return {
        "server": "traceview",
        "version": __version__,
        "protocol": "http-tool-v1",
        "dispatch": "POST /mcp/ai  {\"tool\": <name>, \"arguments\": {...}}",
        "auth": {
            "required": False,
            "note": "这一面没有鉴权，仅供本机调试；正式接入请用 /mcp（OAuth，见 /api/mcp/config）",
        },
        "tiers": mcp_registry.ordered_tiers(),
        "bootstrap": {
            "traces": "GET /api/traces",
            "note": "除 trace_upload 外，工具都需要 trace_id；先 GET /api/traces 取，或用 trace_upload",
        },
        "tools": [
            {
                "name": spec["name"],
                "title": spec["title"],
                "description": spec["description"],
                "tier": tool_map.get(spec["name"]),
                "inputSchema": spec["inputSchema"],
            }
            for spec in _SPECS
        ],
    }


@router.post("")
def call_tool(body: ToolCall) -> dict:
    """执行一个工具调用（MCP ``tools/call`` 的原料）。

    失败一律返回非 2xx + ``{"error": ...}``，不返回 200 带 ``ok=false``：
    MCP 那层要把错误翻成 ``isError``，HTTP 状态是它唯一可靠的判据。

    ★ 这里也采集埋点（``source='http'``），与 ``/mcp`` 那一条是同一个
    ``track_call``。两面分开记而不是合并，因为它们的失败原因不同：
    ``/mcp/ai`` 的错基本是脚本参数写错，``/mcp`` 的错基本是档位拒绝。
    合并会让"谁在撞墙"这个问题没有答案。
    """
    # 函数体内惰性 import：本模块在没装 MCP SDK 的机器上也要能 import
    # （telemetry 会惰性去取 server 里的身份，失败则降级为 anonymous）。
    from traceview.api.mcp import telemetry

    spec: dict = _TOOLS.get(body.tool)  # type: ignore[assignment]
    with telemetry.track_call("http", body.tool, body.arguments) as record:
        if spec is None:
            record.fail("unknown_tool", f"未知工具 {body.tool!r}")
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "unknown_tool",
                    "detail": f"未知工具 {body.tool!r}",
                    "available": list(_TOOLS),
                },
            )

        fn: Callable[[dict], dict] = spec["fn"]
        result = fn(body.arguments)
        return {"tool": body.tool, "ok": True, "result": result}


__all__ = ["router"]
