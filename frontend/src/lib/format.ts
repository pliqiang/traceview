/** 展示格式化。只放"到处都要用、且逻辑可能出错"的函数。 */

/** trace_key → 8 位前缀。
 *
 * 8 位是刻意的：列表/详情页到处都是这个值，12 位会明显占宽；
 * 而 8 位十六进制（4 字节）在单个项目的几十个 trace 里碰撞概率可忽略。
 * 需要完整值的地方（复制、URL、title）另给全量。
 */
export function shortKey(key: string): string {
  return key.slice(0, 8);
}

/** 数字千分位。表格里的 actions/snapshots 计数要能一眼扫。 */
export function num(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return n.toLocaleString("en-US");
}

/** 毫秒 → 人类可读。解析耗时用，避免出现 1191.0000000002ms。 */
export function ms(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  if (v < 1) return "<1ms";
  if (v < 1000) return `${Math.round(v)}ms`;
  return `${(v / 1000).toFixed(2)}s`;
}

/** 字节 → MB。 */
export function size(bytes: number | null | undefined): string {
  if (!bytes) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** UTC 时间戳字符串（后端 `datetime('now')`）→ 本地时间。 */
export function localTime(iso: string): string {
  const d = new Date(iso.replace(" ", "T") + "Z");
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** 空字符串 → 占位符，避免表格里出现"什么都没有"的格子。 */
export function orDash(v: string | null | undefined): string {
  return v && v.trim() ? v : "—";
}
