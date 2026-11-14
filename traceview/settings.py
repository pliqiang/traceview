"""traceview 配置。

每一项都必须是**代码里真的会读的东西**——不预置用不上的开关，
因为每个配置项都是一处必须维护的分支。当前 13 项：

- 前 5 项是解析/存储的容量参数（含 ``data_root``）；
- 中间 3 项只服务 MCP 端点（``mcp_public_url`` / ``mcp_oauth_enabled`` / ``mcp_default_token``）；
- 接着 3 项是上传路径的资源边界与 AI 总开关（``max_trace_bytes`` / ``import_root`` /
  ``ai_provider``）；
- 最后 2 项是 AI 定位的黑名单追加项（``ai_selector_*_blacklist``，§8.3，
  由 ``view/selector_blacklist.load_patterns`` 读取）。

★ ``mcp_public_url`` 不是"可选优化"：OAuth 的 ``issuer`` 必须是**客户端能访问到
的绝对 URL**，而服务自己不知道别人用什么地址连它。SDK 只接受 https 或回环地址，
所以 LAN 部署必须填自己的 https 反代地址，否则启动时降级（见 app.py）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _resolve_root() -> Path:
    """数据根目录。

    默认放在 **rebuild/traceview_data/**：重构产物与旧系统完全隔离，
    两套数据互不覆盖。与旧系统共享 ``TRACE_DATA_ROOT`` 环境变量约定，
    便于显式指定到别处。
    """
    raw = os.environ.get("TRACE_DATA_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser()
    # settings.py → traceview → rebuild → rebuild/traceview_data
    return Path(__file__).resolve().parent.parent / "traceview_data"


@dataclass(frozen=True)
class Settings:
    data_root: Path
    #: 大快照阈值。达到该字节数的快照单独 gzip 存储，其余进未压缩 jsonl。
    #: 依据：实测 ab005b51 的 trace.trace 是 106MB（15 个 ~7MB 全量树），
    #: 未压缩落盘 = zip 的 6.43x；gzip 后降到 2.00x。而小快照（median 62KB）
    #: 走未压缩保 0.27ms 随机读。64KB 能正好把这两类分开。
    big_snapshot_threshold: int
    #: 帧解析结果 LRU 的字节预算。单个 4.8MB 帧解析成 list 后内存约 2-3x。
    frame_cache_bytes: int
    #: 单 trace 未解析 zip 的句柄上限（资源/网络按需读）。
    zip_handle_cache: int
    #: 单行/单快照的硬上限，超出记 warning 并跳过（zip bomb 防线）。
    max_line_bytes: int
    #: MCP 端点对外的绝对地址（OAuth issuer 前缀，不带 ``/mcp``）。
    #: 必须是 https 或回环地址，否则 SDK 会拒绝构建授权服务器。
    mcp_public_url: str
    #: 是否给 ``/mcp`` 启用 OAuth。``false`` = 无鉴权直连（逃生舱：
    #: 第三方客户端与 SDK 版本不兼容时仍能用，风险是"本机谁都能调"）。
    mcp_oauth_enabled: bool
    #: 默认 token（无 OAuth 也能直接调 MCP 的身份）。空串 = 不签发。
    mcp_default_token: str
    #: 单个 trace.zip 的字节上限。上传接口有两条**不受 multipart 框架保护**的
    #: 路径（按服务器本地路径导入、按 URL 下载），少了它就是一个 DoS 入口。
    max_trace_bytes: int
    #: 允许"按服务器本地路径导入"的目录白名单。空 = **禁用该功能**。
    #: 不做成"任意路径"：那等于给 API 一个任意文件读取探针（错误信息会漏出
    #: 路径是否存在）。CI 场景由运维显式指定一个目录即可。
    import_root: str
    #: AI 定位能力的总开关（§12.1 / D3）。设为 ``"none"`` 时 ``/api/ai/*``
    #: 一律 503 + 可执行原因，用于"这台机器不该有 AI 能力"的部署。
    #: 其余配置（协议 / base_url / model / key）在 DB 的 ``ai_providers`` 表，
    #: 改库即生效，不进这里。空串 = 用 DB 配置。
    ai_provider: str = ""
    #: 追加到默认黑名单的**构建哈希属性名**正则（JSON 数组字符串，§8.3）。
    #: ★ 是**追加**不是替换：替换等于让一次配置失误把黑名单整个关掉，而
    #: "黑名单失效"是静默的 —— AI 会开开心心地产出 ``data-v-*`` 定位。
    #: 非法 JSON 不崩，退回只用默认（见 ``view/selector_blacklist.load_patterns``）。
    ai_selector_attr_blacklist: str = ""
    #: 同上，针对构建哈希**类名**正则（``css-*`` / ``sc-*`` / 含长哈希）。
    ai_selector_class_blacklist: str = ""

    @property
    def mcp_endpoint(self) -> str:
        return f"{self.mcp_public_url.rstrip('/')}/mcp"


_SETTINGS: Settings | None = None


def get_settings() -> Settings:
    global _SETTINGS
    if _SETTINGS is None:
        public = _env("TRACEVIEW_MCP_URL", "http://127.0.0.1:9411").rstrip("/")
        _SETTINGS = Settings(
            data_root=_resolve_root(),
            big_snapshot_threshold=_env_int("TRACEVIEW_BIG_SNAPSHOT_KB", 64) * 1024,
            frame_cache_bytes=_env_int("TRACEVIEW_FRAME_CACHE_MB", 256) * 1024 * 1024,
            zip_handle_cache=_env_int("TRACEVIEW_ZIP_HANDLES", 8),
            max_line_bytes=_env_int("TRACEVIEW_MAX_LINE_MB", 64) * 1024 * 1024,
            mcp_public_url=public,
            mcp_oauth_enabled=_env_bool("TRACEVIEW_MCP_OAUTH", True),
            # 默认 token 只在本机调试/自动化里用，所以默认值就是**空**：
            # 不写环境变量就没有这个身份，凭据不会凭空存在。
            mcp_default_token=_env("TRACEVIEW_MCP_DEFAULT_TOKEN", ""),
            max_trace_bytes=_env_int("TRACEVIEW_MAX_TRACE_MB", 512) * 1024 * 1024,
            import_root=_env("TRACEVIEW_IMPORT_ROOT", ""),
            ai_provider=_env("TRACEVIEW_AI_PROVIDER", ""),
            # 空串 = 只用默认黑名单（不设就不追加任何东西）
            ai_selector_attr_blacklist=_env("TRACEVIEW_AI_SELECTOR_ATTR_BLACKLIST", ""),
            ai_selector_class_blacklist=_env("TRACEVIEW_AI_SELECTOR_CLASS_BLACKLIST", ""),
        )
    return _SETTINGS


def reset_settings() -> None:
    """仅供测试：让下一次 get_settings() 重新读环境变量。"""
    global _SETTINGS
    _SETTINGS = None
