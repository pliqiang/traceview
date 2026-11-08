"""命令行入口：``python -m traceview.parse <zip>``

用途：不启 HTTP 也能验证解析与落盘是否正确。阶段 A 的验收就靠它。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from traceview.parse import events
from traceview.parse.zip_reader import open_zip
from traceview.store import db, index_db, writer


def main(argv: list[str] | None = None) -> int:
    args = (argv if argv is not None else sys.argv)[1:]
    if not args:
        print("用法: python -m traceview.parse <trace.zip> [--dry-run]")
        return 2
    path = Path(args[0])
    dry = "--dry-run" in args
    if not path.is_file():
        print(f"文件不存在: {path}")
        return 2

    z = open_zip(path)
    try:
        result = events.parse(z, path.stem)
    finally:
        z.close()

    summary = {
        "actions": len(result.actions),
        "frames": len(result.frames),
        "snapshots": len(result.snapshots),
        "events": len(result.events),
        "warnings": len(result.warnings),
        "event_kinds": _count_kinds(result.events),
        "noise_actions": sum(1 for a in result.actions if a.get("noise")),
        "frame_id_filled": sum(1 for a in result.actions if a.get("frame_id")),
        "max_input_seqs": max((len(a.get("input_seqs") or []) for a in result.actions), default=0),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if dry:
        return 0

    db.init_schema()
    trace = writer.write_trace(result, path.name)
    print(json.dumps({"trace_id": trace["trace_id"], "status": trace["status"]},
                     ensure_ascii=False, indent=2))
    return 0


def _count_kinds(events: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in events:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    return counts


if __name__ == "__main__":
    raise SystemExit(main())
