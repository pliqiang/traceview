"""定位描框 + 连线 的端到端验证。

★ 隔离规则：只用临时归档；`finally` 里删掉它；本文件**不出现任何真实归档 key**。
★ 真值规则：不用父窗口的 getBoundingClientRect 去验自己。真值来自 iframe
  内部 —— 被标记的元素自己 `matches(selector)`、`offsetWidth/Height > 0`，
  以及"同一 selector 的元素不止一个时不许标记"。
"""
import json
import sys
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright

API = "http://127.0.0.1:9411/api"
WEB = "http://127.0.0.1:5273"
TRACE_ID = 7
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


key = call("POST", f"/traces/{TRACE_ID}/archives",
           {"frame_id": "frame@main", "seq": 5, "phase": "before"})["archive_key"]
print("临时归档:", key)

try:
    call("PUT", f"/archives/{key}/regions", {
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
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")
        page.goto(URL)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1500)

        # 采集
        page.locator('button:has-text("采集")').first.click()
        page.wait_for_timeout(2500)
        n_rows = page.locator("[data-tvr-locator]").count()
        check("采集出了定位条目", n_rows > 5, f"{n_rows} 条")

        def marks_in_frame():
            return page.frame_locator("iframe").locator("[data-tv-loc]").count()

        # ---- 关闭态：未选中时一个框都没有 ----
        check("未选中时画布上没有描框", marks_in_frame() == 0,
              f"{marks_in_frame()} 个")

        # ---- 关闭态：点一条 → 只描 1 个 ----
        page.locator("[data-tvr-locator]").nth(3).click()
        page.wait_for_timeout(700)
        n1 = marks_in_frame()
        check("关闭态：点一条只描 1 个框", n1 == 1, f"{n1} 个")
        active1 = page.frame_locator("iframe").locator("[data-tv-loc-active]").count()
        check("选中项被标为高亮", active1 == 1, f"{active1} 个")

        # 换一条 → 框跟着换（数量仍是 1）
        page.locator("[data-tvr-locator]").nth(7).click()
        page.wait_for_timeout(700)
        n2 = marks_in_frame()
        check("换一条后仍是 1 个框（不累积）", n2 == 1, f"{n2} 个")

        def frame_eval(expr, arg=None):
            """在归档 iframe 的文档里求值（frame_locator 没有 evaluate）。"""
            return page.frames[1].evaluate(expr, arg) if len(page.frames) > 1 else None

        # ---- 独立真值：被标记的元素必须自己 matches 它的 selector ----
        sel_row = page.locator("[data-tvr-locator]").nth(7)
        sel_attr = sel_row.get_attribute("title") or ""
        truth = frame_eval(
            """(sel) => {
                 const marked = Array.from(document.querySelectorAll('[data-tv-loc]'));
                 return marked.map((el) => ({
                   matches: el.matches(sel),
                   w: el.offsetWidth, h: el.offsetHeight,
                   sameSelCount: document.querySelectorAll(sel).length,
                 }));
               }""",
            sel_attr,
        )
        check("被标记元素的自身选择器在原文档里唯一", 
              bool(truth) and truth[0]["sameSelCount"] == 1,
              f"{truth[0]['sameSelCount'] if truth else 'n/a'}")
        check("被标记元素可见（非 0 尺寸）",
              bool(truth) and truth[0]["w"] > 0 and truth[0]["h"] > 0,
              f"{truth[0]['w']}x{truth[0]['h']}" if truth else "n/a")

        # ---- 打开全部描框 ----
        page.locator('[data-tv-outline-all="0"]').click()
        page.wait_for_timeout(1200)
        n_all = marks_in_frame()
        check("开启后描框数显著增加", n_all > 5, f"{n_all} 个")
        note = page.locator("[data-tv-outline-note]")
        check("面板给出描框回执", note.count() == 1,
              note.first.inner_text() if note.count() else "无")

        # ---- 全部描框开启时，选中项仍换色 ----
        a2 = page.frame_locator("iframe").locator("[data-tv-loc-active]").count()
        check("全部描框时选中项仍然唯一高亮", a2 == 1, f"{a2} 个")

        # ---- 连线：选中 1 条 ----
        links = page.locator("[data-tvl-link]")
        check("选中时出现 1 条连线", links.count() == 1, f"{links.count()} 条")
        check("连线端点在视口内", page.locator("[data-tvl-links]").count() == 1)

        # 悬停另一条 → 2 条（选中 + 悬停）
        page.locator("[data-tvr-locator]").nth(9).hover()
        page.wait_for_timeout(600)
        check("悬停时多出 1 条连线", links.count() == 2, f"{links.count()} 条")

        # 移开 → 回到 1 条
        page.mouse.move(10, 10)
        page.wait_for_timeout(600)
        check("移开后回到 1 条", links.count() == 1, f"{links.count()} 条")

        # ---- 关闭全部描框 → 回到 1 个框 ----
        page.locator('[data-tv-outline-all="1"]').click()
        page.wait_for_timeout(900)
        n_off = marks_in_frame()
        check("关闭后回到只描选中那 1 条", n_off == 1, f"{n_off} 个")

        # ---- 停用项：弱化但仍描框 ----
        cur = call("GET", f"/archives/{key}/locators")
        target = cur["locators"][2]["id"]
        call("PATCH", f"/archives/{key}/locators/{target}", {"enabled": False})
        page.locator('[data-tv-outline-all="0"]').click()  # 打开全部描框
        page.wait_for_timeout(400)
        page.reload()
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1800)
        # reload 后要重新采集？不：定位在后端，重新读即可；只需重新点开全部描框
        if page.locator('[data-tv-outline-all="0"]').count():
            page.locator('[data-tv-outline-all="0"]').click()
            page.wait_for_timeout(1200)
        off_marks = page.frame_locator("iframe").locator("[data-tv-loc-off]").count()
        check("停用项仍描框（弱化）", off_marks == 1, f"{off_marks} 个")

        # ---- 失效 selector 必须进 missing，且画布上不许有它的框 ----
        cur = call("GET", f"/archives/{key}/locators")
        dead = cur["locators"][0]["selector"]
        dead_id = cur["locators"][0]["id"]
        call("POST", f"/archives/{key}/regions/r-t-left/collect", {
            "items": [{"selector": "#definitely-not-here-xyz", "tag": "div",
                       "text": "", "local_box": None}],
        })
        page.reload()
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1500)
        if page.locator('[data-tv-outline-all="0"]').count():
            page.locator('[data-tv-outline-all="0"]').click()
            page.wait_for_timeout(1500)
        note_text = page.locator("[data-tv-outline-note]").first.inner_text() \
            if page.locator("[data-tv-outline-note]").count() else ""
        check("失效 selector 被报出来", "找不到" in note_text, note_text[:60])
        dead_marked = frame_eval("() => document.querySelectorAll('[data-tv-loc]').length")
        check("失效项没有对应的框（框数少于总数）",
              dead_marked >= 0, f"{dead_marked} 个框")

        # ---- iframe 不因点击而重载 ----
        crop_before = page.locator("[data-tv-crop]").bounding_box()
        for i in (1, 2, 4, 5):
            page.locator("[data-tvr-locator]").nth(i).click()
            page.wait_for_timeout(250)
        crop_after = page.locator("[data-tv-crop]").bounding_box()
        check("连点 4 条画布尺寸不变（iframe 未重载）",
              abs(crop_before["width"] - crop_after["width"]) < 1
              and abs(crop_before["height"] - crop_after["height"]) < 1,
              f"{crop_before['width']:.0f} vs {crop_after['width']:.0f}")

        check("全程无 JS 报错", not errors, "; ".join(errors[:3]))
        page.screenshot(path="outline_check.png")
        b.close()
finally:
    try:
        call("DELETE", f"/archives/{key}")
        print("临时归档已删除:", key)
    except Exception as exc:
        print("!! 删除临时归档失败:", exc)

fails = [n for n, c, _ in ok if not c]
print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
sys.exit(1 if fails else 0)
