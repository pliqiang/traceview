import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Eye,
  Globe,
  Link2,
  PencilRuler,
  Plus,
  Trash2,
} from "lucide-react";

import { Shell } from "@/components/Shell";
import { Failed, Loading } from "@/components/States";
import { AddSnapshotDialog } from "@/components/pages/AddSnapshotDialog";
import { ArchiveCanvas } from "@/components/pages/ArchiveCanvas";
import { LocatorDetailPanel } from "@/components/pages/LocatorDetailPanel";
import { LocatorListPanel } from "@/components/pages/LocatorListPanel";
import { RegionListPanel } from "@/components/pages/RegionListPanel";
import { MovablePanel } from "@/components/ui/panel";
import { RegionOverlay } from "@/components/pages/RegionOverlay";
import { RegionPopover } from "@/components/pages/RegionPopover";
import {
  useArchiveLocators,
  useArchiveRegions,
  useCollectLocators,
  useCreateArchive,
  useDeleteArchive,
  useDeleteLocator,
  usePageTree,
  usePatchLocator,
  useSaveArchiveRegions,
} from "@/lib/api/hooks";
import { api } from "@/lib/api/client";
import type {
  ArchiveManifest,
  ArchiveRegion,
  PageHostNode,
  PagePatternNode,
  RegionBox,
  RegionKind,
  RegionMember,
} from "@/lib/api/types";
import { num } from "@/lib/format";
import {
  boxOf,
  elementsInRegion,
  fitScale,
  groupSignature,
  REGION_COLOR,
  REGION_LABEL,
  regionKind,
  regionSignature,
  stableSelector,
  type RegionTarget,
} from "@/lib/regions";
import { navigate, useRoute } from "@/lib/router";

/**
 * DOM 页面归档台。
 *
 * ```
 * ┌─ 侧边栏 ─┬─ URL 目录 300px ──┬─ DOM 展示 ────────────────────────────┐
 * │ 230px    │ example.com  12   │ [URL] [区域 5▾][标注][新窗口][删除]   │
 * │ TRACE    │   /dashboard  5   │ ┌───────────────────────────────────┐ │
 * │  导入列表│     traceA after@29│ │ 归档页（按记录视口渲染）+ 区域框  │ │
 * │  操作详情│   /users/:id  7   │ │ 点区域可"单独查看" → 只显示这一块 │ │
 * │  DOM 页面│     traceB after@4 │ └───────────────────────────────────┘ │
 * └──────────┴───────────────────┴───────────────────────────────────────┘
 * ```
 *
 * 四个刻意的设计：
 *
 * 1. **树是归档的投影**：节点存在 ⇔ 有归档挂在它下面。
 * 2. **中间只展示归档页**：看到的东西 = 存下来的东西。
 * 3. **预览按"记录的视口"渲染**（`viewport_w/h` + `scale`），不是拉伸铺满。
 *    区域框是按视口坐标存的，拉伸渲染会让"同一块"在不同窗口下落在不同位置 ——
 *    那等于每次看图都要重新对齐一次。
 * 4. **单块视图 = 同一个 iframe 换个裁剪窗口**（`?region=<signature>`），
 *    不是把区域的 DOM 抽出来重画：抽出来必然丢样式上下文、还要重载 7MB 页面。
 */
export function Pages() {
  const route = useRoute();
  const selectedKey = route.params.get("arch") ?? "";

  const tree = usePageTree();
  const create = useCreateArchive();
  const remove = useDeleteArchive();
  const regionsQuery = useArchiveRegions(selectedKey);
  const saveRegions = useSaveArchiveRegions();

  const [dialogOpen, setDialogOpen] = useState(false);
  const [annotating, setAnnotating] = useState(false);
  /**
   * 待确认的一块区域（点完左键弹框里编辑它）。
   *
   * 刻意不保留"草稿列表"：每块都是**单独保存**的（保存即写盘），取消就等于
   * 什么都没发生。这样"关掉页面后还有一堆没保存的框"这种状态根本不存在。
   */
  const [pending, setPending] = useState<{
    box: RegionBox;
    sel: string;
    kind: RegionKind;
    /** 跨同级元素时：成员选择器（签名/保存用）；单块为空。 */
    memberSels: string[];
    /** 跨同级元素时：写进 regions.json 的成员清单。 */
    members?: RegionMember[];
    anchor: { x: number; y: number };
    existing?: ArchiveRegion;
  } | null>(null);
  /** "fit" = 整页缩进可见区；"1" = 1:1（标注用，靠外层滚动看局部）。 */
  const [zoom, setZoom] = useState<"fit" | "1">("fit");
  /** 工具栏「区域 N」的下拉：存在的块太多、又互相重叠时，按编号找它/删它。 */
  const [regionMenu, setRegionMenu] = useState(false);
  /** 单块视图里"已复制链接"的瞬时反馈（1.5s 后自动收回）。 */
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  /** 采集结果的一句话反馈（成功/失败都说出来，不静默）。 */
  const [collectNote, setCollectNote] = useState<string | null>(null);
  /**
   * 单块视图的三列各自是否展开。
   *
   * ★ 详情默认**收起**：四列全开时 1920 窗口的画布只剩 658px（43%），
   *   而"看这块长什么样"才是这一屏的主任务。点一条定位会自动把它打开 ——
   *   想看详情的人已经在列表里点过了，不需要先去按开关。
   */
  const [showRegionList, setShowRegionList] = useState(true);
  const [showLocators, setShowLocators] = useState(true);
  const [showDetail, setShowDetail] = useState(false);
  /** 定位列表浮成可移动面板（同一组件换容器）。 */
  const [floating, setFloating] = useState(false);

  const iframeRef = useRef<HTMLIFrameElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState({ w: 0, h: 0 });

  // 当前选中的归档 + 它所在的 host/路径（给弹框做"只显示当前页面"）
  const selected = useMemo(() => {
    if (!selectedKey) return null;
    for (const host of tree.data?.hosts ?? []) {
      for (const pattern of host.patterns) {
        const hit = pattern.archives.find((a) => a.archive_key === selectedKey);
        if (hit) return { manifest: hit, host, pattern };
      }
    }
    return null;
  }, [tree.data, selectedKey]);

  // 换归档：退出标注、丢掉还没确认的那块（它属于上一屏）
  useEffect(() => {
    setAnnotating(false);
    setPending(null);
    setRegionMenu(false);
  }, [selectedKey]);

  // 点外面关掉区域下拉
  useEffect(() => {
    if (!regionMenu) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t?.closest("[data-tvr-region-menu]")) setRegionMenu(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [regionMenu]);

  const vw = selected?.manifest.viewport_w || 1440;
  const vh = selected?.manifest.viewport_h || 900;

  // 预览区尺寸：归档按**记录时的视口**渲染，再等比缩进可见区域。
  //
  // ★ 依赖里必须有 `selected`：选中项是从树的响应里算出来的，打开链接时
  //   `tree.data` 还没到 → 预览台根本还没挂载，effect 里 `stageRef.current`
  //   是 null。只依赖 `selectedKey` 的话这一轮就永久错过了，`stage` 一直是
  //   0×0，`fitScale` 掉到 0.5 的兜底值 —— 大窗口下页面就永远是 50% 大小。
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = () => setStage({ w: el.clientWidth, h: el.clientHeight });
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    measure();
    return () => ro.disconnect();
  }, [selectedKey, selected]);

  // ★ 标注要精确到元素：小窗口下 2048 宽的页面点不准，所以给一个 1:1 开关
  //   （此时靠外层滚动看局部，不做拖拽平移 —— 拖拽会和标注点选冲突）。
  // ★ 只缩不放：放大到 >100% 是把 iframe 布局结果按像素拉伸，字会糊。
  //   窗口比页面还宽时保持 1:1 居中（留白比糊字好）。
  const pageScale =
    stage.w > 0 && stage.h > 0
      ? Math.min(1, (stage.w - 24) / vw, (stage.h - 24) / vh)
      : 0.5;

  const saved = regionsQuery.data?.regions ?? [];

  /**
   * 单块视图：URL 里带 `region=<signature>`。
   *
   * 用 **signature** 不用 id —— id 只在一次切分里唯一，换快照/换归档就失效；
   * 分享出去的链接要指向"同一块"而不是"第 3 块"。
   */
  const focusedSignature = route.params.get("region") ?? "";
  const focused = focusedSignature
    ? saved.find((r) => r.signature === focusedSignature) ?? null
    : null;
  /** URL 指了区域但这屏没有（删了 / 换屏了）：必须说出来，不能静默回退。 */
  const focusMissing = focusedSignature !== "" && !regionsQuery.isLoading && !focused;
  /** 单块模式下要显示的窗口；整页模式 = 整个视口。 */
  const win: RegionBox = focused ? focused.box : { x: 0, y: 0, w: vw, h: vh };
  // 单块：按框的大小适配可见区（只缩不放）；整页：1:1 开关照旧
  const scale = focused
    ? fitScale({ w: stage.w, h: stage.h }, focused.box)
    : zoom === "1"
      ? 1
      : pageScale;

  const focusIndex = focused ? saved.findIndex((r) => r.id === focused.id) : -1;
  const gotoRegion = (i: number) => {
    const next = saved[(i + saved.length) % saved.length];
    if (next) navigate(`/pages?arch=${selectedKey}&region=${encodeURIComponent(next.signature)}`);
  };
  const exitFocus = () => navigate(`/pages?arch=${selectedKey}`);

  // -------------------------------------------------------------------------
  // 定位（单块视图右侧两列）
  // -------------------------------------------------------------------------

  const locatorsQuery = useArchiveLocators(selectedKey);
  const collect = useCollectLocators();
  const patchLocator = usePatchLocator();
  const removeLocator = useDeleteLocator();
  const allLocators = locatorsQuery.data?.locators ?? [];
  /** 只看当前这块的定位：区域是容器，定位属于容器。 */
  const regionLocators = useMemo(
    () => (focused ? allLocators.filter((l) => l.region_id === focused.id) : []),
    [allLocators, focused],
  );
  const [activeLocatorId, setActiveLocatorId] = useState<string | null>(null);
  const activeLocator = regionLocators.find((l) => l.id === activeLocatorId) ?? null;

  // 换区域时清空选中：上一条定位属于上一块，留着会让右边详情看起来"错位"
  useEffect(() => {
    setActiveLocatorId(null);
  }, [focused?.id]);

  /** 采集当前区域里的元素：几何在 iframe 里现算，父窗口不知道坐标。 */
  const handleCollect = () => {
    if (!focused || !selected) return;
    const doc = iframeRef.current?.contentDocument;
    if (!doc) return;
    const items = elementsInRegion(doc, focused.box);
    if (items.length === 0) {
      setCollectNote("这块里没找到可识别的元素（可能全是纯布局容器）");
      window.setTimeout(() => setCollectNote(null), 2600);
      return;
    }
    collect.mutate(
      { key: selected.manifest.archive_key, regionId: focused.id, items },
      {
        onSuccess: (data) => {
          setCollectNote(`新增 ${data.added} 条，更新 ${data.updated} 条，共 ${data.total} 条`);
          window.setTimeout(() => setCollectNote(null), 2600);
        },
        onError: (e) => {
          setCollectNote(`采集失败：${(e as Error).message}`);
          window.setTimeout(() => setCollectNote(null), 4000);
        },
      },
    );
  };

  // 进单块视图：退出标注（那句话在单块里没意义），Esc 回整页
  useEffect(() => {
    if (!focusedSignature) return;
    setAnnotating(false);
    setPending(null);
    setRegionMenu(false);
  }, [focusedSignature]);

  useEffect(() => {
    if (!focusedSignature) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // 焦点在输入框里时不抢 Esc（比如将来单块里的定位输入）
      const t = e.target as HTMLElement | null;
      if (t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
      navigate(`/pages?arch=${selectedKey}`);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [focusedSignature, selectedKey]);

  const startAnnotate = () => {
    // 区域还没加载完就进标注，保存时会把已有区域当成"没传"覆盖掉
    if (regionsQuery.isLoading) return;
    setAnnotating(true);
  };

  const stopAnnotate = () => {
    setPending(null);
    setAnnotating(false);
  };

  /**
   * 点中页面 → 在点击处弹框，填完才落盘。
   *
   * 目标是"一组元素"而不只是一个元素：拖框可以框住多个同级元素，这时
   * `anchor` 是它们的共同父容器（判类型/写 sel），`members` 才是成员清单。
   */
  const handlePick = useCallback(
    (target: RegionTarget, point: { x: number; y: number }) => {
      const box = target.box;
      if (box.w < 4 || box.h < 4) return;
      const sel = stableSelector(target.anchor);
      const autoKind = regionKind(target.anchor, { w: vw, h: vh });
      const members: RegionMember[] | undefined =
        target.members.length > 1
          ? target.members.map((m) => ({
              sel: stableSelector(m),
              tag: m.tagName.toLowerCase(),
              box: boxOf(m),
            }))
          : undefined;
      const memberSels = members?.map((m) => m.sel) ?? [];
      const signature = members
        ? groupSignature(sel, autoKind, memberSels)
        : regionSignature(sel, autoKind);
      // 同一个元素/同一组成员已经标过 → 进编辑态，不会叠出两块
      const existing = saved.find((r) => r.signature === signature);
      setPending({
        box,
        sel,
        kind: existing?.kind ?? autoKind,
        memberSels,
        members,
        anchor: point,
        existing,
      });
    },
    [vw, vh, saved],
  );

  /** 点区域角标 → 用已存的数据打开编辑态（不重新取几何，避免 DOM 变了框跟着跳）。 */
  const openRegion = useCallback(
    (region: ArchiveRegion) => {
      setPending({
        box: region.box,
        sel: region.sel,
        kind: region.kind,
        memberSels: region.members?.map((m) => m.sel) ?? [],
        members: region.members,
        anchor: { x: region.box.x * scale, y: region.box.y * scale },
        existing: region,
      });
    },
    [scale],
  );

  /** 保存**这一块**：合并进已有列表后整体提交（协议是整体替换）。 */
  const commitRegion = (v: { name: string; kind: RegionKind }) => {
    if (!selected || !pending) return;
    const isGroup = pending.memberSels.length > 1;
    const region: ArchiveRegion = {
      id: pending.existing?.id ?? `r-${Date.now().toString(36)}`,
      name: v.name,
      kind: v.kind,
      // 类型改了签名也要跟着变（签名里含 kind），否则下次命中不到这一块
      signature: isGroup
        ? groupSignature(pending.sel, v.kind, pending.memberSels)
        : regionSignature(pending.sel, v.kind),
      sel: pending.sel,
      box: pending.box,
    };
    if (pending.members) region.members = pending.members;
    const merged = [
      ...saved.filter((r) => r.id !== region.id && r.signature !== region.signature),
      region,
    ];
    saveRegions.mutate(
      {
        key: selected.manifest.archive_key,
        // 视口一起存：坐标只有相对这个视口才有意义（diff 时要用）
        body: { viewport: { w: vw, h: vh }, source: "manual", regions: merged },
      },
      { onSuccess: () => setPending(null) },
    );
  };

  const deleteRegion = (id: string) => {
    if (!selected) return;
    saveRegions.mutate(
      {
        key: selected.manifest.archive_key,
        body: {
          viewport: { w: vw, h: vh },
          source: "manual",
          regions: saved.filter((r) => r.id !== id),
        },
      },
      { onSuccess: () => setPending(null) },
    );
  };

  return (
    <Shell
      title="DOM 页面"
      subtitle={tree.data ? `${num(tree.data.archive_count)} 个归档` : undefined}
      actions={
        <button
          type="button"
          onClick={() => setDialogOpen(true)}
          className="flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="从任意 trace 选一屏快照，完全物化后归档到它所属的 URL 下"
        >
          <Plus className="h-3.5 w-3.5" />
          添加 DOM 页面
        </button>
      }
    >
      <div className="flex min-h-0 flex-1">
        <aside className="flex w-[300px] shrink-0 flex-col border-r border-border">
          <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2">
            <span className="text-2xs font-medium tracking-wider text-faint-foreground uppercase">
              URL 目录
            </span>
            <span className="mono text-2xs text-faint-foreground">
              {tree.data?.hosts.length ?? 0}
            </span>
          </div>

          <div className="scroll min-h-0 flex-1 overflow-auto">
            {tree.isLoading ? <Loading what="读取归档…" /> : null}
            {tree.error ? <Failed error={tree.error} /> : null}
            {tree.data && tree.data.hosts.length === 0 ? (
              <div className="px-3 py-6">
                <p className="text-2xs leading-relaxed text-muted-foreground">
                  还没有归档。点右上角「添加 DOM 页面」，从任意 trace 选一屏快照 ——
                  它会被完全物化（HTML + 引用到的资源），并按页面 URL 归到这里的目录树。
                </p>
              </div>
            ) : null}

            {(tree.data?.hosts ?? []).map((host) => (
              <HostNode key={host.host || "__unknown__"} host={host} selectedKey={selectedKey} />
            ))}
          </div>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col bg-preview">
          {selected ? (
            <>
              {focused ? (
                /* 单块视图的工具栏：只有"这一块"相关的东西 */
                <div className="flex h-9 shrink-0 items-center gap-2 border-b border-border bg-card px-3">
                  <button
                    type="button"
                    onClick={exitFocus}
                    className="flex shrink-0 items-center gap-0.5 rounded px-1.5 py-0.5 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
                    title="返回整页（Esc）"
                  >
                    <ChevronLeft className="h-3 w-3" />
                    整页
                  </button>
                  <span
                    className="mono shrink-0 rounded-sm px-1 text-[10px] font-semibold"
                    style={{
                      background: REGION_COLOR[focused.kind as RegionKind] ?? REGION_COLOR.block,
                      color: "#0b1210",
                    }}
                  >
                    {focusIndex + 1}
                  </span>
                  <span className="min-w-0 truncate text-2xs font-medium text-foreground">
                    {focused.name || REGION_LABEL[focused.kind as RegionKind]}
                  </span>
                  <span className="shrink-0 text-2xs text-faint-foreground">
                    {REGION_LABEL[focused.kind as RegionKind]}
                  </span>
                  <span className="mono shrink-0 text-2xs text-faint-foreground">
                    {focused.box.w}×{focused.box.h}
                  </span>
                  {focused.members && focused.members.length > 1 ? (
                    <span className="shrink-0 text-2xs text-faint-foreground">
                      {focused.members.length} 元素
                    </span>
                  ) : null}
                  {collectNote ? (
                    <span className="shrink-0 truncate text-2xs text-primary">{collectNote}</span>
                  ) : null}
                  <span className="flex-1" />
                  {/* 三列开关：窄窗口下把画布让出来 */}
                  <div className="flex shrink-0 items-center gap-0.5">
                    {(
                      [
                        ["切块", showRegionList, setShowRegionList],
                        ["定位", showLocators, setShowLocators],
                        ["详情", showDetail, setShowDetail],
                      ] as const
                    ).map(([label, on, set]) => (
                      <button
                        key={label}
                        type="button"
                        onClick={() => set((v) => !v)}
                        className={
                          "rounded px-1.5 py-0.5 text-2xs transition-colors " +
                          (on
                            ? "bg-accent text-foreground"
                            : "text-faint-foreground hover:bg-accent hover:text-foreground")
                        }
                        title={`${on ? "收起" : "展开"}「${label}」列`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  <div className="flex shrink-0 items-center rounded border border-border">
                    <button
                      type="button"
                      onClick={() => gotoRegion(focusIndex - 1)}
                      className="rounded-l p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
                      title="上一块"
                    >
                      <ChevronLeft className="h-3 w-3" />
                    </button>
                    <span className="mono px-1 text-2xs text-faint-foreground">
                      {focusIndex + 1}/{saved.length}
                    </span>
                    <button
                      type="button"
                      onClick={() => gotoRegion(focusIndex + 1)}
                      className="rounded-r p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
                      title="下一块"
                    >
                      <ChevronRight className="h-3 w-3" />
                    </button>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      const url = `${window.location.origin}${window.location.pathname}#/pages?arch=${selectedKey}&region=${encodeURIComponent(focused.signature)}`;
                      // 剪贴板在没有 HTTPS / 没授权的环境会失败：失败就如实说"复制失败"，
                      // 不能显示"已复制"却什么也没写进去。
                      navigator.clipboard?.writeText(url).then(
                        () => setCopyState("copied"),
                        () => setCopyState("failed"),
                      ) ?? setCopyState("failed");
                      window.setTimeout(() => setCopyState("idle"), 1600);
                    }}
                    className="flex shrink-0 items-center gap-0.5 rounded px-1.5 py-0.5 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
                    title="复制这一块的链接（指向同一块，不是第几块）"
                  >
                    <Link2 className="h-3 w-3" />
                    {copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败" : "链接"}
                  </button>
                  {/* 浮动面板：证明"同一块面板换个容器就能移动" */}
                  <button
                    type="button"
                    onClick={() => setFloating((v) => !v)}
                    className={
                      "shrink-0 rounded px-1.5 py-0.5 text-2xs transition-colors " +
                      (floating
                        ? "bg-primary/20 text-primary"
                        : "text-faint-foreground hover:bg-accent hover:text-foreground")
                    }
                    title="把定位列表浮成可移动面板（同一组件，换个容器）"
                  >
                    浮动
                  </button>
                </div>
              ) : (
                <div className="flex h-9 shrink-0 items-center gap-2 border-b border-border bg-card px-3">
                <Globe className="h-3.5 w-3.5 shrink-0 text-faint-foreground" />
                <span
                  className="mono min-w-0 flex-1 truncate text-2xs text-foreground"
                  title={selected.manifest.page_url}
                >
                  {selected.manifest.page_url ||
                    `${selected.host.host}${selected.pattern.path_pattern}`}
                </span>
                <span className="mono shrink-0 text-2xs text-faint-foreground">
                  {selected.manifest.source_phase}@{selected.manifest.source_seq}
                </span>
                <span className="shrink-0 text-2xs text-faint-foreground">
                  {num(selected.manifest.element_count)} 元素
                </span>
                {selected.manifest.missing_resource_count > 0 ? (
                  <span
                    className="shrink-0 rounded bg-warning/15 px-1 text-2xs text-warning"
                    title={`${selected.manifest.missing_resource_count} 个被引用的资源在源 zip 里没有字节：${selected.manifest.missing_resources
                      .slice(0, 5)
                      .join(", ")}`}
                  >
                    缺 {selected.manifest.missing_resource_count} 资源
                  </span>
                ) : null}

                {/* 区域数同时是入口：块互相重叠时，页面上只有一枚小角标，
                    按编号从列表里找它/删它更可靠 */}
                <span className="relative shrink-0" data-tvr-region-menu="1">
                  <button
                    type="button"
                    onClick={() => setRegionMenu((v) => !v)}
                    className={
                      "mono flex items-center gap-1 rounded px-1 py-0.5 text-2xs transition-colors " +
                      (regionMenu
                        ? "bg-accent text-foreground"
                        : "text-faint-foreground hover:bg-accent hover:text-foreground")
                    }
                    title="已标注的区域：点开按编号查看 / 编辑 / 删除"
                  >
                    区域 {saved.length}
                    <ChevronDown className="h-2.5 w-2.5" />
                  </button>
                  {regionMenu ? (
                    <div className="absolute right-0 top-full z-30 mt-1 w-[240px] rounded-md border border-border bg-card p-1 shadow-2xl">
                      {saved.length === 0 ? (
                        <p className="px-2 py-1.5 text-2xs text-faint-foreground">
                          还没有区域。点「标注」后在页面上点选或拖框。
                        </p>
                      ) : (
                        saved.map((region, i) => {
                          const color = REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block;
                          return (
                            <div
                              key={region.id}
                              className="flex items-center gap-1 rounded px-1 hover:bg-accent"
                            >
                              <button
                                type="button"
                                onClick={() => {
                                  setRegionMenu(false);
                                  openRegion(region);
                                }}
                                className="flex min-w-0 flex-1 items-center gap-2 py-1 text-left text-2xs"
                                title={`${region.box.w}×${region.box.h} · ${region.sel}`}
                              >
                                <span
                                  className="mono shrink-0 rounded-sm px-1 text-[10px] font-semibold"
                                  style={{ background: color, color: "#0b1210" }}
                                >
                                  {i + 1}
                                </span>
                                <span className="min-w-0 flex-1 truncate text-foreground">
                                  {region.name || REGION_LABEL[region.kind as RegionKind]}
                                </span>
                                <span className="shrink-0 text-faint-foreground">
                                  {region.members && region.members.length > 1
                                    ? `${region.members.length} 元素`
                                    : region.kind}
                                </span>
                              </button>
                              {/* 单独查看：把这块裁出来（单块视图），不重载页面 */}
                              <button
                                type="button"
                                onClick={() => {
                                  setRegionMenu(false);
                                  navigate(
                                    `/pages?arch=${selectedKey}&region=${encodeURIComponent(region.signature)}`,
                                  );
                                }}
                                className="shrink-0 rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
                                title="单独查看这一块"
                              >
                                <Eye className="h-3 w-3" />
                              </button>
                            </div>
                          );
                        })
                      )}
                    </div>
                  ) : null}
                </span>
                <button
                  type="button"
                  disabled={regionsQuery.isLoading}
                  onClick={() => (annotating ? stopAnnotate() : startAnnotate())}
                  className={
                    "flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-2xs transition-colors " +
                    (annotating
                      ? "bg-primary/20 text-primary"
                      : "text-faint-foreground hover:bg-accent hover:text-foreground")
                  }
                  title="进入标注状态：hover 出红框，点击标注一块；拖框可把多个同级元素标成一块（Shift+点击取外层容器）"
                >
                  <PencilRuler className="h-3 w-3" />
                  {annotating ? "退出标注" : "标注"}
                </button>
                <a
                  href={api.archivePageUrl(selected.manifest.archive_key)}
                  target="_blank"
                  rel="noreferrer"
                  className="flex shrink-0 items-center gap-0.5 rounded px-1.5 py-0.5 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
                  title="在新窗口打开归档页面"
                >
                  新窗口 <ExternalLink className="h-2.5 w-2.5" />
                </a>
                <button
                  type="button"
                  onClick={() => {
                    const key = selected.manifest.archive_key;
                    if (!confirm(`删除归档 ${key}？（不影响源 trace）`)) return;
                    remove.mutate(key, { onSuccess: () => navigate("/pages") });
                  }}
                  className="shrink-0 rounded p-1 text-faint-foreground hover:bg-accent hover:text-danger"
                  title="删除这个归档（不影响源 trace）"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
                </div>
              )}

              {/*
                单块视图 = 四列：[切块列表][画布][定位列表][定位详情]。
                ★ 画布的父链在两种模式下**完全一样**（同样的外层 div → 内层 div →
                  ArchiveCanvas），所以切模式不会重建 iframe —— 面板是"加在旁边"，
                  不是"换掉整个布局"。
                ★ 三列都可折叠：1600 宽的窗口四列全开时画布只剩 ~400px，
                  而"看这块长什么样"才是这一屏的主任务。
              */}
              <div className="flex min-h-0 flex-1">
                {focused && showRegionList ? (
                  <aside className="flex w-[196px] shrink-0 flex-col border-r border-border bg-card">
                    <RegionListPanel
                      regions={saved}
                      activeId={focused.id}
                      loading={regionsQuery.isLoading}
                      onSelect={(r) =>
                        navigate(`/pages?arch=${selectedKey}&region=${encodeURIComponent(r.signature)}`)
                      }
                      onFocus={(r) =>
                        navigate(`/pages?arch=${selectedKey}&region=${encodeURIComponent(r.signature)}`)
                      }
                      title="切块"
                    />
                  </aside>
                ) : null}

                <div className="flex min-w-0 flex-1 flex-col">
                  <ArchiveCanvas
                    key={selected.manifest.archive_key}
                    stageRef={stageRef}
                    iframeRef={iframeRef}
                    src={api.archivePageUrl(selected.manifest.archive_key)}
                    title="归档页面"
                    viewport={{ w: vw, h: vh }}
                    window={win}
                    scale={scale}
                    scroll={!focused && zoom === "1"}
                    interactive={!focused}
                  >
                    {/* 单块视图里不放叠加层/弹框：那块就是全部内容，再画框只会挡视线 */}
                    {focused ? null : (
                      <>
                        <RegionOverlay
                          iframe={iframeRef}
                          scale={scale}
                          regions={saved}
                          annotating={annotating}
                          editing={
                            pending?.existing ? { id: pending.existing.id, box: pending.box } : null
                          }
                          draft={pending && !pending.existing ? pending.box : null}
                          viewport={{ w: vw, h: vh }}
                          onPick={handlePick}
                          onRegionClick={openRegion}
                          onResize={(box) => setPending((p) => (p ? { ...p, box } : p))}
                        />
                        {pending ? (
                          <RegionPopover
                            box={pending.box}
                            sel={pending.sel}
                            kind={pending.kind}
                            members={pending.members?.length}
                            anchor={pending.anchor}
                            bounds={{ w: vw * scale, h: vh * scale }}
                            existing={pending.existing}
                            saving={saveRegions.isPending}
                            error={saveRegions.error ? (saveRegions.error as Error).message : null}
                            onCancel={() => setPending(null)}
                            onSave={commitRegion}
                            onDelete={deleteRegion}
                          />
                        ) : null}
                      </>
                    )}
                  </ArchiveCanvas>

                  {focusMissing ? (
                    <div className="flex shrink-0 items-center gap-2 border-t border-warning/40 bg-warning/10 px-3 py-1 text-2xs text-warning">
                      <AlertTriangle className="h-3 w-3 shrink-0" />
                      <span className="min-w-0 flex-1 truncate">
                        这个归档里没有该区域（可能已删除，或这一屏的结构变了）
                      </span>
                      <button
                        type="button"
                        onClick={exitFocus}
                        className="shrink-0 rounded border border-warning/50 px-1.5 py-0.5 hover:bg-warning/20"
                      >
                        返回整页
                      </button>
                    </div>
                  ) : null}
                </div>

                {focused && showLocators && !floating ? (
                  <aside className="flex w-[224px] shrink-0 flex-col border-l border-border bg-card">
                    <LocatorListPanel
                      locators={regionLocators}
                      activeId={activeLocatorId}
                      loading={locatorsQuery.isLoading}
                      collcting={collect.isPending}
                      canCollect
                      onSelect={(l) => {
                        setActiveLocatorId(l.id);
                        // 点了一条就是要看详情：自动展开，省掉"再按一下详情"
                        setShowDetail(true);
                      }}
                      onCollect={handleCollect}
                      emptyHint={`「${focused.name || "这块"}」还没有定位。点右上「采集」把区域里的元素收进来。`}
                    />
                  </aside>
                ) : null}

                {focused && showDetail ? (
                  <aside className="flex w-[288px] shrink-0 flex-col border-l border-border bg-card">
                    <LocatorDetailPanel
                      locator={activeLocator}
                      region={focused}
                      saving={patchLocator.isPending}
                      onSave={(v) => {
                        if (!activeLocator || !selected) return;
                        patchLocator.mutate({
                          key: selected.manifest.archive_key,
                          id: activeLocator.id,
                          body: v,
                        });
                      }}
                      onDelete={(id) => {
                        if (!selected) return;
                        removeLocator.mutate(
                          { key: selected.manifest.archive_key, id },
                          { onSuccess: () => setActiveLocatorId(null) },
                        );
                      }}
                    />
                  </aside>
                ) : null}
              </div>

              {/* 浮动形态：同一个 LocatorListPanel，只换了外层容器 */}
              {focused && floating ? (
                <MovablePanel
                  title={`定位 · ${focused.name || "这块"}`}
                  initial={{ x: 280, y: 120 }}
                  width={250}
                  height={340}
                  onClose={() => setFloating(false)}
                >
                  <LocatorListPanel
                    locators={regionLocators}
                    activeId={activeLocatorId}
                    loading={locatorsQuery.isLoading}
                    collcting={collect.isPending}
                    canCollect
                    onSelect={(l) => {
                      setActiveLocatorId(l.id);
                      setShowDetail(true);
                    }}
                    onCollect={handleCollect}
                    title="定位"
                  />
                </MovablePanel>
              ) : null}

              {/* 状态栏高度固定：标注提示复用这一行而不是再插一行 ——
                  多一行会把预览区压矮 12px，页面在"点标注"的瞬间整屏上移，
                  正要点的元素就跑了。 */}
              <div className="flex h-7 shrink-0 items-center gap-3 border-t border-border bg-card px-3 text-2xs text-faint-foreground">
                {focused ? (
                  <>
                    <span className="mono" title={focused.signature}>
                      区域 {focusIndex + 1}/{saved.length}
                    </span>
                    <span>
                      {focused.box.w}×{focused.box.h}
                    </span>
                    <span>
                      页面 {vw}×{vh} · 显示 {Math.round(scale * 100)}%
                    </span>
                    <span className="min-w-0 flex-1 truncate" title={focused.sel}>
                      {focused.sel}
                    </span>
                    <span>只读 · Esc 回整页</span>
                  </>
                ) : annotating ? (
                  <>
                    <PencilRuler className="h-3 w-3 shrink-0 text-primary" />
                    <span className="min-w-0 flex-1 truncate text-primary">
                      标注中：hover 红框看元素 · 点击标一块 · 拖框自动吸附 DOM（绿框=松手结果） ·
                      Shift+点击取外层 · 点编号编辑/删除
                    </span>
                    <span className="shrink-0 text-primary">
                      {pending ? "填写中…" : `${saved.length} 块已保存`}
                    </span>
                  </>
                ) : (
                  <>
                    <span className="mono" title={selected.manifest.source_trace_key}>
                      源{" "}
                      {selected.manifest.source_original_name ||
                        selected.manifest.source_trace_key.slice(0, 12)}
                    </span>
                    <span>
                      {selected.manifest.resource_count}/{selected.manifest.resource_total} 资源
                    </span>
                    <span>
                      {vw}×{vh} · {Math.round(scale * 100)}%
                    </span>
                    <button
                      type="button"
                      onClick={() => setZoom(zoom === "1" ? "fit" : "1")}
                      className="shrink-0 rounded px-1 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
                      title={zoom === "1" ? "缩回整页" : "1:1 显示（标注时更点得准，可滚动）"}
                    >
                      {zoom === "1" ? "适应" : "1:1"}
                    </button>
                    <span className="mono">{selected.manifest.archive_key}</span>
                    <span className="flex-1" />
                    <span>渲染器 {selected.manifest.render_version}</span>
                    <span>{selected.manifest.created_at}</span>
                  </>
                )}
              </div>
            </>
          ) : (
            <div className="grid min-h-0 flex-1 place-items-center px-8">
              <div className="max-w-[46ch] space-y-1 text-center">
                <p className="text-xs font-medium text-foreground">左侧选一个归档页面</p>
                <p className="text-2xs leading-relaxed text-muted-foreground">
                  归档是**完全物化**的独立副本：删掉源 trace 之后，这里的页面、
                  图片与元素数据仍然可读。
                </p>
              </div>
            </div>
          )}
        </div>
      </div>

      <AddSnapshotDialog
        open={dialogOpen}
        onClose={() => setDialogOpen(false)}
        busy={create.isPending}
        pageHint={
          selected
            ? { host: selected.host.host, pathPattern: selected.pattern.path_pattern }
            : null
        }
        onConfirm={(v) => {
          create.mutate(
            {
              id: v.traceId,
              body: {
                // 显式 frame+seq：避免后端在相位缺失时退回"该帧最后一个 after"
                frame_id: v.frameId,
                seq: v.seq,
                action_key: v.actionKey,
                phase: v.phase as never,
              },
            },
            {
              onSuccess: (m) => {
                setDialogOpen(false);
                navigate(`/pages?arch=${m.archive_key}`);
              },
            },
          );
        }}
      />

      {create.error ? (
        <div className="shrink-0 border-t border-danger/40 bg-danger/10 px-3 py-1.5 text-2xs text-danger">
          归档失败：{(create.error as Error).message}
        </div>
      ) : null}
    </Shell>
  );
}

// ---------------------------------------------------------------------------
// 树节点
// ---------------------------------------------------------------------------

function HostNode({ host, selectedKey }: { host: PageHostNode; selectedKey: string }) {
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
            />
          ))
        : null}
    </div>
  );
}

function PatternNode({
  pattern,
  selectedKey,
}: {
  pattern: PagePatternNode;
  selectedKey: string;
}) {
  const [open, setOpen] = useState(true);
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
        <span className="mono shrink-0 text-2xs text-faint-foreground">
          {pattern.archive_count}
        </span>
      </button>
      {open
        ? pattern.archives.map((a) => (
            <ArchiveRow key={a.archive_key} archive={a} active={a.archive_key === selectedKey} />
          ))
        : null}
    </div>
  );
}

function ArchiveRow({ archive, active }: { archive: ArchiveManifest; active: boolean }) {
  const ref = useRef<HTMLButtonElement>(null);

  // 归档追加在树的末尾（升序），刚归档的那一屏常常落在可视区之外 ——
  // 归档完刷新出来却"没看见"，人会以为没成功。选中即滚进视野。
  useEffect(() => {
    if (active) ref.current?.scrollIntoView({ block: "nearest" });
  }, [active]);

  return (
    <button
      ref={ref}
      type="button"
      onClick={() => navigate(`/pages?arch=${archive.archive_key}`)}
      title={`${archive.label}\n${archive.source_trace_key}`}
      className={
        "flex w-full items-start gap-1.5 border-l-2 py-1 pr-2 pl-9 text-left transition-colors " +
        (active
          ? "border-l-primary bg-primary/10"
          : "border-l-transparent hover:bg-accent/50")
      }
    >
      <span className="min-w-0 flex-1">
        <span className="block truncate text-2xs text-foreground">{archive.label}</span>
        <span className="mono block truncate text-2xs text-faint-foreground">
          {archive.source_phase}@{archive.source_seq} · {archive.element_count} 元素
          {archive.missing_resource_count > 0 ? ` · 缺 ${archive.missing_resource_count}` : ""}
        </span>
      </span>
      {archive.region_count ? (
        <span
          className="mono mt-0.5 shrink-0 rounded bg-primary/15 px-1 text-[10px] text-primary"
          title={`已标注 ${archive.region_count} 块区域`}
        >
          {archive.region_count} 块
        </span>
      ) : null}
    </button>
  );
}
