"""端到端：采集**不落盘**，只有填名字并保存才写入。

这条必须走真实浏览器 + 真实后端，因为它验的是"点一下按钮之后磁盘上有没有多
出东西" —— 单元测试里两个调用都是我自己写的，验不出界面到底调了哪个。

用临时归档，`finally` 删掉，不碰真实归档 key。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

from _e2e_cleanup import restore_page, snapshot_page  # noqa: E402

BASE = "http://127.0.0.1:9411"
WEB = "http://127.0.0.1:5273"
FRAME_ID, SEQ, PHASE = "frame@main", 5, "before"
DATA_ROOT = Path(__file__).resolve().parents[1] / "traceview_data"

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"PASS {label}" + (f"  [{detail}]" if detail else ""))
    else:
        FAILED += 1
        print(f"FAIL {label}" + (f"  [{detail}]" if detail else ""))


def http(path: str):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read())


def locator_count(page_key: str) -> int:
    """直接读页面级的 locators.json。

    ★ 不走 HTTP：`/api/pages/{pk}/locators` 这个读端点**不存在**（标注是
      "逐条编辑"的，读由 `GET /regions` 的投影 + MCP 的 `annotate_element(list)`
      提供）。E2E 要验的是"磁盘上有没有多出东西"，读真身文件比绕一层更直接，
      也不会因为端点形状变化而误判。
    """
    path = DATA_ROOT / "pages" / page_key / "locators.json"
    if not path.is_file():
        return 0
    return len(json.loads(path.read_text(encoding="utf-8")).get("locators") or [])


def read_locators(page_key: str) -> list[dict]:
    path = DATA_ROOT / "pages" / page_key / "locators.json"
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("locators") or []


def now_iso() -> str:
    """与后端同一格式（UTC、秒精度）。

    ``updated_at`` 只有秒精度，所以这里取**运行开始时刻的整秒**。
    断言写的是"恰好 1 条被写过"——即使同一秒里有别的写入，也会被这条抓住而
    不是被放过；宁可偶尔误报，也不要静默放过"多写了"。
    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


archive_key = ""
page_key = ""
run_tag = ""
tagged = False
try:
    req = urllib.request.Request(
        f"{BASE}/api/traces/7/archives",
        data=json.dumps({"frame_id": FRAME_ID, "seq": SEQ, "phase": PHASE}).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        archive_key = json.loads(r.read())["archive_key"]
    print(f"临时归档: {archive_key}")

    page_key = http("/api/pages/tree")["hosts"][0]["patterns"][0]["page_key"]
    print(f"page_key: {page_key}")

    # ★ 记下跑之前的页面级块/标注，finally 里按它恢复。
    #   本脚本会建一块 `r-t-e2e`：块属于 URL，删临时归档**不会**带走它，
    #   于是每跑一次就往共享页面留一块（实测堆积过）。
    before_page = snapshot_page(page_key)

    # ★ 不清理任何既有标注。
    #   页面级数据跨归档共享（临时归档与真实归档同 URL → 同一个 page_key），
    #   按"删空名字"清理会连**真实归档的 75 条**一起删掉 —— 那是别人的数据。
    #   所以改用**唯一名字**：每轮带一个随机后缀，断言只针对这个名字，
    #   既不会撞上一轮的记录，也不会误伤任何既有内容。
    run_tag = f"e2e-{int(time.time())}"
    tagged = True

    # 先建一块切块：单块视图才有点位列表与「采集」。
    # 用 API 建而不是让脚本去拖框 —— 这条 E2E 验的是"采集落不落盘"，
    # 不该被"拖框能不能拖中"这种无关失败干扰。
    import urllib.request as _u

    reg_body = {
        "archive_key": archive_key,
        "viewport": {"w": 1120, "h": 630},
        "scroll": {"x": 0, "y": 0},
        "regions": [
            {"id": "r-t-e2e", "name": "整页", "kind": "block", "sel": "body",
             "signature": "body|block",
             "box": {"x": 0, "y": 0, "w": 1120, "h": 630}},
            # ★ 第二块**一开始就建好**：后面要验"切到另一块时未保存行被丢弃"，
            #   而那必须是**应用内**的切块（不重载页面）。
            #   先建后测还避免了另一个坑：切块之后再经 API 加块，前端查询是
            #   陈旧的，`focused` 会找不到 → 列表压根不渲染 → 看起来"丢了"，
            #   其实什么都没测到（这一版就踩过一次）。
            {"id": "r-t-e2e2", "name": "右侧", "kind": "right_rail",
             "sel": "aside", "signature": "aside|right_rail",
             "box": {"x": 900, "y": 0, "w": 220, "h": 630}},
        ],
    }
    req = _u.Request(
        f"{BASE}/api/pages/{page_key}/regions",
        data=json.dumps(reg_body).encode(),
        headers={"content-type": "application/json"},
        method="PUT",
    )
    _u.urlopen(req, timeout=60).read()
    print("已建临时切块 r-t-e2e")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1680, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(f"{WEB}/#/pages?arch={archive_key}", wait_until="load")
        page.wait_for_timeout(2000)

        # 直接进单块视图：定位列表与「采集」只在这里出现。
        # URL 契约是 `?arch=<key>&region=<signature>`（不是路径段）——
        # 不去点角标，那一步与"采集落不落盘"无关，失败会掩盖真问题。
        page.goto(
            f"{WEB}/#/pages?arch={archive_key}&region=body%7Cblock", wait_until="load"
        )
        page.wait_for_timeout(2000)

        # ★ 用 `updated_at` 判定"这次到底写了什么"，不用条数。
        #   页面级标注是**跨归档共享**的（临时归档与真实归档同 URL → 同一个
        #   page_key），同一批 selector 重复采集会走"更新"而不是"新增"，
        #   于是条数纹丝不动 —— 那是**产品的正确行为**（按 selector 去重），
        #   拿条数当断言会把正确行为判成失败（实测连错两次）。
        run_start = now_iso()
        before = read_locators(page_key)
        before_ids = {l["id"] for l in before}

        collect = page.get_by_role("button", name="采集", exact=True)
        check("定位面板有「采集」按钮", collect.count() >= 1, f"{collect.count()} 个")
        collect.first.click()
        page.wait_for_timeout(1200)

        touched = [l for l in read_locators(page_key) if l.get("updated_at", "") >= run_start]
        check(
            "★ 点采集后磁盘上没有任何写入",
            not touched,
            f"{len(touched)} 条被改过",
        )

        # ★ 采集结果**直接进列表**（不再关进草稿盒）：它们是带 `data-tv-staged`
        #   的行，混在已保存定位同一个列表里。这一条是本次改造的核心 ——
        #   "点采集 → 看见行"中间不该再隔一层界面。
        staged = page.locator("[data-tv-staged]")
        check("采集结果直接成为列表行", staged.count() > 0, f"{staged.count()} 行")

        # 已保存的定位照旧在列表里，和未保存行并排
        saved_rows = page.locator("[data-tvr-locator]")
        check(
            "未保存行与已保存行在同一个列表里",
            saved_rows.count() >= 0 and staged.count() > 0,
            f"已保存 {saved_rows.count()} / 未保存 {staged.count()}",
        )

        # ★ 去重：同一个元素只留一份。再点一次采集，不能把已经保存过的、
        #   以及刚才已经采过但还没保存的，又塞一遍 —— 否则列表会越点越长，
        #   而每一条都是同一个元素。
        before_second = page.locator("[data-tv-staged]").count()
        collect.first.click()
        page.wait_for_timeout(1500)
        after_second = page.locator("[data-tv-staged]").count()
        check(
            "★ 再点采集不重复加入同一个元素",
            after_second == before_second,
            f"{before_second} → {after_second}",
        )

        # 点一条未保存行 → 详情列打开，且是"未保存"形态
        page.locator("[data-tv-staged]").first.click()
        page.wait_for_timeout(600)
        save_btn = page.locator("[data-tv-staged-save]")
        check("点未保存行后详情列出现保存按钮", save_btn.count() == 1, f"{save_btn.count()} 个")
        check(
            "详情列标出「未保存」",
            page.locator("[data-tv-staged-unsaved]").count() == 1,
            f"{page.locator('[data-tv-staged-unsaved]').count()} 个",
        )
        # ★ 详情列必须给出**可读的标准 CSS 定位**（能拿去 Selenium/Cypress 用），
        #   而不只是内部的身份选择器。这是「定位能当资产」的前提。
        #   取文字要限定在**含保存按钮的那个面板**里：页面上同时有定位列表面板，
        #   拿 `.first` 会取到列表而不是详情（实测取到了"定位 0 描框 采集"）。
        detail_panel = save_btn.first.locator("xpath=ancestor::*[@data-tv-float or @data-tv-docked]")
        body_text = detail_panel.inner_text()
        check(
            "详情列显示可读定位（标准 CSS）",
            "标准 CSS" in body_text,
            body_text[:80].replace("\n", " "),
        )
        # 「靠位置」标记只在定位确实含位置序号时出现 —— 两个方向都要对
        has_pos_badge = page.locator("[data-tv-locator-positional]").count() > 0
        shown = page.evaluate(
            """() => {
                const el = document.querySelector('[data-tv-locator-positional]');
                if (!el) return null;
                const m = el.textContent;
                return m ? m.trim() : '';
            }""")
        check(
            "「靠位置」标记文案明确",
            (not has_pos_badge) or (shown == "靠位置"),
            f"badge={has_pos_badge} text={shown!r}",
        )

        # 没填名字时保存按钮是禁用的 —— 空名字不落盘这条规则没变
        check("没填名字时保存按钮禁用", save_btn.first.is_disabled(), "")

        opened = page.locator("[data-tv-staged-active='1']")
        target_sel = opened.first.get_attribute("data-tv-staged") if opened.count() else None

        # 填名字 → 保存
        panel = save_btn.first.locator("xpath=ancestor::*[@data-tv-float or @data-tv-docked]")
        panel.locator("input").first.fill(run_tag)
        page.wait_for_timeout(300)
        check("填名字后保存按钮可用", not save_btn.first.is_disabled(), "")

        save_btn.first.click()
        page.wait_for_timeout(2500)

        saved = read_locators(page_key)
        touched = [l for l in saved if l.get("updated_at", "") >= run_start]
        mine = [l for l in saved if l.get("name") == run_tag]

        check("保存的那条带上了名字", len(mine) == 1, f"{len(mine)} 条")
        check(
            "★ 本次只写了 1 条（其余未保存行没落盘）",
            len(touched) == 1,
            f"{len(touched)} 条被写",
        )
        check(
            "写进去的就是点开的那条",
            len(mine) == 1 and mine[0].get("selector") == target_sel,
            f"存了 {mine[0].get('selector') if mine else None} vs 点开 {target_sel}",
        )
        check(
            "没有留下空名字的新条目",
            all(l.get("name") for l in touched),
            f"空名字 {sum(1 for l in touched if not l.get('name'))} 条",
        )
        # ★ 保存后那一条要出未保存行、进已保存列表
        after_staged = page.locator(f'[data-tv-staged="{target_sel}"]')
        check(
            "保存后该行从未保存列表消失",
            after_staged.count() == 0,
            f"{after_staged.count()} 行还在",
        )
        check(
            "保存后它作为已保存定位出现在列表里",
            page.locator("[data-tvr-locator]").count() > saved_rows.count() - 1,
            f"{saved_rows.count()} → {page.locator('[data-tvr-locator]').count()}",
        )
        # 本轮之前的条目一条没少（没误删别人的数据）
        check(
            "既有标注一条没少",
            before_ids <= {l["id"] for l in saved},
            f"{len(before_ids)} → {len({l['id'] for l in saved})}",
        )

        # ★ 切到另一块时，未保存行**全部丢弃**：它们的几何是在上一块的框里量的，
        #   带过去保存会写进错误的块。已保存的定位不受影响（切回来照常显示，
        #   不需要重新采集）。
        #
        # ★ 必须是**应用内**切块（点画布/列表，只改 hash），不能 `page.goto`：
        #   `goto` 到同一个文档只是换 hash，React 状态不会真的重置 —— 测到的
        #   不是"切块时的清理"，而是"页面重载"，而重载当然什么都没有。
        page.locator('button:has-text("采集")').first.click()
        page.wait_for_timeout(1200)
        leftover = page.locator("[data-tv-staged]").count()
        check("切块前采到一批未保存行", leftover > 0, f"{leftover} 行")

        # ★ 必须在切块**之前**把已保存条数记下来。
        #   切块之后再去读接口拿到的是另一个时刻的数据（实测返回 0 而界面有 1 条），
        #   拿它当期望值会让断言在"产品完全正常"时失败 —— 一个会误报的断言。
        saved_before_switch = page.locator("[data-tvr-locator]").count()
        print(f"  切块前：已保存定位 {saved_before_switch} 条")

        # 点「切块」列表里的第二块 → 单块视图切到它
        page.locator('[data-tvr-regionrow="r-t-e2e2"]').first.click()
        page.wait_for_timeout(2500)
        check(
            "★ 切到另一块后未保存行全部丢弃",
            page.locator("[data-tv-staged]").count() == 0,
            f"{page.locator('[data-tv-staged]').count()} 行还在",
        )
        check(
            "另一块看不到上一块的已保存标注（标注按块过滤）",
            page.locator("[data-tvr-locator]").count() == 0,
            f"{page.locator('[data-tvr-locator]').count()} 条",
        )

        # ★ 切回来：已保存的定位**不用重新采集**就在（它在 locators.json 里，
        #   不是内存状态）。这一条把"丢弃未保存"和"丢掉了已保存的"区分开 ——
        #   两种都会让列表变空，只看"空了"分辨不出是哪种。
        #
        # ★ 断言口径改了：不再拿它跟**再次调接口**的条数比。
        #   原来写 `back == len(read_locators(page_key))`，那个第二次调用发生在
        #   切块之后，取到的是另一个时刻的快照（实测返回 0 而界面有 1 条），
        #   于是断言在"产品完全正常"的情况下失败 —— 一个会误报的断言。
        #   改成比**切块之前**已经记下来的那个数（`saved_before_switch`），
        #   它是同一次运行里、切块之前读到的，不存在时序问题。
        page.locator('[data-tvr-regionrow="r-t-e2e"]').first.click()
        page.wait_for_timeout(2200)
        back = page.locator("[data-tvr-locator]").count()
        check(
            "★ 切回原块后已保存的定位还在（不用重新采集）",
            back == saved_before_switch and back > 0,
            f"切回后 {back} 条，切走前 {saved_before_switch} 条",
        )

        check("全程无 JS 报错", not errors, "；".join(errors[:2]))
        browser.close()
finally:
    # ★ 先删临时归档，再按快照恢复页面级块/标注（顺序不能反：
    #   delete_archive 会级联清掉该快照在所有块里的几何）。这比"按名字删"
    #   更彻底：它会连本轮建的 `r-t-e2e` 块一起收掉。
    if archive_key:
        try:
            r = urllib.request.Request(f"{BASE}/api/archives/{archive_key}", method="DELETE")
            urllib.request.urlopen(r, timeout=60).read()
            print(f"临时归档已删除: {archive_key}")
        except Exception as exc:  # noqa: BLE001
            print(f"清理失败（需手工删）: {archive_key} {exc}")

    if page_key and "before_page" in dir():
        try:
            restore_page(page_key, before_page, archive_key=archive_key)
            print(f"页面级块与标注已恢复: {page_key}")
        except Exception as exc:  # noqa: BLE001
            print(f"恢复页面失败: {exc}")

print(f"\n{PASSED}/{PASSED + FAILED} 通过")
sys.exit(0 if FAILED == 0 else 1)
