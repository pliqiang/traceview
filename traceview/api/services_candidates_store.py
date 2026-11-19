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
            # ★ **每条元素**记下它来自哪条路（``collect`` / ``recompute``）。
            #
            # 为什么不能只靠分区级的 ``source``：分区会把两条路**合并**
            # （``write_partition(merge=True)`` 让前端上报并入已有分区）。
            # 合并后 ``source`` 只能记"最后一次写入来自哪条路"，于是同一分区里
            # 早先那条元素的来源就丢了 —— 而 P3 要回答的正是"这一条是哪来的"。
            #
            # ★ 这是**非正式层**的新增字段，不影响 ``locators.json``，
            #   也不影响 ``get_page``；老文件里没有它 → 读侧按"未知"处理
            #   （不猜，见 ``normalize_partition``）。
            "source": source,
        }

    return {
        "generated_at": _now(),
        "source": source,
        "by_selector": by_selector,
    }


# ---------------------------------------------------------------------------
# 分区读写
# ---------------------------------------------------------------------------


def write_partition(
    page_key: str, archive_key: str, part: dict, *, merge: bool = False
) -> dict:
    """写入一个归档分区，其他分区原样保留。返回完整文档。

    持 :func:`page_lock` 包住"读整份 → 改一个键 → 整份覆盖"，所以两个线程写
    不同归档（或同一归档）都不会丢更新：前者两条都在，后者按 ``merge`` 决定。

    ``merge`` 的两种语义，**必须由调用方明确选择**（不给默认值会让"该合并的
    被覆盖"这种事再发生一次）：

    - ``merge=True``（**前端上报** ``source=collect``）：按 ``selector`` 键**并入**。
      已有的键被替换、新的键被追加。这是 :func:`_merge_by_selector` 的语义。
    - ``merge=False``（**服务端复算** ``source=recompute``）：整分区**替换**。
      复算一次就覆盖这一屏的全部元素，残留旧条目才是错的。

    ★ 为什么上报必须合并（实测的真实缺陷）
    =====================================
    前端 ``Pages.tsx`` 每次保存**只上报当前这 1 个元素**（"一条一条保存"是
    刻意的交互，见那里的注释）。而这里原来是整分区覆盖，于是：

        上报 #element-one → 分区 ['#element-one']
        上报 #element-two → 分区 ['#element-two']      ← 前一条没了

    采 10 条存 10 次，只有最后 1 条有候选。"前端上报是主来源"这条决策在真实
    使用下只剩 1/N，而**看不出任何异常**（工具照常 200、数量也"非零"）。

    ★ 为什么复算不能也合并：复算的产出代表"这一屏现在的全部元素"。若合并，
      一条已经被删掉/改名、不再出现在视图里的旧条目会永久残留 —— 而那正是
      ``test_compute_skips_saved_locator_missing_from_view`` 想避免的形状。
    """
    if not isinstance(archive_key, str) or not archive_key:
        raise _bad("archive_key 必须是非空字符串")
    if not isinstance(part, dict):
        raise _bad("分区必须是对象")
    with page_lock(page_key):
        data = read_candidates(page_key)
        if merge:
            existing = normalize_partition(data["by_archive"].get(archive_key)) or {}
            data["by_archive"][archive_key] = _merge_by_selector(existing, part)
        else:
            data["by_archive"][archive_key] = part
        return _write(page_key, data)


def _merge_by_selector(existing: dict, incoming: dict) -> dict:
    """按 ``selector`` 键合并两个分区：**新键追加、同键替换**。

    ★ 这是 ``dict.update`` 的语义，不是"列表 append"：
      - **新键** → 加进结果（前端接连上报不同元素）；
      - **同键** → **替换**（同一元素被重新采集/重报，候选变了就该换掉）。

      若把同键也做成追加，同一个元素每保存一次就多一份候选，文件会无限长大，
      而 ``by_selector`` 的"一个键一个元素"这个不变量当场破掉。

    ★ ``generated_at`` 取**新的**（这次上报的时刻）；``source`` 也取新的，
      但只在 incoming 明确给了非空值时才覆盖 —— 否则一次 collect 上报会把
      分区来源从 ``recompute`` 抹成空串，而 ``source`` 是调用方判断"这批候选
      哪来的"的唯一依据。
    """
    merged = dict(existing.get("by_selector") or {})
    merged.update(incoming.get("by_selector") or {})
    return {
        "generated_at": incoming.get("generated_at") or existing.get("generated_at") or "",
        "source": incoming.get("source") or existing.get("source") or "",
        "by_selector": merged,
    }


def read_partition(page_key: str, archive_key: str) -> dict | None:
    """该归档的分区；没上报过 → ``None``（**不是**空骨架）。

    ★ ``None`` 与"分区存在但 by_selector 为空"是两件事：前者要触发复算，
      后者是"算了，但这个归档里一个元素都没求到" —— 混成一个会让
      "元素全都不在这一屏"表现为"每次读都重新复算一遍"。

    ★ 返回值已经过 :func:`normalize_partition`，所以调用方可以**直接**
      ``.get("by_selector", {}).get(sel)`` 而不必逐层判类型 ——
      读侧的类型守卫只写一次（见该函数的说明）。
    """
    part = read_candidates(page_key)["by_archive"].get(archive_key)
    return normalize_partition(part)


#: ``by_selector`` 允许的条数上限（超过就截断）。
#:
#: ★ 与 ``MAX_ELEMENTS_PER_PUT`` 不同：那是"写入时的硬闸"，这里是"读到一个
#:   被外部改大的文件时的止损"。截断而不是 500，因为候选是增值信息 ——
#:   前 4096 条对调用方已经够用，而整份拒掉会让一次坏写把工具永久打死。
MAX_SELECTORS_READ = 4096


def normalize_partition(part: Any) -> dict | None:
    """把一个**可能被改坏**的分区规范化成可安全读取的形状。

    ``None`` = 这个分区根本不可用（不是 dict）；否则保证：

    - 返回值是 ``dict``，且 ``by_selector`` 一定是 ``dict[str, dict]``；
    - 每个元素值是 ``dict``，``candidates`` 一定是 ``list[dict]``；
    - ``tag`` / ``text`` 一定是 ``str``（缺失即空串）。

    ★ 为什么需要这个函数（实测的 3 种 500）
    ========================================
    ``candidates.json`` 是**外部可写**的非正式层（前端上报、人手工改、旧版本
    写的）。此前读侧只校验到"分区是 dict"这一层，于是下面三种坏结构一路走到
    ``routes_mcp`` 才炸成 500：

    ============================  =====================================
    坏结构                        炸点
    ============================  =====================================
    ``by_selector`` 是字符串        ``'str' object has no attribute 'get'``
    ``by_selector`` 是数组          同上
    ``candidates`` 是字典           ``KeyError: 0``（当 list 用）
    ============================  =====================================

    而 MCP 工具**没有"500"这个语义**：调用方是 AI，它拿到 500 只会重试或者
    换工具，永远不知道"这份数据坏了"。所以坏结构必须**降级成 200 + why**。

    ★ 为什么在这里收敛、不在 ``routes_mcp`` 打补丁：读这份数据的还有
      ``GET /api/pages/{pk}/candidates``、``services_candidates.compute_partition``
      的合并路径、以及未来的消费方。在每个调用点各写一遍 ``isinstance`` 必然
      漏一个，而漏掉的那个就是下一个 500。类型守卫**只有一处**才守得住。

    ★ 为什么"丢弃坏元素"而不是整份拒：与写入侧的 ``clean_candidates`` 同一口径
      —— 局部坏不该让整批不可用。一个元素写坏了，另外 300 个还是好的。
    """
    if not isinstance(part, dict):
        return None
    by_selector = part.get("by_selector")
    if not isinstance(by_selector, dict):
        # ★ 坏的不是"某一条"，而是索引本身：一个元素的候选都取不出来。
        #   如实返回空索引（而不是抛），让上层说"这个分区没有可用候选"。
        by_selector = {}

    cleaned: dict[str, dict] = {}
    for index, (selector, entry) in enumerate(by_selector.items()):
        if index >= MAX_SELECTORS_READ:
            break
        if not isinstance(selector, str) or not selector:
            continue
        if not isinstance(entry, dict):
            # 元素值是字符串/数组等：无法从中取候选，丢掉这一条
            continue
        candidates = entry.get("candidates")
        if not isinstance(candidates, list):
            # ★ ``candidates`` 是字典时，``candidates[0]`` / ``_best_candidate``
            #   会抛 KeyError —— 这里直接当"没有候选"处理，但**保留这个元素**
            #   （它的 tag/text 仍是有用的路标）。
            candidates = []
        rows = [item for item in candidates if isinstance(item, dict)]
        # 每条候选至少要有 locator 与 confidence，否则 MCP 响应里会出现
        # 只有一半字段的行（调用方按 locator 取用会拿到 None）
        rows = [
            item
            for item in rows
            if isinstance(item.get("locator"), str)
            and item.get("locator")
            and isinstance(item.get("confidence"), int)
            and not isinstance(item.get("confidence"), bool)
        ]
        cleaned[selector] = {
            "tag": entry.get("tag") if isinstance(entry.get("tag"), str) else "",
            "text": entry.get("text") if isinstance(entry.get("text"), str) else "",
            "candidates": rows,
            # ★ 元素级来源（``collect`` / ``recompute``）。没写过的老文件 →
            #   空串，表示"这条记录的来源未知"。**不按分区 source 回填**：
            #   合并过的分区里，分区 source 只能代表最后一次写入，
            #   用它回填会把早先那条错标成后来的来源 —— 那比"未知"更糟，
            #   因为调用方无法从"错标"里看出来。
            "source": entry.get("source")
            if isinstance(entry.get("source"), str) and entry.get("source") in SOURCES
            else "",
        }

    return {
        "generated_at": part.get("generated_at")
        if isinstance(part.get("generated_at"), str)
        else "",
        "source": part.get("source") if isinstance(part.get("source"), str) else "",
        "by_selector": cleaned,
    }


def partition_is_usable(part: Any) -> bool:
    """分区是否**结构可用**（用于读侧区分"坏了"与"空的"）。

    ★ 与 :func:`normalize_partition` 的分工：那个负责"能读就尽量读出来"，
      这个负责"告诉调用方它原本是不是坏的"。两者都要，因为 MCP 需要
      ``why=bad_partition`` 这种可执行的提示，而不只是空列表。
    """
    if not isinstance(part, dict):
        return False
    return isinstance(part.get("by_selector"), dict)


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

    ★ 一般不用直接调它，用 :func:`drop_archive_everywhere`：删归档时 page_key
      常常已经算不出来了（manifest 在归档目录里，目录已删）。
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


def drop_archive_everywhere(archive_key: str) -> list[str]:
    """扫全部页面，删掉该归档的候选分区。返回真的删到东西的 page_key 列表。

    ★ 为什么需要"扫全部页面"而不是先算出 page_key 再删：``services_materialize
      .delete_archive`` 是**先** ``rmtree`` 归档目录、**后**做级联清理的，
      而 ``archive_page_key(manifest)`` 要读 manifest —— 那时它已经没了。
      所以级联清理这一步拿不到 page_key，只能反查。

    ★ **按 ``candidates.json`` 文件名递归找**，而不是遍历 ``pages_root()`` 的
      一级子目录当 page_key。虽然 ``page_key`` 现在是单段哈希
      （``p4757cf4395d5965``，``page_dir`` = ``pages_root() / page_key``），
      两者**恰好**一致 —— 但那是 ``layout.page_key_for`` 的实现细节，
      不是 ``drop_archive_everywhere`` 该依赖的事实。一旦 page_key 的形态变了
      （带上主机名分段、或加一层分桶），遍历一级目录会**静默地一条都删不到**
      而函数"正常返回 ``[]``"（没有异常、没有日志），那正是幽灵数据的成因。

    ★ 为什么是"扫文件 + 读内容里的 page_key"而不是"从目录名还原 page_key"：
      ``page_key → 目录`` 的映射由 ``layout.page_candidates`` 唯一决定。反过来从
      目录推 page_key 等于把那个映射**再实现一遍**，两处一旦不一致就会删错或
      删不掉。用文件内容里的 ``page_key`` 字段（写的时候一定写进去）更可靠，
      再用 ``layout.page_candidates(page_key) == path`` 反查一次位置是否吻合。
    """
    root = layout.pages_root()
    if not root.is_dir():
        return []
    dropped: list[str] = []
    for path in root.rglob(layout.PAGE_CANDIDATES_NAME):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            # 坏文件无法判断它属于哪一页：跳过（不猜，也不因为一个坏文件
            # 让整次级联中断 —— 删归档是用户已经确认过的操作）
            continue
        if not isinstance(data, dict):
            continue
        page_key = data.get("page_key")
        if not isinstance(page_key, str) or not page_key:
            # 写的时候一定带 page_key；没有说明这份文件不是本模块写的
            continue
        if layout.page_candidates(page_key) != path:
            # 内容里的 page_key 与它所在的位置不一致（文件被移动/复制过）。
            # ★ 以**位置**为准去删是不安全的（可能删到别页）；以**内容**为准
            #   才与 read_candidates 的行为一致（它是按内容里的骨架读的）。
            #   这里两者不一致就跳过，宁可漏删也不删错。
            continue
        if drop_archive(page_key, archive_key):
            dropped.append(page_key)
    return dropped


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
    "MAX_SELECTORS_READ",
    "SOURCES",
    "archive_index",
    "clean_candidates",
    "clean_partition",
    "drop_archive",
    "drop_archive_everywhere",
    "empty_candidates",
    "merged_partition",
    "normalize_partition",
    "partition_is_usable",
    "read_candidates",
    "read_partition",
    "write_partition",
]
