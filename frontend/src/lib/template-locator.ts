/**
 * 变量模板定位：**一个表达式 + 一个命名变量 → 一组同模板元素**。
 *
 * 为什么单独一层
 * ==============
 *
 * 现有定位是「一条 selector → 唯一一个元素」：描框、探针、指纹、失效检测
 * 全建立在这条不变量上，命中多个会被判成 `ambiguous`（坏）。而文件列表里
 * V11/V9/V8… 是**同一个模板、只有名字不同**的一族 —— 把它们各存一条，
 * 列表重排一次就全错位（实测位移 400px 后只剩 40/75 能配对）。
 *
 * 所以模板是**一条已保存标注上的可选附加层**，不放开 selector 的唯一性：
 * 样本行照旧是那一行，`expression` 描述「这一族怎么按变量展开」。
 *
 * ★ 唯一真源：`composeTemplate(expression, variable)` 导出 `base` / `syntax` /
 *   `bind`。人只编辑 `expression` 一个字符串，`base` 由它机械派生并持久化 ——
 *   不存在「两份手写字符串漂移」。服务端刻意**不重算**（见 routes_pages.py）。
 *
 * ★ 语法自动判别（用户确认的 ②）：文本类变量用 XPath 文本谓词（本归档的文件名
 *   是纯文本节点，标准 CSS 按不了文本）；属性类用标准 CSS（更可移植）。
 *   判别发生在**建议生成时**，人可随时覆盖。
 *
 * ★ XPath 是 1.0：无 `matches()`、无正则、**无引号转义机制**。正则只能作为
 *   对 base 集合结果的 JS 过滤，界面必须显式标注，绝不伪装成一条可移植选择器。
 */

import { evaluateAll, isElementVisible, type ParsedSelector } from "@/lib/preview/target-outline";
import type {
  TemplateFields,
  TemplateVariable,
} from "@/lib/api/types";

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

export type TemplateSyntax = "css" | "xpath";

// ★ `TemplateVariable` / `TemplateFields` 只在 `lib/api/types.ts` 定义一份，
//   这里 import 再 re-export。两处各写一份结构相同的接口，迟早会漂移
//   （后端契约改了一个字段，这里编译不报错、运行时静默丢字段）。
export type { TemplateFields, TemplateVariable };

export interface ComposeOk {
  ok: true;
  base: string;
  syntax: TemplateSyntax;
}
export interface ComposeErr {
  ok: false;
  error: string;
}
export type ComposeResult = ComposeOk | ComposeErr;

export interface ConcreteHit {
  /** 绑定后可直接使用的具体表达式。 */
  expression: string;
  /** 这个实例取到的变量值。 */
  value: string;
  /** 家族里被选中的节点（画家族框用）。 */
  el: Element;
}

export type TemplateProbeState = "set" | "empty" | "unsupported";

export interface TemplateProbe {
  state: TemplateProbeState;
  /** base 命中的**可见**节点数（与采集口径一致）。 */
  visible: number;
  /** base 命中的全部节点数（含隐藏的卡视图同形元素）。 */
  total: number;
  /** 被表达式选中的可见实例数。N>1 是**成功**，不是 ambiguous。 */
  selected: number;
  /** 集合里实际取到的值（去重、文档序），`empty` 时靠它解释"为什么没选中"。 */
  values: string[];
  /** 取不到变量值的节点数 —— 不静默丢弃。 */
  unreadable: number;
  /** 一句话结论 / 失败原因，界面原样显示。 */
  why: string;
  /** 每个选中实例的具体表达式（复制 / 导出用）。 */
  concrete: ConcreteHit[];
  /** 是否因超过 MAX_TEMPLATE_HITS 而截断。 */
  capped: boolean;
}

/** 超过这个数不再逐个生成具体表达式 / 画框，但 total 仍报完整值。 */
export const MAX_TEMPLATE_HITS = 200;

// ---------------------------------------------------------------------------
// 语法判别
// ---------------------------------------------------------------------------

/** `//a[...]` / `./x` / `(//a)[...]` / `xpath=//a` 都算 XPath；其余 CSS。 */
export function detectSyntax(expression: string): TemplateSyntax {
  const s = expression.trim();
  return /^(xpath=|\/\/|\.\/|\(\s*\/\/)/i.test(s) ? "xpath" : "css";
}

// ---------------------------------------------------------------------------
// 括号感知扫描：找出末尾那个含 {{name}} 的顶层方括号组
// ---------------------------------------------------------------------------

/**
 * 返回 `[start, end)`（end 为 `]` 之后一位）。找不到返回 null。
 *
 * ★ 方括号计**嵌套**：XPath 里 `concat(" ",...)` 的 `(` `)` 与引号内的 `]`
 *   都不能误判成组的结束。跳过引号内的一切字符。
 */
function trailingGroup(expression: string, token: string): { start: number; end: number } | null {
  let depth = 0;
  let groupStart = -1;
  let quote = "";
  for (let i = 0; i < expression.length; i += 1) {
    const ch = expression[i];
    if (quote) {
      if (ch === quote) quote = "";
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (ch === "[") {
      if (depth === 0) groupStart = i;
      depth += 1;
    } else if (ch === "]") {
      depth = Math.max(0, depth - 1);
      if (depth === 0 && groupStart >= 0) {
        const group = expression.slice(groupStart, i + 1);
        if (group.includes(token) && i + 1 === expression.length) {
          return { start: groupStart, end: i + 1 };
        }
        groupStart = -1;
      }
    }
  }
  return null;
}

/**
 * 占位符必须**被引号包裹**：`[title="{{name}}"]` 合法，`[title={{name}}]` 不合法。
 * 返回紧邻的定界引号字符。
 */
function delimiterQuote(expression: string, token: string): string | null {
  const i = expression.indexOf(token);
  if (i < 0) return null;
  const after = expression[i + token.length];
  const before = expression[i - 1];
  if (after === '"' || after === "'") return after;
  // 也允许写在前面（少见但合法）：`[title='{{name}}']` 里 before 是开引号、
  // after 是闭引号 —— 上面的分支已经覆盖。这里只兜 `before` 是引号、
  // 而 after 不是的情形（例如模板写成 `"{{name}}` 少了闭引号）。
  if ((before === '"' || before === "'") && (after === '"' || after === "'")) return after;
  return null;
}

// ---------------------------------------------------------------------------
// 拼接真源
// ---------------------------------------------------------------------------

/**
 * 从 `expression` 派生 `base` / `syntax` / `bind`。失败给出可显示的原因。
 *
 * 结构约束（违反即禁用保存，服务端也会 422）：
 * 1. `{{name}}` 恰好一次；
 * 2. 在**末尾**的最后一个顶层方括号组内，且该组之后没有任何内容；
 * 3. 占位符被引号包裹。
 */
export function composeTemplate(
  expression: string,
  variable: TemplateVariable,
): ComposeResult {
  const token = `{{${variable.name}}}`;
  const count = expression.split(token).length - 1;
  /*
    ★ 这条「恰好一次」是**纵深防御**，不是当前用例集里唯一能拦它的守卫：

      「占位符必须在末尾方括号组内」那条在多数情况下会先拦住重复占位符。
      保留它的理由是**可诊断性**：重复占位符应当报「必须恰好出现一次」，
      而那条守卫只会报「必须在末尾组内」—— 后者对"我明明填对了位置"
      的用户是误导（真实错误是填了两遍）。
      反向验证里它不会单独变红，这是**已知且接受**的：它给的是错误消息的
      准确度，不是另一条独立覆盖。（`scripts/verify_template_reverse.py`
      把它列为 skip 并注明原因，不假装它是独立断言。）
  */
  if (count !== 1) {
    return { ok: false, error: `表达式里 ${token} 必须恰好出现一次（现在 ${count} 次）` };
  }
  const group = trailingGroup(expression, token);
  if (!group) {
    return {
      ok: false,
      error: `${token} 必须位于表达式末尾的最后一个方括号组内（后面不能再有 /span 之类）`,
    };
  }
  const quote = delimiterQuote(expression, token);
  if (!quote) {
    return { ok: false, error: `${token} 必须用引号包裹，例如 [title="${token}"]` };
  }
  const syntax = detectSyntax(expression);
  // ★ 剥掉 `xpath=` 前缀：`syntax` 已经表达了语法，base 里再留一次是冗余。
  //   不剥的话，持久化的 base 会变成 `xpath=//a`，而 `parsedFor` 又要再剥一次 ——
  //   两处都能剥，就一定会有一处漏剥（漏了就是"求值恒为空"）。
  const rawBase = expression.slice(0, group.start).trim();
  const base = rawBase.replace(/^xpath=/i, "").trim();
  if (!base) {
    return { ok: false, error: "去掉末尾的变量谓词后，集合选择器（base）为空" };
  }
  if (base.includes("{{") || base.includes("}}")) {
    return { ok: false, error: "集合选择器（base）里不能含 {{...}} 占位符" };
  }

  return { ok: true, base, syntax };
}

/**
 * 把一个具体值安全地拼进 XPath 1.0 表达式。
 *
 * XPath 1.0 **没有引号转义机制**，所以只能：
 * - 值里没有引号 → 原样；
 * - 只含 `"` → 改用单引号包（由调用方换定界引号）；
 * - 只含 `'` → 用双引号包；
 * - **两种都有** → `concat('a',"'",'b')` 拆段。
 *
 * 返回 `{ body, quoted }`：`quoted=false` 表示 body 是 `concat(...)`，
 * 调用方**不能**再在外面套一层引号。
 */
function xpathLiteral(value: string): { body: string; quoted: boolean } | null {
  if (!value.includes('"') && !value.includes("'")) {
    return { body: value, quoted: true };
  }
  if (value.includes('"') && !value.includes("'")) {
    return { body: value, quoted: true }; // 调用方改用单引号
  }
  if (!value.includes('"') && value.includes("'")) {
    return { body: value, quoted: true }; // 用双引号
  }
  // 两种都有：concat 拆段，单引号段 + 一个 "'"
  //
  // ★ 拆出来那一段必须写成 `"'"`（XPath 里用**双引号**包一个单引号），
  //   不是 `'"'`（那是"包一个双引号"，等于把原值里的双引号换成单引号，
  //   静默改变了要匹配的字符串）。实测踩到：`a"'b` 被拼成 `a""b`，
  //   而失败形态是"探针说找不到"，完全看不出是拼错了。
  const parts: string[] = [];
  let buf = "";
  for (const ch of value) {
    if (ch === "'") {
      if (buf) parts.push(`'${buf}'`);
      parts.push("\"'\"");
      buf = "";
    } else {
      buf += ch;
    }
  }
  if (buf) parts.push(`'${buf}'`);
  return parts.length ? { body: `concat(${parts.join(",")})`, quoted: false } : null;
}

/**
 * 绑定取值 → 完整、可直接使用的表达式。**唯一的字符串拼接出口**。
 *
 * ★ 为什么不留一个 `composeTemplate().bind` 再加一个这个函数：两份拼接
 *   逻辑必然漂移，而漂移的失败形态是「探针说找不到」—— 看不出是拼错了。
 *   所以 `composeTemplate` 只负责派生 `base`/`syntax`/校验，绑定只走这里。
 * ★ `null` = 拼不出（引号组合无法安全表达），界面必须报 `unsupported`，
 *   绝不产出一条看起来正常、其实语法坏掉的表达式。
 */
export function buildBoundExpression(
  expression: string,
  variable: TemplateVariable,
  value: string,
): string | null {
  const token = `{{${variable.name}}}`;
  const i = expression.indexOf(token);
  if (i < 0) return null;
  const syntax = detectSyntax(expression);
  const before = expression.slice(0, i);
  const after = expression.slice(i + token.length);

  if (syntax === "css") {
    // CSS 字符串支持反斜杠转义，可表达任意引号组合
    const quote = delimiterQuote(expression, token) ?? '"';
    const escaped = value.replace(/\\/g, "\\\\").replaceAll(quote, `\\${quote}`);
    return before + escaped + after;
  }

  const lit = xpathLiteral(value);
  if (!lit) return null;

  if (!lit.quoted) {
    // concat(...) 自带引号 → 剥掉模板里紧邻占位符的那对引号
    return before.replace(/['"]$/, "") + lit.body + after.replace(/^['"]/, "");
  }
  // 需要换引号：值含 `"` 时用单引号，否则沿用（含 `'` 时用双引号天然安全）
  const useQ = value.includes('"') && !value.includes("'") ? "'" : '"';
  return (
    before.replace(/['"]$/, useQ) + lit.body + after.replace(/^['"]/, useQ === "'" ? "'" : '"')
  );
}

// ---------------------------------------------------------------------------
// 集合探针
// ---------------------------------------------------------------------------

/** 元素自己的直接文本（不含子孙），与 `lib/regions.ts` 的 ownText 同语义。 */
function ownText(el: Element): string {
  let out = "";
  for (const node of Array.from(el.childNodes)) {
    if (node.nodeType === 3) out += node.textContent ?? "";
  }
  return out.replace(/\s+/g, " ").trim();
}

function parsedFor(fields: TemplateFields): ParsedSelector {
  const q = fields.syntax === "xpath" ? fields.base.replace(/^xpath=/i, "") : fields.base;
  return { kind: fields.syntax, query: q, nth: null, inFrame: false };
}

/** 从命中节点上取变量值。取不到返回 null（由调用方计入 unreadable）。 */
function readValue(el: Element, v: TemplateVariable): string | null {
  const src = v.from === "descendant" && v.descendant ? el.querySelector(v.descendant) : el;
  if (!src) return null;
  const raw = v.kind === "attribute" ? src.getAttribute(v.attribute) : ownText(src);
  if (raw === null) return null;
  const text = raw.replace(/\s+/g, " ").trim();
  // 空串算「取不到」：一个空名字不表达任何判断，静默收进来会让 ×N 虚高
  return text || null;
}

/**
 * 在当前快照上验一遍：这个模板到底命中了谁、每个实例取到的值是什么。
 *
 * ★ 复用 `evaluateAll` / `isElementVisible`（描框层已有的求值器与可见性判据），
 *   不另写一套 —— 两套口径会让 `×N` 和采集结果互相打脸。
 * ★ `set` 是模板的**预期成功**；现有 `ok` / `ambiguous` 语义完全不碰。
 */
export function probeTemplate(doc: Document | null, fields: TemplateFields): TemplateProbe {
  const empty = (why: string, partial: Partial<TemplateProbe> = {}): TemplateProbe => ({
    state: "empty", visible: 0, total: 0, selected: 0, values: [],
    unreadable: 0, why, concrete: [], capped: false, ...partial,
  });

  const composed = composeTemplate(fields.expression, fields.variable);
  if (!composed.ok) {
    return { ...empty(composed.error), state: "unsupported" };
  }
  /*
    ★ 求值一律用**派生的** base/syntax，不用 `fields.base`/`fields.syntax`。

      理由是「`expression` 是唯一真源」这条不能只写在文档里：
      · 人在输入框里刚改完表达式时，持久化的 base/syntax 还是上一次保存的值；
      · 历史数据里可能存着自相矛盾的一对（实测踩到：expression 已是 CSS，
        而 base 还是 `//a`、syntax 还是 `xpath` —— 界面全绿，探针报
        "集合里 0 个值"，看起来像模板不成立，其实是拿错了选择器）。
      用派生值求值，这两种情况都不会再骗人；`fields.base` 只在展示时
      （"当前用你手填的 base"）才需要区分。
  */
  const effective: TemplateFields = {
    ...fields,
    base: composed.base,
    syntax: composed.syntax,
  };
  // ★ 人可能手动覆盖了 base。这里**不**拿派生值悄悄改回去（那会让界面显示的
  //   base 和实际求值用的不一致），也不阻止 —— 手动覆盖是允许的。
  //   但结构约束必须仍然成立：探针用持久化里的 base 求值，表达式用同一份检查。

  let re: RegExp | null = null;
  if (fields.variable.mode === "regex") {
    try {
      re = new RegExp(fields.variable.expr);
    } catch (e) {
      return {
        ...empty(`正则无效：${(e as Error)?.message ?? String(e)}`),
        state: "unsupported",
      };
    }
  }

  const parsed = parsedFor(effective);
  const result = evaluateAll(doc, parsed);
  if (!result.ok) {
    return { ...empty(result.why), state: "unsupported" };
  }

  const visibleEls = result.elements.filter(isElementVisible);
  const total = result.elements.length;
  const visible = visibleEls.length;
  if (total === 0) {
    return empty("集合选择器在这一屏里一个也没命中", { total, visible });
  }

  const values: string[] = [];
  const seenValues = new Set<string>();
  let unreadable = 0;
  const candidates: { el: Element; value: string }[] = [];
  for (const el of visibleEls) {
    const value = readValue(el, fields.variable);
    if (value === null) {
      unreadable += 1;
      continue;
    }
    if (!seenValues.has(value)) {
      seenValues.add(value);
      values.push(value);
    }
    const matched =
      fields.variable.mode === "literal"
        ? value === fields.variable.expr
        : (re?.test(value) ?? false);
    if (matched) candidates.push({ el, value });
  }

  if (candidates.length === 0) {
    const why =
      fields.variable.mode === "literal"
        ? `集合里有 ${values.length} 个值，但没有一个是「${fields.variable.expr}」`
        : `集合里有 ${values.length} 个值，正则 /${fields.variable.expr}/ 没选中任何`;
    return empty(why, { total, visible, values, unreadable });
  }

  const capped = candidates.length > MAX_TEMPLATE_HITS;
  const picked = capped ? candidates.slice(0, MAX_TEMPLATE_HITS) : candidates;
  const concrete: ConcreteHit[] = [];
  for (const c of picked) {
    const expression = buildBoundExpression(fields.expression, fields.variable, c.value);
    if (expression) concrete.push({ expression, value: c.value, el: c.el });
  }

  /*
    ★ `why` 只说**补充信息**，不再重复「命中 N 个」。

      界面标题行已经说了主结论。上一版 `why` 的第一句也是"命中 N 个可见实例
      （共 M 个节点，可见 K 个）"，于是同一段话连着出现两遍 —— 用户会以为
      是两个不同的数。数字只在一处说，这里只解释"还排除了什么 / 有什么限制"。
  */
  const pieces: string[] = [];
  if (visible !== total) {
    pieces.push(`另有 ${total - visible} 个节点不可见、未计入`);
  }
  if (unreadable) pieces.push(`${unreadable} 个取不到变量值，已排除`);
  if (capped) pieces.push(`超过 ${MAX_TEMPLATE_HITS} 个，只展开前 ${MAX_TEMPLATE_HITS} 个`);
  if (fields.variable.mode === "regex") {
    pieces.push("正则是把集合逐个过滤，不是单一可移植选择器");
  }
  if (fields.variable.kind === "attribute" && !fields.variable.attribute) {
    return { ...empty("变量来源是属性，但没填属性名", { total, visible, values, unreadable }), state: "unsupported" };
  }

  return {
    state: "set",
    visible,
    total,
    selected: candidates.length,
    values,
    unreadable,
    why: pieces.join(" · "),
    concrete,
    capped,
  };
}

// ---------------------------------------------------------------------------
// 采集建议（保守，绝不自动落盘）
// ---------------------------------------------------------------------------

export interface SuggestItem {
  tag: string;
  text: string;
  /** 采集时算出的候选（标准 CSS），用来找共享锚点。 */
  locator_candidates?: { locator: string; basis: string }[];
  /**
   * 这个元素的文本是否**同时**出现在某个属性里（如 `title="V11"`）。
   *
   * ★ 决定推荐 `kind=attribute` 还是 `kind=text`：
   *   属性能用标准 CSS（Selenium / Cypress 通用），文本只能靠 XPath。
   *   实测本仓库真实归档：`div.file-name` 11 个，其中 10 个 `title` 与文本
   *   完全相同（表头那个没有 title）—— 所以属性优先是**有依据的**，
   *   不是偏好。
   */
  text_attribute?: { name: string; value: string } | null;
}

export interface TemplateSuggestion {
  expression: string;
  base: string;
  syntax: TemplateSyntax;
  variable: TemplateVariable;
}

/**
 * 从一批采集结果里找「同模板、只有名字不同」的一族，给一份**预填建议**。
 *
 * ★ 保守到近乎不做事（有意为之）：
 *   - 只在同一 `tag`、共享一个**非位置**候选锚点、文本互异、≥2 条时才给；
 *   - **不从 nth 路径泛化** —— 实测那正是不可靠的部分（重排就错位）；
 *   - `label` **强制留空**：算法分不清这是「文件名」还是「版本」还是「日期」
 *     （本归档里三者混在一起），那是人的语义判断，不能替他编；
 *   - 返回 `null` 时界面明说「没检测到同模板成组元素，请手动填写」。
 *
 * ★ 自动判别（②）：共享锚点是 `tag.class` 形态且这些元素**有文本** →
 *   文本类用 XPath 文本谓词；若锚点带属性比较 → 属性类用 CSS。
 */
export function suggestTemplate(items: SuggestItem[]): TemplateSuggestion | null {
  const group = items.filter((i) => i.text && i.tag);
  if (group.length < 2) return null;
  const tags = new Set(group.map((i) => i.tag));
  if (tags.size !== 1) return null;

  const texts = new Set(group.map((i) => i.text));
  if (texts.size < 2) return null;

  const first = group[0]!; // group.length >= 2 已保证
  const tag = first.tag;

  // 找一个被全组共享的、不含 nth 的候选锚点（`.file-name` 这类）
  const shared = (first.locator_candidates ?? []).find(
    (c) =>
      c.basis !== "positional" &&
      !c.locator.includes(":nth-") &&
      group.every((i) => (i.locator_candidates ?? []).some((x) => x.locator === c.locator)),
  );
  if (!shared) return null;

  /*
    ★ 先判断「文本是否同时存在于某个属性里」，有就用属性类 + 标准 CSS。

      实测依据（本仓库真实归档 `4c9bc87e153fee76`）：
        `div.file-name` 共 11 个，其中 **10 个** `title` 与文本完全相同
        （`<div class="file-name" title="V11">V11</div>`；表头那个没有 title）。
      属性类能产出 `div.file-name[title="{{name}}"]` —— 标准 CSS，
      Selenium / Cypress / querySelectorAll 全都认；而文本类只能靠 XPath，
      可移植性差一截。所以属性优先是**有依据的选择**，不是偏好。
  */
  const attrInfo = group.every((i) => i.text_attribute?.name && i.text_attribute?.value === i.text)
    ? first.text_attribute
    : null;

  let expression: string;
  let variable: TemplateVariable;

  if (attrInfo?.name) {
    // 用共享锚点去掉该属性比较后的形态做 base（锚点本身可能已内含属性）
    const base = shared.locator.replace(new RegExp(`\\[${attrInfo.name}=[^\\]]*\\]`), "");
    expression = `${base}[${attrInfo.name}="{{name}}"]`;
    variable = {
      name: "name", label: "", kind: "attribute", from: "self",
      descendant: "", attribute: attrInfo.name, mode: "literal", expr: first.text,
    };
  } else {
    // 没有可用属性 → 文本类必须走 XPath（标准 CSS 按不了文本）。
    // 建议阶段不猜 DOM 结构，保守用 `self`；取值在子孙上时要人改成 descendant。
    const cls = shared.locator.includes(".") ? shared.locator.split(".").slice(1).join(".") : "";
    const clsToken = cls.split(" ")[0] ?? "";
    const base = clsToken
      ? `//${tag}[contains(concat(" ",normalize-space(@class)," ")," ${clsToken} ")]`
      : `//${tag}`;
    expression = `${base}[normalize-space()="{{name}}"]`;
    variable = {
      name: "name", label: "", kind: "text", from: "self",
      descendant: "", attribute: "", mode: "literal", expr: first.text,
    };
  }

  const check = composeTemplate(expression, variable);
  if (!check.ok) return null; // 建议本身必须能过同一套结构校验
  return { expression, base: check.base, syntax: check.syntax, variable };
}
