# traceview 前端需求文稿

> **给设计方**。本文只写**要解决什么问题、必须满足什么约束、怎样算做完**，
> 不规定界面长什么样、不提供参考设计。界面形态由你决定。
>
> 版本 v1 · 2026-11-08

---

## 1. 一句话

一个本地工具，把 Playwright `trace.zip` 解析成人能看懂、也能直接喂给 AI 的
**单页证据视图**，用来回答一个问题：

> **这一步操作，当时页面上到底发生了什么？**

---

## 2. 用户与场景

**唯一用户**：写 Playwright 自动化测试的开发者，本机运行。
不对外、无多用户、无权限、无租户。数据只在本机磁盘。

**四个真实高频场景**（按频率排序）：

| # | 场景 | 现在怎么解决 | 痛点 |
|---|---|---|---|
| 1 | 测试报 `Timeout 5000ms exceeded`，为什么？ | 翻 Playwright 原始 HTML 报告 | 报告只给截图和错误串，看不到 DOM 与 locator 日志 |
| 2 | 我这个 selector 是不是写错了？ | 在浏览器里手动试 | trace 记录的 selector 和页面实际结构对不上，无法核对 |
| 3 | 把现场交给 AI 分析 | 复制粘贴报错信息 | AI 拿不到 DOM 结构，只能猜 |
| 4 | 这一步之前/之后页面变了吗？ | 看两张截图对比 | 截图看不出 DOM 差异，也看不出 iframe 里发生了什么 |

**决定设计的关键事实**：用户 90% 的时间花在**单个 action 的详情**上，
不是在列表里逛。列表只是入口。

---

## 3. 需求：必须能做的事

### R1 导入

- 上传 `.zip`（拖拽 + 点选），上限 200MB
- **同步解析**，通常 100ms–2s 出结果；不需要进度条和轮询
- 同一文件重复上传幂等（按 sha256，已有记录直接返回）
- 删除 trace 时连同原始 zip 一起删

### R2 找到目标 action

- 列出全部 action，按发生顺序
- **默认隐藏框架噪声**（`waitForTimeout` / `screenshot` / `__waitInfo__` /
  `evaluateExpression`），实测占 50%；可一键显示
- 支持按 method 过滤、按 selector/URL 文本搜索
- 失败 action 必须显著标记（这是用户来的原因）
- 每个 action 显示：序号、method、selector、耗时、error

### R3 看这一步的页面 —— **核心需求**

- 把该 action 对应的**快照渲染成真实可看的页面**（HTML，含样式与图片），
  不是元素列表、不是截图
- 可在 `before` / `after` 两个相位之间切换
- **iframe 内容必须能看见**：实测 62% 的 action 目标落在 iframe 里，
  若 iframe 显示为空白，这个工具对多数场景无价值
- 视口按 trace 记录的尺寸（实测 1920×960）等比缩放适配，可放大缩小

### R4 定位"操作的是哪个元素"

- 高亮本次操作的目标元素，**并在 iframe 内也能高亮**
- 目标未命中时，必须区分三种情况并如实说明：
  - `no_selector` —— 这个 action 本身没有 selector（如 `goto`、`waitForTimeout`）
  - `xpath_unsupported` —— selector 是 XPath，**本工具不解析，不是真的找不到**
  - `not_found` —— selector 有效但当前快照里命中 0 个
- 后两种的区分是硬性要求：用户看到 `xpath_unsupported` 会改用别的方式问，
  看到 `not_found` 会怀疑页面状态。混为一谈会误导排查方向。

### R5 看 locator 证据

- 展示该 action 关联的 Playwright `log` 事件时间线
  （实测单个 action 2–11 条，全 trace 236–315 条）
- 典型内容：`waiting for locator(...)` → `locator resolved to visible <input…>`
  → `element is visible, enabled and stable` → `done scrolling` → `performing click action`
- **这是判断 selector 为什么失败的唯一直接证据**，不可省略

### R6 交给 AI

- 能一键取得"AI 实际会收到的完整数据"（JSON），并可复制
- 同时显示该数据的字符数与 token 粗估，避免超出上下文
- 这份数据必须与界面上渲染的视图**同源**——用户要能自证
  "屏幕上看到的"和"AI 看到的"是同一份

### R7 跨帧与全量核查

- 能列出全部帧（main + iframe），以及每帧上的全部快照槽位
- 能手动打开任意一个 `(frame_id, seq)` 快照查看
- 存在的理由：Inspector 只能看到 action 触发的那几个快照；
  要验证解析正确性，需要能抽查全部 240/341 个槽位，包括空快照
  （实测 240 个里有 72 个投影后无可交互元素——这是**真实情况**，
  应用还没渲染，页面上只有 `<div id="app">` 空壳，界面要能如实表达）

---

## 4. 数据约束（决定了界面能表达什么）

后端已定型，界面在以下结构上设计：

### 4.1 快照的身份是 `(frame_id, seq)`

**不是** `(action_key, phase)`。一个 action 可以在多个帧上有多个快照。
界面必须能表达"这一步在 main 里是这样，在 iframe 里是那样"。

### 4.2 元素是平表 + 树形重建

每个元素带 `i`（全局唯一整数，含跨帧合并后的偏移）、`depth`、`parent_i`、
`nth`、`sel`（保证唯一，必要时补 `>> nth=N`）、`path`（祖先 selector 链）、
`text`、`attrs`（白名单内）。`iframe` 容器元素带 `children`（子帧元素）。

### 4.3 数据量

| 量 | 实测 |
|---|---:|
| 单个 trace 的 action | 4 – 69 |
| 单个 trace 的快照 | 7 – 341 |
| 单个快照的元素（投影后） | 0 – 115 |
| 单个 `iframe` 子帧元素 | 0 – 68 |
| 单个快照的可见文本块 | 0 – 88 |
| 一次 action 详情的完整 JSON | ≈ 9,800 字符 / ≈ 25,000 token |

**token 数量级是设计约束**：整个详情屏的 JSON 约 25k token，
界面应提示这个量级，但不做截断（用户要完整数据）。

### 4.4 接口

只有 7 个只读端点 + 2 个写端点，全部 JSON（除资源二进制）。
详见附录 A。**不需要考虑分页**（单 trace 最多 69 个 action）。

---

## 5. 非功能需求

| 项 | 要求 |
|---|---|
| 运行环境 | 本机浏览器，桌面端。**不需要移动端、不需要响应式** |
| 分辨率 | 主要 1440×900 与 1600×950；窗口最小 1280 宽 |
| 首屏 | 列表 < 200ms，详情屏 < 300ms（后端冷缓存实测 9–26ms，前端不应成为瓶颈） |
| 离线 | **必须完全离线可用**，不加载任何外部 CDN（字体、图标、分析脚本） |
| 技术栈 | 已定：React 19 + TypeScript + Vite + Tailwind CSS v4。不引入 UI 框架级依赖 |
| 语言 | 界面文案中文；技术标识符（method、selector、frame_id）保留英文原样 |
| 无障碍 | 键盘可达；对比度达到 WCAG AA（正文 4.5:1） |

---

## 6. 明确的非目标

| 不做 | 理由 |
|---|---|
| 移动端 / 响应式 | 本机开发工具 |
| 多用户 / 登录 / 权限 | 单用户本机 |
| 标注、评审、素材库、覆盖率、漂移检测、监控、CLI 面板 | 旧系统有约 14,000 行实现，本阶段不在范围内 |
| 录像回放 / 截图胶片 | 后端未解析 `screencast-frame`；且部分 trace 根本没有（实测 286 vs 0） |
| Diff / 趋势图 / 统计图表 | 无对应端点 |
| 深色/浅色主题切换 | 只需一套（建议深色，长时间盯 DOM 树） |
| 虚拟滚动 | 115 个元素以内不需要；全量树场景留待实测后再定 |

---

## 7. 验收标准

按顺序，全部通过才算完成：

| # | 场景 | 判定 |
|---|---|---|
| A1 | 拖入 9.3MB trace.zip | 出现该 trace，显示 42 actions / 240 snapshots / 4 frames |
| A2 | 进入详情，选中 `#21 click` | 该 action 显著标记为失败（Timeout） |
| A3 | 该步的页面预览 | **能看到页面的真实布局与配色**，不是空白或纯文本 |
| A4 | 切到 `#25 click`（目标在 iframe 内） | 页面里 iframe 内容可见；目标元素高亮；显示 `i=100 <span> 企业` |
| A5 | 切相位 before ↔ after | 内容不同，切换 < 100ms |
| A6 | 选中 `#27`（XPath selector） | 明确显示"XPath 未解析"，**不能**显示成"找不到" |
| A7 | 展开 locator 日志 | 可见 ≥2 条，含 `waiting for locator` 与 `locator resolved` |
| A8 | 打开 AI JSON 面板 → 复制 | 内容是完整详情数据，字符数 ≈ 9,800 |
| A9 | 进入帧列表，点任意槽位 | 能打开该 `(frame_id, seq)` 的元素清单；空快照有明确说明 |
| A10 | 断网后刷新（后端仍在本机） | 全部功能正常，控制台无外部资源请求失败 |

**反向验收**：随机抽查 10 个 action，界面显示的目标元素 index
与 `/context` 接口返回的 `target.i` 一致（不得出现错位）。

---

## 8. 需要你回应的决策点

这几点我不预设，交给你判断：

1. **信息架构**：3 屏（列表 / 详情 / 帧）是否合理？还是详情页内做成 tab？
2. **"真实页面"与"元素树"的关系**：二者都要有（页面给人看，元素树给核对 selector），
   但主次与切换方式由你定。用户明确要求**页面为主视图**。
3. **单 action 多帧快照怎么表达**：main 与 iframe 并排？切换？嵌套？
4. **25k token 这个量级**如何在不截断的前提下提示用户。
5. **深色是否必须**：旧系统是深色。若无把握，说明理由。

---

## 附录 A：接口契约

```
GET    /api/traces?page=1&page_size=50
       → { total, page, page_size, items: Trace[] }

POST   /api/traces                        (multipart, field=file)
       → Trace                            同步解析，返回终态

GET    /api/traces/{id}
DELETE /api/traces/{id}

GET    /api/traces/{id}/actions?include_noise=false&with_frames=true
       → { total, items: Action[] }
       // Action 内联 frames: [{frame_id, seq, phase}]（该 action 的快照槽位）

GET    /api/traces/{id}/view
         ?frame_id=&seq=&action_key=&phase=after&mode=full&include_children=true
       → View
       // 三种定位方式按优先级：显式 (frame_id,seq) > (action_key,phase) > 最后一帧快照

GET    /api/traces/{id}/context/{action_key}
       → { action, view_before, view_after, target_input_view?,
           input_snapshot_count?, logs[], related_network[], siblings{} }
       // 一次拿全一屏所需数据；view_before/after 可能为 {found:false, reason}

GET    /api/traces/{id}/frames
       → { trace_id, items: [{ frame_id, is_main, page_id, url,
                               parent_frame_id, snapshot_count, slots[] }] }

GET    /api/traces/{id}/events?call_id=&kind=log&limit=200
       → { items: TraceEvent[] }        // kind: console | dialog | log

GET    /api/resources/{trace_key}/{sha1}  → 二进制（用于 HTML 里的图片/CSS）
```

### View 结构

```ts
{
  trace_id, frame_id, seq, phase,
  viewport: { w, h },
  frames: [{ frame_id, is_main, seq?, selected_by?, nodes? }],
  action: Action | null,
  target: { found, layer, i, tag, text, reason?, input_view? },
  elements: Element[],     // 树形，iframe 容器带 children
  text: string[],          // 可见文本块
  total_elements, returned, has_more
}
```

### Element 结构

```ts
{
  i, tag, depth, sel, frame_id, text,
  parent_i: number | null, nth: number,
  path?: string[],          // 祖先 selector 链（含非交互节点）
  attrs?: Record<string,string>,
  target?: true,            // 本次操作的目标
  frame_id?: string,        // iframe 容器专用：子帧 id
  children?: Element[]      // iframe 容器专用
}
```

### target.layer / reason 取值

| layer | 含义 |
|---|---|
| `after_target` | 快照自带 `__playwright_target__` 标记命中 |
| `css` | 按 selector 解析命中 |
| `""` | 未命中 |

| reason | 含义 |
|---|---|
| `no_selector` | 该 action 无 selector |
| `xpath_unsupported` | selector 是 XPath，本工具不解析 |
| `not_found` | selector 有效但命中 0 个 |

---

## 附录 B：真实样本

用 `V2/traces/uploads/` 下 6 个真实 zip 验收。关键样本：

| 样本 | 特征 | 用于验收 |
|---|---|---|
| `5a02c4ee` 9.3MB | 42 actions / 240 snapshots / 315 log / 4 frames<br>`#21 click` 失败、`#25` 目标在 iframe 内 | A1–A9 主样本 |
| `53bb7b12` 8.5MB | 69 actions / 341 snapshots / 36 噪声 | 规模上限 |
| `ab005b51` 19.6MB | 单个快照是全量树（106MB 展开）、无 screencast | 大快照性能 |
| `b4a30bc5` 1.0MB | 4 actions / 7 snapshots | 最小路径 |

---

## 附录 C：术语

| 术语 | 含义 |
|---|---|
| trace | Playwright 录制的一次完整执行记录，`.zip` 包含 `trace.trace` / `trace.network` / `resources/` |
| action | 一次 Playwright 调用（click / fill / goto / waitForSelector…） |
| snapshot | 某一时刻的 DOM 完整快照。Playwright 用增量引用 `[[delta, node]]` 压缩，需展开 |
| frame | 页面帧。主帧 1 个，iframe 若干（实测最多 4 帧） |
| phase | `before` / `input` / `after`，动作的三个时刻。`input` 是动作发生那一刻 |
| target | 该 action 实际操作的 DOM 元素 |
| noise | 框架自动产生的无业务含义动作，实测占 50% |
