# traceview 前端

> 迁移自旧系统 `V2/frontend/` 的视觉语言，代码按 rebuild 的数据模型重写。

---

## 为什么是"迁移 + 重写"而不是整体复制

旧前端 **26,200 行 / 11 屏 / 102 个端点**，其中约 25,000 行服务标注、审阅、
素材库、覆盖率、监控、设置——这些在 rebuild 里**一个端点都没有**。

| 对象 | 旧代码 | 处置 | 依据 |
|---|---:|---|---|
| `styles.css` 主题 tokens | 159 行 | **迁移** | 零 API 耦合，只修 3 个实测缺陷 |
| `app-sidebar.tsx` | 92 行 | **迁移后删减** | 3 组 9 项 → 2 组 4 项 |
| `trace-upload-hero` | 120 行 | **迁移** | 纯视觉 |
| `trace-stats-bar` | 30 行 | **迁移** | 纯视觉，改指标口径 |
| `card` / `badge` | ~100 行 | **迁移** | 纯视觉 |
| `snapshot-preview` | 194 行 | **重写** | 写死 `projectId + actionKey + phase` |
| `snapshot_tree_serializer`（后端） | 574 行 | **重写** | 服务层依赖旧 DB |
| routes / feature 组件 | ~24,000 行 | **弃** | 无对应端点 |

**分界线很清楚**：凡是"只画 UI、不取数据"的都能迁移；凡是"决定取什么数据"的
都要重写——因为 rebuild 的数据形状变了（一个 action ↔ 多帧多快照，
而不是 `action_key + phase`）。

---

## 五屏

```
#/                    Traces     上传 Hero + 指标卡 + 表格
#/t/{id}?a={action}   Inspector  action 列表 / 真实页面预览 / 右侧抽屉
#/pages?arch={key}    Pages      URL 目录树 + 归档 DOM 展示（完全物化）
#/t/{id}/frames       Frames     全量 (frame_id, seq) 槽位
#/health              Health     服务状态
```

侧栏「操作详情」不写死目标：**当前停在的 trace → 上次打开过的 → `/t/0`**。
`/t/0` 不是坏链接，而是"还没打开过任何 trace"的明确空态 + 出口；
记住上次打开的那份之后，这个入口一击直达（此前它硬编码 `#/`，
人已经在列表页时点它等于原地重载 —— 看着就是"点了没反应"）。

### Pages（DOM 页面归档台）

```
┌─ 侧边栏 ─┬─ URL 目录 300 ──────┬─ DOM 展示 ────────────────────────┐
│ 230px    │ example.com     12  │ [页面 URL] [新窗口] [删除]        │
│ TRACE    │   /dashboard     5  │ ┌───────────────────────────────┐ │
│  导入列表│     traceA after@29 │ │  归档静态页（iframe）          │ │
│  操作详情│   /users/:id     7  │ │  资源已本地化：删源 trace 仍在  │ │
│  DOM 页面│     traceB after@4  │ └───────────────────────────────┘ │
│ 系统     │                     │ 源 traceA · 27/27 资源 · 7.9MB     │
│  MCP     │                     │                                   │
└──────────┴─────────────────────┴───────────────────────────────────┘
```

- **树是归档的投影**：节点 = `host → 归一化路径`（`/users/:id`），有归档才有节点。
  页面身份来自后端 `actions.page_url`，不是帧 URL。
- **归档追加在末尾**：目录树按 `created_at` 升序（后端 `list_archives`），新归档落在
  该路径下最下面并被滚进视野。插到最前会让"刚归档的那一屏"把别人挤下去，人得
  重新找自己刚才看的节点。
- **只看归档页**：不做"临时预览某个 trace 的快照"。看到的东西 = 存下来的东西。
- **区域标注（P2）**：点工具栏「标注」进入标注态 —— hover 出**红框**（元素 + 尺寸），
  点左键就在**点击处**弹框：填名称、选类型，保存**这一块**；取消 = 这块不存在（它从没写过盘）。
  点到文字/图标上时按住 `Shift` 再点取外层容器（`parentRegion`：只上一层，且跳过同尺寸包装）。
  **拖框**框住多个同级元素 → 合成一块（`sel` = 共同父容器，`members[]` = 成员清单，
  `box` = 并集，签名多一段成员摘要）；框里没有"整体被框住"的元素时退化成落点那一块。
  拖框时**绿框实时预览**吸附结果（`将选中 N 个元素`），松手后蓝色虚线框 = 待保存 ——
  画的框不会被原样存下来，存下来的是它对应的 DOM 元素并集（手抖画大了会自己收回来）。
  覆盖率门槛 75%；另外"面积 ≤ 1.2 倍且覆盖 ≥ 40%"的元素也收（否则框住半行列表会
  退化成几个文字单元格）。
  命中已标过的同一元素/同一组成员 → 弹框进编辑态，多一个「删除」。
  ★ 没有右侧常驻面板：那个面板要占 288px，页面被压到 60% 看不清；标注是"点一下、填一下、
  存一下"的短动作，弹框贴着光标更省视线（弹框可拖动）。
  ★ 已保存的框**只是边框**（`pointer-events: none`），只有左上角**编号**角标可点
  （不显示名字，名字在「区域 N」下拉里）—— 框一旦吃掉鼠标，整块区域的页面内容就点不动了。
  角标在标注态也可点：否则"整个列表"这种大容器，点哪儿都只选到里面的行，选不中区域本身。
  ★ 编辑态（弹框开着）框上有 **8 个把手**可拖边改大小；只改 `box`，`sel`/`signature`
  不动，**保存才落盘**，取消即丢弃。
  ★ 工具栏「区域 N」是下拉入口：按编号列出所有块（名字 / 类型 / 成员数），点一行进编辑态。
  ★ 区域必须锚定 DOM 元素（选择器 + 跨快照 `signature`），不能是自由矩形 ——
  否则下一屏没法找到"同一块"。
- **单块视图（P3）**：`#/pages?arch=<key>&region=<signature>` 只显示这一块。
  ★ **同一个 iframe 换个裁剪窗口**（`components/pages/ArchiveCanvas.tsx`），不是把区域的
  DOM 抽出来重画 —— 抽出来会丢祖先的 flex/grid 上下文和样式作用域，还要重载 7MB 页面。
  结构不变、只有 style 变，所以切模式 **iframe 不重载**（页面脚本状态也保留）。
  缩放只缩不放；**只读**（`iframe { pointer-events: none }`，误点不会把归档页导航走）。
  工具栏：返回整页 / 上下一块 / `n/N` / 复制链接 / 浮动；`Esc` 回整页。
  URL 存 signature 不存序号（分享指向"同一块"，序号在不同快照会变）；
  找不到该区域时明确提示，**不静默回退**。
  ★ **布局**：切块列表是**固定列**（导航不该飘）；定位 / 详情是**可移动浮动面板**
  （标题栏有握把 `⠿`，拖它移动；`×` 只关自己；关定位时详情一起关）。
  首次按画布右边缘摆放定位，详情摆在它旁边（右边放不下就左边 —— 实测 1920 窗口
  里右边会整块出屏）。位置**受控在 Pages**，只在拖动时改。
  ★ 面板**不重复渲染标题栏**：`MovablePanel` 通过 `DragCtx` 把拖拽事件注入
  `PanelShell` 的标题栏，可移动是容器的能力，面板本体一行不用改。
- **三个面板是独立模块**（`RegionListPanel` / `LocatorListPanel` / `LocatorDetailPanel`）：
  **只要数据、只报告意图、不假设位置**。它们不 import hook、不导航、不调 API，
  所以放进弹框/抽屉/对比视图都能用。
  样式唯一来源是 `components/ui/panel.tsx` 的 `PanelShell` / `panelRowClass`。
  ★ 定位详情标题栏的 `×` 是**停用**开关（不是删除）：点了这条变灰、不参与后续对比，
  再点恢复；真正的删除在底部（不可逆动作不该和开关长得一样）。
- **定位（`locators.json`）**：区域是容器，定位是容器里的东西。
  `elementsInRegion()` 采集判据：中心点在区域内 + ≥6×6 + 可见 +（有自己文本 或 可交互元素），
  纯布局 `div` 不收（否则列表每行会同时出现行/格子/span）。采集**不覆盖**人填的
  name/desc/note；`local_box` 与 `page_box` 存两份（改区域框不篡改历史定位的页面位置）。
- **区域作用域**：`lib/regions.ts` 的 `RegionScope` + `toLocal/fromLocal/locateInScope/
  regionAt/fitScale` 是后续"定位 / 跨快照对比"的统一坐标系 —— 对比按区域左上角对齐，
  不按页面对齐（内容变化会让页面坐标整体漂移）。
- **预览按记录视口渲染**：`viewport_w/h` + `transform: scale()`，不是拉伸铺满。
  区域坐标相对视口才有意义，拉伸会让同一块在不同窗口落到不同位置。
  **只缩不放**（>100% 是把 iframe 布局按像素拉伸，字会糊）；窗口比页面宽就 1:1 居中。
  缩放依赖 `stage` 的实测尺寸，所以测量 effect 必须把「选中项」也列进依赖 ——
  树还没到时预览台还没挂载，只跟着 URL key 跑会永久错过测量，退化成写死的 50%。
- **添加 = 选 Snapshot 弹框**（交互照旧系统 `snapshot-picker-dialog`）：
  左侧按 trace 折叠、右侧实时预览 + 相位页签、底部「归档这一屏」。
  确认时传**显式 `frame_id + seq`** —— 只传 `action_key + phase` 时，相位缺失会让
  后端退回"该帧最后一个 after"，静默归档成另一屏。
- **预览台固定 1120×630（16:9）**，从打开到关闭一个尺寸。
  试过三版"更聪明"的：按可用空间算、按窗口高度撑满、按页面比例算高度。前两版
  在宽窗口下把弹框顶到 96vw×92vh（像整屏应用）；第三版没有黑边，但快照的
  viewport 一到位框就换高度 —— 实测就是"比例异常 + 闪一下"。所以回到最笨的：
  一个常量。
  ★ 16:9 的页面正好铺满（1280×720 → 0.875）；非 16:9 的留**对称**黑边
  （实测 2048×1031 → 上下各 33px）。页面像素永远不被拉伸 —— 拉伸出来的
  "满框"是假的。
  ★ 实测无抖动：空态 / 加载中 / 2:1 页面 / 16:9 页面，四段采样都只有
  `stage 1120×630 | dialog 1466×776` 一个值。
  ★ 尺寸也不取决于**选了哪条**：早先按弹框内容算，展开 trace 就多 66px →
  弹框变高、重新居中、预览台整块上下跳。
  ★ 没有"初始分辨率"兜底：`vw/vh` 只来自 lite 视图，iframe 等它成功才渲染。
  ★ 弹框宽 1466，窗口 <1530 时右边缘会被 `max-w-[96vw]` 裁掉（要兼容更窄的
  窗口就把宽高一起降，比如 960×540）。
- **默认收起全部 trace**：19 份 trace = 188 行 action，全展开等于让用户先滚一遍
  不相干的东西。只有"上次归档用的那份"默认展开并选中（`lib/memory.ts`），
  找不到（源 trace 已删）就安静地不恢复。搜索时自动展开命中的 trace。
  ★ 不变式：**有选中 ⇒ 那一支是展开的**。收起正在预览的那一支会连选中一起
  清掉 —— 右侧预览一条左侧看不见的 action 是最容易让人以为"点错了"的状态。
- **「只显示当前页面」默认不勾**：一进弹框就收窄范围通常不是此刻的意图，而且
  让人看不出"是没候选还是在过滤"。
- 弹框用原生 `<dialog>`（`components/ui/modal.tsx`）：Esc / 焦点陷阱 / backdrop
  浏览器已经给好，不值得为它引入 `@radix-ui/react-dialog`。

### Inspector（核心，布局对照旧版）

```
┌─ 侧边栏 ─┬─ action 360px ─┬─ 真实页面预览 ────────────┬─ 抽屉 420 ─┐
│ 230px    │ 过滤/方法/噪声 │ DOM 快照预览  before·after │ 元素/JSON  │
│ TRACE    │ #2  goto       │ 1920×960        缩放 53%   │            │
│  导入列表│ #4  waitFor…   │ ┌───────────────────────┐  │ i selector │
│  操作详情│ #5  fill       │ │                       │  │ 3 input…   │
│ 系统     │ #6  fill       │ │   账号登录            │  │ 10 button… │
│  健康    │ #9  click      │ │   [手机号         ]   │  │            │
│          │ #21 click ⚠    │ │   [密码           ]   │  │            │
│          │    Timeout     │ │   [   登 录       ]   │  │            │
└──────────┴────────────────┴───────────────────────┴───┴────────────┘
```

你选定的方案：**真实页面预览占主视图，元素树与 AI JSON 收进右侧抽屉**。

抽屉里两个标签：
- **元素** —— `i / tag / selector / text`，target 行带琥珀竖条与左边界
- **AI 输入 JSON** —— 整份 `/context` payload，带字符数与 token 粗估

---

## 样式：迁移了什么、修了什么

### 沿用的旧版手法（这些是它"好看"的原因）

1. **5 级表面深度**，其中最巧的一手是**预览区比 chrome 更深**：

```
14%  预览区    ← 反向突出白色页面内容
16%  侧边栏
20%  页面底
24%  卡片
26%  浮层
```

2. **暗色默认 + 单色相**（195 青绿）奠定基调
3. **Hero 带渐变 + 两团 blur-3xl 光斑**——整屏唯一"不功能性"的装饰，负责第一印象
4. **指标卡三段式**：小字标签 / 大数字分色 / 小字提示
5. **表格行高 ≥50px**（双行文本）

### 修的三个实测缺陷

| 缺陷 | 旧值 | 现在 |
|---|---|---|
| `border` 对比度 1.43 | 单档 | 拆两档：`border` 发丝线 / `border-strong` 可见分隔（2.1） |
| `accent` 语义双重占用 | 亮橙 `oklch(.76 .15 55)`，但 shadcn 里它是悬停底色 → ghost 按钮悬停变橙块 | `accent` 归还中性悬停色；`mark` 承接"操作目标"的琥珀强调 |
| 字体全走 Google CDN | 3 个外部请求，且中文 `Noto Sans SC` 不在 `<link>` 里 → 中文回落系统字 | 全系统栈，零外部请求，中英基线一致 |

对比度实测：

```
foreground / background     15.2    primary / panel   8.6
muted-foreground / panel     6.2    mark / panel      9.3
faint-foreground / panel     4.7    border-strong     2.1
```

字号 5 级：`2xs` 10 / `xs` 11 / `sm` 13 / `base` 15 / `lg` 17。
**保留 10px** —— 旧版 374 处用它，高信息密度是本产品特性。

---

## 后端为前端新增的三块

| 端点 / 能力 | 行数 | 说明 |
|---|---:|---|
| `GET /api/traces/{id}/html` | ~110 | 快照 → 完整 HTML 文档（iframe `src` 直用） |
| `traceview/view/render.py` | ~430 | DOM 树 → HTML：剥脚本、资源改写、CSS 内联、iframe `srcdoc` 嵌套 |
| `traceview/parse/resources.py` + `api/services_resource_index.py` | ~200 | `trace.network` → URL→sha1 索引，落盘缓存（编排层在 api，parse 只认 ZipFile 句柄） |
| `GET /api/traces/{id}/frames` | ~35 | 全量槽位 |
| `size_bytes` in `/api/traces` | 6 | 表格"大小"列 |

**资源映射的关键实测**：`trace.network` 里 166/166 条 `content._sha1`
直接就是 zip 内的 `resources/{_sha1}` 文件名，所以不需要维护
`dict[url, sha1]` 反向表，只做两条单向构造（完整 URL / 路径）。

---

## 迁移中发现的三个真实缺陷（都已修 + 有测试）

### 1. 文档被嵌成两层 `<html>`

根节点是 `HTML` 但**没有 `<head>`** 时，`_finalize` 找不到插入点，
整体又包了一层 → `<html><body><html>…`。浏览器能容错，但
CSS 选择器作用域与 iframe 高度都会错。

### 2. 资源 MIME 只按扩展名推断

Playwright 把部分 PNG 存成 `resources/{sha1}.bin`。按扩展名给
`application/octet-stream`，浏览器**不当图片渲染**，页面出现破图标 +
尺寸文字（trace1 左上角那个 `9467` 就是这么来的）。

修法：扩展名优先，**魔术字节兜底**（PNG/JPEG/GIF/WEBP/ICO/woff/svg/CSS/JSON）。

### 3. 预览区缩放的两次错误

- 第一版用「容器高 / 缩放」反推 iframe 高度 → 960 高的页面变成 1489，
  内容挤在上半截
- 修成「快照自身视口」后又发现：**宽高都要用快照的**，只改宽度仍会留白

现在 `scale = min(容器宽/快照宽, 容器高/快照高, 1)`，宽度和高度同时收敛。

---

## 运行

```bash
# 后端
cd rebuild && uv run uvicorn traceview.app:app --port 9411

# 前端
cd rebuild/frontend && npm install
npm run dev        # 5273 → 代理 /api 到 9411
npm run typecheck  # tsc --noEmit
npm run build      # dist/，FastAPI 可直接 serve
```

`vite.config.ts` 的 `host: "127.0.0.1"` 是必需的：Vite 默认只监听 `::1`，
浏览器输 `127.0.0.1` 连不上。

---

## 结构

```
src/
├── App.tsx             按 hash 路由切 4 屏
├── styles.css          设计系统（迁移 + 修正）
├── lib/
│   ├── api/types.ts    与 serializers.py 一一对应
│   ├── api/client.ts   ~110 行
│   ├── api/hooks.ts    TanStack Query
│   ├── router.ts       ~55 行 hash 路由
│   └── format.ts
├── components/
│   ├── Sidebar.tsx     迁移（3 组 → 2 组）
│   ├── Shell.tsx       迁移（侧边栏 + 顶栏骨架）
│   ├── States.tsx      Loading / Empty / Failed
│   ├── ui/             shadcn 7 个原语
│   ├── traces/         UploadHero（迁移）/ StatsBar（迁移）
│   └── inspector/      Preview（迁移重写）/ Drawer（新增）
└── screens/            Traces / Inspector / Pages / Frames / Health
```

依赖 **15 个**（旧版 52 个）。

---

## 验收

```
后端   60 passed（新增 19 条渲染测试）
前端   tsc --noEmit 零错误
       build 299KB / gzip 92KB
真实 trace（6 个 zip）
       Traces     6 行 · 大小列真实值 · 控制台零报错
       Inspector  target i=3 <input> · 1920×960 页面缩 53% · 抽屉 11 元素
       Frames     main 77 + main 29 + iframe 68 + iframe 66
```

---

## 还没做的

| 能力 | 状态 |
|---|---|
| screencast 截图回放 | 后端 parse 无 handler；且 `ab005b51` 这类 trace 本来就没有（286 vs 0） |
| Diff / 标注 / 评审 / 素材库 | 无端点，约 14,000 行，本阶段不做 |
| 元素树虚拟滚动 | 上千元素会卡；旧版有 `use-virtual-scroll.ts`（~180 行）可迁 |
| 预览 hover 高亮联动 | 旧版有 `preview-highlight.ts`（25 行）可迁 |
