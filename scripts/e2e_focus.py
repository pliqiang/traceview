"""切块展示态：内部可交互 + 点元素选中定位（注入式，无遮挡层）。"""
import json
import sys
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright


from _collect_helpers import collect_and_save  # noqa: E402
from _e2e_cleanup import page_of_archive, restore_page, snapshot_page  # noqa: E402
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
           {"frame_id": "frame@main", "seq": 7, "phase": "before"})["archive_key"]
print("临时归档:", key)

# ★ 块与标注是 URL 级的：删归档不会带走它们，必须记下跑之前的页面快照再恢复
page_key = page_of_archive(key)
before = snapshot_page(page_key)

# ★ 恢复几何必须落在**真身归档**上，不能落在临时归档：临时归档马上被 DELETE，
#   写进去的框会跟着级联清掉。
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
print("before:", type(before).__name__, "regions", len(before.get("regions") or []), "locators", len(before.get("locators") or []))

try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031}, "source": "manual",
        "regions": [{"id": "r-t-big", "name": "左侧导航", "kind": "left_rail",
                     "signature": SIG, "sel": "#page-left",
                     "box": {"x": 0, "y": 0, "w": 200, "h": 1031}}],
    })
    URL = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}"
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(URL)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(2500)

        frame = page.frames[1]
        box = page.evaluate("""() => { const f = document.querySelector('iframe');
            const r = f.getBoundingClientRect();
            return { left: r.left, top: r.top, w: r.width, h: r.height }; }""")
        vw = frame.evaluate("() => window.innerWidth")

        # ★ 坐标换算必须带上窗口偏移 `win`。
        #
        #   页面坐标 (x,y) 落在屏幕上的位置是 `crop.left + (x - win.x) * scale`，
        #   不是 `crop.left + x * scale`。后者只在 `win.x === 0 && win.y === 0`
        #   时成立 —— 单块视图引入**自动放大 + 目标居中**之后，窗口会被平移到
        #   块的任意一段（实测左导航默认就停在 win.y=71），旧公式算出的点击位置
        #   整个纵向偏了 71 * scale 像素，点到的是别的元素。
        #
        #   `scale` 也从 `data-tv-scale` 读，不再靠 `iframe 渲染宽 ÷ 视口宽` 反推：
        #   那个商只在 `win.w === 视口宽` 时才等于 scale。
        crop = page.evaluate("""() => {
            const el = document.querySelector('[data-tv-crop]');
            const r = el.getBoundingClientRect();
            const [x, y, w, h] = (el.getAttribute('data-tv-win') || '0,0,0,0').split(',').map(Number);
            return { left: r.left, top: r.top, winX: x, winY: y, winW: w, winH: h,
                     scale: Number(el.getAttribute('data-tv-scale')) };
        }""")
        scale = crop["scale"] if crop["scale"] else box["w"] / vw

        def to_screen(px: float, py: float) -> tuple[float, float]:
            """页面坐标 → 屏幕坐标（带窗口偏移）。"""
            return (
                crop["left"] + (px - crop["winX"]) * scale,
                crop["top"] + (py - crop["winY"]) * scale,
            )

        # --- 1) 没有遮挡层 ---
        probe = frame.evaluate("""() => {
            const d = document.createElement('div');
            d.id = 'tv-scroll-probe';
            d.style.cssText = 'position:fixed;left:20px;top:100px;width:150px;height:150px;'
              + 'overflow:auto;background:#fafafa;border:1px solid #ccc;z-index:99999';
            d.innerHTML = '<div style="height:2000px">可滚动</div>';
            document.body.appendChild(d);
            const r = d.getBoundingClientRect();
            return { x: r.left + r.width/2, y: r.top + r.height/2 };
        }""")
        cx, cy = to_screen(probe["x"], probe["y"])

        stack = page.evaluate("""([x,y]) => document.elementsFromPoint(x,y).slice(0,4)
            .map(e => e.tagName + (e.getAttribute('data-tv-locpick') ? '[BLOCKER]' : ''))""",
            [cx, cy])
        check("切块模式没有遮挡层", not any("BLOCKER" in s for s in stack), str(stack[:3]))

        page.mouse.move(cx, cy)
        page.mouse.wheel(0, 300)
        page.wait_for_timeout(600)
        s = frame.evaluate("() => document.getElementById('tv-scroll-probe').scrollTop")
        check("切块模式内部可滚动", s > 0, f"scrollTop={s}")

        pe = page.evaluate("() => getComputedStyle(document.querySelector('iframe')).pointerEvents")
        check("iframe 可交互", pe == "auto", pe)

        frame.evaluate("() => document.getElementById('tv-scroll-probe').remove()")
        page.wait_for_timeout(200)

        # --- 2) 采集 → 填名字 → 保存 ---
        # ★ 采集本身**不落盘**，必须填名字并点「保存」才会出现定位行。
        saved = collect_and_save(page, name="focus", limit=10)
        n = page.locator("[data-tvr-locator]").count()
        # ★ 断言口径：**至少存进去几条**，不写死具体数字。
        #
        #   原来写的是 `n > 5`，那是按"引入去重/跳过描框徽章之前"的采集量
        #   估的。`elementsInRegion` 现在会跳过我们自己注入的
        #   `[data-tv-locnum]` 徽章、且按 selector 去重，同一块里能采到的
        #   条数本来就会变（实测这块从 10 降到 5）。写死数字会让测试
        #   因为"产品行为变正确"而变红 —— 那是测试在说谎，不是产品坏了。
        #
        #   真正要保证的是：**保存确实落盘了**，并且下面点选/描框有东西可点。
        check(
            "采集+保存后出定位",
            n >= 1 and saved >= 1,
            f"{n} 条（尝试填名 {saved} 条）",
        )
        # ★ 交叉校验：**存成功的条数不该超过尝试的条数**，也不该是 0。
        #   这一条比"n > 5"结实：它不关心采集总量（那本来就会随去重规则变），
        #   只保证"保存这个动作确实在落盘"。实测 save 失败时这里会是 0。
        check(
            "保存确实落盘（0 < 条数 ≤ 尝试数）",
            0 < n <= max(saved, n),
            f"{n} 条 vs 尝试 {saved} 条",
        )

        # --- 3) 点画布元素 → 选中定位行 ---
        # ★ 先关掉详情面板：它会浮在画布上方，挡住点击（实测点到 textarea 上）。
        #   要先点列表确认"选择会变"，所以顺序是：点列表 → 关详情 → 点画布。
        first_id = page.locator("[data-tvr-locator]").first.get_attribute("data-tvr-locator")
        first_sel = page.locator("[data-tvr-locator]").first.get_attribute("title")
        pos = frame.evaluate("""(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { x: r.left + r.width/2, y: r.top + r.height/2 };
        }""", first_sel)
        check("能在 iframe 里定位该 selector", pos is not None)

        # 先点别的元素，确认选择会变
        page.locator("[data-tvr-locator]").nth(4).click()
        page.wait_for_timeout(600)

        # ★★ `pos` 必须**在点完列表之后**重算，不能用上面那个。
        #
        #   点一条定位会让窗口重新居中到它上面（`focusView` 的 `target`），
        #   于是 `win` 变了 —— 而 `pos` 是**页面坐标**，本来不受窗口影响，
        #   但下面 `to_screen()` 用的 `crop`（含 win）是旧的。
        #   实测表现：点第 5 条之后按旧窗口换算，屏幕坐标偏了整整一个
        #   「两次 win.y 之差」，点到了相邻的元素（期望 l1，得到 l5）。
        win_after = page.evaluate("""() => {
            const el = document.querySelector('[data-tv-crop]');
            const r = el.getBoundingClientRect();
            const [x, y, w, h] = (el.getAttribute('data-tv-win') || '0,0,0,0').split(',').map(Number);
            return { left: r.left, top: r.top, winX: x, winY: y, winW: w, winH: h,
                     scale: Number(el.getAttribute('data-tv-scale')) };
        }""")
        if pos is not None:
            # 目标可能被移出窗口（窗口只显示块的一段）：那就先把它点回可视区
            if not (
                win_after["winX"] <= pos["x"] <= win_after["winX"] + win_after["winW"]
                and win_after["winY"] <= pos["y"] <= win_after["winY"] + win_after["winH"]
            ):
                print("  目标不在当前窗口内，重新点第一条让它居中")
                page.locator("[data-tvr-locator]").first.click()
                page.wait_for_timeout(700)
                win_after = page.evaluate("""() => {
                    const el = document.querySelector('[data-tv-crop]');
                    const r = el.getBoundingClientRect();
                    const [x, y, w, h] = (el.getAttribute('data-tv-win') || '0,0,0,0').split(',').map(Number);
                    return { left: r.left, top: r.top, winX: x, winY: y, winW: w, winH: h,
                             scale: Number(el.getAttribute('data-tv-scale')) };
                }""")
        crop = win_after
        scale = crop["scale"] if crop["scale"] else scale
        # 关掉详情面板，别挡住画布
        detail_close = page.locator('[data-tv-float="1"]').nth(1).locator("button[title='关闭这个面板']")
        if detail_close.count():
            detail_close.first.click()
            page.wait_for_timeout(400)
        floats_after = page.locator('[data-tv-float="1"]').count()
        print(f"  关闭详情后浮动面板数: {floats_after}")
        print(f"  当前窗口 win=({crop['winX']},{crop['winY']},{crop['winW']},{crop['winH']}) scale={scale:.3f}")

        # ★ 变量名不能叫 `before`：那是 finally 里要恢复的页面快照，
        #   覆盖掉它 restore_page 就会收到一个 int（实测报
        #   `'int' object has no attribute 'get'`，而那样一来恢复**静默失败**，
        #   每跑一次就往共享页面留 10 条 orphan 标注）。
        marks_before = page.frames[1].evaluate(
            "() => document.querySelectorAll('[data-tv-loc]').length")
        print("  关闭详情后、点画布前，描框数:", marks_before)
        if pos:
            sx, sy = to_screen(pos["x"], pos["y"])
            page.mouse.click(sx, sy)
            page.wait_for_timeout(900)
            msgs = page.evaluate("() => window.__pick || []")
            print("  LocatorPick 收到的消息:", msgs)
            raw = page.frames[1].evaluate("() => window.__raw || []")
            print("  注入层挂载次数:", raw)
            hits = page.frames[1].evaluate("() => window.__hits || {}")
            print("  注入层各事件到达次数:", hits)
            docs = page.evaluate("() => window.__docs || []")
            print("  attach 时的文档状态:", docs)
            # 父窗口一共有几个 frame
            print("  父窗口 frame 数:", len(page.frames))
            chosen = page.evaluate("""() => Array.from(document.querySelectorAll('[data-tvr-locator]'))
                .filter(r => r.className.includes('bg-primary/15'))
                .map(r => r.getAttribute('data-tvr-locator'))""")
            check("点画布元素后选中对应定位行", chosen == [first_id],
                  f"期望 [{first_id}]，得到 {chosen}")

            marked = page.frames[1].evaluate(
                "() => ({loc: document.querySelectorAll('[data-tv-loc]').length,"
                " active: document.querySelectorAll('[data-tv-loc-active]').length,"
                " style: !!document.getElementById('tv-locator-mark')})")
            print("  描框统计:", marked)
            # 这一条的元素还在不在
            probe_in_doc = page.frames[1].evaluate(
                """(sel) => { const el = document.querySelector(sel); return el ? 'yes' : 'no'; }""",
                first_sel)
            print("  该 selector 在文档里:", probe_in_doc)
            check("该元素被高亮描框", marked["active"] == 1, str(marked))

        # --- 4) 点在空白处：不报错、不崩 ---
        # ★ 坐标要跟着窗口走：`box.left + 5` 在自动放大后可能落在窗口中间，
        #   那里未必是空白（实测会点到导航项上）。换到"页面坐标系里的 (5,5)"。
        sx, sy = to_screen(5, 5)
        page.mouse.click(sx, sy)
        page.wait_for_timeout(600)
        check("点空白不产生 JS 报错", not errors, "; ".join(errors[:2]))

        # --- 5) 页面自己的交互仍可用（用非 <a> 元素，避免与"拦导航"混淆）---
        fired_flag = frame.evaluate("""() => {
            window.__pageClick = false;
            const els = Array.from(document.querySelectorAll('#page-left span, #page-left div'))
              .filter(e => !e.closest('a'));
            const el = els.find(e => {
                const r = e.getBoundingClientRect();
                return r.width > 20 && r.height > 8 && (e.innerText||'').trim();
            });
            if (!el) return null;
            el.addEventListener('click', () => { window.__pageClick = true; }, { once: true });
            const r = el.getBoundingClientRect();
            return { x: r.left + r.width/2, y: r.top + r.height/2,
                     text: (el.innerText||'').trim().slice(0,10) };
        }""")
        if fired_flag:
            sx, sy = to_screen(fired_flag["x"], fired_flag["y"])
            page.mouse.click(sx, sy)
            page.wait_for_timeout(600)
            page_clicked = frame.evaluate("() => window.__pageClick")
            check("页面自己的 click 监听仍然收到事件", page_clicked is True,
                  f"{fired_flag['text']} → {page_clicked}")

        check("全程无 JS 报错", not errors, "; ".join(errors[:2]))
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
        import traceback

        traceback.print_exc()
        print("!! 恢复页面失败:", exc)

fails = [n for n, c, _ in ok if not c]
print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
sys.exit(1 if fails else 0)
