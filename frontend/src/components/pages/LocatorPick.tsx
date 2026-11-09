import { useEffect, useRef } from "react";

import { injectPick, type PickMessage } from "@/lib/regions/pick-inject";

/**
 * 切块展示态：把"点到了哪个元素"报告给调用方。
 *
 * ★ 用**注入 iframe 监听**，不盖遮挡层。上一版盖了一层 `absolute inset-0`
 *   的 div，和标注态一模一样的毛病：iframe 的鼠标事件全被吃掉，页面内部
 *   滚动、悬停、滚动条拖动全部失效。用户两次报的都是同一件事。
 *
 * ★ 仍然要 `takeOverClicks = false`：展示态不是"框选"，页面自己的交互
 *   （展开菜单、切页签）应当照常工作。只报告点击位置，不拦任何默认行为。
 *
 * 组件返回 `null` —— 纯副作用。
 */
export function LocatorPick({
  iframe,
  onPick,
}: {
  iframe: React.RefObject<HTMLIFrameElement | null>;
  /** 在 iframe 页面坐标系里点中的元素。点在空白处时给 null。 */
  onPick: (el: Element | null) => void;
}) {
  const cbRef = useRef(onPick);
  cbRef.current = onPick;

  useEffect(() => {
    const frame = iframe.current;
    if (!frame) return;

    let cleanup: (() => void) | null = null;

    const attach = () => {
      cleanup?.();
      cleanup = null;
      let doc: Document | null = null;
      try {
        doc = frame.contentDocument;
      } catch {
        doc = null; // 跨源：注入不了
      }
      if (!doc) return;

      cleanup = injectPick(
        doc,
        (m: PickMessage) => {
          // 只关心"点击"：hover/move/down 在展示态没有意义。
          // 用 up 而不是 click 上报，因为页面自己可能吃掉 click。
          if (m.kind !== "up") return;
          const owner = m.framePath.length ? null : doc;
          if (!owner) {
            // 嵌套帧的坐标换算交给调用方（它有 manifest 的 viewport 信息）
            cbRef.current(null);
            return;
          }
          const el = owner.elementFromPoint(m.x, m.y);
          const body = owner.body;
          const root = owner.documentElement;
          cbRef.current(el && el !== body && el !== root ? el : null);
        },
        [],
        { v: 0 },
        false, // ★ 不接管点击：展示态要让页面自己的交互正常
      );
    };

    attach();
    frame.addEventListener("load", attach);
    return () => {
      frame.removeEventListener("load", attach);
      cleanup?.();
    };
  }, [iframe]);

  return null;
}
