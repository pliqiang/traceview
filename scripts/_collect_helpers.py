"""E2E 共用动作：把"采集"接到"填名字并保存"。

★ 为什么需要它：采集**不再落盘**（只有填了名字并点「保存」才写
`locators.json`）。原先四个 E2E 都是"点采集 → 立刻断言出现定位行"，
那个假设已经不成立，继续按老脚本跑会全部超时（实测 4 个全红）。

统一放这里而不是各脚本抄一遍：入口一变（比如以后加"全选"），
只改一处。
"""
from __future__ import annotations

from playwright.sync_api import Page


def collect_and_save(page: Page, *, name: str = "e2e", limit: int = 8, wait_ms: int = 900) -> int:
    """点「采集」→ 给前 `limit` 条填名字 → 保存。返回填了几条。

    `limit` 默认 8：E2E 只需要"有若干条定位"用来点选与描框，
    全量采集（几十上百条）会让保存变慢，也让断言更难定位。
    """
    page.locator('button:has-text("采集")').first.click()
    page.wait_for_timeout(wait_ms)

    box = page.locator("[data-tv-collect-pending]")
    if box.count() == 0:
        return 0

    inputs = page.locator("[data-tv-collect-name]")
    total = min(inputs.count(), limit)
    for i in range(total):
        inputs.nth(i).fill(f"{name}-{i + 1}")
        page.wait_for_timeout(60)

    save = page.locator("[data-tv-collect-save]")
    if save.count() == 0:
        return 0
    save.first.click()
    page.wait_for_timeout(2000)
    return total
