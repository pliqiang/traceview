"""资源索引：URL → sha1 → zip 内文件。

旧系统为此维护一张 ``dict[url, sha1]`` 并在进程内缓存（`trace_file_cache`）。
这里更省：**不做反向表，只做两条单向构造**。

实测（trace1，394 条 resource-snapshot）：

- 166 条带 ``response.content._sha1``，**166/166 都能在 zip 里直接找到
  ``resources/{_sha1}``** —— 所以 sha1 就是文件名，取字节不需要任何索引。
- 剩下 228 条没有 ``_sha1``（多为重定向/304/预检），它们本来就没有字节可给。

于是 URL 索引只在**渲染期**用一次：把 DOM 里的 ``src``/``href`` 映射到
sha1。构建成本 13ms（394 行 JSON），随快照缓存一起放 LRU。
"""
from __future__ import annotations

import json
import zipfile
from urllib.parse import urlparse

from traceview.parse.zip_reader import open_zip, read_resource
from traceview.settings import get_settings


def build_url_index(z: zipfile.ZipFile) -> dict[str, str]:
    """扫 ``trace.network``，返回 ``URL → sha1``。

    键有三个层次，供渲染器按精度递降尝试：

    - 完整 URL 去掉 query/fragment（``https://x/a.css``）
    - 路径（``/a.css``）
    - ``/__tail__/{basename}``（CDN 与页面不同域时的兜底）
    """
    return build_indexes(z)[0]


def build_indexes(z: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, str]]:
    """一次扫描同时产出 ``(URL → sha1, sha1 → mimeType)``。

    ★ 为什么 mime 表必须一起产出：**条目名不一定有扩展名**。实测
    ``b4a30bc5``（浏览器扩展录制）的 zip 里资源叫 ``resources/{sha1}``，
    没有 ``.css`` 后缀，于是"按前缀读字节"能成功、但"按后缀判是不是 CSS"
    失败 → 那两个样式表（Font Awesome 102KB + Google Fonts 22KB）永远
    进不了内联包，DOM 预览丢样式。而 ``trace.network`` 里写得很清楚
    （``content.mimeType == "text/css"``），扫一遍就顺手拿到了，零额外 IO。
    """
    index: dict[str, str] = {}
    mimes: dict[str, str] = {}
    #: 末段 → 候选。**只在唯一时才当兜底用** —— 实测 trace1 里
    #: ``/v2/account/self/logo`` 与 ``/v2/object/logo/1_...`` 末段都是
    #: ``logo``，取"第一个写入的"会让头像位置显示成另一张图（验证码 9467）。
    #: 冲突时宁可匹配不上（图片缺失），也不要张冠李戴。
    tail: dict[str, set[str]] = {}
    try:
        handle = z.open("trace.network")
    except KeyError:
        return index, mimes

    with handle:
        for raw in handle:
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "resource-snapshot":
                continue
            snap = event.get("snapshot") or {}
            request = snap.get("request") or {}
            content = (snap.get("response") or {}).get("content") or {}

            sha1 = content.get("_sha1")
            url = request.get("url")
            if not isinstance(sha1, str) or not sha1 or not isinstance(url, str) or not url:
                continue
            # trace.network 的 _sha1 有时带扩展名（"abc.png.bin"），统一取首段
            key = sha1.split(".", 1)[0]

            mime = content.get("mimeType")
            if isinstance(mime, str) and mime:
                # 同一 sha1 可能被多个 URL 引用；mime 取首个非空即可
                mimes.setdefault(key, mime.split(";")[0].strip().lower())

            norm = _normalize(url)
            index.setdefault(norm, key)
            path = urlparse(norm).path
            if path and path != "/":
                index.setdefault(path, key)
                name = path.rsplit("/", 1)[-1]
                if name:
                    tail.setdefault(name, set()).add(key)

    for name, keys in tail.items():
        if len(keys) == 1:
            index[f"/__tail__/{name}"] = next(iter(keys))
    return index, mimes


def _normalize(url: str) -> str:
    u = url.strip()
    if "#" in u:
        u = u.split("#", 1)[0]
    if "?" in u:
        u = u.split("?", 1)[0]
    return u


def read_css_bundle(
    trace_key: str,
    index: dict[str, str],
    *,
    mimes: dict[str, str] | None = None,
    limit: int = 64,
) -> dict[str, str]:
    """读出索引里所有 CSS 文件的文本，供 ``<link>`` 内联。

    **不内联就会白屏** —— sandbox iframe 无法跨域取样式表。

    判「是不是 CSS」有两条依据，任一成立即可：

    1. ``mimes[sha1]`` 以 ``text/css`` 开头（来自 ``trace.network`` 的
       ``content.mimeType``）；
    2. 条目名以 ``.css`` 结尾（Playwright 官方 trace 的命名）。

    ★ 两条都要：实测 ``b4a30bc5``（扩展录制）资源叫 ``resources/{sha1}``
    没有扩展名，只按后缀判会把它那两个样式表（102KB + 22KB）整份丢掉；
    反过来老 trace 可能有 ``.css`` 但 ``trace.network`` 不写 mimeType。
    只看一条就是给一半的样本丢样式。

    ``limit`` 从 40 提到 64：实测 ``ab005b51`` 一个页面引了 **39** 个样式表，
    阈值 40 只差一格就被截断，而这种截断**没有任何提示**（少一个样式表 =
    局部错版），比明确报错更糟。
    """
    out: dict[str, str] = {}
    mime_map = mimes or {}
    try:
        z = open_zip(_raw_zip_path(trace_key))
    except Exception:
        return out
    try:
        seen: set[str] = set()
        for sha1 in index.values():
            if sha1 in seen or len(out) >= limit:
                continue
            seen.add(sha1)
            got = read_resource(z, sha1)
            if got is None:
                continue
            data, name = got
            is_css = str(mime_map.get(sha1) or "").startswith("text/css") or (
                name.lower().endswith(".css")
            )
            if not is_css:
                continue
            out[sha1] = data.decode("utf-8", errors="replace")
    finally:
        z.close()
    return out


def _raw_zip_path(trace_key: str):
    from traceview.store import layout

    return layout.raw_zip(trace_key)


__all__ = ["build_url_index", "build_indexes", "read_css_bundle"]
