# M6 前端层

> **依赖**：M5（HTTP 契约）
> **被依赖**：无
> **预估**：9 个执行任务 + 1 个复核门禁
> **验收方式**：`tsc --noEmit` + `vite build` + 人工点击（**不引入 vitest**）

---

## 前置确认

**仓库刻意没有前端测试框架。** `frontend/tests/template-locator.test.ts` 的注释写明：

> 本仓库前端刻意没有 vitest/jest（`package.json` 只有 typecheck/build），
> 为一个模块引入一整套框架不成比例。

**所以前端验收 = 类型正确 + 能构建 + 功能可点。** 不要新增测试依赖。

---

## M5 已交付的 HTTP 契约（照这个写类型，不要自己发明）

M5 已完成并提交（`9b454aa`）。四个端点：

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/ai/suggest/region` | 层级① 生成 |
| `GET` | `/api/ai/suggestions` | 读 `{page_key, archive_key?}` |
| `DELETE` | `/api/ai/suggestions` | 丢弃 `{page_key, archive_key, region_id?, key?}` |
| `GET` | `/api/ai/config` | 配置状态（供前端判开关） |

### 请求体（POST）

```python
class ElementIn:
    key: str                    # 前端生成，建议 "${regionId}:${index}"
    identity_sel: str           # 前端 stableSelector() 的结果
    tag: str
    text: str
    frontend_candidates: list   # 前端已算好的候选

class SuggestRegionBody:
    page_key: str
    archive_key: str
    region_id: str
    no_image: bool = False
    model: str = ""
    elements: list[ElementIn]   # 1..300
```

### 响应体（关键字段）

```python
{
  "written": int,               # 成功生成并落盘的条数
  "requested": int,             # 请求了几个（必须与 written 对照看）
  "batches": int,
  "turns": int,                 # 实际用了几轮（1-4）
  "stop_reason": str,           # all_hit / max_turns / error
  "usage": {"input_tokens", "output_tokens", "model"},
  "items": [                    # 成功落盘的（status 是 hit）
    {"key", "identity_sel", "selector", "kind", "confidence",
     "confidence_basis", "ai_why", "score_why", "verified": {...}}
  ],
  "rejected": [{"key", "reason", "selector", "hits"}],
  "missing": [str],             # 模型漏条
  "gave_up": [str],             # 模型主动放弃
  "unverified": [str],          # 轮数用尽的 key 列表
  "unverified_items": [         # ★ 落盘的明细（含 multi 的 hts）
    {"key", "identity_sel", "selector", "kind", "confidence",
     "confidence_basis", "verified": {"status", "hits", ...}}
  ],
  "warnings": [str],
  "trace": [...],               # 每轮 {turn, proposed, passed}
  "partition_key": str,
}
```

### ★ 三个前端必须知道的语义

**1. `multi` 在 `unverified_items` 里，不在 `items` 里**

`multi` = 命中多个元素。它**已落盘**（`unverified_items` 里保留真实的
`status="multi"` 与 `hits`），但桶归属算 `unverified`。

前端展示要按 `verified.status` 分支：
- `hit` → 绿色，普通候选
- `multi` → **黄色 + 「命中 N 个」**（`verified.hits` 有真实值）
- `unverified` → 灰色 + 「未校验」（模型没给出候选）

**2. 等式必须成立**

```
written + len(rejected) + len(gave_up) + len(unverified) == requested
```

前端可以用这个等式自检，不平说明后端有 bug。

**3. `stop_reason == "max_turns"` 不是错误**

它表示「4 轮用完了，但部分条目已落盘」。**不要**当失败提示用户，
应该显示「N 个已生成，M 个未通过」。

只有 `stop_reason == "error"` 才是真失败。

### 错误形状

```python
{"error": "机器码", "detail": "给人看的原因"}
```

机器码（前端按它分支）：
- `ai_disabled` → 503，AI 未配置
- `no_source_trace` / `region_not_found` / `region_ambiguous` / `no_elements` → 409
- `bad_request` → 400（`page_key` 非法等）

---

## 任务清单

### T6-1 加 TypeScript 类型

- [ ] `frontend/src/lib/api/types.ts` 追加：

```typescript
export interface AiSuggestionItem {
  key: string;
  identity_sel: string;
  selector: string;
  kind: "css" | "xpath";
  confidence: number;
  ai_why: string;
  verified: {
    evaluated: boolean;
    status: string;      // hit | multi | wrong_target | miss | invalid_syntax | unverified
    hits: number;
    same_target: boolean;
  };
  turns_used?: number;
}

export interface AiSuggestResponse {
  written: number; requested: number; batches: number;
  turns: number; stop_reason: string;
  usage: { input_tokens: number; output_tokens: number };
  items: AiSuggestionItem[];
  rejected: { key: string; reason: string; hits?: number; selector?: string }[];
  missing: string[]; gave_up: string[]; unverified: string[];
  warnings: string[];
}

export interface AiSuggestionsResponse {
  page_key: string;
  archive_key?: string;
  partition?: { items: AiSuggestionItem[] } | null;
  archives?: string[];
  revision?: number;
}
```

- [ ] `status` 用联合类型而不是 `string`（让 TS 帮你查漏）
- [ ] 验收：`tsc --noEmit` 通过

**验收**：类型检查通过

---

### T6-2 加 API client 方法

- [ ] `frontend/src/lib/api/client.ts` 追加 3 个方法
- [ ] **注意**：`request()` 有 8000 字符截断保护，大批响应要注意
  （参考 `trace_get_page_snapshots` 的分页处理）
- [ ] 验收：`tsc --noEmit` 通过

**验收**：类型检查通过

---

### T6-3 加 React Query hooks

- [ ] `frontend/src/lib/api/hooks.ts` 追加：

```typescript
export const aiKeys = {
  suggestions: (pageKey: string, archiveKey = "") =>
    ["ai-suggestions", pageKey, archiveKey] as const,
};

export function useAiSuggestions(pageKey: string, archiveKey = "") { ... }
export function useAiSuggestRegion() { ... }
```

- [ ] `useAiSuggestRegion` 成功后失效 `ai-suggestions` 前缀 + `pageElements`
- [ ] 验收：`tsc --noEmit` 通过

**验收**：类型检查通过

---

### T6-4 新建「AI 生成」按钮组件

- [ ] 新建 `frontend/src/components/pages/AiSuggestButton.tsx`
- [ ] Props：`pageKey`、`archiveKey`、`regionId`、`staged`、`onDone`
- [ ] **禁用条件**（三条都要，且 `title` 说清缺哪条）：
  1. 无 `regionId` → "先选中一个块"
  2. `staged.length === 0` → "先点采集，得到至少一个待保存元素"
  3. AI 未配置 → "先在设置里配置 AI Provider"
- [ ] 点击流程：构造 payload（`key` 用 `${regionId}:${index}`）→ 调 mutation
- [ ] 进行中显示「分析中…」+ 禁用
- [ ] 完成后显示结果摘要：「30 个中 27 个生成候选（2 轮）」
- [ ] 失败显示错误（含 `rejected` / `missing` 摘要）
- [ ] 验收：`tsc` + `build` 通过

**验收**：类型 + 构建通过

---

### T6-5 在切块工具条挂按钮

- [ ] `frontend/src/screens/Pages.tsx`：在工具条里引入 `<AiSuggestButton>`
- [ ] 传入当前 `regionId` 与 `staged`
- [ ] **不改**现有按钮的布局逻辑（只加一个）
- [ ] 验收：`tsc` + `build` 通过

**验收**：类型 + 构建通过

---

### T6-6 AI 候选混排进定位详情

- [ ] `frontend/src/components/pages/LocatorDetailPanel.tsx`
- [ ] 新增可选 prop：`aiCandidates?: AiSuggestionItem[]`
- [ ] 把 AI 候选转换成现有的 `LocatorCandidate` 形状**一起排序**
  （因为同一套 `confidence` 规则，可直接比较）
- [ ] 排序键：`confidence` 降序；同分时 AI 在前（便于发现）
- [ ] **不改**现有候选的渲染逻辑，只多渲染 AI 那几条
- [ ] 验收：`tsc` + `build` 通过

**验收**：类型 + 构建通过

---

### T6-7 AI 行加徽章与状态色

- [ ] 在候选卡片里，AI 那条多渲染：
  - `AI` 小徽章（`title` 显示 `ai_why`）
  - 按 `verified.status` 上色：
    - `hit` → 绿色
    - `multi` → 黄色 + 「命中 N 个」
    - `unverified` → 灰色 + 「未校验」
- [ ] `wrong_target` / `miss` / `invalid_syntax` → **不显示**（这些本来就不落盘）
- [ ] 验收：`tsc` + `build` 通过

**验收**：类型 + 构建通过

---

### T6-8 `from_ai` 来源字段贯通

- [ ] `frontend/src/lib/regions.ts`：`StagedLocator` 加可选字段
  `from_ai?: boolean`、`ai_suggestion_key?: string`
- [ ] 采集/保存流程里，若这条候选来自 AI，带上这两个字段
- [ ] **关键**：不改现有采集逻辑，只在"从 AI 候选采纳"这条新路径上传
- [ ] 验收：`tsc` + `build` 通过

**验收**：类型 + 构建通过

---

### T6-9 生成前过滤已采用元素

- [ ] 在 `AiSuggestButton` 构造 payload 前，过滤掉：
  `locators` 里 `from_ai === true` 且 `identity_sel` 与草稿匹配的元素
- [ ] 过滤后为空 → 按钮禁用 + 「这些元素都已有 AI 候选了」
- [ ] 验收：`tsc` + `build` 通过

**验收**：类型 + 构建通过

---

### T6-10 质量门禁

- [ ] `cd frontend && npx tsc --noEmit` → **退出码 0**
- [ ] `cd frontend && npx vite build` → **构建成功**
- [ ] 人工验证清单（写进 PR 说明）：
  - [ ] 无草稿时按钮禁用且提示正确
  - [ ] 有草稿点击后能看到"分析中"
  - [ ] 结果摘要数字对得上（`written`/`requested`）
  - [ ] 定位详情里 AI 候选与普通候选混排
  - [ ] `multi` 那条显示黄 + 命中数
  - [ ] `AI` 徽章悬停显示 why

**验收**：两条命令 + 人工清单

---

## 🔍 复核门禁（subagent）

```
你是独立复核者。复核 M6 的前端改动：
- frontend/src/lib/api/types.ts
- frontend/src/lib/api/client.ts
- frontend/src/lib/api/hooks.ts
- frontend/src/components/pages/AiSuggestButton.tsx（新）
- frontend/src/components/pages/LocatorDetailPanel.tsx
- frontend/src/screens/Pages.tsx
- frontend/src/lib/regions.ts

必读：
- rebuild/docs/vibe/high-level-design.md（§4.6）
- rebuild/docs/ai-locator-v3-plan.md（§12 前端改动）

必须实际验证：
1. 自己跑 `cd rebuild/frontend && npx tsc --noEmit`，贴出退出码。
2. 自己跑 `npx vite build`，贴出结果。
3. 【关键】检查有没有**破坏现有功能**：
   - 现有候选的渲染逻辑是否被改动？（应该只是"多渲染几条"）
   - 现有按钮布局是否被挤压？
   - `LocatorDetailPanel` 的原 prop 是否都还有默认值？
   用 `git diff` 逐行看，把可疑处列出来。
4. AI 候选的排序是否真的与普通候选**同一个 key**？
   如果用了两套排序，说明设计错了。
5. 禁用条件：三条是否都实现了？title 文案是否说清缺什么？
6. 有没有引入新的 npm 依赖？（不应该有）
7. 有没有加前端测试框架？（不应该有）
8. 类型里 status 是联合类型还是 string？应该是联合类型。

返回 PASS / NEEDS_FIX / BLOCKED。
不要改代码。
```

**门禁规则**：PASS → 全项目完成；NEEDS_FIX → 修复重审（最多 2 轮）。

---

## 人工验收（最后一步）

M6 复核通过后，需**人工**完成：

1. 启动服务：`cd rebuild && python run.py`（或既有启动方式）
2. 打开前端的切块页面
3. 选一个块 → 点采集 → 得到草稿
4. 点「AI 生成」→ 观察过程与结果
5. 检查定位详情里的混排展示
6. 确认 `pages/{page_key}/locators.json` **未被写入**（除 `from_ai`）

**人工验收不通过 → 回到对应模块修。**
