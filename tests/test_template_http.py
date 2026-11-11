"""端到端：PATCH 带 template / template:null 的**真实 HTTP 行为**。

为什么单独一个（而不是复用 test_template_locator 里的 service 层测试）：
service 层直调 `update_locator(payload)` 时，`"template" in payload` 是我们
自己构造字典决定的；而**真实的歧视点**在 Pydantic —— `template: null` 与
"字段缺省"能不能被分开，取决于 `model_fields_set`。那条路只有走 HTTP 才验得到。
"""
from __future__ import annotations

import json

import pytest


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


PAGE = "p" + "b" * 15


def _seed() -> None:
    from traceview.api import services_locators
    from traceview.store import layout

    services_locators._write(  # noqa: SLF001
        {
            "page_key": PAGE,
            "locators_version": "locators/2",
            "saved_at": "2026-01-01T00:00:00Z",
            "locators": [
                {
                    "id": "l1-abcdef",
                    "name": "旧",
                    "desc": "",
                    "note": "",
                    "enabled": True,
                    "selector": "div > a",
                    "tag": "a",
                    "text": "V11",
                    "region_id": "r",
                    "signature": "",
                    "local_box": None,
                    "page_box": None,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
            ],
        },
        layout.page_locators(PAGE),
    )


TPL = {
    "expression": '//a[normalize-space()="{{name}}"]',
    "base": "//a",
    "syntax": "xpath",
    "variable": {"name": "name", "desc": "文件名", "pattern": r"^V\d+$"},
}


def test_patch_stores_template_over_http(client):
    _seed()
    r = client.patch(f"/api/pages/{PAGE}/elements/l1-abcdef", json={"template": TPL})
    assert r.status_code == 200, r.text
    body = r.json()
    loc = next(l for l in body["locators"] if l["id"] == "l1-abcdef")
    # ★ 变量的**全部**字段都要落盘。嵌套模型会继承外层的 exclude_unset，
    #   把带默认值的字段一起丢掉 —— 落盘就成了缺字段的半截对象。
    assert loc["template"]["variable"] == {
        "name": "name", "desc": "文件名", "pattern": r"^V\d+$"
    }
    assert loc["template"]["base"] == "//a"
    assert loc["name"] == "旧", "没传的字段不许被覆盖"


def test_patch_null_clears_template_over_http(client):
    _seed()
    client.patch(f"/api/pages/{PAGE}/elements/l1-abcdef", json={"template": TPL})
    r = client.patch(f"/api/pages/{PAGE}/elements/l1-abcdef", json={"template": None})
    assert r.status_code == 200, r.text
    loc = next(l for l in r.json()["locators"] if l["id"] == "l1-abcdef")
    assert "template" not in loc, "★ template:null 必须真的清掉（靠 model_fields_set 区分）"


def test_patch_absent_template_keeps_it(client):
    """字段缺省 = 不动。这是「改个名字不误删模板」的关键路径。"""
    _seed()
    client.patch(f"/api/pages/{PAGE}/elements/l1-abcdef", json={"template": TPL})
    r = client.patch(f"/api/pages/{PAGE}/elements/l1-abcdef", json={"name": "新名字"})
    loc = next(l for l in r.json()["locators"] if l["id"] == "l1-abcdef")
    assert loc["name"] == "新名字"
    assert loc["template"]["variable"]["desc"] == "文件名", "缺省 template 不能清掉已有模板"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: t.update(expression='//a[x="{{name}}"][y="{{name}}"]'),
        lambda t: t.update(base='//a[x="{{name}}"]'),
        lambda t: t.update(syntax="nope"),
        lambda t: t["variable"].update(desc=""),
        # ★ 已删除的字段必须被拒（extra=forbid）。删字段之后若放开 forbid，
        #   "人填的属性名和表达式里比较的属性不是同一个"就会静默落盘。
        lambda t: t["variable"].update(kind="text"),
    ],
)
def test_patch_rejects_bad_template_over_http(client, mutate):
    _seed()
    tpl = json.loads(json.dumps(TPL))
    mutate(tpl)
    r = client.patch(f"/api/pages/{PAGE}/elements/l1-abcdef", json={"template": tpl})
    assert r.status_code in (400, 422), f"应当拒绝，实际 {r.status_code}"
