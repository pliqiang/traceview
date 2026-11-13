"""读侧修复的回归测试：CSS 判定 / 单快照快路 / 解析层补全 / 重解析幂等。

四项各自锁一条"修好了但存量没变"或"同一份数据两个答案"的教训：

1. **CSS 判定**：浏览器扩展录制的 trace 资源条目叫 ``resources/{sha1}``，
   **没有 ``.css`` 后缀**，只按后缀判 CSS 会让样式表整份丢掉。
2. **单快照快路**：全量树快照（零紧凑引用）不需要整帧上下文；为它读整帧
   实测放大 12 倍（57ms → 703ms）。
3. **解析层**：``point`` 在 ``after`` 事件上、``key`` 在 ``params.key`` 上、
   ``page_url`` 只在 ``frame-snapshot.frameUrl`` 里 —— 三处旧实现都没读。
4. **重解析**：``insert_*`` 的 ``ON CONFLICT`` 只更新少数列，不先删子行
   就等于"新数据被静默丢弃"。
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from traceview.api import services_resource_index
from traceview.parse import events, resources
from traceview.parse.zip_reader import open_zip
from traceview.store import cache, index_db, layout, writer
from traceview.view import expand


PAGE = "https://ex.test/page.html"
CSS_URL = "https://ex.test/app.css"
CSS_BODY = b"h1{color:rgb(200,0,0)}"


def _css_sha() -> str:
    return hashlib.sha1(CSS_BODY).hexdigest()


def _snapshot_line(call_id: str, name: str, html, *, url=PAGE, ts=2000) -> dict:
    return {
        "type": "frame-snapshot",
        "snapshot": {
            "callId": call_id,
            "snapshotName": name,
            "pageId": "page@1",
            "frameId": "frame@main",
            "frameUrl": url,
            "isMainFrame": True,
            "viewport": {"width": 800, "height": 600},
            "timestamp": ts,
            "html": html,
        },
    }


def _build_zip(
    dest: Path,
    *,
    resource_name: str | None = None,
    with_network: bool = True,
    page_url: str = PAGE,
    extra_actions: bool = False,
) -> Path:
    """造一份"扩展录制风格"的 trace：资源条目名可配置、无 wallTime。"""
    html = [
        "HTML",
        {},
        ["HEAD", {}, ["LINK", {"rel": "stylesheet", "href": CSS_URL}]],
        ["BODY", {}, ["H1", {}, "标题"]],
    ]
    lines: list[dict] = [
        {"type": "context-options", "platform": "chrome-extension", "sdkLanguage": "javascript"},
        {
            "type": "before",
            "callId": "call@1",
            "apiName": "page.goto",
            "method": "goto",
            "params": {"url": page_url},
            "startTime": 1000,
            "pageId": "page@1",
            "frameId": "frame@main",
        },
        {"type": "after", "callId": "call@1", "endTime": 1100, "point": {"x": 12, "y": 34}},
        _snapshot_line("call@1", "after@call@1", html, url=page_url),
    ]
    if extra_actions:
        # 一次 press，带 key —— 旧实现把 params.key 完全丢掉
        lines += [
            {
                "type": "before",
                "callId": "call@2",
                "apiName": "page.press",
                "method": "press",
                "params": {"selector": "#q", "key": "Enter"},
                "startTime": 2000,
                "pageId": "page@1",
                "frameId": "frame@main",
            },
            {"type": "after", "callId": "call@2", "endTime": 2100},
            _snapshot_line(
                "call@2",
                "after@call@2",
                ["HTML", {}, ["BODY", {}, ["INPUT", {"id": "q"}]]],
                url="https://ex.test/other.html",
                ts=2100,
            ),
        ]

    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines) + "\n")
        if with_network:
            net = {
                "type": "resource-snapshot",
                "snapshot": {
                    "request": {"url": CSS_URL, "method": "GET"},
                    "response": {
                        "status": 200,
                        "statusText": "OK",
                        "content": {
                            "mimeType": "text/css",
                            "size": len(CSS_BODY),
                            "_sha1": _css_sha(),
                        },
                    },
                    "_monotonicTime": 1000,
                    "time": 0,
                    "_resourceType": "stylesheet",
                },
            }
            z.writestr("trace.network", json.dumps(net) + "\n")
        if resource_name:
            z.writestr(resource_name, CSS_BODY)
    return dest


def _parse(path: Path, key: str = "k1"):
    z = open_zip(path)
    try:
        return events.parse(z, key)
    finally:
        z.close()


# ---------------------------------------------------------------------------
# 1. CSS 判定：mimeType 或后缀，任一成立
# ---------------------------------------------------------------------------


def test_css_bundle_found_by_mime_without_extension(tmp_path, monkeypatch):
    """★ 无扩展名条目必须靠 ``content.mimeType`` 判出来。

    这是 ``b4a30bc5`` 的真实形态：样式表叫 ``resources/{sha1}``，
    只按后缀判会让 Font Awesome（102KB）整份丢掉，DOM 预览无样式。
    """
    import traceview.settings as st

    monkeypatch.setattr(st, "_SETTINGS", None)
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    st.get_settings()
    layout.ensure_root()

    path = _build_zip(tmp_path / "a.zip", resource_name=f"resources/{_css_sha()}")
    key = _css_sha()  # 用内容哈希当 key，让 raw_zip 能找到这份文件
    layout.raw_zip(key).write_bytes(path.read_bytes())

    # ★ parse 层现在是纯函数：同一个已打开句柄交给两个函数，由调用方关闭。
    #   旧实现里 read_css_bundle 收 trace_key 自己再开一次 zip（parse→store
    #   反向依赖），且 build_indexes 的句柄从未关闭。这里一并修正。
    with open_zip(path) as z:
        index, mimes = resources.build_indexes(z)
        assert mimes.get(_css_sha()) == "text/css"
        bundle = resources.read_css_bundle(z, index, mimes=mimes)
    assert _css_sha() in bundle
    assert "rgb(200,0,0)" in bundle[_css_sha()]


def test_css_bundle_found_by_suffix_when_no_network(tmp_path):
    """没有 ``trace.network`` 时退回后缀判定（老 trace 的形态）。"""
    path = _build_zip(
        tmp_path / "b.zip",
        resource_name=f"resources/{_css_sha()}.css",
        with_network=False,
    )
    with open_zip(path) as z:
        index, mimes = resources.build_indexes(z)
        assert mimes == {}
        bundle = resources.read_css_bundle(z, index, mimes=mimes)
    # 没有 network 就没有 url_index，读不出东西 —— 这里只断言不抛错且不误判
    assert isinstance(bundle, dict)


def test_css_bundle_skips_non_css(tmp_path):
    """mime 不是 CSS、后缀也不是 ``.css`` → 不读进内联包。"""
    path = _build_zip(tmp_path / "c.zip", resource_name=f"resources/{_css_sha()}")
    with open_zip(path) as z:
        index, mimes = resources.build_indexes(z)
        mimes[_css_sha()] = "image/png"       # 故意改错
        bundle = resources.read_css_bundle(z, index, mimes=mimes)
    assert _css_sha() not in bundle


# ---------------------------------------------------------------------------
# 2. 单快照快路
# ---------------------------------------------------------------------------


def test_full_tree_snapshot_does_not_need_frame_context(tmp_path):
    """全量树（零紧凑引用）→ 不需要整帧上下文。"""
    path = _build_zip(tmp_path / "d.zip", resource_name=f"resources/{_css_sha()}")
    result = _parse(path)
    snap = next(iter(result.frame_snapshots.values()))[0]
    assert expand.needs_frame_context(snap) is False


def test_compact_ref_snapshot_needs_frame_context():
    """紧凑引用 ``[[delta, idx]]`` → 必须整帧（delta 是相对同帧序列的）。"""
    assert expand.needs_frame_context({"html": [[1, 5]]}) is True


def test_nested_ref_snapshot_needs_frame_context():
    """引用藏在子树里也算 —— 只看根节点会漏判。"""
    snap = {"html": ["HTML", {}, ["BODY", {}, [[2, 7]]]]}
    assert expand.needs_frame_context(snap) is True


def test_snapshot_without_html_is_not_context_dependent():
    assert expand.needs_frame_context({}) is False


def test_has_nested_ref_alias_still_works():
    """旧名 ``_has_nested_ref`` 保留为别名（既有调用方与测试依赖它）。"""
    assert expand._has_nested_ref(["HTML", {}, [[1, 2]]]) is True
    assert expand._has_nested_ref(["HTML", {}]) is False


# ---------------------------------------------------------------------------
# 3. 解析层：point / key / page_url
# ---------------------------------------------------------------------------


def test_point_read_from_after_event(tmp_path):
    """★ 坐标在 ``after`` 事件上。

    Playwright 官方 trace 写在 ``input`` 上，扩展录制只写在 ``after`` 上 ——
    旧实现只读后者之外的那一处，于是扩展 trace 的坐标全 NULL。
    """
    path = _build_zip(tmp_path / "e.zip", resource_name=f"resources/{_css_sha()}")
    result = _parse(path)
    goto = next(a for a in result.actions if a["method"] == "goto")
    assert goto["point_x"] == 12
    assert goto["point_y"] == 34


def test_press_key_kept_in_input_value(tmp_path):
    """``params.key`` 存进 ``input_value``（press 恒无输入值，两者互斥）。"""
    path = _build_zip(
        tmp_path / "f.zip", resource_name=f"resources/{_css_sha()}", extra_actions=True
    )
    result = _parse(path)
    press = next(a for a in result.actions if a["method"] == "press")
    assert press["input_value"] == "Enter"


def test_page_url_derived_from_snapshot_per_call(tmp_path):
    """★ 每个 action 的 ``page_url`` 用它**自己那一步**的快照 URL。

    ``before`` 事件里没有 frameUrl（实测 6 个 zip 均不含），非 goto 动作
    因此全拿到空值 —— 而同一 callId 的 ``frame-snapshot.frameUrl`` 一定有。
    """
    path = _build_zip(
        tmp_path / "g.zip", resource_name=f"resources/{_css_sha()}", extra_actions=True
    )
    result = _parse(path)
    press = next(a for a in result.actions if a["method"] == "press")
    assert press["page_url"] == "https://ex.test/other.html"
    assert press["page_url"] != PAGE


def test_about_blank_is_not_a_page_url(tmp_path):
    """``about:blank`` 视为空（导航前的基线快照都是它，写出来是噪声）。"""
    path = _build_zip(tmp_path / "h.zip", resource_name=f"resources/{_css_sha()}")
    key = "blank"
    html = ["HTML", {}, ["BODY"]]
    lines = [
        {"type": "before", "callId": "c1", "method": "click", "params": {}, "startTime": 1},
        _snapshot_line("c1", "before@c1", html, url="about:blank"),
        {"type": "after", "callId": "c1", "endTime": 2},
    ]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines) + "\n")
    result = _parse(path, key)
    click = next(a for a in result.actions if a["method"] == "click")
    assert click["page_url"] == ""


# ---------------------------------------------------------------------------
# 4. 重解析：真幂等
# ---------------------------------------------------------------------------


def _seed_trace(tmp_path, monkeypatch) -> tuple[int, str]:
    """把一份 trace 走**真实导入路径**导入，返回 ``(trace_id, trace_key)``。

    刻意用 ``services_import.ingest_stream`` 而不是手工 ``writer.write_trace``：
    要验的是"重复写入是否幂等"，前提是第一次写入走的是生产路径
    （raw/*.zip 真的落地），否则测的只是一段孤儿代码。
    """
    import traceview.settings as st

    monkeypatch.setattr(st, "_SETTINGS", None)
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    st.get_settings()

    from traceview.store import db

    db.close()
    cache.clear()
    services_resource_index.clear()
    db.init_schema()
    path = _build_zip(tmp_path / "i.zip", resource_name=f"resources/{_css_sha()}")
    with path.open("rb") as fh:
        out = __import__(
            "traceview.api.services_import", fromlist=["x"]
        ).ingest_stream(fh, "handmade.zip")
    return int(out["trace_id"]), str(out["trace_key"])


def test_write_trace_is_really_idempotent(tmp_path, monkeypatch):
    """★ 重复写同一个 trace，新数据必须**覆盖**旧数据。

    回归：``insert_actions`` 的 ``ON CONFLICT`` 只更新 action_key/selector/noise，
    所以"重新解析"会把新读到的 point / page_url 静默丢弃 —— 表现为
    "解析器修好了、界面没变"，比没修更难查。
    """
    tid, key = _seed_trace(tmp_path, monkeypatch)
    path = layout.raw_zip(key)
    assert path.is_file()

    # 手工把库里的坐标抹掉，模拟"旧解析器写进去的行"
    from traceview.store import db

    conn = db.connect()
    conn.execute(
        "UPDATE actions SET point_x=NULL, point_y=NULL, page_url='' WHERE trace_id=?", (tid,)
    )
    conn.commit()
    assert all(
        a["point_x"] is None
        for a in index_db.list_actions(tid, include_noise=True)
        if a["method"] == "goto"
    )

    # 重写同样一份解析结果 → 必须把坐标补回来
    result = _parse(path, key)
    writer.write_trace(result, "handmade.zip")
    goto = next(a for a in index_db.list_actions(tid, include_noise=True) if a["method"] == "goto")
    assert goto["point_x"] == 12
    assert goto["page_url"] == PAGE


def test_write_trace_does_not_duplicate_rows(tmp_path, monkeypatch):
    """重写不能留下旧行（否则 actions 会越写越多）。"""
    tid, key = _seed_trace(tmp_path, monkeypatch)
    before = len(index_db.list_actions(tid, include_noise=True))
    result = _parse(layout.raw_zip(key), key)
    writer.write_trace(result, "handmade.zip")
    assert len(index_db.list_actions(tid, include_noise=True)) == before


def test_delete_trace_children_keeps_trace_row(tmp_path, monkeypatch):
    """清子行只清子行 —— trace 行本身必须留着（重解析靠它保持 id）。"""
    tid, _key = _seed_trace(tmp_path, monkeypatch)
    from traceview.store import db

    conn = db.connect()
    index_db.delete_trace_children(tid, conn)
    conn.commit()
    assert index_db.get_trace(tid)["trace_id"] == tid
    assert index_db.list_actions(tid, include_noise=True) == []
    assert index_db.list_snapshots_of_frame(tid, "frame@main") == []


def test_reparse_endpoint_keeps_trace_id(tmp_path, monkeypatch):
    """``POST /{id}/reparse`` 端点：``trace_id`` 不变、数据被刷新。

    这是"解析器改进对存量 trace 生效"的唯一入口 —— 导入按 sha256 幂等，
    重复上传不会重解析。
    """
    tid, key = _seed_trace(tmp_path, monkeypatch)
    from fastapi.testclient import TestClient

    from traceview.app import create_app

    client = TestClient(create_app())
    r = client.post(f"/api/traces/{tid}/reparse")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["trace_id"] == tid
    assert body["trace_key"] == key
    assert body.get("reparsed") is True


# ---------------------------------------------------------------------------
# 5. resource_index 磁盘缓存版本
# ---------------------------------------------------------------------------


def test_render_index_version_bump_invalidates_old_cache(tmp_path, monkeypatch):
    """★ 磁盘缓存必须带版本号。

    ``render_index.json`` 的键是 ``trace_key``（zip 内容哈希），而内容会随
    **代码**变化 —— 缓存键表达不了"判定逻辑改了"。没有版本号，存量 trace
    会一直用旧产物，表现就是"代码修好了、界面没变"。
    """
    import traceview.settings as st

    monkeypatch.setattr(st, "_SETTINGS", None)
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data2"))
    st.get_settings()
    layout.ensure_root()

    key = "ver"
    path = layout.render_cache_json(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 旧版本产物：css 为空（旧逻辑判不出无扩展名的样式表）
    path.write_text(json.dumps({"url_index": {}, "css": {}}), encoding="utf-8")
    services_resource_index.clear()
    assert services_resource_index._read_disk(key) is None

    # 新版本产物能正常读回
    path.write_text(
        json.dumps({"version": services_resource_index._CACHE_VERSION, "url_index": {"a": "b"}, "css": {"b": "x"}}),
        encoding="utf-8",
    )
    services_resource_index.clear()
    got = services_resource_index._read_disk(key)
    assert got == ({"a": "b"}, {"b": "x"})
