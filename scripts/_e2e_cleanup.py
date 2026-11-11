"""E2E 清理：把临时归档**连同它在页面级留下的块与标注**一起收干净。

★ 为什么删除归档不够了
=====================

块与标注搬到 URL 级之后（``pages/{page_key}/``），它们**不属于任何归档**：

- ``DELETE /api/archives/{key}`` 只清掉该归档在 ``boxes`` 里的几何，
  块本身和标注**故意保留**（那是人的判断，不该因为一屏截图没了就消失）；
- 于是每次 E2E 跑完，那个共享 page_key 上都会多几块、几十条 ``outline-1``
  之类的标注，``observed_in`` 为空。

真实数据已经吃过这个亏：``p5756a537652da41`` 上堆了 30 条 ``observed_in=""``
的残留，把后续运行里的"停用项仍描框""失效 selector 被报出来"这些
**位置相关**的断言顶翻了（顺序和数量都变了）。

★ 所以隔离规则要升级：临时归档用**同 URL**（否则验不出跨快照语义），
  那就必须记下跑之前的块/标注快照，跑完按它恢复 —— 不是"删掉我加的"，
  而是"回到我来之前"。前者无法区分"这条是我加的"和"这条本来就有"。

用法：

    from _e2e_cleanup import page_of_archive, snapshot_page, restore_page

    page_key = page_of_archive(key)
    before = snapshot_page(page_key)
    try:
        ...
    finally:
        restore_page(page_key, before)
        call("DELETE", f"/archives/{key}")
"""
from __future__ import annotations

import json
import urllib.request

API = "http://127.0.0.1:9411/api"


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def open_temp_archive(trace_id: int = 7, *, seq: int = 0, phase: str = "after") -> str:
    """物化一份**新的**临时归档，并保证它不是任何已存在的归档。

    ★ 为什么需要这个函数
    ====================

    归档 key 是 `(trace_key, frame_id, seq)` 的哈希，**不含 phase**；
    而各脚本里写的 `(seq, phase)` 组合大多并不存在。
    `resolve_ref` 对不存在的组合会**回退到该 seq 真实的那一帧**，
    于是"创建临时归档"直接撞上了真实归档，后面的 DELETE
    就把它删了 —— 实测 trace 7 的 `1ab734c6c7317cb7`（after@6 真实归档）
    被删两次，那个页面的 10 条标注变成 orphan。

    所以：先记下**当前已有的全部 key**，物化之后比对 ——
    新出现的那一个才是"我这次创建的"。若 key 本就存在（= 撞车），
    换一个 seq 重试，而不是拿它去做实验。
    """
    existing = {a["archive_key"] for a in call("GET", "/archives").get("items") or []}
    # 从调用方给的 seq 开始往上找一个不冲突的
    for probe in range(seq, seq + 40):
        key = call(
            "POST",
            f"/traces/{trace_id}/archives",
            {"frame_id": "frame@main", "seq": probe, "phase": phase},
        )["archive_key"]
        if key not in existing:
            return key
    raise RuntimeError("找不到不冲突的临时归档 seq（试了 40 个）")


def owns_archive(archive_key: str, before_keys: set[str]) -> bool:
    """这个 key 是否**本次新建**的（创建前的快照里没有它）。"""
    return archive_key not in before_keys


def delete_temp_archive(archive_key: str, *, owns: bool) -> None:
    """删掉**这一次运行自己创建的**临时归档。

    ★ 为什么要显式要一个 `owns` 参数，而不是"传了 key 就删"
    ==========================================================

    这个函数存在的唯一理由是给脚本省一行 assert，但它曾经**删掉了真实归档**：
    某次运行里 `1ab734c6c7317cb7`（`/v/list/self/:id` 上唯一的那份、带 6 条
    标注）没了，而它并不是任何脚本创建的 —— 是被人手动归档进来的数据。
    代价是那个页面的块/标注全部变成"别的镜像"，界面看起来像"数据丢了"，
    只能从 trace 7 的 `after@6` 重新物化一份（key 恰好还能复现，属于运气）。

    所以这里强制调用方表明"这个 key 是我这次 POST 出来的"。**不是自己创建的，
    一律拒绝删除** —— 少一次清理远好过一次误删：残留一个临时归档，
    下次跑会看到多一份镜像；误删真实归档，那批人工判断就没了。

    ★ 删除失败**必须抛**，不能只 print。上一版失败时打一行日志就过去了，
      于是临时归档悄悄留在页面树里，把后续脚本的"这份快照有几块"断言顶翻。
    """
    if not owns:
        raise RuntimeError(
            f"拒绝删除 {archive_key}：调用方没有声明它是本次运行创建的。"
            "（这是防误删真实归档的保护，不是可以绕过的检查）"
        )
    call("DELETE", f"/archives/{archive_key}")


def page_of_archive(archive_key: str) -> str:
    """这个归档属于哪个页面。**派生**，不查表（与后端同一套规则）。"""
    tree = call("GET", "/pages/tree")
    for host in tree["hosts"]:
        for pattern in host["patterns"]:
            for archive in pattern["archives"]:
                if archive["archive_key"] == archive_key:
                    return pattern["page_key"]
    raise RuntimeError(f"归档 {archive_key} 不在页面树里（是不是已经删了？）")


def snapshot_page(page_key: str) -> dict:
    """记下页面级的块与标注（**真身**，不带视角）。"""
    regions = call("GET", f"/pages/{page_key}/regions")
    elements = call("GET", f"/pages/{page_key}/elements")
    return {
        "regions": regions.get("regions") or [],
        "locators": elements.get("locators") or [],
    }


def _region_row(region: dict, archive_key: str) -> dict:
    """真身里的一块 → PUT 的一行。

    ★ 只交回 ``archive_key`` **那一份**几何：不是这一屏的框不许由这个脚本代言
      （这正是产品侧 ``box`` 缺省 = 不动几何的同一条约束，清理也要守）。
    """
    row = {
        "id": region["id"],
        "name": region.get("name") or "",
        "kind": region.get("kind") or "block",
        "signature": region.get("signature") or "",
        "sel": region.get("sel") or "",
    }
    box = (region.get("boxes") or {}).get(archive_key)
    if box:
        row["box"] = {k: box[k] for k in ("x", "y", "w", "h")}
    members = region.get("members")
    if members:
        row["members"] = [
            {
                "sel": m.get("sel") or "",
                "tag": m.get("tag") or "",
                **(
                    {
                        "box": {
                            k: (m["boxes"][archive_key])[k]
                            for k in ("x", "y", "w", "h")
                        }
                    }
                    if archive_key in (m.get("boxes") or {})
                    else {}
                ),
            }
            for m in members
        ]
    return row


def restore_page(page_key: str, before: dict, *, archive_key: str = "") -> None:
    """把页面级的块与标注恢复到 ``before``。

    ★ 调用时机：**先删临时归档，再调这个**。

      理由：``DELETE /api/archives/{k}`` 会**级联清掉**该归档在所有块里的
      几何（``prune_archive``），也会把 ``observed_in`` 指向它的标注标成
      ``geometry_unknown``。所以顺序反了的话，刚恢复好的框会被那次删除再抹一遍，
      标注的 ``observed_in`` 也保不住 —— 实测就是这样留下一批 orphan 标注。

    ★ 内部顺序：**先块后标注**。标注有 ``region_id``，块不存在时采集会 404。

    ★ 标注**不做整体替换**：产品没有那个端点（逐条编辑，误删一条不该由
      "这次没传"推出来）。所以这里逐条比对：缺的补回去、多出来的删掉、
      被改过的写回原值。
    """
    # ---- 块（整体替换：必须带全集） ----
    #
    # ★ 顺序：**先块后标注**（见 docstring）。而且不能只在"id 列表不同"时才
    #   恢复：实测踩过 —— 跑之前页面只有 `r-t-left`，脚本改成 `r-t-big` 又删掉，
    #   最后剩下的 id 集合恰好和跑之前一样，于是一次都不 PUT，而旧块
    #   `r-t-left` 早被"整体替换"删了。标注于是落成 orphan（`region_id=""`），
    #   页面看起来根本没恢复。所以**无条件**按 `before` 写一次（幂等）。
    if not archive_key:
        raise RuntimeError("恢复块集合必须给 archive_key（几何只能落在某一份快照上）")

    # ★ 传进来的 archive_key 可能是**刚被删掉的临时归档**。
    #
    #   实测踩到的坑：`e2e_outline` 在 finally 里先 `DELETE /archives/{临时key}`、
    #   再 `restore_page(page_key, before, archive_key=临时key)`。于是恢复时
    #   把一个**已不存在的归档**名写进 `boxes` —— 写成功了，但那份几何永远
    #   读不出来（`view` 里 `box` 恒为 null），块看着"还在、没有框"。
    #   更糟的是它会留在页面上，下一轮脚本因为"同签名的块已存在"而行为错乱。
    #
    #   所以：先确认这个归档还活着；不在了就退回页面现存的任一份快照。
    #   几何本来是"按快照分记"的，退回别的一屏虽然坐标未必逐像素一致，
    #   但比"写进一个不存在的快照"诚实得多 —— 而那正是要避免的。
    alive = {a["archive_key"] for a in call("GET", "/archives").get("items") or []}
    if archive_key not in alive:
        tree = call("GET", "/pages/tree")
        fallback = ""
        for host in tree.get("hosts") or []:
            for pat in host.get("patterns") or []:
                if pat.get("page_key") != page_key:
                    continue
                for arch in pat.get("archives") or []:
                    if arch.get("archive_key") in alive:
                        fallback = arch["archive_key"]
                        break
                if fallback:
                    break
            if fallback:
                break
        if not fallback:
            # 这一页没有任何存活归档：清掉脚本多建的块，然后**继续恢复标注**
            # （标注是页面级的，不该因为没有归档就一起丢掉）。
            print(f"  !! 恢复块时找不到存活归档（{archive_key} 已删），只清理块集合")
            call(
                "PUT",
                f"/pages/{page_key}/regions",
                {"archive_key": archive_key, "viewport": {"w": 2048, "h": 1031},
                 "source": "manual", "regions": []},
            )
            target = []
        else:
            print(f"  恢复块：{archive_key} 已不存在，改用 {fallback}")
            archive_key = fallback
            target = before.get("regions") or []
    else:
        target = before.get("regions") or []
    call(
        "PUT",
        f"/pages/{page_key}/regions",
        {
            "archive_key": archive_key,
            "viewport": {"w": 2048, "h": 1031},
            "source": "manual",
            "regions": [_region_row(r, archive_key) for r in target],
        },
    )

    # ---- 标注 ----
    now = call("GET", f"/pages/{page_key}/elements").get("locators") or []
    want = {l["id"]: l for l in (before.get("locators") or [])}
    have = {l["id"]: l for l in now}

    # ★ 破坏性防护：`before` 里一条标注都没有、而页面上还有 —— 这不是
    #   "本来就没有"，而是**有人拿空状态当了基线**。
    #
    #   真实吃过这个亏：某个脚本中途崩在"已清空、未写回"的窗口里，它保存的
    #   `before` 就是空的；下一个脚本把这份空快照当基线，跑完照样"恢复"成空，
    #   于是 75 条真实标注被一路传着删光，而每一步都打印"已恢复"。
    #
    #   恢复的语义是"回到我来之前"，前提是那份快照**可信**。空快照不可信时
    #   唯一安全的动作是：不删、不写，把话说出来。
    #   ★ 但空快照也可能是**合法**的：这一页本来就没有标注（实测
    #   `p5756a537652da41` 就是）。所以判据不能只看"空不空"，而要看
    #   这些标注**是不是本轮新建的**。
    #
    #   靠什么认：**其 region_id 对应的块在 `before` 里不存在**。
    #   那说明这条标注是跑的过程中跟着一个临时块生出来的，应当删。
    #   反之（块本就存在）说明它们是真实数据，只是上游把
    #   `before` 快照弄成了空 —— 那时候一条都不能删。
    if not want and have:
        before_rids = {r.get("id") for r in (before.get("regions") or [])}
        stray = [
            l for l in have.values()
            if not (l.get("region_id") or "") or (l.get("region_id") or "") not in before_rids
        ]
        keep = len(have) - len(stray)
        print(
            f"  空快照，before 0 条 / 页面 {len(have)} 条："
            f"其中 {len(stray)} 条属于本轮新建的块（删），"
            f"{keep} 条属于已有块（保留）"
        )
        for l in stray:
            call("DELETE", f"/pages/{page_key}/elements/{l['id']}")
        return

    for lid in have:
        if lid not in want:
            call("DELETE", f"/pages/{page_key}/elements/{lid}")

    for lid, loc in want.items():
        cur = have.get(lid)
        if cur is None:
            # 不在了 → 重新采集（按它原来的归属块；块已在上面恢复好）
            rid = loc.get("region_id") or ""
            if rid:
                call(
                    "POST",
                    f"/pages/{page_key}/regions/{rid}/elements",
                    {
                        "archive_key": loc.get("observed_in") or "",
                        "items": [
                            {
                                "selector": loc["selector"],
                                "tag": loc.get("tag") or "",
                                "text": loc.get("text") or "",
                                "local_box": loc.get("local_box"),
                            }
                        ],
                    },
                )
            continue
        # 还在 → 把被改过的人填字段与归属写回原值
        #
        # ★ 归属也要写回：`DELETE /archives` 会把 `observed_in`
        #   指向它的标注标成 orphan（`region_id=""`）。
        #   只恢复 name/desc/note 的话，那些标注会永远卡在
        #   "失去容器"状态 —— 实测每跑一次 e2e_panels 就多 10 条 orphan。
        want_rid = loc.get("region_id") or ""
        if want_rid and (cur.get("region_id") or "") != want_rid:
            # 没有直接改 region_id 的端点，走采集（它会把标注归到那块）
            call(
                "POST",
                f"/pages/{page_key}/regions/{want_rid}/elements",
                {
                    "archive_key": loc.get("observed_in") or "",
                    "items": [
                        {
                            "selector": loc["selector"],
                            "tag": loc.get("tag") or "",
                            "text": loc.get("text") or "",
                            "local_box": loc.get("local_box"),
                        }
                    ],
                },
            )
        patch = {}
        for k in ("name", "desc", "note"):
            if (cur.get(k) or "") != (loc.get(k) or ""):
                patch[k] = loc.get(k) or ""
        if "enabled" in loc and cur.get("enabled") != loc.get("enabled"):
            patch["enabled"] = loc.get("enabled")
        if patch:
            call("PATCH", f"/pages/{page_key}/elements/{lid}", patch)
