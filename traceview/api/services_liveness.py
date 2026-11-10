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
    locators: list[dict], archive_key: str, *, cache=None
) -> dict:
    """在一份归档上逐条检查已保存的定位。

    返回每个结果的**明细**，不做汇总分数 —— 汇总会掩盖"哪几条坏了"，
    而人需要的是具体条目。
    """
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
        "total": len(locators),
        "counts": counts,
        # ★ 只有前三类是"真的坏了"；unsupported 是"我们判不了"，分开列，
        #   否则一次 DOM 读失败会被读成"页面全改版了"。
        "broken": [
            r for r in rows if r["status"] in (STATUS_GONE, STATUS_AMBIGUOUS, STATUS_MISMATCH)
        ],
        "undetermined": [r for r in rows if r["status"] == STATUS_UNSUPPORTED],
        "ok": [r for r in rows if r["status"] == STATUS_OK],
    }


__all__ = [
    "check_page",
    "STATUS_OK",
    "STATUS_GONE",
    "STATUS_AMBIGUOUS",
    "STATUS_MISMATCH",
    "STATUS_UNSUPPORTED",
]
