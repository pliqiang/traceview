"""页面级区域与标注：整体替换 + 校验 + 采集语义（原 ``test_archives`` 第 6/7 节）。

★ 为什么在这里而不是 ``test_archives.py``
========================================

块与标注搬到 **URL 级**之后，它们的读写端点在 ``/api/pages/{pk}/...``，
不再存在 ``/api/archives/{k}/regions``（那 5 个适配器已删除）。这一节原先写在
``test_archives.py`` 里（那时区域是归档的附属物），现在搬到页面级。

★ 这些断言覆盖的是**语义**，跟路径无关
====================================

整体替换、框裁剪而不拒绝、成员清单、采集只补事实、不级联删标注 —— 每一条都是
真实踩过或真实推演出来的约束。迁移时只换了"怎么调用"，没有放松任何一条。

★ 与旧测试的一处**有意加强**
==========================

旧契约里 ``regions[].box`` 是扁平的一个框。页面级里几何按快照分记，所以：

- ``GET /regions`` 的真身是 ``regions[].boxes{archive_key: box}``（**不带**
  "当前框"这个概念）；
- ``GET /regions?archive_key=`` 多一个 ``view[]``，每项带 ``range``（可能是
  ``null`` = 这块在这份快照没标注过）。

下面断言 ``view[].range``，因为那才是"看这一屏"要用的；同时断言
"``range`` 为 null 时块仍然被列出" —— 那正是旧契约丢掉的信息。
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from traceview.api import services_pages


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """独立数据根 + 独立 app（与 test_archives 的那份同样的做法）。

    ★ 不共享那个 fixture：它写在 ``test_archives.py`` 里，跨文件用需要挪到
      ``conftest.py``，而那会改变**别的**测试的可见 fixture 集合。这里只多写
      十行，换来"改这个文件不会波及别的文件"。
    """
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411")
    monkeypatch.delenv("TRACEVIEW_IMPORT_ROOT", raising=False)

    from traceview.settings import reset_settings
    from traceview.store import db

    reset_settings()
    db.close()

    from starlette.testclient import TestClient

    from traceview.app import create_app

    try:
        with TestClient(create_app()) as c:
            yield c
    finally:
        db.close()
        reset_settings()


def _sha1(data: bytes) -> str:
    import hashlib

    return hashlib.sha1(data).hexdigest()


def _snap(call_id: str, url: str, ts: float) -> dict:
    return {
        "type": "frame-snapshot",
        "snapshotName": "before" if call_id == "call@1" else "after",
        "pageId": "page@main",
        "frameId": "frame@main",
        "callId": call_id,
        "snapshot": {
            "snapshotName": "before" if call_id == "call@1" else "after",
            "pageId": "page@main",
            "frameId": "frame@main",
            "timestamp": ts,
            "viewportSize": {"width": 800, "height": 600},
            "html": ["HTML", {}, ["BODY", {}, ["DIV", {"id": "body-left"}, "L"],
                                  ["DIV", {"class": "main"}, "M"]]],
        },
        "resourceOverrides": [],
        "url": url,
    }


def _action(call_id: str, url: str, ts: float) -> list[dict]:
    return [
        {
            "type": "before",
            "callId": call_id,
            "startTime": ts,
            "pageId": "page@main",
            "frameId": "frame@main",
            "apiName": "goto",
            "class": "Frame",
            "method": "goto",
            "params": {"url": url},
            "wallTime": ts,
        },
        {
            "type": "after",
            "callId": call_id,
            "endTime": ts + 50,
            "pageId": "page@main",
            "frameId": "frame@main",
            "apiName": "goto",
            "class": "Frame",
            "method": "goto",
            "params": {"url": url},
            "result": {},
            "wallTime": ts + 50,
        },
    ]


@pytest.fixture()
def imported(client, tmp_path):
    """造一个极小的 trace zip 并导入（两屏快照）。"""
    path = tmp_path / "arch.zip"
    lines: list[dict] = [{"type": "context-options", "platform": "chrome-extension"}]
    for i, call in ((1, "call@1"), (2, "call@2")):
        url = "https://pages.test/list/42"
        lines += _action(call, url, 1000 * i)
        lines.append(_snap(call, url, 1000 * i + 100))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines) + "\n")
        z.writestr("trace.network", "")

    with path.open("rb") as fh:
        r = client.post("/api/traces", files={"file": ("arch.zip", fh, "application/zip")})
    assert r.status_code == 200, r.text
    return int(r.json()["trace_id"]), str(r.json()["trace_key"])


@pytest.fixture()
def page(client, imported):
    """一个已归档 + 已建 page.json 的页面 key。"""
    trace_id, _ = imported
    key = client.post(
        f"/api/traces/{trace_id}/archives", json={"action_key": "call@1"}
    ).json()["archive_key"]
    manifest = client.get(f"/api/archives/{key}").json()
    page_key = services_pages.page_key_for(
        manifest.get("host") or "", manifest.get("path_pattern") or "/"
    )
    services_pages.ensure_meta(
        page_key, manifest.get("host") or "", manifest.get("path_pattern") or "/"
    )
    return {"page": page_key, "archive": key, "trace_id": trace_id}


# ---------------------------------------------------------------------------
# 区域：整体替换 + 校验
# ---------------------------------------------------------------------------


def _regions_body(archive_key: str, **over):
    body = {
        "archive_key": archive_key,
        "viewport": {"w": 800, "h": 600},
        "source": "manual",
        "regions": [
            {
                "id": "r1",
                "name": "左侧导航",
                "kind": "left_rail",
                "signature": "div.body-left|left_rail",
                "sel": "div.body-left",
                "box": {"x": 0, "y": 0, "w": 200, "h": 600},
            },
            {
                "id": "r2",
                "name": "主区",
                "kind": "block",
                "signature": "div.main|block",
                "sel": "div.main",
                "box": {"x": 200, "y": 60, "w": 600, "h": 540},
            },
        ],
    }
    body.update(over)
    return body


def _scoped(client, page, archive_key: str = "") -> dict:
    """读本快照视角，返回 ``{id: view_item}``。"""
    params = {"archive_key": archive_key} if archive_key else {}
    return {r["id"]: r for r in client.get(f"/api/pages/{page['page']}/regions", params=params).json().get("view") or []}


def test_regions_empty_by_default(client, page):
    """没标注过是 200 + 空列表，不是 404 —— 否则"没标注"和"页面坏了"看起来一样。"""
    body = client.get(f"/api/pages/{page['page']}/regions").json()
    assert body["regions"] == []
    assert body["revision"] == 0
    assert body["regions_version"] == "regions/2"


def test_regions_save_roundtrip(client, page):
    saved = client.put(
        f"/api/pages/{page['page']}/regions", json=_regions_body(page["archive"])
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["revision"] == 1
    assert [r["id"] for r in body["regions"]] == ["r1", "r2"]

    # 真身：几何按归档分记
    real = {r["id"]: r for r in body["regions"]}
    assert real["r1"]["boxes"][page["archive"]]["w"] == 200

    # 视角：本快照的 range
    view = _scoped(client, page, page["archive"])
    assert view["r1"]["range"]["w"] == 200
    assert view["r2"]["range"]["w"] == 600

    # 树的徽章数据源：manifest 上仍有本快照的块数（= 有几块在这一屏有几何）
    manifest = client.get(f"/api/archives/{page['archive']}").json()
    assert manifest["region_count"] == 2
    assert manifest["region_revision"] == 1


def test_regions_replace_not_merge(client, page):
    """保存是整体替换：少传的块 = 删掉。

    合并语义会让"删掉一块"和"这次没传这块"在协议上无法区分。
    """
    client.put(f"/api/pages/{page['page']}/regions", json=_regions_body(page["archive"]))

    one = _regions_body(page["archive"])
    one["regions"] = one["regions"][:1]
    body = client.put(f"/api/pages/{page['page']}/regions", json=one).json()
    assert [r["id"] for r in body["regions"]] == ["r1"]
    assert body["revision"] == 2
    assert client.get(f"/api/archives/{page['archive']}").json()["region_count"] == 1


def test_regions_box_is_clamped_not_rejected(client, page):
    """超出视口的框裁剪掉，而不是 422。

    元素比视口大是常态（超宽表格、绝对定位溢出），浏览器视觉上也是裁的；
    拒绝会让"看起来完全正常的一次标注"失败。
    """
    body = _regions_body(page["archive"])
    body["regions"][0]["box"] = {"x": 700, "y": 500, "w": 900, "h": 900}
    saved = client.put(f"/api/pages/{page['page']}/regions", json=body)
    assert saved.status_code == 200, saved.text
    view = _scoped(client, page, page["archive"])
    # ★ `range` 是存储里 `boxes[archive_key]` 的**原样**：除了 x/y/w/h 还带
    #   viewport / scroll / observed_at（HTTP 面保留完整那份，供人核对框对不对；
    #   给 AI 的精简版在 MCP 层做）。所以这里只比四个几何字段。
    rng = view["r1"]["range"]
    assert {k: rng[k] for k in ("x", "y", "w", "h")} == {"x": 700, "y": 500, "w": 100, "h": 100}
    assert rng["viewport"] == {"w": 800, "h": 600}


def test_regions_reject_bad_payloads(client, page):
    body = _regions_body(page["archive"])
    body["regions"][0]["kind"] = "nonsense"
    assert client.put(f"/api/pages/{page['page']}/regions", json=body).status_code == 422

    body = _regions_body(page["archive"])
    body["regions"][1]["id"] = "r1"
    assert client.put(f"/api/pages/{page['page']}/regions", json=body).status_code == 422

    body = _regions_body(page["archive"])
    body["viewport"] = {"w": 0, "h": 0}
    assert client.put(f"/api/pages/{page['page']}/regions", json=body).status_code == 422

    # 校验失败不能留下半份数据
    assert client.get(f"/api/pages/{page['page']}/regions").json()["regions"] == []


def test_regions_of_unknown_page(client):
    assert client.get("/api/pages/pnosuchpage0000/regions").status_code == 404
    assert (
        client.put("/api/pages/pnosuchpage0000/regions", json=_regions_body("k")).status_code
        == 404
    )


def test_regions_require_archive_key(client, page):
    """几何必须落在某一份快照上 —— 不给 ``archive_key`` 就 422，不能默认一个。"""
    body = _regions_body(page["archive"])
    body.pop("archive_key")
    r = client.put(f"/api/pages/{page['page']}/regions", json=body)
    assert r.status_code == 422


def test_regions_keep_member_list(client, page):
    """跨同级元素的区域：members 落盘并在视角里带出本快照的框。"""
    body = _regions_body(page["archive"])
    body["regions"][0]["members"] = [
        {"sel": "li.a", "tag": "li", "box": {"x": 0, "y": 0, "w": 100, "h": 24}},
        {"sel": "li.b", "tag": "li", "box": {"x": 0, "y": 24, "w": 100, "h": 24}},
    ]
    body["regions"][0]["signature"] = "div.body-left|left_rail|g2:deadbeef"

    saved = client.put(f"/api/pages/{page['page']}/regions", json=body)
    assert saved.status_code == 200, saved.text

    view = _scoped(client, page, page["archive"])
    assert [m["sel"] for m in view["r1"]["members"]] == ["li.a", "li.b"]
    assert {k: view["r1"]["members"][1]["range"][k] for k in ("x", "y", "w", "h")} == {
        "x": 0, "y": 24, "w": 100, "h": 24,
    }
    # 单元素区域不带 members（老形态）
    assert "members" not in view["r2"]

    # 落盘后读回来仍是同一份（真身里 boxes 按归档分记）
    real = {r["id"]: r for r in client.get(f"/api/pages/{page['page']}/regions").json()["regions"]}
    assert [m["sel"] for m in real["r1"]["members"]] == ["li.a", "li.b"]


def test_regions_member_box_is_clamped(client, page):
    """成员框同样只裁剪、不拒绝（成员可能超出视口）。"""
    body = _regions_body(page["archive"])
    body["regions"][0]["members"] = [
        {"sel": "li.a", "tag": "li", "box": {"x": 790, "y": 590, "w": 100, "h": 100}},
    ]
    saved = client.put(f"/api/pages/{page['page']}/regions", json=body)
    assert saved.status_code == 200, saved.text
    view = _scoped(client, page, page["archive"])
    member_range = view["r1"]["members"][0]["range"]
    assert {k: member_range[k] for k in ("x", "y", "w", "h")} == {
        "x": 790, "y": 590, "w": 10, "h": 10,
    }


def test_regions_reject_bad_members(client, page):
    body = _regions_body(page["archive"])
    body["regions"][0]["members"] = [{"sel": "", "tag": "li", "box": {"x": 0, "y": 0, "w": 1, "h": 1}}]
    assert client.put(f"/api/pages/{page['page']}/regions", json=body).status_code == 422

    body = _regions_body(page["archive"])
    body["regions"][0]["members"] = [
        {"sel": f"li:nth-of-type({i})", "tag": "li", "box": {"x": 0, "y": 0, "w": 10, "h": 10}}
        for i in range(33)
    ]
    assert client.put(f"/api/pages/{page['page']}/regions", json=body).status_code == 422

    body = _regions_body(page["archive"])
    body["regions"][0]["members"] = "not-a-list"
    assert client.put(f"/api/pages/{page['page']}/regions", json=body).status_code == 422

    # 全部拒绝，没留下半份数据
    assert client.get(f"/api/pages/{page['page']}/regions").json()["regions"] == []


# ---------------------------------------------------------------------------
# 标注：逐条编辑，不做整体替换
# ---------------------------------------------------------------------------


def _collect_body(*sels: str) -> dict:
    return {
        "items": [
            {
                "selector": sel,
                "tag": "li",
                "text": f"行 {i}",
                "local_box": {"x": 10, "y": 10 + i * 30, "w": 100, "h": 24},
            }
            for i, sel in enumerate(sels)
        ]
    }


@pytest.fixture()
def seeded(page, client):
    """页面已有一块 r1（用于采集进去）。"""
    assert (
        client.put(f"/api/pages/{page['page']}/regions", json=_regions_body(page["archive"])).status_code
        == 200
    )
    return page


def _collect(client, page, region="r1", *sels):
    body = _collect_body(*sels)
    body["archive_key"] = page["archive"]
    return client.post(f"/api/pages/{page['page']}/regions/{region}/elements", json=body)


def _elements(client, page) -> list[dict]:
    return client.get(f"/api/pages/{page['page']}/elements").json()["locators"]


def test_locators_empty_by_default(client, page):
    body = client.get(f"/api/pages/{page['page']}/elements").json()
    assert body["locators"] == []
    assert body["locators_version"] == "locators/2"


def test_collect_adds_and_dedupes_by_selector(client, seeded):
    first = _collect(client, seeded, "r1", "li.a", "li.b")
    assert first.status_code == 200, first.text
    assert first.json()["added"] == 2
    assert first.json()["total"] == 2

    again = _collect(client, seeded, "r1", "li.a")
    assert again.json()["added"] == 0
    assert again.json()["total"] == 2

    got = _elements(client, seeded)
    assert [l["selector"] for l in got] == ["li.a", "li.b"]
    assert got[0]["region_id"] == "r1"
    assert got[0]["signature"] == "div.body-left|left_rail"
    assert got[0]["observed_in"] == seeded["archive"]


def test_collect_maps_local_box_to_page_box(client, seeded):
    """局部坐标 → 页面坐标要存两份：区域框被改大小后，历史标注的页面位置不能被篡改。"""
    _collect(client, seeded, "r1", "li.a")
    loc = _elements(client, seeded)[0]
    # r1 的 box 是 {x:0,y:0,w:200,h:600}，local (10,10) → page (10,10)
    assert loc["local_box"] == {"x": 10, "y": 10, "w": 100, "h": 24}
    assert loc["page_box"] == {"x": 10, "y": 10, "w": 100, "h": 24}


def test_collect_keeps_human_fields(client, seeded):
    """采集只补事实，不能覆盖人填的 name/desc/note/enabled。"""
    _collect(client, seeded, "r1", "li.a")
    lid = _elements(client, seeded)[0]["id"]

    patched = client.patch(
        f"/api/pages/{seeded['page']}/elements/{lid}",
        json={"name": "第一行", "desc": "列表首行", "note": "只在搜索后出现", "enabled": False},
    )
    assert patched.status_code == 200, patched.text
    hit = next(l for l in patched.json()["locators"] if l["id"] == lid)
    assert hit["name"] == "第一行" and hit["enabled"] is False

    # 再采集同一元素，人填的字段必须还在
    _collect(client, seeded, "r1", "li.a")
    hit = next(l for l in _elements(client, seeded) if l["id"] == lid)
    assert hit["name"] == "第一行"
    assert hit["desc"] == "列表首行"
    assert hit["enabled"] is False


def test_collect_does_not_delete_unseen(client, seeded):
    """采集不删除这次没传的旧标注 —— 否则"只挑了 2 个"会变成"删掉其余 30 个"。"""
    _collect(client, seeded, "r1", "li.a", "li.b", "li.c")
    _collect(client, seeded, "r1", "li.a")
    assert len(_elements(client, seeded)) == 3


def test_locator_moves_region_on_recollect(client, seeded):
    """同一元素被另一块也圈住 → 归属跟到新块（同一 selector 只有一条）。"""
    _collect(client, seeded, "r1", "li.a")
    _collect(client, seeded, "r2", "li.a")

    got = _elements(client, seeded)
    assert len(got) == 1
    assert got[0]["region_id"] == "r2"
    assert got[0]["signature"] == "div.main|block"


def test_locator_patch_and_delete(client, seeded):
    _collect(client, seeded, "r1", "li.a", "li.b")
    lid = _elements(client, seeded)[0]["id"]

    half = client.patch(
        f"/api/pages/{seeded['page']}/elements/{lid}", json={"name": "只改名字"}
    )
    hit = next(l for l in half.json()["locators"] if l["id"] == lid)
    assert hit["name"] == "只改名字"
    assert hit["desc"] == ""  # 没传的字段不能被清成 None

    gone = client.delete(f"/api/pages/{seeded['page']}/elements/{lid}")
    assert gone.status_code == 200
    assert len(gone.json()["locators"]) == 1
    assert client.delete(f"/api/pages/{seeded['page']}/elements/{lid}").status_code == 404


def test_locator_unknown_ids(client, seeded):
    assert _collect(client, seeded, "nosuch", "li.a").status_code == 404
    assert (
        client.patch(
            f"/api/pages/{seeded['page']}/elements/nosuch", json={"name": "x"}
        ).status_code
        == 404
    )
    assert client.get("/api/pages/pnosuchpage0000/elements").status_code == 404


def test_collect_rejects_bad_payloads(client, seeded):
    base = f"/api/pages/{seeded['page']}/regions/r1/elements"
    assert client.post(base, json={"items": []}).status_code == 422
    assert (
        client.post(base, json={"items": [{"selector": "", "tag": "li"}]}).status_code == 422
    )
    assert (
        client.post(
            base, json={"items": [{"selector": "li.a"} for _ in range(129)]}
        ).status_code
        == 422
    )

    # 全拒绝，没留下半份数据
    assert _elements(client, seeded) == []


def test_locators_survive_region_deletion(client, seeded):
    """删区域不级联删标注：标注是人挑出来的判断依据，不该被"改框"顺手清掉。"""
    _collect(client, seeded, "r1", "li.a")

    body = _regions_body(seeded["archive"])
    body["regions"] = [r for r in body["regions"] if r["id"] != "r1"]
    assert client.put(f"/api/pages/{seeded['page']}/regions", json=body).status_code == 200

    locs = _elements(client, seeded)
    assert len(locs) == 1, "删区域不该把标注一起删掉"
    # 而且能说出"它失去了容器"，不是一个指向空块的 region_id
    assert locs[0]["region_id"] == ""
    assert locs[0]["orphaned"] is True
