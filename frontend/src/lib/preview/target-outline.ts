/**
 * 在预览 iframe 里把目标元素框出来 —— 迁移自旧版
 * `V2/frontend/src/components/snapshot/action-target-overlay.tsx`。
 *
 * 旧版的做法是"量出 rect → 在父层画一个 SVG 方块"。这里换成**在 iframe
 * 文档里直接加一个 outline**，三个原因：
 *
 * 1. 预览面板对整个 iframe 做了 `transform: scale()`，父层坐标要自己乘比例，
 *    缩放/滚动一变就得重算；outline 由页面自己跟着元素走，天然正确。
 * 2. 旧版要挂 scroll/resize 监听 + 120ms/480ms 两次补测，全是为了对抗
 *    "量完又动了"。outline 不需要这一整套。
 * 3. 跨 iframe 的目标：旧版要累加 `frameElement.getBoundingClientRect()`，
 *    这里只要在**元素自己所在的 document** 里加样式即可。
 *
 * 代价：样式可能被页面自己的 `outline: none !important` 顶掉——用
 * `!important` 加在同样优先级上已覆盖绝大多数情况，且这是只读预览，可接受。
 */

/** Playwright 复合 selector 里浏览器能直接求值的那一段。 */
export type ParsedSelector = {
  kind: "css" | "xpath";
  query: string;
  nth: number | null;
  /**
   * 选择器里有 `internal:control=enter-frame` —— 目标在**子帧**里，不在本文档。
   *
   * 实测 trace 4 有 21 条这样的 action（`xpath=//iframe[…] >> internal:control=enter-frame
   * >> div.tag-body …`）。不区分的话会先在主文档里查一遍，主文档恰好也有同名
   * 结构时就会框错。
   */
  inFrame: boolean;
};

const NTH_RE = /^nth=(\d+)$/i;

/**
 * 从 `a >> internal:control=enter-frame >> b >> nth=2` 里取出 `b` 和第 2 个匹配。
 *
 * 返回 null 表示"浏览器求不了值"（`text=` / `:has-text()` 这类 Playwright
 * 专有语法）——宁可不框，也不能框错地方。
 */
export function parsePlaywrightSelector(raw: string | null | undefined): ParsedSelector | null {
  if (!raw) return null;

  let nth: number | null = null;
  let inFrame = false;
  const kept: string[] = [];
  // 末尾是"求不了值的伪选择器"时必须放弃，不能拿它**前面**那段当目标：
  // 实测 `xpath=…/iframe >> internal:control=enter-frame >> internal:text="导入文件"i`
  // 若只保留前段，红框会画在整个 iframe（1615×872）上，看着像"定位成功"，
  // 实际指错了元素 —— 一个会撒谎的框比没有框更糟。
  let tailUnsupported = false;

  for (const piece of raw.split(">>")) {
    const part = piece.trim();
    if (!part) continue;
    const m = NTH_RE.exec(part);
    if (m) {
      nth = Number(m[1]);
      continue;
    }
    const low = part.toLowerCase();
    if (low.startsWith("internal:")) {
      // enter-frame 只是"进下一层"，后面一定还跟着真选择器，它自身不是目标。
      if (low.startsWith("internal:control=enter-frame")) {
        inFrame = true;
        tailUnsupported = false;
      } else {
        // 其余 internal:* 是 Playwright 的文本/角色引擎，我们求不了值
        tailUnsupported = true;
      }
      continue;
    }
    kept.push(part);
    tailUnsupported = false;
  }
  if (!kept.length || tailUnsupported) return null;

  const last = kept[kept.length - 1]!;
  const low = last.toLowerCase();
  if (low.startsWith("xpath=")) return { kind: "xpath", query: last.slice(6), nth, inFrame };
  if (low.startsWith("css=")) return { kind: "css", query: last.slice(4), nth, inFrame };
  // ★ 不带前缀的 xpath：Playwright 自己就自动识别 `//` / `..` 开头，我们跟它对齐。
  // 实测 trace 5 有两条（`//div[text()="管理控制台"]`、`//li[@role='menuitem'…]`）
  // 没有 `xpath=` 前缀，当成 CSS 交给 querySelectorAll 会抛 SyntaxError → 静默不框。
  if (/^(\(*\s*\/\/|\.\.)/.test(last)) return { kind: "xpath", query: last, nth, inFrame };
  if (low.startsWith("text=") || low.includes(":has-text(") || low.includes(":text-is(")) {
    return null;
  }
  return { kind: "css", query: last, nth, inFrame };
}

function safeDocument(frame: HTMLIFrameElement): Document | null {
  try {
    return frame.contentDocument;
  } catch {
    // sandbox 不透明源（没有 allow-same-origin）时浏览器拒绝访问
    return null;
  }
}

function runQuery(doc: Document, parsed: ParsedSelector): Element[] {
  try {
    if (parsed.kind === "xpath") {
      const result = doc.evaluate(parsed.query, doc, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
      const out: Element[] = [];
      for (let i = 0; i < result.snapshotLength; i += 1) {
        const node = result.snapshotItem(i);
        // ★ 不能写 `node instanceof Element`：这个 node 来自 **iframe 自己的文档**，
        // 它的构造函数在另一个 realm 里，跨 realm 的 instanceof 恒为 false。
        // 实测后果是"xpath 明明命中 1 个节点，却被当成 0 个"——所有 xpath= 动作
        // （实测占带 selector 动作的一半）的红框因此从不出现，且不报任何错。
        // nodeType 是原始值，跨 realm 可靠；1 = ELEMENT_NODE。
        if (node && node.nodeType === 1) out.push(node as Element);
      }
      return out;
    }
    return Array.from(doc.querySelectorAll(parsed.query));
  } catch {
    // 非法 selector：页面里可能有各种古怪语法，静默跳过
    return [];
  }
}

/**
 * 在本文档里找；找不到就递归进子 iframe 找。
 *
 * 递归是必要的：实测六成以上带 selector 的动作走 `enter-frame`，
 * 元素在子帧里，只查主文档会全部落空。
 *
 * ★ 反过来也成立：selector 里带 `enter-frame` 时，目标**只在子帧里**，
 * 本文档查出来的同形元素一定是错的（Playwright 的 `enter-frame` 语义就是
 * "把查找范围换到那个帧"）。所以那时本文档直接跳过。
 */
export function queryInDocumentTree(doc: Document, parsed: ParsedSelector): Element | null {
  return findIn(doc, parsed, !parsed.inFrame);
}

function findIn(doc: Document, parsed: ParsedSelector, includeSelf: boolean): Element | null {
  if (includeSelf) {
    const nodes = runQuery(doc, parsed);
    if (nodes.length) {
      if (parsed.nth !== null) return nodes[parsed.nth] ?? null;
      return nodes[0] ?? null;
    }
  }
  for (const frame of Array.from(doc.querySelectorAll("iframe"))) {
    const inner = safeDocument(frame);
    if (!inner) continue;
    // 进了子帧就"在这里找"，不再跳过它自己的文档
    const hit = findIn(inner, parsed, true);
    if (hit) return hit;
  }
  return null;
}

const STYLE_ID = "tv-target-mark";

const MARK_CSS =
  '[data-tv-target="1"]{' +
  "outline:2px solid #ff2d2d !important;" +
  "outline-offset:-1px !important;" +
  "box-shadow:0 0 0 1px rgba(255,255,255,.9),inset 0 0 0 1px rgba(255,45,45,.25) !important" +
  "}";

/**
 * 这个元素在屏幕上**真的看得见**吗？
 *
 * ★ 为什么必须判：组件库普遍把"真控件"做成透明覆盖层 —— antd 的
 * `.ant-checkbox-input` / `.ant-radio-input` / `.ant-switch-input` 是
 * `opacity: 0` 的绝对定位 input（尺寸 14×14，由同级 `-inner` 画外观），
 * 文件上传则是 `display: none` 的 input。这些元素**能被 selector 命中**
 * （实测 `hits: 1`，属性也标上了），但 opacity 0 会把它自己的 outline 和
 * box-shadow 一起抹掉 —— 于是"标识没出现"，看着像定位失败。
 *
 * 判定是"沿祖先链累乘"，不只看自己：父级 opacity 0 时子元素照样不可见。
 */
function isInvisible(el: Element): boolean {
  const rect = el.getBoundingClientRect();
  // 0×0 也算不可见：框出来是空的一圈，等于没框
  if (rect.width < 2 || rect.height < 2) return true;

  let node: Element | null = el;
  for (let i = 0; i < 8 && node; i += 1) {
    const cs = node.ownerDocument.defaultView?.getComputedStyle(node);
    if (!cs) break;
    if (cs.display === "none" || cs.visibility === "hidden") return true;
    if (Number(cs.opacity) < 0.05) return true;
    node = node.parentElement;
  }
  return false;
}

/**
 * 真正该画框的元素：命中点看不见时，往上找最近一个看得见的祖先。
 *
 * antd 复选框因此会框在 `span.ant-checkbox` 上——那是人眼看到的那个方框，
 * 而不是它下面那层 `opacity: 0` 的 input。
 *
 * ★ 上溯必须是**有界**的，否则会把"整个已被关掉的菜单"框成整页一块。
 * 实测 trace 4 的 `call@87`：目标是弹出菜单里的一项，点完之后菜单已经
 * `display:none`，无界上溯会一路爬到 `<section>`（1595×800）并在那里画框 ——
 * 一个比"没框"更误导的结果。
 *
 * 界怎么定：只接受面积不超过 `max(原面积×8, 6000px²)` 的祖先。控件的外层
 * 包装（checkbox 的 span、file input 的 label）通常只比里面大一点；
 * 而容器一旦跨过这个量级，它指的就不再是"这个控件"了。
 */
function pickMarkTarget(el: Element): Element | null {
  if (!isInvisible(el)) return el;

  const rect = el.getBoundingClientRect();
  // 0×0 的隐藏 input（file / 折叠态控件）取兜底下限 6000px²（≈77×77）
  const limit = Math.max(Math.max(1, rect.width * rect.height) * 8, 6000);

  let node: Element | null = el.parentElement;
  for (let i = 0; i < 4 && node; i += 1) {
    const tag = node.tagName.toLowerCase();
    if (tag === "body" || tag === "html") break;
    const up = node.getBoundingClientRect();
    if (up.width * up.height > limit) break;
    if (!isInvisible(node)) return node;
    node = node.parentElement;
  }
  return null;
}

/**
 * 把目标元素框出来。返回是否真的找到。
 *
 * 每次调用先清掉上一次的标记：同一帧可能因为补测被调用多次，不清会把
 * 上一轮命中的元素一起留着（看起来像"框了俩"）。
 */
export function highlightTarget(doc: Document | null, parsed: ParsedSelector): boolean {
  if (!doc) return false;

  const hit = queryInDocumentTree(doc, parsed);
  if (!hit) return false;
  const el = pickMarkTarget(hit);
  if (!el) return false;

  const owner = el.ownerDocument;
  for (const prev of Array.from(owner.querySelectorAll("[data-tv-target]"))) {
    prev.removeAttribute("data-tv-target");
  }
  if (!owner.getElementById(STYLE_ID)) {
    const style = owner.createElement("style");
    style.id = STYLE_ID;
    style.textContent = MARK_CSS;
    (owner.head ?? owner.documentElement).appendChild(style);
  }
  el.setAttribute("data-tv-target", "1");
  return true;
}

/** iframe 的 contentDocument（跨源时返回 null）。 */
export function iframeDocument(frame: HTMLIFrameElement | null): Document | null {
  return frame ? safeDocument(frame) : null;
}
