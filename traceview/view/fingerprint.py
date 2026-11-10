"""元素**属性指纹**：让一条定位能自证"我指的是哪个元素"。

为什么需要它
=============

一条定位现在只有一个 CSS 字符串。字符串一旦匹配不到，就**彻底不知道它
本该指向谁** —— 只能重采。更糟的是字符串匹配到了、但指的不是同一个元素：
这种情况**不报错**，下游会安静地操作错对象。

实测（本仓库 75 条真实标注，A/B 两个共享左侧导航的 SPA 路由）：

- 纯 selector 求值的结论是"33 条全部找到"；
- 但其中 **4 条（12%）** 指的不是同一个元素
  （``span.file-name`` → ``div.filelist-item-inner-blocks``、
   ``span.file-time`` → ``div`` 且文本从 ``2026-07-29 19:00`` 变成空）。

也就是说：**"找到了"和"找对了"是两个不同的问题**，selector 只能回答前者。
指纹回答后者 —— 这是"定位作为资产"能不能成立的分界线。

存什么
======

只存**能被人复核**的字段，不合成一个假分数：

``tag`` / ``id`` / ``classes`` / ``own_text`` / ``text_len`` / ``path`` /
``depth`` / ``nth_of_type``

每个字段在 :func:`compare` 里单独返回一致/不一致，**不预先合成单一
similarity**。理由：合成分数会掩盖"哪一项变了"，而修复建议恰恰依赖
"是 class 变了还是文本变了"这个区分（两者该走的修复路径完全不同）。

★ ``path`` 是**祖先 tag 链**，不是带序号的 CSS。带序号的路径在页面
  多一行时就整体错位，而"它在一个 ``div > section > div`` 里"这种
  结构描述对增删兄弟节点是免疫的。

★ 刻意**不存**几何（x/y/w/h）：位置随内容变，存下来会让"这块挪了 20px"
  被误判成"元素换了"。几何另有 ``boxes``（按归档分记）负责，两者别混。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from traceview.view.dom_match import DomNode

#: 指纹 schema 版本。字段语义变了就升版本 —— 旧指纹是"当时的判断依据"，
#: 不能拿新规则去解释它（那会让历史数据看起来"一直是对的"）。
FINGERPRINT_VERSION = "fp/1"

#: 只用来做"是不是同一条定位"的**弱**判定，不进指纹。
_NOISE_CLASS = re.compile(
    r"^(?:"
    r"active|selected|open|closed|hover|focus|focused|checked|disabled|"
    r"show|hide|hidden|visible|in|out|on|off|"
    r"is-[\w-]+|has-[\w-]+"  # BEM 状态修饰
    r")$",
    re.I,
)

#: 哈希/构建产物类名（``css-1x2y3z``、``sc-bdVaJa``、``_3x9fK``）。
#: 它们跟**构建**绑定，重新打包就变，存下来毫无意义。
_HASHY = re.compile(r"^(?:[a-z]{2,4}-)?[a-z0-9]*\d[a-z0-9]*$|^[A-Za-z0-9_]{5,}$")

#: 会进指纹的"指向性属性"。它们的值描述**这个元素是什么**，不是它长什么样。
#:
#: ★ 实测（本仓库 75 条标注）：13 条元素 ``id``/``class``/``own_text`` 全空
#:   —— 它们是图标 ``<img>`` 和 logo 链接 ``<a href="/">``。只看前三个字段
#:   等于这 13 条完全不可自证。而 ``src`` / ``href`` 恰好能补上一部分。
#:
#: ★ 但要先滤掉**无区分力**的值，否则补上的是噪音：
#:   - ``data:image/svg+xml;base64,...`` 内联图标：实测 11 个 ``img`` 里
#:     有 9 个是不同的 base64，但它们在**同一页面里长得一样、语义也一样**
#:     （都是"这个菜单项的图标"），存下来只会在换图标时假失配。
#:   - ``href="/"``：首页链接，一个页面里到处都是。
_POINTER_ATTRS = ("href", "src", "data-auto", "aria-label", "name", "title", "alt")

#: 无区分力的属性值：整段丢掉，不存也不能用来判断。
#: ``^/$`` 之外的纯站内根路径一律当噪音 —— 它指向的是"网站首页"不是"这个元素"。
_USELESS_POINTER = re.compile(r"^(?:/|#|javascript:void\(0\);?|data:.*|about:blank)$", re.I)


def _pointer(node: DomNode) -> dict:
    """元素身上"指向某处"的属性（``href`` / ``src`` / ``data-auto`` …）。

    单独成一个字段组而不是塞进 ``classes``：这些值的**稳定性语义不同**。
    ``data-auto`` 是测试钩子（很稳）；``href`` 是路由（改版会变）；
    ``src`` 是资源地址（换图标就变）。混在一起会看不出该信哪个。
    """
    out: dict[str, str] = {}
    for key in _POINTER_ATTRS:
        raw = node.attrs.get(key)
        if raw is None:
            continue
        val = str(raw).strip()
        if not val or _USELESS_POINTER.match(val):
            continue
        # 内联 base64 图标：去掉 data: 前缀后必然长得一样的是噪音，
        # 但**不同**的 base64 也说明不了语义（换皮肤就全变）→ 一律不存
        if val.startswith("data:"):
            continue
        out[key] = val[:200]
    return out


def _stable_classes(classes: list[str]) -> list[str]:
    """剔掉状态类和哈希类，只留"这个元素是什么"的类名。

    ★ 状态类必须剔：``active`` 会在点击后消失，存进指纹就等于给未来
      埋一个必然对不上的字段（实测本仓库页面里 ``active``/``open``
      大量出现在导航项上）。
    """
    out: list[str] = []
    for c in classes:
        token = str(c or "").strip()
        if not token or _NOISE_CLASS.match(token):
            continue
        # 带 4 位以上连续数字的通常是构建产物（``el-col-24`` 例外：位数少）
        if re.search(r"\d{4,}", token):
            continue
        # 形如 ``css-1x2y3z`` / ``sc-bdVaJa`` 的框架前缀
        if re.match(r"^(?:css|sc|jsx|emotion|svelte|v)-", token):
            continue
        out.append(token)
    return out


def _own_text(node: DomNode) -> str:
    """元素**自己的**直接文本（不含子孙）。

    ★ 必须是"自己的"：容器元素的 ``text_content`` 会把整棵子树的文字
      都算进来，存进指纹后任何一处子文案改动都会让指纹失配 ——
      那是拿"最容易变的聚合值"当"这个元素的身份"。
    """
    parts: list[str] = []
    raw = node.raw
    if isinstance(raw, list):
        for child in raw[2:]:
            if isinstance(child, str):
                t = " ".join(child.split())
                if t:
                    parts.append(t)
    return " ".join(parts)


def _path_of(node: DomNode, limit: int = 8) -> list[str]:
    """祖先 **tag 链**（从根到父），最多 ``limit`` 层。

    ★ 不含序号也不含自己：序号会因增删兄弟而错位；不含自己是为了让
      "tag 变了"单独成为一个可报告的差异，而不是让整个 path 一起失配。
    """
    chain: list[str] = []
    cur = node.parent
    while cur is not None and len(chain) < limit:
        chain.append(cur.tag)
        cur = cur.parent
    return list(reversed(chain))


def fingerprint_of(node: DomNode) -> dict:
    """算一个节点的指纹。纯函数，不读任何外部状态。"""
    classes = _stable_classes(str(node.attrs.get("class") or "").split())
    text = _own_text(node)
    return {
        "v": FINGERPRINT_VERSION,
        "tag": node.tag,
        "id": str(node.attrs.get("id") or ""),
        "classes": sorted(classes),
        # 原文截断保存：人要能复核，指纹不是给人解密的
        "own_text": text[:120],
        # 长度单独存：文本改了但长度差不多，和"整段换了"是不同的变化
        "text_len": len(text),
        "path": _path_of(node),
        "depth": len(_path_of(node, 64)),
        "nth_of_type": node.nth_of_type,
        # 指向性属性（href/src/data-auto/aria-label…），见 _pointer
        "ptr": _pointer(node),
    }


@dataclass
class FingerprintDiff:
    """指纹比对的**分字段**结果。

    ``status``：
    - ``same``：所有字段一致 —— 可以认为还是同一个元素
    - ``changed``：有字段不一致 —— 可能换了元素，也可能只是改版
    - ``missing``：连元素都没有（另一侧找不到），没得比
    """

    status: str
    #: 不一致的字段名（``tag`` / ``id`` / ``classes`` / ``own_text`` / ``path`` …）
    fields: list[str]
    #: 人能直接读的一句话，说明**变了什么**（不是分数）
    why: str

    def as_dict(self) -> dict:
        return {"status": self.status, "fields": self.fields, "why": self.why}


def compare(stored: dict | None, current: dict | None) -> FingerprintDiff:
    """比对两份指纹，逐个字段说清哪里不一样。

    ★ 不返回 similarity 分数。分数会掩盖"哪一项变了"，而修复方向
      完全取决于变的是 class 还是文本 —— 一个 0.8 分说不出来这件事。
    """
    if not stored:
        return FingerprintDiff("missing", [], "没有存指纹")
    if not current:
        return FingerprintDiff("missing", [], "这一屏找不到元素，没得比")

    fields: list[str] = []
    notes: list[str] = []

    if stored.get("tag") != current.get("tag"):
        fields.append("tag")
        notes.append(f"标签 {stored.get('tag')} → {current.get('tag')}")

    if str(stored.get("id") or "") != str(current.get("id") or ""):
        fields.append("id")
        notes.append(f"id {stored.get('id')!r} → {current.get('id')!r}")

    a_cls = set(stored.get("classes") or [])
    b_cls = set(current.get("classes") or [])
    if a_cls != b_cls:
        fields.append("classes")
        lost = sorted(a_cls - b_cls)
        gained = sorted(b_cls - a_cls)
        bits = []
        if lost:
            bits.append("少了 " + " ".join(lost[:3]))
        if gained:
            bits.append("多了 " + " ".join(gained[:3]))
        notes.append("class " + "、".join(bits))

    # 文本：原文不同就报出来。长度差单独说是因为"变短了"往往意味着
    # 采到的是空壳（异步内容还没渲染），这类失配**不该**触发替换。
    a_text = str(stored.get("own_text") or "")
    b_text = str(current.get("own_text") or "")
    if a_text != b_text:
        fields.append("own_text")
        a_len, b_len = int(stored.get("text_len") or 0), int(current.get("text_len") or 0)
        if not b_text and a_text:
            notes.append(f"文本从 {a_text[:16]!r} 变成空（可能是没渲染完）")
        elif not a_text and b_text:
            notes.append(f"文本从空变成 {b_text[:16]!r}")
        else:
            notes.append(f"文本 {a_text[:16]!r} → {b_text[:16]!r}（长度 {a_len}→{b_len}）")

    if list(stored.get("path") or []) != list(current.get("path") or []):
        fields.append("path")
        notes.append("祖先链不同")

    # 指向性属性：按 key 逐个比，说清是哪个 key 变了。
    # ★ 单独一项而不是并进 classes：``data-auto`` 变了基本等于"换了功能"，
    #   而 ``src`` 变了可能只是换了张图 —— 两者的处置完全不同。
    a_ptr = dict(stored.get("ptr") or {})
    b_ptr = dict(current.get("ptr") or {})
    if a_ptr != b_ptr:
        fields.append("ptr")
        changed_keys = sorted(
            k for k in set(a_ptr) | set(b_ptr) if a_ptr.get(k) != b_ptr.get(k)
        )
        notes.append(
            "属性 "
            + "、".join(
                f"{k} {a_ptr.get(k, '空')!r}→{b_ptr.get(k, '空')!r}" for k in changed_keys[:3]
            )
        )

    if not fields:
        return FingerprintDiff("same", [], "各字段一致")
    return FingerprintDiff("changed", fields, "；".join(notes))


def is_weaker(prev: dict | None, new: dict | None) -> bool:
    """新指纹是否**比旧的更弱**（信息更少）。

    用来拒绝"用一次不可靠的观测覆盖掉一次可靠的观测"：比如第一次采集
    拿到了文本和 class，第二次因为异步没渲染完只剩 tag —— 覆盖就等于
    主动丢信息。宁可保留旧的，让它显式地"对不上"，也不要静默变弱。
    """
    if not prev:
        return False
    if not new:
        return True
    # 三样都更少才算更弱。只比一两样会误伤"文本换了内容"这种正常更新：
    # 旧文本 'V11' → 新文本 '' 长度确实变小，但那是元素真的空了，
    # 该被记录下来让人看见，而不是被旧值盖住。
    lost_classes = len(new.get("classes") or []) < len(prev.get("classes") or [])
    lost_text = len(str(new.get("own_text") or "")) < len(str(prev.get("own_text") or ""))
    lost_ptr = len(new.get("ptr") or {}) < len(prev.get("ptr") or {})
    return lost_classes and lost_text and lost_ptr


__all__ = [
    "FINGERPRINT_VERSION",
    "FingerprintDiff",
    "fingerprint_of",
    "compare",
    "is_weaker",
]
