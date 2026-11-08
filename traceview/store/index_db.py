"""SQLite 索引层的查询/写入函数 —— 全项目唯一写业务 SQL 的地方。

设计取舍：
- **模块级函数 + ``sqlite3.Row``**，不引入 Repository 类 / ORM。
  每个函数就是一条（或几条）SQL，读完函数名就知道查什么。
- **``conn=None`` 缺省用 thread-local 连接**，但允许调用方注入连接
  （见 :mod:`traceview.store.db`）。
- 连接与 schema 在 :mod:`traceview.store.db`；本文件只管"查什么/写什么"。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from traceview.model import FrameInfo, NotFound, SnapshotRef
from traceview.store.db import connect

# ---------------------------------------------------------------------------
# traces
# ---------------------------------------------------------------------------


def insert_trace(
    *,
    trace_key: str,
    original_name: str,
    status: str,
    action_count: int,
    snapshot_count: int,
    warning_count: int,
    frame_count: int,
    parser_version: str,
    error: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> int:
    c = connect(conn)
    cur = c.execute(
        """INSERT INTO traces
             (trace_key, original_name, status, action_count, snapshot_count,
              warning_count, frame_count, parser_version, error)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(trace_key) DO UPDATE SET
             original_name=excluded.original_name, status=excluded.status,
             action_count=excluded.action_count, snapshot_count=excluded.snapshot_count,
             warning_count=excluded.warning_count, frame_count=excluded.frame_count,
             parser_version=excluded.parser_version, error=excluded.error""",
        (trace_key, original_name, status, action_count, snapshot_count,
         warning_count, frame_count, parser_version, error),
    )
    return int(cur.lastrowid or _trace_id_by_key(trace_key, c) or 0)


def _trace_id_by_key(trace_key: str, c: sqlite3.Connection) -> int | None:
    row = c.execute("SELECT trace_id FROM traces WHERE trace_key=?", (trace_key,)).fetchone()
    return int(row["trace_id"]) if row else None


def get_trace(trace_id: int, conn: sqlite3.Connection | None = None) -> dict:
    c = connect(conn)
    row = c.execute("SELECT * FROM traces WHERE trace_id=?", (trace_id,)).fetchone()
    if row is None:
        raise NotFound(f"trace {trace_id} 不存在")
    return dict(row)


def get_trace_by_key(trace_key: str, conn: sqlite3.Connection | None = None) -> dict | None:
    c = connect(conn)
    row = c.execute("SELECT * FROM traces WHERE trace_key=?", (trace_key,)).fetchone()
    return dict(row) if row else None


def list_traces(page: int = 1, page_size: int = 50, conn=None) -> dict:
    c = connect(conn)
    total = int(c.execute("SELECT COUNT(*) FROM traces").fetchone()[0])
    rows = c.execute(
        "SELECT * FROM traces ORDER BY trace_id DESC LIMIT ? OFFSET ?",
        (page_size, (page - 1) * page_size),
    ).fetchall()
    return {"total": total, "page": page, "page_size": page_size,
            "items": [dict(r) for r in rows]}


def delete_trace(trace_id: int, conn=None) -> None:
    c = connect(conn)
    delete_trace_children(trace_id, c)
    c.execute("DELETE FROM traces WHERE trace_id=?", (trace_id,))
    c.commit()


def delete_trace_children(trace_id: int, conn=None) -> None:
    """只删某个 trace 的**子行**（actions / snapshots / events / frames）。

    用途有二，都很关键：

    1. **重写成为真幂等**。``insert_actions`` 等的 ``ON CONFLICT`` 只更新
       少数几列（历史上只更新 action_key/selector/noise），所以"重新解析
       同一个 trace"会把新值**静默丢弃** —— 表现为"代码修好了、界面没变"。
       必须先清空再插。
    2. **重解析入口**（``POST /api/traces/{id}/reparse``）需要在不换
       ``trace_id`` 的前提下替换全部派生数据。

    不提交事务：调用方通常已经在 ``with conn:`` 里，让它决定提交点。
    """
    c = connect(conn)
    c.execute("DELETE FROM actions WHERE trace_id=?", (trace_id,))
    c.execute("DELETE FROM snapshots WHERE trace_id=?", (trace_id,))
    c.execute("DELETE FROM events WHERE trace_id=?", (trace_id,))
    c.execute("DELETE FROM frames WHERE trace_id=?", (trace_id,))


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------


def insert_actions(trace_id: int, actions: list[dict], conn=None) -> None:
    if not actions:
        return
    c = connect(conn)
    c.executemany(
        """INSERT INTO actions
             (trace_id, seq_no, action_key, call_id, class, method, title,
              frame_id, page_url, selector, point_x, point_y,
              start_ms, end_ms, duration_ms, error, input_value, noise)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(trace_id, seq_no) DO UPDATE SET
             action_key=excluded.action_key, selector=excluded.selector,
             noise=excluded.noise""",
        [
            (
                trace_id, a["seq_no"], a["action_key"], a["call_id"],
                a.get("class") or "", a.get("method") or "", a.get("title") or "",
                a.get("frame_id") or "", a.get("page_url") or "", a.get("selector") or "",
                a.get("point_x"), a.get("point_y"),
                a.get("start_ms"), a.get("end_ms"), a.get("duration_ms"),
                a.get("error"), a.get("input_value"), int(a.get("noise") or 0),
            )
            for a in actions
        ],
    )


def list_actions(
    trace_id: int,
    *,
    include_noise: bool = False,
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    """默认过滤框架噪声（实测噪声占 50%）。"""
    c = connect(conn)
    where = "trace_id=?" if include_noise else "trace_id=? AND noise=0"
    rows = c.execute(
        f"SELECT * FROM actions WHERE {where} ORDER BY seq_no", (trace_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def get_action(trace_id: int, action_key: str, conn=None) -> dict | None:
    c = connect(conn)
    row = c.execute(
        "SELECT * FROM actions WHERE trace_id=? AND action_key=?",
        (trace_id, action_key),
    ).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# snapshots
# ---------------------------------------------------------------------------


def insert_snapshots(trace_id: int, refs: list[SnapshotRef], conn=None) -> None:
    if not refs:
        return
    c = connect(conn)
    c.executemany(
        """INSERT INTO snapshots
             (trace_id, frame_id, seq, phase, call_id, is_main_frame,
              storage_kind, byte_offset, byte_len, captured_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(trace_id, frame_id, seq) DO UPDATE SET
             phase=excluded.phase, storage_kind=excluded.storage_kind,
             byte_offset=excluded.byte_offset, byte_len=excluded.byte_len""",
        [
            (
                trace_id, r.frame_id, r.seq, r.phase, r.call_id,
                int(r.is_main_frame), r.storage_kind,
                r.byte_offset, r.byte_len, r.captured_at,
            )
            for r in refs
        ],
    )


def find_snapshot(trace_id: int, frame_id: str, seq: int, conn=None) -> SnapshotRef:
    c = connect(conn)
    row = c.execute(
        "SELECT * FROM snapshots WHERE trace_id=? AND frame_id=? AND seq=?",
        (trace_id, frame_id, seq),
    ).fetchone()
    if row is None:
        raise NotFound(f"快照 {frame_id}#{seq} 不存在")
    return _row_to_ref(row)


def find_by_call(
    trace_id: int,
    call_id: str,
    phase: str,
    *,
    frame_id: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[SnapshotRef]:
    """按 (call, phase) 找快照，跨帧查找时用它选子帧。

    实测每帧内 ``(call, phase)`` 唯一率为 162/162（3 组例外）与 340/340
    （1 组例外），例外全是"同一 call 重复 81 次的 input"，故调用方需处理多命中。
    """
    c = connect(conn)
    if frame_id:
        rows = c.execute(
            """SELECT * FROM snapshots
               WHERE trace_id=? AND frame_id=? AND call_id=? AND phase=?
               ORDER BY seq""",
            (trace_id, frame_id, call_id, phase),
        ).fetchall()
    else:
        rows = c.execute(
            """SELECT * FROM snapshots
               WHERE trace_id=? AND call_id=? AND phase=?
               ORDER BY frame_id, seq""",
            (trace_id, call_id, phase),
        ).fetchall()
    return [_row_to_ref(r) for r in rows]


def list_snapshots_of_frame(trace_id: int, frame_id: str, conn=None) -> list[SnapshotRef]:
    c = connect(conn)
    rows = c.execute(
        "SELECT * FROM snapshots WHERE trace_id=? AND frame_id=? ORDER BY seq",
        (trace_id, frame_id),
    ).fetchall()
    return [_row_to_ref(r) for r in rows]


def _row_to_ref(row: sqlite3.Row) -> SnapshotRef:
    return SnapshotRef(
        frame_id=row["frame_id"],
        seq=int(row["seq"]),
        phase=row["phase"],
        call_id=row["call_id"],
        is_main_frame=bool(row["is_main_frame"]),
        storage_kind=row["storage_kind"],
        byte_offset=int(row["byte_offset"]),
        byte_len=int(row["byte_len"]),
        captured_at=row["captured_at"],
    )


# ---------------------------------------------------------------------------
# events
# ---------------------------------------------------------------------------


def insert_events(trace_id: int, events: list[dict], conn=None) -> None:
    if not events:
        return
    c = connect(conn)
    c.executemany(
        """INSERT INTO events (trace_id, seq, kind, call_id, time, level, message, detail)
           VALUES (?,?,?,?,?,?,?,?)""",
        [
            (
                trace_id, e["seq"], e["kind"], e.get("call_id") or "",
                e.get("time"), e.get("level") or "", e.get("message") or "",
                e.get("detail") or "",
            )
            for e in events
        ],
    )


def list_events(
    trace_id: int,
    *,
    call_id: str | None = None,
    kind: str | None = None,
    limit: int = 500,
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    c = connect(conn)
    sql = "SELECT * FROM events WHERE trace_id=?"
    params: list[Any] = [trace_id]
    if call_id:
        sql += " AND call_id=?"
        params.append(call_id)
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    sql += " ORDER BY seq LIMIT ?"
    params.append(limit)
    return [dict(r) for r in c.execute(sql, params).fetchall()]


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------


def insert_frames(trace_id: int, frames: list[FrameInfo], conn=None) -> None:
    if not frames:
        return
    c = connect(conn)
    c.executemany(
        """INSERT INTO frames
             (trace_id, frame_id, is_main, page_id, url, parent_frame_id)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(trace_id, frame_id) DO UPDATE SET
             is_main=excluded.is_main, page_id=excluded.page_id,
             url=excluded.url, parent_frame_id=excluded.parent_frame_id""",
        [
            (trace_id, f.frame_id, int(f.is_main), f.page_id, f.url, f.parent_frame_id)
            for f in frames
        ],
    )


def list_frames(trace_id: int, conn=None) -> list[FrameInfo]:
    c = connect(conn)
    rows = c.execute(
        "SELECT * FROM frames WHERE trace_id=? ORDER BY is_main DESC, frame_id",
        (trace_id,),
    ).fetchall()
    return [
        FrameInfo(
            frame_id=r["frame_id"],
            is_main=bool(r["is_main"]),
            page_id=r["page_id"],
            url=r["url"],
            parent_frame_id=r["parent_frame_id"],
        )
        for r in rows
    ]


def list_snapshot_candidates(
    *,
    main_frames_only: bool = True,
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    """跨**全部 trace** 的快照候选清单（归档选择弹框的数据源）。

    为什么是一条 SQL 而不是"先列 trace、再逐个查帧、再逐个查快照"：
    19 份 trace × 4 帧 ≈ 76 次往返，而候选弹框是**每次点开都要跑**的。
    这里一次 JOIN 拿全，实测量级在数千行、毫秒级。

    ``main_frames_only``：默认只要主帧。子帧快照属于 iframe 内部文档，
    拿它当"一个 DOM 页面"归档会得到一张只有局部内容的页面 ——
    那不是用户想归档的东西。

    排序刻意是 **trace 倒序 + 帧 + seq**：最新导入的 trace 在最前面，
    与"刚导入就想归档"的实际使用顺序一致。
    """
    c = connect(conn)
    where = "WHERE f.is_main = 1" if main_frames_only else ""
    rows = c.execute(
        f"""SELECT s.trace_id, s.frame_id, s.seq, s.phase, s.call_id,
                   s.captured_at,
                   -- ★ 页面 URL 必须取 action 的，不能取 frames.url：
                   -- frames.url 只存"该帧首个非空 URL"，同一帧 goto 到别的页面后
                   -- 它仍是旧值，于是整份 trace 的页面身份都会被算成第一页。
                   COALESCE(a.page_url, f.url) AS page_url,
                   t.trace_key      AS trace_key,
                   t.original_name  AS original_name,
                   a.action_key     AS action_key,
                   a.method         AS method,
                   a.class          AS action_class,
                   a.selector       AS selector,
                   a.seq_no         AS seq_no,
                   a.error          AS action_error
              FROM snapshots s
              JOIN frames f ON f.trace_id = s.trace_id AND f.frame_id = s.frame_id
              JOIN traces t ON t.trace_id = s.trace_id
              LEFT JOIN actions a ON a.trace_id = s.trace_id AND a.call_id = s.call_id
              {where}
             ORDER BY s.trace_id DESC, s.frame_id, s.seq""",
        (),
    ).fetchall()
    return [dict(r) for r in rows]


__all__ = [
    "insert_trace", "get_trace", "get_trace_by_key", "list_traces",
    "delete_trace", "delete_trace_children",
    "insert_actions", "list_actions", "get_action",
    "insert_snapshots", "find_snapshot", "find_by_call", "list_snapshots_of_frame",
    "insert_events", "list_events",
    "insert_frames", "list_frames",
    "list_snapshot_candidates",
]
