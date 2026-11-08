"""真实扩展的端到端验收：加载 `rebuild/extension` → 录一段页面 → 查导入结果。

这不是单元测试（要真浏览器、真后端），所以是脚本不是 pytest 用例。
用法（在 `rebuild/` 下，后端需已在 9411 运行）::

    python tests/extension_e2e.py

它回答的是**单元测不出来**的那个问题：扩展在真 Chrome 里启动、注入、
`captureVisibleTab` 真的出图、`webRequest` 真的收到接口、zip 真的能传进去。

## 为什么要专门处理「窗口与焦点」

扩展有三条真实约束，自动化环境必须显式满足它们（这不是绕过校验，
而是复现真实用户操作时的前提）：

1. `tabs.query({active:true, currentWindow:true})` 找**当前窗口的活动标签页**。
   真实用户点扩展图标时 popup 是**弹出层**，不占标签页位，所以目标页仍是
   活动页。Playwright 打开的 popup 是一个真正的标签页，会抢占 active ——
   于是扩展拿到 `chrome-extension://` 地址并正确拒绝。
   → 解法：popup 放在**独立窗口**，目标页留在自己的窗口保持 active。

2. `captureVisibleTab(windowId)` 只能截该窗口的**活动**标签页，
   且 Chrome 限制 2 次/秒。
   → 解法：目标页自始至终是它所在窗口的唯一标签页。

3. service worker 调 `chrome.runtime.sendMessage` **发给自己收不到回调**
   （`onMessage` 不回发给发送方），所以必须从别的上下文（popup）发。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve()
REBUILD = HERE.parents[1]
EXT = REBUILD / "extension"
BASE = "http://127.0.0.1:9411"

PAGE_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>e2e</title>
<style>body{font:16px sans-serif;padding:24px}
       #out{margin-top:12px;color:#060}
       nav a{margin-right:14px;color:#0645ad}</style></head>
<body>
  <h1>录制验收页</h1>
  <nav><a href="#quickstart">快速开始</a><a href="#install">安装</a><a href="#config">配置</a></nav>
  <p><button id="go">点击我</button></p>
  <p><input id="q" placeholder="输入点什么"></p>
  <div id="out"></div>
  <script>
    document.getElementById('go').addEventListener('click', async () => {
      document.getElementById('out').textContent = '已点击';
      try { await fetch('/api/echo', {method:'POST'}); } catch (e) {}
    });
  </script>
</body></html>"""


def api(path: str, method: str = "GET"):
    req = urllib.request.Request(f"{BASE}{path}", method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def _start_static_site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = PAGE_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _send(popup, msg_type: str, payload=None):
    """从 popup 上下文给 background 发消息并等回调。"""
    return popup.evaluate(
        """([t, p]) => new Promise((resolve) => {
            chrome.runtime.sendMessage({type: t, payload: p}, (r) => resolve(r ?? null));
        })""",
        [msg_type, payload],
    )


def main() -> int:
    from playwright.sync_api import sync_playwright

    if not (EXT / "manifest.json").is_file():
        print(f"❌ 扩展目录不存在：{EXT}")
        return 1
    try:
        api("/api/health")
    except Exception as e:
        print(f"❌ 后端未启动（{BASE}）：{e}")
        return 1

    site = _start_static_site()
    site_url = f"http://127.0.0.1:{site.server_port}/index.html"
    print(f"测试页面：{site_url}")

    before = api("/api/traces?page=1&page_size=200")["total"]
    print(f"导入前 trace 数：{before}")

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(REBUILD / "_ext_profile"),
            headless=False,   # MV3 扩展在无头模式不加载
            args=[
                f"--disable-extensions-except={EXT}",
                f"--load-extension={EXT}",
            ],
        )
        try:
            # ---- 目标页（它所在的窗口只有它一个标签页）----
            page = ctx.new_page()
            page.goto(site_url)
            page.wait_for_timeout(800)

            sw = None
            for _ in range(60):
                if ctx.service_workers:
                    sw = ctx.service_workers[0]
                    break
                time.sleep(0.25)
            if sw is None:
                print("❌ 扩展 service worker 未启动 —— 扩展没被加载")
                return 1
            ext_id = sw.url.split("/")[2]
            print(f"✅ 扩展已加载：{ext_id}")

            # ---- popup 放到**独立窗口**，不抢目标页的 active ----
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{ext_id}/popup.html")
            popup.wait_for_timeout(300)
            popup.evaluate("""() => new Promise((r) => {
                chrome.windows.getCurrent((w) => {
                  chrome.windows.create({url: chrome.runtime.getURL('popup.html'),
                    focused: false}, () => r(true));
                });
            })""")
            popup.wait_for_timeout(600)
            # 用新窗口里的那个 popup 发消息
            popups = [pg for pg in ctx.pages if pg.url.endswith("/popup.html")]
            sender = popups[-1]
            sender.wait_for_timeout(400)
            print(f"popup 数量：{len(popups)}（用最后一个发送消息）")

            # ---- 启动录制 ----
            page.bring_to_front()
            page.wait_for_timeout(500)
            start = _send(sender, "REC_START", {"server": BASE})
            print(f"REC_START → {start}")
            if not start or not start.get("ok"):
                print("❌ 启动录制失败")
                return 1

            # ---- 操作页面 ----
            #
            # ★ 每次 `bring_to_front()` 都会引发一次焦点切换，而截图是
            # 节流 600ms 的异步操作 —— 频繁切前台的直接后果是"每次截图
            # 都在目标页不是活动页的瞬间发生"，于是全部被丢弃。
            # 真实用户不会在操作间隙反复切窗口，所以这里**只在开始时**
            # 切一次，之后连续操作。
            page.bring_to_front()
            page.wait_for_timeout(500)
            page.click("#go")
            page.wait_for_timeout(1200)
            page.fill("#q", "hello")
            page.wait_for_timeout(900)
            page.press("#q", "Enter")
            # 等最后一张截图落地（节流 + 上传编码，给足余量）
            page.wait_for_timeout(2000)

            state = _send(sender, "REC_STATE")
            print(f"录制中状态：{state}")

            stop = _send(sender, "REC_STOP")
            print(f"REC_STOP → {stop}")
            if not stop or not stop.get("ok"):
                print("❌ 停止/上传失败")
                return 1

            trace_id = stop.get("traceId")
            after = api("/api/traces?page=1&page_size=200")["total"]
            print(f"\n导入后 trace 数：{after}（+{after - before}）")
            print(
                f"动作 {stop.get('actionCount')} · 截图 {stop.get('frameCount')} · "
                f"接口 {stop.get('apiCount')} · 资源 {stop.get('resourceCount')} · "
                f"截图失败 {stop.get('shotFailures')} · 跳过 {stop.get('skippedShots') or 0}"
            )
            if stop.get("shotFailures"):
                print(f"   截图失败原因：{stop.get('shotError') or '（未记录）'}")

            # ---- 逐项核实后端真的读出来了 ----
            ok = True
            if after <= before:
                print("❌ 列表里没有新 trace")
                ok = False
            if not trace_id:
                return 1

            actions = api(f"/api/traces/{trace_id}/actions?include_noise=true")
            items = actions["items"]
            print(f"\n解析出 {len(items)} 个动作：")
            for it in items[:10]:
                print(
                    f"   #{it['seq_no']:>2} {it['method']:<8} "
                    f"cls={it['class'] or '-':<6} "
                    f"sel={(it['selector'] or '-')[:30]:<30} "
                    f"point={(it['point_x'], it['point_y'])} "
                    f"key={it.get('input_value') or '-'}"
                )
            if not any(i["class"] == "Frame" for i in items):
                print("   ❌ class 全空 —— before.class 没生效")
                ok = False
            if not any(i["point_x"] is not None for i in items):
                print("   ❌ 没有任何坐标 —— after.point 没生效")
                ok = False

            # 截图
            first = next((i for i in items if i["method"] in ("click", "fill")), None)
            if first:
                url = (
                    f"/api/traces/{trace_id}/screenshot"
                    f"?action_key={first['action_key']}&phase=after&meta=true"
                )
                try:
                    meta = api(url)
                    print(
                        f"\n✅ 截图可用：{meta['mime']} {meta['width']}x{meta['height']} "
                        f"{meta['bytes']}B delta={meta['delta_ms']}ms（共 {meta['total_frames']} 帧）"
                    )
                    # 真的把字节取下来，确认不是只有一个 meta
                    with urllib.request.urlopen(f"{BASE}{url.replace('&meta=true', '')}", timeout=30) as r:
                        blob = r.read()
                    print(f"   实际取到 {len(blob)} 字节，头部 {blob[:3].hex()}")
                    if len(blob) < 100:
                        print("   ❌ 图片字节过小")
                        ok = False
                except Exception as e:
                    print(f"\n❌ 截图不可用：{e}")
                    ok = False

            # 接口
            net = api(f"/api/traces/{trace_id}/network")
            print(f"\n网络：{net['total']} 条，其中接口 {net['summary']['api_count']} 条")
            for it in net["items"][:6]:
                print(
                    f"   {it['method']:<5} {it['status']} {it['resource_type']:<11} "
                    f"{(it['route'] or '')[:44]}"
                )
            if net["summary"]["api_count"] == 0:
                print("   ⚠️ 没有识别出接口（_resourceType 可能不对）")

            return 0 if ok else 1
        finally:
            ctx.close()


if __name__ == "__main__":
    raise SystemExit(main())
