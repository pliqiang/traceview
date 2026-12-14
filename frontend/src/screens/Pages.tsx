import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronLeft,
  Columns2,
  ExternalLink,
  Eye,
  Globe,
  Link2,
  PencilRuler,
  Plus,
  SquareDashed,
  Trash2,
} from "lucide-react";

import { Shell } from "@/components/Shell";
import { AddSnapshotDialog } from "@/components/pages/AddSnapshotDialog";
import { ArchiveCanvas } from "@/components/pages/ArchiveCanvas";
import { LocatorDetailPanel } from "@/components/pages/LocatorDetailPanel";
import { LocatorOutline } from "@/components/pages/LocatorOutline";
import { LocatorPick } from "@/components/pages/LocatorPick";
import { LocatorListPanel, type StagedLocator } from "@/components/pages/LocatorListPanel";
import { ZoomControl } from "@/components/pages/ZoomControl";
import { CompareView } from "@/components/pages/CompareView";
import { PageTreePane } from "@/components/pages/PageTreePane";
import { RegionListPanel } from "@/components/pages/RegionListPanel";
import { DockedPanel, MovablePanel, type PanelPos } from "@/components/ui/panel";
import { RegionOverlay } from "@/components/pages/RegionOverlay";
import { RegionPopover } from "@/components/pages/RegionPopover";
import {
  useBackfillFingerprints,
  useAiSuggestions,
  useCollectElements,
  useCreateArchive,
  useDeleteArchive,
  useDeleteElement,
  usePageCandidates,
  usePageElements,
  usePageLiveness,
  usePageRegions,
  usePageTree,
  usePatchElement,
  usePutCandidates,
  useSavePageRegions,
} from "@/lib/api/hooks";
import { AiSuggestButton } from "@/components/pages/AiSuggestButton";
import { traceRef } from "@/lib/snapshot-ref";
import { api } from "@/lib/api/client";
import type {
  PageRegion,
  RegionBox,
  RegionKind,
  RegionMember,
  ScopedRegion,
} from "@/lib/api/types";
import { useFlag } from "@/lib/use-flag";
import { readNum, writeNum } from "@/lib/memory";
import type { LocatorMarkResult, ProbeResult } from "@/lib/preview/target-outline";
import { iframeDocument, parsePlaywrightSelector, queryInDocumentTree } from "@/lib/preview/target-outline";
import { locatorCandidates, type LocatorCandidate } from "@/lib/locator";
import { hasAiCandidates, type MergedCandidate } from "@/lib/ai-candidates";
import { suggestTemplate, probeTemplate, templateElements, type TemplateSuggestion } from "@/lib/template-locator";
import { num } from "@/lib/format";
import {
  boxOf,
  elementsInRegion,
  FOCUS,
  focusView,
  shouldZoom,
  zoomToFor,
  groupSignature,
  REGION_COLOR,
  REGION_LABEL,
  regionKind,
  regionSignature,
  splitCollected,
  stableSelector,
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

  /**
   * ★ 块与标注属于 **URL**，不属于某一份快照。
   *
   * 所以读写的 key 是 `page_key`（从选中的归档所属节点拿），而不是
   * `archive_key`。`archive_key` 仍然要传 —— 但它只决定**看哪一屏的框**，
   * 不决定"有哪些块"。
   *
   * 这就是旧契约丢掉的那件事：一块可以在快照 A 标过、在快照 B 没标过。
   * 旧契约表达不了"没标过"，只能不列出，于是块数会少。
   */
  const pageKey = useMemo(() => {
    if (!selectedKey) return "";
    for (const host of tree.data?.hosts ?? []) {
      for (const pattern of host.patterns) {
        if (pattern.archives.some((a) => a.archive_key === selectedKey)) {
          return pattern.page_key;
        }
      }
    }
    return "";
  }, [tree.data, selectedKey]);

  const regionsQuery = usePageRegions(pageKey, selectedKey);
  const saveRegions = useSavePageRegions();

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
    existing?: PageRegion;
  } | null>(null);
  /**
   * ★ 缩放：**两个值 + 一个开关**，这是这条功能全部的状态。
   *
   * | 名称 | 是什么 | 什么时候用 |
   * |---|---|---|
   * | 默认比例 | 按当前切块几何现算（`fitScale`），**不存** | **切块后**一律用它 |
   * | 定位比例 `focusScale` | 一个值。自动算的和手动 ± 写的**是同一个** | **点定位后**用它 |
   * | 定位态 `focusing` | 现在是不是"在看某条定位" | 决定上面用哪个 |
   *
   * 规则原文：
   *   · "切块总是默认比例，只有点定位时用定位比例"；
   *   · "点 +/- 手动改的比例和自动算的比例最终保存是一个值"。
   *
   * ★ `focusScale` **不随切块清空**：切走再点定位，用的还是同一个比例
   *   （"我要看细节"与是哪一块无关）。而切块这个动作把 `focusing` 关掉，
   *   于是画面回到该块的完整展示 —— 两件事各归各的，不互相打架。
   *
   * 上一版有四个状态（`zoomByBlock` / `zoomedBlocks` / `zoom` / `wholeZoom`）
   * 加一个三档 if/else，两个真 bug 都出在这里：
   *   · `zoomedBlocks` 按块持久 → 切回去时"一进去就是 100%"；
   *   · `zoomed` 只记布尔不记数值 → 每次重算，可见区一变就从 98% 变 100%。
   */
  const [focusScale, setFocusScale] = useState(0);
  /** 现在是不是"在看某条定位"（决定用定位比例还是默认比例）。 */
  const [focusing, setFocusing] = useState(false);
  /** 整页视图的比例（`0` = 按窗口适配）。与单块视图互不影响。 */
  const [wholeZoom, setWholeZoom] = useState(0);
  /** 工具栏「区域 N」的下拉：存在的块太多、又互相重叠时，按编号找它/删它。 */
  const [regionMenu, setRegionMenu] = useState(false);
  /** 单块视图里"已复制链接"的瞬时反馈（1.5s 后自动收回）。 */
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  /** 采集结果的一句话反馈（成功/失败都说出来，不静默）。 */
  const [collectNote, setCollectNote] = useState<string | null>(null);
  /**
   * 采集出来、**还没落盘**的候选：和已保存的定位走同一个列表，只是排在前面
   * 并标「新」。点它 → 详情列编辑 → 在详情列点保存才写库。
   *
   * ★ 只有**填了名字并保存的**才会写盘。没名字的条目等于"我点过一次采集
   *   按钮"，既不表达判断也不带意图 —— 真实数据里 75 条 name 全空的标注
   *   就是这么来的。所以界面不自动落盘，但不落盘 ≠ 要藏在另一个盒子里。
   */
  const [staged, setStaged] = useState<StagedLocator[]>([]);
  /**
   * 采集成功的计数器（nonce），传给列表的 `revealDrafts`。
   *
   * ★ 列表现在是**已保存在前、草稿在后**（用户第 1 点）。已保存定位多的时候，
   *   新采的草稿仍在下方看不见 —— 靠这个信号把第一条草稿滚进视野。
   * ★ 用递增数字而不是布尔：连着采两次都要滚，布尔第二次不会变化。
   */
  const [collectTick, setCollectTick] = useState(0);
  /** 当前在详情列里编辑的那条未保存行（按 selector 指认，它还没有 id）。 */
  const [stagedActive, setStagedActive] = useState<string | null>(null);
  /**
   * 详情列里**选中**的那条定位候选（标准 CSS）。
   *
   * ★ 空串 = 用候选列表里第一条（置信度最高）。
   *   存"用户选的那一条"而不是存下标：重新采集会换一整批候选，
   *   下标会静默指向另一条；字符串不匹配就退回第一条，不会指错。
   */
  const [activeCandidate, setActiveCandidate] = useState("");
  /**
   * 探针回执：当前这条定位的候选在画布上到底指着谁。
   *
   * ★ 带上 `identity` 一起存：异步回调可能在**换了对象之后**才回来
   *   （iframe load 事件、切块），不带身份就无法判断"这是不是我那一条的结果"，
   *   于是旧结论会挂到新选择上 —— 那正是"会说谎的指标"。
   */
  const [probeState, setProbeState] = useState<{
    identity: string;
    results: ProbeResult[];
  } | null>(null);
  /**
   * 模板集合探针的回执（画家族框用）。
   *
   * ★ 故意**独立**于 `probeState`：那个按 `locator` 字符串索引、形状是
   *   `ProbeResult[]`；这里是 N 个 DOM 节点 + 一条集合结论。混进同一个 state
   *   会让旧结论渲染到新选择上 —— 正是「会说谎的指标」那种错。
   * ★ `key` 用来和当前选中项配对：换了定位 / 换了快照，旧家族框必须消失。
   */
  const [templateProbe, setTemplateProbe] = useState<{
    key: string;
    elements: Element[];
    total: number;
    capped: boolean;
  } | null>(null);
  /**
   * 探针的**重验计数器**。
   *
   * ★ 递增它就等于"请重新验一次"。存在的理由见 `pickCandidate`：
   *   页面 DOM 自己变了的时候，没有任何依赖会变，只能靠人点一下来触发。
   */
  const [probeNonce, setProbeNonce] = useState(0);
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
  /**
   * 对比态的目标归档（空串 = 不在对比）。
   *
   * ★ 提到这里是因为**好几处 effect 要用它当依赖**：画布在对比态整块不渲染，
   *   进出对比会让 `stageRef` 指向新节点，尺寸必须重新量。放在后面声明
   *   就会被前面的 effect 提前引用（`used before its declaration`）。
   */
  const cmpKey = route.params.get("cmp") ?? "";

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
    /*
      ★ 换归档 / 退出对比时把整页比例**复位到默认适配**。

        用户报的现象：退出对比后整页视图没有回到默认大小。
        原因就是 `wholeZoom` 是普通 state，退出对比只改了路由，
        没有任何东西把它复位 —— 于是停在对比时调过的比例上。

      ★ 单块视图的 `focusScale` 是**故意跨切块保存**的（见它的声明处），
        这里不动它：它是"我要看细节"这个意图，换归档才该清。
    */
    setWholeZoom(0);
    setFocusScale(0);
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
  //
  // ★ 依赖里必须有 `cmpKey`（进出对比）：
  //   `ArchiveCanvas` 在对比态是**整块不渲染**的（`{cmpKey ? null : ...}`）。
  //   退出对比时画布重新挂载 → `stageRef.current` 指向一个**全新的 DOM 节点**，
  //   而旧的 `ResizeObserver` 观察的是已经被卸载的那个。于是 `stage` 停在
  //   对比态的值上，整页比例看起来"没恢复默认"——实际是**尺寸没重新量**，
  //   拿旧尺寸算出来的适配比例当然不对。
  //   实测表现：退出对比后 `wholeZoom` 已经是 0，但 `pageScale` 仍是 0.5
  //   （0.5 恰好是 `stage` 为 0×0 时的兜底值），页面停在 50%。
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = () => setStage({ w: el.clientWidth, h: el.clientHeight });
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    measure();
    return () => ro.disconnect();
  }, [selectedKey, selected, cmpKey]);

  // ★ 标注要精确到元素：小窗口下 2048 宽的页面点不准，所以给一个 1:1 开关
  //   （此时靠外层滚动看局部，不做拖拽平移 —— 拖拽会和标注点选冲突）。
  // ★ 只缩不放：放大到 >100% 是把 iframe 布局结果按像素拉伸，字会糊。
  //   窗口比页面还宽时保持 1:1 居中（留白比糊字好）。
  const pageScale =
    stage.w > 0 && stage.h > 0
      ? Math.min(1, (stage.w - 24) / vw, (stage.h - 24) / vh)
      : 0.5;
  /**
   * 整页视图**实际生效**的比例。
   *
   * 优先级：手动调过 → 用它；否则用默认适配（`pageScale`）。
   */
  const wholeScale = wholeZoom > 0 ? wholeZoom : pageScale;
  /** 整页比例的步进：与单块视图同一套规则（按十位取整）。 */
  const stepWholeZoom = (dir: 1 | -1) => {
    const pct = Math.round(wholeScale * 100);
    const next = dir > 0 ? Math.floor(pct / 10) * 10 + 10 : Math.ceil(pct / 10) * 10 - 10;
    setWholeZoom(Math.max(0.2, Math.min(2, next / 100)));
  };

  /**
   * 块的两份视角，**必须分开**：
   *
   * - `real`：页面级真身（跨全部快照，一份）。保存时要用它带**全集**，
   *   否则"整体替换"会把别的快照里标过的块当成"没传"删掉。
   * - `saved`：本快照视角（只有在这一屏有几何的那些）。绘制、列表、翻页只能
   *   用它 —— 真身里没有"当前框"这个概念。
   *
   * 差集就是"这一屏没标注过的块"。它必须能被看见（见下面的 `onlyElsewhere`），
   * 否则界面上的块数会比页面实际少，而那是个**看不出来的谎**。
   */
  const real: PageRegion[] = useMemo(() => regionsQuery.data?.regions ?? [], [regionsQuery.data]);
  const scopedAll: ScopedRegion[] = useMemo(() => regionsQuery.data?.view ?? [], [regionsQuery.data]);
  /**
   * ★ 类型上把 `box` 收窄成非 null：`filter` 不会帮 TS 收窄，
   *   而"能画框的那些"在这个页面里无处不在（`focused.box.w`、`region.box.x`…）。
   *   不收窄就只有两种下场：到处 `!`（那是把断言当文档），或者到处判空
   *   （那些分支永远进不去，是死代码）。
   */
  const saved = useMemo(
    () => scopedAll.filter((r): r is ScopedRegion & { box: RegionBox } => r.box !== null),
    [scopedAll],
  );
  /** 页面里有、但这一屏没框的块：不绘制，但要在界面上说出来。 */
  const onlyElsewhere = useMemo(
    () => scopedAll.filter((r) => r.box === null),
    [scopedAll],
  );

  // -------------------------------------------------------------------------
  // 跨快照对比（P3-3）
  // -------------------------------------------------------------------------
  //
  // URL 契约：`#/pages?arch=<当前屏>&cmp=<另一屏>`。**用查询参数不用路径段**
  // （与 `arch` / `region` 同一套）。`arch` 是基准（之前），`cmp` 是现在。
  //
  // ★ 对比态与单块视图互斥：单块视图是"看这一块"，对比是"看两屏的差异"。
  //   同时开会让「哪一屏的哪一块」失去唯一答案。
  //
  // ★ 这里**不再**取 `usePageDiff`：块级几何对比（「差异」tab）已移除 ——
  //   它只比标注框的位置尺寸，而真实数据里 6 个页面各只有 1 块、且右侧常常
  //   是未归档的 trace 快照（没有标注框），于是那一栏恒定为空。
  //   后端的 `/diff` 接口保留（MCP 与其它调用方仍在用），只是界面不再入口它。
  /** 这一页名下的其它归档（对比时可选）。 */
  const siblingArchives = useMemo(
    () => (selected?.pattern.archives ?? []).filter((a) => a.archive_key !== selectedKey),
    [selected, selectedKey],
  );
  const [compareOpen, setCompareOpen] = useState(false);
  /**
   * 退出对比 / 进出单块视图时把整页比例复位。
   *
   * ★ 依赖必须是 `focusedSignature` 而不是 `cmpKey`：
   *
   *   第一版写的是 `useEffect(..., [cmpKey])`，但它不生效 —— 退出对比时
   *   `cmpKey` 从 `"c692..."` 变成 `""`，确实变了，可**下一步**再进单块视图
   *   又会让它保持 `""`；真正拿到"退出"那一刻的是 route 整体变化。
   *   更关键的是：对比态与非对比态**都可能**是 `cmpKey === ""`，
   *   用它的值判断"是不是刚退出"本身就分不清。
   *
   *   换成依赖 `focusedSignature + cmpKey + selectedKey` 三个一起：
   *   任何一次真的换了视图（进/出对比、进/出单块、换归档）都会重跑，
   *   而同一个视图内的普通重渲染不会。
   */
  useEffect(() => {
    setWholeZoom(0);
  }, [cmpKey, selectedKey]);
  // 默认挑最近的那一屏（siblingArchives 是升序，所以取最后一个）
  useEffect(() => {
    if (!compareOpen || cmpKey || siblingArchives.length === 0) return;
    const latest = siblingArchives[siblingArchives.length - 1];
    if (!latest) return;
    navigate(`/pages?arch=${selectedKey}&cmp=${latest.archive_key}`);
  }, [compareOpen, cmpKey, siblingArchives, selectedKey]);

  /**
   * 右屏的**虚拟引用**（`trc:…`）。
   *
   * ★ 为什么不复用 `cmpKey`：`cmpKey` 进 URL 是为了"分享链接"，
   *   而虚拟引用**不该**进 URL —— 它指向的 trace 可以被删，
   *   存进链接的临时视图过几天就成了打不开的死链接。
   *   所以虚拟选择只活在组件状态里，刷新即回到默认。
   */
  const [compareRightRef, setCompareRightRef] = useState<string | null>(null);

  /**
   * 对比页里「添加 DOM 页面」的开关。
   *
   * ★ 与页头那个 `dialogOpen` **必须分开**：两个入口的后果完全不同 ——
   *   页头那个会**归档**（写盘 + 进目录树 + 跳转），对比页这个只把快照
   *   拼成 `trc:` 引用加进本次对比。共用一个开关会让"我点了添加，
   *   为什么库里多了一份归档"随时踩到。
   */
  const [compareAddOpen, setCompareAddOpen] = useState(false);

  /**
   * 对比弹框里整页采集的忙闲与回话。
   *
   * ★ 与切块页的 `collectNote` **分开**：那两个回话各自对应不同的范围
   *   （"这一块" vs "整页"）。共用一个槽位会出现"我在对比弹框里点采集，
   *   切块页那边弹出一句关于某一块的话"，读起来像是在说另一件事。
   */
  const [compareCollecting, setCompareCollecting] = useState(false);
  const [compareCollectNote, setCompareCollectNote] = useState<string | null>(null);

  /**
   * 对比弹框**左屏**的 iframe。
   *
   * ★ 必须与主画布的 `iframeRef` 分开：对比态下主画布是刻意不渲染的
   *   （`compareActive ? null : ...`），它的 ref 永远是 null。
   *   整页采集要读的是左屏那一份 DOM。
   */
  const compareLeftIframe = useRef<HTMLIFrameElement | null>(null);

  /**
   * 对比态是否打开：URL 里有 `cmp`，**或**用户点了对比但还没有归档可选。
   *
   * ★ 必须有这个派生量：右侧选虚拟快照时 URL 里没有 `cmp`，
   *   但对比视图已经在画左屏了。继续用 `cmpKey` 判断会让主画布也渲染 ——
   *   同一个页面出现两个 iframe，滚动位置与描框各说各话。
   */
  const compareActive = Boolean(cmpKey) || (compareOpen && !cmpKey);

  // 退出对比 / 换左屏时清掉虚拟引用 —— 否则旧选择会挂在新页面上，
  // 表现为"我明明没选，右侧却是另一份快照"。
  useEffect(() => {
    setCompareRightRef(null);
  }, [cmpKey, selectedKey, compareOpen]);

  /**
   * 单块视图：URL 里带 `region=<signature>`。
   *
   * 用 **signature** 不用 id —— id 只在一次切分里唯一，换快照/换归档就失效；
   * 分享出去的链接要指向"同一块"而不是"第 3 块"。
   */
  const focusedSignature = route.params.get("region") ?? "";
  /** ★ 从 `scopedAll` 找，不是从 `saved`：这块可能在别的快照里才标过。 */
  const focused = focusedSignature
    ? scopedAll.find((r) => r.signature === focusedSignature) ?? null
    : null;
  const focusedBox = focused?.box ?? null;
  /**
   * URL 指了区域但这页根本没有（删了）。
   *
   * ★ 和"这块在这一屏没标注过"是**两件事**：前者要人说"块不存在"，
   *   后者要人说"块在，这屏没框"。合成一条提示会让人去别处找一块其实还在的块。
   */
  const focusMissing = focusedSignature !== "" && !regionsQuery.isLoading && !focused;
  /** 块在、但这屏没量过它的框：不能画，也不能采集。 */
  const focusNoBox = focused !== null && focusedBox === null;
  const focusIndex = focused ? saved.findIndex((r) => r.id === focused.id) : -1;
  const exitFocus = () => navigate(`/pages?arch=${selectedKey}`);

  // -------------------------------------------------------------------------
  // 定位（单块视图右侧两列）
  // -------------------------------------------------------------------------

  const locatorsQuery = usePageElements(pageKey);
  const collect = useCollectElements();
  const patchLocator = usePatchElement();
  const removeLocator = useDeleteElement();
  const putCandidates = usePutCandidates();
  const allLocators = locatorsQuery.data?.locators ?? [];

  /**
   * 对比视图里**左屏（旧）那份快照的采集候选**。
   *
   * ★ 只在对比态启用（`enabled` 由 `archiveKey` 非空控制）：单块视图不需要
   *   整个分区的候选全文（几十 KB），拉它纯属浪费。
   * ★ key 带 `archive_key`：换左屏就是另一批候选，只带 pageKey 会读到上一屏的
   *   —— 那看起来完全正常，只是全错。
   */
  const compareCandidatesQuery = usePageCandidates(pageKey, cmpKey ? selectedKey : "");

  /** 对比视图里选中的定位（按 selector 指认：采集来源的 id 是合成的）。 */
  const [compareLocatorSel, setCompareLocatorSel] = useState<string | null>(null);

  // 退出对比 / 换屏时清掉选中 —— 否则旧选中项会挂在新屏的列表上，
  // 表现为"我明明没点，却有一条高亮着"。
  useEffect(() => {
    setCompareLocatorSel(null);
  }, [cmpKey, selectedKey]);

  /**
   * 把这条草稿的候选**上报到非正式层**（`pages/{pk}/candidates.json`）。
   *
   * ★ 为什么在这里上报而不是在「采集」那个动作里：采集只把元素放进草稿列表
   *   （`staged`），**没有落盘**；上报的键是身份 selector，而那时这条还没有
   *   任何正式数据与之对应。放在保存成功之后，"已保存的每一条都能读到它的
   *   候选"这个不变量才成立（后端复算兜底也是按 `locators.json` 挑元素的）。
   *
   * ★ **失败不阻断保存**：`locators.json` 在这一步之前已经写成功了。为了
   *   一次附加上报把"保存失败"显示给用户，等于让人以为他的定位没存进去 ——
   *   而那是我能制造的最严重的误报。所以只 warn（`console.warn`），
   *   后续由后端复算兜底（`services_candidates.ensure_candidates`）。
   *
   * ★ **不 await**：保存已经完成，界面该立刻回到"已保存"状态。等一个附加
   *   上报会让保存按钮多转几百毫秒，而那个等待换不来任何可见结果。
   */
  const reportCandidates = (
    item: StagedLocator,
    archiveKey: string,
  ) => {
    if (!pageKey || !archiveKey) return;
    const cands = (item.locator_candidates ?? []).filter(
      // ★ 模板候选（basis="template"）不上报：它不是"一条 CSS"，求值方式也不同
      //   （要按变量绑定后逐实例验）。混进来会让读侧把它当普通定位展示，
      //   而人点它拿不到一条可移植选择器。
      (c) => c.locator && c.basis !== "template",
    );
    if (!cands.length) return;
    putCandidates.mutate(
      {
        pageKey,
        body: {
          archive_key: archiveKey,
          source: "collect",
          elements: [
            {
              selector: item.selector,
              tag: item.tag,
              text: item.text,
              candidates: cands.slice(0, 16).map((c) => ({
                locator: c.locator,
                confidence: c.confidence,
                basis: c.basis,
                why: c.why ?? "",
              })),
            },
          ],
        },
      },
      {
        onError: (e) => {
          // 只 warn：保存已经成功了，见上面那条注释
          console.warn("定位候选上报失败（不影响已保存的定位）", e);
        },
      },
    );
  };

  /**
   * 定位失效检测。
   *
   * ★ **不自动跑**。它要读一整份归档 DOM（实测 103 ms 建树 + 49 ms 检测
   *   75 条），每次切块都自动跑就是白烧 CPU；更重要的是"检测结论"是一份
   *   需要人看的报告，自动刷新会让人看到数字自己跳，却不知道什么时候变了。
   *   所以：点「检查」才跑，后来切快照（key 里带 archiveKey）会自然重查。
   *
   * ★ 用 `livenessTick` 做手动开关：`enabled` 一旦为 true，切快照仍会按新
   *   key 重新查 —— 那是对的（换了快照就是新问题）。而"还没检查过"这个
   *   初始状态必须能被表达出来，不能一进来就显示"全部正常"。
   */
  const [livenessOn, setLivenessOn] = useState(false);
  const livenessQuery = usePageLiveness(pageKey, selectedKey, livenessOn, focused?.id ?? "");
  const backfill = useBackfillFingerprints();
  const [backfillNote, setBackfillNote] = useState<string | null>(null);

  const handleCheckLiveness = () => {
    if (!livenessOn) setLivenessOn(true);
    else void livenessQuery.refetch();
  };

  /**
   * 补算指纹。先 dryRun 问一句"能补几条"，确认值得做再真正写盘。
   *
   * ★ 为什么不直接写：它会改 `locators.json`。默认就写盘的按钮，一次好奇的
   *   点击就会动掉别人辛苦标的判断依据。
   * ★ 也不弹确认框：dryRun 的返回本身就带 `would_fill`，直接把它显示在
   *   汇总条里，人看着数字再点一次，比一个"确定吗"的对话框有用。
   *
   * ★ dryRun 走 `api` 直连、不走 `backfill.mutateAsync`：同一个 mutation
   *   实例连调两次 `mutateAsync`，第二次会顶掉第一次的调用上下文，而
   *   `onSuccess` 里的 invalidate 会在两次之间触发重查 —— 实测表现是
   *   界面上报 `ApiError: [object Object]`（错误对象被 `String()` 拍平），
   *   而直接打接口三次全部 200。dryRun 本来就不需要 invalidate（它不写盘），
   *   所以直连是更准确的表达。
   */
  const handleBackfill = async () => {
    setBackfillNote(null);
    try {
      const probe = await api.pageBackfillFingerprints(pageKey, selectedKey, true);
      const would = probe.would_fill ?? 0;
      if (would === 0) {
        setBackfillNote(
          `没有可补的（已有指纹 ${probe.already_had} 条；其余 ${probe.would_skip ?? 0} 条在这份快照上找不到唯一元素）`,
        );
        return;
      }
      const done = await backfill.mutateAsync({
        pageKey,
        archiveKey: selectedKey,
        dryRun: false,
      });
      const left = done.still_missing ?? 0;
      setBackfillNote(
        `补了 ${done.filled ?? 0} 条指纹` +
          (left > 0
            ? `；仍有 ${left} 条没有（多半是不同元素共用一个 selector，或这一屏根本找不到）`
            : "；全部补齐"),
      );
      if (livenessOn) void livenessQuery.refetch();
    } catch (e) {
      // ★ 别用 `String(e)`：ApiError 的 message 可能是对象，拍平后只剩
      //   `[object Object]`，等于什么都没说。把状态码也带出来。
      const anyErr = e as { status?: number; code?: string; message?: unknown };
      const parts = [
        anyErr?.status ? `HTTP ${anyErr.status}` : "",
        anyErr?.code && anyErr.code !== "http_200" ? anyErr.code : "",
        typeof anyErr?.message === "string"
          ? anyErr.message
          : JSON.stringify(anyErr?.message ?? e),
      ].filter(Boolean);
      setBackfillNote(`补算失败：${parts.join(" · ") || "未知错误"}`);
    }
  };
  /** 只看当前这块的定位：区域是容器，定位属于容器。 */
  const regionLocators = useMemo(
    () => (focused ? allLocators.filter((l) => l.region_id === focused.id) : []),
    [allLocators, focused],
  );
  /**
   * 失去容器的标注（`region_id === ""`，块被删过）。
   *
   * ★ 它们必须能被看见：那是人挑出来的判断，块删了不等于判断作废。
   *   只显示条数、不做归属 —— 归属要人重新选一块，那是编辑动作。
   */
  const orphanLocators = useMemo(
    () => allLocators.filter((l) => l.region_id === ""),
    [allLocators],
  );
  const [activeLocatorId, setActiveLocatorId] = useState<string | null>(null);
  const activeLocator = regionLocators.find((l) => l.id === activeLocatorId) ?? null;
  /**
   * 详情列正在编辑的那条未保存行。
   *
   * ★ 和 `activeLocator` **互斥**：详情面板只有一个，两样都对上会出现
   *   "上面的字段是这条、按钮保存的是另一条"。两个 setter 都成对清对方。
   */
  const stagedItem = staged.find((s) => s.selector === stagedActive) ?? null;

  /**
   * 这一页/这一屏的 AI 候选（T6-6 的数据来源）。
   *
   * ★ 取的是 `partition`（该归档**所有 region 分区聚合后**的一份），
   *   再按"当前详情列正在看的那条"过滤 —— 混排发生在详情面板里，
   *   面板一次只显示一个元素，把 300 条全塞进去是白算。
   * ★ `partition == null` 是**正常状态**（这一屏还没分析过），不是错误：
   *   界面上就是"没有 AI 候选"，不显示任何红条。
   */
  const aiSuggestions = useAiSuggestions(pageKey, selectedKey);
  /**
   * 当前详情对象对应的 AI 候选。
   *
   * ★ 配对用**身份 selector**（`identity_sel` ↔ `staged.selector` /
   *   `locator.selector`）：AI 那边拿到的就是这个字符串（请求里的
   *   `identity_sel` 就是 `stableSelector()` 的结果），所以配对是**同一个值**，
   *   不需要靠文本或位置去猜。
   * ★ `items` + `unverified_items` **都要**：`multi` 就住在后者里，
   *   只取 `items` 会把"命中多个"那条整条丢掉（M6 语义第 1 条）。
   */
  const aiCandidatesForDetail = useMemo(() => {
    const part = aiSuggestions.data?.partition;
    if (!part) return null;
    const identity = stagedItem?.selector ?? activeLocator?.selector ?? "";
    if (!identity) return null;
    const all = [...(part.items ?? []), ...(part.unverified_items ?? [])];
    const mine = all.filter((i) => i.identity_sel === identity);
    return hasAiCandidates(mine) ? mine : null;
  }, [
    aiSuggestions.data,
    stagedItem?.selector,
    activeLocator?.selector,
  ]);

  /**
   * 单条 AI 分析的上下文（v3 层级③）。
   *
   * ★ 与上面的整块「AI 生成」是**两条独立的路径**：
   *   - 整块：一次分析这块的全部草稿，产出「每个元素一条」。
   *   - 单条：只分析详情栏这一条，可反复点（`v3 §12.4`：
   *     「单元素（层级③）可重复生成，追求更高稳定性」）。
   *
   * ★ 身份 selector 取 `staged.selector ?? locator.selector`：草稿和已保存行
   *   用的是同一个值（`stableSelector()` 的结果），所以配得上、也不用分支。
   *
   * ★ 没有 `focused`（没选中块）时给 `null` —— 后端 `region_id` 必填，
   *   而且证据组装要按块取几何。与其编一个空 region，不如让按钮不出现。
   */
  const aiAnalyzeDetail = useMemo(() => {
    const identitySel = stagedItem?.selector ?? activeLocator?.selector ?? "";
    if (!pageKey || !selectedKey || !focused || !identitySel) return null;
    /*
      ★ 候选只在**草稿**上有（`StagedLocator.locator_candidates`）。
        已保存行的候选是现算的（`savedCandidates`），但那条路径已经给
        `candidates` 传过一份了，这里不重复取 —— 单条分析的价值是"让 AI
        重新走一遍"，不是"把前端候选再给一遍"。
    */
    const cands = (stagedItem?.locator_candidates ?? [])
      .filter((c) => c.locator && c.basis !== "template")
      .slice(0, 8)
      .map((c) => ({ selector: c.locator, basis: c.basis, why: c.why ?? "" }));
    return {
      pageKey,
      archiveKey: selectedKey,
      regionId: focused.id,
      identitySel,
      tag: stagedItem?.tag ?? activeLocator?.tag ?? "",
      text: stagedItem?.text ?? activeLocator?.text ?? "",
      candidates: cands,
      /**
       * 分析完刷新候选：单条结果也落 `ai_suggestions.json`，
       * 所以和整块生成走同一个失效入口。
       */
      onDone: () => {
        void aiSuggestions.refetch();
        void locatorsQuery.refetch();
      },
    };
  }, [
    pageKey,
    selectedKey,
    focused,
    stagedItem,
    activeLocator,
    aiSuggestions,
    locatorsQuery,
  ]);

  /**
   * 已保存行的候选：**按当前这份快照现算**，不落盘。
   *
   * ★ 为什么现算而不是存下来：`locators.json` 里只有身份 selector
   *   （nth 结构选择器，拿去别处用不了）。候选是"同一个元素的几种独立写法"，
   *   本来就没有进存储契约 —— 改 `locators.json` 形状属于单独的阶段
   *   （见 docs/locator-strategy-review.md §7），不在这一轮。
   *
   * ★ 为什么结果稳定：同一个生成器 + 同一份 DOM ⇒ 同一批候选。所以
   *   "保存前看到的候选"和"保存后刷新的候选"逐字相同，人不会觉得东西丢了。
   *
   * ★ 算不出来（元素已经不在这份快照里）就返回空列表，让面板**明说**
   *   而不是造一条假候选 —— 假候选会换来一个恒亮的绿勾。
   */
  const [savedCandidates, setSavedCandidates] = useState<LocatorCandidate[] | null>(null);
  useEffect(() => {
    const frame = iframeRef.current;
    if (!activeLocator || stagedItem) {
      setSavedCandidates(null);
      return;
    }
    const compute = () => {
      const doc = iframeDocument(frame);
      const parsed = parsePlaywrightSelector(activeLocator.selector);
      if (!doc || !parsed) {
        setSavedCandidates([]);
        return;
      }
      const el = queryInDocumentTree(doc, parsed);
      if (!el) {
        setSavedCandidates([]);
        return;
      }
      try {
        setSavedCandidates(locatorCandidates(el));
      } catch {
        setSavedCandidates([]);
      }
    };
    compute();
    if (!frame) return;
    // 归档页在 load 之后才有元素；和描框、探针同一个时机，不另起定时补测
    frame.addEventListener("load", compute);
    return () => frame.removeEventListener("load", compute);
  }, [activeLocator?.id, activeLocator?.selector, selectedKey, stagedItem]);

  /**
   * 要送去画布验一遍的那批候选：**当前详情列正在看的那一条**的候选。
   *
   * ★ 只给一条的候选集，不给全部 75 条。人一次只看一条，
   *   全验是 9.8ms 买一个没人看的结论。
   * ★ 已保存行也验（`activeLocator`）：它们才是"资产"，更需要知道还指不指得准。
   *   候选来自 `savedCandidates`（现算）；一条都算不出来时退回身份 selector ——
   *   那时结论会是"找不到"或"唯一命中"，都不算说谎，只是样本少一条。
   */
  const probeInput = useMemo(() => {
    if (stagedItem) {
      const cands =
        stagedItem.locator_candidates?.map((c) => c.locator) ??
        (stagedItem.locator ? [stagedItem.locator] : []);
      const uniq = Array.from(new Set(cands.filter(Boolean)));
      if (!uniq.length) return null;
      return { identity: stagedItem.selector, candidates: uniq, nonce: probeNonce };
    }
    if (activeLocator) {
      const fromSaved = Array.from(
        new Set((savedCandidates ?? []).map((c) => c.locator).filter(Boolean)),
      );
      return {
        identity: activeLocator.selector,
        candidates: fromSaved.length > 0 ? fromSaved : [activeLocator.selector],
        nonce: probeNonce,
      };
    }
    return null;
  }, [stagedItem, activeLocator, savedCandidates, probeNonce]);

  /**
   * 点一条候选 → 换选中，并**重新验一次**。
   *
   * ★ 为什么要 bump 一个 nonce：探针的结论可能因为两个原因过期 ——
   *   ①换了候选；②**页面 DOM 自己变了**（归档页允许脚本运行）。
   *   第一种靠 `candidates` 数组变化就能感知，第二种**没有任何依赖会变**，
   *   于是会一直显示上一次的结论。实测就是这么踩到的：把目标元素的 `href`
   *   删掉、再点候选，界面照样显示两个「唯一命中」——一个会说谎的指标。
   *   点一次就重验一次，是这里唯一可靠的时机。
   */
  const pickCandidate = useCallback((c: LocatorCandidate) => {
    setActiveCandidate(c.locator);
    /*
      ★ T6-8 `from_ai` 的来源：人**采纳**了一条 AI 候选。
        生成 ≠ 采纳：生成是让 AI 提建议，采纳是人的判断。所以来源字段
        只在这里打 —— 在 `AI 生成` 成功时打等于替人做了决定。
      ★ 打的时机是"点到它"，不是"保存"，因为草稿（`staged`）也可能要带
        这个标记一路走到保存（见 `saveStaged`）。
    */
    const ai = (c as MergedCandidate).ai;
    if (ai && stagedActive) {
      setStaged((prev) =>
        prev.map((s) =>
          s.selector === stagedActive
            ? { ...s, from_ai: true, ai_suggestion_key: ai.key }
            : s,
        ),
      );
    }
    setProbeNonce((n) => n + 1);
  }, [stagedActive]);

  /**
   * 详情列的模板集合探针回执 → 交给画布画家族框。
   *
   * ★ 只保留**当前选中项**的结果：`identity` 用 selector/草稿 selector 指认。
   *   异步回调（点「验一遍」后 setTimeout）可能在换了对象之后才回来，
   *   不校验就会把上一族的框画到新选择上。
   */
  const handleTemplateProbe = useCallback(
    (r: {
      fields: import("@/lib/api/types").TemplateFields;
      probe: import("@/lib/template-locator").TemplateProbe;
    }) => {
      const identity = stagedItem?.selector ?? activeLocator?.selector ?? "";
      if (r.probe.state !== "set" || !r.probe.concrete?.length) {
        setTemplateProbe(null);
        return;
      }
      /*
        ★ 不能用 `x instanceof Element` 过滤：这些节点来自 **iframe 自己的文档**，
          它的 `Element` 构造函数是另一个 realm 的，跨 realm 的 instanceof
          **恒为 false** —— 结果是"探针明明命中 7 个，家族框一个都不画"，
          而且不报任何错。（同一处坑在 target-outline.runQuery 里已经踩过。）
          用 nodeType === 1 判定：原始值，跨 realm 可靠。
      */
      const els = r.probe.concrete
        .map((c) => c.el)
        .filter((e): e is Element => !!e && (e as Node).nodeType === 1);
      if (els.length === 0) {
        setTemplateProbe(null);
        return;
      }
      setTemplateProbe({
        key: `${identity}|${r.fields.expression}|${r.probe.selected}`,
        elements: els,
        total: r.probe.selected,
        capped: r.probe.capped,
      });
    },
    [stagedItem?.selector, activeLocator?.selector],
  );

  /** 详情列当前用的 iframe 文档（模板探针求值用，面板自己不碰 DOM）。 */
  const templateDocRef = useCallback(() => {
    const frame = iframeRef.current;
    return frame ? iframeDocument(frame) : null;
  }, []);

  /**
   * 让详情列拿到**真实的** Document。
   *
   * ★ 不能每次渲染直接 `iframeRef.current.contentDocument`：首次渲染时 iframe
   *   还没挂载（`current === null`），而归档页 load 之后才拿到文档 —— 不订阅
   *   load 的话，面板拿到的永远是 null，点「验一遍」只会报"读不到文档"，
   *   而那是假的（文档明明在）。与描框/探针用同一个时机，不另起定时补测。
   */
  const [templateDoc, setTemplateDoc] = useState<Document | null>(null);
  useEffect(() => {
    const frame = iframeRef.current;
    if (!frame) {
      setTemplateDoc(null);
      return;
    }
    const sync = () => setTemplateDoc(iframeDocument(frame));
    sync();
    frame.addEventListener("load", sync);
    return () => frame.removeEventListener("load", sync);
    /*
      ★ 依赖里必须有 `selected`（与画布测尺寸那个 effect 同理）：首帧渲染时
        `ArchiveCanvas` 还没挂载，`iframeRef.current` 是 null —— 只依赖
        `selectedKey`/`focusedSignature` 的话这一轮就永久错过了，
        `templateDoc` 停在 null，点「验一遍」永远报"读不到 iframe 文档"，
        而文档明明在。实测踩到：探针恒为 unsupported。
    */
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedKey, focusedSignature, selected, cmpKey]);


  /**
   * 存量升级：从**本块已保存的同形状行**合成一份模板建议。
   *
   * ★ 不造多选交互：一个按钮，用列表里现成的数据算。
   * ★ 已保存行只存了身份 selector（nth 结构式），拿它当"共享锚点"没有意义 ——
   *   所以这里**回到实时 DOM** 把每一行解析成元素、再算候选，用真正的
   *   候选锚点（`.display-name` 这类）去判「是不是同一族」。不这么做的话
   *   候选集合恒为空，`suggestTemplate` 永远返回 null —— 界面会一直说
   *   "没检测到同模板元素"，那是一句假话。
   * ★ 返回的建议 `label` 为空，仍要人命名并点保存；算法不替人做语义判断。
   */
  const handleSuggestTemplate = useCallback((): TemplateSuggestion | null => {
    const doc = templateDocRef();
    if (!doc) return null;
    const items = [];
    for (const l of regionLocators) {
      const parsed = parsePlaywrightSelector(l.selector);
      if (!parsed) continue;
      const el = queryInDocumentTree(doc, parsed);
      if (!el) continue;
      let cands: { locator: string; basis: string }[] = [];
      try {
        cands = locatorCandidates(el).map((c) => ({ locator: c.locator, basis: c.basis }));
      } catch {
        cands = [];
      }
      // 文本以**这一屏现读**为准：存下来的 text 可能来自另一份快照
      const liveText = (el.textContent ?? "").replace(/\s+/g, " ").trim();
      /*
        ★ 查「文本是否也存在于某个属性里」。有的话建议器会优先给**属性类 +
          标准 CSS**（更可移植），而不是 XPath 文本谓词。
          实测本仓库真实归档：`div.file-name` 10/11 带 `title` 且与文本相同。
        只查语义稳定的几个属性；`class`/`style` 不算（前者是锚点、后者会变）。
      */
      let textAttr: { name: string; value: string } | null = null;
      for (const a of ["title", "data-name", "aria-label", "alt"]) {
        const av = el.getAttribute(a);
        if (av && av.replace(/\s+/g, " ").trim() === liveText) {
          textAttr = { name: a, value: av };
          break;
        }
      }
      items.push({
        tag: l.tag,
        text: liveText || l.text,
        locator_candidates: cands,
        text_attribute: textAttr,
      });
    }
    return suggestTemplate(items);
  }, [regionLocators, templateDocRef]);

  /**
   * 描框：`outlineAll` 控制"这块的全部定位都描"还是"只描选中的那条"。
   * `markResult` 是描框的**回执**：标上几条、哪几条没标上。
   *
   * ★ 连线（`LocatorLinkOverlay` / `hoveredLocatorId`）已被**去掉**：
   *   一条实线加一条虚线，横穿画布，在密集列表上比框本身还显眼，而它表达的
   *   信息（"这个框对应这一行"）用**编号**表达更省地方也更快 ——
   *   现在靠"框上的数字 = 列表里的数字"对上，不再画任何线。
   */
  /*
    ★ 只有 `toggleOutlineAll` 在界面里用：这个开关**只由人点**。
      程序里不调 `set`（曾经在采集成功后自动打开过，见下面 `handleCollect` 的说明）。
  */
  const [outlineAll, , toggleOutlineAll] = useFlag("pages-outline-all", false);

  /**
   * 「描框」打开时，这一块里**其余**模板定位各自的整族（用户报的问题）。
   *
   * ★ 用户原话：「切换到其他元素点击后，这个多命中元素在描框状态下只有一个框显示」。
   *   实测复现：选中一条草稿行 + 打开描框 → `locnum=37`（1 已保存 + 36 草稿），
   *   但 `family=0`。那条覆盖 10 个 `div.file-name` 的模板定位，只显示了它自己
   *   **一个**身份框 —— 看起来像个单元素定位。
   *
   * ★ 根因：整族数据只跟**当前选中项**走（来自详情列探针）。选中的是别人时，
   *   没有人为这条模板算整族。而「描框」的语义是「把这块的全部定位都圈出来」，
   *   一条覆盖整族的定位若只画 1 个框，它表达的就不是它自己。
   *
   * ★ 只在**开关打开**时算（关着只描选中项，这是既有语义）。
   * ★ 当前选中那条**排除在外**：它已经由详情列探针精确算出（含正则过滤），
   *   再画一次会给同一族挂两个 `×N` 徽章。
   * ★ 用 `probeTemplate` 同一个函数算，不另写一套求值 —— 否则同一族在
   *   「选中时」和「描框时」会显示两个不同的 N。
   */
  const otherTemplateSets = useMemo(() => {
    if (!outlineAll || !templateDoc) return [];
    const skipId = activeLocatorId;
    const skipSel = stagedActive;
    const out: { key: string; elements: Element[]; total: number; capped: boolean }[] = [];
    for (const l of regionLocators) {
      if (!l.template) continue;
      if (l.id === skipId) continue;
      const r = probeTemplate(templateDoc, l.template);
      if (r.state !== "set" || !r.concrete?.length) continue;
      const els = r.concrete
        .map((c) => c.el)
        .filter((e): e is Element => !!e && (e as Node).nodeType === 1);
      if (els.length === 0) continue;
      out.push({
        key: `outline:${l.id}:${r.selected}`,
        elements: els,
        total: r.selected,
        capped: r.capped,
      });
    }
    // `skipSel` 目前只影响草稿行（模板只挂在已保存定位上），保留给将来扩展
    void skipSel;
    return out;
  }, [outlineAll, templateDoc, regionLocators, activeLocatorId, stagedActive]);
  const [markResult, setMarkResult] = useState<LocatorMarkResult | null>(null);

  /**
   * 换一条定位时把「选中的候选」清回默认（= 置信度第一条）。
   *
   * ★ 依赖用 `stagedActive`/`activeLocatorId` 而不是 `stagedItem`：
   *   后者每次 `staged` 变化都是新对象，会导致"刚点第 2 条候选就被重置"。
   */
  useEffect(() => {
    setActiveCandidate("");
    // 换了选中项 / 换了快照 → 旧家族框必须消失，否则会挂在上一条的元素上
    setTemplateProbe(null);
  }, [stagedActive, activeLocatorId, selectedKey]);

  /**
   * 探针回执 → 只保留**当前这条**的结果。
   *
   * ★ 判据是 `identity` 相等：异步回调（iframe load、切块重算）可能在换了
   *   对象之后才回来。不校验就会把上一条的结论显示在这一条上 ——
   *   而"这条候选指得准"这种结论错了，人会拿它去写自动化脚本。
   */
  const probeResults = useMemo(() => {
    if (!probeInput || !probeState) return null;
    if (probeState.identity !== probeInput.identity) return null;
    return probeState.results;
  }, [probeState, probeInput]);

  /**
   * 自动放大时要**居中到哪个元素**。
   *
   * 优先级：已保存定位的 `page_box` → 未保存行的 `local_box`（换算成页面坐标）
   * → `null`（用块中心）。
   *
   * ★ `page_box` 只在 `observed_in === 当前 archive_key` 时才采信：
   *   几何属于**快照**，另一屏量出来的坐标在这一屏可能是错的，拿它居中会把
   *   窗口对到一个不相干的位置上。几何未知时宁可回退块中心。
   */
  const focusTarget: RegionBox | null = useMemo(() => {
    if (activeLocator?.page_box && activeLocator.observed_in === selectedKey) {
      return activeLocator.page_box;
    }
    if (stagedItem && focusedBox) {
      const lb = stagedItem.local_box;
      return { x: focusedBox.x + lb.x, y: focusedBox.y + lb.y, w: lb.w, h: lb.h };
    }
    if (activeLocator?.local_box && focusedBox) {
      // 保存过但几何来自别的快照：本地偏移仍在（它是当时相对块左上角量的）
      const lb = activeLocator.local_box;
      return { x: focusedBox.x + lb.x, y: focusedBox.y + lb.y, w: lb.w, h: lb.h };
    }
    return null;
  }, [activeLocator, stagedItem, focusedBox, selectedKey]);

  /**
   * 当前是否真的在用定位比例。
   *
   * 两个条件都要：`focusing`（进了定位态）**且** `focusScale > 0`（有值）。
   * 只看 `focusing` 会在"这块不超标、没算出比例"时也去用 0，那是错的
   * （0 的意思是"没有"，不是"缩到 0%"）。
   */
  const usingFocusScale = focusing && focusScale > 0;

  /**
   * 单块视图的缩放与窗口（算法见 `lib/regions.ts` 的 `focusView`）。
   *
   * 只有一条优先级：`focusing && focusScale > 0 ? focusScale : fitScale`。
   *
   *   · `focusing` = 现在在看某条定位（点定位 / 手动 ± 时打开）；
   *   · **切块会把它关掉**，于是画面回到该块的完整展示 —— 这就是
   *     "切块总是默认比例，只有点定位时用定位比例"的落地方式。
   */
  const view = useMemo(
    () =>
      focusedBox
        ? focusView({ w: stage.w, h: stage.h }, focusedBox, {
            focusScale: usingFocusScale ? focusScale : 0,
            target: focusTarget,
          })
        : null,
    [focusedBox, stage.w, stage.h, usingFocusScale, focusScale, focusTarget],
  );
  /** 单块模式下要显示的窗口；整页模式 = 整个视口。整页视口也用于"这屏无框"时。 */
  const win: RegionBox = view ? view.win : { x: 0, y: 0, w: vw, h: vh };
  // 单块：上面那套；整页：手动比例 / 默认适配
  const scale = view ? view.scale : wholeScale;

  /**
   * 改定位比例。**自动算的和手动 ± 写的是同一个值**，并且会打开定位态。
   *
   * `0` = 清掉（退回默认比例）。
   */
  const applyFocusScale = useCallback((v: number) => {
    if (v <= 0) {
      setFocusScale(0);
      setFocusing(false);
      return;
    }
    setFocusScale(Math.max(FOCUS.minZoom, Math.min(FOCUS.maxZoom * 2, v)));
    setFocusing(true);
  }, []);

  /** 「适应」：清掉定位比例 + 退出定位态，退回该块的默认比例。 */
  const fitBlock = useCallback(() => {
    setFocusScale(0);
    setFocusing(false);
  }, []);

  /**
   * 缩放步进：**按当前生效比例的十位取整**，再进/退一档。
   *
   * ★ 照抄 `components/inspector/Preview.tsx` 的 `stepZoom`。那套解决过一个
   *   具体问题：`zoom` 初值恒为 1，而 fit 状态下真实比例是 0.71，第一次点
   *   `+` 从 0.71 直接跳到 1.1（+39 个百分点），看着像坏了。
   *   按十位取整后是 71% → 80% → 90%，递减同理。
   * ★ 不另写一套：同一个交互在两处长得不一样，是最典型的不一致来源。
   */
  const stepZoom = (dir: 1 | -1) => {
    const pct = Math.round(scale * 100);
    const next = dir > 0 ? Math.floor(pct / 10) * 10 + 10 : Math.ceil(pct / 10) * 10 - 10;
    applyFocusScale(next / 100);
  };

  /**
   * 点了一条定位 → 算一次「定位比例」并**存下来**，同时打开定位态。
   *
   * ★ 关键在"算一次就存"：算出来的值（比如 98%）写进 `focusScale`，
   *   之后点任何定位都用**这个数**，不再按当前可见区重算。
   *   上一版只记一个布尔、每次渲染重算，于是窗口尺寸稍变就从 98% 变 100%，
   *   看起来像"比例自己乱跳"。
   *
   * ★ 已经有值时**不重算**：人可能手动拧过（120%），再点一条定位不该把他
   *   拧的值冲掉 —— 两种来源写的是同一个值，谁先写谁说了算。
   * ★ 但定位态**无论如何都要打开**：点定位的语义就是"我要看这个元素"。
   *   哪怕这块不超标、算出 0，也该进入定位态（用默认比例居中到目标）。
   */
  const applyAutoFocusScale = useCallback(() => {
    setFocusing(true);
    if (focusScale > 0) return; // 已有值 → 沿用，不覆盖
    if (!focusedBox) return;
    if (!shouldZoom({ w: stage.w, h: stage.h }, focusedBox)) return;
    setFocusScale(zoomToFor({ w: stage.w, h: stage.h }, focusedBox));
  }, [focusedBox, focusScale, stage.w, stage.h]);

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
      if (!outlineAll) return null;
      /*
        ★ 0 条时要说清"为什么是 0"，不能只丢一个数字。

          实测踩到用户报的"异常数据"：在还没采集过的块上点开描框，
          面板顶上挂着一条「已描框 0 条」，看起来像出错了。
          而正确答案就是 0 —— 这块还没有已保存的定位。

          把理由写出来，同一条回执就从"看不懂的警告"变成"一句解释"。
      */
      if (marked === 0) {
        return regionLocators.length === 0
          ? "这块还没有已保存的定位，所以没有框可描"
          : `已描框 0 条（${regionLocators.length} 条定位在这份快照里都没找到元素）`;
      }
      return `已描框 ${marked} 条`;
    }
    const none = missing.filter((m) => m.reason === "none").length;
    const amb = missing.filter((m) => m.reason === "ambiguous").length;
    const why: string[] = [];
    if (none) why.push(`${none} 条在这一屏里找不到元素`);
    if (amb) why.push(`${amb} 条的选择器命中多个、指不准是哪个`);
    return `已描框 ${marked} 条；${why.join("，")}（未描框）`;
  })();

  /**
   * 描框回执的"语气"：真问题才用警告色。
   *
   * ★ 分成两档，是因为把**正常结果**染成黄色会制造一个不存在的问题。
   *   用户看到黄色 + 三角图标的第一反应是"有异常数据"，而实际可能只是
   *   "这块还没采集过，所以没有框可描"。一个会说谎的配色和说谎的指标一样糟。
   */
  const outlineTone: "warn" | "info" =
    markResult && markResult.missing.length > 0 ? "warn" : "info";

  /**
   * 换区域 / 换快照时清空选中 —— 只在**块 id 或快照真的变了**时才清。
   *
   * ★ 为什么不能只看 `focused?.id`：
   *   `focused` 是 `scopedAll.find(...)` 算出来的，`regionsQuery` 每次
   *   refetch（保存、失效重拉）都会产生**新的对象**，但 `id` 是同一个。
   *   而初次加载时 `focused` 是 `undefined` → 有值，effect 也会跑一遍。
   *   两者都会在"人刚点完采集"之后清空 `staged` —— 实测表现为
   *   "再点一次采集，条数从 37 变成 73"（草稿被清过，又加了一遍）。
   *   所以用 ref 记住上一次的块 id，只比较 id。
   *
   * ★ 还必须比 `selectedKey`（快照）。只看块 id 有个漏：块属于 URL，
   *   **换快照时块 id 一个都不变**，于是这个 effect 永远不触发 ——
   *   上一屏采集出来、还没保存的那批结果会跟到新快照上继续挂着。
   *   实测后果不是"多几行"那么简单：新的采集会被老的 `staged` 挡住
   *   （去重按 selector 判），表现为"点了采集什么都不出来"，
   *   而界面上明明还列着上一屏的元素，人只能刷新页面。
   *   几何是在上一屏量的，留在新快照里指向的是错的像素。
   */
  const lastFocusIdRef = useRef<string | null>(null);
  const lastSnapKeyRef = useRef<string | null>(null);
  useEffect(() => {
    const cur = focused?.id ?? null;
    const snap = selectedKey || null;
    const blockChanged = lastFocusIdRef.current !== cur;
    const snapChanged = lastSnapKeyRef.current !== null && lastSnapKeyRef.current !== snap;
    if (!blockChanged && !snapChanged) return;
    lastFocusIdRef.current = cur;
    lastSnapKeyRef.current = snap;
    setActiveLocatorId(null);
    setStagedActive(null);
    /**
     * ★ 切块 / 切快照 → **退出定位态**，画面回到该块的完整展示。
     *
     *   这就是用户口径里"切块总是默认比例"的**唯一**落地点：不靠"记得在
     *   别处清掉某个值"，而是切块这个动作本身就关掉定位态。
     *
     *   `focusScale` **不清**：它是"我要看细节"的比例，与是哪一块无关，
     *   下次点定位继续用它（"点 +/- 和自动算的最终保存是一个值"）。
     *   两个变量各管一件事：一个管"用不用"，一个管"是多少"。
     */
    setFocusing(false);
    /**
     * ★ 采集出来但没保存的条目**全部丢弃**：它们属于上一块/上一屏，带过去保存
     *   会写进错误的对象（几何是在上一块的框里量的，`region_id` 却是新的）。
     *   已保存的定位不受影响 —— 它们在 `locators.json` 里，按块过滤后照常显示，
     *   所以切回来时不需要"重新采集"。
     */
    setStaged((prev) => {
      if (prev.length > 0) {
        setCollectNote(
          snapChanged
            ? `丢下 ${prev.length} 条未保存的采集结果（它们是在上一份快照里量的）`
            : `丢下 ${prev.length} 条未保存的采集结果（它们属于上一块）`,
        );
        window.setTimeout(() => setCollectNote(null), 3500);
      }
      return [];
    });
  }, [focused?.id, selectedKey]);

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
   *
   * ★ **未保存的采集结果也算"这块的定位"**（它们在同一个列表里、同一批框）。
   *   上一版只查已保存的 `regionLocators`，于是"采集出 7 条草稿的块"里点任何
   *   元素都选不中，而且因为 `!regionLocators.length` 提前 return，连提示都没有 ——
   *   表现就是"点画布没有任何反应"。
   */
  const handleCanvasPick = useCallback(
    (el: Element | null) => {
      if (!focused) return;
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
        const saved = sel ? regionLocators.find((l) => l.selector === sel) : undefined;
        if (saved) {
          // ★ 这里**不自动打开详情面板**。点画布是为了"看这块图上的元素是哪条"，
          //   而详情面板浮在画布上方（实测 296×430 盖住画布中段）——
          //   一打开就把下一次点击挡住，形成"点一次画布就再也点不了画布"。
          //   想看详情就点列表行（那边才自动展开）。
          setActiveLocatorId(saved.id);
          setStagedActive(null);
          return;
        }
        const draft = sel ? staged.find((s) => s.selector === sel) : undefined;
        if (draft) {
          // 草稿行同理：选中它、让详情列切到这条草稿的编辑态；理由同上不自动展开
          setStagedActive(draft.selector);
          setActiveLocatorId(null);
          return;
        }
        node = node.parentElement;
      }

      // ★ 这句在"这块一条定位都没有"时也要说：静默返回看起来就是坏了
      setCollectNote(
        regionLocators.length + staged.length === 0
          ? "这块还没有定位，先点「采集」"
          : "这个元素不是这块的定位（可能是容器或没采集过）",
      );
      window.setTimeout(() => setCollectNote(null), 2400);
    },
    [focused, regionLocators, staged, locPos, locDocked],
  );

  /**
   * 采集当前区域里的元素：几何在 iframe 里现算，父窗口不知道坐标。
   *
   * ★ 结果**直接进列表**（`staged`），不再关进一个草稿盒子。但**仍然不落盘**：
   *   点一下"采集"就写 `locators.json` 会留下几十条 `name/desc/note` 全空的
   *   条目 —— 它们只是"我点过一次按钮"。真实数据里 75 条 name 全空的标注就是
   *   这么来的。所以：进列表、标「新」、点它进详情列、在详情列保存才写库。
   *
   * ★ **同一个元素只留一份**：已经保存过的（`regionLocators` 里有同 selector）
   *   直接丢弃 —— 它们已经在列表里了，再出现一次是重复；本次采集内部也按
   *   selector 去重（`elementsInRegion` 已按 selector 去过，这里再兜一层是因为
   *   面板的 key 就是 selector，重复会让 React 报 key 冲突）。
   *   既有的那一份**以已保存的为准**：人填过名字/描述，采集是补事实不是覆盖。
   */
  const handleCollect = () => {
    if (!focused || !focusedBox || !selected) return;
    const doc = iframeRef.current?.contentDocument;
    if (!doc) return;
    const items = elementsInRegion(doc, focusedBox);
    if (items.length === 0) {
      setCollectNote("这块里没找到可识别的元素（可能全是纯布局容器）");
      window.setTimeout(() => setCollectNote(null), 2600);
      return;
    }

    /*
      ★★ 去重分两层，**必须先按元素身份、再按 selector 字符串**。

        用户第 2 点：「我这已经匹配元素了，匹配上的应该就不进行采集了吧？
        需要去重吧？」—— 实测确认这是真问题：
        · 真实归档 4c9bc87e 上，这块的采集候选 46 个；
        · 其中 **10 个**正是那条模板覆盖的 `div.file-name` 一族
          （V11 / V9 / V8 / 信创V8 / V10 / 开放平台 / V12 / License平台 /
          服务平台 / 其他版本）。

        为什么旧去重拦不住：它只比 `selector` **字符串**，而那 10 个候选的
        身份 selector 是 `div:nth-of-type(2) > div:nth-of-type(1) > …`
        这种 nth 链，和已保存那条的 selector 不相等 → 全部当成新元素。

      ★ 覆盖集合的三部分，缺一层就会漏：
        ① 已保存定位自己那个元素；
        ② 已保存定位**带模板时覆盖的整族** —— 一条模板已经声明"这 10 行
           是同一族"，再各采一条单元素定位，等于把同一件事说 11 遍；
        ③ 本次已采的草稿。

      ★ 模板解析失败（表达式无效 / 没有 DOM）时该条模板不参与覆盖集合，
        不让一次解析失败把整次采集废掉 —— 代价是那几个元素会被采进来，
        那比"什么都采不到"好。
    */
    const covered = new Set<Element>();
    let coveredByLocator = 0;
    let coveredByTemplate = 0;
    for (const l of regionLocators) {
      const parsed = parsePlaywrightSelector(l.selector);
      if (!parsed) continue;
      const el = queryInDocumentTree(doc, parsed);
      if (el) {
        covered.add(el);
        coveredByLocator += 1;
      }
      if (l.template) {
        const family = templateElements(doc, l.template);
        // 整族里已经计入 locator 的那个不重复计数，只数**额外的**成员
        for (const f of family) {
          if (!covered.has(f)) coveredByTemplate += 1;
          covered.add(f);
        }
      }
    }
    for (const s of staged) {
      const parsed = parsePlaywrightSelector(s.selector);
      if (!parsed) continue;
      const el = queryInDocumentTree(doc, parsed);
      if (el) covered.add(el);
    }

    const { fresh: byElement, skipped: dupElement } = splitCollected(items, covered);

    /*
      ★ 第二层：selector 字符串。留着它是为了兜住"同一 selector 出现两次"
        （理论上 `elementsInRegion` 内部已用 `seen` 去过，但那条去重只在
        单次调用内有效；跨次采集仍可能撞上）。
    */
    const known = new Set(regionLocators.map((l) => l.selector));
    const alreadyStaged = new Set(staged.map((s) => s.selector));
    const fresh: StagedLocator[] = [];
    let dupSaved = 0;
    let dupStaged = 0;
    for (const it of byElement) {
      if (known.has(it.selector)) {
        dupSaved += 1;
        continue;
      }
      if (alreadyStaged.has(it.selector)) {
        dupStaged += 1;
        continue;
      }
      alreadyStaged.add(it.selector);
      fresh.push({
        selector: it.selector,
        // 可读定位（标准 CSS）与身份选择器分开存，见 lib/locator.ts 的说明
        locator: it.locator,
        locator_positional: it.locator_positional,
        locator_candidates: it.locator_candidates,
        tag: it.tag,
        text: it.text,
        local_box: it.local_box,
        name: "",
      });
    }
    if (fresh.length === 0) {
      // ★ 全被丢掉时要说清为什么，且**分档说** —— 用户点采集是想确认
      //   "我这条模板是不是真的覆盖了那些行"，笼统一句"没有新元素"回答不了。
      const why: string[] = [];
      if (coveredByTemplate) why.push(`${coveredByTemplate} 个已被模板覆盖`);
      if (coveredByLocator) why.push(`${coveredByLocator} 个已有定位`);
      if (dupElement.length) why.push(`${dupElement.length} 个与已有元素重合`);
      if (dupSaved + dupStaged) why.push(`${dupSaved + dupStaged} 个已在列表里`);
      setCollectNote(
        `没有新元素：${items.length} 个都已被覆盖${why.length ? `（${why.join("、")}）` : ""}`,
      );
      window.setTimeout(() => setCollectNote(null), 5000);
      return;
    }
    setStaged((prev) => [...prev, ...fresh]);
    /*
      ★ **采集成功不改描框开关**（用户明确要求）。

        曾经在这一行加过 `if (!outlineAll) setOutlineAll(true)`，理由是
        "点了采集就是想看结果"。代价是开关被**程序**打开并写进 localStorage，
        之后每次进这块画布上都有一整片框 —— 用户看到的就是"我没选描框，
        它自己描了"，而那正是他反复报过的问题。

        所以：开关只由人点。采集的回执里如实说"关着"，并指出打开的位置。
    */
    const skippedParts: string[] = [];
    if (coveredByTemplate) skippedParts.push(`${coveredByTemplate} 个已被模板覆盖`);
    if (coveredByLocator) skippedParts.push(`${coveredByLocator} 个已有定位`);
    if (dupElement.length) skippedParts.push(`${dupElement.length} 个与已有元素重合`);
    if (dupSaved + dupStaged) skippedParts.push(`${dupSaved + dupStaged} 个已在列表里`);
    setCollectNote(
      `采集到 ${fresh.length} 个新元素` +
        (skippedParts.length ? `（跳过 ${skippedParts.join("、")}）` : "") +
        " · 点一条填名字，在详情列保存才写入" +
        (outlineAll ? "" : " · 描框关着，点「描框」才在画布上圈出来"),
    );
    window.setTimeout(() => setCollectNote(null), 5500);
    // ★ 草稿排在已保存行之后，长列表里可能看不见 → 让列表把它滚进视野
    setCollectTick((n) => n + 1);
  };

  /**
   * 对比弹框里的**整页采集**。
   *
   * ★ 与切块页的 `handleCollect` 是**两条独立路径**，不是它的一层包装：
   *   - 那条作用于 `focused`（当前块），采集结果归属那个块的 `region_id`、
   *     坐标相对块框；
   *   - 本条作用于**整页**，归属为空（`region_id=""`），坐标就是视口坐标。
   *   硬把它们合成一条会让"到底采了哪一块"取决于调用方传了什么，而那个
   *   歧义在落盘数据里看不出来（两条的 region_id 都不为空时才可区分）。
   *
   * ★ DOM 取自**左屏的 iframe**（`compareLeftIframe`），不是主画布的 ——
   *   对比态下主画布被刻意不渲染（见 `compareActive ? null : ...`），
   *   去问主画布只会得到一个 null。
   */
  const handleCompareCollect = async () => {
    if (!selected || compareCollecting) return;
    const doc = compareLeftIframe.current?.contentDocument;
    if (!doc || !doc.body) {
      setCompareCollectNote("左屏还没加载完，稍等一下再采");
      window.setTimeout(() => setCompareCollectNote(null), 3000);
      return;
    }

    // 整页范围 = 左屏这一屏的视口。用 iframe 内文档的实际尺寸而不是常量：
    // 不同页面高度差很大，写死 1031 会把长页面的下半部分整段漏掉。
    const box = {
      x: 0,
      y: 0,
      w: doc.documentElement.scrollWidth || doc.body.scrollWidth || 2048,
      h: doc.documentElement.scrollHeight || doc.body.scrollHeight || 1031,
    };
    const items = elementsInRegion(doc, box, 500);
    if (items.length === 0) {
      setCompareCollectNote("这一页没找到可识别的元素（可能全是纯布局容器）");
      window.setTimeout(() => setCompareCollectNote(null), 3500);
      return;
    }

    // 去重：已保存的定位（按 selector）+ 已保存定位覆盖的元素（按元素身份）。
    // 只比 selector 会漏掉 nth 链写法不同的同一元素 —— 那正是切块页踩过的坑。
    const covered = new Set<Element>();
    for (const l of allLocators) {
      const parsed = parsePlaywrightSelector(l.selector);
      if (!parsed) continue;
      const el = queryInDocumentTree(doc, parsed);
      if (el) covered.add(el);
    }
    const { fresh } = splitCollected(items, covered);
    const knownSel = new Set(allLocators.map((l) => l.selector));
    const freshRows = fresh.filter((it) => !knownSel.has(it.selector));

    if (freshRows.length === 0) {
      setCompareCollectNote(
        `没有新元素：${items.length} 个都已有定位或被已有定位覆盖`,
      );
      window.setTimeout(() => setCompareCollectNote(null), 5000);
      return;
    }

    setCompareCollecting(true);
    try {
      await api.pageCollectWhole(
        pageKey,
        freshRows.map((it) => ({
          selector: it.selector,
          tag: it.tag,
          text: it.text,
          local_box: it.local_box,
        })),
        // ★ 记在**左屏**这份归档上算指纹：定位是在这一屏的场景下看出来的
        selected.manifest.archive_key,
      );
      setCompareCollectNote(
        `采集到 ${freshRows.length} 个元素（整页范围，不归属任何块）· 已写入本页定位库`,
      );
      window.setTimeout(() => setCompareCollectNote(null), 6000);
      /*
        ★ 必须显式 refetch。

          写库成功不等于界面知道：`allLocators` 来自 `usePageElements` 的
          query 缓存，而 `api.pageCollectWhole` 是**直接 fetch**、没经过
          query client，所以缓存不会自己失效。漏这一步的表现正是
          实测踩到的：回执说"采集到 85 个"，中间列仍显示「定位 0」。

        ★ 不用 `collect` mutation 自带的失效逻辑：那个 hook 只在切块页用，
          它按 `regionId` 组织 key，而这里是整页（regionId 为空）——
          拿它去失效只会刷到另一个 key 上，看起来"刷新了"但列表还是空。
      */
      await locatorsQuery.refetch();
      // 候选分区也一起刷：新采的元素会改变"哪些快照有候选"的索引，
      // 中间列切到「差异」时读的是它。
      void compareCandidatesQuery.refetch();
    } catch (e) {
      setCompareCollectNote(
        `采集失败：${e instanceof Error ? e.message : "未知错误"}`,
      );
      window.setTimeout(() => setCompareCollectNote(null), 6000);
    } finally {
      setCompareCollecting(false);
    }
  };

  /** 点一条未保存行：选中它并让详情列编辑它。 */
  const selectStaged = (item: StagedLocator) => {
    setStagedActive(item.selector);
    setActiveLocatorId(null);
    // ★ 点定位 = "我要看这一个元素" → 算一次定位比例并存下来（见 `applyAutoFocusScale`）
    applyAutoFocusScale();
    openDetailOnce();
    setShowDetail(true);
  };

  /**
   * 保存一条未保存行 —— **这是采集结果落盘的唯一入口**。
   *
   * 顺序上必须"先 collect 再 PATCH"：collect 只补事实（selector/tag/text/几何），
   * 人填的字段按设计不被采集覆盖，所以名字得在写完之后单独改。反过来做的话
   * PATCH 找不到那条（它还没有 id）。
   */
  const saveStaged = (v: {
    name: string;
    desc: string;
    note: string;
    template?: import("@/lib/api/types").TemplateFields | null;
  }) => {
    if (!focused || !selected || !stagedActive) return;
    const item = staged.find((s) => s.selector === stagedActive);
    if (!item) return;
    const name = v.name.trim();
    if (!name) {
      setCollectNote("没填名字，什么也没保存");
      window.setTimeout(() => setCollectNote(null), 3000);
      return;
    }
    collect.mutate(
      {
        pageKey,
        regionId: focused.id,
        // 只提交这一条：这是"一条一条保存"，不是"整批提交"
        items: [
          {
            selector: item.selector,
            tag: item.tag,
            text: item.text,
            local_box: item.local_box,
            /*
              ★ T6-8：来源字段跟着这条草稿一起进 `CollectItem`。
                只在**真从 AI 采纳过**（`from_ai === true`）时才带 —— 人采集的
                条目保持原样，既有采集路径一行都没改。

              ★ 后端已经接住这三个字段（`ElementItemBody` →
                `services_locators._clean_item` → `locators.json`），
                并且**只在 `from_ai` 为真时才写后两个键**，所以普通人采集落盘的
                数据形状一点没变。跨会话的 T6-9 过滤正是靠这份落盘数据。
            */
            ...(item.from_ai
              ? {
                  from_ai: true,
                  ...(item.ai_suggestion_key
                    ? { ai_suggestion_key: item.ai_suggestion_key }
                    : {}),
                  // 采纳时刻由前端打：后端不知道"人什么时候点的采纳"
                  ai_generated_at: new Date().toISOString().slice(0, 19) + "Z",
                }
              : {}),
          },
        ],
        // 这批几何是哪一屏量出来的：决定 `observed_in`，也决定 `page_box` 能不能算
        archiveKey: selected.manifest.archive_key,
      },
      {
        onSuccess: async (data) => {
          const written = (data.locators ?? []).find((l) => l.selector === item.selector);
          if (written) {
            await patchLocator.mutateAsync({
              pageKey,
              id: written.id,
              body: {
                name,
                ...(v.desc ? { desc: v.desc } : {}),
                ...(v.note ? { note: v.note } : {}),
                // 模板和 name/desc/note 一样是**人填的判断**，走同一个 PATCH。
                // 复用既有两步（collect → PATCH），没有新增端点。
                ...(v.template !== undefined ? { template: v.template } : {}),
              },
            });
          }
          /*
            ★ 候选上报排在**两处写入都成功之后**（collect + PATCH）。
              放在 collect 之后、PATCH 之前也"能用"，但那时的语义是
              "还没改成最终形态就先报候选" —— 而 PATCH 可能失败（名字超长之类），
              那时库里没有这条标注，候选却有了，就成了一条没人认领的数据。
              排最后只有一种结果：要么两处都成、候选也报上；要么标注没进去、
              候选也没报（读侧会复算）。
            ★ 不 await：见 `reportCandidates` 的说明（保存已完成，不让人多等）。
          */
          reportCandidates(item, selected.manifest.archive_key);
          setStaged((prev) => prev.filter((s) => s.selector !== item.selector));
          setStagedActive(null);
          /**
           * ★ 保存后**清空选中并收起详情列**，不自动选中刚写进去的那条。
           *
           * 试过自动选中（"人接着改描述不用再点一遍"），代价是：
           *   · 画布立刻给那条描框，而"没选中时不该有框"是明确的既有语义；
           *   · 详情面板是一块 `fixed z-40` 的浮动窗，盖住画布中段 ——
           *     点完采集再点画布就点不动了（这条弯路走过一次）。
           * 保存这个动作的语义是"这条入库了"，不是"开始编辑它"。
           * 想继续改就回列表点那一条，那才是"开始编辑"。
           */
          setActiveLocatorId(null);
          setShowDetail(false);
          placedDetailRef.current = false;
          setCollectNote(`已保存「${name}」`);
          window.setTimeout(() => setCollectNote(null), 3000);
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
    setStagedActive(null);
    // ★ 点定位 = "我要看这一个元素" → 算一次定位比例并存下来
    applyAutoFocusScale();
    openDetailOnce();
  };

  /**
   * 详情面板的首次定位：只在 `placedDetailRef` 为假时算一次。
   *
   * ★ 已保存行与未保存行走同一条路径 —— 详情面板对两者是同一个面板，
   *   位置逻辑没必要写两遍（写两遍必然有一处漏改）。
   */
  function openDetailOnce() {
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
  }

  /** 丢掉一条未保存行（不落盘，无所谓删除确认）。 */
  const dropStaged = (selector: string) => {
    setStaged((prev) => prev.filter((s) => s.selector !== selector));
    if (stagedActive === selector) setStagedActive(null);
  };

  const saveLocator = (v: {
    name: string;
    desc: string;
    note: string;
    enabled: boolean;
    template?: import("@/lib/api/types").TemplateFields | null;
  }) => {
    if (!activeLocator) return;
    patchLocator.mutate({ pageKey, id: activeLocator.id, body: v });
  };

  const deleteLocatorById = (id: string) => {
    removeLocator.mutate(
      { pageKey, id },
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
   * 页面级真身 → 保存体。
   *
   * ★ 三条约束，缺一条就会悄悄毁数据：
   *
   * 1. **必须带全集**（`real` 里所有块，不只是这一屏有框的）。协议是"整体替换
   *    块集合"——只传本屏那几块，其它快照里标过的块会被当成"没传"删掉。
   * 2. **`box` 只给正在编辑的那一块**。不给 = 后端保留该块已记录的几何；
   *    给了就会把"别的快照的框"覆盖成这一屏的坐标，而编辑者从没看过那一屏。
   * 3. **`members` 必须跟着带**。后端对没传 members 的块不保留旧成员
   *    （成员清单是块的一部分，不能靠"没传 = 不变"来推断），漏了就把
   *    "这块里圈了哪几个元素"抹掉。
   *
   * `edited` = 正在保存的那一块（`box` 用 `pending.box`，其余用真身原值）。
   */
  const toSaveBody = useCallback(
    (edited: {
      id: string;
      name: string;
      kind: RegionKind;
      signature: string;
      sel: string;
      box: RegionBox;
      members?: RegionMember[];
    } | null, deleteId?: string) => {
      const rows = real
        .filter((r) => r.id !== deleteId)
        .map((r) => {
          const isEdited = edited !== null && r.id === edited.id;
          const row: import("@/lib/api/types").PageRegionsSaveBody["regions"][number] = {
            id: r.id,
            name: isEdited ? edited.name : r.name,
            kind: isEdited ? edited.kind : r.kind,
            signature: isEdited ? edited.signature : r.signature,
            sel: r.sel,
          };
          if (isEdited) row.box = edited.box;
          if (isEdited) {
            if (edited.members && edited.members.length > 0) {
              row.members = edited.members.map((m) => ({
                sel: m.sel,
                tag: m.tag,
                // 这一屏没量过这个成员 → 不传框（后端保留它已有的那份）
                ...(m.box ? { box: m.box } : {}),
              }));
            }
          } else if (r.members && r.members.length > 0) {
            // 真身里的成员：框按快照分记，只把**本快照**那份交回去
            row.members = r.members.map((m) => {
              const stored = m.boxes?.[selectedKey];
              return {
                sel: m.sel,
                tag: m.tag,
                ...(stored
                  ? { box: { x: stored.x, y: stored.y, w: stored.w, h: stored.h } }
                  : {}),
              };
            });
          }
          return row;
        });
      if (edited && !real.some((r) => r.id === edited.id)) {
        // 新块：真身里还没有它
        rows.push({
          name: edited.name,
          kind: edited.kind,
          signature: edited.signature,
          sel: edited.sel,
          box: edited.box,
          ...(edited.members && edited.members.length > 0
            ? {
                members: edited.members.map((m) => ({
                  sel: m.sel,
                  tag: m.tag,
                  ...(m.box ? { box: m.box } : {}),
                })),
              }
            : {}),
        });
      }
      return {
        archive_key: selectedKey,
        // 视口一起存：坐标只有相对这个视口才有意义（diff 时要用）
        viewport: { w: vw, h: vh },
        source: "manual" as const,
        regions: rows,
      };
    },
    [real, selectedKey, vw, vh],
  );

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
      // 同一个元素/同一组成员已经标过 → 进编辑态，不会叠出两块。
      // ★ 在**真身**里找，不是在本屏能画的那些里：这块可能只在别的快照标过，
      //   那也要命中它，否则同一屏里点两次会造出两块同签名的块。
      const existing = real.find((r) => r.signature === signature);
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
    [vw, vh, real],
  );

  /** 点区域角标 → 用已存的数据打开编辑态（不重新取几何，避免 DOM 变了框跟着跳）。 */
  const openRegion = useCallback(
    (region: ScopedRegion) => {
      const box = region.box;
      if (!box) return; // 这一屏没框，没有可编辑的几何
      setPending({
        box,
        sel: region.sel,
        kind: region.kind,
        memberSels: region.members?.map((m) => m.sel) ?? [],
        members: region.members,
        anchor: { x: box.x * scale, y: box.y * scale },
        existing: real.find((r) => r.id === region.id),
      });
    },
    [scale, real],
  );

  /**
   * 切块列表里点铅笔 → 在列表下方就地改这一块。
   *
   * ★ 和 `openRegion` 是**同一份 `pending` 状态**，只是外壳不同：那边把弹框
   *   贴在画布上的框旁边，这边把同一张表单放进列表面板的 footer。
   *   共用一个状态而不是各开一份，好处是保存/删除/错误提示三条路径只写一遍，
   *   不会出现"画布上能改、列表里改不了"这种两套逻辑走偏的情况。
   * ★ `anchor` 给 `{0,0}`：inline 外壳完全忽略它（没有点击点可贴）。
   * ★ 这一屏没有框的块**也能在这里改名/改类型**：名称与类型属于 URL，
   *   和"这一屏有没有量过框"无关。`box` 给一个占位值，但保存时不带它
   *   （见 `toSaveBody` 的第 2 条约束）—— 不这样做，改个名字就会在别的
   *   快照里写进一个这一屏的框。
   */
  const openRegionEditor = useCallback(
    (region: ScopedRegion) => {
      setPending({
        box: region.box ?? { x: 0, y: 0, w: 0, h: 0 },
        sel: region.sel,
        kind: region.kind,
        memberSels: region.members?.map((m) => m.sel) ?? [],
        members: region.members,
        anchor: { x: 0, y: 0 },
        existing: real.find((r) => r.id === region.id),
      });
    },
    [real],
  );

  /** 保存**这一块**：合并进页面级全集后整体提交（协议是整体替换）。 */
  const commitRegion = (v: { name: string; kind: RegionKind }) => {
    if (!pending) return;
    const isGroup = pending.memberSels.length > 1;
    const hasBox = pending.box.w > 0 && pending.box.h > 0;
    const id = pending.existing?.id ?? `r-${Date.now().toString(36)}`;
    const signature = isGroup
      ? groupSignature(pending.sel, v.kind, pending.memberSels)
      // 类型改了签名也要跟着变（签名里含 kind），否则下次命中不到这一块
      : regionSignature(pending.sel, v.kind);

    const body = toSaveBody(
      hasBox
        ? {
            id,
            name: v.name,
            kind: v.kind,
            signature,
            sel: pending.sel,
            box: pending.box,
            members: pending.members,
          }
        : null,
    );
    if (!hasBox && pending.existing) {
      // 这一屏没有框：只改名称/类型，不碰几何
      const row = body.regions.find((r) => r.id === pending.existing!.id);
      if (row) {
        row.name = v.name;
        row.kind = v.kind;
        row.signature = signature;
        delete row.box;
      }
    }

    saveRegions.mutate(
      { pageKey, body },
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
          if (focused && focused.id === id && focused.signature !== signature) {
            navigate(
              `/pages?arch=${selectedKey}&region=${encodeURIComponent(signature)}`,
            );
          }
        },
      },
    );
  };

  const deleteRegion = (id: string) => {
    // ★ 删除也走"整体替换"：必须带全集，否则没传的块会被一起删掉
    saveRegions.mutate(
      { pageKey, body: toSaveBody(null, id) },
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
                    {focusedBox ? `${focusedBox.w}×${focusedBox.h}` : "这一屏无框"}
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
                  {/*
                    ★ AI 生成：挂在单块视图的工具条里（"这一块"的动作都在这）。

                    位置在**缩放控件之前**：它产出的是"这一块的定位候选"，
                    和缩放（看的问题）不是一类；放在三列开关之前是因为它
                    是**动作**，而右端那组是视图开关。

                    T6-5 的要求是"只加一个，不改现有按钮布局" —— 所以它作为一个
                    独立的 flex 子项插在 `flex-1` 之后，既有按钮的间距规则一个字
                    都没动。
                  */}
                  <AiSuggestButton
                    pageKey={pageKey}
                    archiveKey={selectedKey}
                    regionId={focused.id}
                    staged={staged}
                    locators={allLocators}
                  />
                  {/*
                    ★ 缩放控件：与整页视图**同一个组件**（`ZoomControl`）。

                      抽成组件不是为了少写几个字，是为了让两处的步进规则不可能分叉 ——
                      "按当前比例的十位取整"这条规则一旦在两处各写一遍，
                      迟早有一处变成 `+10 个百分点`（71% → 81%），
                      而那种偏移只有在恰好从非整十比例起步时才看得出来。

                    ★ 数字显示**当前生效比例**（含点定位后的自动放大），
                      不是"用户设定值"。自动放大到 98% 时这里必须写 98%，
                      否则人看到的数字和看到的大小对不上，那个数字就成了摆设。
                  */}
                  <ZoomControl
                    prefix="block"
                    scale={scale}
                    /*
                      「适应」的激活态 = 当前是否在看某条定位。
                      只有一个判据（`usingFocusScale`），不再像上一版那样
                      让两个状态各答一半 —— 那种写法会出现"按钮显示已是完整展示，
                      画面却不是"。
                    */
                    fitted={!usingFocusScale}
                    onStep={stepZoom}
                    onFit={fitBlock}
                    fitTitle={
                      usingFocusScale
                        ? "回到默认比例（完整展示这一块）"
                        : "当前就是默认比例（完整展示）"
                    }
                  />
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
                  {/*
                    ★ 区块指示器整块是一个**跳转入口**，不再是翻页器。

                      原来的 `‹ 2/5 ›` 只是"这一块在列表里排第几"，点箭头翻下一条。
                      问题在于：这个数字本身没表达任何信息（第几块不说明这块是什么），
                      而人真正想做的动作是"去切块页看看这一屏都有哪些块"。
                      翻页能力在左边那列切块列表里已经有了，重复一套只会让人以为
                      这两个控件是一回事。

                      现在：点一下 → 进切块页并**默认选中第一块**。
                      数字仍然显示（`2/5` 说明当前这块在列表里的位置），但它不再
                      可点，避免"点数字翻页 / 点箭头跳转"这种同一控件两种语义。
                  */}
                  <button
                    type="button"
                    data-tv-goto-blocks="1"
                    onClick={() => {
                      const first = saved[0];
                      if (!first) return;
                      navigate(
                        `/pages?arch=${selectedKey}&region=${encodeURIComponent(first.signature)}`,
                      );
                    }}
                    disabled={saved.length === 0}
                    className="flex shrink-0 items-center gap-1 rounded border border-border px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
                    title={
                      saved.length === 0
                        ? "这一屏还没有切块"
                        : "去切块页面（默认选中第一块）—— 看这一屏都有哪些块、逐块标注"
                    }
                  >
                    <SquareDashed className="h-3 w-3" />
                    切块
                    <span className="mono tabular-nums">
                      {focusIndex + 1}/{saved.length}
                    </span>
                  </button>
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
                {/*
                  ★ 整页视图的比例控件放在**这条工具栏**（URL 那一行），不再埋在
                    底部状态栏里。

                    用户的原话是"这个比例和按钮也放在上面吧" —— 底部那条是状态栏，
                    本来只放"这一屏是什么"，把可点的控件混进去，人得先找到它才敢点。
                    而且整页视图的顶部工具栏本来就有「区域 N / 标注 / 对比」这一排
                    操作，缩放属于同一类，放一起才是一组。

                  ★ 整页的比例**不落盘、不跨视图**：退出对比 / 切页都回到默认适配。
                */}
                <ZoomControl
                  prefix="whole"
                  scale={wholeScale}
                  fitted={wholeZoom === 0}
                  onStep={stepWholeZoom}
                  onFit={() => setWholeZoom(0)}
                  fitTitle="回到默认比例（按窗口完整展示这一屏）"
                />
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
                    title={`这一页共 ${scopedAll.length} 块，其中这一屏画得出框的 ${saved.length} 块：点开按编号查看 / 编辑 / 删除`}
                  >
                    区域 {saved.length}
                    {onlyElsewhere.length > 0 ? (
                      // ★ 不把差值吞掉：只显示 saved.length 会让"这页有几块"
                      //   和"这一屏能画几块"看起来是同一个数。差集在这枚角标上
                      //   +n，点开能看到是哪几块、为什么没框。
                      <span
                        className="text-faint-foreground/70"
                        data-tv-onlyelsewhere={onlyElsewhere.length}
                      >
                        +{onlyElsewhere.length}
                      </span>
                    ) : null}
                    <ChevronDown className="h-2.5 w-2.5" />
                  </button>
                  {regionMenu ? (
                    <div className="absolute right-0 top-full z-30 mt-1 w-[262px] rounded-md border border-border bg-card p-1 shadow-2xl">
                      {scopedAll.length === 0 ? (
                        <p className="px-2 py-1.5 text-2xs text-faint-foreground">
                          还没有区域。点「标注」后在页面上点选或拖框。
                        </p>
                      ) : (
                        scopedAll.map((region, i) => {
                          const color = REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block;
                          const box = region.box;
                          return (
                            <div
                              key={region.id}
                              className="flex items-center gap-1 rounded px-1 hover:bg-accent"
                            >
                              <button
                                type="button"
                                onClick={() => {
                                  setRegionMenu(false);
                                  // 这一屏没框 → 打开编辑态（只改名称/类型），
                                  // 不开单块视图（那里没有框可看）
                                  if (box) openRegion(region);
                                  else openRegionEditor(region);
                                }}
                                className="flex min-w-0 flex-1 items-center gap-2 py-1 text-left text-2xs"
                                title={
                                  box
                                    ? `${box.w}×${box.h} · ${region.sel}`
                                    : `这一屏无框（在 ${region.archives.length} 份快照里有）· ${region.sel}`
                                }
                              >
                                <span
                                  className="mono shrink-0 rounded-sm px-1 text-[10px] font-semibold"
                                  style={{ background: color, color: "#0b1210" }}
                                >
                                  {i + 1}
                                </span>
                                <span
                                  className={
                                    "min-w-0 flex-1 truncate " +
                                    (box ? "text-foreground" : "text-muted-foreground")
                                  }
                                >
                                  {region.name || REGION_LABEL[region.kind as RegionKind]}
                                </span>
                                <span className="shrink-0 text-faint-foreground">
                                  {!box
                                    ? "这一屏无框"
                                    : region.members && region.members.length > 1
                                      ? `${region.members.length} 元素`
                                      : region.kind}
                                </span>
                              </button>
                              {/* 单独查看：把这块裁出来（单块视图），不重载页面 */}
                              <button
                                type="button"
                                disabled={!box}
                                onClick={() => {
                                  setRegionMenu(false);
                                  navigate(
                                    `/pages?arch=${selectedKey}&region=${encodeURIComponent(region.signature)}`,
                                  );
                                }}
                                className="shrink-0 rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-25"
                                title={
                                  box
                                    ? "单独查看这一块"
                                    : "这一屏没有这块的框，无法单独查看"
                                }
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
                {/*
                  ★ 对比入口**常驻**（旧条件是 `siblingArchives.length > 0`）。

                    旧条件的理由是"一屏的时候它是一枚死按钮，比没有更糟"。
                    但实际代价更大：库里 6 个页面各只有 1 份归档 → 这个入口
                    在真实数据上**从不出现** → 用户不知道有这个功能，
                    也无从知道"为什么没有"。

                    数据够不够是**运行时**的事，要不要看是**意图**。
                    进对比态后若还没有可比的屏，右屏会给出「添加 DOM 页面」——
                    那条路能直接从 trace 里选一屏（不归档），
                    所以"没有第二份归档"不再是死路。
                */}
                <button
                  type="button"
                  data-tv-compare-toggle={cmpKey ? "1" : "0"}
                  onClick={() => {
                    if (cmpKey) {
                      setCompareOpen(false);
                      navigate(`/pages?arch=${selectedKey}`);
                    } else {
                      setCompareOpen(true);
                    }
                  }}
                  className={
                    "flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-2xs transition-colors " +
                    (cmpKey
                      ? "bg-primary/20 text-primary"
                      : "text-faint-foreground hover:bg-accent hover:text-foreground")
                  }
                  title={
                    cmpKey
                      ? "退出对比"
                      : siblingArchives.length > 0
                        ? `和这一页的另一屏对比（共 ${siblingArchives.length} 屏可选）`
                        : "进入对比：右侧可以从任意 trace 选一屏快照"
                  }
                >
                  <Columns2 className="h-3 w-3" />
                  {cmpKey ? "退出对比" : "对比"}
                </button>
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
                {/*
                  ★ 对比态：左边一列逐块差异，右边两屏并排。
                    **不进这里是刻意的** —— 这里是 `focused ?`（单块视图）链的
                    前面，而单块视图与对比互斥：单块是"看这一块"，对比是
                    "看两屏的差异"，同时开会让「哪一屏的哪一块」失去唯一答案。
                */}
                {compareActive ? (
                  <CompareView
                    leftArchive={selectedKey}
                    rightArchive={cmpKey}
                    rightRef={compareRightRef ?? undefined}
                    siblings={siblingArchives}
                    onPick={(k) => {
                      // 选了归档：清掉虚拟引用，让归档那份生效（并进 URL 可分享）
                      setCompareRightRef(null);
                      navigate(`/pages?arch=${selectedKey}&cmp=${k}`);
                    }}
                    onPickRef={(r) => setCompareRightRef(r)}
                    onAddSnapshot={() => setCompareAddOpen(true)}
                    onClose={() => {
                      setCompareOpen(false);
                      setCompareRightRef(null);
                      navigate(`/pages?arch=${selectedKey}`);
                    }}
                    onCollect={handleCompareCollect}
                    collecting={compareCollecting}
                    collectNote={compareCollectNote}
                    leftIframeRef={compareLeftIframe}
                    leftLabel={selected?.manifest.label ?? selectedKey}
                    rightLabel={
                      cmpKey
                        ? (siblingArchives.find((a) => a.archive_key === cmpKey)?.label ?? cmpKey)
                        : ""
                    }
                    /*
                      ★ 定位取自**左屏**（`selectedKey` 是基准/旧那一屏）：
                        这个功能的语义就是"旧屏的定位在右屏上还匹配吗"，
                        反过来没有意义（新屏的定位在旧屏上没有参照物）。
                      ★ `candidates` 可能还没到（首个请求在飞）—— 面板会先只显示
                        已保存定位，候选到位后自动补上，不需要挡 loading。
                    */
                    locators={allLocators}
                    candidates={compareCandidatesQuery.data}
                    locatorsLoading={locatorsQuery.isLoading}
                    onSelectLocator={(l) => setCompareLocatorSel(l ? l.selector : null)}
                    activeLocatorSelector={compareLocatorSel}
                  />
                ) : null}

                {!compareActive && focused && showRegionList ? (
                  <aside className="flex w-[196px] shrink-0 flex-col border-r border-border bg-card">
                    <RegionListPanel
                      /*
                        ★ 传 `scopedAll` 而不是 `saved`：这一屏没框的块也要在列表里
                          出现（带"这一屏无框"），否则列表面板显示 5 行而这一页有 7 块，
                          而那个差值在界面上**没有任何地方能看见**。
                          传进来之后，改名/改类型对它们照常可用。
                      */
                      regions={scopedAll}
                      activeId={focused.id}
                      loading={regionsQuery.isLoading}
                      currentArchive={selectedKey}
                      onSelect={(r) =>
                        navigate(`/pages?arch=${selectedKey}&region=${encodeURIComponent(r.signature)}`)
                      }
                      onFocus={(r) =>
                        navigate(`/pages?arch=${selectedKey}&region=${encodeURIComponent(r.signature)}`)
                      }
                      /*
                        ★ 切到有框的那份镜像，并**停在这块上**（`region=` 一起带过去）。

                          为什么不只切 `arch=`：那会回到整页视图，"我刚才点的是哪块"
                          又要重新找一遍。而人点"别的镜像"的动机恰恰是"我要看这块"。
                          切过去直接进单块视图，动作才有终点。
                      */
                      onSwitchArchive={(ak, r) =>
                        navigate(
                          `/pages?arch=${ak}&region=${encodeURIComponent(r.signature)}`,
                        )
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

                {/*
                  ★ 对比态下**不渲染**主画布：`CompareView` 已经自己画了两屏，
                    再多一个 iframe 就是三个画面同时在场，而且这一份还是
                    "基准屏"的第三份拷贝 —— 既浪费 7MB 文档，又让
                    "哪个是我在看的那一屏"没有答案。
                  ★ 判据是 `compareActive` 而非 `cmpKey`：右侧选虚拟快照时
                    URL 里没有 `cmp`，但对比视图**已经**在画左屏了。
                */}
                {compareActive ? null : (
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
                    /*
                      ★ 只在"点过定位、这一块真的缩放了"时开动画。
                        切换切块 / 首次打开不开：那时窗口从整块跳到某一段，
                        加动画会让人以为页面在动，而实际上什么都没发生。
                    */
                    anim={!!view?.zoomed}
                    scroll={!focused && wholeZoom > 0 && scale > pageScale}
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
                          staged={staged}
                          stagedActive={stagedActive}
                          probe={probeInput}
                          templateSet={templateProbe}
                          templateSets={otherTemplateSets}
                          onProbe={setProbeState}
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
                        这一页没有该切块（已删除，或链接指向别的页面）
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

                  {/*
                    ★ 块在、这一屏没框：**必须说出来**，否则单块视图是一片空白
                      页面，人只会以为页面坏了。
                    ★ 和上面那条（块不存在）是两条不同的提示：混成一条会让人
                      去找一块其实还在的块，或者以为"页面结构变了"而重新标一遍。
                  */}
                  {focusNoBox ? (
                    <div
                      data-tv-no-box="1"
                      className="flex shrink-0 items-center gap-2 border-t border-warning/40 bg-warning/10 px-3 py-1 text-2xs text-warning"
                    >
                      <AlertTriangle className="h-3 w-3 shrink-0" />
                      <span className="min-w-0 flex-1 truncate">
                        这块在这一屏没有标注过框（它在 {focused?.archives.length ?? 0} 份快照里有）
                        — 名称与类型仍可改，位置要在有框的快照里改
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
                )}

                {/* ── 定位：靠边固定时占一列，浮动时是可拖/可拉高的窗 ── */}
                {!compareActive && focused && showLocators && locDocked ? (
                  <DockedPanel width={LOC_DOCK_W} side="right" onToggleDock={toggleLocDock}>
                    <LocatorListPanel
                      locators={regionLocators}
                      activeId={activeLocatorId}
                      loading={locatorsQuery.isLoading}
                      collcting={collect.isPending}
                      canCollect
                      staged={staged}
                      stagedActive={stagedActive}
                      stagesaving={collect.isPending || patchLocator.isPending}
                      revealDrafts={collectTick}
                      onSelect={selectLocator}
                      onCollect={handleCollect}
                      onSelectStaged={selectStaged}
                      onDropStaged={(it) => dropStaged(it.selector)}
                      outlineAll={outlineAll}
                      onToggleOutlineAll={toggleOutlineAll}
                      outlineNote={outlineNote}
                      outlineNoteTone={outlineTone}
                      liveness={livenessQuery.data ?? null}
                      livenessLoading={livenessOn && livenessQuery.isFetching}
                      onCheckLiveness={handleCheckLiveness}
                      onBackfill={handleBackfill}
                      backfillNote={backfillNote}
                      onClose={() => {
                        setShowLocators(false);
                        setShowDetail(false);
                        placedDetailRef.current = false;
                      }}
                      title="定位"
                      emptyHint={`「${focused.name || "这块"}」还没有定位。点右上「采集」把区域里的元素收进来。`}
                      orphanCount={orphanLocators.length}
                      orphanHint="这一页有失去容器的标注（原切块已被删除）。它们没有被删掉 —— 切块只是容器，标注是人的判断；要重新归属请先选一块切块再采集。"
                    />
                  </DockedPanel>
                ) : !compareActive && focused && showLocators ? (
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
                      staged={staged}
                      stagedActive={stagedActive}
                      stagesaving={collect.isPending || patchLocator.isPending}
                      revealDrafts={collectTick}
                      onSelect={selectLocator}
                      onCollect={handleCollect}
                      onSelectStaged={selectStaged}
                      onDropStaged={(it) => dropStaged(it.selector)}
                      outlineAll={outlineAll}
                      onToggleOutlineAll={toggleOutlineAll}
                      outlineNote={outlineNote}
                      outlineNoteTone={outlineTone}
                      liveness={livenessQuery.data ?? null}
                      livenessLoading={livenessOn && livenessQuery.isFetching}
                      onCheckLiveness={handleCheckLiveness}
                      onBackfill={handleBackfill}
                      backfillNote={backfillNote}
                      onClose={() => {
                        // 详情是定位的附属：列表关了，详情留着就是孤儿
                        setShowLocators(false);
                        setShowDetail(false);
                        placedDetailRef.current = false;
                      }}
                      title="定位"
                      emptyHint={`「${focused.name || "这块"}」还没有定位。点右上「采集」把区域里的元素收进来。`}
                      orphanCount={orphanLocators.length}
                      orphanHint="这一页有失去容器的标注（原切块已被删除）。它们没有被删掉 —— 切块只是容器，标注是人的判断；要重新归属请先选一块切块再采集。"
                    />
                  </MovablePanel>
                ) : null}

                {!compareActive && focused && showDetail && detailDocked ? (
                  <DockedPanel width={DET_W} side="right" onToggleDock={toggleDetailDock}>
                    <LocatorDetailPanel
                      locator={activeLocator}
                      staged={stagedItem}
                      region={focused}
                      saving={patchLocator.isPending || collect.isPending}
                      onClose={() => setShowDetail(false)}
                      onSave={saveLocator}
                      onDelete={deleteLocatorById}
                      onSaveStaged={saveStaged}
                      candidates={savedCandidates}
                      activeCandidate={activeCandidate}
                      onPickCandidate={pickCandidate}
                      probeResults={probeResults}
                      templateDoc={templateDoc}
                      archiveKey={selectedKey}
                      onTemplateProbe={handleTemplateProbe}
                      onSuggestTemplate={handleSuggestTemplate}
                      aiCandidates={aiCandidatesForDetail}
                      aiAnalyze={aiAnalyzeDetail}
                    />
                  </DockedPanel>
                ) : !compareActive && focused && showDetail ? (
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
                      staged={stagedItem}
                      region={focused}
                      saving={patchLocator.isPending || collect.isPending}
                      onClose={() => setShowDetail(false)}
                      onSave={saveLocator}
                      onDelete={deleteLocatorById}
                      onSaveStaged={saveStaged}
                      candidates={savedCandidates}
                      activeCandidate={activeCandidate}
                      onPickCandidate={pickCandidate}
                      probeResults={probeResults}
                      templateDoc={templateDoc}
                      archiveKey={selectedKey}
                      onTemplateProbe={handleTemplateProbe}
                      onSuggestTemplate={handleSuggestTemplate}
                      aiCandidates={aiCandidatesForDetail}
                      aiAnalyze={aiAnalyzeDetail}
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
                      {focusedBox ? `${focusedBox.w}×${focusedBox.h}` : "这一屏无框"}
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
                      {vw}×{vh}
                    </span>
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

      {/*
        ★ 对比页专用：同一个对话框，但 `onConfirm` **不归档**。
          `AddSnapshotDialog` 的契约就是"只报告意图：调用方负责发请求"，
          所以这里一行都不改它 —— 选中的快照去哪，由调用方决定。
      */}
      <AddSnapshotDialog
        open={compareAddOpen}
        onClose={() => setCompareAddOpen(false)}
        busy={false}
        confirmLabel="用这一屏"
        pageHint={
          selected
            ? { host: selected.host.host, pathPattern: selected.pattern.path_pattern }
            : null
        }
        onConfirm={(v) => {
          setCompareRightRef(
            traceRef({
              traceId: v.traceId,
              frameId: v.frameId,
              seq: v.seq,
              phase: v.phase,
            }),
          );
          setCompareAddOpen(false);
        }}
      />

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

