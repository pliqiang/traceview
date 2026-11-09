"""归档的「定位」：从区域里采集到的元素标识。

定位是什么
==========
一条定位 = **一个元素怎么被找到** + **它属于哪块区域** + **人的命名/描述**。
它是后续"跨快照对比同一块"的最小可比单位（区域是容器，定位是容器里的东西）。

为什么不落元素清单、只落定位
============================
区域里的元素（几百个）随内容变，落盘就是几百 KB 且立刻过期；而**人挑出来的
那几条**定位是判断依据，必须稳定。所以：

```
regions.json   区域（框 + 锚点 + 签名）       -- 人画的
locators.json  定位（selector + 归属 + 描述）  -- 人挑的/收集的
```

几何全部实时算（只有浏览器算得出来），这里**只存字符串**。

采集语义
========
``POST /regions/{rid}/collect`` 采集一块区域里的元素。前端把元素（selector /
tag / text / box）算好后提交，后端负责**去重 + 排序 + 落盘**：

- 去重键 = `selector`（同一元素在同一块里只留一条）
- 同一 selector 已存在于别的区域 → 更新它的 `region_id`（元素会换块）
- 人的命名/描述/是否启用**不被采集覆盖**（采集只补 selector 事实）

★ 契约
```
GET    /api/archives/{key}/locators              永远 200；没采集过返回空
POST   /api/archives/{key}/regions/{rid}/collect 追加/更新一批（不删除未见项）
PATCH  /api/archives/{key}/locators/{lid}        改 name/desc/note/enabled
DELETE /api/archives/{key}/locators/{lid}
```
没有"整体替换"的保存端点：定位是逐条编辑的，误删一条不该由"这次没传"推出来。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from traceview.api import services_materialize, services_regions
from traceview.store import layout

LOCATORS_VERSION = "locators/1"

#: 一块区域里人能挑出来的定位，64 条已经很多了。
MAX_LOCATORS = 512
MAX_PER_COLLECT = 128


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _int(value: Any, what: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad(f"{what} 必须是整数")
    if not minimum <= value <= maximum:
        raise _bad(f"{what} 超出范围 [{minimum}, {maximum}]：{value}")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_locators(archive_key: str) -> dict:
    """读定位。没采集过返回空骨架（**不是 404**）。"""
    services_materialize.read_manifest(archive_key)
    path = layout.archive_locators(archive_key)
    if not path.is_file():
        return {
            "archive_key": archive_key,
            "locators_version": LOCATORS_VERSION,
            "saved_at": "",
            "locators": [],
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=404, detail=f"归档 {archive_key} 的定位数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"归档 {archive_key} 的定位数据格式非法")
    data["archive_key"] = archive_key
    data.setdefault("locators", [])
    data.setdefault("locators_version", LOCATORS_VERSION)
    return data


def _clean_local_box(raw: Any, what: str) -> dict | None:
    """区域局部坐标（相对区域左上角）。缺失就存 null —— 而不是 0,0，
    "不知道位置"和"在左上角"是两件事。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _bad(f"{what} 必须是对象")
    return {
        "x": _int(raw.get("x"), f"{what}.x", minimum=-20_000, maximum=20_000),
        "y": _int(raw.get("y"), f"{what}.y", minimum=-20_000, maximum=20_000),
        "w": _int(raw.get("w"), f"{what}.w", minimum=0, maximum=20_000),
        "h": _int(raw.get("h"), f"{what}.h", minimum=0, maximum=20_000),
    }


def _clean_item(raw: Any, index: int) -> dict:
    what = f"items[{index}]"
    if not isinstance(raw, dict):
        raise _bad(f"{what} 必须是对象")
    sel = str(raw.get("selector") or "").strip()
    if not sel:
        raise _bad(f"{what}.selector 不能为空")
    if len(sel) > 500:
        raise _bad(f"{what}.selector 过长（≤500）")
    tag = str(raw.get("tag") or "").strip()
    if len(tag) > 32:
        raise _bad(f"{what}.tag 过长（≤32）")
    text = str(raw.get("text") or "").strip()
    if len(text) > 200:
        text = text[:200]
    return {
        "selector": sel,
        "tag": tag,
        "text": text,
        "local_box": _clean_local_box(raw.get("local_box"), f"{what}.local_box"),
    }


def collect(archive_key: str, region_id: str, payload: dict) -> dict:
    """把一批元素采集进某块区域。

    ★ 采集**只补事实**（selector/tag/text/局部坐标），不动人填的 name/desc/note；
    也不删除本次没传的旧定位 —— 那会让"这次只挑了 2 个"变成"删掉其余 30 个"。
    """
    regions = services_regions.read_regions(archive_key)
    region = next((r for r in regions.get("regions", []) if r.get("id") == region_id), None)
    if region is None:
        raise HTTPException(status_code=404, detail=f"区域 {region_id} 不存在")

    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise _bad("items 必须是数组")
    if not raw_items:
        raise _bad("items 不能为空")
    if len(raw_items) > MAX_PER_COLLECT:
        raise _bad(f"一次最多采集 {MAX_PER_COLLECT} 个元素（收到 {len(raw_items)}）")

    items = [_clean_item(raw, i) for i, raw in enumerate(raw_items)]

    current = read_locators(archive_key)
    by_sel: dict[str, dict] = {l["selector"]: l for l in current.get("locators", [])}
    before = len(by_sel)
    added = 0
    region_box = region.get("box") or {"x": 0, "y": 0, "w": 0, "h": 0}

    for item in items:
        hit = by_sel.get(item["selector"])
        if hit is None:
            if len(by_sel) >= MAX_LOCATORS:
                raise _bad(f"定位过多（{MAX_LOCATORS}），先删掉一些再采集")
            by_sel[item["selector"]] = {
                "id": f"l{len(by_sel) + 1}-{_short(item['selector'])}",
                "name": "",  # 留空 = 还没命名，列表里显示 selector 摘要
                "desc": "",
                "note": "",
                "enabled": True,
                "selector": item["selector"],
                "tag": item["tag"],
                "text": item["text"],
                "region_id": region_id,
                "signature": region.get("signature", ""),
                "local_box": item["local_box"],
                "page_box": _to_page_box(item["local_box"], region_box),
                "created_at": _now(),
                "updated_at": _now(),
            }
            added += 1
            continue

        # 已存在：元素可能换了区域（同一元素被另一块也圈住）
        hit["region_id"] = region_id
        hit["signature"] = region.get("signature", "")
        hit["tag"] = item["tag"] or hit.get("tag", "")
        hit["text"] = item["text"] or hit.get("text", "")
        hit["local_box"] = item["local_box"] or hit.get("local_box")
        hit["page_box"] = _to_page_box(hit["local_box"], region_box)
        hit["updated_at"] = _now()

    data = {
        "archive_key": archive_key,
        "locators_version": LOCATORS_VERSION,
        "saved_at": _now(),
        "locators": list(by_sel.values()),
    }
    _write(data, layout.archive_locators(archive_key))
    return {"added": added, "updated": len(items) - added, "total": len(by_sel), "before": before, **data}


def _to_page_box(local: dict | None, region_box: dict) -> dict | None:
    """局部坐标 → 页面坐标。对比时要按页面看，定位时要按区域看，两套都存。

    存两份而不是读时算：读时算需要区域框，而区域框会被人改大小 ——
    改完再算历史定位的位置就是错的。存下当时的页面坐标，改框不会篡改既有事实。
    """
    if not local:
        return None
    return {
        "x": local["x"] + int(region_box.get("x") or 0),
        "y": local["y"] + int(region_box.get("y") or 0),
        "w": local["w"],
        "h": local["h"],
    }


def _short(selector: str) -> str:
    import hashlib

    return hashlib.sha1(selector.encode("utf-8")).hexdigest()[:6]


def update_locator(archive_key: str, locator_id: str, payload: dict) -> dict:
    """改一条定位的人填字段（name / desc / note / enabled）。"""
    data = read_locators(archive_key)
    hit = next((l for l in data["locators"] if l.get("id") == locator_id), None)
    if hit is None:
        raise HTTPException(status_code=404, detail=f"定位 {locator_id} 不存在")

    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if len(name) > 80:
            raise _bad("name 过长（≤80）")
        hit["name"] = name
    if "desc" in payload:
        desc = str(payload.get("desc") or "").strip()
        if len(desc) > 500:
            raise _bad("desc 过长（≤500）")
        hit["desc"] = desc
    if "note" in payload:
        note = str(payload.get("note") or "").strip()
        if len(note) > 500:
            raise _bad("note 过长（≤500）")
        hit["note"] = note
    if "enabled" in payload:
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise _bad("enabled 必须是布尔值")
        hit["enabled"] = enabled
    hit["updated_at"] = _now()

    data["saved_at"] = _now()
    _write(data, layout.archive_locators(archive_key))
    return data


def delete_locator(archive_key: str, locator_id: str) -> dict:
    data = read_locators(archive_key)
    left = [l for l in data["locators"] if l.get("id") != locator_id]
    if len(left) == len(data["locators"]):
        raise HTTPException(status_code=404, detail=f"定位 {locator_id} 不存在")
    data["locators"] = left
    data["saved_at"] = _now()
    _write(data, layout.archive_locators(archive_key))
    return data


def _write(data: dict, path) -> None:
    """原子写：临时文件 + os.replace（同 services_regions）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


__all__ = ["LOCATORS_VERSION", "read_locators", "collect", "update_locator", "delete_locator"]
