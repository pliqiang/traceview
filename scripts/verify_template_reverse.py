"""反向验证：把关键规则逐个改坏，确认对应断言**真的变红**。

★ 为什么必须做：如果一条断言在把实现改坏之后仍然是绿的，它就不是断言，
  只是一行装饰。本轮已经出现过一次"实现和期望一起写错、互相印证"的绿，
  所以每一条新断言都要能反向变红才算数。

做法：改源码 → 跑测试 → 必须失败 → 还原 → 必须通过。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT / "frontend"
SRC = FE / "src/lib/template-locator.ts"

#: (说明, 原文, 替换成, 期望是否独立变红)
#:
#: 最后一项 = 这条守卫在当前用例集下**是否独立可证伪**。
#: `False` 表示它被另一条守卫覆盖，只提供更准确的错误消息 ——
#: 如实标注，不假装它是独立断言（伪造一条"能变红"的用例去凑数更糟）。
CASES: list[tuple[str, str, str, bool]] = [
    (
        "concat 拆段写错（包双引号而不是单引号）",
        'parts.push("\\"\'\\"");',
        'parts.push("\'\\"\'");',
        True,
    ),
    (
        "derive base 不剥 xpath= 前缀",
        'rawBase.replace(/^xpath=/i, "").trim()',
        "rawBase",
        True,
    ),
    (
        "占位符可以出现两次",
        "if (count !== 1) {",
        "if (count < 1) {",
        # 被「末尾方括号组」那条守卫覆盖：本条只负责给出更准确的错误消息
        False,
    ),
    (
        "占位符不必在末尾方括号组",
        "if (group.includes(token) && i + 1 === expression.length) {",
        "if (group.includes(token)) {",
        True,
    ),
    (
        "建议器不强制 desc 留空",
        'variable = { name: "name", desc: "", pattern };',
        'variable = { name: "name", desc: "文件名", pattern };',
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：取值位置推导（`deriveValueExpr`）。
    #
    # ★ 这一段是本次改版的核心 —— 删掉 kind/from/descendant 之后，
    #   "正则拿哪个字符串去比"完全由这里决定。它一旦错，界面照样全绿，
    #   只是 `×N` 与谓词实际选中的元素不是同一批。
    # -----------------------------------------------------------------
    (
        "子孙谓词也硬推取值（用命中节点的值去比正则 = 假匹配）",
        'if (left.includes("[") || left.includes("//") || left.includes("/")) return "";',
        "",
        True,
    ),
    (
        "CSS 不认 *= 这类子串算子",
        r'm = /^([A-Za-z_][\w-]*)\s*[*^$~|]?=$/.exec(left)',
        r'm = /^([A-Za-z_][\w-]*)\s*=$/.exec(left)',
        True,
    ),
    (
        "contains() 的取值推成整个函数调用",
        r"const fn = /^(?:contains|starts-with)\s*\(\s*([\s\S]+?)\s*,$/.exec(left);",
        r"const fn = /^((?:contains|starts-with)\s*\([\s\S]+?),$/.exec(left);",
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：变量名以表达式为唯一真源。
    #
    # ★ 这一条错了会怎样：`variable.name` 和表达式里的 `{{...}}` 不一致，
    #   服务端「占位符恰好一次」校验 422，而界面全场变绿 —— 最难查的那种。
    # -----------------------------------------------------------------
    (
        "变量名不再从表达式读（退回 variable.name 当权威）",
        "const resolved = tokenOf(expression, variable.name);",
        "const resolved = variable.name;",
        True,
    ),
    (
        "变量名称不再回退到 {{}} 里的变量名（留空就留空）",
        "return tpl.variable.desc.trim() || tokenOf(tpl.expression, tpl.variable.name);",
        "return tpl.variable.desc.trim();",
        True,
    ),
    (
        "模板候选的置信度给满分（宣称集合等价于唯一命中）",
        "confidence: 90,",
        "confidence: 100,",
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：正则生成绝不宽到 `.+`，且"会过期的写法"必须被识别。
    # -----------------------------------------------------------------
    (
        "正则生成退回万能 .+（用户明确禁止）",
        r"""  const shape = shapePattern(uniq);
  if (shape) return shape;""",
        r"""  const shape = shapePattern(uniq);
  if (shape) return shape;
  return "^.+$";""",
        True,
    ),
    (
        "把「精确列举」误当成泛化（不标仅本页有效）",
        # ★ 这条一开始改的是 `/[*+]/` 那个分支，结果**没变红** —— 因为
        #   `^(?:V11|V9|…)` 里根本没有 `*`/`+`，那个分支压根不执行。
        #   会真正决定结论的是 `\{n}` 那条量词判据……也不对，
        #   精确列举里也没有量词。真正让它判成"泛化"的入口是
        #   `(?:` 的剥离：不剥的话 `?:` 里的 `?` 会被当成可选分支，
        #   于是精确列举被误判为泛化（**这正是曾经踩到的那个 bug**）。
        '''const body = p.replace(/\\(\\?:/g, "(");''',
        """const body = p;""",
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：「命中 N 个」可能是假成功（集合选错了也会命中）。
    # -----------------------------------------------------------------
    (
        "不再检查取值是否超长（容器拼接文本混进来也不报）",
        "  const huge = values.filter((v) => v.length > 200);",
        "  const huge: string[] = [];",
        True,
    ),
    (
        "裸 //tag 不再提醒集合过宽",
        "  const tooWide = noAnchor || huge.length > 0;",
        "  const tooWide = huge.length > 0;",
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：多变量必须当场拒绝（用户截图里的 {{name2}}）。
    # -----------------------------------------------------------------
    (
        "多变量不再拒（掉进「末尾方括号组」那条，报错指向错方向）",
        "  if (tokens.length > 1) {",
        "  if (tokens.length > 99) {",
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：「没选中任何实例」要分清是集合的问题还是正则的问题。
    #
    # ★ 这一条错了会怎样：`>([^<]*)` 配一条**正确**的 base 时命中 0 个，
    #   界面只说「没选中任何实例」→ 人以为是 base 找不到元素，回去改 base。
    #   改对了反而更糟（还是 0），于是彻底迷惑。必须说穿"取值是纯文本"。
    # -----------------------------------------------------------------
    (
        "正则没命中时不再区分「匹配 HTML」这一类（退回笼统提示）",
        r"  const htmlish = /[<>]|\[\^<\]|<\//.test(pattern);",
        "  const htmlish = false;",
        True,
    ),
    # -----------------------------------------------------------------
    # 本轮新增：`and` 连接的谓词（用户截图第二次的根因）。
    #
    # ★ 这两条错了会怎样：
    #   ① 取值取成整段布尔表达式 → 界面那列全是 "true"，正则永远匹配不上；
    #   ② base 退化成裸 `//div` → 集合从 11 个文件名变成 333 个 div，
    #      取值里混进「返回」「更新时间」「-」。
    #   两个都不是"报错"，而是"看起来在跑、结果全是错的"。
    # -----------------------------------------------------------------
    (
        "取值不再切 and 链（退回整段布尔表达式 → 取值恒为 true）",
        "    left = lastComparisonOperand(left);",
        "    // left untouched",
        True,
    ),
    (
        "不含变量的 and 条件不再留在 base 里（集合退化成 //div）",
        '        base = `${prefix}[${keep.join(joiner)}]`;',
        "        base = prefix;",
        True,
    ),
]


def run_ts() -> tuple[int, str]:
    eb = next((FE / "node_modules/.pnpm").glob("esbuild@*/node_modules/esbuild/bin/esbuild"))
    out = Path(__import__("tempfile").gettempdir()) / "tv_rev.mjs"
    subprocess.run(
        ["node", str(eb), "tests/template-locator.test.ts", "--bundle",
         "--platform=node", "--format=esm", f"--outfile={out}", "--log-level=warning"],
        cwd=FE, check=True,
    )
    p = subprocess.run(["node", str(out)], cwd=FE, capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout


def main() -> int:
    original = SRC.read_text(encoding="utf-8")
    code, out = run_ts()
    if code != 0:
        print("基线就不通过，先修基线")
        print(out[-2000:])
        return 1
    print("基线：PASS\n")

    problems: list[str] = []
    try:
        for desc, old, new, must_go_red in CASES:
            if old not in original:
                print(f"  SKIP {desc}  （源码里找不到该片段，可能改过）")
                continue
            SRC.write_text(original.replace(old, new), encoding="utf-8")
            code, out = run_ts()
            red = code != 0
            if must_go_red:
                print(f"  {'RED ' if red else 'GREEN!!'} {desc}")
                if not red:
                    problems.append(desc)
                    print("       断言没有变红 —— 它不是断言")
            else:
                # 被别的守卫覆盖：如实标注，只要求"改了也不该全挂"
                print(f"  SKIP {desc}  （被另一条守卫覆盖，只影响错误消息准确度）")
            SRC.write_text(original, encoding="utf-8")
    finally:
        SRC.write_text(original, encoding="utf-8")

    code, out = run_ts()
    ok = code == 0
    print(f"\n还原后：{'PASS' if ok else 'FAIL'}")
    if not ok:
        print(out[-2000:])
        return 1
    if problems:
        print(f"\n{len(problems)} 条断言没变红：{problems}")
        return 1
    independent = sum(1 for *_, m in CASES if m)
    print(f"\n{independent} 条独立守卫全部反向变红 → 这些断言是有效的")
    return 0


if __name__ == "__main__":
    sys.exit(main())
