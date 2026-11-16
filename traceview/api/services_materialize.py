"""DOM 页面归档：把快照**完全物化**成独立副本，并按 URL 聚合成目录树。

为什么需要它
============

``/api/traces/{id}/html`` 每次都要回原始 zip 里读资源；trace 一旦删除，
那份"页面长什么样"就永久消失。归档的用途是**留基准**，所以它必须自包含：
HTML 里不再引用 ``/api/resources/{trace_key}/…``，资源字节被复制进归档目录。

与旧系统（``V2/plugins/archive/materialize.py``）的差异
=====================================================

1. **不建表**：旧系统为此加了 ``page_snapshot_archives``（20 列 + 指向
   ``page_registry`` 的外键）。这里 ``trace_key`` 本身就是内容哈希，归档
   同构于它即可：``archives/{archive_key}/`` + ``manifest.json``。
   列表 = 扫目录，删除 = rmtree。
2. **页面身份从 URL 推导**（host + 归一化路径），不引入 ``page_registry``
   实体表。左栏树的节点**由归档产生**：有归档才有节点，不会出现空壳页面。
3. **只复制被引用的资源**：整包镜像会把与这一屏无关的几百个资源一起搬走。

落盘结构::

    archives/{archive_key}/
    ├── page.html       资源 URL 已改写为 /api/archives/{key}/resources/{sha1}
    ├── view.json.gz    冻结视图（与 /view 完全同形）
    ├── manifest.json   页面身份 + 来源指针 + 计数 + 版本
    └── resources/{sha1}

原子性（顺序不能换）::

    清 partial → 建 partial → 复制资源 → 写三件 → os.rename
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from traceview.api import (
    serializers,
    services,
    services_candidates_store,
    services_html,
    services_locators,
    services_pages,
    services_regions,
)
from traceview.model import NotFound
from traceview.parse.network import split_page_url
from traceview.parse.zip_reader import read_resource
from traceview.store import index_db, layout, reader

#: archive_key 取 sha256 前 16 位（64 bit）。**内容寻址**，不是随机 id：
#: 同一 (trace_key, frame_id, seq) 永远得到同一个 key，重复归档天然幂等。
_ARCHIVE_KEY_LEN = 16

#: 渲染器产物版本。渲染逻辑一变，旧归档就不再等价于"今天的渲染器会产出什么"。
#: 写进 manifest 是为了将来能判断"要不要重物化"，而不是让人去猜。
RENDER_VERSION = "rebuild/1"

#: 资源名安全白名单。★ 必须校验：``sha1`` 来自**被测页面产生的 HTML**，
#: 恶意 trace 可以把 ``../../etc/passwd`` 写进 src，直接拼路径就是目录穿越。
#: **必须以字母数字开头** —— ``[A-Za-z0-9._-]`` 会放行 ``..``，而那正是穿越原语。
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def archive_key_for(trace_key: str, frame_id: str, seq: int, phase: str = "") -> str:
    """归档 key。

    ★ 基础形式**不含 phase**，历史上就是这样，而且现存的归档全都按这个算法
      落了盘 —— 改掉它等于让所有已归档的数据失联。所以基础形式保持原样。

    ★ 但「基础 key」并**不唯一**：同一 (trace, frame, seq) 有 ``before`` 和
      ``after`` 两份快照，它们会算出同一个 key。后果不是"命名不好看"，而是
      **后一份静默覆盖前一份**，删除其中任一份就等于两份都没了 ——
      实测把 trace 7 的 after@6（`1ab734c6c7317cb7`，真实归档）覆盖并删除过。

      所以真正的唯一化放在 :func:`materialize` 里：先算基础 key，若它已被
      另一相位占用，就用带 phase 的 key。见 ``_key_for_ref``。
    """
    raw = f"{trace_key}|{frame_id}|{seq}".encode()
    return hashlib.sha256(raw).hexdigest()[:_ARCHIVE_KEY_LEN]


def archive_key_for_phase(trace_key: str, frame_id: str, seq: int, phase: str) -> str:
    """带相位的归档 key（只在基础 key 撞车时用）。

    ★ 单独一个函数而不是给 ``archive_key_for`` 加参数了事：两者是**不同的
      地址空间**，混在一起会让"这个 key 是怎么来的"无法回答。
    """
    raw = f"{trace_key}|{frame_id}|{seq}|{phase}".encode()
    return hashlib.sha256(raw).hexdigest()[:_ARCHIVE_KEY_LEN]


def _key_for_ref(trace_key: str, ref) -> str:
    """给一份快照挑 key，必要时用带相位的形式避开撞车。

    ★ 三种情况，必须分开处理（这是"顺手改成带 phase"会踩的坑）：

    1. 基础 key **没有**归档 → 用它。保持与历史一致，新数据也走老地址。
    2. 基础 key 有归档，且 manifest 记录的相位/seq **与本次相同** → 用它
       （幂等：同一份快照重复物化得到同一个 key，不重复占盘）。
    3. 基础 key 有归档，但它是**另一份**快照（相位不同）→ 用带相位的 key，
       绝不覆盖。这一支就是上面说的那个真实数据损失。
    """
    base = archive_key_for(trace_key, ref.frame_id, ref.seq)
    existing = _read_manifest(base)
    if existing is None:
        return base
    # ★ `source_seq` 可能是 **0**（主帧第一屏），不能用 `or -1` 兜底：
    #   0 or -1 == -1，于是"同一个 seq"被判成"不同"，幂等分支永远进不来 ——
    #   实测后果是同一份快照每物化一次就多一个带相位的归档（`test_materialize_is_idempotent`）。
    stored_seq = existing.get("source_seq")
    same = (
        str(existing.get("source_phase") or "") == str(ref.phase or "")
        and stored_seq is not None
        and int(stored_seq) == int(ref.seq)
        and str(existing.get("source_frame_id") or "") == str(ref.frame_id)
    )
    if same:
        return base
    # 撞车：换到带相位的地址（同样幂等）
    return archive_key_for_phase(trace_key, ref.frame_id, ref.seq, str(ref.phase or ""))


# ---------------------------------------------------------------------------
# 候选（选择弹框的数据源）
# ---------------------------------------------------------------------------


def snapshot_candidates() -> dict:
    """跨全部 trace 的可归档快照，按 `trace → action` 分组。

    分组放在服务端做，是因为弹框的呈现形态（按 trace 折叠、每个 action 带
    可用相位）是**契约**：前端或 MCP 复用同一份分组，不必各自再写一遍。
    每个 action 下把 ``before/input/after`` 合成一条（``phases`` 列出可用的），
    而不是三条并列 —— 否则同一操作会占三行，选起来更慢。
    """
    rows = index_db.list_snapshot_candidates()

    traces: dict[int, dict] = {}
    groups: dict[tuple[int, str], dict] = {}

    for row in rows:
        trace_id = int(row["trace_id"])
        host, pattern = split_page_url(row.get("page_url") or "")

        trace = traces.get(trace_id)
        if trace is None:
            trace = {
                "trace_id": trace_id,
                "trace_key": row["trace_key"],
                "original_name": row["original_name"],
                "actions": [],
            }
            traces[trace_id] = trace

        # 同 call 的多相位合成一条；call 为空时用 (frame,seq) 当身份，
        # 这类快照没有对应 action，仍然可以归档（用户可能就想看那一帧）。
        call_id = row.get("call_id") or ""
        key = (trace_id, call_id or f"{row['frame_id']}#{row['seq']}")
        group = groups.get(key)
        if group is None:
            group = {
                "action_key": call_id,
                "frame_id": row["frame_id"],
                "seq": int(row["seq"]),
                "method": row.get("method") or row.get("action_class") or "",
                "selector": row.get("selector") or "",
                "seq_no": row.get("seq_no"),
                "error": row.get("action_error"),
                "page_url": row.get("page_url") or "",
                "host": host,
                "path_pattern": pattern,
                "phases": [],
                "phase_seqs": {},
            }
            groups[key] = group
            trace["actions"].append(group)

        phase = row.get("phase") or ""
        if phase and phase not in group["phases"]:
            group["phases"].append(phase)
            group["phase_seqs"][phase] = int(row["seq"])
        # 让"最深一帧"作为默认 seq：同一 action 的 after 往往在更大 seq
        if int(row["seq"]) >= int(group["seq"]):
            group["seq"] = int(row["seq"])

    for trace in traces.values():
        trace["actions"].sort(key=lambda a: (a.get("seq_no") is None, a.get("seq_no") or 0))
        trace["action_count"] = len(trace["actions"])

    ordered = sorted(traces.values(), key=lambda t: -t["trace_id"])
    return {
        "trace_count": len(ordered),
        "action_count": sum(t["action_count"] for t in ordered),
        "traces": ordered,
    }


# ---------------------------------------------------------------------------
# 物化
# ---------------------------------------------------------------------------


def materialize(
    trace_id: int,
    *,
    frame_id: str = "",
    seq: int = -1,
    action_key: str = "",
    phase: str = "after",
    label: str = "",
) -> dict:
    """把一份快照完全物化。返回 manifest（含 ``archive_key`` 与页面身份）。

    快照定位复用 :func:`services.resolve_ref` 的**同一条**三入口策略
    （显式 frame+seq → action+phase → 主帧最后一个 after），与 ``/html``、
    ``/view`` 完全一致：归档必须就是"你在页面上看到的那一屏"。
    """
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]

    frames = index_db.list_frames(trace_id)
    action = index_db.get_action(trace_id, action_key) if action_key else None
    if action_key and action is None:
        raise NotFound(f"action {action_key} 不存在")

    ref = services.resolve_ref(trace_id, frames, frame_id, seq, action, phase)
    # 没显式给 action 时，用 ref 的 call_id 反查 —— **页面身份必须来自 action**。
    # ``frames.url`` 只存"该帧首个非空 URL"，同一帧 goto 到别的页面后它仍是旧值；
    # 拿它当页面身份，整份 trace 的所有快照都会被归到第一页。
    if action is None and ref.call_id:
        action = index_db.get_action(trace_id, ref.call_id)
    archive_key = _key_for_ref(trace_key, ref)

    # 幂等：已归档过就返回既有 manifest（不重算、不重复占盘）
    existing = _read_manifest(archive_key)
    if existing is not None:
        return existing

    # 1) 渲染 HTML —— 与 /html 端点同一函数，保证"归档 = 看到的那一屏"
    html = services_html.build_html(
        trace_id=trace_id, ref=ref, include_children=True, inline_css=True
    )

    # 2) 冻结视图 —— 与 /view 同一份序列化，前端复用同一个 View 类型
    view = services.build_view(
        trace_id=trace_id,
        ref=ref,
        frames=frames,
        action=action,
        mode="full",
        include_children=True,
    )
    view_dict = serializers.view_to_dict(view)

    page_url = ((action or {}).get("page_url") or "").strip() or _frame_url(
        frames, ref.frame_id
    )
    host, path_pattern = split_page_url(page_url)

    resource_names = _referenced_resources(html, trace_key)
    rewritten = _rewrite_resource_urls(html, trace_key, archive_key)

    partial = _stage(archive_key)
    try:
        copied, missing = _copy_resources_into(partial, trace_key, resource_names)

        manifest = {
            "archive_key": archive_key,
            "label": label or _default_label(trace, ref),
            "page_url": page_url,
            "host": host,
            "path_pattern": path_pattern,
            "source_trace_key": trace_key,
            "source_trace_id": trace_id,
            "source_original_name": trace.get("original_name") or "",
            "source_frame_id": ref.frame_id,
            "source_seq": ref.seq,
            "source_phase": ref.phase,
            "source_action_key": (action or {}).get("action_key") or action_key,
            "viewport_w": (view_dict.get("viewport") or {}).get("w"),
            "viewport_h": (view_dict.get("viewport") or {}).get("h"),
            "element_count": view_dict.get("total_elements")
            or len(view_dict.get("elements") or []),
            "html_bytes": len(rewritten.encode("utf-8")),
            "resource_count": copied,
            "resource_total": len(resource_names),
            "missing_resources": missing,
            "missing_resource_count": len(missing),
            "render_version": RENDER_VERSION,
            "created_at": _now_iso(),
        }

        (partial / "page.html").write_text(rewritten, encoding="utf-8")
        with gzip.open(partial / "view.json.gz", "wt", encoding="utf-8") as fh:
            fh.write(json.dumps(view_dict, ensure_ascii=False))
        (partial / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        _commit(archive_key, partial)
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise

    # 归档物化完成 → 顺手把这页的身份建立起来（幂等）。
    # ★ 放在 _commit 之后：目录已 rename，页面指向的是一份真实存在的归档。
    #   不放在之前 —— 物化失败会留一个指向不存在快照的页面节点。
    services_pages.ensure_meta(services_pages.archive_page_key(manifest), host, path_pattern)

    return manifest


# ---------------------------------------------------------------------------
# 暂存 / 提交
# ---------------------------------------------------------------------------


def _stage(archive_key: str) -> Path:
    layout.archives_root().mkdir(parents=True, exist_ok=True)
    partial = layout.archive_partial_dir(archive_key)
    if partial.exists():
        shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    # resources 即使为空也建出来：缺图时前端拿到的是 404（"这张图没有"），
    # 而不是一个不存在的目录（"这个归档坏了"）。
    (partial / "resources").mkdir(exist_ok=True)
    return partial


def _commit(archive_key: str, partial: Path) -> None:
    final = layout.archive_dir(archive_key)
    if final.exists():          # 并发归档同一 key → 先清再 rename
        shutil.rmtree(final, ignore_errors=True)
    os.rename(partial, final)


def _copy_resources_into(
    partial: Path, trace_key: str, names: list[str]
) -> tuple[int, list[str]]:
    """把被引用的资源字节复制进暂存目录，返回 ``(复制数, 缺失列表)``。

    缺失**如实返回**：47 个资源的页面少了 3 张图，用户看到破图，
    manifest 里必须能解释"为什么破"。
    """
    if not names:
        return 0, []

    res_dir = partial / "resources"
    copied = 0
    missing: list[str] = []
    z = reader.open_raw_zip(trace_key)
    try:
        for sha1 in names:
            if not _SAFE_NAME.match(sha1):
                missing.append(sha1)
                continue
            got = read_resource(z, sha1)
            if got is None:
                missing.append(sha1)
                continue
            data, _entry = got
            (res_dir / sha1).write_bytes(data)
            copied += 1
    finally:
        z.close()
    return copied, missing


# ---------------------------------------------------------------------------
# HTML 资源改写
# ---------------------------------------------------------------------------


def _resource_pattern(trace_key: str) -> re.Pattern[str]:
    """匹配 HTML 里的 ``/api/resources/{trace_key}/{name}``。

    ★ 名字的字符集必须**严格**限制为 ``[A-Za-z0-9._-]``，不能用
    ``[^"\\s)#]`` 这种"排除法"：嵌套 iframe 是用 ``srcdoc="…"`` 内联的，
    里面的 URL 已被 HTML 转义成 ``…/abc123&quot;``，排除法会把
    ``&quot;`` / ``&gt;&lt;/div&gt;`` 一起当成资源名 —— 于是
    "zip 里明明有却全被记为缺失"，改写出来的地址也是坏的。
    实测真实 trace 上 7 个资源全部因此被判缺失。

    资源名的真实形态是 ``content._sha1``（纯十六进制，偶尔带扩展名），
    所以这个字符集不会误伤。
    """
    return re.compile(r"/api/resources/" + re.escape(trace_key) + r"/([A-Za-z0-9._-]+)")


def _referenced_resources(html: str, trace_key: str) -> list[str]:
    """HTML 里真实引用到的资源名（去重、稳定序）。

    刻意**不做**整包复制：trace 里绝大多数资源与这一屏无关，搬过去只是
    让归档变大、变慢。
    """
    return sorted(set(_resource_pattern(trace_key).findall(html)))


def _rewrite_resource_urls(html: str, trace_key: str, archive_key: str) -> str:
    return _resource_pattern(trace_key).sub(
        lambda m: f"/api/archives/{archive_key}/resources/{m.group(1)}", html
    )


# ---------------------------------------------------------------------------
# 列表 / 目录树 / 读取 / 删除
# ---------------------------------------------------------------------------


def read_manifest(archive_key: str) -> dict:
    manifest = _read_manifest(archive_key)
    if manifest is None:
        raise NotFound(f"归档 {archive_key} 不存在")
    return manifest


def _read_manifest(archive_key: str) -> dict | None:
    if not _SAFE_NAME.match(archive_key):
        return None
    path = layout.archive_manifest(archive_key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def list_archives() -> list[dict]:
    """扫归档根目录的 manifest（不查 DB —— 归档本来没有表）。

    **升序（早的在前）**：目录树里"新归档"应当追加在末尾，而不是插到最前 ——
    插到最前的直接后果是"刚归档的那一屏把别人挤下去"，人得重新找自己刚才
    看的那个节点。读到坏 manifest 的目录**跳过而不是 500**：一个残留目录
    不该让整个列表不可用。
    """
    root = layout.archives_root()
    if not root.is_dir():
        return []
    rows: list[tuple[str, int, dict]] = []
    for child in root.iterdir():
        if not child.is_dir() or child.name.endswith(".partial"):
            continue
        manifest = _read_manifest(child.name)
        if manifest is None:
            continue
        try:
            # created_at 只有秒精度；同秒内连归档两屏（很常见：before/after）
            # 靠目录 mtime 定先后。staging 目录写完三个文件再 rename，
            # 所以 mtime 就是"这一屏落盘的时刻"。
            mtime = child.stat().st_mtime_ns
        except OSError:
            mtime = 0
        rows.append((str(manifest.get("created_at") or ""), mtime, manifest))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [m for _, _, m in rows]


def page_tree() -> dict:
    """按 **host → 归一化路径** 聚合归档，供左栏 URL 目录树。

    树是归档的**投影**：节点存在 ⇔ 有归档挂在它下面。所以"添加一个页面"
    等于"把某个快照归档进来"，不会出现"注册了但没有任何内容"的空节点。

    归档顺序沿用 :func:`list_archives` 的升序（新归档在末尾），这里不再重排 ——
    重排会把同秒的先后信息丢掉一次。

    没有 URL 的归档（帧元信息无 url，罕见）归到 ``host=""`` 并标注，
    不丢弃也不编造。

    ★ 区域与标注已经搬到 URL 级（``pages/{page_key}/``）。所以节点的
    ``region_count`` / ``locator_count`` 读的是**页面**的计数，而
    ``archives[].box_count`` 才是"这一份快照标了几块"——两者不是一回事：
    同一块在第二份快照里没标注过，页面计数仍是 1、那份快照的 box_count 是 0。
    旧字段 ``archives[].region_count`` 保留原值（manifest 里的历史镜像），
    只做兼容读取，不再维护。
    """
    groups: dict[str, dict[str, list[dict]]] = {}
    manifests = list_archives()
    for manifest in manifests:
        host = str(manifest.get("host") or "")
        pattern = str(manifest.get("path_pattern") or "/")
        groups.setdefault(host, {}).setdefault(pattern, []).append(manifest)

    counts = _page_counts(manifests)
    boxes = _archive_box_counts(manifests)

    hosts: list[dict] = []
    for host in sorted(groups):
        patterns = []
        for pattern in sorted(groups[host]):
            archives = groups[host][pattern]
            page_key = services_pages.page_key_for(host, pattern)
            page = counts.get(page_key) or {}
            patterns.append(
                {
                    "page_key": page_key,
                    "path_pattern": pattern,
                    "url": pattern,
                    "archive_count": len(archives),
                    "region_count": page.get("region_count", 0),
                    "locator_count": page.get("locator_count", 0),
                    "archives": [
                        {**m, "box_count": boxes.get(str(m.get("archive_key") or ""), 0)}
                        for m in archives
                    ],
                }
            )
        hosts.append(
            {
                "host": host,
                "archive_count": sum(p["archive_count"] for p in patterns),
                "patterns": patterns,
            }
        )

    return {
        "hosts": hosts,
        "archive_count": sum(h["archive_count"] for h in hosts),
        "orphan_pages": services_pages.orphan_pages(manifests),
    }


def _page_counts(manifests: list[dict]) -> dict[str, dict]:
    """页面 key → 计数。读 ``page.json``，没有就按"还没迁移"返回 0。

    ★ 不在这里顺手重算：列表页会扫**全部**归档，逐页读两个 JSON 是 O(n) 磁盘
      IO；而计数本来就已经在保存时维护好了。真怀疑不一致时用
      ``services_pages.refresh_counts()`` 显式重算。
    """
    out: dict[str, dict] = {}
    for manifest in manifests:
        page_key = services_pages.archive_page_key(manifest)
        if page_key in out:
            continue
        meta = services_pages.read_meta_or_none(page_key)
        out[page_key] = meta or {}
    return out


def _archive_box_counts(manifests: list[dict]) -> dict[str, int]:
    """归档 key → 这份快照里**有几何**的块数（即 ``box_count``）。"""
    out: dict[str, int] = {}
    seen_pages: set[str] = set()
    for manifest in manifests:
        archive_key = str(manifest.get("archive_key") or "")
        page_key = services_pages.archive_page_key(manifest)
        if page_key not in seen_pages:
            seen_pages.add(page_key)
        out[archive_key] = 0

    for page_key in seen_pages:
        data = services_regions.read_regions(page_key)
        for region in data.get("regions") or []:
            for archive_key in (region.get("boxes") or {}):
                if archive_key in out:
                    out[archive_key] += 1
    return out


def delete_archive(archive_key: str) -> None:
    if not _SAFE_NAME.match(archive_key):
        raise NotFound(f"归档 {archive_key} 不存在")
    directory = layout.archive_dir(archive_key)
    partial = layout.archive_partial_dir(archive_key)
    if not directory.is_dir() and not partial.is_dir():
        raise NotFound(f"归档 {archive_key} 不存在")
    shutil.rmtree(directory, ignore_errors=True)
    shutil.rmtree(partial, ignore_errors=True)

    # ★ 级联：几何随快照消失（框只在那一屏有意义），但块本身与人的命名留下。
    #   不级联的话会留下一堆指向不存在归档的 boxes —— 那种数据看起来像
    #   "这块在该快照有位置"，实际打开是空的。
    services_regions.prune_archive(archive_key)
    for page_key in _pages_touching(archive_key):
        services_locators.drop_archive_geometry(page_key, archive_key)

    # ★ 级联：候选也随快照消失。与几何同理，但这里更隐蔽 ——
    #   ``get_locator_candidates`` 按 ``page_key + archive_key`` 读分区，
    #   而它**不检查归档是否还存在**（读候选不该反查 manifest，那会让一次
    #   读盘变成一次扫目录）。所以残留分区会让工具对一份**已经不存在的归档**
    #   返回 200 + 一批候选，而 ``source=cached`` 表示"这是当时算好的"——
    #   调用方无法分辨"归档还在"与"归档没了但候选还在"，那是幽灵数据。
    #
    # ★ 必须遍历 ``_pages_touching`` 逐个 page 清：归档目录删了之后
    #   ``archive_page_key`` 就算不出 page_key 了（manifest 在里面），
    #   所以**先算好 page 列表再删目录**是做不到的 —— 这个函数被调用时
    #   目录已经删了（见上面 ``rmtree``）。因此这里用一次全页扫描兜住：
    #   候选文件很小（每页一个 JSON），扫描代价远低于留下幽灵数据。
    services_candidates_store.drop_archive_everywhere(archive_key)

    # 注：这里原本还有一步 ``_expire_proposals_for_archive(archive_key)`` ——
    # 把引用该归档的待审批提案标成 ``expired``。随 ``services_proposals``
    # 一并移除了：提案层当前不在产品里（没有路由、没有入口），而
    # ``proposals.json`` 若在磁盘上残留，删归档时也不该由一个不存在的模块
    # 去处理它。若将来恢复提案层，这一步要连同它的"过期而非删除"语义
    # 一起加回来（理由见备份中的原实现）。


def _pages_touching(archive_key: str) -> list[str]:
    """哪些页面记录里出现过这个归档（删归档时用它决定要给谁清几何）。

    扫全部页面文件而不是靠反查表：页面目录很小（每页两个 JSON），
    而反查表会引入第二份需要同步的事实。
    """
    root = layout.pages_root()
    if not root.is_dir():
        return []
    out: list[str] = []
    for child in root.iterdir():
        if not child.is_dir() or child.name.endswith(".tmp"):
            continue
        path = layout.page_locators(child.name)
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if any(
            loc.get("observed_in") == archive_key
            for loc in data.get("locators") or []
        ):
            out.append(child.name)
    return out


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _frame_url(frames: list, frame_id: str) -> str:
    """该帧对应的页面 URL（页面身份的唯一来源）。取不到返回空串。"""
    for f in frames:
        if f.frame_id == frame_id:
            return (f.url or "").strip()
    return ""


def _default_label(trace: dict, ref) -> str:
    name = (trace.get("original_name") or trace.get("trace_key", "")[:12])[:24]
    phase = f"{ref.phase}@" if ref.phase else ""
    return f"{name} · {phase}{ref.seq}"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


__all__ = [
    "RENDER_VERSION",
    "archive_key_for",
    "snapshot_candidates",
    "materialize",
    "list_archives",
    "page_tree",
    "read_manifest",
    "delete_archive",
]
