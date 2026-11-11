"""标注态交互（注入式）+ 切块点选定位。

★ 隔离：只用临时归档，finally 删除；本文件不含任何真实归档 key。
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


def call(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(API + p, data=d, method=m,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as x:
        raw = x.read()
        return json.loads(raw) if raw else None


key = call("POST", "/traces/7/archives",
           {"frame_id": "frame@main", "seq": 9, "phase": "before"})["archive_key"]
print("临时归档:", key)

# ★ 块与标注是 URL 级的：删归档不会带走它们，必须记下跑之前的页面快照再恢复
page_key = page_of_archive(key)
before = snapshot_page(page_key)

# ★ 恢复几何必须落在**真身归档**上，不能落在临时归档：临时归档马上被 DELETE，
#   写进去的框会跟着级联清掉 —— 实测让真实页面的块全部失去几何，而下一个
#   脚本（e2e_diff 之类）会因此选中这一页再报"算不出位移"。
#   `before` 里本来就有这些块真实几何所属的归档，取第一个即可。
real_archive = next(
    (k for r in (before.get("regions") or []) for k in (r.get("boxes") or {})), ""
)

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

try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031}, "source": "manual",
        "regions": [{"id": "r-big", "name": "左侧导航", "kind": "left_rail",
                     "signature": SIG, "sel": "#page-left",
                     "box": {"x": 0, "y": 0, "w": 200, "h": 1031}}],
    })

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        # ============ A. 整页标注态：页面不被遮挡 ============
        page.goto(f"{WEB}/#/pages?arch={key}")
        page.wait_for_selector("[data-tv-stage]", timeout=30000)
        page.wait_for_timeout(3000)

        frame = page.frames[1]
        box = page.evaluate("""() => { const f = document.querySelector('iframe');
            const r = f.getBoundingClientRect();
            return { left: r.left, top: r.top, w: r.width, h: r.height }; }""")
        vw = frame.evaluate("() => window.innerWidth")

        def read_view():
            """读裁剪窗口与比例：页面坐标 -> 屏幕坐标必须带上 `win` 偏移。"""
            return page.evaluate("""() => {
                const el = document.querySelector('[data-tv-crop]');
                const r = el.getBoundingClientRect();
                const [x, y, w, h] = (el.getAttribute('data-tv-win') || '0,0,0,0')
                    .split(',').map(Number);
                return { left: r.left, top: r.top, winX: x, winY: y,
                         scale: Number(el.getAttribute('data-tv-scale')) };
            }""")

        view = read_view()
        scale = view["scale"] if view["scale"] else box["w"] / vw

        def to_screen(px, py, v=None):
            """页面坐标 -> 屏幕坐标。

            ★ 公式是 `crop.left + (px - win.x) * scale`，不是 `crop.left + px * scale`。
              后者只在 `win.x === 0 && win.y === 0` 时成立；点定位后窗口会被平移到
              块的某一段，旧公式会点到相邻元素（实测：期望 l1 得到 l7）。
            """
            v = v or read_view()
            return (v["left"] + (px - v["winX"]) * v["scale"],
                    v["top"] + (py - v["winY"]) * v["scale"])

        # 造一个内部可滚动容器
        probe = frame.evaluate("""() => {
            const d = document.createElement('div');
            d.id = 'tv-scroll-probe';
            d.style.cssText = 'position:fixed;left:400px;top:100px;width:300px;height:200px;'
              + 'overflow:auto;background:#fafafa;border:1px solid #ccc;z-index:99999';
            d.innerHTML = '<div style="height:2000px">可滚动内容</div>';
            document.body.appendChild(d);
            const r = d.getBoundingClientRect();
            return { x: r.left + r.width/2, y: r.top + r.height/2 };
        }""")
        cx, cy = to_screen(probe["x"], probe["y"])

        # 非标注态基线
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, 300)
        page.wait_for_timeout(600)
        idle_scroll = frame.evaluate("() => document.getElementById('tv-scroll-probe').scrollTop")
        check("非标注态内部可滚动（基线）", idle_scroll > 0, f"{idle_scroll}")

        # 进标注态
        frame.evaluate("() => document.getElementById('tv-scroll-probe').scrollTop = 0")
        page.locator('button:has-text("标注")').first.click()
        page.wait_for_timeout(500)

        stack = page.evaluate("""([x, y]) => document.elementsFromPoint(x, y)
            .slice(0,4).map(e => e.tagName + (e.className && typeof e.className === 'string'
              ? '.' + String(e.className).split(' ').filter(Boolean).slice(0,2).join('.') : ''))""",
            [cx, cy])
        check("标注态没有遮挡层盖在 iframe 上",
              not any("absolute.inset-0" in s for s in stack), str(stack[:3]))

        page.mouse.move(cx, cy)
        page.mouse.wheel(0, 300)
        page.wait_for_timeout(600)
        pick_scroll = frame.evaluate("() => document.getElementById('tv-scroll-probe').scrollTop")
        check("标注态内部仍可滚动", pick_scroll > 0, f"{pick_scroll}")

        # 标注仍然准：点一个小元素
        frame.evaluate("() => document.getElementById('tv-scroll-probe').remove()")
        page.wait_for_timeout(200)
        tgt = frame.evaluate("""() => {
            const root = document.querySelector('#page-left');
            const els = Array.from(root.querySelectorAll('span'))
              .filter(e => { const r = e.getBoundingClientRect();
                             return r.width > 8 && r.height > 8 && (e.innerText||'').trim(); });
            const el = els[Math.floor(els.length/2)];
            const r = el.getBoundingClientRect();
            return { text:(el.innerText||'').trim().slice(0,10), w: r.width, h: r.height,
                     x: r.left + r.width/2, y: r.top + r.height/2 };
        }""")
        sx, sy = to_screen(tgt["x"], tgt["y"])
        page.mouse.click(sx, sy)
        page.wait_for_timeout(800)
        pop = page.locator("[data-tvr-popover]")
        size_line = ""
        if pop.count():
            lines = pop.first.inner_text().split("\n")
            size_line = ([l for l in lines if "×" in l] or [""])[0]
        check("标注仍能点中最小元素",
              size_line.strip() == f"{round(tgt['w'])}×{round(tgt['h'])}",
              f"期望 {round(tgt['w'])}×{round(tgt['h'])}，得到 {size_line!r}")

        # 拖框仍然能成组
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        mx1, my1 = to_screen(10, 60)
        page.mouse.move(mx1, my1)
        page.mouse.down()
        mx2, my2 = to_screen(190, 400)
        page.mouse.move(mx2, my2, steps=12)
        page.mouse.up()
        page.wait_for_timeout(800)
        grouped = page.locator("[data-tvr-popover]").count() > 0
        check("拖框仍能成组（多元素）", grouped)

        page.keyboard.press("Escape")
        page.locator('button:has-text("退出标注")').first.click()
        page.wait_for_timeout(400)

        # ============ B. 切块视图：点元素选中定位 ============
        page.goto(f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}")
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(2500)

        # ★ 采集不落盘：要填名字并保存才出现定位行
        collect_and_save(page, name="pick", limit=10)
        page.wait_for_timeout(2500)
        n = page.locator("[data-tvr-locator]").count()
        check("采集出定位", n > 5, f"{n} 条")

        check("未选中时没有高亮行",
              page.locator('[data-tv-float="1"] [data-tvr-locator].bg-primary\\/15').count() == 0)

        # 在画布上点一个**有定位**的元素
        frame2 = page.frames[1]
        box2 = page.evaluate("""() => { const f = document.querySelector('iframe');
            const r = f.getBoundingClientRect();
            return { left: r.left, top: r.top, w: r.width, h: r.height }; }""")
        # 取一条定位的 selector，在文档里求值拿到它的位置
        first_sel = page.locator("[data-tvr-locator]").first.get_attribute("title")
        pos = frame2.evaluate("""(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height };
        }""", first_sel)
        check("能在 iframe 里定位到该 selector", pos is not None, first_sel[:40] if first_sel else "")

        if pos:
            sx2, sy2 = to_screen(pos["x"], pos["y"])
            page.mouse.click(sx2, sy2)
            page.wait_for_timeout(900)
            active_rows = page.locator('[data-tv-float="1"] [data-tvr-locator]')
            # 选中行的 class 里有 bg-primary/15
            chosen = page.evaluate("""() => {
                const rows = Array.from(document.querySelectorAll('[data-tvr-locator]'));
                return rows.filter(r => r.className.includes('bg-primary/15')).map(r => r.getAttribute('data-tvr-locator'));
            }""")
            check("点画布元素后定位行被选中", len(chosen) == 1, str(chosen))
            check("选中的正是那一条",
                  len(chosen) == 1 and chosen[0] == page.locator("[data-tvr-locator]").first.get_attribute("data-tvr-locator"),
                  str(chosen))

            # ★ 点画布**不**自动打开详情：详情面板浮在画布上方（实测 296×430
            #   盖住中段），一打开就会挡住下一次点画布。想看得点列表行。
            check("点画布不自动弹出详情（否则会挡住下一次点击）",
                  page.locator('[data-tv-float="1"]').count() == 1,
                  f"{page.locator('[data-tv-float="1"]').count()} 个浮动面板")

            # 画布上对应元素被描框（选中态橙色）
            marked = page.frames[1].evaluate("() => document.querySelectorAll('[data-tv-loc-active]').length")
            check("画布上该元素被高亮描框", marked == 1, f"{marked} 个")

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
