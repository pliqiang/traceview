/**
 * 变量模板定位：**一条表达式 + 一个变量 + 一条正则 → 一组同模板元素**。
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
 * ★ 只有一条正则，没有"等于某个值"
 * ================================
 *
 * 这个功能**就是**用来匹配多个的。留一个"等于某个值"的模式，等于给"定位
 * 一个元素"开了第二条路（已经有了 `selector`），而两条路必然不一致。
 *
 * ★ 取值位置不再让人选，从表达式里推出来
 * ======================================
 *
 * 上一版有 `kind`（文本/属性）、`from`（自身/子孙）、`descendant` 三个字段。
 * 用户指出这是冗余：**表达式自己已经说清楚取什么了** ——
 * `[normalize-space()="{{name}}"]` 取文本、`[@title="{{name}}"]` 取 title，
 * 而且 XPath 的 `[.//span[...]]` 本来就能自然地表达"从子孙取"。
 *
 * 推出来的值给**同一个求值器**算，于是「谓词比较的字符串」和「正则测试的
 * 字符串」在构造上就是同一个 —— 不存在"人填的属性名和实际比较的属性不是
 * 同一个"这种不可能自查的错误。推不出来时如实说推不出来，不猜。
 *
 * ★ 唯一真源：`composeTemplate(expression, variable)` 导出 `base` / `syntax` /
 *   `valueExpr`。人只编辑 `expression` 一个字符串。
 *
 * ★ 语法自动判别：文本类变量用 XPath 文本谓词（本归档的文件名是纯文本节点，
 *   标准 CSS 按不了文本）；属性类用标准 CSS（更可移植）。
 *
 * ★ XPath 是 1.0：无 `matches()`、无正则、**无引号转义机制**。所以正则只能
 *   作为对 base 集合结果的 JS 过滤，界面必须显式标注，绝不伪装成一条可移植
 *   选择器。
 */

import { evaluateAll, isElementVisible, type ParsedSelector } from "@/lib/preview/target-outline";
import type { TemplateFields, TemplateVariable } from "@/lib/api/types";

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
  /**
   * 从表达式谓词里推出来的**取值表达式**（相对命中节点求值）。
   *
   * XPath：`normalize-space()="{{name}}"` → `normalize-space()`；
   *        `contains(@title,"{{name}}")` → `@title`。
   * CSS：  `[title="{{name}}"]` → 属性名 `title`。
   *
   * 空串 = 推不出来（例如谓词里嵌套了 `[.//span[...]]`）。那时界面必须
   * 明说推不出来，**不能**退回"猜一个属性名"。
   */
  valueExpr: string;
  /**
   * 从表达式里读出的变量名（`{{file}}` → `file`）。
   *
   * ★ 上层保存时用它，不要再用 `variable.name` —— 两者一旦不一致，
   *   服务端的「占位符恰好一次」校验会 422，而界面看不出原因。
   */
  token: string;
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
  /** 被正则选中的可见实例数。N>1 是**成功**，不是 ambiguous。 */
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
  /** 这次实际用的取值表达式（推不出来时为空串）。 */
  valueExpr: string;
}

/** 超过这个数不再逐个生成具体表达式 / 画框，但 total 仍报完整值。 */
export const MAX_TEMPLATE_HITS = 200;

// ---------------------------------------------------------------------------
// 语法判别
// ---------------------------------------------------------------------------

/**
 * 表达式里那个占位符的**变量名**（`{{file}}` → `file`）。
 *
 * ★ 为什么不固定成 `name`：变量名是人在写表达式时自己决定的，
 *   再让他到另一个输入框里把同一个词抄一遍，就是纯粹的重复劳动，
 *   而且会制造"表达式里写 `{{file}}`、变量标识却是 `name`"这种
 *   自相矛盾的数据 —— 服务端的「占位符恰好一次」校验会直接 422。
 *   所以变量名**从表达式里读**，只有一个真源。
 *
 * ★ 读不到（表达式里还没有 `{{...}}`）才退回 `fallback`，让上层能给出
 *   「占位符缺失」这类可读的错误，而不是拿一个不存在的 token 去找。
 */
export function tokenOf(expression: string, fallback = "name"): string {
  const m = /\{\{\s*([A-Za-z_][\w-]*)\s*\}\}/.exec(expression);
  return m ? m[1]! : fallback;
}

/**
 * 「变量名称」的**实际展示值**。
 *
 * ★ 默认就是 `{{}}` 里那个变量名（用户的原话：「既然是使用 `{{}}` 拼凑的，
 *   那么就默认将 `{{}}` 中的变量名填写」）。留空时用它，不是留空就留空。
 * ★ 它是纯注释、不参与匹配，所以派生值**永远非空**，不会阻断保存
 *   （实测踩到：默认空串 + 后端 min_length=1 → 点保存直接 422）。
 */
export function varDesc(tpl: { expression: string; variable: TemplateVariable }): string {
  return tpl.variable.desc.trim() || tokenOf(tpl.expression, tpl.variable.name);
}

/** `//a[...]` / `./x` / `(//a)[...]` / `xpath=//a` 都算 XPath；其余 CSS。 */
export function detectSyntax(expression: string): TemplateSyntax {
  const s = expression.trim();
  return /^(xpath=|\/\/|\.\/|\(\s*\/\/)/i.test(s) ? "xpath" : "css";
}

/**
 * 模板候选的**稳定标识**。
 *
 * ★ 不要用表达式字符串当标识：改表达式会让"选中值"和"新表达式"不再相等，
 *   于是模板被静默判成「未选用」，人只改了个选择器、保存时模板就丢了
 *   （实测踩到：UI 端到端报 `tplActive: '0'`）。选择必须与内容无关。
 */
export const TEMPLATE_CANDIDATE_KEY = "template:__self__";

/**
 * 把模板**折成一条候选**，让它和普通候选在同一个列表里被选择。
 *
 * ★ 为什么必须这么做（用户指出的问题）：上一版模板是**平行于候选**的第二块
 *   UI，于是"保存时到底存哪一条"变成两套互不知情的数据。用户的原话是
 *   「不保存时是不是就会保留两种定位导致问题」—— 正是。
 *   现在模板就是候选里的一行：选中它 = 用模板；选别的 = 用那条 CSS。
 *   `template` 字段只在"选中模板那一条"时才随保存提交，二者**互斥**
 *   （见 `LocatorDetailPanel` 的 `tplActive`）。
 *
 * ★ 置信度给 90 而不是 100：它能覆盖整族、天然抗重排（比任何单条 nth 强），
 *   但它的匹配是**集合**语义、且正则留空时会比单条宽 —— 给满分等于宣称
 *   它和"唯一命中一个元素"等价，那是不诚实的。
 */
export function templateAsCandidate(tpl: TemplateFields): {
  locator: string;
  confidence: number;
  basis: "template";
  why: string;
  /** 展示用的表达式（`locator` 是稳定标识，不能拿去求值）。 */
  display: string;
} {
  return {
    locator: TEMPLATE_CANDIDATE_KEY,
    confidence: 90,
    basis: "template",
    display: tpl.expression,
    why: tpl.variable.pattern.trim()
      ? `模板 · 覆盖整族（正则 /${tpl.variable.pattern}/）`
      : "模板 · 覆盖整族（不按值过滤）",
  };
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
  if ((before === '"' || before === "'") && (after === '"' || after === "'")) return after;
  return null;
}

// ---------------------------------------------------------------------------
// 取值表达式推导：从谓词左侧反推"拿什么跟变量比"
// ---------------------------------------------------------------------------

/**
 * 从末尾方括号组的内容里推出**取值表达式**。推不出来返回空串。
 *
 * 规则只有三条，都是"表达式本来就这么写"的直接读法：
 *
 * | 表达式谓词                              | 取值表达式        |
 * | --------------------------------------- | ----------------- |
 * | `normalize-space()="{{name}}"`          | `normalize-space()` |
 * | `contains(@title,"{{name}}")`           | `@title`          |
 * | `[title="{{name}}"]`（CSS）             | `title`           |
 *
 * ★ 嵌套在子孙谓词里的（`[.//span[contains(.,"{{name}}")]]`）**故意不支持**：
 *   那个值属于 span、不属于命中节点，用当前节点的 `.` 去求值会得到**另一个
 *   字符串**，然后正则就会在错的字符串上通过 —— 一个会说谎的匹配。宁可
 *   明说"推不出来，请把取值写成命中节点自己的谓词"。
 */
function deriveValueExpr(groupContent: string, token: string, syntax: TemplateSyntax): string {
  const idx = groupContent.indexOf(token);
  if (idx < 0) return "";
  // 去掉占位符两侧的引号，取左侧作为"取值表达式 + 一个比较算子"的原文
  let left = groupContent.slice(0, idx);
  if (!left) return "";
  const last = left[left.length - 1];
  if (last !== '"' && last !== "'") return "";
  left = left.slice(0, -1).trim();
  if (!left) return "";

  if (syntax === "css") {
    // `title=` / `title*=` / `title^=` / `title$=` / `title~=` / `title|=`
    const m = /^([A-Za-z_][\w-]*)\s*[*^$~|]?=$/.exec(left);
    return m ? m[1]! : "";
  }

  /*
    ★ 子孙谓词一律拒绝。判断依据：取值表达式左侧还残留 `[` 或 `//` 或 `(`
      之外的层级符号 —— 一旦出现，说明这个值不是命中节点自己身上的。

      例如 `.//span[contains(.,` 里，被比较的是 span 的 `.`，不是命中节点的
      `.`。用命中节点求值会得到外层文本，正则照样能通过 —— 但那是错的。
  */
  if (left.includes("[") || left.includes("//") || left.includes("/")) return "";

  // `expr="..."` / `expr!="..."`
  if (left.endsWith("=")) {
    let e = left.slice(0, -1).trim();
    if (e.endsWith("!")) e = e.slice(0, -1).trim();
    return e;
  }
  // `contains(expr,"...")` / `starts-with(expr,"...")`
  const fn = /^(?:contains|starts-with)\s*\(\s*([\s\S]+?)\s*,$/.exec(left);
  if (fn) {
    const inner = fn[1]!.trim();
    return inner.includes("(") || inner.includes("/") ? "" : inner;
  }
  return "";
}

// ---------------------------------------------------------------------------
// 拼接真源
// ---------------------------------------------------------------------------

/**
 * 从 `expression` 派生 `base` / `syntax` / `valueExpr`。失败给出可显示的原因。
 *
 * 结构约束（违反即禁用保存，服务端也会 422）：
 * 1. `{{name}}` 恰好一次；
 * 2. 在**末尾**的最后一个顶层方括号组内，且该组之后没有任何内容；
 * 3. 占位符被引号包裹。
 *
 * ★ `valueExpr` 推不出来**不算** compose 失败：表达式本身仍然能选中元素
 *   （把值代进去就行），只是我们说不出"这个节点该拿哪个字符串来比正则"。
 *   那种情况下探针报 `unsupported` 并明说原因，不编一个属性名。
 */
export function composeTemplate(
  expression: string,
  variable: TemplateVariable,
): ComposeResult {
  /*
    ★ 变量名**从表达式里读**，不用 `variable.name` 当权威。

      理由（用户指出的）：变量名是人在写 `{{file}}` 时自己决定的，再让他到
      另一个输入框里抄一遍，纯粹是重复劳动，还会制造"表达式写 `{{file}}`、
      变量标识却是 `name`"这种自相矛盾的数据（服务端会 422）。
      所以这里以表达式为唯一真源；`variable.name` 只在表达式里**没有**占位符
      时兜底，好让错误消息能说清"你缺了占位符"而不是拿错 token 去找。
  */
  const resolved = tokenOf(expression, variable.name);
  const token = `{{${resolved}}}`;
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
  const groupContent = expression.slice(group.start + 1, group.end - 1);
  const valueExpr = deriveValueExpr(groupContent, token, syntax);

  return { ok: true, base, syntax, valueExpr, token: resolved };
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
// 取值：把派生出来的取值表达式在**单个节点**上求值
// ---------------------------------------------------------------------------

function parsedFor(fields: { base: string; syntax: TemplateSyntax }): ParsedSelector {
  const q = fields.syntax === "xpath" ? fields.base.replace(/^xpath=/i, "") : fields.base;
  return { kind: fields.syntax, query: q, nth: null, inFrame: false };
}

/**
 * 在命中节点上求值取值表达式，得到"谓词实际拿来做比较的那个字符串"。
 *
 * ★ **绝不 trim**：`[normalize-space()="{{name}}"]` 里做归一化的是表达式自己，
 *   我们若再 trim 一次，就会让"正则通过但 XPath 不选它"成为可能 —— 一个只在
 *   我们自己这边成立的匹配。原样返回才是诚实的。
 * ★ XPath 用 `STRING_TYPE`：值可能是 `concat(...)` 的结果，不是节点集
 *   （实测 `FIRST_ORDERED_NODE_TYPE` 会抛 "The result is not a node set"）。
 */
function readValueFrom(
  doc: Document,
  el: Element,
  syntax: TemplateSyntax,
  valueExpr: string,
): string | null {
  if (!valueExpr) return null;
  try {
    if (syntax === "css") {
      return el.getAttribute(valueExpr);
    }
    const r = doc.evaluate(valueExpr, el, null, XPathResult.STRING_TYPE, null);
    return r.stringValue;
  } catch {
    return null;
  }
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
    unreadable: 0, why, concrete: [], capped: false, valueExpr: "", ...partial,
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
  */
  const effective: TemplateFields = {
    ...fields,
    base: composed.base,
    syntax: composed.syntax,
  };

  if (!composed.valueExpr) {
    return {
      ...empty(
        "从表达式里推不出变量取哪个值（取值位置必须写在命中节点自己的谓词里；" +
          "嵌套在子孙谓词里的写法推不出来）",
      ),
      state: "unsupported",
    };
  }

  let re: RegExp | null = null;
  if (fields.variable.pattern.trim()) {
    try {
      re = new RegExp(fields.variable.pattern);
    } catch (e) {
      return {
        ...empty(`正则无效：${(e as Error)?.message ?? String(e)}`),
        state: "unsupported",
      };
    }
  }
  /*
    ★ 正则留空 = **不额外过滤，整族都算命中**。

      为什么这是合法状态而不是"没填完"：表达式本身已经把这一族收窄了
      （`div.file-name[title="{{name}}"]` 的 base 就是 `div.file-name`），
      再强制填一条正则是**形式主义** —— 人只能写 `^.+$`，一个什么都不筛的
      正则，而它会让人误以为"不写正则就不成立"。

      实测踩到：新建模板时 pattern 默认为空，而后端当时是 min_length=1，
      **保存直接 422**，界面上却看不出任何提示。留空合法才是诚实的契约。
  */
  const hasPattern = !!re;

  const parsed = parsedFor(effective);
  const result = evaluateAll(doc, parsed);
  if (!result.ok) {
    return { ...empty(result.why), state: "unsupported" };
  }
  // `evaluateAll` 已经把 `doc === null` 转成 `{ok:false}` 了，这里它必定非空；
  // 但 TS 的类型收窄看不到那条路径，所以显式再判一次（不是死代码）。
  if (!doc) {
    return { ...empty("读不到 iframe 文档（可能跨源）"), state: "unsupported" };
  }

  const visibleEls = result.elements.filter(isElementVisible);
  const total = result.elements.length;
  const visible = visibleEls.length;
  if (total === 0) {
    return empty("集合选择器在这一屏里一个也没命中", { total, visible, valueExpr: composed.valueExpr });
  }

  const values: string[] = [];
  const seenValues = new Set<string>();
  let unreadable = 0;
  const candidates: { el: Element; value: string }[] = [];
  for (const el of visibleEls) {
    const value = readValueFrom(doc, el, effective.syntax, composed.valueExpr);
    if (value === null) {
      unreadable += 1;
      continue;
    }
    // 空串算"取不到"：一个空名字不表达任何判断，静默收进来会让 ×N 虚高
    if (!value) {
      unreadable += 1;
      continue;
    }
    if (!seenValues.has(value)) {
      seenValues.add(value);
      values.push(value);
    }
    if (!hasPattern || re!.test(value)) candidates.push({ el, value });
  }

  if (candidates.length === 0) {
    const why = hasPattern
      ? unreadable
        ? `集合里有 ${values.length} 个值，正则 /${fields.variable.pattern}/ 没选中任何；另有 ${unreadable} 个取不到值`
        : `集合里有 ${values.length} 个值，正则 /${fields.variable.pattern}/ 没选中任何`
      : `集合里的 ${visible} 个节点全部取不到变量值`;
    return empty(why, { total, visible, values, unreadable, valueExpr: composed.valueExpr });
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
    valueExpr: composed.valueExpr,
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
   * ★ 决定推荐"属性 + 标准 CSS"还是"文本 + XPath"：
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

/** 正则字面量转义：让"用观察到的值拼一条正则"不会拼出语法坏掉的东西。 */
function reEscape(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * 从一批**真实取值**推一条正则（`suggestPattern` 的对外名字）。
 *
 * ★ 单独导出而不是让人直接调 `suggestPattern`：后者是内部实现名，
 *   将来换算法时调用方不用改。语义就一句：给真实取值，返回一条
 *   **绝不用 `.+`** 的正则；推不出来返回空串（调用方必须如实显示"推不出来"）。
 */
export function suggestPatternFor(values: string[]): string {
  return suggestPattern(values);
}

/**
 * 诊断「集合选择器（base）是不是太宽了」——**这次出错的正因**。
 *
 * 实测：用户在 `//div` 上写 `>([^<]*)`，界面报「命中 8 个」，看起来成功了。
 * 但那 8 个全是**容器 div**（`main-wrapper` / `page-right` / `micro-content`），
 * 它们的 `normalize-space()` 是**整棵子树的拼接文本**（实测 62 万字符），
 * 里面混着 `<style>` 的 CSS 源码，`>` 自然匹配得到。
 * 而真正想要的 `div.file-name` 那 11 个（文件名列）**一个都不匹配**。
 *
 * 也就是说：正则没错，是**集合选错了** —— 集合里装的不是"文件名这一族"，
 * 而是"所有 div"，其中包含整页容器。这类错误在界面上表现为"命中 N 个"，
 * 但 N 个元素里没有一个是人想要的。
 *
 * 本函数给出**可显示的诊断**（不自动改 base，改 base 是人的判断）：
 * - `tooWide`：base 只是 `//tag` 或 `tag` 这种没有锚点的形态 → 集合过宽；
 * - `hugeValues`：取到的值里存在「长度远超正常」的（容器拼接文本的特征）。
 */
export function diagnoseBase(base: string, values: string[]): {
  tooWide: boolean;
  hugeValues: number;
  hint: string;
} {
  const b = base.trim();
  // `//div` / `//div[1]` / `div` —— 没有任何 class/属性锚点
  const noAnchor =
    /^\/\/[A-Za-z][\w-]*(\[\d+\])?$/.test(b) || /^[A-Za-z][\w-]*$/.test(b);
  // 正常字段值很少超过 200 字符；容器拼接文本动辄几万
  const huge = values.filter((v) => v.length > 200);
  const tooWide = noAnchor || huge.length > 0;
  let hint = "";
  if (huge.length > 0) {
    hint =
      `集合里有 ${huge.length} 个值长度超过 200 字符 —— 说明选中的是**容器**，` +
      `它们的文本是整棵子树的拼接（正则很容易在拼接文本里误命中）。` +
      `给 base 加一个 class 锚点（如 div.file-name）再验。`;
  } else if (noAnchor) {
    hint =
      `集合选择器 ${b} 没有任何锚点，等于"文档里所有 ${b.replace(/^\/\/|\[.*$/g, "")}"，` +
      `里面会包含整页容器。给 base 加 class / 属性锚点再验。`;
  }
  return { tooWide, hugeValues: huge.length, hint };
}


/**
 * 从观察到的族内值给一条**起始正则**。**绝不返回 `.+`**。
 *
 * ★ 为什么不给宽松正则：`变量值禁止使用 .+，这个匹配范围太广了`（用户原话）。
 *   `.+` 能匹配任何非空串，等于什么都不筛 —— 那张卡片会显示「命中 N 个」
 *   而 N 把表头、操作列、甚至别的列全算进去了。**一个会说谎的指标比没有更糟**：
 *   人看到"命中 11 个"会以为模板对了。
 *
 * ★★ 实测（真实归档 `4c9bc87e153fee76` 的 `div.file-name`，10 个正样本
 *    + 表头「文件名」这个负样本）：
 *
 *   | 策略        | 命中正样本 | 误报负样本 | 换一页还成立吗 |
 *   | ----------- | ---------: | ---------: | -------------- |
 *   | `^V\d+$`    |        5/10 |          0 | **成立**（真泛化）   |
 *   | 精确列举    |       10/10 |          0 | **不成立**（锁死在这一页） |
 *   | `^.+$`      |       10/10 |          1 | 成立但等于不筛 |
 *
 *   这张表就是全部设计依据：
 *   · 精确列举看着"最准"（10/10、0 误报），但它把**这一页的字面值**写死，
 *     翻页/换一批文件立刻漏选 —— 它是个**会过期的正确**。
 *   · 所以精确列举只作为**兜底**，并且要在界面上明确标成"锁死在这几个值"，
 *     不能让人误以为它和 `^V\d+$` 是一个档次的泛化。
 *   · 真正值得优先的是**能泛化且不误报**的那一类（同前缀+数字 / 同形状）。
 *
 * 顺序（前三条都是"泛化"，第四条是兜底）：
 * 1. 同一前缀 + 数字 → `^V\d+$`
 * 2. 同一前缀 + 数字 + 同一后缀 → `^v\d+\.log$`
 * 3. 同长 + 逐位字符类一致 → `^\d{4}-\d{2}-\d{2}$`
 * 4. 精确列举（兜底，会过期）
 */
function suggestPattern(values: string[]): string {
  const uniq = Array.from(new Set(values));
  if (!uniq.length) return "";

  // 1. 同一前缀 + 数字
  const prefixed = uniq.map((v) => /^(.*?)(\d+)$/.exec(v));
  if (prefixed.every(Boolean)) {
    const prefixes = new Set(prefixed.map((x) => x![1]!));
    if (prefixes.size === 1) {
      return `^${reEscape([...prefixes][0]!)}\\d+$`;
    }
  }
  // 2. 同一前缀 + 数字 + 同一后缀
  const preSuf = uniq.map((v) => /^(.*?)(\d+)(\D+)$/.exec(v));
  if (preSuf.every(Boolean)) {
    const prefixes = new Set(preSuf.map((x) => x![1]!));
    const suffixes = new Set(preSuf.map((x) => x![3]!));
    if (prefixes.size === 1 && suffixes.size === 1) {
      return `^${reEscape([...prefixes][0]!)}\\d+${reEscape([...suffixes][0]!)}$`;
    }
  }

  /*
    3. 同长 + 逐位字符类一致 → 形状正则。
       `2026-07-29 / 2026-01-05 / 2024-12-31` → `^\d{4}-\d{2}-\d{2}$`
       这是**真正有用**的一类（日期、编号），依据是可验证的形状，
       不是猜语义。
  */
  const shape = shapePattern(uniq);
  if (shape) return shape;

  /*
    4. 精确列举（兜底）。
       不是泛化，但至少**当前这一页一定正确**；超过 12 个只列前 12 个
       （旧代码在这里拼了个 `|…` 的尾巴，那会让正则语法直接坏掉 ——
       `…` 不是合法分支，已删）。
  */
  const shown = uniq.slice(0, 12);
  const body = shown.map(reEscape).join("|");
  return `^(?:${body})$`;
}

/**
 * 这条正则是不是**只锁死在这一页的字面值**（即第 4 档兜底）。
 *
 * ★ 界面必须能区分"真泛化"和"精确列举"：两者都显示「命中 N 个」，
 *   但前者换一页仍然成立，后者换一批文件就漏选。不标出来，
 *   人会拿一条只对当前页有效的正则去当长期资产。
 *
 * ★ 判据不能简单搜 `?`/`+`：精确列举是 `^(?:V11|V9|…)$`，里面本来就有 `?:`
 *   （非捕获组）—— 按"出现 `?` 就算泛化"判会把**恰恰该警告的那一条**
 *   判成泛化（实测踩到：这条断言一开始就是红的）。
 *   正确做法：先把 `(?:` 这种**结构记号**剥掉，再看还有没有
 *   "可变宽度"的东西（量词、字符类、`\d` 这类）。
 */
export function isLiteralOnly(pattern: string): boolean {
  const p = pattern.trim();
  if (!p) return false; // 空 = 不筛，是合法状态，不该被标成"仅本页有效"
  // 剥掉非捕获组记号（它描述结构，不描述可接受的字符）
  const body = p.replace(/\(\?:/g, "(");
  // 剩下的东西里出现任何"可变宽度"标记 → 是真泛化
  if (/\\[dDwWsS]/.test(body)) return false; // \d \w \s …
  if (/\{\d+(,\d*)?\}/.test(body)) return false; // {4} {2,3} {3,}
  if (/\[[^\]]*\]/.test(body)) return false; // 字符类
  if (/[*+]/.test(body)) return false; // * +
  // 剩下的 `?` 只可能是 `(x)?` 这种可选分支 → 也算泛化；纯字面量分支不会有它
  if (/\?/.test(body)) return false;
  return true;
}

/**
 * 逐位字符类：所有样本同长、且每一位在全体样本里落在同类字符上时，
 * 生成 `^\d{4}-\d{2}-\d{2}$` 这种紧凑形状。
 *
 * ★ 只认三类字符（数字 / 字母 / 其它字面），并且**必须有至少一处连续 ≥2 个
 *   同类**才返回 —— 否则 `V11` 会退化成 `^[A-Za-z]\d{2}$`，那已经比精确列举
 *   宽了却没带来任何可读性收益。宁可精确列举。
 */
function shapePattern(values: string[]): string | null {
  const len = values[0]!.length;
  if (!len || values.some((v) => v.length !== len)) return null;
  const cls = (ch: string): string =>
    /\d/.test(ch) ? "d" : /[A-Za-z]/.test(ch) ? "a" : "l";
  let out = "";
  let ranLong = false;
  let i = 0;
  while (i < len) {
    const c = cls(values[0]![i]!);
    let j = i;
    // 这一位在所有样本里必须同类
    while (j < len && values.every((v) => cls(v[j]!) === c)) j += 1;
    const run = j - i;
    if (run < 2) {
      // 单字符位：字面量（所有样本这一位必须**完全同一个字符**）
      const ch = values[0]![i]!;
      if (!values.every((v) => v[i] === ch)) return null;
      out += reEscape(ch);
      i += 1;
      continue;
    }
    if (c === "l") return null; // 字面类不泛化
    const atom = c === "d" ? "\\d" : "[A-Za-z]";
    out += run === 1 ? atom : `${atom}{${run}}`;
    ranLong = true;
    i = j;
  }
  return ranLong ? `^${out}$` : null;
}

/**
 * 从一批采集结果里找「同模板、只有名字不同」的一族，给一份**预填建议**。
 *
 * ★ 保守到近乎不做事（有意为之）：
 *   - 只在同一 `tag`、共享一个**非位置**候选锚点、文本互异、≥2 条时才给；
 *   - **不从 nth 路径泛化** —— 实测那正是不可靠的部分（重排就错位）；
 *   - `desc` **强制留空**：算法分不清这是「文件名」还是「版本」还是「日期」
 *     （本归档里三者混在一起），那是人的语义判断，不能替他编；
 *   - 返回 `null` 时界面明说「没检测到同模板成组元素，请手动填写」。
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

  const pattern = suggestPattern(group.map((i) => i.text));
  if (!pattern) return null;

  let expression: string;
  let variable: TemplateVariable;

  if (attrInfo?.name) {
    // 用共享锚点去掉该属性比较后的形态做 base（锚点本身可能已内含属性）
    const base = shared.locator.replace(new RegExp(`\\[${attrInfo.name}=[^\\]]*\\]`), "");
    expression = `${base}[${attrInfo.name}="{{name}}"]`;
    variable = { name: "name", desc: "", pattern };
  } else {
    // 没有可用属性 → 文本类必须走 XPath（标准 CSS 按不了文本）。
    const cls = shared.locator.includes(".") ? shared.locator.split(".").slice(1).join(".") : "";
    const clsToken = cls.split(" ")[0] ?? "";
    const base = clsToken
      ? `//${tag}[contains(concat(" ",normalize-space(@class)," ")," ${clsToken} ")]`
      : `//${tag}`;
    expression = `${base}[normalize-space()="{{name}}"]`;
    variable = { name: "name", desc: "", pattern };
  }

  const check = composeTemplate(expression, variable);
  if (!check.ok) return null; // 建议本身必须能过同一套结构校验
  return { expression, base: check.base, syntax: check.syntax, variable };
}
