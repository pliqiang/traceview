import { useEffect, useRef } from "react";
import { AlertTriangle, CircleSlash, Loader2, Plus, ShieldAlert, SquareDashed } from "lucide-react";

import type { LivenessStatus, PageElement, PageLiveness } from "@/lib/api/types";
import type { VerifyState } from "@/lib/preview/target-outline";
import { PanelShell, panelRowClass } from "@/components/ui/panel";

/**
 * 一条定位的检测结论，收成"列表里能看见的一小片"。
 *
 * ★ 为什么要有这个映射，而不是让组件自己判断状态：
 *   状态文案、颜色、有没有徽章是**同一件事的三个面**，分散在两处写必然漂移
 *   （改了一处忘了另一处，界面就会用绿色的"正常"配 `gone` 的文案）。
 */
const LIVENESS_VIEW: Record<
  LivenessStatus,
  { label: string; short: string; cls: string; badge: string }
> = {
  // 坏的三种：都要显眼。`mismatch` 最危险 —— 它不报错，只是指错了元素
  gone: {
    label: "找不到",
    short: "找不到",
    cls: "bg-danger/15 text-danger",
    badge: "bg-danger/20 text-danger",
  },
  ambiguous: {
    label: "指向不明",
    short: "多个",
    cls: "bg-warning/15 text-warning",
    badge: "bg-warning/20 text-warning",
  },
  mismatch: {
    label: "指错了元素",
    short: "指错",
    cls: "bg-danger/15 text-danger",
    badge: "bg-danger/20 text-danger",
  },
  // 判不了：灰色。**不能**用绿色 —— 那等于用"没检查"冒充"检查通过"
  unsupported: {
    label: "无法判断",
    short: "未知",
    cls: "bg-accent text-muted-foreground",
    badge: "bg-accent text-faint-foreground",
  },
  ok: {
    label: "正常",
    short: "正常",
    cls: "bg-success/15 text-success",
    badge: "bg-success/20 text-success",
  },
};

/**
 * 跨屏匹配结论 → 徽章。
 *
 * ★ 符号与 `PROBE_GLYPH`（`lib/preview/target-outline.ts`）保持同一套
 *   `✓ / ≠ / ✗ / –`：同一个人在同一个界面里不该学两套符号。
 *
 * ★ `hit` 也画徽章（不像 `liveness` 的 `ok` 那样省略）：这个面板里
 *   **默认排序会把 `miss` 顶到最前**，且 `hit` 组默认折叠 —— 展开时
 *   没有勾会让人以为"这一条没验"。而 `liveness` 的场景里全是正常项时
 *   每行一个「正常」才是噪音。两者取舍相反，因为列表的组织方式不同。
 *
 * ★ `invalid` 用灰色而不是红色：它是"我们求不了"，不是"元素没了"。
 *   染成红色会被读成定位坏了，进而触发一次不该有的修复。
 */
const VERIFY_VIEW: Record<
  VerifyState,
  { glyph: string; label: string; cls: string }
> = {
  hit: { glyph: "✓", label: "唯一命中", cls: "bg-success/20 text-success" },
  multi: { glyph: "≠", label: "命中多个", cls: "bg-warning/20 text-warning" },
  miss: { glyph: "✗", label: "匹配不到", cls: "bg-danger/20 text-danger" },
  invalid: { glyph: "–", label: "求不了", cls: "bg-accent text-faint-foreground" },
};


/** 还没保存的定位（只在内存里，没有 id）。点它进详情列填名字，保存才落盘。 */
export interface StagedLocator {
  selector: string;
  /**
   * 可读、可移植的标准 CSS 定位（`lib/locator.ts` 生成）。
   *
   * ★ 和 `selector` 分开，是**两种职责**，不是同一件事的两种写法：
   *   `selector` = 身份，用于描框与「框 ↔ 列表行」对照。它在这一屏量出来，
   *                所以框的位置和它对得上；换一屏可能命中不到。
   *   `locator`  = 操作，保存/导出/给别的框架用。可读、可移植。
   *   合并会让"描框"或"保存"其中一头失效。
   */
  locator?: string;
  /** `locator` 是否只能靠位置序号 —— 是的话界面标「靠位置」。 */
  locator_positional?: boolean;
  /** 同一元素的多条定位候选，按置信度降序；默认取第一条。 */
  locator_candidates?: import("@/lib/locator").LocatorCandidate[];
  tag: string;
  text: string;
  /**
   * 采集那一刻量到的局部几何（相对区域左上角）。
   *
   * ★ 必须带着：几何只能在 iframe 里现算，父窗口不知道坐标。丢了它，
   *   保存时就得再量一次 —— 而那时 DOM 可能已经变了（页面重渲染过），
   *   量到的就不是人当时看到的那个位置。这不是可选项，是事实的一部分。
   */
  local_box: { x: number; y: number; w: number; h: number };
  /** 人填的名字；空串 = 还没命名（保存前必须有）。 */
  name: string;
  /**
   * 采集时给出的**模板建议**（预填、未确认）。
   *
   * ★ 只是预填，绝不落盘：`label` 强制留空，人在详情列命名并保存才写库。
   *   与 `locator_candidates` 一样只活在内存里（docs/dom-regions.md §6.4.3）。
   */
  template_suggestion?: import("@/lib/template-locator").TemplateSuggestion | null;
  /**
   * 这条草稿是从 **AI 候选采纳**来的（T6-8）。
   *
   * ★ 和 `locator_candidates` / `template_suggestion` 一样只活在内存里、
   *   不落盘 —— 但**必须一路带到保存**：保存时它要跟着进 `CollectItem`，
   *   否则「AI 生成」下次还会为这个元素再花一次钱。
   * ★ 缺省（`undefined`）= 人采集的，与既有行为完全一致。
   */
  from_ai?: boolean;
  /** 采纳的是哪一条 AI 候选（`ai_suggestions.json` 的 `key`）。 */
  ai_suggestion_key?: string;
}

/**
 * 失效检测的汇总条。
 *
 * ★ 这一块存在的理由：「定位坏了」现在**没有任何地方会说**。归档是历史
 *   快照，坏掉之后要等某个自动化脚本跑到那一步才发现，那时现场已经过去了。
 *
 * ★ 三条硬规矩：
 *   1. **坏的和判不了的必须分开两句说**。混成"共 N 条有问题"，一次 DOM
 *      读取失败会显示成"页面全改版了"。
 *   2. 没有结论时**不说"全部正常"**，说"还没检查" —— 前者是编的。
 *   3. 每条坏掉的都给出 `why`（变了什么），不是一个分数。
 */
function LivenessBar({
  liveness,
  loading,
  onCheck,
  onBackfill,
  backfillNote,
  draftCount = 0,
  savedCount = 0,
}: {
  liveness: PageLiveness | null;
  loading?: boolean;
  onCheck?: () => void;
  onBackfill?: () => void;
  backfillNote?: string | null;
  /** 这块**还没保存**的行数。它们不在检查范围里，必须当面说清。 */
  draftCount?: number;
  /** 这块**已保存**的行数。用来判断"面板上的数字全是未保存的"这种情形。 */
  savedCount?: number;
}) {
  const c = liveness?.counts ?? {};
  const broken = liveness?.broken.length ?? 0;
  const undetermined = liveness?.undetermined.length ?? 0;
  const okCount = c.ok ?? 0;
  /*
    ★ 检查的是**当前切块**的已保存定位（后端按 region_id 过滤）。
      上一版直接检查整页：面板标题写「定位 7」，横幅里却写「全部 75 条都还能对上」
      —— 用户的第一反应必然是"我哪来的 75 条"。采集在切块内、验证也在切块内。
  */
  const total = liveness ? broken + undetermined + okCount : 0;
  // ★ 只有"真的坏了"才用危险色。判不了用中性色，正常用成功色。
  const tone =
    broken > 0
      ? "border-danger/30 bg-danger/10 text-danger"
      : undetermined > 0
        ? "border-border bg-accent/40 text-muted-foreground"
        : liveness
          ? "border-success/30 bg-success/10 text-success"
          : "border-border bg-accent/40 text-muted-foreground";

  return (
    <div
      data-tv-liveness="1"
      data-tv-liveness-scope="block"
      data-tv-liveness-total={total}
      data-tv-liveness-broken={broken}
      data-tv-liveness-undetermined={undetermined}
      className={"border-b px-2 py-1 text-[10px] leading-snug " + tone}
    >
      <div className="flex items-start gap-1">
        {broken > 0 ? (
          <ShieldAlert className="mt-px h-2.5 w-2.5 shrink-0" />
        ) : undetermined > 0 ? (
          <CircleSlash className="mt-px h-2.5 w-2.5 shrink-0" />
        ) : null}
        <span className="min-w-0 flex-1" data-tv-liveness-text="1">
          {loading ? (
            "正在检查定位是否还有效…"
          ) : savedCount === 0 ? (
            /*
              ★ 一块一条已保存定位都没有时，「检查」这个按钮不该出现：
                它检查的是已保存定位，这块没有 —— 点下去只会得到 0 条，
                或者（上一版）得到整页的 75 条，看起来像检查错了对象。
            */
            "检查只看已保存的定位 —— 这块一条都还没有"
          ) : !liveness ? (
            "还没有检查过这块的已保存定位在这份快照上是否还有效。"
          ) : broken > 0 ? (
            <>
              这块 <span className="font-semibold">{total}</span> 条已保存的里，
              <span className="font-semibold">{broken}</span> 条在这份快照上失效
              {c.gone ? <span className="text-faint-foreground"> · 找不到 {c.gone}</span> : null}
              {c.mismatch ? <span className="text-faint-foreground"> · 指错 {c.mismatch}</span> : null}
              {c.ambiguous ? <span className="text-faint-foreground"> · 多个 {c.ambiguous}</span> : null}
            </>
          ) : undetermined > 0 ? (
            <>
              这块 <span className="font-semibold">{undetermined}</span> 条无法判断
              <span className="text-faint-foreground">
                （没有存指纹或读不到 DOM）· 不算"正常"，只是没检查到
              </span>
            </>
          ) : (
            <>
              这块 <span className="font-semibold">{okCount}</span> 条都还能对上
            </>
          )}
        </span>
        {onCheck && savedCount > 0 ? (
          <button
            type="button"
            data-tv-liveness-check="1"
            disabled={loading}
            onClick={onCheck}
            className="shrink-0 rounded px-1 text-[10px] leading-4 text-current opacity-70 hover:bg-accent hover:opacity-100 disabled:opacity-40"
            title={`在当前这份快照上重新检查这块 ${total || ""} 条已保存定位（不改任何数据）`}
          >
            {loading ? <Loader2 className="h-2.5 w-2.5 animate-spin" /> : "检查"}
          </button>
        ) : null}
      </div>

      {/* 这块的未保存行不参与检查 —— 不写出来，面板上的「定位 7」和检查结论会互相打脸 */}
      {draftCount > 0 ? (
        <div
          data-tv-liveness-drafts={draftCount}
          className="mt-0.5 pl-3.5 text-faint-foreground"
        >
          {savedCount === 0
            ? `列出的 ${draftCount} 条都还没保存`
            : `这块另有 ${draftCount} 条未保存的`}
          <span className="text-faint-foreground"> · 不在这次检查里</span>
        </div>
      ) : null}

      {/* 判不了的单独一行，且有补算入口 —— 否则这些历史数据永远停在"无法判断" */}
      {!loading && liveness && undetermined > 0 && onBackfill ? (
        <div className="mt-0.5 flex items-start gap-1 pl-3.5">
          <span className="min-w-0 flex-1 text-faint-foreground">
            这些是这一版之前存的标注，没有指纹就没法判断。
          </span>
          <button
            type="button"
            data-tv-liveness-backfill="1"
            onClick={onBackfill}
            className="shrink-0 rounded px-1 text-[10px] leading-4 text-primary hover:bg-accent"
            title="按当前快照给它们补算指纹（只补空的，已有指纹不动）"
          >
            补算指纹
          </button>
        </div>
      ) : null}
      {backfillNote ? (
        <div data-tv-backfill-note="1" className="mt-0.5 pl-3.5 text-faint-foreground">
          {backfillNote}
        </div>
      ) : null}
    </div>
  );
}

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
  staged,
  stagedActive,
  stagesaving,
  onSelect,
  onOpenDetail,
  onCollect,
  onSelectStaged,
  onDropStaged,
  onClose,
  revealDrafts = 0,
  outlineAll,
  onToggleOutlineAll,
  outlineNote,
  outlineNoteTone = "info",
  liveness,
  livenessLoading,
  onCheckLiveness,
  onBackfill,
  backfillNote,
  orphanCount = 0,
  orphanHint,
  verify,
  verifyLoading = false,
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
   * 采集出来、**还没落盘**的候选（只在内存里）。
   *
   * ★ 它们和 `locators` 走**同一个列表**、长得一样 —— 从"点采集"到"看见"
   *   不该隔着另一个界面：旧的草稿框把结果关进一个小盒子，人得先在小盒子里
   *   挨个起名，才看到列表长什么样。现在直接成行，点行进详情列，在详情列
   *   保存才写库。
   */
  staged?: StagedLocator[];
  /** 当前选中的未保存行（按 selector 指认，它还没有 id）。 */
  stagedActive?: string | null;
  /** 保存进行中（未保存行上的丢弃按钮要禁用）。 */
  stagesaving?: boolean;
  onSelect: (locator: PageElement) => void;
  /**
   * **双击**一行 → 打开详情。
   *
   * ★ 为什么与 `onSelect` 分开：单击是"我要看这个元素在哪"（描框），
   *   双击是"我要看这条的完整信息"（详情）。合成一个动作的话，
   *   每点一行都弹一次详情，翻列表就变成不停地关弹框。
   * ★ 不传 = 双击与单击等价（切块页那边详情是常驻列，不需要这个入口）。
   */
  onOpenDetail?: (locator: PageElement) => void;
  onCollect?: () => void;
  /** 选中一条未保存行 → 详情列编辑它。 */
  onSelectStaged?: (item: StagedLocator) => void;
  /** 丢弃这一条未保存行（不落盘）。 */
  onDropStaged?: (item: StagedLocator) => void;
  /** 关闭这个面板（由容器提供；不传就不显示 ×）。 */
  onClose?: () => void;
  /**
   * 「把第一条草稿滚进视野」的信号（nonce，值变化即触发）。
   *
   * ★ 为什么需要它：列表现在是**已保存在前、草稿在后**（用户第 1 点）。
   *   已保存定位多的时候（30 条以上），新采的草稿仍在下方看不见 ——
   *   那就把"采集完什么都看不见"这个已经修过的问题又放回来了。
   *   `handleCollect` 每次采集成功递增这个值，这里就滚一次。
   *
   * ★ 用 nonce 而不是布尔：连续采两次都要滚，布尔值第二次不会变化。
   */
  revealDrafts?: number;
  /** 是否给这块的**全部**定位描框；不传就不显示这个开关。 */
  outlineAll?: boolean;
  onToggleOutlineAll?: () => void;
  /**
   * 描框结果的一句话说明。**必须能说出"没标上几条"** ——
   * 只报"标了 N 条"会让用户以为全都标上了。
   */
  outlineNote?: string | null;
  /**
   * 回执的"语气"。`warn` 只给**真的有问题**的情况（找不到元素 / 命中多个）；
   * 正常结果用 `info` —— 把正常结果染成黄色会制造一个不存在的问题。
   */
  outlineNoteTone?: "warn" | "info";
  /**
   * 失效检测结论（这一页的已保存定位在**当前这份快照**上还指得准吗）。
   *
   * ★ 只传结论、不传"怎么算的"：面板不启动检测，只显示。
   *   检测要读一整份 DOM（实测 103 ms 建树 + 49 ms 检测 75 条），
   *   由调用方按需触发。
   */
  liveness?: PageLiveness | null;
  livenessLoading?: boolean;
  /** 触发一次检测（按钮）。不传就不显示检测入口。 */
  onCheckLiveness?: () => void;
  /** 给没有指纹的历史标注补算（按钮）。不传就不显示。 */
  onBackfill?: () => void;
  /** 补算结果的一句话说明。**必须能说出"还剩几条没有"**。 */
  backfillNote?: string | null;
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
  /**
   * **跨屏匹配结论**（对比视图专用）。key = 这一行的 `selector`。
   *
   * ★ 不传 `undefined` → 一条徽章都不渲染，切块页的 DOM 与现在**逐字节一致**。
   *   这是硬要求：这个面板是切块页的核心界面，任何为对比视图加的东西都不能
   *   让它多出一个节点。
   *
   * ★ 为什么用 `Record` 而不是数组：行是按 `selector` 认的（`PageElement.id`
   *   在采集来源里是合成的），用 selector 当键，调用方不必关心 id 从哪来。
   *
   * ★ 为什么与 `liveness` 分开渲染而不是合并成一个状态：两者回答的是**不同问题** ——
   *   `liveness` = "在**这一屏**上还指得准吗"，`verify` = "在**另一屏**上还能匹配吗"。
   *   合并会导致"左屏 ok、右屏 miss"这种真实情况无法表达。
   */
  verify?: Record<string, { state: VerifyState; count: number }>;
  /** 加载中（右屏 iframe 还没就绪）：显示占位而不是一排"求不了"。 */
  verifyLoading?: boolean;
}) {
  const refs = useRef<Map<string, HTMLButtonElement>>(new Map());

  /** 未保存行：和已保存行并排显示，但排在前面（它们是刚采集、正要处理的）。 */
  const drafts = staged ?? [];
  const stagedOn = stagedActive ?? null;

  /**
   * 按 id 索引检测结论，行上直接查。
   *
   * ★ `unsupported` 也要放进索引（而不是只在汇总条里数一句）：一条一条
   *   看的时候，人需要知道"这条我到底检查过没有"，而不是只有全局一个数。
   */
  const liveById = new Map<string, PageLiveness["ok"][number]>();
  if (liveness) {
    for (const row of [...liveness.ok, ...liveness.broken, ...liveness.undetermined]) {
      if (row.id) liveById.set(row.id, row);
    }
  }

  useEffect(() => {
    if (!activeId) return;
    refs.current.get(activeId)?.scrollIntoView({ block: "nearest" });
  }, [activeId]);

  /**
   * 采集成功后把**第一条草稿**滚进视野。
   *
   * ★ 只在 `revealDrafts` 真的变化时滚（0 是初始值，进面板不滚 ——
   *   那时候没有草稿，滚一下只会让列表莫名跳一下）。
   * ★ `block: "nearest"`：已经在视野里就不动，避免"点一次采集画面跳一下"。
   */
  const firstDraftRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!revealDrafts) return;
    firstDraftRef.current?.scrollIntoView({ block: "nearest" });
  }, [revealDrafts]);

  return (
    <PanelShell
      title={title}
      /*
        ★ 计数必须**含未保存行**。

          上一版是 `count={locators.length}`，只数已保存的。实测后果：
          在一个没有已保存定位的块上点「采集」，标题显示「定位 0」，
          而下面明明列着 7 条「新」行 —— 那个 0 是**看得见的谎**，
          用户的第一反应是"采集坏了 / 是不是有一批异常数据"。

          列表里显示什么，标题就该数什么。未保存行也是这一列的行。
      */
      count={locators.length + (staged?.length ?? 0)}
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
          {/*
            ★ 这里**没有**「保存 N」按钮。保存只在详情列做 —— 一条定位的
              名字/描述/备注是在详情列里写的，把保存放在列表标题栏会出现
              "两个保存入口、两种语义"（一个保存整批草稿，一个保存当前这条）。
          */}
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
      {/*
        描框结果：标了几条 / 几条没标上。

        ★ 配色必须跟着**内容**走，不能一律用 warning 黄色。

          实测踩到的情形：在一个还没有任何已保存定位的块上点开「描框」，
          回执是「已描框 0 条」—— 一条黄色警告条挂在面板顶上，看起来像
          "出问题了 / 有一批异常数据"。而实际是**正常结果**：这块确实一条
          已保存定位都没有（还没采集过），0 就是正确答案。

          分组口径：
          · `hasProblem`（有找不到 / 命中多个的）→ warning 黄 + 三角图标，
            这是真的需要人处理的事；
          · `marked === 0` 且没有 missing → 中性灰 + 信息图标，
            只是"没有什么可描"，不是错；
          · 其他 → 中性灰 + 信息图标，一条正常回执。
      */}
      {outlineNote ? (
        <div
          data-tv-outline-note="1"
          data-tv-outline-note-tone={outlineNoteTone}
          className={
            "flex items-start gap-1 border-b px-2 py-1 text-[10px] leading-snug " +
            (outlineNoteTone === "warn"
              ? "border-warning/30 bg-warning/10 text-warning"
              : "border-border bg-accent/40 text-muted-foreground")
          }
        >
          {outlineNoteTone === "warn" ? (
            <AlertTriangle className="mt-px h-2.5 w-2.5 shrink-0" />
          ) : (
            <SquareDashed className="mt-px h-2.5 w-2.5 shrink-0" />
          )}
          <span className="min-w-0 flex-1">{outlineNote}</span>
        </div>
      ) : null}
      {/* 失效检测：结果必须**当面说出来**，不能只在工具里能查到 */}
      {liveness || onCheckLiveness || onBackfill ? (
        <LivenessBar
          liveness={liveness ?? null}
          loading={livenessLoading}
          onCheck={onCheckLiveness}
          onBackfill={onBackfill}
          backfillNote={backfillNote}
          draftCount={staged?.length ?? 0}
          savedCount={locators.length}
        />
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
            <span className="text-faint-foreground"> · 不参与这块的检查</span>
            {orphanHint ? <span className="text-faint-foreground"> · {orphanHint}</span> : null}
          </span>
        </div>
      ) : null}
      <div className="p-1">
        {/*
          ★★ 顺序：**已保存 → 未保存**（用户第 1 点）。

            原来 `drafts` 在前、`locators` 在后。只有 1 条已保存定位的块上
            点一次「采集」，46 条草稿全部插到它前面 —— 人写的那条被挤到第
            47 位，而面板只有 300px 高，直接看不见。用户的原话是
            「采集将我编写的定位置于最下方了」。

            ★ 「已保存是人的判断，草稿是系统的提议」：判断先于提议。
              草稿再多也不该把已有资产顶出视野。
            ★ 画布徽章的编号与这个顺序**无关**（`LocatorOutline` 里已保存
              1..N、草稿 S1..Sn 各算一套），换序不会造成「框上的号 ≠ 列表的号」。
            ★ 草稿仍然看得见：`revealDrafts` 变化时把它滚进视野，
              不必再靠「排在最前面」来保证可见性。
        */}
        {loading ? (
          <div className="flex items-center justify-center py-6">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-faint-foreground" />
          </div>
        ) : locators.length === 0 && drafts.length === 0 ? (
          <p className="px-2 py-3 text-2xs leading-relaxed text-faint-foreground">{emptyHint}</p>
        ) : (
          <>
            {locators.map((loc, i) => {
              const active = loc.id === activeId;
              const live = liveById.get(loc.id);
              const view = live ? LIVENESS_VIEW[live.status] : null;
              return (
              <button
                key={loc.id}
                ref={(el) => {
                  if (el) refs.current.set(loc.id, el);
                  else refs.current.delete(loc.id);
                }}
                type="button"
                data-tvr-locator={loc.id}
                /*
                  ★ 检测结论必须挂在**行**上（有了才挂），不能只挂汇总条：
                    人扫列表时是逐条看的，"第 37 条指错了"要能在第 37 行看到，
                    否则得先去汇总条知道有 3 条坏了、再自己找是哪 3 条。
                  ★ 属性名带 `data-tvr-` 前缀（我们自己的），不叫 `data-tv-liveness`
                    —— 后者属于汇总条那个容器，两者别混。
                */
                data-tvr-liveness={live?.status}
                /* 模板标记：它代表一族元素，不是 liveness 结论，单独一个属性 */
                data-tvr-template={loc.template ? "1" : "0"}
                onClick={() => onSelect(loc)}
                onDoubleClick={() => onOpenDetail?.(loc)}
                title={
                  live
                    ? `${loc.selector}\n${view?.label}：${live.why}`
                    : loc.selector
                }
                className={
                  panelRowClass(
                    active,
                    "mb-0.5 items-start border border-dashed border-primary/50 [background-clip:padding-box]",
                  ) + (loc.enabled ? "" : " opacity-50")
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
                    "mono mt-0.5 flex h-4 w-6 shrink-0 items-center justify-center " +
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
                    {/*
                      状态徽章：只给"不是正常"的状态。
                      ★ `ok` 不画徽章 —— 全绿的列表里每行挂个「正常」，
                        等于把"没问题"变成噪音，真正坏的那几条反而不显眼。
                    */}
                    {view && live && live.status !== "ok" ? (
                      <span
                        data-tvr-liveness-badge={live.status}
                        className={
                          "shrink-0 rounded px-1 text-[9px] font-semibold leading-4 " + view.badge
                        }
                        title={live.why}
                      >
                        {view.short}
                      </span>
                    ) : null}
                    {/*
                      「模板」徽章：**紫色、不带 liveness 语义**。
                      ★ 绝不用 `view.badge` 那套绿/黄/红：模板既不是"检查通过"
                        也不是"坏了"，它只是说"这一条代表一族"。混用配色会
                        让人把模板误读成一次检测结论。
                    */}
                    {loc.template ? (
                      <span
                        data-tvr-template-badge="1"
                        className="shrink-0 rounded bg-primary/15 px-1 text-[9px] font-semibold leading-4 text-primary"
                        title="这条是一个变量模板，代表一组同模板元素；变量取值请在详情列现验"
                      >
                        模板
                      </span>
                    ) : null}
                    {/*
                      跨屏匹配徽章（对比视图专用）。
                      ★ 只在调用方传了 `verify` 时渲染 —— 切块页不传，
                        这一整块不出现，DOM 与改动前一致。
                      ★ 加载中显示 `…` 而不是「求不了」：右屏 iframe 还没
                        load 完就报 invalid，会让人以为定位全坏了，
                        那是我们自己造成的假问题。
                    */}
                    {verify ? (
                      verifyLoading ? (
                        <span
                          data-tvr-verify-pending="1"
                          className="shrink-0 rounded bg-accent px-1 text-[9px] font-semibold leading-4 text-faint-foreground"
                          title="正在右侧页面里验证"
                        >
                          …
                        </span>
                      ) : verify[loc.selector] ? (
                        <span
                          data-tvr-verify={verify[loc.selector]!.state}
                          data-tvr-verify-count={verify[loc.selector]!.count}
                          className={
                            "shrink-0 rounded px-1 text-[9px] font-semibold leading-4 " +
                            VERIFY_VIEW[verify[loc.selector]!.state].cls
                          }
                          title={
                            verify[loc.selector]!.state === "multi"
                              ? `在右侧页面上命中 ${verify[loc.selector]!.count} 个元素，指不准是哪一个`
                              : verify[loc.selector]!.state === "miss"
                                ? "在右侧页面上找不到这个元素"
                                : verify[loc.selector]!.state === "invalid"
                                  ? "这条定位在浏览器侧求不了值"
                                  : "在右侧页面上唯一命中"
                          }
                        >
                          {VERIFY_VIEW[verify[loc.selector]!.state].glyph}
                          {verify[loc.selector]!.state === "multi"
                            ? `×${verify[loc.selector]!.count}`
                            : ""}
                        </span>
                      ) : null
                    ) : null}
                  </span>
                  <span className="mono block truncate text-[10px] leading-4 text-faint-foreground">
                    {loc.selector}
                  </span>
                </span>
              </button>
            );
          })}

        {/*
          ★ 未保存行（`staged`）和已保存行**走同一个列表**，不另起一个盒子。

            旧版把采集结果关进一个虚线小框，人得先在小框里挨个起名、再点
            那个「保存 N」才看到它们变成正常的行 —— 从"点采集"到"看见"中间
            隔了一层界面。现在采集结果直接成行（带「未保存」标记），点行进
            详情列填名字，在详情列点保存才写库。

          ★ 仍然**不自动落盘**：`staged` 只是内存里的候选。这条没有变，变的
            只是它长在哪儿 —— 没名字的条目等于"我点过一次采集按钮"，
            真实数据里 75 条 name 全空的标注就是这么来的。

          ★ 也不再有"填了名字才显示保存"：现在保存是**一条一条**的，
            在详情列里，和编辑已有定位是同一套动作。
        */}
        {drafts.map((item, di) => {
          const on = item.selector === stagedOn;
          return (
            /*
              ★ 外壳是 div、里面两个平级 button：行主体（选中）+ 丢弃。
                嵌成 button 套 button 语义上就错了（读屏/Tab 当成一件事），
                且丢弃会冒泡触发一次"选中"。
            */
            <div
              key={`staged:${item.selector}`}
              data-tv-staged={item.selector}
              data-tv-staged-active={on ? "1" : "0"}
              ref={di === 0 ? firstDraftRef : undefined}
              className={
                panelRowClass(
                on,
                "mb-0.5 items-start border border-dashed border-primary/50 [background-clip:padding-box]",
              )
              }
            >
              <button
                type="button"
                onClick={() => onSelectStaged?.(item)}
                title={`还没保存 · 点它填名字并在详情列保存 · ${item.selector}`}
                className="flex min-w-0 flex-1 items-start gap-1.5 text-left"
              >
                {/*
                  序号位放 **`S` 编号**（`S1`/`S2`…），**和画布上描框的徽章是同一个值**
                  （`LocatorOutline` 里 `draftNum` 也按完整草稿列表算 `-(i+1)`）。

                  ★ 这里曾经留空过（为了和已保存行长得一模一样）：结果采集完
                    29 条草稿，列表里一行编号都没有，用户只能说"没有 id 显示"。
                    形状统一 ≠ 信息缺失 —— 槽位、字号、底色和已保存行完全一致，
                    只有前缀字母不同，既保住了统一，也保住了"框上的号 = 列表的号"。
                  ★ 不加「新」徽章：那是另一种长相；`S` 前缀已经把"还没入库"说清了。
                */}
                <span
                  data-tv-staged-num={di + 1}
                  className={
                    "mono mt-0.5 flex h-4 w-6 shrink-0 items-center justify-center " +
                    "rounded-sm text-[10px] font-semibold tabular-nums " +
                    (on ? "bg-primary text-primary-foreground" : "bg-accent text-muted-foreground")
                  }
                >
                  S{di + 1}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-baseline gap-1">
                    <span className="mono shrink-0 rounded bg-accent px-1 text-[10px] leading-4 text-muted-foreground">
                      {item.tag || "?"}
                    </span>
                    <span
                      className={
                        "min-w-0 flex-1 truncate leading-4 " +
                        (item.name ? "text-foreground" : "italic text-faint-foreground")
                      }
                    >
                      {item.name || item.text || "未命名"}
                    </span>
                  </span>
                  <span className="mono block truncate text-[10px] leading-4 text-faint-foreground">
                    {item.selector}
                  </span>
                </span>
              </button>
              {/* 丢弃：未保存的东西删掉就是删掉，没有确认、也不落盘 */}
              {onDropStaged ? (
                <button
                  type="button"
                  data-tv-staged-drop={item.selector}
                  disabled={stagesaving}
                  onClick={() => onDropStaged(item)}
                  className="mt-0.5 shrink-0 rounded px-1 text-[10px] leading-4 text-faint-foreground hover:bg-accent hover:text-danger disabled:opacity-40"
                  title="丢弃这一条（它还没写进 locators.json）"
                >
                  ×
                </button>
              ) : null}
            </div>
          );
        })}
          </>
        )}
      </div>
    </PanelShell>
  );
}
