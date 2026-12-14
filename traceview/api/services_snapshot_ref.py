"""快照引用：让"一份屏幕"能被表达成字符串，三种入口共用一套解析。

为什么需要它
============

对比功能要能拿**任意一份快照**当右侧那一屏。而库里有两种东西：

1. **已物化的归档**（``archive_key``）—— 有目录、有 boxes、有候选分区；
2. **trace 里还没物化的快照**（``trace_id + frame_id + seq + phase``）——
   能渲染、能求值 DOM，但没有归档带来的一切。

原先所有接口（``/diff``、``/locator-verify``）只收 ``archive_key``。于是
"我想和 trace 里另一个快照比一下" 这个需求只能靠**先归档**来满足，而归档是
写盘动作：一份几 MB 到几十 MB。

★ 更要紧的一条：归档 key 是 ``sha256(trace_key|frame_id|seq)`` —— **不含 phase**。
  所以同一 seq 的 ``before`` 与 ``after`` 会算出**同一个 key**。实测因此
  覆盖/删除过真实归档。让"只是想看一眼"走这条写盘路径，是在反复触发这个坑。

所以定义一个**引用语法**，两种都收：

===============================  ============================================
写法                              含义
===============================  ============================================
``arc:<archive_key>``            已物化的归档
``<archive_key>``（无前缀）       同上 —— **向后兼容**，现有调用方不用改
``trc:<trace_id>:<frame_id>:<seq>:<phase>``  未物化的 trace 快照
===============================  ============================================

为什么不加新路由 / 不改响应形状
==============================

虚拟快照与归档的区别**只在"怎么取 DOM"这一步**。上层（求值、四态、转移结论）
完全一样。所以解析集中在这一个模块，接口只是多收一种入参形式 ——
而不是再开一套 ``/virtual-diff`` 之类，那会让两条路的判定慢慢分叉。

★ phase 只接受 ``before`` / ``input`` / ``after``：它与 ``MaterializeBody``
  的 pattern 一致。允许任意字符串会让拼错的 ref 一路走到读盘才失败，
  那时错误信息已经指不回入参了。
"""
from __future__ import annotations

import logging
from typing import Any, NamedTuple

from traceview.model import NotFound

log = logging.getLogger(__name__)

#: 归档前缀（可省略）。
PREFIX_ARCHIVE = "arc:"
#: trace 快照前缀。
PREFIX_TRACE = "trc:"

#: 与 ``routes_pages.MaterializeBody.phase`` 的 pattern 保持同一集合。
VALID_PHASES = ("before", "input", "after")


class RefError(ValueError):
    """引用写法非法。

    ★ 单独一个异常类型（而不是复用 ``ValueError``）：路由层要把它翻成
      422 并把 **合法形式** 一起回给调用方 —— 只说"参数错误"会让人去猜。
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class SnapshotRef(NamedTuple):
    """解析后的引用。

    ``kind`` 为 ``"archive"`` 时只有 ``archive_key`` 有意义；
    为 ``"trace"`` 时用 ``trace_id`` / ``frame_id`` / ``seq`` / ``phase``。
    """

    kind: str
    raw: str
    archive_key: str = ""
    trace_id: int = 0
    frame_id: str = ""
    seq: int = -1
    phase: str = "after"

    @property
    def is_archive(self) -> bool:
        return self.kind == "archive"

    @property
    def is_trace(self) -> bool:
        return self.kind == "trace"

    def label(self) -> str:
        """人能读的一行 —— 界面上选中的那一屏显示什么。"""
        if self.is_archive:
            return self.archive_key
        return f"trace {self.trace_id} · {self.phase}@{self.seq}"


def parse_ref(raw: str) -> SnapshotRef:
    """把引用字符串解析成 :class:`SnapshotRef`；非法抛 :class:`RefError`。

    ``arc:`` 前缀可省略（裸 ``archive_key`` 按归档处理）—— 这条是**兼容性
    承诺**：``/diff?left=&right=`` 的现有调用方传的就是裸 key，行为不许变。
    """
    text = (raw or "").strip()
    if not text:
        raise RefError("快照引用不能为空")

    if text.startswith(PREFIX_TRACE):
        parts = text[len(PREFIX_TRACE) :].split(":")
        if len(parts) != 4:
            raise RefError(
                f"trace 引用的格式是 "
                f"'{PREFIX_TRACE}<trace_id>:<frame_id>:<seq>:<phase>'，实际 {text!r}"
            )
        raw_id, frame_id, raw_seq, phase = parts
        try:
            trace_id = int(raw_id)
        except ValueError:
            raise RefError(f"trace_id 必须是整数，实际 {raw_id!r}") from None
        if trace_id <= 0:
            raise RefError(f"trace_id 必须是正整数，实际 {trace_id}")
        if not frame_id:
            raise RefError("frame_id 不能为空")
        try:
            seq = int(raw_seq)
        except ValueError:
            raise RefError(f"seq 必须是整数，实际 {raw_seq!r}") from None
        if seq < 0:
            raise RefError(f"seq 必须 ≥ 0（虚拟引用不接受 -1＝自动），实际 {seq}")
        if phase not in VALID_PHASES:
            raise RefError(
                f"phase 必须是 {'/'.join(VALID_PHASES)} 之一，实际 {phase!r}"
            )
        return SnapshotRef(
            kind="trace",
            raw=text,
            trace_id=trace_id,
            frame_id=frame_id,
            seq=seq,
            phase=phase,
        )

    # 裸 key 也当归档（向后兼容：`?cmp=<archive_key>` 是既有链接的形状）
    key = text.removeprefix(PREFIX_ARCHIVE)
    if not key:
        raise RefError(f"'{PREFIX_ARCHIVE}' 前缀后面必须跟 archive_key")
    return SnapshotRef(kind="archive", raw=text, archive_key=key)


def ref_to_str(ref: SnapshotRef) -> str:
    """:class:`SnapshotRef` → 引用字符串（写回 URL / 响应时用）。"""
    if ref.is_archive:
        return f"{PREFIX_ARCHIVE}{ref.archive_key}"
    return f"{PREFIX_TRACE}{ref.trace_id}:{ref.frame_id}:{ref.seq}:{ref.phase}"


def load_html(ref: SnapshotRef) -> Any | None:
    """取这一屏的 **node-array**（后端求值用的那份结构）。

    两条路都在这里收口，因为下面这条不变式必须成立：

    > 同一份快照，不论是"归档"还是"虚拟引用"，读到的 DOM 必须是同一份。

    ★ 虚拟侧**不复用** ``services_html.build_html``（那个渲染成 HTML 字符串，
      给浏览器看）：后端求值要的是 ``[tag, attrs, ...children]`` 结构。
      走 ``services.load_snapshot`` 才是与 ``/view`` 同一条链
      （``/view`` 的 elements 与 ``/html`` 的渲染结果必然指向同一快照，
      靠的就是共用 ``load_snapshot``）。

    读不到（trace 被删 / 快照不存在 / 归档目录坏了）返回 ``None``，
    由调用方报 ``unsupported``（**不是** ``miss``）。
    """
    if ref.is_archive:
        from traceview.api import services_fingerprint

        return services_fingerprint.load_html_for_archive(ref.archive_key)

    from traceview.api import services
    from traceview.store import index_db

    try:
        trace = index_db.get_trace(ref.trace_id)
        frames = index_db.list_frames(ref.trace_id)
        snap_ref = services.resolve_ref(
            ref.trace_id, frames, ref.frame_id, ref.seq, None, ref.phase
        )
        data = services.load_snapshot(ref.trace_id, trace["trace_key"], snap_ref)
    except (NotFound, KeyError, ValueError, OSError):
        # 引用指向的东西不在了 —— 这不是入参格式错，是它真的没了
        return None
    html = data.get("html")
    return html if isinstance(html, list) and html else None


def viewport_of(ref: SnapshotRef) -> dict | None:
    """这一屏的视口尺寸 ``{"w":…, "h":…}``；拿不到返回 ``None``。

    ★ 虚拟侧必须问出**真实**视口（``/view`` 里带着），不能给个默认值：
      对比视图两侧用**同一个 scale**，一方视口猜错会让"同一块在两屏里
      看起来不同宽" —— 那是缩放造成的假差异，而对比最容易误读的就是这个。

    ★ 归档侧返回 ``None``：它的视口在 ``manifest`` 里由 ``services_diff``
      读出来（那里已经有这条链），这里不重复实现一份。
    """
    if ref.is_archive:
        return None
    from traceview.api import services
    from traceview.store import index_db

    try:
        trace = index_db.get_trace(ref.trace_id)
        frames = index_db.list_frames(ref.trace_id)
        snap_ref = services.resolve_ref(
            ref.trace_id, frames, ref.frame_id, ref.seq, None, ref.phase
        )
        data = services.load_snapshot(ref.trace_id, trace["trace_key"], snap_ref)
    except (NotFound, KeyError, ValueError, OSError):
        return None
    vp = data.get("viewport") or {}
    # ★ 快照里的键是 ``width`` / ``height``（Playwright 原始字段），
    #   而 API 对外一律用 ``w`` / ``h``（与 ``services_diff`` 的
    #   ``{"w":…, "h":…}`` 同形）。这里做**唯一一次**翻译。
    #   实测踩到：按 ``w`` 取会恒为 ``None``，于是"视口拿不到"，
    #   而调用方会静默退回一个默认值 —— 那正是对比视图里
    #   "两屏看起来不同宽"的来源。
    w = vp.get("width")
    h = vp.get("height")
    if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0:
        return None
    return {"w": w, "h": h}


__all__ = [
    "PREFIX_ARCHIVE",
    "PREFIX_TRACE",
    "VALID_PHASES",
    "RefError",
    "SnapshotRef",
    "load_html",
    "parse_ref",
    "ref_to_str",
    "viewport_of",
]
