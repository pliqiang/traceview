"""MCP 调用台账 —— 采集、写入与聚合统计。

## 为什么不是一个简单的 INSERT

参考实现（``参考/actionview-mcp-feature-3.0/actionview_core/core/tracker``）的做法是
``asyncio.create_task`` + ``Semaphore(50)`` 背压，满了丢弃、失败静默。那条链路
成立的前提是工具函数是 **async** 的、跑在事件循环里。

本项目不是：``_SPECS`` 里的工具实现全是同步函数，由 MCP SDK 放进
``anyio.to_thread`` 的 worker 线程执行。worker 线程里没有 running loop，
``asyncio.create_task`` 会直接 ``RuntimeError``。

所以这里换成同步世界的等价物：**专用 daemon 写入线程 + 有界队列**。
它保住了参考实现的三条性质：

1. **不阻塞调用方**：``submit()`` 只做一次 ``put_nowait``（微秒级）；
2. **有背压**：队列满直接丢弃并计数，内存不会堆积；
3. **失败静默**：写库出错只记 warning，异常绝不冒泡到工具调用。

## 为什么自己开连接

不复用 ``db.connect()`` 的 thread-local 连接：那条连接 ``busy_timeout=5000``，
导入线程持写锁时会让 MCP 调用等 5 秒——**统计绝不能成为被测请求的延迟来源**。
这里用 200ms 超时，拿不到锁就丢一条并计入 ``dropped``。

## 为什么不"缺就补"

``dropped`` 是本进程内**丢弃**的条数，重启归零。界面上必须如实显示它
（"有 N 条因队列忙未记入"），而不是假装一条没丢——一个会说谎的计数器
比没有更糟。
"""
from __future__ import annotations

import atexit
import datetime as dt
import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Iterable
from typing import Any

from traceview.store import layout

log = logging.getLogger(__name__)

#: 保留行数上限。约 20000 × 125 字节 ≈ 2.5MB，不需要人工维护。
MAX_ROWS = 20_000
#: 每写入这么多次，做一次机会式裁剪（不是每行都 SELECT COUNT，那太贵）。
_PRUNE_EVERY = 500
#: 队列上限。满了就丢——宁可少一条，不可让采集拖慢被测调用。
QUEUE_MAX = 1000
#: 单批合并写入条数。放在一个事务里能把 1000 次独立 commit 压成几十次。
BATCH_MAX = 50
#: 写入连接等锁上限。必须远小于 db.connect() 的 5000ms。
LOCK_TIMEOUT_MS = 200

#: 分位数的最小样本数。样本不足时返回 None 而不是算一个假分位数
#: （3 个样本算出来的 P95 只是最大值，它不描述任何分布）。
MIN_P50_SAMPLES = 5
MIN_P95_SAMPLES = 20

_INSERT = (
    "INSERT INTO mcp_calls"
    " (source, tool_name, started_at, duration_ms, result, error_type,"
    "  error_message, identity, client_id, session_id, scopes, trace_id,"
    "  args_bytes, args_summary)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)

#: 列顺序与 ``_INSERT`` 的顺序一致。写成常量而不是在两个地方各排一遍序，
#: 否则加一列就要同时改插入语句和取值代码，错一位会静默错位。
FIELDS = (
    "source", "tool_name", "started_at", "duration_ms", "result", "error_type",
    "error_message", "identity", "client_id", "session_id", "scopes", "trace_id",
    "args_bytes", "args_summary",
)


# ---------------------------------------------------------------------------
# 写入线程
# ---------------------------------------------------------------------------

_queue: queue.Queue[dict] | None = None
_worker: threading.Thread | None = None
_stop = threading.Event()
_lock = threading.Lock()
_dropped = 0
_written = 0
#: ★ 采集是否启用。**默认关闭**，只有应用 lifespan 里的 ``start()`` 才打开。
#:
#: 为什么不能"用到就自动启动"：``routes_mcp.call_tool`` 既被 HTTP 请求调用，
#: 也被测试直接当函数调用（``tests/test_mcp.py`` 的三条负向用例）。自动启动
#: 会让**每次跑 pytest 都往真实业务库写三条失败记录**——统计于是被测试
#: 污染，看起来像"接口全在报错"。采集是应用级能力，不是函数级副作用。
_enabled = False


def _connect() -> sqlite3.Connection:
    """写入线程独占的连接。

    ``check_same_thread`` 保持默认 True：这条连接**只**在写入线程里用，
    共用默认值反而能挡住"误在别的线程用"这类错误。
    """
    layout.ensure_root()
    c = sqlite3.connect(str(layout.index_db()))
    c.row_factory = sqlite3.Row
    c.execute(f"PRAGMA busy_timeout={LOCK_TIMEOUT_MS}")
    return c


def _prune(c: sqlite3.Connection) -> None:
    """机会式裁剪：删掉最旧的行，让表稳定在 MAX_ROWS 以内。"""
    c.execute(
        "DELETE FROM mcp_calls WHERE id IN ("
        "  SELECT id FROM mcp_calls ORDER BY id DESC LIMIT -1 OFFSET ?"
        ")",
        (MAX_ROWS,),
    )


def _write_batch(c: sqlite3.Connection, rows: list[dict]) -> int:
    """一个事务写一批。返回成功条数。"""
    with c:
        c.executemany(_INSERT, [tuple(r.get(f) for f in FIELDS) for r in rows])
    return len(rows)


def _drain_once(c: sqlite3.Connection, timeout: float) -> int:
    """从队列取一批写掉。返回写入条数（0 表示超时/空）。"""
    batch: list[dict] = []
    try:
        first = _queue.get(timeout=timeout)  # type: ignore[union-attr]
    except queue.Empty:
        return 0
    batch.append(first)
    while len(batch) < BATCH_MAX:
        try:
            batch.append(_queue.get_nowait())  # type: ignore[union-attr]
        except queue.Empty:
            break
    try:
        return _write_batch(c, batch)
    except sqlite3.Error as exc:
        # 锁超时 / 磁盘错：丢掉这一批并如实计数。绝不冒泡——统计不该
        # 有能力打断工具调用。
        global _dropped
        with _lock:
            _dropped += len(batch)
        log.warning("mcp_calls 写入失败，丢弃 %d 条：%s", len(batch), exc)
        return 0


def _run() -> None:
    """写入线程主体。"""
    global _written
    try:
        c = _connect()
    except sqlite3.Error as exc:  # pragma: no cover - 磁盘/权限异常
        log.warning("mcp_calls 写入线程启动失败：%s", exc)
        return

    try:
        while not _stop.is_set():
            n = _drain_once(c, timeout=0.5)
            if n:
                _written += n
                # 按写入**条数**触发裁剪，不按批次数：批大小随负载浮动，
                # 按批次算会让"每 500 次"变成"每 25000 条"，测试里也够不到。
                if _written // _PRUNE_EVERY != (_written - n) // _PRUNE_EVERY:
                    try:
                        with c:
                            _prune(c)
                    except sqlite3.Error as exc:  # pragma: no cover
                        log.warning("mcp_calls 裁剪失败：%s", exc)
        # 退出前把队列里剩下的 flush 掉，不丢已经接受的数据。
        while True:
            n = _drain_once(c, timeout=0)
            if not n:
                break
            _written += n
    finally:
        c.close()


def start() -> bool:
    """启动写入线程并**打开采集**。已在运行则什么也不做（幂等）。

    ★ 新起一轮采集时重置计数器。``dropped``/``written`` 的语义是
    "**本进程内**这一轮采集"，不是跨轮累积——否则一次重启前的丢弃会
    永远挂在界面上，变成一个吓人但没意义的数字。
    """
    global _queue, _worker, _dropped, _written, _enabled
    with _lock:
        _enabled = True
        if _worker is not None and _worker.is_alive():
            return False
        _stop.clear()
        _queue = queue.Queue(maxsize=QUEUE_MAX)
        _dropped = 0
        _written = 0
        _worker = threading.Thread(target=_run, name="mcp-call-stats", daemon=True)
        _worker.start()
    return True


def shutdown(timeout: float = 2.0) -> None:
    """停线程、flush 队列并**关闭采集**。超时则放弃（已落盘的不受影响）。"""
    global _worker, _enabled
    _enabled = False
    worker = _worker
    if worker is None:
        return
    _stop.set()
    worker.join(timeout=timeout)
    with _lock:
        _worker = None


def submit(record: dict[str, Any]) -> bool:
    """把一条记录交给写入线程。**永不抛异常**。

    返回 False 表示没被接受（采集关闭 / 队列满 / 线程不可用），调用方据此
    可选地上报——但工具调用本身绝不受影响。

    ★ 采集关闭时不自动启动（见 ``_enabled`` 的说明）。测试里的裸函数调用
    必须**不产生任何记录**，否则统计会被测试污染。
    """
    if not _enabled:
        return False
    q = _queue
    if q is None:  # pragma: no cover - start() 失败
        return False
    try:
        q.put_nowait(record)
        return True
    except queue.Full:
        global _dropped
        with _lock:
            _dropped += 1
        return False


@atexit.register
def _stop_at_exit() -> None:  # pragma: no cover - 进程退出路径
    shutdown(timeout=1.0)


def dropped_total() -> int:
    """本进程内被丢弃的条数（队列满 + 写库失败）。"""
    with _lock:
        return _dropped


def written_total() -> int:
    """本进程内成功写入的条数。"""
    return _written


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------


def count(conn: sqlite3.Connection | None = None) -> int:
    c = conn or _connect()
    try:
        return int(c.execute("SELECT COUNT(*) FROM mcp_calls").fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        if conn is None:
            c.close()


def oldest_at(conn: sqlite3.Connection | None = None) -> float | None:
    c = conn or _connect()
    try:
        row = c.execute("SELECT MIN(started_at) FROM mcp_calls").fetchone()
        return float(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None
    finally:
        if conn is None:
            c.close()


def clear(conn: sqlite3.Connection | None = None) -> int:
    """清空台账，返回删除条数。"""
    c = conn or _connect()
    try:
        n = count(c)
        with c:
            c.execute("DELETE FROM mcp_calls")
        return n
    finally:
        if conn is None:
            c.close()


def _percentile(sorted_values: list[float], p: int, minimum: int) -> float | None:
    """最近秩分位数。样本不足 ``minimum`` 时返回 None。

    ★ 返回 None 而不是一个数，是这个函数最重要的行为：3 个样本算出的
    P95 等于最大值，它不描述分布。拿它去展示等于说谎。
    """
    n = len(sorted_values)
    if n < minimum:
        return None
    k = max(1, min(n, int(-(-p * n // 100))))  # ceil(p*n/100)
    return round(sorted_values[k - 1], 2)


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _bucket_series(rows: list[dict], since: float, until: float, bucket_s: int) -> list[dict]:
    """按固定桶宽聚合调用次数与失败数。

    空桶**补 0 而不是跳过**：缺口本身就是信息（"这个时段没人用"和
    "这段时间没有数据"是两件事，跳过会让折线凭空连起来）。
    """
    if bucket_s <= 0:
        return []
    start = since - (since % bucket_s)
    buckets: dict[int, dict] = {}
    for r in rows:
        idx = int(r["started_at"] // bucket_s) * bucket_s
        b = buckets.setdefault(idx, {"calls": 0, "error": 0})
        b["calls"] += 1
        if r["result"] != "success":
            b["error"] += 1

    out: list[dict] = []
    t = start
    while t <= until:
        b = buckets.get(t, {"calls": 0, "error": 0})
        out.append({
            "t": t,
            "label": time.strftime("%m-%d %H:%M" if bucket_s >= 3600 else "%H:%M",
                                   time.localtime(t)),
            "calls": b["calls"],
            "error": b["error"],
        })
        t += bucket_s
    return out


def _bucket_series_multi(
    groups: dict[str | None, list[dict]], since: float, until: float, bucket_s: int
) -> list[dict]:
    """``_bucket_series`` 的多序列版：所有序列共用同一组桶起点。"""
    if bucket_s <= 0:
        return []
    start = since - (since % bucket_s)
    stamps: list[int] = []
    t = start
    while t <= until:
        stamps.append(t)
        t += bucket_s

    label = "%m-%d %H:%M" if bucket_s >= 3600 else "%H:%M"
    out: list[dict] = []
    for name, rows in groups.items():
        counts = {s: {"calls": 0, "error": 0} for s in stamps}
        for r in rows:
            idx = int(r["started_at"] // bucket_s) * bucket_s
            b = counts.get(idx)
            if b is None:  # 落在 until 之后的尾部：不属于这张图
                continue
            b["calls"] += 1
            if r["result"] != "success":
                b["error"] += 1
        out.append({
            "tool": name,
            "points": [
                {
                    "t": s,
                    "label": time.strftime(label, time.localtime(s)),
                    "calls": counts[s]["calls"],
                    "error": counts[s]["error"],
                }
                for s in stamps
            ],
        })
    return out


# ---------------------------------------------------------------------------
# 日历口径：今日 / 本周 / 本月，以及按天/周/月分桶
# ---------------------------------------------------------------------------

#: 日历桶的条数上限。366 天一天一桶已经够满；再多就该改用固定桶宽了。
MAX_CALENDAR_BUCKETS = 400

#: 合法的日历粒度。``auto`` 不在里面——它表示"沿用窗口自带的固定桶宽"。
CALENDAR_GRAINS = ("day", "week", "month")

#: 「分工具」趋势最多画几个工具。再多就只看得出"哪块最厚"，
#: 而看不出每个工具的走势；剩下的合并成「其他」并说明。
SPLIT_TOP = 5


def period_bounds(now: float | None = None) -> dict[str, float]:
    """本地日历的「今日 / 本周 / 本月」起点（epoch 秒）。

    ★ 用**本地时间**而不是 UTC：用户看的是墙上的日历。用 UTC 的话，东八区
    早上 8 点之前「今日累计」会显示成昨天——一个天天都会出现、且没人会
    怀疑是程序错的偏差。

    ★ 「本周」从**周一**算（ISO 8601）。用周日会让周一那天看到「本周」
    包含上一个周日，读起来像多算了一天。
    """
    now = now if now is not None else time.time()
    local = dt.datetime.fromtimestamp(now)
    today = local.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - dt.timedelta(days=today.weekday())
    month = today.replace(day=1)
    return {"today": today.timestamp(), "week": week.timestamp(), "month": month.timestamp()}


def _grain_start(ts: float, grain: str) -> dt.datetime:
    """``ts`` 所属日历桶的起点（本地时区）。"""
    local = dt.datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0)
    if grain == "week":
        return local - dt.timedelta(days=local.weekday())
    if grain == "month":
        return local.replace(day=1)
    return local


def _grain_next(d: dt.datetime, grain: str) -> dt.datetime:
    """下一桶起点。

    ★ 月桶不能用「+30 天」：2 月会算成 3 月 2 日、7 月会跳过 1 天。
      「跳到下月 1 日」的唯一稳妥写法是先落到 28 号再加 4 天再取 1 日。
    ★ 周桶用 +7 天：跨 DST 时"7 个自然日"仍然对，因为它按日历走。
    """
    if grain == "week":
        return d + dt.timedelta(days=7)
    if grain == "month":
        return (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return d + dt.timedelta(days=1)


def _calendar_starts(since: float, until: float, grain: str) -> list[dt.datetime]:
    """``[since, until]`` 覆盖到的全部日历桶起点（含首尾）。"""
    d = _grain_start(since, grain)
    out: list[dt.datetime] = []
    while d.timestamp() <= until and len(out) < MAX_CALENDAR_BUCKETS:
        out.append(d)
        d = _grain_next(d, grain)
    return out


def _calendar_series(rows: list[dict], since: float, until: float, grain: str) -> list[dict]:
    """按**日历**分桶的调用次数与失败数。

    与 ``_bucket_series`` 的区别是桶边界：那个按固定秒数切（"每 24 小时"），
    这个按日历切（"每一天"）。两者不能互相替代——固定秒数在跨 DST 的那天
    会把同一天切成两桶。

    空桶照样补 0，理由与 ``_bucket_series`` 相同：缺口本身就是信息。
    """
    return _calendar_series_multi({None: rows}, since, until, grain)[0]["points"]


def _bucket_of(ts: float, starts: list[dt.datetime]) -> dt.datetime | None:
    """``ts`` 落在哪个日历桶（倒序找第一个 ≤ ts 的起点）。"""
    for d in reversed(starts):
        if d.timestamp() <= ts:
            return d
    return None


def _calendar_series_multi(
    groups: dict[str | None, list[dict]],
    since: float,
    until: float,
    grain: str,
) -> list[dict]:
    """一组日历序列，共用同一套桶起点。

    ``groups`` 是「序列名 → 该序列的行」。``None`` 键表示"全部加起来"。
    所有序列**必须用同一组桶起点**：各自从自己第一条数据起算，会出现
    "两条线的时间轴不一样"——画在同一张图上就是错位，且看不出来。
    """
    starts = _calendar_starts(since, until, grain)
    if not starts:
        return []

    stamp_of = [d.timestamp() for d in starts]
    out: list[dict] = []
    for name, rows in groups.items():
        counts = {t: {"calls": 0, "error": 0} for t in stamp_of}
        lo = stamp_of[0]
        for r in rows:
            ts = float(r["started_at"])
            if ts < lo:
                continue
            bucket = _bucket_of(ts, starts)
            if bucket is None:
                continue
            b = counts[bucket.timestamp()]
            b["calls"] += 1
            if r["result"] != "success":
                b["error"] += 1
        out.append({
            "tool": name,
            "points": [
                {
                    "t": int(t),
                    "label": time.strftime("%m-%d", time.localtime(t)),
                    "calls": counts[t]["calls"],
                    "error": counts[t]["error"],
                }
                for t in stamp_of
            ],
        })
    return out


def _period_rows(c: sqlite3.Connection) -> dict[str, int]:
    """``periods`` 的实现体：复用调用方已开的连接。

    ★ 抽出来是为了让 ``summary()`` 只开一次库。统计接口每 15 秒被打一次，
    多开一次连接在这个表上要多付一次 200ms 级 busy_timeout 的风险。
    """
    bounds = period_bounds()
    try:
        total = int(c.execute("SELECT COUNT(*) FROM mcp_calls").fetchone()[0])
        out = {"total": total}
        for name in ("today", "week", "month"):
            out[name] = int(
                c.execute(
                    "SELECT COUNT(*) FROM mcp_calls WHERE started_at >= ?",
                    (bounds[name],),
                ).fetchone()[0]
            )
        return out
    except sqlite3.Error:
        return {"total": 0, "today": 0, "week": 0, "month": 0}


def _distinct_clients(c: sqlite3.Connection) -> int:
    """全量出现过的不同 ``client_id`` 个数（**空串不计**）。

    ★ 必须和窗口分开算：``clients.active`` 是"这个窗口里有谁在调"，
      ``distinct`` 是"历史上总共来过几个客户端"。混用会让页面上
      「活跃 2 / 总共 2」在窗口缩小时看起来像"客户端都跑了"。
    """
    try:
        return int(
            c.execute(
                "SELECT COUNT(DISTINCT client_id) FROM mcp_calls WHERE client_id != ''"
            ).fetchone()[0]
        )
    except sqlite3.Error:
        return 0


#: 「单方法耗时」图最多返回多少条样本。横线图一个方法画 120 个点已经
#: 密到看不清，再多只是把点叠在一起。
MAX_SAMPLES = 120


def tool_samples(
    tool: str, *, since: float | None = None, limit: int = MAX_SAMPLES
) -> tuple[list[dict], int]:
    """某个工具在窗口内的**全部**耗时样本（最新的在前，最多 ``limit`` 条）。

    ★ 为什么不让前端从 ``recent`` 里筛：``recent`` 只保留最近 30 条**跨工具**
    的记录，筛出某个工具往往只剩几条。界面上就出现「6 次调用」而表格说
    「12 次」——同一个方法两个数字打架，读者只会以为统计坏了。

    ★ 超 ``limit`` 时**如实截断**并让调用方知道总共有多少（`truncated`），
    不能悄悄只给前 N 条。
    """
    c = _connect()
    try:
        cutoff = since if since is not None else 0.0
        total = int(
            c.execute(
                "SELECT COUNT(*) FROM mcp_calls WHERE tool_name = ? AND started_at >= ?",
                (tool, cutoff),
            ).fetchone()[0]
        )
        rows = c.execute(
            "SELECT tool_name, started_at, duration_ms, result, error_type,"
            "       identity, trace_id"
            " FROM mcp_calls WHERE tool_name = ? AND started_at >= ?"
            " ORDER BY started_at DESC LIMIT ?",
            (tool, cutoff, max(1, limit)),
        ).fetchall()
    finally:
        c.close()

    return [
        {
            "tool": r["tool_name"],
            "started_at": r["started_at"],
            "duration_ms": round(r["duration_ms"], 2),
            "result": r["result"],
            "error_type": r["error_type"],
            "identity": r["identity"],
            "trace_id": r["trace_id"],
        }
        for r in rows
    ], total


def summary(
    *,
    since: float | None,
    bucket_s: int,
    tools: Iterable[str] = (),
    tier_of: dict[str, str] | None = None,
    now: float | None = None,
    granularity: str = "auto",
) -> dict:
    """窗口内的完整统计快照（直接就是 ``GET /api/mcp/stats`` 的响应体）。

    ``tools`` 传的是工具**全量清单**：调用数为 0 的工具也要占一行——
    「没人用」本身是结论。``tier_of`` 是工具→档位映射，缺省时留空字符串。
    """
    now = now if now is not None else time.time()
    since = since if since is not None else 0.0
    tier_of = tier_of or {}

    # ★ 窗口是**闭区间** [since, now]。只写 `>= since` 会让时间戳落在
    #   `now` 之后的行（时钟漂移、补录、测试种子）进入 totals 却挤不进任何
    #   桶 —— 页面上就是「窗口内 267 次」而图例写「调用 261」，差 6 次却说
    #   不出差在哪。区间两端必须对称。
    c = _connect()
    try:
        rows = [
            dict(r)
            for r in c.execute(
                "SELECT tool_name, started_at, duration_ms, result, error_type,"
                "       identity, trace_id, client_id"
                " FROM mcp_calls WHERE started_at >= ? AND started_at <= ?"
                " ORDER BY started_at",
                (since, now),
            ).fetchall()
        ]
        total_rows = count(c)
        oldest = oldest_at(c)
        # 全量累计口径（今日/本周/本月）与窗口无关，但用同一条连接算掉，
        # 少开一次库连接——统计接口每 15 秒被前端打一次。
        periods = _period_rows(c)
        distinct_clients = _distinct_clients(c)
    finally:
        c.close()

    calls = len(rows)
    errors = sum(1 for r in rows if r["result"] != "success")

    # ---- 逐工具 -----------------------------------------------------------
    per: dict[str, list[dict]] = {}
    for r in rows:
        per.setdefault(r["tool_name"], []).append(r)

    names = list(tools) if tools else sorted(per)
    known = set(names)
    for extra in per:  # 表里出现但代码里已没有的工具：也要显示，否则数据像丢了
        if extra not in names:
            names.append(extra)

    by_tool: list[dict] = []
    for name in names:
        items = per.get(name, [])
        oks = sorted(i["duration_ms"] for i in items if i["result"] == "success")
        n = len(items)
        by_tool.append({
            "tool": name,
            # ★ False = 这个名字不在 _SPECS 里（拼错的工具名、旧版残留、
            #   或探测流量）。前端必须把它单独显示，不能让它和真实工具
            #   并列占一个扇区——那会让"有哪些方法"这张图说谎。
            "known": name in known,
            "tier": tier_of.get(name, ""),
            "calls": n,
            "share": _rate(n, calls),
            "success": len(oks),
            "error": n - len(oks),
            "p50_ms": _percentile(oks, 50, MIN_P50_SAMPLES),
            "p95_ms": _percentile(oks, 95, MIN_P95_SAMPLES),
            "max_ms": round(oks[-1], 2) if oks else None,
            "last_at": max((i["started_at"] for i in items), default=None),
        })
    # 调用多的在前；同次数按名字，结果才稳定（否则每次刷新顺序都变）
    by_tool.sort(key=lambda t: (-t["calls"], t["tool"]))

    # 未知工具单独汇总。它们不是"方法"，是调用方写错了名字；把它们混进
    # 扇形图会让分母变大、每个真实方法的占比被稀释，而且看起来像系统里
    # 真的存在这些接口。
    unknown = [t for t in by_tool if not t["known"]]
    unknown_calls = sum(t["calls"] for t in unknown)

    # ---- 失败分类 / 身份 / 明细 -------------------------------------------
    error_types: dict[str, int] = {}
    identities: dict[str, int] = {}
    for r in rows:
        if r["result"] != "success":
            key = r["error_type"] or "error"
            error_types[key] = error_types.get(key, 0) + 1
        ident = r["identity"] or "anonymous"
        identities[ident] = identities.get(ident, 0) + 1

    def brief(r: dict) -> dict:
        return {
            "tool": r["tool_name"],
            "started_at": r["started_at"],
            "duration_ms": round(r["duration_ms"], 2),
            "result": r["result"],
            "error_type": r["error_type"],
            "identity": r["identity"],
            "trace_id": r["trace_id"],
        }

    slowest = sorted(rows, key=lambda r: -r["duration_ms"])[:10]
    recent = rows[-30:][::-1]

    # ---- 调用方（按 client_id）--------------------------------------------
    # 参考页画的是「活跃用户 TOP 10」。我们没有账号系统，identity 只有
    # default/oauth/anonymous 三种——三行撑不起一张榜。真正有区分度的是
    # client_id（哪个 MCP 客户端）。**空 client_id 不丢弃**，归到「未标识」：
    # 丢掉它会让「总调用 = 各客户端之和」不成立，那个缺口没人解释得了。
    client_calls: dict[str, int] = {}
    client_identity: dict[str, str] = {}
    for r in rows:
        cid = (r.get("client_id") or "").strip()
        client_calls[cid] = client_calls.get(cid, 0) + 1
        if cid not in client_identity:
            client_identity[cid] = r.get("identity") or "anonymous"
    by_client = [
        {
            "client_id": cid,
            "calls": n,
            "share": _rate(n, calls),
            "identity": client_identity.get(cid, ""),
        }
        for cid, n in sorted(client_calls.items(), key=lambda kv: (-kv[1], kv[0]))
    ][:10]

    # ---- 时间序列：日历粒度优先 -------------------------------------------
    if granularity in CALENDAR_GRAINS:
        series = _calendar_series(rows, since, now, granularity)
    else:
        series = _bucket_series(rows, since, now, bucket_s)

    # ---- 分工具序列（趋势卡的「分工具」开关）-------------------------------
    # ★ 只给前 SPLIT_TOP 个工具 + 「其他」。给全部工具会让 30 条线挤在一张
    #   240px 高的图上，不但看不出谁是谁，连"总量在涨还是在跌"都读不出来。
    # ★ 「其他」必须存在且必须说明：没有它，各条线之和 ≠ 总调用，
    #   读者会以为数据少了。
    split_tools = [t["tool"] for t in by_tool if t["known"] and t["calls"] > 0][:SPLIT_TOP]
    rest = [r for r in rows if r["tool_name"] not in set(split_tools)]
    groups: dict[str | None, list[dict]] = {name: per.get(name, []) for name in split_tools}
    if rest:
        groups["其他"] = rest
    elif not split_tools:
        groups["其他"] = rows
    series_by_tool = (
        _calendar_series_multi(groups, since, now, granularity)
        if granularity in CALENDAR_GRAINS
        else _bucket_series_multi(groups, since, now, bucket_s)
    )

    return {
        "totals": {
            "calls": calls,
            "success": calls - errors,
            "error": errors,
            "error_rate": _rate(errors, calls),
        },
        "by_tool": by_tool,
        "unknown_tools": {
            "calls": unknown_calls,
            "share": _rate(unknown_calls, calls),
            "names": [t["tool"] for t in unknown],
        },
        "series": series,
        "series_by_tool": series_by_tool,
        "granularity": granularity if granularity in CALENDAR_GRAINS else "auto",
        "error_types": error_types,
        "identities": identities,
        "by_client": by_client,
        "clients": {
            # distinct 是**全量**（与 periods.total 同口径），active 是窗口内。
            # 两个数不是一个分母，页面上必须分别说明。
            "distinct": distinct_clients,
            "active": sum(1 for c in client_calls if c),
        },
        "periods": periods,
        "slowest": [brief(r) for r in slowest],
        "recent": [brief(r) for r in recent],
        "coverage": {
            "total_rows": total_rows,
            "oldest_at": oldest,
            "dropped": dropped_total(),
            "max_rows": MAX_ROWS,
            "limit_ms": LOCK_TIMEOUT_MS,
        },
    }


__all__ = [
    "CALENDAR_GRAINS",
    "FIELDS",
    "MAX_CALENDAR_BUCKETS",
    "MAX_ROWS",
    "MAX_SAMPLES",
    "MIN_P50_SAMPLES",
    "MIN_P95_SAMPLES",
    "QUEUE_MAX",
    "SPLIT_TOP",
    "clear",
    "count",
    "dropped_total",
    "oldest_at",
    "period_bounds",
    "shutdown",
    "start",
    "submit",
    "summary",
    "tool_samples",
    "written_total",
]
