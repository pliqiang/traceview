import { useEffect, useRef, useState } from "react";
import { Copy, ExternalLink, Maximize2, Minimize2, ZoomIn, ZoomOut } from "lucide-react";

import { highlightTarget, iframeDocument, parsePlaywrightSelector } from "@/lib/preview/target-outline";
import type { ScreenshotMeta } from "@/lib/api/types";

/** 预览的两种看法：结构（DOM 渲染）与像素（trace 录屏）。 */
type ViewMode = "dom" | "shot";

/**
 * 快照的三个相位。Playwright 每个动作最多记三份 DOM：
 *
 * - `before` 操作前
 * - `input`  **正在输入时**（比如填了值但还没提交）—— 不是每个动作都有，
 *   实测 trace 5 只有 8/42 个动作带它，trace 7 一个都没有
 * - `after`  操作后
 */
export type PreviewPhase = "before" | "input" | "after";

const PHASE_LABEL: Record<PreviewPhase, string> = {
  before: "before",
  input: "input",
  after: "after",
};

const PHASE_HINT: Record<PreviewPhase, string> = {
  before: "操作前那一帧",
  input: "正在输入时那一帧（不是每个动作都有）",
  after: "操作完成后那一帧",
};

/**
 * 快照预览 —— 迁移自旧版 `snapshot-preview.tsx`。
 *
 * 这是"人眼也能看见页面"的落地处。关键点：
 *
 * 1. 用 `<iframe src>` 而不是 srcDoc：后端直接返回整份 HTML，
 *    浏览器负责解析，前端不碰 DOM。
 * 2. `sandbox="allow-same-origin allow-scripts"`：给页面脚本运行空间，
 *    但父窗口不操作它的 DOM。
 * 3. 白底容器：快照页面默认透明，放深色卡片里会看不清。
 * 4. 缩放同时受宽高约束：只按宽度算会让 960 高的页面撑出 1489，
 *    内容挤在上半截。
 *
 * **两个页签的分工**（不是冗余）：
 *
 * - `DOM`：我们从 trace 还原出来的结构。**能高亮目标元素**，因为元素就在那儿。
 * - `截图`：Playwright 当时录的那一屏，像素是真的（字体、图片、堆叠顺序、
 *   hover 态全对）。它**没法高亮**——那只是一张 JPEG。
 *
 * 两个页签对不上的时候，就是发现"渲染还原有 bug"的时候，所以并排放着有用。
 */
export function Preview({
  url,
  shotUrl,
  shot,
  viewport,
  phase,
  onPhase,
  phases,
  loading,
  selector,
}: {
  url: string;
  /** 截图 URL（`<img src>` 直用）；没录屏时后端 404。 */
  shotUrl: string;
  /** 截图元信息：尺寸与"离动作多远"。`finding` 由调用方查。 */
  shot?: ScreenshotMeta;
  /** 快照自身的视口尺寸（来自 /view 的 viewport 字段）。 */
  viewport: { w: number | null; h: number | null };
  phase: PreviewPhase;
  onPhase: (p: PreviewPhase) => void;
  phases: Record<PreviewPhase, boolean>;
  loading: boolean;
  /** 这一步操作的原始 selector —— 有值就在 DOM 预览里把目标元素框出来。 */
  selector?: string;
}) {
  const boxRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [mode, setMode] = useState<ViewMode>("dom");
  const [fit, setFit] = useState(true);
  const [zoom, setZoom] = useState(1);
  const [box, setBox] = useState({ w: 0, h: 0 });

  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setBox({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  // ★ 目标元素红框：直接往快照文档里加 outline。
  //
  // 为什么在前端而不是让后端在 HTML 里标好：浏览器已经有一整套 CSS 引擎，
  // `#root > div:nth-of-type(2) > span` 这种逐级选择器它算得比我们准；
  // 而且这条路**不要求元素是"可交互元素"**——实测点击常落在纯展示的
  // `<span>快速开始</span>` 上，按可交互清单筛是永远找不到的。
  //
  // 三次时机都要试：现在（文档可能已就绪）、load 之后、以及 120/480ms
  // 两次补测（页面自己的脚本可能在首帧之后才把节点插进来）。
  useEffect(() => {
    const parsed = parsePlaywrightSelector(selector);
    if (!parsed) return;
    const iframe = frameRef.current;
    if (!iframe) return;

    const apply = () => highlightTarget(iframeDocument(iframe), parsed);
    apply();
    iframe.addEventListener("load", apply);
    const timers = [120, 480].map((ms) => window.setTimeout(apply, ms));
    return () => {
      iframe.removeEventListener("load", apply);
      timers.forEach((id) => window.clearTimeout(id));
    };
  }, [selector, url]);

  const vw = viewport.w && viewport.w > 0 ? viewport.w : 1280;
  const vh = viewport.h && viewport.h > 0 ? viewport.h : 800;

  // 截图与 DOM 的尺寸通常一致（都是那一屏），但不假设：以截图自己的宽高为准，
  // 否则 object-fit 会把画面拉伸，让人误以为页面版式变了。
  const shotReady = shot?.found === true;
  // 元信息还没回来时先当作可用（乐观）——否则每次切步骤页签都会闪一下禁用态。
  // 一旦确认没有帧，就把页签禁用掉：让人点进去看一屏空白再解释，不如一开始就说清。
  const shotAvailable = shot === undefined || shot.found === true;
  const cw = mode === "shot" && shotReady ? shot.width || vw : vw;
  const ch = mode === "shot" && shotReady ? shot.height || vh : vh;
  const scale = fit && box.w > 0 ? Math.min(box.w / cw, box.h / ch, 1) : zoom;

  /**
   * 缩放档位按**十位**取整，不用 `zoom + 0.1`。
   *
   * 旧实现的问题：`zoom` 初值恒为 1，而 fit 状态下真实比例是 0.71，
   * 第一次点 "+" 从 0.71 直接跳到 1.1（+39 个百分点），看着像坏了。
   * 改成"从当前比例往上取到下一个整十"：71% → 80% → 90%，递减同理。
   */
  const stepZoom = (dir: 1 | -1) => {
    const pct = Math.round(scale * 100);
    const next =
      dir > 0
        ? Math.floor(pct / 10) * 10 + 10
        : Math.ceil(pct / 10) * 10 - 10;
    setFit(false);
    setZoom(Math.min(1.5, Math.max(0.2, next / 100)));
  };

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-preview">
      {/* 工具条：左侧"看哪一相位"，右侧"怎么看" —— 两类东西分居两端。
          缩放百分比长在按钮组内部，不再游离在最右角。 */}
      <div className="flex h-8 shrink-0 items-center gap-2 border-b border-border px-2">
        <div className="flex shrink-0 items-center gap-0.5 rounded border border-border p-0.5">
          {(
            [
              ["dom", "DOM", "我们从快照还原的结构（能高亮目标元素）"],
              ["shot", "截图", shotAvailable
                ? "trace 录的那一屏真实像素"
                : "这个 trace 没有录屏（录制时没开 screenshots）"],
            ] as const
          ).map(([m, label, hint]) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              disabled={m === "shot" && !shotAvailable}
              title={hint}
              className={
                "rounded px-1.5 py-0.5 text-2xs transition-colors disabled:opacity-25 " +
                (mode === m
                  ? "bg-primary/20 text-primary"
                  : "text-muted-foreground hover:text-foreground")
              }
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex shrink-0 items-center gap-0.5 rounded border border-border p-0.5">
          {(["before", "input", "after"] as const).map((p) => (
            <button
              key={p}
              type="button"
              onClick={() => onPhase(p)}
              disabled={!phases[p]}
              title={phases[p] ? PHASE_HINT[p] : `这一步没有 ${p} 快照`}
              className={
                "rounded px-1.5 py-0.5 text-2xs transition-colors disabled:opacity-25 " +
                (phase === p
                  ? "bg-primary/20 text-primary"
                  : "text-muted-foreground hover:text-foreground")
              }
            >
              {PHASE_LABEL[p]}
            </button>
          ))}
        </div>

        {/* 截图的时间差：Playwright 只在画面变化时出帧，这一帧可能比动作早
            十几秒（页面静止）或晚几百毫秒。它是"能不能代表那一刻"的唯一线索。 */}
        {mode === "shot" && shotReady ? (
          <span
            className="mono shrink-0 text-2xs text-faint-foreground"
            title={`帧时刻 ${Math.round(shot.ts_ms)}ms，与动作相差 ${shot.delta_ms ?? "?"}ms；共 ${shot.total_frames} 帧`}
          >
            {shot.delta_ms === null ? "—" : `${shot.delta_ms > 0 ? "+" : ""}${Math.round(shot.delta_ms)}ms`}
          </span>
        ) : null}

        <span className="flex-1" />

        <span className="mono shrink-0 text-2xs text-faint-foreground">
          {vw}×{vh}
        </span>

        <div className="flex shrink-0 items-center rounded border border-border p-0.5">
          <button
            type="button"
            onClick={() => stepZoom(-1)}
            className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
            title="缩小 10%"
          >
            <ZoomOut className="h-3 w-3" />
          </button>
          <span className="mono w-9 text-center text-2xs text-foreground">
            {Math.round(scale * 100)}%
          </span>
          <button
            type="button"
            onClick={() => stepZoom(1)}
            className="rounded p-0.5 text-faint-foreground hover:bg-accent hover:text-foreground"
            title="放大 10%"
          >
            <ZoomIn className="h-3 w-3" />
          </button>
        </div>

        <button
          type="button"
          onClick={() => {
            setFit(!fit);
            setZoom(1);
          }}
          className={
            "shrink-0 rounded p-1 hover:bg-accent " +
            (fit ? "text-primary" : "text-faint-foreground hover:text-foreground")
          }
          title={fit ? "当前：适应窗口（点击切原始尺寸）" : "当前：原始尺寸（点击切适应窗口）"}
        >
          {fit ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
        </button>

        <a
          href={mode === "shot" ? shotUrl : url}
          target="_blank"
          rel="noreferrer"
          className="shrink-0 rounded p-1 text-faint-foreground hover:bg-accent hover:text-foreground"
          title={mode === "shot" ? "在新窗口打开这张截图" : "在新窗口打开这份 HTML"}
        >
          <ExternalLink className="h-3 w-3" />
        </a>
      </div>

      {/* ★ 容器底色必须是 bg-preview（深），不能是 bg-white。
          页面按 min(宽比, 高比) 缩放后往往比容器矮，容器若为白底，
          下方就露出一大条"看着像页面还没加载完"的白区。
          改成深色后，同一块空白变成"预览框里的留白"，页面则像一张浮在
          台面上的纸——加 ring + shadow 强化这个语义。 */}
      <div ref={boxRef} className="scroll relative min-h-0 flex-1 overflow-auto bg-preview p-3">
        {loading ? (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-background/80 text-xs text-muted-foreground">
            渲染快照…
          </div>
        ) : null}

        {mode === "shot" && !shotReady ? (
          <div className="grid min-h-full place-items-center px-6 text-center">
            <div className="max-w-[44ch] space-y-1">
              <p className="text-xs font-medium text-foreground">这一步没有可用的截图</p>
              <p className="text-2xs leading-4 text-muted-foreground">
                要么这个 trace 录制时没开 <code className="mono">screenshots</code>
                （实测 6 个真实样本里 3 个如此），要么对应的帧资源缺失。
                DOM 页签仍然可用 —— 那是我们从快照还原的结构。
              </p>
            </div>
          </div>
        ) : (
          /*
            适应窗口时上下左右居中（此时内容必然装得下）；
            放大到超出容器时改为顶部对齐，否则居中会把内容顶部推到可视区外，
            滚动条永远回不到页首。
          */
          <div className={fit ? "grid min-h-full place-items-center" : ""}>
            <div
              className="shrink-0 overflow-hidden bg-white ring-1 ring-border-strong/50 shadow-2xl shadow-black/40"
              style={{ width: cw * scale, height: ch * scale }}
            >
              {mode === "shot" ? (
                <img
                  key={shotUrl}
                  src={shotUrl}
                  alt="这一步的页面截图"
                  style={{
                    width: cw,
                    height: ch,
                    display: "block",
                    transform: `scale(${scale})`,
                    transformOrigin: "top left",
                  }}
                />
              ) : (
                <iframe
                  key={url}
                  ref={frameRef}
                  src={url}
                  title="快照预览"
                  sandbox="allow-same-origin allow-scripts"
                  style={{
                    width: vw,
                    height: vh,
                    border: 0,
                    background: "#fff",
                    display: "block",
                    transform: `scale(${scale})`,
                    transformOrigin: "top left",
                  }}
                />
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** 复制按钮。`compact` 时只留图标（列表行内用）。 */
export function CopyButton({
  text,
  label = "复制",
  compact = false,
}: {
  text: string;
  label?: string;
  compact?: boolean;
}) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      title={compact ? "复制 selector" : undefined}
      onClick={() => {
        void navigator.clipboard?.writeText(text);
        setDone(true);
        setTimeout(() => setDone(false), 1200);
      }}
      className="flex shrink-0 items-center gap-1 rounded px-1 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
    >
      <Copy className="h-3 w-3" />
      {compact ? null : done ? "已复制" : label}
    </button>
  );
}
