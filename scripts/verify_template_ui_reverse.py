"""UI 断言的反向验证：把界面改坏，确认对应的 UI 检查**真的变红**。

★ 为什么必须做：纯函数层已经有反向守卫，但本轮改动的重点是**界面**
  （横线、删除按钮、铅笔、同一位置换成输入框、"正则口径不对"提示、
  列表顺序、采集去重）。这些断言如果不做反向验证，就可能是"改坏也照样绿"
  的装饰 —— 已经踩过"逻辑对、界面空、tsc 全绿"的坑。

★ 安全设计（曾经踩到过）：上一版在一次运行里被中断（Ctrl+C / 超时），
  `finally` 没机会执行，源码里**留下了一条改坏的片段**（`{false ? (`），
  于是后面所有验证都在测一个坏掉的界面 —— 而日志里看不出来。

  现在做了三件事：
  1. 备份恢复到**独立文件**（`*.reverse-backup`），进程被杀也能人工还原；
  2. 每条用例跑完立刻还原；
  3. 启动时若发现备份文件存在且与源码不同，说明上一次被中断了 ——
     先还原再继续（并明确打印这件事）。

★ 每条用例自带目标文件：本轮涉及两个组件（详情面板 + 列表顺序），
  写死成一个文件就只能测到一半。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DETAIL = ROOT / "frontend/src/components/pages/LocatorDetailPanel.tsx"
LIST = ROOT / "frontend/src/components/pages/LocatorListPanel.tsx"
PAGES = ROOT / "frontend/src/screens/Pages.tsx"
OUTLINE = ROOT / "frontend/src/lib/preview/target-outline.ts"

BACKUP_SUFFIX = ".reverse-backup"

#: (说明, 目标文件, 期望变红的断言关键词, [(原文, 替换成), ...])
#:
#: ★ 一条用例可以改**多处**：有的守卫是好几道叠加的，单点变异不复现。
#:   只有把"修复前的样子"整块还原出来，才谈得上反向验证。
CASES: list[tuple[str, Path, str, list[tuple[str, str]]]] = [
    (
        "「收起变量」上方去掉横线",
        DETAIL,
        "收起变量」上方有分隔横线",
        [('<div className="border-t border-border/60 px-1.5">', '<div className="px-1.5">')],
    ),
    (
        "把「整族」徽章加回来",
        DETAIL,
        "「整族」徽章已移除",
        [(
            "        {isTpl ? (\n          /*",
            '        {isTpl ? (\n          <span data-tv-candidate-template-badge="1">整族</span>\n'
            "        ) : false ? (\n          /*",
        )],
    ),
    (
        "删掉卡片右上角的「删除」按钮",
        DETAIL,
        "模板卡片上有「删除」按钮",
        [("                    {onClearTemplate ? (",
          "                    {false && onClearTemplate ? (")],
    ),
    (
        "编辑态不再替换展示文本（两处各显示一遍）",
        DETAIL,
        "编辑态：同一位置换成 textarea",
        [("                    {editing ? (", "                    {false ? (")],
    ),
    (
        # ★ 不能只改属性值（`="1"` → `="x"`）：选择器是
        #   `[data-tv-template-expression-pencil]` 这种**存在性**判定，
        #   值改了照样命中 —— 实测就是这样"变不红"的。
        "去掉表达式行尾的铅笔",
        DETAIL,
        "表达式行尾有可见的编辑入口",
        [('data-tv-template-expression-pencil="1"',
          'data-tv-template-expression-pencil-gone="1"')],
    ),
    (
        "正则没命中时不再给诊断",
        DETAIL,
        "界面给出「正则口径不对」的诊断",
        [('          {localProbe.state === "empty" && patternDiag?.hint ? (',
          "          {false ? (")],
    ),
    (
        # ★★ 用户第 2 点（上一轮）：逻辑全对，只是不自动跑。
        #   把「已验过」的标记挪回 effect 里，就复现了真实的 StrictMode bug ——
        #   cleanup 取消定时器 → 第二遍 return → 探针永不执行。
        "自动验不再执行（标记挪回 effect，StrictMode 下被取消）",
        DETAIL,
        "打开就自动验出了结论",
        [(
            "      didAutoProbe.current = autoProbeSig;\n"
            "      const r = probeTemplate(doc, effective);",
            "      if (autoProbeSig) return;\n"
            "      const r = probeTemplate(doc, effective);",
        )],
    ),
    (
        # ★★ 用户第 2 点（本轮）：采集去重。把模板整族从覆盖集合里拿掉，
        #   就退回"只比已保存定位自己那个元素"—— 10 个族成员又会被重复采。
        "模板整族不再参与采集去重（退回只算已保存定位自己）",
        PAGES,
        "模板覆盖的族成员没有被重复采成草稿",
        [("      if (l.template) {\n        const family = templateElements(doc, l.template);",
          "      if (false) {\n        const family = templateElements(doc, l.template);")],
    ),
    (
        # ★★ 用户第 1 点：顺序。把已保存区块整个不渲染，
        #   "已保存排第一"必须立刻变红。
        "列表不再渲染已保存行（用户第 1 点的原样）",
        LIST,
        "已保存定位排在索引 0",
        [("            {locators.map((loc, i) => {",
          "            {[].map((loc: any, i: number) => {")],
    ),
    (
        # ★★ 用户本轮报的问题：切到别的元素后，多命中的那条在描框状态下
        #   只剩一个框。把"其余模板族"整体停掉，就退回原样。
        "描框不再画其余模板的整族（用户本轮报的原样）",
        PAGES,
        "描框仍画出整族",
        [("    if (!outlineAll || !templateDoc) return [];",
          "    if (true) return [];")],
    ),
    (
        # ★★ 重叠族群会挂两个徽章 —— 实测就是这么发现的（badge=2）。
        #
        #   ★ 试过**单点**变异，都不变红，两次都是我的判断错：
        #     · 去掉 `if (el.hasAttribute("data-tv-loc-family")) continue;`
        #       → 不红：没新增元素时 `if (marked === 0) return 0;` 先返回了；
        #     · 去掉 `if (marked === 0) return 0;`
        #       → 也不红：元素已被标属性，循环里一个都没新增，
        #         只剩 `firstNew` 为 null 这条兜底。
        #
        #   真相：这里有**三道**守卫叠加。必须同时退回三处，才等于修复前的样子。
        "重叠族群重复挂徽章（三处守卫同时退回旧行为）",
        OUTLINE,
        "家族徽章只有一个",
        [
            ('    if (el.hasAttribute("data-tv-loc-family")) continue;\n', ""),
            ("  if (marked === 0) return 0;", "  // if (marked === 0) return 0;"),
            (
                "const firstNew = elements.find((e) => e.isConnected"
                ' && !e.hasAttribute("data-tv-loc-family"));',
                "const firstNew = elements.find((e) => e.isConnected);",
            ),
        ],
    ),
]


def apply_case(src: str, subs: list[tuple[str, str]]) -> str | None:
    """把一条用例的所有替换都应用到源码；任一片段找不到就返回 None。"""
    out = src
    for old, new in subs:
        if old not in out:
            return None
        out = out.replace(old, new, 1)
    return out


def run_ui() -> tuple[int, str]:
    p = subprocess.run(
        [sys.executable, str(ROOT / "scripts/verify_template_ui.py")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return p.returncode, p.stdout


def backup_of(src: Path) -> Path:
    return src.with_suffix(src.suffix + BACKUP_SUFFIX)


def recover_if_needed() -> None:
    """上一次被中断时留下备份 → 先还原，否则后续都在测坏代码。"""
    for src in (DETAIL, LIST, PAGES, OUTLINE):
        bak = backup_of(src)
        if bak.exists():
            if bak.read_text(encoding="utf-8") != src.read_text(encoding="utf-8"):
                print(f"!! 检测到上次被中断：{src.name} 的备份与源码不同，先还原\n")
                src.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()
            print(f"已清理残留备份：{src.name}\n")


def main() -> int:
    recover_if_needed()
    originals = {p: p.read_text(encoding="utf-8") for p in (DETAIL, LIST, PAGES, OUTLINE)}
    for p, text in originals.items():
        backup_of(p).write_text(text, encoding="utf-8")

    try:
        code, out = run_ui()
        if code != 0:
            print("基线 UI 就不通过，先修基线")
            print(out[-3000:])
            return 1
        print("基线 UI：PASS\n")

        problems: list[str] = []
        skipped: list[str] = []
        for desc, target, expect, subs in CASES:
            original = originals[target]
            mutated = apply_case(original, subs)
            if mutated is None:
                print(f"  SKIP {desc}  （{target.name} 里找不到该片段）")
                skipped.append(desc)
                continue
            target.write_text(mutated, encoding="utf-8")
            try:
                code, out = run_ui()
            finally:
                target.write_text(original, encoding="utf-8")
            red = code != 0
            # 不只是"整体失败了"，要确认**正是那条**断言变红
            hit = [ln for ln in out.splitlines() if "FAIL" in ln and expect in ln]
            if red and hit:
                print(f"  RED  {desc}  ← {expect}")
            elif red:
                print(f"  RED? {desc}  （整体失败，但不是预期那条）")
                for ln in out.splitlines():
                    if "FAIL" in ln:
                        print("        " + ln.strip())
                problems.append(desc)
            else:
                print(f"  GREEN!! {desc}  —— 断言没有变红，它不是断言")
                problems.append(desc)

        for p, text in originals.items():
            p.write_text(text, encoding="utf-8")
        code, out = run_ui()
        ok_restore = code == 0
        print(f"\n还原后：{'PASS' if ok_restore else 'FAIL'}")
        if not ok_restore:
            print(out[-3000:])
            return 1
        if problems:
            print(f"\n{len(problems)} 条断言没按预期变红：{problems}")
            return 1
        print(f"\n{len(CASES) - len(skipped)} 条 UI 断言全部反向变红 → 这些断言是有效的")
        return 0
    finally:
        # ★ 无论怎么退出，都把源码恢复成原始内容并删掉备份。
        try:
            for p, text in originals.items():
                if p.read_text(encoding="utf-8") != text:
                    p.write_text(text, encoding="utf-8")
                bak = backup_of(p)
                if bak.exists():
                    bak.unlink()
        except Exception as e:  # noqa: BLE001
            print(f"!! 还原失败，请手工检查（备份在 *{BACKUP_SUFFIX}）：{e}")


if __name__ == "__main__":
    sys.exit(main())
