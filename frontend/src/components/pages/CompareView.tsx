import { useEffect, useRef, useState } from "react";

import { ArchiveCanvas } from "@/components/pages/ArchiveCanvas";
import { DiffPanel } from "@/components/pages/DiffPanel";
import { api } from "@/lib/api/client";
import type { PageArchiveManifest, PageDiff, RegionBox } from "@/lib/api/types";

/**
 * 「并排对比」：同一页面的两屏，左边基准、右边现在，中间列出逐块差异。
 *
 * ★ 为什么是**两个 iframe 而不是两张截图**
 *   截图只有这一屏的裁剪图（切块级），拼不出"整页在两屏之间的差别"；
 *   而两个 iframe 各自渲染自己那份归档 HTML —— 它们是**冻结的物化副本**，
 *   渲染是确定的，所以两块画面各自忠实于那一屏。
 *   代价是两份 7MB 文档同屏，所以这里不做任何交互（`interactive={false}`，
 *   iframe 不吃鼠标）：对比态的用途是"看"，误点会把归档页导航走。
 *
 * ★ 同步缩放，不各算一套：两侧用**同一个 scale**（取两屏里更小的那个适配比）。
 *   各算各的会让两块画面大小不一致，"这块看起来更宽"就变成了缩放差异而不是
 *   真实差异 —— 而那正是对比最容易被误读的地方。
 *
 * ★ 不做像素 diff：iframe 不能被 canvas 抓取，html2canvas 对 grid/flex/web font
 *   支持不全，出来的图会撒谎（`services_diff` 的 `limits` 里也写了）。
 */
export function CompareView({
  diff,
  loading,
  error,
  leftArchive,
  rightArchive,
  siblings,
  leftLabel,
  rightLabel,
  onPick,
}: {
  diff?: PageDiff;
  loading?: boolean;
  error?: unknown;
  leftArchive: string;
  rightArchive: string;
  siblings: PageArchiveManifest[];
  leftLabel: string;
  rightLabel: string;
  onPick: (archiveKey: string) => void;
}) {
  const leftStage = useRef<HTMLDivElement>(null);
  const rightStage = useRef<HTMLDivElement>(null);
  const leftIframe = useRef<HTMLIFrameElement>(null);
  const rightIframe = useRef<HTMLIFrameElement>(null);
  const [stage, setStage] = useState({ w: 0, h: 0 });
  /** 点中一行差异时，两侧都高亮那一块的框。 */
  const [activeId, setActiveId] = useState<string | null>(null);

  // 量一侧的可用区就够：两列等宽（flex-1），另一侧是同尺寸
  useEffect(() => {
    const el = leftStage.current;
    if (!el) return;
    const measure = () => setStage({ w: el.clientWidth, h: el.clientHeight });
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    measure();
    return () => ro.disconnect();
  }, []);

  const lw = diff?.left.viewport.w ?? 2048;
  const lh = diff?.left.viewport.h ?? 1031;
  const rw = diff?.right.viewport.w ?? lw;
  const rh = diff?.right.viewport.h ?? lh;

  /**
   * 两侧共用的缩放：按**两屏里更大的那个视口**算，保证两边都能完整放下。
   * 用各自视口算会让"同一块在两屏里看起来不同宽"，那是缩放造成的假差异。
   *
   * ★ 减 24 不是 16：`ArchiveCanvas` 的 stage 是 `p-3`（左右各 12px = 24px），
   *   而 `stage.w` 是**含 padding 的** clientWidth。减 16 会让画面比可用区
   *   宽 8px，被 stage 的 `overflow-hidden` 从右边削掉一条 —— 表现为"两屏
   *   都完整可见，但右边缘少了一截"。主画布（`Pages.tsx` 的 `pageScale`）
   *   一直减的是 24，这里对齐它。
   */
  const vw = Math.max(lw, rw);
  const vh = Math.max(lh, rh);
  const scale =
    stage.w > 0 && stage.h > 0
      ? Math.min(1, (stage.w - 24) / vw, (stage.h - 24) / vh)
      : 0.4;

  const fullLeft: RegionBox = { x: 0, y: 0, w: lw, h: lh };
  const fullRight: RegionBox = { x: 0, y: 0, w: rw, h: rh };

  const active = diff?.blocks.find((b) => b.id === activeId);
  // ★ 选中一行差异时，两侧画面都**不裁剪**到那一块：对比要看的是"整体有什么
  //   不一样"，而裁到单块会把上下文（相邻块、栏宽）切掉 —— 而变宽往往正是
  //   邻块让位造成的。这里只用 `active` 在标题条上标出"你点的是哪一块"。
  const activeLabel = active ? active.name || active.signature : "";

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      <aside className="flex w-[280px] shrink-0 flex-col border-r border-border bg-card">
        <DiffPanel
          diff={diff}
          loading={loading}
          error={error}
          leftLabel={leftLabel}
          rightLabel={rightLabel}
          activeId={activeId}
          onSelect={(b) => setActiveId((cur) => (cur === b.id ? null : b.id))}
          title="差异"
        />
        {/* 换右侧那一屏：只有两屏以上才有这个选择的意义 */}
        {siblings.length > 1 ? (
          <div className="shrink-0 border-t border-border p-1">
            <div className="mb-0.5 px-1 text-[10px] text-faint-foreground">
              右边的这一屏
            </div>
            {siblings.map((a) => (
              <button
                key={a.archive_key}
                type="button"
                data-tv-cmp-pick={a.archive_key}
                onClick={() => onPick(a.archive_key)}
                title={`${a.label}\n${a.archive_key}`}
                className={
                  "mb-0.5 flex w-full items-center gap-1 rounded px-1 py-0.5 text-left text-[10px] " +
                  (a.archive_key === rightArchive
                    ? "bg-primary/15 text-primary"
                    : "text-muted-foreground hover:bg-accent")
                }
              >
                <span className="min-w-0 flex-1 truncate">{a.label || a.archive_key}</span>
                {a.box_count ? (
                  <span className="shrink-0 text-faint-foreground">{a.box_count} 块</span>
                ) : null}
              </button>
            ))}
          </div>
        ) : null}
      </aside>

      {/*
        右侧：两屏并排。各自一个 ArchiveCanvas —— 即各自一个 iframe。
        只在左侧用 stageRef 量尺寸（两列等宽），右侧给个空 ref。

        ★ 外面这层是 `flex-col`，所以下面那条「已选」提示能**横跨两屏**。
          它原来直接摆在父级 `flex min-h-0 min-w-0 flex-1` 里，而父级是横排：
          于是它变成**第三列**，一条 138×24 的小方块把两屏从 870px 挤到 732px。
          实测（1680 视口）点选一行后两屏各从 411px 缩到 342px。
          提示条是「给两屏看的说明」，只能是通栏，不能是一个并排的兄弟。
      */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* 当前选中的差异行：说出来，否则点了一行"画面没反应"会像坏了 */}
        {activeLabel ? (
          <div className="flex h-6 shrink-0 items-center gap-1 border-b border-border bg-primary/10 px-2 text-[10px] text-primary">
            <span className="min-w-0 flex-1 truncate">已选：{activeLabel}</span>
            <button
              type="button"
              onClick={() => setActiveId(null)}
              className="shrink-0 rounded px-1 text-faint-foreground hover:bg-accent hover:text-foreground"
            >
              取消选中
            </button>
          </div>
        ) : null}

        <div className="flex min-w-0 flex-1">
          <SideCanvas
            label={leftLabel}
            archiveKey={leftArchive}
            stageRef={leftStage}
            iframeRef={leftIframe}
            viewport={{ w: lw, h: lh }}
            win={fullLeft}
            scale={scale}
          />
          <div className="w-px shrink-0 bg-border-strong/60" />
          <SideCanvas
            label={rightLabel}
            archiveKey={rightArchive}
            stageRef={rightStage}
            iframeRef={rightIframe}
            viewport={{ w: rw, h: rh }}
            win={fullRight}
            scale={scale}
          />
        </div>
      </div>
    </div>
  );
}

/** 一屏的画面 + 它的标题条。两侧结构必须完全一样，否则"看起来不一样"分不清是页面变了还是布局变了。 */
function SideCanvas({
  label,
  archiveKey,
  stageRef,
  iframeRef,
  viewport,
  win,
  scale,
}: {
  label: string;
  archiveKey: string;
  stageRef: React.RefObject<HTMLDivElement | null>;
  iframeRef: React.RefObject<HTMLIFrameElement | null>;
  viewport: { w: number; h: number };
  win: RegionBox;
  scale: number;
}) {
  return (
    <div className="flex min-w-0 flex-1 flex-col">
      <div className="flex h-7 shrink-0 items-center gap-1.5 border-b border-border bg-card px-2 text-[10px] text-faint-foreground">
        <span className="mono min-w-0 flex-1 truncate" title={archiveKey}>
          {label || archiveKey}
        </span>
        <span className="mono shrink-0">
          {viewport.w}×{viewport.h}
        </span>
      </div>
      <ArchiveCanvas
        key={archiveKey}
        stageRef={stageRef}
        iframeRef={iframeRef}
        src={api.archivePageUrl(archiveKey)}
        title={label || archiveKey}
        viewport={viewport}
        window={win}
        scale={scale}
        scroll={false}
        // 对比态只读：误点会把归档页导航走，而"这一屏已经不是原来那一屏了"
        // 在对比场景里是灾难性的（人会以为差异消失了）。
        interactive={false}
      />
    </div>
  );
}
