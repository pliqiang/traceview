import { createContext, useContext, useRef, useState, type ReactNode } from "react";
import { GripVertical, Pin } from "lucide-react";

/**
 * 列表/详情面板的**样式唯一来源**。
 *
 * 为什么单独抽：区域列表、定位列表、定位详情现在是三块，将来对比视图、
 * 标注弹框也会用同一套观感。三处各写一遍 `h-8 border-b px-2 text-2xs` 的
 * 结果是"看起来像一家人、细节全不一样"，改一次要改三处。
 *
 * 这里只放**结构与排版**，不放尺寸：宽度、高度、位置由调用方决定 ——
 * 那正是"固定列 vs 可移动"的分界线。
 *
 * ★ 标题栏里的**握把 / 固定按钮**由 context 决定有没有：面板被放进
 *   `MovablePanel`（浮动）或 `DockedPanel`（靠边固定）时自动长出对应控件，
 *   放进普通固定列时都没有。面板自己不知道也不关心自己在哪。
 *   这样"能拖 / 能钉"是容器的能力，而不是每个面板复制一遍。
 */

interface DragHandlers {
  onPointerDown: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerMove: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerUp: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerCancel: () => void;
}

/** 容器注入给面板标题栏的能力。面板只表达"我要这些控件"，不知道位置语义。 */
interface PanelChrome {
  /** 有值 = 可拖动（浮动形态）；没有 = 不动（固定列）。 */
  drag?: DragHandlers;
  /** 当前是否靠边固定。 */
  docked: boolean;
  /** 在"靠边固定"与"浮动"之间切换；不传就不显示固定按钮。 */
  onToggleDock?: () => void;
}

const ChromeCtx = createContext<PanelChrome | null>(null);

export function PanelShell({
  title,
  count,
  actions,
  footer,
  children,
}: {
  title: ReactNode;
  /** 标题右侧的计数（区域数 / 定位数）。 */
  count?: number | string;
  /** 标题栏右侧的操作按钮。 */
  actions?: ReactNode;
  /**
   * 钉在**面板底部**、不随内容滚动的一块（编辑表单这类）。
   *
   * ★ 必须由 `PanelShell` 自己接住，不能当成普通 `children`：
   *   `children` 整块被包在 `overflow-auto` 里，放进去就等于"跟着内容滚" ——
   *   实测表单会飘在列表中间（离面板底部 507px），点铅笔之后还得往下找它。
   *   作为兄弟节点放在滚动区**外面**，才是"钉在底部"。
   */
  footer?: ReactNode;
  children: ReactNode;
}) {
  const chrome = useContext(ChromeCtx);
  const drag = chrome?.drag ?? null;
  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      <div
        data-tv-panel-head="1"
        className={
          "flex h-8 shrink-0 items-center gap-1 border-b border-border px-1.5 " +
          (drag ? "cursor-move touch-none select-none hover:bg-accent/40" : "px-2")
        }
        onPointerDown={drag?.onPointerDown}
        onPointerMove={drag?.onPointerMove}
        onPointerUp={drag?.onPointerUp}
        onPointerCancel={drag?.onPointerCancel}
        title={drag ? "按住拖动可移动这个面板" : undefined}
      >
        {drag ? <GripVertical className="h-3 w-3 shrink-0 text-faint-foreground" /> : null}
        <span className="text-2xs font-medium tracking-wider text-faint-foreground uppercase">
          {title}
        </span>
        {count !== undefined ? (
          <span className="mono text-2xs text-faint-foreground">{count}</span>
        ) : null}
        <span className="flex-1" />
        {chrome?.onToggleDock ? (
          // ★ 固定态用同一枚图钉「点亮」表示，而不是换成一枚"拔掉的图钉"：
          //   两枚不同的图标会让人以为是两个功能（一个是钉、一个是取消钉），
          //   而这个按钮只有一个语义——"要不要钉住"，看状态就够了。
          <button
            type="button"
            data-tv-pin={chrome.docked ? "1" : "0"}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={chrome.onToggleDock}
            className={
              "shrink-0 rounded p-0.5 transition-colors " +
              (chrome.docked
                ? "bg-primary/15 text-primary"
                : "text-faint-foreground hover:bg-accent hover:text-foreground")
            }
            title={
              chrome.docked
                ? "已靠边固定：面板占右侧一列、不随鼠标移动。点击改为浮动"
                : "靠边固定：变成右侧一列（不再挡住画布）。点击固定"
            }
          >
            <Pin className="h-3 w-3" />
          </button>
        ) : null}
        {actions}
      </div>
      {/*
        ★ `data-tv-panel-body` 是给 E2E 用的稳定落点：标题栏与内容区是**兄弟**，
          所以"从面板里的按钮往上找标题栏"这条路走不通（ancestor 找不到兄弟）。
          要有"这个按钮属于哪个面板"的答案，就得有一个覆盖整块面板的标记。
      */}
      <div data-tv-panel-body="1" className="scroll min-h-0 flex-1 overflow-auto">
        {children}
      </div>
      {/*
        ★ 底部固定区是 body 的**兄弟**，在滚动区外面 —— 这样它不跟着列表滚。
          放在 body 里就是"跟着内容走"，那和"钉在底部"是相反的。
      */}
      {footer ? (
        <div data-tv-panel-foot="1" className="shrink-0 border-t border-border bg-card/60 p-1">
          {footer}
        </div>
      ) : null}
    </div>
  );
}

/** 面板里的一行（区域 / 定位共用）：选中态、hover、禁用态在这里统一。 */
export function panelRowClass(active: boolean, extra = ""): string {
  return (
    "flex w-full items-center gap-1.5 rounded px-1 py-1 text-left text-2xs transition-colors " +
    (active ? "bg-primary/15" : "hover:bg-accent") +
    (extra ? " " + extra : "")
  );
}

// ---------------------------------------------------------------------------
// 两种容器：浮动（可移动 / 底部可拉高）与固定（占一列、不动）
// ---------------------------------------------------------------------------

export interface PanelPos {
  x: number;
  y: number;
}

/** 浮动面板的最小/最大高度（拉高时的夹取区间）。 */
const MIN_H = 140;

/**
 * 可移动 + 可拉高的浮动面板容器。
 *
 * ★ 容器**不渲染自己的标题栏** —— 标题栏由面板自己出（`PanelShell`），拖拽能力
 *   通过 context 注入。早先容器渲染一层"定位 / ×"、面板再渲染一层"定位 17 / 采集"，
 *   同一个面板上出现两个标题（实测截图里就是这样），既费空间又分不清哪个能点。
 *
 * ★ 位置**受控**：早先容器内部 `useState` + `useEffect(() => setPos(initial), [initial])`
 *   跟随初值，而 `initial={{x,y}}` 每次渲染都是新对象 → 任何重渲染（点一条定位就是）
 *   面板都跳回初始位置。这就是"切换列表项后面板自动跑掉"的 bug。改为调用方持有坐标，
 *   位置只由拖动改，渲染多少次都不会自己动。
 *
 * ★ 高度同样**受控**（`onResize`）：底部那条 4px 的握条不是装饰，是要能听见
 *   "我想一次多看几条"的需求 —— 固定 300px 时 17 条定位要滚 3 屏。
 */
export function MovablePanel({
  pos,
  width,
  height,
  onMove,
  onResize,
  onToggleDock,
  children,
}: {
  pos: PanelPos;
  width: number;
  height: number;
  onMove: (p: PanelPos) => void;
  /** 底部拖拽改高度；不传就没有握条。 */
  onResize?: (h: number) => void;
  /** 切换回"靠边固定"；不传就不显示固定按钮。 */
  onToggleDock?: () => void;
  children: ReactNode;
}) {
  const dragRef = useRef<{ cx: number; cy: number; x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const [resizing, setResizing] = useState(false);
  const sizeRef = useRef<{ cy: number; h: number } | null>(null);

  const clamp = (p: PanelPos) => ({
    x: Math.max(0, Math.min(p.x, window.innerWidth - 96)),
    y: Math.max(0, Math.min(p.y, window.innerHeight - 48)),
  });

  const handlers: DragHandlers = {
    onPointerDown: (e) => {
      // 按钮上的按下不算拖动（否则点「采集」会把面板拖走）
      if ((e.target as HTMLElement).closest("button,input,select,textarea,a")) return;
      e.preventDefault();
      e.currentTarget.setPointerCapture(e.pointerId);
      setDragging(true);
      dragRef.current = { cx: e.clientX, cy: e.clientY, x: pos.x, y: pos.y };
    },
    onPointerMove: (e) => {
      const d = dragRef.current;
      if (!d) return;
      onMove(clamp({ x: d.x + (e.clientX - d.cx), y: d.y + (e.clientY - d.cy) }));
    },
    onPointerUp: (e) => {
      dragRef.current = null;
      setDragging(false);
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        /* 指针已经没了 */
      }
    },
    onPointerCancel: () => {
      dragRef.current = null;
      setDragging(false);
    },
  };

  const resize = {
    onPointerDown: (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      e.stopPropagation();
      e.currentTarget.setPointerCapture(e.pointerId);
      setResizing(true);
      sizeRef.current = { cy: e.clientY, h: height };
    },
    onPointerMove: (e: React.PointerEvent<HTMLDivElement>) => {
      const d = sizeRef.current;
      if (!d || !onResize) return;
      // 上界跟着窗口走：面板贴着屏幕底部时不该还能往下拉出一片空白
      const max = Math.max(MIN_H, window.innerHeight - pos.y - 8);
      onResize(Math.max(MIN_H, Math.min(d.h + (e.clientY - d.cy), max)));
    },
    onPointerUp: (e: React.PointerEvent<HTMLDivElement>) => {
      sizeRef.current = null;
      setResizing(false);
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        /* 指针已经没了 */
      }
    },
    onPointerCancel: () => {
      sizeRef.current = null;
      setResizing(false);
    },
  };

  return (
    <ChromeCtx.Provider value={{ drag: handlers, docked: false, onToggleDock }}>
      <div
        data-tv-float="1"
        className={
          "fixed z-40 flex flex-col overflow-hidden rounded-md border bg-card shadow-2xl " +
          (dragging || resizing ? "border-primary/60" : "border-border")
        }
        style={{ left: pos.x, top: pos.y, width, height }}
      >
        {children}
        {onResize ? (
          // ★ 握条常显一小段横线：透明到只有 hover 才出现的握条，实测等于没有 ——
          //   用户不会去悬停一个看起来是边框的地方，于是"能拉高"这件事根本不被发现。
          <div
            data-tv-resize="1"
            {...resize}
            className={
              "group flex h-2 shrink-0 cursor-ns-resize touch-none items-center justify-center " +
              (resizing ? "bg-primary/40" : "hover:bg-primary/25")
            }
            title="往下拖动可以把面板拉长"
          >
            <span
              className={
                "h-0.5 w-8 rounded-full transition-colors " +
                (resizing ? "bg-primary" : "bg-border-strong group-hover:bg-primary/70")
              }
            />
          </div>
        ) : null}
      </div>
    </ChromeCtx.Provider>
  );
}

/**
 * 靠边固定的面板容器：作为布局里的**一列**存在，宽度固定、高度撑满。
 *
 * ★ 为什么两种形态都要有：固定形态**不挡画布**、随时能看到列表；浮动形态
 *   在窄窗口里能临时盖上来、也能拖到任意位置。两者是取舍，不是替代 ——
 *   早先只有四列（画布被压到 400px），后来只有浮动（想看列表就得盖住图），
 *   都被抱怨过。所以给一个图钉按钮在两者间切，而不是替用户选一个。
 */
export function DockedPanel({
  width,
  side = "right",
  onToggleDock,
  children,
}: {
  width: number;
  /** 贴哪一边：右（默认，靠在画布右边）或左。 */
  side?: "left" | "right";
  onToggleDock?: () => void;
  children: ReactNode;
}) {
  return (
    <ChromeCtx.Provider value={{ docked: true, onToggleDock }}>
      <aside
        data-tv-docked="1"
        style={{ width }}
        className={
          "flex min-h-0 shrink-0 flex-col bg-card " +
          (side === "right" ? "border-l border-border" : "border-r border-border")
        }
      >
        {children}
      </aside>
    </ChromeCtx.Provider>
  );
}
