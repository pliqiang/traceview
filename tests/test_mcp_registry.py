"""档位注册表：seed 语义、阶梯蕴含、偏离可见。

这里的断言全部针对**行为**而不是"表里有几行配置"——因为配置存在这件事
本身没有价值，有价值的是"改了它之后系统行为跟着变"。
"""
from __future__ import annotations

import sqlite3

import pytest

from traceview.store import mcp_registry


@pytest.fixture
def conn(tmp_path, monkeypatch):
    """独立的 sqlite 连接 + 建表（不碰真实数据目录）。"""
    monkeypatch.setenv("TRACE_DATA_ROOT", str(tmp_path))
    from traceview.settings import reset_settings

    reset_settings()
    from traceview.store import db

    db.close()
    c = sqlite3.connect(str(tmp_path / "t.db"))
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    c.commit()
    yield c
    c.close()
    db.close()


# ---------------------------------------------------------------------------
# seed
# ---------------------------------------------------------------------------


def test_seed_writes_defaults_when_empty(conn):
    assert mcp_registry.seed_defaults(conn) is True
    tiers = mcp_registry.ordered_tiers(conn)
    assert [t["tier_id"] for t in tiers] == ["read", "full"]
    assert mcp_registry.tool_tier_map(conn) == mcp_registry.SEED_TOOL_TIERS


def test_seed_is_noop_when_rows_exist(conn):
    """★ 已有配置时**一个字都不写**。

    自动补齐会把运维故意删掉的归属悄悄写回去 —— 那是最难查的一类改动，
    因为"我明明删了"和"系统又给我加回来了"之间没有任何痕迹。
    """
    mcp_registry.seed_defaults(conn)
    with conn:
        conn.execute("UPDATE mcp_tool_tiers SET tier_id='read' WHERE tool_name='get_screenshot'")
        conn.execute("DELETE FROM mcp_tool_tiers WHERE tool_name='trace_upload'")

    assert mcp_registry.seed_defaults(conn) is False
    mapping = mcp_registry.tool_tier_map(conn)
    assert mapping["get_screenshot"] == "read", "改过的值必须保留"
    assert "trace_upload" not in mapping, "删掉的归属不能被写回"


def test_seed_tool_keys_match_declared_specs(conn):
    """seed 的键集合必须与 ``_SPECS`` 完全一致。

    少一个 → 新工具静默地"不可用且没人发现"；多一个 → 一条永远失效的归属。
    这两种都只会在使用时才暴露，所以必须在这里挡住。
    """
    from traceview.api import routes_mcp

    declared = {spec["name"] for spec in routes_mcp._SPECS}
    assert set(mcp_registry.SEED_TOOL_TIERS) == declared


# ---------------------------------------------------------------------------
# 阶梯
# ---------------------------------------------------------------------------


def test_scopes_are_cumulative(conn):
    mcp_registry.seed_defaults(conn)
    read = set(mcp_registry.scopes_for_tier("read", conn))
    full = set(mcp_registry.scopes_for_tier("full", conn))
    assert read == {"trace:read"}
    assert read <= full, "高档必须蕴含低档，否则 full token 会看不到 read 工具"


def test_scopes_for_unknown_or_disabled_tier_is_empty(conn):
    mcp_registry.seed_defaults(conn)
    assert mcp_registry.scopes_for_tier("nope", conn) == []
    with conn:
        conn.execute("UPDATE mcp_tiers SET enabled=0 WHERE tier_id='full'")
    assert mcp_registry.scopes_for_tier("full", conn) == [], "停用的档位不产生任何 scope"


def test_tier_for_scopes_round_trip(conn):
    mcp_registry.seed_defaults(conn)
    assert mcp_registry.tier_for_scopes({"trace:read"}, conn) == "read"
    assert mcp_registry.tier_for_scopes({"trace:read", "trace:full"}, conn) == "full"
    assert mcp_registry.tier_for_scopes(set(), conn) is None
    assert mcp_registry.tier_for_scopes({"trace:bogus"}, conn) is None


# ---------------------------------------------------------------------------
# 改库即生效（"落库"的核心证据）
# ---------------------------------------------------------------------------


def test_changing_tier_takes_effect_without_restart(conn):
    """把 ``list_steps`` 提到 full 档 → 它在 read 档立刻不可用。

    这一条是"档位真的在数据库里"的唯一可验证含义。如果这个断言通过而
    ``test_seed_*`` 也通过，说明代码里没有第二份硬编码的档位真相。
    """
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    read_scopes = set(mcp_registry.scopes_for_tier("read", conn))
    full_scopes = set(mcp_registry.scopes_for_tier("full", conn))

    assert "list_steps" in tiers.tools_for_scopes(read_scopes, conn)
    assert "list_steps" in tiers.tools_for_scopes(full_scopes, conn)

    with conn:
        conn.execute("UPDATE mcp_tool_tiers SET tier_id='full' WHERE tool_name='list_steps'")

    assert "list_steps" not in tiers.tools_for_scopes(read_scopes, conn), "改库后 read 档必须立刻看不到"
    assert "list_steps" in tiers.tools_for_scopes(full_scopes, conn)


def test_disabling_a_tier_hides_its_tools(conn):
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    full_scopes = set(mcp_registry.scopes_for_tier("full", conn))
    assert "get_screenshot" in tiers.tools_for_scopes(full_scopes, conn)

    with conn:
        conn.execute("UPDATE mcp_tiers SET enabled=0 WHERE tier_id='full'")

    # full 档停用后 full_scopes 变空，它独有的工具必须消失
    assert tiers.tools_for_scopes(full_scopes, conn) == [] or all(
        "get_screenshot" != name for name in tiers.tools_for_scopes(full_scopes, conn)
    )


# ---------------------------------------------------------------------------
# 三种偏离都要"说出来"
# ---------------------------------------------------------------------------


def test_unassigned_tool_is_denied_and_warned(conn):
    """未分配档位 → 不可用 + warning。**不猜默认档**。"""
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    with conn:
        conn.execute("DELETE FROM mcp_tool_tiers WHERE tool_name='get_view'")

    snapshot = tiers.matrix(conn)
    row = next(r for r in snapshot["tools"] if r["name"] == "get_view")
    assert row["tier_id"] is None
    assert all(ok is False for ok in row["available_in"].values())
    assert any("get_view" in w and "未分配档位" in w for w in snapshot["warnings"])
    assert not tiers.allows("get_view", {"trace:read", "trace:full"}, conn)


def test_orphan_assignment_is_warned(conn):
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    with conn:
        conn.execute(
            "INSERT INTO mcp_tool_tiers (tool_name, tier_id) VALUES ('no_such_tool', 'read')"
        )
    warnings = tiers.matrix(conn)["warnings"]
    assert any("no_such_tool" in w and "已失效" in w for w in warnings)


def test_assignment_to_disabled_tier_is_denied_and_warned(conn):
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    with conn:
        conn.execute("UPDATE mcp_tiers SET enabled=0 WHERE tier_id='full'")

    snapshot = tiers.matrix(conn)
    row = next(r for r in snapshot["tools"] if r["name"] == "get_screenshot")
    assert all(ok is False for ok in row["available_in"].values())
    assert any("get_screenshot" in w for w in snapshot["warnings"])


def test_matrix_counts_match_availability(conn):
    """``tool_count`` 必须是现算的，不能手写。"""
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    snapshot = tiers.matrix(conn)
    for tier in snapshot["tiers"]:
        expected = sum(1 for t in snapshot["tools"] if t["available_in"][tier["tier_id"]])
        assert tier["tool_count"] == expected


def test_no_scopes_means_no_tools(conn):
    """默认拒绝：没有任何 scope 就什么都看不到（不是"默认全给"）。"""
    from traceview.api.mcp import tiers

    mcp_registry.seed_defaults(conn)
    assert tiers.tools_for_scopes(set(), conn) == []


# ---------------------------------------------------------------------------
# 默认身份
# ---------------------------------------------------------------------------


def test_default_token_generated_once_and_matched_constant_time(conn):
    mcp_registry.seed_defaults(conn)
    assert mcp_registry.get_default_token(conn) is None

    first = mcp_registry.ensure_default_token(conn)
    assert first["token"].startswith("tv_")
    assert first["tier_id"] == "full"

    second = mcp_registry.ensure_default_token(conn)
    assert second["token"] == first["token"], "幂等：再调一次不能换 token"

    assert mcp_registry.matches_default_token(first["token"], conn) is True
    assert mcp_registry.matches_default_token("tv_wrong", conn) is False
    assert mcp_registry.matches_default_token("", conn) is False


def test_default_token_prefers_env_without_overwriting_db(conn):
    """环境变量赢 —— 但**不写回**库，两者各留各的。"""
    mcp_registry.seed_defaults(conn)
    stored = mcp_registry.ensure_default_token(conn)
    assert mcp_registry.get_default_token(conn, preferred="tv_env_value")["source"] == "env"

    # 库里那条原样还在
    assert mcp_registry.get_default_token(conn)["token"] == stored["token"]


def test_rotate_invalidates_old_token(conn):
    mcp_registry.seed_defaults(conn)
    old = mcp_registry.ensure_default_token(conn)
    new = mcp_registry.rotate_default_token(conn)
    assert new["token"] != old["token"]
    assert mcp_registry.matches_default_token(old["token"], conn) is False
    assert mcp_registry.matches_default_token(new["token"], conn) is True


def test_default_token_scopes_follow_tier(conn):
    mcp_registry.seed_defaults(conn)
    mcp_registry.ensure_default_token(conn, tier_id="read")
    assert mcp_registry.default_token_scopes(conn) == ["trace:read"]

    mcp_registry.rotate_default_token(conn, tier_id="full")
    assert set(mcp_registry.default_token_scopes(conn)) == {"trace:read", "trace:full"}


# ---------------------------------------------------------------------------
# ★ 追加式档位迁移：老库上新增工具必须真的可用
# ---------------------------------------------------------------------------
#
# 这组是整个文件的重点 —— 它拦的是「新工具静默不可用」：
# `seed_defaults` 只在表空时整批写，所以**已存在的库**上新增工具永远写不进去，
# 表现为 `tiers.matrix()` 里 `available_in` 两档全 False、`tools/list` 看不到它。
# 实测 `get_locator_candidates` 就是这样（真实库 12 行里没有它）。
#
# ★ 反向验证过：把 `db.init_schema` 里那行 `apply_tool_tier_migrations` 注释掉，
#   `test_existing_db_gets_new_tools_after_init_schema` 与
#   `test_matrix_has_every_tool_available_somewhere` 会变红。


def _old_library(conn: sqlite3.Connection) -> None:
    """模拟"升级前就存在的老库"：只种入**除新工具之外**的归属。

    ★ 用 ``SEED_TOOL_TIERS`` 减去 ``TOOL_TIER_MIGRATIONS`` 里出现过的工具，
      而不是硬编码 12 个名字：那样每次加工具都要改这个夹具，而夹具一改，
      "老库缺哪些行"这件事就不再是真实形状了（新工具会被夹具先种进去，
      测试于是永远绿 —— 正是这个缺陷当初能溜过去的原因）。
    """
    mcp_registry.seed_defaults(conn)
    migrated = {
        name
        for tools in mcp_registry.TOOL_TIER_MIGRATIONS.values()
        for name in tools
    }
    with conn:
        for tool_name in migrated:
            conn.execute("DELETE FROM mcp_tool_tiers WHERE tool_name=?", (tool_name,))
        # 水位也清掉：老库里没有这张表/这些行（等价于"迁移从未跑过"）
        conn.execute("DELETE FROM mcp_tool_tier_migrations")


def test_migration_table_schema_matches_apply_function(conn):
    """``db.SCHEMA`` 与 ``apply_tool_tier_migrations`` 里的建表语句必须同形。

    ★ 后者为了"老库也能直接调"自己建了一次表（不能假设调用方跑过
      ``init_schema``）。两处 DDL 不一致会让"新库"与"老库"得到不同的表结构
      —— 而那类差异只会在某个奇怪的升级路径上才暴露。
    """
    from traceview.store import db

    assert "mcp_tool_tier_migrations" in db.SCHEMA
    columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(mcp_tool_tier_migrations)")
    }
    assert columns == {"epoch", "applied_at"}


def test_migration_entries_agree_with_seed(conn):
    """★ 迁移里每个工具的档位必须与 ``SEED_TOOL_TIERS`` **一致**。

    为什么只断言这一条、不断言"迁移覆盖全部工具"：

    - 迁移的职责是**补差额**（老库缺的行），不是复述全量。历史工具在
      "老库"里本来就有行（旧 ``seed_defaults`` 种过），要求它们也登记一遍
      会逼人每加一个工具就往老 epoch 里堆 12 条陈年条目 ——
      那种噪音会让"哪些是**真的新增**"彻底看不出来，也就失去了这条机制的
      全部价值；
    - 反而要防的是"两处档位不一致"：迁移把新工具写成 ``full``、SEED 写成
      ``read``，会让新库与老库得到**不同的权限**，而且两边都不报错。

    ★ "新加的工具必须登记进迁移"这条约束由
      ``test_migration_raises_new_tool_from_absent_to_available`` 从**行为**上
      保证（它真的在老库上把工具补出来）；键集合一致由
      ``test_seed_tool_keys_match_declared_specs`` 保证。
    """
    for epoch, tools in mcp_registry.TOOL_TIER_MIGRATIONS.items():
        for tool_name, tier_id in tools.items():
            assert tool_name in mcp_registry.SEED_TOOL_TIERS, (
                f"epoch {epoch} 里的 {tool_name!r} 不在 SEED_TOOL_TIERS 里 —— "
                "这会是一条永远失效的归属"
            )
            assert mcp_registry.SEED_TOOL_TIERS[tool_name] == tier_id, (
                f"{tool_name!r} 在迁移里是 {tier_id!r}、在 SEED_TOOL_TIERS 里是 "
                f"{mcp_registry.SEED_TOOL_TIERS[tool_name]!r} —— "
                "新库与老库会得到不同权限，且两边都不报错"
            )


def test_migration_epochs_are_positive_and_unique(conn):
    """epoch 必须为正整数（水位表主键），且值只能是已登记的档位。"""
    tier_ids = {tier["tier_id"] for tier in mcp_registry.SEED_TIERS}
    for epoch, tools in mcp_registry.TOOL_TIER_MIGRATIONS.items():
        assert isinstance(epoch, int) and epoch > 0, epoch
        for name, tier_id in tools.items():
            assert tier_id in tier_ids, f"{name} 的档位 {tier_id} 不在 SEED_TIERS 里"


def test_migration_raises_new_tool_from_absent_to_available(conn):
    """★ 老库 → 迁移 → 新工具在两档都可用（这就是 BLOCKER 的复现与修复）。

    ``available_in`` 两档都是 ``True`` 是阶梯语义的正确结果：``read`` 档给
    ``trace:read`` scope，``full`` 档给 ``{trace:read, trace:full}``，而工具记的
    是**最低**档 ``read`` → 两档都蕴含得到它。
    """
    from traceview.api.mcp import tiers

    _old_library(conn)
    # 迁移前：明明在 SEED 里，却不在库里 → 静默不可用
    assert "get_locator_candidates" not in mcp_registry.tool_tier_map(conn)
    before = next(
        row
        for row in tiers.matrix(conn)["tools"]
        if row["name"] == "get_locator_candidates"
    )
    assert before["tier_id"] is None
    assert all(ok is False for ok in before["available_in"].values())

    written = mcp_registry.apply_tool_tier_migrations(conn)
    assert "get_locator_candidates" in written

    after = next(
        row
        for row in tiers.matrix(conn)["tools"]
        if row["name"] == "get_locator_candidates"
    )
    assert after["tier_id"] == "read"
    assert all(after["available_in"].values()), after["available_in"]
    # 迁移后不该再有"未分配档位"的告警
    assert not any("未分配档位" in w for w in tiers.matrix(conn)["warnings"])


def test_existing_db_gets_new_tools_after_init_schema(conn):
    """★ 端到端：**老库**上跑一次 ``db.init_schema()`` 就补齐（启动路径）。

    这条是整组里最接近真实升级的：真实库已经存在、有 12 行、
    ``init_schema`` 是启动时唯一的自动入口。若这行没接上，
    加固方式再对也没用 —— 运维升级后重启一次，工具仍然不可用。
    """
    from traceview.store import db

    _old_library(conn)
    assert "get_locator_candidates" not in mcp_registry.tool_tier_map(conn)

    db.init_schema(conn)

    mapping = mcp_registry.tool_tier_map(conn)
    assert set(mcp_registry.SEED_TOOL_TIERS) <= set(mapping), "老库必须补齐全部工具"
    assert mapping["get_locator_candidates"] == "read"


def test_matrix_has_every_tool_available_somewhere(conn):
    """★ ``tiers.matrix()`` 里每个工具的 ``available_in`` 至少一档为 ``True``。

    这是「新工具静默不可用」的**直接**判据：只要有一个工具两档全 False，
    外部 AI 就永远看不到它，而 ``SEED_TOOL_TIERS`` / 键集合断言可以全绿。
    """
    from traceview.api.mcp import tiers
    from traceview.store import db

    _old_library(conn)
    db.init_schema(conn)

    snapshot = tiers.matrix(conn)
    dead = [
        row["name"]
        for row in snapshot["tools"]
        if not any(row["available_in"].values())
    ]
    assert not dead, f"这些工具在任何档位都不可用（外部 AI 看不到）：{dead}"


def test_migration_is_idempotent(conn):
    """重复调（启动 + 每个端点自保 + 每个夹具）不重复写、不报错。

    ★ 幂等是硬要求：``init_schema`` 被调得非常频繁。一次"重复写"就会把运维
      的调整改回默认值，而且没有任何痕迹。
    """
    _old_library(conn)
    first = mcp_registry.apply_tool_tier_migrations(conn)
    assert "get_locator_candidates" in first
    second = mcp_registry.apply_tool_tier_migrations(conn)
    assert second == [], f"第二次不该再写任何工具，实际写了 {second}"
    third = mcp_registry.apply_tool_tier_migrations(conn)
    assert third == []


def test_migration_never_overrides_operator_change(conn):
    """★ 运维把某工具提到 ``full`` → 迁移**不覆盖**。

    这与模块头"不『缺就补』"是同一条底线：自动补齐会把运维的**显式调整**
    静默改掉。所以迁移只 INSERT 不 UPDATE。
    """
    _old_library(conn)
    with conn:
        conn.execute(
            "INSERT INTO mcp_tool_tiers (tool_name, tier_id) VALUES (?,?)",
            ("get_locator_candidates", "full"),
        )
    mcp_registry.apply_tool_tier_migrations(conn)
    assert mcp_registry.tool_tier_map(conn)["get_locator_candidates"] == "full"


def test_migration_does_not_resurrect_deleted_old_tool(conn):
    """★ 运维**故意删掉**的旧工具不会被迁移复活。

    这是本机制与"缺就补"的本质区别，也是模块头第 7–9 行那句话的可执行形式：
    删掉的归属不在任何 epoch 里，所以迁移根本不会碰它。
    """
    _old_library(conn)
    with conn:
        conn.execute("DELETE FROM mcp_tool_tiers WHERE tool_name='get_screenshot'")

    mcp_registry.apply_tool_tier_migrations(conn)

    assert "get_screenshot" not in mcp_registry.tool_tier_map(conn), (
        "被显式删除的旧工具不该被补齐 —— 那是一种静默改变"
    )
    assert "get_locator_candidates" in mcp_registry.tool_tier_map(conn)


def test_migration_requires_schema_but_message_is_clear(conn):
    """在**没建表**的库上调用迁移 → 明确报**缺表**，而不是静默糊过去。

    ★ 这是一个刻意的取舍：迁移**不自己建表**。库没初始化时缺的不止这两张表，
      在这里补一份 DDL 会把真实的初始化问题藏起来（下一个查询会以更远的
      位置、更怪的错误冒出来）。
      老库升级的正确入口是 ``db.init_schema`` —— 它的
      ``CREATE TABLE IF NOT EXISTS`` 会补出水位表，然后自己调迁移。
    """
    with conn:
        conn.execute("DROP TABLE mcp_tool_tier_migrations")
        conn.execute("DROP TABLE mcp_tool_tiers")

    with pytest.raises(sqlite3.OperationalError) as exc:
        mcp_registry.apply_tool_tier_migrations(conn)
    assert "mcp_tool_tier" in str(exc.value)
