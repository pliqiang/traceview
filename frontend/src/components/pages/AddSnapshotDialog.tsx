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
import { readSnapshotMemory, rememberSnapshot } from "@/lib/memory";

/**
 * 选择 Snapshot 弹框 —— 交互形态照搬旧系统
 * `V2/frontend/src/components/annotate/snapshot-picker-dialog.tsx`：
 *
 * ```
 * ┌─ 选择 Snapshot · <页面或"全部页面"> ─── [搜索] ──── ┐
 * ├── 左：按 trace 折叠 ──────┬── 右：预览 + 相位页签 ──┤
 * │ ▸ trace-a · 42            │  <按高度撑满的预览台>  │
 * │ ▸ trace-b · 18            │                        │
 * │ ▾ trace-c · 9   ← 上次用的 │                        │
 * │    #12 click  btn.x       │                        │
 * ├───────────────────────────┴────────────────────────┤
 * │                              取消 │ 归档这一屏      │
 * └────────────────────────────────────────────────────┘
 * ```
 *
 * ★ 确认时传**显式 frame_id + seq**，不只传 action_key + phase。
 * 后者在后端走 `resolve_ref`，相位缺失时会**退回该帧最后一个 after**——
 * 那会静默归档成另一屏。显式 ref 没有这个歧义。
 *
 * ★ 预览台尺寸**只跟窗口走**（见下方 CHROME_H/CHROME_W）。写死 800、960 都
 * 试过：前者太小，后者在 1440 窗口里被 `96vw` 裁着用，肉眼几乎没变化。
 */

/**
 * 预览台：**宽度定死，高度按快照比例算**。
 *
 * 之前的毛病是框的比例和页面比例对不上：固定 1120×640（1.75:1）去装
 * `console.box` 的 2048×1031（2:1），必然上下各留 38px 黑边。那空白不是
 * "留白设计"，是框比页面胖的副产品 —— 所以高度不能写死，要由 vw/vh 推出来。
 *
 * 宽度 1120 是尺寸的主轴（弹框 1466）；高度封顶 MAX.h，遇到竖屏快照
 * （如 800×1200）就改成"先卡高度、再收宽度"，不会长出一根 1680px 的柱子。
 *
 * 两个不变的约束：
 * 1. 只缩不放：窗口装不下才等比收小，够大就恒等于上面的计算值。
 * 2. 尺寸只取决于"选了哪一屏"，不取决于弹框内容 —— 展开 trace 不会让它变。
 */
const MAX = { w: 1120, h: 720 };

/** 还没选中时用一个 16:9 的空框（此时没有页面比例可依）。 */
const FALLBACK_ASPECT = 9 / 16;

/** 弹框里除预览台之外占掉的宽/高（左栏 320、标题+底栏+工具条+内边距）。 */
const CHROME_W = 360;
const CHROME_H = 170;

/** 窗口尺寸。只用来判断"装不装得下"，不参与放大。 */
function useWindowBox() {
  const [box, setBox] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }));
  useEffect(() => {
    const on = () => setBox({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", on);
    return () => window.removeEventListener("resize", on);
  }, []);
  return box;
}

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
  // ★ 默认**不**过滤：一进弹框就把范围收窄到某一页，通常不是用户此刻的意图，
  //   而且看不到"这个页面为什么没有候选"。过滤是显式动作。
  const [onlyPage, setOnlyPage] = useState(false);
  const [selected, setSelected] = useState<{ traceId: number; action: SnapshotCandidate } | null>(
    null,
  );
  const [phase, setPhase] = useState("after");
  /**
   * 展开状态。★ 默认全收起：实测 19 份 trace 就是 188 行 action，全展开等于
   * 让用户先滚一遍不相干的东西。只有"上次归档用的那份"默认展开（由
   * readSnapshotMemory 恢复），其余点开才看。
   */
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

  const { data, isLoading } = useSnapshotCandidates(open);

  /**
   * 不变式：**有选中 ⇒ 它所在的那一支是展开的**。
   *
   * 否则右侧在预览一条左侧已经看不见的 action —— "选中"和"看得见"分家。
   * 正常路径由 restore / 点击保证，这条兜住以后新增的入口。
   */
  useEffect(() => {
    if (!selected) return;
    const id = selected.traceId;
    setExpanded((prev) => (prev[id] === true ? prev : { ...prev, [id]: true }));
  }, [selected]);

  /** 展开/收起一份 trace。收起正在预览的那一支时连选中一起清掉（见上面的不变式）。 */
  const toggleTrace = (traceId: number) => {
    const isOpen = expanded[traceId] === true;
    setExpanded((o) => ({ ...o, [traceId]: !isOpen }));
    if (isOpen && selected?.traceId === traceId) setSelected(null);
  };

  // 每次关闭后重置本地挑选状态，避免带着上一次的搜索/选中进来
  useEffect(() => {
    if (open) return;
    setSearch("");
    setSelected(null);
    setPhase("after");
    setExpanded({});
    setOnlyPage(false);
  }, [open]);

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

  // 搜索时把命中的 trace 展开（显式搜索 = 想看结果）。用户仍可手动收起，
  // 直到搜索词再变 —— 所以这里不硬编码 `展开 = 正在搜索`。
  const searching = search.trim().length > 0;
  useEffect(() => {
    if (!searching) return;
    setExpanded((prev) => {
      const next = { ...prev };
      let changed = false;
      for (const t of traces) {
        if (next[t.trace_id] !== true) {
          next[t.trace_id] = true;
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [searching, traces]);

  /**
   * 恢复上次归档的那一屏：展开它所在的 trace 并选中它。
   *
   * 每个"打开会话"只跑一次（`restored` ref）。放在数据到达之后，因为确定
   * "那一屏还在不在"必须先有候选清单 —— 源 trace 被删掉时就该安静地不恢复。
   */
  const restored = useRef(false);
  useEffect(() => {
    if (!open) {
      restored.current = false;
      return;
    }
    if (restored.current || !data) return;
    restored.current = true;

    const mem = readSnapshotMemory();
    if (!mem) return;
    const t = data.traces.find((x) => x.trace_id === mem.traceId);
    const a = t?.actions.find((x) => x.action_key === mem.actionKey && x.seq === mem.seq);
    if (!t || !a) return;

    setExpanded({ [mem.traceId]: true });
    setSelected({ traceId: mem.traceId, action: a });
    // 相位交给 effectivePhase 收敛：这里只表达"上次用的是哪个"，不判断合不合法
    setPhase(mem.phase);
  }, [open, data]);

  // 选中项被过滤掉（换了搜索词/勾了只显示本页）时清空。
  // ★ 不自动落到"第一条"：那会选中一个用户没点过、也看不见的行，
  //   右侧预览和左侧列表对不上，比空着更让人困惑。
  useEffect(() => {
    if (!open || !selected) return;
    const stillThere = traces.some(
      (t) =>
        t.trace_id === selected.traceId &&
        t.actions.some(
          (a) => a.action_key === selected.action.action_key && a.seq === selected.action.seq,
        ),
    );
    if (!stillThere) setSelected(null);
  }, [open, traces, selected]);

  // 切换选中项时，把相位收敛到该项真实可用的相位上。
  // ★ 用**派生值**而不是 useEffect 去改 state：恢复"上次那一屏"时也要指定
  //   相位，两条 effect 会互相覆盖（谁后跑谁赢）。派生值没有这个顺序问题。
  const phases = selected?.action.phases ?? [];
  const effectivePhase = phases.includes(phase)
    ? phase
    : phases.includes("after")
      ? "after"
      : (phases[0] ?? "after");

  // 真实视口：拿 lite 视图（同时给出元素数，比猜一个 1920 诚实）
  const previewView = useQuery({
    queryKey: ["picker-view", selected?.traceId, selected?.action.action_key, effectivePhase],
    queryFn: () =>
      api.view(selected!.traceId, {
        actionKey: selected!.action.action_key || undefined,
        frameId: selected!.action.action_key ? undefined : selected!.action.frame_id,
        seq: selected!.action.action_key ? undefined : selected!.action.seq,
        phase: effectivePhase,
        mode: "lite",
      }),
    enabled: open && Boolean(selected),
    staleTime: 60_000,
  });

  /**
   * 快照的真实视口。
   *
   * ★ 没有"初始分辨率"兜底（曾经写死 1600×900，后来 1280×720）：猜错会让
   *   预览先按一个尺寸渲染、真实数据到了再跳一下。现在 vw/vh 只来自 lite
   *   视图，而 iframe 本来就要等它成功才渲染 —— 猜的那一步直接不存在。
   */
  const vw = previewView.data?.viewport?.w ?? 0;
  const vh = previewView.data?.viewport?.h ?? 0;

  /**
   * 预览台尺寸：宽度 1120，高度 = 宽度 × 页面比例（所以上下没有黑边）。
   * 竖屏快照先卡高度 720，再退回宽度。
   */
  const aspect = vw > 0 && vh > 0 ? vh / vw : FALLBACK_ASPECT;
  let wantW = MAX.w;
  let wantH = Math.round(wantW * aspect);
  if (wantH > MAX.h) {
    wantH = MAX.h;
    wantW = Math.round(wantH / aspect);
  }

  // 只缩不放：窗口装不下时整体等比收小（防护栏，不是自适应布局）
  const win = useWindowBox();
  const fit = Math.min(
    1,
    (win.w * 0.96 - CHROME_W) / wantW,
    (win.h * 0.92 - CHROME_H) / wantH,
  );
  const stageW = Math.max(320, Math.round(wantW * fit));
  const stageH = Math.max(200, Math.round(wantH * fit));

  // 按真实视口等比缩放铺进预览台（比例一致，所以正好铺满）
  const scale = vw > 0 && vh > 0 ? Math.min(stageW / vw, stageH / vh) : 0;

  const htmlUrl =
    selected && previewView.isSuccess
      ? api.htmlUrl(selected.traceId, {
          actionKey: selected.action.action_key || undefined,
          frameId: selected.action.action_key ? undefined : selected.action.frame_id,
          seq: selected.action.action_key ? undefined : selected.action.seq,
          phase: effectivePhase,
        })
      : "";

  const canConfirm = Boolean(selected) && phases.includes(effectivePhase) && !busy;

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
              const v = {
                traceId: selected.traceId,
                frameId: a.frame_id,
                seq: a.phase_seqs[effectivePhase] ?? a.seq,
                actionKey: a.action_key,
                phase: effectivePhase,
              };
              // 记住这一屏：下次打开弹框直接展开它、选中它
              rememberSnapshot(v);
              onConfirm(v);
            }}
            className="rounded bg-primary px-2.5 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
          >
            {busy ? "归档中…" : "归档这一屏"}
          </button>
        </>
      }
    >
      {/* ★ 整行高度锁死在预览台上（stageH + 工具条 + 内边距）。左栏是内容
          撑高的，不锁就会"一展开 trace 弹框就变高、重新居中"，预览台整块跳。 */}
      <div className="flex min-h-0" style={{ height: stageH + 56 }}>
        {/* 左：候选列表。★ 固定 320px —— 右侧预览台已定宽，左栏再用百分比
            会让整个弹框随窗口变宽，那就又回到"动态放大"了。 */}
        <div className="flex w-[320px] shrink-0 flex-col border-r border-border">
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
            {!pageHint ? (
              <span className="text-faint-foreground/60">（先在左栏选一个 URL 节点）</span>
            ) : null}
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
                const isOpen = expanded[t.trace_id] === true;
                return (
                  <div key={t.trace_id} className="mb-1">
                    <button
                      type="button"
                      onClick={() => toggleTrace(t.trace_id)}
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
                                (active
                                  ? "bg-primary/10 ring-1 ring-primary/30"
                                  : "hover:bg-accent/60")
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

        {/* 右：固定尺寸预览台 */}
        <div className="flex min-h-0 shrink-0 flex-col">
          <div className="flex h-8 shrink-0 items-center gap-2 border-b border-border bg-card px-2">
            <span className="text-2xs tracking-wider text-faint-foreground uppercase">预览</span>
            {selected ? (
              <span
                className="mono min-w-0 flex-1 truncate text-2xs text-muted-foreground"
                title={selected.action.page_url}
              >
                {selected.action.page_url || "—"}
              </span>
            ) : (
              <span className="flex-1" />
            )}

            {selected && phases.length > 0 ? (
              <div className="flex shrink-0 items-center gap-0.5 rounded border border-border p-0.5">
                {phases.map((p) => (
                  <button
                    key={p}
                    type="button"
                    onClick={() => setPhase(p)}
                    className={
                      "rounded px-1.5 py-0.5 text-2xs transition-colors " +
                      (effectivePhase === p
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
                {vw}×{vh} · {previewView.data.total_elements} 元素 ·{" "}
                {Math.round(scale * 100)}%
              </span>
            ) : null}
          </div>

          {/* ★ 预览台尺寸恒定（窗口够大时恒为 STAGE）：加载中/空态/出错都在
              同一个盒子里 —— 选一条 action 不会让弹框变大小。 */}
          <div className="shrink-0 p-3">
            <div
              className="relative grid place-items-center overflow-hidden rounded-sm bg-black/25 ring-1 ring-border-strong/40"
              style={{ width: stageW, height: stageH }}
            >
              {!selected ? (
                <div className="flex flex-col items-center gap-1.5 text-center">
                  <ImageOff className="h-7 w-7 text-faint-foreground/50" />
                  <p className="text-2xs text-muted-foreground">从左栏展开一个 trace，再选一条操作</p>
                </div>
              ) : previewView.isLoading ? (
                <p className="flex items-center gap-1.5 text-2xs text-muted-foreground">
                  <Loader2 className="h-3 w-3 animate-spin" /> 渲染快照…
                </p>
              ) : previewView.error ? (
                <p className="max-w-[42ch] px-6 text-center text-2xs leading-relaxed text-danger">
                  {(previewView.error as Error).message}
                </p>
              ) : (
                <div
                  className="overflow-hidden bg-white shadow-xl"
                  style={{ width: stageW, height: stageH }}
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
              )}
            </div>
          </div>
        </div>
      </div>
    </Modal>
  );
}
