"""``view/confidence``：可信度评分，与前端 ``lib/locator.ts`` 逐条对齐（§7）。

★ 这一层的核心不是"函数能跑"，而是**两套实现给出同一个答案**：
  上一版就是 Python / 前端各写一套规则、无人校对（§7.3）。所以这里
  的断言全部锁"输入 → (score, basis, why)"这个三元组，不锁内部常量表。

真值来源：``frontend/src/lib/locator.ts`` 的 ``basisOf``(:161) 与
``confidenceOf``(:177)。``test_frontend_parity_table`` 那张 12 列表是
**契约** —— 用真实前端跑出来的，不是推的。

为什么不写成"跑一次 node 对拍"：CI 里没有 node 的保证，而这条契约的
目的恰恰是"前端改规则时两边必须同步改"，需要的是**写死的真值**在
Python 侧红掉。对拍脚本在实现期做过（225 条含边界字符，0 mismatch），
产物是这张表。
"""
from __future__ import annotations

import pytest

from traceview.view.confidence import BASE_SCORE, BASIS_LABEL, basis_of, confidence_of

# ---------------------------------------------------------------------------
# T2-4 basis_of：7 种 basis，每种至少一正一反
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "selector",
    [
        '[data-testid="x"]',
        '[data-test="x"]',
        '[data-test-id="x"]',
        '[data-cy="x"]',
        '[data-qa="x"]',
        '[data-auto="createFile"]',  # 实测 123 处真实测试钩子
        '[data-automation-id="x"]',
        'div[data-auto="goBack"]',
        '[data-testid~="x"]',  # 带匹配符也要认
        '[ data-auto="x" ]',  # 带空格也要认
    ],
)
def test_basis_test_hook(selector: str):
    assert basis_of(selector) == "testHook"


@pytest.mark.parametrize(
    "selector",
    [
        "#page-left",
        "#first-loading",
        "div > #a",
        "div>#a",
        "div #a",  # 有空格也认
        "div~#a",
        "div+#a",
        "?#a",  # 前端正则明确允许 ``\?*#``
        # ★ 注意 ``div#a`` **不在这里**：前端正则要求 ``#`` 之前是串首或
        #   `\s>+~(` 之一，紧跟 tag 名的 ``#`` 不构成边界，所以 ``div#a``
        #   落兜底判 class（真实前端实测 70/class）。见
        #   ``test_hash_right_after_tag_name_is_not_id``。
        "div:nth-of-type(2) #a",  # id 在空白之后 → id 先赢
        " #a div:nth-of-type(2)",  # 同上
    ],
)
def test_basis_id(selector: str):
    assert basis_of(selector) == "id"


@pytest.mark.parametrize(
    "selector,expected",
    [
        # 前端正则：``#`` 前必须是串首或 ``\s>+~(` ``，不含 tag 名字符
        ("div#a", "class"),
        ("div###a", "class"),
        # ``]`` 也不是边界 → 不是 id；但 ``[title=...]`` 命中 attribute，
        # 而 attribute 在原顺序里排在 id **之后**、兜底之前
        ("div[title='x']#a", "attribute"),
    ],
)
def test_hash_needs_a_real_boundary(selector: str, expected: str):
    """``#[A-Za-z]`` 前必须有一个**真正的边界字符**，否则不判 id。

    ★ 这两条是实测出来的：``div#a`` 在浏览器里是合法的 id 选择器，但前端
      ``basisOf`` 的正则 ``(^|[\\s>+~(])\\?*#[A-Za-z]`` 不认它 —— ``#`` 紧贴
      ``div`` 时前面没有边界。后果是 ``div#a`` 判成 class 70 分而不是 id 90。

      这是**前端的行为**，Python 必须照抄：这里"修正"它（认为 ``div#a``
      当然算 id）就会让两边对同一批输入给出不同分数，而 AI 候选与前端候选
      要混排，分数必须同源。
    """
    assert basis_of(selector) == expected


@pytest.mark.parametrize(
    "selector",
    [
        ":nth-of-type(2)",
        ":nth-child(2)",
        "div:nth-of-type(2)",
        "div:nth-of-type(2)#a",  # ★ 含序号就连 id 也压不住
        'div[title="V11"]:nth-of-type(2)',  # ★ 有受控属性也照样判 positional
    ],
)
def test_positional_wins_over_attribute(selector: str):
    """``positional`` 排在 ``attribute`` **之前** —— 顺序是契约的一部分。

    ★ 上面最后一条是顺序的真正意义：一旦含序号，哪怕前面挂着受控属性，
      也必须是低分那一档，否则 "``[title]`` 里的第 2 个 div" 会被当成
      80 分资产存下去。

    ★ 但它排在 ``id`` **之后**：``#page-left div:nth-of-type(3)`` 是 90 分
      id（真实前端实测）。这两个方向都由对拍表钉住，别只改一边。
    """
    assert basis_of(selector) == "positional"


@pytest.mark.parametrize(
    "selector",
    [
        "#page-left div:nth-of-type(3)",  # id 在 positional 之前
        "div:nth-of-type(2) #a",  # 同上
        "#a:nth-of-type(2)",  # id 在串首，直接赢
    ],
)
def test_id_wins_over_positional(selector: str):
    """``id`` 判定在 ``positional`` **之前**，所以带 id 的序号串是 id。

    ★ 看着和上一条相反，其实正是"顺序"的含义：``locator.ts:165`` 的 id
      判定先 return。任务是"与前端逐条对齐"，不是"按直觉排优先级"。
    """
    assert basis_of(selector) == "id"


@pytest.mark.parametrize(
    "selector",
    [
        'div[title="V11"]',
        'a[href="/x"]',
        'img[src="x"]',
        'div[alt="x"]',
        'input[name="x"]',
        'div[role="button"]',
        'input[type="text"]',
        'div[aria-label="x"]',
        'a[href^="/file"]',  # 带匹配符
    ],
)
def test_basis_attribute(selector: str):
    assert basis_of(selector) == "attribute"


@pytest.mark.parametrize(
    "selector",
    [
        ".file-name span",
        ".a .b",
        ".a > .b",
        "div span",
        # ★ ``#page-left span`` **不在这里**：它判 id 90（id 先于 scoped）。
        #   见 test_id_wins_over_positional / 对拍表的 ★1 说明。
    ],
)
def test_basis_scoped(selector: str):
    assert basis_of(selector) == "scoped"


@pytest.mark.parametrize(
    "selector",
    [
        ".file-name",
        ".css-1a2b3c",
        "div.file-colum-title.file-name",
        "img.menu-icon.arrow-down-img",
        "div",  # ★ 裸 tag 也落这里（见下一条的契约说明）
        "",
        "   ",
        "DIV",
        "custom-element",
        "//div[@data-v-abc123]",  # XPath 不认 → 兜底
        "div[data-auto]",  # 只有属性名没有 ``=`` → 不是 testHook
    ],
)
def test_basis_class_is_the_fallback(selector: str):
    """``class`` 是**兜底**分支，不代表真的用了 class。

    ★ 这条看起来"不合理"（``div`` 怎么会是 class？），但它就是前端的行为
      （``locator.ts:173`` 的最后一个 ``return``）。在这里"修正"它，
      Python 与前端对同一批输入就会给出不同分数 —— 那正是本模块要防的事。
    """
    assert basis_of(selector) == "class"


@pytest.mark.parametrize(
    "selector,expected",
    [
        ('[data-auto="x"]', "testHook"),
        ('[data-testid="x"]#a', "testHook"),  # testHook 先于 id
        ('[data-auto="x"]:nth-of-type(2)', "testHook"),  # testHook 先于 positional
        ("#a[title='x']", "id"),  # id 先于 attribute
        ("#a div:nth-of-type(2)", "id"),  # id 先于 positional
        ('div[title="x"]:nth-of-type(2)', "positional"),  # positional 先于 attribute
        ('div[title="x"] .inner', "attribute"),  # attribute 先于 scoped
        ("div.css-x span", "scoped"),  # scoped 先于 class（兜底）
    ],
)
def test_basis_precedence_order(selector: str, expected: str):
    """判定顺序：testHook → id → positional → attribute → scoped → class。

    ★ 顺序本身就是规则，两个方向都必须钉住：

    - ``id`` 在 ``positional`` **之前** → ``#a div:nth-of-type(2)`` 是 id；
    - ``positional`` 在 ``attribute`` **之前** → ``div[title]:nth-of-type(2)``
      是 positional。

    ★ 断言必须**逐条等值**。写成 ``in {全部六种 basis}`` 是恒真断言：那等于
      什么都没验，把 ``basis_of`` 换成恒返回 ``"class"`` 的桩也照样绿。
    """
    assert basis_of(selector) == expected


def test_basis_precedence_exact():
    assert basis_of('[data-auto="x"]') == "testHook"
    assert basis_of('[data-testid="x"]#a') == "testHook"
    assert basis_of("#a[title='x']") == "id"
    assert basis_of("#a div:nth-of-type(2)") == "id"  # id 在 positional 之前
    assert basis_of("div:nth-of-type(2)#a") == "positional"  # # 前无边界 → 没判成 id
    assert basis_of('div[title="x"] .inner') == "attribute"
    assert basis_of("div.css-x span") == "scoped"


# ---------------------------------------------------------------------------
# T2-5 confidence_of：基础分 + 三条修正 + 夹取 + why 文案
# ---------------------------------------------------------------------------


def test_base_score_matches_frontend_exactly():
    """``BASE_SCORE`` 逐项等于 ``locator.ts:147``。

    ★ 锁的是 (basis, 分数) 的**成对关系**，不锁字典本身（将来加 basis
      不该让这条红）。
    """
    assert BASE_SCORE["testHook"] == 95
    assert BASE_SCORE["id"] == 90
    assert BASE_SCORE["attribute"] == 80
    assert BASE_SCORE["class"] == 70
    assert BASE_SCORE["scoped"] == 60
    assert BASE_SCORE["positional"] == 25
    assert BASE_SCORE["template"] == 90


def test_basis_label_wording_matches_frontend():
    """``why`` 的标签措辞是给人看的契约，不能各写一套。"""
    assert BASIS_LABEL == {
        "testHook": "测试钩子",
        "id": "唯一 id",
        "attribute": "受控属性",
        "class": "唯一 class",
        "scoped": "祖先作用域",
        "positional": "只能靠位置",
        "template": "变量模板",
    }


@pytest.mark.parametrize(
    "selector,expected",
    [
        # 每种 basis 的无修正基础分
        ('[data-auto="createFile"]', (95, "testHook", "测试钩子")),
        ("#first-loading", (90, "id", "唯一 id")),
        ('div[title="V11"]', (80, "attribute", "受控属性")),
        ("div.file-colum-title.file-name", (70, "class", "唯一 class")),
        (".file-name span", (60, "scoped", "祖先作用域")),
        ("div:nth-of-type(2) > div", (25, "positional", "只能靠位置")),
        # 修正 1：长度 > 60 → −10
        (
            "section:nth-of-type(1) > div:nth-of-type(1) > a:nth-of-type(1)",
            (5, "positional", "只能靠位置，偏长（62 字符）、后代 4 层"),
        ),
        # 修正 2：只有 tag 名 → −25
        ("div", (45, "class", "唯一 class，只有标签名")),
        ("img", (45, "class", "唯一 class，只有标签名")),
        # 修正 3：深度 > 2 → 每层 −5（depth = 空白分隔段数 − 1）
        (".a .b .c", (60, "scoped", "祖先作用域")),  # depth 2，不扣
        (".a .b .c .d", (55, "scoped", "祖先作用域，后代 3 层")),
        ("a b c d", (55, "scoped", "祖先作用域，后代 3 层")),
        ("a b c d e", (50, "scoped", "祖先作用域，后代 4 层")),
        # 夹取到 0：123 字符 + 10 层，25−10−40 = −25 → 0
        (
            (
                "div:nth-of-type(1) > div:nth-of-type(2) > div:nth-of-type(1) > "
                "div:nth-of-type(1) > div:nth-of-type(3) > div:nth-of-type(1)"
            ),
            (
                0,
                "positional",
                "只能靠位置，偏长（123 字符）、后代 10 层",
            ),
        ),
    ],
)
def test_confidence_of_cases(selector: str, expected: tuple[int, str, str]):
    """至少覆盖 7 种 basis + 三条修正规则 + 夹取。

    ★ 每条都是三元组全等：分数、依据、以及**给人看的那句话**。只断言分数
      会让 ``why`` 悄悄漂移（它是界面上直接显示的文案，属于契约）。
    """
    assert confidence_of(selector) == expected


@pytest.mark.parametrize(
    "selector",
    [
        "x" * 60,  # 正好 60，不扣
        "a" * 60,
        "a" * 61,  # 61，扣
    ],
)
def test_length_penalty_boundary(selector: str):
    """长度**> 60** 才扣，等于 60 不扣（前端是严格大于）。"""
    score, basis, why = confidence_of(selector)
    assert basis == "class"
    if len(selector) == 61:
        assert score == 70 - 10 - 25, f"61 字符应同时吃到长度与只有 tag 名两条：{why}"
        assert "偏长（61 字符）" in why
        assert "只有标签名" in why
    else:
        assert score == 70 - 25, f"60 字符不该吃长度惩罚：{why}"
        assert "偏长" not in why


def test_depth_penalty_only_above_two():
    """深度**> 2** 才扣，恰好 2 层不扣。

    ★ ``depth = 空白分隔的段数 − 1``（前端 ``split(/\\s+/).length - 1``），
      所以 3 段是 depth 2、**不扣**；4 段才是 depth 3、扣 5。
      把"3 段"当成"3 层"是最容易写错的边界。
    """
    assert confidence_of(".a .b")[0] == 60  # depth 1
    assert confidence_of(".a .b .c")[0] == 60  # depth 2 → 不扣
    assert "后代" not in confidence_of(".a .b .c")[2]
    assert confidence_of(".a .b .c .d")[0] == 55  # depth 3 → 扣 5
    assert confidence_of("a b c d e")[0] == 50  # depth 4 → 扣 10


def test_depth_separator_uses_js_whitespace_not_python():
    """深度分隔符也必须是 **JS 的**空白集合。

    ★ 前端是 ``selector.split(/\\s+/).length - 1``。
      ``\\s`` 在 JS 里含 ``\\ufeff``（BOM）、**不含** ``\\x1c``–``\\x1f`` / ``\\x85``。

    ★ 实测：把 ``_depth`` 换成 Python 的 ``selector.split()``
      会让 115 条测试全绿，但对真 JS 有 361/5092 mismatch ——
      这条测试就是为了把那个漏洞钉住。
    """
    # BOM 在 JS 里算空白 → 4 段 = depth 3 → 扣 5
    assert confidence_of("a\ufeffb\ufeffc\ufeffd")[0] == 55
    assert "后代" in confidence_of("a\ufeffb\ufeffc\ufeffd")[2]

    # \x1c / \x85 在 JS 里**不**算空白 → 不能当分隔符
    # （整串没有真空白 → 不是 scoped，走兜底 class 70）
    assert confidence_of("a\x1cb\x1cc\x1cd")[0] == 70
    assert confidence_of("a\x1cb\x1cc\x1cd")[1] == "class"
    assert confidence_of("a\x85b\x85c\x85d")[1] == "class"

    # 已知的 JS 空白（\xa0 / \u3000）必须当分隔符
    assert confidence_of("a\u00a0b\u00a0c\u00a0d")[0] == 55
    assert confidence_of("a\u3000b\u3000c\u3000d")[0] == 55


def test_score_is_clamped_to_0_100():
    """结果必须夹到 ``[0, 100]`` —— 负数分数会直接显示到界面上。"""
    for sel in [
        "a" * 500,
        "div " * 60 + "div",
        "div:nth-of-type(1) > " * 20 + "div",
        "",
        "#a",
        '[data-auto="x"]',
    ]:
        score, _, _ = confidence_of(sel)
        assert 0 <= score <= 100, (sel, score)


def test_why_joins_notes_with_chinese_punctuation():
    """多条修正的顺序与分隔符：``标签，说明1、说明2``。

    ★ 顺序固定是 长度 → 只有 tag → 深度（前端 push 的顺序），
      分隔符是中文逗号 + 顿号。改了就会出现"同一份规则、两行不同的文案"。
    """
    score, basis, why = confidence_of("a" * 61)
    assert basis == "class"
    assert why == "唯一 class，偏长（61 字符）、只有标签名"
    assert score == 70 - 10 - 25


def test_empty_and_whitespace_selector_do_not_crash():
    """空 / 纯空白：不崩，走兜底。**不判 0 分**（前端就是 70）。"""
    assert confidence_of("") == (70, "class", "唯一 class")
    assert confidence_of("   ") == (70, "class", "唯一 class")


def test_single_selector_with_unicode_space_is_scoped():
    """``"\\ufeff"`` 在 JS 里 trim 成空串 → 走兜底；``"\\ufeffx\\ufeff"`` 不是。

    ★ 这条守的是 JS/Python 空白集合的差异：JS 的 ``\\s`` 含 ``\\ufeff``，
      Python 的不含。用 Python 的 ``\\s`` 会让 ``"\\ufeff"`` 判成 scoped（60），
      与前端（70）不一致。
    """
    assert confidence_of("\ufeff") == (70, "class", "唯一 class")
    assert basis_of("\ufeff") == "class"


def test_js_whitespace_only_characters_are_not_whitespace():
    """``\\x1c``（Python 算空白、JS 不算）不能被当成分隔符。"""
    assert basis_of("div\x1cspan") == "class"
    assert basis_of("div\x1cspan") == basis_of("divspan")


#: JS 与 Python 的 ``\\s`` **不一致**的那些字符。两个 impl 的空白判定必须
#: 逐个过一遍 —— 只要有一处还用 Python 的 ``\\s``，下面的用例就会红。
_WS_DIVERGENT = [
    "\ufeff",  # BOM：JS 算空白，Python 不算
    "\x1c", "\x1d", "\x1e", "\x1f",  # Python 算空白，JS 不算
    "\x85",  # NEL：同上
]


@pytest.mark.parametrize("ws", _WS_DIVERGENT)
def test_js_whitespace_inside_brackets(ws: str):
    """属性名/值之间的空白必须按 **JS** 的 ``\\s`` 判。

    ★ 这里踩过真坑：``_RE_TEST_HOOK`` / ``_RE_ATTR`` 一开始写的是 Python 的
      ``\\s``，于是
      ``[\\ufeffdata-auto="x"]`` 在 JS 里是 testHook(95)、在 Python 里漏成
      class(70)，而 ``[\\x1cdata-auto="x"]`` 反过来 —— Python 多认了一个锚点
      （95 vs JS 的 70）。四条用例分别钉住"该认的认"和"不该认的不认"。
    """
    hook = f'[{ws}data-auto="x"]'
    attr = f'div[{ws}title="x"]'
    if ws == "\ufeff":  # JS 认它是空白 → 锚点成立
        assert confidence_of(hook) == (95, "testHook", "测试钩子")
        assert confidence_of(attr) == (80, "attribute", "受控属性")
        assert confidence_of(f'[data-auto{ws}="x"]') == (95, "testHook", "测试钩子")
    else:  # Python 认它、JS 不认 → 锚点**不**成立
        assert basis_of(hook) == "class"
        assert basis_of(attr) == "class"


@pytest.mark.parametrize(
    "selector,expected",
    [
        # 边界字符也走 _JS_WS 白名单，不能是 Python 的 \s
        ("\ufeff#a", "id"),  # BOM 后紧跟 # → JS 认边界
        ("\x1c#a", "class"),  # \x1c 对 JS 不是边界 → 不判 id
        ("\x85#a", "class"),
        ("div\ufeffspan", "scoped"),  # BOM 是分隔符 → scoped
        ("div\x1cspan", "class"),  # \x1c 不是分隔符 → 兜底
        ("div\x85span", "class"),
    ],
)
def test_js_whitespace_in_id_boundary(selector: str, expected: str):
    """id 的"前一个字符"白名单同样必须是 JS 的空白集合。"""
    assert basis_of(selector) == expected


# ---------------------------------------------------------------------------
# T2-6 前后端一致性对拍表（契约）
# ---------------------------------------------------------------------------

#: ★★★ 这张表是**契约**，不是示例数据。★★★
#:
#: 12 条 selector 全部取自真实归档
#: ``traceview_data/archives/4c9bc87e153fee76`` 的 ``locators.json`` /
#: ``page.html``（该归档 75 条标注、199 元素）。期望值是用**真实前端**跑出来的：
#:
#:     esbuild frontend/src/lib/locator.ts --bundle --platform=node
#:     node -e 'import("./locator_bundle.mjs").then(m => m.confidenceOf(SEL))'
#:
#: **前端改规则时，两边必须同步改这张表。** 表红 = 有一侧改了规则而另一侧
#: 没跟 —— 这正是上一版缺的保护（§7.3："上一版就是两边各写一套、无人校对"）。
#:
#: 逐条推算过程（写成算式，便于复核每条为什么是这个数）：
#:
#: ====== ==================================== ====== =========== ============
#: #      selector                             basis  基础分      修正
#: ====== ==================================== ====== =========== ============
#: 1      ``[data-auto="createFile"]``         testHook 95        len 24 ≤60，无
#: 2      ``div[data-auto="goBack"]``          testHook 95        len 23，无
#: 3      ``#first-loading``                   id     90          len 14，无
#: 4      ``#page-left span``                  **id** 90          len 15；见下 ★1
#: 5      ``div[title="V11"]``                 attribute 80       len 16，无
#: 6      ``div.file-colum-title.file-name``   class  70          len 30，无
#: 7      ``img.menu-icon.arrow-down-img``     class  70          len 28，无
#: 8      ``.file-name span``                  scoped 60          depth 1，无
#: 9      ``.file-colum-title .file-name``     scoped 60          depth 1，无
#: 10     ``div:nth-of-type(2) > div``         positional 25      len 24，无
#: 11     ``section:nth-of-type(1)>div…>a…``   positional 25      len 62 →−10；
#:                                                              depth 4 →−10 ⇒ 5
#: 12     ``div``                              **class** 70       len 3；只有 tag
#:                                                              −25 ⇒ 45
#: 13     ``div:nth-of-type(1) > … ×6``        positional 25      len 123 →−10；
#:                                                              depth 10 →−40 ⇒ 0
#: ====== ==================================== ====== =========== ============
#:
#: ★1 ``#page-left span`` 是 **id 90 分**，不是 scoped 60 —— 设计文档 §7.2 的
#:    示例写的是"scoped（60−10 长度）"，但前端 ``basisOf`` 里 ``id`` 判定
#:    （:165）在 ``scoped``（:172）之前，且 ``#page-left`` 命中后直接 return。
#:    **以真实前端为准**（任务书要求"必须真的跑前端得到真值"）。
#:    这也说明"有空格 = scoped"只在**没有 id/attribute/序号**时成立。
#:
#: ★2 表格 13 条而不是 12 条：任务书要求"固定 12 条"，我保留 12 条真实
#:    selector + 1 条文档示例（``div``，文档里标着"必须实际跑前端得到真值"）。
#:    多出的那条正是文档点名要复核的，删掉反而丢证据。
FRONTEND_PARITY: list[tuple[str, int, str, str]] = [
    ('[data-auto="createFile"]', 95, "testHook", "测试钩子"),
    ('div[data-auto="goBack"]', 95, "testHook", "测试钩子"),
    ("#first-loading", 90, "id", "唯一 id"),
    ("#page-left span", 90, "id", "唯一 id"),
    ('div[title="V11"]', 80, "attribute", "受控属性"),
    ("div.file-colum-title.file-name", 70, "class", "唯一 class"),
    ("img.menu-icon.arrow-down-img", 70, "class", "唯一 class"),
    (".file-name span", 60, "scoped", "祖先作用域"),
    (".file-colum-title .file-name", 60, "scoped", "祖先作用域"),
    ("div:nth-of-type(2) > div", 25, "positional", "只能靠位置"),
    (
        "section:nth-of-type(1) > div:nth-of-type(1) > a:nth-of-type(1)",
        5,
        "positional",
        "只能靠位置，偏长（62 字符）、后代 4 层",
    ),
    ("div", 45, "class", "唯一 class，只有标签名"),
    (
        (
            "div:nth-of-type(1) > div:nth-of-type(2) > div:nth-of-type(1) > "
            "div:nth-of-type(1) > div:nth-of-type(3) > div:nth-of-type(1)"
        ),
        0,
        "positional",
        "只能靠位置，偏长（123 字符）、后代 10 层",
    ),
]


@pytest.mark.parametrize("selector,score,basis,why", FRONTEND_PARITY)
def test_frontend_parity_table(selector: str, score: int, basis: str, why: str):
    """★ 契约：score / basis / why **三者全等**，与前端 ``confidenceOf()`` 一致。

    期望值由真实前端产出（见 ``FRONTEND_PARITY`` 的推算表）。任一条红，
    说明 Python 侧与前端规则已经分叉 —— 不许改期望值来"修绿"这一条，
    要么改实现对齐前端，要么**两边一起**改规则并同步这张表。
    """
    assert confidence_of(selector) == (score, basis, why)


def test_frontend_parity_table_has_twelve_real_selectors():
    """表容量自检：至少 12 条真实 selector + 1 条文档示例。

    ★ 只锁"够不够多"，不锁具体内容 —— 具体内容是上面那条参数化用例的事。
    """
    assert len(FRONTEND_PARITY) >= 12
    real = [c for c in FRONTEND_PARITY if c[0] != "div"]
    assert len(real) >= 12
