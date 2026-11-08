import { AlertTriangle, KeyRound, Check, Copy, ShieldCheck, ShieldOff, RefreshCw } from "lucide-react";
import { useState } from "react";

import { useRotateMcpToken } from "@/lib/api/hooks";
import type { McpConfig } from "@/lib/api/types";

/**
 * Tab 1：状态与配置。
 *
 * 顺序是刻意的：**状态 → 授权 → 默认身份 → 客户端配置**。
 * 默认身份必须排在客户端配置之前，因为配置片段里写的就是那个 token——
 * 先看见凭据，再复制它。
 *
 * 这一 Tab 的内容是既有实现，本次改动只是把它从长列表里抽出来，
 * 逻辑一行没重写。
 */
export function StatusTab({ config }: { config: McpConfig }) {
  return (
    <div className="space-y-3">
      <Unavailable config={config} />
      <Warnings warnings={config.warnings} />
      <AuthCard config={config} />
      <DefaultIdentityCard config={config} />
      <ClientSnippet config={config} />
    </div>
  );
}

/** 子应用不可用。**不隐藏矩阵**——档位数据在数据库里，与 MCP 能否运行是两件事。 */
function Unavailable({ config }: { config: McpConfig }) {
  if (config.available) return null;
  return (
    <div className="flex gap-2.5 rounded-lg border border-danger/40 bg-danger/10 px-3 py-2.5">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
      <div className="min-w-0">
        <p className="text-xs font-medium text-danger">MCP 端点当前不可用</p>
        <p className="mt-1 text-2xs leading-relaxed text-muted-foreground">{config.reason}</p>
        <p className="mt-1 text-2xs text-faint-foreground">
          这不会影响 trace 解析与「工具与档位」：`/mcp/ai` 仍可用，档位数据也照常显示。
        </p>
      </div>
    </div>
  );
}

/** 配置偏离（工具没分配档位 / 归属失效 / 档位停用）。逐条列，不用汇总数糊过去。 */
function Warnings({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) return null;
  return (
    <div className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2.5">
      <p className="flex items-center gap-1.5 text-xs font-medium text-warning">
        <AlertTriangle className="h-3.5 w-3.5" />
        配置需要注意（{warnings.length} 条）
      </p>
      <ul className="mt-1.5 space-y-1">
        {warnings.map((w) => (
          <li key={w} className="mono text-2xs leading-relaxed text-muted-foreground">
            · {w}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function AuthCard({ config }: { config: McpConfig }) {
  const { auth } = config;
  return (
    <div className="rounded-xl border border-border bg-card p-3">
      <div className="flex items-start gap-2.5">
        {auth.oauth_enabled ? (
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-success" />
        ) : (
          <ShieldOff className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
        )}
        <div className="min-w-0 flex-1">
          <p className="text-xs font-medium text-foreground">
            {auth.oauth_enabled ? "OAuth 已启用" : "当前未启用鉴权"}
          </p>
          <p className="mt-1 text-2xs leading-relaxed text-muted-foreground">
            {auth.oauth_enabled
              ? "客户端首次连接会在浏览器打开本机授权页，你选档位、点同意才拿到 token。token 可撤销，不是你的任何账号密码。"
              : "TRACEVIEW_MCP_OAUTH=false：/mcp 直连即可访问全部工具。仅当服务只绑回环时才是安全的。"}
          </p>
          {auth.oauth_enabled ? (
            <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
              <dt className="text-2xs text-faint-foreground">issuer</dt>
              <dd className="mono truncate text-2xs text-muted-foreground" title={auth.issuer}>
                {auth.issuer}
              </dd>
              <dt className="text-2xs text-faint-foreground">metadata</dt>
              <dd className="mono truncate text-2xs text-muted-foreground" title={auth.metadata_url}>
                {auth.metadata_url}
              </dd>
            </dl>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/**
 * 默认身份：一个不需要走 OAuth 就能直接调的 token。
 *
 * ★ 这个 token 在这里是**明文展示**的 —— 它的用途就是复制到配置里。
 * 与之对照：OAuth 发出去的 token 只存 sha256、从不回显。差别的原因就是
 * "能不能被人类读到"本身就是它存在的理由。
 */
function DefaultIdentityCard({ config }: { config: McpConfig }) {
  const identity = config.default_identity;
  const rotate = useRotateMcpToken();
  const [copied, setCopied] = useState(false);

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* 剪贴板被拒（非 https）时静默：token 就在屏幕上，可手选 */
    }
  };

  return (
    <div className="rounded-xl border border-border bg-card p-3">
      <div className="flex items-center gap-2">
        <KeyRound className="h-4 w-4 shrink-0 text-primary" />
        <p className="flex-1 text-xs font-medium text-foreground">默认身份</p>
        <span className="text-2xs text-faint-foreground">免 OAuth 直接调用，仅建议本机使用</span>
      </div>

      {!identity ? (
        <p className="mt-2 text-2xs text-muted-foreground">
          尚未生成。重启服务会自动创建一条，或调用{" "}
          <span className="mono">POST /api/mcp/default-token</span>。
        </p>
      ) : (
        <>
          <div className="mt-2 flex items-center gap-1.5">
            <code className="mono min-w-0 flex-1 truncate rounded border border-border bg-panel px-2 py-1 text-2xs text-foreground">
              {identity.token}
            </code>
            <button
              type="button"
              onClick={() => void copy(identity.token)}
              className="flex shrink-0 items-center gap-1 rounded border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              {copied ? <Check className="h-3 w-3 text-success" /> : <Copy className="h-3 w-3" />}
              {copied ? "已复制" : "复制"}
            </button>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-faint-foreground">
            <span>
              档位：<span className="text-mark">{identity.tier_label}</span>
            </span>
            <span className="mono">{identity.scopes.join(" ")}</span>
            <span>来源：{identity.source === "env" ? "环境变量" : "数据库"}</span>
          </div>
          {identity.source === "env" ? (
            <p className="mt-2 text-2xs text-warning">
              当前值来自 <span className="mono">TRACEVIEW_MCP_DEFAULT_TOKEN</span>，
              换发会被后端拒绝（改库不生效）。请改环境变量后重启。
            </p>
          ) : (
            <div className="mt-2.5 flex items-center gap-2">
              <button
                type="button"
                onClick={() => rotate.mutate(undefined)}
                disabled={rotate.isPending}
                className="flex items-center gap-1 rounded border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-50"
              >
                {rotate.isPending ? <RefreshCw className="h-3 w-3 animate-spin" /> : null}
                {rotate.isPending ? "换发中…" : "换发新 token"}
              </button>
              <span className="text-2xs text-faint-foreground">旧值立刻失效</span>
            </div>
          )}
          {rotate.error ? (
            <p className="mono mt-2 text-2xs leading-relaxed text-danger">{rotate.error.message}</p>
          ) : null}
        </>
      )}
    </div>
  );
}

/**
 * 客户端配置片段：**两种**接入方式并排给出，因为它们是两个真实的权衡，
 * 不是"一个主一个次"：
 *
 * - 带默认 token：不弹授权页，开箱即用。凭据固定在配置文件里（会跟着文件被
 *   commit / 分享走），档位固定为那一档，不能按客户端区分。
 * - 不带凭据（OAuth）：首次连接打开浏览器选档，每个客户端各自一份可撤销的
 *   token。多一步操作，换来"可撤销"和"按客户端分档"。
 */
function ClientSnippet({ config }: { config: McpConfig }) {
  const [copied, setCopied] = useState<"token" | "oauth" | null>(null);
  const identity = config.default_identity;
  const oauth = config.auth.oauth_enabled;

  const tokenSnippet = JSON.stringify(
    {
      mcpServers: {
        traceview: {
          url: config.endpoint,
          headers: { Authorization: `Bearer ${identity?.token ?? "<默认 token>"}` },
        },
      },
    },
    null,
    2,
  );

  const oauthSnippet = JSON.stringify(
    { mcpServers: { traceview: { url: config.endpoint } } },
    null,
    2,
  );

  const copy = async (which: "token" | "oauth", text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(which);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      /* 允许手动选择 */
    }
  };

  const variants = [
    {
      key: "token" as const,
      title: "带默认 token",
      code: tokenSnippet,
      note: !config.available
        ? "MCP 端点当前不可用，这份配置粘上去也连不通（原因见页面顶部）。"
        : !identity
          ? "还没有默认身份：重启服务会自动生成一条，或调用 POST /api/mcp/default-token。"
          : "不弹授权页，开箱即用。凭据在配置文件里，会被一起 commit / 分享——只建议本机自用。",
      warn: !config.available || !identity,
    },
    {
      key: "oauth" as const,
      title: "OAuth 授权",
      code: oauthSnippet,
      note: !config.available
        ? "MCP 端点当前不可用（原因见页面顶部）。"
        : oauth
          ? "首次连接会在浏览器打开授权页，你选档、点同意。token 可撤销，每个客户端一份。"
          : "当前未启用 OAuth：这份配置能连上，但**没有任何鉴权**，谁都能用全部工具。仅限服务只绑回环时使用。",
      warn: !config.available || !oauth,
    },
  ];

  return (
    <div className="rounded-xl border border-border bg-card p-3">
      <p className="text-xs font-medium text-foreground">客户端配置</p>
      <p className="mt-1 text-2xs leading-relaxed text-faint-foreground">
        两种接入方式二选一，粘进 MCP 客户端的配置文件即可。
      </p>
      <div className="mt-2 grid gap-2 lg:grid-cols-2">
        {variants.map((v) => (
          <div key={v.key} className="flex min-w-0 flex-col rounded-lg border border-border">
            <div className="flex items-center gap-2 border-b border-border px-2 py-1.5">
              <span className="flex-1 truncate text-2xs font-medium text-foreground">{v.title}</span>
              <button
                type="button"
                onClick={() => void copy(v.key, v.code)}
                className="flex shrink-0 items-center gap-1 rounded border border-border px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                {copied === v.key ? <Check className="h-3 w-3 text-success" /> : <Copy className="h-3 w-3" />}
                {copied === v.key ? "已复制" : "复制"}
              </button>
            </div>
            <pre className="scroll mono min-h-0 flex-1 overflow-auto bg-preview p-2 text-2xs leading-relaxed text-muted-foreground">
              {v.code}
            </pre>
            <p
              className={
                "border-t border-border px-2 py-1.5 text-2xs leading-relaxed " +
                (v.warn ? "text-warning" : "text-faint-foreground")
              }
            >
              {v.note}
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}
