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

/**
 * AI 生成的超时。
 *
 * ★ 为什么不直接把 `TIMEOUT_MS` 调大：那个值是所有 GET 的默认值，调大会让
 *   每一个失败的网络请求都拖 10 分钟才报错。只有这一个端点是"慢但正常"的
 *   —— 服务端串行跑批，`MAX_ELEMENTS=300` / 批 30 / 最多 4 轮，打满可能
 *   好几分钟。所以按请求单独给。
 */
const AI_SUGGEST_TIMEOUT_MS = 10 * 60_000;

/** `request()` 的 init：在标准 `RequestInit` 之外允许逐请求指定超时。 */
type RequestInitEx = RequestInit & {
  /** 毫秒。缺省用 `TIMEOUT_MS`。 */
  timeoutMs?: number;
};

/**
 * 把后端 `regions` 响应里的 `range` 映射成前端的 `box`。
 *
 * ★ 只有这一处转换。线上契约沿用 `range`（它和存储里的 `boxes[archive_key]`
 *   是同一个东西，MCP 与文档也都这么叫），前端内部统一叫 `box`
 *   —— 因为在这个界面里它始终是"一块的框"，而 `range` 在中文语境下会被
 *   读成"范围/区间"，和 `box` 想表达的不是一回事。两套名字各自在自己的边界内
 *   一致，跨界只在这一行发生。
 */
/**
 * 线上的一块（`range` 是 `boxes[archive_key]` 的原样）。
 *
 * ★ 契约沿用 `range`（存储、MCP、文档都用这个名字），前端内部统一叫 `box`。
 *   转换只在这里发生一次，别在组件里再写一遍 —— 半 `range` 半 `box` 的
 *   代码最后一定会有一处读错字段，而它的表现是"框画在 0,0"。
 */
type WireMember = {
  sel: string;
  tag: string;
  range?: import("./types").RegionBox | null;
};

type WireRegion = {
  id: string;
  name: string;
  kind: import("./types").RegionKind;
  signature: string;
  sel: string;
  range?: import("./types").RegionBox | null;
  archives?: string[];
  members?: WireMember[];
  shot?: string;
  why?: string;
};

/** 线上的一块 → 前端的一块。 */
function mapScoped(r: WireRegion): import("./types").ScopedRegion {
  const { range, members, ...rest } = r;
  const mapped: import("./types").ScopedRegion = {
    ...rest,
    // 后端总会给 `archives`（哪些快照有这块的几何）；缺了就当"只有这一屏"
    archives: rest.archives ?? [],
    box: range ?? null,
  };
  if (members) {
    mapped.members = members.map((m) => ({
      sel: m.sel,
      tag: m.tag,
      // 成员框同样是按快照分的：这一屏没量过 → null，不拿区域框冒充
      box: m.range ?? null,
    }));
  }
  return mapped;
}

/** 把 `regions` 响应里的 `view` 就地换成前端形状。 */
function normalizeRegions(data: import("./types").PageRegions): import("./types").PageRegions {
  const view = data.view as unknown as WireRegion[] | undefined;
  return view ? { ...data, view: view.map(mapScoped) } : data;
}

async function request<T>(path: string, init?: RequestInitEx): Promise<T> {
  const { timeoutMs = TIMEOUT_MS, ...rest } = init ?? {};
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res: Response;
  try {
    res = await fetch(path, { ...rest, signal: controller.signal });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") {
      throw new ApiError(0, "timeout", `请求超时（${timeoutMs}ms）：${path}`);
    }
    throw new ApiError(0, "network", `无法连接后端：${path}`);
  } finally {
    clearTimeout(timer);
  }

  if (!res.ok) {
    let code = `http_${res.status}`;
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { error?: string; detail?: unknown };
      if (body.error) code = body.error;
      /*
        ★ `detail` 不一定是字符串：FastAPI 的 422 校验错误给的是
          `[{loc:[...], msg:"..."}]`（数组）。直接塞进 `ApiError.message`
          之后，上层 `String(e)` 会把它拍成 `[object Object]` ——
          实测就是这么把"少了 content-type header"这个真因藏了半小时的。
        所以这里**统一拍平成一句人能读的话**。
      */
      if (typeof body.detail === "string") {
        detail = body.detail;
      } else if (Array.isArray(body.detail)) {
        detail = body.detail
          .map((d) => {
            const item = d as { loc?: unknown[]; msg?: string };
            const where = Array.isArray(item.loc) ? item.loc.join(".") : "";
            return where ? `${where}: ${item.msg ?? ""}` : (item.msg ?? "");
          })
          .filter(Boolean)
          .join("；");
      } else if (body.detail != null) {
        detail = JSON.stringify(body.detail);
      }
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

  // -------------------------------------------------------------------------
  // URL 级页面（块与标注属于 URL，不属于某一份快照）
  // -------------------------------------------------------------------------
  //
  // ★ 这里**没有** `archiveRegions` / `archiveLocators` 一类的调用：那批端点
  //   是归档级旧契约的适配器（现在还在，是为了别把没改完的界面打坏）。
  //   新代码一律走页面级 —— 归档级拿不到"这块在这份快照没标注过"这个状态，
  //   会把块数少列，那是一个会显示的谎。

  /**
   * 一个 URL 的完整画像：url（不含 host）/ DOM / 切块（含名称 + 本屏范围）/
   * 每块可读取的截图地址。
   *
   * `archive_key` 留空 = 取该页最新归档。
   */
  page: async (
    pageKey: string,
    opts: { archiveKey?: string; includeDom?: "none" | "outline" | "elements"; elementsLimit?: number } = {},
  ) => {
    const q = new URLSearchParams();
    if (opts.archiveKey) q.set("archive_key", opts.archiveKey);
    if (opts.includeDom) q.set("include_dom", opts.includeDom);
    if (opts.elementsLimit != null) q.set("elements_limit", String(opts.elementsLimit));
    const body = await request<import("./types").PageDetail>(`/api/pages/${pageKey}?${q}`);
    // 明细里的 `regions[]` 与 `/regions` 的 `view` 是同一个形状、同一个映射
    return {
      ...body,
      regions: (body.regions as unknown as WireRegion[]).map(mapScoped),
    };
  },

  /**
   * 块的**真身**（页面级，含每块的 `boxes`）。
   *
   * 带 `archive_key` 时额外返回 `view`：以该快照为视角的投影（本屏的框可能
   * 是 null）。界面绘制只认 `view`，真身不要直接拿去画框 —— 真身里没有
   * "当前框"这个概念。
   *
   * ★ 线上字段叫 `range`（存储里是 `boxes[archive_key]` 的原样，文档与 MCP
   *   也用这个名字），前端统一改叫 `box`：这里就做一次映射，别让组件里
   *   一半 `range` 一半 `box`。**别在组件里再写一遍这个转换**。
   */
  pageRegions: async (pageKey: string, archiveKey = "") =>
    normalizeRegions(
      await request<import("./types").PageRegions>(
        `/api/pages/${pageKey}/regions${archiveKey ? `?archive_key=${encodeURIComponent(archiveKey)}` : ""}`,
      ),
    ),

  /**
   * 保存块集合。**整体替换块集合**，几何只 upsert 本次 `archive_key` 那一份。
   *
   * 返回体带 `removed_regions` / `orphaned_elements`：删除是整体替换的副作用，
   * 必须显示出来，否则"我只是改了个名字"会悄悄删掉块并改变几十条标注的归属。
   */
  pageRegionsSave: async (pageKey: string, body: import("./types").PageRegionsSaveBody) =>
    normalizeRegions(
      await request<
        import("./types").PageRegions & { removed_regions: string[]; orphaned_elements: number }
      >(`/api/pages/${pageKey}/regions`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
    ),

  /**
   * 这个页面的**全部标注**（页面级真身，跨全部快照共用一份）。
   *
   * ★ 这是"一个 URL 有哪些标注"，不是"某块区域有哪些元素"。块只是容器：
   *   按块看就在调用方按 `region_id` 过滤 —— 那正是容器语义，不需要第二套
   *   数据来源。失去容器的标注（`region_id === ""`）也在这里，它们不能消失。
   */
  pageElements: (pageKey: string) =>
    request<import("./types").PageElements>(`/api/pages/${pageKey}/elements`),

  /**
   * 这一页的已保存定位在**某份快照**上还指得准吗。
   *
   * `archiveKey` 空 = 用这一页最新的归档。
   *
   * ★ 这是 ③ 的**检测**一步：只说"哪几条坏了、坏在哪"，不改任何东西。
   *   自动修复被刻意排除：位置类相似度在页面位移 400px 后只剩 40/75 能配对，
   *   一个会说谎的自动修复比不修更糟 —— 它会静默把资产指向错元素。
   */
  pageLiveness: (pageKey: string, archiveKey = "", regionId = "") => {
    const q = new URLSearchParams();
    if (archiveKey) q.set("archive_key", archiveKey);
    // ★ 传了就只查这块：面板是块尺度的，结论也必须是块尺度的
    if (regionId) q.set("region_id", regionId);
    const qs = q.toString();
    return request<import("./types").PageLiveness>(
      `/api/pages/${pageKey}/liveness` + (qs ? `?${qs}` : ""),
    );
  },

  /** 给没有指纹的历史标注补算指纹。`dryRun` 默认 true —— 它会写盘。 */
  pageBackfillFingerprints: (pageKey: string, archiveKey = "", dryRun = true) =>
    request<import("./types").BackfillResult>(`/api/pages/${pageKey}/fingerprints/backfill`, {
      method: "POST",
      // ★ 这个 header 不能省：`request` 只是透传 init，不替我们补 content-type。
      //   少了它 FastAPI 把 body 当表单而不是 JSON，返回 422 ——
      //   而前端把 detail（一个对象）拍平成 `[object Object]`，
      //   界面上只看到"补算失败"，完全看不出是少了 header。
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ archive_key: archiveKey, dry_run: dryRun }),
    }),

  /**
   * 把一批元素采集进某块区域。只补事实，不删本次没传的旧标注。
   *
   * `archiveKey` = 这批几何来自哪份快照（决定 `observed_in`，进而决定
   * `page_box` 能不能算）。
   */
  pageCollect: (
    pageKey: string,
    regionId: string,
    items: import("./types").CollectItem[],
    archiveKey = "",
  ) =>
    request<import("./types").CollectResult>(
      `/api/pages/${pageKey}/regions/${regionId}/elements`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items, archive_key: archiveKey }),
      },
    ),

  /**
   * 整页采集（**不归属任何块**）。
   *
   * ★ 为什么不复用 `pageCollect` 并把 `regionId` 传空串：那条路由的
   *   `region_id` 在 **URL 里**（`/regions/{region_id}/elements`），
   *   传空串会拼成 `/regions//elements` —— 非法路径，实际会 404 而不是"整页"。
   *   路径形态决定了这两种语义必须分开。
   * ★ 落盘的 `region_id` 仍是空串，与 `orphan_regions` 清空后的状态同形，
   *   所以读侧不需要新增分支。
   */
  pageCollectWhole: (
    pageKey: string,
    items: import("./types").CollectItem[],
    archiveKey = "",
  ) =>
    request<import("./types").CollectResult>(
      `/api/pages/${pageKey}/elements/collect-all`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items, archive_key: archiveKey }),
      },
    ),

  /**
   * 上报一批定位候选（**非正式层**，采集成功后调用）。
   *
   * ★ 它**不会**碰 `locators.json`：候选是"这个元素还有哪些写法"，与"已保存的
   *   那条定位"是两层数据（后端 `services_candidates_store` 模块头写明理由）。
   * ★ 调用方**必须**容忍它失败：`locators.json` 在这一步之前已经写成功了，
   *   为了一次附加上报把"保存失败"显示给用户是错的（`Pages.tsx` 那边只 warn）。
   *   后端也有兜底：没有落过盘的归档，读侧会在冻结视图上复算。
   */
  pageCandidatesPut: (pageKey: string, body: import("./types").CandidatesPutBody) =>
    request<import("./types").CandidatesPutResult>(`/api/pages/${pageKey}/candidates`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  /**
   * 读某份快照的定位候选。
   *
   * `archiveKey` 留空 = 只拿分区索引（哪些快照有候选），**不猜最新归档** ——
   * 候选是"这一屏上这个元素的写法"，猜一个会拿到与所问快照无关的一批。
   */
  pageCandidates: (pageKey: string, archiveKey = "") => {
    const q = archiveKey ? `?archive_key=${encodeURIComponent(archiveKey)}` : "";
    return request<
      import("./types").CandidatesPartition & { partitions?: unknown[] }
    >(`/api/pages/${pageKey}/candidates${q}`);
  },

  /** 改一条标注的人填字段（只传要改的那几个）。 */
  pageElementPatch: (pageKey: string, id: string, body: import("./types").ElementPatch) =>
    request<import("./types").PageElements>(`/api/pages/${pageKey}/elements/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  pageElementDelete: (pageKey: string, id: string) =>
    request<import("./types").PageElements>(`/api/pages/${pageKey}/elements/${id}`, {
      method: "DELETE",
    }),

  /** 切块截图地址（直接当 `<img src>` 用，不经 fetch）。 */
  regionShotUrl: (pageKey: string, regionId: string, archiveKey: string) =>
    `/api/pages/${pageKey}/regions/${regionId}/shot?archive_key=${encodeURIComponent(archiveKey)}`,

  /**
   * 同一页面两份快照的**块级**对比。`left` 是基准（之前），`right` 是现在。
   *
   * 两个都必填：给默认值就意味着替调用方猜"谁是基准"，而看反了不会报错，
   * 只会得到 delta 符号全错的相反结论。
   */
  pageDiff: (pageKey: string, left: string, right: string) =>
    request<import("./types").PageDiff>(
      `/api/pages/${pageKey}/diff?left=${encodeURIComponent(left)}&right=${encodeURIComponent(right)}`,
    ),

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
   *
   * `granularity` 不传 = `auto`（后端按窗口挑固定桶宽），与旧版逐字段一致。
   * `since` 给了就覆盖 `window`，后端回填 `window="custom"`。
   */
  mcpStats: (
    window: import("./types").McpStatsWindow = "24h",
    opts: {
      granularity?: import("./types").McpStatsGranularity;
      /** epoch 秒。 */
      since?: number;
      /** epoch 秒。 */
      until?: number;
    } = {},
  ) => {
    const q = new URLSearchParams({ window });
    if (opts.granularity && opts.granularity !== "auto") {
      q.set("granularity", opts.granularity);
    }
    if (opts.since !== undefined) {
      q.set("since", String(Math.floor(opts.since)));
      q.set("until", String(Math.floor(opts.until ?? Math.floor(Date.now() / 1000))));
    }
    return request<import("./types").McpStats>(`/api/mcp/stats?${q.toString()}`);
  },

  /** 清空调用台账。返回删掉的条数。 */
  mcpClearStats: () =>
    request<{ cleared: number }>("/api/mcp/stats", { method: "DELETE" }),

  /**
   * 某个工具的**全部**耗时样本（单方法耗时图用）。
   *
   * ★ 不能从 `mcpStats().recent` 里筛：那是最新 30 条**跨工具**记录，
   * 筛出单个工具往往只剩几条，界面上就会出现"6 次调用"而明细表说"12 次"。
   */
  mcpToolSamples: (
    tool: string,
    window: import("./types").McpStatsWindow = "24h",
    opts: { since?: number; until?: number } = {},
  ) => {
    const q = new URLSearchParams({ tool, window });
    if (opts.since !== undefined) {
      q.set("since", String(Math.floor(opts.since)));
      q.set("until", String(Math.floor(opts.until ?? Math.floor(Date.now() / 1000))));
    }
    return request<import("./types").McpToolSamples>(`/api/mcp/stats/samples?${q.toString()}`);
  },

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

  // -------------------------------------------------------------------------
  // AI 定位候选（`/api/ai/*`）
  // -------------------------------------------------------------------------
  //
  // ★ 这四个端点的错误形状是**展平到顶层**的 `{error, detail}`（见
  //   `routes_ai.ai_error_handler`），而上面的 `request()` 已经按这个形状
  //   解析并填进 `ApiError.code` —— 所以前端按机器码分支就够，不用再猜文本。
  //
  // ★ `POST /api/ai/suggest/region` 可能跑满 4 轮 × N 批（服务端串行），
  //   远超 `request()` 的 30s 超时。所以这里**单独传一个更长的超时**，
  //   而不是把全局 `TIMEOUT_MS` 调大（那会让所有 GET 都变迟钝）。

  /**
   * 层级①：块内生成。
   *
   * 服务端串行跑批（§9「批间并发=串行」），`routes_ai.MAX_ELEMENTS = 300`，
   * 单批 30 条、最多 4 轮 —— 一次请求打满可能好几分钟。
   */
  aiSuggestRegion: (body: import("./types").AiSuggestRegionBody) =>
    request<import("./types").AiSuggestResponse>("/api/ai/suggest/region", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      // ★ 由调用方在 signal 上另外收口；这里的数字只是"别按 30s 掐断"
      timeoutMs: AI_SUGGEST_TIMEOUT_MS,
    }),

  /**
   * 读 AI 候选。
   *
   * 给 `archiveKey`：返回该归档**所有 region 分区聚合后**的一份
   * （`partition` 为 `null` = 这一屏还没分析过，不是错误）。
   * 不给：返回分区索引（每行一条元数据，不含 items 全文）。
   */
  aiSuggestions: (pageKey: string, archiveKey = "") => {
    const q = new URLSearchParams({ page_key: pageKey });
    if (archiveKey) q.set("archive_key", archiveKey);
    return request<import("./types").AiSuggestionsResponse>(
      `/api/ai/suggestions?${q.toString()}`,
    );
  },

  /**
   * 丢弃 AI 候选。
   *
   * ★ 返回体必须看 `removed` / `cleared`：静默的成功会让人以为删掉了，
   *   而聚合视图里那条候选仍然可见（跨分区删，见 `store.drop_item`）。
   */
  aiDiscardSuggestions: (body: import("./types").AiDiscardBody) =>
    request<import("./types").AiDiscardResponse>("/api/ai/suggestions", {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  /**
   * 配置状态（**永不 503**，关闭状态本身就是要给前端看的信息）。
   *
   * 前端用它判按钮开关：`available === false` 时把 `reason` 原样显示。
   */
  aiConfig: () => request<import("./types").AiConfig>("/api/ai/config"),
};
