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
import re
from typing import Any

from traceview.store import layout
from traceview.view import candidates as view_candidates
from traceview.view import dom_match, fingerprint

#: Playwright selector 的 ``>> nth=N`` 后缀（0-based 第几个）。
_NTH_SUFFIX = re.compile(r"^nth=(\d+)$", re.IGNORECASE)


def _split_nth(selector: str) -> tuple[str, str, int | None] | None:
    """把 ``a >> nth=3`` 拆成 ``(engine, expr, nth)``；拆不了返回 ``None``。

    ``engine`` ∈ ``{"css", "xpath"}``。

    返回 ``None`` 的情形（都是"我们真的求不了"，调用方要报 ``unsupported``）：

    - 剥掉后缀后仍是**多段** ``>>`` 链（``enter-frame`` / ``internal:control`` /
      ``a >> b``）：跨帧或链式求值没有对应实现；
    - 空串或只剩空白。

    ★ 只消费**末尾**的 ``nth=N``，与 Playwright 的语义一致
      （``nth`` 是对最后一次筛选取第 N 个）。

    ★ 不在这里判"是不是合法 CSS/XPath"：那是各引擎自己的事。
      这里只管**分流**，所以 ``//div`` 会被正确判成 ``xpath`` ——
      若这里漏判，它会被当成 CSS tag 去求值，静默得到 0 个命中。
    """
    text = selector.strip() if isinstance(selector, str) else ""
    if not text:
        return None
    chain = [piece.strip() for piece in text.split(">>") if piece.strip()]
    if not chain:
        return None
    nth: int | None = None
    suffix = _NTH_SUFFIX.match(chain[-1])
    if suffix:
        nth = int(suffix.group(1))
        chain = chain[:-1]
    if len(chain) != 1:
        # 多段链：跨帧 / 组合求值，我们没有实现
        return None
    expr = chain[0]
    if not expr:
        return None
    # XPath 判定与 ``dom_lxml.classify_selector`` 同一口径：
    # 显式 ``xpath=`` 前缀，或以 ``//`` / ``(/`` / ``..`` 开头。
    #
    # ★ 还要认 ``count(`` / ``boolean(`` / ``string(`` 这类**函数式 XPath**：
    #   它们不以 ``//`` 开头，若漏判就会被当成 CSS 交给 ``querySelector``，
    #   然后得到一个空结果 —— 于是"求不了"被报成"元素没了"。
    #   这些表达式本身产生标量（``DomTree.xpath`` 对它们返回 ``None``），
    #   所以判成 xpath 之后仍然会正确地报成 ``unsupported``。
    low = expr.lower()
    if low.startswith("xpath="):
        return "xpath", expr[6:], nth
    if low.startswith("css="):
        # ``css=`` 是 Playwright 的显式 CSS 前缀（与 ``xpath=`` 对称）。
        # ★ 不剥会把 ``css=#uniq`` 整串交给 CSS 求值器，而它不是合法 CSS →
        #   求值失败 → 报 ``miss``。那是个**静默错误**：一个完全合法的写法
        #   被判成"元素没了"。前端 ``parsePlaywrightSelector`` 一直有这一步，
        #   后端这次才补齐（见 tests/test_locator_verify_parity.py）。
        return "css", expr[4:], nth
    if expr.startswith(("//", "(/", "..")):
        return "xpath", expr, nth
    if low.startswith(("count(", "boolean(", "string(", "number(", "concat(", "normalize-space(")):
        return "xpath", expr, nth
    return "css", expr, nth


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
    except Exception:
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
        #: XPath 那条路要用的 lxml 树（懒建：CSS 路径不必付这个成本）
        self._dom_trees: dict[str, object | None] = {}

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

    def attach(self, key: str, html: object) -> bool:
        """把一份**已经在手上**的 node-array 装进缓存，返回是否可用。

        给"虚拟快照引用"用（``services_snapshot_ref``）：那种引用不是归档，
        ``ready()`` 走 ``load_html_for_archive`` 会读不到东西 —— 但上层
        （求值、四态）完全不该关心"这份 DOM 是归档来的还是 trace 来的"。

        ★ ``key`` 是**任意**标识（可以是 ``trc:5:frame@main:2:after`` 这种
          引用原文），不要求是 archive_key：这个类本质是"按 key 缓存 DOM"，
          而"key 必须是归档"是调用方的假设，不是它的。
        ★ 装不进来（空列表 / 结构不对）返回 ``False``，之后 ``ready()``
          对该 key 返回 ``False`` → 上层报 ``unsupported``（不是 ``miss``）。
        """
        if not isinstance(html, list) or not html:
            self._raw[key] = html
            self._trees[key] = None
            return False
        self._raw[key] = html
        built = dom_match.build_nodes(html)
        self._trees[key] = built
        return built is not None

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

        ``>> nth=N`` 的处理（分三条路，**第一条一行都不许改**）
        ------------------------------------------------------
        冻结视图里 63.9% 的元素 ``sel`` 是 ``div.x >> nth=3`` 这种形态
        （实测 424 条里 271 条），而 ``dom_match`` 对 Playwright 语法一律返回
        ``None`` → 整批报 ``unsupported``。前端早就能求值，所以同一个系统里
        同一条 selector 前端能判、后端判不了 —— 页面级巡检因此漏掉大半定位。

        现在按形态分流：

        =========================  ============================  ==========
        selector 形态               求值器                         越界语义
        =========================  ============================  ==========
        无 ``>>``                   ``dom_match.match_dom_css_all``  （原样）
        ``>> nth=N`` + CSS          ``view_candidates.evaluate_on``  越界 = miss
        ``>> nth=N`` + XPath        ``dom_tree.xpath`` 后取第 N 个   越界 = miss
        多段 ``>>``（跨帧/链）      不求值                          unsupported
        =========================  ============================  ==========

        ★ **第一行是既有路径，一行都不改**：库里现有的每条 selector 都走它，
          而 ``dom_match`` 有 418 行、几乎没有专门测试 —— 改它等于拿全部
          既有定位的判定去赌。

        ★ 为什么不直接用 ``evaluate_on`` 一把梭（它确实认 ``nth``）：
          它**词法上不拒绝 XPath**。实测 ``//div`` 会被当成 CSS tag 解析后
          返回 **0 个** —— 于是每条 XPath 定位都会被静默报成 ``miss``
          （"元素没了"），而它们其实好好地在那。XPath 在真实数据里占 11/64，
          所以引擎必须先分流，再交给各自的求值器。
        """
        if not self.ready(archive_key):
            return "unsupported", []

        text = selector.strip() if isinstance(selector, str) else ""
        if not text:
            return "unsupported", []

        # ── 先按**引擎**分流，再看有没有 ``nth`` ──────────────────────
        #
        # ★ 顺序必须是「引擎 → nth」，不能是「有没有 >> → ...」。
        #   实测踩到的坑：``//div[@class='dup']`` 里没有 ``>>``，若先按
        #   "无 >>" 走 ``dom_match``，它把 XPath 当 CSS 求值后返回**空列表**
        #   （不是 None）→ 于是每条 XPath 定位都被静默报成 ``miss``
        #   （"元素没了"），而它们好好地在那。XPath 在真实数据里占 11/64。
        split = _split_nth(text)
        if split is None:
            # 多段链（enter-frame / internal:* / 组合写法）：我们没有求值器。
            # ★ 不许拿前缀去求 —— 那会命中错元素且不报错。
            return "unsupported", []
        engine, expr, nth = split

        if engine == "xpath":
            return self._resolve_xpath(archive_key, expr, nth)

        # ── CSS：无 nth 走既有实现（一行都不许改）──────────────────────
        if nth is None:
            hits = dom_match.match_dom_css_all(
                expr, self._raw[archive_key], nodes=self._trees[archive_key]
            )
            if hits is None:
                return "unsupported", []
            if not hits:
                return "miss", []
            return ("hit" if len(hits) == 1 else "multi"), hits

        # ── CSS + nth：``evaluate_on`` 是唯一实现 nth 语义的求值器 ──────
        nodes = self._trees[archive_key] or []
        try:
            hits = view_candidates.evaluate_on(nodes, text)
        except Exception:
            return "unsupported", []
        if hits is None:
            return "unsupported", []
        if not hits:
            # 0 个命中：包括「nth 越界」和「本来就没这个元素」。
            # 两者都该报 miss —— 越界说明元素个数变了，那正是要报的结论。
            return "miss", []
        return ("hit" if len(hits) == 1 else "multi"), hits

    def resolve_count(
        self, archive_key: str, selector: str
    ) -> tuple[str, int, list[dom_match.DomNode]]:
        """求值并**同时给出「越界前有多少个」**——``(status, count, nodes)``。

        与 :meth:`resolve` 的区别只有 ``nth`` 越界那一种情况：

        ====================  ==================  ======================
        情况                   ``resolve``          ``resolve_count``
        ====================  ==================  ======================
        ``nth`` 在范围内       ``hit, [node]``      ``hit, 1, [node]``
        ``nth`` 越界           ``miss, []``         ``miss, N, []``
        无 ``nth``、命中 N 个   ``multi, nodes``     ``multi, N, nodes``
        ====================  ==================  ======================

        ★ 为什么要多这一个方法：界面要能说「元素从 3 个变成 2 个」，
          而 ``resolve`` 的 ``(status, nodes)`` 契约下越界时 ``nodes`` 是空，
          那个 N 就丢了 —— 用户只看到"找不到"，看不到"少了一个"。
          前端 ``verifyLocators`` 一直带着这个 N（``count`` 字段）。

        ★ 为什么不改 ``resolve`` 的返回值：它有 4 个调用方（``liveness`` /
          指纹补算 / ``build``），改签名等于动一个被 30+ 测试锁着的契约。
          新增方法把差异**限制在需要它的地方**。
        """
        status, nodes = self.resolve(archive_key, selector)
        if status != "miss":
            return status, len(nodes), nodes

        # miss：要区分「nth 越界」与「本来就没有」——只有前者能给出总数
        split = _split_nth(selector)
        if split is None:
            return "miss", 0, []
        engine, expr, nth = split
        if nth is None:
            return "miss", 0, []
        total = self._count_all(archive_key, engine, expr)
        return "miss", total, []

    def _count_all(self, archive_key: str, engine: str, expr: str) -> int:
        """``expr`` 在该归档上一共有多少个命中（忽略 ``nth``）。"""
        if engine == "xpath":
            tree = self._dom_tree(archive_key)
            if tree is None:
                return 0
            hits = tree.xpath(expr)
            return len(hits) if hits else 0
        hits = dom_match.match_dom_css_all(
            expr, self._raw[archive_key], nodes=self._trees[archive_key]
        )
        return len(hits) if hits else 0

    def _resolve_xpath(
        self, archive_key: str, expr: str, nth: int | None
    ) -> tuple[str, list[dom_match.DomNode]]:
        """XPath 求值（``evaluate_on`` 不认 XPath，走 lxml 那条路）。

        ``nth`` 要**自己**取：``DomTree.xpath`` 没有 nth 概念。
        """
        tree = self._dom_tree(archive_key)
        if tree is None:
            return "unsupported", []
        hits_all = tree.xpath(expr)
        if hits_all is None:
            return "unsupported", []
        if nth is not None:
            if not (0 <= nth < len(hits_all)):
                # 越界 = 元素个数变了 → miss（不是"求不了"）
                return "miss", []
            return "hit", [self._wrap(hits_all[nth])]
        if not hits_all:
            return "miss", []
        return ("hit" if len(hits_all) == 1 else "multi"), [
            self._wrap(n) for n in hits_all
        ]

    def _dom_tree(self, archive_key: str) -> Any | None:
        """该归档的 ``DomTree``（XPath 求值用）；建不出来返回 ``None``。

        ★ 返回 ``Any | None`` 而不是 ``object | None``：``DomTree`` 只在方法内部
          导入（顶层导入会拖慢 app 启动并形成循环），所以这里没法用它的类型。
          ``object`` 会让调用处 ``tree.xpath(...)`` 直接 type error ——
          而那正是必须表达的调用契约。
        ★ 单独缓存：``DomTree`` 是 lxml 树，与 ``DomNode`` 节点表是两套结构，
          而绝大多数 selector 走 CSS 那条路，不需要为它们付 lxml 建树成本
          （实测 2529 节点约 55–80 ms）。
        """
        if archive_key not in self._dom_trees:
            raw = self._raw.get(archive_key)
            try:
                from traceview.view.dom_lxml import DomTree

                self._dom_trees[archive_key] = (
                    DomTree.from_node_array(raw) if isinstance(raw, list) and raw else None
                )
            except Exception:
                self._dom_trees[archive_key] = None
        return self._dom_trees[archive_key]

    @staticmethod
    def _wrap(el: object) -> dom_match.DomNode:
        """把 lxml 元素包成 ``DomNode`` 的形状（只要 ``attrs`` 与 ``tag``）。

        ★ 只用于 XPath 那条路，而那条路的调用方目前只读 ``attrs`` / ``tag``
          （``fingerprint_of``）。给一个**明确的最小包装**，比让 lxml 元素
          混进 ``list[DomNode]`` 的契约里更安全 —— 后者会在别处炸
          ``AttributeError``，而错误信息完全指不到这里。
        """
        tag = getattr(el, "tag", "") or ""
        attrs = dict(getattr(el, "attrib", {}) or {})
        return dom_match.DomNode(
            tag=str(tag), attrs=attrs, nth_of_type=1, parent=None, raw=[str(tag), attrs]
        )


def build(archive_key: str, selector: str, *, cache: TreeCache | None = None) -> dict | None:
    """算一条定位在指定归档上的指纹。拿不到就返回 ``None``。"""
    tree = cache or TreeCache()
    status, nodes = tree.resolve(archive_key, selector)
    if status != "hit" or not nodes:
        return None
    return fingerprint.fingerprint_of(nodes[0])


__all__ = ["TreeCache", "build", "load_html_for_archive"]
