"""AI 提案（``proposals/1``）：状态机 6 态、merge 语义、老数据兼容。

§12 P1-1 / P1-2 与 §13 的 proposal 用例。重点盯三件事：

1. **状态属于 proposal，不属于 locator** —— approve 之后 ``actor=="ai"``
   且 ``proposal_id`` 对得上，但 locators/2 里没有 ``status`` 字段。
2. **``approved`` 必须落盘**（§10.1）—— 用 monkeypatch 让 merge 中途抛异常，
   检查文件里留下的是 ``apply_failed`` 而不是"提案消失"。
3. **老数据（无三来源字段）读取不报错**，普通采集不产生这些 key。
"""
from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from traceview.api import services_locators, services_proposals, services_regions
from traceview.api.locks import reset_locks
from traceview.store import layout

PAGE_KEY = "p000000000000000a"
ARCHIVE_KEY = "aaaa1111aaaa1111"


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    reset_locks()
    yield tmp_path / "data"
    settings.reset_settings()
    reset_locks()


def _seed_page(*, with_block: bool = True) -> None:
    """一页 + 一个 kind=block 的兜底块 + 该归档的几何。"""
    layout.page_regions(PAGE_KEY).parent.mkdir(parents=True, exist_ok=True)
    regions = (
        [{"id": "r-block", "name": "兜底", "kind": "block", "signature": "s1", "sel": "#a",
          "boxes": {ARCHIVE_KEY: {"x": 0, "y": 0, "w": 100, "h": 100,
                                  "viewport": {"w": 1000, "h": 800}}}}]
        if with_block else []
    )
    layout.page_regions(PAGE_KEY).write_text(
        json.dumps({"page_key": PAGE_KEY, "regions_version": "regions/2", "revision": 1,
                    "saved_at": "2026-01-01T00:00:00Z", "source": "manual",
                    "regions": regions}, ensure_ascii=False),
        encoding="utf-8",
    )


def _proposal(kind: str = "single", selector: str = "#btn", **kw) -> dict:
    p = {
        "kind": kind, "selector": selector, "members": [], "container": "",
        "confidence": 0.8, "why": "after 帧里唯一命中", "unknown": [],
    }
    p.update(kw)
    return p


def _create(kind: str = "single", selector: str = "#btn", **kw) -> dict:
    return services_proposals.create_proposal(
        PAGE_KEY, trace_id=3, action_key="call@21", archive_key=ARCHIVE_KEY,
        proposal=_proposal(kind, selector, **kw),
        verification={"evaluated": True, "status": "hit", "hits": 1,
                      "members_checked": 0},
        model="claude-sonnet-4-20250514",
    )


def _item(proposal_id: str) -> dict:
    return services_proposals.get_proposal(PAGE_KEY, proposal_id)


# ---------------------------------------------------------------------------
# P1-2：ACTORS / 来源字段 / 老数据
# ---------------------------------------------------------------------------


def test_actors_contains_ai(data_root):
    assert "ai" in services_locators.ACTORS
    assert services_locators._clean_actor("ai") == "ai"          # noqa: SLF001
    assert services_locators._clean_actor("robot") == "human"    # noqa: SLF001 未知降级


def test_normal_collect_writes_no_source_fields(data_root):
    """缺省不写：普通采集产生的 locator 里根本不出现三个来源 key。"""
    _seed_page()
    services_locators.collect(
        PAGE_KEY, "r-block", {"items": [{"selector": "#human", "tag": "span", "text": "h"}]},
        archive_key=ARCHIVE_KEY,
    )
    loc = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert loc["actor"] == "human"
    assert not ({"proposal_id", "decided_by", "decided_at"} & set(loc))


def test_old_locator_without_source_fields_still_reads(data_root):
    """老数据（手写文件、无三字段）读取不报错 —— P1-2 验收。"""
    layout.page_locators(PAGE_KEY).parent.mkdir(parents=True, exist_ok=True)
    layout.page_locators(PAGE_KEY).write_text(
        json.dumps({"page_key": PAGE_KEY, "locators_version": "locators/2",
                    "saved_at": "2026-01-01T00:00:00Z",
                    "locators": [{"id": "l1-old", "selector": "#old", "name": "人起的"}]},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    locs = services_locators.read_locators(PAGE_KEY)["locators"]
    assert locs[0]["id"] == "l1-old"
    assert "proposal_id" not in locs[0]


# ---------------------------------------------------------------------------
# 创建 / 读取
# ---------------------------------------------------------------------------


def test_create_proposal_shape_and_prefix(data_root):
    data = _create()
    assert data["proposals_version"] == "proposals/1"
    assert data["revision"] == 1
    item = data["items"][0]
    assert item["id"].startswith("a-")
    assert item["status"] == "proposed"
    assert item["created_by"] == "ai"
    assert item["model"] == "claude-sonnet-4-20250514"
    assert item["decided_by"] is None
    assert item["applied_locator_id"] is None


def test_revision_increments_across_writes(data_root):
    """§5.3：revision 递增，不能永远停在 1。"""
    pid = _create()["items"][0]["id"]
    services_proposals.reject_proposal(PAGE_KEY, pid)
    assert services_proposals.read_proposals(PAGE_KEY)["revision"] == 2


def test_read_empty_proposals_is_skeleton(data_root):
    data = services_proposals.read_proposals(PAGE_KEY)
    assert data["items"] == [] and data["revision"] == 0


def test_list_proposals_filters_and_reports_total(data_root):
    _create()
    pid2 = _create()["items"][1]["id"]
    services_proposals.reject_proposal(PAGE_KEY, pid2)

    all_ = services_proposals.list_proposals(PAGE_KEY)
    assert all_["total"] == 2 and all_["returned"] == 2
    assert "同一 page_key" in all_["limits"][0]

    proposed = services_proposals.list_proposals(PAGE_KEY, status="proposed")
    assert proposed["total"] == 1
    assert proposed["items"][0]["status"] == "proposed"

    limited = services_proposals.list_proposals(PAGE_KEY, limit=1)
    assert limited["total"] == 2 and limited["returned"] == 1

    with pytest.raises(HTTPException) as exc:
        services_proposals.list_proposals(PAGE_KEY, status="nonsense")
    assert exc.value.status_code == 422


# ---------------------------------------------------------------------------
# 状态机
# ---------------------------------------------------------------------------


def test_reject_leaves_locators_untouched(data_root):
    """§13：reject → locators 不变、状态 rejected。"""
    _seed_page()
    pid = _create()["items"][0]["id"]
    item = services_proposals.reject_proposal(PAGE_KEY, pid)
    assert item["status"] == "rejected"
    assert services_locators.read_locators(PAGE_KEY)["locators"] == []


def test_illegal_transition_is_rejected(data_root):
    """终态不能再迁移；非法边不静默忽略。"""
    _seed_page()
    pid = _create()["items"][0]["id"]
    services_proposals.reject_proposal(PAGE_KEY, pid)
    with pytest.raises(HTTPException) as exc:
        services_proposals.approve_proposal(PAGE_KEY, pid)
    assert exc.value.status_code == 422
    assert "不能从 rejected 转到 approved" in exc.value.detail


def test_expire_and_terminal_states(data_root):
    pid = _create()["items"][0]["id"]
    assert services_proposals.expire_proposal(PAGE_KEY, pid)["status"] == "expired"


def test_decided_by_only_human(data_root):
    _seed_page()
    pid = _create()["items"][0]["id"]
    with pytest.raises(HTTPException) as exc:
        services_proposals.approve_proposal(PAGE_KEY, pid, decided_by="robot")
    assert exc.value.status_code == 422
    assert "decided_by" in exc.value.detail


def test_unknown_proposal_is_404(data_root):
    with pytest.raises(HTTPException) as exc:
        services_proposals.approve_proposal(PAGE_KEY, "a-nope")
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# approve → merge
# ---------------------------------------------------------------------------


def test_approve_merges_locator_with_ai_origin(data_root):
    """P1-1 验收：approve 后 locator 出现且 actor=="ai"。"""
    _seed_page()
    pid = _create()["items"][0]["id"]

    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    assert out["item"]["applied_locator_id"]
    assert out["locator"]["selector"] == "#btn"

    loc = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert loc["actor"] == "ai"
    assert loc["proposal_id"] == pid
    assert loc["decided_by"] == "human"
    assert loc["decided_at"]
    assert loc["note"] == "region_assigned=fallback"   # §10.2 兜底标记
    assert "status" not in loc                        # D2：状态不住在 locator 上


def test_approved_state_is_persisted_before_merge(data_root, monkeypatch):
    """§10.1：approved 必须先落盘 —— merge 崩了也不能让提案消失。"""
    _seed_page()
    pid = _create()["items"][0]["id"]

    import traceview.api.services_proposals as sp

    def boom(*a, **kw):
        raise RuntimeError("merge 崩了")

    monkeypatch.setattr(sp, "_merge_approved", boom)

    with pytest.raises(RuntimeError):
        services_proposals.approve_proposal(PAGE_KEY, pid)

    # 崩在 merge 里，磁盘上必须留着"人已经点过同意"那一刻
    item = _item(pid)
    assert item["status"] == "approved"
    assert item["decided_by"] == "human"


def test_apply_failed_when_no_fallback_block(data_root):
    """§10.3：没有兜底块 → apply_failed + 可读原因，不抛 5xx。"""
    _seed_page(with_block=False)
    pid = _create()["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert out["locator"] is None
    reason = out["item"]["failure_reason"]
    assert "region_missing" in reason
    assert ARCHIVE_KEY in reason
    assert "Traceback" not in reason and "boom" not in reason


def test_apply_failed_on_kind_none(data_root):
    """kind=none 没有可写 selector → 不产生 locator。"""
    _seed_page()
    pid = _create(kind="none", selector="")["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert "locator_gone" in out["item"]["failure_reason"]
    assert services_locators.read_locators(PAGE_KEY)["locators"] == []


def test_multi_proposal_writes_members_not_container(data_root):
    """kind=multi：members[] 逐条写，container 不单独成为一条定位。"""
    _seed_page()
    pid = _create(
        kind="multi", selector="#row",
        members=[{"selector": "#row-1", "text": "一"}, {"selector": "#row-2", "text": "二"}],
        container="#list",
    )["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    sels = {l["selector"] for l in services_locators.read_locators(PAGE_KEY)["locators"]}
    assert sels == {"#row-1", "#row-2"}
    assert "#list" not in sels and "#row" not in sels


def test_merge_does_not_overwrite_human_note_or_name(data_root):
    """§10.2：只补事实、不覆盖人填的 name/desc/note。"""
    _seed_page()
    services_locators.collect(
        PAGE_KEY, "r-block", {"items": [{"selector": "#btn", "tag": "button", "text": "旧"}]},
        archive_key=ARCHIVE_KEY,
    )
    services_locators.update_locator(
        PAGE_KEY,
        services_locators.read_locators(PAGE_KEY)["locators"][0]["id"],
        {"name": "人起的名字", "note": "人写的备注"},
    )

    pid = _create()["items"][0]["id"]
    services_proposals.approve_proposal(PAGE_KEY, pid)

    loc = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert loc["name"] == "人起的名字"
    assert loc["note"] == "人写的备注"          # 兜底标记没覆盖人填的
    assert loc["actor"] == "ai"                 # 但来源字段仍落上了
    assert loc["proposal_id"] == pid


def test_retry_after_apply_failed_succeeds(data_root):
    """§10.1：apply_failed → 人工重试 → applied（闭环能走通）。"""
    _seed_page(with_block=False)
    pid = _create()["items"][0]["id"]
    assert services_proposals.approve_proposal(PAGE_KEY, pid)["item"]["status"] == "apply_failed"

    # 故障修好：补上兜底块
    _seed_page(with_block=True)
    out = services_proposals.retry_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    assert out["item"]["failure_reason"] is None
    assert services_locators.read_locators(PAGE_KEY)["locators"][0]["actor"] == "ai"


def test_revision_increments_through_full_approve(data_root):
    """三次落盘（create / approved / applied）→ revision == 3。"""
    _seed_page()
    pid = _create()["items"][0]["id"]
    services_proposals.approve_proposal(PAGE_KEY, pid)
    assert services_proposals.read_proposals(PAGE_KEY)["revision"] == 3


def test_concurrent_approve_is_serialized(data_root):
    """两个审批人并发点同一提案：只能有一个成功，另一个看到终态。"""
    from concurrent.futures import ThreadPoolExecutor

    _seed_page()
    pid = _create()["items"][0]["id"]

    def one():
        try:
            return services_proposals.approve_proposal(PAGE_KEY, pid)
        except HTTPException as exc:
            return {"http": exc.status_code, "detail": exc.detail}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: one(), range(2)))

    statuses = [
        r["item"]["status"] if "item" in r else f"http:{r['http']}" for r in results
    ]
    assert "applied" in statuses
    assert "http:422" in statuses or "apply_failed" in statuses
    assert len(services_locators.read_locators(PAGE_KEY)["locators"]) == 1
