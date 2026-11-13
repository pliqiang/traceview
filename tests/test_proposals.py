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


def test_merge_crash_is_apply_failed_not_5xx(data_root, monkeypatch):
    """§9.4 + §10.3：merge 崩了 → apply_failed（HTTP 层 200），不冒泡 5xx。

    同时验证 §10.1 的 approved 确实先落过盘：中间态在 revision 里留痕，
    且失败后仍能通过恢复重放继续（见 test_approved_state_can_be_recovered）。
    """
    _seed_page()
    pid = _create()["items"][0]["id"]

    import traceview.api.services_proposals as sp

    def boom(*a, **kw):
        raise RuntimeError("merge 崩了")

    monkeypatch.setattr(sp, "_merge_approved", boom)

    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert "merge 异常" in out["item"]["failure_reason"]
    assert _item(pid)["status"] == "apply_failed"       # 磁盘也落了
    assert _item(pid)["decided_by"] == "human"          # 人的批准没丢
    assert services_proposals.read_proposals(PAGE_KEY)["revision"] == 3


def test_approved_state_can_be_recovered(data_root):
    """§10.1 恢复边：磁盘停在 approved（进程被杀）时能重放 merge 完成。"""
    _seed_page()
    pid = _create()["items"][0]["id"]

    # 手工制造"approved 已落盘、merge 没跑"的崩溃现场
    items = list(services_proposals.read_proposals(PAGE_KEY)["items"])
    item = items[0]
    item["status"] = "approved"
    item["decided_by"] = "human"
    item["decided_at"] = "2026-01-01T00:00:00Z"
    services_proposals._save_items(PAGE_KEY, items)  # noqa: SLF001

    # ① 直接再调 approve：走恢复重放，不该 422
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    assert services_locators.read_locators(PAGE_KEY)["locators"][0]["actor"] == "ai"

    # ② 重放是幂等的：只写一条 locator
    assert len(services_locators.read_locators(PAGE_KEY)["locators"]) == 1


def test_retry_accepts_approved_state(data_root):
    """人点「重试」也应能从卡住的 approved 继续。"""
    _seed_page()
    pid = _create()["items"][0]["id"]
    items = list(services_proposals.read_proposals(PAGE_KEY)["items"])
    items[0]["status"] = "approved"
    services_proposals._save_items(PAGE_KEY, items)  # noqa: SLF001
    assert services_proposals.retry_proposal(PAGE_KEY, pid)["item"]["status"] == "applied"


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
    """两个**不同提案**并发 approve → 两条 locator 都在、revision 无丢失。

    ★ 这是重写后的版本。旧版用「同一提案并发」并断言 ``[applied, 422]``，
      是**假通过**：无锁时 T2 只要恰好读到 §10.1 持久化的 ``approved``，
      ``_transition(approved→approved)`` 同样 422；而
      ``len(locators)==1`` 由 ``collect`` 按 selector 去重天然保证，与锁无关。
      两条断言在"完全没锁"的实现下也成立。

      改成两个**不同 selector**的不同提案后，``collect`` 的
      "读整份 → 改 → 整份覆盖"若无锁串行化，后写的那份会把前一份的
      locator 整份盖掉 —— 测试才会真的红。Barrier 强制两个线程同时进入
      读阶段，去掉 GIL 下"根本没重叠"的侥幸。
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _seed_page()
    pid_a = _create(selector="#c-a")["items"][0]["id"]
    pid_b = _create(selector="#c-b")["items"][1]["id"]
    barrier = Barrier(2)

    def one(pid):
        barrier.wait(timeout=5)
        return services_proposals.approve_proposal(PAGE_KEY, pid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(one, pid) for pid in (pid_a, pid_b)]
        results = [f.result(timeout=10) for f in futures]

    assert all(r["item"]["status"] == "applied" for r in results)
    sels = {l["selector"] for l in services_locators.read_locators(PAGE_KEY)["locators"]}
    assert sels == {"#c-a", "#c-b"}, "并发写互相覆盖了（锁没生效）"
    # 2 次 create + 每提案 2 次（approved / applied）= 6 次写
    assert services_proposals.read_proposals(PAGE_KEY)["revision"] == 6


# ---------------------------------------------------------------------------
# 复核后补的用例（异常兜底 / 契约边界 / 排序 / brief / 终态）
# ---------------------------------------------------------------------------


def test_corrupt_regions_file_becomes_apply_failed_not_404(data_root):
    """§9.4/§10.3：损坏 regions.json → apply_failed，绝不冒泡 HTTP 404。"""
    _seed_page()
    pid = _create()["items"][0]["id"]
    layout.page_regions(PAGE_KEY).write_text("{ broken", encoding="utf-8")

    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert out["locator"] is None
    assert "region_missing" in out["item"]["failure_reason"]
    assert _item(pid)["status"] == "apply_failed"    # 磁盘也是终态


def test_malformed_multi_members_becomes_apply_failed(data_root):
    """畸形 proposal（members 是字符串）→ invalid_proposal，不是 500。"""
    _seed_page()
    pid = _create(kind="multi", selector="#row", members="not-a-list",
                  container="#list")["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert "invalid_proposal" in out["item"]["failure_reason"]


def test_selector_over_500_is_invalid_proposal_not_write_conflict(data_root):
    """§5.2(1000) vs _clean_item(500) 的既有冲突：至少报成明确类型，不归错。"""
    _seed_page()
    long_sel = "#" + "a" * 600
    pid = _create(selector=long_sel)["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert "invalid_proposal" in out["item"]["failure_reason"]
    assert services_locators.read_locators(PAGE_KEY)["locators"] == []


def test_members_over_collect_limit_is_invalid_proposal(data_root):
    """MAX_PER_COLLECT=128：130 条 members 不能静默丢一半。"""
    _seed_page()
    members = [{"selector": f"#m{i}", "text": ""} for i in range(130)]
    pid = _create(kind="multi", selector="#row", members=members,
                  container="#list")["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert "invalid_proposal" in out["item"]["failure_reason"]
    assert services_locators.read_locators(PAGE_KEY)["locators"] == []


def test_region_swap_on_merge(data_root):
    """§10.2 规则 3：同 selector 已属于别的块 → 更新到兜底块。"""
    layout.page_regions(PAGE_KEY).parent.mkdir(parents=True, exist_ok=True)
    layout.page_regions(PAGE_KEY).write_text(
        json.dumps({
            "page_key": PAGE_KEY, "regions_version": "regions/2", "revision": 1,
            "saved_at": "", "source": "manual",
            "regions": [
                {"id": "r-fallback", "kind": "block", "signature": "fb",
                 "sel": "#fb", "boxes": {}},
                {"id": "r-human", "kind": "left_rail", "signature": "hm",
                 "sel": "#hm", "boxes": {}},
            ],
        }, ensure_ascii=False), encoding="utf-8")
    services_locators.collect(
        PAGE_KEY, "r-human", {"items": [{"selector": "#btn", "tag": "span", "text": "旧"}]},
        archive_key=ARCHIVE_KEY)
    assert services_locators.read_locators(PAGE_KEY)["locators"][0]["region_id"] == "r-human"

    pid = _create()["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    loc = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert loc["region_id"] == "r-fallback"
    assert out["item"]["applied_locator_id"] == loc["id"]


def test_brief_does_not_render_garbage_member_count(data_root):
    """畸形 members（字符串）不该在列表里变成一个凭空的「N 项」。"""
    _seed_page()
    pid = _create(kind="multi", selector="#a")["items"][-1]["id"]
    # 直接把 members 改成字符串，模拟手工/旧数据
    items = list(services_proposals.read_proposals(PAGE_KEY)["items"])
    for it in items:
        if it["id"] == pid:
            it["proposal"]["members"] = "not-a-list"
    services_proposals._save_items(PAGE_KEY, items)  # noqa: SLF001

    brief = services_proposals.list_proposals(PAGE_KEY)["items"][0]
    assert brief["proposal"]["members_count"] == 0, (
        "字符串的 len 会被当成成员数（10 = 字符数），展示层不该渲染坏数据")


def test_expire_for_archive_only_touches_proposed(data_root):
    """归档被删 → 待审批的提案过期；已决定的终态原样保留（§10.1）。"""
    _seed_page()
    p1 = _create(selector="#a")["items"][-1]["id"]
    p2 = _create(selector="#b")["items"][-1]["id"]
    p3 = _create(selector="#c")["items"][-1]["id"]
    # p2 先拒绝（终态），p3 先批准（可能 applied / apply_failed）
    services_proposals.reject_proposal(PAGE_KEY, p2)
    services_proposals.approve_proposal(PAGE_KEY, p3)

    n = services_proposals.expire_for_archive(PAGE_KEY, ARCHIVE_KEY)
    assert n == 1, f"只该过期仍在 proposed 的那 1 条，实际 {n}"

    assert _item(p1)["status"] == "expired"
    assert "源归档已删除" in _item(p1)["failure_reason"]
    assert _item(p2)["status"] == "rejected"          # 终态不被改写
    assert _item(p3)["status"] in ("applied", "apply_failed")

    # 过期后不能再批准（expired 是终态）
    import pytest as _pytest

    from fastapi import HTTPException

    with _pytest.raises(HTTPException) as exc:
        services_proposals.approve_proposal(PAGE_KEY, p1)
    assert exc.value.status_code == 422


def test_expired_proposal_cannot_be_applied_after_archive_gone(data_root):
    """★ 端到端：归档删了 → 提案过期 → 不会再写出指向幽灵归档的 locator。

    回归：``expire_proposal`` 有过完整实现但**零生产调用**，于是归档删除后
    提案仍显示「待审批」并可被批准；merge 不校验归档存在性，会写出一条
    ``observed_in`` 指向不存在归档的 locator，状态还显示「已应用」。
    """
    _seed_page()
    pid = _create(selector="#ghost")["items"][-1]["id"]

    from traceview.api import services_materialize

    # 造一个真实归档目录，再删掉（走 delete_archive 的级联）
    layout.archive_dir(ARCHIVE_KEY).mkdir(parents=True, exist_ok=True)
    services_materialize.delete_archive(ARCHIVE_KEY)

    assert _item(pid)["status"] == "expired"
    # locators 一条都没多出来
    assert services_locators.read_locators(PAGE_KEY)["locators"] == []


def test_kind_region_writes_regions_not_locators(data_root):
    """§2 表格：region 落到页面级 regions/2，不在 locators/2 造一条定位。

    ★ 这是 2026-11-13 的方向修正（此前按 §10.2 一律走 collect，把 region
      当成 single 处理了）。取舍记录在文档 §10.2 的实现期修订。
    """
    _seed_page()
    pid = _create(kind="region", selector="#nav",
                  container="#nav-root")["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    assert out["item"]["applied_region_id"]
    assert out["item"]["applied_locator_id"] is None
    assert out["locator"] is None
    assert out["region"]["id"] == out["item"]["applied_region_id"]

    # locators/2 一行没动
    assert services_locators.read_locators(PAGE_KEY)["locators"] == []

    regions = services_regions.read_regions(PAGE_KEY)["regions"]
    by_id = {r["id"]: r for r in regions}
    rid = out["item"]["applied_region_id"]
    assert rid in by_id
    assert by_id[rid]["sel"] == "#nav-root"      # container → 区域容器
    assert by_id[rid]["kind"] == "block"
    assert (by_id[rid].get("boxes") or {}) == {}  # 不编造几何（§7.2 无 rect）


def test_region_merge_keeps_existing_regions(data_root):
    """★ 安全追加：save_regions 是整体替换，不能把人标好的块算成 removed。"""
    _seed_page()
    # 再手工加一块，模拟人标好的旧块
    import json

    path = layout.page_regions(PAGE_KEY)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["regions"].append({
        "id": "r-human", "name": "人标的侧栏", "kind": "left_rail",
        "signature": "human|left_rail", "sel": "#sidebar", "boxes": {},
    })
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    pid = _create(kind="region", selector="#nav",
                  container="#nav-root")["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "applied"
    ids = {r["id"] for r in services_regions.read_regions(PAGE_KEY)["regions"]}
    assert ids == {"r-block", "r-human", out["item"]["applied_region_id"]}
    # 没有标注被标成 orphan（removed 为空）
    assert all(not l.get("orphaned") for l in
               services_locators.read_locators(PAGE_KEY)["locators"])


def test_region_merge_is_idempotent_on_replay(data_root):
    """approved 恢复重放时 region 不重复添加（§10.1 的幂等要求）。"""
    _seed_page()
    pid = _create(kind="region", selector="#nav",
                  container="#nav-root")["items"][0]["id"]
    out1 = services_proposals.approve_proposal(PAGE_KEY, pid)
    n1 = len(services_regions.read_regions(PAGE_KEY)["regions"])

    # 手工把状态拨回 approved 再重放
    items = list(services_proposals.read_proposals(PAGE_KEY)["items"])
    items[0]["status"] = "approved"
    services_proposals._save_items(PAGE_KEY, items)  # noqa: SLF001
    out2 = services_proposals.approve_proposal(PAGE_KEY, pid)

    assert out2["item"]["status"] == "applied"
    assert out2["item"]["applied_region_id"] == out1["item"]["applied_region_id"]
    assert len(services_regions.read_regions(PAGE_KEY)["regions"]) == n1


def test_region_without_container_is_apply_failed(data_root):
    """§5.2 要求 region 必填 container；缺了不能悄悄造一个空块。"""
    _seed_page()
    pid = _create(kind="region", selector="#nav", container="")["items"][0]["id"]
    out = services_proposals.approve_proposal(PAGE_KEY, pid)
    assert out["item"]["status"] == "apply_failed"
    assert "invalid_proposal" in out["item"]["failure_reason"]
    assert services_regions.read_regions(PAGE_KEY)["regions"][0]["id"] == "r-block"


def test_list_is_desc_by_seq_not_created_at(data_root):
    """秒级 created_at 相同 → 必须靠单调 seq 保证新提案在前。"""
    pid1 = _create(selector="#a")["items"][0]["id"]
    pid2 = _create(selector="#b")["items"][1]["id"]
    out = services_proposals.list_proposals(PAGE_KEY)
    assert [i["id"] for i in out["items"]] == [pid2, pid1]


def test_list_items_are_brief(data_root):
    """§9.3：列表不吐 why / members[] / 完整 verification。"""
    _create()
    item = services_proposals.list_proposals(PAGE_KEY)["items"][0]
    assert "why" not in item["proposal"]
    assert "members" not in item["proposal"]
    assert item["proposal"]["kind"] == "single"
    assert set(item["verification"]) == {"evaluated", "status", "hits"}
    # 详情仍给全文
    pid = item["id"]
    assert "why" in services_proposals.get_proposal(PAGE_KEY, pid)["proposal"]


def test_applied_is_terminal(data_root):
    """applied 终态不可再迁移（#10 原先只测了 expired）。"""
    _seed_page()
    pid = _create()["items"][0]["id"]
    services_proposals.approve_proposal(PAGE_KEY, pid)
    for fn in (services_proposals.approve_proposal,
               services_proposals.reject_proposal,
               services_proposals.retry_proposal):
        with pytest.raises(HTTPException) as exc:
            fn(PAGE_KEY, pid)
        assert exc.value.status_code == 422


def test_corrupt_proposals_file_is_not_silently_overwritten(data_root):
    """§10.3：损坏文件读取 404、写入也不该静默覆盖。"""
    path = layout.page_proposals(PAGE_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ broken", encoding="utf-8")

    with pytest.raises(HTTPException) as exc:
        services_proposals.read_proposals(PAGE_KEY)
    assert exc.value.status_code == 404

    with pytest.raises(HTTPException) as exc:
        services_proposals.create_proposal(
            PAGE_KEY, trace_id=1, action_key="call@1", archive_key=ARCHIVE_KEY,
            proposal=_proposal(), verification={})
    assert exc.value.status_code == 404
    assert path.read_text(encoding="utf-8") == "{ broken"   # 原内容还在


def test_illegal_utf8_is_404_not_500(data_root):
    """非法 UTF-8 → 404 数据损坏，而不是 UnicodeDecodeError 冒泡 500。"""
    path = layout.page_proposals(PAGE_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(HTTPException) as exc:
        services_proposals.read_proposals(PAGE_KEY)
    assert exc.value.status_code == 404


def test_transition_does_not_mutate_on_bad_decider(data_root):
    """校验失败不能留下半改过的 item（先校验、后改内存）。"""
    item = {"id": "a-x", "status": "proposed"}
    with pytest.raises(HTTPException):
        services_proposals._transition(item, "approved", decided_by="robot")  # noqa: SLF001
    assert item["status"] == "proposed"


def test_saved_at_default_on_old_file(data_root):
    """老文件缺 saved_at 时读侧补空串，不缺项。"""
    path = layout.page_proposals(PAGE_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"page_key": PAGE_KEY, "revision": 2,
                                "items": []}, ensure_ascii=False), encoding="utf-8")
    assert services_proposals.read_proposals(PAGE_KEY)["saved_at"] == ""
