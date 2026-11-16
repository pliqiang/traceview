"""定位候选的**非正式层**（``pages/{page_key}/candidates.json``）。

为什么单独一个文件（而不是塞进 ``locators.json`` / ``regions.json``）
=====================================================================

``locators.json`` 是**正式保存**的定位：人点保存才写，是"这个元素怎么找"的
权威答案。本文件装的是**前端生成器算出来的候选**（``locatorCandidates()`` 的
产物）：采集那一刻就算好了、人还没挑选。两者混在一起就会出现"未挑选的候选
被当成已保存数据"这种分不清的状态 —— ``ai_suggestions.json`` 上一版正是因为
共用文件被整层推翻（见 ``services_ai_suggest_store`` 模块头），这里沿同一条边界。

★ ``regions.json`` **更不能放**：它的写路径是**整体替换**（``PUT /regions``
  一次写完整份 ``regions[]``）。候选挂在块或元素下面时，任何一次"改块名 +
  保存"都会整份覆盖，候选跟着一起消失 —— 而那次保存跟候选毫无关系。
  这是本文件独立存在的**充分理由**，不是洁癖。

★ 本模块对 ``locators.json`` **只读不写**：改它的形状属于另一个阶段
  （``docs/locator-strategy-review.md`` §7），本层刻意不碰。

分区
====

``by_archive[archive_key]`` 按**归档**分区，与 ``ai_suggestions.json`` 同构。
跨快照复用候选实测不够格（``docs/ai-locator-v3-plan.md`` §5.4 的 63.6%），
所以每个归档各存各的，互不借用。

★ 不再按 ``region_id`` 细分（``ai_suggestions`` 是细分的）：候选是**元素级**的
  ——"这个元素有几种独立写法"与"它属于哪一块"无关；细分只会引入一个聚合问题
  （同一元素在两个块里被各算一次）。

★ 分区键**必须**是 ``archive_key`` 而不是"元素序号"：身份 selector 跨"采集
  前后"是同一个字符串（``stableSelector()`` 的结果），所以 ``by_selector`` 用它
  当键才能与前端 ``Pages.tsx`` 已保存行的配对方式一致（:798 那条 ``useEffect``
  也是拿 ``activeLocator.selector`` 去解析元素）。

写盘
====

与 ``services_locators._write`` / ``services_ai_suggest_store._write`` 同构：
临时文件 → ``os.replace``，整段读改写持 :func:`traceview.api.locks.page_lock`。

- **``revision`` 从当前文件读出后 +1**，不从调用方传入。否则两个调用方各自拿着
  同一份旧 revision 写回来，后写的会静默盖掉先写的更新；
- **损坏文件绝不静默覆盖**：写之前先走 :func:`read_candidates` 的校验口径，
  坏 JSON / 非 dict 一律 404。把坏 JSON 当"新文件"从 0 起算，会让用户的旧数据
  被永久覆盖、revision 从头开始，而读侧对同一文件仍是 404 —— 读写两侧口径相反。

单进程边界
==========

锁是 ``threading.RLock``，只在单进程内成立；多 worker 部署仍是
last-write-wins（与 :mod:`traceview.api.locks` 模块头同一个结论）。
跨进程的正确解是换存储，不是在这里加文件锁。
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from traceview.api.locks import page_lock
from traceview.store import layout

#: 落盘契约版本。与 ``locators/2`` / ``regions/2`` / ``ai-suggestions/1`` 一样，
#: 改形状先改它。
CANDIDATES_VERSION = "locator-candidates/1"

#: 一条候选的字段。**与前端 ``LocatorCandidate``（``locator.ts`` :103）逐字一致**：
#: 前端叫 ``confidence`` 的那个数字，在这里也叫 ``confidence`` —— 不是 ``score``
#: 的别名，而是同一个字段名。多一套词汇表就会在 MCP 响应里出现两种叫法。
CANDIDATE_FIELDS = ("locator", "confidence", "basis", "why")

#: ``source`` 的合法值。
#:
#: - ``collect``：前端采集后**上报**的（真值来自浏览器，最可信）；
#: - ``recompute``：服务端在冻结视图上**复算**的（前端没上报过时的兜底）。
#:
#: ★ 两者都写这个字段而不是"悄悄统一成一个值"：人会想知道"这批候选是哪来的"
#:   —— 复算结果可能与当时采集的那一屏不同（归档 HTML 是重渲染的），
#:   而那正是"保存前后候选不一样"这个疑问的答案。
SOURCES = ("collect", "recompute")

#: 单次上报最多多少元素 / 每个元素最多多少候选。
#:
#: ★ 为什么要有上限：这是**外部可写的非正式层**，不设上限就等于提供一个
#:   "随便写多大文件"的接口。128/16 覆盖真实页面绰绰有余（实测一页 75 条标注、
#:   每元素候选 ≤ 6 条）。
MAX_ELEMENTS_PER_PUT = 512
MAX_CANDIDATES_PER_ELEMENT = 16


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def empty_candidates(page_key: str) -> dict:
    """没上报过候选的页面 → 空骨架，**不是 404**（与 ``read_locators`` 同一口径）。"""
    return {
        "page_key": page_key,
        "candidates_version": CANDIDATES_VERSION,
        "revision": 0,
        "saved_at": "",
        "by_archive": {},
    }


# ---------------------------------------------------------------------------
# 读 / 写
# ---------------------------------------------------------------------------


def read_candidates(page_key: str) -> dict:
    """读该页全部候选。文件不存在 → 空骨架；损坏 → 404 且说清是哪一页。

    ★ ``UnicodeDecodeError`` 必须显式列出：``read_text(encoding="utf-8")`` 遇非法
      字节抛的是它（MRO：ValueError → Exception），既不是 OSError 也不是
      JSONDecodeError。漏掉它就变成 500，而承诺给调用方的是 404「数据损坏」。
    """
    path = layout.page_candidates(page_key)
    if not path.is_file():
        return empty_candidates(page_key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        # json.JSONDecodeError 是 ValueError 的子类，一并覆盖
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的定位候选数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的定位候选数据格式非法"
        )
    data["page_key"] = page_key
    data.setdefault("candidates_version", CANDIDATES_VERSION)
    data.setdefault("revision", 0)
    data.setdefault("saved_at", "")
    by_archive = data.setdefault("by_archive", {})
    if not isinstance(by_archive, dict):
        raise HTTPException(
            status_code=404,
            detail=f"页面 {page_key} 的定位候选分区非法（by_archive 不是对象）",
        )
    return data


def _revision_of(page_key: str, existing: dict) -> int:
    """当前文件的 revision。**非整数即视为损坏**，不从 0 重来。

    ★ 刻意不 ``int(raw)`` 兜底：``revision`` 被写坏成字符串时若静默当成 0，
      下一次写就会把 revision 重置成 1，并发检测（要靠它发现"我读的是旧值"）
      从此失效，而且没有任何痕迹。
    """
    raw = existing.get("revision", 0)
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的定位候选数据损坏：revision 不是整数"
        )
    return max(raw, 0)


def _write(page_key: str, data: dict) -> dict:
    """原子写：临时文件 + ``os.replace``。**调用方必须已持锁**。

    ``revision`` 从当前文件读出后 +1（见模块头）。文件存在但损坏时
    :func:`read_candidates` 抛 404，这里顺着抛出 —— 绝不在坏文件上覆盖。

    tmp 中途写失败会先删掉 tmp 再抛：目标文件要么是旧内容要么是新内容，
    不会留一个半截文件让下一次 ``os.replace`` 捡走。
    """
    path = layout.page_candidates(page_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    current_rev = 0
    if path.is_file():
        current_rev = _revision_of(page_key, read_candidates(page_key))
    data["page_key"] = page_key
    data["candidates_version"] = CANDIDATES_VERSION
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
# 校验
# ---------------------------------------------------------------------------


def clean_candidates(raw: Any, where: str) -> list[dict]:
    """把一条元素候选数组规范化成落盘形状。**非法就抛 422，不猜**。

    规则（都是"不猜"）：

    - 缺 ``locator``（空串 / 非字符串）→ **丢这一条**，但不报错：局部坏不该让
      整批上报失败（前端一条算错了不该让人丢掉另外 74 条）；
    - ``confidence`` 不是整数 → 丢这一条。**不做 ``int()`` 兜底**：把 ``"70"``
      悄悄转成 70，会把"前端算错了"变成一条看起来正常的数据；
    - ``basis`` 不在已知集合里 → 丢这一条（未知 basis 没法排序、也没法显示）；
    - ``why`` 非字符串 → 置空（它只是给人看的一句话）。

    ★ 为什么是"丢这一条"而不是"整批 422"：候选是**增值信息**，不是权威数据。
      拒绝整批会让"一个元素算崩了"变成"这一页再也存不进候选"。
    """
    if not isinstance(raw, list):
        raise _bad(f"{where} 的 candidates 必须是数组")
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        locator = item.get("locator")
        if not isinstance(locator, str) or not locator:
            continue
        score = item.get("confidence")
        if isinstance(score, bool) or not isinstance(score, int):
            continue
        basis = item.get("basis")
        if not isinstance(basis, str) or not basis:
            continue
        why = item.get("why")
        out.append(
            {
                "locator": locator,
                "confidence": max(0, min(100, score)),
                "basis": basis,
                "why": why if isinstance(why, str) else "",
            }
        )
        if len(out) >= MAX_CANDIDATES_PER_ELEMENT:
            break
    return out


def clean_partition(
    page_key: str,
    archive_key: str,
    source: str,
    elements: list[dict],
) -> dict:
    """把一次上报规范化成一个**归档分区**（``by_archive[archive_key]`` 的值）。

    ``by_selector`` 的键是**身份 selector**，与前端 ``Pages.tsx`` 已保存行的
    配对方式一致（见模块头）。重复的 selector 后者覆盖前者 —— 同一次上报里
    出现两条同 selector，说明前端那边出了重复，取最后一条比"合并"更诚实。

    ★ ``tag`` / ``text`` 只是**给人看的路标**，不参与任何匹配：读侧拿它们显示
      "这条候选是哪个元素的"，而真正的键是 selector。所以它们允许为空
      （复算时元素求不到就没有 tag/text）。
    """
    if not isinstance(archive_key, str) or not archive_key:
        raise _bad("archive_key 必须是非空字符串")
    if source not in SOURCES:
        raise _bad(f"source 必须是 {' | '.join(SOURCES)}")
    if not isinstance(elements, list):
        raise _bad("elements 必须是数组")
    if len(elements) > MAX_ELEMENTS_PER_PUT:
        raise _bad(f"elements 最多 {MAX_ELEMENTS_PER_PUT} 条")

    by_selector: dict[str, dict] = {}
    for index, item in enumerate(elements):
        if not isinstance(item, dict):
            raise _bad(f"elements[{index}] 必须是对象")
        selector = item.get("selector")
        if not isinstance(selector, str) or not selector:
            raise _bad(f"elements[{index}].selector 必须是非空字符串")
        by_selector[selector] = {
            "tag": item.get("tag") if isinstance(item.get("tag"), str) else "",
            "text": item.get("text") if isinstance(item.get("text"), str) else "",
            "candidates": clean_candidates(
                item.get("candidates"), f"elements[{index}]"
            ),
        }

    return {
        "generated_at": _now(),
        "source": source,
        "by_selector": by_selector,
    }


# ---------------------------------------------------------------------------
# 分区读写
# ---------------------------------------------------------------------------


def write_partition(page_key: str, archive_key: str, part: dict) -> dict:
    """写入/覆盖**一个归档分区**，其他分区原样保留。返回完整文档。

    持 :func:`page_lock` 包住"读整份 → 改一个键 → 整份覆盖"，所以两个线程写
    不同归档（或同一归档）都不会丢更新：后者是**覆盖**（last-write-wins 在分区
    粒度上），前者两条都在。

    ★ 是覆盖而不是按 selector 合并：一次上报代表"这一刻前端看到的候选"。
      合并会让上一次的条目永久残留（前端把某个元素删了，候选还在）。
    """
    if not isinstance(archive_key, str) or not archive_key:
        raise _bad("archive_key 必须是非空字符串")
    if not isinstance(part, dict):
        raise _bad("分区必须是对象")
    with page_lock(page_key):
        data = read_candidates(page_key)
        data["by_archive"][archive_key] = part
        return _write(page_key, data)


def read_partition(page_key: str, archive_key: str) -> dict | None:
    """该归档的分区；没上报过 → ``None``（**不是**空骨架）。

    ★ ``None`` 与"分区存在但 by_selector 为空"是两件事：前者要触发复算，
      后者是"算了，但这个归档里一个元素都没求到" —— 混成一个会让
      "元素全都不在这一屏"表现为"每次读都重新复算一遍"。
    """
    part = read_candidates(page_key)["by_archive"].get(archive_key)
    return part if isinstance(part, dict) else None


def merged_partition(page_key: str, archive_key: str) -> dict | None:
    """该归档的分区（读也持锁）。

    ★ 本层**没有** ``:region_id`` 细分（见模块头），所以"合并"就是"读那一个键"。
      保留这个函数名是为了与 ``services_ai_suggest_store.merged_partition`` 同形：
      调用方（路由 / MCP）对两者用同一套写法，将来真要细分时只改这里。
    """
    with page_lock(page_key):
        return read_partition(page_key, archive_key)


def drop_archive(page_key: str, archive_key: str) -> bool:
    """删掉某归档的候选分区；返回是否真的删到。

    ★ 与 ``ai_suggestions.drop_item`` 同一个理由：归档被删时它的候选必须一起
      消失，否则 ``GET`` 会对一个不存在的归档返回一批候选，而那看起来像
      "这个归档的数据还在"。
    """
    with page_lock(page_key):
        data = read_candidates(page_key)
        if archive_key not in data["by_archive"]:
            # 没删到东西就不写：一次无意义的写会白白抬 revision，
            # 让前端以为候选变过而重新拉取。
            return False
        data["by_archive"].pop(archive_key, None)
        _write(page_key, data)
        return True


def archive_index(page_key: str) -> list[dict]:
    """``GET /candidates``（不给 archive_key）的分区索引：每个分区一行摘要。

    ★ **不含候选全文**：索引是给"这一页哪些归档有候选"用的，把 500 条候选的
      全部字段塞进索引会让响应膨胀一个数量级，而调用方拿到索引后必然还要按需
      拉某一份。``element_count`` 只给条数。
    """
    data = read_candidates(page_key)
    rows: list[dict] = []
    for key in sorted(data["by_archive"]):
        part = data["by_archive"].get(key)
        if not isinstance(part, dict):
            continue
        by_selector = part.get("by_selector")
        rows.append(
            {
                "archive_key": key,
                "generated_at": part.get("generated_at") or "",
                "source": part.get("source") or "",
                "element_count": len(by_selector) if isinstance(by_selector, dict) else 0,
            }
        )
    return rows


__all__ = [
    "CANDIDATES_VERSION",
    "CANDIDATE_FIELDS",
    "MAX_CANDIDATES_PER_ELEMENT",
    "MAX_ELEMENTS_PER_PUT",
    "SOURCES",
    "archive_index",
    "clean_candidates",
    "clean_partition",
    "drop_archive",
    "empty_candidates",
    "merged_partition",
    "read_candidates",
    "read_partition",
    "write_partition",
]
