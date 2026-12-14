"""快照引用：解析 + 两条路读到同一份 DOM。

★ 这一层的核心不变式只有一条：

> 同一份快照，不论走"归档"还是"虚拟引用"，读到的 DOM 必须是同一份。

因为上层（四态判定、转移结论）完全不知道引用是什么种类，它只拿到 DOM。
这条一旦破，同一份数据会给出两套结论，而两边都"看起来正常"。
"""
from __future__ import annotations

import pytest

from traceview.api import services_snapshot_ref as sref

# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


def test_parse_archive_with_and_without_prefix():
    """``arc:`` 前缀可省略 —— 这是**兼容性承诺**。

    ``/diff?left=&right=`` 的现有调用方传的就是裸 ``archive_key``，
    行为不许变。
    """
    with_prefix = sref.parse_ref("arc:abc123")
    bare = sref.parse_ref("abc123")
    assert with_prefix.is_archive and bare.is_archive
    assert with_prefix.archive_key == bare.archive_key == "abc123"


def test_parse_trace_ref():
    ref = sref.parse_ref("trc:5:frame@main:2:after")
    assert ref.is_trace
    assert (ref.trace_id, ref.frame_id, ref.seq, ref.phase) == (
        5,
        "frame@main",
        2,
        "after",
    )


@pytest.mark.parametrize(
    "raw",
    [
        "",  # 空
        "   ",  # 纯空白
        "trc:",  # 什么都没有
        "trc:5:frame@main:2",  # 少一个字段
        "trc:5:frame@main:2:after:extra",  # 多一个字段
        "trc:abc:frame@main:2:after",  # trace_id 非整数
        "trc:0:frame@main:2:after",  # trace_id 非正
        "trc:5::2:after",  # frame_id 空
        "trc:5:frame@main:abc:after",  # seq 非整数
        "trc:5:frame@main:-1:after",  # seq 负（虚拟不接受"自动"）
        "trc:5:frame@main:2:whenever",  # phase 非法
        "arc:",  # 前缀后面空
    ],
)
def test_parse_rejects_bad_refs(raw: str):
    """★ 非法引用必须**尽早**报错。

    放过一个拼错的 ref，它会在读盘/查库那一步才失败，而那时的错误信息
    已经指不回入参了 —— 表现为"这个页面没有数据"，而不是"你参数写错了"。
    """
    with pytest.raises(sref.RefError):
        sref.parse_ref(raw)


def test_error_message_tells_you_the_format():
    """报错必须带上**合法格式**，否则调用方只能猜。"""
    with pytest.raises(sref.RefError) as err:
        sref.parse_ref("trc:5:bogus")
    assert "trc:<trace_id>:<frame_id>:<seq>:<phase>" in str(err.value)


def test_ref_roundtrip():
    """``parse`` → ``ref_to_str`` → ``parse`` 必须回到同一个引用。"""
    for raw in ("trc:5:frame@main:2:after", "arc:abc123"):
        first = sref.parse_ref(raw)
        again = sref.parse_ref(sref.ref_to_str(first))
        assert again.kind == first.kind
        assert again.archive_key == first.archive_key
        assert again.trace_id == first.trace_id
        assert again.frame_id == first.frame_id
        assert again.seq == first.seq
        assert again.phase == first.phase


def test_label_is_human_readable():
    """界面上要显示选中了哪一屏，`label()` 必须说人话。"""
    assert sref.parse_ref("arc:abc123").label() == "abc123"
    assert sref.parse_ref("trc:5:frame@main:2:after").label() == "trace 5 · after@2"


# ---------------------------------------------------------------------------
# 加载：两条路读到同一份 DOM
# ---------------------------------------------------------------------------


@pytest.fixture
def real_archive():
    """真实库里的一份归档 key；没有就跳过。"""
    from traceview.api import services_materialize

    for item in services_materialize.list_archives():
        key = str(item.get("archive_key") or "")
        if key:
            return key
    pytest.skip("库里没有任何归档")


def test_missing_archive_returns_none_not_raise():
    """读不到返回 ``None``（调用方据此报 ``unsupported``），不抛。

    ★ 与"入参格式错"严格分开：格式错抛 :class:`RefError`（422），
      读不到返回 ``None``（结论是 ``invalid``）。混起来会让"引用格式写错"
      显示成"页面数据没了"。
    """
    assert sref.load_html(sref.parse_ref("arc:definitely_not_here")) is None
    assert sref.load_html(sref.parse_ref("trc:999999:frame@main:0:after")) is None


def test_archive_html_is_node_array(real_archive):
    """归档那条路拿到的是 ``[tag, attrs, ...children]`` 结构。"""
    html = sref.load_html(sref.parse_ref(f"arc:{real_archive}"))
    assert isinstance(html, list) and html
    assert isinstance(html[0], str)


def test_viewport_for_archive_is_none(real_archive):
    """归档侧返回 ``None`` —— 它的视口由 ``services_diff`` 从 manifest 读。

    ★ 不在这里"顺手也实现一份"：同一个数在两处各算一遍，漂移之后
      "对比视图里两屏宽度不一致"会变得无法解释。
    """
    assert sref.viewport_of(sref.parse_ref(f"arc:{real_archive}")) is None


def _source_of(archive_key: str) -> dict | None:
    """从归档 manifest 反查它来自哪个 ``(trace_id, frame_id, seq, phase)``。

    ★ 字段名是 ``source_trace_id`` / ``source_frame_id`` / ``source_seq`` /
      ``source_phase`` —— **不是**裸 ``trace_id``。manifest 里的 ``source_*``
      前缀是刻意的：那些是"这份归档从哪来"的记录，与归档自身的 key 是两回事。
      按裸名取会恒拿不到值，于是下面那条核心断言被静默 skip 掉
      （实测踩到：两个用例都"跳过"，看起来绿了，其实一次也没验）。
    """
    from traceview.store import layout

    path = layout.archive_manifest(archive_key)
    if not path.is_file():
        return None
    import json

    meta = json.loads(path.read_text(encoding="utf-8"))
    trace_id = meta.get("source_trace_id")
    frame_id = meta.get("source_frame_id")
    seq = meta.get("source_seq")
    if not trace_id or not frame_id or seq is None:
        return None
    return {
        "trace_id": int(trace_id),
        "frame_id": str(frame_id),
        "seq": int(seq),
        "phase": str(meta.get("source_phase") or "after"),
    }


def test_virtual_and_archive_read_the_same_dom(real_archive):
    """★ 核心不变式：同一份快照，虚拟引用与归档读到**同一份** DOM。

    做法：拿一份真实归档，反查它属于哪个 ``(trace_id, frame_id, seq, phase)``，
    再用 ``trc:`` 引用读一次，两份 node-array 必须相等。

    ★ 这条会**真的读两份 6-8MB 的 DOM**，所以它证明的不只是"函数能跑"，
      而是"两条路径对同一份数据给出同一个结果"——上层的一切结论都建立在这上面。
    ★ 反查不到来源时**不能 skip 了事**：那会让这条最重要的断言永久失效。
      所以下面显式 assert，宁可红。
    """
    from traceview.api import services_fingerprint

    src = _source_of(real_archive)
    assert src is not None, (
        f"归档 {real_archive} 的 manifest 没有 source_* 字段，无法验证核心不变式"
    )
    trc = sref.parse_ref(
        f"trc:{src['trace_id']}:{src['frame_id']}:{src['seq']}:{src['phase']}"
    )
    virtual_html = sref.load_html(trc)
    assert virtual_html is not None, "虚拟引用读不到 —— trace 可能已删"

    archive_html = services_fingerprint.load_html_for_archive(real_archive)
    assert archive_html is not None
    assert virtual_html == archive_html, (
        "同一份快照，虚拟引用与归档读到的 DOM 不一致 —— "
        "上层会因此给出两套结论"
    )


def test_viewport_for_virtual_ref(real_archive):
    """虚拟侧必须问出**真实**视口（不能给默认值）。

    对比视图两侧用同一个 scale；一方视口猜错，会让"同一块在两屏里看起来
    不同宽"—— 那是缩放造成的假差异。
    """
    src = _source_of(real_archive)
    assert src is not None, "manifest 没有 source_* 字段"
    vp = sref.viewport_of(
        sref.parse_ref(
            f"trc:{src['trace_id']}:{src['frame_id']}:{src['seq']}:{src['phase']}"
        )
    )
    assert vp is not None, "虚拟引用读不到视口"
    assert vp["w"] > 0 and vp["h"] > 0
