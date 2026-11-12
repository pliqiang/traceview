"""一条命令跑完全部相关验证，供提交前/回归时用。

顺序刻意是「便宜的先跑」：
1. 后端 pytest（快，且覆盖真实 HTTP 契约）
2. TS 纯函数 + 真实 XPath 求值（中）
3. 前端 UI 端到端（慢，需要 vite + backend 在跑）
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT / "frontend"
API = "http://127.0.0.1:9411"
BASE = "http://127.0.0.1:5273"


def run(desc: str, args: list[str], cwd: Path) -> bool:
    print(f"\n{'=' * 70}\n{desc}\n{'=' * 70}")
    p = subprocess.run(args, cwd=cwd)
    ok = p.returncode == 0
    print(f"→ {desc}: {'PASS' if ok else 'FAIL'}")
    return ok


def snapshot() -> dict:
    """数据基线快照：**直接读页面文件**，不读 API。

    ★ 不能用 `/api/pages/tree` 的 `locator_count`：那是写盘时刷新的**投影**，
      有缓存时机差。上一版就是这样，脚本自己打印"跑完 1 条"却说 PASS ——
      拿一个会滞后的数字当基线，等于给自己发一张假的通过证。
      基线要直接数磁盘上的事实。
    """
    data = ROOT / "traceview_data"
    out: dict[str, tuple[int, int, int]] = {}
    for p in sorted((data / "pages").glob("*/locators.json")):
        locs = json.loads(p.read_text(encoding="utf-8")).get("locators") or []
        out[p.parent.name] = (len(locs), 0, 0)
    for p in sorted((data / "pages").glob("*/regions.json")):
        key = p.parent.name
        regs = json.loads(p.read_text(encoding="utf-8")).get("regions") or []
        n = out.get(key, (0, 0, 0))
        out[key] = (n[0], len(regs), n[2])
    archives = len([d for d in (data / "archives").iterdir() if d.is_dir()])
    return {"pages": out, "archives": archives}


def main() -> int:
    results: list[tuple[str, bool]] = []

    def show(label: str, snap: dict) -> None:
        print(f"{label}：archives={snap['archives']} pages={snap['pages']}")

    try:
        before = snapshot()
        show("数据基线（跑前）", before)
    except Exception as e:  # noqa: BLE001
        print(f"读不到数据目录（{e}）—— 跳过数据对比")
        before = None

    results.append(("pytest（后端全量）",
                    run("pytest", [sys.executable, "-m", "pytest", "-q"], ROOT)))

    results.append(("TS 纯函数 + 真实浏览器求值",
                    run("verify_template_expressions",
                        [sys.executable, "scripts/verify_template_expressions.py"], ROOT)))

    # ★ 采集去重：用户明确要求"已经匹配上的不要再采一遍"。
    #   它和模板的取值绑定**不是同一件事**，所以单独一个脚本 ——
    #   在 `verify_template_expressions` 里塞进去会让那个脚本名不副实。
    #   用真实归档 + 真实元素身份，不是字符串匹配（字符串匹配会给出假结论）。
    results.append(("采集去重（模板整族不重复采）",
                    run("verify_collect_dedup",
                        [sys.executable, "scripts/verify_collect_dedup.py"], ROOT)))

    # ★ 反向验证也进总闸：断言"能变红"这件事本身必须每次都被检查，
    #   否则某天有人把守卫改松了，正向测试照样全绿。
    results.append(("反向验证（改坏必须变红）",
                    run("verify_template_reverse",
                        [sys.executable, "scripts/verify_template_reverse.py"], ROOT)))

    ui_ok = True
    if before is not None:
        # ★ 只要后端和 vite 在跑就跑 UI；不在跑就明说跳过（不当成通过）。
        try:
            urllib.request.urlopen(f"{API}/api/pages/tree", timeout=5).read()
            urllib.request.urlopen(f"{BASE}/", timeout=5).read()
        except Exception as e:  # noqa: BLE001
            print(f"\n!! 后端或前端没在跑（{e}）—— UI 端到端**跳过**（不算通过）")
            results.append(("前端 UI 端到端（跳过）", False))
        else:
            ui_ok = run("verify_template_ui",
                        [sys.executable, "scripts/verify_template_ui.py"], ROOT)
            results.append(("前端 UI 端到端", ui_ok))
            # ★★ UI 断言自己也要反向验证：本轮改的全是**界面**
            #   （横线 / 删除按钮 / 铅笔 / 同一位置换成输入框 / 正则口径提示），
            #   纯函数层的 18 条反向守卫覆盖不到它们。
            #   实测踩到过一条"改坏了也不变红"的假断言（铅笔那条，
            #   原因是选择器按属性**存在性**判，只改值照样命中）。
            # ★ 它很慢（每条要跑一遍完整 UI），所以只在 UI 通过后才跑。
            if ui_ok:
                results.append(("UI 断言反向验证（改坏界面必须变红）",
                                run("verify_template_ui_reverse",
                                    [sys.executable, "scripts/verify_template_ui_reverse.py"],
                                    ROOT)))
            else:
                results.append(("UI 断言反向验证（跳过：UI 未通过）", False))

    results.append(("tsc --noEmit",
                    run("tsc", ["node", "node_modules/typescript/bin/tsc", "--noEmit"], FE)))
    results.append(("vite build",
                    run("build", ["node", "node_modules/vite/bin/vite.js", "build"], FE)))

    if before is not None:
        after = snapshot()
        show("数据基线（跑后）", after)
        same = before == after
        results.append(("数据未被改变", same))
        if not same:
            print("!! 数据变了 —— 测试污染了被测数据，必须先还原再提交：")
            print(f"   before={before}")
            print(f"   after ={after}")

    print(f"\n{'=' * 70}")
    for name, ok in results:
        print(f"  {'PASS' if ok else 'FAIL':<5} {name}")
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
