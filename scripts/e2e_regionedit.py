"""回归：① 收起竖条上的图钉  ② 切块列表下方的就地编辑表单。

★ 隔离规则：只用临时归档；`finally` 里删掉它；本文件**不出现任何真实归档 key**。
★ 这两条都是"加了控件但没人能用"的高风险形态：
  · 图钉嵌在 button 里会被浏览器丢掉 → 必须验它真的能点、真的还原成 300px；
  · 表单在列表 footer 里，容易被列表一起滚走 → 必须验列表滚动后表单还在原地。
"""
import json
import sys
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright
from _e2e_cleanup import page_of_archive, restore_page, snapshot_page  # noqa: E402

API = "http://127.0.0.1:9411/api"
WEB = "http://127.0.0.1:5273"
SIG_L = "#page-left|left_rail"
SIG_R = "#page-right|right_rail"

ok = []


def check(name, cond, extra=""):
    ok.append((name, bool(cond), extra))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


def call(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(API + p, data=d, method=m,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as x:
        raw = x.read()
        return json.loads(raw) if raw else None


key = call("POST", "/traces/7/archives",
           {"frame_id": "frame@main", "seq": 10, "phase": "before"})["archive_key"]
print("临时归档:", key)

# ★ 块与标注是 URL 级的：删归档不会带走它们，必须记下跑之前的页面快照再恢复
page_key = page_of_archive(key)
before = snapshot_page(page_key)

# ★ 先清空这一页的历史块再建本轮的：`PUT /regions` 是**整体替换**，
#   但只替换这次传进来的 id 集合 —— 上一轮遗留的块会被保留下来，
#   于是同页面出现两个同签名块，前端按签名查找就会指错
#   （实测表现："块在、没有框、采集只出 1 条"）。连跑两轮必炸。
try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031},
        "source": "manual",
        "regions": [],
    })
except Exception as exc:  # noqa: BLE001
    print("!! 清空历史块失败（继续）:", exc)

# ★ 恢复几何必须落在**真身归档**上（同 e2e_panels）：临时归档马上被 DELETE，
#   写进去的框会跟着级联清掉。
real_archive = next(
    (k for r in (before.get("regions") or []) for k in (r.get("boxes") or {})), ""
)

try:
    # ★ 块数必须是**真实量级**（5 块，不是 16 块）：块一多列表就撑满整列，
    #   "表单紧接末尾"和"表单钉在列底部"看起来一样，断言就成了安慰剂。
    #   真实归档就是 5 块左右，那才是要防的场景。
    MANY = [
        {"id": f"r-t-{i}", "name": f"测试块{i}", "kind": "block",
         "signature": f"#cell-{i}|block", "sel": f"#cell-{i}",
         "box": {"x": 0, "y": 0, "w": 200, "h": 200}}
        for i in range(3)
    ]
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031}, "source": "manual",
        "regions": [
            {"id": "r-t-left", "name": "左侧导航", "kind": "left_rail",
             "signature": SIG_L, "sel": "#page-left",
             "box": {"x": 0, "y": 0, "w": 200, "h": 1031}},
            {"id": "r-t-right", "name": "右侧栏", "kind": "right_rail",
             "signature": SIG_R, "sel": "#page-right",
             "box": {"x": 1600, "y": 0, "w": 448, "h": 1031}},
        ] + MANY,
    })
    URL = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG_L, safe='')}"

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")
        page.goto(URL)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1500)

        # ============ ① 收起竖条上的图钉 ============
        page.locator("button[title='收起成竖条（把宽度让给画布）']").click()
        page.wait_for_timeout(500)
        check("目录已收起成竖条", page.locator('[data-tv-pane-rail="1"]').count() == 1)
        check("常驻栏已消失", page.locator('[data-tv-treepane="1"]').count() == 0)

        pin = page.locator('[data-tv-pane-pin="1"]')
        check("竖条上有图钉", pin.count() == 1)
        pb = pin.bounding_box()
        check("图钉有实际尺寸（没被 button 吞掉）",
              pb is not None and pb["width"] > 8 and pb["height"] > 8,
              f"{pb['width']:.0f}x{pb['height']:.0f}" if pb else "null")

        # ★ 位置断言：图钉必须紧跟在竖排标题下方，不能在竖条底部。
        #   只查"存在且有尺寸"是不够的 —— 钉到底部照样满足，而那时它离标题
        #   900px 远，实际等于没有。这里用"离竖条顶部的距离"来卡。
        rail_y = page.locator('[data-tv-pane-rail="1"]').bounding_box()["y"]
        check("图钉在竖排标题下方（不是竖条底部）", pb["y"] - rail_y < 160,
              f"离竖条顶部 {pb['y'] - rail_y:.0f}px")

        stage_collapsed = page.locator("[data-tv-stage]").bounding_box()["width"]
        pin.click()
        page.wait_for_timeout(600)
        check("点图钉后常驻栏回来了", page.locator('[data-tv-treepane="1"]').count() == 1)
        check("竖条已消失", page.locator('[data-tv-pane-rail="1"]').count() == 0)
        check("画布变窄（栏确实占了宽）",
              page.locator("[data-tv-stage]").bounding_box()["width"]
              < stage_collapsed - 200,
              f"{stage_collapsed:.0f} → {page.locator('[data-tv-stage]').bounding_box()['width']:.0f}")

        # 图钉不该顺手把浮层也打开
        check("点图钉没有留下浮层", page.locator('[data-tv-flyout="1"]').count() == 0)

        # 再次收起 → 点竖条主体 → 浮层正常打开（图钉和主体是两个独立按钮）
        page.locator("button[title='收起成竖条（把宽度让给画布）']").click()
        page.wait_for_timeout(400)
        page.locator('[data-tv-pane-rail-open="1"]').click()
        page.wait_for_timeout(400)
        check("点竖条主体打开浮层", page.locator('[data-tv-flyout="1"]').count() == 1)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        page.locator('[data-tv-pane-pin="1"]').click()
        page.wait_for_timeout(500)
        check("从浮层状态点图钉也能还原",
              page.locator('[data-tv-treepane="1"]').count() == 1
              and page.locator('[data-tv-flyout="1"]').count() == 0)

        # ============ ② 切块列表下方的编辑表单 ============
        check("列表下方默认无表单", page.locator('[data-tv-panel-foot="1"]').count() == 0)
        check("每行都有铅笔", page.locator("[data-tvr-regionedit]").count() == 5,
              f"{page.locator('[data-tvr-regionedit]').count()} 个")

        # 点当前这一行的铅笔 → 表单出现在**面板底部**
        page.locator("[data-tvr-regionedit='r-t-left']").click()
        page.wait_for_timeout(400)
        check("出现表单", page.locator('[data-tvr-popover-mode="inline"]').count() == 1)
        check("表单在列表面板内",
              page.locator('[data-tv-panel-foot="1"] [data-tvr-popover="1"]').count() == 1)

        foot = page.locator('[data-tv-panel-foot="1"]').bounding_box()
        # ★ 契约变更：表单从"紧接最后一行"改成"钉在面板底部"。
        #
        #   原来的断言是"紧贴列表末尾、间隔 <40px"，理由是"表单属于列表，挨着
        #   要改的那一行"。实际用起来更糟：块少时它浮在半空、块多时它在列表
        #   250px 处而人眼睛停在点击位置，都像"点铅笔什么也没出现"。
        #   现在钉底：出现位置恒定，而且编辑时列表还能滚（可以对照别的块）。
        #
        #   所以这里守 **两条新的**：
        #   · 表单底边贴着面板底边（不是贴最后一行）；
        #   · 它不在滚动区里（滚动列表不会把它滚走）。
        panel_box = page.evaluate(
            """() => {
               const f = document.querySelector('[data-tv-panel-foot="1"]');
               if (!f) return null;
               let node = f.parentElement;
               while (node && !node.querySelector('[data-tv-panel-head]')) node = node.parentElement;
               if (!node) return null;
               const r = node.getBoundingClientRect();
               return { y: r.y, height: r.height };
            }"""
        )
        if foot and panel_box:
            bottom_gap = (panel_box["y"] + panel_box["height"]) - (foot["y"] + foot["height"])
            check("表单钉在面板底部（离底 <60px）", abs(bottom_gap) < 60,
                  f"离底 {bottom_gap:.0f}px")

        check("表单不抢焦点（不把列表滚走）",
              page.evaluate("() => document.activeElement.tagName") != "INPUT",
              page.evaluate("() => document.activeElement.tagName"))

        # 表单是 inline，不能有绝对定位
        pos = page.evaluate(
            """() => getComputedStyle(document.querySelector('[data-tvr-popover-mode="inline"]')).position""")
        check("inline 表单不是 absolute", pos != "absolute", pos)
        check("inline 表单没有拖动把手", page.locator("[data-tvr-drag='1']").count() == 0,
              f"{page.locator('[data-tvr-drag=\"1\"]').count()} 个把手")

        # 预填了已有的值
        name_val = page.locator('[data-tvr-popover="1"] input').first.input_value()
        check("名称预填当前值", name_val == "左侧导航", name_val)

        # 正在编辑的行被标出来
        editing = page.locator("[data-tvr-regionrow-editing='1']").count()
        check("编辑中的行被标出", editing == 1, f"{editing} 行")

        # ★ 契约变更（同上）：表单现在**不在**滚动区里 —— 滚动列表不能把它滚走。
        #   反过来验一条：滚到底之后它的屏幕位置不变。
        foot_y_before = page.locator('[data-tv-panel-foot="1"]').bounding_box()["y"]
        page.evaluate("""() => {
            const b = document.querySelector('[data-tv-panel-body]');
            if (b) b.scrollTop = b.scrollHeight;
        }""")
        page.wait_for_timeout(300)
        foot_y_after = page.locator('[data-tv-panel-foot="1"]').bounding_box()["y"]
        check("滚完列表后表单不动（钉底而非跟随）", abs(foot_y_after - foot_y_before) < 2,
              f"{foot_y_before:.0f} → {foot_y_after:.0f}")

        # 改名并保存
        page.locator('[data-tvr-popover="1"] input').first.fill("改过的名字")
        page.locator('[data-tvr-popover="1"] button:has-text("保存")').first.click()
        page.wait_for_timeout(1500)
        check("保存后表单收起", page.locator('[data-tvr-panel-foot="1"]').count() == 0)
        saved_names = [r.inner_text() for r in page.locator("[data-tvr-regionrow]").all()]
        check("列表里显示新名字", any("改过的名字" in s for s in saved_names),
              str(saved_names[:3]))

        # 真的落盘了（重新读接口，不信前端）
        got = call("GET", f"/pages/{page_key}/regions")
        names = [r["name"] for r in got["regions"]]
        check("改名已落盘", "改过的名字" in names, str(names[:3]))

        # 改类型 → 签名跟着变，且不会掉出单块视图
        page.locator("[data-tvr-regionedit='r-t-left']").click()
        page.wait_for_timeout(400)
        page.locator('[data-tvr-popover="1"] select').first.select_option("top_bar")
        page.locator('[data-tvr-popover="1"] button:has-text("保存")').first.click()
        page.wait_for_timeout(1800)
        check("改类型后仍在单块视图", page.locator('[data-tv-stage]').count() == 1
              and "region=" in page.url)
        check("没有掉出单块（无『没有该切块』提示）",
              page.locator("text=这一页没有该切块").count() == 0)
        got2 = call("GET", f"/pages/{page_key}/regions")
        hit = [r for r in got2["regions"] if r["id"] == "r-t-left"]
        check("类型已落盘", hit and hit[0]["kind"] == "top_bar",
              hit[0]["kind"] if hit else "missing")
        check("签名随类型变", hit and hit[0]["signature"] == "#page-left|top_bar",
              hit[0]["signature"] if hit else "missing")

        # 取消不落盘
        page.locator("[data-tvr-regionedit='r-t-right']").click()
        page.wait_for_timeout(400)
        page.locator('[data-tvr-popover="1"] input').first.fill("不该保存的名字")
        page.locator('[data-tvr-popover="1"] button:has-text("取消")').first.click()
        page.wait_for_timeout(600)
        check("取消后表单消失", page.locator('[data-tvr-popover="1"]').count() == 0)
        got3 = call("GET", f"/pages/{page_key}/regions")
        check("取消没有落盘",
              "不该保存的名字" not in [r["name"] for r in got3["regions"]])

        # 删除也走同一张表单
        n_before = len(got3["regions"])
        page.locator("[data-tvr-regionedit='r-t-right']").click()
        page.wait_for_timeout(400)
        page.locator('[data-tvr-popover="1"] button:has-text("删除")').first.click()
        page.wait_for_timeout(1500)
        got4 = call("GET", f"/pages/{page_key}/regions")
        check("删除生效", len(got4["regions"]) == n_before - 1,
              f"{n_before} → {len(got4['regions'])}")

        check("全程无 JS 报错", not errors, "; ".join(errors[:3]))
        b.close()
finally:
    # ★ 顺序不能反：**先删临时归档，再恢复页面级块/标注**。
    #   ``delete_archive`` 会级联清掉该快照在所有块里的几何，并把
    #   ``observed_in`` 指向它的标注标成几何未知 —— 先恢复就等于
    #   刚写回去的东西马上被抹一遍（实测每跑一次多 10 条 orphan 标注）。
    try:
        call("DELETE", f"/archives/{key}")
        print("临时归档已删除:", key)
    except Exception as exc:
        print("!! 删除失败:", exc)
    try:
        restore_page(page_key, before, archive_key=real_archive or key)
        print("页面级块与标注已恢复:", page_key)
    except Exception as exc:
        print("!! 恢复页面失败:", exc)

fails = [n for n, c, _ in ok if not c]
print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
sys.exit(1 if fails else 0)
