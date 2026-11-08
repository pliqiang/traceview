import { useRef, useState, type DragEvent } from "react";
import { Loader2, Upload, Waves } from "lucide-react";

/**
 * 上传 Hero。迁移自旧版 `trace-upload-hero.tsx`。
 *
 * 三个必须留的视觉元素（它们负责"第一印象"）：
 * 1. 渐变底 `from-card via-card to-primary/5`
 * 2. 两团 blur-3xl 光斑（primary / mark）—— 整屏唯一"不功能性"的装饰
 * 3. 拖拽时整块变虚线高亮
 */
export function UploadHero({
  busy,
  onFile,
}: {
  busy: boolean;
  onFile: (file: File) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const depth = useRef(0);

  const take = (files: FileList | null) => {
    const file = files?.[0];
    if (file) onFile(file);
  };

  const enter = (e: DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (!e.dataTransfer.types.includes("Files")) return;
    depth.current += 1;
    setOver(true);
  };
  const leave = (e: DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    depth.current = Math.max(0, depth.current - 1);
    if (depth.current === 0) setOver(false);
  };

  return (
    <>
      <input
        ref={inputRef}
        type="file"
        accept=".zip"
        className="hidden"
        onChange={(e) => {
          take(e.target.files);
          e.target.value = "";
        }}
      />

      <div
        className={
          "relative overflow-hidden rounded-xl border bg-gradient-to-br from-card via-card to-primary/5 p-5 transition-colors " +
          (over ? "border-dashed border-primary ring-2 ring-primary/30" : "border-border")
        }
        onDragEnter={enter}
        onDragLeave={leave}
        onDragOver={(e) => {
          if (!e.dataTransfer.types.includes("Files")) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = busy ? "none" : "copy";
        }}
        onDrop={(e) => {
          e.preventDefault();
          depth.current = 0;
          setOver(false);
          if (!busy) take(e.dataTransfer.files);
        }}
      >
        <div className="pointer-events-none absolute -top-16 -right-16 h-52 w-52 rounded-full bg-primary/10 blur-3xl" />
        <div className="pointer-events-none absolute -bottom-20 right-24 h-44 w-44 rounded-full bg-mark/10 blur-3xl" />

        {over ? (
          <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center rounded-xl bg-primary/5 backdrop-blur-[1px]">
            <div className="flex flex-col items-center gap-1.5 text-primary">
              <Upload className="h-8 w-8 animate-bounce" />
              <span className="text-sm font-medium">释放以上传 trace.zip</span>
            </div>
          </div>
        ) : null}

        <div className="relative flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-2xs tracking-[0.16em] text-muted-foreground uppercase">
              <Waves className="h-3.5 w-3.5 text-primary" />
              trace ingest pipeline
            </div>
            <h2 className="mt-2 text-2xl font-semibold text-foreground">
              上传 Playwright <span className="text-primary">trace.zip</span>
            </h2>
            <p className="mt-1 max-w-xl text-xs leading-relaxed text-muted-foreground">
              同步解析：读取 zip → 展开增量快照 → 建索引，通常 100ms 内出结果。
              上限由后端 <span className="mono">TRACEVIEW_MAX_TRACE_MB</span> 控制（默认 512MB）。
              拖到此处，或用下面两种来源导入。
            </p>
          </div>

          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            disabled={busy}
            className="flex items-center gap-1.5 rounded-md bg-gradient-to-br from-primary to-primary/80 px-3 py-1.5 text-xs font-medium text-primary-foreground shadow-sm transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
            {busy ? "解析中…" : "上传 trace.zip"}
          </button>
        </div>
      </div>
    </>
  );
}
