// Trace 录制 content script（仅主帧注入）。
//
// 职责：捕获用户动作（click/dblclick/fill/press/goto）→ 在动作前后序列化 DOM
// 快照 → 以 RecorderEvent 领域事件发给 background（格式转换由
// recorder/trace-builder.js 负责）。
//
// ★ 与 V2 原版最重要的一处差异：**不再把同源 CSS 内联进快照**。
//
// V2 的 `serializeNode` 把每个 `<link rel=stylesheet>` 整份换成 `<style>`，
// 于是**每一份快照**都带着一份完整 CSS。实测后果：
//
//   ab005b51  单份快照 6.9MB，其中 <style> 占 **92%**（39 个样式表）
//   15 份快照 → 101MB 原始行（zip 18.7MB），read_frame 703ms
//
// 而 rebuild 的渲染期本来就会从 `resources/*.css` 内联样式表（
// api/services_html + parse/resources.read_css_bundle）。同一份样式存一次
// 就够，存 15 次是纯冗余。改完后单份快照约 0.5–0.6MB。
(() => {
  if (window.__traceRecActive) return;
  window.__traceRecActive = true;

  const MAX_NODES = 50000;
  const QUIET_MS = 200; // mutation 静默窗
  const QUIET_MAX_MS = 3000; // DOM 稳定等待上限
  const QUIET_POLL_MS = 50;
  const HEARTBEAT_MS = 20000; // 保活 background service worker
  const PRESS_KEYS = new Set(["Enter", "Tab", "Escape"]);
  const SKIP_TAGS = new Set(["SCRIPT", "NOSCRIPT"]);

  let pendingClick = null; // pointerdown 暂存的 before 快照
  let inflightAction = null; // 等待 DOM 静默的未发送动作
  let fillSession = null; // 输入会话（focusin 开始，blur/下一动作落盘）
  let torndown = false;

  // ---------- DOM 序列化：node-array [TAG, {attrs}, ...children] ----------

  function serializeSnapshot() {
    const t0 = performance.now();
    const counter = { n: 0 };
    const root = document.documentElement
      ? serializeNode(document.documentElement, counter)
      : null;
    const cost = performance.now() - t0;
    if (cost > 100) {
      console.debug(`[trace-rec] snapshot ${counter.n} nodes in ${cost.toFixed(1)}ms`);
    }
    return root;
  }

  function serializeNode(node, counter) {
    if (counter.n > MAX_NODES) return null;
    if (node.nodeType === Node.TEXT_NODE) {
      counter.n++;
      return node.nodeValue || "";
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return null;
    const tag = node.nodeName;
    if (SKIP_TAGS.has(tag)) return null;
    counter.n++;

    // ★ 这里**不再**把 <link rel=stylesheet> 换成 <style>。
    // 原样式表由 collectResourceUrls 收进资源队列，渲染期统一内联。
    const attrs = {};
    for (const a of node.attributes) {
      if (/^on/i.test(a.name)) continue; // 事件处理属性不进快照
      attrs[a.name] = a.value;
    }
    applyLiveState(node, attrs);

    const out = [tag, attrs];
    if (tag === "TEXTAREA") {
      out.push(maskValue(node));
      return out;
    }
    for (let c = node.firstChild; c; c = c.nextSibling) {
      const s = serializeNode(c, counter);
      if (s !== null && s !== "") out.push(s);
    }
    return out;
  }

  // 动态状态（value/checked/selected）写入属性，快照才能还原用户输入后的界面
  function applyLiveState(el, attrs) {
    const tag = el.nodeName;
    if (tag === "INPUT") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (type === "checkbox" || type === "radio") {
        if (el.checked) attrs["checked"] = "";
        else delete attrs["checked"];
      } else {
        attrs["value"] = maskValue(el);
      }
    } else if (tag === "OPTION") {
      if (el.selected) attrs["selected"] = "";
      else delete attrs["selected"];
    }
  }

  function maskValue(el) {
    const type = (el.getAttribute?.("type") || "").toLowerCase();
    if (type === "password") return "***";
    return el.value ?? "";
  }

  function readStylesheetText(linkEl) {
    try {
      const sheet = linkEl.sheet;
      if (!sheet) return null;
      const rules = sheet.cssRules; // 跨域访问抛异常 → 返回 null
      let css = "";
      for (const r of rules) css += r.cssText + "\n";
      return css;
    } catch {
      return null;
    }
  }

  // ---------- 资源 URL 采集 ----------
  //
  // ★ 现在**所有**样式表都要上报（不再只在 CSSOM 读不到时上报）：
  // 既然快照不再内联 CSS，样式表就必须靠资源链路补回来，否则预览无样式。

  const reportedResources = new Set();

  function collectResourceUrls() {
    const urls = new Set();
    const push = (raw) => {
      if (!raw) return;
      try {
        const abs = new URL(raw, location.href).href;
        if (/^https?:/.test(abs)) urls.add(abs);
      } catch {
        // 非法 URL 忽略
      }
    };

    for (const img of document.querySelectorAll("img[src]")) push(img.getAttribute("src"));
    for (const el of document.querySelectorAll("video[poster]")) push(el.getAttribute("poster"));
    for (const source of document.querySelectorAll("img[srcset], source[srcset]")) {
      for (const part of (source.getAttribute("srcset") || "").split(",")) {
        push(part.trim().split(/\s+/)[0]);
      }
    }
    // ★ 全部样式表（同源与跨域都要）—— 快照不再内联，样式只能从这里来
    for (const link of document.querySelectorAll('link[rel~="stylesheet"][href]')) {
      push(link.getAttribute("href"));
    }
    // CSS 内的 url() 引用（背景图/字体）；同源 CSS 才能读到 cssRules
    for (const sheet of document.styleSheets) {
      let rules;
      try {
        rules = sheet.cssRules;
      } catch {
        continue;
      }
      const base = sheet.href || location.href;
      for (const r of rules) {
        const text = r.cssText || "";
        for (const m of text.matchAll(/url\(\s*(['"]?)([^'")]+)\1\s*\)/g)) {
          const raw = m[2].trim();
          if (!raw || raw.startsWith("data:") || raw.startsWith("#")) continue;
          try {
            const abs = new URL(raw, base).href;
            if (/^https?:/.test(abs)) urls.add(abs);
          } catch {
            // 忽略
          }
        }
      }
    }
    return [...urls];
  }

  function reportResources() {
    const fresh = collectResourceUrls().filter((u) => !reportedResources.has(u));
    if (!fresh.length) return;
    for (const u of fresh) reportedResources.add(u);
    try {
      chrome.runtime.sendMessage({ type: "REC_RESOURCES", urls: fresh });
    } catch {
      // 扩展上下文失效，忽略
    }
  }

  // ---------- 网络捕获：透明 hook fetch/XHR，捕获接口**响应体** ----------
  //
  // 已知限制（V2 原版就写在注释里，这里保留并说明为什么仍然保留）：
  // content script 运行在隔离 world，这里 patch 的 window.fetch /
  // XMLHttpRequest.prototype 只影响 content script 自身世界，页面业务代码
  // 发起的 fetch/XHR **不会**经过这些 hook。所以 REC_NETWORK 实际几乎不产生
  // 页面真实流量条目。
  //
  // ★ 接口元数据改由 background 的 webRequest 采集（session.js 里注册），
  // 那条路径能拿到页面真实请求（含 method/status/mime/耗时），只是没有正文。
  // 这里的 hook 保留着"万一能在同 world 命中"的可能性，并做好脱敏兜底。

  const MAX_NETWORK_BYTES = 256 * 1024; // 单响应体上限 256KB
  const NETWORK_MIME_RE = /^(text\/|application\/(json|xml|javascript|x-www-form-urlencoded)|application\/.*\+json)/;
  const NETWORK_SKIP_RE = /(password|passwd|token|secret|authorization|login|signin|auth)(\/|[?&]|$)/i;
  const SENSITIVE_FIELD_RE = /(password|passwd|token|secret|authorization|api[_-]?key|cookie|credential)/i;

  // 响应体可能包含令牌/密钥/PII：JSON 响应按字段名脱敏后再发送，非 JSON 原样截断
  function redactSensitiveBody(bodyText) {
    if (typeof bodyText !== "string" || !bodyText) return bodyText;
    try {
      const obj = JSON.parse(bodyText);
      (function walk(v) {
        if (Array.isArray(v)) {
          for (const item of v) walk(item);
          return;
        }
        if (v && typeof v === "object") {
          for (const k of Object.keys(v)) {
            if (SENSITIVE_FIELD_RE.test(k) && typeof v[k] === "string") {
              v[k] = "***";
            } else {
              walk(v[k]);
            }
          }
        }
      })(obj);
      return JSON.stringify(obj);
    } catch {
      return bodyText;
    }
  }

  function isNetworkCapturable(url, mimeType) {
    if (!url || !/^https?:/.test(url)) return false;
    if (NETWORK_SKIP_RE.test(url)) return false;
    if (!NETWORK_MIME_RE.test(mimeType || "")) return false;
    return true;
  }

  function resolveNetworkUrl(raw) {
    if (!raw) return "";
    try {
      const abs = new URL(raw, location.href).href; // 相对 URL 基于页面基址解析
      return /^https?:/.test(abs) ? abs : "";
    } catch {
      return "";
    }
  }

  function isSensitiveNetworkUrl(url) {
    if (NETWORK_SKIP_RE.test(url)) return true;
    try {
      const u = new URL(url);
      for (const key of u.searchParams.keys()) {
        if (/(password|passwd|token|secret|authorization|api[_-]?key)/i.test(key)) return true;
      }
    } catch {
      // 忽略
    }
    return false;
  }

  function sendNetworkEntry(url, method, status, mimeType, data, startTime, endTime, isXhr) {
    if (torndown || !data || !data.byteLength) return;
    if (data.byteLength > MAX_NETWORK_BYTES) return;
    try {
      chrome.runtime.sendMessage({
        type: "REC_NETWORK",
        entry: {
          url,
          method,
          status,
          mimeType,
          startTime,
          endTime,
          data,
          // 让 _resourceType 正确，否则 traceview 的 is_api 恒 false
          resourceType: isXhr ? "xhr" : "fetch",
        },
      });
    } catch {
      // 扩展上下文失效，忽略
    }
  }

  function hookFetch() {
    const origFetch = window.fetch;
    window.fetch = async (...args) => {
      const startTime = Date.now();
      const input = args[0];
      const init = args[1] || {};
      const res = await origFetch.apply(window, args);
      const endTime = Date.now();
      if (torndown) return res;
      try {
        const rawUrl = typeof input === "string" ? input : input?.url || "";
        const url = resolveNetworkUrl(rawUrl);
        const method = String(init.method || (input && input.method) || "GET").toUpperCase();
        const mimeType = (res.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
        if (!url || !res.ok || !isNetworkCapturable(url, mimeType) || isSensitiveNetworkUrl(url)) return res;
        const buf = new Uint8Array(await res.clone().arrayBuffer());
        const safe = redactSensitiveBody(new TextDecoder().decode(buf));
        sendNetworkEntry(
          url, method, res.status, mimeType,
          new TextEncoder().encode(safe), startTime, endTime, false,
        );
      } catch {
        // 捕获失败不影响页面
      }
      return res;
    };
  }

  function hookXhr() {
    const origOpen = XMLHttpRequest.prototype.open;
    const origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      this.__traceNet = { method: String(method || "GET").toUpperCase(), url: String(url || "") };
      return origOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function (body) {
      const meta = this.__traceNet;
      if (meta && !torndown) {
        meta.startTime = Date.now();
        this.addEventListener("loadend", () => {
          if (torndown || !meta) return;
          const endTime = Date.now();
          const mimeType = String(this.getResponseHeader("content-type") || "").split(";")[0].trim().toLowerCase();
          const url = resolveNetworkUrl(meta.url);
          if (this.status < 200 || this.status >= 300 || !url || !isNetworkCapturable(url, mimeType) || isSensitiveNetworkUrl(url)) return;
          let text = null;
          try {
            text = this.responseType === "json" ? JSON.stringify(this.response) : this.responseText;
          } catch {
            text = null;
          }
          if (text == null) return;
          const safe = redactSensitiveBody(String(text));
          const data = new TextEncoder().encode(safe);
          sendNetworkEntry(url, meta.method, this.status, mimeType, data, meta.startTime, endTime, true);
        });
      }
      return origSend.call(this, body);
    };
  }

  // ---------- selector 生成（主 selector 为纯 CSS，候选含 text= 语法） ----------

  function esc(v) {
    return window.CSS && CSS.escape ? CSS.escape(v) : v.replace(/([^\w-])/g, "\\$1");
  }

  function escAttr(v) {
    return String(v).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  }

  function isUnique(sel) {
    try {
      return document.querySelectorAll(sel).length === 1;
    } catch {
      return false;
    }
  }

  function buildSelector(el) {
    if (!(el instanceof Element)) return { selector: "body", candidates: ["body"] };
    const tag = el.nodeName.toLowerCase();
    const cssCandidates = [];

    const testid = el.getAttribute("data-testid");
    if (testid) cssCandidates.push(`[data-testid="${escAttr(testid)}"]`);
    if (el.id) cssCandidates.push(`#${esc(el.id)}`);
    const aria = el.getAttribute("aria-label");
    if (aria) cssCandidates.push(`${tag}[aria-label="${escAttr(aria)}"]`);
    const name = el.getAttribute("name");
    if (name) cssCandidates.push(`${tag}[name="${escAttr(name)}"]`);
    const placeholder = el.getAttribute("placeholder");
    if (placeholder) cssCandidates.push(`${tag}[placeholder="${escAttr(placeholder)}"]`);

    const unique = cssCandidates.filter(isUnique);
    const fallback = cssPath(el);
    const selector = unique[0] || fallback;

    const candidates = [...new Set([selector, ...unique, ...cssCandidates])];
    // Playwright text 语法仅作为候选，不作主 selector（后端求值走 CSS）
    const text = (el.textContent || "").trim().replace(/\s+/g, " ");
    if ((tag === "button" || tag === "a") && text && text.length <= 30) {
      candidates.push(`text=${text}`);
    }
    return { selector, candidates };
  }

  function cssPath(el) {
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur.nodeName !== "HTML") {
      if (cur.id && isUnique(`#${esc(cur.id)}`)) {
        parts.unshift(`#${esc(cur.id)}`);
        return parts.join(" > ");
      }
      let part = cur.nodeName.toLowerCase();
      const parent = cur.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter(
          (c) => c.nodeName === cur.nodeName,
        );
        if (same.length > 1) part += `:nth-of-type(${same.indexOf(cur) + 1})`;
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(" > ") || "body";
  }

  // ---------- DOM 静默判定：QUIET_MS 无 mutation 或到达 QUIET_MAX_MS 上限 ----------

  function waitDomQuiet(cb) {
    let mutations = 0;
    const start = performance.now();
    let lastMutation = start;
    const mo = new MutationObserver((records) => {
      mutations += records.length;
      lastMutation = performance.now();
    });
    mo.observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      characterData: true,
    });
    const timer = setInterval(() => {
      const now = performance.now();
      if (now - lastMutation >= QUIET_MS || now - start >= QUIET_MAX_MS) {
        clearInterval(timer);
        mo.disconnect();
        requestAnimationFrame(() => requestAnimationFrame(() => cb(mutations)));
      }
    }, QUIET_POLL_MS);
  }

  // ---------- RecorderEvent 发送 ----------

  function sendEvent(ev) {
    ev.frameUrl = ev.frameUrl || location.href;
    ev.viewport = { width: window.innerWidth, height: window.innerHeight };
    ev.wallTime = ev.startTime;
    try {
      chrome.runtime.sendMessage({ type: "REC_EVENT", event: ev });
    } catch {
      // 扩展上下文失效（重载/停止），忽略
    }
  }

  function finishInflight(afterSnapshot, afterReusesBefore) {
    if (!inflightAction) return;
    const ev = inflightAction;
    inflightAction = null;
    ev.endTime = Date.now();
    ev.afterSnapshot = afterSnapshot;
    ev.afterReusesBefore = !!afterReusesBefore;
    sendEvent(ev);
    reportResources(); // 动作后 DOM 已稳定，增量上报新出现的资源
  }

  // ---------- 动作捕获（capture 阶段，早于页面 handler） ----------

  function onPointerDown(e) {
    if (!e.isTrusted || torndown) return;
    flushFill();
    finishInflight(serializeSnapshot(), false); // 上一个动作还没稳定就点了下一个：立即落盘
    pendingClick = {
      beforeSnapshot: serializeSnapshot(),
      frameUrl: location.href,
      point: { x: e.clientX, y: e.clientY },
      startTime: Date.now(),
      target: e.target instanceof Element ? e.target : null,
    };
  }

  function onClick(e) {
    if (!e.isTrusted || torndown || !pendingClick) return;
    const p = pendingClick;
    pendingClick = null;
    const target = p.target || (e.target instanceof Element ? e.target : null);
    if (!target) return;
    const sel = buildSelector(target);
    const action = {
      // e.detail >= 2 是双击的第二次及以后；单击恒为 1。
      kind: e.detail >= 2 ? "dblclick" : "click",
      selector: sel.selector,
      candidates: sel.candidates,
      point: p.point,
      startTime: p.startTime,
      frameUrl: p.frameUrl,
      beforeSnapshot: p.beforeSnapshot,
    };
    inflightAction = action;
    waitDomQuiet((mutations) => {
      // 静默窗结束前用户已触发新动作：这个回调作废，交给新动作的静默回调
      if (inflightAction !== action) return;
      if (mutations > 0) finishInflight(serializeSnapshot(), false);
      else finishInflight(null, true);
    });
  }

  // ---------- 输入会话：focusin 记 before，blur/下一动作时合并为一个 fill ----------

  function isEditable(el) {
    if (!(el instanceof Element)) return false;
    const tag = el.nodeName;
    if (tag === "TEXTAREA" || tag === "SELECT") return true;
    if (tag !== "INPUT") return el.isContentEditable;
    const type = (el.getAttribute("type") || "text").toLowerCase();
    return !["checkbox", "radio", "button", "submit", "reset", "file", "image"].includes(type);
  }

  function onFocusIn(e) {
    if (!e.isTrusted || torndown || !isEditable(e.target)) return;
    flushFill();
    fillSession = {
      el: e.target,
      beforeSnapshot: serializeSnapshot(),
      frameUrl: location.href,
      sel: buildSelector(e.target),
      startTime: null,
    };
  }

  function onInput(e) {
    if (!e.isTrusted || torndown || !isEditable(e.target)) return;
    if (!fillSession || fillSession.el !== e.target) {
      fillSession = {
        el: e.target,
        beforeSnapshot: serializeSnapshot(),
        frameUrl: location.href,
        sel: buildSelector(e.target),
        startTime: null,
      };
    }
    if (fillSession.startTime == null) fillSession.startTime = Date.now();
  }

  function onFocusOut(e) {
    if (!e.isTrusted || torndown) return;
    if (fillSession && fillSession.el === e.target) flushFill();
  }

  function flushFill() {
    if (!fillSession) return;
    const s = fillSession;
    fillSession = null;
    if (s.startTime == null) return; // 聚焦但未输入，丢弃
    const el = s.el;
    const value = el.isContentEditable && el.nodeName !== "INPUT" && el.nodeName !== "TEXTAREA"
      ? (el.textContent || "")
      : maskValue(el);
    sendEvent({
      kind: "fill",
      selector: s.sel.selector,
      candidates: s.sel.candidates,
      value,
      startTime: s.startTime,
      endTime: Date.now(),
      frameUrl: s.frameUrl,
      beforeSnapshot: s.beforeSnapshot,
      afterSnapshot: serializeSnapshot(),
      afterReusesBefore: false,
    });
  }

  // ---------- press（Enter/Tab/Escape） ----------

  function onKeyDown(e) {
    if (!e.isTrusted || torndown || !PRESS_KEYS.has(e.key)) return;
    flushFill();
    finishInflight(serializeSnapshot(), false);
    const sel = buildSelector(e.target instanceof Element ? e.target : document.body);
    const action = {
      kind: "press",
      key: e.key,
      selector: sel.selector,
      candidates: sel.candidates,
      startTime: Date.now(),
      frameUrl: location.href,
      beforeSnapshot: serializeSnapshot(),
    };
    inflightAction = action;
    waitDomQuiet((mutations) => {
      // 静默窗结束前用户已触发新动作：这个回调作废，交给新动作的静默回调
      if (inflightAction !== action) return;
      if (mutations > 0) finishInflight(serializeSnapshot(), false);
      else finishInflight(null, true);
    });
  }

  // ---------- 导航兜底 + goto 基线快照 ----------

  function onPageHide() {
    if (torndown) return;
    flushFill();
    finishInflight(null, false); // after 快照允许缺失，parser 容忍
  }

  function sendGoto() {
    if (torndown) return;
    const now = Date.now();
    sendEvent({
      kind: "goto",
      url: location.href,
      startTime: now,
      endTime: now,
      afterSnapshot: serializeSnapshot(),
    });
    reportResources(); // 页面基线资源
  }

  // ---------- 生命周期 ----------

  // 网络捕获 hook 须在页面业务 fetch/XHR 前就位（透明代理，不影响原调用）
  hookFetch();
  hookXhr();

  const listeners = [
    ["pointerdown", onPointerDown],
    ["click", onClick],
    ["focusin", onFocusIn],
    ["input", onInput],
    ["focusout", onFocusOut],
    ["keydown", onKeyDown],
  ];
  for (const [type, fn] of listeners) {
    document.addEventListener(type, fn, true);
  }
  window.addEventListener("pagehide", onPageHide, true);

  const heartbeat = setInterval(() => {
    try {
      chrome.runtime.sendMessage({ type: "REC_HEARTBEAT" });
    } catch {
      clearInterval(heartbeat);
    }
  }, HEARTBEAT_MS);

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === "REC_CAPTURE_NOW") {
      if (torndown) {
        sendResponse({ ok: false, error: "已停止" });
        return false;
      }
      flushFill();
      finishInflight(null, false);
      const now = Date.now();
      sendEvent({
        kind: "capture",
        startTime: now,
        endTime: now,
        afterSnapshot: serializeSnapshot(),
      });
      sendResponse({ ok: true });
      return false;
    }
    if (msg?.type !== "REC_TEARDOWN") return false;
    torndown = true;
    flushFill();
    finishInflight(null, false);
    for (const [type, fn] of listeners) {
      document.removeEventListener(type, fn, true);
    }
    window.removeEventListener("pagehide", onPageHide, true);
    clearInterval(heartbeat);
    window.__traceRecActive = false;
    sendResponse({ ok: true });
    return false;
  });

  // 注入即录制一条 page.goto 作为该页面的基线快照
  if (document.readyState === "complete") {
    sendGoto();
  } else {
    window.addEventListener("load", sendGoto, { once: true });
  }
})();
