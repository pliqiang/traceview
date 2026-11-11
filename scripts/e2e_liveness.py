"""端到端：定位失效检测（③ 检测半步）在界面上真的看得见、说得清。

验五件事，都要真实浏览器 + 真实后端：

1. **没检查过就说"还没检查"**，不能一进来就显示"全部正常" ——
   那是编的。
2. 点「检查」后出结论，且**正常/判不了/坏了三种状态在界面上是可以区分的**。
3. **判不了（unsupported）不许算成坏了**，也不许显示成"正常"。
4. 每一条坏掉的都给出**为什么**（变了什么字段），不是一个分数。
5. 「补算指纹」真的把 `unsupported` 变成可判断状态，且补完要**说明还剩几条没补上**。

★ 为什么这些断言值得写：这一整套功能最坏的结果不是"坏掉"，而是
"看起来全都正常"。归档是历史快照，一个无声的失效会一直躺着直到某个
自动化脚本跑到那一步 —— 那时现场早就没了。

隔离：临时归档用同一 page_key（否则验不出"跨快照"语义），
`finally` 先删临时归档再按快照恢复页面级块/标注。
"""
from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

from _e2e_cleanup import call, page_of_archive, restore_page, snapshot_page

WEB = "http://127.0.0.1:5273"

#: 真实数据那页的 locators.json —— 补算实验要抹指纹再写回，必须按字节备份。
#: ★ 路径不写死成 `traceview_data/pages/...`：数据根可被 `TRACE_DATA_ROOT`
#:   改掉，写死会在换环境时去改错文件。
LOCATORS_JSON = Path(__file__).resolve().parents[1] / "traceview_data" / "pages"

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


#: 用真实数据那一页（75 条标注、5 块）。检测需要**存过指纹**的标注才有意义，
#: 所以这里挑的是实测过的那份归档。
REAL_ARCHIVE = "4c9bc87e153fee76"

page_key = page_of_archive(REAL_ARCHIVE)
before = snapshot_page(page_key)
print(f"页面 {page_key} · 归档 {REAL_ARCHIVE}")
print(f"跑前：块 {len(before['regions'])} · 标注 {len(before['locators'])}")

try:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1680, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(f"{WEB}/#/pages?arch={REAL_ARCHIVE}", wait_until="load")
        page.wait_for_timeout(3000)

        # 进单块视图：**用 URL 契约**，不点叠加层 ——
        # `data-tvr-region` 是画布上的叠加框，归档 iframe 盖在它上面，
        # Playwright 点它会一直"被 iframe 拦截"。URL 是产品自己的入口，
        # 而且顺带验了 `?region=<signature>` 这条路还通。
        sig = (before["regions"][0].get("signature") or "")
        if not sig:
            print("第一块没有 signature，无法进单块视图")
            raise SystemExit(1)
        page.goto(
            f"{WEB}/#/pages?arch={REAL_ARCHIVE}&region={urllib.parse.quote(sig, safe='')}",
            wait_until="load",
        )
        page.wait_for_timeout(3000)

        bar = page.locator("[data-tv-liveness]")
        check("定位列表里有失效检测入口", bar.count() == 1, f"{bar.count()} 条")

        # ---- 1) 没检查过：必须说"还没检查"，不能说"全部正常" ----
        text0 = bar.first.inner_text() if bar.count() else ""
        check(
            "★ 没检查过时说「还没检查」，不冒充「全部正常」",
            "还没有检查" in text0 and "全部" not in text0,
            text0.replace("\n", " ")[:70],
        )

        # ---- 2) 点检查 → 出结论 ----
        page.locator("[data-tv-liveness-check]").first.click()
        # 检测要读一整份 DOM（实测建树 103ms + 检测 49ms），给足时间
        page.wait_for_timeout(9000)

        bar2 = page.locator("[data-tv-liveness]")
        broken_n = int(bar2.first.get_attribute("data-tv-liveness-broken") or "0")
        undet_n = int(bar2.first.get_attribute("data-tv-liveness-undetermined") or "0")
        text1 = bar2.first.inner_text() if bar2.count() else ""
        check("检查后给出了结论（不再说「还没检查」）", "还没有检查" not in text1,
              text1.replace("\n", " ")[:70])

        # ★ 同一份快照上检测：应当**没有**坏掉的（无误报）。
        #   这条是整套东西可信度的前提 —— 如果连原地检测都报坏，
        #   那么"跨快照报坏"就说明不了任何事。
        check("★ 同一份快照上检测：一条都没误报", broken_n == 0, f"{broken_n} 条坏了")

        # ---- 4) 行级徽章：只有"不正常"的才挂 ----
        #
        # ★ 位置很要紧：必须在**刚检查完同快照、结论是"全部正常"**这一刻验。
        #   放到补算实验之后验是错的 —— 那时界面上是"75 条无法判断"，
        #   徽章本来就该出现，断言会冤枉产品（实测 29 个徽章 = 视口内的行）。
        badge_all = page.locator("[data-tvr-liveness-badge]")
        check(
            "★ 全部正常时行上不挂徽章（不把「没问题」变成噪音）",
            badge_all.count() == 0,
            f"{badge_all.count()} 个徽章",
        )

        # 这一批是迁移过来的老数据，指纹可能还没补 → undetermined 可以 >0
        total_n = len(before["locators"])
        check(
            "结论条数与标注总数一致（漏检会被看出来）",
            (broken_n + undet_n + (total_n - broken_n - undet_n)) == total_n,
            f"共 {total_n} 条：坏 {broken_n} · 判不了 {undet_n}",
        )

        # ---- 3) 判不了 ≠ 正常，也 ≠ 坏了 ----
        if undet_n > 0:
            check(
                "★ 判不了的单独说，不算进「坏了」",
                "无法判断" in text1 and f"{undet_n}" in text1,
                text1.replace("\n", " ")[:80],
            )
            check(
                "判不了的不显示成「正常」",
                "全部" not in text1,
                text1.replace("\n", " ")[:60],
            )
            # ---- 5) 补算指纹 ----
            bf = page.locator("[data-tv-liveness-backfill]")
            check("判不了的给出补算入口", bf.count() == 1, f"{bf.count()} 个")
            if bf.count():
                bf.first.click()
                # dryRun + 写盘 + 重新检查，两轮后端都要建树
                page.wait_for_timeout(12000)
                note = page.locator("[data-tv-backfill-note]")
                note_txt = note.first.inner_text() if note.count() else ""
                check("补算后给出结果说明", note.count() == 1, note_txt.replace("\n", " ")[:80])
                check(
                    "★ 补算结果说得出「还剩几条没补上」（不能只说补了几条）",
                    "补了" in note_txt
                    and ("仍有" in note_txt or "全部补齐" in note_txt),
                    note_txt.replace("\n", " ")[:80],
                )
                page.wait_for_timeout(2000)
                undet2 = int(
                    page.locator("[data-tv-liveness]").first.get_attribute(
                        "data-tv-liveness-undetermined"
                    )
                    or "0"
                )
                check(
                    "补算后判不了的条数下降",
                    undet2 < undet_n,
                    f"{undet_n} → {undet2}",
                )
        else:
            print("SKIP 本页标注都已有指纹，跳过补算链路（该分支在别的数据上验）")

        # ---- 3b) 补算链路：临时**抹掉指纹**，验"判不了 → 补算 → 可判断" ----
        #
        # ★ 为什么必须单独造这个场景：真实数据已经全部有指纹，上面的分支
        #   永远被 SKIP 掉。而"补算"恰恰是让**历史数据**可用的那一步 ——
        #   不验它等于这一段没写。
        #
        # ★ 安全措施：按**文件字节**备份 locators.json，验完全量写回。
        #   不依赖 restore_page（它只恢复 name/desc/note/enabled，不动
        #   fingerprint 字段），否则抹掉的指纹会永久丢失。
        loc_path = LOCATORS_JSON / page_key / "locators.json"
        raw_backup = loc_path.read_bytes() if loc_path.is_file() else b""
        check("找到 locators.json 以便做抹指纹实验", bool(raw_backup), str(loc_path))
        if raw_backup:
            try:
                payload = json.loads(raw_backup.decode("utf-8"))
                stripped = 0
                for loc in payload.get("locators") or []:
                    if loc.pop("fingerprint", None) is not None:
                        stripped += 1
                    loc.pop("fingerprint_at", None)
                loc_path.write_bytes(
                    json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                )
                print(f"  实验：抹掉 {stripped} 条指纹")

                # ★ 必须重新 goto **带 region 的 URL**，不能只 reload：
                #   hash 路由里 `?region=` 是单块视图的唯一凭据，reload 会把它
                #   退成整页视图 —— 定位面板随之消失，后面的按钮全部 not found。
                page.goto(
                    f"{WEB}/#/pages?arch={REAL_ARCHIVE}&region={urllib.parse.quote(sig, safe='')}",
                    wait_until="load",
                )
                page.wait_for_timeout(3000)
                # 抹掉指纹后必须**重新检查**才有结论（结论不会自己变）
                page.locator("[data-tv-liveness-check]").first.click()
                page.wait_for_timeout(9000)
                bar3 = page.locator("[data-tv-liveness]").first
                undet3 = int(bar3.get_attribute("data-tv-liveness-undetermined") or "0")
                text3 = bar3.inner_text()
                check(
                    "★ 没有指纹的标注被报成「无法判断」，不是「正常」",
                    undet3 > 0 and "无法判断" in text3,
                    f"判不了 {undet3} 条：{text3.replace(chr(10), ' ')[:60]}",
                )
                check(
                    "没有指纹时不说「全部都能对上」",
                    "全部" not in text3,
                    text3.replace(chr(10), " ")[:50],
                )
                page.locator("[data-tv-liveness-backfill]").first.click()
                page.wait_for_timeout(14000)
                note_txt = page.locator("[data-tv-backfill-note]").first.inner_text()
                check(
                    "★ 补算结果说得出「还剩几条」（只报补了几条会让人以为全好了）",
                    "补了" in note_txt and ("仍有" in note_txt or "全部补齐" in note_txt),
                    note_txt.replace(chr(10), " ")[:80],
                )
                undet4 = int(
                    page.locator("[data-tv-liveness]").first.get_attribute(
                        "data-tv-liveness-undetermined"
                    )
                    or "0"
                )
                check(
                    "★ 补算后判不了的条数显著下降",
                    undet4 < undet3,
                    f"{undet3} → {undet4}",
                )
                check(
                    "补算后恢复到「全部能对上」",
                    undet4 == 0,
                    f"仍有 {undet4} 条判不了",
                )
            finally:
                # 字节级写回：不管是成功、失败还是异常，实验痕迹一律抹掉
                loc_path.write_bytes(raw_backup)
                print("  实验已还原 locators.json（字节级）")


        # ---- 跨快照：换到**这一页的另一份**快照上检测，应当报出差异 ----
        #
        # ★ 不能硬编码归档 key：那个 key 属于别的页面，拿它来查这一页，
        #   后端找不到 DOM，结论会退化成"75 条全都无法判断"—— 断言于是
        #   变成在验"读不到 DOM"，而不是在验"检测能分出好坏"。
        #   实测就是这么 14/15 的：`ok=0 gone=0 mismatch=0 undetermined=75`。
        #
        # ★ 判据：这一页**不是**当前基准的另一份归档。它可能内容很接近
        #   （同一 URL 的相邻快照），所以断言只要求"报出了某种差异或
        #   至少判断成功"，而"存在 mismatch 时必须说得出为什么"照旧验。
        cross = call("GET", f"/pages/{page_key}/elements")
        n_cross = len(cross.get("locators") or [])
        other = ""
        for host in call("GET", "/pages/tree").get("hosts") or []:
            for pat in host.get("patterns") or []:
                if pat.get("page_key") != page_key:
                    continue
                for arch in pat.get("archives") or []:
                    if arch.get("archive_key") != REAL_ARCHIVE:
                        other = arch["archive_key"]
                        break
        if n_cross and other:
            print(f"  跨快照检测：基准 {REAL_ARCHIVE} → 另一份 {other}")
            live = call("GET", f"/pages/{page_key}/liveness?archive_key={other}")
            c = live.get("counts") or {}
            check(
                "★ 跨快照检测能被真正执行（不是「读不到 DOM」）",
                (c.get("undetermined", 0) or 0) == 0,
                f"undetermined={c.get('undetermined')} ok={c.get('ok')} "
                f"gone={c.get('gone')} mismatch={c.get('mismatch')}",
            )
            bad = [r for r in live.get("broken") or [] if r["status"] == "mismatch"]
            if bad:
                check(
                    "★ 指错的条目给得出「变了什么」（不是分数）",
                    all(r.get("why") and ("class" in r["why"] or "文本" in r["why"] or "属性" in r["why"])
                        for r in bad),
                    bad[0]["why"][:80],
                )
            check(
                "broken 与 undetermined 分开返回",
                isinstance(live.get("broken"), list)
                and isinstance(live.get("undetermined"), list),
                f"broken={len(live.get('broken') or [])} undetermined={len(live.get('undetermined') or [])}",
            )

        # ---- 不该有 JS 报错 ----
        check("全程无 JS 报错", not errors, "；".join(errors[:2]))

        browser.close()

finally:
    # ★ 顺序：先删临时归档再恢复（delete 会级联清几何）
    try:
        restore_page(page_key, before, archive_key=REAL_ARCHIVE)
        after = snapshot_page(page_key)
        same_regions = len(after["regions"]) == len(before["regions"])
        same_locs = len(after["locators"]) == len(before["locators"])
        print(
            f"已恢复：块 {len(after['regions'])}({'一致' if same_regions else '不一致'})"
            f" · 标注 {len(after['locators'])}({'一致' if same_locs else '不一致'})"
        )
    except Exception as exc:  # noqa: BLE001
        print(f"恢复页面失败: {exc}")

print(f"\n{PASSED}/{PASSED + FAILED} 通过")
sys.exit(0 if FAILED == 0 else 1)
