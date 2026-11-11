import { useEffect, useRef } from "react";
import {
  ChevronDown,
  ChevronRight,
  FolderTree,
  Globe,
  PanelLeftClose,
  PanelLeftOpen,
} from "lucide-react";

import { Failed, Loading } from "@/components/States";
import { Flyout, PaneRail } from "@/components/ui/pane";
import type {
  PageArchiveManifest,
  PageHostNode,
  PagePatternNode,
  PageTree,
} from "@/lib/api/types";
import { navigate } from "@/lib/router";
import { useState } from "react";

/**
 * 「URL 目录」——可复用的独立模块（和 RegionListPanel / LocatorListPanel 同一套边界）：
 * **只要数据、只报告意图、不假设位置**。它不认识 `usePageTree`，也不决定
 * 自己是 300px 的一栏还是一条 32px 的竖条 —— 那是调用方的事。
 *
 * 三种形态：
 * ```
 * 展开          收起（竖条）              收起后点开（浮层）
 * ┌──────────┐ ┌─┐ ┌──────────────┐     ┌─┐┌──────────────┐
 * │URL 目录 3│ │U│ │  画布         │     │U││URL 目录   3 ×│
 * │ host →   │ │R│ │              │  →  │R││ host →       │
 * │  path →  │ │L│ │              │     │L││  path →      │
 * └──────────┘ └─┘ └──────────────┘     └─┘└──────────────┘
 * ```
 *
 * ★ 为什么收起后是"浮层"而不是"零宽 + 顶栏按钮"：这一屏的宽度预算全在画布上，
 *   而"换一屏归档"是高频操作。竖条常驻本身就是入口（还带归档计数），
 *   点开只**暂时**盖住画布，关掉立刻还回去 —— 不像把 300px 常驻着，一直都少 300px。
 *
 * ★ 浮层里选中一个归档后自动关闭：浮层盖着画布，不关就等于"点了看不到结果"。
 */
export function PageTreePane({
  tree,
  selectedKey,
  collapsed,
  onToggleCollapsed,
  flyoutOpen,
  onOpenFlyout,
  onCloseFlyout,
}: {
  tree: {
    data?: PageTree;
    isLoading: boolean;
    error: unknown;
  };
  selectedKey: string;
  collapsed: boolean;
  onToggleCollapsed: () => void;
  flyoutOpen: boolean;
  onOpenFlyout: () => void;
  onCloseFlyout: () => void;
}) {
  const hosts = tree.data?.hosts ?? [];
  const count = tree.data?.archive_count ?? 0;

  // 收起时：一条竖条（点击才开浮层）
  if (collapsed) {
    return (
      <>
        <PaneRail
          label="URL 目录"
          count={count}
          icon={<FolderTree className="h-3.5 w-3.5" />}
          onOpen={onOpenFlyout}
          open={flyoutOpen}
          title={`URL 目录 · ${count} 个归档（点开临时展开）`}
          // 竖条上的图钉（紧跟"URL 目录"标题下方）：一次点击就恢复成常驻一栏。
          // 没有它，"还原"只能先进浮层、再找浮层标题栏里的按钮 —— 两步，
          // 而且浮层长得像"临时看一眼"，没人会去那里找"永久还原"。
          onPin={() => {
            onToggleCollapsed();
            onCloseFlyout();
          }}
          pinTitle="固定成常驻的一栏（恢复原来的样子）"
        />
        {flyoutOpen ? (
          <Flyout
            title="URL 目录"
            count={hosts.length}
            onClose={onCloseFlyout}
            left={32}
            width={276}
            actions={
              <button
                type="button"
                onClick={() => {
                  onToggleCollapsed();
                  onCloseFlyout();
                }}
                className="flex shrink-0 items-center gap-0.5 rounded px-1 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
                title="固定成常驻的一栏（恢复原来的样子）"
              >
                <PanelLeftOpen className="h-3 w-3" />
                固定
              </button>
            }
          >
            <TreeBody tree={tree} selectedKey={selectedKey} onPick={onCloseFlyout} />
          </Flyout>
        ) : null}
      </>
    );
  }

  return (
    <aside
      data-tv-treepane="1"
      className="flex w-[300px] shrink-0 flex-col border-r border-border"
    >
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2">
        <span className="text-2xs font-medium tracking-wider text-faint-foreground uppercase">
          URL 目录
        </span>
        <span className="mono text-2xs text-faint-foreground">{hosts.length}</span>
        <span className="flex-1" />
        <button
          type="button"
          onClick={onToggleCollapsed}
          className="shrink-0 rounded p-0.5 text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="收起成竖条（把宽度让给画布）"
        >
          <PanelLeftClose className="h-3.5 w-3.5" />
        </button>
      </div>
      <TreeBody tree={tree} selectedKey={selectedKey} />
    </aside>
  );
}

/** 树本体：展开态和浮层里是同一份，只有宽度不同。 */
function TreeBody({
  tree,
  selectedKey,
  onPick,
}: {
  tree: { data?: PageTree; isLoading: boolean; error: unknown };
  selectedKey: string;
  /** 浮层里选完要关掉浮层；常驻态不需要。 */
  onPick?: () => void;
}) {
  const hosts = tree.data?.hosts ?? [];

  return (
    <div className="scroll min-h-0 flex-1 overflow-auto">
      {tree.isLoading ? <Loading what="读取归档…" /> : null}
      {tree.error ? <Failed error={tree.error} /> : null}
      {tree.data && hosts.length === 0 ? (
        <div className="px-3 py-6">
          <p className="text-2xs leading-relaxed text-muted-foreground">
            还没有归档。点右上角「添加 DOM 页面」，从任意 trace 选一屏快照 ——
            它会被完全物化（HTML + 引用到的资源），并按页面 URL 归到这里的目录树。
          </p>
        </div>
      ) : null}

      {hosts.map((host) => (
        <HostNode key={host.host || "__unknown__"} host={host} selectedKey={selectedKey} onPick={onPick} />
      ))}
    </div>
  );
}

function HostNode({
  host,
  selectedKey,
  onPick,
}: {
  host: PageHostNode;
  selectedKey: string;
  onPick?: () => void;
}) {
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
              onPick={onPick}
            />
          ))
        : null}
    </div>
  );
}

function PatternNode({
  pattern,
  selectedKey,
  onPick,
}: {
  pattern: PagePatternNode;
  selectedKey: string;
  onPick?: () => void;
}) {
  const [open, setOpen] = useState(true);

  /**
   * 进这个 URL 的切块页面。
   *
   * ★ 挑**有框的、最新的**那一份归档，而不是"最新那一份"。
   *   块属于 URL、几何属于快照：最新的一份很可能一个框都没有（只在别的快照标过），
   *   切进去会看到整列"别的镜像" —— 那看起来像"块全丢了"，而实际都在。
   *   优先有框的那份，点"5 块"就能真的看到那 5 块。
   * ★ 一份有框的都没有时，退回最新那份：那里至少能看"别的镜像"并切过去，
   *   比什么都不发生好（按钮已经点了，必须有下文）。
   * ★ 带上 `region=`（第一块的签名）—— 直接进单块视图。只给 `arch=` 会停在
   *   整页，"我要看的是块"这件事又得多点一步。
   */
  const openBlocks = (p: PagePatternNode) => {
    const archives = p.archives ?? [];
    if (archives.length === 0) return;
    const boxed = archives.filter((a) => (a.box_count ?? 0) > 0);
    const pool = boxed.length > 0 ? boxed : archives;
    // 归档按升序返回，最后一条是最新的
    const target = pool[pool.length - 1];
    if (!target) return;
    navigate(`/pages?arch=${target.archive_key}`);
  };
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
        {/*
          ★ 块/标注的计数属于 **URL**，所以显示在这个节点上，不显示在归档行上。
            归档行显示的是"这一屏标了几块"（`box_count`）—— 两个数不一样，
            各自放在它成立的那一层。

          ★ 这枚徽章**可点**：点它 = 进切块页面（这个 URL 下最新一份**有框**的
            归档，并停在第 1 块）。

            为什么值得做成入口：看到"5 块"之后，人下一步想问的几乎必然是
            "是哪 5 块"。在那之前只能先点某个归档、再去找切块列表 —— 而如果
            点中的归档恰好没有框（`box_count` 为 0），进到切块页会看到一排
            "别的镜像"，很像"块丢了"。从计数直接进来，就落在**有框**的那一份上。

          ★ 用 `<span role="button">` 而不是嵌套 `<button>`：外层节点本身是
            button，HTML 不允许 button 套 button（浏览器会把内层拆出去，
            实际 DOM 和写下来的不是一回事）。
        */}
        {pattern.region_count > 0 ? (
          <span
            role="button"
            tabIndex={0}
            data-tv-page-regioncount={pattern.region_count}
            onClick={(e) => {
              e.stopPropagation();
              openBlocks(pattern);
              onPick?.();
            }}
            onKeyDown={(e) => {
              if (e.key !== "Enter" && e.key !== " ") return;
              e.preventDefault();
              e.stopPropagation();
              openBlocks(pattern);
              onPick?.();
            }}
            className="mono shrink-0 cursor-pointer rounded bg-primary/10 px-1 text-[10px] text-primary transition-colors hover:bg-primary/25"
            title={`这个 URL 共 ${pattern.region_count} 块、${pattern.locator_count} 条标注（跨快照共用一份）· 点开去切块页面`}
          >
            {pattern.region_count} 块
          </span>
        ) : null}
        <span className="mono shrink-0 text-2xs text-faint-foreground">
          {pattern.archive_count}
        </span>
      </button>
      {open
        ? pattern.archives.map((a) => (
            <ArchiveRow
              key={a.archive_key}
              archive={a}
              active={a.archive_key === selectedKey}
              onPick={onPick}
            />
          ))
        : null}
    </div>
  );
}

function ArchiveRow({
  archive,
  active,
  onPick,
}: {
  archive: PageArchiveManifest;
  active: boolean;
  onPick?: () => void;
}) {
  const ref = useRef<HTMLButtonElement>(null);

  // 归档追加在树的末尾（升序），刚归档的那一屏常常落在可视区之外 ——
  // 归档完刷新出来却"没看见"，人会以为没成功。选中即滚进视野。
  useEffect(() => {
    if (active) ref.current?.scrollIntoView({ block: "nearest" });
  }, [active]);

  /**
   * ★ 徽章读 `box_count`（这一份快照里有几何的块数），**不是** `region_count`。
   *
   * 块属于 URL，所以 `region_count` 是"这一页一共有几块"；把它挂在某一屏上，
   * 就等于说"这一屏有 5 块"—— 而那 5 块里可能只有 3 块在这一屏量过框。
   * 实测就是这样：`/v/list/self/:id` 上界面上有 1 块，树里却显示 0，
   * 因为那个 0 来自另一处历史镜像，跟这一屏的框无关。
   */
  const boxes = archive.box_count ?? 0;

  return (
    <button
      ref={ref}
      type="button"
      onClick={() => {
        navigate(`/pages?arch=${archive.archive_key}`);
        onPick?.();
      }}
      title={`${archive.label}\n${archive.source_trace_key}\n这一屏标了 ${boxes} 块`}
      className={
        "flex w-full items-start gap-1.5 border-l-2 py-1 pr-2 pl-9 text-left transition-colors " +
        (active ? "border-l-primary bg-primary/10" : "border-l-transparent hover:bg-accent/50")
      }
    >
      <span className="min-w-0 flex-1">
        <span className="block truncate text-2xs text-foreground">{archive.label}</span>
        <span className="mono block truncate text-2xs text-faint-foreground">
          {archive.source_phase}@{archive.source_seq} · {archive.element_count} 元素
          {archive.missing_resource_count > 0 ? ` · 缺 ${archive.missing_resource_count}` : ""}
        </span>
      </span>
      {boxes > 0 ? (
        <span
          data-tv-archive-boxcount={boxes}
          className="mono mt-0.5 shrink-0 rounded bg-primary/15 px-1 text-[10px] text-primary"
          title={`这一屏标了 ${boxes} 块区域`}
        >
          {boxes} 块
        </span>
      ) : null}
    </button>
  );
}
