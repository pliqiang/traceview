"""三条推导链 —— 「为什么这个字段是这个值」的唯一文档处。

独立成文件的原因：这三条规则散在别处就会变成隐式约定，
而它们每一个都踩过坑（见各函数 docstring 的实测数字）。
"""
from __future__ import annotations

import re
from typing import Any

from traceview.model import FrameInfo

#: iframe 的 src 在 Playwright 快照里就是这个形态
_IFRAME_SRC_RE = re.compile(r"/snapshot/(frame@[^\"'\s/?#]+)")

#: 恒噪声动作：框架为录制/等待而产生，不对应用户操作。
#: 实测 123 个 before 里占 50%（waitForTimeout 23 / screenshot 22 /
#: __waitInfo__ 8 / evaluateExpression 5 / newPage 2 / bringToFront 2）。
NOISE_METHODS: frozenset[str] = frozenset({
    "waitForTimeout",
    "screenshot",
    "evaluateExpression",
    "__waitInfo__",
    "bringToFront",
    "newPage",
})

#: 刻意**不**判噪声的动作。
#: ``waitForSelector`` / ``isVisible`` / ``isChecked`` / ``waitForLoadState``
#: 是断言类动作，恰恰是"定位失败"的证据点——过滤掉会让 AI 看不到关键上下文。
#: 它们占 15%，保留成本低、信息价值高。
ASSERTION_METHODS: frozenset[str] = frozenset({
    "waitForSelector",
    "isVisible",
    "isChecked",
    "waitForLoadState",
    "isEnabled",
    "isDisabled",
})


def resolve_frames(by_frame: dict[str, list[dict]]) -> list[FrameInfo]:
    """从各帧的快照序列推导帧元信息。

    - ``page_id``  ← snapshot.pageId
    - ``url``      ← snapshot.frameUrl（取该帧**首个非空**值；导航前的快照可能是 about:blank）
    - ``is_main``  ← snapshot.isMainFrame
    - ``parent``   ← ★ 主帧快照里的 ``<iframe src="/snapshot/frame@...">``

    parent 只能靠扫 iframe 节点得到：快照本身没有 parentFrameId 字段。
    """
    infos: dict[str, FrameInfo] = {}
    for frame_id, snaps in by_frame.items():
        info = FrameInfo(frame_id=frame_id)
        for snap in snaps:
            if snap.get("isMainFrame"):
                info.is_main = True
            if not info.page_id and snap.get("pageId"):
                info.page_id = str(snap["pageId"])
            url = str(snap.get("frameUrl") or "")
            if url and url != "about:blank" and not info.url:
                info.url = url
        infos[frame_id] = info

    # 从 iframe 节点推导父子关系：谁的快照里内嵌了 frame X，谁就是 X 的父。
    for parent_id, child_ids in build_child_map(by_frame).items():
        for child_id in child_ids:
            if child_id in infos and child_id != parent_id:
                infos[child_id].parent_frame_id = parent_id
    return list(infos.values())


def _scan_iframes(node: Any, out: list[str] | None = None) -> list[str]:
    """收集节点树里全部 iframe 的 frame id。"""
    out = [] if out is None else out
    if isinstance(node, str) or not isinstance(node, list) or not node:
        return out
    if not isinstance(node[0], str):
        return out
    if node[0].lower() == "iframe":
        attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
        m = _IFRAME_SRC_RE.search(str(attrs.get("src") or ""))
        if m:
            out.append(m.group(1))
    for child in node[2:]:
        _scan_iframes(child, out)
    return out


def build_child_map(by_frame: dict[str, list[dict]]) -> dict[str, list[str]]:
    """父帧 → 子帧列表。跨帧合并（view.frames）用这张表。"""
    child_map: dict[str, list[str]] = {}
    for frame_id, snaps in by_frame.items():
        for snap in snaps:
            html = snap.get("html")
            if not isinstance(html, list):
                continue
            for child in _scan_iframes(html):
                kids = child_map.setdefault(frame_id, [])
                if child not in kids:
                    kids.append(child)
    return child_map


def resolve_action_frames(actions: list[dict], frames: list[FrameInfo]) -> None:
    """给每个 action 填 ``frame_id`` 与 ``page_url``（原地修改）。

    ★ 推导链：``before.pageId`` → 该 pageId 下 ``isMainFrame=1`` 的 frame。

    为什么不按 callId 反查帧——实测 42 个 before 事件：
      callId 直接命中       16 唯一 / 20 歧义 / 6 未解析
      beforeSnapshot 名反查  同样歧义（同名快照跨 1 主帧 + 2 子帧）
      pageId → 主帧         **41/42 唯一成功** ← 用它
    """
    main_by_page: dict[str, str] = {}
    for f in frames:
        if f.is_main and f.page_id:
            main_by_page[f.page_id] = f.frame_id
    url_by_frame = {f.frame_id: f.url for f in frames}

    for act in actions:
        page_id = str(act.get("page_id") or "")
        frame_id = main_by_page.get(page_id)
        if frame_id:
            act["frame_id"] = frame_id
            if not act.get("page_url"):
                act["page_url"] = url_by_frame.get(frame_id, "")
        else:
            # 无 pageId（实测 1/42，如 newPage）→ 留空，不猜
            act.setdefault("frame_id", "")
            act.setdefault("page_url", "")


def resolve_action_urls(actions: list[dict], by_frame: dict[str, list[dict]]) -> None:
    """给每个 action 填**它自己那一步**所在的页面 URL（原地修改）。

    为什么需要单独一条推导：
    ``before`` 事件里的 ``params.url`` **只有 goto 才有**（实测 6 个真实
    trace 的 before 事件字段里根本没有 frameUrl）。于是非导航类的 action
    一律拿到空 ``page_url``，而 ``onTarget`` 恰好相反 —— 同一个 callId 的
    ``frame-snapshot.frameUrl`` 一定存在。

    实测收益（按 callId 取快照 URL 后，每个 trace 的 page_url 去重数）::

        b4a30bc5   1 → 3
        32e052e5   2 → 3
        5a02c4ee   5 → 7

    读者看到的是「这份 trace 其实走过 3 个页面」，而不是「只在一个页面」——
    后者是错的，会让人以为单页应用没导航。

    ★ 三条边界：
    - ``goto`` 保留 ``params.url``（那是**动作参数**，比快照状态更准确）；
    - ``about:blank`` 视为空（导航前的基线快照都是它，写出来是噪声）；
    - 取 ``before`` 相位优先 —— 它记录的是"操作发生前的页面"，而这正是
      "这一步在哪个页面上做的"的答案。
    """
    by_call: dict[str, str] = {}
    phase_of: dict[str, str] = {}
    for snaps in by_frame.values():
        for snap in snaps:
            call_id = str(snap.get("callId") or "")
            url = str(snap.get("frameUrl") or "")
            if not call_id or not url or url == "about:blank":
                continue
            name = str(snap.get("snapshotName") or "")
            phase = name.split("@", 1)[0]
            # before 优先：先到先得，但 before 可以覆盖已写入的 after/input
            if call_id not in by_call or (phase == "before" and phase_of.get(call_id) != "before"):
                by_call[call_id] = url
                phase_of[call_id] = phase

    for act in actions:
        if str(act.get("method") or "") == "goto" and act.get("page_url"):
            continue
        url = by_call.get(str(act.get("call_id") or ""))
        if url:
            act["page_url"] = url


def resolve_noise(actions: list[dict]) -> None:
    """标记框架噪声动作（``noise=1``）。

    只标记 ``NOISE_METHODS``；断言类动作保持 0（见常量注释）。
    """
    for act in actions:
        method = str(act.get("method") or "")
        act["noise"] = 1 if method in NOISE_METHODS else 0
