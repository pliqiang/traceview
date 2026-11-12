import { useEffect, useRef } from "react";

import type { PageElement } from "@/lib/api/types";
import {
  clearLocatorMarks,
  iframeDocument,
  markLocators,
  markProbes,
  markTemplateSet,
  probeCandidates,
  type LocatorMarkResult,
  type ProbeResult,
} from "@/lib/preview/target-outline";

/**
 * 把定位列表里的元素**在归档页上描框**。
 *
 * 组件本身返回 `null` —— 它是个纯副作用：所有框都画在 iframe 文档里
 * （`outline`），不是父窗口的 div。为什么不画父窗口见
 * `lib/preview/target-outline.ts` 的 `markLocators` 注释。
 *
 * ★ 挂载位置在一道门禁之外：`Pages.tsx` 里标注叠加层是 `focused ? null`，
 *   而定位面板恰好只在 `focused` 时存在。把它塞进那个分支会**整层不渲染、
 *   且不报任何错**（代码都在、界面什么都没有）。
 *
 * ★ 时机只挂三处，**不挂 scroll/resize、不做补测**：
 *   归档是静态只读 HTML，元素不会动。V2 那套监听 + 120ms 补测是对抗
 *   "量完又动了"，这里结构上不需要 —— 这是**简化**，不是"更快"，没有基线。
 */
export function LocatorOutline({
  iframe,
  locators,
  activeId,
  showAll,
  staged,
  stagedActive,
  probe,
  templateSet,
  templateSets,
  onProbe,
  onResult,
}: {
  iframe: React.RefObject<HTMLIFrameElement | null>;
  /** 当前这块区域的全部**已保存**定位（含已停用的）。 */
  locators: PageElement[];
  activeId?: string | null;
  /** 是否给全部定位描框；关着时只描选中那一条。 */
  showAll: boolean;
  /**
   * 采集出来、**还没保存**的定位。
   *
   * ★ 它们也要描框：采集的意义就是"看看这个元素在哪"，
   *   不给它们描框等于采集完什么也看不见（实测把自己这个能力弄丢过 ——
   *   采集落盘那一版它们天然在 `locators` 里，改成草稿后就不在了）。
   * ★ 编号用 `S1`/`S2` 而不是数字：它们不在已保存列表里，
   *   给数字会和列表里的编号撞车，人分不清"框 3"指哪条。
   */
  staged?: { selector: string; local_box: { x: number; y: number; w: number; h: number } }[];
  /** 当前选中的未保存行（按 selector 指认，它还没有 id）。 */
  stagedActive?: string | null;
  /**
   * 要在画布上**验一遍**的那批候选定位。
   *
   * ★ 和 `staged` 是两件事：`staged` 决定"画哪些框"（身份 selector，用来对上
   *   列表行），这里决定"这几条候选到底指着谁"（标准 CSS，人点的那一条）。
   *   两者用不同的选择器求值，是刻意的 —— 身份 selector 在这一屏量出来，
   *   所以能可靠地定位；候选要能拿去别处用，所以必须是标准 CSS。
   */
  probe?: {
    identity: string;
    candidates: string[];
    /**
     * 重验计数器。递增 = "再验一次"。
     *
     * ★ 必须有它：页面 DOM 自己变了（归档页允许脚本运行）时，
     *   `identity`/`candidates` 都不会变，没有这个值就永远不会重验，
     *   界面会一直挂着上一次的结论 —— 实测踩到过，那是个会说谎的指标。
     */
    nonce?: number;
  } | null;
  /**
   * 当前详情列的**模板集合探针**结果（要画家族框的元素）。
   *
   * ★ 与 `probe` 是两件事：`probe` 验「候选指得对不对」（一条结论），
   *   `templateSet` 画「这一族同模板元素都在哪儿」（N 个框）。混成一套会
   *   让 N>1 被现有探针逻辑报成 ambiguous —— 而那是模板的预期成功。
   * ★ `sig` 里带 `key`，换选中项/换模板时旧家族框必须消失。
   */
  templateSet?: {
    key: string;
    elements: Element[];
    total: number;
    capped: boolean;
  } | null;
  /**
   * 「描框」打开时，这一块里**其余**模板定位各自的整族。
   *
   * ★ 为什么需要它（用户报的问题）：「切换到其他元素点击后，这个多命中元素
   *   在描框状态下只有一个框显示」。
   *
   *   根因：整族数据只跟着**当前选中项**走（`templateSet` 来自详情列的探针）。
   *   一旦选中的是别的元素，那条模板定位就只剩 `markLocators` 给它的
   *   一个身份框 —— 10 个成员看起来像 1 个元素。
   *
   *   「描框」的语义是「把这块的全部定位都圈出来」。一条覆盖整族的定位
   *   若只画 1 个框，它表达的就不是它自己。所以开关打开时，每条模板定位
   *   都要画成**整族**。
   *
   * ★ 与 `templateSet` 互斥：当前选中那一条已经由探针精确算出（含正则过滤），
   *   这里**不再重复画** —— 重复画会给同一族挂两个 `×N` 徽章。
   * ★ 计数口径与探针一致（都用 `probeTemplate`）：否则同一族在"选中时"
   *   和"描框时"会显示两个不同的 N，那正是「会说谎的指标」。
   */
  templateSets?: {
    key: string;
    elements: Element[];
    total: number;
    capped: boolean;
  }[];
  /** 探针结果回执。`identity` 一起带回来，父窗口据此丢掉过期结果。 */
  onProbe?: (r: { identity: string; results: ProbeResult[] }) => void;
  onResult?: (r: LocatorMarkResult) => void;
}) {
  /** 回调放进 ref：`onResult` 每次渲染都是新函数，直接进依赖会无限重跑。 */
  const cbRef = useRef(onResult);
  cbRef.current = onResult;
  /** 探针回调同上 —— 理由一模一样，写两遍会有一处漏。 */
  const probeCbRef = useRef(onProbe);
  probeCbRef.current = onProbe;

  const drafts = staged ?? [];

  // 要描哪些：关着时只有选中项，开着时全部（停用的带上 disabled 让框弱化）
  const savedWanted = showAll
    ? locators
    : locators.filter((l) => l.id === activeId);
  /**
   * 未保存行：**和已保存行受同一个开关管**，关着时只描选中的那一条。
   *
   * ★ 上一版这里是"始终全描"，理由是"采集完看不见它们在哪"。实测代价：
   *   开关关着（默认）点过一次采集之后，画布上从 S1 一直排到 S7，而面板上
   *   「描框」明明是灰的 —— 报的就是这个"没选描框却自动描了框"。一处开关，
   *   两种行为，用户只能得出结论"开关坏了"。
   *
   * ★ 所以开关是**唯一权威**：关着 = 只有选中的那条有框（已保存/未保存
   *   一视同仁），开着 = 这块全部。
   *
   * ★ 而"采集完看不见"这个诉求由**采集动作本身**解决：`Pages.handleCollect`
   *   成功后会把开关打开（见那里的注释）。人点了采集就是想看结果，
   *   这是把他已经表达过的意图落实，不是替他做主。
   */
  const stagedWanted = showAll
    ? drafts.filter((s) => s && s.selector)
    : drafts.filter((s) => s && s.selector && s.selector === stagedActive);

  /**
   * 编号 = 这一条在**完整列表**里的位置（1 起）。
   *
   * ★ 必须按 `locators`（全部）编号，不能按 `wanted`（当前要描的这一批）：
   *   只描一条时 `wanted` 只有一个元素，按它编号会永远是 1，和右侧列表对不上。
   *   编号的意义正是"框上的 7 = 列表里的第 7 行"。
   */
  const numOf = new Map(locators.map((l, i) => [l.id, i + 1]));
  /**
   * 未保存行的编号（负数，徽章上渲染成 S1/S2）也必须按**完整草稿列表**算。
   *
   * ★ 只按 `stagedWanted` 算的话，开关关着时那一批只有 1 个元素，它的徽章
   *   永远是 `S1` —— 而列表里它是第 4 行。框上的号对不上行号，这层对照就废了。
   */
  const draftNum = new Map(drafts.map((s, i) => [s.selector, -(i + 1)]));

  // 依赖用字符串签名而不是数组本身：`locators`/`wanted` 每次渲染都是新数组，
  // 直接进依赖会每帧重标（几百个属性写），那是白白烧 CPU。
  const sig =
    savedWanted.map((l) => `${l.id}|${l.selector}|${!l.enabled}`).join(";") +
    `#${activeId ?? ""}` +
    `|S:` +
    stagedWanted.map((s) => s.selector).join(";") +
    `#${stagedActive ?? ""}` +
    // 探针也要进签名：换了候选、或点了同一候选要求重验，都得重新求值一次，
    // 否则框会停在上一条的结论上（`nonce` 就是"重验一次"的信号）
    `|P:` +
    (probe
      ? `${probe.identity}<${probe.candidates.join("<")}@${probe.nonce ?? 0}`
      : "") +
    // 家族框也进签名：换了模板 / 重新验一遍都要重画；不带的话框会留在
    // 上一个模板的元素上，而列表已经指向新的一条 —— 一个会说谎的框。
    `|F:` +
    (templateSet ? `${templateSet.key}#${templateSet.elements.length}` : "") +
    /*
      ★ 「描框」下的其余模板族也要进签名：否则开关打开/关闭、或某条模板的
        整族变了，这些框不会重画 —— 表现为"开了描框，多命中的那几条还是一个框"。
    */
    `|FS:` +
    (templateSets ?? []).map((s) => `${s.key}#${s.elements.length}`).join(";");

  /**
   * 擦掉 iframe 里的描框 —— 只在**这个组件真的被卸载**时做。
   *
   * ★ 为什么不放在下面那个 `[iframe, sig]` 的 effect 清理里：
   *   `sig` 一变（换选中项、开关描框）也会走清理，紧接着下一轮 effect 立刻
   *   重新描框。两次之间如果顺便回报一个 `{marked: 0}`，就会和"新一轮已经
   *   标好了"抢着写结果 —— 面板上的"已描框 N 条"会闪一下变成 0。
   *   这个 effect 依赖数组是 `[]`，只有真卸载才跑，语义正好。
   *
   * ★ 描框是写进 iframe 文档的属性和节点，不是 React 渲染的 DOM：组件从树上
   *   摘掉只是"没人再管它们了"，`data-tv-loc` 和编号徽章会一直留在页面里。
   *   实测：从切块视图点「整页」回去，定位框和编号仍盖在页面上，和区域外框
   *   叠成一片，看起来像"区域框坏了"。
   */
  useEffect(() => {
    const frame = iframe.current;
    return () => {
      clearLocatorMarks(frame ? iframeDocument(frame) : null);
      // 父窗口要知道"已经没框了"，否则面板上还挂着上一轮的回执
      cbRef.current?.({ marked: 0, missing: [] });
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const frame = iframe.current;
    if (!frame) return;

    const apply = () => {
      const doc = iframeDocument(frame);
      if (!doc) return;
      /*
        ★ 已保存行 + 未保存行**一起**交给 markLocators，一次画完。

          分两次调用会让 `clearMarks` 把上一批擦掉（它内部先清再画），
          结果是"后画的赢"，两批永远只剩一批。

        ★ 未保存行的 selector 用 `mark.selector` 同一条路径 —— 它们
          也是 nth 身份选择器（和已保存的同一套算法），所以描框的
          "框 ↔ 列表行"对照规则完全一致，不需要第二套逻辑。

        ★ 编号用负数区分：已保存 1..N，未保存 -1..-M，在徽章上渲染成
          `S1`/`S2`。不这么区分的话，采一批新元素后画面上会出现两个「3」。
      */
      const marks = [
        ...savedWanted.map((l) => ({
          id: l.id,
          selector: l.selector,
          disabled: !l.enabled,
          num: numOf.get(l.id),
        })),
        ...stagedWanted.map((s) => ({
          id: `staged:${s.selector}`,
          selector: s.selector,
          disabled: false,
          num: draftNum.get(s.selector),
          // 草稿标记：让描框层打 `data-tv-loc-draft`，样式上（虚线青色）
          // 和测试上（只数已保存框）都能把它和已保存的区分开
          draft: true,
        })),
      ];
      const result = markLocators(
        doc,
        marks,
        activeId ?? (stagedActive ? `staged:${stagedActive}` : null),
      );
      cbRef.current?.(result);

      /*
        ★ 探针必须在 `markLocators` **之后**画。

          `markLocators` 内部第一步就是 `clearMarks`（把上一轮的框和徽章全清掉）。
          先画探针、后调 `markLocators`，等于刚画完就被擦 —— 表现为"点了候选
          什么也没出现"，而且不报错。

        ★ 探针只在有候选时跑，且一次只验**当前这一条**的候选集：
          列表里 75 条全验是 9.8ms（实测），但那个结论没人看 ——
          人一次只点一条。按需验，界面才有"这里到底对不对"的答案。
      */
      if (probe && probe.candidates.length > 0) {
        const probeResults = probeCandidates(doc, probe.identity, probe.candidates);
        markProbes(doc, probe.identity, probeResults);
        probeCbRef.current?.({ identity: probe.identity, results: probeResults });
      } else {
        probeCbRef.current?.({ identity: probe?.identity ?? "", results: [] });
      }

      /*
        ★ 家族框必须在最后画：markLocators 开头会 clearMarks，
          markProbes 也在同一批里。谁先画谁被擦 —— 这条顺序已踩过两次。
      */
      if (templateSet && templateSet.elements.length > 0) {
        markTemplateSet(doc, templateSet.elements, {
          total: templateSet.total,
          capped: templateSet.capped,
        });
      }
      /*
        ★ 「描框」打开时，**其余**模板定位也各画整族（用户报的问题）。

          与上面那段是互补的，不重复：上面画的是"当前选中那一条"（探针精确算出、
          含正则过滤），这里画的是"其余几条"。同一条模板不会两处都画 ——
          否则同一族会挂两个 `×N` 徽章，看起来像两族。
      */
      for (const ts of templateSets ?? []) {
        if (!ts.elements.length) continue;
        markTemplateSet(doc, ts.elements, { total: ts.total, capped: ts.capped });
      }
    };

    apply();
    // 归档页加载完成后元素才存在；只用 load 事件，不做定时补测
    frame.addEventListener("load", apply);
    return () => frame.removeEventListener("load", apply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [iframe, sig]);

  return null;
}
