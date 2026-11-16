"""``api/services_candidates.compute_partition`` / ``ensure_candidates`` 的复算行为。

这一层要钉住的三件事
====================

1. **复算确实在冻结视图上算**（不是"读 locators.json 猜一个"）：候选必须来自
   归档的 node-array，换一份归档会得到不同的候选；
2. **元素求不到时该 selector 不出现** —— 这是 ``docs/dom-regions.md`` §6.4.2
   的唯一硬规则（"不造一条假候选"）；
3. **有磁盘就不复算，没有就复算并写回** —— 否则前端上报的那份会被服务端的
   重渲染结果悄悄盖掉（而前者才是"人当时看到的"）。

★ 为什么这些断言不能放到路由层：路由只做参数校验与转发，复算的语义在这里。
  放到路由层会让"复算是否真的读了冻结视图"变成"通过 HTTP 观察到的副作用"，
  而那既慢又不可靠。
"""
from __future__ import annotations

import gzip
import json

import pytest

from traceview.api import services_candidates, services_candidates_store
from traceview.api import services_pages
from traceview.api.locks import reset_locks
from traceview.store import layout

HOST = "console.example.com"
PATTERN = "/v/list/:id"
PAGE_KEY = services_pages.page_key_for(HOST, PATTERN)
ARCHIVE_A = "aaaa1111aaaa1111"
ARCHIVE_B = "bbbb2222bbbb2222"


@pytest.fixture(autouse=True)
def _data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview.settings import reset_settings

    reset_settings()
    reset_locks()
    yield
    reset_settings()
    reset_locks()


# ---------------------------------------------------------------------------
# 夹具：一个真实的归档（page.html + view.json.gz + manifest）
# ---------------------------------------------------------------------------
#
# ★ 为什么要造**完整**的归档而不是只塞一个 view.json.gz：候选复算走的是
#   `services_fingerprint.load_html_for_archive`，那条链要 manifest 里的
#   (trace_id, frame_id, seq, phase) 才能找到 node-array。只塞 view 会让
#   "复算真的读到了页面结构"这条断言永远验不到（它会静默返回空候选）。


def _projection(html: list) -> list[dict]:
    """把 node-array 投成**视图形状**的 ``elements[]``（带 ``sel``）。

    ★ 为什么要投一次而不是直接读 node-array：复算的**输入范围**就是冻结视图的
      ``elements[]``（见 ``compute_partition`` docstring），而不只是节点表。
      夹具必须同时提供两者，否则"复算遍历视图"这件事验不到 —— 只给节点表时
      任何实现都能"跑通"，而那正是缺口的形状。

    ``sel`` 用与真实归档同一套写法：多数给 ``#id`` / ``tag.class``，
    重名的补 ``>> nth=N``（实测真实视图 193 个元素里 124 个是这种形态）。
    """
    out: list[dict] = []
    seen: dict[str, int] = {}

    def walk(node: object, depth: int) -> dict | None:
        if not isinstance(node, list) or not node or not isinstance(node[0], str):
            return None
        tag = str(node[0]).lower()
        attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
        base = f"#{attrs['id']}" if attrs.get("id") else tag
        if attrs.get("class"):
            first = str(attrs["class"]).split()[0]
            base = f"{base}.{first}" if not attrs.get("id") else base
        count = seen.get(base, 0)
        seen[base] = count + 1
        sel = base if count == 0 else f"{base} >> nth={count}"
        children = [
            child
            for child in (walk(item, depth + 1) for item in node[2:])
            if child is not None
        ]
        entry: dict = {"tag": tag, "depth": depth, "sel": sel}
        if children:
            entry["children"] = children
        return entry

    root = walk(html, 0)
    if root is not None:
        out.append(root)
    return out


def _write_archive(archive_key: str, html: list, *, created: str = "2026-01-01T00:00:00Z") -> None:
    """写一份**可被复算路径读取**的最小归档。

    node-array 形状 ``[tag, attrs, ...children]``，与 ``load_snapshot['html']`` 相同。
    除了 ``node_array``，还写 ``elements``（视图投影）—— 复算的**范围**由它决定
    （见 :func:`_projection` 的说明）。
    """
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "label": archive_key,
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": created,
                "viewport_w": 1000,
                "viewport_h": 800,
                "resource_count": 0,
                "missing_resource_count": 0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    layout.archive_html(archive_key).write_text("<html><body>x</body></html>", encoding="utf-8")
    with gzip.open(layout.archive_view_json(archive_key), "wt", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "viewport": {"w": 1000, "h": 800},
                    "total_elements": 4,
                    "elements": _projection(html),
                    # ★ 复算实际读的是这个键（见下面的 _stub 说明）
                    "node_array": html,
                },
                ensure_ascii=False,
            )
        )


@pytest.fixture()
def stub_tree(monkeypatch):
    """让 ``TreeCache.nodes`` 直接返回由 ``view.json.gz`` 里 ``node_array`` 建的树。

    ★ 为什么要 stub 而不用真实 trace：``load_html_for_archive`` 需要
      trace + frame + zip 一整套（``services.load_snapshot``），而那与**候选复算
      的语义**无关 —— 它验的是"从归档拿到 node-array"这条路，那条路已经被
      ``test_fingerprint`` 覆盖。这里要验的是"拿到树之后怎么算"。
    ★ 替代掉的是**取数**，不是**算路**：``build_nodes`` 与
      ``view/candidates`` 都是真的，所以候选仍与前端逐字同源。
    """
    from traceview.api import services_fingerprint

    def fake_nodes(self, archive_key: str):
        path = layout.archive_view_json(archive_key)
        if not path.is_file():
            return None
        payload = json.loads(gzip.decompress(path.read_bytes()))
        node_array = payload.get("node_array")
        if not node_array:
            return None
        from traceview.view import dom_match

        return dom_match.build_nodes(node_array)

    monkeypatch.setattr(services_fingerprint.TreeCache, "nodes", fake_nodes)
    return services_fingerprint.TreeCache


#: 一份让"候选确实不一样"的页面：两个元素，各有不同的锚点。
SIMPLE_HTML = [
    "HTML",
    {},
    [
        "BODY",
        {},
        ["DIV", {"id": "panel", "class": "panel"}, ["A", {"class": "link"}, "链接"]],
        ["SPAN", {"class": "label"}, "标签"],
    ],
]


def _save_locator(page_key: str, selector: str, region_id: str = "r1") -> None:
    """往 ``locators.json`` 里放一条标注（复算按它挑元素）。"""
    from traceview.api import services_locators, services_regions

    # 区域必须先存在（collect 会校验 region_id）
    layout.page_dir(page_key).mkdir(parents=True, exist_ok=True)
    if not layout.page_regions(page_key).is_file():
        layout.page_regions(page_key).write_text(
            json.dumps(
                {
                    "page_key": page_key,
                    "regions_version": "regions/2",
                    "revision": 0,
                    "saved_at": "",
                    "regions": [
                        {
                            "id": "r1",
                            "name": "块",
                            "kind": "block",
                            "boxes": {},
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    services_regions.read_regions(page_key)  # 确认可读
    services_locators.collect(
        page_key,
        region_id,
        {"items": [{"selector": selector, "tag": "a", "text": "链接"}]},
        archive_key=ARCHIVE_A,
        actor="human",
    )


# ---------------------------------------------------------------------------
# 复算
# ---------------------------------------------------------------------------


def test_compute_covers_view_elements_not_only_saved_locators(stub_tree):
    """★ 复算覆盖的是**冻结视图里的页面元素**，不是 ``locators.json`` 里的标注。

    这条断言是本模块最要紧的判断（见 ``compute_partition`` docstring）：

    - 用户问的是「**页面元素**有没有候选」，而 ``get_page`` 的 ``elements[]``
      才是调用方会拿来问的东西；
    - 实测 6 个真实页面的 ``locators.json`` 全是 0 条（数据重建后人工标注丢了），
      按"只算已保存定位"复算，``by_selector`` **必然恒为空** —— 功能在任何真实
      数据上都是死的；
    - 概念上也不该绑：候选是"这个元素有哪几种独立写法"，与"人有没有把它存成
      定位"无关。人正是**看着候选**才决定要不要保存。

    ★ 所以这个夹具**故意不写任何 locators.json 条目**，仍然要有候选。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)

    part = services_candidates.compute_partition(PAGE_KEY, ARCHIVE_A)
    assert part["source"] == "recompute"
    assert part["by_selector"], "视图里有元素就必须有候选（不能依赖 locators.json）"
    # 键是视图的 sel（与 get_page 的 elements[].sel 是同一个字符串），
    # 不是 stableSelector() 的产物 —— 两条键并存是刻意的（见 compute_partition）。
    keys = list(part["by_selector"])
    assert any(key.startswith("#panel") or "panel" in key for key in keys), keys
    entry = part["by_selector"][keys[0]]
    assert entry["tag"]
    assert all(0 <= item["confidence"] <= 100 for item in entry["candidates"])
    assert all(item["basis"] for item in entry["candidates"])


def test_compute_includes_elements_without_saved_locator(stub_tree):
    """同一个归档：写过 locators 的元素与没写过的元素**都能**拿到候选。

    ★ 这条防的是"又变成只遍历 locators.json"这种回退。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    _save_locator(PAGE_KEY, "#panel > a")

    part = services_candidates.compute_partition(PAGE_KEY, ARCHIVE_A)
    keys = set(part["by_selector"])
    # 视图里 a 与 span 两个元素都该出现（与 locators.json 无关）
    assert len(keys) >= 2, keys
    tags = {entry["tag"] for entry in part["by_selector"].values()}
    assert {"a", "span"} <= tags, tags


def test_compute_skips_view_elements_that_cannot_be_resolved(stub_tree):
    """★ **视图里有、但求不到节点的元素 → 不出现，绝不造候选。**

    这是 ``docs/dom-regions.md`` §6.4.2 的唯一硬规则：造一条假候选会换来一个
    恒亮的绿勾，比"没有候选"糟得多。

    构造：视图里放一个 ``sel`` 指向页面里不存在的元素。复算必须**跳过它**，
    而其余元素照常出结果 —— 一个坏键不能让整份分区变空。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    # 往视图里塞一个求不到的 sel（模拟"别的快照的元素"）
    path = layout.archive_view_json(ARCHIVE_A)
    payload = json.loads(gzip.decompress(path.read_bytes()))
    payload["elements"].append({"tag": "a", "depth": 2, "sel": "#not-in-this-page"})
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False))
    # 同时让 stub 仍能建树
    payload["node_array"] = SIMPLE_HTML
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False))

    part = services_candidates.compute_partition(PAGE_KEY, ARCHIVE_A)
    assert "#not-in-this-page" not in part["by_selector"], "求不到的键不能出现"
    assert part["by_selector"], "其余元素照常出结果"


def test_compute_skips_saved_locator_missing_from_view(stub_tree):
    """``locators.json`` 里有、但视图里没有的元素**不影响**复算。

    ★ 复算范围是视图，不是 locators —— 反过来也一样：locators 里有一条
      求不到的元素，不该让整份分区为空。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    _save_locator(PAGE_KEY, "#not-in-this-page")

    part = services_candidates.compute_partition(PAGE_KEY, ARCHIVE_A)
    assert part["by_selector"], "locators 里一条坏键不能拖垮整份复算"


def test_compute_returns_empty_when_archive_has_no_view(stub_tree):
    """归档没有冻结视图 → 空分区（不是抛异常）。

    ★ 复算不了是"归档不完整"，不是"这个元素没候选"。响应层要能说清这一点
      （见 ``view_available``），而这里必须**不炸**。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    layout.archive_dir("noview000000000").mkdir(parents=True, exist_ok=True)
    part = services_candidates.compute_partition(PAGE_KEY, "noview000000000")
    assert part["by_selector"] == {}


def test_compute_is_deterministic(stub_tree):
    """同一份归档复算两次，结果逐字相同（除 ``generated_at``）。

    ★ 这条守的是"复算不会因为 set 顺序 / hash 随机化给出不同结果" ——
      候选要能被人比较，也必须能在两次读之间保持一致。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    _save_locator(PAGE_KEY, "#panel > a")
    first = services_candidates.compute_partition(PAGE_KEY, ARCHIVE_A)
    second = services_candidates.compute_partition(PAGE_KEY, ARCHIVE_A)
    assert first["by_selector"] == second["by_selector"]


# ---------------------------------------------------------------------------
# ensure_candidates：有磁盘就读，没有就复算并写回
# ---------------------------------------------------------------------------


def test_ensure_reads_from_disk_when_partition_exists(stub_tree):
    """磁盘上有分区 → 直接读，**不复算**（``source == "cached"``）。

    ★ 这是"前端上报的那份才是真的"这条判断的落点：上报来自真实浏览器、
      当时那一屏；复算是重渲染后的结果。覆盖它等于用"我们算的"替掉
      "人看到的"。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    reported = services_candidates_store.clean_partition(
        PAGE_KEY,
        ARCHIVE_A,
        "collect",
        [
            {
                "selector": "#from-browser",
                "tag": "a",
                "text": "浏览器算的",
                "candidates": [
                    {"locator": "#from-browser", "confidence": 90, "basis": "id", "why": "唯一 id"}
                ],
            }
        ],
    )
    services_candidates_store.write_partition(PAGE_KEY, ARCHIVE_A, reported)

    result = services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert result["source"] == "cached"
    assert "#from-browser" in result["partition"]["by_selector"]


def test_ensure_recomputes_and_writes_back_when_absent(stub_tree):
    """磁盘没有 → 复算 + 写回，第二次读就变成 ``cached``。

    ★ 写回是必须的：不写回的话每次读都重建一次 2500 节点的树（实测 ~70ms）
      × 每页 75 条标注 = 几秒，而这个工具会被反复调用。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    _save_locator(PAGE_KEY, "#panel > a")

    first = services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert first["source"] == "recompute"
    assert services_candidates_store.read_partition(PAGE_KEY, ARCHIVE_A) is not None

    second = services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert second["source"] == "cached"
    assert second["partition"]["by_selector"] == first["partition"]["by_selector"]


def test_ensure_caches_empty_result_too(stub_tree):
    """复算出空结果**也写回** —— 否则"这一屏没有元素"会每次重算一遍。

    ★ 空分区与"没有分区"在读侧是两个分支（前者停止复算、后者触发复算），
      所以"算过且为空"必须真的落一个空分区，而不是不写。

    ★ 这里用**空视图**构造空结果（视图里一个元素都没有）：这正是"归档坏了/空的"
      那种形态，而它必须被缓存下来，否则每次 GET 都要重建一次树。
    """
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    layout.archive_dir(ARCHIVE_A).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(ARCHIVE_A).write_text(
        json.dumps(
            {
                "archive_key": ARCHIVE_A,
                "label": ARCHIVE_A,
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": "2026-01-01T00:00:00Z",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with gzip.open(layout.archive_view_json(ARCHIVE_A), "wt", encoding="utf-8") as fh:
        fh.write(json.dumps({"viewport": {"w": 1000, "h": 800}, "elements": []}))

    first = services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert first["source"] == "recompute"
    assert first["partition"]["by_selector"] == {}
    second = services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert second["source"] == "cached"


def test_ensure_does_not_touch_locators_json(stub_tree):
    """★ 复算与写回**绝不改** ``locators.json``（硬约束）。"""
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    _save_locator(PAGE_KEY, "#panel > a")
    before = layout.page_locators(PAGE_KEY).read_bytes()
    services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert layout.page_locators(PAGE_KEY).read_bytes() == before


def test_ensure_does_not_touch_regions_json(stub_tree):
    """★ 也**绝不改** ``regions.json``（候选独立成文件的理由之一）。"""
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    _save_locator(PAGE_KEY, "#panel > a")
    before = layout.page_regions(PAGE_KEY).read_bytes()
    services_candidates.ensure_candidates(PAGE_KEY, ARCHIVE_A)
    assert layout.page_regions(PAGE_KEY).read_bytes() == before


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def test_page_archive_keys_is_chronological(stub_tree):
    """这一页的归档 key 按创建时间升序 —— "留空取最新"依赖它。"""
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML, created="2026-01-01T00:00:00Z")
    _write_archive(ARCHIVE_B, SIMPLE_HTML, created="2026-02-01T00:00:00Z")
    keys = services_candidates.page_archive_keys(PAGE_KEY)
    assert keys == [ARCHIVE_A, ARCHIVE_B]


def test_view_available_reports_missing_view():
    """``view_available`` 如实报"有没有冻结视图"（读侧要能说明白为什么没有候选）。"""
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    _write_archive(ARCHIVE_A, SIMPLE_HTML)
    assert services_candidates.view_available(ARCHIVE_A) is True
    assert services_candidates.view_available("nope000000000000") is False
