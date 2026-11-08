import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Globe,
  Plus,
  Trash2,
} from "lucide-react";

import { Shell } from "@/components/Shell";
import { Failed, Loading } from "@/components/States";
import { AddSnapshotDialog } from "@/components/pages/AddSnapshotDialog";
import { useCreateArchive, useDeleteArchive, usePageTree } from "@/lib/api/hooks";
import { api } from "@/lib/api/client";
import type { ArchiveManifest, PageHostNode, PagePatternNode } from "@/lib/api/types";
import { num } from "@/lib/format";
import { navigate, useRoute } from "@/lib/router";

/**
 * DOM 页面归档台。
 *
 * ```
 * ┌─ 侧边栏 ─┬─ URL 目录 300px ──┬─ DOM 展示 ────────────────────────┐
 * │ 230px    │ example.com  12   │ [页面 URL]  [新窗口] [删除]        │
 * │ TRACE    │   /dashboard  5   │ ┌───────────────────────────────┐ │
 * │  导入列表│     traceA after@29│ │  归档的静态页（iframe）        │ │
 * │  操作详情│   /users/:id  7   │ │  资源已本地化，删源 trace 仍在 │ │
 * │  DOM 页面│     traceB after@4│ └───────────────────────────────┘ │
 * └──────────┴───────────────────┴───────────────────────────────────┘
 * ```
 *
 * 三个刻意的设计：
 *
 * 1. **树是归档的投影**：节点存在 ⇔ 有归档挂在它下面。没有 `page_registry`
 *    那种"先注册页面再塞内容"的空壳状态（这正是旧系统繁杂的来源之一）。
 * 2. **中间只展示归档页**：不是"临时预览某个 trace 的快照"。要先归档，
 *    再在这里看 —— 这样"看到的东西"和"存下来的东西"永远是同一份。
 * 3. 选中项写 URL（`#/pages?arch=<key>`），刷新/深链/前进后退都成立。
 */
export function Pages() {
  const route = useRoute();
  const selectedKey = route.params.get("arch") ?? "";

  const tree = usePageTree();
  const create = useCreateArchive();
  const remove = useDeleteArchive();

  const [dialogOpen, setDialogOpen] = useState(false);
  const [justCreated, setJustCreated] = useState<string | null>(null);

  // 当前选中的归档 + 它所在的 host/路径（给弹框做"只显示当前页面"）
  const selected = useMemo(() => {
    if (!selectedKey) return null;
    for (const host of tree.data?.hosts ?? []) {
      for (const pattern of host.patterns) {
        const hit = pattern.archives.find((a) => a.archive_key === selectedKey);
        if (hit) return { manifest: hit, host, pattern };
      }
    }
    return null;
  }, [tree.data, selectedKey]);

  return (
    <Shell
      title="DOM 页面"
      subtitle={tree.data ? `${num(tree.data.archive_count)} 个归档` : undefined}
      actions={
        <button
          type="button"
          onClick={() => setDialogOpen(true)}
          className="flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="从任意 trace 选一屏快照，完全物化后归档到它所属的 URL 下"
        >
          <Plus className="h-3.5 w-3.5" />
          添加 DOM 页面
        </button>
      }
    >
      <div className="flex min-h-0 flex-1">
        <aside className="flex w-[300px] shrink-0 flex-col border-r border-border">
          <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2">
            <span className="text-2xs font-medium tracking-wider text-faint-foreground uppercase">
              URL 目录
            </span>
            <span className="mono text-2xs text-faint-foreground">
              {tree.data?.hosts.length ?? 0}
            </span>
          </div>

          <div className="scroll min-h-0 flex-1 overflow-auto">
            {tree.isLoading ? <Loading what="读取归档…" /> : null}
            {tree.error ? <Failed error={tree.error} /> : null}
            {tree.data && tree.data.hosts.length === 0 ? (
              <div className="px-3 py-6">
                <p className="text-2xs leading-relaxed text-muted-foreground">
                  还没有归档。点右上角「添加 DOM 页面」，从任意 trace 选一屏快照 ——
                  它会被完全物化（HTML + 引用到的资源），并按页面 URL 归到这里的目录树。
                </p>
              </div>
            ) : null}

            {(tree.data?.hosts ?? []).map((host) => (
              <HostNode
                key={host.host || "__unknown__"}
                host={host}
                selectedKey={selectedKey}
              />
            ))}
          </div>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col bg-preview">
          {selected ? (
            <>
              <div className="flex h-9 shrink-0 items-center gap-2 border-b border-border bg-card px-3">
                <Globe className="h-3.5 w-3.5 shrink-0 text-faint-foreground" />
                <span
                  className="mono min-w-0 flex-1 truncate text-2xs text-foreground"
                  title={selected.manifest.page_url}
                >
                  {selected.manifest.page_url ||
                    `${selected.host.host}${selected.pattern.path_pattern}`}
                </span>
                <span className="mono shrink-0 text-2xs text-faint-foreground">
                  {selected.manifest.source_phase}@{selected.manifest.source_seq}
                </span>
                <span className="shrink-0 text-2xs text-faint-foreground">
                  {num(selected.manifest.element_count)} 元素
                </span>
                {selected.manifest.missing_resource_count > 0 ? (
                  <span
                    className="shrink-0 rounded bg-warning/15 px-1 text-2xs text-warning"
                    title={`${selected.manifest.missing_resource_count} 个被引用的资源在源 zip 里没有字节：${selected.manifest.missing_resources
                      .slice(0, 5)
                      .join(", ")}`}
                  >
                    缺 {selected.manifest.missing_resource_count} 资源
                  </span>
                ) : null}
                <a
                  href={api.archivePageUrl(selected.manifest.archive_key)}
                  target="_blank"
                  rel="noreferrer"
                  className="flex shrink-0 items-center gap-0.5 rounded px-1.5 py-0.5 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
                  title="在新窗口打开归档页面"
                >
                  新窗口 <ExternalLink className="h-2.5 w-2.5" />
                </a>
                <button
                  type="button"
                  onClick={() => {
                    const key = selected.manifest.archive_key;
                    if (!confirm(`删除归档 ${key}？（不影响源 trace）`)) return;
                    remove.mutate(key, {
                      onSuccess: () => navigate("/pages"),
                    });
                  }}
                  className="shrink-0 rounded p-1 text-faint-foreground hover:bg-accent hover:text-danger"
                  title="删除这个归档（不影响源 trace）"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </div>

              <div className="min-h-0 flex-1 overflow-hidden p-3">
                <iframe
                  key={selected.manifest.archive_key}
                  src={api.archivePageUrl(selected.manifest.archive_key)}
                  title="归档页面"
                  sandbox="allow-same-origin allow-scripts"
                  className="h-full w-full rounded border border-border-strong/40 bg-white shadow-lg"
                />
              </div>

              <div className="flex h-7 shrink-0 items-center gap-3 border-t border-border bg-card px-3 text-2xs text-faint-foreground">
                <span className="mono" title={selected.manifest.source_trace_key}>
                  源 {selected.manifest.source_original_name || selected.manifest.source_trace_key.slice(0, 12)}
                </span>
                <span>
                  {selected.manifest.resource_count}/{selected.manifest.resource_total} 资源
                </span>
                <span>{Math.round(selected.manifest.html_bytes / 1024)} KB</span>
                <span className="mono">{selected.manifest.archive_key}</span>
                <span className="flex-1" />
                <span>渲染器 {selected.manifest.render_version}</span>
                <span>{selected.manifest.created_at}</span>
              </div>
            </>
          ) : (
            <div className="grid min-h-0 flex-1 place-items-center px-8">
              <div className="max-w-[46ch] space-y-1 text-center">
                <p className="text-xs font-medium text-foreground">左侧选一个归档页面</p>
                <p className="text-2xs leading-relaxed text-muted-foreground">
                  归档是**完全物化**的独立副本：删掉源 trace 之后，这里的页面、
                  图片与元素数据仍然可读。
                </p>
              </div>
            </div>
          )}
        </div>
      </div>

      <AddSnapshotDialog
        open={dialogOpen}
        onClose={() => setDialogOpen(false)}
        busy={create.isPending}
        pageHint={
          selected
            ? { host: selected.host.host, pathPattern: selected.pattern.path_pattern }
            : null
        }
        onConfirm={(v) => {
          create.mutate(
            {
              id: v.traceId,
              body: {
                // 显式 frame+seq：避免后端在相位缺失时退回"该帧最后一个 after"
                frame_id: v.frameId,
                seq: v.seq,
                action_key: v.actionKey,
                phase: v.phase as never,
              },
            },
            {
              onSuccess: (m) => {
                setDialogOpen(false);
                setJustCreated(m.archive_key);
                navigate(`/pages?arch=${m.archive_key}`);
              },
            },
          );
        }}
      />

      {create.error ? (
        <div className="shrink-0 border-t border-danger/40 bg-danger/10 px-3 py-1.5 text-2xs text-danger">
          归档失败：{(create.error as Error).message}
        </div>
      ) : null}
      {justCreated ? null : null}
    </Shell>
  );
}

// ---------------------------------------------------------------------------
// 树节点
// ---------------------------------------------------------------------------

function HostNode({ host, selectedKey }: { host: PageHostNode; selectedKey: string }) {
  const [open, setOpen] = useState(true);
  return (
    <div className="border-b hairline">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-1.5 px-2 py-1.5 text-left hover:bg-accent/50"
      >
        {open ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-faint-foreground" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-faint-foreground" />
        )}
        <Globe className="h-3 w-3 shrink-0 text-primary/80" />
        <span className="mono min-w-0 flex-1 truncate text-2xs font-medium text-foreground">
          {host.host || "（无 URL）"}
        </span>
        <span className="mono shrink-0 text-2xs text-faint-foreground">{host.archive_count}</span>
      </button>
      {open
        ? host.patterns.map((p) => (
            <PatternNode
              key={`${host.host}${p.path_pattern}`}
              pattern={p}
              selectedKey={selectedKey}
            />
          ))
        : null}
    </div>
  );
}

function PatternNode({
  pattern,
  selectedKey,
}: {
  pattern: PagePatternNode;
  selectedKey: string;
}) {
  const [open, setOpen] = useState(true);
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-1.5 py-1 pr-2 pl-6 text-left hover:bg-accent/50"
      >
        {open ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-faint-foreground" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-faint-foreground" />
        )}
        <span className="mono min-w-0 flex-1 truncate text-2xs text-muted-foreground">
          {pattern.path_pattern}
        </span>
        <span className="mono shrink-0 text-2xs text-faint-foreground">
          {pattern.archive_count}
        </span>
      </button>
      {open
        ? pattern.archives.map((a) => (
            <ArchiveRow key={a.archive_key} archive={a} active={a.archive_key === selectedKey} />
          ))
        : null}
    </div>
  );
}

function ArchiveRow({ archive, active }: { archive: ArchiveManifest; active: boolean }) {
  const ref = useRef<HTMLButtonElement>(null);

  // 归档追加在树的末尾（升序），刚归档的那一屏常常落在可视区之外 ——
  // 归档完刷新出来却"没看见"，人会以为没成功。选中即滚进视野。
  useEffect(() => {
    if (active) ref.current?.scrollIntoView({ block: "nearest" });
  }, [active]);

  return (
    <button
      ref={ref}
      type="button"
      onClick={() => navigate(`/pages?arch=${archive.archive_key}`)}
      title={`${archive.label}\n${archive.source_trace_key}`}
      className={
        "flex w-full items-start gap-1.5 border-l-2 py-1 pr-2 pl-9 text-left transition-colors " +
        (active
          ? "border-l-primary bg-primary/10"
          : "border-l-transparent hover:bg-accent/50")
      }
    >
      <span className="min-w-0 flex-1">
        <span className="block truncate text-2xs text-foreground">{archive.label}</span>
        <span className="mono block truncate text-2xs text-faint-foreground">
          {archive.source_phase}@{archive.source_seq} · {archive.element_count} 元素
          {archive.missing_resource_count > 0 ? ` · 缺 ${archive.missing_resource_count}` : ""}
        </span>
      </span>
    </button>
  );
}
