"""``services_ai``（P2-3 / P2-5，§4/§5/§6）：内核、提示词、回灌、负向。

★ 不造真实 trace.zip：``build_evidence`` 依赖 ``build_view`` 的展开树，
  用 FakeView + monkeypatch 精确控制 evidence 内容，才能验证"截断顺序 /
  unknown[] / ≤12KB"这些真正要测的东西。真实解析由 test_view.py 等覆盖。
"""
from __future__ import annotations

import json
import os
import tempfile
from types import SimpleNamespace

import pytest

from traceview import settings
from traceview.api import services_ai as ai
from traceview.api import services_ai_provider as pm
from traceview.api import services_proposals
from traceview.model import NotFound
from traceview.store import ai_registry, db, index_db, layout

TRACE_ID = 3
ACTION_KEY = "call@21"
ARCHIVE_KEY = "aaaa1111aaaa1111"
PAGE_KEY = "p000000000000000a"
HOST = "console.example.com"
PATTERN = "/v/list/:id"


@pytest.fixture()
def data_root(monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", tempfile.mkdtemp())
    settings.reset_settings()
    db.close()
    db.init_schema()
    yield
    db.close()
    settings.reset_settings()


def _seed_archive(monkeypatch) -> dict:
    """一份最小归档 manifest + 让 find_archive / DB 读侧有数据。"""
    manifest = {
        "archive_key": ARCHIVE_KEY,
        "host": HOST,
        "path_pattern": PATTERN,
        "source_trace_id": TRACE_ID,
        "source_action_key": ACTION_KEY,
        "created_at": "2026-01-01T00:00:00Z",
        "viewport_w": 1000, "viewport_h": 800,
    }
    layout.archive_dir(ARCHIVE_KEY).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(ARCHIVE_KEY).write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    # 让 build_evidence 的实体校验通过
    monkeypatch.setattr(index_db, "get_trace", lambda tid: {"trace_id": tid,
                                                             "trace_key": "tk"})
    monkeypatch.setattr(index_db, "get_action",
                        lambda tid, ak: {"action_key": ak, "method": "click"})
    monkeypatch.setattr(index_db, "list_frames", lambda tid: [])
    monkeypatch.setattr(index_db, "list_events",
                        lambda tid, kind=None, limit=500: [
                            {"message": f"log-{i}"} for i in range(5)])
    return manifest


def _fake_view(monkeypatch, *, elements=None, target=None, frames=None):
    """把 services.build_view / resolve_ref / ref_for_phase 换成可控假数据。"""
    elements = elements if elements is not None else [
        {"i": 0, "tag": "span", "depth": 2, "sel": "#btn", "text": "保存"},
    ]
    target = target if target is not None else {
        "found": True, "layer": "css_dom", "i": None, "tag": "span",
        "text": "保存", "sel": "#btn",
    }
    vd = {
        "action": {"method": "click", "selector": "#btn", "point": [10, 20],
                   "noise": False, "error": None},
        "target": target,
        "elements": elements,
        "frames": frames or [],
        "viewport": {"w": 1000, "h": 800},
    }
    import types
    import traceview.api.services_ai as mod
    monkeypatch.setattr(mod.services, "build_view", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(mod.serializers, "view_to_dict", lambda view: vd)
    monkeypatch.setattr(mod.services, "ref_for_phase",
                        lambda tid, a, phase: SimpleNamespace(phase=phase))
    monkeypatch.setattr(mod.services, "resolve_ref",
                        lambda *a, **kw: SimpleNamespace(phase="after"))
    # 指纹：算不出来就报 no_fingerprint，不让分析失败
    monkeypatch.setattr(mod, "_fingerprints",
                        lambda ak, target, unknown: unknown.append("no_fingerprint") or [])
    return types


class _FakeProvider:
    """记录调用次数，按脚本返回 ChatResult。"""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[dict] = []

    def chat(self, *, system, user, schema, timeout):
        self.calls.append({"system": system, "user": user,
                           "schema": schema, "timeout": timeout})
        r = self.results.pop(0) if self.results else pm.ChatResult(
            content={"kind": "none", "selector": "", "why": "无"}, raw="{}")
        return r


def _ok(content: dict) -> pm.ChatResult:
    return pm.ChatResult(content=content, raw=json.dumps(content),
                         usage=pm.ChatUsage(model="test-model"))


def _bad(raw: str = "{}") -> pm.ChatResult:
    return pm.ChatResult(content=None, raw=raw, error="schema 错误",
                         error_kind="schema")


def _enable_config():
    ai_registry.save_config("default", {"enabled": 1, "api_key": "sk-test"}, None)


# ---------------------------------------------------------------------------
# §5.2 pydantic（方向性取舍：selector 500 / members 128）
# ---------------------------------------------------------------------------


def test_proposal_schema_coherence():
    assert ai.Proposal(kind="single", selector="#x", why="w").kind == "single"
    assert ai.Proposal(kind="none", selector="", why="w").selector == ""
    bad = [
        dict(kind="multi", selector="#r", why="w"),                 # 缺 members
        dict(kind="multi", selector="#r", why="w", members=[{"selector": "#a"}]),  # 缺 container
        dict(kind="region", selector="#r", why="w"),                # 缺 container
        dict(kind="single", selector="", why="w"),                  # 缺 selector
        dict(kind="none", selector="", why="w", members=[{"selector": "#a"}]),
    ]
    for kw in bad:
        with pytest.raises(Exception):
            ai.Proposal(**kw)


def test_selector_limit_aligned_with_clean_item():
    """★ 方向裁决：§5.2 原稿 1000 会让 merge 必失败，这里对齐 500。

    用真实的 ``_clean_item`` 双向验证：500 能通过、501 被拒，
    与 pydantic 的边界完全一致（不是"两个各自碰巧都是 500"）。
    """
    from traceview.api import services_locators

    sel500 = "x" * 500
    sel501 = "x" * 501
    assert services_locators._clean_item({"selector": sel500}, 0)["selector"] == sel500
    assert ai.Proposal(kind="single", selector=sel500, why="w").selector == sel500
    with pytest.raises(Exception):
        services_locators._clean_item({"selector": sel501}, 0)
    with pytest.raises(Exception):
        ai.Proposal(kind="single", selector=sel501, why="w")
    assert ai.MAX_MEMBERS == services_locators.MAX_PER_COLLECT == 128


def test_proposal_schema_is_json_schema():
    s = ai.proposal_schema()
    assert s["properties"]["kind"]["enum"] == ["single", "multi", "region", "none"]
    assert "members" in s["properties"]


# ---------------------------------------------------------------------------
# §6 提示词三件套逐字
# ---------------------------------------------------------------------------


def test_prompts_are_verbatim_key_fragments():
    assert ai.SYSTEM_PROMPT.startswith("你是 Web 元素定位分析器")
    assert "不要为了通过校验而换一个看起来更像的答案" in ai.RETRY_PROMPT
    assert "<evidence>" in ai.USER_PROMPT and "{evidence_json}" in ai.USER_PROMPT
    assert "请只修正上述问题" in ai.RETRY_PROMPT
    # 契约在 schema 里，提示词不讲字段类型
    assert "Literal[" not in ai.SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# §5.1 evidence
# ---------------------------------------------------------------------------


def test_build_evidence_shape_and_unknown(data_root, monkeypatch):
    _seed_archive(monkeypatch)
    _fake_view(monkeypatch)
    ev, warns = ai.build_evidence(TRACE_ID, ACTION_KEY, ARCHIVE_KEY)
    assert ev["trace_id"] == TRACE_ID and ev["action_key"] == ACTION_KEY
    assert ev["phase_hint"] == "after"
    assert ev["target"]["sel"] == "#btn"
    assert ev["elements"][0]["sel"] == "#btn"
    assert ev["logs"] == [f"log-{i}" for i in range(5)]
    assert "no_geometry" in ev["unknown"]        # 冻结视图无 rect
    assert ev["shot"] is None                    # 默认 L0
    assert ev["elements_truncated"] == {"total": 1, "returned": 1}
    assert warns == []


def test_evidence_unknown_distinguishes_reasons(data_root, monkeypatch):
    """D4：no_selector / xpath_unsupported / not_found 不能被混成 found:false。"""
    _seed_archive(monkeypatch)
    for reason in ("no_selector", "xpath_unsupported", "not_found"):
        _fake_view(monkeypatch, target={"found": False, "reason": reason})
        ev, _ = ai.build_evidence(TRACE_ID, ACTION_KEY, ARCHIVE_KEY)
        assert reason in ev["unknown"]


def test_evidence_iframe_skip_and_no_fingerprint(data_root, monkeypatch):
    _seed_archive(monkeypatch)
    _fake_view(monkeypatch, frames=[{"selected_by": "skipped"}])
    ev, _ = ai.build_evidence(TRACE_ID, ACTION_KEY, ARCHIVE_KEY)
    assert "iframe_target_not_merged" in ev["unknown"]


def test_evidence_trim_is_structural_and_reports_total(data_root, monkeypatch):
    """§5.1 超预算：按可定位性砍 elements，如实报 total/returned，日志从尾部砍。"""
    _seed_archive(monkeypatch)
    big = [{"i": i, "tag": "div", "depth": 3,
            "sel": "#x" + "p" * 200, "text": "t" * 200} for i in range(200)]
    _fake_view(monkeypatch, elements=big)
    ev, warns = ai.build_evidence(TRACE_ID, ACTION_KEY, ARCHIVE_KEY)
    size = len(json.dumps(ev, ensure_ascii=False).encode("utf-8"))
    assert size <= ai.EVIDENCE_BUDGET
    t = ev["elements_truncated"]
    assert t["total"] == 200 and t["returned"] < 200
    assert any("elements" in w for w in warns)
    # 仍是合法 JSON 结构（不是文本切片）
    assert isinstance(ev["elements"], list)


def test_find_archive_no_archive(data_root, monkeypatch):
    monkeypatch.setattr(ai.services_materialize, "list_archives", lambda: [])
    with pytest.raises(ai.AIError) as exc:
        ai.find_archive(TRACE_ID, ACTION_KEY)
    assert exc.value.error == "no_archive" and exc.value.status == 409


# ---------------------------------------------------------------------------
# §5.2 第二层：确定性复核不阻断
# ---------------------------------------------------------------------------


def test_verify_does_not_block_and_keeps_four_states(data_root, monkeypatch):
    p = ai.Proposal(kind="single", selector="#missing", why="w")
    calls = {}

    class Cache:
        def resolve(self, ak, sel):
            calls["sel"] = sel
            return "miss", []

    monkeypatch.setattr(ai.services_fingerprint, "TreeCache", Cache)
    v = ai.verify(p, ARCHIVE_KEY)
    assert v == {"evaluated": True, "status": "miss", "hits": 0,
                 "members_checked": 0}
    assert calls["sel"] == "#missing"


# ---------------------------------------------------------------------------
# 内核：3 条负向 + 回灌恰好一次
# ---------------------------------------------------------------------------


def _base(monkeypatch, provider):
    _seed_archive(monkeypatch)
    _fake_view(monkeypatch)
    monkeypatch.setattr(ai, "verify", lambda p, ak: {
        "evaluated": True, "status": "hit", "hits": 1, "members_checked": 0})
    _enable_config()
    return provider


def test_analyze_step_happy_path_creates_proposal(data_root, monkeypatch):
    content = {"kind": "single", "selector": "#btn", "why": "after 帧唯一命中",
               "confidence": 0.8}
    fp = _base(monkeypatch, _FakeProvider(_ok(content)))
    out = ai.analyze_step(TRACE_ID, ACTION_KEY, provider=fp)
    assert out["proposal"]["status"] == "proposed"
    assert out["proposal"]["proposal"]["selector"] == "#btn"
    assert out["proposal"]["model"] == "injected"
    assert len(fp.calls) == 1
    # 提示词与 evidence 都真的进了 chat
    assert "evidence" in fp.calls[0]["user"]
    assert fp.calls[0]["system"] == ai.SYSTEM_PROMPT
    assert fp.calls[0]["schema"] == ai.proposal_schema()
    # 落盘可查
    from traceview.api import services_pages
    pk = services_pages.page_key_for(HOST, PATTERN)
    assert services_proposals.get_proposal(pk, out["proposal"]["id"])


def test_reanalyze_same_step_returns_the_new_proposal(data_root, monkeypatch):
    """★ 同一 step 再分析一次，必须返回**新**提案，不是最旧那条。

    回归：``analyze_step`` 曾用
    ``next(i for i in items if i["action_key"]==... and i["archive_key"]==...)``
    反查刚写入的 item。而 ``create_proposal`` 有意允许同一 step 留多条提案
    （重复分析是新记录，供对比），于是反查恒取到**最旧**那条 ——
    界面上表现为"再点一次 AI 分析，结论没变"，而新提案其实已经落盘。
    """
    pk = None

    def run(sel: str, conf: float):
        content = {"kind": "single", "selector": sel, "why": "w",
                   "confidence": conf}
        fp = _base(monkeypatch, _FakeProvider(_ok(content)))
        return ai.analyze_step(TRACE_ID, ACTION_KEY, provider=fp)

    first = run("#old", 0.5)
    second = run("#new", 0.9)

    assert first["proposal"]["id"] != second["proposal"]["id"]
    # 返回的必须就是这一次的结论
    assert second["proposal"]["proposal"]["selector"] == "#new"
    assert second["proposal"]["proposal"]["confidence"] == 0.9

    # 磁盘上两条都在（重复分析留痕是有意的）
    from traceview.api import services_pages

    pk = services_pages.page_key_for(HOST, PATTERN)
    ids = {i["id"] for i in services_proposals.read_proposals(pk)["items"]}
    assert {first["proposal"]["id"], second["proposal"]["id"]} <= ids


def test_retry_happens_exactly_once(data_root, monkeypatch):
    """§12 P2-5 验收：两次都不合 schema → provider 恰好被调 2 次。"""
    content = {"kind": "single", "selector": "#btn", "why": "w"}
    fp = _base(monkeypatch, _FakeProvider(_bad(), _ok(content)))
    out = ai.analyze_step(TRACE_ID, ACTION_KEY, provider=fp)
    assert len(fp.calls) == 2, "回灌必须恰好 1 次（provider 共 2 次）"
    assert out["proposal"]["status"] == "proposed"
    # 第二次用的是回灌 prompt
    assert "你上一次的输出没通过校验" in fp.calls[1]["user"]
    assert "请只修正上述问题" in fp.calls[1]["user"]


def test_invalid_output_after_two_failures(data_root, monkeypatch):
    """§9.1 422：两次都不合 schema → invalid_output，不落盘、不第 3 次调用。"""
    fp = _base(monkeypatch, _FakeProvider(_bad("bad1"), _bad("bad2")))
    with pytest.raises(ai.AIError) as exc:
        ai.analyze_step(TRACE_ID, ACTION_KEY, provider=fp)
    assert exc.value.error == "invalid_output" and exc.value.status == 422
    assert len(fp.calls) == 2, "绝不重试第 3 次"
    from traceview.api import services_pages
    pk = services_pages.page_key_for(HOST, PATTERN)
    assert services_proposals.list_proposals(pk)["total"] == 0


def test_no_archive_negative(data_root, monkeypatch):
    """§9.1 409：trace/action 存在但该 action 没有归档。"""
    _seed_archive(monkeypatch)   # 实体存在，只是归档列表空
    _enable_config()
    monkeypatch.setattr(ai.services_materialize, "list_archives", lambda: [])
    fp = _FakeProvider()
    with pytest.raises(ai.AIError) as exc:
        ai.analyze_step(TRACE_ID, ACTION_KEY, provider=fp)
    assert exc.value.error == "no_archive" and exc.value.status == 409
    assert fp.calls == [], "不该调到模型"


def test_ai_disabled_by_env(data_root, monkeypatch):
    """§9.1 503：TRACEVIEW_AI_PROVIDER=none。"""
    monkeypatch.setenv("TRACEVIEW_AI_PROVIDER", "none")
    settings.reset_settings()
    with pytest.raises(ai.AIError) as exc:
        ai.analyze_step(TRACE_ID, ACTION_KEY)
    assert exc.value.error == "ai_disabled" and exc.value.status == 503
    settings.reset_settings()


def test_ai_disabled_when_no_active_config(data_root, monkeypatch):
    """§9.1 503：DB 没有启用配置（seed 默认 enabled=0）。"""
    with pytest.raises(ai.AIError) as exc:
        ai.analyze_step(TRACE_ID, ACTION_KEY)
    assert exc.value.error == "ai_disabled"


def test_upstream_error_maps_to_502(data_root, monkeypatch):
    fp = _base(monkeypatch, _FakeProvider(pm.ChatResult(
        content=None, raw="", error="检查 API key", error_kind="auth")))
    with pytest.raises(ai.AIError) as exc:
        ai.analyze_step(TRACE_ID, ACTION_KEY, provider=fp)
    assert exc.value.error == "upstream_error" and exc.value.status == 502
    assert len(fp.calls) == 1, "上游错误不回灌"


def test_not_found_trace_or_action(data_root, monkeypatch):
    """§9.1 404 优先于 409：trace / action 不存在时不能先报 no_archive。"""
    _seed_archive(monkeypatch)   # 归档存在，排除 no_archive 干扰
    _enable_config()
    monkeypatch.setattr(index_db, "get_trace", lambda tid: (_ for _ in ()).throw(
        NotFound("trace 不存在")))
    with pytest.raises(NotFound):
        ai.analyze_step(TRACE_ID, ACTION_KEY, provider=_FakeProvider())
