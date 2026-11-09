import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Check, Move, Trash2, X } from "lucide-react";

import type { PageRegion, RegionBox, RegionKind } from "@/lib/api/types";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 标注弹框：点完左键就在**点击位置**弹出来，填名字、确认类型，然后单独保存这一块。
 *
 * 为什么不用右侧常驻面板：那个面板会长期占掉 288px（页面被压到 60% 看不清），
 * 而标注是"点一下、填一下、存一下"的短动作 —— 弹框在手指边上，视线不用横跨整屏。
 *
 * 弹框**可以被拖走**：它默认贴住点击处，而点击处往往正好是你要看的那块区域。
 * 拖标题栏移动，夹在预览台内（拖出去就再也抓不回来了）。
 *
 * 取消的语义是"不做这块"：它从来没写过盘，所以取消 = 什么都不发生。
 * 命中已有区域时（同一 selector 已经标过），弹框变成编辑态，多一个删除。
 *
 * ★ 两种外壳，同一份表单（`inline`）：
 *   · 默认（画布上）：`absolute` + 可拖 + 夹在预览台内 —— 它必须贴着点击点。
 *   · `inline`（切块列表下方）：普通块级元素、宽度跟随父容器、不能拖也不夹 ——
 *     那里没有"点击点"可贴，位置就是布局给的。
 *   表单本身只写一遍：改一个字段，两个入口同时生效。早先给列表另写一份编辑框
 *   就是"两处长得像、细节全不一样"的老路。
 */
export function RegionPopover({
  box,
  sel,
  kind,
  members,
  anchor,
  bounds,
  existing,
  saving,
  error,
  inline = false,
  onCancel,
  onSave,
  onDelete,
}: {
  box: RegionBox;
  sel: string;
  kind: RegionKind;
  /** 跨同级元素时成员数（单块不传）。 */
  members?: number;
  /** 点击点在预览台坐标系里的位置（已经乘过 scale）。 */
  anchor: { x: number; y: number };
  /** 预览台尺寸，用来把弹框夹在可视区内。 */
  bounds: { w: number; h: number };
  /**
   * 已存在的块（**页面级真身**）。
   *
   * 用它判断"编辑态 vs 标注态"，并给删除按钮一个 id。名称/类型的初值也从它来
   * —— 而 `box` 的显示值走上面那个 prop：真身里没有"当前框"，框是按快照分的。
   */
  existing?: PageRegion;
  saving?: boolean;
  error?: string | null;
  /** 表单式（放在列表下方）而不是画布上的浮框。 */
  inline?: boolean;
  onCancel: () => void;
  onSave: (v: { name: string; kind: RegionKind }) => void;
  onDelete?: (id: string) => void;
}) {
  const [name, setName] = useState(existing?.name ?? REGION_LABEL[kind]);
  const [pickedKind, setPickedKind] = useState<RegionKind>(existing?.kind ?? kind);
  const inputRef = useRef<HTMLInputElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  // 实际尺寸量出来再夹，否则估算高度会把弹框提前拦住（或让它溢出预览台）
  const [size, setSize] = useState({ w: 268, h: 0 });
  const clamp = (p: { x: number; y: number }) => ({
    x: Math.max(4, Math.min(p.x, Math.max(4, bounds.w - size.w - 4))),
    y: Math.max(4, Math.min(p.y, Math.max(4, bounds.h - size.h - 4))),
  });
  const [pos, setPos] = useState(() => ({
    x: Math.max(4, Math.min(anchor.x + 6, Math.max(4, bounds.w - 268 - 4))),
    y: Math.max(4, Math.min(anchor.y + 6, Math.max(4, bounds.h - 200 - 4))),
  }));
  const dragRef = useRef<{ cx: number; cy: number; x: number; y: number } | null>(null);

  useEffect(() => {
    // ★ 表单式不抢焦点：它是从列表点一下变出来的，抢焦点会把列表滚走、
    //   也让人来不及看清"我正在改哪一块"。
    if (inline) return;
    inputRef.current?.focus();
    inputRef.current?.select();
  }, [inline]);

  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const next = { w: el.offsetWidth, h: el.offsetHeight };
    setSize((prev) => (prev.w === next.w && prev.h === next.h ? prev : next));
  }, [existing, members, error]);

  // 尺寸变了（比如出现错误行）重新夹一次，别把按钮顶出可视区
  useEffect(() => {
    if (inline || !size.h) return;
    setPos((p) => clamp(p));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inline, size.w, size.h, bounds.w, bounds.h]);

  const startDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    if (inline) return;
    if ((e.target as HTMLElement).closest("button,input,select,textarea")) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = { cx: e.clientX, cy: e.clientY, x: pos.x, y: pos.y };
  };

  const moveDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d) return;
    setPos(clamp({ x: d.x + (e.clientX - d.cx), y: d.y + (e.clientY - d.cy) }));
  };

  const endDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    dragRef.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      /* 指针已经没了，忽略 */
    }
  };

  const submit = () => onSave({ name: name.trim() || REGION_LABEL[pickedKind], kind: pickedKind });

  return (
    <div
      ref={boxRef}
      data-tvr-popover="1"
      data-tvr-popover-mode={inline ? "inline" : "float"}
      className={
        inline
          ? "w-full rounded-md border border-border bg-card p-2"
          : "absolute z-20 w-[268px] rounded-md border border-border bg-card p-2 shadow-2xl"
      }
      style={inline ? undefined : { left: pos.x, top: pos.y }}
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
      <div
        className={
          "mb-1.5 flex items-center gap-1.5 " +
          (inline ? "" : "cursor-move touch-none select-none")
        }
        data-tvr-drag={inline ? undefined : "1"}
        title={inline ? undefined : "拖动这里可以移动弹框"}
        onPointerDown={startDrag}
        onPointerMove={moveDrag}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
      >
        {inline ? null : <Move className="h-3 w-3 shrink-0 text-faint-foreground" />}
        <span
          className="h-2 w-2 shrink-0 rounded-sm"
          style={{ background: REGION_COLOR[pickedKind] }}
        />
        <span className="text-2xs font-semibold text-foreground">
          {existing ? (inline ? "修改切块" : "编辑区域") : "标注区域"}
        </span>
        <span className="mono flex-1 truncate text-right text-2xs text-faint-foreground">
          {members && members > 1 ? `${members} 元素 · ` : ""}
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

      {existing && !inline ? (
        <p className="mb-1.5 text-2xs text-faint-foreground">
          拖页面上的框边可改大小，保存后生效
        </p>
      ) : null}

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
