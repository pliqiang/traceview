"""缓存：帧解析结果（按字节预算）+ trace 级派生清单（按条目数）。

**两个缓存，一条清理入口**。

1. **帧**（:func:`get_frame`）：AI 读路径的热点是"同一帧的多个快照连续展开"——
   ``/context`` 要 before + after 两个同一帧的快照，``/view`` 翻页也是同一帧。
   帧 jsonl 解析成 list 后内存约为文件的 2–3x（JSON 对象开销），
   按字节预算淘汰比按条目数可靠。

2. **派生清单**（:func:`get_list`）：扫一遍 zip 得到的元数据 —— screencast 帧
   （286 条）、网络请求（394 条）。它们条目少、重算只要十几毫秒，所以只设条目
   上限，不做字节预算。★ 但不缓存下来也有真实代价：``/context`` 每点一步就要
   一次网络清单，而删 trace 后若不清，它会一直留在内存里（394 条约 200KB）。

两者都**必须**经 :func:`clear` 失效 —— 删 trace / 重新导入时由调用方按
``trace_key`` 清理。缓存自己不知道 trace 的生命周期，这是刻意的：
它不该反过来依赖 DB。

**刻意不做资源字节缓存**：AI 路径（投影 / 文本 / context）不读二进制资源，
缓存它是在为不存在的消费者买单。
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Callable

from traceview.model import SnapshotRef
from traceview.settings import get_settings

_lock = threading.Lock()
#: trace_key → OrderedDict[(frame_id) → (list[dict], bytes)]
_buckets: dict[str, "OrderedDict[str, tuple[list[dict], int]]"] = {}
_total_bytes = 0

#: (trace_key, kind) → 派生清单
_lists: "OrderedDict[tuple[str, str], list]" = OrderedDict()
_LIST_MAX = 16


def get_frame(
    trace_key: str,
    frame_id: str,
    refs: list[SnapshotRef],
    loader: Callable[[str, list[SnapshotRef]], list[dict]],
) -> list[dict]:
    """取某帧的快照列表，未命中则调 ``loader`` 并计入预算。"""
    global _total_bytes
    with _lock:
        bucket = _buckets.get(trace_key)
        if bucket and frame_id in bucket:
            bucket.move_to_end(frame_id)
            return bucket[frame_id][0]

    data = loader(trace_key, refs)
    size = _approx_bytes(data)

    with _lock:
        limit = get_settings().frame_cache_bytes
        bucket = _buckets.setdefault(trace_key, OrderedDict())
        if frame_id in bucket:
            return bucket[frame_id][0]
        # 单帧就超预算 → 不缓存（避免一个巨型帧把整个桶清空）
        if size <= limit:
            bucket[frame_id] = (data, size)
            _evict_locked(limit)
    return data


def get_list(trace_key: str, kind: str, loader: Callable[[], list]) -> list:
    """取一份"扫 zip 得到的清单"，未命中则调 ``loader``。

    ``kind`` 是清单种类（``"screencast"`` / ``"network"``），与 trace_key 一起
    作为键：同一次「打开 zip 扫一遍」可能产出多种清单，混在一起会互相覆盖。

    以 **trace_key** 为键意味着"同一份 zip 的清单永远不变"——trace_key 是内容
    哈希，换内容就是另一个 key，所以不存在脏读。
    """
    key = (trace_key, kind)
    with _lock:
        hit = _lists.get(key)
        if hit is not None:
            _lists.move_to_end(key)
            return hit

    data = loader()

    with _lock:
        existing = _lists.get(key)
        if existing is not None:      # 并发下别人先算完了，用他的
            return existing
        _lists[key] = data
        while len(_lists) > _LIST_MAX:
            _lists.popitem(last=False)
    return data


def _evict_locked(limit: int) -> None:
    global _total_bytes
    _total_bytes = sum(
        size for bucket in _buckets.values() for (_, size) in bucket.values()
    )
    while _total_bytes > limit:
        # 从最老的非空桶里淘汰最老的一帧
        victim_trace = next((k for k, v in _buckets.items() if v), None)
        if victim_trace is None:
            break
        _, (_, size) = _buckets[victim_trace].popitem(last=False)
        _total_bytes -= size
        if not _buckets[victim_trace]:
            _buckets.pop(victim_trace, None)


def clear(trace_key: str | None = None) -> None:
    global _total_bytes
    with _lock:
        if trace_key is None:
            _buckets.clear()
            _lists.clear()
            _total_bytes = 0
            return
        removed = _buckets.pop(trace_key, None)
        if removed:
            _total_bytes -= sum(size for (_, size) in removed.values())
        for key in [k for k in _lists if k[0] == trace_key]:
            _lists.pop(key, None)


def _approx_bytes(data: list[dict]) -> int:
    """粗估内存占用。

    不做精确 sys.getsizeof 递归（本身就很慢），用"序列化长度 × 2.5"作上界估计——
    JSON 字符串进内存后变成 dict/list/str 对象，典型膨胀就是这个量级。
    """
    import json

    try:
        return int(len(json.dumps(data, ensure_ascii=False)) * 2.5)
    except (TypeError, ValueError):
        return 0


def stats() -> dict:
    with _lock:
        return {
            "traces": len(_buckets),
            "frames": sum(len(b) for b in _buckets.values()),
            "bytes": _total_bytes,
            "limit_bytes": get_settings().frame_cache_bytes,
            "lists": len(_lists),
        }


__all__ = ["get_frame", "get_list", "clear", "stats"]
