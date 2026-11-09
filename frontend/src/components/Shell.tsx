import type { ReactNode } from "react";

import { Sidebar } from "@/components/Sidebar";
import { shortKey } from "@/lib/format";
import { href } from "@/lib/router";
import { useFlag } from "@/lib/use-flag";

/**
 * 整页骨架：侧边栏 + 顶栏 + 内容区。迁移自旧版 `__root.tsx`。
 *
 * 顶栏刻意压到 48px 单行：面包屑、页面标题、trace 统计三样本该是
 * "我在哪"的同一件事，之前拆成两行 62px，中间还浮着一串数字 ——
 * 占了高度却没有形成一条可读的信息线。
 *
 * 侧栏收起状态放在 Shell 而不是 Sidebar：它影响的是**整页的宽度分配**，
 * 且要在换屏时保持不变（收起后在「操作详情」里也应该是收起的）。
 */
export function Shell({
  children,
  traceKey,
  title,
  subtitle,
  actions,
}: {
  children: ReactNode;
  traceKey?: string;
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  const pathname = window.location.hash.replace(/^#/, "").split("?")[0] || "/";
  const [sidebarCollapsed, , toggleSidebar] = useFlag("sidebar-collapsed", false);

  return (
    <div className="flex h-full w-full bg-background">
      <Sidebar pathname={pathname} collapsed={sidebarCollapsed} onToggle={toggleSidebar} />
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex h-12 shrink-0 items-center gap-2.5 border-b border-border bg-background/80 px-3 backdrop-blur">
          <a
            href={href("/")}
            className="shrink-0 rounded px-1 py-0.5 text-2xs tracking-[0.12em] text-faint-foreground uppercase transition-colors hover:bg-accent hover:text-foreground"
            title="返回 trace 列表"
          >
            traceview
          </a>
          {traceKey ? (
            <>
              <span className="text-faint-foreground">/</span>
              <a
                href={href(`/t/${traceIdOf(traceKey)}`)}
                className="mono shrink-0 text-2xs text-primary hover:underline"
                title={traceKey}
              >
                {shortKey(traceKey)}
              </a>
            </>
          ) : null}
          <span className="text-faint-foreground">/</span>
          <h1 className="shrink-0 text-sm font-semibold text-foreground">{title}</h1>
          {subtitle ? (
            <span className="mono min-w-0 truncate text-2xs text-faint-foreground">{subtitle}</span>
          ) : null}
          <span className="flex-1" />
          {actions}
        </header>
        <main className="flex min-h-0 flex-1 flex-col overflow-hidden">{children}</main>
      </div>
    </div>
  );
}

/** 面包屑里的 trace_key → id。调用方大部分场景不需要它，返回 0 表示"用不了"。 */
function traceIdOf(_traceKey: string): number {
  const m = /^#\/t\/(\d+)/.exec(window.location.hash);
  return m ? Number(m[1]) : 0;
}

/** 内容区通用容器：旧版用的是 `p-2` 的紧凑留白 + 圆角卡片。 */
export function PageBody({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <div className={`scroll min-h-0 flex-1 overflow-auto p-3 ${className}`}>{children}</div>;
}

/** 英文复数：`1 frame` / `4 frames`。 */
export function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

export { href };
