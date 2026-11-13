/** traceview HTTP 契约。
 *
 * 字段名与 `traceview/api/serializers.py` 一一对应，改后端字段必须同步这里。
 * 刻意手写而不用生成：字段不多，而且"哪些字段可能缺省"本身是设计信息
 * （例如 ``children`` 只出现在 iframe 容器上）。
 */

// ---------------------------------------------------------------------------
// traces
// ---------------------------------------------------------------------------

export interface Trace {
  trace_id: number;
  trace_key: string;
  original_name: string;
  status: "ready" | "failed";
  created_at: string;
  action_count: number;
  snapshot_count: number;
  warning_count: number;
  frame_count: number;
  parser_version: string;
  error: string | null;
  /** 原始 zip 字节数（/traces 列表附带；详情端点没有）。 */
  size_bytes?: number | null;
}

/** 列表响应。
 *
 * `max_trace_bytes` 是**后端真实的上限**（`TRACEVIEW_MAX_TRACE_MB`，默认 512MB）。
 * ★ 前端不得再写死一个数值：曾经客户端硬拦 200MB 而后端允许 512MB ——
 * 一份 300MB 的合法 trace 会被界面挡下并提示"文件超过 200MB"，
 * 而它其实完全能导入。一个会说谎的指标比没有更糟。
 */
export interface TraceListWithLimit extends TraceList {
  max_trace_bytes?: number;
}

export interface TraceList {
  total: number;
  page: number;
  page_size: number;
  items: Trace[];
}

/**
 * 扩展包状态（`GET /api/extension`）。
 *
 * `server` 是**服务端预填进包里的平台地址**：用户下载后装进浏览器，popup 里
 * 那一栏已经是这个值。前端只负责展示，不要在前端自己算这个地址 ——
 * 前端所在源和后端看到的源在反代下可能不是同一个。
 *
 * `available: false` 是**正常的部署形态**（只拷了 `traceview/` 没拷 `extension/`），
 * 这时要把 `reason` 原样显示出来，而不是给一个点了会 404 的按钮。
 */
export interface ExtensionInfo {
  available: boolean;
  reason: string;
  server: string;
  version?: string;
  files?: number;
  source_bytes?: number;
  zip_bytes?: number;
  sha256?: string;
}

// ---------------------------------------------------------------------------
// actions / events
// ---------------------------------------------------------------------------

/** 该 action 在某帧上的一个快照槽位，可直接拿去调 /view。 */
export interface SnapshotSlot {
  frame_id: string;
  seq: number;
  phase: string;
}

export interface Action {
  trace_id: number;
  seq_no: number;
  action_key: string;
  call_id: string;
  class: string;
  method: string;
  title: string;
  frame_id: string;
  page_url: string;
  selector: string;
  point_x: number | null;
  point_y: number | null;
  start_ms: number | null;
  end_ms: number | null;
  duration_ms: number | null;
  error: string | null;
  input_value: string | null;
  /** `press` 的按键名（Enter/Tab/Escape）。
   *
   * ★ 与 `input_value` **互斥**：解析层为省一次 schema 迁移把按键名存进
   * `input_value` 列，序列化时只在 `method === "press"` 才还原成 `key`。
   * 两者同时有值是数据异常，不是正常形态。
   */
  key?: string | null;
  noise: number;
  /** /actions 在 with_frames=true（默认）时内联。 */
  frames?: SnapshotSlot[];
}

export interface ActionResult {
  trace_id: number;
  trace_key: string;
  total: number;
  items: Action[];
}

export type EventKind = "console" | "dialog" | "log";

export interface TraceEvent {
  trace_id: number;
  seq: number;
  kind: EventKind;
  call_id: string;
  time: number | null;
  level: string;
  message: string;
  detail: string;
}

// ---------------------------------------------------------------------------
// view
// ---------------------------------------------------------------------------

export interface Element {
  i: number;
  tag: string;
  depth: number;
  sel: string;
  frame: string;
  text: string;
  parent_i: number | null;
  nth: number;
  /** 从根到父的 selector 路径（含非交互节点）。 */
  path?: string[];
  attrs?: Record<string, string>;
  /** 是本次操作的定位目标（L1 __playwright_target__ 或 L2/L3 匹配命中）。 */
  target?: true;
  /** iframe 容器专用：子帧 id。 */
  frame_id?: string;
  /** iframe 容器专用：跨帧合并进来的子帧元素。 */
  children?: Element[];
}

export interface TargetInfo {
  found: boolean;
  layer: string;
  i: number | null;
  tag: string;
  text: string;
  /** no_selector | xpath_unsupported | not_found —— 区分"没数据"与"解析不了"。 */
  reason?: string;
  input_view?: { found: boolean; layer?: string; element_index?: number; tag?: string; text?: string; sel?: string };
}

export interface FrameMeta {
  frame_id: string;
  is_main: boolean;
  seq?: number;
  selected_by?: string;
  nodes?: number;
}

export interface View {
  trace_id: number;
  frame_id: string;
  seq: number;
  phase: string;
  viewport: { w: number | null; h: number | null };
  frames: FrameMeta[];
  action: Action | null;
  target: TargetInfo;
  elements: Element[];
  text: string[];
  total_elements: number;
  returned: number;
  has_more: boolean;
}

/** /context 里某相位没有快照时的占位（形状与 View 不同）。 */
export interface MissingView {
  found: false;
  reason: string;
}

export interface NetworkHit {
  /** 该请求在全量清单里的序号，可直接用来打开详情。 */
  seq_no: number;
  url: string | null;
  method: string | null;
  status: number | null;
  time_ms: number;
  route: string;
  is_api: boolean;
}

export interface SiblingBrief {
  seq_no: number;
  action_key: string;
  method: string;
  selector: string;
}

/**
 * 截图元信息。
 *
 * `delta_ms` 是**关键字段**：Playwright 只在画面变化时出帧，所以这一帧可能比
 * 动作早了十几秒（页面静止）或晚几百毫秒。判断"这张图能不能代表那一刻"看它，
 * 而不是假设它是精确帧。
 *
 * 有的 trace 根本没开 screenshots（实测 6 个真实样本里 3 个），此时
 * `found: false` —— 这是数据属性，不是请求失败。
 */
export interface ScreenshotFrame {
  trace_id: number;
  action_key: string | null;
  phase: Phase;
  mime: string;
  width: number;
  height: number;
  bytes: number;
  ts_ms: number;
  delta_ms: number | null;
  total_frames: number;
  frame: string;
  entry: string;
}

export type ScreenshotMeta =
  | ({ found: true } & ScreenshotFrame)
  | { found: false; reason: string; detail: string };export interface ActionContext {
  trace_id: number;
  action: Action;
  view_before: View | MissingView;
  view_after: View | MissingView;
  /** 三个相位各自有多少快照。`input` 不是每个动作都有，页签按这个数决定可否点击。 */
  phases?: Record<Phase, number>;
  target_input_view?: { found: boolean; layer?: string; element_index?: number; tag?: string; text?: string; sel?: string };
  input_snapshot_count?: number;
  logs: TraceEvent[];
  related_network: NetworkHit[];
  siblings: { prev?: SiblingBrief; next?: SiblingBrief };
}

/** 快照相位。`input` 是"正在输入时"那一份，Playwright 只在有输入动作时才记。 */
export type Phase = "before" | "input" | "after";

// ---------------------------------------------------------------------------
// frames
// ---------------------------------------------------------------------------

export interface FrameSlot {
  seq: number;
  phase: string;
  call_id: string;
  storage_kind: "line" | "gzip";
  captured_at: number | null;
}

export interface FrameDetail {
  frame_id: string;
  is_main: boolean;
  page_id: string;
  url: string;
  parent_frame_id: string | null;
  snapshot_count: number;
  slots: FrameSlot[];
}

export interface FrameList {
  trace_id: number;
  items: FrameDetail[];
}

// ---------------------------------------------------------------------------
// 接口请求（trace.network）
// ---------------------------------------------------------------------------

/**
 * 一条请求。
 *
 * 所有字段都可能"缺"——实测有三种 trace：
 * 完整格式（394 条，带头带体）、老格式（29 条，只有 url/status/size）、
 * 以及**根本没有 trace.network**（0 条）。所以这里没有任何 required 之外
 * 的假设，`status = 0` 表示"没记到状态"而不是"失败"。
 */
export interface NetworkItem {
  seq_no: number;
  method: string;
  url: string;
  host: string;
  /** 数字/UUID/哈希段已归一成 `:id` 的路由，用于聚合。 */
  route: string;
  status: number;
  status_text: string;
  resource_type: string;
  mime: string;
  /** 响应体字节数；`-1` = 重定向或无正文（trace 里就是这么记的）。 */
  size: number;
  duration_ms: number | null;
  /** 单调时钟原值。跨进程无意义，展示一律用 `rel_ms`。 */
  start_ms: number | null;
  /** 相对首个请求的时刻（ms）。 */
  rel_ms: number | null;
  /** xhr / fetch —— 真正的接口调用。 */
  is_api: boolean;
  redirected: boolean;
  /** 响应体有没有存进 zip（决定详情里能不能看正文）。 */
  has_body: boolean;
  /** 网络层失败原因（连接重置等）。 */
  failure?: string;
}

export interface NetworkRoute {
  route: string;
  methods: string[];
  count: number;
  error_count: number;
  error_rate: number;
  avg_ms: number | null;
  p95_ms: number | null;
  max_ms: number | null;
  total_ms: number;
  total_size: number;
}

export interface NetworkSummary {
  total: number;
  api_count: number;
  error_count: number;
  error_rate: number;
  total_size: number;
  avg_ms: number | null;
  p95_ms: number | null;
  max_ms: number | null;
  by_type: Record<string, number>;
  hosts: string[];
  routes: NetworkRoute[];
  slowest: Pick<NetworkItem, "seq_no" | "method" | "url" | "status" | "duration_ms" | "resource_type">[];
}

export interface NetworkList {
  trace_id: number;
  trace_key: string;
  /** 该 trace 的全部请求数（不受筛选影响）。 */
  total: number;
  /** 当前筛选命中数。 */
  matched: number;
  summary: NetworkSummary;
  items: NetworkItem[];
}

export interface HeaderEntry {
  name: string;
  value: string;
}

/** 一条请求的完整信息。字段与 `GET /network/{seq_no}` 一一对应。 */
export interface NetworkDetail extends Omit<NetworkItem, "rel_ms"> {
  trace_id: number;
  rel_ms?: number;
  request_headers: HeaderEntry[];
  response_headers: HeaderEntry[];
  request_body: string | null;
  query: HeaderEntry[];
  request_cookies: HeaderEntry[];
  response_cookies: HeaderEntry[];
  http_version: string;
  server_ip: string;
  redirect_url: string;
  response_body: string | null;
  /** **实际读到的**字节数，不是响应头里声称的 `size`。 */
  response_body_bytes: number;
  response_body_truncated: boolean;
  /** `utf-8` 或 `binary`（解不成文本）或空（没有正文）。 */
  response_body_encoding: string;
}

// ---------------------------------------------------------------------------
// DOM 页面归档（/api/archives · /api/pages/tree）
// ---------------------------------------------------------------------------

/**
 * 一份归档的元信息，字段与后端写的 `manifest.json` 一一对应。
 *
 * ★ 归档是**完全物化**的：删掉源 trace 之后 `page.html` / `view` / 资源
 * 仍然可读。所以 `source_*` 只是**溯源信息**，不是可用外键 ——
 * 不要拿 `source_trace_id` 去反查 trace，那个 id 可能已经不存在。
 */
export interface ArchiveManifest {
  archive_key: string;
  label: string;
  /** 归档那一屏的完整 URL（含参数）。 */
  page_url: string;
  /** 页面身份：host + 归一化路径。左栏树按它聚合。 */
  host: string;
  path_pattern: string;
  source_trace_key: string;
  source_trace_id: number | null;
  source_original_name: string;
  source_frame_id: string;
  source_seq: number;
  source_phase: string;
  source_action_key: string;
  viewport_w: number | null;
  viewport_h: number | null;
  element_count: number;
  html_bytes: number;
  /** 实际复制进归档的资源数。 */
  resource_count: number;
  /** 这一屏引用到的资源总数（含缺失）。 */
  resource_total: number;
  /** 引用到但 zip 里没有字节的资源名。**必须显示**：那是破图的唯一解释。 */
  missing_resources: string[];
  missing_resource_count: number;
  /** 渲染器版本。渲染逻辑变了，旧归档就不再等价于"今天会产出什么"。 */
  render_version: string;
  created_at: string;
  /** 已标注的区域数。manifest 上的镜像，供左栏树显示徽章（树不去逐个读 regions.json）。 */
  region_count?: number;
  region_revision?: number;
  regions_saved_at?: string;
}

/** 区域类型。由几何规则判定，人可在标注时逐个确认。 */
export type RegionKind =
  | "left_rail"
  | "right_rail"
  | "top_bar"
  | "bottom_bar"
  | "block"
  | "overlay";

export interface RegionBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * 存进 `regions.json` 的一个框：几何 + **它是相对哪一屏量的**。
 *
 * `viewport` / `scroll` / `observed_at` 不是装饰：离开视口尺寸，`{x,y,w,h}`
 * 这组数字无法还原成像素；`observed_at` 回答"这个框是什么时候的"。
 */
export interface StoredBox extends RegionBox {
  viewport?: { w: number; h: number };
  scroll?: { x: number; y: number };
  observed_at?: string;
}

/** 页面级块的成员（真身）：几何按归档分记，同一元素在不同快照里位置不同。 */
export interface PageRegionMember {
  sel: string;
  tag: string;
  /** `archive_key → 框`。这份快照没量过 → 没有那个 key。 */
  boxes: Record<string, StoredBox>;
}

/**
 * 一块区域（**真身，URL 级，只存一份**）。
 *
 * `signature` 是**跨快照身份**（不含坐标）：同一页面在不同快照里坐标会变，
 * 但签名不变，diff 靠它配对。`id` 在页面内唯一。
 *
 * ★ 几何**不在块上**，在 `boxes` 里按归档分记。这是"块属于 URL、坐标属于快照"
 *   的落地：一块可以在快照 A 标过、在快照 B 没标过，而"没标过"是一个能被
 *   表达的状态（没有那个 key），不是一个错框。
 *
 * 一块区域可以是**一个元素**，也可以是**多个同级元素**（拖框框选出来）。
 * 后者 `sel` 是它们的共同父容器（用于判类型/定位），`members` 才是真正被框住的
 * 元素清单。单元素区域没有 `members` 字段。
 */
export interface PageRegion {
  id: string;
  name: string;
  kind: RegionKind;
  signature: string;
  /** 区域锚点元素的选择器（高亮/定位用）。 */
  sel: string;
  created_at?: string;
  updated_at?: string;
  boxes: Record<string, StoredBox>;
  /** 跨同级元素时：成员清单（DOM 顺序）。 */
  members?: PageRegionMember[];
}

/** 真身里的一个成员（本快照视角）：框已经取出来，没有几何时为 null。 */
export interface RegionMember {
  sel: string;
  tag: string;
  /** null = 这份快照里没量过这个成员 —— 不拿区域框冒充。 */
  box: RegionBox | null;
}

/**
 * 一块区域在**某一份快照**里的样子（`GET .../regions?archive_key=` 的 `view`）。
 *
 * 界面只认这个形状：绘制、列表、编辑都要"这一屏的框"，而真身里没有这个概念。
 * `box` 为 null 是**正常状态**（这块只在别的快照里标过），调用方必须显示它，
 * 不能当成"没有这块"—— 那正是旧契约的表达损失。
 */
export interface ScopedRegion {
  id: string;
  name: string;
  kind: RegionKind;
  signature: string;
  sel: string;
  /** 这块在这一屏的框；null = 这份快照没标注过。 */
  box: RegionBox | null;
  /** 有几何的快照清单（含本快照时说明"在别处也标过"）。 */
  archives: string[];
  members?: RegionMember[];
  /** 切块截图地址；只有这一屏有几何时才有。 */
  shot?: string;
  /** `box` 为 null 时的原因（后端给的，直接显示，不自己猜）。 */
  why?: string;
}

export interface PageRegions {
  page_key: string;
  regions_version: string;
  revision: number;
  saved_at: string;
  source: string;
  /** 真身。 */
  regions: PageRegion[];
  /** 只在查询里带了 `archive_key` 时出现：本快照视角。 */
  archive_key?: string;
  view?: ScopedRegion[];
}

/**
 * 保存块集合（`PUT /api/pages/{pk}/regions`）。
 *
 * ★ `archive_key` **必填**：几何只能落在某一份快照上。给它默认值就会让
 *   "在前端改个名字"顺手把框写到另一屏，而编辑者从没看过那一屏。
 * ★ `box` 可以不给：不给 = 不动该块已记录的几何（别的快照的框不许被顺手抹掉）。
 * ★ 传的是**块集合全集**（含本快照没框的那些），否则"整体替换"会把它们删掉。
 */
export interface PageRegionsSaveBody {
  archive_key: string;
  viewport: { w: number; h: number };
  source: "manual" | "auto" | "edited";
  regions: {
    id?: string;
    name: string;
    kind: RegionKind;
    signature: string;
    sel: string;
    box?: RegionBox;
    members?: { sel: string; tag: string; box?: RegionBox }[];
  }[];
}

export interface ArchiveList {
  total: number;
  items: ArchiveManifest[];
}

// ---------------------------------------------------------------------------
// 定位（从区域里采集的元素标识）
// ---------------------------------------------------------------------------

/**
 * 一条标注（**URL 级**）：**一个元素怎么被找到** + 它属于哪块区域 + 人的命名。
 *
 * 区域是容器，标注是容器里的东西 —— 跨快照对比真正比的是标注。
 * `local_box` 相对区域左上角，`page_box` 是采集那一刻的页面坐标：
 * 存两份是刻意的，区域框被人改大小之后，历史标注的页面位置不能被篡改。
 *
 * ★ 几何只对 `observed_in` 那份快照有效。别的快照里这个元素在哪是**未知**，
 *   读侧必须说"未知"（`observed_in !== 当前 archive_key` 就是这个意思），
 *   不能把旧坐标当成当前事实。
 * ★ `region_id` 可能为空串：块被删了，标注**不被级联删除**（那是人的判断），
 *   而是标成失去容器（`orphaned=true`）。
 */
/**
 * 变量模板定位（**可选附加层**）：一个表达式 + 一个命名变量 → 一组同模板元素。
 *
 * ★ 它是附加在一条普通标注上的，不改变 `selector`/`locator` 两字段分工：
 *   样本行照旧是那一行（描框、框↔行对照、指纹都不动），模板只是描述
 *   「这一族怎么按变量展开」。命中 N>1 是模板的**预期成功**，不是 ambiguous。
 *
 * ★ `expression` 是唯一真源（人可编辑，含且仅含一个 `{{name}}`）；`base` 是
 *   由它派生的集合选择器并持久化（服务端要用它做 CSS 自动检测，不重算）；
 *   `syntax` 决定服务端能否自动求值（CSS 可、XPath 不可）。
 *
 * ★ 探针结果（命中几个、取到哪些值）**不落盘**，按当前快照现算 —— 与候选
 *   卡片同一条原则（docs/dom-regions.md §6.4.2）。
 */
export interface TemplateVariable {
  name: string;
  /** ★ 取值来源说明（原来叫 label）。必填、人工：算法不知道它叫「文件名」
   *  还是「版本」还是「日期」。 */
  desc: string;
  /**
   * ★ 只保留正则：这个功能**就是**用来匹配多个的。
   *
   *   删掉 `literal`（等于某个值）不是偷懒 —— 定位一个元素本来就有 `selector`，
   *   再留一条「等于某个值」的模板等于同一件事两条路，而两条路必然不一致
   *   （用户原话：这个功能是专门匹配多个的就只保留正则就行）。
   */
  pattern: string;
}

export interface TemplateFields {
  expression: string;
  base: string;
  syntax: "css" | "xpath";
  variable: TemplateVariable;
}

/**
 * ★ 探针结论 `TemplateProbe` **不在这里**：它不是 HTTP 契约的一部分
 *   （探针结果只活在前端内存、不落盘），而且它带一个真实的 DOM `Element`
 *   引用 —— 本文件里有同名的 `Element`（视图元素）接口，放进来会解析错。
 *   定义在 `lib/template-locator.ts`。
 */

export interface PageElement {
  id: string;
  /** 人填的名字；空串 = 还没命名（列表里显示 selector 摘要）。 */
  name: string;
  desc: string;
  note: string;
  enabled: boolean;
  selector: string;
  tag: string;
  text: string;
  /** 空串 = 失去容器（原容器已被删除，见 `orphaned`）。 */
  region_id: string;
  signature: string;
  local_box: RegionBox | null;
  page_box: RegionBox | null;
  /** 几何来自哪一份快照。空串 = 那份快照已被删除，位置未知。 */
  observed_in?: string;
  /** 容器被删时的标记：标注被保留，但不再属于任何块。 */
  orphaned?: boolean;
  orphaned_from?: string[];
  geometry_unknown?: boolean;
  /** 可选模板层；缺省 = 这条不是模板。 */
  template?: TemplateFields | null;
  created_at: string;
  updated_at: string;
}

export interface PageElements {
  page_key: string;
  locators_version: string;
  saved_at: string;
  locators: PageElement[];
}

export interface CollectItem {
  selector: string;
  tag: string;
  text: string;
  local_box: { x: number; y: number; w: number; h: number } | null;
}

export interface CollectResult extends PageElements {
  added: number;
  updated: number;
  total: number;
  before: number;
}

/**
 * 一条定位在一份快照上的**检测结论**。
 *
 * ★ `unsupported` 必须和 `gone` 分开：前者是"我们没能力判"（读不到 DOM /
 *   这条没存指纹），后者是"这一屏真的没有这个元素"。压平的话，一次
 *   工具故障会显示成"页面全改版了"。
 */
export type LivenessStatus =
  | "ok"
  | "gone"
  | "ambiguous"
  | "mismatch"
  | "unsupported";

export interface LivenessRow {
  id: string;
  selector: string;
  status: LivenessStatus;
  /** 人能直接读的一句话：**变了什么**，不是一个相似度分数。 */
  why: string;
  /** `ambiguous` 时的命中个数。 */
  hits?: number;
  /** `mismatch` 时哪些字段不一致（`classes` / `own_text` / `ptr` …）。 */
  fields?: string[];
}

export interface PageLiveness {
  archive_key: string;
  /**
   * 这次检查的尺度。
   *
   * ★ 必须自报：块检查（面板默认）与整页检查（MCP / 巡检）的数字长得一样，
   *   混在一起就会出现"面板 7 条、检查 75 条"那种两个都对却互相打脸的情形。
   */
  scope?: "page" | "region";
  /** `scope === "region"` 时检查的是哪一块。 */
  region_id?: string;
  /** 本次范围内的条数（块检查 = 这块的）。 */
  total: number;
  /** 整页一共有多少条；块检查时用来说明"这只是其中一段"。 */
  page_total?: number;
  /** 各状态条数。`broken` 是前三类之和，`unsupported` 单独计。 */
  counts: Partial<Record<LivenessStatus, number>>;
  /** 真的坏了：`gone` + `ambiguous` + `mismatch`。 */
  broken: LivenessRow[];
  /** 我们判不了（没存指纹 / 读不到 DOM）。**不能**算进 broken。 */
  undetermined: LivenessRow[];
  ok: LivenessRow[];
}

export interface BackfillResult {
  dry_run?: boolean;
  archive_key: string;
  total: number;
  filled?: number;
  would_fill?: number;
  already_had: number;
  skipped?: { id: string; why: string }[];
  would_skip?: number;
  /** ★ 必须能看出"补完了没有"：只报 filled 会让人以为全补上了。 */
  still_missing?: number;
  written: boolean;
}

export interface ElementPatch {
  name?: string;
  desc?: string;
  note?: string;
  enabled?: boolean;
  /** `null` = 清除模板；字段缺省 = 不动（后端 `exclude_unset` 语义）。 */
  template?: TemplateFields | null;
}

/**
 * 一条归一化路径（= 一个 URL 页面）下的归档集合。
 *
 * ★ `region_count` / `locator_count` 是**页面**的计数：同一块在第二份快照里
 *   没标注过，页面计数仍是 1。而 `archives[].box_count` 是"这一份快照里有
 *   几块有几何"，两者不是一回事 —— 混用会让左栏徽章显示成一个错数。
 */
export interface PagePatternNode {
  /** 页面身份。读写块/标注都按它走，不再按 archive_key。 */
  page_key: string;
  path_pattern: string;
  /** 与 `path_pattern` 相同；单独给出是因为对外的语义是"URL（不含 host）"。 */
  url: string;
  archive_count: number;
  /** 页面级块数（所有快照合并后有几块）。 */
  region_count: number;
  /** 页面级标注数。 */
  locator_count: number;
  archives: PageArchiveManifest[];
}

/** 归档在树里的样子：比 `ArchiveManifest` 多一个"本快照标了几块"。 */
export interface PageArchiveManifest extends ArchiveManifest {
  /**
   * 这一份快照里**有几何**的块数。
   *
   * 与 `region_count`（页面级）不同：这块在这一屏没标注过时它在、`box_count` 是 0。
   * 左栏徽章读它才对得上"这一屏能画出几个框"。
   */
  box_count?: number;
}

export interface PageHostNode {
  host: string;
  archive_count: number;
  patterns: PagePatternNode[];
}

/**
 * 左栏 URL 目录树。
 *
 * 节点**由归档产生**：有归档才有节点。所以它没有"先注册页面再塞内容"的
 * 空壳状态 —— 那正是旧系统 `page_registry` 带来的复杂度。
 */
export interface PageTree {
  hosts: PageHostNode[];
  archive_count: number;
  /** `pages/` 下存在、但没有任何归档指向的页面（归档被删 / 归一化规则变了）。 */
  orphan_pages?: string[];
}

/**
 * 跨快照块级对比里，一块的状态。
 *
 * ★ 没有"可能"这种状态。`one_side` 的意思是「这块在这一侧没有几何」——
 *   **不是** "新增/删除块"：块是页面级的，它在两份快照里都存在。
 */
export type DiffStatus =
  | "same"
  | "moved"
  | "resized"
  | "moved+resized"
  | "one_side"
  | "no_geometry";

/** 一块在两份快照之间的对比。 */
export interface DiffBlock {
  id: string;
  signature: string;
  name: string;
  kind: RegionKind;
  status: DiffStatus;
  /** 基准那一屏的框；null = 那一屏没标注过。 */
  left: RegionBox | null;
  right: RegionBox | null;
  /** `right - left`；任一侧缺失时是 null（不是 0 —— 0 会被读成"没变"）。 */
  delta: { dx: number; dy: number; dw: number; dh: number } | null;
  left_shot?: string;
  right_shot?: string;
}

/**
 * `GET /api/pages/{pk}/diff?left=&right=` 的响应。
 *
 * ★ `limits` 必须显示（至少可展开）：这份 diff **只有块级** —— 没有元素级的
 *   增删/文本对比，因为标注的 selector 与冻结视图的 `sel` 是两套写法，且冻结
 *   视图不含元素几何。不说清就会有人把"元素数没变"当成"页面没变"。
 */
export interface PageDiff {
  page_key: string;
  diff_version: string;
  left: {
    archive_key: string;
    label: string;
    created_at: string;
    viewport: { w: number | null; h: number | null };
    source_phase: string;
    source_seq: number | null;
  };
  right: PageDiff["left"];
  move_threshold: number;
  size_threshold: number;
  summary: {
    blocks_total: number;
    changed: number;
    same: number;
    moved: number;
    resized: number;
    "moved+resized": number;
    one_side: number;
    no_geometry: number;
  };
  blocks: DiffBlock[];
  limits: string[];
  next: string;
}

/** 一个 URL 的完整画像（`GET /api/pages/{pk}`）：url / DOM / 切块 / 截图地址。 */
export interface PageDetail {
  page_key: string;
  /** 归一化路径，**不含 host**。 */
  url: string;
  url_kind: string;
  archive_count: number;
  region_count: number;
  locator_count: number;
  archive_key: string;
  archives: {
    archive_key: string;
    label: string;
    created_at: string;
    viewport: { w: number | null; h: number | null };
    resource_count: number;
    missing_resource_count: number;
    box_count: number;
  }[];
  dom: {
    source: string;
    archive_key: string;
    available: boolean;
    why?: string;
    viewport?: { w: number; h: number };
    total_elements?: number;
    by_tag?: Record<string, number>;
    interactive?: number;
    outline?: unknown[];
  };
  regions: ScopedRegion[];
}

/** 选择弹框里的一个候选操作（同一 call 的多相位合成一条）。 */
export interface SnapshotCandidate {
  /** 空串表示这条快照没有对应 action（只有帧+序号）。 */
  action_key: string;
  frame_id: string;
  /** 默认归档用的 seq（该 action 里最大的一帧）。 */
  seq: number;
  method: string;
  selector: string;
  seq_no: number | null;
  error: string | null;
  page_url: string;
  host: string;
  path_pattern: string;
  /** 可用的相位，如 `["before","after"]`。 */
  phases: string[];
  /** 相位 → 该相位对应的 seq。 */
  phase_seqs: Record<string, number>;
}

export interface SnapshotCandidateTrace {
  trace_id: number;
  trace_key: string;
  original_name: string;
  action_count: number;
  actions: SnapshotCandidate[];
}

export interface SnapshotCandidates {
  trace_count: number;
  action_count: number;
  traces: SnapshotCandidateTrace[];
}

export interface ArchiveCreateBody {
  frame_id?: string;
  seq?: number;
  action_key?: string;
  phase?: Phase;
  label?: string;
}

// ---------------------------------------------------------------------------
// MCP 配置面
// ---------------------------------------------------------------------------

/**
 * 一个档位。
 *
 * ★ `tool_count` 由后端从"工具 × 归属"现算，**不是手写数字**：
 * 手写数字必然漂移（旧系统文案写 52/59、实际注册 48/60）。
 */
export interface McpTier {
  tier_id: string;
  label: string;
  scope: string;
  blurb: string;
  sort_order: number;
  enabled: boolean;
  tool_count: number;
}

export interface McpParam {
  name: string;
  type: string;
  required: boolean;
  description: string;
  enum?: string[];
  default?: unknown;
}

/**
 * 一个工具在矩阵里的一行。
 *
 * `available_in` 是**后端算好的**逐档可用性 —— 前端直接渲染它，
 * 不在客户端重算 scope 逻辑（那会变成第二套判据，迟早与后端分叉）。
 */
export interface McpTool {
  name: string;
  title: string;
  description: string;
  /** `null` = 数据库里没分配档位 → 不可用（后端会在 warnings 里说）。 */
  tier_id: string | null;
  available_in: Record<string, boolean>;
  params: McpParam[];
}

export interface McpDefaultIdentity {
  token: string;
  tier_id: string;
  tier_label: string;
  created_at: string;
  /** `env`（环境变量给的）或 `database`（自动生成并落库的）。 */
  source: string;
  scopes: string[];
}

export interface McpConfig {
  available: boolean;
  /** `available=false` 时非空，直接展示给用户。 */
  reason: string;
  endpoint: string;
  auth: {
    oauth_enabled: boolean;
    issuer: string;
    authorize_url: string;
    register_url: string;
    metadata_url: string;
    consent_path: string;
  };
  sdk_version: string;
  /** `database` = 矩阵来自数据库，改库即生效。 */
  source: string;
  tiers: McpTier[];
  tools: McpTool[];
  warnings: string[];
  default_identity: McpDefaultIdentity | null;
  token_stats: Record<string, number>;
}

// ---------------------------------------------------------------------------
// 调用统计（/api/mcp/stats）
// ---------------------------------------------------------------------------

/** 可选的统计窗口。`all` 由后端挑步长，使点数 ≤120。 */
export type McpStatsWindow = "1h" | "6h" | "24h" | "7d" | "30d" | "all";

/**
 * 单个工具的调用统计。
 *
 * ★ `p50_ms` / `p95_ms` 可能是 `null`：样本不足时后端拒绝给分位数
 * （p50 需 n≥5、p95 需 n≥20）。前端必须显示 `—` 而不是 0，
 * 一个 n=3 算出来的 P95 等于最大值，它不描述分布。
 */
export interface McpToolStat {
  tool: string;
  /**
   * 这个名字是否在 `_SPECS` 里。`false` = 调用方写错了工具名（或旧版残留）。
   * ★ 前端必须把它单独显示，不能让它和真实方法并列占扇区——
   * 那会让"有哪些方法"这张图说谎，也会稀释真实方法的占比。
   */
  known: boolean;
  /** 该工具所需档位；`""` = 代码里有但这个工具没分配档位。 */
  tier: string;
  calls: number;
  /** 占窗口内全部调用的比例（0–1）。 */
  share: number;
  success: number;
  error: number;
  p50_ms: number | null;
  p95_ms: number | null;
  max_ms: number | null;
  last_at: number | null;
}

/** 时间桶。`calls=0` 是真实的"没人用"，不是缺失。 */
export interface McpStatsPoint {
  t: number;
  label: string;
  calls: number;
  error: number;
}

export interface McpCallBrief {
  tool: string;
  started_at: number;
  duration_ms: number;
  result: "success" | "error";
  error_type: string;
  /** `default` / `oauth` / `anonymous`。 */
  identity: string;
  trace_id: number | null;
}

export interface McpStatsCoverage {
  /** 表里总共多少行（不受窗口影响）。 */
  total_rows: number;
  oldest_at: number | null;
  /** 本进程内因队列满/写库失败被丢弃的条数。>0 时页面必须说出来。 */
  dropped: number;
  max_rows: number;
  /** 写入连接的锁等待上限（ms），用来解释"为什么宁可丢也不等"。 */
  limit_ms: number;
}

/**
 * 窗口内的统计快照。
 *
 * ★ `totals` 里**只有次数**：没有跨工具合并的均值/分位。不同工具耗时差两个
 * 数量级（`list_steps` 15ms vs `get_view` 冷启动 2.5s），合并出来的平均值
 * 不描述任何一次真实调用。耗时只在 `by_tool` 的单个工具里出现。
 */
export interface McpStats {
  totals: {
    calls: number;
    success: number;
    error: number;
    /** 0–1。 */
    error_rate: number;
  };
  /** 按调用次数降序；**调用数为 0 的工具也在里面**（「没人用」是结论）。 */
  by_tool: McpToolStat[];
  /**
   * 调用方写错的工具名（不在 `_SPECS` 里）。单独汇总，不进扇形图、
   * 不进主表——但必须显示出来，否则"为什么失败这么多"没有答案。
   */
  unknown_tools: {
    calls: number;
    /** 0–1。 */
    share: number;
    names: string[];
  };
  series: McpStatsPoint[];
  /** 失败粗分类 → 次数。原始消息在 `recent` 里，分类只用于分组。 */
  error_types: Record<string, number>;
  identities: Record<string, number>;
  slowest: McpCallBrief[];
  /** 最近的调用，最新在前。 */
  recent: McpCallBrief[];
  coverage: McpStatsCoverage;
  window: McpStatsWindow;
  /** epoch 秒。 */
  since: number;
  bucket_s: number;
  source: string;
}

// ---------------------------------------------------------------------------
// AI 定位提案（proposals/1，§5.3 / §9）
// ---------------------------------------------------------------------------

export type ProposalKind = "single" | "multi" | "region" | "none";
export type ProposalStatus =
  | "proposed"
  | "approved"
  | "applied"
  | "rejected"
  | "expired"
  | "apply_failed";
export type VerificationStatus = "hit" | "multi" | "miss" | "unsupported";

/** §9.3 的 brief：列表不吐 why / members[] / 完整 verification。 */
export interface ProposalBrief {
  kind: ProposalKind;
  selector: string;
  confidence: number;
  members_count: number;
}

export interface ProposalItem {
  id: string;
  seq?: number;
  status: ProposalStatus;
  created_at: string;
  created_by: string;
  model: string;
  trace_id: number;
  action_key: string;
  archive_key: string;
  /** 列表里是 brief，详情里是完整 §5.2 proposal。 */
  proposal: ProposalBrief | Record<string, unknown>;
  verification: {
    /** 是否真的做过确定性复核。false = 「未复核」，不能说成「不一致」。 */
    evaluated?: boolean;
    status?: VerificationStatus;
    hits?: number;
    members_checked?: number;
  };
  decided_by: string | null;
  decided_at: string | null;
  applied_locator_id: string | null;
  /** kind=region 批准后的区域块 id（§10.2 修订 b）。 */
  applied_region_id?: string | null;
  /** apply_failed / invalid 时的人可读原因（§10.3）。 */
  failure_reason: string | null;
}

export interface ProposalList {
  page_key: string;
  total: number;
  returned: number;
  items: ProposalItem[];
  limits: string[];
}

export interface DecideResult {
  item: ProposalItem;
  /** single/multi 才有；kind=region 为 null（落到 regions/2，§2）。 */
  locator: Record<string, unknown> | null;
  /** kind=region 才有：新建/复用的区域块（§10.2 修订 b）。 */
  region?: Record<string, unknown> | null;
}

export interface AnalyzeResult {
  proposal: ProposalItem;
  warnings: string[];
}

export interface AiJob {
  job_id: string;
  status: "running" | "done" | "failed";
  total: number;
  done: number;
  failed: number;
  proposals: string[];
}

export interface AiConfig {
  config: Record<string, unknown> & { api_key: string };
  disabled_by_env: boolean;
}
