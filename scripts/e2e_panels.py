"""回归：面板靠边固定/浮动双形态、拉高、输入框自动增高。

★ 隔离规则：只用临时归档；`finally` 里删掉它；本文件**不出现任何真实归档 key**。
★ 这批脚本上一轮被删空了，这里是重写而不是"重跑"。
"""
import json
import sys
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright
from _e2e_cleanup import page_of_archive, restore_page, snapshot_page  # noqa: E402


from _collect_helpers import collect_and_save  # noqa: E402
API = "http://127.0.0.1:9411/api"
WEB = "http://127.0.0.1:5273"
SIG = "#page-left|left_rail"

ok = []


def check(name, cond, extra=""):
    ok.append((name, bool(cond), extra))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


key = call("POST", "/traces/7/archives",
           {"frame_id": "frame@main", "seq": 8, "phase": "before"})["archive_key"]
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

# ★ 恢复几何必须落在**真身归档**上，不能落在临时归档：临时归档马上就被
#   DELETE，写进去的框会跟着级联清掉 —— 实测让真实页面的 5 块全部失去几何
#   （boxes 里只剩那个已删的 key）。`before` 里本来就有这些块
#   真实几何所属的归档，取第一个即可。
real_archive = next(
    (k for r in (before.get("regions") or []) for k in (r.get("boxes") or {})), ""
)

try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031},
        "source": "manual",
        "regions": [{
            "id": "r-t-left", "name": "左侧导航", "kind": "left_rail",
            "signature": SIG, "sel": "#page-left",
            "box": {"x": 0, "y": 0, "w": 200, "h": 1031},
        }],
    })
    URL = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}"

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

        check("默认是浮动面板", page.locator('[data-tv-float="1"]').count() == 1)
        pin = page.locator("[data-tv-pin]").first
        check("浮动面板上有图钉", pin.count() == 1 and pin.get_attribute("data-tv-pin") == "0")

        # ★ 采集不落盘：要填名字并保存才出现定位行
        collect_and_save(page, name="panels", limit=10)
        page.wait_for_timeout(2500)
        check("采集出定位", page.locator("[data-tvr-locator]").count() > 3)

        page.locator("[data-tvr-locator]").first.click()
        page.wait_for_timeout(500)
        check("详情面板出现", page.locator('[data-tv-float="1"]').count() == 2)

        # 拉高
        loc = page.locator('[data-tv-float="1"]').first
        h_before = loc.bounding_box()["height"]
        gb = loc.locator("[data-tv-resize]").bounding_box()
        page.mouse.move(gb["x"] + gb["width"] / 2, gb["y"] + gb["height"] / 2)
        page.mouse.down()
        page.mouse.move(gb["x"] + gb["width"] / 2, gb["y"] + 170, steps=10)
        page.mouse.up()
        page.wait_for_timeout(300)
        check("拖握条拉高", loc.bounding_box()["height"] > h_before + 100,
              f"{h_before:.0f} → {loc.bounding_box()['height']:.0f}")

        # 固定
        stage_before = page.locator("[data-tv-stage]").bounding_box()["width"]
        loc.locator("[data-tv-pin]").click()
        page.wait_for_timeout(500)
        check("出现固定列", page.locator('[data-tv-docked="1"]').count() == 1)
        stage_after = page.locator("[data-tv-stage]").bounding_box()["width"]
        check("固定后画布变窄", stage_after < stage_before - 100,
              f"{stage_before:.0f} → {stage_after:.0f}")

        # 详情也固定 → 两列
        page.locator('[data-tv-float="1"] [data-tv-pin]').first.click()
        page.wait_for_timeout(600)
        check("两列都固定", page.locator('[data-tv-docked="1"]').count() == 2)
        check("无浮动面板", page.locator('[data-tv-float="1"]').count() == 0)

        # 重叠检查
        detail_col = page.locator('[data-tv-docked="1"]').nth(1).bounding_box()
        loc_col = page.locator('[data-tv-docked="1"]').nth(0).bounding_box()
        check("两列不重叠", detail_col["x"] >= loc_col["x"] + loc_col["width"] - 1,
              f"详情 x={detail_col['x']:.0f} vs 定位右缘 {loc_col['x'] + loc_col['width']:.0f}")

        # 自动增高输入框
        ta = page.locator('[data-tv-docked="1"]').nth(1).locator("textarea").first
        h0 = ta.bounding_box()["height"]
        ta.fill("短")
        page.wait_for_timeout(200)
        h1 = ta.bounding_box()["height"]
        check("短内容高度不变", abs(h1 - h0) < 3, f"{h0:.0f} vs {h1:.0f}")

        ta.fill("\n".join(f"第 {i} 行：一段比较长的描述文字用来触发自动增高" for i in range(8)))
        page.wait_for_timeout(300)
        h2 = ta.bounding_box()["height"]
        check("长内容自动增高", h2 > h1 + 40, f"{h1:.0f} → {h2:.0f}")

        ta.fill("短")
        page.wait_for_timeout(300)
        check("变短自动缩回", ta.bounding_box()["height"] < h2 - 40)

        grip = page.locator('[data-tv-docked="1"]').nth(1).locator("[data-tv-grow-grip]").first
        gb2 = grip.bounding_box()
        page.mouse.move(gb2["x"] + gb2["width"] / 2, gb2["y"] + gb2["height"] / 2)
        page.mouse.down()
        page.mouse.move(gb2["x"] + gb2["width"] / 2, gb2["y"] + 70, steps=10)
        page.mouse.up()
        page.wait_for_timeout(300)
        h3 = ta.bounding_box()["height"]
        check("握条手动拖高", h3 > h1 + 40, f"{h1:.0f} → {h3:.0f}")

        grip.dblclick()
        page.wait_for_timeout(300)
        check("双击恢复自动高度", ta.bounding_box()["height"] < h3 - 20,
              f"{h3:.0f} → {ta.bounding_box()['height']:.0f}")

        # 展开 → 折叠 → 展开，位置不跳
        page.locator('[data-tv-docked="1"]').nth(1).locator("[data-tv-pin]").click()
        page.wait_for_timeout(500)
        fb = page.locator('[data-tv-float="1"]').bounding_box()
        page.locator("[data-tvr-locator]").nth(4).click()
        page.wait_for_timeout(300)
        page.locator("[data-tvr-locator]").nth(6).click()
        page.wait_for_timeout(300)
        fa = page.locator('[data-tv-float="1"]').bounding_box()
        check("切换定位浮动面板不跳位",
              abs(fb["x"] - fa["x"]) < 2 and abs(fb["y"] - fa["y"]) < 2,
              f"({fb['x']:.0f},{fb['y']:.0f}) → ({fa['x']:.0f},{fa['y']:.0f})")

        # 浮动面板不被固定列压住
        # ★ 必须**重新量**固定列：取消固定详情后，剩下的定位列会从 1124 移到 1420
        #   （它在 flex 行里，宽度让出来了）。拿取消前的坐标比，测的是过期快照。
        docked_now = page.locator('[data-tv-docked="1"]').first.bounding_box()
        float_right = fa["x"] + fa["width"]
        check("浮动面板在固定列左侧", float_right <= docked_now["x"] + 1,
              f"浮动右缘 {float_right:.0f} vs 列左缘 {docked_now['x']:.0f}")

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
        print("!! 删除临时归档失败:", exc)
    try:
        restore_page(page_key, before, archive_key=real_archive or key)
        print("页面级块与标注已恢复:", page_key)
    except Exception as exc:
        print("!! 恢复页面失败:", exc)

fails = [n for n, c, _ in ok if not c]
print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
sys.exit(1 if fails else 0)
