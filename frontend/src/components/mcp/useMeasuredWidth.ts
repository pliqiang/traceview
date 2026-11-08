import { useEffect, useRef, useState } from "react";

/**
 * 测量容器宽度（px）。
 *
 * ## 为什么图表非用它不可
 *
 * SVG 写 `viewBox="0 0 720 150"` + `className="w-full"` 时，浏览器会按
 * **宽高比**把整个 viewBox 缩放到容器宽度：容器 1300px 宽 → 高度变成 271px，
 * 连 `fontSize="11"` 也被放大 1.8 倍成 20px。表现就是"图表突然变得又大又空"，
 * 而表格里的字还是 11px，两者对不上。
 *
 * 正确做法是让 viewBox 的**宽度 = 容器实测像素宽度**，高度写死。这样
 * 1 个 SVG 单位 = 1 CSS px：字号是真的 11px，高度是定的，横向还能铺满。
 *
 * `ResizeObserver` 而不是 `window.resize`：容器宽度会因为侧边栏折叠、
 * 浏览器分栏等变化，跟窗口尺寸无关。
 */
export function useMeasuredWidth(fallback = 720): [React.RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(fallback);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // 首次同步取一次，避免首帧用 fallback 画一张错宽度的图再跳一下
    setWidth(Math.max(320, Math.round(el.getBoundingClientRect().width)));
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width;
      if (w) setWidth(Math.max(320, Math.round(w)));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return [ref, width];
}
