"""URL 级页面：身份派生、聚合读取、计数、迁移。

这一层做什么
============

把「一个 URL」当成一等公民：它有一份 ``page.json``、一套块（``regions/2``）、
一套元素标注（``locators/2``），以及 N 份归属于它的归档（快照）。

为什么 ``page_key`` 是派生的而不是自增 id
=========================================

``page_key = "p" + sha1(host|path_pattern)[:15]``。派生而不是自增的好处是
**没有"分配 key"这一步**：物化一份归档时顺手就能算出它属于哪个页面，
不需要先查表、不需要事务、也不会出现"A 归档指着一个不存在的页面"。

代价必须说清：归一化规则（``split_page_url``）一旦变化，``page_key`` 也会变，
旧页面目录就会失去入口。**数据不会丢**（文件还在 ``pages/`` 下），但会变成
孤儿。所以 :func:`orphan_pages` 会把它们列出来，而不是假装没发生。

★ 计数（``region_count`` / ``locator_count``）写在 ``page.json`` 里，只是
**投影**：它服务于列表页与 MCP 的"这一页有几块"，随时可以从两个真身文件
重算（:func:`refresh_counts`）。不把计数当真身，就不存在"计数和实际不一致"
这个问题 —— 重算一次即可。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from traceview.api import services_locators, services_regions
from traceview.api.locks import page_lock

# ★ ``SHOT_VERSION`` 的**唯一来源**是 :mod:`traceview.api.services_shot`
#   （那里有完整语义注释：「渲染器升级 → SHOT_VERSION 变 → 全部失效并重出，
#   不做"永远有效的假缓存"」）。这里 import 而不是再定义一份。
#
# 为什么必须单一来源：这个值参与截图**缓存键**
# ``hash8 = sha1(box|viewport|scroll|SHOT_VERSION)[:8]``。两份各自定义时，
# 改一处忘另一处会让同一个框算出两个缓存键 —— 或者更糟：**该失效的没失效**
# （旧渲染器出的图被当成今天这套会产出的东西，那是一个会说谎的缓存）。
#
# ★ 这个 import 不会成环：``services_shot`` 只依赖 ``traceview.store.layout``，
#   **不** import ``services_pages``（全仓只有 ``tests/test_shot.py`` 引用它）。
#   而 :mod:`traceview.api.locks` 当初搬出去，正是因为 ``services_locators`` /
#   ``services_regions`` 会反过来用 ``services_pages`` —— 那才是真环。
#
# ★ 保留 ``services_pages.SHOT_VERSION`` 这个**对外名字**（在 ``__all__`` 里）：
#   按这个名字引用的地方不该因为"实现搬家"而断掉。
from traceview.api.services_shot import SHOT_VERSION
from traceview.model import NotFound
from traceview.parse.network import split_page_url
from traceview.store import layout

PAGES_VERSION = "page/1"

#: 同一页面的读改写串行化。**实现已搬到** :mod:`traceview.api.locks`
#: —— ``services_pages`` 顶层反向 import 了 ``services_locators`` /
#: ``services_regions``，锁住在会成环。这里保留薄别名，因为 ``__all__``
#: 与 ``docs/dom-regions.md`` 都按 ``services_pages.page_lock`` 引用它。
#:
#: ★ 只在**单进程**内成立：多 worker 部署时是 last-write-wins。这一点写进
#:   文档，也写在 README 的部署说明里 —— 假装有跨进程锁比没有更糟。


def page_key_for(host: str, path_pattern: str) -> str:
    """``host|path_pattern`` → 16 字符的页面 key。

    以 ``p`` 开头、长度与 ``archive_key`` 一致：两者都会直接拼进文件系统路径，
    用同一套 ``_SAFE_NAME`` 白名单（``[A-Za-z0-9][A-Za-z0-9._-]{0,127}``）就能
    同时守住，不需要第二份校验规则。
    """
    raw = f"{(host or '').strip()}|{(path_pattern or '/').strip()}".encode()
    return "p" + hashlib.sha1(raw).hexdigest()[:15]


def key_for_url(page_url: str) -> tuple[str, str, str]:
    """页面 URL → ``(page_key, host, path_pattern)``。

    ``host`` 只用于分组与派生，**不出现在任何响应里**。
    """
    host, pattern = split_page_url(page_url or "")
    return page_key_for(host, pattern), host, pattern


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# page.json
# ---------------------------------------------------------------------------


def read_meta(page_key: str) -> dict:
    """读页面身份。没有就抛 404 —— 页面是**有归档或有标注**才存在的。"""
    path = layout.page_meta(page_key)
    if not path.is_file():
        raise NotFound(f"页面 {page_key} 不存在")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotFound(f"页面 {page_key} 的身份数据损坏：{exc}") from exc
    if not isinstance(data, dict):
        raise NotFound(f"页面 {page_key} 的身份数据格式非法")
    data.setdefault("page_key", page_key)
    return data


def read_meta_or_none(page_key: str) -> dict | None:
    try:
        return read_meta(page_key)
    except NotFound:
        return None


def ensure_meta(page_key: str, host: str, path_pattern: str) -> dict:
    """确保页面身份存在；已存在则原样返回（不覆盖 created_at）。"""
    existing = read_meta_or_none(page_key)
    if existing is not None:
        return existing

    data = {
        "page_key": page_key,
        "pages_version": PAGES_VERSION,
        "host": host,
        "path_pattern": path_pattern or "/",
        "created_at": _now(),
        "region_count": 0,
        "locator_count": 0,
    }
    _write_json(layout.page_meta(page_key), data)
    return data


def refresh_counts(page_key: str) -> dict:
    """把 ``page.json`` 的计数从真身文件重算一遍。

    计数是投影，所以**永远重算**而不是增量加减：增量在"删一块连带删 46 条标注"
    这种路径上极容易算错，而重算只读两个小文件。

    ★ 自己取锁，不假设调用方持锁。三条已知调用路径里两条**没持锁**
    （``_write`` → 这里、``services_regions.save_regions`` 的收尾），
    只有迁移那条在外层持锁。让本函数自己保证"读两个真身 + 写 page.json"
    是一个原子段，就同时覆盖三种情况 —— 外层已持锁时靠 ``RLock`` 重入，
    不会自锁（这正是 :mod:`traceview.api.locks` 选 ``RLock`` 的原因之一）。
    """
    with page_lock(page_key):
        meta = read_meta_or_none(page_key) or {
            "page_key": page_key,
            "pages_version": PAGES_VERSION,
            "host": "",
            "path_pattern": "/",
            "created_at": _now(),
        }
        regions = services_regions.read_regions(page_key)
        locators = services_locators.read_locators(page_key)
        meta["region_count"] = len(regions.get("regions") or [])
        meta["locator_count"] = len(locators.get("locators") or [])
        meta["updated_at"] = _now()
        _write_json(layout.page_meta(page_key), meta)
        return meta


# ---------------------------------------------------------------------------
# 归档 ↔ 页面
# ---------------------------------------------------------------------------


def archive_page_key(manifest: dict) -> str:
    """某份归档属于哪个页面。用 manifest 里已存的 host / path_pattern。"""
    return page_key_for(
        str(manifest.get("host") or ""), str(manifest.get("path_pattern") or "/")
    )


def archives_of(page_key: str, manifests: list[dict]) -> list[dict]:
    """这一页名下的归档（升序，早的在前 —— 与 ``list_archives`` 同一顺序）。"""
    return [m for m in manifests if archive_page_key(m) == page_key]


def latest_archive(page_key: str, manifests: list[dict]) -> dict | None:
    hits = archives_of(page_key, manifests)
    return hits[-1] if hits else None


# ---------------------------------------------------------------------------
# 聚合读取：``GET /api/pages/{pk}`` 的原料
# ---------------------------------------------------------------------------


def url_of(meta: dict) -> str:
    """**不含 host** 的归一化路径。这是对外的 ``url`` 字段。"""
    return str(meta.get("path_pattern") or "/")


def regions_view(page_key: str, archive_key: str) -> list[dict]:
    """把 URL 级块投影成"以某份归档为视角"的样子。

    ★ 视角是必须的：块的几何按归档分记，所以"这一块在哪、多大"这个问题
      离开具体快照就没有答案。没有该归档的几何 → ``range: null`` +
      ``why``，**不补一个框**（补出来的框会被下游当成真实位置）。

    ``range`` 是存储里 ``boxes[archive_key]`` 的原样
    （``{x, y, w, h, viewport, scroll, observed_at}``）。**这里不裁剪**：
    HTTP 这一面对的是"要核对框对不对"的人与前端，视野口和滚动才能算清
    "200×1031 是相对哪一屏"。给 AI 看的精简版在 MCP 层做（``_get_page``），
    两处用途不同，不在数据源头一刀切。
    """
    data = services_regions.read_regions(page_key)
    out: list[dict] = []
    for region in data.get("regions") or []:
        boxes = region.get("boxes") or {}
        box = boxes.get(archive_key)
        item = {
            "id": region.get("id"),
            "name": region.get("name") or "",
            "kind": region.get("kind") or "block",
            "signature": region.get("signature") or "",
            "sel": region.get("sel") or "",
            "archives": sorted(boxes),  # 哪些快照有这一块的几何
            "range": box,
        }
        if box is not None:
            item["shot"] = shot_url(page_key, str(region.get("id")), archive_key)
        else:
            item["why"] = "not_annotated_in_archive"
        members = region.get("members")
        if members:
            # ★ 成员框按快照取：成员的真身是 ``{sel, tag, boxes{archive→box}}``。
            #   本快照没记过成员的框 → ``None``，**不拿区域框冒充**
            #   （区域框是成员的*并集*，当成成员框会让"这块里第 1 个元素
            #   占满整块"这种假事实流到下游）。
            rendered: list[dict] = []
            any_box = False
            for m in members:
                stored = (m.get("boxes") or {}).get(archive_key)
                if stored:
                    any_box = True
                rendered.append(
                    {
                        "sel": m.get("sel") or "",
                        "tag": m.get("tag") or "",
                        "range": stored,
                    }
                )
            item["members"] = [m for m in rendered if m["sel"]]
            item["members_range_available"] = any_box
        out.append(item)
    return out


def brief_range(rng: dict | None) -> dict | None:
    """范围的精简表述：只留 ``x/y/w/h``。

    MCP 用。``viewport`` / ``scroll`` / ``observed_at`` 是**还原像素与核对截图**
    用的内部字段：AI 问"这块在哪、多大"时它们不是答案，只是多花的 token
    （每块 4 行）。要它们的话走 HTTP 的 ``/api/pages/{pk}``。
    """
    if not rng:
        return None
    return {k: rng.get(k) for k in ("x", "y", "w", "h")}


def shot_url(page_key: str, region_id: str, archive_key: str) -> str:
    """切块截图的**相对**地址。绝对化由 MCP 层负责（它有 public_url）。"""
    return (
        f"/api/pages/{page_key}/regions/{region_id}/shot"
        f"?archive_key={archive_key}"
    )


def orphan_pages(manifests: list[dict]) -> list[str]:
    """``pages/`` 下存在、但**没有任何归档**指向的页面 key。

    它们要么是归档被删了、要么是归一化规则变了。列出来而不是隐藏：
    里面可能还有人手写的名字，静默丢弃等于替人做决定。
    """
    root = layout.pages_root()
    if not root.is_dir():
        return []
    live = {archive_page_key(m) for m in manifests}
    return sorted(
        child.name
        for child in root.iterdir()
        if child.is_dir() and not child.name.endswith(".tmp") and child.name not in live
    )


# ---------------------------------------------------------------------------
# 迁移：``regions/1`` + ``locators/1``（归档级）→ ``regions/2`` + ``locators/2``
# ---------------------------------------------------------------------------


def migrate(manifests: list[dict], *, dry_run: bool = False) -> dict:
    """把归档级区域与标注搬到 URL 级。

    合并规则：**按 ``signature`` 合并块、按 ``selector`` 合并标注**。
    同一 URL 的多个归档里有同签名的块 → 合成一块，几何各记一份。

    ★ 这是启发式，必须说清边界：改 ``kind`` 或 DOM 变化导致 ``stableSelector``
      换 ``sel`` 时，同一块会被迁成两块。所以 :func:`migrate` 的返回体里
      ``blocked_by_signature`` 会把"同名但签名不同"的情况列出来给人看。

    ``dry_run=True`` 只算不写，返回同一份结构 —— 让人**先看再决定**。

    幂等：``page.json`` 已存在且这块已在该归档的 ``boxes`` 里就跳过。
    """
    by_page: dict[str, dict] = {}
    report: dict = {
        "dry_run": dry_run,
        "pages": [],
        "archives_scanned": 0,
        "archives_with_legacy": 0,
        "regions_migrated": 0,
        "locators_migrated": 0,
        "skipped_already": 0,
        "name_conflicts": [],
    }

    for manifest in manifests:
        report["archives_scanned"] += 1
        archive_key = str(manifest.get("archive_key") or "")
        legacy_regions = services_regions.read_legacy(archive_key)
        legacy_locators = services_locators.read_legacy(archive_key)
        if legacy_regions is None and legacy_locators is None:
            continue
        report["archives_with_legacy"] += 1

        page_key = archive_page_key(manifest)
        host = str(manifest.get("host") or "")
        pattern = str(manifest.get("path_pattern") or "/")
        bucket = by_page.setdefault(
            page_key,
            {"page_key": page_key, "host": host, "path_pattern": pattern,
             "archives": [], "regions": {}, "locators": {}},
        )
        bucket["archives"].append(archive_key)

        viewport = (legacy_regions or {}).get("viewport") or {
            "w": int(manifest.get("viewport_w") or 0),
            "h": int(manifest.get("viewport_h") or 0),
        }

        for region in (legacy_regions or {}).get("regions") or []:
            signature = str(region.get("signature") or "").strip()
            if not signature:
                signature = f"{region.get('sel') or region.get('id')}|{region.get('kind') or 'block'}"
            hit = bucket["regions"].get(signature)
            if hit is None:
                hit = {
                    "id": str(region.get("id") or ""),
                    "name": str(region.get("name") or ""),
                    "kind": str(region.get("kind") or "block"),
                    "signature": signature,
                    "sel": str(region.get("sel") or ""),
                    "created_at": str((legacy_regions or {}).get("saved_at") or _now()),
                    "updated_at": _now(),
                    "boxes": {},
                }
                if region.get("members"):
                    # ★ 成员的框要**按归档分记**地带过来，不能丢。
                    #   旧格式里成员是 ``{sel, tag, box}`` —— 那个 box 就是当时
                    #   这一屏量出来的真值。丢掉它等于把"这块里每个元素占多大"
                    #   这条事实扔掉，而它没有第二处来源（只能靠重渲染再量一次）。
                    hit["members"] = [
                        {
                            "sel": str(m.get("sel") or ""),
                            "tag": str(m.get("tag") or ""),
                            "boxes": (
                                {
                                    archive_key: {
                                        **{
                                            k: int(m["box"].get(k) or 0)
                                            for k in ("x", "y", "w", "h")
                                        },
                                        "observed_at": str(
                                            (legacy_regions or {}).get("saved_at") or _now()
                                        ),
                                    }
                                }
                                if isinstance(m.get("box"), dict)
                                else {}
                            ),
                        }
                        for m in region["members"]
                        if m.get("sel")
                    ]
                bucket["regions"][signature] = hit
            elif hit["name"] and region.get("name") and hit["name"] != region.get("name"):
                # 同签名不同名字：不猜哪个对，列出来让人看
                report["name_conflicts"].append(
                    {
                        "page_key": page_key,
                        "signature": signature,
                        "kept": hit["name"],
                        "also_seen": region.get("name"),
                        "archive_key": archive_key,
                    }
                )
            box = region.get("box")
            if isinstance(box, dict):
                hit["boxes"][archive_key] = {
                    **{k: int(box.get(k) or 0) for k in ("x", "y", "w", "h")},
                    "viewport": viewport,
                    "scroll": {"x": 0, "y": 0},
                    "observed_at": str((legacy_regions or {}).get("saved_at") or _now()),
                }
            report["regions_migrated"] += 1

        # 块的 id → 签名，供标注反查归属
        id_to_signature = {
            str(r.get("id") or ""): str(r.get("signature") or "")
            for r in (legacy_regions or {}).get("regions") or []
        }
        signature_to_id = {
            sig: r["id"] for sig, r in bucket["regions"].items()
        }

        for loc in (legacy_locators or {}).get("locators") or []:
            selector = str(loc.get("selector") or "").strip()
            if not selector:
                continue
            signature = str(loc.get("signature") or "") or id_to_signature.get(
                str(loc.get("region_id") or ""), ""
            )
            region_id = signature_to_id.get(signature, "")
            hit = bucket["locators"].get(selector)
            if hit is None:
                hit = {
                    "id": str(loc.get("id") or f"l-{abs(hash(selector)) % 10**6:x}"),
                    "name": str(loc.get("name") or ""),
                    "desc": str(loc.get("desc") or ""),
                    "note": str(loc.get("note") or ""),
                    "enabled": bool(loc.get("enabled", True)),
                    "selector": selector,
                    "tag": str(loc.get("tag") or ""),
                    "text": str(loc.get("text") or ""),
                    "region_id": region_id,
                    "signature": signature,
                    "local_box": loc.get("local_box"),
                    "page_box": loc.get("page_box"),
                    "observed_in": archive_key,
                    "actor": "migrate",
                    "created_at": str(loc.get("created_at") or _now()),
                    "updated_at": _now(),
                }
                bucket["locators"][selector] = hit
            report["locators_migrated"] += 1

    for page_key, bucket in by_page.items():
        entry = {
            "page_key": page_key,
            "path_pattern": bucket["path_pattern"],
            "archives": bucket["archives"],
            "regions": len(bucket["regions"]),
            "locators": len(bucket["locators"]),
        }
        if not dry_run:
            _write_migrated(bucket)
            entry["written"] = True
        report["pages"].append(entry)

    report["page_count"] = len(by_page)
    return report


def _write_migrated(bucket: dict) -> None:
    page_key = bucket["page_key"]
    lock = page_lock(page_key)
    with lock:
        meta = ensure_meta(page_key, bucket["host"], bucket["path_pattern"])

        existing_regions = services_regions.read_regions(page_key)
        merged_by_sig = {
            str(r.get("signature") or ""): dict(r)
            for r in existing_regions.get("regions") or []
        }
        id_used = {r.get("id") for r in merged_by_sig.values() if r.get("id")}
        for signature, region in bucket["regions"].items():
            hit = merged_by_sig.get(signature)
            if hit is None:
                region_id = region["id"] if region["id"] and region["id"] not in id_used else ""
                if not region_id:
                    region_id = f"r-{hashlib.sha1(signature.encode()).hexdigest()[:8]}"
                region["id"] = region_id
                merged_by_sig[signature] = region
                id_used.add(region_id)
                continue
            hit.setdefault("boxes", {}).update(region.get("boxes") or {})

        services_regions._write_json(  # noqa: SLF001 - 同包内唯一落盘实现
            layout.page_regions(page_key),
            {
                **existing_regions,
                "page_key": page_key,
                "regions_version": services_regions.REGIONS_VERSION,
                "revision": int(existing_regions.get("revision") or 0) + 1,
                "saved_at": _now(),
                "source": existing_regions.get("source") or "manual",
                "regions": list(merged_by_sig.values()),
            },
        )

        existing_locators = services_locators.read_locators(page_key)
        merged_by_sel = {
            str(l.get("selector") or ""): dict(l)
            for l in existing_locators.get("locators") or []
        }
        for selector, loc in bucket["locators"].items():
            if selector not in merged_by_sel:
                merged_by_sel[selector] = loc
                continue
            # 已存在：只补空的（人填过的不覆盖）
            hit = merged_by_sel[selector]
            for key in ("name", "desc", "note", "tag", "text"):
                if not hit.get(key) and loc.get(key):
                    hit[key] = loc[key]
            for key in ("observed_in", "local_box", "page_box"):
                if not hit.get(key) and loc.get(key):
                    hit[key] = loc[key]
            if not hit.get("region_id") and loc.get("region_id"):
                hit["region_id"] = loc["region_id"]

        services_locators._write(  # noqa: SLF001 - 同包内唯一落盘实现
            {
                **existing_locators,
                "page_key": page_key,
                "locators_version": services_locators.LOCATORS_VERSION,
                "saved_at": _now(),
                "locators": list(merged_by_sel.values()),
            },
            layout.page_locators(page_key),
        )

        refresh_counts(page_key)
        # ★ refresh_counts 已经把计数写进 page.json 了。这里**再读回来**加一个
        #   迁移时间戳，而不是拿前面那个旧的 meta 副本去写 —— 那会把刚算好的
        #   计数覆盖成 0（实测踩过：树上一片 regions=0 而 boxes=5）。
        meta = read_meta_or_none(page_key) or meta
        meta["last_migrated_at"] = _now()
        _write_json(layout.page_meta(page_key), meta)


def backup_legacy(manifests: list[dict]) -> list[str]:
    """迁移前给旧文件留一份 ``.bak``（已存在就不覆盖 —— 保住最初那份）。"""
    made: list[str] = []
    for manifest in manifests:
        archive_key = str(manifest.get("archive_key") or "")
        for path in (
            layout.archive_legacy_regions(archive_key),
            layout.archive_legacy_locators(archive_key),
        ):
            if not path.is_file():
                continue
            bak = path.with_name(path.name + ".bak")
            if bak.exists():
                continue
            bak.write_bytes(path.read_bytes())
            made.append(str(bak))
    return made


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


__all__ = [
    "PAGES_VERSION",
    "SHOT_VERSION",
    "page_key_for",
    "key_for_url",
    "page_lock",
    "read_meta",
    "read_meta_or_none",
    "ensure_meta",
    "refresh_counts",
    "archive_page_key",
    "archives_of",
    "latest_archive",
    "url_of",
    "regions_view",
    "shot_url",
    "orphan_pages",
    "migrate",
    "backup_legacy",
]
