# MCP 调用统计 · 按参考页「卡片内容」替换（已实施）

> 参考页：`file:///D:/Tencent/.../控制台登录 (2026_11_10 10：13：35)(1).html`
> 原始地址：`https://172.16.52.133/zoo/mcp-stats`（SingleFile 存档）
>
> **口径：以 HTML 的卡片内容为主体，替换现有卡片。视觉风格不动** —— 仍是
> `styles.css` 的深色系统 + 现有 5 级字号 + 手写 SVG，不引 antd、不引 echarts。

---

## 0. 结果

「调用统计」Tab 现在是参考页的六块内容，我们的自有卡片（11 列明细表、
单方法耗时条、失败分类卡）**降级为后面的补充屏**，不再和参考页的卡抢位置。

| 参考页的卡 | 现在的实现 | 文件 |
|---|---|---|
| KPI ×3（总/本月/本周） | **总调用 / 本日累计 / 本周累计 / 涉及方法**（4 张，不随窗口变） | `StatCards.tsx` |
| 统计范围 + 日期区间 + 刷新 | 6 档窗口 + 自定义区间 + 刷新 | `ControlCard.tsx` |
| 工具调用分布（饼 + 右侧 3 列表**并排**） | 实心饼 + `总调用：N 次` extra + 三列可点表 | `PieChart.tsx` + `DistTable.tsx` |
| 工具调用趋势（+ 分工具 / 按天周月） | 面积图 + 4 档粒度 + 分工具（前 5 + 其他） | `TrendChart.tsx` |
| 活跃用户 TOP 10 | 调用方 TOP 10（按 `client_id`） | `BarList.tsx` |
| （参考页没有）明细/耗时/失败分类 | 保留在最后三块 | `StatsTab.tsx` |

**替换掉的**：原先独占一行的环图（改实心并压到与表并排）、原先的顶部
窗口 chips 摘要行（并入控制卡）、原先 11 列大表在页面中的位置（挪到最后）。

---

## 1. 参考页的卡片内容（已核实，按 DOM 顺序）

| # | 卡 | 内容 | extra / 右上角 |
|---|---|---|---|
| 1 | 顶栏 | 返回 + 标题 + 退出登录 | — |
| 2 | KPI ×3 | 总调用 194,171 / 本月 27,170 / 本周 3,653 | 每张一个彩色前缀图标 |
| 3 | 控制卡 | `1d / 7d / 30d` + 日期区间 `2026-10-12 → 2026-11-10` + 刷新 | — |
| 4 | 工具调用分布 | 饼图 380px + **右侧 380px 3 列表**（工具名 / 次数 / 占比），30 行 | `总调用：71,539 次` |
| 5 | 工具调用趋势 | 面积图 360px，y 轴 8 档、x 轴 45° | `范围总计：71,539 次` + `分工具` 开关 + `按天/按周/按月` |
| 6 | 活跃用户 TOP 10 | 横条 TOP10 | `系统总用户：83 \| 活跃用户：52` |

值得抄的三点：**图与占比表并排**、**趋势条自带粒度切换**、**每卡右上角有口径**。

---

## 2. 后端改动（`rebuild/traceview`）

### 2.1 `store/call_stats.py`

| 新增 | 作用 |
|---|---|
| `period_bounds()` | 本地日历的今日/本周（周一起）/本月起点。**用本地时间**：UTC 会让东八区早 8 点前的「今日」显示成昨天 |
| `_period_rows(c)` | `periods{total,today,week,month}`，复用调用方已开的连接 |
| `_distinct_clients(c)` | 全量出现过的不同 `client_id`（空串不计） |
| `_calendar_starts / _grain_next` | 日历桶起点；月桶用「落到 28 号 +4 天取 1 日」，不能用 +30 天 |
| `_calendar_series_multi()` | 多序列共用同一组桶起点 |
| `_bucket_series_multi()` | 固定桶宽的多序列版 |
| `tool_samples()` | 单方法**全部**耗时样本（≤120），返回 `(items, total)` |
| `summary(granularity=...)` | 新增 `periods` / `by_client` / `clients` / `series_by_tool` / `granularity` |

### 2.2 `api/routes_mcp_config.py`

```
GET /api/mcp/stats?window=&granularity=&since=&until=
GET /api/mcp/stats/samples?tool=&window=&since=&until=
```

- `granularity` 默认 `auto` = 原行为（窗口 → 固定桶宽），**老调用逐字段不变**；
- `since` 给了就覆盖 `window`，回填 `window="custom"`；区间右端缺省 `now`；
- 校验：`until <= since` → 422(`until`)、跨度 > 366 天 → 422(`since`)、非法 `granularity` → 422。

---

## 3. 实施中发现并修掉的三个真缺陷

这三条都是**渲染出来才看见**的，不是想出来的：

| # | 症状 | 修法 |
|---|---|---|
| 1 | 饼图半径写死 `min(120,…)`：900px 卡里饼只 240px、两边各留 330px 空白，而折点只离饼 26px，标签全挤在饼边 | 半径**由标签宽度反推**：`R = min(H*0.36, W/2 - maxLabelW - 26, 150)`。第一次只把折点推到 `W*0.45` 更糟——左侧标签被裁成 `(5.1%)` |
| 2 | 单方法耗时图写「6 次调用」，而明细表写「12 次」——同一个数两个值 | 别再从 `recent`（最近 30 条**跨工具**）里筛，新开 `/stats/samples` 端点取该工具全部样本；超 120 条时按「只画了最近 N 次，共 M 次」如实说 |
| 3 | 30d 视图图例「调用 261」而 totals 267，差 6 次 | 窗口两端不对称：`WHERE started_at >= since` 让**时间戳落在未来的行**进 totals 却挤不进任何桶。改成闭区间 `[since, now]` |

第 3 条还牵出一个设计判断：**区间就是闭区间**。补录数据、时钟漂移、
测试种子都会产生"未来"的行，只有两端对称才能让「序列之和 = totals」恒成立。

---

## 4. 四条诚实性约束（都是刻意保留的）

1. `totals` 里**没有**跨方法合并的均值/分位——不同方法耗时差两个数量级，
   合并出来的平均值不描述任何一次真实调用；
2. 分位样本不足时显示 `—`，**不显示 0**，且区分「无成功样本」与「样本不足」；
3. `coverage.dropped > 0` 必须显式说出来；
4. **未知工具不进饼图、不进分布表**，单独成块说明——否则会稀释真实方法占比，
   看起来还像系统里真有这些接口。

另外两条：

- 空 `client_id` 归入「未标识」而**不丢弃**，否则「各客户端之和 = 总调用」不成立；
- 分工具趋势只画前 5 + 「其他」，并明写「只画前 5 个工具」——不写就是骗人。

---

## 5. 测试

`tests/test_call_stats.py`（34 → 40 条）新增：

- `test_periods_are_independent_of_the_window` —— 顶部三卡不能跟窗口变
- `test_period_bounds_use_local_midnight` —— 本地零点、周一起算
- `test_calendar_granularity_changes_bucket_boundaries` —— 日桶落在本地 00:00
- `test_month_granularity_is_not_every_30_days` —— 月桶是每月 1 日
- `test_series_sum_equals_totals` —— **闭区间回归**
- `test_series_by_tool_adds_up_to_the_series` / `..._shares_one_time_axis`
- `test_by_client_keeps_unidentified_calls` —— 空 `client_id` 不丢
- `test_custom_range_overrides_window` / `test_inverted_range_is_422` / `test_overlong_range_is_422` / `test_bad_granularity_is_422`

`tests/test_stats_geometry.py`（18 条）改造：

- 标签间距 `22 → 15`（单行标签），并新增「每侧容量 ≥18 → 总容量 ≥36 扇区」的可量化断言；
- ★ **`n` 是每侧数量不是总数**——`layout()` 按左右分组独立铺开，拿总数当 `n` 会得出"20 个就重叠"的错结论；
- `test_stats_tab_renders_the_html_card_set` 逐块守住六张卡，并断言分布卡是 `lg:flex-row` 并排、右栏 `lg:w-[360px]`。

合计：`test_call_stats.py` + `test_stats_geometry.py` + `test_mcp.py` = **76 passed**。

---

## 6. 实测验收（Chromium 1600×1000）

| 项 | 结果 |
|---|---|
| 五张卡都在 | ✅ 总调用次数/本日/本周/涉及方法、分布、趋势、调用方、明细 |
| 横向溢出 | ✅ 0 |
| 24h 趋势 | ✅ 每 30 分钟一桶（`auto` 默认，不是"按天"→2 点的斜线） |
| 30d 趋势 | ✅ 每 12 小时一桶，曲线可读 |
| 分工具 | ✅ 5 条彩线 + 红色虚线「其他」 |
| 调用方 TOP10 | ✅ 未标识 / dsh-mcp-3f9a / cursor-2b71 / claude-desktop-88c0 / curl-manual |
| 单方法耗时 | ✅ 「12 次调用」与明细表一致 |
| 序列和 = totals | ✅ diff = 0（30d）/ series_by_tool 和也 = 257 |

截图留在 `rebuild/design-demos/mcp-stats/`：`v-stats-1600.png`、`v-30d-top.png`、
`v-split.png`、`v-stats-mid.png`、`v-stats-bot.png`。

---

## 7. 明确「不做」

- ❌ 不改配色、不改字号、不引入 antd / echarts（`dist` 638KB / gzip 196KB，未新增依赖）
- ❌ 不照搬 antd 日历弹层——用原生 `<input type="date">`（零依赖、可键盘输入、按本地时区）
- ❌ 不照搬「返回 / 退出登录」——那是独立后台页的东西，我们这是 Tab
- ❌ 不为「活跃用户」造假的账号概念——按 `client_id` 说事，标题写「调用方」

---

## 8. 已知限制

1. `periods` 每次 `/stats` 多走 4 条 `COUNT`（都命中 `ix_mcp_calls_time` 索引）；
   若将来行数上到百万级，应改成按小时预聚合。
2. 分工具序列在上限 `SPLIT_TOP=5` 之外合并为「其他」，无法单看第 6 个工具；
   需要时应在页面上筛选而不是加线。
3. 自定义区间跨度上限 366 天（超过就该用月度聚合，而不是一天一桶拉 3 年）。
