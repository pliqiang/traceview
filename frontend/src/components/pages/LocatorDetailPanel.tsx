import { useEffect, useState } from "react";
import { Check, Eye, EyeOff, Loader2, Trash2, X } from "lucide-react";

import type { PageElement, RegionKind, ScopedRegion } from "@/lib/api/types";
import type { StagedLocator } from "@/components/pages/LocatorListPanel";
import { GrowTextarea } from "@/components/ui/grow-textarea";
import { PanelShell } from "@/components/ui/panel";
import { REGION_COLOR, REGION_LABEL } from "@/lib/regions";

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
  /** 关闭这个面板（浮动形态下由容器提供）。 */
  onClose?: () => void;
}) {
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [note, setNote] = useState("");
  const [enabled, setEnabled] = useState(true);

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

          <div className="mb-2 rounded border border-border bg-background/40 p-1.5">
            <div className="mb-1 flex items-baseline gap-1 text-2xs text-faint-foreground">
              <span>定位（标准 CSS，可拿去别处用）</span>
              {staged.locator_positional ? (
                <span
                  data-tv-locator-positional="1"
                  className="rounded bg-warning/15 px-1 text-[10px] text-warning"
                  title="这条只能靠位置序号定位：页面结构一变就失效。不建议作为长期资产。"
                >
                  靠位置
                </span>
              ) : null}
            </div>
            <div className="mono break-all text-[10px] leading-relaxed text-foreground/90 select-all">
              {staged.locator || staged.selector}
            </div>
            {/*
              ★ 两个都显示，不是重复：
                 `locator` 是给人看、能移植到 Selenium/Cypress 的标准 CSS；
                 `selector` 是**身份**，进 signature、用于跨快照配对。
                 两者算法不同，值也不同（实测 75/75 条都不一样）。
                 只显示一个会让人以为另一个不存在，改 signature 时就会踩坑。
            */}
            {staged.locator && staged.locator !== staged.selector ? (
              <div
                className="mono mt-1 break-all text-[10px] leading-relaxed text-faint-foreground select-all"
                title="身份选择器：用于跨快照配对同一块。不是给人改的，改名/改类型它不变。"
              >
                身份 {staged.selector}
              </div>
            ) : null}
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
          <div className="mb-1 text-2xs text-faint-foreground">定位（selector）</div>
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
