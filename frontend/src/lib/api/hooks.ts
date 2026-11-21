import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "./client";

/** query key 集中在此，避免各处手写数组导致失效失效。 */
export const keys = {
  traces: () => ["traces"] as const,
  trace: (id: number) => ["trace", id] as const,
  actions: (id: number, noise: boolean) => ["actions", id, noise] as const,
  context: (id: number, actionKey: string) => ["context", id, actionKey] as const,
  view: (id: number, frameId: string, seq: number) => ["view", id, frameId, seq] as const,
  frames: (id: number) => ["frames", id] as const,
  events: (id: number, callId: string) => ["events", id, callId] as const,
  screenshot: (id: number, actionKey: string, phase: string) =>
    ["screenshot", id, actionKey, phase] as const,
  network: (id: number) => ["network", id] as const,
  networkDetail: (id: number, seqNo: number) => ["network", id, seqNo] as const,
  mcpConfig: () => ["mcp-config"] as const,
  mcpStats: (
    window: import("./types").McpStatsWindow,
    granularity: import("./types").McpStatsGranularity = "auto",
    since: number | null = null,
  ) => ["mcp-stats", window, granularity, since] as const,
  extension: () => ["extension"] as const,
  pageTree: () => ["page-tree"] as const,
  archives: () => ["archives"] as const,
  /**
   * 页面级块。
   *
   * ★ key 里必须带 `pageKey` **和** `archiveKey`：返回的是"以这份快照为视角"
   *   的投影，同一页的另一份快照是完全不同的一组框。只用 pageKey 做 key，
   *   切快照后会读到上一屏的框 —— 那是"看到的位置是错的、而且看不出来"。
   */
  pageRegions: (pageKey: string, archiveKey: string) =>
    ["page-regions", pageKey, archiveKey] as const,
  pageElements: (pageKey: string) => ["page-elements", pageKey] as const,
  /**
   * 定位失效检测。
   *
   * ★ key 里带 `archiveKey`：检测结果是"在这些条 vs **这一份快照**"的关系，
   *   换快照就是另一个问题。只用 pageKey 会让切快照后看到上一屏的检测结论 ——
   *   那比没有结论更糟（它会说"全都正常"，而其实没检查这一屏）。
   */
  pageLiveness: (pageKey: string, archiveKey: string, regionId: string) =>
    ["page-liveness", pageKey, archiveKey, regionId] as const,
  page: (pageKey: string, archiveKey: string) => ["page", pageKey, archiveKey] as const,
  /**
   * 定位候选（非正式层）。
   *
   * ★ key 里带 `archiveKey`：候选是"这一屏上这个元素的写法"，换一屏就是另一组；
   *   只带 pageKey 会让切快照后读到上一屏的候选 —— 看起来完全正常，只是全错。
   * `archiveKey` 为空是"分区索引"这个查询，与"某份快照的候选"是两件事，
   * 所以空串也进 key（而不是当成"随便一份"）。
   */
  pageCandidates: (pageKey: string, archiveKey: string) =>
    ["page-candidates", pageKey, archiveKey] as const,
  /** 跨快照对比。两侧都在 key 里：调换基准就是另一个查询。 */
  pageDiff: (pageKey: string, left: string, right: string) =>
    ["page-diff", pageKey, left, right] as const,
  snapshotCandidates: () => ["snapshot-candidates"] as const,
};

/**
 * 扩展包状态。
 *
 * `staleTime` 给长一点（5 分钟）：这个值只在**服务端升级**时才变，
 * 而它决定的是"下载按钮能不能点"，不值得每次开页面都打一次。
 */
export function useExtensionInfo() {
  return useQuery({
    queryKey: keys.extension(),
    queryFn: () => api.extensionInfo(),
    staleTime: 5 * 60_000,
    retry: false,
  });
}


export function useTraces() {
  return useQuery({ queryKey: keys.traces(), queryFn: () => api.traces() });
}

export function useTrace(id: number) {
  return useQuery({ queryKey: keys.trace(id), queryFn: () => api.trace(id), enabled: id > 0 });
}

export function useActions(id: number, includeNoise: boolean) {
  return useQuery({
    queryKey: keys.actions(id, includeNoise),
    queryFn: () => api.actions(id, includeNoise),
    enabled: id > 0,
  });
}

export function useContext(id: number, actionKey: string) {
  return useQuery({
    queryKey: keys.context(id, actionKey),
    queryFn: () => api.context(id, actionKey),
    enabled: id > 0 && actionKey !== "",
  });
}

export function useView(id: number, frameId: string, seq: number) {
  return useQuery({
    queryKey: keys.view(id, frameId, seq),
    queryFn: () => api.view(id, { frameId, seq }),
    enabled: id > 0 && frameId !== "" && seq >= 0,
  });
}

export function useFrames(id: number) {
  return useQuery({ queryKey: keys.frames(id), queryFn: () => api.frames(id), enabled: id > 0 });
}

/**
 * 全量请求清单 + 汇总。
 *
 * `staleTime` 给 5 分钟：`trace_key` 是 zip 内容的哈希，同一份 trace 的请求
 * 清单永远不会变 —— 在列表与详情之间来回点时不该重新拉 200KB。
 */
export function useNetwork(id: number) {
  return useQuery({
    queryKey: keys.network(id),
    queryFn: () => api.network(id),
    enabled: id > 0,
    staleTime: 5 * 60_000,
  });
}

/** 单条请求详情（含头与正文）。切行时才查，不预取：99% 的行不会被点开。 */
export function useNetworkDetail(id: number, seqNo: number) {
  return useQuery({
    queryKey: keys.networkDetail(id, seqNo),
    queryFn: () => api.networkDetail(id, seqNo),
    enabled: id > 0 && seqNo > 0,
    staleTime: 5 * 60_000,
  });
}

export function useEvents(id: number, callId: string) {
  return useQuery({
    queryKey: keys.events(id, callId),
    queryFn: () => api.events(id, { callId, kind: "log", limit: 200 }),
    enabled: id > 0 && callId !== "",
  });
}

/**
 * 截图元信息。
 *
 * `retry: false`：没有录屏是**数据属性**（实测 6 个真实 trace 里 3 个没开
 * screenshots），重试三次只会把界面卡在 loading 上、延迟"没有截图"这个结论。
 */
export function useScreenshotMeta(id: number, actionKey: string, phase: string, enabled: boolean) {
  return useQuery({
    queryKey: keys.screenshot(id, actionKey, phase),
    queryFn: () => api.screenshotMeta(id, { actionKey, phase }),
    enabled: id > 0 && enabled,
    retry: false,
    staleTime: 5 * 60_000,
  });
}

export function useUpload() {  const qc = useQueryClient();
  return useMutation({
    mutationFn: (file: File) => api.upload(file),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.traces() }),
  });
}

/**
 * MCP 配置：档位矩阵 + 鉴权状态 + 默认身份。
 *
 * `staleTime` 给 30 秒：这张表会被人为改库，页面刷新时应当看到新值，
 * 但连续切页签不该每次都打一遍。
 */
export function useMcpConfig() {
  return useQuery({
    queryKey: keys.mcpConfig(),
    queryFn: () => api.mcpConfig(),
    staleTime: 30_000,
  });
}

/** 换默认 token。成功后立刻刷配置（新 token 要马上显示）。 */
export function useRotateMcpToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (tierId?: string) => api.mcpRotateToken(tierId),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.mcpConfig() }),
  });
}

/**
 * 调用统计。
 *
 * `staleTime` 5 秒 + `refetchInterval` 15 秒：这是一个会持续变化的资源
 * （每有人调工具就变），但不是实时监控——15 秒对"看趋势"足够，
 * 又不会让一个没人看的页面一直打后端。
 *
 * ★ `granularity` / `since` 都进 query key：它们改变的是**同一份数据的
 * 另一种切法**，不进 key 会让切"按天/按月"后读到上一档的序列，
 * 图上看起来正常、实际是错的。
 */
export function useMcpStats(
  window: import("./types").McpStatsWindow,
  enabled = true,
  granularity: import("./types").McpStatsGranularity = "auto",
  since: number | null = null,
  until: number | null = null,
) {
  return useQuery({
    queryKey: keys.mcpStats(window, granularity, since),
    queryFn: () => api.mcpStats(window, { granularity, since: since ?? undefined, until: until ?? undefined }),
    enabled,
    staleTime: 5_000,
    refetchInterval: 15_000,
  });
}

/** 清空统计。成功后刷所有窗口。 */
export function useClearMcpStats() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.mcpClearStats(),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["mcp-stats"] }),
  });
}

/**
 * 单方法耗时样本。
 *
 * ★ 与 `useMcpStats` 分开取：`/stats` 里的 `recent` 只有 30 条跨工具记录，
 * 用它筛单个工具会得到"6 次"而表格说"12 次"——同一个数两个值。
 *
 * `enabled` 由调用方给（没选中方法就不该打这个端点）。
 */
export function useMcpToolSamples(
  tool: string | null,
  window: import("./types").McpStatsWindow,
  since: number | null,
  until: number | null,
) {
  return useQuery({
    queryKey: ["mcp-samples", tool, window, since],
    queryFn: () =>
      api.mcpToolSamples(tool as string, window, {
        since: since ?? undefined,
        until: until ?? undefined,
      }),
    enabled: Boolean(tool),
    staleTime: 5_000,
    refetchInterval: 15_000,
  });
}

/** 按服务器本地路径导入。成功后刷 trace 列表。 */
export function useImportPath() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { path: string; originalName?: string }) =>
      api.importPath(v.path, v.originalName ?? ""),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.traces() }),
  });
}

/** 按 URL 导入。成功后刷 trace 列表。 */
export function useImportUrl() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { url: string; originalName?: string }) =>
      api.importUrl(v.url, v.originalName ?? ""),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.traces() }),
  });
}

export function useDeleteTrace() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.remove(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.traces() }),
  });
}

/**
 * 重解析（`trace_id` 不变）。
 *
 * 成功后要失效**这个 trace 的全部派生缓存**：actions / context / view /
 * frames / network 都来自刚被重写的表。只刷列表会让界面继续显示旧数据 ——
 * 那正是"修好了但看着没变"。
 */
export function useReparse() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.reparse(id),
    onSuccess: (_data, id) => {
      void qc.invalidateQueries({ queryKey: keys.traces() });
      void qc.invalidateQueries({ queryKey: keys.trace(id) });
      void qc.invalidateQueries({ queryKey: keys.actions(id, false) });
      void qc.invalidateQueries({ queryKey: keys.actions(id, true) });
      void qc.invalidateQueries({ queryKey: keys.frames(id) });
      void qc.invalidateQueries({ queryKey: keys.network(id) });
      // context / view / screenshot 的 key 带 action_key 与 phase，
      // 逐条失效不现实；按前缀整体失效。
      void qc.invalidateQueries({ queryKey: ["context", id] });
      void qc.invalidateQueries({ queryKey: ["view", id] });
      void qc.invalidateQueries({ queryKey: ["screenshot", id] });
    },
  });
}

// ---------------------------------------------------------------------------
// DOM 页面归档
// ---------------------------------------------------------------------------

/**
 * 左栏 URL 目录树。
 *
 * `staleTime` 不长：归档/删除都是本页发起的显式动作，树必须立刻反映它们。
 * 但仍然缓存 —— 在树节点之间来回点时不该反复扫归档目录。
 */
export function usePageTree() {
  return useQuery({
    queryKey: keys.pageTree(),
    queryFn: () => api.pageTree(),
    staleTime: 5_000,
  });
}

/** 归档列表（扁平，用于交叉引用；树用 `usePageTree`）。 */
export function useArchives() {
  return useQuery({
    queryKey: keys.archives(),
    queryFn: () => api.archives(),
    staleTime: 5_000,
  });
}

/**
 * 选择弹框的候选快照。
 *
 * 只在弹框打开时才拉（`enabled`）：跨全部 trace 的候选在 trace 多时并不小，
 * 而绝大多数时间用户并不在选快照。
 */
export function useSnapshotCandidates(enabled: boolean) {
  return useQuery({
    queryKey: keys.snapshotCandidates(),
    queryFn: () => api.snapshotCandidates(),
    enabled,
    staleTime: 10_000,
  });
}

/** 物化当前快照。成功后同时失效树与列表。 */
export function useCreateArchive() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: number; body: import("./types").ArchiveCreateBody }) =>
      api.archiveCreate(v.id, v.body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.pageTree() });
      void qc.invalidateQueries({ queryKey: keys.archives() });
    },
  });
}

export function useDeleteArchive() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (key: string) => api.archiveDelete(key),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.pageTree() });
      void qc.invalidateQueries({ queryKey: keys.archives() });
    },
  });
}

/**
 * 一页的块，**以某一份快照为视角**。
 *
 * `staleTime` 给 0：标注保存后必须立刻看到新结果，而这个请求只有几 KB。
 *
 * ★ 返回里的 `view` 才是能拿来画框的那份（每块的 `box` 可能为 null =
 *   这块在这一屏没标注过）。真身 `regions` 只在保存时用来带全集。
 */
export function usePageRegions(pageKey: string, archiveKey: string) {
  return useQuery({
    queryKey: keys.pageRegions(pageKey, archiveKey),
    queryFn: () => api.pageRegions(pageKey, archiveKey),
    enabled: pageKey !== "" && archiveKey !== "",
    staleTime: 0,
  });
}

/**
 * 保存块集合（整体替换块集合、几何只 upsert 本次快照）。
 *
 * 成功后要失效**两处**：本快照视角（含新框）与左栏树（徽章读的是计数）。
 */
export function useSavePageRegions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { pageKey: string; body: import("./types").PageRegionsSaveBody }) =>
      api.pageRegionsSave(v.pageKey, v.body),
    onSuccess: (data, v) => {
      // ★ 先写缓存再失效：保存是整体替换，如果下一次标注用的是失效前的旧列表，
      //   刚存进去的块会被当成"没传"删掉。写缓存让下一次点击立刻看到新事实。
      qc.setQueryData(keys.pageRegions(v.pageKey, v.body.archive_key), data);
      void qc.invalidateQueries({ queryKey: keys.pageRegions(v.pageKey, v.body.archive_key) });
      void qc.invalidateQueries({ queryKey: keys.pageTree() });
      void qc.invalidateQueries({ queryKey: keys.archives() });
    },
  });
}

/**
 * 同一页面两份快照的块级对比。
 *
 * `enabled` 要求两侧都非空**且不同**：同一份快照跟自己比，后端会 422，
 * 而界面上那只是"你还没选另一屏"，不该显示成错误。
 */
export function usePageDiff(pageKey: string, left: string, right: string) {
  return useQuery({
    queryKey: keys.pageDiff(pageKey, left, right),
    queryFn: () => api.pageDiff(pageKey, left, right),
    enabled: pageKey !== "" && left !== "" && right !== "" && left !== right,
    staleTime: 0,
  });
}

/** 这一页的全部标注。`staleTime` 0：采集/改名/删除后必须立刻看到。 */
export function usePageElements(pageKey: string) {
  return useQuery({
    queryKey: keys.pageElements(pageKey),
    queryFn: () => api.pageElements(pageKey),
    enabled: pageKey !== "",
    staleTime: 0,
  });
}

/** 采集一批元素进某块区域（不改动已有的人填字段）。 */
export function useCollectElements() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: {
      pageKey: string;
      regionId: string;
      items: import("./types").CollectItem[];
      archiveKey: string;
    }) => api.pageCollect(v.pageKey, v.regionId, v.items, v.archiveKey),
    onSuccess: (data, v) => {
      // 先写缓存：采集是"补事实"，写回比重新拉一次更快也更稳
      qc.setQueryData(keys.pageElements(v.pageKey), {
        page_key: data.page_key,
        locators_version: data.locators_version,
        saved_at: data.saved_at,
        locators: data.locators,
      });
      void qc.invalidateQueries({ queryKey: keys.pageElements(v.pageKey) });
      void qc.invalidateQueries({ queryKey: keys.pageTree() });
    },
  });
}

/**
 * 定位失效检测：这一页（或**这一块**）的已保存定位在**某份快照**上还指得准吗。
 *
 * `enabled` 由调用方控制 —— 检测要读一整份 DOM（实测 6.5 MB / 103 ms
 * 建树 + 49 ms 检测 75 条），不该在每次切块时都自动跑。
 *
 * ★ `staleTime` 给 30s：检测结论不会因为改个名字就变，重新拉一次是白花
 *   一次建树。而 `archiveKey` 一换 key 就变，切快照必然重查。
 * ★ `regionId` 进 key：块与块是不同的问题，缓存串了就会把 A 块的结论挂在
 *   B 块的面板上 —— 而两块的条数通常不同，表现出来的就是"数字对不上"。
 */
export function usePageLiveness(
  pageKey: string,
  archiveKey: string,
  enabled = true,
  regionId = "",
) {
  return useQuery({
    queryKey: keys.pageLiveness(pageKey, archiveKey, regionId),
    queryFn: () => api.pageLiveness(pageKey, archiveKey, regionId),
    enabled: enabled && pageKey !== "",
    staleTime: 30_000,
  });
}

/** 给没有指纹的历史标注补算指纹（默认 dryRun，只算不写）。 */
export function useBackfillFingerprints() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { pageKey: string; archiveKey?: string; dryRun?: boolean }) =>
      api.pageBackfillFingerprints(v.pageKey, v.archiveKey ?? "", v.dryRun ?? true),
    onSuccess: (_data, v) => {
      // 补完指纹后，检测结论会变（unsupported → ok/mismatch），必须重拉。
      // ★ 不能用 setQueryData 塞一个新结论：那是猜的。让后端重新算。
      void qc.invalidateQueries({ queryKey: ["page-liveness", v.pageKey] });
      void qc.invalidateQueries({ queryKey: keys.pageElements(v.pageKey) });
    },
  });
}

/**
 * 上报一批定位候选（采集成功后调用）。
 *
 * ★ **不失效任何缓存**：候选只有 MCP 侧的 `get_locator_candidates` 在读，
 *   本界面不消费它（已保存行的候选仍是按当前快照现算的 `savedCandidates`）。
 *   为一个没人看的缓存去 invalidate `pageElements` 会让每次保存多打一次
 *   几 KB 的请求，而结果没有使用者。
 *
 * ★ **失败不重试**：后端在没有落盘数据时会复算兜底，所以"这次上报丢了"
 *   不是数据丢失，只是"下次读要走复算"。重试会在网络抖动时给保存路径拖尾。
 */
export function usePutCandidates() {
  return useMutation({
    mutationFn: (v: {
      pageKey: string;
      body: import("./types").CandidatesPutBody;
    }) => api.pageCandidatesPut(v.pageKey, v.body),
  });
}

/**
 * 读某份快照的定位候选（分区索引 / 完整分区）。
 *
 * `staleTime` 给 5 秒（与 `useAiSuggestions` 同一口径）：候选只在采集上报后变，
 * 而那个动作自己就在写。给 0 会让每次切块都重拉一遍几十 KB 的 JSON。
 */
export function usePageCandidates(pageKey: string, archiveKey = "") {
  return useQuery({
    queryKey: keys.pageCandidates(pageKey, archiveKey),
    queryFn: () => api.pageCandidates(pageKey, archiveKey),
    enabled: pageKey !== "",
    staleTime: 5_000,
  });
}

/** 改一条标注（name/desc/note/enabled）。 */
export function usePatchElement() {  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { pageKey: string; id: string; body: import("./types").ElementPatch }) =>
      api.pageElementPatch(v.pageKey, v.id, v.body),
    onSuccess: (data, v) => {
      qc.setQueryData(keys.pageElements(v.pageKey), data);
    },
  });
}

export function useDeleteElement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { pageKey: string; id: string }) => api.pageElementDelete(v.pageKey, v.id),
    onSuccess: (data, v) => {
      qc.setQueryData(keys.pageElements(v.pageKey), data);
      void qc.invalidateQueries({ queryKey: keys.pageTree() });
    },
  });
}

// ---------------------------------------------------------------------------
// AI 定位候选（`/api/ai/*`）
// ---------------------------------------------------------------------------

/**
 * AI 候选的 query key。
 *
 * ★ 与既有 `keys` 分开成一个小命名空间：这批 key 要用**前缀失效**
 *   （`["ai-suggestions", pageKey]`），混进 `keys` 里没有好处。
 * ★ `archiveKey` 必须进 key：候选按 `archive_key:region_id` 分区落盘，
 *   换一屏就是另一组候选。只带 pageKey 会让切快照后看到上一屏的候选 ——
 *   而那看起来完全正常，只是全错。
 */
export const aiKeys = {
  suggestions: (pageKey: string, archiveKey = "") =>
    ["ai-suggestions", pageKey, archiveKey] as const,
  /** 前缀：失效这一页的**所有**快照候选。 */
  suggestionsPrefix: (pageKey: string) => ["ai-suggestions", pageKey] as const,
  config: () => ["ai-config"] as const,
};

/**
 * 这一页/这一屏的 AI 候选。
 *
 * `staleTime` 给 5 秒（而不是 0）：候选只在"点了 AI 生成"之后变，而那个动作
 * 自己会失效缓存。给 0 会让每次切块都重拉一遍几 KB 的 JSON。
 *
 * ★ `partition` 为 `null` 是**正常状态**（这一屏还没分析过），调用方要显示成
 *   "还没有 AI 候选"，不是"加载失败"。
 */
export function useAiSuggestions(pageKey: string, archiveKey = "") {
  return useQuery({
    queryKey: aiKeys.suggestions(pageKey, archiveKey),
    queryFn: () => api.aiSuggestions(pageKey, archiveKey),
    enabled: pageKey !== "" && archiveKey !== "",
    staleTime: 5_000,
  });
}

/**
 * AI 配置状态（判按钮开关）。
 *
 * ★ `retry: false` + `staleTime` 60s：这个值只在人去设置里改配置时才变，
 *   而它决定的是"按钮能不能点"，不值得反复打。
 * ★ 端点永不 503，所以失败=真的后端不可用，不重试更诚实。
 */
export function useAiConfig() {
  return useQuery({
    queryKey: aiKeys.config(),
    queryFn: () => api.aiConfig(),
    staleTime: 60_000,
    retry: false,
  });
}

/**
 * 层级① 生成。
 *
 * 成功后失效**两类**缓存：
 *   ① `ai-suggestions` 前缀（按页）—— 新候选要立刻在列表/详情里出现；
 *   ② `pageElements` —— 生成流程可能带回 `from_ai` 的采纳信息，元素列表的
 *      派生视图要重算（见 `AiSuggestButton` 的说明）。
 *
 * ★ 不做 `setQueryData`：生成返回的是"这一次"的响应，而读取侧要的是
 *   **该归档所有分区聚合后**的一份。直接把响应塞进缓存会让 `partition_keys`
 *   与实际落盘不一致 —— 那是一个只有刷新后才自愈的谎。
 */
export function useAiSuggestRegion() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: import("./types").AiSuggestRegionBody) => api.aiSuggestRegion(body),
    onSuccess: (_data, body) => {
      void qc.invalidateQueries({ queryKey: aiKeys.suggestionsPrefix(body.page_key) });
      void qc.invalidateQueries({ queryKey: keys.pageElements(body.page_key) });
    },
  });
}

/** 丢弃某一屏/某条 AI 候选。失败必须让调用方看见，不静默吞。 */
export function useAiDiscardSuggestions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: import("./types").AiDiscardBody) => api.aiDiscardSuggestions(body),
    onSuccess: (_data, body) => {
      void qc.invalidateQueries({ queryKey: aiKeys.suggestionsPrefix(body.page_key) });
    },
  });
}
