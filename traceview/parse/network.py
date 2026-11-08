"""``trace.network`` → 接口请求清单 —— 这份 trace 到底调了哪些接口。

这是 ``trace.trace`` 之外**第二份**独立记录：Playwright 把每个请求写成一个
``resource-snapshot`` 事件，字段是 HAR 的子集。实测三种样本的信息量差异极大：

- ``5a02c4ee``：394 条（xhr 71 + fetch 30），请求头/响应头齐全，响应体 31MB
- ``53bb7b12``：306 条，同上
- ``7d055c01``：2 条，只有首屏
- ``b4a30bc5``：29 条，**只有 URL/状态/大小**，既没有头也没有 body
- ``ab005b51`` / ``32e052e5``：**连 ``trace.network`` 都没有**

所以本模块的每个"可选字段"都必须能缺：``headers`` 缺失是**数据属性**，
不是解析失败。``b4a30bc5`` 那种老格式照样要能列出清单，只是详情里没有头。

时间基准有两个坑，都在 ``start_ms`` / ``rel_ms`` 上处理：

- ``trace.network`` 用的是 ``_monotonicTime``（老格式叫 ``startedDateTime``），
  而 ``b4a30bc5`` 那份的值是 **epoch 毫秒**（1785573461242），另一份是单调
  毫秒（3017.158）。两套基准不能比大小，只能各自内部用。
- 用户要看的是"第几个请求、隔了多久"，所以对外给 ``rel_ms``（相对首个请求）
  而不是原始单调值 —— 后者跨进程无意义。
"""
from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterator
from urllib.parse import urlparse

from traceview.parse.zip_reader import iter_lines, read_resource_head

#: 行级预筛：一个 ``trace.network`` 里绝大多数行是别的类型，先按字节粗筛再 json.loads。
_MARK = b"resource-snapshot"

#: 响应体读取上限。实测 tid 5 的响应体总计 31MB（单个 JS 就有几 MB），
#: 而"接口响应"几乎都在几百字节到几十 KB。256KB 足够，且保证详情面板秒开。
DEFAULT_BODY_LIMIT = 256 * 1024

_API_TYPES = frozenset({"xhr", "fetch"})

#: 按 URL 末段扩展名兜底判类型（老格式没有 ``_resourceType``）。
_EXT_TYPES = (
    ((".js", ".mjs"), "script"),
    ((".css",), "stylesheet"),
    ((".html", ".htm"), "document"),
    ((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico"), "image"),
    ((".woff", ".woff2", ".ttf", ".otf", ".eot"), "font"),
)

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_HEX_RE = re.compile(r"^[0-9a-f]{8,}$", re.I)


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


def network_files(z: zipfile.ZipFile) -> list[str]:
    """zip 内的 ``*.network`` 条目。

    ★ 用后缀匹配而不是写死 ``trace.network``：多 chunk 的 trace 会切成
    ``trace-1.network`` / ``trace-2.network``（与 ``.trace`` 同规则）。
    """
    return sorted(n for n in z.namelist() if n.endswith(".network"))


def iter_snapshots(z: zipfile.ZipFile) -> Iterator[dict]:
    """按文件顺序产出每个请求的 ``snapshot`` 体。"""
    for name in network_files(z):
        for line in iter_lines(z, name):
            if not line or _MARK not in line:
                continue
            try:
                ev = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if ev.get("type") != "resource-snapshot":
                continue
            snap = ev.get("snapshot")
            if isinstance(snap, dict):
                yield snap


def _start_ms(snap: dict) -> float | None:
    """请求开始时刻。

    首要来源 ``_monotonicTime``；老格式退回 ``startedDateTime``（实测是数字，
    HAR 规范里是 ISO 字符串 —— 字符串一律当缺失，不猜时区）。
    """
    raw = snap.get("_monotonicTime")
    if raw is None:
        raw = snap.get("startedDateTime")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def _classify(url: str, mime: str) -> str:
    """老格式没有 ``_resourceType`` 时按 MIME + 扩展名兜底。

    实测 ``b4a30bc5`` 的 29 条全是 svg / css / woff —— 没有一条是接口，
    兜底分类能让它照样"看得出这是什么"。判不出来时给 ``other``，
    不谎称是 ``fetch``（那会让"接口请求 29 条"变成假消息）。
    """
    low_mime = (mime or "").lower()
    low_url = (url or "").lower().split("?", 1)[0]
    if "javascript" in low_mime or "ecmascript" in low_mime:
        return "script"
    if low_mime.startswith("text/css"):
        return "stylesheet"
    if "html" in low_mime:
        return "document"
    if low_mime.startswith("image/"):
        return "image"
    if low_mime.startswith("font/") or "font" in low_mime:
        return "font"
    for exts, kind in _EXT_TYPES:
        if low_url.endswith(exts):
            return kind
    if low_mime.startswith("application/json") or "x-www-form-urlencoded" in low_mime:
        return "fetch"
    return "other"


def normalize_route(url: str) -> str:
    """把 ``/v2/users/1234/orders/ab12cd34ef`` 归一成 ``/v2/users/:id/orders/:id``。

    用途只有一个：**聚合**。37 条 ``/v5/ai-meta/get-*`` 长得一模一样，
    不归一就只能一条条数；归一之后"这个页面调了哪些接口"才有答案。

    ★ 只替换"整段都是 id"的段（纯数字 / UUID / ≥8 位十六进制）。
    更激进的规则（``/detail/:id`` 之类）会把 ``/v2/config/deploy_mode``
    也变成 ``:id``，那是在猜。
    """
    path = (urlparse(url).path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    out: list[str] = []
    for seg in path.split("/"):
        if not seg:
            out.append(seg)
        elif seg.isdigit() or _UUID_RE.match(seg) or _HEX_RE.match(seg):
            out.append(":id")
        else:
            out.append(seg)
    return "/".join(out) or "/"


def _host(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc or parsed.hostname or ""


def split_page_url(url: str) -> tuple[str, str]:
    """``https://x.test/users/42?tab=a`` → ``("x.test", "/users/:id")``。

    「页面身份」= host + 归一化路径。左栏 URL 目录树靠它把**不同 trace** 里
    同一个页面的归档聚到一起；参数、fragment、末尾斜杠都不参与身份，
    否则同一页面会因 ``?tab=a`` 裂成两个节点。

    归一化直接复用 :func:`normalize_route`（同一套判据）。两处各写一份的话，
    "接口聚合"与"页面树"会对同一个 URL 给出两个不同的页面身份。
    """
    url = (url or "").strip()
    if not url:
        return "", "/"
    return _host(url), normalize_route(url)


def build_item(snap: dict, seq_no: int, base_ms: float | None) -> dict:
    """一条请求的列表表述（不含 headers / body —— 那些按需读）。"""
    req = snap.get("request") or {}
    resp = snap.get("response") or {}
    content = resp.get("content") or {}
    url = str(req.get("url") or "")
    mime = str(content.get("mimeType") or "")
    raw_type = snap.get("_resourceType")
    rtype = str(raw_type) if raw_type else _classify(url, mime)
    start = _start_ms(snap)
    duration = snap.get("time")
    try:
        duration_ms = round(float(duration), 1) if duration is not None else None
    except (TypeError, ValueError):
        duration_ms = None
    try:
        status = int(resp.get("status") or 0)
    except (TypeError, ValueError):
        status = 0

    item = {
        "seq_no": seq_no,
        "method": str(req.get("method") or "GET"),
        "url": url,
        "host": _host(url),
        "route": normalize_route(url),
        "status": status,
        "status_text": str(resp.get("statusText") or ""),
        "resource_type": rtype,
        "mime": mime,
        "size": int(content.get("size") or 0),
        "duration_ms": duration_ms,
        "start_ms": start,
        "rel_ms": (round(start - base_ms, 1) if start is not None and base_ms is not None else None),
        "is_api": rtype in _API_TYPES,
        "redirected": bool(resp.get("redirectURL")),
        # 有 _sha1 才有响应体可读；scrictly 0 表示"这份 trace 没存正文"
        "has_body": bool(content.get("_sha1")),
    }
    if snap.get("_failureText"):
        item["failure"] = str(snap["_failureText"])
    return item


def _ordered(z: zipfile.ZipFile) -> list[tuple[float | None, dict]]:
    """有 url 的请求，按开始时间排序（无时间的排最后，保持文件序不丢）。

    ★ 排序决定 ``seq_no``，而 ``seq_no`` 是详情端点的唯一 key，
    所以 ``list_requests`` 与 ``get_snapshot`` **必须**共用这一处实现：
    两处各写一份排序，早晚会有一处漏改，表现为"列表第 13 条点开是第 12 条"。
    """
    snaps = [s for s in iter_snapshots(z) if (s.get("request") or {}).get("url")]
    indexed = [(_start_ms(s), i, s) for i, s in enumerate(snaps)]
    indexed.sort(key=lambda t: (t[0] is None, t[0] if t[0] is not None else 0.0, t[1]))
    return [(start, snap) for start, _, snap in indexed]


def list_requests(z: zipfile.ZipFile) -> list[dict]:
    """全部请求，按开始时间排序并赋 ``seq_no``（1 起）。"""
    ordered = _ordered(z)
    times = [start for start, _ in ordered if start is not None]
    base = min(times) if times else None
    return [build_item(snap, seq_no, base) for seq_no, (_, snap) in enumerate(ordered, start=1)]


def get_snapshot(z: zipfile.ZipFile, seq_no: int) -> dict | None:
    """按 ``seq_no`` 取原始 snapshot（详情端点用）。"""
    ordered = _ordered(z)
    if seq_no < 1 or seq_no > len(ordered):
        return None
    return ordered[seq_no - 1][1]


# ---------------------------------------------------------------------------
# 详情
# ---------------------------------------------------------------------------


def _headers(raw) -> list[dict]:
    out: list[dict] = []
    for h in raw or []:
        name = h.get("name")
        if name is None:
            continue
        out.append({"name": str(name), "value": str(h.get("value") or "")})
    return out


def _request_body(req: dict) -> str | None:
    post = req.get("postData") or {}
    text = post.get("text")
    if text:
        return str(text)
    params = post.get("params")
    if params:
        return "&".join(
            f"{p.get('name', '')}={p.get('value', '')}"
            for p in params
            if p.get("name") is not None
        )
    return None


def _cookies(raw) -> list[dict]:
    out: list[dict] = []
    for c in raw or []:
        name = c.get("name")
        if name is None:
            continue
        out.append({"name": str(name), "value": str(c.get("value") or "")})
    return out


def _query(raw) -> list[dict]:
    out: list[dict] = []
    for q in raw or []:
        name = q.get("name")
        if name is None:
            continue
        out.append({"name": str(name), "value": str(q.get("value") or "")})
    return out


def _decode_body(data: bytes, truncated: bool) -> tuple[str, bool, str]:
    """返回 (文本, 是否截断, 编码说明)。

    ★ 二进制要**显式报告**而不是给一串乱码：``b4a30bc5`` 的 29 条里
    有 6 张 svg、21 个字体，点进去看到 mojibake 会以为是解析坏了。
    """
    if not data:
        return "", truncated, ""
    try:
        return data.decode("utf-8"), truncated, "utf-8"
    except UnicodeDecodeError:
        return "", truncated, "binary"


def request_detail(
    z: zipfile.ZipFile,
    snap: dict,
    *,
    seq_no: int,
    body_limit: int = DEFAULT_BODY_LIMIT,
) -> dict:
    """一条请求的完整表述：头 + 请求体 + 响应体。

    响应体只读前 ``body_limit`` 字节（``zip.open().read(n)``），
    不整条解压 —— 实测单个 script 资源可达数 MB，为看一个接口的 JSON
    把它读进来是纯浪费。
    """
    req = snap.get("request") or {}
    resp = snap.get("response") or {}
    content = resp.get("content") or {}

    item = build_item(snap, seq_no, None)
    item.pop("rel_ms", None)
    item["request_headers"] = _headers(req.get("headers"))
    item["response_headers"] = _headers(resp.get("headers"))
    item["request_body"] = _request_body(req)
    item["query"] = _query(req.get("queryString"))
    item["request_cookies"] = _cookies(req.get("cookies"))
    item["response_cookies"] = _cookies(resp.get("cookies"))
    item["http_version"] = str(req.get("httpVersion") or "")
    item["server_ip"] = str(snap.get("serverIPAddress") or "")
    item["redirect_url"] = str(resp.get("redirectURL") or "")

    sha1 = content.get("_sha1")
    item["response_body"] = None
    item["response_body_bytes"] = 0
    item["response_body_truncated"] = False
    item["response_body_encoding"] = ""
    if sha1:
        got = read_resource_head(z, str(sha1), body_limit + 1)
        if got is not None:
            data, _name = got
            truncated = len(data) > body_limit
            data = data[:body_limit]
            text, truncated2, encoding = _decode_body(data, truncated)
            item["response_body"] = text
            # 这里记的是**实际读到的字节数**，不是响应头里声称的 ``content.size``：
            # 两者不一致时（zip 被裁剪 / 重定向无正文），"我们看到多少"才是
            # 判断"这段正文完不完整"的依据。原始声明值在 ``size`` 里。
            item["response_body_bytes"] = len(data)
            item["response_body_truncated"] = truncated or truncated2
            item["response_body_encoding"] = encoding
    return item


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
    return round(ordered[k], 1)


def summarize(items: list[dict], *, slow_top: int = 8) -> dict:
    """接口视角的汇总。

    刻意**不**做"平均耗时"以外的统计推断（P50 也算），因为这里的样本是
    "一次录制里的请求"，不是基准测试 —— 给一个看起来很科学的 P99 反而误导。
    """
    durations = [i["duration_ms"] for i in items if i.get("duration_ms") is not None]
    api = [i for i in items if i.get("is_api")]
    errors = [i for i in items if (i.get("status") or 0) >= 400 or i.get("failure")]

    by_type: dict[str, int] = {}
    for it in items:
        by_type[it["resource_type"]] = by_type.get(it["resource_type"], 0) + 1

    routes: dict[str, dict] = {}
    for it in items:
        if not it.get("is_api"):
            continue
        entry = routes.setdefault(
            it["route"],
            {"route": it["route"], "methods": [], "count": 0, "error_count": 0,
             "total_ms": 0.0, "total_size": 0, "durations": []},
        )
        entry["count"] += 1
        if it["method"] not in entry["methods"]:
            entry["methods"].append(it["method"])
        if (it.get("status") or 0) >= 400:
            entry["error_count"] += 1
        if it.get("duration_ms") is not None:
            entry["durations"].append(it["duration_ms"])
            entry["total_ms"] += it["duration_ms"]
        entry["total_size"] += max(0, int(it.get("size") or 0))

    route_rows = []
    for entry in routes.values():
        ds = entry.pop("durations")
        entry["avg_ms"] = round(entry["total_ms"] / len(ds), 1) if ds else None
        entry["p95_ms"] = _pct(ds, 0.95)
        entry["max_ms"] = round(max(ds), 1) if ds else None
        entry["error_rate"] = round(entry["error_count"] / entry["count"], 3) if entry["count"] else 0.0
        entry["total_ms"] = round(entry["total_ms"], 1)
        route_rows.append(entry)
    route_rows.sort(key=lambda r: (-r["count"], -(r["total_ms"] or 0)))

    slow = sorted(
        (i for i in items if i.get("duration_ms") is not None),
        key=lambda i: -i["duration_ms"],
    )[:slow_top]

    return {
        "total": len(items),
        "api_count": len(api),
        "error_count": len(errors),
        "error_rate": round(len(errors) / len(items), 3) if items else 0.0,
        "total_size": sum(max(0, int(i.get("size") or 0)) for i in items),
        "avg_ms": round(sum(durations) / len(durations), 1) if durations else None,
        "p95_ms": _pct(durations, 0.95),
        "max_ms": round(max(durations), 1) if durations else None,
        "by_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
        "hosts": sorted({i["host"] for i in items if i.get("host")}),
        "routes": route_rows,
        "slowest": [
            {k: i[k] for k in ("seq_no", "method", "url", "status", "duration_ms", "resource_type")}
            for i in slow
        ],
    }


__all__ = [
    "DEFAULT_BODY_LIMIT",
    "network_files",
    "iter_snapshots",
    "list_requests",
    "get_snapshot",
    "build_item",
    "request_detail",
    "summarize",
    "normalize_route",
]
