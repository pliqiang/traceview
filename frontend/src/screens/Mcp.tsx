import { RefreshCw } from "lucide-react";

import { PageBody, Shell } from "@/components/Shell";
import { StatsTab } from "@/components/mcp/StatsTab";
import { StatusTab } from "@/components/mcp/StatusTab";
import { ToolsTab } from "@/components/mcp/ToolsTab";
import { Empty, Failed, Loading } from "@/components/States";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useMcpConfig } from "@/lib/api/hooks";
import type { McpConfig, McpStatsWindow } from "@/lib/api/types";
import { navigate, useRoute } from "@/lib/router";

/**
 * MCP 接入页 —— 三个 Tab。
 *
 * ## 为什么拆成 Tab 而不是继续往下堆
 *
 * 改之前这一屏是"状态 + 授权 + 默认身份 + 两段配置 + 7 行档位矩阵"一路排下来，
 * 要滚三四屏。这三块回答的是**三个不同的问题**，而且几乎不会同时被问：
 *
 * - 「我现在能不能连、怎么连」→ 状态与配置
 * - 「这个客户端该给哪一档」→ 工具与档位
 * - 「这套东西实际在怎么被用」→ 调用统计
 *
 * 堆在一起的结果是每个问题都要滚过另外两个问题的答案。
 *
 * ## Tab 状态放 URL
 *
 * `#/mcp?tab=stats&w=7d&tool=get_view` —— 刷新、前进后退、分享链接都成立。
 * 用 `navigate()` 只改 hash，**不会重挂组件**（路由层自己监听 hashchange），
 * 所以矩阵的展开态、复制按钮的"已复制"都不会因为切 Tab 被清掉。
 */
export function Mcp() {
  const route = useRoute();
  const { data, error, isLoading, refetch, isFetching } = useMcpConfig();

  const tab = normalizeTab(route.params.get("tab"));
  const win = normalizeWindow(route.params.get("w"));
  const tool = route.params.get("tool");

  const setQuery = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(route.params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    const qs = next.toString();
    navigate(`/mcp${qs ? `?${qs}` : ""}`);
  };

  if (isLoading) return <Loading what="读取 MCP 配置…" />;
  if (error) return <Failed error={error} />;
  if (!data) return <Empty title="没有配置数据" />;

  return (
    <Shell
      title="MCP 接入"
      subtitle={`${data.endpoint} · ${data.auth.oauth_enabled ? "OAuth" : "无鉴权"} · mcp ${data.sdk_version}`}
      actions={
        <button
          type="button"
          onClick={() => void refetch()}
          className="flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="重新读取（改库后点这里即可看到新值）"
        >
          <RefreshCw className={`h-3 w-3 ${isFetching ? "animate-spin" : ""}`} />
          刷新
        </button>
      }
    >
      <Tabs
        value={tab}
        onValueChange={(v) => setQuery({ tab: v === "status" ? null : v })}
        className="flex min-h-0 flex-1 flex-col"
      >
        <div className="shrink-0 border-b border-border bg-background px-3 pt-2">
          <TabsList className="h-8 gap-0.5 rounded-lg bg-card p-0.5 text-muted-foreground">
            <TabTrigger value="status">状态与配置</TabTrigger>
            <TabTrigger value="tools">工具与档位</TabTrigger>
            <TabTrigger value="stats">调用统计</TabTrigger>
          </TabsList>
        </div>

        <PageBody className="!p-3">
          {/* forceMount 不用：三个 Tab 的数据量不同，统计 Tab 有自己的轮询，
              不该在看不见的时候也每 15 秒打一次后端。 */}
          <TabsContent value="status" className="mt-0">
            <StatusTab config={data} />
          </TabsContent>
          <TabsContent value="tools" className="mt-0">
            <ToolsTab config={data} />
          </TabsContent>
          <TabsContent value="stats" className="mt-0">
            <StatsTab
              window={win}
              onWindow={(w) => setQuery({ w: w === "24h" ? null : w })}
              tool={tool}
              onTool={(t) => setQuery({ tool: t })}
            />
          </TabsContent>
        </PageBody>
      </Tabs>
    </Shell>
  );
}

function TabTrigger({ value, children }: { value: string; children: React.ReactNode }) {
  return (
    <TabsTrigger
      value={value}
      className="rounded-md px-2.5 py-1 text-xs font-medium data-[state=active]:bg-raised data-[state=active]:text-foreground data-[state=active]:shadow-none"
    >
      {children}
    </TabsTrigger>
  );
}

function normalizeTab(raw: string | null): string {
  return raw === "tools" || raw === "stats" ? raw : "status";
}

const WINDOWS: McpStatsWindow[] = ["1h", "6h", "24h", "7d", "30d", "all"];

function normalizeWindow(raw: string | null): McpStatsWindow {
  return WINDOWS.includes(raw as McpStatsWindow) ? (raw as McpStatsWindow) : "24h";
}

export type { McpConfig };
