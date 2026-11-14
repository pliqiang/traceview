"""唯一的工具：``check_selectors``（``api/services_ai_tools.py``，M5 / T5-7）。

为什么只给一个工具（D4 / proposal §8 第 6 条）
============================================

工具越多，模型越容易乱调、越难预测轮数，而**轮数直接决定成本**（每轮一次模型
调用，10–120 s）。这个功能只需要「在真实 DOM 上验一下我这批 selector」这一件事，
所以只暴露它。校验语义全部复用 M1：

- 分类求值 → :func:`traceview.view.dom_lxml.classify_selector`
- 失败反馈（candidates / 两侧对照 / 违反的规则）→ :func:`feedback_for`

★ 本模块**不重写** selector 求值、不重写反馈组装。它只负责"把模型给的
``{"checks": [...]}`` 映射到 M1 的调用，并把结果整理成工具返回值形状"。

★ ``run_tool`` 必须是**纯函数**（M4 契约）：不就地修改 ``args``。
本实现在开头就把 ``checks`` 拷成自己的 list，不改动入参 —— 虽然 M4 已用
``deepcopy`` 隔离，但"不依赖别人替我隔离"才是纯函数。

两种入口
========

- :func:`make_check_selectors` → ``(args: dict) -> dict``：喂给
  ``chat_with_tools(run_tool=...)``（provider 签名是 ``run_tool(name, args)``，
  调用方用 ``lambda name, args: tool(args)`` 适配，或直接用 :func:`make_run_tool`）。
- :func:`check_selectors` → ``(checks, tree, targets) -> dict``：给服务端自己调
  （``run_tool_loop`` 每轮结束后的**服务端判停**就用它）。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from traceview.api.services_ai_provider import ToolSpec
from traceview.view.dom_lxml import DomTree, classify_selector, feedback_for
from traceview.view.selector_blacklist import selector_uses_blacklist

#: 工具名。与 ``§6A.3.2`` 一致，也是模型在 ``tool_use`` 里会回的名字。
CHECK_SELECTORS_NAME = "check_selectors"

#: 工具声明（中性形态；两协议各自包装）。
#:
#: ★ ``parameters`` 按 §6A.3.2 原样：``{checks: [{key, selector}]}``，
#:   两级 ``additionalProperties: false``。``to_strict_schema`` 会再补
#:   ``required`` 覆盖全属性，这里保持"最窄的正确形状"。
CHECK_SELECTORS = ToolSpec(
    name=CHECK_SELECTORS_NAME,
    description=(
        "在页面 DOM 上校验你给出的定位。返回每条的命中数、是否命中目标元素、"
        "以及失败时的可区分特征（命中的元素长什么样、目标元素长什么样、"
        "违反了哪条语法规则）。全部同时返回，不需要逐条调用。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "selector": {"type": "string"},
                    },
                    "required": ["key", "selector"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["checks"],
        "additionalProperties": False,
    },
)

#: 六态里**算通过**的那一个（v3 §5.3）。其余进下一轮或进 rejected。
STATUS_HIT = "hit"


def check_selectors(
    checks: Any,
    tree: DomTree,
    targets: dict[str, Any],
    *,
    extras: dict[str, dict] | None = None,
) -> dict:
    """校验一批 selector，返回 ``{"results": [...], "passed": N}``。

    ``targets`` 是 ``{key: lxml 元素}``（由 evidence 层解析并登记）。
    ``extras`` 可选：``{key: {"trap": ...}}`` 之类需要回灌给模型的**事前信息**
    （当前实现不主动回灌 trap —— 它已在 evidence 里给过，再塞一遍是重复烧 token）。

    逐条判定顺序（**不能乱**，v3 §6.5）：

    1. 形状：``key`` / ``selector`` 缺失 → ``invalid_syntax``（模型自己写错了）
    2. ``classify_selector`` → ``invalid`` → ``invalid_syntax``
    3. 黑名单（``selector_uses_blacklist``）→ 判废（``invalid_syntax``）
    4. 0 命中 → ``miss``
    5. > 1 命中 → ``multi``
    6. 1 命中且 ``hits[0] is target`` → ``hit``
    7. 1 命中但不是目标 → ``wrong_target``

    ★ 第 3 步在「求值之后、判定之前」：``div[data-v-2e98c9ce]`` 实测命中 110 个，
      求值它本身是浪费，但**先求值再判黑名单**能给出更准确的 status（多命中
      时报 multi 而不是语法错）。这里选"先求值、后判黑名单"，把黑名单结论
      放进 ``rule`` 字段 —— 模型看到「用了构建哈希属性」比看到「命中 110 个」
      更容易一次改对。
    """
    rows: list[dict] = []
    checks_list = _checks_list(checks)
    for raw in checks_list:
        rows.append(_one_check(raw, tree, targets))
    return {
        "results": rows,
        "passed": sum(1 for row in rows if row.get("status") == STATUS_HIT),
    }


def _one_check(raw: Any, tree: DomTree, targets: dict[str, Any]) -> dict:
    """一条检查 → 一条结论。**任何畸形输入都不抛**（工具失败会毁整批）。

    ★ 返回值统一带 ``hits`` / ``same_target`` 两个字段（M1 的 ``feedback_for``
      对 ``miss`` 不给 ``hits``、对 ``hit`` 不给 ``same_target``）。工具的
      description 承诺"返回每条的命中数"，而下游（``_verdict_of_row``）也按
      固定字段读 —— 让它缺字段就是把"字段可能不存在"这个知识散给每个调用方。
      这里补齐，**不改 M1**（那是既有契约，改它会牵动别的调用方）。
    """
    if not isinstance(raw, dict):
        return {"key": "", "status": "invalid_syntax", "rule": "check 不是对象",
                "hits": 0, "same_target": False}
    key = str(raw.get("key") or "")
    selector = str(raw.get("selector") or "")
    target = targets.get(key)

    if not key:
        return {"key": key, "status": "invalid_syntax", "rule": "缺少 key",
                "hits": 0, "same_target": False}
    if not selector:
        return {"key": key, "status": "invalid_syntax", "rule": "缺少 selector",
                "hits": 0, "same_target": False}
    if target is None:
        # 模型给了一个不在本批里的 key：不是 selector 的问题，但也不能判 hit。
        # 用 unknown_key 而不是 miss —— "你没给我这个元素的基准"与
        # "这个 selector 找不到" 是两件不同的事，模型要做的动作也不同。
        return {"key": key, "status": "unknown_key", "hits": 0, "same_target": False}

    kind, hits = classify_selector(tree, selector)
    if kind == "invalid" or hits is None:
        return _with_counts(
            feedback_for(key, "invalid", None, target, selector=selector), 0, False
        )

    blacklisted = selector_uses_blacklist(selector)

    if not hits:
        feedback = feedback_for(
            key, "miss", None, target, selector=selector, tree=tree
        )
        if blacklisted:
            feedback["rule"] = _BLACKLIST_RULE
        return _with_counts(feedback, 0, False)
    if len(hits) > 1:
        feedback = feedback_for(key, "multi", hits, target, selector=selector)
        if blacklisted:
            feedback["rule"] = _BLACKLIST_RULE
        return _with_counts(feedback, len(hits), False)
    if hits[0] is target:
        if blacklisted:
            # 黑名单属性命中了唯一目标，但那是构建产物：**判废**。
            # 详见 selector_blacklist 模块头「两种用途，不能混」。
            return {
                "key": key,
                "status": "invalid_syntax",
                "rule": _BLACKLIST_RULE,
                "hits": 1,
                "same_target": True,
            }
        return {"key": key, "status": STATUS_HIT, "hits": 1, "same_target": True}
    feedback = feedback_for(key, "wrong_target", hits, target, selector=selector)
    if blacklisted:
        feedback["rule"] = _BLACKLIST_RULE
    return _with_counts(feedback, len(hits), False)


def _with_counts(row: dict, hits: int, same_target: bool) -> dict:
    """给 M1 的反馈行补上 ``hits`` / ``same_target``（缺就补，有就不动）。"""
    row.setdefault("hits", hits)
    row.setdefault("same_target", same_target)
    return row


_BLACKLIST_RULE = (
    "用了构建哈希属性/类名（data-v-* / data-s-* / data-reactid / data-tv-* / "
    "css-* / sc-* / 含长哈希的 class），它们每次构建都会变，不能作锚点"
)


def _checks_list(checks: Any) -> list[Any]:
    """从各种可能的入参里取 checks 数组（**不改动入参**）。

    - ``{"checks": [...]}``：标准形态
    - ``[...]``：模型有时直接给数组（宽松接受，但内部的 ``raw`` 仍逐条判）
    - 其余 → 空列表（返回 ``passed=0``，模型看到"一条都没过"会自己改）
    """
    if isinstance(checks, dict):
        inner = checks.get("checks")
        return list(inner) if isinstance(inner, list) else []
    if isinstance(checks, list):
        return list(checks)
    return []


def make_check_selectors(
    tree: DomTree, targets: dict[str, Any]
) -> Callable[[dict], dict]:
    """绑定一棵树与一份 targets，返回 ``(args: dict) -> dict``（T5-7 的对外形状）。

    ★ 每次调用都新建闭包而不是缓存：``targets`` 可能在两次调用之间增长
      （evidence 层解析新元素），共享一份 dict 就自动跟着更新。
    """

    def _tool(args: dict) -> dict:
        return check_selectors(args, tree, targets)

    return _tool


def make_run_tool(
    tree: DomTree, targets: dict[str, Any]
) -> Callable[[str, dict], dict]:
    """适配 provider 的 ``run_tool(name, args)`` 签名（M4 契约）。

    ★ 未知工具名回 ``{"error": ...}`` 而不是抛：provider 会把它当作一次
      "工具调用失败"回灌给模型（``_safe_run_tool`` 里 ``is_error=True``），
      模型据此改叫正确的工具。抛异常则是整批 30 个元素全丢。
    """
    tool = make_check_selectors(tree, targets)

    def _run(name: str, args: dict) -> dict:
        if name != CHECK_SELECTORS_NAME:
            return {"error": f"没有名为 {name!r} 的工具；可用工具只有 {CHECK_SELECTORS_NAME}"}
        return tool(args)

    return _run


__all__ = [
    "CHECK_SELECTORS",
    "CHECK_SELECTORS_NAME",
    "STATUS_HIT",
    "check_selectors",
    "make_check_selectors",
    "make_run_tool",
]
