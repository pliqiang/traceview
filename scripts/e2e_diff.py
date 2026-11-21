"""端到端：跨快照对比（P3-3）。

验三件事，都要真实浏览器 + 真实后端：

1. **对比态真的出现两屏画面**（两个 iframe），而且**只读**（不吃鼠标）。
2. **逐块差异列出来**，`one_side` 显示成"这一屏无框"而**不是** "新增/删除"。
3. **"做不到的事"在界面上说出来**（`limits` 必须可见且默认展开）——
   这是这个功能最容易误导人的地方：元素级没算，不说就会被读成"页面没变"。

隔离：临时归档**必须是同一 page_key**（否则比的是两个不同页面，毫无意义），
`finally` 先删临时归档再按快照恢复页面级块/标注。
"""
from __future__ import annotations

import json
import sys
import urllib.request

from playwright.sync_api import sync_playwright

from _e2e_cleanup import (  # noqa: E402
    delete_temp_archive,
    owns_archive,
    restore_page,
    snapshot_page,
)

BASE = "http://127.0.0.1:9411"
WEB = "http://127.0.0.1:5273"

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


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{BASE}/api{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=240) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


page_key = ""
real_archive = ""
temp = ""
before_page = None
before_keys: set[str] = set()
try:
    # 找一页**真的能比**的：需要同一 URL 的至少两份快照，**而且**它已经有块
    # 带着几何 —— 否则这个脚本后面那三条"算位移 / 显示 Δy / 标 same"的断言
    # 一条都跑不到（没有基准几何，`statuses2` 永远是空数组），
    # 表现为 8/11 通过而看起来像产品坏了。
    #
    # ★ 这条踩过：原判据是 `archive_count >= 2 or region_count > 0`，
    #   `e2e_pick` 跑完会把页面留成"有块但没几何"，于是本脚本选中它，
    #   三条断言直接落空。判据必须钉在**脚本自己需要的前提**上。
    tree = call("GET", "/pages/tree")
    target = None
    for host in tree["hosts"]:
        for p in host["patterns"]:
            if p["archive_count"] < 2:
                continue
            regions = call("GET", f"/pages/{p['page_key']}/regions").get("regions") or []
            boxed = [
                r for r in regions
                if any((v or {}).get("w", 0) > 0 for v in (r.get("boxes") or {}).values())
            ]
            if boxed:
                target = (p["page_key"], p["archives"][0]["archive_key"], p)
                break
        if target:
            break
    if not target:
        print("没有「两份以上快照 + 已有带几何的块」的页面，跳过")
        sys.exit(0)
    page_key, real_archive, pattern = target
    print(f"页面 {page_key} · 基准 {real_archive}")

    # 同 URL 的另一屏：从 snapshot-candidates 里挑一个**同 path_pattern** 的快照
    cands = call("GET", "/snapshot-candidates")
    pick = None
    for tr in cands["traces"]:
        for act in tr["actions"]:
            if act["path_pattern"] != pattern["path_pattern"]:
                continue
            for phase, seq in (act["phase_seqs"] or {}).items():
                pick = (tr["trace_id"], act["frame_id"], seq, phase)
                break
            if pick:
                break
        if pick:
            break
    if not pick:
        print("同一 URL 下没有别的快照，跳过")
        sys.exit(0)

    trace_id, frame_id, seq, phase = pick
    # ★ 物化前先记下已有归档 key：归档 key 是 `(trace_key, frame_id, seq)` 的哈希，
    #   **不含 phase**。同一 seq 的不同 phase 会算出**同一个 key** ——
    #   于是"创建临时归档"可能**直接返回一份真实归档**，后面的 DELETE 就把
    #   真实数据删了。实测：本次运行的临时归档 key 与基准归档
    #   `798520b78c89ebca` 完全相同，finally 里那次删除把真实归档删掉、
    #   并级联清空了 `pcd116bdc51a127a` 的 `r-left` 几何。
    before_keys = {a["archive_key"] for a in call("GET", "/archives").get("items") or []}
    temp = call(
        "POST",
        f"/traces/{trace_id}/archives",
        {"frame_id": frame_id, "seq": seq, "phase": phase},
    )["archive_key"]
    if not owns_archive(temp, before_keys):
        # 撞车：这不是"我创建的"，拿它做实验再删除就是删真实数据。
        # 明确跳过，而不是硬跑一遍（宁可少一次覆盖，不可误删）。
        print(f"！临时归档 {temp} 与已有归档同 key（不是本次新建），跳过以免误删")
        sys.exit(0)
    # 同页校验：不同页就没法比，明确失败而不是假装过了
    tree2 = call("GET", "/pages/tree")
    got = next(
        p["page_key"]
        for h in tree2["hosts"]
        for p in h["patterns"]
        if any(a["archive_key"] == temp for a in p["archives"])
    )
    print(f"临时归档 {temp}（页面 {got}）")
    if got != page_key:
        print(f"！临时归档落在别的页面（{got} ≠ {page_key}），无法对比")
        raise SystemExit(1)

    before_page = snapshot_page(page_key)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1680, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        # 进对比态：URL 契约 `?arch=<基准>&cmp=<另一屏>`
        page.goto(f"{WEB}/#/pages?arch={real_archive}&cmp={temp}", wait_until="load")
        page.wait_for_timeout(3500)

        # 1) 两屏画面
        frames = page.locator("iframe")
        check("对比态出现两屏画面（2 个 iframe）", frames.count() == 2, f"{frames.count()} 个")

        # 只读：iframe 的 pointer-events 是 none（误点会把归档页导航走）
        pe = page.evaluate(
            """() => Array.from(document.querySelectorAll('iframe'))
                 .map(f => getComputedStyle(f).pointerEvents)"""
        )
        check("两屏都只读（pointer-events: none）", pe == ["none", "none"], str(pe))

        # 2) 差异行
        rows = page.locator("[data-tvr-diffrow]")
        n = rows.count()
        check("列出逐块差异", n > 0, f"{n} 行")

        statuses = page.evaluate(
            """() => Array.from(document.querySelectorAll('[data-tvr-diffrow]'))
                 .map(r => r.getAttribute('data-tvr-diffstatus'))"""
        )
        check(
            "★ 一侧没几何显示成 one_side，不是 added/removed",
            statuses and all(s not in ("added", "removed") for s in statuses),
            str(sorted(set(statuses))),
        )

        # 界面文案：不能出现"新增/删除"这种把"这一屏没标框"说成结构变化的说法
        body_text = page.locator("[data-tvr-diffrow]").first.inner_text()
        print(f"  第一行文案：{body_text.splitlines()}")

        # 3) limits 必须可见
        limits = page.locator("[data-tv-diff-limits]")
        check("★ 界面上写出了「这份对比做不到的」", limits.count() == 1, f"{limits.count()} 块")
        if limits.count():
            lt = limits.first.inner_text()
            check("limits 里点名了元素级没算", "元素" in lt, lt[:60])
            check("limits 里点名了不做像素 diff", "像素" in lt, "")

        # 5) ★ 真的能算出"变了"：在临时那一屏标上块，其中一块故意挪 20px
        #
        #   不做这一步的话，上面所有断言都在 `one_side` 上跑（临时快照还没标过），
        #   而 `one_side` 是**不经比较**直接给出的状态 —— 阈值、符号、分类全都
        #   一次没被走到。那等于验了个空壳。
        cur = call("GET", f"/pages/{page_key}/regions")
        rows = []
        for i, r in enumerate(cur["regions"]):
            box = r["boxes"].get(real_archive)
            if not box:
                continue
            b = {k: box[k] for k in ("x", "y", "w", "h")}
            if i == 0:
                b = dict(b, y=b["y"] + 20)  # 明显位移
            rows.append(
                {"id": r["id"], "name": r["name"], "kind": r["kind"],
                 "signature": r["signature"], "sel": r["sel"], "box": b}
            )
        call(
            "PUT",
            f"/pages/{page_key}/regions",
            {"archive_key": temp, "viewport": {"w": 2048, "h": 1031},
             "source": "manual", "regions": rows},
        )
        page.reload(wait_until="load")
        page.wait_for_timeout(3000)

        statuses2 = page.evaluate(
            """() => Array.from(document.querySelectorAll('[data-tvr-diffrow]'))
                 .map(r => r.getAttribute('data-tvr-diffstatus'))"""
        )
        # ★ 那块在最上面（y=0）的块下移 20px 后，底边**超出视口被裁**，所以
        #   Δh 也变了 → 归属是 `moved+resized`，不是纯 `moved`。
        #   这是产品正确的行为（裁剪发生在保存时，不是 diff 时）。
        #   早先我写死断言 `"moved" in statuses`，那是在要求产品犯一个错。
        check(
            "★ 两侧都有几何后算出「位移」（被视口裁掉高度时是位移+缩放）",
            any(s in ("moved", "moved+resized") for s in statuses2),
            str(sorted(set(statuses2))),
        )
        moved_row = page.locator('[data-tvr-diffstatus="moved"], [data-tvr-diffstatus="moved+resized"]')
        row_text = moved_row.first.inner_text() if moved_row.count() else ""
        check(
            "位移量显示出来（Δy +20）",
            "Δy +20" in row_text,
            row_text.replace("\n", " | ")[:80],
        )
        check("没动的那几块被标成 same", statuses2.count("same") >= 1, f"{statuses2.count('same')} 块")

        check("全程无 JS 报错", not errors, "；".join(errors[:2]))
        browser.close()
finally:
    # ★ 先删临时归档，再恢复页面（顺序不能反：delete_archive 会级联清几何）。
    # ★ 删除必须走 `delete_temp_archive` 并声明 `owns`：直接 `DELETE` 曾在
    #   key 撞车时把真实归档删掉（见上面 before_keys 那段）。
    if temp and owns_archive(temp, before_keys):
        try:
            delete_temp_archive(temp, owns=True)
            print(f"临时归档已删除: {temp}")
        except Exception as exc:  # noqa: BLE001
            print(f"清理临时归档失败: {exc}")
    try:
        if page_key and before_page is not None:
            restore_page(page_key, before_page, archive_key=real_archive)
            print("页面级块与标注已恢复:", page_key)
    except Exception as exc:  # noqa: BLE001
        print(f"恢复页面失败: {exc}")

print(f"\n{PASSED}/{PASSED + FAILED} 通过")
sys.exit(0 if FAILED == 0 else 1)
