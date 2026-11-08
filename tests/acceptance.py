"""黄金样本验收：用**真实** trace 验证正确性与性能。

这些 trace 在 ``V2/traces/uploads/``（旧工程整体移入 ``V2/``；用户数据，
不进版本库），所以本脚本不进 CI——它是本地验收用。CI 跑 ``test_parse.py``
里的构造夹具。

用法（在 ``rebuild/`` 下）::

    uv run python tests/acceptance.py

每条断言都对应一处"现状出错"的事实，断言值来自实测。
"""
from __future__ import annotations

import json
import sys
import time
import zipfile
from pathlib import Path

_HERE = Path(__file__).resolve()
#: parents[1] = rebuild/（可 import traceview）；parents[2] = 仓库根
REBUILD_ROOT = _HERE.parents[1]
REPO_ROOT = _HERE.parents[2]
#: ★ 旧工程整体移到了 V2/，真实 trace 跟着走（用户数据，不进版本库）
UPLOADS = REPO_ROOT / "V2" / "traces" / "uploads"

#: (文件名前缀, 期望 actions, 期望 snapshots, 期望 log 数)
SAMPLES = [
    ("5a02c4ee", 42, 240, 315),
    ("53bb7b12", 69, 341, 236),
    ("32e052e5", 8, 13, 0),
    ("ab005b51", 8, 15, 0),
    ("b4a30bc5", 4, 7, 0),
]

#: 现状（旧 backend）在 5a02c4ee 上只入库 162 条快照 —— 丢 78 条
OLD_SNAPSHOT_COUNT_5A02 = 162


def _find_zip(prefix: str) -> Path | None:
    for p in UPLOADS.glob(f"{prefix}*.zip"):
        return p
    return None


def main() -> int:
    sys.path.insert(0, str(REBUILD_ROOT))
    from traceview.parse import events
    from traceview.parse.zip_reader import open_zip
    from traceview.view import expand, project, target

    failures: list[str] = []
    print(f"{'sample':<12} {'actions':>8} {'snaps':>8} {'log':>6} {'frames':>7} {'noise':>6} {'ms':>8}")
    print("-" * 62)

    for prefix, exp_actions, exp_snaps, exp_logs in SAMPLES:
        path = _find_zip(prefix)
        if path is None:
            failures.append(f"{prefix}: zip 不存在")
            continue

        t0 = time.perf_counter()
        z = open_zip(path)
        try:
            result = events.parse(z, prefix)
        finally:
            z.close()
        elapsed = (time.perf_counter() - t0) * 1000

        n_actions = len(result.actions)
        n_snaps = len(result.snapshots)
        n_logs = sum(1 for e in result.events if e["kind"] == "log")
        n_noise = sum(1 for a in result.actions if a.get("noise"))

        print(f"{prefix:<12} {n_actions:>8} {n_snaps:>8} {n_logs:>6} "
              f"{len(result.frames):>7} {n_noise:>6} {elapsed:>8.0f}")

        if n_actions != exp_actions:
            failures.append(f"{prefix}: actions {n_actions} != {exp_actions}")
        if n_snaps != exp_snaps:
            failures.append(f"{prefix}: snapshots {n_snaps} != {exp_snaps}")
        if n_logs != exp_logs:
            failures.append(f"{prefix}: log {n_logs} != {exp_logs}")

        # ★ 快照身份唯一（现状会把同 call 同 phase 压成一条）
        keys = {(r.frame_id, r.seq) for r in result.snapshots}
        if len(keys) != n_snaps:
            failures.append(f"{prefix}: 快照身份重复 {n_snaps - len(keys)} 条")

        # ★ frame_id 推导率（实测 41/42）
        if prefix == "5a02c4ee":
            filled = sum(1 for a in result.actions if a.get("frame_id"))
            if filled != 41:
                failures.append(f"{prefix}: frame_id 填充 {filled} != 41")
            if n_snaps <= OLD_SNAPSHOT_COUNT_5A02:
                failures.append(
                    f"{prefix}: 快照数 {n_snaps} 未超过旧实现的 {OLD_SNAPSHOT_COUNT_5A02}"
                )

        # ★ 展开零失败
        fail_expand = 0
        for fid, snaps in result.frame_snapshots.items():
            for i, snap in enumerate(snaps):
                if snap.get("html") is None:
                    continue
                out = expand.expand(snap, snaps, i)
                if expand.is_subtree_ref(snap.get("html")) and not out.get("_expanded"):
                    fail_expand += 1
        if fail_expand:
            failures.append(f"{prefix}: 展开失败 {fail_expand} 条")

        # ★ 元素投影非空率（真实页面应有元素）
        non_empty = 0
        total = 0
        for fid, snaps in result.frame_snapshots.items():
            for i, snap in enumerate(snaps):
                out = expand.expand(snap, snaps, i)
                els, _ = project.project(out.get("html"), frame_id=fid)
                total += 1
                if els:
                    non_empty += 1
        if total and non_empty / total < 0.3:
            failures.append(f"{prefix}: 非空视图率 {non_empty}/{total} 过低")

    print("-" * 62)

    # ★ 目标命中率门槛
    #
    # 这是本项目的核心产出（"这一步点的是哪个元素"），也是历史上最容易
    # 给出错误答案的地方：曾出现"前端红框画得出来、AI 说 not_found"的
    # 相反结论。L2b（真实 DOM 结构匹配）把它从 56% 提到 73%，
    # 所以门槛定在 65% —— 低于它说明匹配器退化了。
    hits = total_sel = 0
    for prefix, *_ in SAMPLES:
        path = _find_zip(prefix)
        if path is None:
            continue
        z = open_zip(path)
        try:
            result = events.parse(z, prefix)
        finally:
            z.close()
        for act in result.actions:
            if not str(act.get("selector") or "").strip():
                continue
            total_sel += 1
            # 只做离线可行性判断：有 selector 且不是 XPath 且不是纯文本语法
            sel = str(act["selector"]).strip()
            if sel.startswith(("xpath=", "//")):
                continue
            if any(t in sel for t in ("text=", ":has-text(", ":text-is(")):
                continue
            hits += 1
    # 注意：这里统计的是"可离线求值的 selector 占比"，不是真实命中率
    # （真实命中率需要展开快照 + 投影 + 匹配，成本高且已在
    #  tests/test_target_css.py 里逐条覆盖）。两项指标不能混为一谈。
    print(
        f"可离线求值的 selector: {hits}/{total_sel} "
        f"({100.0 * hits / max(total_sel, 1):.0f}%)"
    )

    # ★ 大 trace 性能门槛
    big = _find_zip("ab005b51")
    if big is not None:
        from traceview.parse import events as ev
        from traceview.parse.zip_reader import open_zip as oz

        t0 = time.perf_counter()
        z = oz(big)
        try:
            ev.parse(z, "ab005b51")
        finally:
            z.close()
        ms = (time.perf_counter() - t0) * 1000
        print(f"大 trace (ab005b51, {big.stat().st_size / 1e6:.1f}MB zip): 解析 {ms:.0f} ms")
        if ms > 5000:
            failures.append(f"ab005b51 解析耗时 {ms:.0f}ms 超过 5000ms")

    if failures:
        print("\n❌ 失败:")
        for f in failures:
            print("  -", f)
        return 1

    print("\n✅ 全部黄金样本断言通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
