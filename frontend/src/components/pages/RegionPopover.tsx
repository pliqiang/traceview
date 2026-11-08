import { useEffect, useRef, useState } from "react";
import { Check, Trash2, X } from "lucide-react";

import type { ArchiveRegion, RegionBox, RegionKind } from "@/lib/api/types";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 标注弹框：点完左键就在**点击位置**弹出来，填名字、确认类型，然后单独保存这一块。
 *
 * 为什么不用右侧常驻面板：那个面板会长期占掉 288px（页面被压到 60% 看不清），
 * 而标注是"点一下、填一下、存一下"的短动作 —— 弹框在手指边上，视线不用横跨整屏。
 *
 * 取消的语义是"不做这块"：它从来没写过盘，所以取消 = 什么都不发生。
 * 命中已有区域时（同一 selector 已经标过），弹框变成编辑态，多一个删除。
 */
export function RegionPopover({
  box,
  sel,
  kind,
  anchor,
  bounds,
  existing,
  saving,
  error,
  onCancel,
  onSave,
  onDelete,
}: {
  box: RegionBox;
  sel: string;
  kind: RegionKind;
  /** 点击点在预览台坐标系里的位置（已经乘过 scale）。 */
  anchor: { x: number; y: number };
  /** 预览台尺寸，用来把弹框夹在可视区内。 */
  bounds: { w: number; h: number };
  existing?: ArchiveRegion;
  saving?: boolean;
  error?: string | null;
  onCancel: () => void;
  onSave: (v: { name: string; kind: RegionKind }) => void;
  onDelete?: (id: string) => void;
}) {
  const [name, setName] = useState(existing?.name ?? REGION_LABEL[kind]);
  const [pickedKind, setPickedKind] = useState<RegionKind>(existing?.kind ?? kind);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);

  // 夹在预览台内：贴右边/底边点开时不能跑出去
  const W = 268;
  const H = existing ? 216 : 200;
  const left = Math.max(4, Math.min(anchor.x + 6, bounds.w - W - 4));
  const top = Math.max(4, Math.min(anchor.y + 6, bounds.h - H - 4));

  const submit = () => onSave({ name: name.trim() || REGION_LABEL[pickedKind], kind: pickedKind });

  return (
    <div
      data-tvr-popover="1"
      className="absolute z-20 w-[268px] rounded-md border border-border bg-card p-2 shadow-2xl"
      style={{ left, top }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          onCancel();
        }
        if (e.key === "Enter") {
          e.stopPropagation();
          submit();
        }
      }}
    >
      <div className="mb-1.5 flex items-center gap-1.5">
        <span
          className="h-2 w-2 rounded-sm"
          style={{ background: REGION_COLOR[pickedKind] }}
        />
        <span className="text-2xs font-semibold text-foreground">
          {existing ? "编辑区域" : "标注区域"}
        </span>
        <span className="mono flex-1 truncate text-right text-2xs text-faint-foreground">
          {box.w}×{box.h}
        </span>
        <button
          type="button"
          onClick={onCancel}
          className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
          title="取消（不标注这一块）"
        >
          <X className="h-3 w-3" />
        </button>
      </div>

      <label className="mb-1 block text-2xs text-faint-foreground">
        名称
        <input
          ref={inputRef}
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="mt-0.5 h-7 w-full rounded border border-input bg-transparent px-1.5 text-2xs text-foreground focus-visible:border-primary"
          placeholder="比如：左侧导航 / 文件列表"
        />
      </label>

      <label className="mb-1 block text-2xs text-faint-foreground">
        类型
        <select
          value={pickedKind}
          onChange={(e) => setPickedKind(e.target.value as RegionKind)}
          className="mt-0.5 h-7 w-full rounded border border-input bg-background px-1 text-2xs text-foreground focus-visible:border-primary"
        >
          {(Object.keys(REGION_LABEL) as RegionKind[]).map((k) => (
            <option key={k} value={k}>
              {REGION_LABEL[k]}
            </option>
          ))}
        </select>
      </label>

      <div className="mono mb-1.5 truncate text-2xs text-faint-foreground" title={sel}>
        {sel}
      </div>

      {error ? <div className="mb-1 text-2xs text-danger">{error}</div> : null}

      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={submit}
          disabled={saving}
          className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
        >
          <Check className="h-3 w-3" />
          {saving ? "保存中…" : "保存"}
        </button>
        {existing && onDelete ? (
          <button
            type="button"
            onClick={() => onDelete(existing.id)}
            disabled={saving}
            className="flex items-center gap-1 rounded border border-border px-2 py-1 text-2xs text-muted-foreground hover:bg-accent hover:text-danger disabled:opacity-40"
          >
            <Trash2 className="h-3 w-3" />
            删除
          </button>
        ) : null}
        <span className="flex-1" />
        <button
          type="button"
          onClick={onCancel}
          className="rounded px-2 py-1 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
        >
          取消
        </button>
      </div>
    </div>
  );
}
