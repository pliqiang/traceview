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


def _multi(i: int) -> dict:
    """会给成 ``multi`` 的候选：``div.file-name`` 命中所有同族元素（>1）。

    用途：让服务端判定出「命中 N 个」这个**已评估**的结论
    （``evaluated=True`` / ``status="multi"``），从而验证它被算作
    「模型给过候选」而不是「漏条」。
    """
    return {"key": f"e{i + 1}", "selector": "div.file-name",
            "kind": "css", "why": "撞车"}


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
                                    "wrong_target", "unknown", "", "multi"])
def test_score_gate_excludes_every_unverified_status(status):
    """★ 直接测打分闸门（语义 4 的最小单元）。

    ``SCORED_STATUSES`` 只含 ``hit``，其余一律 ``(0, "", "")``。

    ★ 含 ``multi``（M5 复核观察项 1）：命中多个**不算**通过校验，不能给分。
      生产路径里 ``multi`` 走 ``_unverified_entry`` 并硬编码 0 分，所以这条
      断言与那条路径是两道独立的闸：只测前者会被"条目构造时写死 0"掩盖，
      只测后者会被"闸门放宽"掩盖。
    """
    score, basis, why = suggest._score(status, 'div[title="V11"]')
    assert (score, basis, why) == (0, "", "")


def test_score_gate_allows_hit_only():
    """只有 ``hit`` 能拿分（``_item_entry`` 的唯一调用传的就是它）。"""
    from traceview.view.confidence import confidence_of

    score, basis, _why = suggest._score("hit", 'div[title="V11"]')
    assert score == confidence_of('div[title="V11"]')[0]
    assert score > 0
    assert basis


def test_scored_statuses_constant_is_narrow():
    """常量本身也要钉住：加进来一个 ``multi`` / ``unverified`` 就是放开闸门。"""
    assert suggest.SCORED_STATUSES == frozenset({"hit"})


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


def test_partition_persists_unverified_and_missing_lists(wired):
    """★ `unverified` / `missing` 也要落盘（M6 复核建议 2）。

    ★ 为什么：这两个字段原先只出现在 POST 响应里，从磁盘读回的分区上恒为
      缺省 —— 同一个字段在"刚分析完"和"刷新之后"两条读路径上形状不同，
      而人只会觉得"数据没保存"。聚合读（`merged_partition`）现在会把它们
      合并去重，前提是磁盘上真的有。
    """
    # 全部给多命中 → 进 unverified；再让一个 key 从不出现 → 进 missing
    bad = [{"key": f"e{i + 1}", "selector": "div.file-name", "kind": "css", "why": ""}
           for i in range(3)]
    provider = _Scripted([{"results": bad} for _ in range(4)])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(),
                                 provider=provider, max_turns=4)

    part = store.read_partition(_PAGE, f"{_ARCHIVE}:{_REGION}")
    assert part is not None
    # 与响应里的形状一致（不是"响应有、盘上没有"）
    assert part["unverified"] == out["unverified"]
    assert part["missing"] == out["missing"]
    assert isinstance(part["unverified"], list)
    assert isinstance(part["missing"], list)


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


# ---------------------------------------------------------------------------
# M5 复核 F1：give_up_keys 必须与 pending 求交集（否则幻觉 key 破坏等式）
# ---------------------------------------------------------------------------


def test_hallucinated_give_up_key_does_not_break_equation(wired):
    """★★ F1 回归：模型给出**请求里不存在**的 give_up key 时，等式必须仍成立。

    复核者复现的原始场景：

        3 个元素 + {"results":[e1 正确], "give_up_keys":["完全不存在的key"]}
        written(1) + rejected(0) + gave_up(1) + unverified(1) = 4 ≠ requested(3)

    ``SuggestResult.give_up_keys`` 没有"必须属于本批"的结构约束，模型可以回
    任意字符串，而多轮对话里给出幻觉 key 是常见行为。修法是在
    ``run_tool_loop`` 里与**当轮 pending** 求交集，在 ``_assemble`` 里再按
    请求 key 全集夹一道。
    """
    provider = _Scripted([
        {"results": [_good(0)], "give_up_keys": ["完全不存在的key"]},
        {"results": [_good(1)]},
        {"results": [_good(2)]},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=3)

    assert "完全不存在的key" not in out["gave_up"], "幻觉 key 不能被当成放弃"
    assert out["gave_up"] == []
    assert out["written"] == 3
    _assert_balance(out)


def test_hallucinated_give_up_key_alone_keeps_all_unverified(wired):
    """模型**只**回幻觉 give_up、不给任何合法候选 → 3 条全 unverified，等式仍平。"""
    provider = _Scripted([
        {"results": [_good(0)], "give_up_keys": ["ghost-a", "ghost-b"]},
        {"results": [], "give_up_keys": ["ghost-a"]},
        {"results": [], "give_up_keys": ["ghost-c"]},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=3)

    assert out["gave_up"] == []
    assert sorted(out["unverified"]) == ["e2", "e3"]
    _assert_balance(out)


def test_give_up_of_already_accepted_key_is_ignored(wired):
    """已通过的 key 出现在 give_up_keys 里也不能撤销（锁定语义）。"""
    provider = _Scripted([
        {"results": [_good(0), _good(1)],
         "give_up_keys": ["e1", "e3"]},          # e1 已 hit，e3 是真放弃
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=2)

    assert out["written"] == 2
    assert out["gave_up"] == ["e3"]
    _assert_balance(out)


def test_loop_level_give_up_filters_hallucinations():
    """循环层也要挡：``run_tool_loop`` 返回的 ``gave_up`` 不含幻觉 key。"""
    import lxml.html

    from traceview.api.services_ai_provider import STOP_ALL_HIT as _ALL
    from traceview.view.dom_lxml import DomTree as _Tree

    titles = ["A", "B"]
    tree = _Tree(lxml.html.fromstring(
        "<html><body><div id='r'>"
        + "".join(f'<div class="file-name" title="{t}">{t}</div>' for t in titles)
        + "</div></body></html>"
    ))
    targets = {f"e{i + 1}": tree.css(f'div[title="{t}"]')[0]
               for i, t in enumerate(titles)}
    batch = [{"key": f"e{i + 1}", "identity_sel": f'div[title="{t}"]', "tag": "div"}
             for i, t in enumerate(titles)]

    class _P:
        def chat_with_tools(self, *, system, user, tools, run_tool, max_turns, timeout):
            return ToolChatResult(
                final={"results": [
                    {"key": "e1", "selector": 'div[title="A"]', "kind": "css", "why": ""}
                ], "give_up_keys": ["nope", "e2"]},
                turns=1, stop_reason=_ALL, usage=ChatUsage(1, 1, "m"),
            )

    out = suggest.run_tool_loop(batch, tree, targets, provider=_P())  # type: ignore[arg-type]
    assert out["gave_up"] == ["e2"], "只保留本批 pending 里的 key"
    assert sorted(out["accepted"]) == ["e1"]


# ---------------------------------------------------------------------------
# F1 的第二层防御（_assemble 自己也要挡）
#
# ★ 为什么要单独测 `_assemble`：它是纯函数，正常流程下进入它的 `gave_up`
#   已经被 `run_tool_loop` 过滤过（所以路径层测试打不到这一层防御）。
#   但 `_assemble` 是**响应契约的最后一道**：如果将来有人绕过 `run_tool_loop`
#   直接组装（或给它一份手搓的 results），这一层必须仍然守住等式。
#   直接喂它一份带幻觉/已通过 key 的 `results`，把它钉住。
# ---------------------------------------------------------------------------


def _fake_evidence(excluded: list[dict] | None = None):
    """`_assemble` 只读 `evidence.excluded` / `evidence.budget` / `screenshot`。"""
    from traceview.api.services_ai_evidence import Evidence

    return Evidence(
        block={}, elements=[], budget={}, screenshot=None,
        excluded=list(excluded or []),
    )


def _fake_loop_result(*, gave_up: list[str] | None = None,
                      accepted: dict | None = None,
                      verdicts: dict | None = None, attempts: dict | None = None,
                      missing: list[str] | None = None) -> dict:
    """伪造一份 ``run_tool_loop`` 的返回值（只填 ``_assemble`` 会读的字段）。"""
    from traceview.api.services_ai_provider import ChatUsage as _U

    return {
        "final": None, "turns": 1, "trace": [], "usage": _U(1, 1, "m"),
        "stop_reason": "all_hit", "unverified_keys": [], "gave_up": list(gave_up or []),
        "accepted": dict(accepted or {}), "verdicts": dict(verdicts or {}),
        "attempts": dict(attempts or {}), "missing": list(missing or []),
        "error": "", "error_kind": "",
    }


def test_assemble_drops_give_up_keys_outside_request():
    """★ F1 第二层：`_assemble` 收到的 `gave_up` 若含请求外的 key，必须被丢掉。"""
    elements = [
        {"key": "e1", "identity_sel": "div:nth-of-type(1)"},
        {"key": "e2", "identity_sel": "div:nth-of-type(2)"},
        {"key": "e3", "identity_sel": "div:nth-of-type(3)"},
    ]
    item = suggest.SuggestItem(key="e1", selector='div[title="A"]', kind="css")
    results = [_fake_loop_result(
        gave_up=["完全不存在的key", "e2"],
        accepted={"e1": (item, 1)},
    )]

    out = suggest._assemble(
        results, evidence=_fake_evidence(), page_key="p", archive_key="a" * 16,
        region_id="r", elements=elements, warnings=[], model="m",
    )

    assert "完全不存在的key" not in out["gave_up"]
    assert out["gave_up"] == ["e2"]
    assert (
        out["written"] + len(out["rejected"]) + len(out["gave_up"])
        + len(out["unverified"])
        == out["requested"] == 3
    )


def test_assemble_drops_give_up_of_accepted_keys():
    """★ F1 第二层：已通过的 key 出现在 `gave_up` 里也不能被撤销。"""
    elements = [
        {"key": "e1", "identity_sel": "div:nth-of-type(1)"},
        {"key": "e2", "identity_sel": "div:nth-of-type(2)"},
    ]
    item = suggest.SuggestItem(key="e1", selector='div[title="A"]', kind="css")
    results = [_fake_loop_result(
        gave_up=["e1"],                       # e1 已 accepted
        accepted={"e1": (item, 1)},
        verdicts={"e2": {"status": "miss", "hits": 0, "same_target": False,
                         "rule": ""}},
    )]

    out = suggest._assemble(
        results, evidence=_fake_evidence(), page_key="p", archive_key="a" * 16,
        region_id="r", elements=elements, warnings=[], model="m",
    )

    assert out["written"] == 1
    assert out["gave_up"] == []
    assert [r["key"] for r in out["rejected"]] == ["e2"]


# ---------------------------------------------------------------------------
# M5 复核 F2：服务层必须自己防重复 key（HTTP 层那道挡不住直调）
# ---------------------------------------------------------------------------


def test_duplicate_keys_raise_bad_request_at_service_layer(wired):
    """★ F2：``suggest_region`` 是导出的公共入口，重复 key 必须 400。

    只靠 HTTP 层的 ``SuggestRegionBody._keys_unique`` 不够：等式是**服务层**
    的承诺。重复 key 会让 ``identity`` 后写覆盖先写（只剩 1 条），
    而 ``requested = len(elements)`` 仍算 2 —— 等式当场破。
    """
    dup = [
        {"key": "e1", "identity_sel": 'div[title="信创V8"]', "tag": "div"},
        {"key": "e1", "identity_sel": 'div[title="开放平台"]', "tag": "div"},
    ]

    with pytest.raises(AIError) as exc:
        suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, dup, provider=_Scripted([]))

    assert exc.value.error == "bad_request"
    assert exc.value.status == 400
    assert "e1" in exc.value.detail


def test_empty_key_raises_bad_request(wired):
    with pytest.raises(AIError) as exc:
        suggest.suggest_region(
            _PAGE, _ARCHIVE, _REGION,
            [{"identity_sel": 'div[title="信创V8"]', "tag": "div"}],
            provider=_Scripted([]),
        )
    assert exc.value.error == "bad_request"
    assert exc.value.status == 400


def test_duplicate_keys_rejected_before_touching_archive(wired, monkeypatch):
    """校验必须在**任何 IO 之前** —— 否则坏请求会先建树/读归档再报错。"""
    from traceview.api import services_ai_evidence as ev_mod

    called: list[str] = []

    def _spy(*_a, **_kw):
        called.append("resolve")
        raise AssertionError("重复 key 不该走到 resolve_archive_context")

    monkeypatch.setattr(ev_mod, "resolve_archive_context", _spy)

    with pytest.raises(AIError):
        suggest.suggest_region(
            _PAGE, _ARCHIVE, _REGION,
            [{"key": "e1", "identity_sel": "div"}, {"key": "e1", "identity_sel": "div"}],
            provider=_Scripted([]),
        )
    assert called == []


# ---------------------------------------------------------------------------
# M5 复核 F3：missing 是单轮语义，终态必须剔除已补回的 key
# ---------------------------------------------------------------------------


def test_missing_excludes_keys_recovered_in_later_round(wired):
    """★ F3：第 1 轮漏 e2、第 2 轮补上 → ``missing`` 里不能还有 e2。

    否则响应自相矛盾：``missing=['e2']`` 同时 ``items`` 含 e2，
    前端会显示"模型漏了 e2"而 e2 明明在里面。
    """
    provider = _Scripted([
        {"results": [_good(0)]},              # 第 1 轮只给 e1，漏 e2/e3
        {"results": [_good(1), _good(2)]},    # 第 2 轮补上
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=4)

    assert out["written"] == 3
    assert out["missing"] == [], f"补回来的 key 不该留在 missing：{out['missing']}"
    _assert_balance(out)


def test_missing_excludes_keys_that_only_ever_got_multi(wired):
    """★★ 二次复核必修 1 残留 A：模型给过 ``multi`` 的 key 不算"漏条"。

    场景：4 元素；第 1 轮 e1 正确 + e2/e3/e4 都给 ``div.file-name``（multi）；
    第 2-4 轮只补 e3/e4，把 e2 漏掉。

    e2 明明**给过候选**（命中多个、``evaluated=True``、已落进
    ``unverified_items``），只是后续轮次没再提它。若它留在 ``missing`` 里，
    前端会把「命中 N 个待人工确认」误显示成「模型漏了这条」。
    """
    # 本 fixture 的 _HTML 有 len(_TITLES) 个同族 file-name → div.file-name 全命中
    family = len(_TITLES)
    provider = _Scripted([
        {"results": [_good(0),
                     _multi(1), _multi(2), _multi(3)]},   # e2-e4 都是 multi
        {"results": [_good(2), _good(3)]},                 # 只补 e3/e4，漏 e2
        {"results": [_good(2), _good(3)]},
        {"results": [_good(2), _good(3)]},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(4),
                                 provider=provider, max_turns=4)

    assert out["missing"] == [], f"给过 multi 的 key 不算漏条：{out['missing']}"
    # e2 仍然在 unverified 里（它确实没通过唯一性校验），但**不在** missing
    assert "e2" in out["unverified"]
    row = next(r for r in out["unverified_items"] if r["key"] == "e2")
    assert row["verified"]["status"] == "multi"
    assert row["verified"]["hits"] == family
    assert row["verified"]["evaluated"] is True
    _assert_balance(out)


def test_missing_excludes_gave_up_keys(wired):
    """★★ 二次复核必修 1 残留 B：模型主动放弃的 key 不能同时出现在 ``missing``。

    场景：第 1 轮 e1 正确 + ``give_up_keys=["e2"]``，e3 从未给出。

    期望 ``gave_up=['e2']`` 且 ``missing=['e3']`` —— e2 是"放弃"，不是"漏条"，
    两条同时出现会让前端显示矛盾的状态。
    """
    provider = _Scripted([
        {"results": [_good(0)], "give_up_keys": ["e2"]},
        {"results": []},
        {"results": []},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=2)

    assert out["gave_up"] == ["e2"]
    assert "e2" not in out["missing"], "放弃的 key 不能也算漏条"
    assert sorted(out["missing"]) == ["e3"]
    _assert_balance(out)


def test_missing_excludes_candidate_that_was_rejected(wired):
    """给过候选但被判 miss 的 key 也不算"漏条"（它进 ``rejected``）。"""
    provider = _Scripted([
        {"results": [_good(0),
                     {"key": "e2", "selector": 'div[title="没有这个"]',
                      "kind": "css", "why": ""}]},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(2),
                                 provider=provider, max_turns=1)

    assert [r["key"] for r in out["rejected"]] == ["e2"]
    assert out["missing"] == []
    _assert_balance(out)


def test_missing_reports_key_never_proposed_at_all(wired):
    """⭐ 边界：**从头到尾一次都没给过**的 key 必须仍在 ``missing`` 里。

    这是 F3 两次修正都在守的边界 —— 别把字段搞成恒空。只给 e1，
    e2/e3 一次都没出现在任何一轮的 ``results`` 里。
    """
    provider = _Scripted([
        {"results": [_good(0)]},
        {"results": [_good(0)]},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=2)

    assert sorted(out["missing"]) == ["e2", "e3"], "never-seen 的 key 必须报出来"
    # 它们同时也在 unverified 里 —— 不矛盾（一个说没验过、一个说没试过）
    assert sorted(out["unverified"]) == ["e2", "e3"]
    _assert_balance(out)


# ---------------------------------------------------------------------------
# F3 终态口径的**单元级**双保险（直接喂 _assemble）
#
# ★ 为什么要单独测 `_assemble`：`missing` 在循环层是**累计**的中间态
#   （"某轮没返回过"），终态过滤只发生在 `_assemble`。路径测试能覆盖它，
#   但一旦 `_assemble` 的过滤规则被改错，路径测试要跑完 4 轮才发现；
#   直接喂它伪造的 results 能把口径钉在最小单元上。
# ---------------------------------------------------------------------------


def test_assemble_missing_drops_multi_only_keys():
    """残留 A 的单元级：``verdicts`` 里有的 key（被判定过，含 multi）不算漏条。"""
    item = suggest.SuggestItem(key="e1", selector='div[title="A"]', kind="css")
    els = [{"key": f"e{i}", "identity_sel": "div"} for i in (1, 2, 3)]
    results = [_fake_loop_result(
        accepted={"e1": (item, 1)},
        verdicts={"e2": {"status": "multi", "hits": 8, "same_target": False,
                         "rule": ""}},
        missing=["e2"],
    )]

    out = suggest._assemble(
        results, evidence=_fake_evidence(), page_key="p", archive_key="a" * 16,
        region_id="r", elements=els, warnings=[], model="m",
    )

    assert out["missing"] == []
    assert "e2" in out["unverified"], "它仍在 unverified（确实没通过唯一性）"


def test_assemble_missing_drops_gave_up_keys():
    """残留 B 的单元级：放弃的 key 不算漏条，但其他 never-seen 的仍在。"""
    item = suggest.SuggestItem(key="e1", selector='div[title="A"]', kind="css")
    els = [{"key": f"e{i}", "identity_sel": "div"} for i in (1, 2, 3)]
    results = [_fake_loop_result(
        accepted={"e1": (item, 1)}, gave_up=["e2"], missing=["e2", "e3"],
    )]

    out = suggest._assemble(
        results, evidence=_fake_evidence(), page_key="p", archive_key="a" * 16,
        region_id="r", elements=els, warnings=[], model="m",
    )

    assert out["gave_up"] == ["e2"]
    assert out["missing"] == ["e3"]


def test_assemble_missing_drops_keys_with_attempts():
    """``attempts`` 里有的 key 也算"给过"（防 ``verdicts`` 缺项的兜底）。"""
    item = suggest.SuggestItem(key="e1", selector='div[title="A"]', kind="css")
    att = suggest.SuggestItem(key="e2", selector="div.bad", kind="css")
    els = [{"key": f"e{i}", "identity_sel": "div"} for i in (1, 2)]
    results = [_fake_loop_result(
        accepted={"e1": (item, 1)}, attempts={"e2": att}, missing=["e2"],
    )]

    out = suggest._assemble(
        results, evidence=_fake_evidence(), page_key="p", archive_key="a" * 16,
        region_id="r", elements=els, warnings=[], model="m",
    )

    assert out["missing"] == []


def test_missing_still_reports_keys_never_recovered(wired):
    """确实一直没给的 key 仍要在 ``missing`` 里（不能为了干净就全清掉）。

    ★ 这条守着 F3 修复的**边界**：如果按"所有已落盘 key"过滤，``missing``
      会永远是空数组（因为每个请求 key 最终都会落进某个桶）—— 一个永远为
      空的字段等于没有。真正的口径是"模型**从头到尾都没给过**"。
    """
    provider = _Scripted([
        {"results": [_good(0)]},
        {"results": [_good(0)]},
    ])

    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=2)

    assert sorted(out["missing"]) == ["e2", "e3"]
    # 这两个 key 同时也在 unverified 里 —— 不矛盾：一个说"没验过"，
    # 一个说"模型一次都没试"。
    assert sorted(out["unverified"]) == ["e2", "e3"]
    _assert_balance(out)


def test_missing_never_overlaps_written_items(wired):
    """F3 的硬约束：已落盘（items）的 key **绝不能**出现在 missing 里。"""
    provider = _Scripted([
        {"results": [_good(0)]},               # 漏 e2/e3
        {"results": [_good(1), _good(2)]},     # 全补上
    ])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider, max_turns=4)
    written = {row["key"] for row in out["items"]}
    assert written == {"e1", "e2", "e3"}
    assert written & set(out["missing"]) == set()


def test_missing_is_subset_of_requested_keys(wired):
    """``missing`` 不能含请求外的 key（模型回幻觉 key 时也一样）。"""
    provider = _Scripted([{"results": [_good(0), _good(1), _good(2)]}])
    out = suggest.suggest_region(_PAGE, _ARCHIVE, _REGION, _elements(3),
                                 provider=provider)
    assert set(out["missing"]) <= {"e1", "e2", "e3"}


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