# 定位跨版本验证：旧屏的定位在新屏上还匹配吗

## 0. 一句话

同一个 URL 的**改造前**与**改造后**两份快照放在一起，把**旧屏的每条定位**拿到**新屏**上求值一次，告诉人它还能不能匹配上，并在两屏里同时描出「它当初指向的元素」和「它现在指向的元素」。

入口：切块页点「对比」→ 中间列的「定位」tab。

## 1. 为什么对比的是「定位」而不是「页面」

一开始的设计是块级几何 diff（`services_diff.py`）：比同一块在两屏里的 `x/y/w/h`。实测证明它答不了用户的问题：

```
构造：页面内容天差地别（124 元素 → 588 元素，7 处文本变了）
      但两屏的框位置完全一样
结果：changed=0, same=1 —— 设计回答「没变」
```

根因是**比较对象错了**：框是人的标注，不是页面的属性。框没挪不等于页面没变；框挪了也不等于页面变了。

用户要的是「页面代码变了，我的定位还准不准」。那问题的主语是**定位**，不是页面，也不是框。所以这一版直接比定位。

## 2. 四态（为什么必须四个）

| 状态 | 含义 | 界面 |
|---|---|---|
| `hit` | 在新屏上唯一命中 | 绿 `✓` |
| `multi` | 在新屏上命中多个 | 黄 `≠ N` |
| `miss` | 求值成功但一个都没命中 | 红 `✗` |
| `invalid` | 我们根本求不了（语法不支持 / 文档读不到） | 灰 `–` |

**`miss` 与 `invalid` 绝不能合并。** 前者是「元素真的没了」，后者是「我们没能力判」。合并的后果是把一次工具能力不足显示成「定位全坏了」，进而触发一次不该有的修复 —— 这与 `services_liveness` 里 `STATUS_UNSUPPORTED` 单独一档是同一条理由。

`multi` 必须带真实命中数（`≠ 12` 而不是「命中多个」）：命中 2 个和命中 40 个的处置方式完全不同。

## 3. 定位从哪来

只从**左屏（旧）**取。方向固定：旧 → 新。反过来不成立（新屏的定位在旧屏上没有参照物）。

| 来源 | 接口 | 说明 |
|---|---|---|
| 已保存 | `GET /api/pages/{pk}/elements` | `locators.json`，带人的命名/启停 |
| 已采集 | `GET /api/pages/{pk}/candidates?archive_key=<左屏>` | `by_selector[*].candidates[]` |

合并规则（`lib/compare-locators.ts`）：

- **已保存优先**：同一个 `selector` 两边都有时，留已保存那条（它带人的判断）
- 采集来源的 `id` 是合成的 `cand:<selector>`（后端没有 id 可给）
- 采集来源**不编造几何**：`local_box` / `page_box` 一律 `null` —— 候选本身不携带几何，给个假框会让描框画到错位置

## 4. 验的是哪一条字符串

这是这个功能最容易做错的地方。

```
已保存行  →  验它自己的 selector
已采集行  →  验**代表候选**（confidence 最高那条），不是身份键
```

原因：`by_selector` 的键是元素身份，形如 `li[data-auto="click"] >> nth=3` —— **位置式**。新屏多一行它就整体漂移，拿它验只会得到「命中别人」的假结论。代表候选是锚点式的（`#create-file`、`[title='组织管理']`），跨版本才真正可比。

实测依据（同 URL 相邻两屏 vs 跨大段两屏）：

| 对比 | 元素 | 候选 | 结果 |
|---|---:|---:|---|
| seq 28 → 76（同一状态） | 100 | 116 | **hit 116 = 100%** |
| seq 6 → 28（不同页面状态） | 463 | 565 | hit 37 / miss 521 / multi 7 |

后者不是功能失败，而是那两屏**根本不是同一个页面状态**（一个是表格列表态、一个是弹窗态，tag 分布完全不同）。这也是界面上要提示结构差异的原因。

## 5. 求值：完全复用切块页那套

`lib/preview/target-outline.ts` 里原本就有整套 Playwright selector 求值：

```
parsePlaywrightSelector   xpath= / css= / >> nth=N / >> internal:control=enter-frame
runQuery                  在单个文档上求值
findIn                    找不到就递归进子 iframe
```

这一版只**追加**了 `verifyLocators(doc, locators)`，它：

- 逐条 `parsePlaywrightSelector` → `countIn`（自写，因为 `runQuery` 只看当前文档，递归在 `findIn` 里）
- 递归规则与 `findIn` 一致：`parsed.inFrame` 为真时跳过本文档
- **`>> nth=N` 越界判 `miss`**，不判 hit —— 越界本身就说明元素个数变了，而那正是要报出来的变化
- 语法非法 → `invalid`；`doc` 为 `null`（iframe 未加载）→ 全部 `invalid` 且带 `why`

**不复用 `probeCandidates`**：它的契约是「命中元素是否 === 当前屏的目标元素」，需要一个同屏基准元素。跨屏时目标根本不存在，语义不成立。两者共用求值层，但判定层不同。

`iframe` 不做任何特殊处理：它和其他定位走同一条路（`findIn` 的递归本来就在）。

## 6. 界面

```
┌──────────────┬─────────────────────┬──────────────┐
│  左屏（旧）    │   中间列 320px       │  右屏（新）    │
│              │  [定位 13] [差异 N]   │              │
│              │ ───────────────────  │              │
│  ┌─①───────┐ │ ① div  未命名      ✓ │  ┌─①───────┐ │
│  │ #loading │ │    #loading          │  │ 对应元素  │ │
│  └──────────┘ │ ② div  简体中文…   ✗ │  └──────────┘ │
│              │    #app               │              │
└──────────────┴─────────────────────┴──────────────┘
```

- **中间列**：左屏的定位清单，每行右侧一个四态徽章。列本身**就是切块页的 `LocatorListPanel`**（只加了一个可选 `verify` prop）
- **点一行**：左右两屏**同时描框**，用**同一条字符串**求值 —— 两边框对上 = 这条定位仍然有效；右屏没框 = 失效了
- 编号两侧一致（`markLocators` 统一给），框与行对得上
- 只描选中那一条，不提供「全部描框」：几百条全画出来什么也看不出
- 差异 tab 保留原来的块级几何 diff，功能没丢

## 7. 保切块页不变

`LocatorListPanel` 的模块头本来就是这样写的：

> **只要数据、只报告意图、不假设位置**。它不知道数据从哪来（归档？跨快照合并？**对比视图**？）

所以复用方式是**新增可选 prop**，不是改造：

- `verify` 默认 `undefined` → 一条徽章都不渲染，DOM 与改动前一致
- 切块页两处调用点（`Pages.tsx`）**不传**它
- 回归验证：打开切块页单块视图，断言 `[data-tvr-verify]` 数量为 **0**、liveness 汇总条与描框开关照旧存在（7/7 通过）

## 8. 已知边界

| 情况 | 行为 |
|---|---|
| 左屏无任何定位 | 面板空态：「左屏还没有定位」 |
| 右屏 iframe 未加载 | 徽章显示 `…`，最多重试 4s，之后才报 `invalid` |
| 两屏结构差异过大 | 结论会大量 `miss` —— 那不是定位坏了，是选的不是同一页面状态 |
| 对比态没有「采集」按钮 | `collect` 必须带 `region_id`，而对比态没有 `focused` 块；造归属不明的定位比不采集更糟 |

第 3 条是实测踩到的：同 URL 不同时刻可能是完全不同的画面（表格列表 vs 弹窗），那时会一片红。所以**选两屏时要注意它们是同一页面状态**。

## 9. 不做

- 不做元素配对、几何 diff、像素 diff
- 不做「新屏新增元素」的反向检查（方向固定：旧 → 新）
- 不改 `locators.json` / `candidates.json` 格式
- 不做 `wrong_target`（无基准元素输入）
- 前端**不**改为调 HTTP（见 §12：两套判定会有分叉风险）

## 10. 验证

| 项 | 结果 |
|---|---|
| `verifyLocators` 四态边界（Playwright，`scripts/verify_locator_compare.py`） | **22/22** |
| 切块页无污染（`data-tvr-verify` 必须为 0） | **7/7** |
| 对比页真实数据验收（布局/四态/两侧描框） | **8/8** |
| `TreeCache.resolve` 引擎分流回归 | **7/7** |
| `services_locator_verify` 单测 | **21/21** |
| `GET /locator-verify` HTTP 层（含真实 DOM 端到端） | **8/8** |
| MCP `verify_locators`（含与 HTTP 逐字段一致） | **4/4** |
| **前后端判定一致性对照**（`test_locator_verify_parity.py`） | **28/28** |
| `tsc --noEmit` | 0 |
| `npm run build` | 成功 |
| `pytest` | 1485 passed / 62 skipped |

四态边界那批断言覆盖了：`hit` / `multi` / `miss` / `invalid`、`nth` 越界（必须 miss）、XPath、跨帧递归、`internal:control=enter-frame`、空串、非法语法。

## 11. 相关文档

- `docs/dom-regions.md` §7.2 —— 元素级 diff 的原始契约（三层），本页只落地了其中一层
- `docs/locator-candidates.md` —— 候选从哪来、两套键为什么并存
- `docs/mcp-pages.md` §6.5 —— `compare_snapshots`（块级），与本功能互补

## 12. 服务端：HTTP 与 MCP

Web 端是**纯浏览器**实现（iframe 里真 DOM 求值）。服务端另有一份，因为
MCP / 外部调用方没有浏览器。

### 12.1 接口

```
GET /api/pages/{page_key}/locator-verify?base=&head=&source=&limit=
MCP   verify_locators { page_key, base, head, source?, limit? }
```

两者调**同一个** `services_locator_verify.verify` —— 有测试断言它们逐字段相等
（`test_verify_locators_matches_http`）。各写一份的话，MCP 说"这条失效了"、
页面上的徽章却是 `✓`，而调用方只能相信它先看到的那个。

`source`：`saved`（`locators.json`）/ `collected`（采集候选）/ `both`（默认）。

### 12.2 顺带修掉的缺口：`>> nth=`

服务端原先把 selector 交给 `dom_match.match_dom_css_all`，而它对 Playwright
语法一律返回 `None` → 整批报 `unsupported`：

```
冻结视图元素 sel   424 条 → 含 >> 的 271 条（63.9%）
采集候选           584 条 → 含 >> 的 0 条（100% 纯 CSS）
已保存定位           0 条 → 含 >> 的 0 条（现库还没标注）
```

所以缺口对**现状**零影响，但对**将来**每一条带 `nth` 的定位都致命 ——
前端能判、后端判不了。

修法是在 `TreeCache.resolve` 里**按引擎分流**，而不是换掉求值器：

| 形态 | 求值器 | 越界 |
|---|---|---|
| CSS，无 `nth` | `dom_match.match_dom_css_all`（**一行未改**） | — |
| CSS + `nth=N` | `view_candidates.evaluate_on`（已有实现） | `miss` |
| XPath（± `nth`） | `DomTree.xpath` 后取第 N 个 | `miss` |
| 多段 `>>`（跨帧/链） | 不求值 | `unsupported` |

**为什么不能直接用 `evaluate_on` 一把梭**（它确实认 `nth`）：它词法上不拒绝
XPath —— 实测 `//div` 会被当成 CSS tag 解析后返回 **0 个**，于是每条 XPath
定位都被静默报成 `miss`（"元素没了"），而它们好好地在那。XPath 在真实数据
里占 11/64。这条有专门的反向断言
（`test_resolve_xpath_is_never_reported_as_miss`）。

### 12.3 `verdict` 为什么必须先看 base

只报"新屏上找不到"无法区分两件事：

- 旧屏也找不到 → 这条定位**本来就是坏的**（数据问题，与改版无关）
- 旧屏找得到、新屏找不到 → **改版导致的失效**（这才是要修的）

实测这两种在真实数据里都存在（旧屏 29 条里有 11 条在新屏变成 `miss`，
而那 11 条在旧屏全部是 `hit`）。合成一个数就分不出"该修哪些"。

### 12.4 前端为什么不改成调这个接口

前端已有纯浏览器实现，换到 HTTP 会：

1. 引入一次往返（每次翻屏都要等）
2. 丢掉 `contentDocument` 能看到的东西（渲染后的结构）
3. **最麻烦的是会变成两套判定** —— 除非同时删掉前端那份，否则总有一天分叉

所以这一期两边共存，靠 `test_verify_locators_matches_http` 那类断言钉住
"同一份输入必须给同一份输出"。真要合并时，应当**整份替换**而不是并存。

### 12.5 两份实现的一致性怎么保证

**有一份对照测试**：`tests/test_locator_verify_parity.py`。

它把同一批 selector 用**同一份 DOM** 在两边各跑一遍，逐条比 `state` 与
`count`。前端那半是真浏览器里跑（Playwright 打开页面，把
`parsePlaywrightSelector` + `countIn` + 判定按 TS 源码 1:1 搬进 `evaluate`），
不是用 Python 重写一遍 —— 重写等于多一份要维护的副本，漂移的目标会从
"TS vs Python" 变成 "TS vs 重述版 Python"。

**它真的能抓回归**（实测）：把本轮的两个修复回退掉，28 条里红了 27 条。

审查时发现并修掉的**真实不一致**：

| 差异 | 修法 |
|---|---|
| `nth` 越界时后端 `count` 是 0，前端是"越界前总数" | 新增 `TreeCache.resolve_count` 带出总数 |
| 后端不认 `css=` 前缀 → `css=#uniq` 被当 CSS 求值失败 → 误报 `miss` | `_split_nth` 补 `css=` 剥离 |

**刻意保留的不一致**（写在测试的 `KNOWN_DIFF` 里，防下一个人当 bug 再"修"一遍）：

| selector | 为什么不统一 |
|---|---|
| `div[[` | 前端有语法预检 → `invalid`；后端 `dom_match` 内部吞掉解析失败 → `miss`。两边都是**既有行为**，为一条畸形写法改 418 行无测试的实现不划算 |
| `(/html/body/div)[1]` | 合法 XPath，后端 lxml 能求值（`hit`）；前端预检在浏览器 XPath 实现上抛错 → `invalid`。**后端更正确**，但真实数据里从未出现 |
| `div >> internal:control=enter-frame >> span` | 跨帧：前端递归进 iframe，后端没有跨帧求值器 → `invalid`。这是**能力差异** |
| `div >> nth=0 >> span` | 合法 Playwright 链，后端只消费末尾 `nth`，多段链一律 `invalid`。真实数据里没有这种写法 |

改任一边时，`test_known_diffs_are_documented_not_bugs` 会强制你解释新增的差异
（数量上限 + 原因长度下限），不让清单悄悄变长。
