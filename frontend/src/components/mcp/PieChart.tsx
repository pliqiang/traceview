import type { McpToolStat } from "@/lib/api/types";

import { useMeasuredWidth } from "./useMeasuredWidth";

/**
 * 大屏式扇区图 —— 按调用次数算比例。
 *
 * ## 形状
 *
 * 用户给的参考是那种**大屏面板**：深色底、四角框线、居中标题、顶部一排
 * 色块图例、中间饼图带引线标签。这里照这个形状做，但配色仍然只用
 * `styles.css` 里已有的 token（不发明新颜色）。
 *
 * ## 为什么引线要排序
 *
 * 扇区是按 share 从大到小排的，于是角度是单调的，但**标签的 y 坐标**如果
 * 直接按角度取，小扇区会挤成一坨。所以标签按左右分组后，在组内按角度顺序
 * **均匀铺开**，再用折线连回去。这是所有正经饼图库的做法，手写也得做。
 *
 * ## 为什么用 SVG 而不是 canvas
 *
 * 扇区、引线、文字都是静态的，没有逐帧动画；SVG 能直接吃 CSS 变量（canvas
 * 读不到 `var(--primary)`），文字也自动跟随系统字体栈，不用手工测量。
 */
export function PieChart({
  data,
  total,
  selected,
  onSelect,
  emptyHint,
}: {
  data: McpToolStat[];
  total: number;
  selected: string | null;
  onSelect: (tool: string) => void;
  emptyHint: string;
}) {
  // 只画有调用的：0 次的没有扇区可占，但它们在图例里必须出现
  const parts = data.filter((d) => d.calls > 0);
  const zero = data.filter((d) => d.calls === 0);

  // ★ 宽度取容器实测像素、高度写死。若用固定的 720×400 viewBox 再 w-full，
  // 宽屏下会按宽高比整体放大（1300px 宽 → 720px 高、字也放大 1.8 倍），
  // 整块面板就变成一大片空白。1 单位 = 1px 才留得住密度。
  const [ref, W] = useMeasuredWidth(720);
  const H = 300;
  const cx = W / 2;
  const cy = 152;
  const R = Math.min(112, Math.max(72, W * 0.13));
  const IR = 0; // 实心饼，不做环：参考图就是实心

  if (total === 0) {
    return (
      <div className="flex flex-col items-center gap-3 px-4 py-16">
        <div className="flex h-32 w-32 items-center justify-center rounded-full border border-dashed border-border-strong">
          <span className="text-2xs text-faint-foreground">0 次</span>
        </div>
        <p className="text-xs text-muted-foreground">{emptyHint}</p>
      </div>
    );
  }

  // ---- 几何：扇区 ----------------------------------------------------------
  const GEO_GAP = parts.length > 1 ? 0.012 : 0;
  type Seg = { d: McpToolStat; a0: number; a1: number; mid: number; key: string };
  const segs: Seg[] = [];
  let angle = -Math.PI / 2;
  for (const d of parts) {
    const span = Math.PI * 2 * (d.calls / total);
    segs.push({
      d,
      a0: angle + GEO_GAP / 2,
      a1: angle + span - GEO_GAP / 2,
      mid: angle + span / 2,
      key: d.tool,
    });
    angle += span;
  }

  // ---- 引线标签：左右分组 + 组内均匀排布 -----------------------------------
  const left = segs.filter((s) => Math.cos(s.mid) < 0);
  const right = segs.filter((s) => Math.cos(s.mid) >= 0);

  type Label = Seg & { ly: number; side: "left" | "right"; p1: [number, number]; p2: [number, number]; bendX: number; textX: number; anchor: "start" | "end" };
  const labels: Label[] = [];

  const layout = (group: Seg[], side: "left" | "right") => {
    // 按 sin(mid) 排序 = 从上到下，这样纵向次序与视觉次序一致
    const sorted = [...group].sort((a, b) => Math.sin(a.mid) - Math.sin(b.mid));
    const n = sorted.length;
    // 标签纵向范围不超过画布高度（留 28px 边距），并且每行至少 26px
    // 才放得下两行 11px 文字。宽度变化时 H 不变，所以这里不会漂移。
    const spread = Math.min(40, (H - 28) / Math.max(1, n));
    const top = cy - ((n - 1) * spread) / 2;
    sorted.forEach((s, i) => {
      const ly = top + i * spread;
      const ox = cx + R * Math.cos(s.mid);
      const oy = cy + R * Math.sin(s.mid);
      const kx = cx + (R + 18) * Math.cos(s.mid);
      const ky = cy + (R + 18) * Math.sin(s.mid);
      // 折点贴着圆外缘，把剩下的宽度全留给文字：窄屏时文字会靠外，
      // 宽屏时不会离饼太远（不像固定 ±(R+52) 那样在 1300px 下显得散）。
      const bendX = side === "left" ? Math.max(10, cx - R - 34) : Math.min(W - 10, cx + R + 34);
      labels.push({
        ...s,
        ly,
        side,
        p1: [ox, oy],
        p2: [kx, ky],
        bendX,
        textX: side === "left" ? bendX - 6 : bendX + 6,
        anchor: side === "left" ? "end" : "start",
      });
    });
  };
  layout(left, "left");
  layout(right, "right");

  const pct = (n: number) => `${((n / total) * 100).toFixed(1)}%`;

  return (
    <div ref={ref} className="scroll w-full overflow-x-auto">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        height={H}
        className="block"
        role="img"
        aria-label="按调用次数计算的方法占比"
      >
        {segs.map((s) => {
          const on = selected === s.d.tool;
          const dim = selected !== null && !on;
          return (
            <path
              key={s.key}
              d={arcPath(cx, cy, R, IR, s.a0, s.a1)}
              fill={seriesColor(indexOf(data, s.d.tool))}
              opacity={dim ? 0.24 : 1}
              stroke={on ? "var(--foreground)" : "none"}
              strokeWidth={on ? 2 : 0}
              className="cursor-pointer transition-opacity duration-150"
              onClick={() => onSelect(s.d.tool)}
            >
              <title>{`${s.d.tool} · ${s.d.calls} 次 · ${pct(s.d.calls)}`}</title>
            </path>
          );
        })}

        {/* 中心总量 */}
        <text
          x={cx}
          y={cy - 4}
          textAnchor="middle"
          className="mono"
          fontSize="24"
          fontWeight="600"
          fill="var(--foreground)"
        >
          {total.toLocaleString("en-US")}
        </text>
        <text x={cx} y={cy + 16} textAnchor="middle" fontSize="11" fill="var(--faint-foreground)">
          次调用
        </text>

        {/* 引线 + 标签 */}
        {labels.map((l) => {
          const on = selected === l.d.tool;
          const dim = selected !== null && !on;
          return (
            <g
              key={`l-${l.key}`}
              opacity={dim ? 0.36 : 1}
              className="cursor-pointer"
              onClick={() => onSelect(l.d.tool)}
            >
              {on ? (
                <rect
                  x={l.side === "left" ? l.textX - 150 : l.textX - 4}
                  y={l.ly - 17}
                  width="154"
                  height="36"
                  rx="5"
                  fill="var(--raised)"
                />
              ) : null}
              <path
                d={`M${l.p1[0].toFixed(1)},${l.p1[1].toFixed(1)} L${l.p2[0].toFixed(1)},${l.p2[1].toFixed(1)} L${l.bendX},${l.ly}`}
                fill="none"
                stroke={on ? "var(--primary)" : "var(--border-strong)"}
                strokeWidth={on ? 1.8 : 1}
              />
              <circle cx={l.p1[0]} cy={l.p1[1]} r={2.6} fill={seriesColor(indexOf(data, l.d.tool))} />
              <text
                x={l.textX}
                y={l.ly - 3}
                textAnchor={l.anchor}
                className="mono"
                fontSize="11.5"
                fontWeight={on ? 600 : 400}
                fill="var(--foreground)"
              >
                {l.d.tool}
              </text>
              <text
                x={l.textX}
                y={l.ly + 12}
                textAnchor={l.anchor}
                className="mono"
                fontSize="11"
                fill="var(--faint-foreground)"
              >
                {`${l.d.calls} 次 · ${pct(l.d.calls)}`}
              </text>
            </g>
          );
        })}
      </svg>

      {zero.length > 0 ? (
        <p className="px-2 pb-1 text-2xs text-faint-foreground">
          窗口内未调用（不占扇区）：{zero.map((z) => z.tool).join("、")}
        </p>
      ) : null}
    </div>
  );
}

/** 实心扇（内半径 0 时退化成三角扇，用同一个 path，少一个分支）。 */
function arcPath(cx: number, cy: number, ro: number, ri: number, a0: number, a1: number): string {
  // 返回元组而不是数组：noUncheckedIndexedAccess 下 number[] 解构出来是
  // number | undefined，会让下面每个插值都变成类型错误。
  const pt = (a: number, r: number): [number, number] => [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  const large = a1 - a0 > Math.PI ? 1 : 0;
  const [x0, y0] = pt(a0, ro);
  const [x1, y1] = pt(a1, ro);
  if (ri <= 0) {
    return `M${cx},${cy} L${x0.toFixed(2)},${y0.toFixed(2)} A${ro},${ro} 0 ${large} 1 ${x1.toFixed(2)},${y1.toFixed(2)} Z`;
  }
  const [x2, y2] = pt(a1, ri);
  const [x3, y3] = pt(a0, ri);
  return (
    `M${x0.toFixed(2)},${y0.toFixed(2)} A${ro},${ro} 0 ${large} 1 ${x1.toFixed(2)},${y1.toFixed(2)}` +
    ` L${x2.toFixed(2)},${y2.toFixed(2)} A${ri},${ri} 0 ${large} 0 ${x3.toFixed(2)},${y3.toFixed(2)} Z`
  );
}

/**
 * 系列配色。全部取自 `styles.css` 的调色板（同一色相 195–210 / 68 / 25 的
 * 明度阶梯），**不发明新颜色**——这也是为什么它看起来像这个应用的图，
 * 而不是插进来的一张别人的图。
 */
export const SERIES = [
  "var(--primary)",
  "var(--success)",
  "var(--mark)",
  "var(--info)",
  "var(--warning)",
  "var(--danger)",
  "var(--border-strong)",
] as const;

function seriesColor(index: number): string {
  return SERIES[index % SERIES.length] ?? SERIES[0];
}

/** 在**全量**列表里取下标，保证同一工具在任何视图里颜色一致。 */
function indexOf(all: McpToolStat[], tool: string): number {
  const i = all.findIndex((d) => d.tool === tool);
  return i < 0 ? 0 : i;
}
