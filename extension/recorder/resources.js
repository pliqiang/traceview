// 资源采集器（background）：录制期间用 host 权限抓取页面引用的静态资源，
// 停止时产出 trace.network（resource-snapshot 行）与 resources/{sha1} 文件。
//
// 后端契约（traceview/parse/resources.py + parse/network.py）：
//   {"type":"resource-snapshot","snapshot":{"request":{"url","method"},
//    "response":{"status","content":{"_sha1","mimeType","size"}}}}
// 渲染端据 url_index(url→sha1) 把快照内 URL 改写为 /api/resources/{trace_key}/{sha1}。
//
// ★ 条目名**不加扩展名**（`resources/{sha1}`），与 Playwright 的
// `resources/{sha1}.css` 形态不同。这不是疏忽：
// rebuild 的 CSS 判定已改为「mimeType **或** 后缀」双判（见
// parse/resources.read_css_bundle），所以扩展不需要制造一个假的扩展名，
// 也就不用维护一条跨端命名契约。`resource_candidates` 是前缀匹配，
// 两种形态都能读。

const MAX_RESOURCE_BYTES = 5 * 1024 * 1024; // 单资源上限
const MAX_TOTAL_BYTES = 50 * 1024 * 1024; // 会话总量上限
const MAX_CONCURRENT = 4;
const FETCH_TIMEOUT_MS = 10000;
const CSS_URL_RE = /url\(\s*(['"]?)([^'"]+)\1\s*\)/g;

//: 响应/请求 URL 里出现这些词就整条跳过（凭据可能在 query 里）。
const SENSITIVE_RE = /(password|passwd|token|secret|authorization|api[_-]?key|login|signin|auth)(\/|[?&=]|$)/i;

function resourceType(mime, url) {
  if (mime.includes("css") || /\.css(\?|$)/.test(url)) return "stylesheet";
  if (mime.startsWith("image/")) return "image";
  if (mime.startsWith("font/") || /\.(woff2?|ttf|otf|eot)(\?|$)/.test(url)) return "font";
  if (mime.includes("javascript")) return "script";
  return "other";
}

async function sha1Hex(data) {
  const digest = await crypto.subtle.digest("SHA-1", data);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export class ResourceCollector {
  constructor() {
    /** 已成功入库的 URL（静态资源去重用）。 */
    this.seen = new Set();
    /** 队列内待抓取的 URL（去重；抓取失败后移除以便重试）。 */
    this._queued = new Set();
    /** { url, sha1, mime, size, status, data, method, resourceType, startTime, endTime } */
    this.entries = [];
    /**
     * 接口调用的去重键集合。
     *
     * ★ 与 `seen` 分开是必须的：静态资源按 URL 去重是对的（同一张图抓一次就够），
     * 但**接口不行** —— 同一个 `POST /api/cart` 在一次录制里会被调用多次，
     * 按 URL 去重会把它们吞成一条，于是"这个接口调了 3 次、第 2 次 500"
     * 这个关键事实消失。键里带秒级时间窗，既能区分重复调用，
     * 又能吸收同一请求被 onCompleted/onErrorOccurred 双报的情况。
     */
    this._apiKeys = new Set();
    this.totalBytes = 0;
    this.startTime = Date.now();
    this._queue = [];
    this._active = 0;
  }

  addUrls(urls) {
    for (const url of urls || []) {
      if (typeof url !== "string" || !/^https?:/.test(url)) continue;
      if (SENSITIVE_RE.test(url)) continue;
      if (this.seen.has(url) || this._queued.has(url)) continue;
      this._queued.add(url);
      this._queue.push(url);
    }
    this._pump();
  }

  /**
   * content script 捕获的 XHR/fetch 条目入库。
   *
   * ★ 去重键是 `(method, url, 秒级时间窗)`，不是 URL —— 见 `_apiKeys` 的说明。
   * 返回 true 表示真的入库了（调用方据此统计"抓到几条接口"）。
   */
  async addNetworkEntry(entry) {
    const { url, method, status, mimeType, startTime, endTime, data, resourceType } = entry || {};
    if (!url || !data || !data.byteLength) return false;
    if (SENSITIVE_RE.test(url)) return false;
    if (this.totalBytes + data.byteLength > MAX_TOTAL_BYTES) return false;

    const verb = String(method || "GET").toUpperCase();
    const bucket = Math.floor((startTime || Date.now()) / 1000);
    const key = `${verb} ${url} #${bucket}`;
    if (this._apiKeys.has(key)) return false;

    const mime = mimeType || "application/octet-stream";
    const sha1 = await sha1Hex(data);
    this.entries.push({
      url,
      sha1,
      mime,
      size: data.byteLength,
      status: status || 200,
      data,
      method: verb,
      // ★ _resourceType 必须是 xhr|fetch，否则 traceview 的 is_api 恒 false，
      // "接口请求"屏与 list_network_requests 的口径同时失效。扩展只能直接
      // 观察到 fetch/XHR，所以按调用方式标注。
      resourceType: resourceType || (verb === "GET" ? "fetch" : "xhr"),
      startTime,
      endTime,
    });
    this._apiKeys.add(key);
    this.totalBytes += data.byteLength;
    return true;
  }

  /**
   * webRequest 观察到的请求**元数据**（无响应体）。
   *
   * ★ 只记元数据是刻意的能力边界：拿响应体需要 `chrome.debugger`，
   * 那会在页面顶部挂"正在调试此浏览器"横幅、并与用户自己的 DevTools
   * 互斥。一个静默降级的元数据面，比一个会打断用户的完整面更可用。
   * 界面上也直说不记正文，不留错觉。
   */
  addRequestMeta(meta) {
    const { url, method, statusCode, mimeType, startTime, endTime, resourceType } = meta || {};
    if (!url || !/^https?:/.test(url)) return false;
    if (SENSITIVE_RE.test(url)) return false;
    const verb = String(method || "GET").toUpperCase();
    const bucket = Math.floor((startTime || Date.now()) / 1000);
    const key = `${verb} ${url} #${bucket}`;
    if (this._apiKeys.has(key)) return false;
    this._apiKeys.add(key);
    this.entries.push({
      url,
      sha1: "", // 无字节：渲染端据此知道"这条只有元数据"
      mime: mimeType || "",
      size: 0,
      status: statusCode || 0,
      data: null,
      method: verb,
      resourceType: resourceType || (verb === "GET" ? "fetch" : "xhr"),
      startTime,
      endTime,
      metaOnly: true,
    });
    return true;
  }

  _pump() {
    while (this._active < MAX_CONCURRENT && this._queue.length) {
      const url = this._queue.shift();
      this._active++;
      this._fetchOne(url)
        .catch(() => {})
        .finally(() => {
          this._active--;
          this._pump();
        });
    }
  }

  async _fetchOne(url) {
    try {
      if (this.totalBytes >= MAX_TOTAL_BYTES) return;
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), FETCH_TIMEOUT_MS);
      let res;
      try {
        // host_permissions <all_urls> 下扩展 fetch 不受 CORS 限制；带凭据以覆盖需登录的资源
        res = await fetch(url, { signal: ctrl.signal, credentials: "include" });
      } finally {
        clearTimeout(timer);
      }
      if (!res.ok) return;
      const buf = new Uint8Array(await res.arrayBuffer());
      if (!buf.length || buf.length > MAX_RESOURCE_BYTES) return;
      if (this.totalBytes + buf.length > MAX_TOTAL_BYTES) return;

      const mime = (res.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
      const sha1 = await sha1Hex(buf);
      this.entries.push({
        url,
        sha1,
        mime,
        size: buf.length,
        status: res.status,
        data: buf,
        method: "GET",
        resourceType: resourceType(mime, url),
      });
      this.totalBytes += buf.length;
      // 成功后才标记 seen：失败/被跳过的 URL 之后可被再次 addUrls 兜底
      this.seen.add(url);

      // CSS 内的 url() 引用（字体/背景图）递归入队；跨域 CSS 的内部引用只有这里能拿到
      if (mime.includes("css") || /\.css(\?|$)/.test(url)) {
        const css = new TextDecoder().decode(buf);
        const refs = [];
        for (const m of css.matchAll(CSS_URL_RE)) {
          const raw = m[2].trim();
          if (!raw || raw.startsWith("data:") || raw.startsWith("#")) continue;
          try {
            refs.push(new URL(raw, url).href);
          } catch {
            // 非法 URL 忽略
          }
        }
        this.addUrls(refs);
      }
    } finally {
      this._queued.delete(url);
    }
  }

  /** 等待队列排空（停止录制时调用，超时后放弃未完成项）。 */
  async settle(timeoutMs = 10000) {
    const deadline = Date.now() + timeoutMs;
    while ((this._active > 0 || this._queue.length > 0) && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 100));
    }
  }

  /** 抓到的接口条数（用于 popup 如实报告）。 */
  get apiCount() {
    return this.entries.filter((e) => e.resourceType === "xhr" || e.resourceType === "fetch").length;
  }

  /** trace.network 内容；无条目时返回空串（不写该文件）。 */
  buildNetworkNdjson() {
    const lines = [];
    this.entries.forEach((e, i) => {
      const content = {
        mimeType: e.mime || "application/octet-stream",
        size: e.size,
      };
      // ★ 只有真抓到字节才写 _sha1。写一个空的会让渲染端去 zip 里找
      // 一个不存在的条目，然后静默显示空白 —— 那比"没有正文"更糟。
      if (e.sha1) content._sha1 = e.sha1;
      const line = {
        type: "resource-snapshot",
        snapshot: {
          request: { url: e.url, method: e.method || "GET" },
          response: {
            status: e.status || 200,
            statusText: "OK",
            content,
          },
          _monotonicTime: e.startTime ?? this.startTime + i,
          time: e.endTime && e.startTime ? e.endTime - e.startTime : 0,
          // ★ 必须有：traceview 的 is_api 直接看它是否 xhr/fetch
          _resourceType: e.resourceType || resourceType(e.mime, e.url),
        },
      };
      if (e.method && e.method !== "GET") {
        // 后端 _request_body_text 读 postData.text；扩展侧不记录请求体（隐私优先）
        line.snapshot.request.postData = { text: "" };
      }
      lines.push(JSON.stringify(line));
    });
    return lines.length ? lines.join("\n") + "\n" : "";
  }

  /** zip 条目：resources/{sha1}（按 sha1 去重，同内容多 URL 只存一份）。 */
  zipEntries() {
    const seen = new Set();
    const out = [];
    for (const e of this.entries) {
      if (!e.data || !e.sha1) continue;
      if (seen.has(e.sha1)) continue;
      seen.add(e.sha1);
      out.push({ name: `resources/${e.sha1}`, data: e.data });
    }
    return out;
  }
}
