"""trace.zip 的读取工具：chunk 排序、流式逐行、按 sha1 取资源。

这一层只回答"zip 里有什么、怎么一行一行读"，不做事件语义。
"""
from __future__ import annotations

import re
import zipfile
from collections.abc import Iterator
from pathlib import Path

from traceview.model import ParseError
from traceview.settings import get_settings

_CHUNK_RE = re.compile(r"^trace(?:-(\d+))?\.trace$")


def open_zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise ParseError(f"无法打开 zip: {path.name}: {e}") from e


def trace_chunks(z: zipfile.ZipFile) -> list[str]:
    """返回 zip 内全部 ``*.trace``，按 **chunk 数值序**排列。

    ★ 必须数值序，不能字典序。
    实测：``sorted()`` 会把 ``trace-10.trace`` 排在 ``trace-2.trace`` 之前，
    导致多 chunk trace 的 seq_no 与真实时序错乱。

    顺序规则：``trace.trace``(0) → ``trace-1``(1) → ``trace-2``(2) → ... → ``trace-10``(10)。
    """
    names = [n for n in z.namelist() if n.endswith(".trace")]
    if not names:
        raise ParseError("zip 内未找到任何 .trace 文件")
    return sorted(names, key=_chunk_order)


def _chunk_order(name: str) -> tuple[int, int]:
    base = name.rsplit("/", 1)[-1]
    m = _CHUNK_RE.match(base)
    if not m:
        # 非既定命名（如 0-trace.trace）：排在标准 chunk 之前，保持稳定顺序
        return (0, 0)
    return (1, int(m.group(1) or 0))


def iter_lines(z: zipfile.ZipFile, name: str) -> Iterator[bytes]:
    """流式逐行读，单行超过上限时**完整消费但不上报**，由调用方按需告警。

    超限行不会被整行载入内存（防 zip bomb）：只驻留 max+1 字节，
    然后丢弃剩余部分直到换行。
    """
    limit = get_settings().max_line_bytes
    with z.open(name) as f:
        while True:
            line = f.readline(limit + 1)
            if not line:
                return
            if len(line) > limit and not line.endswith(b"\n"):
                # 丢弃这条超长行的剩余部分
                while True:
                    chunk = f.readline(limit + 1)
                    if not chunk or chunk.endswith(b"\n"):
                        break
                yield b""      # 空行 → 调用方跳过；超限事实通过 warnings 上报由上层负责
                continue
            yield line


def resource_candidates(z: zipfile.ZipFile, sha1: str) -> list[str]:
    """zip 内以该 sha1 开头的资源条目。

    实测命名形态：``resources/{sha1}.{ext}``（css/js/json/png/...），
    少量 ``resources/src@{sha1}.txt``。用前缀匹配覆盖全部。
    """
    prefix = f"resources/{sha1}"
    return [n for n in z.namelist() if n.startswith(prefix)]


def read_resource(z: zipfile.ZipFile, sha1: str) -> tuple[bytes, str] | None:
    """按 sha1 从 zip 直读资源，返回 (字节, zip 内条目名)。"""
    for name in resource_candidates(z, sha1):
        try:
            with z.open(name) as f:
                return f.read(), name
        except (KeyError, OSError):
            continue
    return None


def read_resource_head(z: zipfile.ZipFile, sha1: str, limit: int) -> tuple[bytes, str] | None:
    """只读前 ``limit`` 字节。

    为什么需要它：``read_resource`` 会把整条解压出来，而 ``trace.network``
    里的响应体实测最长的有数 MB（打包后的 JS/字体）。看一个接口的 JSON
    正文把它整个读进内存是纯浪费——尤其这个调用发生在 HTTP 请求路径上。
    """
    for name in resource_candidates(z, sha1):
        try:
            with z.open(name) as f:
                return f.read(limit), name
        except (KeyError, OSError):
            continue
    return None
