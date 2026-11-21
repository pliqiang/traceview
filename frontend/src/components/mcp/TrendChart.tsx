import type {
  McpStatsGranularity,
  McpStatsPoint,
  McpToolSeries,
} from "@/lib/api/types";
import { num } from "@/lib/format";

import { SERIES } from "./PieChart";
import { useMeasuredWidth } from "./useMeasuredWidth";

/**
 * 调用趋势（面积图）—— 照参考页「工具调用趋势」那张卡的内容。
 *
 * ## 三个开关都在卡头，不在卡外
 *
 * 参考页把「分工具 / 按天·按周·按月」放在卡头右侧。这是对的：它们改变的是
 * **这张图怎么切**，不是"整个页面看哪段时间"。放到页面顶部的控制条里，
 * 读者会以为它们也影响下面的分布卡。
 *
 * ## 为什么自己画 SVG
 *
 * 颜色要能读 CSS 变量、字号要固定 11px、不能为一张图加 100KB gzip 的图表库。
 * 面积图比饼图简单，纯路径就够。
 *
 * ## 空桶必须如实显示
 *
 * `calls = 0` 是真实的"这段时间没人调"，不是缺失。所以基线是**贴底的实线**
 * 而不是断开——断开会被读成"没数据"，实际是"零调用"。
 *
 * ## 分工具时为什么只画前 5 + 其他
 *
 * 见后端 `call_stats.SPLIT_TOP`。30 条线挤在 240px 里，连"总量在涨还是跌"
 * 都读不出来。图下必须写清"只画前 5"，否则读者以为那就是全部工具。
 */
export function TrendChart({
  series,
  seriesByTool,
  splitTools,
}: {
  series: McpStatsPoint[];
  seriesByTool: McpToolSeries[];
  splitTools: boolean;
}) {
  const [ref, W] = useMeasuredWidth(720);
  const H = 240;
  const padTop = 14;
  const padBottom = 26;
  const padLeft = 46;
  const padRight = 12;
  const plotW = Math.max(80, W - padLeft - padRight);
  const plotH = H - padTop - padBottom;

  const points = series;
  const lanes = splitTools && seriesByTool.length > 0 ? seriesByTool : null;

  const total = points.reduce((s, p) => s + p.calls, 0);
  // 分工具时刻度要按**最厚那条**算，而不是按合计——否则细线全被压平。
  const maxCalls = Math.max(
    1,
    ...points.map((p) => p.calls),
    ...(lanes ? lanes.flatMap((l) => l.points.map((p) => p.calls)) : []),
  );

  const ticks = niceTicks(maxCalls, 4);
  const yMax = ticks[ticks.length - 1] ?? maxCalls;

  const X = (i: number) => padLeft + (plotW * i) / Math.max(1, points.length - 1);
  const Y = (v: number) => padTop + plotH - (plotH * v) / yMax;

  if (points.length === 0) {
    return (
      <div className="px-4 py-10 text-center text-2xs text-faint-foreground">
        这个窗口内没有时间序列数据。
      </div>
    );
  }

  const linePath = (pts: McpStatsPoint[]) =>
    pts.map((p, i) => `${i === 0 ? "M" : "L"}${X(i).toFixed(1)},${Y(p.calls).toFixed(1)}`).join(" ");

  // x 轴标签：最多 12 个，等距抽稀。全画会在 60 个桶时糊成一团。
  const step = Math.max(1, Math.ceil(points.length / 12));

  return (
    <div ref={ref} className="w-full">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        height={H}
        className="block"
        role="img"
        aria-label={lanes ? "按工具拆分的调用趋势" : "调用趋势"}
      >
        {/* 横向刻度 + 网格 */}
        {ticks.map((v) => (
          <g key={v}>
            <line
              x1={padLeft}
              y1={Y(v)}
              x2={W - padRight}
              y2={Y(v)}
              stroke="var(--border)"
              strokeWidth="1"
              opacity={v === 0 ? 0.9 : 0.35}
            />
            <text
              x={padLeft - 6}
              y={Y(v) + 3}
              textAnchor="end"
              className="mono"
              fontSize="11"
              fill="var(--faint-foreground)"
            >
              {compact(v)}
            </text>
          </g>
        ))}

        {lanes ? (
          /* ---- 分工具：每条线一个颜色，不填充（互相遮挡会看不清）---- */
          lanes.map((lane, li) => (
            <g key={lane.tool}>
              <path
                d={linePath(lane.points)}
                fill="none"
                stroke={SERIES[li % SERIES.length]}
                strokeWidth={lane.tool === "其他" ? 1.2 : 1.8}
                strokeDasharray={lane.tool === "其他" ? "4 3" : undefined}
                opacity="0.95"
              />
              {lane.points.length <= 40
                ? lane.points.map((p, i) => (
                    <circle
                      key={`${lane.tool}-${p.t}`}
                      cx={X(i)}
                      cy={Y(p.calls)}
                      r={2.2}
                      fill={SERIES[li % SERIES.length]}
                    >
                      <title>{`${lane.tool} · ${p.label} · ${p.calls} 次 · 失败 ${p.error}`}</title>
                    </circle>
                  ))
                : null}
            </g>
          ))
        ) : (
          /* ---- 合并视图：面积 + 折线 + 失败虚线 ---- */
          <>
            <path
              d={
                `M${X(0).toFixed(1)},${Y(0).toFixed(1)} ` +
                points.map((p, i) => `L${X(i).toFixed(1)},${Y(p.calls).toFixed(1)}`).join(" ") +
                ` L${X(points.length - 1).toFixed(1)},${Y(0).toFixed(1)} Z`
              }
              fill="var(--primary)"
              opacity="0.16"
            />
            <path
              d={linePath(points)}
              fill="none"
              stroke="var(--primary)"
              strokeWidth="1.8"
              strokeLinejoin="round"
            />
            {points.some((p) => p.error > 0) ? (
              <path
                d={points
                  .map((p, i) => `${i === 0 ? "M" : "L"}${X(i).toFixed(1)},${Y(p.error).toFixed(1)}`)
                  .join(" ")}
                fill="none"
                stroke="var(--danger)"
                strokeWidth="1.4"
                strokeDasharray="3 3"
                opacity="0.9"
              />
            ) : null}
            {points.length <= 40
              ? points.map((p, i) => (
                  <circle key={`d-${p.t}`} cx={X(i)} cy={Y(p.calls)} r={2.4} fill="var(--primary)">
                    <title>{`${p.label} · ${p.calls} 次调用 · 失败 ${p.error}`}</title>
                  </circle>
                ))
              : null}
          </>
        )}

        {/* x 轴标签 */}
        {points.map((p, i) =>
          i % step === 0 ? (
            <text
              key={`x-${p.t}`}
              x={X(i)}
              y={H - 8}
              textAnchor="middle"
              className="mono"
              fontSize="11"
              fill="var(--faint-foreground)"
            >
              {p.label}
            </text>
          ) : null,
        )}
      </svg>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2 pb-1 text-2xs text-faint-foreground">
        {lanes ? (
          <>
            {lanes.map((lane, li) => (
              <span key={lane.tool} className="inline-flex items-center gap-1">
                <i
                  className="inline-block h-0.5 w-3"
                  style={{
                    background:
                      lane.tool === "其他"
                        ? `repeating-linear-gradient(90deg, ${SERIES[li % SERIES.length]} 0 3px, transparent 3px 6px)`
                        : SERIES[li % SERIES.length],
                  }}
                />
                <span className="mono">{lane.tool}</span>
              </span>
            ))}
            <span className="text-warning" title="只画调用最多的前 5 个工具，其余合并为「其他」">
              只画前 5 个工具 · 其余合并为「其他」
            </span>
          </>
        ) : (
          <>
            <span className="inline-flex items-center gap-1">
              <i className="inline-block h-0.5 w-3" style={{ background: "var(--primary)" }} />
              调用 {num(total)}
            </span>
            {points.some((p) => p.error > 0) ? (
              <span className="inline-flex items-center gap-1">
                <i
                  className="inline-block h-0.5 w-3"
                  style={{
                    background:
                      "repeating-linear-gradient(90deg, var(--danger) 0 3px, transparent 3px 6px)",
                  }}
                />
                失败
              </span>
            ) : null}
            <span>悬浮看单桶</span>
          </>
        )}
      </div>
    </div>
  );
}

/**
 * 卡头右侧的粒度 + 分工具开关。与参考页位置一致。
 *
 * ★ 第一档是「自动」而不是「按天」：我们的窗口从 1 小时到全部都有，
 *   1 小时窗口硬按天切只剩 2 个点，趋势图会退化成一条斜线。
 *   「自动」= 沿用后端按窗口挑的桶宽（原来就是这样），按天/周/月是显式覆盖。
 *   参考页能默认按天，是因为它只有 1d/7d/30d 三档长窗口。
 */
export function TrendControls({
  granularity,
  onGranularity,
  splitTools,
  onSplitTools,
}: {
  granularity: McpStatsGranularity;
  onGranularity: (g: McpStatsGranularity) => void;
  splitTools: boolean;
  onSplitTools: (v: boolean) => void;
}) {
  const GRAINS: { value: McpStatsGranularity; label: string; title: string }[] = [
    { value: "auto", label: "自动", title: "按窗口长度自动选桶宽（短窗口时分桶更细）" },
    { value: "day", label: "按天", title: "每个自然日一桶" },
    { value: "week", label: "按周", title: "每个自然周一桶" },
    { value: "month", label: "按月", title: "每个自然月一桶" },
  ];
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label className="flex cursor-pointer items-center gap-1 text-2xs text-muted-foreground">
        <input
          type="checkbox"
          checked={splitTools}
          onChange={(e) => onSplitTools(e.target.checked)}
          className="h-3 w-3 accent-[var(--primary)]"
        />
        分工具
      </label>
      <div className="flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-card p-0.5">
        {GRAINS.map((g) => (
          <button
            key={g.value}
            type="button"
            onClick={() => onGranularity(g.value)}
            aria-pressed={granularity === g.value}
            title={g.title}
            className={
              "rounded-md px-2 py-0.5 text-2xs transition-colors " +
              (granularity === g.value
                ? "bg-primary font-medium text-primary-foreground"
                : "text-muted-foreground hover:bg-accent hover:text-foreground")
            }
          >
            {g.label}
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * 取整刻度。
 *
 * ★ 必须取整：`max=137` 时直接切 4 份会得到 34.25 / 68.5 / 102.75 这种刻度，
 * 读者没法拿它对数。取整到 1/2/5×10^n 之后，刻度都是整数。
 */
function niceTicks(max: number, count: number): number[] {
  if (max <= 0) return [0, 1];
  const raw = max / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag;
  const top = Math.ceil(max / step) * step;
  const out: number[] = [];
  for (let v = 0; v <= top + 1e-9; v += step) out.push(Math.round(v * 100) / 100);
  return out;
}

function compact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 10_000 ? 0 : 1)}k`;
  return String(n);
}
