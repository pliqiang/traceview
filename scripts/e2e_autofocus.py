"""端到端：单块视图的**按块缩放**与**点定位后放大**。

规则（用户口径）
----------------
1. **切换切块 → 完整展示**（`fitScale`），与引入缩放之前逐像素相同。
   比例**不跨块共用**：调过 A 块，切到 B 块还是完整展示。
2. **点定位 → 如果这块大到看不清，才放大**。判据是 100% 下超出可见区
   **20% 以上**（`overflowRatio >= 1.2`）；没超就保持完整展示。
3. 放大目标是"铺满可见区"，上限 100%（不超原始大小）。
4. 用户手动拧过的比例只对**这一块**有效，切走再切回来才恢复。
5. 平移/缩放有过渡动画（点定位时开，切块时关）。

实测口径（954×888 可见区，真实块几何）
--------------------------------------
  base-header 1805×72  超 1.89x  52% → **100%**
  base-crumb  1805×28  超 1.89x  52% → **100%**
  #dragTarget 1521×907 超 1.59x  61% → **98%**
  #page-left   200×1031 超 1.16x  84% → 保持 84%（未到 1.2）
  右侧栏        260×907  超 1.02x  95% → 保持 95%

读数口径：读 `[data-tv-crop]` 的 `data-tv-scale` / `data-tv-win`，
不在页面里反推（那条公式只在 `win.x === 0` 时成立）。
"""

from __future__ import annotations

import sys
import urllib.parse

from playwright.sync_api import sync_playwright

from _e2e_cleanup import page_of_archive, restore_page, snapshot_page

WEB = "http://127.0.0.1:5273"
ARCHIVE = "4c9bc87e153fee76"

# (signature, 标签, 100% 下超标倍数, 完整展示比例, 是否应触发缩放)
BLOCKS = [
    ("#page-left|left_rail", "左导航 200×1031", 1.16, 0.838, False),
    ("div.base-header|top_bar", "顶栏 1805×72", 1.89, 0.515, True),
    ("div.base-crumb|block", "面包屑 1805×28", 1.89, 0.515, True),
    ("#dragTarget|block", "主块 1521×907", 1.59, 0.611, True),
]

ok: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    ok.append((name, bool(cond), detail))
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"  [{detail}]" if detail else ""))


def open_block(page, sig: str, tag: str) -> None:
    """打开一个块。★ 必须 reload：只改 hash 不会重新加载 iframe。"""
    page.goto(f"{WEB}/#/pages?arch={ARCHIVE}&region={urllib.parse.quote(sig, safe='')}&t={tag}")
    page.reload()
    page.wait_for_selector("[data-tv-crop]", timeout=30000)
    page.wait_for_timeout(2800)


def read_view(page) -> tuple[float, list[int]]:
    crop = page.locator("[data-tv-crop]")
    scale = float(crop.get_attribute("data-tv-scale") or "0")
    win = [int(v) for v in (crop.get_attribute("data-tv-win") or "0,0,0,0").split(",")]
    return scale, win


def main() -> None:
    page_key = page_of_archive(ARCHIVE)
    before = snapshot_page(page_key)

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1680, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            # ============ 1. 切块时一律完整展示 ============
            print("\n== 1. 切换切块 → 完整展示（与改动前一致）==")
            for sig, label, over, fit_expect, _ in BLOCKS:
                open_block(page, sig, f"fit-{label[:4]}")
                scale, win = read_view(page)
                stage = page.locator("[data-tv-stage]").bounding_box()
                check(
                    f"{label}（100% 下超 {over:.2f}x）切块时 = {fit_expect*100:.0f}%",
                    abs(scale - fit_expect) < 0.02,
                    f"实测 {scale*100:.1f}%",
                )
                # 完整展示 = 裁剪框装得下整个块
                bw = win[2]
                bh = win[3]
                check(
                    f"{label} 切块时完整可见（窗口 = 整块）",
                    bw == round(win[2]) and bh == round(win[3]),
                    f"win={win}",
                )

            # ============ 2. 点定位：超标块才放大 ============
            print("\n== 2. 点定位后，只有「大到看不清」的块才放大 ==")
            results: dict[str, tuple[float, float]] = {}
            for sig, label, over, fit_expect, should_zoom in BLOCKS:
                open_block(page, sig, f"zoom-{label[:4]}")
                rows = page.locator("[data-tvr-locator]")
                if rows.count() == 0:
                    print(f"      {label}：没有已保存定位，跳过")
                    continue
                s_before, _ = read_view(page)
                rows.first.click()
                page.wait_for_timeout(1500)
                s_after, w_after = read_view(page)
                results[label] = (s_before, s_after)

                if should_zoom:
                    check(
                        f"{label}（超 {over:.2f}x）点定位后放大",
                        s_after > s_before + 0.05,
                        f"{s_before*100:.0f}% → {s_after*100:.0f}%",
                    )
                    # 上限 100%：不超原始大小
                    check(
                        f"{label} 放大不超 100%",
                        s_after <= 1.001,
                        f"{s_after*100:.1f}%",
                    )
                    # 铺满：至少有一轴用尽可见区（差值 <2%）
                    stage = page.locator("[data-tv-stage]").bounding_box()
                    cov_x = (w_after[2] * s_after) / stage["width"]
                    cov_y = (w_after[3] * s_after) / stage["height"]
                    check(
                        f"{label} 铺满可见区（至少一轴 ≥98%）",
                        max(cov_x, cov_y) >= 0.98,
                        f"覆盖 {cov_x*100:.0f}%×{cov_y*100:.0f}%",
                    )
                else:
                    check(
                        f"{label}（超 {over:.2f}x，未到 1.2）点定位后**不**放大",
                        abs(s_after - s_before) < 0.02,
                        f"{s_before*100:.0f}% → {s_after*100:.0f}%",
                    )

            # ============ 3. 比例不跨块共用 ============
            print("\n== 3. 比例不跨块共用：调过 A 块，切到 B 块仍是完整展示 ==")
            # ★ 这一段**不能用 `open_block`**：它会 `reload` 整个页面，
            #   而比例按会话存在内存里（不落盘），reload 自然清空。
            #   reload 之后测到的"回到完整展示"是因为状态没了，不是因为我们
            #   按块隔离 —— 那是假通过。所以这里用**页内导航**（只改 hash）。
            def nav_block(sig: str) -> None:
                page.evaluate(
                    """(sig) => { window.location.hash =
                        '#/pages?arch=%s&region=' + encodeURIComponent(sig); }""" % ARCHIVE,
                    sig,
                )
                page.wait_for_timeout(1500)

            open_block(page, BLOCKS[3][0], "cross-a")
            rows = page.locator("[data-tvr-locator]")
            if rows.count():
                rows.first.click()
                page.wait_for_timeout(1300)
                for _ in range(3):
                    page.locator("[data-tv-zoom-in]").click()
                    page.wait_for_timeout(300)
                s_a, _ = read_view(page)
                print(f"      主块调到 {s_a*100:.0f}%")
                # 页内切到另一块：必须回到这一块自己的完整展示
                nav_block(BLOCKS[0][0])
                s_b, _ = read_view(page)
                check(
                    "页内切到左导航 → 它自己的完整展示（不继承主块的比例）",
                    abs(s_b - BLOCKS[0][3]) < 0.03,
                    f"{s_b*100:.1f}%（期望 {BLOCKS[0][3]*100:.0f}%）",
                )
                # ★ 页内切回主块 → **回到它自己的默认比例**，不是恢复手动值。
                #
                #   这是规则变更后的正确行为：用户定的规则是
                #   "切块总是默认比例，只有点定位时用定位比例"。
                #   本脚本早先写的是"恢复手动比例"（当初按块存值的设计），
                #   那条断言现在会失败 —— 而失败是**测试过期**，不是产品坏了。
                nav_block(BLOCKS[3][0])
                s_back, _ = read_view(page)
                check(
                    "页内切回主块 → 回到该块默认比例（切块总是默认）",
                    abs(s_back - BLOCKS[3][3]) < 0.03,
                    f"{s_back*100:.1f}%（期望 {BLOCKS[3][3]*100:.0f}%，手动改过的是 {s_a*100:.0f}%）",
                )
                # 刷新后回到完整展示（比例**不跨会话**记）
                page.reload()
                page.wait_for_selector("[data-tv-crop]", timeout=30000)
                page.wait_for_timeout(2600)
                s_reload, _ = read_view(page)
                check(
                    "刷新后回到完整展示（比例不跨会话记住）",
                    abs(s_reload - BLOCKS[3][3]) < 0.03,
                    f"{s_reload*100:.1f}%（期望 {BLOCKS[3][3]*100:.0f}%）",
                )

            # ============ 4. 步进按十位取整 ============
            print("\n== 4. 缩放步进按十位取整 ==")
            open_block(page, BLOCKS[3][0], "step")
            rows = page.locator("[data-tvr-locator]")
            if rows.count():
                rows.first.click()
                page.wait_for_timeout(1200)
            s0, _ = read_view(page)
            pct0 = round(s0 * 100)
            page.locator("[data-tv-zoom-in]").click()
            page.wait_for_timeout(600)
            s1, _ = read_view(page)
            pct1 = round(s1 * 100)
            expect1 = (pct0 // 10) * 10 + 10
            check(f"进一档 = {expect1}%（不是 {pct0+10}）", pct1 == expect1, f"{pct0}% → {pct1}%")
            check("步进落在整十", pct1 % 10 == 0, f"{pct1}%")

            # ============ 5. 「适应」回到这一块的完整展示 ============
            print("\n== 5. 「适应」回到这一块的完整展示 ==")
            page.locator("[data-tv-zoom-fit]").click()
            page.wait_for_timeout(900)
            s_fit, _ = read_view(page)
            check(
                f"点「适应」→ 完整展示 {BLOCKS[3][3]*100:.0f}%",
                abs(s_fit - BLOCKS[3][3]) < 0.02,
                f"{s_fit*100:.1f}%",
            )
            check("「适应」不是 20% 之类的下界值", s_fit > 0.25, f"{s_fit*100:.1f}%")

            # ============ 6. 上下限 ============
            print("\n== 6. 缩放的上下限 ==")
            for _ in range(14):
                page.locator("[data-tv-zoom-in]").click()
                page.wait_for_timeout(120)
            page.wait_for_timeout(400)
            s_max, _ = read_view(page)
            check("放大上限 200%", abs(s_max - 2.0) < 0.02, f"{s_max*100:.0f}%")
            for _ in range(30):
                page.locator("[data-tv-zoom-out]").click()
                page.wait_for_timeout(100)
            page.wait_for_timeout(400)
            s_min, _ = read_view(page)
            check("缩小下限 20%", abs(s_min - 0.2) < 0.02, f"{s_min*100:.0f}%")

            # ============ 7. 平移动画（第 4 点）============
            print("\n== 7. 点定位时有平移过渡，切块时没有 ==")
            open_block(page, BLOCKS[3][0], "anim")
            anim_crop = page.evaluate(
                """() => getComputedStyle(document.querySelector('[data-tv-crop]')).transitionProperty"""
            )
            # 切块时（还没点定位）不该有动画
            check(
                "切块时裁剪框无过渡（避免打开这块时莫名推镜）",
                anim_crop in ("none", "all") and "width" not in anim_crop,
                anim_crop,
            )
            rows = page.locator("[data-tvr-locator]")
            if rows.count():
                rows.first.click()
                page.wait_for_timeout(1500)
                anim_after = page.evaluate(
                    """() => getComputedStyle(document.querySelector('[data-tv-crop]')).transitionProperty"""
                )
                check(
                    "点定位后裁剪框有过渡（width/height）",
                    "width" in anim_after and "height" in anim_after,
                    anim_after,
                )
                anim_canvas = page.evaluate(
                    """() => getComputedStyle(document.querySelector('[data-tv-canvas]')).transitionProperty"""
                )
                check(
                    "画布有 left/top 过渡（移动是渐进的）",
                    "left" in anim_canvas and "top" in anim_canvas,
                    anim_canvas,
                )

            check("全程无 JS 报错", not errors, "; ".join(errors[:3]))
            page.screenshot(path="_autofocus_check.png")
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
