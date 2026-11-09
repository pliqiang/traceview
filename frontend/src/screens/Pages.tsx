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
import { AddSnapshotDialog } from "@/components/pages/AddSnapshotDialog";
import { ArchiveCanvas } from "@/components/pages/ArchiveCanvas";
import { LocatorDetailPanel } from "@/components/pages/LocatorDetailPanel";
import { LocatorOutline } from "@/components/pages/LocatorOutline";
import { LocatorPick } from "@/components/pages/LocatorPick";
import { LocatorListPanel } from "@/components/pages/LocatorListPanel";
import { PageTreePane } from "@/components/pages/PageTreePane";
import { RegionListPanel } from "@/components/pages/RegionListPanel";
import { DockedPanel, MovablePanel, type PanelPos } from "@/components/ui/panel";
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
  ArchiveRegion,
  RegionBox,
  RegionKind,
  RegionMember,
} from "@/lib/api/types";
import { useFlag } from "@/lib/use-flag";
import { readNum, writeNum } from "@/lib/memory";
import type { LocatorMarkResult } from "@/lib/preview/target-outline";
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
  type CollectCandidate,
  type RegionTarget,
} from "@/lib/regions";
import { navigate, useRoute } from "@/lib/router";

/** 两个面板的尺寸（标题栏 28 + 内容）。位置由 Pages 持有，宽度是常量。 */
const LOC_W = 236;
const LOC_H = 300;
/** 定位面板拉高的上下界：低于 160 连标题栏加两行都放不下。 */
const LOC_H_MIN = 160;
const LOC_H_MAX = 900;
const DET_W = 296;
const DET_H = 430;
const DET_H_MIN = 200;
const DET_H_MAX = 900;

/**
 * 靠边固定时定位列占的宽度：比浮动宽一点（不压画布了，可以多给列表 20px）。
 * 详情固定时仍是 296 —— 它是表单，再宽只是空白。
 */
const LOC_DOCK_W = 260;

/** 把面板位置夹进视口：拖到屏幕外就再也抓不回来。 */
function clampToViewport(p: PanelPos): PanelPos {
  return {
    x: Math.max(0, Math.min(p.x, window.innerWidth - 96)),
    y: Math.max(0, Math.min(p.y, window.innerHeight - 48)),
  };
}

/**
 * 详情面板摆在定位面板旁边：**右边放得下就放右边，放不下就放左边**。
 *
 * 实测踩过：1920 宽的窗口里定位面板贴在画布右边缘（x=1672，宽 236），
 * 详情面板放在它右侧会从 x=1916 开始 —— 整块在屏幕外，按钮点不到。
 * 夹进视口也没用（那是"露出 96px"），得真的换到左边。
 *
 * `avoid` = 右侧已被靠边固定列占掉的宽度（固定列不参与浮动的坐标计算，
 * 不扣掉就会把详情摆到列底下）。
 */
function placeDetailBeside(loc: PanelPos, avoid = 0): PanelPos {
  const gap = 8;
  const rightX = loc.x + LOC_W + gap;
  if (rightX + DET_W <= window.innerWidth - avoid - 8) {
    return { x: rightX, y: loc.y };
  }
  const leftX = loc.x - DET_W - gap;
  if (leftX >= 8) return { x: leftX, y: loc.y };
  // 两边都放不下（窗口太窄）：压在定位面板上，但至少完整在视口内
  return {
    x: Math.max(8, Math.min(window.innerWidth - avoid - DET_W - 8, loc.x)),
    y: loc.y,
  };
}

/**
 * 把浮动面板挪出固定列占的区域（`avoid` = 右侧被固定列占掉的宽度）。
 *
 * ★ 为什么需要：浮动面板是 `fixed z-40`，不参与布局。定位面板一钉到右边，
 *   同一坐标上原本露在视口里的详情面板就**钻到固定列底下**去了 —— 看得见一半、
 *   按钮点不到，而 `z-40` 还压着列的边线，很难判断是不是坏了。
 *   只在"切换固定/浮动"时挪一次，拖动过程中绝不动它（那才是之前那个 bug）。
 */
function placeAwayFromDock(p: PanelPos, width: number, avoid: number): PanelPos {
  const limit = window.innerWidth - avoid - 8;
  const x = p.x + width <= limit ? p.x : Math.max(8, limit - width);
  return clampToViewport({ x, y: p.y });
}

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
   * 采集草稿：**没保存就只在内存里**。切换块/离开页面即丢弃。
   *
   * ★ 只有**填了名字的**会被保存。没名字的条目等于"我点过一次采集按钮"，
   *   既不表达判断也不带意图 —— 真实数据里 75 条 name 全空的标注就是这么来的。
   */
  const [collected, setCollected] = useState<
    (CollectCandidate & { name: string })[]
  >([]);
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
  /**
   * 两个浮动面板的位置 —— **受控**，由这里持有。
   *
   * ★ 早先 `MovablePanel` 自己 `useState`，并用 `useEffect(() => setPos(initial), [initial])`
   *   跟随初始值；而 `initial={{x,y}}` 每次渲染都是**新对象**，于是只要有任何
   *   重渲染（点一条定位就是），面板就跳回初始位置 —— 这就是"切换列表项后面板
   *   自动移动到固定位置"的 bug。改为调用方持有坐标，位置只由拖动改。
   */
  const [locPos, setLocPos] = useState<PanelPos>({ x: 0, y: 0 });
  const [detailPos, setDetailPos] = useState<PanelPos>({ x: 0, y: 0 });
  /** 首次展开时算一次初始位置（之后完全由用户拖动决定）。 */
  const placedLocRef = useRef(false);
  const placedDetailRef = useRef(false);

  /**
   * 两个面板各自处于**靠边固定**还是**浮动**。
   *
   * ★ 两种形态都要有，是取舍不是替代：
   *   · 固定：占右侧一列，随时看得见、绝不挡画布；代价是画布变窄。
   *   · 浮动：能拖到任意位置、窄窗口里临时盖上来；代价是会遮住图。
   *   早先只有固定（画布被压到 43%），后来只有浮动（看列表就得挡住图），
   *   两边都被抱怨过 —— 所以给一枚图钉让人自己选，而不是替他定一个。
   * ★ 记住选择：每次刷新都退回默认形态，等于没得选。
   */
  const [locDocked, setLocDocked] = useFlag("pages-loc-docked", false);
  const [detailDocked, setDetailDocked] = useFlag("pages-detail-docked", false);
  /** 拖出来的高度也记住 —— 每次刷新回到 300px 的话，拖高只是本次会话的临时动作。 */
  const [locH, setLocH] = useState(() => readNum("pages-loc-h", LOC_H, LOC_H_MIN, LOC_H_MAX));
  const [detH, setDetH] = useState(() => readNum("pages-det-h", DET_H, DET_H_MIN, DET_H_MAX));
  const resizeLoc = (h: number) => {
    setLocH(h);
    writeNum("pages-loc-h", h);
  };
  const resizeDetail = (h: number) => {
    setDetH(h);
    writeNum("pages-det-h", h);
  };

  /**
   * URL 目录栏的两种收起形态。
   *
   * ★ `treeCollapsed` 说的是"要不要常驻占宽"，`treeFlyout` 说的是"这一刻是不是
   *   临时看一眼"—— 两个独立状态，才能表达"收起着、并且正打开浮层"。合成一个
   *   就没法区分"点开"和"固定"。
   *
   * ★ 都记住：每次刷新弹回来的侧栏等于没收起。目录栏收起的收益最大 ——
   *   它常驻 300px，而"看画布"才是这一屏的主任务。
   */
  const [treeCollapsed, , toggleTree] = useFlag("pages-tree-collapsed", false);
  const [treeFlyout, setTreeFlyout] = useState(false);

  // 变成常驻栏之后浮层必须消失，否则会出现"两棵树同时在场"
  useEffect(() => {
    if (!treeCollapsed) setTreeFlyout(false);
  }, [treeCollapsed]);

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

  /**
   * 描框：`outlineAll` 控制"这块的全部定位都描"还是"只描选中的那条"。
   * `markResult` 是描框的**回执**：标上几条、哪几条没标上。
   *
   * ★ 连线（`LocatorLinkOverlay` / `hoveredLocatorId`）已被**去掉**：
   *   一条实线加一条虚线，横穿画布，在密集列表上比框本身还显眼，而它表达的
   *   信息（"这个框对应这一行"）用**编号**表达更省地方也更快 ——
   *   现在靠"框上的数字 = 列表里的数字"对上，不再画任何线。
   */
  const [outlineAll, , toggleOutlineAll] = useFlag("pages-outline-all", false);
  const [markResult, setMarkResult] = useState<LocatorMarkResult | null>(null);

  /**
   * ★ 不要用 effect 去"重置" `markResult`。
   *
   * 试过 `useEffect(() => setMarkResult(null), [focused?.id, outlineAll, activeLocatorId])`，
   * 结果描框回执**全都消失**：React 的 effect 是**子先父后**，
   * `LocatorOutline`（子）先跑 apply → 回调写入新结果，紧接着这里的 effect
   * 把它清成 null。表现是"框画上了、面板却说不出标了几条"。
   *
   * 现在不重置：`LocatorOutline` 每次 apply 都会用新结果覆盖，天然是最新的；
   * 而这块面板只在 `focused` 时才渲染，所以旧结果不会挂到另一块区域上。
   */

  /**
   * 描框结果的一句话说明。**必须同时说标上的和没标上的** ——
   * 只说"已描框 29 条"会让人以为全都画上了，而实际可能少 3 条。
   */
  const outlineNote = (() => {
    if (!markResult) return null;
    const { marked, missing } = markResult;
    if (missing.length === 0) {
      return outlineAll ? `已描框 ${marked} 条` : null;
    }
    const none = missing.filter((m) => m.reason === "none").length;
    const amb = missing.filter((m) => m.reason === "ambiguous").length;
    const why: string[] = [];
    if (none) why.push(`${none} 条在这一屏里找不到元素`);
    if (amb) why.push(`${amb} 条的选择器命中多个、指不准是哪个`);
    return `已描框 ${marked} 条；${why.join("，")}（未描框）`;
  })();

  // 换区域时清空选中：上一条定位属于上一块，留着会让右边详情看起来"错位"
  useEffect(() => {
    setActiveLocatorId(null);
    // 采集草稿也属于"上一块"：带过去保存会写进错误的块
    setCollected([]);
  }, [focused?.id]);

  /**
   * 切块视图里**点击画布上的元素 → 选中它对应的定位行**。
   *
   * 和区域标注态是两件事：那边是"标一块"，这里是"这是哪条定位"。
   * 命中判据用 `stableSelector`（和采集时同一个函数）—— 采集写进去的就是它，
   * 用别的函数比对会出现"同一个元素算出两个 selector，于是永远选不中"。
   *
   * ★ 事件来源是**注入 iframe 的监听器**（`LocatorPick`），不是画布上的遮挡层。
   *   遮挡层会把 iframe 的鼠标事件全吃掉（页面内部滚不动、悬停失效），
   *   这条弯路已经走过两次。
   *
   * ★ 点中的元素可能**不是**某条定位（容器、纯布局 div、没采过的元素）。
   *   那就什么都不选，并且**不报错**——用户只是点在空白上，不是出错。
   *   但如果这一块有定位而一个都对不上，要给出可见反馈，否则"点了没反应"
   *   会让人以为是坏了。
   */
  const handleCanvasPick = useCallback(
    (el: Element | null) => {
      if (!focused || !regionLocators.length) return;
      if (!el) return;

      // 从点中的元素往上找：点到的多半是元素内部的 span/img，定位记的是外层
      let node: Element | null = el;
      for (let i = 0; i < 6 && node; i += 1) {
        const sel = (() => {
          try {
            return stableSelector(node!);
          } catch {
            return "";
          }
        })();
        const hit = sel ? regionLocators.find((l) => l.selector === sel) : undefined;
        if (hit) {
          // ★ 这里**不自动打开详情面板**。点画布是为了"看这块图上的元素是哪条"，
          //   而详情面板浮在画布上方（实测 296×430 盖住画布中段）——
          //   一打开就把下一次点击挡住，形成"点一次画布就再也点不了画布"。
          //   想看详情就点列表行（那边才自动展开）。
          setActiveLocatorId(hit.id);
          return;
        }
        node = node.parentElement;
      }

      setCollectNote("这个元素不是这块的定位（可能是容器或没采集过）");
      window.setTimeout(() => setCollectNote(null), 2400);
    },
    [focused, regionLocators, locPos, locDocked],
  );

  /**
   * 采集当前区域里的元素：几何在 iframe 里现算，父窗口不知道坐标。
   *
   * ★ **采集不落盘**。点一下"采集"就写进 `locators.json` 的话，会留下
   * 几十条 `name/desc/note` 全空的条目 —— 它们既不是人挑的判断，也不带
   * 任何意图，只是"我点过一次按钮"。真实数据已经吃过这个亏：75 条标注
   * 全是空名字，没人知道当初为什么要它们。
   *
   * 所以：采集只把结果放进 `collected`（一次性草稿），列表面板显示它们，
   * 人改名/加备注/删掉之后按「保存」，这时才真正提交。没保存就切换块或
   * 离开页面 = 丢弃，符合"草稿"的语义。
   */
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
    // 与已存的合并：已存的那条以已存为准（保留人填的字段），只补新来的
    const known = new Set(regionLocators.map((l) => l.selector));
    const fresh = items.filter((i) => !known.has(i.selector)).length;
    setCollected(items.map((i) => ({ ...i, name: "" })));
    setCollectNote(`采集到 ${items.length} 个元素（新增 ${fresh} 个）· 填名字并保存才写入`);
    window.setTimeout(() => setCollectNote(null), 4000);
  };

  /** 给草稿第 i 条起名。**只有起了名的才会被保存。** */
  const nameCollected = (index: number, name: string) => {
    setCollected((prev) => prev.map((c, i) => (i === index ? { ...c, name } : c)));
  };

  /**
   * 提交草稿里**填了名字**的那部分。
   *
   * ★ 没名字的直接丢弃，不写盘：不这么做就会留下一堆空条目，
   *   而那正是"采集自动落盘"造成的脏数据。要留下就必须说清它是什么。
   */
  const saveCollected = () => {
    if (!focused || !selected) return;
    const named = collected.filter((c) => c.name.trim());
    if (named.length === 0) {
      setCollectNote("没有填名字的条目，什么也没保存");
      window.setTimeout(() => setCollectNote(null), 3000);
      return;
    }
    collect.mutate(
      {
        key: selected.manifest.archive_key,
        regionId: focused.id,
        items: named.map(({ name, ...rest }) => ({ ...rest, text: rest.text, name })),
      },
      {
        onSuccess: async (data) => {
          // 名字要逐条 PATCH：collect 只补事实（selector/tag/text/几何），
          // 人填的字段按设计**不被采集覆盖**，所以名字必须在写完之后单独改。
          const bySelector = new Map(named.map((n) => [n.selector, n.name.trim()]));
          const written = (data.locators ?? []).filter((l) =>
            bySelector.has(l.selector),
          );
          for (const loc of written) {
            const name = bySelector.get(loc.selector);
            if (name && name !== loc.name) {
              await patchLocator.mutateAsync({
                key: selected.manifest.archive_key,
                id: loc.id,
                body: { name },
              });
            }
          }
          setCollected([]);
          setCollectNote(
            `已保存 ${named.length} 条（丢弃未命名 ${collected.length - named.length} 条）`,
          );
          window.setTimeout(() => setCollectNote(null), 3500);
        },
        onError: (e) => {
          setCollectNote(`保存失败：${(e as Error).message}`);
          window.setTimeout(() => setCollectNote(null), 4000);
        },
      },
    );
  };

  /** 选中一条定位：详情跟着打开，且只在第一次自动摆位置。 */
  const selectLocator = (l: { id: string }) => {
    setActiveLocatorId(l.id);
    if (!placedDetailRef.current) {
      // 右侧已被固定列占掉多少（详情不能被摆到列底下）
      const avoid = locDocked ? LOC_DOCK_W : 0;
      if (locDocked) {
        // 定位固定成列时 `locPos` 停在上次浮动的坐标上，拿它算会落到屏幕外
        const r = stageRef.current?.getBoundingClientRect();
        setDetailPos(
          clampToViewport({
            x: (r ? r.right : window.innerWidth) - DET_W - 12,
            y: r ? r.top + 12 : 120,
          }),
        );
      } else {
        setDetailPos(placeDetailBeside(locPos, avoid));
      }
      placedDetailRef.current = true;
    }
    setShowDetail(true);
  };

  const saveLocator = (v: { name: string; desc: string; note: string; enabled: boolean }) => {
    if (!activeLocator || !selected) return;
    patchLocator.mutate({ key: selected.manifest.archive_key, id: activeLocator.id, body: v });
  };

  const deleteLocatorById = (id: string) => {
    if (!selected) return;
    removeLocator.mutate(
      { key: selected.manifest.archive_key, id },
      { onSuccess: () => setActiveLocatorId(null) },
    );
  };

  /**
   * 切固定/浮动时，把仍在浮动、且可能被新列压住的面板挪出来。
   *
   * 两个方向都要管：
   *   · 钉上 → 另一个浮动的要让开新列；
   *   · 拔开 → 自己回到浮动时也要让开"另一列仍然是固定"的那块。
   * 早先只写了"钉上"那一半，实测拔开定位时浮动面板照样钻到详情列底下
   * （右缘 1668 vs 列左缘 1384）。
   *
   * 只在 toggle 时算一次 —— 拖动过程中重算就是"面板自己跑掉"那个 bug。
   */
  const toggleLocDock = () => {
    const next = !locDocked;
    setLocDocked(next);
    const detailAvoid = detailDocked ? DET_W : 0;
    if (!next) {
      // 定位回到浮动：把自己挪出仍在固定的详情列
      setLocPos((p) => placeAwayFromDock(p, LOC_W, detailAvoid));
    }
    if (showDetail && !detailDocked) {
      setDetailPos((p) => placeAwayFromDock(p, DET_W, next ? LOC_DOCK_W : 0));
    }
  };

  const toggleDetailDock = () => {
    const next = !detailDocked;
    setDetailDocked(next);
    const locAvoid = locDocked ? LOC_DOCK_W : 0;
    if (!next) {
      setDetailPos((p) => placeAwayFromDock(p, DET_W, locAvoid));
    }
    if (showLocators && !locDocked) {
      setLocPos((p) => placeAwayFromDock(p, LOC_W, next ? DET_W : 0));
    }
  };

  // 进单块视图：退出标注（那句话在单块里没意义），Esc 回整页
  useEffect(() => {
    if (!focusedSignature) return;
    setAnnotating(false);
    setPending(null);
    setRegionMenu(false);
    // 换了一块区域（或重新进入）：两个浮动面板重新摆一次位置
    placedLocRef.current = false;
    placedDetailRef.current = false;
  }, [focusedSignature]);
  /**
   * 首次展开定位面板时把它摆在画布右边缘（不压住内容）。
   *
   * 只在 `placedLocRef` 为假时算一次：之后的渲染一律沿用用户拖到的位置 ——
   * 每次都重算就是那个"面板自己跳回去"的 bug。
   */
  useEffect(() => {
    if (!focused || !showLocators || placedLocRef.current) return;
    const stage = stageRef.current?.getBoundingClientRect();
    setLocPos(
      clampToViewport({
        x: stage ? stage.right - LOC_W - 12 : window.innerWidth - LOC_W - 24,
        y: stage ? stage.top + 12 : 120,
      }),
    );
    placedLocRef.current = true;
  }, [focused, showLocators]);

  useEffect(() => {
    if (!focusedSignature) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // 目录浮层开着时 Esc 只关浮层：两个都响应等于"一次按键退两层"
      if (document.querySelector('[data-tv-flyout="1"]')) return;
      // 焦点在输入框里时不抢 Esc（比如将来单块里的定位输入）
      const t = e.target as HTMLElement | null;
      if (t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
      navigate(`/pages?arch=${selectedKey}`);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [focusedSignature, selectedKey]);

  // 点浮层和竖条以外的地方就关掉：临时看一眼的东西不该要求"去哪关"
  useEffect(() => {
    if (!treeFlyout) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t) return;
      if (t.closest("[data-tv-flyout]") || t.closest("[data-tv-pane-rail]")) return;
      setTreeFlyout(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [treeFlyout]);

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

  /**
   * 切块列表里点铅笔 → 在列表下方就地改这一块。
   *
   * ★ 和 `openRegion` 是**同一份 `pending` 状态**，只是外壳不同：那边把弹框
   *   贴在画布上的框旁边，这边把同一张表单放进列表面板的 footer。
   *   共用一个状态而不是各开一份，好处是保存/删除/错误提示三条路径只写一遍，
   *   不会出现"画布上能改、列表里改不了"这种两套逻辑走偏的情况。
   * ★ `anchor` 给 `{0,0}`：inline 外壳完全忽略它（没有点击点可贴）。
   */
  const openRegionEditor = useCallback((region: ArchiveRegion) => {
    setPending({
      box: region.box,
      sel: region.sel,
      kind: region.kind,
      memberSels: region.members?.map((m) => m.sel) ?? [],
      members: region.members,
      anchor: { x: 0, y: 0 },
      existing: region,
    });
  }, []);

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
      {
        onSuccess: () => {
          setPending(null);
          /**
           * ★ 在**单块视图**里改了类型，签名就变了，而单块视图靠 URL 上的
           *   signature 定位这一块 —— 不跟过去的话，保存完立刻掉出单块视图、
           *   回到整页，还弹一条"这块不存在（可能已删除）"。
           *   表现就是"我改了个类型，块没了"。名字变了不影响签名，所以只在
           *   签名真的变了时才跳。
           */
          if (focused && focused.id === region.id && focused.signature !== region.signature) {
            navigate(
              `/pages?arch=${selected.manifest.archive_key}&region=${encodeURIComponent(region.signature)}`,
            );
          }
        },
      },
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
      {/* ★ `relative` 是浮层的定位锚：收起后点开目录，浮层**盖在**画布上，
          而不是把画布挤走 —— 收起的意义就是把宽度还给画布。 */}
      <div className="relative flex min-h-0 flex-1">
        <PageTreePane
          tree={tree}
          selectedKey={selectedKey}
          collapsed={treeCollapsed}
          onToggleCollapsed={toggleTree}
          flyoutOpen={treeFlyout}
          onOpenFlyout={() => setTreeFlyout(true)}
          onCloseFlyout={() => setTreeFlyout(false)}
        />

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
                        onClick={() => {
                          // 关掉定位列时详情一起收：它是定位的附属
                          if (label === "定位" && on) setShowDetail(false);
                          set((v) => !v);
                        }}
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
                      onEdit={openRegionEditor}
                      /*
                        ★ 表单紧接在列表**最后一行之后**，不是钉在列底部：切块列有
                          888px 高而块常常只有五行，钉在底部就离要改的那一行 559px，
                          看起来像"点了铅笔什么也没出现"。
                        ★ 不限定"只能改当前这块"：改的是名称/类型，不依赖画布上正显示
                          哪一块；而限定死会让人点了别的行的铅笔后**什么也没发生**
                          （表单不出现），那是最难查的一种"没反应"。
                      */
                      editingId={pending?.existing?.id ?? null}
                      footer={
                        pending?.existing ? (
                          <RegionPopover
                            inline
                            box={pending.box}
                            sel={pending.sel}
                            kind={pending.kind}
                            members={pending.members?.length}
                            anchor={pending.anchor}
                            bounds={{ w: 0, h: 0 }}
                            existing={pending.existing}
                            saving={saveRegions.isPending}
                            error={saveRegions.error ? (saveRegions.error as Error).message : null}
                            onCancel={() => setPending(null)}
                            onSave={commitRegion}
                            onDelete={deleteRegion}
                          />
                        ) : null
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
                    interactive
                  >
                    {/*
                      ★ 定位描框挂在**这道门禁之外**：下面那组（区域叠加层/标注弹框）
                        只在整页视图渲染（`focused ? null`），而定位面板恰好只在
                        `focused` 时才存在 —— 把描框塞进那个分支会整层不渲染，
                        而且**不报任何错**（代码都在，界面上什么都没有）。
                      ★ 描框本身是注入 iframe 的 outline，返回 null，不参与布局。
                    */}
                    {focused ? (
                      <>
                        <LocatorOutline
                          iframe={iframeRef}
                          locators={regionLocators}
                          activeId={activeLocatorId}
                          showAll={outlineAll}
                          onResult={setMarkResult}
                        />
                        {/*
                          ★ 这里**没有**任何遮挡层。上一版为"点元素选中定位"
                            盖了一层 `absolute inset-0` 的 div，结果和标注态
                            一模一样的毛病：iframe 的鼠标事件全被吃掉，页面内部
                            滚动/悬停/滚动条拖动全废。
                            现在改成 `LocatorPick`：往 iframe 文档注入监听，
                            只报告"点到哪儿了"，页面本身完全不被遮挡。
                        */}
                        <LocatorPick iframe={iframeRef} onPick={handleCanvasPick} />
                      </>
                    ) : null}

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

                {/* ── 定位：靠边固定时占一列，浮动时是可拖/可拉高的窗 ── */}
                {focused && showLocators && locDocked ? (
                  <DockedPanel width={LOC_DOCK_W} side="right" onToggleDock={toggleLocDock}>
                    <LocatorListPanel
                      locators={regionLocators}
                      activeId={activeLocatorId}
                      loading={locatorsQuery.isLoading}
                      collcting={collect.isPending}
                      canCollect
                      pending={collected}
                      saving={collect.isPending || patchLocator.isPending}
                      onSelect={selectLocator}
                      onCollect={handleCollect}
                      onPendingName={nameCollected}
                      onSave={saveCollected}
                      outlineAll={outlineAll}
                      onToggleOutlineAll={toggleOutlineAll}
                      outlineNote={outlineNote}
                      onClose={() => {
                        setShowLocators(false);
                        setShowDetail(false);
                        placedDetailRef.current = false;
                      }}
                      title="定位"
                      emptyHint={`「${focused.name || "这块"}」还没有定位。点右上「采集」把区域里的元素收进来。`}
                    />
                  </DockedPanel>
                ) : focused && showLocators ? (
                  <MovablePanel
                    pos={locPos}
                    width={LOC_W}
                    height={locH}
                    onMove={setLocPos}
                    onResize={resizeLoc}
                    onToggleDock={toggleLocDock}
                  >
                    <LocatorListPanel
                      locators={regionLocators}
                      activeId={activeLocatorId}
                      loading={locatorsQuery.isLoading}
                      collcting={collect.isPending}
                      canCollect
                      pending={collected}
                      saving={collect.isPending || patchLocator.isPending}
                      onSelect={selectLocator}
                      onCollect={handleCollect}
                      onPendingName={nameCollected}
                      onSave={saveCollected}
                      outlineAll={outlineAll}
                      onToggleOutlineAll={toggleOutlineAll}
                      outlineNote={outlineNote}
                      onClose={() => {
                        // 详情是定位的附属：列表关了，详情留着就是孤儿
                        setShowLocators(false);
                        setShowDetail(false);
                        placedDetailRef.current = false;
                      }}
                      title="定位"
                      emptyHint={`「${focused.name || "这块"}」还没有定位。点右上「采集」把区域里的元素收进来。`}
                    />
                  </MovablePanel>
                ) : null}

                {focused && showDetail && detailDocked ? (
                  <DockedPanel width={DET_W} side="right" onToggleDock={toggleDetailDock}>
                    <LocatorDetailPanel
                      locator={activeLocator}
                      region={focused}
                      saving={patchLocator.isPending}
                      onClose={() => setShowDetail(false)}
                      onSave={saveLocator}
                      onDelete={deleteLocatorById}
                    />
                  </DockedPanel>
                ) : focused && showDetail ? (
                  <MovablePanel
                    pos={detailPos}
                    width={DET_W}
                    height={detH}
                    onMove={setDetailPos}
                    onResize={resizeDetail}
                    onToggleDock={toggleDetailDock}
                  >
                    <LocatorDetailPanel
                      locator={activeLocator}
                      region={focused}
                      saving={patchLocator.isPending}
                      onClose={() => setShowDetail(false)}
                      onSave={saveLocator}
                      onDelete={deleteLocatorById}
                    />
                  </MovablePanel>
                ) : null}
              </div>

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
                {/* 目录收起时"左侧选一个"是句谎话：左边只有一条竖条。
                    空态必须指向**当前真实存在的入口**。 */}
                <p className="text-xs font-medium text-foreground">
                  {treeCollapsed ? "从「URL 目录」选一个归档页面" : "左侧选一个归档页面"}
                </p>
                {treeCollapsed ? (
                  <p className="text-2xs leading-relaxed text-muted-foreground">
                    目录已收成左边那条竖条 —— 点它展开，选完自动收起。
                  </p>
                ) : null}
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

