import { useEffect, type ReactNode } from "react";
import { PanelLeftOpen, X } from "lucide-react";

/**
 * 「竖条 + 弹层」：把一栏宽面板收成一条细竖条，点开是一个浮在内容上的导航框。
 *
 * ★ 为什么不是"收起到 0 宽度 + 顶栏放个按钮"：那等于让人**记住**这里曾经有
 *   一栏。竖条本身就是入口，也顺带显示"里面有多少东西"（计数）—— 收起之后
 *   仍然知道有没有内容，不用先点开再发现是空的。
 *
 * ★ 为什么弹层是 `absolute` 覆盖而不是挤压布局：收起的目的就是**把宽度让给
 *   画布**。如果弹层一打开又去挤画布，那和没收起没区别 —— 打开时遮住、关掉就
 *   完全还回去，才是"临时借用"。
 *
 * 和 `ui/panel.tsx` 的 `MovablePanel` 是两种东西，刻意分开：
 *   - `MovablePanel`：**常驻**在屏幕上的浮窗，能拖，属于"工具面板"。
 *   - `Flyout`：**临时**弹出的导航，关掉即消失，属于"入口"。
 */

/**
 * 细竖条：图标 + 竖排标题 + 计数，主体是"打开弹层"的按钮。
 *
 * ★ 图钉紧跟在**竖排标题正下方**（不是竖条最底部）：竖条常常有 900px 高，
 *   钉在底部等于"要点它得先把鼠标挪到屏幕另一头"，看不见也够不着。
 *   收起唯一的目的是"把宽度让给画布"，而"还原"必须一眼能找到。
 *
 * ★ 图钉**不能**嵌在主体按钮里 —— 不是"浏览器会丢"（React 走 DOM API 建节点，
 *   嵌套 button 其实能渲染出来，我实测过，32 条断言全绿），而是语义错：
 *   · 两个动作（"打开" / "还原"）共用一个按钮，读屏和键盘 Tab 会把它们当成一件事；
 *   · 点图钉那一刻，事件会先冒泡到外层按钮的 onClick，"还原"顺带触发一次
 *     "打开浮层" —— 状态一对冲就出现"还原了但浮层还开着"。
 *   所以外壳是 div，里面两个平级按钮，各自一个 data 属性，互不牵连。
 */
export function PaneRail({
  label,
  count,
  icon,
  onOpen,
  open,
  title,
  onPin,
  pinTitle,
}: {
  label: string;
  count?: number | string;
  icon: ReactNode;
  onOpen: () => void;
  /** 弹层是否正开着：开着时竖条要高亮，否则人不知道弹层从哪来、往哪关。 */
  open?: boolean;
  title?: string;
  /** 传了才显示图钉（在竖排标题正下方）：把这一栏还原成常驻的一栏。 */
  onPin?: () => void;
  pinTitle?: string;
}) {
  return (
    <div
      data-tv-pane-rail="1"
      className="flex w-8 shrink-0 flex-col items-center border-r border-border bg-card"
    >
      <button
        type="button"
        data-tv-pane-rail-open="1"
        onClick={onOpen}
        title={title ?? `打开「${label}」`}
        className={
          "flex w-full flex-col items-center gap-1.5 pt-2 pb-1 transition-colors " +
          (open
            ? "bg-primary/15 text-primary"
            : "text-faint-foreground hover:bg-accent hover:text-foreground")
        }
      >
        <span className="shrink-0">{icon}</span>
        {/* 竖排：横排 4 个字在 32px 宽里必然换行成一堆碎片 */}
        <span
          className="text-2xs tracking-[0.18em]"
          style={{ writingMode: "vertical-rl" }}
        >
          {label}
        </span>
      </button>
      {onPin ? (
        <button
          type="button"
          data-tv-pane-pin="1"
          onClick={onPin}
          title={pinTitle ?? "固定成常驻的一栏（恢复原来的样子）"}
          className="mt-1 flex w-full shrink-0 items-center justify-center py-1 text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <PanelLeftOpen className="h-3 w-3" />
        </button>
      ) : null}
      {count !== undefined ? (
        <span className="mono mt-auto pb-1.5 text-[10px] tabular-nums text-faint-foreground">
          {count}
        </span>
      ) : null}
    </div>
  );
}

/** 浮动导航框：从左边滑出，覆盖在内容之上。 */
export function Flyout({
  title,
  count,
  actions,
  onClose,
  width = 300,
  left = 0,
  children,
}: {
  title: ReactNode;
  count?: number | string;
  /** 标题栏右侧的操作（比如"固定"）。 */
  actions?: ReactNode;
  onClose: () => void;
  width?: number;
  /** 左偏移：竖条自己占 32px，浮层要贴在它右边，否则会把入口盖住。 */
  left?: number;
  children: ReactNode;
}) {
  // Esc 关闭。★ 调用方若也有 Esc 行为（比如退出单块视图），要自己让路 ——
  // 这里不 stopImmediatePropagation，那会依赖监听顺序，很脆。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      data-tv-flyout="1"
      style={{ width, left }}
      className="absolute inset-y-0 z-30 flex flex-col border-r border-border bg-popover shadow-2xl"
    >
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2">
        <span className="text-2xs font-medium tracking-wider text-faint-foreground uppercase">
          {title}
        </span>
        {count !== undefined ? (
          <span className="mono text-2xs text-faint-foreground">{count}</span>
        ) : null}
        <span className="flex-1" />
        {actions}
        <button
          type="button"
          onClick={onClose}
          className="shrink-0 rounded p-0.5 text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="关闭（Esc）"
        >
          <X className="h-3 w-3" />
        </button>
      </div>
      <div className="scroll min-h-0 flex-1 overflow-auto">{children}</div>
    </div>
  );
}
