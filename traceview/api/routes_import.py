"""对外 HTTP 接口：上传 / 列表 / 详情 / 删除。

**同步解析**：实测 19.6MB 的 trace 读取 46ms + 写 34ms，整体在数百毫秒内，
没有必要引入异步状态机——多一个 async 状态就多一套轮询/重试/超时语义。

四种导入来源共用 ``services_import`` 的一条落盘路径（幂等 + 原子 + 失效缓存
这三条不变量只实现一次）::

    POST /api/traces               multipart（浏览器直接拖文件）
    POST /api/traces/import-path   服务器本地文件（CI 产物已在盘上）
    POST /api/traces/import-url    远端 HTTP（Jenkins 归档 URL）
"""
from __future__ import annotations

from fastapi import APIRouter, File, Query, UploadFile
from pydantic import BaseModel, Field

from traceview.api import services_import
from traceview.model import AlreadyImporting, NotFound, ParseError
from traceview.settings import get_settings
from traceview.store import cache, index_db, layout, writer

router = APIRouter(prefix="/api/traces", tags=["traces"])


# ---------------------------------------------------------------------------
# 上传（三种来源）
# ---------------------------------------------------------------------------


@router.post("")
def upload_trace(file: UploadFile = File(...)):
    """上传 trace.zip 并**同步解析**，返回终态。

    幂等：同 trace_key 且数据完整 → 直接返回已有记录，不重复解析。
    超限（``TRACEVIEW_MAX_TRACE_MB``）→ 413；不是合法 zip → 422。

    ★ 用 ``def`` 而不是 ``async def``：Starlette 已把上传内容落到临时文件，
    这里的循环是**同步磁盘读 + 哈希 + 解析**（几百毫秒到几秒）。写成 async
    会让它占住事件循环，把并发的列表请求一起拖慢；同步 def 会进线程池。
    """
    raw_name = file.filename or "upload.zip"
    return services_import.ingest_stream(file.file, raw_name)


class ImportPathBody(BaseModel):
    """按服务器本地路径导入。

    ``path`` 必须是 ``TRACEVIEW_IMPORT_ROOT`` 里的文件（解析 + 白名单校验在
    service 里做）。故意不提供"目录批量导入"：一次请求导入 N 个 zip
    会让"这个请求失败了"变成"第几个失败了、其余成功了吗"。
    """

    path: str = Field(min_length=1, description="服务器上的 zip 绝对路径或相对 IMPORT_ROOT 的路径")
    original_name: str = Field(default="", description="列表里显示的名字，留空用文件名")


class ImportUrlBody(BaseModel):
    """按 URL 下载导入（CI/Jenkins 场景）。只支持 http/https。"""

    url: str = Field(min_length=1, description="trace.zip 的可下载地址")
    original_name: str = Field(default="", description="列表里显示的名字，留空用 URL 末段")


@router.post("/import-path")
def import_from_path(body: ImportPathBody):
    """从服务器本地文件导入。

    为什么需要它：CI 里 trace 已经落在 agent 的磁盘上（Jenkins workspace），
    再让 CI 把它 base64 塞进 multipart 是纯浪费——几十 MB 的文件要走一遍
    内存编码。直接给路径，服务自己读。
    """
    from pathlib import Path

    return services_import.ingest_file(
        Path(body.path), body.original_name or None
    )


@router.post("/import-url")
def import_from_url(body: ImportUrlBody):
    """从 URL 下载导入。

    ★ 这是唯一"服务主动出网"的端点。绑回环是本功能的前提；
    要绑 0.0.0.0 之前必须先给这里加 host 白名单（见 services_import 的注释）。
    """
    return services_import.ingest_url(body.url, body.original_name or None)


# ---------------------------------------------------------------------------
# 列表 / 详情 / 删除
# ---------------------------------------------------------------------------


@router.get("")
def list_traces(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    """列表。附带原始 zip 的字节数 —— 表格里"大小"一列要真实数据。

    刻意只用 ``stat()``（不读文件）：6 个 trace 各自一次元数据查询约 0.1ms。

    ★ 一并返回 ``max_trace_bytes``：前端要用**真实上限**提示，而不是自己
    写死一个数。曾经客户端硬拦 200MB、后端允许 512MB，于是一份 300MB 的
    合法 trace 会被界面挡掉并给出错误理由。
    """
    from traceview.store import db

    db.init_schema()
    result = index_db.list_traces(page=page, page_size=page_size)
    for item in result["items"]:
        zip_path = layout.raw_zip(item["trace_key"])
        try:
            item["size_bytes"] = zip_path.stat().st_size
        except OSError:
            item["size_bytes"] = None
    result["max_trace_bytes"] = get_settings().max_trace_bytes
    return result


@router.get("/{trace_id}")
def get_trace(trace_id: int):
    return index_db.get_trace(trace_id)


@router.delete("/{trace_id}")
def delete_trace(trace_id: int):
    """删除 trace：DB 行 + 目录 + 原始 zip。

    ``.partial`` 目录存在说明有导入正在进行，此时返回 409 而不是删一半。
    """
    trace = index_db.get_trace(trace_id)
    trace_key = trace["trace_key"]
    if layout.partial_dir(trace_key).exists():
        raise AlreadyImporting(f"trace {trace_key[:12]} 正在导入，不能删除")

    index_db.delete_trace(trace_id)
    cache.clear(trace_key)
    writer.delete_files(trace_key)
    return {"deleted": trace_id, "trace_key": trace_key}


@router.post("/{trace_id}/reparse")
def reparse_trace(trace_id: int):
    """用**当前解析器**重新解析这个 trace（``trace_id`` 不变）。

    ★ 为什么必须有这个端点：导入是幂等的（同 sha256 命中就直接返回、不重解析），
    所以解析层的任何改进对**已导入的 trace 都不会自动生效**。没有它，
    "修好了解析器"就只能靠删了重传来验证 —— 而用户数据不该为升级被删。

    幂等命中路径（``ingest_stream``）**不变**：重复上传仍然不重算。
    重解析是显式动作，由人/CI 决定何时付这个代价。

    失败语义：解析在写库**之前**完成，所以 zip 坏了/格式不认识时抛 422，
    旧数据一行不动。
    """
    return services_import.reparse(trace_id)


__all__ = ["router"]
