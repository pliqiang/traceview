/**
 * `lib/template-locator.ts` 的可执行验证（不经浏览器）。
 *
 * ★ 为什么这个文件在 `frontend/tests/` 而不是 `src/`：
 *   它是**测试**，不该被 `tsc --noEmit` 之外的构建产物收进去，也不该跟
 *   业务代码混在一起。`scripts/verify_template_expressions.py` 会先跑它，
 *   再把它导出的 `ROUNDTRIP` 交给真实 Chromium 求值。
 *
 * ★ 为什么纯 TS 而不是加一套前端测试框架：本仓库前端刻意没有
 *   vitest/jest（`package.json` 只有 typecheck/build），为这一个模块引入
 *   一整套框架不成比例。用 esbuild 打成一个文件、node 直接跑，成本最低、
 *   且能验到真实逻辑（不是复制一份实现来测自己）。
 */
import {
  composeTemplate,
  buildBoundExpression,
  detectSyntax,
  suggestTemplate,
  type TemplateVariable,
} from "../src/lib/template-locator";

let pass = 0;
let fail = 0;
function ok(cond: boolean, name: string, detail = "") {
  if (cond) {
    pass += 1;
    console.log("  ok   " + name);
  } else {
    fail += 1;
    console.log("  FAIL " + name + (detail ? "  [" + detail + "]" : ""));
  }
}
function eq(actual: unknown, expect: unknown, name: string) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expect);
  ok(a === e, name, `实际 ${a} / 期望 ${e}`);
}

const v = (over: Partial<TemplateVariable> = {}): TemplateVariable => ({
  name: "name",
  label: "文件名",
  kind: "text",
  from: "self",
  descendant: "",
  attribute: "",
  mode: "literal",
  expr: "V11",
  ...over,
});

console.log("== 1. 语法判别 ==");
eq(detectSyntax('//a[text()="{{name}}"]'), "xpath", "// 开头 → xpath");
eq(detectSyntax("(//a)[1]"), "xpath", "(// 开头 → xpath");
eq(detectSyntax('a.x[title="{{name}}"]'), "css", "普通 → css");
eq(detectSyntax("xpath=//a"), "xpath", "xpath= 前缀");

console.log("== 2. 派生 base（末尾方括号组）==");
const baseCases: [string, string, string][] = [
  ['a.display-name[title="{{name}}"]', "a.display-name", "单组"],
  ['a.display-name[data-x="1"][title="{{name}}"]', 'a.display-name[data-x="1"]', "两组：只删含占位符的"],
  [
    '//a[contains(concat(" ",normalize-space(@class)," ")," display-name ")][normalize-space()="{{name}}"]',
    '//a[contains(concat(" ",normalize-space(@class)," ")," display-name ")]',
    "XPath：引号内的 ] 不能误判",
  ],
  ['//a[normalize-space()="{{name}}"]', "//a", "XPath 裸锚点"],
];
for (const [expr, base, name] of baseCases) {
  const r = composeTemplate(expr, v());
  ok(r.ok, "compose 成功 · " + name, r.ok ? "" : r.error);
  if (r.ok) eq(r.base, base, "base · " + name);
}

console.log("== 3. 结构约束必须拒绝 ==");
const rejects: [string, string][] = [
  ['//a[text()="{{name}}"][x="{{name}}"]', "占位符两次"],
  /*
    ★ 这一条专为反向验证准备：占位符出现两次，但**第一个在末尾组之外**。
      只靠「末尾方括号组」那条守卫拦不住它（末尾组本身是合法的），
      必须由「恰好一次」那条守卫拦。不加这一条的话，把 count 检查改成
      `count < 1` 也照样全绿 —— 那条守卫就成了装饰。
  */
  ['//a[text()="{{name}}"]/span[x="{{name}}"]', "占位符两次且一个在末尾组外"],
  ['//a[text()="V11"]', "占位符缺失"],
  ['//a[text()="{{name}}"]/span', "占位符之后还有内容"],
  ['[title="{{name}}"]', "base 为空"],
  ["//a[text()={{name}}]", "占位符无引号包裹"],
];
for (const [expr, name] of rejects) {
  const r = composeTemplate(expr, v());
  ok(!r.ok, "拒绝 · " + name, r.ok ? "竟然通过了 base=" + r.base : "");
}

console.log("== 4. CSS 转义 ==");
const cssExpr = 'a.x[data-n="{{name}}"]';
eq(buildBoundExpression(cssExpr, v(), 'a"b'), 'a.x[data-n="a\\"b"]', "含双引号");
eq(buildBoundExpression(cssExpr, v(), "a'b"), "a.x[data-n=\"a'b\"]", "含单引号（不需转义）");
eq(buildBoundExpression(cssExpr, v(), "a\\b"), 'a.x[data-n="a\\\\b"]', "含反斜杠");

console.log("== 5. XPath 转义：换引号 / concat ==");
const xpExpr = '//a[normalize-space()="{{name}}"]';
eq(buildBoundExpression(xpExpr, v(), 'a"b'), "//a[normalize-space()='a\"b']", "含双引号 → 换单引号包");
eq(buildBoundExpression(xpExpr, v(), "a'b"), '//a[normalize-space()="a\'b"]', "含单引号 → 用双引号包");
const both = buildBoundExpression(xpExpr, v(), `a"'b`);
ok(both !== null && both.includes("concat("), "两种引号都有 → 必须走 concat", String(both));

/*
  ★ 语义自检：把 concat 各段还原回去必须等于原值。
    只比字面量的话，期望写错一次就"通过"了 —— 本轮真发生过：
    实现把 `"'"` 写成 `'"'`，期望也跟着写错，两个错的互相印证。
*/
function evalConcat(expr: string): string | null {
  const m = /concat\(([^)]*)\)/.exec(expr);
  if (!m || !m[1]) return null;
  const parts: string[] = [];
  for (const piece of m[1].split(",")) {
    const p = piece.trim();
    if (!/^(['"]).*\1$/.test(p)) return null;
    parts.push(p.slice(1, -1));
  }
  return parts.join("");
}
eq(evalConcat(both ?? ""), `a"'b`, "concat 还原 == 原值");
eq(evalConcat(buildBoundExpression(xpExpr, v(), `x'y"z`) ?? ""), `x'y"z`, "引号交错也要还原");

console.log("== 6. 变量名参与占位符 ==");
ok(composeTemplate('//a[normalize-space()="{{file}}"]', v({ name: "file" })).ok, "按 variable.name 拼");

console.log("== 6b. xpath= 前缀必须被剥掉（否则 base 里留两份语法信息）==");
const rPrefixed = composeTemplate('xpath=//a[normalize-space()="{{name}}"]', v());
ok(rPrefixed.ok, "带 xpath= 前缀也能 compose");
if (rPrefixed.ok) {
  eq(rPrefixed.syntax, "xpath", "判别为 xpath");
  eq(rPrefixed.base, "//a", "★ base 里不能再留 xpath= 前缀");
  ok(!rPrefixed.base.includes("xpath="), "base 干净");
}

console.log("== 7. suggestTemplate：不该给建议时必须返回 null ==");
eq(suggestTemplate([]), null, "空列表");
eq(
  suggestTemplate([{ tag: "a", text: "V11", locator_candidates: [{ locator: ".x", basis: "class" }] }]),
  null,
  "只有 1 条",
);
eq(
  suggestTemplate([
    { tag: "a", text: "V11", locator_candidates: [{ locator: ".x", basis: "class" }] },
    { tag: "span", text: "V9", locator_candidates: [{ locator: ".x", basis: "class" }] },
  ]),
  null,
  "tag 不同",
);
eq(
  suggestTemplate([
    { tag: "a", text: "统一", locator_candidates: [{ locator: ".x", basis: "class" }] },
    { tag: "a", text: "统一", locator_candidates: [{ locator: ".x", basis: "class" }] },
  ]),
  null,
  "文本全同（不是'只有名字不同'那一族）",
);

console.log("== 8. suggestTemplate：正常一族 ==");
const sug = suggestTemplate([
  { tag: "a", text: "V11", locator_candidates: [{ locator: "a.display-name", basis: "class" }] },
  { tag: "a", text: "V9", locator_candidates: [{ locator: "a.display-name", basis: "class" }] },
  { tag: "a", text: "V8", locator_candidates: [{ locator: "a.display-name", basis: "class" }] },
]);
ok(sug !== null, "给出建议");
if (sug) {
  eq(sug.variable.label, "", "★ label 必须留空（语义由人填）");
  eq(sug.syntax, "xpath", "文本类 → XPath");
  ok(sug.expression.includes("{{name}}"), "表达式含占位符");
  const chk = composeTemplate(sug.expression, sug.variable);
  ok(chk.ok, "建议本身必须能过同一套结构校验", chk.ok ? "" : chk.error);
  if (chk.ok) eq(chk.base, sug.base, "建议里的 base 与派生的 base 一致");
}

console.log("== 9. 属性类建议 → 标准 CSS（真实归档形态）==");
// 实测本仓库 4c9bc87e153fee76：11 个 div.file-name，其中 10 个 title == 文本
const sugAttr = suggestTemplate([
  {
    tag: "div", text: "V11",
    locator_candidates: [{ locator: "div.file-name", basis: "class" }],
    text_attribute: { name: "title", value: "V11" },
  },
  {
    tag: "div", text: "V9",
    locator_candidates: [{ locator: "div.file-name", basis: "class" }],
    text_attribute: { name: "title", value: "V9" },
  },
]);
ok(sugAttr !== null, "属性类给建议");
if (sugAttr) {
  eq(sugAttr.syntax, "css", "★ 有 text_attribute → 走标准 CSS（更可移植）");
  eq(sugAttr.variable.kind, "attribute", "变量来源是属性");
  eq(sugAttr.variable.attribute, "title", "属性名是 title");
  eq(sugAttr.base, "div.file-name", "base = 共享锚点");
  eq(sugAttr.variable.label, "", "★ label 仍必须留空");
}

console.log("== 9b. 没有属性可用 → 退回 XPath 文本谓词 ==");
const sugText = suggestTemplate([
  { tag: "div", text: "V11", locator_candidates: [{ locator: "div.file-name", basis: "class" }] },
  { tag: "div", text: "V9", locator_candidates: [{ locator: "div.file-name", basis: "class" }] },
]);
ok(sugText !== null, "文本类也能给建议");
if (sugText) {
  eq(sugText.syntax, "xpath", "无属性 → XPath");
  eq(sugText.variable.kind, "text", "变量来源是文本");
}

console.log("== 9c. 属性值只有一部分匹配 → 不能当属性类 ==");
const sugPartial = suggestTemplate([
  {
    tag: "div", text: "V11",
    locator_candidates: [{ locator: "div.file-name", basis: "class" }],
    text_attribute: { name: "title", value: "V11" },
  },
  {
    tag: "div", text: "V9",
    locator_candidates: [{ locator: "div.file-name", basis: "class" }],
    text_attribute: null, // 这一条没有 title
  },
]);
ok(sugPartial !== null && sugPartial.syntax === "xpath", "有一条缺属性 → 退回 XPath");

/*
  ★★ 导出 {value, expression} 给「真实浏览器求值」用。
  字符串长相对不代表表达式能用。手写期望字面量已经错过两轮
  （值里引号顺序看反），所以这里不写期望 —— 由实现产出表达式，
  交给真实 XPath 引擎验「求值结果 == 原值」。
*/
export const ROUNDTRIP: { value: string; expression: string; syntax: string }[] = [];
for (const value of [
  "V11",
  'a"b',
  "c'd",
  `x'"y`,
  `y"'x`,
  "带 空格 的值",
  "a\\\\b",
  "特殊 <&> 字符",
]) {
  const e1 = buildBoundExpression(xpExpr, v(), value);
  if (e1) ROUNDTRIP.push({ value, expression: e1, syntax: "xpath" });
  const e2 = buildBoundExpression(cssExpr, v(), value);
  if (e2) ROUNDTRIP.push({ value, expression: e2, syntax: "css" });
}
console.log(`\nROUNDTRIP_JSON=${JSON.stringify(ROUNDTRIP)}`);
console.log(`\n结果：${pass} passed, ${fail} failed`);
if (fail > 0) process.exit(1);
