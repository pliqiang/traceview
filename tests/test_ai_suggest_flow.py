"""``suggest_region``：主流程（T5-9）、分批减半（T5-10）、响应等式（T5-11）。

★ 这一组用**真的文件系统**（``tmp_path``）跑 ``write_partition``，因为要验的
正是"落盘在哪个分区"。mock 掉 store 就验不了 ``archive_key:region_id`` 的口径，
而那正是本模块最容易静默丢数据的地方。

★ 外部依赖全部替换：``resolve_ref``（DB）、``load_html_for_archive``（归档
读盘）、``build_view``（投影）、``services_shot.render``（Chromium）。
不替换 provider —— 用假的（它本来就是注入的）。
"""
from __future__ import annotations

import lxml.html
import pytest

from traceview.api import services_ai_evidence as ev
from traceview.api import services_ai_suggest as suggest
from traceview.api import services_ai_suggest_store as store
from traceview.api.locks import reset_locks
from traceview.api.services_ai_contract import AIError
from traceview.api.services_ai_provider import (
    STOP_ALL_HIT,
    STOP_ERROR,
    STOP_MAX_TURNS,
    ChatUsage,
    ToolChatResult,
)
from traceview.model import SnapshotRef
from traceview.view.dom_lxml import DomTree

_TITLES = ["信创V8", "开放平台", "License平台", "服务平台"]
_HTML = "<html><body><div id='page-left'>{}</div></body></html>".format(
    "".join(f'<div class="file-name" title="{t}">{t}</div>' for t in _TITLES)
)
_PAGE = "p0123456789abcde"
_ARCHIVE = "aaaa1111aaaa1111"
_REGION = "r-1"


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")
    from traceview import settings

    settings.reset_settings()
    reset_locks()
    yield tmp_path / "data"
    settings.reset_settings()
    reset_locks()


@pytest.fixture()
def tree() -> DomTree:
    return DomTree(lxml.html.fromstring(_HTML))


@pytest.fixture()
def wired(monkeypatch, data_root, tree):
    """把归档上下文 / 建树 / 视图 / 截图全部换成可控假件。"""
    ref = SnapshotRef(frame_id="frame@x", seq=3, phase="after", call_id="",
                      is_main_frame=True, storage_kind="jsonl", byte_offset=0,
                      byte_len=0)
    manifest = {"archive_key": _ARCHIVE, "source_trace_id": 7,
                "source_frame_id": "frame@x", "source_seq": 3, "source_phase": "after",
                "viewport_w": 1920, "viewport_h": 960}
    region = {"id": _REGION, "sel": "#page-left", "name": "左侧", "kind": "left_rail",
              "boxes": {}}
    view_dict = {
        "viewport": {"w": 1920, "h": 960},
        "total_elements": 4, "returned": 4,
        "elements": [{"i": i, "tag": "div", "sel": f'div[title="{t}"]', "text": t}
                     for i, t in enumerate(_TITLES)],
    }
    counters = {"tree": 0, "build_view": 0}

    monkeypatch.setattr(ev, "resolve_archive_context", lambda p, a: (ref, manifest))
    monkeypatch.setattr(ev, "read_region", lambda p, r: region)

    def _tree_for(archive_key):
        counters["tree"] += 1
        return tree

    monkeypatch.setattr(ev, "tree_for_archive", _tree_for)
    monkeypatch.setattr(ev, "_region_view_dict", lambda *a, **kw: view_dict)
    monkeypatch.setattr(
        "traceview.api.services_shot.render",
        lambda *a, **kw: {"png": None, "reason": "renderer_unavailable",
                          "detail": "未安装 playwright", "width": 0, "height": 0,
                          "hash8": "x", "shot_version": "shot/1"},
    )
    return {"ref": ref, "manifest": manifest, "region": region,
            "view": view_dict, "counters": counters}


def _elements(n: int | None = None) -> list[dict]:
    count = len(_TITLES) if n is None else n
    return [
        {"key": f"e{i + 1}", "identity_sel": f'div[title="{_TITLES[i]}"]',
         "tag": "div", "text": _TITLES[i]}
        for i in range(count)
    ]


def _good(i: int) -> dict:
    return {"key": f"e{i + 1}", "selector": f'div[title="{_TITLES[i]}"]',
            "kind": "css", "why": "title 唯一"}


class _Scripted:
    """按脚本逐轮返回；脚本耗尽后一直返回同样的"全错"。"""

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.calls = 0

    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        self.calls += 1
        if not self.script:
            return ToolChatResult(final=None, turns=0, stop_reason=STOP_MAX_TURNS)
        step = self.script.pop(0)
        if isinstance(step, ToolChatResult):
            return step
        return ToolChatResult(final=step, turns=1, stop_reason=STOP_ALL_HIT,
                              usage=ChatUsage(100, 20, "fake-model"))


# ---------------------------------------------------------------------------
# T5-9 主流程
# ---------------------------------------------------------------------------


def test_full_flow_writes_partition_and_matches_contract(wired):
    provider = _Scripted([{"results": [_good(i) for i in range(4)]}])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider)

    assert out["written"] == 4
    assert out["requested"] == 4
    assert out["stop_reason"] == STOP_ALL_HIT
    assert out["turns"] == 1
    assert out["batches"] == 1
    assert len(out["items"]) == 4
    assert out["rejected"] == []
    assert out["unverified"] == []
    # 每条落盘条目字段齐全（§5.4 + §5.2 的 verified 四件套）
    item = out["items"][0]
    for field in ("key", "identity_sel", "selector", "kind", "confidence", "ai_why",
                  "verified", "level", "turns_used", "created_at"):
        assert field in item
    assert item["verified"] == {"evaluated": True, "status": "hit", "hits": 1,
                               "same_target": True}
    # 真落盘了，且在**复合键**分区里
    persisted = store.read_suggestions(_PAGE)["by_archive"]
    assert list(persisted) == [f"{_ARCHIVE}:{_REGION}"]
    assert len(persisted[f"{_ARCHIVE}:{_REGION}"]["items"]) == 4


def test_tree_is_built_exactly_once(wired):
    """★ 建树只调用一次（断言计数器）。lxml 每次重建 → 身份比较永远失败。"""
    provider = _Scripted([{"results": [_good(i) for i in range(4)]}])
    suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider)
    assert wired["counters"]["tree"] == 1


def test_two_regions_on_same_archive_do_not_overwrite(wired):
    """★ 分区键口径：同一归档的第二个 region **不能**覆盖第一个。

    这是 v3 §5.4 示例口径会造成的静默丢数据（r1 的候选消失、无任何报错）。
    """
    provider1 = _Scripted([{"results": [_good(i) for i in range(4)]}])
    suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider1)

    wired["region"]["id"] = "r-2"
    provider2 = _Scripted([{"results": [_good(i) for i in range(4)]}])
    suggest.suggest_region(_PAGE, _ARCHIVE, "r-2", _elements(), provider=provider2)

    by_archive = store.read_suggestions(_PAGE)["by_archive"]
    assert sorted(by_archive) == [f"{_ARCHIVE}:r-1", f"{_ARCHIVE}:r-2"]
    assert len(by_archive[f"{_ARCHIVE}:r-1"]["items"]) == 4, "r1 的候选必须还在"
    assert len(by_archive[f"{_ARCHIVE}:r-2"]["items"]) == 4
    # merged_partition 能同时看到两个 region 的条目
    merged = store.merged_partition(_PAGE, _ARCHIVE)
    assert merged is not None and len(merged["items"]) == 4


def test_partition_key_shape_is_isomorphic_to_store_sep(wired):
    assert suggest.partition_key("a" * 16, "r-1") == f"{'a' * 16}:r-1"
    assert store.PARTITION_SEP == ":"


def test_no_elements_raises_409(wired):
    """块里一个元素都求不到目标节点 → ``no_elements`` 409（不是空成功）。"""
    provider = _Scripted([])
    bad = [{"key": "e1", "identity_sel": 'div[title="不存在"]', "tag": "div"}]

    with pytest.raises(AIError) as exc:
        suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, bad, provider=provider)
    assert exc.value.error == "no_elements"
    assert exc.value.status == 409
    assert provider.calls == 0, "没有可分析元素时不该调模型"


def test_score_only_after_verification(wired):
    """★ 先校验再打分：``hit`` 才有置信度（且等于 ``confidence_of`` 的结果）。"""
    from traceview.view.confidence import confidence_of

    provider = _Scripted([{"results": [_good(0)]}])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(1),
                                 provider=provider)
    item = out["items"][0]
    expected, basis, _why = confidence_of(item["selector"])
    assert item["confidence"] == expected
    assert item["confidence_basis"] == basis
    assert item["confidence"] > 0


def test_unverified_has_zero_confidence(wired):
    """``unverified`` 一律 0 分 —— 没验过唯一性的 selector 不能拿规则分。"""
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(4)]
    provider = _Scripted([{"results": bad} for _ in range(4)])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(),
                                 provider=provider, max_turns=4)

    assert out["written"] == 0
    assert out["unverified"]
    for row in out["unverified_items"]:
        assert row["confidence"] == 0
        assert row["selector"] == "", "未验过的 selector 不能当可用候选露出去"
        assert row["last_selector"] == "div.file-name", "但最后一次尝试要留证据"


@pytest.mark.parametrize("status", ["unverified", "invalid_syntax", "miss",
                                    "wrong_target", "unknown", ""])
def test_score_gate_excludes_every_unverified_status(status):
    """★ 直接测打分闸门（语义 4 的最小单元）。

    ``SCORED_STATUSES`` 只含 ``hit`` / ``multi``，其余一律 ``(0, "", "")``。
    这条断言与 ``_unverified_entry`` 里硬编码的 0 是**两道独立的闸**：
    只测前者会被"条目构造时恰好写死 0"掩盖，只测后者会被"闸门放宽"掩盖。
    """
    score, basis, why = suggest._score(status, 'div[title="V11"]')
    assert (score, basis, why) == (0, "", "")


@pytest.mark.parametrize("status", ["hit", "multi"])
def test_score_gate_allows_verified_statuses(status):
    """``hit`` / ``multi`` 都算"有事实结论"，规则分照算（分数只看写法质量）。"""
    from traceview.view.confidence import confidence_of

    score, basis, _why = suggest._score(status, 'div[title="V11"]')
    assert score == confidence_of('div[title="V11"]')[0]
    assert score > 0
    assert basis


def test_scored_statuses_constant_is_narrow():
    """常量本身也要钉住：加进来一个 ``unverified`` 就是放开整个闸门。"""
    assert suggest.SCORED_STATUSES == frozenset({"hit", "multi"})


def test_multi_is_persisted_but_counted_as_unverified(wired):
    """★ ``multi``：落盘（标黄带 hits）且计入 ``unverified`` 桶 —— 两件事都成立。"""
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(4)]
    provider = _Scripted([{"results": bad} for _ in range(4)])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(),
                                 provider=provider, max_turns=4)

    assert out["unverified"] == ["e1", "e2", "e3", "e4"]
    row = out["unverified_items"][0]
    assert row["verified"]["status"] == "multi"
    assert row["verified"]["hits"] == 4, "「命中 N 个」是必须显示的事实（NFR-1）"
    part = store.read_partition(_PAGE, f"{_ARCHIVE}:{_REGION}")
    assert part is not None and len(part["unverified_items"]) == 4


# ---------------------------------------------------------------------------
# T5-10 分批与截断减半
# ---------------------------------------------------------------------------


def _wide_html(n: int) -> str:
    return "<html><body><div id='page-left'>{}</div></body></html>".format(
        "".join(f'<div class="file-name" title="T{i}">T{i}</div>' for i in range(n))
    )


def test_sixty_five_elements_split_into_three_batches(monkeypatch, data_root):
    """65 元素 → 3 批（30 + 30 + 5）。"""
    titles = [f"T{i}" for i in range(65)]
    tree = DomTree(lxml.html.fromstring(_wide_html(65)))
    _wire(monkeypatch, tree, titles, "r-1")

    # 每批只回自己那批的 key —— 一次性回全部会被 unknown_key 过滤掉。
    provider = _PerBatchProvider(titles)
    out = suggest.suggest_region(_PAGE, _ARCHIVE, "r-1", _els(titles), provider=provider)

    assert out["batches"] == 3
    assert out["requested"] == 65
    assert out["written"] == 65
    assert provider.calls == 3
    assert provider.sizes == [30, 30, 5]


def test_truncated_first_batch_splits_into_two(monkeypatch, data_root):
    """★ 第 1 批 truncated → 拆成 15+15 重试（30→15）。"""
    titles = [f"T{i}" for i in range(30)]
    tree = DomTree(lxml.html.fromstring(_wide_html(30)))
    _wire(monkeypatch, tree, titles, "r-1")

    provider = _SplitProvider(titles, truncate_first_call=True)
    out = suggest.suggest_region(_PAGE, _ARCHIVE, "r-1", _els(titles), provider=provider,
                                batch_size=30)

    assert out["written"] == 30
    assert out["stop_reason"] == STOP_ALL_HIT
    # 第 1 次 30 被截断，然后 15 + 15 各成功一次
    assert provider.sizes == [30, 15, 15]
    assert out["warnings"] == [] or all("截断" not in w for w in out["warnings"])


def test_truncated_twice_hits_split_cap(monkeypatch, data_root):
    """减半最多 2 次（30→15→8）：继续截断就标 unverified，不再烧钱。"""
    titles = [f"T{i}" for i in range(8)]
    tree = DomTree(lxml.html.fromstring(_wide_html(8)))
    _wire(monkeypatch, tree, titles, "r-1")

    provider = _AlwaysTruncated()
    out = suggest.suggest_region(_PAGE, _ARCHIVE, "r-1", _els(titles), provider=provider,
                                batch_size=8)

    assert out["stop_reason"] == STOP_ERROR
    assert sorted(out["unverified"]) == [f"e{i + 1}" for i in range(8)]
    assert out["written"] == 0
    # 8 → 4 → 2 之后就停了（MAX_SPLITS=2），不会对 1 个元素继续拆
    assert provider.calls <= 7


def test_one_batch_failure_does_not_stop_others(monkeypatch, data_root):
    """★ 单批失败不中断其他批（§9 最后一句）。"""
    titles = [f"T{i}" for i in range(60)]
    tree = DomTree(lxml.html.fromstring(_wide_html(60)))
    _wire(monkeypatch, tree, titles, "r-1")

    provider = _SecondBatchFails(titles)
    out = suggest.suggest_region(_PAGE, _ARCHIVE, "r-1", _els(titles), provider=provider,
                                batch_size=30)

    assert out["batches"] == 2
    assert out["written"] == 30, "第 1 批的成果必须保住"
    assert len(out["unverified"]) == 30
    assert any("调用失败" in w for w in out["warnings"])


# ---------------------------------------------------------------------------
# T5-11 requested 等式
# ---------------------------------------------------------------------------


def _assert_balance(out: dict) -> None:
    assert (
        out["written"]
        + len(out["rejected"])
        + len(out["gave_up"])
        + len(out["unverified"])
        == out["requested"]
    ), f"等式不平：{out['written']} + {len(out['rejected'])} + " \
       f"{len(out['gave_up'])} + {len(out['unverified'])} != {out['requested']}"


def test_requested_equation_all_hit(wired):
    provider = _Scripted([{"results": [_good(i) for i in range(4)]}])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider)
    _assert_balance(out)
    assert out["written"] == 4


def test_requested_equation_mixed_scenarios(wired):
    """一个场景里同时出现 hit / invalid / gave_up / 目标求不到 → 等式仍平。

    ★ ``multi`` 不在这一组里：它进 ``unverified`` 桶（见
      ``test_multi_is_persisted_but_counted_as_unverified``）。
    """
    els = _elements() + [
        {"key": "ghost", "identity_sel": 'div[title="不存在"]', "tag": "div"},
    ]
    first = [_good(0)]
    first.append({"key": "e2", "selector": 'div[title="没有这个"]', "kind": "css",
                  "why": ""})                                        # miss
    first.append({"key": "e3", "selector": "div.file-name >> nth=0", "kind": "css",
                  "why": ""})                                        # invalid_syntax
    provider = _Scripted([{"results": first, "give_up_keys": ["e4"]}])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, els, provider=provider,
                                 max_turns=1)

    assert out["requested"] == 5
    assert out["written"] == 1
    assert out["gave_up"] == ["e4"]
    assert {r["key"] for r in out["rejected"]} == {"e2", "e3", "ghost"}
    reasons = {r["key"]: r["reason"] for r in out["rejected"]}
    assert reasons["e2"] == "miss"
    assert reasons["e3"] == "invalid_syntax"
    assert reasons["ghost"] == "target_not_found"
    _assert_balance(out)


def test_requested_equation_max_turns(wired):
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(4)]
    provider = _Scripted([{"results": bad} for _ in range(4)])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(),
                                 provider=provider, max_turns=4)
    _assert_balance(out)


def test_requested_equation_batch_error(wired):
    provider = _Scripted([
        ToolChatResult(final=None, turns=1, stop_reason=STOP_ERROR,
                       error="HTTP 500", error_kind="upstream"),
    ])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider)
    assert out["stop_reason"] == STOP_ERROR
    _assert_balance(out)


def test_requested_equation_when_model_returns_nothing(wired):
    """模型一轮什么都没给 → 全部 unverified，等式仍平（不静默丢条）。"""
    provider = _Scripted([{"results": []} for _ in range(4)])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(),
                                 provider=provider, max_turns=4)
    _assert_balance(out)
    assert sorted(out["unverified"]) == ["e1", "e2", "e3", "e4"]


def test_response_exposes_requested_and_batches(wired):
    """``requested`` 必须给（否则看不出丢了多少）。"""
    provider = _Scripted([{"results": [_good(i) for i in range(4)]}])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider)
    for field in ("written", "requested", "batches", "turns", "stop_reason", "usage",
                  "items", "rejected", "missing", "gave_up", "unverified", "warnings"):
        assert field in out, f"响应缺字段 {field}"


def test_usage_in_response_and_partition(wired):
    provider = _Scripted([{"results": [_good(i) for i in range(4)]}])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(), provider=provider)
    assert out["usage"]["input_tokens"] == 100
    assert out["usage"]["output_tokens"] == 20
    part = store.read_partition(_PAGE, f"{_ARCHIVE}:{_REGION}")
    assert part is not None
    assert part["usage"]["input_tokens"] == 100
    assert part["region_id"] == _REGION
    assert part["requested"] == 4 and part["written"] == 4


# ---------------------------------------------------------------------------
# 测试辅助：按批构造 provider
# ---------------------------------------------------------------------------


def _wire(monkeypatch, tree: DomTree, titles: list[str], region_id: str) -> None:
    """给 65 元素那种测试铺一条最小可用的链路（不写几何、不截图）。"""
    ref = SnapshotRef(frame_id="frame@x", seq=3, phase="after", call_id="",
                      is_main_frame=True, storage_kind="jsonl", byte_offset=0,
                      byte_len=0)
    manifest = {"archive_key": _ARCHIVE, "source_trace_id": 7,
                "source_frame_id": "frame@x", "source_seq": 3, "source_phase": "after"}
    region = {"id": region_id, "sel": "#page-left", "name": "左", "kind": "left_rail",
              "boxes": {}}
    view_dict = {"viewport": {"w": 800, "h": 600}, "total_elements": len(titles),
                 "returned": len(titles), "elements": []}
    monkeypatch.setattr(ev, "resolve_archive_context", lambda p, a: (ref, manifest))
    monkeypatch.setattr(ev, "read_region", lambda p, r: region)
    monkeypatch.setattr(ev, "tree_for_archive", lambda key: tree)
    monkeypatch.setattr(ev, "_region_view_dict", lambda *a, **kw: view_dict)
    monkeypatch.setattr(
        "traceview.api.services_shot.render",
        lambda *a, **kw: {"png": None, "reason": "renderer_unavailable",
                          "detail": "未安装 playwright", "width": 0, "height": 0,
                          "hash8": "x", "shot_version": "shot/1"},
    )


def _els(titles: list[str]) -> list[dict]:
    return [
        {"key": f"e{i + 1}", "identity_sel": f'div[title="{t}"]', "tag": "div",
         "text": t}
        for i, t in enumerate(titles)
    ]


def _keys_in(user: str, titles: list[str]) -> list[int]:
    """从 prompt 里认出**这一轮给了哪些下标**。

    ★ 不能对 ``div[title="T0"]`` 做子串匹配：prompt 里元素是 JSON 序列化的，
      引号被转义成 ``div[title=\\"T0\\"]``，子串对不上。这里按 key 认
      （``"key":"e3"`` 这种形态在 JSON 里是稳定的），再用 titles 换算下标。
    """
    import re

    found: list[int] = []
    for match in re.finditer(r'"key"\s*:\s*"(e\d+)"', user):
        index = int(match.group(1)[1:]) - 1
        if 0 <= index < len(titles):
            found.append(index)
    return sorted(set(found))


class _PerBatchProvider:
    """只回**本轮 prompt 里出现的那些 key**，并记录每次调用的批次大小。"""

    def __init__(self, titles: list[str]) -> None:
        self.titles = titles
        self.calls = 0
        self.sizes: list[int] = []

    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        self.calls += 1
        idx = _keys_in(user, self.titles)
        self.sizes.append(len(idx))
        return ToolChatResult(
            final={"results": [
                {"key": f"e{i + 1}", "selector": f'div[title="{self.titles[i]}"]',
                 "kind": "css", "why": ""} for i in idx
            ]},
            turns=1, stop_reason=STOP_ALL_HIT, usage=ChatUsage(10, 2, "m"),
        )


class _SplitProvider(_PerBatchProvider):
    """第一次调用返回 truncated，之后按批正常返回。"""

    def __init__(self, titles: list[str], *, truncate_first_call: bool = True) -> None:
        super().__init__(titles)
        self.truncate_first_call = truncate_first_call
        self._truncated = False

    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        idx = _keys_in(user, self.titles)
        if self.truncate_first_call and not self._truncated:
            self._truncated = True
            self.calls += 1
            self.sizes.append(len(idx))
            return ToolChatResult(final=None, turns=1, stop_reason=STOP_ERROR,
                                  error="输出被 max_tokens 截断",
                                  error_kind="truncated")
        self.calls += 1
        self.sizes.append(len(idx))
        return ToolChatResult(
            final={"results": [
                {"key": f"e{i + 1}", "selector": f'div[title="{self.titles[i]}"]',
                 "kind": "css", "why": ""} for i in idx
            ]},
            turns=1, stop_reason=STOP_ALL_HIT, usage=ChatUsage(10, 2, "m"),
        )


class _AlwaysTruncated:
    def __init__(self) -> None:
        self.calls = 0

    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        self.calls += 1
        return ToolChatResult(final=None, turns=1, stop_reason=STOP_ERROR,
                              error="输出被 max_tokens 截断",
                              error_kind="truncated")


class _SecondBatchFails(_PerBatchProvider):
    """第 2 批（第 2 次调用）返回 upstream error。"""

    def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
        first = self.calls == 0
        out = super().chat_with_tools(system=system, user=user, tools=tools,
                                      run_tool=run_tool, max_turns=max_turns,
                                      timeout=timeout)
        if first:
            return out
        return ToolChatResult(final=None, turns=1, stop_reason=STOP_ERROR,
                              error="HTTP 500", error_kind="upstream")