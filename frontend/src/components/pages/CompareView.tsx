import { useEffect, useMemo, useRef, useState } from "react";

import { ArchiveCanvas } from "@/components/pages/ArchiveCanvas";
import { DiffPanel } from "@/components/pages/DiffPanel";
import { LocatorListPanel } from "@/components/pages/LocatorListPanel";
import { LocatorOutline } from "@/components/pages/LocatorOutline";
import { api } from "@/lib/api/client";
import type {
  CandidatesPartition,
  PageArchiveManifest,
  PageDiff,
  PageElement,
  RegionBox,
} from "@/lib/api/types";
import { collectOldLocators, verifyTargetOf } from "@/lib/compare-locators";
import {
  iframeDocument,
  verifyLocators,
  type VerifyResult,
  type VerifyState,
} from "@/lib/preview/target-outline";

/**
 * 「并排对比」：同一页面的两屏，**左边旧、右边新**，中间一列是定位列表。
 *
 * ★ 布局是 `[左屏][中间列][右屏]`，中间列承载两个 tab：
 *   - **定位**（默认）：左屏的定位，加上"在新屏上还匹配吗"的结论
 *   - **差异**：原来的块级几何 diff
 *
 * ★ 为什么是**两个 iframe 而不是两张截图**
 *   截图只有这一屏的裁剪图（切块级），拼不出"整页在两屏之间的差别"；
 *   而两个 iframe 各自渲染自己那份归档 HTML —— 它们是**冻结的物化副本**，
 *   渲染是确定的，所以两块画面各自忠实于那一屏。
 *   代价是两份 7MB 文档同屏，所以这里不做任何交互（`interactive={false}`，
 *   iframe 不吃鼠标）：对比态的用途是"看"，误点会把归档页导航走。
 *
 * ★ 同步缩放，不各算一套：两侧用**同一个 scale**（取两屏里更大的那个视口算）。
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
  locators,
  candidates,
  locatorsLoading,
  onSelectLocator,
  activeLocatorSelector,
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
  /** 左屏（旧）的已保存定位。不传 = 不显示定位 tab 的内容。 */
  locators?: PageElement[];
  /** 左屏（旧）的采集候选分区。与 `locators` 合并成一份列表。 */
  candidates?: CandidatesPartition;
  locatorsLoading?: boolean;
  /** 选中一条定位（父组件据此在画布上描框）；不传则面板只展示。 */
  onSelectLocator?: (locator: PageElement | null) => void;
  /** 当前选中的定位（按 selector 指认，采集来源没有真 id）。 */
  activeLocatorSelector?: string | null;
}) {
  const leftStage = useRef<HTMLDivElement>(null);
  const rightStage = useRef<HTMLDivElement>(null);
  const leftIframe = useRef<HTMLIFrameElement>(null);
  const rightIframe = useRef<HTMLIFrameElement>(null);
  const [stage, setStage] = useState({ w: 0, h: 0 });
  /** 点中一行差异时，两侧都高亮那一块的框。 */
  const [activeId, setActiveId] = useState<string | null>(null);
  /** 中间列的 tab。默认「定位」—— 对比态最想知道的是"定位还准不准"。 */
  const [tab, setTab] = useState<"locators" | "diff">("locators");

  /**
   * 左屏（旧）的定位列表：已保存 + 已采集，合并成一份 `PageElement[]`。
   *
   * ★ 顺序稳定（已保存优先、同 selector 只留一条），见 `lib/compare-locators.ts`。
   */
  const oldLocators = useMemo(
    () => collectOldLocators(locators, candidates),
    [locators, candidates],
  );

  /**
   * 每条定位**真正要拿去验**的字符串。
   *
   * ★ 已保存行验自己的 selector；已采集行验**代表候选**而不是身份键
   *   （身份键常是 `>> nth=N` 位置式的，新屏多一行就整体漂移）。
   *   理由见 `verifyTargetOf` 的注释。
   */
  const verifyTargets = useMemo(
    () => oldLocators.map((l) => verifyTargetOf(l, candidates)),
    [oldLocators, candidates],
  );

  /** 右屏（新）的验证结论，按**行 selector** 索引。 */
  const [verify, setVerify] = useState<Record<string, VerifyResult>>({});
  const [verifyLoading, setVerifyLoading] = useState(false);

  /**
   * 面板要的形状：`{state, count}`（`VerifyResult` 里多出来的 `why` 面板不用）。
   *
   * ★ 单独 derive 一次而不是在 JSX 里现转：`verify` 每次重验都是新对象，
   *   现转会给出新引用，让 `LocatorListPanel` 每次重渲染都"看到新 props"。
   */
  const verifyBySelector = useMemo(() => {
    const out: Record<string, { state: VerifyState; count: number }> = {};
    for (const [sel, r] of Object.entries(verify)) {
      out[sel] = { state: r.state, count: r.count };
    }
    return out;
  }, [verify]);

  // 两屏 iframe 都渲染完就验一次。
  //
  // ★ 必须等 iframe load：`contentDocument` 在 load 之前是空文档，
  //   那时求值会把每一条都报成 miss —— 界面闪一片红，看起来像"定位全坏了"。
  //   用一个 `nonce` 触发重验：换左/右归档、换定位列表都要重跑。
  const verifyKey = `${leftArchive}|${rightArchive}|${verifyTargets.join("\u0001")}`;
  useEffect(() => {
    if (!verifyTargets.length) {
      setVerify({});
      return;
    }
    let cancelled = false;
    let tries = 0;

    const run = () => {
      if (cancelled) return;
      const doc = rightIframe.current ? iframeDocument(rightIframe.current) : null;
      // 文档还没就绪：等一会儿再试。最多 40 次 × 100ms = 4s。
      // 不无限等 —— 归档页可能真的加载失败，那时要如实报 invalid。
      if (!doc || doc.readyState === "loading") {
        tries += 1;
        if (tries < 40) {
          window.setTimeout(run, 100);
        } else {
          setVerifyLoading(false);
        }
        return;
      }
      const results = verifyLocators(doc, verifyTargets);
      if (cancelled) return;
      // 按行 selector 索引：面板查的是 `loc.selector`，不是验证用的字符串。
      const map: Record<string, VerifyResult> = {};
      oldLocators.forEach((l, i) => {
        const r = results[i];
        if (r) map[l.selector] = r;
      });
      setVerify(map);
      setVerifyLoading(false);
    };

    setVerifyLoading(true);
    run();
    return () => {
      cancelled = true;
    };
    // `verifyKey` 把归档与定位列表都编进去了，见它的定义
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [verifyKey]);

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

  /**
   * 要描框的那一条 —— 两侧都用**同一条字符串**。
   *
   * ★ 这是这个功能的核心语义：左屏用旧定位找到"当初指的元素"，
   *   右屏用**同一串字符**找到"现在指的元素"。两边的框对上 = 这条定位
   *   跨版本仍然有效；右屏没框 = 这条定位失效了。
   *
   * ★ 两侧必须用同一条字符串，不能"右屏换成身份 selector"：那会让两边描的
   *   不是同一个东西，对照就失去意义（看起来对上了，实际不可比）。
   *
   * ★ `id` 必须与传进去的 `activeId` **完全一致**，否则 `markLocators` 里
   *   那句 `mark.id === activeId` 永远为假，结果是"点了一行什么也没画"
   *   （实测踩到：id 写成 `cmp:<sel>`、activeId 传行 selector，两侧都是 0 个框）。
   *   所以两边同源，都用 `activeLocatorSelector`。
   *
   * ★ 造一个 `PageElement` 是因为 `LocatorOutline` 的契约要它；只填它真正
   *   会读的字段（`id` / `selector` / `enabled`），其余给空值。
   */
  const outlineOne = useMemo<PageElement[]>(() => {
    if (!activeLocatorSelector) return [];
    const idx = oldLocators.findIndex((l) => l.selector === activeLocatorSelector);
    if (idx < 0) return [];
    const target = verifyTargets[idx];
    if (!target) return [];
    const row = oldLocators[idx]!;
    return [
      {
        // ★ 与 `activeId` 同一个值（见上面那段），不要另造前缀
        id: activeLocatorSelector,
        name: "",
        desc: "",
        note: "",
        enabled: true,
        selector: target,
        tag: row.tag,
        text: row.text,
        region_id: "",
        signature: "",
        local_box: null,
        page_box: null,
        created_at: "",
        updated_at: "",
      },
    ];
  }, [activeLocatorSelector, oldLocators, verifyTargets]);

  const outlineLeft = outlineOne;
  const outlineRight = outlineOne;

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      {/*
        ── 左屏（旧）────────────────────────────────────────────────────
        ★ 这是**定位的来源屏**：右边中间列列出的每条定位都出自这一屏。
          它本身不描框（描框的对照在右屏），避免两侧都花。
      */}
      <SideCanvas
        label={`${leftLabel}`}
        archiveKey={leftArchive}
        stageRef={leftStage}
        iframeRef={leftIframe}
        viewport={{ w: lw, h: lh }}
        win={fullLeft}
        scale={scale}
      />

      {/*
        ── 中间列：定位 / 差异 ──────────────────────────────────────────
        ★ 为什么放中间：定位是"拿左边去比右边"的中介物。放左栏时它离右屏
          隔着一整块画布，眼睛要在两处跳；放中间则"左屏的定位 → 中间的结论
          → 右屏的对应元素"是一条直线。
        ★ 320px：够放下 selector（mono 截断）与四态徽章，同时不把两屏压窄。
      */}
      <aside className="flex w-[320px] shrink-0 flex-col border-x border-border bg-card">
        {/* tab 头 */}
        <div className="flex h-8 shrink-0 items-center gap-0.5 border-b border-border px-1">
          <TabButton active={tab === "locators"} onClick={() => setTab("locators")}>
            定位
            <span className="mono ml-1 text-faint-foreground">{oldLocators.length}</span>
          </TabButton>
          <TabButton active={tab === "diff"} onClick={() => setTab("diff")}>
            差异
            {diff?.summary?.changed ? (
              <span className="mono ml-1 text-warning">{diff.summary.changed}</span>
            ) : null}
          </TabButton>
        </div>

        {tab === "locators" ? (
          <LocatorListPanel
            /*
              ★ 复用切块页那套面板：只要数据、只报告意图、不假设位置。
                这里传的是**左屏的定位**，`verify` 是本次新增的可选结论列。
            */
            locators={oldLocators}
            activeId={activeLocatorSelector ?? null}
            loading={locatorsLoading}
            onSelect={(l) => onSelectLocator?.(l)}
            verify={
              // 没传 verify 目标时（父组件没给 candidates）就不显示这一列
              verifyTargets.length ? verifyBySelector : undefined
            }
            verifyLoading={verifyLoading}
            title="定位"
            emptyHint="左屏还没有定位。先在切块页采集或保存定位，这里就能看到它们在新屏上还匹配不匹配。"
          />
        ) : (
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
        )}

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
        ── 右屏（新）+ 已选提示 ────────────────────────────────────────
        ★ 外面这层是 `flex-col`，所以「已选」提示能**横跨右屏**。
          它原来直接摆在横向父级里，于是变成第三列（138×24 的小方块），
          把两屏从 870px 挤到 732px —— 实测踩过。
      */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* 当前选中的差异行：说出来，否则点了一行"画面没反应"会像坏了 */}
        {tab === "diff" && activeLabel ? (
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

        <SideCanvas
          label={`${rightLabel}`}
          archiveKey={rightArchive}
          stageRef={rightStage}
          iframeRef={rightIframe}
          viewport={{ w: rw, h: rh }}
          win={fullRight}
          scale={scale}
        />
      </div>

      {/*
        ── 两侧描框 ────────────────────────────────────────────────────
        ★ 只在**选中一条定位**时描，不提供"全部描框"：这一屏可能有几百条，
          全画出来就是一片框，什么也看不出。
        ★ 两侧都描同一行：左屏是"这条定位原来指向的元素"，右屏是"它现在
          指向的元素" —— 并排看才知道是不是同一个。编号由 `markLocators`
          统一给，两边数字一致。
        ★ 右屏 miss 时 `markLocators` 自己会报进 `missing`，不会画框 ——
          这是它现有的契约（"要么恰好一个、要么报出来"），不需要额外处理。
        ★ 组件返回 null，纯副作用；挂载两次（各指一个 ref）是它的正常用法。
      */}
      <LocatorOutline
        iframe={leftIframe}
        locators={outlineLeft}
        activeId={activeLocatorSelector ?? null}
        showAll={false}
      />
      <LocatorOutline
        iframe={rightIframe}
        locators={outlineRight}
        activeId={activeLocatorSelector ?? null}
        showAll={false}
      />
    </div>
  );
}

/** 中间列的 tab 按钮。两个 tab 等宽，避免切换时标题栏跳动。 */
function TabButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      data-tv-cmp-tab={active ? "1" : "0"}
      onClick={onClick}
      className={
        "flex h-6 flex-1 items-center justify-center rounded px-1.5 text-2xs transition-colors " +
        (active
          ? "bg-primary/20 text-primary"
          : "text-faint-foreground hover:bg-accent hover:text-foreground")
      }
    >
      {children}
    </button>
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
