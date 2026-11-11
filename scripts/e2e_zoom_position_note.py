"""端到端：缩放控件位置 + 描框回执的配色与措辞。

两个都是"界面在说谎"的问题，不是数据问题。

1. 缩放控件位置
---------------
整页视图的比例控件原先埋在**底部状态栏**里。状态栏的职责是"这一屏是什么"
（源 trace、资源数、渲染器版本），把可点的控件混进去，人得先找到才敢点。
用户的原话是"这个比例和按钮也放在上面吧"。现在两处（整页 / 单块）都放到
顶部工具栏，因此断言"控件在可视区上半部分"。

2. 描框回执的配色
-----------------
在**还没有任何已保存定位**的块上点开「描框」，回执是「已描框 0 条」，
而它挂了一条 `warning` 黄色警告条 + 三角图标 —— 用户看到的第一反应是
"是不是有一批异常数据"。实际那是**正常结果**：这块还没采集过，0 就是对的。

现在按内容分语气：
  · 有 missing（找不到元素 / 命中多个）→ `warn` 黄
  · 其他（含 0 条）→ `info` 灰，并且把"为什么是 0"写出来
"""

from __future__ import annotations

import sys
import urllib.parse

from playwright.sync_api import sync_playwright

from _e2e_cleanup import page_of_archive, restore_page, snapshot_page

WEB = "http://127.0.0.1:5273"
ARCHIVE = "4c9bc87e153fee76"

EMPTY_SIG = "div.base-header|top_bar"  # 无已保存定位
FULL_SIG = "#page-left|left_rail"  # 29 条已保存定位

ok: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    ok.append((name, bool(cond), detail))
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"  [{detail}]" if detail else ""))


def zoom_pos(page) -> dict | None:
    """缩放控件的位置信息。按 `data-tv-zoom-prefix` 找，不靠坐标猜。"""
    return page.evaluate(
        """() => {
        const c = document.querySelector('[data-tv-zoom-prefix]');
        if (!c) return null;
        const r = c.getBoundingClientRect();
        return {
            prefix: c.getAttribute('data-tv-zoom-prefix'),
            top: Math.round(r.top),
            winH: window.innerHeight,
            inTopHalf: r.top < window.innerHeight / 2,
            value: c.querySelector('[data-tv-zoom-value]').textContent.trim(),
            hasFit: !!c.querySelector('[data-tv-zoom-fit]'),
        };
    }"""
    )


def note_of(page) -> tuple[str | None, str | None]:
    n = page.locator("[data-tv-outline-note]")
    if not n.count():
        return None, None
    return n.first.inner_text(), n.first.get_attribute("data-tv-outline-note-tone")


def main() -> None:
    page_key = page_of_archive(ARCHIVE)
    before = snapshot_page(page_key)

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1143, "height": 700})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            # ============ 1. 整页视图：缩放控件在顶部工具栏 ============
            print("\n== 1. 整页视图缩放控件在顶部 ==")
            page.goto(f"{WEB}/#/pages?arch={ARCHIVE}&t=pos-whole")
            page.reload()
            page.wait_for_selector("[data-tv-stage]", timeout=30000)
            page.wait_for_timeout(2600)

            info = zoom_pos(page)
            check("整页视图有缩放控件", info is not None, str(info))
            if info:
                print(f"      位置 top={info['top']} 视口高={info['winH']} 值={info['value']}")
                check("整页控件在可视区上半部分（工具栏区）", info["inTopHalf"], f"top={info['top']}")
                check("prefix 是 whole", info["prefix"] == "whole", info["prefix"])
                check("带「适应」按钮", info["hasFit"], str(info["hasFit"]))
                check("显示的是百分比", info["value"].endswith("%"), info["value"])

            # ============ 2. 单块视图：缩放控件也在顶部 ============
            print("\n== 2. 单块视图缩放控件在顶部 ==")
            page.goto(
                f"{WEB}/#/pages?arch={ARCHIVE}&region={urllib.parse.quote(FULL_SIG, safe='')}&t=pos-block"
            )
            page.reload()
            page.wait_for_selector("[data-tv-crop]", timeout=30000)
            page.wait_for_timeout(2600)
            info2 = zoom_pos(page)
            check("单块视图有缩放控件", info2 is not None, str(info2))
            if info2:
                print(f"      位置 top={info2['top']} 视口高={info2['winH']} 值={info2['value']}")
                check("单块控件在上半部分", info2["inTopHalf"], f"top={info2['top']}")
                check("prefix 是 block", info2["prefix"] == "block", info2["prefix"])
                check("带「适应」按钮", info2["hasFit"], str(info2["hasFit"]))

            # ============ 3. 空块的描框回执：info 灰 + 说清为什么是 0 ============
            print("\n== 3. 没有已保存定位的块：回执是「信息」而非「警告」==")
            page.goto(
                f"{WEB}/#/pages?arch={ARCHIVE}&region={urllib.parse.quote(EMPTY_SIG, safe='')}&t=note-empty"
            )
            page.reload()
            page.wait_for_selector("[data-tv-crop]", timeout=30000)
            page.wait_for_timeout(2600)

            # 打开描框（状态可能被记住，按当前值决定点不点）
            if page.locator("[data-tv-outline-all='0']").count():
                page.locator("[data-tv-outline-all='0']").click()
                page.wait_for_timeout(1800)
            text, tone = note_of(page)
            print(f"      回执={text!r} tone={tone}")
            check("有回执（0 条也要说出来）", text is not None, f"{text!r}")
            check("语气是 info（不是警告黄）", tone == "info", f"tone={tone}")
            check(
                "说清了为什么是 0 条（不是只丢一个数字）",
                bool(text) and ("还没有已保存的定位" in text or "没有框可描" in text),
                f"{text!r}",
            )
            check("文案里没有「异常」这类误导词", bool(text) and "异常" not in text, f"{text!r}")

            # ============ 4. 有定位的块：正常回执也是 info ============
            print("\n== 4. 有已保存定位的块：正常回执同样是 info ==")
            page.goto(
                f"{WEB}/#/pages?arch={ARCHIVE}&region={urllib.parse.quote(FULL_SIG, safe='')}&t=note-full"
            )
            page.reload()
            page.wait_for_selector("[data-tv-crop]", timeout=30000)
            page.wait_for_timeout(2600)
            if page.locator("[data-tv-outline-all='0']").count():
                page.locator("[data-tv-outline-all='0']").click()
                page.wait_for_timeout(1800)
            text2, tone2 = note_of(page)
            print(f"      回执={text2!r} tone={tone2}")
            check("有定位的块回执存在", text2 is not None, f"{text2!r}")
            check(
                "回执说描上了几条",
                bool(text2) and "已描框" in text2,
                f"{text2!r}",
            )
            # 没有缺失时不该是警告色
            if text2 and "找不到" not in text2 and "命中多个" not in text2:
                check("无缺失 → info 灰", tone2 == "info", f"tone={tone2}")

            # ============ 5. 数据本身是干净的（回执不是数据问题）============
            print("\n== 5. 数据侧核对：没有 orphan / 无主定位 ==")
            # ★ 这里**必须用 `page_key`**，不是 `archive_key`。
            #   第一版把 archive_key 填进去，接口 404（"页面 xxx 不存在"），
            #   而脚本把 404 的结果当成 `{total:0, orphan:0, dangling:0, dup:0}`
            #   全部报了通过 —— 一个什么都没读到的"绿灯"。
            #   所以下面先断言"真的读到了数据"，再断言"数据是干净的"。
            audit = page.evaluate(
                """async (pk) => {
                const r = await fetch('/api/pages/' + pk + '/elements');
                const g = await fetch('/api/pages/' + pk + '/regions');
                if (!r.ok || !g.ok) {
                    return {error: r.status + '/' + g.status};
                }
                const d = await r.json();
                const regs = (await g.json()).regions || [];
                const ids = new Set(regs.map(x => x.id));
                const locs = d.locators || [];
                return {
                    total: locs.length,
                    regions: regs.length,
                    orphan: locs.filter(l => !l.region_id).length,
                    dangling: locs.filter(l => l.region_id && !ids.has(l.region_id)).length,
                    dup: (() => {
                        const seen = new Set(); let n = 0;
                        for (const l of locs) { if (seen.has(l.selector)) n++; else seen.add(l.selector); }
                        return n;
                    })(),
                };
            }""",
                page_key,
            )
            print(f"      {audit}")
            check("接口可读（不是 404）", "error" not in audit, str(audit.get("error")))
            # ★ 前置：真的读到了东西。没有这一条，下面三条断言在 404 时全部假通过。
            check(
                "真的读到了定位与块（不是空响应）",
                audit.get("total", 0) > 0 and audit.get("regions", 0) > 0,
                f"定位={audit.get('total')} 块={audit.get('regions')}",
            )
            check("没有失去容器的标注", audit.get("orphan") == 0, f"{audit.get('orphan')}")
            check("没有指向已删块的标注", audit.get("dangling") == 0, f"{audit.get('dangling')}")
            check("没有重复 selector", audit.get("dup") == 0, f"{audit.get('dup')}")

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
