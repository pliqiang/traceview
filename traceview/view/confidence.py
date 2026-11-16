"""可信度评分：一条候选定位"有多值得信"，0–100。

与前端 **逐条对齐**
==================

真值来源：``frontend/src/lib/locator.ts`` 的 ``basisOf``（:161）与
``confidenceOf``（:177）。两边必须是**同一套规则**，否则 AI 候选与前端候选
一起排序时分数不可比 —— 上一版就是两边各写一套、无人校对
（``docs/ai-locator-v3-plan.md`` §7.3）。

本文件不做任何"改进"，包括看起来不合理的部分，都是**刻意的**：

- ``""``（空 selector）算 ``class`` 70 分，不算 0 —— 前端就是这么算的
  （:172 的 ``trim`` 对有内容的串才成立，空串一路落到最后一行）。
  在这里"修正"它，Python 与前端就会对同一批输入给出不同分数，
  对拍表会直接红 —— 那正是我们想要的保护。
- ``div``（只有 tag）算 ``class`` 70−25 = 45，而不是 ``positional``：
  前端把"没有锚点"归到最后那个 ``return "class"`` 分支，扣分靠修正规则，
  不靠换 basis。
- ``div[data-auto]``（只有属性名、没有 ``=``）**不是** ``testHook``：
  正则要求 ``=``。没有值的属性不构成"锚点"。
- ``div#a`` 判 ``class``（70），不是 ``id``（90）：前端 ``basisOf`` 的 id
  正则要求 ``#`` 前有边界字符（串首或 ``\\s>+~(``），紧跟 tag 名的 ``#``
  不算。浏览器里 ``div#a`` 当然是合法 id 选择器 —— 但**分数必须与前端同源**，
  所以照抄，不"修正"。

★ 与 JS 的三个语义差，已逐条抹平（改代码时别退回去）：

1. ``\\w`` —— JS 的 ``\\w`` 只含 ASCII。Python 默认含中文，用 ``[A-Za-z0-9_]``
   手写，不用 ``re.ASCII``（那会连带把 ``\\s`` 也收窄成 ASCII）。
2. ``\\s`` —— **两头的集合都不相等**，方向相反：

   - Python **多** ``\x1c``–``\x1f`` 与 ``\x85``（JS 不算空白）；
   - Python **少** ``\ufeff``（BOM，JS 算空白，``"\ufeff".trim() === ""``）。

   ★ **不能**写成 ``[\\s\\ufeff]+`` —— 那只补了少的那一头，多出来的 5 个
     码点还在。实测按 ``[\\s\\ufeff]+`` 造变体会与真 JS 有 **5 个码点差异**
     （``\x1c``–``\x1f``、``\x85``），并让 10 条测试变红。
     正确做法是**显式列出 25 个码点**（见 :data:`_JS_WS`），
     正则里一律用 ``[{_JS_WS}]`` 而不是 ``\\s``。
3. ``selector.length`` 是 **UTF-16 码元**数，不是码点数。见 :func:`_js_len`。

用法
====

:func:`confidence_of` 返回 ``(score, basis, why)``，``why`` 直接给人看
（"测试钩子，偏长（62 字符）"），所以文案也是契约的一部分。
"""
from __future__ import annotations

import re

#: JS ``\s`` 的**字符集合**。Python 的 ``\s`` 不是同一个集合，两头都差：
#:
#: - Python 多了 ``\x1c``–``\x1f`` 与 ``\x85``（JS 不算空白）；
#: - Python 少了 ``\ufeff``（BOM，JS 算空白，``"\\ufeff".trim() === ""``）。
#:
#: 所以显式列出，不用 ``\s``。差一个字符就够让 ``div\x1cspan`` 在两边
#: 判出不同 basis —— 这正是对拍表要挡的东西。
_JS_WS = "\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"

_WS = re.compile(f"[{_JS_WS}]+")
_JS_TRIM = re.compile(f"^[{_JS_WS}]+|[{_JS_WS}]+$")

#: ``_JS_WS`` 的**公开**别名。
#:
#: ★ 存在的唯一理由：``view/candidates.py`` 复刻 ``locatorCandidates()`` 时也需要
#:   一模一样的 JS trim / split 语义（``locator.ts`` 里两处 ``.trim()`` 与
#:   ``split(/\s+/)``）。让它 import 私有名 ``_JS_WS`` 等于把"私有"当摆设，
#:   而抄一份字符集合过去会让两处慢慢漂移 —— 那正是本模块模块头第 2 条
#:   花 5 行篇幅记下来的坑。所以导出别名，不复制常量。
JS_WS = _JS_WS

#: 测试钩子：应用**显式**留下的语义值（``data-auto="createFile"``）。
#: 实测本仓库归档里 ``data-auto`` 有 123 处、134 个值，改版时最不容易动。
#: ★ 必须带 ``=``：``[data-auto]`` 这种"有这个属性"不构成锚点（见模块 docstring）。
#: ★ 里面的空白用 ``_JS_WS`` 而**不是** ``\s``：前端这条正则的 ``\s*`` 是 JS 语义，
#:   两边差两个字符就会判出不同 basis（实测 ``[\ufeffdata-auto="x"]`` 在 JS 里
#:   是 testHook，用 Python ``\s`` 会漏成 class/scoped）。
_RE_TEST_HOOK = re.compile(
    f"\\[[{_JS_WS}]*data-(?:testid|test|test-id|cy|qa|auto|automation-id)"
    f"[{_JS_WS}]*[~|^$*]?="
)

#: 人工/业务 id。``#`` 前必须是**串首或边界字符**（空白、``>``、``+``、``~``、
#: ``(``），且 ``#`` 后以字母开头（``#123`` 是序号不是 id）。
#:
#: ★ 边界是**白名单**，所以 ``div#a`` 不成立 —— ``#`` 紧贴 tag 名时前面是
#:   ``v``，不在白名单里。实测真实前端就是据此判成 class 70 分（而不是 id 90）。
#:   看着像 bug，但 AI 候选要与前端候选混排，分数必须同源，所以照抄。
#: ★ 这里同样不能用 ``\s``：它既是"前一个字符"的判定也是空白集合。
_RE_ID = re.compile(f"(?:^|[{_JS_WS}>+~(])\\?*#[A-Za-z][A-Za-z0-9_-]*")

#: 位置序号：出现即判 positional，压过 ``attribute`` / ``scoped`` / ``class``。
#:
#: ★ 但它排在 ``id`` **之后**：``#page-left div:nth-of-type(3)`` 因为 id 先
#:   return 而判成 id 90 分（真实前端实测）。方向别搞反 —— 这不是"序号一律
#:   优先"，而是"照抄前端那六条 if 的顺序"。
_RE_POSITIONAL = re.compile(r":nth-(?:of-type|child)\(")

#: 受控属性：值描述"这元素指向哪"，不是"它长什么样"。
#: ★ 空白同样用 ``_JS_WS``（理由见 ``_RE_TEST_HOOK``）。
_RE_ATTR = re.compile(
    f"\\[[{_JS_WS}]*(?:href|src|title|alt|name|role|type|aria-label)"
    f"[{_JS_WS}]*[~|^$*]?="
)

#: 只有标签名（``div`` / ``img``）—— 几乎等于没定位。
#:
#: ★ 前端写的是 ``/^[a-z]+$/``。**不要照抄成 ``^[a-z]+$`` 再 ``match``**：
#:   Python 的 ``$`` 除串尾外还匹配"末尾 ``\\n`` 之前"，JS 的 ``$``（非 multiline）
#:   只匹配串尾。照抄会让 ``"div\\n"`` 在 Python 里扣 25 分、在前端不扣。
#:   用不带锚点的 ``fullmatch``，正好等于 JS 那条正则的语义。
_RE_TAG_ONLY = re.compile(r"[a-z]+")

#: basis → 基础分。必须与 ``locator.ts`` 的 ``BASE_SCORE``（:147）逐个相等。
#:
#: ★ ``template`` 本版不用（AI 只给 CSS/XPath 单条定位）；留这个键是为了
#:   和前端那张 ``Record`` 保持同形 —— 少一个键，将来真接模板时就会
#:   静默退化成默认分支而不是报错。
BASE_SCORE: dict[str, int] = {
    "testHook": 95,
    "id": 90,
    "attribute": 80,
    "class": 70,
    "scoped": 60,
    "positional": 25,
    "template": 90,
}

#: basis → 给人看的一句话。字面量与前端 ``label``（:199）完全一致。
BASIS_LABEL: dict[str, str] = {
    "testHook": "测试钩子",
    "id": "唯一 id",
    "attribute": "受控属性",
    "class": "唯一 class",
    "scoped": "祖先作用域",
    "positional": "只能靠位置",
    "template": "变量模板",
}


def _js_len(text: str) -> int:
    """JS ``string.length``：**UTF-16 码元**数。

    ★ 长度阈值判的是 ``> 60``，而中文/emoji 在 JS 里按码元算。
      ``len("文件") == 2`` 但 JS 也是 2（BMP 内一致）；差别只在 emoji 等
      非 BMP 字符（``len("🚀") == 1``，JS 是 2）。用码点数会让阈值在
      极端输入上前后差 1 分、``why`` 里的数字也对不上。

    ★ 单独字符（未配对的代理项）``encode`` 会抛 ``UnicodeEncodeError``，
      退回码点数 —— 那种串本来也进不了 selector。
    """
    try:
        return len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError:  # 未配对代理项
        return len(text)


def basis_of(selector: str) -> str:
    """从选择器字符串反推它是靠什么成立的。**判定顺序与前端完全一致**。

    顺序（``locator.ts:161``）：``testHook`` → ``id`` → ``positional`` →
    ``attribute`` → ``scoped`` → ``class``。

    ★ 顺序本身就是规则，不是实现细节：

    - ``id`` 在 ``positional`` **之前** —— ``#page-left div:nth-of-type(3)``
      判 ``id``（90 分），不是 positional。
    - ``positional`` 在 ``attribute`` **之前** ——
      ``div[title="x"]:nth-of-type(2)`` 判 positional（25 分）。
      两条方向相反，都是"照抄前端的 if 顺序"，不是我们排的优先级。
    - ``scoped`` 只在"有空白"时成立，且排最后：``#a #b`` 已经是 ``id``，
      不会再被当成 scoped。

    ★ 返回 ``class`` 是**兜底**，不代表真的用了 class：无锚点的任意串、
      空串、``div`` 都落在这里（见模块 docstring）。
    """
    if _RE_TEST_HOOK.search(selector):
        return "testHook"
    if _RE_ID.search(selector):
        return "id"
    # 含位置序号 → 低分（但前面若已判出 id 就轮不到这里）
    if _RE_POSITIONAL.search(selector):
        return "positional"
    if _RE_ATTR.search(selector):
        return "attribute"
    # 有空格 = 祖先作用域 + 后代
    # ★ 前端是 `/\s/.test(selector.trim())` —— trim 必须用 **JS 的** trim 语义
    #   （`"\ufeff"` 在 JS 里 trim 成空串，在 Python 里不会）。
    if _WS.search(_JS_TRIM.sub("", selector)):
        return "scoped"
    return "class"


def _depth(selector: str) -> int:
    """后代层数 = 空白分隔的段数 − 1（``a b c`` → 2）。

    ★ 与 JS ``selector.split(/\\s+/).length - 1`` 同义：连续空白算一个分隔符，
      所以 ``"a  b"`` 是 1 层不是 2 层。
    """
    return len(_WS.split(selector)) - 1


def confidence_of(selector: str) -> tuple[int, str, str]:
    """算一条定位的 ``(score, basis, why)``。**与前端逐条对齐**（§7.3）。

    三条修正规则（``locator.ts:183-197``），顺序与文案都照抄：

    ==========================  ======  ==================
    条件                        修正    ``why`` 片段
    ==========================  ======  ==================
    长度 > 60                   −10     ``偏长（N 字符）``
    只有 tag 名（``^[a-z]+$``）  −25     ``只有标签名``
    后代深度 > 2                每层−5  ``后代 N 层``
    ==========================  ======  ==================

    结果夹到 ``[0, 100]``。``why`` = 标签，或 ``标签，修正1、修正2``
    （中文逗号 + 顿号分隔，与前端 ``join("、")`` 一致）。
    """
    basis = basis_of(selector)
    score = BASE_SCORE[basis]
    notes: list[str] = []

    # 长度惩罚：越长越可能嵌了偶然结构。实测 76 → 28 字符是明显改善。
    length = _js_len(selector)
    if length > 60:
        score -= 10
        notes.append(f"偏长（{length} 字符）")
    # 只靠 tag 名（``img``、``div``）几乎等于没定位
    if _RE_TAG_ONLY.fullmatch(selector):
        score -= 25
        notes.append("只有标签名")
    # 后代深度惩罚：``a b c d`` 这种每多一层就多一个断点
    depth = _depth(selector)
    if depth > 2:
        score -= (depth - 2) * 5
        notes.append(f"后代 {depth} 层")

    label = BASIS_LABEL[basis]
    why = f"{label}，{'、'.join(notes)}" if notes else label
    return max(0, min(100, score)), basis, why


__all__ = ["BASE_SCORE", "BASIS_LABEL", "basis_of", "confidence_of"]
