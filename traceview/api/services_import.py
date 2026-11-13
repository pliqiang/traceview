"""trace 导入的统一入口 —— 四条上传方式共用一条落盘+解析路径。

四种来源，同一个终点::

    multipart（浏览器）        POST /api/traces          （已有）
    服务器本地路径（CI）        POST /api/traces/import-path
    HTTP(S) 下载（Jenkins）     POST /api/traces/import-url
    MCP 工具                    trace_upload（见 routes_mcp.py）

★ 为什么必须"共用一条路径"：导入要保证三件不变量——**幂等**（同 sha256
不重复解析）、**原子**（``.partial`` 目录 + rename）、**缓存失效**
（``cache.clear(trace_key)``）。任何一条入口自己实现，就必然漏掉其中一项。
这个文件就是那"一条路径"。

三条输入约束（上传是本服务唯一"别人能让我干活"的入口）:

1. **字节上限** —— 流式计数，超过立刻中断并删临时文件；不做"先收完再看"。
2. **sha256 是身份** —— 落盘前先算，算完才决定是"新 trace"还是"已有"。
   这样重复上传的代价是"读一遍 + 算哈希"，而不是"解析两遍"。
3. **路径白名单** —— 只有 ``TRACEVIEW_IMPORT_ROOT`` 里的文件能按路径导入。
   不开放任意路径：那等于给 API 一个文件存在性探针，而错误信息会泄漏结果。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import IO

from traceview.model import ParseError
from traceview.parse import events
from traceview.parse.zip_reader import open_zip
from traceview.settings import get_settings
from traceview.store import cache, db, index_db, layout, writer

#: 单次读的块大小。64KB 是"内存占用可忽略"与"系统调用次数合理"的折中：
#: 1MB 文件 → 16 次读；512MB 文件 → 8192 次，仍然远低于逐字节。
_CHUNK = 65536


class TooLarge(ParseError):
    """超过字节上限。单独一个类型，好让路由翻成 413 而不是 422。"""


class ImportRejected(ParseError):
    """输入本身不合法（不是 zip、路径越界、URL 不允许）。翻成 422/403。"""


# ---------------------------------------------------------------------------
# 落盘（唯一写 raw/ 的地方）
# ---------------------------------------------------------------------------


def ingest_stream(stream: IO[bytes], original_name: str) -> dict:
    """把流写进 ``raw/`` 并解析，返回 trace 概要。

    流程（每一步失败都在 ``finally`` 里清掉临时文件）::

        临时文件 → 边写边算 sha256 → 超限即中止
                 → 移到 raw/{sha}.zip（已存在则丢弃临时文件，幂等）
                 → 已有完整数据？直接返回（跳过解析）
                 → 解析 + 落盘 + 失效缓存
    """
    settings = get_settings()
    limit = settings.max_trace_bytes
    layout.ensure_root()

    fd, tmp_name = tempfile.mkstemp(suffix=".zip.part", dir=str(layout.root()))
    tmp_path = Path(tmp_name)
    digest = hashlib.sha256()
    total = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise TooLarge(
                        f"文件超过上限 {limit // (1024 * 1024)}MB"
                        f"（TRACEVIEW_MAX_TRACE_MB）"
                    )
                digest.update(chunk)
                out.write(chunk)
        if total == 0:
            raise ImportRejected("上传内容为空")

        trace_key = digest.hexdigest()
        return _ingest_raw_path(tmp_path, trace_key, original_name, move=True)
    finally:
        tmp_path.unlink(missing_ok=True)


def ingest_file(path: Path, original_name: str | None = None) -> dict:
    """按服务器本地路径导入。**只接受白名单目录内的文件**。"""
    resolved = _resolve_allowed(path)
    name = original_name or resolved.name
    expected = resolved.stat().st_size
    limit = get_settings().max_trace_bytes
    if expected > limit:
        raise TooLarge(f"文件 {expected} 字节，超过上限 {limit // (1024 * 1024)}MB")

    with resolved.open("rb") as fh:
        return ingest_stream(fh, name)


def ingest_url(url: str, original_name: str | None = None) -> dict:
    """按 URL 下载导入。

    ★ 只允许 http/https。不禁止"指向本机地址"是**刻意的**：这正是
    CI/Jenkins 的常见形态（trace 由同机上的另一服务产出）。代价是这成了
    SSRF 面——但本服务本来就绑回环、无鉴权体系，把它当成"内网工具"而非
    "公网服务"是一致的前提。若将来要绑 0.0.0.0，必须先加 host 白名单。
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ImportRejected(f"只支持 http/https，收到 {parsed.scheme or '（空）'}")
    if not parsed.netloc:
        raise ImportRejected("URL 缺少主机名")

    name = original_name or (Path(parsed.path).name or "download.zip")
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 - scheme 已限定
            declared = resp.headers.get("Content-Length")
            limit = get_settings().max_trace_bytes
            if declared and declared.isdigit() and int(declared) > limit:
                raise TooLarge(
                    f"远端声明 {declared} 字节，超过上限 {limit // (1024 * 1024)}MB"
                )
            return ingest_stream(resp, name)
    except urllib.error.HTTPError as exc:
        raise ImportRejected(f"下载失败 HTTP {exc.code}: {url}") from None
    except urllib.error.URLError as exc:
        raise ImportRejected(f"下载失败：{exc.reason}") from None
    except TimeoutError:
        raise ImportRejected(f"下载超时（60s）：{url}") from None


def _resolve_allowed(path: Path) -> Path:
    """校验路径在白名单目录内，返回 resolve 后的绝对路径。

    ``Path.resolve()`` 会解开 ``..`` 与符号链接 —— 这一步是必须的：
    只做字符串前缀比较会被 ``/allowed/../../etc/passwd`` 绕过。
    """
    root = get_settings().import_root
    if not root:
        raise ImportRejected(
            "按路径导入未启用（需设置 TRACEVIEW_IMPORT_ROOT 指定允许的目录）"
        )
    root_path = Path(root).resolve()
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise ImportRejected(f"无法解析路径：{exc}") from None

    # is_relative_to 而不是 startswith：/allowed2 不该匹配 /allowed
    if not resolved.is_relative_to(root_path):
        raise ImportRejected(f"路径不在允许的目录内（{root_path}）")
    if not resolved.is_file():
        raise ImportRejected("不是文件或不存在")
    return resolved


def _ingest_raw_path(tmp_path: Path, trace_key: str, original_name: str, *, move: bool) -> dict:
    """把临时文件变成 ``raw/{trace_key}.zip`` 并解析。幂等。"""
    dest = layout.raw_zip(trace_key)
    existing = index_db.get_trace_by_key(trace_key)

    if existing is None or not writer.is_complete(trace_key):
        if move:
            # 已存在同名 raw（同内容，之前 parse 失败过）→ 覆盖它
            if dest.exists():
                dest.unlink()
            shutil.move(str(tmp_path), str(dest))
        else:  # pragma: no cover - 保留给将来的"不移动"调用方
            shutil.copyfile(tmp_path, dest)
    else:
        # 幂等命中：任何残留的 .partial 目录都是上次崩溃的垃圾，
        # 留着会让下一次 re-import 误判"另一个导入正在进行"。
        shutil.rmtree(layout.partial_dir(trace_key), ignore_errors=True)
        return existing

    db.init_schema()
    z = open_zip(dest)
    try:
        result = events.parse(z, trace_key)
    except ParseError as exc:
        # 原始 zip 保留（便于排查），DB 记一条 failed 让人能看见
        index_db.insert_trace(
            trace_key=trace_key, original_name=original_name, status="failed",
            action_count=0, snapshot_count=0, warning_count=0, frame_count=0,
            parser_version=writer.PARSER_VERSION, error=str(exc),
        )
        raise
    finally:
        z.close()

    cache.clear(trace_key)
    out = writer.write_trace(result, original_name)
    out["deduplicated"] = False
    return out


def existing_by_key(trace_key: str) -> dict | None:
    """给调用方查"这个 key 导入过吗"（上传接口用于报告幂等命中）。"""
    if writer.is_complete(trace_key):
        return index_db.get_trace_by_key(trace_key)
    return None


def reparse(trace_id: int) -> dict:
    """用**当前解析器**重新解析已有 trace，保持 ``trace_id`` 不变。

    为什么需要这个入口：``_ingest_raw_path`` 在幂等命中时直接返回已有记录、
    **不重新解析** —— 这是对的设计（重复上传不该重算），但也意味着"解析器
    改进了"这件事对**存量 trace 永远不生效**。没有这个入口，验收时就只能
    删掉重传，而用户数据不该为了升级被删。

    顺序刻意是「先解析、后写库」：

    1. ``open_zip`` + ``events.parse``（纯读，失败就抛，库和目录都不动）；
    2. ``cache.clear`` + ``services_resource_index.invalidate``（渲染缓存也要
       失效，否则新解析出的 URL/CSS 索引还被旧产物挡着）；
    3. ``writer.write_trace``（原子：``.partial`` → rename，单事务提交）。

    解析失败时旧数据**完全不受影响** —— 这是"先解析"的全部意义。
    """
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]
    raw = layout.raw_zip(trace_key)
    if not raw.is_file():
        raise ParseError(f"原始 zip 缺失：{trace_key[:12]}（只剩派生数据，无法重解析）")

    z = open_zip(raw)
    try:
        result = events.parse(z, trace_key)
    finally:
        z.close()

    cache.clear(trace_key)
    from traceview.api import services_resource_index

    services_resource_index.invalidate(trace_key)
    out = writer.write_trace(result, trace["original_name"])
    out["reparsed"] = True
    out["deduplicated"] = False
    return out


__all__ = [
    "TooLarge",
    "ImportRejected",
    "ingest_stream",
    "ingest_file",
    "ingest_url",
    "reparse",
    "existing_by_key",
]
