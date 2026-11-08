"""统计页的三个几何/计算要点。

这一屏的复杂度在图形上，但真正会出错的是三件**看不见的算术**：

1. 扇区角度是否按调用次数**精确**分配（差一点点没人看得出来，但比例就错了）；
2. 引线标签是否会重叠（重叠了就有一半标签读不出来）；
3. 分布条的坐标是否用对数刻度（用线性会把快工具全挤在左边）。

这里把那三条各自的规则抽成纯函数来测——不经浏览器也要能守住。
"""
from __future__ import annotations

import math

import pytest


# ---------------------------------------------------------------------------
# 扇区几何：与 PieChart.tsx 的 arcPath 同一套公式
# ---------------------------------------------------------------------------


def _arc(cx: float, cy: float, ro: float, a0: float, a1: float):
    def pt(a: float, r: float):
        return (cx + r * math.cos(a), cy + r * math.sin(a))

    return pt(a0, ro), pt(a1, ro), pt((a0 + a1) / 2, ro)


def test_sector_angle_is_proportional_to_calls():
    """一个 3:1 的分布 → 角度也必须是 3:1（圆心角总和 2π）。"""
    counts = [30, 10]
    total = sum(counts)
    angles = [2 * math.pi * (c / total) for c in counts]
    assert angles[0] > angles[1]
    assert abs(angles[0] / angles[1] - 3.0) < 1e-9
    assert abs(sum(angles) - 2 * math.pi) < 1e-9


def test_all_sectors_fit_inside_the_circle():
    """每个扇区的两个端点都落在半径 ro 上 —— 半径算错会让扇区溢出。"""
    cx = cy = 200.0
    ro = 124.0
    start = -math.pi / 2
    for share in (0.5, 0.3, 0.2):
        span = 2 * math.pi * share
        p0, p1, mid = _arc(cx, cy, ro, start + 0.006, start + span - 0.006)
        for p in (p0, p1, mid):
            r = math.hypot(p[0] - cx, p[1] - cy)
            assert abs(r - ro) < 1e-6, f"端点离圆心 {r}，应为 {ro}"
        start += span


def test_single_tool_gets_the_whole_circle():
    """只有一个方法时，跨角必须是 2π（path 的 large-arc 标志要跟着翻）。"""
    span = 2 * math.pi * 1.0
    assert span == pytest.approx(2 * math.pi)
    assert (span > math.pi) is True, "整圆必须走 large-arc 分支"


# ---------------------------------------------------------------------------
# 引线标签：组内均匀铺开，间距不得小于文字高度
# ---------------------------------------------------------------------------

LABEL_MIN_SPREAD = 22  # px；11px 字号两行文字 ≈ 26px，22 是可接受下限
PANEL_H = 300          # 与 PieChart.tsx 的 H 一致
PANEL_CY = 152         # 与 PieChart.tsx 的 cy 一致


def _layout_tops(n: int, cy: float = PANEL_CY, cap: float = PANEL_H - 28, max_spread: float = 40.0):
    """与 PieChart.tsx 的 layout() 同一套算式。"""
    spread = min(max_spread, cap / max(1, n))
    top = cy - ((n - 1) * spread) / 2
    return [top + i * spread for i in range(n)], spread


@pytest.mark.parametrize("n", [1, 2, 3, 5, 7])
def test_labels_never_overlap_for_up_to_seven_tools(n):
    tops, spread = _layout_tops(n)
    assert spread >= LABEL_MIN_SPREAD, f"{n} 个标签时间距只有 {spread:.1f}px，会重叠"
    for a, b in zip(tops, tops[1:]):
        assert b - a == pytest.approx(spread)
        assert b - a >= LABEL_MIN_SPREAD


def test_labels_stay_within_the_panel_height():
    """7 个方法时标签总高不能超出 300px 的画布。"""
    tops, spread = _layout_tops(7)
    assert min(tops) > 0
    assert max(tops) < PANEL_H, "最后一个标签掉出画布了"


# ---------------------------------------------------------------------------
# 分布条：对数刻度
# ---------------------------------------------------------------------------

LO = math.log(3)
HI = math.log(3000)


def _pos(v: float | None) -> float:
    if not v:
        return 0.0
    return min(100.0, max(1.5, ((math.log(v) - LO) / (HI - LO)) * 100))


def test_distribution_bar_is_log_scaled():
    """对数刻度的判据是「倍数 → 等距」，不是「差距小」。

    10ms → 100ms→ 1000ms 每一步都是 10 倍，在对数刻度下每一步的位移
    必须**相等**。线性刻度下这三步会是 3.3% / 33% / 96%，完全不等距。
    """
    steps = [_pos(v) for v in (10, 100, 1000)]
    d1 = steps[1] - steps[0]
    d2 = steps[2] - steps[1]
    assert d1 == pytest.approx(d2, rel=0.02), (
        f"十倍间距必须等距，实测 {d1:.1f} vs {d2:.1f} —— 等距说明是对数刻度"
    )
    assert all(0 < p < 100 for p in steps)


def test_fast_and_slow_tools_are_both_visible():
    """最慢 2340ms、最快 0.5ms —— 两个都必须看得见，不能被压成 0。"""
    fast = _pos(0.53)
    slow = _pos(2340)
    assert fast >= 1.5, "最快的工具也要有最小可见宽度"
    assert slow <= 100
    assert fast < slow


# ---------------------------------------------------------------------------
# 图表尺寸：宽屏下不得按宽高比放大
# ---------------------------------------------------------------------------


def test_charts_use_fixed_height_not_aspect_scaling():
    """★ 用户实测过的回归：图表在 1300px 宽容器里变成一大块空白。

    成因是固定 `viewBox="0 0 720 400"` + `w-full`：浏览器按宽高比把整个
    viewBox 放大 1.8 倍，高度变 720px、`fontSize=11` 变 20px。
    修法是让 viewBox 宽度 = 容器实测像素宽度、高度写死（1 单位 = 1px）。

    这条测试直接读组件源码，守住"高度是常量、字号是常量"这两个事实，
    防止后来的人为了"自适应"又把它改回比例缩放。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "frontend" / "src" / "components" / "mcp"

    pie = (root / "PieChart.tsx").read_text(encoding="utf-8")
    strip = (root / "ToolStrip.tsx").read_text(encoding="utf-8")

    for name, src in (("PieChart", pie), ("ToolStrip", strip)):
        assert "useMeasuredWidth" in src, f"{name} 必须按容器实测宽度生成 viewBox"
        assert 'height={H}' in src, f"{name} 必须写死高度，不能让浏览器按宽高比缩放"
        assert "w-full min-w" not in src, f"{name} 不能用 w-full + 固定 viewBox 放大"
        assert 'fontSize="11"' in src, f"{name} 的刻度字号必须固定 11px"


def test_chart_panel_heights_are_compact():
    """两块图都不该占掉半屏：饼 300px、水平线 92px，加起来不到 400px。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "frontend" / "src" / "components" / "mcp"
    pie = (root / "PieChart.tsx").read_text(encoding="utf-8")
    strip = (root / "ToolStrip.tsx").read_text(encoding="utf-8")

    assert "const H = 300;" in pie
    assert "const H = 92;" in strip


def test_stats_tab_still_renders_the_pie_panel():
    """★ 回归：一次编辑把整个扇形图区块连带 PanelFrame/Legend 误删了，
    页面只剩表格和一条大水平线，而 tsc 因为 import 还在照样通过。

    这条测试守住"扇形图真的被渲染"，而不只是"import 存在"。
    """
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "frontend" / "src" /
           "components" / "mcp" / "StatsTab.tsx").read_text(encoding="utf-8")

    for marker in ("<PanelFrame", "<Legend", "<PieChart", "<ToolStrip",
                   "function PanelFrame", "function Legend", "function ToolTable"):
        assert marker in src, f"StatsTab 缺少 {marker}，扇形图区块可能被误删"
    # 未知工具必须被分离，不能把 data.by_tool 原样喂给图
    assert "data={known}" in src, "扇形图与图例必须只吃 known 的工具"
    assert "unknown.calls" in src, "未知工具必须单独展示"


# ---------------------------------------------------------------------------
# 分位数门槛：与后端 call_stats 的两个常量一致
# ---------------------------------------------------------------------------

MIN_P50 = 5
MIN_P95 = 20


def _percentile(values: list[float], p: int, minimum: int) -> float | None:
    n = len(values)
    if n < minimum:
        return None
    k = max(1, min(n, int(-(-p * n // 100))))
    return values[k - 1]


def test_percentile_matches_frontend_thresholds():
    """前端显示的「样本不足」判定必须与后端同一个门槛。"""
    assert _percentile([1, 2, 3], 50, MIN_P50) is None
    assert _percentile([float(i) for i in range(1, 6)], 50, MIN_P50) == 3.0
    assert _percentile([float(i) for i in range(1, 20)], 95, MIN_P95) is None
    assert _percentile([float(i) for i in range(1, 21)], 95, MIN_P95) == 19.0
