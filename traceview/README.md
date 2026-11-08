# traceview 使用说明

Playwright trace 解析 + AI 定位视图。**独立于旧 `backend/`**，两者可并存。

## 快速开始

```bash
# 1. 解析并落盘（不启 HTTP，阶段 A 验收用）
uv run python -m traceview.parse path/to/trace.zip

# 2. 起服务（默认 127.0.0.1:9411，与旧系统 9400 不冲突）
uv run uvicorn traceview.app:app --port 9411

# 3. 测试
uv run pytest tests/traceview/ -q

# 4. 真实 trace 验收（用 traces/uploads/ 下的 5 个样本）
uv run python -m tests.traceview.acceptance
```

数据根：默认 `<repo>/traceview_data/`，可用 `TRACE_DATA_ROOT` 覆盖
（与旧系统同约定，便于并存时隔离）。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/traces` | 上传 zip，**同步解析**，返回终态 |
| GET | `/api/traces` | 列表 |
| GET | `/api/traces/{id}` | 详情（含 warnings） |
| DELETE | `/api/traces/{id}` | 删 DB 行 + 目录 + 原始 zip |
| GET | `/api/traces/{id}/actions` | 默认过滤噪声；每项含 `frames[]` |
| GET | `/api/traces/{id}/events` | console / dialog / **log** |
| GET | `/api/traces/{id}/view` | **AI 主接口** |
| GET | `/api/traces/{id}/context/{action_key}` | **一次拼全** |
| GET | `/api/traces/{id}/screenshot` | 真实截图（screencast 帧），`phase=before\|input\|after` |
| GET | `/api/traces/{id}/network` | 接口请求全景 + 汇总（`q` / `resource_type` / `only_api` / `only_errors`） |
| GET | `/api/traces/{id}/network/{seq_no}` | 单条请求详情（头 / query / 请求体 / 响应体） |
| POST | `/api/traces/import-path` | 按服务器本地路径导入（需 `TRACEVIEW_IMPORT_ROOT` 白名单） |
| POST | `/api/traces/import-url` | 按 URL 下载导入（仅 http/https） |
| POST | `/api/traces/{id}/reparse` | 用当前解析器重新解析（`trace_id` 不变）。导入按 sha256 幂等，这是解析层改进作用于存量 trace 的唯一入口 |
| GET | `/api/mcp/config` | 档位 × 工具矩阵 + 鉴权状态 + 默认身份 |
| POST | `/api/mcp/default-token` · `/rotate` | 确保 / 换发默认身份 token |
| GET·POST | `/mcp/ai` | HTTP 工具面（7 个工具，无鉴权） |
| GET·POST | `/mcp` | 真 MCP 协议（Streamable HTTP + OAuth，两档权限） |
| GET | `/api/resources/{trace_key}/{sha1}` | 从 raw zip 直读 |
| GET | `/api/snapshot-candidates` | 跨全部 trace 的可归档快照（按 trace → action 分组） |
| POST | `/api/traces/{id}/archives` | 把一屏快照**完全物化**成独立副本 |
| GET | `/api/pages/tree` | 按 `host → 归一化路径` 聚合的 URL 目录树（节点由归档产生） |
| GET | `/api/archives` | 归档列表（扫 manifest，无表） |
| GET | `/api/archives/{key}` | 归档 manifest |
| DELETE | `/api/archives/{key}` | 删除归档目录（不动源 trace） |
| GET | `/api/archives/{key}/page.html` | 归档静态页（资源已本地化，删源 trace 后仍可读） |
| GET | `/api/archives/{key}/view` | 冻结视图，与 `/api/traces/{id}/view` 同形 |
| GET | `/api/archives/{key}/resources/{sha1}` | 归档内资源字节 |
| GET | `/api/extension` | 扩展包状态（能否下载 / 版本 / 预填的平台地址） |
| GET | `/api/extension/zip` | 下载**预配置**扩展包（`DEFAULT_SERVER` = 请求地址，`?server=` 可覆盖） |

### `/view` 关键参数

```
frame_id, seq          直接定位
action_key, phase      按操作定位（phase=before|after|input）
mode=full|interactive  默认 full（元素+路径+文本，约 17-40KB）
include_children=true  是否合并 iframe 子帧（默认 true，实测 62% 的 action 目标在 iframe 里）
```

### 返回的 `target`

```json
{"found": true, "layer": "after_target", "i": 12, "tag": "li", "text": "挂载管理"}
{"found": false, "reason": "xpath_unsupported"}
{"found": false, "reason": "no_selector"}
```

三层策略（实测 123 个 action 的覆盖率）：

| 层 | 依据 | 覆盖 |
|---|---|---:|
| L1 | 快照自带 `__playwright_target__` | 22% |
| L2 | CSS / `>` 链 / nth / text= | 11% |
| L3 | XPath | **不支持**，诚实返回 reason |
| — | 无 selector | 54.5% |

## 与旧系统的关键差异

| | 旧 `backend/` | traceview |
|---|---|---|
| 快照身份 | `(trace, action, phase, frame)` → **丢 32%** | `(frame_id, seq)` → **0 丢失** |
| 子帧存储 | 20 行共享 1 文件 | 每帧一 jsonl + 行偏移 |
| `log` 事件 | 0 条 | **全部**（315/236） |
| 操作目标 | 无 | L1+L2 33% |
| iframe 元素 | 不可见 | 跨帧合并 |
| 元素 selector | 272 元素仅 109 唯一 | **全部唯一**（补 `>> nth=N`） |
| 磁盘 | 5.7–6.4x zip | **≤2.5x**（大快照分层 gzip） |
| 分层 | 6 层 + kernel/门面/插件 | **4 层**，无框架机制 |
| 代码量 | ~5,600 行 | **2,633 行** |

## 代码结构

```
traceview/
├── model.py       153   数据类 + 3 个异常
├── settings.py     63   6 个配置项
├── app.py          69   FastAPI 组装
├── parse/        1185   zip 读取 / 单遍事件分发 / 推导链 / 截图帧 / 网络请求
├── store/         972   布局 / 原子写 / SQLite / 随机读 / 帧 LRU
├── view/         1468   delta 展开 / 投影 / 跨帧合并 / target / 渲染
└── api/          2440   上传 + 读取端点 + 工具面 + **DOM 页面归档**
```

**依赖方向（唯一架构约束，`test_layers.py` 强制）**：

```
api → view → store → model
 │        │
 └────→ parse ────→ model
settings / model 是共享叶子
```

## 落盘布局

```
{TRACE_DATA_ROOT}/
  index.db
  raw/{trace_key}.zip                   唯一权威源
  traces/{trace_key}/
    meta.json
    frames/{frame_id}.jsonl             小快照（<64KB），行内字节偏移
    frames/{frame_id}/{seq}.json.gz     大快照（≥64KB），单独 gzip
  archives/{archive_key}/               归档（完全物化的独立副本）
    page.html                           资源 URL 已本地化
    view.json.gz                        冻结视图（与 /view 同形）
    manifest.json                       页面身份 + 来源指针 + 计数 + render_version
    resources/{sha1}                    只含这一屏引用到的资源
```

★ `archives/` **不在** `traces/` 之下：`delete_files` 会整目录删 `traces/{key}`，
放进去等于把归档一起删掉，正好否定了它存在的理由。

**为什么分层**：实测 `ab005b51` 的 `trace.trace` 是 106MB（15 个 ~7MB 全量树），
未压缩落盘 = zip 的 **6.43x**；gzip 后 **2.00x**。而小快照（median 62KB）
走未压缩保 0.27ms 随机读。

## 验收门槛

| 项 | 实测 | 门槛 |
|---|---:|---:|
| 解析 19.6MB trace | 1191 ms | < 5000 ms |
| 5.7MB trace | 113 ms | — |
| `/view` 冷/热 | 9/10 ms | < 150 / < 30 |
| `/context` | 14 ms | < 300 |
| 快照数（5a02c4ee） | **240** | = 240（旧 162） |
| log 事件 | **315 / 236** | = 315 / 236 |
| frame_id 填充 | **41/42** | = 41 |
| 带 selector 的 action 命中率 | **46/63 = 73%** | ≥ 65%（改前 56%） |
| `/view`（扩展录制的 ab005b51） | **84 ms** | < 300（改前 1865） |

## 明确不做

标注 / 漂移 / locator 库 / filmstrip / 代码生成 / 插件体系 /
`project_id`（第一阶段砍掉）/ 旧代码任何修改。

**归档做了**，但只做"完全物化的独立副本 + URL 目录树"这一层：不建表
（目录 + manifest）、不引入 `page_registry` / `page_snapshots` 实体。
页面身份由 `actions.page_url` 推导（host + 归一化路径）。
DOM 区域切分与区域级 diff 尚未实现。

MCP **做**了：`/mcp` 是真协议端点（OAuth 两档），`/mcp/ai` 是无鉴权 HTTP 工具面。
