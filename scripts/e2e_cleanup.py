"""回归：切块视图 → 返回整页，定位描框和编号必须被擦掉，区域外框必须还在。

★ 这是真实 bug：描框是**注入 iframe 文档**的属性和节点，退出切块视图只是
  把 `LocatorOutline` 从 React 树上摘掉，iframe 里的框一个都不会少 ——
  于是定位框盖在页面上，和区域外框叠成一片，看起来像"区域框坏了"。
★ 隔离规则：只用临时归档；`finally` 里删掉它；不出现任何真实归档 key。
"""
import json
import sys
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright
from _collect_helpers import collect_and_save  # noqa: E402
from _e2e_cleanup import open_temp_archive, page_of_archive, restore_page, snapshot_page  # noqa: E402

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


key = open_temp_archive(seq=6, phase="before")
print("临时归档:", key)

page_key = page_of_archive(key)
before = snapshot_page(page_key)

# ★ 恢复几何必须落在**真身归档**上，不能落在临时归档：临时归档马上被 DELETE，
#   写进去的框会跟着级联清掉。
real_archive = next(
    (k for r in (before.get("regions") or []) for k in (r.get("boxes") or {})), ""
)

try:
    call("PUT", f"/pages/{page_key}/regions", {
        "archive_key": key,
        "viewport": {"w": 2048, "h": 1031}, "source": "manual",
        "regions": [
            {"id": "r-t-left", "name": "左侧导航", "kind": "left_rail",
             "signature": SIG, "sel": "#page-left",
             "box": {"x": 0, "y": 0, "w": 200, "h": 1031}},
            {"id": "r-t-right", "name": "右侧栏", "kind": "right_rail",
             "signature": "#page-right|right_rail", "sel": "#page-right",
             "box": {"x": 1600, "y": 0, "w": 448, "h": 1031}},
        ],
    })
    FOCUS = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}"
    WHOLE = f"{WEB}/#/pages?arch={key}"

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")
        page.goto(FOCUS)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1800)

        # 采集 + 开启全部描框
        #
        # ★ 采集**不落盘**（只有填名字并点「保存」才写）。原先这里只点一下
        #   「采集」就去断言描框，而描框读的是**已存**的标注 → 一条都没有。
        #   统一走 `collect_and_save`，别再各写一套。
        collect_and_save(page, name="cleanup", limit=8)
        # ★ 采集成功后 `Pages.handleCollect` 会**自动打开**描框，
        #   所以不能写死 `[data-tv-outline-all="0"]`（开关已经是 1，
        #   那个选择器永远等不到，直接超时）。
        #   读当前值，只在关着时才点 --- 和下面几处保持同一种写法。
        tg = page.locator("[data-tv-outline-all]").first
        if tg.get_attribute("data-tv-outline-all") == "0":
            tg.click()
        page.wait_for_timeout(1200)

        in_frame = """() => ({
            loc: document.querySelectorAll('[data-tv-loc]').length,
            num: document.querySelectorAll('[data-tv-locnum]').length,
            style: !!document.getElementById('tv-locator-mark'),
        })"""

        st_focus = page.frames[1].evaluate(in_frame)
        check("切块视图里确实有描框和编号",
              st_focus["loc"] > 5 and st_focus["num"] > 5, str(st_focus))

        # ---- 只关描框（应当清掉）----
        page.locator('[data-tv-outline-all="1"]').click()
        page.wait_for_timeout(900)
        # 关掉后只描选中那一条；先取消选中，再看是否清零
        page.locator('[data-tv-outline-all="0"]').click()  # 重新打开
        page.wait_for_timeout(900)

        # ---- 核心：返回整页 ----
        page.locator("button[title='返回整页（Esc）']").click()
        page.wait_for_timeout(1500)

        check("已回到整页视图", page.locator('[data-tv-float="1"]').count() == 0,
              f"浮动面板 {page.locator('[data-tv-float=\"1\"]').count()} 个")

        st_whole = page.frames[1].evaluate(in_frame)
        check("返回整页后定位描框已清空", st_whole["loc"] == 0, str(st_whole))
        check("返回整页后编号徽章已清空", st_whole["num"] == 0, str(st_whole))

        # ---- 区域外框必须仍然在（父窗口 DOM，不是注入的）----
        boxes = page.locator("[data-tvr-region]").count()
        check("区域外框仍然在", boxes == 2, f"{boxes} 个")

        # 区域框的样子要对：它用的是 `border`（不是 `outline`），
        # ★ 上一版这里读 `outlineWidth` 得到 0px 却判"通过"—— 量错了属性，
        #   等于没测。现在按真实实现读 border，并卡住"宽度 > 0 且颜色不是透明"。
        border = page.evaluate("""() => {
            const el = document.querySelector('[data-tvr-region]');
            if (!el) return null;
            const cs = getComputedStyle(el);
            return { width: cs.borderTopWidth, color: cs.borderTopColor,
                     style: cs.borderTopStyle };
          }""")
        check("区域框有可见描边（border 非 0）",
              border is not None
              and border["style"] != "none"
              and float((border["width"] or "0px").replace("px", "")) > 0
              and "rgba(0, 0, 0, 0)" not in (border["color"] or ""),
              str(border))

        # ---- 再回切块视图：描框要能重新出现（清理没把功能弄坏）----
        # ★ 用 force：整页视图里 iframe 盖在区域框上方，普通点击会被 iframe 拦下
        #   （标注态才让区域框可点）。这里只想验证"重新进切块后描框能再出现"。
        page.locator("[data-tvr-region]").first.click(force=True)
        page.wait_for_timeout(1200)
        back = page.frames[1].evaluate(in_frame)
        has_float = page.locator('[data-tv-float="1"]').count()
        print(f"  点区域框后：浮动面板 {has_float}，描框 {back}")

        # ---- 重新进入切块视图：描框要能再出现（清理不能把功能弄坏）----
        # ★ `page.goto(FOCUS)` 在 hash 相同时是 no-op（不重载），而 `page.reload()`
        #   会重载"当前的整页 URL"（没有 region），都进不了切块视图。
        #   所以先跳到别的路由、再跳回来 —— hash 真的变了，路由才真的走。
        page.goto(f"{WEB}/#/traces")
        page.wait_for_timeout(800)
        page.goto(FOCUS)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(2000)
        # ★ 开关状态记在 localStorage（`pages-outline-all`），重进后不一定是"关"，
        #   所以不能写死 `[data-tv-outline-all="0"]`。先读到当前值，只在关着时点开。
        toggle = page.locator("[data-tv-outline-all]").first
        if toggle.get_attribute("data-tv-outline-all") == "0":
            toggle.click()
            page.wait_for_timeout(1200)
        again = page.frames[1].evaluate(in_frame)
        check("重新进入切块视图描框正常", again["loc"] > 5 and again["num"] > 5, str(again))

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
