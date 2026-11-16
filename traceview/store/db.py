"""SQLite 连接与 schema。

拆出本文件的原因：``index_db.py`` 只应关心"查什么"，而连接管理
（thread-local + WAL + PRAGMA）是另一件事。两者混在一起会让
"加一张表"和"改连接参数"变成同一个文件的改动。

**WAL + busy_timeout**：本项目读写比例悬殊（导入一次写，之后全是读），
WAL 让读不阻塞写；``busy_timeout=5000`` 给导入线程与 API 线程竞争兜底。
"""
from __future__ import annotations

import sqlite3
import threading

from traceview.store import layout

# ---------------------------------------------------------------------------
# Schema（6 张 trace 表 + 3 张 MCP 档位表 + 4 张 OAuth 表 + 1 张调用台账）
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS traces (
    trace_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_key      TEXT NOT NULL UNIQUE,
    original_name  TEXT NOT NULL,
    status         TEXT NOT NULL CHECK(status IN ('ready','failed')),
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    action_count   INTEGER NOT NULL DEFAULT 0,
    snapshot_count INTEGER NOT NULL DEFAULT 0,
    warning_count  INTEGER NOT NULL DEFAULT 0,
    frame_count    INTEGER NOT NULL DEFAULT 0,
    parser_version TEXT NOT NULL DEFAULT '',
    error          TEXT
);

CREATE TABLE IF NOT EXISTS actions (
    trace_id    INTEGER NOT NULL,
    seq_no      INTEGER NOT NULL,
    action_key  TEXT NOT NULL,
    call_id     TEXT NOT NULL,
    class       TEXT NOT NULL DEFAULT '',
    method      TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    frame_id    TEXT NOT NULL DEFAULT '',
    page_url    TEXT NOT NULL DEFAULT '',
    selector    TEXT NOT NULL DEFAULT '',
    point_x     REAL,
    point_y     REAL,
    start_ms    REAL,
    end_ms      REAL,
    duration_ms REAL,
    error       TEXT,
    input_value TEXT,
    noise       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (trace_id, seq_no)
);
-- /context/{action_key} 与标注回写都按 key 查；没有它 EXPLAIN 是全表 SCAN
CREATE UNIQUE INDEX IF NOT EXISTS ix_actions_key ON actions(trace_id, action_key);

CREATE TABLE IF NOT EXISTS snapshots (
    trace_id      INTEGER NOT NULL,
    frame_id      TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    phase         TEXT NOT NULL DEFAULT '',
    call_id       TEXT NOT NULL DEFAULT '',
    is_main_frame INTEGER NOT NULL DEFAULT 0,
    storage_kind  TEXT NOT NULL CHECK(storage_kind IN ('line','gzip')),
    byte_offset   INTEGER NOT NULL DEFAULT 0,
    byte_len      INTEGER NOT NULL DEFAULT 0,
    captured_at   REAL,
    PRIMARY KEY (trace_id, frame_id, seq)
);
-- 跨帧选子帧快照时按 (call_id, phase) 查；不建索引就是每帧一次全扫
CREATE INDEX IF NOT EXISTS ix_snapshots_call ON snapshots(trace_id, call_id, phase);
CREATE INDEX IF NOT EXISTS ix_snapshots_phase ON snapshots(trace_id, frame_id, phase);

CREATE TABLE IF NOT EXISTS events (
    trace_id INTEGER NOT NULL,
    seq      INTEGER NOT NULL,
    kind     TEXT NOT NULL CHECK(kind IN ('console','dialog','log')),
    call_id  TEXT NOT NULL DEFAULT '',
    time     REAL,
    level    TEXT NOT NULL DEFAULT '',
    message  TEXT NOT NULL DEFAULT '',
    detail   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_events_call ON events(trace_id, call_id);
CREATE INDEX IF NOT EXISTS ix_events_kind ON events(trace_id, kind);

CREATE TABLE IF NOT EXISTS frames (
    trace_id        INTEGER NOT NULL,
    frame_id        TEXT NOT NULL,
    is_main         INTEGER NOT NULL DEFAULT 0,
    page_id         TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    parent_frame_id TEXT,
    PRIMARY KEY (trace_id, frame_id)
);

-- ---------------------------------------------------------------------------
-- MCP 档位注册表（数据，不是代码常量）
-- ---------------------------------------------------------------------------
-- 为什么落库：档位/工具归属是**会变的策略**。写成 Python 常量的话，
-- 改一次权限要改代码 + 重启，而这类改动本来就该由运维在数据层完成。
-- 代码只提供"首次初始化"的默认值（见 store/mcp_registry.seed_defaults）。
CREATE TABLE IF NOT EXISTS mcp_tiers (
    tier_id    TEXT PRIMARY KEY,
    label      TEXT NOT NULL,
    scope      TEXT NOT NULL UNIQUE,
    blurb      TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1
);

-- 工具 → **最低**档位。档位是阶梯（高档 scope ⊇ 低档），所以一格就够；
-- 可用性由 scope 蕴含推出，不需要 (工具 × 档位) 的笛卡尔积。
CREATE TABLE IF NOT EXISTS mcp_tool_tiers (
    tool_name  TEXT PRIMARY KEY,
    tier_id    TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 工具档位**追加式迁移**的水位（哪些迁移条目已经 apply 过）。
--
-- 为什么需要单独一张表：`seed_defaults` 只在**表为空**时整批写入，所以
-- 后来新增的工具在**已存在的库**上永远写不进去 —— 表现为"工具静默不可用"。
-- 而"缺就补"又违反既有设计（会把运维故意删掉的归属写回去）。
-- 解法是把「补」变成**显式、有水位、只发生一次**的迁移：只有写死在
-- `mcp_registry.TOOL_TIER_MIGRATIONS` 里的工具会被补，且每个 epoch 只 apply
-- 一次。运维删掉一个**旧**工具不会被复活，因为它的归属不在任何迁移条目里。
CREATE TABLE IF NOT EXISTS mcp_tool_tier_migrations (
    epoch      INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 默认身份的 token。**明文存**，因为它的用途就是"显示给人复制"。
-- 唯一的长期凭据只有这一个，且绑定回环；OAuth 发出去的 access/refresh
-- 一律只存 sha256（见 oauth_tokens），不给"导出全部 token"留后门。
CREATE TABLE IF NOT EXISTS mcp_default_token (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    token      TEXT NOT NULL,
    tier_id    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------------------
-- OAuth（客户端 / 授权请求 / 授权码 / 令牌）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id                TEXT PRIMARY KEY,
    client_secret            TEXT,
    client_name              TEXT,
    redirect_uris            TEXT NOT NULL DEFAULT '[]',
    scope                    TEXT,
    token_endpoint_auth_method TEXT,
    grant_types              TEXT NOT NULL DEFAULT '[]',
    application_type         TEXT,
    issued_at                INTEGER,
    secret_expires_at        INTEGER
);

-- /authorize 与用户在浏览器点"同意"之间要跨两个请求，中间态必须落库
-- （内存字典会在重启/多进程时丢，那会让授权页变成"链接已失效"）。
CREATE TABLE IF NOT EXISTS oauth_pending (
    id             TEXT PRIMARY KEY,
    client_id      TEXT NOT NULL,
    scopes         TEXT NOT NULL DEFAULT '[]',
    code_challenge TEXT NOT NULL,
    redirect_uri   TEXT NOT NULL,
    redirect_explicit INTEGER NOT NULL DEFAULT 1,
    resource       TEXT,
    state          TEXT,
    created_at     INTEGER NOT NULL,
    expires_at     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_codes (
    code           TEXT PRIMARY KEY,
    client_id      TEXT NOT NULL,
    scopes         TEXT NOT NULL DEFAULT '[]',
    expires_at     REAL NOT NULL,
    code_challenge TEXT NOT NULL,
    redirect_uri   TEXT NOT NULL,
    redirect_explicit INTEGER NOT NULL DEFAULT 1,
    resource       TEXT,
    subject        TEXT
);

-- token 只存 sha256。被拖库也拿不到可用凭据。
CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash TEXT PRIMARY KEY,
    kind       TEXT NOT NULL CHECK(kind IN ('access','refresh')),
    client_id  TEXT NOT NULL,
    scopes     TEXT NOT NULL DEFAULT '[]',
    expires_at INTEGER,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_oauth_tokens_client ON oauth_tokens(client_id, kind);

-- ---------------------------------------------------------------------------
-- MCP 调用台账（一次调用一行）
-- ---------------------------------------------------------------------------
-- ★ 为什么是**一张表**而不是参考实现的 /mcp/track + /mcp/event + /mcp/error
-- 三份事件流：统计页的扇形图按「调用次数」计数，一次调用拆成三条会让分母
-- 翻三倍——那会造出一个说谎的指标。三类语义由 result / error_type /
-- error_message 三个字段承载，一行就是一次真实调用。
--
-- 刻意不记的三样：
--   · client_ip：服务只绑回环，恒为 127.0.0.1，记了只是噪声；
--   · 返回体大小 / 返回体：精确测量要把响应重新序列化一遍，
--     会把统计本身变成被测对象的负担；
--   · 参数明文：只留 args_summary 白名单摘要（见 api/mcp/telemetry）。
CREATE TABLE IF NOT EXISTS mcp_calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,              -- mcp | http（两个入口）
    tool_name     TEXT NOT NULL,
    started_at    REAL NOT NULL,              -- epoch 秒
    duration_ms   REAL NOT NULL,              -- 工具执行耗时（不含传输）
    result        TEXT NOT NULL,              -- success | error
    error_type    TEXT NOT NULL DEFAULT '',   -- denied|not_found|bad_arguments|类名…
    error_message TEXT NOT NULL DEFAULT '',   -- 截断 200 字
    identity      TEXT NOT NULL DEFAULT '',   -- default | oauth | anonymous
    client_id     TEXT NOT NULL DEFAULT '',
    session_id    TEXT NOT NULL DEFAULT '',   -- client_id 短哈希（无账号系统）
    scopes        TEXT NOT NULL DEFAULT '',
    trace_id      INTEGER,                    -- 取自 arguments.trace_id
    args_bytes    INTEGER NOT NULL DEFAULT 0,
    args_summary  TEXT NOT NULL DEFAULT ''    -- 脱敏 JSON，≤500 字
);
CREATE INDEX IF NOT EXISTS ix_mcp_calls_time ON mcp_calls(started_at);
CREATE INDEX IF NOT EXISTS ix_mcp_calls_tool ON mcp_calls(tool_name, started_at);

-- ---------------------------------------------------------------------------
-- AI provider 配置（我们自己调模型；与「别人的 AI 来调 /mcp」无关，D1）
-- ---------------------------------------------------------------------------
-- 为什么落库而不是进 settings.py：换模型/换 key 是运营需求，塞进
-- settings.py 就变成「改环境变量 + 重启」。同构先例是 mcp_tiers：代码只给
-- SEED_* 默认值、只在表空时写，之后改库即生效（store/ai_registry.seed_defaults）。
-- env 只留一个逃生舱 TRACEVIEW_AI_PROVIDER=none（见 settings.py）。
--
-- api_key **明文存**：用途是「显示给人复制」，与 mcp_default_token 同理；
-- OAuth token 才是只存 sha256。边界在 GET /api/ai/config：key 只给掩码。
CREATE TABLE IF NOT EXISTS ai_providers (
    id          TEXT PRIMARY KEY,          -- "default"
    protocol    TEXT NOT NULL CHECK(protocol IN ('chatgpt','claude')),
    base_url    TEXT NOT NULL DEFAULT '',  -- 空 = 用协议默认
    model       TEXT NOT NULL,
    api_key     TEXT NOT NULL DEFAULT '',
    max_tokens  INTEGER NOT NULL DEFAULT 4096,
    temperature REAL NOT NULL DEFAULT 0.2,
    timeout_s   INTEGER NOT NULL DEFAULT 120,
    enabled     INTEGER NOT NULL DEFAULT 1,
    vision      INTEGER NOT NULL DEFAULT 1,   -- 0 = 该模型不吃图，走 L0
    updated_at  TEXT NOT NULL
);
"""

_thread_local = threading.local()


def connect(conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    """取连接。

    允许调用方注入连接——这不是"加一层抽象"，而是为了让测试能直接传
    tmp 连接。旧系统靠 monkeypatch 模块级 ``DB_PATH``，一处漏 patch
    就会污染真实库。
    """
    if conn is not None:
        return conn
    existing = getattr(_thread_local, "conn", None)
    if existing is not None:
        return existing
    layout.ensure_root()
    c = sqlite3.connect(str(layout.index_db()), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=5000")
    c.execute("PRAGMA foreign_keys=ON")
    _thread_local.conn = c
    return c


def close(conn: sqlite3.Connection | None = None) -> None:
    if conn is not None:
        conn.close()
        return
    existing = getattr(_thread_local, "conn", None)
    if existing is not None:
        existing.close()
        _thread_local.conn = None


def init_schema(conn: sqlite3.Connection | None = None) -> None:
    """建表 + 首次初始化各注册表的默认值 + 补齐新增工具的档位。

    ``seed_defaults`` 是**惰性 import**：两个 registry 反过来都要用本模块的
    连接，顶层互相 import 会成环。延迟到调用时再取，代价是一次 dict 查找。

    ★ 两个 seed 都是"只在表空时写"：重复调用 ``init_schema``（启动、
      测试、端点自保）不会覆盖运维已经改过的配置。

    ★ 但"只在表空时写"有个盲点：**已存在的库上新增工具永远写不进去**，
      表现为工具静默不可用（``tiers.matrix()`` 里 ``available_in`` 两档全
      ``False``）。所以这里**还要**调 :func:`mcp_registry.apply_tool_tier_migrations`
      —— 它只补 ``TOOL_TIER_MIGRATIONS`` 里写死的新工具、每个 epoch 只 apply
      一次、已存在的行绝不覆盖（所以不会复活运维删掉的旧工具，也不会把
      "提到 full"改回 read）。顺序必须在 ``seed_defaults`` **之后**：
      新库由 seed 一次种好，本函数随后发现行都在，一条不写。
    """
    c = connect(conn)
    c.executescript(SCHEMA)
    c.commit()
    from traceview.store import ai_registry, mcp_registry

    mcp_registry.seed_defaults(c)
    # ★ 必须排在 seed_defaults 之后（见 docstring 最后一句）
    mcp_registry.apply_tool_tier_migrations(c)
    ai_registry.seed_defaults(c)


__all__ = ["SCHEMA", "connect", "close", "init_schema"]
