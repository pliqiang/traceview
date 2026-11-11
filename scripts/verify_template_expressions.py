"""在真实浏览器里验：模板拼出来的表达式**真的能求值**，且语义正确。

为什么必须单独跑一遍
====================

纯函数测试只能证明"字符串长得对"。而这类错误只有真求值才暴露：
XPath 1.0 里 `'` 的拼接、`concat()` 的拆段、CSS 里的反斜杠转义 ——
**写错了照样是一段语法合法的字符串**，只有拿真引擎求值才发现求出来的不是原来那个值。

★ 关键设计：不手写期望字面量。
  输入值 → 由 TypeScript 实现产出表达式 → 交给 Chromium 求值 →
  断言「求值结果 == 原值」。手写期望已经错过两轮（值里引号顺序看反），
  那种"两边都写错、互相印证"的绿是最危险的一种。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT / "frontend"

#: 一页同模板、只有名字不同的行。名字是**纯文本节点**（复刻真实归档形态）。
HTML = """<!doctype html><html><body>
<div class="filelist"><div class="row"><span class="cell"></span></div></div>
</body></html>"""

failures: list[str] = []
checks = 0


def ok(cond: bool, name: str, detail: str = "") -> None:
    global checks
    checks += 1
    if cond:
        print("  ok   " + name)
    else:
        failures.append(name)
        print("  FAIL " + name + (f"  [{detail}]" if detail else ""))


def build_roundtrip() -> list[dict]:
    """跑 TS 端测试，取它导出的 {value, expression} 对。"""
    eb = next((FE / "node_modules/.pnpm").glob("esbuild@*/node_modules/esbuild/bin/esbuild"))
    out = Path(tempfile.gettempdir()) / "traceview_template_roundtrip.mjs"
    # ★ esbuild 的 bin 是个 **JS 脚本**，必须用 node 跑（用 sys.executable 会把
    #   JS 当 Python 解析，报 "unterminated string literal"）。
    # ★ 产物写到系统临时目录：不污染仓库，也不会被误提交。
    subprocess.run(
        ["node", str(eb), "tests/template-locator.test.ts", "--bundle",
         "--platform=node", "--format=esm", f"--outfile={out}", "--log-level=warning"],
        cwd=FE, check=True,
    )
    proc = subprocess.run(
        ["node", str(out)], cwd=FE, capture_output=True, text=True, encoding="utf-8"
    )
    print(proc.stdout)
    if proc.returncode != 0:
        raise SystemExit("TS 端纯函数测试未通过，先修它再跑浏览器验证")
    for line in proc.stdout.splitlines():
        if line.startswith("ROUNDTRIP_JSON="):
            return json.loads(line.split("=", 1)[1])
    raise SystemExit("没能从 TS 端拿到 ROUNDTRIP_JSON")


def main() -> int:
    pairs = build_roundtrip()
    print(f"\n== 浏览器求值：{len(pairs)} 条表达式 ==")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(HTML)

        for item in pairs:
            value, expr, syntax = item["value"], item["expression"], item["syntax"]
            if syntax == "xpath":
                # 表达式是 `//a[...] = <lit>]` 形态：取谓词右侧那段当字符串求值
                rhs = expr.split("normalize-space()=", 1)[-1].rstrip("]")
                got = page.evaluate(
                    """(c) => document.evaluate(c, document, null,
                        XPathResult.STRING_TYPE, null).stringValue""",
                    rhs,
                )
            else:
                # CSS 形态：直接把它当成一个能被 querySelectorAll 解析的选择器
                ok_css = page.evaluate(
                    """(c) => { try { document.querySelectorAll(c); return true; }
                                  catch (e) { return false; } }""",
                    expr,
                )
                ok(ok_css, f"CSS 语法可解析 · {value!r}", expr)
                continue
            ok(got == value, f"XPath 求值还原 · {value!r}", f"得到 {got!r} · {expr}")

        print("\n== 非法表达式必须抛（探针据此报 unsupported，而不是'找不到'）==")
        threw = page.evaluate(
            """() => { try { document.evaluate('//a[', document, null,
                        XPathResult.ANY_TYPE, null); return false; } catch (e) { return true; } }"""
        )
        ok(threw, "非法 XPath 会抛错")
        threw_css = page.evaluate(
            "() => { try { document.querySelector('a[title='); return false; } catch (e) { return true; } }"
        )
        ok(threw_css, "非法 CSS 会抛错")

        print("\n== `and` 连接的谓词：取值必须取到真值，不是布尔串 ==")
        # ★★ 用户实测反馈：`//div[@class="file-name" and normalize-space(text())="{{name}}"]`
        #   界面那列取值全是 true。根因是 `and` 连接的整段是**布尔表达式**，
        #   STRING_TYPE 求值只会给 "true"/"false"。
        #
        #   这一段的期望值**不手写**：先用引擎求出 at-val / bool-expr 两个值，
        #   再断言"两者不同、且 bool 是 true"。手写期望已经错过两轮。
        and_probe = page.evaluate(
            """() => {
                const d = document.createElement('div');
                d.className = 'file-name';
                d.textContent = 'V11';
                document.body.appendChild(d);
                const val = document.evaluate('normalize-space(text())', d, null,
                    XPathResult.STRING_TYPE, null).stringValue;
                const bool = document.evaluate(
                    '@class="file-name" and normalize-space(text())', d, null,
                    XPathResult.STRING_TYPE, null).stringValue;
                d.remove();
                return { val, bool };
            }"""
        )
        ok(and_probe["val"] == "V11",
           "★ 单项取值求到真值", repr(and_probe["val"]))
        ok(and_probe["bool"] == "true",
           "★★ 整段布尔表达式求值就是 \"true\"（这就是那个坑的正身）",
           repr(and_probe["bool"]))
        ok(and_probe["val"] != and_probe["bool"],
           "★★ 两者必须不同 —— 拿错一个就永远匹配不上",
           f"val={and_probe['val']!r} bool={and_probe['bool']!r}")

        print("\n== 可见性口径：隐藏节点计入 total 但不计入 visible ==")
        vis = page.evaluate(
            """() => {
                const host = document.querySelector('.filelist');
                for (let i = 0; i < 3; i++) {
                    const a = document.createElement('a');
                    a.className = 'display-name'; a.textContent = 'V' + i;
                    host.appendChild(a);
                }
                const hidden = document.createElement('a');
                hidden.className = 'display-name'; hidden.textContent = 'VX';
                hidden.style.display = 'none'; host.appendChild(hidden);
                const r = document.evaluate(
                    `//a[contains(concat(" ",normalize-space(@class)," ")," display-name ")]`,
                    document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                let visible = 0;
                for (let i = 0; i < r.snapshotLength; i++) {
                    const el = r.snapshotItem(i);
                    const rect = el.getBoundingClientRect();
                    const cs = getComputedStyle(el);
                    if (rect.width >= 2 && rect.height >= 2 &&
                        cs.display !== 'none' && cs.visibility !== 'hidden') visible++;
                }
                return { total: r.snapshotLength, visible };
            }"""
        )
        ok(vis["total"] == 4 and vis["visible"] == 3, "隐藏的算 total 不算 visible", str(vis))

        browser.close()

    print(f"\n结果：{checks - len(failures)} passed, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
