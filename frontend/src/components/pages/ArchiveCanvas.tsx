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
        className="relative overflow-hidden bg-white shadow-lg ring-1 ring-border-strong/40"
        style={{ width: win.w * scale, height: win.h * scale }}
      >
        <div
          data-tv-canvas="1"
          style={{
            position: "absolute",
            left: -win.x * scale,
            top: -win.y * scale,
            width: viewport.w * scale,
            height: viewport.h * scale,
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
            }}
          />
          {children}
        </div>
      </div>
    </div>
  );
}
