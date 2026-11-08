"""从 ``trace.trace`` 抽出 screencast 帧 —— 每帧就是当时那一屏的**真实截图**。

Playwright 在 trace 里以 ``screencast-frame`` 事件记录"页面被画出来的样子"，
图片本身落在 ``resources/`` 下（jpeg）。实测 ``5a02c4ee``：286 帧、单帧 24KB、
1920×960。

为什么走这条路而不是"服务端把 HTML 渲染一遍再截图"：

- **像素是真的**：字体、图片、抗锯齿都是当时那一帧，不是我们重排的近似。
- **零渲染成本**：直接从 zip 读字节，不需要 Chromium。
- **小**：24KB 一张，AI 看得起。

代价：**只有开了 screenshots 的 trace 才有**。实测 6 个真实样本里 3 个是
0 帧（``ab005b51`` / ``32e052e5`` / ``b4a30bc5``），所以调用方必须处理
"这个 trace 没有录屏"这种情况，不能假设一定有。
"""
from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator

from traceview.parse.zip_reader import iter_lines, trace_chunks

#: 只用做行级预筛，避免对 20 万行 frame-snapshot 逐行 json.loads。
_MARK = b"screencast-frame"


def iter_frames(z: zipfile.ZipFile) -> Iterator[dict]:
    """按文件顺序产出 ``{ts, name, width, height}``。

    ``name`` 是 zip 内资源名的那一段（Playwright 就把它填在 ``sha1`` 字段里，
    虽然值其实是 ``page@xxx-<wallTimeMs>.jpeg``，不是真正的 sha1）。
    """
    for chunk in trace_chunks(z):
        for line in iter_lines(z, chunk):
            if not line or _MARK not in line:
                continue
            try:
                obj = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if obj.get("type") != "screencast-frame":
                continue
            ts = obj.get("timestamp")
            name = obj.get("sha1")
            if ts is None or not name:
                continue
            yield {
                "ts": float(ts),
                "name": str(name),
                "width": int(obj.get("width") or 0),
                "height": int(obj.get("height") or 0),
            }


def list_frames(z: zipfile.ZipFile) -> list[dict]:
    return list(iter_frames(z))


def pick_frame(frames: list[dict], target_ts: float | None, *, mode: str = "nearest") -> dict | None:
    """挑出最接近 ``target_ts`` 的那一帧。

    ``mode``:
      - ``nearest``：绝对时间差最小。**默认**——实测 ``call@85`` 的 after 时刻
        与最近帧差 +64ms，那一帧里"企业"已经选中，就是我们要的状态。
      - ``before``：取 ``ts <= target`` 的最后一帧。用于"操作发生前页面长什么样"，
        不会误拿操作之后才画出来的帧。

    ``target_ts`` 为 None（例如不针对具体动作）时返回最后一帧：调用方多半
    想要"当前状态"。
    """
    if not frames:
        return None
    if target_ts is None:
        return frames[-1]

    if mode == "before":
        earlier = [f for f in frames if f["ts"] <= target_ts]
        return earlier[-1] if earlier else frames[0]

    return min(frames, key=lambda f: abs(f["ts"] - target_ts))


def delta_ms(frame: dict, target_ts: float | None) -> float | None:
    """帧时间与目标时刻的差（正数=帧画得更晚）。"""
    if target_ts is None:
        return None
    return round(frame["ts"] - target_ts, 1)


__all__ = ["iter_frames", "list_frames", "pick_frame", "delta_ms"]
