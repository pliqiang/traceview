import { useLayoutEffect, useRef, useState } from "react";

/**
 * 多行输入框：**内容变长自动长高 + 底部可手动拖高**。
 *
 * 两条需求同时存在，冲突点在"高度归谁管"：
 *
 * - 只说自动增高 → 用户想把框拉大一点写长文时拉不动（内容一短就缩回去）。
 * - 只说手动拖 → 打了两段就得自己去找滚动条，"写着写着字看不见了"。
 *
 * 采用 **`高度 = max(手动拖出来的, 内容需要的)`**：
 *   · 没手动拖过 ⇒ 完全跟着内容走（这是默认体验）。
 *   · 手动拖大 ⇒ 至少这么大，内容更长就继续长（永远不藏字）。
 *   · 手动拖小 ⇒ 不会生效到"比内容还小" —— 但双击底部握条可以把这个手动值
 *     清掉，回到纯自动。
 *
 * ★ 量内容高度必须先把自身高度压回 `minHeight` 再读 `scrollHeight`：
 *   不压回去的话，`scrollHeight` 最小就等于当前框高，量出来只会单调变大，
 *   一旦拖大就再也缩不回来（这是自动增高 textarea 的经典坑）。
 */
export function GrowTextarea({
  value,
  onChange,
  readOnly,
  placeholder,
  minHeight = 40,
  maxHeight = 420,
  className = "",
}: {
  value: string;
  onChange: (v: string) => void;
  readOnly?: boolean;
  placeholder?: string;
  minHeight?: number;
  maxHeight?: number;
  className?: string;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  /** 内容需要的高度。 */
  const [contentH, setContentH] = useState(minHeight);
  /** 用户拖出来的高度（0 = 没拖过，完全自动）。 */
  const [manualH, setManualH] = useState(0);
  const dragRef = useRef<{ cy: number; h: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const prev = el.style.height;
    el.style.height = minHeight + "px";
    // 边框算在 offsetHeight 里、不算在 scrollHeight 里，补一个差值才不差 2px
    const need = el.scrollHeight + (el.offsetHeight - el.clientHeight);
    el.style.height = prev;
    const next = Math.min(maxHeight, Math.max(minHeight, need));
    setContentH((p) => (p === next ? p : next));
  }, [value, minHeight, maxHeight]);

  const height = Math.min(maxHeight, Math.max(minHeight, contentH, manualH));

  return (
    <div className="relative mt-0.5">
      <textarea
        ref={ref}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        readOnly={readOnly}
        placeholder={placeholder}
        style={{ height }}
        className={
          "block w-full resize-none rounded border border-input bg-transparent px-1.5 py-1 pb-2 text-2xs text-foreground focus-visible:border-primary read-only:opacity-70 " +
          className
        }
      />
      {/* 拖高握条：贴在下边框上，不占正文的行高 */}
      <div
        data-tv-grow-grip="1"
        title="往下拖可以把输入框拉高（双击恢复自动高度）"
        onPointerDown={(e) => {
          if (readOnly) return;
          // 在 label 里按下会顺带聚焦输入框，把这次拖动当成"点了一下"
          e.preventDefault();
          e.stopPropagation();
          e.currentTarget.setPointerCapture(e.pointerId);
          setDragging(true);
          dragRef.current = { cy: e.clientY, h: height };
        }}
        onPointerMove={(e) => {
          const d = dragRef.current;
          if (!d) return;
          const max = maxHeight;
          setManualH(Math.max(minHeight, Math.min(d.h + (e.clientY - d.cy), max)));
        }}
        onPointerUp={(e) => {
          dragRef.current = null;
          setDragging(false);
          try {
            e.currentTarget.releasePointerCapture(e.pointerId);
          } catch {
            /* 指针已经没了 */
          }
        }}
        onPointerCancel={() => {
          dragRef.current = null;
          setDragging(false);
        }}
        onDoubleClick={() => setManualH(0)}
        className={
          "absolute inset-x-1 bottom-0 flex h-1.5 cursor-ns-resize touch-none items-center justify-center " +
          (dragging ? "bg-primary/40" : "bg-transparent hover:bg-primary/25")
        }
      />
    </div>
  );
}
