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
