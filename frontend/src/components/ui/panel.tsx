import { useEffect, useRef, useState, type ReactNode } from "react";
import { GripHorizontal } from "lucide-react";

/**
 * 列表/详情面板的**样式唯一来源**。
 *
 * 为什么单独抽：区域列表、定位列表、定位详情现在是三块，将来对比视图、
 * 标注弹框也会用同一套观感。三处各写一遍 `h-9 border-b px-2 text-2xs` 的
 * 结果是"看起来像一家人、细节全不一样"，改一次要改三处。
 *
 * 这里只放**结构与排版**，不放尺寸：宽度、高度、是否浮层由调用方决定 ——
 * 那正是"固定位置 vs 可移动"的分界线。
 */
export function PanelShell({
  title,
  count,
  actions,
  children,
  className = "",
}: {
  title: ReactNode;
  /** 标题右侧的计数（区域数 / 定位数）。 */
  count?: number | string;
  /** 标题栏右侧的操作按钮。 */
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={"flex h-full min-h-0 flex-col overflow-hidden " + className}>
      <div className="flex h-8 shrink-0 items-center gap-1 border-b border-border px-2">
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

/**
 * 可拖动的浮动面板容器。
 *
 * ★ 为什么现在就要有：用户的原话是"当前切块展示固定位置，但**别处复用应该可以移动**"。
 *   把"能移动"做成容器的一个能力，将来放进对比视图 / 标注页只需换外层，
 *   面板本体（`RegionListPanel` 等）一行都不用改 —— 它们是纯数据 + 意图。
 *
 * ★ 拖动用 pointer 事件 + `setPointerCapture`：鼠标拖出容器也不丢事件。
 *   位置夹在视口内，拖出屏幕就再也抓不回来。
 */
export function MovablePanel({
  title,
  initial,
  width = 240,
  height = 320,
  onClose,
  children,
}: {
  title: ReactNode;
  /** 初始位置（视口坐标）。 */
  initial: { x: number; y: number };
  width?: number;
  height?: number;
  onClose?: () => void;
  children: ReactNode;
}) {
  const [pos, setPos] = useState(initial);
  const dragRef = useRef<{ cx: number; cy: number; x: number; y: number } | null>(null);

  // 初始位置变化（换宿主）时跟随
  useEffect(() => setPos(initial), [initial]);

  const clamp = (p: { x: number; y: number }) => ({
    x: Math.max(0, Math.min(p.x, window.innerWidth - 80)),
    y: Math.max(0, Math.min(p.y, window.innerHeight - 40)),
  });

  return (
    <div
      data-tv-float="1"
      className="fixed z-40 flex flex-col overflow-hidden rounded-md border border-border bg-card shadow-2xl"
      style={{ left: pos.x, top: pos.y, width, height }}
    >
      <div
        data-tv-float-drag="1"
        className="flex h-7 shrink-0 cursor-move touch-none items-center gap-1 border-b border-border px-2 select-none"
        onPointerDown={(e) => {
          e.preventDefault();
          e.currentTarget.setPointerCapture(e.pointerId);
          dragRef.current = { cx: e.clientX, cy: e.clientY, x: pos.x, y: pos.y };
        }}
        onPointerMove={(e) => {
          const d = dragRef.current;
          if (!d) return;
          setPos(clamp({ x: d.x + (e.clientX - d.cx), y: d.y + (e.clientY - d.cy) }));
        }}
        onPointerUp={(e) => {
          dragRef.current = null;
          try {
            e.currentTarget.releasePointerCapture(e.pointerId);
          } catch {
            /* 指针已经没了 */
          }
        }}
        title="拖动可移动面板"
      >
        <GripHorizontal className="h-3 w-3 shrink-0 text-faint-foreground" />
        <span className="min-w-0 flex-1 truncate text-2xs font-medium text-foreground">{title}</span>
        {onClose ? (
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 rounded px-1 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
            title="关闭"
          >
            ×
          </button>
        ) : null}
      </div>
      <div className="min-h-0 flex-1">{children}</div>
    </div>
  );
}
