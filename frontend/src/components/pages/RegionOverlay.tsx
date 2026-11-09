import { useCallback, useEffect, useRef, useState } from "react";

import type { RegionBox, RegionKind, ScopedRegion } from "@/lib/api/types";
import {
  groupInRect,
  parentRegion,
  REGION_COLOR,
  REGION_LABEL,
  targetOfElement,
  type RegionTarget,
} from "@/lib/regions";
import {
  documentAtPath,
  frameOffset,
  injectPick,
  type PickMessage,
} from "@/lib/regions/pick-inject";

/**
 * 区域叠加层。
 *
 * ★ 标注态**不再盖一层透明遮挡层**。原来的做法是在画布上放一个
 *   `absolute inset-0` 的 div 吃掉鼠标事件，结果页面自己再也收不到事件 ——
 *   实测标注态下页面内部可滚动区域滚不动（非标注态 `scrollTop` 0→300，
 *   标注态 0→0），内部 hover、光标、滚动条拖动全部失效。用户的原话是
 *   "只能点击内部的元素"，根因就是这层遮挡。
 *
 *   现在照 V2 的做法：往 iframe 文档里**注入监听器**（`lib/regions/pick-inject`），
 *   页面完全不被遮挡。注入脚本只报告坐标，判定（`targetOfElement` /
 *   `groupInRect`）仍然只有一份实现，留在父窗口。
 *
 * ★ 已保存的框**不带任何交互**（`pointer-events: none`），只有左上角那枚序号
 *   角标可点（编辑/删除）。框必须只是"套在区域外面的边框"：它一旦吃掉鼠标，
 *   整块区域的页面内容就再也点不动了 —— 而预览的用途恰恰是继续看页面。
 *   角标在标注态也可点：否则像"整个列表"这种大容器，点哪儿都只选到里面的行，
 *   永远选不中那块区域。
 *
 * ★ 编辑态（弹框开着）时给 8 个把手拖边：只改 `box`，`sel`/`signature` 不动。
 *   保存前的改动只活在 `pending` 里，取消即丢弃。
 *
 * 换算：iframe 用 `width=vw; transform: scale(s)` 渲染，所以
 * `视口坐标 = (clientX - iframeRect.left) / s`。注入的消息给的是**页面坐标**，
 * 展示时统一乘 `scale`。
 */

export interface HoverState {
  box: RegionBox;
  tag: string;
  text: string;
}

function describe(target: RegionTarget): HoverState {
  const el = target.anchor;
  if (target.members.length > 1) {
    return {
      box: target.box,
      tag: `${target.members.length} 个元素`,
      text: (el as HTMLElement).innerText?.trim().slice(0, 40) ?? "",
    };
  }
  return {
    box: target.box,
    tag: el.tagName.toLowerCase() + (el.id ? `#${el.id}` : ""),
    text: (el as HTMLElement).innerText?.trim().slice(0, 40) ?? "",
  };
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(v, hi));

/** 8 个把手：方向 → 百分比位置 + 光标。 */
const HANDLES: { dir: string; left: string; top: string; cursor: string }[] = [
  { dir: "nw", left: "0%", top: "0%", cursor: "nwse-resize" },
  { dir: "n", left: "50%", top: "0%", cursor: "ns-resize" },
  { dir: "ne", left: "100%", top: "0%", cursor: "nesw-resize" },
  { dir: "e", left: "100%", top: "50%", cursor: "ew-resize" },
  { dir: "se", left: "100%", top: "100%", cursor: "nwse-resize" },
  { dir: "s", left: "50%", top: "100%", cursor: "ns-resize" },
  { dir: "sw", left: "0%", top: "100%", cursor: "nesw-resize" },
  { dir: "w", left: "0%", top: "50%", cursor: "ew-resize" },
];

/**
 * 编辑态的拖边把手。
 *
 * 坐标全在 iframe 视口坐标系里（`box` 是视口气坐标），所以位移要 `/ scale`；
 * 边界夹在 `[0, viewport]` 内，且不允许宽高小于 8 —— 反拖过对边会变成
 * 负宽（框翻面），那种状态画出来是空的、存下去也没意义。
 */
function ResizeHandles({
  box,
  scale,
  color,
  viewport,
  onChange,
}: {
  box: RegionBox;
  scale: number;
  color: string;
  viewport: { w: number; h: number };
  onChange: (box: RegionBox) => void;
}) {
  const dragRef = useRef<{ dir: string; cx: number; cy: number; box: RegionBox } | null>(null);
  const MIN = 8;

  const down = (dir: string) => (e: React.PointerEvent<HTMLDivElement>) => {
    // 不让事件冒到叠加层：那里会把它当成"开始框选"
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = { dir, cx: e.clientX, cy: e.clientY, box: { ...box } };
  };

  const move = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d) return;
    e.stopPropagation();
    const dx = (e.clientX - d.cx) / scale;
    const dy = (e.clientY - d.cy) / scale;
    let left = d.box.x;
    let top = d.box.y;
    let right = d.box.x + d.box.w;
    let bottom = d.box.y + d.box.h;
    if (d.dir.includes("w")) left = clamp(d.box.x + dx, 0, right - MIN);
    if (d.dir.includes("e")) right = clamp(right + dx, left + MIN, viewport.w);
    if (d.dir.includes("n")) top = clamp(d.box.y + dy, 0, bottom - MIN);
    if (d.dir.includes("s")) bottom = clamp(bottom + dy, top + MIN, viewport.h);
    onChange({
      x: Math.round(left),
      y: Math.round(top),
      w: Math.round(right - left),
      h: Math.round(bottom - top),
    });
  };

  const up = (e: React.PointerEvent<HTMLDivElement>) => {
    dragRef.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      /* 指针已经没了，忽略 */
    }
  };

  return (
    <div
      data-tvr-resize="1"
      style={{
        position: "absolute",
        left: box.x * scale,
        top: box.y * scale,
        width: box.w * scale,
        height: box.h * scale,
        pointerEvents: "none",
      }}
    >
      {HANDLES.map((h) => (
        <div
          key={h.dir}
          data-tvr-handle={h.dir}
          onPointerDown={down(h.dir)}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={up}
          style={{
            position: "absolute",
            left: h.left,
            top: h.top,
            width: 9,
            height: 9,
            transform: "translate(-50%, -50%)",
            background: "#fff",
            border: `1px solid ${color}`,
            borderRadius: 2,
            boxShadow: "0 0 2px rgba(0,0,0,0.35)",
            pointerEvents: "auto",
            cursor: h.cursor,
          }}
        />
      ))}
    </div>
  );
}

export function RegionOverlay({
  iframe,
  scale,
  regions,
  annotating,
  editing,
  draft,
  viewport,
  onPick,
  onRegionClick,
  onResize,
}: {
  iframe: React.RefObject<HTMLIFrameElement | null>;
  scale: number;
  /**
   * 本快照视角的块：**只收 `box` 非 null 的**。
   *
   * ★ 类型就这么写（`box: RegionBox` 而非可空）：这一层只负责"画框"，
   *   而"这块在别的快照标过、这一屏没有框"是**列表/工具栏**要说的话
   *   （那里有位置写字）。让 overlay 收 nullable 框，只会让它内部到处判空、
   *   或者拿区域框凑一个 —— 后者是画一个错框，比不画更糟。
   */
  regions: (ScopedRegion & { box: RegionBox })[];
  annotating: boolean;
  /** 正在编辑的区域（弹框开着）：框用它、并给拖边把手。 */
  editing?: { id: string; box: RegionBox } | null;
  /** 还没保存的新区域（弹框开着）：画一圈虚线提示"松手后是这个框"。 */
  draft?: RegionBox | null;
  viewport: { w: number; h: number };
  onPick?: (target: RegionTarget, point: { x: number; y: number }) => void;
  /** 点区域角标 → 编辑/删除这一块（框本身不拦鼠标，只有角标拦）。 */
  onRegionClick?: (region: ScopedRegion & { box: RegionBox }) => void;
  /** 编辑态拖边 → 只改框，保存时才落盘。 */
  onResize?: (box: RegionBox) => void;
}) {
  const [hover, setHover] = useState<HoverState | null>(null);
  const [marquee, setMarquee] = useState<RegionBox | null>(null);
  /** 拖框时"松手会落成什么"的实时预览（已吸附到 DOM 元素）。 */
  const [snap, setSnap] = useState<{ box: RegionBox; label: string } | null>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  /** 按下时的起点（**页面坐标**，配合注入消息用），null = 没在拖。 */
  const dragRef = useRef<{ x: number; y: number; shift: boolean } | null>(null);
  /** 拖框手势里已经移动了多少像素（页面坐标）：小于阈值算"点击"。 */
  const movedRef = useRef(0);
  /** 吸附预览的节流：归档页上千节点，逐帧全量算会把手感拖成幻灯片。 */
  const lastSnapRef = useRef(0);
  /** 最近一次的拖框（计算排在定时器里，必须用最新值，不能用捕获的旧值）。 */
  const previewRectRef = useRef<RegionBox | null>(null);
  const snapTimerRef = useRef<number | null>(null);
  /** 最近一次处理的注入消息序号：同一帧里 move 会重复来，去掉重复的。 */
  const lastSeqRef = useRef<string>("");


  /**
   * 注入消息携带的是**页面坐标**（那个文档自己的 px）。画到父窗口要乘 `scale`，
   * 吸附/命中判定则直接用页面坐标 —— 和区域框、描框同一套。
   */
  const draggedRect = (from: { x: number; y: number }, p: { x: number; y: number }): RegionBox => ({
    x: Math.min(from.x, p.x),
    y: Math.min(from.y, p.y),
    w: Math.abs(p.x - from.x),
    h: Math.abs(p.y - from.y),
  });

  const snapLabel = (target: RegionTarget): string => {
    if (target.members.length > 1) return `${target.members.length} 个元素`;
    const el = target.anchor;
    const tag = el.tagName.toLowerCase();
    if (el.id) return `${tag}#${el.id}`;
    const cls = Array.from(el.classList).find((c) => !c.startsWith("tvr-"));
    return cls ? `${tag}.${cls}` : tag;
  };

  /** 真正算一次吸附并更新预览。 */
  const runSnap = () => {
    const rect = previewRectRef.current;
    const doc = iframe.current?.contentDocument;
    if (!doc || !rect) return;
    const target = groupInRect(doc, rect);
    setSnap(target ? { box: target.box, label: snapLabel(target) } : null);
  };

  /**
   * 把当前拖框吸附成 DOM 元素并预览。
   *
   * 节流 + **尾沿补算**：只做前沿节流的话，鼠标一停就不会再算 —— 松手前最后
   * 那一帧（也是最大的那一帧）永远不显示，绿框会停在一次很小的中间状态上。
   */
  const previewSnap = (rect: RegionBox) => {
    previewRectRef.current = rect;
    const now = performance.now();
    const wait = 120 - (now - lastSnapRef.current);
    if (wait <= 0) {
      lastSnapRef.current = now;
      runSnap();
      return;
    }
    if (snapTimerRef.current != null) return;
    snapTimerRef.current = window.setTimeout(() => {
      snapTimerRef.current = null;
      lastSnapRef.current = performance.now();
      runSnap();
    }, wait);
  };

  const clearSnapTimer = () => {
    if (snapTimerRef.current != null) {
      window.clearTimeout(snapTimerRef.current);
      snapTimerRef.current = null;
    }
    previewRectRef.current = null;
  };

  /**
   * 注入消息的总入口。**所有坐标都是页面坐标**（该文档自己的 px）。
   *
   * ★ 只做判定，不碰事件：页面本身完全没被遮挡，滚动/hover/光标都照旧。
   */
  const onInject = useCallback(
    (m: PickMessage) => {
      if (!annotating || !onPick) return;
      // 同一事件可能在多个文档里各触发一次（捕获阶段穿透嵌套帧），
      // 用「帧路径 + 序号」组合去重；只比序号会误伤其它帧的消息。
      const key = `${m.framePath.join(".")}|${m.seq}`;
      if (key === lastSeqRef.current) return;
      lastSeqRef.current = key;

      const root = iframe.current?.contentDocument ?? null;
      const doc = documentAtPath(root, m.framePath);
      if (!doc || scale <= 0) return;
      // 嵌套帧的坐标要加回偏移，才能和区域框/描框对上
      const off = frameOffset(root, m.framePath);
      const page = { x: m.x + off.x, y: m.y + off.y };

      const elAt = (): Element | null => {
        const el = doc.elementFromPoint(m.x, m.y);
        if (!el || el === doc.documentElement || el === doc.body) return null;
        return el;
      };

      if (m.kind === "hover") {
        const el = elAt();
        setHover(el ? describe(targetOfElement(m.shift ? parentRegion(el) : el)) : null);
        return;
      }

      if (m.kind === "down") {
        dragRef.current = { x: page.x, y: page.y, shift: m.shift };
        movedRef.current = 0;
        setMarquee(null);
        setSnap(null);
        clearSnapTimer();
        lastSnapRef.current = 0;
        return;
      }

      const drag = dragRef.current;
      if (!drag) return;

      if (m.kind === "move") {
        const dx = Math.abs(page.x - drag.x);
        const dy = Math.abs(page.y - drag.y);
        movedRef.current = Math.max(movedRef.current, Math.max(dx, dy));
        // 5px 以内还当"点击"：手抖不该把点选变成框选
        if (movedRef.current < 5) return;
        setMarquee({
          x: Math.round(Math.min(drag.x, page.x)),
          y: Math.round(Math.min(drag.y, page.y)),
          w: Math.round(Math.abs(page.x - drag.x)),
          h: Math.round(Math.abs(page.y - drag.y)),
        });
        previewSnap(draggedRect(drag, page));
        return;
      }

      // up：落定
      dragRef.current = null;
      setMarquee(null);
      setSnap(null);
      clearSnapTimer();

      const rect = draggedRect(drag, page);
      if (rect.w >= 6 && rect.h >= 6) {
        const target = groupInRect(doc, rect);
        if (target) {
          onPick(target, page);
          return;
        }
        // 框里没有大小相当的元素（拖在大块空白里）→ 退化成框中心那一个元素
        const el = doc.elementFromPoint(rect.x + rect.w / 2, rect.y + rect.h / 2);
        if (el && el !== doc.documentElement && el !== doc.body) {
          onPick(targetOfElement(el), page);
        }
        return;
      }

      const el = elAt();
      if (!el) return;
      onPick(targetOfElement(drag.shift ? parentRegion(el) : el), page);
    },
    [annotating, onPick, iframe, scale],
  );

  /**
   * 标注态挂注入，退出就摘干净。
   *
   * ★ 依赖只有 `annotating` / iframe：`onInject` 每次渲染都是新函数，
   *   放进依赖会每次重渲染都摘了再挂一遍（拖框拖到一半监听器被换掉）。
   *   所以用 ref 转一层。
   */
  const injectRef = useRef(onInject);
  injectRef.current = onInject;
  useEffect(() => {
    if (!annotating) return;
    const doc = iframe.current?.contentDocument;
    if (!doc) return;
    return injectPick(doc, (m) => injectRef.current(m), []);
  }, [annotating, iframe]);

  // 退出标注：清掉所有预览状态（注入监听器由上面的 effect 负责摘）
  useEffect(() => {
    if (annotating) return;
    setHover(null);
    setMarquee(null);
    setSnap(null);
    clearSnapTimer();
    dragRef.current = null;
  }, [annotating]);

  const editingRegion = editing ? regions.find((r) => r.id === editing.id) : undefined;
  const editingColor = editingRegion
    ? REGION_COLOR[editingRegion.kind as RegionKind] ?? REGION_COLOR.block
    : REGION_COLOR.block;

  return (
    <div
      ref={hostRef}
      data-tvr-overlay="1"
      className="absolute inset-0"
      style={{
        // ★ 整层**永不接收鼠标事件**：事件走 iframe 内部的注入监听器。
        //   这一层只负责画框（框本身也都 pointer-events:none，只有角标例外）。
        pointerEvents: "none",
      }}
    >
      {/* 已保存 / 草稿的区域框：只有边框，不吃鼠标 */}
      {regions.map((region, i) => {
        const color = REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block;
        const label = region.name || REGION_LABEL[region.kind as RegionKind] || region.kind;
        const box = editing && editing.id === region.id ? editing.box : region.box;
        const active = editing?.id === region.id;
        return (
          <div
            key={region.id}
            data-tvr-region={region.id}
            style={{
              position: "absolute",
              left: box.x * scale,
              top: box.y * scale,
              width: box.w * scale,
              height: box.h * scale,
              border: `${active ? 2 : 1}px solid ${color}`,
              // 整块透明：区域内部必须能继续点页面（预览不是截图）
              pointerEvents: "none",
            }}
          >
            {/*
              只显示编号。名字会盖住页面内容，而且同一块在弹框/列表里已经能认。
              角标在任何模式（含标注态）都可点：大容器区域否则根本选不中。 */}
            <b
              data-tvr-badge={region.id}
              className="mono absolute left-0 top-0 cursor-pointer rounded-sm px-1 text-[10px] font-semibold"
              style={{
                background: color,
                color: "#0b1210",
                pointerEvents: onRegionClick ? "auto" : "none",
              }}
              title={`#${i + 1} ${label} · 点击编辑名称/类型、拖边改大小，或删除`}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                if (!onRegionClick) return;
                e.stopPropagation();
                onRegionClick(region);
              }}
            >
              {i + 1}
            </b>
          </div>
        );
      })}

      {/* 待保存的新区域：松手后先把框画出来，别让人对着弹框猜"我框到哪了" */}
      {draft ? (
        <div
          data-tvr-draft="1"
          style={{
            position: "absolute",
            left: draft.x * scale,
            top: draft.y * scale,
            width: draft.w * scale,
            height: draft.h * scale,
            border: "2px dashed #3b82f6",
            background: "rgba(59,130,246,0.06)",
            pointerEvents: "none",
          }}
        >
          <span
            className="mono absolute whitespace-nowrap px-1 text-[10px] font-semibold"
            style={{ background: "#3b82f6", color: "#fff", left: 0, bottom: "100%" }}
          >
            待保存 · {draft.w}×{draft.h}
          </span>
        </div>
      ) : null}

      {/* 编辑态：8 个拖边把手（只改框，保存才落盘） */}
      {editing && onResize ? (
        <ResizeHandles
          box={editing.box}
          scale={scale}
          color={editingColor}
          viewport={viewport}
          onChange={onResize}
        />
      ) : null}

      {/* 框选中的虚线框 */}
      {annotating && marquee ? (
        <div
          data-tvr-marquee="1"
          style={{
            position: "absolute",
            left: marquee.x,
            top: marquee.y,
            width: marquee.w,
            height: marquee.h,
            border: "1px dashed #ef4444",
            background: "rgba(239,68,68,0.06)",
            pointerEvents: "none",
          }}
        >
          <span
            className="mono absolute whitespace-nowrap px-1 text-[10px] font-semibold"
            style={{ background: "#ef4444", color: "#fff", right: 0, bottom: "100%" }}
          >
            {Math.round(marquee.w / scale)}×{Math.round(marquee.h / scale)}
          </span>
        </div>
      ) : null}

      {/* 吸附预览：拖框时实时显示"松手会落成的那块 DOM 区域" */}
      {annotating && snap ? (
        <div
          data-tvr-snap="1"
          style={{
            position: "absolute",
            left: snap.box.x * scale,
            top: snap.box.y * scale,
            width: snap.box.w * scale,
            height: snap.box.h * scale,
            border: "2px solid #22c55e",
            background: "rgba(34,197,94,0.08)",
            pointerEvents: "none",
          }}
        >
          <span
            className="mono absolute whitespace-nowrap px-1 text-[10px] font-semibold"
            style={{ background: "#16a34a", color: "#fff", left: 0, bottom: "100%" }}
          >
            将选中 {snap.label} · {snap.box.w}×{snap.box.h}
          </span>
        </div>
      ) : null}

      {/* 标注态的 hover 红框（V2 的 pick 手感，但画在父窗口） */}
      {annotating && hover ? (
        <div
          data-tvr-hover="1"
          style={{
            position: "absolute",
            left: hover.box.x * scale,
            top: hover.box.y * scale,
            width: hover.box.w * scale,
            height: hover.box.h * scale,
            border: "2px solid #ef4444",
            background: "rgba(239,68,68,0.08)",
            pointerEvents: "none",
          }}
        >
          <span
            className="mono absolute whitespace-nowrap px-1 text-[10px] font-semibold"
            style={{
              background: "#ef4444",
              color: "#fff",
              left: 0,
              // 太扁的块（比如表头 20px）标签放里面会盖住内容，翻到上面去
              top: hover.box.h * scale < 18 ? "auto" : 0,
              bottom: hover.box.h * scale < 18 ? "100%" : "auto",
            }}
          >
            {hover.tag} {hover.box.w}×{hover.box.h}
          </span>
        </div>
      ) : null}
    </div>
  );
}
