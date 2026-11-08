"""compact ref 展开 —— 唯一"算法密集"的文件。

Playwright 的 frame-snapshot 是**增量**的：只有首个快照是全量树，
后续快照用 ``[[delta, nodeIndex]]`` 引用"同帧文件序往前第 delta 条快照的
第 nodeIndex 个节点"。实测 trace 1 的 240 条快照里 160 条是紧凑引用。

**不展开就完全无法读**——所以展开是必需的，但展开后体积膨胀 32.3x
（实测 6.55MB → 211MB），因此只在读时展开，绝不落盘。

## ★ 关键：引用是**相对出现位置**的，不是相对当前快照

一个节点从快照 A 被引用进快照 B 之后，它**内部**嵌套的引用仍然以 A 为基准。
所以递归时必须携带 ``origin``（该节点来自哪条快照），否则会按 B 去减 delta，
指到完全不相干的节点——表现为"展开成功但内容全错"，最难查的一类错误。
"""
from __future__ import annotations

from typing import Any

#: 展开深度上限：正常 DOM 深度 20–30（实测最大 25），留足余量防病态输入
MAX_DEPTH = 200


def is_element(node: Any) -> bool:
    """节点数组的首元素是 tag 字符串 = 元素节点。"""
    return isinstance(node, list) and bool(node) and isinstance(node[0], str)


def is_subtree_ref(node: Any) -> bool:
    """紧凑引用：``[[delta, nodeIndex]]``（首元素是 list）。"""
    return isinstance(node, list) and bool(node) and isinstance(node[0], list)


def has_nested_ref(node: Any, depth: int = 0) -> bool:
    """树里是否含**任何**紧凑引用（根级或嵌套）。

    这是"能不能只读这一条快照"的判据：没有引用 = 全量树 = 直接可用；
    有引用 = 必须整帧上下文才能解析 ``[[delta, nodeIndex]]``。
    """
    if depth > MAX_DEPTH:
        return False
    if is_subtree_ref(node):
        return True
    if is_element(node):
        return any(has_nested_ref(c, depth + 1) for c in node[2:])
    return False


def needs_frame_context(snap: dict) -> bool:
    """这条快照是否需要**整帧**才能展开。

    ★ 为什么值得单独判断：读层默认 ``read_frame`` 把整帧都解析成 dict
    （展开 delta 需要同帧上下文），但实测浏览器扩展录制的 trace **全是全量树、
    零引用**（``ab005b51`` 0/15、``32e052e5`` 0/13、``b4a30bc5`` 0/7），
    为它们读整帧是纯浪费：``ab005b51`` 单帧 15 条 × 6.9MB，``read_frame``
    实测 **703ms**，而只要的那一条 ``read_snapshot`` 是 **57ms**（12 倍）。

    Playwright 官方 trace 恰好相反（``5a02c4ee`` 75/77 条需要上下文），
    所以这个判断**不能按 trace 猜**，只能逐条看引用。
    """
    html = snap.get("html")
    if html is None:
        return False
    return is_subtree_ref(html) or has_nested_ref(html)


class _Frame:
    """一帧的快照序列 + 扁平节点缓存。

    节点列表按 Playwright snapshotter 的编号规则构造：**postorder**
    （文本节点在访问时编号，元素节点在其子节点之后编号）。
    ``nodeIndex`` 就是指向这个列表的下标，编号规则算错就指错节点。
    """

    def __init__(self, snapshots: list[dict]) -> None:
        self.snapshots = snapshots
        self._nodes: dict[int, list] = {}

    def nodes(self, idx: int, chain: frozenset[int] = frozenset()) -> list:
        """第 idx 条快照所表示树的**扁平**节点列表（postorder）。"""
        if idx in self._nodes:
            return self._nodes[idx]
        if idx < 0 or idx >= len(self.snapshots) or idx in chain:
            return []

        html = self.snapshots[idx].get("html")
        if is_subtree_ref(html):
            out = self._resolve_root_ref(idx, chain)
            self._nodes[idx] = out
            return out

        out: list = []
        _collect(html, out)
        self._nodes[idx] = out
        return out

    def _resolve_root_ref(self, idx: int, chain: frozenset[int]) -> list:
        """根级引用：取目标快照的扁平列表，再只收目标节点那棵子树。"""
        ref = self.snapshots[idx].get("html")
        try:
            delta, node_index = ref[0][0], ref[0][1]
        except (IndexError, TypeError):
            return []
        ref_idx = idx - delta
        if ref_idx < 0 or ref_idx > idx:
            return []
        ref_nodes = self.nodes(ref_idx, chain | {idx})
        if not (0 <= node_index < len(ref_nodes)):
            return []
        out: list = []
        _collect_subtree(ref_nodes[node_index], out)
        return out

    def resolve(self, node: Any, origin: int) -> Any | None:
        """解析引用节点 → 目标节点（``origin`` = 该节点所在的快照下标）。"""
        if not is_subtree_ref(node):
            return None
        try:
            delta, node_index = node[0][0], node[0][1]
        except (IndexError, TypeError):
            return None
        ref_idx = origin - delta
        if ref_idx < 0:
            ref_idx = 0
        elif ref_idx > origin:
            return None
        nodes = self.nodes(ref_idx)
        return nodes[node_index] if 0 <= node_index < len(nodes) else None


def _collect(node: Any, out: list) -> None:
    """postorder：先子节点，后自身。引用节点不展开（它本身不占编号）。"""
    if isinstance(node, str):
        out.append(node)
    elif is_element(node):
        for child in node[2:]:
            _collect(child, out)
        out.append(node)


def _collect_subtree(node: Any, out: list) -> None:
    """postorder 收集某节点所在子树（含自身）。"""
    if isinstance(node, str):
        out.append(node)
    elif is_element(node):
        for child in node[2:]:
            _collect_subtree(child, out)
        out.append(node)


def expand(snap: dict, frame_snaps: list[dict], idx: int) -> dict:
    """把一条快照展开成完整树，返回新的 dict（不改原对象）。

    任何异常/越界都返回**原树**而不是抛：快照渲染失败不该让整个请求 500，
    返回残缺内容比返回错误页对调用方更有用。
    """
    html = snap.get("html")
    if html is None:
        return snap
    if not is_subtree_ref(html) and not has_nested_ref(html):
        return snap                        # 已是完整树

    frame = _Frame(frame_snaps)
    try:
        if is_subtree_ref(html):
            delta = html[0][0]
            origin = idx - delta
            resolved = frame.resolve(html, idx)
            if resolved is None:
                return snap
            root = _expand_node(resolved, frame, origin, 0)
        else:
            root = _expand_node(html, frame, idx, 0)
    except RecursionError:
        return snap

    out = dict(snap)
    out["html"] = root
    out["_expanded"] = True
    return out


def _has_nested_ref(node: Any, depth: int = 0) -> bool:
    """旧名，保留为别名：既有调用方（含测试）无需改动。"""
    return has_nested_ref(node, depth)


def _expand_node(node: Any, frame: _Frame, origin: int, depth: int) -> Any:
    """递归展开。

    ``origin`` 是**该节点所在的快照下标**——引用替换成功后要把 origin
    切到被引用的那个快照，因为被引用节点内部的引用以它为基准。
    """
    if depth > MAX_DEPTH:
        return node

    if is_subtree_ref(node):
        resolved = frame.resolve(node, origin)
        if resolved is None:
            return node
        try:
            new_origin = origin - node[0][0]
        except (IndexError, TypeError):
            new_origin = origin
        return _expand_node(resolved, frame, max(0, new_origin), depth + 1)

    if isinstance(node, str) or not is_element(node):
        return node

    head = node[0]
    attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
    children = [_expand_node(c, frame, origin, depth + 1) for c in node[2:]]
    return [head, attrs, *children]


__all__ = [
    "expand", "is_element", "is_subtree_ref", "has_nested_ref",
    "needs_frame_context", "MAX_DEPTH",
]
