/**
 * 「请求 / 响应」查看弹窗。
 *
 * 用途有两个，都是「让人看见到底发生了什么」：
 *
 * 1. **AI 生成之后**：页面上只显示「26 个中 0 个生成候选」这种摘要，
 *    但人想知道**为什么** 0 个 —— 是模型没给、还是给了但校验不过、
 *    还是请求本身有问题。这些答案全在响应体的 `trace` / `rejected` /
 *    `unverified_items` 里，不给出来就只能靠猜。
 * 2. **出问题时**：向开发者报「AI 不工作」时，一张能复制的
 *    请求 + 响应 比截图有用得多。
 *
 * ★ 默认折叠、按需展开：这个弹窗是**诊断工具**，不是主界面。
 *   每次生成都自动弹出来会打断人的流程（生成是高频动作）。
 *   所以由调用方决定 `open`，且只在人主动点「详情」或**本次失败**时才开。
 *
 * ★ key 打码：`AiConfig.provider.api_key` 本身已是 `sk-…c9f2` 形态
 *   （后端 `mask_key`），但请求体里若将来带上 key，这里仍统一再挡一层 ——
 *   诊断面板最容易被截图贴到 issue 里。
 */
import { useMemo } from "react";

import type { AiSuggestResponse } from "@/lib/api/types";

export type AiRequestSnapshot = {
  /** 发起时间（ISO）。 */
  at: string;
  /** 发出的请求体（原样）。 */
  request: unknown;
  /** 服务端响应；`null` = 还没回来或失败。 */
  response: AiSuggestResponse | null;
  /** 失败信息（HTTP 层错误、网络错误）。 */
  error: string | null;
};

/** 把对象里像 key 的字段打码。递归处理数组与对象。 */
export function redactSecrets(value: unknown, depth = 0): unknown {
  if (depth > 8) return value;
  if (Array.isArray(value)) {
    return value.map((v) => redactSecrets(v, depth + 1));
  }
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      if (/^(api_?key|authorization|token|secret)$/i.test(k)) {
        out[k] = typeof v === "string" && v ? `${v.slice(0, 3)}…${v.slice(-4)}` : "（空）";
      } else {
        out[k] = redactSecrets(v, depth + 1);
      }
    }
    return out;
  }
  return value;
}

function stringify(value: unknown): string {
  try {
    return JSON.stringify(redactSecrets(value), null, 2);
  } catch {
    return String(value);
  }
}

/**
 * 从响应里抽出「能解释结果」的那几块，避免人去 2000 行 JSON 里翻。
 *
 * 只抽**影响结论**的字段：`stop_reason` 说明为什么停、`trace` 说明每轮
 * 发生了什么、三个桶加起来必须等于 `requested`（不等就是后端 bug）。
 */
export function summarizeResponse(r: AiSuggestResponse | null): string[] {
  if (!r) return [];
  const rejected = r.rejected?.length ?? 0;
  const gaveUp = r.gave_up?.length ?? 0;
  const unverified = r.unverified?.length ?? 0;
  const lhs = r.written + rejected + gaveUp + unverified;
  const lines = [
    `written=${r.written}  requested=${r.requested}  turns=${r.turns}  batches=${r.batches ?? "-"}`,
    `stop_reason=${r.stop_reason}  model=${r.usage?.model || "-"}`,
    `usage: in=${r.usage?.input_tokens ?? 0} out=${r.usage?.output_tokens ?? 0}`,
    `桶：written(${r.written}) + rejected(${rejected}) + gave_up(${gaveUp}) + unverified(${unverified}) = ${lhs}`
      + (lhs === r.requested ? "  ✅ 与 requested 一致" : `  ❌ 与 requested(${r.requested}) 不一致`),
  ];
  for (const t of r.trace ?? []) {
    const bits = Object.entries(t as unknown as Record<string, unknown>)
      .map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
      .join(" ");
    lines.push(`turn ${bits}`);
  }
  return lines;
}

export function AiRequestInspector({
  open,
  snapshot,
  onClose,
}: {
  open: boolean;
  snapshot: AiRequestSnapshot | null;
  onClose: () => void;
}) {
  const summary = useMemo(() => summarizeResponse(snapshot?.response ?? null), [snapshot]);
  if (!open) return null;

  return (
    <div
      data-tv-ai-inspector="1"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      onClick={onClose}
    >
      <div
        className="flex max-h-[85vh] w-full max-w-4xl flex-col rounded-lg border border-border bg-background shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-border px-3 py-2">
          <div className="text-xs font-medium">AI 请求 / 响应</div>
          <div className="flex items-center gap-2">
            <span className="text-2xs text-muted-foreground">{snapshot?.at ?? "-"}</span>
            <button
              type="button"
              data-tv-ai-inspector-close="1"
              onClick={onClose}
              className="rounded px-1 text-xs leading-none text-muted-foreground hover:bg-accent hover:text-foreground"
              title="关闭"
            >
              ×
            </button>
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-auto p-3">
          {snapshot?.error ? (
            <div
              data-tv-ai-inspector-error="1"
              className="mb-3 rounded border border-destructive/40 bg-destructive/10 px-2 py-1.5 text-2xs text-destructive"
            >
              {snapshot.error}
            </div>
          ) : null}

          {summary.length ? (
            <div className="mb-3">
              <div className="mb-1 text-2xs font-medium text-muted-foreground">结论摘要</div>
              <pre
                data-tv-ai-inspector-summary="1"
                className="overflow-auto rounded border border-border bg-muted/30 p-2 text-[10px] leading-relaxed"
              >
                {summary.join("\n")}
              </pre>
            </div>
          ) : null}

          <div className="mb-3">
            <div className="mb-1 text-2xs font-medium text-muted-foreground">请求</div>
            <pre
              data-tv-ai-inspector-request="1"
              className="max-h-64 overflow-auto rounded border border-border bg-muted/30 p-2 text-[10px] leading-relaxed"
            >
              {snapshot ? stringify(snapshot.request) : "（还没有请求）"}
            </pre>
          </div>

          <div>
            <div className="mb-1 text-2xs font-medium text-muted-foreground">响应</div>
            <pre
              data-tv-ai-inspector-response="1"
              className="max-h-80 overflow-auto rounded border border-border bg-muted/30 p-2 text-[10px] leading-relaxed"
            >
              {snapshot?.response
                ? stringify(snapshot.response)
                : snapshot?.error
                  ? "（请求失败，无响应体）"
                  : "（等待响应…）"}
            </pre>
          </div>
        </div>

        <div className="flex items-center justify-between border-t border-border px-3 py-2">
          <button
            type="button"
            data-tv-ai-inspector-copy="1"
            onClick={() => {
              const text = [
                `# AI 请求 / 响应  ${snapshot?.at ?? ""}`,
                "## 请求",
                stringify(snapshot?.request),
                "",
                "## 响应",
                snapshot?.response ? stringify(snapshot.response) : String(snapshot?.error ?? ""),
              ].join("\n");
              void navigator.clipboard?.writeText(text);
            }}
            className="rounded border border-border px-2 py-1 text-2xs hover:bg-accent"
            title="把请求与响应整份复制到剪贴板（已对 key 打码）"
          >
            复制全部
          </button>
          <button
            type="button"
            onClick={onClose}
            className="rounded bg-primary px-3 py-1 text-2xs text-primary-foreground hover:opacity-90"
          >
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
