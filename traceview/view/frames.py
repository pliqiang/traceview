"""跨帧合并 —— iframe 里的元素必须能被看到。

为什么必需：实测 trace 2 的 32 个带 selector 的 action 里，**20 个（62%）**
走 ``internal:control=enter-frame``。旧系统只在 HTML 渲染时把 iframe 用 srcdoc
内联，元素清单路径完全没有跨帧 —— 于是 iframe 里的目标恒为"找不到"。

合并策略：主帧里的 ``<iframe src="/snapshot/frame@...">`` 节点 →
取子帧对应快照 → 递归投影 → 挂到 ``children``。
"""
from __future__ import annotations

from collections.abc import Callable

from traceview.model import Element, SnapshotRef
from traceview.view import expand, project


def merge_children(
    *,
    trace_key: str,
    main_ref: SnapshotRef,
    main_elements: list[Element],
    iframe_ids: list[str],
    list_refs: Callable[[str], list[SnapshotRef]],
    load_frame: Callable[[str, list[SnapshotRef]], list[dict]],
) -> list[dict]:
    """把子帧元素挂到主帧对应 iframe 元素的 ``children`` 上。

    返回帧清单，每项带 ``selected_by`` 说明"为什么选了这个 seq"——
    出问题时不用猜是时间近邻还是精确匹配。

    子帧读失败**不抛异常**：保留 iframe 占位，帧清单标 ``load_failed``。
    一个坏子帧不该让整个视图 500。
    """
    slots = {e.child_frame: e for e in main_elements if e.child_frame}
    frame_meta: list[dict] = []
    for child_id in iframe_ids:
        refs = list_refs(child_id)
        if not refs:
            frame_meta.append(
                {"frame_id": child_id, "is_main": False, "selected_by": "no_snapshot"}
            )
            continue
        seq, how = pick_child_seq(refs, main_ref.call_id, main_ref.phase)
        chosen = next((r for r in refs if r.seq == seq), refs[0])
        try:
            child_snaps = load_frame(child_id, refs)
            child_snap = child_snaps[chosen.seq] if 0 <= chosen.seq < len(child_snaps) else {}
            child_expanded = expand.expand(child_snap, child_snaps, chosen.seq)
            child_els, _ = project.project(child_expanded.get("html"), frame_id=child_id)
            project.uniquify(child_els)
        except Exception:
            frame_meta.append(
                {"frame_id": child_id, "is_main": False, "selected_by": "load_failed"}
            )
            continue

        slot = slots.get(child_id)
        if slot is not None:
            # ★ 必须整体平移子帧的 i：每个帧的投影都从 0 开始编号，
            # 直接挂上去会让"顶层 i=19"与"子帧 i=19"撞车。实测
            # trace1 子帧 0..59 / 顶层 0..112，重叠 60 个 —— 调用方用
            # ``target.i`` 取元素时会静默拿到另一个元素。
            slot.children = renumber(child_els, offset=_next_index(main_elements))
        frame_meta.append(
            {
                "frame_id": child_id,
                "is_main": False,
                "seq": chosen.seq,
                "selected_by": how,
                "nodes": len(child_els),
            }
        )
    return frame_meta


def renumber(elements: list[Element], offset: int) -> list[Element]:
    """把子帧元素（含其内部 ``parent_i``）整体平移到主帧下标空间。

    ``parent_i`` 只在同帧内有效，所以必须一起加偏移；否则树形重建时
    子帧节点的父指针会指向主帧里某个不相干的元素。
    """
    if offset == 0:
        return elements
    for e in elements:
        e.i += offset
        if e.parent_i is not None:
            e.parent_i += offset
    return elements


def merge_children_into(slots: list[Element], child_elements: list[Element]) -> None:
    """把子帧元素挂到第一个 iframe 容器上，并完成下标平移。

    从 ``merge_children`` 拆出来，是为了让"下标空间"这条不变量能被
    **脱离 zip / DB** 的单元测试直接验证（构造快照太重，
    而这条规则出错的表现是静默错位，不是崩溃）。
    """
    slot = next((e for e in slots if e.child_frame), None)
    if slot is None:
        return
    slot.children = renumber(child_elements, _next_index(slots))


def _next_index(elements: list[Element]) -> int:
    """主帧下一个可用下标（含已合并的子帧，支持多 iframe 串联）。"""
    top = max((e.i for e in elements), default=-1)
    for e in elements:
        if e.children:
            top = max(top, *[c.i for c in e.children])
    return top + 1


def pick_child_seq(
    refs: list[SnapshotRef],
    main_call_id: str,
    main_phase: str,
) -> tuple[int, str]:
    """为子帧挑一个 seq。

    优先级（实测依据：每帧内 ``(call, phase)`` 唯一率 162/162 与 340/340，
    例外全是"同一 call 重复 81 次的 input"）：

    1. **精确匹配** ``(call_id, phase)`` 且只命中 1 条 → ``call_id_match``
    2. 命中多条 → 在**命中集合内**取时间最近 → ``call_id_nearest``
    3. 未命中 → 全帧最后一个 → ``timestamp_nearest``

    ★ 第 2 步的范围很重要：只在命中集合内取。退化成"全帧最近"会跳出同一
    call，选到不相干的快照——那正是"看起来有内容但内容不对"的典型来源。
    """
    ordered = sorted(refs, key=lambda r: r.seq)
    if not ordered:
        return 0, "no_snapshot"

    if main_call_id:
        exact = [r for r in ordered if r.call_id == main_call_id and r.phase == main_phase]
        if len(exact) == 1:
            return exact[0].seq, "call_id_match"
        if len(exact) > 1:
            with_ts = [r for r in exact if r.captured_at is not None]
            if with_ts:
                return max(with_ts, key=lambda r: r.captured_at).seq, "call_id_nearest"
            return exact[-1].seq, "call_id_nearest"
    return ordered[-1].seq, "timestamp_nearest"


__all__ = ["merge_children", "merge_children_into", "pick_child_seq", "renumber"]
