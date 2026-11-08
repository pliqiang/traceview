import { useEffect, useState } from "react";
import { CheckCircle2, XCircle } from "lucide-react";

import { PageBody, Shell } from "@/components/Shell";

interface Health {
  ok: boolean;
  db: boolean;
  version?: string;
  trace_count?: number;
  cache?: { traces: number; frames: number; bytes: number; limit_bytes: number };
  error?: string;
}

/** 健康状态屏。旧版有完整的监控仪表盘，这里只做"活着没、数据在哪"。 */
export function Health() {
  const [data, setData] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    fetch("/api/health")
      .then((r) => r.json() as Promise<Health>)
      .then((d) => alive && setData(d))
      .catch((e) => alive && setError(String(e)));
    return () => {
      alive = false;
    };
  }, []);

  const rows: [string, string][] = data
    ? [
        ["状态", data.ok ? "ok" : "异常"],
        ["数据库", data.db ? "ok" : "不可用"],
        ["版本", data.version ?? "—"],
        ["trace 数", String(data.trace_count ?? "—")],
        ["帧缓存", data.cache ? `${data.cache.frames} 帧` : "—"],
        [
          "缓存占用",
          data.cache
            ? `${(data.cache.bytes / 1024 / 1024).toFixed(1)} / ${(
                data.cache.limit_bytes /
                1024 /
                1024
              ).toFixed(0)} MB`
            : "—",
        ],
      ]
    : [];

  return (
    <Shell title="健康状态">
      <PageBody>
        <div className="max-w-xl rounded-xl border border-border bg-card p-4">
          {error ? (
            <p className="mono text-xs text-danger">{error}</p>
          ) : !data ? (
            <p className="text-xs text-faint-foreground">读取中…</p>
          ) : (
            <>
              <div className="mb-3 flex items-center gap-2">
                {data.ok ? (
                  <CheckCircle2 className="h-4 w-4 text-success" />
                ) : (
                  <XCircle className="h-4 w-4 text-danger" />
                )}
                <span className="text-sm font-medium text-foreground">
                  {data.ok ? "服务正常" : "服务异常"}
                </span>
              </div>
              <dl className="space-y-1.5">
                {rows.map(([k, v]) => (
                  <div key={k} className="flex items-baseline gap-3 text-xs">
                    <dt className="w-24 shrink-0 text-faint-foreground">{k}</dt>
                    <dd className="mono text-foreground">{v}</dd>
                  </div>
                ))}
              </dl>
              {data.error ? (
                <p className="mono mt-3 break-all text-2xs text-danger">{data.error}</p>
              ) : null}
            </>
          )}
        </div>
      </PageBody>
    </Shell>
  );
}
