# traceview

**Playwright trace 解析、页面切块标注与 AI 定位。**

把 `trace.zip` 拆成结构化数据（操作步骤 / DOM 快照 / 网络请求 / 截图 / 资源），
让人能在网页上回看每一步的现场，让 AI 能精确定位到页面上的某个元素。

---

## 它能做什么

### 1. 解析 trace，还原每一步的现场

Playwright 录制出的 `trace.zip` 是一个事件流，本身不适合直接阅读。traceview 把它
整理成「第几步做了什么、当时页面长什么样、点了哪个元素」。

- **单遍事件解析**：一次扫过 `trace.trace`，同时展开 actions、snapshots、log 事件
- **快照身份 `(frame_id, seq)`**：一份 trace 里的每一屏都有唯一坐标，**不丢失**
- **真实截图**：从 `screencast-frame` 抽出当时那一屏的画面（≈24KB JPEG），按
  `before` / `input` / `after` 三个相位给出
- **跨帧合并**：iframe 里的元素也能被看到（实测 62% 的操作目标落在 iframe 内）
- **磁盘占用 ≤2.5× zip**：大快照分层 gzip，不是整包解压

### 2. 定位「这一步点的是哪个元素」

AI 要操作页面，首先得知道元素在哪。traceview 用三层策略回答这个问题：

| 层 | 依据 | 说明 |
|---|---|---|
| L1 | 快照自带的 `__playwright_target__` | 录制器直接标记的目标 |
| L2 | CSS / `>` 链 / `nth` / `text=` | 常规选择器求值 |
| L2b | **真实 DOM 结构匹配** | 投影只保留可交互元素，真实点击常落在纯展示节点（`<span>快速开始</span>`）上，这一层兜住 |

L2b 把带 selector 的操作命中率从 **56% 提到 73%**。

元素的选择器全部保证唯一（自动补 `>> nth=N`），并会识别**构建产物哈希**——
那些看起来唯一、其实是打包时随机生成的类名，不会被当作可靠锚点。

### 3. 页面切块标注（URL 级）

同一个 URL 在不同时间的快照会被聚到一起，形成一棵 **URL 目录树**：

```
host → 归一化路径（/users/:id）→ 快照 → 切块 → 元素
```

- **切块**：在快照上框出区域，几何只有浏览器算得出来，所以切分在前端 iframe 里做，
  后端只校验落盘，**不生成任何框**
- **元素标注**：往切块里采集元素，记录 selector、名称、描述
- **块属于 URL，几何属于快照**：`boxes[archive_key]` 缺席 = 「这块在这一屏没标注过」，
  是一个能被表达的状态
- **真实截图**：每块可以单独出图（服务端重渲染后按框裁剪，ETag 由框哈希算）

### 4. 定位跨版本验证

页面改版后，旧的选择器还准不准？这是本项目最实用的一项能力。

- **失效检测**：拿一批已保存的定位，在一份新快照上问「它们还指得准吗」
- **跨版本验证**：旧屏的定位，在新屏上还匹配得上吗
- **属性指纹**：每个元素算出属性指纹，让一条定位能自证「我指的是哪个元素」
- **可信度评分**：一条候选定位「有多值得信」，0–100
- **跨快照对比**：同一页面在两份快照之间，块变了什么

### 5. AI 定位生成

- **视觉输入**：把截图喂给多模态模型
- **evidence 组装**：把切块上下文、元素清单、DOM 结构拼成提示词
- **工具调用**：提供 `check_selectors` 工具，让模型能自己验证候选选择器
- **候选建议**：生成结果先进非正式层（`ai_suggestions.json`），人工确认后才转正

### 6. MCP 协议接入

AI 客户端（Claude Desktop、Cursor 等）可以直接连上来调用工具。

- **真 MCP 协议**：Streamable HTTP + OAuth 2.1（DCR 动态注册、授权页、Bearer 校验）
- **两档权限**：`trace:read`（6 个工具）/ `trace:full`（14 个工具）
- **档位在数据库里**：改库即生效，不用重启
- **调用统计**：每次工具调用留一条台账，统计页可看趋势、分布、延迟

14 个工具：

| 工具 | 档位 | 作用 |
|---|---|---|
| `list_steps` | read | 列出操作步骤 |
| `get_view` | read | 取某一步的页面视图（AI 主接口） |
| `list_pages` | read | URL 目录树 |
| `get_page` | read | 单个 URL 的详情 |
| `get_locator_candidates` | read | 元素的定位候选 |
| `verify_locators` | read | 验证定位是否仍然有效 |
| `get_step_context` | full | 一步的前后差异 + 日志 + 网络 |
| `get_screenshot` | full | 某一步的真实截图 |
| `list_network_requests` | full | 接口请求全景 + 汇总 |
| `get_network_request` | full | 单条请求详情（含响应体） |
| `get_region_screenshot` | full | 切块截图 |
| `compare_snapshots` | full | 跨快照对比 |
| `annotate_element` | full | 写元素标注 |
| `trace_upload` | full | 按 URL / 路径导入 trace |

### 7. 四种导入方式

同一个落盘路径，所以行为一致（按 sha256 幂等、`.partial` + rename 原子写）：

| 方式 | 适用场景 |
|---|---|
| 网页上传 | 手动导入 |
| `POST /api/traces/import-path` | CI 产物已在服务器磁盘上（需配白名单） |
| `POST /api/traces/import-url` | trace 归档在远端（Jenkins artifacts 等） |
| `trace_upload` MCP 工具 | AI 客户端导入 |

**`POST /api/traces/{id}/reparse`**：用当前解析器重新解析（`trace_id` 不变）。
导入是按 sha256 幂等的，所以解析层改进对存量 trace 不会自动生效——这是唯一入口。

### 8. 浏览器录制扩展

不是每个人都有 Playwright 脚本，所以项目自带一个 MV3 扩展：点扩展 → 操作页面 →
停止，直接产出 trace.zip 并同步导入。

产出是 Playwright trace 的**子集**，所以解析 / 渲染 / AI 定位链路直接复用，
没有第二条代码路径。

后端还能**出预配置的扩展包**（`GET /api/extension/zip`）：包里的 `DEFAULT_SERVER`
被改写成下载时请求的地址，装好后不用手填平台地址。

---

## 快速开始

```bash
# 后端：建 .venv 并装依赖
uv sync --python 3.13 --extra dev

# 起后端（127.0.0.1:9411）
uv run uvicorn traceview.app:app --port 9411
```

```bash
# 前端：另起一个终端（Vite dev server，proxy /api → 9411）
cd frontend && npm install && npm run dev
```

打开 **http://127.0.0.1:5273** ，上传一个 `trace.zip` 即可。

> 后端 `9411` **不托管前端**（`app.py` 只挂 MCP 子应用），所以直接访问
> `http://127.0.0.1:9411` 会返回 `Not Found`。要看界面请用上面的 `5273`。
> 也可以用 `cd frontend && npm run build` 生成静态产物自行托管 / 反代。

```bash
# 测试
uv run pytest -q

# 命令行解析（不启 HTTP）
uv run python -m traceview.parse path/to/trace.zip
```

---

## 界面

### 导入 & 列表

上传、筛选、状态一览。同步解析，6 份真实 trace 共 142 个操作 / 636 个快照。

![Trace 列表](docs/screenshots/traces.png)

### 操作详情

左边是步骤列表（按方法、URL 分组，可过滤噪声），右边是把该步的 DOM 快照渲染成
可交互页面：目标元素带红框高亮，`before` / `input` / `after` 三个相位可切，
还能看真实截图与相关接口请求。

![操作详情](docs/screenshots/inspector.png)

### DOM 页面（切块标注）

左栏是 URL 目录树（节点由归档产生），画布是**完全物化**的归档页面 ——
删掉源 trace 后仍可打开。进入标注模式后可以框选切块、标注元素、跨快照对比。

![DOM 页面](docs/screenshots/pages.png)

### 切块 → 定位 → 详情

四列工作区：切块列表 / 画布 / **定位列表** / 定位详情。
每条定位带 tag、文本、selector 与状态标识；右侧显示它的定位候选
（如 `#page-left div.logo a[href="/"] img`，标注「唯一命中」）、
selector、属性指纹，以及人填的名称 / 描述 / 备注。

![定位列表](docs/screenshots/locators.png)

---

其余页面：

| 页面 | 作用 |
|---|---|
| **Traces** | trace 列表、上传、删除、重新解析 |
| **Inspector** | 单份 trace 的步骤详情：视图 / 截图 / 日志 / 差异 |
| **Pages** | URL 目录树 → 切块 → 元素标注（核心工作区） |
| **Network** | 接口请求全景与单条详情 |
| **Frames** | 帧清单与快照槽位 |
| **MCP** | 档位配置、工具列表、调用统计 |
| **Health** | 服务与数据库状态 |

前端：React 19 + Tailwind v4 + TanStack Query。

---

## 代码结构

```
.
├── traceview/            后端
│   ├── model.py          数据类
│   ├── settings.py       配置
│   ├── app.py            FastAPI 组装（唯一入口）
│   ├── parse/            zip 读取 / 单遍事件解析 / 推导链 / 截图帧 / 网络请求
│   ├── store/            磁盘布局 / 原子写 / SQLite / 随机读 / 帧 LRU / MCP 注册表 / OAuth
│   ├── view/             delta 展开 / DOM 投影 / 跨帧合并 / target 三层解析 / 指纹
│   └── api/              HTTP 端点 + 服务层 + MCP 协议
├── extension/            浏览器录制扩展（MV3）
├── frontend/             React 19 + Tailwind v4 + TanStack Query
├── tests/                单元测试 + 病态夹具 + 黄金样本验收 + 扩展端到端
├── docs/                 设计与评审文档
├── traceview_data/       运行数据（DB + 原始 zip + 帧，**不进 git**）
└── pytest.ini
```

**唯一的架构约束**（由 `tests/test_layers.py` 扫描 AST 强制执行）：

```
api → view → store → model
 │        │
 └──→ parse ────→ model
settings / model 是共享叶子
```

没有 DI 容器、没有 Context、没有事件总线、没有插件体系、没有 Repository 类、
没有兼容壳、没有 Protocol/ABC。

---

## 配置

11 个环境变量，全部有默认值：

| 变量 | 默认 | 说明 |
|---|---|---|
| `TRACE_DATA_ROOT` | `traceview_data` | 数据根（DB + zip + 帧） |
| `TRACEVIEW_BIG_SNAPSHOT_KB` | `64` | 超过则单帧 gzip |
| `TRACEVIEW_FRAME_CACHE_MB` | `256` | 帧 LRU 字节预算 |
| `TRACEVIEW_ZIP_HANDLES` | `8` | 未解析 zip 句柄上限 |
| `TRACEVIEW_MAX_LINE_MB` | `64` | 单行 / 单快照硬上限（zip bomb 防线） |
| `TRACEVIEW_MAX_TRACE_MB` | `512` | 单个 trace.zip 上限（超限 413） |
| `TRACEVIEW_IMPORT_ROOT` | 空 | 允许 `/import-path` 的目录；**空 = 该来源禁用** |
| `TRACEVIEW_MCP_URL` | `http://127.0.0.1:9411` | OAuth issuer 前缀（必须 https 或回环） |
| `TRACEVIEW_MCP_OAUTH` | `true` | `false` = `/mcp` 无鉴权直连（逃生舱） |
| `TRACEVIEW_MCP_DEFAULT_TOKEN` | 空 | 指定默认身份 token（优先级高于库里那条，且不写回） |

---

## 质量门禁

```bash
# 新增/改动的文件必须 0 违规（这是本项目的口径，不是"全仓 0 违规"）
uv run ruff check <本次改动的文件>

# 基线固定的两条
uv run mypy traceview          # 18 errors = 基线，不许涨
uv run pytest -q               # 不许比基线少

cd frontend && npx tsc --noEmit && npm run build
```

`ruff check .` 会**永远红**（存量 342 项，长期豁免）——那是基线不是回归。
判断「有没有新增」请用 `git worktree` 在改动前的 commit 上跑同一条命令**比差值**，
不要把绝对数字写进任何文档（它会随依赖升级而变）。

> **为什么必须 `uv sync` 一次**：`pyproject.toml` 固定了 `ruff==0.17.5` 与
> `requires-python = ">=3.13,<3.14"`。没有这一步，`uv run` 会退回系统 Python，
> 于是「本机绿的」和「CI 绿的」可能不是同一套依赖。ruff 尤其致命：同一份代码在
> 不同版本下报的数量不同（实测 0.15.5 报 348、0.17.5 报 342），而「新增文件 0 违规」
> 这条门禁只有在版本固定的前提下才成立。

---

## 已知限制

1. **XPath 不支持**：L3 层诚实返回 `reason: xpath_unsupported`，不做假装。
2. **54.5% 的操作没有 selector**：这类只能靠 L1 标记或人工标注。
3. **扩展只录单标签页的主帧**：多标签页会把两个页面的全量 DOM 树挤进同一个
   `frame@main`，坐标与元素静默错配；iframe 内的元素也录不到。
4. **扩展的接口只有元数据，没有响应正文**：拿正文需要 `chrome.debugger`，
   会在页面顶部挂「正在调试此浏览器」横幅并与用户 DevTools 互斥。
   要看正文请用 Playwright 脚本录制（自带完整 HAR）。
5. **扩展截图是采样不是逐帧**：`captureVisibleTab` 被 Chrome 限制 2 次/秒，
   节流到 600ms；会话上限 120 帧 / 8MB。判断一张图能不能代表某一步请看
   `delta_ms`，不要假设它是精确帧。
6. **扩展装一次要四步，且开发者模式要一直开着**：Chrome 没有给自部署服务留
   「一键装」的路子（商店要审核、策略要管理员、`--load-extension` 已从 Chrome
   品牌版移除）。
7. **统计不覆盖传输层**：`duration_ms` 是工具执行耗时，不含客户端↔服务的
   HTTP/JSON-RPC 开销（同机回环通常 <5ms）。
8. **`get_view` 存在冷启动长尾**：实测单次最高 2537ms（帧解析进缓存），中位 36ms。

---

## 数据目录

`traceview_data/` 含 DB 与原始 zip，已在 `.gitignore` 中排除。
