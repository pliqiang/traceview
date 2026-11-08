# trace_mcp_v2 当前架构现状（实测基线）

> 文档性质：**现状描述**，不是重构方案。所有结论来自 2026-11-07 对本仓库的
> 代码通读 + 真实数据实测（本地 9400/5173 起服、`traces/db/trace_viewer.db`、
> `traces/uploads/*.zip` 原始文件、独立复跑解析器）。
> 凡标注「实测」的数字，均可在本机复现；未实测的一律标注为「读码」。
>
> 与既有文档的关系：`doc/high-level-design.md` 是**设计声明**（其状态行仍写
> "待用户确认（门禁）"），本文件记录**已经落地的实际形状**，两者不一致处在
> 第 7 节逐条列出，不做取舍判断。

---

## 1. 事实底数（实测）

### 1.1 代码规模

| 区域 | 文件数 | 行数 |
|---|---:|---:|
| `backend/` 合计 | 204 | 24,683 |
| ├ `backend/api/` | 33 | 1,554 |
| ├ `backend/services/` | 81 | 11,424 |
| ├ `backend/repos/` | 19 | 2,840 |
| ├ `backend/pipeline/` | 12 | 1,838 |
| ├ `backend/kernel/` | 9 | 1,237 |
| ├ `backend/facades/` | 9 | 583 |
| └ `backend/infra` + `db` + `data` + `middleware` | — | 6,943 |
| `plugins/` | 40 | 3,343 |
| `mcp_server/` | 25 | 2,241 |
| `cli/` | 9 | 690 |
| `frontend/src/` | 236 | 28,975 |
| `tests/` | 202 | 31,542 |

生产代码（backend+plugins+mcp_server+cli）≈ 31.0k 行，测试 31.5k 行，
测试/生产 ≈ **1.02**。

### 1.2 按竖切看代码分布（同一功能链路的实际体量）

| 竖切 | 行数 |
|---|---:|
| 解析 + 导入（`pipeline` + `services/ingest`） | 3,531 |
| 快照/元素（`services/snapshot`） | 2,734 |
| 标注/漂移/AI（`services/annotate`） | 4,748 |
| 插件（8 个） | 3,343 |
| 内核 + 门面 + 装配 | 2,369 |
| API 层 | 1,554 |
| MCP 层 | 2,241 |
| 基础设施（infra/db/repos/data/middleware） | 6,943 |

### 1.3 暴露面

| 面 | 数量 | 来源 |
|---|---:|---|
| REST 端点 | **144** | `app.openapi()["paths"]` 实测 |
| MCP 工具 | **68** | `ToolSpec(` 声明数 |
| MCP 端点 | 4 | `/mcp/ai` 34、`/mcp` 56、`/mcp/read` 29、`/mcp/full` 68（`endpoint_tool_counts()` 运行时统计） |
| 前端路由 | 11 | `frontend/src/routes/*.tsx`（含 `__root`、以及 `annotate` / `timeline` 两个重定向壳） |
| 前端 Query hook 文件 | 25 | `frontend/src/lib/api/hooks/` |
| DB 表 | **26** | `schema.py` `CREATE TABLE` |
| Schema 版本 | **34** | `CURRENT_SCHEMA_VERSION = 34`，库内 `user_version = 34` |

### 1.4 质量门禁现状

| 门禁 | 结果 |
|---|---|
| `uv run pytest` | 1777 passed / 2 skipped / 1 deselected，83s |
| `uv run pytest tests/arch/` | 52 passed，19s |
| `python scripts/verify_guards.py` | 42/42 通过（含 37 条反向验证，76s） |
| `.github/workflows/checks.yml` | backend: arch → ruff → mypy(kernel+plugins) → 全量 pytest；frontend: `tsc --noEmit` → build |

测试与护栏本身是健康的（全绿、且护栏确实咬得住）。**但它们是"结构合规"的
证据，不是"主线正确"的证据** —— 第 7 节的缺陷全部逃过了这 1777 个测试。

---

## 2. 设计框架：三层 + 消费入口

### 2.1 分层（设计声明）

```
Layer 2  plugins/            8 个扩展点插件（可卸载）
Layer 1  backend/facades/     7 个门面（冻结，仅 bug 修复）
Layer 0  backend/kernel/      内核（冻结，设计目标 ≤350 行）
消费入口  api/  mcp_server/  cli/   —— 不属任何层
```

门面清单（`facades/__init__.py` 实测 7 个）：`db / repos / ingest / storage /
snapshot / annotate / mcp`，合计 583 行。

插件清单（8 个）：`monitor(688) / archive(728) / codegen(576) / collections(446) /
flows(315) / cleanup(246) / insights(243) / notify(96)`。

### 2.2 装配时机（读码）

全部发生在 **`backend/main.py` 模块导入期**（`main.py:62-90`），而非 lifespan：

```
导入 backend.main
  → 建 Context()
  → register_all(ctx)                 # 7 门面
  → PluginManager(plugins/).load_all(ctx)
  → sync_plugin_tools(ctx, 4 个 mcp 实例)   # 必须在 app 启动前，FastMCP 启动后不能增删工具
  → set_runtime_context(ctx)
  → try/except 包裹：装配失败 → 记 exception，服务以无插件模式启动
```

`_resolve_monitor_middleware()`（`main.py:93`）再从 ctx 取中间件类，
取不到就不挂埋点 —— 这是唯一一处"插件缺席 → 行为降级"的显式接线。

### 2.3 实际分层强度（实测，与设计对照）

| 检查项 | 设计期望 | 实测 |
|---|---|---|
| 内核行数 | ≤ 350 | **1,237**（其自身模块合计），另有 `_events_ext 124` |
| 消费入口是否经门面 | 是 | **否**：`api/` 与 `mcp_server/` 对 `get_runtime_context` / `plugin_service` **零命中**；它们直接 import `backend.services.*` |
| 插件是否只经 `ctx.<门面>` 用主干 | 红线 | **AST 实测：`ctx.<门面>.<方法>()` 全局只有 1 处**——`plugins/cleanup/service.py:151` 的 `ctx.ingest.soft_delete_trace`。插件在 `ctx` 上真正调用的是内核方法的：`provide` 12、`effect` 8、`on` 5、`emit` 1 |
| 插件实际依赖主干的方式 | 经门面 | **`from backend.*` 共 92 处**：`services` 29 / `db` 13 / `repos` 12 / `common` 11 / `errors` 11 / `settings` 6 / `data` 5 / `infra` 4 / `kernel` 1 |
| 主干是否 import 插件 | 禁止 | 静态扫描为 0；主干经 `use_cases/*.py` 等处的 `plugin_service(key)` 共 **19 处**取插件能力（另 `infra/job_queue/queue.py:276,288` 2 处） |

结论（描述，非评价）：**门面层当前不是"全系统的统一入口"**。
`api/` / `mcp_server/` / `cli/` 走 `services` 直连；插件侧虽声明 `inject=["db", ...]`，
但 92 处主干引用里**只有 1 处**真的走了 `ctx.<门面>`，其余是普通 import。
即：**跨层约束目前是由"import 白名单 + 标记"静态维持的，不是由运行时容器维持的。**

---

## 3. 五步主干链路：声明的形状与实现落点

设计基线（`high-level-design.md` §3.1）定义主干为 5 步：解析 → 落盘 → 聚合页面
身份 → 提取元素 → 标注。实际落点：

```
①  trace.zip
      backend/pipeline/parser.py            parse_trace_zip / TraceZipStreamParser
      backend/pipeline/trace_network_parser.py   网络侧解析（不进 DB，落文件）
      backend/pipeline/screencast_parser.py       filmstrip 帧（按需读，不入库）
      backend/pipeline/trace_format_detector.py   playwright / cdp 格式判定
      ↓
②  落盘（两条并行的持久化）
      DB:   actions / snapshots（元数据）
      FILE: traces/data/{trace_key}/trace.trace、trace.network、resources/
            traces/data/snapshots/{trace_key}/...  （gzip，见 §5.2）
      入口: backend/pipeline/importer.py（状态机 + 桶锁 + 备份回滚）
      ↓
③  page_registry（页面身份聚合）
      backend/services/snapshot/page_registry.py
      key = (project_id, site_host, page_pattern)，pattern 做过 :id 归一
      由 importer 的 post-import hook 触发（`_index_phase`）
      ↓
④  元素提取
      backend/services/snapshot/snapshot_element_extractor.py
      输入是"已展开"的 Playwright snapshot 节点树，不是 HTML 字符串
      ↓
⑤  标注 / 定位器 / 漂移
      backend/services/annotate/*  → element_annotations / page_element_locators
```

**注意 ③④ 之间没有持久化的"元素表"**：元素是**读时计算**的
（`_collect_elements_from_root` 每次从快照节点树遍历）。DB 里只有
`page_registry.element_count` 这一个**冗余计数**列，以及标注命中过的
`page_element_locators`（增量扫描产物）。

实测：从真实快照（`snapshots/5a02.../...before.json.gz`，解压 2.5MB）提取，
**112 个可交互元素**，路径可用；但 `page_registry.element_count` 在导入后
**恒为 0**（20 个页面中 13 个为 0，其余来自显式 locator 扫描）—— 见 §7.4。

---

## 4. 导入链路（最复杂的一环）

### 4.1 状态机

```
queued → hashing → parsing → indexed → ready
                                  ↘ ready_partial（资产抽取失败）
              ↘ failed_terminal（重导入失败时恢复 prior-ready 备份）
```

实现：`pipeline/importer.py`（785 行），`ImportStatus` 在
`pipeline/import_status.py`。

关键机制（读码确认）：

- **桶锁**：`_get_bucket_lock(trace_key)`，同 trace_key 并发导入串行化，
  避免失败方回滚掉并发成功方的数据（`importer.py:444`）。
- **prior-ready 保护**：重导入失败时不删既有数据，只把本次 import 标失败
  （`importer.py:452, 514`）。
- **备份/回滚**：`_bak_import_{actions,snapshots,page_snapshots,trace_events}`
  四张 TEMP 表，失败时整表还原。
- **流式与批量双路径**：`import_streaming_parse=True`（默认）走
  `TraceZipStreamParser`，按 500 行批次落盘；否则走 `parse_trace_zip` 一次性解析。
- **终态守卫**：`_finalize_phase` 已提交 READY 后，后续 hook 抛异常不得把
  状态改回 failed（`importer.py:508-513`）。

### 4.2 解析器实际能读到的字段（实测）

以 `traces/uploads/5a02...zip`（真实 Playwright trace，`trace.trace` 6.7MB）为例：

| 事件类型 | 条数 | 解析器处置 |
|---|---:|---|
| `before` | 42 | → actions 主记录 |
| `after` | 42 | → 回填 end/duration/error/point |
| `frame-snapshot` | 240 | → snapshots |
| `screencast-frame` | 286 | 不解析（filmstrip 按需读 zip） |
| `console` | 47 | → trace_events |
| `input` | 34 | 只取 point，**`inputSnapshot` 被丢弃** |
| `log` | 315 | **完全丢弃**（`parser.py` 无 `log` 分支） |

`before` 事件真实载荷（实测一条）：

```json
{"type":"before","callId":"call@27","startTime":5500.182,
 "class":"Frame","method":"click",
 "params":{"selector":".privacy-agreement .ant-checkbox-wrapper input >> nth=0", ...},
 "pageId":"page@c114...","beforeSnapshot":"before@call@27"}
```

- **没有 `frameId`**（42 条 before 事件中 0 条有）→ `actions.frame_id` 恒为空
  （实测 131 行中 111 行为空）。
- **有 `title`**（42 条中 5 条，如 `"Double click"`）→ **解析器不读**，
  `actions` 表也没有 `title` 列。
- **有 `class`**（`Frame` / `Page` / `BrowserContext`）→ 解析器不读。

---

## 5. 数据模型

### 5.1 表清单（26 张，v34）

**主干**：`projects` `traces` `trace_imports` `actions` `snapshots`
`page_registry` `page_snapshots` `element_annotations` `annotation_evidence`
`page_element_locators` `trace_events` `app_config`

**插件自有**：`page_flows` `page_flow_items`（flows）、`page_collections`
`collection_hosts`（collections）、`page_snapshot_archives`（archive）、
`cleanup_policies` `cleanup_runs`（cleanup）、`auto_archive_rules`（archive）、
`code_generation_log`（codegen）、`monitor_samples` `monitor_alerts`（monitor）、
`analysis_jobs`（insights）、`cli_runs`、`mcp_pending_actions`（MCP 写拦截）

### 5.2 快照的三层存储（关键设计，实测）

```
zip 内                    DB snapshots 行           磁盘 gzip
frame-snapshot 事件  →   (trace_key, action_key,   →  {trace_key}/{action_key}/{phase}.json.gz   ← 主帧
                          phase, frame_id)          →  {trace_key}/frames/{frame_id}/{phase}.json.gz ← 子帧
```

`storage.snapshot_ref()`（`data/storage.py:203`）用 `action_key` 分目录；
`storage.frame_snapshot_ref()`（`data/storage.py:207`）**只用 `(trace_key, frame_id, phase)`**
—— 没有任何能区分"同一个 frame 在同一 phase 上的第 N 次快照"的成分。

Playwright 的快照是**增量 diff**：实测首个快照 `["HTML", {}, ...]` 是全量，
后续 `[[1, 2010]]`、`[[32, 11]]` 是引用节点。展开逻辑在
`services/snapshot/snapshot_storage.py`（`expand_node` / `FrameSnapshotStorage`），
`_load_from_trace_trace()`（同文件 :78）会回读 `traces/data/{trace_key}/trace.trace`
补全序列 —— 因为磁盘上条目比原始 trace 少。

---

## 6. 关键机制

### 6.1 事件总线（单一）

```
主干 annotate/locator/importer → infra.events.publish(DomainEvent)
   → kernel 总线 emit(kind, event)
       ├ 主干 handler（经桥接，收 DomainEvent）
       └ 插件 handler（ctx.on，随 fiber 作用域注销）
```

`DomainEvent` 的**字段**（`page_id` 等）与 `.payload` 是两处；取错会静默 return、
无异常无日志。护栏 35 用行为断言守这一点。

### 6.2 插件协议

`plugins/<name>/plugin.py` 内 `apply(ctx)` + `inject` + `EMBED_POINT` +
`REQUIRED=False`；可选 `MCP_TOOLS`。
`backend/plugins/manager.py`（11.3KB）负责加载、依赖挂起、`REPLACEABLE_SERVICES`
替换（白名单仅 `{"insights"}`）、卸载回落。

### 6.3 MCP 四档端点

`mcp_server/server.py::build_mcp(caps, ai_essential_only)` 建 4 个 FastMCP 实例，
`main.py:133-143` 手工 `streamable_http_app()` 后 `Route` 挂载。
工具用 `ToolSpec` 声明式注册（`tool_registry.py`），`heavy=True` 走 4 并发重信号量。

### 6.4 缓存失效注册

新增缓存必须模块级 `register("<名字>", <失效函数>)` +
`infra/cache_bootstrap.py::_CACHE_MODULES` 补一行；
`tests/test_effect_registry.py` 扫描所有含 `LRUDict(` / `@lru_cache` 的模块，
漏注册即变红。

### 6.5 事务与连接

thread-local 连接 + WAL；写操作必须 `with transaction(conn)`（嵌套自动转
SAVEPOINT），禁止手动 `conn.commit()`；`conn=UNSET` 声明 + `resolve_conn`，
禁止 `conn or get_db()`。

---

## 7. 实测：设计声明与落地形状的偏差

以下每条都在本机复现过，附最小证据。**只列事实，不做取舍**。

### 7.1 快照在入库时静默丢失（实测 240 → 162）

用当前代码、真实 zip、真实 schema，在临时库跑完整持久化路径：

```
解析产出 snapshots:  240   (before 73 / input 92 / after 75)
待写入行:            240
DB 实存:             162   (before 73 / input 14 / after 75)
静默丢失:             78
```

机制（读码 + 数据双向确认）：

1. `schema.py:112` 定义 `UNIQUE(trace_key, action_key, phase, frame_id)`；
2. `importer.py:225` 用 `ON CONFLICT(...) DO UPDATE SET` —— **不是 IGNORE，是覆盖**；
3. 同一 `call` 在同一 `phase` 上有多次快照（Playwright 用时间戳区分），
   `input@call@111` 一条就出现 **81 次**（3 个 frame × 27 次），键完全撞上；
4. 结果：`input` 92 → 14，`after`/`before` 因为恰好一条一比一而幸存。

生产库同形：trace 1 声明 `snapshot_count=240`，`snapshots` 实存 162。

**同一根因的第二处**：子帧 gzip 路径 `frame_snapshot_ref` 只用
`(trace_key, frame_id, phase)` —— 实测 trace 1 的 2 个子帧目录各只有 3 个文件，
而 DB 里对应 `(frame_id, phase)` 有 20 / 19 / 3 行，**20 行共享 1 个文件**
（`count(distinct storage_ref) = 1`）。

**已有的补救**：`snapshot_storage._load_from_trace_trace()` 从
`traces/data/{trace_key}/trace.trace` 回读全量序列来对齐 delta 索引。
即：**磁盘上的 gzip 不足以重建快照，必须依赖原始 trace.trace 留存**。

### 7.2 `api_name` 字段在新格式 trace 上恒为空（实测 42/42）

`parser.py:380` 与 `:492` 读 `data["apiName"]`。实测各 zip：

| zip | before/after 条数 | 含 `apiName` |
|---|---:|---:|
| `5a02...`（Playwright 1.61） | 84 | **0** |
| `53bb...` | 138 | **0** |
| `b4a3...` | 8 | 4（旧格式） |
| `32e0...` | 16 | 8（旧格式） |
| `demo-trace.zip` | — | 0（11/11 为空） |

`5a02...` 的 before 事件有 `class: "Frame"` 和 `method: "click"`，**没有 `apiName`**。
旧格式（手写/老版本录制）才有 `apiName: "page.click"`。

消费方：`ai_flow_service.py:84/92/114`、`failure_fix.py:117`、
`insight_failure_summary.py:107`、`trace_diff.py:19`、`search_service.py:159`
—— 全部优先读 `api_name`，多数有 `or method` 兜底；`search_service` 用
`api_name LIKE ?` 检索，该维度在新 trace 上恒不命中。

`actions` 表**无 `title` 列**，解析器也不读 `before.title` —— 5 条人类可读的
`"Double click"` 类标签被丢弃。

### 7.3 `page_snapshots` 只保留主帧的一条（实测 340 → 142）

`schema.py:166` 定义 `UNIQUE(page_id, trace_key, snapshot_name)`。
同一 `snapshot_name`（如 `before@call@19`）会在多个 frame 各出现一次，
插入用 `INSERT OR IGNORE`（`snapshot_repository.py:363`）→ 子帧条目被丢弃。

实测 trace 2：`snapshots` 340 行（主帧 142）→ `page_snapshots` 142 行，
比例 0.42；trace 1：162 → 80，比例 0.49。

### 7.4 `element_count` 在导入后不写，覆盖率分母为 0

`page_registry.element_count` 只有 `update_scan_metadata()` 一个写入点
（`page_registry.py:145`，被 locator 扫描调用）。导入链路不调用它。

实测 20 个页面：13 个 `element_count = 0`，其中 5 个页面**已有标注**
（page 1 有 6 条、page 3 有 2 条、page 4 有 10 条、page 5 有 4 条、page 10 有 4 条）。
`compute_coverage_pct(annotated, total)` 在 `total <= 0` 时返回 `0.0`
（`coverage_service.py`），故这些页面覆盖率显示 0%。

### 7.5 生产库里的"空表"与"历史遗留"

| 表 | 行数 | 说明 |
|---|---:|---|
| `trace_events` | **0** | 该表是 v33 引入；本机 8 个 trace 中 7 个在 v21/v23/v32 时导入。**新导入会写入**（实测 demo-trace 导入后 6 条 console/dialog） |
| `page_flows` / `page_flow_items` | 0 / 0 | 插件未被使用 |
| `code_generation_log` / `cleanup_*` / `auto_archive_rules` | 0 | 同上 |
| `analysis_jobs` | **4,237** | 其中 4,226 completed、4 running（最早 2026-07-26，长期未收尾） |
| `cli_runs` | **7,191** | 4,161 exited / 1,510 failed / 1,515 stopped / 5 running（最早 2026-08-01） |
| `mcp_pending_actions` | 179 | 写拦截历史 |
| `page_registry` | 20 | 其中 1 行 `last_trace_key` 指向不存在的 trace（page 15, example.com） |

`analysis_jobs` 与 `cli_runs` 的体量与时间分布（9/15、9/16 单日 800–1,500 条）
说明这两张表承载了大量自动化/测试流量，而非人工使用轨迹。

### 7.6 端点数与文档声明的差异

| 项 | 声明出处 | 声明值 | 实测值 |
|---|---|---|---|
| REST 端点 | `doc/high-level-design.md:109` | 135 | **144**（`app.openapi()["paths"]`） |
| MCP 工具 | AGENTS.md / 设计基线 | 68 | 68 ✅ |
| DB 表 | AGENTS.md | 26 | 26 ✅ |
| Schema | AGENTS.md（6 处） | v33 | **v34**（`backend/db/schema.py:4 CURRENT_SCHEMA_VERSION = 34`，库内 `user_version = 34`） |
| 前端路由 | — | — | 11 个 `.tsx`（含 `__root` 与 2 个重定向壳 `annotate` / `timeline`） |

### 7.7 软删除的文件侧行为

`trace_service.soft_delete_trace()` 删 `actions/snapshots/page_snapshots` 行、
清 `page_registry` 末引用、删 `trace_imports` / `analysis_jobs` 关联行。
实测三个已软删 trace（id 3/5/7）的 `traces/data/{key}/` 与 `uploads/{key}.zip`
**均已不在** —— 文件侧清理在别处或历史版本完成，当前函数体内**没有**文件删除调用。

---

## 8. 约定清单（现行，可直接查阅）

### 8.1 分层约定

| 项 | 约定 |
|---|---|
| Service 层 | 纯同步函数；入参出参原生类型；错误抛 `AppError`；`conn=UNSET` + `resolve_conn`；写包 `transaction(conn)` |
| 数据访问 | SQL 集中在 `repos/*_repository.py`（19 个）；跨表聚合可直接写 SQL |
| Pydantic | 只在 `api/`（`models.py`），Router 调 Service 前 `model_dump()` |
| 后台任务 | 一律 `infra/background.run_background()`；长任务走 `infra/job_queue`（import:2 / drift:4 / auto_archive:2 / cleanup:1） |
| 插件 | 只经 `ctx.<门面>`；不得互相 import；`apply(ctx)` 只在 `plugin.py`；越界须带 `# plugin-trunk-fallback:` 标记 + 删除条件（`tests/arch/test_plugin_isolation.py` 强制，52 条 arch 测试全绿） |
| 主干 → 插件 | 经 `services/use_cases/*.py` 的 `plugin_service(key)`，禁止直接 import |
| 缓存 | 新缓存必须 `register()` + 补 `_CACHE_MODULES` |

> 补充（实测口径）：上述"只经 `ctx.<门面>`"是**规则文本**。规则的实际执行方式是
> `test_no_trunk_imports_in_plugins` 的静态 AST 扫描 + `SHARED_LEAVES` 白名单
> （5 个叶子模块）+ `plugin-trunk-fallback:` 标记；92 处 `from backend.*` 中
> 29 处落在 `backend.services`（多数被白名单或标记放行）。

### 8.2 已知陷阱（现行，实测有效）

1. **`DomainEvent` 字段与 `.payload` 是两处**，取错静默 return。
2. **`conn or get_db()` 禁用**：连接对象 truthy 判断不可靠。
3. **兼容壳不得套壳**（当前全仓已清零，墓碑表守回归）。
4. **Playwright selector 双端**：后端 `selector_match` 精确计数为 0 时降级；
   前端唯一求值入口 `lib/annotate/playwright-selector.ts`；
   `lib/annotate/script.ts` 内联了同逻辑的 ES5 字符串，改一处必须改两处。
5. **`get_settings()` 有 `lru_cache`**：改 `.env` 需重启。
6. **Windows MIME 修补**（`main.py:16-18`）勿删。
7. **`dist/index.html` 必须 no-cache**（`main.py:220`）。

---

## 9. 一个链路走完的实测样本

```
POST /api/projects/1/traces/upload  (真实 trace.zip 9.3MB)
  → importer.run_import
      解析 42 actions / 240 snapshots / 47 events
      落盘 162 snapshots 行（–78，§7.1）+ 240 个 gzip 写入但子帧共享路径（§7.1）
      post-import hook → page_registry 5 个页面（elbe218.lenovows.com）
  → GET  /api/projects/1/traces/8/snapshots/{key}/after/elements
      load_raw_snapshot_dict → _collect_elements_from_root → 112 个可交互元素
  → POST /api/projects/1/pages/{id}/annotations
      element_annotations + page_element_locators（增量）
  → GET  /api/projects/1/coverage
      element_count=0 → 覆盖率 0.0%（§7.4）
```

前端在开发模式经 Vite（5173，`/api` → 9400 代理）；生产模式由 FastAPI
直接 serve `frontend/dist/`。本地实测两种模式均可用，`/api/health` 返回
`database ok`、`pending_imports 0`。

---

## 10. 参考：设计基线的原始声明

`doc/high-level-design.md`（2026-09-14，标注"待用户确认"）给出的判据是：

> **删掉它，`trace.zip → elements → annotations` 还能走通吗？**
> 不能 → 主干；能 → 插件。

按此判据，当前 `backend/` 内主干判定结果与第 3 节逐条对应；本文件不重复其
判定，只记录**已实现的形状**与**实测偏差**，供后续逐点设计确认时对照。
