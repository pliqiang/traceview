import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  ImageOff,
  Loader2,
  Search,
  X,
} from "lucide-react";
import { useQuery } from "@tanstack/react-query";

import { Modal } from "@/components/ui/modal";
import { api } from "@/lib/api/client";
import { useSnapshotCandidates } from "@/lib/api/hooks";
import type { SnapshotCandidate, SnapshotCandidateTrace } from "@/lib/api/types";
import { shortKey } from "@/lib/format";

/**
 * 选择 Snapshot 弹框 —— 交互形态照搬旧系统
 * `V2/frontend/src/components/annotate/snapshot-picker-dialog.tsx`：
 *
 * ```
 * ┌─ 选择 Snapshot · <页面或"全部页面"> ─── [搜索] ──── ┐
 * ├── 左：按 trace 折叠 ──────┬── 右：预览 + 相位页签 ──┤
 * │ ▾ trace-a · 42            │  <iframe 缩放居中>     │
 * │    #12 click  btn.x       │                        │
 * │    #15 fill   #input      │                        │
 * │ ▸ trace-b · 18            │                        │
 * ├───────────────────────────┴────────────────────────┤
 * │                              取消 │ 归档这一屏      │
 * └────────────────────────────────────────────────────┘
 * ```
 *
 * ★ 确认时传**显式 frame_id + seq**，不只传 action_key + phase。
 * 后者在后端走 `resolve_ref`，相位缺失时会**退回该帧最后一个 after**——
 * 那会静默归档成另一屏。显式 ref 没有这个歧义。
 */

/** 预览用的画布尺寸上限；真实视口由 lite 视图给出后按比例缩放。 */
const FALLBACK_VP = { w: 1600, h: 900 };

export function AddSnapshotDialog({
  open,
  onClose,
  onConfirm,
  pageHint,
  busy,
}: {
  open: boolean;
  onClose: () => void;
  /** 确认归档。调用方负责发请求。 */
  onConfirm: (v: {
    traceId: number;
    frameId: string;
    seq: number;
    actionKey: string;
    phase: string;
  }) => void;
  /** 已选中的树节点（host + 路径），用于"只显示这个页面"的提示与过滤。 */
  pageHint?: { host: string; pathPattern: string } | null;
  busy?: boolean;
}) {
  const [search, setSearch] = useState("");
  const [onlyPage, setOnlyPage] = useState(Boolean(pageHint));
  const [selected, setSelected] = useState<{ traceId: number; action: SnapshotCandidate } | null>(
    null,
  );
  const [phase, setPhase] = useState("after");
  const [collapsed, setCollapsed] = useState<Record<number, boolean>>({});

  const { data, isLoading } = useSnapshotCandidates(open);

  // 每次打开重置，避免带着上一次的搜索/选中进来
  useEffect(() => {
    if (open) return;
    setSearch("");
    setSelected(null);
    setPhase("after");
    setCollapsed({});
    setOnlyPage(Boolean(pageHint));
  }, [open, pageHint]);

  const traces: SnapshotCandidateTrace[] = useMemo(() => {
    const q = search.trim().toLowerCase();
    const out: SnapshotCandidateTrace[] = [];
    for (const t of data?.traces ?? []) {
      const actions = t.actions.filter((a) => {
        if (onlyPage && pageHint) {
          if (a.host !== pageHint.host || a.path_pattern !== pageHint.pathPattern) return false;
        }
        if (!q) return true;
        return (
          (t.original_name || "").toLowerCase().includes(q) ||
          t.trace_key.toLowerCase().includes(q) ||
          (a.method || "").toLowerCase().includes(q) ||
          (a.selector || "").toLowerCase().includes(q) ||
          (a.page_url || "").toLowerCase().includes(q) ||
          String(a.seq_no ?? "").includes(q)
        );
      });
      if (actions.length) out.push({ ...t, actions, action_count: actions.length });
    }
    return out;
  }, [data, search, onlyPage, pageHint]);

  const flat = useMemo(() => traces.flatMap((t) => t.actions.map((a) => ({ t, a }))), [traces]);

  // 选中项被搜索过滤掉时，落到第一条，避免"右侧预览和左侧列表对不上"
  useEffect(() => {
    if (!open) return;
    if (!flat.length) {
      setSelected(null);
      return;
    }
    setSelected((prev) => {
      if (prev && flat.some((x) => x.a === prev.action && x.t.trace_id === prev.traceId)) return prev;
      const first = flat[0]!;
      return { traceId: first.t.trace_id, action: first.a };
    });
  }, [open, flat]);

  // 切换选中项时，把相位收敛到该项真实可用的相位上
  useEffect(() => {
    if (!selected) return;
    const phases = selected.action.phases;
    setPhase((prev) => (phases.includes(prev) ? prev : phases.includes("after") ? "after" : (phases[0] ?? "after")));
  }, [selected]);

  const back = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = back.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setBox({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, [open]);

  // 真实视口：拿 lite 视图（同时给出元素数，比猜一个 1920 诚实）
  const previewView = useQuery({
    queryKey: ["picker-view", selected?.traceId, selected?.action.action_key, phase],
    queryFn: () =>
      api.view(selected!.traceId, {
        actionKey: selected!.action.action_key || undefined,
        frameId: selected!.action.action_key ? undefined : selected!.action.frame_id,
        seq: selected!.action.action_key ? undefined : selected!.action.seq,
        phase,
        mode: "lite",
      }),
    enabled: open && Boolean(selected),
    staleTime: 60_000,
  });

  const vw = previewView.data?.viewport?.w || FALLBACK_VP.w;
  const vh = previewView.data?.viewport?.h || FALLBACK_VP.h;
  const scale = box.w > 0 && box.h > 0 ? Math.min(box.w / vw, box.h / vh, 1) : 0.5;

  const htmlUrl =
    selected && previewView.isSuccess
      ? api.htmlUrl(selected.traceId, {
          actionKey: selected.action.action_key || undefined,
          frameId: selected.action.action_key ? undefined : selected.action.frame_id,
          seq: selected.action.action_key ? undefined : selected.action.seq,
          phase,
        })
      : "";

  const canConfirm = Boolean(selected) && selected!.action.phases.includes(phase) && !busy;

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={
        <div className="flex min-w-0 items-baseline gap-2">
          <span className="shrink-0 text-sm font-semibold">选择 Snapshot</span>
          <span className="mono min-w-0 flex-1 truncate text-2xs text-faint-foreground">
            {pageHint ? `${pageHint.host}${pageHint.pathPattern}` : "全部页面"}
          </span>
        </div>
      }
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-border px-2.5 py-1 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            取消
          </button>
          <button
            type="button"
            disabled={!canConfirm}
            onClick={() => {
              if (!selected) return;
              const a = selected.action;
              onConfirm({
                traceId: selected.traceId,
                frameId: a.frame_id,
                seq: a.phase_seqs[phase] ?? a.seq,
                actionKey: a.action_key,
                phase,
              });
            }}
            className="rounded bg-primary px-2.5 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
          >
            {busy ? "归档中…" : "归档这一屏"}
          </button>
        </>
      }
    >
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(280px,32%)_minmax(0,1fr)] overflow-hidden">
        {/* 左：候选列表 */}
        <div className="flex min-h-0 flex-col border-r border-border">
          <div className="relative shrink-0 border-b hairline px-2 py-1.5">
            <Search className="pointer-events-none absolute top-1/2 left-3 h-3 w-3 -translate-y-1/2 text-faint-foreground" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索 trace / 操作 / selector"
              className="h-7 w-full rounded border border-input bg-transparent pr-7 pl-7 text-2xs text-foreground placeholder:text-faint-foreground focus-visible:border-primary"
            />
            {search ? (
              <button
                type="button"
                onClick={() => setSearch("")}
                className="absolute top-1/2 right-2 -translate-y-1/2 rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
                aria-label="清除搜索"
              >
                <X className="h-3 w-3" />
              </button>
            ) : null}
          </div>

          <label className="flex shrink-0 cursor-pointer items-center gap-1 border-b hairline px-2 py-1 text-2xs text-faint-foreground">
            <input
              type="checkbox"
              checked={onlyPage}
              onChange={(e) => setOnlyPage(e.target.checked)}
              className="accent-[var(--primary)]"
              disabled={!pageHint}
            />
            只显示当前页面
            {!pageHint ? <span className="text-faint-foreground/60">（先在左栏选一个 URL 节点）</span> : null}
          </label>

          <div className="scroll min-h-0 flex-1 overflow-auto p-1">
            {isLoading ? (
              <p className="flex items-center gap-1.5 px-2 py-6 text-2xs text-muted-foreground">
                <Loader2 className="h-3 w-3 animate-spin" /> 加载候选…
              </p>
            ) : traces.length === 0 ? (
              <p className="px-2 py-6 text-center text-2xs leading-relaxed text-muted-foreground">
                {search.trim() || onlyPage
                  ? "没有匹配的结果。换个关键词，或取消「只显示当前页面」。"
                  : "还没有可归档的 trace。"}
              </p>
            ) : (
              traces.map((t) => {
                const isOpen = collapsed[t.trace_id] !== true;
                return (
                  <div key={t.trace_id} className="mb-1">
                    <button
                      type="button"
                      onClick={() =>
                        setCollapsed((o) => ({ ...o, [t.trace_id]: isOpen }))
                      }
                      className="flex w-full items-center gap-1 rounded px-1.5 py-1 text-left hover:bg-accent/60"
                    >
                      {isOpen ? (
                        <ChevronDown className="h-3 w-3 shrink-0" />
                      ) : (
                        <ChevronRight className="h-3 w-3 shrink-0" />
                      )}
                      <span className="min-w-0 flex-1 truncate text-2xs font-medium text-foreground">
                        {t.original_name || shortKey(t.trace_key)}
                      </span>
                      <span className="mono shrink-0 text-2xs text-faint-foreground">
                        {t.action_count}
                      </span>
                    </button>

                    {isOpen
                      ? t.actions.map((a) => {
                          const active =
                            selected?.traceId === t.trace_id &&
                            selected.action.action_key === a.action_key &&
                            selected.action.seq === a.seq;
                          return (
                            <button
                              key={`${a.frame_id}#${a.seq}#${a.action_key}`}
                              type="button"
                              onClick={() => setSelected({ traceId: t.trace_id, action: a })}
                              title={a.selector || a.page_url}
                              className={
                                "flex w-full items-start gap-1.5 rounded px-1.5 py-1 pl-4 text-left transition-colors " +
                                (active ? "bg-primary/10 ring-1 ring-primary/30" : "hover:bg-accent/60")
                              }
                            >
                              <span className="mono w-6 shrink-0 text-2xs text-faint-foreground">
                                {a.seq_no ?? "—"}
                              </span>
                              <span className="min-w-0 flex-1">
                                <span
                                  className={
                                    "block truncate text-2xs " +
                                    (a.error ? "text-danger" : "text-foreground")
                                  }
                                >
                                  {a.method || "snapshot"}
                                </span>
                                <span className="mono block truncate text-2xs text-faint-foreground">
                                  {a.selector || a.page_url || "—"}
                                </span>
                              </span>
                            </button>
                          );
                        })
                      : null}
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* 右：预览 */}
        <div className="flex min-h-0 flex-col">
          <div className="flex h-8 shrink-0 items-center gap-2 border-b border-border bg-card px-2">
            <span className="text-2xs tracking-wider text-faint-foreground uppercase">预览</span>
            {selected ? (
              <span className="mono min-w-0 flex-1 truncate text-2xs text-muted-foreground">
                {selected.action.page_url || "—"}
              </span>
            ) : (
              <span className="flex-1" />
            )}

            {selected && selected.action.phases.length > 0 ? (
              <div className="flex shrink-0 items-center gap-0.5 rounded border border-border p-0.5">
                {selected.action.phases.map((p) => (
                  <button
                    key={p}
                    type="button"
                    onClick={() => setPhase(p)}
                    className={
                      "rounded px-1.5 py-0.5 text-2xs transition-colors " +
                      (phase === p
                        ? "bg-primary/20 text-primary"
                        : "text-muted-foreground hover:text-foreground")
                    }
                  >
                    {p}
                  </button>
                ))}
              </div>
            ) : null}

            {previewView.data ? (
              <span className="mono shrink-0 text-2xs text-faint-foreground">
                {vw}×{vh} · {previewView.data.total_elements} 元素
              </span>
            ) : null}
          </div>

          <div ref={back} className="relative min-h-0 flex-1 overflow-hidden bg-preview p-3">
            {!selected ? (
              <div className="grid h-full place-items-center">
                <div className="flex flex-col items-center gap-1.5 text-center">
                  <ImageOff className="h-7 w-7 text-faint-foreground/50" />
                  <p className="text-2xs text-muted-foreground">从左栏选择一个操作以预览</p>
                </div>
              </div>
            ) : previewView.isLoading ? (
              <div className="grid h-full place-items-center">
                <p className="flex items-center gap-1.5 text-2xs text-muted-foreground">
                  <Loader2 className="h-3 w-3 animate-spin" /> 渲染快照…
                </p>
              </div>
            ) : previewView.error ? (
              <div className="grid h-full place-items-center px-6 text-center">
                <p className="text-2xs text-danger">
                  {(previewView.error as Error).message}
                </p>
              </div>
            ) : (
              <div className="grid h-full place-items-center">
                <div
                  className="overflow-hidden rounded-sm bg-white shadow-xl ring-1 ring-border-strong/40"
                  style={{ width: vw * scale, height: vh * scale }}
                >
                  <iframe
                    key={htmlUrl}
                    src={htmlUrl}
                    title="快照预览"
                    sandbox="allow-same-origin allow-scripts"
                    style={{
                      width: vw,
                      height: vh,
                      border: 0,
                      background: "#fff",
                      display: "block",
                      transform: `scale(${scale})`,
                      transformOrigin: "top left",
                    }}
                  />
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </Modal>
  );
}
