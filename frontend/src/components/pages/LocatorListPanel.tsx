import { useEffect, useRef } from "react";
import { AlertTriangle, Loader2, Plus, SquareDashed } from "lucide-react";

import type { PageElement } from "@/lib/api/types";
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
  pending,
  saving,
  onSelect,
  onCollect,
  onPendingName,
  onSave,
  onClose,
  outlineAll,
  onToggleOutlineAll,
  outlineNote,
  orphanCount = 0,
  orphanHint,
  title = "定位",
  emptyHint = "这块还没有定位。点上面的「采集」把区域里的元素收集进来。",
}: {
  locators: PageElement[];
  activeId?: string | null;
  loading?: boolean;
  collcting?: boolean;
  /** 当前需要有"可采集的区域"才显示采集按钮。 */
  canCollect?: boolean;
  /**
   * 采集草稿（**没落盘，只在内存里**）。只有填了名字的会被提交。
   */
  pending?: { selector: string; tag: string; name: string }[];
  saving?: boolean;
  onSelect: (locator: PageElement) => void;
  onCollect?: () => void;
  /** 给草稿第 i 条起名（只有起了名的才会被保存）。 */
  onPendingName?: (index: number, name: string) => void;
  /** 提交草稿里**填了名字**的那部分。 */
  onSave?: () => void;
  /** 关闭这个面板（由容器提供；不传就不显示 ×）。 */
  onClose?: () => void;
  /** 是否给这块的**全部**定位描框；不传就不显示这个开关。 */
  outlineAll?: boolean;
  onToggleOutlineAll?: () => void;
  /**
   * 描框结果的一句话说明。**必须能说出"没标上几条"** ——
   * 只报"标了 N 条"会让用户以为全都标上了。
   */
  outlineNote?: string | null;
  /**
   * 这一页**失去容器**的标注条数（原切块被删）。
   *
   * ★ 为什么要在这里说：标注是页面级的，删掉一块并不会删掉它的标注。
   *   不说的话那些标注就"消失了" —— 它们还在文件里，但界面上没有任何入口。
   */
  orphanCount?: number;
  orphanHint?: string;
  title?: string;
  emptyHint?: string;
}) {
  const refs = useRef<Map<string, HTMLButtonElement>>(new Map());

  /** 草稿里**填了名字**的条数 —— 只有这些会被保存。 */
  const draft = pending ?? [];
  const namedCount = draft.filter((p) => p.name.trim()).length;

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
          {onSave && namedCount > 0 ? (
            <button
              type="button"
              data-tv-collect-save="1"
              disabled={saving}
              onClick={onSave}
              className="flex items-center gap-0.5 rounded bg-primary/15 px-1.5 py-0.5 text-2xs font-medium text-primary transition-colors hover:bg-primary/25 disabled:opacity-50"
              title={`保存这 ${namedCount} 条填了名字的标注（没填名字的丢弃）`}
            >
              {saving ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
              保存 {namedCount}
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
      {/* 失去容器的标注：不在这块里，但也没被删 —— 必须让人知道它们存在 */}
      {orphanCount > 0 ? (
        <div
          data-tv-orphan-count={orphanCount}
          className="flex items-start gap-1 border-b border-border bg-accent/40 px-2 py-1 text-[10px] leading-snug text-muted-foreground"
        >
          <span className="min-w-0 flex-1">
            这一页另有 <span className="font-semibold text-foreground">{orphanCount}</span>{" "}
            条失去容器的标注
            {orphanHint ? <span className="text-faint-foreground"> · {orphanHint}</span> : null}
          </span>
        </div>
      ) : null}
      <div className="p-1">
        {/*
          ★ 采集草稿区：**采集不落盘**。

            点「采集」只是把这一屏的能量到的元素放进内存（`pending`），
            它们没有 id、不编号、不参与选中 —— 因为还没写进 `locators.json`。

            ★ 只有**填了名字的**才会被保存（「保存」按钮只提交这些）。
              理由：没名字的条目等于"我点过一次采集按钮"，它既不表达判断、
              也不带意图。真实数据已经吃过这个亏 —— 75 条标注 name 全空，
              没人知道当初为什么要它们。所以默认不写入，写就要有理由。
        */}
        {draft.length > 0 ? (
          <div
            data-tv-collect-pending={draft.length}
            className="mb-1 rounded border border-dashed border-primary/40 bg-primary/5 p-1"
          >
            <div className="mb-1 px-1 text-[10px] leading-snug text-primary">
              采集到 {draft.length} 个元素（<span className="font-semibold">还没保存</span>）。
              填了名字的才会写入；其余点「保存」即丢弃。
            </div>
            {draft.map((item, i) => (
              <div key={item.selector} className="mb-0.5 flex items-center gap-1 px-1">
                <span className="mono shrink-0 rounded bg-accent px-1 text-[10px] leading-4 text-muted-foreground">
                  {item.tag || "?"}
                </span>
                <input
                  data-tv-collect-name={i}
                  value={item.name}
                  onChange={(e) => onPendingName?.(i, e.target.value)}
                  placeholder="起个名字才会保存"
                  className="min-w-0 flex-1 rounded border border-border bg-card px-1 py-0.5 text-[10px] leading-4 text-foreground placeholder:italic placeholder:text-faint-foreground focus:border-primary focus:outline-none"
                />
              </div>
            ))}
          </div>
        ) : null}
        {loading ? (
          <div className="flex items-center justify-center py-6">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-faint-foreground" />
          </div>
        ) : locators.length === 0 ? (
          <p className="px-2 py-3 text-2xs leading-relaxed text-faint-foreground">{emptyHint}</p>
        ) : (
          locators.map((loc, i) => {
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
                title={loc.selector}
                className={
                  panelRowClass(active, "mb-0.5 items-start") + (loc.enabled ? "" : " opacity-50")
                }
              >
                {/*
                  ★ 序号：和画布上描框里的编号**同一个数字**。
                    连线去掉之后，这是"框 ↔ 行"唯一的对应关系，所以它必须在
                    两处都出现、且永远是同一个值 —— 都取自这里的 `i + 1`
                    （`LocatorOutline` 用同一份列表算编号），不各算一套。
                    停用项仍然标号（框还在，只是虚线），数字变淡。
                  ★ 固定宽度 + 等宽数字 + 居中：这个面板只有 236~260px 宽，
                    序号到两位数时若按内容撑开，会**把右边整列文字往右推**——
                    滚到第 10 行时上面的行和下面的行左边缘就对不齐了。
                */}
                <span
                  data-tvr-locnum={loc.id}
                  className={
                    "mono mt-0.5 flex h-4 w-5 shrink-0 items-center justify-center " +
                    "rounded-sm text-[10px] font-semibold tabular-nums " +
                    (active
                      ? "bg-primary text-primary-foreground"
                      : loc.enabled
                        ? "bg-accent text-muted-foreground"
                        : "bg-accent/50 text-faint-foreground")
                  }
                >
                  {i + 1}
                </span>
                {/*
                  其余内容占第二列：**永远两行** —— 第一行 tag + 名字/文本，
                  第二行 selector。

                  ★ 第二行**无条件显示**，行高才恒定。试过"没命名就不重复显示
                    selector"，结果行高在 26px 和 42px 之间交替（实测前 12 行正好
                    26/42/26/42…），列表滚起来每行都在跳，视线跟不上 ——
                    而列表的价值就是"能一条条扫下去"。
                  ★ 但也不能因此把 selector 摆两遍（第一行退化成 selector、第二行
                    再来一遍）：那看起来像 bug。没名字也没文本时第一行放「未命名」，
                    selector 仍然只在第二行出现一次。
                */}
                <span className="min-w-0 flex-1">
                  <span className="flex items-baseline gap-1">
                    <span className="mono shrink-0 rounded bg-accent px-1 text-[10px] leading-4 text-muted-foreground">
                      {loc.tag || "?"}
                    </span>
                    <span
                      className={
                        "min-w-0 flex-1 truncate leading-4 " +
                        (loc.name ? "text-foreground" : "italic text-faint-foreground")
                      }
                    >
                      {loc.name || loc.text || "未命名"}
                    </span>
                  </span>
                  <span className="mono block truncate text-[10px] leading-4 text-faint-foreground">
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
