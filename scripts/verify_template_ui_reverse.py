"""UI 断言的反向验证：把界面改坏，确认对应的 UI 检查**真的变红**。

★ 为什么必须做：纯函数层已经有 18 条独立反向守卫，但本轮改动的重点是
  **界面**（横线、删除按钮、铅笔、同一位置换成输入框、"正则口径不对"提示）。
  这些断言如果不做反向验证，就可能是"改坏也照样绿"的装饰 ——
  上一轮已经踩过"逻辑对、界面空、tsc 全绿"的坑。

★ 安全设计（曾经踩到过）：上一版在一次运行里被中断（Ctrl+C / 超时），
  `finally` 没机会执行，源码里**留下了一条改坏的片段**（`{false ? (`），
  于是后面所有验证都在测一个坏掉的界面 —— 而日志里看不出来。

  现在做了三件事：
  1. 备份恢复到**独立文件**（`*.reverse-backup`），进程被杀也能人工还原；
  2. 每次改之前先写备份，跑完立刻还原；
  3. 启动时若发现备份文件存在且与源码不同，说明上一次被中断了 ——
     先还原再继续（并明确打印这件事）。

做法：改 TSX → 跑 UI 端到端 → 该条必须 FAIL → 还原 → 必须全绿。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend/src/components/pages/LocatorDetailPanel.tsx"
BACKUP = ROOT / "frontend/src/components/pages/LocatorDetailPanel.tsx.reverse-backup"

#: (说明, 原文, 替换成, 期望变红的断言关键词)
CASES: list[tuple[str, str, str, str]] = [
    (
        "「收起变量」上方去掉横线",
        '<div className="border-t border-border/60 px-1.5">',
        '<div className="px-1.5">',
        "收起变量」上方有分隔横线",
    ),
    (
        "把「整族」徽章加回来",
        "        {isTpl ? (\n          /*",
        '        {isTpl ? (\n          <span data-tv-candidate-template-badge="1">整族</span>\n        ) : false ? (\n          /*',
        "「整族」徽章已移除",
    ),
    (
        "删掉卡片右上角的「删除」按钮",
        "                    {onClearTemplate ? (",
        "                    {false && onClearTemplate ? (",
        "模板卡片上有「删除」按钮",
    ),
    (
        "编辑态不再替换展示文本（两处各显示一遍）",
        "                    {editing ? (",
        "                    {false ? (",
        "编辑态：同一位置换成 textarea",
    ),
    (
        "去掉表达式行尾的铅笔",
        # ★ 不能只改属性值（`="1"` → `="x"`）：选择器是 `[data-tv-template-expression-pencil]`
        #   这种**存在性**判定，值改了照样命中 —— 实测就是这样"变不红"的。
        #   必须把属性名本身换掉，元素才真的不再被选中。
        'data-tv-template-expression-pencil="1"',
        'data-tv-template-expression-pencil-gone="1"',
        "表达式行尾有可见的编辑入口",
    ),
    (
        "正则没命中时不再给诊断",
        '          {localProbe.state === "empty" && patternDiag?.hint ? (',
        "          {false ? (",
        "界面给出「正则口径不对」的诊断",
    ),
    (
        # ★★ 用户第 2 点那一类**唯一**的失败方式：逻辑全对，只是不自动跑。
        #   把「已验过」的标记挪回 effect 里，就复现了真实的 StrictMode bug ——
        #   cleanup 取消定时器 → 第二遍 return → 探针永不执行。
        #   这条断言必须能红，否则"打开就看见整族"永远是靠人手点出来的。
        "自动验不再执行（标记挪回 effect，StrictMode 下被取消）",
        "      didAutoProbe.current = autoProbeSig;\n      const r = probeTemplate(doc, effective);",
        '      if (autoProbeSig) return;\n      const r = probeTemplate(doc, effective);',
        "打开就自动验出了结论",
    ),
]


def run_ui() -> tuple[int, str]:
    p = subprocess.run(
        [sys.executable, str(ROOT / "scripts/verify_template_ui.py")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return p.returncode, p.stdout


def recover_if_needed() -> None:
    """上一次被中断时留下备份 → 先还原，否则后续都在测坏代码。"""
    if BACKUP.exists():
        bak = BACKUP.read_text(encoding="utf-8")
        cur = SRC.read_text(encoding="utf-8")
        if bak != cur:
            print("!! 检测到上次被中断：备份与源码不同，先还原\n")
            SRC.write_text(bak, encoding="utf-8")
        BACKUP.unlink()
        print("已清理残留备份\n")


def main() -> int:
    recover_if_needed()
    original = SRC.read_text(encoding="utf-8")
    BACKUP.write_text(original, encoding="utf-8")
    try:
        code, out = run_ui()
        if code != 0:
            print("基线 UI 就不通过，先修基线")
            print(out[-3000:])
            return 1
        print("基线 UI：PASS\n")

        problems: list[str] = []
        skipped: list[str] = []
        for desc, old, new, expect in CASES:
            if old not in original:
                print(f"  SKIP {desc}  （源码里找不到该片段）")
                skipped.append(desc)
                continue
            SRC.write_text(original.replace(old, new, 1), encoding="utf-8")
            try:
                code, out = run_ui()
            finally:
                SRC.write_text(original, encoding="utf-8")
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

        SRC.write_text(original, encoding="utf-8")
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
            if SRC.read_text(encoding="utf-8") != original:
                SRC.write_text(original, encoding="utf-8")
            if BACKUP.exists():
                BACKUP.unlink()
        except Exception as e:  # noqa: BLE001
            print(f"!! 还原失败，请手工检查（备份在 {BACKUP}）：{e}")


if __name__ == "__main__":
    sys.exit(main())
