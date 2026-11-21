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
  /**
   * 这条定位是**从 AI 候选采纳**的。
   *
   * ★ 只标记来源，不改任何既有行为：`from_ai` 不参与失效检测、不改变候选
   *   渲染。它的用途是让「AI 生成」跳过已经采纳过的元素（T6-9）—— 重花一次
   *   钱，还会用新结果盖掉人已经采纳的那条。
   * ★ 缺省（`undefined`）与人标的完全等价，所以老数据一个字段都不用补。
   * ★ 后端只在 `from_ai` 为真时才写这个键，所以老数据里它**不存在**，
   *   而不是 `false` —— 两种写法在读侧等价（见 `services_locators._from_ai_fields`）。
   */
  from_ai?: boolean;
  /** 采纳的是哪一条 AI 候选（`ai_suggestions.json` 里的 `key`）。 */
  ai_suggestion_key?: string;
  /** 采纳时间（ISO 时间戳）。 */
  ai_generated_at?: string;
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
  /**
   * 来源标记：这条是从 AI 候选采纳的（M6 / T6-8）。
   *
   * ★ 三个字段后端**已经接住**（`routes_pages.ElementItemBody` 与
   *   `services_locators._clean_item`）：`from_ai` 为真时它们会真的落进
   *   `locators.json`，为假时**一个键都不写**（既有数据形状不变）。
   * ★ `ai_suggestion_key` 后端按 64 截断（与 `services_ai_contract.MAX_KEY`
   *   一致），超长不报错 —— 它是溯源注记，不该让整次采集失败。
   * ★ 下面的 `PageElement.from_ai` 是读回来的那一份，两个方向对称。
   */
  from_ai?: boolean;
  ai_suggestion_key?: string;
  ai_generated_at?: string;
}

export interface CollectResult extends PageElements {
  added: number;
  updated: number;
  total: number;
  before: number;
}

// ---------------------------------------------------------------------------
// 定位候选（非正式层：`pages/{page_key}/candidates.json`）
// ---------------------------------------------------------------------------
//
// ★ 为什么要有这组类型：候选**不再只活在内存里**。采集那一刻算出来的
//   `locatorCandidates()` 结果会上报落盘，之后已保存行也能读到同一批候选 ——
//   而在此之前，已保存行的候选是"按当前快照现算"的（`Pages.tsx` 的
//   `savedCandidates`），元素一旦不在这一屏就什么都看不见。
//
// ★ 字段名与 `lib/locator.ts` 的 `LocatorCandidate` **逐字一致**（`locator` /
//   `confidence` / `basis` / `why`）。这里重复声明而不是 import 那个接口，
//   是因为那个接口属于"浏览器里现算"的领域类型，而这一组是**线上契约**
//   （后端 `CandidateBody` 与之逐字段对应）—— 两者可以独立演进，但字段名
//   必须相同，否则同一批数据在两条路径上会变成两种形状。

/** 一条定位候选的线上形状（= `LocatorCandidate`）。 */
export interface CandidateItem {
  locator: string;
  confidence: number;
  basis: string;
  why: string;
}

/** 上报里的一项：一个元素（按**身份 selector** 索引）的候选集合。 */
export interface CandidateElement {
  /**
   * 身份 selector（`stableSelector()` 的结果）。
   *
   * ★ 它与 `locators.json` 里那条标注的 `selector` 是**同一个字符串**，所以
   *   "采集前算的候选"和"保存后读到的候选"能配上，不需要靠文本或位置去猜。
   */
  selector: string;
  tag: string;
  text: string;
  candidates: CandidateItem[];
}

export interface CandidatesPutBody {
  /** 这批候选属于哪一份快照。必填：换一屏就是另一组候选。 */
  archive_key: string;
  /** 只有 `collect`（前端上报）；`recompute` 由服务端自己写。 */
  source?: "collect";
  elements: CandidateElement[];
}

export interface CandidatesPutResult {
  page_key: string;
  archive_key: string;
  source: string;
  /** 这次真的写进了多少个元素（去重后的条数）。 */
  stored: number;
  revision: number;
  saved_at: string;
}

/** `GET /api/pages/{pk}/candidates?archive_key=` 的响应。 */
export interface CandidatesPartition {
  page_key: string;
  archive_key: string;
  /**
   * `cached`（磁盘上有）| `recompute`（这次现算并写回）。
   *
   * ★ 要能区分：`cached` 可能是前端上报的那份（人当时看到的），也可能是上次
   *   复算的；`partition_source` 进一步说明是 `collect` 还是 `recompute`。
   */
  source: string;
  generated_at: string;
  partition_source: string;
  by_selector: Record<
    string,
    { tag: string; text: string; candidates: CandidateItem[] }
  >;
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

/** 可选的统计窗口。`all` 由后端挑步长，使点数 ≤120。`custom` 只能由区间参数产生。 */
export type McpStatsWindow = "1h" | "6h" | "24h" | "7d" | "30d" | "all";

/**
 * 时间序列的日历粒度。
 *
 * ★ `auto` = 沿用窗口自带的**固定桶宽**（"每 N 秒"）；`day/week/month` 用
 * **日历边界**（"每一天"）。两者不是同义词：固定桶宽在跨 DST 的那天会把
 * 同一天切成两桶，日历桶不会。
 */
export type McpStatsGranularity = "auto" | "day" | "week" | "month";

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

/**
 * 一条分工具序列。
 *
 * ★ 所有序列共用**同一组**桶起点（后端保证）。各自从自己第一条数据起算会
 * 让两条线的时间轴不一样，画在同一张图上就是错位，且从图上完全看不出来。
 * ★ `tool === "其他"` 是合并行：没有它，各条线之和 ≠ 总调用，
 * 读者会以为数据丢了。
 */
export interface McpToolSeries {
  tool: string;
  points: McpStatsPoint[];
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

/**
 * 某个工具的耗时样本（`GET /api/mcp/stats/samples?tool=`）。
 *
 * ★ 为什么不从 `McpStats.recent` 里筛：`recent` 是「最近 30 条**跨工具**」，
 * 筛出单个工具往往只剩几条，界面上就出现「6 次调用」而明细表说「12 次」。
 * `total` 是这个窗口内的**真实条数**，`returned` 才是画出来的点数。
 */
export interface McpToolSamples {
  tool: string;
  items: McpCallBrief[];
  /** 窗口内该工具的调用总数。 */
  total: number;
  /** 实际返回的条数（≤ `limit`）。 */
  returned: number;
  /** `total > returned` 时必须显示"只画了 N / 共 M 条"。 */
  truncated: boolean;
  limit: number;
  since: number;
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
 * 全量累计口径（**不受窗口/区间影响**）。
 *
 * ★ 页面顶部三张卡直接吃它。它与 `totals.calls` 是两个不同的分母：
 * `totals.calls` 是「当前窗口内」，`periods.total` 是「表里全部」。
 * 把它们当成一回事，换窗口时顶部数字就会跳，而那三张卡本来不该动。
 *
 * 边界一律按**本地日历**算：东八区早上 8 点前，UTC 口径会把「今日」
 * 显示成昨天。
 */
export interface McpStatsPeriods {
  total: number;
  /** 本地今日 00:00 起。 */
  today: number;
  /** 本地本周一 00:00 起（ISO 8601，周一起算）。 */
  week: number;
  /** 本地本月 1 日 00:00 起。 */
  month: number;
}

/**
 * 调用方排行里的一行。
 *
 * ★ 我们的 `identity` 只有 default / oauth / anonymous 三种，撑不起一张榜；
 * 真正有区分度的是 `client_id`（哪个 MCP 客户端）。空串归为「未标识」，
 * **不丢弃**——丢了「各客户端之和 = 总调用」就不成立。
 */
export interface McpClientStat {
  client_id: string;
  calls: number;
  /** 0–1，占窗口内全部调用。 */
  share: number;
  identity: string;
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
  /**
   * 分工具序列（趋势卡「分工具」开关用）。前 5 个工具 + 「其他」。
   * 与 `series` 共用同一组桶起点，所以可以直接叠画。
   */
  series_by_tool: McpToolSeries[];
  /** 实际生效的粒度；`auto` 表示序列来自固定桶宽。 */
  granularity: McpStatsGranularity;
  /** 失败粗分类 → 次数。原始消息在 `recent` 里，分类只用于分组。 */
  error_types: Record<string, number>;
  identities: Record<string, number>;
  /** 按调用次数降序，最多 10 行。空 `client_id` 也在里面（未标识）。 */
  by_client: McpClientStat[];
  /**
   * `distinct` 是**全量**（历史上来过几个客户端），`active` 是**窗口内**。
   * 两个数不是一个分母，页面上必须分别标明。
   */
  clients: { distinct: number; active: number };
  /** 全量 / 今日 / 本周 / 本月。与窗口无关。 */
  periods: McpStatsPeriods;
  slowest: McpCallBrief[];
  /** 最近的调用，最新在前。 */
  recent: McpCallBrief[];
  coverage: McpStatsCoverage;
  /** 给了 `since` 参数时后端回填 `"custom"`。 */
  window: McpStatsWindow | "custom";
  /** epoch 秒。 */
  since: number;
  /** epoch 秒；`since` 覆盖 window 时表示区间右端。 */
  until?: number;
  bucket_s: number;
  source: string;
}

// ---------------------------------------------------------------------------
// AI 定位候选（`/api/ai/*`，M5 已交付的契约）
// ---------------------------------------------------------------------------
//
// 字段名与 `traceview/api/routes_ai.py` + `services_ai_suggest.py` 一一对应。
// 契约原文见 `docs/vibe/tasks/M6-frontend.md` 文首那一节。

/**
 * 一条 AI 候选在服务端验过之后的结论。
 *
 * ★ `status` 是**真实判定**，不是桶归属。这条区分是本模块最容易写错的地方：
 *
 *   - `hit`        唯一命中目标 → 落在响应的 `items` 里（绿色，普通候选）
 *   - `multi`      命中**多个**元素。**已落盘**，但住在 `unverified_items` 里
 *                  （黄色 + 必须显示 `hits` 的真实值）
 *   - `unverified` 模型没给出候选 → 住在 `unverified_items` 里（灰色 + 「未校验」）
 *   - `wrong_target` / `miss` / `invalid_syntax` **不落盘**（进 `rejected`），
 *                  不该被当成候选展示
 *
 * ★ 所以判断"这条能不能当候选"只能看 `verified.status`，**不能**看它在哪个
 *   数组里 —— `multi` 就住在 `unverified_items` 里，而它是一条真实候选。
 *
 * 后端出处：`services_ai_suggest._item_entry`（hit）与 `_unverified_entry`
 * （multi / unverified）。
 */
export type AiVerifiedStatus =
  | "hit"
  | "multi"
  | "wrong_target"
  | "miss"
  | "invalid_syntax"
  | "unverified";

export interface AiVerified {
  /** 服务端真的在这份 DOM 上求过值没有。 */
  evaluated: boolean;
  status: AiVerifiedStatus;
  /**
   * 命中几个元素。
   *
   * ★ `status === "multi"` 时这是**真实值**（>1），必须显示成「命中 N 个」；
   *   压掉它等于把"指不准"说成"没问题"（NFR-1：`hits > 1` 必须显示）。
   */
  hits: number;
  /** 命中的是不是采集时那个元素。`multi` / `unverified` 恒为 false。 */
  same_target: boolean;
}

/**
 * 一条 AI 候选。
 *
 * ★ `selector` 可能为**空串**：`unverified_items` 里的条目一律留空（一条没验过
 *   唯一性的 selector 不能当可用候选），最后一次尝试的写法在 `last_selector`。
 *   空串 + `status === "unverified"` = "模型没给出候选"，不是"给了一个空候选"。
 */
export interface AiSuggestionItem {
  key: string;
  /** 前端的身份选择器（`stableSelector()` 的结果），用来和草稿配对。 */
  identity_sel: string;
  selector: string;
  /** `""` = 没给出候选（`unverified_items` 里那些）。 */
  kind: "css" | "xpath" | "";
  /** 0–100。与前端 `confidenceOf()` 同一套规则，所以两者可直接比较排序。 */
  confidence: number;
  confidence_basis: string;
  /** 模型给的一句话理由。 */
  ai_why: string;
  score_why: string;
  verified: AiVerified;
  /** `unverified_items` 里才有：最后一次被拒的写法（**不是**可用候选）。 */
  last_selector?: string;
  /** `hit` 条目才有：用了第几轮。 */
  turns_used?: number;
  created_at?: string;
  level?: string;
}

/** `POST /api/ai/suggest/region` 请求体里的一条草稿。 */
export interface AiElementIn {
  /** 前端生成，建议 `"${regionId}:${index}"`；批内必须唯一。 */
  key: string;
  /** 前端 `stableSelector()` 的结果。 */
  identity_sel: string;
  tag: string;
  text: string;
  /** 前端已算好的候选（原样透传，服务端不信任它们）。 */
  frontend_candidates: Record<string, unknown>[];
}

/** `POST /api/ai/suggest/region` 请求体。 */
export interface AiSuggestRegionBody {
  page_key: string;
  archive_key: string;
  region_id: string;
  no_image?: boolean;
  model?: string;
  /**
   * 落盘分区子键（可选）。
   *
   * ★ 单元素分析（v3 层级③）用 `"one"`，与整块分析分开落盘：
   *   分区键是 `archive_key:region_id`，而 `write_partition` 是**整份覆盖** ——
   *   同键时 1 条结果会盖掉整块的 N 条，且没有任何报错。
   * ★ 不要把它拼进 `region_id`：那个值要拿去做 `read_region` 严格匹配，会 404。
   */
  store_suffix?: string;
  /** 1..300（`routes_ai.MAX_ELEMENTS`）。 */
  elements: AiElementIn[];
}

/** 被拒的一条。`reason` 是机器码：`miss` / `wrong_target` / `invalid_syntax` / `target_not_found`。 */
export interface AiRejectedItem {
  key: string;
  reason: string;
  selector?: string;
  hits?: number;
  rule?: string;
}

/** 每轮的记账（响应里的 `trace[]`）。 */
export interface AiTraceTurn {
  turn: number;
  proposed?: number;
  passed?: number;
  newly_hit?: number;
  shape_bad?: number;
  unknown_key?: number;
  absent?: number;
  gave_up?: string[];
  usage?: { input_tokens: number; output_tokens: number };
}

/** `POST /api/ai/suggest/region` 的响应。 */
export interface AiSuggestResponse {
  /** 成功生成并**落盘**的条数（= `items.length`）。 */
  written: number;
  /** 请求了几个。必须和 `written` 对照看。 */
  requested: number;
  batches: number;
  /** 实际用了几轮（1–4）。 */
  turns: number;
  /**
   * ★ `max_turns` **不是错误**：4 轮用完了，但部分条目已经落盘。
   *   界面上应该说「N 个已生成，M 个未通过」，**不能**说"失败"。
   *   只有 `error` 才是真失败。
   */
  stop_reason: "all_hit" | "max_turns" | "error";
  usage: { input_tokens: number; output_tokens: number; model?: string };
  /** 通过校验的（`status === "hit"`）。 */
  items: AiSuggestionItem[];
  rejected: AiRejectedItem[];
  /** 模型从头到尾没给过候选的 key。 */
  missing: string[];
  /** 模型主动放弃的 key。 */
  gave_up: string[];
  /** 轮数用尽的 key 列表（**含 `multi`** —— 它已落盘，但桶归属算 unverified）。 */
  unverified: string[];
  /**
   * ★ 落盘的明细，**含 `multi`**。
   *
   * 桶归属算 unverified，但这里是真实条目：`status="multi"` + 真实 `hits`。
   * 前端必须按 `verified.status` 分支渲染，不能一律当"未校验"。
   */
  unverified_items: AiSuggestionItem[];
  warnings: string[];
  trace: AiTraceTurn[];
  model?: string;
  page_key?: string;
  archive_key?: string;
  region_id?: string;
  /** 分区键：`archive_key:region_id`。 */
  partition_key?: string;
  screenshot?: unknown;
  budget?: Record<string, unknown>;
}

/**
 * `GET /api/ai/suggestions`（带 `archive_key`）。
 *
 * `partition` 是跨该归档**所有 region 分区聚合**后的一份；`null` = 这一屏还没
 * 分析过（**那不是错误**）。`partition_keys` 说明这次聚合覆盖了哪些分区 ——
 * 不给的话"同一个归档被覆盖"这件事在响应里看不出来。
 */
export interface AiSuggestionsResponse {
  page_key: string;
  archive_key?: string;
  partition_keys?: string[];
  revision?: number;
  partition?: AiPartition | null;
  /** 不带 `archive_key` 时的形态：分区索引（不含 items 全文）。 */
  partitions?: AiPartitionSummary[];
}

/** 落盘的一个分区（`ai_suggestions.json` 的 `by_archive[{archive}:{region}]`）。 */
export interface AiPartition {
  analyzed_at?: string;
  model?: string;
  region_id?: string;
  turns?: number;
  stop_reason?: string;
  usage?: { input_tokens: number; output_tokens: number };
  trace?: AiTraceTurn[];
  requested?: number;
  written?: number;
  items?: AiSuggestionItem[];
  unverified_items?: AiSuggestionItem[];
  rejected?: AiRejectedItem[];
  gave_up?: string[];
  warnings?: string[];
}

/** 分区索引里的一行（`GET /api/ai/suggestions` 不给 `archive_key`）。 */
export interface AiPartitionSummary {
  partition_key: string;
  archive_key: string;
  region_id: string;
  item_count: number;
  unverified_count: number;
  requested: number | null;
  written: number | null;
  turns: number | null;
  stop_reason: string | null;
  model: string | null;
  analyzed_at: string | null;
  usage?: { input_tokens: number; output_tokens: number } | null;
}

/** `DELETE /api/ai/suggestions` 的请求体。 */
export interface AiDiscardBody {
  page_key: string;
  archive_key: string;
  region_id?: string;
  /** 给 `key` = 丢一条；不给 = 清空该归档的**所有**分区。 */
  key?: string;
}

export interface AiDiscardResponse {
  page_key: string;
  archive_key: string;
  key?: string;
  /** 给了 `key` 时：是否真的删到。 */
  removed?: boolean;
  /** 没给 `key` 时：是否真的清掉了东西。 */
  cleared?: boolean;
}

/**
 * `GET /api/ai/config` —— 配置状态（供前端判开关）。
 *
 * ★ 这个端点**永不 503**：关闭状态本身就是要给前端看的信息。
 *   `available === false` 时把 `reason` 原样显示，别自己编一句"AI 不可用"。
 */
export interface AiConfig {
  enabled: boolean;
  available: boolean;
  /** 「为什么不能用」的一句话（可用时为空串）。 */
  reason: string;
  provider: {
    id: string | null;
    protocol: string | null;
    model: string | null;
    base_url: string | null;
    /** 已掩码（`sk-…c9f2`）。 */
    api_key: string | null;
    max_tokens: number | null;
    temperature: number | null;
    timeout_s: number | null;
    vision: boolean | null;
  };
  /** 能力与限制（前端据此决定按钮的 title 与上限）。 */
  limits: {
    max_elements: number;
    batch_size: number;
    max_batches: number;
    max_turns: number;
    max_selector: number;
  };
}
