import { useEffect, useMemo, useRef, useState } from "react";

import { ArchiveCanvas } from "@/components/pages/ArchiveCanvas";
import { LocatorDetailPanel } from "@/components/pages/LocatorDetailPanel";
import { LocatorListPanel } from "@/components/pages/LocatorListPanel";
import { LocatorOutline } from "@/components/pages/LocatorOutline";
import { Modal } from "@/components/ui/modal";
import { MovablePanel, type PanelPos } from "@/components/ui/panel";
import { api } from "@/lib/api/client";
import {
  archiveRef,
  fetchVirtualViewport,
  parseRef,
  refLabel,
  refToSrc,
} from "@/lib/snapshot-ref";
import type {
  CandidatesPartition,
  PageArchiveManifest,
  PageElement,
  RegionBox,
} from "@/lib/api/types";
import { collectOldLocators, isCollectedId, verifyTargetOf } from "@/lib/compare-locators";
import {
  iframeDocument,
  verifyLocators,
  type VerifyResult,
  type VerifyState,
} from "@/lib/preview/target-outline";

/**
 * 详情浮动面板的尺寸。
 *
 * ★ 与切块页的 `DET_W`（296）不同：那里的详情是一列，这里是浮在弹框上的
 *   独立窗口，太窄的话 selector（mono 长串）会被截得看不出差别。
 * ★ 高度给 420：`LocatorDetailPanel` 有名称/描述/备注/定位/模板/区域/几何
 *   七段，太矮要滚很多屏；而它自带滚动，给高一点只是"一次能多看到几段"。
 */
const DETAIL_W = 420;
const DETAIL_H = 420;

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
  leftArchive,
  rightArchive,
  rightRef,
  siblings,
  leftLabel,
  rightLabel,
  onPick,
  onPickRef,
  onAddSnapshot,
  onClose,
  onCollect,
  collecting,
  collectNote,
  leftIframeRef,
  locators,
  candidates,
  locatorsLoading,
  onSelectLocator,
  activeLocatorSelector,
}: {
  leftArchive: string;
  /** 右屏的**归档 key**（空 = 右侧还没选）。 */
  rightArchive: string;
  /**
   * 右屏引用（优先于 `rightArchive`）。
   *
   * ★ 允许它**不是归档**：`trc:` 表示 trace 里未物化的快照。这样
   *   "拿我的定位去和任意一份快照比"不需要先归档 —— 归档要写盘，
   *   而用户往往只是想看一眼。
   */
  rightRef?: string;
  siblings: PageArchiveManifest[];
  leftLabel: string;
  rightLabel: string;
  /** 选一个**已归档**的快照（会写进 URL，可分享）。 */
  onPick: (archiveKey: string) => void;
  /** 选一个**任意**引用（含虚拟快照，仅本地状态）。 */
  onPickRef?: (ref: string) => void;
  /** 打开「添加 DOM 页面」对话框（父组件提供，复用现有那个）。 */
  onAddSnapshot?: () => void;
  /** 关闭弹框（Esc / 点遮罩 / 右上角关闭都收敛到它）。 */
  onClose: () => void;
  /**
   * 把**左屏整页**的元素采集进本页定位库。
   *
   * ★ 语义是"整页"而不是"某一块"：对比弹框里没有"当前块"这个概念
   *   （它是两屏并排，不是在切一块）。强求块归属会让这个入口只能
   *   去切块页绕一圈再回来 —— 那正是它此前缺失的原因。
   */
  onCollect?: () => void;
  collecting?: boolean;
  /** 采集结果的即时回话（"采了 12 个 / 都在了，无需重复"）。 */
  collectNote?: string | null;
  /**
   * 左屏 iframe 的 ref（由父组件持有）。
   *
   * ★ 为什么要外露：整页采集要读左屏那份 DOM，而 iframe 在组件内部创建。
   *   父组件持有 ref 比"组件内采集完通过回调把 items 传出去"更好 ——
   *   后者要把 `elementsInRegion` / 去重 / 落盘三件事劈成两半跨组件传递，
   *   而它们本来就是一件事。
   */
  leftIframeRef?: React.RefObject<HTMLIFrameElement | null>;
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
  // ★ 左屏 iframe 用父组件给的 ref（整页采集要读它）；没给就自己建一个，
  //   这样描框（`LocatorOutline`）在任何调用方式下都还有得用。
  const ownLeftIframe = useRef<HTMLIFrameElement>(null);
  const leftIframe = leftIframeRef ?? ownLeftIframe;
  const rightIframe = useRef<HTMLIFrameElement>(null);
  const [stage, setStage] = useState({ lw: 0, lh: 0, rw: 0, rh: 0 });

  /**
   * 中间列是否折叠。
   *
   * ★ 为什么需要：弹框里两屏各占一半宽度，而中间列固定 320px ——
   *   1680 宽的窗口下左屏只剩 645px，2048 宽的页面按宽度适配后
   *   只有 621×312，下半屏是空的（页面本身是 2:1 的横图）。
   *   而对比的主任务是**看图**：把中间列收起来，两屏立刻各宽 160px。
   * ★ 默认展开：定位四态是这个界面最有信息量的部分，
   *   默认收起等于把它藏起来，那反而让人以为"对比只有两张图"。
   */
  const [panelOpen, setPanelOpen] = useState(true);

  /**
   * 点中一条定位时要**弹出详情弹框**的那一条（`null` = 不弹）。
   *
   * ★ 与 `activeLocatorSelector`（描框用）分开：
   *   - `activeLocatorSelector` 是**字符串**，它的用途是"两侧用同一条字符串描框"；
   *   - 这里是**整条 `PageElement`**，详情面板要读 name/desc/note/template 等字段，
   *     只给 selector 是拼不回来的。
   *   两者同时设置：点一行 = 既描框、又弹详情。
   *
   * ★ 默认就是弹框（不是停靠面板）：用户明确要求"默认点击后就是弹框的形式
   *   不是固定的那种"。停靠形态会把两屏再挤窄，而对比场景下宽度是稀缺资源。
   */
  const [detailLocator, setDetailLocator] = useState<PageElement | null>(null);

  /**
   * 详情浮动面板的位置与高度（受控）。
   *
   * ★ 与切块页一样由调用方持有：`MovablePanel` 内部不存位置，
   *   否则任何重渲染都会把面板弹回初始坐标（那个 bug 在切块页踩过）。
   * ★ 初始位置靠右：中间列在屏幕中央，详情放右侧才不会盖住它。
   */
  const [detailPos, setDetailPos] = useState<PanelPos>({ x: 0, y: 0 });
  const [detailH, setDetailH] = useState(DETAIL_H);
  // 打开时把初始坐标算成"靠右居中"，只算一次
  useEffect(() => {
    if (!detailLocator) return;
    setDetailPos((cur) =>
      cur.x || cur.y
        ? cur
        : {
            x: Math.max(0, window.innerWidth - DETAIL_W - 64),
            y: Math.max(24, Math.round((window.innerHeight - DETAIL_H) / 2)),
          },
    );
  }, [detailLocator]);

  /**
   * 右屏的引用：`rightRef` 优先，否则用 `rightArchive` 包一层。
   *
   * ★ 空串 = **右侧还没选**（不是错误）。这时右屏位置显示"选择要对比的
   *   页面"+「添加 DOM 页面」，而不是画一个空 iframe ——
   *   空 iframe 看起来像加载失败，而实际是"你还没选"。
   */
  const resolvedRightRef = useMemo(() => {
    if (rightRef) return rightRef;
    if (!rightArchive) return "";
    /*
      ★ `rightArchive` 的**名字**说是 archive，但它装的是 URL 里那个 `cmp=`
        的原文 —— 而 `cmp=` 可以是一条完整引用（`trc:5:frame@main:5:after`）。

        原先这里无脑 `archiveRef(rightArchive)`，于是 `trc:...` 被包成
        `arc:trc:...`，最终拼出
        `/api/archives/trc:5:frame@main:5:after/page.html` —— 那个地址
        当然 404，右屏是一个**空文档**，于是所有定位都判 `miss`，
        界面上是一片红叉。而标题栏显示的还是原始串，看起来像"引用识别失败"，
        实际是"引用识别对了，但被二次包装"。

      ★ 判据用"有没有前缀分隔符"，不用 `startsWith("trc:")`：
        将来加第三种引用（比如 `snap:`）时这里不用再改一次。
    */
    return /^[a-z]+:/.test(rightArchive) ? rightArchive : archiveRef(rightArchive);
  }, [rightRef, rightArchive]);

  const rightParsed = useMemo(() => parseRef(resolvedRightRef), [resolvedRightRef]);

  /**
   * 右屏的**真实**视口（归档或虚拟都走这里）。
   *
   * ★ 必须问出来，不能给默认值：两侧各自按自己的视口算 scale，
   *   视口猜错会让"同一块在两屏里看起来不同宽" —— 那是缩放造成的假差异，
   *   而对比最容易误读的就是这个。
   * ★ 原来说"归档侧的视口从 `/diff` 里来"，删掉「差异」tab 后那个来源没了，
   *   所以这里统一按引用种类分流：`arc:` → `/archives/{key}/view`，
   *   `trc:` → `/traces/{id}/view`。两条都返回 `{viewport:{w,h}}`。
   */
  const [rightViewport, setRightViewport] = useState<{
    w: number;
    h: number;
  } | null>(null);
  useEffect(() => {
    if (!rightParsed) {
      setRightViewport(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      if (rightParsed.kind === "trace") {
        const vp = await fetchVirtualViewport(rightParsed);
        if (!cancelled) setRightViewport(vp);
        return;
      }
      try {
        const v = await api.archiveView(rightParsed.archiveKey);
        const vp = (v as { viewport?: { w?: number; h?: number } }).viewport;
        if (!cancelled && vp?.w && vp?.h) setRightViewport({ w: vp.w, h: vp.h });
        else if (!cancelled) setRightViewport(null);
      } catch {
        if (!cancelled) setRightViewport(null);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [rightParsed]);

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
  /** 右屏 iframe 每次 load 完成 +1 —— 用来触发重验。 */
  const [rightLoadTick, setRightLoadTick] = useState(0);

  /*
    ★ 给右屏 iframe 挂 load 监听，而不是改 `ArchiveCanvas` 加 `onLoad`：
      那个组件的契约是"画一屏、报告意图"，塞一个只在对比场景用得上的
      回调会污染它；而这里本来就已经持有 `rightIframe` 这个 ref。

    ★ 为什么必须等 load：`verifyKey` 变化时 effect 会立刻跑，
      而那时新的 iframe 往往还没 load（`readyState === "loading"`）。
      原来的实现靠"重试 40 次 × 100ms"去赌，赌输了就留一片"miss"。
      有了这个 tick，load 完成会**再触发一次** effect —— 那是确定事件，
      不是靠时间窗猜。
  */
  useEffect(() => {
    const el = rightIframe.current;
    if (!el) return;
    const onLoad = () => setRightLoadTick((n) => n + 1);
    el.addEventListener("load", onLoad);
    // 挂载时可能已经 load 完了（React 事件时机），补一次
    if (el.contentDocument?.readyState === "complete") setRightLoadTick((n) => n + 1);
    return () => el.removeEventListener("load", onLoad);
  }, [resolvedRightRef]);

  const verifyKey = `${leftArchive}|${resolvedRightRef}|${rightLoadTick}|${verifyTargets.join("\u0001")}`;
  useEffect(() => {
    /*
      ★ 右侧没选时**什么结论都不给**。

        原先这里只判 `verifyTargets.length`，于是右侧为空时
        `rightIframe.current` 是 null（右屏那个分支根本没渲染），
        重试 4 秒后放弃、`verify` 留空 —— 而面板把"查不到结论"
        渲染成红叉，看起来像"85 条定位全坏了"。

        那不是"坏了"，是"没在比"。所以这里显式清空并返回，
        面板那边也要能表达"未验证"这个第三态（见 `verifyBySelector`）。
    */
    if (!verifyTargets.length || !resolvedRightRef) {
      setVerify({});
      setVerifyLoading(false);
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

  /**
   * 只统计**已保存**定位的分布。
   *
   * ★ 为什么不连同采集候选一起算：候选是"这一屏还能怎么定位这个元素"，
   *   一条元素可能带 3~4 条候选。把它们混进来会让分母虚高、比例失真 ——
   *   实测同一场景，已保存 85 条里 51 条不中（60%），
   *   而混入候选后 276 条里只有 141 条不中（51%），
   *   于是"大面积对不上"这个提示反而不触发了。
   *   用户真正在维护的是那 85 条，判断依据就该是它们。
   */
  const verifyStats = useMemo(() => {
    const out = { hit: 0, multi: 0, miss: 0, invalid: 0 };
    const saved = new Set(
      oldLocators.filter((l) => !isCollectedId(l.id)).map((l) => l.selector),
    );
    for (const [sel, r] of Object.entries(verify)) {
      if (!saved.has(sel)) continue;
      out[r.state] += 1;
    }
    const total = out.hit + out.multi + out.miss + out.invalid;
    return { ...out, total };
  }, [verify, oldLocators]);

  /**
   * 不中比例过高时提示"可能选错了那一屏"。
   *
   * ★ 阈值 60% + 至少 5 条：低于这个规模时比例没有统计意义
   *   （3 条里 2 条不中就报"全错"会误导）。
   * ★ 只说"可能"，不下结论：真实改版也可能让大半定位失效，
   *   而那种情况恰恰是用户想知道的。提示要能区分这两种可能，所以
   *   它建议的动作是"换一屏试试"，不是"你的定位坏了"。
   */
  const likelyWrongSnapshot =
    verifyStats.total >= 5 && verifyStats.miss / verifyStats.total >= 0.6;

  // 量**两侧各自**的可用区。
  //
  // ★ 原来只量一侧（`leftStage`）然后用"两屏视口最大值"去算一个共用 scale ——
  //   那是"比例不对"的真正原因：左屏视口 2048、可用区只有 ~400px 时
  //   `scale = 400/2048 ≈ 0.2`，画面缩成一小块、周围全是空白。
  //   而两侧可用区其实**不等宽**（中间列固定 320px，左右各占剩余的一半，
  //   但左屏外面还有左侧树，进弹框后更是完全不同的容器）。
  // ★ 现在各量各的：每侧按**自己**的可用区 fit。两侧页面尺寸本来就可能
  //   不同（2048 宽和 1280 宽的两屏），要求"看起来一样宽"本身就是错的 ——
  //   那会为了对齐而牺牲可读性。
  useEffect(() => {
    const measure = () => {
      const l = leftStage.current;
      const r = rightStage.current;
      setStage({
        lw: l ? l.clientWidth : 0,
        lh: l ? l.clientHeight : 0,
        rw: r ? r.clientWidth : 0,
        rh: r ? r.clientHeight : 0,
      });
    };
    const ro = new ResizeObserver(measure);
    if (leftStage.current) ro.observe(leftStage.current);
    if (rightStage.current) ro.observe(rightStage.current);
    measure();
    return () => ro.disconnect();
  }, []);

  /*
    ★ 两侧的视口**各自问出来**，不再从 `/diff` 蹭。

      原先 `diff.left.viewport` / `diff.right.viewport` 顺带提供了视口，
      所以删掉「差异」tab 时这里必须补上 —— 否则会静默退到 2048×1031 的
      兜底值，表现为"某一屏的比例不对"，而那种错误不会报任何东西。

      ★ 归档侧用 `/archives/{key}/view`，虚拟侧用 `/traces/{id}/view`：
        两条都是"这份快照的元素视图"，都带 `viewport`，语义一致。
    */
  const [leftViewport, setLeftViewport] = useState<{ w: number; h: number } | null>(null);
  useEffect(() => {
    if (!leftArchive) {
      setLeftViewport(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const v = await api.archiveView(leftArchive);
        const vp = (v as { viewport?: { w?: number; h?: number } }).viewport;
        if (!cancelled && vp?.w && vp?.h) setLeftViewport({ w: vp.w, h: vp.h });
      } catch {
        // 读不到就保持 null，退回兜底常量 —— 不比"用错的值"更糟
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [leftArchive]);

  const lw = leftViewport?.w ?? 2048;
  const lh = leftViewport?.h ?? 1031;
  // ★ 右屏用问出来的 `rightViewport`（归档 / 虚拟都覆盖）。不给时退回左屏 ——
  //   那是"还没拿到"的兜底，不是猜测值。
  const rw = rightViewport?.w ?? lw;
  const rh = rightViewport?.h ?? lh;

  /**
   * 每侧**独立**的适配比：按各自的可用区与各自视口算。
   *
   * ★ 减 24 不是 16：`ArchiveCanvas` 的 stage 是 `p-3`（左右各 12px = 24px），
   *   而可用区是**含 padding 的** clientWidth。减 16 会让画面比可用区宽 8px，
   *   被 stage 的 `overflow-hidden` 从右边削掉一条。
   * ★ 上限 1：不放大。放大到 1 以上会让像素被拉伸，"看起来糊"比"小一点"更糟。
   */
  const fitScale = (availW: number, availH: number, vpw: number, vph: number): number => {
    if (availW <= 0 || availH <= 0) return 0.4;
    return Math.min(1, (availW - 24) / vpw, (availH - 24) / vph);
  };
  const leftScale = fitScale(stage.lw, stage.lh, lw, lh);
  const rightScale = fitScale(stage.rw, stage.rh, rw, rh);

  const fullLeft: RegionBox = { x: 0, y: 0, w: lw, h: lh };
  const fullRight: RegionBox = { x: 0, y: 0, w: rw, h: rh };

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
    /*
      ★ 全屏弹框（不是内嵌三列）。

        内嵌版把两屏挤在剩余宽度里 —— 实测 1680 宽窗口下每屏只剩 ~400px，
        2048 宽的页面被缩到 0.2 倍，画面缩成一小块、周围全是留白，
        「比例不对」的观感就来自这里。而对比这件事**天然需要宽度**：
        两屏并排本来就该占满屏幕。

      ★ 用 `Modal`（原生 `<dialog>`）：Esc 关闭、焦点陷阱、`::backdrop`
        遮罩都是浏览器给的，不用自己写。`backdrop:bg-black/60` 在它里面，
        所以"全屏遮挡"是现成的。
      ★ 尺寸用 `w-[96vw] h-[92vh]`：`Modal` 默认是 `w-fit`（由内容决定），
        而这里要的是"尽量大"，所以显式给宽高。
    */
    <Modal
      open
      onClose={onClose}
      title={
        <div className="flex items-center gap-2">
          <span className="text-xs font-medium">对比</span>
          <span className="mono truncate text-2xs text-faint-foreground">
            {leftLabel} → {rightParsed ? refLabel(rightParsed) : "未选"}
          </span>
        </div>
      }
      footer={
        /*
          ★ 这里只留**采集回执**和「关闭」。
            采集按钮已经移到中间列 tab 头的右上角（挨着「定位」），
            理由见那里的注释。回执留在底部是因为它是一过性的状态文字，
            放在标题条里会把标签挤变形。
        */
        <div className="flex w-full items-center gap-2">
          {collectNote ? (
            <span
              data-tv-cmp-collect-note
              className="min-w-0 flex-1 truncate text-2xs text-primary"
            >
              {collectNote}
            </span>
          ) : (
            <span className="min-w-0 flex-1 truncate text-2xs text-faint-foreground" />
          )}
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 rounded border border-border px-2.5 py-1 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            关闭
          </button>
        </div>
      }
      fullscreen
      className="h-[92vh]"
      bodyClassName="relative h-full w-full"
    >
      <div className="flex min-h-0 min-w-0 flex-1">
      {/*
        ── 左屏（旧）────────────────────────────────────────────────────
        ★ 这是**定位的来源屏**：右边中间列列出的每条定位都出自这一屏。
          它本身不描框（描框的对照在右屏），避免两侧都花。
      */}
      <SideCanvas
        label={leftLabel}
        refStr={leftArchive}
        stageRef={leftStage}
        iframeRef={leftIframe}
        viewport={{ w: lw, h: lh }}
        win={fullLeft}
        scale={leftScale}
      />

      {/*
        ── 中间列：定位 / 差异 ──────────────────────────────────────────
        ★ 为什么放中间：定位是"拿左边去比右边"的中介物。放左栏时它离右屏
          隔着一整块画布，眼睛要在两处跳；放中间则"左屏的定位 → 中间的结论
          → 右屏的对应元素"是一条直线。
        ★ 320px：够放下 selector（mono 截断）与四态徽章，同时不把两屏压窄。
      */}
      <aside
        className={
          "flex shrink-0 flex-col border-x border-border bg-card transition-[width] " +
          (panelOpen ? "w-[320px]" : "w-8")
        }
      >
        {/* 标题条：只有「定位」一件事，所以是标题而不是 tab */}
        <div className="flex h-8 shrink-0 items-center gap-0.5 border-b border-border px-1">
          {panelOpen ? (
            <span className="flex min-w-0 flex-1 items-center gap-1 pl-1 text-2xs font-medium text-primary">
              定位
              <span className="mono text-faint-foreground">{oldLocators.length}</span>
            </span>
          ) : null}
          {/*
            ★ 采集按钮放在**中间列 tab 头的右上角**（「定位」的右侧）。

              它原来在弹框底部工具条上。移上来有两个实际原因：
              - 采集产出的是**定位**，动作与它作用的对象应该挨在一起；
                放在底部会让人以为它是"整个对比"的操作。
              - 底部工具条很窄，那句"采集是整页范围的"说明和按钮争空间，
                按钮被挤到最左、离视线焦点（中间列）很远。

            ★ 折叠中间列时**不显示**：收起来就只剩一个 32px 的窄条，
              里面放不下这个按钮，硬塞会把点击区压到几乎点不中。
              展开后它就在「定位」标题旁边，位置是固定的。
          */}
          {panelOpen && onCollect ? (
            <button
              type="button"
              data-tv-cmp-collect
              disabled={collecting}
              onClick={onCollect}
              className="shrink-0 rounded px-1 text-[10px] text-primary hover:bg-accent disabled:opacity-40"
              title="把左屏这一页里的元素收进本页定位库（整页，不归属某一块）"
            >
              {collecting ? "采集中…" : "采集"}
            </button>
          ) : null}
          {/*
            ★ 折叠开关放在这一列自己的头上：把它放进标题栏会让人
              去"整个弹框的设置"里找，而这只是中间这一列的宽窄。
          */}
          <button
            type="button"
            data-tv-cmp-panel-toggle={panelOpen ? "1" : "0"}
            onClick={() => setPanelOpen((v) => !v)}
            className="shrink-0 rounded px-1 text-2xs text-faint-foreground hover:bg-accent hover:text-foreground"
            title={panelOpen ? "收起中间列（两屏变宽）" : "展开中间列（看定位四态）"}
          >
            {panelOpen ? "»" : "«"}
          </button>
        </div>

        {/*
          ★ 「大面积对不上」时先说清最可能的原因。
            实测：同一批 85 条定位，右侧选对那一屏是全中，选另一条操作
            就变成 31 中 / 51 不中。不说这句话的话，人会以为是定位坏了
            去改定位数据，而真正该做的是换一屏对比。
          ★ 只给提示、不改任何判定：真实改版也会让大半定位失效，
            那种情况正是要看的，不能被这行提示"安慰"掉。
        */}
        {likelyWrongSnapshot ? (
          <div
            data-tv-cmp-warn="wrong-snapshot"
            className="shrink-0 border-b border-border bg-warning/15 px-2 py-1 text-[10px] leading-4 text-warning"
          >
            这一屏有 {verifyStats.miss}/{verifyStats.total} 条对不上。
            {rightParsed?.kind === "trace"
              ? "右侧是 trace 快照，试试同一 trace 里的另一条操作——选错那一屏也会大面积对不上。"
              : "换一屏对比试试，或确认这一屏是否真的改过版。"}
          </div>
        ) : null}

        {!panelOpen ? null : (
          <LocatorListPanel
            /*
              ★ 复用切块页那套面板：只要数据、只报告意图、不假设位置。
                这里传的是**左屏的定位**，`verify` 是本次新增的可选结论列。
            */
            locators={oldLocators}
            activeId={activeLocatorSelector ?? null}
            loading={locatorsLoading}
            onSelect={(l) => {
              // 单击 = 描框（父组件据此画两侧的框）。**不弹详情。**
              onSelectLocator?.(l);
            }}
            onOpenDetail={(l) => setDetailLocator(l)}
            verify={
              // 没传 verify 目标时（父组件没给 candidates）就不显示这一列
              verifyTargets.length ? verifyBySelector : undefined
            }
            verifyLoading={verifyLoading}
            title="定位"
            emptyHint="左屏还没有定位。先在切块页采集或保存定位，这里就能看到它们在新屏上还匹配不匹配。"
          />
        )}

        {/*
          ★ 右侧那一屏的**已归档候选列表**。
            「右边的这一屏」这个标题和「+ 添加 DOM 页面」按钮都已移走：
            前者是纯标签（列表内容自己说明是右边那一屏），
            后者移到右屏空态里（见下面的 `data-tv-cmp-add-empty`）——
            那里才是"还没有选"的现场，而不是一个常驻在角落的按钮。

          ★ 列表本身保留：这一页有 2 份以上归档时，它是唯一的切换入口。
            没有候选时**整块不渲染**，不留一行"这一页还没有别的归档"的废话。
        */}
        {siblings.length ? (
          <div className="shrink-0 border-t border-border p-1">
            {siblings.map((a) => (
              <button
                key={a.archive_key}
                type="button"
                data-tv-cmp-pick={a.archive_key}
                onClick={() => onPick(a.archive_key)}
                title={`${a.label}\n${a.archive_key}`}
                className={
                  "mb-0.5 flex w-full items-center gap-1 rounded px-1 py-0.5 text-left text-[10px] " +
                  (a.archive_key === rightArchive && !rightRef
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
        {/*
          当前选中的是**虚拟快照**时单独列一行：它不在 `siblings` 里
          （那不是归档），不说出来的话用户会以为自己的选择丢了。
          ★ 点它可以"固定"为当前对比对象（`onPickRef`）—— 父组件据此把
            选择从"临时预览"升级为"确认使用"。不传就只是个展示行。
        */}
        {rightParsed?.kind === "trace" ? (
          <div className="shrink-0 border-t border-border p-1">
            <button
              type="button"
              data-tv-cmp-picked-virtual={resolvedRightRef}
              onClick={() => onPickRef?.(resolvedRightRef)}
              disabled={!onPickRef}
              className="flex w-full items-center gap-1 rounded bg-warning/15 px-1 py-0.5 text-left text-[10px] text-warning disabled:cursor-default"
              title="未归档：没有标注框，块级差异不适用"
            >
              <span className="min-w-0 flex-1 truncate">{refLabel(rightParsed)}</span>
              <span className="shrink-0">未物化</span>
            </button>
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
        {resolvedRightRef ? (
          <SideCanvas
            label={rightLabel}
            refStr={resolvedRightRef}
            stageRef={rightStage}
            iframeRef={rightIframe}
            viewport={{ w: rw, h: rh }}
            win={fullRight}
            scale={rightScale}
            /*
              ★ 「换一屏」必须留在**右屏标题条**上。

                原来「+ 添加 DOM 页面」在中间列底部是常驻的，删掉它之后
                就只剩"右屏还没选"那个空态里还有入口 —— 也就是说
                **选完之后再也换不了**，只能关掉整个对比重进。
                这是移动按钮时必须一起解决的问题，否则删出来的就是一个死胡同。
            */
            action={
              onAddSnapshot ? (
                <button
                  type="button"
                  data-tv-cmp-add
                  onClick={onAddSnapshot}
                  className="shrink-0 rounded px-1 text-[10px] text-primary hover:bg-accent"
                  title="换一屏：从任意 trace 选一份快照加入对比（不归档、不写盘）"
                >
                  换一屏
                </button>
              ) : null
            }
          />
        ) : (
          /*
            ★ 右侧没选时**不画空 iframe**：空 iframe 看起来像加载失败，
              而实际是"你还没选"。这里显式给出下一步动作。
          */
          <div className="flex min-w-0 flex-1 flex-col items-center justify-center gap-2 bg-card text-faint-foreground">
            <div className="text-2xs">右侧还没有选要对比的页面</div>
            {onAddSnapshot ? (
              <button
                type="button"
                data-tv-cmp-add-empty
                onClick={onAddSnapshot}
                className="rounded border border-border px-2 py-1 text-2xs text-primary hover:bg-accent"
              >
                + 添加 DOM 页面
              </button>
            ) : null}
          </div>
        )}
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

      {/*
        ── 元素详情（双击中间列的一行打开）──────────────────────────────
        ★ 容器直接复用 `MovablePanel` —— 与切块页**同一个**浮动面板容器
          （可拖动、可拉高、`fixed z-40`）。第一版我自己写了个
          `absolute` 遮罩卡片，那是重复实现：它不能拖动、不能调高度，
          还得多写一套遮罩与层级处理，而且行为和切块页不一致。
        ★ 内容复用 `LocatorDetailPanel` 且 `readOnly` —— 它源码里就有这个
          开关（注释写着"对比视图"），保存/删除区会自动隐藏。
        ★ 不用 `Modal`：外层对比弹框已经 `showModal()` 拿到焦点陷阱，
          再开一个原生 `<dialog>` 会抢焦点、让 Esc 语义含糊。
          `MovablePanel` 是普通 `fixed` 元素，不动焦点，正好合适。
      */}
      {detailLocator ? (
        <div data-tv-cmp-detail>
          <MovablePanel
            pos={detailPos}
            width={DETAIL_W}
            height={detailH}
            onMove={setDetailPos}
            onResize={(h) => setDetailH(Math.max(200, h))}
          >
            <LocatorDetailPanel
              locator={detailLocator}
              // ★ 只读：对比场景的定位属于左屏那一页，改名/删除会写回
              //   那份数据，而用户此刻只是在看"这条为什么没匹配上"。
              readOnly
              onSave={() => {
                /* 只读形态下永远不会被调用（面板内部按 readOnly 隐藏了保存区） */
              }}
              onClose={() => setDetailLocator(null)}
              // 候选与探针都不传：它们要读具体 iframe 的 DOM，而对比场景的
              // "当前文档"是右屏那一份，语义与切块页不同，给了反而会指错。
            />
          </MovablePanel>
        </div>
      ) : null}
    </Modal>
  );
}

/** 一屏的画面 + 它的标题条。两侧结构必须完全一样，否则"看起来不一样"分不清是页面变了还是布局变了。 */
function SideCanvas({
  label,
  refStr,
  stageRef,
  iframeRef,
  viewport,
  win,
  scale,
  action,
}: {
  label: string;
  /** 快照引用（`arc:` / `trc:` / 裸 key），见 `lib/snapshot-ref.ts`。 */
  refStr: string;
  stageRef: React.RefObject<HTMLDivElement | null>;
  iframeRef: React.RefObject<HTMLIFrameElement | null>;
  viewport: { w: number; h: number };
  win: RegionBox;
  scale: number;
  /**
   * 标题条右侧的附加操作（右屏用来放「换一屏」）。
   *
   * ★ 做成插槽而不是写死：左屏不需要这个按钮（左侧固定为选中的归档），
   *   把"只有右屏才有"的动作写进共用组件会让左屏白占一个位置。
   */
  action?: React.ReactNode;
}) {
  const ref = parseRef(refStr);
  const src = ref ? refToSrc(ref) : "";
  const kindLabel = ref?.kind === "trace" ? "未物化" : "";
  return (
    <div className="flex min-w-0 flex-1 flex-col">
      <div className="flex h-7 shrink-0 items-center gap-1.5 border-b border-border bg-card px-2 text-[10px] text-faint-foreground">
        {kindLabel ? (
          <span
            className="shrink-0 rounded bg-warning/20 px-1 text-[9px] font-semibold text-warning"
            title="这是 trace 里的快照，没有归档 —— 没有标注框，块级差异不适用"
          >
            {kindLabel}
          </span>
        ) : null}
        <span className="mono min-w-0 flex-1 truncate" title={refStr}>
          {label || (ref ? refLabel(ref) : refStr)}
        </span>
        {action}
        <span className="mono shrink-0">
          {viewport.w}×{viewport.h}
        </span>
      </div>
      <ArchiveCanvas
        key={refStr}
        stageRef={stageRef}
        iframeRef={iframeRef}
        src={src}
        title={label || refStr}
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
