"""资源索引的构建、缓存与读取。

分两层：

- ``parse/resources.py``：纯函数，扫 zip 造 ``URL → sha1``
- ``store/resource_index.py``（本文件）：带缓存的读取入口

**缓存落盘**（``traces/{key}/render_index.json``）而不是只放内存：
进程重启后第一次渲染不用再扫 394 行 network + 读 40 个 CSS。
实测这部分约 25ms，单次不多，但渲染是每屏都发生的操作。
"""
from __future__ import annotations

import json

from traceview.parse.resources import build_indexes, read_css_bundle
from traceview.parse.zip_reader import open_zip
from traceview.store import layout

#: 内存缓存：trace_key → (url_index, css_bundle)
_CACHE: dict[str, tuple[dict[str, str], dict[str, str]]] = {}
_CACHE_MAX = 8

#: 磁盘缓存格式版本。
#:
#: ★ 必须存在：``render_index.json`` 的键是 **trace_key（zip 内容哈希）**，
#: 而它的内容会随**代码**变化 —— 缓存键表达不了这一点。改了 CSS 判定逻辑
#: 却不换版本，存量 trace 会一直用旧产物，表现就是"代码修好了、界面没变"。
#: 版本不符时当作没缓存，重新构建并覆盖。
#:
#: 版本历史：
#: - 1（隐式）：只按条目名 ``.css`` 后缀判 CSS
#: - 2：改为「mimeType 或后缀」双判，limit 40 → 64
_CACHE_VERSION = 2


def get(trace_key: str) -> tuple[dict[str, str], dict[str, str]]:
    """返回 ``(url_index, css_bundle)``，必要时构建并落盘。"""
    hit = _CACHE.get(trace_key)
    if hit is not None:
        return hit

    cached = _read_disk(trace_key)
    if cached is not None:
        _remember(trace_key, cached)
        return cached

    built = _build(trace_key)
    _write_disk(trace_key, built)
    _remember(trace_key, built)
    return built


def invalidate(trace_key: str) -> None:
    """trace 删除或重导入时调用。"""
    _CACHE.pop(trace_key, None)


def _build(trace_key: str) -> tuple[dict[str, str], dict[str, str]]:
    try:
        z = open_zip(layout.raw_zip(trace_key))
    except Exception:
        return {}, {}
    try:
        index, mimes = build_indexes(z)
    finally:
        z.close()
    css = read_css_bundle(trace_key, index, mimes=mimes)
    return index, css


def _read_disk(trace_key: str) -> tuple[dict[str, str], dict[str, str]] | None:
    path = layout.render_cache_json(trace_key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    # 版本不符 → 视为没有缓存（旧产物用旧逻辑生成，可能缺样式表）
    if data.get("version") != _CACHE_VERSION:
        return None
    index = data.get("url_index")
    css = data.get("css")
    if not isinstance(index, dict) or not isinstance(css, dict):
        return None
    return index, css


def _write_disk(trace_key: str, value: tuple[dict[str, str], dict[str, str]]) -> None:
    index, css = value
    path = layout.render_cache_json(trace_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(
            json.dumps(
                {"version": _CACHE_VERSION, "url_index": index, "css": css},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError:
        # 缓存写不进去不影响功能，下次重新构建即可
        pass


def _remember(trace_key: str, value: tuple[dict[str, str], dict[str, str]]) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)), None)
    _CACHE[trace_key] = value


def clear() -> None:
    _CACHE.clear()


__all__ = ["get", "invalidate", "clear"]
