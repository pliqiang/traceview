"""元素的定位候选 —— ``locatorCandidates()`` 的服务端复刻（逐字一致）。

真值来源
========

``frontend/src/lib/locator.ts`` 的 ``locatorCandidates``（:222）。这个模块**不做
任何改进**，包括那些看起来不合理的地方，理由与 ``view/confidence.py`` 完全相同：
候选会与前端算出来的候选一起展示、一起排序，两边对同一个元素给出不同结果时，
人只会觉得"东西丢了"，而那种分歧**无法自查**（两个都对，只是不一样）。

所以这里的目标不是"写出一个好生成器"，而是**复刻**：

- ``locatorFor`` 走 ``css-selector-generator@3.9.4`` 的 ``getCssSelector``
  （``locator.ts`` :295 的调用参数逐个照抄：``selectors`` 顺序、``blacklist``、
  两个上限）；
- 三条补充锚点（测试钩子 / 唯一 class / 祖先作用域）的**取值顺序**照抄；
- 兜底过滤（:data:`OUR_MARK_PATTERN`）、唯一性验证、按置信度降序照抄；
- 打分不在本模块：``view/confidence.confidence_of`` 已经复刻过一遍（M2），
  这里只调用它，**绝不重写评分规则**。

为什么必须复刻 ``getCssSelector`` 而不只复刻那三条补充
=====================================================

``locatorCandidates`` 的**第一条**候选（通常也是置信度最高的那条）来自
``locatorFor(el)``，即 ``css-selector-generator`` 的输出。少了它，服务端算出来的
候选列表就与前端少一条 —— 而"少一条"与"全错"在界面上的表现完全一样。

复刻的**边界**（写清楚，免得后来人以为是漏了）：

- ``maxResults: 1`` 在前端是固定的（``getCssSelector`` 内部强塞），所以复刻的是
  "生成器产出的**第一个**值"，不是"所有候选"。
- ``getFallbackSelector``（``:root:nth-child(1):nth-child(2)…``）**不复刻**：它只在
  "前面一条都没生成出来"时兜底，而那种选择器含 ``:scope`` / ``:root``，
  ``locatorCandidates`` 会显式排除（``!main.includes(":scope")``）或因为不唯一
  被丢弃 —— 永远进不了候选列表。实现它只会多一条永远走不到的代码路径。
  生成不出来时 :func:`locator_for` 返回空串（前端那边是抛异常，被
  ``locatorCandidates`` 的 ``try/catch`` 吞掉后继续走补充锚点 —— 等价）。
- ``combineWithinSelector`` / ``combineBetweenSelectors`` / ``includeTag`` /
  ``whitelist`` / ``useScope`` 前端都没传，取库默认值；这里按默认值实现，
  不开放参数。

★ 反过来说：**不要**在这里"顺手修一下"库的怪行为。例如 ``#id`` 只有在
  **整份文档里唯一**时才会被当成一种锚点（库的 ``getElementIdSelectors`` 会先
   ``testSelector``），"更好的做法是放宽到唯一命中父级"就会让候选列表与前端不同。

与 ``dom_match`` / ``dom_lxml`` 的分工
======================================

本模块吃的是**已建好的节点表**，自己不做 IO、不认识 ``archive_key``：

- 用 :class:`~traceview.view.dom_match.DomNode` 树（``build_nodes``）——候选生成、
  唯一性验证、祖先链都只能在这棵树上做，因为它保留了**真实 DOM 父子关系**与
  **同父同 tag 的兄弟序**（``nth_of_type``）。``Element.nth`` 是"最近交互父"下的
  序号，拿来算 ``:nth-of-type`` 会静默指错节点（见 ``dom_match`` 模块头）。
- 取数（读哪份归档、要不要落盘）在 ``api/services_candidates.py``。分开的理由与
  ``view/confidence`` / ``api/services_ai_suggest`` 一致：纯计算可被单测直接钉死，
  取数逻辑变了不会连带改坏算路。
"""
from __future__ import annotations

import itertools
import re

from traceview.view import confidence, dom_match

#: 我们自己注入进页面的属性/类（描框、编号、探针）。
#:
#: ★ 与前端 ``locator.ts`` 的 ``OUR_MARK_PATTERN``（:92）**同一个正则**，逐字符照抄：
#:   ``data-tv-*`` / ``data-tvr-*`` / ``.tvr-*``。写宽一点（比如 ``data-tv``）会把
#:   ``data-tvplayer`` 这类业务属性一起挡掉；写窄一点就会漏掉 ``.tvr-`` 这个描框类，
#:   于是候选里出现一条"只在描框打开时唯一"的定位。
#:
#: ★ 为什么这里也要挡一次（前端的黑名单已经挡过）：服务端没有"描框打开"这个
#:   状态，而 ``build_nodes`` 收到的树里这些标记**可能真的存在**（``locators.json``
#:   的历史数据、或带着标记重渲染的归档 HTML）。实测踩过的坑：候选里出了
#:   ``[data-tv-loc]``，它在预览里"唯一命中"、探针还给绿勾 —— 拿出去一个都用不了。
#:   一个恒亮的绿勾比没有勾更糟。
OUR_MARK_PATTERN = re.compile(r"data-tv[rl]?-|\.tvr-")

#: **运行时/工具注入标记** —— 一律不当锚点。
#:
#: ★ 为什么不并进 :data:`OUR_MARK_PATTERN`：两者来源不同，混在一起会让"我们
#:   自己注入的"与"回放工具注入的"变成同一件事，而它们将来要分别演进
#:   （我们的前缀会改，工具的名字由工具决定）。
#:
#: - ``data-tv*`` / ``.tvr-``：**我们**（traceview 描框、预览）注入的。
#:   人看着预览觉得"这个选择器好使"，但归档里根本没有这些属性 → 拿出去必失效。
#: - ``__playwright_*`` / ``__puppeteer_*`` / ``__selenium_*``：**回放/录制工具**
#:   在运行时注入的。它们出现在归档 HTML 里说明渲染时带进来了，
#:   同样不属于页面本身，同样拿出去（在别的浏览器/别的工具下）必然失效。
#:
#: ★ 实测的坑：真实归档 ``798520b78c89ebca`` 的候选里出现
#:   ``[__playwright_checked_]`` —— 该属性在归档上求值 **hits=0**（它只在
#:   Playwright 接管时才存在）。一个"唯一命中"却在实际页面上求不到的选择器，
#:   比没有候选更糟：它会被当成可用答案交出去。
#:
#: ★ 匹配的是**属性名或类名前缀**，用 ``(?:^|[\[\.\s])`` 限定在"标记的开头"，
#:   避免把 ``x__playwright_foo`` 这种正常名字误杀。
RUNTIME_MARK_PATTERN = re.compile(
    r"(?:^|[\[\.\s#:])(?:__playwright_|__puppeteer_|__selenium_)", re.IGNORECASE
)

#: 归一的"不当锚点"判据：命中任一即丢弃该候选。
#:
#: ★ 只留这一个入口，让"哪些标记不能用"**只有一处**判据。两处各写一遍
#:   必然漏一个，而漏掉的那个会以"候选看起来能用"的形式交出去。
_DISALLOWED_MARK_PATTERNS: tuple[re.Pattern[str], ...] = (
    OUR_MARK_PATTERN,
    RUNTIME_MARK_PATTERN,
)


def _has_disallowed_mark(selector: str) -> bool:
    """这个 selector 是否依赖"不该当锚点"的标记（我们的 / 工具注入的）。"""
    return any(pattern.search(selector) for pattern in _DISALLOWED_MARK_PATTERNS)

#: 状态词 / 动态类名黑名单 —— 逐条照抄 ``locator.ts`` 的
#: ``DYNAMIC_CLASS_PATTERNS``（:41）与 ``STATE_CLASS_WORDS``（:50）。
#:
#: ★ 顺序与内容都是**前端的行为**：``isDynamicClass`` 先查 ``tvr-`` 前缀、再查
#:   状态词、最后查这三条正则。改任何一条都会让候选列表与前端不同。
_DYNAMIC_CLASS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\.?(?:css-|sc-|jsx-|_|svelte-|v-|emotion-)", re.IGNORECASE),  # 框架前缀
    re.compile(r"[a-f0-9]{8,}", re.IGNORECASE),  # 构建 hash
    re.compile(r"\d{4,}"),  # 列表序号 / 时间戳片段
)

_STATE_CLASS_WORDS: tuple[str, ...] = (
    "active", "active-menu", "selected", "open", "opened", "show", "shown",
    "visible", "hidden", "hover", "hovered", "focus", "focused", "checked",
    "disabled", "expanded", "collapsed", "current", "cur", "on",
)

#: ``locator.ts`` :236 的四个测试钩子，**顺序即优先级**（``raw`` 数组的顺序决定
#: 同分候选的先后，而 JS 的 ``Array.sort`` 与 Python 的 ``sorted`` 都是稳定排序）。
_TEST_HOOK_ATTRS: tuple[str, ...] = ("data-testid", "data-test", "data-cy", "data-auto")

#: ``getCssSelector`` 的 ``selectors`` 优先级（``locator.ts`` :299）。
#:
#: ★ 这个顺序就是"库会优先挑什么"的全部：``id`` → ``attribute`` → ``class`` →
#:   ``tag`` → ``nthoftype`` → ``nthchild``。位置序号放最后，只有前面都不唯一才会
#:   被用到 —— 与 ``BASE_SCORE`` 里 positional 只值 25 分是同一个判断。
_SELECTOR_TYPES: tuple[str, ...] = (
    "id", "attribute", "class", "tag", "nthoftype", "nthchild",
)

#: 库的 ``SELECTOR_PATTERN``：一条选择器里各段的**拼接顺序**。
#:
#: ★ 它与 ``_SELECTOR_TYPES`` 不是同一个东西：前者决定"怎么拼"，后者决定
#:   "按什么优先级找"。混成一个会让 ``#a.x`` 变成 ``.x#a``。
_SELECTOR_PATTERN: tuple[str, ...] = (
    "nthoftype", "tag", "id", "class", "attribute", "nthchild",
)

#: ``locator.ts`` :308 的两个上限，照抄。
#:
#: 库默认是 ``Infinity``（穷举），大页面上会组合爆炸。这两个数字是实测调出来的；
#: 改它们会让 ``locatorFor`` 在"该不该继续找"上做出与前端不同的决定。
_MAX_COMBINATIONS = 100
_MAX_CANDIDATES = 100


# ---------------------------------------------------------------------------
# JS / CSS 语义的小工具
# ---------------------------------------------------------------------------


def _js_trim(text: str) -> str:
    """JS 的 ``String.prototype.trim()``。

    ★ 不能用 ``str.strip()``：Python 的空白集合与 JS **两头都不相等**
      （Python 多 ``\\x1c``–``\\x1f``/``\\x85``，少 ``\\ufeff``）。这几个字符出现在
      类名里时，``strip`` 会让"取第一个稳定 class"挑中不同的 token，进而整条
      候选不同。集合只有一个真源：``confidence.JS_WS``。
    """
    return text.strip(confidence.JS_WS)


def _js_split_ws(text: str) -> list[str]:
    """JS 的 ``text.split(/\\s+/)``（用同一份 JS 空白集合）。"""
    return re.split(f"[{confidence.JS_WS}]+", text)


#: 单个码点是不是 JS 的空白。
#:
#: ★ 为什么不能写成 ``ch in confidence.JS_WS``：那个常量是**正则字符类的源码**
#:   片段（含 ``\\u2000-\\u200a`` 这样的**区间写法**），不是字符集合 ——
#:   ``"-" in JS_WS`` 会恒为 ``True``（区间里的连字符本身是字面量），于是
#:   每个 ``-`` 都被当成空白。实测这一条把 ``#uniq-id`` 解析成
#:   ``tag="uniq"`` + 残留 ``-id``，整条选择器求值失败，候选**整片消失**而
#:   不报任何错。用正则判定才是唯一可靠的口径。
_JS_WS_CHAR = re.compile(f"[{confidence.JS_WS}]")


def _is_js_space(ch: str) -> bool:
    """这个码点是否属于 JS 的 ``\\s``（唯一真源见 :data:`_JS_WS_CHAR`）。"""
    return bool(_JS_WS_CHAR.match(ch))


def _css_escape(value: str) -> str:
    """``CSS.escape()`` 的等价实现 —— 库用它处理**每一个**选择器片段。

    ★ 为什么不能直接拿原值拼：``.file name`` 会变成"后代选择器"、``#a:b`` 会变成
      伪类，拼出来的候选**语义不同**却不是语法错误 —— 比抛异常更危险（它会被
      唯一性验证判成"不唯一"从而静默消失，看起来像"这个元素没有候选"）。

    ★ 逐条按 CSSOM 规范实现（不是"大致转义一下"）：数字开头、控制字符、
      ``-`` 开头且第二位是数字、单独一个 ``-`` 都有各自的写法。少一条就会与
      库生成的字符串不同，而前端按**字符串**去重。
    """
    if not value:
        return value
    out: list[str] = []
    for index, ch in enumerate(value):
        code = ord(ch)
        # ★ 下面几条分支**刻意分行**，不要合并（`ruff --select SIM114` 会建议合并，
        #   那是误判）：它们分属 CSSOM 规范里**三条独立的转义规则**，各自有各自的
        #   理由 —— 控制字符、串首数字、`-` 后紧跟数字。合并成一条长 `or` 表达式
        #   后，读者看不出"为什么这个字符要转义"，而这条函数是逐字复刻
        #   `CSS.escape()` 的，任何一条写错都会让两端生成的字符串不同
        #   （前端按**字符串**去重，字符串一不同就是两条候选）。
        if code == 0:
            # 规则 1：NUL 换成替换字符（CSSOM 规定，不是简单转义）
            out.append("\ufffd")
        elif code <= 0x1F or code == 0x7F:
            # 规则 2：控制字符 → 十六进制转义 + 空格
            out.append(f"\\{code:x} ")
        elif index == 0 and ch.isdigit():
            # 规则 3：串首数字会被当成 unicode-range，必须转义
            out.append(f"\\{code:x} ")
        elif 0 < index == 1 and value[0] == "-" and ch.isdigit():
            # 规则 4：`-` 后紧跟数字，同样是 unicode-range 形态
            out.append(f"\\{code:x} ")
        elif index == 0 and ch == "-" and len(value) == 1:
            # 规则 5：单独一个 `-` 也是标识符，但要转义（否则像运算符）
            out.append("\\-")
        elif code >= 0x80 or ch in "-_" or (ch.isascii() and ch.isalnum()):
            out.append(ch)
        else:
            out.append("\\" + ch)
    return "".join(out)


def _escape_double_quotes(value: str) -> str:
    """``locator.ts`` :239 —— ``v.replace(/"/g, '\\\\"')``。"""
    return value.replace('"', '\\"')


def _is_dynamic_class(token: str) -> bool:
    """某个 class token 是不是"会变"的 —— 逐条照抄 ``locator.ts`` :74。"""
    if not token:
        return True
    if token.startswith("tvr-"):  # 我们自己的高亮/描框类
        return True
    if token.lower() in _STATE_CLASS_WORDS:
        return True
    return any(p.search(token) for p in _DYNAMIC_CLASS_PATTERNS)


def _class_list(node: dom_match.DomNode) -> list[str]:
    """``Array.from(el.classList)``：按 class 属性里的**出现顺序**去重。

    ★ 为什么不用 ``set``：前端遍历的是 ``DOMTokenList``（保持顺序），而"取第一个
      稳定 class"这条规则依赖顺序。用 ``set`` 会得到一个与页面无关的顺序，
      同一份 DOM 在两边可能挑中不同的 class。
    """
    raw = str((node.attrs or {}).get("class") or "")
    out: list[str] = []
    for token in _js_split_ws(_js_trim(raw)):
        if token and token not in out:
            out.append(token)
    return out


def _children(node: dom_match.DomNode) -> list[dom_match.DomNode]:
    return list(node.children)


# ---------------------------------------------------------------------------
# 选择器求值（在已建好的节点表上）
# ---------------------------------------------------------------------------
#
# ★ 为什么不直接用 ``dom_match.match_dom_css_all``（同层、现成、已被
#   ``test_fingerprint`` 钉住）：它**不支持 ``:nth-child``**
#   （``dom_match._NTH_TYPE`` 只认 ``:nth-of-type``），而
#   ``css-selector-generator`` 的 ``nthchild`` 那一支恰恰会产出
#   ``:nth-child(N)`` —— 实测这条路径**真的会赢**：一个没有 id/class 的 ``div``
#   在父级有 ``#id`` 时，最终产出的就是 ``#id > div:nth-child(5)``。
#   把"求不了"当成"不唯一"，会让这类元素的候选**整条消失**，
#   而前端算得出来 —— 那正是本模块最不能有的偏差。
#
# ★ 为什么不改成给 ``dom_match`` 加 ``:nth-child`` 支持：那是个被指纹/存活检测
#   共用的模块，今天"含 ``:nth-child`` 的选择器一律 unsupported"是**外部可见
#   的行为**（``services_fingerprint.resolve`` 的四态之一）。为了让候选生成好写
#   而改它，等于顺手改了另一个功能的判据 —— 而本任务的硬约束就是"不动既有形状"。
#
# ★ 为什么不用 lxml + cssselect（``dom_lxml.DomTree``，真正完整的 CSS 引擎）：
#   它要先把 node-array 序列化回 HTML 再解析，而**元素身份**（"命中的是不是
#   ``nth_of_type`` 那一棵上的那个节点"）在两个表示之间没有可靠的对应关系 ——
#   靠文档序下标去对，一旦解析器做了任何重排（``<head>`` 归一、隐式 ``<body>``）
#   就会静默错位，而错位的后果正是"唯一性验证对错元素成立"。
#   ``test_fingerprint`` 那边只需"命中几个"，不需要身份，所以它敢用 lxml；
#   这里需要身份，所以只在**已建好的节点表**上求值。
#
# 求值器只覆盖**生成器会产出的文法**（不是通用 CSS）：
#   ``tag`` / ``*`` / ``#id`` / ``.class`` / ``[attr]`` / ``[attr='value']`` /
#   ``:nth-of-type(n)`` / ``:nth-child(n)`` / 后代（空格）/ 子（``>``）。
# 别的写法一律返回 ``None``（= 求不了），由调用方按"不唯一"处理 —— 宁可丢一条
# 候选，也不能给一条验不了的定位。

#: 一个 selector 里合法的 step 分隔符：顶层空白与 ``>``。
_STEP_SPLIT = re.compile(f"(?:[{confidence.JS_WS}]*>[{confidence.JS_WS}]*)|[{confidence.JS_WS}]+")
_NTH_OF_TYPE = re.compile(r":nth-of-type\((\d+)\)")
_NTH_CHILD = re.compile(r":nth-child\((\d+)\)")

#: Playwright 的 ``>> nth=N`` 后缀（0-based）。
#:
#: ★ 冻结视图里一半的 ``sel`` 是这种形态（实测 193 个元素里 124 个，
#:   ``services/serializers`` 给重名选择器补的消歧后缀）。不认它，复算就只能在
#:   69/193 个元素上出结果 —— 剩下 124 个会静默地"没有候选"。
#: ★ 0-based 与 Playwright 一致，不是 CSS 的 1-based。
_NTH_SUFFIX = re.compile(r"^nth=(\d+)$", re.IGNORECASE)
_ATTR_SEL = re.compile(r"^\[([^=\]]+)(?:=('[^']*'|\"[^\"]*\"))?\]$")
_IDENT_CHAR = re.compile(r"[A-Za-z0-9_\u00a0-\uffff-]")


def _css_unescape(text: str) -> str:
    """还原 ``CSS.escape`` 的产物（``\\:`` → ``:``、``\\3 1 `` → ``"1"``）。

    ★ 必须实现：类名里带 ``:`` 或数字开头时，生成的是**转义形态**
      （``.a\\:b`` / ``.\\31 23``），而节点上的 ``class`` 属性是原值（``a:b``）。
      不求值就永远对不上，候选会被静默丢弃 —— 看起来像"这个元素没有候选"。
    ★ 只处理 CSS 规范里 ``\\`` 的两种形态（转义字符 / 1–6 位十六进制 + 可选空白），
      不猜别的写法。
    """
    if "\\" not in text:
        return text
    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch != "\\" or index + 1 >= length:
            out.append(ch)
            index += 1
            continue
        index += 1
        # 十六进制形态：1–6 位 hex，后跟一个可选空白
        hex_start = index
        while index < length and index - hex_start < 6 and text[index] in "0123456789abcdefABCDEF":
            index += 1
        if index > hex_start:
            code = int(text[hex_start:index], 16)
            if index < length and _is_js_space(text[index]):
                index += 1
            out.append(chr(code) if 0 < code <= 0x10FFFF else "\ufffd")
            continue
        out.append(text[index])
        index += 1
    return "".join(out)


class _Step:
    """一个 Compound Selector（``tag#id.cls[attr]:nth-child(n)``）的解析结果。"""

    __slots__ = ("attrs", "classes", "id", "nth_child", "nth_of_type", "tag")

    def __init__(self) -> None:
        self.tag: str = ""
        self.id: str = ""
        self.classes: list[str] = []
        self.attrs: list[tuple[str, str | None]] = []
        self.nth_of_type: int | None = None
        self.nth_child: int | None = None


def _parse_step(text: str) -> _Step | None:
    """解析一个 compound selector。``None`` = 本求值器不认识的写法。"""
    step = text.strip()
    if not step:
        return None
    out = _Step()

    def take_ident(source: str, start: int) -> tuple[str, int]:
        """从 ``start`` 取一个（可能带转义的）标识符，返回 ``(原值, 新下标)``。"""
        buf: list[str] = []
        index = start
        while index < len(source):
            ch = source[index]
            if ch == "\\":
                # 交给 _css_unescape 统一处理：连着吃到下一个非转义字符为止
                nxt = index + 1
                if nxt < len(source) and source[nxt] in "0123456789abcdefABCDEF":
                    hex_start = nxt
                    while nxt < len(source) and nxt - hex_start < 6 and source[nxt] in "0123456789abcdefABCDEF":
                        nxt += 1
                    if nxt < len(source) and _is_js_space(source[nxt]):
                        nxt += 1
                    buf.append(_css_unescape(source[index:nxt]))
                    index = nxt
                    continue
                buf.append(_css_unescape(source[index : index + 2]))
                index += 2
                continue
            if ch in ".#[:" or _is_js_space(ch) or ch == ">":
                break
            buf.append(ch)
            index += 1
        return "".join(buf), index

    if step == "*":
        out.tag = "*"
        return out

    if step[0] not in ".#[:":
        tag, position = take_ident(step, 0)
        if not tag:
            return None
        out.tag = tag.lower()
    else:
        position = 0

    while position < len(step):
        ch = step[position]
        if ch == "#":
            value, position = take_ident(step, position + 1)
            if not value:
                return None
            out.id = value
        elif ch == ".":
            value, position = take_ident(step, position + 1)
            if not value:
                return None
            out.classes.append(value)
        elif ch == "[":
            end = step.find("]", position)
            if end < 0:
                return None
            raw = step[position : end + 1]
            match = _ATTR_SEL.match(raw)
            if not match:
                return None
            name = _css_unescape(match.group(1)).strip()
            value_group = match.group(2)
            if value_group is None:
                out.attrs.append((name, None))
            else:
                out.attrs.append((name, _css_unescape(value_group[1:-1])))
            position = end + 1
        elif ch == ":":
            rest = step[position:]
            match = _NTH_OF_TYPE.match(rest)
            if match:
                out.nth_of_type = int(match.group(1))
                position += match.end()
                continue
            match = _NTH_CHILD.match(rest)
            if match:
                out.nth_child = int(match.group(1))
                position += match.end()
                continue
            return None
        else:
            return None
    return out


class Document:
    """一份节点表 + 它的**求值缓存**，一次复算内共享。

    为什么需要它（实测数据）
    ========================

    复算一页 193 个元素时，``candidates_of`` 会调用求值器 23871 次；
    如果每次都从 2513 个节点全表扫，``_step_matches`` 会跑 **5700 万次**、
    单页耗时 **32 秒** —— 而这是 ``GET /candidates`` 与 MCP 工具的同步路径，
    不可接受。

    三处缓存都**不改变结果**，只去掉重复劳动：

    - ``tag_index``：第一步按 tag 取桶，而不是遍历全表；
    - ``class_cache``：同一节点的 class 列表只切一次（实测 ``_class_list``
      被调用 1226 万次，而节点只有 2513 个）；
    - ``memo``：**同一条选择器在同一份文档上只求一次**。生成器会反复验证
      相同的候选（``_test_selector`` 既是"作用域内"也是"文档内"的判据），
      而求值本身是纯函数。

    ★ 为什么缓存挂在"一份文档"而不是模块级全局：模块级缓存会跨请求持有
      2500+ 节点（``services_fingerprint.TreeCache`` 模块头踩过同样的坑），
      既吃内存又容易拿到过期树。这个对象由调用方按次创建、用完即弃。
    """

    __slots__ = ("class_cache", "memo", "nodes", "tag_index")

    def __init__(self, nodes: list[dom_match.DomNode]) -> None:
        self.nodes = nodes
        self.class_cache: dict[int, frozenset[str]] = {}
        self.tag_index: dict[str, list[dom_match.DomNode]] = {}
        for node in nodes:
            self.tag_index.setdefault(node.tag, []).append(node)
        self.memo: dict[str, list[dom_match.DomNode] | None] = {}

    def classes_of(self, node: dom_match.DomNode) -> frozenset[str]:
        """该节点的 class token 集合（按 ``node.i`` 缓存）。"""
        key = node.i
        cached = self.class_cache.get(key)
        if cached is None:
            cached = frozenset(_class_list(node))
            self.class_cache[key] = cached
        return cached

    def candidates_by_tag(self, tag: str) -> list[dom_match.DomNode]:
        """该 tag 的全部节点（文档序）；``""``/``*`` → 全部节点。"""
        if not tag or tag == "*":
            return self.nodes
        return self.tag_index.get(tag, [])


def _step_matches(node: dom_match.DomNode, step: _Step, doc: Document | None = None) -> bool:
    """这个节点是否匹配该 compound selector。

    ``doc`` 给了就用它的 class 缓存（复算时的热路径）；不给就现算
    （单次调用的小场景，不值得为它建一个 Document）。
    """
    if step.tag and step.tag != "*" and node.tag != step.tag:
        return False
    attrs = node.attrs or {}
    if step.id and str(attrs.get("id") or "") != step.id:
        return False
    if step.classes:
        have = doc.classes_of(node) if doc is not None else frozenset(_class_list(node))
        if not all(item in have for item in step.classes):
            return False
    for name, value in step.attrs:
        if name not in attrs:
            return False
        if value is not None and str(attrs.get(name) or "") != value:
            return False
    if step.nth_of_type is not None and node.nth_of_type != step.nth_of_type:
        return False
    if step.nth_child is not None:
        parent = node.parent
        if parent is None:
            return False
        position = next(
            (index for index, child in enumerate(parent.children, start=1) if child is node),
            0,
        )
        if position != step.nth_child:
            return False
    return True


def _descendants(node: dom_match.DomNode):
    """该节点的全部后代（文档序）。"""
    stack = list(reversed(node.children))
    while stack:
        item = stack.pop()
        yield item
        stack.extend(reversed(item.children))


def _evaluate(
    nodes: list[dom_match.DomNode],
    selector: str,
    doc: Document | None = None,
) -> list[dom_match.DomNode] | None:
    """在整份文档上求值，返回命中（文档序）。``None`` = 这个写法求不了。

    ``doc`` 给了就复用它（含求值记忆化与 tag/class 缓存，见 :class:`Document`）；
    不给就现建一个 —— 单次调用时这也只是 O(n) 建索引，没有额外语义。

    ★ 支持 Playwright 的 ``>> nth=N`` 后缀（冻结视图的 ``sel`` 一半是这种形态，
      实测 193 个元素里 124 个）。**不支持**其余 ``>>`` 段（``enter-frame`` /
      ``internal:*``）：那些跨帧或走 Playwright 文本引擎，我们没有对应求值器，
      如实返回 ``None``（= 求不了），而不是拿前缀去误命中。
    """
    if not nodes or not selector.strip():
        return None
    if doc is None:
        doc = Document(nodes)
    # ★ 记忆化：同一份文档上同一条选择器只真算一次。
    #   ``_test_selector`` 会拿同一条候选验两次（"作用域内唯一" + "文档内唯一"），
    #   而相邻元素的候选大量重叠 —— 实测 23871 次调用里重复占绝大多数。
    #   求值是纯函数（不改节点、不依赖调用顺序），所以记忆化不改变结果。
    if selector in doc.memo:
        return doc.memo[selector]
    result = _evaluate_uncached(doc, selector)
    doc.memo[selector] = result
    return result


def _evaluate_uncached(
    doc: Document, selector: str
) -> list[dom_match.DomNode] | None:
    """``_evaluate`` 的真算部分（记忆化只包在外面一层）。"""
    text = selector.strip()
    # ---- Playwright ``>>`` 链：只消费末尾 ``nth=N`` ------------------------
    nth_index: int | None = None
    if ">>" in text:
        chain = [piece.strip() for piece in text.split(">>") if piece.strip()]
        if not chain:
            return None
        suffix = _NTH_SUFFIX.match(chain[-1])
        if suffix:
            nth_index = int(suffix.group(1))
            chain = chain[:-1]
        if len(chain) != 1:
            # ``enter-frame`` / ``internal:text=`` 等：我们求不了，如实报
            return None
        text = chain[0]
        if not text:
            return None

    # ``_STEP_SPLIT`` 会把组合符当分隔符吃掉，所以按它的匹配位置**自己切**，
    # 并从每段分隔符的内容判断是 ``>`` 还是后代（空格）。
    steps: list[tuple[str, _Step]] = []
    combinator = ""
    cursor = 0
    for match in _STEP_SPLIT.finditer(text):
        chunk = text[cursor : match.start()]
        cursor = match.end()
        if not chunk:
            # 连续分隔符（``a > b`` 里 ``>`` 两侧的空白已含在同一段里）：
            # 只更新组合符，不产生空 step
            if ">" in match.group(0):
                combinator = ">"
            continue
        parsed = _parse_step(chunk)
        if parsed is None:
            return None
        steps.append((combinator, parsed))
        combinator = ">" if ">" in match.group(0) else " "
    tail = text[cursor:]
    if tail:
        parsed = _parse_step(tail)
        if parsed is None:
            return None
        steps.append((combinator, parsed))
    if not steps or steps[0][0]:
        return None

    current = [node for node in doc.candidates_by_tag(steps[0][1].tag) if _step_matches(node, steps[0][1], doc)]
    for combinator, step in steps[1:]:
        collected: list[dom_match.DomNode] = []
        if combinator == ">":
            for parent in current:
                collected.extend(
                    child for child in parent.children if _step_matches(child, step, doc)
                )
        else:
            # ★ 按**后代总集**求值一次再筛，而不是对每个起点各走一遍子树：
            #   起点多、子树重叠时（``#only`` 已在第一步筛过，通常 1–3 个起点）
            #   逐个走子树会重复访问同一批节点；而"候选桶筛一遍 + 判祖先"
            #   对 2500 节点的页面是 O(n) × O(1)（``ancestor_ids`` 是集合）。
            #   等价性：CSS 后代选择器的结果集 = {匹配 step 的节点} ∩ {任一
            #   起点的后代} —— 与"每个起点各取后代再并"完全相同。
            roots = current
            for item in doc.candidates_by_tag(step.tag):
                if not _step_matches(item, step, doc):
                    continue
                if any(root.i in item.ancestor_ids for root in roots):
                    collected.append(item)
        if not collected:
            return []
        # 子树可能重叠（多个起点），按文档序去重
        seen: set[int] = set()
        unique: list[dom_match.DomNode] = []
        for item in sorted(collected, key=lambda node: node.i):
            if item.i not in seen:
                seen.add(item.i)
                unique.append(item)
        current = unique
    if nth_index is not None:
        # Playwright 的 ``nth=`` 是 0-based 第几个；越界 = 没命中
        return [current[nth_index]] if 0 <= nth_index < len(current) else []
    return current


def evaluate_on(nodes: list[dom_match.DomNode], selector: str) -> list[dom_match.DomNode] | None:
    """在**已建好的节点表**上求值一个 selector（本模块的公开求值入口）。

    ``None`` = 这个写法求不了；``[]`` = 没命中。两者必须分开（同
    ``dom_match.match_dom_css_all`` 的四态口径）。

    ★ 存在的理由：调用方（``api/services_candidates``）要拿视图的 ``sel`` 找元素，
      而**必须**在跟 ``candidates_of`` 同一棵树上找 —— 唯一性验证按 ``id(node)``
      比对，换成另一棵树建的节点就永远比不中（实测后果是"每个元素零候选"，
      且不报错）。导出这一个函数比导出整个求值器干净，也比让调用方去
      ``dom_match`` 里挑一个"看起来差不多"的更安全。
    """
    return _evaluate(nodes, selector)


def _is_descendant_of(node: dom_match.DomNode, root: dom_match.DomNode) -> bool:
    """``node`` 是不是 ``root`` 的后代（含自身）。"""
    if root is node:
        return True
    # ancestor_ids 是祖先节点 ``i`` 的集合（``build_nodes`` 维护），O(1) 判定
    return root.i in node.ancestor_ids


def _test_selector(
    doc: Document,
    selector: str,
    elements: list[dom_match.DomNode],
    root: dom_match.DomNode | None,
) -> bool:
    """库的 ``testSelector(elements, selector, root)``：**恰好命中这几个元素**。

    ★ ``root`` 非空时语义是"在它里面查"（``root.querySelectorAll``）。这里用
      "整份文档求值 + 过滤到 root 的后代"来等价 —— 对**不含 ``:scope``** 的选择器
      两者等价（CSS 规范：选择器在文档上求值，结果限制为上下文节点的后代）。
      本模块产生的选择器一律不含 ``:scope``（含它的会被 :func:`candidates_of`
      显式排除），所以这个等价成立。
    ★ 求不了（``None``）按"不唯一"处理，与库的 ``try/catch`` 后返回 false 同向。
    """
    hits = _evaluate(doc.nodes, selector, doc)
    if hits is None:
        return False
    if root is not None:
        hits = [hit for hit in hits if _is_descendant_of(hit, root)]
    if len(hits) != len(elements):
        return False
    wanted = {id(element) for element in elements}
    return all(id(hit) in wanted for hit in hits)


# ---------------------------------------------------------------------------
# css-selector-generator 的复刻（只有 getCssSelector 会走到的那部分）
# ---------------------------------------------------------------------------


def _is_valid_attribute(name: str, value: str, tag: str) -> bool:
    """库的 ``isValidAttributeNode`` + ``attributeBlacklistMatch``。

    - ``class`` / ``id`` 由各自的 selector type 负责，属性类型里排除；
    - ``ng-*``（Angular）整类排除；
    - ``input`` / ``option`` 的 ``value`` 不用（表单值不是身份）；
    - ``src`` 以 ``data:`` 开头（内联 base64）不用。

    ★ 前三条各写一个 ``if ... return False``，**最后一条**（``src`` 的 ``data:``）
      并进 ``return`` 里 —— 这不是风格不一致，是刻意的：最后一条之后没有别的
      规则了，条件本身就可以直接作为返回值（``ruff SIM103`` 的建议在这里是
      对的）。而前三条保留独立 ``if``，是因为它们后面还有规则要判：合并成
      ``return not (a or b or c or d)`` 就看不出四个条件各来自哪四个来源，
      将来加第五条也更容易漏。**四条的顺序是库的顺序**，不要重排。
    """
    if name in ("class", "id"):
        return False
    if name.startswith("ng-"):
        return False
    if tag in ("input", "option") and name == "value":
        return False
    # 最后一条：之后没有别的规则了，条件直接作为返回值
    return not (name == "src" and value.startswith("data:"))


def _element_selectors_by_type(
    node: dom_match.DomNode, selector_type: str, doc: Document
) -> list[str]:
    """库的 ``ELEMENT_SELECTOR_TYPE_GETTERS[type]`` —— 单元素的候选片段（保序）。"""
    tag = node.tag
    attrs = node.attrs or {}

    if selector_type == "tag":
        return [_css_escape(tag)]

    if selector_type == "id":
        value = str(attrs.get("id") or "")
        # ★ 库在这里就要求"整份文档唯一"，不唯一就**不产生** id 片段：
        #   ``!INVALID_ID_RE.test(id) && testSelector([element], selector, rootNode)``。
        #   漏掉这次验证，``#root`` 这类重名 id 会被当成锚点，候选里就多一条
        #   "看起来最好、实际指一片"的定位。
        if not value or re.search(f"[{confidence.JS_WS}]", value):
            return []
        selector = f"#{_css_escape(value)}"
        return [selector] if _test_selector(doc, selector, [node], None) else []

    if selector_type == "class":
        return [f".{_css_escape(token)}" for token in _class_list(node)]

    if selector_type == "attribute":
        pairs = [
            (name, value)
            for name, value in ((str(k), str(v)) for k, v in attrs.items())
            if _is_valid_attribute(name, value, tag)
        ]
        # ★ 顺序是契约：库先给**所有**简化式（``[name]``），再给**所有**带值式
        #   （``[name='v']``）。DOM 属性顺序决定同一类内部的先后；Python dict
        #   保序（``build_nodes`` 存的就是解析出来的 dict），照用即可。
        return [
            *[f"[{_css_escape(name)}]" for name, _ in pairs],
            *[f"[{_css_escape(name)}='{_css_escape(value)}']" for name, value in pairs],
        ]

    if selector_type == "nthoftype":
        # ``tag:nth-of-type(N)``：N 是**同父同 tag** 里的序号（1-based）。
        # ★ 必须用 ``nth_of_type``（CSS 定义），不能用 ``Element.nth``。
        return [f"{_css_escape(tag)}:nth-of-type({node.nth_of_type})"]

    if selector_type == "nthchild":
        # ``:nth-child(N)``：N 是**同父所有元素**里的序号（1-based）。
        parent = node.parent
        if parent is None:
            return []
        for index, child in enumerate(parent.children, start=1):
            if child is node:
                return [f":nth-child({index})"]
        return []

    return []


def _power_set(items: list[str], limit: int) -> list[list[str]]:
    """库的 ``powerSetGenerator`` 前 ``limit`` 个。

    ★ 复刻的是**枚举顺序**（按子集大小递增、同大小按输入序）：库先产
      ``[0] [1] … [n-1] [0,1] …``，所以 ``maxCombinations=100`` 截断掉的是
      "更大的组合"。换成"先按原始顺序再拼接"会让截断点不同，进而
      "哪些候选被生成"与前端不一致。
    """
    out: list[list[str]] = []
    for size in range(1, len(items) + 1):
        for combo in itertools.combinations(items, size):
            if len(out) >= limit:
                return out
            out.append(list(combo))
    return out


def _matches_state_word(fragment: str) -> bool:
    """前端 ``new RegExp("\\\\.${w}(?![\\\\w-])", "i")`` 的等价判定。

    ★ 负向前瞻是这条规则的全部：``.active-menu`` **不会**被 ``.active`` 挡掉
      （它由状态词表里的 ``active-menu`` 自己挡）。写成前缀匹配就会把
      ``.active-menu`` 与 ``.active`` 的判定搞反。
    """
    if not fragment.startswith("."):
        return False
    rest = fragment[1:]
    for word in _STATE_CLASS_WORDS:
        if rest[: len(word)].lower() != word:
            continue
        nxt = rest[len(word) :]
        if not nxt:
            return True
        head = nxt[0]
        # JS 的 ``\w`` 只含 ASCII：中文字符**不**算类名字符，所以
        # ``.active中文`` 在前端会被 ``.active`` 这条正则挡掉。这里对齐。
        if not (head.isascii() and (head.isalnum() or head in "-_")):
            return True
    return False


def _matches_selector_blacklist(fragment: str) -> bool:
    """前端 ``locatorFor`` 的 ``blacklist``（``locator.ts`` :300）逐条等价。

    ===============================  ===========================================
    前端                              这里
    ===============================  ===========================================
    ``OUR_MARK_PATTERN``             :data:`OUR_MARK_PATTERN`
    ``RUNTIME_MARK_PATTERN``         :data:`RUNTIME_MARK_PATTERN`
    ``...DYNAMIC_CLASS_PATTERNS``    同上（含 ``\\d{4,}`` 与 8 位 hex）
    每个状态词的 ``/\\.word(?![-\\w])/i``  :func:`_matches_state_word`
    ===============================  ===========================================

    ★ 黑名单匹配的是**单个片段**（``.active`` / ``[data-v-abc]``），不是整条
      候选 —— 库的 ``filterSelectors`` 就是在"某一种 type 的片段列表"上过滤。
    ★ 两条标记规则（我们的 / 工具注入的）都走 :func:`_has_disallowed_mark`，
      不在各处各写一遍 ``.search()``。
    """
    if _has_disallowed_mark(fragment):
        return True
    if any(pattern.search(fragment) for pattern in _DYNAMIC_CLASS_PATTERNS):
        return True
    return _matches_state_word(fragment)


def _selector_data(
    node: dom_match.DomNode, doc: Document
) -> dict[str, list[list[str]]]:
    """库的 ``getSelectorsList``：每种 type → 去黑名单后的**幂集**。"""
    return {
        selector_type: _power_set(
            [
                item
                for item in _element_selectors_by_type(node, selector_type, doc)
                if not _matches_selector_blacklist(item)
            ],
            _MAX_COMBINATIONS,
        )
        for selector_type in _SELECTOR_TYPES
    }


def _construct_selector(parts: dict[str, str]) -> str:
    """库的 ``constructSelector``：按 ``SELECTOR_PATTERN`` 拼一条选择器。

    ★ ``nthoftype`` 自带 tag，两者同时存在时**去掉 tag**（否则会拼成
      ``divdiv:nth-of-type(1)``）。这是库的行为，不是拼装细节。
    """
    pattern = list(_SELECTOR_PATTERN)
    if parts.get("tag") and parts.get("nthoftype"):
        pattern = [item for item in pattern if item != "tag"]
    return "".join(parts.get(item, "") for item in pattern)


def _all_selectors(node: dom_match.DomNode, doc: Document):
    """库的 ``allSelectorsGenerator``（单元素）：按组合顺序产出选择器。

    ★ 组合按**子集大小递增**枚举：第一组是 ``["id"]``，于是第一条拼出来的候选
      是纯 ``#id``。换成"按 selectors 顺序逐条试"会得到完全不同的候选列表。
    """
    data = _selector_data(node, doc)
    seen: set[str] = set()
    for combination in _power_set(list(_SELECTOR_TYPES), _MAX_CANDIDATES):
        keys = [key for key in combination if data.get(key)]
        if not keys:
            continue
        # 库的 cartesianProductGenerator：按 keys 顺序嵌套，产出顺序即字典序
        for values in itertools.product(*(data[key] for key in keys)):
            parts = {
                key: "".join(value)
                for key, value in zip(keys, values, strict=True)
            }
            selector = _construct_selector(parts)
            if selector and selector not in seen:
                seen.add(selector)
                yield selector


def _candidate_selectors(selector: str, root_selector: str) -> list[str]:
    """库的 ``generateCandidateCombinations``：后代组合符在前、子组合符在后。

    ★ 顺序是契约：同一条锚点用"空格"还是"``>``"拼，产出的两个字符串不同，
      而**先试哪个**决定了最终选中哪一条。反过来的话，服务端与前端会对同一
      元素给出 ``.a > span`` 与 ``.a span`` 两条不同的候选。
    """
    if not root_selector:
        return [selector]
    return [f"{root_selector} {selector}", f"{root_selector} > {selector}"]


def _selectors_within_root(
    elements: list[dom_match.DomNode],
    doc: Document,
    root: dom_match.DomNode | None,
    root_selector: str,
):
    """库的 ``selectorWithinRootGenerator``：产出"在当前作用域内唯一"的选择器。"""
    if len(elements) != 1:
        # 库的多元素 mode 只用于"一组元素共用一条选择器"；``locatorFor(el)``
        # 永远是单元素。这里如实不产出，不做半套支持。
        return
    element = elements[0]
    for selector in _all_selectors(element, doc):
        for candidate in _candidate_selectors(selector, root_selector):
            if _test_selector(doc, candidate, elements, root):
                yield candidate


def _parents_within(
    node: dom_match.DomNode, root: dom_match.DomNode | None
) -> list[dom_match.DomNode]:
    """库的 ``getElementParents``：从 ``node`` 自身开始（含自身）往上走到 ``root``。

    ★ **含自身**：库的循环从 ``element`` 开始、在 ``parent === root`` 时停。所以
      "候选父级列表"的第一项就是目标元素自己 —— 这正是"先试元素自己"的来源。
    """
    out: list[dom_match.DomNode] = []
    cursor: dom_match.DomNode | None = node
    while cursor is not None and cursor is not root:
        out.append(cursor)
        cursor = cursor.parent
    return out


def _closest_identifiable_parents(
    elements: list[dom_match.DomNode],
    doc: Document,
    root: dom_match.DomNode | None,
    root_selector: str,
):
    """库的 ``closestIdentifiableParentGenerator``：从元素自身一路往上试。

    ★ 多元素那一支（``elements.length > 1 ? elements : []``）在单元素时是空数组，
      产出为空 —— 保留这个结构是为了让"为什么单元素时第一组没有东西"可读。
    """
    groups: list[list[dom_match.DomNode]] = (
        [list(elements)] if len(elements) > 1 else []
    )
    groups += [[parent] for parent in _parents_within(elements[0], root)]
    for group in groups:
        for selector in _selectors_within_root(group, doc, root, root_selector):
            yield group, selector


def locator_for(nodes: list[dom_match.DomNode], target: dom_match.DomNode, doc: Document | None = None) -> str:
    """``locatorFor(el)`` 的服务端复刻：**一条**唯一命中的标准 CSS。

    失败返回空串（前端那边是抛异常，由 ``locatorCandidates`` 的 ``try/catch``
    吞掉后继续走补充锚点 —— 等价）。

    算法就是库的 ``selectorGenerator``（``maxResults: 1``，所以取**第一个**产出）：

    1. 作用域从**整份文档**开始，前缀为空；
    2. 依次用"元素自身 → 父 → 祖父 → …"作为锚点，在**当前作用域**内生成唯一
       选择器；第一条能通过"作用域内唯一"的就拿来；
    3. 那一条再在**整份文档**上验一次；通过就是答案；不通过就把它当新前缀、
       把锚点元素当新作用域，回到第 2 步往上找一层。

    ★ 第 2、3 步是**两次不同的验证**，不能合并成一次：第 2 步决定"这段前缀算不算
      可用锚点"，第 3 步决定"整条选择器在文档里是不是唯一"。合并会让
      "父级唯一但整条不唯一"的情况被误判成成功，产出一条指错元素的定位。
    """
    if not nodes:
        return ""
    doc = doc or Document(nodes)
    root: dom_match.DomNode | None = None  # None = 整份文档
    root_selector = ""
    while True:
        found_any = False
        advanced = False
        for _group, selector in _closest_identifiable_parents(
            [target], doc, root, root_selector
        ):
            found_any = True
            if _test_selector(doc, selector, [target], None):
                return selector
            # 第一条"作用域内唯一、文档内不唯一"的选择器 → 拿它当新前缀，
            # 并把作用域收进它选中的那个元素，下一轮继续往外找
            root_selector = selector
            root = _group[0]
            advanced = True
            break
        if not found_any or not advanced:
            return ""


# ---------------------------------------------------------------------------
# locatorCandidates 本体
# ---------------------------------------------------------------------------


def candidates_of(
    nodes: list[dom_match.DomNode],
    target: dom_match.DomNode,
    doc: Document | None = None,
) -> list[dict]:
    """一个元素的多条定位候选，按置信度降序 —— ``locatorCandidates()`` 的复刻。

    返回 ``[{"locator", "confidence", "basis", "why"}]``，字段名与前端
    ``LocatorCandidate``（``locator.ts`` :103）逐字一致（前端的 ``score`` 在这里
    就叫 ``confidence`` —— 不是两套字段，是同一个东西）。

    ★ 三条硬规则，都是**前端的**行为、不是我们的选择：

    1. **来源必须不同**：主定位 + 测试钩子 + 唯一 class + 祖先作用域，而不是同一个
       锚点换写法（实测那种跨快照零提升）。
    2. **不唯一的一律丢弃**：留一条会命中多个的候选，等于留一个会说谎的定位。
    3. **算不出来就返回空列表**，绝不造一条假候选 —— 假的会换来一个恒亮的绿勾
       （``docs/dom-regions.md`` §6.4.2）。
    """
    doc = doc or Document(nodes)
    raw: list[str] = []

    # 1) 主定位：库给的（内部按 id → attribute → class → tag → 位置 挑）
    main = locator_for(nodes, target, doc)
    # 前端：``if (main && !main.includes(":scope")) raw.push(main)``
    if main and ":scope" not in main:
        raw.append(main)

    tag = target.tag
    attrs = target.attrs or {}

    # 2) 补充：测试钩子（库不保证优先选它，但它是我们最想要的）
    for attr in _TEST_HOOK_ATTRS:
        value = attrs.get(attr)
        if not value:
            continue
        raw.append(f'[{attr}="{_escape_double_quotes(str(value))}"]')

    # 3) 补充：唯一 class（库可能已经用了，去重会处理）
    for token in _class_list(target):
        if not token or token.startswith("tvr-") or _is_dynamic_class(token):
            continue
        raw.append(f"{tag}.{_css_escape(token)}")
        break  # 一个就够，多了是"同一锚点换写法"

    # 4) 兜底：祖先作用域（用父级 id / 父级第一个稳定 class + 自身 tag）
    parent = target.parent
    if parent is not None:
        parent_id = str((parent.attrs or {}).get("id") or "")
        if parent_id:
            raw.append(f"#{_css_escape(parent_id)} > {tag}")
        else:
            for token in _class_list(parent):
                if not token or token.startswith("tvr-") or _is_dynamic_class(token):
                    continue
                raw.append(f".{_css_escape(token)} {tag}")
                break

    # 验证唯一命中 + 去重 + 打分
    seen: set[str] = set()
    out: list[dict] = []
    for selector in raw:
        if not selector or selector in seen:
            continue
        # ★ 不该当锚点的标记（我们自己注入的 + 回放工具注入的）一律丢弃：
        #   它们在预览里"唯一命中"，拿出去一个都用不了
        if _has_disallowed_mark(selector):
            continue
        seen.add(selector)
        if not _test_selector(doc, selector, [target], None):
            continue
        score, basis, why = confidence.confidence_of(selector)
        out.append(
            {"locator": selector, "confidence": score, "basis": basis, "why": why}
        )

    # 前端 ``out.sort((a, b) => b.confidence - a.confidence)``。
    # ★ Python 的 ``sorted`` 与 JS 的 ``Array.sort`` 都**稳定**，同分候选保持 raw
    #   里的先后；显式用 ``reverse=True`` 而不是取负再排，读起来就是"降序"。
    out.sort(key=lambda item: item["confidence"], reverse=True)
    return out


def text_of(node: dom_match.DomNode, limit: int = 60) -> str:
    """元素文本 —— 与前端 ``regions.textOf(el, 60)`` 同口径。

    前端是 ``(el.textContent ?? "").replace(/\\s+/g, " ").trim().slice(0, limit)``。
    ``DomNode.text`` 已经做了"子树有界收集 + 空白归一"，这里只补最后两步。

    ★ 为什么不自己走一遍子树：``DomNode.text`` 是**有界**收集（深度 ≤6、
      总长 ≤120），再写一份会让两处的截断点不同 —— 而文本会直接显示给人看、
      也会进 MCP 响应，两边不一致就会被当成数据错。
    """
    return _js_trim(node.text)[:limit]


__all__ = [
    "OUR_MARK_PATTERN",
    "RUNTIME_MARK_PATTERN",
    "Document",
    "candidates_of",
    "evaluate_on",
    "locator_for",
    "text_of",
]
