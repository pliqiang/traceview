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
 * ★ 已保存的框**不带任何交互**（`pointer-events: none`），只有角上那枚小标签
 *   可点（改名/删除）。框必须只是"套在区域外面的边框"：它一旦吃掉鼠标，
 *   整块区域的页面内容就再也点不动了 —— 而预览的用途恰恰是继续看页面。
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

export function RegionOverlay({
  iframe,
  scale,
  regions,
  annotating,
  onPick,
  onRegionClick,
}: {
  iframe: React.RefObject<HTMLIFrameElement | null>;
  scale: number;
  regions: ArchiveRegion[];
  annotating: boolean;
  onPick?: (target: RegionTarget, point: { x: number; y: number }) => void;
  /** 点区域角标 → 编辑/删除这一块（框本身不拦鼠标，只有标签拦）。 */
  onRegionClick?: (region: ArchiveRegion) => void;
}) {
  const [hover, setHover] = useState<HoverState | null>(null);
  const [marquee, setMarquee] = useState<RegionBox | null>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  /** 按下时的起点（client 坐标 + 预览台坐标），null = 没在拖。 */
  const dragRef = useRef<{ cx: number; cy: number; x: number; y: number } | null>(null);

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

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!annotating || !onPick || e.button !== 0) return;
    // 不让浏览器开始选文字/拖拽，否则拖框会变成选字
    e.preventDefault();
    const p = pointInHost(e.clientX, e.clientY);
    dragRef.current = { cx: e.clientX, cy: e.clientY, x: p.x, y: p.y };
    e.currentTarget.setPointerCapture(e.pointerId);
    setHover(null);
    setMarquee(null);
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

    if (w >= 6 && h >= 6) {
      const doc = iframe.current?.contentDocument;
      if (!doc || scale <= 0) return;
      const rect: RegionBox = {
        x: Math.min(drag.x, p.x) / scale,
        y: Math.min(drag.y, p.y) / scale,
        w: w / scale,
        h: h / scale,
      };
      // 框选：多个同级元素合成一块；框住整块就还是那一块
      const target = groupInRect(doc, rect);
      if (target) {
        onPick(target, p);
        return;
      }
      // 框里没有"整体被框住"的元素（比如拖在了大块空白里）→ 退化成落点那一块
      const fallback = elementAt(e.clientX, e.clientY);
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
  };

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
        const extra = region.members && region.members.length > 1 ? ` · ${region.members.length} 元素` : "";
        return (
          <div
            key={region.id}
            data-tvr-region={region.id}
            style={{
              position: "absolute",
              left: region.box.x * scale,
              top: region.box.y * scale,
              width: region.box.w * scale,
              height: region.box.h * scale,
              border: `1px solid ${color}`,
              // 整块透明：区域内部必须能继续点页面（预览不是截图）
              pointerEvents: "none",
            }}
          >
            {/*
              角标只有序号那一小块可点（改名/删除），名字部分 pointer-events: none。
              整条标签都可点的话，小区域（比如 192×32 的工具条）会被标签整个盖住，
              又变成"这块点不动了"。 */}
            <span
              className="mono absolute left-0 top-0 flex max-w-[240px] items-center gap-1 whitespace-nowrap text-[10px] font-semibold"
              style={{ pointerEvents: "none" }}
            >
              <b
                data-tvr-badge={region.id}
                className="cursor-pointer rounded-sm px-1"
                style={{
                  background: color,
                  color: "#0b1210",
                  pointerEvents: annotating || !onRegionClick ? "none" : "auto",
                }}
                title={
                  annotating
                    ? undefined
                    : `${label}${extra} · 点击改名称/类型，或删除这一块`
                }
                onClick={(e) => {
                  if (annotating || !onRegionClick) return;
                  e.stopPropagation();
                  onRegionClick(region);
                }}
              >
                {i + 1}
              </b>
              <span
                className="truncate rounded-sm px-1"
                style={{ background: `${color}dd`, color: "#0b1210" }}
              >
                {label}
                {extra}
              </span>
            </span>
          </div>
        );
      })}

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
