import type { ReactNode } from "react";

/** 空态 / 加载态 / 错误态的统一呈现。
 *
 * 三态各自的文案必须区分清楚 —— "没有数据"和"请求失败"混在一起，
 * 排查时最费时间（旧系统就吃过这个亏：空结果和错误都渲染空白）。
 */
export function Centered({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-full items-center justify-center p-8 text-center">{children}</div>
  );
}

export function Loading({ what }: { what: string }) {
  return (
    <Centered>
      <div className="flex flex-col items-center gap-2">
        <div className="h-4 w-4 animate-spin rounded-full border-2 border-border border-t-primary" />
        <span className="text-xs text-muted-foreground">{what}</span>
      </div>
    </Centered>
  );
}

export function Empty({ title, hint }: { title: string; hint?: string }) {
  return (
    <Centered>
      <div className="max-w-md">
        <p className="text-sm text-muted-foreground">{title}</p>
        {hint ? <p className="mt-1.5 text-xs text-faint-foreground">{hint}</p> : null}
      </div>
    </Centered>
  );
}

export function Failed({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : String(error);
  return (
    <Centered>
      <div className="max-w-lg">
        <p className="text-sm text-danger">加载失败</p>
        <p className="mono mt-2 text-xs break-all text-muted-foreground">{message}</p>
      </div>
    </Centered>
  );
}
