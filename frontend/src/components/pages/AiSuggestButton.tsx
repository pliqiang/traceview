import { useCallback, useMemo, useState } from "react";
import { Loader2, Sparkles } from "lucide-react";

import { ApiError } from "@/lib/api/client";
import { useAiConfig, useAiSuggestRegion } from "@/lib/api/hooks";
import type {
  AiElementIn,
  AiSuggestResponse,
  AiSuggestionItem,
  PageElement,
} from "@/lib/api/types";
import type { StagedLocator } from "@/components/pages/LocatorListPanel";
import { confidenceOf } from "@/lib/locator";
import {
  AiRequestInspector,
  type AiRequestSnapshot,
} from "@/components/pages/AiRequestInspector";

/**
 * 「AI 生成」——让模型为这块里的每个草稿元素生成定位候选。
 *
 * ★ 这个组件只做**一件事**：把草稿拼成请求、把结果说清楚。它不写盘
 *   （`ai_suggestions.json` 由服务端写），也不改 `locators.json`。
 *
 * ★ 「说清楚」包含三条不许弄错的语义（`docs/vibe/tasks/M6-frontend.md` 文首）：
 *
 *   1. `stop_reason === "max_turns"` **不是错误** —— 4 轮用完了，但部分条目
 *      已经落盘。要说「N 个已生成，M 个未通过」，不能挂一个失败红条。
 *      只有 `stop_reason === "error"` 才是真失败。
 *   2. `multi`（命中多个）**已落盘**，只是桶归属算 `unverified`；
 *      摘要里要把它单独数出来（它是"生成了但需要人工确认"，不是"没生成"）。
 *   3. `written + len(rejected) + len(gave_up) + len(unverified) == requested`
 *      必须成立。不成立说明后端有 bug —— 开发期自检，不替它圆场。
 */

// ---------------------------------------------------------------------------
// 纯函数：可自检的摘要（不碰 React，方便直接对着响应断言）
// ---------------------------------------------------------------------------

/**
 * 这条候选算不算"真的生成出了可用的东西"。
 *
 * ★ `multi` 也算 —— 它**已落盘**、`hits` 是真实值，只是指不准需要人工确认。
 *   把它和"模型没给候选"（`unverified`）混成同一类，会把"跑出来了但要确认"
 *   显示成"什么都没跑出来"，那是两个完全不同的事实。
 * ★ `wrong_target` / `miss` / `invalid_syntax` 不算（它们本来就不落盘）。
 */
export function isUsableSuggestion(item: AiSuggestionItem): boolean {
  return item.verified.status === "hit" || item.verified.status === "multi";
}

/**
 * 响应 → 可显示的一句话摘要。
 *
 * ★ 数字全部来自响应本身，不做二次推算（除了下面那条显式的等式自检）：
 *   推算出第二个"已生成"数字，迟早会和 `written` 打架。
 */
export function summarizeSuggestResponse(r: AiSuggestResponse): {
  /** 主结论（短的，放按钮旁边）。 */
  headline: string;
  /** 等式自检结论：`true` = 后端账目对得上。 */
  balanced: boolean;
  /** 等式两边的实际数字，自检不平时要能直接贴出来。 */
  equation: string;
  /** 有内容才显示的一行细节。 */
  detail: string | null;
  /** 未通过条数（rejected + gave_up + unverified）。 */
  failed: number;
} {
  const rejected = r.rejected?.length ?? 0;
  const gaveUp = r.gave_up?.length ?? 0;
  const unverified = r.unverified?.length ?? 0;
  const failed = rejected + gaveUp + unverified;

  // ★ 等式自检（任务书第 2 条语义）。不平就明说 —— 后端 bug 不该被前端的美化掩盖。
  const lhs = r.written + rejected + gaveUp + unverified;
  const balanced = lhs === r.requested;
  const equation = `written(${r.written}) + rejected(${rejected}) + gave_up(${gaveUp}) + unverified(${unverified}) = ${lhs}，requested = ${r.requested}`;

  /*
    ★ `multi` 与"模型没给候选"都住在 `unverified_items` 里，但它们是两个
      完全不同的事实。分开数，界面上才不会把"跑出来了但要确认"说成
      "什么都没跑出来"。
  */
  const multi = (r.unverified_items ?? []).filter(
    (i) => i.verified.status === "multi",
  ).length;
  const noCandidate = (r.unverified_items ?? []).filter(
    (i) => i.verified.status === "unverified",
  ).length;

  /*
    ★ 主结论的措辞按 `stop_reason` 分支，**只有 `error` 说失败**。
      `max_turns` 与 `all_hit` 都是"跑完了"，区别只是还有多少条没过。
  */
  let headline: string;
  if (r.stop_reason === "error") {
    headline = `${r.requested} 个中生成 ${r.written} 个后中断（${r.turns} 轮）`;
  } else if (r.written > 0) {
    headline = `${r.requested} 个中 ${r.written} 个生成候选（${r.turns} 轮）`;
  } else {
    // 一条都没成：这不是"生成完了"，但也别急着说失败 —— 原因在 detail 里
    headline = `${r.requested} 个都没生成候选（${r.turns} 轮）`;
  }

  const parts: string[] = [];
  // ★ `max_turns` 的专用措辞：说"部分已落盘"，不说"用完轮数了"（后者像在报错）
  if (r.stop_reason === "max_turns" && r.written > 0) {
    parts.push(`轮数用尽，${r.written} 个已生成、${failed} 个未通过`);
  } else if (failed > 0) {
    parts.push(`${failed} 个未通过`);
  }
  if (multi > 0) parts.push(`其中 ${multi} 个命中多个（需人工确认）`);
  if (rejected > 0) parts.push(`${rejected} 个被拒`);
  if (gaveUp > 0) parts.push(`${gaveUp} 个模型放弃`);
  // ★ 用 `noCandidate` 而不是 `unverified`：`multi` 已在上面单独说过，
  //   这里再把它算进"未校验"会让同一批数字报两遍，且口径互相打脸。
  if (noCandidate > 0) parts.push(`${noCandidate} 个模型未给出候选`);
  if ((r.missing?.length ?? 0) > 0) parts.push(`模型漏了 ${r.missing.length} 个`);
  if (!balanced) {
    parts.push(`账目不平：${equation}（这是后端 bug，请报告）`);
  }

  return {
    headline,
    balanced,
    equation,
    detail: parts.length ? parts.join("；") : null,
    failed,
  };
}

/**
 * 错误 → 人能读的一句话。
 *
 * ★ 按**机器码**分支（`ApiError.code`），不靠文本匹配：后端把 error 展平到
 *   顶层就是为了这个。每个码给的是"接下来该干什么"，不是复述错误。
 */
export function describeAiError(e: unknown): string {
  if (e instanceof ApiError) {
    switch (e.code) {
      case "ai_disabled":
        return `AI 未启用：${e.message}`;
      case "no_source_trace":
        // 这一条不是"配置错了"，是"这一屏归档时丢了溯源信息" —— 指错方向等于白跑
        return `这一屏归档缺少溯源信息，无法重建 DOM：${e.message}`;
      case "region_not_found":
        return `这块区域在当前快照里定位不到：${e.message}`;
      case "region_ambiguous":
        return `这块区域的选择器命中多个元素，AI 无法确定范围：${e.message}`;
      case "no_elements":
        return `这块里没有可分析的元素：${e.message}`;
      case "bad_request":
        return `请求不合法：${e.message}`;
      case "timeout":
        /*
          ★ 措辞必须保守（复核者指出的第一条）。
            落盘发生在 `services_ai_suggest._persist`，它在**整个请求的最后**
            统一写一次；前端超时只说明"我等不下去了"，服务端可能还在跑、
            也可能已经中断 —— **不能承诺结果会落盘**。
            所以说"不一定有结果、稍后刷新看"，而不是"稍后刷新就有"。
        */
        return "AI 生成超时（已停止等待；服务端可能仍在跑，也可能已经中断，稍后刷新看有无结果）";
      case "network":
        return "连不上后端";
      default:
        return `${e.code}：${e.message}`;
    }
  }
  return e instanceof Error ? e.message : String(e);
}

// ---------------------------------------------------------------------------
// 组件
// ---------------------------------------------------------------------------

export function AiSuggestButton({
  pageKey,
  archiveKey,
  regionId,
  staged,
  locators,
  onDone,
}: {
  pageKey: string;
  archiveKey: string;
  /** 当前切块 id；空串 = 还没选块。 */
  regionId: string;
  /** 这块的草稿（还没落盘的元素）。 */
  staged: StagedLocator[];
  /**
   * 这一页已保存的定位。
   *
   * ★ T6-9：已经**从 AI 采纳过**（`from_ai === true`）且身份 selector 与草稿
   *   匹配的元素要过滤掉 —— 它们已经有 AI 候选了，再生成一遍等于重花一次钱，
   *   还会用新结果盖掉人已经采纳的那条。
   */
  locators?: PageElement[];
  /** 生成结束（成功或失败）都调一次，让调用方刷新候选。 */
  onDone?: (r: AiSuggestResponse | null) => void;
}) {
  const config = useAiConfig();
  const suggest = useAiSuggestRegion();

  /**
   * 已被 AI 覆盖的草稿：`from_ai === true` 且它的 selector 命中某个草稿。
   *
   * ★ 判据用**身份 selector**（`PageElement.selector`，也就是采集时写进去的
   *   `stableSelector()` 结果），不用 `locator`：身份 selector 跨"保存前后"
   *   是同一个字符串，而 `locator` 是同一元素的另一种写法，保存后就不再相同。
   * ★ 不需要额外的 `identity_sel` 字段：`PageElement.selector` **就是**身份
   *   selector（后端 `locators.json` 里只存这一份）。多存一个同值字段会在
   *   "两个都写、只更新一个"时悄悄分叉。
   */
  const aiCovered = useMemo(() => {
    const ids = new Set(
      (locators ?? []).filter((l) => l.from_ai === true).map((l) => l.selector),
    );
    return new Set(staged.filter((s) => ids.has(s.selector)).map((s) => s.selector));
  }, [locators, staged]);

  const pending = useMemo(
    () => staged.filter((s) => !aiCovered.has(s.selector)),
    [staged, aiCovered],
  );

  /**
   * 三条禁用条件（顺序即优先级：越靠前越像"还没走到这一步"）。
   *
   * ★ 每一条都要在 `title` 里说清**缺哪一条**。只写"不能生成"等于让用户
   *   去猜 —— 而这个按钮旁边没有任何别的提示。
   */
  const blocked = useMemo((): { reason: string } | null => {
    if (!pageKey || !archiveKey) return { reason: "先选一份快照" };
    if (!regionId) return { reason: "先选中一个块" };
    if (staged.length === 0) {
      return { reason: "先点采集，得到至少一个待保存元素" };
    }
    // AI 配置还没拿到时不禁用（网络慢会让按钮闪一下灰的，反而更差）；
    // 只有明确拿到 available=false 才拦。
    if (config.data && config.data.available === false) {
      const why = config.data.reason?.trim();
      return {
        reason: why ? `先在设置里配置 AI Provider（${why}）` : "先在设置里配置 AI Provider",
      };
    }
    // ★ T6-9：过滤后为空 → 这些元素都已有 AI 候选了
    if (pending.length === 0) return { reason: "这些元素都已有 AI 候选了" };
    return null;
  }, [pageKey, archiveKey, regionId, staged.length, config.data, pending.length]);

  /** 草稿 → 请求体的一条。`key` 用 `${regionId}:${index}`（任务书建议的写法）。 */
  const buildPayload = useCallback(
    (items: StagedLocator[]): AiElementIn[] =>
      items.map((s, index) => {
        /*
          ★ `frontend_candidates` 原样带上前端已算好的候选（服务端不信任它们，
            只当参考信息）。这里的形状与 `services_ai_contract` 的
            `frontend_candidates: list[dict]` 对应 —— 只是透传，不做二次加工，
            免得前后端各算一套置信度而分叉。
        */
        const cands: Record<string, unknown>[] = (s.locator_candidates ?? [])
          .filter((c) => c.locator && c.basis !== "template")
          .slice(0, 8)
          .map((c) => ({
            selector: c.locator,
            confidence: c.confidence,
            basis: c.basis,
            why: c.why,
          }));
        // 一条候选都没算出来时，把 `locator` 兜底带上（它仍是标准 CSS）
        if (cands.length === 0 && s.locator) {
          const { score, basis, why } = confidenceOf(s.locator);
          cands.push({ selector: s.locator, confidence: score, basis, why });
        }
        return {
          key: `${regionId}:${index}`,
          identity_sel: s.selector,
          tag: s.tag,
          text: s.text,
          frontend_candidates: cands,
        };
      }),
    [regionId],
  );

  /**
   * ★ 请求 / 响应快照：让人能看见「到底发生了什么」。
   *
   * 页面上只显示「26 个中 0 个生成候选」这种摘要，但人想知道**为什么** 0 个 ——
   * 是模型没给、还是给了但校验不过、还是请求本身有问题。这些答案全在响应体的
   * `trace` / `rejected` / `unverified_items` 里。
   *
   * `open` 的默认值：**失败时自动展开**（那次点击人一定想知道原因），
   * 成功时只留一个「详情」入口（成功是高频路径，自动弹窗会打断流程）。
   */
  const [snapshot, setSnapshot] = useState<AiRequestSnapshot | null>(null);
  const [inspectorOpen, setInspectorOpen] = useState(false);

  const run = () => {
    if (blocked || suggest.isPending) return;
    const body = {
      page_key: pageKey,
      archive_key: archiveKey,
      region_id: regionId,
      elements: buildPayload(pending),
    };
    setSnapshot({ at: new Date().toISOString(), request: body, response: null, error: null });
    setInspectorOpen(false);
    suggest.mutate(body, {
      onSuccess: (r) => {
        setSnapshot((s) => (s ? { ...s, response: r } : s));
        // 失败态（stop_reason=error）自动展开；max_turns 有成果，不打扰
        if (r.stop_reason === "error") setInspectorOpen(true);
        onDone?.(r);
      },
      onError: (e) => {
        setSnapshot((s) =>
          s ? { ...s, error: e instanceof Error ? e.message : String(e) } : s,
        );
        setInspectorOpen(true);
        onDone?.(null);
      },
    });
  };

  const summary = suggest.data ? summarizeSuggestResponse(suggest.data) : null;
  /*
    ★ 失败态只留给两件事：请求失败（mutation.error），或 `stop_reason === "error"`。
      绝不把 `max_turns` 画成失败 —— 那条路径上有真实成果。
  */
  const hardError =
    suggest.error != null
      ? describeAiError(suggest.error)
      : suggest.data?.stop_reason === "error"
        ? `生成中断（${suggest.data.turns} 轮），已生成的 ${suggest.data.written} 个已落盘`
        : null;

  return (
    <div className="flex min-w-0 shrink items-center gap-1.5" data-tv-ai-suggest="1">
      <button
        type="button"
        data-tv-ai-run="1"
        data-tv-ai-blocked={blocked ? "1" : "0"}
        disabled={!!blocked || suggest.isPending}
        onClick={run}
        title={
          blocked
            ? blocked.reason
            : `让 AI 为这 ${pending.length} 个草稿元素各生成一条定位候选（只写 ai_suggestions.json，不改 locators.json）`
        }
        className="flex shrink-0 items-center gap-1 rounded border border-border px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
      >
        {suggest.isPending ? (
          <Loader2 className="h-3 w-3 animate-spin" />
        ) : (
          <Sparkles className="h-3 w-3" />
        )}
        {suggest.isPending ? "分析中…" : "AI 生成"}
      </button>

      {/*
        ★ 「详情」不是常驻按钮：只有**发过一次请求**之后才有内容可看。
          放在生成按钮旁边，是因为人产生「为什么是这个结果」的疑问时，
          视线就在这一个按钮上。
      */}
      {snapshot ? (
        <button
          type="button"
          data-tv-ai-inspect="1"
          onClick={() => setInspectorOpen(true)}
          className="shrink-0 rounded border border-border px-1 text-2xs leading-none text-muted-foreground hover:bg-accent hover:text-foreground"
          title="查看上一次 AI 请求与响应（含每轮 trace、失败原因）"
        >
          详情
        </button>
      ) : null}

      {/*
        ★ `@container` 没必要：这里只用一条 `truncate` + `title` 兜住长文本，
          行高窄，读完一句话靠悬停。摘要是"这一次点击的结果"，不是常驻信息。
      */}
      {suggest.isPending ? (
        <span
          data-tv-ai-status="pending"
          className="min-w-0 truncate text-2xs text-faint-foreground"
          title={`正在为 ${pending.length} 个元素生成候选（服务端最多 4 轮，可能需要几分钟）`}
        >
          {pending.length} 个元素排队中…
        </span>
      ) : hardError ? (
        <span
          data-tv-ai-status="error"
          className="min-w-0 truncate text-2xs text-danger"
          title={hardError}
        >
          {hardError}
        </span>
      ) : summary ? (
        <span
          data-tv-ai-status={summary.balanced ? "ok" : "unbalanced"}
          className={
            "min-w-0 truncate text-2xs " +
            (summary.balanced ? "text-success" : "text-warning")
          }
          title={[
            summary.headline,
            summary.detail,
            summary.balanced ? null : `账目不平：${summary.equation}`,
          ]
            .filter(Boolean)
            .join("\n")}
        >
          {summary.headline}
          {summary.detail ? (
            <span className="text-faint-foreground"> · {summary.detail}</span>
          ) : null}
        </span>
      ) : blocked ? (
        <span
          data-tv-ai-status="blocked"
          className="min-w-0 truncate text-2xs text-faint-foreground"
          title={blocked.reason}
        >
          {blocked.reason}
        </span>
      ) : null}

      {/*
        ★ 弹窗挂在最后：它是 fixed 定位，DOM 顺序不影响布局；
          放在末尾让人读代码时先看到「按钮 + 摘要」，再看「诊断面板」。
      */}
      <AiRequestInspector
        open={inspectorOpen}
        snapshot={snapshot}
        onClose={() => setInspectorOpen(false)}
      />
    </div>
  );
}
