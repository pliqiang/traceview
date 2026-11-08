import { Check, Loader2, Plus, Trash2, X } from "lucide-react";

import type { ArchiveRegion, RegionKind } from "@/lib/api/types";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 右侧「区域」面板：标注态下的编辑面，平时是只读列表。
 *
 * 底部的「保存」是**唯一**写盘入口（打开归档不写盘）。理由：
 * 自动/手动切分都可能改到一半，自动落盘会让"看一眼"变成"改数据"。
 */
export function RegionPanel({
  regions,
  annotating,
  dirty,
  saving,
  loading,
  error,
  selectedId,
  onSelect,
  onRemove,
  onSave,
  onCancel,
  onClear,
  onStartAnnotate,
}: {
  regions: ArchiveRegion[];
  annotating: boolean;
  dirty: boolean;
  saving?: boolean;
  /** 区域还在加载时不允许进标注：此刻的基线和磁盘上的不一致。 */
  loading?: boolean;
  error?: string | null;
  selectedId?: string;
  onSelect?: (id: string) => void;
  onRemove?: (id: string) => void;
  onSave: () => void;
  onCancel: () => void;
  onClear: () => void;
  onStartAnnotate: () => void;
}) {
  return (
    <aside className="flex w-[288px] shrink-0 flex-col border-l border-border bg-card">
      <div className="flex h-9 shrink-0 items-center gap-1.5 border-b border-border px-2">
        <span className="text-2xs font-medium tracking-wider text-faint-foreground uppercase">
          区域
        </span>
        <span className="mono text-2xs text-faint-foreground">{regions.length}</span>
        {annotating ? (
          <span className="rounded bg-primary/15 px-1 text-2xs text-primary">标注中</span>
        ) : null}
        {dirty ? <span className="text-2xs text-warning">未保存</span> : null}
        <span className="flex-1" />
        {!annotating ? (
          <button
            type="button"
            onClick={onStartAnnotate}
            disabled={loading}
            className="flex items-center gap-0.5 rounded px-1.5 py-0.5 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            title="进入标注状态：hover 看红框，点击标注一块"
          >
            <Plus className="h-3 w-3" />
            标注
          </button>
        ) : null}
      </div>

      <div className="scroll min-h-0 flex-1 overflow-auto">
        {regions.length === 0 ? (
          <div className="px-3 py-6">
            <p className="text-2xs leading-relaxed text-muted-foreground">
              还没有区域。
              {annotating ? (
                <>
                  把鼠标移到右边页面上：<span className="text-foreground">红框</span>
                  是即将标注的那一块，<span className="text-foreground">点一下</span>就记下来。
                  点到文字/图标上时按住 <kbd className="mono">Shift</kbd> 再点，会取它外面那层容器。
                </>
              ) : (
                <>点右上角「标注」开始切分。</>
              )}
            </p>
          </div>
        ) : (
          regions.map((region, i) => {
            const color = REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block;
            const active = region.id === selectedId;
            return (
              <div
                key={region.id}
                onClick={() => onSelect?.(region.id)}
                className={
                  "group flex cursor-pointer items-start gap-1.5 border-l-2 py-1 pr-1.5 pl-2 " +
                  (active ? "bg-accent/70" : "hover:bg-accent/40")
                }
                style={{ borderLeftColor: active ? color : "transparent" }}
              >
                <span
                  className="mono mt-0.5 w-4 shrink-0 text-center text-[10px] font-semibold"
                  style={{ background: color, color: "#0b1210" }}
                >
                  {i + 1}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline gap-1">
                    <span className="truncate text-2xs text-foreground">
                      {REGION_LABEL[region.kind as RegionKind] ?? region.kind}
                    </span>
                    <span className="mono shrink-0 text-2xs text-faint-foreground">
                      {region.box.w}×{region.box.h}
                    </span>
                  </div>
                  <div className="mono truncate text-2xs text-faint-foreground" title={region.sel}>
                    {region.sel || region.signature}
                  </div>
                </div>
                {annotating ? (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onRemove?.(region.id);
                    }}
                    className="shrink-0 rounded p-0.5 text-faint-foreground opacity-0 transition-opacity hover:bg-accent hover:text-danger group-hover:opacity-100"
                    title="删掉这块（未保存前不影响归档）"
                  >
                    <Trash2 className="h-3 w-3" />
                  </button>
                ) : null}
              </div>
            );
          })
        )}
      </div>

      {error ? (
        <div className="shrink-0 border-t border-danger/40 bg-danger/10 px-2 py-1 text-2xs text-danger">
          保存失败：{error}
        </div>
      ) : null}

      {annotating ? (
        <div className="flex shrink-0 items-center gap-1.5 border-t border-border px-2 py-2">
          <button
            type="button"
            onClick={onSave}
            disabled={saving || !dirty}
            className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
            title={dirty ? "写入 regions.json" : "没有改动"}
          >
            {saving ? <Loader2 className="h-3 w-3 animate-spin" /> : <Check className="h-3 w-3" />}
            {saving ? "保存中…" : "保存"}
          </button>
          <button
            type="button"
            onClick={onClear}
            className="rounded border border-border px-2 py-1 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground"
            title="清空当前编辑态（不会自动保存）"
          >
            清空
          </button>
          <span className="flex-1" />
          <button
            type="button"
            onClick={onCancel}
            className="rounded px-2 py-1 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
            title={dirty ? "放弃未保存的改动" : "退出标注"}
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      ) : null}
    </aside>
  );
}
