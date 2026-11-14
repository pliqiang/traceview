# M4 模型协议层

> **依赖**：无（只碰 HTTP）
> **被依赖**：M5（`chat_with_tools`）
> **预估**：9 个执行任务 + 1 个复核门禁
> **风险等级**：🔴 **最高** —— 改的是所有 AI 调用共用的传输层

---

## 目标

两件事，都改 `traceview/api/services_ai_provider.py`：

1. **新增截断检测**（不改 `chat()` 逻辑，只在解析后插一个判定）
2. **新增 `chat_with_tools()`**（与 `chat()` 完全独立实现）

---

## 铁律

| 规则 | 理由 |
|---|---|
| **不改 `chat()` 的任何现有分支** | 它有 3 个既有调用方 + 测试 |
| **`chat_with_tools()` 不与 `chat()` 共享请求构造** | 宁可重复几十行，也不要把老路径改坏 |
| 两协议的报文差异必须各自实现 | 5 处不同，硬套会 400 |

---

## 两协议报文差异（实测）

| | Claude `/v1/messages` | OpenAI `/v1/chat/completions` |
|---|---|---|
| 工具声明 | `tools[].input_schema` | `tools[].function.parameters` |
| 强制首轮 | `tool_choice: {"type":"tool","name":...}` | 无 / `"auto"` |
| 助手轮 | `content: [{type:"tool_use", id, name, input}]` | `tool_calls: [{id, function:{name, arguments}}]` |
| 回灌 | `{role:"user", content:[{type:"tool_result", tool_use_id, content, is_error}]}` | `{role:"tool", tool_call_id, content}` |
| 终止信号 | content 无 `tool_use` block | `finish_reason: "stop"` |

---

## 任务清单

### T4-1 加 `truncated` 错误类型

- [ ] `ERROR_KINDS` 增 `"truncated"`
- [ ] `ERROR_MESSAGES["truncated"] = "模型输出被 max_tokens 截断"`
- [ ] 测试：`ERROR_KINDS` 含 7 个成员；`ERROR_MESSAGES` 每个 kind 都有文案
- [ ] **回归测试**：原有 6 类（auth/rate/upstream/schema/network/bad_request）的
  文案与语义**逐字未变**

**验收**：回归测试断言老 6 类完全不变

---

### T4-2 Claude 加截断检测

- [ ] 在 `ClaudeProvider.chat()` 里，`data = resp.json()` **之后**、
  `raw = self._extract(data)` **之前**插入：

```python
if str(data.get("stop_reason") or "") == "max_tokens":
    return _err("truncated", "输出被 max_tokens 截断",
                raw=self._extract(data), secrets=secrets, usage=usage)
```

- [ ] **只插入，不改任何既有行**
- [ ] 测试：mock 返回 `stop_reason == "max_tokens"` → `error_kind == "truncated"`
- [ ] 回归测试：`stop_reason == "end_turn"` 走原路径

**验收**：两条测试通过 + `git diff` 只有新增行

---

### T4-3 ChatGPT 加截断检测

- [ ] 同上，在 `ChatGptProvider.chat()` 里插入：

```python
choices = data.get("choices") or [{}]
if str((choices[0] or {}).get("finish_reason") or "") == "length":
    return _err("truncated", "输出被 max_tokens 截断",
                raw=self._extract(data), secrets=secrets, usage=usage)
```

- [ ] 测试：`finish_reason == "length"` → `truncated`
- [ ] 回归测试：`finish_reason == "stop"` 走原路径

**验收**：同上

---

### T4-4 定义 `ToolSpec` 与 `ToolChatResult`

- [ ] 在 provider 模块顶部加：

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict          # JSON Schema

@dataclass
class ToolChatResult:
    final: dict | None = None
    turns: int = 0
    trace: list[dict] = field(default_factory=list)
    usage: ChatUsage = field(default_factory=ChatUsage)
    error: str | None = None
    error_kind: str | None = None
    stop_reason: str = ""     # all_hit / max_turns / error
```

- [ ] `__all__` 加这两个
- [ ] 测试：构造与默认值

**验收**：测试全绿

---

### T4-5 定义 `ToolProvider` 协议

```python
class ToolProvider(Protocol):
    def chat_with_tools(
        self, *, system: str, user: str | list,
        tools: list[ToolSpec], run_tool: Callable[[str, dict], dict],
        max_turns: int, timeout: float,
    ) -> ToolChatResult: ...
```

- [ ] `run_tool(name, args) -> dict` 是**回调**，由调用方注入（便于测试与解耦）
- [ ] 测试：`isinstance(ClaudeProvider(...), ToolProvider)` 为 True

**验收**：协议可被两个实现类满足

---

### T4-6 实现 Claude 的 `chat_with_tools()`

- [ ] **独立实现**，不复用 `chat()` 的 `_body`
- [ ] 循环：

```
for turn in range(max_turns):
    发请求（messages 累积）
    解析 content[]
    若没有 tool_use block → 视为终止，返回
    对每个 tool_use：调 run_tool(name, input) → 追加 tool_result 到 messages
```

- [ ] 累积 `usage`（每轮相加）
- [ ] `trace` 记录每轮的 tool 调用
- [ ] 超 `max_turns` → `stop_reason="max_turns"`
- [ ] 任何 HTTP/解析错误 → `_err` 语义，`stop_reason="error"`
- [ ] 测试（mock httpx）：
  - 1 轮就结束
  - 2 轮结束（第 1 轮有 tool_use，第 2 轮没有）
  - 3 轮仍未结束 → `stop_reason == "max_turns"`

**验收**：三条测试通过

---

### T4-7 实现 ChatGPT 的 `chat_with_tools()`

- [ ] 同上，但报文用 `tool_calls` / `role="tool"`
- [ ] `arguments` 是 **JSON 字符串**，要 `json.loads` 再用
- [ ] `tools[].function.parameters` 要过 `to_strict_schema`（OpenAI strict 要求）
- [ ] 测试：同 T4-6 三条 + 「arguments 是字符串」这条边界

**验收**：四条测试通过

---

### T4-8 报文形状断言测试

- [ ] 用 mock 捕获实际发出的 body，断言形状：

**Claude**：
- `body["tools"][0]["input_schema"]` 存在
- 第 2 轮 messages 里有 `{"role":"user","content":[{"type":"tool_result",...}]}`
- `tool_use_id` 与上一轮 `tool_use.id` **对应**

**ChatGPT**：
- `body["tools"][0]["function"]["parameters"]` 存在
- 第 2 轮 messages 里有 `{"role":"tool","tool_call_id":...}`
- `tool_call_id` 与上一轮 `tool_calls[0].id` **对应**

- [ ] 这是**唯一能把协议接错暴露出来**的测试，不能省

**验收**：两组断言通过

---

### T4-9 `chat()` 回归测试

- [ ] 断言改动前后 `chat()` 发出的 body **完全一致**
- [ ] 用固定输入 + mock，把 body 序列化后比对完整 JSON
- [ ] 覆盖两个协议
- [ ] 这是保护 NFR-3「不破坏既有资产」的关键测试

**验收**：两协议 body 逐字节一致

---

### T4-10 质量门禁

- [ ] `mypy traceview/api/services_ai_provider.py --ignore-missing-imports` → 0 error
- [ ] `ruff check` → 0 error
- [ ] `pytest tests/test_ai_provider.py -q` → 全绿（含新增）
- [ ] `pytest -q` → 560+ passed

**验收**：四条全过

---

## 🔍 复核门禁（subagent）

```
你是独立复核者。这是全项目**风险最高**的模块，请严格复核
rebuild/traceview/api/services_ai_provider.py。

必读：
- rebuild/docs/vibe/high-level-design.md（§4.4、§7 风险清单第 3/4 项）
- rebuild/docs/ai-locator-v3-plan.md（§6A.1 两协议差异、§6.0.2 截断）

必须实际验证：
1. 【最重要】跑 `git diff` 看这次改动。
   逐行判断：有没有**修改**既有行？只允许**新增**。
   把 diff 贴出来并逐一说明。
2. 现有 chat() 是否真的没变？
   自己构造一个假 body，对比改动前后的输出（或用 git stash 对比）。
3. 两协议报文：
   - Claude 的 tool_result 里 tool_use_id 是否对应上一轮？
   - ChatGPT 的 tool_call_id 是否对应？
   写个小脚本 mock httpx 捕获 body 验证。
4. 截断检测：mock stop_reason=max_tokens / finish_reason=length，
   确认 error_kind=="truncated"，且**不是** "schema"。
5. 老 6 类错误分类是否完全不变？逐一验证。
6. 有没有共享请求构造代码？如果 chat_with_tools 复用了 _body，
   判断这个复用是否安全（共享会不会让改一处影响另一处）。
7. mypy / ruff 自己跑。

返回 PASS / NEEDS_FIX（逐条 + 行号）/ BLOCKED。
不要改代码。
```

**门禁规则**：PASS → 进 M5；NEEDS_FIX → 修复重审（**最多 3 轮**，因为它风险最高）。
