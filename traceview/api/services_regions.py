"""归档区域的读写（``regions.json``）。

区域是**人工标注**的产物：一块 = 一个 DOM 元素的外接矩形 + 跨快照稳定的
``signature``。几何只有浏览器的布局引擎算得出来，所以这里**不生成**任何框 ——
只做三件事：校验、原子落盘、把计数写回 manifest。

为什么单独一个模块而不是并进 ``services_materialize``：物化是"从 trace 造归档"
（内容寻址、不可变），区域是"归档之后的编辑"（可反复覆盖）。混在一起会让
"归档 = 不可变产物"这句话失真。

★ 契约（前端依赖，改动要同步）：

```
GET  /api/archives/{key}/regions   永远 200；没标注过就返回空列表
PUT  /api/archives/{key}/regions   整体替换（不是合并）；revision 自增
```

"整体替换"是刻意的：前端持有一份完整的编辑态，保存即提交这份事实。
合并语义会让"删掉一块"变成"没传这块"，两者在协议上无法区分。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from traceview.api import services_materialize
from traceview.store import layout

REGIONS_VERSION = "regions/1"

#: 一块区域都是人点出来的，64 足够；再往上说明标注方式出了问题。
MAX_REGIONS = 64
#: 一块区域最多圈住多少个同级元素（再多说明该直接框它们的父容器）。
MAX_MEMBERS = 32
MAX_BOX = 20000

KINDS = frozenset({"left_rail", "right_rail", "top_bar", "bottom_bar", "block", "overlay"})
SOURCES = frozenset({"manual", "auto", "edited"})


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _int(value: Any, what: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad(f"{what} 必须是整数")
    if not minimum <= value <= maximum:
        raise _bad(f"{what} 超出范围 [{minimum}, {maximum}]：{value}")
    return value


def read_regions(archive_key: str) -> dict:
    """读区域。没标注过返回空骨架（**不是 404**）。

    前端打开任意归档都会问一次"有没有区域"，404 会让"没标注"和"归档坏了"
    看起来一样。
    """
    manifest = services_materialize.read_manifest(archive_key)
    path = layout.archive_regions(archive_key)
    if not path.is_file():
        return {
            "archive_key": archive_key,
            "regions_version": REGIONS_VERSION,
            "revision": 0,
            "saved_at": "",
            "source": "",
            "viewport": {
                "w": int(manifest.get("viewport_w") or 0),
                "h": int(manifest.get("viewport_h") or 0),
            },
            "regions": [],
        }

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # 坏文件当 404 而不是 500：一块区域的元数据损坏不该让整页打不开
        raise HTTPException(status_code=404, detail=f"归档 {archive_key} 的区域数据损坏：{exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"归档 {archive_key} 的区域数据格式非法")

    data["archive_key"] = archive_key
    data.setdefault("regions", [])
    data.setdefault("regions_version", REGIONS_VERSION)
    return data


def _clean_box(raw: Any, vw: int, vh: int, what: str) -> dict:
    if not isinstance(raw, dict):
        raise _bad(f"{what} 必须是对象")
    x = _int(raw.get("x"), f"{what}.x", minimum=0, maximum=MAX_BOX)
    y = _int(raw.get("y"), f"{what}.y", minimum=0, maximum=MAX_BOX)
    w = _int(raw.get("w"), f"{what}.w", minimum=1, maximum=MAX_BOX)
    h = _int(raw.get("h"), f"{what}.h", minimum=1, maximum=MAX_BOX)

    # ★ 裁剪而不是报错：元素可以比视口大（比如超出屏幕的表格），浏览器视觉上
    #   就是裁掉的。拒绝会让"看起来完全正常的一次标注"失败。
    #   裁剪后的结果原样返回，前端据此更新自己的框，不静默改用户的数。
    if x >= vw:
        x = max(0, vw - 1)
    if y >= vh:
        y = max(0, vh - 1)
    w = min(w, vw - x)
    h = min(h, vh - y)
    return {"x": x, "y": y, "w": max(1, w), "h": max(1, h)}


def _clean_members(raw: Any, index: int, vw: int, vh: int) -> list[dict] | None:
    """跨同级元素的成员清单。

    `None` / 空列表都表示"单元素区域"：**不写这个字段**。老归档没有 members，
    读出来也不该凭空多一个空数组（前端契约是"可选"）。
    """
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise _bad(f"regions[{index}].members 必须是数组")
    if len(raw) > MAX_MEMBERS:
        raise _bad(f"regions[{index}].members 过多（{len(raw)} > {MAX_MEMBERS}）")
    out: list[dict] = []
    for j, item in enumerate(raw):
        what = f"regions[{index}].members[{j}]"
        if not isinstance(item, dict):
            raise _bad(f"{what} 必须是对象")
        sel = str(item.get("sel") or "").strip()
        if not sel:
            raise _bad(f"{what}.sel 不能为空")
        if len(sel) > 500:
            raise _bad(f"{what}.sel 过长（≤500）")
        tag = str(item.get("tag") or "").strip()
        if len(tag) > 32:
            raise _bad(f"{what}.tag 过长（≤32）")
        out.append({"sel": sel, "tag": tag, "box": _clean_box(item.get("box"), vw, vh, f"{what}.box")})
    return out or None


def _clean_region(raw: Any, index: int, vw: int, vh: int) -> dict:
    if not isinstance(raw, dict):
        raise _bad(f"regions[{index}] 必须是对象")

    kind = raw.get("kind") or "block"
    if kind not in KINDS:
        raise _bad(f"regions[{index}].kind 非法：{kind}")

    name = str(raw.get("name") or "").strip()
    if len(name) > 80:
        raise _bad(f"regions[{index}].name 过长（≤80）")

    sel = str(raw.get("sel") or "").strip()
    if len(sel) > 500:
        raise _bad(f"regions[{index}].sel 过长（≤500）")

    region_id = str(raw.get("id") or f"r{index + 1}").strip()
    if not region_id or len(region_id) > 32:
        raise _bad(f"regions[{index}].id 非法")

    signature = str(raw.get("signature") or "").strip() or f"{sel or region_id}|{kind}"
    if len(signature) > 300:
        raise _bad(f"regions[{index}].signature 过长（≤300）")

    region = {
        "id": region_id,
        "name": name or sel or region_id,
        "kind": kind,
        "signature": signature,
        "sel": sel,
        "box": _clean_box(raw.get("box"), vw, vh, f"regions[{index}].box"),
    }
    members = _clean_members(raw.get("members"), index, vw, vh)
    if members is not None:
        region["members"] = members
    return region


def save_regions(archive_key: str, payload: dict) -> dict:
    """整体替换区域并落盘。

    先校验**全部**再写：任何一块非法都整体拒绝，不留"写了一半"的归档。
    """
    manifest = services_materialize.read_manifest(archive_key)

    viewport = payload.get("viewport") or {}
    if not isinstance(viewport, dict):
        raise _bad("viewport 必须是对象")
    vw = _int(viewport.get("w"), "viewport.w", minimum=100, maximum=MAX_BOX)
    vh = _int(viewport.get("h"), "viewport.h", minimum=100, maximum=MAX_BOX)

    raw_regions = payload.get("regions")
    if not isinstance(raw_regions, list):
        raise _bad("regions 必须是数组")
    if len(raw_regions) > MAX_REGIONS:
        raise _bad(f"区域过多（{len(raw_regions)} > {MAX_REGIONS}）")

    regions = [_clean_region(raw, i, vw, vh) for i, raw in enumerate(raw_regions)]

    seen: set[str] = set()
    for region in regions:
        if region["id"] in seen:
            raise _bad(f"区域 id 重复：{region['id']}")
        seen.add(region["id"])

    source = payload.get("source") or "manual"
    if source not in SOURCES:
        raise _bad(f"source 非法：{source}")

    previous = read_regions(archive_key)
    revision = int(previous.get("revision") or 0) + 1
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    data = {
        "archive_key": archive_key,
        "regions_version": REGIONS_VERSION,
        "revision": revision,
        "saved_at": now,
        "source": source,
        "viewport": {"w": vw, "h": vh},
        "regions": regions,
    }

    _write_json(layout.archive_regions(archive_key), data)

    # manifest 里的计数是树的徽章数据源（树只读 manifest，不去逐个读 regions.json）
    _patch_manifest(
        archive_key,
        manifest,
        {
            "region_count": len(regions),
            "region_revision": revision,
            "regions_saved_at": now,
        },
    )
    return data


def _write_json(path, data: dict) -> None:
    """原子写：临时文件 + os.replace。

    写到一半崩溃留下半截 JSON 的话，归档就"打不开"了 —— 一次性写满再换名，
    读侧永远看到完整文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _patch_manifest(archive_key: str, manifest: dict, extra: dict) -> None:
    merged = dict(manifest)
    merged.update(extra)
    _write_json(layout.archive_manifest(archive_key), merged)


__all__ = ["REGIONS_VERSION", "read_regions", "save_regions"]
