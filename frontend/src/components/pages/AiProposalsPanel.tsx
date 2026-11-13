import { useState } from "react";
import { AlertCircle, Check, Loader2, Sparkles, X } from "lucide-react";

import type { ProposalItem, ProposalStatus, ProposalBrief } from "@/lib/api/types";
import { PanelShell, panelRowClass } from "@/components/ui/panel";
import { useApproveProposal, useProposals, useRejectProposal } from "@/lib/api/hooks";

/**
 * 页面级「AI 提案」面板（§12 P3-1）。
 *
 * ★ **不塞进 `LocatorDetailPanel`**：那个已 1600+ 行、承担模板诊断，
 *   再塞一个审批状态机会变成第二个巨石（§15 明确不做）。这里是一个
 *   独立模块，只认 pageKey，套 `PanelShell` 就能放进抽屉 / 浮动面板。
 *
 * ★ 只读与写入分开：列表来自 `useProposals`（brief），批准/拒绝是两个
 *   mutation。面板自己**不解析 proposal 的完整形状** —— 列表接口按 §9.3
 *   只给 brief，需要 why / members[] 时另调 `api.aiProposal`。
 *
 * ★ `apply_failed` 的原因**必须可见**（§10.3 / §12 P3-1 验收）：
 *   失败是业务结果、HTTP 仍是 200，前端不显示就等于静默丢掉最该排查的
 *   那一刻。同理 `verification.status != "hit"` 要显性提示 —— 审批人要
 *   看的正是「AI 以为唯一、实际命中 3 个」这种分歧（§5.2）。
 */
const STATUS_LABEL: Record<ProposalStatus, string> = {
  proposed: "待审批",
  approved: "合并中",
  applied: "已应用",
  rejected: "已拒绝",
  expired: "已过期",
  apply_failed: "应用失败",
};

const STATUS_CLASS: Record<ProposalStatus, string> = {
  proposed: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  approved: "border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300",
  applied: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  rejected: "border-border bg-muted text-faint-foreground",
  expired: "border-border bg-muted text-faint-foreground",
  apply_failed: "border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300",
};

function StatusBadge({ status }: { status: ProposalStatus }) {
  return (
    <span
      className={
        "rounded border px-1 py-px text-2xs leading-none " +
        (STATUS_CLASS[status] ?? STATUS_CLASS.proposed)
      }
    >
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

/** brief 里的 selector / kind / confidence / members_count（§9.3）。 */
function briefOf(item: ProposalItem): ProposalBrief {
  const p = item.proposal as ProposalBrief;
  return {
    kind: p?.kind ?? "none",
    selector: typeof p?.selector === "string" ? p.selector : "",
    confidence: typeof p?.confidence === "number" ? p.confidence : 0,
    members_count: typeof p?.members_count === "number" ? p.members_count : 0,
  };
}

export function AiProposalsPanel({
  pageKey,
  onClose,
}: {
  pageKey: string;
  onClose?: () => void;
}) {
  const [status, setStatus] = useState("");
  const q = useProposals(pageKey, status);
  const approve = useApproveProposal();
  const reject = useRejectProposal();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [errorText, setErrorText] = useState("");

  const items = q.data?.items ?? [];
  const busy = approve.isPending || reject.isPending;

  async function decide(id: string, kind: "approve" | "reject") {
    setBusyId(id);
    setErrorText("");
    try {
      if (kind === "approve") await approve.mutateAsync({ pageKey, id });
      else await reject.mutateAsync({ pageKey, id });
    } catch (e) {
      setErrorText(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <PanelShell
      title={
        <span className="flex items-center gap-1">
          <Sparkles className="h-3 w-3" /> AI 提案
        </span>
      }
      count={q.data?.total ?? "…"}
      actions={
        <>
          <select
            className="h-5 rounded border border-border bg-background px-1 text-2xs text-foreground"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            aria-label="按状态筛选提案"
          >
            <option value="">全部</option>
            <option value="proposed">待审批</option>
            <option value="approved">合并中</option>
            <option value="applied">已应用</option>
            <option value="apply_failed">应用失败</option>
            <option value="rejected">已拒绝</option>
            <option value="expired">已过期</option>
          </select>
          {onClose ? (
            <button
              type="button"
              className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
              onClick={onClose}
              aria-label="关闭 AI 提案面板"
            >
              <X className="h-3 w-3" />
            </button>
          ) : null}
        </>
      }
    >
      {q.isLoading ? (
        <div className="flex items-center gap-2 p-3 text-2xs text-faint-foreground">
          <Loader2 className="h-3 w-3 animate-spin" /> 加载中…
        </div>
      ) : null}

      {q.isError ? (
        <div className="p-3 text-2xs text-red-600">
          加载失败：{q.error instanceof Error ? q.error.message : String(q.error)}
        </div>
      ) : null}

      {!q.isLoading && !q.isError && items.length === 0 ? (
        <div className="p-3 text-2xs leading-relaxed text-faint-foreground">
          这一页还没有 AI 提案。对某个 step 的分析入口在「操作详情」右侧抽屉的
          「AI 建议」页签里（那里有「AI 分析」按钮）；结论生成后会出现在这里等人审批。
        </div>
      ) : null}

      {errorText ? (
        <div className="mx-1.5 mb-1 flex items-start gap-1 rounded border border-red-500/40 bg-red-500/10 p-1.5 text-2xs text-red-700 dark:text-red-300">
          <AlertCircle className="mt-px h-3 w-3 shrink-0" />
          <span>{errorText}</span>
        </div>
      ) : null}

      <div className="flex flex-col gap-1 p-1.5">
        {items.map((item) => {
          const b = briefOf(item);
          const v = item.verification ?? {};
          /* ★ 按钮必须按状态给，不能只分"能批/不能批"：
             - proposed      → 批准 / 拒绝
             - apply_failed  → 只能「重试合并」（状态机只允许 → approved，
                               点拒绝必 422）
             - approved      → 只能「重试合并」（进程崩在 approved 落盘之后
                               是 §10.1 特意保住的恢复态；不给入口它永远卡住） */
          const canApprove = item.status === "proposed";
          const canRetry =
            item.status === "apply_failed" || item.status === "approved";
          const showActions = canApprove || canRetry;
          const divergent = v.evaluated && v.status && v.status !== "hit";
          return (
            <div
              key={item.id}
              className={panelRowClass(false, "flex-col items-stretch gap-1")}
            >
              <div className="flex items-center gap-1">
                <StatusBadge status={item.status} />
                <span className="mono truncate text-2xs text-foreground" title={item.id}>
                  {item.id}
                </span>
                <span className="flex-1" />
                <span className="mono text-2xs text-faint-foreground">
                  {item.action_key}
                </span>
              </div>

              <div className="mono truncate text-2xs text-muted-foreground" title={b.selector}>
                {b.kind} · {b.selector || "（无 selector）"}
                {b.members_count > 0 ? ` · ${b.members_count} 项` : ""}
              </div>

              {divergent ? (
                <div className="rounded border border-amber-500/40 bg-amber-500/10 px-1 py-0.5 text-2xs text-amber-700 dark:text-amber-300">
                  复核：{v.status} · 命中 {v.hits ?? 0} 个 —— AI 以为的选择器与
                  归档 DOM 不一致，请重点确认
                </div>
              ) : null}

              {/* ★ 「没复核」不能说成「不一致」：kind=none / 无归档时
                  verification.evaluated=false、status=unsupported。 */}
              {!v.evaluated ? (
                <div className="rounded border border-border bg-muted px-1 py-0.5 text-2xs text-faint-foreground">
                  未复核（这一步没有可求值的 selector 或归档）
                </div>
              ) : null}

              {item.status === "apply_failed" && item.failure_reason ? (
                <div className="flex items-start gap-1 rounded border border-red-500/40 bg-red-500/10 px-1 py-0.5 text-2xs leading-relaxed text-red-700 dark:text-red-300">
                  <AlertCircle className="mt-px h-3 w-3 shrink-0" />
                  <span>{item.failure_reason}</span>
                </div>
              ) : null}

              {item.model ? (
                <div className="text-2xs text-faint-foreground">模型：{item.model}</div>
              ) : null}

              {showActions ? (
                <div className="flex gap-1 pt-0.5">
                  <button
                    type="button"
                    disabled={busy}
                    className="flex items-center gap-0.5 rounded border border-emerald-500/40 bg-emerald-500/10 px-1.5 py-0.5 text-2xs text-emerald-700 hover:bg-emerald-500/20 disabled:opacity-50 dark:text-emerald-300"
                    onClick={() => void decide(item.id, "approve")}
                  >
                    {busy && busyId === item.id ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Check className="h-3 w-3" />
                    )}
                    {canRetry ? "重试合并" : "批准"}
                  </button>
                  {canApprove ? (
                    <button
                      type="button"
                      disabled={busy}
                      className="flex items-center gap-0.5 rounded border border-border px-1.5 py-0.5 text-2xs text-muted-foreground hover:bg-accent disabled:opacity-50"
                      onClick={() => void decide(item.id, "reject")}
                    >
                      <X className="h-3 w-3" /> 拒绝
                    </button>
                  ) : null}
                  <span className="flex-1" />
                  <span className="mono text-2xs text-faint-foreground">
                    conf {b.confidence.toFixed(2)}
                  </span>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </PanelShell>
  );
}
