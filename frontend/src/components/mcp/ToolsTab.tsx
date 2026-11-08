import { Fragment, useState } from "react";
import { Check, ChevronRight, Minus } from "lucide-react";

import { Empty } from "@/components/States";
import type { McpConfig, McpTool } from "@/lib/api/types";

/**
 * Tab 2：工具与档位。
 *
 * 主体是**套餐对比表**：工具竖排、档位横排、✓/— 表示可用性。
 * 这个形状是为了回答唯一一个真问题 ——「我该给这个客户端哪一档？」，
 * 而要回答它必须同时看到"每档有多少工具"和"具体少了哪些"。
 *
 * ★ 矩阵数据全部来自后端 `available_in`，前端不重算 scope 逻辑。
 * 重算必然分叉（后端改了档位规则、前端还在用旧推导），而分叉的表现是
 * "页面说能用、实际不给用"——比不显示更糟。
 */
export function ToolsTab({ config }: { config: McpConfig }) {
  return (
    <div className="space-y-2">
      <Matrix config={config} />
      <p className="px-1 text-2xs text-faint-foreground">
        这个工具实际被调用了多少次、慢不慢，看「调用统计」。
      </p>
    </div>
  );
}

function Matrix({ config }: { config: McpConfig }) {
  const [open, setOpen] = useState<string | null>(null);
  const tiers = config.tiers;

  if (config.tools.length === 0) {
    return <Empty title="没有声明任何工具" hint="检查 routes_mcp._SPECS" />;
  }

  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card">
      <table className="w-full border-collapse text-xs">
        <thead>
          <tr className="border-b border-border">
            <th className="px-3 py-2 text-left font-medium text-faint-foreground">
              工具（{config.tools.length}）
            </th>
            {tiers.map((t) => (
              <th key={t.tier_id} className="w-[136px] px-3 py-2 text-center font-medium">
                <div className="text-foreground">{t.label}</div>
                <div className="mono mt-0.5 text-2xs font-normal text-faint-foreground">
                  {t.tool_count} 个工具
                </div>
                {!t.enabled ? (
                  <div className="mt-0.5 text-2xs font-normal text-danger">已停用</div>
                ) : null}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {config.tools.map((tool) => {
            const expanded = open === tool.name;
            return (
              // ★ Fragment 必须带 key：这里是 `.map()` 的返回值，
              // 不带会让 React 在每次档位变化时按位置复用节点（并打 warning）。
              <Fragment key={tool.name}>
                <tr
                  onClick={() => setOpen(expanded ? null : tool.name)}
                  className="cursor-pointer border-b border-border/60 transition-colors hover:bg-accent/60"
                >
                  <td className="px-3 py-1.5">
                    <div className="flex items-center gap-1.5">
                      <ChevronRight
                        className={`h-3 w-3 shrink-0 text-faint-foreground transition-transform ${expanded ? "rotate-90" : ""}`}
                      />
                      <span className="mono shrink-0 text-foreground">{tool.name}</span>
                      <span className="truncate text-2xs text-muted-foreground">{tool.title}</span>
                      {tool.tier_id === null ? (
                        <span className="shrink-0 rounded border border-danger/40 px-1 text-2xs text-danger">
                          未分配
                        </span>
                      ) : null}
                    </div>
                  </td>
                  {tiers.map((t) => {
                    const ok = Boolean(tool.available_in[t.tier_id]);
                    return (
                      <td key={t.tier_id} className="px-3 py-1.5 text-center">
                        {ok ? (
                          <Check className="mx-auto h-3.5 w-3.5 text-success" aria-label="可用" />
                        ) : (
                          <Minus className="mx-auto h-3.5 w-3.5 text-faint-foreground/50" aria-label="不可用" />
                        )}
                      </td>
                    );
                  })}
                </tr>
                {expanded ? (
                  <tr className="border-b border-border/60 bg-panel/60">
                    <td colSpan={tiers.length + 1} className="px-3 py-2">
                      <ToolDetail tool={tool} />
                    </td>
                  </tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      <div className="border-t border-border px-3 py-2 text-2xs text-faint-foreground">
        档位与工具归属来自数据库（<span className="mono">mcp_tiers</span> /{" "}
        <span className="mono">mcp_tool_tiers</span>），改库即生效、不需要重启。
      </div>
    </div>
  );
}

function ToolDetail({ tool }: { tool: McpTool }) {
  return (
    <div className="space-y-2">
      <p className="text-2xs leading-relaxed text-muted-foreground">{tool.description}</p>
      {tool.params.length === 0 ? (
        <p className="text-2xs text-faint-foreground">没有参数。</p>
      ) : (
        <table className="w-full text-2xs">
          <thead>
            <tr className="text-faint-foreground">
              <th className="w-[132px] py-0.5 text-left font-normal">参数</th>
              <th className="w-[72px] py-0.5 text-left font-normal">类型</th>
              <th className="w-[52px] py-0.5 text-left font-normal">必填</th>
              <th className="py-0.5 text-left font-normal">说明</th>
            </tr>
          </thead>
          <tbody>
            {tool.params.map((p) => (
              <tr key={p.name} className="align-top">
                <td className="mono py-0.5 pr-2 text-foreground">{p.name}</td>
                <td className="mono py-0.5 pr-2 text-muted-foreground">
                  {p.enum ? p.enum.join(" | ") : p.type}
                </td>
                <td className="py-0.5 pr-2">
                  {p.required ? (
                    <span className="text-mark">是</span>
                  ) : (
                    <span className="text-faint-foreground">否</span>
                  )}
                </td>
                <td className="py-0.5 leading-relaxed text-muted-foreground">{p.description || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
