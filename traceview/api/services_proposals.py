"""AI 定位提案（``pages/{page_key}/proposals.json``，``proposals/1``）。

这一层做什么
============

AI 的输出**不是一段文字，是一次「写入提案」**（``docs/ai-locator-plan.md`` §1.1）。
所以本模块只负责四件事：读、写、状态迁移、把批准的提案 merge 进 ``locators/2``。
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

#: 状态机的 6 个态（§10.1）。终态不允许再迁移，``apply_failed`` 是唯一
#: 允许"人工重试 → approved"的非终态异常出口。
STATES = frozenset(
    {"proposed", "approved", "applied", "rejected", "expired", "apply_failed"}
)
TERMINAL = frozenset({"applied", "rejected", "expired"})

#: 允许的迁移边。写成显式表而不是散落的 if：状态图的每一次改动都应该
#: 在这张表里看得见，且**非法迁移一律报错**，不静默忽略。
TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"approved", "rejected", "expired"}),
    "approved": frozenset({"applied", "apply_failed"}),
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
    """读该页全部提案。文件不存在 → 空骨架；损坏 → 404 且说清是哪一页。"""
    path = layout.page_proposals(page_key)
    if not path.is_file():
        return empty_proposals(page_key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的提案数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"页面 {page_key} 的提案数据格式非法")
    data["page_key"] = page_key
    data.setdefault("proposals_version", PROPOSALS_VERSION)
    data.setdefault("revision", 0)
    data.setdefault("items", [])
    return data


def _write(page_key: str, data: dict) -> dict:
    """原子写：临时文件 + ``os.replace``（与 regions/locators 同构）。

    ``revision`` 从**当前文件**读出后递增，不从调用方给的 dict 里取 ——
    否则 ``_save_items`` 每次只传 ``{"items": ...}``，revision 会永远停在 1
    （§5.3 要求递增用于并发检测）。调用方必须持锁，这里的读改写才是一个
    临界区。
    """
    path = layout.page_proposals(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    current_rev = 0
    if path.is_file():
        try:
            current_rev = int(
                json.loads(path.read_text(encoding="utf-8")).get("revision") or 0
            )
        except (OSError, ValueError, json.JSONDecodeError):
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

    用内容哈希而不是随机数：同一页面、同一 step、同一序号必然得到同一 id，
    让"重复提交"在写文件之前就能被 ``_find`` 认出来。
    """
    raw = f"{page_key}|{trace_id}|{action_key}|{seq}".encode("utf-8")
    return "a-" + hashlib.sha1(raw).hexdigest()[:6]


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
        proposal_id = _new_id(page_key, trace_id, action_key, len(items))
        if _find(items, proposal_id) is not None:
            raise _bad(f"提案 {proposal_id} 已存在（重复提交）")
        items.append(
            {
                "id": proposal_id,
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
        return _save_items(page_key, items)


def list_proposals(
    page_key: str, *, status: str = "", limit: int = 50
) -> dict:
    """``GET /api/ai/proposals`` 的数据面（§9.3）。

    按 ``created_at`` **倒序**（新的先给审批人看），并如实报 ``total`` /
    ``returned``：分页截断不能让人以为这就是全部。
    """
    data = read_proposals(page_key)
    items = list(data.get("items") or [])
    if status:
        if status not in STATES:
            raise _bad(f"status 非法：{status}（可选 {'/'.join(sorted(STATES))}）")
        items = [i for i in items if i.get("status") == status]
    total = len(items)
    items = sorted(items, key=lambda i: str(i.get("created_at") or ""), reverse=True)
    items = items[: max(0, limit)]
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
    """检查并施加一次迁移。非法迁移抛 422，**不静默忽略**。"""
    frm = str(item.get("status") or "")
    if frm not in STATES:
        raise _bad(f"提案 {item.get('id')} 的状态非法：{frm}")
    if to not in TRANSITIONS.get(frm, frozenset()):
        raise _bad(f"提案 {item.get('id')} 不能从 {frm} 转到 {to}")
    item["status"] = to
    if decided_by:
        if decided_by not in DECIDERS:
            raise _bad(f"decided_by 非法：{decided_by}（目前只有 'human'）")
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


def retry_proposal(page_key: str, proposal_id: str) -> dict:
    """``apply_failed`` → ``approved`` → 重新 merge（§10.1 的人工重试）。

    ★ 不能"只把状态拨回 approved 然后让调用方再调一次 ``approve_proposal``"：
      ``approve`` 的第一步是 ``_transition(→ approved)``，而 ``approved``
      不能转到自己，那条路必然 422。所以重试必须自己走完 merge ——
      与 :func:`_merge_approved` 共用同一段实现，不复制第二次。
    """
    with page_lock(page_key):
        items = list(read_proposals(page_key).get("items") or [])
        item = _find(items, proposal_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")
        _transition(item, "approved")
        item["failure_reason"] = None
        # ① approved 落盘（与 approve 一样，崩了也能看见"已重新发起"）
        _save_items(page_key, items)
        result = _merge_approved(page_key, item, decided_by="human")
        # ② 终态落盘
        _save_items(page_key, items)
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
    """把 §5.2 的 proposal 摊成 ``collect`` 的 ``items``。

    - ``single`` / ``region``：一条 selector
    - ``multi``：``members[]`` 逐条（``container`` 是共同父容器，不是一条定位，
      不单独写成 locator —— 它是"这一组在哪"的说明，不是"点的是哪个"）
    - ``none``：**空列表**。答不出来的提案不该产生任何 locator；
      审批人批准它也没有可写的东西，这是契约的一部分。
    """
    kind = proposal.get("kind")
    if kind == "none":
        return []
    if kind == "multi":
        return [
            {
                "selector": str(m.get("selector") or "").strip(),
                "tag": "",
                "text": str(m.get("text") or "")[:200],
            }
            for m in (proposal.get("members") or [])
            if str(m.get("selector") or "").strip()
        ]
    sel = str(proposal.get("selector") or "").strip()
    return [{"selector": sel, "tag": "", "text": ""}] if sel else []


def _failure(item: dict, kind: str, archive_key: str, detail: str) -> None:
    """写 ``apply_failed``：给人看的话，不写堆栈（§10.3）。

    走 :func:`_transition` 而不是直接赋值：``approved → apply_failed`` 是
    状态图里的合法边，让非法迁移在这里也拦得住。
    """
    _transition(item, "apply_failed")
    item["failure_reason"] = f"{kind}｜archive_key={archive_key}｜{detail}"


def _merge_approved(page_key: str, item: dict, *, decided_by: str) -> dict:
    """``approved`` 之后的 merge 主体。**调用方必须已持锁、且已落盘 approved**。

    抽出来是为了让 :func:`retry_proposal` 共用同一段实现 —— 复制第二份
    merge 逻辑迟早会让两条路的行为分叉（尤其"失败时不抛异常"这条）。
    """
    proposal_id = str(item.get("id") or "")
    archive_key = str(item.get("archive_key") or "")
    proposal = item.get("proposal") or {}
    to_collect = _items_from_proposal(proposal)
    region = _fallback_region(page_key)
    locator: dict | None = None

    if region is None:
        _failure(item, "region_missing", archive_key, "该页没有 kind=block 的兜底块")
    elif not to_collect:
        _failure(
            item, "locator_gone", archive_key,
            "proposal 没有可写入的 selector（kind=none）",
        )
    else:
        try:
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
            # 找到刚写入/更新的那条 locator：按 selector 反查（collect
            # 的返回里没有 id 列，而 §9.4 要给出 applied_locator_id）。
            locators = result.get("locators") or []
            first_sel = to_collect[0]["selector"]
            applied = next(
                (loc for loc in locators if loc.get("selector") == first_sel), None
            )
            if applied is None:
                _failure(item, "locator_gone", archive_key, "merge 后找不到写入的 locator")
            else:
                _transition(item, "applied")
                item["applied_locator_id"] = applied.get("id")
                item["failure_reason"] = None
                locator = dict(applied)
        except HTTPException as exc:
            # 块被删、页面文件损坏 → 说清类型，不写堆栈
            kind = "region_missing" if exc.status_code == 404 else "write_conflict"
            _failure(item, kind, archive_key, str(exc.detail))
        except Exception:  # noqa: BLE001
            _failure(item, "write_conflict", archive_key, "merge 写入失败")

    return {
        "item": item,
        "locator": locator,
    }


def approve_proposal(
    page_key: str, proposal_id: str, *, decided_by: str = "human"
) -> dict:
    """批准 → merge 进 ``locators/2``。返回 ``{"item": ..., "locator": ...}``（§9.4）。

    ★ 三次落盘（§10.1）：``approved`` 先落盘 → merge → ``applied`` /
      ``apply_failed`` 再落盘。全程持 ``page_lock``，``collect`` 内部重入。

    ★ merge 只走 ``services_locators.collect(...)`` 这一条**既有写入路径**
      （§10.2），不新写一套。三条规则（按 selector 去重 / 只补事实 /
      同 selector 换块）自动继承。

    ★ 失败不抛 HTTP 5xx：返回 ``status="apply_failed"`` + ``failure_reason``，
      HTTP 层仍是 200（§9.4）。
    """
    with page_lock(page_key):
        items = list(read_proposals(page_key).get("items") or [])
        item = _find(items, proposal_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"提案 {proposal_id} 不存在")
        _transition(item, "approved", decided_by=decided_by)

        # ① approved 必须先落盘 —— 崩在这一步之后也能看见"人已经点过同意"
        _save_items(page_key, items)

        result = _merge_approved(page_key, item, decided_by=decided_by)

        # ② 终态落盘
        _save_items(page_key, items)
        return result


__all__ = [
    "PROPOSALS_VERSION",
    "STATES",
    "TERMINAL",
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
