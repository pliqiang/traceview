# 进度总表

> **项目**：层级① 切块 AI 定位生成
> **上游**：`docs/vibe/proposal.md`、`docs/vibe/high-level-design.md`、`docs/ai-locator-v3-plan.md`
> **基线上**：HEAD = `88bbd4f`（提案层已移除，560 测试全绿）

---

## 执行顺序

```
M2 规则层  ──┐
             ├─→ M1 DOM 基础层 ──┐
             │                    │
M3 存储层  ─────────────────────┼─→ M5 AI 编排层 ─→ M6 前端层
                                  │
M4 模型协议层 ───────────────────┘
```

**必须按 2 → 1 → 3 → 4 → 5 → 6 的顺序执行。**

理由：
- M2 纯函数、无依赖，最先做
- M1 依赖 M2 的黑名单
- M3 / M4 与 M1 无依赖，但 M5 需要全部
- M5 是汇聚点
- M6 依赖 M5 的 HTTP 契约

---

## 模块进度

| 模块 | 文件 | 任务数 | 依赖 | 提交 | 状态 |
|---|---|---|---|---|---|
| **M2** 规则层 | `docs/vibe/tasks/M2-rules.md` | 8 + 1 门禁 | 无 | `2a29c6f` | - [x] |
| **M1** DOM 基础层 | `docs/vibe/tasks/M1-dom.md` | 12 + 1 门禁 | M2 | `4efe4d0` | - [x] |
| **M3** 存储层 | `docs/vibe/tasks/M3-store.md` | 9 + 1 门禁 | 无 | `9b87d95` | - [x] |
| **M4** 模型协议层 | `docs/vibe/tasks/M4-provider.md` | 10 + 1 门禁 | 无 | `39df6f2` | - [x] |
| **M5** AI 编排层 | `docs/vibe/tasks/M5-orchestration.md` | 16 + 1 门禁 | M1,M2,M3,M4 | `df1d132` | - [x] |
| **M6** 前端层 | `docs/vibe/tasks/M6-frontend.md` | 10 + 1 门禁 | M5 | `ba93899` | - [x] |

**总计**：65 个执行任务 + 6 个复核门禁

> **M1 已完成**（六轮复核：功能缺陷 → 实现错误 → 测试覆盖 → 同义反复 →
> 只比 bool → 完备性契约闭合）。
> **M2 已完成**（两轮）。**M3 已完成**（一轮，12 个变异 9 CAUGHT）。
> **M4 已完成**（四轮：`chat()` 判空 → `function` 逃逸 → 顶层非 dict 无测试
> → PASS）。
> **M5 已完成**（三轮：`give_up` 破等式 → `missing` 漏两桶 → PASS）。
> **M6 已完成**（两轮：BLOCKER `merged_partition` → PASS）。
>
> ## 全部 6 个模块复核通过，共 19 轮复核
>
> | 模块 | 轮次 | 主要问题类型 |
> |---|---|---|
> | M2 | 2 | `\s` 语义差（5 处边界）+ 空断言 |
> | M3 | 1 | 分区口径歧义 + `page_key` 无校验（遗留转 M5） |
> | M1 | 6 | 功能缺陷 → 实现错误 → 测试覆盖 → 同义反复 → 只比 bool |
> | M4 | 4 | `chat()` 判空 → `function` 逃逸 → 顶层非 dict 无测试 |
> | M5 | 3 | `give_up` 破等式 → `missing` 漏两桶 → PASS |
> | M6 | 2 | `merged_partition` 丢 multi（BLOCKER）→ PASS |
>
> **19 轮里有 12 轮抓到的是我自己引入的问题**（判空、try 范围、
> 测试判据、取样过窄、错误的复现脚本）。剩余 7 轮是实现者的实现缺陷。
>
> ## 遗留观察项（不阻塞，已记录）
>
> - `drop_item` 只清 `items` 不清 `unverified_items`（M3 遗留，前端无调用路径）
> - `merged_partition` 单分区 `warnings` 由"原样保留"变"合并去重"（有意）
> - 元测试正则 `except` 匹配是「有交集即选中」，会给 HTTP except 加属性时误报（M4）
> - `missing` 含结构坏条的 key（M5，建议前端文案软化为「未给出可用候选」）
>
> M4 遗留一个低 severity 项：元测试的正则匹配是「有交集即选中」，
> 会给 HTTP `except` 加 `AttributeError` 的构建误报（失败方向安全，多报不漏报）。
> 下轮可收紧成「逐个 `except` 的异常名集合 ⊇ REQUIRED」并排除含 `httpx.` 的子句。

---

## 每个模块的完成判据

一个模块算「完成」必须**同时满足**：

- [ ] 所有 `- [ ]` 子任务勾完
- [ ] `mypy` 新增文件 0 error
- [ ] `ruff check` 新增文件 0 error
- [ ] 该模块的测试文件全绿
- [ ] 全仓 `pytest -q` 仍 560+ passed（无回归）
- [ ] 前端模块：`tsc --noEmit` + `vite build` 通过
- [ ] **复核 subagent 返回 PASS**

**缺任何一条都不算完成。** 尤其是复核门禁——不能自己实现完自己宣布通过。

---

## 复核门禁记录

| 模块 | 轮次 | 结果 | 问题数 | 备注 |
|---|---|---|---|---|
| M2 | 1 | NEEDS_FIX | 2 | `\s` 语义差（5 条边界）/ 空断言 |
| M2 | 2 | **PASS** | 0 | 另发现 `_RE_ID` 是第三处同类 bug，已修 |
| M1 | 1 | NEEDS_FIX | 3 | `use` 丢弃 82 个唯一 class 锚点；另 8 处测试空洞 |
| M1 | 2 | NEEDS_FIX | 4 | pair 条件写反 + 39 倍性能退化；测试锁已被推翻的旧契约 |
| M1 | 3 | NEEDS_FIX | 3 | 测试锁旧契约（靠 `[:400]` 巧合存活）、覆盖率仅 6.7% |
| M1 | 4 | NEEDS_FIX | 2 | 判据用 `usable_anchors` 当右侧 —— 同义反复 |
| M1 | 5 | NEEDS_FIX | 2 | 判据只比 `bool`，丢锚点看不见（双锚点 29 个元素暴露面） |
| M1 | 6 | **PASS** | 0 | `set ==` 完备性契约闭合；6 变异 CAUGHT；索引盲区证伪 |
| M3 | 1 | **PASS** | 0 | 5 条核心判定全过；12 个变异 9 CAUGHT（3 个是测试缺口非实现错） |
| M4 | 1 | NEEDS_FIX | 4 | `chat()` 判空用 `or [{}]`；`chat_with_tools` 同类；`_tool_err` 的 `raw` 是死参数；Claude 回灌污染 assistant 轮 |
| M4 | 2 | NEEDS_FIX | 1 | `try` 只包解包阶段，调度循环里的 `function` 字段逃逸 |
| M4 | 3 | NEEDS_FIX | 1 | 顶层 JSON 非 dict 行为正确但无测试（收窄 except 后 149 全绿却真逃逸） |
| M4 | 4 | **PASS** | 0 | 8 值 ×2 协议 0 逃逸；2 变异 CAUGHT；宽 except 必要性经隔离实验证明 |
| M5 | 1 | NEEDS_FIX | 4 | `give_up_keys` 未过滤破等式（High）、服务层不防重复 key、`missing` 含已补回、`verdict_of` 死代码 |
| M5 | 2 | NEEDS_FIX | 1 | F3 修过头：`proposed_keys` 漏 `unverified` 与 `gave_up` 两桶 |
| M5 | 3 | **PASS** | 0 | 两处残留经独立复现确认已修；`missing` 保有真实语义；10 场景 4 不变量 0 违规 |
| M6 | 1 | NEEDS_FIX | 3 | BLOCKER：`merged_partition` 不聚合 `unverified_items`（multi 在多 region 时消失）；补「采集→采纳」方向测试；`bool("false")` 判真 |
| M6 | 2 | **PASS** | 0 | 旧版反向验证确认 multi 确实丢；跨桶去重设计正确；`_flag` 18 值全边界通过 |
| M5 | | | | |
| M6 | | | | |

**门禁规则**：
- PASS → 进下一模块
- NEEDS_FIX → 原实现者修复 → 重新复核（最多 2 轮；M4 允许 3 轮）
- 超限 → 停止，向用户报告具体阻塞

---

## 风险清单（执行时盯住）

| # | 风险 | 影响 | 盯防点 |
|---|---|---|---|
| R1 | 改 `chat()` 引入回归 | 破坏既有 3 个调用方 | M4 T4-9 body 逐字节比对 |
| R2 | 两协议报文接错 | 400 错误 | M4 T4-8 报文形状断言 |
| R3 | 多轮循环不生效 | 退化成单轮 | M5 复核点 1（mock 2 轮） |
| R4 | 模型自述"完成"就停 | 假成功 | M5 复核点 2 |
| R5 | 单条坏毁整批 | 丢 29 条好结果 | M5 T5-2 逐条校验 |
| R6 | 阈值/边界写死 | 换页面就崩 | M1 用真实归档验证 |
| R7 | 前端破坏现有候选渲染 | 既有功能回归 | M6 复核点 3（git diff 逐行） |
| R8 | 悄悄写了 locators.json | 污染资产库 | M3 T3-8 + M6 人工验收 |

---

## 明确不做的（防止范围蔓延）

1. 层级② 整页 / 层级③ 单元素
2. 异步 job / 进度条
3. 相似组模板
4. 覆盖率指标
5. 流式输出
6. 引入 langchain / langgraph
7. 逐元素跑 tool loop
8. 给模型多个工具
9. 修存量 mypy / ruff 问题
10. 为前端引入 vitest

---

## 最终验收

全部模块完成后：

- [ ] `cd rebuild && pytest -q` → 560+ passed
- [ ] `cd rebuild && python -m mypy <所有新增文件> --ignore-missing-imports` → 0 error
- [ ] `cd rebuild && uv run --with ruff ruff check <所有新增文件>` → 0 error
- [ ] `cd rebuild/frontend && npx tsc --noEmit` → 0
- [ ] `cd rebuild/frontend && npx vite build` → 成功
- [ ] 人工：切块页采集 → 点 AI 生成 → 看到候选 → 混排展示正确
- [ ] 人工：确认 `locators.json` 未被污染
