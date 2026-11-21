import type { CandidatesPartition, PageElement } from "@/lib/api/types";

/**
 * 对比视图里「左侧（旧）快照的定位」—— 把两种来源合成一份可渲染的列表。
 *
 * ★ 为什么需要这个文件：对比视图要展示的定位有两个来源，而它们的形状不同：
 *
 *   1. **已保存**（`locators.json`）：`PageElement[]`，有 id / 名字 / 启停 / 模板；
 *   2. **已采集**（`candidates.json` 的 `by_selector`）：只有元素身份 +
 *      若干条候选写法，**没有人填的字段**。
 *
 *   `LocatorListPanel` 只接受 `PageElement`，所以这里做形状转换。
 *   把两步并成一个纯函数，是为了让「面板拿到的就是一份 PageElement[]」
 *   这个前提只在一处成立 —— 散在组件里的话，两个来源的字段填充规则会分叉。
 *
 * ★ 不做的事（都是刻意的）：
 *   - **不改 `LocatorListPanel` 的数据契约**：它要 `PageElement`，这里就给
 *     `PageElement`。新增字段一律用可选值，避免把"对比专用"的概念漏进面板。
 *   - **不编造几何**：采集来源的元素没有 `local_box` / `page_box`（候选本身
 *     不携带几何），一律 `null`。给一个假框会让描框画到错位置。
 *   - **不合并同名**：同一个 selector 若既被保存又被采集，只保留**已保存**那条
 *     （它带着人的命名与启停状态，信息更全）。靠 `selector` 判重，顺序保持。
 */

/** 采集来源的合成 id 前缀。不会与后端生成的真实 id 撞（后端是 `l-` 开头）。 */
const SYNTHETIC_PREFIX = "cand:";

export function isCollectedId(id: string): boolean {
  return id.startsWith(SYNTHETIC_PREFIX);
}

/**
 * 一份候选分区 → 每个元素「最该被验的那一条定位」。
 *
 * ★ 为什么每个元素只取一条：列表是按**元素**组织的（切块页也是），一个元素
 *   有三条候选写法是正常的，但"这个元素在新屏上还在不在"是一个元素级问题。
 *   取 `confidence` 最高的那条当代表 —— 它是这个元素最稳的写法，
 *   用它验出来的结论最接近"元素还在不在"这个问题本身。
 *
 * ★ 返回 `Map<selector, {primary, all}>`：`all` 留着是为了将来能在行内展开
 *   "另外还有 N 种写法"。现在只用 `primary`。
 */
export function collectedRepresentatives(
  partition: CandidatesPartition | undefined,
): Map<string, { primary: string; all: string[] }> {
  const out = new Map<string, { primary: string; all: string[] }>();
  const bySelector = partition?.by_selector ?? {};
  for (const [sel, row] of Object.entries(bySelector)) {
    const locs = (row?.candidates ?? [])
      .map((c) => c?.locator ?? "")
      .filter((s) => s.trim() !== "");
    if (!locs.length) continue;
    // 候选本来就是按 confidence 降序产出的（见 lib/locator.ts / 后端 _score），
    // 所以第一条就是最高分。这里不再排序 —— 两套排序会分叉。
    out.set(sel, { primary: locs[0]!, all: locs });
  }
  return out;
}

/**
 * 合成"已采集"那一批 `PageElement`。
 *
 * 字段取值规则：
 * - `id`：`cand:<selector>`（合成；`isCollectedId` 可判）
 * - `name`：空（采集不命名 —— 与切块页的草稿行一致：名字由人后填）
 * - `selector`：元素身份（`by_selector` 的键）。**不是**候选写法：
 *   列表展示的是"这一行是哪个元素"，身份键才是它的坐标；
 *   而**验证时要验的是候选写法**（身份键常是位置式的，跨版本必然漂移）。
 * - `tag` / `text`：来自分区，用于列表兜底显示
 * - 几何：全 `null`（候选不携带几何）
 */
export function collectedAsElements(
  partition: CandidatesPartition | undefined,
): PageElement[] {
  const out: PageElement[] = [];
  const reps = collectedRepresentatives(partition);
  for (const [sel, row] of Object.entries(partition?.by_selector ?? {})) {
    const rep = reps.get(sel);
    if (!rep) continue;
    out.push({
      id: `${SYNTHETIC_PREFIX}${sel}`,
      name: "",
      desc: "",
      note: "",
      enabled: true,
      selector: sel,
      tag: row?.tag ?? "",
      text: row?.text ?? "",
      // 采集来源不属于任何块：它是在某一份快照上算出来的，不是人圈的容器。
      region_id: "",
      signature: "",
      local_box: null,
      page_box: null,
      observed_in: "",
      created_at: "",
      updated_at: "",
    });
  }
  return out;
}

/**
 * 合并成对比视图要展示的那一份列表。
 *
 * 顺序：**已保存在前**（与切块页"已保存在前、草稿在后"同一口径），
 * 采集在后。同 `selector` 时保留已保存那条。
 */
export function collectOldLocators(
  saved: PageElement[] | undefined,
  partition: CandidatesPartition | undefined,
): PageElement[] {
  const out: PageElement[] = [];
  const seen = new Set<string>();
  for (const l of saved ?? []) {
    const sel = (l?.selector ?? "").trim();
    if (!sel || seen.has(sel)) continue;
    seen.add(sel);
    out.push(l);
  }
  for (const l of collectedAsElements(partition)) {
    const sel = l.selector.trim();
    if (!sel || seen.has(sel)) continue;
    seen.add(sel);
    out.push(l);
  }
  return out;
}

/**
 * 某一行**用来做跨屏验证**的那条定位。
 *
 * ★ 已保存行：验它自己的 `selector`（`stableSelector()` 的产物，前端可直接求值）。
 * ★ 已采集行：验**代表候选**而不是身份键 —— 身份键形如
 *   `li[data-auto="click"] >> nth=3`，是位置式的；新屏多一行它就整体漂移，
 *   拿它验会得到一堆"命中别人"的假结论。代表候选是锚点式的（`#create-file`、
 *   `[title='组织管理']`），跨版本才真正可比。
 *   没有分区的兜底就退回身份键本身（宁可验一个位置式的，也不返回空）。
 */
export function verifyTargetOf(
  locator: PageElement,
  partition: CandidatesPartition | undefined,
): string {
  if (!isCollectedId(locator.id)) return locator.selector;
  const rep = collectedRepresentatives(partition).get(locator.selector);
  return rep?.primary ?? locator.selector;
}
