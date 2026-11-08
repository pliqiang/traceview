"""traceview — Playwright trace 解析与 AI 定位视图。

对外只有两个入口：``parse_trace``（导入）与 ``open_view``（读取）。

设计约束（唯一规则）：依赖单向 ``api → view → store → model``，
``parse`` 只被 ``api`` 调用且只依赖 ``model``。见 tests/traceview/test_layers.py。
"""

from traceview.model import (
    AlreadyImporting,
    Element,
    FrameInfo,
    NotFound,
    ParseError,
    ParseResult,
    SnapshotRef,
    TargetResult,
    View,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "AlreadyImporting",
    "Element",
    "FrameInfo",
    "NotFound",
    "ParseError",
    "ParseResult",
    "SnapshotRef",
    "TargetResult",
    "View",
]
