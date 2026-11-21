import type { McpCallBrief, McpToolStat } from "@/lib/api/types";

import { useMeasuredWidth } from "./useMeasuredWidth";

/**
 * 单方法的耗时水平线。
 *
 * ## 为什么一次只画一个方法
 *
 * 不同方法的耗时差两个数量级：`list_steps` 15ms，`get_view` 冷启动能到 2.5s。
 * 把它们画在同一个坐标系里，要么快的挤成一条线，要么慢的顶着天花板——
 * 而且读者会下意识地横向比较"谁更慢"，那比较本身没有意义（它们做的是
 * 完全不同的事）。所以这里只画**当前选中的那一个方法**，跟自己的历史比。
 *
 * ## 为什么用对数刻度
 *
 * 单个方法内部也可能跨一个数量级（`get_view`: 14ms ~ 2537ms）。线性刻度下
 * 那 2 个慢点会把其余 58 个点压成一条线；对数是把这个方法内部的抖动
 * 如实摊开。刻度必须标出来——不标就会让人误读成线性。
 *
 * ## 为什么高度写死 92px
 *
 * 这条线只承载一个方法的十几个点，信息量配不上 150px 的高度。压缩到
 * 92px 后与上方表格、下方页脚的密度一致，整屏不再有一块突兀的空白。
 */
export function ToolStrip({
  tool,
  calls,
  emptyHint,
  total,
  truncated,
}: {
  tool: McpToolStat | null;
  calls: McpCallBrief[];
  emptyHint: string;
  /**
   * 窗口内该工具的**真实调用总数**。
   *
   * ★ 为什么必须传进来：`calls` 可能被后端截断到 120 条。只显示
   *   `calls.length` 会让"120 次里画了 120 个点"和"500 次里画了 120 个点"
   *   长得一模一样，而后者已经漏了 380 次。不传时退回 `calls.length`
   *   （调用方明确知道自己在画全部时才这么做）。
   */
  total?: number;
  /** `calls` 是否被截断。true 时必须说出来。 */
  truncated?: boolean;
}) {
  const [ref, W] = useMeasuredWidth(720);
  const H = 92;
  const x0 = 52;
  const x1 = W - 52;
  const cy = 42;
  const LO = 3;
  const HI = 3000;
  const TICKS = [3, 10, 30, 100, 300, 1000, 3000];

  if (!tool) {
    return (
      <div className="px-4 py-5 text-center text-2xs text-faint-foreground">{emptyHint}</div>
    );
  }

  const X = (v: number) => {
    const t = Math.min(HI, Math.max(LO, v));
    return x0 + ((x1 - x0) * (Math.log(t) - Math.log(LO))) / (Math.log(HI) - Math.log(LO));
  };

  const ok = calls.filter((c) => c.result === "success");

  return (
    <div ref={ref} className="w-full">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        height={H}
        className="block"
        role="img"
        aria-label={`${tool.tool} 的单次调用耗时`}
      >
        {TICKS.map((v) => {
          const x = X(v);
          return (
            <g key={v}>
              <line x1={x} y1={10} x2={x} y2={H - 22} stroke="var(--border)" strokeWidth="1" opacity="0.42" />
              <text
                x={x}
                y={H - 8}
                textAnchor="middle"
                className="mono"
                fontSize="11"
                fill="var(--faint-foreground)"
              >
                {v >= 1000 ? `${v / 1000}s` : `${v}ms`}
              </text>
            </g>
          );
        })}

        <line x1={x0} y1={cy} x2={x1} y2={cy} stroke="var(--border-strong)" strokeWidth="1" opacity="0.85" />

        <text x={x0} y={9} className="mono" fontSize="11" fill="var(--faint-foreground)">
          {truncated && total !== undefined
            ? `${calls.length} / ${total} 次调用（只画最近 ${calls.length} 次）`
            : `${total ?? calls.length} 次调用`}
        </text>

        {calls.length === 0 ? (
          <text x={W / 2} y={cy - 8} textAnchor="middle" fontSize="11" fill="var(--faint-foreground)">
            这个方法在窗口内没有调用
          </text>
        ) : (
          <>
            {calls.map((c, i) => {
              // 抖动：同一时刻多次调用会重叠，固定序列错开比随机更能重现
              const jy = (((i * 37) % 13) - 6) * 1.5;
              return (
                <circle
                  key={`${c.started_at}-${i}`}
                  cx={X(c.duration_ms)}
                  cy={cy + jy}
                  r={c.result === "success" ? 2.2 : 3.1}
                  fill={c.result === "success" ? "var(--primary)" : "var(--danger)"}
                  opacity={0.92}
                >
                  <title>{`${c.duration_ms}ms · ${c.result === "success" ? "成功" : c.error_type || "失败"}`}</title>
                </circle>
              );
            })}

            {[
              { label: "P50", value: tool.p50_ms, color: "var(--foreground)" },
              { label: "P95", value: tool.p95_ms, color: "var(--mark)" },
            ].map((m, i) =>
              m.value === null ? null : (
                <g key={m.label}>
                  <line
                    x1={X(m.value)}
                    y1={cy - 11}
                    x2={X(m.value)}
                    y2={cy + 11}
                    stroke={m.color}
                    strokeWidth="1.5"
                  />
                  <text
                    x={X(m.value) + 5}
                    y={cy - 14 - i * 12}
                    className="mono"
                    fontSize="11"
                    fill={m.color}
                  >
                    {`${m.label} ${fmtMs(m.value)}`}
                  </text>
                </g>
              ),
            )}
          </>
        )}
      </svg>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 px-2 pb-1.5 text-2xs text-faint-foreground">
        <Len color="var(--primary)" label={`成功 ${ok.length}`} />
        <Len color="var(--danger)" label={`失败 ${calls.length - ok.length}`} />
        <span>对数刻度 3ms–3s · 悬浮看单次</span>
        {truncated && total !== undefined ? (
          <span className="text-warning" title="后端单方法上限 120 条样本；分位数仍按全部样本计算">
            只画了最近 {calls.length} 次，共 {total} 次
          </span>
        ) : null}
      </div>
    </div>
  );
}

function Len({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <i className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: color }} />
      {label}
    </span>
  );
}

function fmtMs(v: number | null): string {
  if (v === null) return "—";
  if (v < 1) return "<1ms";
  if (v < 1000) return `${Math.round(v)}ms`;
  return `${(v / 1000).toFixed(2)}s`;
}
