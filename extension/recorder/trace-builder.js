// Trace Adapter：RecorderEvent（content script 发出的领域事件）→ Playwright 兼容 NDJSON 行。
//
// RecorderEvent 契约（content/recorder.js 产出）：
// {
//   kind: "click" | "dblclick" | "fill" | "press" | "goto" | "capture",
//   selector?, candidates?: string[], value?, key?, url?,
//   point?: {x, y},
//   startTime, endTime, wallTime,          // epoch ms
//   frameUrl, viewport: {width, height},
//   beforeSnapshot?: nodeArray,            // [TAG, {attrs}, ...children]
//   afterSnapshot?: nodeArray,
//   afterReusesBefore?: boolean            // DOM 无变化时 after 复用 before
// }
//
// 输出与 traceview/parse/events.py 消费的子集对齐：`before` / `after` 事件 +
// `frame-snapshot`（snapshotName = "<phase>@<callId>" 关联）+ `screencast-frame`。
//
// ★ 三处与 V2 原版的差异，每一处都对应一个实测缺陷：
//
// 1. **快照带 `wallTime`**。缺它 → traceview 的 `captured_at` 恒 NULL
//    （实测三个扩展 trace 分别是 13/15/7 条全 NULL），连带子帧选快照的
//    "时间最近"策略退化成"取最后一条"。
// 2. **`before` 带 `class: "Frame"`**。缺它 → action 的 `class` 列恒空，
//    与 Playwright 官方 trace 不可比。
// 3. **`apiName` 补 `dblclick`**。缺它 → 双击会被记成 `page.dblclick`
//    之外的形态（走 fallback 分支），与单击无法区分。
//
// 刻意**不**做 `pageUrl` 之外的任何推断：扩展看到什么就写什么。

const API_NAMES = {
  click: "page.click",
  dblclick: "page.dblclick",
  fill: "page.fill",
  press: "page.press",
  goto: "page.goto",
  capture: "page.capture",
};

//: 恒定标识。单 tab 录制（见 session.js 的说明），所以这里可以写死；
//: 多 tab 时不同页面会挤进同一帧，坐标与元素会静默错配。
const PAGE_ID = "page@1";
const FRAME_ID = "frame@main";

export class TraceBuilder {
  constructor() {
    this.lines = [];
    this.seq = 0;
    /** screencast 帧：{ name, ts, width, height, data } */
    this.frames = [];
    // 上下文头：parser 忽略未知类型，为未来兼容官方 viewer 预留
    this.lines.push(
      JSON.stringify({
        type: "context-options",
        browserName: "chromium",
        platform: "chrome-extension",
        sdkLanguage: "javascript",
        wallTime: Date.now(),
        options: {},
      }),
    );
  }

  get actionCount() {
    return this.seq;
  }

  get frameCount() {
    return this.frames.length;
  }

  add(ev) {
    const callId = `call@${++this.seq}`;
    const apiName = API_NAMES[ev.kind] || `page.${ev.kind}`;

    const params = {};
    if (ev.kind === "capture") {
      // 无 selector/value/key；仅产生快照对
    } else if (ev.kind === "goto") {
      params.url = ev.url || ev.frameUrl || "";
    } else if (ev.selector) {
      params.selector = ev.selector;
      // 候选 selector 保留在 trace 内（后端当前忽略，供未来 drift 修复使用）
      if (Array.isArray(ev.candidates) && ev.candidates.length > 1) {
        params.selectorCandidates = ev.candidates;
      }
    }
    if (ev.kind === "fill") params.value = ev.value ?? "";
    if (ev.kind === "press") params.key = ev.key || "";

    this.lines.push(
      JSON.stringify({
        type: "before",
        callId,
        apiName,
        // ★ class 必须给：traceview 的 actions.class 直接来自它，缺了就是空串
        class: "Frame",
        method: ev.kind,
        params,
        startTime: ev.startTime,
        wallTime: ev.wallTime || ev.startTime,
        pageId: PAGE_ID,
        frameId: FRAME_ID,
      }),
    );
    if (ev.beforeSnapshot) {
      this._pushSnapshot(callId, "before", ev.beforeSnapshot, ev);
    }

    const after = { type: "after", callId, endTime: ev.endTime || ev.startTime };
    if (ev.point) after.point = ev.point;
    this.lines.push(JSON.stringify(after));

    const afterHtml = ev.afterSnapshot || (ev.afterReusesBefore ? ev.beforeSnapshot : null);
    if (afterHtml) {
      this._pushSnapshot(callId, "after", afterHtml, ev);
    }
    return callId;
  }

  _pushSnapshot(callId, phase, html, ev) {
    const ts = phase === "before" ? ev.startTime : ev.endTime || ev.startTime;
    this.lines.push(
      JSON.stringify({
        type: "frame-snapshot",
        snapshot: {
          callId,
          snapshotName: `${phase}@${callId}`,
          pageId: PAGE_ID,
          frameId: FRAME_ID,
          frameUrl: ev.frameUrl || ev.url || "",
          isMainFrame: true,
          viewport: ev.viewport || null,
          timestamp: ts,
          // ★ wallTime 是 epoch 毫秒。traceview 用 ``snapshot.wallTime / 1000``
          // 填 snapshots.captured_at；缺了它选子帧快照时会退化成"取最后一条"。
          wallTime: ts,
          html,
        },
      }),
    );
  }

  /**
   * 加入一帧真实截图。
   *
   * ★ 这是 `get_screenshot` 对**录制**的 trace 从恒 404 变可用的唯一途径：
   * Playwright 自己录的 screencast 扩展拿不到（那需要 CDP），所以由
   * background 用 `captureVisibleTab` 在动作之后补一张。
   *
   * 行格式与 Playwright 的 `screencast-frame` 一致：`sha1` 字段里放的是
   * **zip 内资源名**（Playwright 也这么干，虽然值不是真 sha1），
   * `timestamp` 与动作时间同基准（都是 epoch ms），否则 `pick_frame`
   * 的最近邻会算错。
   */
  addScreencastFrame({ name, ts, width, height, data }) {
    if (!name || !data || !data.byteLength) return;
    this.frames.push({ name, ts, width, height, data });
    this.lines.push(
      JSON.stringify({
        type: "screencast-frame",
        pageId: PAGE_ID,
        sha1: name,
        width: width || 0,
        height: height || 0,
        timestamp: ts,
      }),
    );
  }

  buildNdjson() {
    return this.lines.join("\n") + "\n";
  }

  /** 截图资源条目（`resources/<name>`，与 screencast-frame 的 sha1 对应）。 */
  frameEntries() {
    return this.frames.map((f) => ({ name: `resources/${f.name}`, data: f.data }));
  }
}
