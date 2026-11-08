import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { ChevronRight } from "lucide-react";

import { Shell } from "@/components/Shell";
import { Failed, Loading } from "@/components/States";
import { useNetwork, useNetworkDetail, useTrace } from "@/lib/api/hooks";
import type { HeaderEntry, NetworkDetail, NetworkItem, NetworkSummary } from "@/lib/api/types";
import { ms, num, size } from "@/lib/format";
import { useRoute } from "@/lib/router";

/**
 * 接口请求屏 —— 这份 trace 到底调了哪些接口。
 *
 * 数据来自 `trace.network`，与 `trace.trace` 是两份独立记录：实测有 trace
 * 只有后者没有前者（`ab005b51` 一条网络都没有），也有只有 URL 没有请求头的
 * 老格式（`b4a30bc5` 的 29 条全是 svg/css/字体）。所以本屏的第一原则是
 * **缺什么就说缺什么**，不能把"没记录"显示成"没有"或"0 个接口"。
 *
 * 布局沿用 Inspector 的"左列表 / 右详情"，因为这里回答的正是同一个问题：
 * 左边是"发生过什么"，右边是"那件事的全貌"。
 */

/** 类型筛选。`api` 不是一种类型，而是 xhr + fetch 的合并口径（真正的接口）。 */
type Filter =
  | "all"
  | "api"
  | "xhr"
  | "fetch"
  | "document"
  | "script"
  | "stylesheet"
  | "image"
  | "font"
  | "other";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "api", label: "接口" },
  { value: "xhr", label: "XHR" },
  { value: "fetch", label: "Fetch" },
  { value: "document", label: "文档" },
  { value: "script", label: "JS" },
  { value: "stylesheet", label: "CSS" },
  { value: "image", label: "图片" },
  { value: "font", label: "字体" },
  { value: "other", label: "其他" },
];

export function Network({ traceId }: { traceId: number }) {
  const trace = useTrace(traceId);
  const { data, isLoading, error } = useNetwork(traceId);
  const route = useRoute();

  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [onlyErrors, setOnlyErrors] = useState(false);
  // 0 = 还没点过，跟着筛选结果的第一个走；点了之后以 seq_no 为准。
  // 初值取自深链（`#/t/5/network?seq=12`）—— 从 Inspector 的「相关请求」进来时，
  // 落点必须是刚点的那一条，而不是列表第一条。
  const seqParam = Number(route.params.get("seq") ?? 0) || 0;
  const [picked, setPicked] = useState(seqParam);

  // 只改 hash 的导航（浏览器前进/后退、页内链接）不会重挂组件，所以初值不够，
  // 还要跟住参数变化。点行本身不改 URL，因此不会把用户的选择拽回去。
  useEffect(() => {
    if (seqParam > 0) setPicked(seqParam);
  }, [seqParam]);

  const items = data?.items ?? [];
  const filtered = useMemo(
    () => items.filter((it) => matches(it, filter, onlyErrors, q)),
    [items, filter, onlyErrors, q],
  );
  const active = filtered.find((it) => it.seq_no === picked) ?? filtered[0] ?? null;

  return (
    <Shell
      traceKey={trace.data?.trace_key}
      title="接口请求"
      subtitle={
        data
          ? `${num(data.total)} 请求 · ${num(data.summary.api_count)} 接口 · ${
              data.summary.hosts.length
            } 主机`
          : undefined
      }
      actions={
        <a
          href={`#/t/${traceId}`}
          className="shrink-0 rounded px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="回到操作详情"
        >
          操作详情
        </a>
      }
    >
      {isLoading ? <Loading what="读取网络记录…" /> : null}
      {error ? <Failed error={error} /> : null}
      {data && data.total === 0 ? <NoNetwork /> : null}
      {data && data.total > 0 ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <SummaryBar summary={data.summary} />
          <div className="flex min-h-0 flex-1">
            <aside className="flex w-[640px] max-w-[60%] shrink-0 flex-col border-r border-border bg-sidebar">
              <FilterBar
                q={q}
                onQ={setQ}
                filter={filter}
                onFilter={setFilter}
                onlyErrors={onlyErrors}
                onOnlyErrors={setOnlyErrors}
                summary={data.summary}
                matched={filtered.length}
                total={data.total}
              />
              <ListHeader />
              <div className="scroll min-h-0 flex-1 overflow-auto">
                {filtered.length === 0 ? (
                  <p className="px-3 py-6 text-center text-2xs text-faint-foreground">
                    没有匹配的请求
                  </p>
                ) : (
                  filtered.map((it) => (
                    <Row
                      key={it.seq_no}
                      item={it}
                      active={it.seq_no === active?.seq_no}
                      onPick={() => setPicked(it.seq_no)}
                    />
                  ))
                )}
              </div>
            </aside>

            <div className="flex min-w-0 flex-1 flex-col bg-preview">
              {active ? (
                <DetailPane key={active.seq_no} traceId={traceId} item={active} />
              ) : (
                <div className="flex flex-1 items-center justify-center">
                  <p className="text-xs text-faint-foreground">选择左侧请求查看详情</p>
                </div>
              )}
            </div>
          </div>
        </div>
      ) : null}
    </Shell>
  );
}

/**
 * 本地筛选，判据与后端 `services._keep` **必须一致**。
 *
 * 前端拿全量后在本地过滤（394 条，敲一次键就是一次 filter，肉眼看不出延迟），
 * 后端同一套参数是给 MCP 用的。两处若判据不同，同一个 q 在界面和 AI 那边
 * 会给出不同条数 —— 那种不一致比没有筛选更糟。
 */
function matches(item: NetworkItem, filter: Filter, onlyErrors: boolean, q: string): boolean {
  if (onlyErrors && item.status < 400 && !item.failure) return false;
  if (filter === "api" && !item.is_api) return false;
  if (filter !== "all" && filter !== "api" && item.resource_type !== filter) return false;
  if (!q) return true;
  const hay = `${item.method} ${item.url} ${item.route} ${item.resource_type}`.toLowerCase();
  return hay.includes(q.toLowerCase());
}

/** 一条请求都没有时的说明。★ 区分"这份 trace 没记网络"与"网络是空的"。 */
function NoNetwork() {
  return (
    <div className="flex flex-1 items-center justify-center p-8">
      <div className="max-w-md space-y-2 text-center">
        <p className="text-sm font-medium text-foreground">这份 trace 没有网络记录</p>
        <p className="text-xs leading-relaxed text-faint-foreground">
          zip 里没有 <code className="mono">trace.network</code>，或者里面一条
          <code className="mono"> resource-snapshot </code>都没有 —— 录制时没产生请求，
          或者导出时把网络部分裁掉了。
        </p>
        <p className="text-2xs text-faint-foreground">
          这不是坏请求：操作列表、快照、截图在其余部分照常可看。
        </p>
      </div>
    </div>
  );
}

/** 顶部一行指标。只放能一眼判读的四个数，明细留给页面下方。 */
function SummaryBar({ summary }: { summary: NetworkSummary }) {
  const stats: { label: string; value: string; hint: string; tone?: string }[] = [
    { label: "请求", value: num(summary.total), hint: "trace.network 里的全部条目" },
    { label: "接口", value: num(summary.api_count), hint: "xhr + fetch（真正的接口调用）" },
    {
      label: "错误",
      value: `${num(summary.error_count)}`,
      hint: `4xx/5xx 或网络失败，占比 ${(summary.error_rate * 100).toFixed(1)}%`,
      tone: summary.error_count > 0 ? "text-danger" : undefined,
    },
    { label: "P95", value: ms(summary.p95_ms), hint: "耗时分位（单个请求）" },
    { label: "总大小", value: fmtSize(summary.total_size), hint: "响应体字节合计" },
    { label: "主机", value: num(summary.hosts.length), hint: summary.hosts.join(", ") },
  ];

  return (
    <div className="flex h-9 shrink-0 items-center gap-4 overflow-hidden border-b border-border bg-card px-3">
      {stats.map((s) => (
        <div key={s.label} className="flex shrink-0 items-baseline gap-1.5" title={s.hint}>
          <span className="text-2xs text-faint-foreground">{s.label}</span>
          <span className={`mono text-xs font-medium ${s.tone ?? "text-foreground"}`}>{s.value}</span>
        </div>
      ))}
    </div>
  );
}

function FilterBar({
  q,
  onQ,
  filter,
  onFilter,
  onlyErrors,
  onOnlyErrors,
  summary,
  matched,
  total,
}: {
  q: string;
  onQ: (v: string) => void;
  filter: Filter;
  onFilter: (v: Filter) => void;
  onlyErrors: boolean;
  onOnlyErrors: (v: boolean) => void;
  summary: NetworkSummary;
  matched: number;
  total: number;
}) {
  const countOf = (f: Filter): number => {
    if (f === "all") return summary.total;
    if (f === "api") return summary.api_count;
    return summary.by_type[f] ?? 0;
  };

  return (
    <div className="shrink-0 space-y-1.5 border-b border-border px-2 py-2">
      <div className="flex items-center gap-1.5">
        <input
          value={q}
          onChange={(e) => onQ(e.target.value)}
          placeholder="过滤 URL / 路由 / 方法 / 类型…"
          className="mono h-6 min-w-0 flex-1 rounded border border-input bg-transparent px-2 text-2xs placeholder:text-faint-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
        />
        <button
          type="button"
          onClick={() => onOnlyErrors(!onlyErrors)}
          disabled={summary.error_count === 0}
          title={
            summary.error_count === 0
              ? "这份 trace 没有 4xx/5xx 请求"
              : `只看 4xx/5xx / 网络失败（${summary.error_count} 条）`
          }
          className={
            "shrink-0 rounded border px-1.5 py-0.5 text-2xs transition-colors disabled:opacity-30 " +
            (onlyErrors
              ? "border-danger/40 bg-danger/15 text-danger"
              : "border-border text-muted-foreground hover:bg-accent hover:text-foreground")
          }
        >
          只看错误
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-0.5">
        {FILTERS.map((f) => {
          const n = countOf(f.value);
          const on = filter === f.value;
          return (
            <button
              key={f.value}
              type="button"
              onClick={() => onFilter(f.value)}
              disabled={n === 0 && f.value !== "all"}
              title={n === 0 ? `没有 ${f.label} 类型的请求` : undefined}
              className={
                "rounded px-1.5 py-0.5 text-2xs transition-colors disabled:opacity-25 " +
                (on
                  ? "bg-primary/20 text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground")
              }
            >
              {f.label}
              <span className="mono ml-1 text-2xs opacity-60">{n}</span>
            </button>
          );
        })}
        <span className="flex-1" />
        <span className="mono shrink-0 pr-1 text-2xs text-faint-foreground">
          {matched === total ? num(total) : `${num(matched)}/${num(total)}`}
        </span>
      </div>
    </div>
  );
}

const ROW_GRID = "grid-cols-[30px_40px_minmax(0,1fr)_46px_56px]";

function ListHeader() {
  return (
    <div
      className={`grid ${ROW_GRID} shrink-0 items-center gap-x-2 border-b border-border bg-muted/40 px-2 py-1 text-2xs text-faint-foreground`}
    >
      <span>#</span>
      <span>方法</span>
      <span>URL</span>
      <span className="text-right">状态</span>
      <span className="text-right">耗时</span>
    </div>
  );
}

function Row({
  item,
  active,
  onPick,
}: {
  item: NetworkItem;
  active: boolean;
  onPick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onPick}
      title={item.url}
      className={
        "grid w-full " +
        ROW_GRID +
        " items-center gap-x-2 border-b border-border/60 px-2 py-1 text-left transition-colors hover:bg-accent " +
        (active ? "border-l-2 border-l-primary bg-primary/10" : "")
      }
    >
      <span className="mono text-2xs text-faint-foreground">{item.seq_no}</span>
      <span className="mono truncate text-2xs text-foreground">{item.method}</span>
      <span className="min-w-0">
        <span className="mono block truncate text-2xs text-foreground">
          {/* 优先显示路径：同一个 host 下 394 条 URL 的前缀完全一样，显示全串等于没显示 */}
          {item.route}
        </span>
        <span className="mono block truncate text-2xs text-faint-foreground">
          {item.host} · {item.resource_type}
          {item.rel_ms !== null ? ` · +${Math.round(item.rel_ms)}ms` : ""}
          {item.size > 0 ? ` · ${fmtSize(item.size)}` : ""}
        </span>
      </span>
      <span className={`mono text-right text-2xs ${statusTone(item.status)}`}>
        {item.status || "—"}
      </span>
      <span className="mono text-right text-2xs text-muted-foreground">
        {item.duration_ms === null ? "—" : ms(item.duration_ms)}
      </span>
    </button>
  );
}

// ---------------------------------------------------------------------------
// 详情
// ---------------------------------------------------------------------------

type DetailTab = "request-headers" | "request-body" | "response-headers" | "response-body";

function DetailPane({ traceId, item }: { traceId: number; item: NetworkItem }) {
  const { data, isLoading, error } = useNetworkDetail(traceId, item.seq_no);
  const [tab, setTab] = useState<DetailTab>("request-headers");

  const tabs: { value: DetailTab; label: string; count?: number }[] = [
    { value: "request-headers", label: "请求头", count: data?.request_headers.length },
    {
      value: "request-body",
      label: "请求参数",
      count: data ? data.query.length + (data.request_body ? 1 : 0) : undefined,
    },
    { value: "response-headers", label: "响应头", count: data?.response_headers.length },
    { value: "response-body", label: "响应体" },
  ];

  return (
    <>
      <div className="shrink-0 border-b border-border bg-card px-3 py-1.5">
        <div className="flex h-6 items-center gap-2">
          <span className="mono shrink-0 text-2xs text-faint-foreground">#{item.seq_no}</span>
          <span className="mono shrink-0 rounded bg-primary/15 px-1 text-2xs text-primary">
            {item.method}
          </span>
          <span className={`mono shrink-0 text-2xs ${statusTone(item.status)}`}>
            {item.status || "—"} {item.status_text}
          </span>
          <span className="mono shrink-0 text-2xs text-faint-foreground">{item.resource_type}</span>
          <span className="flex-1" />
          <span className="mono shrink-0 text-2xs text-faint-foreground">
            {item.duration_ms === null ? "—" : ms(item.duration_ms)}
          </span>
          <span className="mono w-16 shrink-0 text-right text-2xs text-faint-foreground">
            {fmtSize(item.size)}
          </span>
        </div>
        <div className="mono mt-0.5 text-xs leading-4 break-all text-foreground/90">{item.url}</div>
        <div className="mono flex flex-wrap items-center gap-x-3 text-2xs text-faint-foreground">
          <span>{item.host}</span>
          {item.rel_ms !== null ? <span>+{Math.round(item.rel_ms)}ms</span> : null}
          {item.mime ? <span>{item.mime}</span> : null}
          {data?.http_version ? <span>{data.http_version}</span> : null}
          {data?.server_ip ? <span>{data.server_ip}</span> : null}
          {item.failure ? <span className="text-danger">{item.failure}</span> : null}
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-0.5 border-b border-border px-2 py-1">
        {tabs.map((t) => (
          <button
            key={t.value}
            type="button"
            onClick={() => setTab(t.value)}
            className={
              "rounded px-1.5 py-0.5 text-2xs transition-colors " +
              (tab === t.value
                ? "bg-primary/20 text-primary"
                : "text-muted-foreground hover:bg-accent hover:text-foreground")
            }
          >
            {t.label}
            {t.count ? <span className="mono ml-1 opacity-60">{t.count}</span> : null}
          </button>
        ))}
        {data?.response_body_truncated ? (
          <span
            className="ml-auto shrink-0 rounded border border-warning/40 px-1 text-2xs text-warning"
            title={`后端只读了前 ${fmtSize(data.response_body_bytes)}，正文更长`}
          >
            已截断
          </span>
        ) : null}
      </div>

      <div className="scroll min-h-0 flex-1 overflow-auto p-2">
        {isLoading ? <Loading what="读取请求详情…" /> : null}
        {error ? <Failed error={error} /> : null}
        {data && tab === "request-headers" ? (
          <HeaderTable
            rows={data.request_headers}
            empty="这份 trace 没记录请求头（老格式只存了 URL 和状态）"
          />
        ) : null}
        {data && tab === "response-headers" ? (
          <HeaderTable rows={data.response_headers} empty="这份 trace 没记录响应头" />
        ) : null}
        {data && tab === "request-body" ? <RequestBody detail={data} /> : null}
        {data && tab === "response-body" ? <ResponseBody detail={data} /> : null}
      </div>
    </>
  );
}

function HeaderTable({ rows, empty }: { rows: HeaderEntry[]; empty: string }) {
  if (rows.length === 0) return <p className="px-1 py-2 text-2xs text-faint-foreground">{empty}</p>;
  return (
    <div className="overflow-hidden rounded border border-border">
      <table className="w-full text-2xs">
        <tbody>
          {rows.map((h) => (
            <tr key={`${h.name}:${h.value}`} className="border-b border-border/60 last:border-0">
              <td className="mono w-44 shrink-0 border-r border-border/60 px-2 py-1 align-top text-primary">
                {h.name}
              </td>
              <td className="mono px-2 py-1 break-all">{h.value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RequestBody({ detail }: { detail: NetworkDetail }) {
  const hasQuery = detail.query.length > 0;
  if (!hasQuery && !detail.request_body) {
    return (
      <p className="px-1 py-2 text-2xs text-faint-foreground">
        {detail.method === "GET"
          ? "GET 请求没有请求体，也没有记录 query 参数"
          : "这份 trace 没记录请求体（实测 17 个 POST 里只有 3 个带 body）"}
      </p>
    );
  }
  return (
    <div className="space-y-2">
      {hasQuery ? (
        <section>
          <SubTitle>Query</SubTitle>
          <HeaderTable rows={detail.query} empty="" />
        </section>
      ) : null}
      {detail.request_body ? (
        <section>
          <SubTitle>Body</SubTitle>
          <CodeBlock text={detail.request_body} />
        </section>
      ) : null}
    </div>
  );
}

function ResponseBody({ detail }: { detail: NetworkDetail }) {
  if (!detail.has_body) {
    return (
      <p className="px-1 py-2 text-2xs text-faint-foreground">
        这份 trace 没记录响应体（重定向或空响应；trace 里连 sha1 都没有）
      </p>
    );
  }
  if (detail.response_body_encoding === "binary") {
    return (
      <p className="px-1 py-2 text-2xs text-faint-foreground">
        二进制正文（{fmtSize(detail.response_body_bytes)}），不当作文本展示 ——
        字体、图片、打包资源都属于这类。
      </p>
    );
  }
  if (!detail.response_body) {
    return (
      <p className="px-1 py-2 text-2xs text-faint-foreground">
        正文资源在 zip 里缺失或为空（记录里有 sha1，但读不到字节）。
      </p>
    );
  }
  return (
    <div className="space-y-1">
      <div className="mono flex items-center gap-2 px-1 text-2xs text-faint-foreground">
        <span>{fmtSize(detail.response_body_bytes)}</span>
        {detail.mime ? <span>{detail.mime}</span> : null}
        {detail.response_body_truncated ? <span className="text-warning">已截断</span> : null}
      </div>
      <CodeBlock text={detail.response_body} />
    </div>
  );
}

function SubTitle({ children }: { children: ReactNode }) {
  return (
    <div className="mb-1 flex items-center gap-1 px-1 text-2xs text-faint-foreground">
      <ChevronRight className="h-3 w-3" />
      {children}
    </div>
  );
}

/** 正文块。能解析成 JSON 就缩进展示，解析不了原样给（不能丢信息）。 */
function CodeBlock({ text }: { text: string }) {
  return (
    <pre className="mono max-h-[60vh] overflow-auto rounded border border-border bg-card/60 p-2 text-2xs leading-4 break-all whitespace-pre-wrap">
      {pretty(text)}
    </pre>
  );
}

function pretty(text: string): string {
  // 200KB 的正文做 JSON.parse + stringify 要几十毫秒，而这个屏是"点一行就换"，
  // 卡顿比缩进重要 —— 大正文原样展示。
  if (text.length > 120_000) return text;
  const head = text.trimStart()[0];
  if (head !== "{" && head !== "[") return text;
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

function statusTone(status: number): string {
  if (status === 0) return "text-faint-foreground";
  if (status >= 500) return "text-danger";
  if (status >= 400) return "text-warning";
  if (status >= 300) return "text-faint-foreground";
  return "text-success";
}

/** 字节数格式化。`<= 0` 一律显示 `—`：trace 里 `size=-1` 表示"重定向无正文"。 */
function fmtSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || bytes <= 0) return "—";
  return size(bytes);
}
