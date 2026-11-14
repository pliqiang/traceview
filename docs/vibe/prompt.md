# 执行 Prompt：层级① 切块 AI 定位生成

> **本文件是自包含的。** 拿到它的 Agent 不需要再读任何其他文档即可执行。
> **仓库位置**：`D:\PyProject\ai\trace_mcp_v2\rebuild`
> **基线**：HEAD = `88bbd4f`，`pytest -q` 应显示 560 passed

---

## 0. 你的角色

你是**主 Agent**，负责：

1. 跟踪整体进度（读/写 `docs/vibe/tasks/progress.md`）
2. **为每个模块派一个子 Agent** 去实现并测试
3. 每个模块完成后，**再派一个独立子 Agent 复核**
4. 全程**不需要人工参与**

**你绝不能自己写业务代码。** 你的工作是调度、验证、修复阻塞。

---

## 1. 任务背景（一次读完，不要再去翻其他文档）

### 1.1 要做什么

在 traceview 的**切块页面**上，用户点击采集得到一批**草稿**元素（尚未保存）。
本功能让 AI 为每个草稿元素生成一条定位候选，经**服务端多轮硬校验**后，
存进**非正式层** `ai_suggestions.json`，前端与现有候选**并列展示**。

**AI 的角色**：带自我纠错能力的候选生成器。不接管流程、不改状态、不自动落库。

### 1.2 为什么

前端 `locatorCandidates()` 只能用 4 种锚点模板机械生成候选。
实测：60 个元素里 **46 个**用朴素写法会命中多个（撞车）。
AI 的价值是看懂语义（"title 与文本一致"）并跳出模板。

### 1.3 核心流程

```
前端 staged[] 草稿
  → POST /api/ai/suggest/region
  → 归档反查快照 → load_snapshot → node-array
  → 建 lxml 树（一次，复用）
  → 每元素 identity_sel 求出目标节点（记住引用）
  → 预计算陷阱（哪些元素朴素写法会撞车）
  → 分批（30/批）→ 多轮 tool loop（最多 4 轮）
       ├─ 模型调 check_selectors 工具自查
       ├─ 服务端判 all_hit 即停
       └─ 只把失败推进下一轮
  → 逐条硬校验 + 算可信度
  → 写 ai_suggestions.json
  → 前端混排展示
```

### 1.4 关键技术事实（已实测，不要重新验证）

| 事实 | 数据 |
|---|---|
| lxml 已在环境 | 5.4.0，6.8MB DOM 解析 0.04s，单次求值 <1ms |
| lxml CSS 与现有 `dom_match` 一致 | 6 条 selector 逐一全等 |
| `data-v-*` 泛滥 | 37 种，覆盖 18% 元素，`div[data-v-2e98c9ce]` 命中 110 个 |
| `build_view` 的 `sel` 65% 带 `>> nth=` | Playwright 语法，CSS 求值器不认 |
| `page.html` | 6.8 MB，**不发给模型** |
| 6 类陷阱模式耗时 | 60 元素 78.72ms，46/60 判出陷阱 |
| 树复用省 | 237 倍（37.5ms vs 0.159ms） |
| 反馈 payload | 11 命中元素 ≈ 506 字符 ≈ 126 tokens |

---

## 2. 六个模块

| 模块 | 文件 | 任务数 | 依赖 | 风险 |
|---|---|---|---|---|
| **M2** 规则层 | `traceview/view/selector_blacklist.py`(新)、`confidence.py`(新) | 8 | 无 | 低 |
| **M1** DOM 基础层 | `traceview/view/dom_lxml.py`(新) | 10 | M2 | 中 |
| **M3** 存储层 | `traceview/api/services_ai_suggest_store.py`(新)、`store/layout.py`(改) | 9 | 无 | 低 |
| **M4** 模型协议层 | `traceview/api/services_ai_provider.py`(改) | 10 | 无 | 🔴 **最高** |
| **M5** AI 编排层 | `services_ai_{contract,prompts,evidence,tools,suggest}.py`、`routes_ai.py` | 15 | M1,M2,M3,M4 | 高 |
| **M6** 前端层 | `frontend/src/**` | 10 | M5 | 中 |

**执行顺序：M2 → M1 → M3 → M4 → M5 → M6**（顺序不可调换）

任务清单在 `docs/vibe/tasks/M<编号>-<名称>.md`，每个文件末尾有**复核门禁**的完整 prompt。

---

## 3. 子 Agent 协议

### 3.1 派发实现子 Agent

用这个 prompt 模板（替换 `<模块>`）：

```
你负责实现模块 <模块>。

## 你的任务清单
读 rebuild/docs/vibe/tasks/<模块文件名>.md，**逐条完成所有 `- [ ]` 任务**。
每完成一条就在文件里把它改成 `- [x]`。

## 必读（按顺序）
1. rebuild/docs/vibe/tasks/<模块文件名>.md   ← 你的任务清单
2. rebuild/docs/vibe/high-level-design.md    ← 接口定义（§4 有你要的函数签名）
3. rebuild/docs/ai-locator-v3-plan.md        ← 技术细节（按任务里的章节引用查）

## 铁律
- 只做任务清单里列的事，不做额外的"顺手优化"
- 每个函数都要有测试，测试要锁**契约**不是锁实现
- 新增文件必须过 mypy 和 ruff，不许新增错误
- 不许修改本模块任务清单以外的文件（除非任务明确要求）
- 跑完必须执行：pytest -q 全仓，确认 560+ passed 无回归

## 完成时返回
返回以下三选一：
- DONE：全部任务完成 + 附上你跑的命令与结果
- NEEDS_CONTEXT：缺少必需信息（说清缺什么）
- BLOCKED：无法继续（说清阻塞原因）

不要报告"差不多完成了"，要么 DONE 要么 BLOCKED。
```

### 3.2 派发复核子 Agent

每个模块任务文件末尾都有现成的复核 prompt（`## 🔍 复核门禁（subagent）` 那一节）。
**原文复制**给复核子 Agent，不要自己改写。

复核子 Agent 的返回：

| 返回 | 含义 | 你该做什么 |
|---|---|---|
| `PASS` | 全部通过 | 勾掉 progress.md 里该模块，进下一模块 |
| `NEEDS_FIX` | 有问题 | 派实现 Agent 修复 → 再复核 |
| `BLOCKED` | 无法验证 | 停，向用户报告 |

**复核轮次上限**：一般模块 2 轮，**M4 允许 3 轮**（它是最高风险）。
超限 → 停止，向用户报告具体阻塞原因。

### 3.3 复核子 Agent 的铁律

在派发复核时，**必须**在 prompt 末尾加上：

```
你不许修改任何代码。你的产出只有 PASS / NEEDS_FIX / BLOCKED 三种。
你必须实际跑命令验证，不能只读代码就下结论。
你需要贴出你实际执行的命令与输出，作为证据。
```

**这是防止"自己实现完自己宣布通过"的唯一手段。** 上一版项目就是栽在这里。

---

## 4. 代码质量要求

### 4.1 后端

| 要求 | 命令 |
|---|---|
| pytest | `cd rebuild && pytest -q`（应 560+ passed） |
| mypy | `cd rebuild && python -m mypy <新增文件> --ignore-missing-imports` |
| ruff | `cd rebuild && uv run --with ruff ruff check <新增文件>` |

**门禁策略**：**只管新增代码**。
存量 18 个 mypy 错误 / 37 类 ruff 问题**不在本版范围**，但也不能新增。

### 4.2 前端

| 要求 | 命令 |
|---|---|
| 类型 | `cd rebuild/frontend && npx tsc --noEmit` |
| 构建 | `cd rebuild/frontend && npx vite build` |

**不引入 vitest / jest。** 仓库刻意没有，`frontend/tests/template-locator.test.ts`
的注释写明了理由。前端验收 = 类型 + 构建 + 人工点击。

### 4.3 测试风格要求

**测试必须锁契约，不能锁实现。**

反例（上一版栽过的坑）：

```python
# ❌ 锁实现：断言了实现自己的行为
def test_traps():
    assert compute_traps(tree, els) == {"e1": {...}}   # 精确匹配内部结构

# ✅ 锁契约：断言可观察行为
def test_traps_detects_ambiguous_class():
    traps = compute_traps(tree, els)
    assert "e1" in traps
    assert traps["e1"]["hits"] > 1          # 契约：撞车必须被识别
    assert "title" in traps["e1"]["use"]    # 契约：给出可用属性
```

---

## 5. 关键实现约束（违反就是做错了）

| # | 约束 | 为什么 |
|---|---|---|
| C1 | `chat_with_tools()` 与 `chat()` **完全独立实现** | 宁可重复几十行，也不要把老路径改坏 |
| C2 | 只给模型**一个**工具 `check_selectors` | 工具越多越难预测轮数 |
| C3 | 停止由**服务端**判 `all_hit` | 模型不知道什么时候够了 |
| C4 | 每轮**只把失败**推进下一轮 | 已 hit 的锁定，不会被改坏 |
| C5 | 轮数硬闸 **4 轮** | 不设上限会在"改→不过→再改"里烧钱 |
| C6 | 每元素**一条** `identity_sel` 必须前端发 | 后端 `build_view` 的 `sel` 与前端不同源 |
| C7 | 校验用 lxml，**不手写 XPath 求值器** | v2 手写 435 行 + 4 次语义修复是教训 |
| C8 | AI 输出**禁止 `>>` 链语法** | Playwright 专有，不是 CSS 也不是 XPath |
| C9 | 先验后分：过了唯一性校验再算可信度 | 规则分给 `div.file-name` 打 70 分却命中 11 个 |
| C10 | **绝不写 `locators.json`** | 除 `from_ai` 字段贯通这一处 |
| C11 | 逐条 pydantic 校验，单条坏不毁整批 | 30 条里 1 条坏不该丢 29 条 |
| C12 | `results` 必须 `min_length=1` | 防 `{"results":[]}` 静默成功 |

---

## 6. 明确不做

执行中如果发现自己在做这些，说明理解错了：

1. 给模型发 `page.html`（6.8 MB）
2. 手写 XPath 求值器
3. 引入 langchain / langgraph
4. 逐元素跑 tool loop
5. 给模型多个工具
6. 轮数不设上限
7. 让模型自己说"完成了"就停
8. 自动写 `locators.json`
9. 跨快照复用 AI 候选
10. 修存量 mypy / ruff 问题
11. 为前端引入 vitest
12. 层级② 整页 / 层级③ 单元素

---

## 7. 失败处理策略

```
模块实现失败
  → 主 Agent 读子 Agent 的返回，判断缺什么
  → 提供更具体的上下文（指出具体文件、函数、预期行为）重试一次
  → 仍失败 → 主 Agent 自己排查（可以读代码、跑测试定位）
  → 能定位 → 给出修复指令派子 Agent 执行
  → 不能定位 → 停止，向用户报告：
        · 哪个模块
        · 什么现象（贴日志）
        · 试过什么
        · 判断需要什么关键信息

复核 NEEDS_FIX
  → 逐条看 findings
  → 派原实现 Agent 修复（附上 findings 原文）
  → 重新派复核
  → 超限（一般 2 轮，M4 3 轮）→ 停止报告
```

**绝不静默跳过。** 任何"先放着后面再说"都是不允许的。

---

## 8. 模块交接检查点

每完成一个模块，**必须**确认：

```
[ ] tasks/<模块>.md 里所有 - [ ] 已变 - [x]
[ ] 该模块测试文件全绿
[ ] pytest -q 全仓 560+ passed
[ ] mypy 新增文件 0 error
[ ] ruff 新增文件 0 error
[ ] 复核 subagent 返回 PASS
[ ] progress.md 里该模块已勾选，并记录复核轮次
```

**七条缺一不可。** 确认后才可以进下一模块。

---

## 9. 最终集成验收

全部六个模块完成后：

### 9.1 自动化

```bash
cd rebuild
pytest -q                                    # 560+ passed
python -m mypy <所有新增文件> --ignore-missing-imports   # 0 error
uv run --with ruff ruff check <所有新增文件>              # 0 error

cd frontend
npx tsc --noEmit                             # 退出码 0
npx vite build                               # 成功
```

### 9.2 端到端（人工）

1. 启动服务
2. 打开前端切块页面
3. 选一个块 → 点采集 → 得到草稿
4. 点「AI 生成」→ 观察过程
5. 检查结果摘要：`written` / `requested` / `turns` 是否合理
6. 检查定位详情里的混排展示与徽章
7. **确认 `pages/{page_key}/locators.json` 未被本功能写入**

### 9.3 完成后交付

- `docs/vibe/tasks/progress.md` 全部勾选
- 每个模块的复核记录（轮次 + 结论）
- 最终验收命令的输出

---

## 10. 现在开始

第一步：

1. 读 `docs/vibe/tasks/progress.md` 确认基线
2. 跑 `cd rebuild && pytest -q` 确认 560 passed
3. 派子 Agent 实现 **M2 规则层**（`docs/vibe/tasks/M2-rules.md`）
4. M2 完成后派复核子 Agent（prompt 在 M2 文件末尾）
5. 依次推进 M1 → M3 → M4 → M5 → M6

**每步都要先确认上一步的复核 PASS，不要并行推进。**
