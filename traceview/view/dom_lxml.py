"""node-array → lxml 树，以及其上的 selector 求值 / 陷阱探测 / 失败反馈。

为什么必须共用一棵树
====================

``lxml.html.fromstring`` 每次调用都产生**全新**的节点对象，跨树比较 ``is``
永远失败。而语义判定用的是对象身份（``hits[0] is target``，设计 §6.2）——
一旦每次校验都重建树，「命中目标」永远判不出来。实测复用一棵树省 **237 倍**
（37.5 ms 建树 vs 0.159 ms 单次求值），所以 ``DomTree`` 是**一次请求内共享**
的对象：调用方建一次、一路传下去，不要在校验循环里重建。

实测（本仓库归档 ``4c9bc87e153fee76``，6.8 MB / 2529 节点）
=========================================================

- 节点数组 → HTML 字符串（``_to_html``）：**中位 0.012 s**（5 次：0.010–0.017 s）
- :meth:`DomTree.from_node_array`（含 ``lxml.html.fromstring``）：
  **中位 0.077 s**（5 次：0.062–0.095 s），满足「≤ 0.1 s」的性能验收
- 单次 CSS 求值：**≈ 0.16 ms**
- ``div.file-name`` 命中 **11** 个；``div[title="V11"]`` 命中 **1** 个
- 计数索引（:meth:`DomTree.counts`）：**≈ 11 ms / 2529 元素**，一次建好，
  之后 :func:`compute_traps` / :func:`distinguishing_attrs` 全走 O(1) 查询
- :func:`compute_traps`：58 个真实交互元素（``build_view`` 的 199 个里能唯一
  解析的）→ **≈ 6 ms** 判出 43 条陷阱；60 个随机元素（含冷建索引）16–30 ms；
  最坏的 60 个连续窗口 ≈ 61 ms，仍在 100 ms 预算内

``None`` 与 ``[]`` 的区别（**整个校验语义靠它**）
================================================

- ``None`` = 这棵树**给不出**这个 selector 的答案（语法错 / 不是元素选择器）；
- ``[]`` = 求值成功，**没有**命中。

混成一个返回值，调用方就会把「语法不支持」报成「元素消失了」，模型也会被
引向错误的方向。

刻意**不**支持的
================

- Playwright 链语法 ``>>``（含 ``>> nth=`` / ``internal:control=``）：既不是
  CSS 也不是 XPath，一律判 invalid（设计 §6.1、约束 C8）。实测 ``build_view``
  的 ``sel`` 有 65% 带 ``>> nth=``，漏判会把内部格式当成可复用定位。
- 只按设计 §6.1 的判定顺序分派：``//`` 或 ``(/`` 开头 → XPath；否则 CSS；都
  失败 → invalid。因此**单斜杠**绝对路径（``/html/body``）按 invalid 处理。
- 手写 XPath 求值器（约束 C7）：求值全部交给 lxml，本模块只做分类与包装。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

import lxml.html
from cssselect import SelectorError
from lxml import etree

#: 失败反馈里最多列几个命中元素（设计 §6A.4：8 个约 126 tokens，再多是浪费）。
MAX_CANDIDATES = 8

#: ``describe()`` 里文本的截断长度。
TEXT_LIMIT = 40

#: ``describe()`` 取文本时最多读多少字符（提前停，见 :func:`_node_text`）。
_TEXT_BUDGET = 320

#: 能唯一区分元素的属性，按优先级排（任务书 T1-6，11 个）。
#:
#: ★ ``placeholder`` 必须在列表里。实测归档里带 ``placeholder`` 的元素只有
#:   1 个 —— 但它恰好就是 T1-9b 空格诊断要点名的那个 ``<input>``，而且是它
#:   唯一稳定、唯一的锚点（``title=''`` 为空、``type="text"`` 命中多个）。
#:   不在这个列表里，那个元素就永远拿不到 ``use``，AI 在最需要提示的地方
#:   反而没有提示。
ATTR_PRIORITY = (
    "data-testid",
    "data-test",
    "data-cy",
    "data-auto",
    "id",
    "title",
    "placeholder",
    "name",
    "role",
    "aria-label",
    "type",
)

#: :func:`patterns_of` 逐个产出的候选属性（任务书 T1-5，7 个），按优先级排。
#:
#: ★ 顺序即优先级，且**每个有值的都要产出一条**，不是只取第一个 —— 见
#:   :func:`patterns_of` 的 docstring 与任务书 T1-6 的「为什么」。
PATTERN_ATTRS = (
    "title",
    "data-auto",
    "placeholder",
    "name",
    "role",
    "aria-label",
    "type",
)

#: :func:`describe` 保留的属性（任务书 T1-8，8 个）。
DESCRIBE_ATTRS = (
    "title",
    "data-auto",
    "placeholder",
    "name",
    "role",
    "aria-label",
    "id",
    "type",
)

#: ``diagnose_miss`` 五类判定，越靠前越优先（T1-9b 的表格顺序）。
DIAGNOSIS_PRIORITY = {
    "value_matches_but_selector_wrong": 0,
    "value_on_other_element": 1,
    "suspected_translation": 2,
    "suspected_whitespace": 3,
    "fabricated": 4,
    "unknown": 5,
}

_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")

#: :meth:`DomTree.counts` 的返回形状（见该方法的 docstring）。
_Counts = dict[str, dict[Any, int]]

#: Playwright 专有语法：浏览器能求值，但既不是 CSS 也不是 XPath 1.0。
_PLAYWRIGHT_ONLY = re.compile(
    r"text=|:has-text\(|:text-is\(|:text\(|internal:|\bnth=",
    re.IGNORECASE,
)

#: ``[...]`` 内容（取最内层，和 ``selector_blacklist`` 同口径）。
_BRACKET = re.compile(r"\[([^\[\]]*)\]")

#: ``[attr="value"]`` / ``[@attr='value']`` / ``[attr!="value"]``。
_ATTR_QUOTED = re.compile(r"""@?([A-Za-z_][\w:.-]*)\s*(?:=|\!=)\s*(?:"([^"]*)"|'([^']*)')""")

#: ``[attr=value]``（不带引号）。
_ATTR_BARE = re.compile(r"""@?([A-Za-z_][\w:.-]*)\s*=\s*([^"'\s\]\[]+)""")

#: XPath ``contains(@class, "x")``。
_CONTAINS = re.compile(r"""contains\(\s*@?([\w:.-]+)\s*,\s*["']([^"']*)["']\s*\)""")

#: 任意双引号 / 单引号字符串字面量（兜底：XPath 里属性名之外的写法）。
_QUOTED = re.compile(r'"([^"]*)"|\'([^\']*)\'')

#: CSS 类名 token：``div.file-name``、``.anticon``。
_CLASS_TOKEN = re.compile(r"\.(-?[A-Za-z_][\w-]*)")

#: CSS id token：``#search-input``。
_ID_TOKEN = re.compile(r"#([\w-]+)")


# ---------------------------------------------------------------------------
# node-array → HTML
# ---------------------------------------------------------------------------


def _html_esc(value: object) -> str:
    """属性值转义：``& < > "``（顺序不能反，``&`` 必须第一个替换）。"""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _css_string(value: str) -> str:
    """把值放进 CSS 双引号字符串里所需的转义。

    只转义 ``"`` 与 ``\\`` 在真实页面里够用，但换行/制表符会让 cssselect 直接
    抛 ``Invalid string``，所以按 CSS 规范转成 ``\\A`` / ``\\9`` 这类十六进制
    转义 —— 否则「属性值里有换行就永远构造不出可求值的 selector」。
    """
    out: list[str] = []
    for ch in value:
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\A ")
        elif ch == "\r":
            out.append("\\D ")
        elif ch == "\f":
            out.append("\\C ")
        elif ch == "\t":
            out.append("\\9 ")
        else:
            out.append(ch)
    return "".join(out)


def _attr_selector(tag: str, attr: str, value: str) -> str:
    """``tag[attr="value"]``，值已按 CSS 字符串转义。"""
    return f'{tag}[{attr}="{_css_string(value)}"]'


def _open_tag(node: list[Any]) -> str:
    """元素节点的开始标签；``__playwright*`` 内部标记不进 DOM。"""
    tag = str(node[0])
    attrs = node[1] if len(node) > 1 and isinstance(node[1], Mapping) else {}
    parts: list[str] = ["<", tag]
    for key, value in attrs.items():
        name = str(key)
        if name.startswith("__playwright"):
            continue
        parts.append(" ")
        parts.append(name)
        if value != "":
            parts.append(f'="{_html_esc(value)}"')
    parts.append(">")
    return "".join(parts)


def _to_html(node: object) -> str:
    """把 node-array 还原成 HTML 字符串。

    形状是 ``[tag, attrs, ...children]``，``children`` 里的裸字符串是文本节点。
    规则（设计 §4.4）：

    - 文本节点**原样返回、不转义**（快照里的文本就是 ``node.nodeValue``；
      实测归档里没有含 ``<`` / ``&`` 的文本节点）；
    - 属性值转义 ``& < > "``；
    - 跳过 ``__playwright*`` 属性（内部标记，不属于页面 DOM）；
    - 空属性值输出成裸属性名（``data-v-x``），与浏览器 ``outerHTML`` 一致。

    ★ 实现用**显式栈 + list.append + "".join"**：``+=`` 在 6.8 MB 页面上是
      O(n²)；显式栈顺带免疫深嵌套（真实归档最深 26 层，但这是外部输入，
      不该由 Python 递归上限兜底）。结束标签当作普通字符串压栈，所以文本
      节点与结束标签共用同一条「原样输出」分支。
    """
    if isinstance(node, str):
        return node
    if not isinstance(node, list) or not node or not isinstance(node[0], str):
        return ""
    out: list[str] = []
    stack: list[object] = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
            continue
        if not isinstance(item, list) or not item or not isinstance(item[0], str):
            continue
        out.append(_open_tag(item))
        stack.append(f"</{item[0]}>")
        stack.extend(reversed(item[2:]))
    return "".join(out)


# ---------------------------------------------------------------------------
# 树
# ---------------------------------------------------------------------------


def _is_element(node: object) -> bool:
    """是不是 lxml 元素节点（``//div/@title`` 给的是字符串，得排除）。"""
    return hasattr(node, "tag") and hasattr(node, "attrib")


class DomTree:
    """一次请求内共用的 lxml 树。★ 必须复用，不能每次重建（省 237 倍）。

    构造请用 :meth:`from_node_array`；``css`` / ``xpath`` / ``select`` 的返回值
    严格区分「不支持」（``None``）与「没命中」（``[]``）。
    """

    __slots__ = ("_counts", "_root", "_values")

    def __init__(self, root: Any) -> None:
        self._root = root
        #: 懒建的「整页属性值 / 类名 / 文本」索引，供 diagnose_miss 用。
        self._values: dict[str, Any] | None = None
        #: 懒建的计数索引，供 compute_traps / distinguishing_attrs 用。
        self._counts: _Counts | None = None

    @classmethod
    def from_node_array(cls, node_array: object) -> DomTree:
        """从 ``load_snapshot()['html']`` 那份 node-array 建树。

        实测：6.8 MB / 2529 节点，还原 0.04 s + 解析 55–80 ms，合计 ≤ 0.12 s。

        ★ 空数组或空节点抛 ``ValueError``、``node_array[0]`` 不是字符串抛
          ``TypeError``：静默返回空树会让后续校验把「页面没取到」误报成
          「selector 全部 miss」。
        """
        if not isinstance(node_array, list) or not node_array:
            raise ValueError("node_array 必须是 [tag, attrs, ...children] 形状的列表")
        if not isinstance(node_array[0], str):
            raise TypeError(f"node_array[0] 必须是 tag 字符串，实际是 {type(node_array[0])}")
        html = _to_html(node_array)
        if not html:
            raise ValueError("node_array 为空或不是合法节点，无法建树")
        return cls(lxml.html.fromstring(html))

    @property
    def root(self) -> Any:
        """lxml 根元素（``<html>``）。"""
        return self._root

    def css(self, selector: str) -> list[Any] | None:
        """CSS 求值。``None`` = 语法不支持；``[]`` = 没有命中。

        ★ 除 ``cssselect.SelectorError`` 外还要接 ``lxml.etree.Error``：
          ``svg|path`` 这类写法能通过 cssselect 的语法分析，却在翻译成
          XPath 时因未定义命名空间抛 ``XPathEvalError``（实测）。漏接它
          会让一条怪 selector 直接 500。
        """
        text = selector.strip() if isinstance(selector, str) else ""
        if not text:
            return None
        try:
            return list(self._root.cssselect(text))
        except (SelectorError, etree.Error, ValueError, TypeError):
            return None

    def xpath(self, selector: str) -> list[Any] | None:
        """XPath 求值。``None`` = 语法不支持或结果不是元素节点；``[]`` = 没有命中。

        ``count(//div)`` / ``//div/@title`` 这类**语法合法但产生标量或字符串**
        的表达式返回 ``None``：调用方要的是可比对身份的节点，把 ``float`` 或
        ``str`` 混进 ``hits`` 只会让 ``hits[0] is target`` 变成静默的 miss。
        """
        text = selector.strip() if isinstance(selector, str) else ""
        if not text:
            return None
        try:
            found = self._root.xpath(text)
        except (etree.XPathError, ValueError, TypeError):
            return None
        if not isinstance(found, list):
            return None
        nodes = [n for n in found if _is_element(n)]
        if not nodes and found:
            return None
        return nodes

    def select(self, selector: str) -> tuple[str, list[Any] | None]:
        """统一分派，返回 ``(kind, hits)``，kind ∈ ``{"css","xpath","invalid"}``。"""
        return classify_selector(self, selector)

    def _index(self) -> tuple[dict[str, int], set[str], set[str]]:
        """整页索引：``(属性值计数, 类名 token 集合, 文本节点集合)``。

        懒建一次（实测约 23 ms），供 :func:`diagnose_miss` 判「这个值在整页
        到底存不存在」。用索引而不是每次 ``//*[@*=$v]``：后者单次 1.5 ms，
        一条失败 selector 要查好几个值，累起来就把反馈的 0.1 ms 预算烧光。
        """
        if self._values is None:
            attr_values: dict[str, int] = {}
            classes: set[str] = set()
            for node in self._root.iter():
                attrs = getattr(node, "attrib", None)
                if attrs is None:
                    continue
                for value in attrs.values():
                    text = str(value)
                    attr_values[text] = attr_values.get(text, 0) + 1
                for token in str(attrs.get("class") or "").split():
                    classes.add(token)
            texts = {str(t) for t in self._root.itertext() if str(t).strip()}
            self._values = {"attrs": attr_values, "classes": classes, "texts": texts}
        return (
            self._values["attrs"],
            self._values["classes"],
            self._values["texts"],
        )

    def counts(self) -> _Counts:
        """整页计数索引，懒建一次（实测 ≈ 11 ms / 2529 元素）。

        :func:`compute_traps` 与 :func:`distinguishing_attrs` 都要问「这条朴素
        写法会命中几个」。老老实实跑 ``cssselect`` 的话，58 个交互元素就要
        178 次求值、84 ms（实测）—— 占了 ``build_view`` 的 76 ms 还不够用。
        而这三类计数全都可以在**一次遍历**里数出来，之后每次查询 O(1)：

        - ``tag_attr[(tag, attr, value)]``：命中 ``tag[attr="value"]`` 的元素数
        - ``tag_class[(tag, token)]``：命中 ``tag.token`` 的元素数
        - ``class[token]``：命中 ``.token`` 的元素数
        - ``nth[(tag, n)]``：命中 ``tag:nth-of-type(n)`` 的元素数（即「在各自
          父节点里是第 n 个该 tag 子节点」的元素总数）

        ★ class 必须按**元素**去重：实测 ``class="el-dropdown-menu el-popper
        el-dropdown-menu create-dropdown zh"`` 里同一个 token 出现了两次，
          按 token 累加会把 ``ul.el-dropdown-menu`` 数成 4 个（真实是 3 个）。

        ★ 兄弟序号的分组键必须是**父元素本身**，不能用 ``id(parent)``：
          lxml 的代理对象是按需创建的，``getparent()`` 每次调用都可能返回新
          代理，旧代理一旦没被引用就会被回收，``id`` 随即被下一个父节点复用。
          实测用 ``id()`` 时 ``div:nth-of-type(1)`` 数成 92 个（真实 188 个）——
          而 92 = 188 的一半左右，正是「两个父节点共用一个 id 桶」的症状。
          用元素本身作键时，代理在字典存活期间不会被回收，计数与 ``cssselect``
          逐条相等（188 / 74 / 8 全部对上）。
        """
        if self._counts is None:
            tag_attr: dict[tuple[str, str, str], int] = {}
            tag_class: dict[tuple[str, str], int] = {}
            class_count: dict[str, int] = {}
            nth: dict[tuple[str, int], int] = {}
            seen: dict[Any, dict[str, int]] = {}
            for node in self._root.iter():
                tag = node.tag
                if not isinstance(tag, str):
                    continue
                attrib = node.attrib
                for attr, value in attrib.items():
                    key = (tag, str(attr), str(value))
                    tag_attr[key] = tag_attr.get(key, 0) + 1
                for token in set(str(attrib.get("class") or "").split()):
                    class_count[token] = class_count.get(token, 0) + 1
                    key2 = (tag, token)
                    tag_class[key2] = tag_class.get(key2, 0) + 1
                parent = node.getparent()
                if parent is not None:
                    per = seen.get(parent)
                    if per is None:
                        per = seen[parent] = {}
                    ordinal = per.get(tag, 0) + 1
                    per[tag] = ordinal
                    nth[(tag, ordinal)] = nth.get((tag, ordinal), 0) + 1
            self._counts = {
                "tag_attr": tag_attr,
                "tag_class": tag_class,
                "class": class_count,
                "nth": nth,
            }
        return self._counts

    def ordinal_of(self, el: Any) -> int:
        """``el`` 在父节点里是第几个同 tag 子节点（1-based；无父节点给 0）。"""
        return sum(1 for _ in el.itersiblings(tag=el.tag, preceding=True)) + 1


# ---------------------------------------------------------------------------
# selector 分类
# ---------------------------------------------------------------------------


def classify_selector(
    tree: DomTree, selector: str
) -> tuple[str, list[Any] | None]:
    """``(kind, hits)``，kind ∈ ``{"css","xpath","invalid"}``。

    判定顺序（设计 §6.1）：``>>`` → invalid；``//`` / ``(/`` 开头 → XPath；
    否则 CSS；CSS 也吃不下的 → invalid。

    ★ ``>>`` 一律 invalid，**连写在属性值里也判**：``div[title="a>>b"]`` 这种
      写法在真实页面里不存在，而漏判一条 Playwright 链的代价是模型收到一条
      完全错误的「命中 N 个」。宁可严格。
    """
    if not isinstance(selector, str):
        return ("invalid", None)
    text = selector.strip()
    if not text:
        return ("invalid", None)
    if ">>" in selector:
        return ("invalid", None)
    if text.startswith(("//", "(/")):
        hits = tree.xpath(text)
        return ("xpath", hits) if hits is not None else ("invalid", None)
    hits = tree.css(text)
    return ("css", hits) if hits is not None else ("invalid", None)


# ---------------------------------------------------------------------------
# 朴素写法与区分属性
# ---------------------------------------------------------------------------


def patterns_of(el: Any) -> list[tuple[str, str]]:
    """该元素「模型真会写、且撞车有信息量」的朴素写法 ``[(kind, pattern)]``。

    五类（**剔除裸 tag**：实测 60/60 全撞车，报出来是噪音）：

    1. ``tag.class``（取第一个 class）
    2. ``.class``
    3. ``tag.2class``（≥2 个 class 时）
    4. ``attr[<name>]``：:data:`PATTERN_ATTRS` 里**每个有值的属性各一条**
    5. ``nth``：``tag:nth-of-type(n)``（有同 tag 兄弟时）

    ★ 第 4 类**必须遍历全部候选属性，不能只取第一个**。真实反例（任务书
      T1-6 记录的实测修正）::

          <input title='' type='text' placeholder='搜索    (Ctrl+F)' id='search-input'>

      「只取第一个」只会产出 ``input[type="text"]``（命中多个），把
      ``placeholder`` 完全丢掉 —— 而它在这个元素上唯一，是这个元素唯一稳定
      的锚点，也是 T1-9b 空格诊断点名要用的那个值。一个元素因此产出多条
      attr 模式是**正常**的，调用方不要假设「attr 只有一条」。
    """
    tag = str(getattr(el, "tag", "") or "")
    if not tag:
        return []
    out: list[tuple[str, str]] = []
    classes = [c for c in str(el.get("class") or "").split() if c]
    if classes:
        out.append(("tag.class", f"{tag}.{classes[0]}"))
        out.append(("class", f".{classes[0]}"))
        if len(classes) > 1:
            out.append(("tag.2class", f"{tag}.{classes[0]}.{classes[1]}"))
    for attr in PATTERN_ATTRS:
        value = el.get(attr)
        if value:
            out.append((f"attr[{attr}]", _attr_selector(tag, attr, str(value))))
    parent = el.getparent()
    if parent is not None:
        siblings = [child for child in parent if child.tag == tag]
        if len(siblings) > 1:
            out.append(("nth", f"{tag}:nth-of-type({siblings.index(el) + 1})"))
    return out


def _unique_hit(tree: DomTree, tag: str, attr: str, value: str) -> bool:
    """``tag[attr="value"]`` 是否**只命中一个元素**。

    用计数索引判（O(1)）。调用方只在「``value`` 确实取自某个元素自身」时用它，
    于是一旦计数为 1，那个唯一命中必然就是该元素 —— 不需要再比身份。
    """
    return tree.counts()["tag_attr"].get((tag, attr, value), 0) == 1


def distinguishing_attrs(tree: DomTree, el: Any) -> list[str]:
    """能**唯一命中**该元素的属性名，按 :data:`ATTR_PRIORITY` 排。

    判唯一走 :meth:`DomTree.counts` 的计数索引（O(1)），不逐条跑
    ``cssselect``：58 个交互元素 × 10 个属性优先级的真实求值是 68 次
    ``cssselect``、约 4 ms，而建索引一次 11 ms 就能服务整批。

    ``value`` 里的 ``"`` 不在这里处理 —— 计数键是**原始字符串**，与 CSS 转义
    无关；只有真要拼出 selector 时（:func:`_attr_selector`）才转义。
    """
    tag = str(getattr(el, "tag", "") or "")
    if not tag:
        return []
    counts = tree.counts()["tag_attr"]
    out: list[str] = []
    for attr in ATTR_PRIORITY:
        value = el.get(attr)
        if not value:
            continue
        if counts.get((tag, attr, str(value)), 0) == 1:
            out.append(attr)
    return out


def _pattern_hits(tree: DomTree, el: Any, kind: str, pattern: str) -> int | None:
    """这条朴素写法会命中几个 —— 尽量走计数索引，算不出才真求值。

    返回 ``None`` 表示「索引答不了」：调用方退回 :func:`_safe_css`。
    """
    counts = tree.counts()
    if kind == "tag.class":
        tag, _, token = pattern.partition(".")
        return counts["tag_class"].get((tag, token), 0)
    if kind == "class":
        return counts["class"].get(pattern[1:], 0)
    if kind == "nth":
        return counts["nth"].get((str(getattr(el, "tag", "")), tree.ordinal_of(el)), 0)
    if kind.startswith("attr[") and kind.endswith("]"):
        attr = kind[5:-1]
        value = el.get(attr)
        if value is None:
            return None
        return counts["tag_attr"].get((str(getattr(el, "tag", "")), attr, str(value)), 0)
    return None


def compute_traps(
    tree: DomTree,
    elements: Mapping[str, Any] | Iterable[tuple[str, Any]],
) -> dict[str, dict[str, Any]]:
    """``{key: {"kind","naive","hits","use"}}``，只记**第一个**撞车的模式。

    - 命中 > 1 才算陷阱；**无陷阱的元素不出现在结果里**（省 token）；
    - 单条 pattern 求值异常时跳过，不中断整批；
    - ``elements`` 收 ``{key: element}``（M5 的 ``targets``）或
      ``[(key, element)]``，键原样回填。

    ★ 命中数走 :meth:`DomTree.counts` 的计数索引，不逐条 ``cssselect``。
      索引一次约 11 ms + 每次 O(1) 查询；这与「逐条求值」相比不是微优化 ——
      ``build_view`` 本身只要 76 ms，陷阱探测不能比它还贵。

    实测（归档 ``4c9bc87e153fee76``，各 9 次取中位；★★ 口径必须连同取样方式
    一起读，换一种取样数字会差一个量级）：

    - 文档前 60 个元素：          **0.43 ms**
    - 随机 60 个元素：            **0.54 ms**
    - **class token 最多**的 60 个：**1.07 ms**（平均 3.15 个 token）
    - **patterns 最多**的 60 个：  **9.24 ms**（平均 4.43 条 pattern）
    - 冷路径（每次新建树、索引在建树后首次构建）：约 **90 ms**

    说明：本函数不用 ``_pair_unique`` 之类的逐条 ``cssselect`` 回落，
    所以「class token 多少」几乎不影响耗时；真正影响的是 pattern 条数
    （每多一条就多一次 O(1) 索引查询）。历史版本里曾有一版对每个双 token
    组合都跑一次 ``cssselect``，在「class token 最多」的取样上达 25 ms 以上，
    已删除（见 :func:`usable_anchors` 的冗余性论证）。

    11 个带 title 的 ``div.file-name`` **全部**判出 ``tag.class`` 撞车
    （``div.file-name`` 命中 11 个）、可用属性都是 ``["title"]``；唯一的例外是
    表头 ``div.file-colum-title``（无 title），它的撞车模式是
    ``div.file-colum-title``（命中 3 个），``use`` 回落到
    ``div[class="file-colum-title file-name"]``（见 :func:`usable_anchors`）。
    """
    out: dict[str, dict[str, Any]] = {}
    for key, el in _keyed(elements):
        for kind, pattern in patterns_of(el):
            hits = _pattern_hits(tree, el, kind, pattern)
            if hits is None:
                found = _safe_css(tree, pattern)
                if not found:
                    continue
                hits = len(found)
            if hits <= 1:
                continue
            out[key] = {
                "kind": kind,
                "naive": pattern,
                "hits": hits,
                "use": usable_anchors(tree, el),
            }
            break
    return out


def usable_anchors(tree: DomTree, el: Any) -> list[str]:
    """``use`` 的内容：**所有**能唯一命中该元素的锚点（属性名与模式串混排）。

    ★ 为什么不能只返回 :func:`distinguishing_attrs`：

      ``distinguishing_attrs`` 只看 :data:`ATTR_PRIORITY` 里的 11 个属性。
      但元素的 **class 完整值**经常唯一，而 ``class`` 是复合值、天然不在
      ``ATTR_PRIORITY`` 里。

      实测（归档 ``4c9bc87e153fee76``）★ 两个口径必须分开读，混用会差一倍多：

      **全量 2529 个元素**（:func:`usable_anchors` 逐个调用，含无陷阱的元素）:
      ``use`` 为空 **1787** 个 = 1479 无 class + 308 class 不唯一；
      另有 **124** 个元素 ``distinguishing_attrs`` 为 ``[]`` 但完整 class 值唯一，
      靠本函数兜底才拿到锚点。

      **陷阱域 1176 个元素**（:func:`compute_traps` 真正产出 ``use`` 的范围，
      其余 1353 个元素没有陷阱、根本不算 ``use``）:
      ``use`` 为空 **897** 个 = 589 无 class + 308 class 不唯一；
      class 兜底 **82** 个。两个口径的 ``class 不唯一`` 都是 308（那 308 个都有
      陷阱），差在「无 class 且无陷阱」的元素。

      下面举的三个例子属于这 82 个（陷阱域口径）:

          <div class='body-right'>            撞车 div:nth-of-type(2) 命中 74
                                              现成唯一锚点 div[class="body-right"]
          <span class='go-back'>              撞车 span:nth-of-type(1) 命中 87
                                              现成唯一锚点 span[class="go-back"]
          <div class='file-colum-title file-name'>
                                              撞车 div.file-colum-title 命中 3
                                              现成唯一锚点
                                              div[class="file-colum-title file-name"]

      只返回 ``distinguishing_attrs`` 等于告诉模型「你撞了 74 个」却不告诉它
      「你手上的 ``body-right`` 是唯一的」。这正是任务书为 ``placeholder``
      修掉的那类缺陷在 ``class`` 上的复现。

    ★ 返回格式：纯属性名（``"title"``）与可直接照抄的模式串
      （``'div[class="a b"]'``）混排。调用方（M5 的提示词）两者都能直接展示。

    ★ 只有两条路径，**不做** ``tag.a`` / ``tag.a.b`` 这类单 token 与双 token
      组合。原因是它们与「完整 class 值」严格冗余：

      ``tag[class="a b"]`` 是**最严格**的 class 匹配（要求 class 值完全相等）。
      它若不唯一，则至少有两个元素带完全相同的 class 值 —— 那两个元素同样都
      含 ``a``、也都含 ``a b``，所以 ``tag.a`` / ``tag.a.b`` **必然**也不唯一
      （匹配条件更宽）。反向扫描全页 2529 个元素验证：单 token 唯一但完整值
      不唯一的有 **0 个**，双 token 同一口径也是 **0 个**。

      所以这两条分支永远产不出「完整 class 值」拿不到的东西，只会把 ``use``
      撑长。实测冗余量（只统计**有陷阱**的元素，那才是 ``use`` 真正被算的
      范围，共 451 个带 class）：单 token 分支产出 120 条、双 token 分支产出
      123 条（其中 50 条的两个 token 各自已唯一 —— 连双 token 分支本身都是
      多余的），合计 243 条锚点全部与保留的完整 class 值锚点重复。
    """
    out: list[str] = list(distinguishing_attrs(tree, el))
    seen = set(out)

    tag = str(getattr(el, "tag", "") or "")
    if not tag:
        return out

    # 完整 class 值（`tag[class="a b"]`）：最精确，能命中就一定能用
    full = el.get("class")
    if full:
        counts = tree.counts()
        key = (tag, "class", str(full))
        if (counts.get("tag_attr") or {}).get(key, 0) == 1:
            sel = _attr_selector(tag, "class", str(full))
            if sel not in seen:
                seen.add(sel)
                out.append(sel)

    return out


def _safe_css(tree: DomTree, selector: str) -> list[Any] | None:
    """``tree.css`` 的**不抛**包装：单条 pattern 求值失败只影响这一条。

    陷阱探测与 ``did_you_mean`` 都是「锦上添花」的信息，一条怪 pattern 不该
    让整批探测中断（设计 T1-7：单条异常跳过）。
    """
    try:
        return tree.css(selector)
    except Exception:  # noqa: BLE001 —— 见 docstring：降级为「这条求不出值」
        return None


def _keyed(elements: object) -> list[tuple[str, Any]]:
    """把 ``{key: el}`` 或 ``[(key, el)]`` 统一成 ``[(str, el)]``。"""
    if isinstance(elements, Mapping):
        return [(str(k), v) for k, v in elements.items()]
    pairs: list[tuple[str, Any]] = []
    for item in elements if isinstance(elements, Iterable) else []:
        if (
            isinstance(item, (tuple, list))
            and len(item) == 2
            and isinstance(item[0], str)
        ):
            pairs.append((item[0], item[1]))
            continue
        raise TypeError("elements 必须是 {key: element} 或 [(key, element)]")
    return pairs


# ---------------------------------------------------------------------------
# 描述
# ---------------------------------------------------------------------------


def _node_text(node: Any) -> str:
    """节点文本：压空白后截 :data:`TEXT_LIMIT`。

    ★ 不能用 ``text_content()``：那是**整棵子树**的全量拼接，在本仓库归档上
      对 ``<html>`` 一次就要 84 ms、对根节点批量调用是 180 ms（实测 8 个
      元素），而 ``multi`` 反馈在 8 候选上每个请求都要跑。这里用
      ``itertext()`` 并**提前停**在 320 字符处：实测 2529 个元素的输出与
      ``text_content()`` 版本**逐字相同**，成本只有 1/12。

      边界：只有当某元素的可见文本前 320 字符全被空白吃掉时，结果才会比
      全量版本短 —— 而那种元素截断到 40 字符本来就是空串。
    """
    chunks: list[str] = []
    size = 0
    for chunk in node.itertext():
        chunks.append(chunk)
        size += len(chunk)
        if size >= _TEXT_BUDGET:
            break
    return " ".join("".join(chunks).split())[:TEXT_LIMIT]


def describe(nodes: Iterable[object]) -> list[dict[str, Any]]:
    """失败反馈用：节点的 ``text``（压空白、截 40 字）+ 关键 ``attrs``。

    只留 7 个属性（:data:`DESCRIBE_ATTRS`）：``data-v-*`` / ``class`` 这类
    要么是构建产物、要么在 multi 场景里全都一样，带上只是烧 token。
    """
    out: list[dict[str, Any]] = []
    for node in nodes:
        attrs: dict[str, str] = {}
        attrib = getattr(node, "attrib", None) or {}
        for attr in DESCRIBE_ATTRS:
            value = attrib.get(attr)
            if value:
                attrs[attr] = str(value)
        text = _node_text(node) if hasattr(node, "itertext") else ""
        out.append({"text": text, "attrs": attrs})
    return out


# ---------------------------------------------------------------------------
# 失败反馈
# ---------------------------------------------------------------------------


def feedback_for(
    key: str,
    status: str,
    hits: list[Any] | None,
    target: Any,
    *,
    selector: str = "",
    tree: DomTree | None = None,
) -> dict[str, Any]:
    """按失败类型产出**可操作**反馈（设计 §6A.4）。

    - ``hit`` → ``{"status":"hit","hits":1}``
    - ``multi`` → 命中数 + 前 8 个元素的 ``text`` / ``attrs``
    - ``wrong_target`` → 「你命中的」vs「目标元素」两侧对照
    - ``invalid_syntax`` → 违反了哪条规则（``>>`` / 文本语法 / 括号未闭合…）
    - ``miss`` → 提示 + （给了 ``selector`` 和 ``tree`` 时）:func:`diagnose_miss`
      的诊断与 ``did_you_mean``

    ``selector`` / ``tree`` 是关键字参数：不给时行为与设计 §6A.3.2 的老形状
    完全一致（只有 ``hint``），给了才多出诊断。``key`` 原样回填，方便调用方
    把结果直接拼进 ``results``。
    """
    found = list(hits or [])
    result: dict[str, Any] = {"key": key, "status": status}

    if status == "hit":
        result["hits"] = 1
        return result
    if status == "multi":
        result["hits"] = len(found)
        result["candidates"] = describe(found[:MAX_CANDIDATES])
        return result
    if status == "wrong_target":
        result["you_matched"] = describe(found[:1])
        result["target_is"] = describe([target] if target is not None else [])
        return result
    if status in ("invalid", "invalid_syntax"):
        result["status"] = "invalid_syntax"
        result["rule"] = _invalid_rule(selector)
        return result
    if status != "miss":
        return result

    result["hint"] = "该 selector 在当前 DOM 上不存在，请换锚点"
    if tree is not None and target is not None:
        diagnosis = diagnose_miss(tree, target, selector)
        result["diagnosis"] = diagnosis
        suggestion = _did_you_mean(tree, target, diagnosis)
        if suggestion:
            result["did_you_mean"] = suggestion
    return result


def _invalid_rule(selector: str) -> str:
    """说明违反了哪一条：``>>`` / 文本语法 / 括号 / 引号 / 通用。"""
    text = selector or ""
    if ">>" in text:
        return '不接受 Playwright 链语法 ">>"，请用标准 CSS 或 XPath 1.0'
    if _PLAYWRIGHT_ONLY.search(text):
        return (
            "不接受 Playwright 专有文本语法（text= / :has-text() / :text-is() / "
            "internal: / nth=），请用标准 CSS 或 XPath 1.0"
        )
    if text.count("[") != text.count("]"):
        return "属性选择器括号未闭合：[ 与 ] 数量不等"
    if text.count('"') % 2 or text.count("'") % 2:
        return "引号未闭合：单/双引号数量为奇数"
    return "语法错误：既不是合法 CSS 选择器，也不是合法 XPath 1.0（XPath 请以 // 开头）"


# ---------------------------------------------------------------------------
# miss 诊断：区分「写错」「编造」「翻译」「空格压缩」
# ---------------------------------------------------------------------------


def diagnose_miss(tree: DomTree, target: Any, selector: str) -> dict[str, Any]:
    """从 selector 里抽出被引用的字面量，反查它落在哪一类（T1-9b）。

    只说「这个 selector 不存在」模型不知道该改什么；必须指出**是写错了、
    编造了、翻译了、还是空格压缩了**——四种情况的修正方向完全不同。

    返回::

        {
          "kind": 五类之一（或 "unknown"）,
          "value": 触发判定的值,
          "attribute": selector 里引用的属性名（可能是 None）,
          "message": 可直接给模型看的中文反馈,
          "target_values": {attr: 目标元素上真实存在的值},
          "values": [每个抽出的值及其判定],
        }

    ``target_values`` = 目标元素上**可安全照抄**的属性值：:func:`distinguishing_attrs`
    判出的唯一属性，加上 selector 引用到的属性（同样过一遍唯一性校验）。
    撞车的属性一律不进 —— 让模型照抄一个「页面上有 2 个」的值，等于把
    ``did_you_mean`` 变成下一次错误的来源。

    ★ 任何内部异常都降级成 ``kind="unknown"``，不抛：诊断是增值信息，
      不能因为一条怪 selector 让整个校验接口 500。
    """
    try:
        return _diagnose(tree, target, selector)
    except Exception:  # noqa: BLE001 —— 诊断失败只降级，不传播
        return {
            "kind": "unknown",
            "value": "",
            "attribute": None,
            "message": "无法从这条 selector 里抽出可比对的值，请换一个锚点重写",
            "target_values": {},
            "values": [],
        }


def _diagnose(tree: DomTree, target: Any, selector: str) -> dict[str, Any]:
    literals = _extract_literals(selector or "")
    referenced = [attr for attr, _ in literals if attr]
    target_values = _target_values(tree, target, referenced)
    verdicts: list[dict[str, Any]] = []
    chosen: dict[str, Any] | None = None
    for attr, value in literals:
        verdict = _classify_value(tree, target, attr, value, target_values)
        verdicts.append(
            {
                "attribute": attr,
                "value": value,
                "kind": verdict["kind"],
                "message": verdict["message"],
            }
        )
        if chosen is None or (
            DIAGNOSIS_PRIORITY[verdict["kind"]]
            < DIAGNOSIS_PRIORITY[chosen["kind"]]
        ):
            chosen = verdict
    if chosen is None:
        return {
            "kind": "unknown",
            "value": "",
            "attribute": None,
            "message": "这条 selector 里没有可反查的字面量（没有属性值/类名/id），"
            "请换一个带值的锚点",
            "target_values": target_values,
            "values": verdicts,
        }
    return {
        "kind": chosen["kind"],
        "value": chosen["value"],
        "attribute": chosen["attribute"],
        "message": chosen["message"],
        "target_values": target_values,
        "values": verdicts,
    }


def _classify_value(
    tree: DomTree,
    target: Any,
    attr: str | None,
    value: str,
    target_values: Mapping[str, str],
) -> dict[str, Any]:
    """按 T1-9b 的优先级判一个被引用值的类别。"""
    if not value:
        return _verdict("unknown", attr, value, "空值无法反查")

    # 1) 值确实在目标元素上 → 错的是 selector 的其他部分
    on_attr = _value_on_target(target, attr, value)
    if on_attr is not None:
        return _verdict(
            "value_matches_but_selector_wrong",
            attr,
            value,
            f"值 {value!r} 确实在目标元素的 {on_attr} 上，说明是 selector 的"
            f"其他部分（tag / class / 层级）写错了，请保留这个值、只改别处",
        )

    # 2) 值在页面上，但在别的元素上
    if _value_in_page(tree, attr, value):
        return _verdict(
            "value_on_other_element",
            attr,
            value,
            f"{value!r} 出现在页面上，但不在这条元素上（它属于别的节点）；"
            f"请换一个只在目标元素上出现的值",
        )

    real = _target_attr_value(target, attr)

    # 3) 一侧是中文、另一侧不是 → 大概率被翻译了
    if real and _looks_translated(str(real), value):
        return _verdict(
            "suspected_translation",
            attr,
            value,
            f"你可能翻译了。目标元素上的原文是 {real!r}"
            f"（{attr}={real!r}），请**逐字符照抄**，不要写成 {value!r}",
        )

    # 4) 压缩空白后相等 → 空格被改动
    whitespace = _whitespace_equal(target, attr, value)
    if whitespace is not None:
        return _verdict(
            "suspected_whitespace",
            attr,
            value,
            f"目标元素上的原文是 {whitespace!r}（注意中间的空格，共 "
            f"{len(whitespace)} 个字符），请**逐字符照抄**；你写的是 {value!r}",
        )

    # 5) 整页都不存在 → 编造
    known = "、".join(f"{k}={v!r}" for k, v in target_values.items()) or "（无可抄属性）"
    return _verdict(
        "fabricated",
        attr,
        value,
        f"{value!r} 在整页都不存在，你可能在编造。目标元素上真实存在的是：{known}",
    )


def _verdict(kind: str, attr: str | None, value: str, message: str) -> dict[str, Any]:
    return {"kind": kind, "attribute": attr, "value": value, "message": message}


def _extract_literals(selector: str) -> list[tuple[str | None, str]]:
    """抽出 selector 引用的所有字面量 ``[(attr|None, value)]``，按值去重。

    覆盖 CSS 的 ``[attr="v"]`` / ``[attr=v]`` / ``#id`` / ``.class`` 与 XPath 的
    ``@attr="v"`` / ``contains(@class,"v")`` / 裸字符串字面量。
    """
    found: list[tuple[str | None, str]] = []

    def add(attr: str | None, value: str) -> None:
        text = str(value)
        if not text.strip():
            return
        if any(text == seen for _, seen in found):
            return
        found.append((attr, text))

    for inner in _BRACKET.findall(selector):
        for match in _ATTR_QUOTED.finditer(inner):
            add(match.group(1), match.group(2) if match.group(2) is not None else match.group(3) or "")
        for match in _ATTR_BARE.finditer(inner):
            add(match.group(1), match.group(2))
    for match in _CONTAINS.finditer(selector):
        add(match.group(1), match.group(2))
    for match in _QUOTED.finditer(selector):
        add(None, match.group(1) if match.group(1) is not None else match.group(2) or "")
    stripped = _BRACKET.sub(" ", selector)
    for token in _ID_TOKEN.findall(stripped):
        add("id", token)
    for token in _CLASS_TOKEN.findall(stripped):
        add("class", token)
    return found


def _target_values(
    tree: DomTree, target: Any, referenced: Iterable[str]
) -> dict[str, str]:
    """目标元素上**真实且可区分**的值：:data:`ATTR_PRIORITY` 里唯一的属性 +
    selector 引用的、且同样唯一的属性。

    「可区分」是硬要求：把 ``aria-label="图标: caret-down"``（页面上有 2 个）
    塞进来，模型照抄就会再撞一次。所以被引用属性也走一遍唯一性校验 ——
    这一层不能省，因为 selector 可能引用 :data:`ATTR_PRIORITY` 之外的属性
    （``alt`` / ``value`` / ``href`` …），而那里同样有唯一值可抄。
    """
    if target is None:
        return {}
    out: dict[str, str] = {}
    tag = str(getattr(target, "tag", "") or "")
    unique = set(distinguishing_attrs(tree, target))
    for attr in ATTR_PRIORITY:
        value = target.get(attr)
        if value and attr in unique:
            out[attr] = str(value)
    for attr in referenced:
        if attr in out:
            continue
        value = target.get(attr)
        if not value:
            continue
        if _unique_hit(tree, tag, attr, str(value)):
            out[attr] = str(value)
    return out


def _target_attr_value(target: Any, attr: str | None) -> str | None:
    """目标元素上 ``attr`` 的真实值（``attr`` 为 None 时不猜）。"""
    if target is None or not attr:
        return None
    value = target.get(attr)
    return str(value) if value is not None else None


def _value_on_target(target: Any, attr: str | None, value: str) -> str | None:
    """值是否在目标元素上；返回命中的属性名，没有则 ``None``。"""
    if target is None:
        return None
    if attr:
        real = target.get(attr)
        if real is not None and _attr_matches(attr, str(real), value):
            return attr
        return None
    for key, real in (getattr(target, "attrib", None) or {}).items():
        if _attr_matches(str(key), str(real), value):
            return str(key)
    return None


def _attr_matches(attr: str, real: str, value: str) -> bool:
    """属性值匹配。``class`` 按 token 比，其余按整串相等。"""
    if attr == "class":
        have = set(real.split())
        want = set(value.split())
        return bool(want) and want <= have
    return real == value


def _value_in_page(tree: DomTree, attr: str | None, value: str) -> bool:
    """这个值在整页是否存在（任意属性值 / 类名 token / 文本节点）。"""
    attr_values, classes, texts = tree._index()
    if attr == "class":
        want = [token for token in value.split() if token]
        if want and any(token in classes for token in want):
            return True
    if value in attr_values:
        return True
    return value in texts


def _looks_translated(real: str, value: str) -> bool:
    """原文是中文、写出来的是非中文 → 疑似被翻译。

    方向是**单向**的，因为真实风险只有一个方向：模型把中文属性值翻成英文。
    反过来（原文 ``V11``、写出中文）更像编造 —— 把那种情况判成「翻译」会
    让模型以为只要换回中文就能过，而它其实该做的是照抄 ``V11``。

    这不是翻译检测器，也不需要是：真正有用的是下一句「原文是 X，请逐字符
    照抄」。实测归档里有 26 个非 SVG 元素带中文属性值，那 7 个 ``file-name``
    兄弟的唯一区别就是中文 title，一旦被翻译就全部无法区分。
    """
    if not real or not value or real == value:
        return False
    return bool(_CJK.search(real)) and not bool(_CJK.search(value))


def _whitespace_equal(target: Any, attr: str | None, value: str) -> str | None:
    """压缩空白后能相等的**原文**；没有则 ``None``。"""
    if target is None:
        return None
    candidates: list[str] = []
    if attr:
        real = target.get(attr)
        if real is not None:
            candidates.append(str(real))
    else:
        candidates.extend(str(v) for v in (getattr(target, "attrib", None) or {}).values())
    want = " ".join(value.split())
    if not want:
        return None
    for real in candidates:
        if real != value and " ".join(real.split()) == want:
            return real
    return None


def _did_you_mean(
    tree: DomTree, target: Any, diagnosis: Mapping[str, Any]
) -> str:
    """翻译/空格场景下给一条**可直接照抄**的候选；不唯一就不给。

    给一条错的 ``did_you_mean`` 比不给更糟：模型会照着它再错一轮。所以候选
    必须唯一命中目标（身份比较）才返回。
    """
    if diagnosis.get("kind") not in ("suspected_translation", "suspected_whitespace"):
        return ""
    attr = diagnosis.get("attribute")
    values = diagnosis.get("target_values") or {}
    if not attr or attr not in values:
        return ""
    value = str(values[attr])
    tag = str(getattr(target, "tag", "") or "")
    for candidate in (
        _attr_selector(tag, attr, value),
        f'[{attr}="{_css_string(value)}"]',
    ):
        hits = _safe_css(tree, candidate)
        if hits and len(hits) == 1 and hits[0] is target:
            return candidate
    return ""


__all__ = [
    "DIAGNOSIS_PRIORITY",
    "DomTree",
    "classify_selector",
    "compute_traps",
    "describe",
    "diagnose_miss",
    "distinguishing_attrs",
    "feedback_for",
    "patterns_of",
]
