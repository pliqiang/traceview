"""授权页 HTML —— 服务端渲染，零外部依赖、零前端构建。

★ 为什么不用 React 渲染这一页：鉴权路径不能因为"前端没 build / dist 没同步"
就打不开。这是登录流程的通用教训——把登录页做成 SPA 路由，等于给
"能不能登录"额外加了一条构建依赖。

视觉沿用 ``styles.css`` 的暗色 oklch 色值（复制常量而不是引用文件：
这一页要在没有前端产物时也能独立工作）。刻意不引入任何外部字体/CDN——
本产品可能跑在内网。
"""
from __future__ import annotations

import html


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


_CSS = """
:root {
  --bg: oklch(0.2 0.012 195);
  --card: oklch(0.24 0.013 195);
  --raised: oklch(0.28 0.014 195);
  --fg: oklch(0.95 0.008 195);
  --muted: oklch(0.7 0.015 195);
  --faint: oklch(0.6 0.015 195);
  --border: oklch(0.32 0.014 195);
  --primary: oklch(0.78 0.13 210);
  --primary-fg: oklch(0.17 0.03 210);
  --danger: oklch(0.68 0.19 25);
  --success: oklch(0.72 0.16 160);
  color-scheme: dark;
}
* { border-color: var(--border); box-sizing: border-box; }
body {
  margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
  background: var(--bg); color: var(--fg);
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC",
    "Microsoft YaHei", "Noto Sans SC", sans-serif;
  font-size: 14px; line-height: 1.5; font-variant-numeric: tabular-nums;
}
.card {
  width: 100%; max-width: 560px; background: var(--card);
  border: 1px solid var(--border); border-radius: 12px; overflow: hidden;
}
.head { padding: 18px 20px; border-bottom: 1px solid var(--border); }
.brand { font-size: 11px; letter-spacing: .14em; text-transform: uppercase; color: var(--faint); }
h1 { margin: 6px 0 0; font-size: 17px; letter-spacing: -.01em; }
.sub { margin: 6px 0 0; font-size: 12px; color: var(--muted); }
.body { padding: 18px 20px; }
.tiers { display: flex; flex-direction: column; gap: 8px; }
.tier {
  display: flex; gap: 10px; align-items: flex-start; padding: 12px 14px;
  border: 1px solid var(--border); border-radius: 9px; cursor: pointer;
  transition: background .12s, border-color .12s;
}
.tier:hover { background: var(--raised); }
.tier:has(input:checked) { border-color: var(--primary); background: var(--raised); }
.tier .meta { flex: 1; min-width: 0; }
/* ★ 四个 span 必须各自成行：它们默认是 inline，会挤成
   「只读 · 最精简只解决……2 个工具 · list_steps、get_view」一整行。 */
.tier .name, .tier .blurb, .tier .count, .tier .why { display: block; }
.tier .name { font-weight: 600; font-size: 13px; }
.tier .blurb { color: var(--muted); font-size: 12px; margin-top: 2px; }
.tier .count { color: var(--faint); font-size: 11px; margin-top: 4px; font-family: ui-monospace, Consolas, monospace; }
.tier input { margin-top: 3px; accent-color: var(--primary); }
.tier.disabled { opacity: .45; cursor: not-allowed; }
.tier .why { color: var(--danger); font-size: 11px; margin-top: 4px; }
.actions { display: flex; gap: 8px; margin-top: 18px; }
button { font: inherit; border-radius: 8px; padding: 8px 16px; cursor: pointer; border: 1px solid var(--border); }
.primary { background: var(--primary); color: var(--primary-fg); border-color: transparent; font-weight: 600; }
.ghost { background: transparent; color: var(--muted); }
.ghost:hover { background: var(--raised); color: var(--fg); }
.foot { padding: 12px 20px; border-top: 1px solid var(--border); color: var(--faint); font-size: 11px; }
.mono { font-family: ui-monospace, "Cascadia Code", Consolas, monospace; }
.err h1 { color: var(--danger); }
"""


def _page(title: str, body: str, *, extra_class: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<style>{_CSS}</style>
</head>
<body><div class="card {extra_class}">{body}</div></body></html>"""


def render_consent(
    *,
    pending_id: str,
    client_name: str,
    tiers: list[dict],
    tool_matrix: list[dict],
    candidates: set[str],
    registered_scope: set[str],
) -> str:
    """选档页。

    ``candidates`` = 客户端这次请求的 scope ∩ 已启用档位。
    ``registered_scope`` 只用来解释"为什么某一档不可选"，不参与判定。
    """
    rows: list[str] = []
    default_checked = True
    for tier in tiers:  # 已按 sort_order 升序，最低档在最前
        available = tier["scope"] in candidates
        tools = [r for r in tool_matrix if r["available_in"].get(tier["tier_id"])]
        names = "、".join(r["name"] for r in tools) or "（无）"
        checked = "checked" if available and default_checked else ""
        if available:
            default_checked = False
        reason = ""
        if not available:
            if registered_scope and tier["scope"] not in registered_scope:
                reason = "客户端注册时未声明这个 scope"
            else:
                reason = "客户端这次没有请求这个档位"
        rows.append(
            f"""<label class="tier{'' if available else ' disabled'}">
  <input type="radio" name="tier" value="{esc(tier['tier_id'])}"
         {'disabled' if not available else ''} {checked}>
  <span class="meta">
    <span class="name">{esc(tier['label'])}</span>
    <span class="blurb">{esc(tier['blurb'])}</span>
    <span class="count">{len(tools)} 个工具 · {esc(names)}</span>
    {f'<span class="why">{esc(reason)}</span>' if reason else ''}
  </span>
</label>"""
        )

    body = f"""
<div class="head">
  <div class="brand">traceview</div>
  <h1>授权 <span class="mono">{esc(client_name)}</span> 访问</h1>
  <p class="sub">选择要授予的档位。档位决定这个客户端能看到哪些工具，之后可在 traceview 里查看。</p>
</div>
<form class="body" method="post" action="/oauth/consent">
  <input type="hidden" name="id" value="{esc(pending_id)}">
  <div class="tiers">{''.join(rows)}</div>
  <div class="actions">
    <button class="primary" type="submit" name="action" value="grant">授权</button>
    <button class="ghost" type="submit" name="action" value="deny">拒绝</button>
  </div>
</form>
<div class="foot">
  凭据只发给本机的 traceview。授予后客户端持有的是可撤销的 token，
  不是你的任何账号密码。
</div>"""
    return _page("授权 traceview 访问", body)


def render_error(title: str, message: str) -> str:
    body = f"""
<div class="head err"><div class="brand">traceview</div><h1>{esc(title)}</h1></div>
<div class="body"><p class="sub" style="margin:0">{esc(message)}</p></div>
<div class="foot">没有授予任何权限。</div>"""
    return _page(title, body, extra_class="err")


__all__ = ["render_consent", "render_error", "esc"]
