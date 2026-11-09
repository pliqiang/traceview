/** 极薄的 HTTP 客户端。
 *
 * 只做三件事：拼 URL、把后端的 `{error, detail}` 变成可读异常、超时中止。
 * 不重试 —— 本产品的请求都是幂等 GET，失败时用户重开一屏比静默重试更诚实。
 */

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const TIMEOUT_MS = 30_000;

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  let res: Response;
  try {
    res = await fetch(path, { ...init, signal: controller.signal });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") {
      throw new ApiError(0, "timeout", `请求超时（${TIMEOUT_MS}ms）：${path}`);
    }
    throw new ApiError(0, "network", `无法连接后端：${path}`);
  } finally {
    clearTimeout(timer);
  }

  if (!res.ok) {
    let code = `http_${res.status}`;
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { error?: string; detail?: string };
      if (body.error) code = body.error;
      if (body.detail) detail = body.detail;
    } catch {
      /* 非 JSON 错误体：保留 statusText */
    }
    throw new ApiError(res.status, code, detail);
  }

  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  traces: (page = 1, pageSize = 50) =>
    request<import("./types").TraceList>(`/api/traces?page=${page}&page_size=${pageSize}`),

  trace: (id: number) => request<import("./types").Trace>(`/api/traces/${id}`),

  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<import("./types").Trace>("/api/traces", { method: "POST", body: form });
  },

  remove: (id: number) =>
    request<{ deleted: number; trace_key: string }>(`/api/traces/${id}`, { method: "DELETE" }),

  /** 用当前解析器重新解析（`trace_id` 不变）。
   *
   * 导入是按 sha256 幂等的 —— 同内容重复上传**不会**重解析，所以解析层的
   * 任何改进对已导入的 trace 都不会自动生效。这个端点就是那唯一的显式入口。
   */
  reparse: (id: number) =>
    request<import("./types").Trace & { reparsed: boolean }>(`/api/traces/${id}/reparse`, {
      method: "POST",
    }),

  /**
   * 扩展包信息：能不能下载、版本、预填的平台地址。
   *
   * 部署后使用者不需要仓库、不需要手改地址 —— 下载的就是"为这台服务配好的"。
   */
  extensionInfo: () => request<import("./types").ExtensionInfo>("/api/extension"),

  /** 扩展包下载地址。刻意返回字符串而不是 request()：
   *  下载要走浏览器自己的保存流程（`<a download>`），不能被 fetch 吞掉。 */
  extensionZipUrl: () => "/api/extension/zip",

  actions: (id: number, includeNoise = false) =>
    request<import("./types").ActionResult>(
      `/api/traces/${id}/actions?include_noise=${includeNoise}`,
    ),

  view: (
    id: number,
    opts: {
      frameId?: string;
      seq?: number;
      actionKey?: string;
      phase?: string;
      /** `lite` 只留 i/tag/sel/text，用于"只要视口和元素数"的场景。 */
      mode?: "full" | "interactive" | "lite";
    } = {},
  ) => {
    const q = new URLSearchParams();
    if (opts.frameId) q.set("frame_id", opts.frameId);
    if (opts.seq !== undefined && opts.seq >= 0) q.set("seq", String(opts.seq));
    if (opts.actionKey) q.set("action_key", opts.actionKey);
    if (opts.phase) q.set("phase", opts.phase);
    if (opts.mode) q.set("mode", opts.mode);
    return request<import("./types").View>(`/api/traces/${id}/view?${q}`);
  },

  context: (id: number, actionKey: string) =>
    request<import("./types").ActionContext>(
      `/api/traces/${id}/context/${encodeURIComponent(actionKey)}`,
    ),

  /**
   * 截图的元信息。**不要**用图片请求本身拿元信息：`<img>` 读不了响应头，
   * 而"这一帧离动作多远"正是判断它能不能代表那一刻的依据。
   *
   * 没录屏时后端返回 404，这里翻成 `{found:false}`——"这个 trace 没有截图"
   * 是数据属性，不是请求失败，不该走 error 分支把整屏打成红色。
   */
  screenshotMeta: (
    id: number,
    opts: { actionKey?: string; phase?: string } = {},
  ): Promise<import("./types").ScreenshotMeta> => {
    const q = new URLSearchParams({ meta: "1" });
    if (opts.actionKey) q.set("action_key", opts.actionKey);
    if (opts.phase) q.set("phase", opts.phase);
    return fetch(`/api/traces/${id}/screenshot?${q}`).then(async (res) => {
      if (res.status === 404) {
        const body = (await res.json().catch(() => ({}))) as { detail?: string };
        return { found: false as const, reason: "no_screencast", detail: body.detail ?? "" };
      }
      if (!res.ok) throw new Error(`截图元信息失败 ${res.status}`);
      const meta = (await res.json()) as import("./types").ScreenshotFrame;
      return { found: true as const, ...meta };
    });
  },

  /** 截图的 URL（供 `<img src>` 直用，不经 fetch）。 */
  screenshotUrl: (id: number, opts: { actionKey?: string; phase?: string } = {}) => {
    const q = new URLSearchParams();
    if (opts.actionKey) q.set("action_key", opts.actionKey);
    if (opts.phase) q.set("phase", opts.phase);
    return `/api/traces/${id}/screenshot?${q}`;
  },

  /** 页面 HTML 的 URL（供 iframe src 直用，不经 fetch）。 */
  htmlUrl: (
    id: number,
    opts: { frameId?: string; seq?: number; actionKey?: string; phase?: string } = {},
  ) => {
    const q = new URLSearchParams();
    if (opts.frameId) q.set("frame_id", opts.frameId);
    if (opts.seq !== undefined && opts.seq >= 0) q.set("seq", String(opts.seq));
    if (opts.actionKey) q.set("action_key", opts.actionKey);
    if (opts.phase) q.set("phase", opts.phase);
    return `/api/traces/${id}/html?${q}`;
  },

  events: (id: number, opts: { callId?: string; kind?: string; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (opts.callId) q.set("call_id", opts.callId);
    if (opts.kind) q.set("kind", opts.kind);
    if (opts.limit) q.set("limit", String(opts.limit));
    return request<{ trace_id: number; items: import("./types").TraceEvent[] }>(
      `/api/traces/${id}/events?${q}`,
    );
  },

  frames: (id: number) => request<import("./types").FrameList>(`/api/traces/${id}/frames`),

  /**
   * 这份 trace 调过的全部接口请求。
   *
   * 前端**一次拿全量**（实测最多 394 条、约 200KB），筛选与计数都在本地做：
   * 输入框每敲一次就去后端翻页，换来的复杂度远大于省下的那点带宽。
   * 服务端同样支持这些参数（MCP 侧要用），两边共用一套判据。
   */
  network: (
    id: number,
    opts: { q?: string; resourceType?: string; onlyApi?: boolean; onlyErrors?: boolean; limit?: number } = {},
  ) => {
    const q = new URLSearchParams();
    if (opts.q) q.set("q", opts.q);
    if (opts.resourceType) q.set("resource_type", opts.resourceType);
    if (opts.onlyApi) q.set("only_api", "true");
    if (opts.onlyErrors) q.set("only_errors", "true");
    if (opts.limit) q.set("limit", String(opts.limit));
    return request<import("./types").NetworkList>(`/api/traces/${id}/network?${q}`);
  },

  /** 一条请求的详情。响应体由后端按需从 zip 读（默认上限 256KB）。 */
  networkDetail: (id: number, seqNo: number) =>
    request<import("./types").NetworkDetail>(`/api/traces/${id}/network/${seqNo}`),

  // -------------------------------------------------------------------------
  // DOM 页面归档
  // -------------------------------------------------------------------------

  /**
   * 把一个快照**完全物化**成独立副本。
   *
   * 幂等：同一 `(trace_key, frame_id, seq)` 永远得到同一个 `archive_key`。
   */
  archiveCreate: (id: number, body: import("./types").ArchiveCreateBody = {}) =>
    request<import("./types").ArchiveManifest>(`/api/traces/${id}/archives`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    }),

  /** 左栏 URL 目录树（节点由归档产生）。 */
  pageTree: () => request<import("./types").PageTree>("/api/pages/tree"),

  /** 选择弹框的候选：跨全部 trace，按 trace → action 分组。 */
  snapshotCandidates: () =>
    request<import("./types").SnapshotCandidates>("/api/snapshot-candidates"),

  archives: () => request<import("./types").ArchiveList>("/api/archives"),

  archive: (key: string) =>
    request<import("./types").ArchiveManifest>(`/api/archives/${key}`),

  /** 删除归档。只删归档目录，**不动**源 trace。 */
  archiveDelete: (key: string) =>
    request<{ deleted: string }>(`/api/archives/${key}`, { method: "DELETE" }),

  /** 归档静态页 URL（`<iframe src>` / 新窗口直用，不经 fetch）。 */
  archivePageUrl: (key: string) => `/api/archives/${key}/page.html`,

  /** 冻结视图，与 `/api/traces/{id}/view` 同形。 */
  archiveView: (key: string) => request<import("./types").View>(`/api/archives/${key}/view`),

  /** 归档的区域（人工标注）。没标注过返回空列表，不是 404。 */
  archiveRegions: (key: string) =>
    request<import("./types").ArchiveRegions>(`/api/archives/${key}/regions`),

  /** 保存区域。**整体替换**：没传的块 = 删掉。 */
  archiveRegionsSave: (key: string, body: import("./types").RegionsSaveBody) =>
    request<import("./types").ArchiveRegions>(`/api/archives/${key}/regions`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  /** 归档的定位（从区域里采集的元素标识）。没采集过返回空列表。 */
  archiveLocators: (key: string) =>
    request<import("./types").ArchiveLocators>(`/api/archives/${key}/locators`),

  /** 把一批元素采集进某块区域。只补事实，不删本次没传的旧定位。 */
  archiveCollect: (key: string, regionId: string, items: import("./types").CollectItem[]) =>
    request<import("./types").CollectResult>(
      `/api/archives/${key}/regions/${regionId}/collect`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items }),
      },
    ),

  /** 改一条定位的人填字段（只传要改的那几个）。 */
  archiveLocatorPatch: (key: string, id: string, body: import("./types").LocatorPatch) =>
    request<import("./types").ArchiveLocators>(`/api/archives/${key}/locators/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  archiveLocatorDelete: (key: string, id: string) =>
    request<import("./types").ArchiveLocators>(`/api/archives/${key}/locators/${id}`, {
      method: "DELETE",
    }),

  // -------------------------------------------------------------------------
  // MCP 配置面
  // -------------------------------------------------------------------------

  /** 档位 × 工具矩阵 + 鉴权状态 + 默认身份。 */
  mcpConfig: () => request<import("./types").McpConfig>("/api/mcp/config"),

  /**
   * 窗口内的调用统计。
   *
   * ★ 这是一个"会变"的资源（每次有人调工具就变），不适合长时间缓存；
   * 页面用 5 秒 staleTime，比 SSE 简单，也比手动刷新诚实。
   */
  mcpStats: (window: import("./types").McpStatsWindow = "24h") =>
    request<import("./types").McpStats>(`/api/mcp/stats?window=${window}`),

  /** 清空调用台账。返回删掉的条数。 */
  mcpClearStats: () =>
    request<{ cleared: number }>("/api/mcp/stats", { method: "DELETE" }),

  /**
   * 换一个新默认 token（旧的立刻失效）。
   *
   * 409 = token 来自环境变量，换库里的值不会生效。这不是失败，
   * 是"你改错地方了"，由调用方把 detail 原样显示给用户。
   */
  mcpRotateToken: (tierId?: string) => {
    const q = tierId ? `?tier_id=${encodeURIComponent(tierId)}` : "";
    return request<import("./types").McpDefaultIdentity>(`/api/mcp/default-token/rotate${q}`, {
      method: "POST",
    });
  },

  // -------------------------------------------------------------------------
  // 导入（三种来源）
  // -------------------------------------------------------------------------

  /** 按服务器本地路径导入（需要后端配置 TRACEVIEW_IMPORT_ROOT）。 */
  importPath: (path: string, originalName = "") =>
    request<import("./types").Trace>("/api/traces/import-path", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ path, original_name: originalName }),
    }),

  /** 按 URL 下载导入（CI / Jenkins 归档地址）。 */
  importUrl: (url: string, originalName = "") =>
    request<import("./types").Trace>("/api/traces/import-url", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ url, original_name: originalName }),
    }),
};
