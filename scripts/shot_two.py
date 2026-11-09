"""截图：① 收起竖条带图钉  ② 切块列表下方的就地编辑表单。"""
import json
import sys
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright
from _e2e_cleanup import page_of_archive, restore_page, snapshot_page  # noqa: E402

API = "http://127.0.0.1:9411/api"
WEB = "http://127.0.0.1:5273"
SIG = "#page-left|left_rail"


def call(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(API + p, data=d, method=m,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as x:
        raw = x.read()
        return json.loads(raw) if raw else None


key = call("POST", "/traces/7/archives",
           {"frame_id": "frame@main", "seq": 5, "phase": "before"})["archive_key"]
print("临时归档:", key)

page_key = page_of_archive(key)
before = snapshot_page(page_key)

try:
    regions = [
        {"id": "r-t-left", "name": "左侧导航", "kind": "left_rail",
         "signature": SIG, "sel": "#page-left",
         "box": {"x": 0, "y": 0, "w": 200, "h": 1031}},
        {"id": "r-t-top", "name": "顶部", "kind": "top_bar",
         "signature": "#page-main|top_bar", "sel": "#page-main",
         "box": {"x": 200, "y": 0, "w": 1400, "h": 60}},
        {"id": "r-t-nav", "name": "导航栏", "kind": "block",
         "signature": "#nav|block", "sel": "#nav",
         "box": {"x": 200, "y": 60, "w": 1400, "h": 48}},
        {"id": "r-t-right", "name": "右侧栏", "kind": "right_rail",
         "signature": "#page-right|right_rail", "sel": "#page-right",
         "box": {"x": 1600, "y": 0, "w": 448, "h": 1031}},
        {"id": "r-t-list", "name": "列表", "kind": "block",
         "signature": "#list|block", "sel": "#list",
         "box": {"x": 200, "y": 108, "w": 1400, "h": 923}},
    ]
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031}, "source": "manual", "regions": regions,
    })
    URL = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}"

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")

        # ① 收起 → 竖条带图钉
        page.goto(URL)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1800)
        page.locator("button[title='收起成竖条（把宽度让给画布）']").click()
        page.wait_for_timeout(600)
        rail = page.locator('[data-tv-pane-rail="1"]').bounding_box()
        # 图钉紧跟竖排标题下方（顶部那一段），不是竖条底部
        page.screenshot(path="shot_rail_pin.png",
                        clip={"x": rail["x"] - 8, "y": rail["y"],
                              "width": rail["width"] + 16, "height": 200})
        print("竖条:", rail)
        pin_box = page.locator('[data-tv-pane-pin="1"]').bounding_box()
        print("图钉:", pin_box)

        # ② 展开 → 点铅笔 → 表单
        page.locator('[data-tv-pane-pin="1"]').click()
        page.wait_for_timeout(700)
        page.locator("[data-tvr-regionedit='r-t-left']").click()
        page.wait_for_timeout(600)
        aside = page.locator("aside.w-\\[196px\\]").bounding_box()
        page.screenshot(path="shot_region_edit.png",
                        clip={"x": aside["x"], "y": aside["y"], "width": 196,
                              "height": min(560, aside["height"])})
        print("切块列:", aside)

        # 整屏一张，看上下文
        page.screenshot(path="shot_region_edit_full.png")
        b.close()
finally:
    try:
        call("DELETE", f"/archives/{key}")
        print("临时归档已删除:", key)
    except Exception as exc:
        print("!! 删除失败:", exc)
