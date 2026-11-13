"""资源索引的构建、缓存与读取（``api/services_resource_index.py``）。

分两层：

- ``parse/resources.py``：纯函数，从**已打开的 zip** 造 ``URL → sha1`` 与 CSS 包
- 本文件：带缓存的读取入口，负责定位/打开/关闭 zip、把句柄交给 parse 层

★ **为什么在 api 层而不是 store 层**（2026-11-13 分类修正）：
  原文件住在 ``store/resource_index.py``，顶层 import ``parse.resources``，
  而 ``store/__init__.py`` 的文件头明确写着「不依赖 view / api / parse」，
  依赖方向矩阵里 ``ALLOWED["store"]`` 也不含 ``parse``。它做的事其实是
  **编排**（打开 zip → 调解析纯函数 → 读写缓存），不是数据访问，
  放在 store 是分类错误。现在移到 api（``ALLOWED["api"]`` 含 parse + store），
  两处既存违规一起消失，矩阵可以真正零豁免。

★ 同时修掉 ``parse → store``：``read_css_bundle`` 曾惰性 import
  ``store.layout`` 来定位原始 zip。现在路径解析收归本文件，
  parse 层只认 ``ZipFile`` 句柄，不再知道数据存在磁盘哪里。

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
    """打开一次 zip，把**同一个句柄**交给两个 parse 纯函数。

    ★ 旧实现打开两次：``build_indexes`` 一次，``read_css_bundle`` 通过
      ``trace_key`` 自己再 ``open_zip`` 一次。合并后少一次 IO，且职责
      边界清楚了 —— 谁打开谁关闭，parse 层不碰文件生命周期。
    """
    try:
        z = open_zip(layout.raw_zip(trace_key))
    except Exception:
        return {}, {}
    try:
        index, mimes = build_indexes(z)
        css = read_css_bundle(z, index, mimes=mimes)
    finally:
        z.close()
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
