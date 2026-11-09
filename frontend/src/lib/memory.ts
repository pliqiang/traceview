/**
 * 跨会话记住少量**界面选择**（localStorage）。
 *
 * ★ 只记"下次该展开哪个 trace / 打开哪一屏"，不记业务数据。归档清单、
 *   trace 列表的真相在后端；抄一份进 localStorage 只会得到第二份会过期的
 *   副本，然后在某天悄悄和真相对不上。这里两条值的过期后果都只有
 *   "展开了一个不存在的 trace" —— 由调用方按找不到就忽略来处理。
 *
 * 读取全部做防御性解析：用户在 DevTools 里手改坏一个值不该白屏。
 * 写入全部吞异常：隐私模式/配额满只该让"记住"功能降级，不该影响主流程。
 */

const NS = "traceview.ui.";

function get(key: string): string | null {
  try {
    return window.localStorage.getItem(NS + key);
  } catch {
    return null;
  }
}

function put(key: string, value: string): void {
  try {
    window.localStorage.setItem(NS + key, value);
  } catch {
    /* 降级：这次记不住，下次回到默认行为 */
  }
}

// ---------------------------------------------------------------------------
// 最后打开的 trace
// ---------------------------------------------------------------------------

/**
 * 侧边栏「操作详情」的默认落点。
 *
 * 这个入口原先硬编码 `#/`（还配了 `route === "/t/0" ? "/" : route` 的补丁），
 * 实际效果是"点了没反应"：人已经在列表页，再点一次还是列表页。
 */
export function readLastTraceId(): number {
  const raw = get("last-trace");
  const id = raw ? Number(raw) : 0;
  return Number.isInteger(id) && id > 0 ? id : 0;
}

export function rememberLastTraceId(id: number): void {
  if (!Number.isInteger(id) || id <= 0) return;
  put("last-trace", String(id));
}

// ---------------------------------------------------------------------------
// 界面开关（收起的侧栏 / 展开的目录）
// ---------------------------------------------------------------------------

/**
 * 读一个布尔开关。
 *
 * ★ 只存 `"1"` / `"0"`，不存 JSON：这类值唯一的失败模式是"手改坏了"，
 *   而任何非 `"1"` 都退化成 false 是最省事、也不会白屏的兜底。
 */
export function readFlag(key: string, fallback: boolean): boolean {
  const raw = get("flag." + key);
  if (raw === null) return fallback;
  return raw === "1";
}

export function writeFlag(key: string, value: boolean): void {
  put("flag." + key, value ? "1" : "0");
}

/**
 * 读一个数值界面参数（面板高度这类"拖过一次就记住"的值）。
 *
 * 与 `readFlag` 同一套降级：解析不出来、越界、非有限数一律回退到 `fallback`。
 * 上界不是装饰：`localStorage` 是可以被手改的，一个 `1e9` 的高度会把布局撑爆。
 */
export function readNum(key: string, fallback: number, min: number, max: number): number {
  const raw = get("num." + key);
  if (raw === null) return fallback;
  const n = Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(n, max));
}

export function writeNum(key: string, value: number): void {
  if (!Number.isFinite(value)) return;
  put("num." + key, String(value));
}

// ---------------------------------------------------------------------------
// 选择弹框里最后一次归档的那一屏
// ---------------------------------------------------------------------------

export interface SnapshotMemory {
  traceId: number;
  frameId: string;
  seq: number;
  actionKey: string;
  phase: string;
}

/** 上次归档的快照。找不到对应 trace/action 时，调用方静默忽略即可。 */
export function readSnapshotMemory(): SnapshotMemory | null {
  const raw = get("last-snapshot");
  if (!raw) return null;

  let v: unknown;
  try {
    v = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof v !== "object" || v === null) return null;

  const o = v as Record<string, unknown>;
  const traceId = Number(o["traceId"]);
  const seq = Number(o["seq"]);
  if (!Number.isInteger(traceId) || traceId <= 0) return null;
  if (!Number.isInteger(seq) || seq < 0) return null;
  if (typeof o["actionKey"] !== "string") return null;

  return {
    traceId,
    seq,
    actionKey: o["actionKey"],
    frameId: typeof o["frameId"] === "string" ? o["frameId"] : "",
    phase: typeof o["phase"] === "string" ? o["phase"] : "after",
  };
}

export function rememberSnapshot(m: SnapshotMemory): void {
  put("last-snapshot", JSON.stringify(m));
}
