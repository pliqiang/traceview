import { useState } from "react";
import { AlertTriangle, ChevronRight, Copy, Download, Puzzle } from "lucide-react";

import { api } from "@/lib/api/client";
import { useExtensionInfo } from "@/lib/api/hooks";

/**
 * 「怎么产出一份 trace」的说明卡。
 *
 * 为什么需要：导入页原来只有一条拖拽区，默认用户手上已经有 `trace.zip` 了。
 * 但真实情况是这个 zip 得**先被录出来**，而两种产法各有前提（脚本要有
 * Playwright，扩展要装），页面上一个字都没提。
 *
 * 两条路线并排给，不推荐优先级 —— 它们解决的是不同问题：
 *
 * - **Playwright 脚本**：可重复、可进 CI、带完整 HAR（含响应正文）。
 * - **浏览器扩展**：人手操作也能录，但只有接口元数据（无正文）、
 *   截图是采样、只录主帧。
 *
 * 刻意把限制写在卡里而不是藏进 README：用户按扩展录完才发现"没有响应正文"，
 * 比一开始就知道更糟。
 *
 * 扩展这一路给的是**下载按钮**而不是"去仓库找 extension/ 目录"：服务一旦部署，
 * 使用者手上没有仓库。包里的平台地址由后端按请求地址预填（见
 * `traceview/api/services_extension.py`），所以装完不用再填地址。
 */

/** 最小可用的 Playwright 录制片段。 */
const SNIPPET = `from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch()
    context = browser.new_context()
    # screenshots=True 才会有截图帧；snapshots=True 才会有 DOM 快照
    context.tracing.start(screenshots=True, snapshots=True, sources=False)
    page = context.new_page()
    page.goto("https://your-app/")
    # ... 你的操作 ...
    context.tracing.stop(path="trace.zip")
    browser.close()`;

export function RecorderCard() {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="flex items-center gap-1.5 self-start rounded-md border border-border px-2.5 py-1 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
      >
        <Puzzle className="h-3 w-3" />
        怎么产出一份 trace？（脚本 / 浏览器扩展）
      </button>
    );
  }

  return (
    <div className="rounded-xl border border-border bg-card p-3">
      <div className="flex items-center gap-2">
        <Puzzle className="h-3.5 w-3.5 shrink-0 text-primary" />
        <p className="flex-1 text-xs font-medium text-foreground">怎么产出一份 trace</p>
        <button
          type="button"
          onClick={() => setOpen(false)}
          className="rounded px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:text-foreground"
        >
          收起
        </button>
      </div>

      <div className="mt-2 grid gap-2 md:grid-cols-2">
        <Route
          title="Playwright 脚本"
          hint="可重复、可进 CI，带完整 HAR（含响应正文）"
        >
          <div className="relative">
            <pre className="mono max-h-56 overflow-auto rounded border border-border bg-panel p-2 text-2xs leading-4 whitespace-pre">
              {SNIPPET}
            </pre>
            <button
              type="button"
              title="复制代码"
              onClick={() => {
                void navigator.clipboard?.writeText(SNIPPET);
                setCopied(true);
                setTimeout(() => setCopied(false), 1200);
              }}
              className="absolute top-1 right-1 flex items-center gap-1 rounded border border-border bg-card/90 px-1.5 py-0.5 text-2xs text-faint-foreground transition-colors hover:text-foreground"
            >
              <Copy className="h-3 w-3" />
              {copied ? "已复制" : "复制"}
            </button>
          </div>
          <p className="mt-1.5 text-2xs leading-relaxed text-faint-foreground">
            <span className="mono">screenshots=True</span> 决定有没有截图帧，
            <span className="mono">snapshots=True</span> 决定有没有 DOM 快照。
            少了前者，「截图」页签会一直是空的。
          </p>
        </Route>

        <ExtensionRoute />
      </div>
    </div>
  );
}

/**
 * 扩展这一路：下载预配置包 + 四步装法。
 *
 * 刻意不写"一键安装"：Chrome 上这条路对自部署服务**不存在**。
 * 商店上架要审核；`--load-extension` 启动参数在 Chrome 品牌版已被移除
 * （Chromium / Chrome for Testing 仍可用）。写成"三步搞定"才是不诚实。
 */
function ExtensionRoute() {
  const info = useExtensionInfo();
  const data = info.data;
  const unavailable = data && !data.available;

  return (
    <Route
      title="浏览器扩展"
      hint="人手操作也能录；接口只有元数据"
    >
      {unavailable ? (
        <p className="mb-1.5 flex items-start gap-1.5 rounded border border-warning/40 bg-warning/10 p-2 text-2xs leading-relaxed text-warning">
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>服务端没带扩展目录，无法下载：{data.reason}</span>
        </p>
      ) : (
        <div className="mb-1.5 rounded border border-border bg-panel p-2">
          <a
            href={api.extensionZipUrl()}
            download
            className="inline-flex items-center gap-1.5 rounded border border-primary/50 bg-primary/10 px-2 py-1 text-2xs font-medium text-primary transition-colors hover:bg-primary/20"
          >
            <Download className="h-3 w-3" />
            下载扩展（已预填平台地址）
          </a>
          <p className="mt-1 text-2xs leading-relaxed text-faint-foreground">
            {data?.version ? `v${data.version} · ` : ""}
            装好后 popup 里的平台地址已经是{" "}
            <span className="mono text-foreground">{data?.server ?? "本服务地址"}</span>
            ，不用手填。
          </p>
        </div>
      )}

      <ol className="mono space-y-1 rounded border border-border bg-panel p-2 text-2xs leading-4">
        <li>1. 解压下载的 zip（得到含 manifest.json 的目录）</li>
        <li>2. chrome://extensions → 右上角「开发者模式」</li>
        <li>3. 「加载已解压的扩展程序」→ 选那个目录</li>
        <li>4. 目标页面点扩展图标 → 开始录制 → 停止即上传</li>
      </ol>

      <p className="mt-1.5 text-2xs leading-relaxed text-faint-foreground">
        <b className="text-foreground">为什么不是「一键安装」</b>：Chrome 商店上架要审核，
        自部署服务没有这条路径；启动参数{" "}
        <span className="mono">--load-extension</span> 在 Chrome 品牌版已被移除。
        所以走「加载已解压」——每台机器装一次，之后照常用。
        <b>开发者模式别关</b>，关掉 Chrome 会禁用未打包扩展。
      </p>

      <p className="mt-1.5 text-2xs leading-relaxed text-faint-foreground">
        录制范围：只录当前标签页的<b>主帧</b>；每步最多一张缩略截图（节流
        600ms、上限 120 帧）；接口只记方法/状态/耗时，
        <b className="text-warning">不记响应正文</b>
        —— 那需要调试器权限，会在页面顶部挂调试横幅。详见扩展目录的 README。
      </p>
    </Route>
  );
}

function Route({
  title,
  hint,
  children,
}: {
  title: string;
  hint: string;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded-lg border border-border/70 bg-background/40 p-2">
      <div className="mb-1 flex items-baseline gap-1.5">
        <ChevronRight className="h-3 w-3 shrink-0 text-faint-foreground" />
        <span className="text-xs font-medium text-foreground">{title}</span>
      </div>
      <p className="mb-1.5 text-2xs text-faint-foreground">{hint}</p>
      {children}
    </div>
  );
}
