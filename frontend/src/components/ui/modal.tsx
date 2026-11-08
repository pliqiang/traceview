import { useEffect, useRef, type ReactNode } from "react";

/**
 * 原生 `<dialog>` 封装的模态框。
 *
 * 为什么不用 Radix Dialog：本项目**没有** `@radix-ui/react-dialog` 依赖，
 * 而 `<dialog>.showModal()` 已经把模态框最难的三件事做掉了 ——
 * Esc 关闭、焦点陷阱、`::backdrop` 遮罩。为一个弹框引入一套依赖不划算。
 *
 * 关闭路径统一走 `onClose`：Esc 触发 `cancel`，`close()` 触发 `close`，
 * 两者都要收敛到同一个回调，否则"点遮罩关了、按 Esc 没关"这类不一致
 * 会散落在每个调用方。
 */
export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  className = "",
}: {
  open: boolean;
  onClose: () => void;
  title?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      onCancel={(e) => {
        // 不 preventDefault：交给浏览器关闭，再同步 state
        e.preventDefault();
        onClose();
      }}
      onClose={onClose}
      // 点遮罩关闭：dialog 自身的点击事件 target 是 dialog 元素本身
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
      className={
        // m-auto 让 showModal 的默认定位回正（浏览器给的是 margin:auto + fixed）
        //
        // ★ 宽度**不写死**：`w-fit` 让弹框由内容决定，调用方自己定尺寸。
        //   之前是 `w-[96vw] max-w-[1440px]`，于是窗口一宽、预览区就跟着
        //   被撑大 —— 一个"看清楚这是哪一屏"的弹框不需要占满 1440px。
        "m-auto max-h-[92vh] w-fit max-w-[96vw] overflow-hidden rounded-lg border border-border bg-card p-0 text-foreground shadow-2xl backdrop:bg-black/60 " +
        className
      }
    >
      {open ? (
        <div className="flex max-h-[92vh] flex-col">
          {title ? (
            <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2.5">
              <div className="min-w-0 flex-1">{title}</div>
              <button
                type="button"
                onClick={onClose}
                className="shrink-0 rounded px-1.5 py-0.5 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
              >
                关闭
              </button>
            </div>
          ) : null}
          <div className="flex min-h-0 flex-1 flex-col">{children}</div>
          {footer ? (
            <div className="flex shrink-0 items-center justify-end gap-2 border-t border-border px-4 py-2.5">
              {footer}
            </div>
          ) : null}
        </div>
      ) : null}
    </dialog>
  );
}
