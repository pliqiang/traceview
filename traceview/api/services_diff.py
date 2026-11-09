"""跨快照对比：同一页面在两份快照之间，**块**变了什么。

为什么对这个页面，块级 diff 是"能诚实算的那一档"
===============================================

块的 `name` / `kind` 是页面级**一份**（`pages/{pk}/regions.json` 里只有一份），
所以两份快照之间它们**不可能不同**；唯一会变的是几何 —— 而几何恰好是
`boxes[archive_key]` 按快照分记的。于是"这块变了什么"这个问题有一个精确答案：
位移、缩放。

★ 为什么没有元素级 diff（记账，不是偷懒）
=======================================

原本设计的是三层（结构 / 文本 / 几何）。实测两条硬障碍：

1. **标注的 selector 与冻结视图的 `sel` 是两套写法。**
   标注存的是 `section:nth-of-type(1) > div:nth-of-type(1) > a:nth-of-type(1)`
   （前端 `stableSelector`），冻结视图存的是 `#first-loading` 这类短写法
   （解析器产出）。实测真实页面 75 条标注在 199 个视图元素里**命中 0 条**。
2. **冻结视图不含元素几何。** 元素键只有
   `attrs/depth/frame/i/nth/parent_i/path/sel/tag/text`，没有任何坐标。
   所以"相对位置 + IoU ≥ 0.5"那条兜底匹配也用不了（文档 §7.2 第 3 条）。

要真做，得先存一份"元素几何冻结"（采集时量好写进归档），那是另一个量级的
改动。**现在不做，并且在响应里明说**（``limits``）—— 一个"看起来做了其实
在猜"的 diff 比没有 diff 更糟。

★ 配对只按 `signature`（严格配对）
==================================

`signature` 是块的跨快照身份。配不上的就是"这块只在一侧有几何"（``one_side``），
**不靠位置重叠去猜**。猜出来的配对即使标了"可能是"，也会被读成结论。
代价写在文档 §13（改 kind 或 DOM 变化导致 `sel` 变了，同一块会被当成两块）。
"""
from __future__ import annotations

from fastapi import HTTPException

from traceview.api import services_materialize, services_pages, services_regions

DIFF_VERSION = "diff/1"

#: 位移阈值（px）。小于它算"没动"：像素级抖动不是变化，报告它只会制造噪音。
MOVE_THRESHOLD = 8

#: 尺寸变化阈值（px）。与位移分开：撑高一行和挪个位置是两回事。
SIZE_THRESHOLD = 4


def _box(boxes: dict, archive_key: str) -> dict | None:
    """某块在某份快照里的几何（只取四个几何字段）。

    ``viewport`` / ``scroll`` / ``observed_at`` 不参与比较：它们是"怎么量出来的"，
    不是"框在哪"。把 observed_at 算进 diff 会让每次重新保存都显示"变了"。
    """
    raw = (boxes or {}).get(archive_key)
    if not isinstance(raw, dict):
        return None
    return {k: int(raw.get(k) or 0) for k in ("x", "y", "w", "h")}


def _delta(left: dict | None, right: dict | None) -> dict | None:
    """``right - left``。任一侧缺失就返回 None（不是 0 —— 0 会读成"没变"）。"""
    if left is None or right is None:
        return None
    return {
        "dx": right["x"] - left["x"],
        "dy": right["y"] - left["y"],
        "dw": right["w"] - left["w"],
        "dh": right["h"] - left["h"],
    }


def _classify(left: dict | None, right: dict | None, delta: dict | None) -> str:
    """一块的状态。取值都在下面这张表里，**没有"可能"这种状态**。"""
    if left is None and right is None:
        # 块存在但两份快照都没有几何（页面级块，从没在任何一屏标过框）
        return "no_geometry"
    if left is None:
        return "one_side"  # 只在这一屏标过 —— 不是"新增块"，块一直都在
    if right is None:
        return "one_side"
    assert delta is not None
    moved = abs(delta["dx"]) >= MOVE_THRESHOLD or abs(delta["dy"]) >= MOVE_THRESHOLD
    resized = abs(delta["dw"]) >= SIZE_THRESHOLD or abs(delta["dh"]) >= SIZE_THRESHOLD
    if moved and resized:
        return "moved+resized"
    if moved:
        return "moved"
    if resized:
        return "resized"
    return "same"


def _manifest_brief(archive_key: str) -> dict:
    m = services_materialize.read_manifest(archive_key)
    return {
        "archive_key": archive_key,
        "label": m.get("label") or "",
        "created_at": m.get("created_at") or "",
        "viewport": {"w": m.get("viewport_w"), "h": m.get("viewport_h")},
        "source_phase": m.get("source_phase") or "",
        "source_seq": m.get("source_seq"),
    }


def compare(page_key: str, left: str, right: str) -> dict:
    """同一页面的两份快照，块级对比。

    ``left`` 是基准（"之前"），``right`` 是后来（"现在"）。方向影响每个 ``delta``
    的符号，所以调用方必须明确谁是基准 —— 不给默认值。
    """
    page_exists = services_pages.read_meta_or_none(page_key)
    if page_exists is None:
        raise HTTPException(status_code=404, detail=f"页面 {page_key} 不存在")

    if left == right:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "same_archive",
                "detail": "left 与 right 是同一份快照，没有可比的东西",
            },
        )

    owned = {
        str(m.get("archive_key"))
        for m in services_pages.archives_of(
            page_key, services_materialize.list_archives()
        )
    }
    for side, key in (("left", left), ("right", right)):
        if key not in owned:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "archive_not_in_page",
                    "side": side,
                    "detail": f"归档 {key} 不属于页面 {page_key}",
                },
            )

    data = services_regions.read_regions(page_key)
    blocks: list[dict] = []
    counts = {"same": 0, "moved": 0, "resized": 0, "moved+resized": 0,
              "one_side": 0, "no_geometry": 0}

    for region in data.get("regions") or []:
        boxes = region.get("boxes") or {}
        lb = _box(boxes, left)
        rb = _box(boxes, right)
        delta = _delta(lb, rb)
        status = _classify(lb, rb, delta)
        counts[status] = counts.get(status, 0) + 1

        item = {
            "id": region.get("id") or "",
            "signature": region.get("signature") or "",
            "name": region.get("name") or "",
            "kind": region.get("kind") or "block",
            "status": status,
            "left": lb,
            "right": rb,
            "delta": delta,
        }
        # 只有两侧都有几何时才能给截图地址：给一个 404 的地址比不给更糟
        if lb is not None:
            item["left_shot"] = services_pages.shot_url(page_key, item["id"], left)
        if rb is not None:
            item["right_shot"] = services_pages.shot_url(page_key, item["id"], right)
        blocks.append(item)

    # 变了的东西放前面：这份响应的用途就是"先看哪里不一样"
    order = {"removed": 0, "added": 0, "moved+resized": 1, "moved": 2,
             "resized": 3, "one_side": 4, "no_geometry": 5, "same": 6}
    blocks.sort(key=lambda b: (order.get(str(b["status"]), 9), b["name"]))

    changed = sum(
        counts[k] for k in ("moved", "resized", "moved+resized") if k in counts
    )

    return {
        "page_key": page_key,
        "diff_version": DIFF_VERSION,
        "left": _manifest_brief(left),
        "right": _manifest_brief(right),
        "move_threshold": MOVE_THRESHOLD,
        "size_threshold": SIZE_THRESHOLD,
        "summary": {
            "blocks_total": len(blocks),
            "changed": changed,
            **counts,
        },
        "blocks": blocks,
        # ★ 不能回答的问题，逐条写出来。响应里没有这个字段，调用方就会自己去
        #   猜"为什么元素数没变"，而它猜出来的答案一定是错的。
        "limits": [
            "只有块级：name/kind 是页面级一份，两份快照之间不可能不同，"
            "所以这里只比几何（位移 / 缩放）。",
            "没有元素级 diff（增删 / 文本）：标注的 selector 与冻结视图的 sel 是"
            "两套写法（真实页面 75 条标注命中 0 条），且冻结视图不含元素几何 ——"
            "按相对位置配对也无从算起。要先存一份元素几何冻结才能做。",
            "不做像素 diff：iframe 不能被 canvas 抓取，html2canvas 对 grid/flex/"
            "web font 支持不全，出来的图会撒谎。",
            "配对只按 signature，不按位置猜：配不上就是 one_side，"
            "而不是「新增/删除」——块本身一直都在，只是这一屏没标框。",
        ],
        "next": (
            "用 left_shot / right_shot 并排看图；"
            "要看这一块在这一屏的完整信息走 get_region_screenshot 或页面详情"
        ),
    }


__all__ = ["DIFF_VERSION", "MOVE_THRESHOLD", "SIZE_THRESHOLD", "compare"]
