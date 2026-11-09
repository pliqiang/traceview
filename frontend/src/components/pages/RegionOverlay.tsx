import { useCallback, useRef, useState } from "react";

import type { ArchiveRegion, RegionBox, RegionKind } from "@/lib/api/types";
import {
  groupInRect,
  parentRegion,
  REGION_COLOR,
  REGION_LABEL,
  targetOfElement,
  type RegionTarget,
} from "@/lib/regions";

/**
 * 区域叠加层。
 *
 * 画在**父窗口**的坐标系里，而不是注入 iframe：
 *
 * - 框的位置 = `el.getBoundingClientRect() × scale`，父窗口算得直接；
 * - 标注时需要一层"吃掉鼠标事件"的透明层，否则页面自己的 `onclick` 会先跑
 *   （归档页是允许脚本的），点一下可能触发原站的行为。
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
 * `视口坐标 = (clientX - iframeRect.left) / s`。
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
  regions: ArchiveRegion[];
  annotating: boolean;
  /** 正在编辑的区域（弹框开着）：框用它、并给拖边把手。 */
  editing?: { id: string; box: RegionBox } | null;
  /** 还没保存的新区域（弹框开着）：画一圈虚线提示"松手后是这个框"。 */
  draft?: RegionBox | null;
  viewport: { w: number; h: number };
  onPick?: (target: RegionTarget, point: { x: number; y: number }) => void;
  /** 点区域角标 → 编辑/删除这一块（框本身不拦鼠标，只有角标拦）。 */
  onRegionClick?: (region: ArchiveRegion) => void;
  /** 编辑态拖边 → 只改框，保存时才落盘。 */
  onResize?: (box: RegionBox) => void;
}) {
  const [hover, setHover] = useState<HoverState | null>(null);
  const [marquee, setMarquee] = useState<RegionBox | null>(null);
  /** 拖框时"松手会落成什么"的实时预览（已吸附到 DOM 元素）。 */
  const [snap, setSnap] = useState<{ box: RegionBox; label: string } | null>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  /** 按下时的起点（client 坐标 + 预览台坐标），null = 没在拖。 */
  const dragRef = useRef<{ cx: number; cy: number; x: number; y: number } | null>(null);
  /** 吸附预览的节流：归档页上千节点，逐帧全量算会把手感拖成幻灯片。 */
  const lastSnapRef = useRef(0);
  /** 最近一次的拖框（计算排在定时器里，必须用最新值，不能用捕获的旧值）。 */
  const previewRectRef = useRef<RegionBox | null>(null);
  const snapTimerRef = useRef<number | null>(null);

  const pointInHost = (clientX: number, clientY: number) => {
    const rect = hostRef.current?.getBoundingClientRect();
    if (!rect) return { x: 0, y: 0 };
    return { x: clientX - rect.left, y: clientY - rect.top };
  };

  const elementAt = useCallback(
    (clientX: number, clientY: number): Element | null => {
      const frame = iframe.current;
      const doc = frame?.contentDocument;
      if (!frame || !doc || scale <= 0) return null;
      const rect = frame.getBoundingClientRect();
      const x = (clientX - rect.left) / scale;
      const y = (clientY - rect.top) / scale;
      if (x < 0 || y < 0 || x > rect.width / scale || y > rect.height / scale) return null;
      const el = doc.elementFromPoint(x, y);
      if (!el || el === doc.documentElement || el === doc.body) return null;
      return el;
    },
    [iframe, scale],
  );

  const hoverAt = (e: React.PointerEvent) => {
    const raw = elementAt(e.clientX, e.clientY);
    if (!raw) {
      setHover(null);
      return;
    }
    // Shift 时预览的是"上一层容器"：所见即所点，不会点完才发现跳过头
    const target = targetOfElement(e.shiftKey ? parentRegion(raw) : raw);
    const state = describe(target);
    setHover(e.shiftKey ? { ...state, tag: `↑ ${state.tag}` } : state);
  };

  const draggedRect = (drag: { x: number; y: number }, p: { x: number; y: number }): RegionBox => ({
    x: Math.min(drag.x, p.x) / scale,
    y: Math.min(drag.y, p.y) / scale,
    w: Math.abs(p.x - drag.x) / scale,
    h: Math.abs(p.y - drag.y) / scale,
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

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!annotating || !onPick || e.button !== 0) return;
    // 不让浏览器开始选文字/拖拽，否则拖框会变成选字
    e.preventDefault();
    const p = pointInHost(e.clientX, e.clientY);
    dragRef.current = { cx: e.clientX, cy: e.clientY, x: p.x, y: p.y };
    e.currentTarget.setPointerCapture(e.pointerId);
    setHover(null);
    setMarquee(null);
    setSnap(null);
    clearSnapTimer();
    lastSnapRef.current = 0;
  };

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!annotating) return;
    const drag = dragRef.current;
    if (!drag) {
      hoverAt(e);
      return;
    }
    // 5px 以内还当"点击"：手抖不该把点选变成框选
    if (Math.abs(e.clientX - drag.cx) < 5 && Math.abs(e.clientY - drag.cy) < 5) return;
    const p = pointInHost(e.clientX, e.clientY);
    setMarquee({
      x: Math.round(Math.min(drag.x, p.x)),
      y: Math.round(Math.min(drag.y, p.y)),
      w: Math.round(Math.abs(p.x - drag.x)),
      h: Math.round(Math.abs(p.y - drag.y)),
    });
    previewSnap(draggedRect(drag, p));
  };

  const onPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!annotating || !onPick) return;
    const drag = dragRef.current;
    dragRef.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      /* 指针已经没了，忽略 */
    }
    if (!drag) return;

    const p = pointInHost(e.clientX, e.clientY);
    const w = Math.abs(p.x - drag.x);
    const h = Math.abs(p.y - drag.y);
    setMarquee(null);
    setSnap(null);
    clearSnapTimer();

    if (w >= 6 && h >= 6) {
      const doc = iframe.current?.contentDocument;
      if (!doc || scale <= 0) return;
      const rect = draggedRect(drag, p);
      // 框选：吸附到框里的 DOM 元素（多个同级元素取并集，框住整块就还是那一块）
      const target = groupInRect(doc, rect);
      if (target) {
        onPick(target, p);
        return;
      }
      // 框里没有大小相当的元素（比如拖在大块空白里）→ 退化成**框中心**那一个元素
      const cx = iframe.current!.getBoundingClientRect().left + (rect.x + rect.w / 2) * scale;
      const cy = iframe.current!.getBoundingClientRect().top + (rect.y + rect.h / 2) * scale;
      const fallback = elementAt(cx, cy);
      if (fallback) onPick(targetOfElement(fallback), p);
      return;
    }

    const el = elementAt(e.clientX, e.clientY);
    if (!el) return;
    onPick(targetOfElement(e.shiftKey ? parentRegion(el) : el), p);
  };

  const cancelDrag = () => {
    dragRef.current = null;
    setMarquee(null);
    setSnap(null);
    clearSnapTimer();
  };

  const editingRegion = editing ? regions.find((r) => r.id === editing.id) : undefined;
  const editingColor = editingRegion
    ? REGION_COLOR[editingRegion.kind as RegionKind] ?? REGION_COLOR.block
    : REGION_COLOR.block;

  return (
    <div
      ref={hostRef}
      className="absolute inset-0"
      style={{
        cursor: annotating ? "crosshair" : "default",
        pointerEvents: annotating ? "auto" : "none",
        touchAction: "none",
      }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={cancelDrag}
      onPointerLeave={() => {
        if (!dragRef.current) setHover(null);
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
