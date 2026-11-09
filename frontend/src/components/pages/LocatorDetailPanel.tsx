import { useEffect, useState } from "react";
import { Check, Eye, EyeOff, Loader2, Trash2, X } from "lucide-react";

import type { ArchiveLocator, ArchiveRegion, RegionKind } from "@/lib/api/types";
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
  region,
  readOnly,
  saving,
  onSave,
  onDelete,
  onClose,
}: {
  locator: ArchiveLocator | null;
  region?: ArchiveRegion | null;
  readOnly?: boolean;
  saving?: boolean;
  onSave: (v: { name: string; desc: string; note: string; enabled: boolean }) => void;
  onDelete?: (id: string) => void;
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

  if (!locator) {
    return (
      <PanelShell
        title="详情"
        actions={
          onClose ? (
            <button
              type="button"
              onClick={onClose}
              className="rounded px-1 text-xs leading-none text-faint-foreground hover:bg-accent hover:text-foreground"
              title="关闭这个面板"
            >
              <X className="h-3 w-3" />
            </button>
          ) : null
        }
      >
        <div className="grid place-items-center px-4 py-8">
          <p className="max-w-[28ch] text-center text-2xs leading-relaxed text-faint-foreground">
            在左侧定位列表里选一条，看它的名称、selector 与区域位置
          </p>
        </div>
      </PanelShell>
    );
  }

  const dirty =
    name !== locator.name ||
    desc !== locator.desc ||
    note !== locator.note ||
    enabled !== locator.enabled;
  const color = region
    ? REGION_COLOR[region.kind as RegionKind] ?? REGION_COLOR.block
    : REGION_COLOR.block;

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
        <textarea
          value={value}
          onChange={(e) => set(e.target.value)}
          readOnly={readOnly}
          rows={2}
          placeholder={placeholder}
          className="mt-0.5 block w-full resize-none rounded border border-input bg-transparent px-1.5 py-1 text-2xs text-foreground focus-visible:border-primary read-only:opacity-70"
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
