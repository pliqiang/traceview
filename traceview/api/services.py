"""构造视图（``/view`` 与 ``/context`` 共用的唯一实现）。

从 ``routes_read.py`` 拆出的原因：这是**业务逻辑**（定位快照 → 读帧 → 展开
→ 投影 → 跨帧合并 → target），不是路由。放路由文件里会让"加一个参数"
和"改投影策略"变成同一处改动。

四步流程，看懂这一个函数就看懂所有端点::

    DB 定位 ref → 读帧 → 展开 delta → 投影成元素
"""
from __future__ import annotations

import sqlite3

from traceview.api import serializers
from traceview.model import NotFound, SnapshotRef, View
from traceview.parse import network as network_parse
from traceview.parse.screencast import delta_ms, list_frames, pick_frame
from traceview.parse.zip_reader import read_resource as read_zip_resource
from traceview.store import cache, index_db, reader
from traceview.view import expand, frames as frames_view, project, target as target_view


def load_snapshot(trace_id: int, trace_key: str, ref: SnapshotRef) -> dict:
    """读出一条快照并**按需**展开，返回可直接用的 dict。

    这是"读一个快照"的唯一入口 —— ``build_view``（给 AI）与
    ``services_html.build_html``（给人眼）共用，保证两边看到的内容必然一致。

    两条路径，按**这条快照**是否需要整帧上下文分流（不是按 trace 猜）：

    1. 不需要（全量树，零紧凑引用）→ ``reader.read_snapshot`` 只读这一条。
       实测浏览器扩展录制的 trace 全属此类（``ab005b51`` 0/15、
       ``32e052e5`` 0/13、``b4a30bc5`` 0/7），单条 57ms vs 整帧 703ms。
    2. 需要（含 ``[[delta, nodeIndex]]`` 引用）→ 回落到整帧读 + LRU 缓存。
       Playwright 官方 trace 恰好相反（``5a02c4ee`` 75/77 条需要上下文），
       此时缓存命中让"翻同一帧的多个快照"只付一次代价。

    ★ 刻意**不**为单条路径加缓存：那会引入第二套淘汰逻辑，收益只是
    "重复打开同一步从 57ms 变 0ms"，而不加是"首次从 703ms 变 57ms" ——
    后者才是真的贵。
    """
    one = reader.read_snapshot(trace_key, ref)
    if not expand.needs_frame_context(one):
        return expand.expand(one, [], 0)

    refs = index_db.list_snapshots_of_frame(trace_id, ref.frame_id)
    frame_snaps = cache.get_frame(
        trace_key, ref.frame_id, refs, lambda tk, rs: reader.read_frame(tk, rs)
    )
    snap = frame_snaps[ref.seq] if 0 <= ref.seq < len(frame_snaps) else {}
    return expand.expand(snap, frame_snaps, ref.seq)


def build_view(
    *,
    trace_id: int,
    ref: SnapshotRef,
    frames: list,
    action: dict | None,
    mode: str = "full",
    include_children: bool = True,
) -> View:
    """把一个快照 ref 变成完整视图。"""
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]

    # 1. 读快照 + 展开（按需整帧，见 load_snapshot）
    expanded = load_snapshot(trace_id, trace_key, ref)

    # 2. 投影成元素 + 文本
    elements, texts = project.project(
        expanded.get("html"), frame_id=ref.frame_id, mode=mode
    )
    project.uniquify(elements)

    # 3. 跨帧合并（iframe 里的元素）
    iframe_ids = project.extract_iframes(expanded.get("html"))
    frame_meta: list[dict] = [
        {"frame_id": ref.frame_id, "is_main": True, "seq": ref.seq}
    ]
    if include_children and iframe_ids:
        frame_meta.extend(
            frames_view.merge_children(
                trace_key=trace_key,
                main_ref=ref,
                main_elements=elements,
                iframe_ids=iframe_ids,
                list_refs=lambda fid: index_db.list_snapshots_of_frame(trace_id, fid),
                load_frame=lambda fid, rs: cache.get_frame(
                    trace_key, fid, rs, lambda tk, r: reader.read_frame(tk, r)
                ),
            )
        )
    elif iframe_ids:
        # 不合并子帧时也要告诉调用方"这里还有哪些帧没展开"
        for child_id in iframe_ids:
            frame_meta.append(
                {"frame_id": child_id, "is_main": False, "selected_by": "skipped"}
            )

    result = target_view.resolve(action, elements, expanded.get("html"))
    return View(
        trace_id=trace_id,
        frame_id=ref.frame_id,
        seq=ref.seq,
        phase=ref.phase,
        viewport=_viewport(expanded),
        frames=frame_meta,
        action=action,
        target=result,
        elements=elements,
        text=texts,
        total_elements=len(elements),
        has_more=False,
        mode=mode,
    )


# ---------------------------------------------------------------------------
# 快照定位
# ---------------------------------------------------------------------------


def resolve_ref(
    trace_id: int,
    frames: list,
    frame_id: str,
    seq: int,
    action: dict | None,
    phase: str,
) -> SnapshotRef:
    """决定"要展示哪个快照"。三种入口按优先级：

    1. 显式 ``frame_id + seq``
    2. ``action_key + phase``
    3. 兜底：主帧最后一个 after 快照（"最近状态"是最有用的默认值）
    """
    if frame_id and seq >= 0:
        return index_db.find_snapshot(trace_id, frame_id, seq)

    if action is not None:
        ref = ref_for_phase(trace_id, action, phase)
        if ref is not None:
            return ref

    main = next((f for f in frames if f.is_main), frames[0] if frames else None)
    if main is None:
        raise NotFound("该 trace 没有任何帧")
    refs = index_db.list_snapshots_of_frame(trace_id, main.frame_id)
    if not refs:
        raise NotFound("主帧没有任何快照")
    afters = [r for r in refs if r.phase == "after"] or refs
    return afters[-1]


def ref_for_phase(trace_id: int, action: dict, phase: str) -> SnapshotRef | None:
    call_id = action.get("action_key") or ""
    if not call_id:
        return None
    refs = index_db.find_by_call(
        trace_id, call_id, phase, frame_id=action.get("frame_id") or None
    )
    return refs[-1] if refs else None


def count_phase(trace_id: int, action: dict, phase: str) -> int:
    call_id = action.get("action_key") or ""
    if not call_id:
        return 0
    return len(
        index_db.find_by_call(
            trace_id, call_id, phase, frame_id=action.get("frame_id") or None
        )
    )


def input_target_hint(
    trace_id: int, ref: SnapshotRef, frames: list, action: dict
) -> dict:
    """跨快照提示：after 视图未命中时，去 input 视图里找 target 标记。

    ★ 刻意**不**映射回 after 视图的 ``i``：两棵展开树之间没有稳定同一性
    （DOM 结构可能已经变了），假装能映射就是给出错误答案。
    """
    try:
        view = build_view(
            trace_id=trace_id, ref=ref, frames=frames, action=action,
            mode="full", include_children=True,
        )
    except Exception:
        return {"layer": "input_target", "found": False}
    for elem in view.elements:
        if elem.target:
            return {
                "layer": "input_target",
                "found": True,
                "element_index": elem.i,
                "tag": elem.tag,
                "text": elem.text,
                "sel": elem.sel,
            }
    return {"layer": "input_target", "found": False}


def screenshot(
    trace_id: int, action: dict | None, phase: str = "after"
) -> dict:
    """取这一步（或当前状态）的**真实截图**。

    走 ``trace.trace`` 里的 ``screencast-frame``，不是服务端渲染 HTML 再截：
    那是重排出来的近似，而 screencast 就是当时那一屏，且从 zip 直读字节、
    不需要 Chromium。单帧实测 24KB。

    选帧时刻（三个相位语义不同，不能一视同仁）：

    - ``after``：动作的 ``end_ms``，允许往后取 —— 操作完成那一刻。
    - ``before``：动作的 ``start_ms``，**只往更早的帧里挑**，否则会把操作之后
      才画出来的帧当成操作前。
    - ``input``：输入事件发生的那一刻，落在动作时间窗**中间**，取中点。
      （Playwright 的 ``input`` 快照是"正在输入时"的 DOM，不是之前也不是之后。）
      实测 ``call@111`` 有 81 条 input 快照 —— dblclick 的重试循环每条都记了一份。

    没有 screencast 时抛 ``NotFound``，``reason`` 里写清是哪种缺失。
    """
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]

    target_ts = None
    if action is not None:
        target_ts = _phase_timestamp(action, phase)

    z = reader.open_raw_zip(trace_key)
    try:
        frames = _screencast_frames(trace_key, z)
        if not frames:
            raise NotFound(
                "这个 trace 没有录屏（Playwright trace 需要 screenshots: true）"
            )
        frame = pick_frame(frames, target_ts, mode="before" if phase == "before" else "nearest")
        if frame is None:
            raise NotFound("没找到可用的截图帧")
        got = read_zip_resource(z, frame["name"])
    finally:
        z.close()

    if got is None:
        # 帧事件在、资源字节不在：zip 被裁剪过或导出不完整，如实报告
        raise NotFound(f"帧资源缺失：{frame['name']}")

    data, entry = got
    return {
        "data": data,
        "entry": entry,
        "frame": frame["name"],
        "mime": _image_mime(data),
        "width": frame["width"],
        "height": frame["height"],
        "ts": frame["ts"],
        "delta_ms": delta_ms(frame, target_ts),
        "total_frames": len(frames),
    }


def _phase_timestamp(action: dict, phase: str) -> float | None:
    """该相位对应的时间点（单调时钟 ms）。

    三个相位的语义不同，混用会让截图"看起来有图、其实不是那一刻"：
    ``input`` 落在动作窗口**中间**，所以取中点而不是端点。
    """
    start = action.get("start_ms")
    end = action.get("end_ms")
    if phase == "input":
        if start is None or end is None:
            return float(start) if start is not None else None
        return (float(start) + float(end)) / 2.0
    pick = start if phase == "before" else end
    return float(pick) if pick is not None else None


#: trace_key → 该 trace 的 screencast 帧清单（经 ``store.cache``，随 trace 删除失效）。
def _screencast_frames(trace_key: str, z) -> list[dict]:
    """帧清单。缓存理由：``/screenshot`` 每切一次相位就调一次，
    而扫 ``trace.trace`` 找 ``screencast-frame`` 要整文件过一遍。

    ``trace_key`` 是 zip 内容哈希 → 同一 key 的帧清单永不变。
    """
    return cache.get_list(trace_key, "screencast", lambda: list_frames(z))


def _image_mime(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def step_context(
    trace_id: int,
    action: dict,
    frames: list,
    *,
    include_views: bool = True,
    mode: str = "full",
    limit: int = 20,
) -> dict:
    """一步操作的完整上下文：before/after 差异 + 文本 + log + 网络 + 相邻步。

    ``include_views`` 是本函数存在的理由。设 ``True`` 时把 before / after 两个
    **完整视图**都塞进去（人眼/前端要看页面本身）；设 ``False`` 时只留
    ``changes``（差异）+ 证据（logs / network），**不返回两棵树**。

    ★ 为什么 MCP 侧默认 ``False``：一份 113 元素的视图 89KB，两份 178KB——
    一次工具调用就吃掉 AI 半个上下文窗口，而其中 95% 的内容它并不需要
    （它想知道的是"这步之后页面变了什么"，不是"页面长什么样"，
    后者有专门的 ``get_view``）。设 False 后同一信息量约 3KB。
    """
    payload: dict = {"trace_id": trace_id, "action": action}
    views: dict[str, View] = {}

    for ph in ("before", "after"):
        ref = ref_for_phase(trace_id, action, ph)
        if ref is None:
            payload[f"view_{ph}"] = {"found": False, "reason": f"no_{ph}_snapshot"}
            continue
        view = build_view(
            trace_id=trace_id, ref=ref, frames=frames, action=action,
            mode=mode, include_children=True,
        )
        views[ph] = view
        if include_views:
            payload[f"view_{ph}"] = serializers.view_to_dict(view)

    # after 未命中但 input 视图里有标记 → 如实报告在 input 里找到了哪个
    after_view = views.get("after")
    if not (after_view and after_view.target.found):
        n_input = count_phase(trace_id, action, "input")
        if n_input:
            input_ref = ref_for_phase(trace_id, action, "input")
            if input_ref is not None:
                payload["target_input_view"] = input_target_hint(
                    trace_id, input_ref, frames, action
                )
                payload["input_snapshot_count"] = n_input

    payload["changes"] = diff_views(views.get("before"), views.get("after"), limit=limit)
    payload["logs"] = index_db.list_events(
        trace_id, call_id=action.get("action_key") or "", kind="log", limit=200
    )
    payload["related_network"] = related_network(trace_id, action)
    payload["siblings"] = siblings(trace_id, action)
    return payload


def diff_views(before: View | None, after: View | None, *, limit: int = 20) -> dict:
    """对比同一 action 的 before / after 两棵元素树。

    这是 ``/context`` 唯一**别的接口给不出**的东西：``get_view`` 能给你任意
    一侧的树，但"这一侧到那一侧发生了什么"只能靠比。

    ★ 同一性键用 ``sel``。已知代价：``sel`` 尾部可能是 ``>> nth=N`` 这种
    **位置号**，插入/删除兄弟节点会让一批 nth 平移，表现为成对的
    added + removed。所以判读顺序应是 ``text_changed`` > ``added`` / ``removed``
    —— ``text_changed`` 只在同一 ``sel`` 两侧都存在时才算，对 nth 平移不敏感，
    而且它恰好是"按钮从『登录』变成『登录中…』"这类最有用的信号。

    不报告 URL 变化：``View`` 不含 URL（``action.page_url`` 是操作所在页，
    不是快照的地址），编一个出来就是错的。
    """
    if before is None or after is None:
        missing = [
            name for name, v in (("before", before), ("after", after)) if v is None
        ]
        return {"ok": False, "reason": "no_" + "_".join(missing) + "_snapshot"}

    b = {e.sel: e for e in _iter_all(before.elements)}
    a = {e.sel: e for e in _iter_all(after.elements)}

    added = [a[sel] for sel in a if sel not in b]
    removed = [b[sel] for sel in b if sel not in a]
    changed = [
        (b[sel], a[sel])
        for sel in a
        if sel in b and (b[sel].text or "") != (a[sel].text or "")
    ]

    return {
        "ok": True,
        "seq": {"before": before.seq, "after": after.seq},
        "counts": {"before": len(b), "after": len(a)},
        "added": [_elem_brief(e) for e in added[:limit]],
        "removed": [_elem_brief(e) for e in removed[:limit]],
        "text_changed": [
            {
                "sel": a_el.sel,
                "tag": a_el.tag,
                "from": b_el.text or "",
                "to": a_el.text or "",
                "i_before": b_el.i,
                "i_after": a_el.i,
            }
            for b_el, a_el in changed[:limit]
        ],
        "truncated": {
            "added": max(0, len(added) - limit),
            "removed": max(0, len(removed) - limit),
            "text_changed": max(0, len(changed) - limit),
        },
    }


def _iter_all(elements: list) -> list:
    """按文档序展开 iframe 子元素（``sel`` 跨帧仍然可比）。"""
    out: list = []
    for e in elements:
        out.append(e)
        if e.children:
            out.extend(_iter_all(e.children))
    return out


def _elem_brief(e) -> dict:
    return {"i": e.i, "tag": e.tag, "sel": e.sel, "text": e.text or ""}


def snapshot_slots(trace_id: int, action: dict) -> list[dict]:
    """该 action 在各帧上的快照 seq（供调用方直接拿去调 /view）。"""
    refs = index_db.find_by_call(
        trace_id,
        action.get("action_key") or "",
        "after",
        frame_id=action.get("frame_id") or None,
    )
    return [{"frame_id": r.frame_id, "seq": r.seq, "phase": r.phase} for r in refs]


def siblings(trace_id: int, action: dict) -> dict:
    seq_no = int(action.get("seq_no") or 0)
    rows = index_db.list_actions(trace_id, include_noise=True)
    out: dict = {}
    for row in rows:
        row_seq = int(row.get("seq_no") or 0)
        if row_seq == seq_no - 1:
            out["prev"] = _brief(row)
        elif row_seq == seq_no + 1:
            out["next"] = _brief(row)
    return out


def _brief(row: dict) -> dict:
    return {k: row.get(k) for k in ("seq_no", "action_key", "method", "selector")}


def related_network(trace_id: int, action: dict) -> list[dict]:
    """该 action 时间窗附近的请求（±500ms）。

    ★ 走 ``network_requests`` 的缓存索引，不再每次重扫 zip。
    实测 394 条扫描 13–15ms，而 ``/context`` 是每点一步就调一次 ——
    缓存后同一步反复看是 0 成本，且能顺手给出 ``seq_no``（前端可以
    直接跳到接口详情，不用按 URL 再匹配一遍）。
    """
    start = action.get("start_ms")
    if start is None:
        return []
    end = action.get("end_ms") or start
    lo, hi = float(start) - 500.0, float(end) + 500.0
    out = []
    for item in network_requests(trace_id):
        t = item.get("start_ms")
        if t is None or not (lo <= float(t) <= hi):
            continue
        out.append({
            "seq_no": item["seq_no"],
            "url": item["url"],
            "method": item["method"],
            "status": item["status"],
            "time_ms": float(t),
            "route": item["route"],
            "is_api": item["is_api"],
        })
    return out[:50]


# ---------------------------------------------------------------------------
# 接口请求（trace.network）
# ---------------------------------------------------------------------------

#: trace_key → 全量请求清单（列表形态，不含 headers/body）。
#:
#: 与 screencast 帧同一套缓存（``store.cache.get_list``）：同 key 内容不变，
#: 且随 ``cache.clear(trace_key)`` 一起失效。394 条约 200KB，条目上限 16 份。
def network_requests(trace_id: int) -> list[dict]:
    """该 trace 的全部请求（按开始时间排序，``seq_no`` 从 1 起）。"""
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]

    def load() -> list[dict]:
        z = reader.open_raw_zip(trace_key)
        try:
            return network_parse.list_requests(z)
        finally:
            z.close()

    return cache.get_list(trace_key, "network", load)


def network_list(
    trace_id: int,
    *,
    q: str = "",
    resource_type: str = "",
    only_api: bool = False,
    only_errors: bool = False,
    limit: int = 0,
) -> dict:
    """请求清单 + 汇总。

    ``limit=0``（默认）返回全部：实测最多 394 条，单条约 250 字节，
    前端一次拿全才能本地过滤、本地算计数 —— 分成 5 次请求去翻页，
    换来的复杂度远大于省下的 80KB。

    筛选在服务端也做（AI/MCP 侧需要 ``limit``），但前端不用它 ——
    两边的判据必须一致，所以只有这一份 :func:`_keep` 实现。
    """
    trace = index_db.get_trace(trace_id)
    items = network_requests(trace_id)
    kept = [it for it in items if _keep(it, q=q, resource_type=resource_type,
                                       only_api=only_api, only_errors=only_errors)]
    return {
        "trace_id": trace_id,
        "trace_key": trace["trace_key"],
        "total": len(items),
        "matched": len(kept),
        "summary": network_parse.summarize(items),
        "items": kept[:limit] if limit > 0 else kept,
    }


def _keep(item: dict, *, q: str, resource_type: str, only_api: bool, only_errors: bool) -> bool:
    if only_api and not item.get("is_api"):
        return False
    if only_errors and (item.get("status") or 0) < 400 and not item.get("failure"):
        return False
    if resource_type:
        if resource_type == "other":
            if item["resource_type"] in _KNOWN_TYPES:
                return False
        elif item["resource_type"] != resource_type:
            return False
    if not q:
        return True
    hay = f"{item['method']} {item['url']} {item['route']} {item['resource_type']}".lower()
    return q.lower() in hay


#: 有独立筛选按钮的类型（与前端 chip 一致）。`other` 是"以上都不是"。
_KNOWN_TYPES = frozenset(
    {"xhr", "fetch", "document", "script", "stylesheet", "image", "font", "websocket"}
)


def network_detail(trace_id: int, seq_no: int, *, body_limit: int | None = None) -> dict:
    """一条请求的详情（头 / 请求体 / 响应体）。

    ★ 每次都重新开 zip 读那一条：详情是"用户点了某一行"才发生的事件，
    一次几毫秒；为它把整份 headers 常驻内存，在 394 条的 trace 上要多占
    约 1MB，而 99% 的请求压根不会被点开。
    """
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]
    limit = network_parse.DEFAULT_BODY_LIMIT if body_limit is None else body_limit
    total = len(network_requests(trace_id))

    z = reader.open_raw_zip(trace_key)
    try:
        snap = network_parse.get_snapshot(z, seq_no)
        if snap is None:
            raise NotFound(f"请求 #{seq_no} 不存在（该 trace 共 {total} 条）")
        detail = network_parse.request_detail(z, snap, seq_no=seq_no, body_limit=limit)
    finally:
        z.close()

    # 列表里的 rel_ms 以"首个请求"为零点，详情也必须用同一个零点，
    # 否则同一行在两处显示成两个时间。
    first = next(
        (i["start_ms"] for i in network_requests(trace_id) if i.get("start_ms") is not None),
        None,
    )
    if first is not None and detail.get("start_ms") is not None:
        detail["rel_ms"] = round(float(detail["start_ms"]) - float(first), 1)
    detail["trace_id"] = trace_id
    return detail


def _viewport(expanded: dict) -> dict:
    vp = expanded.get("viewport") or {}
    return {"w": vp.get("width"), "h": vp.get("height")}


__all__ = [
    "build_view", "resolve_ref", "ref_for_phase", "count_phase",
    "input_target_hint", "snapshot_slots", "siblings",
    "related_network", "screenshot", "step_context", "diff_views",
    "network_requests", "network_list", "network_detail",
]
