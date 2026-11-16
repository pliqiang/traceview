# 对接 AI 做定位分析 · 完整设计文档

> **状态**：定稿，可直接进入实现。
> **来源**：`planner` × `planner-2` 两轮代码级评审后收敛，**无未决分歧**。
> **关联文档**：`docs/ai-locator-review.md`（现状基线，46 分，讲"旧系统为什么不够"）、
> `docs/locator-strategy-review.md`（定位生成/修复该用什么）、
> `docs/mcp-pages.md`（页面/切块/标注的数据模型）。
> **本文档回答的是第三件事**：我们自己怎么调 AI 来做定位分析——
> 含**提示词怎么写**（§6）与**要不要给图**（§7）。
>
> 本文档是这件事的**唯一说明**，不另建第二份设计说明（与本仓库
> "代码注释即文档"的约定一致）。所有行号指向 `rebuild/` 下当前代码。

---

## 目录

1. [目标与范围](#1-目标与范围)
2. [结论摘要（七问）](#2-结论摘要七问)
3. [设计原则（D1–D5）](#3-设计原则d1d5)
4. [总体架构](#4-总体架构)
5. [数据契约](#5-数据契约)
6. [提示词设计](#6-提示词设计)
7. [视觉输入](#7-视觉输入)
8. [Provider 契约](#8-provider-契约)
9. [HTTP API 契约](#9-http-api-契约)
10. [审批与状态机](#10-审批与状态机)
11. [三处必须照做的收敛](#11-三处必须照做的收敛)
12. [实现清单与验收](#12-实现清单与验收)
13. [测试计划](#13-测试计划)
14. [风险与边界](#14-风险与边界)
15. [明确不做](#15-明确不做)
16. [评审记录](#16-评审记录)
17. [附录 A：实测事实](#附录-a实测事实)
18. [附录 B：与旧系统 V2 的取舍对照](#附录-b与旧系统-v2-的取舍对照)

---

## 1. 目标与范围

### 1.1 一句话

**AI 的输出不是一段文字，是一次「写入提案」；所以内核只有一个函数
（`services_ai`），对外只有 HTTP + 后台 job 两个入口，MCP 工具面一行不改。**

### 1.2 要解决的问题

`rebuild/` 已经把 "trace.zip → 结构化视图" 这条主线做对了（`/view` 热路径 1.6ms、
快照 0 丢失、`log` 事件全量入库）。但"**AI 拿到视图之后怎么给出定位结论**"
这一层完全空白：

| 现状 | 后果 |
|---|---|
| `/mcp` 只提供**给别人的 AI 读**的工具面（当时 12 个，现 13 个 —— 新增了 `get_locator_candidates`） | 我们自己的界面里没有任何"AI 帮我定位"的能力 |
| `target.resolve` 只做 L1/L2/L2b 三条确定性规则 | 纯展示节点、跨帧目标、XPath 目标仍然答不出（实测 L1+L2 覆盖 33%，加 L2b 到 73%） |
| 有 `log` 事件（315/236 条）但没有消费者 | 定位失败时没人把"它尝试匹配什么"讲给使用者 |
| 没有 approvals / proposals 概念 | AI 若直接写 `locators/2`，一条错误结论就污染资产 |

### 1.3 范围

**做**：

- 单 step 的 AI 定位分析（evidence 组装 → 调模型 → 出提案 → 人审批）。
- 页面级/整包级的批量扫描（后台 job，产出同样的 proposals）。
- provider 配置（模型、key、协议）的 DB 化与热更新。
- 前端一个"AI 提案"面板 + Inspector 一个只读预览 tab。

**不做**：见 §15。

---

## 2. 结论摘要（七问）

| # | 问题 | 定稿结论 |
|---|---|---|
| 1 | 自写 or CLI | **自写 provider**（`httpx` + 协议适配）。**不接 CLI 子进程** |
| 2 | 在哪个层级 | **主战场是单 step（`action_key`）**；整包只做导航/筛选；页面级只做批量命名；单定位只做修复 |
| 3 | 是否把采集的定位喂 AI | **要，但只喂 evidence 包，不喂 HTML**。截图是**补充证据、默认关**（§7） |
| 4 | 单元素/多元素怎么区分 | **`kind` 枚举 `single｜multi｜region｜none`**，`multi` 必须给 `members[]` + 容器 + `why`；禁止只给 `>> nth=N` |
| 5 | 如何强制固定格式 | **provider 侧显式 pydantic schema**（不复用 MCP 的 `_signature_from_schema` 反推桥）；提示词只讲 schema 讲不了的事（§6）；失败回灌一次、只一次 |
| 6 | 入口怎么设计 | **一个内核、两个入口、MCP 零改动** |
| 7 | 要不要审批 | **读不要，写要**。`proposals/1` → 人批 → merge 进 `locators/2` |

### 2.1 逐条理由

**① 自写 provider 而不是调 CLI。**
CLI（`claude` / `opencode` / `codex` …）单次调用需数十秒、输出是给人看的流
（V2 `cli_runner.py` 用 5000 行事件缓冲 + `_STRUCTURED_DROP_TYPES` 过滤协议噪音就是
在打这场仗）、且依赖用户本机登录态。而 rebuild 的立场是"单文件可信推理 + 热路径
1.6ms"——引入子进程会直接把这个前提打掉。

代价要说清：自写意味着要自己处理两家协议的差异、错误分类、usage 统计。
这部分 V2 已经趟过一遍（`ai_provider.py` 的 `_api_url` / `_supports_prompt_cache` /
`ChatUsage`），**结构照抄、实现重写**（V2 的代码带 project/plugin 语义，不能搬）。

抽象里留 `cli` 实现位（第一期不写）：用户已经有 CLI 订阅、不想另付 API 费时，
这是唯一的省钱路径，留个 `Provider` 接口的位置不花成本。

**② 主战场是单 step。**
trace 的天然单位是 action：一步 = 一次点击/输入 + 它能看到的前后两帧。
一次给 AI：`action`（方法/selector/坐标/error）+ `target`（点到了什么）+ `elements[]`
（那一刻页面有什么）+ `logs`（它尝试匹配什么）+ 指纹（这条老定位哪变了）。
这正是 `ai-locator-review.md` §5 B5 要的"一次调用拿全"。

整包级不再单独设计一套：它只是"对多个 action 循环调用同一个内核"，
由后台 job 串起来。页面级批量命名（V2 `_llm_analyze_new_locators` 那条路）
保留为降级路径，不做主路径。

**③ 喂 evidence 不喂 HTML。**
实测反证：同一份 80KB HTML 窗口里，`<svg path>` 占 48%、图标占大部分剩余，
**可读文本只占 2.2%（1,794 字符）**，且开头是 `<head>` + 内联 CSS + 图标 sprite
——真正要看的页面主体根本没进窗口（`ai-locator-review.md` §3.3）。

evidence 分三类，每类都有明确来源（见 §5.1）：

| 类 | 内容 | 来源（已存在） |
|---|---|---|
| 事实 | `target` 命中层与 reason、`sel`、指纹、几何、可见性 | `serializers.target_to_dict`、`services_fingerprint`、`view.elements` |
| 确定性结论 | 噪声标记、去重后的唯一 selector | `serializers.action_brief`、`project.uniquify` |
| **未知项** | `unknown[]` | `target_to_dict.reason` + 几何缺失判定 |

**④ `kind` 四值与"禁止只给 nth"。**
rebuild 里有两套坐标系（快照坐标系 `frame_id+seq`、页面坐标系 `page_key`），
`kind` 是它们的接缝：

| kind | 含义 | 落到哪套坐标 |
|---|---|---|
| `single` | 就一个元素 | 两套都能表达 |
| `multi` | 一组同类元素（列表行、菜单项） | 页面级 `locator` + `members[]` |
| `region` | 一块区域（容器本身） | 页面级 `regions/2` |
| `none` | 答不出来 | 如实返回，不编 |

为什么禁止只给 `>> nth=N`：`nth` 是**位置**不是**身份**。`fingerprint.py` 开头的
实测已经把这件事量化了——75 条真实标注里 33 条"按 selector 求值全部找到"，
其中 **4 条（12%）指的其实不是同一个元素**（`span.file-name` 求值到了
`div.filelist-item-inner-blocks`）。"找到"和"找对"是两个不同的问题。

**⑤ 格式强制用 provider 侧显式 schema。**
**不复用** MCP 的 `_signature_from_schema`。理由见 §11.1：那层桥是 MCP 工具面
"把 JSON Schema 反推成 Python 签名"的活，它连 `array` 都没有分支
（现网 `annotate_element.items` 因此不可用）。provider 侧本来就没有这层桥，
用 pydantic 模型显式定义一次最直接。

**⑥ 一个内核、两个入口。**
见 §4 与 §9。

**⑦ 读不要审批，写要。**
判据是"这条结论进了资产库之后，还有人能判断它对不对吗"。读是一次性的，
没人需要审；写会变成 `locators/2` 里长期存在的资产。

**补：格式强制有两半（对应第 5 问）。**
一半是 schema（§5.2 的 pydantic 模型），一半是提示词（§6）。
两者的分工是死的：**schema 说"必须是什么形状"，提示词说"什么情况下该说不知道"**。
把字段含义也写进提示词，就有两份定义；把"答不出就返回 none"只写进 schema，模型会去猜一个形状合法的答案。

**补：图片是补充证据，不是主证据（对应第 3 问）。**
实测 6 个真实样本里 3 个 screencast 帧数为 0，且像素里没有 CSS——
所以图只能用来**消歧**（确认是哪一个、看出控件类型），selector 必须来自 evidence（§7）。

---

## 3. 设计原则（D1–D5）

### D1｜"对接 AI"是两件相反的事，别混

| 方向 | 谁调谁 | 现状 | 本次动作 |
|---|---|---|---|
| 别人的 AI 来调我们 | 外部 AI → `/mcp` → 我们的数据 | 已做完（当时 12 工具，现 13 个 + OAuth 两档 + 图片桥） | **不动** |
| 我们自己调 AI | 我们的服务 → 模型 API | 空白 | 新增 `services_ai` |

把 provider 塞进 MCP 工具面会造出"AI 调 AI"的环，档位语义
（`mcp_tool_tiers` 按"解决哪类问题"分档，`tiers.py` 三条判定）立刻失效，
还会连带引出两个本不存在的问题（嵌套 schema 反推、老库补档位行）。

### D2｜审批状态属于 proposal，不属于 locator

`locators/2` 的设计是「逐条编辑、只补事实、没有整体替换端点」
（`services_locators.py` 文件头）。如果给 locator 加 `status`，同一个元素被 AI 提过、
被人改过之后就有两套状态在打架。

正确形态：

```
状态机在 proposals/1（唯一真身）
locator 上只留来源：actor="ai" / proposal_id / decided_by / decided_at
```

这与现有 `ACTORS = {human, mcp, http, migrate}`（`services_locators.py:61`）
是同一套扩展方式：**加一个枚举值**，不改语义。

### D3｜provider 配置进 DB，不进 `settings.py`

`settings.py` 现在 11 项，全部"代码里真会读、且带默认值"（文件头自述）。
而"换模型/换 key 不重启"是运营需求，塞进 `settings.py` 就变成"改环境变量 + 重启"。

现成的同构先例是 `mcp_tiers`：代码只提供 `SEED_*` 默认值、只在表为空时写入
（`store/mcp_registry.seed_defaults`，L82），之后改库即生效。
`ai_providers` 表照这个做。

env 只留**一个逃生舱**：`TRACEVIEW_AI_PROVIDER=none`（实测 10 → 11 项，见 §12.1），
用于"这台机器不该有 AI 能力"的部署。

### D4｜evidence 里必须显式写"不知道什么"

`target.resolve` 的三种失败原因（`no_selector` / `xpath_unsupported` / `not_found`）
是现有设计里最好的一条。`serializers.py` 里明确写了这层区别"直接决定 AI 该不该
换个方式问"——把"没数据"和"解析不了"混成一个 `found: false`，会让人去换一种
提问方式，永远问不到答案。

evidence 继承这一点：`unknown: ["no_geometry", "iframe_target_not_merged"]`，
而不是把这些字段留空让 AI 猜。

### D5｜一次调用只批一次、回灌只回一次

V2 的 `MAX_ITERATIONS = 20` + `MAX_TOOL_RESULT_CHARS = 8000` 是踩过坑的数字。
第一期定：

| 项 | 值 | 理由 |
|---|---|---|
| 最大轮次 | **3** | 整包 evidence 应该一轮装下；需要第三轮说明 evidence 组装有问题 |
| 单条工具结果 | **12 KB** | `_MCP_BODY_LIMIT = 8*1024` 与 `_MCP_BODY_LIMIT_MAX = 256*1024`（`routes_mcp.py:296`）是同一口径，12KB 落在两者之间 |
| schema 失败回灌 | **1 次** | 再失败直接 `invalid_output` + 原始错误 |
| 失败重试 | **不重试** | 重试会让模型"为了过校验"编造 selector |

---

## 4. 总体架构

```
┌─────────────────────────────────────────────────────────────────┐
│ 入口（薄层，只做 参数校验 → 调 service → 返回）                    │
│  POST /api/ai/analyze           单步 / 前端按钮                    │
│  POST /api/ai/analyze-batch     后台 job，整包/整页扫描            │
│  GET  /api/ai/proposals         提案列表                          │
│  POST /api/ai/proposals/{id}/approve|reject                       │
└───────────────────────────┬─────────────────────────────────────┘
                            │
┌───────────────────────────▼─────────────────────────────────────┐
│ 内核 api/services_ai.py                                          │
│   analyze_step(trace_id, action_key, *, archive_key="") → proposal│
│     1. build_evidence()   组装事实包（§5.1）                       │
│     2. provider.chat()    调模型（§8）                            │
│     3. validate()         pydantic 强校验（§5.2）                  │
│     4. verify()           match_dom_css_all 复核命中数             │
│     5. store             落 proposals/1（§10）                     │
└──────┬──────────────┬──────────────┬────────────────────────────┘
       │              │              │
┌──────▼──────┐ ┌─────▼──────┐ ┌─────▼───────────────────────────┐
│ services_ai │ │ services_  │ │ services_proposals              │
│ _provider   │ │ fingerprint│ │  读/写/状态迁移/merge            │
│ (新)        │ │ (已有)      │ │  (新)                           │
└──────┬──────┘ └────────────┘ └─────┬───────────────────────────┘
       │                             │
┌──────▼──────────┐           ┌──────▼───────────────────────────┐
│ store/ai_       │           │ store/layout.page_proposals()    │
│ registry (新)    │           │ pages/{page_key}/proposals.json  │
│ DB: ai_providers│           └──────────────────────────────────┘
└─────────────────┘
```

**分层约束不变**：`api → view → store → model`（`tests/test_layers.py` 用 AST 强制）。
新增模块全部落在 `api/` 与 `store/`，**不引入新方向**：
`api/locks.py` 是 api→api（`ALLOWED["api"]` 已含 `"api"`，L28-34，矩阵不用动），
`store/ai_registry.py` 是 store→store/model。

---

## 5. 数据契约

### 5.1 `evidence`（服务端组装，目标 ≤12KB）

```jsonc
{
  "trace_id": 3,
  "action_key": "call@21",
  "phase_hint": "after",            // 目标元素主要在 after；无 after 时取 input

  "action": {                       // ← serializers.action_brief() 原样（L114）
    "seq_no": 21, "class": "Frame", "method": "click",
    "title": null,
    "selector": "#page-left > div:nth-of-type(2) > … > span",
    "point": [412, 88],
    "noise": false,
    "error": "Timeout 5000ms exceeded."
  },

  "target": {                       // ← serializers.target_to_dict() 原样（L82）
    "found": true, "layer": "css_dom", "i": null,
    "tag": "span", "text": "快速开始",
    "sel": "#page-left span.quick-start"
  },

  "elements": [                     // ← view_to_dict(mode="lite") 的 elements[]（L169）
    {"i": 12, "tag": "li", "depth": 4,
     "sel": "li.menu-item >> nth=2", "text": "挂载管理"}
  ],
  "elements_truncated": {"total": 113, "returned": 90},

  "fingerprints": [                 // ← view.fingerprint.compare() 的 fields/why（L201）
    {"selector": "span.file-name",
     "status": "changed",           // same | changed | missing
     "fields": [{"name": "own_text", "same": false}],
     "why": "文本从 '2026-07-29 19:00' 变成空"}
  ],

  "logs": [                         // ← index_db.list_events(kind="log")，取 5 条
    "waiting for locator(\"input[id='email_input']\").first to be visible",
    "locator resolved to visible <input type=\"text\" name=\"account-input\">"
  ],

  "shot": {                          // 未附图时为 null（§7.4 的默认档 L0）
    "level": "L1",                  // L1 = 点击点裁窗 / L2 = 整屏缩放
    "width": 400, "height": 300,
    "anchor": [412, 88],           // 裁窗中心 = action.point（该快照坐标系）
    "source": "screencast",        // screencast | render
    "frame_ts": 4991.9,
    "delta_ms": 64.0              // 帧时刻与目标时刻的差（README 有同名字段口径）
  },

  "unknown": ["no_geometry", "iframe_target_not_merged"]
}
```

#### 三个刻意的选择

**（a）不给「候选列表」。**
`elements[]`（lite）本身**就是**候选全集。另给一份"候选"只是同一批事实的第二个来源，
而两个来源迟早不一致。

前端的 `locatorCandidates()`（`frontend/src/lib/locator.ts:222`）不参与：
它是**采集那一刻活 DOM** 的产物，`mcp-pages.md` §6.5 已实测它和冻结视图的 selector
是**两套写法、命中 0 条**（75 条标注在 199 个视图元素里 0 命中）。混进来等于混坐标系，
且让前端替 AI 断言——AI 的输入必须是服务端能独立验证的事实。

**（b）`unknown[]` 是契约不是备注。**
取值来源（全部已存在）：

| 值 | 何时出现 | 来源 |
|---|---|---|
| `no_selector` | action 本身没有 selector（`goto`/`waitForTimeout`） | `target_to_dict.reason` |
| `xpath_unsupported` | selector 是 XPath，服务端不求值 | 同上 |
| `not_found` | selector 可求值但一个都没命中 | 同上 |
| `no_geometry` | 该元素在冻结视图里没有 rect | `Element` 无 rect 字段（`model.py:89`） |
| `iframe_target_not_merged` | 目标在子帧，但本帧未合并 | `services.build_view` 的 `selected_by="skipped"`（L99） |
| `no_fingerprint` | 该 selector 没有存量指纹可比 | `services_fingerprint.build` 返回 `None` |
| `no_screenshot` | 该 trace 没有 screencast 帧（未开 screenshots） | 实测 6 样本中 3 个为 0 帧；§7.4 |
| `vision_disabled` | 按策略未附图（L0 档 / 预算耗尽 / 模型不吃图） | §7.4 与 §7.7 |

**（c）`logs` 只取 5 条。**
`log` 是 Playwright 的定位过程记录，整份 315/236 条（实测）。全给等于把 evidence 挤爆，
而真正有解释力的只有两类："它尝试匹配什么"和"它匹配到了什么"。

#### 超预算时的截断顺序

| 顺序 | 策略 | 依据 |
|---|---|---|
| 1 | `elements[]` 按**可定位性**保留（有文本 / 有 id/name/aria/placeholder 优先） | 272 元素里只有 47% 可定位（`ai-locator-review.md` §3.4），先丢不可定位的 |
| 2 | `logs` 从尾部砍（保留最早的"尝试匹配"，丢重复的"重试"） | 定位失败的解释力在第一次尝试 |
| 3 | `fingerprints` 只留 `status != "same"` 的 | 没变的指纹没有信息量 |

`elements_truncated` 必须如实报 `total`/`returned`：**不能让人以为这就是全部**。

### 5.2 `proposal`（AI 输出，强校验）

```jsonc
{
  "kind": "single",                 // single | multi | region | none
  "selector": "#page-left span.quick-start",
  "members": [],                    // kind=multi 时必填且非空；其余必须为空
  "container": null,                // kind∈{multi,region} 时必填
  "confidence": 0.82,               // 0..1，仅供人排序；不进任何自动决策
  "why": "after 帧里 span 唯一命中，文本与 target.text 一致",
  "unknown": ["no_geometry"]
}
```

#### pydantic 模型（`api/services_ai.py` 内定义，不复用 MCP 那层桥）

> **实现期修订（2026-11-13，用户裁决）**：原稿写 `max_length=1000` 且
> `members` 无上限，但 `services_locators._clean_item` 把 selector 限到 **500**、
> `MAX_PER_COLLECT=128`。两者不一致会造出「schema 合法、merge 必失败」的提案
> （实测 601 字符 selector / 130 条 members 都在 approve 时被拒）。
> **按落盘口径对齐**：selector / container ≤ 500、members ≤ 128，
> 在 schema 阶段就挡住，而不是让审批人撞上一个看不懂的失败。
> `tests/test_services_ai.py::test_selector_limit_aligned_with_clean_item`
> 用真实的 `_clean_item` 双向锁住这个边界。

```python
from typing import Literal

from pydantic import BaseModel, Field, model_validator

MAX_SELECTOR = 500      # 与 services_locators._clean_item 一致
MAX_MEMBERS = 128       # 与 services_locators.MAX_PER_COLLECT 一致

class Member(BaseModel):
    selector: str = Field(min_length=1, max_length=MAX_SELECTOR)
    text: str = Field(default="", max_length=200)

class Proposal(BaseModel):
    kind: Literal["single", "multi", "region", "none"]
    selector: str = Field(default="", max_length=MAX_SELECTOR)
    members: list[Member] = Field(default_factory=list, max_length=MAX_MEMBERS)
    container: str = Field(default="", max_length=MAX_SELECTOR)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    why: str = Field(min_length=1, max_length=400)
    unknown: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherent(self):
        """kind 与其他字段的组合约束。这是"单/多元素区分"的强制点。"""
        if self.kind in ("single", "none"):
            if self.members:
                raise ValueError("kind=single/none 时 members 必须为空")
        if self.kind != "none" and not self.selector:
            raise ValueError(f"kind={self.kind} 必须给 selector")
        if self.kind == "multi":
            if not self.members:
                raise ValueError("kind=multi 必须给非空 members")
            if not self.container:
                raise ValueError("kind=multi 必须给 container（共同父容器）")
        if self.kind == "region" and not self.container:
            raise ValueError("kind=region 必须给 container")
        return self
```

#### 两层校验，都在服务端

| 层 | 检查 | 失败后果 |
|---|---|---|
| **schema** | 字段/枚举/必填/`kind` 组合约束（上面那个 `model_validator`） | 回灌一次（D5）；再失败 → `invalid_output`，**不落盘** |
| **确定性** | `selector` 在归档 DOM 上求值；`kind=single` 要求命中数 == 1；`kind=multi` 要求每个 member 可求值且容器包含它们 | 打 `verification` 标记，**不阻断**，如实进 proposal 给人看 |

第二层用 `dom_match.match_dom_css_all`（`view/dom_match.py:305`）而不是
`match_dom_css`（L359，只给首个）——因为这里要的正是**命中数**。
更省的做法是直接用 `services_fingerprint.TreeCache.resolve()`（同文件 L126），
它已经把结果归成 `hit` / `multi` / `miss` / `unsupported` 四态，
其中 `unsupported` 与 `miss` 刻意分开（"我们没能判断"不能被读成"元素消失了"）。

> **为什么"不唯一"不阻断**：机器不能替人决定"这条提案该不该看一眼"。
> `verification.hits = 3` 本身就是给审批人的关键信息——他要看的正是"AI 以为唯一、
> 实际有 3 个"这种分歧。

### 5.3 `proposals/1`（落盘）

路径：`{TRACE_DATA_ROOT}/pages/{page_key}/proposals.json`（新增
`store/layout.page_proposals(page_key)`，与 `page_meta`/`page_regions`/`page_locators`
并列，L149–162）。

```jsonc
{
  "page_key": "p56cbaf7efe9fccd",
  "proposals_version": "proposals/1",
  "revision": 3,
  "saved_at": "2026-11-12T14:20:31Z",
  "items": [
    {
      "id": "a-3f9c21",
      "status": "proposed",
      "created_at": "2026-11-12T14:20:31Z",
      "created_by": "ai",
      "model": "claude-sonnet-4-20250514",
      "trace_id": 3,
      "action_key": "call@21",
      "archive_key": "4c9bc87e153fee76",
      "proposal": { "...§5.2..." },
      "verification": {
        "evaluated": true,
        "status": "hit",            // hit | multi | miss | unsupported
        "hits": 1,
        "members_checked": 0
      },
      "decided_by": null,
      "decided_at": null,
      "applied_locator_id": null,
      "failure_reason": null
    }
  ]
}
```

约束：

- **`id` 前缀 `a-`**：与 region `r-` / locator `l-` 区分，一眼看出这是提案。
- **不建表**。与 `regions/2` / `locators/2` 同构：文件 + `layout` 路径 + `os.replace`
  原子写，跟现有的"不建表"决定保持一致（`README.md` 的归档章节已论证过）。
- **`revision` 递增**：并发检测用（见 §11.2 的锁）。

---

## 6. 提示词设计

### 6.1 三条原则

| # | 原则 | 为什么 |
|---|---|---|
| 1 | **契约在 schema 里，不在提示词里** | 提示词讲字段含义会让定义出现两份，而两份迟早不一致。pydantic 模型（§5.2）才是唯一契约 |
| 2 | **只说机器判断不了的事** | 命中数、唯一性、容器包含——都能确定性算（§5.2 第二层校验）。写进提示词让模型自检，只会换来"我检查过了，是唯一的"这种不可信断言 |
| 3 | **每条禁令都写"为什么"** | 模型对"为什么"的服从度显著高于裸禁令。而且理由本身是给人看的：改提示词的人要知道自己在动什么 |

### 6.2 system prompt（完整文本，可直接用）

```text
你是 Web 元素定位分析器。你的唯一产出是一次「定位提案」，不是解释、不是操作建议、
不是修复方案。

## 你会收到
一份 evidence JSON，包含：
- action：这一步的动作（method / selector / 点击坐标 / error）
- target：确定性规则算出的目标元素，含命中层（L1/L2/L2b）与失败原因
- elements：那一刻页面上的元素清单，每个带唯一 sel
- fingerprints：这条老定位相对上一屏发生了什么变化
- logs：Playwright 定位过程的日志
- unknown：**显式声明"我们不知道什么"** 的列表

## 你要做的
在 elements 里找出"这一步真正操作的那个元素"，给它一条能在浏览器直接求值的 CSS selector。

## 硬性规则

1. selector 必须**逐字来自** evidence。elements[].sel 与 target.sel 可以直接抄。
   不要自己拼接、不要改写、不要"优化得更短"。
   理由：服务端会用这条 selector 在归档 DOM 上求值并核对命中数。你改写过但语义
   等价的 selector 大概率还有效；一旦不等价，复核会把它标成 multi/miss，审批人
   就得多花一次时间判断——而你本来可以直接抄一条已经验证过的。

2. 如果 evidence 里确实没有能用的 selector（unknown 含 no_selector / not_found /
   xpath_unsupported），返回 kind="none"，在 why 里写清缺什么。
   **不要编一条看起来合理的 selector。** 答不出是可接受的结果；编一个会让审批人
   以为你找到了。

3. kind 的语义：
   - single：就一个元素
   - multi：一组同类元素（列表行、菜单项、表格列）。必须给非空 members[] 和非空 container
   - region：一整块区域（导航栏、侧边栏、弹层）。container 必填
   - none：答不出来

4. **禁止用纯位置定位**。`:nth-child(N)` / `>> nth=N` 只能表达"第几个"，
   不能表达"是哪个"。如果唯一能给出的 selector 只有位置，请在 why 里明说
   "这条只能靠位置，页面顺序一变就失效"，并把 confidence 压到 0.3 以下。
   理由：实测 75 条真实标注里有 4 条（12%）"求值成功但指错了元素"，全部是位置型。

5. confidence 只用于给人排序，不参与任何自动决策。不要为了显得有用而抬高它；
   拿不准就给低值——这不会让提案被丢掉。

6. 如果这次附了一张截图：它只能用来**消歧**（确认是哪一个、看出这是哪种控件），
   不能用来**产出** selector。像素里没有 CSS。若图上能看出位置但 evidence 里没有
   对应元素，仍然返回 kind="none"，并在 why 里写"图上看得到，但 evidence 里没有
   对应元素"。

7. why 一句话，说清"你凭什么认为是这个元素"。必须引用 evidence 里的具体事实
   （文本、属性、坐标、指纹、日志）。不要写"根据页面结构分析"这种没有信息量的话。

## 输出
调用 propose_locator 工具提交。不要输出任何工具调用之外的文字。
```

### 6.3 user prompt（模板）

```text
任务：为 trace={trace_id} 的 action={action_key} 找定位。

<evidence>
{evidence_json}
</evidence>

注意：evidence.elements 已按「可定位性」排序并可能被截断（见 elements_truncated）。
如果你要找的元素不在其中，返回 kind="none" 并说明。
```

**evidence 用 JSON 原文嵌入，不转成自然语言描述。** 理由：转述会引入失真
（"页面上有 113 个元素"这种概括会丢 `sel`），而模型读 JSON 的能力足够。

### 6.4 回灌（唯一一次，D5）

```text
你上一次的输出没通过校验：

<error>
{pydantic_error}
</error>

<your_output>
{raw}
</your_output>

请只修正上述问题，重新调用 propose_locator。注意：
- 如果你给了一个 evidence 里不存在的 selector，请改回逐字引用；
- 如果你答不出来却编了 selector，请改成 kind="none"。
不要为了通过校验而换一个看起来更像的答案。
```

最后那句是这条 prompt 的全部价值所在。没有它，模型会做"最小改动以通过校验"，
而那正是编造 selector 的最短路径。**这也是"回灌只做一次"的原因**：
第二次回灌时模型已经学会了"校验器要什么"，而不是"页面是什么"。

### 6.5 刻意**不做**的四件事

| 不做 | 理由 |
|---|---|
| **few-shot 示例** | ① 成本：一条示例 200–400 token，3 条就吃掉 1KB，而 evidence 预算才 12KB；② 锚定：页面形态差异极大（表格/树/表单/富文本/弹层），任何 3 条示例都会让模型往那个形态上靠。替代方案是把示例里的教训写成规则——§6.2 规则 4 就是从 70 条真实被驳回样本里提炼的 |
| **Chain-of-Thought / "先想再答"** | 证据是结构化 JSON，推理路径本来就短；显式 CoT 会占 token，且思考段里编造的 selector 更容易被带进最终输出 |
| **角色扮演 / 情绪激励**（"你是资深测试专家，这很重要"） | 没有可复现的证据支持有效，却会让输出风格漂移；而风格漂移在结构化输出上只会制造噪声 |
| **让模型自检命中数** | 机器能做且做得准（`TreeCache.resolve`）。模型自检产出的是不可验证的断言，与"确定性复核"这条设计直接冲突 |

---

## 7. 视觉输入

### 7.1 结论

**给，但默认关、按需开，而且只当补充证据，不当主证据。**

三条理由，都有实测支撑：

1. **覆盖不可靠**。实测 6 个真实样本里 **3 个 screencast 帧数为 0**
   （`ab005b51` / `32e052e5` / `b4a30bc5`），1 个只有 2 帧（`7d055c01`）。
   把它做成默认路径，等于一半的 trace 直接降级。
2. **图片产不出 selector**。像素里没有 CSS。图能做的是"确认是哪一个"和
   "看出这是哪种控件"，selector 必须来自 evidence（§6.2 规则 6）。
3. **成本不是零**。1920×960 一帧 ≈ **2457** 视觉 token（Claude 口径），
   是 12KB evidence 的一半。

所以定位是：**evidence 是主证据，图片是消歧证据**。

### 7.2 有什么可给（逐项实测）

| 来源 | 能不给 | 实测 / 依据 |
|---|---|---|
| screencast 真实帧 | **能**，零渲染成本 | `53bb7b12` 252 帧 / `5a02c4ee` 286 帧 / `7d055c01` 2 帧；其余 3 个为 0。1920×960 JPEG 24–36KB |
| 服务端渲染归档再裁 | 能，需 Chromium | `services_shot.render()`：launch 151ms + goto 246ms + networkidle 517ms + 单块裁剪 41ms |
| 区域级裁剪 | 能 | 区域有 `boxes[archive_key]`（含 `viewport` + `scroll`），`services_shot._shoot` 已有 `sx/sy` 参数 |
| **点击点附近裁剪** | **能** | `actions.point_x` / `point_y` 有值（点击坐标） |
| **元素级裁剪** | **不能** | 冻结视图的元素键只有 `attrs/depth/frame/i/nth/parent_i/path/sel/tag/text` —— **没有 rect**，拿不到元素 bbox |

★ 「元素级裁剪做不到」不是没时间，是数据里没有几何。要做得先存一份"元素几何冻结"
（采集时量好写进归档），那是另一个量级的改动——`mcp-pages.md` §6.5 讨论元素级 diff 时
已经论证过同一件事。

### 7.3 四个层级（按 token 从小到大）

| 档 | 内容 | 尺寸 | ≈token | 何时用 |
|---|---|---|---:|---|
| **L0** | 不给图 | — | 0 | **默认** |
| **L1** | 以 `point_x/point_y` 为中心裁 400×300 | 400×300 | **≈160** | 目标不确定、需要确认"点的是哪个" |
| **L2** | 整屏缩放（长边 1024） | 1024×512 | ≈699 | 需要看上下文 / 布局关系 |
| **L3** | 整屏原尺寸 | 1920×960 | ≈2457 | L2 看不出时（几乎不需要） |

token 按 `W×H/750` 估（Claude 视觉口径）。OpenAI 高细节档按 512×512 tile 计，
量级相近（1920×960 ≈ 1445，1024×512 ≈ 425）——**两家都指向同一个结论：裁窗比整屏省一个数量级**。

### 7.4 什么时候开图（触发条件写死，不让人猜）

| 条件 | 为什么需要图 |
|---|---|
| `target.found == false` 且 `reason ∈ {xpath_unsupported, not_found}` | 文本证据不足，需要眼看 |
| `verification.status == "multi"` | 图能看出"是哪一行" |
| `kind == "region"` | 区域边界靠坐标判断，文本给不出 |
| `elements_truncated` 且 `returned/total < 0.5` | 目标可能被截断掉了，图上还在 |
| 前端显式点"看图" | 人要看 |

**反面清单（明确不开）**：

| 条件 | 理由 |
|---|---|
| `target.found == true` 且 `verification.status == "hit"` | 证据已闭环，加图只是花钱再确认一遍 |
| 该 trace 帧数为 0 | 记 `unknown=["no_screenshot"]`，**不重试**（重试是和一个不存在的资源较劲） |
| provider 配置 `vision=false` | 模型不吃图 |
| 本次 job 已超 token/张数预算 | §7.7 |

> **实现期边界（2026-11-13）**：上表里依赖**模型输出**的两条
> （`verification.status == "multi"` / `kind == "region"`）在一期**不触发**。
> 它们需要"出结果后再带图问一次"，会突破 §7.7 的「单次 analyze 最多 1 张图」。
> 所以 `services_ai_vision.decide()` 的档位决策只看 evidence 侧四个条件
> （target 失败 / 元素被截断 / 前端显式请求 / 证据闭环）+ vision 开关 + 预算，
> 在 **chat 之前**一次性决定。这符合 §7.1「图片是补充证据、默认关」的定位。
> `kind=region` 的落点取舍另见 §10.2 的实现期修订。

### 7.5 坐标与坐标系（三个坑，最容易错）

1. **screencast 帧的像素尺寸 ≠ 归档 viewport**。
   同一份 trace 里 screencast 是 1920×960，而归档 manifest 记的是 2048×1031
   （devicePixelRatio / 窗口尺寸变化）。裁剪前必须用**帧自己的 `width/height`**，
   不能用 `manifest.viewport_w/h`。
2. **`point_x/point_y` 是 CSS 像素，不是设备像素**。它是
   `getBoundingClientRect` 坐标系；要在帧上裁窗，缩放比 =
   `frame.width / 该快照的 viewport.w`（**不是**归档 manifest 的 viewport）。
   两者拿不准时**宁可退回整屏，也不要裁偏**——裁偏比不给图更糟：它会让模型
   看着正确的位置得出错误的结论。
3. **滚动位置**。`point` 是视口坐标，已含滚动；screencast 帧也是当时那一屏，
   两者可直接对。但**区域裁剪**要另算：`boxes` 带 `scroll` 字段，渲染时要按记录的
   scroll 渲染（`services_shot._shoot(..., sx, sy)` 已支持）。

一句话：**裁窗只用帧尺寸 + 该快照 viewport；任何拿不准的换算都退回整屏。**

> **实现期修订（2026-11-13）**：这里需要的「该快照 viewport.w」在 §5.1 的
> evidence 契约里没有字段。为让 vision 层不必反向去查归档 manifest（那正是
> 坑 1 警告的**另一个**尺寸），`build_evidence()` 把 lite 视图现成的
> `view_to_dict().viewport` 原样放进 evidence，作为 §5.1 的**增补字段之一**。
> 它是服务端能独立验证的事实，且不影响模型读 JSON。
> `tests/test_ai_vision.py::test_l1_crop_centers_on_the_click_point`
> 锁住「帧尺寸 1920×960 × viewport 1000 → scale 1.92」这条换算
> （断言裁窗**中心像素**就是点击点的标记色，而不只是"输出是 400×300"），
> `tests/test_ai_vision.py::test_l1_without_viewport_falls_back_to_fullscreen`
> 断言 viewport 缺失 / 缩放比离谱时**退回整屏而不是裁偏**。
>
> **另一处增补（审计发现，2026-11-13 补记）**：`evidence.shot` 除本节列出的
> `level/width/height/anchor/source/frame_ts/delta_ms` 外，实际还多
> `frame_width` / `frame_height`（帧自身像素尺寸）。加它们是为了让复核时
> 能直接看出"这张图是从多大的帧上裁的"，不必回头再查照。原稿称 viewport
> 是「唯一增补字段」的说法不准确，此处更正。

### 7.6 注入方式（两级协议不同）

MCP 侧（别人的 AI 调我们）**已有**图片桥：结果带 `{"image":{"data":<b64>,"mime":…}}` 时，
`mcp/server.py::_unwrap_image` 拆成 `TextContent`（去掉 data 的 JSON）+ 真正的
`ImageContent`。理由是 MCP 的图片是独立 content block，把 base64 塞进 JSON 让模型读，
等于让它读几万个小写字母。

provider 侧（我们调模型）对等实现：

| 协议 | 结构 |
|---|---|
| `claude` | `content: [{"type":"text","text":…}, {"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":…}}]` |
| `chatgpt` | `messages[].content: [{"type":"text","text":…}, {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,…"}}]` |

**两侧都"文字在前、图在后"**——顺序是刻意的：`_unwrap_image` 的 docstring 已经解释过，
反过来模型先看图、再看解释，容易把"图是破的"归因成截图失败。

### 7.7 成本、降级与记账

| 项 | 规则 |
|---|---|
| 单次 `analyze` 最多 | **1 张图** |
| 视觉 token | 计入 `usage`（provider 返回 usage 时原样落库），能按模型算钱 |
| 缩放/裁剪依赖 | **PIL**。缺失时降级为「不给图」+ `warnings`，**不让整个分析失败**（rebuild 没有锁文件、依赖由环境提供，这是既有约束，不是新增） |
| Chromium | 只有"区域裁剪 / 渲染"这条路需要；走 screencast 那条**完全不需要** |

### 7.8 与 evidence 的关系（一条硬规则）

图片**不能成为唯一证据**。proposal 必须有 selector，而 selector 只能来自 evidence。

若模型"从图上看到是第三个按钮"但没有对应 `sel`，正确输出是
`kind="none"` + `why="图上看得到，但 evidence 里没有对应元素"`。
这条已写进 §6.2 规则 6。

### 7.9 刻意**不做**的三件事

| 不做 | 理由 |
|---|---|
| **在图上画标记/红框** | ① 会诱导同意——模型看见标记就倾向"就是它"；② 标记是**同一事实的第二份表达**（`point` 已在 evidence JSON 里），两份一旦因为裁偏而不一致，模型会信图不信数。L1 裁窗已经把点放在正中，足够 |
| **before/after 拼一张对比图** | screencast 的两帧可能差几百毫秒到十几秒（README 记过 `dblclick` 的 before 帧差 −14.9s）。拼在一起会让人以为是同一刻。要看前后差异用 `get_step_context` 的结构化 diff（精确、可复核） |
| **GIF / 视频** | 模型不吃；体积指数增长 |


## 8. Provider 契约

### 8.1 接口

```python
# api/services_ai_provider.py

@dataclass
class ChatUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""

@dataclass
class ChatResult:
    content: dict | None        # 解析后的 JSON（schema 校验前）
    raw: str                    # 原始文本（落库/诊断用，脱敏）
    usage: ChatUsage
    error: str | None = None    # 人可读的错误；None = 成功
    error_kind: str | None = None  # auth | rate | upstream | schema | network

class Provider(Protocol):
    def chat(self, *, system: str, user: str,
             schema: dict, timeout: float) -> ChatResult: ...
```

**只暴露 `chat()` 一个方法**，不暴露"工具循环"。理由：D5 定死"一次调用、一次回灌"，
留循环接口会让人忍不住把迭代数加上去。多轮由 `analyze_step` 自己控制（最多 3 轮）。

### 8.2 两种协议

| 协议 | 端点 | 强制 JSON 的手段 |
|---|---|---|
| `chatgpt`（OpenAI 兼容） | `{base}/v1/chat/completions` | `response_format: {"type": "json_schema", "json_schema": {...}}` |
| `claude` | `{base}/v1/messages` | `tools: [propose_locator]` + `tool_choice: {"type": "tool", "name": "propose_locator"}` |

两家都必须能表达"给定 schema"，只是机制不同——所以 `Provider` 内部各自组装，
对外只交 `ChatResult.content`。

`_api_url(base, default, resource)` 的处理照 V2 `ai_provider.py`：
base 以 `/v1` 结尾时不重复拼（`https://api.deepseek.com/v1` + `chat/completions`）。

### 8.3 错误分类

照 V2 `cli_runner.classify_cli_failure` 的三档（它是踩过坑的分类），但不复用它的
文本正则——这里的错误来自 HTTP 响应，直接看状态码更硬：

| `error_kind` | 触发 | 给用户的话 |
|---|---|---|
| `auth` | 401 / 403 | 检查 API key 是否有效、是否过期 |
| `rate` | 429 / quota 关键字 | 稍后重试或检查账户额度 |
| `upstream` | 5xx / `overloaded` | 上游不可用，稍后重试 |
| `schema` | 两次都不合 schema | 模型没按格式返回；已附原始错误 |
| `network` | `httpx` 超时 / 连接失败 | 检查 base_url 与网络 |

**错误必须脱敏**：V2 有 `ai_config_service.redact_ai_error` 的先例
（`ai_agent_service` 里每次 `except` 都先过一遍它再进 `on_progress`）。
key 永远不进日志、不进 proposal、不进 error message。

### 8.4 配置表（DB）

```sql
CREATE TABLE IF NOT EXISTS ai_providers (
    id          TEXT PRIMARY KEY,          -- "default"
    protocol    TEXT NOT NULL CHECK(protocol IN ('chatgpt','claude')),
    base_url    TEXT NOT NULL DEFAULT '',  -- 空 = 用协议默认
    model       TEXT NOT NULL,
    api_key     TEXT NOT NULL DEFAULT '',  -- ★ 明文，见下
    max_tokens  INTEGER NOT NULL DEFAULT 4096,
    temperature REAL NOT NULL DEFAULT 0.2,
    timeout_s   INTEGER NOT NULL DEFAULT 120,
    enabled     INTEGER NOT NULL DEFAULT 1,
    vision      INTEGER NOT NULL DEFAULT 1,   -- 0 = 该模型不吃图，走 L0
    updated_at  TEXT NOT NULL
);
```

`SEED_*` 只需要一行（`protocol='claude'`, `model='claude-sonnet-4-20250514'`,
`enabled=0`），照 `mcp_registry.seed_defaults` 的"只在表空时写"手法。

**`api_key` 明文存**——这不是疏忽：`mcp_default_token` 也是明文，README 里给了
同样的理由（"它的用途就是显示给人复制"）；而 OAuth token 一律只存 `sha256`。
两者的差别是**用途**（一个要显示、一个只用来比对），不是安全等级上的退让。
但要有边界：`GET /api/ai/config` 返回时 key 只给 `sk-…c9f2`（首 3 + 尾 4）。

---

## 9. HTTP API 契约

全部挂在新 `api/routes_ai.py`，`APIRouter(prefix="/api/ai", tags=["ai"])`，
在 `app.py` 的 `include_router` 段落里加一行（**必须在末尾的
`app.mount("/", mcp_app.starlette)` 之前**——Mount 会吞掉所有未匹配路径，
`app.py:172-175` 已有这条注释）。

### 9.1 `POST /api/ai/analyze`

**请求**

```jsonc
{
  "trace_id": 3,
  "action_key": "call@21",
  "archive_key": "",        // 可选；空 = 用该 action 最新归档
  "model": ""               // 可选；空 = 用 DB 里的默认
}
```

**响应 200**

```jsonc
{
  "proposal": { "...§5.3 的 item..." },
  "warnings": ["evidence 截断：elements 113 → 90"]
}
```

**错误**

| 码 | `error` | 何时 |
|---|---|---|
| 404 | `not_found` | trace / action_key 不存在（复用 `NotFound`） |
| 409 | `no_archive` | 该 action 还没有任何归档 → 提示先归档一屏 |
| 422 | `invalid_output` | 两次都不合 schema；`detail` 带原始错误与 `raw` 摘要 |
| 503 | `ai_disabled` | `TRACEVIEW_AI_PROVIDER=none` 或 DB 无可用配置 |
| 502 | `upstream_error` | `error_kind ∈ {auth, rate, upstream, network}` |

### 9.2 `POST /api/ai/analyze-batch`

**请求**

```jsonc
{
  "trace_id": 3,
  "scope": "page",          // page | trace
  "page_key": "p56cbaf7efe9fccd",   // scope=page 时必填
  "action_keys": [],        // 空 = 按 scope 自动挑选
  "limit": 20               // 一次最多分析几步（保护成本）
}
```

**响应 202**

```jsonc
{"job_id": "j-c41a07", "total": 12}
```

后台实现照 `store/call_stats.py` 的形态（`threading.Thread(target=..., daemon=True)`，
L84/L201）——**不用 `asyncio.create_task`**：`services_ai` 是同步的、跑在
`anyio.to_thread` 里，没有事件循环可用（这正是 `call_stats.py` 文件头解释过的坑）。

`GET /api/ai/jobs/{job_id}` 返回进度：

```jsonc
{"job_id": "j-c41a07", "status": "running",  // running | done | failed
 "total": 12, "done": 5, "failed": 0,
 "proposals": ["a-3f9c21", "a-7b1d92"]}
```

### 9.3 `GET /api/ai/proposals`

```
?page_key=p…&status=proposed&limit=50
```

**响应 200**

```jsonc
{"page_key": "p…", "total": 3, "returned": 3,
 "items": ["...§5.3 的 items，但 proposal 字段按需裁剪为 brief..."],
 "limits": ["同一 page_key 的提案共一份；跨页请分别查"]}
```

> **实现期扩展（2026-11-13，P3-3）**：`GET /api/ai/proposals` 另接受可选的
> `trace_id` + `action_key`，不给 `page_key` 时按 trace 跨页聚合（只读）。
> 原因是 §12 P3-3 要求「Inspector 抽屉加只读 tab『AI 建议』」，而 Inspector
> 只有 `trace_id` + `action_key`、没有 `pageKey`（前端没有后端的
> `page_key_for` 哈希实现）。扫 `pages/` 下所有 `proposals.json` 即可，
> 目录很小，不建第二份索引。原 `?page_key=` 契约一行未动，
> 两者都不给则 422。

### 9.4 `POST /api/ai/proposals/{id}/approve` · `.../reject`

**请求**：`{"decided_by": "human"}`（目前无登录体系，`decided_by` 只有 `"human"`
一个合法值；将来接身份时这是唯一要改的地方）

**响应 200**

```jsonc
{"item": {"...§5.3...", "status": "applied", "applied_locator_id": "l7-8f3c2a"},
 "locator": {"...locators/2 的那一条..."}}
```

失败时 `status = "apply_failed"` + `failure_reason`（见 §10.3），**HTTP 仍是 200**：
这是业务结果不是传输故障，返回 500 会让前端当成网络错误去重试。

---

## 10. 审批与状态机

### 10.1 状态图

```
                    ┌──────────────────────────────────────┐
                    │                                      │
  create ──> proposed ──approve──> approved ──merge──> applied
                 │                   │
                 │                   └──merge 失败──> apply_failed
                 │
                 ├──reject──> rejected
                 └──源快照被删 / 超期──> expired
```

| 状态 | 含义 | 可转到 |
|---|---|---|
| `proposed` | AI 已出结论，等人看 | `approved` / `rejected` / `expired` |
| `approved` | 人点了同意，merge 进行中（事务很短） | `applied` / `apply_failed` |
| `applied` | 已写进 `locators/2` | 终态 |
| `rejected` | 人拒绝 | 终态 |
| `expired` | 源归档被删 / 超过保留期 | 终态 |
| `apply_failed` | merge 时出错 | 可人工重试 → `approved` |

**`approved` 是中间态还是终态？** 它是过渡态，但**必须落盘**：如果合并进来，两个状态
一次写，那"merge 到一半崩了"就变成"提案消失了"，正好丢掉最该排查的那一刻。
先写 `approved`，再 merge，再写 `applied`——多一次写，换来可诊断。

### 10.2 merge 语义

merge（`single` / `multi` / `none`）= 调
`services_locators.collect(page_key, region_id, items, actor="ai")`
（L214）。**不新写一条写入路径**——`README.md` 的 `ingest_stream` 章节已经论证过
"唯一落盘路径"的价值，这里同理。`kind=region` 是例外，走 `regions/2`，
见下方实现期修订（b）。

三条既有规则自动继承：

1. 按 `selector` 去重；
2. **只补事实，不覆盖人填的 name/desc/note**；
3. 同一 selector 已属于别的块 → 更新它的 `region_id`。

新增的只有来源字段（`proposal_id` / `decided_by` / `decided_at`），
都是**缺省不写**（老数据不变）。

`region_id` 从哪来：proposal 里不存 `region_id`（AI 不该猜块归属），
由 merge 时按"目标元素落在哪个块"确定；落不进任何块时归到
`services_regions` 里 `kind="block"` 的兜底块，并把 `region_assigned="fallback"`
写进 locator 的 note。

> **实现期修订（2026-11-13，用户裁决，按文档维护约定记录偏离）**
>
> **（a）一期一律走兜底块，不做"落在哪个块"的计算。** 原稿说要按元素
> 几何判断归属，但 §7.2 / 附录 A 已实测：**冻结视图的元素键里没有
> rect / bbox**（只有 10 个结构字段），服务端拿不到元素几何，这个判断
> 在一期无法计算。所以 `services_proposals._fallback_region()` 直接取
> 第一个 `kind="block"` 的块，没有就 `apply_failed(region_missing)`。
> 兜底标记 `region_assigned=fallback` 写进 note（只补空 note，不覆盖人填的）。
>
> **（b）`kind=region` 写 `regions/2`，不走 `collect`（2026-11-13 二次修正）。**
> §2 的表格说 region → 页面级 `regions/2`，而本节原文说 merge 一律调
> `collect`（→ `locators/2`）—— 这是**方案自身的张力**。
>
> 第一版裁决曾选"一期统一当 locator"，理由担心 `regions/2` 的"整体替换
> 块集合"语义会造出一个没有框的块。复核后确认**那个担心不成立**：
> `services_regions._clean_region` 在 `box_raw is None` 时根本不为本归档
> 写框，只保留该块其它归档已有的框 —— 这正是 regions/2 里「这一屏没标
> 过框」的**合法状态**（前端 `RegionListPanel` 也显式处理 `box === null`）。
> 于是按 §2 的正确落点实现：
>
> - `_merge_approved` 按 kind 分流：`region` → `_merge_region` →
>   `services_regions.save_regions`；`single`/`multi`/`none` → `collect`。
> - `sel = proposal.container`（区域容器本身），`kind="block"`，**不带 box**。
> - **安全追加**：`save_regions` 是整体替换，所以先把现有块全部读出、
>   连同新块一起传回去，`removed` 恒为空，不会误把人标好的块标成 orphan。
> - 块 id 由 `proposal_id` 派生（`r-ai-…`），恢复重放时幂等，不重复添加。
> - 响应里 `locator` 为 null、`applied_locator_id` 保持 null，
>   item 上另记 `applied_region_id`，并带 `region` 载荷（§9.4 形状兼容）。
>
> 行为锁：`tests/test_proposals.py::test_kind_region_writes_regions_not_locators`
> 及同组三条（不误删旧块 / 幂等 / 缺 container 时 apply_failed）。

### 10.3 `apply_failed` 必须可见

merge 失败（目标 locator 已被并发删、块被删、页面文件损坏）不能静默。

`failure_reason` 里必须带：

- 失败类型（`region_missing` / `locator_gone` / `write_conflict`）；
- 当时的 `archive_key`（让人知道该回哪一屏重提）；
- **不写堆栈**（给人看的话，不是给日志的）。

---

## 11. 三处必须照做的收敛

### 11.1 `_annotation` 加 array/object 分支 —— 修既存 bug

#### 现状（实测，非推测）

```
HTTP /mcp/ai  items schema : {"type":"array","items":{"type":"object"}}     ← 声明正确
bridge annotation          : typing.Annotated[str, FieldInfo(...)]          ← 退化成 str
MCP /mcp      items schema : {"type":"string"}                              ← 对外广告错
  call with list     -> ToolError: Input should be a valid string
  call with jsonstr  -> 通过 SDK 校验，但业务层 _annotate_element 抛 422 expect=array
```

**结论**：`annotate_element` 的批量 `items` 形态在 `/mcp` 上**两条路都死**。
传数组被 SDK 拒、传 JSON 字符串被业务层拒。

#### 根因

`api/mcp/server.py`：

- `_TYPES`（L37）只有 `integer / number / boolean / string` 四种；
- `_annotation`（L45）对 `enum` 走 `Literal`，其余一律 `_TYPES.get(t, str)` —— **默认就是 str**；
- `_signature_from_schema`（L55）把注解直接塞进 `inspect.Parameter`，
  MCP SDK 再用它生成 pydantic 模型并**真的按它校验**。

所以 `{"type":"array"}` 会拿到 `str` 注解，SDK 于是要求入参是字符串。

#### 修法（已实测通过）

```python
def _annotation(prop: dict) -> Any:
    t = prop.get("type")
    if "enum" in prop:
        base: Any = Literal[tuple(prop["enum"])]
    elif t == "array":
        item_type = (prop.get("items") or {}).get("type")
        base = list[dict] if item_type == "object" else list
    elif t == "object":
        base = dict
    else:
        base = _TYPES.get(t or "string", str)
    desc = prop.get("description")
    return Annotated[base, Field(description=desc)] if desc else base
```

实测输出：`{"type":"array","items":{"type":"object","additionalProperties":true}}`，
`list` 入参通过；`int` 入参被拒（`Input should be a valid list`）。

#### 三条约束

1. **唯一规范形状是原生 list**。不收 JSON 字符串。理由：`/mcp` 收 jsonstr 而
   `/mcp/ai` 的 `_annotate_element`（`routes_mcp.py:539`，L572-573 判
   `isinstance(items, list)`）要 list —— **正是这个 bug 的成因**，不能反向固化它。
2. **不动 `_signature_from_schema` 主体**。改它就得给全部嵌套 object 建 Pydantic
   模型，等于重做 SDK 的活，且会动 12 个现有工具。
3. **MCP 侧改动仅此一处**。与本次需求无关，独立修、独立测。

#### 配套 3 条测试

| # | 位置 | 断言 |
|---|---|---|
| 1 | `tests/test_mcp_server.py`（扩 L201 那条 schema 往返） | `annotate_element.items.type == "array"`，**非 `"string"`** |
| 2 | `tests/test_mcp_pages.py` | `/mcp` 面用**真实 list** 端到端 `tools/call`，写入成功、`actor == "mcp"` |
| 3 | 同上 | `/mcp/ai` 面 list 路径 200 |

现网这两面**都没有 list 用例**（只有单 selector），所以这个 bug 一直没暴露。

### 11.2 `page_lock` 抽到 `api/locks.py`

#### 现状

| 模块 | 有锁吗 | 写入方式 |
|---|---|---|
| `services_pages.py` | 有（`page_lock`，L73；用在 L459） | `os.replace` |
| `services_locators.py` | **没有** | `os.replace`（`_write`，L450） |
| `services_regions.py` | **没有** | `os.replace`（`_write_json`，L459） |

`collect`（L214）是"读整份 → 改 → 整份覆盖"，两个并发写会互相盖。
`mcp-pages.md` §7 第 3 条只承诺"**单进程内加锁**、多 worker last-write-wins"——
而 locators / regions 连单进程锁都没有，等于承诺没兑现。

#### 为什么必须抽出去（不能直接复用）

`services_pages.py:36` 顶层 `from traceview.api import services_locators, services_regions`。
所以 `services_locators` 顶层反引 `services_pages` 去拿 `page_lock` → **循环 import**。
（现有 `_refresh_page_counts`（L459 附近）用函数内惰性 import 绕环，那是权宜，
不该复制成惯例。）

#### 做法

1. 新建 `api/locks.py`：

   ```python
   """按 page_key 的进程内互斥锁 —— 唯一来源。

   为什么单独一个模块：services_pages 反向 import 了 services_locators/regions，
   所以锁不能住在 services_pages 里（会成环）。放 api/ 同层不引入新依赖方向
   （tests/test_layers.py 的 ALLOWED["api"] 已含 "api"）。

   ★ 这是一期方案：多 worker 部署仍是 last-write-wins。
     跨进程的正确解是换存储，不是加文件锁。
   """
   ```

2. `services_pages.py` 保留薄别名：`from traceview.api.locks import page_lock`。
   `__all__`（L569）里已列出 `page_lock`，`docs/dom-regions.md:1229` 也按
   `services_pages.page_lock` 引用 —— **薄别名就是为这两处留的，别改文档与调用方**。

3. 锁必须包住「读 → 算 → `_write`」整段，**不是只锁 `_write`**（只锁写等于白锁）。

#### 落点（逐个）

| 模块 | 函数 | 备注 |
|---|---|---|
| `services_locators` | `collect`(L214) / `update_locator`(L321) / `delete_locator`(L368) / `orphan_regions`(L379) / `drop_archive_geometry`(L413) | 五个写路径 |
| `services_locators` | `_refresh_page_counts`(L459) 改 `page.json` 的那段 | 容易漏 |
| `services_regions` | `save_regions`(L278) / `upsert_boxes`(L373) / `prune_archive`(L412) | 三个写路径 |

★ **`prune_archive` 特例**：它遍历 `pages_root()` 的**所有子目录**
（`for child in root.iterdir()`），所以必须**在循环内逐 `page_key` 取锁**。
在外层取一把锁等于锁不到任何页——这是个会被"看起来加了锁"骗过去的点。

### 11.3 候选生成不重写、也不前端提交

| 事项 | 结论 |
|---|---|
| 前端 `locatorCandidates()` / `locatorFor()`（`lib/locator.ts:222/295`，依赖 `css-selector-generator@^3.9.4`） | **保持只在页面级采集用**，不重写、不进 step evidence |
| Python 侧候选生成 | **不新增** |
| selector 复核 | `match_dom_css_all` / `TreeCache.resolve`（已有） |
| 指纹 | `services_fingerprint.build()`（L153，`services_locators` L172/188 已在用） |

为什么删除"前端提交候选"这个选项（而不是降权）：`analyze_step(action_key)` 的
evidence 来自冻结视图的 `sel`，而 `locatorCandidates()` 是采集那一刻**活 DOM** 的产物
（`Pages.tsx:718/875`、`regions.ts:699`）。两套 selector 实测**命中 0 条**
（`mcp-pages.md` §6.5）。把它塞进 step evidence 等于混坐标系，
**并且让前端替 AI 断言**——AI 的输入必须是服务端能独立验证的事实。

---

## 12. 实现清单与验收

### P0（无依赖，可并行）

| # | 动作 | 文件 | 验收 |
|---|---|---|---|
| P0-1 | 抽 `page_lock` 到 `api/locks.py`，三模块复用（含 `prune_archive` 逐页取锁） | `api/locks.py`(新) / `services_pages.py` / `services_locators.py` / `services_regions.py` | 并发 `collect` 两批不互相覆盖；`test_layers.py` 全绿；无循环 import（`python -c "import traceview.api.services_locators"` 通过） |
| P0-2 | 修 `_annotation` 的 array/object 分支 + 3 条测试 | `api/mcp/server.py` / `tests/test_mcp_server.py` / `tests/test_mcp_pages.py` | `/mcp` 用真实 list 调 `annotate_element:add` 成功 |

### P1（依赖 P0-1）

| # | 动作 | 文件 | 验收 |
|---|---|---|---|
| P1-1 | `layout.page_proposals()` + `services_proposals`（读/写/状态迁移/merge） | `store/layout.py` / `api/services_proposals.py`(新) | 状态机 6 态全覆盖；approve 后 locator 出现且 `actor=="ai"` |
| P1-2 | `ACTORS` 加 `"ai"`；locator 增 `proposal_id`/`decided_by`/`decided_at`（缺省不写） | `api/services_locators.py` | 老数据（无三字段）读取不报错 |

### P2（依赖 P1 + P0）

| # | 动作 | 文件 | 验收 |
|---|---|---|---|
| P2-1 | `ai_providers` 表 + `store/ai_registry`（`SEED_*` + `seed_defaults` 手法） | `store/db.py` / `store/ai_registry.py`(新) | 表空时写入 seed；非空时不动 |
| P2-2 | `services_ai_provider.chat()`（两协议 + 错误分类 + usage + 脱敏） | `api/services_ai_provider.py`(新) | 5 种 `error_kind` 各一条用例（mock httpx） |
| P2-3 | `services_ai.analyze_step()`（evidence → chat → validate → verify → store） | `api/services_ai.py`(新) | 3 条负向：`invalid_output` / `no_archive` / `ai_disabled` |
| P2-5 | 提示词三件套（system / user / 回灌），写成模块级常量，与 `proposal` 的 pydantic 模型同文件 | `api/services_ai.py` | §6.2–§6.4 的文本逐字落地；回灌只发生一次（用例断言 provider 恰好被调 2 次） |
| P2-6 | `services_ai_vision`：档位决策（§7.4）+ 裁窗（§7.5）+ 两级协议的图片注入（§7.6） | `api/services_ai_vision.py`(新) | 帧数 0 的 trace 走 L0 且 `unknown` 含 `no_screenshot`；裁窗用帧尺寸而非 manifest viewport |
| P2-4 | `routes_ai.py` 五个端点 + `app.py` 挂载 | `api/routes_ai.py`(新) + `app.py` | 挂载位置在 `app.mount("/")` 之前 |

### P3（依赖 P2）

| # | 动作 | 文件 | 验收 |
|---|---|---|---|
| P3-1 | 页面级「AI 提案」小面板（**不塞进 `LocatorDetailPanel`**，那个已 1747 行） | `frontend/src/components/pages/AiProposalsPanel.tsx`(新) | 列表 + 批准/拒绝 + `apply_failed` 原因可见 |
| P3-2 | `keys.proposals(pageKey)`（**不带 `archiveKey`**，照 `pageElements` 的惯例，`hooks.ts:32`） | `hooks.ts` / `client.ts` | 切快照不误失效 |
| P3-3 | Inspector 抽屉加只读 tab「AI 建议」（第三个 tab，现有 `elements|json`） | `Inspector.tsx` / `components/inspector/Drawer.tsx` | 单 step 预览，不写入 |

### 12.1 配置

`settings.py` 只加一项（实测基线是 10 项，故 10 → 11；原稿写 11 → 12 系笔误）：

```python
#: AI 定位能力的总开关。设为 "none" 时 /api/ai/* 一律 503 + 可执行原因。
#: 其余配置（协议/base_url/model/key）在 DB 的 ai_providers 表里，改库即生效。
ai_provider: str = _env("TRACEVIEW_AI_PROVIDER", "")   # 空 = 用 DB 配置
```

---

## 13. 测试计划

| 面 | 用例 | 断言 |
|---|---|---|
| MCP schema | `annotate_element.items` 往返 | `type == "array"`，非 `"string"` |
| MCP 调用 | `/mcp` 真实 list 调 `annotate_element:add` | 成功、`actor == "mcp"` |
| MCP 调用 | `/mcp/ai` list 路径 | 200 |
| 锁 | 并发 `collect` 同一 `page_key` 两批（`ThreadPoolExecutor`） | 两条标注都在，无覆盖 |
| 锁 | `prune_archive` 遍历多页 | 每页都真的清了该归档的框 |
| 层 | `test_layers.py` | 全绿（`api/locks.py` 不引入新方向） |
| proposal | approve → merge | locator 出现、`actor=="ai"`、`proposal_id` 对得上 |
| proposal | reject | `locators` 不变、状态 `rejected` |
| proposal | `kind=multi` 但 `members` 空 | `invalid_output`，不落盘 |
| proposal | `kind=single` 但 selector 命中 3 个 | 落盘、`verification.status=="multi"`、状态仍 `proposed` |
| proposal | 两次都不合 schema | `invalid_output` 且**只调了 2 次** provider |
| provider | 5 种 `error_kind` | 各自映射到正确 HTTP 码 |
| provider | key 脱敏 | 错误详情与日志里都不出现完整 key |
| 配置 | `TRACEVIEW_AI_PROVIDER=none` | 五个端点全部 503 + 可执行原因 |
| 提示词 | 两次都不合 schema | provider **恰好被调 2 次**（不是 3 次、不是 1 次） |
| 提示词 | `unknown` 含 `not_found` 时模型仍给 selector | 落盘但 `verification.status == "miss"`，不阻断 |
| 视觉 | screencast 为 0 帧的 trace | 走 L0、`unknown` 含 `no_screenshot`、**不重试** |
| 视觉 | `vision=0` 的 provider 配置 | 即使 evidence 触发附图条件也走 L0 |
| 视觉 | 裁窗坐标 | 用帧 `width/height` 算缩放，不读 `manifest.viewport_w/h` |
| 视觉 | 无 PIL 环境 | 降级为不给图 + `warnings`，分析仍成功 |
| 前端 | proposals queryKey | 切 archive 不触发重取 |

---

## 14. 风险与边界

| 风险 | 影响 | 缓解 |
|---|---|---|
| 模型返回不合 schema | 提案缺失 | 回灌一次 + `invalid_output` 带原始错误；**不重试** |
| 模型编造 selector | 污染资产 | 确定性复核（命中数）+ **强制人工审批** |
| evidence 超预算 | 模型看不到关键元素 | 按可定位性截断 + 如实报 `total/returned` |
| 多 worker 部署 | 并发写丢失 | 一期声明单进程；`page_lock` 只保进程内 |
| API key 泄漏 | 安全 | 不进日志/proposal/error；`GET /config` 只给掩码 |
| 成本失控 | 账单 | `analyze-batch` 的 `limit` + 单次 3 轮上限 + usage 落库 |
| 模型版本漂移 | 结论质量波动 | proposal 记 `model`；对比时能按模型分组 |
| 附图裁偏 | 模型看着错位置下结论 | 拿不准就退回整屏（§7.5 的一句话）；裁窗只用帧尺寸 |
| 图被当主证据 | proposal 有 selector 却无证据支撑 | §6.2 规则 6 + §7.8：selector 必须来自 evidence |

**边界（必须写进 README / 文档，不靠口口相传）**：

1. 一期**只支持单进程**。跨 worker 的正确解是换存储，不是加文件锁。
2. AI 的结论**永远不自动 apply**。`approve` 只能由人点。
3. `confidence` **只用于排序**，不参与任何自动决策（否则它就成了隐式自动通过）。
4. 证据里的 `unknown[]` 不是装饰：调用方要按它决定"要不要换个问法"。

---

## 15. 明确不做

| 不做 | 理由 |
|---|---|
| **改 MCP 工具面**（除 §11.1 的 bug） | D1：两个方向不能混 |
| **Python 侧候选生成** | 已有前端实现 + `match_dom_css_all` 复核，重写是第二个来源 |
| **内部打分 `score()`** | 与 `fingerprint.compare` "不合成假分数"的设计直接冲突；会引入第二套"哪个元素更对"的判断 |
| **多 worker 一致性** | 一期单进程；换存储才是正解 |
| **CLI provider** | 第一期不写，只留接口位 |
| **自动 apply** | 审批存在的理由就是"AI 不自动落库" |
| **把 AI 提案塞进 `LocatorDetailPanel`** | 它已 1747 行、承担模板诊断，会变成第二个巨石 |
| **HTML 整页喂模型** | 80KB 窗口里只有 2.2% 是可读文本 |
| **few-shot 示例 / CoT / 角色扮演** | §6.5：成本、锚定、不可复现的收益 |
| **在图上画标记 / before-after 拼图 / GIF** | §7.9：诱导同意、伪造同一时刻、模型不吃 |

---

## 16. 评审记录

两轮代码级评审，逐条可追溯。

### 16.1 第一轮：6 条判定

| # | 议题 | 判定 | 处理 |
|---|---|---|---|
| 1 | `propose_locator` 塞进 `_SPECS` 是否可行 | 成立，且比预想更严重 | 见 §11.1，实测确认 `/mcp` 批量模式两条路都死 |
| 2 | `analyze_step` 该不该进档位表 | **前提不成立** | 整支删除；档位表一行不动 |
| 3 | evidence 数据源是否都已存在 | **不成立**（我的判断错） | `match_dom_css_all` 已存在；且候选生成器在前端，不重写 |
| 4 | `fingerprint.compare` 能否直接用于排序 | **问错了层** | 不新增 `score()`，只当事实给 AI |
| 5 | 前端挂点 | 部分成立，两个坐标系必须分开 | Inspector 放只读预览；审批放页面级新面板 |
| 6 | 批处理事务边界 | **不成立**（前提读错） | locators 连单进程锁都没有；改抽锁 |

### 16.2 分歧：D1 与「MCP 是对外主入口」自相矛盾

第一版第六问写"`/mcp` 加 `analyze_step`（只读）+ `propose_locator`（full 档）"，
而 D1 明确说不能把 provider 塞进 MCP 工具面——**自己打自己**。

**按 D1 收敛**：`analyze_step` 走 HTTP + 后台 job，`propose_locator` 只是
provider 侧 tool-use schema 的函数名，两者都不进 `_SPECS` 与 `mcp_tool_tiers`。

副作用是好的：第 1、2 条从"要解决的问题"变成"不会发生"，方案面少一整块。

### 16.3 第二轮：3 条新事实

| # | 议题 | 判定 | 处理 |
|---|---|---|---|
| 1 | `annotate_element.items` 在 `/mcp` 不可用 | 成立，既存 bug | 修法收敛成"唯一形状 = list"+ 3 条测试（§11.1） |
| 2 | `page_lock` 抽取落点 | 成立，选 `api/locks.py` | 保留薄别名；`ALLOWED` 不动（§11.2） |
| 3 | 候选生成不重写 | 成立，但"前端提交候选"要**删除**而非降权 | evidence 不放候选列表（§11.3） |

### 16.4 实现阶段的提醒（来自评审，已收进本文档）

`propose_locator` 作为 provider 侧 tool-use schema，其 `members[]` 校验要靠
provider 自己的 JSON Schema，**不能**复用 `_signature_from_schema` 那套反推
（第 1 条的坑只在 MCP 工具面，provider 侧没有这层桥）。→ 已写进 §5.2 的 pydantic 模型。

---

### 16.5 第三轮：提示词与视觉输入

这两章是在定稿之后追加的（用户追加提问），**不改前面任何结论**，只补两块空白：

| 议题 | 结论 | 落点 |
|---|---|---|
| 提示词怎么写 | 契约交给 schema；提示词只说机器判断不了的事；每条禁令写理由 | §6 |
| 要不要给图 | **给，但默认关、按需开，只当消歧证据** | §7 |

三个新增的实测依据（都不支持"给图是主路径"）：

1. **6 个真实样本里 3 个 screencast 帧数为 0**（`ab005b51` / `32e052e5` / `b4a30bc5`），
   `7d055c01` 只有 2 帧。做成默认路径等于一半 trace 直接降级。
2. **token 差一个数量级**：1920×960 ≈ 2457，点击点裁窗 400×300 ≈ 160。
   裁窗不是"省一点"，是省 15 倍。
3. **元素级裁剪做不到**：冻结视图的元素键里没有 rect（只有
   `attrs/depth/frame/i/nth/parent_i/path/sel/tag/text`）。这条决定了图**不可能**
   替代 evidence 里的元素清单。

另一个必须记住的坑：**screencast 帧尺寸 ≠ 归档 viewport**。
同一份 trace 里帧是 1920×960、归档 manifest 记 2048×1031；裁剪必须用帧自己的尺寸。

---

## 附录 A：实测事实

本方案里所有"实测"数字的来源，便于复核与回归。

| 事实 | 数值 | 怎么测的 |
|---|---|---|
| 批量 `items` 在 `/mcp` 不可用 | list → `Input should be a valid string`；jsonstr → 422 `expect=array` | 构造 `MCPServer` + `_make_tool_fn`，`list_tools()` 看 `input_schema`，`call_tool()` 各喂三种入参 |
| 修法有效 | `items` 变 `{"type":"array","items":{"type":"object",...}}` | 打补丁 `_annotation` 后重跑，list 通过、int 被拒 |
| 80KB HTML 里可读文本占比 | 2.2%（1,794 字符） | 渲染大快照 → 去样式 → 切片 → 去标签统计（`ai-locator-review.md` §3.3） |
| 元素可定位率 | 47%（有文本或 id/name/aria/placeholder） | 遍历 272 元素逐条判定（同文档 §3.4） |
| selector "找到但找错" | 4/33（12%） | 75 条真实标注在 A/B 两个共享左栏的 SPA 路由上求值（`fingerprint.py` 文件头） |
| 两套 selector 互不命中 | 75 条标注在 199 个视图元素里命中 **0** 条 | `mcp-pages.md` §6.5 |
| `log` 事件量 | 315 / 236 | 解压 zip 逐行统计 `"type": "log"` |
| target 覆盖率 | L1 22% / L2 11% / L1+L2+L2b 73% | 123 个 action 逐条跑 `target.resolve` |
| `/view` lite 体积 | 89KB → 24KB（不丢定位能力） | `serializers.py` 文件头 |
| screencast 覆盖 | 6 样本中 3 个 0 帧、1 个 2 帧、2 个正常（252 / 286 帧） | 逐个 `services.screenshot(tid, None)`，捕获 `NotFound` |
| 单帧体积 / 尺寸 | 24–36KB JPEG，1920×960 | 同上；`53bb7b12` 35934B、`5a02c4ee` 23926B |
| 视觉 token（Claude 口径） | 1920×960 ≈ 2457 / 1024×512 ≈ 699 / 400×300 ≈ 160 | `W×H/750` |
| 视觉 token（OpenAI 高细节） | 1920×960 ≈ 1445 / 1024×512 ≈ 425 | `85 + 170×tiles` |
| 帧尺寸 ≠ 归档 viewport | 1920×960 vs 2048×1031 | 读 `view.json.gz` 的 `viewport` 与 manifest 对照 |
| 冻结视图无元素几何 | 元素键 10 个，无 rect/bbox | 解 `archives/*/view.json.gz` 看 `elements[0].keys()` |

## 附录 B：与旧系统 V2 的取舍对照

| 能力 | V2 的做法 | 本方案 | 为什么 |
|---|---|---|---|
| Provider | `ai_provider.py`：Anthropic + OpenAI 两协议，`httpx` 裸调 | **照抄结构、重写实现** | 结构对；但 V2 带 project/plugin 语义，rebuild 没有 |
| 多轮循环 | `MAX_ITERATIONS = 20` + function-calling loop | **压到 3 轮** | 20 轮是"逐页扫描 + 多工具"的场景；单 step 不需要 |
| 工具结果预算 | `MAX_TOOL_RESULT_CHARS = 8000` + 结构替换（不是文本切片） | **12KB + 结构替换** | 结构替换（保持合法 JSON）这个洞察是对的，抄 |
| 审批 | `intercept_service`：`pending_actions` 表 + approve/replay | **`proposals/1` 文件 + 状态机** | rebuild 无 project、无写表；文件 + `os.replace` 与 regions/locators 同构 |
| 并发 | per-(project_id, action_id) 线程锁 + DB 事务 | **per-page_key 进程锁** | rebuild 没有 DB 写事务；文件写 + 锁是同一件事的轻量版 |
| 命名 prompt | `_SHARED_NAMING_GUIDE` + `_REJECTED_NAME_PATTERNS_GUIDE`（70 条真实被驳回样本） | **第一期不用** | 那是"批量命名"场景的资产；单 step 定位不需要命名规范 |
| 降级路径 | 单轮 `_llm_analyze_new_locators` | **不单独实现** | 3 轮内装不下就报错；降级会让"evidence 组装有问题"被掩盖 |
| 元素上限 | `MAX_ELEMENTS_FOR_LLM = 150` | **按可定位性截断到 12KB** | 按个数截会保留一堆不可定位的元素 |

---

## 附：文档维护约定

- 本文档随实现更新，**行号会漂**：定位以函数名为准，行号只作辅助。
- 实现与本文档冲突时，**先改文档再说理由**（或明确记录"为什么偏离"），
  不要让两者长期不一致——那正是本项目最反对的"两个来源"。
- §16 的评审记录**只增不改**：已经发生的分歧和结论是历史，不是待办。
