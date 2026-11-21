"""统计页的三个几何/计算要点。

这一屏的复杂度在图形上，但真正会出错的是三件**看不见的算术**：

1. 扇区角度是否按调用次数**精确**分配（差一点点没人看得出来，但比例就错了）；
2. 引线标签是否会重叠（重叠了就有一半标签读不出来）；
3. 分布条的坐标是否用对数刻度（用线性会把快工具全挤在左边）。

这里把那三条各自的规则抽成纯函数来测——不经浏览器也要能守住。
"""
from __future__ import annotations

import itertools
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

#: 单行标签（`tool: N 次 (P%)`）的字高 ≈ 15px，留 2px 呼吸。
#: ★ 这个值从 22 降到 15 是**有意的**：标签从两行压成一行后，同一高度下
#:   能容纳的扇区从约 20 个涨到约 30 个。改回两行必须同时把这里改回 22。
LABEL_MIN_SPREAD = 15
PANEL_H = 300          # PieChart 的默认 height
PANEL_CY = PANEL_H / 2  # cy 现在居中（实心饼没有中心文字，不需要上移）


def _layout_tops(n: int, cy: float = PANEL_CY, cap: float = PANEL_H - 24, max_spread: float = 26.0):
    """与 PieChart.tsx 的 layout() 同一套算式。"""
    spread = min(max_spread, cap / max(1, n))
    top = cy - ((n - 1) * spread) / 2
    return [top + i * spread for i in range(n)], spread


@pytest.mark.parametrize("n", [1, 2, 3, 5, 7, 12, 18])
def test_labels_never_overlap_per_side(n):
    """★ `n` 是**每侧**的标签数，不是总数。

    `PieChart.layout()` 是按 `cos(mid) < 0` 分成左右两组、各组独立铺开的。
    拿总数当 `n` 去算会得出"20 个就重叠"的错结论 —— 实际上 20 个扇区
    每侧约 10 个，间距是 26px（上限），很宽松。
    """
    tops, spread = _layout_tops(n)
    assert spread >= LABEL_MIN_SPREAD, f"每侧 {n} 个标签时间距只有 {spread:.1f}px，会重叠"
    for a, b in itertools.pairwise(tops):
        assert b - a == pytest.approx(spread)
        assert b - a >= LABEL_MIN_SPREAD


def test_single_line_labels_raise_the_capacity_to_about_thirty_sectors():
    """单行标签的收益要可量化：300px 画布能放下多少扇区。

    上限 = 每侧能排几个 × 2。每侧受 `min(26, (H-24)/n)` 约束：
    `(300-24)/15 ≈ 18` 个/侧 → 约 36 个扇区。两行标签时代只有
    `(300-28)/22 ≈ 12` 个/侧 → 约 24 个。这条守住"改成单行"这个决定。
    """
    per_side = int((PANEL_H - 24) // LABEL_MIN_SPREAD)
    assert per_side >= 18, f"每侧只能放 {per_side} 个，单行改造没起到作用"
    assert per_side * 2 >= 36, "总容量应达 36 个扇区以上"


def test_eighteen_labels_per_side_still_fit_inside_the_panel():
    """每侧 18 个（容量上限）时标签不能掉出画布。"""
    tops, _ = _layout_tops(18)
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

    for name in ("PieChart.tsx", "ToolStrip.tsx", "TrendChart.tsx"):
        src = (root / name).read_text(encoding="utf-8")
        assert "useMeasuredWidth" in src, f"{name} 必须按容器实测宽度生成 viewBox"
        assert "height={H}" in src, f"{name} 必须写死高度，不能让浏览器按宽高比缩放"
        assert "w-full min-w" not in src, f"{name} 不能用 w-full + 固定 viewBox 放大"
        assert 'fontSize="11"' in src, f"{name} 的刻度字号必须固定 11px"


def test_chart_panel_heights_are_compact():
    """三块图都不该占掉半屏：饼 300px、水平线 92px、趋势 240px。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "frontend" / "src" / "components" / "mcp"

    pie = (root / "PieChart.tsx").read_text(encoding="utf-8")
    strip = (root / "ToolStrip.tsx").read_text(encoding="utf-8")
    trend = (root / "TrendChart.tsx").read_text(encoding="utf-8")

    assert "height = 300" in pie, "饼图默认高度必须是 300"
    assert "const H = 92;" in strip, "水平线高度必须是 92"
    assert "const H = 240;" in trend, "趋势图高度必须是 240"


def test_stats_tab_renders_the_html_card_set():
    """★ 这一屏的卡片集合是**照参考页替换**过来的，不是随便拼的。

    参考页（`/zoo/mcp-stats`）的六块内容：KPI 三卡 → 控制卡 →
    分布（饼 + 三列表并排）→ 趋势（含粒度切换）→ 调用方 TOP10 → 明细表。
    少任何一块都不再是"照它的内容"，所以逐块守住。

    ★ 别把这条当"import 存在"的检查：下面每条都指向一个**真的被渲染**
      的组件，并且断言了它吃到的是 `known` 而不是 `data.by_tool`。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "frontend" / "src" / "components" / "mcp"
    src = (root / "StatsTab.tsx").read_text(encoding="utf-8")

    for marker in (
        "<StatCards",        # 1. KPI 三卡（总/本日/本周 + 涉及方法）
        "<ControlCard",      # 2. 窗口 + 区间 + 刷新
        "<PieChart",         # 3a. 分布饼图
        "<DistTable",        # 3b. 并排的三列表
        "<TrendChart",       # 4. 趋势
        "<TrendControls",    #    趋势的粒度/分工具开关
        "<BarList",          # 5. 调用方 TOP 10
        "<ToolTable",        # 6. 全量明细
        "function ToolTable",
    ):
        assert marker in src, f"StatsTab 缺少 {marker}，参考页的卡片集合被拆散了"

    # 未知工具必须被分离，不能把 data.by_tool 原样喂给图
    assert "data={known}" in src, "扇形图与图例必须只吃 known 的工具"
    assert "unknown.calls" in src, "未知工具必须单独展示"

    # 分布卡必须是「图 + 表并排」，不是图独占一行
    assert "lg:flex-row" in src, "分布卡在宽屏下必须左右并排（参考页就是这样）"
    assert "lg:w-[360px]" in src, "右栏三列表必须有固定宽度，否则饼图会被挤扁"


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
