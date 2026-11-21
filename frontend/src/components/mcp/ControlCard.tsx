import { RefreshCw } from "lucide-react";

import type { McpStatsWindow } from "@/lib/api/types";
import { num } from "@/lib/format";

export const WINDOWS: { value: McpStatsWindow; label: string }[] = [
  { value: "1h", label: "1 小时" },
  { value: "6h", label: "6 小时" },
  { value: "24h", label: "24 小时" },
  { value: "7d", label: "7 天" },
  { value: "30d", label: "30 天" },
  { value: "all", label: "全部" },
];

export function windowLabel(w: McpStatsWindow | "custom"): string {
  if (w === "custom") return "自定义区间";
  return WINDOWS.find((x) => x.value === w)?.label ?? w;
}

/**
 * 控制卡 —— 照参考页那张「统计范围 + 日期区间 + 刷新」的内容。
 *
 * ## 为什么窗口保留 6 档而不是参考页的 3 档
 *
 * 参考页是给运营看月报的（1d/7d/30d）；这一屏是给"刚把 MCP 接上、
 * 想确认有没有通"的人看的。砍掉 1h/6h 会让那个人只能等一天才知道结果。
 *
 * ## 为什么区间用原生 date input
 *
 * 参考页用 antd 的日历弹层。引一个日历控件要多一个依赖 + 一套焦点管理，
 * 而这里的需求只是"从哪天到哪天"。原生 `<input type="date">` 在
 * Chromium 里自带日历，零依赖、可键盘输入、时区按本地。
 *
 * ## 区间与窗口是互斥的
 *
 * 选了区间就把 chips 置灰。不是懒——两者同时生效时"现在看的是哪个"
 * 没有正确答案，界面必须自己给出唯一解释。
 */
export function ControlCard({
  window: win,
  onWindow,
  range,
  onRange,
  onRefresh,
  isFetching,
  windowCalls,
  summary,
}: {
  window: McpStatsWindow;
  onWindow: (w: McpStatsWindow) => void;
  /** `[since, until]`，ISO `yyyy-mm-dd`；未选区间时为 null。 */
  range: [string, string] | null;
  onRange: (r: [string, string] | null) => void;
  onRefresh: () => void;
  isFetching: boolean;
  windowCalls: number;
  summary: string;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-border bg-card px-3 py-2">
      <span className="text-2xs font-medium text-foreground">统计范围</span>

      <div
        className={
          "flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-background p-0.5 " +
          (range ? "opacity-45" : "")
        }
      >
        {WINDOWS.map((w) => (
          <button
            key={w.value}
            type="button"
            disabled={range !== null}
            onClick={() => onWindow(w.value)}
            aria-pressed={!range && win === w.value}
            className={
              "rounded-md px-2 py-0.5 text-2xs transition-colors disabled:cursor-not-allowed " +
              (!range && win === w.value
                ? "bg-primary font-medium text-primary-foreground"
                : "text-muted-foreground hover:bg-accent hover:text-foreground")
            }
          >
            {w.label}
          </button>
        ))}
      </div>

      <div className="flex items-center gap-1">
        <input
          type="date"
          value={range?.[0] ?? ""}
          onChange={(e) => {
            const v = e.target.value;
            if (!v) return onRange(null);
            onRange([v, range?.[1] || v]);
          }}
          className="mono rounded border border-border bg-background px-1.5 py-0.5 text-2xs text-foreground"
          title="起始日期（本地时区，含当天 00:00）"
        />
        <span className="text-2xs text-faint-foreground">→</span>
        <input
          type="date"
          value={range?.[1] ?? ""}
          onChange={(e) => {
            const v = e.target.value;
            if (!v) return onRange(null);
            onRange([range?.[0] || v, v]);
          }}
          className="mono rounded border border-border bg-background px-1.5 py-0.5 text-2xs text-foreground"
          title="结束日期（本地时区，含当天 23:59）"
        />
        {range ? (
          <button
            type="button"
            onClick={() => onRange(null)}
            className="rounded border border-border px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            title="清掉区间，回到窗口 chips"
          >
            清除
          </button>
        ) : null}
      </div>

      <span className="text-2xs text-faint-foreground">
        窗口内 <b className="mono text-xs text-foreground">{num(windowCalls)}</b> 次调用 · {summary}
      </span>

      <span className="flex-1" />

      <button
        type="button"
        onClick={onRefresh}
        className="flex shrink-0 items-center gap-1 rounded border border-border px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        title="重新读取（页面每 15 秒也会自动刷）"
      >
        <RefreshCw className={`h-3 w-3 ${isFetching ? "animate-spin" : ""}`} />
        刷新
      </button>
    </div>
  );
}

/** `yyyy-mm-dd` → 当地该日 00:00 的 epoch 秒。 */
export function dayStart(raw: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw);
  if (!m) return null;
  const [, y, mo, d] = m;
  const dt = new Date(Number(y), Number(mo) - 1, Number(d), 0, 0, 0, 0);
  return Number.isNaN(dt.getTime()) ? null : Math.floor(dt.getTime() / 1000);
}

/** `yyyy-mm-dd` → 当地该日 23:59:59 的 epoch 秒（区间右端必须含当天）。 */
export function dayEnd(raw: string): number | null {
  const start = dayStart(raw);
  return start === null ? null : start + 24 * 3600 - 1;
}
