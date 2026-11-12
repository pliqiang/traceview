import type { RegionBox, RegionKind } from "@/lib/api/types";
import { isPositional, locatorCandidates, safeLocator } from "@/lib/locator";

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

/** 32-bit FNV-1a。只用来给"成员集合"做定长摘要，不做安全用途。 */
function fnv1a(input: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < input.length; i += 1) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

/**
 * 多元素区域的跨快照身份。
 *
 * 单元素区域仍然是 `sel|kind`（历史数据不动）。跨同级元素时必须把成员集合也
 * 编进签名 —— 否则"同一容器下选了不同子集"会被当成同一块，保存时互相覆盖。
 *
 * 成员多了原样拼会超过后端的 300 字符上限，超了就退化成"容器 + 个数"：
 * 这种退化会让两个不同子集碰撞，但至少永远能存下去（前端会明确显示块数）。
 */
export function groupSignature(sel: string, kind: RegionKind, memberSels: string[]): string {
  const full = `${sel}|${kind}|g${memberSels.length}:${fnv1a(memberSels.join("\n"))}`;
  return full.length <= 300 ? full : `${sel}|${kind}|g${memberSels.length}`;
}

/**
 * 一次标注选中的目标。
 *
 * 单块：`anchor === members[0]`。跨同级元素：`anchor` 是共同父容器
 * （类型判定和 `sel` 都用它），`members` 是被框住的那些元素。
 */
export interface RegionTarget {
  anchor: Element;
  members: Element[];
  box: RegionBox;
}

/** 单个元素 → 目标。 */
export function targetOfElement(el: Element): RegionTarget {
  return { anchor: el, members: [el], box: boxOf(el) };
}

function unionBox(els: Element[]): RegionBox {
  let x1 = Infinity;
  let y1 = Infinity;
  let x2 = -Infinity;
  let y2 = -Infinity;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    x1 = Math.min(x1, r.left);
    y1 = Math.min(y1, r.top);
    x2 = Math.max(x2, r.right);
    y2 = Math.max(y2, r.bottom);
  }
  return {
    x: Math.round(x1),
    y: Math.round(y1),
    w: Math.round(x2 - x1),
    h: Math.round(y2 - y1),
  };
}

const SKIP_TAGS = new Set(["script", "style", "link", "meta", "title", "noscript", "head"]);

/**
 * 拖框框选 → 一组元素（跨同级元素标注）。
 *
 * 判据是"**整体被框住的最外层元素**"：覆盖率 ≥ 75% 的元素直接算被选中；
 * 另外，**不比框大太多**（面积 ≤ 1.2 倍）且覆盖 ≥ 40% 的也收进来 —— 手画的框
 * 很难刚好罩住一整行，只覆盖 65% 的行如果不收，结果会变成"行里的几个文字
 * 单元格"，那就不是用户想标的那个区域了（实测踩过：框住半行列表，出来 581px
 * 宽的格子并集）。但页面壳/滚动容器不享受这个宽容：否则画个小框会选出整页。
 *
 * 只要元素的某个祖先也整体被框住，就只算那个祖先（否则框住一个按钮会同时选中
 * 它里面的 span / svg / 文字节点，member 清单全是噪音）。
 *
 * 由此得到三种结果：
 *
 * - 1 个：普通单块（框住整个列表容器 = 标这一整块）；
 * - 2 个以上：取它们的共同父容器当锚点，成员就是这些元素 —— 这正是
 *   "把顶部这几个按钮标成一块 / 把左栏这几项标成一块"；
 * - 超过 32 个：退化成"父容器本身一块"（协议上限，也不该有 32 个小块）。
 *
 * 只在 `pointerup` 时算一次（一次 `getBoundingClientRect` 全扫），不做实时预览：
 * 归档页的 DOM 可能上千个节点，逐帧算会把拖框拖成幻灯片。
 */
export function groupInRect(doc: Document, rect: RegionBox): RegionTarget | null {
  const body = doc.body;
  if (!body || rect.w < 6 || rect.h < 6) return null;

  const m = { left: rect.x, top: rect.y, right: rect.x + rect.w, bottom: rect.y + rect.h };
  const drawnArea = rect.w * rect.h;
  const inside: Element[] = [];

  for (const el of Array.from(body.querySelectorAll("*"))) {
    /*
      ★ 跳过我们自己注入的描框/编号节点（拖框成组同样会被它们污染：
        徽章有尺寸、落在框内，会被算成"被框住的成员"）。
        同一个判据在 `elementsInRegion` 里也有一份 —— 两个函数都要，
        因为它们是两条独立的采集路径。
    */
    if (isOurMark(el)) continue;
    const tag = el.tagName.toLowerCase();
    if (SKIP_TAGS.has(tag)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    const iw = Math.min(m.right, r.right) - Math.max(m.left, r.left);
    const ih = Math.min(m.bottom, r.bottom) - Math.max(m.top, r.top);
    if (iw <= 0 || ih <= 0) continue;
    const covered = (iw * ih) / (r.width * r.height);
    const area = r.width * r.height;
    // 75% 以上直接算；40% 以上、但元素不能比框大太多（≤1.2 倍面积）才算。
    // 上界是必须的：页面壳/滚动容器往往也被"覆盖"了六七成，收进来就会把
    // 用户画的"半个列表"放大成整页 —— 实测 3 倍上界已经会把 #dragTarget 收进来。
    if (covered >= 0.75 || (covered >= 0.4 && area <= drawnArea * 1.2)) inside.push(el);
  }
  if (inside.length === 0) return null;

  const picked = new Set(inside);
  const hits = inside.filter((el) => {
    let p = el.parentElement;
    while (p && p !== body && p !== doc.documentElement) {
      if (picked.has(p)) return false;
      p = p.parentElement;
    }
    return true;
  });
  if (hits.length === 0) return null;
  const firstHit = hits[0];
  if (!firstHit) return null;
  if (hits.length === 1) return targetOfElement(firstHit);

  let lca: Element | null = firstHit.parentElement;
  while (lca && !hits.every((h) => lca!.contains(h))) lca = lca.parentElement;
  if (!lca || lca === body || lca === doc.documentElement) {
    // 兜底：拿面积最大的那个，至少给出一块合法的框
    const biggest = hits.reduce((a, b) =>
      a.getBoundingClientRect().width * a.getBoundingClientRect().height >=
      b.getBoundingClientRect().width * b.getBoundingClientRect().height
        ? a
        : b,
    firstHit,
    );
    return targetOfElement(biggest);
  }
  if (hits.length > 32) return targetOfElement(lca);

  const box = unionBox(hits);
  if (box.w < 4 || box.h < 4) return null;
  return { anchor: lca, members: hits, box };
}

/** 区域内文本摘要（列表里给人看的，最多 60 字）。 */
export function textOf(el: Element, limit = 60): string {
  const raw = (el as HTMLElement).innerText ?? el.textContent ?? "";
  return raw.replace(/\s+/g, " ").trim().slice(0, limit);
}

/**
 * 上一层容器（`Shift+点击` 用）。
 *
 * 只上**一层**，而且跳过"和当前一样大"的纯包装层。不做"跳到最近的明显更大的
 * 祖先"—— 实测那会从左侧导航的内层直接跳到整页容器（`#drag-element` 2048×1031），
 * 中间真正的导航容器（200×1031）被跳过，等于选不到。
 */
export function parentRegion(el: Element): Element {
  const area = (node: Element) => {
    const r = node.getBoundingClientRect();
    return r.width * r.height;
  };
  const self = area(el);
  let cur: Element | null = el.parentElement;
  while (cur && cur !== el.ownerDocument.body && cur !== el.ownerDocument.documentElement) {
    if (area(cur) > self * 1.02) return cur;
    cur = cur.parentElement;
  }
  return el;
}

/** 区域颜色的唯一来源（叠加框 / 列表徽章 / 图例共用）。 */export const REGION_COLOR: Record<RegionKind, string> = {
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

// ---------------------------------------------------------------------------
// 区域作用域：单块展示 / 定位 / 对比共用的坐标系
// ---------------------------------------------------------------------------

/**
 * 一块区域的"看世界的窗口"。
 *
 * ★ 为什么需要它：区域在**页面上**的位置会随内容变化（多一行、换一屏），
 * 跨快照对比必须按**区域左上角**对齐，不能按页面对齐。所有"定位 / 对比"
 * 都在这个坐标系里做，页面坐标只在进出边界时换算一次。
 */
export interface RegionScope {
  archiveKey: string;
  signature: string;
  box: RegionBox;
  viewport: Viewport;
}

/** 页面坐标 → 区域局部坐标（单位仍是页面 CSS px，不乘展示缩放）。 */
export function toLocal(scope: RegionScope, p: { x: number; y: number }) {
  return { x: p.x - scope.box.x, y: p.y - scope.box.y };
}

/** 区域局部坐标 → 页面坐标。 */
export function fromLocal(scope: RegionScope, p: { x: number; y: number }) {
  return { x: p.x + scope.box.x, y: p.y + scope.box.y };
}

/** 一个矩形在区域内的什么位置。`intersect` 只要求有交集，`center` 要求中心点在内。 */
export function locateInScope(scope: RegionScope, rect: RegionBox, mode: "center" | "intersect") {
  const local = toLocal(scope, { x: rect.x, y: rect.y });
  const point =
    mode === "center"
      ? { x: rect.x + rect.w / 2, y: rect.y + rect.h / 2 }
      : { x: rect.x, y: rect.y };
  const l = toLocal(scope, point);
  const insidePoint =
    l.x >= 0 && l.y >= 0 && l.x <= scope.box.w && l.y <= scope.box.h;
  const overlap =
    rect.x < scope.box.x + scope.box.w &&
    rect.x + rect.w > scope.box.x &&
    rect.y < scope.box.y + scope.box.h &&
    rect.y + rect.h > scope.box.y;
  return {
    local: { x: local.x, y: local.y, w: rect.w, h: rect.h },
    inside: mode === "center" ? insidePoint : overlap,
    /** 元素是否完全落在区域内（越界时 UI 必须说出来，不能假装在区域内）。 */
    full:
      local.x >= 0 &&
      local.y >= 0 &&
      local.x + rect.w <= scope.box.w &&
      local.y + rect.h <= scope.box.h,
  };
}

/**
 * 页面坐标落在哪一块上。
 *
 * 命中多个时取**面积最小**的那块：外栏包着内容栏时，点内容应该算内容那块。
 * 完全没命中返回 `null`（不返回"最接近的一块"—— 那会让"这块之外"永远有答案）。
 */
export function regionAt(
  regions: { id: string; signature: string; box: RegionBox; name?: string }[],
  p: { x: number; y: number },
) {
  let best: (typeof regions)[number] | null = null;
  for (const r of regions) {
    const b = r.box;
    if (p.x < b.x || p.y < b.y || p.x > b.x + b.w || p.y > b.y + b.h) continue;
    if (!best || b.w * b.h < best.box.w * best.box.h) best = r;
  }
  return best;
}

/**
 * 单块视图的展示缩放（**只缩不放**）。
 *
 * 这是"完整展示"：区域比可见区大就缩，比它小就 1:1 居中。
 * 它也是**切换切块后的默认值** —— 与引入缩放之前的行为逐像素一致。
 */
export function fitScale(avail: { w: number; h: number }, box: RegionBox, pad = 24): number {
  if (avail.w <= 0 || avail.h <= 0) return 1;
  return Math.min(1, (avail.w - pad) / box.w, (avail.h - pad) / box.h);
}

/**
 * 缩放口径。
 *
 * ★ 切块彼此**不共用比例**。切换切块一律回到"完整展示"（`fitScale`）——
 *   早先做成了全局记住一份，结果调过 A 块之后切到 B 块还是那个比例，
 *   而 B 块本来装得下，被强行放大后边上全是空白。那是错的行为。
 *
 * ★ 只有"大到看不清"的块才需要缩放，判据是**在 100% 下超出可见区多少**：
 *   < 1.2（超 20% 以内）算装得下，不值得动；≥ 1.2 才认为是"这一块太大，
 *   完整展示会小到看不清"。
 *
 * ★ 放大目标是 `zoomTo`，取值见 `zoomToFor()` —— 推荐"铺满"而不是"填 100%"：
 *   铺满保证至少有一轴用尽可见区（不浪费空间），且上限压在 100%
 *   以免位图放大糊字。
 */
export const FOCUS = {
  /** 100% 下超过可见区的倍数阈值。1.2 = 超过 20% 才算"大到需要缩放"。 */
  overflowTrigger: 1.2,
  /** 铺满时允许的最大比例（不超原始大小）。 */
  maxZoom: 1,
  /** 缩放下限（再小就没有可读性了）。 */
  minZoom: 0.2,
  /** 与 `fitScale` 同一个内边距，保证两条路径的留白一致。 */
  pad: 24,
} as const;

/** 块在 100% 下相对可见区的大小（1.2 = 超出 20%）。 */
export function overflowRatio(
  avail: { w: number; h: number },
  box: RegionBox,
): { x: number; y: number } {
  if (avail.w <= 0 || avail.h <= 0 || box.w <= 0 || box.h <= 0) return { x: 1, y: 1 };
  return { x: box.w / avail.w, y: box.h / avail.h };
}

/**
 * 这块在 100% 下是否"大到需要缩放"。
 *
 * 只有超出一轴 20% 以上才算；两轴都装得下（或只是略微超出）就走完整展示。
 */
export function shouldZoom(avail: { w: number; h: number }, box: RegionBox): boolean {
  const r = overflowRatio(avail, box);
  return Math.max(r.x, r.y) >= FOCUS.overflowTrigger;
}

/**
 * 推荐比例：**铺满**可见区，但不超原始大小。
 *
 * 为什么是"铺满"（cover）而不是"装下"（contain）：
 *   · 装下就是 `fitScale` —— 那正是我们嫌小的那个值，用它等于没改；
 *   · 铺满让受限轴用尽可见区，另一个轴裁掉一部分（靠居中/平移去看），
 *     这是"字尽量大 + 还能定位到目标"之间的折中。
 *
 * 实测（954×888 可见区）：
 *   · 顶栏 1805×72：装下 52% → 铺满上限 **100%**（纵向远小于可见区，横向裁掉一半）
 *   · 主块 1521×907：装下 61% → 铺满 **98%**（几乎就是原始大小）
 *   · 左导航 200×1031：装下 86%，但只有 116% 的超标量 → **不触发**
 */
export function zoomToFor(avail: { w: number; h: number }, box: RegionBox): number {
  if (avail.w <= 0 || avail.h <= 0 || box.w <= 0 || box.h <= 0) return 1;
  const cover = Math.max(avail.w / box.w, avail.h / box.h);
  return Math.max(FOCUS.minZoom, Math.min(FOCUS.maxZoom, cover));
}

/** 自动适配 / 放大之后的视角。 */
export interface FocusView {
  /** 页面 px → 屏幕 px。 */
  scale: number;
  /** 要显示的页面区域。 */
  win: RegionBox;
  /** 当前比例是不是"缩放后"的（而非完整展示）。状态栏用它决定说什么。 */
  zoomed: boolean;
}

/** 把一个窗口居中到目标上，并夹进 container 之内。 */
function centerOn(
  container: RegionBox,
  size: { w: number; h: number },
  target: RegionBox | null,
): RegionBox {
  // ★ 只有"窗口装不下容器"的那一轴才需要平移。
  //   装得下的轴固定取容器起点 —— 整块可见时平移只会把内容推出去。
  const pick = (axis: "x" | "y"): number => {
    const start = axis === "x" ? container.x : container.y;
    const span = axis === "x" ? container.w : container.h;
    const winSpan = axis === "x" ? size.w : size.h;
    if (winSpan >= span) return start;
    if (!target) return start + Math.floor((span - winSpan) / 2);
    const tCenter = axis === "x" ? target.x + target.w / 2 : target.y + target.h / 2;
    // 先按目标居中，再夹进容器：夹的理由是"不要露出块外面的内容"
    const want = tCenter - winSpan / 2;
    return Math.round(Math.max(start, Math.min(start + span - winSpan, want)));
  };
  // ★ 尺寸取整后再用，且下限 1：`Math.floor` 之后可能变成 0，
  //   而 0 宽的裁剪框会让整个画布塌掉（表现为"什么都不显示"）。
  const w = Math.max(1, Math.floor(size.w));
  const h = Math.max(1, Math.floor(size.h));
  return { x: pick("x"), y: pick("y"), w, h };
}

/**
 * 单块视图的缩放与窗口。
 *
 * ★ 只有**两种**比例，来源不同、生命周期不同。这是这条功能唯一的抽象：
 *
 *   ① **默认比例**（`defaultScale`）：按当前切块的几何算出来的完整展示值。
 *      每次切块都用它，没有例外 —— 一进去永远先看到整块。
 *
 *   ② **定位比例**（`focusScale`）：点定位时自动放大算出来的、或手动 ± 拧出来的。
 *      **跨切块保存**（一个全局值），因为"我要看细节"这件事与是哪一块无关。
 *      点「适应」把它置空，于是退回 ①。
 *
 *   优先级只有一条：`focusScale > 0 ? focusScale : defaultScale`。
 *   没有第三档，没有"要不要自动放大"的开关 —— 那个开关是上一版混乱的根源
 *   （它按块持久，于是切回去时"一进去就是 100%"，与"切块看整块"的意图直接冲突）。
 *
 * ★ 为什么"放大"而不是"把窗口裁得更紧"：屏幕字号 = 页面 px × `scale`。
 *   裁窗口只改"看多少"，不改字号 —— 15% 的比例下把窗口裁到 200px 宽，
 *   字还是 1.5px 高。要看清只能提高 `scale`。
 */
export function focusView(
  avail: { w: number; h: number },
  box: RegionBox,
  opts: {
    /** ② 定位/手动比例。`0` = 没有，退回 ① 默认比例。 */
    focusScale?: number;
    /** 居中目标（点中的那条定位）。 */
    target?: RegionBox | null;
  } = {},
): FocusView {
  const { focusScale = 0, target = null } = opts;
  // ① 默认比例：每次切块都从它开始
  const base = fitScale(avail, box, FOCUS.pad);
  // 退化情形：尺寸还没测到、或块自己没有几何 —— 不做任何换算，1:1 显示
  if (avail.w <= 0 || avail.h <= 0 || box.w <= 0 || box.h <= 0) {
    return { scale: 1, win: box, zoomed: false };
  }

  // 唯一的优先级
  const usingFocus = focusScale > 0;
  const scale = Math.max(
    0.05,
    usingFocus ? Math.max(FOCUS.minZoom, Math.min(2, focusScale)) : base,
  );

  // 窗口大小：装得下就整块可见（另一轴留白居中），装不下就按比例裁
  const w = Math.min(box.w, avail.w / scale);
  const h = Math.min(box.h, avail.h / scale);
  // 目标夹进块内：拖框成员可能越界，越界的目标会把窗口推出块外
  const clampedTarget = target
    ? {
        x: Math.max(box.x, Math.min(box.x + box.w - 1, target.x)),
        y: Math.max(box.y, Math.min(box.y + box.h - 1, target.y)),
        w: Math.max(1, Math.min(box.w, target.w)),
        h: Math.max(1, Math.min(box.h, target.h)),
      }
    : null;

  return { scale, win: centerOn(box, { w, h }, clampedTarget), zoomed: usingFocus };
}

/** 采集出来的一条候选元素（还没交给后端）。 */
export interface CollectCandidate {
  /**
   * 身份选择器。进 `signature`，用于跨快照配对。
   *
   * ★ 保持旧算法（`stableSelector`）。换掉它会让已存块/标注的签名全部失配，
   *   而签名是"同一块"的唯一凭据。新算法输出在 `locator`。
   */
  selector: string;
  /**
   * 可读、可移植的标准 CSS 定位（给人看、拿去别处用的那一份）。
   *
   * 由 `css-selector-generator` 生成，见 `lib/locator.ts`。
   */
  locator: string;
  /** `locator` 是否只能靠位置序号 —— 是的话界面上要标"不可靠"。 */
  locator_positional: boolean;
  /**
   * 同一元素的**多条**定位候选，按置信度降序。
   *
   * ★ 候选来源必须不同（测试钩子 / 唯一 class / 祖先作用域 / 受控属性），
   *   不能是同一个锚点换写法 —— 后者实测跨快照零提升。
   *   默认保存第一条（置信度最高），详情列可以选别的。
   */
  locator_candidates: import("./locator").LocatorCandidate[];
  tag: string;
  text: string;
  local_box: { x: number; y: number; w: number; h: number };
  /**
   * 这个候选对应的**真实元素**。
   *
   * ★ 只给 `handleCollect` 在内存里做去重用，**不进 `StagedLocator`、不落盘**：
   *   它是活 DOM 节点，跨快照没有意义，序列化出去只是一坨无用字段。
   *
   * ★ 为什么必须有它（用户第 2 点）：现有去重只比 `selector` **字符串**。
   *   模板覆盖的 10 个 `div.file-name` 行，身份 selector 是
   *   `div:nth-of-type(2) > div:nth-of-type(1) > …` 这种 nth 链，
   *   和已保存那条的 selector 不相等 → 全部被当成新元素重新采一遍。
   *   实测（真实归档 4c9bc87e）：候选 46 个，其中 **10 个与模板集合是
   *   同一批元素**。字符串相等判不出这件事，元素身份 `===` 才行。
   */
  el: Element;
}

const INTERACTIVE = new Set(["a", "button", "input", "img", "select", "textarea", "label"]);

/** 元素自己的直接文本（不含子孙的），用来判断"这是不是一个人能认出的东西"。 */
function ownText(el: Element): string {
  let out = "";
  for (const node of Array.from(el.childNodes)) {
    if (node.nodeType === 3) out += node.textContent ?? "";
  }
  return out.replace(/\s+/g, " ").trim();
}

/**
 * 我们**自己注入**到页面里的节点/属性，采集时必须跳过。
 *
 * ★ 这是一条真实回归的修复，不是防御性代码：
 *   未保存行也要描框之后，描框会往 iframe 里插
 *   `[data-tv-loc]` 属性 + `<span data-tv-locnum>` 编号徽章（有尺寸、在区域内）。
 *   采集循环遍历 `body.querySelectorAll("*")` 时会把**徽章本身**当成
 *   "一个有文本、可见、尺寸达标的 span" 收进来。
 *   实测：`elementsInRegion` 从 29 → 59。
 *   后果不是多几条垃圾，而是**去重整条失效**：第二次采集时这批徽章
 *   还不是"已存在"，于是又生成一批新 selector，列表从 29 涨到 58，
 *   越点越多（第 3 次 87…）。
 */
/** 这个元素是不是我们自己画上去的（描框 / 编号 / 高亮）。 */
function isOurMark(el: Element): boolean {
  if (el.hasAttribute("data-tv-locnum")) return true;
  if (el.hasAttribute("data-tv-loc")) return true;
  if (el.hasAttribute("data-tv-target")) return true;
  if (el.hasAttribute("data-tv-outline")) return true;
  // `tvr-` 前缀的 class 也是我们加的
  for (const c of Array.from(el.classList)) {
    if (c.startsWith("tvr-")) return true;
  }
  return false;
}

/**
 * 采集一块区域里的元素候选（定位的原料）。
 *
 * 判据刻意保守 —— 区域里通常有几百个节点，全收下来人一眼就看不出哪条是哪条：
 *
 * - 中心点必须落在区域内（部分越界的算"不属于这块"）；
 * - 尺寸 ≥ 6×6 且可见（`display:none` / 0×0 的占了 95 个零尺寸元素，实测）；
 * - 只收**有自己文本**或**本身就是可交互元素**的节点 —— 纯布局 `div` 不收，
 *   否则列表每一行会同时出现 行 / 行里的 4 个格子 / 格子里 2 个 span。
 * - **跳过我们自己注入的描框/编号节点**（见 `isOurMark`）。
 *
 * 结果按文档顺序（≈ 视觉顺序），最多 `limit` 条。
 */
export function elementsInRegion(doc: Document, box: RegionBox, limit = 128): CollectCandidate[] {
  const body = doc.body;
  if (!body) return [];
  const out: CollectCandidate[] = [];
  const seen = new Set<string>();

  for (const el of Array.from(body.querySelectorAll("*"))) {
    if (out.length >= limit) break;
    /*
      ★ 跳过我们自己注入的描框/编号节点。必须放在**这里**（elementsInRegion
        的主循环），不是别处 —— 我第一次加到了另一个函数的同名循环里，
        代码看着"加了"，行为一点没变，白排查一轮。

      为什么非加不可：描框会往 iframe 插 `<span data-tv-locnum>` 编号徽章，
      它有尺寸、有文本、落在区域内，后面每条判据都拦不住。实测：
        · elementsInRegion 从 29 → 58
        · 更糟的是它让"再点采集去重"整条失效：这批徽章第二次采集时
          才算"新元素"，于是又生成一批，列表 29 → 58 → 87 越点越多。
    */
    if (isOurMark(el)) continue;
    const tag = el.tagName.toLowerCase();
    if (SKIP_TAGS.has(tag)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) continue;
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    if (cx < box.x || cy < box.y || cx > box.x + box.w || cy > box.y + box.h) continue;
    const style = doc.defaultView?.getComputedStyle(el);
    if (style && (style.display === "none" || style.visibility === "hidden")) continue;
    if (Number(style?.opacity ?? "1") < 0.05) continue;

    const text = ownText(el);
    if (!text && !INTERACTIVE.has(tag)) continue;

    let sel: string;
    try {
      sel = stableSelector(el);
    } catch {
      continue;
    }
    if (seen.has(sel)) continue;
    seen.add(sel);

    out.push({
      selector: sel,
      // ★ 另存一份"可读定位"：`selector` 是**身份**（进签名，跨快照配对用），
      //   不能动；`locator` 是**给人看的、能拿去别处用的**标准 CSS。
      //   两者分开是因为换生成算法会改变 selector 字符串，
      //   而已存的 5 块 / 75 条的签名全都基于旧算法 —— 直接换会让它们全部失配。
      //   详见 docs/locator-strategy-review.md §7 ①。
      locator: safeLocator(el),
      locator_positional: isPositional(safeLocator(el)),
      locator_candidates: locatorCandidates(el),
      tag,
      text: text.slice(0, 120),
      local_box: {
        x: Math.round(r.left - box.x),
        y: Math.round(r.top - box.y),
        w: Math.round(r.width),
        h: Math.round(r.height),
      },
      el,
    });
  }
  return out;
}

/**
 * 把采集候选切成「真正新的」和「已覆盖的」—— 按**元素身份**，不是字符串。
 *
 * ★ 为什么单独抽成纯函数（而不是写在 `handleCollect` 里）：
 *   它可以被真实浏览器脚本直接断言（真实文档 + 真实元素），
 *   而不是只能靠点 UI 去间接验证。上一轮"采集到 10 个重复"这件事
 *   在 UI 上表现为"列表里多了 10 行"，很难一眼认出是哪 10 个。
 *
 * ★ `covered` 里必须包含**模板覆盖的整族**，不只是已保存定位自己那一个元素。
 *   用户第 2 点的原话：「我这已经匹配元素了，匹配上的应该就不进行采集了吧？」
 *   —— 一条模板声明了"这 10 行是同一族"，那它们就已经被这条资产表达过了，
 *   再各采一条单元素定位，等于把同一件事说 11 遍。
 *
 * ★ 只按元素身份去重，**不**按 `locator`/文本去重：两个不同元素完全可能
 *   有相同文本（列表里两行都叫「-」），那是两行、不是重复。
 */
export function splitCollected<T extends { el: Element }>(
  cands: T[],
  covered: Set<Element> | Iterable<Element>,
): { fresh: T[]; skipped: T[] } {
  /*
    ★ 必须**复制**一份，不能直接拿 `covered` 当工作集。

      上一版写的是 `const seen = covered instanceof Set ? covered : new Set(covered)`，
      然后在循环里 `seen.add(...)` —— 于是调用方传进来的集合被**就地改写**了。
      实测代价：验证脚本想事后用同一个 `covered` 判断"新草稿里有没有混进族成员"，
      结果因为集合已经被塞满了全部候选，过滤出来的"命中"是假的
      （`freshHasFamilyText` 把 36 个全列了出来，而真正的族成员只有 10 个）。

      这类"函数偷偷改了参数"的 bug 在生产代码里同样会咬人：`handleCollect`
      先构造覆盖集合、再做别的事，中间这个集合已经不等于它本来的含义了。
  */
  const seen = new Set<Element>(covered);
  const fresh: T[] = [];
  const skipped: T[] = [];
  for (const c of cands) {
    // ★ 同一批里两个候选指向同一元素（不同 selector 写法）也只留一条 ——
    //   否则草稿列表会出现两行指向同一个元素，保存后是两条冗余资产。
    //   所以"检查"和"登记"是同一个 `seen`：既吃已覆盖集合，也吃本批已收的。
    if (seen.has(c.el)) {
      skipped.push(c);
      continue;
    }
    seen.add(c.el);
    fresh.push(c);
  }
  return { fresh, skipped };
}
