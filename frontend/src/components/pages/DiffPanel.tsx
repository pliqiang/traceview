import { AlertTriangle, ArrowRight, ImageOff, Loader2 } from "lucide-react";

import type { DiffBlock, DiffStatus, PageDiff } from "@/lib/api/types";
import { PanelShell } from "@/components/ui/panel";

/**
 * 「跨快照对比」——同一页面的两份快照，逐块列出变了什么。
 *
 * ★ 只做**块级**，而且把"做不了元素级"写在界面上（`limits`）。
 *   理由在 `services_diff` 里：标注的 selector 与冻结视图的 `sel` 是两套写法
 *   （真实页面 75 条标注命中 0 条），且冻结视图不含元素几何 —— 按相对位置配对
 *   也无从算起。不写出来的话，人会自己解释"为什么没看到元素变化"，
 *   而那个解释一定是错的。
 *
 * ★ `one_side` 不许显示成"新增/删除"。块是页面级的：它在两份快照里都存在，
 *   只是这一屏没标过框。叫成"新增一块"等于编了一个不存在的历史。
 *
 * 和另外三个面板同一套边界：只要数据、只报告意图、不假设位置。
 */
export function DiffPanel({
  diff,
  loading,
  error,
  leftLabel,
  rightLabel,
  activeId,
  onSelect,
  title = "对比",
}: {
  diff?: PageDiff;
  loading?: boolean;
  error?: unknown;
  leftLabel: string;
  rightLabel: string;
  activeId?: string | null;
  onSelect?: (block: DiffBlock) => void;
  title?: string;
}) {
  const blocks = diff?.blocks ?? [];
  const summary = diff?.summary;

  return (
    <PanelShell title={title} count={summary?.changed ?? 0}>
      {/* 头：谁 vs 谁。方向写死在这里 —— 看反了 delta 符号全错且不会报错 */}
      <div className="flex items-center gap-1 border-b border-border px-2 py-1 text-[10px] text-faint-foreground">
        <span className="mono min-w-0 flex-1 truncate" title={leftLabel}>
          {leftLabel || "基准"}
        </span>
        <ArrowRight className="h-2.5 w-2.5 shrink-0" />
        <span className="mono min-w-0 flex-1 truncate text-right" title={rightLabel}>
          {rightLabel || "现在"}
        </span>
      </div>

      {error ? (
        <div className="m-1 flex items-start gap-1 rounded border border-danger/40 bg-danger/10 p-1 text-[10px] text-danger">
          <AlertTriangle className="mt-px h-2.5 w-2.5 shrink-0" />
          <span className="min-w-0 flex-1">{(error as Error).message}</span>
        </div>
      ) : null}

      <div className="p-1">
        {loading ? (
          <div className="flex items-center justify-center py-6">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-faint-foreground" />
          </div>
        ) : blocks.length === 0 ? (
          <p className="px-2 py-3 text-2xs leading-relaxed text-faint-foreground">
            选两屏快照来对比。块的口径是这一页的块，几何按快照分记。
          </p>
        ) : (
          blocks.map((b) => (
            <DiffRow key={b.id} block={b} active={b.id === activeId} onSelect={onSelect} />
          ))
        )}
      </div>

      {/*
        ★ 做不了的事逐条列出来，默认**展开**而不是折叠。
          折叠按钮的点击率约等于 0，而这一段的读者是"正在判断这块页面有没有变"
          的人 —— 他此刻不知道元素级没算，就需要现在知道。
      */}
      {diff?.limits?.length ? (
        <div
          data-tv-diff-limits="1"
          className="border-t border-border bg-accent/30 px-2 py-1 text-[10px] leading-snug text-muted-foreground"
        >
          <div className="mb-0.5 font-medium text-foreground">这份对比做不到的</div>
          <ul className="list-disc space-y-0.5 pl-3">
            {diff.limits.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </PanelShell>
  );
}

/** 状态 → 文案与配色。`same` 用弱化色：它是"没事"的那一类。 */
const STATUS: Record<DiffStatus, { label: string; cls: string }> = {
  same: { label: "没变", cls: "text-faint-foreground" },
  moved: { label: "位移", cls: "text-warning" },
  resized: { label: "缩放", cls: "text-warning" },
  "moved+resized": { label: "位移+缩放", cls: "text-warning" },
  one_side: { label: "这一屏无框", cls: "text-muted-foreground" },
  no_geometry: { label: "两屏都无框", cls: "text-faint-foreground" },
};

function signed(v: number): string {
  return v > 0 ? `+${v}` : String(v);
}

function DiffRow({
  block,
  active,
  onSelect,
}: {
  block: DiffBlock;
  active: boolean;
  onSelect?: (block: DiffBlock) => void;
}) {
  const meta = STATUS[block.status] ?? STATUS.same;
  const d = block.delta;
  return (
    <button
      type="button"
      data-tvr-diffrow={block.id}
      data-tvr-diffstatus={block.status}
      onClick={() => onSelect?.(block)}
      title={`${block.signature}\n左 ${block.left ? `${block.left.w}×${block.left.h} @${block.left.x},${block.left.y}` : "无框"}  ·  右 ${block.right ? `${block.right.w}×${block.right.h} @${block.right.x},${block.right.y}` : "无框"}`}
      className={
        "mb-0.5 flex w-full items-start gap-1.5 rounded px-1 py-1 text-left text-2xs transition-colors " +
        (active ? "bg-primary/15" : "hover:bg-accent")
      }
    >
      <span className="min-w-0 flex-1">
        <span className="block truncate text-foreground">
          {block.name || block.signature}
        </span>
        <span className="mono block truncate text-[10px] text-faint-foreground">
          {d
            ? `Δx ${signed(d.dx)} · Δy ${signed(d.dy)} · Δw ${signed(d.dw)} · Δh ${signed(d.dh)}`
            : block.status === "one_side"
              ? block.left
                ? "只在基准那屏有框"
                : "只在现在那屏有框"
              : "两屏都没有几何"}
        </span>
      </span>
      {/* 有没有截图也要说：没截图时点开是空的，人会以为坏了 */}
      {block.left_shot || block.right_shot ? null : (
        <ImageOff className="mt-0.5 h-2.5 w-2.5 shrink-0 text-faint-foreground" />
      )}
      <span className={"shrink-0 text-[10px] " + meta.cls}>{meta.label}</span>
    </button>
  );
}
