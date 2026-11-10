import type { ReactNode } from "react";

import type { RegionBox } from "@/lib/api/types";
import type { Viewport } from "@/lib/regions";

/**
 * 归档页画布：一个 iframe + 一个"裁剪窗口"。
 *
 * ★ 单块展示**不抽子树、不重新渲染**。CSS / 字体 / 布局 / 脚本都依赖整页，
 *   把区域的 DOM 抽出来重新挂一遍必然走形（丢了祖先的 flex/grid 上下文、
 *   丢了样式作用域）。这里只是把**同一个 iframe** 外面套一个裁剪框，
 *   平移一下画布位置 —— 看到的像素就是整页里那块的像素。
 *
 * ★ 两种模式的 **DOM 结构完全相同**，只有 style 变：
 *   ```
 *   stage (定位/滚动)
 *     └─ crop     width  = win.w × scale, overflow: hidden
 *          └─ canvas  left = -win.x × scale
 *               └─ iframe  width=vw, transform: scale(scale)
 *               └─ children（区域叠加层 / 弹框，坐标是"页面 px × scale"）
 *   ```
 *   整页模式 = `win = {0,0,vw,vh}`。结构一致才不会因为切换模式把 7MB 的
 *   页面重新加载一次（那会白屏几秒，还会把页面脚本状态清掉）。
 *
 * 坐标系：`canvas` 内部的坐标 = 页面坐标 × scale；`crop` 负责把窗口外的部分剪掉。
 */
export function ArchiveCanvas({
  stageRef,
  iframeRef,
  src,
  title,
  viewport,
  window: win,
  scale,
  scroll,
  interactive = true,
  anim = false,
  children,
}: {
  stageRef: React.RefObject<HTMLDivElement | null>;
  iframeRef: React.RefObject<HTMLIFrameElement | null>;
  /** iframe 的 URL。 */
  src: string;
  title: string;
  viewport: Viewport;
  /** 要显示的页面区域（整页 = 整个视口）。 */
  window: RegionBox;
  /** 页面 px → 屏幕 px 的比例。 */
  scale: number;
  /** 是否需要外层滚动（1:1 整页）：装不下时靠滚动看局部。 */
  scroll: boolean;
  /** 只读时 iframe 不吃鼠标：单块视图里误点会把归档页导航走。 */
  interactive?: boolean;
  /**
   * 是否给"平移 / 缩放"加过渡动画。
   *
   * ★ 由调用方按**交互时机**决定，不在组件里猜：
   *   点定位 → 开（"镜头推到这个元素上"，一眼能跟住它去哪了）；
   *   切换切块 / 首次渲染 → 关（否则"打开这一块"会变成一段莫名的推镜）。
   */
  anim?: boolean;
  children?: ReactNode;
}) {
  return (
    <div
      ref={stageRef}
      data-tv-stage={scroll ? "scroll" : "fit"}
      className={
        "relative min-h-0 flex-1 p-3 " +
        (scroll ? "overflow-auto" : "grid place-items-center overflow-hidden")
      }
    >
      <div
        data-tv-crop={scroll ? "scroll" : "fit"}
        /*
          ★ 这三个属性是给**测试**用的读数口，不是装饰。

            没有它们，端到端脚本只能靠"iframe 的渲染宽度 ÷ 视口宽度"反推比例，
            而那条公式只在 `win.x === 0` 时成立 —— 一旦窗口被平移到块的中段
            （点定位后必然发生），反推出来的比例和坐标**都是错的**。
            `e2e_focus.py` 早先就是这么写的，只在恰好偏移为 0 时侥幸通过。

            也给人看：出问题时一眼能读出"现在到底显示的是哪一块、什么比例"。
        */
        data-tv-win={`${win.x},${win.y},${win.w},${win.h}`}
        data-tv-scale={scale}
        className="relative overflow-hidden bg-white shadow-lg ring-1 ring-border-strong/40"
        style={{
          width: win.w * scale,
          height: win.h * scale,
          /*
            ★ 裁剪框的**尺寸**要跟着动，否则"移动过程"会是内容先滑、边框后跳。

              只给 canvas 做平滑是不够的：`crop` 的宽高由 `win` 直接决定，
              比例一变就从 954×888 瞬变到 954×72，视觉上像"画面被切掉了"。
              给它加 transition 之后，两者一起插值，看起来才是"镜头推近"。

              `data-tv-anim` 由调用方控制：切换切块、首次渲染时**不该**有动画
              （那会让"打开这一块"变成一段莫名其妙的推镜），只有点定位时才有。
          */
          transition: anim
            ? "width 260ms cubic-bezier(.22,.61,.36,1), height 260ms cubic-bezier(.22,.61,.36,1)"
            : undefined,
        }}
      >
        <div
          data-tv-canvas="1"
          style={{
            position: "absolute",
            left: -win.x * scale,
            top: -win.y * scale,
            width: viewport.w * scale,
            height: viewport.h * scale,
            /*
              ★ 平移用的是 `left/top`，所以过渡也写在它们上面。

                为什么不用 `transform: translate()` 做过渡：这里的 `left/top`
                同时参与 `iframe` 的层叠定位和叠加层（区域框/描边）的坐标换算，
                改成 transform 会让所有子层的坐标系再叠一层变换，
                而 `RegionOverlay` / `LocatorOutline` 都是按 `scale` 自己算坐标的。
                改一处动全身，收益只是"更顺滑一点点"，不值。
            */
            transition: anim
              ? "left 260ms cubic-bezier(.22,.61,.36,1), top 260ms cubic-bezier(.22,.61,.36,1)"
              : undefined,
          }}
        >
          <iframe
            ref={iframeRef}
            src={src}
            title={title}
            sandbox="allow-same-origin allow-scripts"
            style={{
              width: viewport.w,
              height: viewport.h,
              border: 0,
              background: "#fff",
              display: "block",
              transform: `scale(${scale})`,
              transformOrigin: "top left",
              pointerEvents: interactive ? "auto" : "none",
              // 比例变化也是平滑的（缩放和位移要同步，否则看着像两件事）
              transition: anim
                ? "transform 260ms cubic-bezier(.22,.61,.36,1)"
                : undefined,
            }}
          />
          {children}
        </div>
      </div>
    </div>
  );
}
