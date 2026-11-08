"""DOM 快照 → 可渲染 HTML。

这是"人眼也能看见页面"的唯一来源。旧系统靠 574 行的同一个模块做这件事，
这里保留它验证过的关键手法，但**不再维护 URL→sha1 的大表**：

    实测 ``trace.network`` 里 166/166 条 ``content._sha1`` 直接就是
    zip 内的 ``resources/{_sha1}`` 文件名，所以资源引用只需把 ``src``/
    ``href`` 改写成 ``/api/resources/{trace_key}/{_sha1}``，
    匹配靠"URL 路径 → sha1"的单向构造，不需要反向索引。

四个必须做对的点（都是旧系统踩出来的）：

1. **剥 ``<script>`` 与 ``on*`` 属性** —— 快照来自被测页面，脚本会在
   查看器 origin 下执行。
2. **CSS 内联** —— ``<link rel=stylesheet>`` 改写成 ``<style>``，并把
   CSS 里的 ``url(...)`` 一起改写。不内联的话跨域 sandbox iframe 会因
   同源策略拿不到样式，页面变成纯文本。
3. **iframe 用 ``srcdoc`` 嵌套递归渲染** —— trace 里 iframe 的 ``src`` 是
   ``/snapshot/frame@...``，直接引用加载不出来。
4. **``<meta viewport>`` 改写成快照真实尺寸** —— 否则 1920 宽的页面在
   预览框里被压成一列。

安全等级：输出只用于 ``<iframe sandbox="allow-same-origin">``，
不注入主文档。
"""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

#: 不渲染的标签。``script`` 防执行，``base`` 会破坏相对路径解析。
_SKIP_TAGS = frozenset({"script", "base"})
_TAG_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_CSP_META = frozenset({"content-security-policy", "x-frame-options"})
_CSS_URL_RE = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)
_FRAME_SRC_RE = re.compile(r"/snapshot/(frame@[^/?#\"'\s]+)")

_SELF_CLOSING = frozenset({
    "br", "hr", "img", "input", "meta", "link",
    "area", "base", "col", "embed", "source", "track", "wbr",
})

#: 改写后指向本地资源端点的前缀。已改写的不再二次改写。
_PROXIED = "/api/resources/"


@dataclass
class RenderCtx:
    """一次渲染的全部上下文。"""

    trace_key: str
    frame_url: str = ""
    viewport_w: int = 1280
    #: frame_id → 该帧此相位的已展开 DOM（由调用方提供，本模块不读磁盘）
    frame_html: dict[str, dict] | None = None
    #: URL(不含 query/fragment) → sha1
    url_index: dict[str, str] | None = None
    #: sha1 → mime，用于判断哪些 <link> 是样式表
    _rendering: set[str] | None = None
    _depth: int = 0
    _max_depth: int = 6
    #: 样式表内联为 ``<style>``（默认）。置 False 时保留为 ``<link>``
    #: 指向 ``/api/resources/...``，用于排查"内联是否改变了层叠顺序"。
    inline_css: bool = True

    def can_descend(self, frame_id: str) -> bool:
        return (
            self._depth < self._max_depth
            and self._rendering is not None
            and frame_id not in self._rendering
        )


def render(
    dom: dict,
    *,
    ctx: RenderCtx,
) -> str:
    """把一个已展开的快照 dict 渲染成独立 HTML 文档。

    ``dom`` 是 ``expand.expand()`` 的产物（含 ``html`` / ``viewport``）。
    返回的字符串可以直接塞进 iframe 的 ``srcdoc``。
    """
    root = dom.get("html")
    if not isinstance(root, list) or not root:
        return _empty_doc("该快照没有 DOM 内容", ctx)

    frame_url = dom.get("frameUrl") or ctx.frame_url
    local = RenderCtx(
        trace_key=ctx.trace_key,
        frame_url=frame_url,
        viewport_w=ctx.viewport_w,
        frame_html=ctx.frame_html,
        url_index=ctx.url_index,
        _rendering=ctx._rendering if ctx._rendering is not None else set(),
        _depth=ctx._depth,
        _max_depth=ctx._max_depth,
        inline_css=ctx.inline_css,
    )

    body = _node(root, local)
    # ★ 根节点就是 <html> 时，_node 已经输出了完整的 <html>…</html>，
    # 再走 _wrap 会嵌成 <html><body><html>…（实测多一层，样式作用域也会错）。
    # 只需要补 head 里的 meta。
    if str(root[0]).upper() == "HTML":
        return _finalize(body, local)
    return _wrap(body, local)


def _node(node: object, ctx: RenderCtx) -> str:
    """递归渲染单个节点。非元素/非文本一律丢弃。"""
    if isinstance(node, str):
        return html.escape(node)
    if not isinstance(node, list) or not node or not isinstance(node[0], str):
        return ""

    tag = node[0].lower()
    if not _TAG_RE.match(tag) or tag in _SKIP_TAGS:
        return ""

    raw = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
    attrs = _clean_attrs(raw)

    if tag == "iframe":
        return _render_iframe(node, attrs, raw, ctx)

    if tag == "link" and "stylesheet" in str(raw.get("rel", "")).lower():
        if not ctx.inline_css:
            href = attrs.get("href")
            sha1 = _lookup(_absolute(str(href), ctx.frame_url), ctx) if href else None
            if sha1:
                return (
                    f'<link rel="stylesheet" href="{_PROXIED}{ctx.trace_key}/{sha1}">'
                )
        inlined = _inline_stylesheet(attrs, ctx)
        if inlined is not None:
            return inlined

    _rewrite_attrs(attrs, ctx)

    if tag == "meta":
        if str(attrs.get("name", "")).lower().strip() == "viewport":
            attrs["content"] = f"width={ctx.viewport_w}, initial-scale=1"
        if str(attrs.get("http-equiv", "")).lower().strip() in _CSP_META:
            return ""
        return _tag(tag, attrs)

    if tag == "style":
        css = "".join(c for c in node[2:] if isinstance(c, str))
        return f"<style>{_rewrite_css_urls(css, ctx)}</style>"

    inner = "".join(_node(c, ctx) for c in node[2:])
    if tag in _SELF_CLOSING:
        return _tag(tag, attrs)
    return f"<{tag}{_attrs_str(attrs)}>{inner}</{tag}>"


def _tag(tag: str, attrs: dict) -> str:
    if tag in _SELF_CLOSING:
        return f"<{tag}{_attrs_str(attrs)}>"
    return f"<{tag}{_attrs_str(attrs)}></{tag}>"


def _attrs_str(attrs: dict) -> str:
    return "".join(f' {k}="{html.escape(str(v), quote=True)}"' for k, v in attrs.items())


# ---------------------------------------------------------------------------
# 属性清洗
# ---------------------------------------------------------------------------


def _clean_attrs(raw: dict) -> dict:
    """剥 ``on*`` 事件、``javascript:`` URL、``__playwright_*`` 内部标记。

    前导空格能绕过裸 ``startswith("on")``（``" onload"``），所以先 lstrip。
    """
    out: dict = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        k = key.strip()
        if k.startswith("__playwright"):
            continue
        if k.lower().startswith("on"):
            continue
        if isinstance(value, str) and value.lstrip().lower().startswith("javascript:"):
            continue
        out[k] = value
    return out


# ---------------------------------------------------------------------------
# iframe 嵌套
# ---------------------------------------------------------------------------


def _render_iframe(node: list, attrs: dict, raw: dict, ctx: RenderCtx) -> str:
    src = str(raw.get("src") or attrs.get("src") or "")
    m = _FRAME_SRC_RE.search(src)
    if m and ctx.frame_html:
        frame_id = m.group(1)
        child_dom = ctx.frame_html.get(frame_id)
        if child_dom is not None and ctx.can_descend(frame_id):
            ctx._rendering.add(frame_id)  # type: ignore[union-attr]
            try:
                inner = render(
                    child_dom,
                    ctx=RenderCtx(
                        trace_key=ctx.trace_key,
                        frame_url=child_dom.get("frameUrl") or "",
                        viewport_w=ctx.viewport_w,
                        frame_html=ctx.frame_html,
                        url_index=ctx.url_index,
                        _rendering=ctx._rendering,
                        _depth=ctx._depth + 1,
                        _max_depth=ctx._max_depth,
                        inline_css=ctx.inline_css,
                    ),
                )
            finally:
                ctx._rendering.discard(frame_id)  # type: ignore[union-attr]
            if inner:
                return (
                    f'<iframe data-frame-id="{html.escape(frame_id, quote=True)}"'
                    f' srcdoc="{html.escape(inner, quote=True)}"'
                    f' frameborder="0" sandbox="allow-same-origin allow-scripts"'
                    f' style="{_iframe_box(raw)}"></iframe>'
                )

    # 子帧拿不到：保留占位 iframe，但清空 src 避免真实网络请求
    attrs.pop("src", None)
    return f"<iframe{_attrs_str(attrs)}></iframe>"


def _iframe_box(raw: dict) -> str:
    """用快照记录的 bounding rect 定位 iframe。

    没有它，嵌套帧会挤成 300×150 的默认尺寸，位置全错。
    """
    rect_raw = raw.get("__playwright_bounding_rect__")
    if not rect_raw:
        return "border:0;overflow:hidden"
    try:
        rect = json.loads(rect_raw) if isinstance(rect_raw, str) else rect_raw
        left = float(rect.get("left") or 0)
        top = float(rect.get("top") or 0)
        width = max(float(rect.get("right") or left) - left, 1)
        height = max(float(rect.get("bottom") or top) - top, 1)
    except (json.JSONDecodeError, TypeError, ValueError):
        return "border:0;overflow:hidden"
    return (
        f"position:absolute;left:{left}px;top:{top}px;"
        f"width:{width}px;height:{height}px;border:0;overflow:hidden"
    )


# ---------------------------------------------------------------------------
# URL 改写
# ---------------------------------------------------------------------------


def _rewrite_attrs(attrs: dict, ctx: RenderCtx) -> None:
    for key in ("href", "src", "data", "poster"):
        v = attrs.get(key)
        if isinstance(v, str):
            attrs[key] = _proxy(v, ctx)
    srcset = attrs.get("srcset")
    if isinstance(srcset, str):
        attrs["srcset"] = _proxy_srcset(srcset, ctx)


def _proxy(url: str, ctx: RenderCtx) -> str:
    """把外部 URL 换成 ``/api/resources/...``；匹配不上就置空。

    ★ 置空而不是保留原 URL：sandbox iframe 加载跨域资源会触发 ORB 报错，
    在控制台刷一屏红字，反而掩盖真正的 JS 错误。
    """
    u = url.strip()
    if not u:
        return u
    if u.startswith(("data:", "blob:", _PROXIED, "#")):
        return u
    sha1 = _lookup(_absolute(u, ctx.frame_url), ctx)
    if sha1:
        return f"{_PROXIED}{ctx.trace_key}/{sha1}"
    # 相对路径保持原样（同源且无 host，浏览器会 404 但不刷报错）
    if u.startswith(("/", "./", "../")) or "://" not in u:
        return u
    return ""


def _absolute(url: str, frame_url: str) -> str:
    if url.startswith("//"):
        return f"https:{url}"
    if "://" in url:
        return url
    if frame_url:
        return urljoin(frame_url, url)
    return url


def _lookup(full_url: str, ctx: RenderCtx) -> str | None:
    """URL → sha1。先精确匹配，再退到最后一段路径。

    ``trace.network`` 里的 URL 与 DOM 里的 ``src`` 常有 query 差异，
    所以归一化时去掉 query 与 fragment。
    """
    index = ctx.url_index or {}
    if not index:
        return None
    norm = _normalize(full_url)
    hit = index.get(norm)
    if hit:
        return hit

    path = urlparse(norm).path
    if path and path != "/":
        hit = index.get(path)
        if hit:
            return hit
        # 末段匹配：CDN 域名和页面域名不同时也能命中
        tail = path.rsplit("/", 1)[-1]
        if tail:
            hit = index.get(f"/__tail__/{tail}")
            if hit:
                return hit
    return None


def _normalize(url: str) -> str:
    u = url.strip()
    if "#" in u:
        u = u.split("#", 1)[0]
    if "?" in u:
        u = u.split("?", 1)[0]
    return u


def _proxy_srcset(value: str, ctx: RenderCtx) -> str:
    out = []
    for part in value.split(","):
        toks = part.strip().split()
        if not toks:
            continue
        proxied = _proxy(toks[0], ctx)
        if proxied:
            out.append(" ".join([proxied, *toks[1:]]))
    return ", ".join(out)


def _rewrite_css_urls(css: str, ctx: RenderCtx) -> str:
    def repl(m: re.Match[str]) -> str:
        raw = m.group(2).strip()
        if not raw or raw.startswith(("data:", "blob:", _PROXIED, "#")):
            return m.group(0)
        sha1 = _lookup(_absolute(raw, ctx.frame_url), ctx) or _lookup(raw, ctx)
        if sha1:
            return f"url('{_PROXIED}{ctx.trace_key}/{sha1}')"
        return 'url("")' if "://" in raw else m.group(0)

    return _CSS_URL_RE.sub(repl, css)


# ---------------------------------------------------------------------------
# 样式表内联
# ---------------------------------------------------------------------------


def _inline_stylesheet(attrs: dict, ctx: RenderCtx) -> str | None:
    """``<link rel=stylesheet>`` → ``<style>``。

    返回 ``None`` 表示"不处理，让调用方走普通标签路径"。
    """
    href = attrs.get("href")
    if not isinstance(href, str) or not href.strip():
        return None
    css = ctx.frame_html.get("__css__") if ctx.frame_html else None
    if not isinstance(css, dict):
        return None
    key = _lookup(_absolute(href, ctx.frame_url), ctx)
    if not key:
        return None
    text = css.get(key)
    if not isinstance(text, str) or not text:
        return None
    return f"<style>{_rewrite_css_urls(text, ctx)}</style>"


# ---------------------------------------------------------------------------
# 文档包装
# ---------------------------------------------------------------------------


def _finalize(inner: str, ctx: RenderCtx) -> str:
    """补 charset / viewport，去掉 ``<base>``，并保证只有一层文档根。

    三个坑都实测踩过：

    - Playwright 快照的 ``<script>`` 被剥掉后，**它前面的埋点文本会留在
      body 里**（trace1 登录页左上角多出一个 ``9467``）。
    - 快照 HTML 自带 ``<meta charset>``，再插一个会出现两个 charset。
    - 根是 ``<html>`` 但**没有 ``<head>``** 时（部分页面如此），
      天真实现会再包一层 ``<html><body><html>…``。

    ★ viewport 写的是**快照原始尺寸**，这是刻意的：它决定 iframe 的
    **布局视口**，而布局视口必须等于快照当时的真实宽度，页面才会按当时
    的版式排版。预览面板会把整个 iframe ``transform: scale`` 缩小，
    那是纯视觉缩放，不影响布局。

    反过来（用容器宽度当 viewport）会让被测应用按窄屏重新排版 ——
    出来的是"这个页面在窄屏下长什么样"，不是"测试当时那一帧长什么样"。
    """
    out = re.sub(r"<base\b[^>]*>", "", inner, flags=re.IGNORECASE)

    meta = (
        f'<meta name="viewport" content="width={ctx.viewport_w}, initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
    )
    if not re.search(r"<meta[^>]+charset", out, re.IGNORECASE):
        meta = '<meta charset="utf-8">' + meta

    head_re = re.search(r"<head\b[^>]*>", out, re.IGNORECASE)
    if head_re:
        return out[: head_re.end()] + meta + out[head_re.end() :]

    html_re = re.search(r"<html\b[^>]*>", out, re.IGNORECASE)
    if html_re:
        return out[: html_re.end()] + f"<head>{meta}</head>" + out[html_re.end() :]

    return f"<!doctype html><html><head>{meta}</head><body>{out}</body></html>"


def _wrap(body: str, ctx: RenderCtx) -> str:
    meta = (
        '<meta charset="utf-8">'
        f'<meta name="viewport" content="width={ctx.viewport_w}, initial-scale=1">'
    )
    return f"<!doctype html><html><head>{meta}</head><body>{body}</body></html>"


def _empty_doc(message: str, ctx: RenderCtx) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width={ctx.viewport_w}'></head>"
        "<body style=\"margin:0;display:grid;place-items:center;height:100vh;"
        "font:13px/1.6 system-ui,sans-serif;color:#8b9a9e;background:#1a2224\">"
        f"<p>{html.escape(message)}</p></body></html>"
    )


__all__ = ["RenderCtx", "render"]
