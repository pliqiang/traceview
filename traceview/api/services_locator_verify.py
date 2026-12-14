"""定位跨版本验证：旧屏的定位，在新屏上还匹配得上吗。

为什么这不是 ``services_liveness``
=================================

``services_liveness`` 回答的是「**这一屏**上还指得准吗」：它拿已保存的定位在
**一份**快照上求值，并比对存下来的指纹，四态是 ``ok / gone / ambiguous /
mismatch / unsupported``。它只读 ``locators.json``，只关心**一份** DOM。

本模块回答的是另一个问题：「**换了一屏**还匹配吗」。它要把定位在**两份**快照上
各求一次，然后说出**转移**（``ok / regressed / recovered / changed``）。
输入也不一样 —— 除了已保存的定位，还要能验**采集候选**（那些还没被人确认的
写法，恰恰是最需要提前知道"改版后还认不认"的一批）。

两个问题、两套输入、两种失败模式，所以是两个模块。合并会让 ``liveness``
的 ``status`` 字段变成"取决于调用方式"的东西 —— 而它的 30+ 个测试与四个
前端消费点都建立在"这是一份快照的结论"这个前提上。

为什么结论里要同时给 base 和 head
=================================

只说"新屏上找不到"是不够的：调用方无法区分

- 旧屏也找不到 → 这条定位**本来就是坏的**（数据问题，与改版无关）
- 旧屏找得到、新屏找不到 → 这条定位**因为改版失效了**（这才是要修的）

实测这两种情况在真实数据里都存在（旧屏 29 条里有 11 条在新屏变成 miss，
而那 11 条在旧屏全部是 hit）。只报一个合成结论会把它们混成同一个数。

四态与 Web 端逐字同义
====================

前端 ``lib/preview/target-outline.ts`` 的 ``verifyLocators`` 已经实现了同一套
判定。两边的**判定规则必须一致**，否则同一个页面在界面上显示 ``✓``、通过接口
查却是 ``miss`` —— 那时用户不知道该信哪个，而且这种矛盾不会被任何测试发现。

所以规则写死在这里（有测试逐条锁住）：

=====================  ==================================================
状态                    判据
=====================  ==================================================
``hit``                唯一命中；或带 ``>> nth=N`` 且 N 在范围内
``multi``              命中多个且没有 ``nth``（指不准是哪一个）
``miss``               0 个命中；**或 ``nth`` 越界**（元素个数变了）
``invalid``            我们求不了：多段 ``>>`` 链 / 语法非法 / DOM 读不到
=====================  ==================================================

★ ``miss`` 与 ``invalid`` 不能合并，理由与 ``services_liveness`` 里
  ``unsupported`` 单独一档完全相同：合并会把"我们没能力判"显示成"元素没了"。

★ ``nth`` 越界判 ``miss`` 而不是 ``invalid``：越界说明这一屏里元素个数变了，
  那**正是**这个功能要报出来的变化。判 ``invalid`` 等于把结论藏起来。
"""
from __future__ import annotations

import logging
from typing import Any

from traceview.api import (
    services_candidates,
    services_fingerprint,
    services_locators,
    services_snapshot_ref,
)

log = logging.getLogger(__name__)

#: 响应版本。改动 ``rows[]`` 的字段语义时递增。
VERIFY_VERSION = "locator-verify/1"

#: 状态取值（与前端 ``VerifyState`` 一一对应）。
STATE_HIT = "hit"
STATE_MULTI = "multi"
STATE_MISS = "miss"
STATE_INVALID = "invalid"

#: 定位来源。
SOURCE_SAVED = "saved"
SOURCE_COLLECTED = "collected"
VALID_SOURCES = (SOURCE_SAVED, SOURCE_COLLECTED, "both")

#: 转移结论。
VERDICT_OK = "ok"
VERDICT_REGRESSED = "regressed"
VERDICT_RECOVERED = "recovered"
VERDICT_CHANGED = "changed"
VERDICT_INVALID = "invalid"


def _to_state(status: str) -> str:
    """``TreeCache.resolve`` 的状态 → 本模块的四态。

    ``resolve`` 只会给出 ``hit / multi / miss / unsupported``，
    其中 ``unsupported``（求不了）在这里叫 ``invalid`` ——
    前端用 ``invalid``，两端口径以**响应字段**为准，内部叫什么都行。
    """
    if status == "hit":
        return STATE_HIT
    if status == "multi":
        return STATE_MULTI
    if status == "miss":
        return STATE_MISS
    return STATE_INVALID


def _verdict(base: str, head: str) -> str:
    """旧屏 → 新屏的转移结论。

    ★ ``invalid`` 优先：只要任一侧求不了，就不能对这条定位下"好/坏"的判断。
      「不知道」不能落进 ``regressed`` —— 那会让一次工具能力不足触发修复。
    """
    if base == STATE_INVALID or head == STATE_INVALID:
        return VERDICT_INVALID
    base_ok = base == STATE_HIT
    head_ok = head == STATE_HIT
    if base_ok and head_ok:
        return VERDICT_OK
    if base_ok and not head_ok:
        # 旧屏准、新屏不准：**改版导致失效**，这是最该修的一类
        return VERDICT_REGRESSED
    if not base_ok and head_ok:
        return VERDICT_RECOVERED
    return VERDICT_CHANGED


def collect_locators(
    page_key: str, base_archive: str, *, source: str = "both"
) -> list[dict[str, Any]]:
    """旧屏的定位清单（``[{selector, source, tag, text}]``，保序去重）。

    ``saved``
        读 ``locators.json``。**它不存在或为空是正常状态**（现库里就是 0 条），
        不是错误 —— 报错会让"还没开始标注的页面"看起来是坏的。

    ``collected``
        读该归档的候选分区，**每个元素只取一条代表候选**。

        ★ 取 ``candidates[0]``（confidence 最高那条），不是 ``by_selector`` 的键：
          键是**元素身份**，形如 ``li[data-auto="click"] >> nth=3`` —— 位置式的。
          新屏多一行它就整体漂移，拿它验只会得到"命中别人"的假结论。
          候选才是锚点式写法（``#create-file``、``[title='组织管理']``），
          跨版本才真正可比。

        ★ 同一个元素有多种写法是**正常**的（见 ``dom_lxml.patterns_of`` 的注释）。
          而"这个元素还在不在"是**元素级**问题，所以一个元素只验一条 ——
          用最稳的那条验，最接近这个问题本身。

    ★ 保序去重按 ``selector``：已保存的在前（人的判断优先），采集的在后。
      重复的只留第一条 —— 同一个写法验两次只会得到两个相同的结论。
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    if source in (SOURCE_SAVED, "both"):
        data = services_locators.read_locators(page_key)
        for loc in data.get("locators") or []:
            sel = str(loc.get("selector") or "").strip()
            if not sel or sel in seen:
                continue
            seen.add(sel)
            rows.append(
                {
                    "selector": sel,
                    "source": SOURCE_SAVED,
                    "tag": str(loc.get("tag") or ""),
                    "text": str(loc.get("text") or ""),
                }
            )

    if source in (SOURCE_COLLECTED, "both") and base_archive:
        # ★ `base_archive` 为空 = base 是虚拟快照（trc:）—— 候选是**在某个归档上
        #   算出来并落盘**的，虚拟快照没有这份文件。跳过而不是硬造一个 key 去读：
        #   硬读会得到空分区，与"这个归档确实没有候选"长得一样，调用方分不清。
        part = services_candidates.ensure_candidates(page_key, base_archive)
        by_selector = (part.get("partition") or {}).get("by_selector") or {}
        for _identity, row in by_selector.items():
            if not isinstance(row, dict):
                continue
            cands = row.get("candidates") or []
            sel = ""
            for cand in cands:
                if isinstance(cand, dict):
                    sel = str(cand.get("locator") or "").strip()
                    if sel:
                        break
            if not sel or sel in seen:
                continue
            seen.add(sel)
            rows.append(
                {
                    "selector": sel,
                    "source": SOURCE_COLLECTED,
                    "tag": str(row.get("tag") or ""),
                    "text": str(row.get("text") or ""),
                }
            )

    return rows


def _prepare(cache: Any, ref: Any, key: str) -> bool:
    """把这一屏的 DOM 装进缓存，返回是否可用。

    ★ 装填与查询必须用**同一个 key**。实测踩到：归档侧原先用
      ``cache.ready(ref.archive_key)`` 装填（key = ``abc123``），
      而查询用的是 ``ref_to_str()``（key = ``arc:abc123``）——
      两者不一致，于是 ``resolve_count`` 落到"这个 key 没装过"的分支，
      再去读盘找名叫 ``arc:abc123`` 的归档目录（当然没有），
      整批报 ``unsupported``。那个错误的形状"看起来完全正常"：
      每条都"求不了"，而不是报错。

    所以这里统一：**装填时就用最终查询用的 key**。

    - 归档：``cache.attach(key, load_html(ref))``。不能只靠
      ``ready(archive_key)``，因为那个方法内部用的 key 是 archive_key 本身，
      与 ``key``（带 ``arc:`` 前缀）对不上。
    - 虚拟：同样 ``attach``。
    """
    html = services_snapshot_ref.load_html(ref)
    return cache.attach(key, html)


def verify(
    page_key: str,
    base_ref: str,
    head_ref: str,
    *,
    source: str = "both",
    limit: int = 1000,
) -> dict[str, Any]:
    """把旧屏的定位拿到新屏上验证。

    ``base_ref`` / ``head_ref`` 是**快照引用**（见 ``services_snapshot_ref``）：

    - ``arc:<archive_key>`` 或裸 ``archive_key`` —— 已物化的归档
    - ``trc:<trace_id>:<frame_id>:<seq>:<phase>`` —— trace 里未物化的快照

    方向**固定**：旧 → 新。反过来没有意义（新屏的定位在旧屏上没有参照物）。

    ★ 两侧各用一个 ``TreeCache`` 实例：它是"一次请求内复用同一份 DOM 树"的缓存，
      两个归档塞进同一个实例虽然能工作（按 key 分开存），但会让"这一侧的树"
      与"那一侧的树"共用一个生命周期 —— 一侧加载失败时很容易把另一侧
      也判成 ``unsupported``，而那种错误在结果里看起来完全正常。

    ★ 虚拟快照（``trc:``）没有候选分区，所以 ``source=collected`` 取不到东西
      （``collect_locators`` 只在 base 是归档时才有候选）。这不是缺陷：
      候选是"在某个归档上算出来并落盘的"，没落过盘就没有。``limits`` 会写明。
    """
    if source not in VALID_SOURCES:
        raise ValueError(
            f"source 必须是 {VALID_SOURCES} 之一，实际 {source!r}"
        )
    if limit <= 0:
        raise ValueError("limit 必须大于 0")

    # ★ 引用解析失败要**抛**（路由层翻成 422）：格式错与"数据没了"是两件事。
    base_parsed = services_snapshot_ref.parse_ref(base_ref)
    head_parsed = services_snapshot_ref.parse_ref(head_ref)

    # 候选只可能来自归档：虚拟引用的 base 不给 collected
    collect_from = base_parsed.archive_key if base_parsed.is_archive else ""
    rows_in = collect_locators(page_key, collect_from, source=source)
    truncated = max(0, len(rows_in) - limit)
    rows_in = rows_in[:limit]

    base_cache = services_fingerprint.TreeCache()
    head_cache = services_fingerprint.TreeCache()
    # ★ 用引用原文当缓存 key：归档与虚拟引用在同一个缓存里也不会串
    base_key = services_snapshot_ref.ref_to_str(base_parsed)
    head_key = services_snapshot_ref.ref_to_str(head_parsed)

    # 两侧是否读得到 DOM：读不到时所有行都是 invalid，原因要能说出来
    base_ready = _prepare(base_cache, base_parsed, base_key)
    head_ready = _prepare(head_cache, head_parsed, head_key)

    rows: list[dict[str, Any]] = []
    for item in rows_in:
        sel = item["selector"]
        if base_ready:
            base_status, base_hits, _ = base_cache.resolve_count(base_key, sel)
        else:
            base_status, base_hits = "unsupported", 0
        if head_ready:
            head_status, head_hits, _ = head_cache.resolve_count(head_key, sel)
        else:
            head_status, head_hits = "unsupported", 0

        base_state = _to_state(base_status)
        head_state = _to_state(head_status)
        rows.append(
            {
                "selector": sel,
                "source": item["source"],
                "tag": item["tag"],
                "text": item["text"],
                "base": base_state,
                "head": head_state,
                # ★ 与前端 `verifyLocators` 的 `count` **同义**：`nth` 越界时给的是
                #   「越界前有多少个」，不是 0。界面上"元素从 3 个变成 2 个"这句话
                #   就靠这个数（见 `TreeCache.resolve_count` 的注释）。
                "base_hits": base_hits,
                "head_hits": head_hits,
                "verdict": _verdict(base_state, head_state),
            }
        )

    counts = {STATE_HIT: 0, STATE_MULTI: 0, STATE_MISS: 0, STATE_INVALID: 0}
    for r in rows:
        counts[r["head"]] += 1

    verdicts: dict[str, int] = {
        VERDICT_OK: 0,
        VERDICT_REGRESSED: 0,
        VERDICT_RECOVERED: 0,
        VERDICT_CHANGED: 0,
        VERDICT_INVALID: 0,
    }
    for r in rows:
        verdicts[r["verdict"]] += 1

    return {
        "page_key": page_key,
        # ★ 字段名保持 `base_archive` / `head_archive`（**兼容** MCP 与前端已有
        #   断言），但值是**引用原文**（可能是 `trc:…`）。调用方本来就把它们
        #   当"标识"用，不解析内容；真要看是哪种，读下面的 `base_kind`。
        "base_archive": base_ref,
        "head_archive": head_ref,
        "base_kind": base_parsed.kind,
        "head_kind": head_parsed.kind,
        "verify_version": VERIFY_VERSION,
        "summary": {
            "total": len(rows),
            "truncated": truncated,
            "source": source,
            # 新屏上的四态分布
            "head_states": counts,
            # 转移结论
            **verdicts,
        },
        "rows": rows,
        "limits": _limits(
            base_ready=base_ready,
            head_ready=head_ready,
            truncated=truncated,
            source=source,
            base_is_archive=base_parsed.is_archive,
            head_is_archive=head_parsed.is_archive,
        ),
    }


def _limits(
    *,
    base_ready: bool,
    head_ready: bool,
    truncated: int,
    source: str,
    base_is_archive: bool = True,
    head_is_archive: bool = True,
) -> list[str]:
    """这份结论**不能**被拿去证明什么。

    与 ``services_diff`` 同一个做法：把"本接口做不到什么"随响应一起给出去，
    而不是写在文档里让人自己想起。跳过它就会误以为四态是完整的判断。

    ★ 尤其第一条：本接口只从**旧屏**取定位。新屏新增的元素不在范围内 ——
      而"新屏多了什么"恰恰是改版的另一半。（那一半由元素视图 / diff 负责。）
    """
    out = [
        "只从旧屏取定位；新屏新增的元素不在本次范围内",
        "multi 只报命中个数，不判断命中元素是不是当初那一个"
        "（跨屏没有基准元素可比，做元素配对会给出会撒谎的结论）",
        "服务端在快照的冻结 DOM 上求值：不执行页面脚本，也不判可见性",
        "多段 >> 链（含 internal:control=enter-frame 的跨帧写法）报 invalid，不做跨帧求值",
    ]
    # ★ 虚拟快照（未物化）要说清两件事：它没有候选、也没有标注框。
    #   不说的话"source=both 却只有已保存那几条"会看起来像采集丢了。
    if not base_is_archive and source in (SOURCE_COLLECTED, "both"):
        out.append(
            "旧屏是未物化的 trace 快照，没有候选分区，"
            "所以只验了已保存的定位（collected 那批不参与）"
        )
    if not head_is_archive:
        out.append("新屏是未物化的 trace 快照：能验定位，但它没有标注框，块级差异不适用")
    if not base_ready:
        out.append(f"旧屏读不到 DOM，全部结论都是 invalid（source={source} 的定位未生效）")
    if not head_ready:
        out.append("新屏读不到 DOM，全部结论都是 invalid")
    if truncated:
        out.append(f"定位超过 limit，已截断 {truncated} 条未验证")
    return out


__all__ = [
    "STATE_HIT",
    "STATE_INVALID",
    "STATE_MISS",
    "STATE_MULTI",
    "VALID_SOURCES",
    "VERDICT_CHANGED",
    "VERDICT_INVALID",
    "VERDICT_OK",
    "VERDICT_RECOVERED",
    "VERDICT_REGRESSED",
    "VERIFY_VERSION",
    "collect_locators",
    "verify",
]
