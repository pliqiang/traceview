"""切块截图：尺寸、缓存、零出站、渲染器不可用时的诚实失败。

★ 这些断言里最重要的是「零出站」：归档 HTML 里残留着原站根相对路径，
  如果渲染器带着它们去打网络，就等于用我们的服务器替被测页面发请求。
  这条测试反向验证过（删掉 route-abort 会红）。

需要 Chromium 的用例在没有浏览器时 **skip 而不是 pass** —— 一个"因为没跑
所以是绿的"测试比没有更糟。
"""
from __future__ import annotations

import json

import pytest

from traceview.api import services_shot
from traceview.store import layout

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

#: 极小的归档页面：一个固定尺寸的块，外带一条原站绝对路径资源。
#: 那条 `<img src="/v/img/should-not-load.png">` 是**零出站**的探针：
#: 它必须被 abort，而不是被真的请求出去。
PAGE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>
  html,body{margin:0;padding:0}
  #left{position:absolute;left:0;top:0;width:200px;height:400px;background:#4ade80}
  #list{position:absolute;left:200px;top:0;width:600px;height:400px;background:#22d3ee}
</style></head>
<body>
  <div id="left">L</div>
  <div id="list">M<img src="/v/img/should-not-load.png" alt=""></div>
</body></html>
"""


@pytest.fixture()
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path / "data"))
    from traceview import settings

    settings.reset_settings()
    services_shot.reset_available()
    key = "aaaa1111bbbb2222"
    layout.archive_dir(key).mkdir(parents=True, exist_ok=True)
    layout.archive_html(key).write_text(PAGE_HTML, encoding="utf-8")
    (layout.archive_resources_dir(key)).mkdir(exist_ok=True)
    manifest = {
        "archive_key": key,
        "viewport_w": 800,
        "viewport_h": 400,
        "resource_count": 0,
        "missing_resource_count": 0,
    }
    layout.archive_manifest(key).write_text(json.dumps(manifest), encoding="utf-8")
    yield key, manifest
    settings.reset_settings()
    services_shot.reset_available()


def _need_chromium() -> tuple[bool, str]:
    return services_shot.available()


requires_chromium = pytest.mark.skipif(
    not _need_chromium()[0], reason=f"Chromium 不可用：{_need_chromium()[1]}"
)


# ---------------------------------------------------------------------------
# 不需要浏览器的部分
# ---------------------------------------------------------------------------


def test_box_hash_changes_with_box_and_version(monkeypatch):
    viewport = {"w": 800, "h": 400}
    a = services_shot.box_hash({"x": 0, "y": 0, "w": 10, "h": 10}, viewport, None)
    b = services_shot.box_hash({"x": 0, "y": 0, "w": 11, "h": 10}, viewport, None)
    assert a != b
    monkeypatch.setattr(services_shot, "SHOT_VERSION", "shot/999")
    c = services_shot.box_hash({"x": 0, "y": 0, "w": 10, "h": 10}, viewport, None)
    assert c != a, "渲染器版本变了必须换哈希，否则旧图会被当成新图"


def test_clip_matches_clean_box_rules():
    """裁剪规则必须与 ``services_regions.clean_box`` 一致。"""
    from traceview.api import services_regions

    viewport = {"w": 800, "h": 400}
    for box in (
        {"x": 0, "y": 0, "w": 200, "h": 400},
        {"x": 700, "y": 350, "w": 500, "h": 500},   # 超出右下
        {"x": 0, "y": 0, "w": 5000, "h": 400},      # 超宽
    ):
        clip = services_shot._clip(box, viewport)  # noqa: SLF001
        clean = services_regions.clean_box(box, 800, 400, "box")
        assert (clip["x"], clip["y"], clip["width"], clip["height"]) == (
            float(clean["x"]), float(clean["y"]), float(clean["w"]), float(clean["h"])
        )


def test_invalid_box_is_reported_not_rendered(archive):
    key, manifest = archive
    out = services_shot.render(
        key, "r1", {"x": 0, "y": 0, "w": 10, "h": 10}, {**manifest, "viewport_w": 0}
    )
    assert out["png"] is None
    assert out["reason"] == "invalid_box"


def test_missing_html_is_reported(archive):
    key, manifest = archive
    layout.archive_html(key).unlink()
    out = services_shot.render(key, "r1", {"x": 0, "y": 0, "w": 10, "h": 10}, manifest)
    assert out["png"] is None
    assert out["reason"] == "no_archive_html"


def test_unavailable_renderer_is_reported_not_faked(archive, monkeypatch):
    """渲染器不可用 → ``png: None`` + 可执行原因，**不是空 bytes**。"""
    key, manifest = archive
    monkeypatch.setattr(
        services_shot, "_AVAILABLE", (False, "Chromium 不可用：测试构造")
    )
    out = services_shot.render(key, "r1", {"x": 0, "y": 0, "w": 10, "h": 10}, manifest)
    assert out["png"] is None
    assert out["reason"] == "renderer_unavailable"
    assert "测试构造" in out["detail"]


# ---------------------------------------------------------------------------
# 需要 Chromium
# ---------------------------------------------------------------------------


@requires_chromium
def test_png_has_magic_and_exact_box_size(archive):
    key, manifest = archive
    out = services_shot.render(key, "r1", {"x": 0, "y": 0, "w": 200, "h": 400}, manifest)
    assert out["png"] is not None, out.get("detail")
    assert out["png"][:8] == PNG_MAGIC
    assert (out["width"], out["height"]) == (200, 400)

    # 真读一遍 PNG 头里的 IHDR 尺寸，不靠我们自己报的数字
    import struct

    width, height = struct.unpack(">II", out["png"][16:24])
    assert (width, height) == (200, 400)


@requires_chromium
def test_second_call_hits_disk_cache_without_rendering(archive, monkeypatch):
    key, manifest = archive
    box = {"x": 200, "y": 0, "w": 600, "h": 400}
    services_shot.render(key, "list", box, manifest)

    calls = {"n": 0}
    real = services_shot._shoot

    def counted(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(services_shot, "_shoot", counted)
    out = services_shot.render(key, "list", box, manifest)
    assert out["png"] is not None
    assert calls["n"] == 0, "第二次应当命中磁盘缓存，不该再渲染"


@requires_chromium
def test_changed_box_is_not_served_from_old_cache(archive):
    key, manifest = archive
    first = services_shot.render(key, "r1", {"x": 0, "y": 0, "w": 100, "h": 100}, manifest)
    second = services_shot.render(key, "r1", {"x": 0, "y": 0, "w": 300, "h": 300}, manifest)
    assert first["hash8"] != second["hash8"]
    assert (first["width"], second["width"]) == (100, 300)


@requires_chromium
def test_renderer_makes_zero_outbound_requests(archive, monkeypatch):
    """★ 归档里那条原站绝对路径必须被 abort。

    这条测试**打在产品代码上**（渲染器里挂的就是同一个 ``make_route``），
    不是复刻件 —— 最初我写了一个"用 spy 复刻一份路由"的版本，删掉产品里的
    ``route.abort()`` 它照样绿，等于什么也没测。
    """
    key, manifest = archive
    outcomes: list[tuple[str, str]] = []
    from urllib.parse import urlsplit

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_context(
                viewport={"width": 800, "height": 400}, java_script_enabled=False
            ).new_page()
            page.on("request", lambda r: outcomes.append(("req", urlsplit(r.url).path)))
            page.on("requestfinished", lambda r: outcomes.append(("finished", urlsplit(r.url).path)))
            page.on("requestfailed", lambda r: outcomes.append(("aborted", urlsplit(r.url).path)))
            page.route("**/*", services_shot.make_route(key))   # ← 产品自己的策略
            page.goto(f"http://127.0.0.1:{services_shot._port()}/api/archives/{key}/page.html")
            page.screenshot(clip={"x": 0, "y": 0, "width": 200, "height": 400}, type="png")
        finally:
            browser.close()

    assert any("should-not-load" in path for _, path in outcomes), (
        f"探针图片没被请求，这条测试就无效：{outcomes}"
    )
    assert ("aborted", "/v/img/should-not-load.png") in outcomes, (
        f"原站图片没有被 abort，实际：{outcomes}"
    )
    assert not any(
        kind == "finished" and path.startswith("/v/") for kind, path in outcomes
    ), f"有原站路径真的被请求出去了：{outcomes}"


def test_make_route_blocks_everything_not_ours(archive):
    """不开浏览器，直接喂假 route：只放行 page.html 与 resources/<sha1>。"""
    key, manifest = archive
    page_path = f"/api/archives/{key}/page.html"
    res_dir = layout.archive_resources_dir(key)
    res_dir.mkdir(parents=True, exist_ok=True)
    (res_dir / "abc123.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    handle = services_shot.make_route(key)

    class Req:
        def __init__(self, url):
            self.url = url

    class Route:
        def __init__(self, url):
            self.request = Req(url)
            self.action = ""
            self.kwargs = {}

        def fulfill(self, **kw):
            self.action = "fulfill"
            self.kwargs = kw

        def abort(self):
            self.action = "abort"

    base = "http://127.0.0.1:9411"

    cases = {
        f"{base}{page_path}": "fulfill",
        f"{base}/api/archives/{key}/resources/abc123.png": "fulfill",
        f"{base}/api/archives/{key}/resources/missing.png": "abort",
        # 目录穿越：不在白名单字符集里，必须 abort 而不是拼路径
        f"{base}/api/archives/{key}/resources/../page.html": "abort",
        # 原站路径（真实归档里就有这种）
        f"{base}/v/img/should-not-load.png": "abort",
        # 外部 CDN
        "https://cdn.example.com/lib.js": "abort",
        # 别的归档的资源
        f"{base}/api/archives/otherkey/resources/abc123.png": "abort",
    }
    for url, expect in cases.items():
        route = Route(url)
        handle(route)
        assert route.action == expect, f"{url} 期望 {expect}，实际 {route.action}"


@requires_chromium
def test_half_written_cache_file_is_regenerated(archive, monkeypatch):
    """上次写到一半崩了留下的半截文件，不能被当成缓存命中。"""
    key, manifest = archive
    box = {"x": 0, "y": 0, "w": 200, "h": 400}
    first = services_shot.render(key, "r1", box, manifest)
    path = services_shot.shot_path(key, "r1", first["hash8"])
    path.write_bytes(b"not a png")

    calls = {"n": 0}
    real = services_shot._shoot

    def counted(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(services_shot, "_shoot", counted)
    again = services_shot.render(key, "r1", box, manifest)
    assert again["png"] is not None and again["png"][:8] == PNG_MAGIC
    assert calls["n"] == 1, "半截文件必须触发重渲染"
