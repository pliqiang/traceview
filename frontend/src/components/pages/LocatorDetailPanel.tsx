import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Check, Eye, EyeOff, Loader2, Pencil, Trash2, X } from "lucide-react";

import type {
  AiSuggestResponse,
  AiSuggestionItem,
  PageElement,
  RegionKind,
  ScopedRegion,
  TemplateFields,
  TemplateVariable,
} from "@/lib/api/types";
import type { LocatorCandidate } from "@/lib/locator";
import type { StagedLocator } from "@/components/pages/LocatorListPanel";
import type { ProbeResult } from "@/lib/preview/target-outline";
import { GrowTextarea } from "@/components/ui/grow-textarea";
import { PanelShell } from "@/components/ui/panel";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";
import { AiAnalyzeOneButton } from "@/components/pages/AiAnalyzeOneButton";
import { aiStatusBadge, mergeCandidates, type MergedCandidate } from "@/lib/ai-candidates";
import {
  composeTemplate,
  diagnoseBase,
  diagnosePattern,
  isLiteralOnly,
  probeTemplate,
  suggestPatternFor,
  templateAsCandidate,
  TEMPLATE_CANDIDATE_KEY,
  type TemplateProbe,
  type TemplateSuggestion,
} from "@/lib/template-locator";

/**
 * 探针结论 → 界面上的一句话 + 配色。
 *
 * ★ 四种状态必须**文字不同**，不能只靠颜色：`ok` 和 `wrong` 都是"唯一命中"，
 *   差别只在命中的是不是同一个元素 —— 只给绿色和红色两个色块，色弱用户
 *   和打印出来都分不出这是"能用"还是"指错了"。
 */
const PROBE_LABEL: Record<
  ProbeResult["state"],
  { text: string; hint: string; cls: string }
> = {
  ok: {
    text: "唯一命中",
    hint: "在这份快照里，这条定位只命中一个元素，而且就是采集时量的那个",
    cls: "bg-success/20 text-success",
  },
  wrong: {
    text: "指错了",
    hint: "这条定位只命中一个元素，但它是**另一个**元素 —— 拿它跑自动化会点到别处",
    cls: "bg-danger/20 text-danger",
  },
  ambiguous: {
    text: "命中多个",
    hint: "这条定位在当前页面命中多个元素，指不准是哪一个，不能直接当资产用",
    cls: "bg-warning/20 text-warning",
  },
  none: {
    text: "找不到",
    hint: "这条定位在当前页面一个也找不到 —— 页面结构已经变了",
    cls: "bg-accent text-muted-foreground",
  },
};

/**
 * 「这条定位怎么被找到」——**只有这一套**。
 *
 * ★ 已保存行和未保存行共用它。上一版这里是两个分支：未保存行画候选卡片，
 *   已保存行画一条实线「定位（selector）」框 —— 同一个概念两种长相，人看不出
 *   "它们其实是同一件事"。定位本来就是**多候选**的（同一个元素的几种独立写法），
 *   真实字段也证明这一点：唯一的那条 `selector` 是 nth 身份选择器，
 *   拿去别处用不了。
 *
 * ★ 已保存行的候选**不落盘**（见 docs/dom-regions.md §6.4.2）：`locators.json`
 *   里只有身份 selector，候选由调用方按当前快照的 DOM 现算后传进来。
 *   同一份快照上现算的结果是稳定的，所以"保存前看到的"和"保存后看到的"一样。
 *
 * ★ 候选一条都算不出来时**不画假卡片**：直接说清是旧数据/找不到元素。
 *   给一条 `selector` 冒充候选，会得到一个恒亮的绿勾 —— 那比没有更糟。
 */
function LocatorCandidates({
  cands,
  picked,
  probeResults,
  onPickCandidate,
  identitySelector,
  emptyNote,
  renderTemplateEditor,
  templateExprDraft,
  onTemplateExprChange,
  onTemplateExprCommit,
  onTemplateExprEdit,
  templateEditorOpen = true,
  onToggleTemplateEditor,
  onClearTemplate,
  adoptedFromAi,
}: {
  cands: LocatorCandidate[];
  picked: string;
  probeResults?: ProbeResult[] | null;
  /**
   * 点一条候选。
   *
   * ★ 传的是 `LocatorCandidate` 而不是字符串：AI 行需要它带回
   *   `ai` 载荷（来源 + `ai_suggestion_key`），否则"从 AI 候选采纳"这条路径
   *   就没有来源信息可写（T6-8）。
   */
  onPickCandidate?: (c: LocatorCandidate) => void;
  identitySelector: string;
  emptyNote: string;
  /**
   * 这条定位**落盘时**带着 `from_ai`（= 人采纳过 AI 候选的选择已经保存）。
   *
   * ★ 与候选行上的 `AI` 徽章是**两件事**：徽章说"这一条是 AI 提的候选"，
   *   这个说"这条资产当初是从 AI 候选采纳来的"。前者会随 AI 候选被丢弃而消失
   *   （它来自 `ai_suggestions.json`），后者是 `locators.json` 里的事实、永远在。
   *   压成同一个标记，会让人在候选被清掉之后以为"这条从来没经过 AI"。
   */
  adoptedFromAi?: boolean;
  /**
   * 模板编辑器的**展开态**（由调用方持有，跨"切换候选"保持不变）。
   *
   * ★ 用户第 1 点：「这个自定义的定位不需要在我点击切换到其他定位后自动收起」。
   *   所以展开态是独立状态，不跟 `on`（选中态）绑在一起 —— 切走再切回来
   *   不用重新展开，编辑到一半的内容也不会因为误点而消失。
   */
  templateEditorOpen?: boolean;
  onToggleTemplateEditor?: () => void;
  /**
   * 删掉这条模板（卡片的右上角）。
   *
   * ★ 为什么把它从变量区里搬上来：用户原话是「修改表达式按钮和移除按钮不明显,
   *   有时候找不到」。原来「移除」在变量区标题行右侧，字小、色淡、还在卡片
   *   下半部分；而卡片右上角最显眼的位置摆着一个只做提示、不能点的「整族」。
   *   现在右上角就是删除，一次点击回到"只代表一个元素"。
   */
  onClearTemplate?: () => void;
  /**
   * 模板**选中后**就地展开的编辑器。
   *
   * ★ 为什么把它塞进候选卡片里（用户指出的问题：「这俩是不是可以合在一起？」）：
   *   上一版模板编辑是候选列表**下面**独立的一块，于是同一串表达式在界面上
   *   出现两遍（候选卡一行 + 编辑区一个 textarea），人得先判断"这两个说的是
   *   不是同一件事"。它们本来就是同一件事：**这条定位就是这个表达式**。
   *   合在一起之后，选中模板 = 卡片原地展开成可编辑，没有第二处副本。
   */
  renderTemplateEditor?: () => ReactNode;
  /**
   * 模板卡片里那行表达式的**编辑态**（`null` = 只读展示）。
   *
   * ★ 放这里而不是在编辑器里再放一个 textarea：表达式就是这张卡片的
   *   `locator`，它的编辑入口必须在同一处，否则又变成两份。
   */
  templateExprDraft?: string | null;
  onTemplateExprChange?: (v: string) => void;
  onTemplateExprCommit?: () => void;
  onTemplateExprEdit?: () => void;
}) {
  /** 探针结论查找表。`null` = 还没验，界面不显示任何结论。 */
  const probeOf = (locator: string): ProbeResult | null =>
    probeResults?.find((r) => r.locator === locator) ?? null;

  /**
   * 卡片里那一行摘要。模板行和普通候选共用，避免两处各画一份而漏改。
   *
   * ★ 选中态才用 primary 色。用户指出「没有选中边框就不要显示亮蓝色了」：
   *   上一版模板行**即使没选中**也是 `border-primary/30 bg-primary/5`，
   *   看上去和选中态几乎一样，人分不清"我现在用的是哪一条"。
   *   现在没选中的模板行是中性边框，只有「整族」小徽章保留一点点颜色提示。
   */
  const rowBody = (
    c: LocatorCandidate,
    on: boolean,
    isTpl: boolean,
    pr: ProbeResult | null,
    /**
     * 要不要在这里画表达式那一行。
     *
     * ★ 模板行传 `false`：它的表达式由卡片自己渲染，因为**编辑态的 textarea
     *   必须在同一个位置**替换掉展示文本。两边都画的话，一进入编辑
     *   同一串表达式就同时以"只读文本 + 输入框"出现两遍 ——
     *   用户的原话是「这样就不需要显示两遍了？」。
     */
    showExpression = true,
  ) => {
    /*
      ★ AI 行：在**同一行**里多一个 `AI` 徽章 + 一个状态徽章。
        不新开一块 UI、不改普通候选的渲染 —— 混排的意义就是"它们长得一样，
        只有来源和结论不同"。徽章里 `title` 挂 `ai_why`（模型原话）。
    */
    const ai = (c as MergedCandidate).ai;
    const aiBadge = ai ? aiStatusBadge(ai) : null;
    return (
    <>
      {/*
        ★ `flex-wrap`：面板宽度固定 296px，而「置信度 + AI + 状态徽章」
          在 `multi` 时会出现「70 / AI / 命中 12 个」三个 —— 不允许换行时
          它们会被压成互相贴住的一串（徽章之间没有间隙就分不清哪个是哪个）。
          允许换行后，放不下就整体下沉一行，而不是挤在末尾截断。
        ★ `gap-y-0.5` 给换行后的行间留一点呼吸；`gap-x-1` 保证同行的徽章
          之间**始终有间隙**（这正是原来缺的那一档）。
      */}
      <span className="flex flex-wrap items-center gap-x-1 gap-y-0.5">
        {/*
          置信度用三位数字（不是图标条）：这个面板很窄，
          条状图在这里只能表达 3 档，反而丢失信息。
          数字能直接比较"95 和 25 差多少"。
        */}
        <span
          data-tv-confidence={c.confidence}
          className={
            "mono shrink-0 rounded px-1 text-[10px] font-semibold tabular-nums " +
            (c.confidence >= 80
              ? "bg-primary/20 text-primary"
              : c.confidence >= 55
                ? "bg-accent text-muted-foreground"
                : "bg-warning/20 text-warning")
          }
        >
          {c.confidence}
        </span>
        {/*
          ★ AI 徽章在 `why` **前面**：它是最短的身份标记，也是判断
            "这条从哪来"的唯一依据。`why` 现在单独占下一行，不会再挤它。
          ★ 只给形状、不写"AI 生成"四个字：面板窄，且下面还有状态徽章。
            `title` 里给完整的 `ai_why`（模型原话），那才是要读的内容。
        */}
        {ai ? (
          <span
            data-tv-ai-badge="1"
            data-tv-ai-status={ai.verified.status}
            className="shrink-0 rounded bg-primary/15 px-1 text-[10px] font-semibold text-primary"
            title={
              (ai.ai_why || "AI 生成的定位候选") +
              (ai.verified.status === "multi"
                ? `\n命中 ${ai.verified.hits} 个元素（黄色 = 指不准，需人工确认）`
                : ai.verified.status === "unverified"
                  ? "\n未校验：模型没给出可用候选"
                  : "\n服务端已验：唯一命中目标元素")
            }
          >
            AI
          </span>
        ) : null}
        {ai && aiBadge ? (
          <span
            data-tv-ai-state={ai.verified.status}
            /*
              ★ 把 `hits` 单独暴露成属性：验收要断言"`multi` 那条显示黄 + 命中数"。
                只靠读文本是脆的（文案会改），读属性是稳的。
                `hit` 恒为 1、`unverified` 恒为 0，两个都照实写 ——
                让"这里是 0 因为没验过"和"这里是 0 因为没写钩子"能分开。
            */
            data-tv-ai-hits={ai.verified.hits}
            className={"shrink-0 rounded px-1 text-[10px] font-medium " + aiBadge.cls}
            title={aiBadge.hint}
          >
            {aiBadge.text}
          </span>
        ) : null}
        {/*
          模板那一行不显示 CSS 探针结论：探针验的是"这条 CSS 能不能
          唯一命中这个元素"，而模板的命运由它自己的「验证」按钮决定
          （集合命中数 + 正则过滤）。把两套结论混在一行，
          会让人以为"绿勾 = 模板可用"。
        */}
        {isTpl ? (
          /*
            ★ 这里原来是一个「整族」小徽章，用户要求**去掉**：
              它跟"是不是选中"没有关系，却占着右上角最显眼的位置，
              而真正找不到的按钮（改表达式 / 移除）反而缩在下面。
              现在这个位置留给「删除」，身份提示交给标题行的 `why`
              （`模板 · 覆盖整族（…）`）和选中边框。
          */
          null
        ) : pr ? (
          <span
            data-tv-probe={pr.state}
            className={
              "shrink-0 rounded px-1 text-[10px] font-medium " + PROBE_LABEL[pr.state].cls
            }
            title={PROBE_LABEL[pr.state].hint}
          >
            {PROBE_LABEL[pr.state].text}
          </span>
        ) : null}
      </span>
      {/*
        ★ 选中对勾**绝对定位到右上角**（用户要求），不再作为 flex 子项排队。

          原来它在徽章行末尾，是一个 10px 的 flex 项 + 4px gap —— 等于从
          本该给徽章和文字的空间里硬切走 14px，而这 14px 在 296px 的面板里
          正好够再放一个短徽章。移到角落之后：
          · 徽章行少一个占位项，`multi` 时更容易一行放完；
          · 「有没有选中」变成**位置信号**（右上角），扫视时不必读到行尾；
          · 边框 + 背景已经表达了选中（`border-primary/60 bg-primary/10`），
            对勾是强化，不是唯一依据 —— 所以脱出文档流不会丢失信息。

        ★ 模板行**不画**这个对勾：它的右上角被「删除」按钮占着
          （见上面模板分支的注释：那个位置是特意留给删除的）。
          两者都往右上角挤会叠在一起，而模板行的选中已有边框表达。
      */}
      {on && !isTpl ? (
        <Check
          data-tv-candidate-check="1"
          className="pointer-events-none absolute right-1 top-1 h-2.5 w-2.5 text-primary"
        />
      ) : null}
      {/*
        ★ `why` 单独占一行（原来是塞在徽章行末尾用 `truncate` 截断）。
          面板只有 296px 宽，一行里先排「70 / AI / 唯一命中」三个徽章之后，
          剩下给 `why` 的空间不到 100px —— 那句模型原话（"目标 span 自身
          无属性，唯一可选…"）只能露出几个字，等于没写。
          换行后 `why` 拿到整行宽度，两行文字读得完，比一行全截断有用。
        ★ 用 `leading-snug` 而不是 `truncate`：这里是**要读**的说明，
          不是可以一眼扫过的标签。真长到 3 行也照实展开，不藏。
      */}
      {c.why ? (
        <span
          data-tv-candidate-why="1"
          className="mt-0.5 block text-[10px] leading-snug text-faint-foreground"
        >
          {c.why}
        </span>
      ) : null}
      {showExpression ? (
        <span className="mono mt-0.5 block break-all text-[10px] leading-relaxed text-foreground/90 select-all">
          {/* ★ 模板行显示的是**表达式**，不是它的稳定标识（标识是内部用的）。 */}
          {isTpl
            ? ((c as { display?: string }).display ?? c.locator)
            : ai && !ai.selector
              ? "（没有候选：selector 留空）"
              : c.locator}
        </span>
      ) : null}
    </>
    );
  };

  return (
    <div className="mb-2">
      <div className="mb-1 flex items-baseline gap-1 text-2xs text-faint-foreground">
        <span>定位（选一条）</span>
        <span className="flex-1" />
        {cands.length > 1 ? (
          <span className="text-[10px] text-faint-foreground/70">{cands.length} 条备选</span>
        ) : null}
      </div>

      {cands.length === 0 ? (
        <div
          data-tv-candidates-empty="1"
          className="rounded border border-dashed border-border px-1.5 py-1 text-[10px] leading-snug text-faint-foreground"
        >
          {emptyNote}
        </div>
      ) : (
        <div className="space-y-1">
          {cands.map((c, i) => {
            const on = c.locator === picked;
            const pr = probeOf(c.locator);
            const isTpl = c.basis === "template";
            /*
              ★ AI 的 `unverified` 行 `selector` 是空的 —— 它没有可用定位，
                不能点选（选中它等于把资产清空）。仍然显示（"模型没给出候选"
                这件事必须看得见），但不可点。
            */
            const ai = (c as MergedCandidate).ai;
            const selectable = !(ai && !ai.selector);

            /*
              ★ 模板行**不能**整体是个 `<button>`：选中后它要在原地展开
                编辑器（input/textarea/按钮）。`<button>` 里套 `<input>`
                是非法嵌套，浏览器会把 DOM 拆开、事件也会乱。
                所以模板行是 div，标题区才是 button。
            */
            if (isTpl) {
              const editing =
                templateExprDraft !== null && templateExprDraft !== undefined;
              return (
                <div
                  key={c.locator}
                  data-tv-candidate={i}
                  data-tv-candidate-active={on ? "1" : "0"}
                  data-tv-candidate-template="1"
                  className={
                    "rounded border transition-colors " +
                    (on ? "border-primary/60 bg-primary/10" : "border-border bg-background/40")
                  }
                >
                  {/*
                    ★ 卡片顶部：标题行 + 右上角操作。
                      · 右上角 = 「删除」（用户要求：**替掉**那个「整族」徽章）。
                        原来删除按钮在变量区标题行里，和「改表达式」一起
                        又小又深，用户的原话是「不明显，有时候找不到」。
                      · 「整族」身份提示去掉后，靠 `why` 文本
                        （`模板 · 覆盖整族（…）`）和选中边框区分。
                  */}
                  <div className="flex items-start gap-1">
                    <button
                      type="button"
                      onClick={() => onPickCandidate?.(c)}
                      title={on ? "当前使用的就是这一条" : "改用这一条（集合定位）"}
                      className="min-w-0 flex-1 px-1.5 py-1 text-left hover:bg-primary/5"
                    >
                      {rowBody(c, on, true, null, false)}
                    </button>
                    {onClearTemplate ? (
                      <button
                        type="button"
                        data-tv-template-clear="1"
                        onClick={(e) => {
                          e.stopPropagation();
                          onClearTemplate?.();
                        }}
                        title="删除这条模板（退回只代表一个元素）"
                        className="mt-1 mr-1 shrink-0 rounded border border-border px-1 py-0.5 text-[10px] text-muted-foreground hover:border-danger/60 hover:bg-danger/10 hover:text-danger"
                      >
                        删除
                      </button>
                    ) : null}
                  </div>

                  {/*
                    ★★ 表达式区：**展示态与编辑态在同一个位置**（用户第 3 点）。

                      上一版是：上面只读显示表达式，下面再放一个「改表达式」
                      按钮；点下去才在**下面另起**一个 textarea。于是同一串
                      表达式在屏幕上同时以两种形态出现两遍，人还得自己比对
                      "我改的是不是上面那条"。用户的原话：
                      「点击修改表达式是不是应该将 收起变量上方的文本区域
                        修改为 输入框样式？？这样就不需要显示两遍了？」

                      现在：不在编辑 → 这里就是那行表达式（可点，进入编辑）；
                      在编辑 → 这里就是 textarea。同一个位置，只有一份。
                  */}
                  <div className="flex items-start gap-1 px-1.5 pb-1" data-tv-template-expression="1">
                    {editing ? (
                      <textarea
                        autoFocus
                        value={templateExprDraft}
                        onChange={(e) => onTemplateExprChange?.(e.target.value)}
                        onBlur={() => onTemplateExprCommit?.()}
                        rows={2}
                        data-tv-template-expression-input="1"
                        className="mono w-full resize-y rounded border border-input bg-background/60 px-1.5 py-1 text-[10px] leading-relaxed text-foreground focus-visible:border-primary"
                      />
                    ) : (
                      <>
                        <button
                          type="button"
                          data-tv-template-expression-edit="1"
                          onClick={() => onTemplateExprEdit?.()}
                          title="点一下改这条表达式"
                          className="mono min-w-0 flex-1 break-all rounded border border-transparent px-0.5 py-0.5 text-left text-[10px] leading-relaxed text-foreground/90 select-all hover:border-border hover:bg-accent/60"
                        >
                          {(c as { display?: string }).display ?? c.locator}
                        </button>
                        {/*
                          ★ 光靠"表达式本身可点"是不够的 —— 它长得像一行只读文本，
                            用户的原话正是「修改表达式按钮不明显，有时候找不到」。
                            所以在行尾常驻一个小铅笔：它**也是**进入编辑的入口，
                            但作用是让"这里能改"这件事看得见。
                        */}
                        <button
                          type="button"
                          data-tv-template-expression-pencil="1"
                          onClick={() => onTemplateExprEdit?.()}
                          title="改这条表达式"
                          aria-label="改表达式"
                          className="mt-0.5 shrink-0 rounded border border-border px-1 py-0.5 text-muted-foreground hover:bg-accent hover:text-foreground"
                        >
                          <Pencil className="h-2.5 w-2.5" />
                        </button>
                      </>
                    )}
                  </div>

                  {/*
                    ★ 用户第 1 点：这里要有一条**横线**。

                      「收起变量」按钮原来光秃秃地贴在卡片边缘，看着像一段
                      普通文字而不是按钮。加一条上边框把它和上面的表达式区
                      分开，它才看得出是一个可点条目。
                  */}
                  {onToggleTemplateEditor ? (
                    <div className="border-t border-border/60 px-1.5">
                      <button
                        type="button"
                        data-tv-template-collapse="1"
                        data-tv-template-open={templateEditorOpen ? "1" : "0"}
                        onClick={(e) => {
                          e.stopPropagation();
                          onToggleTemplateEditor();
                        }}
                        className="flex w-full items-center gap-1 py-1 text-[10px] text-faint-foreground hover:text-foreground"
                        title={templateEditorOpen ? "收起变量区（不影响这条定位）" : "展开变量区"}
                      >
                        {templateEditorOpen ? "收起变量 ▴" : "展开变量 ▾"}
                      </button>
                    </div>
                  ) : null}
                  {/*
                    ★★ 展开与否 = **独立状态**，不跟"是否选中"绑定。

                      用户第 1 点：「这个自定义的定位不需要在我点击切换到其他
                      定位后自动收起」。上一版用 `on`（选中态）控制展开，
                      于是点一下别的候选，正在编辑的变量区就整块消失，
                      再切回来还得重新找。

                      现在默认展开、切走也不收；只有点「收起/展开」才变。
                      候选被选中只影响**高亮与保存提交**，不影响这块的可见性。
                  */}
                  {templateEditorOpen && renderTemplateEditor ? (
                    <div className="border-t border-border/60 px-1.5 pt-1.5 pb-1.5">
                      {renderTemplateEditor()}
                    </div>
                  ) : null}
                </div>
              );
            }

            return (
              <button
                key={c.locator}
                type="button"
                data-tv-candidate={i}
                data-tv-candidate-active={on ? "1" : "0"}
                data-tv-candidate-template="0"
                data-tv-candidate-probe={pr?.state ?? ""}
                data-tv-candidate-ai={ai ? ai.verified.status : ""}
                disabled={!selectable}
                onClick={() => onPickCandidate?.(c)}
                title={
                  !selectable
                    ? "这条没有可用 selector（模型没给出候选），不能选用"
                    : pr
                      ? PROBE_LABEL[pr.state].hint
                      : ai
                        ? ai.ai_why || c.why
                        : c.why
                }
                className={
                  // ★ `relative` 是给右上角对勾用的定位上下文（`absolute` 需要它）。
                  "relative block w-full rounded border px-1.5 py-1 text-left transition-colors " +
                  (on
                    ? "border-primary/60 bg-primary/10"
                    : "border-border bg-background/40 hover:bg-accent/60") +
                  // ★ 不可选的 AI 行（无 selector）压暗，但**仍然可读** —— 它是在说
                  //   "模型没给出候选"，压到看不见就等于隐瞒了一条结论。
                  (selectable ? "" : " cursor-not-allowed opacity-60 hover:bg-background/40")
                }
              >
                {rowBody(c, on, false, pr)}
              </button>
            );
          })}
        </div>
      )}

      {/*
        ★ 一条都没验出来 / 全部失败时，必须有一句话解释。
          「候选列表下面空空如也」和「验过了、都没问题」在界面上
          长得一样，而它们是完全相反的结论。
      */}
      {probeResults && probeResults.length > 0 && probeResults.every((r) => r.state !== "ok") ? (
        <p
          data-tv-probe-allbad="1"
          className="mt-1 rounded bg-danger/10 px-1.5 py-1 text-[10px] leading-snug text-danger"
        >
          这几条候选**没有一条**在当前页面唯一命中这个元素 ——
          直接拿去做自动化会指错地方。这个元素需要重新采集。
        </p>
      ) : null}

      {/*
        ★ 身份 selector 单独一节，不和候选混在一起。
          它不是"一条更差的候选"，而是**另一种职责**：描框与框↔行对照。
          混进候选列表会让人以为"选它就能保存"，而它保存出去别人用不了。

        ★ 也说清探针的基准是谁：候选是拿这条找出来的元素去比的。
          不说的话，人无法判断"绿勾"到底是"和什么比出来的绿勾"。
      */}
      <div className="mt-1.5 rounded border border-dashed border-border px-1.5 py-1">
        <div className="text-[10px] leading-snug text-faint-foreground/80">
          身份 selector · 只用于描框与「框 ↔ 列表行」对照
        </div>
        <div className="mono mt-0.5 break-all text-[10px] leading-relaxed text-muted-foreground select-all">
          {identitySelector}
        </div>
        {/*
          ★ T6-8 的**落盘证据**必须看得见：这条资产是"从 AI 候选采纳"的。
            只写进 `locators.json` 而不显示，人无法核对它到底有没有存对 ——
            而这个字段正是"下次别再为同一元素花钱"的唯一依据。
        */}
        {adoptedFromAi ? (
          <div
            data-tv-adopted-from-ai="1"
            className="mt-1 rounded bg-primary/10 px-1 py-0.5 text-[10px] leading-snug text-primary"
            title="这条定位已写入 locators.json 的 from_ai 标记；「AI 生成」会跳过它，不再重复分析"
          >
            来自 AI 候选（已落盘 `from_ai`）
          </div>
        ) : null}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// 模板 / 变量（已保存行与未保存行共用同一套）
// ---------------------------------------------------------------------------

/*
  ★ 这里原本有两个 `SELECT_CLS` / `OPTION_CLS` 常量，给模板区的两个 `<select>`
    兜「深色主题下展开的选项白底白字」。取值位置改成从表达式推导之后，
    模板区**不再有 select**，常量随之删除。

    但这个坑没有消失：展开的选项列表由操作系统绘制，会用系统默认底色（浅色），
    而 `text-foreground` 在深色主题下是浅色字。以后在本文件里加回任何
    `<select>`，必须**显式**给 `bg-card text-foreground`，并且 `<option>` 上
    要再给一次（Chromium on Windows 不继承 select 的背景到选项上）。
*/

/**
 * 变量标识固定是 `name`。
 *
 * ★ 为什么不做成可编辑：一个模板只支持**一个**变量（多变量的表达式推导、
 *   绑定、探针会立刻变成另一套复杂度），而唯一那个变量叫什么名字，对表达式
 *   求值毫无影响 —— 让人改它只会制造"表达式里写的和表头显示的不是同一个"
 *   这类不可能自查的错误。界面上要区分的语义放在「变量名称」里。
 */
const VAR_TOKEN = "{{name}}";

/**
 * 空的变量定义。
 *
 * ★ `pattern` 默认留空 —— **不用 `.+`**。
 *
 *   用户原话：「变量值禁止使用 .+，这个匹配范围太广了」。`.+` 能匹配任何
 *   非空串，等于不筛，却让人以为"我设了正则"。留空 = **明确的不筛**，
 *   界面上会显示「不按值过滤，整族都算命中」，人一眼看得见这个事实。
 *
 * ★ 想要一条真的能筛的正则，用卡片上的「按本页取值生成」按钮 ——
 *   它从眼前这一族真实取值里推（同前缀+数字 / 同形状 / 精确列举），
 *   推不出来就明说推不出来，**绝不退回一条万能正则**。
 */
function emptyVariable(): TemplateVariable {
  return { name: "name", desc: "name", pattern: "" };
}

/** 空的模板：给一条 XPath 文本谓词起步（本归档文件名是纯文本节点）。 */
function emptyTemplate(): TemplateFields {
  return {
    expression: `//div[normalize-space()="${VAR_TOKEN}"]`,
    base: "//div",
    syntax: "xpath",
    variable: emptyVariable(),
  };
}

function fromSuggestion(s: TemplateSuggestion): TemplateFields {
  return {
    expression: s.expression,
    base: s.base,
    syntax: s.syntax,
    variable: {
      ...s.variable,
      // 变量名默认就是 `{{}}` 里那个名字。
      desc: s.variable.desc || s.variable.name,
      // ★ 正则**不补默认值**。用户明确禁止 `.+`（匹配范围太广），而
      //   建议器给的 pattern 是从真实取值推的窄正则；它为空就说明**推不出来**，
      //   那就诚实地留空（= 不按值过滤），由人点「按本页取值生成」或手填。
      //   绝不能在这里偷偷塞一条万能正则去"填满空框"。
      pattern: s.variable.pattern || "",
    },
  };
}

/**
 * 「模板 / 变量」——把一批同模板、只有名字不同的元素沉淀成**一条**资产。
 *
 * ★ 布局只有四行（用户明确要求的最小形态）：
 *     ① 元素定位表达式  ② 变量名称 + 正则  ③ 验证按钮  ④ 验证结果
 *   上一版铺了 8 个字段（绑定方式 / 取值 / 标识 / 从哪个节点取 / 取什么 /
 *   属性名 / 取值节点选择器 / 派生 base），其中 6 个是**冗余**：
 *   · 「文本还是属性」「从哪取」表达式自己已经说清楚了
 *     （`[normalize-space()="{{name}}"]` vs `[@title="{{name}}"]`）；
 *   · 唯一真源是表达式，把派生结果再摊成一堆可编辑字段只会互相打脸。
 *   所以删掉它们，改成**由表达式反推取值位置**（`deriveValueExpr`）。
 *
 * ★ 只保留正则：这个功能就是用来匹配多个的。留一个"等于某个值"，等于给
 *   "定位一个元素"开第二条路（已经有了 `selector`）。
 *
 * ★ 已保存 / 未保存共用此节：两者填的是同样的字段，另写一份必然有一处漏改。
 * ★ 探针由**按钮触发**（不在每次按键上跑 6.8MB 文档），并标明验的是哪份快照。
 * ★ `readOnly`（对比视图）整节只读、不跑探针。
 */
function TemplateSection({
  value,
  onChange,
  readOnly,
  archiveKey,
  doc,
  onProbe,
}: {
  value: TemplateFields | null;
  onChange: (v: TemplateFields | null) => void;
  readOnly?: boolean;
  archiveKey?: string;
  /** 当前快照的 iframe 文档；由调用方给（这个面板刻意不碰 DOM）。 */
  doc?: Document | null;
  /** 集合探针回执（画家族框用），由调用方按同一份 doc 现算。 */
  onProbe?: (r: { fields: TemplateFields; probe: TemplateProbe }) => void;
}) {
  const [probing, setProbing] = useState(false);
  const [localProbe, setLocalProbe] = useState<TemplateProbe | null>(null);

  const composed = useMemo(
    () => (value ? composeTemplate(value.expression, value.variable) : null),
    [value?.expression, value?.variable],
  );

  /**
   * 换选中项 / 模板字段变了 → 清掉旧结论，绝不把上一条的结论挂到这一条上。
   *
   * ★ 清完立刻**自动重验一次**（下面那个 effect）：用户第 2 点问的是
   *   「这个是多匹配的，但似乎没有按照多元素匹配的逻辑走」—— 实测探针
   *   本身是对的（点一下「验证」就能画出 10 个框），问题是**没点就什么都
   *   不画**，于是一条"覆盖整族"的定位看起来和单元素定位一模一样。
   */
  useEffect(() => {
    setLocalProbe(null);
  }, [value?.expression, value?.variable.desc, value?.variable.pattern, archiveKey]);

  const patch = (part: Partial<TemplateFields>) => {
    if (!value) return;
    onChange({ ...value, ...part });
  };
  const patchVar = (part: Partial<TemplateVariable>) => {
    if (!value) return;
    patch({ variable: { ...value.variable, ...part } });
  };

  if (value === null) {
    return (
      <div className="mb-2 rounded border border-dashed border-border px-1.5 py-1.5">
        <div className="mb-1 flex items-center gap-1">
          <span className="text-2xs text-faint-foreground">模板 / 变量（可选）</span>
          <span className="flex-1" />
          {readOnly ? null : (
            <button
              type="button"
              data-tv-template-enable="1"
              onClick={() => onChange(emptyTemplate())}
              className="rounded border border-border px-1 py-0.5 text-[10px] text-muted-foreground hover:bg-accent"
              title="这批元素来自同一个模板，只是文件名不同 —— 加一个变量一次覆盖整族"
            >
              + 加变量
            </button>
          )}
        </div>
        <p className="text-[10px] leading-snug text-faint-foreground/80">
          这一条只代表一个元素。若一屏里有一批同模板行（V11 / V9 / V8…），可以把名字变成变量，
          用一条表达式覆盖整族。
        </p>
      </div>
    );
  }

  const runProbe = () => {
    if (!value || !doc) {
      setLocalProbe({
        state: "unsupported", visible: 0, total: 0, selected: 0, values: [],
        unreadable: 0, why: "读不到这份快照的 iframe 文档（可能跨源）", concrete: [],
        capped: false, valueExpr: "",
      });
      return;
    }
    setProbing(true);
    // 让按钮的 loading 先渲染出来，再跑同步求值（大文档上会占一帧）
    window.setTimeout(() => {
      /*
        ★ 必须把**派生出来**的 base/syntax 喂给探针，不能用 `value.base`。

          `value.base` 是**上一次保存时**持久化的值。人在输入框里改表达式时，
          base 还没重新派生 —— 拿旧 base 求值，探针会报"集合里有 0 个值"，
          看起来像"这个模板不成立"，而真相是它拿错了选择器。
          实测踩到：把表达式改成 `div.file-name[title="{{name}}"]`，
          探针仍用旧的 base `//a`，于是只看见 2 个节点、0 个值。
      */
      const effective: TemplateFields =
        composed && composed.ok
          ? { ...value, base: composed.base, syntax: composed.syntax }
          : value;
      const r = probeTemplate(doc, effective);
      setLocalProbe(r);
      setProbing(false);
      onProbe?.({ fields: effective, probe: r });
    }, 0);
  };

  /**
   * 正则 / 表达式只要有一个不成立，就禁用验证。
   *
   * ★ 不再要求「正则非空」：正则留空是**合法状态**（不额外过滤、整族都算
   *   命中）。上一版这里要求非空，而新建模板的正则默认是空的 ——
   *   于是按钮永远灰着，用户的原话是「我点击不了验证」。
   *   现在只要表达式成立就能验。
   */
  const canProbe = !!composed?.ok && !probing;

  /**
   * 自动验一次 —— 用户第 2 点的正解。
   *
   * ★ 问题不是"多元素逻辑没接上"，而是**要先点一下「验证」才接上**。
   *   实测（`scripts/_repro_multi.py`）：打开这条已保存的模板定位后
   *   `family=0`；点一下「验证」立刻变成 `family=10, badge=×10`。
   *   也就是说探针、`markTemplateSet`、整族选中全都是通的 —— 缺的只是
   *   "打开就该看见"这一步。用户的截图正是打开后的状态：一条标着
   *   「模板 · 覆盖整族」的定位，画布上只有一个框，看起来和单元素定位一样。
   *
   * ★ 为什么现在敢自动跑（有依据，不是赌）：真实归档（6.8MB）上实测
   *   `probeTemplate` **平均 1.3ms**（首次 4ms，之后 0.4–0.8ms），集合求值
   *   0.1ms。这个量级放进 effect 不会掉帧。
   *   —— 当年"必须手点"的理由是"不在每次按键上跑 6.8MB 文档"，
   *   那条依然成立：这里**不是每次按键**，而是在 `expression`/`pattern`/
   *   `archiveKey` **稳定之后**跑一次。
   *
   * ★ 依赖只用这几个值（不是整个 `value` 对象）：`value` 每次 patch 都是新对象，
   *   进依赖会在打字过程中反复触发。`tag/dirty` 之类的状态变化也不该重验。
   *
   * ★ `doc` 就绪之前不跑（首帧是 null），文档 load 之后会再触发一次。
   */
  const autoProbeSig = [
    value?.expression ?? "",
    value?.variable.desc ?? "",
    value?.variable.pattern ?? "",
    archiveKey ?? "",
  ].join("\u0000");
  const didAutoProbe = useRef<string>("");
  useEffect(() => {
    if (!value || !doc || !composed?.ok) return;
    // 同一个签名只自动验一次：手动点「验证」仍然可以再验（runProbe 不受限）
    if (didAutoProbe.current === autoProbeSig) return;
    const effective: TemplateFields = {
      ...value,
      base: composed.base,
      syntax: composed.syntax,
    };
    /*
      ★ 推迟一帧：这个 effect 可能紧跟在一次大文档的 DOM 变更后面跑，
        同步求值会和渲染抢同一帧。`setTimeout(0)` 让首屏先出来。
      ★ 不做 `setProbing(true)`：自动验不该让按钮闪成「验证中…」，
        那是给**人的动作**准备的反馈；这里没有人在等。
    */
    const t = window.setTimeout(() => {
      /*
        ★★ 「验过了」这条标记必须写在**定时器里面**，不能写在 effect 里。

           React 严格模式下 effect 会 mount → cleanup → mount 跑两遍：
           写在 effect 里时，第一遍就记下了签名，cleanup 把定时器取消，
           第二遍看到签名已记录直接 return —— **探针永远不会执行**。
           实测就是这个：界面上 `probeState` 恒为 null、家族框恒为 0，
           而手动点「验证」一切正常，看起来像"多元素逻辑没接上"。
      */
      didAutoProbe.current = autoProbeSig;
      const r = probeTemplate(doc, effective);
      setLocalProbe(r);
      onProbe?.({ fields: effective, probe: r });
    }, 0);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoProbeSig, doc, composed?.ok]);

  /**
   * 「这次命中是不是假成功」的诊断。
   *
   * ★ 用**探针自己算出的 base**（派生值）和它算出的取值一起判断，不看
   *   `value.base` —— 后者可能是上一次保存的旧值，拿它诊断会指错方向。
   * ★ 只在真的验过（`localProbe` 有结论）之后才算：没验就提示"集合太宽"
   *   是凭空指责。
   */
  const baseDiag = useMemo(() => {
    if (!localProbe || !composed?.ok) return null;
    return diagnoseBase(composed.base, localProbe.values);
  }, [localProbe, composed?.ok, composed?.ok ? composed.base : ""]);

  /**
   * 「一个都没选中」到底是**集合**的问题还是**正则**的问题。
   *
   * ★ 用户第 5 点就是这个：换成正确的 class 锚点之后报「没选中任何实例」，
   *   看上去像"表达式没有匹配到元素"。实测两件事分别是：
   *   · 集合是好的 —— 取到了 11 个纯文本取值（文件名 / V11 / V9 …）；
   *   · 正则 `>([^<]*)` 想匹配"标签之间的内容"，而取值是纯文本，永远没有 `<`/`>`。
   *   笼统地说「没选中任何实例」会把人指向 base，改对了反而更糊涂。
   */
  const patternDiag = useMemo(() => {
    if (!localProbe) return null;
    return diagnosePattern(value?.variable.pattern ?? "", localProbe.values);
  }, [localProbe, value?.variable.pattern]);

  /**
   * 「按本页取值生成」：从这一族在**当前快照**上的真实取值推一条正则。
   *
   * ★ 为什么不自动填：用户明确禁止 `.+`。自动填一条"看起来能筛"的正则比
   *   留空更危险 —— 人会以为筛过了。所以这是**显式动作**。
   * ★ 取值来源是**真实 DOM**（`probeTemplate` 已经算好的 `values`），
   *   不是我们编的样例。推不出来就如实说推不出来，绝不退回万能正则。
   */
  const [genBusy, setGenBusy] = useState(false);
  const [genNote, setGenNote] = useState<{ text: string; cls: string } | null>(null);
  const runGenPattern = () => {
    if (!value || !doc || !composed?.ok) return;
    setGenBusy(true);
    setGenNote(null);
    window.setTimeout(() => {
      const effective: TemplateFields = {
        ...value,
        base: composed.base,
        syntax: composed.syntax,
      };
      // 用"不筛"的探针拿到整族真实取值（pattern 置空 = 全收）
      const raw = probeTemplate(doc, {
        ...effective,
        variable: { ...value.variable, pattern: "" },
      });
      setGenBusy(false);
      if (raw.state !== "set" || raw.values.length === 0) {
        setGenNote({
          text: raw.state === "unsupported"
            ? "读不到这一族的取值，无法生成"
            : "这一族没有可用的取值，无法生成",
          cls: "text-faint-foreground",
        });
        return;
      }
      const gen = suggestPatternFor(raw.values);
      if (!gen) {
        setGenNote({ text: "取不出能泛化的形态，请手填", cls: "text-faint-foreground" });
        return;
      }
      patchVar({ pattern: gen });
      setGenNote({
        text: isLiteralOnly(gen)
          ? `已按 ${raw.values.length} 个真实取值生成（仅本页有效）`
          : `已按 ${raw.values.length} 个真实取值生成的泛化式`,
        cls: isLiteralOnly(gen) ? "text-warning" : "text-success",
      });
    }, 0);
  };

  return (
    <div data-tv-template-editor="1">
      <div className="mb-1.5 flex items-center gap-1">
        <span className="text-2xs font-medium text-primary">变量</span>
        <span data-tv-template-badge="1" className="rounded bg-primary/15 px-1 text-[10px] text-primary">模板</span>
      </div>

      {/*
        ★ 这里**不再有**「元素定位表达式」输入框。

          它就在上面这张候选卡片里（同一行就在头顶），再放一个 textarea 等于
          同一串表达式在界面上出现两遍，人得先判断"这两个说的是不是同一件事"。
          用户的原话是「这俩是不是可以合在一起？」—— 它们本来就是同一件事。
          表达式改成在卡片标题里直接点「改」进入编辑（见 `LocatorCandidates`）。
      */}

      {/* ② 变量名称 + 正则（同一行，左侧语义 / 右侧匹配规则） */}
      <div className="mt-1.5 grid grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)] gap-1 text-2xs text-faint-foreground">
        <label className="block">
          变量名称
          <input
            value={value.variable.desc}
            onChange={(e) => patchVar({ desc: e.target.value })}
            readOnly={readOnly}
            // ★ 留空 = 用 `{{}}` 里那个变量名（用户要求）。所以占位符显示
            //   实际会生效的值，而不是一句空话。
            placeholder={composed?.ok ? composed.token : "name"}
            data-tv-var-desc="1"
            className="mt-0.5 h-6 w-full rounded border border-input bg-transparent px-1 text-[10px] text-foreground placeholder:text-faint-foreground/60 focus-visible:border-primary read-only:opacity-70"
          />
        </label>
        <label className="block">
          正则表达式
          <input
            value={value.variable.pattern}
            onChange={(e) => patchVar({ pattern: e.target.value })}
            readOnly={readOnly}
            placeholder="留空 = 不按值过滤"
            data-tv-var-pattern="1"
            className="mono mt-0.5 h-6 w-full rounded border border-input bg-transparent px-1 text-[10px] text-foreground placeholder:text-faint-foreground/60 focus-visible:border-primary read-only:opacity-70"
          />
        </label>
      </div>

      {/*
        正则的**生成入口**。
        ★ 为什么不自动填一条：用户明确禁止 `.+`（匹配范围太广）。自动填
          一条"看起来能筛"的正则，比留空更危险 —— 人会以为筛过了。
          所以做成**显式动作**：点它，从眼前这一族**真实取值**里推一条；
          推成什么样、是不是只锁死在这一页，都在下面标出来。
      */}
      {readOnly ? null : (
        <div className="mt-1 flex items-center gap-1">
          <button
            type="button"
            data-tv-var-genpattern="1"
            disabled={!doc || !composed?.ok || genBusy}
            onClick={runGenPattern}
            className="rounded border border-border px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-accent disabled:opacity-40"
            title="从这一族在当前快照上的真实取值里推一条正则（不猜语义）"
          >
            {genBusy ? "读取中…" : "按本页取值生成"}
          </button>
          {genNote ? (
            <span
              data-tv-var-genpattern-note="1"
              className={"text-[10px] leading-snug " + genNote.cls}
            >
              {genNote.text}
            </span>
          ) : null}
        </div>
      )}

      {/*
        ★ 只锁死在这一页的正则必须**当场标出来**。

          实测（真实归档 10 个 file-name 值）：
            `^V\d+$`     命中 5/10，但**换一页仍然成立**（真泛化）
            精确列举     命中 10/10，但**换一批文件立刻漏选**（会过期的正确）
          两者在界面上都显示「命中 N 个」，不标注的话人会拿后者当长期资产。
      */}
      {value.variable.pattern.trim() && isLiteralOnly(value.variable.pattern) ? (
        <div
          data-tv-var-literal-only="1"
          className="mt-1 rounded bg-warning/10 px-1 py-0.5 text-[10px] leading-snug text-warning"
        >
          这条正则**只包含当前页的字面值** —— 换一页 / 新增文件就会漏选。
          想长期用，请改写成能泛化的形态（如 <span className="mono">^V\d+$</span>）。
        </div>
      ) : null}

      {/*
        ★ 取值位置必须显示出来，但**不给可编辑控件**：它由表达式决定。

          删掉 kind/from/descendant 之后，"正则拿哪个字符串去比"完全由
          `deriveValueExpr` 从表达式反推。不显示的话，人只能靠猜 ——
          而猜错的表现是「验证通过但圈错了元素」，很难自查。
      */}
      {composed?.ok && composed.valueExpr ? (
        <div className="mt-1 text-[10px] leading-snug text-faint-foreground/80">
          正则匹配的是{" "}
          <span className="mono text-foreground/90" data-tv-template-value-expr="1">
            {composed.valueExpr}
          </span>
          <span className="text-faint-foreground/60">（从表达式谓词里推出来的，改了表达式它就跟着变）</span>
        </div>
      ) : null}

      {/* ③ 验证按钮 */}
      {readOnly ? null : (
        <div className="mt-1.5 flex items-center gap-1">
          <button
            type="button"
            data-tv-template-probe="1"
            disabled={!canProbe}
            onClick={runProbe}
            className="rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
            title={
              !composed?.ok
                ? composed?.error
                : !value.variable.pattern.trim()
                  ? "先填正则"
                  : "在当前快照上验一遍：这一族到底命中了谁"
            }
          >
            {probing ? "验证中…" : "验证"}
          </button>
          <span className="text-[10px] text-faint-foreground">
            {archiveKey ? `在 ${archiveKey.slice(0, 8)}… 上验` : "当前快照"}
          </span>
        </div>
      )}

      {/* ④ 验证结果 */}
      {localProbe ? (
        <div
          data-tv-template-probe-state={localProbe.state}
          data-tv-template-probe-selected={localProbe.selected}
          className={
            "mt-1 rounded px-1.5 py-1 text-[10px] leading-snug " +
            (localProbe.state === "set"
              ? "bg-success/10 text-success"
              : localProbe.state === "unsupported"
                ? "bg-warning/10 text-warning"
                : "bg-accent text-muted-foreground")
          }
        >
          {/*
            ★ 主结论只在这里说**一次**。上一版标题行写「命中 N 个可见实例（共 M
              个节点，可见 K 个）」，紧接着 `why` 又把同一句话重复了一遍 ——
              因为 `probeTemplate.why` 的第一句就是它。一段话写两遍，读起来像
              刷屏，也让人怀疑是不是两个不同的数。现在 `why` 只放补充信息。
          */}
          <div className="font-medium" data-tv-template-probe-title="1">
            {localProbe.state === "set"
              ? `命中 ${localProbe.selected} 个可见定位`
              : localProbe.state === "unsupported"
                ? "判不了"
                : "没选中任何实例"}
          </div>
          {/*
            ★★ 「命中 N 个」可能是**假成功**：集合选错了也会命中。

              实测（用户截图）：`//div` + `>([^<]*)` 报「命中 8 个」，看着成了，
              但那 8 个全是**容器 div**（main-wrapper / page-right / micro-content），
              它们的 `normalize-space()` 是整棵子树的拼接文本（**62 万字符**），
              里面混着 `<style>` 的 CSS 源码，`>` 自然匹配得到。
              而真正想要的 `div.file-name` 那 11 个**一个都没被选中**。

              所以命中后必须再查一次「集合本身是否干净」——不干净就当场说清，
              否则「命中 8 个 + 画了 8 个框」看起来完全像成功。
          */}
          {localProbe.state === "set" && baseDiag?.tooWide ? (
            <div
              data-tv-template-base-wide="1"
              className="mt-1 rounded bg-warning/15 px-1 py-0.5 text-[10px] leading-snug text-warning"
            >
              {baseDiag.hint}
            </div>
          ) : null}
          {/*
            ★★ 用户第 5 点：「按照你给的这条 base 没有匹配到元素」。

              实测结论和那种读法**相反**：base 是好的（这一族 11 个元素都取到了
              纯文本取值），真正不匹配的是那条正则 —— `>([^<]*)` 匹配的是
              "标签之间的内容"，而取值是 `normalize-space()` 的**纯文本**，
              里面永远没有 `<`/`>`。

              只说「没选中任何实例」，人会去改 base；改成正确的反而更糟（还是 0），
              于是彻底迷惑。所以这里必须把「集合没问题、是正则口径不对」说穿。
          */}
          {localProbe.state === "empty" && patternDiag?.hint ? (
            <div
              data-tv-template-pattern-miss="1"
              className="mt-1 rounded bg-warning/15 px-1 py-0.5 text-[10px] leading-snug text-warning"
            >
              {patternDiag.hint}
            </div>
          ) : null}
          {/*
            ★ 用户要求：「下面的内容就不要显示了」。

              原来这里还有两块：
              · `集合里的值：V11 · V9 · V8 …` —— 一整行值，把面板撑得很长；
              · `why` 里的补充说明（"另有 N 个不可见""超过 200 个只展开前 200"）。

              结论行（命中 N 个）已经说明白了；值列表在画布上**看得到**
              （选中/命中的元素就在左边列表里、框也画着），再罗列一遍纯属占地方。
              `why` 里真正还需要的是一句话结论，但它也常常只是重复"命中"，
              所以一并去掉 —— 只保留结论那一行。不可见/取不到值的口径
              仍然由探针内部计算（`unreadable`/`total`），只是不再占界面。
          */}
        </div>
      ) : null}

      {/* 表达式本身不成立 / 推不出取值位置时，如实说，并在保存前拦住 */}
      {composed && !composed.ok ? (
        <div
          data-tv-template-error="1"
          className="mt-1 rounded bg-danger/10 px-1.5 py-1 text-[10px] leading-snug text-danger"
        >
          {composed.error}
        </div>
      ) : null}
      {composed?.ok && !composed.valueExpr ? (
        <div
          data-tv-template-no-value="1"
          className="mt-1 rounded bg-warning/10 px-1.5 py-1 text-[10px] leading-snug text-warning"
        >
          从表达式里推不出变量取哪个值 —— 取值位置要写在命中节点自己的谓词里，
          例如 <span className="mono">[normalize-space()="{VAR_TOKEN}"]</span> 或{" "}
          <span className="mono">[@title="{VAR_TOKEN}"]</span>。现在能保存，但验证会判「判不了」。
        </div>
      ) : null}

      {/* 收益边界 */}
      <p className="mt-1 text-[10px] leading-snug text-faint-foreground/70">
        治列表重排 / 增删行；<b>不治</b> class 整个消失。变量取值只在当前快照现验，不落盘、不自动修复。
      </p>
    </div>
  );
}

/**
 * 「定位详情」——可复用的独立模块。
 *
 * 三个边界同前两个面板：只要数据、只报告意图、不假设位置。
 * 它刻意**不直接调 API**：保存/删除都走 `onSave` / `onDelete`，
 * 这样放进对比视图（只读）或别的地方时不用改它。
 *
 * 编辑态是**本地草稿**：改完点「保存」才提交，"另存"不存在。取消改回服务端的值。
 * 为什么不做"边打字边保存"：定位是一份判断依据，打得半截的 `name` 不该落盘。
 *
 * ★ 原来标题栏是个「启用」复选框。复选框的问题：它看起来像表单字段，
 *   而这个开关的真实语义是"这条定位还要不要参与后续对比"—— 更像"关掉它"，
 *   不是一个勾选项。改成 `×` 图标按钮：点了这条变灰（停用），再点恢复。
 *   真正的删除仍在底部（那是不可逆动作，不该和这个开关长得一样）。
 */
export function LocatorDetailPanel({
  locator,
  staged,
  region,
  readOnly,
  saving,
  onSave,
  onDelete,
  onSaveStaged,
  candidates,
  activeCandidate,
  onPickCandidate,
  probeResults,
  templateDoc,
  archiveKey,
  onTemplateProbe,
  onSuggestTemplate,
  onClose,
  aiCandidates,
  aiAnalyze,
}: {
  locator: PageElement | null;
  /**
   * 一条**还没保存**的采集结果（没有 id）。
   *
   * ★ 和 `locator` 共用这个面板，不是另开一个：未保存的定位和已保存的
   *   定位要填的是同样的三个字段（名称/描述/备注）。另写一个面板的结果必然
   *   是"两处长得像、细节全不一样"，而人分不出"我现在在哪一种里"。
   *   区别只有两处：没有历史字段，按钮是「保存」而不是「保存/删除」，
   *   并且保存的是**这一条**。
   */
  staged?: StagedLocator | null;
  region?: ScopedRegion | null;
  readOnly?: boolean;
  saving?: boolean;
  onSave: (v: {
    name: string;
    desc: string;
    note: string;
    enabled: boolean;
    /** 显式「保存」才带；即时的启用/停用开关不带，避免误清草稿。 */
    template?: TemplateFields | null;
  }) => void;
  onDelete?: (id: string) => void;
  /**
   * **已保存行**的候选（调用方按当前快照现算的）。
   *
   * ★ 为什么由调用方给：算候选要读归档 iframe 的文档，而这个面板刻意
   *   不碰 DOM、不假设位置（它要能被放进对比视图或别处）。
   * ★ `locators.json` 里没有候选 —— 这一轮不动存储契约，
   *   详见 docs/dom-regions.md §6.4.2。
   */
  candidates?: LocatorCandidate[] | null;
  /** 保存未保存行（写库由调用方做）。 */
  onSaveStaged?: (v: {
    name: string;
    desc: string;
    note: string;
    template?: TemplateFields | null;
  }) => void;
  /**
   * 选中的候选（空串 = 第一条）。
   *
   * ★ 选中会**真的去画布上验一遍**（见 `probeResults`），不只是换个高亮：
   *   换高亮等于什么都没验，而人点它就是想确认"这条到底指哪儿"。
   */
  activeCandidate?: string;
  /**
   * 选中的候选变了。
   *
   * ★ 带的是整条候选（不是字符串）：AI 行要在采纳时回传
   *   `ai_suggestion_key` / `identity_sel`（T6-8），光有 locator 字符串
   *   就丢了来源信息。
   */
  onPickCandidate?: (c: LocatorCandidate) => void;
  /**
   * 探针结论，按 `locator` 查。`null` = 还没验完（不显示任何结论）。
   *
   * ★ 没验完时**必须什么都不显示**，不能先给一个"看起来对"的状态：
   *   探针是异步的（等 iframe load），先画个绿勾再改成红叉，
   *   比一直等到有答案更糟。
   */
  probeResults?: ProbeResult[] | null;
  /** 当前快照的 iframe 文档（模板集合探针用；面板本身不碰 DOM）。 */
  templateDoc?: Document | null;
  /** 当前归档 key（探针回执里标明"在哪份快照上验"）。 */
  archiveKey?: string;
  /** 模板集合探针回执（父窗口据此画家族框）。 */
  onTemplateProbe?: (r: { fields: TemplateFields; probe: TemplateProbe }) => void;
  /** 从本块同形状行合成模板建议（存量升级入口）。 */
  onSuggestTemplate?: () => TemplateSuggestion | null;
  /** 关闭这个面板（浮动形态下由容器提供）。 */
  onClose?: () => void;
  /**
   * 这个元素的 **AI 候选**（`items` + `unverified_items` 的并集）。
   *
   * ★ 可选：不给 = 行为与引入 AI 之前**逐字一致**（既有调用点一个都不用改）。
   * ★ 混排而不是另起一块：AI 候选和采集候选是"同一个元素的不同写法"，
   *   分数又是同一套口径（服务端按前端 `confidenceOf()` 的规则重写），
   *   所以它们本来就能放在一起比 —— 见 `lib/ai-candidates.ts`。
   */
  aiCandidates?: AiSuggestionItem[] | null;
  /**
   * 单条 AI 分析的上下文（v3 层级③）。
   *
   * ★ 与 `AiSuggestButton`（层级① 整块）分工不同：
   *   - 整块：一次分析这一块的全部草稿，产出「每个元素一条」。
   *   - 单条：只分析**当前详情栏这一条**，可反复点（`v3 §12.4`：
   *     「单元素（层级③）可重复生成，追求更高稳定性」）。
   * ★ 可选：不给 = 不渲染「AI 识别」按钮，行为与引入之前逐字一致。
   */
  aiAnalyze?: {
    pageKey: string;
    archiveKey: string;
    regionId: string;
    /** 这条定位的身份 selector（草稿用 `staged.selector`，已保存用 `locator.selector`）。 */
    identitySel: string;
    tag?: string;
    text?: string;
    candidates?: Record<string, unknown>[];
    /** 额外禁用（例如模板表达式还没成立）。 */
    disabled?: boolean;
    disabledReason?: string;
    /** 分析结束（成功或失败）都调一次，让调用方刷新候选。 */
    onDone?: (r: AiSuggestResponse | null) => void;
  } | null;
}) {
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [note, setNote] = useState("");
  const [enabled, setEnabled] = useState(true);
  /**
   * 模板是**本地草稿**：和 name/desc/note 一样，点保存才提交。
   *
   * ★ 已保存行从 `locator.template` 初始化；未保存行从 `staged.template_suggestion`
   *   初始化（那份建议是采集时给的预填，`label` 强制留空）。没有就是 null，
   *   **不造一条空模板** —— 界面上凭空出现「模板」标记会让人以为已经存了。
   */
  const [template, setTemplate] = useState<TemplateFields | null>(null);
  useEffect(() => {
    if (staged) {
      setTemplate(staged.template_suggestion ? fromSuggestion(staged.template_suggestion) : null);
    } else {
      setTemplate(locator?.template ?? null);
    }
  }, [locator?.id, locator?.template, staged?.selector, staged?.template_suggestion]);

  /** 从本块同形状行合成一个模板建议（存量升级入口）；失败明说。 */
  const [suggestNote, setSuggestNote] = useState<string | null>(null);
  const handleSuggest = () => {
    if (!onSuggestTemplate) return;
    const s = onSuggestTemplate();
    if (!s) {
      setSuggestNote("这块里没检测到同模板的成组元素（需要同 tag、共享锚点、名字互异且 ≥2 条），请手动填写");
      window.setTimeout(() => setSuggestNote(null), 4000);
      return;
    }
    setTemplate(fromSuggestion(s));
    setSuggestNote("已按本块的同形状行生成模板，保存后才落盘");
    window.setTimeout(() => setSuggestNote(null), 5000);
  };

  /**
   * 这条定位的候选 + **模板那一行**。
   *
   * - 未保存行：`staged.locator_candidates`（采集那一刻算的，在内存里）；
   * - 已保存行：调用方按当前快照现算后传进来（`locators.json` 里没有候选）。
   * 都没有时**不造一条假的**：返回空列表，由 `LocatorCandidates` 明说原因。
   *
   * ★ 模板是候选里的**一行**，不是平行于候选的第二块（用户指出的问题：
   *   「不保存时是不是就会保留两种定位导致问题」）。它排在最前，因为
   *   「覆盖整族」通常比任意一条单元素 CSS 更值得先选。
   * ★ 模板那一行**只在真有模板时**才出现：没加变量就没这一行，
   *   不会凭空多一个"点了没反应"的选项。
   */
  const cands: LocatorCandidate[] = (() => {
    const source = staged ? (staged.locator_candidates ?? []) : (candidates ?? []);
    const base: LocatorCandidate[] =
      source.length > 0
        ? source
        : staged
          ? (() => {
              const one = staged.locator || staged.selector;
              return one
                ? [{ locator: one, confidence: 50, basis: "class" as const, why: "唯一可用定位" }]
                : [];
            })()
          : [];
    /*
      ★ AI 候选**先**混进 base，模板行再插到最前（模板那一行永远排第一，
        它是"覆盖整族"这一档特殊语义，不该被分数挤到中间）。
      ★ 已经有 AI 候选的同一串 selector 会被去重（见 `mergeCandidates`）——
        否则同一行会出现两遍，一次带徽章一次不带。
    */
    const merged: LocatorCandidate[] = mergeCandidates(base, aiCandidates);
    if (!template) return merged;
    const tplRow = templateAsCandidate(template);
    return [tplRow, ...merged.filter((c) => c.locator !== tplRow.locator)];
  })();

  /**
   * 当前选中的候选。
   *
   * ★ 受控优先：调用方给了 `activeCandidate` 就听它的 —— 它要拿这个值去
   *   画布上验，并由它统一决定重验时机。没给时退回"置信度第一条"，
   *   让这个面板单独放进别处也能用（它是可复用模块）。
   * ★ 模板排在 `cands[0]`，所以"没显式选过"时默认就落在模板那一行
   *   （用户确认的默认：新建变量后它立刻生效，不用再点一下）。
   */
  const picked = activeCandidate || (cands[0]?.locator ?? "");

  /**
   * 「现在用的是模板那一行吗」——**互斥的唯一判据**。
   *
   * ★ 为什么必须互斥：模板和普通候选是两套语义（集合 vs 单元素）。
   *   同时生效的话，保存出去的资产里既有 `template` 又暗示着一条 CSS，
   *   而"到底按哪个去跑"没人说得清。用户指出的正是这个问题。
   * ★ 判据用**稳定标识** `TEMPLATE_CANDIDATE_KEY`，不用表达式字符串：
   *   用表达式当标识时，改一次表达式就会让选中值失配 → 模板被静默判成
   *   「未选用」，保存时凭空丢失（实测踩到，UI 端到端报 `tplActive: '0'`）。
   */
  const tplActive = !!template && picked === TEMPLATE_CANDIDATE_KEY;

  /**
   * 表达式的**编辑草稿**：`null` = 只读展示（默认），非 null = 正在改。
   *
   * ★ 为什么要一个独立草稿：表达式是这条定位的身份，边打字边生效会让
   *   `cands[0]` 在每次按键时重算、卡片行数跳动（很容易误点到别的候选）。
   *   所以点「改表达式」才进入编辑，失焦/回车时提交。
   */
  const [exprDraft, setExprDraft] = useState<string | null>(null);
  /**
   * 变量区**是否展开**。
   *
   * ★ 默认展开（新建变量就是想立刻填它），且**不跟"是否选中这张卡"绑定**：
   *   用户第 1 点是「切换定位后不要自动收起」。切走时 `on` 变 false，
   *   但如果这里跟着变，正在填的变量区会整块消失。
   * ★ 只在这个面板被关掉/换对象时重置，不因为点别的候选而重置。
   */
  const [templateEditorOpen, setTemplateEditorOpen] = useState(true);
  // 换选中项 / 模板被移除时清掉编辑态，避免把上一条的草稿留在新对象上
  useEffect(() => {
    setExprDraft(null);
  }, [locator?.id, staged?.selector]);

  /** 卡片里那个表达式的编辑区（两处调用点共用，避免各写一份）。 */
  const tplExprProps = {
    templateExprDraft: exprDraft,
    onTemplateExprChange: setExprDraft,
    onTemplateExprCommit: () => {
      if (exprDraft !== null && template) {
        setTemplate({ ...template, expression: exprDraft });
      }
      setExprDraft(null);
    },
    /*
      ★ 点「改表达式」= 明确要用这一条，**顺带把它设为选中**。

        实测踩到的 bug：这里只开草稿、不激活，于是改完表达式后
        `activeCandidate` 还停在上一次选的普通候选上，模板卡片显示为
        未选中，保存时 template 就**没被提交**（UI 端到端报 active=0、
        「落盘的数据里有 template」失败）。人改的是模板的表达式，
        却因为没点卡片本身而丢掉模板，这完全说不通。
    */
    onTemplateExprEdit: () => {
      onPickCandidate?.({
        locator: TEMPLATE_CANDIDATE_KEY,
        confidence: 90,
        basis: "template",
        why: "模板 · 覆盖整族",
      });
      setExprDraft(template ? template.expression : "");
    },
    templateEditorOpen,
    onToggleTemplateEditor: () => setTemplateEditorOpen((v) => !v),
  };

  // 换选中项时重置草稿；同一项被外部更新（比如重新采集）也跟着刷新
  useEffect(() => {
    setName(locator?.name ?? "");
    setDesc(locator?.desc ?? "");
    setNote(locator?.note ?? "");
    setEnabled(locator?.enabled ?? true);
  }, [locator?.id, locator?.name, locator?.desc, locator?.note, locator?.enabled]);

  // 换到另一条未保存行时也重置（它的 name 从空串开始）
  useEffect(() => {
    if (!staged) return;
    setName(staged.name ?? "");
    setDesc("");
    setNote("");
  }, [staged?.selector, staged?.name]);

  /**
   * 两种编辑对象共用的字段渲染。
   *
   * ★ 必须放在**两个分支之前**：下面的 `field(...)` 调用点在未保存分支里，
   *   而这个 helper 原先定义在已保存分支之后，于是那三个调用报
   *   "used before its declaration"。两处各写一份则必然有一处漏改。
   */
  const field = (
    label: string,
    value: string,
    set: (v: string) => void,
    placeholder: string,
    multiline = false,
  ) => (
    <label className="mb-2 block text-2xs text-faint-foreground">
      {label}
      {multiline ? (
        <GrowTextarea
          value={value}
          onChange={set}
          readOnly={readOnly}
          placeholder={placeholder}
        />
      ) : (
        <input
          value={value}
          onChange={(e) => set(e.target.value)}
          readOnly={readOnly}
          placeholder={placeholder}
          className="mt-0.5 h-7 w-full rounded border border-input bg-transparent px-1.5 text-2xs text-foreground focus-visible:border-primary read-only:opacity-70"
        />
      )}
    </label>
  );

  /** 一条未保存行时：面板编辑它，保存 = 写库（由调用方做）。 */
  const isStaged = !locator && !!staged;
  /*
    ★ 模板的派生值必须在**两个分支之前**算好：

      未保存行（staged）也要保存模板，而派生逻辑只该有一份。放在已保存
      分支里会让 staged 分支引用到未定义变量（"used before declaration"），
      各写一份则必然有一处漏改 —— 这正是 `field()` helper 当初被上移的原因。
  */
  const tplComposed = template
    ? composeTemplate(template.expression, template.variable)
    : null;
  /*
    ★ 落盘时 `variable.name` **必须**等于表达式里的那个 token。

      变量名现在从表达式读（`composeTemplate.token`），所以如果人把
      `{{name}}` 改成 `{{file}}`，`variable.name` 还停在旧值就会落成一条
      自相矛盾的数据 —— 服务端「占位符恰好一次」校验直接 422，而界面上
      全场都绿（因为它显示的是派生值）。这里统一以派生值写盘。
  */
  const tplToSave =
    template && tplComposed?.ok
      ? {
          ...template,
          base: tplComposed.base,
          syntax: tplComposed.syntax,
          variable: { ...template.variable, name: tplComposed.token },
        }
      : template;
  const tplInvalid = !!template && !!tplComposed && !tplComposed.ok;
  const closeBtn = onClose ? (
    <button
      type="button"
      onClick={onClose}
      className="rounded px-1 text-xs leading-none text-faint-foreground hover:bg-accent hover:text-foreground"
      title="关闭这个面板"
    >
      <X className="h-3 w-3" />
    </button>
  ) : null;

  if (!locator && !staged) {
    return (
      <PanelShell title="详情" actions={closeBtn}>
        <div className="grid place-items-center px-4 py-8">
          <p className="max-w-[28ch] text-center text-2xs leading-relaxed text-faint-foreground">
            在左侧定位列表里选一条，看它的名称、selector 与区域位置
          </p>
        </div>
      </PanelShell>
    );
  }

  /**
   * 未保存行：同一个表单、同样的三个字段，只有两处不同 ——
   * 标题旁标「未保存」，按钮是**这一条的**「保存」而不是「保存/删除」，
   * 且必须填名字才能存（没名字的采集结果不表达任何判断，存下来就是空条目）。
   */
  if (isStaged && staged) {
    return (
      <PanelShell
        title="详情"
        actions={
          <span className="flex shrink-0 items-center gap-0.5" onPointerDown={(e) => e.stopPropagation()}>
            <span
              data-tv-staged-unsaved="1"
              className="rounded bg-primary/15 px-1 text-[10px] font-medium text-primary"
              title="这条还没写进 locators.json：在本面板点「保存」才落盘"
            >
              未保存
            </span>
            {closeBtn}
          </span>
        }
      >
        <div className="p-2">
          <div className="mb-2 flex items-center gap-1.5">
            <span className="mono shrink-0 rounded-sm bg-accent px-1 text-[10px] font-semibold text-muted-foreground">
              {staged.tag || "?"}
            </span>
            <span className="min-w-0 flex-1 truncate text-2xs text-faint-foreground">
              {staged.text || "（这个元素没有自己的文本）"}
            </span>
          </div>

          {field("名称", name, setName, "必须填名字才能保存", false)}
          {field("描述", desc, setDesc, "这个元素是干什么的", true)}
          {field("备注", note, setNote, "边界情况 / 出现条件", true)}

          <LocatorCandidates
            cands={cands}
            picked={picked}
            probeResults={probeResults}
            onPickCandidate={onPickCandidate}
            identitySelector={staged.selector}
            emptyNote="这条没有候选：采集那一刻没算出可用的标准 CSS（只能靠下面的身份 selector 描框）"
            adoptedFromAi={staged.from_ai === true}
            {...tplExprProps}
            // ★ 只读（对比视图）不提供删除：那里是看资产，不是改资产。
            onClearTemplate={readOnly ? undefined : () => setTemplate(null)}
            // ★ 模板编辑**就地展开在这张卡片里**，不再是下面独立的一块。
            renderTemplateEditor={() =>
              template ? (
                <TemplateSection
                  value={template}
                  onChange={setTemplate}
                  readOnly={readOnly}
                  archiveKey={archiveKey}
                  doc={templateDoc}
                  onProbe={onTemplateProbe}
                />
              ) : null
            }
          />

          {/*
            「+ 加变量」入口在模板**不存在**时才有意义；它留在候选列表下面，
            因为加完变量后那张卡片会出现在列表里（不是在这里原地变）。
          */}
          {template ? null : (
            <TemplateSection
              value={null}
              onChange={setTemplate}
              readOnly={readOnly}
              archiveKey={archiveKey}
              doc={templateDoc}
              onProbe={onTemplateProbe}
            />
          )}

          <div className="flex items-center gap-1">
            <button
              type="button"
              data-tv-staged-save="1"
              disabled={!name.trim() || saving || tplInvalid}
              onClick={() =>
                onSaveStaged?.({
                  name: name.trim(),
                  desc: desc.trim(),
                  note: note.trim(),
                  // ★ 只有"选中模板那一行"时才提交 template；选了别的候选就显式
                  //   清掉（null），保存出去的资产里不会同时留着两套定位。
                  ...(template ? { template: tplActive ? tplToSave : null } : {}),
                })
              }
              className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
              title={
                tplInvalid
                  ? "模板表达式还不成立，先按提示改好再保存"
                  : name.trim()
                    ? tplActive
                      ? "把这一条（含模板）写进 locators.json"
                      : "把这一条写进 locators.json（模板不会被保存）"
                    : "先填名字 —— 没名字的采集结果存下来只是空条目"
              }
            >
              {saving ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Check className="h-3 w-3" />
              )}
              {saving ? "保存中…" : "保存"}
            </button>

            {/*
              ★ 单条 AI 分析（v3 层级③）：只分析**这一条**，可反复点。
                放在保存按钮**右侧**：保存是这条定位的主动作（写出资产），
                AI 识别是辅助动作（换个写法试试）。
              ★ `aiAnalyze` 不给时这块整个消失，既有调用点行为逐字不变。
            */}
            {aiAnalyze ? (
              <AiAnalyzeOneButton
                pageKey={aiAnalyze.pageKey}
                archiveKey={aiAnalyze.archiveKey}
                regionId={aiAnalyze.regionId}
                input={{
                  identitySel: aiAnalyze.identitySel,
                  tag: aiAnalyze.tag,
                  text: aiAnalyze.text,
                  candidates: aiAnalyze.candidates,
                }}
                disabled={aiAnalyze.disabled || tplInvalid || saving}
                disabledReason={
                  aiAnalyze.disabled
                    ? aiAnalyze.disabledReason
                    : tplInvalid
                      ? "模板表达式还不成立，先按提示改好"
                      : saving
                        ? "正在保存，稍候"
                        : undefined
                }
                onDone={aiAnalyze.onDone}
              />
            ) : null}
            <span className="flex-1" />
            <span className="text-2xs text-faint-foreground">
              {name.trim() ? "未保存" : "需要填名字"}
            </span>
          </div>
        </div>
      </PanelShell>
    );
  }

  if (!locator) return null;

  const tplDirty = JSON.stringify(template ?? null) !== JSON.stringify(locator.template ?? null);
  const dirty =
    name !== locator.name ||
    desc !== locator.desc ||
    note !== locator.note ||
    enabled !== locator.enabled ||
    tplDirty;
  const color = region
    ? REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block
    : REGION_COLOR.block;

  return (
    <PanelShell
      title="详情"
      actions={
        <span className="flex shrink-0 items-center gap-0.5" onPointerDown={(e) => e.stopPropagation()}>
          {readOnly ? null : (
            <button
              type="button"
              // 立刻提交：这是个"要不要参与对比"的开关，不是要跟其它字段一起保存的草稿
              onClick={() => {
                setEnabled((v) => !v);
                onSave({
                  name: name.trim(),
                  desc: desc.trim(),
                  note: note.trim(),
                  enabled: !enabled,
                });
              }}
              className={
                "rounded p-0.5 transition-colors " +
                (enabled
                  ? "text-faint-foreground hover:bg-accent hover:text-foreground"
                  : "bg-accent text-muted-foreground")
              }
              title={enabled ? "停用这条定位（保留，但不参与后续对比）" : "已停用，点击启用"}
            >
              {/* ★ 用眼睛而不是 ×：这个面板的标题栏还有"关闭面板"的 ×，
                  两个 × 并排放用户分不清哪个是关哪个是停用。 */}
              {enabled ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
            </button>
          )}
          {onClose ? (
            <button
              type="button"
              onClick={onClose}
              className="rounded px-1 text-xs leading-none text-faint-foreground hover:bg-accent hover:text-foreground"
              title="关闭这个面板"
            >
              <X className="h-3 w-3" />
            </button>
          ) : null}
        </span>
      }
    >
      <div className={"p-2 " + (enabled ? "" : "opacity-60")}>
        <div className="mb-2 flex items-center gap-1.5">
          <span
            className="mono shrink-0 rounded-sm px-1 text-[10px] font-semibold"
            style={{ background: color, color: "#0b1210" }}
          >
            {locator.tag || "?"}
          </span>
          <span className="min-w-0 flex-1 truncate text-2xs font-medium text-foreground">
            {locator.name || "（未命名）"}
          </span>
          {enabled ? null : (
            <span className="shrink-0 rounded bg-accent px-1 text-[10px] text-muted-foreground">
              已停用
            </span>
          )}
        </div>

        {field("名称", name, setName, "比如：上传按钮", false)}
        {field("描述", desc, setDesc, "这个元素是干什么的", true)}
        {field("备注", note, setNote, "边界情况 / 出现条件", true)}

        {/*
          ★ 和未保存行**同一套**候选卡片（见 `LocatorCandidates`）。
            已保存记录里只有身份 selector，候选是调用方按当前快照现算后
            传进来的 —— 不落盘、不改存储契约（docs/dom-regions.md §6.4.2）。
        */}
        <LocatorCandidates
          cands={cands}
          picked={picked}
          probeResults={probeResults}
          onPickCandidate={onPickCandidate}
          identitySelector={locator.selector}
          emptyNote="这条是旧数据：只存了身份 selector。这份快照里没算出可用的标准 CSS（元素可能已经不在了）"
          // ★ 已保存行读的是**落盘**的 `from_ai`（从 locators.json 来），
          //   这正是"跨会话"那条要验证的东西。
          adoptedFromAi={locator.from_ai === true}
          {...tplExprProps}
          onClearTemplate={readOnly ? undefined : () => setTemplate(null)}
          renderTemplateEditor={() =>
            template ? (
              <TemplateSection
                value={template}
                onChange={setTemplate}
                readOnly={readOnly}
                archiveKey={archiveKey}
                doc={templateDoc}
                onProbe={onTemplateProbe}
              />
            ) : null
          }
        />

        {/* 存量升级：不改多选交互，一个按钮从本块同形状行生成预填建议 */}
        {!readOnly && onSuggestTemplate ? (
          <div className="mb-2">
            <div className="flex items-center gap-1">
              <button
                type="button"
                data-tv-template-suggest="1"
                onClick={handleSuggest}
                className="rounded border border-border px-1.5 py-1 text-[10px] text-muted-foreground hover:bg-accent"
                title="把这一块里同模板、只有名字不同的多行合成一条带变量的定位"
              >
                从本块同形状行合成模板
              </button>
              {suggestNote ? (
                <span className="text-[10px] text-faint-foreground">{suggestNote}</span>
              ) : null}
            </div>
            {/*
              ★ 光一个按钮名说不清它是干什么的（用户的原话：「这个是干啥的？」）。
                它做的事很具体：把**这一块里已经保存的、同一个模板、只有名字不同
                的若干行**（比如一排文件名 V11 / V9 / V8）合成一条带变量的定位，
                免得你手写表达式。它不采集、不改任何一行、不替你做判断 ——
                生成的是**草稿**，要点「保存」才落盘。
            */}
            <p className="mt-1 text-[10px] leading-snug text-faint-foreground/70">
              把这块里已经保存的同模板行（如同一列文件名 V11 / V9 / V8）合成<strong>一条</strong>
              带变量的定位 —— 不用手写表达式。只是填进草稿，点「保存」才落盘。
            </p>
          </div>
        ) : null}

        {template ? null : (
          <TemplateSection
            value={null}
            onChange={setTemplate}
            readOnly={readOnly}
            archiveKey={archiveKey}
            doc={templateDoc}
            onProbe={onTemplateProbe}
          />
        )}

        <div className="mb-2 grid grid-cols-2 gap-1 text-2xs text-faint-foreground">
          <div className="min-w-0">
            区域{" "}
            <span className="text-foreground/90">
              {region ? region.name || REGION_LABEL[region.kind as RegionKind] : "（已删除）"}
            </span>
          </div>
          <div className="min-w-0">
            签名{" "}
            <span className="mono block truncate text-foreground/90">
              {locator.signature || "—"}
            </span>
          </div>
          <div className="mono">
            局部{" "}
            {locator.local_box
              ? `${locator.local_box.x},${locator.local_box.y} ${locator.local_box.w}×${locator.local_box.h}`
              : "—"}
          </div>
          <div className="mono">
            页面{" "}
            {locator.page_box
              ? `${locator.page_box.x},${locator.page_box.y} ${locator.page_box.w}×${locator.page_box.h}`
              : "—"}
          </div>
        </div>

        {locator.text ? (
          <div className="mb-2 rounded border border-border bg-background/40 p-1.5 text-[10px] leading-relaxed text-muted-foreground">
            文本 “{locator.text}”
          </div>
        ) : null}

        {readOnly ? null : (
          <div className="flex items-center gap-1">
            <button
              type="button"
              disabled={!dirty || saving || tplInvalid}
              onClick={() =>
                onSave({
                  name: name.trim(),
                  desc: desc.trim(),
                  note: note.trim(),
                  enabled,
                  // ★ 只有显式「保存」才提交模板。`null` 也要带上，否则
                  //   「移除模板」这个动作永远落不了盘（后端 exclude_unset）。
                  // ★ 互斥：选中了别的候选就显式提交 null —— 否则这条资产
                  //   会同时留着一条 CSS 和一个模板，"到底按哪个跑"说不清。
                  ...(tplDirty || !tplActive
                    ? { template: tplActive ? tplToSave : null }
                    : {}),
                })
              }
              title={
                tplInvalid
                  ? "模板表达式还不成立，先按提示改好再保存"
                  : dirty
                    ? "保存这条定位的修改"
                    : "没有改动"
              }
              className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
            >
              {saving ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Check className="h-3 w-3" />
              )}
              {saving ? "保存中…" : "保存"}
            </button>
            {/* 单条 AI 分析（v3 层级③）—— 已保存行的形态，与草稿行同一组件 */}
            {aiAnalyze ? (
              <AiAnalyzeOneButton
                pageKey={aiAnalyze.pageKey}
                archiveKey={aiAnalyze.archiveKey}
                regionId={aiAnalyze.regionId}
                input={{
                  identitySel: aiAnalyze.identitySel,
                  tag: aiAnalyze.tag,
                  text: aiAnalyze.text,
                  candidates: aiAnalyze.candidates,
                }}
                disabled={aiAnalyze.disabled || tplInvalid || saving}
                disabledReason={
                  aiAnalyze.disabled
                    ? aiAnalyze.disabledReason
                    : tplInvalid
                      ? "模板表达式还不成立，先按提示改好"
                      : saving
                        ? "正在保存，稍候"
                        : undefined
                }
                onDone={aiAnalyze.onDone}
              />
            ) : null}
            {onDelete ? (
              <button
                type="button"
                onClick={() => onDelete(locator.id)}
                className="flex items-center gap-1 rounded border border-border px-2 py-1 text-2xs text-muted-foreground hover:bg-accent hover:text-danger"
              >
                <Trash2 className="h-3 w-3" />
                删除
              </button>
            ) : null}
            <span className="flex-1" />
            <span className="text-2xs text-faint-foreground">
              {dirty ? "未保存" : locator.updated_at.slice(11, 19)}
            </span>
          </div>
        )}
      </div>
    </PanelShell>
  );
}
