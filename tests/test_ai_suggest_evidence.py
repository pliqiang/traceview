"""``services_ai_evidence``：evidence 组装（T5-5）与截图（T5-6）。

★ 最要紧的一条：**不许重写已有能力**。

``build_view`` / ``view_to_dict`` 是现成的投影层，本模块必须是薄层。所以这里
monkeypatch ``services.build_view`` 并断言**调用次数 == 1**，同时断言它的
返回值真的被用上了（``viewport`` / ``total_elements`` / ``hint``）——
只数调用次数不够：把它调起来又丢掉结果，测试照样绿。
"""
from __future__ import annotations

import lxml.html
import pytest

from traceview.api import services, services_ai_vision, services_shot
from traceview.api import services_ai_evidence as ev
from traceview.api.services_ai_contract import AIError
from traceview.view.dom_lxml import DomTree

_TITLES = ["信创V8", "开放平台", "License平台"]
_HTML = """
<html><body>
  <div id="page-left">
    <div class="file-name" title="信创V8">信创V8</div>
    <div class="file-name" title="开放平台">开放平台</div>
    <div class="file-name" title="License平台">License平台</div>
    <span title="最近访问">最近访问</span>
  </div>
  <div id="page-right"><button data-testid="save">保存</button></div>
</body></html>
"""


@pytest.fixture()
def tree() -> DomTree:
    return DomTree(lxml.html.fromstring(_HTML))


@pytest.fixture()
def view_dict() -> dict:
    """``view_to_dict`` 的形状（只留本模块真正读的键）。"""
    return {
        "viewport": {"w": 1920, "h": 960},
        "total_elements": 42,
        "returned": 42,
        "elements": [
            {"i": 0, "tag": "div", "sel": "#page-left", "text": ""},
            {"i": 1, "tag": "div", "sel": '#page-left > div[title="信创V8"]', "text": "信创V8"},
            {"i": 2, "tag": "div", "sel": '#page-left > div[title="开放平台"]', "text": "开放平台"},
        ],
    }


def _elements() -> list[dict]:
    return [
        {"key": f"e{i + 1}", "identity_sel": f'div[title="{t}"]', "tag": "div",
         "text": t, "frontend_candidates": [{"selector": "div.file-name", "confidence": 70}]}
        for i, t in enumerate(_TITLES)
    ]


def _setup(monkeypatch, view_dict, *, calls: list | None = None):
    """把外部 IO 全部替换成可控的假件（本测试不碰文件系统/DB/渲染器）。"""
    recorded = calls if calls is not None else []

    def _fake_build_view(**kwargs):
        recorded.append(kwargs)
        return {"viewport": view_dict.get("viewport")}

    monkeypatch.setattr(services, "build_view", _fake_build_view)
    monkeypatch.setattr(ev, "_region_view_dict", lambda ref, manifest: view_dict)

    manifest = {"archive_key": "a" * 16, "source_trace_id": 7,
                "source_frame_id": "frame@x", "source_seq": 3, "source_phase": "after"}
    from traceview.model import SnapshotRef

    ref = SnapshotRef(frame_id="frame@x", seq=3, phase="after",
                      call_id="", is_main_frame=True, storage_kind="jsonl",
                      byte_offset=0, byte_len=0)
    region = {"id": "r1", "sel": "#page-left", "name": "左侧", "kind": "left_rail",
              "boxes": {"a" * 16: {"x": 0, "y": 0, "w": 300, "h": 900,
                                   "viewport": {"w": 1920, "h": 960},
                                   "scroll": {"x": 0, "y": 0}}}}
    return ref, manifest, region


# ---------------------------------------------------------------------------
# T5-5：薄层 + build_view 只调一次
# ---------------------------------------------------------------------------


def test_build_view_called_exactly_once(monkeypatch, tree, view_dict):
    """★ 防"重写已有能力"的关键测试：``build_view`` 被调用**且只调用一次**。"""
    ref, manifest, _region = _setup(monkeypatch, view_dict)
    # 这里直接测 _region_view_dict 的真实实现（上面的 _setup 替换了它，
    # 所以单独用真实现跑一次）
    monkeypatch.undo()
    calls = []

    def _fake_build_view(**kwargs):
        calls.append(kwargs)
        return type("V", (), {"mode": "interactive"})()

    monkeypatch.setattr(services, "build_view", _fake_build_view)
    from traceview.api import serializers

    monkeypatch.setattr(serializers, "view_to_dict", lambda view: view_dict)

    out = ev._region_view_dict(ref, manifest)

    assert len(calls) == 1
    assert calls[0]["mode"] == "interactive"
    assert calls[0]["trace_id"] == 7
    assert out is view_dict


def test_evidence_uses_build_view_output(monkeypatch, tree, view_dict):
    """断言 ``build_view`` 的产物**真的被用上**（只数调用次数不够）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest, no_image=True,
    )

    assert out.viewport == {"w": 1920, "h": 960}
    assert out.budget["total_elements"] == 42
    assert out.budget["returned"] == 42
    assert out.block["hint"] == "div"       # 块内全是 div → hint 是 tag 名


def test_evidence_excludes_elements_outside_region(monkeypatch, tree, view_dict):
    """块外元素被如实剔除，而不是偷偷塞进 evidence。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)
    els = _elements() + [
        {"key": "outside", "identity_sel": 'button[data-testid="save"]', "tag": "button"}
    ]

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", els, tree=tree, targets={},
        region=region, ref=ref, manifest=manifest, no_image=True,
    )

    assert [el["key"] for el in out.elements] == ["e1", "e2", "e3"]
    assert out.excluded == [{"key": "outside", "reason": "target_not_found"}]
    assert out.budget["requested"] == 4
    assert out.budget["included"] == 3
    assert out.budget["excluded"] == 1
    assert any("剔除" in w for w in out.warnings)


def test_evidence_carries_trap_only_when_multi(monkeypatch, tree, view_dict):
    """``trap`` 只在朴素写法命中 > 1 时出现（省 token）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest, no_image=True,
    )

    for el in out.elements:
        assert "trap" in el, "div.file-name 命中 3 个，必须带 trap"
        assert el["trap"]["hits"] == 3
        assert el["trap"]["naive"] == "div.file-name"
        assert "title" in el["trap"]["use"]


def test_evidence_preserves_chinese_title_verbatim(monkeypatch, tree, view_dict):
    """★ 中文 title 必须逐字符原样带进 evidence（T5-3b 的物质基础）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest, no_image=True,
    )

    titles = {el["key"]: el["attrs"].get("title") for el in out.elements}
    assert titles == {"e1": "信创V8", "e2": "开放平台", "e3": "License平台"}


def test_evidence_keeps_frontend_candidates(monkeypatch, tree, view_dict):
    """前端候选原样带进 evidence（模型可不同意，§10.1）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest, no_image=True,
    )

    assert out.elements[0]["frontend_candidates"] == [
        {"selector": "div.file-name", "confidence": 70}
    ]


# ---------------------------------------------------------------------------
# 块 sel 的三种 409
# ---------------------------------------------------------------------------


def test_region_not_found_when_selector_misses(monkeypatch, tree, view_dict):
    ref, manifest, region = _setup(monkeypatch, view_dict)
    region = {**region, "sel": "#nope"}

    with pytest.raises(AIError) as exc:
        ev.build_region_evidence("p1", "a" * 16, "r1", _elements(), tree=tree,
                                 targets={}, region=region, ref=ref, manifest=manifest,
                                 no_image=True)
    assert exc.value.error == "region_not_found"
    assert exc.value.status == 409


def test_region_ambiguous_when_selector_hits_many(monkeypatch, tree, view_dict):
    ref, manifest, region = _setup(monkeypatch, view_dict)
    region = {**region, "sel": "div.file-name"}

    with pytest.raises(AIError) as exc:
        ev.build_region_evidence("p1", "a" * 16, "r1", _elements(), tree=tree,
                                 targets={}, region=region, ref=ref, manifest=manifest,
                                 no_image=True)
    assert exc.value.error == "region_ambiguous"


def test_region_not_found_when_selector_is_invalid(monkeypatch, tree, view_dict):
    """``>>`` 链语法：语法不支持（``hits is None``）与 0 命中必须分开说。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)
    region = {**region, "sel": "#page-left >> nth=0"}

    with pytest.raises(AIError) as exc:
        ev.build_region_evidence("p1", "a" * 16, "r1", _elements(), tree=tree,
                                 targets={}, region=region, ref=ref, manifest=manifest,
                                 no_image=True)
    assert exc.value.error == "region_not_found"
    assert ">>" in exc.value.detail


# ---------------------------------------------------------------------------
# T5-6：截图
# ---------------------------------------------------------------------------


def test_renderer_unavailable_yields_warning_and_continues(monkeypatch, tree, view_dict):
    """★ mock 渲染器返回 None → 有 warning、**流程继续**（不失败）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)

    def _no_png(*_a, **_kw):
        return {"png": None, "reason": "renderer_unavailable",
                "detail": "未安装 playwright（pip install playwright）",
                "width": 0, "height": 0, "hash8": "x", "shot_version": "shot/1"}

    monkeypatch.setattr(services_shot, "render", _no_png)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest,
    )

    assert out.screenshot is None
    assert out.image is None
    assert any("块截图不可用" in w for w in out.warnings)
    assert len(out.elements) == 3, "截图失败不能让 evidence 组装失败"


def test_no_image_skips_render_entirely(monkeypatch, tree, view_dict):
    """``no_image=True`` 时**不调渲染器**（省一次 Chromium 启动）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)
    called: list = []
    monkeypatch.setattr(services_shot, "render",
                        lambda *a, **kw: called.append(1) or {"png": None})

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest, no_image=True,
    )

    assert called == []
    assert any("no_image" in w for w in out.warnings)


def test_missing_box_yields_warning(monkeypatch, tree, view_dict):
    """该块在这份归档上没有几何 → warning，不调渲染器。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)
    region = {**region, "boxes": {}}
    monkeypatch.setattr(services_shot, "render",
                        lambda *a, **kw: pytest.fail("没有 box 不该调渲染器"))

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest,
    )

    assert out.screenshot is None
    assert any("没有几何" in w for w in out.warnings)


def test_render_exception_yields_warning_not_500(monkeypatch, tree, view_dict):
    """渲染异常也降级（截图是增值能力，不该让分析 500）。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)

    def _boom(*_a, **_kw):
        raise RuntimeError("chromium crashed")

    monkeypatch.setattr(services_shot, "render", _boom)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest,
    )

    assert any("渲染异常" in w for w in out.warnings)


def test_shot_is_injected_via_static_source(monkeypatch, tree, view_dict):
    """截图走 ``frame_source=static_source(shot)``，**不走** screencast 路径。"""
    ref, manifest, region = _setup(monkeypatch, view_dict)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 40
    monkeypatch.setattr(services_shot, "render", lambda *a, **kw: {
        "png": png, "width": 300, "height": 900, "reason": "", "detail": "",
        "hash8": "abc", "shot_version": "shot/1",
    })
    seen: dict = {}

    def _fake_attach(trace_id, evidence, **kwargs):
        seen["trace_id"] = trace_id
        seen["kwargs"] = kwargs
        return {**evidence, "shot": {"level": "L2", "width": 300, "height": 900}}, [], {
            "b64": "AAA", "mime": "image/jpeg", "width": 300, "height": 900, "level": "L2"
        }

    monkeypatch.setattr(services_ai_vision, "attach", _fake_attach)

    out = ev.build_region_evidence(
        "p1", "a" * 16, "r1", _elements(), tree=tree, targets={},
        region=region, ref=ref, manifest=manifest,
    )

    assert seen["trace_id"] is None, "块截图不是 screencast，trace_id 必须为 None"
    assert "frame_source" in seen["kwargs"]
    assert out.screenshot["attached"] is True
    assert out.image is not None


# ---------------------------------------------------------------------------
# region_box
# ---------------------------------------------------------------------------


def test_region_box_returns_this_archive_geometry_only():
    region = {"boxes": {"a": {"x": 0, "y": 0, "w": 10, "h": 10},
                        "b": {"x": 1, "y": 1, "w": 20, "h": 20}}}
    assert ev.region_box(region, "b") == {"x": 1, "y": 1, "w": 20, "h": 20}
    assert ev.region_box(region, "zzz") is None
    assert ev.region_box({}, "a") is None
    assert ev.region_box({"boxes": {"a": {"x": "0"}}}, "a") is None