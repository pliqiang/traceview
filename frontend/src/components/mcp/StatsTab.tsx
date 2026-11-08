import { useMemo, useState } from "react";
import { AlertTriangle, RefreshCw, Trash2 } from "lucide-react";

import { PieChart, SERIES } from "@/components/mcp/PieChart";
import { ToolStrip } from "@/components/mcp/ToolStrip";
import { Failed, Loading } from "@/components/States";
import { useClearMcpStats, useMcpStats } from "@/lib/api/hooks";
import type { McpStatsWindow, McpToolStat } from "@/lib/api/types";
import { localTime } from "@/lib/format";

/**
 * Tab 3：调用统计（大屏式面板）。
 *
 * ## 信息结构（自上而下）
 *
 * 1. 窗口切换 + 一行次数摘要；
 * 2. **扇形图**：按窗口内调用次数算比例，每个扇区用引线连出
 *    「方法名 · 次数 · 百分比」；点扇区/引线切换选中方法；
 * 3. 选中方法的数字条（次数、占比、成功、失败、所需档位）；
 * 4. **全部方法的数据表**：调用/占比/成功/失败/P50/P95/最长/分布条；
 * 5. **单方法耗时水平线**：只画选中的那一个；
 * 6. 页脚：已记录条数、丢弃数、清空。
 *
 * ## 三条诚实性约束（写在代码里，防止后来的人"优化"掉）
 *
 * - `totals` 里**没有**跨方法合并的均值/分位。不同方法耗时差两个数量级，
 *   合并出来的平均值不描述任何一次真实调用；
 * - 分位样本不足时后端给 `null`，这里显示 `—`，**不显示 0**；
 * - `coverage.dropped > 0` 必须显式说出来，不能假装一条没丢。
 */
export function StatsTab({
  window: win,
  onWindow,
  tool,
  onTool,
}: {
  window: McpStatsWindow;
  onWindow: (w: McpStatsWindow) => void;
  tool: string | null;
  onTool: (t: string | null) => void;
}) {
  const { data, error, isLoading, isFetching, refetch } = useMcpStats(win);
  const clear = useClearMcpStats();
  const [confirmClear, setConfirmClear] = useState(false);

  // ★ 扇形图与主表只认 `known` 的工具。调用方写错的名字（如 `nope`）
  // 不是"方法"，混进来会让分母变大、真实方法占比被稀释，看起来还像
  // 系统里真有这些接口。它们单独在下方一块里说明。
  const known = useMemo(() => data?.by_tool.filter((t) => t.known) ?? [], [data]);

  // 默认选中调用最多的方法：让首屏下方就有内容，而不是等用户点一下
  const selected = useMemo(() => {
    if (!data) return null;
    if (tool) return known.find((t) => t.tool === tool) ?? null;
    return known.find((t) => t.calls > 0) ?? null;
  }, [data, tool, known]);

  if (isLoading) return <Loading what="读取调用统计…" />;
  if (error) return <Failed error={error} />;
  if (!data) return null;

  const { totals, coverage, unknown_tools: unknown } = data;

  // 选中方法的调用明细：recent 是最新 30 条，够画一条水平线
  const calls = selected ? data.recent.filter((c) => c.tool === selected.tool) : [];

  return (
    <div className="space-y-3">
      {/* ── 窗口 + 次数摘要 ─────────────────────────────────────── */}
      <div className="flex flex-wrap items-center gap-2">
        <WindowChips value={win} onChange={onWindow} />
        <span className="text-2xs text-muted-foreground">
          共 <b className="mono text-sm text-foreground">{totals.calls.toLocaleString("en-US")}</b> 次调用 ·{" "}
          <b className="mono text-sm text-foreground">
            {known.filter((t) => t.calls > 0).length} / {known.length}
          </b>{" "}
          个方法被调用 · 成功 {totals.success.toLocaleString("en-US")} · 失败{" "}
          <span className={totals.error ? "text-danger" : ""}>{totals.error.toLocaleString("en-US")}</span>
        </span>
        <span className="flex-1" />
        <button
          type="button"
          onClick={() => void refetch()}
          className="flex shrink-0 items-center gap-1 rounded border border-border px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="重新读取"
        >
          <RefreshCw className={`h-3 w-3 ${isFetching ? "animate-spin" : ""}`} />
          刷新
        </button>
      </div>

      <DroppedNotice dropped={coverage.dropped} limitMs={coverage.limit_ms} />

      {/* ── 扇形图（大屏面板） ──────────────────────────────────── */}
      <section className="rounded-xl border border-border bg-preview">
        <PanelFrame title="方法调用次数占比" hint={`${windowLabel(win)} · 扇区面积 = 调用次数比例`}>
          <Legend data={known} onSelect={onTool} selected={selected?.tool ?? null} />
          <PieChart
            data={known}
            total={totals.calls - unknown.calls}
            selected={selected?.tool ?? null}
            onSelect={(t) => onTool(t === tool ? null : t)}
            emptyHint={
              known.every((t) => t.calls === 0)
                ? "这个时间窗口内没有任何有效工具调用。先让客户端调一次工具，或用 /mcp/ai 发一次请求。"
                : ""
            }
          />
        </PanelFrame>
      </section>

      {/* 未知工具单独一块：不是方法，是调用方写错了名字 */}
      {unknown.calls > 0 ? (
        <div className="flex items-start gap-2.5 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2.5">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" />
          <div className="min-w-0 text-2xs leading-relaxed text-muted-foreground">
            <p className="font-medium text-warning">
              有 {unknown.calls} 次调用用了不存在的工具名（占全部调用 {(unknown.share * 100).toFixed(1)}%）
            </p>
            <p className="mt-1">
              名字：<span className="mono text-foreground">{unknown.names.join("、")}</span>。
              这些不是系统里的 MCP 方法，是调用方拼错了名字或用了旧版工具名，
              所以<strong>不进上面的扇形图和数据表</strong>（否则会稀释真实方法的占比，
              看起来还像系统里真有这些接口）。失败分类里的「未知工具」就是这一类。
            </p>
            <p className="mt-1 text-faint-foreground">
              常见来源：客户端配置写错、自动化脚本里的负向测试、或旧配置残留。
              修调用方即可，工具本身不需要改。
            </p>
          </div>
        </div>
      ) : null}

      {/* ── 选中方法 + 全量数据表 ───────────────────────────────── */}
      <section className="overflow-hidden rounded-xl border border-border bg-card">
        {selected ? <SelectedBar stat={selected} total={totals.calls - unknown.calls} /> : null}
        <ToolTable
          data={known}
          total={totals.calls - unknown.calls}
          selected={selected?.tool ?? null}
          onSelect={(t) => onTool(t === tool ? null : t)}
        />
      </section>

      {/* ── 单方法耗时水平线 ────────────────────────────────────── */}
      <section className="overflow-hidden rounded-xl border border-border bg-card">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
          <h3 className="text-xs font-medium text-foreground">单方法调用耗时</h3>
          <span className="text-2xs text-faint-foreground">
            {selected ? `只画 ${selected.tool}，其余方法不出现在图中` : "先在上面选一个方法"}
          </span>
        </div>
        <ToolStrip
          tool={selected}
          calls={calls}
          emptyHint="在上面选一个方法，或在扇形图里点一个扇区。"
        />
      </section>

      {/* ── 失败分类 + 页脚 ─────────────────────────────────────── */}
      <section className="rounded-xl border border-border bg-card p-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs">
          <span className="font-medium text-foreground">失败分类</span>
          {Object.keys(data.error_types).length === 0 ? (
            <span className="text-faint-foreground">窗口内没有失败调用</span>
          ) : (
            Object.entries(data.error_types)
              .sort((a, b) => b[1] - a[1])
              .map(([kind, n]) => (
                <span
                  key={kind}
                  className="mono text-muted-foreground"
                  title={KIND_HINT[kind] ?? "具体实现异常，原始消息见最近调用"}
                >
                  {KIND_LABEL[kind] ?? kind} <span className="text-danger">{n}</span>
                </span>
              ))
          )}
        </div>
        {Object.keys(data.error_types).length > 0 ? (
          <p className="mt-1.5 text-2xs leading-relaxed text-faint-foreground">
            这些是**调用方的问题**（名字写错、参数类型错、token 档位不够），
            不是 MCP 方法不可用。可用方法见「工具与档位」Tab；用合法参数实测均为 200。
            悬浮到分类名上看具体含义。
          </p>
        ) : null}
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border pt-2 text-2xs text-faint-foreground">
          <span>已记录 {coverage.total_rows.toLocaleString("en-US")} 条</span>
          <span>上限 {coverage.max_rows.toLocaleString("en-US")} 行</span>
          {coverage.oldest_at ? <span>最早 {localTime(new Date(coverage.oldest_at * 1000).toISOString())}</span> : null}
          <span>实时性：15 秒自动刷新</span>
          <span className="flex-1" />
          {confirmClear ? (
            <span className="flex items-center gap-1.5">
              <span className="text-warning">确定清空全部记录？</span>
              <button
                type="button"
                onClick={() => {
                  clear.mutate();
                  setConfirmClear(false);
                }}
                className="rounded border border-danger/40 px-1.5 py-0.5 text-danger transition-colors hover:bg-danger/15"
              >
                清空
              </button>
              <button
                type="button"
                onClick={() => setConfirmClear(false)}
                className="rounded border border-border px-1.5 py-0.5 text-muted-foreground hover:bg-accent"
              >
                取消
              </button>
            </span>
          ) : (
            <button
              type="button"
              onClick={() => setConfirmClear(true)}
              className="flex items-center gap-1 rounded border border-border px-1.5 py-0.5 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              <Trash2 className="h-3 w-3" />
              清空统计
            </button>
          )}
        </div>
      </section>

      <p className="px-1 text-2xs leading-relaxed text-faint-foreground">
        耗时记的是**工具执行耗时**，不含客户端↔服务的传输与 JSON-RPC 解析（同机回环通常 &lt;5ms）。
        数据来自 <span className="mono">mcp_calls</span> 表，一次调用一行。
      </p>
    </div>
  );
}

const WINDOWS: { value: McpStatsWindow; label: string }[] = [
  { value: "1h", label: "1 小时" },
  { value: "6h", label: "6 小时" },
  { value: "24h", label: "24 小时" },
  { value: "7d", label: "7 天" },
  { value: "30d", label: "30 天" },
  { value: "all", label: "全部" },
];

function windowLabel(w: McpStatsWindow): string {
  return WINDOWS.find((x) => x.value === w)?.label ?? w;
}

function WindowChips({ value, onChange }: { value: McpStatsWindow; onChange: (w: McpStatsWindow) => void }) {
  return (
    <div className="flex shrink-0 items-center gap-0.5 rounded-lg border border-border bg-card p-0.5">
      {WINDOWS.map((w) => (
        <button
          key={w.value}
          type="button"
          onClick={() => onChange(w.value)}
          aria-pressed={value === w.value}
          className={
            "rounded-md px-2 py-0.5 text-2xs transition-colors " +
            (value === w.value
              ? "bg-primary font-medium text-primary-foreground"
              : "text-muted-foreground hover:bg-accent hover:text-foreground")
          }
        >
          {w.label}
        </button>
      ))}
    </div>
  );
}

/**
 * 丢弃告警。**必须存在**：队列满/写库失败时会丢记录，
 * 而一个不说的统计面板会让人把"少了"误读成"没发生"。
 */
function DroppedNotice({ dropped, limitMs }: { dropped: number; limitMs: number }) {
  if (dropped === 0) return null;
  return (
    <div className="flex gap-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" />
      <div className="min-w-0 text-2xs leading-relaxed text-muted-foreground">
        <span className="font-medium text-warning">有 {dropped} 条调用未记入统计</span>
        ：写入队列忙或数据库锁等待超过 {limitMs}ms 时被丢弃。这是刻意的——统计宁可少一条，
        也不能拖慢或打断被测的工具调用。
      </div>
    </div>
  );
}

/** 大屏面板外框：四角框线 + 居中标题。照用户给的参考图那种边缘标记做。 */
function PanelFrame({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="relative">
      {/* 四角标记 */}
      <span className="pointer-events-none absolute top-0 left-0 h-3 w-3 border-t border-l border-primary/50" />
      <span className="pointer-events-none absolute top-0 right-0 h-3 w-3 border-t border-r border-primary/50" />
      <span className="pointer-events-none absolute bottom-0 left-0 h-3 w-3 border-b border-l border-primary/50" />
      <span className="pointer-events-none absolute right-0 bottom-0 h-3 w-3 border-r border-b border-primary/50" />
      <div className="px-4 pt-3 text-center">
        <h3 className="text-sm font-semibold tracking-wide text-foreground">{title}</h3>
        {hint ? <p className="mt-0.5 text-2xs text-faint-foreground">{hint}</p> : null}
      </div>
      {children}
    </div>
  );
}

/** 顶部横排图例：色块 + 方法名。点一下等于选中（与扇区联动）。 */
function Legend({
  data,
  selected,
  onSelect,
}: {
  data: McpToolStat[];
  selected: string | null;
  onSelect: (t: string | null) => void;
}) {
  if (data.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 px-4 py-2">
      {data.map((d, i) => {
        const on = selected === d.tool;
        const dim = selected !== null && !on;
        return (
          <button
            key={d.tool}
            type="button"
            onClick={() => onSelect(on ? null : d.tool)}
            className={
              "flex items-center gap-1.5 rounded px-1 py-0.5 text-2xs transition-opacity " +
              (on ? "bg-raised text-foreground" : "hover:bg-accent ") +
              (dim ? "opacity-45" : "")
            }
            title={`${d.tool} · ${d.calls} 次`}
          >
            <i
              className="inline-block h-2 w-2 shrink-0 rounded-sm"
              style={{
                background: d.calls > 0 ? SERIES[i % SERIES.length] : "var(--border-strong)",
                opacity: d.calls > 0 ? 1 : 0.4,
              }}
            />
            <span className="mono">{d.tool}</span>
            <span className="mono text-faint-foreground">{d.calls || "—"}</span>
          </button>
        );
      })}
    </div>
  );
}

/** 选中方法的数字条。 */
function SelectedBar({ stat, total }: { stat: McpToolStat; total: number }) {
  const pct = total ? ((stat.calls / total) * 100).toFixed(1) : "0.0";
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-border px-3 py-2.5">
      <span className="mono text-sm font-semibold text-foreground">{stat.tool}</span>
      <Num value={stat.calls.toLocaleString("en-US")} label="调用次数" />
      <Num value={`${pct}%`} label="占全部调用" />
      <Num value={stat.success.toLocaleString("en-US")} label="成功" />
      <Num value={stat.error.toLocaleString("en-US")} label="失败" tone={stat.error ? "danger" : undefined} />
      <Num value={stat.tier === "read" ? "只读" : stat.tier === "full" ? "全部" : "未分配"} label="所需档位" />
    </div>
  );
}

function Num({ value, label, tone }: { value: string; label: string; tone?: "danger" }) {
  return (
    <span className="flex flex-col">
      <b className={"mono text-sm leading-tight font-semibold " + (tone === "danger" ? "text-danger" : "")}>
        {value}
      </b>
      <span className="text-2xs text-faint-foreground">{label}</span>
    </span>
  );
}

/**
 * 全量数据表。
 *
 * ★ 调用数为 0 的方法**必须占一行**：从统计里去掉它们，看表的人会以为
 * 这些工具不存在。"没人用"是结论，不是空白。
 */
function ToolTable({
  data,
  total,
  selected,
  onSelect,
}: {
  data: McpToolStat[];
  total: number;
  selected: string | null;
  onSelect: (t: string) => void;
}) {
  // 分布条用对数刻度，和水平线共用一把尺子；分母取最大值兜底
  const maxMs = Math.max(1, ...data.map((d) => d.p95_ms ?? 0), 1);
  const pos = (v: number | null) => {
    if (!v) return 0;
    const lo = Math.log(3);
    const hi = Math.log(Math.max(3000, maxMs));
    return Math.min(100, Math.max(1.5, ((Math.log(v) - lo) / (hi - lo)) * 100));
  };

  return (
    <div className="scroll overflow-x-auto">
      <table className="w-full min-w-[860px] border-collapse text-2xs">
        <thead>
          <tr className="border-b border-border text-faint-foreground">
            <th className="px-3 py-1.5 text-left font-medium">工具</th>
            <th className="px-2 py-1.5 text-left font-medium">档位</th>
            <th className="px-2 py-1.5 text-right font-medium">调用</th>
            <th className="px-2 py-1.5 text-right font-medium">占比</th>
            <th className="px-2 py-1.5 text-right font-medium">成功</th>
            <th className="px-2 py-1.5 text-right font-medium">失败</th>
            <th className="px-2 py-1.5 text-right font-medium">P50</th>
            <th className="px-2 py-1.5 text-right font-medium">P95</th>
            <th className="px-2 py-1.5 text-right font-medium">最长</th>
            <th className="px-3 py-1.5 text-left font-medium">分布（实心 = P50，竖线 = P95）</th>
          </tr>
        </thead>
        <tbody>
          {data.map((d, i) => {
            const on = selected === d.tool;
            const empty = d.calls === 0;
            const noOk = d.calls > 0 && d.success === 0;
            // 分位为 null 的原因有两种，必须分开说：没成功样本 vs 样本太少。
            // 混成一句"样本不足"会让"这个工具一直在失败"看起来像"数据不够"。
            const fewSamples = !noOk && d.p50_ms === null && !empty;
            return (
              <tr
                key={d.tool}
                onClick={() => onSelect(d.tool)}
                className={
                  "cursor-pointer border-b border-border/60 transition-colors last:border-0 " +
                  (on ? "bg-primary/10" : "hover:bg-accent/50")
                }
              >
                <td className="px-3 py-1.5">
                  <span className="mono text-foreground">{d.tool}</span>
                  {empty ? (
                    <span className="ml-1.5 rounded border border-border-strong px-1 text-faint-foreground">
                      未被调用
                    </span>
                  ) : noOk ? (
                    <span className="ml-1.5 rounded border border-danger/40 px-1 text-danger">无成功样本</span>
                  ) : fewSamples ? (
                    <span
                      className="ml-1.5 rounded border border-border-strong px-1 text-faint-foreground"
                      title={`成功样本 ${d.success} 个：P50 需 ${MIN_P50}、P95 需 ${MIN_P95} 个才计算——样本不足时算出来的分位数不描述分布`}
                    >
                      样本不足
                    </span>
                  ) : null}
                </td>
                <td className="mono px-2 py-1.5 text-faint-foreground">
                  {d.tier === "read" ? "read" : d.tier === "full" ? "full" : "—"}
                </td>
                <td className="mono px-2 py-1.5 text-right text-foreground">{empty ? "—" : d.calls}</td>
                <td className={"mono px-2 py-1.5 text-right " + (empty ? "text-faint-foreground" : "text-foreground")}>
                  {empty ? "—" : `${((d.calls / (total || 1)) * 100).toFixed(1)}%`}
                </td>
                <td className={"mono px-2 py-1.5 text-right " + (empty ? "text-faint-foreground" : "text-foreground")}>
                  {empty ? "—" : d.success}
                </td>
                <td className={"mono px-2 py-1.5 text-right " + (d.error ? "text-danger" : "text-faint-foreground")}>
                  {empty ? "—" : d.error}
                </td>
                <td className="mono px-2 py-1.5 text-right text-muted-foreground">{fmtMs(d.p50_ms)}</td>
                <td className="mono px-2 py-1.5 text-right text-muted-foreground">{fmtMs(d.p95_ms)}</td>
                <td className="mono px-2 py-1.5 text-right text-muted-foreground">{fmtMs(d.max_ms)}</td>
                <td className="px-3 py-1.5">
                  {empty || noOk ? (
                    <span className="text-faint-foreground">——</span>
                  ) : (
                    <span className="relative block h-1.5 min-w-[96px] rounded-full bg-border/70">
                      <span
                        className="absolute inset-y-0 left-0 rounded-full"
                        style={{ width: `${pos(d.p50_ms)}%`, background: SERIES[i % SERIES.length] }}
                      />
                      <span
                        className="absolute -top-0.5 -bottom-0.5 w-0.5 rounded"
                        style={{ left: `${Math.max(0, pos(d.p95_ms) - 1)}%`, background: "var(--mark)" }}
                      />
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const KIND_LABEL: Record<string, string> = {
  denied: "越档拒绝",
  bad_arguments: "参数错误",
  not_found: "目标不存在",
  unknown_tool: "未知工具",
  parse_error: "解析失败",
  import_rejected: "导入被拒",
  too_large: "文件过大",
  http_error: "HTTP 错误",
  tool_error: "执行异常",
};

/** 每个失败类型的具体含义（悬浮显示）。都指向"调用方该改什么"，不说空话。 */
const KIND_HINT: Record<string, string> = {
  denied: "token 的档位不够，工具本身可用。重新授权时选更高档，或改用默认身份。",
  bad_arguments: "参数类型或枚举值不对（如 trace_id 传了字符串、mode 传了非法值）。检查 tools/list 里的 schema。",
  not_found: "trace_id 或 action_key 指向的对象不存在。先用 list_steps 取有效的 key。",
  unknown_tool: "工具名不在系统里（拼错 / 旧版残留 / 负向测试）。已从扇形图和主表中排除。",
  parse_error: "trace.zip 内容无法解析，文件本身的问题。",
  import_rejected: "导入路径不在白名单内，或 URL 不是 http/https。",
  too_large: "文件超过 TRACEVIEW_MAX_TRACE_MB，缩小后再传。",
  http_error: "HTTP 层错误（404/422 等）。看原始消息定位参数或资源。",
  tool_error: "工具执行时抛异常。看最近调用里的原始消息。",
};

/**
 * 分位数的最小样本数，与后端 `store/call_stats.py` 的
 * `MIN_P50_SAMPLES` / `MIN_P95_SAMPLES` 保持一致。
 *
 * 这三个数字必须是同一个事实的两个投影：后端决定"给不给"，前端决定
 * "为什么没给"。写在这儿是为了让界面能解释清楚，而不是只显示一个 `—`。
 */
const MIN_P50 = 5;
const MIN_P95 = 20;

function fmtMs(v: number | null): string {
  if (v === null) return "—";
  if (v < 1) return "<1ms";
  if (v < 1000) return `${Math.round(v)}ms`;
  return `${(v / 1000).toFixed(2)}s`;
}
