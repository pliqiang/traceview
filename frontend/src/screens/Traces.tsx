import { useMemo, useState } from "react";
import { CheckCircle2, Clock, ExternalLink, RefreshCw, RotateCw, Search, Trash2 } from "lucide-react";

import { Empty, Failed, Loading } from "@/components/States";
import { Shell, PageBody } from "@/components/Shell";
import { StatsBar, statsOf } from "@/components/traces/StatsBar";
import { UploadHero } from "@/components/traces/UploadHero";
import { ImportSources } from "@/components/traces/ImportSources";
import { RecorderCard } from "@/components/traces/RecorderCard";
import { useDeleteTrace, useReparse, useTraces, useUpload } from "@/lib/api/hooks";
import type { Trace, TraceListWithLimit } from "@/lib/api/types";
import { navigate } from "@/lib/router";
import { localTime, num, shortKey, size } from "@/lib/format";

/* ★ 这里**不再**有客户端字节上限常量。
 *
 * 曾经是 `const MAX_BYTES = 200 * 1024 * 1024`，而后端上限是
 * `TRACEVIEW_MAX_TRACE_MB`（默认 512MB）—— 一份 300MB 的合法 trace
 * 会被界面挡下并提示"文件超过 200MB"。上限现在从 `/api/traces` 的
 * `max_trace_bytes` 取，只有一个真相来源。
 */

/**
 * 表格列宽。全部按「最宽内容 + 少量余量」定，紧凑左对齐。
 *
 * ★ 踩过的两个坑：
 * 1. 名称列给 `1fr` → 吃掉 452px（内容只有 110px），把状态推到 x=723，
 *    看着像"状态和名称不相干"。
 * 2. 把两组信息推向左右两端（中间留 spacer）→ 中间出现 266px 死白。
 *
 * 现在：每列刚好装下最宽内容，列距 12px。右侧剩余空白是"表格比窗口窄"，
 * 属正常。
 */
/* 6 列按比例填满整行（flex 代理，份额之和 = 1）。
 * 比例依据各列内容的相对宽度：
 *   名称最宽（sha 或测试名） · 状态只需装徽章 · 内容三段计数 · 大小含体量条 · 时间固定 · 操作 2 图标
 *
 * 用 `flexGrow` 而不是固定像素：窗口宽度变化时整表一起伸缩，
 * 不会出现「右边空一大块」或「挤到换行」。 */
const COLS = { name: 30, status: 10, content: 26, size: 12, time: 13, act: 11 } as const;
const grow = (n: number) => ({ flex: `${n} 1 0%` });

/**
 * 列表页。视觉规格来自 `rebuild/design/merged.html`。
 *
 * 三个关键决策（都有实测依据）：
 *
 * 1. **名称列自动退化** —— 实测 6/6 条 zip 的文件名就是 `trace_key + ".zip"`
 *    （sha 命名的 zip）。这时第二行再显示一遍 sha 是零信息。
 *    判断在渲染时做：`original_name` 以 `trace_key` 开头就当退化处理。
 *
 * 2. **列宽按内容定宽 + 均分剩余为列距**（`space-between`），
 *    而不是让某一列吃掉全部弹性 —— 旧实现名称列独占 67%，
 *    右半边的状态/大小被挤到换行。
 *
 * 3. **操作槽位常驻** —— 加第 3、4 个行内按钮不需要改表格结构。
 */
export function Traces() {
  const { data, isLoading, error } = useTraces();
  const upload = useUpload();
  const remove = useDeleteTrace();
  const reparse = useReparse();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState<"all" | "ready" | "failed">("all");

  const all = data?.items ?? [];
  const stats = useMemo(() => statsOf(all), [all]);
  // 上限来自后端（`TRACEVIEW_MAX_TRACE_MB`）。★ 不在客户端写死：
  // 曾经这里硬编码 200MB，而后端允许 512MB —— 界面会说谎挡掉合法文件。
  const maxBytes = (data as TraceListWithLimit | undefined)?.max_trace_bytes;

  const items = useMemo(() => {
    const s = q.trim().toLowerCase();
    return all.filter((t) => {
      if (status !== "all" && t.status !== status) return false;
      if (!s) return true;
      return t.original_name.toLowerCase().includes(s) || t.trace_key.toLowerCase().includes(s);
    });
  }, [all, q, status]);

  const pick = (file: File) => {
    if (!file.name.toLowerCase().endsWith(".zip")) {
      alert("只接受 trace.zip");
      return;
    }
    // 已知上限且超限时先在本地挡一次（省一次上传），提示里写真实数值；
    // 上限未知就放行，让后端用 413 给出权威答案。
    if (maxBytes && file.size > maxBytes) {
      alert(`文件 ${size(file.size)} 超过上限 ${size(maxBytes)}（TRACEVIEW_MAX_TRACE_MB）`);
      return;
    }
    upload.mutate(file);
  };

  return (
    <Shell
      title="导入 & 列表"
      subtitle={data ? `${num(data.total)} 个 trace` : undefined}
      actions={
        <div className="flex items-center gap-1.5">
          {upload.isPending ? (
            <span className="flex items-center gap-1.5 text-xs text-primary">
              <Clock className="h-3.5 w-3.5 animate-pulse" /> 解析中
            </span>
          ) : null}
          {/* 主操作区：未来的「批量导入」「按项目筛选」都加在这里，不影响表格 */}
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="flex items-center gap-1 rounded-md border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            title="重新拉取列表"
          >
            <RefreshCw className="h-3 w-3" />
            刷新
          </button>
        </div>
      }
    >
      <PageBody>
        <div className="space-y-3">
          <UploadHero busy={upload.isPending} onFile={pick} />

          <ImportSources />

          {/* 「这个 zip 从哪来」—— 拖拽区默认你已经有文件了，但真实情况是
              得先录出来。两条产法各有前提，写在页面上比藏进 README 好。 */}
          <RecorderCard />

          {upload.error ? (
            <div className="rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-xs text-danger">
              上传失败：{upload.error instanceof Error ? upload.error.message : "未知错误"}
            </div>
          ) : null}

          <StatsBar stats={stats} />

          <TraceTable
            items={items}
            total={all.length}
            q={q}
            onQ={setQ}
            status={status}
            onStatus={setStatus}
            loading={isLoading}
            error={error}
            onDelete={(id) => remove.mutate(id)}
            onReparse={(id) => reparse.mutate(id)}
            reparsingId={reparse.isPending ? (reparse.variables ?? null) : null}
          />
        </div>
      </PageBody>
    </Shell>
  );
}

/**
 * 表格。用 `div` + CSS Grid 而不是 `<table>`：需要「列宽按内容定宽、
 * 剩余空间均分为列距」的布局，`<table>` 的自动布局做不到（它会把
 * 剩余空间全给唯一弹性列，这正是旧实现名称列占 67% 的原因）。
 *
 * 可访问性用 role 补齐。
 */
function TraceTable({
  items,
  total,
  q,
  onQ,
  status,
  onStatus,
  loading,
  error,
  onDelete,
  onReparse,
  reparsingId,
}: {
  items: Trace[];
  total: number;
  q: string;
  onQ: (v: string) => void;
  status: "all" | "ready" | "failed";
  onStatus: (v: "all" | "ready" | "failed") => void;
  loading: boolean;
  error: unknown;
  onDelete: (id: number) => void;
  onReparse: (id: number) => void;
  /** 正在重解析的 trace_id（按钮转圈用），null = 空闲。 */
  reparsingId: number | null;
}) {
  // 体量条的参照上界取本页最大一条：不写死常量，换数据也不用改。
  const maxBytes = Math.max(...items.map((t) => t.size_bytes ?? 0), 1);

  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card">
      {/* 工具条 */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <span className="text-xs font-medium text-foreground">全部 trace</span>
        <span className="rounded bg-muted px-1.5 py-0.5 text-2xs text-muted-foreground">
          {num(total)}
        </span>
        <span className="text-2xs text-faint-foreground">按时间倒序</span>
        <span className="flex-1" />

        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2 h-3 w-3 -translate-y-1/2 text-faint-foreground" />
          <input
            value={q}
            onChange={(e) => onQ(e.target.value)}
            placeholder="搜索 trace_key 或文件名"
            className="h-7 w-56 rounded-md border border-input bg-transparent pr-2 pl-7 text-xs text-foreground placeholder:text-faint-foreground focus-visible:border-primary"
          />
        </div>

        <div className="flex items-center gap-0.5 rounded-md border border-border p-0.5">
          {(["all", "ready", "failed"] as const).map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => onStatus(s)}
              className={
                "rounded px-2 py-0.5 text-2xs transition-colors " +
                (status === s
                  ? "bg-muted text-foreground"
                  : "text-muted-foreground hover:text-foreground")
              }
            >
              {s === "all" ? "全部" : s}
            </button>
          ))}
        </div>
      </div>

      {/* 表头 —— 列宽与数据行共用 COLS 常量，两处必须一致 */}
      <div
        role="row"
        className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 py-2 pr-7 pl-3 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"
      >
        <span role="columnheader" style={grow(COLS.name)} className="min-w-0 shrink-0">
          名称
        </span>
        <span role="columnheader" style={grow(COLS.status)} className="min-w-0 shrink-0">
          状态
        </span>
        <span role="columnheader" style={grow(COLS.content)} className="min-w-0 shrink-0">
          内容
        </span>
        <span role="columnheader" style={grow(COLS.size)} className="min-w-0 shrink-0">
          大小
        </span>
        <span role="columnheader" style={grow(COLS.time)} className="min-w-0 shrink-0">
          时间
        </span>
        <span
          role="columnheader"
          style={grow(COLS.act)}
          className="shrink-0 text-right"
        >
          操作
        </span>
      </div>

      {loading ? <Loading what="读取 trace 列表…" /> : null}
      {error ? <Failed error={error} /> : null}
      {!loading && !error && items.length === 0 ? (
        <Empty
          title={total === 0 ? "还没有 trace" : "没有匹配的 trace"}
          hint={
            total === 0
              ? "把 trace.zip 拖进上方区域，或点上传按钮。"
              : "换个关键词或状态筛选试试。"
          }
        />
      ) : null}

      <div role="rowgroup">
        {items.map((t) => (
          <TraceRow
            key={t.trace_id}
            trace={t}
            maxBytes={maxBytes}
            onDelete={() => onDelete(t.trace_id)}
            onReparse={() => onReparse(t.trace_id)}
            reparsing={reparsingId === t.trace_id}
          />
        ))}
      </div>

      {/* 合计行：把指标的一部分落到表格尾，省一次视线往返 */}
      {items.length > 0 ? (
        <div className="flex items-center gap-4 border-t border-border px-3 py-2 text-2xs text-faint-foreground">
          <span>
            合计 <span className="mono text-muted-foreground">{num(items.length)}</span> 个 trace
          </span>
          <span>
            <span className="mono text-muted-foreground">
              {num(items.reduce((s, t) => s + t.action_count, 0))}
            </span>{" "}
            操作
          </span>
          <span>
            <span className="mono text-muted-foreground">
              {num(items.reduce((s, t) => s + t.snapshot_count, 0))}
            </span>{" "}
            快照
          </span>
          <span>
            <span className="mono text-muted-foreground">
              {size(items.reduce((s, t) => s + (t.size_bytes ?? 0), 0))}
            </span>
          </span>
          <span className="flex-1" />
          <span>悬停行显示操作 · 点击进入详情</span>
        </div>
      ) : null}
    </div>
  );
}

function TraceRow({
  trace,
  maxBytes,
  onDelete,
  onReparse,
  reparsing,
}: {
  trace: Trace;
  maxBytes: number;
  onDelete: () => void;
  onReparse: () => void;
  reparsing: boolean;
}) {
  const failed = trace.status === "failed";
  // ★ 名称列退化：文件名就是 trace_key + ".zip" 时，不显示第二行。
  // 判断放渲染期而不是解析期：老数据（已入库的 sha 命名 trace）同样适用。
  const degenerate =
    trace.original_name.toLowerCase().startsWith(trace.trace_key.slice(0, 16).toLowerCase()) &&
    /^[0-9a-f]+\.zip$/i.test(trace.original_name);

  return (
    <div
      role="row"
      tabIndex={0}
      onClick={() => navigate(`/t/${trace.trace_id}`)}
      onKeyDown={(e) => {
        if (e.key === "Enter") navigate(`/t/${trace.trace_id}`);
      }}
      className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 py-2.5 pr-7 pl-3 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
    >
      {/* 悬停时行首竖条（从 A 版借的手法） */}
      <span className="absolute inset-y-0 left-0 w-[2px] bg-primary opacity-0 transition-opacity group-hover:opacity-100" />

      {/* 名称 —— 定宽，不参与弹性分配 */}
      <div style={grow(COLS.name)} className="flex min-w-0 shrink-0 flex-col gap-0.5">
        <div className="flex items-baseline gap-px whitespace-nowrap">
          <span className="mono text-[13.5px] font-medium tracking-[0.012em] text-primary">
            {degenerate ? shortKey(trace.trace_key) : trace.original_name}
          </span>
          {degenerate ? (
            <span className="mono text-[11.5px] text-faint-foreground">.zip</span>
          ) : null}
        </div>
        {!degenerate ? (
          <div className="mono truncate text-2xs text-faint-foreground">
            <span className="mr-1 font-sans">trace_key</span>
            {shortKey(trace.trace_key)}
          </div>
        ) : null}
        {failed && trace.error ? (
          <div className="truncate text-2xs text-danger">{trace.error}</div>
        ) : null}
      </div>

      {/* 状态 —— 紧跟名称，中间不留空白 */}
      <div style={grow(COLS.status)} className="min-w-0 shrink-0">
        {failed ? (
          <span className="mono inline-flex h-6 items-center gap-1.5 rounded-full border border-danger/25 bg-danger/10 px-2.5 text-[11.5px] whitespace-nowrap text-danger">
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-danger" />
            failed
          </span>
        ) : (
          <span className="mono inline-flex h-6 items-center gap-1.5 rounded-full border border-success/25 bg-success/10 px-2.5 text-[11.5px] whitespace-nowrap text-success">
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-success" />
            ready
          </span>
        )}
      </div>

      {/* 内容：三段计数合并，数字等宽右对齐形成可纵扫的列 */}
      <div
        style={grow(COLS.content)}
        className="mono flex shrink-0 items-baseline gap-1.5 text-[12.5px] whitespace-nowrap text-muted-foreground"
      >
        <span className="inline-block w-8 text-right tabular-nums text-foreground">
          {num(trace.action_count)}
        </span>
        <span className="text-2xs text-faint-foreground">操作</span>
        <span className="text-faint-foreground/50">·</span>
        <span className="inline-block w-8 text-right tabular-nums text-foreground">
          {num(trace.snapshot_count)}
        </span>
        <span className="text-2xs text-faint-foreground">快照</span>
        <span className="text-faint-foreground/50">·</span>
        <span className="inline-block w-8 text-right tabular-nums text-foreground">
          {trace.frame_count}
        </span>
        <span className="text-2xs text-faint-foreground">帧</span>
      </div>

      {/* 大小 + 体量条：log 压缩让 19.7MB 的异常样本一眼可见 */}
      <div style={grow(COLS.size)} className="flex shrink-0 items-center gap-2.5">
        <span className="mono w-[9ch] text-[12px] whitespace-nowrap text-foreground">
          {size(trace.size_bytes)}
        </span>
        <SizeBar bytes={trace.size_bytes} max={maxBytes} />
      </div>

      {/* 时间 */}
      <div
        style={grow(COLS.time)}
        className="mono shrink-0 text-[12px] whitespace-nowrap text-muted-foreground"
      >
        {localTime(trace.created_at)}
      </div>

      {/* 操作：槽位常驻（w-7 × 2），加按钮不改结构 */}
      <div style={grow(COLS.act)} className="flex shrink-0 items-center justify-end gap-0.5">
        <button
          type="button"
          title="在详情页打开"
          onClick={(e) => {
            e.stopPropagation();
            navigate(`/t/${trace.trace_id}`);
          }}
          className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-primary focus-visible:opacity-100"
        >
          <ExternalLink className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          title="用当前解析器重新解析（trace_id 不变）"
          disabled={reparsing}
          onClick={(e) => {
            e.stopPropagation();
            onReparse();
          }}
          className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-primary focus-visible:opacity-100 disabled:opacity-100"
        >
          <RotateCw className={`h-3.5 w-3.5 ${reparsing ? "animate-spin" : ""}`} />
        </button>
        <button
          type="button"
          title="删除（含原始 zip）"
          onClick={(e) => {
            e.stopPropagation();
            if (confirm(`删除 ${shortKey(trace.trace_key)}？原始 zip 也会删掉。`)) onDelete();
          }}
          className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-danger/15 hover:text-danger focus-visible:opacity-100"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}

/** 体量条。宽度按 log 压缩 —— 否则 11KB 会缩成看不见的点。 */
function SizeBar({ bytes, max }: { bytes: number | null | undefined; max: number }) {
  if (!bytes) return <span className="w-[54px] shrink-0" aria-hidden />;
  const ratio = Math.min(Math.log10(Math.max(bytes, 1)) / Math.log10(Math.max(max, 1)), 1);
  const pct = Math.max(4, Math.round(ratio * 100));
  return (
    <span
      className="relative h-[2px] w-[54px] shrink-0 overflow-hidden rounded bg-border"
      aria-hidden
    >
      <span
        className="absolute inset-y-0 left-0 rounded bg-muted-foreground/70 transition-colors group-hover:bg-primary"
        style={{ width: `${pct}%` }}
      />
    </span>
  );
}

/** 体量条的参照上界：本页最大一条。避免写死常量。 */
export { CheckCircle2 };
