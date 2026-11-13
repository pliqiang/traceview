"""构造可渲染 HTML（``/html`` 端点用）。

与 ``services.build_view`` 的关系：**共用同一套"定位快照 → 读帧 → 展开"**，
只是最后一步分叉 —— 一个投影成元素（给 AI），一个渲染成 HTML（给人眼）。

刻意不合成一个函数：元素视图要跨帧合并进元素列表，HTML 渲染要跨帧
递归成 ``srcdoc``；两条路径的产出形态完全不同，硬合并只会让两边都难读。
"""
from __future__ import annotations

from traceview.api import services_resource_index
from traceview.model import SnapshotRef
from traceview.store import index_db
from traceview.view import render as render_view


def build_html(
    *,
    trace_id: int,
    ref: SnapshotRef,
    include_children: bool = True,
    inline_css: bool = True,
) -> str:
    """把一个快照 ref 渲染成完整 HTML 文档（可直接塞 iframe srcdoc）。"""
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]

    index, css = services_resource_index.get(trace_key)

    main = _expand(trace_id, trace_key, ref)

    frame_html: dict[str, object] = {"__css__": css}
    if include_children:
        for frame_id in _iframe_ids(main):
            child_ref = _child_ref(trace_id, frame_id, ref)
            if child_ref is None:
                continue
            try:
                frame_html[frame_id] = _expand(trace_id, trace_key, child_ref)
            except Exception:
                # 单个坏子帧不该让整屏 500，保留占位
                continue

    viewport = (main.get("viewport") or {}).get("width")
    viewport_w = int(viewport) if isinstance(viewport, (int, float)) else 1280

    return render_view.render(
        main,
        ctx=render_view.RenderCtx(
            trace_key=trace_key,
            frame_url=main.get("frameUrl") or "",
            viewport_w=max(viewport_w, 320),
            frame_html=frame_html,          # type: ignore[arg-type]
            url_index=index,
            _rendering=set(),
            _depth=0,
            _max_depth=6,
            inline_css=inline_css,
        ),
    )


def _expand(trace_id: int, trace_key: str, ref: SnapshotRef) -> dict:
    """读 + 展开一个快照。

    ★ 委托 ``services.load_snapshot``：渲染路径与 AI 路径**必须**用同一份
    读法，否则"元素树里看到的 iframe 内容"与"渲染出来的页面"可能来自
    不同的读取策略（一边整帧读、一边单条读），两栏对不上比只给一种更糟。
    """
    from traceview.api import services

    return services.load_snapshot(trace_id, trace_key, ref)


def _iframe_ids(dom: dict) -> list[str]:
    """主帧 DOM 里内嵌了哪些子帧。"""
    from traceview.view.project import extract_iframes

    return extract_iframes(dom.get("html"))


def _child_ref(trace_id: int, frame_id: str, main_ref: SnapshotRef) -> SnapshotRef | None:
    """为子帧挑快照 seq —— 与元素视图用**同一条**策略。

    必须同策略：否则"元素树里看到的 iframe 内容"与"渲染出来的 iframe 内容"
    会来自不同 seq，两栏对不上，比只给一种更糟。
    """
    from traceview.view.frames import pick_child_seq

    refs = index_db.list_snapshots_of_frame(trace_id, frame_id)
    if not refs:
        return None
    seq, _how = pick_child_seq(refs, main_ref.call_id, main_ref.phase)
    chosen = next((r for r in refs if r.seq == seq), refs[0])
    return chosen


__all__ = ["build_html"]
