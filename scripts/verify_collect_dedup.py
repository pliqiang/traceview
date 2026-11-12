"""真实浏览器验证：去重 46→36、跳过 10；顺序已保存在前。

★ 两件事都要测，而且要用**真实元素身份**，不是字符串匹配 ——
  上一版用 `re.test(selector)` 判重叠，测出来的是"字符串里有没有这个词"，
  不是"这两个是不是同一个元素"（身份 selector 是 nth 链，根本不含 class 名）。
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
PAGE = ROOT / "traceview_data" / "archives" / "4c9bc87e153fee76" / "page.html"
TPL = {
    "expression": '//div[@class="file-name" and normalize-space(text())="{{name}}"]',
    "base": '//div[@class="file-name"]',
    "syntax": "xpath",
    "variable": {"name": "name", "desc": "name", "pattern": ""},
}

DRIVER = """
import { elementsInRegion, splitCollected } from "./src/lib/regions";
import { templateElements } from "./src/lib/template-locator";

(window as any).__TV_DEDUP__ = (box, tpl) => {
  const items = elementsInRegion(document, box);
  const family = templateElements(document, tpl);
  const covered = new Set(family);
  const { fresh, skipped } = splitCollected(items, covered);
  return {
    total: items.length,
    familySize: family.length,
    fresh: fresh.length,
    skipped: skipped.length,
    skippedTexts: skipped.map((s) => s.text),
    freshHasFamilyText: fresh
      .filter((f) => covered.has(f.el))
      .map((f) => f.text),
  };
};
"""


def build() -> Path:
    eb = next((FE / "node_modules/.pnpm").glob("esbuild@*/node_modules/esbuild/bin/esbuild"))
    src = FE / "_tmp_dedup.ts"
    src.write_text(DRIVER, encoding="utf-8")
    out = Path(tempfile.gettempdir()) / "tv_dedup.js"
    subprocess.run(
        ["node", str(eb), src.name, "--bundle", "--platform=browser", "--format=iife",
         f"--outfile={out}", "--log-level=warning"],
        cwd=FE, check=True,
    )
    src.unlink()
    return out


def main() -> int:
    p = ROOT / "traceview_data/pages/p56cbaf7efe9fccd/regions.json"
    regions = json.loads(p.read_text(encoding="utf-8"))["regions"]
    reg = next(r for r in regions if r.get("signature") == "#dragTarget|block")
    box = reg["boxes"]["4c9bc87e153fee76"]
    vp = box.get("viewport") or {"w": 2048, "h": 1031}
    out = build()
    bad = 0
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(viewport={"width": vp["w"], "height": vp["h"]})
        pg.goto(PAGE.as_uri(), wait_until="domcontentloaded")
        pg.wait_for_timeout(900)
        pg.add_script_tag(path=str(out))
        res = pg.evaluate("(a) => window.__TV_DEDUP__(a[0], a[1])", [box, TPL])
        print(json.dumps({k: v for k, v in res.items() if k != "skippedTexts"},
                         ensure_ascii=False, indent=2))
        print("被跳过的元素文本：", json.dumps(res["skippedTexts"], ensure_ascii=False))

        def check(cond: bool, name: str, detail: str = "") -> None:
            nonlocal bad
            print(("  ok   " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail else ""))
            if not cond:
                bad += 1

        check(res["familySize"] == 10, "模板整族 = 10 个", str(res["familySize"]))
        check(res["total"] == 46, "采集候选 = 46 个", str(res["total"]))
        check(res["skipped"] == 10, "★ 跳过 10 个（模板已覆盖）", str(res["skipped"]))
        check(res["fresh"] == 36, "★ 新草稿 = 36 个（46 - 10）", str(res["fresh"]))
        check(not res["freshHasFamilyText"],
              "★★ 新草稿里没有任何一个属于模板那一族", str(res["freshHasFamilyText"]))
        for want in ["V11", "V9", "V8", "信创V8", "V10", "开放平台", "V12"]:
            check(want in res["skippedTexts"], f"族成员 {want} 确实在跳过列表里")
        b.close()
    print("\n" + ("全部通过" if bad == 0 else f"{bad} 项不合格"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
