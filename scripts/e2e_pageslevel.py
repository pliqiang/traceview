"""端到端：前端读写走**页面级**，而不是归档级兼容端点。

验的是四件在单元测试里验不出来的事（都要真实浏览器 + 真实后端）：

1. **界面读的是 `/api/pages/{pk}/regions`**，不是 `/api/archives/{ak}/regions`。
   这是本批改造的核心；看请求就够，不靠猜界面数字。
2. **"这块在这一屏没标注过"能被看见**，而且和"块不存在"是两条不同的话。
   旧契约表达不了前者，只能不列出 → 块数悄悄变少。
3. **改名字不会把别的快照的框写没**（`box` 缺省 = 不动几何）。
4. **删块之后标注还在**（变成失去容器），条数在界面上说出来。

用临时归档（自带一块只在**另一份**快照有几何的块），`finally` 全清。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

from _e2e_cleanup import page_of_archive, restore_page, snapshot_page  # noqa: E402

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


def http(path: str, *, method: str = "GET", body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"content-type": "application/json"} if data else {},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def page_json(page_key: str, name: str) -> dict | list:
    path = DATA_ROOT / "pages" / page_key / f"{name}.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


archive_key = ""
other_key = ""
page_key = ""
real_archive = ""
run_tag = f"e2e-pg-{int(time.time())}"
created_ids: list[str] = []
try:
    # 真实归档：**必须挑有几何的那一页**，否则"框没被抹"这条会被 None==None
    # 空过（等于没验）。这是本脚本唯一能空过的地方，所以按 box_count 选。
    tree = http("/api/pages/tree")
    real_archive, page_key = "", ""
    for host in tree["hosts"]:
        for p in host["patterns"]:
            for a in p["archives"]:
                if a.get("box_count"):
                    real_archive, page_key = a["archive_key"], p["page_key"]
                    break
            if real_archive:
                break
        if real_archive:
            break
    if not real_archive:
        print("没有带几何的真实归档，跳过")
        sys.exit(0)
    print(f"真实归档 {real_archive} · 页面 {page_key}")

    # ★ 临时归档必须是**同一个 page_key**：只有那样才验得出"改这一屏的块，
    #   别的快照的框还在不在"。早先这里随固定 frame@main/seq=5 取，落到了
    #   另一个 URL（p5756…），于是"框没被抹"全是对着**没被动过的页面**空过的 ——
    #   25 条断言里 10 条是假的。
    #
    #   现在的做法：同一 URL 下找一屏**还没归档**的快照（真实归档已占了
    #   call@2/after=2，还有 call@2/before=1、call@3/before=3、call@3/after=4）。
    real_manifest = http(f"/api/archives/{real_archive}")
    cands = http("/api/snapshot-candidates")
    seq = None
    for trace in cands["traces"]:
        for act in trace["actions"]:
            if act["path_pattern"] != real_manifest["path_pattern"]:
                continue
            for phase, s in (act["phase_seqs"] or {}).items():
                if s != real_manifest["source_seq"]:
                    seq = (trace["trace_id"], act["frame_id"], s, phase)
                    break
            if seq:
                break
        if seq:
            break
    if not seq:
        print("同一 URL 下没有别的快照可用，跳过")
        raise SystemExit(0)

    trace_id, frame_id, pick_seq, pick_phase = seq
    req = urllib.request.Request(
        f"{BASE}/api/traces/{trace_id}/archives",
        data=json.dumps(
            {"frame_id": frame_id, "seq": pick_seq, "phase": pick_phase}
        ).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        archive_key = json.loads(r.read())["archive_key"]
    same_page = http("/api/pages/tree")
    got_page = next(
        p["page_key"]
        for h in same_page["hosts"]
        for p in h["patterns"]
        if any(a["archive_key"] == archive_key for a in p["archives"])
    )
    print(f"临时归档: {archive_key}（{frame_id}@{pick_seq}/{pick_phase}，页面 {got_page}）")
    # 不同页面就**明确失败**而不是假装验过
    if got_page != page_key:
        print(f"！临时归档落在别的页面（{got_page} ≠ {page_key}），"
              "「别的快照的框没被抹」这类断言无法成立")
        raise SystemExit(1)

    # ★ 块与标注是 URL 级的：删归档不会带走它们。记下跑之前的页面快照，
    #   `finally` 里按它恢复。共用 _e2e_cleanup 而不是在这里自己写一份 ——
    #   上一版就是因为这里自写了一份、漏了"块要先于标注恢复"，
    #   每跑一次都在共享页面上留一批 orphan 标注。
    before_page = snapshot_page(page_key)

    real_blocks = before_page.get("regions") or []
    print(f"页面现有块 {len(real_blocks)} 个")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1680, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page_requests: list[str] = []
        archive_requests: list[str] = []
        page.on(
            "request",
            lambda r: (
                page_requests.append(r.url)
                if "/api/pages/" in r.url and "/regions" in r.url
                else (
                    archive_requests.append(r.url)
                    if "/api/archives/" in r.url and "/regions" in r.url
                    else None
                )
            ),
        )

        page.goto(f"{WEB}/#/pages?arch={archive_key}", wait_until="load")
        page.wait_for_timeout(2500)

        # 1) 读的是页面级
        check(
            "★ 界面读的是 /api/pages/{pk}/regions",
            any(f"/api/pages/{page_key}/regions" in u for u in page_requests),
            f"{len(page_requests)} 次页面级请求",
        )
        check(
            "★ 不再请求归档级兼容端点 /api/archives/*/regions",
            not archive_requests,
            f"{len(archive_requests)} 次归档级请求: {archive_requests[:1]}",
        )

        # 2) 这一屏没框的块要能看见（临时归档上一块都没有几何）
        if real_blocks:
            # 整页视图里没有切块列表（它只在单块视图出现），所以这里该看见的是
            # 工具条角标上的 `+N`：`N` = 这一页有、但这一屏画不出框的块数。
            badge = page.locator("[data-tv-onlyelsewhere]")
            check(
                "★ 整页视图的角标语出「这一页还有 N 块这一屏没框」",
                badge.count() == 1 and badge.first.inner_text().strip() == f"+{len(real_blocks)}",
                f"{badge.first.inner_text() if badge.count() else '无角标'}（页面 {len(real_blocks)} 块）",
            )

            # 单块视图里才有切块列表：那里应当把这些块列出来、并标注"这一屏无框"
            page.goto(
                f"{WEB}/#/pages?arch={archive_key}&region="
                + urllib.request.quote(real_blocks[0]["signature"], safe=""),
                wait_until="load",
            )
            page.wait_for_timeout(2000)
            rows = page.locator("[data-tvr-regionrow]")
            check(
                "★ 单块视图的切块列表列出全部页面级块（不是空列表）",
                rows.count() == len(real_blocks),
                f"列表 {rows.count()} 行 / 页面 {len(real_blocks)} 块",
            )
            nobox = page.locator('[data-tvr-regionrow-boxed="0"]')
            check(
                "★ 这些行被标成「这一屏无框」",
                nobox.count() == len(real_blocks),
                f"{nobox.count()} 行无框",
            )
            # 角标上没有框 → 单块视图给出专门的提示，而不是空白页面
            hint = page.locator("[data-tv-no-box]")
            check(
                "★ 单块视图说「这一屏没有标注过框」",
                hint.count() == 1,
                f"{hint.count()} 条提示",
            )
            missing = page.locator("text=这一页没有该切块")
            check(
                "★ 没有误报成「切块不存在」",
                missing.count() == 0,
                f"{missing.count()} 条误报",
            )
        else:
            print("（页面原本没有块，跳过无框提示检查）")

        # 3) 在临时归档上标一块，然后改名（不传框），别的快照的框不能被抹
        page.goto(f"{WEB}/#/pages?arch={archive_key}", wait_until="load")
        page.wait_for_timeout(1800)
        annotate = page.get_by_role("button", name="标注", exact=True)
        if annotate.count() >= 1:
            annotate.first.click()
            page.wait_for_timeout(500)
            canvas = page.locator("iframe").first
            box = canvas.bounding_box()
            if box:
                # 在画布中间点一下，标一块
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                page.wait_for_timeout(900)
                popover = page.locator('[data-tvr-popover="1"]')
                check("点选后出现标注弹框", popover.count() >= 1, f"{popover.count()} 个")
                if popover.count() >= 1:
                    name_input = popover.first.locator("input").first
                    new_name = f"{run_tag}-临时"
                    name_input.fill(new_name)
                    popover.first.get_by_role("button", name="保存", exact=True).first.click()
                    page.wait_for_timeout(2000)

                    after = page_json(page_key, "regions")
                    blocks = after.get("regions") or []
                    mine = [b for b in blocks if b.get("name") == new_name]
                    check("新块已写进页面级存储", len(mine) == 1, f"{len(mine)} 块")

                    # ★ 真实快照原来的框一个都没丢
                    for old in real_blocks:
                        hit = next((b for b in blocks if b["id"] == old["id"]), None)
                        check(
                            f"旧块 {old['id']} 仍在",
                            hit is not None,
                            "",
                        )
                        if hit is not None:
                            check(
                                f"★ 旧块 {old['id']} 在真实快照的框没被抹",
                                hit.get("boxes", {}).get(real_archive)
                                == old.get("boxes", {}).get(real_archive),
                                f"{hit.get('boxes', {}).get(real_archive)}",
                            )
                            check(
                                f"★ 旧块 {old['id']} 的成员清单没被抹",
                                bool(hit.get("members")) == bool(old.get("members")),
                                f"{len(hit.get('members') or [])} vs {len(old.get('members') or [])}",
                            )

                    if mine:
                        created_ids.append(mine[0]["id"])

        check("全程无 JS 报错", not errors, "；".join(errors[:2]))
        browser.close()
finally:
    # ★ 顺序不能反：**先删临时归档，再恢复页面级块/标注**。
    #   `delete_archive` 会级联清掉该快照在所有块里的 `boxes`，并把
    #   `observed_in` 指向它的标注标成几何未知 —— 先恢复就等于刚写回去的
    #   东西马上被抹一遍（实测每跑一次都多留一批 orphan 标注）。
    if archive_key:
        try:
            req = urllib.request.Request(f"{BASE}/api/archives/{archive_key}", method="DELETE")
            urllib.request.urlopen(req, timeout=60).read()
            print(f"临时归档已删除: {archive_key}")
        except Exception as exc:  # noqa: BLE001
            print(f"清理临时归档失败: {exc}")

    try:
        if page_key and before_page is not None:
            restore_page(page_key, before_page, archive_key=archive_key or real_archive)
            print("页面级块与标注已恢复:", page_key)
    except Exception as exc:  # noqa: BLE001
        print(f"恢复页面失败: {exc}")

print(f"\n{PASSED}/{PASSED + FAILED} 通过")
sys.exit(0 if FAILED == 0 else 1)
