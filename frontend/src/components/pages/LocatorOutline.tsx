import { useEffect, useRef } from "react";

import type { ArchiveLocator } from "@/lib/api/types";
import {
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
  onResult,
}: {
  iframe: React.RefObject<HTMLIFrameElement | null>;
  /** 当前这块区域的全部定位（含已停用的）。 */
  locators: ArchiveLocator[];
  activeId?: string | null;
  /** 是否给全部定位描框；关着时只描选中那一条。 */
  showAll: boolean;
  onResult?: (r: LocatorMarkResult) => void;
}) {
  /** 回调放进 ref：`onResult` 每次渲染都是新函数，直接进依赖会无限重跑。 */
  const cbRef = useRef(onResult);
  cbRef.current = onResult;

  // 要描哪些：关着时只有选中项，开着时全部（停用的带上 disabled 让框弱化）
  const wanted = showAll
    ? locators
    : locators.filter((l) => l.id === activeId);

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
    wanted.map((l) => `${l.id}|${l.selector}|${!l.enabled}`).join(";") +
    `#${activeId ?? ""}`;

  useEffect(() => {
    const frame = iframe.current;
    if (!frame) return;

    const apply = () => {
      const doc = iframeDocument(frame);
      if (!doc) return;
      const result = markLocators(
        doc,
        wanted.map((l) => ({
          id: l.id,
          selector: l.selector,
          disabled: !l.enabled,
          num: numOf.get(l.id),
        })),
        activeId ?? null,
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
