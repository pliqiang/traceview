import type { McpToolStat } from "@/lib/api/types";

import { SERIES } from "./PieChart";

/**
 * 分布卡右侧的三列表 —— 照参考页「工具名称 / 调用次数 / 占比」那一栏。
 *
 * ## 为什么只有三列
 *
 * 参考页把这张表**并排**放在饼图右边（380px 固定宽）。11 列塞不进 380px，
 * 硬挤会让每一列都变成省略号。所以这里只保留回答"占比"所必需的三列；
 * 分位数/成功失败/分布条这些属于另一张卡（下面的「全部方法明细」）。
 *
 * ## 为什么行可点
 *
 * 饼图扇区、引线标签、这行表格三处联动选中同一个方法。扇区面积小的时候
 * 点不准，表格行是最好的兜底点击目标——这一条是实测出来的：
 * 0.5% 的扇区只有约 2px 宽。
 */
export function DistTable({
  data,
  total,
  selected,
  onSelect,
  maxHeight = 380,
}: {
  data: McpToolStat[];
  total: number;
  selected: string | null;
  onSelect: (tool: string) => void;
  maxHeight?: number;
}) {
  const max = Math.max(1, ...data.map((d) => d.calls));
  return (
    <div className="scroll min-w-0 flex-1 overflow-auto" style={{ maxHeight }}>
      <table className="w-full border-collapse text-2xs">
        <thead className="sticky top-0 z-10 bg-card">
          <tr className="border-b border-border-strong text-faint-foreground">
            <th className="px-2 py-1.5 text-left font-medium">工具名称</th>
            <th className="px-2 py-1.5 text-right font-medium">调用次数</th>
            <th className="px-2 py-1.5 text-right font-medium">占比</th>
            <th className="px-2 py-1.5 text-left font-medium" aria-label="占比条" />
          </tr>
        </thead>
        <tbody>
          {data.map((d, i) => {
            const on = selected === d.tool;
            const empty = d.calls === 0;
            return (
              <tr
                key={d.tool}
                onClick={() => onSelect(d.tool)}
                className={
                  "cursor-pointer border-b border-border/50 transition-colors last:border-0 " +
                  (on ? "bg-primary/10" : "hover:bg-accent/50")
                }
                title={`${d.tool} · ${d.calls} 次 · 成功 ${d.success} · 失败 ${d.error}`}
              >
                <td className="px-2 py-1">
                  <span className="mono flex items-center gap-1.5 text-foreground">
                    <i
                      className="inline-block h-2 w-2 shrink-0 rounded-sm"
                      style={{
                        background: empty ? "var(--border-strong)" : SERIES[i % SERIES.length],
                        opacity: empty ? 0.4 : 1,
                      }}
                    />
                    <span className="truncate">{d.tool}</span>
                  </span>
                </td>
                <td
                  className={
                    "mono px-2 py-1 text-right " +
                    (empty ? "text-faint-foreground" : "text-foreground")
                  }
                >
                  {empty ? "—" : d.calls}
                </td>
                <td
                  className={
                    "mono px-2 py-1 text-right " +
                    (empty ? "text-faint-foreground" : "text-foreground")
                  }
                >
                  {empty ? "—" : `${pct(d.calls, total)}%`}
                </td>
                <td className="w-16 px-2 py-1">
                  <span className="block h-1.5 min-w-[40px] rounded-full bg-border/60">
                    <span
                      className="block h-1.5 rounded-full"
                      style={{
                        width: `${empty ? 0 : Math.max(2, (d.calls / max) * 100)}%`,
                        background: SERIES[i % SERIES.length],
                      }}
                    />
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function pct(n: number, total: number): string {
  if (!total) return "0.0";
  return ((n / total) * 100).toFixed(1);
}
