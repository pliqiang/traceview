"""AI 定位提案（``pages/{page_key}/proposals.json``，``proposals/1``）。

这一层做什么
============

AI 的输出**不是一段文字，是一次「写入提案」**（``docs/ai-locator-plan.md`` §1.1）。
所以本模块只负责四件事：读、写、状态迁移、把批准的提案 merge 进资产库
（``single``/``multi`` → ``locators/2``；``region`` → ``regions/2``，§2）。
**不调模型、不组装 evidence、不定义 proposal 的 pydantic 模型** —— 那是
``services_ai``（P2）的事，本模块只把已经校验过的 dict 存起来。

为什么状态属于 proposal 而不是 locator（D2）
==========================================

``locators/2`` 的设计是「逐条编辑、只补事实、没有整体替换端点」。给它加
``status`` 会出现两个状态在打架：同一个元素被 AI 提过、又被人在界面里改过，
到底算 proposed 还是 applied？

正确形态是两者各司其职：

```
proposals/1   状态机的唯一真身（6 态）
locators/2   只留来源：actor="ai" / proposal_id / decided_by / decided_at
```

一次调用、一次批准（D5 的同一口气）
===================================

``approve`` 是**三次落盘**，不是一次：

    proposed ──落盘 approved──> merge ──落盘 applied / apply_failed

§10.1 的理由值得原样记住：如果合并 ``approved`` 与 ``applied`` 一次写，
"merge 到一半崩了"就变成"提案消失了"，正好丢掉最该排查的那一刻。
多一次写，换来可诊断。

★ 为什么整个 approve 要持 ``page_lock``：它读提案文件、写提案文件、还要
  经 ``collect`` 写标注文件。三段必须在一个临界区里，否则两个审批人会读到
  同一份 ``revision`` 然后互相覆盖。锁来自 :mod:`traceview.api.locks`
  （P0-1 抽出的 ``RLock``），``collect`` 内部重入同一把锁，不会自锁。

``apply_failed`` 不是异常
=========================

merge 失败（块被删、页面文件损坏）要**返回 HTTP 200 + ``status="apply_failed"``**
（§9.4）：这是业务结果，不是传输故障。返回 500 会让前端当成网络错误去重试，
而重试一个"块已经不存在"的操作只会再失败一次。

``failure_reason`` 里只给人能看懂的话：失败类型 + 当时的 ``archive_key``，
**不写堆栈**（§10.3）。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from traceview.api import services_locators, services_regions
from traceview.api.locks import page_lock
from traceview.store import layout

PROPOSALS_VERSION = "proposals/1"

#: 状态机的 6 个态（§10.1）。终态由 :data:`TRANSITIONS` 里的空集表达，
#: 不另设 ``TERMINAL`` 常量 —— 两份"哪些是终态"的定义迟早不一致。
STATES = frozenset(
    {"proposed", "approved", "applied", "rejected", "expired", "apply_failed"}
)

#: 允许的迁移边。写成显式表而不是散落的 if：状态图的每一次改动都应该
#: 在这张表里看得见，且**非法迁移一律报错**，不静默忽略。
#:
#: ★ ``approved → approved`` 是**恢复边**，不是放宽：§10.1 要求 approved
#:   必须落盘，于是"approved 已落盘 → 进程被杀 → merge 没跑完"是一个
#:   真实存在的磁盘状态（正是那一节拼命要保住的那一刻）。没有这条边，
#:   之后 approve 要求 proposed、retry 要求 apply_failed，两条路都 422，
#:   提案永久卡死。恢复的做法是**重放 merge**：``collect`` 按 selector
#:   去重，重放是幂等的，不会写出第二条 locator。
TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"approved", "rejected", "expired"}),
    "approved": frozenset({"approved", "applied", "apply_failed"}),
    "apply_failed": frozenset({"approved"}),  # 人工重试
    "applied": frozenset(),
    "rejected": frozenset(),
    "expired": frozenset(),
}

#: ``decided_by`` 目前只有这一个合法值（§9.4）：无登录体系，
#: 将来接身份时这是唯一要改的地方。
DECIDERS = frozenset({"human"})


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def empty_proposals(page_key: str) -> dict:
    """没提过案的页面 → 空骨架，不是 404（与 ``read_locators`` 同一口径）。"""
    return {
        "page_key": page_key,
        "proposals_version": PROPOSALS_VERSION,
        "revision": 0,
        "saved_at": "",
        "items": [],
    }


# ---------------------------------------------------------------------------
# 读 / 写
# ---------------------------------------------------------------------------


def read_proposals(page_key: str) -> dict:
    """读该页全部提案。文件不存在 → 空骨架；损坏 → 404 且说清是哪一页。

    ★ ``UnicodeDecodeError`` 必须显式捕获：``read_text(encoding="utf-8")``
      遇非法字节抛的是 UnicodeDecodeError（MRO  ValueError → Exception），
      既不是 OSError 也不是 JSONDecodeError —— 漏掉它就是 500 而不是
      承诺的 404「数据损坏」。
    """
    path = layout.page_proposals(page_key)
    if not path.is_file():
        return empty_proposals(page_key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        # json.JSONDecodeError 是 ValueError 的子类，一并覆盖
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的提案数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"页面 {page_key} 的提案数据格式非法")
    data["page_key"] = page_key
    data.setdefault("proposals_version", PROPOSALS_VERSION)
    data.setdefault("revision", 0)
    data.setdefault("items", [])
    data.setdefault("saved_at", "")
    return data


def _write(page_key: str, data: dict) -> dict:
    """原子写：临时文件 + ``os.replace``（与 regions/locators 同构）。

    ``revision`` 从**当前文件**读出后递增，不从调用方给的 dict 里取 ——
    否则 ``_save_items`` 每次只传 ``{"items": ...}``，revision 会永远停在 1
    （§5.3 要求递增用于并发检测）。调用方必须持锁，这里的读改写才是一个
    临界区。

    ★ **绝不静默覆盖损坏文件**：曾经这里把坏 JSON 当作"新文件"，
      ``current_rev=0`` 后直接 ``os.replace``，原始内容永久丢失、
      revision 从 1 重新开始，而读侧对同一文件是 404「数据损坏」——
      读写两侧口径相反。现在统一走 :func:`read_proposals` 的校验口径：
      文件存在就先读，损坏则 404，不覆盖。§10.3 也要求损坏不能静默。
    """
    path = layout.page_proposals(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    current_rev = 0
    if path.is_file():
        # 与读侧同一口径：坏文件直接 404，不降级成"空文件"
        existing = read_proposals(page_key)
        try:
            current_rev = int(existing.get("revision") or 0)
        except (TypeError, ValueError):
            current_rev = 0
    data = {**data, "page_key": page_key, "proposals_version": PROPOSALS_VERSION}
    data["saved_at"] = _now()
    data["revision"] = current_rev + 1
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return data


def _save_items(page_key: str, items: list[dict]) -> dict:
    """把改过的 items 写回去（revision 自增）。**调用方必须已持锁**。"""
    return _write(page_key, {"items": items})


def _find(items: list[dict], proposal_id: str) -> dict | None:
    return next((i for i in items if i.get("id") == proposal_id), None)


def _new_id(page_key: str, trace_id: int, action_key: str, seq: int) -> str:
    """``a-`` 前缀：与 region ``r-`` / locator ``l-`` 一眼区分（§5.3）。

    ``seq`` 是**单调递增的条目序号**（不是数组下标），随 item 一起落盘：
    重新分析同一个 step 会产生一条**新**提案（这是有意的 —— 新模型 / 新证据
    应当留下新记录供对比），所以 id 里带上 seq 就不会撞。

    ★ 曾经这里写成 ``seq = len(items)`` 并声称"重复提交能被 _find 认出来"：
      下标恒新，那段检测是死代码。现在去掉伪去重，明确策略是"允许重复
      分析、每条独立留痕"，并用落盘的 ``seq`` 保证排序稳定。
    """
    raw = f"{page_key}|{trace_id}|{action_key}|{seq}".encode("utf-8")
    return "a-" + hashlib.sha1(raw).hexdigest()[:8]


# ---------------------------------------------------------------------------
# 创建（P2 的 analyze_step 会调它；这里先把契约定死）
# ---------------------------------------------------------------------------


def create_proposal(
    page_key: str,
    *,
    trace_id: int,
    action_key: str,
    archive_key: str,
    proposal: dict,
    verification: dict,
    model: str = "",
) -> dict:
    """落一条 ``proposed`` 提案，返回完整文件（含 ``items``）。

    ``proposal`` / ``verification`` 由 ``services_ai`` 组装并校验好；本函数
    **不重复校验形状**（那是 P2 的 pydantic 模型的职责），只做状态机的入口。
    """
    with page_lock(page_key):
        data = read_proposals(page_key)
        items = list(data.get("items") or [])
        # seq 单调递增：取现有最大 +1，而不是 len(items)（后者在条目被清理后
        # 会回退）。它同时是 list_proposals 的稳定排序键。
        seq = max((int(i.get("seq") or 0) for i in items), default=-1) + 1
        proposal_id = _new_id(page_key, trace_id, action_key, seq)
        if _find(items, proposal_id) is not None:
            raise _bad(f"提案 {proposal_id} 已存在（id 碰撞，请重试）")
        items.append(
            {
                "id": proposal_id,
                "seq": seq,
                "status": "proposed",
                "created_at": _now(),
                "created_by": "ai",
                "model": model,
                "trace_id": trace_id,
                "action_key": action_key,
                "archive_key": archive_key,
                "proposal": proposal,
                "verification": verification,
                "decided_by": None,
                "decided_at": None,
                "applied_locator_id": None,
                "failure_reason": None,
            }
        )
        data = _save_items(page_key, items)
        # ★ 必须把**新建那条**的 id 显式带出去。本函数允许同一 step 重复分析
        #   而留多条提案（见 ``_new_id`` 的说明），调用方若靠
        #   "按 action_key/archive_key 在 items 里找第一条" 反查，拿到的
        #   永远是最旧那条 —— 表现为"再点一次 AI 分析，界面结论没变"，
        #   而新提案其实已经落盘。这个字段是给调用方的唯一可靠出口。
        data["proposal_id"] = proposal_id
        return data


def _brief(item: dict) -> dict:
    """§9.3：「proposal 字段按需裁剪为 brief」。

    列表接口不该把 ``why`` / ``members[]`` / 完整 verification 全量吐给前端；
    审批列表只需要"是哪一步、什么结论、置信度、复核结果、能不能批"。
    详情走 :func:`get_proposal`，那里给全文。
    """
    out = {k: v for k, v in item.items() if k not in ("proposal", "verification")}
    p = item.get("proposal") or {}
    v = item.get("verification") or {}
    if not isinstance(p, dict):
        p = {}
    if not isinstance(v, dict):
        v = {}
    # ★ members_count 必须只在 members 真的是数组时才算：``len("abc")==3``
    #   会把畸形的字符串当成"3 项"，前端显示一个凭空的成员数。本函数不负责
    #   校验形状（那是 P2 pydantic 的事），但**展示层**不该把坏数据渲染成
    #   一个看似正常的值 —— 那比不显示更难发现。
    members = p.get("members")
    out["proposal"] = {
        "kind": p.get("kind"),
        "selector": p.get("selector"),
        "confidence": p.get("confidence"),
        "members_count": len(members) if isinstance(members, list) else 0,
    }
    out["verification"] = {
        # ★ evaluated 必须带上：kind=none / 无归档时 verification 是
        #   {"evaluated": False, "status": "unsupported"}，而前端只判
        #   status !== "hit" 会把「没做过复核」显示成「复核不一致」——
        #   那是"把没检查说成检查了"，比不显示更误导（D4 同一口径）。
        "evaluated": bool(v.get("evaluated")),
        "status": v.get("status"),
        "hits": v.get("hits"),
    }
    return out


def list_proposals(
    page_key: str, *, status: str = "", limit: int = 50
) -> dict:
    """``GET /api/ai/proposals`` 的数据面（§9.3）。

    ★ 倒序用 **``seq``**（落盘的单调序号）而不是 ``created_at``：
      ``_now()`` 是秒级精度，同一秒创建的多条 created_at 完全相同，
      稳定排序会把**最旧的排在最前** —— 与"新的先给审批人看"相反。

    并如实报 ``total`` / ``returned``：分页截断不能让人以为这就是全部。
    """
    data = read_proposals(page_key)
    items = list(data.get("items") or [])
    if status:
        if status not in STATES:
            raise _bad(f"status 非法：{status}（可选 {'/'.join(sorted(STATES))}）")
        items = [i for i in items if i.get("status") == status]
    total = len(items)
    items = sorted(
        items,
        key=lambda i: (int(i.get("seq") or 0), str(i.get("created_at") or "")),
        reverse=True,
    )
    items = [_brief(i) for i in items[: max(0, limit)]]
    return {
        "page_key": page_key,
        "total": total,
        "returned": len(items),
        "items": items,
        "limits": ["同一 page_key 的提案共一份；跨页请分别查"],
    }


def get_proposal(page_key: str, proposal_id: str) -> dict:
    data = read_proposals(page_key)
    item = _find(data.get("items") or [], proposal_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")
    return item


# ---------------------------------------------------------------------------
# 状态迁移
# ---------------------------------------------------------------------------


def _transition(item: dict, to: str, *, decided_by: str = "") -> None:
    """检查并施加一次迁移。非法迁移抛 422，**不静默忽略**。

    ★ **先校验全部、后改内存**：曾经是"先写 status 再校验 decided_by"，
      校验失败时内存里已被改成 approved，只因调用方紧接着抛异常、
      ``_save_items`` 没执行才没落盘 —— 很脆弱。现在任何失败都不会
      留下半改过的 item。
    """
    frm = str(item.get("status") or "")
    if frm not in STATES:
        raise _bad(f"提案 {item.get('id')} 的状态非法：{frm}")
    if to not in TRANSITIONS.get(frm, frozenset()):
        raise _bad(f"提案 {item.get('id')} 不能从 {frm} 转到 {to}")
    if decided_by and decided_by not in DECIDERS:
        raise _bad(f"decided_by 非法：{decided_by}（目前只有 'human'）")
    item["status"] = to
    if decided_by:
        item["decided_by"] = decided_by
        item["decided_at"] = _now()


def reject_proposal(page_key: str, proposal_id: str, *, decided_by: str = "human") -> dict:
    """``rejected`` 终态：``locators`` 一行都不动（§13 验收）。"""
    with page_lock(page_key):
        items = list(read_proposals(page_key).get("items") or [])
        item = _find(items, proposal_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")
        _transition(item, "rejected", decided_by=decided_by)
        _save_items(page_key, items)
        return item


def expire_proposal(page_key: str, proposal_id: str) -> dict:
    """源归档被删 / 超保留期 → ``expired`` 终态（§10.1 状态图）。"""
    with page_lock(page_key):
        items = list(read_proposals(page_key).get("items") or [])
        item = _find(items, proposal_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")
        _transition(item, "expired")
        _save_items(page_key, items)
        return item


def expire_for_archive(page_key: str, archive_key: str) -> int:
    """把该页里**指向某个已删归档**的待审批提案标成 ``expired``，返回条数。

    ★ 这是 ``expired`` 这个终态唯一的**生产**入口。没有它的话：
      ``_transition`` 里 ``proposed → expired`` 这条边永远走不到，归档被删
      之后那些提案仍显示"待审批"、仍可被批准，而 merge 不做归档存在性
      校验（``collect`` 也不校验），会写出一条 ``observed_in`` 指向不存在
      归档的 locator，状态还显示"已应用" —— 用户看到成功，实际是脏数据。

    ★ 只动 ``proposed``：``applied`` / ``rejected`` / ``expired`` 是终态，
      历史记录不该因为归档被删而改写；``approved`` / ``apply_failed`` 说明
      人已经决定过，保留其可重试/可诊断的原貌（重试时归档缺失会得到
      ``apply_failed``，那也是如实结果）。
    """
    with page_lock(page_key):
        data = read_proposals(page_key)
        items = list(data.get("items") or [])
        hit = 0
        for item in items:
            if item.get("archive_key") != archive_key:
                continue
            if item.get("status") != "proposed":
                continue
            item["status"] = "expired"
            item["decided_by"] = None
            item["decided_at"] = _now()
            item["failure_reason"] = f"expired｜archive_key={archive_key}｜源归档已删除"
            hit += 1
        if hit:
            _save_items(page_key, items)
        return hit


def retry_proposal(page_key: str, proposal_id: str) -> dict:
    """``apply_failed`` / ``approved`` → 重新 merge（§10.1 的人工重试与恢复）。

    接受 ``approved`` 起点是**恢复路径**：进程崩在"approved 已落盘、
    merge 未完成"时（§10.1 拼命要保住的那一刻），磁盘上就是 approved，
    人点"重试"应当能继续，而不是 422 卡死。
    """
    with page_lock(page_key):
        items = list(read_proposals(page_key).get("items") or [])
        item = _find(items, proposal_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")
        frm = str(item.get("status") or "")
        if frm not in ("apply_failed", "approved"):
            raise _bad(f"提案 {proposal_id} 当前是 {frm}，不能重试（需 apply_failed / approved）")
        if frm == "apply_failed":
            _transition(item, "approved")
        # 起点已是 approved：跳过迁移，直接重放 merge（approved → approved）
        item["failure_reason"] = None
        # ① approved 落盘（崩了也能看见"已重新发起"）
        _save_items(page_key, items)
        return _finish_merge(page_key, items, item, decided_by="human")


def _finish_merge(
    page_key: str, items: list[dict], item: dict, *, decided_by: str
) -> dict:
    """跑 merge + **把终态落盘也纳入兜底**，供 approve / retry 共用。

    ★ 第二次 ``_save_items`` 曾经裸在 try 之外：磁盘满 / 权限错时它会
      抛 500，且状态停在 approved —— 正是 §9.4 要避免的"传输故障"式
      报错。现在终态写失败也转成 ``apply_failed`` 返回（HTTP 200），
      并尽力再写一次；实在写不进去就如实告诉调用方"终态未持久化"。
    """
    try:
        result = _merge_approved(page_key, item, decided_by=decided_by)
    except Exception as exc:  # noqa: BLE001
        # ★ 最后一道兜底：``_merge_approved`` 内部已全兜底，但 ``_failure``
        #   走 ``_transition`` 仍可能因状态异常抛 422；任何漏网的异常都不该
        #   变成 5xx（§9.4）。落一个 apply_failed，让磁盘停留在可恢复状态。
        _failure(item, "write_conflict",
                 str(item.get("archive_key") or ""),
                 f"merge 异常（{type(exc).__name__}）")
        result = {"item": item, "locator": None}
    try:
        _save_items(page_key, items)
    except Exception as exc:  # noqa: BLE001
        # 终态没落盘：磁盘状态仍是 approved，下次 approve / retry 能恢复重放。
        # 不抛异常（§9.4），但在 failure_reason 里说清"终态未持久化"。
        if item.get("status") == "applied":
            item["status"] = "apply_failed"
            item["failure_reason"] = (
                f"write_conflict｜archive_key={item.get('archive_key') or ''}"
                f"｜终态未持久化（{type(exc).__name__}），可重试"
            )
            result["locator"] = None
            result.pop("region", None)
    return result


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------


def _fallback_region(page_key: str) -> dict | None:
    """找一个 ``kind="block"`` 的兜底块（§10.2）。

    ★ 方案说"由 merge 时按目标元素落在哪个块确定"，但 §7.2 已实测：
      **冻结视图的元素键里没有 rect / bbox**，服务端拿不到元素几何，
      因此"落在哪个块"在一期无法计算。落不进任何块时按 §10.2 归到
      ``kind="block"`` 的兜底块，并在 note 里写 ``region_assigned="fallback"``。

    一个 ``block`` 都没有时返回 ``None`` → ``apply_failed(region_missing)``。
    """
    regions = services_regions.read_regions(page_key).get("regions") or []
    return next((r for r in regions if r.get("kind") == "block"), None)


def _items_from_proposal(proposal: dict) -> list[dict]:
    """把 §5.2 的 proposal 摊成 ``collect`` 的 ``items``（**不含 region**）。

    - ``single``：一条 selector
    - ``multi``：``members[]`` 逐条（``container`` 是共同父容器，不是一条定位，
      不单独写成 locator —— 它是"这一组在哪"的说明，不是"点的是哪个"）
    - ``none``：**空列表**。答不出来的提案不该产生任何 locator；
      审批人批准它也没有可写的东西，这是契约的一部分。
    - ``region``：走 :func:`_merge_region` 写 ``regions/2``，不进这里（§2）。
    """
    kind = proposal.get("kind")
    if kind == "none":
        return []
    if kind == "multi":
        members = proposal.get("members") or []
        if not isinstance(members, list):
            raise ValueError("kind=multi 的 members 必须是数组")
        out = []
        for m in members:
            if not isinstance(m, dict):
                raise ValueError("kind=multi 的 members[] 必须是对象")
            sel = str(m.get("selector") or "").strip()
            if sel:
                out.append({"selector": sel, "tag": "",
                            "text": str(m.get("text") or "")[:200]})
        return out
    sel = str(proposal.get("selector") or "").strip()
    return [{"selector": sel, "tag": "", "text": ""}] if sel else []


def _merge_region(
    page_key: str, item: dict, proposal: dict, archive_key: str, proposal_id: str
) -> tuple[str, dict]:
    """把 ``kind=region`` 的提案写进 ``regions/2``（§2 表格的正确落点）。

    ★ 与 locator 路径分开：region 是「一块区域（容器本身）」，落到页面级
      ``regions/2``；不该在 ``locators/2`` 里造一条"点的是哪个元素"的定位。
      （2026-11-13 之前的实现按 §10.2 一律走 collect，是按 single 处理了
      region，与本函数互为修正；取舍记录在文档 §10.2。）

    ★ **安全追加**：``save_regions`` 是"整体替换块集合"，只传新块会把人
      标好的旧块算进 ``removed`` 并触发 ``orphan_regions``。所以这里先读出
      全部现有块、连同新块一起传回去，``removed`` 恒为空。

    ★ **不编造几何**：AI 给不出 bbox（§7.2 实测冻结视图元素无 rect），
      新块不带 ``box``。``_clean_region`` 在 ``box_raw is None`` 时不为本
      归档写框，只保留该块其它归档已有的框 —— 这正好是 regions/2 里
      「这一屏没标过框」的合法状态，不是残缺数据。

    ★ **幂等**：块 id 由 ``proposal_id`` 派生，重放 merge（approved 恢复边）
      时若已存在就复用，不重复添加。

    返回 ``(region_id, region_dict)``；失败抛异常，由 ``_merge_approved``
    的兜底统一转 ``apply_failed``。
    """
    from traceview.api import services_materialize

    container = str(proposal.get("container") or "").strip()
    if not container:
        raise ValueError("kind=region 缺 container（区域容器 selector）")

    region_id = "r-ai-" + proposal_id.removeprefix("a-")
    existing = services_regions.read_regions(page_key).get("regions") or []
    if any(str(r.get("id") or "") == region_id for r in existing):
        hit = next(r for r in existing if str(r.get("id") or "") == region_id)
        return region_id, hit

    # viewport 只用于 _clean_region 的参数校验（本块不带 box），从归档
    # manifest 取；拿不到就用合法缺省，不编造一个"这一屏的框"。
    manifest = None
    try:
        manifest = services_materialize.read_manifest(archive_key)
    except Exception:  # noqa: BLE001
        pass
    vw = int((manifest or {}).get("viewport_w") or 1000)
    vh = int((manifest or {}).get("viewport_h") or 800)
    viewport = {"w": max(100, min(vw, 20000)), "h": max(100, min(vh, 20000))}

    payload_regions = [
        {
            "id": str(r.get("id") or ""),
            "name": str(r.get("name") or ""),
            "kind": str(r.get("kind") or "block"),
            "signature": str(r.get("signature") or ""),
            "sel": str(r.get("sel") or ""),
        }
        for r in existing
    ]
    payload_regions.append({
        "id": region_id,
        "name": f"AI 区域 {proposal_id}",
        "kind": "block",
        "signature": f"{container}|block",
        "sel": container,
        # ★ 刻意不给 box：见 docstring
    })

    result = services_regions.save_regions(page_key, {
        "archive_key": archive_key,
        "viewport": viewport,
        "source": "manual",
        "regions": payload_regions,
    })
    hit = next((r for r in result.get("regions") or []
                if str(r.get("id") or "") == region_id), None)
    if hit is None:
        raise RuntimeError("save_regions 后找不到新建的区域")
    return region_id, hit


def _failure(item: dict, kind: str, archive_key: str, detail: str) -> None:
    """写 ``apply_failed``：给人看的话，不写堆栈（§10.3）。

    走 :func:`_transition` 而不是直接赋值：``approved → apply_failed`` 是
    状态图里的合法边，让非法迁移在这里也拦得住。

    ★ 兼容**恢复重放**：若 item 已经是 ``apply_failed``（上一次 merge 也
      失败了）而这次又失败，允许就地更新原因（``apply_failed →
      apply_failed``）。否则第二次兜底会自己抛 422，把"失败"变成"500"。
    """
    if item.get("status") == "apply_failed":
        item["status"] = "apply_failed"
    else:
        _transition(item, "apply_failed")
    item["failure_reason"] = f"{kind}｜archive_key={archive_key}｜{detail}"


def _merge_locator(
    page_key: str, item: dict, proposal: dict, proposal_id: str,
    archive_key: str, decided_by: str,
) -> dict | None:
    """``single`` / ``multi`` / ``none`` 的 merge：走 ``collect``（§10.2）。

    返回刚写入/更新的那条 locator（供 §9.4 的 ``applied_locator_id``），
    失败调 :func:`_failure` 并返回 ``None``。异常由 ``_merge_approved``
    的兜底统一转成 ``apply_failed``，这里不自己吞。
    """
    to_collect = _items_from_proposal(proposal)
    if not to_collect:
        _failure(item, "locator_gone", archive_key,
                 "proposal 没有可写入的 selector（kind=none）")
        return None
    region = _fallback_region(page_key)
    if region is None:
        _failure(item, "region_missing", archive_key,
                 "该页没有 kind=block 的兜底块")
        return None

    result = services_locators.collect(
        page_key,
        str(region["id"]),
        {"items": to_collect},
        archive_key=archive_key,
        actor="ai",
        proposal_id=proposal_id,
        decided_by=decided_by,
        decided_at=str(item.get("decided_at") or _now()),
        # §10.2：兜底块标记写进 note（只补空 note，不覆盖人填的）。
        fallback_note="region_assigned=fallback",
    )
    locators = result.get("locators") or []
    first_sel = to_collect[0]["selector"]
    applied = next(
        (loc for loc in locators if loc.get("selector") == first_sel), None
    )
    if applied is None:
        _failure(item, "locator_gone", archive_key,
                 "merge 后找不到写入的 locator")
        return None
    _transition(item, "applied")
    item["applied_locator_id"] = applied.get("id")
    item["failure_reason"] = None
    return dict(applied)


def _merge_approved(page_key: str, item: dict, *, decided_by: str) -> dict:
    """``approved`` 之后的 merge 主体。**调用方必须已持锁、且已落盘 approved**。

    抽出来是为了让 :func:`retry_proposal` / 恢复重放共用同一段实现 ——
    复制第二份 merge 逻辑迟早会让几条路的行为分叉。

    ★ **按 kind 分流**（§2 表格）：
      - ``region`` → ``regions/2``（一块区域，容器本身）
      - ``single`` / ``multi`` / ``none`` → ``locators/2``（经 collect）

    ★ **整个函数不向外抛异常**：准备阶段也在 try 里。损坏的
      ``regions.json`` 会冒成 HTTP 404、畸形 proposal 会冒 AttributeError，
      而 §9.4 要求失败时 HTTP 仍是 200、§10.3 要求损坏不能静默。
    """
    proposal_id = str(item.get("id") or "")
    archive_key = str(item.get("archive_key") or "")
    locator: dict | None = None
    region_payload: dict | None = None

    try:
        proposal = item.get("proposal") or {}
        if proposal.get("kind") == "region":
            # §2：region 落到页面级 regions/2，不在 locators/2 造一条定位。
            rid, region_payload = _merge_region(
                page_key, item, proposal, archive_key, proposal_id)
            _transition(item, "applied")
            item["applied_region_id"] = rid
            item["applied_locator_id"] = None
            item["failure_reason"] = None
        else:
            locator = _merge_locator(
                page_key, item, proposal, proposal_id, archive_key, decided_by)
    except HTTPException as exc:
        # 404 = 块/页面没了；422 = 数据形状或限值不合法。分开报，
        # 别把"校验没过"说成"文件坏了"。
        if exc.status_code == 404:
            kind, detail = "region_missing", str(exc.detail)
        elif exc.status_code == 422:
            kind, detail = "invalid_proposal", str(exc.detail)
        else:
            kind, detail = "write_conflict", str(exc.detail)
        _failure(item, kind, archive_key, detail)
    except (AttributeError, TypeError, ValueError) as exc:
        _failure(item, "invalid_proposal", archive_key,
                 f"proposal 形状非法：{exc}")
    except Exception:  # noqa: BLE001
        _failure(item, "write_conflict", archive_key, "merge 写入失败")

    out: dict = {"item": item, "locator": locator}
    if region_payload is not None:
        out["region"] = region_payload
    return out


def approve_proposal(
    page_key: str, proposal_id: str, *, decided_by: str = "human"
) -> dict:
    """批准 → merge 进资产库。返回 ``{"item": ..., "locator": ...}``（§9.4）。

    ★ 按 kind 分流（§2 表格）：``region`` → ``regions/2``（响应里带
      ``region``、``locator`` 为 null、item 上记 ``applied_region_id``）；
      其余 → ``locators/2``（``applied_locator_id``）。
      §9.4 的响应形状保持兼容，只是 region 那条路径不再伪造一条定位。

    ★ 三次落盘（§10.1）：``approved`` 先落盘 → merge → ``applied`` /
      ``apply_failed`` 再落盘。全程持 ``page_lock``，``collect`` /
      ``save_regions`` 内部重入同一把 RLock。

    ★ locator 路径只走 ``services_locators.collect(...)`` 这一条**既有写入
      路径**（§10.2），不新写一套。三条规则（按 selector 去重 / 只补事实 /
      同 selector 换块）自动继承。region 路径走 ``services_regions.save_regions``，
      但会把现有块一起传回去，避免"整体替换"误删人标好的块。

    ★ 失败不抛 HTTP 5xx：返回 ``status="apply_failed"`` + ``failure_reason``，
      HTTP 层仍是 200（§9.4）。
    """
    with page_lock(page_key):
        items = list(read_proposals(page_key).get("items") or [])
        item = _find(items, proposal_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")

        frm = str(item.get("status") or "")
        if frm == "approved":
            # ★ 恢复重放：上一次 approved 已落盘但 merge 没跑完（进程被杀）。
            #   跳过迁移、直接重放；collect 按 selector 去重，重放幂等。
            #   没有这条边，这个被 §10.1 特意保住的状态会永久卡死。
            decided_by = str(item.get("decided_by") or decided_by)
        else:
            _transition(item, "approved", decided_by=decided_by)

        # ① approved 必须先落盘 —— 崩在这一步之后也能看见"人已经点过同意"
        _save_items(page_key, items)
        # ② merge + 终态落盘（终态写失败也纳入兜底）
        return _finish_merge(page_key, items, item, decided_by=decided_by)


__all__ = [
    "PROPOSALS_VERSION",
    "STATES",
    "TRANSITIONS",
    "DECIDERS",
    "empty_proposals",
    "read_proposals",
    "create_proposal",
    "list_proposals",
    "get_proposal",
    "reject_proposal",
    "expire_proposal",
    "retry_proposal",
    "approve_proposal",
]
