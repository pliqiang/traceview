"""三种导入来源 + 四条安全边界。

上传是本服务**唯一"别人能让我干活"**的入口，所以这里的断言几乎都关于
"被拒绝时是什么行为"而不是"成功时返回什么"：

1. 字节上限 → 413（不是 422：客户端要能区分"改小再传"与"格式错"）
2. 路径白名单 → 422，且 ``..`` 逃逸与符号链接都不行
3. URL scheme 只允许 http/https → 挡 ``file://`` 读取本地文件
4. 幂等 → 同 sha256 不重复解析（可观察证据：trace_id 不变）
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest


def make_trace_zip(*, frames: int = 1) -> bytes:
    """最小可解析的 trace.zip（一个 action + N 个 frame-snapshot）。

    ★ 字段位置必须与真实 Playwright 一致：``frameId`` / ``snapshotName`` /
    ``callId`` 都在 ``snapshot`` **里面**，不在事件顶层。
    放错位置不会报错，只会被静默跳过 —— 实测过（``snapshots: 0`` 且无 warning）。
    """
    lines = [
        json.dumps({
            "type": "before", "callId": "call@1", "method": "click",
            "params": {}, "startTime": 1000, "endTime": 1010,
            "class": "Frame", "pageId": "page@1",
        })
    ]
    for n in range(frames):
        lines.append(json.dumps({
            "type": "frame-snapshot",
            "snapshot": {
                "callId": "call@1",
                "snapshotName": "before@call@1",
                "pageId": "page@1",
                "frameId": "frame@main",
                "isMainFrame": True,
                "html": f"<div>{n}</div>",
                "viewport": {"width": 1280, "height": 720},
            },
        }))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("trace.trace", "\n".join(lines))
    return buf.getvalue()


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


# ---------------------------------------------------------------------------
# multipart
# ---------------------------------------------------------------------------


def test_multipart_upload_parses(client):
    data = make_trace_zip()
    r = client.post("/api/traces", files={"file": ("t.zip", data, "application/zip")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["action_count"] == 1
    assert body["trace_key"]


def test_upload_is_idempotent(client):
    """同内容重传 → 同一个 trace_id，且不会重复解析（snapshot 数不翻倍）。"""
    data = make_trace_zip(frames=2)
    first = client.post("/api/traces", files={"file": ("a.zip", data, "application/zip")}).json()
    second = client.post("/api/traces", files={"file": ("b.zip", data, "application/zip")}).json()
    assert first["trace_id"] == second["trace_id"]
    assert second["snapshot_count"] == first["snapshot_count"] == 2


def test_empty_upload_is_rejected(client):
    r = client.post("/api/traces", files={"file": ("empty.zip", b"", "application/zip")})
    assert r.status_code == 422
    assert r.json()["error"] == "import_rejected"


def test_non_zip_is_rejected(client):
    r = client.post("/api/traces", files={"file": ("x.zip", b"not a zip", "application/zip")})
    assert r.status_code == 422


def test_oversize_upload_is_413(client, monkeypatch):
    """超限必须是 413，不是 422。

    413 让客户端知道"小一点就能成功"；422 会被理解成"这个文件坏了"。
    """
    monkeypatch.setenv("TRACEVIEW_MAX_TRACE_MB", "1")
    from traceview.settings import reset_settings

    reset_settings()
    # 1MB 上限，喂 2MB
    r = client.post("/api/traces", files={"file": ("big.zip", b"x" * (2 * 1024 * 1024), "application/zip")})
    assert r.status_code == 413, r.text
    assert r.json()["error"] == "too_large"


def test_oversize_leaves_no_temp_files(client, monkeypatch):
    """中断后不能留下临时文件 —— 否则一次失败的 2MB 上传永久占着磁盘。"""
    monkeypatch.setenv("TRACEVIEW_MAX_TRACE_MB", "1")
    from traceview.settings import reset_settings
    from traceview.store import layout

    reset_settings()
    client.post("/api/traces", files={"file": ("big.zip", b"x" * (2 * 1024 * 1024), "application/zip")})
    leftovers = [p for p in layout.root().glob("*.part")]
    assert leftovers == [], f"残留临时文件: {leftovers}"


# ---------------------------------------------------------------------------
# 本地路径
# ---------------------------------------------------------------------------


def test_path_import_disabled_by_default(client, tmp_path):
    """没配 IMPORT_ROOT → 明确拒绝，而不是"任意路径都能读"。"""
    p = tmp_path / "t.zip"
    p.write_bytes(make_trace_zip())
    r = client.post("/api/traces/import-path", json={"path": str(p)})
    assert r.status_code == 422
    assert "未启用" in r.json()["detail"]


def test_path_import_inside_whitelist(client, tmp_path, monkeypatch):
    staged = tmp_path / "allowed"
    staged.mkdir()
    p = staged / "t.zip"
    p.write_bytes(make_trace_zip())

    monkeypatch.setenv("TRACEVIEW_IMPORT_ROOT", str(staged))
    from traceview.settings import reset_settings

    reset_settings()

    r = client.post("/api/traces/import-path", json={"path": str(p), "original_name": "来自 CI"})
    assert r.status_code == 200, r.text
    assert r.json()["original_name"] == "来自 CI"


def test_path_import_outside_whitelist_is_rejected(client, tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    secret = tmp_path / "outside.zip"
    secret.write_bytes(make_trace_zip())

    monkeypatch.setenv("TRACEVIEW_IMPORT_ROOT", str(allowed))
    from traceview.settings import reset_settings

    reset_settings()

    r = client.post("/api/traces/import-path", json={"path": str(secret)})
    assert r.status_code == 422
    assert "不在允许的目录" in r.json()["detail"]


def test_path_traversal_is_blocked(client, tmp_path, monkeypatch):
    """``..`` 逃逸必须在 resolve 之后判，只做字符串前缀比较会被绕过。"""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("TRACEVIEW_IMPORT_ROOT", str(allowed))
    from traceview.settings import reset_settings

    reset_settings()

    escape = allowed / ".." / ".." / "windows" / "win.ini"
    r = client.post("/api/traces/import-path", json={"path": str(escape)})
    assert r.status_code == 422


def test_sibling_directory_prefix_is_not_enough(client, tmp_path, monkeypatch):
    """``/allowed2`` 不该被当成 ``/allowed`` 的子目录（前缀比较的经典坑）。"""
    allowed = tmp_path / "allowed"
    sibling = tmp_path / "allowed2"
    allowed.mkdir()
    sibling.mkdir()
    p = sibling / "t.zip"
    p.write_bytes(make_trace_zip())

    monkeypatch.setenv("TRACEVIEW_IMPORT_ROOT", str(allowed))
    from traceview.settings import reset_settings

    reset_settings()

    r = client.post("/api/traces/import-path", json={"path": str(p)})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# URL
# ---------------------------------------------------------------------------


def test_file_scheme_is_rejected(client):
    """``file://`` 被挡掉 —— 否则这个端点就是一个"读任意本地文件"的原语。"""
    r = client.post("/api/traces/import-url", json={"url": "file:///etc/passwd"})
    assert r.status_code == 422
    assert "http" in r.json()["detail"].lower()


def test_ftp_scheme_is_rejected(client):
    r = client.post("/api/traces/import-url", json={"url": "ftp://example.com/a.zip"})
    assert r.status_code == 422


def test_url_without_host_is_rejected(client):
    r = client.post("/api/traces/import-url", json={"url": "http:///a.zip"})
    assert r.status_code == 422


def test_unreachable_url_is_a_clean_422(client):
    """连不上 → 一句话。不能让 urllib 的异常冒成 500。"""
    r = client.post("/api/traces/import-url", json={"url": "http://127.0.0.1:1/nope.zip"})
    assert r.status_code == 422
    assert r.json()["error"] == "import_rejected"


# ---------------------------------------------------------------------------
# MCP 工具入口
# ---------------------------------------------------------------------------


def test_trace_upload_requires_url_or_path():
    from fastapi import HTTPException

    from traceview.api import routes_mcp

    with pytest.raises(HTTPException) as exc:
        routes_mcp._trace_upload({})
    assert exc.value.status_code == 422

    with pytest.raises(HTTPException) as exc:
        routes_mcp._trace_upload({"url": "http://a/b.zip", "path": "/x/y.zip"})
    assert exc.value.status_code == 422


def test_trace_upload_is_declared_in_manifest():
    from traceview.api import routes_mcp

    names = [spec["name"] for spec in routes_mcp._SPECS]
    assert "trace_upload" in names
    spec = next(s for s in routes_mcp._SPECS if s["name"] == "trace_upload")
    # 没有必填项（url/path 二选一，JSON Schema 表达不了"至少一个"）
    assert spec["inputSchema"]["required"] == []
    assert "url" in spec["inputSchema"]["properties"]
    assert "path" in spec["inputSchema"]["properties"]
