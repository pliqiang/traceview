# URL 级页面：切块、元素标注与截图（MCP 页）

这一篇讲**第二套坐标系**：前面的 `dom-regions.md` 讲"一屏截图怎么切成块"，
这里讲"这些块归谁、跨快照怎么共用一个块、MCP 怎么读它们"。

## 0. 一句话

**块属于 URL，几何属于快照。**

```
pages/{page_key}/regions.json     块只存一份（name/kind/signature/sel + boxes{}）
pages/{page_key}/locators.json    元素标注（selector/name/desc/note + observed_in）
archives/{archive_key}/shots/*.png  每块每快照的截图缓存
```

`boxes[archive_key]` 缺席 = "这块在这一屏没标注过"。这不是缺失数据，
是一个**能被表达的状态**——补一个框才是错的（那个框没人画过）。

## 1. 为什么要搬（以及搬的代价）

旧版把块存在 `archives/{archive_key}/regions.json`。直接后果：

- 同一 URL 的两次快照各自有一套块，名字、编号、id 全不相干；
- "这块上一版什么样" 无法回答——因为上一版根本不知道有这块；
- 树上的 `region_count` 是**归档的**，不是**页面的**，两个数被混着读。

搬到 URL 级后同一 URL 只有一套块。代价必须说清：

| 代价 | 处理 |
|---|---|
| 已存在的块要迁移 | `POST /api/pages/migrate`，默认 `dry_run=true`；旧文件留 `.bak`，一个字节都不改 |
| 页面文件与归档目录不同生命周期 | 删归档 → `prune_archive()` 清掉该归档的 `boxes`，块与名字留下 |
| 前端仍在用归档级契约 | 5 个旧端点保留为**适配器**（读写同一份页面级数据），前端那批改完再删 |

### 1.1 迁移的合并规则与它的边界

- 块按 `signature` 合并、标注按 `selector` 合并。
- **这是启发式**：改 `kind` 会改 `signature`；DOM 变化会让 `stableSelector`
  给出不同的 `sel`。两种情况下同一块会被迁成两块。
- 迁移报告里 `name_conflicts` 列出"同签名不同名字"的情况——**列出来给人看，
  不猜哪个对**。
- 幂等：`page.json` 已存在且该块已有该归档的 `boxes` 就跳过。

## 2. `page_key`

```
page_key = "p" + sha1(host + "|" + path_pattern)[:15]
```

16 字符、以字母开头，与 `archive_key` 同长同白名单，所以一套 `_SAFE_NAME`
能守住两者。

**host 只用于派生与内部分组，不出现在任何响应里**。对外的主键是归一化路径
（`/v/micro/collaboration/:id/:id`）——那才是"这是哪个页面"的可读答案；
host 属于部署环境（内网域名、测试 IP），暴露它没有增量信息。

代价：归一化规则一变，`page_key` 就变，旧页面目录会失去入口。**数据不丢**
（文件还在 `pages/` 下），但会变成孤儿；`GET /api/pages/tree` 的
`orphan_pages` 会把它们列出来，不假装没发生。

## 3. 数据结构

### 3.1 `pages/{page_key}/page.json`

```json
{"page_key":"p56cbaf7efe9fccd","pages_version":"page/1",
 "host":"…","path_pattern":"/v/micro/collaboration/:id/:id",
 "created_at":"…","region_count":5,"locator_count":75}
```

计数是**投影**：`refresh_counts()` 随时从两个真身文件重算。所以不存在
"计数和实际不一致"——重算一次即可。

### 3.2 `pages/{page_key}/regions.json`（`regions/2`）

```json
{"page_key":"p…","regions_version":"regions/2","revision":7,"saved_at":"…","source":"manual",
 "regions":[
   {"id":"r-mw80pora","name":"左侧导航栏","kind":"left_rail",
    "signature":"#page-left|left_rail","sel":"#page-left",
    "created_at":"…","updated_at":"…",
    "boxes":{
      "4c9bc87e153fee76":{"x":0,"y":0,"w":200,"h":1031,
        "viewport":{"w":2048,"h":1031},"scroll":{"x":0,"y":0},
        "observed_at":"…"}}}]}
```

- `signature` 是**跨快照身份**（不含坐标）；`id` 只在页面内唯一。
- `members` 可选，形态 `{sel, tag, boxes{archive→box}}`。成员的框同样按归档
  分记——它每个快照都不同，存一份会被后来者当成当前事实。
- 没传 `box` 保存 = **不动**该块已记录的几何（编辑者只看得见自己那一屏，
  他没有能力为别的快照作证）。

### 3.3 `pages/{page_key}/locators.json`（`locators/2`）

```json
{"locators":[{"id":"l1-361e1d","name":"","desc":"","note":"","enabled":true,
  "selector":"#left a","tag":"a","text":"首页",
  "region_id":"r-mw80pora","signature":"#page-left|left_rail",
  "local_box":{"x":28,"y":8,"w":16,"h":60},
  "page_box":{"x":28,"y":8,"w":16,"h":60},
  "observed_in":"4c9bc87e153fee76","actor":"migrate"}]}
```

- `selector` 是**页面内**去重键（选择器描述文档结构，跨快照是同一元素）。
- `local_box` / `page_box` **只对 `observed_in` 那份快照有效**。别的快照里
  位置未知，接口明说未知，不把旧坐标当现状。
- `actor`：`human` / `mcp` / `http` / `migrate`。

## 4. HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/pages/tree` | URL 目录（节点带 `page_key` / `region_count` / `locator_count`，归档带 `box_count`） |
| POST | `/api/pages/migrate` | 迁移，`dry_run` 默认 true |
| GET | `/api/pages/{pk}` | 四件事：url / DOM / 切块 / 截图地址 |
| GET/PUT | `/api/pages/{pk}/regions` | 块（真身 + 按归档的投影 `view`；PUT 响应也带 `view`） |
| GET | `/api/pages/{pk}/elements` | **全页标注**（跨快照一份）；按 `region_id` 过滤 = "这块里有哪些" |
| POST | `/api/pages/{pk}/regions/{rid}/elements` | 批量采集（只补事实） |
| PATCH/DELETE | `/api/pages/{pk}/elements/{lid}` | 改人填字段 / 删除 |
| GET | `/api/pages/{pk}/regions/{rid}/shot` | **PNG 字节**，ETag 由框哈希算 |

★ **已删除**：`/api/archives/{k}/regions|locators` 那 5 个归档级兼容端点
（前端已全部改到页面级，E2E 直接断言"不再请求它们"）。删的理由不是"整洁"：
旧契约表达不了"这块在这份快照没标注过"，只能不列出 → **界面上的块数会比实际少**，
而那个差值在界面上没有任何地方能看见。回归测试
`test_archive_level_region_and_locator_endpoints_are_gone` 守着它不被加回来。

### 4.1 `GET /api/pages/{pk}`

```json
{"page_key":"p…","url":"/v/micro/collaboration/:id/:id","url_kind":"pattern",
 "archive_count":1,"region_count":5,"locator_count":75,"archive_key":"4c9bc87e153fee76",
 "archives":[{"archive_key":"…","viewport":{"w":2048,"h":1031},
              "resource_count":0,"missing_resource_count":0,"box_count":5}],
 "dom":{"source":"frozen_view","total_elements":199,"interactive":35,
        "by_tag":{"div":120,…},"outline":[…]},
 "regions":[{"id":"r-mw80pora","name":"左侧导航栏","kind":"left_rail",
             "box":{"x":0,"y":0,"w":200,"h":1031},"elements":29,
             "shot":"/api/pages/p…/regions/r-mw80pora/shot?archive_key=4c9bc87e153fee76"}]}
```

- `include_dom`：`none`（只计数）/ `outline`（深度≤2 结构，默认）/ `elements`（扁平清单）。
- `dom.source` 恒为 `frozen_view`：数据来自冻结的 `view.json.gz`，**不重新解析 zip**
  ——归档一旦脱离源 trace，"当时是什么样"只能靠冻结数据回答；重新解析得到的是
  "今天重跑一遍会是什么样"，那是另一件事。
- 块在该归档没几何 → `box: null` + `why: "not_annotated_in_archive"`。

### 4.2 切块自带名称与范围（**没有单独的元素接口**）

`regions[]` 里每块直接带 `name` 与 `range`：

```json
{"id":"r-mw80pora","name":"左侧导航栏","kind":"left_rail",
 "sel":"#page-left","archives":["4c9bc87e153fee76"],
 "range":{"x":0,"y":0,"w":200,"h":1031,
          "viewport":{"w":2048,"h":1031},"scroll":{"x":0,"y":0},
          "observed_at":"2026-11-09T04:38:40Z"},
 "shot":"/api/pages/p…/regions/r-mw80pora/shot?archive_key=…"}
```

- **`range` 是存储里 `boxes[archive_key]` 的原样**，不挑字段：离开 `viewport`
  与 `scroll`，"200×1031 是相对哪一屏"就没有答案，截图与框也对不上。
- **MCP 那一面裁剪成 `{x,y,w,h}`**（`services_pages.brief_range`）：AI 问
  "这块在哪、多大"，那三个字段不是答案，只是多花的 token。两个面用途不同，
  各给各的，不加参数开关。
- 曾有过 `GET .../regions/{rid}/elements`（元素清单），**已删除**：需求要的是
  "页面返回里每块带名称与范围"，不是单独的元素接口。它唯一不可替代的能力
  （拿到 `element_id` 去改/删）并进了 MCP 的 `annotate_element: list`。
- 现在读元素清单走 `GET /api/pages/{pk}/elements`（**全页一份**）后按
  `region_id` 过滤 —— "这块里有哪些"是**容器的过滤结果**，不是容器的一个属性。
  为它单开端点会让同一份事实有两个来源，而两个来源迟早不一致。

### 4.3 删除语义

`PUT /regions` 是**整体替换块集合**，但几何只 upsert 本次 `archive_key` 那一份。

删掉一块时，归属它的标注被**标成孤儿**而不是删除：

```json
{"region_id":"","orphaned":true,"orphaned_from":["r-mw80pora"]}
```

响应里 `removed_regions` / `orphaned_elements` 显式回报。为什么不级联删除：
标注是"人挑出来的判断依据"（selector + 名字 + 备注），块只是容器；删容器
就把判断一起删掉，是不可逆的损失。但也不能留一个指向不存在块的 `region_id`
—— 所以清空归属、打标记。

## 5. 截图

### 5.1 为什么必须重渲染

归档里**没有任何元素坐标**（`view.json` 的 `Element` 不含 rect）。要一块像素，
只能让浏览器把整页排一遍再裁剪。

### 5.2 实测（边界明确）

无头 Chromium、`viewport=2048×1031`、归档 `4c9bc87e153fee76`、一次运行：

```
5 块 getBoundingClientRect() 与 regions.json 存的框逐块 delta=0
scrollWidth=2048 / scrollHeight=1031 / scroll=0
<script> 数 0（render.py 的 _SKIP_TAGS 已剥）
launch 151ms / goto 246ms / networkidle 517ms / 单块裁剪 41ms
```

**这只是"这条路可行"的证据，不是通用保证**：只验了一份归档的一次运行、
只比了坐标没比像素、没验字体差异。所以响应带 `shot_version` 与资源缺失数，
让"这张图是哪套渲染器出的、缺了几张图"可回答。

### 5.3 零出站

归档 HTML 里残留着原站根相对路径（实测 12 条：`/v/img/...`、
`/v2/account/logo/get` 等，**没有绝对外链**）。渲染器如果带着它们去打网络，
就等于用我们的服务器替被测页面发请求。

`make_route()` 是唯一策略：只放行 `page.html` 与 `resources/{sha1}`
（`sha1` 先过白名单），其余 `abort`。渲染结果因此是确定的。

这条有直接断言：`test_make_route_blocks_everything_not_ours` 喂假 route 逐条
验证；删掉产品里的 `abort()` 测试会红（已验证）。

### 5.4 缓存

```
archives/{archive_key}/shots/{region_id}-{hash8}.png
hash8 = sha1(box|viewport|scroll|SHOT_VERSION)[:8]
```

- 与 `page.html` 同目录 → 删归档时 `rmtree` 天然带走。
- 框变了 → 新哈希 → 新文件；渲染器升级 → `SHOT_VERSION` 变 → 全部失效重出。
- 半截文件（上次写到一半崩了）不当缓存命中，会重渲染。

### 5.5 失败模式

| 情形 | 行为 |
|---|---|
| Playwright/Chromium 缺失 | HTTP 503 + 可执行原因；MCP `found:false` + `reason` |
| 这块在该快照没几何 | 404 + `annotated_in: [...]`（告诉你去哪份快照找） |
| 框无效（尺寸 0 / 视口未知） | `invalid_box`，不出空图 |
| 归档资源缺失 | 图如实破，同时返回 `resource_count` / `missing_resource_count` |

## 6. MCP 工具（本节讲页面级 5 个；工具面**共 13 个**）

> 本节只展开**页面级**工具（与本文的 `page_key` 坐标系相关的那几个）。
> 完整工具面是 13 个，另有 trace 级的 `list_steps` / `get_view` /
> `get_step_context` / `get_screenshot` / `list_network_requests` /
> `get_network_request` / `trace_upload` / `compare_snapshots`
> （见 `routes_mcp.py` 的 `_SPECS`）。

| 工具 | 档 | 说明 |
|---|---|---|
| `list_pages` | read | 页面目录（url 不含 host） |
| `get_page` | read | 四件事：url / DOM / 切块（含名称+范围） / 截图地址 |
| `get_locator_candidates` | read | 元素的定位候选（多种写法 + 置信度 + 依据），见 `locator-candidates.md` |
| `annotate_element` | full | `list` / `add` / `update` / `delete` 四动作 |
| `get_region_screenshot` | full | 绝对 URL + 路径；`inline=true` 给真正的图片 |

**为什么 `annotate_element` 一个工具四个动作**：`add` 与 `update` 是同一件事的
两半（先采集再命名），拆成两个工具会让参数表教两遍；而 `list` 存在的唯一理由是
"拿到 `element_id`"，不单开工具免得工具面变宽。

**图片桥**：工具结果里带 `{"image":{"data":<b64>,"mime":…}}` 时，
`mcp/server.py` 把它拆成"去掉 data 的 JSON 文本 + 真正的 `ImageContent`"。
MCP 的图片是独立 content block，把 base64 塞在 JSON 里让模型读，等于让它读
几万个小写字母。`/mcp/ai` 那一面仍是纯 JSON（保留 base64）——**一份契约两种渲染**。

**绝对 URL 是配置的投影**：`url` 取自 `TRACEVIEW_MCP_URL`，不保证对本机以外可达
（配置写 9411、服务跑在别的端口时就是打不开的）。所以同时返回 `url_path`，
知道自己 base 的调用方可以从相对路径重建。宁可多一个字段，也不要让人拿着
一个"看起来对、实际连不上"的地址去猜。

**档位**：`SEED_TOOL_TIERS` 已含 5 行（全新安装自动正确）。现有库**不会自动补**
（`mcp_registry` 的设计是"缺就报、不静默补"）。本机的 `index.db` 已按下面这条
SQL 补过两批（2026-11-09：先是 4 行，后加 `compare_snapshots`；执行后
`warnings` 归零、只读档 4 个工具可见）：

```sql
INSERT OR IGNORE INTO mcp_tool_tiers (tool_name, tier_id) VALUES
  ('list_pages','read'),('get_page','read'),
  ('annotate_element','full'),('get_region_screenshot','full'),
  ('compare_snapshots','full');
```

★ 为什么 `compare_snapshots` 归"全部工具"而不是只读：它 **只读**，但响应里带走
整页逐块的左右框与 delta，比 `get_page` 大一截，而且只有"真的在查回归"的人才需要
（与 `get_step_context` 的"前后差异"同一类）。档位不是按读写分的，是按"解决哪类
问题"分的。

## 6.5 跨快照对比（`compare_snapshots` / `GET /api/pages/{pk}/diff`）

同一页面的两份快照，逐块比几何。`left` 是基准（之前），`right` 是现在。
**两个都必填**：给默认值就是替调用方猜"谁是基准"，而看反了 `delta` 的符号全错、
且不会报错，只会得到相反结论。

```json
{"left":{"archive_key":"4c9b…","label":"…","created_at":"…","viewport":{"w":2048,"h":1031}},
 "right":{…},
 "move_threshold":8,"size_threshold":4,
 "summary":{"blocks_total":5,"changed":2,"same":3,"moved":0,"resized":1,
            "moved+resized":1,"one_side":0,"no_geometry":0},
 "blocks":[{"id":"r-mw80pora","signature":"#page-left|left_rail","name":"左侧导航栏",
            "status":"moved+resized","left":{…},"right":{…},
            "delta":{"dx":0,"dy":12,"dw":0,"dh":-12},
            "left_shot":"/api/pages/…/shot?archive_key=…",
            "right_shot":"…"}],
 "limits":["只有块级：…","没有元素级 diff…","不做像素 diff…","配对只按 signature…"]}
```

状态只有六种，**没有"可能"**：

| status | 含义 |
|---|---|
| `same` | 位移与缩放都在阈值内（`delta` 仍然给出，"没到阈值"≠"没有差"） |
| `moved` / `resized` / `moved+resized` | 超阈值 |
| `one_side` | 这块在**某一侧没有几何** —— 不是"新增/删除块"：块是页面级的，它在两份快照里都在，只是那一屏没标过框 |
| `no_geometry` | 两侧都没有框（页面级块，从没在任何一屏标过） |

★ 为什么 `one_side` 不许叫"added/removed"：那等于编了一个不存在的历史，
而读的人无法从响应里看出那是编的。测试
`test_one_side_is_not_reported_as_added_or_removed` 守着这条（把状态改成
`added` 会红）。

★ **只有块级，元素级没做**，而且做不了（不是没时间）：

1. 块名/类型是页面级一份，两份快照之间不可能不同 —— 所以这里只比几何。
2. 元素级要按 selector 配对，但**标注的 selector 与冻结视图的 `sel` 是两套写法**
   （标注存 `section:nth-of-type(1) > div…`，冻结视图存 `#first-loading`）；
   实测真实页面 75 条标注在 199 个视图元素里**命中 0 条**。
3. 兜底的"相对位置 + IoU ≥ 0.5"也用不了：**冻结视图不含元素几何**
   （键只有 `attrs/depth/frame/i/nth/parent_i/path/sel/tag/text`）。
4. 像素 diff 不做：iframe 不能被 canvas 抓取，html2canvas 对 grid/flex/web font
   支持不全，出来的图会撒谎。

要真做，得先存一份"元素几何冻结"（采集时量好写进归档）—— 另一个量级的改动。
所以 `limits` 随响应走，**界面上也默认展开**（不是折叠）：折叠按钮的点击率约等于
0，而读者此刻正需要知道元素级没算，否则会把"块没动"读成"页面没变"。

## 7. 已知会错的地方

1. **迁移按 `signature` 合并**：改 `kind` 或 DOM 变化后同一块会被迁成两块。
2. **`page_key` 随归一化规则变**：规则改了，旧页面目录变孤儿（数据不丢）。
3. **页面文件读改写只在单进程内加锁**：多 worker 部署是 last-write-wins。
4. **区域框假设是视口坐标**：若标注时浏览器窗口与归档视口不一致，几何会偏；
   `clean_box` 会裁剪到视口内，表现为框位置错，不会崩溃。
5. **截图保真度受归档资源完整性限制**：真实归档 `resource_count=0`，重渲染时
   原站图片全部 404。这是归档的属性，截图如实呈现，不是截图失败。

## 8. 前端交接（**已完成**，留作记录）

这一批已经做完（提交 `fd57c36`），下面留作"改了什么、为什么"的索引：

1. `types.ts`：`ArchiveRegion.box` → 页面级 `PageRegion`（`boxes` 按归档）
   + `ScopedRegion`（本快照视角，`box` 可 null）+ `PageElement`。
2. `client.ts` / `hooks.ts`：`archiveRegions*` / `archiveLocators*`
   → `pageRegions*` / `pageElements*`，queryKey 带 `page_key` **和** `archive_key`。
3. `Pages.tsx`：读写改用 `manifest.page_key`；`real`（真身，保存带全集）与
   `saved`（本屏有框的）分开；`toSaveBody` 守住三条不变式（带全集、`box` 只给
   正在编辑那块、`members` 必须跟着带）。
4. `PageTreePane.tsx`：徽章从 `archive.region_count` 换成归档级 `box_count`，
   并把**页面级**计数放到 URL 节点上。
5. `RegionPopover` / `RegionListPanel` / `RegionOverlay` / `LocatorListPanel`：
   收 `ScopedRegion` / `PageElement`；这一屏没框的块照样列出并标"这一屏无框"。

5 个归档级兼容端点**已删除**，回归测试
`test_archive_level_region_and_locator_endpoints_are_gone` 守着不被加回来。
旧契约那处已知损失（无法表达"这块在这份快照没标注过"）随之消失。
