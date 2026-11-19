# 定位候选：元素的「几种写法」与非正式层存储

这一篇讲**第三种定位字符串**：`dom-regions.md` 里 `selector` 是**身份**，
`locator-strategy-review.md` 里 `locator` 是**可读写法**，这里讲
**候选**——同一个元素的多种独立写法，各自带置信度与依据。

## 0. 一句话

**候选是「这个元素还有哪些写法能选中它」，与「人有没有把它存成定位」无关。**

```
pages/{page_key}/candidates.json    候选的非正式层（by_archive → by_selector → candidates[]）
```

三种定位字符串的分工（**不要混用**）：

| 名字 | 是什么 | 谁产生 | 在哪落盘 |
|---|---|---|---|
| `selector` | **身份**：`nth-of-type` 结构路径，跨快照配对用 | 采集时 `stableSelector()` | `locators.json` |
| `locator` | **可读写法**：能拿去别处用的标准 CSS | 采集时 `safeLocator()` | 不落盘（现算） |
| **候选** `candidates[]` | **多种独立写法** + `confidence` + `basis` + `why` | `locatorCandidates(el)` | **`candidates.json`** |

身份 selector 拿去别处用不了（列表一重排就错位），这正是候选存在的理由。

## 1. 为什么要单独一个文件

`docs/ai-locator-plan.md` 曾把「候选不进存储」记为结论，理由是"要动存储契约 +
向后兼容 + 后端测试，不混在日常改动里"——那是**延后**，不是否决。

现在做它的方式是**独立文件**，绕开了那条理由的全部代价：

- `locators.json` 形状**一个字没改**（它的 `selector` 仍是身份，没有候选字段）；
- 删除 `candidates.json` 不损失任何已保存资产（最坏退化成"复算一遍"）；
- 与 `ai_suggestions.json` 同构（按 `archive_key` 分区、`page_lock`、原子写）。

**为什么不写进 `regions.json`**：`regions.json` 重写块时是**整份覆盖**
（块是"单独保存"的），候选会跟着丢。独立文件按 `archive_key` 分区，互不干扰。

## 2. 数据结构

### 2.1 文件形状

```jsonc
// pages/{page_key}/candidates.json
{
  "version": 1,
  "by_archive": {
    "decdcbc92dd32b5c": {              // 分区键 = archive_key
      "generated_at": "2026-11-16T02:45:25Z",
      "source": "recompute",            // collect（前端上报）| recompute（服务端复算）
      "by_selector": {
        "div:nth-of-type(1) > … > a:nth-of-type(1)": {
          "tag": "a",
          "text": "最近访问",
          "candidates": [
            {"locator": "a.logo", "confidence": 70, "basis": "class", "why": "应用语义 class"},
            {"locator": "[data-auto='x']", "confidence": 95, "basis": "testHook", "why": "测试钩子"}
          ]
        }
      }
    }
  }
}
```

`by_selector` **缺席某个元素** = "算过、但这个元素一条候选都没有"。
这与"没算过"是两件事：后者由**分区是否存在**表达，不由单个元素表达。
混成一个会让每次读都重新复算。

### 2.2 ★ 两套键并存是刻意的

| source | 键是什么 | 为什么 |
|---|---|---|
`collect`（前端上报） | `stableSelector()` 的结果 | 与 `locators.json` 的 `selector` **同串**，采集前后配得上 |
`recompute`（服务端复算） | 冻结视图的 `elements[].sel` | 与 `get_page` / `get_view` 里调用方看到的**同串** |

两者在真实归档里**不是同一批字符串**，所以同一个归档同时存在两套键是正常状态，
读侧（MCP / HTTP）如实返回，调用方按手上有哪种键来查。

> 实测：当前 HEAD 上复算键 ∩ `get_page` 的 `sel` = **193/193**（完全一致）。
> 早期实现用 `stableSelector()` 做复算键时交集只有 1/193 —— 那是被修掉的缺陷。

#### 代价：同一元素可能有**两条记录**

两套键的直接后果是：同一个元素可能同时以两种键出现在 `by_selector` 里，
**各带一批候选，`best` 可能不同**。这不是 bug，但调用方必须知道怎么选。

实测（`798520b78c89ebca`，124 条复算 + 1 条上报 = 125 条）：

    recompute 键 'aside[data-auto="callback"]'  →  3 个候选
    collect   键 'aside.callback-aside'         →  1 个候选
    ★ 同一个 <aside> 元素，两条记录

**调用方应优先用 `get_page` / `get_view` 返回的 `sel` 去查**，因为那是它手上
唯一与"这一屏"绑定的键，且复算覆盖了该归档的**全部**页面元素（不只被标注过的）。

为了能分辨，`get_locator_candidates` 的每条元素带 `key_kind`：

| `key_kind` | 含义 | **来源 / 写入路径** |
|---|---|---|
| `collect` | 前端采集时浏览器里真实算出来的 | 走 `POST /api/pages/{pk}/candidates` 上报写入 |
| `recompute` | 服务端在当前归档上算出来的 | 走 `GET /api/.../candidates` 或 MCP 工具的复算回写 |
| （缺省/空） | 老文件没记来源 | —— |

> **`key_kind` 记的是「写入路径」，不是「键的形态」。** 这两者在实践中通常
> 重合，但**不是**同一件事，别按前者去推后者。
>
> - **实践约定（通常成立）**：`collect` 的键是 `stableSelector()` 的结果、
>   与 `locators.json` 的 `selector` 同串；`recompute` 的键是冻结视图的
>   `elements[].sel`、与 `get_page` / `get_view` 同串。
> - **什么情况下不重合**：`source` 由**写入方**声明，不由键的字符串形态推断。
>   如果一个 view-sel 形态的键（例如 `#first-loading`）走了 `collect` 上报路径，
>   它的 `key_kind` 就是 `collect` —— 尽管它看起来像 `recompute` 键。
>   `#first-loading` 这种"没有空格/引号/属性"的简单 id 在两套生成器下**恰好
>   产出同一个字符串**，所以这条路径是可达的（实测反例）。
>
> ★ 因此：**要判断键属于哪套，看的是它从哪得到**（`locators.json` → collect 键；
> `get_page` 的 `sel` → recompute 键），而不是看 `key_kind`。
> `key_kind` 回答的是"这条记录是谁写的"，那对判断可信度有用（浏览器当时算的 vs
> 服务端现在算的），但对判断键的形态没帮助。

> 为什么 `key_kind` 用**元素级**来源而不是分区级 `source`：分区是合并的
> （前端上报会并入已有分区），分区 `source` 只代表**最后一次写入**，
> 用它回填会把早先那条错标成后来的来源。

> 为什么不去重：两套键各自对应调用方手上不同来源的字符串，去掉任何一套都会让
> 某一类调用方（只有 `locators.json` 的 / 只有 `get_page` 的）查不到东西。
> 去重只能发生在"调用方明确给了键"的那一侧，而那已经是它的选择。

## 3. 候选从哪来：两条路

### 3.1 前端上报（主来源）

采集时 `lib/locator.ts:222 locatorCandidates(el)` 已经在算候选，随保存一起上报：

```
POST /api/pages/{page_key}/candidates
{"archive_key": "...", "source": "collect",
 "elements": [{"selector": "...", "candidates": [...]}]}
```

**保存成功后才上报，且上报失败不阻断保存** —— `locators.json` 已写成功，
候选是增值信息。失败只 warn，由复算兜底。

> ★ 实测过的真实缺陷：`Pages.tsx` 每次保存**只上报当前 1 个元素**，
> 而 `write_partition` 原本是**整分区覆盖** → 采 10 条存 10 次，只有最后 1 条有候选。
> 现在 `merge=True` 显式二选一：**新键追加、同键替换**。
> 同键必须替换（不是追加），否则同一元素每保存一次多一份，`by_selector`
> 的"一键一元素"当场破掉。

### 3.2 服务端复算（兜底 + 历史归档）

没有分区时，在**冻结视图**上现算：`view/candidates.py` 逐字复刻
`locatorCandidates()`（`css-selector-generator@3.9.4` 的 `getCssSelector` +
三条补充锚点 + 唯一性验证 + 降序排序），评分复用 `view/confidence.py`。

**复算范围是冻结视图的全部元素**（`iter_view_elements`），不是 `locators.json`：

> ★ 实测过的 BLOCKER：早期实现遍历 `locators.json`，而 **6 个真实页面的
> `locators.json` 全是 0 条**（数据重建后人工标注丢了）→ 功能在任何真实数据上
> 都是死的，而所有测试是绿的。候选与"人有没有存成定位"无关——
> 人正是**看着候选**才决定要不要保存，顺序反了。

真实归档实测（`limit` 不影响这里的计数）：

| archive_key | 元素 | 候选 |
|---|---|---|
| `db777c1e1a64bde5` | 13 | 29 |
| `98df87e4d96fd67d` | 94 | 94 |
| `798520b78c89ebca` | 124 | 193 |
| `decdcbc92dd32b5c` | 193 | 268 |
| **合计** | **424** | **584** |

### 3.3 求值器必须支持 `>> nth=N`

冻结视图里重名选择器带 Playwright 消歧后缀，实测某归档 193 个元素里 **124 个**
是这形态。不认它这 124 个元素的候选会**整片消失**，而前端 parity 夹具里
一个 `nth=` 都没有——**只有真实数据能证明这条必要**。

### 3.4 性能：必须复用求值上下文

193 个元素逐元素各建一份求值上下文实测 **32 秒**（`_step_matches` 跑 5700 万次）。
复用 `view_candidates.Document`（tag 索引 + class 缓存 + 求值记忆化）后 **1.3 秒**。
三种缓存都不改变结果（逐条相同）。

## 4. HTTP 接口

| 方法 | 路径 | 用途 |
|---|---|---|
| `POST` | `/api/pages/{page_key}/candidates` | 上报（`source=collect`，合并） |
| `GET` | `/api/pages/{page_key}/candidates?archive_key=` | 读取 |

## 5. MCP 工具 `get_locator_candidates`

**只读**，归 `read` 档（与 `list_pages` / `get_page` 同级：只花 token、不改状态）。

```jsonc
{"page_key": "...", "archive_key": "", "selectors": ["..."], "limit": 40}
```

| 参数 | 说明 |
|---|---|
| `page_key` | 必填，取自 `list_pages` |
| `archive_key` | 留空 = 该页**最新**归档（不猜，路由层翻译成明确 key） |
| `selectors` | 留空 = 该归档全部；给一组就按序只回这些 |
| `limit` | 默认 40，上限 200 |

返回每条元素带 `best`（置信度最高那条），方便直接取用：

```jsonc
{
  "page_key": "...", "archive_key": "...",
  "source": "cached",              // cached | recompute
  "generated_at": "...",
  "returned": 40, "total": 124,
  "elements": [
    {"selector": "aside[data-auto=\"callback\"]", "tag": "aside",
     "candidates": [{"locator": "[data-auto='callback']", "confidence": 95,
                     "basis": "testHook", "basis_label": "测试钩子", "why": "测试钩子"}],
     "best": {"locator": "[data-auto='callback']", "confidence": 95, ...}}
  ]
}
```

> 实测默认 `limit=40` 时的响应体积：
>
> | archive_key | 元素总数 | 响应大小 |
> |---|---|---|
> | `798520b78c89ebca` | 124 | 14.1 KB |
> | `decdcbc92dd32b5c` | 193 | 15.3 KB |
>
> `total` 如实给出（是**元素总数**，不是 `returned`）。

### 5.1 失败模式（都不 500）

`candidates.json` 是**外部可写**的非正式层（前端上报、人手工改、旧版本写的）。
MCP **没有"500"这个语义**：调用方是 AI，拿到 500 只会重试或换工具，
**永远不知道数据坏了**。所以坏结构一律降级成 `200 + why`：

| 坏结构 | 返回 |
|---|---|
| `by_selector` 是字符串 / 数组 | `200` + `why="bad_partition"` |
| 某条 `candidates` 是字典 | `200`，该元素保留、候选为空 |
| 元素值是字符串 | `200`，丢掉该条 |
| 分区是数组 / 顶层不是 JSON 对象 | `200` + `why` |
| `selectors` 指向求不到的元素 | 进 `missing`，**绝不造假候选** |

**类型守卫只在存储层读侧写一次**（`normalize_partition` / `partition_is_usable`），
不在 `routes_mcp` 打补丁 —— 读这份数据的还有 `GET /candidates`、复算合并路径和
未来消费方，每个调用点各写一遍 `isinstance` 必然漏一个，而漏掉的那个就是下一个 500。

**坏分区不触发复算**：复算会覆盖那份数据，而"覆盖坏文件"与"覆盖好文件"
在用户看来是同一种不可逆操作。宁可降级读，让人看见 `why=bad_partition` 后自己决定。

## 6. 注入标记一律不当锚点

有两条**独立的**黑名单，刻意不合并（来源不同，将来要分别演进）：

| 常量 | 覆盖 | 为什么 |
|---|---|---|
`OUR_MARK_PATTERN` | `data-tv-loc` / `data-tvlocnum` / `.tvr-` | **我们**注入的（描框、编号），拿出去必然失效 |
`RUNTIME_MARK_PATTERN` | `__playwright_*` / `__puppeteer_*` / `__selenium_*` | **回放工具**运行时注入的，归档 HTML 里出现说明重渲染时带进来了 |

> ★ 实测：`[__playwright_checked_]` 在真实归档上求值 **hits=0**（属性是运行时注入的，
> 不在静态 DOM 里），却会作为候选产出。前后端**两侧都要挡**，否则上报与复算
> 会出现"同一元素上报里有、复算里没有"，且**无法自查**。
> 边界不误杀：`[x__playwright_foo]` / `#a__playwright_b` 均保留。

## 7. 生命周期：候选随归档一起消失

`services_materialize.delete_archive` 会级联清理候选分区（`drop_archive_everywhere`）。

**为什么必须级联**：`get_locator_candidates` 按 `page_key + archive_key` 读分区，
**不检查归档是否还存在**（读候选不该反查 manifest，那会让一次读盘变成一次扫目录）。
残留分区会让工具对一份**已经不存在的归档**返回 `200 + source=cached`，
而调用方无法分辨"归档还在"与"归档没了但候选还在"——那是幽灵数据。

> ★ 实现细节：这个函数被调用时归档目录**已经删了**，所以"先算 page 列表再删目录"
> 做不到。因此用一次全页扫描兜住（每页一个 JSON，代价远低于留下幽灵数据）。

## 8. 边界

| 场景 | 行为 |
|---|---|
| `candidates.json` 损坏 | 当作不存在 → 复算；复算失败 → 空 + `why` |
| 元素已不在当前归档 | 该 selector 不出现（**不造假候选**） |
| 前端上报失败 | 不阻断保存；下次读时复算兜底 |
| 候选命中多个元素 | 照常返回（`confidence` 已反映），由消费方判断 |
| 历史归档 | 首次读时复算并写回 |
| 大归档（2529 元素） | `limit` 默认 40、上限 200；`total` 如实 |

## 9. 不做

- 不改 `locators.json` 形状（那是 `locator-strategy-review.md` §7 ② 的单独阶段）
- 不改 `get_page` 或任何既有 MCP 工具的响应形状
- 不把 AI provider 接进 MCP（`ai-locator-plan.md` D1：会造出"AI 调 AI"的环，
  `mcp_tool_tiers` 的档位语义立刻失效）
- 不引入 vitest（前端只跑 `tsc` + `build`）

## 10. 相关文档

- `dom-regions.md` §6.4.2 —— 候选的存储契约（本篇是它的实现版）
- `ai-locator-plan.md` D1 / D2 —— 为什么 MCP 工具面当初不改、审批状态归 proposal
- `ai-locator-v3-plan.md` §12.4 —— 单元素（层级③）可重复生成
- `mcp-pages.md` §6 —— MCP 工具面的整体设计
