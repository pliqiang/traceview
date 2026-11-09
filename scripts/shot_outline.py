"""截图：全部描框 + 选中换色 + 连线（靠边固定形态）。"""
import json
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright
from _e2e_cleanup import page_of_archive, restore_page, snapshot_page  # noqa: E402

API = "http://127.0.0.1:9411/api"
WEB = "http://127.0.0.1:5273"
SIG = "#page-left|left_rail"


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


key = call("POST", "/traces/7/archives",
           {"frame_id": "frame@main", "seq": 5, "phase": "before"})["archive_key"]
print("临时归档:", key)

page_key = page_of_archive(key)
before = snapshot_page(page_key)

try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031}, "source": "manual",
        "regions": [{"id": "r-t-left", "name": "左侧导航", "kind": "left_rail",
                     "signature": SIG, "sel": "#page-left",
                     "box": {"x": 0, "y": 0, "w": 200, "h": 1031}}],
    })
    URL = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}"

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")
        page.goto(URL)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1500)

        page.locator('button:has-text("采集")').first.click()
        page.wait_for_timeout(2500)

        # 钉成右侧固定列（连线最清楚的形态）
        page.locator('[data-tv-float="1"] [data-tv-pin]').click()
        page.wait_for_timeout(700)

        # 打开全部描框
        page.locator('[data-tv-outline-all="0"]').click()
        page.wait_for_timeout(1200)

        # 选一条 + 悬停另一条 → 两条连线
        page.locator("[data-tvr-locator]").nth(13).click()
        page.wait_for_timeout(500)
        page.locator("[data-tvr-locator]").nth(18).hover()
        page.wait_for_timeout(700)

        page.screenshot(path="shot_outline.png")
        print("marks:", page.frames[1].evaluate(
            "() => document.querySelectorAll('[data-tv-loc]').length") if len(page.frames) > 1 else "?")
        print("links:", page.locator("[data-tvl-link]").count())
        b.close()
finally:
    call("DELETE", f"/archives/{key}")
    print("临时归档已删除:", key)
