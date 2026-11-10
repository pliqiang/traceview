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
    if (sel && !sel.includes(":scope")) return sel;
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
