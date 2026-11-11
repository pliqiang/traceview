"""端到端：两个「界面数字/状态与事实不符」的修复。

问题 1：定位面板标题计数漏算未保存行
------------------------------------
上一版 `count={locators.length}`，只数已保存的。在一个没有已保存定位的块上
点「采集」，标题显示「定位 0」，而下面明明列着 7 条「新」行 —— 那个 0 是
**看得见的谎**，用户的第一反应是"采集坏了 / 是不是有一批异常数据"。

问题 2：退出对比后整页视图没回到默认比例
----------------------------------------
两个独立原因叠在一起：
  a) `wholeZoom` 是普通 state，进出对比只改路由，没人复位它；
  b) 更隐蔽的一个：`ArchiveCanvas` 在对比态**整块不渲染**，退出对比时
     `stageRef.current` 指向**全新 DOM 节点**，而旧的 `ResizeObserver`
     观察的是已卸载的那个。`stage` 停在旧值（对比态尺寸），
     拿它算出的适配比例当然不对 —— 表现为"比例没恢复"，
     实际是"尺寸没重新量"。0.5 恰好是 `stage` 为 0×0 时的兜底值。

顺带验：整页视图现在有比例显示 + 缩放 + 「适应」（之前只有一个数字在文字里，
看得见却操作不了）。
"""

from __future__ import annotations

import re
import sys
import urllib.parse

from playwright.sync_api import sync_playwright

from _e2e_cleanup import page_of_archive, restore_page, snapshot_page

WEB = "http://127.0.0.1:5273"
ARCHIVE = "4c9bc87e153fee76"
SIBLING = "c692a9f2dceb041e"

# 这一块在基线快照里没有已保存定位 —— 采集一定出东西，计数从 0 变成 N 最明显
SIG = "div.base-header|top_bar"

ok: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    ok.append((name, bool(cond), detail))
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"  [{detail}]" if detail else ""))


def locator_panel_count(page) -> int | None:
    """定位面板标题上的数字。按标题文字找，不按下标猜。"""
    heads = page.evaluate(
        """() => [...document.querySelectorAll('[data-tv-panel-head]')]
            .map(p => p.innerText.replace(/\\n/g, ' ').trim())"""
    )
    for h in heads:
        if h.startswith("定位"):
            m = re.match(r"定位\s*(\d+)", h)
            if m:
                return int(m.group(1))
    return None


def whole_scale(page) -> float | None:
    """整页画布的实际比例。只取 `[data-tv-stage]` 里那个，避开对比态的两份拷贝。"""
    v = page.evaluate(
        """() => { const e = document.querySelector('[data-tv-stage] [data-tv-crop]');
            return e ? Number(e.getAttribute('data-tv-scale')) : null }"""
    )
    return None if v is None else float(v)


def main() -> None:
    page_key = page_of_archive(ARCHIVE)
    before = snapshot_page(page_key)

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1143, "height": 700})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            # ============ 1. 定位面板计数含未保存行 ============
            print("\n== 1. 定位面板计数含未保存行（不再显示'定位 0'却列着 7 行）==")
            page.goto(
                f"{WEB}/#/pages?arch={ARCHIVE}&region={urllib.parse.quote(SIG, safe='')}&t=cnt"
            )
            page.reload()
            page.wait_for_selector("[data-tv-crop]", timeout=30000)
            page.wait_for_timeout(2800)

            c0 = locator_panel_count(page)
            r0 = page.locator("[data-tv-staged]").count()
            check("采集前：计数 == 行数", c0 == r0, f"计数={c0} 行={r0}")

            page.locator('button:has-text("采集")').first.click()
            page.wait_for_timeout(2300)
            c1 = locator_panel_count(page)
            r1 = page.locator("[data-tv-staged]").count()
            print(f"      采集后：计数={c1} 行={r1}")
            check("采集后：计数 > 0（不再显示 0）", (c1 or 0) > 0, f"计数={c1}")
            check(
                "采集后：计数 == 未保存行数（数字与列表一致）",
                c1 == r1,
                f"计数={c1} 行={r1}",
            )

            # 切块后必须回落（这也是用户说的"切换就清理不保留"）
            page.evaluate(
                """() => { window.location.hash =
                    '#/pages?arch=%s&region=' + encodeURIComponent('div.base-crumb|block'); }"""
                % ARCHIVE
            )
            page.wait_for_timeout(2300)
            c2 = locator_panel_count(page)
            r2 = page.locator("[data-tv-staged]").count()
            check(
                "切块后：未保存行被清理，计数跟着回 0",
                r2 == 0 and (c2 or 0) == 0,
                f"计数={c2} 行={r2}",
            )
            badges = page.frame_locator("iframe").locator("[data-tv-locnum]").count()
            check("切块后：画布上的草稿编号也清了", badges == 0, f"{badges} 个编号")

            # ============ 2. 整页视图有比例显示 + 缩放 + 适应 ============
            print("\n== 2. 整页视图：比例显示 / 缩放 / 适应 ==")
            page.goto(f"{WEB}/#/pages?arch={ARCHIVE}&t=whole")
            page.reload()
            page.wait_for_selector("[data-tv-stage]", timeout=30000)
            page.wait_for_timeout(2800)

            val = page.locator("[data-tv-zoom-value='whole']")
            check("整页视图有比例显示", val.count() == 1, f"{val.count()} 个")
            base = whole_scale(page)
            shown0 = int((val.first.inner_text() or "0").strip().rstrip("%") or "0")
            check(
                "比例显示与实际比例一致",
                abs(shown0 - round(base * 100)) <= 1,
                f"显示 {shown0}% 实际 {base*100:.1f}%",
            )

            page.locator("[data-tv-zoom-in='whole']").click()
            page.wait_for_timeout(700)
            s_in = whole_scale(page)
            shown1 = int((val.first.inner_text() or "0").strip().rstrip("%") or "0")
            check("点放大后比例变大", s_in > base + 0.01, f"{base*100:.0f}% → {s_in*100:.0f}%")
            check("放大后显示同步", abs(shown1 - round(s_in * 100)) <= 1, f"显示 {shown1}%")

            page.locator("[data-tv-zoom-fit='whole']").click()
            page.wait_for_timeout(800)
            s_fit = whole_scale(page)
            check(
                "点「适应」回到默认比例",
                abs(s_fit - base) < 0.01,
                f"{s_in*100:.0f}% → {s_fit*100:.0f}%（默认 {base*100:.0f}%）",
            )
            check(
                "「适应」不是 20% 之类的下界值",
                s_fit > 0.25,
                f"{s_fit*100:.1f}%",
            )
            check(
                "「适应」按钮标记为已激活",
                page.locator("[data-tv-zoom-fit='whole']").get_attribute(
                    "data-tv-zoom-fitted"
                )
                == "1",
            )

            # ============ 3. 退出对比后回到默认比例 ============
            print("\n== 3. 退出对比后整页比例回到默认 ==")
            base = whole_scale(page)
            # 先调到一个明显不同的比例
            for _ in range(3):
                page.locator("[data-tv-zoom-in='whole']").click()
                page.wait_for_timeout(280)
            s_before = whole_scale(page)
            check("已调到不同比例", abs(s_before - base) > 0.02, f"{base*100:.0f}% → {s_before*100:.0f}%")

            # 进对比
            page.evaluate(
                """() => { window.location.hash = '#/pages?arch=%s&cmp=%s'; }"""
                % (ARCHIVE, SIBLING)
            )
            page.wait_for_timeout(2800)
            check("确实进了对比态", page.locator("[data-tv-compare-toggle='1']").count() == 1)

            # 退出对比（走界面按钮，更接近真实操作）
            page.locator("[data-tv-compare-toggle='1']").click()
            page.wait_for_timeout(3500)
            check("确实退出了对比态", page.locator("[data-tv-compare-toggle='0']").count() == 1)

            s_after = whole_scale(page)
            print(f"      默认={base*100:.1f}%  对比前={s_before*100:.1f}%  退出后={s_after*100:.1f}%")
            check(
                "退出对比后比例回到默认",
                s_after is not None and abs(s_after - base) < 0.02,
                f"{s_after*100:.1f}% vs 默认 {base*100:.1f}%" if s_after else "读不到",
            )
            # ★ 专门防"0.5 兜底值"这个坑：0.5 是 stage 为 0×0 时的兜底，
            #   如果只宽松地断言"不是对比时的值"，它会假通过。
            check(
                "不是 stage 未测量的兜底值 0.5",
                s_after is not None and abs(s_after - 0.5) > 0.001 or abs(base - 0.5) < 0.001,
                f"{s_after*100:.1f}%（兜底值 50%）" if s_after else "读不到",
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
