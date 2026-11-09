import { useEffect, useRef } from "react";
import { AlertTriangle, Loader2, Plus, SquareDashed } from "lucide-react";

import type { ArchiveLocator } from "@/lib/api/types";
import { PanelShell, panelRowClass } from "@/components/ui/panel";

/**
 * 「定位列表」——可复用的独立模块。
 *
 * 和 `RegionListPanel` 同一套边界：**只要数据、只报告意图、不假设位置**。
 * 它不知道数据从哪来（归档？跨快照合并？对比视图？），也不导航 ——
 * 点击只 `onSelect`，采集按钮只 `onCollect`。
 *
 * 一条定位的显示重点：**人填的名字** > 文本 > selector。名字为空时用文本/tag
 * 兜底，因为没命名之前 selector 往往长到看不出差别（实测列表 46 条 selector
 * 里前 20 个字符全一样）。
 *
 * ★ 描框（画布上给元素套 outline）的开关放在这里，因为它是"这一列在画布上的
 *   投影"，属于定位列表自己的事。状态不在面板里（`outlineAll` 由调用方持有）：
 *   面板依旧只报告意图。
 */
export function LocatorListPanel({
  locators,
  activeId,
  loading,
  collcting,
  canCollect,
  onSelect,
  onCollect,
  onClose,
  onHover,
  outlineAll,
  onToggleOutlineAll,
  outlineNote,
  title = "定位",
  emptyHint = "这块还没有定位。点上面的「采集」把区域里的元素收集进来。",
}: {
  locators: ArchiveLocator[];
  activeId?: string | null;
  loading?: boolean;
  collcting?: boolean;
  /** 当前需要有"可采集的区域"才显示采集按钮。 */
  canCollect?: boolean;
  onSelect: (locator: ArchiveLocator) => void;
  onCollect?: () => void;
  /** 关闭这个面板（由容器提供；不传就不显示 ×）。 */
  onClose?: () => void;
  /** 悬停某一行（画布连线要跟着这个走）；离开任一行为 null。 */
  onHover?: (id: string | null) => void;
  /** 是否给这块的**全部**定位描框；不传就不显示这个开关。 */
  outlineAll?: boolean;
  onToggleOutlineAll?: () => void;
  /**
   * 描框结果的一句话说明。**必须能说出"没标上几条"** ——
   * 只报"标了 N 条"会让用户以为全都标上了。
   */
  outlineNote?: string | null;
  title?: string;
  emptyHint?: string;
}) {
  const refs = useRef<Map<string, HTMLButtonElement>>(new Map());

  useEffect(() => {
    if (!activeId) return;
    refs.current.get(activeId)?.scrollIntoView({ block: "nearest" });
  }, [activeId]);

  return (
    <PanelShell
      title={title}
      count={locators.length}
      actions={
        <span className="flex shrink-0 items-center gap-0.5" onPointerDown={(e) => e.stopPropagation()}>
          {onToggleOutlineAll ? (
            <button
              type="button"
              data-tv-outline-all={outlineAll ? "1" : "0"}
              onClick={onToggleOutlineAll}
              className={
                "flex items-center gap-0.5 rounded px-1 py-0.5 text-2xs transition-colors " +
                (outlineAll
                  ? "bg-primary/15 text-primary"
                  : "text-faint-foreground hover:bg-accent hover:text-foreground")
              }
              title={
                outlineAll
                  ? "已给全部定位描框。点击改为只描选中的那一条"
                  : "给这块的所有定位在画布上描框（点中的那条换橙色）"
              }
            >
              <SquareDashed className="h-3 w-3" />
              描框
            </button>
          ) : null}
          {onCollect ? (
            <button
              type="button"
              disabled={!canCollect || collcting}
              onClick={onCollect}
              className="flex items-center gap-0.5 rounded px-1 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
              title={
                canCollect
                  ? "采集这块区域里可识别的元素（已有的定位与命名不会被覆盖）"
                  : "先选一块区域"
              }
            >
              {collcting ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Plus className="h-3 w-3" />
              )}
              采集
            </button>
          ) : null}
          {onClose ? (
            <button
              type="button"
              onClick={onClose}
              className="rounded px-1 text-xs leading-none text-faint-foreground hover:bg-accent hover:text-foreground"
              title="关闭这个面板"
            >
              ×
            </button>
          ) : null}
        </span>
      }
    >
      {/* 描框结果：标了几条 / 几条没标上（必须说得出"没标上的"） */}
      {outlineNote ? (
        <div
          data-tv-outline-note="1"
          className="flex items-start gap-1 border-b border-warning/30 bg-warning/10 px-2 py-1 text-[10px] leading-snug text-warning"
        >
          <AlertTriangle className="mt-px h-2.5 w-2.5 shrink-0" />
          <span className="min-w-0 flex-1">{outlineNote}</span>
        </div>
      ) : null}
      <div className="p-1">
        {loading ? (
          <div className="flex items-center justify-center py-6">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-faint-foreground" />
          </div>
        ) : locators.length === 0 ? (
          <p className="px-2 py-3 text-2xs leading-relaxed text-faint-foreground">{emptyHint}</p>
        ) : (
          locators.map((loc) => {
            const active = loc.id === activeId;
            return (
              <button
                key={loc.id}
                ref={(el) => {
                  if (el) refs.current.set(loc.id, el);
                  else refs.current.delete(loc.id);
                }}
                type="button"
                data-tvr-locator={loc.id}
                onClick={() => onSelect(loc)}
                onMouseEnter={() => onHover?.(loc.id)}
                onMouseLeave={() => onHover?.(null)}
                title={loc.selector}
                className={
                  panelRowClass(active, "mb-0.5 items-start") + (loc.enabled ? "" : " opacity-50")
                }
              >
                <span className="mono mt-0.5 shrink-0 rounded bg-accent px-1 text-[10px] text-muted-foreground">
                  {loc.tag || "?"}
                </span>
                <span className="min-w-0 flex-1">
                  <span
                    className={
                      "block truncate " +
                      (loc.name ? "text-foreground" : "italic text-faint-foreground")
                    }
                  >
                    {loc.name || loc.text || loc.selector}
                  </span>
                  <span className="mono block truncate text-[10px] text-faint-foreground">
                    {loc.selector}
                  </span>
                </span>
              </button>
            );
          })
        )}
      </div>
    </PanelShell>
  );
}
