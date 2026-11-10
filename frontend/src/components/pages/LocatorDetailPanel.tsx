import { useEffect, useState } from "react";
import { Check, Eye, EyeOff, Loader2, Trash2, X } from "lucide-react";

import type { PageElement, RegionKind, ScopedRegion } from "@/lib/api/types";
import type { StagedLocator } from "@/components/pages/LocatorListPanel";
import type { ProbeResult } from "@/lib/preview/target-outline";
import { GrowTextarea } from "@/components/ui/grow-textarea";
import { PanelShell } from "@/components/ui/panel";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

/**
 * 探针结论 → 界面上的一句话 + 配色。
 *
 * ★ 四种状态必须**文字不同**，不能只靠颜色：`ok` 和 `wrong` 都是"唯一命中"，
 *   差别只在命中的是不是同一个元素 —— 只给绿色和红色两个色块，色弱用户
 *   和打印出来都分不出这是"能用"还是"指错了"。
 */
const PROBE_LABEL: Record<
  ProbeResult["state"],
  { text: string; hint: string; cls: string }
> = {
  ok: {
    text: "唯一命中",
    hint: "在这份快照里，这条定位只命中一个元素，而且就是采集时量的那个",
    cls: "bg-success/20 text-success",
  },
  wrong: {
    text: "指错了",
    hint: "这条定位只命中一个元素，但它是**另一个**元素 —— 拿它跑自动化会点到别处",
    cls: "bg-danger/20 text-danger",
  },
  ambiguous: {
    text: "命中多个",
    hint: "这条定位在当前页面命中多个元素，指不准是哪一个，不能直接当资产用",
    cls: "bg-warning/20 text-warning",
  },
  none: {
    text: "找不到",
    hint: "这条定位在当前页面一个也找不到 —— 页面结构已经变了",
    cls: "bg-accent text-muted-foreground",
  },
};

/**
 * 「定位详情」——可复用的独立模块。
 *
 * 三个边界同前两个面板：只要数据、只报告意图、不假设位置。
 * 它刻意**不直接调 API**：保存/删除都走 `onSave` / `onDelete`，
 * 这样放进对比视图（只读）或别的地方时不用改它。
 *
 * 编辑态是**本地草稿**：改完点「保存」才提交，"另存"不存在。取消改回服务端的值。
 * 为什么不做"边打字边保存"：定位是一份判断依据，打得半截的 `name` 不该落盘。
 *
 * ★ 原来标题栏是个「启用」复选框。复选框的问题：它看起来像表单字段，
 *   而这个开关的真实语义是"这条定位还要不要参与后续对比"—— 更像"关掉它"，
 *   不是一个勾选项。改成 `×` 图标按钮：点了这条变灰（停用），再点恢复。
 *   真正的删除仍在底部（那是不可逆动作，不该和这个开关长得一样）。
 */
export function LocatorDetailPanel({
  locator,
  staged,
  region,
  readOnly,
  saving,
  onSave,
  onDelete,
  onSaveStaged,
  activeCandidate,
  onPickCandidate,
  probeResults,
  onClose,
}: {
  locator: PageElement | null;
  /**
   * 一条**还没保存**的采集结果（没有 id）。
   *
   * ★ 和 `locator` 共用这个面板，不是另开一个：未保存的定位和已保存的
   *   定位要填的是同样的三个字段（名称/描述/备注）。另写一个面板的结果必然
   *   是"两处长得像、细节全不一样"，而人分不出"我现在在哪一种里"。
   *   区别只有两处：没有历史字段，按钮是「保存」而不是「保存/删除」，
   *   并且保存的是**这一条**。
   */
  staged?: StagedLocator | null;
  region?: ScopedRegion | null;
  readOnly?: boolean;
  saving?: boolean;
  onSave: (v: { name: string; desc: string; note: string; enabled: boolean }) => void;
  onDelete?: (id: string) => void;
  /** 保存未保存行（写库由调用方做）。 */
  onSaveStaged?: (v: { name: string; desc: string; note: string }) => void;
  /**
   * 选中的候选（空串 = 第一条）。
   *
   * ★ 选中会**真的去画布上验一遍**（见 `probeResults`），不只是换个高亮：
   *   换高亮等于什么都没验，而人点它就是想确认"这条到底指哪儿"。
   */
  activeCandidate?: string;
  onPickCandidate?: (locator: string) => void;
  /**
   * 探针结论，按 `locator` 查。`null` = 还没验完（不显示任何结论）。
   *
   * ★ 没验完时**必须什么都不显示**，不能先给一个"看起来对"的状态：
   *   探针是异步的（等 iframe load），先画个绿勾再改成红叉，
   *   比一直等到有答案更糟。
   */
  probeResults?: ProbeResult[] | null;
  /** 关闭这个面板（浮动形态下由容器提供）。 */
  onClose?: () => void;
}) {
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [note, setNote] = useState("");
  const [enabled, setEnabled] = useState(true);
  /** 候选列表；没有候选时退回单条 locator / selector。 */
  const cands = (() => {
    const list = staged?.locator_candidates ?? [];
    if (list.length > 0) return list;
    const one = staged?.locator || staged?.selector;
    return one ? [{ locator: one, confidence: 50, basis: "class" as const, why: "唯一可用定位" }] : [];
  })();

  /**
   * 当前选中的候选。
   *
   * ★ 受控优先：调用方给了 `activeCandidate` 就听它的 —— 它要拿这个值去
   *   画布上验，并由它统一决定重验时机。没给时退回"置信度第一条"，
   *   让这个面板单独放进别处也能用（它是可复用模块）。
   */
  const picked = activeCandidate || (cands[0]?.locator ?? "");

  /** 探针结论查找表。`null` = 还没验，界面不显示任何结论。 */
  const probeOf = (locator: string): ProbeResult | null =>
    probeResults?.find((r) => r.locator === locator) ?? null;

  // 换选中项时重置草稿；同一项被外部更新（比如重新采集）也跟着刷新
  useEffect(() => {
    setName(locator?.name ?? "");
    setDesc(locator?.desc ?? "");
    setNote(locator?.note ?? "");
    setEnabled(locator?.enabled ?? true);
  }, [locator?.id, locator?.name, locator?.desc, locator?.note, locator?.enabled]);

  // 换到另一条未保存行时也重置（它的 name 从空串开始）
  useEffect(() => {
    if (!staged) return;
    setName(staged.name ?? "");
    setDesc("");
    setNote("");
  }, [staged?.selector, staged?.name]);

  /**
   * 两种编辑对象共用的字段渲染。
   *
   * ★ 必须放在**两个分支之前**：下面的 `field(...)` 调用点在未保存分支里，
   *   而这个 helper 原先定义在已保存分支之后，于是那三个调用报
   *   "used before its declaration"。两处各写一份则必然有一处漏改。
   */
  const field = (
    label: string,
    value: string,
    set: (v: string) => void,
    placeholder: string,
    multiline = false,
  ) => (
    <label className="mb-2 block text-2xs text-faint-foreground">
      {label}
      {multiline ? (
        <GrowTextarea
          value={value}
          onChange={set}
          readOnly={readOnly}
          placeholder={placeholder}
        />
      ) : (
        <input
          value={value}
          onChange={(e) => set(e.target.value)}
          readOnly={readOnly}
          placeholder={placeholder}
          className="mt-0.5 h-7 w-full rounded border border-input bg-transparent px-1.5 text-2xs text-foreground focus-visible:border-primary read-only:opacity-70"
        />
      )}
    </label>
  );

  /** 一条未保存行时：面板编辑它，保存 = 写库（由调用方做）。 */
  const isStaged = !locator && !!staged;
  const closeBtn = onClose ? (
    <button
      type="button"
      onClick={onClose}
      className="rounded px-1 text-xs leading-none text-faint-foreground hover:bg-accent hover:text-foreground"
      title="关闭这个面板"
    >
      <X className="h-3 w-3" />
    </button>
  ) : null;

  if (!locator && !staged) {
    return (
      <PanelShell title="详情" actions={closeBtn}>
        <div className="grid place-items-center px-4 py-8">
          <p className="max-w-[28ch] text-center text-2xs leading-relaxed text-faint-foreground">
            在左侧定位列表里选一条，看它的名称、selector 与区域位置
          </p>
        </div>
      </PanelShell>
    );
  }

  /**
   * 未保存行：同一个表单、同样的三个字段，只有两处不同 ——
   * 标题旁标「未保存」，按钮是**这一条的**「保存」而不是「保存/删除」，
   * 且必须填名字才能存（没名字的采集结果不表达任何判断，存下来就是空条目）。
   */
  if (isStaged && staged) {
    return (
      <PanelShell
        title="详情"
        actions={
          <span className="flex shrink-0 items-center gap-0.5" onPointerDown={(e) => e.stopPropagation()}>
            <span
              data-tv-staged-unsaved="1"
              className="rounded bg-primary/15 px-1 text-[10px] font-medium text-primary"
              title="这条还没写进 locators.json：在本面板点「保存」才落盘"
            >
              未保存
            </span>
            {closeBtn}
          </span>
        }
      >
        <div className="p-2">
          <div className="mb-2 flex items-center gap-1.5">
            <span className="mono shrink-0 rounded-sm bg-accent px-1 text-[10px] font-semibold text-muted-foreground">
              {staged.tag || "?"}
            </span>
            <span className="min-w-0 flex-1 truncate text-2xs text-faint-foreground">
              {staged.text || "（这个元素没有自己的文本）"}
            </span>
          </div>

          {field("名称", name, setName, "必须填名字才能保存", false)}
          {field("描述", desc, setDesc, "这个元素是干什么的", true)}
          {field("备注", note, setNote, "边界情况 / 出现条件", true)}

          {/*
            ★ 定位候选：同一个元素的几种**互相独立**的表达，按置信度排序。
              默认选中置信度最高的那条。

              ★ 点一条会在画布上**真的验一遍**（绿 = 唯一命中就是它，
                红 = 唯一命中但是别人，橙 = 命中多个，灰 = 找不到）。
                这不是装饰：候选在采集那一刻算出来，人在之后才点，
                归档页允许脚本运行，DOM 可能已经变过 —— 所以这个结论**会失败**。
                一个恒为真的勾比没有更糟。
          */}
          <div className="mb-2">
            <div className="mb-1 flex items-baseline gap-1 text-2xs text-faint-foreground">
              <span>定位（标准 CSS，可拿去别处用）</span>
              <span className="flex-1" />
              {cands.length > 1 ? (
                <span className="text-[10px] text-faint-foreground/70">
                  {cands.length} 条备选
                </span>
              ) : null}
            </div>

            <div className="space-y-1">
              {cands.map((c, i) => {
                const on = c.locator === picked;
                const pr = probeOf(c.locator);
                return (
                  <button
                    key={c.locator}
                    type="button"
                    data-tv-candidate={i}
                    data-tv-candidate-active={on ? "1" : "0"}
                    data-tv-candidate-probe={pr?.state ?? ""}
                    onClick={() => onPickCandidate?.(c.locator)}
                    title={pr ? PROBE_LABEL[pr.state].hint : c.why}
                    className={
                      "block w-full rounded border px-1.5 py-1 text-left transition-colors " +
                      (on
                        ? "border-primary/60 bg-primary/10"
                        : "border-border bg-background/40 hover:bg-accent/60")
                    }
                  >
                    <span className="flex items-center gap-1">
                      {/*
                        置信度用三位数字（不是图标条）：这个面板很窄，
                        条状图在这里只能表达 3 档，反而丢失信息。
                        数字能直接比较"95 和 25 差多少"。
                      */}
                      <span
                        data-tv-confidence={c.confidence}
                        className={
                          "mono shrink-0 rounded px-1 text-[10px] font-semibold tabular-nums " +
                          (c.confidence >= 80
                            ? "bg-primary/20 text-primary"
                            : c.confidence >= 55
                              ? "bg-accent text-muted-foreground"
                              : "bg-warning/20 text-warning")
                        }
                      >
                        {c.confidence}
                      </span>
                      <span className="min-w-0 flex-1 truncate text-[10px] text-faint-foreground">
                        {c.why}
                      </span>
                      {/*
                        探针结论：**没有结论时什么都不显示**。
                        先给一个看起来对的状态、之后再改成错的，比一直等着更糟。
                      */}
                      {pr ? (
                        <span
                          data-tv-probe={pr.state}
                          className={
                            "shrink-0 rounded px-1 text-[10px] font-medium " +
                            PROBE_LABEL[pr.state].cls
                          }
                          title={PROBE_LABEL[pr.state].hint}
                        >
                          {PROBE_LABEL[pr.state].text}
                        </span>
                      ) : null}
                      {on ? (
                        <Check className="h-2.5 w-2.5 shrink-0 text-primary" />
                      ) : null}
                    </span>
                    <span className="mono mt-0.5 block break-all text-[10px] leading-relaxed text-foreground/90 select-all">
                      {c.locator}
                    </span>
                  </button>
                );
              })}
            </div>

            {/*
              ★ 一条都没验出来 / 全部失败时，必须有一句话解释。
                「候选列表下面空空如也」和「验过了、都没问题」在界面上
                长得一样，而它们是完全相反的结论。
            */}
            {probeResults && probeResults.length > 0
              && probeResults.every((r) => r.state !== "ok") ? (
              <p
                data-tv-probe-allbad="1"
                className="mt-1 rounded bg-danger/10 px-1.5 py-1 text-[10px] leading-snug text-danger"
              >
                这几条候选**没有一条**在当前页面唯一命中这个元素 ——
                直接拿去做自动化会指错地方。这个元素需要重新采集。
              </p>
            ) : null}

            {/*
              ★ 身份 selector 单独一节，不和候选混在一起。
                它不是"一条更差的候选"，而是**另一种职责**：描框与框↔行对照。
                混进候选列表会让人以为"选它就能保存"，而它保存出去别人用不了。

                ★ 也说清探针的基准是谁：候选是拿这条找出来的元素去比的。
                不说的话，人无法判断"绿勾"到底是"和什么比出来的绿勾"。
            */}
            <div className="mt-1.5 rounded border border-dashed border-border px-1.5 py-1">
              <div className="text-[10px] leading-snug text-faint-foreground/80">
                身份 selector · 只用于描框与「框 ↔ 列表行」对照
              </div>
              <div className="mono mt-0.5 break-all text-[10px] leading-relaxed text-muted-foreground select-all">
                {staged.selector}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-1">
            <button
              type="button"
              data-tv-staged-save="1"
              disabled={!name.trim() || saving}
              onClick={() =>
                onSaveStaged?.({ name: name.trim(), desc: desc.trim(), note: note.trim() })
              }
              className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
              title={
                name.trim()
                  ? "把这一条写进 locators.json"
                  : "先填名字 —— 没名字的采集结果存下来只是空条目"
              }
            >
              {saving ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Check className="h-3 w-3" />
              )}
              {saving ? "保存中…" : "保存"}
            </button>
            <span className="flex-1" />
            <span className="text-2xs text-faint-foreground">
              {name.trim() ? "未保存" : "需要填名字"}
            </span>
          </div>
        </div>
      </PanelShell>
    );
  }

  if (!locator) return null;

  const dirty =
    name !== locator.name ||
    desc !== locator.desc ||
    note !== locator.note ||
    enabled !== locator.enabled;
  const color = region
    ? REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block
    : REGION_COLOR.block;

  return (
    <PanelShell
      title="详情"
      actions={
        <span className="flex shrink-0 items-center gap-0.5" onPointerDown={(e) => e.stopPropagation()}>
          {readOnly ? null : (
            <button
              type="button"
              // 立刻提交：这是个"要不要参与对比"的开关，不是要跟其它字段一起保存的草稿
              onClick={() => {
                setEnabled((v) => !v);
                onSave({
                  name: name.trim(),
                  desc: desc.trim(),
                  note: note.trim(),
                  enabled: !enabled,
                });
              }}
              className={
                "rounded p-0.5 transition-colors " +
                (enabled
                  ? "text-faint-foreground hover:bg-accent hover:text-foreground"
                  : "bg-accent text-muted-foreground")
              }
              title={enabled ? "停用这条定位（保留，但不参与后续对比）" : "已停用，点击启用"}
            >
              {/* ★ 用眼睛而不是 ×：这个面板的标题栏还有"关闭面板"的 ×，
                  两个 × 并排放用户分不清哪个是关哪个是停用。 */}
              {enabled ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
            </button>
          )}
          {onClose ? (
            <button
              type="button"
              onClick={onClose}
              className="rounded px-1 text-xs leading-none text-faint-foreground hover:bg-accent hover:text-foreground"
              title="关闭这个面板"
            >
              <X className="h-3 w-3" />
            </button>
          ) : null}
        </span>
      }
    >
      <div className={"p-2 " + (enabled ? "" : "opacity-60")}>
        <div className="mb-2 flex items-center gap-1.5">
          <span
            className="mono shrink-0 rounded-sm px-1 text-[10px] font-semibold"
            style={{ background: color, color: "#0b1210" }}
          >
            {locator.tag || "?"}
          </span>
          <span className="min-w-0 flex-1 truncate text-2xs font-medium text-foreground">
            {locator.name || "（未命名）"}
          </span>
          {enabled ? null : (
            <span className="shrink-0 rounded bg-accent px-1 text-[10px] text-muted-foreground">
              已停用
            </span>
          )}
        </div>

        {field("名称", name, setName, "比如：上传按钮", false)}
        {field("描述", desc, setDesc, "这个元素是干什么的", true)}
        {field("备注", note, setNote, "边界情况 / 出现条件", true)}

        <div className="mb-2 rounded border border-border bg-background/40 p-1.5">
          <div className="mb-1 flex items-baseline gap-1 text-2xs text-faint-foreground">
            <span>定位（selector）</span>
            <span className="flex-1" />
            {/*
              已保存行也验：它们才是**资产**，更需要知道还指不指得准。
              但 `locators.json` 里没有存候选（只有 selector 一条），
              所以这里验的就是它自己 —— 样本少一条，结论同样会失败。
            */}
            {(() => {
              const pr = probeOf(locator.selector);
              if (!pr) return null;
              return (
                <span
                  data-tv-probe={pr.state}
                  className={
                    "shrink-0 rounded px-1 text-[10px] font-medium " +
                    PROBE_LABEL[pr.state].cls
                  }
                  title={PROBE_LABEL[pr.state].hint}
                >
                  {PROBE_LABEL[pr.state].text}
                </span>
              );
            })()}
          </div>
          <div className="mono break-all text-[10px] leading-relaxed text-foreground/90 select-all">
            {locator.selector}
          </div>
        </div>

        <div className="mb-2 grid grid-cols-2 gap-1 text-2xs text-faint-foreground">
          <div className="min-w-0">
            区域{" "}
            <span className="text-foreground/90">
              {region ? region.name || REGION_LABEL[region.kind as RegionKind] : "（已删除）"}
            </span>
          </div>
          <div className="min-w-0">
            签名{" "}
            <span className="mono block truncate text-foreground/90">
              {locator.signature || "—"}
            </span>
          </div>
          <div className="mono">
            局部{" "}
            {locator.local_box
              ? `${locator.local_box.x},${locator.local_box.y} ${locator.local_box.w}×${locator.local_box.h}`
              : "—"}
          </div>
          <div className="mono">
            页面{" "}
            {locator.page_box
              ? `${locator.page_box.x},${locator.page_box.y} ${locator.page_box.w}×${locator.page_box.h}`
              : "—"}
          </div>
        </div>

        {locator.text ? (
          <div className="mb-2 rounded border border-border bg-background/40 p-1.5 text-[10px] leading-relaxed text-muted-foreground">
            文本 “{locator.text}”
          </div>
        ) : null}

        {readOnly ? null : (
          <div className="flex items-center gap-1">
            <button
              type="button"
              disabled={!dirty || saving}
              onClick={() =>
                onSave({ name: name.trim(), desc: desc.trim(), note: note.trim(), enabled })
              }
              className="flex items-center gap-1 rounded bg-primary px-2 py-1 text-2xs text-primary-foreground hover:opacity-90 disabled:opacity-40"
              title={dirty ? "保存这条定位的修改" : "没有改动"}
            >
              {saving ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Check className="h-3 w-3" />
              )}
              {saving ? "保存中…" : "保存"}
            </button>
            {onDelete ? (
              <button
                type="button"
                onClick={() => onDelete(locator.id)}
                className="flex items-center gap-1 rounded border border-border px-2 py-1 text-2xs text-muted-foreground hover:bg-accent hover:text-danger"
              >
                <Trash2 className="h-3 w-3" />
                删除
              </button>
            ) : null}
            <span className="flex-1" />
            <span className="text-2xs text-faint-foreground">
              {dirty ? "未保存" : locator.updated_at.slice(11, 19)}
            </span>
          </div>
        )}
      </div>
    </PanelShell>
  );
}
