import { useEffect, useMemo, useState } from "react";
import { Check, Eye, EyeOff, Loader2, Trash2, X } from "lucide-react";

import type {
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
import {
  buildBoundExpression,
  composeTemplate,
  detectSyntax,
  probeTemplate,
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
}: {
  cands: LocatorCandidate[];
  picked: string;
  probeResults?: ProbeResult[] | null;
  onPickCandidate?: (locator: string) => void;
  identitySelector: string;
  emptyNote: string;
}) {
  /** 探针结论查找表。`null` = 还没验，界面不显示任何结论。 */
  const probeOf = (locator: string): ProbeResult | null =>
    probeResults?.find((r) => r.locator === locator) ?? null;

  return (
    <div className="mb-2">
      <div className="mb-1 flex items-baseline gap-1 text-2xs text-faint-foreground">
        <span>定位（标准 CSS，可拿去别处用）</span>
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
            return (
              <button
                key={c.locator}
                type="button"
                data-tv-candidate={i}
                data-tv-candidate-active={on ? "1" : "0"}
                data-tv-candidate-probe={pr?.state ?? ""}
                onClick={() => onPickCandidate?.(c.locator)}
                title={pr ? PROBE_LABEL[pr.state].hint : c.why}
                className={
                  "block w-full rounded border px-1.5 py-1 text-left transition-colors " +
                  (on
                    ? "border-primary/60 bg-primary/10"
                    : "border-border bg-background/40 hover:bg-accent/60")
                }
              >
                <span className="flex items-center gap-1">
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
                  <span className="min-w-0 flex-1 truncate text-[10px] text-faint-foreground">
                    {c.why}
                  </span>
                  {/*
                    探针结论：**没有结论时什么都不显示**。
                    先给一个看起来对的状态、之后再改成错的，比一直等着更糟。
                  */}
                  {pr ? (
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
                  {on ? <Check className="h-2.5 w-2.5 shrink-0 text-primary" /> : null}
                </span>
                <span className="mono mt-0.5 block break-all text-[10px] leading-relaxed text-foreground/90 select-all">
                  {c.locator}
                </span>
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
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// 模板 / 变量（已保存行与未保存行共用同一套）
// ---------------------------------------------------------------------------

/**
 * 原生 `<select>` 的样式。
 *
 * ★ `bg-card` + `text-foreground` 必须**显式**给，不能靠 `bg-transparent`：
 *   展开的选项列表由**操作系统/浏览器**绘制，它会用系统默认底色（浅色），
 *   而此时 `text-foreground` 是深色主题下的浅色文字 —— 结果就是
 *   白底白字，看起来"下拉是空白的"。用户报的就是这个。
 *   `<option>` 还要再单独给一次：部分浏览器（Chromium on Windows）不继承
 *   select 的背景到选项上。
 */
const SELECT_CLS =
  "mt-0.5 h-6 w-full rounded border border-input bg-card px-1 text-[10px] text-foreground " +
  "focus-visible:border-primary disabled:opacity-60";
const OPTION_CLS = "bg-card text-foreground";

/** 空的变量定义：label 故意留空，强制人填写语义。 */
function emptyVariable(): TemplateVariable {
  return {
    name: "name",
    label: "",
    kind: "text",
    from: "self",
    descendant: "",
    attribute: "",
    mode: "literal",
    expr: "",
  };
}

/** 空的模板：给一条 XPath 文本谓词起步（本归档文件名是纯文本节点）。 */
function emptyTemplate(): TemplateFields {
  return {
    expression: '//a[normalize-space()="{{name}}"]',
    base: "//a",
    syntax: "xpath",
    variable: emptyVariable(),
  };
}

function fromSuggestion(s: TemplateSuggestion): TemplateFields {
  return {
    expression: s.expression,
    base: s.base,
    syntax: s.syntax,
    variable: { ...s.variable },
  };
}

/**
 * 「模板 / 变量」——把一批同模板、只有名字不同的元素沉淀成**一条**资产。
 *
 * ★ 已保存 / 未保存共用此节：两者填的是同样的字段，另写一份必然有一处漏改。
 * ★ 人只编辑结构化字段 + 一个 `expression` 字符串；`base`/`syntax` 由
 *   `composeTemplate` 派生（界面只读展示）。服务端不重算，所以这里显示什么，
 *   落盘就是什么 —— 不存在两份字符串漂移。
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

  // 换选中项 / 模板字段变了 → 清掉旧结论，绝不把上一条的结论挂到这一条上
  useEffect(() => {
    setLocalProbe(null);
  }, [value?.expression, value?.variable.label, archiveKey]);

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

  const syntax = detectSyntax(value.expression);
  const synLabel = syntax === "xpath" ? "XPath" : "标准 CSS";
  const synWhy = syntax === "xpath"
    ? "文件名是纯文本节点，标准 CSS 按不了文本 → XPath 文本谓词"
    : "属性锚点，标准 CSS 更可移植（Selenium / Cypress 通用）";

  const runProbe = () => {
    if (!value || !doc) {
      setLocalProbe({
        state: "unsupported", visible: 0, total: 0, selected: 0, values: [],
        unreadable: 0, why: "读不到这份快照的 iframe 文档（可能跨源）", concrete: [], capped: false,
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

          UI 上那条「集合选择器（派生）」显示的是派生值，探针也必须用同一个。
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

  const boundPreview = (() => {
    if (!value || !composed?.ok) return null;
    if (value.variable.mode === "regex") {
      return `正则 /${value.variable.expr}/ —— 对集合结果的 JS 过滤，不是单一可移植选择器`;
    }
    const one = localProbe?.values?.[0] ?? value.variable.expr;
    if (!one) return null;
    return buildBoundExpression(value.expression, value.variable, one);
  })();

  return (
    <div className="mb-2 rounded border border-primary/30 bg-primary/5 px-1.5 py-1.5">
      <div className="mb-1.5 flex items-center gap-1">
        <span className="text-2xs font-medium text-primary">模板 / 变量</span>
        <span data-tv-template-badge="1" className="rounded bg-primary/15 px-1 text-[10px] text-primary">模板</span>
        <span className="flex-1" />
        {readOnly ? null : (
          <button
            type="button"
            data-tv-template-clear="1"
            onClick={() => onChange(null)}
            className="rounded px-1 py-0.5 text-[10px] text-faint-foreground hover:bg-accent hover:text-danger"
            title="去掉模板，这条退回只代表一个元素"
          >
            移除
          </button>
        )}
      </div>

      {/* 变量说明：唯一强制人工填的语义字段 */}
      <label className="mb-1.5 block text-2xs text-faint-foreground">
        这个变量是什么？（必填）
        <input
          value={value.variable.label}
          onChange={(e) => patchVar({ label: e.target.value })}
          readOnly={readOnly}
          placeholder="比如：文件名 / 版本号 / 日期"
          data-tv-var-label="1"
          className="mt-0.5 h-7 w-full rounded border border-input bg-transparent px-1.5 text-2xs text-foreground placeholder:text-faint-foreground focus-visible:border-primary read-only:opacity-70"
        />
      </label>

      {/* 取值：常用模式只填这一行 */}
      <div className="mb-1.5 grid grid-cols-2 gap-1 text-2xs text-faint-foreground">
        <label className="block">
          绑定方式
          <select
            value={value.variable.mode}
            onChange={(e) => patchVar({ mode: e.target.value as TemplateVariable["mode"] })}
            disabled={readOnly}
            data-tv-var-mode="1"
            className={SELECT_CLS}
          >
            <option value="literal" className={OPTION_CLS}>等于某个值（定位一行）</option>
            <option value="regex" className={OPTION_CLS}>匹配一组（正则）</option>
          </select>
        </label>
        <label className="block">
          取值
          <input
            value={value.variable.expr}
            onChange={(e) => patchVar({ expr: e.target.value })}
            readOnly={readOnly}
            placeholder={value.variable.mode === "literal" ? "V11" : "^V\\d+$"}
            data-tv-var-expr="1"
            className="mono mt-0.5 h-6 w-full rounded border border-input bg-transparent px-1 text-[10px] text-foreground read-only:opacity-70"
          />
        </label>
      </div>

      {/* 高级：默认折叠。绝大多数场景用不到，摊开会把"就三件事"变成"八个字段"。 */}
      <details className="mb-1.5" data-tv-template-advanced="1">
        <summary className="cursor-pointer list-none text-[10px] text-faint-foreground/80 hover:text-foreground">
          高级（表达式 / 取值位置）▾
        </summary>
        <div className="mt-1 space-y-1.5">
          {/* 表达式：唯一真源 */}
          <label className="block text-2xs text-faint-foreground">
            元素定位表达式（含且仅含一个{" "}
            <span className="mono text-primary">{"{{"}{value.variable.name}{"}}"}</span>）
            <textarea
              value={value.expression}
              onChange={(e) => patch({ expression: e.target.value })}
              readOnly={readOnly}
              rows={2}
              data-tv-template-expression="1"
              className="mono mt-0.5 w-full resize-y rounded border border-input bg-transparent px-1.5 py-1 text-[10px] leading-relaxed text-foreground focus-visible:border-primary read-only:opacity-70"
            />
          </label>

          <div className="grid grid-cols-2 gap-1 text-2xs text-faint-foreground">
            <label className="block">
              标识
              <input
                value={value.variable.name}
                onChange={(e) => patchVar({ name: e.target.value.replace(/[^\w-]/g, "") })}
                readOnly={readOnly}
                className="mono mt-0.5 h-6 w-full rounded border border-input bg-transparent px-1 text-[10px] text-foreground read-only:opacity-70"
              />
            </label>
            <label className="block">
              从哪个节点取
              <select
                value={value.variable.from}
                onChange={(e) => patchVar({ from: e.target.value as TemplateVariable["from"] })}
                disabled={readOnly}
                className={SELECT_CLS}
              >
                <option value="self" className={OPTION_CLS}>命中节点自身</option>
                <option value="descendant" className={OPTION_CLS}>子孙节点</option>
              </select>
            </label>
            <label className="block">
              取什么
              <select
                value={value.variable.kind}
                onChange={(e) => patchVar({ kind: e.target.value as TemplateVariable["kind"] })}
                disabled={readOnly}
                className={SELECT_CLS}
              >
                <option value="text" className={OPTION_CLS}>文本</option>
                <option value="attribute" className={OPTION_CLS}>属性</option>
              </select>
            </label>
            {value.variable.kind === "attribute" ? (
              <label className="block">
                属性名
                <input
                  value={value.variable.attribute}
                  onChange={(e) => patchVar({ attribute: e.target.value })}
                  readOnly={readOnly}
                  placeholder="title"
                  className="mono mt-0.5 h-6 w-full rounded border border-input bg-transparent px-1 text-[10px] text-foreground read-only:opacity-70"
                />
              </label>
            ) : null}
            {value.variable.from === "descendant" ? (
              <label className="col-span-2 block">
                取值节点选择器（CSS）
                <input
                  value={value.variable.descendant}
                  onChange={(e) => patchVar({ descendant: e.target.value })}
                  readOnly={readOnly}
                  placeholder="a.display-name"
                  className="mono mt-0.5 h-6 w-full rounded border border-input bg-transparent px-1 text-[10px] text-foreground read-only:opacity-70"
                />
              </label>
            ) : null}
          </div>

          {/* 派生的集合选择器（只读） */}
          <div className="rounded border border-dashed border-border px-1.5 py-1">
            <div className="flex items-baseline gap-1 text-[10px] text-faint-foreground/80">
              <span>集合选择器（派生）</span>
              <span className="flex-1" />
              <span className="mono">{synLabel}</span>
            </div>
            <div
              className="mono mt-0.5 break-all text-[10px] leading-relaxed text-muted-foreground select-all"
              data-tv-template-base="1"
            >
              {composed?.ok ? composed.base : value.base}
            </div>
            <div className="mt-0.5 text-[10px] leading-snug text-faint-foreground/70">{synWhy}</div>
            {composed && !composed.ok ? (
              <div
                data-tv-template-error="1"
                className="mt-1 rounded bg-danger/10 px-1 py-0.5 text-[10px] text-danger"
              >
                {composed.error}
              </div>
            ) : null}
            {composed?.ok && composed.base !== value.base ? (
              <div className="mt-1 text-[10px] text-warning">已手动覆盖集合选择器（按你填的求值）</div>
            ) : null}
          </div>
        </div>
      </details>

      {/* 绑定取值预览：可直接复制的具体表达式 */}
      {boundPreview ? (
        <div className="mb-1.5 rounded border border-border bg-background/40 px-1.5 py-1">
          <div className="text-[10px] text-faint-foreground/80">
            {value.variable.mode === "literal" ? "绑定后的具体表达式（可复制使用）" : "绑定方式说明"}
          </div>
          <div className="mono mt-0.5 break-all text-[10px] leading-relaxed text-foreground/90 select-all" data-tv-template-bound="1">
            {boundPreview}
          </div>
          {value.variable.mode === "literal" ? (
            <button
              type="button"
              onClick={() => void navigator.clipboard?.writeText(boundPreview)}
              className="mt-1 rounded border border-border px-1 py-0.5 text-[10px] text-muted-foreground hover:bg-accent"
            >
              复制
            </button>
          ) : null}
        </div>
      ) : null}

      {/* 集合探针：按钮触发 + 回执 */}
      {readOnly ? null : (
        <div className="flex items-center gap-1">
          <button
            type="button"
            data-tv-template-probe="1"
            disabled={probing || !composed?.ok}
            onClick={runProbe}
            className="rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
            title={composed?.ok ? "在当前快照上验一遍：这一族到底命中了谁" : composed?.error}
          >
            {probing ? "验算中…" : "验一遍"}
          </button>
          <span className="text-[10px] text-faint-foreground">
            {archiveKey ? `在 ${archiveKey.slice(0, 8)}… 上验` : "当前快照"}
          </span>
        </div>
      )}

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
          <div className="mt-0.5 opacity-90">{localProbe.why}</div>
          {localProbe.values.length > 0 ? (
            <div className="mono mt-0.5 break-all opacity-80">
              集合里的值：{localProbe.values.slice(0, 12).join(" · ")}
              {localProbe.values.length > 12 ? ` …（共 ${localProbe.values.length} 个）` : ""}
            </div>
          ) : null}
          {localProbe.unreadable > 0 ? (
            <div className="mt-0.5">{localProbe.unreadable} 个节点取不到变量值，已排除（没有静默丢弃）</div>
          ) : null}
          {localProbe.capped ? (
            <div className="mt-0.5">超过 200 个，只展开前 200 个具体表达式</div>
          ) : null}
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
  onPickCandidate?: (locator: string) => void;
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
    setSuggestNote("已生成建议：变量说明仍需你填写，保存后才落盘");
    window.setTimeout(() => setSuggestNote(null), 4000);
  };

  /**
   * 这条定位的候选。
   *
   * - 未保存行：`staged.locator_candidates`（采集那一刻算的，在内存里）；
   * - 已保存行：调用方按当前快照现算后传进来（`locators.json` 里没有候选，
   *   这一轮也不打算动存储契约）。
   * 都没有时**不造一条假的**：返回空列表，由 `LocatorCandidates` 明说原因。
   */
  const cands: LocatorCandidate[] = (() => {
    const source = staged ? (staged.locator_candidates ?? []) : (candidates ?? []);
    if (source.length > 0) return source;
    if (staged) {
      const one = staged.locator || staged.selector;
      return one ? [{ locator: one, confidence: 50, basis: "class" as const, why: "唯一可用定位" }] : [];
    }
    return [];
  })();

  /**
   * 当前选中的候选。
   *
   * ★ 受控优先：调用方给了 `activeCandidate` 就听它的 —— 它要拿这个值去
   *   画布上验，并由它统一决定重验时机。没给时退回"置信度第一条"，
   *   让这个面板单独放进别处也能用（它是可复用模块）。
   */
  const picked = activeCandidate || (cands[0]?.locator ?? "");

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
  const tplToSave =
    template && tplComposed?.ok
      ? { ...template, base: tplComposed.base, syntax: tplComposed.syntax }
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
          />

          <TemplateSection
            value={template}
            onChange={setTemplate}
            readOnly={readOnly}
            archiveKey={archiveKey}
            doc={templateDoc}
            onProbe={onTemplateProbe}
          />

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
                  ...(template ? { template: tplToSave } : {}),
                })
              }
              className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
              title={
                tplInvalid
                  ? "模板表达式还不成立，先按提示改好再保存"
                  : name.trim()
                    ? "把这一条写进 locators.json"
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
        />

        {/* 存量升级：不改多选交互，一个按钮从本块同形状行生成预填建议 */}
        {!readOnly && onSuggestTemplate ? (
          <div className="mb-2 flex items-center gap-1">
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
        ) : null}

        <TemplateSection
          value={template}
          onChange={setTemplate}
          readOnly={readOnly}
          archiveKey={archiveKey}
          doc={templateDoc}
          onProbe={onTemplateProbe}
        />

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
                  ...(tplDirty ? { template: tplToSave } : {}),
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
