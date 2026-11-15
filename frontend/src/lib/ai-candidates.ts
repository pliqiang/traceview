import type { AiSuggestionItem, AiVerifiedStatus } from "@/lib/api/types";
import type { LocatorCandidate } from "@/lib/locator";

/**
 * AI 候选与普通候选的**混排**。
 *
 * ★ 混排的前提是**同一个 `confidence` 口径**：服务端的 `confidence` 是按前端
 *   `lib/locator.ts` 的 `confidenceOf()` 规则用 Python 重写的（`_score()`，
 *   设计文档 §5「可信度：复用前端规则」），所以两组分数可以直接比。
 *   如果哪天两边分叉，这个文件就是唯一该改的地方 —— **不要**在组件里
 *   再写一套权重。
 *
 * ★ 排序键只有一条：`confidence` 降序；同分时 AI 在前（便于发现）。
 *   两套排序必然分叉，那比"AI 排在后面"糟得多。
 */

/**
 * 一条能在候选卡片里渲染的行。
 *
 * ★ 它**就是** `LocatorCandidate` 加上可选的 `ai` 载荷 —— 刻意不做成
 *   平行类型：渲染逻辑（`LocatorCandidates`）只认 `LocatorCandidate`，
 *   多一套类型就要多一套渲染分支，而"同一个元素有几种独立写法"本来就是
 *   同一件事。
 */
export interface MergedCandidate extends LocatorCandidate {
  /** 非空 = 这一条来自 AI，要多渲染徽章与状态色。 */
  ai?: AiSuggestionItem;
}

/**
 * 这条 AI 候选该不该出现在候选列表里。
 *
 * ★ 判据是 `verified.status`，**不是**它在响应/落盘的哪个数组里：
 *
 *   - `multi` 住在 `unverified_items` 里，但它已落盘、有真实 `hits`，
 *     是**必须显示**的一条（黄色 + 「命中 N 个」）；
 *   - `wrong_target` / `miss` / `invalid_syntax` 进的是 `rejected`，
 *     **本来就不落盘**，把它们当候选展示等于把"验失败的写法"混进可用候选。
 */
export function showableAiStatus(status: AiVerifiedStatus): boolean {
  return status === "hit" || status === "multi" || status === "unverified";
}

/** 一条 AI 候选 → 状态徽章的文案与配色。 */
export function aiStatusBadge(item: AiSuggestionItem): {
  text: string;
  /** Tailwind 类（背景 + 前景成对给，避免深色主题下不可读）。 */
  cls: string;
  hint: string;
} {
  switch (item.verified.status) {
    case "hit":
      return {
        text: "唯一命中",
        cls: "bg-success/20 text-success",
        hint: "服务端在这份快照上验过：这条 selector 唯一命中采集时那个元素",
      };
    case "multi":
      /*
        ★ 黄色 + **真实命中数**。`hits` 是服务端求值算出来的，不是估的；
          不显示它，"命中多个"就只是一句无法判断严重程度的模糊话
          （命中 2 个和命中 40 个的处置方式完全不同）。
        ★ `hits` 为 0 时不写「命中 0 个」—— 那读起来像"没问题"。
      */
      return {
        text: item.verified.hits > 1 ? `命中 ${item.verified.hits} 个` : "命中多个",
        cls: "bg-warning/20 text-warning",
        hint:
          item.verified.hits > 1
            ? `这条 selector 在快照上命中 ${item.verified.hits} 个元素，指不准是哪一个 —— 已落盘，但用之前要人工确认`
            : "这条 selector 命中多个元素，指不准是哪一个 —— 已落盘，但用之前要人工确认",
      };
    case "unverified":
      return {
        text: "未校验",
        cls: "bg-accent text-muted-foreground",
        hint: item.verified.evaluated
          ? "模型给过写法，但没通过服务端校验（轮数用尽），selector 留空"
          : "模型没有给这个元素任何候选，selector 留空",
      };
    default:
      return {
        text: "已拒绝",
        cls: "bg-danger/20 text-danger",
        hint: "服务端判定这条不能用",
      };
  }
}

/**
 * 一条 AI 候选 → 候选行。
 *
 * ★ `locator` 可能为**空串**（`unverified_items` 里一律留空）。空串的行不能
 *   被点选（选一条空定位等于把资产清空），所以它照样出现但不可选 ——
 *   见 `LocatorCandidates` 里对 `selectable` 的判断。
 */
export function aiCandidateRow(item: AiSuggestionItem): MergedCandidate {
  const badge = aiStatusBadge(item);
  // 理由优先用模型原话（`ai_why`），没有就退回服务端的分数依据
  const why = (item.ai_why || "").trim() || (item.score_why || "").trim() || "AI 生成";
  return {
    /*
      ★ `locator` 用 selector，为空时给一个**稳定且不可能是合法 CSS** 的占位：
        它在列表里需要一个 key，但绝不能长得像一条真定位。
    */
    locator: item.selector || `ai:${item.key}`,
    confidence: item.confidence,
    basis: item.verified.status === "multi" ? "positional" : "class",
    why: item.verified.status === "multi" ? `${why}（${badge.text}）` : why,
    ai: item,
  };
}

/**
 * 把 AI 候选混进普通候选里，按 `confidence` 降序排。
 *
 * ★ 同分时 AI 在前：AI 候选是**这次新生成**的，混排的目的就是"能看见它"。
 *   排在后面等于白做 —— 人不会翻到列表底部去找。
 *
 * @param base   现有候选（模板行 + 采集候选），顺序保持原样
 * @param items  AI 候选（`items` + `unverified_items` 的并集）
 */
export function mergeCandidates(
  base: LocatorCandidate[],
  items: AiSuggestionItem[] | null | undefined,
): MergedCandidate[] {
  const aiRows = (items ?? [])
    .filter((i) => showableAiStatus(i.verified.status))
    .map(aiCandidateRow);

  /*
    ★ 没有 AI 候选时**原样返回 base，连排序都不做**。

      这不是优化，是"不改现有行为"的硬要求：`base` 是既有代码算出来的，
      它自己已经有顺序（`locatorCandidates` 按置信度降序）。在这里再排一次
      等于让 AI 功能**顺手改掉了非 AI 路径的表现** —— 一旦两边排序口径有
      任何细微差异（比如将来加了稳定 tie-break），没有 AI 的页面也会跟着变。
      AI 开关关着的用户不该看到任何区别。
  */
  if (aiRows.length === 0) return base;

  /*
    ★ 去重按 `locator`：AI 与前端可能算出**同一串** selector（同一套规则、
      同一份 DOM，完全可能）。留两条一模一样的行会让人以为有两套选择，
      而它们其实是同一条 —— 保留 AI 那条（它带徽章，说明来源）。
  */
  const seen = new Set(aiRows.map((r) => r.locator));
  const kept = base.filter((c) => !seen.has(c.locator));

  const all: MergedCandidate[] = [...aiRows, ...kept];
  /*
    ★ 稳定排序（`Array.prototype.sort` 在 V8 上是稳定的）：
      构造时就"AI 在前"，所以同分时 AI 自然排在前 —— 不需要在比较函数里
      再判断一次来源，那会把"排序"和"来源"两件事缠在一起。
  */
  all.sort((a, b) => b.confidence - a.confidence);
  return all;
}

/** 这一屏有没有可用的 AI 候选（用于决定要不要显示"还没有 AI 候选"之类的提示）。 */
export function hasAiCandidates(items: AiSuggestionItem[] | null | undefined): boolean {
  return (items ?? []).some((i) => showableAiStatus(i.verified.status));
}
