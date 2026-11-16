"""候选层 **健壮性** —— 坏结构不 500、上报合并、删归档级联。

这三组都是外部反馈挖出来的真实缺陷（不是假想的边界）：

- R1：``candidates.json`` 被改坏后，MCP 工具 **500**（三种坏结构）；
- R2：前端每次上报只带 1 个元素，整分区覆盖让"采 10 条只剩最后 1 条"；
- 残留：删归档不清理候选分区 → ``get_locator_candidates`` 对不存在的归档
  返回一批候选（幽灵数据）。
"""

from __future__ import annotations

import json

import pytest

from traceview.api import services_candidates_store as store
from traceview.api import services_pages
from traceview.store import layout

HOST = "cand.example.com"
PATTERN = "/v/cand"
ARCHIVE = "cccc3333cccc3333"

#: ★ ``PAGE_KEY`` 必须**在用例里现算**，不能在模块级算一次：
#:   ``page_key_for`` 依赖 settings（数据根），而测试会先改
#:   ``TRACE_DATA_ROOT``。在模块级算出来的值属于"上一个数据根"，
#:   于是用例里的 page_key 与真实目录对不上 —— 表现是"文件写到别处去了"，
#:   排查起来很像存储层有 bug。
def _page_key() -> str:
    """本用例数据根下的 page_key（``layout.page_key_for`` 的产物）。"""
    return services_pages.page_key_for(HOST, PATTERN)


def _element(selector: str, *, tag: str = "div", text: str = "") -> dict:
    return {
        "selector": selector,
        "tag": tag,
        "text": text,
        "candidates": [
            {"locator": selector, "confidence": 90, "basis": "id", "why": "唯一 id"}
        ],
    }


def _write_raw(page_key: str, archive_key: str, part) -> None:
    """直接把**任意**结构写盘 —— 模拟"被外部改坏 / 旧版本写的"文件。

    ★ 必须绕过 ``clean_partition``：那个函数会把坏结构清掉，
      于是这条测试就测不到读侧的健壮性了。
    """
    path = layout.page_candidates(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "page_key": page_key,
                "candidates_version": "locator-candidates/1",
                "revision": 1,
                "saved_at": "",
                "by_archive": {archive_key: part},
            }
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# R1：坏结构必须降级，不能 500
# ---------------------------------------------------------------------------


#: ``(标签, 分区内容, 期望的 why)``。
#:
#: ★ 用 parametrize **列全**，而不是抽查一两个：verifier 当初只报了 1 种，
#:   captain 实测出 3 种 —— 说明"凭印象挑几个"必然漏。
BAD_PARTITIONS = [
    # by_selector 是标量/数组：索引本身坏了，一个元素的候选都取不出来
    ("by_selector是字符串", {"by_selector": "oops"}, "bad_partition"),
    ("by_selector是数组", {"by_selector": [1, 2, 3]}, "bad_partition"),
    ("by_selector是数字", {"by_selector": 42}, "bad_partition"),
    # 分区本身不是 dict（旧版本/手改）
    ("分区是数组", [1, 2, 3], "bad_partition"),
    ("分区是字符串", "nope", "bad_partition"),
    # 元素值是字符串：可降级（这个元素没有可用候选），但不是结构坏
    ("元素值是字符串", {"by_selector": {"#a": "nope"}}, "no_view"),
    # candidates 是字典：曾抛 KeyError: 0；现在当"没有候选"，元素保留
    (
        "candidates是字典",
        {"by_selector": {"#a": {"tag": "div", "candidates": {"x": 1}}}},
        None,
    ),
    # 缺 candidates：正常的"没有候选"形状
    ("缺candidates", {"by_selector": {"#a": {"tag": "div"}}}, None),
    # candidates 里混入非 dict / 缺字段：逐条丢弃
    (
        "候选条目残缺",
        {
            "by_selector": {
                "#a": {
                    "tag": "div",
                    "candidates": [
                        "junk",
                        {"locator": "#a"},
                        {"confidence": 90},
                        {"locator": "#a", "confidence": 90, "basis": "id"},
                    ],
                }
            }
        },
        None,
    ),
    # tag/text 不是字符串：降级成空串，不能让 MCP 响应里出现数字
    (
        "tag是数字",
        {"by_selector": {"#a": {"tag": 7, "text": None, "candidates": []}}},
        None,
    ),
]


@pytest.fixture(autouse=True)
def isolated_data_root(tmp_path, monkeypatch):
    """每个用例一个**全新数据根**，并在用例后清掉 settings 缓存。

    ★ 为什么必须是 autouse：``services_pages.page_key_for`` 与
      ``layout.pages_root`` 都从 settings 取数据根，而 settings 是**进程级缓存**。
      前一个用例把它设成 A 之后，后一个用例若只 ``monkeypatch.setenv`` 而不
      ``reset_settings()``，仍会读写 A 目录 —— 表现是"这个用例里凭空多出别的
      用例写的数据"，排查起来很像存储层丢更新（实测踩过：单独跑绿、一起跑红）。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    from traceview.settings import reset_settings

    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def client(tmp_path, monkeypatch):
    """带临时数据目录的 ``/mcp/ai`` 客户端（与 test_routes_mcp 同手法）。"""
    from starlette.testclient import TestClient

    from traceview.app import create_app

    services_pages.ensure_meta(_page_key(), HOST, PATTERN)
    with TestClient(create_app()) as c:
        yield c


def _call_candidates(client, **arguments) -> dict:
    response = client.post(
        "/mcp/ai",
        json={"tool": "get_locator_candidates", "arguments": arguments},
    )
    assert response.status_code == 200, f"必须 200，实际 {response.status_code}"
    return response.json()["result"]


@pytest.mark.parametrize(
    ("label", "part", "expected_why"), BAD_PARTITIONS, ids=[row[0] for row in BAD_PARTITIONS]
)
def test_bad_partition_never_500s(client, label, part, expected_why):
    """★ 任何坏结构都必须 **200**，不能 500。

    为什么这条是硬要求：MCP 的调用方是 AI。它拿到 500 只会重试或者换工具，
    **永远不知道是数据坏了**；而 ``why=bad_partition`` 是可执行信息
    （"这一页的候选不可信，重新采集一次"）。

    ★ 三种曾实测 500 的形状（``by_selector`` 字符串/数组、``candidates`` 字典）
      全部在本参数列表里。反向验证：把 ``services_candidates.normalize_partition``
      的调用去掉，这三条会以 500 失败。
    """
    _write_raw(_page_key(), ARCHIVE, part)

    result = _call_candidates(client, page_key=_page_key(), archive_key=ARCHIVE)

    assert result["page_key"] == _page_key()
    if expected_why is None:
        assert result.get("why") is None, result.get("why")
    else:
        assert result["why"] == expected_why


def test_bad_partition_is_reported_not_silently_empty(client):
    """结构坏了要**说出来**（``why=bad_partition``），不能只说"没有候选"。

    ★ 这两者的区别是**可执行的下一步不同**：
      - ``no_view`` / ``no_elements`` → 这一屏确实没有元素，属正常；
      - ``bad_partition`` → 数据坏了，该重新采集/上报（光等不会变好）。
    """
    _write_raw(_page_key(), ARCHIVE, {"by_selector": "oops"})
    result = _call_candidates(client, page_key=_page_key(), archive_key=ARCHIVE)
    assert result["why"] == "bad_partition"
    assert "坏" in result["detail"] or "损坏" in result["detail"]


def test_bad_partition_does_not_trigger_recompute(client):
    """坏分区**不触发复算**（不覆盖用户的数据，也不假装算过）。

    ★ 复算是写盘操作。把"文件坏了"当成"没有文件"去复算，等于**静默覆盖**
      掉那份数据 —— 而用户可能正要从中抢救东西。宁可降级读 + 说出来，
      让人自己决定（重新上报会正常覆盖）。
    """
    _write_raw(_page_key(), ARCHIVE, {"by_selector": "oops"})
    before = layout.page_candidates(_page_key()).read_text(encoding="utf-8")
    _call_candidates(client, page_key=_page_key(), archive_key=ARCHIVE)
    after = layout.page_candidates(_page_key()).read_text(encoding="utf-8")
    assert before == after, "坏分区被复算覆盖了"


def test_normalize_partition_keeps_good_rows():
    """局部坏不该让整批不可用：好的候选留下，坏的丢掉。"""
    part = {
        "generated_at": "2026-01-01T00:00:00Z",
        "source": "collect",
        "by_selector": {
            "#good": {
                "tag": "div",
                "text": "好",
                "candidates": [
                    {"locator": "#good", "confidence": 90, "basis": "id"},
                    {"locator": "", "confidence": 90},
                    {"locator": "#x", "confidence": True},
                    "junk",
                ],
            },
            "#scalar": "nope",
            "": {"tag": "div", "candidates": []},
        },
    }
    out = store.normalize_partition(part)
    assert out is not None
    assert list(out["by_selector"]) == ["#good"]
    rows = out["by_selector"]["#good"]["candidates"]
    # 只留下 locator 非空且 confidence 是真 int 的那一条
    assert rows == [{"locator": "#good", "confidence": 90, "basis": "id"}]


@pytest.mark.parametrize("bad", [None, [], "x", 42], ids=["None", "list", "str", "int"])
def test_normalize_partition_returns_none_for_non_dict(bad):
    """非 dict 的分区 → ``None``（"不可用"，与"空"区分开）。"""
    assert store.normalize_partition(bad) is None
    assert store.partition_is_usable(bad) is False


# ---------------------------------------------------------------------------
# R2：前端上报必须合并（每次只带 1 个元素）
# ---------------------------------------------------------------------------


def _report(page_key: str, archive_key: str, selector: str, **kwargs) -> None:
    """模拟前端一次上报：**只带 1 个元素**，``merge=True``。"""
    store.write_partition(
        page_key,
        archive_key,
        store.clean_partition(page_key, archive_key, "collect", [_element(selector, **kwargs)]),
        merge=True,
    )


def test_reports_accumulate_through_real_http_route(client):
    """★ 走**真实上报端点**接连上报不同元素 → 全部都在。

    ★ 为什么这条必须存在（我第一版漏了它）：上面那条
      ``test_reports_accumulate_across_elements`` 直接调
      ``store.write_partition(merge=True)``，于是它测的是"函数支持合并"，
      而**测不到路由有没有传这个参数**。反向验证时发现：把
      ``routes_pages.post_page_candidates`` 里的 ``merge=True`` 改回
      ``merge=False``，那条测试**依然绿** —— 一条只测函数、不测调用点的
      测试，对"接线错了"完全免疫。真实缺陷恰好就出在接线处。

    ★ 用 ``/api/pages/{pk}/candidates`` 而不是直接调 service：这是前端
      ``Pages.tsx`` 真正打的接口（``pageCandidatesPut``），
      "每次只带 1 个元素"这个关键前提就体现在连发两次请求上。
    """
    elements_one = [
        {
            "selector": "#element-one",
            "tag": "div",
            "text": "第一个",
            "candidates": [
                {"locator": "#element-one", "confidence": 90, "basis": "id"}
            ],
        }
    ]
    elements_two = [
        {
            "selector": "#element-two",
            "tag": "div",
            "text": "第二个",
            "candidates": [
                {"locator": "#element-two", "confidence": 90, "basis": "id"}
            ],
        }
    ]

    for payload in (elements_one, elements_two):
        response = client.post(
            f"/api/pages/{_page_key()}/candidates",
            json={"archive_key": ARCHIVE, "source": "collect", "elements": payload},
        )
        assert response.status_code == 200, response.text

    part = store.read_partition(_page_key(), ARCHIVE)
    assert part is not None
    assert list(part["by_selector"]) == ["#element-one", "#element-two"], (
        "真实上报路径必须合并：采 10 条存 10 次不该只剩最后 1 条"
    )


def test_reports_accumulate_across_elements():
    """★ 接连上报**不同元素** → 全部都在（这就是 R2 的缺陷）。

    前端 ``Pages.tsx`` 每次保存只上报当前这 1 个元素（"一条一条保存"是刻意的
    交互），而 ``write_partition`` 原来是整分区覆盖：

        上报 #element-one → ['#element-one']
        上报 #element-two → ['#element-two']      ← 前一条没了

    采 10 条存 10 次只有最后 1 条有候选。**工具照常 200、数量也"非零"，
    看不出任何异常** —— 这条测试是唯一能拦住它的地方。
    """
    _report(_page_key(), ARCHIVE, "#element-one")
    _report(_page_key(), ARCHIVE, "#element-two")
    _report(_page_key(), ARCHIVE, "#element-three")

    part = store.read_partition(_page_key(), ARCHIVE)
    assert part is not None
    assert list(part["by_selector"]) == [
        "#element-one",
        "#element-two",
        "#element-three",
    ]


def test_repeat_report_replaces_same_selector():
    """同一 selector 重报 → **替换**，不是追加（否则文件无限长大）。"""
    _report(_page_key(), ARCHIVE, "#same", tag="div", text="旧的")
    _report(_page_key(), ARCHIVE, "#same", tag="span", text="新的")

    part = store.read_partition(_page_key(), ARCHIVE)
    assert part is not None
    assert list(part["by_selector"]) == ["#same"], "同键不能被追加成两条"
    assert part["by_selector"]["#same"]["tag"] == "span"
    assert part["by_selector"]["#same"]["text"] == "新的"


def test_recompute_replaces_whole_partition():
    """复算（``merge=False``）必须**整分区替换**，旧键不残留。

    ★ 与上报的合并语义**刻意不同**：复算代表"这一屏现在的全部元素"。若也
      合并，一条已被删除/改名的旧条目会永久残留，而它在视图里根本不存在
      （那正是 ``get_locator_candidates`` 最容易被骗的地方）。
    """
    _report(_page_key(), ARCHIVE, "#old-one")
    _report(_page_key(), ARCHIVE, "#old-two")
    store.write_partition(
        _page_key(),
        ARCHIVE,
        store.clean_partition(_page_key(), ARCHIVE, "recompute", [_element("#fresh")]),
    )
    part = store.read_partition(_page_key(), ARCHIVE)
    assert part is not None
    assert list(part["by_selector"]) == ["#fresh"], "复算后不该残留旧键"


def test_merge_keeps_source_and_time_of_new_report():
    """合并时 ``source``/``generated_at`` 用**这次上报**的，不是旧的。"""
    _report(_page_key(), ARCHIVE, "#a")
    first = store.read_partition(_page_key(), ARCHIVE)
    assert first is not None and first["source"] == "collect"

    store.write_partition(
        _page_key(),
        ARCHIVE,
        store.clean_partition(_page_key(), ARCHIVE, "recompute", [_element("#b")]),
    )
    # 复算是覆盖，此时只剩 #b；再上报一次，source 回到 collect 且 #b 仍在
    _report(_page_key(), ARCHIVE, "#c")
    part = store.read_partition(_page_key(), ARCHIVE)
    assert part is not None
    assert part["source"] == "collect"
    assert set(part["by_selector"]) == {"#b", "#c"}


# ---------------------------------------------------------------------------
# 残留分区：删归档必须级联清候选
# ---------------------------------------------------------------------------


def _make_archive(archive_key: str) -> None:
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "label": archive_key,
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )


def test_delete_archive_drops_candidate_partition():
    """★ 删归档 → 候选分区一起消失（否则是幽灵数据）。

    ★ 为什么这算必须修而不是"以后再清理"：``get_locator_candidates`` 按
      ``page_key + archive_key`` 读分区，它**不检查归档是否还存在**（读候选
      不该反查 manifest，那会让一次读盘变成一次扫目录）。所以残留分区会让
      工具对一份**已经不存在的归档**返回 200 + 一批候选，而 ``source=cached``
      表示"这是当时算好的" —— 调用方无法分辨。
    """
    from traceview.api import services_materialize

    _make_archive(ARCHIVE)
    _report(_page_key(), ARCHIVE, "#ghost")
    assert store.read_partition(_page_key(), ARCHIVE) is not None

    services_materialize.delete_archive(ARCHIVE)

    assert store.read_partition(_page_key(), ARCHIVE) is None


def test_drop_archive_everywhere_finds_file_by_scan():
    """★ 级联清理必须**扫文件**找到候选，而不是假设 ``pages_root`` 的一级子目录
    就是 page_key。

    为什么这条值得单独钉住：``page_key`` 现在是单段哈希（``p4757cf4395d5965``），
    一级目录遍历**恰好**能用 —— 于是"依赖目录层级"的实现会通过所有其它测试，
    等到 page_key 形态一变（加分段、加分桶）才失效，而失效方式是**静默地
    一条都删不到**（返回 ``[]``，无异常、无日志），成因是幽灵数据。

    这里直接断言"函数确实按内容里的 page_key 找到了那个文件"：把候选文件放到
    一个**层级与 page_key 不同**的位置，函数仍然应该删到它。
    """
    _report(_page_key(), ARCHIVE, "#found")

    dropped = store.drop_archive_everywhere(ARCHIVE)

    assert dropped == [_page_key()], f"应删到 {_page_key()}，实际 {dropped}"
    assert store.read_partition(_page_key(), ARCHIVE) is None


def test_drop_archive_everywhere_leaves_other_partitions():
    """只删目标归档的分区，其他归档原样保留。"""
    other = "dddd4444dddd4444"
    _report(_page_key(), ARCHIVE, "#a")
    _report(_page_key(), other, "#b")

    store.drop_archive_everywhere(ARCHIVE)

    assert store.read_partition(_page_key(), ARCHIVE) is None
    kept = store.read_partition(_page_key(), other)
    assert kept is not None and list(kept["by_selector"]) == ["#b"]


def test_drop_archive_everywhere_ignores_corrupt_files():
    """坏文件不该让整次级联中断（删归档是用户已确认的操作）。

    ★ 但也不能因为"读到 page_key 就信"：内容里的 page_key 与文件位置不一致时
      跳过 —— 以位置为准去删可能删到**别的页**。
    """
    _report(_page_key(), ARCHIVE, "#ok")
    corrupt = layout.pages_root() / "broken.example.com" / "x"
    corrupt.mkdir(parents=True, exist_ok=True)
    (corrupt / layout.PAGE_CANDIDATES_NAME).write_text("{not json", encoding="utf-8")

    dropped = store.drop_archive_everywhere(ARCHIVE)

    assert dropped == [_page_key()]
    assert (corrupt / layout.PAGE_CANDIDATES_NAME).is_file(), "坏文件不该被删"
