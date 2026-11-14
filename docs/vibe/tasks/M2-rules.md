# M2 规则层（黑名单 + 可信度）

> **依赖**：无（纯函数，最先做）
> **被依赖**：M1（陷阱探测用黑名单）、M5（可信度打分）
> **预估**：8 个执行任务 + 1 个复核门禁

---

## 目标

两个**纯函数模块**，不碰 IO、不碰网络、不依赖其他新模块。
可以在 M1 之前独立完成并全绿。

---

## 任务清单

### T2-1 创建 `view/selector_blacklist.py` 骨架

- [x] 新建文件，模块 docstring 说明「为什么需要」：实测 `data-v-*` 有 37 种、
  覆盖 18% 元素，`div[data-v-2e98c9ce]` 命中 110 个
- [x] 定义 `DEFAULT_ATTR_PATTERNS`（6 条：`data-v-*`、`data-s-*`、`data-reactid`、
  `data-reactroot`、`__playwright`、`data-tv-`）
- [x] 定义 `DEFAULT_CLASS_PATTERNS`（3 条：`css-*`、`sc-*`、含长哈希）
- [x] 预编译成 `re.Pattern`（性能 + 避免每次编译）
- [x] `__all__` 按字母序

**验收**：`python -c "from traceview.view.selector_blacklist import DEFAULT_ATTR_PATTERNS"` 不报错

---

### T2-2 实现 `is_blacklisted_attr()` / `is_blacklisted_class()`

- [x] 两个函数签名 `(name: str) -> bool`
- [x] 空串返回 `False`（不是 `True`）
- [x] 用预编译正则 `fullmatch`，不是 `search`
- [x] 写测试 `tests/test_selector_blacklist.py`：
  - `data-v-2e98c9ce` → True
  - `data-v` → False（太短，不算哈希）
  - `data-auto` → False（这是**好**属性，不能误杀）
  - `__playwright_target__` → True
  - `""` → False

**验收**：`pytest tests/test_selector_blacklist.py -q` 全绿

---

### T2-3 实现 `selector_uses_blacklist()`

- [x] 从 selector 字符串里抽出所有 `[attr...]` 与 `.class`
- [x] 任一命中黑名单 → 返回 `True`
- [x] 测试：
  - `div[data-v-abc123]` → True
  - `div[data-auto="x"]` → False
  - `.css-1a2b3c` → True
  - `.file-name` → False
  - `//div[@data-v-abc123]` → True（XPath 也要能抽出）

**验收**：同上，测试覆盖 CSS 与 XPath 两种形态

---

### T2-4 创建 `view/confidence.py` 并实现 `basis_of()`

- [x] 新建文件，docstring 注明「与前端 `frontend/src/lib/locator.ts:161 basisOf` 逐条对齐」
- [x] 实现 7 种 basis 判定，**顺序必须与前端一致**：
  `testHook` → `id` → `positional` → `attribute` → `scoped` → `class`
- [x] 正则从 JS 版逐字翻译（`/\[\s*data-(testid|test|...)\s*[~|^$*]?=/`）
- [x] 测试：每种 basis 至少一正一反

**验收**：`pytest tests/test_confidence.py -q` 全绿

---

### T2-5 实现 `confidence_of()`

- [x] `BASE_SCORE` 表与前端完全一致：testHook 95 / id 90 / attribute 80 /
  class 70 / scoped 60 / positional 25 / template 90
- [x] 三条修正规则：长度 >60 扣 10；只有 tag 扣 25；深度 >2 每层扣 5
- [x] 结果夹到 `[0, 100]`
- [x] `why` 文案与前端一致（"测试钩子" / "唯一 id" / "受控属性" / "唯一 class" /
  "祖先作用域" / "只能靠位置" / "变量模板"）
- [x] 测试：至少 8 条用例，覆盖 7 种 basis + 修正规则

**验收**：同上

---

### T2-6 前后端一致性对拍测试

- [x] 在 `tests/test_confidence.py` 里加一个**参数化**用例
- [x] 表格固定 12 条真实 selector 及期望分数（从真实归档取）
- [x] 每条断言 `score` / `basis` / `why` 三者全等
- [x] docstring 说明：这张表是**契约**，前端改规则时两边必须同步改

**示例用例**：

| selector | 期望 score | 期望 basis |
|---|---|---|
| `[data-auto="goBack"]` | 95 | testHook |
| `#create-file` | 90 | id |
| `div:nth-of-type(2) > div` | 25 | positional |
| `div[title="V11"]` | 80 | attribute |
| `#page-left span` | 50 | scoped（60−10 长度） |
| `.file-name` | 70 | class |
| `div` | 40 | class（70−25−5? 按前端算） |

> ⚠️ **最后这条必须实际跑前端 `confidenceOf()` 得到真值再填**，不能猜。
> 用 `npx tsx` 或浏览器 console 跑。

**验收**：12 条全等

---

### T2-7 接入 `settings.py` 可配置黑名单

- [x] 在 `settings.py` 加两个字段：
  `ai_selector_attr_blacklist` / `ai_selector_class_blacklist`（JSON 数组字符串）
- [x] `selector_blacklist.py` 提供 `load_patterns(settings) -> tuple[list, list]`：
  默认 + 配置**追加**（不是替换）
- [x] 配置非法 JSON 时不崩，降级为只用默认 + 记 warning
- [x] 测试：配置追加生效；非法 JSON 不崩

**验收**：测试全绿

---

### T2-8 质量门禁

- [x] `python -m mypy traceview/view/selector_blacklist.py traceview/view/confidence.py --ignore-missing-imports` → **0 error**
- [x] `uv run --with ruff ruff check traceview/view/selector_blacklist.py traceview/view/confidence.py` → **0 error**
- [x] `pytest tests/test_selector_blacklist.py tests/test_confidence.py -q` → 全绿
- [x] `pytest -q`（全仓）→ **仍 560 passed 或更多**，无回归

**验收**：四条全过

---

## 🔍 复核门禁（subagent）

**M2 完成后，必须派一个独立 subagent 复核，通过才能进 M1。**

复核 subagent 的 prompt：

```
你是一个独立的代码复核者。请复核 rebuild/traceview/view/selector_blacklist.py
与 rebuild/traceview/view/confidence.py 的实现。

必读：
- rebuild/docs/vibe/proposal.md
- rebuild/docs/vibe/high-level-design.md（§4.2 接口定义）
- rebuild/docs/ai-locator-v3-plan.md（§7 可信度、§8 黑名单）

必须验证的 5 件事：
1. 黑名单能否真的挡住 data-v-*？用真实归档跑一遍：
   读 rebuild/traceview_data/archives/4c9bc87e153fee76/manifest.json
   构造 DomTree 后，问 div[data-v-2e98c9ce] 命中几个（应 >1）
2. confidence_of() 的 BASE_SCORE 与修正规则是否与前端
   frontend/src/lib/locator.ts:177 confidenceOf 完全一致？逐行对照。
3. 是否有"看起来对但实际不对"的测试？比如断言了自己实现的行为而不是契约。
4. 边界：空 selector、超长 selector、只有 tag、纯数字 class 分别返回什么？
5. mypy 与 ruff 是否真的 0 error？（自己跑一遍，不要相信报告）

返回格式：
- PASS：全部通过，附上你实际跑的命令与输出
- NEEDS_FIX：逐条列出问题 + 文件:行号 + 修复建议
- BLOCKED：无法验证（说明原因）

不要修改代码，只复核。
```

**门禁规则**：

- PASS → 进 M1
- NEEDS_FIX → 派原实现者修复 → 再复核（最多 2 轮）
- 2 轮仍 NEEDS_FIX → 停止，向用户报告
