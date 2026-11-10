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
 * 单块视图的展示缩放。
 *
 * 和整页视图同一条规矩：**只缩不放**（>100% 是把布局按像素拉伸，字会糊）。
 * 区域比可见区大就缩，比它小就 1:1 居中。
 */
export function fitScale(avail: { w: number; h: number }, box: RegionBox, pad = 24): number {
  if (avail.w <= 0 || avail.h <= 0) return 1;
  return Math.min(1, (avail.w - pad) / box.w, (avail.h - pad) / box.h);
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
    });
  }
  return out;
}
