"""失效检测：拿一批**已保存**的定位，在一份快照上问"它们还指得准吗"。

为什么这是 ③ 的第一步、而且它自己就有价值
==========================================

现在的情况是：定位存下来之后，**没有任何地方会告诉你它坏了**。
页面改版 → 定位失效 → 直到某个自动化脚本跑到那一步才发现，而那时
现场已经过去了（归档是历史快照，不是活页面）。

检测能独立成立：光是有个地方说
「你这 75 条里有 6 条在新快照上匹配不到了，另有 4 条匹配到了但指的不是
同一个元素」，就已经比"完全不知道"强。修复（自动找候选）是下一步，
而且**必须**建立在检测可信的基础上。

三种"坏了"，必须分开报
======================

- ``gone``：这一屏里找不到这个元素。
- ``ambiguous``：匹配到多个 —— 指哪一个是猜的，**不能**当成功。
- ``mismatch``：匹配到了、但属性指纹对不上 —— 这是最危险的一种，
  因为它**不报错**。实测本仓库 75 条标注在另一个路由上求值，
  33 条"命中"，其中 4 条其实指向了别的元素。
- ``unsupported``：我们没能力判断（归档没 DOM / selector 求不了）。
  ★ 这个必须单独存在。把"没能力判"混进"没找到"，会让一次工具故障
    看起来像一次页面改版。

为什么"几何"不参与判定
======================

位置随内容变（多一行、换一屏），拿位置判"还是不是同一个元素"会把
正常的布局变化全部报成失效。几何另有 ``boxes`` 按归档分记，各管各的。
"""
from __future__ import annotations

from traceview.api import services_fingerprint
from traceview.view import fingerprint as fp

#: 一条定位的检测结论。
STATUS_GONE = "gone"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_MISMATCH = "mismatch"
STATUS_UNSUPPORTED = "unsupported"
STATUS_OK = "ok"


def check_page(
    locators: list[dict], archive_key: str, *, region_id: str = "", cache=None
) -> dict:
    """在一份归档上逐条检查已保存的定位。

    返回每个结果的**明细**，不做汇总分数 —— 汇总会掩盖"哪几条坏了"，
    而人需要的是具体条目。

    ★ ``region_id`` 给了就只查这块（界面默认就是这么调的）：面板是块尺度的，
      结论也必须是块尺度的 —— 上一版面板标题写「定位 7」、横幅写「全部 75 条
      都还能对上」，用户的第一反应是"我哪来的 75 条"。采集在切块内，
      验证也在切块内，尺度必须一致。

    ★ 不传 ``region_id`` 仍然是整页检查（MCP / 巡检用），响应里的 ``scope``
      会明说是哪一种 —— 两种尺度不许长得一样。
    """
    total_all = len(locators)
    if region_id:
        locators = [l for l in locators if str(l.get("region_id") or "") == region_id]
    tree = cache or services_fingerprint.TreeCache()
    rows: list[dict] = []
    counts = {
        STATUS_OK: 0,
        STATUS_GONE: 0,
        STATUS_AMBIGUOUS: 0,
        STATUS_MISMATCH: 0,
        STATUS_UNSUPPORTED: 0,
    }

    for loc in locators:
        # -------------------------------------------------------------------
        # 模板定位（附加层）：按 syntax 分两档，绝不冒充 ok，也不算 broken。
        #
        # ★ 为什么按 ``syntax`` 而不是按 ``variable.kind`` 分档：能不能在服务端
        #   求值取决于「集合选择器是 CSS 还是 XPath」（dom_match 只支持 CSS），
        #   与变量是从文本还是属性取值无关。按 kind 分会把「CSS 表达式 + 文本
        #   变量」这种可判的情形误报成 unsupported，那是编出来的无能。
        #
        # ★ 为什么只给两种结论：模板代表**一组**元素，服务端没有浏览器那套
        #   「绑定取值 → 逐实例过滤」的 JS 逻辑，无法回答「每个实例取到的值」。
        #   它能诚实回答的只有「集合选择器在这份快照里还在不在」。变量取值必须
        #   在详情列的集合探针上现验 —— 这句话要出现在 why 里，不能省。
        # -------------------------------------------------------------------
        tpl = loc.get("template")
        if isinstance(tpl, dict):
            base = str(tpl.get("base") or "").strip()
            syntax = str(tpl.get("syntax") or "")
            why_var = "变量取值需在详情列的集合探针上现验"
            if syntax == "xpath":
                counts[STATUS_UNSUPPORTED] += 1
                rows.append(
                    {
                        "id": loc.get("id", ""),
                        "selector": str(loc.get("selector") or ""),
                        "status": STATUS_UNSUPPORTED,
                        "why": f"模板是 XPath（服务端无 XPath 求值器）；{why_var}",
                    }
                )
                continue
            if syntax == "css" and base:
                status, nodes = tree.resolve(archive_key, base)
                if status in ("hit", "multi"):
                    counts[STATUS_UNSUPPORTED] += 1
                    rows.append(
                        {
                            "id": loc.get("id", ""),
                            "selector": str(loc.get("selector") or ""),
                            "status": STATUS_UNSUPPORTED,
                            "hits": len(nodes),
                            "why": f"集合选择器命中 {len(nodes)} 个；{why_var}",
                        }
                    )
                    continue
                if status == "miss":
                    counts[STATUS_GONE] += 1
                    rows.append(
                        {
                            "id": loc.get("id", ""),
                            "selector": str(loc.get("selector") or ""),
                            "status": STATUS_GONE,
                            "why": "集合选择器在这一屏里一个也没命中（这一族元素可能整个消失了）",
                        }
                    )
                    continue
                # unsupported：DOM 读不到 —— 与"元素消失"分开报
                counts[STATUS_UNSUPPORTED] += 1
                rows.append(
                    {
                        "id": loc.get("id", ""),
                        "selector": str(loc.get("selector") or ""),
                        "status": STATUS_UNSUPPORTED,
                        "why": "这份快照读不到 DOM，无法检查集合选择器",
                    }
                )
                continue
            # 形状不合法（缺 base / syntax 未知）：如实说"判不了"
            counts[STATUS_UNSUPPORTED] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": str(loc.get("selector") or ""),
                    "status": STATUS_UNSUPPORTED,
                    "why": "模板数据不完整（缺 base 或 syntax 未知）；请在详情列重新保存",
                }
            )
            continue

        selector = str(loc.get("selector") or "").strip()
        status, nodes = tree.resolve(archive_key, selector) if selector else ("unsupported", [])

        if status == "unsupported":
            counts[STATUS_UNSUPPORTED] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": selector,
                    "status": STATUS_UNSUPPORTED,
                    "why": "这份快照读不到 DOM，或这个 selector 求不了",
                }
            )
            continue
        if status == "miss":
            counts[STATUS_GONE] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": selector,
                    "status": STATUS_GONE,
                    "why": "这一屏里找不到这个元素",
                }
            )
            continue
        if status == "multi":
            counts[STATUS_AMBIGUOUS] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": selector,
                    "status": STATUS_AMBIGUOUS,
                    "hits": len(nodes),
                    "why": f"匹配到 {len(nodes)} 个元素，指哪一个是猜的",
                }
            )
            continue

        # 恰好命中一个 → 用指纹判"是不是同一个"
        stored = loc.get("fingerprint")
        current = fp.fingerprint_of(nodes[0])
        if not stored:
            # 没存指纹 = 无从自证。**不能**报 ok：那等于用"没检查"冒充"检查通过"。
            counts[STATUS_UNSUPPORTED] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": selector,
                    "status": STATUS_UNSUPPORTED,
                    "why": "这条没有存指纹（locators/2 无 fingerprint 字段），无从判断是否还是同一个元素",
                }
            )
            continue

        diff = fp.compare(stored, current)
        if diff.status == "same":
            counts[STATUS_OK] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": selector,
                    "status": STATUS_OK,
                    "why": "各字段一致",
                }
            )
        else:
            counts[STATUS_MISMATCH] += 1
            rows.append(
                {
                    "id": loc.get("id", ""),
                    "selector": selector,
                    "status": STATUS_MISMATCH,
                    "fields": diff.fields,
                    "why": diff.why,
                }
            )

    return {
        "archive_key": archive_key,
        # 尺度必须自报：块检查与整页检查的数字长得一样，混了就成了假指标
        "scope": "region" if region_id else "page",
        "region_id": region_id,
        "total": len(locators),
        # 整页一共多少条（块检查时用来说明"这只是其中一段"；整页检查时 == total）
        "page_total": total_all,
        "counts": counts,
        # ★ 只有前三类是"真的坏了"；unsupported 是"我们判不了"，分开列，
        #   否则一次 DOM 读失败会被读成"页面全改版了"。
        "broken": [
            r for r in rows if r["status"] in (STATUS_GONE, STATUS_AMBIGUOUS, STATUS_MISMATCH)
        ],
        "undetermined": [r for r in rows if r["status"] == STATUS_UNSUPPORTED],
        "ok": [r for r in rows if r["status"] == STATUS_OK],
    }


def backfill_fingerprints(page_key: str, archive_key: str, *, cache=None) -> dict:
    """给**没有指纹**的老标注补算指纹（在指定归档上）。

    为什么必须有这一步
    ==================

    指纹是这一版才加的能力，已存的标注全部没有 ``fingerprint`` 字段。
    没有补算的话，它们会在检测里永远停在 ``unsupported`` —— 也就是
    "新功能上了，但你的历史数据一条都用不上"。实测：迁移过来的 75 条
    标注，补算前 ``unsupported 75``，补算后同快照 ``ok 75``。

    三条硬约束
    ==========

    1. **只补空的**。已有指纹的条目不碰 —— 那是当时那份快照上的观测，
       现在补算出来的可能来自另一份快照（页面已经变了），覆盖等于篡改
       历史判断依据。
    2. **只算唯一命中的**。``multi`` 时挑哪个都是猜的，写进去的指纹会
       成为"一个错误元素的权威描述"，比没有更糟。
    3. **算不出来就留空**，并**如实回报**多少条没补上。返回体里
       ``still_missing`` 必须能让人看出"补完了没有"。

    返回明细而不是一个数字：调用方要能说出"哪几条为什么没补上"。
    """
    from traceview.api import services_fingerprint, services_locators

    tree = cache or services_fingerprint.TreeCache()
    data = services_locators.read_locators(page_key)
    locators = data.get("locators") or []

    filled = 0
    already = 0
    skipped: list[dict] = []
    now = services_locators._now()  # noqa: SLF001 —— 同一个模块族的写盘时间戳

    for loc in locators:
        if loc.get("fingerprint"):
            already += 1
            continue
        # ★ 模板代表**一组**元素，没有"单一指纹"这回事。取第一个命中节点写进去，
        #   等于给一个集合颁发一个错误元素的权威描述 —— 比没有更糟。
        if isinstance(loc.get("template"), dict):
            skipped.append({"id": loc.get("id", ""), "why": "模板定位是一组元素，不写单一指纹"})
            continue
        selector = str(loc.get("selector") or "").strip()
        if not selector:
            skipped.append({"id": loc.get("id", ""), "why": "没有 selector"})
            continue

        status, nodes = tree.resolve(archive_key, selector)
        if status == "hit" and nodes:
            loc["fingerprint"] = fp.fingerprint_of(nodes[0])
            loc.setdefault("fingerprint_at", {})[archive_key] = now
            filled += 1
        elif status == "multi":
            # 挑哪个都是猜的 → 宁可不写
            skipped.append(
                {
                    "id": loc.get("id", ""),
                    "why": f"匹配到 {len(nodes)} 个元素，无法确定是哪个，不写指纹",
                }
            )
        elif status == "miss":
            skipped.append({"id": loc.get("id", ""), "why": "这份快照里找不到这个元素"})
        else:
            skipped.append({"id": loc.get("id", ""), "why": "这份快照读不到 DOM"})

    if filled:
        data["saved_at"] = now
        services_locators._write(  # noqa: SLF001
            data, services_locators.layout.page_locators(page_key)
        )

    still_missing = sum(1 for loc in locators if not loc.get("fingerprint"))
    return {
        "archive_key": archive_key,
        "total": len(locators),
        "filled": filled,
        "already_had": already,
        "skipped": skipped,
        # ★ 必须报"还剩几条没有"：只报 filled 会让人以为全补上了。
        "still_missing": still_missing,
        "written": bool(filled),
    }



__all__ = [
    "check_page",
    "backfill_fingerprints",
    "STATUS_OK",
    "STATUS_GONE",
    "STATUS_AMBIGUOUS",
    "STATUS_MISMATCH",
    "STATUS_UNSUPPORTED",
]
