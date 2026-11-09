import { useEffect, useState } from "react";

import type { LocatorMarkBox } from "@/lib/preview/target-outline";

/**
 * 「列表行 ↔ 画布框」的连线。
 *
 * 为什么是**独立的 `fixed` 全屏 SVG**，而不是塞进画布那层：
 * 画布叠加层在 `crop{overflow:hidden}` 里，连线要伸到画布外的列表项上，
 * 一端必然被裁掉。这里用视口 client 坐标画，天然跨得过去。
 *
 * ★ 只画**选中 + 悬停**这两条（最多 2 条）。全部可见框都连线是几十条，
 *   在一张 1200px 宽的画布上会糊成蛛网 —— 那不是"信息更多"，是更难读。
 *
 * ★ 行 DOM 用 `data-tvr-locator` 现查，不让面板把 ref 传出来：
 *   面板的边界是"只要数据、只报告意图、不假设位置"，让它知道"有人在外面画线
 *   连我"会把这条边界打穿。查询只做 1~2 条，代价可以忽略。
 *
 * ★ 已知限制（写在这里也写进文档）：浮动的定位面板可以被拖到画布上方，
 *   此时线会从面板底下穿过、或被面板遮住。端点仍然是对的（功能成立），
 *   只是不好看。日常用"靠边固定"形态时效果最好 —— 但不因此禁用连线。
 */
export function LocatorLinkOverlay({
  boxes,
  iframe,
  scale,
  activeId,
  hoveredId,
}: {
  /** 描框结果里的元素矩形（iframe 页面坐标）。 */
  boxes: LocatorMarkBox[];
  iframe: React.RefObject<HTMLIFrameElement | null>;
  scale: number;
  activeId?: string | null;
  hoveredId?: string | null;
}) {
  /** 只要一个"该重算了"的计数，几何本身每次渲染现算。 */
  const [, setTick] = useState(0);

  const wanted = [activeId, hoveredId].filter(
    (v, i, a): v is string => Boolean(v) && a.indexOf(v) === i,
  );

  /**
   * 重算的触发源：列表滚动、面板拖动/拉高、窗口缩放。
   *
   * 用捕获阶段的全局 `scroll` + `resize`，而不是去拿面板容器的 ref：
   * 面板可能被替换成固定列（DOM 换壳），监听它的 ref 会在换形态时丢掉。
   * 捕获阶段能收到任意滚动容器的事件（scroll 不冒泡，但捕获能拿到）。
   */
  useEffect(() => {
    let raf = 0;
    const bump = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => setTick((t) => t + 1));
    };
    window.addEventListener("scroll", bump, { capture: true, passive: true });
    window.addEventListener("resize", bump);
    // 面板拖动改的是 inline style，不触发 scroll/resize —— 用一个轻量轮询兜住
    const timer = window.setInterval(bump, 250);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("scroll", bump, true);
      window.removeEventListener("resize", bump);
      window.clearInterval(timer);
    };
  }, []);

  if (!wanted.length) return null;

  const frame = iframe.current;
  if (!frame) return null;
  const fr = frame.getBoundingClientRect();
  if (fr.width === 0) return null;

  const lines = wanted.flatMap((id) => {
    const row = document.querySelector<HTMLElement>(`[data-tvr-locator="${CSS.escape(id)}"]`);
    const box = boxes.find((b) => b.id === id);
    if (!row || !box) return [];
    const rr = row.getBoundingClientRect();
    if (rr.width === 0) return [];
    const boxLeft = fr.left + box.rect.x * scale;
    const boxRight = boxLeft + box.rect.w * scale;
    const y1 = rr.top + rr.height / 2;
    const y2 = fr.top + (box.rect.y + box.rect.h / 2) * scale;
    // 面板在画布右侧 → 从行的左缘出发连到框的右缘；反之从右缘连到左缘。
    // 取近的那条边，线不会横穿整个画布。
    const fromLeft = rr.left > boxLeft;
    return [
      {
        id,
        active: id === activeId,
        x1: fromLeft ? rr.left : rr.right,
        y1,
        x2: fromLeft ? boxRight : boxLeft,
        y2,
      },
    ];
  });

  if (!lines.length) return null;

  return (
    <svg
      data-tvl-links="1"
      className="pointer-events-none fixed inset-0 z-30 h-full w-full"
      style={{ zIndex: 30 }}
    >
      {lines.map((l) => (
        <g key={l.id} data-tvl-link={l.active ? "active" : "hover"}>
          <path
            d={`M ${l.x1} ${l.y1} C ${l.x1 + (l.x2 - l.x1) * 0.4} ${l.y1}, ${
              l.x2 - (l.x2 - l.x1) * 0.4
            } ${l.y2}, ${l.x2} ${l.y2}`}
            fill="none"
            stroke={l.active ? "#f97316" : "#6366f1"}
            strokeWidth={l.active ? 1.6 : 1.1}
            strokeDasharray="3 3"
            opacity={l.active ? 0.95 : 0.7}
          />
          {/* 两端小圆点：一眼看出线接到哪 */}
          <circle cx={l.x1} cy={l.y1} r={2.2} fill={l.active ? "#f97316" : "#6366f1"} />
          <circle cx={l.x2} cy={l.y2} r={2.2} fill={l.active ? "#f97316" : "#6366f1"} />
        </g>
      ))}
    </svg>
  );
}
