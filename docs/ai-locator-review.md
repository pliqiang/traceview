# 核心链路评审：trace 解析 → AI 定位

> 用途澄清（用户说明）：**这个系统的主用途是把 trace 解析出来喂给 AI，让 AI 看清页面、
> 定位元素**。所以判据不是"渲染好看"或"功能多"，而是三项：
>
> 1. **解析速度** —— AI 一次会话要连续读几十个快照
> 2. **解析正确性** —— AI 看到的东西必须与录制时一致
> 3. **给 AI 的页面数据是否"拼得完整"** —— 一次调用能拿到定位所需的全部上下文
>
> 本文件按这三项重新评分。上一版 `core-logic-review.md` 是按"通用 Web 平台"评的
> （47 分），那套判据对当前用途**偏了**：它把渲染性能、去重、标注覆盖率放在很高的
> 权重，而这些对"AI 定位"并不是第一位的。这一版重排。

---

## 0. 新评分（按 AI 定位用途）

| 维度 | 权重 | 得分 | 一句话判据 |
|---|---:|---:|---|
| **解析正确性**（AI 看到的是真的吗） | 35 | **12** | 32% 快照丢失、`log` 证据链全丢、元素与操作对不上 |
| **给 AI 的页面数据完整性**（一次调用够不够） | 30 | **11** | 只有元素列表，缺"点了哪个元素"、缺定位过程证据 |
| **解析与读取速度** | 20 | **15** | 热路径很快（1.6ms/次），冷启动有 4 个可消除的浪费 |
| **存储设计**（DB/磁盘分工） | 15 | **8** | DB/磁盘分工思路对，但两边同一处键错误 |
| **合计** | **100** | **46** | |

**46 分。**速度这一项是唯一及格的（75 分），因为它有缓存兜住；
**正确性和完整性两项合计 65 分只拿到 23 分** —— 这是主用途的直接扣分。

对比上一版 47 分：总分几乎一样，但**分布完全不同**。上一版把"元素去重丢 42%"
"标注映射 O(n³)"当成大问题，按你说明的用途，这两项权重应该下调
（去重对 AI 定位影响小，AI 本来就要看聚合后的清单）；而"元素清单缺关键字段"
"log 证据链缺失"在上一版只是小节，现在应该升为主项。

---

## 1. 速度：这一项设计基本是对的（15/20）

先给结论：**速度不是主要矛盾，现有缓存设计是合理且有实效的。**

### 1.1 实测（真实数据）

| 场景 | 耗时 | 判据 |
|---|---:|---|
| 单快照元素提取（冷） | 82.5 ms | 可接受 |
| 单快照元素提取（热缓存） | **7.1 ms** | 很好 |
| 30 个连续快照（冷） | 207.8 ms（6.9 ms/次） | 可接受 |
| 30 个连续快照（热） | **47.3 ms（1.6 ms/次）** | 很好 |
| `trace.network` 索引构建 | 8.7 ms | 很好 |
| 页面快照列表（含富化） | 0.1–5.8 ms | 很好 |

三层缓存（`trace_file_cache` / `prepare_cache` / `render_cache`）确实在工作，
热路径 1.6 ms/次意味着 AI 连续读 50 个快照只要 80ms。**这一点设计是做对的**：
DB 只存索引与元数据，快照正文放在 gzip 文件里按需解压 —— 这正是你说的
"数据库部分在磁盘，兼容大小和速度"。

### 1.2 冷却路径上的 4 处可消除浪费（不影响正确性，纯优化）

| # | 问题 | 实测 | 修法 |
|---|---|---:|---|
| P1 | 帧存储每帧重扫整份 `trace.trace` | 4 帧 233 ms（每帧 62ms 重扫 6.7MB） | 一次扫描建全部 frame 索引，**4x** |
| P2 | 元素提取跑两遍只为比元素数量 | 4.4ms → 18.3ms（**4.13x**） | 只在检测到 compact ref 时二次展开 |
| P3 | `map_locator_selectors` O(标注×locator×元素) | 50×100×272 = **3,161 ms** | 预建 selector→元素索引，转线性 |
| P4 | 大快照单帧构建 | 780 ms（15 个 ~7MB 快照） | 同 P1 |

**P3 是唯一真正的性能炸弹**，但它的触发条件是"页面有几十个标注 + 几十个 locator"，
在 AI 定位场景里通常不满足（AI 是读元素，不是遍历 locator 库）。
按你的用途，P3 优先级应该低于正确性。

### 1.3 速度项的一个隐患

渲染缓存 `render_cache_max = 128`（条目数），实测单个大快照 HTML 是
**7,066,982 字符 ≈ 7MB**。128 × 7MB = **最坏 909MB 常驻**。
当前没爆是因为大快照少（437/537 行 < 1MB），但这是**按条目数而非字节数**淘汰
的设计，AI 连续读大页面时会爬升。建议加字节预算（如 256MB）。

---

## 2. 正确性：主用途的直接扣分点（12/35）

### 2.1 快照丢失 32% —— AI 看到的是"跳帧"的页面

```python
# schema.py:112   UNIQUE(trace_key, action_key, phase, frame_id)     ← 少 time 维度
# importer.py:225 ON CONFLICT(...) DO UPDATE                          ← 于是覆盖
# storage.py:207  frames/{frame_id}/{phase}.json.gz                   ← 同一错误
```

实测 trace 1：240 条 → 入库 **162** 条，`input` 阶段 **92 → 14**。

**对 AI 定位的直接影响**：AI 想追溯"输入过程中页面怎么变"，从第 14 步往后
`input` 快照就断了；子帧更严重——**20 条 DB 行共享 1 个物理文件**，
读第 5 步拿到的是第 20 步的 iframe DOM。

这不是"少几个快照"，是 **AI 拿到的时间线是错的**。

### 2.2 `log` 事件全丢 —— AI 排查失败时没有证据链

Playwright 的 `log` 事件是**定位过程的完整记录**：

```json
{"type":"log","callId":"call@17","time":4991.9,
 "message":"waiting for locator(\"input[id='email_input'],...\").first to be visible"}
{"type":"log","callId":"call@17","time":5048.4,
 "message":"  locator resolved to visible <input type=\"text\" name=\"account-input\" ...>"}
```

实测 trace 1 有 **315 条**，trace 2 有 **236 条**。`parser.py` 没有 `log` 分支，
一条不入库。

实测后果（真实失败案例）：

```
trace 5a02c4ee seq=21 click  error=Timeout 5000ms exceeded.
  selector: //li[@role='menuitem' and @title='自动化测试挂载系统_W5Ihfs'] >> nth=0
  可用证据: trace_events 中 log=0  console=0
```

**AI 只能看到 "Timeout 5000ms exceeded"，看不到"它尝试匹配什么、匹配到了几个、
为什么没等到"**。这是 `console` 和 `dialog` 都有专门 handler、`log` 却没有的
遗漏 —— 不是设计取舍。

**这一条是 AI 定位场景里性价比最高的修复**：不改表结构（`trace_events` 已够用），
只加一个 parser 分支 + 重导入。

### 2.3 元素清单与"这一操作点了哪个元素"对不上

实测 trace 中记录的 Playwright selector 与我们生成的元素 selector：

```
action click
  trace 记录: #create-file
  我们生成: div#create-file.lv-btn.primary-btn.el-dropdown-selfdefine   ← 存在，但字符串不同
  精确匹配: False

action click
  trace 记录: #page-left > div:nth-of-type(2) > div > ... > span > span
  我们生成: 272 个元素里精确匹配 0 个
```

**含义**：`trace_get_snapshot_elements` 返回的是一份"整个页面的元素清单"，
**没有标记哪一个才是这一步操作的目标**。AI 拿到 272 个元素后，
只能靠 `actions.selector` 与清单里的 selector 做字符串比对 —— 而两者
格式从来不一致（我们生成的是 CSS 类拼接，trace 里记录的是 Playwright 路径）。

`data-trace-action-target` 这个属性**只在 HTML 渲染路径里注入**（
`_shared.py:150`），**元素清单路径完全没有它**。

这是"给 AI 的页面数据不完整"最典型的一处：**该有的关联没做**。

### 2.4 `api_name` 在新 trace 上恒空，`title` 被丢弃

| zip | before 事件 | 含 `apiName` |
|---|---:|---:|
| Playwright 1.61（`5a02c4ee` / `53bb7b12`） | 42 / 69 | **0 / 0** |
| 旧格式（`b4a30bc5` / `32e052e5`） | 4 / 8 | 4 / 8 |

真实字段是 `class: "Frame"` + `method: "click"`。
`title`（如 `"Double click"`）42 条里有 5 条，`actions` 表**没有这个列**。

对 AI 的影响：操作列表里显示 `click` / `waitForTimeout` / `__waitInfo__`，
AI 无法区分"用户点了按钮"和"框架在等待"。实测 trace 1 的 42 个操作中
**31 个是框架噪声**（`waitForTimeout`×8、`screenshot`×7、`evaluateExpression`×5、
`__waitInfo__`×4 …），只有 **11 个是真实用户操作**。AI 拿到 42 条，得自己猜。

### 2.5 页面快照排序退化为导入顺序

`page_snapshots.timestamp` **257 行全 NULL**，却参与 `ORDER BY timestamp DESC`。
实测同一页面返回 `[69, 69, 68, 68, 67...]` —— **倒序**；
跨 trace 时按"哪个先导入"排，与时间无关。

AI 想按时间顺序理解用户路径，拿到的是乱的。

---

## 3. 给 AI 的页面数据完整性（11/30）

这是**最该改但最容易被忽略**的一项。你要求"调用时拼凑给完整的页面数据"，
现在的实现是**拼了一半**。

### 3.1 现状：AI 一次能拿到什么

| 工具 | 返回 | 实测大小 | 缺什么 |
|---|---|---:|---|
| `trace_get_snapshot_elements` | `{items: [{tag, selector, text, attrs}]}` | 272 元素 = **51KB** / detailed 76KB | 哪个是操作目标、是否可见、在页面什么位置 |
| `trace_get_snapshot_html` | 渲染后 HTML 截断 | 80KB（**截断，非闭合**） | 见 §3.2 |
| `trace_get_page_elements` | 元素 + 标注合并 | 类似 | 标注状态有，操作关联没有 |
| `trace_list_actions` | 操作列表 | 42 条 = 15KB | 真实 selector 有，但 `api_name` 空、无 title |
| `list_trace_events` | console/dialog | **log=0** | 定位过程全缺 |

### 3.2 HTML 工具返回的是"半个不闭合的文档"

实测 `trace_get_snapshot_html(max_chars=80000)`：

```
完整 HTML 7,066,982 字符 → 返回 80,000（截断）
开标签 20 / 闭标签 1  → 不闭合
内容结尾: '...el-steps--simple { paddin'   ← 硬切在 CSS 中间
```

`clean=True` 后仍不闭合：

```
clean 后 476,245 字符 → 返回 80,000（仍截断）
开标签 394 / 闭标签 366 → 不闭合
内容结尾: '...Q14.569180190734864,14.043210381469727,14.626320190734862,13.9'  ← 切在 SVG path 里
```

**为什么这样对 AI 有害**：LLM 拿到的是"文档开头 + 半截 SVG path"，
既看不到页面主体，也无法判断结构是否完整。

### 3.3 更根本的问题：80KB 里 98% 是噪音

实测 clean 后 80KB 窗口的构成：

| 内容 | 占比 |
|---|---:|
| SVG `<path d="...">` 数据 | 48% |
| `<g>` / `<symbol>` / `<circle>` / `<rect>`（图标） | 大部分剩余 |
| **可见文本** | **2.2%（1,794 字符）** |

也就是说：**AI 花了 80KB context，只换到 1.8KB 可读文本**，
而这 1.8KB 开头是 `"联想Filez 若等候太久，请 刷新 重试"` ——
真正要看的页面主体根本没进入窗口。

**这是"拼凑完整页面数据"这件事上最严重的设计缺陷**：截断策略是
"从开头切 N 个字符"，而开头是 `<head>` + 内联 CSS + 图标 sprite。

### 3.4 元素清单的定位可用性

实测 272 个元素：

| 指标 | 数值 | 对 AI 的含义 |
|---|---:|---|
| 唯一 selector | 109 | 163 个元素与别人重名 |
| 重复 selector | 18 个（最大 ×19） | AI 无法区分"第 3 行的锁"和"第 7 行的锁" |
| 无任何文本 | 161（59%） | 只有 `span.el-tooltip.lock-icon`，不知道是什么 |
| 有可读标识（id/name/aria/placeholder） | 64（**24%**） | 只有 1/4 能让 AI 认出控件 |
| `span`+`div`+`i`+`svg` | 225（**83%**） | 真表单控件只有 `input`×1、`button`×2 |

**结论**：272 个元素里，能让 AI 明确定位的约 **47%**（有文本或可读标识），
其中真正可唯一定位的更少。**清单看起来很大（51KB），信息密度却很低。**

### 3.5 关键缺失：操作目标未标记

AI 的实际任务通常是"这一步点击的是哪个元素，给它的 selector 打标注"。
当前的流程是：

```
trace_list_actions      → 拿到 actions[i].selector（Playwright 原始路径）
trace_get_snapshot_elements → 拿到 272 个元素（我们生成的 CSS 类拼接）
   ↓
AI 需要自己把两者对上 —— 而两者格式不同，实测精确匹配率 ≈ 0
```

**正确做法**：`trace_get_snapshot_elements` 应该在返回时就把
"本 action 的目标元素"标出来（用 `actions.selector` 在 DOM 里求值，
或至少给出 `matched_count` + 候选），并可附带 `element_index`。
现在这个关联在 DB 里有（`actions.selector` + `actions.point_x/y`），
**只是没在返回里拼上去**。

### 3.6 已有的、却没用上的数据

| 数据 | 在哪 | 是否给 AI |
|---|---|---|
| `actions.point_x/point_y`（点击坐标） | DB 有值 | 元素清单里没有、HTML overlay 才有 |
| `actions.selector`（真实 Playwright selector） | DB 有值 | actions 列表里有，但元素清单里没关联 |
| `actions.error` | DB 有值 | actions 列表里有 |
| `log` 事件（定位过程） | **zip 里有，未入库** | 完全没有 |
| `input.inputSnapshot` | **zip 里有，未入库** | 完全没有 |
| `page_snapshots.timestamp` | DB 列存在，值全 NULL | 影响排序 |
| `snapshots.captured_at` | DB 列存在，值全 NULL | 可给 AI 时间线 |

**这六项里有五项是"数据已经在手边，只是没拼进返回"。**
这是本节最值得做的改进 —— 成本低、收益直接。

---

## 4. 存储设计评点（8/15）

### 4.1 思路是对的

你说的"数据库部分在磁盘、兼容大小和速度"，落地形态：

```
DB    actions / snapshots（元数据 + storage_ref）
磁盘  traces/data/{trace_key}/trace.trace、trace.network、resources/
      traces/data/snapshots/{trace_key}/...（gzip 正文）
```

这个分工是对的：DB 只放能快速索引的元数据，正文按需从 gzip 解压。
实测热路径 1.6ms/次证明了它有效。

### 4.2 但两条"键"都错了

同一处设计错误落在 DB 和磁盘两侧：

| 侧 | 键 | 后果 |
|---|---|---|
| DB | `UNIQUE(trace_key, action_key, phase, frame_id)` | 丢 32% 行 |
| 磁盘 | `frames/{frame_id}/{phase}.json.gz` | 20 行共享 1 文件 |

**"快照的身份"没有定义清楚** —— 缺的是时间/序号维度。
因为它错了，才需要 §1.2 里的 P1（`_load_from_trace_trace` 回读原始 trace）
这个补丁来兜底；也因为它错了，AI 看到的时间线是跳帧的。

**修这一处，同时解决正确性和 P1 性能问题。**

### 4.3 两个全 NULL 的时间列

| 列 | 行数 | 全 NULL | 影响 |
|---|---:|---|---|
| `page_snapshots.timestamp` | 257 | 是 | ORDER BY 失效（§2.5） |
| `snapshots.captured_at` | 537 | 是 | 无法给 AI 时间线 |

`actions.captured_at_epoch_ms` **有值**，只是没有映射过去。

---

## 5. 建议：按对 AI 定位的影响排序

### 第一优先：让 AI 看到真的东西（正确性）

| # | 改动 | 影响 | 成本 |
|---|---|---|---|
| **A1** | 修快照唯一键（加 `snapshot_seq`/`timestamp`）+ 子帧路径 | 消除 32% 丢失；消除 20 行共用 1 文件 | 迁移 + 全量重导入 |
| **A2** | `log` 事件入库（`trace_events` 已有表，加 parser 分支） | 失败排查从"没有证据"到"完整定位过程" | 低（不改表） |
| **A3** | `page_snapshots.timestamp` 回填（从 `actions.captured_at_epoch_ms`） | 时间线排序正确 | 低 |
| **A4** | `actions` 加 `title`，`api_name` 改由 `class+method` 派生 | AI 能区分用户操作 vs 框架噪声（31/42） | 中 |

A1 和 A2/A3/A4 共用**一次全量重导入**，应该一起做。

### 第二优先：把已有数据拼进返回（完整性，成本最低）

| # | 改动 | 效果 |
|---|---|---|
| **B1** | `trace_get_snapshot_elements` 标记"本 action 的目标元素" | AI 不用自己比对 selector（当前精确匹配率≈0） |
| **B2** | 元素清单补 `is_visible`、`point_x/y`、`bbox` | AI 能判断"可见吗、在哪" |
| **B3** | `trace_get_snapshot_html` 改为**结构化裁剪**：先剥 SVG path / 图标 sprite / 内联 CSS，再按 DOM 结构截，并保证标签闭合 | 同样 80KB 从 2.2% 有效信息提升到主体内容 |
| **B4** | `trace_list_actions` 默认过滤框架噪声（或加 `noise=true` 标记） | 42 条 → 11 条真实操作 |
| **B5** | 新增"一次调用拿全"的工具：给定 action_key，返回 `{action, target_element, elements, nearby_text, related_logs, related_network}` | 直接兑现"调用时拼凑完整页面数据" |

B1–B5 **全部不需要改表、不需要重导入**，是投入产出比最高的部分。
B3 尤其关键：它决定 AI 到底能不能"看见"页面。

### 第三优先：性能（当前不是瓶颈）

| # | 改动 | 收益 |
|---|---|---|
| C1 | 帧存储一次扫描建全部 frame（替代 P1 每帧重扫） | 冷启动 4x |
| C2 | 去掉元素提取的"跑两遍比大小"（P2） | 4.13x |
| C3 | `map_locator_selectors` 建索引（P3） | 3.2s → 线性 |
| C4 | 渲染缓存加字节预算（替代条目数） | 防 909MB 常驻 |

C1 会随 A1 一起自然消失（不再需要回读原始 trace）。

---

## 6. 一句话结论

> **速度已经合格（热路径 1.6ms/次），存储思路也对（DB 索引 + 磁盘正文）；
> 问题在"给 AI 的东西"：时间线缺 32%、定位过程证据 0 条、
> 操作目标没标、80KB HTML 里 98% 是图标和 CSS。**
>
> 最高性价比的动作不是重构存储，而是**把已经躺在 DB 和 zip 里的数据拼进返回**（B1–B5），
> 其次是**让快照身份有定义**（A1，顺带修掉 32% 丢失和 P1 重扫）。
> 存储层重构只在 A1 这一次是必要的 —— 而且它同时解决正确性和性能两件事。

---

## 附：本次实测所用命令的判定依据

| 结论 | 实测方式 |
|---|---|
| 32% 丢失 | 独立调 `parse_trace_zip` 对 6 个 zip，与 DB 行数比对 |
| `log` 315 条 | 解压 zip 逐行统计 `"type": "log"` |
| 80KB 有效信息 2.2% | 渲染大快照 → `strip_html_style_noise` → 切片 → 去标签统计文本占比 |
| 元素 47% 可用 | 遍历 272 元素，判"有文本或 id/name/aria/placeholder" |
| 目标元素匹配率 0 | 取 `actions.selector`，与元素清单 selector 精确比对 |
| 热路径 1.6ms/次 | 30 个连续快照，冷/热各跑一遍 |
| 排序退化 | 直接查 `page_snapshots` 的 `ORDER BY timestamp DESC, id DESC` 结果序列 |
