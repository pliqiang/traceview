# rebuild —— trace 解析 / AI 定位 重构版

> **本目录是独立的重构产物**，与仓库根的旧系统（`backend/` `mcp_server/`
> `plugins/` `cli/` `frontend/`）**完全隔离**：
> 旧代码零改动，两套可并存、可对拍。
>
> 目的：把「trace.zip 解析 → 交给 AI 定位」这条主线做对。
> 现状评审见 [`docs/`](#文档)，新实现见 [`traceview/`](#代码)。

---

## 目录

```
rebuild/
├── traceview/            重构后的实现
│   ├── README.md         接口说明与使用方式 ★ 先看这个
│   ├── parse/            单遍事件解析 + 三条推导链 + 资源索引（URL→sha1 / sha1→mime）
│   ├── store/            磁盘布局 / 原子写 / SQLite / 随机读 / 帧 LRU /
│   │                     mcp_registry（档位）· oauth_store（OAuth 四表）
│   ├── view/             delta 展开 / DOM 投影 / 跨帧合并 /
│   │                     target（L1 标记 · L2 元素清单 · L2b 真实 DOM 结构）
│   └── api/              HTTP 端点 + 序列化 + 视图构造
│       ├── services_import.py  四种导入来源共用的唯一落盘路径 + reparse
│       ├── routes_mcp.py       HTTP 工具面（/mcp/ai）
│       ├── routes_mcp_config.py 配置面（/api/mcp/*）
│       └── mcp/               真 MCP 协议（tiers / server / oauth / consent_html）
├── extension/            浏览器录制扩展（MV3）→ 产出 trace.zip 并同步导入
├── frontend/             React 19 + Tailwind v4 + TanStack Query
├── tests/                309 个测试 + 病态夹具 + 黄金样本验收 + 扩展端到端
├── docs/                 评审与设计文档
├── traceview_data/       运行数据（DB + 原始 zip + 帧 jsonl，**不进 git**）
└── pytest.ini            独立 pytest 配置（与根 tests/ 隔离）
```

---

## 快速开始

所有命令都在 **`rebuild/`** 目录下执行（`pytest.ini` 的 `pythonpath=.` 只在
本目录生效，不会污染根项目的测试解析）：

```bash
cd rebuild

# 首次：建 .venv 并装依赖（含测试与质量门禁）
uv sync --python 3.13 --extra dev

# 测试（纯单元，无 DB / 无 zip 依赖）
uv run pytest -q

# 真实 trace 黄金样本验收（用 ../V2/traces/uploads/ 的 5 个真 zip）
uv run python tests/acceptance.py

# 命令行解析（不启 HTTP）
uv run python -m traceview.parse ../V2/traces/uploads/<xxx>.zip

# 起服务（9411，与旧系统 9400 不冲突）
uv run uvicorn traceview.app:app --port 9411
```

> **为什么必须 `uv sync` 一次**：`pyproject.toml` 固定了 `ruff==0.17.5` 与
> `requires-python = ">=3.13,<3.14"`。没有这一步，`uv run` 会退回**系统
> Python**（实测是 conda 的 3.13.5），于是"本机绿的"和"CI 绿的"可能不是同一套
> 依赖。ruff 尤其致命：同一份代码在不同版本下报的数量不同（实测 0.15.5 报 348、
> 0.17.5 报 342），而"新增文件 0 违规"这条门禁只有在版本固定的前提下才成立。

### 质量门禁

```bash
# 新增/改动的文件必须 0 违规（这是本项目的口径，不是"全仓 0 违规"）
uv run ruff check <本次改动的文件>

# 基线固定的两条
uv run mypy traceview          # 18 errors = 基线，不许涨
uv run pytest -q               # 不许比基线少

cd frontend && npx tsc --noEmit && npm run build
```

`ruff check .` 会**永远红**（存量 342 项，长期豁免）——那是基线不是回归。
判断"有没有新增"请用 `git worktree` 在改动前的 commit 上跑同一条命令，**比差值**，
不要把绝对数字写进任何文档（它会随依赖升级而变）。


数据根默认落在 `rebuild/traceview_data/`，可用 `TRACE_DATA_ROOT` 覆盖。

### 环境变量（11 项，全部有默认值）

| 变量 | 默认 | 说明 |
|---|---|---|
| `TRACE_DATA_ROOT` | `rebuild/traceview_data` | 数据根（DB + zip + 帧） |
| `TRACEVIEW_BIG_SNAPSHOT_KB` | `64` | 超过则单帧 gzip |
| `TRACEVIEW_FRAME_CACHE_MB` | `256` | 帧 LRU 字节预算 |
| `TRACEVIEW_ZIP_HANDLES` | `8` | 未解析 zip 句柄上限 |
| `TRACEVIEW_MAX_LINE_MB` | `64` | 单行/单快照硬上限（zip bomb 防线） |
| `TRACEVIEW_MAX_TRACE_MB` | `512` | 单个 trace.zip 上限（超限 413） |
| `TRACEVIEW_IMPORT_ROOT` | 空 | 允许 `/import-path` 的目录；**空 = 该来源禁用** |
| `TRACEVIEW_MCP_URL` | `http://127.0.0.1:9411` | OAuth issuer 前缀（必须 https 或回环） |
| `TRACEVIEW_MCP_OAUTH` | `true` | `false` = `/mcp` 无鉴权直连（逃生舱） |
| `TRACEVIEW_MCP_DEFAULT_TOKEN` | 空 | 指定默认身份 token（优先级高于库里那条，且不写回） |

---

## 看什么

| 想了解 | 去哪 |
|---|---|
| 旧系统有什么问题 | `docs/architecture-current.md`（现状实测基线）<br>`docs/core-logic-review.md`（核心逻辑评审，47 分）<br>`docs/ai-locator-review.md`（按 AI 定位用途重评，46 分） |
| 新代码怎么用 | `traceview/README.md` |
| 为什么这么设计 | 各模块文件头的 docstring（**代码注释即文档**，不另建第二份说明） |
| 验收标准 | `tests/acceptance.py` 的断言值；每条对应一处"旧系统出错"的事实 |

---

## 与旧系统的关键差异

| | 旧 `backend/` | `traceview/` |
|---|---|---|
| 快照身份 | `(trace, action, phase, frame)` → **丢 32%** | `(frame_id, seq)` → **0 丢失** |
| 子帧存储 | 20 行共享 1 文件 | 每帧一 jsonl + 行偏移 |
| `log` 事件 | 0 条 | **全部**（实测 315 / 236） |
| 操作目标 | 无 | L1 `__playwright_target__` + L2 CSS + **L2b 真实 DOM 结构匹配**（带 selector 的 action 命中率 56% → 73%） |
| iframe 元素 | 不可见 | 跨帧合并（实测 62% 的 action 目标在 iframe 里） |
| 元素 selector | 272 元素仅 109 唯一 | **全部唯一**（补 `>> nth=N`） |
| 磁盘 | 5.7–6.4x zip | **≤2.5x**（大快照分层 gzip） |
| 分层 | 6 层 + kernel/门面/插件 | **4 层**，无框架机制 |
| 代码量 | ~5,600 行 | **后端 ~9,100 行**（多出来的是旧版没有的：截图帧、网络请求、整页渲染、一步上下文、MCP 协议 + OAuth + 三档导入 + 调用统计） |

---

## 架构：一条规则

```
api → view → store → model
 │        │
 └──→ parse ────→ model
settings / model 是共享叶子
```

**只有这一条约束**，由 `tests/test_layers.py` 扫描 AST 强制执行。
没有 DI 容器、没有 Context、没有事件总线、没有插件体系、没有 Repository 类、
没有兼容壳、没有 Protocol/ABC。

---

## 验收数据（真实 trace）

| 样本 | size | actions | snapshots | log | 解析 |
|---|---:|---:|---:|---:|---:|
| 5a02c4ee | 9.3MB | 42 | **240** | **315** | 70ms |
| 53bb7b12 | 8.5MB | 69 | **341** | **236** | 47ms |
| ab005b51 | 19.6MB | 8 | 15 | 0 | 1300ms |
| b4a30bc5 | 1.0MB | 4 | 7 | 0 | 10ms |

旧实现在 `5a02c4ee` 上只入库 **162** 条快照（丢 78 条）、`log` 事件 **0** 条。

---

## HTTP 接口

| 端点 | 说明 |
|---|---|
| `POST /api/traces` · `GET /api/traces` · `DELETE /api/traces/{id}` | 导入 / 列表 / 删除 |
| `GET /api/traces/{id}/actions` | 步骤列表。`with_frames=` 内联快照槽位 |
| `GET /api/traces/{id}/view` | AI 定位主接口。`mode=lite` 给 MCP（89KB → 24KB，不丢定位能力） |
| `GET /api/traces/{id}/context/{action_key}` | 一步的前后差异 + log + 网络。`include_views=false` 时 180KB → 3KB；`phases` 给出三个相位各有几条快照 |
| `GET /api/traces/{id}/screenshot` | 这一步当时那一屏的**真实截图**（trace 自带的 screencast 帧，≈24KB JPEG）。`phase=before\|input\|after`，`meta=1` 只返回元信息 |
| `GET /api/traces/{id}/html` | 渲染成可直接塞 iframe 的页面（人眼那栏） |
| `GET /api/traces/{id}/frames` | 帧清单与快照槽位 |
| `GET /api/traces/{id}/network` | 这份 trace 调过的**接口请求全景**（`trace.network`）：清单 + 汇总（按路由聚合、P95、错误率、慢请求）。`q=` / `resource_type=` / `only_api=` / `only_errors=` / `limit=` 可收窄 |
| `GET /api/traces/{id}/network/{seq_no}` | 单条请求详情：请求/响应头、query、请求体、响应体（按需从 zip 只读前 256KB） |
| `GET /api/resources/{trace_key}/{sha1}` | 从 raw zip 直读资源 |
| `GET /api/snapshot-candidates` | 跨全部 trace 的可归档快照，按 trace → action 分组（选择弹框数据源；同 call 的多相位合成一条） |
| `POST /api/traces/{id}/archives` | **把一屏快照完全物化**成独立副本（HTML + 引用到的资源 + 冻结视图）。定位与 `/html` 一致：`frame_id+seq` → `action_key+phase` → 主帧最后一个 after |
| `GET /api/pages/tree` | 左栏 **URL 目录树**：按 `host → 归一化路径`（`/users/:id`）聚合归档。**节点由归档产生**；节点带 `page_key` / `region_count` / `locator_count`，归档带 `box_count`（这份快照里有几何的块数） |
| `POST /api/pages/migrate` | 把旧的归档级 `regions/1`+`locators/1` 搬到 URL 级。**`dry_run` 默认 true**；迁移前留 `.bak`，旧文件一个字节不改 |
| `GET /api/pages/{pk}` | 一个 URL 的**四件事**：归一化路径（不含 host）、DOM 信息、切块、每块截图地址。`include_dom=none\|outline\|elements` |
| `GET /api/pages/{pk}/regions` · `PUT` | 页面级切块。PUT 整体替换**块集合**，几何只 upsert 本次 `archive_key` 那份；返回 `removed_regions`/`orphaned_elements` |
| `GET /api/pages/{pk}/regions/{rid}/elements` | 切块里的元素：**名称 + 范围**（刻意不含 selector） |
| `POST /api/pages/{pk}/regions/{rid}/elements` | 采集元素进这块（按 selector 去重，只补事实，不删未见项） |
| `PATCH` · `DELETE /api/pages/{pk}/elements/{lid}` | 改人填字段 / 删除一条元素标注 |
| `GET /api/pages/{pk}/regions/{rid}/shot` | 切块**真实截图**（PNG）。服务端重渲染归档一屏后按框裁剪；ETag 由框哈希算 |
| `GET /api/archives` | 归档扁平列表（扫 `archives/*/manifest.json`，**没有数据库表**） |
| `GET /api/archives/{key}` | 归档元信息（manifest 原文） |
| `DELETE /api/archives/{key}` | 删除归档目录。**不动**源 trace。级联：清掉页面对该归档的几何 |
| `GET /api/archives/{key}/page.html` | 归档静态页（资源 URL 已改写为 `/api/archives/{key}/resources/…`，删源 trace 后仍可打开） |
| `GET /api/archives/{key}/view` | 冻结视图，形状与 `/api/traces/{id}/view` **完全相同**（前端复用同一 `View` 类型） |
| `GET /api/archives/{key}/resources/{sha1}` | 归档内资源字节（`immutable`） |
| ~~`/api/archives/{key}/regions`~~ 等 5 个 | **兼容端点（适配器）**：读写同一份**页面级**数据，回写旧版本号。前端那批改完即删 |
| `POST /api/traces/{id}/reparse` | **用当前解析器重新解析**（`trace_id` 不变）。导入是按 sha256 幂等的，重复上传不重解析 —— 这是解析层改进作用于存量 trace 的唯一入口 |
| `POST /api/traces/import-path` | 按**服务器本地路径**导入（CI 产物已在盘上）。需配 `TRACEVIEW_IMPORT_ROOT` 白名单 |
| `POST /api/traces/import-url` | 按**URL 下载**导入（Jenkins artifacts 等），只支持 http/https |
| `GET /api/extension` | 扩展包状态：能否下载 / 版本 / 大小 / **预填的平台地址**（部署后没带 `extension/` 时如实报 `available:false` + 原因） |
| `GET /api/extension/zip` | 下载**预配置**扩展包（`DEFAULT_SERVER` 已改写成请求地址）。`?server=` 可覆盖 |
| `GET /api/mcp/config` | 档位 × 工具矩阵 + 鉴权状态 + 默认身份（配置页数据源） |
| `POST /api/mcp/default-token` · `.../rotate` | 确保 / 换发默认身份 token |
| `GET /mcp/ai` · `POST /mcp/ai` | **HTTP 工具面**（12 个工具，无鉴权，本机调试用） |
| `GET /mcp` · `POST /mcp` | **真 MCP 协议**（Streamable HTTP + OAuth），给 AI 客户端接 |

### DOM 页面归档（完全物化 + URL 目录树）

`/api/traces/{id}/html` 每次都要回原始 zip 里读资源，trace 一删那份「页面长什么样」就没了。
归档解决的正是这件事：**把一屏快照复制成自包含目录**，再按 URL 聚成左栏的目录树。

```
traceview_data/archives/{archive_key}/      # archive_key = sha256(trace_key|frame_id|seq)[:16]
├── page.html       资源 URL 已改写为 /api/archives/{key}/resources/{sha1}
├── view.json.gz    冻结视图（与 /view 同形）
├── manifest.json   页面身份(host/path_pattern/page_key) + 来源指针 + 计数 + render_version
├── shots/{rid}-{hash8}.png  切块截图缓存（内容寻址；删归档时随目录消失）
├── regions.json    ← 旧版（regions/1），**只读**，等迁移；新代码不再写
├── locators.json   ← 旧版（locators/1），**只读**，等迁移
└── resources/{sha1}  只含这一屏**引用到**的资源

traceview_data/pages/{page_key}/            # page_key = "p"+sha1(host|path_pattern)[:15]
├── page.json      页面身份（host 仅供分组，**不出现在任何响应**）+ 计数
├── regions.json   regions/2：块只存一份，几何按归档分记 boxes[archive_key]
└── locators.json  locators/2：元素标注（selector/name/desc + observed_in）
```

★ **块属于 URL，几何属于快照**：`boxes[archive_key]` 缺席 = 「这块在这一屏没标注过」，
是一个能被表达的状态，不补框。详见 [`docs/mcp-pages.md`](docs/mcp-pages.md)。

**区域（P2）**：一块区域 = 一个 DOM 元素（或**多个同级元素）的外接矩形 +
跨快照稳定的 `signature`（不含坐标）。几何只有浏览器算得出来，所以切分在前端
iframe 里做，后端只校验 + 落盘，**不生成任何框**。`regions.json` 里的 `viewport`
是标注时的视口 —— 坐标只有相对它才有意义，所以归档页也按记录的视口渲染
（`viewport_w/h` + scale），而不是拉伸铺满。
保存是**逐块**的（点击/拖框 → 弹框 → 保存这一块），取消 = 这块从未写过盘。
拖框时绿框实时显示"松手会落成的 DOM 区域"（会吸附/收缩到元素并集，不是自由矩形）；
松手后蓝色虚线框是待保存状态。
拖框框住多个同级元素时，`sel` 记共同父容器、`members[]` 记成员清单
（单元素区域没有 `members` 字段，老数据不变）。
页面上只画边框 + **编号角标**（名字放在工具栏「区域 N」下拉里）；编辑态可拖
8 个把手改框大小，保存才落盘。

**单块视图（P3）**：`#/pages?arch=<key>&region=<signature>` 只显示这一块。
实现是**同一个 iframe 换裁剪窗口**（`ArchiveCanvas`）：结构不变、只有 style 变，
所以切换不重载页面；单块下只读（iframe 不吃鼠标），缩放只缩不放，
工具栏有上下一块 / 复制链接 / 返回整页（`Esc`）。
单块视图是**四列**：切块列表 / 画布 / 定位列表 / 定位详情，三列各自可折叠
（详情默认收起，点一条定位自动展开）。
`RegionScope`（`toLocal/fromLocal/locateInScope/regionAt/fitScale`）是后续
"定位 / 跨快照对比"的统一坐标系 —— 对比按**区域左上角**对齐而不是页面对齐。

**定位（`locators.json`）**：区域是容器，定位是容器里的东西。
`POST /api/archives/{k}/regions/{rid}/collect` 采集区域里的元素（按 selector 去重、
只补事实、不删本次没传的旧条目），`PATCH/DELETE /api/archives/{k}/locators/{lid}`
逐条改/删。**没有整体替换端点**：定位是逐条编辑的，"这次没传"不该被当成"删掉"。
采集不覆盖人填的 name/desc/note（有测试守）；`local_box` 与 `page_box` 存两份，
改区域框不会篡改历史定位的页面位置。
三个面板（区域/定位/详情）是独立模块：只要数据、只报告意图、不假设位置，
需要浮动时套 `MovablePanel`——同一组件换个容器就能移动。

四个刻意的决定：

- **不建表**。`trace_key` 本身就是内容哈希，归档同构于它即可：列表扫目录、删除 rmtree。
  旧系统为此加了 20 列的表 + 指向 `page_registry` 的外键，那正是被剥离的复杂度。
- **树是归档的投影**。节点存在 ⇔ 有归档挂在它下面 —— 没有"先注册空页面再塞内容"的状态。
- **新归档追加在末尾**（按 `created_at` 升序，同秒内用目录 mtime 定序）。插到最前
  会让刚归档的那一屏把别人挤下去，人得重新找自己刚才看的节点。
- **页面身份来自 `actions.page_url`**，不是 `frames.url`。`frames.url` 只存「该帧首个非空 URL」，
  同一帧 `goto` 到别的页面后它仍是旧值，拿它当页面身份会让整份 trace 的所有快照归到第一页
  （实测踩过，合成夹具覆盖在 `test_archives.py::test_manifest_carries_page_identity`）。
- **删 trace 不级联删归档**。归档根在 `traceview_data/archives/`，**不在** `traces/` 之下，
  因为 `delete_files` 会整目录删 `traces/{key}`。

⚠️ **资源名的字符集必须严格**（`[A-Za-z0-9._-]`，不能用"排除法"）：嵌套 iframe 是
`srcdoc="…"` 内联的，里面的 URL 已被 HTML 转义成 `…/abc123&quot;`。用排除法匹配会把
`&quot;` / `&gt;&lt;/div&gt;` 当成资源名的一部分 —— 真实 trace 上 7 个资源**全部**被判缺失、
改写出的地址也是坏的。回归：`test_archives.py::test_resource_names_survive_html_escaping`。

已知约束：

- 归档里的 `elements` 来自现有投影（`view/project.py`），只含**可交互元素 + iframe 容器**，
  不是全部 DOM 节点。要做"按 header/aside/弹框切分"，需要另一种包含结构容器的投影模式。
- 一份 1920×960 的富页面，归档约 7.9MB HTML + 27 个资源（实测 `open-codereview.ai` 文档站）。

### 读侧修复（P1：让存量 trace 也受益）

这四项改动**只动读侧与解析侧**，不依赖任何新录制数据，对已导入的 trace 同样生效
（解析层三项需调一次 `POST /api/traces/{id}/reparse`，见下）：

| 修复 | 依据 | 效果 |
|---|---|---|
| **L2b 真实 DOM 结构匹配** | 投影只保留可交互元素，真实点击常落在纯展示节点（`<span>快速开始</span>`）→ 前端红框能画、AI 说 `not_found`，同一数据两个相反答案 | 带 selector 的 action 命中率 **56% → 73%**；现有命中被否掉 **0** 条 |
| **CSS 按 mimeType 判定** | 扩展录制的资源条目叫 `resources/{sha1}`（无 `.css` 后缀），只按后缀判会让样式表整份丢掉 | `b4a30bc5` 的 `css_bundle` 0 → 2，未解析的跨域 `<link>` 2 → **0** |
| **单快照快路** | 扩展 trace 全是全量树（`ab005b51` 0/15 需整帧），为它读整帧是 12 倍浪费（703ms vs 57ms） | `ab005b51` 的 `/view` **1865ms → 84ms** |
| **解析层补 point / key / page_url** | `point` 在 `after` 事件上、`key` 在 `params.key` 上、`page_url` 只在 `frame-snapshot.frameUrl` 里，三处旧实现都没读 | 坐标 0→3 / 0→7 / 0→6；press 拿到 `Enter`；`page_url` 去重 1→3 / 2→3 / 5→7 |

**为什么必须有 `/reparse`**：导入按 sha256 幂等（重复上传直接返回、不重解析），
所以解析层的改进对**已导入**的 trace 不会自动生效。`write_trace` 现在也改成
真幂等（同一事务内先 `delete_trace_children` 再插入），否则 `ON CONFLICT`
只更新少数几列，新解析出的 `point` / `page_url` 会被**静默丢弃** ——
那正是"修好了但界面没变"的典型形态。

### 三种导入来源
同一个 `services_import.ingest_stream`，所以幂等（按 sha256）、原子（`.partial` + rename）、
缓存失效这三条不变量只实现一次：

| 来源 | 用在什么时候 | 边界 |
|---|---|---|
| `POST /api/traces`（multipart） | 浏览器拖拽 | 流式写盘 + 计数，超 `TRACEVIEW_MAX_TRACE_MB`（默认 512MB）→ 413 |
| `/import-path` | CI：zip 已在 agent 磁盘上 | 路径 `resolve()` 后必须在 `TRACEVIEW_IMPORT_ROOT` 内（未配置 = 该来源不可用） |
| `/import-url` | trace 归档在远端 | 只允许 http/https；**不禁止指向内网**（CI 常见形态），所以绑回环是前提 |

`trace_upload` MCP 工具是同一能力的 AI 侧入口（`url` / `path` 二选一）——
没有它，所有其它工具都拿不到新 trace 的 `trace_id`。

### 怎么产出一份 trace（`extension/`）

导入页默认你手上已经有 `trace.zip` 了，但真实情况下它得**先被录出来**。
两条路，解决的是不同问题：

| 路线 | 位置 | 优势 | 代价 |
|---|---|---|---|
| Playwright 脚本 | `context.tracing.start(screenshots=True, snapshots=True)` | 可重复、可进 CI、带完整 HAR（含响应正文） | 目标场景得能写成脚本 |
| 浏览器扩展 | `rebuild/extension/` | 人手操作也能录（点扩展 → 操作 → 停止） | 只有接口元数据、截图是采样、只录主帧 |

扩展的产出是 Playwright trace 的**子集**，所以解析 / 渲染 / AI 定位链路
直接复用，没有第二条代码路径。安装与限制见 `extension/README.md`；
导入页上的「怎么产出一份 trace」卡片给的是同一份信息。

扩展与后端的契约只有两处，由 `tests/test_extension_contract.py`
**用 node 真跑扩展 JS** 再喂给导入链路来守（不是用 Python 复刻格式——
那样插件改了测试不会红）：

- `recorder/trace-builder.js` → `trace.trace`（`before` / `after` /
  `frame-snapshot` / `screencast-frame`）
- `recorder/resources.js` → `trace.network` + `resources/{sha1}`

`tests/extension_e2e.py` 是更重的一层：真 Chrome 加载扩展、真录一段页面、
真上传，然后逐项核对坐标 / `key` / 截图字节 / `is_api`。

### 部署后怎么把扩展发给别人

服务一旦部署到别的地址，「去仓库找 `rebuild/extension/`」就不成立了 ——
使用者手上没有仓库。所以后端直接出包：

```bash
curl -OJ http://<你的地址>:9411/api/extension/zip   # 文件名 trace-recorder-<版本>.zip
```

**「预配置」指什么**：包里的 `popup.js` 那行 `DEFAULT_SERVER` 被改写成
**下载时请求的地址**（`request.base_url`），装好后 popup 里的平台地址已经是对的，
不用手填。改写发生在**请求时**（`traceview/api/services_extension.py`），
所以同一份代码部署到任意地址都不需要额外构建产物。
反代没透传 `X-Forwarded-*` 时，用 `?server=https://对外地址` 显式指定。

包里还有一份 `安装说明.txt`（解压后就在眼前）；`.pem` / `.crx` 被排除 ——
手工「打包扩展程序」会在目录里留私钥，打进下载包等于把扩展身份发给所有人。

**为什么没有「一键安装」**：这不是实现没做，是 Chrome 对自部署服务没有这条路。

| 方式 | 谁来做 | 一键？ | 代价 |
|---|---|---|---|
| 应用商店上架 | 你 | ✅ 真一键 | $5 开发者账号 + 人工审核（数天）+ 公开 HTTPS + 隐私说明；每次更新都要再过审 |
| 企业策略强装 | 组织管理员 | ✅ 装完无感 | 需托管浏览器（`ExtensionInstallForcelist` 经注册表/GPO 下发）+ 自建 `.crx` 与更新清单；个人做不到 |
| **加载已解压**（本项目的做法） | 每台机器一次 | ❌ 四步 | 无额外成本；但**开发者模式不能关**，关掉 Chrome 会禁用未打包扩展 |
| `--load-extension` 启动参数 | — | ❌ | **Chrome 品牌版已移除该开关**（Chromium / Chrome for Testing 仍可用），实测 Chrome 156 传了也不加载 |

前两条一句话总结：想要"商店级一键"就得**公开上架**（要审核），
想要"组织内自动装"就得**有管理员的浏览器**（要策略）。两者都不在
"拷一个 zip 到服务器"能覆盖的范围内。

顺带回答一个装机时一定会看到的疑问：`host_permissions` 里的 `<all_urls>`
不是要收集浏览记录，而是录制时必须能看到**任意站点**发出的接口请求
（`webRequest` 按 host 权限过滤）。换成白名单就没法录你没预先声明的站点了。

### MCP 两档权限（档位在数据库里）

档位与"工具属于哪档"是**数据库数据**（`mcp_tiers` / `mcp_tool_tiers`），
不是 Python 常量。代码只提供首次初始化默认值（`store/mcp_registry.SEED_*`，
仅在表为空时写入），之后改库即生效、不用重启。

| 档位 | scope | 工具数 | 内容 |
|---|---|---:|---|
| 只读 · 最精简 | `trace:read` | 5 | `list_steps` `get_view` `list_pages` `get_page` `get_region_elements` —— 只解决「哪一步、哪个页面、哪块、里面有什么」 |
| 全部工具 | `trace:full` | 12 | 加上前后差异、日志、截图、接口清单/正文、上传、**写标注** |

三个设计决定：

- **档位是阶梯**：`sort_order` 越大权限越大，授权时写入"该档 + 所有更低档"的 scope，
  所以工具只记一个"最低档"，可用性由 scope 蕴含推出。
- **同一个 URL**：`/mcp`，档位跟着 token 走。不能按路径分档——那会让客户端把档位
  写死进配置文件，改档就得改配置。
- **两层门禁**：`tools/list` 过滤 + `tools/call` 拒绝。只拦 list 会被"手工构造调用"
  或"授权前缓存了列表"绕过。越档返回 `result.isError=true`（HTTP 仍 200）——
  MCP 客户端看的是 isError，改成 403 会被当成传输故障去重试。

**默认身份**：启动时自动生成一个 `tv_` 前缀的 token（档位 `full`），
所以不走 OAuth 也能直接调。它明文存在 `mcp_default_token` 表里——
因为它的用途就是"显示给人复制"；OAuth 发出去的 token 一律只存 `sha256`。

```bash
# 换发（旧值立刻失效）
curl -X POST http://127.0.0.1:9411/api/mcp/default-token/rotate
# 环境变量优先：设了 TRACEVIEW_MCP_DEFAULT_TOKEN 时上面这个接口会返回 409
```

**重置档位到默认值**：清空 `mcp_tiers` 后重启（`DELETE FROM mcp_tiers;`）。

### OAuth 授权流程

```
客户端 → POST /register（DCR，RFC 7591）     → client_id + client_secret
      → GET  /authorize?…PKCE…               → 302 /oauth/consent?id=<nonce>
      → 浏览器选档、点「授权」                → 302 redirect_uri?code=…&state=…
      → POST /token（code_verifier，S256）    → access(8h) + refresh(30d)
      → POST /mcp  Authorization: Bearer …    → 按 scope 过滤工具
```

授权页是**服务端渲染的 HTML**（`api/mcp/consent_html.py`），不依赖前端构建——
鉴权路径不能因为"dist 没同步"就打不开。

五条安全性质，各自对应一处实现（`tests/test_oauth.py` 逐条断言）：

| 性质 | 在哪 |
|---|---|
| 授权码单次消费 | `oauth_store.take_code`（取走即删） |
| nonce 单次消费，但 GET 只 peek | `peek_pending` / `take_pending` —— GET 就取走会让"点授权"永远报失效 |
| token 只存 sha256 | `oauth_store.save_token` |
| 刷新不扩权、且轮转 | `exchange_refresh_token` |
| 默认 token 常量时间比较 | `mcp_registry.matches_default_token` |

`TRACEVIEW_MCP_OAUTH=false` 是逃生舱：第三方客户端与 SDK 版本不兼容时，
`/mcp` 无鉴权直连（风险是"本机谁都能调"）。此时 `tools/list` 返回全部工具。

### 调用统计（`/api/mcp/stats`）

每次 MCP 工具调用记一行到 `mcp_calls` 表，页面上是「调用统计」Tab。

```
GET    /api/mcp/stats?window=1h|6h|24h|7d|30d|all   → 次数、逐工具、序列、失败分类
DELETE /api/mcp/stats                               → 清空
```

采集点只有**两处**，都在 `call_tool` 上：

| 入口 | `source` | 说明 |
|---|---|---|
| `TieredMCP.call_tool` | `mcp` | 真协议。**档位拒绝也记在这里**，不记就看不到"客户端在撞墙" |
| `routes_mcp.call_tool` | `http` | `/mcp/ai` 调试面。参数写错、未知工具都在这一类 |

四个刻意的设计决定：

- **一行 = 一次调用**，不是参考实现那种 `/track` + `/event` + `/error` 三份事件流。
  扇形图按调用次数计数，拆三条会让分母翻三倍——那会造出一个说谎的指标。
  三类语义由 `result` / `error_type` / `error_message` 三个字段承载。
- **后台线程写库，队列满就丢**（`store/call_stats.py`）。工具实现是同步的、
  跑在 `anyio.to_thread` 里，没有事件循环可用，所以用「daemon 线程 + 有界队列」
  代替参考实现的 `create_task` + `Semaphore`。写库连接 `busy_timeout=200ms`
  （主连接是 5s）——**统计没有能力拖慢被测请求**。丢弃数如实出现在页面和 `/api/health`。
- **只记次数，不记跨工具合并的耗时**。`list_steps` 15ms 与 `get_view` 冷启动
  2.5s 差两个数量级，合并出来的均值不描述任何一次真实调用；分位只在单工具内算，
  且 p50 需 n≥5、p95 需 n≥20，否则返回 `null`（3 个样本算出的 P95 只是最大值）。
- **不记 `client_ip`、返回体、返回体大小、参数明文**。前两者恒等或无分析价值，
  后者要重序列化会拖慢被测对象。`args_summary` 只留白名单摘要：`url` 去掉
  query（常带 token）、`path` 只留 basename、敏感键名一律 `***`。

保留 20,000 行（约 2.5MB），每 500 次写入机会式裁剪，不需要人工维护。

**采集默认关闭**，只有应用 `lifespan` 里的 `call_stats.start()` 打开。
这条边界很重要：`routes_mcp.call_tool` 既被 HTTP 请求调用，也被测试直接当函数
调用（`tests/test_mcp.py` 的三条负向用例：`nope` / `trace_id:"abc"` / `mode:"tiny"`）。
若"用到就自动启动"，**每次跑 pytest 都会往真实业务库写三条失败记录**，统计页
于是看起来像"接口一半在报错"，而工具其实全是好的。

**调用方写错的工具名不进统计主表**：`by_tool` 里带 `known=false`，另由
`unknown_tools` 汇总。扇形图与数据表只画 `known=true` 的真实方法——否则分母
被无效调用撑大、每个真实方法的占比被稀释，看起来还像系统里真有这些接口。
页面单独给一块说明「有 N 次调用用了不存在的工具名」。

**`error` 不等于"工具不可用"**。台账把失败调用也如实记下来（越档拒绝、参数写错、
trace 不存在、未知工具），因为这本身就是要看的现象。页面在失败分类下写明：
这些都是调用方的问题。用合法参数实测，12 个工具全部可调（其中 5 个是
URL 级页面工具，见 [`docs/mcp-pages.md`](docs/mcp-pages.md)）。


**截图的一个硬约束**：走的是 trace 里 Playwright 自己录的 `screencast-frame`，
不是服务端渲染 HTML 再截。好处是像素真实、零渲染成本（单帧 24KB，26ms），
坏处是**只有开了 `screenshots` 的 trace 才有**——实测 6 个真实样本里 3 个是 0 帧
（`ab005b51` / `32e052e5` / `b4a30bc5`），这些会返回 404 `no_screencast`。
另一个只有 2 帧（`7d055c01`），基本等于没有。

**三个相位**不是都有：`before` / `after` 几乎每步都有，`input`（"正在输入时"
那一份 DOM）只在有输入的动作上录——实测 `53bb7b12` 是 17/69 个动作、
`5a02c4ee` 是 8/42、`ab005b51` 和 `b4a30bc5` 是 0。`/context` 的 `phases`
字段给出真实条数，前端据此禁用页签。

帧与动作的差写进 `delta_ms`：页面静止时 Playwright 不出新帧，所以差值可以到几百
毫秒甚至十几秒（实测 `dblclick` 的 before 帧差了 −14.9s）。判断"这张图能不能代表
那一刻"请看这个字段，而不是假设它是精确帧。

**接口请求来自第二份记录** `trace.network`，与 `trace.trace` 无关，覆盖度差异更大：

| 样本 | 请求数 | 接口(xhr+fetch) | 有请求头 |
|---|---:|---:|---|
| `5a02c4ee` | 394 | 101 | 全有（31MB 响应体） |
| `53bb7b12` | 306 | 94 | 全有 |
| `7d055c01` | 2 | 1 | 有 |
| `b4a30bc5` | 29 | **0** | **没有**（老格式只存 URL/状态/size） |
| `ab005b51` / `32e052e5` | **0** | 0 | 连 `trace.network` 都没有 |

所以界面和 MCP 都必须能说"这份没记请求头"/"这份没有网络记录"，而不是把缺失
显示成 0 个接口。清单里 `size = -1` 表示重定向无正文；`rel_ms` 是相对首个请求的
时刻（原始 `_monotonicTime` 在不同 trace 里既有单调毫秒也有 epoch 毫秒，不能跨份比较）。

---

## 明确不做

标注 · 漂移 · locator 库 · 覆盖率 · 归档 · filmstrip · 代码生成 · AI agent ·
插件体系 · `project_id`（第一阶段砍掉）· 用户名密码登录（这里做的是**同意闸门**
而不是身份认证）· 多租户 · 档位编辑界面（改库即可）

`/mcp/ai` 是 **HTTP 工具面**（tools/list + tools/call 的原料）+ 无鉴权调试入口；
`/mcp` 才是**真 MCP 协议端点**（Streamable HTTP + OAuth）。

## 依赖

`rebuild/` 没有锁文件，依赖由环境提供。MCP 部分需要 **`mcp>=2.1,<3`**
（2.x 里 `FastMCP` 已改名 `MCPServer`；1.x 会 import 失败）。
缺失时服务照常启动，`/api/mcp/config` 报 `available:false` + 原因，`/mcp` 返回 404。

## 已知限制

1. **未用真实第三方客户端验证过 OAuth**：只用 SDK 的授权服务器实现 + 裸 JSON-RPC
   走通了全流程（`tests/test_oauth.py`、`tests/test_mcp_server.py`）。
   Claude Desktop / MCP Inspector 的客户端侧行为无法在本机排除，
   所以留了 `TRACEVIEW_MCP_OAUTH=false` 这个逃生舱。
2. **本机任何进程都能 `POST /register`**，再诱导用户点同机的授权页。回环是唯一
   边界；绑 `0.0.0.0` 时 SDK 强制 issuer 用 https，但"谁都能点同意"仍成立。
3. **改库直接改变权限，没有审计日志**（只有 `mcp_tool_tiers.updated_at`）。
   要审计得另加一张表。
4. **`/import-url` 不禁止内网地址**（CI 的常见形态就是同机另一个服务）。
   这是刻意的，代价是它成为一个 SSRF 面——绑回环是本功能的前提。
5. 档位是**阶梯**（高 ⊇ 低），所以 `mcp_tool_tiers` 每个工具只有一行。
   将来若要"非阶梯档位"（例如只有接口权限的档），需改成多行 `(tool, tier)`。
6. **统计的丢弃计数是进程级的**（重启归零），且只在队列满/写库超时时增加。
   它不会因为"数据库后来被清空"而回退——`dropped` 说的是"采集侧丢了多少"，
   不是"表里少了多少"。两者语义不同，混用会得出一艘忒修斯之船。
7. **统计不覆盖传输层**：`duration_ms` 是工具执行耗时，不含客户端↔服务的
   HTTP/JSON-RPC 开销（同机回环通常 <5ms）。用它算"端到端延迟"会偏小。
8. **`get_view` 存在真实的冷启动长尾**：实测单次最高 2537ms（帧解析进缓存），
   中位 36ms。统计页的对数刻度就是为了让这个长尾和其余 58 次同框可见——
   线性刻度下它会顶到天花板，把别的点全压成一条线。
9. **浏览器扩展只录单标签页的主帧**：多标签页会把两个页面的全量 DOM 树挤进
   同一个 `frame@main`，坐标与元素静默错配；iframe 内的元素也录不到。
   多标签页需要「每 tab 独立 `page@`/`frame@` 身份」的另一套协议。
10. **扩展的接口只有元数据，没有响应正文**：拿正文需要 `chrome.debugger`，
    会在页面顶部挂「正在调试此浏览器」横幅并与用户 DevTools 互斥。
    要看正文请用 Playwright 脚本录制（自带完整 HAR）。
11. **扩展截图是采样不是逐帧**：`captureVisibleTab` 被 Chrome 限制 2 次/秒，
    节流到 600ms；会话上限 120 帧 / 8MB。判断一张图能不能代表某一步请看
    `delta_ms`，不要假设它是精确帧。
12. **扩展装一次要四步，且开发者模式要一直开着**：Chrome 没有给自部署服务留
    "一键装"的路子（商店要审核、策略要管理员、`--load-extension` 已从 Chrome
    品牌版移除）。`GET /api/extension/zip` 只省掉"填平台地址"这一步，
    省不掉"加载已解压"。

---

## 数据目录不进版本库

`rebuild/traceview_data/` 含 DB 与原始 zip，已在 `.gitignore` 中排除。
