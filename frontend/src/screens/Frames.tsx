import { useState } from "react";

import { PageBody, Shell } from "@/components/Shell";
import { Failed, Loading } from "@/components/States";
import { useFrames, useTrace } from "@/lib/api/hooks";
import { api } from "@/lib/api/client";
import type { FrameDetail } from "@/lib/api/types";
import { num, shortKey } from "@/lib/format";

/**
 * 帧 / 快照槽位核查屏。
 *
 * Inspector 只能看"某个 action 触发的那几个快照"，但解析正确性要看
 * **全量槽位**（240 / 341 个）。这里按 `(frame_id, seq)` 平铺，任意一格
 * 都能点开看渲染结果，包括 Inspector 永远走不到的中间态。
 */
export function Frames({ traceId }: { traceId: number }) {
  const trace = useTrace(traceId);
  const { data, isLoading, error } = useFrames(traceId);
  const [sel, setSel] = useState<{ frameId: string; seq: number } | null>(null);

  return (
    <Shell
      traceKey={trace.data?.trace_key}
      title="帧与快照槽位"
      subtitle={trace.data ? `${num(trace.data.snapshot_count)} snapshots` : undefined}
    >
      <div className="flex min-h-0 flex-1">
        <aside className="scroll w-[270px] shrink-0 overflow-auto border-r border-border bg-sidebar">
          {isLoading ? <Loading what="读取帧…" /> : null}
          {error ? <Failed error={error} /> : null}
          {data?.items.map((f) => (
            <FrameCard
              key={f.frame_id}
              frame={f}
              selectedSeq={sel?.frameId === f.frame_id ? sel.seq : null}
              onPick={(seq) => setSel({ frameId: f.frame_id, seq })}
            />
          ))}
        </aside>

        <div className="flex min-w-0 flex-1 flex-col bg-preview">
          {sel ? (
            <SnapshotPane key={`${sel.frameId}:${sel.seq}`} traceId={traceId} sel={sel} />
          ) : (
            <div className="flex flex-1 items-center justify-center">
              <p className="text-xs text-faint-foreground">左侧选一个快照槽位</p>
            </div>
          )}
        </div>
      </div>
    </Shell>
  );
}

function FrameCard({
  frame,
  selectedSeq,
  onPick,
}: {
  frame: FrameDetail;
  selectedSeq: number | null;
  onPick: (seq: number) => void;
}) {
  return (
    <div className="border-b border-border px-2 py-2">
      <div className="flex items-center gap-1.5">
        <span
          className={
            "rounded px-1 py-0.5 text-2xs " +
            (frame.is_main ? "bg-primary/15 text-primary" : "bg-muted text-faint-foreground")
          }
        >
          {frame.is_main ? "main" : "iframe"}
        </span>
        <span className="mono text-2xs text-foreground" title={frame.frame_id}>
          {shortKey(frame.frame_id)}
        </span>
        <span className="flex-1" />
        <span className="mono text-2xs text-faint-foreground">{frame.snapshot_count}</span>
      </div>
      {frame.url ? (
        <div className="mt-1 truncate text-2xs text-faint-foreground" title={frame.url}>
          {frame.url}
        </div>
      ) : null}
      <div className="mt-1.5 flex flex-wrap gap-0.5">
        {frame.slots.map((s) => {
          const active = s.seq === selectedSeq;
          return (
            <button
              key={s.seq}
              type="button"
              title={`#${s.seq} · ${s.phase || "?"} · ${s.storage_kind}`}
              onClick={() => onPick(s.seq)}
              className={
                "mono h-5 min-w-[1.375rem] rounded px-1 text-2xs transition-colors " +
                (active
                  ? "bg-primary text-primary-foreground"
                  : s.phase === "after"
                    ? "bg-raised text-foreground hover:bg-accent"
                    : "text-faint-foreground ring-1 ring-border ring-inset hover:bg-accent")
              }
            >
              {s.seq}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function SnapshotPane({
  traceId,
  sel,
}: {
  traceId: number;
  sel: { frameId: string; seq: number };
}) {
  const url = api.htmlUrl(traceId, { frameId: sel.frameId, seq: sel.seq });

  return (
    <>
      <div className="flex h-8 shrink-0 items-center gap-2 border-b border-border px-3">
        <span className="mono text-xs text-foreground">
          {shortKey(sel.frameId)}#{sel.seq}
        </span>
        <span className="flex-1" />
        <a
          href={url}
          target="_blank"
          rel="noreferrer"
          className="text-2xs text-faint-foreground hover:text-primary"
        >
          新窗口打开 ↗
        </a>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden bg-white">
        <iframe
          key={url}
          src={url}
          title="快照"
          sandbox="allow-same-origin allow-scripts"
          className="h-full w-full border-0"
        />
      </div>
    </>
  );
}

export { PageBody };
