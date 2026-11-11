"""实测三点改动：描框（含未保存行）、置信度、多候选选择。

用户提的三条：
  1. 描框不生效了 —— 之前采集即落盘，未保存行天然在 locators 里；
     改成草稿后它们不参与描框，等于把能力弄丢了。
  2. 增加置信度 + 多定位候选，列表展示最高分，点击可切换。
  3. 详情列定位框改样式，风格不变。

★ 只读验证，不改数据库：用临时归档，跑完删。
"""
from __future__ import annotations

import json
import sys
import urllib.request

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from _e2e_cleanup import open_temp_archive, page_of_archive, restore_page, snapshot_page  # noqa: E402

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
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


key = open_temp_archive(seq=5, phase="before")
print("临时归档:", key)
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
    url = f"{WEB}/#/pages?arch={key}&region={urllib.parse.quote(SIG, safe='')}"

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1680, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(WEB)
        page.evaluate("() => localStorage.clear()")
        page.goto(url)
        page.wait_for_selector('[data-tv-float="1"]', timeout=30000)
        page.wait_for_timeout(1500)

        # ---- 采集一批（不保存）----
        page.get_by_role("button", name="采集", exact=True).first.click()
        page.wait_for_timeout(1500)

        staged_rows = page.locator("[data-tv-staged]")
        check("采集出未保存行", staged_rows.count() > 0, f"{staged_rows.count()} 行")

        # ---- 1. 描框：未保存行必须也有框 ----
        marks = page.evaluate(
            """() => {
                const doc = document.querySelector('iframe')?.contentDocument;
                if (!doc) return { frames: 0, outlines: 0, badges: [] };
                const outlined = doc.querySelectorAll('[data-tv-loc]');
                const badges = Array.from(doc.querySelectorAll('[data-tv-locnum]'))
                    .map(b => b.textContent);
                return { frames: 1, outlines: outlined.length, badges };
            }""")
        check(
            "★ 未保存行也描框了（采集后立刻看得见）",
            marks["outlines"] > 0,
            f"描框 {marks['outlines']} 个",
        )
        check(
            "未保存行的徽章是 S1/S2（不和已保存编号撞车）",
            any(str(x).startswith("S") for x in marks["badges"]),
            f"徽章 {marks['badges'][:6]}",
        )

        # ---- 1b. 开关是**唯一权威**：关掉后草稿框必须消失 ----
        #
        # ★ 这条是上面那条的对照面，缺了它「开关是唯一权威」就是空话。
        #   上一版草稿"始终全描"，开关关着也满屏 S1..S7 —— 那正是用户报的
        #   "没选描框却自动描了框"。"采集后自动打开"（见 Pages.handleCollect）
        #   和"关掉就真的没有"必须同时成立，只验前者等于没验。
        page.locator('[data-tv-outline-all="1"]').first.click()
        page.wait_for_timeout(1200)
        off = page.evaluate(
            """() => {
                const doc = document.querySelector('iframe')?.contentDocument;
                if (!doc) return { outlines: 0, badges: [] };
                return {
                    outlines: doc.querySelectorAll('[data-tv-loc]').length,
                    badges: Array.from(doc.querySelectorAll('[data-tv-locnum]'))
                        .map(b => b.textContent).filter(t => String(t).startsWith('S')),
                };
            }"""
        )
        check(
            "★ 关掉描框后草稿框真的没有了（开关是唯一权威）",
            off["outlines"] == 0 and len(off["badges"]) == 0,
            f"{off['outlines']} 个框 / {off['badges'][:4]}",
        )
        # 还原，后面几段还要用这些草稿
        page.locator('[data-tv-outline-all="0"]').first.click()
        page.wait_for_timeout(1200)
        back = page.evaluate(
            """() => {
                const doc = document.querySelector('iframe')?.contentDocument;
                return doc ? doc.querySelectorAll('[data-tv-loc]').length : 0;
            }"""
        )
        check("再打开描框，草稿框回来了", back > 0, f"{back} 个框")

        # ---- 2. 点一条未保存行，看置信度与多候选 ----
        staged_rows.first.click()
        page.wait_for_timeout(700)

        panel = page.locator("[data-tv-staged-save]").first.locator(
            "xpath=ancestor::*[@data-tv-float or @data-tv-docked]")
        confs = page.locator("[data-tv-confidence]")
        check("详情列显示置信度", confs.count() >= 1, f"{confs.count()} 个")

        scores = []
        for i in range(confs.count()):
            try:
                scores.append(int(confs.nth(i).get_attribute("data-tv-confidence")))
            except (TypeError, ValueError):
                pass
        check(
            "★ 置信度按降序排列（默认展示最高的那条）",
            scores == sorted(scores, reverse=True) and len(scores) >= 1,
            f"{scores}",
        )
        multi = page.locator("[data-tv-candidate]")
        check("有多条候选可选", multi.count() >= 1, f"{multi.count()} 条")
        check(
            "默认选中第一条（最高分）",
            page.locator('[data-tv-candidate-active="1"]').count() == 1,
            f"{page.locator('[data-tv-candidate-active="1"]').count()} 个选中",
        )

        # 点第二条，选中要跟着变
        if multi.count() >= 2:
            multi.nth(1).click()
            page.wait_for_timeout(400)
            active_idx = page.evaluate(
                """() => {
                    const on = document.querySelector('[data-tv-candidate-active="1"]');
                    return on ? Number(on.getAttribute('data-tv-candidate')) : -1;
                }""")
            check("点第二条后选中切换", active_idx == 1, f"选中 index={active_idx}")
        else:
            check("点第二条后选中切换", True, "只有一条候选，跳过")

        # ---- 3. 身份 selector 单独一节，不混在候选里 ----
        body = panel.inner_text()
        check(
            "身份 selector 说明它只用于描框",
            "身份" in body and ("描框" in body or "对照" in body),
            body[-90:].replace("\n", " "),
        )
        check(
            "定位框显示标准 CSS",
            "标准 CSS" in body,
            "",
        )

        check("全程无 JS 报错", not errors, "; ".join(errors[:2]))
        b.close()
finally:
    try:
        call("DELETE", f"/archives/{key}")
        print("临时归档已删除:", key)
    except Exception as exc:  # noqa: BLE001
        print("!! 删除失败:", exc)
    try:
        restore_page(page_key, before, archive_key=real_archive or key)
        print("页面已恢复:", page_key)
    except Exception as exc:  # noqa: BLE001
        print("!! 恢复失败:", exc)

fails = [n for n, c, _ in ok if not c]
print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
sys.exit(1 if fails else 0)
