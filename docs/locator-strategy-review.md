# 定位策略调研与结论（生成侧 / 修复侧）

> 状态：**调研完成，方案未实施**。本文只记录证据与结论，不代表代码已改。
> 目标：让 traceview 采集出来的定位**更稳定、能作为资产**，不至于页面一变就失效。
> 立场：不凭感觉选型。所有数字都来自本仓库真实归档数据；口径局限一并写明。

---

## 0. 一句话结论

**生成侧已经到顶了，别再投入。真正决定「资产会不会烂掉」的是修复侧。**

所有「生成更好的 selector」的方案，跨快照命中都卡在 **29~31/41**。原因不是算法不够聪明，
而是那份快照里 `.file-size` / `.file-name` 这两个 class **整个消失了** —— 任何 selector
都指向不存在的东西。能覆盖这类变化的，是 Similo 式的「selector 断了之后用多属性相似度
重新找」，不是生成算法。

---

## 1. 数据基线与口径

### 1.1 真实样本

| 项 | 值 |
|---|---|
| 归档 | `4c9bc87e153fee76`（`console.box.lenovo.com/v/micro/collaboration/:id/:id`，trace 7，seq=2 after） |
| 标注数 | 75 条 |
| 归档 HTML | 6,814,460 字节 |
| 元素自身有 `#id` | **0 / 75** |
| HTML 里 `id` 属性总数 | 1,135 个（都在祖先/别处，不在被标注元素上） |
| `class` 属性 | 502 个，**hash 风格 0 个**（全是 `nav-item`、`file-name` 这类语义名） |
| `data-auto` | 134 处 / 123 值 / 32 个唯一值（如 `createFile`、`showShareMenu`、`download`） |
| `data-testid` / `data-cy` / `data-qa` | **0** |
| `aria-label` | 2 |

当前 75 条 selector 的形态：

| 指标 | 值 |
|---|---|
| 含 `nth-of-type` | **70 / 75** |
| 平均 nth 层数 | 3.6 |
| 最长一条 | 144 字符，7 级串联 |
| 平均长度 | 76 字符 |
| 纯 `tag.class` 单段 | 5 条 |

### 1.2 跨快照验证口径（所有数字都按这个口径）

- 基准：`4c9bc87e153fee76`（seq=2）
- 对照：临时物化 trace 7 的 seq=4 before（**同一 URL**），跑完即删
- 判「元素还在」：`tag` + 自有文本在对照快照的全量元素里能找到 → **41 / 75**
- 判「命中同一个元素」：selector 求值结果唯一，且 `tag` + 自有文本与基准一致
- **不看几何位置**：滚动 / 翻页会让整块位移，那不是元素换了

> ⚠️ 两个必须记住的局限：
> 1. 41 条是「元素还在」的样本。**元素真的没了的那 34 条，任何算法都找不到**，与方案优劣无关。
> 2. 这两份快照是**同一页面、相近时刻的两个操作阶段**，不是「改版前后」。数字只能说明
>    「在真实 DOM 抖动下谁更稳」，**不能外推成跨版本重构后的存活率**。要那个数字得有
>    改版前后的真实样本，我们现在没有。

---

## 2. 方案总表

按「层次」重新分过类。这是本轮调研最重要的结构变化：之前几轮全在优化「生成」，
漏掉了「修复」这一整层。

| 方案 | 层次 | 不用 nth | 跨快照命中 | 耗时 | 判定 |
|---|---|---:|---:|---:|---|
| 现状 `stableSelector`（nth 路径） | 生成 | 5/75 | **29/41** | — | 基线 |
| V2 `script.ts` 策略链 | 生成 | 52/75 | 27/41 | — | 状态类 + 文本不唯一，反退化 |
| Playwright `generateSelector` | 生成 | 60/75 | 31/41 | — | `internal:text=` 私有语法，不可移植 |
| 自研 XPath 原型（本轮） | 生成 | 44/75 | 31/41 | 139ms | 标准 XPath，纯赢但封顶 |
| `css-selector-generator` 默认 | 生成 | 45/75 | — | 940ms | 132 字符，太长 |
| `css-selector-generator` 配置化 | 生成 | 43/75 | **29/41** | **190ms** | 28 字符、75/75 唯一命中，**成熟可用** |
| `css-selector-generator` 只给稳定类型 | 生成 | 21/75 | — | 60ms | 强行不用 nth 反而变长（190 字符） |
| `@medv/finder` | 生成 | — | 27/41 | 9ms | 更短，但输出含 `.active-menu` 状态类 |
| **多候选（8 条备选）** | 生成 | — | **29/41** | — | **零提升，见 §4.1** |
| `xpanther` | 生成 | — | — | **20–42 s/条** | 组合穷举爆炸，不可用 |
| **Similo 多属性相似度** | **修复** | — | **41/41\*** | — | **本轮最大发现，见 §4.2** |

`*` 41/41 有口径局限，见 §5，**不能当结论数字用**。

---

## 3. 各方案要点与实测

### 3.1 Playwright 官方 `generateSelector`

源码 `packages/injected/src/selectorGenerator.ts`（Apache-2.0），`playwright codegen` 用的就是它。
不是「逐级特化」，而是**给候选打分再排序**（`kNthScore=10000` 几乎垫底）。独立抽取包
[`playwright-injected`](https://github.com/kolodny/playwright-injected) 可在浏览器里直接调用。

实测：75/75 生成成功，45 条走文本、只 15 条 fallback 到 nth。样例：

```
旧: div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > div:nth-of-type(1) > span:nth-of-type(1) > span:nth-of-type(1)
新: internal:text="最近访问"i
```

**否决理由（两条都是致命的）**：
- `internal:text=` 是 **Playwright 私有语法**，Selenium / Cypress / 纯 `querySelectorAll` 都不认，导出即废，不能作为资产。
- 纯文本不唯一：`个人文件` 在对照快照里有 **2 个** span（导航 + 面包屑），会选错元素。
- 45 条「文本定位」里 33 条是日期 / 版本号（`2026-07-29 19:00 | 姜添艳`、`V11`），比 nth **更脆**。

它适合「AI 现场操作」，不适合「资产沉淀」。

### 3.2 V2 `script.ts`

10 级策略链（`id` → `tag.class` → 单属性 → 多属性组合 → 祖先+后代 → 祖先+nth → **XPath 文本** → nth）。
比 rebuild 现在的 3 级完整得多，XPath 文本这块值得抄。

实测 27/41，**比现状还低 2 条**，两个真实缺陷：
- `//span[text()='个人文件']`：文本只在当前页唯一，换一屏出现 2 个。
- `div.nav-item.active-menu.m-collaboration img`：把 `active-menu`（选中状态）当稳定 class，
  对照快照里 `.active-menu` 从 1 个变成 0 个。

### 3.3 `xpanther`

Python 库，专门生成唯一 XPath，思路（属性组合 → 父子关系 → 索引）方向对，有 `no_digits`
能排除带数字的属性。装上实测：

```
[0]  1.0s  → ['//a[@href="/"]']              ✅ 好
[1]  2.6s  → [False, False]                  ❌ 找不到唯一 XPath
[2] 22.5s  → [False, False, False]
[4] 42.5s  → [False, False, False, False, False]
```

12 条跑 10 分钟未完，任务被中止。**否决理由**：它把属性做组合穷举再逐个全文档验证，
6.8MB DOM 上退化为不可用；且大量元素返回 `[False, ...]` 却仍跑满退避时间。

### 3.4 `css-selector-generator`（本轮新发现，推荐用于生成侧）

[`fczbkk/css-selector-generator`](https://github.com/fczbkk/css-selector-generator) 提供了
我原本打算手写的所有机制：

- `selectors` 数组定义**优先级顺序**（`id` / `class` / `attribute` / `tag` / `nthchild` / `nthoftype`）
- `blacklist` / `whitelist`（正则 / 字符串 / 函数，过滤动态类名）
- `cssSelectorGenerator()` 返回生成器，**多候选从简到繁**
- `maxCombinations` / `maxCandidates` / `maxResults` 防组合爆炸
- `root` 作用域、`combineWithinSelector` / `combineBetweenSelectors`

配置：

```js
const cfg = {
  selectors: ['id', 'attribute', 'class', 'tag', 'nthoftype', 'nthchild'],
  blacklist: [
    /^\.(css-|sc-|jsx-|_|svelte-|data-v-)/,          // 框架生成的类名
    /\.active-menu|\.active|\.selected|\.open|\.hover|\.focus/,  // 状态词
    /[a-f0-9]{8,}/i,                                  // hash
  ],
  maxCombinations: 100,
  maxCandidates: 100,
};
```

实测：

| 配置 | 含 nth | 平均长度 | 总耗时 | 唯一命中目标 |
|---|---:|---:|---:|---:|
| 默认 | 30/75 | 132 | 940ms | — |
| 优先级+黑名单 | 32/75 | **28** | **190ms** | **75/75** |
| 只给稳定类型 | 54/75 | 190 | 60ms | — |

产物干净，全是标准 CSS：

```
[href='/']                          ← 旧: section:nth-of-type(1) > div:nth-of-type(1) > a:nth-of-type(1)
[src='/v2/account/logo/get']
.m-recent img
[title='最近访问'] span
```

**判定**：成熟、配置化、零自研成本、可移植（标准 CSS）、75/75 唯一命中。跨快照 29/41
不退化了，但也**不提升** —— 它解决的是「可读、好维护」，不是「更稳」。

[`@medv/finder`](https://github.com/antonmedv/finder) 更短更快（9ms），但输出里有
`.active-menu`、`.logo > a` 这类状态类，且跨快照 27/41，不采用。

### 3.5 `Xpath-Tool` / Chrome 插件

[`kk520879/Xpath-Tool`](https://github.com/kk520879/Xpath-Tool)（MIT）是 Chrome 扩展，
6 种策略并行 + `confidence` 排序 + `StabilityEvaluator` 属性评分。

**值得吸收**：多候选返回结构、`confidence` / `warnings`、`GenericListStrategy`
（叶子节点给「一组元素」的定位而非「第 3 个」）。

**实测三个不能照抄的地方**：
- 权重表 `id=100` 最高，但我们 **0/75** 元素自身有 id —— 权重再漂亮用不上。
- `contains(@class, "x")` 是**子串**匹配：`file-name` 命中 22 个，精确类名只有 11 个
  （`file-name-input` 这类前缀撞车）。正确写法是
  `contains(concat(" ", normalize-space(@class), " "), " file-name ")`。
- `isSemanticValue` 只认英文单词表，覆盖 14/75；`file-name` / `file-size` /
  `cursor-movement` 全被判为「非语义」，而它们恰恰是最好的锚点。

### 3.6 elbe 资产库（用户提供的参考）

`D:\PyProject\tools\elbe-ui-platform\business\elbe_ui_testing_web_ops`，32 个文件 / 356 个
定位器 / 342 个唯一值：

| 形态 | 数量 |
|---|---:|
| 纯 `#id` | 15 |
| 纯 `.class` | 73 |
| XPath（`//` 开头） | 210 |
| 含逗号多候选 | 90 |
| **含 nth** | **12（3.4%）** |

XPath 里的锚点：`@class` 115、`text()` 94、`@data-auto` 45、`@title` 10。

它的定位是**人读页面后写死**，带 8 行注释、验证日期、MCP 快照；稳定性来自
「应用开发者故意留下的语义类名」，不是算法猜的。实测它首页的 16 个语义定位器
（`.m-favorite`、`.m-recent`、`.m-collaboration`、`#box-header`…）在我们 6.8MB 归档里
**16/16 唯一命中，零失败**。

**它证明了一件事**：这个应用里语义锚点一直都在，只是我们采集时没优先用。
但它是「已知页面的资产库」，不是「任意页面自动生成」，两者目标不同，不能直接搬。

### 3.7 Similo / 学术界修复侧（本轮新发现，最关键）

[Similo](https://github.com/ast-fortiss-tum/web-element-localization-using-similo-like-approaches)
（TOSEM 2023，Java / Selenium 开源实现）**不生成 selector**。它的做法是：
selector 命中不到时，从整页候选元素里，用多个属性的**加权相似度**找出最像目标的那个。

`BySimpleSimilo.java` 的权重表：

| 属性 | 相似度函数 | 权重 |
|---|---|---:|
| `visibleText` | Levenshtein | 2.8 |
| `name` | Levenshtein | 2.85 |
| `type` | equality | 2.75 |
| `alt` | equality | 1.85 |
| `attributes` | 交集比较 | 1.8 |
| `neighborText` | 字符串集合 | 1.45 |
| `location` | 距离衰减 | 1.2 |
| `href` | equality | 0.95 |
| `ariaLabel` | Jaccard | 0.9 |
| `tag` | Jaccard | 0.8 |
| `id` | Levenshtein | 0.5 |
| `xpathId` | Levenshtein | 0.45 |
| `dimensions` | 面积 | 0.35 |
| `xpathChrome` | Jaccard | 0.1 |

用真实数据跑简化版（取我们有的 12 个属性，LCS 代替编辑距离）：

| 判据 | 结果 |
|---|---:|
| 旧 nth 路径 | 29/41 |
| Similo（宽：同 tag + 文本） | 41/41 |
| Similo（严格：+ 位置 ±250px） | 41/41 |
| **去掉位置权重（反向验证）** | **28/41** |

反向验证变红，说明那 12 条确实是靠多属性加权（尤其位置）救回的，不是恒等判据凑数。

**这是唯一能覆盖「class 整个消失」的方案**，也是本轮之前所有方案都漏掉的一层。

#### 3.7.1 ⚠️ 上面那个 41/41 不能当准确率用

后续用**受控破坏**重测了一遍（同一份 DOM，人为破坏定位依赖的信号，
ground truth 用 DOM 对象身份，零歧义；池 426 个可见元素，含 11 个 `.file-name` 兄弟作干扰）：

| 破坏类型 | 模拟的现实变化 | Top-1 | Top-3 | Top-5 |
|---|---|---:|---:|---:|
| 无破坏（基线） | — | 75/75 | 75/75 | 75/75 |
| 只毁 `class` | 改版重命名类名 | **64/75** | 65/75 | 73/75 |
| 只毁文本 | 数据更新（时间/文件名变） | 75/75 | 75/75 | 75/75 |
| **只改位置（+400px）** | 列表滚动 / 布局调整 | **40/75** | 43/75 | 43/75 |
| 毁 class + 文本 | 改版 + 数据同时变 | 63/75 | 64/75 | 72/75 |
| 全毁（只剩 tag） | 无任何信号 | **0/75** | 0/75 | 0/75 |

速度：**单目标 3 ms**（池 426 个），一次修复 75 条 **0.23 s**，500 条约 1.5 s。
瓶颈是 O(目标数 × 池大小)，可接受。

三个必须记住的结论：

1. **41/41 的判据本身分不清是哪一条。** 那 12 个 `-` 元素文本全同、位置相邻，
   `tag + 文本 + 位置 ±250px` 对它们一视同仁。真实 Top-1 是 **64/75**，不是 41/41。
2. **位置权重是双刃剑。** 去掉 `location` 权重后，基线从 75/75 掉到 **46/75**
   —— 说明它在起主要作用；但位置一变（滚动、布局调整），准确率就掉到 40/75。
3. **`cls` 权重几乎无效。** 实测 **69/75** 个目标的 class 组合与其他元素**完全相同**
   （`.file-name` × 11 这种），Jaccard 给它们同分，反而稀释了文本/位置信号。
   去掉 `cls` 后，class 破坏场景反而从 64/75 升到 **75/75**。

> 因此修复侧的产品形态只能是「**报告失效 + 给候选让人确认**」，
> 不能是「静默自愈自动替换」。15% 的误判率在有人确认时可接受，自动替换则会造成
> **静默错位**——而错位比失效更难查（失效至少是空的）。

---

## 4. 两个决定性发现

### 4.1 多候选零提升

`css-selector-generator` 给 8 条备选，跨快照仍是 **29/41，一条都没多救回**，命中全部发生在第 1 条。

原因：它给出的候选都是**同一个锚点的不同写法**，同生共死：

```
.m-recent img
.m-recent img:nth-of-type(1)
.m-recent img:nth-child(1)
.m-recent img:nth-of-type(1):nth-child(1)
.m-recent .menu-icon-wrapper img
```

锚点 `.m-recent` 一断，8 条全断。elbe 那 90 条多候选之所以有效，是因为它写的是
`a, b` 这种**不同来源**的定位，不是同一锚点的变体。

> 结论：多候选要有效，候选必须来自**不同策略/不同锚点**（Xpath-Tool 的 6 策略是对的），
> 不是同一生成器换个写法。

### 4.2 生成侧的天花板是页面结构，不是算法

对照快照里：

```
//div[contains(@class, "file-item")]   → 57 个   （还在）
//div[contains(@class, "file-name")]   →  0 个   （整个消失）
//div[contains(@class, "file-size")]   →  0 个   （整个消失）
```

41 个「元素还在」里有 12 个属于这类。它们的 `.file-name` / `.file-size` 类没了，
**任何 CSS / XPath / nth 都指向不存在的东西**。这正是所有生成方案卡在 29~31 的原因，
也解释了为什么优化生成规则只能拿到 +2。

---

## 5. 口径局限（必须如实说明）

1. **41/41 不等于「精确找对同一个元素」**，见 §3.7.1 的受控破坏重测：真实 Top-1 是
   **64/75**（class 变化场景）。判据是 `tag` + 文本 + 位置 ±250px，而那 12 个 `-` 元素
   文本完全相同、位置相近，判据分不清是哪一个。
2. 反向验证证明的是「位置权重在起作用」，**没**证明「找对了具体哪一个」。
3. 样本只是同一页面两个相近时刻的快照，不是改版前后，不能外推跨版本存活率。
4. Similo 是全页扫描 + 阈值判断，有运行时开销（实测 3 ms/目标，可接受）；
   「相似度最高」不等于「一定对」，**必须给候选让人确认，不能自动替换**。
5. 所有 E2E 数字都跑在临时归档上，跑完即删；两页共享数据事后核对未变
   （`p56cb…` 5 块 / 75 条，`p5756…` 0 / 0）。
6. **`cls` 权重建议去掉**：69/75 个目标的 class 组合与其他元素完全相同，
   Jaccard 对它们无区分度，反而稀释文本/位置信号（实测去掉后 class 场景 64→75/75）。

---

## 6. 结论方案：三层，不是一层

原「定稿方案」只有生成侧。更新后：

### ① 生成侧 —— 直接用成熟库，不自己写

引入 `css-selector-generator`，配置 `selectors` 优先级 + `blacklist`（状态词 / hash /
框架类名 / 长数字）。产物是**标准 CSS**，Selenium / Cypress / 浏览器 / Playwright 通用。

- 价值：可读、可配置、少造轮子、75/75 唯一命中、28 字符、190ms
- **不指望它提升跨快照命中**，不退化即达标
- 替换掉 `frontend/src/lib/regions.ts` 的 `stableSelector`

**明确不做**：
- 不用 `contains(@class, "x")` 裸子串（用精确 token 匹配）
- 不用文本作为主定位（33/45 是日期 / 版本，会变）
- 不用 Playwright 私有语法
- 不自己重写生成器（本轮实测证明成熟库已够用）

### ② 存储侧 —— 存指纹，不只存 selector

每条定位附带 Similo 式 artifact：`tag` / 自有文本 / `innerText` / `id` / `title` /
`href` / `alt` / `type` / `aria-label` / `class` 集合 / `x,y,w,h` / 邻居文本。

这是修复侧的输入，也是资产本身的一部分。改动点：`traceview/model.py`、
`routes_pages.py` 的 SaveBody，以及 `locators.json` 的形状。

### ③ 修复侧 + 失效检测

selector 命中不到时：
1. **明确报「这条坏了」**，不静默失败（静默失败 = 数据缺失伪装成正常）
2. 用多属性加权相似度从整页重新定位，给**候选列表让人确认**，不自动替换
3. 记录相似度分数与历史均值，偏离过大时告警（Similo 的 `updateOrWarn` 思路）

> 我们有**跨快照历史**，可以给「这个锚点在历史快照里是否一直指向同一元素」加一层验证。
> 这是 Playwright / V2 / Xpath-Tool / elbe 都没有的：它们只看一眼当前 DOM。

### 与上一版定稿方案的差异

| | 上一版 | 现在 |
|---|---|---|
| 生成器 | 自己写 XPath | **用 `css-selector-generator`**，省一轮实现与验证 |
| 多候选 | 当作主要收益 | 实测零提升，**降级为可选** |
| 核心机制 | 只做生成侧 | **加修复侧（Similo）**，这才是解决「随便用不了」的部分 |

### 6.4 模板定位（人确认的资产层，已实施）

`V11 / V9 / V8 …` 这类「同模板、只有名字不同」的行，逐行存 nth 必然随重排失效。
模板把它升级成「一个表达式 + 一个命名变量 → 一组」，见 `dom-regions.md` §6.4.3。

**它不是自动修复**，与 §3.7.1 的结论一致：变量名称（`desc`）**强制人工填写**，
采集只给预填建议、绝不落盘，探针结果不存盘、按当前快照现算。

四条值得记下来的实现约束：

1. **服务端只认 CSS**。`view/dom_match.py` 刻意不支持 XPath，所以 `syntax=xpath`
   的模板在服务端检测里如实报 `unsupported`，**不为它加第二套求值器** ——
   两套规则漂移比「判不了」更糟。能自动判的只有 CSS base 的「命中 0 → gone」。
2. **XPath 1.0 无正则、无转义**。正则只能作为「对 base 集合结果的 JS 过滤」，
   界面显式标注它不是一条可移植选择器；引号只能靠「换引号 / `concat()` 拆段」。
3. **`concat()` 拆段写错过一次**：`'"'`（包双引号）与 `"'"`（包单引号）看着几乎
   一样，错了照样是合法字符串，只有真求值才发现还原值不对。因此验证脚本
   `scripts/verify_template_expressions.py` 的判据是「真实 Chromium 求值结果 ==
   原值」，**不是**「表达式字符串 == 期望串」—— 后者会和实现一起写错、互相印证。
4. **收益边界写进 UI**：治重排 / 增删行 / 翻页；**不治** §4.2 的 class 消失
   （29/41 天花板，任何 selector 都指向不存在的东西）。

**第二轮：把 8 个字段砍到 3 个**（用户反馈"有点冗余"）。原设计要求人从下拉框里
选「文本还是属性」「从哪个节点取」，再填属性名 / 子孙选择器 —— 但**表达式自己
已经说清楚**了：`[normalize-space()="{{name}}"]` 取文本、`[@title="{{name}}"]`
取 `title`、`[.//span[...]]` 天然表达"从子孙取"。于是：

- 删掉 `kind` / `from` / `descendant` / `attribute` / `mode` / `expr`；
- 只保留正则（"等于某个值"和 `selector` 是同一件事的两条路，必然不一致）；
- 取值位置改由 `composeTemplate().valueExpr` 从谓词反推，**推不出来就报
  `unsupported`，绝不猜一个属性名**；
- 界面从 8 个平铺字段变成 4 行（表达式 / 变量名 + 正则 / 验证按钮 / 验证结果），
  没有折叠区、没有下拉框。

反推的边界是「谓词里出现层级符号或嵌套方括号」：`[.//span[contains(.,"{{name}}")]]`
里被比较的是 **span 的 `.`**，用命中节点求值会拿到外层文本，正则照样通过 ——
`×N` 与谓词实际选中的元素不是同一批，是一个**只说谎不报错**的假匹配。
（`contains(.,"{{name}}")` 要支持：那里的 `.` 就是命中节点自己的字符串值。
本轮一度把它误归到"子孙谓词"里拒掉，是测试用例的错，已修正。）

**第三轮：模板并进候选列表 + 变量名以 `{{}}` 为准**（用户反馈两点）。

1. **模板必须也是候选列表里的一条**。上一版模板是平行于候选的第二块 UI，
   于是"保存时到底存哪一条"变成两套互不知情的数据 —— 用户的原话是
   「不保存时是不是就会保留两种定位导致问题」。现在模板是候选里的一行
   （`basis: "template"`、徽章「整族」、置信度 90 不给满分），与普通候选
   **互斥**：选中非模板候选时保存会显式提交 `template: null`。
2. **变量名默认就是 `{{}}` 里那个名字**，不需要另填。
   `tokenOf()` 从表达式读、`varDesc()` 在留空时回退到它；落盘时 `variable.name`
   强制同步成派生值。顺带修掉一个**会阻断保存的真 bug**：`desc`/`pattern`
   曾是 `min_length=1` 而前端默认为空串 → 新建模板点保存直接 422，
   界面却全场正常。现在两者留空都合法（`pattern` 留空 = 整族都算命中）。

踩到并修掉的坑（都写进了断言）：

- **改表达式会让模板掉出选中态**：一开始拿 `template.expression` 当候选标识，
  改一次表达式后"选中值"失配，模板被静默判成「未选用」，保存时凭空丢失
  （UI 端到端报 `tplActive: '0'`）。改成与内容无关的 `TEMPLATE_CANDIDATE_KEY`。
- **点「改表达式」不激活这一条**：只开草稿不设选中，改完保存时 template
  没被提交（`active=0`）。现在点「改表达式」= 明确要用它，顺带激活。
- **测试脚本的旧 ElementHandle**：填过表达式后 React 换掉了节点，点旧句柄
  "点了没反应"。是脚本问题，不是产品问题 —— 但证明了"重取定位器"这一步不能省。
- **变量区不能跟着选中态收起**：用户明确要求「切换定位后不要自动收起」。
  展开态是独立状态（`templateEditorOpen`），默认展开，只有显式点收起才收。

**第四轮：正则生成**（用户禁止 `.+`，并要求研究成熟方案）。

调研结论（**没有能直接套用的成熟库**）：

| 方案 | 实际情况 | 能否直接用 |
|---|---|---|
| [greenery](https://github.com/qntm/greenery) | 正则是**代数运算**库（交并差、化简），不做"从样本推断" | 否 |
| [IJCAI-24 REI Challenge](https://www.ijcai.org/proceedings/2024/0717) | 研究基准，GPU 程序合成求**最小**正则 | 否（科研级） |
| [Bartoli/RegexGenerator](https://github.com/MaleLabTs/RegexGenerator) | 遗传算法，Java + 在线服务，面向文本抽取 | 否（跨语言、重） |
| [regex-inference (PyPI)](https://pypi.org/project/regex-inference/) | 调 ChatGPT 生成，附带 P/R/F1 评估 | 否（要外部 API） |

所以**自己写了约 40 行**，判据全部来自实测。真实归档 `4c9bc87e153fee76` 的
10 个 `div.file-name` 取值 + 表头「文件名」作负样本：

| 策略 | 命中正样本 | 误报表头 | 换一页还成立吗 |
|---|---:|---:|---|
| `^V\d+$` | 5/10 | 0 | **成立**（真泛化） |
| 精确列举 | 10/10 | 0 | **不成立**（会过期） |
| `^.+$` | 10/10 | 1 | 成立但等于不筛 |

这张表就是全部设计依据，两个结论：

1. **`.+` 禁止**。它能匹配任何非空串，等于不筛，却让人以为筛过了。
   所以正则**默认留空**（留空 = 明确的不筛，界面上写出来），
   要正则得点「按本页取值生成」——一个**显式动作**。
2. **精确列举是"会过期的正确"**。它 10/10 命中、0 误报，看起来最好，
   但把这一页的字面值写死了。所以它只做兜底，并且界面必须当场标
   `data-tv-var-literal-only`「只包含当前页的字面值」——否则人会拿它当长期资产。

生成顺序（前三条是泛化，第四条才兜底）：同前缀+数字 → 同前缀+数字+同后缀 →
同长度逐位字符类（日期这类形状）→ 精确列举。

---

## 7. 落地步骤与验收

| 阶段 | 内容 | 改动范围 | 可独立验收 |
|---|---|---|---|
| ① | 生成侧替换为 `css-selector-generator` + 黑名单 | 纯前端 `regions.ts` | ✅ 跨层零改动 |
| ② | 存储加 `artifact` 指纹字段 | `model.py` / `routes_pages.py` / `locators.json` | 需向后兼容旧数据 |
| ③ | 失效检测 + 相似度重定位 | 前端求值 + 后端 MCP 返回 | 需要 UI 展示候选 |

建议 ① 先做完并验收，确认收益再评估 ②③（要动存储契约和后端测试）。

### 验收标准

| 指标 | 现状 | ① 目标 |
|---|---:|---:|
| 含 nth 的 selector | 70/75 | ≤ 35/75 |
| 平均长度 | 76 字符 | ≤ 40 字符 |
| 生成耗时 | — | < 10 ms/条 |
| 当前页唯一命中 | 75/75 | 75/75（不退） |
| 跨快照命中 | 29/41 | ≥ 29/41（不退） |
| 可移植性 | 标准 CSS | 标准 CSS / XPath，无私有语法 |

> ⚠️ 「跨快照命中」如果只做到 29，不是失败 —— 生成侧本来就到顶了。
> 真正该在 ③ 里看的指标是「失效后能被重定位找回的比例」，以及「失效是否被明确报出来」。

---

## 8. 参考

- [`fczbkk/css-selector-generator`](https://github.com/fczbkk/css-selector-generator) — 可配置 CSS 生成，推荐用于 ①
- [`antonmedv/finder`](https://github.com/antonmedv/finder) — 最短 CSS 生成，实测含状态类，不采用
- [CSS Selector Generator Benchmark](https://fczbkk.github.io/css-selector-generator/benchmark/) — 各库速度 / 长度对比
- [Playwright `selectorGenerator.ts`](https://github.com/microsoft/playwright/blob/main/packages/injected/src/selectorGenerator.ts) — 打分排序引擎
- [`kolodny/playwright-injected`](https://github.com/kolodny/playwright-injected) — 上述引擎的独立抽取包
- [`kk520879/Xpath-Tool`](https://github.com/kk520879/Xpath-Tool) — 6 策略 + confidence + 稳定性评估
- [Similo (TOSEM 2023)](https://dl.acm.org/doi/10.1145/3571855) — 多属性相似度重定位
- [`ast-fortiss-tum/...similo-like-approaches`](https://github.com/ast-fortiss-tum/web-element-localization-using-similo-like-approaches) — Similo 开源实现（权重表在 `BySimpleSimilo.java`）
- [ROBULA+](https://relatedrepos.com/gh/cyluxx/robula-plus) — `//*` 逐级特化的学术基线
- [xpanther](https://pypi.org/project/xpanther/) — XPath 组合穷举，实测性能不可用
- [Healenium](https://healenium.io/) — 自愈型，解决「失效后修复」不解决「生成时就稳」
- [Katalon Smart XPath](https://www.katalon.com/resources-center/blog/smart-xpath-generator) — 邻居 XPath 思路
- 本地参考：`V2/frontend/src/lib/annotate/script.ts`（10 级策略链）
- 本地参考：`D:\PyProject\tools\elbe-ui-platform\business\elbe_ui_testing_web_ops`（人工定位资产库）
