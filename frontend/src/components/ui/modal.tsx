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
  fullscreen = false,
  bodyClassName = "",
}: {
  open: boolean;
  onClose: () => void;
  title?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  /**
   * 占满屏幕宽度（而不是由内容撑开）。
   *
   * ★ 为什么这是一个布尔量而不是让调用方传 `w-[96vw]`：两种宽度 utility
   *   （`w-fit` / `w-[96vw]`）的胜负取决于编译后 CSS 的先后顺序，
   *   与 JSX 拼接顺序无关。实测：调用方传了 `w-[96vw]`，弹框仍只有 729px。
   *   把互斥的两种模式做成显式分支，就不会有"类写了但没生效"这种哑谜。
   */
  fullscreen?: boolean;
  /**
   * 内层容器（标题/内容/页脚的那一层）的类。
   *
   * ★ 为什么需要它：`<dialog>` 上有 `w-fit`，宽度**由这一层撑开**。
   *   只在 `className` 上写宽度是不够的 —— dialog 宽了，这一层仍是 `w-fit`
   *   （按内容），于是"弹框很大、内容缩在中间一小块"。
   *   要占满就得让这一层也拿到 `w-full h-full`。
   */
  bodyClassName?: string;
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
        // ★ 两种尺寸模式**互斥**，不是"默认 w-fit，再让调用方用类覆盖"。
        //   为什么：`w-fit` 与 `w-[96vw]` 都是 `width` 的 utility，
        //   谁赢取决于它们在编译后 CSS 文件里的**先后**，而不是 JSX 里拼接的
        //   顺序。实测踩到：调用方写了 `w-[96vw]`，弹框仍只有 729px 宽
        //   （被 `w-fit` 压住）。这类竞争不报错、只表现为"尺寸没生效"，
        //   排查成本极高 —— 所以这里用布尔量把两种模式彻底分开。
        (fullscreen
          ? "m-auto max-h-[92vh] w-[96vw] max-w-none overflow-hidden rounded-lg border border-border bg-card p-0 text-foreground shadow-2xl backdrop:bg-black/60 "
          : "m-auto max-h-[92vh] w-fit max-w-[96vw] overflow-hidden rounded-lg border border-border bg-card p-0 text-foreground shadow-2xl backdrop:bg-black/60 ") +
        className
      }
    >
      {open ? (
        <div className={"flex max-h-[92vh] flex-col " + bodyClassName}>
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
