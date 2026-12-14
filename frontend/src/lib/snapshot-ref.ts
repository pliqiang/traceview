import { api } from "@/lib/api/client";

/**
 * 前端侧的**快照引用**：把"一屏"表达成字符串，与后端 `services_snapshot_ref`
 * 的语法**逐字一致**。
 *
 * ```
 * arc:<archive_key>                        已物化的归档
 * <archive_key>（无前缀）                   同上 —— 后端把裸 key 当归档
 * trc:<trace_id>:<frame_id>:<seq>:<phase>  未物化的 trace 快照
 * ```
 *
 * ★ 为什么前端也要有一份：对比视图要拿任意一屏当右侧，而那一屏可能
 *   （a）已经归档、（b）只存在于 trace 里。两种情况渲染 URL 完全不同，
 *   但上层（对比视图、定位验证）只该看到一个"引用"。
 *
 * ★ 为什么不只在后端做：`<iframe src>` 是浏览器直接请求的，前端必须
 *   自己拼出 URL —— 中间隔一层跳转会让每次翻屏多一次往返，
 *   而且"这一屏到底渲染的是什么"变得不可局部推断。
 *
 * ★ 语法必须与后端**完全一致**（包括裸 key 当归档）。两处各写一套的话，
 *   "前端能打开但后端说引用非法"会成为一个只在特定入口复现的 bug。
 *   `tests/test_snapshot_ref.py` 锁后端那一半，前端这一半由类型 + 使用处约束。
 */

export type RefKind = "archive" | "trace";

export interface SnapshotRef {
  kind: RefKind;
  /** 归档 key（`kind === "archive"` 时有意义）。 */
  archiveKey: string;
  /** trace 快照（`kind === "trace"` 时有意义）。 */
  traceId: number;
  frameId: string;
  seq: number;
  phase: string;
  /** 原始字符串，用于显示 / 回传。 */
  raw: string;
}

/** Playwright 的相位集合，与后端 `services_snapshot_ref.VALID_PHASES` 一致。 */
export const VALID_PHASES = ["before", "input", "after"] as const;

/** 把归档 key 包成引用。 */
export function archiveRef(key: string): string {
  return `arc:${key}`;
}

/** 把 trace 快照包成引用。 */
export function traceRef(v: {
  traceId: number;
  frameId: string;
  seq: number;
  phase: string;
}): string {
  return `trc:${v.traceId}:${v.frameId}:${v.seq}:${v.phase}`;
}

/**
 * 解析引用；非法返回 `null`（**不抛**）。
 *
 * ★ 与后端的差别：后端抛 `RefError`（要翻成 422）。前端这里返回 `null`，
 *   因为它的输入来自 URL query —— URL 是可以被手改的，而"手改坏了"
 *   应该显示"这个对比链接无效"，不是让整页崩掉。
 */
export function parseRef(raw: string | null | undefined): SnapshotRef | null {
  const text = (raw ?? "").trim();
  if (!text) return null;

  if (text.startsWith("trc:")) {
    const parts = text.slice(4).split(":");
    if (parts.length !== 4) return null;
    const [rawId, frameId, rawSeq, phase] = parts as [string, string, string, string];
    const traceId = Number(rawId);
    const seq = Number(rawSeq);
    if (!Number.isInteger(traceId) || traceId <= 0) return null;
    if (!frameId) return null;
    if (!Number.isInteger(seq) || seq < 0) return null;
    if (!(VALID_PHASES as readonly string[]).includes(phase)) return null;
    return {
      kind: "trace",
      archiveKey: "",
      traceId,
      frameId,
      seq,
      phase,
      raw: text,
    };
  }

  const key = text.startsWith("arc:") ? text.slice(4) : text;
  if (!key) return null;
  return {
    kind: "archive",
    archiveKey: key,
    traceId: 0,
    frameId: "",
    seq: -1,
    phase: "after",
    raw: text,
  };
}

/** 这一屏能不能直接放进 `<iframe src>`。 */
export function refToSrc(ref: SnapshotRef): string {
  if (ref.kind === "archive") return api.archivePageUrl(ref.archiveKey);
  // ★ 虚拟快照用 `/traces/{id}/html`：它与 `/view` 是同一套定位逻辑
  //   （元素树和渲染结果必然指向同一快照），所以对比视图里看到的就是
  //   后端求值所用的那一份 DOM。
  return api.htmlUrl(ref.traceId, {
    frameId: ref.frameId,
    seq: ref.seq,
    phase: ref.phase,
  });
}

/** 人能读的一行 —— 标题条上显示什么。 */
export function refLabel(ref: SnapshotRef): string {
  if (ref.kind === "archive") return ref.archiveKey;
  return `trace ${ref.traceId} · ${ref.phase}@${ref.seq}`;
}

/**
 * 虚拟快照的视口（`{w,h}`）；拿不到返回 `null`。
 *
 * ★ 为什么必须问：对比视图两侧共用一个 scale。虚拟侧视口猜错会让
 *   "同一块在两屏里看起来不同宽" —— 那是缩放造成的假差异，
 *   而对比最容易误读的就是这个。
 * ★ 用 `mode: "lite"`：只要视口，不需要元素树（那份响应小得多）。
 */
export async function fetchVirtualViewport(
  ref: SnapshotRef,
): Promise<{ w: number; h: number } | null> {
  if (ref.kind !== "trace") return null;
  try {
    const view = await api.view(ref.traceId, {
      frameId: ref.frameId,
      seq: ref.seq,
      phase: ref.phase,
      mode: "lite",
    });
    const vp = (view as { viewport?: { w?: number; h?: number } }).viewport;
    if (!vp || !vp.w || !vp.h) return null;
    return { w: vp.w, h: vp.h };
  } catch {
    // 快照不在了 / 网络错：返回 null，让调用方退回兜底值。
    // ★ 不在这里弹错误：对比视图还有左屏可用，一侧视口拿不到不该整页失败。
    return null;
  }
}
