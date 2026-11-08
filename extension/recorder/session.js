// 录制会话管理：每次只允许一个 tab 录制（刻意不做多 tab，见下）。
//
// REC_START → 注入 content/recorder.js → REC_EVENT 累积到 TraceBuilder
//           → REC_RESOURCES / REC_NETWORK 收资源与接口
//           → REC_STOP 打包 trace.zip → POST /api/traces（**同步导入**）
//           → 直接拿到终态（trace_id / action_count …）
//
// ★ 与 V2 原版的三处契约差异：
//
// 1. **上传端点是 `POST /api/traces`（multipart `file`）**，不是
//    `/api/projects/{id}/traces/upload`。rebuild 没有 project 概念。
// 2. **不需要轮询 `/api/imports`**：rebuild 的上传接口是**同步解析**的
//    （实测 9.3MB 的 trace 约 70ms），响应体就是终态。原版的
//    `pollImport()` 是为了适配 V2 的异步状态机 —— 在 rebuild 上它只会
//    白白多打 N 次请求，还会因为 `import_id` 不存在而误报超时。
// 3. **单 tab**：删掉了 `onTabActivated` / `onTabCreated` 的自动注入。
//    原版会在你切换标签页时把录制焦点挪过去，于是两个页面的全量 DOM 树
//    **挤进同一个 `frame@main`**，快照序列混在一起，坐标与元素静默错配。
//    多 tab 需要"每 tab 独立 page@/frame@ 身份"，那是另一套协议；
//    与其半吊子，不如明确只录一个标签页，并在 README 里说清。

import { TraceBuilder } from "./trace-builder.js";
import { ResourceCollector } from "./resources.js";
import { buildZip } from "./zip.js";

/** 截图节流：Chrome 硬限制 `captureVisibleTab` 2 次/秒。 */
const SHOT_MIN_INTERVAL_MS = 600;
/** 会话截图上限（帧数 / 字节）。触顶后停止抓取并如实回报。 */
const SHOT_MAX_FRAMES = 120;
const SHOT_MAX_BYTES = 8 * 1024 * 1024;
/** 截图最长边；越大越清晰，但 zip 体积线性增长。 */
const SHOT_MAX_WIDTH = 1280;
const SHOT_QUALITY = 0.75;

/** webRequest 只看这些资源类型 —— 静态资源由 ResourceCollector 抓字节就够了。 */
const API_RESOURCE_TYPES = new Set(["xmlhttprequest", "xhr", "fetch", "main_frame", "sub_frame"]);

let session = null;
let lastResult = null;
/**
 * 最近一次截图失败的原因。
 *
 * ★ 放在**模块级**而不是 session 上：`session` 会在 `stopRecording` 的
 * finally 里被置空，那时正在飞的截图回调再去写 `lastShotError` 就写到了
 * 一个已经没人读的对象上 —— 表现是"失败次数涨了、原因永远是空"。
 * 这个变量活到下一次录制开始。
 */
let lastShotError = "";

//: 已注册的录制标签页集合。单 tab 模式下通常只有 1 个（导航后仍是同一个 tabId）。
const _recordedTabIds = new Set();

export function initRecorder() {
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    // 只接受扩展自身上下文的消息（popup / content script），拒绝页面脚本与外部注入
    if (!sender || sender.id !== chrome.runtime.id) return false;
    switch (msg?.type) {
      case "REC_START":
        startRecording(msg.payload)
          .then((r) => sendResponse({ ok: true, ...r }))
          .catch((e) => sendResponse({ ok: false, error: String(e?.message || e) }));
        return true;
      case "REC_STOP":
        stopRecording()
          .then((r) => sendResponse({ ok: true, ...r }))
          .catch((e) => sendResponse({ ok: false, error: String(e?.message || e) }));
        return true;
      case "REC_STATE":
        sendResponse(stateView());
        return false;
      case "REC_EVENT":
        onRecorderEvent(msg.event, sender);
        return false;
      case "REC_RESOURCES":
        onRecorderResources(msg.urls, sender);
        return false;
      case "REC_NETWORK":
        onRecorderNetwork(msg.entry, sender);
        return false;
      case "REC_HEARTBEAT":
        // 空处理即可：消息本身会重置 service worker 空闲计时
        return false;
      case "REC_CAPTURE_NOW":
        captureNow(sendResponse);
        return true;
    }
    return false;
  });

  chrome.webNavigation.onCommitted.addListener(onNavCommitted);
  chrome.tabs.onRemoved.addListener(onTabRemoved);
  initWebRequest();
}

function stateView() {
  return {
    recording: !!session && session.status === "recording",
    uploading: !!session && session.status === "uploading",
    actionCount: session?.builder?.actionCount || 0,
    frameCount: session?.builder?.frameCount || 0,
    apiCount: session?.resources?.apiCount || 0,
    tabId: session?.tabId ?? null,
    shotFailures: session?.shotFailures ?? 0,
    shotError: lastShotError || "",
    skippedShots: session?.skippedShots ?? 0,
    lastResult,
  };
}

async function startRecording({ server }) {
  if (session) throw new Error("已有录制会话进行中");
  const base = String(server || "").replace(/\/+$/, "");
  if (!/^https?:\/\//.test(base) || !base.slice(base.indexOf("://") + 3)) {
    throw new Error("平台地址必须是 http(s) 地址");
  }

  // 同步抢占会话（第一个 await 之前），避免两个 REC_START 交错同时通过守卫
  session = {
    tabId: null,
    server: base,
    builder: new TraceBuilder(),
    resources: new ResourceCollector(),
    status: "recording",
    startedAt: Date.now(),
    shots: 0,
    shotBytes: 0,
    lastShotAt: 0,
    pendingShot: null,
    shotFailures: 0,
    webRequestKeys: new Set(),
  };
  lastResult = null;
  lastShotError = "";   // 新会话从零开始计

  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) throw new Error("找不到当前标签页");
    if (!/^https?:/.test(tab.url || "")) throw new Error("仅支持 http(s) 页面录制");
    session.tabId = tab.id;
    _recordedTabIds.clear();
    _recordedTabIds.add(tab.id);

    await injectRecorder(tab.id);
    await chrome.action.setBadgeBackgroundColor({ color: "#b5451b" });
    await chrome.action.setBadgeText({ text: "REC" });
    return { tabId: tab.id };
  } catch (e) {
    // 注入/徽标失败必须回滚会话，否则模块永久卡在"已有录制会话进行中"
    session = null;
    throw e;
  }
}

async function injectRecorder(tabId) {
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ["content/recorder.js"],
  });
}

function onNavCommitted(details) {
  if (!session || session.status !== "recording") return;
  if (details.frameId !== 0) return;
  if (!_recordedTabIds.has(details.tabId)) return;
  if (!/^https?:/.test(details.url || "")) return;
  // 导航后重新注入；新页面 recorder 会在 load 后补发 page.goto 事件
  injectRecorder(details.tabId).catch(() => {});
}

function onTabRemoved(tabId) {
  _recordedTabIds.delete(tabId);
  if (!session || session.status !== "recording") return;
  if (tabId === session.tabId) {
    // 录制的那个 tab 被关闭：自动停止并把已有数据存下来
    stopRecording().catch(() => {
      session = null;
    });
  }
}

async function captureNow(sendResponse) {
  if (!session || session.status !== "recording") {
    sendResponse({ ok: false, error: "当前没有录制会话" });
    return;
  }
  try {
    const resp = await chrome.tabs.sendMessage(session.tabId, { type: "REC_CAPTURE_NOW" });
    sendResponse({ ok: !!resp?.ok, error: resp?.error || null });
  } catch (e) {
    sendResponse({ ok: false, error: String(e?.message || e) });
  }
}

function onRecorderEvent(event, sender) {
  if (!session || session.status !== "recording") return;
  if (!sender?.tab?.id || !_recordedTabIds.has(sender.tab.id)) return;
  if (!event?.kind) return;
  try {
    session.builder.add(event);
  } catch (e) {
    console.warn("录制事件处理失败", e);
  }
  // 动作落定后补一张真实截图（带节流，见 takeScreenshot）
  scheduleScreenshot();
}

function onRecorderResources(urls, sender) {
  if (!session || session.status !== "recording") return;
  if (!sender?.tab?.id || !_recordedTabIds.has(sender.tab.id)) return;
  session.resources.addUrls(urls);
}

function onRecorderNetwork(entry, sender) {
  if (!session || session.status !== "recording") return;
  if (!sender?.tab?.id || !_recordedTabIds.has(sender.tab.id)) return;
  if (!entry) return;
  session.resources.addNetworkEntry(entry).catch(() => {});
}

// ---------------------------------------------------------------------------
// 截图
// ---------------------------------------------------------------------------

/**
 * 安排一次截图（节流 + 上限）。
 *
 * ★ 为什么需要它：`get_screenshot` 用的是 trace 里的 `screencast-frame`，
 * 而扩展拿不到 Playwright 的 screencast（那需要 CDP）。没人补帧的话，
 * 每一份录制出来的 trace 调 `get_screenshot` 都恒返回 404 no_screencast ——
 * "截图"这个能力对自制 trace 完全失效。
 *
 * 三条硬约束（都不是可选优化）：
 * - Chrome 限制 `captureVisibleTab` **2 次/秒**，快了直接抛错；
 *   节流到 600ms 一次，宁可少拍也不能让录制被异常打断。
 * - 只有**活动标签页**能截。用户在录制中途切走，会截到别的页面 ——
 *   所以每次截图前核对 `tab.active`。
 * - 触顶（120 帧 / 8MB）后停止并记下事实，停止时如实报告，
 *   不假装"每步都有图"。
 */
function scheduleScreenshot() {
  if (!session || session.status !== "recording") return;
  if (session.shots >= SHOT_MAX_FRAMES || session.shotBytes >= SHOT_MAX_BYTES) return;
  if (session.pendingShot) return; // 已有一张在飞，等它落地

  const now = Date.now();
  const wait = Math.max(0, SHOT_MIN_INTERVAL_MS - (now - session.lastShotAt));
  // ★ 用 `chrome.alarms`-less 的简单做法：不依赖 setTimeout 的可靠性。
  //
  // MV3 的 service worker 空闲会被回收，`setTimeout` 的定时器**可能永远不触发**
  // （表现就是 shotFailures 涨、却没有任何错误 —— 因为回调根本没跑，
  // 而失败计数来自别处）。所以这里改成：需要等待就 `await` 一段，
  // 在 sendMessage 的 async 回调链里完成，不把工作留给定时器。
  const run = async () => {
    try {
      if (wait > 0) await new Promise((r) => setTimeout(r, wait));
      if (!session || session.status !== "recording") return;
      await takeScreenshot();
    } finally {
      // ★ 必须在结束时清空，否则 `pendingShot` 永远是一个 truthy 的
      // Promise，上面的 `if (session.pendingShot) return` 会把**之后所有**
      // 截图全部挡掉 —— 表现是"只有第一个动作可能出图"，而这与
      // "每一步都没有图"看起来几乎一样。
      session.pendingShot = null;
    }
  };
  session.pendingShot = run().catch((e) => {
    if (!session) return;
    session.shotFailures += 1;
    lastShotError = String(e?.message || e);
    console.warn("[trace-rec] 截图失败：", lastShotError);
  });
}

async function takeScreenshot() {
  // ★ 停止/上传中不再抓帧：`stopRecording` 会把 status 改成 uploading，
  // 此后到达的调度请求应当静默丢弃，**不能计入失败**
  // （否则每次停止都会凭空涨几次 shotFailures，把真实失败率淹掉）。
  if (!session || session.status !== "recording") return;
  const s = session;
  s.shotInFlight = true;
  try {
    const tab = await chrome.tabs.get(s.tabId);

    // ★ 不在这里判 `tab.active` 就放弃。
    //
    // `captureVisibleTab(windowId)` 截的是该窗口的**活动**标签页；如果录制的
    // tab 恰好不是活动的，我们截到的是别的页面 —— 那是必须避免的污染。
    // 但实测 `chrome.tabs.get()` 返回的 `active` 在"窗口刚被切前后台、
    // 或 popup 刚关闭"的瞬间会滞后，直接 return 会把**本来可以截**的帧
    // 全丢掉（表现为 shotFailures 一路涨、shotError 却是空 —— 因为根本没进
    // catch）。所以改成：先截，再用 `tabs.query({active:true})` 核对
    // 截到的确实是录制的那个 tab；不是就丢弃这一帧。
    //
    // 仍然只截活动页，所以"用户切走了还继续拍"这种污染不会发生：
    // 核对失败即丢弃，不写入 builder。
    const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, {
      format: "jpeg",
      quality: 80,
    });
    if (!dataUrl) return;

    const activeTab = await chrome.tabs.query({ active: true, windowId: tab.windowId });
    if (activeTab[0]?.id !== s.tabId) {
      // 截到的不是录制页 —— 丢弃，不污染数据。
      // ★ 这不算"失败"，但必须留下计数：否则"没有截图"到底是
      // "没截到"还是"截到了别人"就分不清（两者处置完全不同）。
      s.skippedShots = (s.skippedShots || 0) + 1;
      return;
    }
    s.lastShotAt = Date.now();

    const blob = await (await fetch(dataUrl)).blob();
    const shrunk = await shrinkJpeg(blob);
    const bytes = new Uint8Array(await shrunk.arrayBuffer());
    if (!bytes.byteLength) return;
    if (s.shotBytes + bytes.byteLength > SHOT_MAX_BYTES) return;

    const ts = Date.now();
    // 名字与 Playwright 同形：`page@<id>-<wallTimeMs>.jpeg`（不是真 sha1，
    // 但 traceview 只把它当 zip 内条目名用，见 parse/screencast.py）
    const name = `page@1-${ts}.jpeg`;
    const bmp = await createImageBitmap(shrunk);
    s.builder.addScreencastFrame({
      name,
      ts,
      width: bmp.width,
      height: bmp.height,
      data: bytes,
    });
    bmp.close?.();
    s.shots += 1;
    s.shotBytes += bytes.byteLength;
  } catch (e) {
    // 截图失败不能中断录制：记一次失败，停止时如实报告。
    // 把原因留在 console + lastError 里 —— 只记次数会让
    // "为什么一张都没拍成"变成必须读源码才知道。
    s.shotFailures += 1;
    lastShotError = String(e?.message || e);
    console.warn("[trace-rec] captureVisibleTab 失败：", lastShotError);
  } finally {
    s.shotInFlight = false;
  }
}

/** 缩到最长边 `SHOT_MAX_WIDTH`，返回 JPEG Blob。失败时返回原图。 */
async function shrinkJpeg(blob) {
  try {
    const bmp = await createImageBitmap(blob);
    if (bmp.width <= SHOT_MAX_WIDTH) {
      bmp.close?.();
      return blob;
    }
    const scale = SHOT_MAX_WIDTH / bmp.width;
    const w = Math.round(bmp.width * scale);
    const h = Math.round(bmp.height * scale);
    const canvas = new OffscreenCanvas(w, h);
    const ctx = canvas.getContext("2d");
    ctx.drawImage(bmp, 0, 0, w, h);
    bmp.close?.();
    return await canvas.convertToBlob({ type: "image/jpeg", quality: SHOT_QUALITY });
  } catch {
    return blob;
  }
}

// ---------------------------------------------------------------------------
// webRequest：接口**元数据**
// ---------------------------------------------------------------------------

/**
 * 注册 webRequest 观察器（录制才生效，停止即摘）。
 *
 * ★ 这是"接口请求"这一栏对自制 trace 从空变有的唯一途径。
 * content script 的 fetch/XHR hook 跑在隔离 world，看不到页面真实流量；
 * `webRequest` 在浏览器层就有，能看到 method/status/mime/耗时。
 *
 * 能力边界：**拿不到响应体**。那需要 `chrome.debugger`，会在页面顶部挂
 * "正在调试此浏览器"横幅并与用户 DevTools 互斥 —— 一个静默降级为元数据
 * 的面，比一个会打断用户的面更可用。前端与 README 都直说不记正文。
 *
 * `_resourceType` 必须写成 `xhr`/`fetch`：traceview 的 `is_api` 直接看它，
 * 写别的值（哪怕语义更准）会让"接口请求"屏与 MCP 的
 * `list_network_requests` 同时漏掉所有行。
 */
function initWebRequest() {
  chrome.webRequest.onCompleted.addListener(
    (details) => {
      if (!session || session.status !== "recording") return;
      if (details.tabId !== session.tabId) return;
      if (!API_RESOURCE_TYPES.has(details.type)) return;
      if (details.statusCode < 200) return;
      collectWebRequest(details, "completed");
    },
    { urls: ["http://*/*", "https://*/*"] },
  );

  chrome.webRequest.onErrorOccurred.addListener(
    (details) => {
      if (!session || session.status !== "recording") return;
      if (details.tabId !== session.tabId) return;
      if (!API_RESOURCE_TYPES.has(details.type)) return;
      collectWebRequest(details, "error");
    },
    { urls: ["http://*/*", "https://*/*"] },
  );
}

function collectWebRequest(details, how) {
  const s = session;
  if (!s) return;
  // 同一请求可能被 onCompleted 与 onErrorOccurred 各报一次；
  // requestId 是浏览器给的稳定标识，直接用它去重（比时间窗更准）。
  const key = `${details.requestId}|${how}`;
  if (s.webRequestKeys.has(key)) return;
  s.webRequestKeys.add(key);

  // main_frame 的响应体就是 HTML，已被快照覆盖；只当"接口"记会误导，
  // 所以只在它是 xhr/fetch 时标成接口类型，其余保留浏览器给的 type。
  const isApi = details.type === "xmlhttprequest" || details.type === "fetch";
  s.resources.addRequestMeta({
    url: details.url,
    method: details.method,
    statusCode: details.statusCode || 0,
    mimeType: "",
    startTime: details.timeStamp,
    endTime: details.timeStamp,
    resourceType: isApi ? (details.type === "fetch" ? "fetch" : "xhr") : details.type,
  });
}

// ---------------------------------------------------------------------------
// 停止 + 上传
// ---------------------------------------------------------------------------

async function stopRecording() {
  if (!session) throw new Error("当前没有录制会话");
  const s = session;
  s.status = "uploading";

  try {
    // ★ pendingShot 现在是一个 Promise（不是定时器 id）：等它落地即可，
    // 不能 clearTimeout —— 那样会让"正在等的截图"变成永远不 resolve。
    if (s.pendingShot) {
      await s.pendingShot.catch(() => {});
      s.pendingShot = null;
    }
    // 再等一遍在飞的那张（上面 await 的是调度链，takeScreenshot 自身也有标记）
    for (let i = 0; i < 40 && s.shotInFlight; i++) {
      await new Promise((r) => setTimeout(r, 50));
    }
    try {
      // 向已注册的 tab 发送 teardown
      for (const tid of _recordedTabIds) {
        try {
          await chrome.tabs.sendMessage(tid, { type: "REC_TEARDOWN" });
        } catch {
          /* 页面已关闭/导航中，忽略 */
        }
      }
    } catch {
      /* 忽略 */
    }
    // 徽标清理失败不能中断收尾流程（否则 session 永远卡在 uploading）
    try {
      await chrome.action.setBadgeText({ text: "" });
    } catch {
      /* 忽略 */
    }

    const actionCount = s.builder.actionCount;
    if (actionCount === 0) throw new Error("未录制到任何动作");

    // 等资源抓取队列排空（超时则上传已完成部分）
    await s.resources.settle();

    const files = [
      { name: "trace.trace", data: new TextEncoder().encode(s.builder.buildNdjson()) },
    ];
    const networkNdjson = s.resources.buildNetworkNdjson();
    if (networkNdjson) {
      files.push({ name: "trace.network", data: new TextEncoder().encode(networkNdjson) });
      files.push(...s.resources.zipEntries());
    }
    // 截图资源条目（与 trace.trace 里的 screencast-frame 行对应）
    files.push(...s.builder.frameEntries());
    const zipBlob = await buildZip(files);

    const form = new FormData();
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    form.append("file", zipBlob, `recorded-${stamp}.zip`);

    // ★ rebuild 的上传接口是**同步解析**的：响应体就是终态，不需要轮询。
    const res = await fetch(`${s.server}/api/traces`, { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      // 状态码语义由后端定义，透传它的 detail 而不是自己编一句话
      const detail = data?.detail || data?.message || `HTTP ${res.status}`;
      throw new Error(`上传失败：${detail}`);
    }

    lastResult = {
      ok: data?.status === "ready",
      traceId: data?.trace_id ?? null,
      traceKey: data?.trace_key ?? "",
      status: data?.status ?? "unknown",
      actionCount,
      frameCount: s.builder.frameCount,
      apiCount: s.resources.apiCount,
      resourceCount: s.resources.entries.length,
      shotFailures: s.shotFailures,
      // 失败原因必须能报出来 —— 只给次数的话，"为什么一张都没拍成"
      // 就得读源码才能知道（这一条正是调试 captureVisibleTab 时踩出来的）
      shotError: lastShotError || "",
      finishedAt: Date.now(),
    };
    return { ...lastResult };
  } finally {
    // 外层 finally：无论上传/打包/徽标哪一步失败，会话都必须释放
    _recordedTabIds.clear();
    session = null;
  }
}
