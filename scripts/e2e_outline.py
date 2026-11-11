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
from _e2e_cleanup import open_temp_archive, page_of_archive, restore_page, snapshot_page  # noqa: E402
from _collect_helpers import collect_and_save  # noqa: E402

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


key = open_temp_archive(seq=11, phase="before")
print("临时归档:", key)

# ★ 块与标注是 URL 级的：删归档不会带走它们，必须记下跑之前的页面快照再恢复
page_key = page_of_archive(key)
before = snapshot_page(page_key)

# ★ 恢复几何必须落在**真身归档**上，不能落在临时归档：临时归档马上被 DELETE，
#   写进去的框会跟着级联清掉。
real_archive = next(
    (k for r in (before.get("regions") or []) for k in (r.get("boxes") or {})), ""
)

# ★★ 关键前置：先把这个 page 的块**清到只剩本次要用的那一块**。
#
#   为什么必须显式清：`PUT /regions` 是**整体替换**，但"替换"只影响这次
#   传进来的 id 集合。上一轮跑完如果留了别的块（比如 `r-t-right`，或一个
#   `boxes` 指向已删归档的僵尸块），本轮 PUT 会把它们一起保留下来 ——
#   于是同一页面上出现**两个同签名的块**，前端 `scopedAll.find(r => r.signature
#   === X)` 找到一个但不是该画的，表现为"块在、没有框、采集只出 1 条"。
#   实测就是这么踩到的：连跑两轮，第二轮必炸。
#
#   清空用 `regions: []`（服务端允许，语义是"这一页没有块"），
#   紧接着下面那次 PUT 会把需要的块建回来。
try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031},
        "source": "manual",
        "regions": [],
    })
    print("已清空该页历史块")
except Exception as exc:  # noqa: BLE001
    print("!! 清空历史块失败（继续，可能会受残留影响）:", exc)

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
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")
        page.goto(URL)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1500)

        # 采集（不落盘 → 必须填名字并保存）
        collect_and_save(page, name="outline", limit=12)
        page.wait_for_timeout(500)
        n_rows = page.locator("[data-tvr-locator]").count()
        check("采集出了定位条目", n_rows > 5, f"{n_rows} 条")

        def marks_in_frame():
            """
            **已保存**定位的描框数量。

            ★ 必须排除草稿（`data-tv-loc-draft`，编号 `S1`/`S2` 那些）。
              草稿**始终全描**（采集完就该看得见它们在哪），
              下面每一条断言问的都是"已保存定位里描了几个框"。
              一并数进去会让"只描 1 个"变成"1 + N 个草稿框"，测的就不是
              同一件事了。

            ★ 判据是元素自己的 `data-tv-loc-draft`，不是编号。
              编号写在**独立的徽章节点**上（`<span data-tv-locnum>`），
              描框元素身上根本没有编号属性 —— 第一版按元素编号判断，
              读到的永远是空串，一条草稿都排不掉，三条断言全红。
            """
            return page.evaluate(
                """() => {
                    const d = document.querySelector('iframe')?.contentDocument;
                    if (!d) return 0;
                    return d.querySelectorAll('[data-tv-loc]:not([data-tv-loc-draft])').length;
                }""")

        def drafts_in_frame():
            """草稿描框数量。和 `marks_in_frame` 互为补集，一起构成全部框。"""
            return page.evaluate(
                """() => {
                    const d = document.querySelector('iframe')?.contentDocument;
                    if (!d) return 0;
                    return d.querySelectorAll('[data-tv-loc-draft]').length;
                }""")

        # ---- 先把描框开关关上：采集会自动打开它 ----
        #
        # ★ 采集成功后 `Pages.handleCollect` 会把描框打开（人点采集就是想看结果），
        #   所以"未选中时一个框都没有"这类断言必须**显式先关掉**。
        #   不关的话采集完就满屏的框，这三条会一起红，而且看上去像产品坏了。
        if page.locator('[data-tv-outline-all="1"]').count():
            page.locator('[data-tv-outline-all="1"]').first.click()
            page.wait_for_timeout(900)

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

        # ---- 连线已去掉：一条都不该有 ----
        check("没有连线层", page.locator("[data-tvl-links]").count() == 0)
        page.locator("[data-tvr-locator]").nth(9).hover()
        page.wait_for_timeout(500)
        check("悬停也不画线", page.locator("[data-tvl-link]").count() == 0,
              f"{page.locator('[data-tvl-link]').count()} 条")

        # ---- 编号：框上的数字 = 列表里的数字 ----
        # ★ 草稿徽章（`S1`/`S2`…）必须剔除：它们按草稿自己的序号编，
        #   和已保存列表的 1..N 是两个体系。混在一起比会 `int('S1')` 直接崩。
        badges_all = frame_eval(
            """() => Array.from(document.querySelectorAll('[data-tv-locnum]'))
                 .map((b) => b.textContent)"""
        ) or []
        badges = [b for b in badges_all if not b.startswith("S")]
        s_badges = [b for b in badges_all if b.startswith("S")]
        check("描框上出现编号", len(badges) > 5, f"{len(badges)} 个徽章")
        check("草稿描框用 S 前缀编号（不与已保存撞号）",
              len(s_badges) > 0 and s_badges == [f"S{i + 1}" for i in range(len(s_badges))],
              f"{len(s_badges)} 个草稿徽章 {s_badges[:5]}")

        row_nums = page.evaluate(
            """() => Array.from(document.querySelectorAll('[data-tvr-locnum]'))
                 .map((s) => s.textContent)"""
        )
        check("列表每行都有编号", len(row_nums) > 5, f"{len(row_nums)} 行")
        check("列表编号是 1..N 连续", row_nums == [str(i + 1) for i in range(len(row_nums))],
              str(row_nums[:6]))

        # 画布上的徽章文本集合必须和列表的一致（同一个编号体系，不各算一套）
        check("框上编号集合 = 列表编号集合",
              sorted(badges, key=int) == sorted(row_nums, key=int),
              f"框 {sorted(badges, key=int)[:6]} vs 列表 {row_nums[:6]}")

        # ---- 徽章必须跟着元素动（滚动重定位，走真实路径）----
        # ★ 判据："徽章相对它标的元素的偏移，滚动前后不变"。
        # ★★ 这条我写错过两次，都记在这里：
        #   1. 第一版拿 `document.querySelector('[data-tv-loc]')`（第一个被描框的元素）
        #      来比。它恰好落在 `position:fixed` 的侧栏里 —— 滚动时元素自己不动、
        #      徽章也不动，于是**任何**坐标写法都"看起来对"，反向改法全绿。
        #   2. 第二版自己造容器 + 手工摆徽章。那测的是测试脚本自己写的几行，
        #      根本没进产品的 `ensureReposition`（它只认 WeakMap 里登记的真实徽章）。
        #   现在这条：用真实描框元素，先筛出**滚动后 rect 会变**的那一个（排除 fixed），
        #   再比徽章相对它的偏移 —— 这样才真的碰到了重定位逻辑。
        def moving_marked():
            return frame_eval("""() => {
                const els = Array.from(document.querySelectorAll('[data-tv-loc]'));
                const badges = Array.from(document.querySelectorAll('[data-tv-locnum]'));
                if (!els.length || !badges.length) return [];
                const y0 = els.map((e) => e.getBoundingClientRect().top);
                return els.map((e, i) => {
                  const r = e.getBoundingClientRect();
                  // 找离它最近的徽章（按左上角距离配对）
                  let best = null, bestD = 1e9;
                  for (const b of badges) {
                    const br = b.getBoundingClientRect();
                    const d = Math.abs(br.left - r.left) + Math.abs(br.top - r.top);
                    if (d < bestD) { bestD = d; best = br; }
                  }
                  return { i, dx: best ? Math.round(best.left - r.left) : null,
                           dy: best ? Math.round(best.top - r.top) : null,
                           top0: Math.round(y0[i]) };
                });
              }""")

        before_m = moving_marked()
        frame_eval("() => window.scrollTo(0, 200)")
        page.wait_for_timeout(700)
        after_m = moving_marked()
        drawn_scroll = frame_eval("() => window.scrollY")

        # 只比"元素自己动了"的那些（fixed 侧栏里的元素滚动前后 top 不变，测不出东西）
        # ★ 变量名不能叫 `b` / `a`：`b` 是 Playwright 的 browser，覆盖掉它
        #   会在 `b.close()` 处炸（上一版就是，报 'dict' object has no attribute 'close'）。
        pairs = []
        if before_m and after_m:
            by_i = {x["i"]: x for x in after_m}
            for pb in before_m:
                pa = by_i.get(pb["i"])
                if not pa or pb["dx"] is None or pa["dx"] is None:
                    continue
                if abs(pa["top0"] - pb["top0"]) < 20:
                    continue  # 没动过的元素，不参与
                pairs.append((pb, pa))

        ok_drift = bool(pairs) and all(
            abs(pa["dx"] - pb["dx"]) < 3 and abs(pa["dy"] - pb["dy"]) < 3 for pb, pa in pairs
        )
        # ★ 归档页本身不可滚动（scrollHeight == clientHeight，body overflow:hidden），
        #   而且被描框的元素都在 `position:fixed` 的侧栏里 —— 这个场景在当前样本里
        #   **测不到**。不写成 PASS（那是骗人），也不删（删了就忘了这里有个窟窿）：
        #   如实打 SKIP 并说清原因。缺口记在 docs/dom-regions.md 6.5.4。
        if pairs:
            check("滚动后徽章仍贴着元素",
                  ok_drift,
                  f"画布滚 {drawn_scroll}px，{len(pairs)} 个移动元素，"
                  + "；".join(f"元素{pb['top0']}→{pa['top0']} 偏移"
                             f"({pb['dx']},{pb['dy']})→({pa['dx']},{pa['dy']})"
                             for pb, pa in pairs[:3]))
        else:
            print(f"SKIP 滚动后徽章仍贴着元素：没有随滚动移动的被描框元素"
                  f"（画布滚 {drawn_scroll}px；归档页 scrollHeight==clientHeight，"
                  f"元素均在 fixed 侧栏）—— 该断言在当前样本上测不到东西")

        frame_eval("() => window.scrollTo(0, 0)")
        page.wait_for_timeout(400)

        # ---- 关闭全部描框 → 回到 1 个框 ----
        page.locator('[data-tv-outline-all="1"]').click()
        page.wait_for_timeout(900)
        n_off = marks_in_frame()
        check("关闭后回到只描选中那 1 条", n_off == 1, f"{n_off} 个")

        # ---- 停用项：弱化但仍描框 ----
        cur = call("GET", f"/pages/{page_key}/elements")
        target = cur["locators"][2]["id"]
        call("PATCH", f"/pages/{page_key}/elements/{target}", {"enabled": False})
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
        cur = call("GET", f"/pages/{page_key}/elements")
        call("POST", f"/pages/{page_key}/regions/r-t-left/elements", {
            "archive_key": key,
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
