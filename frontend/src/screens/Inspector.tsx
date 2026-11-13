import { Fragment, useMemo, useState } from "react";
import { AlertTriangle, Globe, PanelRightOpen, Search } from "lucide-react";

import { Shell, plural } from "@/components/Shell";
import { Drawer } from "@/components/inspector/Drawer";
import { CopyButton, Preview } from "@/components/inspector/Preview";
import type { PreviewPhase } from "@/components/inspector/Preview";
import { Failed, Loading } from "@/components/States";
import { useActions, useContext, useScreenshotMeta, useTrace } from "@/lib/api/hooks";
import { api } from "@/lib/api/client";
import type { Action, ActionContext, View } from "@/lib/api/types";
import { ms } from "@/lib/format";
import { href, navigate, useRoute } from "@/lib/router";

const NOISY = new Set(["waitForTimeout", "__waitInfo__", "evaluateExpression", "screenshot"]);

/**
 * Inspector。布局沿用旧版「左 action 列表 / 右真实页面预览」，
 * 元素树与 AI JSON 收进右侧抽屉。
 */
export function Inspector({ traceId }: { traceId: number }) {
  const trace = useTrace(traceId);
  // ★ 选中的 action 以 URL 为准，不另存本地 state。
  // 曾经只在挂载时读一次 hash 并存进 useState，导致：
  // 浏览器前进/后退、直接编辑 URL、从别处贴一条深链，界面都不跟着变。
  const route = useRoute();
  const actionKey = route.params.get("a") ?? "";
  const [drawer, setDrawer] = useState<null | "elements" | "json" | "ai">(null);

  /**
   * `/t/0` = 从未打开过任何 trace（侧边栏「操作详情」在没记住落点时会指到
   * 这里）。给一个明确的空态 + 出口，而不是渲染一个"左侧选一个 action"的
   * 空壳 —— 那看起来像是界面坏了。
   */
  if (traceId <= 0) {
    return (
      <Shell title="操作详情" subtitle="尚未选择 trace">
        <div className="grid min-h-0 flex-1 place-items-center px-8">
          <div className="max-w-[46ch] space-y-2 text-center">
            <p className="text-xs font-medium text-foreground">还没有打开过 trace</p>
            <p className="text-2xs leading-relaxed text-muted-foreground">
              在「导入 &amp; 列表」里点开任意一份 trace。之后这个入口会直接打开
              <span className="text-foreground"> 最后一次打开的那份</span>，不用每次重选。
            </p>
            <a
              href={href("/")}
              className="inline-block rounded-md border border-border px-2.5 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              去列表选一份
            </a>
          </div>
        </div>
      </Shell>
    );
  }

  return (
    <Shell
      traceKey={trace.data?.trace_key}
      title="操作详情"
      subtitle={
        trace.data ? (
          <>
            {plural(trace.data.action_count, "action")} ·{" "}
            {plural(trace.data.snapshot_count, "snapshot")} ·{" "}
            {plural(trace.data.frame_count, "frame")}
          </>
        ) : undefined
      }
      actions={
        <>
          <a
            href={href(`/t/${traceId}/network`)}
            className="flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            title="这份 trace 调过的全部接口请求（trace.network）"
          >
            <Globe className="h-3.5 w-3.5" />
            接口请求
          </a>
          <button
            type="button"
            disabled={!actionKey}
            onClick={() => setDrawer(drawer ? null : "elements")}
            className={
              "flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-2xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 " +
              (drawer
                ? "bg-raised text-foreground"
                : "text-muted-foreground hover:bg-accent hover:text-foreground")
            }
            title={actionKey ? "元素树 / AI 输入 JSON（Esc 关闭）" : "先选一个 action"}
          >
            <PanelRightOpen className="h-3.5 w-3.5" />
            {drawer ? "收起侧栏" : "元素 · JSON · AI 建议"}
          </button>
        </>
      }
    >
      <div className="flex min-h-0 flex-1">
        <ActionColumn
          traceId={traceId}
          selected={actionKey}
          onSelect={(a) => navigate(`/t/${traceId}?a=${encodeURIComponent(a.action_key)}`)}
        />
        {actionKey ? (
          <Detail
            key={actionKey}
            traceId={traceId}
            actionKey={actionKey}
            drawer={drawer}
            onDrawer={setDrawer}
          />
        ) : (
          <div className="flex flex-1 items-center justify-center">
            <p className="text-xs text-faint-foreground">左侧选一个 action</p>
          </div>
        )}
      </div>
    </Shell>
  );
}

/**
 * selector 的**末段**（真正定位元素的那个），用于列表里区分相邻 action。
 *
 * 列表宽度只有 360px，而实测 selector 前 60 字符常常完全相同
 * （`#root > div > div > nav > div:nth-of-type(1) > …`），
 * 截断后四条 action 长得一模一样，等于没显示。取末段才有区分度。
 */
function leafOf(selector: string): string {
  const trimmed = selector.trim();
  if (!trimmed) return "";
  const stages = trimmed.split(/\s*>>\s*/);
  const head = stages[0] ?? "";
  const chain = head.split(/\s*>\s*/);
  const last = chain[chain.length - 1] ?? head;
  const member = last.split(",").pop()?.trim() ?? last;
  const rest = stages.slice(1);
  return rest.length ? `${member} >> ${rest.join(" >> ")}` : member;
}

/** 左栏：单行过滤 + 紧凑 action 列表（44px/条）。 */
function ActionColumn({
  traceId,
  selected,
  onSelect,
}: {
  traceId: number;
  selected: string;
  onSelect: (a: Action) => void;
}) {
  const [noise, setNoise] = useState(false);
  const [method, setMethod] = useState("all");
  const [q, setQ] = useState("");
  const { data, isLoading, error } = useActions(traceId, noise);
  const all = data?.items ?? [];

  const methods = useMemo(() => {
    const s = new Set<string>();
    for (const a of all) if (a.method) s.add(a.method);
    return ["all", ...Array.from(s).sort()];
  }, [all]);

  const items = useMemo(() => {
    const s = q.trim().toLowerCase();
    return all.filter((a) => {
      if (method !== "all" && a.method !== method) return false;
      if (!s) return true;
      return a.selector.toLowerCase().includes(s) || a.method.toLowerCase().includes(s);
    });
  }, [all, method, q]);

  return (
    <aside className="flex w-[300px] shrink-0 flex-col border-r border-border">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-1.5">
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-1.5 h-3 w-3 -translate-y-1/2 text-faint-foreground" />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="过滤 selector / method"
            className="h-6 w-full rounded border border-input bg-transparent pr-1.5 pl-6 text-2xs text-foreground placeholder:text-faint-foreground focus-visible:border-primary"
          />
        </div>
        <select
          value={method}
          onChange={(e) => setMethod(e.target.value)}
          className="h-6 shrink-0 rounded border border-input bg-background px-1 text-2xs text-foreground focus-visible:border-primary"
        >
          {methods.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <label className="flex shrink-0 cursor-pointer items-center gap-0.5 text-2xs text-faint-foreground">
          <input
            type="checkbox"
            checked={noise}
            onChange={(e) => setNoise(e.target.checked)}
            className="accent-[var(--primary)]"
          />
          噪声
        </label>
        <span className="mono w-5 shrink-0 text-right text-2xs text-faint-foreground">
          {items.length}
        </span>
      </div>

      <div className="scroll min-h-0 flex-1 overflow-auto">
        {isLoading ? <Loading what="读取 actions…" /> : null}
        {error ? <Failed error={error} /> : null}
        {!isLoading && items.length === 0 ? (
          <p className="p-3 text-2xs text-faint-foreground">没有匹配的 action</p>
        ) : null}

        {items.map((a, i) => {
          const prev = items[i - 1];
          // ★ URL 只有变化时才出现：同一页面上 40 个 action 会重复 40 次同一串地址，
          // 占掉三分之一行高却零信息量。当作"分组头"用才有意义。
          const showUrl = Boolean(a.page_url) && a.page_url !== (prev?.page_url ?? "");
          const noisy = a.noise === 1 || NOISY.has(a.method);
          const active = a.action_key === selected;

          return (
            <Fragment key={a.action_key}>
              {showUrl ? (
                <div
                  className="truncate border-b hairline bg-background/50 px-2 py-1 text-2xs text-faint-foreground"
                  title={a.page_url}
                >
                  {a.page_url}
                </div>
              ) : null}
              <button
                type="button"
                onClick={() => onSelect(a)}
                title={a.selector || undefined}
                className={
                  "flex h-11 w-full items-center gap-2 border-b border-l-2 hairline px-2 text-left transition-colors " +
                  (active
                    ? "border-l-primary bg-primary/10"
                    : "border-l-transparent hover:bg-accent")
                }
              >
                <span className="mono w-5 shrink-0 text-2xs text-faint-foreground">
                  {a.seq_no}
                </span>
                <span
                  className={
                    "max-w-[10ch] shrink-0 truncate text-xs " +
                    (a.error
                      ? "text-danger"
                      : noisy
                        ? "text-faint-foreground"
                        : "text-foreground")
                  }
                >
                  {a.method || a.class}
                </span>
                <span
                  className={
                    "mono min-w-0 flex-1 truncate text-2xs " +
                    (a.selector ? "text-muted-foreground" : "text-faint-foreground")
                  }
                >
                  {leafOf(a.selector) || "—"}
                </span>
                {a.error ? (
                  <AlertTriangle className="h-3 w-3 shrink-0 text-danger" />
                ) : null}
              </button>
            </Fragment>
          );
        })}
      </div>
    </aside>
  );
}

/** 右栏：动作信息条 + 真实页面预览（+ 抽屉）。 */
function Detail({
  traceId,
  actionKey,
  drawer,
  onDrawer,
}: {
  traceId: number;
  actionKey: string;
  drawer: null | "elements" | "json" | "ai";
  onDrawer: (d: null | "elements" | "json" | "ai") => void;
}) {
  const { data, isLoading, error } = useContext(traceId, actionKey);
  const [phase, setPhase] = useState<PreviewPhase>("after");
  // 截图元信息用于"有没有录屏"和"这一帧离动作多远"，与图片本体分开发——
  // `<img>` 读不了响应头，而 delta_ms 正是判断截图能不能代表那一刻的依据。
  const shot = useScreenshotMeta(traceId, actionKey, phase, actionKey !== "");

  if (isLoading) return <Loading what="构造视图…" />;
  if (error) return <Failed error={error} />;
  if (!data) return null;

  const after = asView(data.view_after);
  const before = asView(data.view_before);
  // input 相位没有独立视图（后端只给 before/after 两棵树）：元素清单沿用 after，
  // 但预览会切到 input 的快照 —— 这也是 Drawer 里标着"元素来自 after"的原因。
  const current = phase === "before" ? before : after;
  const viewport = current?.viewport ?? after?.viewport ?? { w: null, h: null };
  // 三个相位各自有没有快照。input 不是每个动作都有（实测 trace 5 是 8/42，
  // trace 7 是 0/8），所以按后端给的真实条数决定页签是否可点。
  const counts = data.phases ?? { before: 0, input: 0, after: 0 };

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      <div className="flex min-w-0 flex-1 flex-col">
        <ActionBar action={data.action} data={data} />
        <Preview
          url={api.htmlUrl(traceId, { actionKey, phase })}
          shotUrl={api.screenshotUrl(traceId, { actionKey, phase })}
          shot={shot.data}
          viewport={viewport}
          phase={phase}
          onPhase={setPhase}
          phases={{
            before: counts.before > 0,
            input: counts.input > 0,
            after: counts.after > 0,
          }}
          loading={false}
          selector={data.action.selector ?? ""}
        />
      </div>
      <Drawer
        open={drawer !== null}
        onClose={() => onDrawer(null)}
        tab={drawer ?? "elements"}
        onTab={onDrawer}
        view={current}
        json={data}
        traceId={traceId}
        actionKey={actionKey}
      />
    </div>
  );
}

function asView(v: View | { found: false }): View | null {
  return (v as View).elements ? (v as View) : null;
}

/**
 * 动作信息条。两层按**重要性**排，不按数据来源排：
 *
 * D1 身份 + 耗时 + 按帧       —— "这步做了什么、多快"
 * D2 selector + URL + input   —— "它是怎么被定位的、在哪个页面"
 *
 * 刻意**不**显示"目标元素是否命中"：那套判定只认"可交互元素清单"，
 * 而实测大量点击落在 `<span>快速开始</span>` 这类纯展示节点上，
 * 于是明明能框出来的步骤也会被标成"未命中"——一个会说谎的指标比没有更糟。
 * 目标到底在哪，看预览里的红框（浏览器自己求值，没有这层偏见）。
 */
function ActionBar({ action, data }: { action: Action; data: ActionContext }) {
  const after = asView(data.view_after);
  const hint = data.target_input_view;
  const iframes = (after?.frames ?? []).filter((f) => !f.is_main);
  const firstNet = data.related_network[0];

  return (
    <div className="shrink-0 border-b border-border bg-card px-3 py-1.5">
      <div className="flex h-6 items-center gap-2">
        <span className="mono shrink-0 text-2xs text-faint-foreground">#{action.seq_no}</span>
        <span className="shrink-0 text-sm font-medium text-foreground">
          {action.method || action.class}
        </span>
        {action.noise ? (
          <span className="shrink-0 rounded bg-muted px-1 text-2xs text-faint-foreground">
            noise
          </span>
        ) : null}

        <span className="flex-1" />

        {iframes.length > 0 ? (
          <span className="shrink-0 text-2xs text-faint-foreground">含 {iframes.length} iframe</span>
        ) : null}
        <span className="mono w-14 shrink-0 text-right text-2xs text-faint-foreground">
          {ms(action.duration_ms)}
        </span>
        {/* 这一步时间窗附近发过的请求。给入口而不是在信息条里铺开：
            排障时要看的是"这一条请求的响应体"，那属于接口请求屏。 */}
        {firstNet ? (
          <a
            href={href(`/t/${data.trace_id}/network?seq=${firstNet.seq_no}`)}
            className="shrink-0 rounded px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
            title={data.related_network.map((n) => `${n.method} ${n.status} ${n.route}`).join("\n")}
          >
            相关请求 {data.related_network.length}
          </a>
        ) : null}
        <a
          href={href(`/t/${data.trace_id}/frames`)}
          className="shrink-0 rounded px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="按帧与快照槽位查看"
        >
          按帧查看
        </a>
      </div>

      {action.selector ? (
        <div className="mt-0.5 flex items-start gap-1">
          <SelectorLine selector={action.selector} />
          <CopyButton text={action.selector} compact />
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-2xs">
        {action.page_url ? (
          <span className="mono min-w-0 truncate text-faint-foreground" title={action.page_url}>
            {action.page_url}
          </span>
        ) : null}
        {/* 点击坐标：来自 input 或 after 事件，两者都没有时整段不显示 ——
            不给 (null, null)，那会让人以为"点在左上角"。 */}
        {action.point_x !== null && action.point_x !== undefined ? (
          <span
            className="mono shrink-0 text-faint-foreground"
            title="这一步的点击坐标（快照视口内，CSS 像素）"
          >
            ({Math.round(action.point_x)}, {Math.round(action.point_y ?? 0)})
          </span>
        ) : null}
        {/* press 的按键名。★ 单独一种样式：它既不是"输入的值"也不是 select，
            混进 input_value 会读成"输入了 Enter"。 */}
        {action.method === "press" && action.key ? (
          <span
            className="shrink-0 rounded bg-muted px-1 text-2xs text-foreground"
            title="按下的键"
          >
            key <span className="mono">{action.key}</span>
          </span>
        ) : null}
        {hint?.found ? (
          <span className="text-faint-foreground">
            input 快照里另有目标：<span className="mono text-mark">{hint.tag}</span>
            {hint.text ? ` "${hint.text}"` : ""}
          </span>
        ) : null}
      </div>
    </div>
  );
}

/**
 * selector 全文，**祖先压暗、叶子提亮**。
 *
 * `#root > div > div > nav > div:nth-of-type(1) > …` 是机器生成的祖先链，
 * 真正指向目标元素的只有最后一段。整串同色时，读十遍也记不住要找什么。
 */
function SelectorLine({ selector }: { selector: string }) {
  const parts = selector.split(/\s*>\s*/);
  const leaf = parts.length > 1 ? (parts[parts.length - 1] ?? selector) : selector;
  const ancestors = parts.slice(0, -1);

  return (
    <code className="mono min-w-0 flex-1 text-xs leading-4 break-all">
      {ancestors.map((p, i) => (
        <span key={`${i}-${p}`}>
          <span className="text-faint-foreground">{p}</span>
          <span className="text-border-strong">{" > "}</span>
        </span>
      ))}
      <span className="text-foreground">{leaf}</span>
    </code>
  );
}
