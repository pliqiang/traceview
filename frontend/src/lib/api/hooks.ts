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
  mcpStats: (window: import("./types").McpStatsWindow) => ["mcp-stats", window] as const,
  extension: () => ["extension"] as const,
  pageTree: () => ["page-tree"] as const,
  archives: () => ["archives"] as const,
  archiveRegions: (key: string) => ["archive-regions", key] as const,
  archiveLocators: (key: string) => ["archive-locators", key] as const,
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
 */
export function useMcpStats(window: import("./types").McpStatsWindow, enabled = true) {
  return useQuery({
    queryKey: keys.mcpStats(window),
    queryFn: () => api.mcpStats(window),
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
 * 归档的区域。
 *
 * `staleTime` 给 0：标注保存后必须立刻看到新结果，而这个请求只有几 KB。
 */
export function useArchiveRegions(key: string) {
  return useQuery({
    queryKey: keys.archiveRegions(key),
    queryFn: () => api.archiveRegions(key),
    enabled: key !== "",
    staleTime: 0,
  });
}

/** 保存区域（整体替换）。成功后刷区域 + 树（树上的徽章读 manifest 的计数）。 */
export function useSaveArchiveRegions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { key: string; body: import("./types").RegionsSaveBody }) =>
      api.archiveRegionsSave(v.key, v.body),
    onSuccess: (data, v) => {
      // ★ 先写缓存再失效：保存是整体替换，如果下一次标注用的是失效前的旧列表，
      //   刚存进去的块会被当成"没传"删掉。写缓存让下一次点击立刻看到新事实。
      qc.setQueryData(keys.archiveRegions(v.key), data);
      void qc.invalidateQueries({ queryKey: keys.archiveRegions(v.key) });
      void qc.invalidateQueries({ queryKey: keys.pageTree() });
      void qc.invalidateQueries({ queryKey: keys.archives() });
    },
  });
}

/** 归档的定位列表。`staleTime` 给 0：采集/改名后必须立刻看到。 */
export function useArchiveLocators(key: string) {
  return useQuery({
    queryKey: keys.archiveLocators(key),
    queryFn: () => api.archiveLocators(key),
    enabled: key !== "",
    staleTime: 0,
  });
}

/** 采集一批元素进某块区域（不改动已有的人填字段）。 */
export function useCollectLocators() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { key: string; regionId: string; items: import("./types").CollectItem[] }) =>
      api.archiveCollect(v.key, v.regionId, v.items),
    onSuccess: (data, v) => {
      // 先写缓存：采集是"补事实"，写回比重新拉一次更快也更稳
      qc.setQueryData(keys.archiveLocators(v.key), {
        archive_key: data.archive_key,
        locators_version: data.locators_version,
        saved_at: data.saved_at,
        locators: data.locators,
      });
      void qc.invalidateQueries({ queryKey: keys.archiveLocators(v.key) });
    },
  });
}

/** 改一条定位（name/desc/note/enabled）。 */
export function usePatchLocator() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { key: string; id: string; body: import("./types").LocatorPatch }) =>
      api.archiveLocatorPatch(v.key, v.id, v.body),
    onSuccess: (data, v) => {
      qc.setQueryData(keys.archiveLocators(v.key), data);
    },
  });
}

export function useDeleteLocator() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { key: string; id: string }) => api.archiveLocatorDelete(v.key, v.id),
    onSuccess: (data, v) => {
      qc.setQueryData(keys.archiveLocators(v.key), data);
    },
  });
}
