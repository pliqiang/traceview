import { createContext, useContext, useRef, useState, type ReactNode } from "react";
import { GripVertical } from "lucide-react";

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
 * ★ 标题栏里的**拖拽握把**由 context 决定有没有：面板被放进 `MovablePanel`
 *   时自动长出握把，放进固定列时没有。面板自己不知道也不关心。
 *   这样"可移动"是容器的能力，而不是每个面板复制一遍。
 */
export function PanelShell({
  title,
  count,
  actions,
  children,
}: {
  title: ReactNode;
  /** 标题右侧的计数（区域数 / 定位数）。 */
  count?: number | string;
  /** 标题栏右侧的操作按钮。 */
  actions?: ReactNode;
  children: ReactNode;
}) {
  const drag = usePanelDrag();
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
        {actions}
      </div>
      <div className="scroll min-h-0 flex-1 overflow-auto">{children}</div>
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
// 可移动容器
// ---------------------------------------------------------------------------

export interface PanelPos {
  x: number;
  y: number;
}

type DragHandlers = {
  onPointerDown: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerMove: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerUp: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerCancel: () => void;
};

const DragCtx = createContext<DragHandlers | null>(null);

/** 面板标题栏拿拖拽能力；不在可移动容器里时返回 null（= 没有握把）。 */
export function usePanelDrag(): DragHandlers | null {
  return useContext(DragCtx);
}

/**
 * 可移动的浮动面板容器。
 *
 * ★ 容器**不渲染自己的标题栏** —— 标题栏由面板自己出（`PanelShell`），拖拽能力
 *   通过 context 注入。早先容器渲染一层"定位 / ×"、面板再渲染一层"定位 17 / 采集"，
 *   同一个面板上出现两个标题（实测截图里就是这样），既费空间又分不清哪个能点。
 *
 * ★ 位置**受控**：早先容器内部 `useState` + `useEffect(() => setPos(initial), [initial])`
 *   跟随初值，而 `initial={{x,y}}` 每次渲染都是新对象 → 任何重渲染（点一条定位就是）
 *   面板都跳回初始位置。这就是"切换列表项后面板自动跑掉"的 bug。改为调用方持有坐标，
 *   位置只由拖动改，渲染多少次都不会自己动。
 */
export function MovablePanel({
  pos,
  width,
  height,
  onMove,
  children,
}: {
  pos: PanelPos;
  width: number;
  height: number;
  onMove: (p: PanelPos) => void;
  children: ReactNode;
}) {
  const dragRef = useRef<{ cx: number; cy: number; x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState(false);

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

  return (
    <DragCtx.Provider value={handlers}>
      <div
        data-tv-float="1"
        className={
          "fixed z-40 flex flex-col overflow-hidden rounded-md border bg-card shadow-2xl " +
          (dragging ? "border-primary/60" : "border-border")
        }
        style={{ left: pos.x, top: pos.y, width, height }}
      >
        {children}
      </div>
    </DragCtx.Provider>
  );
}
