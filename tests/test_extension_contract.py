"""扩展产物契约测试 —— **真跑扩展的 JS**，不是用 Python 复刻格式。

为什么这么做
============

V2 有一份 `test_extension_trace_contract.py`，它在 Python 里**照抄**了插件的
输出格式再断言后端能消费。问题是：插件改了、测试不会红 —— 测试验的是它
自己的副本。这里换成让 `node` 直接 import `extension/recorder/*.js`，
用真实的 `TraceBuilder` + `buildZip` 产出 zip，再喂给 rebuild 的导入链路。

覆盖的每一处都是实测缺陷，不是"能跑通"：
- 无扩展名 CSS 资源 → 靠 `content.mimeType` 判出来（扩展录制的真实形态）
- `after` 事件上的 `point` → 坐标不能丢
- `params.key` → press 的键名不能丢
- `snapshot.wallTime` → `captured_at` 不能恒 NULL
- `before.class` → action 的 class 不能空
- `screencast-frame` + `resources/page@…jpeg` → `get_screenshot` 能用
- `_resourceType: xhr/fetch` → `is_api` 成立

`node` 不可用时整文件 skip（并打印原因），不阻塞 CI。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from traceview.parse import events, network, screencast
from traceview.parse.zip_reader import open_zip

#: rebuild/extension（本文件在 rebuild/tests/）
EXT = Path(__file__).resolve().parents[1] / "extension"

NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None,
    reason="需要 node 才能真跑扩展 JS（契约测试刻意不复刻格式）",
)


#: 驱动脚本：真实 import 扩展模块，产出一份 zip。
#:
#: 刻意只用扩展自己的公开 API（`TraceBuilder.add` / `addScreencastFrame` /
#: `buildNdjson` / `frameEntries`、`buildZip`），不碰内部字段 —— 否则测试会
#: 因为内部重构而红，那不是契约。
#:
#: 用**绝对 file URL** 动态 import，而不是 `./extension/...` 相对路径：
#: 相对路径是按**驱动文件所在目录**解析的，那样就得把驱动写进 rebuild/
#: 根下或造一个 symlink（Windows 上建目录符号链接需要特权）。
_DRIVER = textwrap.dedent(
    """
    import { writeFileSync } from "node:fs";
    import { pathToFileURL } from "node:url";

    const ext = pathToFileURL(process.env.EXT_DIR + "/").href;
    const { TraceBuilder } = await import(ext + "recorder/trace-builder.js");
    const { buildZip } = await import(ext + "recorder/zip.js");

    const out = process.argv[2];
    const CSS = "h1{color:rgb(200,0,0)}";

    const b = new TraceBuilder();
    const html = (filled) => ["HTML", {},
      ["HEAD", {}, ["LINK", {"rel":"stylesheet","href":"https://ex.test/app.css"}]],
      ["BODY", {}, ["H1", {}, "标题"],
       ["INPUT", {"id":"q","value": filled ? "alice" : ""}]]];

    // 动作 1：goto（带 after 快照 + 坐标）
    b.add({
      kind: "goto",
      url: "https://ex.test/page.html",
      startTime: 1000, endTime: 1100,
      frameUrl: "https://ex.test/page.html",
      viewport: { width: 800, height: 600 },
      afterSnapshot: html(false),
    });

    // 动作 2：click（带坐标，坐标只写在 after 上 —— 扩展的真实形态）
    b.add({
      kind: "click",
      selector: "#q",
      point: { x: 12, y: 34 },
      startTime: 2000, endTime: 2100,
      frameUrl: "https://ex.test/page.html",
      beforeSnapshot: html(false),
      afterSnapshot: html(true),
    });

    // 动作 3：press（key 在 params 里）
    b.add({
      kind: "press",
      selector: "#q",
      key: "Enter",
      startTime: 3000, endTime: 3100,
      frameUrl: "https://ex.test/next.html",
      beforeSnapshot: html(true),
    });

    // 一帧真实截图
    const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10, 0x4a, 0x46]);
    b.addScreencastFrame({
      name: "page@1-2100.jpeg", ts: 2100, width: 800, height: 600, data: jpeg,
    });

    // trace.network：一条接口（xhr）+ 一条无扩展名的 CSS
    const net = [
      { type: "resource-snapshot", snapshot: {
          request: { url: "https://ex.test/api/cart", method: "POST" },
          response: { status: 200, statusText: "OK",
            content: { mimeType: "application/json", size: 2, _sha1: "aa" + "0".repeat(38) } },
          _monotonicTime: 2000, time: 5, _resourceType: "xhr" } },
      { type: "resource-snapshot", snapshot: {
          request: { url: "https://ex.test/app.css", method: "GET" },
          response: { status: 200, statusText: "OK",
            content: { mimeType: "text/css", size: CSS.length, _sha1: "bb" + "0".repeat(38) } },
          _monotonicTime: 1000, time: 1, _resourceType: "stylesheet" } },
    ];

    const files = [
      { name: "trace.trace", data: new TextEncoder().encode(b.buildNdjson()) },
      { name: "trace.network", data: new TextEncoder().encode(net.map(JSON.stringify).join("\\n") + "\\n") },
      { name: "resources/" + "aa" + "0".repeat(38), data: new TextEncoder().encode("{}") },
      { name: "resources/" + "bb" + "0".repeat(38), data: new TextEncoder().encode(CSS) },
      ...b.frameEntries(),
    ];
    const blob = await buildZip(files);
    writeFileSync(out, Buffer.from(await blob.arrayBuffer()));
    """
)


@pytest.fixture(scope="module")
def built_zip(tmp_path_factory) -> Path:
    """用 node 跑扩展模块，产出一份真实 zip。"""
    work = tmp_path_factory.mktemp("ext")
    driver = work / "drive.mjs"
    driver.write_text(_DRIVER, encoding="utf-8")
    out = work / "recorded.zip"
    proc = subprocess.run(
        [NODE, str(driver), str(out)],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "EXT_DIR": str(EXT)},
    )
    assert proc.returncode == 0, f"node 失败：{proc.stderr}"
    assert out.is_file(), "node 没有产出 zip"
    return out


def _code_only(path: Path) -> str:
    """去掉注释后的源码。

    ★ 断言"不得出现 xxx"时必须剥注释：本仓库的注释里大量写着
    "删掉了 ARCHIVE_PAGE / pageCapture"、"不需要轮询 /api/imports"
    这类**历史说明**，直接匹配全文会把正确的代码判成违规。
    """
    src = path.read_text(encoding="utf-8")
    # 块注释
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    # 行注释（不误伤 http:// —— 只在行首或空白后跟 // 时才算注释）
    src = re.sub(r"(?m)(^|\s)//.*$", r"\1", src)
    return src


def _parse(path: Path, key: str = "ext-contract"):
    z = open_zip(path)
    try:
        return events.parse(z, key), z
    finally:
        pass


def test_zip_has_expected_entries(built_zip):
    """zip 里必须有 trace.trace / trace.network / 资源 / 截图帧。"""
    import zipfile

    names = zipfile.ZipFile(built_zip).namelist()
    assert "trace.trace" in names
    assert "trace.network" in names
    assert any(n.endswith(".jpeg") for n in names), f"缺截图帧：{names}"


def test_actions_and_metadata_survive(built_zip):
    """★ 三个动作 + class + 坐标 + press key 全都要在。"""
    result, _z = _parse(built_zip)
    assert len(result.actions) == 3

    goto = next(a for a in result.actions if a["method"] == "goto")
    # class 必须来自 before 事件的 class 字段
    assert goto["class"] == "Frame"

    click = next(a for a in result.actions if a["method"] == "click")
    # ★ 坐标只在 after 上 → 必须被读到
    assert click["point_x"] == 12
    assert click["point_y"] == 34

    press = next(a for a in result.actions if a["method"] == "press")
    # ★ key 存在 input_value 列（press 恒无输入值，两者互斥）
    assert press["input_value"] == "Enter"


def test_snapshots_have_captured_at(built_zip):
    """★ 快照必须带 wallTime，否则 captured_at 恒 NULL。"""
    result, _z = _parse(built_zip)
    assert result.snapshots, "没有快照"
    assert any(s.captured_at is not None for s in result.snapshots), (
        "所有快照的 captured_at 都是 None —— wallTime 没写进去"
    )


def test_page_url_per_action(built_zip):
    """每个 action 的 page_url 用它自己那一步的快照 URL。"""
    result, _z = _parse(built_zip)
    press = next(a for a in result.actions if a["method"] == "press")
    assert press["page_url"] == "https://ex.test/next.html"


def test_screencast_frames_readable(built_zip):
    """★ 截图帧必须能被 screencast 解析出来，且资源字节读得到。"""
    from traceview.parse.zip_reader import read_resource

    z = open_zip(built_zip)
    try:
        frames = screencast.list_frames(z)
        assert len(frames) == 1
        assert frames[0]["name"] == "page@1-2100.jpeg"
        assert frames[0]["width"] == 800
        got = read_resource(z, frames[0]["name"])
        assert got is not None and got[0].startswith(b"\xff\xd8\xff")
    finally:
        z.close()


def test_network_api_row_is_api(built_zip):
    """★ `_resourceType: xhr` 必须让 is_api 成立。"""
    z = open_zip(built_zip)
    try:
        items = network.list_requests(z)
    finally:
        z.close()
    api = [i for i in items if i["is_api"]]
    assert len(api) == 1, f"接口行数不对：{[(i['method'], i['resource_type']) for i in items]}"
    assert api[0]["method"] == "POST"
    assert api[0]["url"].endswith("/api/cart")


def test_css_resource_resolves_by_mime_without_extension(built_zip):
    """★ 无扩展名的 CSS 条目必须靠 mimeType 进内联包。"""
    from traceview.parse import resources as res_parse

    z = open_zip(built_zip)
    try:
        index, mimes = res_parse.build_indexes(z)
    finally:
        z.close()
    css_sha = "bb" + "0" * 38
    assert mimes.get(css_sha) == "text/css"
    assert index.get("https://ex.test/app.css") == css_sha


def test_extension_files_have_no_archive_remnants():
    """★ 扩展不得残留归档逻辑或多余权限。

    权限是装扩展时给用户看的承诺：`pageCapture` 只服务归档，而 rebuild
    没有归档功能，留着它就是白要一个权限。
    """
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert "pageCapture" not in manifest["permissions"]
    assert "webRequest" in manifest["permissions"]
    assert "debugger" not in manifest["permissions"], (
        "debugger 会在页面挂调试横幅并与用户 DevTools 互斥 —— 不能要"
    )

    bg = _code_only(EXT / "background.js")
    assert "ARCHIVE_PAGE" not in bg
    assert "pageCapture" not in bg


def test_extension_uses_sync_upload_contract():
    """★ 上传必须走 `POST /api/traces`，且**不**轮询 `/api/imports`。

    rebuild 的上传是同步解析的，响应体就是终态。照搬 V2 的轮询会多打
    N 次请求，还会因为 `import_id` 不存在而误报超时。
    """
    src = _code_only(EXT / "recorder" / "session.js")
    assert "/api/traces" in src
    assert "/api/imports" not in src, "不该再轮询导入状态"
    assert "projectId" not in src, "rebuild 没有 project 概念"


def test_recorder_does_not_inline_stylesheets():
    """★ 快照不得把 `<link rel=stylesheet>` 换成 `<style>`。

    扩展录制原版这么干，于是每份快照都带一份完整 CSS：实测 `ab005b51`
    单份 6.9MB、`<style>` 占 **92%**，15 份 = 101MB。rebuild 的渲染期
    本来就会从 `resources/*.css` 内联，存 15 次是纯冗余。
    """
    src = _code_only(EXT / "content" / "recorder.js")
    assert 'return ["STYLE", {}, css]' not in src
    assert "readStylesheetText(node)" not in src
