# Trace 录制扩展（rebuild）

在**真实浏览器**里操作页面，把点击 / 输入 / 导航采集为 Playwright 兼容的
`trace.zip`，停止时直接上传到 traceview（rebuild）并同步完成导入。

## 为什么需要它

Playwright 的 `tracing.start()` 只能在自动化脚本里开。很多真实问题发生在
**人手操作**的场景（某个按钮点了没反应、弹窗顺序不对），而这些场景没有脚本
可跑。这个扩展补的就是这一段：人怎么点，就怎么记。

产出格式与 Playwright 官方 trace 的**子集**一致，所以 rebuild 的解析、渲染、
AI 定位链路可以直接吃。

## 安装（加载未打包扩展）

**推荐：从服务直接下载预配置包**——包里的平台地址已经是你的服务地址，装完不用填。

```bash
curl -OJ http://<服务地址>:9411/api/extension/zip
```

1. 解压得到的 zip（有 `manifest.json` 的那一层才是扩展目录）
2. Chrome 打开 `chrome://extensions`
3. 右上角打开「开发者模式」
4. 点「加载已解压的扩展程序」，选**那个目录**
5. 在任意 http(s) 页面上点扩展图标 → 平台地址已预填 → 「开始录制」

从仓库直接装（本机开发）则跳过第 1 步，第 4 步选 **`rebuild/extension/`**，
然后在 popup 里把平台地址填成 `http://127.0.0.1:9411`。

录完点「停止并上传」，popup 会给出 `trace #N` 链接，点开就是解析结果。

> **开发者模式不要关**：关掉后 Chrome 会禁用所有未打包扩展。
> 也**没有"一键安装"**：Chrome 品牌版已移除 `--load-extension` 启动参数
> （Chromium / Chrome for Testing 仍可用），商店上架要审核，企业强装要管理员。
> 详见 `../README.md` 的「部署后怎么把扩展发给别人」。

## 录了什么

| 内容 | 来源 | 说明 |
|---|---|---|
| 动作（click / dblclick / fill / press / goto） | content script 监听 | 每次动作前后各一份 DOM 快照 |
| 点击坐标 | 动作事件 | 写在 `after` 事件上 |
| press 的按键名 | `params.key` | Enter / Tab / Escape |
| 完整 DOM 快照 | 序列化 `document.documentElement` | **不内联 CSS**，样式靠资源链路 |
| 静态资源 | `host_permissions` 下抓取 | 按 sha1 存 `resources/{sha1}` |
| 截图 | `captureVisibleTab` | 每步最多一张，见下 |
| 接口元数据 | `webRequest` | 方法 / URL / 状态 / 耗时 |

## 三条已知限制（都是刻意的能力边界）

### 1. 只录当前标签页的主帧

不做多标签页录制：两个页面的全量 DOM 树会挤进同一个 `frame@main`，快照序列
混在一起，坐标与元素会**静默错配**。多标签页需要「每 tab 独立 `page@`/`frame@`
身份」的另一套协议，代价大于收益，所以明确只录一个。

iframe 内的元素也录不到（序列化只走主文档）。

### 2. 截图是**采样**，不是逐帧

Chrome 硬限制 `captureVisibleTab` 2 次/秒，所以节流到 **600ms** 一次；
会话上限 **120 帧 / 8MB**。触顶后停止抓取，popup 会如实报告帧数。

含义：相邻两个动作间隔很短时，可能只有一张图；页面静止时也不会重复出帧。
`traceview` 的 `delta_ms` 字段会告诉你「这张图离这一步多远」——判断它能不能
代表那一刻请看那个值，不要假设精确。

### 3. 接口只有元数据，**没有响应正文**

拿响应体需要 `chrome.debugger`，那会在页面顶部挂「正在调试此浏览器」横幅、
并与用户自己的 DevTools 互斥。一个静默降级为元数据的面，比一个会打断用户的
完整面更可用。

所以录制出来的 trace，`list_network_requests` 能看到「调了哪个接口、状态码、
多快」，但 `get_network_request` 的 `response_body` 会是空。
要看正文请用 Playwright 脚本录制（`context.tracing.start()` 自带完整 HAR）。

## 与 rebuild 的契约

实现上只有两个文件跨进程传格式，别处不重复定义：

- `recorder/trace-builder.js` → `trace.trace`（NDJSON：`before` / `after` /
  `frame-snapshot` / `screencast-frame`）
- `recorder/resources.js` → `trace.network`（`resource-snapshot`）+ `resources/{sha1}`

两者的消费方分别是 `traceview/parse/events.py` 与 `traceview/parse/network.py`。
`tests/test_extension_contract.py` **用 node 真跑这两个模块**再喂给导入链路 ——
不是用 Python 复刻格式，所以插件改了测试会红。

## 已知与 Playwright 官方 trace 的差异

| | 官方 trace | 本扩展 |
|---|---|---|
| `_resourceType` | Playwright 判定 | 由 hook 位置推断（`xhr` / `fetch`） |
| 资源条目名 | `resources/{sha1}.css` | `resources/{sha1}`（无扩展名，靠 `mimeType` 判类型） |
| `input` 快照 | 有（输入过程中的中间态） | 无（体积大头，对定位无增量） |
| `log` 事件 | 有（locator 重试链） | 无（扩展没有对应机制，编一份就是伪造证据） |
| `console` / `dialog` | 有 | 无（需 MAIN world 注入） |
