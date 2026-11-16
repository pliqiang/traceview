import { getCssSelector } from "css-selector-generator";

/**
 * 元素 → **稳定、可读、标准 CSS** 的定位（生成侧）。
 *
 * ★ 为什么用成熟库而不是自己写：
 *   本仓库实测过两版自研（三条规则的 XPath 原型、按 ROBULA+ 思路的逐级特化），
 *   指标与 `css-selector-generator` 相当（含索引 31~32/75、平均 28~38 字符），
 *   但那是"我写的、我来测"，而这是**有测试维护的成熟库**。
 *   调研结论见 `docs/locator-strategy-review.md` §3.4。
 *
 * ★ 它解决的是「可读、好维护」，**不提升跨快照稳定性**：
 *   实测跨快照命中 29/41，与旧的 `nth-of-type` 路径持平。
 *   稳定性瓶颈在页面结构本身（`.file-size` 这类 class 在新版页面里整个消失），
 *   任何生成算法都救不了 —— 那要靠修复侧（同一份文档 §6③）。
 *
 * ★ 三个刻意的取舍：
 *
 * 1. **产物是标准 CSS，不是 Playwright 私有语法**。
 *    `internal:text="最近访问"i` 这类只有 Playwright 认，Selenium / Cypress /
 *    纯 `querySelectorAll` 都用不了 —— 那就不是"资产"。
 *
 * 2. **不用文本作为主定位**。
 *    实测 45 条"文本定位"里 33 条是日期/版本号（`2026-07-29 19:00 | 姜添艳`），
 *    文件一改就废。文本类候选只保留在 `href`/`src`/`title` 这种**受控属性**上。
 *
 * 3. **类名用精确匹配**。
 *    `contains(@class, "file-name")` 是子串匹配，`file-name` 会命中 22 个
 *    （真值 11，另一半是 `file-name-input` 这类前缀撞车）。本库按类名 token 处理，
 *    没有这个坑。
 */

/**
 * 状态词 / 动态类名黑名单。
 *
 * ★ 状态类必须排除：`active`、`selected`、`open` 会随交互变化。
 *   实测把 `active-menu` 当稳定类的那一版，换一屏后该 class 从 1 个变 0 个，
 *   整个 selector 直接断掉（`docs/locator-strategy-review.md` §3.2）。
 * ★ hash / 框架类名同理：`css-xxxx`、`sc-yyyy`、`data-v-*` 每次构建都变。
 */
const DYNAMIC_CLASS_PATTERNS = [
  // 框架生成的类名前缀
  /^\.?(css-|sc-|jsx-|_|svelte-|v-|emotion-)/i,
  // 构建 hash
  /[a-f0-9]{8,}/i,
  // 四位以上纯数字（列表项序号、时间戳片段）
  /\d{4,}/,
];

const STATE_CLASS_WORDS = new Set([
  "active",
  "active-menu",
  "selected",
  "open",
  "opened",
  "show",
  "shown",
  "visible",
  "hidden",
  "hover",
  "hovered",
  "focus",
  "focused",
  "checked",
  "disabled",
  "expanded",
  "collapsed",
  "current",
  "cur",
  "on",
]);

/** 某个 class token 是不是"会变"的。 */
function isDynamicClass(token: string): boolean {
  if (!token) return true;
  if (token.startsWith("tvr-")) return true; // 我们自己的高亮/描框类
  if (STATE_CLASS_WORDS.has(token.toLowerCase())) return true;
  return DYNAMIC_CLASS_PATTERNS.some((re) => re.test(token));
}

/**
 * 是不是**我们自己注入进 iframe** 的东西。
 *
 * ★ 必须挡掉：描框会往元素上写 `data-tv-loc` / `data-tv-loc-active` 等属性，
 *   编号/探针会往 `<body>` 里插节点。生成器只要看见这些属性，就会产出
 *   `[data-tv-loc]` 这种候选 —— 它在预览里"唯一命中"（因为描框关着时
 *   全页面只有选中的那一个元素带这个属性），**拿出去一个都用不了**。
 *
 *   实测踩到：左导航第 1 条的候选里出现了 `[data-tv-loc]`，探针还给了绿勾。
 *   一个恒亮的勾比没有勾更糟。
 */
const OUR_MARK_PATTERN = /data-tv[rl]?-|\.tvr-/;

/**
 * **运行时/工具注入标记** —— 一律不当锚点。
 *
 * ★ 为什么不并进 `OUR_MARK_PATTERN`：两者来源不同，混在一起会让"我们自己
 *   注入的"与"回放工具注入的"变成同一件事，而它们将来要分别演进
 *   （我们的前缀会改，工具的名字由工具决定）。
 *
 * - `data-tv*` / `.tvr-`：**我们**（描框、预览）注入的。人看着预览觉得
 *   "这个选择器好使"，但归档里根本没有这些属性 → 拿出去必失效。
 * - `__playwright_*` / `__puppeteer_*` / `__selenium_*`：**回放/录制工具**
 *   在运行时注入的。它们出现在 DOM 里说明录制工具当时接管了页面，
 *   同样不属于页面本身，同样拿出去（别的浏览器/别的工具）必然失效。
 *
 * ★ 实测的坑：真实归档里出现过 `[__playwright_checked_]` 候选，该属性在
 *   归档 HTML 上求值 hits=0（它只在 Playwright 接管时才存在）。
 *   一个"唯一命中"却在实际页面上求不到的选择器，比没有候选更糟：
 *   它会被当成可用答案交出去。
 *
 * ★ 用 `(?:^|[\[\.\s#:])` 把匹配限定在"标记的开头"，避免把
 *   `x__playwright_foo` 这种正常名字误杀。
 *
 * ★ **必须与 `traceview/view/candidates.py` 的 `RUNTIME_MARK_PATTERN` 逐字一致**：
 *   前端上报的候选与后端复算的候选会并排展示，两侧判据不同就会出现
 *   "同一元素上报里有、复算里没有"，而那种分歧无法自查。
 */
const RUNTIME_MARK_PATTERN = /(?:^|[\[\.\s#:])(?:__playwright_|__puppeteer_|__selenium_)/i;

/** 归一的"不当锚点"判据：命中任一即丢弃该候选（与后端 `_has_disallowed_mark` 同义）。 */
function hasDisallowedMark(selector: string): boolean {
  return OUR_MARK_PATTERN.test(selector) || RUNTIME_MARK_PATTERN.test(selector);
}

/**
 * 一条定位候选 + 它的置信度。
 *
 * ★ 为什么要多候选而不是只给一条：
 *   同一个元素有几种**互相独立**的表达方式，它们的失效条件不同 ——
 *   这正是"资产不至于一变就不能用"的关键。
 *   （注意：同一个生成器换个写法给 8 条**不算**多候选，实测那种候选
 *   互相是同生共死的变体，跨快照零提升。必须是不同来源。）
 */
export interface LocatorCandidate {
  /** 定位字符串（标准 CSS）。 */
  locator: string;
  /** 0–100。越高越可信。规则见 `confidenceOf`。 */
  confidence: number;
  /** 这条靠什么成立，直接显示给人看。 */
  basis: LocatorBasis;
  /** 一句话说明为什么是这个分数。 */
  why: string;
}

export type LocatorBasis =
  /** 测试钩子：data-testid / data-test / data-cy / data-auto —— 应用显式留下的 */
  | "testHook"
  /** 人工 id */
  | "id"
  /** 受控属性（href/src/title/alt/name/role） */
  | "attribute"
  /** 应用语义 class（唯一） */
  | "class"
  /** 祖先作用域 + 自身 class */
  | "scoped"
  /** 只能靠位置序号 */
  | "positional"
  /**
   * 变量模板：一条表达式 + 一个正则覆盖**一整族**元素。
   *
   * ★ 它不是"一条 CSS"，求值方式也不同（要按变量绑定后逐实例验），
   *   所以单列一种 basis —— 界面上必须能和普通候选区分开，
   *   否则人会以为"点它就能拿到一条可移植选择器"。
   */
  | "template";

/**
 * 置信度规则（0–100）。
 *
 * ★ 打分依据不是"看起来稳"，而是**实测**：
 *   · `data-auto` 类测试钩子：本仓库归档里有 134 处、123 个值，
 *     且是应用自己写死的语义值（`createFile`/`showShareMenu`）。
 *     改版时最不容易动 —— elbe 那套人工资产库也优先用它。
 *   · 唯一 class：实测 16/16 唯一命中，但 class 可能被重命名。
 *   · 位置序号：只要页面结构变（增删列表项、调顺序）就错位。
 *     实测这是我们 70/75 条的历史包袱，必须是低分。
 */
const BASE_SCORE: Record<LocatorBasis, number> = {
  testHook: 95,
  id: 90,
  attribute: 80,
  class: 70,
  scoped: 60,
  positional: 25,
  // ★ 模板的分数由 `templateAsCandidate` 直接给，不走这条表。
  //   留一个值是为了让 `Record` 完整（漏一个键 TS 会在别处报错，
  //   而不是在运行时静默算出 NaN）。
  template: 90,
};

/** 从选择器字符串反推它是靠什么成立的。 */
export function basisOf(selector: string): LocatorBasis {
  if (/\[\s*data-(testid|test|test-id|cy|qa|auto|automation-id)\s*[~|^$*]?=/.test(selector)) {
    return "testHook";
  }
  if (/(^|[\s>+~(])\?*#[A-Za-z][\w-]*/.test(selector)) return "id";
  // 含位置序号 → 低分，不管前面多么像有锚点
  if (/:nth-(of-type|child)\(/.test(selector)) return "positional";
  if (/\[\s*(href|src|title|alt|name|role|type|aria-label)\s*[~|^$*]?=/.test(selector)) {
    return "attribute";
  }
  // 有空格 = 祖先作用域 + 后代
  if (/\s/.test(selector.trim())) return "scoped";
  return "class";
}

/** 置信度 + 一句话理由。 */
export function confidenceOf(selector: string): { score: number; basis: LocatorBasis; why: string } {
  const basis = basisOf(selector);
  let score = BASE_SCORE[basis];
  const notes: string[] = [];

  // 长度惩罚：越长越可能嵌了偶然结构。实测 76 → 28 字符是明显改善。
  if (selector.length > 60) {
    score -= 10;
    notes.push(`偏长（${selector.length} 字符）`);
  }
  // 只靠 tag 名（`img`、`div`）几乎等于没定位
  if (/^[a-z]+$/.test(selector)) {
    score -= 25;
    notes.push("只有标签名");
  }
  // 后代深度惩罚：`a b c d` 这种每多一层就多一个断点
  const depth = selector.split(/\s+/).length - 1;
  if (depth > 2) {
    score -= (depth - 2) * 5;
    notes.push(`后代 ${depth} 层`);
  }

  const label: Record<LocatorBasis, string> = {
    testHook: "测试钩子",
    id: "唯一 id",
    attribute: "受控属性",
    class: "唯一 class",
    scoped: "祖先作用域",
    positional: "只能靠位置",
    template: "变量模板",
  };
  return {
    score: Math.max(0, Math.min(100, score)),
    basis,
    why: notes.length ? `${label[basis]}，${notes.join("、")}` : label[basis],
  };
}

/**
 * 生成一个元素的多条定位候选，按置信度降序。
 *
 * ★ 候选必须**来源不同**才有多候选的价值：这里刻意用不同的锚点类型
 *   各生成一条，而不是同一个锚点换写法（实测那种零提升）。
 *   去重按**字符串不同**，同时保证每条都在当前文档里唯一命中该元素。
 */
export function locatorCandidates(el: Element): LocatorCandidate[] {
  const doc = el.ownerDocument;
  const raw: string[] = [];

  // 1) 主定位：成熟库给的（它内部按 id→attribute→class→tag→位置 优先级挑）
  try {
    const main = locatorFor(el);
    if (main && !main.includes(":scope")) raw.push(main);
  } catch {
    /* ignore */
  }

  // 2) 补充：测试钩子（库不保证优先选它，但它是我们最想要的）
  const tag = el.tagName.toLowerCase();
  for (const a of ["data-testid", "data-test", "data-cy", "data-auto"]) {
    const v = el.getAttribute(a);
    if (!v) continue;
    raw.push(`[${a}="${v.replace(/"/g, '\\"')}"]`);
  }

  // 3) 补充：唯一 class（库可能已经用了，去重会处理）
  for (const c of Array.from(el.classList)) {
    if (!c || c.startsWith("tvr-") || isDynamicClass(c)) continue;
    raw.push(`${tag}.${CSS.escape(c)}`);
    break; // 一个就够，多了是"同一锚点换写法"
  }

  // 4) 兜底：祖先作用域（用父级唯一 class / id + 自身）
  const parent = el.parentElement;
  if (parent) {
    if (parent.id) {
      raw.push(`#${CSS.escape(parent.id)} > ${tag}`);
    } else {
      for (const pc of Array.from(parent.classList)) {
        if (!pc || pc.startsWith("tvr-") || isDynamicClass(pc)) continue;
        raw.push(`.${CSS.escape(pc)} ${tag}`);
        break;
      }
    }
  }

  // 验证唯一命中 + 去重 + 打分
  const seen = new Set<string>();
  const out: LocatorCandidate[] = [];
  for (const sel of raw) {
    if (!sel || seen.has(sel)) continue;
    // ★ 不该当锚点的标记（我们自己注入的 + 回放工具注入的）一律丢弃：
    //   它们在预览里"唯一命中"，拿出去一个都用不了
    if (hasDisallowedMark(sel)) continue;
    seen.add(sel);
    let ok = false;
    try {
      const list = doc.querySelectorAll(sel);
      ok = list.length === 1 && list[0] === el;
    } catch {
      ok = false;
    }
    // ★ 不唯一的一律丢弃：留一条会命中多个的候选，等于留一个会说谎的定位
    if (!ok) continue;
    const { score, basis, why } = confidenceOf(sel);
    out.push({ locator: sel, confidence: score, basis, why });
  }
  out.sort((a, b) => b.confidence - a.confidence);
  return out;
}

/**
 * 生成一个元素的定位。
 *
 * 返回的字符串保证在当前文档里**唯一命中该元素**（库内部会验证；
 * 验证失败时它退化成 scope 选择器，仍是唯一但要结合 root 使用）。
 * 刻意**不做**"唯一性兜底"：库给的兜底是 `:scope`，那在 iframe 顶层无意义，
 * 真失败时宁可让它抛错，让调用方决定（见 `safeLocator`）。
 */
export function locatorFor(el: Element): string {
  return getCssSelector(el, {
    // 优先级：id → 属性 → 语义 class → tag → 位置序号
    // ★ 位置序号放最后，且只在前面都不唯一时才会被用到
    selectors: ["id", "attribute", "class", "tag", "nthoftype", "nthchild"],
    blacklist: [
      // 黑名单作用于整条候选选择器（库的语义），所以按类名模式给
      // ★ 不该当锚点的标记（我们注入的 data-tv-loc 等 + 回放工具注入的
      //   __playwright_* 等）都不属于页面，必须排除
      OUR_MARK_PATTERN,
      RUNTIME_MARK_PATTERN,
      ...DYNAMIC_CLASS_PATTERNS,
      ...Array.from(STATE_CLASS_WORDS).map((w) => new RegExp(`\\.${w}(?![\\w-])`, "i")),
    ],
    // 防组合爆炸：本库默认是穷举式搜索，大页面上不设上限会很慢
    maxCombinations: 100,
    maxCandidates: 100,
    // ★ 不传 `maxResults`：`getCssSelector` 的参数类型把它排除了
    //   （它在内部固定 `maxResults: 1` 再取第一个）。要全部候选得用
    //   `cssSelectorGenerator` 生成器函数 —— 实测那 8 条候选互相是同一锚点
    //   的变体，跨快照零提升，所以这里刻意只要一条。
  });
}

/**
 * 生成定位，失败时退回旧行为。
 *
 * ★ 为什么要兜底：采集是**主流程**，一个元素生成不出定位不该让整批失败。
 *   但兜底值必须**明确可辨认**（`tag` 单段），让人一眼看出"这条不可靠"，
 *   而不是悄悄给一个看起来正常的路径。
 */
export function safeLocator(el: Element): string {
  try {
    const sel = locatorFor(el);
    // ★ 命中"不该当锚点"的标记（我们注入的 / 工具注入的）等于给出一个
    //   只在预览或特定工具下成立的定位
    if (sel && !sel.includes(":scope") && !hasDisallowedMark(sel)) return sel;
  } catch {
    /* 落到下面 */
  }
  return el.tagName.toLowerCase();
}

/**
 * 这个元素的定位**是否只能靠位置序号**（= 不可靠）。
 *
 * 用途：采集时给这类元素打标记，界面上说出来。
 * 不说的话，人会把"第 3 个 div"当成稳定定位存进资产库。
 */
export function isPositional(selector: string): boolean {
  return /:nth-(of-type|child)\(/.test(selector);
}

/**
 * 元素的 class 是否对区分它**毫无帮助**。
 *
 * ★ 实测依据：75 个标注元素里 **69 个**的 class 组合与其他元素完全相同
 *   （`.file-name` × 11 这种）。对它们来说 class 不是身份，行号才是 ——
 *   这正是"资产会烂掉"的结构性原因，值得在界面上明确指出。
 */
export function classIsNotDistinctive(el: Element): boolean {
  const tokens = Array.from(el.classList).filter((c) => c && !isDynamicClass(c));
  if (tokens.length === 0) return true;
  const doc = el.ownerDocument;
  // 有没有别的元素共享同一组 class
  const sig = tokens.slice().sort().join(".");
  for (const other of Array.from(doc.body.querySelectorAll(`${el.tagName.toLowerCase()}`))) {
    if (other === el) continue;
    const ot = Array.from(other.classList)
      .filter((c) => c && !isDynamicClass(c))
      .slice()
      .sort()
      .join(".");
    if (ot === sig) return true;
  }
  return false;
}
