"""真 MCP 协议门面：两处门禁、Schema→签名桥、与 HTTP 面的共存。

★ 为什么用裸 JSON-RPC 而不是 MCP 客户端：这里要验证的是**协议层行为**
（401 的 WWW-Authenticate、tools/list 的裁剪、tools/call 的 isError）。
用客户端库会把 SDK 的会话/重连逻辑也拉进来，失败时更难定位是本项目
还是 SDK 的问题。

``host`` 头必须写成 ``127.0.0.1:9411``：SDK 的 DNS-rebinding 保护会拒掉
``testserver``（421），那是**正确的**行为，不该为了测试放宽。
"""
from __future__ import annotations

import json

import pytest

ISSUER = "http://127.0.0.1:9411"
HOST = "127.0.0.1:9411"
HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
    "host": HOST,
}


def _init() -> dict:
    return {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1"},
        },
    }


def _sse(resp) -> list[dict]:
    return [json.loads(l[6:]) for l in resp.text.splitlines() if l.startswith("data: ")]


def _rpc(client, token: str, payload: dict) -> dict:
    """发一条 JSON-RPC 并取回最后一条 SSE 结果。"""
    r = client.post("/mcp", json=payload, headers={**HEADERS, "Authorization": f"Bearer {token}"})
    assert r.status_code == 200, f"{r.status_code}: {r.text[:200]}"
    msgs = _sse(r)
    assert msgs, f"没有 SSE 数据: {r.text[:200]}"
    return msgs[-1]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("TRACEVIEW_MCP_URL", ISSUER)
    monkeypatch.setenv("TRACEVIEW_MCP_OAUTH", "true")
    monkeypatch.delenv("TRACEVIEW_MCP_DEFAULT_TOKEN", raising=False)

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
def read_token(client) -> str:
    """走一遍 OAuth 拿只读 token。"""
    import base64
    import hashlib
    import urllib.parse

    reg = client.post("/register", json={"redirect_uris": ["http://localhost:9/cb"], "client_name": "read"})
    cid, secret = reg.json()["client_id"], reg.json()["client_secret"]
    verifier = "v" * 43
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    r = client.get("/authorize", params={
        "client_id": cid, "redirect_uri": "http://localhost:9/cb",
        "response_type": "code", "code_challenge": challenge, "scope": "trace:read",
    }, follow_redirects=False)
    pending = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["id"][0]
    r = client.post("/oauth/consent", data={"id": pending, "action": "grant", "tier": "read"},
                    follow_redirects=False)
    code = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["code"][0]
    tok = client.post("/token", data={
        "grant_type": "authorization_code", "code": code, "client_id": cid,
        "client_secret": secret, "code_verifier": verifier,
        "redirect_uri": "http://localhost:9/cb",
    })
    return tok.json()["access_token"]


@pytest.fixture
def full_token(client) -> str:
    from traceview.store import mcp_registry

    return mcp_registry.get_default_token()["token"]


# ---------------------------------------------------------------------------
# 鉴权
# ---------------------------------------------------------------------------


def test_unauthenticated_is_401(client):
    r = client.post("/mcp", json=_init(), headers=HEADERS)
    assert r.status_code == 401
    assert "resource_metadata" in (r.headers.get("www-authenticate") or "")


def test_read_token_lists_only_read_tools(client, read_token):
    assert client.post("/mcp", json=_init(),
                       headers={**HEADERS, "Authorization": f"Bearer {read_token}"}).status_code == 200
    result = _rpc(client, read_token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in result["result"]["tools"]]
    # 只读档 = "看清楚"的最小集合：步骤 / 视图 / 页面目录 / 页面画像 / 切块元素 /
    # 定位候选。最后一条与 get_page 同级：只读、只花 token，是"这个元素还有哪些
    # 写法"的最小回答（见 store/mcp_registry.SEED_TOOL_TIERS）。
    assert names == [
        "list_steps",
        "get_view",
        "list_pages",
        "get_page",
        "get_locator_candidates",
        "verify_locators",
    ]


def test_full_token_lists_all_tools(client, full_token):
    _rpc(client, full_token, _init())
    result = _rpc(client, full_token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in result["result"]["tools"]]
    assert set(names) == {
        "list_steps", "get_view", "get_step_context", "get_screenshot",
        "list_network_requests", "get_network_request", "trace_upload",
        "list_pages", "get_page",
        "annotate_element", "get_region_screenshot", "compare_snapshots",
        "get_locator_candidates", "verify_locators",
    }
    assert len(names) == 14


# ---------------------------------------------------------------------------
# 门禁 2：越档调用
# ---------------------------------------------------------------------------


def test_calling_a_full_only_tool_with_read_token_is_iserror(client, read_token):
    """★ 只拦 tools/list 是不够的：客户端可以手工构造 tools/call。

    越档必须返回 ``result.isError=true``（HTTP 仍是 200）——
    MCP 客户端看的是 isError，把 HTTP 码改成 403 会被当成传输故障去重试。
    """
    _rpc(client, read_token, _init())
    result = _rpc(client, read_token, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "get_network_request", "arguments": {"trace_id": 1, "seq_no": 1}},
    })
    assert result["result"]["isError"] is True
    message = result["result"]["content"][0]["text"]
    assert "全部工具" in message, "错误文案必须说清缺哪一档"
    assert "只读" in message, "也要说清现在是什么档"


def test_deny_message_names_the_missing_tier(client, read_token):
    from traceview.api.mcp import tiers

    message = tiers.deny_message("get_screenshot", set(tiers and {"trace:read"}))
    assert "get_screenshot" in message
    assert "全部工具" in message


def test_compare_snapshots_is_gated_like_other_full_tools(client, read_token):
    """★ 新工具必须过同一道门禁，而不是"忘了注册所以谁都能用"。

    档位表是**数据**（``mcp_tool_tiers``），代码只在**表为空时**播种。所以加了
    新工具之后必须显式插一行 —— 不插的话它不是"谁都能调"，而是"谁都不能调"，
    而且 ``/mcp/config`` 会把它标成未分配。这个测试同时卡住这两种偏差。
    """
    _rpc(client, read_token, _init())
    result = _rpc(client, read_token, {
        "jsonrpc": "2.0", "id": 9, "method": "tools/call",
        "params": {
            "name": "compare_snapshots",
            "arguments": {"page_key": "p0", "left": "a", "right": "b"},
        },
    })
    assert result["result"]["isError"] is True
    message = result["result"]["content"][0]["text"]
    assert "全部工具" in message
    # 只读档的 tools/list 里不能出现它
    listed = _rpc(client, read_token, {"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
    names = [t["name"] for t in listed["result"]["tools"]]
    assert "compare_snapshots" not in names


# ---------------------------------------------------------------------------
# Schema → 签名桥
# ---------------------------------------------------------------------------


def test_tool_schema_survives_the_signature_bridge(client, full_token):
    """注册到 MCP 的 inputSchema 必须与 ``_SPECS`` 声明的等价。

    桥的失败方式很隐蔽：enum 退化成普通 string、必填变可选 ——
    服务照常工作，只是校验变松了。所以逐项断言关键性质。
    """
    _rpc(client, full_token, _init())
    result = _rpc(client, full_token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = {t["name"]: t for t in result["result"]["tools"]}

    # 线上字段名是 ``inputSchema``（MCP 规范）；SDK 内部对象属性叫 ``input_schema``
    def schema(name: str) -> dict:
        tool = tools[name]
        return tool.get("inputSchema") or tool["input_schema"]

    view = schema("get_view")
    assert view["required"] == ["trace_id"]
    assert view["properties"]["mode"]["enum"] == ["lite", "full", "interactive"]
    assert view["properties"]["mode"]["default"] == "lite"
    assert view["properties"]["phase"]["enum"] == ["before", "after", "input"]
    assert view["properties"]["trace_id"]["description"]

    net = schema("get_network_request")
    assert net["required"] == ["trace_id", "seq_no"], "必填项不能被桥吃成可选"

    # ★ 回归：数组属性不能被桥反推成 string（docs/ai-locator-plan.md §11.1）。
    # 曾经 annotate_element.items 声明是 array，注解却退化成 str ——
    # /mcp 面传 list 被 SDK 拒、传 JSON 字符串被业务层拒，两条路都死。
    items = schema("annotate_element")["properties"]["items"]
    assert items["type"] == "array", "items 必须是 array，不能是 string"
    assert items["items"]["type"] == "object"


def test_missing_required_argument_is_rejected(client, full_token):
    _rpc(client, full_token, _init())
    result = _rpc(client, full_token, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "get_view", "arguments": {}},
    })
    assert result["result"]["isError"] is True
    assert "trace_id" in result["result"]["content"][0]["text"]


def test_bad_enum_is_rejected(client, full_token):
    _rpc(client, full_token, _init())
    result = _rpc(client, full_token, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "get_view", "arguments": {"trace_id": 1, "mode": "tiny"}},
    })
    assert result["result"]["isError"] is True


def test_missing_trace_becomes_readable_tool_error(client, full_token):
    """trace 不存在 → 一句话，不是 ``HTTPException(404)`` 的实现细节。"""
    _rpc(client, full_token, _init())
    result = _rpc(client, full_token, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "list_steps", "arguments": {"trace_id": 99999}},
    })
    assert result["result"]["isError"] is True
    text = result["result"]["content"][0]["text"]
    assert "99999" in text
    assert "HTTPException" not in text


def test_annotate_element_accepts_real_list_on_mcp_face(client, full_token):
    """``/mcp`` 面用**真实 list** 调 ``annotate_element:add`` 能走通（§11.1 验收）。

    修复前 SDK 会先按 ``str`` 注解拒绝 list（``Input should be a valid string``）；
    改传 JSON 字符串能过 SDK，但业务层 ``_annotate_element`` 又要求真 list 而 422。
    所以这里必须端到端走 ``tools/call``，不能只测 schema。

    ★ 注意 selector 仍要传：``_annotate_element`` 在读取 ``items`` **之前**就
      无条件要求 ``selector`` 非空（``routes_mcp.py`` 的 add 分支），尽管
      ``_SCHEMA_ANNOTATE.items.description`` 写着"给了它就不看 selector"。
      这是另一个既存不一致，**不在本次 §11.1 的修复范围内**（文档明确要求
      "MCP 侧改动仅此一处"）。这里传一个占位 selector 满足校验，而断言写入
      的是 ``items`` 的内容 —— 顺便验证批量形态确实优先于单条 selector。
    """
    import gzip

    from traceview.api import services_pages
    from traceview.store import layout

    host, pattern = "console.example.com", "/v/list/:id"
    page_key = services_pages.page_key_for(host, pattern)
    archive_key = "aaaa1111aaaa1111"
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps({"archive_key": archive_key, "host": host, "path_pattern": pattern,
                    "created_at": "2026-01-01T00:00:00Z", "viewport_w": 1000,
                    "viewport_h": 800, "resource_count": 0, "missing_resource_count": 0}),
        encoding="utf-8",
    )
    layout.archive_html(archive_key).write_text("<html><body><div id='left'>L</div></body></html>",
                                                encoding="utf-8")
    with gzip.open(layout.archive_view_json(archive_key), "wt", encoding="utf-8") as fh:
        fh.write(json.dumps({"viewport": {"w": 1000, "h": 800}, "total_elements": 1,
                             "elements": [{"i": 0, "tag": "div", "depth": 1,
                                           "sel": "#left", "text": ""}]}))
    services_pages.ensure_meta(page_key, host, pattern)
    client.put(
        f"/api/pages/{page_key}/regions",
        json={"archive_key": archive_key, "viewport": {"w": 1000, "h": 800},
              "regions": [{"id": "r-left", "kind": "left_rail", "sel": "#left",
                           "box": {"x": 0, "y": 0, "w": 200, "h": 800}}]},
    )

    _rpc(client, full_token, _init())
    result = _rpc(client, full_token, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {
            "name": "annotate_element",
            "arguments": {
                "action": "add",
                "page_key": page_key,
                "region_id": "r-left",
                "selector": "#placeholder",  # 见 docstring：业务层仍无条件要求它
                # ★ 原生 list，不是 JSON 字符串
                "items": [{"selector": "#left a", "tag": "a", "text": "首页"}],
            },
        },
    })
    assert result["result"]["isError"] is not True, result["result"]["content"][0]["text"]
    text = result["result"]["content"][0]["text"]
    assert '"added": 1' in text or '"added":1' in text

    from traceview.api import services_locators

    loc = services_locators.read_locators(page_key)["locators"][0]
    assert loc["selector"] == "#left a"
    assert loc["actor"] == "mcp"


# ---------------------------------------------------------------------------
# 运行中改库即生效
# ---------------------------------------------------------------------------


def test_tier_change_takes_effect_without_restart(client, read_token):
    """把 ``list_steps`` 提到 full 档 → 同一个 read token 下一次 tools/list 就看不到它。

    这一条是"档位真在数据库里"的端到端证据：不重启、不重建 server、
    不重新鉴权，只改一行 SQL。
    """
    from traceview.store import db

    _rpc(client, read_token, _init())
    before = [t["name"] for t in _rpc(
        client, read_token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )["result"]["tools"]]
    assert "list_steps" in before

    with db.connect() as c:
        c.execute("UPDATE mcp_tool_tiers SET tier_id='full' WHERE tool_name='list_steps'")

    after = [t["name"] for t in _rpc(
        client, read_token, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
    )["result"]["tools"]]
    assert "list_steps" not in after
    # 只读档剩下的：视图 / 页面目录 / 页面画像 / 定位候选 / 定位验证
    # （后两个都与 get_page 同级：只读、只花 token）
    assert after == [
        "get_view",
        "list_pages",
        "get_page",
        "get_locator_candidates",
        "verify_locators",
    ]


# ---------------------------------------------------------------------------
# 与其它端点共存
# ---------------------------------------------------------------------------


def test_api_endpoints_still_work_alongside_mcp(client):
    """Mount("/") 必须最后挂，否则 /api/* 全被吞掉。"""
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/traces").status_code == 200
    assert client.get("/api/mcp/config").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200
    # 旧的 HTTP 工具面仍在
    assert client.get("/mcp/ai").status_code == 200


def test_health_reports_mcp_state_honestly(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True, "MCP 是否可用不该影响整体健康"
    assert body["mcp"]["available"] is True
    assert body["mcp"]["oauth_enabled"] is True
    assert body["mcp"]["default_identity"] is True
    assert body["mcp"]["sdk_version"] != "unknown"


def test_config_matches_actual_tools_list(client, full_token):
    """配置页显示的矩阵必须与真实 ``tools/list`` 一致。

    两处判据同源（``api/mcp/tiers.py``）——这条断言就是那个"同源"的证明。
    不一致的表现是"页面说能用、实际不给用"，比不显示更糟。
    """
    config = client.get("/api/mcp/config").json()
    advertised = {t["name"] for t in config["tools"] if t["available_in"]["full"]}

    _rpc(client, full_token, _init())
    actual = {t["name"] for t in _rpc(
        client, full_token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )["result"]["tools"]}

    assert advertised == actual
