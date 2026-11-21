"""HTTP 层的定位跨版本验证接口。

这一层只测**路由契约**（参数校验、状态码、响应形状、与 service 的接线）。
四态与转移矩阵的语义在 ``test_locator_verify.py`` 里逐格锁着，这里不重复 ——
两处各测一遍会让改规则时出现"改了一处、另一处还绿"的假安全。

★ 这里仍然要有一条**端到端**用例（真实导入的 trace + 两份归档 + 真 DOM）：
  上面那些单元测试把 ``TreeCache`` 换成了夹具，所以它们证明不了
  "路由 → service → 真实归档 DOM"这条链是通的。
"""
from __future__ import annotations

import json
import zipfile

import pytest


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
            "startTime": start,
            "endTime": start,
            "apiName": "click",
            "class": "Frame",
            "method": "click",
            "params": {"selector": selector},
            "pageId": "page@1",
            "frameId": "frame@main",
        },
        {
            "type": "after",
            "callId": call_id,
            "endTime": start + 10,
        },
        {
            "type": "log",
            "callId": call_id,
            "time": start,
            "message": "click",
        },
        {
            "type": "resource-snapshot",
            "snapshot": {
                "request": {
                    "url": f"https://vp.test/{call_id}.png",
                    "method": "GET",
                    "headers": [],
                },
                "response": {
                    "status": 200,
                    "content": {"mimeType": "image/png", "size": 10},
                    "headers": [],
                },
                "resourceType": "image",
                "time": start,
            },
            "_resourceType": "image",
        },
    ]


#: 第一屏：有 .stay / .goes / .dup×3
_HTML_BASE = [
    "HTML",
    {},
    [
        "BODY",
        {},
        ["DIV", {"class": "stay", "id": "keep"}, "稳定"],
        ["DIV", {"class": "goes", "id": "gone"}, "会消失"],
        ["DIV", {"class": "dup", "id": "d0"}, "a"],
        ["DIV", {"class": "dup", "id": "d1"}, "b"],
        ["DIV", {"class": "dup", "id": "d2"}, "c"],
    ],
]

#: 第二屏：.goes 没了，.dup 只剩两个
_HTML_HEAD = [
    "HTML",
    {},
    [
        "BODY",
        {},
        ["DIV", {"class": "stay", "id": "keep"}, "稳定"],
        ["DIV", {"class": "dup", "id": "d0"}, "a"],
        ["DIV", {"class": "dup", "id": "d1"}, "b"],
    ],
]


def _build_zip(path) -> None:
    """一次导入产生两屏同一页面的快照。"""
    lines: list[dict] = [{"type": "context-options", "platform": "chrome-extension"}]
    for i, (call, html) in enumerate(
        (("call@1", _HTML_BASE), ("call@2", _HTML_HEAD)), start=1
    ):
        lines += _action(call, ".goes", "https://vp.test/a", 1000 * i)
        lines.append(_snap(call, "https://vp.test/a", html, 1000 * i + 100))

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines) + "\n")
        z.writestr("trace.network", "")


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
def two_archives(client, tmp_path):
    """两屏同页面的归档 + 该页的 page_key。

    ★ ``frame_id`` 必须显式给：只传 ``seq`` 时 ``resolve_ref`` 会走
      "主帧最后一个 after" 那条路，于是两次调用都落到**同一屏**上，
      算出**同一个 archive_key**（``sha256(trace_key|frame_id|seq)`` 里
      seq 被换掉了）。实测踩到：两次物化返回同一个 key，
      而这样的 fixture 会让"新旧两屏"变成"同一屏自己比自己"，
      测试全绿但什么也没验。
    """
    path = tmp_path / "vp.zip"
    _build_zip(path)
    with path.open("rb") as fh:
        r = client.post("/api/traces", files={"file": ("vp.zip", fh, "application/zip")})
    assert r.status_code == 200, r.text
    trace_id = int(r.json()["trace_id"])

    keys: list[str] = []
    for seq in (0, 1):
        rr = client.post(
            f"/api/traces/{trace_id}/archives",
            json={"frame_id": "frame@main", "seq": seq, "phase": "after"},
        )
        assert rr.status_code == 200, rr.text
        keys.append(str(rr.json()["archive_key"]))

    assert keys[0] != keys[1], "两屏算出了同一个 archive_key，夹具无效"

    tree = client.get("/api/pages/tree").json()
    page_key = ""
    for host in tree["hosts"]:
        for pat in host["patterns"]:
            for arch in pat["archives"]:
                if arch["archive_key"] in keys:
                    page_key = pat["page_key"]
                    break
            if page_key:
                break
        if page_key:
            break
    assert page_key, "没找到这两份归档所属的 page_key"
    return page_key, keys[0], keys[1]


# ---------------------------------------------------------------------------
# 参数校验
# ---------------------------------------------------------------------------


def test_rejects_same_archive(client, two_archives):
    """★ 同一份快照自己比自己 → 422。

    放过去的话每一条都会是 ``ok``（定义上必然），而那份结果看起来完全正常 ——
    调用方会以为"对比过了，没问题"。这与 ``/diff`` 的入口判断同一条理由。
    """
    page_key, base, _head = two_archives
    r = client.get(f"/api/pages/{page_key}/locator-verify?base={base}&head={base}")
    assert r.status_code == 422
    assert "同一份快照" in r.text


def test_rejects_bad_source(client, two_archives):
    """非法的 ``source`` → 422，并且要**列出合法值**。

    只说"参数错误"会让人去猜；列出合法值才叫能在一次交互里改对。
    """
    page_key, base, head = two_archives
    r = client.get(
        f"/api/pages/{page_key}/locator-verify?base={base}&head={head}&source=wat"
    )
    assert r.status_code == 422
    body = json.loads(r.text)
    detail = body.get("detail")
    assert isinstance(detail, dict), detail
    assert detail["error"] == "source_invalid"
    assert set(detail["valid"]) == {"saved", "collected", "both"}


def test_rejects_nonpositive_limit(client, two_archives):
    page_key, base, head = two_archives
    r = client.get(
        f"/api/pages/{page_key}/locator-verify?base={base}&head={head}&limit=0"
    )
    assert r.status_code == 422


def test_rejects_unsafe_archive_key(client):
    """非法归档 key → 404（不是 500，也不是静默空结果）。"""
    r = client.get("/api/pages/p1/locator-verify?base=../etc&head=ok")
    assert r.status_code in (404, 422)


def test_requires_both_base_and_head(client, two_archives):
    """两个方向都必须显式给 —— 少一个就是 422，不许猜。"""
    page_key, base, _head = two_archives
    assert client.get(f"/api/pages/{page_key}/locator-verify?base={base}").status_code == 422
    assert client.get(f"/api/pages/{page_key}/locator-verify?head={base}").status_code == 422


# ---------------------------------------------------------------------------
# 端到端：真实归档 DOM
# ---------------------------------------------------------------------------


def test_end_to_end_four_states_on_real_archives(client, two_archives):
    """真实导入的两屏 → 四态与转移都要正确。

    ★ 这条不能被单元测试替代：那些用例把 ``TreeCache`` 换掉了，
      证明不了"路由 → service → 真实归档 → 真实 DOM"是通的。
    """
    page_key, base, head = two_archives

    # 先建一块切块，再往里塞两条已保存定位：一条稳定、一条会消失
    rr = client.put(
        f"/api/pages/{page_key}/regions",
        json={
            "archive_key": base,
            "viewport": {"w": 800, "h": 600},
            "regions": [
                {
                    "signature": "#page-left|left_rail",
                    "name": "左栏",
                    "kind": "left_rail",
                    "box": {"x": 0, "y": 0, "w": 200, "h": 600},
                }
            ],
        },
    )
    assert rr.status_code == 200, rr.text
    regions = client.get(f"/api/pages/{page_key}/regions").json()["regions"]
    rid = regions[0]["id"]
    for sel, tag in ((".stay", "div"), (".goes", "div")):
        rr = client.post(
            f"/api/pages/{page_key}/regions/{rid}/elements",
            json={
                "items": [
                    {
                        "selector": sel,
                        "tag": tag,
                        "text": "",
                        "local_box": {"x": 0, "y": 0, "w": 10, "h": 10},
                    }
                ]
            },
        )
        assert rr.status_code == 200, rr.text

    r = client.get(
        f"/api/pages/{page_key}/locator-verify?base={base}&head={head}&source=saved"
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["verify_version"] == "locator-verify/1"
    assert body["base_archive"] == base
    assert body["head_archive"] == head

    by_sel = {row["selector"]: row for row in body["rows"]}
    assert by_sel[".stay"]["base"] == "hit"
    assert by_sel[".stay"]["head"] == "hit"
    assert by_sel[".stay"]["verdict"] == "ok"

    # ★ 旧屏在、新屏没了 → regressed（这是"改版导致失效"，最该修的一类）
    assert by_sel[".goes"]["base"] == "hit"
    assert by_sel[".goes"]["head"] == "miss"
    assert by_sel[".goes"]["verdict"] == "regressed"

    # summary 的数字要与 rows 对得上（两个都对却互相打脸是最难查的界面问题）
    assert body["summary"]["total"] == len(body["rows"])
    assert body["summary"]["head_states"]["miss"] == 1
    assert body["summary"]["regressed"] == 1
    assert body["summary"]["ok"] == 1


def test_end_to_end_carries_limits(client, two_archives):
    """``limits`` 必须出现且包含最容易误用的两条。"""
    page_key, base, head = two_archives
    body = client.get(
        f"/api/pages/{page_key}/locator-verify?base={base}&head={head}"
    ).json()
    joined = " ".join(body["limits"])
    assert "只从旧屏取定位" in joined
    assert "不判断命中元素是不是当初那一个" in joined


def test_end_to_end_empty_is_ok_not_error(client, two_archives):
    """页面还没有任何定位 → 200 + 空结果。

    现库里 ``locators.json`` 全 0 条；把它当错误会让"还没标注的页面"
    看起来是坏的。
    """
    page_key, base, head = two_archives
    r = client.get(
        f"/api/pages/{page_key}/locator-verify?base={base}&head={head}&source=saved"
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["total"] == 0
    assert body["rows"] == []
