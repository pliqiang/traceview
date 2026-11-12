"""URL 级区域的读写（``pages/{page_key}/regions.json``，``regions/2``）。

为什么区域从归档搬到 URL
========================

区域是**页面结构**的东西：「左侧导航栏」「列表」这两个概念属于那个 URL，
不属于某一次快照。旧版存在 ``archives/{archive_key}/regions.json``，直接后果是
同一 URL 的两次快照各自有一套互不相干的块 —— 点进去看到的是两批编号、
两套名字，且无法回答"这块在上一版什么样"。

所以块**只存一份**（URL 级），几何**按归档分记**：

```
{"regions": [{"id": "r-mw...", "signature": "#page-left|left_rail",
              "boxes": {"4c9b...": {"x":0,"y":0,"w":200,"h":1031,
                                    "viewport": {...}, "scroll": {...}}}}]}
```

为什么几何必须按归档分记而不是只存一份
--------------------------------------

块的位置随内容变（多一行、换一屏）。只存一份就等于"上次保存的那个框
就是所有快照的框"，那是一个**会说谎的框**。分记之后，"这块在这份快照里
没标注过"是一个能被表达的状态（没有那个 key），而不是被一个错框盖住。

★ 几何只有浏览器的布局引擎算得出来，所以这里**不生成**任何框 —— 只做
三件事：校验、原子落盘、把计数写回 page.json。

契约（前端/MCP 依赖，改动要同步）
=================================

```
GET  /api/pages/{pk}/regions   永远 200；没标注过返回空列表
PUT  /api/pages/{pk}/regions   整体替换**块集合**，几何按归档增量更新
```

★ "整体替换"覆盖的是**块集合**，不是几何。原样替换几何会让"在前端里改个名字"
顺手抹掉其它快照的框 —— 而编辑者只看得见自己那一屏，他**没有能力**为别的
快照作证。所以：传了 ``box`` 就更新该归档那一份，没传就保持原样。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from traceview.api.locks import page_lock
from traceview.store import layout

REGIONS_VERSION = "regions/2"

#: 旧版（归档级）契约的版本号。只在**兼容端点**上回写，让只知道 /1 的
#: 客户端不至于按 /1 的规则去读 /2 的数据。
LEGACY_VERSION = "regions/1"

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


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def empty_regions(page_key: str) -> dict:
    return {
        "page_key": page_key,
        "regions_version": REGIONS_VERSION,
        "revision": 0,
        "saved_at": "",
        "source": "",
        "regions": [],
    }


def read_regions(page_key: str) -> dict:
    """读 URL 级区域。没标注过返回空骨架（**不是 404**）。"""
    path = layout.page_regions(page_key)
    if not path.is_file():
        return empty_regions(page_key)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # 坏文件当 404 而不是 500：一块区域的元数据损坏不该让整页打不开
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的区域数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"页面 {page_key} 的区域数据格式非法")

    data["page_key"] = page_key
    data.setdefault("regions", [])
    data.setdefault("regions_version", REGIONS_VERSION)
    return data


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def clean_box(raw: Any, vw: int, vh: int, what: str) -> dict:
    """校验一个框，并按视口裁剪。

    ★ 裁剪而不是报错：元素可以比视口大（比如超出屏幕的表格），浏览器视觉上
      就是裁掉的。拒绝会让"看起来完全正常的一次标注"失败。
      裁剪后的结果原样返回，前端据此更新自己的框，不静默改用户的数。
    """
    if not isinstance(raw, dict):
        raise _bad(f"{what} 必须是对象")
    x = _int(raw.get("x"), f"{what}.x", minimum=0, maximum=MAX_BOX)
    y = _int(raw.get("y"), f"{what}.y", minimum=0, maximum=MAX_BOX)
    w = _int(raw.get("w"), f"{what}.w", minimum=1, maximum=MAX_BOX)
    h = _int(raw.get("h"), f"{what}.h", minimum=1, maximum=MAX_BOX)

    if x >= vw:
        x = max(0, vw - 1)
    if y >= vh:
        y = max(0, vh - 1)
    w = min(w, vw - x)
    h = min(h, vh - y)
    return {"x": x, "y": y, "w": max(1, w), "h": max(1, h)}


def _clean_viewport(raw: Any, what: str) -> dict:
    if not isinstance(raw, dict):
        raise _bad(f"{what} 必须是对象")
    return {
        "w": _int(raw.get("w"), f"{what}.w", minimum=100, maximum=MAX_BOX),
        "h": _int(raw.get("h"), f"{what}.h", minimum=100, maximum=MAX_BOX),
    }


def _clean_scroll(raw: Any, what: str) -> dict:
    """滚动位置。缺省 ``{0,0}`` —— 绝大多数快照就是没滚过。"""
    if raw is None:
        return {"x": 0, "y": 0}
    if not isinstance(raw, dict):
        raise _bad(f"{what} 必须是对象")
    return {
        "x": _int(raw.get("x"), f"{what}.x", minimum=0, maximum=MAX_BOX),
        "y": _int(raw.get("y"), f"{what}.y", minimum=0, maximum=MAX_BOX),
    }


def _clean_members(raw: Any, index: int, viewport: dict, archive_key: str) -> list[dict] | None:
    """跨同级元素的成员清单。

    ★ 成员框**可选**，但传了就必须裁剪校验并**按归档分记**（``boxes``）：
      成员框同样是布局算出来的，每个快照不同。存成一份"某次标注时的成员框"
      会被后来者当成当前事实读 —— 那正是区域框早就改成按归档分记的同一个理由。

      不传框是允许的（前端只在拖框标注时拿得到，编辑老块时没有），
      此时成员只有 ``{sel, tag}``，读侧标 ``members_box_available: false``。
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
        member: dict = {"sel": sel, "tag": tag}
        if item.get("box") is not None:
            member["boxes"] = {
                archive_key: clean_box(
                    item["box"], viewport["w"], viewport["h"], f"{what}.box"
                )
            }
        out.append(member)
    return out or None


def _clean_region(
    raw: Any, index: int, archive_key: str, viewport: dict, scroll: dict, existing: dict | None
) -> dict:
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

    # id：优先用传上来的；新块允许不给，由调用方补齐
    region_id = str(raw.get("id") or "").strip()
    if len(region_id) > 32:
        raise _bad(f"regions[{index}].id 非法")

    signature = str(raw.get("signature") or "").strip() or f"{sel or region_id}|{kind}"
    if len(signature) > 300:
        raise _bad(f"regions[{index}].signature 过长（≤300）")

    now = _now()
    # ★ 几何：先继承该块**其它归档**已记录的框（编辑者不为别的快照作证），
    #   再按本次传上来的 box 覆盖本归档那一份。
    boxes: dict[str, dict] = dict((existing or {}).get("boxes") or {})

    box_raw = raw.get("box")
    if box_raw is not None:
        boxes[archive_key] = {
            **clean_box(box_raw, viewport["w"], viewport["h"], f"regions[{index}].box"),
            "viewport": viewport,
            "scroll": scroll,
            "observed_at": now,
        }

    region = {
        "id": region_id,
        "name": name or sel or region_id,
        "kind": kind,
        "signature": signature,
        "sel": sel,
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
        "boxes": boxes,
    }
    members = _clean_members(raw.get("members"), index, viewport, archive_key)
    if members is not None:
        # 已有成员的框要保住：本次没传框的成员不该丢掉别的归档/别的次记下的几何
        prev_members = {
            str(m.get("sel") or ""): m for m in (existing or {}).get("members") or []
        }
        for member in members:
            if "boxes" in member:
                continue
            held = (prev_members.get(member["sel"]) or {}).get("boxes")
            if held:
                member["boxes"] = dict(held)
        region["members"] = members
    return region


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------


def save_regions(page_key: str, payload: dict) -> dict:
    """保存这一页的块集合。

    先校验**全部**再写：任何一块非法都整体拒绝，不留"写了一半"的页面。
    返回体显式带 ``removed_regions`` / ``removed_elements``：删除是整体替换的
    副作用，不把它说出来，调用方会以为"只是改了个名字"。

    ★ 锁包住整个函数：它是"读 previous → 算 removed → 整份覆盖"，
      而且收尾会经 ``orphan_regions`` 再改一次 ``locators.json``。
      两段必须在同一个临界区里，否则会有人在这中间读到"块已删、标注还指向它"。
      ``orphan_regions`` 自己也要取同一把锁 —— 靠 ``RLock`` 同线程重入才能过
      （模块 :mod:`traceview.api.locks` 的文件头解释了为什么不用普通 ``Lock``）。
    """
    with page_lock(page_key):
        return _save_regions_locked(page_key, payload)


def _save_regions_locked(page_key: str, payload: dict) -> dict:
    from traceview.api import services_locators, services_pages

    archive_key = str(payload.get("archive_key") or "").strip()
    if not archive_key:
        raise _bad("archive_key 必填：几何必须落在某一份快照上")

    viewport = _clean_viewport(payload.get("viewport"), "viewport")
    scroll = _clean_scroll(payload.get("scroll"), "scroll")

    raw_regions = payload.get("regions")
    if not isinstance(raw_regions, list):
        raise _bad("regions 必须是数组")
    if len(raw_regions) > MAX_REGIONS:
        raise _bad(f"区域过多（{len(raw_regions)} > {MAX_REGIONS}）")

    previous = read_regions(page_key)
    by_id = {r["id"]: r for r in previous.get("regions", []) if r.get("id")}

    regions: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(raw_regions):
        if not isinstance(raw, dict):
            raise _bad(f"regions[{i}] 必须是对象")
        if not str(raw.get("id") or "").strip():
            # 新块允许不带 id（前端只关心"这是新的一块"），这里补一个稳定可读的
            raw = {**raw, "id": f"r-{int(datetime.now().timestamp() * 1000):x}{i}"}
        prev = by_id.get(str(raw.get("id") or ""))
        region = _clean_region(raw, i, archive_key, viewport, scroll, prev)
        if region["id"] in seen:
            raise _bad(f"区域 id 重复：{region['id']}")
        seen.add(region["id"])
        regions.append(region)

    source = payload.get("source") or "manual"
    if source not in SOURCES:
        raise _bad(f"source 非法：{source}")

    removed = sorted(set(by_id) - seen)
    now = _now()
    data = {
        "page_key": page_key,
        "regions_version": REGIONS_VERSION,
        "revision": int(previous.get("revision") or 0) + 1,
        "saved_at": now,
        "source": source,
        "regions": regions,
    }

    _write_json(layout.page_regions(page_key), data)

    # 块被删掉 → 它下面的标注**标成失去容器**（不删除：那是人的判断）。
    # 条数必须回报，否则"只是改了个块"会悄悄改变几十条标注的归属。
    orphaned = services_locators.orphan_regions(page_key, removed) if removed else 0

    # manifest 上那份计数镜像**继续维护**：左栏树的徽章只读 manifest，
    # 不去逐个读 JSON。语义要说清：它记的是"这一份快照里**有几何**的块数"
    # （= 页面级块数中在本快照有 box 的那些），不是页面总块数。
    _patch_archive_manifest(archive_key, page_key, data)

    services_pages.refresh_counts(page_key)
    return {
        **data,
        "removed_regions": removed,
        "orphaned_elements": orphaned,
    }


def _patch_archive_manifest(archive_key: str, page_key: str, data: dict) -> None:
    """把这份快照的块数写回它自己的 manifest。

    坏 manifest / 目录不存在都**静默跳过**：这是展示用的镜像，不是事实，
    写不进去不该让一次正常的保存失败。
    """
    from traceview.api import services_materialize

    manifest = services_materialize._read_manifest(archive_key)  # noqa: SLF001
    if manifest is None:
        return
    box_count = sum(
        1 for region in data.get("regions") or [] if archive_key in (region.get("boxes") or {})
    )
    manifest["region_count"] = box_count
    manifest["region_revision"] = int(data.get("revision") or 0)
    manifest["regions_saved_at"] = data.get("saved_at") or ""
    manifest["page_key"] = page_key
    _write_json(layout.archive_manifest(archive_key), manifest)


def upsert_boxes(page_key: str, archive_key: str, items: list[dict]) -> int:
    """把一批 ``(signature|sel, box)`` 几何写进对应块（迁移用）。

    按 ``signature`` 优先、``sel`` 兜底匹配。返回更新了几块。
    """
    with page_lock(page_key):
        return _upsert_boxes_locked(page_key, archive_key, items)


def _upsert_boxes_locked(page_key: str, archive_key: str, items: list[dict]) -> int:
    data = read_regions(page_key)
    regions = data.get("regions") or []
    if not regions:
        return 0

    index: dict[str, dict] = {}
    for region in regions:
        if region.get("signature"):
            index.setdefault(str(region["signature"]), region)
        if region.get("sel"):
            index.setdefault(f"sel:{region['sel']}", region)

    updated = 0
    now = _now()
    for item in items:
        hit = index.get(str(item.get("signature") or "")) or index.get(
            f"sel:{item.get('sel') or ''}"
        )
        if hit is None:
            continue
        hit.setdefault("boxes", {})[archive_key] = {
            **item["box"],
            "viewport": item["viewport"],
            "scroll": item.get("scroll") or {"x": 0, "y": 0},
            "observed_at": now,
        }
        updated += 1

    if updated:
        data["saved_at"] = now
        _write_json(layout.page_regions(page_key), data)
    return updated


def prune_archive(archive_key: str) -> int:
    """归档被删 → 清掉所有页面记录里该归档的几何。返回清了几份。

    ★ 锁**在循环内、逐 page_key 取**，不能在外层取一把。
      这个函数遍历 ``pages_root()`` 的**所有**子目录，一次要动几十个页面；
      外层取"一把锁"实际上锁不到任何页面（没有哪个 page_key 叫"全部"），
      而看起来像是加了锁 —— 这是最容易被"看起来对了"骗过去的一处。
      逐页取锁也顺带让"删归档"不必等所有页，别的页面仍可正常读写。
    """
    root = layout.pages_root()
    if not root.is_dir():
        return 0

    pruned = 0
    for child in root.iterdir():
        if not child.is_dir() or child.name.endswith(".tmp"):
            continue
        path = layout.page_regions(child.name)
        if not path.is_file():
            continue
        with page_lock(child.name):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            touched = False
            for region in data.get("regions") or []:
                boxes = region.get("boxes") or {}
                if archive_key in boxes:
                    del boxes[archive_key]
                    touched = True
                    pruned += 1
            if touched:
                data["saved_at"] = _now()
                _write_json(path, data)
    return pruned


# ---------------------------------------------------------------------------
# 旧格式（``regions/1``，归档级）：只读，等迁移
# ---------------------------------------------------------------------------


def read_legacy(archive_key: str) -> dict | None:
    """读旧版归档级区域。没有就返回 ``None``（不是空骨架 —— 调用方要区分）。"""
    path = layout.archive_legacy_regions(archive_key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path, data: dict) -> None:
    """原子写：临时文件 + os.replace。

    写到一半崩溃留下半截 JSON 的话，页面就"打不开"了 —— 一次性写满再换名，
    读侧永远看到完整文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


__all__ = [
    "REGIONS_VERSION",
    "LEGACY_VERSION",
    "empty_regions",
    "read_regions",
    "save_regions",
    "clean_box",
    "upsert_boxes",
    "prune_archive",
    "read_legacy",
]
