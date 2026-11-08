// Popup：配置平台地址 → 开始/补采/停止录制。
//
// ★ 与 V2 原版的差异：删掉了项目/页面下拉框与"归档此页"。
// rebuild 没有 project / page / 归档概念，留着它们只会让界面出现
// 一串"点了没反应"的控件。
const $ = (id) => document.getElementById(id);
const DEFAULT_SERVER = "http://127.0.0.1:9411";

init();

async function init() {
  const saved = await chrome.storage.local.get(["server"]);
  $("server").value = saved.server || DEFAULT_SERVER;
  $("server").addEventListener("change", () => {
    chrome.storage.local.set({ server: $("server").value.trim() });
  });
  $("recStart").addEventListener("click", onRecStart);
  $("recCapture").addEventListener("click", onRecCapture);
  $("recStop").addEventListener("click", onRecStop);
  await refreshRecState();
  setInterval(refreshRecState, 1000);
}

function setRecStatus(text, cls) {
  const el = $("recStatus");
  el.textContent = text || "";
  el.className = cls || "";
}

function setResult(lastResult) {
  const el = $("result");
  if (!lastResult?.traceId) {
    el.innerHTML = "";
    return;
  }
  const server = $("server").value.trim().replace(/\/+$/, "");
  const url = `${server}/#/t/${lastResult.traceId}`;
  el.innerHTML = "";
  const a = document.createElement("a");
  a.href = url;
  a.target = "_blank";
  a.rel = "noreferrer";
  a.textContent = `打开 trace #${lastResult.traceId} →`;
  el.appendChild(a);
}

function applyRecState(state) {
  const recording = !!state?.recording;
  const uploading = !!state?.uploading;
  $("recStart").disabled = recording || uploading;
  $("recStop").disabled = !recording;
  $("recCapture").disabled = !recording;
  if (recording) {
    const bits = [`${state.actionCount || 0} 个动作`];
    if (state.frameCount) bits.push(`${state.frameCount} 张截图`);
    if (state.apiCount) bits.push(`${state.apiCount} 条接口`);
    setRecStatus(`录制中… 已捕获 ${bits.join(" · ")}`);
    setResult(null);
  } else if (uploading) {
    setRecStatus("正在打包上传…");
  } else if (state?.lastResult) {
    const r = state.lastResult;
    if (r.ok) {
      const bits = [`${r.actionCount} 个动作`];
      if (r.frameCount) bits.push(`${r.frameCount} 张截图`);
      if (r.apiCount) bits.push(`${r.apiCount} 条接口`);
      if (r.resourceCount) bits.push(`${r.resourceCount} 个资源`);
      setRecStatus(`已导入 trace #${r.traceId}（${bits.join(" · ")}）`, "ok");
      // 截图失败要说出来，不能让"没有图"看起来像"本来就没有"
      if (r.shotFailures) {
        const why = r.shotError ? `（原因：${r.shotError}）` : "";
        setRecStatus(
          `已导入 trace #${r.traceId}（${bits.join(" · ")}）；${r.shotFailures} 次截图失败${why}`,
          "ok",
        );
      }
      setResult(r);
    } else {
      setRecStatus(`导入状态：${r.status}（${r.actionCount} 个动作）`, "err");
      setResult(null);
    }
  }
}

async function refreshRecState() {
  try {
    const state = await chrome.runtime.sendMessage({ type: "REC_STATE" });
    applyRecState(state);
  } catch {
    /* background 重启中，忽略 */
  }
}

/** 校验平台地址：必须是带 host 的 http(s) URL；空值不允许静默回退默认地址。 */
function getValidatedServer() {
  const raw = $("server").value.trim();
  if (!raw) return { error: `请填写平台地址（${DEFAULT_SERVER}）` };
  let u;
  try {
    u = new URL(raw);
  } catch {
    return { error: `平台地址不是合法 URL：${raw}` };
  }
  if (!/^https?:$/.test(u.protocol) || !u.hostname) {
    return { error: "平台地址必须是 http(s):// 开头的地址" };
  }
  return { server: raw.replace(/\/+$/, "") };
}

async function onRecStart() {
  $("recStart").disabled = true;
  setRecStatus("正在启动录制…");
  try {
    const checked = getValidatedServer();
    if (checked.error) throw new Error(checked.error);
    const resp = await chrome.runtime.sendMessage({
      type: "REC_START",
      payload: { server: checked.server },
    });
    if (!resp?.ok) throw new Error(resp?.error || "启动失败");
    setRecStatus("录制中… 在页面上正常操作即可");
  } catch (e) {
    setRecStatus(String(e.message || e), "err");
  }
  await refreshRecState();
}

async function onRecCapture() {
  try {
    const resp = await chrome.runtime.sendMessage({ type: "REC_CAPTURE_NOW" });
    setRecStatus(
      resp?.ok ? "已补采当前页面" : String(resp?.error || "补采失败"),
      resp?.ok ? "ok" : "err",
    );
  } catch (e) {
    setRecStatus(String(e.message || e), "err");
  }
  await refreshRecState();
}

async function onRecStop() {
  $("recStop").disabled = true;
  setRecStatus("正在打包上传，等待导入完成…");
  try {
    const resp = await chrome.runtime.sendMessage({ type: "REC_STOP" });
    if (!resp?.ok) throw new Error(resp?.error || "停止失败");
    // 上传接口是同步的：这里拿到的就是终态
    if (resp.traceId) {
      $("result").innerHTML = "";
      setRecStatus(`已导入 trace #${resp.traceId}`, "ok");
    } else {
      setRecStatus(`导入状态：${resp.status}`, "err");
    }
  } catch (e) {
    setRecStatus(String(e.message || e), "err");
  }
  await refreshRecState();
}
