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

BACKUP_SUFFIX = ".reverse-backup"

#: (说明, 目标文件, 原文, 替换成, 期望变红的断言关键词)
CASES: list[tuple[str, Path, str, str, str]] = [
    (
        "「收起变量」上方去掉横线",
        DETAIL,
        '<div className="border-t border-border/60 px-1.5">',
        '<div className="px-1.5">',
        "收起变量」上方有分隔横线",
    ),
    (
        "把「整族」徽章加回来",
        DETAIL,
        "        {isTpl ? (\n          /*",
        '        {isTpl ? (\n          <span data-tv-candidate-template-badge="1">整族</span>\n        ) : false ? (\n          /*',
        "「整族」徽章已移除",
    ),
    (
        "删掉卡片右上角的「删除」按钮",
        DETAIL,
        "                    {onClearTemplate ? (",
        "                    {false && onClearTemplate ? (",
        "模板卡片上有「删除」按钮",
    ),
    (
        "编辑态不再替换展示文本（两处各显示一遍）",
        DETAIL,
        "                    {editing ? (",
        "                    {false ? (",
        "编辑态：同一位置换成 textarea",
    ),
    (
        "去掉表达式行尾的铅笔",
        # ★ 不能只改属性值（`="1"` → `="x"`）：选择器是 `[data-tv-template-expression-pencil]`
        #   这种**存在性**判定，值改了照样命中 —— 实测就是这样"变不红"的。
        DETAIL,
        'data-tv-template-expression-pencil="1"',
        'data-tv-template-expression-pencil-gone="1"',
        "表达式行尾有可见的编辑入口",
    ),
    (
        "正则没命中时不再给诊断",
        DETAIL,
        '          {localProbe.state === "empty" && patternDiag?.hint ? (',
        "          {false ? (",
        "界面给出「正则口径不对」的诊断",
    ),
    (
        # ★★ 用户第 2 点（上一轮）：逻辑全对，只是不自动跑。
        #   把「已验过」的标记挪回 effect 里，就复现了真实的 StrictMode bug ——
        #   cleanup 取消定时器 → 第二遍 return → 探针永不执行。
        "自动验不再执行（标记挪回 effect，StrictMode 下被取消）",
        DETAIL,
        "      didAutoProbe.current = autoProbeSig;\n      const r = probeTemplate(doc, effective);",
        '      if (autoProbeSig) return;\n      const r = probeTemplate(doc, effective);',
        "打开就自动验出了结论",
    ),
    (
        # ★★ 用户第 2 点（本轮）：采集去重。把模板整族从覆盖集合里拿掉，
        #   就退回"只比已保存定位自己那个元素"—— 10 个族成员又会被重复采。
        "模板整族不再参与采集去重（退回只算已保存定位自己）",
        PAGES,
        "      if (l.template) {\n        const family = templateElements(doc, l.template);",
        "      if (false) {\n        const family = templateElements(doc, l.template);",
        "模板覆盖的族成员没有被重复采成草稿",
    ),
    (
        # ★★ 用户第 1 点：顺序。把两个区块换回"草稿在前"，
        #   "已保存排第一"必须立刻变红。
        "列表退回草稿在前（用户第 1 点的原样）",
        LIST,
        "            {locators.map((loc, i) => {",
        "            {[].map((loc: any, i: number) => {",
        "已保存定位排在索引 0",
    ),
]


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
    for src in (DETAIL, LIST, PAGES):
        bak = backup_of(src)
        if bak.exists():
            if bak.read_text(encoding="utf-8") != src.read_text(encoding="utf-8"):
                print(f"!! 检测到上次被中断：{src.name} 的备份与源码不同，先还原\n")
                src.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()
            print(f"已清理残留备份：{src.name}\n")


def main() -> int:
    recover_if_needed()
    originals = {p: p.read_text(encoding="utf-8") for p in (DETAIL, LIST, PAGES)}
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
        for desc, target, old, new, expect in CASES:
            original = originals[target]
            if old not in original:
                print(f"  SKIP {desc}  （{target.name} 里找不到该片段）")
                skipped.append(desc)
                continue
            target.write_text(original.replace(old, new, 1), encoding="utf-8")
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
