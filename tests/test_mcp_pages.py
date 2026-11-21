"""MCP 页面侧五个工具：调用形状、写入落点、图片桥。

★ 图片桥那两条最要紧：``inline=true`` 的返回必须是**真正的 MCP 图片内容**
  （不是 JSON 里一段 base64），否则多模态模型读到的是一串字母。这条判断
  只有解码后是 PNG 才算通过。
"""
from __future__ import annotations

import base64
import json

import pytest

from traceview.api import routes_mcp, services_pages
from traceview.store import layout


@pytest.fixture()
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


HOST = "console.example.com"
PATTERN = "/v/list/:id"
PAGE_KEY = services_pages.page_key_for(HOST, PATTERN)


@pytest.fixture()
def page(client):
    import gzip

    archive_key = "aaaa1111aaaa1111"
    layout.archive_dir(archive_key).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(archive_key).write_text(
        json.dumps(
            {
                "archive_key": archive_key,
                "label": "a",
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": "2026-01-01T00:00:00Z",
                "viewport_w": 1000,
                "viewport_h": 800,
                "resource_count": 0,
                "missing_resource_count": 0,
            }
        ),
        encoding="utf-8",
    )
    layout.archive_html(archive_key).write_text(
        "<!doctype html><html><body><div id='left'>L</div>"
        "<div id='list'>M</div></body></html>",
        encoding="utf-8",
    )
    with gzip.open(layout.archive_view_json(archive_key), "wt", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "viewport": {"w": 1000, "h": 800},
                    "total_elements": 2,
                    "elements": [
                        {"i": 0, "tag": "div", "depth": 1, "sel": "#left", "text": ""},
                        {"i": 1, "tag": "div", "depth": 1, "sel": "#list", "text": ""},
                    ],
                }
            )
        )
    services_pages.ensure_meta(PAGE_KEY, HOST, PATTERN)
    client.put(
        f"/api/pages/{PAGE_KEY}/regions",
        json={
            "archive_key": archive_key,
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r-left", "name": "左侧导航栏", "kind": "left_rail", "sel": "#left",
                 "box": {"x": 0, "y": 0, "w": 200, "h": 800}},
            ],
        },
    )
    services_pages.refresh_counts(PAGE_KEY)
    return archive_key


def _call(tool: str, arguments: dict) -> dict:
    r = routes_mcp.call_tool(routes_mcp.ToolCall(tool=tool, arguments=arguments))
    return r["result"]


# ---------------------------------------------------------------------------
# list_pages / get_page
# ---------------------------------------------------------------------------


def test_list_pages_returns_url_without_host(client, page):
    out = _call("list_pages", {})
    assert out["total"] == 1
    item = out["pages"][0]
    assert item["url"] == PATTERN
    assert item["page_key"] == PAGE_KEY
    assert item["archive_count"] == 1
    assert item["region_count"] == 1
    assert "example.com" not in json.dumps(out)


def test_list_pages_q_filters(client, page):
    assert _call("list_pages", {"q": "/v/list"})["total"] == 1
    assert _call("list_pages", {"q": "/nothing"})["total"] == 0


def test_get_page_gives_four_things(client, page):
    out = _call("get_page", {"page_key": PAGE_KEY})
    assert out["url"] == PATTERN
    assert out["archive_key"] == page
    assert out["dom"]["source"] == "frozen_view"
    assert out["dom"]["total_elements"] == 2
    region = out["regions"][0]
    # 名称 + 范围。★ MCP 面只给 x/y/w/h：viewport/scroll/observed_at 是
    #   还原像素与核对截图用的内部字段，AI 判断"这块在哪多大"用不上。
    assert region["name"] == "左侧导航栏"
    assert region["range"] == {"x": 0, "y": 0, "w": 200, "h": 800}
    assert region["shot"].startswith(f"/api/pages/{PAGE_KEY}/regions/r-left/shot")
    assert "example.com" not in json.dumps(out)


def test_get_page_include_dom_elements_is_lite(client, page):
    out = _call("get_page", {"page_key": PAGE_KEY, "include_dom": "elements"})
    first = out["dom"]["elements"][0]
    assert set(first) == {"i", "tag", "depth", "sel"}
    assert "attrs" not in first


def test_get_page_unknown_page_is_readable_error(client):
    from traceview.model import NotFound

    with pytest.raises(NotFound):
        _call("get_page", {"page_key": "pdeadbeefdeadbee"})


# ---------------------------------------------------------------------------
# get_region_elements
# ---------------------------------------------------------------------------


def test_annotate_list_gives_ids_and_range_without_selector(client, page):
    """list 动作：拿到 element_id 与范围，**不给 selector**。"""
    _call(
        "annotate_element",
        {"action": "add", "page_key": PAGE_KEY, "region_id": "r-left",
         "selector": "#left a", "tag": "a", "text": "首页", "archive_key": page},
    )
    out = _call(
        "annotate_element",
        {"action": "list", "page_key": PAGE_KEY, "region_id": "r-left",
         "archive_key": page},
    )
    assert out["region"]["name"] == "左侧导航栏"
    assert out["region"]["range"] == {"x": 0, "y": 0, "w": 200, "h": 800}
    assert out["total"] == 1
    assert out["unnamed"] == 1
    element = out["elements"][0]
    assert element["id"]
    assert element["range"] == {"x": 0, "y": 0, "w": 0, "h": 0} or element["range"] is None
    # 只读输出里没有 selector
    assert "selector" not in element


# ---------------------------------------------------------------------------
# annotate_element
# ---------------------------------------------------------------------------


def test_annotate_add_update_delete_roundtrip(client, page):
    added = _call(
        "annotate_element",
        {"action": "add", "page_key": PAGE_KEY, "region_id": "r-left",
         "selector": "#left a", "tag": "a", "text": "首页", "archive_key": page},
    )
    assert added["added"] == 1
    assert added["written_to"] == {"page_key": PAGE_KEY, "region_id": "r-left"}

    elements = _call(
        "annotate_element", {"action": "list", "page_key": PAGE_KEY, "region_id": "r-left"}
    )
    element_id = elements["elements"][0]["id"]

    updated = _call(
        "annotate_element",
        {"action": "update", "page_key": PAGE_KEY, "element_id": element_id,
         "name": "首页入口", "note": "MCP 标注"},
    )
    assert updated["element"]["name"] == "首页入口"
    assert updated["element"]["note"] == "MCP 标注"

    deleted = _call(
        "annotate_element",
        {"action": "delete", "page_key": PAGE_KEY, "element_id": element_id},
    )
    assert deleted["deleted"] == element_id
    left = _call(
        "annotate_element", {"action": "list", "page_key": PAGE_KEY, "region_id": "r-left"}
    )
    assert left["total"] == 0


def test_annotate_add_requires_region_and_selector(client, page):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _call("annotate_element", {"action": "add", "page_key": PAGE_KEY})
    assert exc.value.status_code == 422
    assert exc.value.detail["argument"] == "region_id"


def test_annotate_writes_actor_mcp(client, page):
    _call(
        "annotate_element",
        {"action": "add", "page_key": PAGE_KEY, "region_id": "r-left",
         "selector": "#left a"},
    )
    from traceview.api import services_locators

    loc = services_locators.read_locators(PAGE_KEY)["locators"][0]
    assert loc["actor"] == "mcp"


def test_annotate_does_not_create_pages(client):
    """AI 不该顺手造出空页面：页面必须已存在。"""
    from traceview.model import NotFound

    with pytest.raises(NotFound):
        _call(
            "annotate_element",
            {"action": "add", "page_key": "pnewnewnewnewnew0", "region_id": "r1",
             "selector": "#x"},
        )


def test_annotate_batch_items_via_http_face(client, page):
    """``/mcp/ai`` 面的批量 list 路径（§11.1 第 3 条验收）。

    ★ 唯一规范形状是**原生 list**，不收 JSON 字符串：
    ``/mcp`` 收 jsonstr 而 ``_annotate_element`` 要 list，正是这个 bug 的成因，
    不能反向把它固化成契约。

    ★ ``selector`` 仍要传：业务层在读 ``items`` 之前无条件要求它非空
    （见 test_mcp_server.py 同名用例的说明）。这是既存不一致，不在 §11.1 范围。
    """
    r = client.post(
        "/mcp/ai",
        json={
            "tool": "annotate_element",
            "arguments": {
                "action": "add",
                "page_key": PAGE_KEY,
                "region_id": "r-left",
                "selector": "#placeholder",
                "items": [
                    {"selector": "#left a", "tag": "a", "text": "首页"},
                    {"selector": "#left b", "tag": "b", "text": "次页"},
                ],
            },
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["result"]["added"] == 2

    from traceview.api import services_locators

    sels = {l["selector"] for l in services_locators.read_locators(PAGE_KEY)["locators"]}
    assert sels == {"#left a", "#left b"}


# ---------------------------------------------------------------------------
# get_region_screenshot
# ---------------------------------------------------------------------------


def test_screenshot_reports_missing_box_honestly(client, page):
    out = _call(
        "get_region_screenshot",
        {"page_key": PAGE_KEY, "region_id": "r-left", "archive_key": "zzzz9999zzzz9999"},
    )
    assert out["found"] is False
    assert out["reason"] == "not_annotated_in_archive"
    assert out["annotated_in"] == [page]


def test_screenshot_inline_produces_real_image_content(client, page):
    """★ inline=true 必须产出真正的 MCP 图片块（解码后是 PNG）。"""
    from mcp.server.mcpserver.utilities.func_metadata import _convert_to_content
    from mcp_types import ImageContent, TextContent

    fn = None
    for spec in routes_mcp._SPECS:
        if spec["name"] == "get_region_screenshot":
            fn = spec["fn"]
    assert fn is not None

    raw = fn({"page_key": PAGE_KEY, "region_id": "r-left", "inline": True})
    if raw.get("found") is False:
        pytest.skip(f"渲染器不可用：{raw.get('reason')}")

    assert raw["image"]["mime"] == "image/png"
    assert base64.b64decode(raw["image"]["data"])[:8] == b"\x89PNG\r\n\x1a\n"

    # 走一遍真正的桥（与 SDK 注册的工具函数同一个函数）
    from traceview.api.mcp import server as mcp_server

    bridged = mcp_server._make_tool_fn({"name": "get_region_screenshot", "fn": fn,
                                        "description": "x", "title": "x",
                                        "inputSchema": routes_mcp._SCHEMA_REGION_SHOT})
    blocks = _convert_to_content(bridged(page_key=PAGE_KEY, region_id="r-left", inline=True))

    kinds = [type(b).__name__ for b in blocks]
    assert kinds == ["TextContent", "ImageContent"], kinds
    image = blocks[1]
    assert isinstance(image, ImageContent)
    assert image.mime_type == "image/png"
    assert base64.b64decode(image.data)[:8] == b"\x89PNG\r\n\x1a\n"

    # 文本块里**不该**再有 base64（重复计费且模型读不懂）
    text = blocks[0]
    assert isinstance(text, TextContent)
    payload = json.loads(text.text)
    assert "image" not in payload
    assert payload["image_bytes"] > 0
    assert payload["shot_version"]


def test_screenshot_without_inline_has_absolute_url_only(client, page):
    out = _call(
        "get_region_screenshot",
        {"page_key": PAGE_KEY, "region_id": "r-left", "archive_key": page},
    )
    if out.get("found") is False:
        pytest.skip(f"渲染器不可用：{out.get('reason')}")
    assert "image" not in out
    assert out["url"].startswith("http"), "MCP 侧给的必须是绝对地址"
    assert out["url"].endswith(f"archive_key={page}")
    # 绝对地址只是**配置值的投影**，同时给相对路径，让调用方能自己重建
    assert out["url_path"].startswith(f"/api/pages/{PAGE_KEY}/regions/r-left/shot")
    assert out["url"].endswith(out["url_path"])
    assert out["width"] == 200 and out["height"] == 800


# ---------------------------------------------------------------------------
# compare_snapshots：MCP 与 HTTP 必须给同一个答案
# ---------------------------------------------------------------------------


@pytest.fixture()
def two_archives(client, page):
    """同一页面的第二份快照（在第一份基础上把左栏挪了 20px）。"""
    second = "bbbb2222bbbb2222"
    layout.archive_dir(second).mkdir(parents=True, exist_ok=True)
    layout.archive_manifest(second).write_text(
        json.dumps(
            {
                "archive_key": second,
                "label": "b",
                "host": HOST,
                "path_pattern": PATTERN,
                "created_at": "2026-02-01T00:00:00Z",
                "viewport_w": 1000,
                "viewport_h": 800,
                "resource_count": 0,
                "missing_resource_count": 0,
            }
        ),
        encoding="utf-8",
    )
    client.put(
        f"/api/pages/{PAGE_KEY}/regions",
        json={
            "archive_key": second,
            "viewport": {"w": 1000, "h": 800},
            "regions": [
                {"id": "r-left", "name": "左侧导航栏", "kind": "left_rail", "sel": "#left",
                 "box": {"x": 0, "y": 20, "w": 200, "h": 780}},
            ],
        },
    )
    return page, second


def test_compare_snapshots_matches_http(client, two_archives):
    """★ MCP 与 HTTP 必须同一个答案。

    两处各写一份阈值/分类的话，MCP 说"动了"、页面上说"没动" —— 那种分歧
    最难查：两个界面各说各话，而调用方只能相信它先看到的那个。
    所以两边都调 ``services_diff.compare``，这里断言它们逐字段相等。
    """
    left, right = two_archives
    via_mcp = _call(
        "compare_snapshots",
        {"page_key": PAGE_KEY, "left": left, "right": right},
    )
    via_http = client.get(
        f"/api/pages/{PAGE_KEY}/diff", params={"left": left, "right": right}
    ).json()
    assert via_mcp == via_http


def test_compare_snapshots_reports_move(client, two_archives):
    left, right = two_archives
    out = _call(
        "compare_snapshots",
        {"page_key": PAGE_KEY, "left": left, "right": right},
    )
    block = out["blocks"][0]
    assert block["status"] in ("moved", "moved+resized")
    assert block["delta"]["dy"] == 20
    assert out["move_threshold"] == 8


def test_compare_snapshots_carries_limits(client, two_archives):
    left, right = two_archives
    out = _call(
        "compare_snapshots",
        {"page_key": PAGE_KEY, "left": left, "right": right},
    )
    # 做不了的事必须随响应走：MCP 调用方最容易跳过它
    assert out["limits"]
    assert any("元素" in line for line in out["limits"])


def test_compare_snapshots_requires_both_sides(client, page):
    with pytest.raises(Exception) as err:
        _call("compare_snapshots", {"page_key": PAGE_KEY, "left": page})
    assert "left/right" in str(err.value) or "必填" in str(err.value)


# ---------------------------------------------------------------------------
# verify_locators：MCP 与 HTTP 必须给同一个答案
# ---------------------------------------------------------------------------


def test_verify_locators_matches_http(client, two_archives):
    """★ MCP 与 HTTP 必须同一个答案。

    两处各写一份四态判定的话，MCP 说"这条定位失效了"、页面上的徽章却是
    ``✓`` —— 那种分歧最难查：两个界面各说各话，而调用方只能相信它先看到的
    那个。所以两边都调 ``services_locator_verify.verify``，这里断言逐字段相等。
    """
    left, right = two_archives
    via_mcp = _call(
        "verify_locators",
        {"page_key": PAGE_KEY, "base": left, "head": right},
    )
    via_http = client.get(
        f"/api/pages/{PAGE_KEY}/locator-verify", params={"base": left, "head": right}
    ).json()
    assert via_mcp == via_http


def test_verify_locators_carries_limits(client, two_archives):
    """做不了的事必须随响应走：MCP 调用方最容易把"只从旧屏取定位"
    读成"等于元素级全量 diff"。"""
    left, right = two_archives
    out = _call("verify_locators", {"page_key": PAGE_KEY, "base": left, "head": right})
    joined = " ".join(out["limits"])
    assert "只从旧屏取定位" in joined
    assert "不判断命中元素是不是当初那一个" in joined


def test_verify_locators_requires_both_and_distinct(client, page):
    """``base`` / ``head`` 都必填，且不能是同一份。

    ★ 同一份自己比自己，每条都会是 ``ok`` —— 那份结果看起来完全正常，
      调用方会以为"验证过了，没问题"。
    """
    with pytest.raises(Exception) as err:
        _call("verify_locators", {"page_key": PAGE_KEY, "base": page})
    assert "base/head" in str(err.value) or "必填" in str(err.value)

    with pytest.raises(Exception) as err2:
        _call("verify_locators", {"page_key": PAGE_KEY, "base": page, "head": page})
    assert "base/head" in str(err2.value)


def test_verify_locators_rejects_bad_source(client, two_archives):
    left, right = two_archives
    with pytest.raises(Exception) as err:
        _call(
            "verify_locators",
            {"page_key": PAGE_KEY, "base": left, "head": right, "source": "wat"},
        )
    assert "source" in str(err.value)
