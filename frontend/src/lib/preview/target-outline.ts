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
 * 给「集合探针」用的求值入口。
 *
 * ★ 为什么不直接导出 `runQuery`：它对非法 selector 静默返回 `[]`，
 *   而模板必须把「求不了」（跨源/语法错）和「求了但没有」**分开说** ——
 *   压平会把一次工具故障显示成"这一族元素消失了"。
 *   这里复用同一个 `runQuery`（不复制求值逻辑），只额外把异常转成判别结果。
 *
 * ★ 只查主文档，不递归进子帧：模板是"这一屏里的一组同模板行"，跨帧的
 *   语义由 `inFrame` 那套 Playwright 复合 selector 负责，不属于模板层。
 */
export function evaluateAll(
  doc: Document | null,
  parsed: ParsedSelector,
): { ok: true; elements: Element[] } | { ok: false; why: string } {
  if (!doc) return { ok: false, why: "读不到 iframe 文档（可能跨源）" };
  // ★ 不能靠 `runQuery` 抛错：它对非法 selector 是**静默**返回 `[]`
  //   （描框层要的就是"求不了就别画"）。集合探针必须区分二者，所以在调用
  //   `runQuery` **之前**先用同一把尺子做一次语法预检：
  //   · CSS → `querySelector` 会在非法语法时抛 SyntaxError；
  //   · XPath → `document.evaluate` 会在非法语法时抛 XPathException。
  //   预检抛错 = 求不了（unsupported）；不抛错但 `runQuery` 返回空 = 真的没有。
  try {
    if (parsed.kind === "xpath") {
      doc.evaluate(parsed.query, doc, null, XPathResult.ANY_TYPE, null);
    } else {
      doc.querySelector(parsed.query);
    }
  } catch (e) {
    return { ok: false, why: `选择器语法无效：${(e as Error)?.message ?? String(e)}` };
  }
  try {
    const elements = runQuery(doc, parsed);
    return { ok: true, elements };
  } catch (e) {
    return { ok: false, why: `选择器求值失败：${(e as Error)?.message ?? String(e)}` };
  }
}

/**
 * 元素在屏幕上是否可见（复用描框层的 `isInvisible`）。
 *
 * ★ 必须复用同一套判据：`elementsInRegion` 采集时按「可见 + 中心点」过滤，
 *   集合探针若用另一套，界面上的 `×N` 会和采集结果对不上 —— 两个都对、
 *   却互相打脸的数字。
 */
export function isElementVisible(el: Element): boolean {
  return !isInvisible(el);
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

// ---------------------------------------------------------------------------
// 定位描框（多条一起标）
// ---------------------------------------------------------------------------

/**
 * 为什么描框也注入 iframe、而不是像区域框那样画在父窗口：
 *
 * 1. **跟着元素走**：父窗口要自己乘 `scale`、算 `win.x` 平移，缩放或裁剪窗口
 *    一变就得全套重算；`outline` 由页面自己跟着元素，天然正确。
 * 2. **不被裁剪**：父窗口那层在 `crop{overflow:hidden}` 里，元素贴着区域边缘时
 *    框会被切掉一半；iframe 内的 outline 不受影响。
 * 3. **与操作详情同一套**：`highlightTarget()` 已经验证过这条路（需求就是
 *    "参考操作详情的逻辑，直接复用"），这里只是把"标 1 个"扩成"标 N 个"。
 *
 * 代价：页面自己的 `outline:none !important` 可能顶掉 —— 用 `!important` 加在
 * 同优先级上已覆盖绝大多数；这是只读预览，可接受。
 */
export interface LocatorMark {
  id: string;
  selector: string;
  /** 已停用：框要弱化，但**不隐藏**（列表里还看得见它）。 */
  disabled?: boolean;
  /**
   * 这一条在列表里的编号（1 起）。**必须由调用方给**：
   * 编号得和右侧列表一致，而列表的顺序属于调用方，描框层不该自己猜。
   * 不传就不画编号（只有框）。
   */
  num?: number;
  /**
   * 草稿：采集出来、**还没保存**的定位。
   *
   * ★ 要单独打一个属性（`data-tv-loc-draft`），不能靠"编号是 S 开头"来区分：
   *   编号写在**独立的徽章节点**上，描框元素自己身上没有编号属性 ——
   *   实测靠元素属性判断草稿，读到的永远是空串，一条都排不掉。
   * ★ 顺带给出**视觉区分**（草稿用虚线青色框）：草稿和已保存混在一屏，
   *   只靠编号前缀分，框本身长得一模一样，人扫一眼分不出哪些是还没落库的。
   */
  draft?: boolean;
}

export interface LocatorMiss {
  id: string;
  selector: string;
  /**
   * 没标的**原因**。两者必须分开说：
   * - `none`：这一屏里找不到这个元素（改版了 / 换了快照）
   * - `ambiguous`：选择器命中多个，指哪一个是猜的
   */
  reason: "none" | "ambiguous";
}

export interface LocatorMarkResult {
  marked: number;
  missing: LocatorMiss[];
}

const LOC_STYLE_ID = "tv-locator-mark";

/**
 * 定位描框的样式。
 *
 * ★ 停用项用**虚线 + 半透明描边**，绝不给元素加 `opacity` —— 那会把页面本身
 *   画淡，等于篡改预览内容（用户会以为那一块在归档里本来就是淡的）。
 *   只有"框"变淡，元素像素不动。
 *
 * ★ 编号是**子元素徽章**，不是 `::before` 伪元素：
 *   · `outline` 只能画线、画不了文字，编号必须另外落一个元素；
 *   · 伪元素要求元素本身能承载子内容（`<img>` / `<input>` 这类空元素不行），
 *     而定位里恰好有大量 `img` / `input` —— 伪元素方案会在那一半上静默失效。
 *   徽章用 `position:absolute` 需要一个 `position` 非 static 的包含块。
 *   **不改元素自己的 position**（那会改变页面布局）：改为在它外面套一层
 *   零尺寸的锚点 div，绝对定位的徽章挂在这个锚点上。锚点 `display:contents`
 *   不行（没有盒子就没有包含块），所以用 `position:absolute; width:0; height:0`
 *   并**不插入到元素的父链中间**，只是把一个定位上下文放在元素左上角。
 */
const LOC_CSS =
  '[data-tv-loc="1"]{' +
  "outline:1px solid #6366f1 !important;" +
  "outline-offset:-1px !important;" +
  "}" +
  '[data-tv-loc-active="1"]{' +
  "outline:2px solid #f97316 !important;" +
  "outline-offset:-1px !important;" +
  "box-shadow:0 0 0 1px rgba(255,255,255,.9) !important;" +
  "}" +
  '[data-tv-loc-off="1"]{' +
  "outline-style:dashed !important;" +
  "outline-color:rgba(99,102,241,.45) !important;" +
  "}" +
  // 草稿框：虚线 + 青色。已保存的是实线靛蓝 —— 混在一屏时必须一眼分得出
  // 哪些还没落库，否则用户会以为采集完就等于存好了。
  '[data-tv-loc-draft="1"]{' +
  "outline:1px dashed #06b6d4 !important;" +
  "outline-offset:-1px !important;" +
  "}" +
  '[data-tv-loc-draft="1"][data-tv-loc-active="1"]{' +
  "outline:2px dashed #f97316 !important;" +
  "}" +
  // 编号徽章本体。左右/上下由 JS 按**视口坐标**写进 inline style。
  //
  // ★ 为什么用 `fixed` + 视口坐标，而不是 `absolute` + 文档坐标（第一版就是那样，
  //   实测是错的）：归档页里的侧栏是 `position: fixed` 的，页面滚 64px 后元素
  //   的 `rect.top` 仍是 8 —— 元素没动，而 `absolute` 徽章跟着文档往上走了 64px，
  //   编号直接漂到别的元素头上。`fixed` 徽章 + 每次按元素当前 rect 重算，
  //   fixed / sticky / 普通滚动内容三种情况用的是同一套算法，不需要分别判断。
  '[data-tv-locnum]{' +
  "position:fixed;" +
  "min-width:14px;height:14px;padding:0 3px;box-sizing:border-box;" +
  "display:flex;align-items:center;justify-content:center;" +
  "font:600 10px/1 ui-monospace,SFMono-Regular,Menlo,monospace;" +
  "color:#fff;background:#6366f1;" +
  "border-radius:2px;" +
  "box-shadow:0 1px 2px rgba(0,0,0,.35);" +
  "pointer-events:none;" +
  "z-index:2147483647;" +
  "}" +
  '[data-tv-locnum="active"]{' +
  "background:#f97316;" +
  "height:16px;min-width:16px;font-size:11px;" +
  "}" +
  '[data-tv-locnum="off"]{' +
  "background:rgba(99,102,241,.45);" +
  "}" +
  /*
    ★ 探针框：三种可见状态各一种颜色，**不是**装饰。

      绿 = 这条候选在这里唯一命中「就是它」；红 = 唯一命中但**是别的元素**；
      橙 = 命中多个、指不准。三者在界面上必须一眼分得开 —— 它们的处置完全
      不同（绿可用，红是错的，橙要人自己判断）。

      用 `outline` 而不是 `box-shadow`：与描框同一套机制、同样的跨文档行为，
      且能盖在靛蓝描框上（`outline` 后面画的在上层）。
  */
  '[data-tv-loc-probe="ok"]{' +
  "outline:2px solid #22c55e !important;" +
  "outline-offset:-2px !important;" +
  "}" +
  '[data-tv-loc-probe="wrong"]{' +
  "outline:2px solid #ef4444 !important;" +
  "outline-offset:-2px !important;" +
  "}" +
  '[data-tv-loc-probe="ambiguous"]{' +
  "outline:2px dashed #f59e0b !important;" +
  "outline-offset:-2px !important;" +
  "}" +
  // 探针徽章：和编号徽章同一套视口定位（`placeNumBadge`），靠右上角放
  '[data-tv-loc-probebadge]{' +
  "position:fixed;" +
  "min-width:14px;height:14px;padding:0 3px;box-sizing:border-box;" +
  "display:flex;align-items:center;justify-content:center;" +
  "font:600 10px/1 ui-monospace,SFMono-Regular,Menlo,monospace;" +
  "color:#fff;background:#22c55e;" +
  "border-radius:2px;" +
  "box-shadow:0 1px 2px rgba(0,0,0,.35);" +
  "pointer-events:none;" +
  "z-index:2147483647;" +
  "}" +
  '[data-tv-loc-probebadge="wrong"]{background:#ef4444;}' +
  '[data-tv-loc-probebadge="ambiguous"]{background:#f59e0b;}' +
  /*
    ★ 模板家族框：虚线紫。**故意不同于**编号框（实线靛蓝）与探针框
      （绿/红/橙）—— 它表达的是第三种事实：「这一族同模板元素都在这里」，
      不是「第几条」，也不是「这条候选指得对不对」。三种框同屏时长得一样，
      人会把家族框误读成"有 12 条定位坏了"。
  */
  '[data-tv-loc-family="1"]{' +
  "outline:1px dashed #a855f7 !important;" +
  "outline-offset:-2px !important;" +
  "}" +
  /*
    ★★ 既是 family 又是 active（模板命中的一族，用户要求整族显示为"选中"）。

      这条必须**放在 family 规则之后**：两者都是单属性选择器 + `!important`，
      优先级相同，CSS 取**后定义**的那条。写在前面就会被紫色虚线覆盖，
      表现为"整族还是虚线框，看起来没选中"。

      视觉上：橙色实线（选中）+ 紫色虚线的语义由 `×N` 徽章承担 ——
      一族本来就该看起来是"这几个都被选中了"。
  */
  '[data-tv-loc-family="1"][data-tv-loc-active="1"]{' +
  "outline:2px solid #f97316 !important;" +
  "outline-offset:-2px !important;" +
  "box-shadow:0 0 0 1px rgba(255,255,255,.9) !important;" +
  "}" +
  '[data-tv-loc-familybadge]{' +
  "position:fixed;" +
  "min-width:16px;height:16px;padding:0 4px;box-sizing:border-box;" +
  "display:flex;align-items:center;justify-content:center;" +
  "font:600 10px/1 ui-monospace,SFMono-Regular,Menlo,monospace;" +
  "color:#fff;background:#a855f7;" +
  "border-radius:8px;" +
  "box-shadow:0 1px 2px rgba(0,0,0,.35);" +
  "pointer-events:none;" +
  "z-index:2147483647;" +
  "}";

/**
 * 清掉上一次的所有标记（标记可能散落在多个文档里）。
 *
 * ★ 探针属性也在这里清。它和 `data-tv-loc` 是两套独立的框，但**生命周期一致**：
 *   换一条定位、关掉描框、退出切块视图，探针框跟着一起消失。
 *   不一起清的话，红/绿框会留在上一个元素的头上，而列表已经指向新的一条了 ——
 *   那正是"一个会说谎的框"。
 */
function clearMarks(doc: Document): void {
  for (const attr of [
    "data-tv-loc",
    "data-tv-loc-active",
    "data-tv-loc-off",
    "data-tv-loc-draft",
    "data-tv-loc-probe",
    "data-tv-loc-family",
  ]) {
    for (const el of Array.from(doc.querySelectorAll(`[${attr}]`))) {
      el.removeAttribute(attr);
    }
  }
  // 编号 / 探针 / 家族徽章是独立节点，直接删掉（注入的，不是页面自己的内容）
  for (const el of Array.from(
    doc.querySelectorAll("[data-tv-locnum], [data-tv-loc-probebadge], [data-tv-loc-familybadge]"),
  )) {
    el.remove();
  }
  // 递归进子帧：跨帧标记清了上一帧才干净
  for (const frame of Array.from(doc.querySelectorAll("iframe"))) {
    const inner = safeDocument(frame);
    if (inner) clearMarks(inner);
  }
}

/**
 * 撤掉所有定位描框（供组件**卸载时**调用）。
 *
 * ★ 为什么必须有这个导出：描框是**写进 iframe 文档**的属性和节点，不是 React
 *   渲染出来的 DOM。React 卸载 `LocatorOutline` 只是把这个"纯副作用组件"从树上
 *   摘掉 —— iframe 里那些 `data-tv-loc` 和编号徽章**一个都不会少**。
 *   实测后果：从切块视图点「整页」回去，定位的描框和编号仍然盖在页面上，
 *   和区域外框叠在一起，看起来像"区域框坏了"。
 *   `markLocators` 内部会先 `clearMarks`，但那只在"再次描框"时发生；
 *   退出切块视图不会触发任何一次描框。
 */
export function clearLocatorMarks(doc: Document | null): void {
  if (!doc) return;
  clearMarks(doc);
  // 样式表留着无害（下次描框还能用），但监听器会绑住已卸载的组件，这里不动它：
  // `repositioned` 是 WeakSet，文档自己回收时一起走；而徽章没了，
  // 重定位的循环遍历到空集合，等于什么都不做。
}

/**
 * 给一个元素挂编号徽章。
 *
 * ★ 用**视口坐标 + `position:fixed`，并按元素当前 rect 定位**（不挂在元素内部）：
 *   · 挂进元素内部会改变它的布局（多一个子节点，flex/grid 全乱），而预览必须
 *     逐像素等于归档页面；
 *   · 用 `absolute` + 文档坐标在 fixed/sticky 元素上会出错：实测归档页侧栏是
 *     `position:fixed`，页面滚 64px 后元素 rect.top 仍是 8，徽章却跟着文档漂了
 *     64px，编号落到别的元素头上。
 *   三种情况（普通滚动内容 / fixed / sticky）在"每次按当前 rect 重算"这一套下
 *   表现一致，不需要分类讨论。
 *
 * ★ 徽章放在元素左上角的**外侧**（往上顶一个徽章高度）；元素贴着视口顶边时
 *   上方没有空间，改为压在框内侧 —— 否则编号会被裁在可视区外，等于没有。
 */
function placeNumBadge(el: Element, badge: HTMLElement): void {
  const r = el.getBoundingClientRect();
  const h = badge.offsetHeight || 14;
  // 顶到画布外就压回框内，宁可盖住一像素也不让编号消失
  const top = r.top >= h + 2 ? r.top - h - 1 : r.top + 1;
  badge.style.left = `${r.left}px`;
  badge.style.top = `${top}px`;
}

function addNumBadge(el: Element, num: number, state: string): HTMLElement {
  const owner = el.ownerDocument;
  const badge = owner.createElement("span");
  badge.setAttribute("data-tv-locnum", state);
  /*
    ★ 负数编号 = **未保存**的采集结果，渲染成 `S1`/`S2`。
      不用数字区分的话，采一批新元素后画面上会出现两个「3」
      （一个属于已保存列表，一个属于草稿），而框上的编号
      唯一的意义就是"和列表里的第几行对上" —— 撞车就没法对上了。
    ★ 放大 1 后取正：`S1` 比 `S0` 自然，人从 1 数起。
  */
  badge.textContent = num < 0 ? `S${-num}` : String(num);
  (owner.body ?? owner.documentElement).appendChild(badge);
  placeNumBadge(el, badge);
  // 记下来：滚动/缩放时要重算，否则 fixed 徽章会脱离元素
  tracked.set(badge, el);
  numBadgeOf.set(el, badge);
  return badge;
}

/**
 * 徽章 → 它标注的元素。滚动时按这份表重算位置。
 *
 * ★ 用 WeakMap 而不是每帧重新 `querySelectorAll` 配对：配对要按"第几个
 *   `data-tv-loc`"和"第几个徽章"对号，一旦某个元素被页面自己的脚本改了就
 *   会错位 —— 而错位的编号比没有编号更糟（它会指错元素）。
 */
const tracked = new WeakMap<HTMLElement, Element>();

/**
 * 元素 → 它的编号徽章。
 *
 * ★ 探针徽章要摆在**编号让开的位置**上，所以得知道同一元素有没有编号、
 *   编号占到哪儿。没有这份反查就只能凭空猜偏移量。
 */
const numBadgeOf = new WeakMap<Element, HTMLElement>();

/**
 * 探针徽章的位置：右上角，和编号徽章（左上角）**分开**。
 *
 * 两个徽章压在同一个角上会互相遮住 —— 而它们表达的是两件不同的事
 * （"这是第几条" vs "这条候选指得对不对"）。挪到右上角，一眼能同时看到。
 *
 * ★ 但"右上角"只在元素够宽时成立：左导航那种 16px 宽的图标，
 *   右上角和左上角是同一个位置。实测选中第 1 条时编号在 `(28,9) 16×16`、
 *   探针在 `(30,9) 14×14`，探针把数字整个盖住了 —— 用户报的"序号没了"
 *   就是这里。所以：**探针必须让开编号**，让不开就往下压一行。
 */
function placeProbeBadge(el: Element, badge: HTMLElement): void {
  const r = el.getBoundingClientRect();
  const w = badge.offsetWidth || 14;
  let left = r.right - w;
  let top = r.top + 1;
  const num = numBadgeOf.get(el);
  if (num && num.isConnected) {
    const nr = num.getBoundingClientRect();
    const clearOfNum = nr.right + 2;
    if (clearOfNum > left) {
      left = clearOfNum;
      // 元素太窄、右边又让不开时，宁可放到编号下面一行，也不许叠在一起
      if (left + w > r.right + w * 2) top = nr.bottom + 2;
    }
  }
  badge.style.left = `${left}px`;
  badge.style.top = `${top}px`;
}

/** 探针结果：候选在这份文档里到底指到了哪儿。 */
export type ProbeState = "ok" | "wrong" | "ambiguous" | "none";

export interface ProbeResult {
  /** 被验的那条候选（标准 CSS）。 */
  locator: string;
  state: ProbeState;
  /** 命中了几个元素。`0` 与 `>1` 的处理完全不同，界面要说出来。 */
  count: number;
}

/** 探针徽章上的符号：四种状态一眼分得开。 */
const PROBE_GLYPH: Record<ProbeState, string> = {
  ok: "✓",
  wrong: "✗",
  ambiguous: "≠",
  none: "–",
};

/**
 * 验一遍：这几条候选**是不是都指着同一个元素**。
 *
 * ★ 为什么需要它 —— 这是一个会失败的指标，而生成侧那句"已经验过"不会失败。
 *   `locatorCandidates` 在**采集那一刻**验过 `length === 1 && list[0] === el`，
 *   随后就被丢掉了。归档页允许脚本运行（`sandbox="allow-same-origin allow-scripts"`），
 *   DOM 可能在采集之后变过；人点这条候选时，它可能已经不指那个元素了。
 *   把采集时的结论一直显示着，等于给一个恒为真的勾 —— 那比不显示更糟。
 *
 * ★ 求值用**标准 CSS**（`querySelectorAll`）而不是身份 selector 那条 XPath/CSS
 *   双路径：候选本来就是标准 CSS（`lib/locator.ts` 的产物，要能拿去 Selenium /
 *   Cypress 用），用同一把尺子验才有意义。
 *
 * ★ 目标的解析走 `queryUniqueInDocumentTree`（身份 selector）：它在这一屏量出来，
 *   所以能可靠地找到"人当时点的是哪个元素"，再用它当基准去比候选。
 *   基准找不到时**全部报 `none`**，不猜。
 *
 * 开销实测（6.8 MB 归档、3 条候选）：0.30 ms。它不是性能问题。
 */
export function probeCandidates(
  doc: Document | null,
  identitySelector: string | null | undefined,
  candidates: string[],
): ProbeResult[] {
  if (!candidates.length) return [];
  const miss = (): ProbeResult[] =>
    candidates.map((locator) => ({ locator, state: "none" as const, count: 0 }));

  if (!doc) return miss();
  const parsed = parsePlaywrightSelector(identitySelector);
  if (!parsed) return miss();

  const target = queryUniqueInDocumentTree(doc, parsed);
  // 身份 selector 自己都不唯一/找不到 → 没有基准可比，全部报 none
  if (target === "none" || target === "ambiguous") return miss();

  const targetEl = target as Element;
  const owner = targetEl.ownerDocument;

  const out: ProbeResult[] = [];
  for (const locator of candidates) {
    let found: Element[] = [];
    try {
      found = Array.from(owner.querySelectorAll(locator));
    } catch {
      // 非法 CSS：既不是"找到了"也不是"没有"，但对外只能如实说"指不准"
      out.push({ locator, state: "none", count: 0 });
      continue;
    }
    if (found.length === 0) {
      out.push({ locator, state: "none", count: 0 });
    } else if (found.length > 1) {
      out.push({ locator, state: "ambiguous", count: found.length });
    } else {
      // ★ 只有一个命中时**必须比它是不是同一个元素**。只数个数会把
      //   "唯一命中了别人"报成 ok —— 那正是最危险的一种错。
      out.push({ locator, state: found[0] === targetEl ? "ok" : "wrong", count: 1 });
    }
  }
  return out;
}

/**
 * 探针状态的好坏排序：`ok` 最好，`none` 最差。
 *
 * ★ 同一个元素可能被多条候选同时命中，它们会往**同一个元素**上写属性、
 *   画徽章。逐条画的结果是两个 `✓` 叠在同一个角上（实测），看起来像
 *   "这里有两个结论"。所以只画**最好的那一条**的结论 ——
 *   这正是"有几条能用"的正确表达：至少有一条能用。
 *   具体每条的状态在详情列里逐条列着，画布上不需要重复。
 */
const PROBE_RANK: Record<ProbeState, number> = {
  ok: 3,
  ambiguous: 2,
  wrong: 1,
  none: 0,
};

/**
 * 把探针结果画到画布上。
 *
 * ★ `none` **不画框**：找不到元素时没有任何东西可以指，画一个空框或
 *   随便找个接近的元素框上，都是在编。只报不画。
 * ★ 与 `markLocators` 分开调用，且必须**在它之后**：`markLocators` 内部会
 *   `clearMarks`，先画探针会被它一起擦掉。
 */
export function markProbes(
  doc: Document | null,
  identitySelector: string | null | undefined,
  results: ProbeResult[],
): Element | null {
  if (!doc || !results.length) return null;
  const parsed = parsePlaywrightSelector(identitySelector);
  if (!parsed) return null;
  const hit = queryUniqueInDocumentTree(doc, parsed);
  if (hit === "none" || hit === "ambiguous") return null;
  const targetEl = hit as Element;
  const owner = targetEl.ownerDocument;

  // 取最好的一条：至少有一条能用就是"能用"，这个语义由画布上的一个徽章表达
  const best = results.reduce<ProbeResult | null>(
    (acc, r) => (acc === null || PROBE_RANK[r.state] > PROBE_RANK[acc.state] ? r : acc),
    null,
  );
  if (!best || best.state === "none") return null;

  ensureStyle(owner);
  targetEl.setAttribute("data-tv-loc-probe", best.state);
  const badge = owner.createElement("span");
  badge.setAttribute("data-tv-loc-probebadge", best.state);
  badge.textContent = best.state === "ambiguous" ? `≠${best.count}` : PROBE_GLYPH[best.state];
  (owner.body ?? owner.documentElement).appendChild(badge);
  placeProbeBadge(targetEl, badge);
  tracked.set(badge, targetEl);
  ensureReposition(owner);
  return targetEl;
}

/**
 * 把一个模板命中的**一族**元素圈出来，并让整族都显示成**选中**态。
 *
 * ★ 必须在 `markLocators` **之后**调用：那个函数第一步就是 `clearMarks`，
 *   先画会被整个擦掉（探针框踩过同一个坑）。
 * ★ `capped` 时徽章写 `×N（只画 M）`，不假装把 N 个都画了。
 *
 * ★★ 为什么整族都要加 `data-tv-loc-active`（用户要求）：
 *
 *   上一版只给**样本那一行**画橙色选中框（由 `markLocators(activeId)` 负责），
 *   而这一族里其余 N-1 个元素只有紫色虚线框（`data-tv-loc-family`）。
 *   用户的原话是「如果正则匹配成功了，点击验证后，左侧的切块区域匹配成功的
 *   所有的元素都显示对应的选中显示，就是之前的如果定位匹配多元素的逻辑」——
 *   也就是：既然这条定位命中的是**这几个**元素，那它们每一个都该看起来像
 *   "被选中"，而不是"旁边还有几个同类"。
 *
 *   所以这里给每个命中元素都打上 `data-tv-loc-active`。与 `data-tv-loc-family`
 *   **不冲突**：橙色选中框画在外层，紫色虚线仍标示"它们属于同一族"，
 *   两个属性同时存在于一个元素上是允许的（CSS 里 active 的规则在后，覆盖边框颜色）。
 */
export function markTemplateSet(
  doc: Document | null,
  elements: Element[],
  opts: { total: number; capped: boolean } = { total: 0, capped: false },
): number {
  if (!doc || elements.length === 0) return 0;
  let marked = 0;
  /*
    ★ 只画**还没被画过**的元素，且一个都没新增时**不挂徽章**。
      这条是"两族重叠"的唯一正确解法（实测踩到：徽章出现 2 个）。

      情形：某条草稿行带了模板建议，它和那条已保存的模板定位覆盖的是
      **同一族** `div.file-name`。两处各自调一次 `markTemplateSet`，
      元素属性重复设置是幂等的（看不出问题），但**徽章挂了两个 `×10`** ——
      同一族看起来像两族，正是"会说谎的指标"。

      按"是否新增"判定，而不是按 key/表达式去重：不同表达式完全可能
      覆盖同一批元素（`//div[@class="file-name"]` 与
      `//div[contains(@class,"file-name")]`），按内容判重会漏。
  */
  const firstNew = elements.find((e) => e.isConnected && !e.hasAttribute("data-tv-loc-family"));
  for (const el of elements) {
    if (!el.isConnected) continue;
    if (el.hasAttribute("data-tv-loc-family")) continue;
    const owner = el.ownerDocument;
    ensureStyle(owner);
    /*
      ★ `pickMarkTarget`：和 `markLocators` 用**同一个**取框函数。
        不这么做的话，样本行被框在内部子节点上、其余成员被框在外层容器上，
        一族里会出现两种大小、两种位置的框 —— 看起来像"框错了元素"。
    */
    const apply = pickMarkTarget(el) ?? el;
    apply.setAttribute("data-tv-loc-family", "1");
    // 整族都显示为选中（用户要求）。样本行本来就会被 markLocators 标上，
    // 重复设置同一个属性是幂等的，不需要特判。
    apply.setAttribute("data-tv-loc-active", "1");
    marked += 1;
  }
  if (marked === 0) return 0;

  // 家族徽章只挂一个，放在**这一轮新画进去的**第一个实例右上角
  // （与编号/探针徽章同一个定位体系）
  const first = firstNew ?? null;
  if (first) {
    const owner = first.ownerDocument;
    const badge = owner.createElement("span");
    badge.setAttribute("data-tv-loc-familybadge", "1");
    const n = opts.total || marked;
    badge.textContent = opts.capped ? `×${n}（只画 ${marked}）` : `×${n}`;
    (owner.body ?? owner.documentElement).appendChild(badge);
    placeProbeBadge(first, badge);
    tracked.set(badge, first);
    ensureReposition(owner);
  }
  return marked;
}

/** 每个文档只挂一份滚动/缩放监听（`markLocators` 会被反复调用，不能每次都加）。 */
const repositioned = new WeakSet<Document>();

function ensureReposition(doc: Document): void {
  if (repositioned.has(doc)) return;
  repositioned.add(doc);
  const win = doc.defaultView;
  if (!win) return;
  let raf = 0;
  const bump = () => {
    win.cancelAnimationFrame(raf);
    raf = win.requestAnimationFrame(() => {
      for (const badge of Array.from(
        doc.querySelectorAll<HTMLElement>(
          "[data-tv-locnum], [data-tv-loc-probebadge], [data-tv-loc-familybadge]",
        ),
      )) {
        const el = tracked.get(badge);
        // 元素被页面脚本移出文档了：徽章留着就是孤魂，直接删
        if (!el || !el.isConnected) {
          badge.remove();
          continue;
        }
        /*
          ★ 编号徽章摆左上，探针/家族徽章要让开编号摆右上，必须按属性分派。
            上一版一律调 placeNumBadge，滚动一次探针就跳回左上角压住编号。
        */
        if (badge.hasAttribute("data-tv-locnum")) placeNumBadge(el, badge);
        else placeProbeBadge(el, badge);
      }
    });
  };
  // capture 阶段：页面内部的滚动容器（不只 window）也要收到
  win.addEventListener("scroll", bump, { capture: true, passive: true });
  win.addEventListener("resize", bump, { passive: true });
}

function ensureStyle(doc: Document): void {
  if (doc.getElementById(LOC_STYLE_ID)) return;
  const style = doc.createElement("style");
  style.id = LOC_STYLE_ID;
  style.textContent = LOC_CSS;
  (doc.head ?? doc.documentElement).appendChild(style);
}

/**
 * 一次标完一批定位。返回值里**必须**带上 `missing` ——
 * 只有"标上了的数量"而说不出"哪些没标上"，等于让用户以为全都标上了。
 *
 * ★ 命中多个（`ambiguous`）时**不画**。同一 selector 命中 N 个元素时，
 *   挑第一个画出来的框指的可能不是那条定位指的那个元素 ——
 *   一个会说谎的框比没有框更糟。
 */
export function markLocators(
  doc: Document | null,
  marks: LocatorMark[],
  activeId?: string | null,
): LocatorMarkResult {
  if (!doc) return { marked: 0, missing: [] };

  clearMarks(doc);

  let marked = 0;
  const missing: LocatorMiss[] = [];

  for (const mark of marks) {
    const parsed = parsePlaywrightSelector(mark.selector);
    if (!parsed) {
      missing.push({ id: mark.id, selector: mark.selector, reason: "none" });
      continue;
    }

    // 唯一性：先在目标文档里数一遍。`runQuery` 是现有的求值入口，
    // 不另写一套 querySelectorAll 分支（否则与操作详情的判定会分叉）。
    const hit = queryUniqueInDocumentTree(doc, parsed);
    if (hit === "none") {
      missing.push({ id: mark.id, selector: mark.selector, reason: "none" });
      continue;
    }
    if (hit === "ambiguous") {
      missing.push({ id: mark.id, selector: mark.selector, reason: "ambiguous" });
      continue;
    }

    const el = hit as Element;
    const apply = pickMarkTarget(el) ?? el;
    const owner = apply.ownerDocument;
    ensureStyle(owner);
    apply.setAttribute("data-tv-loc", "1");
    const isActive = Boolean(activeId && mark.id === activeId);
    if (isActive) apply.setAttribute("data-tv-loc-active", "1");
    if (mark.disabled) apply.setAttribute("data-tv-loc-off", "1");
    if (mark.draft) apply.setAttribute("data-tv-loc-draft", "1");

    // 编号：和右侧列表同一个数字，靠它把"框"和"行"对上（连线已被去掉）
    if (mark.num !== undefined) {
      ensureReposition(owner);
      addNumBadge(apply, mark.num, isActive ? "active" : mark.disabled ? "off" : "on");
    }

    marked += 1;
  }

  return { marked, missing };
}

/**
 * 在文档树里求值并要求**唯一**。
 *
 * 与 `queryInDocumentTree` 的区别：那个"找到第一个就返回"（操作详情只需要
 * 一个目标）；这里必须"要么恰好一个、要么报出来"，否则无法诚实地说
 * "这个框指的就是这条定位"。
 */
function queryUniqueInDocumentTree(
  doc: Document,
  parsed: ParsedSelector,
): Element | "none" | "ambiguous" {
  return uniqueIn(doc, parsed, !parsed.inFrame);
}

function uniqueIn(
  doc: Document,
  parsed: ParsedSelector,
  includeSelf: boolean,
): Element | "none" | "ambiguous" {
  if (includeSelf) {
    const nodes = runQuery(doc, parsed);
    if (nodes.length === 1) return nodes[0]!;
    if (nodes.length > 1) {
      // `nth=N` 已经把范围收到一个：那是合法的精确指认，不算歧义
      if (parsed.nth !== null) return nodes[parsed.nth] ?? "none";
      return "ambiguous";
    }
  }
  // 本文档没有（或明确要求进子帧）：去子帧里找。
  // ★ 但"上一个帧里歧义"不能再往下吞掉 —— 那会让 `div` 这种选择器
  //   在一个有 40 个 div 的帧里先报歧义，然后被跳过。
  let ambiguous = false;
  for (const frame of Array.from(doc.querySelectorAll("iframe"))) {
    const inner = safeDocument(frame);
    if (!inner) continue;
    const hit = uniqueIn(inner, parsed, true);
    if (hit === "ambiguous") {
      ambiguous = true;
      continue;
    }
    if (hit !== "none") return hit;
  }
  return ambiguous ? "ambiguous" : "none";
}

// ---------------------------------------------------------------------------
// 跨屏验证：一条定位在**另一份**文档上还能不能匹配上
// ---------------------------------------------------------------------------

/**
 * 一条定位在目标文档上的结论。
 *
 * ★ 四态必须分开，**`miss` 与 `invalid` 尤其不能合并**：
 *   `miss` = 求值成功但一个都没命中（元素真的没了）；
 *   `invalid` = 我们根本求不了（语法不支持 / 文档读不到）。
 *   合并的话「我们没能力判」会被读成「元素消失了」，进而触发一次不该有的修复
 *   —— 这正是 `services_liveness` 里 `STATUS_UNSUPPORTED` 单独一档的同一条理由。
 */
export type VerifyState = "hit" | "multi" | "miss" | "invalid";

export interface VerifyResult {
  /** 被验的那条定位原文。 */
  locator: string;
  state: VerifyState;
  /** 命中个数。`invalid` 恒为 0。 */
  count: number;
  /** 仅在 `invalid` 时给出：为什么求不了。 */
  why?: string;
}

/**
 * 把一批定位拿到**另一份文档**上验证是否还能匹配。
 *
 * 用途：对比视图里，把左屏（改造前）的定位拿到右屏（改造后）上验一遍。
 *
 * ★ 为什么不复用 `probeCandidates`：那个函数的契约是「命中的元素**是否就是**
 *   当前屏的那个目标元素」，它需要一个同屏基准元素（`identitySelector` 找到的）。
 *   跨屏验证时目标元素在新屏里**根本不存在**，语义不成立 —— 硬套只会得到
 *   一片 `none`。这里要回答的是另一个问题：「这个写法在新屏上还能求到元素吗，
 *   求到几个」。两者共用求值层（`runQuery`），但判定层不同。
 *
 * ★ 必须自己递归子帧，不能直接用 `evaluateAll`：后者内部是 `runQuery`，
 *   而 `runQuery` **只看当前文档**（递归在 `findIn` / `uniqueIn` 里）。
 *   实测真实归档的定位里大量目标在 iframe 内，不递归会全部误报 `miss`。
 *   递归规则与 `findIn` 一致：`parsed.inFrame` 为真时**跳过本文档**，
 *   因为 Playwright 的 `enter-frame` 语义就是"把查找范围换到那个帧"。
 *
 * ★ `>> nth=N` 越界判 `miss` 而不是 `hit`/`multi`：越界说明元素个数变了，
 *   而"元素个数变了"正是这个功能要报出来的变化。
 *
 * ★ 不判断可见性：`isVisible` 是 Playwright 的另一个维度，混进来会让
 *   「DOM 里在、但当时不可见」被报成「没了」。这里只回答 DOM 层面有没有。
 */
export function verifyLocators(
  doc: Document | null,
  locators: string[],
): VerifyResult[] {
  if (!locators.length) return [];
  if (!doc) {
    // 文档读不到（iframe 还没 load / 跨源）——**不猜**，如实报求不了。
    // 若这里退化成 miss，界面会在加载期间闪一片红。
    return locators.map((locator) => ({
      locator,
      state: "invalid" as const,
      count: 0,
      why: "读不到归档文档（可能尚未加载完成，或跨源）",
    }));
  }

  return locators.map((locator) => verifyOne(doc, locator));
}

/** 验一条。所有异常都降级成 `invalid`，不抛给调用方。 */
function verifyOne(doc: Document, locator: string): VerifyResult {
  const parsed = parsePlaywrightSelector(locator);
  if (!parsed) {
    return {
      locator,
      state: "invalid",
      count: 0,
      why: "这条定位含 Playwright 专有语法，浏览器侧求不了值",
    };
  }

  let found: Element[] | null;
  try {
    found = countIn(doc, parsed, !parsed.inFrame);
  } catch (e) {
    return {
      locator,
      state: "invalid",
      count: 0,
      why: `求值失败：${(e as Error)?.message ?? String(e)}`,
    };
  }
  // `null` = 语法非法（`runQuery` 内部吞掉了异常，这里用预检区分）
  if (found === null) {
    return { locator, state: "invalid", count: 0, why: "选择器语法无效" };
  }

  if (parsed.nth !== null) {
    // 越界 = 元素个数变了 → miss（不是"命中了"）
    if (parsed.nth >= found.length) {
      return { locator, state: "miss", count: found.length };
    }
    return { locator, state: "hit", count: 1 };
  }
  if (found.length === 0) return { locator, state: "miss", count: 0 };
  if (found.length === 1) return { locator, state: "hit", count: 1 };
  return { locator, state: "multi", count: found.length };
}

/**
 * 在文档树里**数**命中，递归进子帧。
 *
 * 返回 `null` 表示语法非法（与「0 个」严格区分）。
 *
 * 与 `uniqueIn` 的差别只有一处：那个找到第一个就返回，这里要**全部**数出来
 * （`multi` 要说清命中了几个）。递归顺序与它一致：先本文档（`inFrame` 时跳过），
 * 再逐个子帧，直到总数为 0 时继续往下找；一旦有命中就**不再进入其他子帧**
 * —— 真实的 `enter-frame` 链只会命中一个帧，跨帧求和会把"同一份结构出现在
 * 两个 iframe 里"算成多个，那是虚报。
 */
function countIn(
  doc: Document,
  parsed: ParsedSelector,
  includeSelf: boolean,
): Element[] | null {
  // 语法预检：`runQuery` 对非法写法是静默返回 []（描框层要的语义），
  // 而这里必须把「求不了」和「没有」分开 —— 用同一把尺子先做一次预检。
  try {
    if (parsed.kind === "xpath") {
      doc.evaluate(parsed.query, doc, null, XPathResult.ANY_TYPE, null);
    } else {
      doc.querySelector(parsed.query);
    }
  } catch {
    return null;
  }

  if (includeSelf) {
    const own = runQuery(doc, parsed);
    if (own.length) return own;
  }
  for (const frame of Array.from(doc.querySelectorAll("iframe"))) {
    const inner = safeDocument(frame);
    if (!inner) continue;
    const hit = countIn(inner, parsed, true);
    if (hit === null) continue;
    if (hit.length) return hit;
  }
  return [];
}
