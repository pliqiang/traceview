/**
 * 把鼠标事件**注入 iframe 内部**，而不是在画布上盖一层透明遮挡层。
 *
 * ★ 为什么必须换：重建版原来用 `absolute inset-0` 的一层 div 吃掉鼠标事件，
 *   好在这层上做点击/拖框。代价是**页面自己再也收不到事件** —— 实测标注态下
 *   页面内部可滚动区域滚不动（非标注态 `scrollTop` 0→300，标注态 0→0），
 *   内部的 hover 效果、光标样式、滚动条拖动全部失效。用户的原话是
 *   "只能点击内部的元素"，就是这个遮挡层造成的。
 *
 * V2 的做法是往 iframe 文档里注入监听器（`lib/annotate/script.ts` 的
 * `injectPickScriptIntoDocument`），页面本身完全不被遮挡。这里照此实现，
 * 但因为重建版的判定逻辑（`targetOfElement` / `groupInRect` / `boxOf`）
 * 都在父窗口，所以注入脚本**只负责报告坐标**，判定仍然只有一份实现。
 *
 * 坐标系：注入脚本报告的是**它自己文档里**的坐标 + 一条 `framePath`
 * （从顶层文档逐层下钻的 iframe 下标）。父窗口据此定位到元素，再用
 * `boxOf()` 得到页面坐标 —— 与区域框、描框用的是同一套坐标。
 */
export interface PickMessage {
  /** 事件种类。`hover` 只用于画预览框，`down/move/up` 是一次拖框手势。 */
  kind: "hover" | "down" | "move" | "up";
  /** 从顶层归档文档逐层下钻的 iframe 下标。空数组 = 顶层文档。 */
  framePath: number[];
  /** 在该文档坐标系里的位置。 */
  x: number;
  y: number;
  shift: boolean;
  /** 自增序号：父窗口用它去重（同一帧里 move 会来很多次）。 */
  seq: number;
}

const PICK_ATTR = "data-tv-picking";
const STYLE_ID = "tv-pick-css";

/**
 * 标注态往 iframe 文档里挂监听。返回清理函数。
 *
 * ★ 不 `preventDefault` 在 mousedown 上：那会让页面自己的滚动条拖不动。
 *   改成给 `documentElement` 加 `user-select: none` —— 拖框时不会选中文字，
 *   但滚动条、滚轮、页面自己的 handler 全部照旧。
 * ★ `click` 上才 `preventDefault + stopPropagation`：归档页允许脚本运行，
 *   不拦住的话点一下可能把页面导航走（`<a href>`），预览就没了。
 */
export function injectPick(
  doc: Document,
  onMessage: (m: PickMessage) => void,
  framePath: number[] = [],
  seqRef: { v: number } = { v: 0 },
  /**
   * 是否**接管**点击（拦掉页面自己的跳转/提交）。
   *
   * 标注态要接管：那是在给页面画框，点一下把归档页导航走就全丢了。
   * 切块展示态也要接管**导航**，但要让页面自己的交互跑：
   * 实测不拦的话，点一个 `<a href>` 会把整个归档页导航走 —— 描框、采集结果
   * 全没了（`page.frames[1]` 直接换成另一个文档）。所以这里拆成两件事：
   * 见下方 `blockNavigation`。
   */
  takeOverClicks = true,
): () => void {
  const post = (kind: PickMessage["kind"], e: MouseEvent) => {
    onMessage({
      kind,
      framePath,
      x: e.clientX,
      y: e.clientY,
      shift: e.shiftKey,
      // ★ 序号必须**跨帧共享**：早先每个文档各有一个从 0 开始的局部计数器，
      //   父窗口的去重判断 `m.seq === lastSeq` 于是把第二帧之后的**所有**消息
      //   都当重复丢掉 —— 实测表现是只有第一条 `down` 到达，move/up 全被吞，
      //   拖框永远成不了组。
      seq: seqRef.v++,
    });
  };

  const onMove = (e: MouseEvent) => {
    // ★ 用 `e.buttons` 判断"是否按着左键"，**不用** downAt 变量。
    //   实测踩过：按下后所有 move 都当成 hover 上报（父窗口收到
    //   `hover 13 + down 1`、没有一条 move），拖框永远成不了组。
    //   原因是 downAt 只在**本帧**的 mousedown 里置位，而按下点是落在
    //   父窗口叠加层上的（或落进了另一个帧），本帧根本没收到 down。
    //   `buttons` 是浏览器给的当前按键位图，跨帧、跨监听器都一致。
    (e.buttons & 1) === 1
      ? onMessage({
          kind: "move",
          framePath,
          x: e.clientX,
          y: e.clientY,
          shift: e.shiftKey,
          seq: seqRef.v++,
        })
      : post("hover", e);
  };

  const onDown = (e: MouseEvent) => {
    // 只认左键：右键菜单、中键滚动不该被当成拖框起点
    if (e.button !== 0) return;
    post("down", e);
  };
  // up 不依赖本帧是否收到过 down：父窗口可能先收到 down，也可能只收到 up
  const onUp = (e: MouseEvent) => post("up", e);

  const onClick = (e: MouseEvent) => {
    // ★ 拦导航必须**无条件**做，和"是否接管交互"是两件事。
    //   实测：展示态放行 click 后，点一个 `<a href>` 把归档页整个导航走
    //   （`page.frames[1]` 换成另一个文档，之前那条 selector 在文档里再也
    //   找不到，描框全空 —— 看起来像"描框坏了"，实际是预览被导航掉了）。
    //   归档是**只读副本**，任何跳转都只会离开这一屏，没有一次是用户想要的。
    const href = (e.target as HTMLElement | null)?.closest?.("a[href]") as
      | HTMLAnchorElement
      | null;
    const isNav = Boolean(href && !href.getAttribute("href")?.startsWith("#"));
    if (isNav || takeOverClicks) {
      e.preventDefault();
      e.stopPropagation();
    }
  };

  doc.addEventListener("mousemove", onMove, true);
  doc.addEventListener("mousedown", onDown, true);
  doc.addEventListener("mouseup", onUp, true);
  doc.addEventListener("click", onClick, true);

  // 拖框期间别选文字；拖完恢复，别把页面的默认行为永久改掉
  const root = doc.documentElement;
  const prevSelect = root.style.userSelect;
  root.style.userSelect = "none";
  root.setAttribute(PICK_ATTR, "1");
  if (!doc.getElementById(STYLE_ID)) {
    const style = doc.createElement("style");
    style.id = STYLE_ID;
    // 光标提示放在这里，不用父窗口去改 iframe 的 cursor。
    // ★ 展示态不改成 crosshair：那里不是"框选"，只是点一下认元素。
    style.textContent = takeOverClicks
      ? '[data-tv-picking="1"] *{cursor:crosshair !important}' +
        '[data-tv-picking="1"] a,' +
        '[data-tv-picking="1"] button{cursor:crosshair !important}'
      : "";
    (doc.head ?? root).appendChild(style);
  }

  // 递归注入同源子帧：内容在 iframe 里的页面同样要能点中
  const inner: (() => void)[] = [];
  for (let i = 0; i < doc.querySelectorAll("iframe").length; i += 1) {
    const frame = doc.querySelectorAll("iframe")[i] as HTMLIFrameElement;
    let sub: Document | null = null;
    try {
      sub = frame.contentDocument;
    } catch {
      sub = null; // 跨源：注入不了，跳过
    }
    if (sub) {
      inner.push(injectPick(sub, onMessage, [...framePath, i], seqRef, takeOverClicks));
    }
  }

  return () => {
    doc.removeEventListener("mousemove", onMove, true);
    doc.removeEventListener("mousedown", onDown, true);
    doc.removeEventListener("mouseup", onUp, true);
    doc.removeEventListener("click", onClick, true);
    root.style.userSelect = prevSelect;
    root.removeAttribute(PICK_ATTR);
    doc.getElementById(STYLE_ID)?.remove();
    inner.forEach((f) => f());
  };
}

/**
 * 按 `framePath` 逐层下钻，拿到消息所属的文档。
 *
 * 父窗口拿不到"iframe 里那个元素"的引用（跨 realm），但**同一个 Document**
 * 是可以跨 realm 用的 —— `boxOf` / `elementFromPoint` 都只调 DOM 方法，
 * 不依赖父窗口的构造函数，所以在父窗口里直接操作子文档的元素是安全的。
 */
export function documentAtPath(root: Document | null, framePath: number[]): Document | null {
  let doc = root;
  for (const idx of framePath) {
    if (!doc) return null;
    const frame = Array.from(doc.querySelectorAll("iframe"))[idx] as HTMLIFrameElement | undefined;
    if (!frame) return null;
    try {
      doc = frame.contentDocument;
    } catch {
      return null;
    }
  }
  return doc;
}

/**
 * 该文档坐标系里的点 → 顶层归档文档坐标。
 *
 * 嵌套帧的 `getBoundingClientRect()` 是相对**它自己所在文档**的，逐层加回去；
 * 这些值都在归档文档的 px 空间里，和区域框/描框同一套，不需要乘展示缩放。
 */
export function frameOffset(root: Document | null, framePath: number[]): { x: number; y: number } {
  let doc = root;
  let x = 0;
  let y = 0;
  for (const idx of framePath) {
    if (!doc) break;
    const frame = Array.from(doc.querySelectorAll("iframe"))[idx] as HTMLIFrameElement | undefined;
    if (!frame) break;
    const r = frame.getBoundingClientRect();
    x += r.left;
    y += r.top;
    try {
      doc = frame.contentDocument;
    } catch {
      break;
    }
  }
  return { x, y };
}
