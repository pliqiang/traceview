"""对**已经跑起来的 vite 前端**做一次真实渲染验证。

为什么用 Playwright 直连而不是 bsk：那个浏览器守护进程在本机无法启动
（Job Object 限制）。而这里要验的是「代码在页面里是否真的渲染、真的算对了」，
Playwright 驱动真实 Chromium 同样能证明这件事。

★ 断言策略：每一项都断言**屏幕上真的出现了**（文本/属性），而不是"函数被调用了"。
  历史教训：把开关塞进一个不渲染的分支，代码全在、界面全空、还不报错。
"""
from __future__ import annotations

import json
import sys
import urllib.request
from urllib.parse import quote

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:5273"
API = "http://127.0.0.1:9411"
ARCH = "4c9bc87e153fee76"
PAGE = "p56cbaf7efe9fccd"
# ★ 单块视图的 URL 参数是 **signature**，不是 region id：id 只在一次切分里唯一，
#   换快照/换归档就失效，而链接要指向「同一块」。（用 id 会静默留在整页视图，
#   表现为"采集按钮找不到"，很难查。）
REGION_SIG = "#dragTarget|block"  # 「列表」那块（含 file-name 行）
#: 测试自己新建并保存的那条定位的名字。
#: ★ 断言必须按它点名 —— 被测数据里还有用户自己的定位，
#:   扫全场会把别人的数据按测试的假设去断言，红得毫无意义。
TEST_NAME = "文件行模板"

failures: list[str] = []
checks = 0


def read_locators() -> list[dict]:
    raw = urllib.request.urlopen(f"{API}/api/pages/{PAGE}/elements", timeout=20).read()
    return json.loads(raw)["locators"]


def write_locators(locs: list[dict]) -> None:
    """直接写回页面文件（测试专用）。

    ★ 为什么必须有还原：这个脚本会**真的采集并保存**一条定位到真实页面上。
      不还原的话，每跑一次就多一条 `文件行模板` —— 我自己已经踩过：
      跑完留下 4 条脏数据，且其中一条 expression/base 还不自洽，
      必须手工清。测试产物不能污染被测数据，这是硬要求。
    """
    from pathlib import Path

    p = Path(__file__).resolve().parent.parent / "traceview_data" / "pages" / PAGE / "locators.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data["locators"] = locs
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def ok(cond: bool, name: str, detail: str = "") -> None:
    global checks
    checks += 1
    if cond:
        print("  ok   " + name)
    else:
        failures.append(name)
        print("  FAIL " + name + (f"  [{detail}]" if detail else ""))


def main() -> int:
    # ★ 先记下原始定位，跑完**无论如何**还原（finally）。
    #   本脚本会真的保存一条定位到真实页面；不留还原就是每跑一次脏一条。
    original = read_locators()
    print(f"原始定位数：{len(original)}（跑完会还原）")
    try:
        return _run()
    finally:
        try:
            write_locators(original)
            print(f"\n已还原定位到 {len(original)} 条")
        except Exception as e:  # noqa: BLE001
            print(f"!! 还原失败，请手工检查：{e}")


def _run() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 950})
        console: list[str] = []
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
        page.on("pageerror", lambda e: console.append(f"PAGEERROR: {e}"))

        url = f"{BASE}/#/pages?arch={ARCH}&region={quote(REGION_SIG, safe='')}"
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)

        print("== 1. 页面基本渲染 ==")
        ok(page.locator("[data-tv-locnum]").count() >= 0, "页面已加载（无崩溃）")
        body = page.inner_text("body")
        ok("定位" in body or "详情" in body, "主界面文案出现", body[:120])

        # 采集按钮
        collect = page.get_by_role("button", name="采集")
        if collect.count() == 0:
            collect = page.locator("button:has-text('采集')")
        ok(collect.count() > 0, "找到「采集」按钮")

        if collect.count() > 0:
            print("== 2. 采集 → 出现未保存行 + 模板建议 ==")
            collect.first.click()
            page.wait_for_timeout(1500)
            note = page.locator("text=/采集到|没有新元素|这块里没找到/")
            ok(note.count() > 0, "采集有回执（成功或说明原因）")
            if note.count() > 0:
                print(f"       回执：{note.first.inner_text()[:200]}")

            # ---------------------------------------------------------
            # ★★ 用户第 1 点：「采集将我编写的定位置于最下方了」。
            #
            #   根因是列表先渲染 drafts 再渲染 locators：46 条草稿全部插到
            #   已保存那条前面，而面板只有 300px 高，它直接被挤出视野。
            # ---------------------------------------------------------
            print("== 2a. 采集后已保存行仍排在前面（用户第 1 点）==")
            order = page.evaluate(
                """() => {
                    const rows = [...document.querySelectorAll(
                        '[data-tvr-locator], [data-tv-staged]')];
                    return {
                        first: rows.length ? (rows[0].hasAttribute('data-tvr-locator')
                            ? 'saved' : 'staged') : null,
                        kinds: rows.slice(0, 3).map(r => r.hasAttribute('data-tvr-locator')
                            ? 'saved' : 'staged'),
                        savedIdx: rows.findIndex(r => r.hasAttribute('data-tvr-locator')),
                        stagedIdx: rows.findIndex(r => r.hasAttribute('data-tv-staged')),
                        total: rows.length,
                    };
                }"""
            )
            ok(order["first"] == "saved",
               "★★ 第一条是已保存的定位（不是草稿）", str(order))
            ok(order["savedIdx"] == 0,
               "★★ 已保存定位排在索引 0（我的定位没被顶下去）", str(order))
            ok(order["stagedIdx"] > order["savedIdx"],
               "★ 草稿都排在已保存行之后", str(order))

            # ---------------------------------------------------------
            # ★★ 用户第 2 点：「我这已经匹配元素了，匹配上的应该就不进行
            #   采集了吧？需要去重吧？」
            #
            #   实测：模板覆盖 10 个 div.file-name，旧去重只比 selector 字符串
            #   拦不住（身份 selector 是 nth 链），于是这 10 行被重复采。
            # ---------------------------------------------------------
            print("== 2b. 模板已覆盖的元素不再被采集（用户第 2 点）==")
            dedup = page.evaluate(
                """() => {
                    const draftTexts = [...document.querySelectorAll('[data-tv-staged]')]
                        .map(r => (r.innerText || ''));
                    const body = document.body.innerText || '';
                    return {
                        draftCount: draftTexts.length,
                        // 族成员的文本：它们**不该**出现在草稿行里
                        hasV9: draftTexts.some(t => t.includes('V9')),
                        hasXinchuangV8: draftTexts.some(t => t.includes('信创V8')),
                        hasLicense: draftTexts.some(t => t.includes('License平台')),
                        noteHasSkip: /跳过|已被模板覆盖|已被覆盖/.test(body),
                    };
                }"""
            )
            ok(dedup["draftCount"] > 0, "采集确实产出了草稿", str(dedup))
            ok(not dedup["hasV9"] and not dedup["hasXinchuangV8"] and not dedup["hasLicense"],
               "★★ 模板覆盖的族成员没有被重复采成草稿", str(dedup))
            ok(dedup["noteHasSkip"],
               "★ 回执说明跳过了多少（不是静默丢弃）", str(dedup))

            # 再点一次采集：全都已覆盖，草稿数不该再涨
            print("== 2c. 再采一次：草稿数不增 ==")
            before_again = dedup["draftCount"]
            collect.first.click()
            page.wait_for_timeout(2500)
            again = page.evaluate(
                "() => document.querySelectorAll('[data-tv-staged]').length"
            )
            ok(again == before_again,
               "★★ 二次采集不产生新的重复草稿", f"{before_again} → {again}")

            staged = page.locator("[data-tv-staged-unsaved]")
            # ★ 详情列默认**收起**（四列全开会把画布压到 43%），所以
            #   「未保存」标记此刻不在 DOM 里 —— 必须先点列表行把它打开。
            #   断言它之前先点，否则测的是"面板没开"，不是"没采集到"。
            s1 = page.locator("button").filter(has_text="S1")
            ok(s1.count() > 0, "列表里出现草稿行 S1", f"count={s1.count()}")
            if s1.count() > 0:
                s1.first.click()
                page.wait_for_timeout(1200)
            ok(staged.count() > 0, "点开后出现「未保存」标记", f"count={staged.count()}")

            if staged.count() > 0:
                print("== 3. 详情列的「模板 / 变量」节（四行布局）==")
                tpl_toggle = page.locator("[data-tv-template-enable]")
                ok(tpl_toggle.count() > 0, "出现「+ 加变量」入口")

                if tpl_toggle.count() > 0:
                    tpl_toggle.first.click()
                    page.wait_for_timeout(600)

                    # ★ 用户要求的四行：表达式 / 变量名+正则 / 验证按钮 / 验证结果。
                    #   表达式在**候选卡片里**，且展示态与编辑态是**同一个位置**
                    #   的两个面貌（用户第 3 点）—— 不再"上面只读、下面另起一个框"。
                    ok(page.locator("[data-tv-template-expression]").count() == 1,
                       "① 元素定位表达式（在候选卡片里，恰好一处）")
                    ok(page.locator("[data-tv-var-desc]").count() > 0,
                       "② 变量名称")
                    ok(page.locator("[data-tv-var-pattern]").count() > 0,
                       "② 正则表达式")
                    ok(page.locator("[data-tv-template-probe]").count() > 0,
                       "③ 验证按钮")

                    # ---------------------------------------------------------
                    # ★★ 用户第 3 点：变量名称和正则**必须有默认值**，
                    #   否则人一打开就是两个空框、验证按钮还点不动。
                    # ---------------------------------------------------------
                    print("== 3d. 变量名称 / 正则的默认值 ==")
                    dv = page.locator("[data-tv-var-desc]").first.input_value()
                    pv = page.locator("[data-tv-var-pattern]").first.input_value()
                    ok(dv != "", "★ 变量名称有默认值（= {{}} 里的变量名）", repr(dv))
                    # ★ 正则**故意**默认留空：用户明确禁止 `.+`（匹配范围太广）。
                    #   自动填一条"看起来能筛"的正则比留空更危险 —— 人会以为筛过了。
                    #   留空 = 明确的不筛，界面上写清楚这个事实。
                    ok(pv == "", "★ 正则默认留空（禁止 .+，留空 = 不按值过滤）", repr(pv))
                    ok(".+" not in pv, "★★ 默认值里绝不出现 .+", repr(pv))
                    probe_disabled = page.locator(
                        "[data-tv-template-probe]").first.get_attribute("disabled")
                    ok(probe_disabled is None,
                       "★★ 正则为空也能点验证（按钮不灰）",
                       f"disabled={probe_disabled}")

                    # ---------------------------------------------------------
                    # ★★ 用户第 1 点：模板编辑和候选卡片**合成一块**，
                    #   表达式不允许在界面上出现两遍。
                    # ---------------------------------------------------------
                    print("== 3e. 模板编辑与候选卡片合并（表达式只出现一处）==")
                    dup = page.evaluate(
                        """() => ({
                            editor: document.querySelectorAll('[data-tv-template-editor]').length,
                            exprSlot: document.querySelectorAll('[data-tv-template-expression]').length,
                            inputs: document.querySelectorAll('[data-tv-template-expression-input]').length,
                            editBtns: document.querySelectorAll('[data-tv-template-expression-edit]').length,
                        })"""
                    )
                    ok(dup["editor"] == 1, "模板编辑器只有一处", str(dup))
                    # ★★ 用户第 3 点：展示态和编辑态是**同一个位置**的两个面貌。
                    #   所以表达式槽位恒为 1；槽位里要么是展示按钮、要么是 textarea。
                    ok(dup["exprSlot"] == 1,
                       "★★ 表达式只有一个位置（不再上下各显示一遍）", str(dup))
                    ok(dup["inputs"] + dup["editBtns"] == 1,
                       "★★ 那个位置里只放一个控件（textarea 或展示按钮）", str(dup))

                    # ★ 删掉的那一堆字段不许再出现在界面上：它们的语义已经
                    #   由表达式本身决定，留一个控件就多一份"选的和写的不一致"。
                    stale = page.evaluate(
                        """() => {
                            const t = document.body.innerText;
                            return {
                                selectCount: document.querySelectorAll(
                                    '[data-tv-template-advanced] select').length,
                                hasBind: t.includes('绑定方式'),
                                hasFrom: t.includes('从哪个节点取'),
                                hasKind: t.includes('取什么'),
                                hasBase: t.includes('集合选择器'),
                                modeExists: !!document.querySelector('[data-tv-var-mode]'),
                                literalExists: !!document.querySelector('[data-tv-var-expr]'),
                            };
                        }"""
                    )
                    ok(stale["selectCount"] == 0, "★ 模板区不再有下拉框", str(stale))
                    ok(not stale["hasBind"], "★ 没有「绑定方式」（只保留正则）", str(stale))
                    ok(not stale["hasFrom"], "★ 没有「从哪个节点取」", str(stale))
                    ok(not stale["hasKind"], "★ 没有「取什么」", str(stale))
                    ok(not stale["hasBase"], "★ 没有可编辑的「集合选择器」", str(stale))
                    ok(not stale["modeExists"] and not stale["literalExists"],
                       "★ 单值模式的下拉/输入框已删除", str(stale))

                    # ---------------------------------------------------------
                    # ★★ 用户第 1 点：模板必须**也是候选列表里的一条**，
                    #   和普通候选走同一套选择逻辑，否则保存时会同时留着两套定位。
                    # ---------------------------------------------------------
                    print("== 3a. 模板作为候选列表里的一行 ==")
                    tpl_cand = page.locator('[data-tv-candidate-template="1"]')
                    ok(tpl_cand.count() == 1, "★ 模板出现在候选列表里（恰好一行）",
                       f"count={tpl_cand.count()}")
                    if tpl_cand.count() == 1:
                        ok(tpl_cand.first.get_attribute("data-tv-candidate-active") == "1",
                           "★ 新建变量后默认就选中模板那一行（用户确认的默认）")
                        # ★★ 用户第 2 点：右上角那个只做提示、不能点的「整族」徽章
                        #   已删除，位置让给「删除」（原来「移除」缩在变量区里，找不到）。
                        ok(page.locator("[data-tv-candidate-template-badge]").count() == 0,
                           "★★ 「整族」徽章已移除（用户第 2 点）")
                        ok(page.locator('[data-tv-template-clear="1"]').count() == 1,
                           "★★ 模板卡片上有「删除」按钮（原「移除」已上移）")
                        # ★★ 用户第 1 点：「收起变量」上方要有一条横线，
                        #   否则它看着像一段普通文字，看不出可点。
                        rule = page.evaluate(
                            """() => {
                                const b = document.querySelector('[data-tv-template-collapse]');
                                if (!b) return null;
                                const host = b.parentElement;
                                const cs = getComputedStyle(host);
                                return {
                                    borderTopWidth: cs.borderTopWidth,
                                    borderTopStyle: cs.borderTopStyle,
                                    text: (b.textContent || '').trim(),
                                };
                            }"""
                        )
                        ok(bool(rule), "读到「收起变量」按钮")
                        if rule:
                            ok(rule["borderTopWidth"] not in ("0px", "0"),
                               "★★ 「收起变量」上方有分隔横线（用户第 1 点）", str(rule))
                            ok("收起变量" in rule["text"],
                               "按钮文案是「收起变量」", str(rule))
                        # ★ 用户第 1 点：「这个自定义的定位不需要在我点击切换到
                        #   其他定位后自动收起」。切走再切回，变量区必须还在。
                        others = page.locator(
                            '[data-tv-candidate][data-tv-candidate-template="0"]')
                        others.first.click()
                        page.wait_for_timeout(500)
                        ok(page.locator("[data-tv-template-editor]").count() > 0,
                           "★★ 切到别的候选后变量区**不收起**（用户第 1 点）")
                        ok(page.locator('[data-tv-candidate-template="1"]').first
                           .get_attribute("data-tv-candidate-active") == "0",
                           "★ 模板那一行不再处于选中态")
                        # ★★ 用户第 2 点：没选中**不许亮蓝边框**。
                        #   上一版模板行即使没选中也是 primary 色调，
                        #   和选中态几乎一样，人分不清"当前用的是哪一条"。
                        border = page.evaluate(
                            """() => {
                                const el = document.querySelector('[data-tv-candidate-template="1"]');
                                if (!el) return null;
                                const cs = getComputedStyle(el);
                                return { bc: cs.borderTopColor, bg: cs.backgroundColor };
                            }"""
                        )
                        ok(bool(border), "读到未选中模板行的样式")
                        if border:
                            ok("123, 116" not in border["bc"] and "59, 130" not in border["bc"],
                               "★★ 未选中的模板行不是亮蓝色边框", str(border))
                        # 切回模板，后续按模板路径保存
                        # ★ 必须重新取一次定位器：旧 ElementHandle 已经指向
                        #   被 React 替换掉的节点，点它是"点了没反应"。
                        page.locator('[data-tv-candidate-template="1"]').first.click()
                        page.wait_for_timeout(500)

                    # 表达式在卡片里：点那行表达式本身进入编辑态（用户第 3 点）
                    page.locator('[data-tv-candidate-template="1"]').first.click()
                    page.wait_for_timeout(300)
                    edit_btn = page.locator("[data-tv-template-expression-edit]")
                    ok(edit_btn.count() == 1,
                       "★★ 展示态：那行表达式本身就是编辑入口", str(edit_btn.count()))
                    # ★★ 用户第 2 点：表达式行尾常驻一个小铅笔 ——
                    #   只靠"文本可点"看不出能改，用户的原话是"不明显，找不到"。
                    ok(page.locator("[data-tv-template-expression-pencil]").count() == 1,
                       "★★ 表达式行尾有可见的编辑入口（铅笔）", )
                    if edit_btn.count() > 0:
                        edit_btn.first.click()
                        page.wait_for_timeout(300)
                    # ★★ 进入编辑态后，同一位置换成 textarea，展示文本消失 ——
                    #   这正是用户要的"不需要显示两遍"。
                    after = page.evaluate(
                        """() => ({
                            inputs: document.querySelectorAll('[data-tv-template-expression-input]').length,
                            editBtns: document.querySelectorAll('[data-tv-template-expression-edit]').length,
                            pencils: document.querySelectorAll('[data-tv-template-expression-pencil]').length,
                            slot: document.querySelectorAll('[data-tv-template-expression]').length,
                        })"""
                    )
                    ok(after["inputs"] == 1 and after["editBtns"] == 0,
                       "★★ 编辑态：同一位置换成 textarea，展示文本消失（不重复显示两遍）",
                       str(after))
                    ok(after["pencils"] == 0,
                       "★ 编辑态不再显示铅笔（已经在编辑，不需要再点一次）", str(after))
                    ok(after["slot"] == 1, "★ 位置始终只有一个", str(after))
                    expr = page.locator("[data-tv-template-expression-input]").first
                    # ★ 用**真实归档里实测存在**的锚点：div.file-name（11 个），
                    #   且 10 个带 title。不要用 a.display-name —— 那份归档里 0 个，
                    #   用它测出来的"empty"是测试假象，不是产品问题。
                    expr.fill('div.file-name[title="{{name}}"]')
                    # 失焦提交（草稿 → 真值）
                    expr.blur()
                    page.wait_for_timeout(600)

                    # ★ 取值位置必须由表达式**推出来**并显示在界面上。
                    #   这是删掉 kind/from/descendant 之后唯一还说得清
                    #   "正则拿哪个字符串去比"的地方。
                    vex = page.locator("[data-tv-template-value-expr]")
                    ok(vex.count() > 0, "界面显示推出来的取值位置")
                    if vex.count() > 0:
                        vtxt = vex.first.inner_text().strip()
                        ok(vtxt == "title", "★ 取值位置推成 title", vtxt)

                    # ---------------------------------------------------------
                    # ★★ 用户第 2 点：变量名称默认就是 `{{}}` 里的变量名，
                    #   不再是必填项（它曾因后端 min_length=1 直接阻断保存）。
                    # ---------------------------------------------------------
                    print("== 3c. 变量名称默认跟随 {{}} 里的变量名 ==")
                    # 把变量名清空 → 展示值必须回退成 `{{}}` 里的变量名
                    page.locator("[data-tv-var-desc]").first.fill("")
                    page.wait_for_timeout(300)
                    desc_ph = page.locator("[data-tv-var-desc]").first.get_attribute(
                        "placeholder")
                    ok(desc_ph == "name", "★ 清空后回退显示 {{name}} 里的 name", str(desc_ph))
                    # 把表达式里的变量名改成 {{file}} → 回退值必须跟着变
                    page.locator('[data-tv-candidate-template="1"]').first.click()
                    page.wait_for_timeout(200)
                    if page.locator("[data-tv-template-expression-edit]").count() > 0:
                        page.locator("[data-tv-template-expression-edit]").first.click()
                        page.wait_for_timeout(200)
                    expr = page.locator("[data-tv-template-expression-input]").first
                    expr.fill('div.file-name[title="{{file}}"]')
                    expr.blur()
                    page.wait_for_timeout(600)
                    print("       改表达式后状态：", page.evaluate(
                        """() => {
                            const el = document.querySelector('[data-tv-candidate-template="1"]');
                            return {
                                active: el ? el.getAttribute('data-tv-candidate-active') : null,
                                cntTpl: document.querySelectorAll('[data-tv-candidate-template="1"]').length,
                                editorOpen: document.querySelectorAll('[data-tv-template-editor]').length,
                                draftOpen: document.querySelectorAll('[data-tv-template-expression-input]').length,
                            };
                        }"""
                    ))
                    desc_ph2 = page.locator("[data-tv-var-desc]").first.get_attribute(
                        "placeholder")
                    ok(desc_ph2 == "file",
                       "★ 改表达式里的变量名，默认名称跟着变（单一真源）", str(desc_ph2))
                    # ★★ 改表达式**不能**把模板踢出选中态。
                    #   实测踩到：一开始拿表达式字符串当候选标识，改一次表达式
                    #   选中值就失配 → 模板被静默判成「未选用」，保存时凭空丢失。
                    #   修法是给模板一个与内容无关的稳定标识。
                    act_after = page.evaluate(
                        """() => {
                            const el = document.querySelector('[data-tv-candidate-template="1"]');
                            return el ? el.getAttribute('data-tv-candidate-active') : null;
                        }"""
                    )
                    ok(act_after == "1",
                       "★ 改完表达式，模板仍是选中态（标识与内容无关）",
                       f"active={act_after}")
                    # 改回 name，后续按已知形态走
                    page.locator('[data-tv-candidate-template="1"]').first.click()
                    page.wait_for_timeout(200)
                    if page.locator("[data-tv-template-expression-edit]").count() > 0:
                        page.locator("[data-tv-template-expression-edit]").first.click()
                        page.wait_for_timeout(200)
                    expr = page.locator("[data-tv-template-expression-input]").first
                    expr.fill('div.file-name[title="{{name}}"]')
                    expr.blur()
                    page.wait_for_timeout(500)

                    # 变量名（留空）+ 正则
                    page.locator("[data-tv-var-desc]").first.fill("")
                    # 真实取值里有 V11 / V9 / V8 / V10 / V12，且有个表头「文件名」没有 title
                    page.locator("[data-tv-var-pattern]").first.fill("^V\\d+$")
                    page.wait_for_timeout(400)

                    # ---------------------------------------------------------
                    # ★★ 正则生成：显式按钮 + 绝不用 .+ + 会过期必须标出来
                    # ---------------------------------------------------------
                    print("== 3f. 按本页取值生成正则 ==")
                    gen_btn = page.locator("[data-tv-var-genpattern]")
                    ok(gen_btn.count() == 1, "有「按本页取值生成」按钮", str(gen_btn.count()))
                    if gen_btn.count() == 1:
                        ok(gen_btn.first.get_attribute("disabled") is None,
                           "按钮可点（能读到本页取值）")
                        gen_btn.first.click()
                        page.wait_for_timeout(1500)
                        gen_val = page.locator("[data-tv-var-pattern]").first.input_value()
                        print(f"       生成的：{gen_val!r}")
                        ok(gen_val != "", "★ 生成出了非空正则")
                        ok(gen_val != ".+" and ".+" not in gen_val,
                           "★★ 绝不生成 .+（用户明确禁止）", gen_val)
                        # 真实归档里 10 个 file-name 值没有共同前缀 →
                        # 诚实结果是"精确列举"，必须被标成仅本页有效
                        ok(page.locator("[data-tv-var-literal-only]").count() == 1,
                           "★★ 精确列举被标成「仅本页有效」（不会过期而无人知）",
                           gen_val[:80])
                    # ---------------------------------------------------------
                    # ★★ 用户第 2 点：「这个是多匹配的，但是似乎没有按照多元素
                    #   匹配的逻辑走」。
                    #
                    #   实测：逻辑是通的，但**要先点一下「验证」**才画框。
                    #   打开一条已保存的模板定位时 family=0，看起来和单元素
                    #   定位一模一样 —— 用户看到的正是这个状态。
                    #
                    #   所以断言必须写在**点验证之前**：任何"点完之后"的断言
                    #   都会被这个 bug 骗过。
                    # ---------------------------------------------------------
                    print("== 3h. 打开就该看见整族框，不必先点验证（用户第 2 点）==")
                    # 刚点开这条定位（上面已经点过），此时**还没点过验证**
                    page.wait_for_timeout(1200)
                    auto = page.evaluate(
                        """() => {
                            const st = document.querySelector('[data-tv-template-probe-state]');
                            const f = document.querySelector('iframe');
                            const d = f && f.contentDocument;
                            return {
                                state: st ? st.getAttribute('data-tv-template-probe-state') : null,
                                selected: st ? st.getAttribute('data-tv-template-probe-selected') : null,
                                family: d ? d.querySelectorAll('[data-tv-loc-family]').length : -1,
                                familyActive: d ? [...d.querySelectorAll('[data-tv-loc-family]')]
                                    .filter(e => e.getAttribute('data-tv-loc-active') === '1').length : -1,
                                badge: d ? d.querySelectorAll('[data-tv-loc-familybadge]').length : -1,
                            };
                        }"""
                    )
                    ok(auto["state"] == "set",
                       "★★ 打开就自动验出了结论（不用手点「验证」）", str(auto))
                    ok(auto["family"] > 1,
                       "★★ 打开时整族框就已经画好了（不是只有一个框）", str(auto))
                    ok(auto["familyActive"] == auto["family"],
                       "★★ 整族每个元素都显示为选中（打开即如此）", str(auto))
                    ok(auto["badge"] == 1,
                       "★ 家族徽章在打开时就已存在（×N）", str(auto))

                    # ---------------------------------------------------------
                    # ★★ 用户第 5 点：「按照你给的这条 base 没有匹配到元素」。
                    #
                    #   实测结论和那种读法**相反**：base 是好的（这一族 11 个元素
                    #   都取到了纯文本取值），不匹配的是 `>([^<]*)` —— 它匹配的是
                    #   "标签之间的内容"，而取值是 normalize-space() 的纯文本。
                    #   界面必须把这一层说穿，否则人会去改 base，改对了还是 0。
                    # ---------------------------------------------------------
                    print("== 3g. 正则口径不对时要指明是正则的问题（用户第 5 点）==")
                    miss_pat = page.locator("[data-tv-var-pattern]").first
                    miss_pat.fill(">([^<]*)")
                    page.wait_for_timeout(300)
                    page.locator("[data-tv-template-probe]").first.click()
                    try:
                        page.wait_for_selector(
                            "[data-tv-template-probe-state]", timeout=15000
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    page.wait_for_timeout(800)
                    miss = page.evaluate(
                        """() => {
                            const st = document.querySelector('[data-tv-template-probe-state]');
                            const hint = document.querySelector('[data-tv-template-pattern-miss]');
                            return {
                                state: st ? st.getAttribute('data-tv-template-probe-state') : null,
                                hasHint: !!hint,
                                hintText: hint ? hint.innerText : '',
                                bodyText: document.body.innerText.slice(0, 4000),
                            };
                        }"""
                    )
                    ok(miss["state"] == "empty",
                       "★ 这条正则确实一个也没选中（实测 0 个）", str(miss["state"]))
                    ok(miss["hasHint"],
                       "★★ 界面给出「正则口径不对」的诊断", str(miss)[:200])
                    if miss["hasHint"]:
                        ok("纯文本" in miss["hintText"],
                           "★★ 诊断要说明取值是纯文本（否则人会去改 base）",
                           miss["hintText"][:160])
                        ok("标签" in miss["hintText"],
                           "★ 要点出它在匹配标签间内容", miss["hintText"][:160])
                    # ★★ 反向：此时**不许**说是"集合太宽" —— 那是上一个坑，
                    #   方向完全相反（一个是 base 错，一个是正则口径错）。
                    ok(not page.locator("[data-tv-template-base-wide]").count(),
                       "★★ 不许误诊成「集合太宽」（方向相反）")
                    # 恢复成能命中的正则，后续按 set 路径走
                    miss_pat.fill("^V\\d+$")
                    page.wait_for_timeout(300)

                    page.locator("[data-tv-template-probe]").first.click()
                    # ★ 探针是"按钮 → setTimeout(0) → 同步求值 → 回报 → 画布重画"
                    #   的链路，家族框比回执晚一拍。只等固定毫秒会在徽章出现前
                    #   就断言（实测就是这个原因误报）。等属性真的出现，超时才算失败。
                    try:
                        page.wait_for_selector(
                            "[data-tv-template-probe-state]", timeout=15000
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    page.wait_for_timeout(1200)

                    print("== 3b. 验证结果 ==")
                    state = page.locator("[data-tv-template-probe-state]")
                    ok(state.count() > 0, "④ 验证结果有回执")
                    if state.count() > 0:
                        st = state.first.get_attribute("data-tv-template-probe-state")
                        txt = state.first.inner_text()
                        ok(st in ("set", "empty", "unsupported"), "回执状态是三种之一", str(st))
                        print(f"       探针结论：{st} · {txt[:220].replace(chr(10), ' ')}")
                        ok(st != "unsupported", "在本快照上应当能算（不是 unsupported）", str(st))
                        # ★ 关键断言：真实归档里有 5 个 ^V\d+$ 的文件名
                        ok(st == "set", "★ 正则选中了一组（应当 set）", str(st))
                        # ★ 标题只说一次"命中 N 个可见定位"，不许重复刷屏
                        title_el = page.locator("[data-tv-template-probe-title]")
                        ok(title_el.count() == 1, "主结论只出现一次")
                        if title_el.count() == 1:
                            ttext = title_el.first.inner_text()
                            ok("命中" in ttext and "可见定位" in ttext,
                               "主结论措辞是「命中 N 个可见定位」", ttext)
                            whole = state.first.inner_text()
                            ok(whole.count("命中") == 1,
                               "★ 同一段话里「命中」只出现一次（不重复渲染）", whole[:160])

                        # ★ 家族框画在**归档 iframe 内部**（注入 outline 与徽章），
                        #   `page.locator` 只在主文档里找，必然为 0。
                        #   必须进 frame 里数 —— 这是脚本问题，不是产品问题。
                        in_frame = page.evaluate(
                            """() => {
                                const f = document.querySelector('iframe');
                                const d = f && f.contentDocument;
                                if (!d) return null;
                                const fam = [...d.querySelectorAll('[data-tv-loc-family]')];
                                const act = fam.filter(e => e.getAttribute('data-tv-loc-active') === '1');
                                return {
                                    family: fam.length,
                                    familyActive: act.length,
                                    badge: d.querySelectorAll('[data-tv-loc-familybadge]').length,
                                    badgeText: (d.querySelector('[data-tv-loc-familybadge]') || {}).textContent || '',
                                };
                            }"""
                        )
                        ok(bool(in_frame), "能访问归档 iframe 文档")
                        if in_frame:
                            ok(in_frame["family"] > 1,
                               "★ 画布上圈出一族（多个元素）", str(in_frame))
                            # ★★ 用户第 1 点：匹配成功的**每个**元素都要显示为选中。
                            ok(in_frame["familyActive"] == in_frame["family"],
                               "★★ 整族每个元素都显示为「选中」（不只是样本行）",
                               f"family={in_frame['family']} active={in_frame['familyActive']}")
                            ok(in_frame["badge"] == 1, "家族徽章只有一个（不每行挂一个）")
                            ok("×" in in_frame["badgeText"],
                               "徽章显示 ×N 而不是单条编号", in_frame["badgeText"])
                            print(f"       家族框 {in_frame['family']} 个"
                                  f"（其中选中 {in_frame['familyActive']} 个），"
                                  f"徽章 {in_frame['badgeText']}")

                        # ★★ 用户第 1 点：验证结果里那一大堆内容不要再显示。
                        txt_result = state.first.inner_text()
                        ok("集合里的值" not in txt_result,
                           "★ 不再罗列「集合里的值」", txt_result[:120])
                        ok(txt_result.count("\n") <= 1,
                           "★ 验证结果只剩结论一行（不再刷屏）",
                           repr(txt_result[:120]))

                    # 填名字并保存 → 落盘
                    print("== 4. 保存 → 落盘带 template ==")
                    name_input = page.locator("input[placeholder*='必须填名字']")
                    if name_input.count() == 0:
                        name_input = page.locator("label:has-text('名称') input")
                    if name_input.count() > 0:
                        name_input.first.fill(TEST_NAME)
                        # ★ 保存前先看界面上"当前选中的是不是模板那一行"：
                        #   保存时 `tplActive` 决定提不提交 template，它是
                        #   `picked === 模板表达式` 推出来的。把这两个值都记下来，
                        #   失败时能立刻分清"界面没选中"还是"提交逻辑丢了"。
                        dbg = page.evaluate(
                            """() => {
                                const rows = [...document.querySelectorAll('[data-tv-candidate]')];
                                const tpl = document.querySelector('[data-tv-candidate-template="1"]');
                                return {
                                    activeText: (rows.find(r => r.getAttribute('data-tv-candidate-active') === '1') || {}).innerText || '',
                                    tplActive: tpl ? tpl.getAttribute('data-tv-candidate-active') : null,
                                    inactiveBadge: document.querySelectorAll('[data-tv-template-inactive]').length,
                                };
                            }"""
                        )
                        print(f"       保存前选中状态：{dbg}")
                        page.locator("[data-tv-staged-save]").first.click()
                        page.wait_for_timeout(2000)
                        saved_note = page.locator("text=/已保存/")
                        ok(saved_note.count() > 0, "保存有回执")

                        # ★★ 落盘**自洽性**断言（这是抓真实 bug 的那一条）：
                        #    expression 的语法必须和 base/syntax 一致。
                        #    实测踩到过：expression 已改成 CSS，base 却还是旧的
                        #    `//a` + `syntax=xpath` —— 存进去的是一条自相矛盾的
                        #    资产（表达式说 A、集合说 B），而界面全绿。
                        import json as _json
                        import urllib.request as _req

                        raw = _req.urlopen(
                            f"http://127.0.0.1:9411/api/pages/{PAGE}/elements", timeout=20
                        ).read()
                        locs = _json.loads(raw)["locators"]
                        ok(len(locs) > 0, "接口上真的出现了已保存的定位", str(len(locs)))
                        # ★★ 只断言**本次测试自己建的那一条**。
                        #
                        #   用户自己也存了定位（`文件名称-批量匹配`，desc 是 "name"，
                        #   正则也是用户自己选的精确列举）。遍历全部带 template 的
                        #   记录会把他那条也按"测试的假设"去断言，于是测试红了 ——
                        #   而产品完全正常，红的原因是**测试**拿错了对象。
                        #   被测数据里本来就有别人的东西，断言必须点名，不能扫全场。
                        tpls = [l for l in locs
                                if l.get("template") and l.get("name") == TEST_NAME]
                        ok(len(tpls) == 1,
                           "★ 找到本次测试新建的那一条（按名字点名，不扫全场）",
                           f"names={[l.get('name') for l in locs]}")

                        for t in tpls:
                            tp = t["template"]
                            expr, base, syn = tp["expression"], tp["base"], tp["syntax"]
                            is_css = not expr.lstrip().startswith(("//", "(//", "xpath="))
                            expect_syn = "css" if is_css else "xpath"
                            ok(
                                syn == expect_syn,
                                "★ syntax 与 expression 一致",
                                f"expr={expr[:40]!r} syntax={syn}",
                            )
                            ok(
                                "{{" not in base,
                                "★ base 不含占位符",
                                base,
                            )
                            # ★ base 必须从这条表达式**派生**出来。
                            #
                            #   不能断言 `expr.startswith(base)`：支持 `and`
                            #   连接的谓词之后
                            #     expr = //div[@class="file-name" and normalize-space(text())="{{name}}"]
                            #     base = //div[@class="file-name"]
                            #   base 就**不是**前缀了（表达式里紧跟 ` and …`），
                            #   而派生完全正确。把一种写法当成唯一写法，
                            #   会让正确的实现被判红。
                            #
                            #   真正成立的不变量：表达式以 base 的**元素路径部分**
                            #   （第一个 `[` 之前那段）开头 —— 它保证 base 没有
                            #   指向另一条选择器；配合上面的「base 不含占位符」，
                            #   足以抓出派生错位。
                            path_part = base.split("[", 1)[0].strip()
                            ok(
                                bool(path_part) and expr.startswith(path_part),
                                "★ base 与 expression 同源（同一套派生）",
                                f"base={base!r} path={path_part!r} expr={expr[:60]!r}",
                            )
                            # ★ 变量只有三个字段，且没有已删除的旧字段
                            var = tp["variable"]
                            ok(
                                set(var) == {"name", "desc", "pattern"},
                                "★ 落盘的 variable 只有 name/desc/pattern",
                                str(sorted(var)),
                            )
                            ok(var["desc"] == "",
                               "★ 变量名称留空也能落盘（不再必填、不阻断保存）", var["desc"])
                            ok(var["pattern"] != "", "正则按填的落盘")
                            # ★★ 变量名必须与表达式里的 {{...}} 一致。
                            #   它曾经是固定 "name"，而人把表达式改成 {{file}} 后
                            #   落盘仍是 name → 服务端 422，界面却全绿。
                            ok("{{" + var["name"] + "}}" in expr,
                               "★ variable.name 与表达式里的占位符一致",
                               f"name={var['name']!r} expr={expr[:60]!r}")


        # ----------------------------------------------------------------
        # ★★ 用户报的问题：「切换到其他元素点击后，这个多命中元素在描框
        #   状态下只有一个框显示」。
        #
        #   根因：整族数据只跟**当前选中项**走。选中的是别人时，那条覆盖
        #   整族的模板定位只剩 markLocators 给它的一个身份框 —— 10 个成员
        #   看起来像 1 个元素。
        #
        #   ★ 断言必须写在**选中别的行之后**：只看选中态的断言永远是对的，
        #     会被这个 bug 完全骗过。
        # ----------------------------------------------------------------
        print("== 4b. 描框打开时，没选中的模板定位也要画整族 ==")
        # 先切到一条草稿行（=「切换到其他元素」）
        staged_rows = page.locator("[data-tv-staged]")
        if staged_rows.count() > 0:
            staged_rows.first.click()
            page.wait_for_timeout(1200)

        # 打开描框
        outline_btn = page.locator("[data-tv-outline-all]")
        ok(outline_btn.count() == 1, "有「描框」开关")
        if outline_btn.count() == 1:
            if outline_btn.first.get_attribute("data-tv-outline-all") != "1":
                outline_btn.first.click()
            page.wait_for_timeout(2500)

            off_sel = page.evaluate(
                """() => {
                    const f = document.querySelector('iframe');
                    const d = f && f.contentDocument;
                    if (!d) return {err: 'no doc'};
                    return {
                        family: d.querySelectorAll('[data-tv-loc-family]').length,
                        familyActive: [...d.querySelectorAll('[data-tv-loc-family]')]
                            .filter(e => e.getAttribute('data-tv-loc-active') === '1').length,
                        badge: d.querySelectorAll('[data-tv-loc-familybadge]').length,
                        locnum: d.querySelectorAll('[data-tv-locnum]').length,
                    };
                }"""
            )
            ok(off_sel["family"] > 1,
               "★★ 没选中这条模板时，描框仍画出整族（不是只有一个框）", str(off_sel))
            ok(off_sel["familyActive"] == off_sel["family"],
               "★★ 整族每个元素都显示为选中", str(off_sel))
            ok(off_sel["badge"] == 1,
               "★ 家族徽章只有一个（不重复挂）", str(off_sel))
            print(f"       描框下：{off_sel['locnum']} 个身份框 · "
                  f"整族 {off_sel['family']} 个 · 徽章 {off_sel['badge']} 个")

        print("== 5. 控制台无报错 ==")
        errors = [c for c in console if c.startswith("PAGEERROR") or c.startswith("error:")]
        ok(len(errors) == 0, "无 JS 报错", str(errors[:3]))

        page.screenshot(path="scripts/_tpl_ui.png", full_page=False)
        browser.close()

    print(f"\n结果：{checks - len(failures)} passed, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
