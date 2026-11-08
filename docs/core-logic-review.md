# 核心逻辑评审：解析 trace 与页面调用返回

> 范围：**只评"解析 trace 文件"与"页面调用返回"两条主线的逻辑与存储**，
> 不涉及外部调用方式（REST/MCP/CLI）。
> 方法：真实 trace 文件（6 个 zip，含 9.3MB / 19.6MB）+ 真实库 + 独立复跑，
> 每个数字都在本机跑出来过。
> 结论先行：**这两条主线都存在"数据在正确性层面已经缺失"的问题，
> 不是性能问题，优化救不回来，需要重构。**

---

## 0. 评分

| 维度 | 分值 | 得分 | 判据 |
|---|---:|---:|---|
| **解析层数据完整性** | 25 | **9** | 真实 trace 快照丢失 32%；`api_name` 恒空；`log` 事件全丢 |
| **快照存储模型** | 20 | **7** | 两处唯一键选错（缺时间维度），子帧文件互相覆盖 |
| **页面返回正确性** | 20 | **11** | 元素去重误合并 42%；页面快照排序退化为导入序 |
| **页面返回性能** | 15 | **7** | 帧存储每帧重扫 trace.trace（233ms/4 帧）；标注映射 O(n×m×k)=3.2s |
| **缓存与失效** | 10 | **6** | 缓存键设计合理，但导入后不失效、无字节上限 |
| **代码组织** | 10 | **7** | 结构清晰，但中间层与双重提取存在 |
| **合计** | **100** | **47** | |

**47/100 — 主线不可靠。**

这个分数的含义不是"代码写得差"（分层、命名、注释都相当好），
而是**核心功能在真实数据上给出的结果是错的**。1777 个测试全绿之所以没发现，
是因为测试用的都是自造的、格式正确的迷你 trace，而真实 Playwright trace
的关键特征（同 call 同 phase 多次快照、增量 diff、无 apiName、有 log 事件）
没有一条进入测试样本。

---

## 1. 解析层：数据在入库时丢失 32%

### 1.1 实测

| trace | 解析产出快照 | 唯一键去重后 | DB 实存 | 丢失 | 丢失率 |
|---|---:|---:|---:|---:|---:|
| 1（`5a02c4ee`，Playwright 1.61） | 240 | 162 | 162 | **78** | **32%** |
| 2（`53bb7b12`） | 341 | 340 | 340 | 1 | 0% |
| 4 / 6 / 8 | 13 / 15 / 7 | 同 | 同 | 0 | 0% |

只有 trace 1 触发，但它是最典型的真实录制（9.3MB，4 个 frame，42 个操作）。
丢的全是 `input` 阶段：**92 → 14**。

### 1.2 根因：唯一键缺时间维度

```python
# backend/db/schema.py:112
UNIQUE(trace_key, action_key, phase, frame_id)

# backend/pipeline/importer.py:225
ON CONFLICT(trace_key, action_key, phase, frame_id) DO UPDATE SET ...
```

Playwright 的 frame-snapshot 是**按时间戳递增的序列**，同一个
`(call, phase, frame)` 可以出现几十次（每次 DOM 变动一次）：

```
input@call@111：81 条 = 3 个 frame × 27 次，timestamp 从 42210 到 56601 各不同
```

键里没有 timestamp，于是 27 条互相覆盖，`DO UPDATE` 只留最后一条。
`after` / `before` 恰好一条对一条，才"侥幸"没丢。

**这不是"偶发"**：任何含打字、拖拽、连续输入的 trace 都会触发。

### 1.3 同根的第二处：子帧文件路径也缺时间维度

```python
# backend/data/storage.py:207
def frame_snapshot_ref(trace_key, frame_id, phase):
    return f"snapshots/{trace_key}/frames/{safe(frame_id)}/{phase}.json.gz"
```

实测 trace 1 的两个子帧目录各只有 **3 个文件**（before/after/input），
而 DB 里对应 `(frame_id, phase)` 有 19–20 行：

```
frame@01c927  after : 磁盘文件=1 个  内容=after@call@113   DB 行数=20
frame@01c927  before: 磁盘文件=1 个  内容=before@call@113  DB 行数=19
```

即 **20 行共享同 1 个物理文件**，读第 5 步拿到的是第 20 步的 DOM。

### 1.4 现在的补救是"回读原始 trace"

`snapshot_storage._load_from_trace_trace()`（:78）在构建帧存储时不读 DB，
而是**重新扫一遍 `traces/data/{trace_key}/trace.trace`** 来对齐 delta 索引。
这说明设计者已经察觉磁盘不足，但补救方式是绕过存储层，而不是修存储层 ——
代价见 §3.1（每帧一次全量重扫）。

---

## 2. 解析层：三个字段系统性丢失

### 2.1 `api_name` 在新格式 trace 上恒为空

```python
# backend/pipeline/parser.py:380
"api_name": data.get("apiName") or "",     # 新格式没有这个键
```

| zip | before 事件 | 含 `apiName` |
|---|---:|---:|
| `5a02c4ee`（Playwright 1.61） | 42 | **0** |
| `53bb7b12` | 69 | **0** |
| `b4a30bc5` / `32e052e5`（旧格式） | 4 / 8 | 4 / 8 |

真实字段是 `class: "Frame"` + `method: "click"`，没有 `apiName`。
`api_name` 有 6 处消费方（`ai_flow_service`、`failure_fix`、
`insights_failure_summary`、`trace_diff`、`search_service`），多数写了
`or method` 兜底，但 `search_service.py:159` 的 `api_name LIKE ?` 检索维度
在新 trace 上**永不命中**。

### 2.2 `title` 被丢弃

42 条 before 事件里有 5 条带人类可读标签（`"Double click"`、
`"Wait for event frame.wait_for_load_state"`）。`actions` 表**没有 title 列**，
解析器也不读。UI 上只能显示 `click` / `dblclick` 这种原始方法名。

### 2.3 `log` 事件全部丢弃

Playwright 的 `log` 事件是**定位器解析的完整证据链**：

```json
{"type":"log","callId":"call@17","time":4991.9,
 "message":"waiting for locator(\"input[id='email_input'],...\").first to be visible"}
{"type":"log","callId":"call@17","time":5048.4,
 "message":"  locator resolved to visible <input type=\"text\" ...>"}
```

实测 trace 1 有 **315 条**，trace 2 有 **236 条**。`parser.py` 没有 `log` 分支，
一条都不入库。这直接导致"为什么这一步失败/等了多久/匹配到哪个元素"无从回答。

对比：`console` 和 `dialog` 有专门 handler（`_handle_console` / `_handle_dialog`）
并写入 `trace_events` 表，`log` 却完全没处理 —— 这是**遗漏，不是取舍**。

### 2.4 `input.inputSnapshot` 被丢弃

```json
{"type":"input","callId":"call@19","inputSnapshot":"input@call@19","point":{...}}
```

`_handle_input()` 只取 `point`，`inputSnapshot` 字段无视。
该字段正是 §1.2 里那些被覆盖的输入中间态快照的指针。

---

## 3. 页面返回：正确性与性能双问题

### 3.1 帧存储每帧重扫一次 trace.trace

```
trace.trace 6.7MB / 1009 行 → 裸扫一遍 62ms
4 个 frame 各建一次 → 233ms（每次都完整重扫）
大快照 trace（15 快照）单帧构建 → 780ms
```

`FrameSnapshotStorage._load()` → `_load_from_trace_trace()` 每次调用都
`open()` + 逐行 `json.loads` 全文件，然后按 `frameId` 过滤。
4 个 frame = 4 次完整解析同一份 6.7MB 文本。

### 3.2 元素提取做了两遍

```python
# snapshot_element_extractor.py:74-80
working = prepare_snapshot_for_use(...)
prepared_elements = _collect_elements_from_root(working.get("html"), detailed)
raw_elements     = _collect_elements_from_root(original.get("html"), detailed)
if len(raw_elements) > len(prepared_elements):
    return raw_elements
return prepared_elements
```

**两棵树都完整遍历，只为比较元素数量，然后丢掉一份。**
实测 4.4ms → 18.3ms，**4.13 倍**。注释说"compact 展开偶发截断 DOM"——
用"多跑一遍再比大小"来兜底，属于用成本换正确性且没有验证机制。

### 3.3 元素去重丢掉 42%，且合并的是不同 DOM 节点

```python
# page_elements.py:81
key = (item.get("selector") or "", (item.get("text") or "")[:80])
```

实测：

```
原始 272 元素 → 去重后 158，丢失 114 (42%)
重复组 11 个，最大一组 ×19：
  span.el-tooltip.edit-ol-icon     ×19（19 个不同文件行上的图标）
  span.el-tooltip.lock-icon        ×19
  div.file-area.action-undefined   ×19
```

这些是列表里 **19 个不同行**的图标，被合并成 1 个（并标记 `occurrence_count: 19`）。
用户/标注只能看到 1 个，无法区分"第 3 行的锁"和"第 7 行的锁"。

**更深一层**：实测 272 个元素只产出 **109 个唯一 selector**，
其中 **18 个 selector 指向多个节点** —— 也就是说 `build_selector()`
（`snapshot_dom_renderer_selectors.py:109`）产出的 selector
**在 Playwright 语义下不足以唯一定位**，需要 `>> nth=N`。
而这个 selector 是标注体系的**主键**（`element_annotations.current_selector`）。

### 3.4 标注映射是 O(标注 × locator × 元素)

```python
# selector_match.py:227-237
for loc_sel in locator_selectors:
    matched = [el for el in elements
               if locator_covers_element(loc_sel, el)
               and selector_matches_element(ann_sel, el)]
```

实测（272 元素）：

| 标注 × locator | 耗时 |
|---|---:|
| 5 × 10 | 55 ms |
| 20 × 50 | 639 ms |
| 50 × 100 | **3,161 ms** |

这段在 `list_page_elements()` 里**每次调用都跑**，而它被
`api/pages.py`、`coverage_service`、`query_service`、`mcp facade` 共 13 处调用。
单页未标注元素接口实测 **138ms（仅 3 个结果）**。

### 3.5 页面快照排序退化为导入顺序

```sql
-- snapshot_repository.py:291
ORDER BY ps.timestamp DESC, ps.id DESC
```

而 `page_snapshots.timestamp` **257 行全为 NULL**（`upsert_page_snapshot`
永远传 `None`）。SQLite 对全 NULL 排序时退化为 `id DESC`：

```
page 11: 序列 [69, 69, 68, 68, 67, 67 ...]  ← 最后一步在最前
跨 trace 聚合时：trace 32e0 的 call@5..1 排在 53bb 的 call@33 前面（按导入倒序）
```

UI 上快照列表是**倒序**的，且跨 trace 混合时按"哪个先导入"排，与时间无关。
这解释了为什么"页面返回"看起来像随机的。

### 3.6 同一列 `snapshots.captured_at` 也恒为 NULL

537 行全 NULL。解析器其实**有** `captured_at_epoch_ms`（来自 `wallTime`），
写进了 `actions` 表，但没有映射到 `snapshots.captured_at`。

---

## 4. 缓存与静态资源

### 4.1 导入完成后不失效任何缓存

`importer.py` 全文**没有** `invalidate_trace` 调用。失效只发生在
`snapshot_backfill`、`project_service`（删项目）、`trace_service`（删 trace）。

缓存键含 `storage_ref`，所以"内容变了但 ref 没变"（同一 action 重导入）
会命中**旧内容**。而 `storage_ref = snapshots/{trace_key}/{action_key}/{phase}.json.gz`
在重导入同一 trace 时**路径不变**。

### 4.2 渲染缓存无字节上限

```python
render_cache_max: int = 128      # 条目数
```

实测单个大快照 HTML = **7,066,982 字符**（约 7MB）。
128 条 × 7MB = **最坏 909MB 常驻**，且 `LRUDict` 只按条目数淘汰。

### 4.3 静态资源每次全量读盘

```python
# resource_service.py:20
return res_path.read_bytes(), mime
```

实测 3.3MB 的 JS 每次请求读 3.3MB 到内存再返回，无 `FileResponse`、
无 `sendfile`、无流式。浏览器加载一个快照页面会并发拉几十个资源，
每个都完整进内存一次。缓存头倒是设了 `immutable`，缓解但不解决首屏。

---

## 5. 数据库存储评点

| 项 | 现状 | 判断 |
|---|---|---|
| `snapshots` 唯一键 | `(trace_key, action_key, phase, frame_id)` | **错**，缺 timestamp → 丢 32% |
| 子帧文件路径 | `(trace_key, frame_id, phase)` | **错**，同上 → 20 行 1 文件 |
| `page_snapshots` 唯一键 | `(page_id, trace_key, snapshot_name)` | 丢子帧行（340→142），但有 `snapshots` 表兜底，影响可控 |
| `page_snapshots.timestamp` | 全 NULL 且参与 ORDER BY | **错**，排序失效 |
| `snapshots.captured_at` | 全 NULL | 冗余未接线 |
| `snapshots.materialization_state` | 全 `stored`，无其他取值 | 未使用 |
| `snapshots.parse_warning_code` | 全空 | 未使用 |
| `actions.api_name` | 新 trace 恒空 | 字段语义过时 |
| `actions` 无 `title` | — | 缺字段 |
| `get_snapshot_row` 的 `ORDER BY is_main_frame DESC, frame_id` | 需要 TEMP B-TREE | 缺复合索引 |
| `list_detailed` 的 `ORDER BY timestamp DESC` | 无索引可用（全 NULL） | 索引形同虚设 |
| `trace_events` 可容纳 log | 表结构够用 | 只缺 parser 分支 |

值得肯定的部分：`db-design-audit.md` 已记录 S1（JOIN 键非唯一导致行放大），
`schema.py` 对 `snapshots` 的 `(trace_key, snapshot_name)` 非唯一有明确注释，
说明这类问题**被识别过**，只是没有修到唯一键本身。

---

## 6. 优化 vs 重构：逐项判断

判断标准：**修完是否改变已落库数据的含义**。
改变 → 重构（需迁移 + 重新导入）；不改变 → 优化。

### 6.1 必须重构（数据模型错误，改键 = 改历史数据含义）

| # | 问题 | 为什么不能只优化 |
|---|---|---|
| R1 | `snapshots` 唯一键缺时间维度 | 要修就必然加列（`snapshot_seq` 或 `timestamp`）+ 重建表 + **重导入全部 trace**。已入库的 trace 1 缺 78 行，文件也已互相覆盖，无法就地补回 |
| R2 | 子帧文件路径缺时间维度 | 同上，且要迁移磁盘文件命名（`frames/{frame}/{phase}.json.gz` → 含 seq） |
| R3 | `page_snapshots` 唯一键 + 时间戳 | 加 `timestamp` 或改键，历史 257 行的 timestamp 需从 `actions.captured_at_epoch_ms` 回填 |
| R4 | `actions` 字段语义（api_name/title） | 需加 `title` 列 + 改 `api_name` 来源为 `class+method`，旧行需重算 |

凡 R1–R4 任一执行，**全部 trace 必须重导入**——因为原始 zip 在
`traces/uploads/` 里还在（实测 6 个都在），重导入可行。

### 6.2 应该重构（逻辑结构错误，但数据可保留）

| # | 问题 | 说明 |
|---|---|---|
| S1 | `selector` 不唯一（109 selector / 272 节点） | 标注主键不唯一，是标注体系的结构问题。需在提取时生成 `nth=N` 或路径化 selector。已存标注的 `current_selector` 需一次性重算 |
| S2 | 元素去重策略误合并 | 去重键 `(selector, text)` 无 DOM 路径，应改为按节点身份去重，或干脆不去重、用 `occurrence` 分组 |
| S3 | `log` 事件未入库 | 需加 parser 分支 + 写 `trace_events`。**不需要改表**，只补逻辑 + 重导入 |
| S4 | `_load_from_trace_trace` 回读原始文件绕过存储 | 这是"存储不足"的补丁。修完 R1/R2 后应删除这条路径，改为纯 DB + 磁盘 |
| S5 | 双路径解析（streaming / batch） | `TraceZipStreamParser` 与 `parse_trace_zip` 两套实现共享 `_dispatch_event`，但流式路径的 `_flush_pending` 与批量的 `_finalize_actions` 语义不同，是 §1.2 之外的第二处不一致来源。建议收敛为一条 |

### 6.3 纯优化（不改数据含义，可增量做）

| # | 问题 | 收益 |
|---|---|---|
| O1 | 帧存储每帧重扫 trace.trace | 改为一次扫描建全部 frame 的索引，4 帧 233ms → ~62ms（**4x**） |
| O2 | 元素提取跑两遍 | 去掉"比大小"兜底，或改为只在检测到 compact ref 时二次展开（**4x**） |
| O3 | `map_locator_selectors` O(n×m×k) | 预建 selector→元素索引，3.2s → 线性；这是**最大单点收益** |
| O4 | 静态资源全量 read_bytes | 改 `FileResponse`，省内存峰值 |
| O5 | 渲染缓存无字节上限 | 加字节预算（如 256MB），防 909MB 常驻 |
| O6 | 导入后不失效缓存 | `_finalize_phase` 里补 `invalidate_trace(trace_key)` |
| O7 | `get_snapshot_row` 缺复合索引 | 加 `(trace_key, action_key, phase, is_main_frame, frame_id)` |
| O8 | `page_service.py` 41 行纯转发 | 中间层不承载信息，可合并 |
| O9 | `_handle_action` 是死路径 | 实测 6 个 zip 中 `action` 事件类型出现 0 次，可删或改为兜底并注释 |

---

## 7. 建议的动手顺序（逻辑优先级，不含排期）

按"**先让数据对，再让数据快**"：

```
第一层（数据正确性，必须一起做，一起重导入）
  R1 snapshots 唯一键 + R2 子帧路径 + R3 page_snapshots 时间戳
  → 这三个共用一次迁移 + 一次全量重导入，分开做要重导 3 次

第二层（字段完整性，同一次重导入解决）
  R4 actions.title/api_name + S3 log 事件入库

第三层（结构正确性，只影响新数据与新标注）
  S1 selector 唯一化 + S2 去重策略

第四层（性能，纯增量，不碰数据）
  O3 标注映射 → O1 帧存储 → O2 双重提取 → O6 缓存失效 → O5/O4/O7
```

**为什么 R1 必须最先**：它决定"页面返回"看到的东西是否与录制时一致。
当前 32% 的快照是错的，在这个前提下讨论渲染性能、缓存策略、selector 匹配，
都是在优化一个错误的结果。

---

## 8. 一句话总结

> 解析层把"同一操作的多帧快照"当成了"同一行"，把 key 少写了一维，
> 于是 32% 的数据在入库时被静默覆盖。
> 页面返回层在读取时又要绕回原始文件补数据，读取路径因此变慢、变复杂。
> **两者是同一个根因：快照的身份（identity）没有定义清楚。**
> 这个问题不修，其余优化都是在错误的地基上加层。
