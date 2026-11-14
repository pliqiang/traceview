# AI 辅助定位生成 · 设计方案 v3（层级① 切块）

> **状态**：方案待评审（2026-11-14），本版只覆盖**层级① 切块**。
> **前身**：`docs/ai-locator-v2-plan.md`（四层级，已推翻并回滚，见 §0.1）。
> **本文档是层级① 的唯一设计说明**，代码注释引用本文档编号。
> **实现状态**：未开始。方案定稿前不写代码。

---

## 0. 为什么又推翻一版

### 0.1 v2 错在哪

v2 设计了 11 个提交、7481 行（生产代码 3040 行 + 测试 3042 行），
四个修复提交占 30%，最后停在半成品 WIP 上。回滚后的复盘结论：

| 问题 | 具体表现 |
|---|---|
| 目标漂移 | 声称「四层级」，实际做「整页自动化生成建议 + 异步 job + 模板 + 覆盖率指标」 |
| 范围失控 | 三层级同时开工、P1/P2/P3 一次性铺完，中途没有可验证的垂直切片 |
| 自造轮子 | 手写 435 行 XPath 求值器，并在其上连做 4 次语义修复（`[n]` 位置、根节点、`[0]`、并集引号） |
| 双向并行 | 既有的 `services_ai_provider` / `services_ai_vision` / `services_ai_contract` 一个都没接上，另起一套 |
| 假绿测试 | 测试与实现 1:1 同步写，断言的是实现自己的行为，仍漏掉 4 个 blocker |

**v3 的应对**：只做一个层级、一个入口、一条垂直切片；先跑通链路，再谈增强。

### 0.2 v3 的范围边界

| 做 | 不做（本版） |
|---|---|
| 层级① 切块：批量生成候选 | 层级② 整页 |
| 草稿态（采集后未保存） | 层级③ 单元素 |
| **真多轮 tool 循环**（`chat_with_tools`，上限 4 轮） | 异步 job / 进度条 |
| **事前陷阱预计算**（6 类模式） | 相似组模板 |
| 每个元素一条 CSS/XPath 定位 | 覆盖率指标 |
| 服务端硬校验（先验后分） | AI 自评分、多模型投票 |
| 可信度复用前端规则 | 流式输出（SSE） |
| 批量循环（30 个/批） | 逐元素循环 |
| 单工具 `check_selectors` | 多工具编排 |
| `give_up_keys` 主动放弃 | 多 agent 协作 |

### 0.3 从 v2 里保留的实测结论

以下结论经真实归档验证，**v3 直接继承，不重复验证**：

| 结论 | 数据 | 落地位置 |
|---|---|---|
| `build_view` 已有元素投影 | `i/tag/depth/sel/text/attrs/parent_i/nth/path` | §4.1 |
| 单快照内 `identity_sel` 唯一 | 208/208，0 重复 | §5.1 |
| 跨快照 `element_sig` 不稳 | 63.6% | §5.2（按快照分区） |
| 磁盘 `page.html` 6.8 MB | 实测 | §4.2（不发给模型） |
| 归档截图能力现成 | `services_shot.render` | §4.4 |
| 图片注入已解耦 | `frame_source` 回调 | §4.4 |

---

## 1. 目标

> 用户在切块页面点击采集，得到一批**草稿**元素；点「AI 生成」后，
> 后端把这一批元素（含身份 selector、前端候选、块结构、块截图）发给模型，
> 要求每个元素各回一条定位；后端用 lxml 逐条硬校验、算可信度，
> 存进 `ai_suggestions.json`；前端把 AI 那条作为**额外候选**混排展示，
> 带 AI 徽章。

### 1.1 用户原话（需求来源）

> 1. 我希望将切块页面的 截图 / 页面html / 前端点击采集后的定位列表 /
>    定位列表中每个元素的 身份 selector / 前端生成的推荐定位 一起发送给 ai，
>    让 ai 生成一个定位，获取返回内容后保存为一个非正式保存的层级……
>    前端展示时将该定位和现有逻辑的定位一起展示在 点击列表页面的定位详情中，
>    然后按照其他定位的展示逻辑一样，展示可信度，只是该定位多了一个 ai 的标识
>
> 2. 这些功能都是前端已经实现的，所以 ai 的帮助只是生成一个可行度较高定位候选
>
> 3. **ai 增加多轮对话**：如何让 ai 生成的定位在对话阶段就进行验证步骤？
>
> 4. 要的是**真正的多轮（tool use 循环）**

### 1.2 一句话概括 AI 的角色

**AI 是一个带自我纠错能力的候选生成器**：不接管流程、不改状态、不自动落库，
但**在对话内可以反复验证并修正自己的输出**。

跑通链路优先。后续可以让 AI 自主判断哪个候选好、是否需要自己编写，
**但本版不做**（本版只做「生成 → 验证 → 反馈 → 修改」这个闭环）。

---

## 2. 前提（已实测，非推测）

本方案所有技术选择都基于以下验证结果。**这些是真数据，不是文档转述。**

| 事实 | 验证结果 | 影响 |
|---|---|---|
| **lxml 5.4.0 已在环境** | `lxml 5.4.0`、`cssselect yes` | XPath 与 CSS 都用这一个引擎 |
| lxml 解析 6.8 MB DOM | **0.04s** | 一次请求内建树可接受 |
| lxml 单次求值 | **< 1ms** | 逐条校验零成本 |
| lxml CSS 与现有 `dom_match` 一致 | 6 条 selector 逐一对比**全等** | 不需要维护两套判定 |
| lxml XPath 能力 | `@attr` / `contains()` / `normalize-space()` / `[n]` / 并集 `\|` 全部可用 | 不需要手写求值器（v2 的 435 行可以完全不要） |
| `data-v-*` 泛滥 | **37 种**，覆盖 **462/2529 = 18%** 元素 | 必须模式化黑名单 |
| `data-v-*` 命中数 | `div[data-v-2e98c9ce]` → **110 命中** | 这类 attr 必然 multi，必判死 |
| 草稿态数据齐全 | `StagedLocator` 有 `selector`/`locator`/`locator_candidates`/`tag`/`text`/`local_box` | 不需要等落盘 |
| `build_view` 的 `sel` 65% 带 `>> nth=` | 130/199 | **Playwright 语法，CSS 求值器不认** |
| `>> nth=` 求值结果 | `UNSUPPORTED` | 必须禁止 AI 输出 |
| `page.html` 体积 | **6.8 MB** | 不发给模型 |
| 模型客户端现成 | `services_ai_provider.chat(system, user, schema, timeout)` | 不引入 langchain |
| 图片注入现成 | `services_ai_vision.attach(frame_source=...)` | 复用 |
| 归档截图现成 | `services_shot.render(archive_key, region_id, box, manifest)` | 复用 |
| **provider 无截断检测** | `finish_reason` / `stop_reason` 在 514 行里**出现 0 次** | **必须补**，见 §6.0 |
| **截断被误判为不可重试** | 截断的 JSON 缺末尾 `}` → `_parse_json_object` 报「没有 JSON 对象」→ `error_kind=schema` | 截断本可重试（减批量），必须与 `schema` 分开 |
| **空 `results` 能静默通过** | `{"results": []}` 解析成功；pydantic 不设 `min_length` 就通过 | 必须加必达校验，见 §6.0 第 4 层 |
| provider 只抠 JSON 不校验形状 | `_parse_json_object` 注释明写「不校验形状 —— 那是 pydantic 的职责」 | 结构校验必须由业务层补齐 |

### 2.1 关于框架选择（明确不用 langchain / langgraph）

#### 2.1.1 基本理由

| 理由 | 说明 |
|---|---|
| 未安装 | `langchain` / `langgraph` / `langchain-core` 都**不在环境里** |
| 现有 provider 是纯 httpx | 514 行，`openai` / `anthropic` SDK **一次都没用** |
| 已有能力覆盖 langchain 核心价值 | 双协议、`to_strict_schema`（OpenAI strict 的两条硬前置）、错误五分类、key 脱敏、usage 分项 |
| 流程是一条直线 | 取 DOM → 建树 → 组装 → 调模型 → 校验 → 重试一次 → 落盘。**无环、无状态、无中断恢复** |
| langgraph 的价值点全用不上 | 它的价值在有环、可中断、多 agent 的图上 |

#### 2.1.2 加入「真多轮 tool 循环」后重新评估

用户最终要求**真正的 tool use 循环**，这一条**推翻了「流程是直线」这个理由**。
重新评估的结论仍是「不用框架」，但理由换了：**这个循环需要的是协议适配器，
不是编排引擎。**

| 事实 | 数据 |
|---|---|
| 两条协议 tool 报文**完全不同** | 5 处差异（工具声明 / 强制首轮 / 助手轮 / 回灌 / 终止信号） |
| langgraph 会替你做适配吗 | **不会**。它有自己的 ChatModel 封装，你仍要写 adapter |
| 本地计算是不是瓶颈 | **不是**。建树 37.5ms、单次求值 0.159ms（复用省 **237 倍**） |
| 5 轮循环本地开销 | 复用树 **38.3ms** vs 不复用 187.6ms |
| 真正的成本 | **每多一轮 = 多一次模型调用（10–120s）**，与框架无关 |

**框架既不加速本地计算，也不减少模型调用次数。**

| 框架能力 | 本方案是否需要 |
|---|---|
| 有环图（循环 + 条件边） | ❌ 需要循环，但循环由我们自己写 `run_tool_loop` 更可控（4 轮硬闸 + 服务端判定停止） |
| 持久化状态 / 断点恢复 | ❌ 一次请求内跑完 4 轮 |
| 人工中断（human-in-the-loop） | ❌ 不需要 |
| 多 agent 协作 | ❌ 不需要 |
| 流式事件 | ❌ 不需要 |
| 统一 LLM 接口 | ❌ 已有 `Provider` 协议（一个方法） |
| 工具循环实现 | ❌ 本版**新增** `chat_with_tools()`，两个实现共 30–80 行，比框架 adapter 更短 |
| 结构化输出 | ❌ 已有 `to_strict_schema` + 双协议 |
| Memory | ❌ 不需要（循环内 messages 由我们自己持有） |
| Retriever / RAG | ❌ 不做 |

**一句话：框架既不省本地计算，也不省模型调用；它省的是「编排复杂度」，
而这个循环的编排只有 20 行。**

#### 2.1.3 什么情况下结论会变

| 需求 | 直接写 | 框架收益 |
|---|---|---|
| 探测 6 类朴素写法 | 2 层 for | **0** |
| 生成 → 校验 → 反馈 → 再生成（**现在要做**） | 1 个 `for turn in range(4)` + 服务端判定 | **低**（20 行） |
| 多个 AI 并行分析不同块 | `ThreadPoolExecutor` 10 行 | 低 |
| 需要状态持久化、断点恢复 | 得自己写 | **高** |
| 需要多个 agent 互相审查 | 得自己写协议 | **高** |
| 需要流式输出 + 前端实时渲染 | 得自己写 SSE | **中** |

**只有右侧后三行才真正需要框架。** 本版都不在那里。

#### 2.1.4 将来真要接框架的方式

写一个 `LangChainProvider` 实现 `ToolProvider` 协议
（`chat_with_tools(system, user, tools, run_tool, max_turns, timeout) -> ToolChatResult`），
业务层完全不动。**适配器 ~30 行，现在不预先引入。**

---

## 3. 两条 selector 的职责（关键认知）

这是 v2 最容易搞混的地方，v3 必须说清。

| | 落盘 `selector`（身份） | `build_view` 的 `sel` / AI 输出 |
|---|---|---|
| 生成方 | 前端 `stableSelector()`（`lib/regions.ts:40`） | 后端 `project._build_sel()` + `uniquify()` / 模型 |
| 算法 | `#id` → `tag.class1.class2` → 逐级补 `:nth-of-type()` 到唯一 | 稳定标识优先（id → data-auto → name → role+title → class） |
| 作用 | **认出「是这一个元素」**：跨快照配对、框↔行对照 | **能拿去别处用的定位** |
| 例子 | `div:nth-of-type(2) > div:nth-of-type(1) > ...` | `div[title="V11"]` |
| 能否互换 | ❌ 只能用 nth 链保证唯一 | ✅ 与 AI 输出同类 |

**结论**：

1. **两者不是同一件事，也不是同一个东西的两种写法**——不会互相冲突。
2. `build_view` 的 `sel` **不参与**跨快照身份识别，它和 AI 输出同属「候选定位」。
3. AI 返回的那条属于**候选**那一类，不是身份 selector。
4. **后端不能靠 selector 反查「是哪个元素」**——实测 `target.resolve()` 用身份
   selector 只得到 `found=True, i=None, layer=css_dom`，对不回元素下标。
   所以请求里必须由前端带 `key`。

---

## 4. 数据流

### 4.1 复用清单（一行新代码都不写）

```
manifest.source_trace_id / source_frame_id / source_seq / source_phase   ← 归档反查
  → services.resolve_ref(...)                                            ← 快照定位
  → services.load_snapshot(...)                                          ← 展开 DOM（node-array）
  → services.build_view(mode="interactive")                              ← 元素投影
  → serializers.view_to_dict()                                           ← 字典化
  → services_shot.render(...)                                            ← 块截图（PNG bytes）
  → services_ai_vision.attach(frame_source=static_source(shot))          ← 附图
  → services_ai_provider.create_provider(config).chat(...)               ← 调模型
```

### 4.2 不做什么

| 不做 | 理由 |
|---|---|
| 读磁盘 `page.html`（6.8 MB） | `build_view` 从冻结 DOM 直接投影，与 `page.html` 无关 |
| 降级到 `lite` mode 凑预算 | 丢 `attrs`/`path` 后 selector 无从生成，只能截条数 |
| 手写 XPath 求值器 | lxml 已有，v2 的 435 行 + 4 次语义修复完全不需要 |
| 新写元素投影 | `build_view` + `view_to_dict` 现成 |

### 4.3 处理链

```
┌─ 1. 归档 → 快照 ref
│    manifest.source_trace_id + source_frame_id + source_seq + source_phase
│    → resolve_ref() → load_snapshot() → node-array
│
├─ 2. node-array → lxml 树（一次，0.04s）
│    node-array → HTML 字符串 → LH.fromstring()
│    ★ 跳过 __playwright* 属性
│    ★ 本次请求内共用一棵树
│
├─ 3. 求目标节点（每个元素）
│    cssselect(identity_sel) → 必须恰好 1 个
│    ★ 记住 lxml element 对象引用 —— 后续校验的黄金基准
│
├─ 4. 组装 evidence
│    块结构：build_view 的子树（按 region.sel 求子树，path 前缀过滤）
│    每元素：key / identity_sel / tag / text / attrs / path
│             / 兄弟数量 / frontend_candidates
│    块截图：services_shot.render → vision.attach
│
├─ 5. 分批调模型（30 个/批，串行）
│
├─ 6. 逐条校验（§6）
├─ 7. 算可信度（§7）
└─ 8. 落盘 ai_suggestions.json（§8）
```

### 4.4 node-array → HTML 的还原规则

`load_snapshot()` 返回的是 Playwright 的 node-array（`[tag, attrs, ...children]`，
文本节点是裸字符串）。转成 lxml 需要一条确定性规则：

```python
def esc(v: str) -> str:
    return (str(v).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))

def to_html(node) -> str:
    if isinstance(node, str):
        return node                                    # 文本节点原样
    if not isinstance(node, list) or not node or not isinstance(node[0], str):
        return ""
    tag = node[0]
    attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
    parts = [tag]
    for k, v in attrs.items():
        if str(k).startswith("__playwright"):           # 内部标记不进 DOM
            continue
        parts.append(f'{k}="{esc(v)}"' if v != "" else str(k))
    inner = "".join(to_html(c) for c in node[2:])
    return f'<{" ".join(parts)}>{inner}</{node[0]}>'
```

**实测**：6.8 MB、2529 节点，构建耗时 **0.04s**。

---

## 5. 数据结构

### 5.1 请求契约

```http
POST /api/ai/suggest/region
Content-Type: application/json
```

```json
{
  "page_key": "p56cbaf7efe9fccd",
  "archive_key": "4c9bc87e153fee76",
  "region_id": "r-mw80pora",
  "no_image": false,
  "elements": [
    {
      "key": "e1",
      "identity_sel": "div:nth-of-type(2) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(2)",
      "tag": "div",
      "text": "V11",
      "frontend_candidates": [
        {"selector": "div[title=\"V11\"]", "confidence": 80, "basis": "attribute"},
        {"selector": "div.file-name", "confidence": 70, "basis": "class"}
      ]
    }
  ]
}
```

| 字段 | 必填 | 来源 | 用途 |
|---|---|---|---|
| `key` | 是 | 前端生成（`e1`/`e2`…） | **唯一对号键** |
| `identity_sel` | 是 | `StagedLocator.selector` | 后端求目标节点，作为校验基准 |
| `tag` / `text` | 否 | `StagedLocator` | 模型判断上下文 |
| `frontend_candidates` | 否 | `StagedLocator.locator_candidates` | 参考（模型可不同意） |
| `no_image` | 否 | 前端开关 | 关闭块截图 |

**校验**

- `elements` 长度 1..300
- `key` 批内唯一
- `identity_sel` ≤ 500 字符
- `frontend_candidates` 每条 ≤ 500 字符，最多 8 条

**为什么要前端发 `identity_sel`**：`build_view` 的 `sel` 与前端 `stableSelector()`
算法不同、字符串不相等，且 `target.resolve()` 对不不回元素下标。前端那批草稿
只有前端知道。

### 5.2 响应契约

```json
{
  "written": 27,
  "requested": 30,
  "batches": 1,
  "turns": 2,
  "stop_reason": "all_hit",
  "usage": {"input_tokens": 18240, "output_tokens": 3210},
  "items": [
    {
      "key": "e1",
      "selector": "div[title=\"V11\"]",
      "kind": "css",
      "confidence": 80,
      "ai_why": "title 与文本一致，比 class 更稳定",
      "verified": {"evaluated": true, "status": "hit", "hits": 1, "same_target": true}
    }
  ],
  "rejected": [
    {"key": "e3", "reason": "multi", "hits": 11, "selector": "div.file-name"},
    {"key": "e7", "reason": "invalid_syntax", "selector": "div >> nth=2"}
  ],
  "missing": [],
  "gave_up": ["e11"],
  "unverified": ["e19"],
  "warnings": ["块截图不可用（渲染器未就绪），本次未附图"]
}
```

**多轮相关字段（本版新增）：**

| 字段 | 含义 |
|---|---|
| `turns` | 实际用了几轮（1–4） |
| `stop_reason` | `all_hit` / `max_turns` / `error` |
| `usage` | **累计** token（所有轮次相加） |
| `gave_up` | 模型主动放弃的 key（见 `give_up_keys`） |
| `unverified` | 4 轮后仍未通过的 key，**已落盘**但标灰 |
| `requested` | 请求里总共几个元素（与 `written` 对照才能看出丢了多少） |

**示例的读法**：请求 30 个，2 轮后 27 个 `hit` 落盘；
3 条进 `rejected`（`multi` / `invalid_syntax`）；
1 个 `gave_up`（模型主动放弃）；1 个 `unverified`（轮数用尽）。
合计 30 = 27 + 2 + 1。

### 5.3 `verified.status` 六态

| status | 条件 | 落盘 |
|---|---|---|
| `hit` | 命中 1 个 **且** 就是目标节点 | ✅ |
| `multi` | 命中 > 1 | ✅（标黄） |
| `wrong_target` | 命中 1 个但不是目标节点 | ❌ → `rejected` |
| `miss` | 命中 0 | ❌ → `rejected` |
| `invalid_syntax` | 既非合法 CSS 也非合法 XPath | ❌ → `rejected` |
| `unverified` | **轮数用尽**仍未通过校验 | ✅（标灰，诚实说明） |

> 注意 `unverified` 的定义已随多轮方案更新：不再是「重试后仍未通过」，
> 而是「4 轮用尽仍未通过」。

### 5.4 落盘结构

`pages/{page_key}/ai_suggestions.json`

```json
{
  "page_key": "p56cbaf7efe9fccd",
  "suggestions_version": "ai-suggestions/1",
  "revision": 3,
  "saved_at": "2026-11-14T12:00:00Z",
  "by_archive": {
    "4c9bc87e153fee76": {
      "analyzed_at": "2026-11-14T12:00:00Z",
      "model": "claude-sonnet-4-20250514",
      "region_id": "r-mw80pora",
      "turns": 2,
      "stop_reason": "all_hit",
      "usage": {"input_tokens": 18240, "output_tokens": 3210},
      "trace": [
        {"turn": 0, "proposed": 30, "passed": 27},
        {"turn": 1, "proposed": 3, "passed": 3}
      ],
      "items": [
        {
          "key": "e1",
          "identity_sel": "div:nth-of-type(2) > ...",
          "selector": "div[title=\"V11\"]",
          "kind": "css",
          "confidence": 80,
          "ai_why": "title 与文本一致，比 class 更稳定",
          "verified": {"evaluated": true, "status": "hit", "hits": 1, "same_target": true},
          "level": "region",
          "turns_used": 1,
          "created_at": "2026-11-14T12:00:00Z"
        }
      ]
    }
  }
}
```

- **按 `archive_key` 分区**：跨快照不复用（v2 实测 63.6% 匹配率，不够格）
- **原子写**：tmp + `os.replace` + `page_lock`，与 `locators.json` 同构
- **不做失效清理**：用户明确「保留就行」。保留 `identity_sel` 备将来过滤
- **成本可查**：分区级 `turns` / `usage` / `trace` + 条目级 `turns_used`
  —— 账单异常时能定位到具体归档、具体元素（§6A.3.5）

---

## 6. 校验

本章分两部分，**顺序不能颠倒**：

- **§6.0 返回结构的强制校验** —— 先保证「拿到的是一份形状正确的数据」
- **§6.1–6.4 selector 语义校验** —— 再保证「里面的 selector 真的指向目标」

§6.0 是 v3 补齐的缺口：原设计只校验了 selector 语义，没有防线对付
截断、空返回、单条形状错、key 抄错这些**结构性失败**。

---

### 6.0 返回结构的强制校验（四层）

#### 6.0.1 为什么必须有这一层

现有 provider 的能力边界（实测）：

| 环节 | 现状 | 后果 |
|---|---|---|
| 抠 JSON | `_parse_json_object()`：去围栏 → 找首 `{` 到末 `}` → `json.loads` | 只判「能否解析」，注释明写**不校验形状** |
| 截断检测 | `finish_reason` / `stop_reason` 在 514 行 provider 里**出现 0 次** | 到达 `max_tokens` 时无从得知 |
| 错误分类 | `ERROR_KINDS = {auth, rate, upstream, schema, network, bad_request}` | **`schema` 不可重试**，而截断本可重试 |
| 结构校验 | `services_ai_contract` 只有 `Proposal` / `Member` | 没有 `results[]` 的结构模型 |

**实测复现**：把模型输出按 `max_tokens` 截断（末尾 `}` 消失）：

```
输入: {"results": [{"key": "e1", "selector": "div[title=\"V11\"]", "kind": "css", "why": "tit
start: 0  end: -1
-> 报错：模型输出里没有 JSON 对象
```

后果链：`_parse_json_object` 返回 `None` → `_err("schema", ...)` →
**整批 30 个元素的候选全部丢弃，且不重试**。

**另一个实测**：

```
输入: {"results": []}
-> 解析成功，results 为空
```

不设 `min_length` 时，模型**什么都没返回也会被当成成功**。这是最危险的
静默失败——与 v2「假绿测试」同源。

#### 6.0.2 第 0 层：传输层截断检测（**需改 provider**）

`services_ai_provider.py` 目前完全不看结束原因。必须补：

```python
# ClaudeProvider.chat()，解析出 data 之后
stop_reason = str(data.get("stop_reason") or "")
if stop_reason == "max_tokens":
    return _err("truncated", "输出被 max_tokens 截断", raw=raw, secrets=secrets, usage=usage)

# ChatGptProvider.chat()，解析出 data 之后
finish = str(((data.get("choices") or [{}])[0] or {}).get("finish_reason") or "")
if finish == "length":
    return _err("truncated", "输出被 max_tokens 截断", raw=raw, secrets=secrets, usage=usage)
```

`ERROR_KINDS` 增加 `truncated`，并给它独立语义：

| error_kind | 可重试 | 重试方式 | 说明 |
|---|---|---|---|
| `truncated` | ✅ | **批量减半重试**（30 → 15） | 输出太长被切，不是格式错 |
| `schema` | ✅ 1 次 | 原样重发 + 附错误说明 | 模型没按形状返回 |

**为什么必须分开**：`schema` 与 `truncated` 的重试策略相反。
对截断原样重发必然再截断一次，白白烧钱；对 schema 错减少批量则没有帮助。

#### 6.0.3 第 1 层：JSON 可解析（改造判定）

`_parse_json_object()` 的错误信息现在混在一起，要按原因分开：

| 情况 | 现状 | 应为 |
|---|---|---|
| 末尾 `}` 缺失 / 括号不配对 | 「模型输出里没有 JSON 对象」 | `truncated`（多半是被截断） |
| 语法错误（`JSONDecodeError`） | 「JSON 解析失败：{exc}」 | `schema` |
| 解析出来不是 dict | 「模型输出不是 JSON 对象」 | `schema` |
| 空内容 | 「模型返回空内容」 | `schema` |

有第 0 层兜底后，本层是**双保险**：如果某些中转站不返回 `finish_reason`，
仍能从「JSON 不完整」推出截断。

#### 6.0.4 第 2 层：结构校验（pydantic，**逐条容错**）

```python
class SuggestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")   # 多字段 = 模型没按 schema 返回

    key: str = Field(min_length=1, max_length=64)
    selector: str = Field(min_length=1, max_length=MAX_SELECTOR)
    kind: Literal["css", "xpath"]
    why: str = Field(default="", max_length=MAX_WHY)


class SuggestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # ★ min_length=1：挡住 {"results": []} 静默成功（§6.0.1 实测）
    results: list[SuggestItem] = Field(min_length=1, max_length=64)
```

**关键：逐条校验，不是整批校验。**

```python
def validate_batch(content: dict) -> tuple[list[SuggestItem], list[dict]]:
    """返回 (合法条目, 被拒条目)。单条坏**不毁整批**。"""
    raw_items = content.get("results")
    if not isinstance(raw_items, list):
        return [], [{"reason": "shape", "detail": "results 不是数组"}]

    ok: list[SuggestItem] = []
    bad: list[dict] = []
    for idx, it in enumerate(raw_items):
        try:
            ok.append(SuggestItem.model_validate(it))
        except ValidationError as exc:
            first = (exc.errors() or [{}])[0]
            bad.append({"reason": "shape", "index": idx,
                        "detail": str(first.get("msg") or "")})
    return ok, bad
```

**为什么逐条**：30 条里 3 条形状坏，应保住 27 条并把 3 条送进重试队列，
而不是整批丢弃。整批校验是 v2 的失败模式（一个坏条毁一批）。

`extra="forbid"` 不是可选项：模型多返一个字段说明它没读 schema，
这种输出不应进业务层。

#### 6.0.5 第 3 层：业务一致性（pydantic 管不了，必须手写）

结构对 ≠ 语义对。以下检查必须自己写：

| 检查 | 失败处理 | 理由 |
|---|---|---|
| `key` 不在请求里出现过 | 整条丢弃 | 模型抄错 = 不猜它想指哪个 |
| 同一 `key` 返回多次 | 保留第一条，其余丢弃 | 后写的可能是错的 |
| 请求 30 个，只返回 27 条 | 缺的 3 个标 `missing`，进重试 | 静默漏条 = 用户以为覆盖了 |
| 返回了请求里不存在的 `key` | 整条丢弃 | 无效输出 |
| `kind` 声明与实际不符 | **以服务端独立判定为准** | §6.1 已经能自己判，不信模型声明 |
| `selector` 命中黑名单 attr | 判废（§8） | 见 §8.2 |

```python
def reconcile(items: list[SuggestItem], requested: set[str]
              ) -> tuple[list[SuggestItem], list[dict]]:
    ok, dropped = [], []
    seen: set[str] = set()
    for it in items:
        if it.key not in requested:
            dropped.append({"key": it.key, "reason": "unknown_key"}); continue
        if it.key in seen:
            dropped.append({"key": it.key, "reason": "duplicate_key"}); continue
        seen.add(it.key)
        ok.append(it)
    missing = sorted(requested - seen)
    return ok, dropped + [{"key": k, "reason": "missing"} for k in missing]
```

#### 6.0.6 第 4 层：必达校验（防静默成功）

```python
if not items and not rejected:
    raise SuggestError("empty_result",
                       "模型没有返回任何可用结果", status=422)
```

用途：即使 `min_length=1` 被绕过（例如中转站把空数组改写成缺字段），
这一层仍能拦住「什么都没生成却报告成功」。

#### 6.0.7 重试策略按错误类型分流

| error_kind / 状态 | 可重试 | 重试方式 |
|---|---|---|
| `truncated` | ✅ | **批量减半**（30 → 15 → 8） |
| `schema` | ✅ 1 次 | 原样重发 + 附错误说明 |
| `empty_result` | ✅ 1 次 | 原样重发 + 强调「每个 key 都必须返回」 |
| `shape`（单条） | ✅ 1 次 | 只重生成坏的那几条 |
| `unknown_key` / `duplicate_key` | ✅ 1 次 | 同上，只重生成 |
| `missing` | ✅ 1 次 | 只请求缺的 key |
| `auth` | ❌ | 立即报错，让用户改配置 |
| `bad_request` | ❌ | 立即报错（重试不会成功） |
| `rate` | ✅ | 等待后重试 |
| `network` / `upstream` | ✅ | 原样重试 |

**上限**：单批最多重试 **1 次**；`truncated` 的减半最多 **2 次**（30→15→8）。
仍失败 → 该批标 `unverified` 落盘，响应里如实报。

#### 6.0.8 响应里必须暴露结构失败

不能只报「成功 written=27」，还要说清丢了什么：

```json
{
  "written": 27,
  "requested": 30,
  "rejected": [
    {"key": "e3", "reason": "multi", "hits": 11, "selector": "div.file-name"},
    {"key": "e7", "reason": "invalid_syntax", "selector": "div >> nth=2"}
  ],
  "missing": ["e12", "e19", "e26"],
  "structure_errors": [
    {"index": 4, "reason": "shape", "detail": "kind: Input should be 'css' or 'xpath'"}
  ],
  "warnings": ["第 2 批输出被截断，已减半重试成功"]
}
```

**`requested` 必须给**：只有 `written` 的话，用户无法区分
「30 个全生成了 27 个可用」和「我只发了 27 个」。

---

### 6.1 第 1 层：selector 语法分类

```python
def classify_selector(tree, s: str) -> tuple[str, list | None]:
    """返回 (kind, hits)。kind ∈ {css, xpath, invalid}。"""
    if ">>" in s:
        return ("invalid", None)            # Playwright 链语法，不是 CSS 也不是 XPath
    t = s.strip()
    if t.startswith("//") or t.startswith("(/"):
        try:
            return ("xpath", tree.xpath(t))
        except Exception:
            return ("invalid", None)
    try:
        return ("css", tree.cssselect(t))
    except Exception:
        return ("invalid", None)
```

**明确拒绝 `>>`**：实测 `>> nth=` 是 Playwright 专有语法；
`build_view` 的 `sel` 有 65% 带它，但那是**我们内部格式**，不是可对外复用的定位。

### 6.2 第 2 层：语义判定

```python
target = target_of[el["key"]]              # 步骤 3 记住的 lxml element
kind, hits = classify_selector(tree, sel)

if kind == "invalid":       status = "invalid_syntax"
elif len(hits) == 0:        status = "miss"
elif len(hits) > 1:         status = "multi"
elif hits[0] is target:     status = "hit"
else:                       status = "wrong_target"
```

**用对象引用比较（`is`），不是字符串。** 实测：`div[title="V11"]` 命中的
element 与身份 selector 命中的是**同一个对象**（`same=True`）。

**必须共用一份节点/树**：`lxml` 每次 `fromstring` 会产生新对象，跨树比较永远失败。
一次请求只建一次树。

### 6.3 第 3 层：重新生成（selector 语义失败）

`§6.0` 处理结构性失败，本节处理**语义性**失败（selector 对但没用）。
失败的条目**只重生成失败的那几条**：

```
以下 3 条不合要求，请重新生成（只回这 3 条）：
- e3: 命中 11 个元素，必须唯一命中
- e7: 语法错误，不接受 ">>" 链语法，请用标准 CSS 或 XPath 1.0
- e11: 命中了错误的元素
```

**最多重试 1 次**。仍失败 → `unverified` 落盘，前端标灰并说明「未校验」。

**两类失败的重试是叠加的，不是二选一**：一批可能既有结构坏条（`§6.0.4`）
又有语义坏条（本节），合并成一次重试请求，只重生成并集。

### 6.4 为什么顺序是「先验后分」

前端 `confidenceOf()` 是**纯字符串规则**：它把 `div.file-name` 判为 `class` 型
70 分，但实测 `div.file-name` **命中 11 个**。

现有候选能保证不误报，靠的是 `locatorCandidates()` 在生成时用
`querySelectorAll` 验过唯一性（`lib/locator.ts:273`），**不是**分数算得准。

所以 AI 候选必须：**先过唯一性校验，再谈分数**。两者都返回给前端
（`confidence` + `verified.hits`），让「写法质量」与「事实」都可见。

### 6.5 完整校验顺序（一张图）

顺序不能乱，前一层不过就不进下一层：

```
模型返回
  │
  ├─ 0. finish_reason / stop_reason == max_tokens?  ──是──> truncated，减半重试
  │
  ├─ 1. JSON 可解析？                              ──否──> schema，重试 1 次
  │
  ├─ 2. 逐条 pydantic（extra=forbid）              ──坏条──> shape，只重生成坏条
  │      results 必须非空（min_length=1）
  │
  ├─ 3. 业务一致性：key 存在 / 不重复 / 不漏条      ──否──> unknown_key / missing
  │      kind 以服务端独立判定为准，不信声明
  │
  ├─ 4. 必达：结果为空？                           ──是──> empty_result，重试 1 次
  │
  ├─ 5. selector 语法分类（§6.1）                  ──否──> invalid_syntax
  │
  ├─ 6. selector 黑名单（§8）                      ──命中──> 判废
  │
  ├─ 7. selector 语义判定（§6.2，lxml 对象比较）    ──否──> miss/multi/wrong_target
  │
  └─ 8. 算可信度（§7，先验后分）
```

**每一步都要能回答「失败时怎么办」**，否则就是不合格的校验。

---

## 6A. 校验时机：预计算陷阱 + 真多轮 tool 循环

> **本节定位**：selector 校验「在什么时候做」的完整设计。
> 三层递进：**事前预警**（§6A.2）→ **轮内校验**（§6A.3）→ **轮间反馈**（§6A.4）。

### 6A.1 现有能力边界（实测）

`services_ai_provider.Provider` 协议：

```python
class Provider(Protocol):
    """只暴露 chat()，不暴露工具循环（D5）。"""
    def chat(self, *, system: str, user: str | list, schema: dict, timeout: float) -> ChatResult: ...
```

| 能力 | 现状 |
|---|---|
| 每次调用独立无状态 | ✅ 无 `messages[]` 历史 |
| 工具循环 | ❌ 不提供（注释写「D5」） |
| 回灌上一轮原文 | ❌ `ChatResult` 无 `raw_messages` |
| Claude 侧工具调用 | 强制 `tool_choice={"type":"tool","name":"propose_locator"}`，**一次性** |
| ChatGPT 侧 | 走 `response_format: json_schema`，**根本不支持工具循环** |

**两条协议的 tool 循环报文形状完全不同**（实测现有 `_body()`）：

| | Claude `/v1/messages` | OpenAI `/v1/chat/completions` |
|---|---|---|
| 工具声明 | `tools[].input_schema` | `tools[].function.parameters` |
| 首轮策略 | **不发** `tool_choice`（缺省即 auto） | 发 `tool_choice: "auto"` |
| 助手轮 | `content: [{type:"tool_use", id, name, input}]` | `tool_calls: [{id, function:{name, arguments}}]` |
| 回灌 | `{role:"user", content:[{type:"tool_result", tool_use_id, content, is_error}]}` | `{role:"tool", tool_call_id, content}` |
| 终止信号 | content 里没有 `tool_use` block | `finish_reason: "stop"` |

**★ 为什么两侧都「不强制」而非强制首轮（M4 实现后补记）**

强制 `tool_choice: {"type":"tool", "name":...}` 会让模型**在那一轮必须调用工具**。
如果每轮都强制，模型就**永远无法主动停止** —— 它只能在每轮都回 `tool_use`，
循环只能靠 `max_turns` 硬闸结束，每批**必然跑满 4 轮**，成本 4 倍。

不强制时，模型可以在认为结果够好时直接给出最终结构化结果，循环提前结束。
实测（M4 测试）：不强制时多数批次 1–2 轮就 `all_hit`。

**结论：两侧都不强制。** Claude 不发该字段（缺省 auto），OpenAI 发 `"auto"`。
这与 `chat()` 里的强制用法不冲突 —— `chat()` 那次是**一次性抠 JSON**，
强制反而更稳；循环里是**要它自己判断何时停**，强制就成了反效果。

**结论：要做真多轮，必须新增 `chat_with_tools()`，且必须为两条协议各写一份报文适配。**
这不改变现有 `chat()` 的任何行为 —— 老调用方零影响。

### 6A.2 事前：预计算陷阱（实测数据）

后端在**调模型之前**就算出哪些元素会被朴素写法误导，写进 evidence。

#### 6A.2.1 探测哪些模式

**不能只测 `tag.class`。** 实测发现 `:nth-of-type` 才是最大盲区：

| 模式 | 撞车元素数（60 个样本） | 说明 |
|---|---|---|
| `:nth-of-type(n)` | **32** | **最大盲区**，只测 class 会漏掉一半以上 |
| `tag.class` | 23 | 最常见的朴素写法 |
| `.class` | 23 | 与上一项高度重合 |
| `tag[attr="v"]` | 2 | 属性值重复时撞车 |
| `tag.class1.class2` | 1 | 双 class 仍可能撞车 |
| `attr[role]` | 1 | role 天生不唯一 |

**剔除裸 `tag`**：它对任何元素都命中多个（实测 60/60），
报出来是噪音不是信息 —— 模型本来就不会只写 `div`。

#### 6A.2.2 成本实测

```
60 个元素 × 6 类有意义模式: 78.72ms (best of 5)
有陷阱的元素: 46/60
总 selector 求值次数: 138（平均每元素 2.3 个模式）
单次求值: 0.570ms

对比一次 LLM 调用 10-120s：占比 0.07% ~ 0.79%
```

**全页规模**：470 个元素 × 6 类 ≈ 19ms。

#### 6A.2.3 算法

```python
def patterns_of(el) -> list[tuple[str, str]]:
    """该元素「模型真会写、且撞车有信息量」的朴素写法。"""
    tag = el.tag
    cls = [c for c in (el.get("class") or "").split() if c]
    out: list[tuple[str, str]] = []
    if cls:
        out.append(("tag.class", f"{tag}.{cls[0]}"))
        out.append(("class", f".{cls[0]}"))
        if len(cls) > 1:
            out.append(("tag.2class", f"{tag}.{cls[0]}.{cls[1]}"))
    for a in ("title", "data-auto", "name", "role", "aria-label", "type"):
        v = el.get(a)
        if v:
            out.append((f"attr[{a}]", f'{tag}[{a}="{v}"]'))
    parent = el.getparent()
    if parent is not None:
        sibs = [c for c in parent if c.tag == el.tag]
        if len(sibs) > 1:
            out.append(("nth", f"{tag}:nth-of-type({sibs.index(el)+1})"))
    return out


def compute_traps(tree, elements) -> dict[str, dict]:
    """返回 {key: {"kind", "naive", "hits", "use"}}。只记第一个撞车的模式。"""
    traps: dict[str, dict] = {}
    for el in elements:
        for kind, pat in patterns_of(el):
            try:
                hits = len(tree.cssselect(pat))
            except Exception:
                continue
            if hits > 1:
                traps[el_key[el]] = {
                    "kind": kind,
                    "naive": pat,
                    "hits": hits,
                    "use": distinguishing_attrs(tree, el),
                }
                break
    return traps


def distinguishing_attrs(tree, el) -> list[str]:
    """哪些属性可以唯一区分这个元素。按优先级排。"""
    out = []
    for a in ("data-testid", "data-test", "data-cy", "data-auto",
              "id", "title", "name", "role", "aria-label", "type"):
        v = el.get(a)
        if not v:
            continue
        try:
            if len(tree.cssselect(f'{el.tag}[{a}="{v}"]')) == 1:
                out.append(a)
        except Exception:
            continue
    return out
```

#### 6A.2.4 注入 evidence

```json
{
  "key": "e2",
  "tag": "div",
  "text": "V11",
  "attrs": {"title": "V11", "class": "file-name"},
  "trap": {
    "kind": "tag.class",
    "naive": "div.file-name",
    "hits": 11,
    "use": ["title"]
  }
}
```

实测 30 条 trap 提示 ≈ 168 tokens，占 evidence（10KB）的 7%。

**它的作用是压低轮数**：模型第一轮就避开已知坑，平均轮数从 3–4 降到 1–2。
**轮数直接决定成本**，所以这一步比任何其他优化都有效。

### 6A.3 轮内：真多轮 tool 循环

#### 6A.3.1 六个必须定的参数（已裁决）

| 决策 | 选择 | 理由 |
|---|---|---|
| **粒度** | **批量循环**（30 个一批） | 逐元素 = 60 元素 × 4 轮 = **240 次调用**，成本爆炸 |
| **循环上限** | **4 轮** | 4 轮 = 最多 4 次调用/批；超过则收益递减、成本线性涨 |
| **终止条件** | 全部 `hit` **立即停** | 不等模型自己说完成 —— 它不知道什么时候够了 |
| **成功判据** | `hits == 1 && same_target` | 服务端硬校验，不采信模型自述 |
| **超限处理** | 剩余条目标 `unverified` **落盘** | 不丢弃已拿到的部分成果 |
| **放弃语义** | 提供 `give_up_keys` 字段 | 允许模型主动说「这个元素找不到稳定定位」 |

#### 6A.3.2 唯一的工具：`check_selectors`

**只给一个工具。** 工具越多，模型越容易乱调、越难预测轮数。

```python
ToolSpec(
    name="check_selectors",
    description=(
        "在页面 DOM 上校验你给出的定位。返回每条的命中数、是否命中目标元素、"
        "以及失败时的可区分特征。全部同时返回，不需要逐条调用。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key":      {"type": "string"},
                        "selector": {"type": "string"},
                    },
                    "required": ["key", "selector"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["checks"],
        "additionalProperties": False,
    },
)
```

**工具实现（服务端，纯本地，零模型成本）**：

```python
def check_selectors(checks: list[dict]) -> dict:
    """校验一批 selector，返回逐条结论 + 失败时的可区分特征。"""
    results = []
    for c in checks:
        key, sel = str(c.get("key") or ""), str(c.get("selector") or "")
        target = targets.get(key)          # §4.3 步骤 3 记住的 lxml element

        kind, hits = classify_selector(tree, sel)      # §6.1
        if kind == "invalid":
            results.append({"key": key, "status": "invalid_syntax"})
            continue
        if len(hits) == 0:
            results.append({"key": key, "status": "miss"})
            continue
        if len(hits) > 1:
            results.append({
                "key": key, "status": "multi", "hits": len(hits),
                # ★ 必须给候选，否则模型无从修正（§6A.4 实测）
                "candidates": describe(hits[:8]),
            })
            continue
        if hits[0] is target:
            results.append({"key": key, "status": "hit", "hits": 1})
        else:
            results.append({
                "key": key, "status": "wrong_target",
                "you_matched": describe([hits[0]]),
                "target_is": describe([target]),
            })
    return {"results": results,
            "passed": sum(1 for r in results if r["status"] == "hit")}
```

`describe()` 产出的可区分特征（实测 0.1ms / 126 tokens）：

```python
def describe(nodes) -> list[dict]:
    return [
        {"text": " ".join((n.text_content() or "").split())[:40],
         "attrs": {k: v for k, v in n.attrib.items()
                   if k in ("title", "data-auto", "name", "role",
                            "aria-label", "id", "type")}}
        for n in nodes
    ]
```

#### 6A.3.3 第二轮之后给模型什么

工具返回**逐条结论**，模型据此只改失败的：

```json
{
  "results": [
    {"key": "e1", "status": "hit", "hits": 1},
    {"key": "e3", "status": "multi", "hits": 11,
     "candidates": [{"text": "文件名", "attrs": {"data-auto": "click"}},
                    {"text": "V11", "attrs": {"title": "V11"}},
                    {"text": "V9", "attrs": {"title": "V9"}}]},
    {"key": "e7", "status": "invalid_syntax"}
  ],
  "passed": 27
}
```

配套的 `tool_result` 文本要明确「只改失败的那几条」：

```
27/30 通过。以下 3 条请重新给出 selector，只回这 3 个 key：
- e3: 命中 11 个，必须唯一。候选里有 {"title":"V11"} 的那个是你的目标。
- e7: 语法错误，不接受 ">>" 链语法。
- e11: 命中的是 {"text":"V9"}，目标是 {"text":"V11"}。
```

#### 6A.3.4 循环控制（服务端）

```python
def run_tool_loop(batch: list[dict], max_turns: int = 4) -> dict:
    """返回 {final, turns, trace, unverified_keys, stop_reason}。"""
    trace: list[dict] = []
    pending = batch
    usage_total = ChatUsage()

    for turn in range(max_turns):
        result = provider.chat_with_tools(
            system=SYSTEM, user=build_prompt(pending, turn),
            tools=[CHECK_SELECTORS], run_tool=check_selectors, timeout=120,
        )
        if not result.ok:
            return {"stop_reason": result.error_kind, "trace": trace,
                    "unverified_keys": [el["key"] for el in pending]}

        usage_total += result.usage
        trace.append({"turn": turn, "proposed": result.final, "usage": result.usage})

        # ★ 服务端自己决定停不停，不听模型自述
        check = check_selectors(result.final["results"])
        if check["passed"] == len(pending):
            return {"stop_reason": "all_hit", "turns": turn + 1,
                    "trace": trace, "usage": usage_total}

        # 只把失败的推进下一轮
        failed = {r["key"] for r in check["results"] if r["status"] != "hit"}
        pending = [el for el in pending if el["key"] in failed]

        # ★ 允许模型主动放弃
        give_up = set(result.final.get("give_up_keys") or [])
        if give_up:
            trace.append({"turn": turn, "gave_up": sorted(give_up)})
            pending = [el for el in pending if el["key"] not in give_up]

        if not pending:
            return {"stop_reason": "all_hit", "turns": turn + 1,
                    "trace": trace, "usage": usage_total}

    return {"stop_reason": "max_turns", "turns": max_turns,
            "unverified_keys": [el["key"] for el in pending],
            "trace": trace, "usage": usage_total}
```

**四个关键点：**

1. **每轮只把失败元素推进下一轮** —— 成功的立刻锁定，不会被模型改坏
2. **停止由服务端判定**（`all_hit`），不依赖模型说「我完成了」
3. **`max_turns` 是硬闸** —— 到点就停，剩余标 `unverified`
4. **`give_up_keys`** —— 让模型能主动退出，避免在无解元素上死循环

#### 6A.3.5 成本记账

| 项 | 说明 |
|---|---|
| `turns` | 实际用了几轮 |
| `usage` 累计 | 每轮 `ChatUsage` 相加，落盘可查 |
| `trace` | 每轮提议 + 校验结果，用于诊断与调优 |

**4 轮 = 最多 4 倍 token。** 必须记录 `turns` 与累计 usage，
否则账单失控时查不出是哪批、哪个元素烧的。

### 6A.4 轮间反馈必须带「区分特征」（实测）

只说「命中 11 个」，模型只能瞎猜。实测算出区分特征只要 **0.1ms**：

```
div.file-name -> 11 hits
  text='文件名'  attrs={'data-auto': 'click'}
  text='V11'     attrs={'title': 'V11'}
  text='V9'      attrs={'title': 'V9'}
payload: 506 字符 ≈ 126 tokens
```

| 失败类型 | 反馈必须包含 |
|---|---|
| `multi` | 命中的前 8 个元素的 `text` + 关键 `attrs` |
| `wrong_target` | **两侧对照**：「你命中的」 vs 「目标元素」 |
| `invalid_syntax` | 违反的具体规则（`>>` / 未闭合 / 非法伪类） |
| `miss` | 提示「这个 selector 在当前 DOM 上不存在，请换锚点」 |

### 6A.5 为什么仍然不引入 langchain / langgraph

**理由已经变了**：不再是「流程是直线所以不需要」，而是
「这个循环需要的是**协议适配器**，不是**编排引擎**」。

| 事实 | 数据 |
|---|---|
| 两条协议 tool 报文**完全不同** | 5 处差异（工具声明 / 强制首轮 / 助手轮 / 回灌 / 终止信号） |
| langgraph 会替你做这个适配吗 | **不会**。它有自己的 ChatModel 封装，你仍要写 adapter |
| 本地计算是不是瓶颈 | **不是**。建树 37.5ms、单次求值 0.159ms（复用省 **237 倍**） |
| 5 轮循环本地开销 | 复用树 **38.3ms** vs 不复用 187.6ms |
| 真正的成本 | **每多一轮 = 多一次模型调用（10–120s）**，与框架无关 |

**框架既不加速本地计算，也不减少模型调用次数。**

更重要的：**它能提供的东西你已经有了**

| langchain / langgraph 提供 | 本方案现状 |
|---|---|
| 统一 LLM 接口 | 已有 `Provider` 协议（一个方法） |
| 结构化输出 | 已有 `to_strict_schema`（OpenAI strict 两条硬前置） |
| 错误分类 | 已有 6 类（`auth/rate/upstream/schema/network/bad_request/truncated`） |
| 工具循环 | **本版新增** `chat_with_tools()`，两个实现类共 30–80 行 |
| Memory | 不需要（循环内 messages 由我们自己持有） |
| Retriever / RAG | 不做 |
| 持久化 / 断点恢复 | 不需要（一次请求内跑完 4 轮） |
| 多 agent 协作 | 不需要 |

**引入框架的实际代价**：多一层抽象 + 丢掉现有定制（`to_strict_schema` 的
strict 硬前置、`redact` 脱敏、中转站 `base_url` 兼容）+ 多一个依赖。

**将来真要迁**：写一个 `LangChainProvider` 实现 `ToolProvider` 协议，
业务层零改动。适配器 ~30 行，现在不做。

### 6A.6 三层校验的完整时序

```
① 事前（本地，78ms）
   为每个元素预计算 trap → 写进 evidence
   ↓
② 第 1 轮（模型调用）
   模型看到 trap，直接避开已知坑
   ↓
③ 轮内（本地，<1ms/次）
   工具 check_selectors 硬校验：hits==1 && same_target
   ↓
④ 轮间（本地，0.1ms）
   失败条目带 candidates 反馈 → 模型只改这些
   ↓
⑤ 第 2~4 轮（模型调用）
   重复 ③④
   ↓
⑥ 收尾
   all_hit   → 停
   give_up   → 剔除后继续或停
   max_turns → 剩余标 unverified 落盘
```

**成本占比**：①③④ 全是本地计算（78ms + 亚毫秒级），
真正花钱的只有 ②⑤ 的模型调用。**所以优化方向永远是「减少轮数」，
而减少轮数最有效的手段是 ① 的事前陷阱预计算。**

---

## 7. 可信度

复用前端 `confidenceOf()`（`lib/locator.ts:177`），Python 版逐条对齐。

### 7.1 基础分

| 依据 | 基础分 |
|---|---|
| `testHook`（data-testid / data-test / data-test-id / data-cy / data-qa / data-auto / data-automation-id） | 95 |
| `id`（唯一） | 90 |
| `attribute`（href / src / title / alt / name / role / type / aria-label） | 80 |
| `class`（唯一 class） | 70 |
| `scoped`（祖先作用域） | 60 |
| `positional`（`:nth-of-type` / `:nth-child`） | 25 |
| `template` | 90（本版不用） |

### 7.2 修正规则

| 规则 | 修正 |
|---|---|
| 长度 > 60 | −10 |
| 只有 tag 名（`^[a-z]+$`） | −25 |
| 后代深度 > 2 | 每层 −5 |
| 结果 | 夹到 [0, 100] |

### 7.3 一致性要求

**必须有测试断言 Python 版与前端 `confidenceOf()` 同批输入产出同分。**
上一版就是两边各写一套、无人校对。

---

## 8. 黑名单

### 8.1 默认规则

```python
# traceview/view/selector_blacklist.py

DEFAULT_ATTR_PATTERNS = [
    r"^data-v-[0-9a-f]{6,}$",       # Vue scoped CSS（实测 37 种 / 18% 元素）
    r"^data-s-[0-9a-f]{6,}$",       # Svelte
    r"^data-reactid$",
    r"^data-reactroot$",
    r"^__playwright",               # Playwright 内部标记
    r"^data-tv-",                   # 本项目注入的标记
]

DEFAULT_CLASS_PATTERNS = [
    r"^css-[a-z0-9]{6,}$",          # emotion
    r"^sc-[A-Za-z0-9]{6,}$",        # styled-components
    r"[0-9a-f]{8,}",                # 含长哈希
]
```

### 8.2 两种用途，不能混

| 用途 | 行为 | 理由 |
|---|---|---|
| **AI 输出里用了黑名单 attr** | **判废**（`invalid_syntax` 或 `multi`） | 实测 `div[data-v-2e98c9ce]` 命中 110 个，必然 multi |
| **我们自己的 `sel` 里有** | **不剥** | `project._build_sel` 不关心这个；剥了会改身份，影响既有数据 |

### 8.3 可配置

走 `settings.py`（与其他配置一致，不引入独立 JSON 文件）：

```
TRACEVIEW_AI_SELECTOR_ATTR_BLACKLIST   # JSON 数组，追加到默认
TRACEVIEW_AI_SELECTOR_CLASS_BLACKLIST  # 同上
```

不设 → 只用默认。**不读外部文件**（文件丢了行为就变了）。

---

## 9. 分批策略

| 参数 | 值 | 依据 |
|---|---|---|
| 单批元素数 | **30** | 30 × ~350B ≈ 10KB evidence；再大模型开始漏条 |
| 单次请求最多批数 | **10**（→ 300 元素） | 超过应拆块 |
| 批间并发 | **串行** | 避免 rate limit；失败可定位到具体批 |
| 单批失败重试 | **1 次**（只重生成失败条目） | 用户要求「有问题让重新生成」 |
| 单批超时 | 120 s | 与 provider 默认一致 |
| `max_tokens` | **4096**（provider 默认） | 30 条约 2–3 KB，余量充足 |

**一批失败不影响其他批。**

### 9.1 截断时的减批量重试

带宽固定 4096 tokens，30 条本该够。但 `why` 字段写得长、或模型多返回字段时
仍可能截断（§6.0.2）。遇到 `truncated` **不能原样重发**：

```
第 1 次：30 个元素 → truncated
第 2 次：15 个元素（前一半）→ 成功
第 3 次：15 个元素（后一半）→ 成功
```

**最多少 2 次**（30 → 15 → 8）。再截断就标 `unverified` 并在 `warnings`
里如实说明，不再继续烧钱。

### 9.2 失败条目重试的合并规则

一批里可能同时有结构坏条和语义坏条，**合并成一次重试请求**：

```
原批：30 个元素
  ├─ 结构坏 2 条（shape）
  ├─ 语义坏 3 条（multi / invalid_syntax）
  └─ 漏条 1 条（missing）

重试请求：只发这 6 个 key（坏条 + 漏条），一次调用
```

不合并的话会出现「同一批连调 3 次」，成本与延迟都翻倍。

---

## 10. 提示词要点

### 10.0 多轮循环里每轮的提示词差异

| 轮次 | `user` 内容 |
|---|---|
| **第 1 轮** | 完整 evidence（含 `trap`）+ 系统指令 |
| **第 2~4 轮** | **只含失败条目**的 evidence + 上一轮工具返回的 `candidates` + 「只改这几条」指令 |

**第 1 轮之后不再重发全量 evidence。** 原因：重发 30 条 × 3 轮 = 3 倍输入 token，
而模型只需要看失败的那几条。

### 10.1 输入结构（发给模型）

```json
{
  "level": "region",
  "block": {"sel": "#page-left", "hint": "list", "element_count": 30},
  "screenshot": {"attached": true, "width": 1024, "height": 515},
  "elements": [
    {
      "key": "e1",
      "identity_sel": "div:nth-of-type(2) > ...",
      "tag": "div",
      "text": "V11",
      "attrs": {"title": "V11", "class": "file-name"},
      "path": ["html", "body", "div.main-wrapper", "#page-left"],
      "siblings_same_tag": 11,
      "trap": {
        "naive": "div.file-name",
        "hits": 11,
        "use": ["title"]
      },
      "frontend_candidates": [
        {"selector": "div[title=\"V11\"]", "confidence": 80, "basis": "attribute"},
        {"selector": "div.file-name", "confidence": 70, "basis": "class"}
      ]
    }
  ]
}
```

**`trap` 字段（§6A.3）**：后端预计算的「朴素写法会踩的坑」。

| 子字段 | 含义 |
|---|---|
| `naive` | 最朴素的写法（`tag.class`） |
| `hits` | 这个朴素写法会命中几个 |
| `use` | 能唯一区分该元素的属性名清单 |

只在 `hits > 1` 时出现。无陷阱的元素不带这个字段（省 token）。
实测 30 条 trap 提示 ≈ 168 tokens，占 evidence 的 7%。

### 10.2 系统提示词要点

```
目标：对每个元素给出一条你认为最稳的定位。

硬约束：
1. 必须回填 key，原样抄我们给的那个。抄错 = 该条作废。
2. 只接受两种写法：
   - 标准 CSS（可用 :nth-of-type()、:nth-child()）
   - XPath 1.0（可用 //, [n], @attr, contains(), normalize-space(), |）
3. 禁止 ">>" 链语法（那是 Playwright 专有），禁止 ">> nth=N"。
4. 下面这些属性不要用作锚点（构建产物、会变）：
   data-v-*、data-s-*、data-reactid、data-reactroot、data-tv-*、css-*、sc-*
5. 优先用：data-testid / data-test / data-cy / data-auto / 唯一 id /
   title / name / role / aria-label / 稳定 class。
6. 必须唯一命中。命中多个要换上更精确的锚点。

★ 关于 trap 字段：
   元素带 trap 时表示「朴素写法会命中多个」。trap.use 列出了能唯一区分
   这个元素的属性，请优先用它们。不要直接用 trap.naive。

★ 关于同族元素：
   如果一个块里有多个高度相似的元素（同 tag、同 class、文本不同），
   不要给它们同一个 selector —— 那样每条都会命中多个。

frontend_candidates 是前端已经算出来的，仅供参考。
你可以不同意，请给出你认为最稳的那条，并在 why 里说明理由。
```

### 10.3 失败反馈的提示词（重试轮，§6A.4）

```
以下几条上次没有通过服务端校验，请重新生成。只回这几条。

每条都附了失败原因和「当时命中了哪些元素」。
candidates 里列的是你上次那条 selector 实际命中的元素 ——
目标元素不在里面，或者里面不止一个，就是问题所在。
请用能唯一指向目标的方式重写。

- e3: 命中 11 个元素，必须唯一命中
  candidates: [{"text":"文件名","attrs":{"data-auto":"click"}},
               {"text":"V11","attrs":{"title":"V11"}},
               {"text":"V9","attrs":{"title":"V9"}}]
- e7: 语法错误，不接受 ">>" 链语法
- e11: 命中了错误的元素
  你命中的: {"text":"V9","attrs":{"title":"V9"}}
  目标应该是: {"text":"V11","attrs":{"title":"V11"}}
```

**关键：`candidates` 不能省。** 只说「命中 11 个」模型无法修正（§6A.4 实测）。
计算这些候选只花 0.1ms、126 tokens。

### 10.4 输出 schema

```json
{
  "results": [
    {"key": "e1", "selector": "div[title=\"V11\"]", "kind": "css",
     "why": "title 与文本一致，比 class 更稳定"}
  ],
  "give_up_keys": []
}
```

- `key`：原样回填，用于对号
- `selector`：一条，CSS 或 XPath
- `kind`：`css` | `xpath`（服务端仍会独立判定，不信声明）
- `why`：一句话，展示给人看
- **`give_up_keys`**：可选。模型主动放弃的 key 列表（§6A.3.4）
  —— 说不出来的元素就明说，不要硬编一条

`give_up_keys` 的提示词说明：

```
如果某个元素你反复尝试都找不到稳定唯一的定位，
把它放进 give_up_keys，不要给一条你自己都不确定的 selector。
我们会把它标记为「AI 未给出」，这比一条错误的定位更有价值。
```

---

## 11. HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/ai/suggest/region` | 层级① 生成 |
| `GET` | `/api/ai/suggestions` | 读 `{page_key, archive_key?}`（不给 archive 返回分区索引） |
| `DELETE` | `/api/ai/suggestions` | 丢弃 `{page_key, archive_key, key?}`（不给 key = 清空分区） |
| `GET` | `/api/ai/config` | 配置状态（`ai_registry` 读出，供前端判开关） |

### 11.1 错误码

| error | HTTP | 含义 | 可重试 |
|---|---|---|---|
| `ai_disabled` | 503 | 未配置 provider / 被环境变量关闭 | ❌ |
| `not_found` | 404 | page / archive / region 不存在 | ❌ |
| `no_source_trace` | 409 | 归档 manifest 缺 `source_trace_id` | ❌ |
| `no_elements` | 409 | 该块没有可分析元素 | ❌ |
| `region_not_found` | 409 | 块 `sel` 在当前 DOM 上 0 命中 | ❌ |
| `region_ambiguous` | 409 | 块 `sel` 命中 > 1 | ❌ |
| `truncated` | 502 | 模型输出被 `max_tokens` 截断（**内部自动减半重试**，仍失败才上报） | ✅ 减批量 |
| `empty_result` | 422 | 模型返回空结果 / 无可解析条目 | ✅ 1 次 |
| `invalid_output` | 422 | 模型两次都不合 schema | ✅ 1 次 |
| `upstream_error` | 502 | 上游故障 | ✅ |
| `ai_config_error` | 422 | 配置错误（去改设置） | ❌ |

**`truncated` 与 `invalid_output` 必须分开**：前者是「输出太长被切」，
减批量就能成功；后者是「没按格式返回」，减批量没有帮助。
把两者混成一个码，会让自动重试策略选错方向。

### 11.2 结构失败在 200 响应里报

结构性问题**不一定**是 HTTP 错误。一批 30 个里 3 条形状坏、2 条语义坏，
整体仍是 `200`，失败明细在响应体里（§6.0.8）：

```json
{"written": 25, "requested": 30,
 "rejected": [...], "missing": [...], "structure_errors": [...]}
```

只有当**整批全军覆没**（`written == 0` 且无可落盘条目）时才返回 5xx。

### 11.3 统一 503

`TRACEVIEW_AI_PROVIDER=none` 时，除 `config` 外全部 503。

**用中间件实现**（早于 body/query 校验）：保证非法请求也是 503 而不是 422。
路径判定用 `path == "/api/ai" or path.startswith("/api/ai/")`
（避免 `/api/aifoo` 误判）。

错误形状统一展平到顶层：`{"error": "...", "detail": "..."}`。

---

## 12. 前端改动

### 12.1 入口

切块工具条加「AI 生成」按钮，启用条件：

- 有选中块（`region_id`）
- 有草稿（`staged.length > 0`）
- AI 已配置（`aiConfig` 可用）

### 12.2 请求

用 `staged` 数组构造 payload，`key` 用 `${regionId}:${index}`。

### 12.3 展示

在 `LocatorDetailPanel` 的候选卡片里插入 AI 行，**与前端候选同一套排序**：

```
[85] AI · 测试钩子，data-auto 唯一          ← AI 行
[80] 受控属性，title 与文本一致
[70] 唯一 class
[25] 只能靠位置
```

| 元素 | 呈现 |
|---|---|
| AI 徽章 | `AI` 小字 + hover 显示 `ai_why` |
| `hit` | 绿色 |
| `multi` | 黄色 + 「命中 N 个」 |
| `unverified` | 灰色 + 「未校验」 |
| 草稿态 | 按 `staged[].key` 对应 |
| 已存态 | 按 `locators[].selector` 对 `identity_sel` |

### 12.4 去重过滤

> 用户要求：已用 AI 生成的定位，在切块和 DOM 页面层面不再生成；
> 单元素（层级③）可重复生成，追求更高稳定性。

**判定 B**：元素已有**人采用过的** AI 候选 → 跳过。

需要新增来源字段（**唯一改动既有代码的地方**）：

```json
// locators.json 的条目
{
  "id": "l12-abc",
  "selector": "...",
  "from_ai": true,
  "ai_suggestion_key": "e1",
  "ai_generated_at": "2026-11-14T12:00:00Z"
}
```

改动点（**最小化，不破坏 `collect` 的「只补事实」规则**）：

- `CollectItem` 扩可选字段 `from_ai` / `ai_suggestion_key`
- `services_locators._clean_item()` 只放行这几个字段，其他逻辑不动

---

## 13. 实现清单

### P1 地基（无模型调用，可独立测）

| # | 内容 | 文件 | 验收 |
|---|---|---|---|
| P1-1 | node-array → HTML → lxml 树（含缓存） | `view/dom_lxml.py`(新) | 6.8MB → ≤0.1s；与 `dom_match` CSS 结果逐条一致 |
| P1-2 | selector 分类与求值（CSS / XPath / 非法） | `view/dom_lxml.py` | `>>` 判非法；合法 CSS/XPath 各正反例 |
| P1-3 | 黑名单 | `view/selector_blacklist.py`(新) | `data-v-*` 判废；实测 37 种全命中 |
| P1-4 | 可信度 Python 版 | `view/confidence.py`(新) | 与前端 `confidenceOf()` 同批输入同分 |
| P1-5 | `ai_suggestions.json` 读写 + 原子写 + 分区 | `api/services_ai_suggest_store.py`(新) | 并发不丢、`revision` 自增、按 archive 隔离 |
| P1-6 | 归档 → 快照 ref 衔接 | `api/services_ai_suggest.py`(新) | `page_key+archive_key` → ref；缺 source 报 409 |
| **P1-7** | **provider 截断检测**（改既有，**第 3 处动既有代码**） | `api/services_ai_provider.py` | 两个协议都读 `stop_reason`/`finish_reason`；`max_tokens`/`length` → `error_kind=truncated`；`ERROR_KINDS` 增成员 |
| **P1-8** | **返回结构校验**（pydantic + 逐条容错 + 必达） | `api/services_ai_contract.py` 或新模块 | `SuggestItem`/`SuggestResult`；`extra=forbid`；`min_length=1`；单条坏不毁整批 |
| **P1-9** | **陷阱预计算（多模式）** | `view/dom_lxml.py` | 6 类模式（`tag.class`/`.class`/`tag.2class`/`attr[...]`/`:nth-of-type`），**剔除裸 tag**；60 元素 ≤100ms；实测 46/60 判出陷阱；输出 `{kind, naive, hits, use[]}` |
| **P1-10** | **失败反馈组装**（命中元素的可区分特征） | `view/dom_lxml.py` | `multi` 时列出命中的 text/attrs；`wrong_target` 时给出「你命中的 vs 目标」对照；≤150 tokens |

### P2 AI 内核

| # | 内容 | 文件 | 验收 |
|---|---|---|---|
| P2-1 | 提示词 + JSON Schema（含 trap 说明与 `give_up_keys`） | `api/services_ai_prompts.py`(新) | 明确禁止 `>>`；要求回填 `key`；含 §10.2/§10.3 两套指令；schema 走 `to_strict_schema` |
| P2-2 | evidence 组装（块结构 + 元素 + 候选 + trap + 截图） | `api/services_ai_evidence.py`(新) | 薄层，复用 `build_view`，不重复投影；trap 只在 `hits>1` 时带 |
| P2-3 | 单轮生成主流程（分批 + 校验 + 落盘） | `api/services_ai_suggest.py` | 30/批、串行、截断减半（≤2 次） |
| P2-4 | 三层校验 + 六态判定 | `api/services_ai_suggest.py` | hit/multi/wrong_target/miss/invalid/unverified 各正反例 |
| **P2-5** | **业务一致性 + 结构失败上报** | `api/services_ai_suggest.py` | key 存在/不重复/不漏条；响应含 `requested`/`missing`/`structure_errors` |
| **P2-6** | **`chat_with_tools()` + 两协议报文适配** | `api/services_ai_provider.py`（**第 4 处动既有代码**） | `ToolProvider` 协议 + `ToolChatResult`；Claude 用 `tool_use`/`tool_result`，ChatGPT 用 `tool_calls`/`role=tool`；**不改现有 `chat()`** |
| **P2-7** | **工具 `check_selectors`** | `api/services_ai_tools.py`(新) | 单工具；批量校验；返回逐条 `{status, hits, candidates, you_matched, target_is}` |
| **P2-8** | **循环控制 `run_tool_loop`** | `api/services_ai_suggest.py` | `max_turns=4` 硬闸；服务端判 `all_hit` 即停；只把失败推下一轮；`give_up_keys` 生效；超限标 `unverified` |
| **P2-9** | **成本记账** | `api/services_ai_suggest.py` | 落盘 `turns` + 累计 `usage` + 每轮 `trace` |

### P3 接口与前端

| # | 内容 | 文件 | 验收 |
|---|---|---|---|
| P3-1 | 4 个端点 + 统一 503 中间件 | `api/routes_ai.py`(新) | 关闭时 `suggest`/`suggestions` 503，`config` 200 |
| P3-2 | 「AI 生成」按钮 + 状态 | 切块工具条 | 无草稿时禁用并说明 |
| P3-3 | AI 候选混排 + 徽章 + 状态色 | `LocatorDetailPanel.tsx` | 与前端候选同序；六态色正确 |
| P3-4 | `from_ai` 来源字段贯通 | `services_locators.py` + 前端保存 | 保存后 `locators.json` 有 `from_ai` |
| P3-5 | 生成前过滤已采用元素 | 前端 + 后端 | 已 `from_ai` 的元素不出现在请求里 |
| **P3-6** | **多轮进度展示** | `LocatorDetailPanel.tsx` | 显示「第 N/4 轮」与已通过数；`unverified` 标灰 |

---

## 14. 测试计划

| 面 | 用例 | 断言 |
|---|---|---|
| lxml 一致性 | 6 条 selector 与 `dom_match` 对比 | 命中数全等 |
| lxml 还原 | node-array → HTML → 树 | 元素数、属性值、文本一致 |
| 语法分类 | `>> nth=` / 合法 CSS / 合法 XPath / 乱码 | invalid / css / xpath / invalid |
| 目标节点 | `div[title="V11"]` vs 身份 selector | `hits[0] is target` |
| 对象比较 | 两次 `fromstring` 各自求值 | 必须**不同**对象（证明必须共用树） |
| 黑名单 | `div[data-v-*]` | 判废 |
| 可信度 | 与前端 `confidenceOf()` 同批输入 | 分数逐一相等 |
| 六态 | hit/multi/wrong_target/miss/invalid/unverified | 分别落盘/落盘/rejected/rejected/rejected/落盘 |
| 重试 | 故意返回 `>> nth=` | 触发一次重生成，**只**重生成失败条目 |
| 分批 | 65 个元素 | 分 3 批，批间串行 |
| 落盘 | 并发写同页两归档 | 不丢、`revision` 自增、互不干扰 |
| 503 | `TRACEVIEW_AI_PROVIDER=none` | `suggest`/`suggestions` 503，`config` 200 |
| 过滤 | 已 `from_ai` 的元素 | 不出现在下次请求 |
| 截图 | 渲染器不可用 | `warnings` 说明，整次不失败 |
| 回填 | 模型抄错 `key` | 该条丢弃，不猜它想指哪个 |
| **截断检测（Claude）** | `stop_reason == "max_tokens"` | `error_kind == "truncated"`，**不是** `schema` |
| **截断检测（ChatGPT）** | `finish_reason == "length"` | 同上 |
| **截断减半重试** | 30 个元素故意触发截断 | 自动拆成 15+15 重试；最多减 2 次 |
| **缺 `finish_reason` 的兜底** | 中转站不返回该字段 + JSON 缺尾 `}` | 仍判 `truncated`（§6.0.3） |
| **空 results** | `{"results": []}` | `empty_result`，**不能**当成功 |
| **单条形状坏** | 30 条里 3 条 `kind` 非法 | 保住 27 条，3 条进重试；**不整批丢** |
| **多余字段** | 条目里带 schema 未定义的键 | `extra=forbid` 判坏条 |
| **key 重复** | 同一 `key` 返回两次 | 保留第一条 |
| **key 不存在** | 返回请求里没有的 `key` | 整条丢弃 |
| **漏条** | 请求 30 返回 27 | `missing: ["e12","e19","e26"]`，进重试 |
| **kind 谎报** | 声明 `css` 实为 XPath | 以服务端独立判定为准 |
| **响应自报数量** | 任意成功批次 | 响应含 `requested`，与 `written` 可对照 |
| **重试合并** | 一批内有结构坏 + 语义坏 + 漏条 | **一次**重试请求覆盖并集，不是连调 3 次 |
| **陷阱预计算** | 11 个 `//div[@title]` 元素 | 10/11 判出 `trap`；`use` 含 `title`；整批 ≤20ms |
| **无陷阱不注入** | 唯一 id 元素 | evidence 里**没有** `trap` 字段 |
| **陷阱提示效果** | mock 模型收到含 `trap` 的 evidence | 断言 prompt 里出现 `trap.use` 的内容 |
| **反馈带候选** | `multi` 失败条目 | 重试 prompt 含 `candidates` 数组，**不只是**「命中 11 个」 |
| **反馈对照** | `wrong_target` 条目 | 同时给出「你命中的」与「目标」两侧特征 |
| **反馈成本** | 11 命中元素 | 反馈 payload ≤ 600 字符（实测 506） |
| **tool loop 基本** | mock 返回 2 轮后全部 hit | `turns == 2`；`stop_reason == "all_hit"` |
| **tool loop 上限** | mock 每轮都返回错误 selector | `turns == 4`；`stop_reason == "max_turns"`；剩余标 `unverified` |
| **只推失败** | 第 1 轮 27/30 通过 | 第 2 轮 prompt 里只有那 3 个 key，**不含**已通过的 |
| **服务端判停** | 模型自称「已完成」但校验不过 | **不采信**，继续循环 |
| **give_up** | 模型返回 `give_up_keys: ["e5"]` | `e5` 从 pending 移除；不进入下一轮 |
| **全部 give_up** | 所有 key 都被放弃 | 循环立即结束，不空转 |
| **Claude 报文** | `chat_with_tools` 调 Claude | messages 里出现 `tool_use` + `tool_result`，`tool_use_id` 对应 |
| **ChatGPT 报文** | `chat_with_tools` 调 ChatGPT | messages 里出现 `tool_calls` + `role="tool"` + `tool_call_id` |
| **老接口不受影响** | 调 `chat()` | 行为与改动前**逐字节一致**（回归） |
| **树复用** | 4 轮循环内 | `LH.fromstring` 只调用 **1 次**（断言调用计数） |
| **成本记账** | 3 轮循环 | `turns==3`；落盘 `usage` 为三轮之和；`trace` 长度 3 |

---

## 15. 明确不做

| 不做 | 理由 |
|---|---|
| 发 `page.html`（6.8 MB）给模型 | 用 `build_view` 投影 + 块子树 |
| 允许 AI 输出 `>>` / `>> nth=` | Playwright 语法，lxml 与浏览器都不认 |
| 手写 XPath 求值器 | lxml 已有；v2 的 435 行 + 4 次修复是教训 |
| 引入 langchain / langgraph | **不做**。理由已改写：不是「流程是直线」，而是「需要协议适配器，不需要编排引擎」。见 §2.1 / §6A.5 |
| 自动写 `locators.json` | 草稿层独立，人点保存才落正式 |
| 跨快照复用 AI 候选 | 按 `archive_key` 分区（实测 63.6% 不够格） |
| 清理失效的 AI 候选 | 用户明确「保留就行」 |
| 异步 job / 进度条 | 30/批串行、最多 4 轮，单块几批内完成 |
| AI 自评分 / 多模型投票 | 本版复用前端规则分；跑通链路优先 |
| 层级② 整页 / 层级③ 单元素 | 本版只做层级①；接口与存储按可扩展设计 |
| few-shot / CoT / 角色扮演 | 成本高、易锚定、不可复现 |
| 在图上画标记 | 诱导同意，模型不吃 |
| **逐元素跑 tool loop** | 60 元素 × 4 轮 = 240 次调用，成本爆炸。**必须批量**（§6A.3.1） |
| **给模型多个工具** | 工具越多越难预测轮数。**只给 `check_selectors` 一个**（§6A.3.2） |
| **轮数不设上限** | 会在「改→不过→再改」里烧钱。**硬闸 4 轮**（§6A.3.4） |
| **让模型自己说「完成了」** | 它不知道什么时候够了。**服务端判 `all_hit`**（§6A.3.4） |

---

## 16. 待确认与风险

### 16.1 已确认的决策

| # | 决策 | 来源 |
|---|---|---|
| 1 | AI 只负责多产一条候选，不接管流程 | 用户：先跑通链路 |
| 2 | 可信度复用前端规则 | 用户：「可行度就按照前端来」 |
| 3 | 允许 AI 输出 CSS 与 XPath 两种，服务端硬校验，失败重生成 | 用户：要求只能是 css 和 xpath，可检查 |
| 4 | 黑名单模式化，可配置 | 用户：拉黑吧，本地黑名单可配置 |
| 5 | 分析对象是**草稿** | 用户明确 |
| 6 | 存 `ai_suggestions.json`，按 `archive_key` 分区 | 用户明确 |
| 7 | 可信度打不过现有候选时也保留 | 用户明确 |
| 8 | 失效不清理，保留 | 用户明确 |
| 9 | 已用 AI 生成的定位在层级①② 跳过，层级③ 可重复 | 用户明确 |
| 10 | 提示词要带 `frontend_candidates` | 用户明确 |
| 11 | 不动 langchain / langgraph | 见 §2.1 / §6A.5（理由：需协议适配器，不需编排引擎） |
| 12 | `from_ai` 字段可加到 `locators.json` | 用户同意 |
| 13 | **本版做真多轮 tool 循环**（`chat_with_tools`） | 用户明确要求「真正的 tool use 循环」 |
| 14 | 失败反馈必须带「命中的候选特征」，不能只说命中数 | 实测：只说「命中 11 个」模型无法修正 |
| 15 | **批量循环**（30 个/批），**不是**逐元素 | 逐元素 60×4 = 240 次调用，成本爆炸 |
| 16 | **轮数硬闸 4 轮**，超限标 `unverified` 落盘 | 不设上限会在「改→不过→再改」里烧钱 |
| 17 | **只给一个工具** `check_selectors` | 工具越多越难预测轮数 |
| 18 | **停止由服务端判定**（`all_hit`），不采信模型自述 | 模型不知道什么时候够了 |
| 19 | **允许 `give_up_keys`**，让模型主动退出 | 避免在无解元素上死循环 |
| 20 | 事前陷阱预计算**保留**，用于压低轮数 | 78.72ms，实测 46/60 判出陷阱；轮数直接决定成本 |

### 16.2 剩余风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| AI 编造 selector | 候选不可用 | 全部过 lxml 硬校验，`miss`/`wrong_target` 不落盘 |
| 规则分失真 | `div.file-name` 命中 11 个却得 70 分 | 先验后分；`verified.hits` 与分数并列展示 |
| 块截图渲染器不可用 | 少一路证据 | `warnings` 说明；不失败 |
| AI 未知晓 `data-v-*` 是哈希 | 输出废定位 | 提示词明示 + 服务端黑名单双保险 |
| 模型漏条 | 部分元素无候选 | `key` 对号；缺失条目标 `unverified` 并在响应里报 |
| 证据超长 | 模型漏看关键元素 | 30/批 + 可定位性截断 + 如实报 `total/sent` |
| 规则分与前端漂移 | 同一条两处不同分 | 测试断言两边同分（§7.3） |
| **静默成功** | 模型返回空数组却报告「成功 0 条」 | `min_length=1` + 必达校验（§6.0.6）+ 响应带 `requested` |
| **截断被当格式错** | 整批丢弃且不重试 | 第 0 层 `finish_reason` 检测 + `truncated` 独立错误码 |
| **单条坏毁整批** | 30 条里 1 条坏，29 条好结果一起丢 | 逐条 pydantic 校验（§6.0.4） |
| **改 provider 引入回归** | 现有 `chat()` 有调用方与测试 | **只新增方法**，不动 `chat()`；配回归测试断言逐字节一致 |
| **盲写导致首次成功率低** | 65% 的 `sel` 带 `>> nth=`，同族元素易撞车 | 预计算 `trap`（§6A.2）：78.72ms + 168 tokens |
| **反馈无信息量** | 只说「命中 11 个」，模型只能瞎猜 | 反馈必带 `candidates`（§6A.4）：0.1ms + 126 tokens |
| **多轮成本失控** | 4 轮 = 4 倍 token，账单可能骤增 | `turns` + 累计 `usage` + 每轮 `trace` 全部落盘（§6A.3.5）；陷阱预计算压低轮数 |
| **模型在死循环里打转** | 反复改仍然不过，白烧调用 | `max_turns=4` 硬闸 + `give_up_keys` + 服务端判停 |
| **工具循环报文写错** | 两条协议形状不同，易接错导致 400 | 两协议各自报文测试（§14）+ 不改 `chat()` 隔离风险 |
| **批量 tool loop 语义漂移** | 模型重写已通过的条目，把好的改坏 | 只把失败推下一轮；已 `hit` 的**锁定**（§6A.3.4） |

### 16.3 动既有代码的四处（全部需要回归测试保护）

| # | 位置 | 改动 | 保护测试 |
|---|---|---|---|
| 1 | `services_locators._clean_item()` | 放行 `from_ai` / `ai_suggestion_key` / `ai_generated_at` | 「采集仍不覆盖人填 name/desc/note」 |
| 2 | `CollectItem`（前端类型 + 后端模型） | 扩三个可选字段 | 同上 |
| 3 | `services_ai_provider.py` | 两处加 `finish_reason`/`stop_reason` 判定；`ERROR_KINDS` 增 `truncated` | 「既有 5 类错误分类不变」+「截断判 `truncated`」 |
| **4** | **`services_ai_provider.py`** | **新增 `ToolProvider` 协议 + `ToolChatResult` + 两协议 `chat_with_tools()`** | 「`chat()` 行为逐字节一致」+「两协议 tool 报文形状各自正确」 |

**风险排序：4 > 3 > 1 > 2**

- **第 4 处**新增的是一个**新方法**（不是改 `chat()`），但两条协议的报文形状差异 5 处，
  接错会直接 400。必须两协议各自测。
- **第 3 处**是在 `chat()` 内部插入判定，容易碰坏既有分支。
  改法边界：只在「解析出 `data` 之后」插入，不重排既有逻辑。

**隔离策略**：`chat_with_tools()` 与 `chat()` **完全独立实现**，
不共享请求构造代码。宁可重复几十行，也不要因为共享而把老路径改坏。


