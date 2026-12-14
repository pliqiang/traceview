"""URL 级元素标注（``pages/{page_key}/locators.json``，``locators/2``）。

一条标注 = **一个元素怎么被找到** + **它属于哪块区域** + **人的命名/描述**。
它是后续"跨快照对比同一块"的最小可比单位（区域是容器，标注是容器里的东西）。

为什么跟着区域一起搬到 URL 级
=============================

标注的归属是块，块现在属于 URL —— 标注留在归档里就会出现"块在 URL 级、
标注在某次快照里"的错位：同一 URL 的另一份快照打开后看不到任何标注，
而那正是"这块有哪些元素"这个问题的答案。

几何仍然只有浏览器算得出来，所以：
- ``selector`` 是**页面内**去重键（选择器描述文档结构，跨快照是同一个元素）；
- ``local_box`` / ``page_box`` 只对 ``observed_in`` 那份快照有效。

★ ``observed_in`` 不是装饰：它让"这个框来自哪一屏"可回答。别的快照里
这个元素位置未知，接口必须说"未知"，而不是把旧坐标当成当前事实。

采集语义（不变）
================

``POST /regions/{rid}/elements`` 采集一块区域里的元素。前端算好 selector / tag /
text / 局部坐标后提交，后端负责**去重 + 落盘**：

- 去重键 = ``selector``
- 同一 selector 已属于别的块 → 更新它的 ``region_id``（元素会换块）
- 人的命名/描述/是否启用**不被采集覆盖**（采集只补事实）

契约
====
```
GET    /api/pages/{pk}/regions/{rid}/elements   永远 200；没采集过返回空
POST   /api/pages/{pk}/regions/{rid}/elements   追加/更新一批（不删除未见项）
PATCH  /api/pages/{pk}/elements/{lid}           改 name/desc/note/enabled
DELETE /api/pages/{pk}/elements/{lid}
```
没有"整体替换"的保存端点：标注是逐条编辑的，误删一条不该由"这次没传"推出来。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from traceview.api import services_regions
from traceview.api.locks import page_lock
from traceview.store import layout

LOCATORS_VERSION = "locators/2"

#: 旧版（归档级）契约的版本号，只由**兼容端点**回写。
LEGACY_VERSION = "locators/1"

#: 一页里人能挑出来的标注，512 条已经很多了。
MAX_LOCATORS = 512
MAX_PER_COLLECT = 128

#: 一条标注是谁写的。``"ai"`` 是 D2 的扩展方式 —— **只加一个枚举值，
#: 不改语义**：审批状态住在 proposals/1 里（``docs/ai-locator-plan.md`` §10），
#: locator 上只留"来源"，不给它加 ``status``。这样同一个元素被 AI 提过、
#: 又被人改过，也不会有两套状态在打架。
#:
#: ★ 未知 actor 会被静默降级成 ``"human"``（见 :func:`_clean_actor`）。
#:   所以接入新枚举值**必须早于**第一次用它调 ``collect`` ——
#:   否则写出来的标注看起来成功，来源却归错了，而且不报错。
ACTORS = frozenset({"human", "mcp", "http", "migrate", "ai"})

#: AI 提案批准后写到 locator 上的来源字段。它们**不是人填字段**，
#: 不参与 "采集只补事实、不覆盖人填 name/desc/note" 那条规则。
#: 缺省不写（参数全空时不产生这些 key），老数据一行都不用改。
SOURCE_FIELDS = ("proposal_id", "decided_by", "decided_at")


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _locked(page_key: str):
    """本模块所有写路径的统一入口锁。

    ★ 为什么是函数而不是每个函数各写一遍 ``with page_lock(...)``：
      ``locators.json`` 的写入形态是"读整份 → 改 → 整份覆盖"
      （:func:`_write`），所以**锁必须包住整段**。只锁 ``_write`` 等于白锁：
      两个线程各自读到同一份旧数据，然后依次覆盖，最终只剩后写的那个 ——
      而那正是这个锁要解决的问题。

    ★ 为什么放在锁内 ``_write`` 还会调 ``_refresh_page_counts``：
      那个函数会经 ``services_pages.refresh_counts`` 再写一次 ``page.json``。
      它与本函数持的是**同一把** ``page_key`` 锁（``RLock``，同线程可重入），
      所以计数投影与标注文件在同一个临界区里，不会出现"标注写完了、
      计数还是旧的"这个中间态。
    """
    return page_lock(page_key)


def _int(value: Any, what: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad(f"{what} 必须是整数")
    if not minimum <= value <= maximum:
        raise _bad(f"{what} 超出范围 [{minimum}, {maximum}]：{value}")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_actor(actor: str) -> str:
    """规范化写入者。未知值降级成 ``"human"`` —— 与改动前的语义一致。

    ★ 这里**刻意不抛异常**：调用方传错 actor 不该让一次采集失败；但代价
      就是"归错来源且不报错"。所以接入新的合法值（如 ``"ai"``）必须先
      扩展 :data:`ACTORS`，别指望运行时会提醒你。
    """
    return actor if actor in ACTORS else "human"


def _source_fields(
    proposal_id: str = "", decided_by: str = "", decided_at: str = ""
) -> dict:
    """AI 提案的来源三字段，**只在至少给了一个值时**才返回。

    ★ 缺省不写：普通采集（人 / MCP / HTTP）产生的 locator 里根本不该出现
      这三个 key。老数据没有它们，读取路径也不假设它们存在 —— 这就满足
      "老数据（无三字段）读取不报错"，且不用迁移任何历史文件。
    """
    out: dict = {}
    if proposal_id:
        out["proposal_id"] = proposal_id
    if decided_by:
        out["decided_by"] = decided_by
    if decided_at:
        out["decided_at"] = decided_at
    return out


def empty_locators(page_key: str) -> dict:
    return {
        "page_key": page_key,
        "locators_version": LOCATORS_VERSION,
        "saved_at": "",
        "locators": [],
    }


def read_locators(page_key: str) -> dict:
    """读该页的标注。没采集过返回空骨架（**不是 404**）。"""
    path = layout.page_locators(page_key)
    if not path.is_file():
        return empty_locators(page_key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=404, detail=f"页面 {page_key} 的标注数据损坏：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail=f"页面 {page_key} 的标注数据格式非法")
    data["page_key"] = page_key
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
    # ★ 显式标注 `dict[str, Any]`，不要交给 mypy 从字面量推断。
    #   推断出来的值类型是 `str | dict | None`（全部键都是那几种），而下面
    #   `out["from_ai"] = True` 会立刻超出它 —— mypy 报 assignment 错误，
    #   而运行时一切正常。这不是"为了让 mypy 闭嘴"的注解：这个 dict 本来就
    #   要装**多种类型的值**（selector 是 str、local_box 是 dict|None、
    #   from_ai 是 bool），标注正是那个事实。
    out: dict[str, Any] = {
        "selector": sel,
        "tag": tag,
        "text": text,
        "local_box": _clean_local_box(raw.get("local_box"), f"{what}.local_box"),
    }
    # ★ 来源标记（M6 / T6-8）：**只在 `from_ai` 为真时**才写后两个字段。
    #
    #   为什么不无条件写：`locators.json` 里已有 75 条真实数据，给每一条都塞
    #   `"from_ai": false, "ai_suggestion_key": "", "ai_generated_at": ""`
    #   是纯粹的噪音 —— 它会改变**所有**既有标注的磁盘形状，而收益是零
    #   （`False` 和"没有这个键"在读侧完全等价）。所以这里是"缺省即不存在"。
    #
    #   `from_ai` 为假时连 `from_ai` 自己都不写：同一个道理，缺省=人采集的。
    if _flag(raw.get("from_ai")):
        out["from_ai"] = True
        # ★ `ai_suggestion_key` 允许为空：它不是必填的来源凭据，而是"追得回那条
        #   候选"的辅助信息。**不报错**的理由有两条：
        #     ① 前端在"人点了 AI 候选但该候选没有 key"的极端情况下仍应能保存 ——
        #        拒绝保存会让人丢掉一个他明确要的定位，而错的只是溯源粒度；
        #     ② 这个字段的用途是"下次别再为同一元素花钱"（T6-9），判定用的是
        #        `from_ai` + 身份 selector，key 为空不影响那个判定。
        #   所以降级为：为空就不写这个键（不落一个空字符串）。
        key = str(raw.get("ai_suggestion_key") or "").strip()
        if key:
            out["ai_suggestion_key"] = key[:64]
        at = str(raw.get("ai_generated_at") or "").strip()
        if at:
            out["ai_generated_at"] = at[:40]
    return out


def _to_page_box(local: dict | None, region_box: dict) -> dict | None:
    """局部坐标 → 页面坐标。对比时要按页面看，标注时要按区域看，两套都存。

    ★ 只对 ``observed_in`` 那份快照有效。换快照时区域框会变，历史页面坐标
      就是错的 —— 所以读侧必须结合 ``observed_in`` 判断能不能用。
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


def _fingerprint_cache():
    """一次采集共用一份 DOM 树。延迟导入：指纹是增值能力，
    它自身导入失败不该让整个标注模块不可用。"""
    try:
        from traceview.api import services_fingerprint

        return services_fingerprint.TreeCache()
    except Exception:  # noqa: BLE001
        return None


def _compute_fingerprint(cache, archive_key: str, selector: str) -> dict | None:
    """算一条指纹。任何失败都返回 ``None``（= 不写），不抛。

    ★ 指纹拿不到的后果是"这条定位少了自证能力"，而不是"这次采集失败"。
      把增值信息做成硬依赖，会让一个归档目录读不出来就导致整个采集 500。
    """
    if cache is None or not archive_key:
        return None
    try:
        from traceview.api import services_fingerprint

        return services_fingerprint.build(archive_key, selector, cache=cache)
    except Exception:  # noqa: BLE001
        return None


def _fingerprint_weaker(prev: dict | None, new: dict | None) -> bool:
    try:
        from traceview.view import fingerprint as fp

        return fp.is_weaker(prev, new)
    except Exception:  # noqa: BLE001
        # 判不了就当作"不更弱"：宁可让新指纹进来（它有观测时间戳），
        # 也不要因为一个判断函数出错就永久冻结指纹。
        return False


def _region_of(page_key: str, region_id: str) -> dict:
    regions = services_regions.read_regions(page_key)
    hit = next((r for r in regions.get("regions", []) if r.get("id") == region_id), None)
    if hit is None:
        raise HTTPException(status_code=404, detail=f"区域 {region_id} 不存在")
    return hit


def collect(
    page_key: str,
    region_id: str,
    payload: dict,
    *,
    archive_key: str = "",
    actor: str = "human",
    proposal_id: str = "",
    decided_by: str = "",
    decided_at: str = "",
    fallback_note: str = "",
) -> dict:
    """把一批元素采集进某块区域。

    ★ 采集**只补事实**（selector/tag/text/局部坐标），不动人填的 name/desc/note；
    也不删除本次没传的旧标注 —— 那会让"这次只挑了 2 个"变成"删掉其余 30 个"。

    ★ 锁包住**整段「读 → 算 → 写」**（见 :func:`_locked` 的说明），不是只包
    ``_write``。``_region_of`` 放在锁内：它读的是 ``regions.json``，
    而 ``save_regions`` 会同时改那一份 —— 在锁外读等于拿一份可能正在被
    整份覆盖的数据去算页面坐标。

    ``proposal_id`` / ``decided_by`` / ``decided_at`` 是 **AI 提案批准后的来源**，
    一次 merge 对应一个 proposal，所以是 collect 级参数而非 item 级：
    ``kind=multi`` 产生的多个 locator 共享同一来源。三个都为空时完全不写
    （见 :func:`_source_fields`），老数据不变。

    ``fallback_note`` 只用于 AI merge 的兜底块标记（§10.2 的
    ``region_assigned="fallback"``）：**仅当该 locator 的 note 为空时**写入，
    绝不覆盖人填的备注。默认空 → 普通采集一行都不受影响。

    ★ 为什么不复用 ``update_locator`` 来写这个 note：它默认
      ``actor="human"``，会把刚写的 ``actor="ai"`` 覆盖掉；而且"只有 PATCH
      能改人填字段"是本模块契约，merge 不该从侧门绕过去。
    """
    with _locked(page_key):
        return _collect_locked(
            page_key,
            region_id,
            payload,
            archive_key=archive_key,
            actor=actor,
            proposal_id=proposal_id,
            decided_by=decided_by,
            decided_at=decided_at,
            fallback_note=fallback_note,
        )


def _flag(value: Any) -> bool:
    """把"来自 HTTP / 来自 MCP / 来自存储"三种来源的布尔值判成同一个意思。

    ★ 为什么不能直接 ``bool(value)``（M6 复核必修 3）
    ================================================
    ``collect()`` 有**两条**入口，Pydantic 只覆盖了其中一条：

    · HTTP：``routes_pages.post_collect_elements`` 收 ``CollectBody``，
      ``ElementItemBody.from_ai: bool`` 会把 ``"false"`` 强制成 ``False``；
    · MCP：``routes_mcp`` 直接把 dict 交给 service，**不过 Pydantic**。

    于是 ``{"from_ai": "false"}`` 走 MCP 时 ``bool("false")`` 是 **True** ——
    一条人采集的标注会被打上"来自 AI"的假标记，而它看起来完全正常
    （`from_ai: true` 只影响「AI 生成」要不要跳过这个元素）。实测确认过这个
    差异：HTTP 路径得到 ``None``（正确），MCP 路径得到 ``True``（错误）。

    ★ 为什么是"识别真值"而不是"只认 ``value is True``"
    ==================================================
    严格布尔更安全，但会**静默失败**在一种常见情形上：MCP 客户端（以及任何
    手写 JSON 的调用方）传 ``1`` / ``"1"`` / ``"true"`` 时，本意显然是"是"，
    严格判定会把它们全判成否 —— 调用方得到的是一份"成功但没生效"的数据，
    而这正是这类 bug 最难查的形态。

    所以采用**白名单**：只有明确表示"是"的才为真，其余（含 ``"false"``、
    ``"0"``、``"no"``、``"off"``、``""``、``None``、缺键）一律为假。
    判定偏"否"是安全的：假 → 不打标记 → 最坏结果是多花一次 AI 调用；
    判定偏"是"则会给人的资产写下错误的来源。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    if isinstance(value, (int, float)):
        # 只有 1/1.0 算真；0 算假，其余数字（2、-1）不猜，一律当假。
        return value == 1
    return False


def _from_ai_fields(item: dict) -> dict:
    """``_clean_item`` 清出来的来源标记 → 落盘时要写的键。

    ★ 返回**空 dict** 是最常见的情形（人采集的条目）。调用方用 ``**`` 展开，
      空 dict 展开后一个键都不加 —— 所以普通采集的落盘形状与改动前逐字一致，
      既有 75 条真实数据不会被塞进三个空字段。

    ★ 只在这里定义"哪些键算来源标记"，采集的新增/更新两条路径共用它：
      两处各写一份必然有一处漏改，而漏改的表现是"有时候追得回、有时候追不回"。

    ★ ``from_ai`` 的判定必须走 ``_flag`` 而不是真值测试：``_clean_item`` 已经
      用 ``_flag`` 决定过"要不要写"，这里若换个口径，两条路径会在
      ``"false"`` 这种输入上分叉（写进了 ``out`` 却在落盘时被丢掉）。
    """
    if not _flag(item.get("from_ai")):
        return {}
    out = {"from_ai": True}
    key = item.get("ai_suggestion_key")
    if key:
        out["ai_suggestion_key"] = key
    at = item.get("ai_generated_at")
    if at:
        out["ai_generated_at"] = at
    return out


def _collect_locked(
    page_key: str,
    region_id: str,
    payload: dict,
    *,
    archive_key: str = "",
    actor: str = "human",
    proposal_id: str = "",
    decided_by: str = "",
    decided_at: str = "",
    fallback_note: str = "",
) -> dict:
    """``collect`` 的锁内部分。**不要从外部直接调**。

    ``region_id`` 为空串 = **整页采集**（不属于任何块）。

    ★ 为什么允许这种采集：对比页要能"把这一屏的元素收进来，再拿去和另一屏
      比对"，而对比页没有"当前块"这个概念（它是两屏并排，不是在切一块）。
      强求 ``region_id`` 会让那个入口只能去切块页绕一圈，采完再回来 ——
      而那正是现在缺这个功能的原因。
    ★ 归属为空**不影响任何既有语义**：``orphan_regions`` 早就在处理
      ``region_id=""`` 的标注（原块被删时清空），所以"没有容器的标注"
      本来就是合法状态，不是新增的例外。
    """
    whole_page = not (region_id or "").strip()
    if whole_page:
        # 整页采集：没有块可校验，signature 也给空（它标识的是块，不是页面）
        region: dict = {"signature": "", "boxes": {}}
    else:
        region = _region_of(page_key, region_id)

    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise _bad("items 必须是数组")
    if not raw_items:
        raise _bad("items 不能为空")
    if len(raw_items) > MAX_PER_COLLECT:
        raise _bad(f"一次最多采集 {MAX_PER_COLLECT} 个元素（收到 {len(raw_items)}）")

    items = [_clean_item(raw, i) for i, raw in enumerate(raw_items)]

    observed_in = (archive_key or str(payload.get("archive_key") or "")).strip()
    region_box = None
    if observed_in:
        region_box = (region.get("boxes") or {}).get(observed_in)
    if region_box is None:
        # 没给/没这段几何 → 仍可采集，但**不编造页面坐标**
        region_box = {"x": 0, "y": 0, "w": 0, "h": 0}

    current = read_locators(page_key)
    by_sel: dict[str, dict] = {l["selector"]: l for l in current.get("locators", [])}
    before = len(by_sel)
    added = 0

    # 指纹：服务端按 selector 在**这份快照的 DOM** 上算（见 services_fingerprint）。
    # ★ 一次采集共用一个 TreeCache：75 条各建一遍树要 5 秒，共用一份只要 0.1 秒。
    # ★ 算不出来（归档没 DOM / selector 求不了）就**不写**指纹字段，
    #   而不是写一个空指纹 —— 空指纹会在比对时报"所有字段都变了"，
    #   那是在把"没测到"说成"变了"。
    fp_cache = _fingerprint_cache()
    now_iso = _now()
    clean_actor = _clean_actor(actor)
    source = _source_fields(proposal_id, decided_by, decided_at)

    for item in items:
        hit = by_sel.get(item["selector"])
        fp = (
            _compute_fingerprint(fp_cache, observed_in, item["selector"])
            if observed_in
            else None
        )
        if hit is None:
            if len(by_sel) >= MAX_LOCATORS:
                raise _bad(f"标注过多（{MAX_LOCATORS}），先删掉一些再采集")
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
                "observed_in": observed_in,
                "actor": clean_actor,
                "created_at": _now(),
                "updated_at": _now(),
                **({"fingerprint": fp} if fp else {}),
                **source,
                **({"note": fallback_note} if fallback_note else {}),
                # ★ 来源标记（M6 / T6-8）：`from_ai` 为假时**一个键都不写**，
                #   普通采集落盘的数据形状与改动前逐字一致。
                **_from_ai_fields(item),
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
        if observed_in:
            hit["observed_in"] = observed_in
        # ★ 已存在的那条也要吃来源标记：AI 候选采纳的元素可能**此前已被人采过**
        #   （同 selector），那这次是更新而非新增。只在新增分支写的话，
        #   `from_ai` 就永远追不上"先采集、后采纳 AI"这个很常见的顺序。
        #
        # ★ 只增不减：`from_ai` 为假时**不动**已有的标记。人重新采集一遍不该
        #   抹掉"这条曾是 AI 采纳的"这条事实 —— 抹掉之后「AI 生成」会为同一个
        #   元素再花一次钱（T6-9 的过滤正是靠它）。
        hit.update(_from_ai_fields(item))
        # 指纹：只有**不更弱**时才覆盖。
        # ★ 采到一半异步没渲染完（文本空、class 少）时算出的指纹信息更少，
        #   拿它覆盖等于主动丢信息；保留旧的让它显式"对不上"，人还能看见
        #   原来的判断依据。（判定见 view/fingerprint.is_weaker）
        if fp and not _fingerprint_weaker(hit.get("fingerprint"), fp):
            hit["fingerprint"] = fp
            hit.setdefault("fingerprint_at", {})[observed_in or "-"] = now_iso
        # 来源字段同样要落到"已存在"的标注上：AI 批准的 selector 可能此前
        # 已被人标过，那这次 merge 是更新而非新增 —— 若只在新分支写，
        # proposal_id 就对不上，审批人查不到这条 locator 是哪次批准产生的。
        #
        # ★ 只在 ``source`` 非空（= 这是一次 AI 提案 merge）时才动 ``actor``：
        #   普通采集里"人标过的 selector 又被 MCP 采集一次"原本**不改** actor，
        #   这个语义必须保住，不能借 P1 顺手改掉。
        if source:
            hit.update(source)
            hit["actor"] = clean_actor
            # 兜底块标记只补空 note：人已经写过备注就别动它
            if fallback_note and not hit.get("note"):
                hit["note"] = fallback_note
        hit["updated_at"] = _now()

    data = {
        "page_key": page_key,
        "locators_version": LOCATORS_VERSION,
        "saved_at": _now(),
        "locators": list(by_sel.values()),
    }
    _write(data, layout.page_locators(page_key))
    return {
        "added": added,
        "updated": len(items) - added,
        "total": len(by_sel),
        "before": before,
        **data,
    }


def update_locator(page_key: str, locator_id: str, payload: dict, *, actor: str = "human") -> dict:
    """改一条标注的人填字段（name / desc / note / enabled）。"""
    with _locked(page_key):
        return _update_locator_locked(page_key, locator_id, payload, actor=actor)


def _update_locator_locked(
    page_key: str, locator_id: str, payload: dict, *, actor: str = "human"
) -> dict:
    data = read_locators(page_key)
    hit = next((l for l in data["locators"] if l.get("id") == locator_id), None)
    if hit is None:
        raise HTTPException(status_code=404, detail=f"标注 {locator_id} 不存在")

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
    if "template" in payload:
        # ★ 模板是**人确认的资产**，和 name/desc/note 同一类字段：
        #   只有 PATCH 能改，采集（collect）不许碰。传 null = 清除。
        # ★ 校验已在 routes_pages.TemplateBody 做完（占位符唯一、枚举、长度），
        #   这里只做形状兜底：读旧文件时可能遇到手工写坏的数据。
        tpl = payload.get("template")
        if tpl is None:
            hit.pop("template", None)
        elif isinstance(tpl, dict):
            hit["template"] = tpl
        else:
            raise _bad("template 必须是对象或 null")
    hit["updated_at"] = _now()
    hit["actor"] = actor if actor in ACTORS else "human"

    data["saved_at"] = _now()
    _write(data, layout.page_locators(page_key))
    return data


def delete_locator(page_key: str, locator_id: str) -> dict:
    with _locked(page_key):
        data = read_locators(page_key)
        left = [l for l in data["locators"] if l.get("id") != locator_id]
        if len(left) == len(data["locators"]):
            raise HTTPException(status_code=404, detail=f"标注 {locator_id} 不存在")
        data["locators"] = left
        data["saved_at"] = _now()
        _write(data, layout.page_locators(page_key))
        return data


def orphan_regions(page_key: str, region_ids: list[str]) -> int:
    """块被删掉后，把归属它的标注**标成失去容器**，而不是删掉。

    ★ 为什么不是级联删除（我原先的计划）：
      标注是"人挑出来的判断依据" —— 一个 selector、一个人起的名字、
      一条"这是登录按钮"的备注。块只是它的容器。删掉容器就把判断一起
      删掉，是不可逆的信息损失；而"这条标注的容器没了"本身是一个
      能表达、也能修复的状态（下次标注时重新归块即可）。

      反过来，静默保留也不对：``region_id`` 指向一个不存在的块，读侧
      会把它当"属于某块"然后查不到块。所以显式打 ``orphaned`` 标记，
      并把 ``region_id`` 清空。

    返回被标记了几条 —— 调用方必须把它说出来，否则"只是改了个块"的
    操作会悄悄改变几十条标注的归属。
    """
    if not region_ids:
        return 0
    with _locked(page_key):
        gone = set(region_ids)
        data = read_locators(page_key)
        touched = 0
        for loc in data.get("locators") or []:
            if loc.get("region_id") in gone:
                loc["region_id"] = ""
                loc["orphaned"] = True
                loc["orphaned_from"] = sorted(gone)
                loc["updated_at"] = _now()
                touched += 1
        if touched:
            data["saved_at"] = _now()
            _write(data, layout.page_locators(page_key))
        return touched


def drop_archive_geometry(page_key: str, archive_key: str) -> int:
    """归档被删 → 几何随快照一起消失，但名称与 selector 保留。

    保留的理由：人起的名字是**判断**，不因为某一屏截图没了就失效。
    清掉 ``observed_in`` 并置 ``geometry_unknown``，让读侧知道"框是哪一屏的已经不知道了"。
    """
    with _locked(page_key):
        data = read_locators(page_key)
        touched = 0
        for loc in data["locators"]:
            if loc.get("observed_in") == archive_key:
                loc["observed_in"] = ""
                loc["local_box"] = None
                loc["page_box"] = None
                loc["geometry_unknown"] = True
                touched += 1
        if touched:
            data["saved_at"] = _now()
            _write(data, layout.page_locators(page_key))
        return touched


# ---------------------------------------------------------------------------
# 旧格式（``locators/1``，归档级）：只读，等迁移
# ---------------------------------------------------------------------------


def read_legacy(archive_key: str) -> dict | None:
    path = layout.archive_legacy_locators(archive_key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write(data: dict, path) -> None:
    """原子写：临时文件 + os.replace（同 services_regions）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    _refresh_page_counts(data.get("page_key"))


def _refresh_page_counts(page_key: str | None) -> None:
    """标注变了就重算 ``page.json`` 里的计数投影。

    ★ 为什么必须做：左树的「N 条」读的是 ``page.json.locator_count``，
      而它是**投影**。删了 75 条标注却不重算，树上就继续写着 75 ——
      一个说得比事实多的数字，比没有更糟（用户会以为没删掉、再删一遍）。

    ★ 为什么放这里（写入的唯一出口）而不是每个调用方各调一次：
      `collect` / `delete_locator` / `orphan_regions` / `drop_archive_geometry`
      都会改条数，漏一处就出现一个新的假数字。

    ★ 延迟导入：`services_pages` 反过来要读 locators，模块级导入会成环。
    """
    if not page_key:
        return
    try:
        from traceview.api import services_pages

        services_pages.refresh_counts(str(page_key))
    except Exception:  # noqa: BLE001
        # 计数只是投影：重算失败不该让"写入标注"这件事失败
        pass


__all__ = [
    "LOCATORS_VERSION",
    "LEGACY_VERSION",
    "empty_locators",
    "read_locators",
    "collect",
    "update_locator",
    "delete_locator",
    "orphan_regions",
    "drop_archive_geometry",
    "read_legacy",
]
