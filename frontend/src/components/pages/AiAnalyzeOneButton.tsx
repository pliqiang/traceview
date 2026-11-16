/**
 * 单条定位的 AI 分析（v3 层级③ 单元素）。
 *
 * ★ 与「AI 生成」（`AiSuggestButton`，层级① 整块）的分工：
 *   - 整块：一次分析这一块的全部草稿元素，产出「每个元素一条定位」。
 *   - 单条：只分析**当前这一条**，可反复点（`v3 §12.4`：
 *     「单元素（层级③）可重复生成，追求更高稳定性」）。
 *
 * ★ 为什么复用 `/api/ai/suggest/region` 而不是新开端点：
 *   后端 `elements` 本来就允许 1 条（`min_length=1`），整块流程里
 *   「证据组装 → 两阶段循环 → 服务端校验 → 落盘」整条链路对单条同样成立。
 *   新开一个端点等于把那套逻辑抄一份，迟早有一边改漏。
 *
 * ★ 落盘键用 `regionId`（同一块内后写覆盖先写）：单条分析**不该**在存储里
 *   制造一堆只含 1 条的分区。重复点会覆盖上一次的结果，这正是
 *   「可重复生成，追求更高稳定性」想要的行为。
 */
import { useCallback, useMemo, useState } from "react";

import { useAiConfig, useAiSuggestRegion } from "@/lib/api/hooks";
import type { AiElementIn, AiSuggestResponse } from "@/lib/api/types";

import {
  AiRequestInspector,
  type AiRequestSnapshot,
} from "@/components/pages/AiRequestInspector";

/** 当前这一条的最小身份信息。字段与 `ElementIn` 对齐。 */
export type SingleElementInput = {
  /** 身份 selector（前端的 `stableSelector()` 结果）。 */
  identitySel: string;
  tag?: string;
  text?: string;
  /** 前端已算好的候选（服务端只当参考）。 */
  candidates?: Record<string, unknown>[];
};

/**
 * 把「一条元素」拼成请求体。
 *
 * `key` 用 `${regionId}:single`：同一块内固定，重复分析时会覆盖上一条结果
 * （见文件头注释）。不用 index —— 单条没有"第几个"的概念。
 */
export function buildSinglePayload(
  regionId: string,
  input: SingleElementInput,
): AiElementIn {
  return {
    key: `${regionId}:single`,
    identity_sel: input.identitySel,
    tag: input.tag ?? "",
    text: input.text ?? "",
    frontend_candidates: (input.candidates ?? []).slice(0, 8),
  };
}

/**
 * 单条分析用的 **落盘子键**（不是 `region_id`）。
 *
 * ★ 必须与整块分析区分开：后端 `_persist` 的分区键是
 *   ``f"{archive_key}:{region_id}"``，而 `write_partition` 是「读整份 → 赋一个键 →
 *   整份覆盖」。如果单条分析也用同一个键，它那条**只有 1 个元素**的分区
 *   会把整块刚生成的结果整份盖掉 —— 用户点了「AI 识别」一条，另外 25 条全没了，
 *   而且没有任何报错。
 *
 * ★ 不能把后缀拼进 ``region_id``：后端 `read_region(region_id)` 会去
 *   `regions.json` 里**严格匹配**块 id，`r-xxx@one` 直接 404。
 *   所以只能在请求里带原 id，另给一个 `store_suffix` 让后端在建分区键时用。
 *
 * ★ 用固定后缀（而不是随机值）：同一块内反复点单条分析应当**互相覆盖**
 *   （这正是 v3 §12.4「单元素可重复生成，追求更高稳定性」想要的），
 *   但绝不能碰到整块那份。
 */
export const SINGLE_STORE_SUFFIX = "one";

export function AiAnalyzeOneButton({
  pageKey,
  archiveKey,
  regionId,
  input,
  disabled,
  disabledReason,
  onDone,
}: {
  pageKey: string;
  archiveKey: string;
  regionId: string;
  input: SingleElementInput | null;
  /** 外部额外禁用（例如模板表达式还没成立）。 */
  disabled?: boolean;
  disabledReason?: string;
  /** 分析结束（成功或失败）都调一次。 */
  onDone?: (r: AiSuggestResponse | null) => void;
}) {
  const config = useAiConfig();
  const suggest = useAiSuggestRegion();
  const [snapshot, setSnapshot] = useState<AiRequestSnapshot | null>(null);
  const [open, setOpen] = useState(false);

  /**
   * 禁用条件（顺序即优先级）。
   *
   * ★ 每一条都要说清**缺哪一条** —— 按钮旁边没有别的提示，
   *   只写"不能分析"等于让用户去猜。
   */
  const blocked = useMemo((): string | null => {
    if (disabled) return disabledReason || "当前状态不能分析";
    if (!pageKey || !archiveKey) return "先选一份快照";
    if (!regionId) return "这条定位不属于任何块";
    if (!input || !input.identitySel) return "这条还没有身份 selector";
    if (config.data && config.data.available === false) {
      const why = config.data.reason?.trim();
      return why ? `先在设置里配置 AI Provider（${why}）` : "先在设置里配置 AI Provider";
    }
    return null;
  }, [disabled, disabledReason, pageKey, archiveKey, regionId, input, config.data]);

  const run = useCallback(async () => {
    if (blocked || !input) return;
    const element = buildSinglePayload(regionId, input);
    const body = {
      page_key: pageKey,
      archive_key: archiveKey,
      region_id: regionId,
      // ★ 独立的落盘子键，避免 1 条覆盖整块 26 条（见 SINGLE_STORE_SUFFIX 说明）
      store_suffix: SINGLE_STORE_SUFFIX,
      no_image: false,
      model: "",
      elements: [element],
    };
    // 先记下"即将发什么"，请求回来后补上响应
    setSnapshot({ at: new Date().toISOString(), request: body, response: null, error: null });
    setOpen(true);
    try {
      const r = await suggest.mutateAsync(body);
      setSnapshot((s) => (s ? { ...s, response: r } : s));
      onDone?.(r);
    } catch (e) {
      setSnapshot((s) =>
        s ? { ...s, error: e instanceof Error ? e.message : String(e) } : s,
      );
      onDone?.(null);
    }
  }, [blocked, input, regionId, pageKey, archiveKey, suggest, onDone]);

  const busy = suggest.isPending;

  return (
    <>
      <button
        type="button"
        data-tv-ai-analyze-one="1"
        data-tv-ai-analyze-busy={busy ? "1" : "0"}
        data-tv-ai-analyze-blocked={blocked ? "1" : "0"}
        disabled={!!blocked || busy}
        onClick={run}
        className="flex items-center gap-1 rounded border border-border px-2 py-1 text-2xs hover:bg-accent disabled:opacity-40"
        title={blocked || "只分析这一条定位（可反复点，每次覆盖上一条结果）"}
      >
        {busy ? "分析中…" : "AI 识别"}
      </button>
      <button
        type="button"
        data-tv-ai-inspect="1"
        onClick={() => setOpen(true)}
        className="rounded border border-border px-1 text-2xs leading-none text-muted-foreground hover:bg-accent"
        title="查看上一次 AI 请求与响应"
      >
        详情
      </button>
      <AiRequestInspector
        open={open}
        snapshot={snapshot}
        onClose={() => setOpen(false)}
      />
    </>
  );
}
