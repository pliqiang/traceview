"""扩展分发端点：预配置打包、诚实降级、不泄漏私钥。

这里的断言都对应**会真的咬人**的场景：

- 部署到别的地址后，包里的默认平台地址必须跟着变 —— 否则使用者装完
  连不上，而且 popup 里那行 `127.0.0.1:9411` 看起来"很正常"，没人会怀疑它。
- 服务端没带 `extension/` 目录时必须 404 + 说清缺什么，不能给一个坏包。
- 手工打包留下的 `.pem` / `.crx` 绝不能进下载包（那是扩展的私钥）。
- `DEFAULT_SERVER` 那个常量被改名时必须**报错**，不能静默发出一个仍指向
  127.0.0.1 的包。
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from traceview.api import services_extension as ext
from traceview.app import create_app

EXT = Path(__file__).resolve().parents[1] / "extension"
NODE = shutil.which("node")

#: 源码里实际存在的文件（新增文件时这条会红，是想要的：包内容要有人确认过）
EXPECTED = {
    "background.js",
    "manifest.json",
    "popup.html",
    "popup.js",
    "README.md",
    "content/recorder.js",
    "recorder/resources.js",
    "recorder/session.js",
    "recorder/trace-builder.js",
    "recorder/zip.js",
}


@pytest.fixture(autouse=True)
def _clear_cache():
    ext._CACHE.clear()
    yield
    ext._CACHE.clear()


@pytest.fixture()
def client():
    return TestClient(create_app())


def _names(data: bytes) -> set[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return set(zf.namelist())


# ---------------------------------------------------------------------------
# 1. 信息端点
# ---------------------------------------------------------------------------


def test_info_reports_available_and_version(client):
    r = client.get("/api/extension")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert body["reason"] == ""
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert body["version"] == manifest["version"]
    assert body["files"] == len(EXPECTED)
    assert body["zip_bytes"] > 0
    assert body["sha256"]


def test_info_prefills_request_origin(client):
    """默认预填的是**这次请求的地址**，不是源码里的 127.0.0.1:9411。"""
    body = client.get("/api/extension").json()
    assert body["server"] == "http://testserver"
    assert "127.0.0.1" not in body["server"]


# ---------------------------------------------------------------------------
# 2. 包内容
# ---------------------------------------------------------------------------


def test_zip_contains_every_source_file(client):
    r = client.get("/api/extension/zip")
    assert r.status_code == 200, r.text
    names = _names(r.content)
    assert EXPECTED <= names
    assert "安装说明.txt" in names


def test_zip_rewrites_default_server(client):
    """★ 核心行为：包里的 popup.js 指向下载它的那个服务。"""
    data = client.get("/api/extension/zip").content
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        js = zf.read("popup.js").decode("utf-8")
    assert 'const DEFAULT_SERVER = "http://testserver";' in js
    assert 'const DEFAULT_SERVER = "http://127.0.0.1:9411";' not in js


def test_server_query_overrides_origin(client):
    """反代没透传 X-Forwarded-* 时，用 ?server= 显式指定对外地址。"""
    data = client.get(
        "/api/extension/zip", params={"server": "https://trace.example.com/"}
    ).content
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        js = zf.read("popup.js").decode("utf-8")
    # 末尾斜杠被去掉：popup 自己还会再去一次，这里统一成不带斜杠
    assert 'const DEFAULT_SERVER = "https://trace.example.com";' in js


def test_install_note_carries_server(client):
    data = client.get(
        "/api/extension/zip", params={"server": "https://trace.example.com"}
    ).content
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        note = zf.read("安装说明.txt").decode("utf-8")
    assert "https://trace.example.com" in note
    # 必须写明"选目录不是选文件"，这是这种装法最常见的失败
    assert "选目录" in note


def test_download_headers(client):
    r = client.get("/api/extension/zip")
    assert r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.zip"')
    assert r.headers["x-extension-server"] == "http://testserver"
    assert r.headers["etag"].startswith('"')


def test_zip_is_byte_stable(client):
    """同样的文件 + 同样的地址 → 同样的字节（固定时间戳，缓存才有意义）。"""
    a = client.get("/api/extension/zip").content
    b = client.get("/api/extension/zip").content
    assert a == b


# ---------------------------------------------------------------------------
# 3. 诚实降级 / 拒绝发坏包
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["ftp://x/", "not-a-url", "//no-scheme", "http://"])
def test_bad_server_override_is_rejected(client, bad):
    """给错地址要 400，不能默默退回请求地址 —— 那会预填一个错的地址。"""
    r = client.get("/api/extension/zip", params={"server": bad})
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "bad_server"


def test_empty_server_falls_back_to_request_origin(client):
    """空串 = 不传，走请求地址（前端不带这个参数就是这种情况）。"""
    data = client.get("/api/extension/zip", params={"server": ""}).content
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        js = zf.read("popup.js").decode("utf-8")
    assert 'const DEFAULT_SERVER = "http://testserver";' in js


def test_missing_extension_dir_is_honest(client, monkeypatch, tmp_path):
    """服务端只拷了 traceview/ 没拷 extension/ —— 说清缺什么，不给坏包。"""
    monkeypatch.setattr(ext, "EXT_DIR", tmp_path / "nope")
    info = client.get("/api/extension").json()
    assert info["available"] is False
    assert "nope" in info["reason"]

    r = client.get("/api/extension/zip")
    assert r.status_code == 404
    assert r.json()["error"] == "extension_unavailable"


def test_private_key_and_crx_are_excluded(client, monkeypatch, tmp_path):
    """★ 手工「打包扩展程序」会在目录里留 .pem 私钥，它不能进下载包。"""
    dst = tmp_path / "extension"
    shutil.copytree(EXT, dst)
    (dst / "extension.pem").write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    (dst / "trace.crx").write_bytes(b"crx")
    monkeypatch.setattr(ext, "EXT_DIR", dst)

    names = _names(client.get("/api/extension/zip").content)
    assert not [n for n in names if n.endswith((".pem", ".crx"))]


def test_renamed_constant_fails_loudly(monkeypatch, tmp_path):
    """常量改名 → 报错，而不是发出一个仍指向 127.0.0.1 的包。"""
    dst = tmp_path / "extension"
    shutil.copytree(EXT, dst)
    js = (dst / "popup.js").read_text(encoding="utf-8")
    (dst / "popup.js").write_text(
        js.replace("const DEFAULT_SERVER", "const SERVER_BASE"), encoding="utf-8"
    )
    monkeypatch.setattr(ext, "EXT_DIR", dst)
    with pytest.raises(ext.ExtensionPackError) as ei:
        ext.build_zip("http://testserver")
    assert "DEFAULT_SERVER" in str(ei.value)


# ---------------------------------------------------------------------------
# 4. 改写后的 JS 仍然是合法 JS
# ---------------------------------------------------------------------------


@pytest.mark.skipif(NODE is None, reason="需要 node 做语法检查")
def test_rewritten_popup_js_parses(client, tmp_path):
    """文本改写最容易把引号/分号写坏，所以真让 node 读一遍。"""
    data = client.get("/api/extension/zip").content
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        js = zf.read("popup.js")
    target = tmp_path / "popup.js"
    target.write_bytes(js)
    proc = subprocess.run([NODE, "--check", str(target)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(NODE is None, reason="需要 node 做语法检查")
def test_all_packaged_js_parses(client, tmp_path):
    data = client.get("/api/extension/zip").content
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        js_files = [n for n in zf.namelist() if n.endswith(".js")]
        assert len(js_files) >= 6
        for name in js_files:
            target = tmp_path / name.replace("/", "_")
            target.write_bytes(zf.read(name))
            proc = subprocess.run(
                [NODE, "--check", str(target)], capture_output=True, text=True
            )
            assert proc.returncode == 0, f"{name}: {proc.stderr}"
