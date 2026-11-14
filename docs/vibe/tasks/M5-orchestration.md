# M5 AI 编排层

> **依赖**：M1（建树/校验/陷阱）、M2（可信度）、M3（存储）、M4（chat_with_tools）
> **被依赖**：M6（HTTP 契约）
> **预估**：14 个执行任务 + 1 个复核门禁

---

## 目标

把上游四个模块组装成完整流程，并暴露 HTTP 端点。

**这是最大的模块**，拆成 4 个子层：契约 → 提示词 → evidence → 编排 → 路由。

---

## ⚠️ 开工前必做的两件事（M3 复核遗留，会影响你的实现）

### 1. 已定死：分区键 = `f"{archive_key}:{region_id}"`（✅ 已裁决 2026-11-15）

> **决定**：M5 一律用 `write_partition(page_key, f"{archive_key}:{region_id}", part)`。
> `by_archive` 的键是**复合键**，`region_id` **不**放进分区值内部。
>
> **理由（决定性的一条）**：`write_partition` 是「读整份 → 赋值 `by_archive[key] = part`
> → 整份覆盖」，而「同归档二次覆盖」是被 `tests/test_ai_suggest_store.py` 钉死的
> 既有行为。若照 v3 §5.4 把 `region_id` 放进 `by_archive[archive_key]` **内部**，
> 同一归档上分析第二个 region 时那次写会**整份覆盖**第一个 region 的分区，
> r1 的候选**静默丢失** —— 没有任何报错、没有任何响应字段能反映。
>
> 另外两条支撑：
> - M3 的 `merged_partition` / `drop_item` / `clear_partition` 全部按
>   `PARTITION_SEP = ":"` 前缀聚合，用纯 `archive_key` 会让「该归档的所有分区」
>   退化成单键，`merged_partition` 的多区聚合能力变成死代码；
> - v3 §5.4 示例里的 `by_archive` 只有**一个**键，它没有展示同一归档第二个
>   region 的写法 —— 示例本身没有覆盖这个场景，不构成口径依据。
>
> **代价**：`GET /api/ai/suggestions?archive_key=X` 必须走 `merged_partition`
> （它按 `X` 与 `X:` 前缀聚合），不能直接 `read_partition`。已在
> `routes_ai.py` 实现并在响应里回 `partition_keys`，让「这次写了哪个
> region」可见。

### 1. 原始问题记录（历史）

M3 的 `merged_partition` 按 `archive_key:region_id` 聚合（`PARTITION_SEP = ":"`），
但 `docs/ai-locator-v3-plan.md` §5.4 的示例把 `region_id` 放在
`by_archive[archive_key]` **内部**（即键 = 纯 `archive_key`）。

**两种口径不能混用**：若你照 §5.4 把两个 region 都写进同一个 `archive_key` 键，
第二次写会**整份覆盖**第一次（`write_partition` 的「同归档二次覆盖」是被测试钉死的
既有行为），r1 的候选会**静默丢失**。

- [ ] 决定口径，并写进本文件与 `high-level-design.md` §4.3
- [ ] 若采用 `archive_key:region_id`：`write_partition(page_key, f"{archive_key}:{region_id}", part)`
- [ ] 若采用纯 `archive_key`：一个归档只能存一个 region 的结果，
      **必须**在响应里明确「本次覆盖了哪个 region」，且前端要能感知

### 2. `routes_ai.py` 必须自建 `page_key` 校验

M3 的 store **不做** path 白名单校验（与既有 `services_locators` 一致，
校验统一放在路由层）。实测 `write_partition("../../escape", ...)` 会把文件写到
数据根目录**之外**。

- [ ] 4 个 `/api/ai/*` 端点全部走 `_safe(page_key)`
- [ ] 参照 `routes_pages._safe` / `_SAFE_NAME` 的既有实现，不要自己发明
- [ ] 测试：`page_key="../../x"` 必须被拒（4xx），且**不产生任何文件**

---

## M4 已交付的接口契约（照这个用，不要自己发明）

M4 已完成并提交（`f691193`）。`services_ai_provider.py` 里新增了这些，**直接用**：

```python
from traceview.api.services_ai_provider import (
    ToolSpec, ToolChatResult, ToolProvider,
    STOP_ALL_HIT, STOP_MAX_TURNS, STOP_ERROR, STOP_REASONS,
)

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict          # JSON Schema（中性形态，两协议各自包装）

@dataclass
class ToolChatResult:
    final: dict | None = None      # 模型给出的最终结构化结果
    turns: int = 0
    trace: list[dict] = field(default_factory=list)
    usage: ChatUsage = field(default_factory=ChatUsage)
    error: str | None = None
    error_kind: str | None = None  # auth/rate/upstream/schema/network/bad_request/truncated
    stop_reason: str = ""          # all_hit / max_turns / error
    raw: str = ""                  # 出错那轮的原始文本（已脱敏）

    @property
    def ok(self) -> bool:          # error is None 且 final 非空
        ...

def chat_with_tools(*, system, user, tools, run_tool, max_turns, timeout) -> ToolChatResult
```

### ★ 三个必须知道的语义

**1. `max_turns` 时 `ok=False` 但 `error=None`**

这是**对的**：轮数用尽不是错误。你必须按 `stop_reason` 分流：

```python
if result.stop_reason == STOP_MAX_TURNS:
    # 不是失败！剩余条目标 unverified 落盘
    ...
elif result.stop_reason == STOP_ERROR:
    # 才是失败
    ...
```

**不要**只看 `ok` 就报错 —— 那会把 max_turns 的部分成果全丢掉。

**2. `final` 是模型自己给的结果，`trace` 是每轮工具调用**

服务端判定用的数据由**你自己调 `run_tool` 的返回值**决定，不用 `final`。
provider 层不代替业务层判定。

**3. `run_tool` 不得就地修改 `args`**

M4 已用 `deepcopy` 隔离（`messages` 里的报文不会被污染），但**你的 `run_tool`
实现也不应该依赖「改了 args 会影响谁」**——把它当纯函数写。

### ★ `truncated` 的用法

`error_kind == "truncated"` 表示输出被 max_tokens 截断，**可重试**：
减半批次重试（30→15→8，最多 2 次）。这与 `schema` 错误不同——
schema 错是模型没按格式给，重试也可能一样。

`result.raw` 里有出错那轮的半截输出，用它判断「切在哪」。

---

## 上游四模块已交付的接口（盘点于 M4 完成后，直接用）

### M1 `traceview/view/dom_lxml.py`

```python
DomTree                                  # 类，from_node_array(list) 建树
classify_selector(tree, selector) -> (kind, hits|None)   # kind: css/xpath/invalid
compute_traps(tree, elements) -> {key: {kind, naive, hits, use}}
describe(nodes) -> [{text, attrs}]
diagnose_miss(tree, target, selector) -> {kind, message, target_values, ...}
distinguishing_attrs(tree, el) -> [attr_name]
feedback_for(key, status, hits, target, *, selector="", tree=None) -> dict
patterns_of(el) -> [(kind, pattern)]
```

### M2

```python
from traceview.view.confidence import confidence_of          # -> (score, basis, why)
from traceview.view.selector_blacklist import selector_uses_blacklist  # -> bool
```

**必须的调用顺序：先校验、再打分。** 规则分不看命中数（`div.file-name` 得 70 分却命中 11 个）。
所以流程是 `classify_selector` → 语义判定 → 只有通过的才调 `confidence_of`。

### M3 `traceview/api/services_ai_suggest_store.py`

```python
read_suggestions(page_key) -> dict
write_partition(page_key, archive_key, part) -> dict      # revision 自增
read_partition(page_key, archive_key) -> dict | None
merged_partition(page_key, archive_key) -> dict | None
drop_item(page_key, archive_key, key) -> bool
clear_partition(page_key, archive_key) -> bool
empty_suggestions(page_key) -> dict
page_lock(page_key) -> RLock
```

**★ 两个已知坑（M3 复核遗留）：**

1. **分区细分键口径**：`merged_partition` 按 `archive_key:region_id` 聚合，但 v3 §5.4
   示例把 `region_id` 放在 `by_archive[archive_key]` 内部。**必须先定死**（见文首「开工前必做的两件事」）。
   若照 §5.4 把两个 region 写进同一键，第二次写会**整份覆盖**第一次。

2. **`page_key` 不做白名单校验**。实测 `write_partition("../../escape", ...)` 会写到
   数据根目录之外。**`routes_ai.py` 必须自建 `_safe(page_key)`**。

### M4 `traceview/api/services_ai_provider.py`

（见上文「M4 已交付的接口契约」一节）

### 归档 → node-array（现成，别自己写）

```python
from traceview.api import services_fingerprint as sf
node_array = sf.load_html_for_archive(archive_key)     # 直接给 M1 建树用
```

实测：`load_html_for_archive("4c9bc87e153fee76")` 返回 node-array，
`DomTree.from_node_array(...)` 建树 **0.08s**。

---

## 任务清单

### 第一层：契约模型

#### T5-1 加 `SuggestItem` / `SuggestResult` 到 `services_ai_contract.py`

- [ ] 复用**既有文件**（不新建），加两个模型
- [ ] `SuggestItem`：
  - `model_config = ConfigDict(extra="forbid")`
  - `key: str`（min_length=1, max_length=64）
  - `selector: str`（min_length=1, max_length=MAX_SELECTOR）
  - `kind: Literal["css","xpath"]`
  - `why: str`（默认 ""，max_length=MAX_WHY）
- [ ] `SuggestResult`：
  - `extra="forbid"`
  - `results: list[SuggestItem]`（**min_length=1, max_length=64**）
  - `give_up_keys: list[str]`（默认空，max_length=64）
- [ ] 测试：
  - `{"results": []}` → 校验失败（min_length）
  - 多余字段 → 失败（extra=forbid）
  - `kind="js"` → 失败

**验收**：三条测试通过

---

#### T5-2 实现 `validate_batch()` 逐条容错

```python
def validate_batch(content: dict) -> tuple[list[SuggestItem], list[dict]]:
    """返回 (合法条目, 被拒条目)。单条坏**不毁整批**。"""
```

- [ ] `results` 不是 list → 返回 `([], [{"reason":"shape"}])`
- [ ] 逐条 `model_validate`，失败记 `{"reason":"shape","index":i,"detail":msg}`
- [ ] 测试：30 条里 3 条坏 → 返回 27 好 + 3 坏

**验收**：测试通过，且明确断言"没有整批丢弃"

---

### 第二层：提示词

#### T5-3 创建 `services_ai_prompts.py`

- [ ] 新建文件
- [ ] `SYSTEM_COVERAGE`：系统提示词（含 §10.2 的全部 6 条硬约束 + trap 说明 +
  同族元素提醒 + `give_up_keys` 用法）
- [ ] `RETRY_TEMPLATE`：失败反馈模板（含 candidates 占位）
- [ ] `result_schema() -> dict`：返回 `SuggestResult.model_json_schema()`
- [ ] 测试：提示词里**必须包含**这些关键词：
  - `>>`（禁止说明）
  - `data-v-`
  - `key`
  - `give_up_keys`
  - `唯一`
- [ ] 测试：`result_schema()` 能被 `to_strict_schema` 处理

**验收**：两条测试通过

---

#### T5-3b 加「禁止翻译 / 逐字符照抄」硬约束

> **为什么必须加**（真实归档实测，不是臆测）：
>
> `4c9bc87e153fee76` 的非 SVG 元素上有 **26 个中文属性值**，其中：
>
> ```
> <div title='信创V8'>      <div title='开放平台'>    <div title='License平台'>
> <div title='服务平台'>    <div title='其他版本'>    <span title='最近访问'>
> <span title='企业空间'>   <span title='群组空间'>
> ```
>
> 前 7 个 `div` 同属 `file-name` 族，**唯一的区分依据就是中文 title**。
> 模型一旦把它翻译成 `"Xinchuang V8"`，这 7 个元素全部无法区分，
> 而这正是本功能最需要 AI 解决的场景。
>
> 另有一个 `<input placeholder='搜索    (Ctrl+F)'>`，中间是**连续 4 个空格**。
> 模型很可能压缩成 1 个，同样导致不匹配。

- [ ] 在 `SYSTEM_COVERAGE` 里加入下面这段（措辞可直接用）：

```
★ 属性值与文本必须**逐字符原样照抄** DOM 里出现的字符。

- 中文就写中文。**绝对不要翻译**成英文或其他语言。
  例如 title 是 "信创V8" 就写 title="信创V8"，不要写 "Xinchuang V8"。
- 空格、括号、标点都要原样保留。例如 placeholder 是 "搜索    (Ctrl+F)"
  （中间 4 个空格）就照抄 4 个空格，不要压缩成 1 个。
- 不要"美化"大小写，不要补全缩写，不要去掉空格。

你抄错一个字符，这条定位就会命中 0 个元素。而页面上很多元素
**唯一的区别就在这些字符上**。
```

- [ ] 同时加一条「不要编造」（与 `give_up_keys` 配套）：

```
若你找不到能唯一命中的属性，把它放进 give_up_keys。
**不要强行生成**一条你自己都不确定的 selector ——
一条错误的定位比"没给出"更有害。
```

- [ ] 测试：`SYSTEM_COVERAGE` 必须包含 `翻译`、`逐字符`、`照抄` 三个词
- [ ] 测试：`SYSTEM_COVERAGE` 必须包含 `不要强行生成`
- [ ] 测试：`SYSTEM_COVERAGE` 必须点名 `give_up_keys`

**验收**：三条测试通过

---

---

#### T5-4 提示词的 trap 说明与轮次差异

- [ ] `build_user_prompt(elements, *, turn: int, feedback: dict | None) -> str`：
  - `turn == 0`：完整 evidence JSON
  - `turn > 0`：**只含失败条目** + 上一轮 feedback
- [ ] 测试：
  - turn 0 的 prompt 含全部 30 个 key
  - turn 1 的 prompt 只含失败的 3 个 key
  - turn 1 的 prompt 含 `candidates`

**验收**：三条测试通过

---

### 第三层：evidence

#### T5-5 实现 `build_region_evidence()`

- [ ] 新建 `services_ai_evidence.py`
- [ ] 流程（**薄层，不重复投影**）：
  1. `resolve_archive_context(page_key, archive_key)` → ref
  2. `services.build_view(mode="interactive")` + `view_to_dict()`
  3. 按 `region.sel` 在 DomTree 上求子树，用 `path` 前缀过滤块内元素
  4. merge 前端传来的 `frontend_candidates` / `identity_sel`
  5. 附 `trap`（来自 M1 `compute_traps`，只带 `hits>1` 的）
- [ ] 返回 `Evidence` dataclass
- [ ] 测试：mock `build_view`，断言**它被调用且未被重写**
  （这是防"重写已有能力"的关键测试）

**验收**：测试通过，断言 `build_view` 调用次数 == 1

---

#### T5-6 接截图（复用 `services_shot` + `services_ai_vision`）

- [ ] 用 `services_shot.render(archive_key, region_id, box, manifest)` 拿 PNG
- [ ] 传给 `services_ai_vision.attach(..., frame_source=static_source(shot))`
- [ ] 渲染器不可用 → 不失败，`warnings` 里记一条
- [ ] `no_image=True` 时跳过
- [ ] 测试：mock 渲染器返回 None → 有 warning、流程继续

**验收**：测试通过

---

### 第四层：工具与编排

#### T5-7 实现 `check_selectors` 工具

- [ ] 新建 `services_ai_tools.py`
- [ ] `CHECK_SELECTORS: ToolSpec`（**只有这一个工具**）
- [ ] `make_check_selectors(tree, targets) -> Callable[[dict], dict]`：
  - 输入 `{"checks": [{"key","selector"}]}`
  - 逐条 `classify_selector` → 黑名单检查 → 语义判定
  - 返回 `{"results": [...], "passed": N}`
- [ ] 复用 M1 的 `feedback_for()`
- [ ] 测试：
  - 3 条全 hit → `passed == 3`
  - 含 multi → 返回 `candidates`
  - 含 wrong_target → 返回 `you_matched` + `target_is`
  - 含 `>>` → `invalid_syntax`

**验收**：四条测试通过

---

#### T5-8 实现 `run_tool_loop()`

```python
def run_tool_loop(batch, tree, targets, *, provider, max_turns=4) -> dict:
    """返回 {final, turns, trace, usage, unverified_keys, stop_reason}"""
```

- [ ] **四个必须点**：
  1. 每轮只把 `failed` 推进下一轮（已 hit 的**锁定**）
  2. 停止由**服务端**判（`passed == len(pending)`），不听模型自述
  3. `max_turns` 是硬闸
  4. `give_up_keys` 从 pending 移除
- [ ] 测试：
  - 2 轮全 hit → `turns==2`、`stop_reason=="all_hit"`
  - 4 轮仍失败 → `turns==4`、`stop_reason=="max_turns"`、`unverified_keys` 正确
  - 第 2 轮 prompt **不含**已通过的 key
  - `give_up_keys` 生效
  - 模型说"完成了"但校验不过 → **继续循环**（不采信）

**验收**：五条测试通过

---

#### T5-9 实现 `suggest_region()` 主流程

- [ ] 新建 `services_ai_suggest.py`
- [ ] 流程：
  1. `resolve_archive_context` → ref
  2. 建 DomTree（**一次**）
  3. 每元素 `identity_sel` → target 节点
  4. `compute_traps` → traps
  5. `build_region_evidence`
  6. 分批（30/批）→ `run_tool_loop`
  7. 逐条 `classify` → 黑名单 → 语义 → `confidence_of`
  8. `write_partition`
- [ ] 错误处理：
  - `no_source_trace` → 409
  - `region_not_found` / `region_ambiguous` → 409
  - `no_elements` → 409
- [ ] 测试：mock provider，跑通全流程
- [ ] 测试：建树只调用**一次**（断言计数器）

**验收**：两条测试通过

---

#### T5-10 分批与截断减半

- [ ] 元素 >30 时分批，批间**串行**
- [ ] 遇 `truncated` → 批量减半重试（最多 2 次：30→15→8）
- [ ] 单批失败不中断其他批
- [ ] 测试：
  - 65 元素 → 3 批
  - 第 1 批 truncated → 拆成 15+15 重试

**验收**：两条测试通过

---

#### T5-11 响应组装与失败可见

- [ ] 返回结构含：`written` / `requested` / `batches` / `turns` /
  `stop_reason` / `usage` / `items` / `rejected` / `missing` /
  `gave_up` / `unverified` / `warnings`
- [ ] **`requested` 必须给**（否则看不出丢了多少）
- [ ] `written + len(rejected) + len(gave_up) + len(unverified) == requested`
- [ ] 测试：断言这个等式

**验收**：测试通过

---

#### T5-12 实现 `routes_ai.py` 的 4 个端点

- [ ] `POST /api/ai/suggest/region`
- [ ] `GET /api/ai/suggestions`
- [ ] `DELETE /api/ai/suggestions`
- [ ] `GET /api/ai/config`
- [ ] Pydantic 请求体校验（`elements` 1..300、`key` 批内唯一、`identity_sel` ≤500）
- [ ] 错误形状：`{"error": "...", "detail": "..."}` 顶层展平
- [ ] 测试：每个端点至少一正一反

**验收**：四条端点各有正反测试

---

#### T5-13 统一 503 中间件

- [ ] `TRACEVIEW_AI_PROVIDER=none` 时，除 `/config` 外全部 503
- [ ] **用中间件**（早于 body 校验）→ 非法请求也是 503 而非 422
- [ ] 路径判定：`path == "/api/ai" or path.startswith("/api/ai/")`
  （避免 `/api/aifoo` 误判）
- [ ] 测试：
  - 关闭时 `suggest` → 503
  - 关闭时 `config` → 200
  - 关闭时**非法 body** 的 `suggest` → **503**（不是 422）

**验收**：三条测试通过，第三条是关键

---

#### T5-14 在 `app.py` 挂路由

- [ ] `app.include_router(routes_ai.router)`
- [ ] 顺序：放在既有 router 之后、oauth 之前
- [ ] 测试：`create_app()` 后路由表含 4 个 `/api/ai/*`
- [ ] 回归测试：既有 15 条路由仍在

**验收**：测试通过

---

#### T5-15 质量门禁

- [ ] `mypy` 所有新增文件 → 0 error
- [ ] `ruff check` → 0 error
- [ ] `pytest tests/ -q` → 全绿
- [ ] `pytest -q` → 560+ passed，无回归

**验收**：四条全过

---

## 🔍 复核门禁（subagent）

```
你是独立复核者。复核 M5 的全部新增文件：
- traceview/api/services_ai_contract.py（新增的两个模型）
- traceview/api/services_ai_prompts.py
- traceview/api/services_ai_evidence.py
- traceview/api/services_ai_tools.py
- traceview/api/services_ai_suggest.py
- traceview/api/routes_ai.py

必读：
- rebuild/docs/vibe/proposal.md
- rebuild/docs/vibe/high-level-design.md
- rebuild/docs/ai-locator-v3-plan.md（§6A.3 循环、§6.0 结构校验、§11 接口）

必须实际验证：
1. 多轮循环是否真的生效？写一个 mock provider：
   - 第 1 轮返回 27 好 + 3 个会 multi 的 selector
   - 第 2 轮返回 3 个好 selector
   断言 turns==2，且最终 30 条全 hit。
2. 服务端判停：mock 模型返回"我完成了"但 selector 仍不过，
   确认循环**继续**而不是停。
3. give_up_keys 生效：mock 返回 give_up_keys，确认该 key 不再进下一轮。
4. 轮数硬闸：mock 每轮都返回错误 selector，确认 4 轮后停，
   且 unverified_keys 正确。
5. 只推失败：检查第 2 轮的 prompt，确认**不包含**已通过的 key。
6. requested 等式：written + rejected + gave_up + unverified == requested。
   构造一个场景验证。
7. 503 中间件：设置 TRACEVIEW_AI_PROVIDER=none，确认
   - suggest 返回 503
   - **非法 body 的 suggest 也返回 503**（不是 422）
8. 是否重写了已有能力？grep 代码看有没有自己实现投影/切块，
   而应该复用 build_view。
9. mypy / ruff 自己跑。

返回 PASS / NEEDS_FIX / BLOCKED。
不要改代码。
```

**门禁规则**：PASS → 进 M6；NEEDS_FIX → 修复重审（最多 2 轮）。
