"""``view/selector_blacklist``：构建哈希属性/类名黑名单（设计文档 §8）。

★ 这一层测试锁的是**契约**，不是实现：

- 契约一：``data-v-*`` / ``css-*`` 这类**构建产物**必须被挡住。挡住它们的
  理由是可测的 —— ``div[data-v-2e98c9ce]`` 在本仓库归档里命中 110 个 ``div``。
- 契约二：**不许误杀**业务语义名。``data-auto``、``file-name`` 这类名字是
  "这个元素是什么"，挡掉它们等于把 AI 能用的一等锚点全废掉。
- 契约三：空串返回 ``False``。调用方常在"属性存在性"判断里顺手调它，
  把"没有名字"当成"命中"会让所有缺属性的元素被误判。
- 契约四：配置非法时**降级而不是崩**，且是**追加**不是替换。

所以下面的断言都在问"这个词判成什么"，不问"内部有几个正则、正则原文是什么"。
"""
from __future__ import annotations

import json

import pytest

from traceview.view import selector_blacklist as bl
from traceview.view.selector_blacklist import (
    DEFAULT_ATTR_PATTERNS,
    DEFAULT_CLASS_PATTERNS,
    is_blacklisted_attr,
    is_blacklisted_class,
    load_patterns,
    selector_uses_blacklist,
)

# ---------------------------------------------------------------------------
# T2-1 默认规则
# ---------------------------------------------------------------------------


def test_default_attr_patterns_are_precompiled_regex_ready():
    """默认规则必须是**能直接编译、且整串匹配**的正则。

    ★ 这里只验"每条都编译得过、都带整串锚点"——具体是哪 6 条由
      ``is_blacklisted_attr`` 的行为测试保证。把断言写成
      ``DEFAULT_ATTR_PATTERNS == [...]`` 就是把实现当契约，改一个等价的
      写法（如 ``[0-9a-f]`` → ``\\w``）就会红，而那不该是失败。
    """
    assert len(DEFAULT_ATTR_PATTERNS) == 6
    for pat in DEFAULT_ATTR_PATTERNS:
        assert pat.startswith("^"), pat
        assert pat.endswith("$"), pat


def test_default_class_patterns_are_precompiled_regex_ready():
    assert len(DEFAULT_CLASS_PATTERNS) == 3
    for pat in DEFAULT_CLASS_PATTERNS:
        assert pat.startswith("^"), pat
        assert pat.endswith("$"), pat


def test_all_is_sorted_alphabetically():
    """``__all__`` 按字母序 —— 唯一目的就是 diff 时一眼看出漏了什么。"""
    assert list(bl.__all__) == sorted(bl.__all__)


# ---------------------------------------------------------------------------
# T2-2 属性/类名判定
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "data-v-2e98c9ce",  # Vue scoped CSS，实测本仓最泛滥的那个
        "data-v-7b55c2b4",
        "data-s-1a2b3c4d",  # Svelte
        "data-reactid",  # 老 React 内部 id
        "data-reactroot",
        "__playwright_target__",  # Playwright 内部标记（前缀语义）
        "data-tv-loc",  # 本项目自己注入的描框属性
        "data-tv-loc-active",
    ],
)
def test_blacklisted_attrs(name: str):
    assert is_blacklisted_attr(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "data-auto",  # ★ 这是**好**属性，绝不能被误杀（123 处真实测试钩子）
        "data-testid",
        "data-test",
        "data-cy",
        "title",
        "href",
        "role",
        "aria-label",
        "data-v",  # 太短，不像哈希
        "data-v-abc",  # 也不是 6 位十六进制
        "data-v-2e98c9ce-extra",  # 尾部多东西 → 不是那个属性名
        "xdata-v-2e98c9ce",  # 前缀不匹配 → 不是 Vue 的
        "data-react",  # 别把 data-reactid 的前缀当它
        "class",
        "",
    ],
)
def test_non_blacklisted_attrs(name: str):
    assert is_blacklisted_attr(name) is False


@pytest.mark.parametrize(
    "name",
    [
        "css-1a2b3c",  # emotion（前缀 + 6 位）
        "css-1x2y3z",
        "css-abcdef",
        "sc-bdVaJa",  # styled-components
        "sc-1a2b3c",
        "component-deadbeef11",  # 含长哈希（不必是前缀）
        "a1b2c3d4e5",
        "x_deadbeef",  # 哈希不要求在串首
    ],
)
def test_blacklisted_classes(name: str):
    assert is_blacklisted_class(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "file-name",  # ★ 业务语义名，实测 11 处
        "file-colum-title",
        "copyright-web",
        "menu-icon",
        "arrow-down-img",
        "active",  # 状态类不归这里管（前端另有状态词表）
        "btn",  # 短，不算哈希
        "css-",  # 只有前缀、没有哈希
        "css-0",  # 前缀像，但不足 6 位 → 不判（§8.1 的 {6,}）
        "sc-",
        "my-sc-bdVaJa-extra-long-name",  # 长的但不是那两种前缀、也没长哈希
        "_3x9fK2f1",  # 大写打破十六进制串，最长连续只到 3 位
        "",
    ],
)
def test_non_blacklisted_classes(name: str):
    assert is_blacklisted_class(name) is False


def test_empty_string_is_not_blacklisted():
    """空串返回 ``False``，**不是** ``True``。

    ★ 这条单独写是因为它最容易写反：正则 ``fullmatch("")`` 对 ``.*$`` 是
      真，对 ``+`` 是假。行为一旦反过来，所有"属性存在但没名字"的元素
      都会被判废。
    """
    assert is_blacklisted_attr("") is False
    assert is_blacklisted_class("") is False
    assert selector_uses_blacklist("") is False


def test_fullmatch_not_search():
    """判定是**整串**匹配，不是包含匹配。

    ★ 用 ``search`` 的话 ``data-v-2e98c9ce-suffix`` / ``xdata-v-2e98c9ce``
      也会命中 —— 那是另一个属性名，挡它是误杀。
    """
    assert is_blacklisted_attr("prefix-data-v-2e98c9ce") is False
    assert is_blacklisted_class("prefix-css-1a2b3c") is False
    assert is_blacklisted_class("css-1a2b3c-suffix") is False


# ---------------------------------------------------------------------------
# T2-3 selector 层面
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "selector",
    [
        "div[data-v-abc123]",  # CSS 属性
        "div[data-v-2e98c9ce]",  # 实测命中 110 个 div 的那条
        '[data-v-2e98c9ce=""]',
        "div[data-tv-loc]",
        ".css-1a2b3c",
        "div.css-1a2b3c",
        ".sc-bdVaJa",
        "//div[@data-v-abc123]",  # XPath
        "//div[@data-tv-loc]",
        "//*[@class='css-1a2b3c']",
        'div[class~="css-1a2b3c"]',  # 哈希藏在属性值里
        "div[class='sc-bdVaJa']",
        "div[class='file-name css-1a2b3c']",  # 混合也是一个命中
        "div[data-v-2e98c9ce] span.file-name",
    ],
)
def test_selector_uses_blacklist_true(selector: str):
    assert selector_uses_blacklist(selector) is True


@pytest.mark.parametrize(
    "selector",
    [
        'div[data-auto="x"]',  # ★ 好属性，不能误杀
        '[data-auto="createFile"]',
        'div[data-testid="x"]',
        ".file-name",
        "div.file-colum-title.file-name",
        "img.menu-icon.arrow-down-img",
        "#page-left span",
        "div:nth-of-type(2) > div",
        'a[href="/x"]',
        'div[title="V11"]',
        'a[href="a.b"]',  # 值里有"点"，不能被当成类名
        'div[title="css-x"]',  # 值是 class 名但属性不是 class → 不判
        "",  # 空串
        "div",  # 裸 tag
    ],
)
def test_selector_uses_blacklist_false(selector: str):
    assert selector_uses_blacklist(selector) is False


def test_selector_blacklist_covers_both_css_and_xpath():
    """同一份"用了构建哈希"的事实，两种语法都要认出来。

    ★ 单列这条是因为实现里 CSS 与 XPath 走的是两条抽取路径（``.cls`` 与
      ``[@attr]``），只测其中一条会让另一条静默失效 —— 而 AI 两种都会给。
    """
    assert selector_uses_blacklist("div[data-v-abc123]") is True  # CSS
    assert selector_uses_blacklist("//div[@data-v-abc123]") is True  # XPath
    assert selector_uses_blacklist(".css-1a2b3c") is True  # CSS 类
    assert selector_uses_blacklist("//*[@class='css-1a2b3c']") is True  # XPath 类


# ---------------------------------------------------------------------------
# T2-7 配置接入
# ---------------------------------------------------------------------------


class _Cfg:
    """替身：``load_patterns`` 只读两个字段，不需要真 ``Settings``。"""

    def __init__(self, attr: str = "", cls: str = "") -> None:
        self.ai_selector_attr_blacklist = attr
        self.ai_selector_class_blacklist = cls


def test_load_patterns_defaults_when_unset():
    attr, cls = load_patterns(_Cfg())
    assert list(attr) == list(DEFAULT_ATTR_PATTERNS)
    assert list(cls) == list(DEFAULT_CLASS_PATTERNS)


def test_load_patterns_appends_instead_of_replacing():
    """配置是**追加**。替换会让一次写错的 ``[]`` 把黑名单整个关掉，
    而"黑名单失效"没有任何报错 —— 只能靠这条测试挡。"""
    attr, cls = load_patterns(
        _Cfg(
            attr=json.dumps([r"^data-myapp-.*$"]),
            cls=json.dumps([r"^bem-[a-z0-9]+$"]),
        )
    )
    # 默认的还在
    assert DEFAULT_ATTR_PATTERNS[0] in attr
    assert DEFAULT_CLASS_PATTERNS[0] in cls
    # 追加的也在
    assert r"^data-myapp-.*$" in attr
    assert r"^bem-[a-z0-9]+$" in cls
    assert len(attr) == len(DEFAULT_ATTR_PATTERNS) + 1
    assert len(cls) == len(DEFAULT_CLASS_PATTERNS) + 1


def test_load_patterns_keeps_defaults_on_bad_json(caplog):
    """非法 JSON **不崩**，退回只用默认，并记 warning。

    ★ 这是配置项唯一的正确失败姿势：黑名单只是"更保守的过滤"，
      配置写坏不该让服务起不来；但也**不能静默** —— 否则运维会以为
      自己加的规则生效了。
    """
    with caplog.at_level("WARNING"):
        attr, cls = load_patterns(_Cfg(attr="{not json", cls="also not json"))
    assert list(attr) == list(DEFAULT_ATTR_PATTERNS)
    assert list(cls) == list(DEFAULT_CLASS_PATTERNS)
    assert "不是合法 JSON" in caplog.text


@pytest.mark.parametrize(
    "raw",
    [
        "{}",  # 不是数组
        '"^x$"',  # 是字符串不是数组
        "123",
        "null",
        "   ",
        "",
    ],
)
def test_load_patterns_tolerates_non_array_config(raw: str):
    """非数组/空值一律当"没配置"，不崩不改默认。"""
    attr, cls = load_patterns(_Cfg(attr=raw, cls=raw))
    assert list(attr) == list(DEFAULT_ATTR_PATTERNS)
    assert list(cls) == list(DEFAULT_CLASS_PATTERNS)


def test_load_patterns_skips_bad_entries_not_the_whole_list(caplog):
    """数组里坏的那一条被跳过，好的照收 —— 别让一条手滑毁掉整份配置。"""
    raw = json.dumps(["^data-ok-.*$", "(", 42, "  ^data-padded-.*$  "])
    with caplog.at_level("WARNING"):
        attr, _ = load_patterns(_Cfg(attr=raw))
    assert "^data-ok-.*$" in attr
    assert "^data-padded-.*$" in attr  # 前后空白被 strip
    assert "(" not in attr
    assert 42 not in attr


def test_configured_pattern_actually_takes_effect(monkeypatch):
    """配置追加的规则要能**真的判出 True**（不只是在列表里躺着）。

    ★ 走一次 ``env → get_settings → load_patterns`` 的真链路，避免
      "字段加了但没人读"这种接线漏掉。
    """
    from traceview import settings as st

    monkeypatch.setenv("TRACEVIEW_AI_SELECTOR_ATTR_BLACKLIST", json.dumps([r"^data-myapp-.*$"]))
    monkeypatch.setenv("TRACEVIEW_AI_SELECTOR_CLASS_BLACKLIST", json.dumps([r"^bem-[a-z0-9]+$"]))
    st.reset_settings()
    try:
        s = st.get_settings()
        assert s.ai_selector_attr_blacklist == json.dumps([r"^data-myapp-.*$"])
        assert s.ai_selector_class_blacklist == json.dumps([r"^bem-[a-z0-9]+$"])
        attr, cls = load_patterns(s)
        assert r"^data-myapp-.*$" in attr
        assert r"^bem-[a-z0-9]+$" in cls
    finally:
        st.reset_settings()
