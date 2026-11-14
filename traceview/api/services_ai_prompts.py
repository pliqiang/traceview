"""切块 AI 定位生成的**提示词**（``api/services_ai_prompts.py``，M5 / §10）。

为什么提示词单独一个模块
========================

提示词是**契约**的一部分：模型能不能产出唯一命中的 selector，一半取决于
"D 里说了什么"。把它埋在 ``services_ai_suggest`` 的字符串字面量里，改一句话
就没法单独断言（"这条硬约束还在吗"），也没法在测试里对关键词做定点保护。

所以这里只有**文本与纯函数**：没有 IO、没有 lxml、不 import 上游服务。
``services_ai_suggest`` / ``routes_ai`` 从这里取字符串，测试直接对常量断言。

三条来自实测的硬约束（别删）
============================

1. **禁止翻译、逐字符照抄**（T5-3b）：归档 ``4c9bc87e153fee76`` 的非 SVG 元素上
   有 26 个中文属性值，其中前 7 个 ``div`` 同属 ``file-name`` 族，**唯一的区分
   依据就是中文 title**（``信创V8`` / ``开放平台`` / ``License平台`` …）。模型一旦
   翻译成 ``"Xinchuang V8"``，这 7 个元素全部无法区分 —— 而那正是本功能最需要
   AI 解决的场景。另有一个 ``<input placeholder='搜索    (Ctrl+F)'>``，中间是
   **连续 4 个空格**，压缩成 1 个就不匹配。
2. **禁止 ``>>`` 链语法**：``build_view`` 的 ``sel`` 有 65% 带 ``>> nth=``，那是
   我们内部格式。模型照抄回来必然 invalid（``classify_selector`` 一律判 invalid）。
3. **``give_up_keys`` 必须可用**：允许模型诚实说"找不到"，比逼它硬编一条更好 ——
   一条错误的定位会被写进候选列表，人还得逐条复核。

``trap`` 的事前预警也在这里解释（§6A.2.4）：实测 30 条 trap 提示 ≈ 168 tokens，
占 evidence 的 7%，但它把平均轮数从 3–4 压到 1–2，而**轮数直接决定成本**。
"""
from __future__ import annotations

import json
from typing import Any

from traceview.api.services_ai_contract import result_schema as _result_schema

#: 系统提示词（§10.2 的 6 条硬约束 + trap 说明 + 同族提醒 + give_up 用法 + T5-3b）。
#:
#: ★ 措辞是**契约**：测试对 ``>>`` / ``data-v-`` / ``give_up_keys`` / ``唯一`` /
#:   ``翻译`` / ``逐字符`` / ``照抄`` / ``不要强行生成`` 这些词做定点断言。
#:   改写可以，删词不行 —— 每个词背后都有一条实测事故。
SYSTEM_COVERAGE = """\
你是网页元素定位专家。用户会给你一个页面块（region）里的若干元素，
每个元素带一个**必须原样回填的 key**、它的身份 selector、标签、文本、
关键属性，以及（可能有的）陷阱提示和前端的候选写法。

你的任务：为**每个元素**给出一条你认为最稳的定位。

## 硬约束（违反即该条作废）

1. **必须回填 `key`**，原样抄我们给的那个字符串。抄错 = 该条作废，
   因为你抄错之后我无法判断你说的是哪个元素。
2. **只接受两种写法**：
   - 标准 CSS（可用 `:nth-of-type()`、`:nth-child()`、属性选择器）
   - XPath 1.0（可用 `//`、`[n]`、`@attr`、`contains()`、`normalize-space()`、`|`）
3. **禁止 `>>` 链语法**（Playwright 专有），也禁止 `>> nth=N`、
   `text=`、`:has-text()`、`internal:` 这类 Playwright 专有写法。
   它们在本系统的校验器里一律判为语法错误。
4. **下面这些属性不要用作锚点**（构建产物，每次构建都会变）：
   `data-v-*`、`data-s-*`、`data-reactid`、`data-reactroot`、`data-tv-*`、
   `css-*`、`sc-*`、以及任何含长哈希的 class。
5. **优先用这些锚点**：`data-testid` / `data-test` / `data-cy` / `data-auto` /
   唯一的 `id` / `title` / `name` / `role` / `aria-label` / 稳定的 class /
   `placeholder`。
6. **必须唯一命中**。命中多个时要换上更精确的锚点，而不是加 `:nth-of-type`
   碰运气 —— 后者虽然唯一，但页面结构一变就失效。

## ★ 属性值与文本必须**逐字符原样照抄** DOM 里出现的字符

- 中文就写中文。**绝对不要翻译**成英文或其他语言。
  例如 title 是 "信创V8" 就写 title="信创V8"，不要写 "Xinchuang V8"。
- 空格、括号、标点都要原样保留。例如 placeholder 是 "搜索    (Ctrl+F)"
  （中间 4 个空格）就照抄 4 个空格，不要压缩成 1 个。
- 不要"美化"大小写，不要补全缩写，不要去掉空格。

你抄错一个字符，这条定位就会命中 0 个元素。而页面上很多元素
**唯一的区别就在这些字符上** —— 例如同一列表里 7 个 file-name 元素，
它们的 title 分别是"信创V8"、"开放平台"、"License平台"等，
一旦被翻译或改写，这 7 个元素就再也无法区分。

## ★ 关于 `trap` 字段

元素带 `trap` 时表示「朴素写法会命中多个」：

- `trap.naive` 是最朴素的写法，`trap.hits` 是它会命中几个 —— **不要直接用它**。
- `trap.use` 列出了能唯一区分这个元素的锚点（属性名，或可直接照抄的写法），
  **优先用它们**。

## ★ 关于同族元素

如果一个块里有多个高度相似的元素（同 tag、同 class、只是文本或某个属性不同），
**不要给它们同一个 selector** —— 那样每条都会命中多个。
找出它们之间**真正不同**的那个属性值，逐字符照抄。

## ★ 找不到就说找不到

若你找不到能唯一命中的属性，把它放进 `give_up_keys`。
**不要强行生成**一条你自己都不确定的 selector ——
一条错误的定位比"没给出"更有害：它会被当成可用候选展示给人，
而"没给出"至少是诚实的。我们会把它标记为「AI 未给出」。

## 输出格式

只输出一个 JSON 对象，符合给定的 schema：

```json
{
  "results": [
    {"key": "e1", "selector": "div[title=\\"信创V8\\"]", "kind": "css",
     "why": "title 与文本一致，且该 title 在全页唯一"}
  ],
  "give_up_keys": []
}
```

- `key`：原样回填
- `selector`：一条，CSS 或 XPath
- `kind`：`css` 或 `xpath`（服务端仍会独立判定，不信声明）
- `why`：一句话，展示给人看（≤400 字符）
- `give_up_keys`：你确实找不到唯一定位的元素 key 列表

`frontend_candidates` 是前端已经算出来的，**仅供参考**。
你可以不同意，请给出你认为最稳的那条，并在 `why` 里说明理由。

所有定位都必须在当前 DOM 上**唯一命中目标元素**才算通过。
"""

#: 失败反馈模板（重试轮，§10.3）。``{total}`` / ``{passed}`` / ``{failed}`` 由
#: 编排层填；``candidates`` 由工具返回值带出，**不能省** —— 只说「命中 11 个」
#: 模型无从修正（§6A.4 实测）。
RETRY_TEMPLATE = """\
上一轮 {total} 条里有 {passed} 条通过了服务端校验。以下 {failed} 条没有通过，\
请**只重新生成这几条**（只回这几个 key，不要回已通过的）。

每条都附了失败原因和「当时命中了哪些元素」。
`candidates` 里列的是你上次那条 selector **实际命中的元素** ——
目标元素不在里面，或者里面不止一个，就是问题所在。
请用能**唯一指向目标**的方式重写。

{failures}

注意：
- 仍然只接受标准 CSS 与 XPath 1.0，禁止 `>>` 链语法。
- 属性值与文本**逐字符照抄**，不要翻译、不要压缩空格。
- 仍然找不到就放进 `give_up_keys`，**不要强行生成**。
"""

#: ``give_up_keys`` 的独立说明（供调用方在重试轮单独强调）。
GIVE_UP_INSTRUCTION = (
    "如果某个元素你反复尝试都找不到稳定唯一的定位，"
    "把它放进 give_up_keys，不要给一条你自己都不确定的 selector。"
    "我们会把它标记为「AI 未给出」，这比一条错误的定位更有价值。"
)


def result_schema() -> dict:
    """``SuggestResult`` 的 JSON Schema（中性形态）。

    ★ 不在这里做 strict 转换：OpenAI 侧由 ``chat_with_tools`` 自己过
      ``to_strict_schema``（它是唯一知道协议的地方）。在这里转换会让
      Claude 侧也吃一份被改宽的 schema。
    """
    return _result_schema()


def _dump(value: Any) -> str:
    """紧凑 JSON（``ensure_ascii=False`` 保住中文，省 token）。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def failure_lines(feedback: dict | list | None) -> str:
    """把工具返回的失败明细渲染成给人/模型看的条目文本（§10.3 的 ``- e3: ...``）。

    输入是 ``check_selectors`` 的结果形状：``{"results": [...]}``、
    直接一个 ``[...]``，或 ``{key: {...}}``。**任何畸形输入都返回空串**，
    不抛 —— 它只影响提示词的可读性，不该让整批失败。
    """
    rows = _feedback_rows(feedback)
    lines: list[str] = []
    for row in rows:
        lines.append(_one_failure(row))
    return "\n".join(line for line in lines if line)


def _feedback_rows(feedback: dict | list | None) -> list[dict]:
    """从各种可能的反馈形状里取出逐条结果列表。"""
    if isinstance(feedback, list):
        return [r for r in feedback if isinstance(r, dict)]
    if not isinstance(feedback, dict):
        return []
    inner = feedback.get("results")
    if isinstance(inner, list):
        return [r for r in inner if isinstance(r, dict)]
    return [r for r in feedback.values() if isinstance(r, dict)]


#: 各 status 给模型的**可操作**说明（§6A.4 的四类反馈）。
_STATUS_TEXT = {
    "multi": "命中 {hits} 个元素，必须唯一命中",
    "miss": "在当前 DOM 上命中 0 个，请换一个锚点",
    "wrong_target": "命中了错误的元素（命中的不是你这条 key 对应的目标）",
    "invalid_syntax": "语法错误，不接受 Playwright 专有写法（`>>` / `text=` 等）",
}


def _one_failure(row: dict) -> str:
    """一条失败明细 → 多行文本。带 candidates / 两侧对照 / 违反的规则。"""
    key = str(row.get("key") or "")
    if not key:
        return ""
    status = str(row.get("status") or "")
    template = _STATUS_TEXT.get(status, "未通过校验")
    try:
        head = f"- {key}: " + template.format(hits=row.get("hits"))
    except (KeyError, IndexError, ValueError):
        head = f"- {key}: {template}"
    parts = [head]

    if row.get("rule"):
        parts.append(f"  违反的规则: {row['rule']}")
    candidates = row.get("candidates")
    if isinstance(candidates, list) and candidates:
        parts.append(f"  candidates: {_dump(candidates)}")
    target = row.get("target_is")
    if isinstance(target, list) and target:
        parts.append(f"  目标应该是: {_dump(target)}")
    you = row.get("you_matched")
    if isinstance(you, list) and you:
        parts.append(f"  你命中的: {_dump(you)}")
    hint = row.get("hint")
    if hint:
        parts.append(f"  提示: {hint}")
    return "\n".join(parts)


def build_user_prompt(
    elements: list[dict],
    *,
    turn: int = 0,
    feedback: dict | list | None = None,
    block: dict | None = None,
) -> str:
    """组装这一轮的 user 内容（T5-4 / §10.0）。

    - ``turn == 0``：完整 evidence（块信息 + **全部**元素的 attributes/trap/候选）
    - ``turn > 0``：**只含失败条目** + 上一轮工具反馈（``candidates`` 在其中）

    ★ 第 1 轮之后**不再重发全量 evidence**：重发 30 条 × 3 轮 = 3 倍输入 token，
      而模型只需要看失败的那几条（§10.0 明写）。

    ★ 元素字段原样透传（``identity_sel`` / ``tag`` / ``text`` / ``attrs`` /
      ``path`` / ``trap`` / ``frontend_candidates``）：这里是**展示层**，
      不做投影、不做裁剪 —— 投影是 ``build_view`` 的职责（M5 不重写它）。
    """
    if turn > 0:
        return _retry_prompt(elements, feedback)
    return _first_prompt(elements, block or {})


def _first_prompt(elements: list[dict], block: dict) -> str:
    """第 1 轮：块信息 + 全部元素。"""
    head = ["请为下面这些元素各生成一条定位。", ""]
    if block:
        head.append(f"块信息：{_dump(block)}")
        head.append("")
    head.append(f"元素清单（共 {len(elements)} 个，每个都必须回填 key）：")
    head.append(_dump(elements))
    head.append("")
    head.append(
        "请按 schema 返回 results（每个元素一条），找不到唯一定位的放进 give_up_keys。"
    )
    return "\n".join(head)


def _retry_prompt(elements: list[dict], feedback: dict | list | None) -> str:
    """重试轮：只含失败条目 + 上一轮反馈。"""
    rows = _feedback_rows(feedback)
    passed = len({r.get("key") for r in rows if r.get("status") == "hit"})
    total = len(rows) if rows else len(elements)
    failed = len(elements)
    # 失败明细优先用「只针对当前这批元素」的那部分：反馈里可能混着已通过的条目，
    # 而这一轮只让模型改 pending 里的。两者交集为空时退回全部明细（不编造）。
    pending = {str(el.get("key") or "") for el in elements}
    scoped = [r for r in rows if str(r.get("key") or "") in pending] or rows
    failures = failure_lines(scoped) or "（上一轮没有可用的失败明细，请重新审视这些元素）"
    return RETRY_TEMPLATE.format(
        total=total,
        passed=passed,
        failed=failed,
        failures=failures,
    ) + "\n\n这几条元素的原始信息：\n" + _dump(elements)


__all__ = [
    "GIVE_UP_INSTRUCTION",
    "RETRY_TEMPLATE",
    "SYSTEM_COVERAGE",
    "build_user_prompt",
    "failure_lines",
    "result_schema",
]
