"""MCP 子包：档位矩阵、真协议门面、OAuth。

四个模块各管一件事，互不 import（除 ``server`` 需要 ``tiers`` 判可用性）::

    tiers.py         档位 × 工具矩阵 + 可用性 + 配置偏离告警（纯读，无副作用）
    server.py        TieredMCP：把 _SPECS 注册成真 MCP 工具，两处 gate
    oauth.py         TraceOAuthProvider + /oauth/consent 路由 + build_mcp_app
    consent_html.py  授权页 HTML（服务端渲染，不依赖前端构建）

★ 为什么 ``consent_html`` 单独一个文件：鉴权路径不能因为"前端没 build"就打不开。
把它写成返回 JSON 让前端渲染，等于给登录流程加了一条构建依赖。
"""
