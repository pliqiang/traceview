import type { McpClientStat } from "@/lib/api/types";
import { num } from "@/lib/format";

import { SERIES } from "./PieChart";

/**
 * 调用方排行（横条）—— 照参考页「活跃用户 TOP 10」那张卡的内容。
 *
 * ## 为什么是 client_id 而不是"用户"
 *
 * 参考页背后有账号系统，所以能画「wangting / dingwei / …」。我们**没有**
 * 账号系统：`identity` 只有 `default / oauth / anonymous` 三种，画出来
 * 就是三根条，撑不起一张榜。真正有区分度的是 `client_id`（哪个 MCP
 * 客户端在调），所以这张卡的标题写「调用方」而不是「用户」——
 * 不能为了像参考页而把客户端说成人。
 *
 * ## 为什么空 client_id 要单独占一行
 *
 * 归到「未标识」而不是丢弃：丢一个，各条之和就不等于总调用，
 * 那个缺口没人解释得了。这与扇区图里"未知工具单独成块"是同一条原则。
 */
export function BarList({
  rows,
  total,
  emptyHint,
}: {
  rows: McpClientStat[];
  /** 窗口内总调用数，用来算占比（不能用这些行之和，否则占比会偏大）。 */
  total: number;
  emptyHint: string;
}) {
  if (rows.length === 0) {
    return <div className="px-3 py-6 text-center text-2xs text-faint-foreground">{emptyHint}</div>;
  }
  const max = Math.max(1, ...rows.map((r) => r.calls));

  return (
    <ul className="space-y-1 px-3 py-2">
      {rows.map((r, i) => {
        const label = r.client_id || "未标识";
        const pct = total > 0 ? (r.calls / total) * 100 : 0;
        return (
          <li key={r.client_id || "__anon"} className="group flex items-center gap-2">
            <span
              className="mono w-40 shrink-0 truncate text-2xs text-foreground"
              title={`${label}${r.identity ? ` · ${r.identity}` : ""}`}
            >
              {label}
            </span>
            <span className="relative h-3 min-w-0 flex-1 overflow-hidden rounded-sm bg-border/40">
              <span
                className="absolute inset-y-0 left-0 rounded-sm transition-[width] duration-300"
                style={{
                  width: `${Math.max(1.5, (r.calls / max) * 100)}%`,
                  background: SERIES[i % SERIES.length],
                }}
              />
            </span>
            <span className="mono w-16 shrink-0 text-right text-2xs text-foreground">
              {num(r.calls)}
            </span>
            <span className="mono w-12 shrink-0 text-right text-2xs text-faint-foreground">
              {pct.toFixed(1)}%
            </span>
          </li>
        );
      })}
    </ul>
  );
}
