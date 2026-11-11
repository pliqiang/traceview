import { ZoomIn, ZoomOut } from "lucide-react";

/**
 * 缩放控件：`− 100% +` 加一个「适应」。
 *
 * ★ 为什么抽成组件而不是在两处各写一遍：
 *   整页视图和单块视图都要这一套，而它们的步进规则必须**完全一致**
 *   （按当前比例的十位取整 —— 71% 进一档是 80% 而不是 110%）。
 *   复制粘贴两个 `<button>` 的结果通常是"两处看起来一样、细节全不一样"，
 *   那是这个仓库里出现过多次的毛病。
 *
 * ★ `data-tv-*` 属性是给端到端脚本的读数口：
 *   `-out` / `-in` / `-value` / `-fit` 四个钩子，配合 `prefix` 区分是哪一个视图
 *   （`whole` / `block`），测试才能同时断言"两种视图都有这套控件"。
 */
export function ZoomControl({
  scale,
  fitted,
  onStep,
  onFit,
  prefix,
  minHint = "缩小 10%",
  maxHint = "放大 10%（最高 200%）",
  fitTitle,
}: {
  /** 当前生效比例（0.x）。 */
  scale: number;
  /** 是否处在"默认/完整展示"状态（决定「适应」是否高亮）。 */
  fitted: boolean;
  onStep: (dir: 1 | -1) => void;
  /** 回到默认比例。 */
  onFit: () => void;
  /** 属性前缀，用于测试区分视图：`whole` / `block`。 */
  prefix: string;
  minHint?: string;
  maxHint?: string;
  fitTitle?: string;
}) {
  return (
    <span className="flex shrink-0 items-center gap-0.5" data-tv-zoom-prefix={prefix}>
      <span className="mono flex items-center rounded border border-border px-1 text-2xs">
        <button
          type="button"
          data-tv-zoom-out={prefix}
          onClick={() => onStep(-1)}
          className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
          title={minHint}
        >
          <ZoomOut className="h-2.5 w-2.5" />
        </button>
        <span
          data-tv-zoom-value={prefix}
          className="w-8 text-center tabular-nums text-foreground"
        >
          {Math.round(scale * 100)}%
        </span>
        <button
          type="button"
          data-tv-zoom-in={prefix}
          onClick={() => onStep(1)}
          className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
          title={maxHint}
        >
          <ZoomIn className="h-2.5 w-2.5" />
        </button>
      </span>
      <button
        type="button"
        data-tv-zoom-fit={prefix}
        data-tv-zoom-fitted={fitted ? "1" : "0"}
        onClick={onFit}
        className={
          "shrink-0 rounded px-1 text-2xs transition-colors " +
          (fitted
            ? "bg-accent text-foreground"
            : "text-faint-foreground hover:bg-accent hover:text-foreground")
        }
        title={fitTitle ?? (fitted ? "当前就是默认比例" : "回到默认比例")}
      >
        适应
      </button>
    </span>
  );
}
