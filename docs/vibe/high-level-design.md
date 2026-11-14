# 概要设计：层级① 切块 AI 定位生成

> **状态**：已确认（2026-11-14）
> **上游**：`docs/vibe/proposal.md`、`docs/ai-locator-v3-plan.md`

---

## 1. 架构概述

```
┌─────────────────────────────────────────────────────────────┐
│  前端（React 19）                                            │
│  切块工具条「AI 生成」→ 收集 staged 草稿 → POST             │
│  定位详情：AI 候选与普通候选混排 + 徽章 + 状态色            │
└────────────────────────┬────────────────────────────────────┘
                         │ HTTP
┌────────────────────────▼────────────────────────────────────┐
│  routes_ai.py（新增）                                        │
│  4 个端点 + 统一 503 中间件 + 错误形状展平                   │
└────────────────────────┬────────────────────────────────────┘
                         │
┌────────────────────────▼────────────────────────────────────┐
│  services_ai_suggest.py（新增）—— 编排层                    │
│  归档→ref 衔接 → 组装 → 分批 → 调模型 → 校验 → 落盘         │
│  轮内循环控制 run_tool_loop（4 轮硬闸）                     │
└───┬──────────┬──────────┬──────────┬──────────┬─────────────┘
    │          │          │          │          │
    ▼          ▼          ▼          ▼          ▼
┌────────┐┌────────┐┌────────┐┌────────┐┌──────────────┐
│dom_lxml││evidence││ prompts││  tools ││suggest_store │
│  建树  ││  组装  ││ 提示词 ││check_  ││ 分区读写     │
│  校验  ││+ 截图  ││ +schema││selectors││ 原子写      │
│  陷阱  │└───┬────┘└────────┘└───┬────┘└──────────────┘
│  探测  │    │                   │
└────────┘    ▼                   ▼
           ┌──────────────────────────┐
           │ services_ai_provider.py  │
           │ （既有，新增 ToolProvider│
           │   + chat_with_tools）    │
           └──────────────────────────┘
```

---

## 2. 模块列表

| # | 模块 | 文件 | 一句话职责 |
|---|---|---|---|
| **M1** | DOM 基础层 | `traceview/view/dom_lxml.py`(新) | node-array → lxml 树；selector 分类求值；多模式陷阱探测；失败反馈组装 |
| **M2** | selector 规则层 | `traceview/view/selector_blacklist.py`(新)、`traceview/view/confidence.py`(新) | 构建哈希黑名单；可信度评分（对齐前端） |
| **M3** | 存储层 | `traceview/api/services_ai_suggest_store.py`(新)、`traceview/store/layout.py`(改) | `ai_suggestions.json` 按归档分区读写、原子写、路径函数 |
| **M4** | 模型协议层 | `traceview/api/services_ai_provider.py`(改) | 新增 `ToolProvider` 协议 + `chat_with_tools()`；新增截断检测 |
| **M5** | AI 编排层 | `traceview/api/services_ai_*.py`(新 4 个)、`traceview/api/routes_ai.py`(新) | 契约模型、提示词、evidence 组装、工具实现、循环控制、HTTP 端点 |
| **M6** | 前端层 | `frontend/src/**`(改 4 + 新 1) | AI 生成按钮；候选混排展示；`from_ai` 来源字段贯通 |

---

## 3. 模块关系与依赖顺序

```dot
digraph deps {
  rankdir=TB;
  M2 [label="M2 规则层\n黑名单/可信度"];
  M1 [label="M1 DOM 基础层"];
  M3 [label="M3 存储层"];
  M4 [label="M4 模型协议层"];
  M5 [label="M5 AI 编排层"];
  M6 [label="M6 前端层"];

  M2 -> M1 [label="黑名单被陷阱探测用"];
  M1 -> M5 [label="建树/校验/陷阱"];
  M2 -> M5 [label="可信度打分"];
  M3 -> M5 [label="读写分区"];
  M4 -> M5 [label="chat_with_tools"];
  M5 -> M6 [label="HTTP 契约"];
}
```

**执行顺序**：`M2 → M1 → M3 → M4 → M5 → M6`

理由：M2 无依赖（纯函数），M1 依赖 M2 的黑名单，M3 只碰文件系统，
M4 只碰 HTTP，M5 是所有上游的汇聚点，M6 依赖 M5 的接口契约。

---

## 4. 关键接口定义

### 4.1 M1 `view/dom_lxml.py`

```python
class DomTree:
    """一次请求内共用的 lxml 树。★ 必须复用，不能每次重建（省 237 倍）。"""
    @classmethod
    def from_node_array(cls, node_array: list) -> "DomTree": ...

    def css(self, selector: str) -> list | None:
        """返回命中节点；None = 语法不支持（与 [] 区分）。"""

    def xpath(self, selector: str) -> list | None: ...

    def select(self, selector: str) -> tuple[str, list | None]:
        """返回 (kind, hits)。kind ∈ {"css","xpath","invalid"}。"""


def classify_selector(tree: DomTree, selector: str) -> tuple[str, list | None]:
    """含 >> 判定：Playwright 链语法一律 invalid。"""


def patterns_of(el) -> list[tuple[str, str]]:
    """该元素的朴素写法清单 [(kind, pattern)]。6 类，剔除裸 tag。"""


def distinguishing_attrs(tree: DomTree, el) -> list[str]:
    """能唯一区分该元素的属性名，按优先级排。"""


def compute_traps(tree: DomTree, elements: list) -> dict[str, dict]:
    """{key: {"kind","naive","hits","use"}}。只记第一个撞车的模式。"""


def describe(nodes: list) -> list[dict]:
    """失败反馈用：节点的 text + 关键 attrs。"""


def feedback_for(key: str, status: str, hits: list, target) -> dict:
    """按失败类型产出可操作反馈（multi / wrong_target / invalid / miss）。"""
```

### 4.2 M2 两个模块

```python
# view/selector_blacklist.py
DEFAULT_ATTR_PATTERNS: list[str]
DEFAULT_CLASS_PATTERNS: list[str]

def is_blacklisted_attr(name: str) -> bool: ...
def is_blacklisted_class(name: str) -> bool: ...
def selector_uses_blacklist(selector: str) -> bool:
    """AI 输出里是否用了黑名单 attr/class。用了 → 判废。"""


# view/confidence.py
def basis_of(selector: str) -> str: ...
def confidence_of(selector: str) -> tuple[int, str, str]:
    """与前端 lib/locator.ts:confidenceOf 逐条对齐。返回 (score, basis, why)。"""
```

### 4.3 M3 存储层

```python
# store/layout.py（改，只加一个函数）
def page_suggestions(page_key: str) -> Path:
    """pages/{page_key}/ai_suggestions.json"""


# api/services_ai_suggest_store.py（新）
SUGGESTIONS_VERSION = "ai-suggestions/1"

def read_suggestions(page_key: str) -> dict: ...
def write_partition(page_key: str, archive_key: str, part: dict) -> dict: ...
def read_partition(page_key: str, archive_key: str) -> dict | None: ...
def merged_partition(page_key: str, archive_key: str) -> dict | None:
    """跨该归档的所有分区聚合（region_id 维度）。"""
def drop_item(page_key: str, archive_key: str, key: str) -> bool: ...
def clear_partition(page_key: str, archive_key: str) -> bool: ...
```

**★ 分区细分键口径（M5 开工时裁决，2026-11-15）**

`by_archive` 的键是**复合键** `f"{archive_key}:{region_id}"`（`PARTITION_SEP = ":"`）。
`region_id` **不**放进分区值内部，即**不**采用 v3 §5.4 示例的写法。

理由：`write_partition` 是「读整份 → 赋一个键 → 整份覆盖」，
「同归档二次覆盖」是 `tests/test_ai_suggest_store.py` 钉死的既有行为。
照 §5.4 把两个 region 写进同一个 `archive_key` 键，第二次写会**整份覆盖**
第一次，r1 的候选**静默丢失**（无报错、无响应字段反映）。
同时 M3 的 `merged_partition` / `drop_item` / `clear_partition` 全按
`archive_key:` 前缀聚合，用纯 `archive_key` 会让多区聚合退化成单键。

因此：写用 `write_partition(page_key, f"{archive_key}:{region_id}", part)`，
读用 `merged_partition(page_key, archive_key)`（它按 `==` 与 `:` 前缀两路聚合）。

### 4.4 M4 模型协议层（改既有）

```python
# api/services_ai_provider.py
@dataclass
class ToolChatResult:
    final: dict | None = None            # 最后一份结构化产出
    turns: int = 0
    trace: list[dict] = field(default_factory=list)
    usage: ChatUsage = field(default_factory=ChatUsage)
    error: str | None = None
    error_kind: str | None = None
    stop_reason: str = ""                # all_hit / max_turns / error

class ToolProvider(Protocol):
    def chat_with_tools(
        self, *, system: str, user: str | list,
        tools: list[ToolSpec], run_tool, max_turns: int, timeout: float,
    ) -> ToolChatResult: ...

# ERROR_KINDS 新增 "truncated"
# ClaudeProvider / ChatGptProvider 各实现 chat_with_tools()
# ★ 两个 chat_with_tools() 与现有 chat() 完全独立实现，不共享请求构造
```

### 4.5 M5 AI 编排层

```python
# api/services_ai_contract.py（复用既有文件，加模型）
class SuggestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str; selector: str; kind: Literal["css","xpath"]; why: str

class SuggestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    results: list[SuggestItem] = Field(min_length=1)
    give_up_keys: list[str] = Field(default_factory=list)

def validate_batch(content: dict) -> tuple[list[SuggestItem], list[dict]]:
    """逐条校验，单条坏不毁整批。"""


# api/services_ai_prompts.py（新）
SYSTEM_COVERAGE: str
RETRY_TEMPLATE: str
GIVE_UP_INSTRUCTION: str
def result_schema() -> dict: ...


# api/services_ai_evidence.py（新）
@dataclass
class Evidence:
    level: str; block: dict; elements: list[dict]
    screenshot: dict | None; budget: dict

def build_region_evidence(page_key, archive_key, region_id, elements) -> Evidence: ...


# api/services_ai_tools.py（新）
CHECK_SELECTORS: ToolSpec
def make_check_selectors(tree, targets) -> Callable[[list[dict]], dict]: ...


# api/services_ai_suggest.py（新）—— 编排
def suggest_region(page_key, archive_key, region_id, elements, *,
                   model="", no_image=False) -> dict:
    """完整流程：衔接 → 组装 → 分批 → 循环 → 校验 → 落盘。"""

def run_tool_loop(batch, tree, targets, *, provider, max_turns=4) -> dict: ...


# api/routes_ai.py（新）
POST /api/ai/suggest/region
GET  /api/ai/suggestions
DELETE /api/ai/suggestions
GET  /api/ai/config
```

### 4.6 M6 前端

```typescript
// lib/api/types.ts（改）
export interface AiSuggestionItem {
  key: string; identity_sel: string; selector: string;
  kind: "css" | "xpath"; confidence: number; ai_why: string;
  verified: { evaluated: boolean; status: string; hits: number; same_target: boolean };
}

// lib/api/client.ts（改）
aiSuggestRegion(body): Promise<AiSuggestResponse>
aiSuggestions(pageKey, archiveKey): Promise<AiSuggestionsResponse>
aiDiscardSuggestions(body)

// lib/api/hooks.ts（改）
useAiSuggestions(pageKey, archiveKey)
useAiSuggestRegion()

// components/pages/AiSuggestButton.tsx（新）
// components/pages/LocatorDetailPanel.tsx（改：候选混排）
// screens/Pages.tsx（改：挂按钮）
// lib/regions.ts（改：CollectItem 加 from_ai）
```

---

## 5. 技术选型及理由

| 选型 | 选择 | 理由 |
|---|---|---|
| DOM 求值 | **lxml 5.4.0** | 已在环境；6.8MB 解析 0.04s；CSS/XPath 双支持；与现有 `dom_match` 结果一致（6 条实测全等） |
| 校验策略 | 先验后分 | 规则分不看命中数，`div.file-name` 命中 11 个却得 70 分 |
| 多轮实现 | **自写 `chat_with_tools()`** | 两协议报文 5 处不同，框架不代做适配；循环编排只有 20 行 |
| 循环粒度 | 批量（30/批） | 逐元素 240 次调用不可接受 |
| 循环上限 | 4 轮 | 收益递减，成本线性 |
| 停止判定 | 服务端判 `all_hit` | 模型不知道什么时候够了 |
| 可信度 | 复用前端规则（Python 重写） | 用户明确要求；两边分数可比才能混排 |
| 存储 | 独立 `ai_suggestions.json` | 不污染 `locators.json` |
| 分区键 | `archive_key` | 跨快照复用实测只有 63.6% |
| 框架 | 不用 langchain/langgraph | 见 proposal §7.2 |

---

## 6. 设计决策记录

| # | Trade-off | 选择 | 理由 |
|---|---|---|---|
| D1 | 手写 XPath 求值器 vs lxml | **lxml** | v2 手写 435 行 + 4 次语义修复是教训 |
| D2 | 单轮 + 事后反馈 vs 真多轮 | **真多轮** | 用户明确要求；反馈无信息量模型改不了 |
| D3 | 逐元素 vs 批量循环 | **批量** | 60×4=240 次调用 vs 4 次 |
| D4 | 多工具 vs 单工具 | **单工具** | 工具越多越难预测轮数 |
| D5 | 模型自述完成 vs 服务端判停 | **服务端** | 模型不知道够了没 |
| D6 | 超限丢弃 vs 标 unverified 落盘 | **落盘标记** | 不丢部分成果，但要诚实 |
| D7 | 事前陷阱 vs 事后反馈 | **两者都要** | 陷阱压轮数（78ms），反馈保下限 |
| D8 | AI 分 vs 规则分 | **规则分** | 用户要求；但必须先验后分 |
| D9 | 改 `chat()` vs 新增 `chat_with_tools()` | **新增** | 不碰老路径，隔离风险 |
| D10 | 逐条校验 vs 整批校验 | **逐条** | 1 条坏不该毁 30 条 |
| D11 | 严格 pydantic vs 宽松 | **`extra=forbid` + `min_length=1`** | 防多余字段与空结果静默通过 |
| D12 | 前端测试框架 | **不引入** | 仓库刻意没有；用 tsc + build + 人工验证 |

---

## 7. 动既有代码的 4 处（风险清单）

| # | 位置 | 改动 | 风险 | 保护测试 |
|---|---|---|---|---|
| 1 | `services_locators._clean_item()` | 放行 `from_ai`/`ai_suggestion_key`/`ai_generated_at` | 中 | 采集仍不覆盖人填 name/desc/note |
| 2 | `CollectItem`（前端类型 + 后端模型） | 扩 3 个可选字段 | 低 | 同上 |
| 3 | `services_ai_provider.py` | 加 `finish_reason`/`stop_reason` 判定；`ERROR_KINDS` 增 `truncated` | 中高 | 既有 6 类分类不变 + 截断判 `truncated` |
| 4 | `services_ai_provider.py` | 新增 `ToolProvider` + `chat_with_tools()` | 高 | `chat()` 逐字节一致 + 两协议报文各自正确 |

**风险排序：4 > 3 > 1 > 2**

**隔离原则**：第 4 处宁可与 `chat()` 重复几十行代码，也**不共享请求构造**，
避免因为共享把老路径改坏。

---

## 8. 数据流

```
前端 staged[]（草稿）
  │ {key, identity_sel, tag, text, frontend_candidates[]}
  ▼
POST /api/ai/suggest/region
  │
  ├─ 归档 → manifest → (trace_id, frame_id, seq, phase) → SnapshotRef
  ├─ load_snapshot → node-array
  ├─ DomTree.from_node_array（一次）
  ├─ 每元素 identity_sel → css() → target 节点（记住引用）
  ├─ compute_traps(tree, elements) → traps{}
  ├─ build_region_evidence(...) → Evidence（含 traps + 截图）
  │
  ├─ for batch in chunks(elements, 30):
  │     run_tool_loop(batch, tree, targets, max_turns=4)
  │       ├─ chat_with_tools(system, evidence, [CHECK_SELECTORS], run_tool)
  │       ├─ 每轮结束：服务端 check_selectors → passed == len(pending)?
  │       ├─ 只把 failed 推进下一轮
  │       └─ 返回 {final, turns, trace, usage, stop_reason}
  │
  ├─ 逐条：classify → 黑名单 → 语义判定 → confidence_of
  └─ write_partition(ai_suggestions.json)
  │
  ▼
响应 {written, requested, turns, items[], rejected[], missing[], warnings[]}
  │
  ▼
前端 LocatorDetailPanel：混排展示 + 徽章 + 状态色
```
