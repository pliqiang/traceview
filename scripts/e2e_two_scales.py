"""验证「两种比例 + 一个开关」的设计。

规则（用户口径，逐条对应）
--------------------------
1. **切块总是默认比例，只有点定位时用定位比例。**
   → 切块之后画面必须是这一块自己的 `fitScale`，哪怕之前点过定位。
2. **点 +/- 手动改的比例和自动算的比例，最终保存是同一个值。**
   → 只有 `focusScale` 一个变量，两种来源都写它。
3. **定位比例跨切块保存**（但切块不用它，只在点定位时才登场）。
4. **「适应」置空 → 退回默认比例。**

状态只有三个：`focusScale`（一个数）、`focusing`（用不用它）、
`wholeZoom`（整页视图，与单块互不影响）。

★ 本脚本**不硬编码期望百分比**：舞台尺寸随窗口/列宽变化（同一块在 1143
  窗口下是 55%，在 1680 窗口下是 84%）。硬编码会让测试在换窗口后集体假红。
  所有期望值都按实测舞台现算。
"""

from __future__ import annotations

import sys
import urllib.parse

from playwright.sync_api import sync_playwright

from _e2e_cleanup import page_of_archive, restore_page, snapshot_page

WEB = "http://127.0.0.1:5273"
ARCHIVE = "4c9bc87e153fee76"

RAIL = ("#page-left|left_rail", 200, 1031)   # 不超标
MAIN = ("#dragTarget|block", 1521, 907)      # 超标（100% 下 1.59x）

ok: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    ok.append((name, bool(cond), detail))
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"  [{detail}]" if detail else ""))


def fit_scale(stage: dict, w: int, h: int, pad: int = 24) -> float:
    return min(1.0, (stage["w"] - pad) / w, (stage["h"] - pad) / h)


def main() -> None:
    page_key = page_of_archive(ARCHIVE)
    before = snapshot_page(page_key)

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": 1143, "height": 700})
            errors: list[str] = []
            pg.on("pageerror", lambda e: errors.append(str(e)))

            def scale_of() -> float | None:
                v = pg.evaluate(
                    """() => { const e = document.querySelector('[data-tv-crop]');
                        return e ? Number(e.getAttribute('data-tv-scale')) : null }"""
                )
                return None if v is None else float(v)

            def stage_of() -> dict:
                return pg.evaluate(
                    """() => { const e = document.querySelector('[data-tv-stage]');
                        const r = e.getBoundingClientRect();
                        return {w: r.width, h: r.height} }"""
                )

            def open_block(sig: str, tag: str) -> None:
                pg.goto(
                    f"{WEB}/#/pages?arch={ARCHIVE}&region={urllib.parse.quote(sig, safe='')}&t={tag}"
                )
                pg.reload()
                pg.wait_for_selector("[data-tv-crop]", timeout=30000)
                pg.wait_for_timeout(2600)

            def nav(sig: str) -> None:
                """页内切块（不 reload，保留内存状态 —— 这是"跨切块保存"的前提）。"""
                pg.evaluate(
                    """(a) => { window.location.hash =
                        '#/pages?arch=' + a.k + '&region=' + encodeURIComponent(a.s); }""",
                    {"k": ARCHIVE, "s": sig},
                )
                pg.wait_for_timeout(2200)

            open_block(MAIN[0], "init")
            st = stage_of()
            exp_main = fit_scale(st, MAIN[1], MAIN[2])
            exp_rail = fit_scale(st, RAIL[1], RAIL[2])
            print(f"舞台 {st['w']:.0f}x{st['h']:.0f} · 主块默认 {exp_main*100:.1f}% · 左导航默认 {exp_rail*100:.1f}%")

            # ============ 1. 切块初始 = 该块默认 ============
            print("\n== 1. 切块初始 = 这一块自己的默认比例 ==")
            check(
                "主块初始 = 它的 fitScale",
                scale_of() is not None and abs(scale_of() - exp_main) < 0.02,
                f"{scale_of()*100:.1f}% vs {exp_main*100:.1f}%",
            )

            # ============ 2. 点定位 → 进入定位态，算出并保存比例 ============
            print("\n== 2. 点定位 → 用定位比例（并保存下来）==")
            rows = pg.locator("[data-tvr-locator]")
            check("主块有定位", rows.count() > 0, f"{rows.count()} 条")
            rows.first.click()
            pg.wait_for_timeout(1500)
            s_focus = scale_of()
            print(f"      点定位后 = {s_focus*100:.1f}%")
            check(
                "点定位后比例变大",
                s_focus is not None and s_focus > exp_main + 0.05,
                f"{exp_main*100:.0f}% → {s_focus*100:.0f}%",
            )
            check("不超 100%", s_focus is not None and s_focus <= 1.001, f"{s_focus*100:.1f}%")

            # ============ 3. 切块 → 回到默认（这是用户第 1 条规则）============
            print("\n== 3. 切块 → 回到该块默认（即使之前点过定位）==")
            nav(RAIL[0])
            s_rail = scale_of()
            check(
                "切到左导航 = 左导航默认（不是定位比例）",
                s_rail is not None and abs(s_rail - exp_rail) < 0.02,
                f"{s_rail*100:.1f}% vs 期望 {exp_rail*100:.1f}%（定位比例是 {s_focus*100:.0f}%）",
            )
            # 再切回主块也必须是默认
            nav(MAIN[0])
            s_main_back = scale_of()
            check(
                "切回主块 = 主块默认（不是上次的定位比例）",
                s_main_back is not None and abs(s_main_back - exp_main) < 0.02,
                f"{s_main_back*100:.1f}% vs 期望 {exp_main*100:.1f}%",
            )

            # ============ 4. 在别的块点定位 → 用保存的那个值（跨块）============
            print("\n== 4. 在别的块点定位 → 沿用保存的定位比例（跨切块）==")
            nav(RAIL[0])
            rows2 = pg.locator("[data-tvr-locator]")
            check("左导航有定位", rows2.count() > 0, f"{rows2.count()} 条")
            rows2.first.click()
            pg.wait_for_timeout(1500)
            s_rail_focus = scale_of()
            print(f"      点定位后 = {s_rail_focus*100:.1f}%（保存值 {s_focus*100:.1f}%）")
            check(
                "跨块沿用同一个定位比例（不重算）",
                s_rail_focus is not None and abs(s_rail_focus - s_focus) < 0.03,
                f"{s_rail_focus*100:.1f}% vs {s_focus*100:.1f}%",
            )

            # ============ 5. 「适应」→ 退回默认 ============
            print("\n== 5. 点「适应」→ 退回该块默认 ==")
            pg.locator("[data-tv-zoom-fit='block']").click()
            pg.wait_for_timeout(1200)
            s_fit = scale_of()
            check(
                "在左导航点「适应」→ 左导航默认",
                s_fit is not None and abs(s_fit - exp_rail) < 0.02,
                f"{s_fit*100:.1f}% vs 期望 {exp_rail*100:.1f}%",
            )
            check("不是下界 20%", s_fit is not None and s_fit > 0.25, f"{s_fit*100:.1f}%")

            # ============ 6. 手动 ± 与自动写同一个值 ============
            print("\n== 6. 手动 ± 与自动算的写同一个值 ==")
            nav(MAIN[0])
            # 先点定位把定位态打开
            rows3 = pg.locator("[data-tvr-locator]")
            rows3.first.click()
            pg.wait_for_timeout(1300)
            s_auto = scale_of()
            # 手动 + 一次
            pg.locator("[data-tv-zoom-in='block']").click()
            pg.wait_for_timeout(600)
            s_manual = scale_of()
            print(f"      自动 {s_auto*100:.1f}% → 手动+ 之后 {s_manual*100:.1f}%")
            check("手动 ± 能改变比例", s_manual is not None and abs(s_manual - s_auto) > 0.005,
                  f"{s_auto*100:.0f}% → {s_manual*100:.0f}%")

            # 切走再切回：必须回到默认（切块总是默认比例）
            nav(RAIL[0])
            nav(MAIN[0])
            s_after_switch = scale_of()
            check(
                "切块后回到默认（手动值也不跨切块生效）",
                s_after_switch is not None and abs(s_after_switch - exp_main) < 0.02,
                f"{s_after_switch*100:.1f}% vs 期望 {exp_main*100:.1f}%",
            )

            # 但再点定位，用的还是手动改过的那个值（同一个变量）
            rows4 = pg.locator("[data-tvr-locator]")
            rows4.first.click()
            pg.wait_for_timeout(1400)
            s_reuse = scale_of()
            print(f"      再次点定位 = {s_reuse*100:.1f}%（手动改过的值 {s_manual*100:.1f}%）")
            check(
                "手动改过的值被保存下来，再点定位沿用",
                s_reuse is not None and abs(s_reuse - s_manual) < 0.03,
                f"{s_reuse*100:.1f}% vs {s_manual*100:.1f}%",
            )

            check("全程无 JS 报错", not errors, "; ".join(errors[:3]))
            b.close()
    finally:
        try:
            restore_page(page_key, before, archive_key=ARCHIVE)
            print(f"\n页面已恢复: {page_key}")
        except Exception as exc:  # noqa: BLE001
            print("!! 恢复页面失败:", exc)

    fails = [n for n, c, _ in ok if not c]
    print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
    if fails:
        print("失败项：")
        for f in fails:
            print("  -", f)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
