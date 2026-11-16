"""R3：运行时/工具注入标记不得当锚点（前后端两侧同一判据）。"""

import pytest

from traceview.view import candidates as view_candidates


@pytest.mark.parametrize(
    "selector",
    [
        "[__playwright_checked_]",
        "div[__playwright_checked_]",
        "[__puppeteer_x]",
        "[__selenium_y]",
        "#id.__playwright_checked_",
        "[data-tv-loc]",
        ".tvr-outline",
    ],
)
def test_injected_marks_are_rejected(selector):
    """★ 我们注入的 + 回放工具注入的，**都不能当锚点**。

    为什么必须挡：它们在生成候选的那一刻存在于 DOM 里（描框打开 / Playwright
    接管），但**不属于页面本身**。拿出去在真实页面上求值 hits=0，
    而生成时它们往往"唯一命中" —— 于是一个用不了的选择器被当成可用答案。

    实测的坑：真实归档 ``798520b78c89ebca`` 里出现过 ``[__playwright_checked_]``。
    """
    assert view_candidates._has_disallowed_mark(selector) is True


@pytest.mark.parametrize(
    "selector",
    [
        "[data-testid]",
        "#normal-id",
        ".item",
        "div.box",
        # 边界：标记出现在**名字中间**时不该误杀
        "[x__playwright_foo]",
        "#a__playwright_b",
    ],
)
def test_normal_selectors_are_kept(selector):
    """正常的锚点不能误杀（``__playwright_`` 出现在名字中间不算标记开头）。"""
    assert view_candidates._has_disallowed_mark(selector) is False


def test_runtime_pattern_is_separate_from_our_mark():
    """两条规则**分开**，不合并成一个正则。

    ★ 理由：来源不同（我们 vs 回放工具），将来会分别演进 —— 我们的前缀会改，
      工具的名字由工具决定。合并会让"改一个"必然影响另一个。
    """
    assert view_candidates.OUR_MARK_PATTERN is not view_candidates.RUNTIME_MARK_PATTERN
    # 各自只匹配自己那一类
    assert view_candidates.OUR_MARK_PATTERN.search("[data-tv-loc]")
    assert not view_candidates.OUR_MARK_PATTERN.search("[__playwright_checked_]")
    assert view_candidates.RUNTIME_MARK_PATTERN.search("[__playwright_checked_]")
    assert not view_candidates.RUNTIME_MARK_PATTERN.search("[data-tv-loc]")


def test_frontend_and_backend_patterns_agree():
    """★ 前端 ``locator.ts`` 与后端 ``candidates.py`` 的正则**逐字一致**。

    为什么必须一致：前端上报的候选和后端复算的候选会**并排展示**。两侧判据
    不同会出现"同一元素上报里有、复算里没有"，而那种分歧无法自查
    （两个看起来都对，只是不一样）—— 这正是这个模块存在的全部理由。
    """
    from pathlib import Path

    ts = Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib" / "locator.ts"
    if not ts.is_file():  # 前端源码不在（如后端单独发布）
        pytest.skip("前端源码不在，跳过跨语言一致性检查")
    source = ts.read_text(encoding="utf-8")

    # 后端正则的 pattern 字符串必须原样出现在 TS 里
    backend = view_candidates.RUNTIME_MARK_PATTERN.pattern
    assert backend in source, (
        f"前端 locator.ts 里找不到与后端相同的 RUNTIME_MARK_PATTERN：{backend!r}"
    )
    # 我们自己的那条也照旧一致
    assert view_candidates.OUR_MARK_PATTERN.pattern in source
