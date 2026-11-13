import { useEffect, useState } from "react";
import { ExternalLink, Loader2, Sparkles, X } from "lucide-react";

import type { Element, View } from "@/lib/api/types";
import { num } from "@/lib/format";
import { useAnalyzeStep, useStepProposals } from "@/lib/api/hooks";

/**
 * 右侧抽屉：元素树 / AI 输入 JSON / AI 建议（只读）。
 *
 * 迁移决策（按你的要求「放进右侧抽屉，不占主视图」）：
 * 主视图永远留给真实页面预览，这三个是"需要时才拉出来看"的旁证。
 *
 * 为什么还留着它们：旧版只有页面预览，所以无法回答
 *   - 这步操作的目标元素在元素列表里是哪个（target 高亮）
 *   - AI 实际收到的 payload 长什么样（调 prompt 的唯一依据）
 *   - 这一步 AI 给过什么结论、复核命中几个（§12 P3-3 的只读预览）
 *
 * ★ 第三个 tab **只读**：这里不提供批准/拒绝，写入只发生在页面级
 *   「AI 提案」面板。分开是刻意的 —— Inspector 是"看这一屏"，
 *   审批是"改资产"，两个动作不该在同一个抽屉里。
 */
export type DrawerTab = "elements" | "json" | "ai";

export function Drawer({
  open,
  onClose,
  tab,
  onTab,
  view,
  json,
  traceId = 0,
  actionKey = "",
}: {
  open: boolean;
  onClose: () => void;
  tab: DrawerTab;
  onTab: (t: DrawerTab) => void;
  view: View | null;
  json: unknown;
  /** 只读 AI 建议用：按 trace_id + action_key 查这一步的提案。 */
  traceId?: number;
  actionKey?: string;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    if (open) window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="flex w-[420px] shrink-0 flex-col border-l border-border bg-panel">
      <div className="flex h-8 shrink-0 items-center gap-1 border-b border-border px-2">
        <button
          type="button"
          onClick={() => onTab("elements")}
          className={
            "rounded px-1.5 py-0.5 text-2xs transition-colors " +
            (tab === "elements" ? "bg-raised text-foreground" : "text-muted-foreground hover:text-foreground")
          }
        >
          元素
        </button>
        <button
          type="button"
          onClick={() => onTab("json")}
          className={
            "rounded px-1.5 py-0.5 text-2xs transition-colors " +
            (tab === "json" ? "bg-raised text-foreground" : "text-muted-foreground hover:text-foreground")
          }
        >
          AI 输入 JSON
        </button>
        <button
          type="button"
          onClick={() => onTab("ai")}
          className={
            "flex items-center gap-0.5 rounded px-1.5 py-0.5 text-2xs transition-colors " +
            (tab === "ai" ? "bg-raised text-foreground" : "text-muted-foreground hover:text-foreground")
          }
          title="只读预览这一步的 AI 结论；批准在页面级「AI 提案」面板"
        >
          <Sparkles className="h-3 w-3" /> AI 建议
        </button>
        <span className="flex-1" />
        <button
          type="button"
          onClick={onClose}
          className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
          title="关闭（Esc）"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      {tab === "elements" ? (
        <ElementList view={view} />
      ) : tab === "json" ? (
        <JsonView value={json} />
      ) : (
        <AiSuggestions traceId={traceId} actionKey={actionKey} />
      )}
    </div>
  );
}

/**
 * 这一步的 AI 提案（只读预览）+ 「AI 分析」触发入口。
 *
 * ★ 用 `useStepProposals(traceId, actionKey)` 拿这一步的提案（后端按
 *   trace_id + action_key 跨页聚合，见 §9.3 实现期扩展）。
 * ★ 这里**只**放触发分析，不放入口审批：批准/拒绝在页面级「AI 提案」面板。
 *   两个动作分开是刻意的 —— Inspector 是"看这一屏"，审批是"改资产"。
 * ★ `verification` 分歧显性提示：审批人要看的正是"AI 以为唯一、
 *   实际命中多个"这种不一致（§5.2）。
 */
function AiSuggestions({ traceId, actionKey }: { traceId: number; actionKey: string }) {
  const q = useStepProposals(traceId, actionKey);
  const analyze = useAnalyzeStep();
  const items = q.data?.items ?? [];
  const [note, setNote] = useState("");

  if (traceId <= 0 || !actionKey) {
    return <p className="p-3 text-xs text-faint-foreground">先选中一个 step 再看 AI 建议。</p>;
  }

  async function run() {
    setNote("");
    try {
      const out = await analyze.mutateAsync({ traceId, actionKey });
      const warn = out.warnings ?? [];
      setNote(
        warn.length
          ? `已生成提案 ${out.proposal.id}（${warn.length} 条提示：${warn[0]}）`
          : `已生成提案 ${out.proposal.id}`,
      );
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    }
  }

  const header = (
    <div className="flex shrink-0 items-center gap-1 border-b hairline px-2 py-1">
      <button
        type="button"
        disabled={analyze.isPending}
        onClick={() => void run()}
        className="flex items-center gap-0.5 rounded border border-border px-1.5 py-0.5 text-2xs text-foreground hover:bg-accent disabled:opacity-50"
        title="对这一 step 跑一次 AI 定位分析（会先花一次模型调用）"
      >
        {analyze.isPending ? (
          <Loader2 className="h-3 w-3 animate-spin" />
        ) : (
          <Sparkles className="h-3 w-3" />
        )}
        AI 分析
      </button>
      <span className="flex-1" />
      {items.length ? (
        <span className="mono text-2xs text-faint-foreground">{items.length} 条</span>
      ) : null}
    </div>
  );

  if (q.isLoading) {
    return (
      <>
        {header}
        <p className="p-3 text-xs text-faint-foreground">加载中…</p>
      </>
    );
  }
  if (q.isError) {
    return (
      <>
        {header}
        <p className="p-3 text-xs text-red-600">
          加载失败：{q.error instanceof Error ? q.error.message : String(q.error)}
        </p>
      </>
    );
  }
  if (items.length === 0) {
    return (
      <>
        {header}
        <p className="p-3 text-xs leading-relaxed text-faint-foreground">
          这一步还没有 AI 提案。点上方「AI 分析」跑一次；批准要去页面级
          「AI 提案」面板（这里只预览）。
        </p>
        {note ? <p className="px-3 pb-2 text-2xs text-muted-foreground">{note}</p> : null}
      </>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {header}
      {note ? (
        <p className="shrink-0 px-2 py-1 text-2xs text-muted-foreground">{note}</p>
      ) : null}
      <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-auto p-2">
      {items.map((it) => {
        const p = it.proposal as {
          kind?: string;
          selector?: string;
          confidence?: number;
          /** 详情里才给 why；列表 brief 没有，故可选（§9.3）。 */
          why?: string;
        };
        const v = it.verification ?? {};
        return (
          <div key={it.id} className="rounded border border-border bg-card p-2 text-2xs">
            <div className="mb-1 flex items-center gap-1">
              <span className="mono text-faint-foreground">{it.id}</span>
              <span className="flex-1" />
              <span className="rounded border border-border px-1 py-px">{it.status}</span>
            </div>
            <div className="mono truncate" title={p?.selector}>
              {p?.kind ?? "—"} · {p?.selector ?? "（无 selector）"}
            </div>
            {p?.why ? <div className="mt-1 text-muted-foreground">{String(p.why)}</div> : null}
            {v.status && v.status !== "hit" ? (
              <div className="mt-1 rounded border border-amber-500/40 bg-amber-500/10 px-1 py-0.5 text-amber-700 dark:text-amber-300">
                复核 {v.status} · 命中 {v.hits ?? 0} 个
              </div>
            ) : null}
            {it.failure_reason ? (
              <div className="mt-1 text-red-700 dark:text-red-300">{it.failure_reason}</div>
            ) : null}
            <div className="mt-1 text-faint-foreground">
              模型 {it.model || "—"} · conf{" "}
              {typeof p?.confidence === "number" ? p.confidence.toFixed(2) : "—"}
            </div>
          </div>
        );
      })}
      </div>
    </div>
  );
}

function ElementList({ view }: { view: View | null }) {
  if (!view) {
    return <p className="p-3 text-xs text-faint-foreground">该相位没有快照</p>;
  }
  if (view.elements.length === 0) {
    return (
      <div className="p-3">
        <p className="text-xs text-muted-foreground">该快照投影后没有可交互元素</p>
        <p className="mt-1 text-2xs text-faint-foreground">
          实测 240 个快照里有 72 个是这样 —— 通常是应用还没渲染完。
        </p>
      </div>
    );
  }
  return (
    <div className="scroll min-h-0 flex-1 overflow-auto">
      <div className="flex items-center gap-2 border-b hairline px-2 py-1 text-2xs text-faint-foreground">
        <span className="mono w-7">i</span>
        <span className="flex-1">selector</span>
        <span className="w-24">text</span>
      </div>
      {view.elements.map((e) => (
        <Row key={e.i} el={e} />
      ))}
    </div>
  );
}

function Row({ el }: { el: Element }) {
  const target = el.target === true;
  return (
    <div
      className={
        "flex items-start gap-2 border-b hairline px-2 py-1 text-2xs transition-colors " +
        (target ? "border-l-2 border-l-mark bg-mark/10" : "hover:bg-accent")
      }
    >
      <span className={"mono w-7 shrink-0 " + (target ? "text-mark" : "text-faint-foreground")}>
        {el.i}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1">
          <span className={"mono shrink-0 " + (target ? "text-mark" : "text-muted-foreground")}>
            {el.tag}
          </span>
          <span className={"mono truncate " + (target ? "text-foreground" : "text-primary/90")} title={el.sel}>
            {el.sel}
          </span>
        </div>
        {el.children?.length ? (
          <div className="mt-0.5 text-faint-foreground">
            <ExternalLink className="mr-0.5 inline h-2.5 w-2.5" />
            iframe · {el.children.length} elements
          </div>
        ) : null}
      </div>
      <span className="w-24 shrink-0 truncate text-faint-foreground" title={el.text}>
        {el.text}
      </span>
    </div>
  );
}

function JsonView({ value }: { value: unknown }) {
  const text = JSON.stringify(value, null, 2);
  const cjk = (text.match(/[\u4e00-\u9fff]/g) ?? []).length;
  const tokens = Math.round(cjk + (text.length - cjk) / 4);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b hairline px-2 py-1 text-2xs text-faint-foreground">
        <span className="mono">{num(text.length)} chars</span>
        <span>≈{num(tokens)} tokens</span>
        <span className="flex-1" />
        <button
          type="button"
          onClick={() => void navigator.clipboard?.writeText(text)}
          className="rounded px-1.5 py-0.5 hover:bg-accent hover:text-foreground"
        >
          复制
        </button>
      </div>
      <pre className="scroll mono min-h-0 flex-1 overflow-auto break-all whitespace-pre-wrap p-2 text-2xs leading-relaxed text-muted-foreground">
        {text}
      </pre>
    </div>
  );
}
