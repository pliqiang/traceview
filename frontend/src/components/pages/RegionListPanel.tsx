import { useEffect, useRef, type ReactNode } from "react";
import { ExternalLink, Loader2, Pencil } from "lucide-react";

import type { ArchiveRegion, RegionKind } from "@/lib/api/types";
import { PanelShell } from "@/components/ui/panel";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 「区域列表」——可复用的独立模块。
 *
 * 独立的三条边界（这是"复用到别处"的前提）：
 *
 * 1. **只要数据，不要查询**：`regions` 由调用方传进来。面板不认识
 *    `useArchiveRegions`，所以放进弹框、抽屉、并排对比、浮动面板都能用。
 * 2. **只报告意图**：点击 → `onSelect`，眼睛 → `onFocus`。它不导航、不改 URL。
 * 3. **不假设位置**：面板本身 `h-full` 撑满父容器，宽高由调用方定。
 *    需要浮动时套 `MovablePanel`，这里一行不用改。
 *
 * 视觉来自 `ui/panel.tsx` 的 `PanelShell` / `panelRowClass`：三个面板共用同一套
 * 行样式，改一次全都变。
 */
export function RegionListPanel({
  regions,
  activeId,
  loading,
  onSelect,
  onFocus,
  onEdit,
  editingId,
  footer,
  focusLabel = "单独查看这一块",
  emptyHint = "还没有区域。点「标注」后在页面上点选或拖框。",
  title = "区域",
}: {
  regions: ArchiveRegion[];
  activeId?: string | null;
  loading?: boolean;
  onSelect: (region: ArchiveRegion) => void;
  onFocus?: (region: ArchiveRegion) => void;
  /** 传了才在每行显示一支铅笔：修改这一块的名称/类型。 */
  onEdit?: (region: ArchiveRegion) => void;
  /**
   * 正在编辑的那一块（表单在 `footer` 里）。
   *
   * ★ 必须有：表单在列表**下方**，和行隔了一段距离。不高亮的话，
   *   "我正在改的到底是哪一块"要靠回忆点过哪一行。
   */
  editingId?: string | null;
  /**
   * 紧接在**最后一行之后**的内容（编辑表单）。
   *
   * ★ 不放进滚动区的底部，而是跟着列表末尾走：切块列有 900px 高、而块常常
   *   只有五六行 —— 钉在列底部的表单会离它要改的那一行 700px 远，看起来像
   *   "点了铅笔什么也没出现"。挨着列表末尾，"在列表下方"才是字面意思。
   *   它仍然随内容一起滚动，这是对的：表单属于那块列表，不属于窗口。
   */
  footer?: ReactNode;
  focusLabel?: string;
  emptyHint?: string;
  title?: string;
}) {
  const refs = useRef<Map<string, HTMLButtonElement>>(new Map());

  // 选中项滚进视野：块多了以后"选中的那块在下面看不见"很常见
  useEffect(() => {
    if (!activeId) return;
    refs.current.get(activeId)?.scrollIntoView({ block: "nearest" });
  }, [activeId]);

  return (
    <PanelShell title={title} count={regions.length}>
      <div className="p-1">
        {loading ? (
          <div className="flex items-center justify-center py-6">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-faint-foreground" />
          </div>
        ) : regions.length === 0 ? (
          <p className="px-2 py-3 text-2xs leading-relaxed text-faint-foreground">{emptyHint}</p>
        ) : (
          regions.map((region, i) => {
            const color = REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block;
            const active = region.id === activeId;
            const editing = region.id === editingId;
            const members = region.members && region.members.length > 1 ? region.members.length : 0;
            return (
              <div
                key={region.id}
                className={
                  "group flex items-center gap-0.5 rounded transition-colors " +
                  (editing
                    ? "bg-primary/15 ring-1 ring-primary/50"
                    : active
                      ? "bg-primary/15"
                      : "hover:bg-accent")
                }
              >
                <button
                  ref={(el) => {
                    if (el) refs.current.set(region.id, el);
                    else refs.current.delete(region.id);
                  }}
                  type="button"
                  data-tvr-regionrow={region.id}
                  data-tvr-regionrow-editing={editing ? "1" : "0"}
                  onClick={() => onSelect(region)}
                  title={`${region.box.w}×${region.box.h} · ${region.sel}`}
                  className="flex min-w-0 flex-1 items-center gap-1.5 px-1 py-1 text-left text-2xs"
                >
                  <span
                    className="mono w-4 shrink-0 rounded-sm text-center text-[10px] font-semibold"
                    style={{ background: color, color: "#0b1210" }}
                  >
                    {i + 1}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-foreground">
                    {region.name || REGION_LABEL[region.kind as RegionKind]}
                  </span>
                  <span className="shrink-0 text-2xs text-faint-foreground">
                    {members ? `${members} 元素` : REGION_LABEL[region.kind as RegionKind]}
                  </span>
                </button>
                {onEdit ? (
                  <button
                    type="button"
                    data-tvr-regionedit={region.id}
                    onClick={() => onEdit(region)}
                    /*
                      ★ 常显（低透明度），不是 hover 才出现。旁边那枚"单独查看"
                        是 hover 出现的旧控件，但铅笔是**改数据**的唯一入口 ——
                        藏起来等于"这个功能只有知道它存在的人能用"。
                    */
                    className={
                      "shrink-0 rounded p-0.5 transition-colors hover:bg-accent hover:text-foreground " +
                      (editing
                        ? "text-primary"
                        : "text-faint-foreground opacity-60 group-hover:opacity-100")
                    }
                    title="修改这一块的名称 / 类型"
                  >
                    <Pencil className="h-3 w-3" />
                  </button>
                ) : null}
                {onFocus ? (
                  <button
                    type="button"
                    onClick={() => onFocus(region)}
                    className="shrink-0 rounded p-0.5 text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-foreground focus-visible:opacity-100"
                    title={focusLabel}
                  >
                    <ExternalLink className="h-3 w-3" />
                  </button>
                ) : null}
              </div>
            );
          })
        )}
        {footer ? (
          <div data-tv-panel-foot="1" className="pt-1">
            {footer}
          </div>
        ) : null}
      </div>
    </PanelShell>
  );
}
