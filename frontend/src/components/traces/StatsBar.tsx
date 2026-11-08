import type { Trace } from "@/lib/api/types";
import { num } from "@/lib/format";

/**
 * 指标卡。迁移自旧版 `trace-stats-bar.tsx`。
 *
 * 旧版这一排是"好不好看"的关键：5 个等宽卡片、大数字、分色、小字提示。
 * 它不是装饰——一眼就能看出"这批 trace 有没有问题"。
 */
export interface Stats {
  total: number;
  ready: number;
  failed: number;
  actions: number;
  snapshots: number;
}

export function statsOf(items: Trace[]): Stats {
  return {
    total: items.length,
    ready: items.filter((t) => t.status === "ready").length,
    failed: items.filter((t) => t.status === "failed").length,
    actions: items.reduce((s, t) => s + (t.action_count || 0), 0),
    snapshots: items.reduce((s, t) => s + (t.snapshot_count || 0), 0),
  };
}

const TONE: Record<string, string> = {
  plain: "text-foreground",
  success: "text-success",
  info: "text-info",
  danger: "text-danger",
};

export function StatsBar({ stats }: { stats: Stats }) {
  const cells = [
    { label: "全部 TRACE", value: stats.total, hint: "含解析失败", tone: "plain" },
    { label: "就绪", value: stats.ready, hint: "可查看", tone: "success" },
    { label: "失败", value: stats.failed, hint: "解析出错", tone: "danger" },
    { label: "总操作数", value: stats.actions, hint: "actions", tone: "plain" },
    { label: "总快照数", value: stats.snapshots, hint: "snapshots", tone: "info" },
  ];

  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
      {cells.map((c) => (
        <div key={c.label} className="rounded-xl border border-border bg-card p-4">
          <div className="text-2xs tracking-wider text-muted-foreground uppercase">{c.label}</div>
          <div className={`mono mt-1 text-2xl font-semibold ${TONE[c.tone] ?? TONE.plain}`}>
            {num(c.value)}
          </div>
          <div className="mt-0.5 text-2xs text-faint-foreground">{c.hint}</div>
        </div>
      ))}
    </div>
  );
}
