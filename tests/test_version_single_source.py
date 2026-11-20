"""X1/X2 的回归：``SHOT_VERSION`` 单一来源 + ``validate_token_resource`` 显式设值。

两条都是"漂移型"缺陷 —— 今天两边一致，改一处忘另一处才出问题。所以测试必须
断言**结构关系**（同一对象 / 显式设值），而不是断言某个字符串字面量。
"""

from __future__ import annotations

import warnings

import pytest

# ---------------------------------------------------------------------------
# X1：SHOT_VERSION 必须只有一个来源
# ---------------------------------------------------------------------------


def test_shot_version_is_the_same_object():
    """★ ``services_pages.SHOT_VERSION`` 与 ``services_shot.SHOT_VERSION``
    必须是**同一个对象**（``is``，不是 ``==``）。

    ★ 为什么用 ``is`` 而不是 ``==``：字符串 ``==`` 在"两份独立定义、恰好值相同"
      时也成立 —— 而那正是修复前的状态（实测 ``is`` 为 False）。``==`` 抓不到
      这个缺陷，只有 ``is`` 能证明"只有一处定义"。

    ★ 为什么这件事重要：该值参与截图**缓存键**
      ``hash8 = sha1(box|viewport|scroll|SHOT_VERSION)[:8]``。两份独立定义时，
      改一处忘另一处会让同一个框算出两个缓存键，或者更糟 —— **该失效的没失效**
      （旧渲染器出的图被当成今天这套会产出的东西，那是一个会说谎的缓存）。
    """
    from traceview.api import services_pages, services_shot

    assert services_pages.SHOT_VERSION is services_shot.SHOT_VERSION, (
        "出现了两份独立的 SHOT_VERSION —— 改一处忘另一处会让截图缓存键漂移"
    )


def test_shot_version_names_stay_exported():
    """★ 合源不能把**对外名字**弄丢（``__all__`` 里两边都该还在）。

    ``services_pages.SHOT_VERSION`` 是既有对外名字，按它引用的地方不该因为
    "实现搬到 services_shot"而断掉。
    """
    from traceview.api import services_pages, services_shot

    assert "SHOT_VERSION" in services_pages.__all__
    assert "SHOT_VERSION" in services_shot.__all__


def test_shot_version_defined_in_one_module_only():
    """★ ``services_pages`` 的源码里**不该再出现** ``SHOT_VERSION = "..."`` 赋值。

    ★ 这条与 ``is`` 断言互补：``is`` 证明"现在是一个对象"，
      这条证明"以后也不会有人再写一份"（比如有人为了"方便"再定义一次，
      而 import 顺序恰好让 ``is`` 仍为 True 的那种情况）。
    """
    import inspect

    from traceview.api import services_pages

    source = inspect.getsource(services_pages)
    # 只允许 import 形式：`from traceview.api.services_shot import SHOT_VERSION`
    assignments = [
        line.strip()
        for line in source.splitlines()
        if line.strip().startswith("SHOT_VERSION")
    ]
    assert not assignments, f"services_pages 里又出现了 SHOT_VERSION 定义：{assignments}"


def test_shot_version_value_is_pinned():
    """★ 版本**字符串本身**也要钉住（``shot/1``），不是随便什么值。

    ★ 为什么需要它（反向验证时发现的）：合源之后"改一处两边都变"，所以
      ``is`` 断言在"把版本从 shot/1 改成 shot/2"时**依然绿** —— 那是对的
      （合源成功），但它意味着"有人无意中改了版本号"这件事没有测试拦。

    ★ 而改版本号的代价是**全部截图缓存失效重出**（见 services_shot 的模块头：
      "渲染器升级 → SHOT_VERSION 变 → 全部失效并重出"）。那是有意的行为，
      所以改动必须是一次**深思熟虑的提交**，不该被顺手改掉。

    ★ 因此：这条测试红的时候，先确认"是不是真的升级了渲染器"。
      是 → 连同这里一起改；不是 → 改回去。
    """
    from traceview.api import services_shot

    assert services_shot.SHOT_VERSION == "shot/1", (
        f"SHOT_VERSION 变成了 {services_shot.SHOT_VERSION!r} —— 这会让全部截图"
        "缓存失效重出。若确实升级了渲染器，连同这条断言一起改"
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("traceview.api.services_pages", "traceview.api.services_shot"),
        ("traceview.api.services_shot", "traceview.api.services_pages"),
    ],
    ids=["pages-first", "shot-first"],
)
def test_import_order_does_not_break(first, second):
    """★ 两个方向先导入都不能出环（X1 的合源前提）。

    ``services_shot`` 只依赖 ``traceview.store.layout``，而 ``services_pages``
    顶层已经反向 import 了 ``services_locators`` / ``services_regions`` ——
    那对组合才是真环（所以锁才搬去了 :mod:`traceview.api.locks`）。
    这条测试把这个前提钉住：将来若有人给 ``services_shot`` 加一条
    ``services_pages`` 的 import，这里会立刻红。
    """
    import importlib
    import subprocess
    import sys

    code = (
        f"import sys; sys.path.insert(0, r'{sys.path[0]}');"
        f"importlib.import_module({first!r});"
        f"m = importlib.import_module({second!r});"
        "print('OK')"
    )
    result = subprocess.run(
        [sys.executable, "-c", f"import importlib; {code}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, f"{first} → {second} 导入失败：{result.stderr[-400:]}"
    importlib  # noqa: B018 —— 仅用于上面的子进程代码串


# ---------------------------------------------------------------------------
# X2：validate_token_resource 必须显式设值
# ---------------------------------------------------------------------------


def test_oauth_auth_settings_sets_validate_token_resource():
    """★ 构造 ``AuthSettings`` 时**显式**传 ``validate_token_resource``。

    不传会触发 ``MCPDeprecationWarning``，且 ``mcp`` 3.0 会把默认值改成 ``True``
    —— 不显式写的话，升级当天会**突然开始拒绝 token**，现象是"所有请求 401"，
    很难第一时间联想到是这个字段的默认值变了。

    ★ 断言"仓库里写了这一行"而不是"运行时不报警"：后者依赖库版本，
      前者是我们能控制的事实。两者都测（下面还有一条 warns 断言）。
    """
    import inspect

    from traceview.api.mcp import oauth

    source = inspect.getsource(oauth)
    assert "validate_token_resource=True" in source, (
        "AuthSettings 构造里没有显式 validate_token_resource —— "
        "mcp 3.0 改默认值后会突然拒绝 token"
    )


def test_building_mcp_app_emits_no_validate_token_resource_warning():
    """★ 真构建一次 MCP 子应用，断言不再有这个具体警告。

    ★ 只筛 ``validate_token_resource`` 这一条：``_build`` 可能因为环境
      （没有 playwright / 没有数据根）产生别的 warning，那些与本次无关。
    """
    from traceview.api.mcp import oauth
    from traceview.settings import get_settings, reset_settings

    reset_settings()
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            oauth._build(get_settings())
    finally:
        reset_settings()

    offenders = [w for w in caught if "validate_token_resource" in str(w.message)]
    assert not offenders, (
        f"仍有 validate_token_resource 警告：{str(offenders[0].message)[:160]}"
    )


def test_load_access_token_reports_resource():
    """★★ ``validate_token_resource=True`` 与 ``AccessToken.resource``
    是**一对**，这条钉住配套关系。

    ★ 为什么这条必须存在（实测踩过的坑）：只加 ``validate_token_resource=True``
      而不给 ``AccessToken`` 填 ``resource``，库拿不到"这个 token 是给谁的"，
      于是 **全部 token 都被拒绝** —— 默认身份、库里自动生成的、OAuth 签发的
      三条路径全 401，12 个 MCP 测试同时变红。

      当时对这条修复的描述是"当前不改变任何行为"，那个判断是**错的**：
      这个开关一开就是真校验，不会空转。把它钉成测试后，将来有人
      "简化"掉 load_access_token 里的 resource= 会立刻红。
    """
    import inspect

    from traceview.api.mcp import oauth

    source = inspect.getsource(oauth.TraceOAuthProvider.load_access_token)
    # 三条返回分支（默认身份 / 自动生成 / OAuth 签发）都要带 resource
    assert source.count("resource=resource") == 3, (
        "load_access_token 的每条返回分支都必须带 resource= —— "
        "少一条，那条路径的 token 就会 401"
    )


def test_auth_settings_resource_server_url_matches_provider_resource():
    """★ ``AuthSettings.resource_server_url`` 必须等于 provider 报的 resource。

    ★ 两边不一致（例如 provider 填旧域名、AuthSettings 用新域名）会让
      **全部 token 失效**，而现象只是"401"，极难定位到是这两处对不齐。

    ★ 为什么能断言"相等"：两者都取自 ``settings.mcp_endpoint``（同一份配置）。
      这条测试的价值在于：它会在有人给其中一处换来源时立刻红。
    """
    import inspect

    from traceview.api.mcp import oauth

    source = inspect.getsource(oauth._build)
    assert "resource_server_url=settings.mcp_endpoint" in source, (
        "AuthSettings 的 resource_server_url 不再取自 settings.mcp_endpoint —— "
        "与 provider 报的 resource 可能对不齐"
    )
    provider_src = inspect.getsource(oauth.TraceOAuthProvider.load_access_token)
    assert "resource = self.settings.mcp_endpoint" in provider_src, (
        "provider 报的 resource 不再取自 settings.mcp_endpoint —— "
        "与 resource_server_url 可能对不齐"
    )
