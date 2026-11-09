import { Activity, Boxes, LayoutList, MonitorPlay, PanelLeftClose, PanelLeftOpen, Plug, Waves } from "lucide-react";

import { readLastTraceId } from "@/lib/memory";
import { href } from "@/lib/router";

/**
 * 侧边栏。迁移自旧版 `app-sidebar.tsx`，但只有 2 组 5 项 ——
 * 旧版 3 组 9 项里，标注/审阅/素材库/覆盖率/监控/设置/漂移在 rebuild
 * 里没有任何端点，留着就是一堆通向空页面的链接。
 *
 * 视觉沿用旧版：品牌块 + 分组小标题（10px 大写、宽字距）+ 图标行。
 * 这层"分组"是旧版看起来有条理的主要原因，删掉就退回成一列裸链接。
 *
 * ★ 可收起（48px 图标条）：DOM 页面这一屏同时还有目录树、切块、定位、详情
 *   四栏，1440 窗口下 230px 的侧栏是其中最不值钱的一栏 —— 它只负责"换屏"，
 *   而且在别的屏里也用不到。收起后连品牌块一起压缩，不保留半截高度。
 *   收起状态记住：一个每次刷新都弹回来的侧栏等于没收起。
 */
const GROUPS = [
  {
    label: "TRACE",
    items: [
      { title: "导入 & 列表", route: "/", icon: Boxes, match: /^\/$/ },
      // `/t/0` 是**占位**：真实落点由 resolveRoute 决定
      { title: "操作详情", route: "/t/0", icon: LayoutList, match: /^\/t\/\d+/ },
      // /pages 是**顶层**屏：它的左栏是跨 trace 的 URL 目录树
      { title: "DOM 页面", route: "/pages", icon: MonitorPlay, match: /^\/pages$/ },
    ],
  },
  {
    label: "系统",
    items: [
      { title: "MCP 接入", route: "/mcp", icon: Plug, match: /^\/mcp$/ },
      { title: "健康状态", route: "/health", icon: Activity, match: /^\/health$/ },
    ],
  },
] as const;

/**
 * 「操作详情」到底去哪一份 trace。
 *
 * 曾经这里直接 `href("/")` —— 人在列表页时点它等于原地重载，看着就是
 * "点了没反应"。现在按优先级取：当前正停在的 trace → 上次打开过的 →
 * 都没有就落到 `/t/0`（Inspector 会给一个"还没打开过 trace"的空态，
 * 而不是假装成功地把人送进列表页）。
 */
function resolveRoute(route: string, pathname: string): string {
  if (route !== "/t/0") return route;
  const m = /^\/t\/(\d+)/.exec(pathname);
  const id = (m ? Number(m[1]) : 0) || readLastTraceId();
  return id > 0 ? `/t/${id}` : "/t/0";
}

export function Sidebar({
  pathname,
  collapsed,
  onToggle,
}: {
  pathname: string;
  collapsed: boolean;
  onToggle: () => void;
}) {
  return (
    <aside
      data-tv-sidebar={collapsed ? "rail" : "full"}
      className={
        "flex shrink-0 flex-col border-r border-sidebar-border bg-sidebar transition-[width] duration-150 " +
        (collapsed ? "w-12" : "w-[230px]")
      }
    >
      {collapsed ? (
        // 收起：只留一个"展开"按钮和品牌图标。图标可以点（=展开），
        // 因为收起的侧栏上最想知道的就是"怎么打开它"。
        <div className="flex flex-col items-center gap-1 border-b border-sidebar-border py-2">
          <button
            type="button"
            onClick={onToggle}
            className="grid h-8 w-8 place-items-center rounded-md bg-gradient-to-br from-primary to-mark text-primary-foreground shadow-sm"
            title="展开侧边栏"
          >
            <Waves className="h-4 w-4" strokeWidth={2.5} />
          </button>
          <button
            type="button"
            onClick={onToggle}
            className="rounded p-0.5 text-faint-foreground transition-colors hover:bg-sidebar-accent hover:text-foreground"
            title="展开侧边栏"
          >
            <PanelLeftOpen className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : (
        <div className="border-b border-sidebar-border px-3 py-3">
          <div className="flex items-center gap-2">
            <div className="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-gradient-to-br from-primary to-mark text-primary-foreground shadow-sm">
              <Waves className="h-4 w-4" strokeWidth={2.5} />
            </div>
            <div className="flex min-w-0 flex-1 flex-col leading-tight">
              <span className="text-sm font-semibold text-foreground">traceview</span>
              <span className="mono text-2xs text-faint-foreground">trace ▸ mcp</span>
            </div>
            <button
              type="button"
              onClick={onToggle}
              className="shrink-0 rounded p-0.5 text-faint-foreground transition-colors hover:bg-sidebar-accent hover:text-foreground"
              title="收起侧边栏"
            >
              <PanelLeftClose className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      <nav
        className={
          "scroll flex min-h-0 flex-1 flex-col overflow-auto " +
          (collapsed ? "items-center gap-1 py-2" : "gap-4 px-2 py-3")
        }
      >
        {GROUPS.map((g) => (
          <div key={g.label} className={collapsed ? "flex flex-col items-center gap-1" : ""}>
            {collapsed ? (
              // 收起后分组标题只剩一条短横线：4 个汉字竖排在 48px 里会挤成两列
              <div className="my-1 h-px w-5 bg-sidebar-border" title={g.label} />
            ) : (
              <div className="px-2 pb-1 text-2xs font-medium tracking-[0.14em] text-faint-foreground uppercase">
                {g.label}
              </div>
            )}
            <div className={collapsed ? "flex flex-col items-center gap-1" : "flex flex-col gap-0.5"}>
              {g.items.map((item) => {
                const active = item.match.test(pathname);
                const Icon = item.icon;
                return (
                  <a
                    key={item.title}
                    href={href(resolveRoute(item.route, pathname))}
                    title={collapsed ? item.title : undefined}
                    className={
                      collapsed
                        ? "grid h-8 w-8 place-items-center rounded-md transition-colors " +
                          (active
                            ? "bg-sidebar-accent text-primary"
                            : "text-muted-foreground hover:bg-sidebar-accent hover:text-foreground")
                        : "flex items-center gap-2 rounded-md px-2 py-1.5 text-xs transition-colors " +
                          (active
                            ? "bg-sidebar-accent font-medium text-foreground"
                            : "text-muted-foreground hover:bg-sidebar-accent hover:text-foreground")
                    }
                  >
                    <Icon className="h-3.5 w-3.5 shrink-0" />
                    {collapsed ? null : <span className="truncate">{item.title}</span>}
                  </a>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {collapsed ? null : (
        <div className="border-t border-sidebar-border px-3 py-2">
          <p className="text-2xs leading-relaxed text-faint-foreground">
            Playwright trace 解析
            <br />+ AI 定位视图
          </p>
        </div>
      )}
    </aside>
  );
}
