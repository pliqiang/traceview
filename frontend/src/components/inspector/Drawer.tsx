import { useEffect } from "react";
import { ExternalLink, X } from "lucide-react";

import type { Element, View } from "@/lib/api/types";
import { num } from "@/lib/format";

/**
 * 右侧抽屉：元素树 / AI JSON。
 *
 * 迁移决策（按你的要求「放进右侧抽屉，不占主视图」）：
 * 主视图永远留给真实页面预览，这两个是"需要时才拉出来看"的旁证。
 *
 * 为什么还留着它们：旧版只有页面预览，所以无法回答
 *   - 这步操作的目标元素在元素列表里是哪个（target 高亮）
 *   - AI 实际收到的 payload 长什么样（调 prompt 的唯一依据）
 */
export function Drawer({
  open,
  onClose,
  tab,
  onTab,
  view,
  json,
}: {
  open: boolean;
  onClose: () => void;
  tab: "elements" | "json";
  onTab: (t: "elements" | "json") => void;
  view: View | null;
  json: unknown;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    if (open) window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="flex w-[420px] shrink-0 flex-col border-l border-border bg-panel">
      <div className="flex h-8 shrink-0 items-center gap-1 border-b border-border px-2">
        <button
          type="button"
          onClick={() => onTab("elements")}
          className={
            "rounded px-1.5 py-0.5 text-2xs transition-colors " +
            (tab === "elements" ? "bg-raised text-foreground" : "text-muted-foreground hover:text-foreground")
          }
        >
          元素
        </button>
        <button
          type="button"
          onClick={() => onTab("json")}
          className={
            "rounded px-1.5 py-0.5 text-2xs transition-colors " +
            (tab === "json" ? "bg-raised text-foreground" : "text-muted-foreground hover:text-foreground")
          }
        >
          AI 输入 JSON
        </button>
        <span className="flex-1" />
        <button
          type="button"
          onClick={onClose}
          className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
          title="关闭（Esc）"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      {tab === "elements" ? (
        <ElementList view={view} />
      ) : (
        <JsonView value={json} />
      )}
    </div>
  );
}

function ElementList({ view }: { view: View | null }) {
  if (!view) {
    return <p className="p-3 text-xs text-faint-foreground">该相位没有快照</p>;
  }
  if (view.elements.length === 0) {
    return (
      <div className="p-3">
        <p className="text-xs text-muted-foreground">该快照投影后没有可交互元素</p>
        <p className="mt-1 text-2xs text-faint-foreground">
          实测 240 个快照里有 72 个是这样 —— 通常是应用还没渲染完。
        </p>
      </div>
    );
  }
  return (
    <div className="scroll min-h-0 flex-1 overflow-auto">
      <div className="flex items-center gap-2 border-b hairline px-2 py-1 text-2xs text-faint-foreground">
        <span className="mono w-7">i</span>
        <span className="flex-1">selector</span>
        <span className="w-24">text</span>
      </div>
      {view.elements.map((e) => (
        <Row key={e.i} el={e} />
      ))}
    </div>
  );
}

function Row({ el }: { el: Element }) {
  const target = el.target === true;
  return (
    <div
      className={
        "flex items-start gap-2 border-b hairline px-2 py-1 text-2xs transition-colors " +
        (target ? "border-l-2 border-l-mark bg-mark/10" : "hover:bg-accent")
      }
    >
      <span className={"mono w-7 shrink-0 " + (target ? "text-mark" : "text-faint-foreground")}>
        {el.i}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1">
          <span className={"mono shrink-0 " + (target ? "text-mark" : "text-muted-foreground")}>
            {el.tag}
          </span>
          <span className={"mono truncate " + (target ? "text-foreground" : "text-primary/90")} title={el.sel}>
            {el.sel}
          </span>
        </div>
        {el.children?.length ? (
          <div className="mt-0.5 text-faint-foreground">
            <ExternalLink className="mr-0.5 inline h-2.5 w-2.5" />
            iframe · {el.children.length} elements
          </div>
        ) : null}
      </div>
      <span className="w-24 shrink-0 truncate text-faint-foreground" title={el.text}>
        {el.text}
      </span>
    </div>
  );
}

function JsonView({ value }: { value: unknown }) {
  const text = JSON.stringify(value, null, 2);
  const cjk = (text.match(/[\u4e00-\u9fff]/g) ?? []).length;
  const tokens = Math.round(cjk + (text.length - cjk) / 4);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b hairline px-2 py-1 text-2xs text-faint-foreground">
        <span className="mono">{num(text.length)} chars</span>
        <span>≈{num(tokens)} tokens</span>
        <span className="flex-1" />
        <button
          type="button"
          onClick={() => void navigator.clipboard?.writeText(text)}
          className="rounded px-1.5 py-0.5 hover:bg-accent hover:text-foreground"
        >
          复制
        </button>
      </div>
      <pre className="scroll mono min-h-0 flex-1 overflow-auto break-all whitespace-pre-wrap p-2 text-2xs leading-relaxed text-muted-foreground">
        {text}
      </pre>
    </div>
  );
}
