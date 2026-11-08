import type { RegionBox, RegionKind } from "@/lib/api/types";

/**
 * 区域的 DOM 侧工具。
 *
 * 几何只有浏览器的布局引擎算得出来，所以这里的函数都在**归档页 iframe 内部**
 * 的文档上跑（同源，父窗口可直接访问）。
 *
 * 参考旧系统 `V2/frontend/src/lib/annotate/script.ts` 的取元素逻辑：
 * 它用 `mouseover` 的 target + 唯一选择器回传给父窗口。重建版把"取元素"
 * 留在父窗口做（`elementFromPoint`），因为**红框要画在父窗口的坐标系里**，
 * 画在 iframe 内反而要处理它自己的滚动/缩放。
 */

/** 视口尺寸（iframe 的布局视口，不是屏幕）。 */
export interface Viewport {
  w: number;
  h: number;
}

/** 元素在 iframe 视口坐标系里的矩形。 */
export function boxOf(el: Element): RegionBox {
  const r = el.getBoundingClientRect();
  return {
    x: Math.round(r.left),
    y: Math.round(r.top),
    w: Math.round(r.width),
    h: Math.round(r.height),
  };
}

/**
 * 元素 → **唯一**选择器。
 *
 * 顺序：`#id` → `tag.class1.class2` → 逐级补 `:nth-of-type()` 到唯一为止。
 * 为什么执着于唯一：区域要跨快照配对，`div > div` 这种选择器在下一屏会指向
 * 别处，配对就错了。
 */
export function stableSelector(el: Element): string {
  const doc = el.ownerDocument;
  const unique = (sel: string) => {
    try {
      return doc.querySelectorAll(sel).length === 1;
    } catch {
      return false;
    }
  };
  const cssEscape = (v: string) => CSS.escape(v);

  if (el.id) {
    const byId = `#${cssEscape(el.id)}`;
    if (unique(byId)) return byId;
  }

  const tag = el.tagName.toLowerCase();
  const cls = Array.from(el.classList)
    .filter((c) => c && !c.startsWith("tvr-"))
    .slice(0, 2)
    .map((c) => `.${cssEscape(c)}`)
    .join("");
  const simple = `${tag}${cls}`;
  if (unique(simple)) return simple;

  const parts: string[] = [];
  let cur: Element | null = el;
  for (let depth = 0; cur && cur !== doc.documentElement && depth < 8; depth += 1) {
    const name = cur.tagName.toLowerCase();
    const parent: Element | null = cur.parentElement;
    if (!parent) {
      parts.unshift(name);
    } else {
      const sameTag = Array.from(parent.children).filter((c) => c.tagName === cur!.tagName);
      parts.unshift(`${name}:nth-of-type(${sameTag.indexOf(cur) + 1})`);
    }
    const candidate = parts.join(" > ");
    if (unique(candidate)) return candidate;
    cur = cur.parentElement;
  }
  return parts.join(" > ") || simple;
}

/**
 * 区域类型：与切分算法同一套几何判据（栏 → 带 → 浮层 → 主块）。
 *
 * 顺序不能换：左导航常常是 `position: fixed`，先判浮层会把它当弹框。
 */
export function regionKind(el: Element, viewport: Viewport): RegionKind {
  const r = el.getBoundingClientRect();
  const style = el.ownerDocument.defaultView?.getComputedStyle(el);
  const z = Number.parseInt(style?.zIndex ?? "", 10);

  const tall = r.height >= viewport.h * 0.6;
  const narrow = r.width <= viewport.w * 0.35;
  if (tall && narrow && r.left <= viewport.w * 0.05) return "left_rail";
  if (tall && narrow && r.right >= viewport.w * 0.95) return "right_rail";

  const wide = r.width >= viewport.w * 0.5;
  const short = r.height <= viewport.h * 0.25;
  if (wide && short) return r.top < viewport.h * 0.6 ? "top_bar" : "bottom_bar";

  if (style?.position === "fixed" || (style?.position === "absolute" && z >= 10)) return "overlay";
  return "block";
}

/** 跨快照身份：**不含坐标**，只有结构信息。 */
export function regionSignature(sel: string, kind: RegionKind): string {
  return `${sel}|${kind}`;
}

/** 区域内文本摘要（列表里给人看的，最多 60 字）。 */
export function textOf(el: Element, limit = 60): string {
  const raw = (el as HTMLElement).innerText ?? el.textContent ?? "";
  return raw.replace(/\s+/g, " ").trim().slice(0, limit);
}

/**
 * 从命中的元素往上找"更像一块"的祖先。
 *
 * 手动标注时人常常点在文字/图标上（`<span>群组空间</span>`），直接取它只会得到
 * 一个 60×16 的碎块。`Shift+点击`走这条：每一步要求面积至少翻倍，
 * 最终停在**第一块"明显更大"的容器**上，一次跳到位而不是让人连点十次。
 */
export function biggerAncestor(el: Element, viewport: Viewport): Element {
  const minArea = viewport.w * viewport.h * 0.02;
  let cur: Element | null = el.parentElement;
  let prevArea = el.getBoundingClientRect().width * el.getBoundingClientRect().height;
  while (cur && cur !== el.ownerDocument.body) {
    const r = cur.getBoundingClientRect();
    const area = r.width * r.height;
    if (area >= minArea && area >= prevArea * 2) return cur;
    prevArea = area;
    cur = cur.parentElement;
  }
  return el;
}

/** 区域颜色的唯一来源（叠加框 / 列表徽章 / 图例共用）。 */
export const REGION_COLOR: Record<RegionKind, string> = {
  left_rail: "#4ade80",
  right_rail: "#f472b6",
  top_bar: "#60a5fa",
  bottom_bar: "#a78bfa",
  block: "#22d3ee",
  overlay: "#fbbf24",
};

export const REGION_LABEL: Record<RegionKind, string> = {
  left_rail: "左栏",
  right_rail: "右栏",
  top_bar: "顶部",
  bottom_bar: "底部",
  block: "区块",
  overlay: "浮层",
};
