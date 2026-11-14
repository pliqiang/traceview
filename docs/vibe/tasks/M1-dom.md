# M1 DOM 基础层

> **依赖**：M2（黑名单）
> **被依赖**：M5（建树 / 校验 / 陷阱 / 反馈）
> **预估**：10 个执行任务 + 1 个复核门禁

---

## 目标

把 Playwright 的 node-array 变成可查询的 lxml 树，并在此之上提供：
selector 分类求值、多模式陷阱探测、失败反馈组装。

**这是整个功能的地基**，M5 全部依赖它的正确性。

---

## 关键前置知识

**node-array 的形状**（`load_snapshot()` 返回的 `html` 字段）：

```python
['HTML', {}, ['HEAD', {}, ['META', {...}]], ['BODY', {}, 'text', ['DIV', {...}, ...]]]
#   ↑tag  ↑attrs ↓children（可以是字符串=文本节点，也可以是 list=元素）
```

**为什么必须共用一棵树**：lxml 每次 `fromstring` 产生新对象，
跨树比较 `is` 永远失败。而校验要用对象身份判断 `hits[0] is target`。
实测复用省 **237 倍**（37.5ms vs 0.159ms）。

---

## 任务清单

### T1-1 创建 `DomTree.from_node_array()`

- [ ] 新建 `traceview/view/dom_lxml.py`
- [ ] 实现 `_to_html(node) -> str`：递归把 node-array 转 HTML 字符串
  - 文本节点原样返回（**不转义**）
  - 元素节点：`<tag attr="v">children</tag>`
  - **跳过** `__playwright*` 属性（内部标记不进 DOM）
  - 属性值做 HTML 转义（`& < > "`）
- [ ] `from_node_array` 用 `lxml.html.fromstring()` 建树
- [ ] docstring 记录实测数据：6.8MB / 2529 节点 / 0.04s

**验收**：用真实归档 `4c9bc87e153fee76` 建树不报错

---

### T1-2 验证 HTML 还原正确性

- [ ] 测试：构造小 node-array（含嵌套、文本、特殊字符）→ 还原 → 断言
  - 元素数量一致
  - 属性值一致（含 `"` `<` `&`）
  - 文本内容一致
- [ ] 用真实归档验证：还原后 `len(tree.cssselect('*'))` 与 `build_nodes()` 的节点数**同一量级**
  （不要求精确相等，lxml 会补 html/body）
- [ ] 测试 `__playwright_target__` 属性**不出现在**输出 HTML 里

**验收**：测试全绿

---

### T1-3 实现 `css()` 与 `xpath()`

- [ ] `css(sel) -> list | None`：语法错返回 `None`（不是 `[]`）
- [ ] `xpath(sel) -> list | None`：同上
- [ ] **`None` 与 `[]` 必须严格区分**（docstring 说明：前者"不支持"，后者"没有"）
- [ ] 测试：合法 selector 返回 list；非法返回 None

**验收**：测试覆盖 `div`、`#id`、`.cls`、非法语法

---

### T1-4 实现 `select()` 统一分派

- [ ] `select(sel) -> (kind, hits)`，kind ∈ `{"css","xpath","invalid"}`
- [ ] 判定顺序：先看是否以 `//` 或 `(/` 开头 → xpath；否则试 css；都失败 invalid
- [ ] **`>>` 一律判 invalid**（Playwright 链语法，不是 CSS 也不是 XPath）
- [ ] 测试：
  - `div.file-name` → `("css", [...])`
  - `//div[@title="V11"]` → `("xpath", [...])`
  - `div >> nth=0` → `("invalid", None)`
  - `a[data-auto="x"] >> internal:control=enter-frame >> b` → `("invalid", None)`

**验收**：四条全对

---

### T1-5 实现 `patterns_of()`

- [ ] 返回该元素的朴素写法 `[(kind, pattern)]`
- [ ] 覆盖 5 类（**剔除裸 tag**——实测 60/60 全撞车，是噪音）：
  1. `tag.class`（取第一个 class）
  2. `.class`
  3. `tag.2class`（≥2 个 class 时）
  4. `attr[<name>]`：对 title/data-auto/name/role/aria-label/type **取第一个非空**
  5. `nth`：`:nth-of-type(n)`（有同 tag 兄弟时）
- [ ] 测试：构造已知元素，断言产出清单符合预期

**验收**：5 类各有测试

---

### T1-6 实现 `distinguishing_attrs()`

- [ ] 按优先级遍历 10 个属性，返回**能唯一命中该元素**的属性名列表
- [ ] 优先级：data-testid / data-test / data-cy / data-auto / id / title /
  name / role / aria-label / type
- [ ] 用 `tree.cssselect(f'{tag}[{a}="{v}"]')` 判唯一
- [ ] 转义属性值里的 `"`（否则构造出的 selector 语法错）
- [ ] 测试：11 个 `div.file-name` 元素，每个都应返回 `["title"]`

**验收**：真实归档实测通过

---

### T1-7 实现 `compute_traps()`

- [ ] 对每个元素试 `patterns_of()`，命中 >1 即记为陷阱
- [ ] 返回 `{key: {"kind","naive","hits","use"}}`，只记**第一个**撞车的模式
- [ ] 无陷阱的元素**不出现在 dict 里**（省 token）
- [ ] 单条 pattern 求值异常时跳过，不中断整批
- [ ] 测试 + 实测：
  - 11 个 `//div[@title]` 元素 → ≥10 个判出陷阱
  - 唯一 id 元素 → 不在结果里
  - 60 个元素耗时 ≤ 100ms

**验收**：三条实测数据达标

---

### T1-8 实现 `describe()`

- [ ] 输入节点列表，返回 `[{"text": str, "attrs": dict}]`
- [ ] `text` 取 `text_content()` 压缩空白后截断 40 字符
- [ ] `attrs` 只保留 title/data-auto/name/role/aria-label/id/type
- [ ] 测试：真实节点产出符合预期

**验收**：测试全绿

---

### T1-9 实现 `feedback_for()`

- [ ] 按失败类型产出可操作反馈：
  - `multi` → `{"status","hits","candidates": describe(hits[:8])}`
  - `wrong_target` → `{"status","you_matched": describe([hit]),"target_is": describe([target])}`
  - `invalid_syntax` → `{"status","rule": "..."}`（说明违反了哪条）
  - `miss` → `{"status","hint": "该 selector 在当前 DOM 上不存在"}`
- [ ] `hit` → `{"status":"hit","hits":1}`
- [ ] 测试：四种失败各一条
- [ ] 测试：`multi` 的 `candidates` 长度 ≤ 8

**验收**：测试全绿

---

### T1-10 质量门禁

- [ ] `mypy traceview/view/dom_lxml.py --ignore-missing-imports` → 0 error
- [ ] `ruff check traceview/view/dom_lxml.py` → 0 error
- [ ] `pytest tests/test_dom_lxml.py -q` → 全绿
- [ ] `pytest -q` → 560+ passed，无回归

**验收**：四条全过

---

## 🔍 复核门禁（subagent）

```
你是独立复核者。复核 rebuild/traceview/view/dom_lxml.py。

必读：
- rebuild/docs/vibe/high-level-design.md（§4.1 接口定义）
- rebuild/docs/ai-locator-v3-plan.md（§4.4 HTML 还原、§6A.2 陷阱、§6A.4 反馈）

必须实际验证（不许只看代码）：
1. 用真实归档 4c9bc87e153fee76 建树，然后：
   - div.file-name 命中几个？（应 11）
   - div[title="V11"] 命中几个？（应 1）
   把命令和输出贴出来。
2. 「共用一棵树」是否真的成立？
   连续两次 select('div[title="V11"]')，断言返回的节点对象是同一个（`is`）。
3. `>>` 是否被判 invalid？试 3 种形态：
   - div >> nth=0
   - a >> internal:control=enter-frame >> b
   - div:nth-of-type(2) > span（这个应该合法，不能误杀）
4. 陷阱探测：取 60 个元素跑 compute_traps，报告耗时与陷阱数。
   对照文档预期（≤100ms，46/60 左右）。
5. 有没有"测试断言了实现自己的行为"？抽查 3 个测试，判断它们锁的是契约还是实现。
6. mypy / ruff 自己跑一遍。

返回 PASS / NEEDS_FIX（逐条问题+行号）/ BLOCKED。
不要改代码。
```

**门禁规则**：PASS → 进 M3；NEEDS_FIX → 修复后重审（最多 2 轮）。
