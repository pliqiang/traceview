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
  diagnosePattern,
  templateAsCandidate,
  TEMPLATE_CANDIDATE_KEY,
  tokenOf,
  tokensIn,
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
console.log("== 4a. `and` 连接的谓词：取值和 base 都必须对 ==");
/*
  ★★ 用户第 5 点（第二次）：`//div[@class="file-name" and normalize-space(text())="{{name}}"]`
    界面上那列取值全是 `true`，看着完全无法匹配。

    真实浏览器实测（`scripts/_probe_and.py`，真实归档 4c9bc87e153fee76）：

      `@class="file-name" and normalize-space(text())`  → **"true"**   ← 上一版拿它比正则
      `normalize-space(text())`                        → "V11" / "V9" ← 应该用这个

    根因：`and` 连接的整段是**布尔表达式**，STRING_TYPE 求值只能给 true/false。
    这不是正则生成的问题，是取值推导的问题。

  ★★ 同一组还暴露了第二个问题：整组丢掉之后 base 退化成 `//div`
    （11 个文件名 → 333 个 div），取值里混进「返回」「更新时间」「-」。
    所以**不含变量的 and 条件必须留在 base 里**。
*/
const AND_EXPR = '//div[@class="file-name" and normalize-space(text())="{{name}}"]';
const rAnd = composeTemplate(AND_EXPR, v());
ok(rAnd.ok, "and 单组能成立", rAnd.ok ? "" : rAnd.error);
if (rAnd.ok) {
  eq(rAnd.valueExpr, "normalize-space(text())",
     "★★ 取值只取含变量那一项的左侧（不是整段布尔表达式）");
  ok(!rAnd.valueExpr.includes(" and "),
     "★★ 取值里绝不能留着整段 and 链（求值只会得到 \"true\"）", rAnd.valueExpr);
  eq(rAnd.base, '//div[@class="file-name"]',
     "★★ 不含变量的 and 条件必须留在 base 里（否则集合退化成 //div）");
  ok(rAnd.base !== "//div",
     "★★ base 不许退化成裸 //div（实测会混进 333 个 div 的取值）", rAnd.base);
}
/* 等价写法：两组分离 —— 行为必须一致（同一个语义不能有两种结果） */
const rTwoGroup = composeTemplate(
  '//div[@class="file-name"][normalize-space(text())="{{name}}"]',
  v(),
);
ok(rTwoGroup.ok, "两组分离能成立");
if (rAnd.ok && rTwoGroup.ok) {
  eq(rTwoGroup.valueExpr, rAnd.valueExpr,
     "★★ 两种等价写法的取值推导必须一致");
}
/* 括号/引号里的 ` and ` 不能被当成顶层连接符 */
const rQuotedAnd = composeTemplate('//div[contains(@class,"a and b")][@title="{{name}}"]', v());
ok(rQuotedAnd.ok, "引号内含 and 也能成立");
if (rQuotedAnd.ok) {
  eq(rQuotedAnd.valueExpr, "@title", "★ 引号里的 and 不参与切分");
  eq(rQuotedAnd.base, '//div[contains(@class,"a and b")]', "★ base 保留原条件");
}
/* 顶层 and + 函数参数里的 and：切分只能切顶层那一个 */
const rMixedAnd = composeTemplate(
  '//div[@class="x and y" and normalize-space(text())="{{name}}"]', v(),
);
ok(rMixedAnd.ok, "顶层 and + 引号内 and");
if (rMixedAnd.ok) {
  eq(rMixedAnd.valueExpr, "normalize-space(text())", "★ 只切顶层，不切引号里的");
  eq(rMixedAnd.base, '//div[@class="x and y"]', "★ base 保留引号内原样");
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

console.log("== 11d. 「没选中任何实例」要分清是集合的问题还是正则的问题 ==");
/*
  ★★ 用户第 5 点：「按照你给的这条 base 没有匹配到元素」。

    真实归档 `4c9bc87e153fee76` 上实测（`scripts/_probe_bound.py`）：

      base = `//div[contains(concat(" ",normalize-space(@class)," ")," file-name ")]`
        集合取值 = 文件名 / V11 / V9 / V8 / 信创V8 / V10 / 开放平台 / V12 /
                   License平台 / 服务平台 / 其他版本   （11 个，全是纯文本）
        逐个绑回谓词求值 → 每个都恰好命中 1 个  ← **base 完全正确**
        `>([^<]*)` 在这 11 个值上命中 → **0 个**
        `^V\d+$`   在这 11 个值上命中 → 5 个（V11 / V9 / V8 / V10 / V12）

    也就是说：`>([^<]*)` 匹配的是"标签之间的内容"，而变量取值是
    `normalize-space()` 的**纯文本**，里面永远没有 `<` 或 `>`。
    之前那"命中 8 个"恰恰是因为 base 错成了 `//div`（取到 62 万字符的
    整页容器拼接文本）。**改对 base 之后它必然 0 个**，这不是回归。
*/
const REAL_VALUES = [
  "文件名", "V11", "V9", "V8", "信创V8", "V10",
  "开放平台", "V12", "License平台", "服务平台", "其他版本",
];
const dHtml = diagnosePattern(">([^<]*)", REAL_VALUES);
eq(dHtml.matched, 0, "★ 实测：>([^<]*) 在真实取值上命中 0 个");
ok(dHtml.hint.includes("纯文本"),
   "★★ 必须说清「取值是纯文本」，否则人会去改 base", dHtml.hint);
ok(dHtml.hint.includes("标签"), "★ 必须点出它在匹配标签间内容", dHtml.hint);
ok(!dHtml.hint.includes("集合选择器没有任何锚点"),
   "★★ 不能把它误诊成「集合太宽」（那是上一个坑，方向相反）", dHtml.hint);
eq(diagnosePattern("^V\\d+$", REAL_VALUES).matched, 5,
   "★ 对照：^V\\d+$ 命中 5 个（说明集合本身是好的）");
eq(diagnosePattern("^V\\d+$", REAL_VALUES).hint, "", "命中了就不报诊断");
/* 只是数字写错（不含标签字符）→ 不能说成"你在匹配 HTML"，那是另一种瞎猜 */
const dNum = diagnosePattern("^X\\d+$", REAL_VALUES);
eq(dNum.matched, 0, "写错前缀 → 0 个");
ok(!dNum.hint.includes("标签之间"),
   "★★ 普通正则没命中时不许归因到「匹配 HTML」（不瞎猜）", dNum.hint);
ok(dNum.hint.includes("正则"), "但要说清问题在正则上", dNum.hint);
eq(diagnosePattern("", REAL_VALUES).hint, "", "空正则不诊断（留空 = 不筛，不是错误）");
eq(diagnosePattern("[", REAL_VALUES).hint, "", "非法正则不在这里诊断（探针另有 unsupported）");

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

console.log("== 7c. 多变量必须当场拒绝，且报错要说清是哪几个 ==");
/*
  ★ 实测（用户截图）：表达式写成
      `//div[normalize-space()="{{name}}"] and text()="{{name2}}"`
    上一版报的是「{{name}} 必须位于末尾方括号组内」—— 把人引向**位置**，
    而真实错误是**多了一个变量**：第二个变量永远没有输入框、也不会被绑定。

    更坏的一种是"看起来成功"：`{{name2}}` 被当成普通文本留在 base 里，
    探针按 `{{name}}` 取值、按含 `{{name2}}` 字面量的表达式去命中 ——
    结果要么 0 个，要么命中但谓词里那个变量是字面量。两种都让人以为
    是自己写错了。
*/
const rTwo = composeTemplate(
  '//div[normalize-space()="{{name}}"] and text()="{{name2}}"',
  v(),
);
ok(!rTwo.ok, "★ 两个变量必须被拒", rTwo.ok ? "竟然通过了 base=" + rTwo.base : "");
if (!rTwo.ok) {
  ok(rTwo.error.includes("{{name2}}"),
     "★★ 报错要说清多出来的是哪个变量（不是喊「位置不对」）", rTwo.error);
  ok(rTwo.error.includes("一个模板只支持一个变量"),
     "★ 报错要说明「只支持一个」这条规则本身", rTwo.error);
  ok(!rTwo.error.includes("末尾"),
     "★★ 不许把多变量误报成「位置」问题（会把人引向改方括号）", rTwo.error);
}
eq(tokensIn('//a["{{name}}"]'), ["name"], "tokensIn：单个");
eq(tokensIn('//a["{{name}}"][x="{{name2}}"]'), ["name", "name2"], "tokensIn：两个按出现顺序");
eq(tokensIn('//a["{{name}}"][x="{{name}}"]'), ["name"], "tokensIn：同名重复只算一个");
eq(tokensIn("//a"), [], "tokensIn：没有占位符");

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
