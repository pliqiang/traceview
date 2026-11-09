"""DOM 页面归档：物化 / 页面身份 / 目录树 / 候选 / 独立存活。

全程走**真实导入 + 真实 HTTP**：核心性质是"删掉源 trace 之后归档还能打开"，
只有真导入（raw zip 真的落盘）再真删才能证明它。
"""
from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

CSS_URL = "https://cdn.test/app.css"
CSS_BODY = ".btn{color:red}"

#: 有 zip 条目 → 应被复制进归档
IMG_URL = "https://cdn.test/a.png"
IMG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-body"

#: 只有 network 引用、zip 里没有字节 → 应计入 missing
GHOST_URL = "https://cdn.test/ghost.png"


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _net(url: str, body: bytes, mime: str) -> dict:
    return {
        "type": "resource-snapshot",
        "snapshot": {
            "request": {"url": url, "method": "GET"},
            "response": {
                "status": 200,
                "statusText": "OK",
                "content": {"mimeType": mime, "size": len(body), "_sha1": _sha1(body)},
            },
            "_monotonicTime": 1000,
            "time": 0,
            "_resourceType": "image" if "image" in mime else "stylesheet",
        },
    }


def _snap(call_id: str, url: str, html: list, ts: float) -> dict:
    return {
        "type": "frame-snapshot",
        "snapshot": {
            "callId": call_id,
            "snapshotName": f"after@{call_id}",
            "pageId": "page@1",
            "frameId": "frame@main",
            "frameUrl": url,
            "isMainFrame": True,
            "viewport": {"width": 800, "height": 600},
            "timestamp": ts,
            "html": html,
        },
    }


def _action(call_id: str, selector: str, url: str, start: float) -> list[dict]:
    return [
        {
            "type": "before",
            "callId": call_id,
            "apiName": "page.goto",
            "method": "goto",
            "params": {"url": url},
            "startTime": start,
            "pageId": "page@1",
            "frameId": "frame@main",
        },
        {"type": "after", "callId": call_id, "endTime": start + 100},
    ]


def _build_zip(dest) -> None:
    rich_html = [
        "HTML",
        {},
        ["HEAD", {}, ["LINK", {"rel": "stylesheet", "href": CSS_URL}]],
        [
            "BODY",
            {},
            ["IMG", {"src": IMG_URL, "alt": "a"}],
            ["IMG", {"src": GHOST_URL, "alt": "ghost"}],
            ["BUTTON", {"id": "go"}, "去"],
        ],
    ]
    list_html = ["HTML", {}, ["BODY", {}, ["H1", {}, "列表页"], ["A", {"id": "row"}, "1"]]]

    lines: list[dict] = [{"type": "context-options", "platform": "chrome-extension"}]
    lines += _action("call@1", "goto", "https://ex.test/", 1000)
    lines.append(_snap("call@1", "https://ex.test/", rich_html, 1100))
    # 第二个动作落在**不同页面**：验证 URL 树按 host/路径分组
    lines += _action("call@2", "goto", "https://other.test/list/42", 2000)
    lines.append(_snap("call@2", "https://other.test/list/42?tab=a", list_html, 2100))

    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines) + "\n")
        z.writestr(
            "trace.network",
            "\n".join(
                [
                    json.dumps(_net(CSS_URL, CSS_BODY.encode(), "text/css")),
                    json.dumps(_net(IMG_URL, IMG_BYTES, "image/png")),
                    # 只登记、不给字节：制造一个真实缺失
                    json.dumps(_net(GHOST_URL, b"ghost", "image/png")),
                ]
            )
            + "\n",
        )
        z.writestr(f"resources/{_sha1(CSS_BODY.encode())}", CSS_BODY)
        z.writestr(f"resources/{_sha1(IMG_BYTES)}", IMG_BYTES)
        # ghost 的 sha1 条目刻意不写


@pytest.fixture
def client(tmp_path, monkeypatch):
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


@pytest.fixture
def imported(client, tmp_path):
    path = tmp_path / "arch.zip"
    _build_zip(path)
    with path.open("rb") as fh:
        r = client.post("/api/traces", files={"file": ("arch.zip", fh, "application/zip")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["snapshot_count"] == 2
    return int(body["trace_id"]), str(body["trace_key"])


@pytest.fixture
def same_page(client, tmp_path):
    """同一页面上两屏快照 —— 用于验证"新归档追加在目录树末尾"。"""
    path = tmp_path / "same.zip"
    lines: list[dict] = [{"type": "context-options", "platform": "chrome-extension"}]
    for i, call in ((1, "call@1"), (2, "call@2")):
        html = ["HTML", {}, ["BODY", {}, ["H1", {}, f"同页 {i}"]]]
        lines += _action(call, "goto", "https://same.test/a", 1000 * i)
        lines.append(_snap(call, "https://same.test/a", html, 1000 * i + 100))

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines) + "\n")
        z.writestr("trace.network", "")

    with path.open("rb") as fh:
        r = client.post("/api/traces", files={"file": ("same.zip", fh, "application/zip")})
    assert r.status_code == 200, r.text
    return int(r.json()["trace_id"])


def _archive(client, trace_id: int, **extra) -> dict:
    r = client.post(f"/api/traces/{trace_id}/archives", json=extra)
    assert r.status_code == 200, r.text
    return r.json()


def _set_created(archive_key: str, ts: str) -> None:
    """改写 manifest 的 created_at。

    真实创建常常落在同一秒里，用时钟断"先后"会 flaky；这里显式给时间戳，
    测的是**排序规则**而不是秒级分辨率的运气。
    """
    from traceview.store import layout

    path = layout.archive_manifest(archive_key)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["created_at"] = ts
    path.write_text(json.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 物化产物与改写
# ---------------------------------------------------------------------------


def test_materialize_is_self_contained(client, imported):
    trace_id, trace_key = imported
    m = _archive(client, trace_id, action_key="call@1")

    from traceview.store import layout

    key = m["archive_key"]
    assert len(key) == 16
    assert layout.archive_html(key).is_file()
    assert layout.archive_view_json(key).is_file()
    assert layout.archive_manifest(key).is_file()

    html = layout.archive_html(key).read_text(encoding="utf-8")
    assert f"/api/resources/{trace_key}/" not in html
    assert f"/api/archives/{key}/resources/" in html
    assert layout.archive_resource(key, _sha1(IMG_BYTES)).is_file()


def test_manifest_carries_page_identity(client, imported):
    """页面身份（host + 归一化路径）是 URL 树的唯一依据，必须落到 manifest。"""
    trace_id, _ = imported
    m = _archive(client, trace_id, action_key="call@1")
    assert m["page_url"] == "https://ex.test/"
    assert m["host"] == "ex.test"
    assert m["path_pattern"] == "/"

    # 参数不参与身份，数字段归一成 :id
    m2 = _archive(client, trace_id, action_key="call@2")
    assert m2["host"] == "other.test"
    assert m2["path_pattern"] == "/list/:id"


def test_manifest_reports_real_counts(client, imported):
    trace_id, trace_key = imported
    m = _archive(client, trace_id, action_key="call@1")

    assert m["source_trace_key"] == trace_key
    assert m["source_trace_id"] == trace_id
    assert m["viewport_w"] == 800
    assert m["element_count"] >= 1
    assert m["html_bytes"] > 0
    assert m["render_version"]
    # 只复制被引用的；CSS 被内联、图片被复制、幽灵图片如实计缺失
    assert m["resource_count"] >= 1
    assert m["missing_resource_count"] == 1
    assert m["missing_resources"] == [_sha1(b"ghost")]


def test_frozen_view_matches_view_contract(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    view = client.get(f"/api/archives/{key}/view").json()
    for field in ("trace_id", "frame_id", "seq", "phase", "viewport", "elements", "total_elements"):
        assert field in view, field
    assert view["elements"], "冻结视图里应当有元素"
    assert {"i", "tag", "sel"} <= set(view["elements"][0])


def test_materialize_is_idempotent(client, imported):
    trace_id, _ = imported
    first = _archive(client, trace_id, action_key="call@1")

    from traceview.store import layout

    key = first["archive_key"]
    before = layout.archive_html(key).stat().st_mtime_ns
    second = _archive(client, trace_id, action_key="call@1")
    assert second["archive_key"] == key
    assert layout.archive_html(key).stat().st_mtime_ns == before


def test_resource_names_survive_html_escaping():
    """★ 嵌套 iframe 的 srcdoc 里，URL 是 HTML 转义的。

    回归：资源名正则曾用"排除法"（排除引号/空白/`)`/`#`），于是把
    `&quot;` / `&gt;&lt;/div&gt;` 一起吃进资源名 —— 真实 trace 上
    7 个资源**全部**被判为缺失，改写出来的地址也是坏的。
    这个形态只有真数据才有，合成夹具必须显式覆盖。
    """
    from traceview.api.services_materialize import _referenced_resources

    trace_key = "abc123"
    html = (
        '<img src="/api/resources/abc123/0000c4e2.png">'
        '<iframe srcdoc="&lt;img src=&quot;/api/resources/abc123/195215af.woff&quot;&gt;'
        '&lt;/div&gt;&lt;div&gt;x&lt;/div&gt;"></iframe>'
    )
    got = _referenced_resources(html, trace_key)
    assert got == ["0000c4e2.png", "195215af.woff"], got

    # 改写只动路径段：实体字符既不能被吞、也不能被写坏
    from traceview.api.services_materialize import _rewrite_resource_urls

    out = _rewrite_resource_urls(html, trace_key, "key123")
    assert "/api/resources/" not in out
    assert "&quot;/api/archives/key123/resources/195215af.woff&quot;" in out
    # 实体总数不变 —— 少一个就说明改写吃掉了 srcdoc 的边界
    assert out.count("&quot;") == html.count("&quot;")
    assert out.count("&lt;") == html.count("&lt;")


# ---------------------------------------------------------------------------
# 2. 目录树：节点由归档产生
# ---------------------------------------------------------------------------


def test_tree_is_empty_before_any_archive(client, imported):
    assert client.get("/api/pages/tree").json()["hosts"] == []


def test_tree_groups_by_host_and_pattern(client, imported):
    trace_id, _ = imported
    _archive(client, trace_id, action_key="call@1")
    _archive(client, trace_id, action_key="call@2")

    tree = client.get("/api/pages/tree").json()
    assert tree["archive_count"] == 2
    hosts = {h["host"]: h for h in tree["hosts"]}
    assert set(hosts) == {"ex.test", "other.test"}
    assert hosts["other.test"]["patterns"][0]["path_pattern"] == "/list/:id"
    assert hosts["other.test"]["patterns"][0]["archive_count"] == 1


def test_tree_appends_new_archives_at_the_bottom(client, same_page):
    """目录树里"新归档"追加在末尾，不是插到最前。

    插到最前的直接后果：刚归档的那一屏把别人挤下去，人得重新找自己刚才看的
    节点；真正"刚加的东西"应当出现在最低处（V2 的形态也是这样）。
    """
    k1 = _archive(client, same_page, action_key="call@1")["archive_key"]
    k2 = _archive(client, same_page, action_key="call@2")["archive_key"]
    _set_created(k1, "2026-01-01T00:00:01Z")
    _set_created(k2, "2026-01-01T00:00:02Z")

    tree = client.get("/api/pages/tree").json()
    pattern = tree["hosts"][0]["patterns"][0]
    assert pattern["path_pattern"] == "/a"
    keys = [a["archive_key"] for a in pattern["archives"]]
    assert keys == [k1, k2], "早归档的在前：新归档应追加在下面"

    # 同一份数据从扁平列表看也是升序（同一套顺序，不各排各的）
    listing = client.get("/api/archives").json()
    assert [a["archive_key"] for a in listing["items"]] == [k1, k2]


# ---------------------------------------------------------------------------
# 3. 候选：跨 trace 的可归档快照
# ---------------------------------------------------------------------------


def test_snapshot_candidates_group_by_trace_and_action(client, imported):
    data = client.get("/api/snapshot-candidates").json()
    assert data["trace_count"] == 1
    trace = data["traces"][0]
    assert trace["action_count"] == 2

    by_action = {a["action_key"]: a for a in trace["actions"]}
    assert set(by_action) == {"call@1", "call@2"}
    assert by_action["call@1"]["phase_seqs"]["after"] == 0
    assert by_action["call@1"]["page_url"] == "https://ex.test/"
    assert by_action["call@2"]["path_pattern"] == "/list/:id"


# ---------------------------------------------------------------------------
# 4. ★ 删源 trace 后归档仍然可读
# ---------------------------------------------------------------------------


def test_archive_survives_source_trace_deletion(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    assert client.delete(f"/api/traces/{trace_id}").status_code == 200
    assert client.get(f"/api/traces/{trace_id}").status_code == 404

    page = client.get(f"/api/archives/{key}/page.html")
    assert page.status_code == 200
    assert f"/api/archives/{key}/resources/" in page.text

    res = client.get(f"/api/archives/{key}/resources/{_sha1(IMG_BYTES)}")
    assert res.status_code == 200
    assert res.content == IMG_BYTES
    assert res.headers["content-type"].startswith("image/png")

    assert client.get(f"/api/archives/{key}/view").status_code == 200
    # 树也还在（节点由归档投影而来，与 trace 是否存活无关）
    assert client.get("/api/pages/tree").json()["archive_count"] == 1


# ---------------------------------------------------------------------------
# 5. 删除 / 防护
# ---------------------------------------------------------------------------


def test_list_and_delete(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    listing = client.get("/api/archives").json()
    assert listing["total"] == 1
    assert listing["items"][0]["archive_key"] == key

    assert client.delete(f"/api/archives/{key}").status_code == 200
    assert client.get(f"/api/archives/{key}/page.html").status_code == 404
    assert client.get("/api/archives").json()["total"] == 0
    assert client.delete(f"/api/archives/{key}").status_code == 404


def test_path_traversal_is_rejected(client, imported):
    """路径白名单必须拒绝穿越原语。

    分两层：判据（纯函数）+ HTTP 面。裸 ``..`` 会被 URL 规范化提前折叠、
    到不了资源路由，所以它不适合当 HTTP 断言（那测的是路由匹配，不是守卫）。
    """
    from traceview.api.services_materialize import _SAFE_NAME

    for bad in (".", "..", ".hidden", "a/b", "../etc/passwd", "a\\b", ""):
        assert not _SAFE_NAME.match(bad), bad
    for good in ("a1b2c3", "abc.png", "a_b-c.d"):
        assert _SAFE_NAME.match(good), good

    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]
    for bad in ("a%2Fb", "..%2F..%2Fetc%2Fpasswd"):
        assert client.get(f"/api/archives/{key}/resources/{bad}").status_code == 404, bad
    assert client.get("/api/archives/..%2F..%2Fetc/page.html").status_code == 404


def test_unknown_trace_and_action(client, imported):
    trace_id, _ = imported
    assert client.post("/api/traces/999999/archives", json={}).status_code == 404
    r = client.post(f"/api/traces/{trace_id}/archives", json={"action_key": "call@nope"})
    assert r.status_code == 404
    assert r.json()["error"] == "not_found"


def test_etag_gives_304(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]
    etag = client.get(f"/api/archives/{key}/page.html").headers["etag"]
    r = client.get(f"/api/archives/{key}/page.html", headers={"if-none-match": etag})
    assert r.status_code == 304


# ---------------------------------------------------------------------------
# 6. 区域（人工标注）：整体替换 + 校验
# ---------------------------------------------------------------------------


def _regions_body(**over):
    body = {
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


def test_regions_empty_by_default(client, imported):
    """没标注过是 200 + 空列表，不是 404 —— 否则"没标注"和"归档坏了"看起来一样。"""
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    body = client.get(f"/api/archives/{key}/regions").json()
    assert body["regions"] == []
    assert body["revision"] == 0
    # 视口来自 manifest（前端标注时拿它对齐坐标）
    assert body["viewport"] == {"w": 800, "h": 600}


def test_regions_save_roundtrip(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    saved = client.put(f"/api/archives/{key}/regions", json=_regions_body())
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["revision"] == 1
    assert [r["id"] for r in body["regions"]] == ["r1", "r2"]

    again = client.get(f"/api/archives/{key}/regions").json()
    assert again["regions"] == body["regions"]
    assert again["saved_at"] == body["saved_at"]

    # 树的徽章数据源：manifest 上要有计数（树只读 manifest）
    manifest = client.get(f"/api/archives/{key}").json()
    assert manifest["region_count"] == 2
    assert manifest["region_revision"] == 1


def test_regions_replace_not_merge(client, imported):
    """保存是整体替换：少传的块 = 删掉。

    合并语义会让"删掉一块"和"这次没传这块"在协议上无法区分。
    """
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]
    client.put(f"/api/archives/{key}/regions", json=_regions_body())

    one = _regions_body()
    one["regions"] = one["regions"][:1]
    body = client.put(f"/api/archives/{key}/regions", json=one).json()
    assert [r["id"] for r in body["regions"]] == ["r1"]
    assert body["revision"] == 2
    assert client.get(f"/api/archives/{key}").json()["region_count"] == 1


def test_regions_box_is_clamped_not_rejected(client, imported):
    """超出视口的框裁剪掉，而不是 422。

    元素比视口大是常态（超宽表格、绝对定位溢出），浏览器视觉上也是裁的；
    拒绝会让"看起来完全正常的一次标注"失败。
    """
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    body = _regions_body()
    body["regions"][0]["box"] = {"x": 700, "y": 500, "w": 900, "h": 900}
    saved = client.put(f"/api/archives/{key}/regions", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["regions"][0]["box"] == {"x": 700, "y": 500, "w": 100, "h": 100}


def test_regions_reject_bad_payloads(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    body = _regions_body()
    body["regions"][0]["kind"] = "nonsense"
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 422

    body = _regions_body()
    body["regions"][1]["id"] = "r1"
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 422

    body = _regions_body()
    body["viewport"] = {"w": 0, "h": 0}
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 422

    # 校验失败不能留下半份数据
    assert client.get(f"/api/archives/{key}/regions").json()["regions"] == []


def test_regions_of_unknown_archive(client):
    assert client.get("/api/archives/nosuchkey/regions").status_code == 404
    assert client.put("/api/archives/nosuchkey/regions", json=_regions_body()).status_code == 404


def test_regions_keep_member_list(client, imported):
    """跨同级元素的区域：members 原样存回，单块不凭空多一个空数组。"""
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    body = _regions_body()
    body["regions"][0]["members"] = [
        {"sel": "li.a", "tag": "li", "box": {"x": 0, "y": 0, "w": 100, "h": 24}},
        {"sel": "li.b", "tag": "li", "box": {"x": 0, "y": 24, "w": 100, "h": 24}},
    ]
    body["regions"][0]["signature"] = "div.body-left|left_rail|g2:deadbeef"

    saved = client.put(f"/api/archives/{key}/regions", json=body)
    assert saved.status_code == 200, saved.text
    first = saved.json()["regions"][0]
    assert [m["sel"] for m in first["members"]] == ["li.a", "li.b"]
    assert first["members"][1]["box"] == {"x": 0, "y": 24, "w": 100, "h": 24}
    # 单元素区域不带 members（老归档的形态）
    assert "members" not in saved.json()["regions"][1]

    # 落盘后读回来仍是同一份
    again = client.get(f"/api/archives/{key}/regions").json()
    assert again["regions"][0]["members"] == first["members"]


def test_regions_member_box_is_clamped(client, imported):
    """成员框同样只裁剪、不拒绝（成员可能超出视口）。"""
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    body = _regions_body()
    body["regions"][0]["members"] = [
        {"sel": "li.a", "tag": "li", "box": {"x": 790, "y": 590, "w": 100, "h": 100}},
    ]
    saved = client.put(f"/api/archives/{key}/regions", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["regions"][0]["members"][0]["box"] == {"x": 790, "y": 590, "w": 10, "h": 10}


def test_regions_reject_bad_members(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]

    body = _regions_body()
    body["regions"][0]["members"] = [{"sel": "", "tag": "li", "box": {"x": 0, "y": 0, "w": 1, "h": 1}}]
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 422

    body = _regions_body()
    body["regions"][0]["members"] = [
        {"sel": f"li:nth-of-type({i})", "tag": "li", "box": {"x": 0, "y": 0, "w": 10, "h": 10}}
        for i in range(33)
    ]
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 422

    body = _regions_body()
    body["regions"][0]["members"] = "not-a-list"
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 422

    # 全部拒绝，没留下半份数据
    assert client.get(f"/api/archives/{key}/regions").json()["regions"] == []


# ---------------------------------------------------------------------------
# 7. 定位（从区域采集的元素标识）：逐条编辑，不做整体替换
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


def _region_setup(client, trace_id) -> str:
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]
    assert client.put(f"/api/archives/{key}/regions", json=_regions_body()).status_code == 200
    return key


def test_locators_empty_by_default(client, imported):
    trace_id, _ = imported
    key = _archive(client, trace_id, action_key="call@1")["archive_key"]
    body = client.get(f"/api/archives/{key}/locators").json()
    assert body["locators"] == []
    assert body["locators_version"] == "locators/1"


def test_collect_adds_and_dedupes_by_selector(client, imported):
    trace_id, _ = imported
    key = _region_setup(client, trace_id)

    first = client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a", "li.b"))
    assert first.status_code == 200, first.text
    assert first.json()["added"] == 2
    assert first.json()["total"] == 2

    # 同一 selector 再来一次：不重复添加
    again = client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))
    assert again.json()["added"] == 0
    assert again.json()["total"] == 2

    got = client.get(f"/api/archives/{key}/locators").json()["locators"]
    assert [l["selector"] for l in got] == ["li.a", "li.b"]
    assert got[0]["region_id"] == "r1"
    assert got[0]["signature"] == "div.body-left|left_rail"


def test_collect_maps_local_box_to_page_box(client, imported):
    """局部坐标 → 页面坐标要存两份：区域框被改大小后，历史定位的页面位置不能被篡改。"""
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))

    loc = client.get(f"/api/archives/{key}/locators").json()["locators"][0]
    # r1 的 box 是 {x:0,y:0,w:200,h:600}，local (10,10) → page (10,10)
    assert loc["local_box"] == {"x": 10, "y": 10, "w": 100, "h": 24}
    assert loc["page_box"] == {"x": 10, "y": 10, "w": 100, "h": 24}


def test_collect_keeps_human_fields(client, imported):
    """采集只补事实，不能覆盖人填的 name/desc/note/enabled。"""
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))
    lid = client.get(f"/api/archives/{key}/locators").json()["locators"][0]["id"]

    patched = client.patch(
        f"/api/archives/{key}/locators/{lid}",
        json={"name": "第一行", "desc": "列表首行", "note": "只在搜索后出现", "enabled": False},
    )
    assert patched.status_code == 200, patched.text
    hit = next(l for l in patched.json()["locators"] if l["id"] == lid)
    assert hit["name"] == "第一行" and hit["enabled"] is False

    # 再采集同一元素，人填的字段必须还在
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))
    hit = next(l for l in client.get(f"/api/archives/{key}/locators").json()["locators"] if l["id"] == lid)
    assert hit["name"] == "第一行"
    assert hit["desc"] == "列表首行"
    assert hit["enabled"] is False


def test_collect_does_not_delete_unseen(client, imported):
    """采集不删除这次没传的旧定位 —— 否则"只挑了 2 个"会变成"删掉其余 30 个"。"""
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a", "li.b", "li.c"))
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))
    got = client.get(f"/api/archives/{key}/locators").json()["locators"]
    assert len(got) == 3


def test_locator_moves_region_on_recollect(client, imported):
    """同一元素被另一块也圈住 → 归属跟到新块（同一 selector 只有一条）。"""
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))
    client.post(f"/api/archives/{key}/regions/r2/collect", json=_collect_body("li.a"))

    got = client.get(f"/api/archives/{key}/locators").json()["locators"]
    assert len(got) == 1
    assert got[0]["region_id"] == "r2"
    assert got[0]["signature"] == "div.main|block"


def test_locator_patch_and_delete(client, imported):
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a", "li.b"))
    locs = client.get(f"/api/archives/{key}/locators").json()["locators"]
    lid = locs[0]["id"]

    half = client.patch(f"/api/archives/{key}/locators/{lid}", json={"name": "只改名字"})
    hit = next(l for l in half.json()["locators"] if l["id"] == lid)
    assert hit["name"] == "只改名字"
    assert hit["desc"] == ""  # 没传的字段不能被清成 None

    gone = client.delete(f"/api/archives/{key}/locators/{lid}")
    assert gone.status_code == 200
    assert len(gone.json()["locators"]) == 1
    assert client.delete(f"/api/archives/{key}/locators/{lid}").status_code == 404


def test_locator_unknown_ids(client, imported):
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    assert client.post(
        f"/api/archives/{key}/regions/nosuch/collect", json=_collect_body("li.a")
    ).status_code == 404
    assert client.patch(
        f"/api/archives/{key}/locators/nosuch", json={"name": "x"}
    ).status_code == 404
    assert client.get("/api/archives/nosuchkey/locators").status_code == 404


def test_collect_rejects_bad_payloads(client, imported):
    trace_id, _ = imported
    key = _region_setup(client, trace_id)

    assert client.post(
        f"/api/archives/{key}/regions/r1/collect", json={"items": []}
    ).status_code == 422
    assert client.post(
        f"/api/archives/{key}/regions/r1/collect",
        json={"items": [{"selector": "", "tag": "li"}]},
    ).status_code == 422
    assert client.post(
        f"/api/archives/{key}/regions/r1/collect",
        json={"items": [{"selector": "li.a"} for _ in range(129)]},
    ).status_code == 422

    # 全拒绝，没留下半份数据
    assert client.get(f"/api/archives/{key}/locators").json()["locators"] == []


def test_locators_survive_region_deletion(client, imported):
    """删区域不级联删定位：定位是人挑出来的判断依据，不该被"改框"顺手清掉。"""
    trace_id, _ = imported
    key = _region_setup(client, trace_id)
    client.post(f"/api/archives/{key}/regions/r1/collect", json=_collect_body("li.a"))

    body = _regions_body()
    body["regions"] = [r for r in body["regions"] if r["id"] != "r1"]
    assert client.put(f"/api/archives/{key}/regions", json=body).status_code == 200

    locs = client.get(f"/api/archives/{key}/locators").json()["locators"]
    assert len(locs) == 1, "删区域不该把定位一起删掉"
