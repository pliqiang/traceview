"""构建哈希属性/类名黑名单：这些锚点**看着唯一，其实是构建产物**。

为什么需要它
============

AI 生成 CSS/XPath 时会优先抓"看起来像身份"的属性名。Vue 的 scoped CSS 会给
**每个**元素挂一个 ``data-v-<hash>``，emotion / styled-components 会把类名写成
``css-1a2b3c`` / ``sc-bdVaJa``。它们满足"有名字、有值、不是 class 通配"，但值
随**构建**变化 —— 拿它做锚点，重新打包一次就全废。

实测口径（设计文档 ``docs/ai-locator-v3-plan.md`` §8.1，本仓库归档
``4c9bc87e153fee76``）：``data-v-*`` 有 37 种、覆盖 462/2529 = **18%** 元素；
``div[data-v-2e98c9ce]`` 这一条命中 **110** 个 ``div``。AI 只要挑中它，产出
就是一条"必然 multi"的废定位 —— 服务端要么判 multi 重试、要么白烧一轮模型。

★ 本文件只负责"**是不是**黑名单"。两种用途**不能混**（设计文档 §8.2）：

- AI 输出里用了 → 判废（:func:`selector_uses_blacklist`）；
- 我们自己的 ``sel``（``project._build_sel``）里有 → **不剥**，剥了会改身份、
  影响既有数据。

★ 复核记录：上表两个数字在本仓库归档上复算过 —— ``462/2531 = 18.3%`` 元素带
``data-v-*``，``div[data-v-2e98c9ce]`` 命中 110 个。按页面原始 token 数会数出
296 个不同哈希值，与文档的"37 种"口径不同（文档统计的是元素维度的"种"），
但**结论不变**：模式化黑名单才是正确做法，不要按具体哈希值枚举。

默认规则来自设计文档 §8.1，另可由 :func:`load_patterns` 追加（§8.3）。
"""
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 只为标注：settings 不 import view，不存在循环
    from traceview.settings import Settings

log = logging.getLogger(__name__)

#: 构建哈希**属性名**模式（``data-v-*`` 等）。语义是"整串匹配"，
#: 所以每条都写到 ``$``；需要前缀语义的地方用 ``.*$``。
#:
#: ★ ``^__playwright`` / ``^data-tv-`` 在文档里是前缀写法，但本模块用
#:   ``re.fullmatch``（见 T2-2：必须是整串，不能 ``search``）—— 直接用
#:   ``^__playwright`` 会永远匹配不上 ``__playwright_target__``，故补 ``.*$``。
DEFAULT_ATTR_PATTERNS: list[str] = [
    r"^data-v-[0-9a-f]{6,}$",  # Vue scoped CSS（实测 37 种 / 18% 元素）
    r"^data-s-[0-9a-f]{6,}$",  # Svelte scoped CSS
    r"^data-reactid$",  # 老版 React 内部 id，逐渲染递增
    r"^data-reactroot$",  # React 根标记，每页都有、毫无区分力
    r"^__playwright.*$",  # Playwright 内部标记
    r"^data-tv-.*$",  # 本项目注入的描框/探针标记（§8.2：不是页面的东西）
]

#: 构建哈希**类名**模式。``css-*`` / ``sc-*`` 是框架前缀，第三条是"任意位置
#: 出现 8 位以上十六进制"。与前端 ``locator.ts`` 的 ``DYNAMIC_CLASS_PATTERNS``
#: 同源（那边更严，还额外挡 ``\d{4,}`` 与状态词）。
DEFAULT_CLASS_PATTERNS: list[str] = [
    r"^css-[a-z0-9]{6,}$",  # emotion：css-1a2b3c
    r"^sc-[A-Za-z0-9]{6,}$",  # styled-components：sc-bdVaJa
    r"^.*[0-9a-f]{8,}.*$",  # 含长哈希：deadbeef、_3x9fK2f1
]

#: 预编译：``is_blacklisted_*`` 会被每个候选调一次（一次批处理几百条），
#: 每次现编译正则是纯浪费。与 ``DEFAULT_*_PATTERNS`` 一一对应、同序。
_ATTR_RES: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in DEFAULT_ATTR_PATTERNS)
_CLASS_RES: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in DEFAULT_CLASS_PATTERNS)

#: selector 里的 ``[attr...]``（CSS 与 XPath 都长这样）。取最内层括号内容。
_BRACKET = re.compile(r"\[([^\[\]]*)\]")

#: ``[`` 里的属性名：``data-v-x``、``@data-v-x``（XPath）。
_ATTR_NAME = re.compile(r"^@?([A-Za-z_][\w:.-]*)", re.ASCII)

#: CSS 类名 token：``.css-1a2b3c``、``div.file-name``、``.sc-bdVaJa``。
#: 用 ``re.ASCII`` 对齐前端正则里 ``\w`` = ``[A-Za-z0-9_]`` 的语义。
_CLASS_TOKEN = re.compile(r"\.(-?[A-Za-z_][\w-]*)", re.ASCII)


def is_blacklisted_attr(name: str) -> bool:
    """这个**属性名**是不是构建产物（``data-v-2e98c9ce`` → ``True``）。

    ★ 空串返回 ``False``：调用方常在"属性存在性"判断里顺手调用它，
      把"没有名字"当成"命中黑名单"会让所有缺属性的元素被误判。

    ★ 收的是**裸属性名**，不带 ``[]`` / ``@``；selector 解析请走
      :func:`selector_uses_blacklist`。
    """
    if not name:
        return False
    return any(re_ is not None and re_.fullmatch(name) for re_ in _ATTR_RES)


def is_blacklisted_class(name: str) -> bool:
    """这个 **class token** 是不是构建产物（``css-1a2b3c`` → ``True``）。

    ★ 空串返回 ``False``，理由同 :func:`is_blacklisted_attr`。
    ★ 收裸 token，不带前导 ``.``。
    """
    if not name:
        return False
    return any(re_ is not None and re_.fullmatch(name) for re_ in _CLASS_RES)


def selector_uses_blacklist(selector: str) -> bool:
    """AI 输出的 selector 里是否用了黑名单 attr/class。用了 → 判废。

    两种形态都要认（AI 两种都会给）：

    - CSS：``div[data-v-abc123]``、``.css-1a2b3c``、``[class~="css-1a2b3c"]``
    - XPath：``//div[@data-v-abc123]``

    ★ 判"用了"而不是"这条 selector 好不好"：这里不做语法校验、不求值，
      只看锚点来源。命中即由上层判 ``invalid_syntax`` / ``multi``（§8.2）。
    """
    if not selector:
        return False

    for inner in _BRACKET.findall(selector):
        m = _ATTR_NAME.match(inner.strip())
        name = m.group(1) if m else ""
        if name and is_blacklisted_attr(name):
            return True
        # [class~="css-1a2b3c"]：属性名是 class，哈希在**值**里
        if name.lower() == "class":
            value = _attr_value(inner)
            if value:
                for token in re.split(r"\s+", value):
                    if token and is_blacklisted_class(token):
                        return True

    # 类名 token：先把 [...] 抹掉，避免把 [href="a.b"] 里的点当成类名
    for token in _CLASS_TOKEN.findall(_BRACKET.sub(" ", selector)):
        if is_blacklisted_class(token):
            return True
    return False


def _attr_value(inner: str) -> str:
    """``[`` 内容里 ``=`` 右边的值（去掉引号）。没有 ``=`` 或没值 → 空串。"""
    eq = inner.find("=")
    if eq < 0:
        return ""
    return inner[eq + 1 :].strip().strip("\"'").strip()


def _parse_json_array(raw: str, field: str) -> list[str]:
    """把配置里的 JSON 数组解成 ``list[str]``。

    ★ **不抛异常**：配置写错是把服务搞挂的最廉价方式，而黑名单只是"更保守
      一点的过滤"——解析失败时退回默认值，功能照常。故障只记 warning。
    """
    text = (raw or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        log.warning("ai selector 黑名单配置 %s 不是合法 JSON，已忽略：%s", field, exc)
        return []
    if not isinstance(data, list):
        log.warning("ai selector 黑名单配置 %s 不是 JSON 数组，已忽略", field)
        return []
    out: list[str] = []
    for item in data:
        if not isinstance(item, str):
            log.warning("ai selector 黑名单配置 %s 含非字符串项，已跳过：%r", field, item)
            continue
        pat = item.strip()
        try:
            re.compile(pat)
        except re.error as exc:
            log.warning("ai selector 黑名单配置 %s 里的正则非法，已跳过 %r：%s", field, pat, exc)
            continue
        out.append(pat)
    return out


def load_patterns(settings: Settings) -> tuple[list[str], list[str]]:
    """默认模式 + 配置**追加**（§8.3），返回 ``(attr_patterns, class_patterns)``。

    ★ 是追加不是替换：替换等于让一次配置失误（写成 ``[]``）把黑名单整个关掉，
      而"黑名单失效"是**静默**的——AI 会开开心心地产出 ``data-v-*`` 定位。

    ★ 只读 ``settings``，**不读外部文件**：文件丢了行为就变了，而配置项丢了
      只是回到默认。
    """
    attr = list(DEFAULT_ATTR_PATTERNS)
    cls = list(DEFAULT_CLASS_PATTERNS)
    attr += _parse_json_array(getattr(settings, "ai_selector_attr_blacklist", "") or "",
                              "ai_selector_attr_blacklist")
    cls += _parse_json_array(getattr(settings, "ai_selector_class_blacklist", "") or "",
                             "ai_selector_class_blacklist")
    return attr, cls


__all__ = [
    "DEFAULT_ATTR_PATTERNS",
    "DEFAULT_CLASS_PATTERNS",
    "is_blacklisted_attr",
    "is_blacklisted_class",
    "load_patterns",
    "selector_uses_blacklist",
]
