import { useEffect, useRef } from "react";

import type { PageElement } from "@/lib/api/types";
import {
  clearLocatorMarks,
  iframeDocument,
  markLocators,
  type LocatorMarkResult,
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
  onResult?: (r: LocatorMarkResult) => void;
}) {
  /** 回调放进 ref：`onResult` 每次渲染都是新函数，直接进依赖会无限重跑。 */
  const cbRef = useRef(onResult);
  cbRef.current = onResult;

  const drafts = staged ?? [];

  // 要描哪些：关着时只有选中项，开着时全部（停用的带上 disabled 让框弱化）
  const savedWanted = showAll
    ? locators
    : locators.filter((l) => l.id === activeId);
  /**
   * 未保存行：**始终全描**（它们数量少，且刚采出来正是要看的时候）。
   * 不做"只描选中的" —— 那会出现"采了 20 个只看见 1 个框"，
   * 而人正需要一眼看出这批都圈了哪些。
   */
  const stagedWanted = drafts.filter((s) => s && s.selector);

  /**
   * 编号 = 这一条在**完整列表**里的位置（1 起）。
   *
   * ★ 必须按 `locators`（全部）编号，不能按 `wanted`（当前要描的这一批）：
   *   只描一条时 `wanted` 只有一个元素，按它编号会永远是 1，和右侧列表对不上。
   *   编号的意义正是"框上的 7 = 列表里的第 7 行"。
   */
  const numOf = new Map(locators.map((l, i) => [l.id, i + 1]));

  // 依赖用字符串签名而不是数组本身：`locators`/`wanted` 每次渲染都是新数组，
  // 直接进依赖会每帧重标（几百个属性写），那是白白烧 CPU。
  const sig =
    savedWanted.map((l) => `${l.id}|${l.selector}|${!l.enabled}`).join(";") +
    `#${activeId ?? ""}` +
    `|S:` +
    stagedWanted.map((s) => s.selector).join(";") +
    `#${stagedActive ?? ""}`;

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
        ...stagedWanted.map((s, i) => ({
          id: `staged:${s.selector}`,
          selector: s.selector,
          disabled: false,
          num: -(i + 1),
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
    };

    apply();
    // 归档页加载完成后元素才存在；只用 load 事件，不做定时补测
    frame.addEventListener("load", apply);
    return () => frame.removeEventListener("load", apply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [iframe, sig]);

  return null;
}
