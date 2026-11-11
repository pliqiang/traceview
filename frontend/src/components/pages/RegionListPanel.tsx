import { useEffect, useRef, type ReactNode } from "react";
import { ExternalLink, Loader2, Pencil } from "lucide-react";

import type { RegionKind, ScopedRegion } from "@/lib/api/types";
import { PanelShell } from "@/components/ui/panel";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 「区域列表」——可复用的独立模块。
 *
 * 独立的三条边界（这是"复用到别处"的前提）：
 *
 * 1. **只要数据，不要查询**：`regions` 由调用方传进来。面板不认识
 *    `usePageRegions`，所以放进弹框、抽屉、并排对比、浮动面板都能用。
 * 2. **只报告意图**：点击 → `onSelect`，眼睛 → `onFocus`。它不导航、不改 URL。
 * 3. **不假设位置**：面板本身 `h-full` 撑满父容器，宽高由调用方定。
 *    需要浮动时套 `MovablePanel`，这里一行不用改。
 *
 * 视觉来自 `ui/panel.tsx` 的 `PanelShell` / `panelRowClass`：三个面板共用同一套
 * 行样式，改一次全都变。
 *
 * ★ 收的是**本快照视角**（`ScopedRegion`），其中 `box` 为 null 的那些是
 *   "这块在这一屏没标注过"。它们必须照样列出来（带一枚说明），而且**可以改名**
 *   —— 名称与类型属于 URL，跟"这一屏量没量过框"无关。把它们藏起来就是让
 *   界面上的块数比页面实际少，那是个看不出来的谎。
 */
export function RegionListPanel({
  regions,
  activeId,
  loading,
  currentArchive,
  onSelect,
  onFocus,
  onSwitchArchive,
  onEdit,
  editingId,
  footer,
  focusLabel = "单独查看这一块",
  emptyHint = "还没有区域。点「标注」后在页面上点选或拖框。",
  title = "区域",
}: {
  regions: ScopedRegion[];
  activeId?: string | null;
  loading?: boolean;
  /**
   * 当前正在看的快照（镜像）key。
   *
   * ★ 用来把"这块在当前这一屏有框"和"只在别的镜像里标过"分开。
   *   这**不是**可有可无的装饰：切块属于 URL，一份快照里标过的块在另一份里
   *   可能完全没量过框 —— 两种情况的处置完全不同（前者可采集，后者要切镜像）。
   *   不区分的话，人点一块没框的块会以为"采集坏了"。
   */
  currentArchive?: string;
  onSelect: (region: ScopedRegion) => void;
  onFocus?: (region: ScopedRegion & { box: { x: number; y: number; w: number; h: number } }) => void;
  /**
   * 切到另一份快照（留下 `region.signature` 那块）。
   *
   * ★ 只在"这块在当前镜像没有框"时提供：这是让那类块**可操作**的唯一入口。
   *   不提供的话，界面只能告诉他"这一屏没有框" —— 一句正确的死胡同。
   */
  onSwitchArchive?: (archiveKey: string, region: ScopedRegion) => void;
  /** 传了才在每行显示一支铅笔：修改这一块的名称/类型。 */
  onEdit?: (region: ScopedRegion) => void;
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
    <PanelShell title={title} count={regions.length} footer={footer}>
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
            /*
              ★ 这块几何来自哪份镜像：
                · `here`     = 当前这一屏有框，能直接看、能采集；
                · `elsewhere`= 只有别的镜像标过，这一屏没量过。
              两者的差别是**操作资格**，不是显示细节：`elsewhere` 的块点进去没有
              可采集的几何，硬点只会得到一句"先采集"然后什么也没有。
              所以给它一个明确的动作：切到有框的那份镜像。
            */
            const here = region.box !== null;
            const otherKey = currentArchive
              ? region.archives.find((k) => k !== currentArchive)
              : region.archives[0];
            return (
              <div
                key={region.id}
                data-tvr-regionrow-mirror={here ? "here" : "elsewhere"}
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
                  data-tvr-regionrow-boxed={region.box ? "1" : "0"}
                  onClick={() => onSelect(region)}
                  title={
                    here
                      ? `${region.box!.w}×${region.box!.h} · ${region.sel}`
                      : `当前这一屏没有这块的框（几何在另外 ${region.archives.length} 份镜像里）· ${region.sel}`
                  }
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
                  {/*
                    ★ 这一屏没框的块**必须显式标出来**，而且要说清"在别的镜像里"。
                      它和"没有这块"是两件事：前者是"这块在别的快照里标过、这一屏
                      没量"，后者已经不存在。混成一句"没有区域"会让人去别处找一块
                      其实看得见的块。

                    ★ 标"别的镜像"而不是只标"这一屏无框"：人需要知道的是
                      **去哪儿**能找到它。只说"无框"是个死胡同。

                    ★ 这里刻意用 `<span role="button">` 而不是嵌套 `<button>`：
                      行本身就是一个 button，HTML 不允许 button 套 button（浏览器
                      会自动把内层拆出来，DOM 结构和你写的不是一回事）。
                      用 span + role + 键盘处理，行为对、结构也合法。
                  */}
                  {!here && onSwitchArchive && otherKey ? (
                    <span
                      role="button"
                      tabIndex={0}
                      data-tvr-switch={region.id}
                      onClick={(e) => {
                        // 行本身是"选中"，这里是"换镜像"：别让两个动作叠在一起
                        e.stopPropagation();
                        onSwitchArchive(otherKey, region);
                      }}
                      onKeyDown={(e) => {
                        if (e.key !== "Enter" && e.key !== " ") return;
                        e.preventDefault();
                        e.stopPropagation();
                        onSwitchArchive(otherKey, region);
                      }}
                      className="shrink-0 cursor-pointer rounded bg-accent/60 px-1 text-[10px] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                      title={`这块的框是在另外 ${region.archives.length} 份镜像里量的：点一下切到那份镜像，并停在这块上`}
                    >
                      别的镜像 →
                    </span>
                  ) : (
                    <span
                      className="shrink-0 text-2xs text-faint-foreground"
                      data-tvr-regionrow-why={here ? "" : (region.why ?? "no_box")}
                    >
                      {!here
                        ? "别的镜像"
                        : members
                          ? `${members} 元素`
                          : REGION_LABEL[region.kind as RegionKind]}
                    </span>
                  )}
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
                    onClick={() => {
                      // ★ 这一屏没框就没有"单独查看"可言：按钮不隐藏（隐藏会让人
                      //   以为这块不存在），而是给出解释 —— 空点一下没反应最难查。
                      if (!region.box) return;
                      onFocus(region as ScopedRegion & { box: NonNullable<ScopedRegion["box"]> });
                    }}
                    disabled={!region.box}
                    className="shrink-0 rounded p-0.5 text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-foreground focus-visible:opacity-100 disabled:cursor-not-allowed disabled:opacity-20"
                    title={
                      region.box
                        ? focusLabel
                        : "这一屏没有这块的框，无法单独查看（换有它的快照）"
                    }
                  >
                    <ExternalLink className="h-3 w-3" />
                  </button>
                ) : null}
              </div>
            );
          })
        )}
      </div>
    </PanelShell>
  );
}
