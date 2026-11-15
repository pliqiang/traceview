"""AI 定位候选的**非正式层**（``pages/{page_key}/ai_suggestions.json``）。

为什么单独一个文件
==================

``locators.json`` 是**正式保存**的定位：人点保存才写，是"这个元素怎么找"的
权威答案。AI 跑完模型就落盘的是**待审候选**，用户还没认可 —— 两者混在一起
就会出现"未审的 AI 结果被当成已保存数据"这种分不清的状态。上一版正是因为
AI 候选和正式数据共用一个文件而被整层推翻，所以这里从第一行代码起就把
``locators.json`` 当成**不存在**：本模块不 import 它、不读它、更不写它。

分区
====

``by_archive[archive_key]`` 是按**归档**分区：跨快照复用 AI 候选实测只有
63.6% 的匹配率（``docs/ai-locator-v3-plan.md`` §5.4），不够格，所以每个归档
各存各的，互不借用。

一个归档内部还可能按 ``region_id`` 再细分，此时分区键写成
``"<archive_key>:<region_id>"``（:data:`PARTITION_SEP`）。因此"某归档的所有
分区"= 键**等于** ``archive_key`` 的那些，**加上**以 ``archive_key + ":"``
开头的那些；:func:`merged_partition` 按这个口径聚合。

写盘
====

与 ``services_locators._write`` / 既有 ``services_proposals._write`` 同构：
临时文件 → ``os.replace``，整段读改写持 :func:`traceview.api.locks.page_lock`。

- **``revision`` 从当前文件读出后 +1**，不从调用方传入。否则两个调用方各自
  拿着同一份旧 revision 写回来，后写的会静默盖掉先写的更新；
- **损坏文件绝不静默覆盖**：写之前先走 :func:`read_suggestions` 的校验口径，
  坏 JSON / 非 dict 一律 404。曾经的写法把坏 JSON 当"新文件"从 0 起算，
  于是用户的旧数据被永久覆盖、revision 从头开始，而读侧对同一文件仍是
  404「数据损坏」—— 读写两侧口径相反。

单进程边界
==========

锁是 ``threading.RLock``，只在单进程内成立；多 worker 部署仍是
last-write-wins（与 :mod:`traceview.api.locks` 模块头同一个结论）。跨进程的
正确解是换存储，不是在这里加文件锁。
"""
from __future__ import annotations

import copy
import json
import os
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from traceview.api.locks import page_lock
from traceview.store import layout

#: 落盘契约版本。与 ``locators/2`` / ``regions/2`` 一样，改形状先改它。
SUGGESTIONS_VERSION = "ai-suggestions/1"

#: 同一归档内按 ``region_id`` 细分时的分区键分隔符：``archive_key:region_id``。
PARTITION_SEP = ":"


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def empty_suggestions(page_key: str) -> dict:
    """没分析过的页面 → 空骨架，**不是 404**（与 ``read_locators`` 同一口径）。"""
    return {
        "page_key": page_key,
        "suggestions_version": SUGGESTIONS_VERSION,
        "revision": 0,
        "saved_at": "",
        "by_archive": {},
    }


# ---------------------------------------------------------------------------
# 读 / 写
# ---------------------------------------------------------------------------


def read_suggestions(page_key: str) -> dict:
    """读该页全部 AI 候选。文件不存在 → 空骨架；损坏 → 404 且说清是哪一页。

    ★ ``UnicodeDecodeError`` 必须显式列出：``read_text(encoding="utf-8")``
      遇非法字节抛的是它（MRO：ValueError → Exception），既不是 OSError 也不是
      JSONDecodeError。漏掉它就变成 500，而承诺给调用方的是 404「数据损坏」。
      它是 ``ValueError`` 的子类，写 ``except ValueError`` 也能捕获，但那样
      读代码的人会以为这里只处理 JSON 语法错 —— 显式列出才说明白"非法字节
      也算损坏"。
    """
    path = layout.page_suggestions(page_key)
    if not path.is_file():
        return empty_suggestions(page_key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        # json.JSONDecodeError 是 ValueError 的子类，一并覆盖
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的 AI 候选数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"页面 {page_key} 的 AI 候选数据格式非法")
    data["page_key"] = page_key
    data.setdefault("suggestions_version", SUGGESTIONS_VERSION)
    data.setdefault("revision", 0)
    data.setdefault("saved_at", "")
    by_archive = data.setdefault("by_archive", {})
    if not isinstance(by_archive, dict):
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的 AI 候选分区非法（by_archive 不是对象）"
        )
    return data


def _revision_of(page_key: str, existing: dict) -> int:
    """当前文件的 revision。**非整数即视为损坏**，不从 0 重来。

    ★ 这里刻意不 ``int(raw)`` 兜底：``revision`` 被写坏成字符串时若静默当成 0，
      下一次写就会把 revision 重置成 1，并发检测（要靠它发现"我读的是旧值"）
      从此失效，而且没有任何痕迹。
    """
    raw = existing.get("revision", 0)
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的 AI 候选数据损坏：revision 不是整数"
        )
    return max(raw, 0)


def _write(page_key: str, data: dict) -> dict:
    """原子写：临时文件 + ``os.replace``。**调用方必须已持锁**。

    ``revision`` 从当前文件读出后 +1（见模块头）。文件存在但损坏时
    :func:`read_suggestions` 抛 404，这里顺着抛出 —— 绝不在坏文件上覆盖。

    tmp 中途写失败会先删掉 tmp 再抛：目标文件要么是旧内容要么是新内容，
    不会留一个半截文件让下一次 ``os.replace`` 捡走。
    """
    path = layout.page_suggestions(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    current_rev = 0
    if path.is_file():
        current_rev = _revision_of(page_key, read_suggestions(page_key))
    data["page_key"] = page_key
    data["suggestions_version"] = SUGGESTIONS_VERSION
    data["saved_at"] = _now()
    data["revision"] = current_rev + 1
    text = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    return data


# ---------------------------------------------------------------------------
# 分区
# ---------------------------------------------------------------------------


def _partition_keys(by_archive: dict, archive_key: str) -> list[str]:
    """该归档在 ``by_archive`` 里占用的所有键（已排序，结果确定）。

    含 ``archive_key`` 本身，以及 ``archive_key:region_id`` 这类细分键。
    """
    prefix = archive_key + PARTITION_SEP
    return sorted(k for k in by_archive if k == archive_key or k.startswith(prefix))


def write_partition(page_key: str, archive_key: str, part: dict) -> dict:
    """写入/覆盖**一个归档分区**，其他分区原样保留。返回完整文档。

    持 :func:`page_lock` 包住"读整份 → 改一个键 → 整份覆盖"，所以两个线程
    写不同归档（或同一归档）都不会丢更新：后者是**覆盖**（last-write-wins
    在分区粒度上），前者两条都在。
    """
    if not isinstance(archive_key, str) or not archive_key:
        raise _bad("archive_key 必须是非空字符串")
    if not isinstance(part, dict):
        raise _bad("分区必须是对象")
    items = part.get("items")
    if items is not None and not isinstance(items, list):
        raise _bad("分区 items 必须是数组")
    with page_lock(page_key):
        data = read_suggestions(page_key)
        by_archive = data["by_archive"]
        by_archive[archive_key] = part
        return _write(page_key, data)


def read_partition(page_key: str, archive_key: str) -> dict | None:
    """该归档**主分区**的内容；没分析过 → ``None``。

    只返回键**恰好**等于 ``archive_key`` 的那个分区（即
    :func:`write_partition` 写的那个），不含 ``:region_id`` 细分；要跨细分
    聚合用 :func:`merged_partition`。
    """
    part = read_suggestions(page_key)["by_archive"].get(archive_key)
    return part if isinstance(part, dict) else None


def merged_partition(page_key: str, archive_key: str) -> dict | None:
    """跨该归档的**所有**分区聚合（存储按 ``archive_key:region_id`` 细分）。

    口径：

    - ``items`` / ``unverified_items``：**两个数组一起按 ``key`` 去重**，
      后者覆盖前者，位置保留第一次出现处（详见下面「跨桶去重」的说明）；
    - ``rejected``：按 ``key`` 去重，后者覆盖；
    - ``gave_up`` / ``unverified`` / ``missing`` / ``warnings``：合并去重；
    - ``turns`` / ``usage`` / ``requested`` / ``written``：跨分区**求和**
      （成本与条数都是可加的）；
    - ``trace``：跨分区拼接（``turn`` 字段由写入方自己带）；
    - 其余标量（``model`` / ``stop_reason`` / ``analyzed_at`` 等）取主分区，
      没有主分区就取排序后的第一个。

    该归档没有任何分区 → ``None``。读也持锁：聚合要看到一致的一份快照，
    而不是"读到一半另一个线程覆盖了主分区"。

    ★ 为什么 ``unverified_items`` 必须一起聚合（M6 复核 BLOCKER）
    ==========================================================
    上一版只重置并聚合了 ``items``，``unverified_items`` 直接继承了
    ``deepcopy(base)`` 的内容 —— 而 ``base`` 只是**一个**分区。后果是
    ``GET /api/ai/suggestions?archive_key=`` 在这块不是该归档里第一个被分析
    过的 region 时，**永远看不到 ``multi``**：``multi`` 按设计就住在
    ``unverified_items`` 里（见 ``services_ai_suggest._unverified_entry``），
    它已落盘、带真实 ``hits``，是 M6 语义 #1 要靠它显示「命中 N 个」的
    唯一数据来源。丢在这里，前端那条专门写的 ``multi`` 分支就成了死代码。

    ★ 跨桶去重：``items`` 与 ``unverified_items`` **共用一套 key → 最终归属**
    ==========================================================================
    两处细节都不是可选的：

    1. **key 空间会重叠。** 单次响应内等式保证一个 key 只进一个桶，但**跨分区**
       同一元素可以被两个 region 各分析一次：r-a 里它是 ``multi``（进
       ``unverified_items``）、r-b 里它是 ``hit``（进 ``items``）。若两个桶
       各去各的，聚合结果里同一个 key 会**同时出现在两个数组**，前端就为同一个
       元素渲染两行（一行黄、一行绿）—— 那是比"丢掉 multi"更难自查的错。
    2. **要让"后者胜出"跨桶生效。** 用户重新分析后结论从 ``multi`` 变成
       ``hit``，必须整体搬到 ``items`` 里，而不是在两个数组各留一份。

    所以这里维护的是 ``key → (桶, 条目)`` 的一张表 + 首次出现顺序，
    最后再按桶切开。不变量：**聚合结果里每个 key 恰好出现一次**。
    """
    with page_lock(page_key):
        by_archive = read_suggestions(page_key)["by_archive"]
        keys = _partition_keys(by_archive, archive_key)
        if not keys:
            return None
        base_key = archive_key if archive_key in by_archive else keys[0]
        base = by_archive[base_key]
        merged: dict[str, Any] = copy.deepcopy(base) if isinstance(base, dict) else {}

        # 先按主分区（再看其余分区）排出遍历顺序：base 优先，保证它作为
        # 「标量来源」与「位置基准」的地位和上一版一致。
        ordered = [base_key] + [k for k in keys if k != base_key]

        # ---- 结果条目：跨桶共享 key 空间 ----------------------------------
        order: list[str] = []
        final: dict[str, tuple[str, dict]] = {}
        for part_key in ordered:
            part = by_archive.get(part_key)
            if not isinstance(part, dict):
                continue
            for bucket in ("items", "unverified_items"):
                for row in part.get(bucket) or []:
                    if not isinstance(row, dict):
                        continue
                    ident = row.get("key")
                    if not isinstance(ident, str) or not ident:
                        # 没有 key 的条目无法去重，也不好被调用方引用 —— 丢弃
                        # （写入侧 _item_entry/_unverified_entry 保证一定有 key）。
                        continue
                    if ident not in final:
                        order.append(ident)
                    final[ident] = (bucket, row)

        merged["items"] = [final[k][1] for k in order if final[k][0] == "items"]
        merged["unverified_items"] = [
            final[k][1] for k in order if final[k][0] == "unverified_items"
        ]

        # ---- 被拒条目：按 key 去重，后者覆盖（dict 覆盖保留首次位置）------
        rejected: dict[str, dict] = {}
        for part_key in ordered:
            part = by_archive.get(part_key)
            if not isinstance(part, dict):
                continue
            for row in part.get("rejected") or []:
                if not isinstance(row, dict):
                    continue
                ident = row.get("key")
                # 无 key 的拒绝条目保留不了身份，但它是"发生过的事"，
                # 用一个不会与真实 key 冲突的占位下标当键，避免静默丢弃。
                rejected[ident if isinstance(ident, str) and ident else f"#{len(rejected)}"] = row
        merged["rejected"] = list(rejected.values())

        # ---- key 列表字段：合并去重、保持首次出现顺序 ---------------------
        for field in ("gave_up", "unverified", "missing"):
            acc: list[str] = []
            seen: set[str] = set()
            for part_key in ordered:
                part = by_archive.get(part_key)
                if not isinstance(part, dict):
                    continue
                for value in part.get(field) or []:
                    if not isinstance(value, str) or not value or value in seen:
                        continue
                    seen.add(value)
                    acc.append(value)
            merged[field] = acc

        # ---- trace / warnings：拼接（warnings 去重）-----------------------
        merged["trace"] = []
        warnings_acc: list[str] = []
        warnings_seen: set[str] = set()
        for part_key in ordered:
            part = by_archive.get(part_key)
            if not isinstance(part, dict):
                continue
            merged["trace"].extend(part.get("trace") or [])
            for text in part.get("warnings") or []:
                if not isinstance(text, str) or text in warnings_seen:
                    continue
                warnings_seen.add(text)
                warnings_acc.append(text)
        merged["warnings"] = warnings_acc

        # ---- 可加的标量：求和 --------------------------------------------
        #
        # ★ `requested` / `written` 也要求和，与 `turns` / `usage` 同一个理由：
        #   它们是"这个归档一共要了几个、成了几个"。只继承 base 会让界面上
        #   的分母只反映一个 region —— 而分子（items 条数）是跨 region 的，
        #   两个数字立刻自相矛盾。
        merged["turns"] = 0
        merged["usage"] = {"input_tokens": 0, "output_tokens": 0}
        for field in ("requested", "written"):
            merged[field] = 0
        for part_key in ordered:
            part = by_archive.get(part_key)
            if not isinstance(part, dict):
                continue
            turns = part.get("turns")
            if isinstance(turns, int) and not isinstance(turns, bool):
                merged["turns"] += turns
            for field in ("requested", "written"):
                value = part.get(field)
                if isinstance(value, int) and not isinstance(value, bool):
                    merged[field] += value
            usage = part.get("usage")
            if isinstance(usage, dict):
                for token in ("input_tokens", "output_tokens"):
                    value = usage.get(token)
                    if isinstance(value, int) and not isinstance(value, bool):
                        merged["usage"][token] += value
        return merged


def drop_item(page_key: str, archive_key: str, key: str) -> bool:
    """丢掉该归档下某一条候选；返回是否真的删到。

    ★ 跨该归档的**所有**分区删同名 ``key``：只在主分区删而细分里还留着，
      聚合视图里这条候选就仍然可见 —— 用户会以为没删掉、再删一遍。
    """
    with page_lock(page_key):
        data = read_suggestions(page_key)
        by_archive = data["by_archive"]
        keys = _partition_keys(by_archive, archive_key)
        hit = False
        for pk in keys:
            part = by_archive.get(pk)
            if not isinstance(part, dict):
                continue
            items = part.get("items")
            if not isinstance(items, list):
                continue
            kept = [i for i in items if not (isinstance(i, dict) and i.get("key") == key)]
            if len(kept) != len(items):
                part["items"] = kept
                hit = True
        if not hit:
            # 没删到东西就不写：一次无意义的写会白白抬 revision，
            # 让前端以为候选变过而重新拉取。
            return False
        _write(page_key, data)
        return True


def clear_partition(page_key: str, archive_key: str) -> bool:
    """清空该归档的全部分区；返回是否真的清掉过东西。

    整键删除（而不是把 ``items`` 置空）：分区元数据（``turns`` / ``usage`` /
    ``stop_reason``）描述的是**那一次分析**，候选都不要了，成本记录也不该
    继续出现在 `GET /api/ai/suggestions` 的分区索引里。
    """
    with page_lock(page_key):
        data = read_suggestions(page_key)
        by_archive = data["by_archive"]
        keys = _partition_keys(by_archive, archive_key)
        if not keys:
            return False
        for pk in keys:
            by_archive.pop(pk, None)
        _write(page_key, data)
        return True


# ---------------------------------------------------------------------------
# 只读视图（M5 路由层用；**不改变任何既有行为**）
# ---------------------------------------------------------------------------


def partition_keys(by_archive: dict, archive_key: str) -> list[str]:
    """该归档占用的分区键（含 ``archive_key`` 本身与 ``:region_id`` 细分）。

    ★ 这是 :func:`_partition_keys` 的**公开**别名，存在理由是**可见性**：
      M5 的分区键口径是 ``archive_key:region_id``（见
      ``docs/vibe/tasks/M5-orchestration.md`` 文首），调用方必须能看见
      "这次写了哪些 region"，否则"同一个归档被覆盖"这件事在响应里看不出来。
      实现仍只有一份（直接委托），不引入第二套判据。
    """
    if not isinstance(by_archive, dict):
        return []
    return _partition_keys(by_archive, archive_key)


def partition_index(by_archive: dict) -> list[dict]:
    """``GET /api/ai/suggestions``（不给 archive）的分区索引：每个分区一行摘要。

    ★ **不含 items 全文**：索引是给"这一页分析过哪些归档/块"用的，
      把 300 条候选的全部字段塞进索引会让响应膨胀一个数量级，而调用方
      拿到索引后必然还要按需拉某一份。``items`` 只给**条数**。
    """
    if not isinstance(by_archive, dict):
        return []
    rows: list[dict] = []
    for key in sorted(by_archive):
        part = by_archive.get(key)
        if not isinstance(part, dict):
            continue
        archive_key, _, region_id = key.partition(PARTITION_SEP)
        items = part.get("items")
        unverified = part.get("unverified_items")
        rows.append(
            {
                "partition_key": key,
                "archive_key": archive_key,
                "region_id": region_id or str(part.get("region_id") or ""),
                "item_count": len(items) if isinstance(items, list) else 0,
                "unverified_count": len(unverified) if isinstance(unverified, list) else 0,
                "requested": part.get("requested"),
                "written": part.get("written"),
                "turns": part.get("turns"),
                "stop_reason": part.get("stop_reason"),
                "model": part.get("model"),
                "analyzed_at": part.get("analyzed_at"),
                "usage": part.get("usage"),
            }
        )
    return rows


__all__ = [
    "PARTITION_SEP",
    "SUGGESTIONS_VERSION",
    "clear_partition",
    "drop_item",
    "empty_suggestions",
    "merged_partition",
    "partition_index",
    "partition_keys",
    "read_partition",
    "read_suggestions",
    "write_partition",
]
