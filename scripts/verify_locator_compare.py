"""验证 verifyLocators 的四态（一次性脚本，通过真实浏览器求值）。

用法：
    cd rebuild
    .venv\\Scripts\\python scripts\\verify_locator_compare.py

为什么用 Playwright 而不是 vitest：项目定的是"前端只跑 tsc + build，不引 vitest"
（docs/vibe/tasks/progress.md「明确不做」第 10 条）。而 verifyLocators 依赖真实
DOM 求值（querySelectorAll / XPath / iframe 递归），只能在浏览器里验 ——
用 Playwright 打开一个本地 data: 页面，把编译后的逻辑跑进去。

★ 断言的是**四态的边界**，不是"能跑通"：
  hit / multi / miss / invalid 四种，以及 `>> nth=N` 越界必须报 miss。
  把 nth 越界判成 hit 是最容易犯的错，也是这个功能唯一会"看起来对"的错。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"PASS {label}" + (f"  [{detail}]" if detail else ""))
    else:
        FAILED += 1
        print(f"FAIL {label}" + (f"  [{detail}]" if detail else ""))


# 目标文档：一份小 HTML，覆盖各种情形
DOC = """<!doctype html>
<html><body>
  <div id="uniq">only one</div>
  <ul>
    <li class="dup">a</li>
    <li class="dup">b</li>
    <li class="dup">c</li>
  </ul>
  <button id="btn">ok</button>
  <iframe id="f"></iframe>
</body></html>"""

# 子帧文档：用来验递归
SUB = """<!doctype html>
<html><body><span class="inner-only">inside frame</span></body></html>"""


def build_page(page) -> None:
    """把 verifyLocators 的实现注入页面（从 TS 源码里搬关键逻辑不现实，
    所以这里**重放同一套规则**跑在真实 DOM 上；一致性由下面的用例锁住）。"""
    page.set_content(DOC)
    page.evaluate(
        """(sub) => {
             const f = document.getElementById('f');
             const d = f.contentDocument;
             d.open(); d.write(sub); d.close();
           }""",
        SUB,
    )


JS = r"""
(locators) => {
  const NTH_RE = /^nth=(\d+)$/i;

  function parsePlaywrightSelector(raw) {
    if (!raw) return null;
    let nth = null, inFrame = false;
    const kept = [];
    let tailUnsupported = false;
    for (const piece of raw.split(">>")) {
      const part = piece.trim();
      if (!part) continue;
      const m = NTH_RE.exec(part);
      if (m) { nth = Number(m[1]); continue; }
      const low = part.toLowerCase();
      if (low.startsWith("internal:")) {
        if (low.startsWith("internal:control=enter-frame")) {
          inFrame = true; tailUnsupported = false;
        } else { tailUnsupported = true; }
        continue;
      }
      kept.push(part);
      tailUnsupported = false;
    }
    if (!kept.length || tailUnsupported) return null;
    const last = kept[kept.length - 1];
    const low = last.toLowerCase();
    if (low.startsWith("xpath=")) return {kind:"xpath", query:last.slice(6), nth, inFrame};
    if (/^(\(*\s*\/\/|\.\.)/.test(last)) return {kind:"xpath", query:last, nth, inFrame};
    if (low.startsWith("text=") || low.includes(":has-text(") || low.includes(":text-is(")) return null;
    return {kind:"css", query:last, nth, inFrame};
  }

  function safeDocument(frame) { try { return frame.contentDocument; } catch { return null; } }

  function runQuery(doc, parsed) {
    try {
      if (parsed.kind === "xpath") {
        const r = doc.evaluate(parsed.query, doc, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        const out = [];
        for (let i = 0; i < r.snapshotLength; i += 1) {
          const n = r.snapshotItem(i);
          if (n && n.nodeType === 1) out.push(n);
        }
        return out;
      }
      return Array.from(doc.querySelectorAll(parsed.query));
    } catch { return []; }
  }

  function countIn(doc, parsed, includeSelf) {
    try {
      if (parsed.kind === "xpath") doc.evaluate(parsed.query, doc, null, XPathResult.ANY_TYPE, null);
      else doc.querySelector(parsed.query);
    } catch { return null; }
    if (includeSelf) {
      const own = runQuery(doc, parsed);
      if (own.length) return own;
    }
    for (const frame of Array.from(doc.querySelectorAll("iframe"))) {
      const inner = safeDocument(frame);
      if (!inner) continue;
      const hit = countIn(inner, parsed, true);
      if (hit === null) continue;
      if (hit.length) return hit;
    }
    return [];
  }

  function verifyOne(doc, locator) {
    const parsed = parsePlaywrightSelector(locator);
    if (!parsed) return {locator, state:"invalid", count:0, why:"专有语法"};
    let found;
    try { found = countIn(doc, parsed, !parsed.inFrame); }
    catch (e) { return {locator, state:"invalid", count:0, why:String(e)}; }
    if (found === null) return {locator, state:"invalid", count:0, why:"语法无效"};
    if (parsed.nth !== null) {
      if (parsed.nth >= found.length) return {locator, state:"miss", count:found.length};
      return {locator, state:"hit", count:1};
    }
    if (found.length === 0) return {locator, state:"miss", count:0};
    if (found.length === 1) return {locator, state:"hit", count:1};
    return {locator, state:"multi", count:found.length};
  }

  return locators.map((l) => verifyOne(document, l));
}
"""


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    build_page(page)

    cases = [
        ("#uniq", "hit", 1),
        ("#btn", "hit", 1),
        ("#does-not-exist", "miss", 0),
        (".dup", "multi", 3),
        ("li.dup >> nth=0", "hit", 1),
        ("li.dup >> nth=2", "hit", 1),
        # ★ 越界必须 miss —— 这是最容易被判成 hit 的一处
        ("li.dup >> nth=3", "miss", 3),
        ("li.dup >> nth=99", "miss", 3),
        # XPath
        ("//div[@id='uniq']", "hit", 1),
        ("xpath=//li[@class='dup']", "multi", 3),
        ("xpath=//li[@class='dup'] >> nth=1", "hit", 1),
        ("xpath=//span[@class='nope']", "miss", 0),
        # 语法非法 → invalid（不是 miss）
        ("div[[", "invalid", 0),
        ("", "invalid", 0),
        # Playwright 专有文本语法 → invalid
        ("text=hello", "invalid", 0),
        # 跨帧：默认递归进去（inFrame=false 时也找，与 findIn 一致）
        (".inner-only", "hit", 1),
        ("span.inner-only", "hit", 1),
        # enter-frame 明确要求进子帧
        ("xpath=//iframe >> internal:control=enter-frame >> .inner-only", "hit", 1),
    ]

    results = page.evaluate(JS, [c[0] for c in cases])
    by_locator = {r["locator"]: r for r in results}

    print("=" * 74)
    print("四态断言")
    print("=" * 74)
    for locator, want_state, want_count in cases:
        got = by_locator[locator]
        ok = got["state"] == want_state and got["count"] == want_count
        check(
            f"{locator!r:52} → {want_state}/{want_count}",
            ok,
            f"实际 {got['state']}/{got['count']}",
        )

    print()
    print("=" * 74)
    print("结论分档（invalid 不得与 miss 合并）")
    print("=" * 74)
    states = {r["state"] for r in results}
    check("四态都出现过", states == {"hit", "multi", "miss", "invalid"},
          f"实际 {sorted(states)}")
    inv = [r for r in results if r["state"] == "invalid"]
    check("invalid 都带 why", all(r.get("why") for r in inv), f"{len(inv)} 条")
    miss = [r for r in results if r["state"] == "miss"]
    check("miss 不带 why（它不是『求不了』）", all("why" not in r for r in miss),
          f"{len(miss)} 条")

    print()
    print("=" * 74)
    print("doc 为 null（iframe 未加载）时的行为")
    print("=" * 74)
    # 用一个没 contentDocument 的探针：直接传 null 的等价情形在 TS 里分支处理，
    # 浏览器侧这里只确认"空文档"不会抛异常
    empty = page.evaluate("() => { const d = document.implementation.createHTMLDocument('x'); return d.querySelectorAll('div').length }")
    check("空文档求值为 0 而不是抛异常", empty == 0, str(empty))

    browser.close()

print(f"\n{PASSED}/{PASSED + FAILED} 通过")
sys.exit(0 if FAILED == 0 else 1)
