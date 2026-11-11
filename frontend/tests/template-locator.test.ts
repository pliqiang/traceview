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
  suggestPatternFor,
  isLiteralOnly,
  diagnoseBase,
  templateAsCandidate,
  TEMPLATE_CANDIDATE_KEY,
  tokenOf,
  varDesc,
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

/*
  ★ 变量只有三个字段：name / desc / pattern。
    「文本还是属性」「从哪个节点取」已经不在数据结构里了 ——
    它们由表达式本身决定，由 `composeTemplate` 反推成 `valueExpr`。
*/
const v = (over: Partial<TemplateVariable> = {}): TemplateVariable => ({
  name: "name",
  desc: "文件名",
  pattern: "^V\\d+$",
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

console.log("== 3. 结构约束必须拒绝 ==");const rejects: [string, string][] = [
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

/*
  ★★ 这一节是本次改版的核心：**取值位置从表达式反推**。
  上一版让人从两个下拉框里选「文本还是属性」「从哪个节点取」，
  而这两件事表达式自己已经说清楚了 —— 多一份选择就多一份
  "选的属性和表达式里比较的属性不是同一个"的可能。
*/
console.log("== 4. 从表达式反推取值位置（valueExpr）==");
const valueExprCases: [string, string, string][] = [
  ['//a[normalize-space()="{{name}}"]', "normalize-space()", "XPath 文本"],
  ['//div[@title="{{name}}"]', "@title", "XPath 属性等值"],
  ['//div[contains(@title,"{{name}}")]', "@title", "XPath contains"],
  ['//div[starts-with(@class,"{{name}}")]', "@class", "XPath starts-with"],
  ['//div[contains(@class,"file-name")][@title="{{name}}"]', "@title", "多组：看末尾那组"],
  ['a.display-name[title="{{name}}"]', "title", "CSS 等值"],
  ['a[href*="{{name}}"]', "href", "CSS 子串"],
  ['a[href^="{{name}}"]', "href", "CSS 前缀"],
  ['a[data-x$="{{name}}"]', "data-x", "CSS 后缀"],
];
for (const [expr, want, name] of valueExprCases) {
  const r = composeTemplate(expr, v());
  ok(r.ok, "compose 成功 · " + name, r.ok ? "" : r.error);
  if (r.ok) eq(r.valueExpr, want, "valueExpr · " + name);
}

/*
  ★ 推不出来时必须**如实返回空**，绝不能猜一个属性名。

    为什么这两条比"支持它们"更值钱：`[.//span[contains(.,"{{name}}")]]`
    里被比较的是 **span 的 `.`**，不是命中节点的 `.`。若用命中节点去求值，
    会拿到外层文本 —— 正则照样能通过，于是 `×N` 与「谓词实际选中的元素」
    不是同一批。那是一个只在正则一侧成立的假匹配。
*/
console.log("== 4b. 子孙谓词里的取值 → 拒绝推导（不猜）==");
const noValueCases: [string, string][] = [
  ['//div[.//span[contains(.,"{{name}}")]]', "取值在子孙 span 上"],
  ['//div[.//a[@title="{{name}}"]]', "子孙里嵌套方括号"],
  ['//div["{{name}}"]', "占位符是裸字符串，没有比较算子"],
];
for (const [expr, name] of noValueCases) {
  const r = composeTemplate(expr, v());
  if (!r.ok) {
    // 有些写法本身就被结构约束拒了，那也算"不会编出值"
    ok(true, "推出为空/被拒 · " + name);
    continue;
  }
  eq(r.valueExpr, "", "valueExpr 必须为空 · " + name);
}

/*
  ★ 反过来：`contains(., "x")` 里的 `.` **就是命中节点自己**的字符串值。
    用命中节点对它求值，得到的是谓词实际比较的那个字符串 —— 完全一致。
    所以这条要能推出来，不能一并拒掉（一度把它归到"子孙谓词"里，那是误判：
    真正的边界是"谓词里出现了层级符号 / 嵌套方括号"，而不是出现 `.`）。
*/
const dotCase = composeTemplate('//div[contains(.,"{{name}}")]', v());
ok(dotCase.ok && dotCase.valueExpr === ".", "contains(.,...) 能推出 `.`", dotCase.ok ? dotCase.valueExpr : "");

console.log("== 5. CSS 转义 ==");
const cssExpr = 'a.x[data-n="{{name}}"]';
eq(buildBoundExpression(cssExpr, v(), 'a"b'), 'a.x[data-n="a\\"b"]', "含双引号");
eq(buildBoundExpression(cssExpr, v(), "a'b"), "a.x[data-n=\"a'b\"]", "含单引号（不需转义）");
eq(buildBoundExpression(cssExpr, v(), "a\\b"), 'a.x[data-n="a\\\\b"]', "含反斜杠");

console.log("== 6. XPath 转义：换引号 / concat ==");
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

/*
  ★★ 正则生成：**绝不返回 `.+`**（用户明确禁止：匹配范围太广）。

  实测依据（真实归档 `4c9bc87e153fee76` 的 10 个 `div.file-name` 取值）：
  | 策略     | 命中正样本 | 误报表头 | 换一页还成立吗 |
  | -------- | ---------: | -------: | -------------- |
  | `^V\d+$` |        5/10 |        0 | 成立（真泛化）  |
  | 精确列举 |       10/10 |        0 | **不成立**（会过期） |
  | `^.+$`   |       10/10 |        1 | 等于不筛        |
*/
/*
  ★★ 假成功诊断：`//div` + 宽正则会「命中 8 个」但一个都不是想要的。

  实测（用户截图那份真实归档）：`//div` + `>([^<]*)` 报「命中 8 个」，
  看着成功了，但 8 个全是**容器 div**（main-wrapper / page-right /
  micro-content），它们的 normalize-space() 是整棵子树的拼接文本
  （实测 629437 字符），里面混着 <style> 的 CSS 源码，`>` 自然匹配得到。
  真正想要的 div.file-name 那 11 个一个都没被选中。

  结论：正则没错，**集合选错了**。所以命中之后必须再查一次集合是否干净。
*/
console.log("== 12. 假成功诊断：集合选错了也会「命中」==");
{
  // 容器拼接文本（真实长度量级）
  const huge = "x".repeat(629437);
  const d1 = diagnoseBase("//div", [huge, huge.slice(0, 629214)]);
  ok(d1.tooWide, "★ 值超长（容器拼接文本）→ 判为集合过宽");
  ok(d1.hugeValues === 2, "★ 数出超长的取值个数", String(d1.hugeValues));
  ok(d1.hint.includes("容器"), "诊断说清了原因（选中了容器）", d1.hint.slice(0, 40));

  // 真正的文件名列：base 有 class 锚点、值都很短 → 不报
  const d2 = diagnoseBase("div.file-name", ["V11", "V9", "信创V8", "License平台"]);
  ok(!d2.tooWide, "★ 有 class 锚点 + 正常短值 → 不误报", String(d2.tooWide));
  ok(d2.hugeValues === 0, "没有超长值");

  // 没有锚点的裸 tag：即使值都短也该提醒（集合里会混进容器）
  const d3 = diagnoseBase("//div", ["V11", "V9"]);
  ok(d3.tooWide, "★ 裸 //tag 没有锚点 → 提醒集合过宽");
  ok(d3.hint.includes("锚点"), "诊断建议加锚点", d3.hint.slice(0, 40));

  // 带锚点的 XPath 不算裸
  const d4 = diagnoseBase('//div[contains(@class,"file-name")]', ["V11"]);
  ok(!d4.tooWide, "带谓词锚点的 XPath 不报");
}

console.log("== 11. 正则生成：绝不宽到 .+ ==");
const realValues = [
  "V11", "V9", "V8", "信创V8", "V10",
  "开放平台", "V12", "License平台", "服务平台", "其他版本",
];
const gen = suggestPatternFor(realValues);
ok(!!gen, "能从真实取值生成一条正则", gen);
ok(!/^\.\+$/.test(gen) && !gen.includes(".+"), "★ 绝不生成 .+ 或含 .+", gen);
{
  const re = new RegExp(gen);
  ok(realValues.every((x) => re.test(x)), "★ 生成的正则选中全部观察到的值");
  ok(!re.test("文件名"), "★ 不误选表头「文件名」（它是负样本）");
  ok(!re.test(""), "不选空串");
}

console.log("== 11a. 能泛化时必须泛化（不用精确列举凑数）==");
eq(suggestPatternFor(["V11", "V9", "V8"]), "^V\\d+$", "同前缀+数字 → 泛化");
eq(suggestPatternFor(["v1.log", "v2.log", "v10.log"]), "^v\\d+\\.log$",
   "同前缀+数字+同后缀 → 泛化");
eq(suggestPatternFor(["2026-07-29", "2026-01-05", "2024-12-31"]),
   "^\\d{4}-\\d{2}-\\d{2}$", "同形状（日期）→ 泛化");

console.log("== 11b. 只会过期的写法必须能被识别出来 ==");
ok(isLiteralOnly(gen), "★ 落回精确列举的结果标记为「仅本页有效」", gen);
ok(!isLiteralOnly("^V\\d+$"), "泛化式不标记", "^V\\d+$");
ok(!isLiteralOnly("^\\d{4}-\\d{2}-\\d{2}$"), "形状泛化不标记");
ok(!isLiteralOnly(""), "空正则不标记（留空 = 不筛，它不是「仅本页有效」，而是「不筛」）");

console.log("== 11c. 生成的正则必须语法合法（否则探针会报 unsupported）==");
for (const vals of [realValues, ["a", "b"], ["x.y", "x*z"], ["a+b", "c(d)"]]) {
  const p = suggestPatternFor(vals);
  if (!p) continue;
  let okSyntax = true;
  try {
    new RegExp(p);
  } catch {
    okSyntax = false;
  }
  ok(okSyntax, "生成结果可被 RegExp 构造 · " + JSON.stringify(vals).slice(0, 40), p);
}

console.log("== 7. 变量名参与占位符 ==");
ok(composeTemplate('//a[normalize-space()="{{file}}"]', v({ name: "file" })).ok, "按 variable.name 拼");

/*
  ★★ 变量名**以表达式为唯一真源**（用户要求：「既然是使用 {{}} 拼凑的，
  那么就默认将 {{}} 中的变量名填写」）。

  为什么这条必须有断言：`variable.name` 和表达式里的 `{{...}}` 一旦不一致，
  服务端的「占位符恰好一次」校验会 422，而界面上全场都绿
  （因为它显示的是派生值）。所以变量名只能从表达式读。
*/
console.log("== 7a. 变量名从表达式读（唯一真源）==");
const rFile = composeTemplate('//a[normalize-space()="{{file}}"]', v({ name: "name" }));
ok(rFile.ok, "表达式用 {{file}}、variable.name 给 name，仍然成立", rFile.ok ? "" : rFile.error);
if (rFile.ok) {
  eq(rFile.token, "file", "★ token 取自表达式，不是 variable.name");
}
eq(tokenOf('a[title="{{版本号}}"]', "name"), "name", "非法变量名 → 退回 fallback（不静默接受）");
eq(tokenOf("a[title=x]", "name"), "name", "没有占位符 → fallback");
eq(varDesc({ expression: '//a["{{file}}"]', variable: v({ desc: "" }) }), "file",
   "★ 变量名称为空时，默认就是 {{}} 里的变量名");
eq(varDesc({ expression: '//a["{{file}}"]', variable: v({ desc: "文件名" }) }), "文件名",
   "填了就听人的");

console.log("== 7b. 模板可以折成候选（和普通候选一起选）==");
const cand = templateAsCandidate({
  expression: 'div.file-name[title="{{name}}"]',
  base: "div.file-name",
  syntax: "css",
  variable: v({ pattern: "^V\\d+$" }),
});
/*
  ★ 候选的 `locator` 必须是**与内容无关的稳定标识**，不是表达式。

    理由（实测踩到的 bug）：拿表达式当 locator 时，人改一次表达式就会让
    「选中值」和「新表达式」不再相等 → 模板被静默判成「未选用」，
    保存时凭空丢失，而界面上什么都没说。选择必须与内容无关。
*/
eq(cand.locator, TEMPLATE_CANDIDATE_KEY, "★ locator 是稳定标识，不是表达式");
eq(cand.display, 'div.file-name[title="{{name}}"]', "展示用表达式单独给");
eq(cand.basis, "template", "★ basis 单列一种（界面要能区分集合语义）");
ok(cand.confidence > 0 && cand.confidence < 100,
   "★ 置信度不给满分（集合定位不等于唯一命中）", String(cand.confidence));


console.log("== 7b. xpath= 前缀必须被剥掉（否则 base 里留两份语法信息）==");
const rPrefixed = composeTemplate('xpath=//a[normalize-space()="{{name}}"]', v());
ok(rPrefixed.ok, "带 xpath= 前缀也能 compose");
if (rPrefixed.ok) {
  eq(rPrefixed.syntax, "xpath", "判别为 xpath");
  eq(rPrefixed.base, "//a", "★ base 里不能再留 xpath= 前缀");
  ok(!rPrefixed.base.includes("xpath="), "base 干净");
  eq(rPrefixed.valueExpr, "normalize-space()", "前缀不影响取值推导");
}

console.log("== 8. suggestTemplate：不该给建议时必须返回 null ==");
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

console.log("== 9. suggestTemplate：正常一族 ==");
const sug = suggestTemplate([
  { tag: "a", text: "V11", locator_candidates: [{ locator: "a.display-name", basis: "class" }] },
  { tag: "a", text: "V9", locator_candidates: [{ locator: "a.display-name", basis: "class" }] },
  { tag: "a", text: "V8", locator_candidates: [{ locator: "a.display-name", basis: "class" }] },
]);
ok(sug !== null, "给出建议");
if (sug) {
  eq(sug.variable.desc, "", "★ desc 必须留空（语义由人填）");
  eq(sug.syntax, "xpath", "文本类 → XPath");
  ok(sug.expression.includes("{{name}}"), "表达式含占位符");
  const chk = composeTemplate(sug.expression, sug.variable);
  ok(chk.ok, "建议本身必须能过同一套结构校验", chk.ok ? "" : chk.error);
  if (chk.ok) {
    eq(chk.base, sug.base, "建议里的 base 与派生的 base 一致");
    ok(!!chk.valueExpr, "★ 建议必须能推出取值位置，否则一生成就判不了", chk.valueExpr);
  }
  /*
    ★ 正则必须真的选中这一族里的每一个（不多不少）。
      只检查"非空"是不够的：`^.+$` 也非空，但它会把表头、操作列一起选进来，
      界面上显示「命中 11 个」—— 看着像成功，实际多选了一堆。
  */
  const re = new RegExp(sug.variable.pattern);
  ok(re.test("V11") && re.test("V9") && re.test("V8"), "正则选中族内值");
  ok(!re.test("文件名") && !re.test(""), "正则不选表头/空串");
}

console.log("== 10. 属性类建议 → 标准 CSS（真实归档形态）==");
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
  eq(sugAttr.base, "div.file-name", "base = 共享锚点");
  eq(sugAttr.variable.desc, "", "★ desc 仍必须留空");
  eq(sugAttr.expression, 'div.file-name[title="{{name}}"]', "表达式用 title 属性");
  const chk = composeTemplate(sugAttr.expression, sugAttr.variable);
  ok(chk.ok && chk.valueExpr === "title", "★ 取值位置必须推成 title", chk.ok ? chk.valueExpr : "");
}

console.log("== 10b. 没有属性可用 → 退回 XPath 文本谓词 ==");
const sugText = suggestTemplate([
  { tag: "div", text: "V11", locator_candidates: [{ locator: "div.file-name", basis: "class" }] },
  { tag: "div", text: "V9", locator_candidates: [{ locator: "div.file-name", basis: "class" }] },
]);
ok(sugText !== null, "文本类也能给建议");
if (sugText) {
  eq(sugText.syntax, "xpath", "无属性 → XPath");
  const chk = composeTemplate(sugText.expression, sugText.variable);
  ok(chk.ok && chk.valueExpr === "normalize-space()", "取值位置推成文本归一化", chk.ok ? chk.valueExpr : "");
}

console.log("== 10c. 属性值只有一部分匹配 → 不能当属性类 ==");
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
  ★ 建议的正则不许"宽到能选中一切"。真实归档里 V11 / V9 / 信创V8 /
    License平台 / 开放平台 混在一起，没有共同前缀 —— 泛化成 `^V\d+$`
    会漏掉四个，泛化成 `.+` 会多选。如实列出来才对。
*/
console.log("== 10d. 建议正则不能宽到瞎选 ==");
const sugMixed = suggestTemplate([
  { tag: "div", text: "V11", locator_candidates: [{ locator: "div.file-name", basis: "class" }] },
  { tag: "div", text: "信创V8", locator_candidates: [{ locator: "div.file-name", basis: "class" }] },
]);
ok(sugMixed !== null, "混合前缀也能给建议");
if (sugMixed) {
  const re = new RegExp(sugMixed.variable.pattern);
  ok(re.test("V11") && re.test("信创V8"), "选中所观察到的两个值");
  ok(!re.test("文件名") && !re.test("其他版本"), "★ 不能顺手把别的也选进来");
}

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
