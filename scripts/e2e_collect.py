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

        pending = page.locator("[data-tv-collect-pending]")
        check("界面显示未保存草稿", pending.count() == 1, f"{pending.count()} 个")

        save = page.locator("[data-tv-collect-save]")
        check("没填名字时不出现「保存」", save.count() == 0, f"{save.count()} 个")

        # 给第一条起名字
        name_input = page.locator("[data-tv-collect-name]").first
        check("草稿行可填名字", name_input.count() >= 1, f"{name_input.count()} 个")
        name_input.fill(run_tag)
        page.wait_for_timeout(400)

        save2 = page.locator("[data-tv-collect-save]")
        check("填了名字后出现「保存」", save2.count() == 1, f"{save2.count()} 个")
        save2.first.click()
        page.wait_for_timeout(2500)

        saved = read_locators(page_key)
        touched = [l for l in saved if l.get("updated_at", "") >= run_start]
        mine = [l for l in saved if l.get("name") == run_tag]

        check("保存的那条带上了名字", len(mine) == 1, f"{len(mine)} 条")
        check(
            "★ 本次只写了 1 条（其余草稿没落盘）",
            len(touched) == 1,
            f"{len(touched)} 条被写",
        )
        check(
            "写进去的就是填了名字的那条",
            len(touched) == 1 and len(mine) == 1 and touched[0]["id"] == mine[0]["id"],
            f"{[t['id'] for t in touched]} vs {[m['id'] for m in mine]}",
        )
        check(
            "没有留下空名字的新条目",
            all(l.get("name") for l in touched),
            f"空名字 {sum(1 for l in touched if not l.get('name'))} 条",
        )
        # 本轮之前的条目一条没少（没误删别人的数据）
        check(
            "既有标注一条没少",
            before_ids <= {l["id"] for l in saved},
            f"{len(before_ids)} → {len({l['id'] for l in saved})}",
        )

        check("全程无 JS 报错", not errors, "；".join(errors[:2]))
        browser.close()
finally:
    # ★ 清掉本轮自己写进去的那条标注。
    #   页面级标注跨归档共享，不清理的话每跑一次就多一条 e2e-* 垃圾，
    #   而它们会一直挂在真实归档那个 page_key 上。
    if tagged:
        try:
            for loc in read_locators(page_key):
                if loc.get("name") == run_tag:
                    r = urllib.request.Request(
                        f"{BASE}/api/pages/{page_key}/elements/{loc['id']}",
                        method="DELETE",
                    )
                    urllib.request.urlopen(r, timeout=60).read()
                    print(f"清理本轮标注: {loc['id']}")
        except Exception as exc:  # noqa: BLE001
            print(f"清理本轮标注失败: {exc}")

    if archive_key:
        try:
            r = urllib.request.Request(f"{BASE}/api/archives/{archive_key}", method="DELETE")
            urllib.request.urlopen(r, timeout=60).read()
            print(f"临时归档已删除: {archive_key}")
        except Exception as exc:  # noqa: BLE001
            print(f"清理失败（需手工删）: {archive_key} {exc}")

print(f"\n{PASSED}/{PASSED + FAILED} 通过")
sys.exit(0 if FAILED == 0 else 1)
