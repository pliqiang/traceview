"""切块层（层级①）的**编排层**（``api/services_ai_suggest.py``，M5 / T5-8..T5-11）。

一条请求从头到尾都在这里串起来::

    归档 → 快照 ref → 建树（一次）→ 目标节点 → evidence
      → 分批（30/批）→ run_tool_loop（≤4 轮）→ 逐条校验 → 算分 → 分区落盘 → 响应

★ 五个必须遵守的语义（违反就是做错了）
=====================================

1. **``max_turns`` 时 ``ok=False`` 但 ``error=None``** —— 不是错误。
   provider 的 ``ToolChatResult.ok`` 是「``error is None`` **且** ``final`` 非空」，
   而轮数用尽时 ``final=None``，于是 ``ok=False``、``error=None``。
   只按 ``ok`` 分流会把 max_turns 的部分成果全丢掉。本模块一律按
   ``stop_reason`` 分流（见 :func:`_classify_result`）。

2. **停止由服务端判定**（``passed == len(pending)``），不听模型自述。
   模型说"我完成了"但校验不过 → 继续循环。

3. **每轮只把失败推进下一轮**：已 ``hit`` 的立刻锁定，不会被模型改坏。

4. **先校验、再打分**：``classify_selector`` → 黑名单 → 语义判定 → 只有通过的
   才调 ``confidence_of``。规则分不看命中数（``div.file-name`` 得 70 分却命中 11 个）。

5. **``give_up_keys`` 从 pending 移除**：允许模型主动退出，不在无解元素上死循环。

★ 分区键口径（已裁决，见 ``docs/vibe/tasks/M5-orchestration.md`` 文首）
=====================================================================
分区键 = ``f"{archive_key}:{region_id}"``（``PARTITION_SEP``）。
``region_id`` **不**放进分区值内部 —— ``write_partition`` 的「同归档二次覆盖」
是被测试钉死的既有行为，照 v3 §5.4 示例写会让同一归档第二个 region 的写
**整份覆盖**第一个，r1 的候选静默丢失。

读侧一律用 ``merged_partition(page_key, archive_key)``（它按 ``==`` 与 ``:``
前缀两路聚合）。

★ 四个桶与 `requested` 等式（T5-11 的硬要求）
============================================
任务书要求 ``written + len(rejected) + len(gave_up) + len(unverified)
== requested``，所以每个请求里的 key 必须**恰好落进一个桶**：

| 桶 | 内容 |
|---|---|
| ``items``（written） | 唯一命中且命中目标的（``hit``） |
| ``rejected`` | 明确错：``invalid_syntax`` / 黑名单 / ``miss`` / ``wrong_target`` / 目标节点求不到 |
| ``gave_up`` | 模型主动放弃（``give_up_keys``） |
| ``unverified`` | **轮数用尽仍未通过**：``multi``（命中多个）与从未给出候选的 |

★ ``multi`` 为什么进 ``unverified`` 而不是 ``written``：v3 §5.3 说 ``multi``
  「落盘标黄」，而任务书 T5-8 明文规定 ``unverified_keys`` = 轮数用尽时仍在
  ``pending``（即 ``status != hit``）的 key。两者只有一种同时成立的方式：
  把它**落盘**（``unverified_items`` 里保留真实的 ``status="multi"`` 与
  ``hits``），但**计入 ``unverified`` 桶**。这样「落盘不丢部分成果」与
  「``requested`` 等式」都成立，且前端拿到的是**事实**（命中 11 个），
  不是"未校验"这种含糊话。
  v3 §5.2 的示例本身算不平（27+2+1+1=31≠30），所以以任务书的等式为准。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from traceview.api import services_ai_contract as contract
from traceview.api import services_ai_evidence as evidence_mod
from traceview.api import services_ai_prompts as prompts
from traceview.api import services_ai_provider as provider_mod
from traceview.api import services_ai_suggest_store as store
from traceview.api import services_ai_tools as tools
from traceview.api.services_ai_contract import AIError, SuggestItem
from traceview.api.services_ai_provider import (
    STOP_ALL_HIT,
    STOP_ERROR,
    STOP_MAX_TURNS,
    ChatUsage,
    ToolProvider,
    ToolSpec,
)
from traceview.view.confidence import confidence_of
from traceview.view.dom_lxml import DomTree, classify_selector

#: 单批元素数（§9）。30 × ~350B ≈ 10KB evidence；再大模型开始漏条。
BATCH_SIZE = 30

#: 单次请求最多批数（10 × 30 = 300，与 ``routes_ai`` 的 ``elements`` 上限一致）。
MAX_BATCHES = 10

#: 轮数硬闸（§6A.3.1）。4 轮 = 最多 4 次调用/批；超过收益递减、成本线性涨。
MAX_TURNS = 4

#: 一次 provider 调用内部允许走几次工具往返。
#:
#: ★ 与 :data:`MAX_TURNS` 不是同一个概念：``MAX_TURNS`` 是**外层**轮数
#:   （每轮换一份 user prompt，服务端判停发生在轮与轮之间），这个是 provider
#:   内部的**工具往返**。给 2 是刻意的：模型要先调 ``check_selectors`` 看结果、
#:   再给最终答案，正好两步；给多了等于允许它在一轮里盲改多次，
#:   而服务端判停用的是外层轮次，内部多烧的调用看不见。
TOOL_TURNS = 2

#: 截断减半的最大次数（§9.1：30 → 15 → 8，最多 2 次）。
MAX_SPLITS = 2

#: 单批超时（§9，与 provider 默认一致）。
TIMEOUT_S = 120.0

#: 落盘 ``level`` 字段。层级①就是 region。
LEVEL_REGION = "region"

#: 算通过（可写 ``confidence``）的状态集合：**只有 ``hit``**。
#:
#: ★ 这里刻意**不含** ``multi``（M5 复核观察项 1）。曾经的取值是
#:   ``{"hit", "multi"}``，理由是"命中了几个是确定验出来的，规则分描述的是
#:   写法质量，与命中数无关（§6.4）"。但生产路径里 ``_score`` 的唯一调用点
#:   在 :func:`_item_entry`，而它只处理 ``accepted``（= ``hit``）；
#:   ``multi`` 一律走 :func:`_unverified_entry` 并硬编码 0 分（因为没验过
#:   唯一性就不能当可用候选给出分数 —— §6.4「先验后分」的另一半）。
#:
#:   于是 ``"multi"`` 这个成员是**不可达的**：它让常量看起来允许一件事，
#:   而实际代码从不做那件事。留着它，将来有人照着常量改
#:   ``_unverified_entry`` 就会不知不觉给未验过的写法打 70 分。
#:   M5 复核 F4 对 ``verdict_of`` 的判断标准同样适用于这里：**声明与实际
#:   行为不符的路径要删掉，不要留着让人猜**。
#:
#:   ``_score`` 仍然按 ``status`` 参数判断（而不是写死 ``"hit"``），
#:   这样将来真要放开 ``multi`` 时，改这一个常量就够，不用再改调用点。
SCORED_STATUSES = frozenset({"hit"})

#: 明确错、该进 ``rejected`` 的判定（不需要再试，模型给的就是错的）。
REJECTED_STATUSES = frozenset({"invalid_syntax", "miss", "wrong_target"})


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


#: 第二阶段（不给 tools）的要求，拼在 ``SYSTEM_COVERAGE`` 之后。
#:
#: ★ 单独成句而不是改 ``SYSTEM_COVERAGE``：那份系统提示是**两阶段共用**的，
#:   把"不要调工具"写进去会让第一阶段也无工具可用。
#:   措辞里点明"你已经查过了"，是因为模型在第 1 阶段之后确实拿到了工具结果，
#:   不点明它会以为自己还没查、继续要工具。
FORCE_FINAL_SUFFIX = """

## ★ 本轮要求（覆盖上面的工具说明）

你在上一轮**已经调用过**校验工具并拿到了真实结果（见下方「上一轮校验反馈」）。
本轮**不要再调用任何工具**，直接按要求输出最终 JSON。
"""


def _force_final(
    provider: Any,
    *,
    pending: list[dict],
    turn: int,
    feedback: dict | None,
    block: dict | None,
    timeout: float,
    total: ChatUsage,
) -> dict:
    """第二阶段：不带 tools 走 ``chat()``，把最终答案逼出来。

    返回可直接交给 :func:`_read_final` 的 ``final`` dict。三种出口：

    - 成功 → ``{"results": [...]}``（可能还带 ``give_up_keys``）
    - 失败 → ``{"_error": ..., "_error_kind": ...}``（调用方转 ``STOP_ERROR``）
    - 拿不到 → ``{}``（调用方本轮空转，交给外层重试）

    ``_usage`` 由调用方取出累加，故这里把它塞回返回的 dict 里 —— 保持
    函数签名简单（不额外返回元组），代价是一个下划线前缀的键。

    ★ 为什么走 ``chat()`` 而不是再调一次 ``chat_with_tools`` 但把 ``tools=[]``：
      ``chat()`` 已经带着 **schema 校验 + 截断识别 + 脱敏**，是「抠一个 JSON」
      这件事的现成实现；``chat_with_tools`` 的职责是「调度工具」，不该兼差。

    ★ provider 没实现 ``chat()`` 时（测试里的极简假 provider）退回 ``{}`` ——
      调用方本轮空转，行为与改造前**完全一致**。这样两阶段是**增量**能力，
      不会让既有假 provider 的测试集体失效；真实 provider 都实现了 ``chat()``
      （``ChatGptProvider`` / ``ClaudeProvider`` 都继承 ``Provider``）。
    """
    if not callable(getattr(provider, "chat", None)):
        return {"_usage": total}

    user = prompts.build_user_prompt(pending, turn=turn, feedback=feedback, block=block)
    try:
        res = provider.chat(
            system=prompts.SYSTEM_COVERAGE + FORCE_FINAL_SUFFIX,
            user=user,
            schema=prompts.result_schema(),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 —— provider 契约是"不抛"，但别让意外炸整批
        return {
            "_error": f"{type(exc).__name__}: {exc}",
            "_error_kind": "upstream",
            "_usage": total,
        }

    total = _add_usage(total, getattr(res, "usage", None) or ChatUsage())
    if getattr(res, "error", None):
        return {
            "_error": str(res.error),
            "_error_kind": str(getattr(res, "error_kind", "") or "upstream"),
            "_usage": total,
        }
    content = getattr(res, "content", None)
    if not isinstance(content, dict):
        return {"_usage": total}
    out = dict(content)
    out["_usage"] = total
    return out


# ---------------------------------------------------------------------------
# T5-8：多轮 tool 循环
# ---------------------------------------------------------------------------


def run_tool_loop(
    batch: list[dict],
    tree: DomTree,
    targets: dict[str, Any],
    *,
    provider: ToolProvider,
    max_turns: int = MAX_TURNS,
    block: dict | None = None,
    tool_turns: int = TOOL_TURNS,
    timeout: float = TIMEOUT_S,
    tools_spec: list[ToolSpec] | None = None,
) -> dict:
    """对一批元素跑多轮 tool 循环。返回::

        {final, turns, trace, usage, stop_reason,
         unverified_keys, gave_up, accepted, attempts, verdicts,
         missing, error, error_kind}

    - ``accepted``：``{key: (SuggestItem, 第几轮命中)}`` —— 已 ``hit`` 的条目
      **锁定**在这里，后续轮次再也不会改动它（语义 3）。
    - ``verdicts``：``{key: 服务端最后一次判定}``（``status`` / ``hits`` /
      ``same_target`` / ``rule``）。用**真树**在本轮判定时记下，供
      :func:`_assemble` 直接分桶 —— 拼响应时不再需要 DOM，也就不可能
      编出一个 DOM 结论来。
    - ``attempts``：``{key: 最后一次候选}``（诊断用）。

    四个控制点都在这个函数里，每一点都有独立测试
    （``tests/test_ai_suggest_loop.py``）。
    """
    pending: list[dict] = list(batch)
    trace: list[dict] = []
    total = ChatUsage()
    accepted: dict[str, tuple[SuggestItem, int]] = {}
    verdicts: dict[str, dict] = {}
    attempts: dict[str, SuggestItem] = {}
    gave_up: list[str] = []
    missing: set[str] = set()
    feedback: dict | None = None
    last_final: dict | None = None
    turns = 0

    if not pending:
        return _loop_result(
            final=None, turns=0, trace=[], usage=total, stop_reason=STOP_ALL_HIT,
            unverified_keys=[], gave_up=[], accepted=accepted, verdicts=verdicts,
            attempts=attempts, missing=missing,
        )

    spec_list = list(tools_spec or [tools.CHECK_SELECTORS])
    run_tool = tools.make_run_tool(tree, targets)

    for turn in range(max(1, int(max_turns))):
        turns = turn + 1
        user = prompts.build_user_prompt(pending, turn=turn, feedback=feedback, block=block)
        result = provider.chat_with_tools(
            system=prompts.SYSTEM_COVERAGE,
            user=user,
            tools=spec_list,
            run_tool=run_tool,
            max_turns=tool_turns,
            timeout=timeout,
        )
        total = _add_usage(total, result.usage)

        # ---- 语义 1：按 stop_reason 分流，不看 ok ----
        kind = _classify_result(result)
        if kind == STOP_ERROR:
            # 真失败：上游/配置/截断。剩余 pending 全部 unverified（不丢）。
            return _loop_result(
                final=last_final, turns=turns, trace=trace, usage=total,
                stop_reason=STOP_ERROR,
                unverified_keys=[str(el.get("key") or "") for el in pending],
                gave_up=gave_up, accepted=accepted, verdicts=verdicts,
                attempts=attempts, missing=missing,
                error=str(result.error or ""), error_kind=str(result.error_kind or ""),
            )
        if kind == STOP_MAX_TURNS:
            # ★ 轮数用尽**不是错误**（``final`` 空、``error`` 也为空）。
            #
            # ★★ 两阶段（M6 之后接真实模型暴露的缺陷）：只调工具**不会**让模型
            #    自动收敛。实测 deepseek-v4-flash 有 tools 可用时会一直调 ——
            #    ``max_turns`` 提到 4 仍然是 4 轮全 ``tool_calls``、``final`` 恒空，
            #    26 个元素全落 unverified。v3 §6A.1「不强制 tool_choice 让模型
            #    能提前给答案」的前提对这个模型不成立。
            #
            #    所以：本轮的工具往返**已经执行过**（``run_tool`` 在
            #    ``chat_with_tools`` 内部跑完，``trace`` 里有 tool_calls），
            #    这里再补一次**不带 tools** 的 ``chat()`` 把最终答案逼出来。
            #    它带 schema 校验，比 tool loop 的 ``final`` 更可靠。
            final = _force_final(
                provider, pending=pending, turn=turn, feedback=feedback,
                block=block, timeout=timeout, total=total,
            )
            total = final.pop("_usage", total)
            if final.get("_error"):
                return _loop_result(
                    final=last_final, turns=turns, trace=trace, usage=total,
                    stop_reason=STOP_ERROR,
                    unverified_keys=[str(el.get("key") or "") for el in pending],
                    gave_up=gave_up, accepted=accepted, verdicts=verdicts,
                    attempts=attempts, missing=missing,
                    error=str(final.get("_error") or ""),
                    error_kind=str(final.get("_error_kind") or ""),
                )
            if not final:
                # 第二阶段也拿不到答案（例如模型仍不回 JSON）→ 本轮空转，
                # 交给外层下一轮重试，最终由 max_turns 收口成 unverified。
                trace.append({"turn": turn, "proposed": 0, "passed": 0,
                              "note": "provider_tool_turns_exhausted"})
                continue
            trace.append({"turn": turn, "note": "forced_final_after_tool_turns"})
            result_final = final
        else:
            result_final = result.final or {}

        final = result_final
        last_final = final
        items, shape_bad, extras = _read_final(final, pending)

        checks = [{"key": it.key, "selector": it.selector} for it in items]
        check = tools.check_selectors({"checks": checks}, tree, targets)
        rows = [r for r in check.get("results") or [] if isinstance(r, dict)]
        passed = int(check.get("passed") or 0)

        # ---- 语义 3：锁定本轮新通过的；已锁定的绝不覆盖 ----
        proposed = {it.key for it in items}
        newly = 0
        for item in items:
            row = _row_of(rows, item.key)
            status = str(row.get("status") or "")
            verdicts[item.key] = _verdict_of_row(row, status)
            if status == tools.STATUS_HIT:
                if item.key not in accepted:
                    accepted[item.key] = (item, turns)
                    newly += 1
            else:
                # 失败条的"最后一次尝试"用于诊断（已 hit 的不覆盖）
                attempts[item.key] = item

        # 模型漏条的 key：既没给候选，也不能假装它过了
        absent = {str(el.get("key") or "") for el in pending} - proposed
        missing |= absent

        trace.append({
            "turn": turn,
            "proposed": len(items),
            "passed": passed,
            "newly_hit": newly,
            "shape_bad": len(shape_bad),
            "unknown_key": len(extras),
            "absent": len(absent),
            "usage": {"input_tokens": result.usage.input_tokens,
                      "output_tokens": result.usage.output_tokens},
        })

        # ---- 语义 2：服务端判停（passed == len(pending)，不听模型自述）----
        if passed == len(pending):
            return _loop_result(
                final=final, turns=turns, trace=trace, usage=total,
                stop_reason=STOP_ALL_HIT, unverified_keys=[], gave_up=gave_up,
                accepted=accepted, verdicts=verdicts, attempts=attempts,
                missing=missing,
            )

        # ---- 语义 3（续）：只把失败推进下一轮 ----
        failed = {str(r.get("key") or "") for r in rows
                  if r.get("status") != tools.STATUS_HIT}
        # 结构坏条 / 模型漏条也要留在 pending（否则它们静默消失）
        #
        # ★ 不在这里补 ``shape_bad`` 的 key：``validate_batch`` 产出的坏行只有
        #   ``reason`` / ``index`` / ``detail``，**从不带 ``key``** —— 拿不到 key
        #   就无从补进 pending，能补的只是 ``absent``（模型压根没回这条）。
        failed |= absent
        feedback = {"results": rows, "shape_bad": shape_bad}

        # ---- 语义 4：give_up_keys 从 pending 移除 ----
        #
        # ★ 必须与**本批 pending** 求交集，不能只排除 accepted（M5 复核 F1）。
        #   模型可以把任意字符串放进 give_up_keys（``SuggestResult.give_up_keys``
        #   没有"必须属于本批"的结构约束），而多轮里给出已通过或压根不存在的
        #   key 是常见行为。只排除 accepted 时，一个幻觉 key 会被当成"模型主动
        #   放弃了某条"，于是 ``gave_up`` 里多出一条不在请求里的 key ——
        #   T5-11 的等式 ``written + rejected + gave_up + unverified == requested``
        #   当场破（左边比右边多 1）。前端拿这个等式自检，就会误报后端 bug。
        #
        #   同一条纪律 ``_read_final`` 对 ``results`` 已经执行（v3 §6.0.5：
        #   「返回了请求里不存在的 key → 整条丢弃」），give_up_keys 漏了。
        pending_keys = {str(el.get("key") or "") for el in pending}
        give_up = [
            k for k in contract.give_up_keys_of(final)
            if k in pending_keys and k not in accepted
        ]
        if give_up:
            gave_up.extend(k for k in give_up if k not in gave_up)
            trace.append({"turn": turn, "gave_up": sorted(give_up)})
        give_up_set = set(gave_up)

        pending = [
            el for el in pending
            if str(el.get("key") or "") in failed
            and str(el.get("key") or "") not in give_up_set
        ]
        if not pending:
            # 全部有结论（hit 或主动放弃）→ 停
            return _loop_result(
                final=final, turns=turns, trace=trace, usage=total,
                stop_reason=STOP_ALL_HIT, unverified_keys=[], gave_up=gave_up,
                accepted=accepted, verdicts=verdicts, attempts=attempts,
                missing=missing,
            )

    # 语义 1 的另一半：轮数用尽 → 剩余标 unverified（**落盘**，不是丢弃）
    return _loop_result(
        final=last_final, turns=turns, trace=trace, usage=total,
        stop_reason=STOP_MAX_TURNS,
        unverified_keys=[str(el.get("key") or "") for el in pending],
        gave_up=gave_up, accepted=accepted, verdicts=verdicts, attempts=attempts,
        missing=missing,
    )


def _row_of(rows: list[dict], key: str) -> dict:
    """按 key 找这一轮的判定行（找不到给空 dict，调用方按 unknown 处理）。"""
    for row in rows:
        if str(row.get("key") or "") == key:
            return row
    return {}


def _verdict_of_row(row: dict, status: str) -> dict:
    """工具返回的一行 → 供分桶的判定（只留与分桶有关的字段）。"""
    return {
        "status": status or "unverified",
        "hits": int(row.get("hits") or 0),
        "same_target": bool(row.get("same_target")),
        "rule": str(row.get("rule") or ""),
    }


def _classify_result(result: Any) -> str:
    """``ToolChatResult`` → 三态之一（**按 stop_reason 而不是 ok**）。

    ★ 这是语义 1 的落点：``ok`` 把「轮数用尽」和「上游挂了」混成同一个 False，
      而两者处理完全相反 —— 前者保留部分成果并标 unverified，后者如实报 502。
      所以先看 ``stop_reason``，只有它缺失/不认识时才回落到 ``error``。
    """
    reason = str(getattr(result, "stop_reason", "") or "")
    if reason == STOP_ERROR:
        return STOP_ERROR
    if reason == STOP_ALL_HIT:
        # 模型给出了最终结果；``final`` 为空 dict 也照样推进（那等价"一条都没给"，
        # 下一轮 pending 不变、unverified 会如实标出来）。
        return STOP_ALL_HIT if getattr(result, "final", None) is not None else STOP_MAX_TURNS
    if reason == STOP_MAX_TURNS:
        return STOP_MAX_TURNS
    # 未知/空 stop_reason：按有没有 error 兜底（向后兼容）
    return STOP_ERROR if str(getattr(result, "error", "") or "") else STOP_MAX_TURNS


def _read_final(
    final: Any, pending: list[dict]
) -> tuple[list[SuggestItem], list[dict], list[dict]]:
    """从模型产出里读出 ``(合法条目, 结构坏条, 未知/重复 key)``。

    ★ 用 ``contract.validate_batch`` 而不是自己判断字段：结构校验只有一份真源
      （§6.0.4），否则"循环里算 hit 的条目"与"落盘时的校验"会用两套规则，
      出现「run_tool_loop 说通过、落盘时被判废」这种自相矛盾。
    """
    items, shape_bad = contract.validate_batch(final)
    pending_keys = {str(el.get("key") or "") for el in pending}
    ok: list[SuggestItem] = []
    extras: list[dict] = []
    seen: set[str] = set()
    for item in items:
        if item.key not in pending_keys:
            # 模型回了个不在本批里的 key：不能猜它想指哪个（§6.0.5）
            extras.append({"key": item.key, "reason": "unknown_key"})
            continue
        if item.key in seen:
            # 同一 key 回多次：保留第一条，其余丢弃（后写的可能是错的）
            extras.append({"key": item.key, "reason": "duplicate_key"})
            continue
        seen.add(item.key)
        ok.append(item)
    return ok, shape_bad, extras


def _add_usage(total: ChatUsage, extra: ChatUsage) -> ChatUsage:
    """累计 token 用量（成本必须落盘可查，§6A.3.5）。"""
    return ChatUsage(
        input_tokens=total.input_tokens + int(getattr(extra, "input_tokens", 0) or 0),
        output_tokens=total.output_tokens + int(getattr(extra, "output_tokens", 0) or 0),
        model=str(getattr(extra, "model", "") or total.model or ""),
    )


def _loop_result(
    *,
    final: dict | None,
    turns: int,
    trace: list[dict],
    usage: ChatUsage,
    unverified_keys: list[str],
    stop_reason: str,
    gave_up: list[str],
    accepted: dict[str, tuple[SuggestItem, int]],
    verdicts: dict[str, dict],
    attempts: dict[str, SuggestItem],
    missing: set[str],
    error: str = "",
    error_kind: str = "",
) -> dict:
    """统一的循环返回值形状（少一个字段就会让调用方 ``KeyError``）。"""
    return {
        "final": final,
        "turns": turns,
        "trace": trace,
        "usage": usage,
        "unverified_keys": [k for k in unverified_keys if k],
        "stop_reason": stop_reason,
        "gave_up": list(gave_up),
        "accepted": accepted,
        "verdicts": verdicts,
        "attempts": attempts,
        "missing": sorted(k for k in missing if k),
        "error": error,
        "error_kind": error_kind,
    }


# ---------------------------------------------------------------------------
# provider 工厂
# ---------------------------------------------------------------------------


def create_tool_provider(model: str = "") -> ToolProvider:
    """按 DB 里启用的配置造一个 provider（§8.4）。

    - ``TRACEVIEW_AI_PROVIDER=none`` → ``ai_disabled``（503）
    - DB 里没有 ``enabled=1`` 的行 → ``ai_disabled``（503）
    - 协议非法 → ``ai_config_error``（422，去改配置）

    ★ 只从 ``ai_registry.active_config()`` 取配置、**不读环境变量里的 key**：
      key 在 DB（改库即生效），env 只留一个总开关逃生舱（见 ``ai_registry`` 模块头）。
    """
    from traceview.settings import get_settings
    from traceview.store import ai_registry

    if str(get_settings().ai_provider or "").strip().lower() == "none":
        raise contract.ai_disabled(
            "AI 能力已被环境变量 TRACEVIEW_AI_PROVIDER=none 关闭（这台机器不启用 AI）"
        )
    config = ai_registry.active_config()
    if not config:
        raise contract.ai_disabled(
            "还没有启用任何 AI provider 配置"
            "（在 ai_providers 表里给默认行填 key 并置 enabled=1）"
        )
    merged = dict(config)
    merged["base_url"] = ai_registry.base_url_for(config)
    if model:
        merged["model"] = model
    try:
        created = provider_mod.create_provider(merged)
    except ValueError as exc:
        raise contract.config_error(str(exc)) from exc
    # 两个实现类都实现了 chat_with_tools，但 create_provider 的返回注解是
    # ``Provider``（只有 chat）。断言而不是默默忽略：类型层面由 M4 的 Protocol
    # 测试（test_both_providers_satisfy_tool_provider）兜着。
    return cast(ToolProvider, created)


# ---------------------------------------------------------------------------
# T5-9 / T5-10 / T5-11：主流程
# ---------------------------------------------------------------------------


def _require_unique_keys(elements: list[dict[str, Any]]) -> None:
    """``key`` 批内唯一，否则 ``bad_request``（400）。

    ★ 是 400 而不是 422：请求**形状**合法（每个字段都对），错的是
      "同一批里两条指向同一个元素"这个**用法**。422 会被前端当成格式错
      去改字段，400 才指向"你传重了"。

    ★ 空 key 也拒：它不会造成覆盖，但会让 ``identity`` 里出现一个空键，
      与"模型抄错 key"的表现混在一起，看不出是谁的错。
    """
    seen: set[str] = set()
    for index, element in enumerate(elements):
        key = str(element.get("key") or "")
        if not key:
            raise AIError(
                "bad_request", f"elements[{index}] 缺少 key", status=400
            )
        if key in seen:
            raise AIError(
                "bad_request",
                f"elements 里 key 重复：{key}（批内必须唯一，否则响应等式无法成立）",
                status=400,
            )
        seen.add(key)


def suggest_region(
    page_key: str,
    archive_key: str,
    region_id: str,
    elements: list[dict[str, Any]],
    *,
    model: str = "",
    no_image: bool = False,
    provider: ToolProvider | None = None,
    max_turns: int = MAX_TURNS,
    batch_size: int = BATCH_SIZE,
    store_suffix: str = "",
) -> dict:
    """层级① 的完整流程（T5-9）。

    返回 §5.2 的响应体（含 ``written`` / ``requested`` / ``batches`` /
    ``turns`` / ``stop_reason`` / ``usage`` / ``items`` / ``rejected`` /
    ``missing`` / ``gave_up`` / ``unverified`` / ``warnings``）。

    ★ 建树**只调用一次**（``tree_for_archive``），一路传下去。lxml 每次
      ``fromstring`` 都产生新节点对象，跨树比较身份永远失败 ——
      「命中目标」这个判定就永远为假（``dom_lxml`` 模块头实测）。

    ★ ``key`` 必须批内唯一，否则**在入口就 400**（M5 复核 F2）。
      HTTP 层的 ``SuggestRegionBody._keys_unique`` 已经挡了同一条，但本函数
      是 ``__all__`` 导出的公共入口，而 T5-11 的等式是**服务层**的承诺：
      重复 key 会让 ``identity`` 字典后写覆盖先写（只剩 1 个条目），
      而 ``requested = len(elements)`` 仍算 2 —— 等式当场破，且**看不出**
      是"用户传重了"还是"后端丢了"。

    ★ ``store_suffix``：**落盘分区**的子键，不影响 ``region_id`` 的语义。
      层级③ 单元素分析（v3 §12.4）用它把自己的结果与整块分析分开：分区键是
      ``f"{archive_key}:{region_id}"``，而 ``write_partition`` 是「整份覆盖」，
      单条分析若与整块同键，会用 1 条结果盖掉整块的 N 条，且**没有任何报错**。
      传 ``"one"`` → 分区键 ``f"{archive_key}:{region_id}@one"``。
      ``region_id`` 本身仍原样用于 ``read_region`` 与证据组装 —— 这两件事
      必须指向**真实的块**，不能加后缀（``read_region`` 是严格匹配）。
    """
    _require_unique_keys(elements)
    ref, manifest = evidence_mod.resolve_archive_context(page_key, archive_key)
    region = evidence_mod.read_region(page_key, region_id)
    tree = evidence_mod.tree_for_archive(archive_key)

    evidence = evidence_mod.build_region_evidence(
        page_key, archive_key, region_id, elements,
        tree=tree, targets={}, region=region, ref=ref, manifest=manifest,
        no_image=no_image,
    )
    if not evidence.elements:
        raise AIError(
            "no_elements",
            f"块 {region_id} 里没有可分析的元素：请求 {len(elements)} 个，"
            "全部在当前 DOM 上求不到目标节点（身份 selector 命中 0 个/多个，或不在块内）",
            status=409,
        )

    targets = _targets_of(tree, evidence.elements)
    if provider is None:
        provider = create_tool_provider(model)

    chunks = list(_chunks(evidence.elements, max(1, int(batch_size))))
    warnings: list[str] = list(evidence.warnings)
    if len(chunks) > MAX_BATCHES:
        warnings.append(
            f"元素过多（{len(evidence.elements)} 个），只分析了前 {MAX_BATCHES} 批"
            f"（{MAX_BATCHES * max(1, int(batch_size))} 个）；其余请拆块后再生成"
        )
        chunks = chunks[:MAX_BATCHES]

    results: list[dict] = []
    for index, chunk in enumerate(chunks):
        one = _run_one_batch(
            chunk, tree, targets, provider=provider, block=evidence.block,
            max_turns=max_turns, depth=0,
        )
        results.append(one)
        if one["stop_reason"] == STOP_ERROR:
            warnings.append(
                f"第 {index + 1} 批调用失败（{one['error_kind']}）：{one['error']}"
            )

    response = _assemble(
        results, evidence=evidence, page_key=page_key, archive_key=archive_key,
        region_id=region_id, elements=elements, warnings=warnings, model=model,
    )
    _persist(response, page_key=page_key, archive_key=archive_key,
             region_id=region_id, model=model, store_suffix=store_suffix)
    return response


def _run_one_batch(
    chunk: list[dict],
    tree: DomTree,
    targets: dict[str, Any],
    *,
    provider: ToolProvider,
    block: dict | None,
    max_turns: int,
    depth: int,
) -> dict:
    """跑一批；遇 ``truncated`` 就**减半重试**（T5-10）。

    - ``truncated``：拆成两半各跑一次（最多 :data:`MAX_SPLITS` 层，30→15→8）；
      两半的 unverified 合并返回 —— 不丢。
    - 其他失败（``error``）：**不重试**（重试不会成功，见 §6.0.7 的错误分流），
      直接返回，由上层如实上报。
    - 拆分只在 ``truncated`` 时发生：对 schema 错减半没有帮助（§6.0.2）。

    ★ 返回的 dict 除循环结果外还带 ``requested`` / ``splits``，让响应能说清
      "这批是怎么跑完的"。
    """
    out = run_tool_loop(
        chunk, tree, targets, provider=provider, max_turns=max_turns, block=block
    )
    out["requested"] = len(chunk)
    out["splits"] = depth

    truncated = out["stop_reason"] == STOP_ERROR and out["error_kind"] == "truncated"
    if not truncated or len(chunk) <= 1 or depth >= MAX_SPLITS:
        return out

    half = max(1, len(chunk) // 2)
    pieces = [
        _run_one_batch(chunk[:half], tree, targets, provider=provider, block=block,
                       max_turns=max_turns, depth=depth + 1)
    ]
    if chunk[half:]:
        pieces.append(
            _run_one_batch(chunk[half:], tree, targets, provider=provider, block=block,
                           max_turns=max_turns, depth=depth + 1)
        )
    return _merge_split(pieces, chunk)


def _merge_split(pieces: list[dict], chunk: list[dict]) -> dict:
    """把减半重试的两半结果合并成一份（与 :func:`_loop_result` 同形状）。"""
    merged = _loop_result(
        final=None, turns=0, trace=[], usage=ChatUsage(), stop_reason=STOP_ALL_HIT,
        unverified_keys=[], gave_up=[], accepted={}, verdicts={}, attempts={},
        missing=set(),
    )
    merged["requested"] = len(chunk)
    merged["splits"] = max(int(p.get("splits") or 0) for p in pieces)
    for part in pieces:
        merged["turns"] += int(part.get("turns") or 0)
        merged["trace"].extend(part.get("trace") or [])
        merged["usage"] = _add_usage(merged["usage"], part.get("usage") or ChatUsage())
        merged["accepted"].update(part.get("accepted") or {})
        merged["verdicts"].update(part.get("verdicts") or {})
        merged["attempts"].update(part.get("attempts") or {})
        merged["unverified_keys"].extend(part.get("unverified_keys") or [])
        for key in part.get("gave_up") or []:
            if key not in merged["gave_up"]:
                merged["gave_up"].append(key)
        for key in part.get("missing") or []:
            if key not in merged["missing"]:
                merged["missing"].append(key)
        if part.get("stop_reason") == STOP_ERROR:
            merged["stop_reason"] = STOP_ERROR
            merged["error"] = part.get("error") or ""
            merged["error_kind"] = part.get("error_kind") or ""
        elif part.get("stop_reason") == STOP_MAX_TURNS and merged["stop_reason"] != STOP_ERROR:
            merged["stop_reason"] = STOP_MAX_TURNS
    if merged["stop_reason"] == STOP_ALL_HIT:
        # 两半都跑成了 → 这批实际上没有失败，别把拆分过程中的 truncated 报上去
        merged["error"] = ""
        merged["error_kind"] = ""
    return merged


# ---------------------------------------------------------------------------
# 逐条校验 / 打分 / 组装
# ---------------------------------------------------------------------------


def _targets_of(tree: DomTree, elements: list[dict]) -> dict[str, Any]:
    """``{key: lxml 元素}``：按 evidence 里每条元素的 ``identity_sel`` 重解一次。

    ★ 为什么不让 evidence 直接把 targets 传出来：``Evidence`` 是**给模型看的
      数据**（可 JSON 序列化），塞 lxml 节点进去会让它变成不可序列化、
      也不可断言的混合体。这里重解一次很便宜（每条约 0.16 ms），
      而 evidence 里已有 ``identity_sel`` 这个唯一依据。
    """
    out: dict[str, Any] = {}
    for el in elements:
        key = str(el.get("key") or "")
        sel = str(el.get("identity_sel") or "")
        if not key or not sel:
            continue
        _kind, hits = classify_selector(tree, sel)
        if hits and len(hits) == 1:
            out[key] = hits[0]
    return out


#: 判定一条候选的**唯一生效路径**是 :func:`traceview.api.services_ai_tools.check_selectors`。
#:
#: ★ 这里曾经有过一个 ``verdict_of(item, target, tree)``，全仓零调用（M5 复核 F4）。
#:   它和生效路径在**一处上不一致**：黑名单 selector 命中 0 个时，它判
#:   ``invalid_syntax``（严格按 §6.5 第 6 步"黑名单先于语义"），而
#:   ``check_selectors`` 判 ``miss`` 并把黑名单结论写进 ``rule`` 字段
#:   （理由：0 命中时"这个 selector 不存在"是更直接的事实，黑名单是附加解释）。
#:   两者都没有测试覆盖这段分歧 —— 留着它，某天有人改调就会静默改变分桶结果。
#:   已删除。**要加判定逻辑请改 ``services_ai_tools``**，不要再在编排层复制一份。


def _score(status: str, selector: str) -> tuple[int, str, str]:
    """仅在**通过校验**时算分（语义 4：先校验、再打分）。

    ``unverified`` / ``rejected`` 一律 0 分 —— 给一条没验过唯一性的 selector
    打 70 分，用户会把"AI 说它挺好"当成"它真的能命中"，那正是 §6.4 要挡的事。
    """
    if status not in SCORED_STATUSES or not selector:
        return 0, "", ""
    return confidence_of(selector)


def _assemble(
    results: list[dict],
    *,
    evidence: Any,
    page_key: str,
    archive_key: str,
    region_id: str,
    elements: list[dict],
    warnings: list[str],
    model: str,
) -> dict:
    """把各批结果组装成 §5.2 的响应体（T5-11）。

    ★ **等式**：``written + len(rejected) + len(gave_up) + len(unverified)
      == requested``。为此每个请求里的 key 必须**恰好落进一个桶**，
      分桶依据是循环里用**真树**记下的 ``verdicts``（见 :func:`run_tool_loop`）。
    """
    identity = {
        str(el.get("key") or ""): str(el.get("identity_sel") or "") for el in elements
    }
    requested = len(elements)
    # 目标节点求不到的元素：evidence 已如实剔除，这里记进 rejected，
    # 否则等式左边会少一块。
    excluded = {str(row.get("key") or "") for row in evidence.excluded}

    accepted: dict[str, tuple[SuggestItem, int]] = {}
    attempts: dict[str, SuggestItem] = {}
    verdicts: dict[str, dict] = {}
    unverified_keys: list[str] = []
    gave_up: list[str] = []
    missing: set[str] = set()
    turns = 0
    traces: list[dict] = []
    usage = ChatUsage()
    reasons: list[str] = []
    for result in results:
        accepted.update(result.get("accepted") or {})
        attempts.update(result.get("attempts") or {})
        verdicts.update(result.get("verdicts") or {})
        unverified_keys.extend(result.get("unverified_keys") or [])
        gave_up.extend(result.get("gave_up") or [])
        missing |= set(result.get("missing") or [])
        turns = max(turns, int(result.get("turns") or 0))
        traces.extend(result.get("trace") or [])
        usage = _add_usage(usage, result.get("usage") or ChatUsage())
        if result.get("stop_reason"):
            reasons.append(str(result.get("stop_reason")))

    items: list[dict] = []
    rejected: list[dict] = []
    unverified: list[dict] = []
    #: ``gave_up`` 只留**本批里、且没落盘**的 key（M5 复核 F1）。
    #:
    #: ★ 循环里已经与当轮 pending 求过交集，这里再按 ``identity``（= 请求里的
    #:   key 全集）夹一道：多批场景下 ``gave_up`` 是各批并集，而某条在 A 批被
    #:   放弃、B 批却成功了（同一 key 不会跨批，但这是廉价的双保险）。
    #:   更重要的是：这里同时保证了 ``gave_up`` **不含请求外的 key**，
    #:   而 T5-11 的等式正是按"请求里的 key 恰好落进一个桶"来算的。
    gave_up_set = {
        k for k in gave_up if k and k in identity and k not in accepted
    }
    #: 请求里的 key 全集（顺序即落盘顺序）。
    requested_keys = set(identity)
    # 排除"目标节点求不到"的：它们进 rejected，不是 unverified/gave_up。
    excluded = excluded & requested_keys

    #: 落盘成功的 key（仅 ``items``，即真正通过校验的那批）。
    written_keys: set[str] = set()

    for key, identity_sel in identity.items():
        if key in excluded:
            rejected.append({"key": key, "reason": "target_not_found"})
            continue
        if key in accepted:
            item, turn_used = accepted[key]
            items.append(_item_entry(item, key, identity_sel, turn_used))
            written_keys.add(key)
            continue
        if key in gave_up_set:
            continue
        verdict = verdicts.get(key) or {}
        status = str(verdict.get("status") or "")
        last = attempts.get(key)
        if status in REJECTED_STATUSES:
            rejected.append({
                "key": key,
                "reason": status,
                "selector": (last.selector if last is not None else ""),
                "hits": int(verdict.get("hits") or 0),
                **({"rule": verdict["rule"]} if verdict.get("rule") else {}),
            })
            continue
        # 剩下的都是"没验完"：multi（命中多个，落盘标黄）与从未给出候选的
        unverified.append(_unverified_entry(key, identity_sel, last, verdict))

    # ★ ``missing`` 的语义（M5 复核 F3，二次修正）：
    #
    #   v3 §6.0.5 的定义 ``missing = requested - seen`` 是**单轮**语义
    #   （"这一轮模型没返回这个 key"）。循环层按轮累计，所以第 1 轮漏掉的
    #   key 会一直留在集合里 —— 于是第 2 轮补上后，响应里同时出现
    #   ``missing=['e2']`` 与 ``items`` 含 e2。
    #
    #   终态口径 = **"模型从头到尾都没给过这个 key"**。
    #
    #   ★ 第一版只剔了 ``written`` 与 ``rejected``（二次复核必修 1）——
    #     矫正过度，漏了两类"其实给过"的 key：
    #
    #     残留 A：模型给过 ``multi``（命中 8 个、``evaluated=True``、已落进
    #       ``unverified_items``），只因后续轮次没再提它就被算成"漏条"。
    #       前端会把「命中 8 个待人工确认」显示成「模型漏了这条」。
    #     残留 B：模型**主动放弃**（``give_up_keys``）的 key 同时出现在
    #       ``gave_up`` 与 ``missing`` 里，自相矛盾。
    #
    #   所以"给过"= 下列任一条成立：
    #
    #   - ``written``：唯一命中并通过，落进 ``items``；
    #   - ``rejected``：给过候选且被判定为 miss / invalid_syntax / wrong_target；
    #   - ``verdicts``：给过候选且被服务端判定过（**含 multi**）；
    #   - ``attempts``：给过候选但没通过（是 ``verdicts`` 里失败子集的直接表达）；
    #
    #   ★ 实测 ``attempts ⊆ verdicts`` 恒成立：两者的写入在 ``run_tool_loop``
    #     的同一个循环体里（写 ``attempts`` 之前必然已写 ``verdicts``）。
    #     所以这两项互为冗余，保留双份只为表达清晰，不是缺一不可。
    #   - ``gave_up``：模型主动放弃（``give_up_keys``）。
    #
    #   ★ 剩下的才是真"从未给过"：这类 key 同时出现在 ``unverified`` 里，
    #     **不矛盾** —— ``unverified`` 说"没验过"，``missing`` 说"模型一次
    #     都没试"。两条都是事实，前端可显示"模型未给出"。
    #   ★ 刻意**不**按"所有已落盘 key"过滤：那会把 never-seen 的也剔掉，
    #     ``missing`` 变成恒空字段（等于没有）—— 上一轮正是因此拒绝了那个
    #     建议。现在的写法两个边界都守住：给过的不留、没给过的仍在。
    #   ★ 关于 ``verdicts`` 这一项：实测它对 ``missing`` 过滤**没有独立载荷**
    #     —— 只在 ``verdicts`` 不在 ``attempts`` 的 key 恰恰是已 ``hit`` 的
    #     （已由 ``written_keys`` 覆盖）；而"给过但没通过"的 key 一定同时写进
    #     ``attempts``。所以 ``verdicts`` / ``written_keys`` / ``attempts`` 三者
    #     是**冗余**的，删掉 ``verdicts`` 也不会让残留 A 复现。
    #     保留它的理由：① 它是"服务端判定过这个 key"这一事实的**直接**表达，
    #     可读性最强；② 与 ``attempts`` 的写入时机解耦（未来若调整
    #     ``run_tool_loop`` 不再给多命中条写 ``attempts``，这里仍然成立）。
    #     这与 F1 的两层防御是同一思路：宁可冗余，不要单点。
    proposed_keys = (
        written_keys
        | {str(row.get("key") or "") for row in rejected}
        | set(verdicts)        # 被判过 → 一定给过候选（含 multi）
        | set(attempts)        # 给过但没通过
        | gave_up_set          # 模型主动放弃
    )
    missing = {
        k for k in missing if k in requested_keys and k not in proposed_keys
    }

    response = {
        "written": len(items),
        "requested": requested,
        "batches": len(results),
        "turns": turns,
        "stop_reason": _aggregate_reason(reasons),
        "usage": {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "model": usage.model or model,
        },
        "items": items,
        "rejected": rejected,
        "missing": sorted(missing),
        "gave_up": sorted(gave_up_set),
        "unverified": [row["key"] for row in unverified],
        "warnings": warnings,
        # ---- 以下不在 §5.2 的最小集里，但缺了会让"丢了多少"不可解释 ----
        "unverified_items": unverified,
        "model": model or usage.model,
        "page_key": page_key,
        "archive_key": archive_key,
        "region_id": region_id,
        "partition_key": partition_key(archive_key, region_id),
        "budget": evidence.budget,
        "trace": traces,
        "screenshot": evidence.screenshot,
    }
    return response


def _aggregate_reason(reasons: list[str]) -> str:
    """多批的 ``stop_reason`` 合成一个：有 error 报 error，否则有 max_turns 报它。

    ★ 不报"最乐观的那个"：3 批里 2 批 all_hit、1 批 max_turns 时说 all_hit，
      会让"还有 unverified"这件事看起来矛盾。
    """
    if not reasons:
        return STOP_ALL_HIT
    if STOP_ERROR in reasons:
        return STOP_ERROR
    if STOP_MAX_TURNS in reasons:
        return STOP_MAX_TURNS
    return STOP_ALL_HIT


def _item_entry(item: SuggestItem, key: str, identity_sel: str, turn_used: int) -> dict:
    """一条**通过校验**（唯一命中且命中目标）的候选 → 落盘/响应条目（§5.4）。"""
    score, basis, why = _score("hit", item.selector)
    return {
        "key": key,
        "identity_sel": identity_sel,
        "selector": item.selector,
        "kind": item.kind,
        "confidence": score,
        "confidence_basis": basis,
        "ai_why": item.why,
        "score_why": why,
        "verified": {"evaluated": True, "status": "hit", "hits": 1, "same_target": True},
        "level": LEVEL_REGION,
        "turns_used": turn_used,
        "created_at": _now(),
    }


def _unverified_entry(
    key: str, identity_sel: str, last: SuggestItem | None, verdict: dict
) -> dict:
    """轮数用尽仍未通过的条目（**落盘**，不是丢弃）。

    ★ ``selector`` 留空、最后一次尝试放 ``last_selector``：一条没验过唯一性的
      selector 不能让前端当成可用候选（§5.3 的 ``unverified`` 是"标灰并说明
      未校验"，不是"备用的那条"）。留空是最诚实的表达。

    ★ ``verified.status`` 保留**真实判定**（``multi`` 时带 hits）：命中多个
      这件事已经验出来了，把它写成笼统的 "unverified" 会让前端无法显示
      「命中 N 个」这条最重要的信息（NFR-1：``hits > 1`` 必须显示）。
    """
    status = str(verdict.get("status") or "unverified")
    hits = int(verdict.get("hits") or 0)
    return {
        "key": key,
        "identity_sel": identity_sel,
        "selector": "",
        "kind": "",
        "confidence": 0,
        "confidence_basis": "",
        "ai_why": (last.why if last is not None else ""),
        "score_why": "",
        "verified": {
            "evaluated": bool(verdict),
            "status": status if verdict else "unverified",
            "hits": hits,
            "same_target": False,
        },
        "last_selector": (last.selector if last is not None else ""),
        "level": LEVEL_REGION,
        "created_at": _now(),
    }


def _persist(
    response: dict,
    *,
    page_key: str,
    archive_key: str,
    region_id: str,
    model: str,
    store_suffix: str = "",
) -> None:
    """落盘该 region 的分区（T5-9 第 8 步 / 口径见模块头）。

    ★ 分区键用 ``f"{archive_key}:{region_id}"``：同一归档第二个 region 的写
      不能整份覆盖第一个（``write_partition`` 的"同归档二次覆盖"是既有行为）。

    ★ ``store_suffix`` 追加在 region_id 之后（``r-left@one``）。层级③ 单元素
      分析靠它避开整块的分区 —— 否则 1 条会盖掉 N 条（见 ``suggest_region``
      的同名说明）。``response["region_id"]`` 仍写**原值**，前端看到的块 id
      不变；只有存储键带后缀。
    """
    usage = response.get("usage") or {}
    part = {
        "analyzed_at": _now(),
        "model": str(response.get("model") or model or ""),
        "region_id": region_id,
        "turns": int(response.get("turns") or 0),
        "stop_reason": str(response.get("stop_reason") or ""),
        "usage": {
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
        },
        "trace": response.get("trace") or [],
        "requested": int(response.get("requested") or 0),
        "written": int(response.get("written") or 0),
        "items": list(response.get("items") or []),
        "unverified_items": list(response.get("unverified_items") or []),
        "rejected": list(response.get("rejected") or []),
        "gave_up": list(response.get("gave_up") or []),
        # ★ `unverified`（key 列表）与 `missing` 也要落盘（M6 复核建议 2）。
        #
        #   它们之前只出现在 POST 响应里，从磁盘读回的分区上恒为缺省 ——
        #   于是"同一个字段在两条读路径上形状不同"：刚分析完看得到、刷新之后就
        #   看不到了，而人只会觉得"数据没保存"。聚合读（`merged_partition`）
        #   现在会把它们合并去重，前提是磁盘上真的有。
        "unverified": list(response.get("unverified") or []),
        "missing": list(response.get("missing") or []),
        "warnings": list(response.get("warnings") or []),
    }
    store.write_partition(
        page_key,
        partition_key(archive_key, region_id, suffix=store_suffix),
        part,
    )
    # ★ 回填真实的存储键：`_assemble` 拿不到 `store_suffix`（它是持久化参数，
    #   不参与组装），但响应里那个字段必须**指向真正写入的位置** ——
    #   否则前端拿它去 `GET /api/ai/suggestions` 回查时会找不到自己刚写的分区。
    response["partition_key"] = partition_key(
        archive_key, region_id, suffix=store_suffix
    )


def partition_key(archive_key: str, region_id: str, *, suffix: str = "") -> str:
    """分区键：``archive_key:region_id``（口径见模块头）。

    ★ 单独一个函数而不是各处 ``f"{a}:{b}"``：口径一旦变化（比如改成
      ``archive_key`` 纯键），改一处就够；也让测试能直接断言这个形状。

    ★ ``suffix`` 只用于层级③ 单元素分析：分区键变成
      ``archive_key:region_id@one``，与整块那份（``archive_key:region_id``）
      并存而不互相覆盖。**默认空**，所以整块分析的键形状一个字都没变。
      ⚠️ 别再往 ``region_id`` 里拼后缀 —— 那个值要拿去做 ``read_region``
      严格匹配，加了后缀会 404。
    """
    base = f"{archive_key}{store.PARTITION_SEP}{region_id}"
    return f"{base}@{suffix}" if suffix else base


def _chunks(items: list[dict], size: int) -> Any:
    """按 ``size`` 切批（**串行**执行，见 §9「批间并发=串行」）。"""
    for start in range(0, len(items), size):
        yield items[start : start + size]


__all__ = [
    "BATCH_SIZE",
    "LEVEL_REGION",
    "MAX_BATCHES",
    "MAX_SPLITS",
    "MAX_TURNS",
    "REJECTED_STATUSES",
    "SCORED_STATUSES",
    "TIMEOUT_S",
    "TOOL_TURNS",
    "create_tool_provider",
    "partition_key",
    "run_tool_loop",
    "suggest_region",
]
