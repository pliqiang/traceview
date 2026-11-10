"""按归档取 DOM、求值 selector、算指纹 —— 给标注层用的服务。

职责边界
========

``view/fingerprint.py`` 只做**纯计算**（给一个 ``DomNode`` 算什么指纹）；
本模块负责**取数**：从 ``archive_key`` 找到那份快照的 DOM 树、在上面求值
selector、把结果和指纹一起给出去。

为什么指纹在**服务端**算而不是前端传上来
========================================

前端采集时手上就有真实的 ``Element``，看起来传上来更省事。实际不行：

1. **存的时候没有前端**。指纹要能被"重新计算"才有意义（改版后重算一次
   才能比对），而重算发生在服务端（跨快照批量检查）。
2. **前端算的和后端算的必须是同一套规则**。两边各写一份，漂移之后
   "当时存的指纹"和"现在算的指纹"会在字段语义上不一致，比对结果全错，
   而且**看不出是算法漂移还是页面真变了**。

所以只有一个真源：服务端 ``view/fingerprint.py``。

性能口径（实测，本仓库 6.8 MB / 2529 节点归档）
===============================================

- 重建 DOM 树 ``build_nodes``：约 70 ms
- 算一条指纹 + 在另一份快照上求值 + 比对：75 条约 118 ms

所以指纹采集必须**复用同一次 DOM 树**：按归档缓存（见 ``_tree_cache``），
逐条进来各自重建一次会让 75 条变成 5 秒。
"""
from __future__ import annotations

import gzip
import json
from typing import Any

from traceview.store import layout
from traceview.view import dom_match, fingerprint


def load_html_for_archive(archive_key: str) -> object | None:
    """取一份归档的**展开后** node-array（``services.load_snapshot`` 那份）。

    ★ 必须和 ``/html``、元素视图走**同一条读法**。归档目录里的
      ``archive_html`` 是渲染好的 HTML 字符串，而指纹需要的是带
      ``attrs`` 的结构 —— 两者若各读一份，"页面上看到的元素"和
      "指纹描述的元素"可能来自不同快照版本。

    失败一律返回 ``None``：指纹是**增值信息**，拿不到不该让保存失败。
    """
    try:
        meta = _archive_meta(archive_key)
        if meta is None:
            return None
        from traceview.api import services
        from traceview.store import index_db

        trace_id = int(meta["trace_id"])
        frames = index_db.list_frames(trace_id)
        ref = services.resolve_ref(
            trace_id, frames, meta["frame_id"], int(meta["seq"]), None, meta["phase"]
        )
        trace_key = index_db.get_trace(trace_id)["trace_key"]
        return services.load_snapshot(trace_id, trace_key, ref).get("html")
    except Exception:  # noqa: BLE001
        return None


def _archive_meta(archive_key: str) -> dict | None:
    """归档的 (trace_id, frame_id, seq, phase)，读 view_json（压缩）。"""
    path = layout.archive_view_json(archive_key)
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        text = (
            gzip.decompress(raw).decode("utf-8")
            if raw[:2] == b"\x1f\x8b"
            else raw.decode("utf-8")
        )
        data = json.loads(text)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return {
            "trace_id": int(data["trace_id"]),
            "frame_id": str(data["frame_id"]),
            "seq": int(data["seq"]),
            "phase": str(data.get("phase") or ""),
        }
    except (KeyError, TypeError, ValueError):
        return None


class TreeCache:
    """一次请求内复用同一份 DOM 树。

    ★ 用实例而不是模块级全局：模块级缓存会跨请求持有 2500+ 节点，
      在多页/多归档切换时既吃内存又容易拿到过期树。

    ★ 同时缓存**原始 node-array**。``match_dom_css_all`` 的入参是原始
      结构（它内部还要再解析选择器），只缓存建好的节点表会让每次求值
      都重新读一遍 6.8 MB 文件 —— 75 条就是 500 MB 的重复 IO。
    """

    def __init__(self) -> None:
        self._raw: dict[str, object] = {}
        self._trees: dict[str, list[dom_match.DomNode] | None] = {}

    def ready(self, archive_key: str) -> bool:
        if archive_key not in self._trees:
            html = load_html_for_archive(archive_key)
            self._raw[archive_key] = html
            self._trees[archive_key] = (
                dom_match.build_nodes(html) if isinstance(html, list) else None
            )
        return self._trees[archive_key] is not None

    def nodes(self, archive_key: str) -> list[dom_match.DomNode] | None:
        self.ready(archive_key)
        return self._trees[archive_key]

    def resolve(
        self, archive_key: str, selector: str
    ) -> tuple[str, list[dom_match.DomNode]]:
        """求值一条 selector。

        返回 ``(status, nodes)``，``status`` 取值：

        - ``hit``：恰好一个，``nodes`` 长度 1
        - ``multi``：命中多个，``nodes`` 是全部命中
        - ``miss``：树读到了但一个都没命中
        - ``unsupported``：这份 DOM 拿不到 / 这个 selector 求不了

        ★ 四态分开是刻意的。``unsupported`` 与 ``miss`` 混在一起的话，
          "我们没能力判"会被读成"元素消失了"，进而触发一次不该有的修复。
        """
        if not self.ready(archive_key):
            return "unsupported", []
        hits = dom_match.match_dom_css_all(
            selector, self._raw[archive_key], nodes=self._trees[archive_key]
        )
        if hits is None:
            return "unsupported", []
        if not hits:
            return "miss", []
        return ("hit" if len(hits) == 1 else "multi"), hits


def build(archive_key: str, selector: str, *, cache: TreeCache | None = None) -> dict | None:
    """算一条定位在指定归档上的指纹。拿不到就返回 ``None``。"""
    tree = cache or TreeCache()
    status, nodes = tree.resolve(archive_key, selector)
    if status != "hit" or not nodes:
        return None
    return fingerprint.fingerprint_of(nodes[0])


__all__ = ["TreeCache", "build", "load_html_for_archive"]
