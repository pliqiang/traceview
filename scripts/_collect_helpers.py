"""E2E 共用动作：把"采集"接到"填名字并在详情列保存"。

★ 为什么需要它：采集**不再落盘**。界面走过三版：

1. 采集即落盘 —— 留下 75 条 name 全空的垃圾标注；
2. 采集进"草稿盒"，填名字后点标题栏的「保存 N」才整批落盘 —— 从"点采集"
   到"看见列表"中间隔了一层界面；
3. **当前**：采集结果**直接成为定位列表里的行**（标「新」/未保存），点它
   在详情列填名字，在详情列点「保存」才写库。一条一条存。

统一放这里而不是各脚本抄一遍：入口一变（比如以后加"全选"），只改一处。
"""
from __future__ import annotations

from playwright.sync_api import Page


def collect_and_save(page: Page, *, name: str = "e2e", limit: int = 8, wait_ms: int = 900) -> int:
    """点「采集」→ 逐条：点未保存行 → 在详情列填名字 → 保存。返回存了几条。

    `limit` 默认 8：E2E 只需要"有若干条定位"用来点选与描框，
    全量保存（几十上百条）会让脚本变慢，也让断言更难定位。
    """
    page.locator('button:has-text("采集")').first.click()
    page.wait_for_timeout(wait_ms)

    rows = page.locator("[data-tv-staged]")
    total = min(rows.count(), limit)
    if total == 0:
        return 0

    for i in range(total):
        # ★ 每轮都重新取第一行：保存成功后这一行会从"未保存"变成普通行，
        #   列表 DOM 会变，缓存的 locator 会指到已经不存在/错位的节点。
        row = page.locator("[data-tv-staged]").first
        if row.count() == 0:
            break
        row.locator("button").first.click()
        page.wait_for_timeout(300)

        # 详情面板认 `data-tv-staged-save` 所在的那个面板：靠它定位输入框，
        # 不用"页面上第一个 input"那种会抓到搜索框的宽选择器。
        save = page.locator("[data-tv-staged-save]")
        if save.count() == 0:
            break
        panel = save.first.locator("xpath=ancestor::*[@data-tv-float or @data-tv-docked]")
        name_input = panel.locator("input").first
        if name_input.count() == 0:
            break
        name_input.fill(f"{name}-{i + 1}")
        page.wait_for_timeout(120)

        save.first.click()
        page.wait_for_timeout(900)

    page.wait_for_timeout(600)
    return total
