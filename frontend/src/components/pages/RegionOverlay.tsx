import { useCallback, useState } from "react";

import type { ArchiveRegion, RegionBox, RegionKind } from "@/lib/api/types";
import { parentRegion, REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 区域叠加层。
 *
 * 画在**父窗口**的坐标系里，而不是注入 iframe：
 *
 * - 框的位置 = `el.getBoundingClientRect() × scale`，父窗口算得直接；
 * - 标注时的 hover 需要一层"吃掉鼠标事件"的透明层，否则页面自己的
 *   `onclick` 会先跑（归档页是允许脚本的），点一下可能触发原站的行为。
 *
 * 换算：iframe 用 `width=vw; transform: scale(s)` 渲染，所以
 * `视口坐标 = (clientX - iframeRect.left) / s`。
 */

export interface HoverState {
  box: RegionBox;
  tag: string;
  text: string;
}

export function RegionOverlay({
  iframe,
  scale,
  regions,
  annotating,
  selectedId,
  onPick,
  onSelect,
}: {
  iframe: React.RefObject<HTMLIFrameElement | null>;
  scale: number;
  regions: ArchiveRegion[];
  annotating: boolean;
  selectedId?: string;
  onPick?: (el: Element, opts: { up: boolean; point: { x: number; y: number } }) => void;
  onSelect?: (id: string) => void;
}) {
  const [hover, setHover] = useState<HoverState | null>(null);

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

  const onMove = (e: React.MouseEvent) => {
    const raw = elementAt(e.clientX, e.clientY);
    if (!raw) {
      setHover(null);
      return;
    }
    // Shift 时预览的是"上一层容器"：所见即所点，不会点完才发现跳过头
    const el = e.shiftKey ? parentRegion(raw) : raw;
    const r = el.getBoundingClientRect();
    setHover({
      box: { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) },
      tag:
        (e.shiftKey ? "↑ " : "") +
        el.tagName.toLowerCase() +
        (el.id ? `#${el.id}` : ""),
      text: (el as HTMLElement).innerText?.trim().slice(0, 40) ?? "",
    });
  };

  const onClick = (e: React.MouseEvent) => {
    if (!annotating || !onPick) return;
    const el = elementAt(e.clientX, e.clientY);
    if (!el) return;
    e.preventDefault();
    e.stopPropagation();
    // 弹框要出现在点击处，所以把点换算成"预览台坐标系"（已乘过 scale）
    const host = e.currentTarget.getBoundingClientRect();
    onPick(el, {
      up: e.shiftKey,
      point: { x: e.clientX - host.left, y: e.clientY - host.top },
    });
  };

  return (
    <div
      className="absolute inset-0"
      style={{ cursor: annotating ? "crosshair" : "default", pointerEvents: annotating ? "auto" : "none" }}
      onMouseMove={annotating ? onMove : undefined}
      onMouseLeave={() => setHover(null)}
      onClick={onClick}
    >
      {/* 已保存 / 草稿的区域框 */}
      {regions.map((region, i) => {
        const color = REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block;
        const active = region.id === selectedId;
        return (
          <div
            key={region.id}
            data-tvr-region={region.id}
            onClick={(e) => {
              if (annotating) return;
              e.stopPropagation();
              onSelect?.(region.id);
            }}
            style={{
              position: "absolute",
              left: region.box.x * scale,
              top: region.box.y * scale,
              width: region.box.w * scale,
              height: region.box.h * scale,
              border: `${active ? 2 : 1}px solid ${color}`,
              boxShadow: active ? `0 0 0 2px ${color}55` : undefined,
              pointerEvents: annotating ? "none" : "auto",
              cursor: annotating ? "inherit" : "pointer",
            }}
          >
            <span
              className="mono absolute left-0 top-0 whitespace-nowrap px-1 text-[10px] font-semibold"
              style={{ background: color, color: "#0b1210" }}
            >
              {i + 1} {REGION_LABEL[region.kind as RegionKind] ?? region.kind}
            </span>
          </div>
        );
      })}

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
