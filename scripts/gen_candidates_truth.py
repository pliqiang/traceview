"""对拍真值生成器（**开发期工具**）：在真实 Chromium 里跑真实前端代码。

为什么需要它
============

``view/candidates.py`` 是 ``frontend/src/lib/locator.ts`` 的 ``locatorCandidates()``
的复刻，而"复刻得像"这件事**不能用读代码来证明**：``locatorFor`` 背后是
``css-selector-generator``（组合枚举 + 逐级上升 + 两次验证），实际走哪条路径
依赖页面的具体形状。实测两个最容易错的分支都是读代码读不出来的：

1. ``:nth-child`` 那一支**真的会赢** —— 父级有 id、自身无锚点的 ``div``，
   最终产出的是 ``#parent > div:nth-child(5)``；
2. id 不唯一时，库**完全不产生** id 片段（不是"产生了但排后面"）。

所以真值只能跑出来。这个脚本就是"跑"的那一半：

1. 用 esbuild 把**真实**的 ``src/lib/locator.ts`` 打成 IIFE；
2. 起 Chromium（playwright）加载夹具 HTML，注入打包产物；
3. 对每个元素调真实的 ``locatorCandidates()``，把结果写成一个 JSON；
4. ``tests/test_candidates_parity.py`` 拿这份 JSON 与 Python 复刻逐条比对 ——
   而且**把 JSON 内联进了测试文件**，所以 CI 里不需要 node / 浏览器。

用法（改夹具或改前端生成器后重跑）::

    python scripts/gen_candidates_truth.py

★ 为什么产物要**内联进测试**而不是每次现场跑：CI 里没有 node/Chromium 的保证，
  而这条契约的目的恰恰是"前端改规则时两边必须同步改" —— 需要的是**写死的真值**
  在 Python 侧红掉。与 ``tests/test_confidence.py`` 的对拍表同一个做法。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
FIXTURE = Path(__file__).resolve().parent / "candidates-fixture.html"
OUTPUT = Path(__file__).resolve().parent / "candidates-truth.json"

#: 身份 selector —— 与 ``lib/regions.ts:stableSelector``（:40）**逐字相同**。
#:
#: ★ 为什么不 import 那个函数：``regions.ts`` 会连带拉进 ``template-locator.ts``
#:   与整个几何模块，打包几分钟只为 40 行函数。这份内联版本**只用于给夹具生成
#:   身份 selector 键**，不参与候选计算；它漂移了也不会让候选对拍失效
#:   （候选的真值是 ``locatorCandidates``，那个是真的）。
STABLE_SELECTOR_JS = """
function stableSelector(el) {
  const doc = el.ownerDocument;
  const unique = (sel) => {
    try { return doc.querySelectorAll(sel).length === 1; } catch { return false; }
  };
  const cssEscape = (v) => CSS.escape(v);
  if (el.id) {
    const byId = "#" + cssEscape(el.id);
    if (unique(byId)) return byId;
  }
  const tag = el.tagName.toLowerCase();
  const cls = Array.from(el.classList)
    .filter((c) => c && !c.startsWith("tvr-"))
    .slice(0, 2)
    .map((c) => "." + cssEscape(c))
    .join("");
  const simple = tag + cls;
  if (unique(simple)) return simple;
  const parts = [];
  let cur = el;
  for (let depth = 0; cur && cur !== doc.documentElement && depth < 8; depth += 1) {
    const name = cur.tagName.toLowerCase();
    const parent = cur.parentElement;
    if (!parent) {
      parts.unshift(name);
    } else {
      const sameTag = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
      parts.unshift(name + ":nth-of-type(" + (sameTag.indexOf(cur) + 1) + ")");
    }
    const candidate = parts.join(" > ");
    if (unique(candidate)) return candidate;
    cur = cur.parentElement;
  }
  return parts.join(" > ") || simple;
}
"""

#: 在页面里为每个元素取候选。**逐字调用前端函数**，不做任何包装判断。
COLLECT_JS = """
() => {
  const out = [];
  let index = 0;
  for (const el of document.querySelectorAll("*")) {
    let candidates;
    try {
      candidates = window.tvLocator.locatorCandidates(el);
    } catch {
      candidates = [];
    }
    out.push({
      index,
      selector: window.__stableSelector(el),
      tag: el.tagName.toLowerCase(),
      text: (el.textContent ?? "").replace(/\\s+/g, " ").trim().slice(0, 60),
      candidates: candidates.map((c) => ({
        locator: c.locator,
        confidence: c.confidence,
        basis: c.basis,
        why: c.why,
      })),
    });
    index += 1;
  }
  return out;
}
"""

#: 注入方式：``add_init_script``，**不是** ``addScriptTag``，也不是 eval。
#:
#: ★ 为什么不能用 ``addScriptTag``：它会往文档里**插一个 ``<script>`` 元素**，
#:   于是一来它自己成了"页面元素"（对拍表里多出两行垃圾），二来它把
#:   ``<head>``/``<body>`` 里的**兄弟序全部挤后一位** —— 而 ``:nth-child``
#:   恰恰按兄弟序算。实测这一条会让 ``div:nth-child(3)`` 变成 ``div:nth-child(5)``，
#:   **整张对拍表全红**，而原因是"我们在测量时改动了被测量的对象"。
#:
#: ★ 为什么不能用间接 eval：esbuild 的 IIFE 产物以 ``"use strict"`` 开头，
#:   而严格模式下的 eval 有**自己的变量环境** —— ``var tvLocator`` 不会挂到
#:   ``window`` 上，实测 ``typeof window.tvLocator === "undefined"``，
#:   于是每个元素都算出"零条候选"，而那看起来像"生成器全坏了"。
#:
#: ``add_init_script`` 走 CDP 的 ``Page.addScriptToEvaluateOnNewDocument``，
#: 在文档创建时执行、**不产生任何节点**，正是这里要的。
def _install(page, code: str) -> None:
    page.add_init_script(script=code)


def _bundle(dest: Path) -> Path:
    """用 esbuild 把真实 ``locator.ts`` 打成 IIFE（浏览器可直接注入）。"""
    esbuild = FRONTEND / "node_modules" / ".bin" / "esbuild.CMD"
    if not esbuild.is_file():
        raise SystemExit(f"找不到 esbuild：{esbuild}（先 cd frontend && npm install）")
    subprocess.run(
        [
            str(esbuild),
            str(FRONTEND / "src" / "lib" / "locator.ts"),
            "--bundle",
            "--format=iife",
            "--global-name=tvLocator",
            f"--outfile={dest}",
        ],
        check=True,
        cwd=str(FRONTEND),
        capture_output=True,
    )
    return dest


def generate() -> list[dict]:
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp:
        bundle = _bundle(Path(tmp) / "locator.js")
        bundle_text = bundle.read_text(encoding="utf-8")
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                # ★ 必须在 ``goto`` **之前**装 init script：它只在"新文档创建"时
                #   执行一次。用 ``set_content``（内部是 ``document.write``）时文档
                #   不新建，init script 只在最初的 ``about:blank`` 跑过一次 ——
                #   实测现象是 ``window.tvLocator`` 恒为 undefined，每个元素都算出
                #   "零条候选"，看起来像"生成器全坏了"。
                #
                # ★ 还要**显式**把它挂到 ``globalThis``：esbuild 的 IIFE 产物以
                #   ``"use strict"`` 开头，严格模式下模块作用域里的 ``var tvLocator``
                #   **不会**成为全局对象属性（实测 ``typeof globalThis.tvLocator ===
                #   "undefined"``，而 ``var`` 本身是有值的）。加一行显式赋值最稳。
                _install(page, bundle_text + "\nglobalThis.tvLocator = tvLocator;")
                _install(
                    page,
                    STABLE_SELECTOR_JS + "\nglobalThis.__stableSelector = stableSelector;",
                )
                page.goto(FIXTURE.as_uri(), wait_until="domcontentloaded")
                return page.evaluate(COLLECT_JS)
            finally:
                browser.close()


def main() -> int:
    rows = generate()
    OUTPUT.write_text(
        json.dumps(
            {
                "fixture": FIXTURE.name,
                "generator": "css-selector-generator@3.9.4 via frontend/src/lib/locator.ts",
                "note": (
                    "由 scripts/gen_candidates_truth.py 生成。**不要手改** —— "
                    "它是 tests/test_candidates_parity.py 的真值，改了就等于把契约改成"
                    "'Python 说了算'，那条测试就失去意义了。"
                ),
                "elements": rows,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"写出 {OUTPUT}（{len(rows)} 个元素）")
    return 0


if __name__ == "__main__":
    if shutil.which("node") is None:
        print("没有 node，无法对拍", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main())
