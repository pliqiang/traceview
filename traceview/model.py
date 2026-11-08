"""traceview 内部数据模型。

全部是 ``@dataclass``，无方法逻辑（除个别便捷属性）。
**不用 Pydantic**：这些是内部模型，序列化走 ``dataclasses.asdict()``；
只有 HTTP 请求体用 Pydantic。
"""
from __future__ import annotations

from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# 异常（只有 3 个，够用即可）
# ---------------------------------------------------------------------------


class TraceviewError(Exception):
    """本包所有异常的基类。"""


class ParseError(TraceviewError):
    """trace.zip 无法解析（格式不认识 / 无 .trace 文件 / 全部行都坏）。"""


class NotFound(TraceviewError):
    """按 id / key 查不到记录。"""


class AlreadyImporting(TraceviewError):
    """同 trace_key 的导入正在进行（``.partial`` 目录已存在）→ HTTP 409。"""


# ---------------------------------------------------------------------------
# 解析产物
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SnapshotRef:
    """一条快照的身份 + 它在磁盘上的位置。

    ``seq`` 是该帧内**按 zip 文件出现顺序**的序号（不按 timestamp 排序）——
    Playwright 的 compact ref ``[[delta, node]]`` 的语义就是"同帧文件序往前
    第 delta 条"，排序会破坏它。
    """

    frame_id: str
    seq: int
    phase: str
    call_id: str
    is_main_frame: bool
    #: "line" → frames/{frame_id}.jsonl 的 byte_offset/byte_len
    #: "gzip" → frames/{frame_id}/{seq}.json.gz（无偏移意义）
    storage_kind: str
    byte_offset: int
    byte_len: int
    captured_at: float | None = None


@dataclass
class FrameInfo:
    frame_id: str
    is_main: bool = False
    page_id: str = ""
    url: str = ""
    parent_frame_id: str | None = None


@dataclass
class ParseResult:
    """解析阶段的完整产出，是 ``store.writer`` 的唯一输入。"""

    trace_key: str
    actions: list[dict] = field(default_factory=list)
    frames: list["FrameInfo"] = field(default_factory=list)
    snapshots: list[SnapshotRef] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: trace_key → frame_id → 该帧按文件序排列的原始快照 dict（writer 要落盘用）
    frame_snapshots: dict[str, list[dict]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 视图产物
# ---------------------------------------------------------------------------


@dataclass
class Element:
    """AI 视图里的一个元素。

    ``parent_i`` / ``nth`` 是 L2 selector 匹配的必要条件：实测扁平列表按末段
    tag 匹配会命中 105 个，无法定位；必须带父链与同 tag 兄弟序。
    """

    i: int
    tag: str
    depth: int
    sel: str
    frame_id: str
    text: str = ""
    attrs: dict = field(default_factory=dict)
    parent_i: int | None = None
    nth: int = 0
    #: ★ 从根到父节点的 selector 路径（**含**中间的非交互节点）。
    #:
    #: 为什么不能用 ``parent_i`` 上溯：``parent_i`` 只连"交互元素的父"，
    #: 而真实 DOM 里 ``#wrap input`` 中的 ``#wrap`` 往往不是交互元素
    #: （实测扁平列表按末段匹配会命中 105 个，必须靠祖先链收窄）。
    #: 这条路径在投影时顺手记下，只存 8 段以内，成本可忽略。
    path: tuple[str, ...] = ()
    children: list["Element"] | None = None
    target: bool = False
    #: iframe 元素专用：``src="/snapshot/frame@..."`` 里的 frame id。
    #: 投影时从原始 attrs 取（src 不在对外白名单里，但要留给跨帧合并用）。
    child_frame: str = ""



@dataclass
class TargetResult:
    found: bool = False
    #: after_target | input_target | css | ""
    layer: str = ""
    #: no_selector | xpath_unsupported | not_found | ""
    reason: str = ""
    element_index: int | None = None
    tag: str = ""
    text: str = ""
    #: 仅 /context 使用：after 视图未命中时，input 视图的独立结果。
    #: 刻意不声称"input 里的元素等于 after 里的某个元素"——两棵展开树之间
    #: 没有稳定同一性，假装能映射就是给出错误答案。
    input_view: dict | None = None
    #: L2b（结构匹配）命中时可直接用的 locator。
    #:
    #: 为什么需要它：结构匹配是在**真实 DOM 树**上求值 selector，命中的往往
    #: 是纯展示节点（`<span>` / 无 id 的 `<div>`），它们压根不在投影后的
    #: ``elements[]`` 里 —— 没有 ``i`` 可给，也就没法像 L1/L2 那样靠
    #: ``element_index`` 反查 ``sel``。此时把**原 selector**（浏览器能直接
    #: 求值的那一条）交给调用方，是唯一诚实的做法。
    sel: str = ""


@dataclass
class View:
    trace_id: int
    frame_id: str
    seq: int
    phase: str
    viewport: dict = field(default_factory=dict)
    frames: list[dict] = field(default_factory=list)
    action: dict | None = None
    target: TargetResult = field(default_factory=TargetResult)
    elements: list[Element] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    total_elements: int = 0
    has_more: bool = False
    #: 投影模式（``full`` / ``interactive`` / ``lite``），序列化时据此决定
    #: 字段裁剪。放在 View 而不是只当参数传，是因为 ``/context`` 会把
    #: 两个 View 再交给序列化器——模式必须跟着数据走，否则两处要对齐参数。
    mode: str = "full"
