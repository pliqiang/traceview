# 旧版前端设计方案（基线）

> 用途：作为**第三方重新设计**的输入基线。
> 所有数值来自 2026-11-08 对运行中旧系统（`127.0.0.1:9400`）的浏览器实测
> （`getComputedStyle` + `getBoundingClientRect`），不是从代码推测。
>
> 旧系统代码：`V2/frontend/`，199 个 ts/tsx（不含 `components/ui/`），
> **26,200 行**，11 个路由，调 **102 个**后端端点。

---

## 1. 它是什么

Playwright trace 分析与标注平台的前端。核心任务不是"展示数据"，而是
**让人看懂一次 UI 自动化测试到底发生了什么**——尤其是失败的时候。

真实高频场景（决定了信息架构）：

1. 测试挂了，看 trace 里第 21 步 `click` 为什么 `Timeout 5000ms exceeded`
2. 看那一步的**页面长什么样**（截图/DOM 快照）
3. 看那一步的 selector 命中了几个元素、是不是写错了
4. 标注元素、生成 locator、复查漂移

所以旧版的默认落点是**"操作详情"页**，不是列表页。列表页只是入口。

---

## 2. 视觉语言（实测 token）

### 2.1 色彩

暗色为默认（`<html class="dark">`），全部 oklch。**色相统一在 195（青绿）**，
只有 primary 偏移到 210（青）与 accent 偏移到 55（暖橙）作为两种强调。

```
--background       oklch(20%  .02  195)    #141c1e  页面底
--sidebar          oklch(16%  .022 195)    #0f1618  侧边栏（比页面更深）
--card             oklch(24%  .022 195)    #1b2426  卡片
--foreground       oklch(95%  .01  190)    #eef2f3  主文本
--muted-foreground oklch(70%  .02  195)    #9fb0b4  次要文本
--border           oklch(32%  .022 195)    #2b3538  边框
--primary          oklch(78%  .13  210)    #5fd4e8  青（可交互/选中）
--accent           oklch(76%  .15  55)     #f0a860  暖橙（第二强调）
--success          oklch(72%  .16  160)    #3fc98a
--warning          oklch(80%  .14  75)     #e8b95c
--destructive      oklch(65%  .22  22)     #e0564a
--info             oklch(74%  .11  220)    #6cb8e8
--radius           0.625rem
```

还有一个未登记为 token 的内联值：**DOM 预览区背景 `oklch(14% .020 195)`**，
比 sidebar 更深，用来让白色页面内容跳出来。

### 2.2 层级关系

深度从浅到深共 5 级，这是这套设计**最主要的视觉手法**：

```
sidebar    16%  ┐
background 20%  │  chrome（导航、页面底）
card       24%  ├─ 内容容器
popover    26%  │
preview    14%  ┘  预览区（刻意比 chrome 更深，反向突出）
```

### 2.3 字体

```
--font-sans      "Inter", "Noto Sans SC", system-ui
--font-display   "Space Grotesk", "Inter"      ← 只用于 h1–h4 与大标题
--font-mono      "JetBrains Mono", ui-monospace ← trace_key / selector / 数字
```

三个字体全部来自 **Google Fonts CDN**（`<link>` 在 `index.html`）。
⚠️ **实测缺陷**：`Noto Sans SC` 在 CSS 变量里声明了，但 `<link>` 的
`family=` 参数里**没有它** → 中文实际回落系统字，中英混排基线不一致。

### 2.4 字号（实测出现次数）

| 类 | 实际 px | 出现次数 | 用途 |
|---|---:|---:|---|
| `text-[10px]` | 10 | **374** | 表格、标签、徽章、元信息（绝对主力） |
| `text-xs` | 12 | 208 | 正文、按钮 |
| `text-[9px]` | 9 | 61 | 极小元信息 |
| `text-sm` | 14 | 61 | 表格单元格、卡片描述 |
| `text-lg`+ | 18+ | 5 | 标题 |

⚠️ 474 处任意值（`text-[10px]` / `text-[9px]` / `text-[11px]`），
没有字号尺度定义。这是**可维护性问题，但也正是它"信息密度高、一眼看得多"
的原因**——重新设计时需要显式决定这件事，而不是顺手正规化掉。

`body` 上的 `font-variant-numeric` **未设**，但 `--font-mono` 的
`font-mono-id` 工具类带 `tabular-nums`。

---

## 3. 布局

### 3.1 整体骨架

```
┌────────────┬──────────────────────────────────────────────────────┐
│ Sidebar    │ Header 56px  [☰] [🔍 搜索 Ctrl+K]  TRACE_MCP_V2 / 标题│
│ 255px      ├──────────────────────────────────────────────────────┤
│            │                                                      │
│ ┌────────┐ │  <main>  overflow-hidden                             │
│ │Logo    │ │    页面内容（workspace 类路由用 flex 撑满，其余滚动）│
│ │trace_  │ │                                                      │
│ │mcp_v2  │ │                                                      │
│ │v2.1.0  │ │                                                      │
│ └────────┘ │                                                      │
│            │                                                      │
│ TRACE      │                                                      │
│  导入&列表 │                                                      │
│  操作详情  │                                                      │
│ 标注       │                                                      │
│  元素库    │                                                      │
│  元素标注  │                                                      │
│  AI审阅    │                                                      │
│ 系统       │                                                      │
│  覆盖率    │                                                      │
│  监控仪表盘│                                                      │
│  系统配置  │                                                      │
│  漂移检测  │                                                      │
└────────────┴──────────────────────────────────────────────────────┘
```

- 侧边栏 **255px**，`collapsible="icon"`（可折叠成图标条）
- Header **56px**，`sticky top-0 z-10`，半透明 `bg-background/80` + `backdrop-blur`
- 一级分组用 `text-[10px] uppercase tracking-[0.14em]` 的小标题，共 3 组

### 3.2 列表页（`/`）

```
┌─ Hero（1310×150，radius 14，p-24）─────────────────────────────┐
│ ╱╲ 装饰：两团 blur-3xl 光斑（primary/10 右上、accent/10 右下） │
│ ≋ TRACE INGEST PIPELINE        [下载chrome插件] [上传 trace.zip]│
│ 上传 Playwright trace.zip                                       │
│ 异步状态机 queued -> hashing -> ... -> ready，最大 200MB。      │
└──────────────────────────────────────────────────────────────────┘
┌─ 指标卡 × 5（252×106，gap 12）──────────────────────────────────┐
│ 全部 TRACE │ 就绪  │ 解析中 │ 失败  │ 总操作数                  │
│ 5          │ 5(绿) │ 0(青)  │ 0(红) │ 131                       │
│ 含软删除   │       │        │       │ actions                   │
└──────────────────────────────────────────────────────────────────┘
┌─ 搜索行 ────────────────────────────────────────────────────────┐
│ 🔍 搜索 filename / trace_key    [筛选] 全部 ready parsing ...  │
└──────────────────────────────────────────────────────────────────┘
┌─ 表格（1308 宽，行高 53）───────────────────────────────────────┐
│ TRACE_KEY 文件名 版本 状态 AI分析 操作 快照 大小 BUILD_DATE 上传│
│ b4a30bc5  recorded-…  版本未知 [就绪] [未分析] 4  7  2.3MB  -  98│
│ …                                                               │
└──────────────────────────────────────────────────────────────────┘
```

关键手法：
- **Hero 带渐变**：`bg-gradient-to-br from-card via-card to-primary/5` + 两团
  `blur-3xl` 光斑，是整个界面唯一的"装饰性"元素
- **指标卡数字 2xl + 分色**（绿=就绪 / 青=进行中 / 红=失败 / 白=其他）
- 表格行高 53px，比常见 36–40 更松，因为每行有两行文本

### 3.3 操作详情页（`/detail?tid=N`）—— 核心页面

```
┌ 顶部信息条（高 ~48）────────────────────────────────────────────┐
│ ⬛ 5a02c4ee374fa.zip                    [🏷 标注]              │
│    5a02c4ee374fa62141ffcb…                                      │
│    BUILD -  VERSION -  DEPLOY_MODE -  BUILD_DATE -  ACTIONS 42  │
│                                                    SNAPSHOTS 240│
└──────────────────────────────────────────────────────────────────┘
┌ Tab 条（12px，下划线式，高 30）─────────────────────────────────┐
│ ▎UI 操作  接口请求  截图播放  Diff  事件  AI 分析                │
└──────────────────────────────────────────────────────────────────┘
┌─ 内容卡（1328×878，bg-card，radius 12，overflow-hidden）────────┐
│ ┌─ 360px ───────────┬─ 剩余 943 ──────────────────────────────┐ │
│ │ [操作序列][DOM元素]│ DOM 快照预览                    [标签]  │ │
│ │ all ▾ [✓仅保留] 🔍 │ 5a02c4ee…frame@d88fd8cc… phase input  │ │
│ │                    │ before •input• after   🔍 缩放        │ │
│ │ 05 fill      ⌫ 跳转│ ┌───────────────────────────────────┐ │ │
│ │  input[...]        │ │                                   │ │ │
│ │  https://elbe…     │ │      真实页面（iframe）            │ │ │
│ │ 06 fill      ⌫ 跳转│ │      ← 白色底，1242 个节点         │ │ │
│ │ 09 click           │ │      4 个 <style>，4 张图          │ │ │
│ │  privacy-agreement │ │                                   │ │ │
│ │ 11 click           │ │                                   │ │ │
│ │ 15 click           │ └───────────────────────────────────┘ │ │
│ │ 21 click           │                                       │ │
│ │  //li[role='menuitem│                                       │ │
│ │  ⚠ Timeout 5000ms  │                                       │ │
│ │ 25 click      ⌫ 跳转│                                       │ │
│ └────────────────────┴───────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────┘
```

**这是整个设计的价值所在，必须完整理解：**

- 左栏 **360px** 固定，内部再分两个 tab（操作序列 / DOM 元素）
- action 行是**双行**：`方法 + selector`，下面是 `page_url`；失败行加
  红色 `Timeout 5000ms exceeded` + 「跳转」链接
- 右栏是**三合一**：`DOM 快照预览` 标题 + 帧信息 + 相位切换（before/input/after）
  + 缩放按钮 + **真实页面 iframe**
- iframe 尺寸实测 **943×471**，`sandbox="allow-same-origin allow-scripts"`，
  内容是 `srcDoc` 内联的完整 HTML（1242 个节点、4 个内联 `<style>`、4 张图）
- 预览区背景 **`oklch(14% .020 195)`**（比卡片更深），让白色页面对比出来
- 相位切换是**胶囊按钮组**（`before •input• after`），当前项高亮

⚠️ 注意：默认相位是 **`input`** 而不是 after（`defaultSnapshotPhase(cur.has_input)`）
——因为 `input` 才是"操作发生的那一刻"，after 可能已经跳走了。

---

## 4. 组件清单与规模

| 区块 | 文件 | 行数 | 调用的端点 |
|---|---|---:|---|
| 布局外壳 | `routes/__root.tsx` + `app-sidebar.tsx` | 186 | — |
| 列表页 | `routes/index.tsx` | 298 | traces CRUD / upload |
| 上传 Hero | `trace/trace-upload-hero.tsx` | 120 | — |
| 指标卡 | `trace/trace-stats-bar.tsx` | 30 | — |
| 表格/工具栏 | `trace/trace-table.tsx` + `toolbar` | 140 | — |
| 详情页骨架 | `routes/detail.tsx` | 294 | trace / filmstrip |
| **操作详情** | `detail/operation-view.tsx` | 228 | actions / elements |
| **快照预览** | `snapshot/snapshot-preview.tsx` | 194 | `page.html` |
| 元素面板 | `snapshot/dom-elements-panel.tsx` | 111 | — |
| action 列表/筛选 | `snapshot/action-list.tsx` + `filter-bar` | 465 | — |
| 网络 | `detail/network-view.tsx` | 739 | network |
| 截图播放 | `detail/filmstrip-player-view.tsx` | 380 | filmstrip |
| 标注工作台 | `annotate/*` (18 文件) | 3,483 | 22 个端点 |
| 审阅 | `review/*` (4 文件) | 1,184 | 12 个端点 |
| 素材库 | `library/*` (6 文件) | 1,119 | 9 个端点 |
| 覆盖率 | `routes/coverage.tsx` + 5 组件 | 1,088 | 3 个端点 |
| 设置 | `settings/*` (12 文件) | 1,984 | 14 个端点 |
| 监控 | `monitor/*` (8 文件) | 586 | 5 个端点 |
| shadcn 底座 | `components/ui/` (37) | 2,775 | — |

**信息密度分布不均衡**：真正服务于"看懂 trace"的只有
`operation-view + snapshot/*` 约 **1,000 行**，
其余 25,000 行服务于标注、审阅、素材库、覆盖率、监控、设置。

---

## 5. 数据契约（前端依赖的后端形状）

旧前端的一切路径都以 **`project_id`** 打头：

```
/api/projects/{pid}/traces/{tid}/actions
/api/projects/{pid}/traces/{tid}/snapshots/{action_key}/{phase}/elements
/api/projects/{pid}/traces/{tid}/snapshots/{action_key}/{phase}/page.html
/api/projects/{pid}/pages/{page_id}/annotations
```

快照的身份是 **`(action_key, phase)`** —— 一个 action 对应一个快照。

`DomElement` 形状：

```ts
{ tag, selector, text, attrs?, depth?, parent_selector?,
  visible?, element_name?, annotated, current_selector?,
  review_status?, occurrence_count? }
```

---

## 6. 已知缺陷（重新设计时应当修掉）

| # | 缺陷 | 实测证据 | 影响 |
|---|---|---|---|
| 1 | `border` 对比度 **1.43** | oklch 计算 | 低于 WCAG 3:1，表格分隔线几乎不可见 |
| 2 | `accent` 语义双重占用 | shadcn 约定 `accent`=悬停底色，此处设为暖橙 | `button.tsx` 的 `hover:bg-accent` 让 ghost/outline 按钮悬停变橙块 |
| 3 | 中文回落到系统字 | `Noto Sans SC` 在 CSS 变量里但不在 `<link>` 里 | 中英混排基线不一致 |
| 4 | 字号无尺度 | 474 处任意值 | 可维护性差；但也是密度高的原因，需权衡 |
| 5 | 快照预览依赖**旧数据模型** | 一个 action ↔ 一个快照 | 无法表达"一个 action 在多帧有多个快照"（iframe 场景 62%） |
| 6 | iframe 内部元素**不可见** | 元素清单路径没有跨帧 | iframe 里的目标恒为"找不到" |
| 7 | `log` 事件完全丢弃 | 315 条 locator 日志一条没存 | 无法回答"locator 到底等了什么" |
| 8 | 快照丢失 32% | 240 条只入库 162 | `input` 快照 92→14 |
| 9 | 三字体全走 CDN | 3 个 Google Fonts 请求 | 内网/离线环境字体缺失 |

---

## 7. 重新设计时的自由度

**必须保留的（这是它的价值）：**

1. 暗色默认 + 单一色相（195）奠定基调，primary 青作唯一"可交互"信号
2. 5 级表面深度（14/16/20/24/26%）——尤其**预览区比 chrome 更深**这一手
3. 操作详情页的三栏：**action 列表 / 真实页面预览 / 相位切换**
4. 预览区把快照渲染成**真实可看的 HTML**，而不是元素列表
5. 表格行高 ≥50px（双行文本）
6. 指标卡的"大数字 + 分色 + 小字提示"三段式
7. Hero 的装饰性光斑——整个界面唯一的"不功能性"元素，负责第一印象

**可以自由改的：**

1. 字号尺度（建议 5 级：10/11/13/15/17，但保留 10px 这一档作为高密度区专用）
2. 侧边栏分组（旧版 3 组 9 项，新系统只需要 2–3 项）
3. 表格密度、卡片圆角（14px 偏大）、Hero 是否保留
4. `accent` 应当归还为中性悬停色，另立 `mark` 作为"操作目标"的强调色
5. 字体改全系统栈（零外部请求）

**必须新增的（旧版没有）：**

1. **`(frame_id, seq)` 快照导航** —— 一个 action 可能跨多帧多快照，
   需要表达"这步操作在 main 和 iframe 里各自是什么状态"
2. **locator 日志时间线** —— 315 条证据，回答"等了什么、命中什么"
3. **"AI 实际收到的 JSON"** —— 调 prompt 时唯一的自证依据

---

## 8. 关键尺寸速查（给设计稿用）

```
视口基准            1600 × 950
侧边栏              255（折叠后 ~48）
Header              56
内容区 <main>       1344 × 894
详情页内容卡        1328 × 878   radius 12
左 action 栏        360
右预览区            943 × 471
Hero                1310 × 150   radius 14   padding 24
指标卡              252 × 106    radius 14   padding 16   gap 12
表格行高            53
Tab（主）           30 高，12px，下划线式
Tab（次/胶囊）      24 高，10px，radius 4
```
