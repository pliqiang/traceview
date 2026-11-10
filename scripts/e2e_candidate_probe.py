"""端到端：候选定位的**探针**——「这几条候选是不是都指着同一个元素」。

为什么要有这个脚本
------------------
生成侧（`lib/locator.ts`）在**采集那一刻**验过 `querySelectorAll(sel).length === 1
&& list[0] === el`，不合格的直接丢。那句话是真的，但它有两个问题：

1. 它只说明"采集那一刻对"。归档页 `sandbox="allow-same-origin allow-scripts"`，
   页面脚本会跑，DOM 可能在采集之后变过；人点这条候选时它可能已经不指那个元素了。
2. 它是个**恒为真的指标** —— 界面上永远显示"已验证"，看到它学不到任何东西。

所以这里验的是**现在**：四种状态里 `wrong` / `ambiguous` / `none` 都会真实出现。

本脚本的核心是**变异验证**（第 3、4、4b 段）：在 iframe 里把 DOM 改坏，确认界面
如实报错。没有这一步，前面那些 `ok` 全都可以是假通过的。

断言口径
--------
- "候选 N 的状态" = 详情列里 `[data-tv-candidate=N]` 的
  `data-tv-candidate-probe` 属性（`ok|wrong|ambiguous|none|""`）。
- "画布上的探针框" = iframe 内的 `[data-tv-loc-probe]`（`none` 不画框）。

⚠ 本脚本会**改 iframe 内的 DOM**，但归档是只读副本、每次重新导航都是新文档，
所以不需要恢复。它不改后端数据。
"""

from __future__ import annotations

import sys
import urllib.parse

from playwright.sync_api import sync_playwright

# ★ 必须是 `_e2e_cleanup`（下划线开头的辅助模块），不是 `e2e_cleanup`：
#   后者是一个**独立可执行脚本**，模块级就建临时归档、跑整套流程。
#   导入它等于"顺手把另一个脚本跑了一遍"，输出全是它的、还会动后台数据。
from _e2e_cleanup import page_of_archive, restore_page, snapshot_page

WEB = "http://127.0.0.1:5273"

# 这一块在基线快照里**没有**已保存的定位，所以「采集」一定有东西出来。
# 换成有定位的块会被去重逻辑全丢掉，脚本就变成"测了个空"。
SIG = "div.base-header|top_bar"
BASE_ARCHIVE = "4c9bc87e153fee76"

ok: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    ok.append((name, bool(cond), detail))
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"  [{detail}]" if detail else ""))


def cand_states(page) -> list[str]:
    rows = page.locator("[data-tv-candidate]")
    return [rows.nth(i).get_attribute("data-tv-candidate-probe") or "" for i in range(rows.count())]


def prepare(page, tag: str) -> tuple[object, dict | None]:
    """回到干净状态：重新加载页面 → 采集 → 点第一条。

    ★ 每段变异前都必须调它。不调的话上一次的 DOM 改动会留在文档里
      （`href` 已被删、兄弟节点已被加），第二段变异就是在**已经坏掉的**页面上
      做实验 —— 那样测出来的结论与被打的代码无关。

    ★ URL 里必须带一个**每次都不同**的片段，而且**必须再 reload 一次**。
      两个坑都要躲：
      · `page.goto` 到相同 URL 只是同一文档内的 hash 变化，什么都不重载；
      · 即使 hash 变了，`ArchiveCanvas` 的 `key` 只跟 `archive_key` 走，
        **iframe 元素被复用、不会重新导航** —— 上一段变异改过的 DOM 会留着。
      实测两次都是这么踩到的：变异 C 读到的 `href` 还是 `None`，
      因为变异 A 早就把它删了，而文档根本没换。
    """
    page.goto(f"{WEB}/#/pages?arch={BASE_ARCHIVE}&region={urllib.parse.quote(SIG, safe='')}&t={tag}")
    page.reload()
    page.wait_for_selector("[data-tv-stage]", timeout=30000)
    page.wait_for_timeout(3500)
    page.locator('button:has-text("采集")').first.click()
    page.wait_for_timeout(2500)
    rows = page.locator("[data-tv-staged]")
    if rows.count() == 0:
        return page.locator("[data-tv-candidate]"), None
    rows.first.click()
    page.wait_for_timeout(1800)
    ident = rows.first.get_attribute("data-tv-staged")
    target = page.frames[1].evaluate(
        """(s)=>{const e=document.querySelector(s);
           return e ? {tag:e.tagName, href:e.getAttribute('href'),
                       cls:String(e.className||'')} : null}""",
        ident,
    )
    return page.locator("[data-tv-candidate]"), target


def main() -> None:
    page_key = page_of_archive(BASE_ARCHIVE)
    before = snapshot_page(page_key)
    print(
        f"页面 {page_key} 跑前: regions={len(before.get('regions') or [])}"
        f" locators={len(before.get('locators') or [])}"
    )

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1680, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            # ================= 1. 采集 → 点一条 → 每条候选都有结论 =================
            print("\n== 1. 候选列表与初始探针 ==")
            cands, target = prepare(page, "base")
            rows = page.locator("[data-tv-staged]")
            check("采集出未保存行", rows.count() > 0, f"{rows.count()} 行")
            n = cands.count()
            check("详情列列出候选", n >= 1, f"{n} 条")
            check(
                "默认选中置信度最高的第一条",
                cands.first.get_attribute("data-tv-candidate-active") == "1",
                f"active={cands.first.get_attribute('data-tv-candidate-active')}",
            )
            states = cand_states(page)
            check("每条候选都有探针结论", all(s != "" for s in states), str(states))
            check("目标元素可解析", target is not None, str(target))

            frame = page.frame_locator("iframe")
            marks = frame.locator("[data-tv-loc-probe]")
            check(
                "至少一条候选在画布上描了探针框",
                marks.count() >= 1,
                f"{marks.count()} 个框, state="
                + str(marks.first.get_attribute("data-tv-loc-probe") if marks.count() else None),
            )
            # 身份描框不受探针影响（两套属性独立）
            outlines = frame.locator("[data-tv-loc]").count()
            drafts = frame.locator("[data-tv-loc-draft]").count()
            check(
                "身份描框数量不变（探针是独立一层）",
                outlines == drafts and outlines > 0,
                f"loc={outlines} draft={drafts}",
            )
            # 徽章不重复：同一个元素只该有一个探针徽章
            badges = frame.locator("[data-tv-loc-probebadge]").count()
            check("同一个目标只画一个探针徽章（不叠罗汉）", badges <= 1, f"{badges} 个徽章")

            # ================= 2. 变异 A：删掉 href → 应出现 none =================
            print("\n== 2. 变异 A：删掉目标元素的 href（依赖 href 的候选应该失效）==")
            cands, target = prepare(page, "mutA")
            if not target or not target.get("href"):
                check("目标元素带 href（本次变异有对象）", False, f"target={target}")
            else:
                baseline = cand_states(page)
                page.frames[1].evaluate(
                    """(h)=>{const a=document.querySelector(`a[href="${h}"]`);
                       if(a) a.removeAttribute('href');}""",
                    target["href"],
                )
                # ★ 必须**再点一次候选**才重验：页面 DOM 变化不改任何 React 依赖，
                #   不点就会一直显示上一次的结论（实测踩到过，那是个会说谎的指标）。
                cands.first.click()
                page.wait_for_timeout(1300)
                after = cand_states(page)
                dropped = sum(1 for a, b2 in zip(baseline, after) if a == "ok" and b2 != "ok")
                check("删掉 href 后至少一条候选不再 ok", dropped >= 1, f"{baseline} → {after}")
                check(
                    "结论只降级不消失（候选仍在，只是状态变了）",
                    len(after) == len(baseline),
                    f"{len(baseline)} → {len(after)}",
                )

            # ================= 3. 变异 B：造重复 → 应出现 ambiguous =================
            print("\n== 3. 变异 B：复制一份同级元素（应出现 ambiguous）==")
            cands, target = prepare(page, "mutB")
            ident_now = page.locator("[data-tv-staged]").first.get_attribute("data-tv-staged")
            duped = page.frames[1].evaluate(
                """(s)=>{
                   const e=document.querySelector(s);
                   if(!e||!e.parentElement) return false;
                   const c=e.cloneNode(true);
                   c.setAttribute('data-tv-dup','1');
                   e.parentElement.appendChild(c);
                   return true;
                }""",
                ident_now,
            )
            check("能复制出重复元素（变异条件成立）", duped, str(duped))
            cands.first.click()
            page.wait_for_timeout(1300)
            after_dup = cand_states(page)
            check(
                "不再全 ok（重复元素让至少一条候选失准）",
                any(s != "ok" for s in after_dup),
                str(after_dup),
            )
            amb = page.frame_locator("iframe").locator('[data-tv-loc-probebadge="ambiguous"]')
            print(f"      ambiguous 徽章: {amb.count()} 个")

            # ================= 4. 变异 C：候选唯一命中**别的元素** → 应出现 wrong =================
            print("\n== 4. 变异 C：让候选唯一命中**另一个**元素（应出现 wrong）==")
            # ★ 覆盖 `wrong` —— 四种里最危险的一种：选择器在页面上**唯一命中**，
            #   看着完全正常，但命中的是别人。拿它跑自动化会点到别处，且不报错。
            #
            #   构造口径：探针的基准 `targetEl` 由**身份 selector** 解出，那是结构式的
            #   （`div:nth-of-type(2) > a:nth-of-type(1)`），与 href 无关。所以把 href
            #   从目标身上摘掉、挂到一个**新建兄弟节点**上 —— 身份 selector 仍找到原目标，
            #   而 `[href=…]` 这条候选唯一命中那个兄弟 → count=1 但对象不是它 → wrong。
            cands, target = prepare(page, "mutC")
            if not target or not target.get("href"):
                check("目标带 href（本次变异有对象）", False, f"target={target}")
            else:
                moved = page.frames[1].evaluate(
                    """(h)=>{
                       const a=document.querySelector(`a[href="${h}"]`);
                       if(!a||!a.parentElement) return false;
                       a.removeAttribute('href');
                       const fake=document.createElement('a');
                       fake.setAttribute('href', h);
                       fake.setAttribute('data-tv-imposter','1');
                       fake.textContent='imposter';
                       fake.style.cssText='display:none';
                       a.parentElement.appendChild(fake);
                       return true;
                    }""",
                    target["href"],
                )
                check("能把锚点搬到别的元素（变异条件成立）", moved, str(moved))
                cands.first.click()
                page.wait_for_timeout(1300)
                after_move = cand_states(page)
                print(f"      href 搬到兄弟节点之后: {after_move}")
                check(
                    "出现 wrong（唯一命中但是别的元素）",
                    "wrong" in after_move,
                    str(after_move),
                )

            # ================= 5. 警告条与候选状态必须一致 =================
            print("\n== 5. 「全部失效」警告条与状态一致（不变量，不必构造特定状态）==")
            # ★ 这里刻意**不构造**"全部失效"：上一版试图 replaceWith 一个 div 来
            #   制造全失败，实测没成功（状态仍是 ['none','ok']），于是那一段只
            #   print 不断言 —— 一个看起来测了、其实什么都没测的段落。
            #   改成验一个**任何状态都成立**的不变量：
            #     有警告条  ⟺  每一条候选都不是 ok
            #   它比"构造一个特定状态"更强：无论跑的时候处于哪种情况都能抓到不一致。
            all_states = cand_states(page)
            banner = page.locator("[data-tv-probe-allbad]").count()
            should_warn = all(s != "ok" for s in all_states) if all_states else False
            check(
                "警告条 ⟺ 没有一条候选 ok",
                (banner > 0) == should_warn,
                f"states={all_states} banner={banner} 期望={should_warn}",
            )

            # ================= 6. 退出单块视图后探针必须清干净 =================
            print("\n== 6. 退出单块视图后探针清干净 ==")
            if page.locator('button:has-text("返回整页")').count():
                page.locator('button:has-text("返回整页")').first.click()
            else:
                page.keyboard.press("Escape")
            page.wait_for_timeout(1200)
            fl = page.frame_locator("iframe")
            leftover = fl.locator("[data-tv-loc-probe]").count()
            leftover_badge = fl.locator("[data-tv-loc-probebadge]").count()
            check(
                "退出单块视图后探针框归零",
                leftover == 0 and leftover_badge == 0,
                f"框={leftover} 徽章={leftover_badge}",
            )

            check("全程无 JS 报错", not errors, "; ".join(errors[:3]))
            page.screenshot(path="_probe_check.png")
            b.close()
    finally:
        # 本脚本不改后端数据（采集结果只在内存里）。仍然走一次恢复：
        # 万一将来改动让它落盘了，这里会把它清掉。
        try:
            restore_page(page_key, before, archive_key=BASE_ARCHIVE)
            print(f"\n页面已恢复: {page_key}")
        except Exception as exc:  # noqa: BLE001
            print("!! 恢复页面失败:", exc)

    fails = [n for n, c, _ in ok if not c]
    print(f"\n{len(ok) - len(fails)}/{len(ok)} 通过")
    if fails:
        print("失败项：")
        for f in fails:
            print("  -", f)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
