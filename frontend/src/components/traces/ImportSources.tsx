import { useState } from "react";
import { Download, FolderInput, Loader2 } from "lucide-react";

import { useImportPath, useImportUrl } from "@/lib/api/hooks";

/**
 * 另外两种导入来源：服务器本地路径 与 远端 URL。
 *
 * 为什么需要（而不是"只留上传按钮"）:
 * - **本地路径**：CI 里 trace 已经在 agent 磁盘上（Jenkins workspace）。
 *   再让 CI 把它塞进 multipart 是纯浪费 —— 几十 MB 要过一遍内存编码。
 *   需要后端配 `TRACEVIEW_IMPORT_ROOT` 白名单，否则报"未启用"。
 * - **URL**：trace 归档在 Jenkins artifacts / S3 上，直接给地址最省事。
 *
 * 刻意做成**默认折叠**的一条：它们是少数场景（CI/自动化），
 * 而浏览器拖拽才是 99% 的用法。把它常驻展开会把首屏变成一张表单。
 */
export function ImportSources() {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"path" | "url">("url");
  const [value, setValue] = useState("");
  const [name, setName] = useState("");

  const byPath = useImportPath();
  const byUrl = useImportUrl();
  const busy = byPath.isPending || byUrl.isPending;
  const error = byPath.error ?? byUrl.error;
  const done = byPath.data ?? byUrl.data;

  const submit = () => {
    const trimmed = value.trim();
    if (!trimmed || busy) return;
    if (mode === "path") byPath.mutate({ path: trimmed, originalName: name.trim() });
    else byUrl.mutate({ url: trimmed, originalName: name.trim() });
  };

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="flex items-center gap-1.5 self-start rounded-md border border-border px-2.5 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
      >
        <Download className="h-3 w-3" />
        从本地路径 / URL 导入（CI）
      </button>
    );
  }

  return (
    <div className="rounded-xl border border-border bg-card p-3">
      <div className="flex items-center gap-2">
        <FolderInput className="h-3.5 w-3.5 shrink-0 text-primary" />
        <p className="flex-1 text-xs font-medium text-foreground">从其它来源导入</p>
        <div className="flex rounded-md border border-border p-0.5">
          {(
            [
              ["url", "远端 URL"],
              ["path", "服务器路径"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setMode(key)}
              className={
                "rounded px-2 py-0.5 text-2xs transition-colors " +
                (mode === key
                  ? "bg-raised text-foreground"
                  : "text-muted-foreground hover:text-foreground")
              }
            >
              {label}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => setOpen(false)}
          className="rounded px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:text-foreground"
        >
          收起
        </button>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") submit();
          }}
          placeholder={
            mode === "url"
              ? "http://ci.example/job/42/artifact/trace.zip"
              : "/var/jenkins/workspace/app/test-results/trace.zip"
          }
          className="mono min-w-[280px] flex-1 rounded border border-border bg-panel px-2 py-1 text-2xs text-foreground placeholder:text-faint-foreground/60 focus:border-primary focus:outline-none"
        />
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="显示名（可选）"
          className="w-[136px] rounded border border-border bg-panel px-2 py-1 text-2xs text-foreground placeholder:text-faint-foreground/60 focus:border-primary focus:outline-none"
        />
        <button
          type="button"
          onClick={submit}
          disabled={busy || !value.trim()}
          className="flex items-center gap-1 rounded border border-border px-2.5 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40"
        >
          {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" />}
          {busy ? "解析中…" : "导入"}
        </button>
      </div>

      <p className="mt-1.5 text-2xs leading-relaxed text-faint-foreground">
        {mode === "url"
          ? "只支持 http/https。同一份文件重复导入是幂等的（按 sha256 认）。"
          : "路径必须位于后端 TRACEVIEW_IMPORT_ROOT 指定的目录内；未配置时该来源不可用。"}
      </p>

      {error ? (
        <p className="mono mt-1.5 text-2xs leading-relaxed text-danger">{error.message}</p>
      ) : null}
      {done ? (
        <p className="mt-1.5 text-2xs text-success">
          已导入：{done.original_name}（trace #{done.trace_id} · {done.action_count} 个 action）
        </p>
      ) : null}
    </div>
  );
}
