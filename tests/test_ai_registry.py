"""``ai_providers`` 表 + ``store/ai_registry``（P2-1，§8.4 / D3）。

盯三件事：只在表空时写 seed、改库即生效、对外 key 只给掩码。
"""
from __future__ import annotations

import os
import tempfile

import pytest

from traceview import settings
from traceview.store import ai_registry, db


@pytest.fixture()
def conn(monkeypatch):
    monkeypatch.setenv("TRACE_DATA_ROOT", tempfile.mkdtemp())
    settings.reset_settings()
    db.close()
    db.init_schema()
    c = db.connect()
    yield c
    db.close()
    settings.reset_settings()


def test_table_exists_and_seed_is_one_disabled_row(conn):
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")]
    assert "ai_providers" in tables
    row = ai_registry.get_config("default", conn)
    assert row["protocol"] == "claude"
    assert row["model"] == "claude-sonnet-4-20250514"
    assert row["enabled"] == 0          # 没 key 不该自动往外发请求
    assert row["vision"] == 1
    assert row["api_key"] == ""


def test_seed_only_when_table_empty(conn):
    assert ai_registry.seed_defaults(conn) is False      # 已有行，不动
    conn.execute("DELETE FROM ai_providers")
    assert ai_registry.seed_defaults(conn) is True       # 空了才补
    assert ai_registry.seed_defaults(conn) is False


def test_active_config_none_until_enabled(conn):
    assert ai_registry.active_config(conn) is None
    ai_registry.save_config("default", {"enabled": 1}, conn)
    assert ai_registry.active_config(conn)["model"] == "claude-sonnet-4-20250514"


def test_save_config_is_partial_and_whitelisted(conn):
    """白名单：未知列不写，id/updated_at 不接受外部传。"""
    out = ai_registry.save_config(
        "default",
        {"model": "gpt-4o", "enabled": True, "evil_column": "x",
         "updated_at": "2000-01-01", "id": "hacked"},
        conn,
    )
    assert out["model"] == "gpt-4o"
    assert out["enabled"] == 1
    assert out["id"] == "default"          # id 没被改
    assert out["updated_at"] != "2000-01-01"
    cols = [r[1] for r in conn.execute("PRAGMA table_info(ai_providers)")]
    assert "evil_column" not in cols


def test_save_config_rejects_unknown_protocol(conn):
    with pytest.raises(ValueError):
        ai_registry.save_config("default", {"protocol": "gemini"}, conn)


def test_base_url_defaults_per_protocol(conn):
    row = ai_registry.get_config("default", conn)
    assert ai_registry.base_url_for(row) == ai_registry.DEFAULT_BASES["claude"]
    assert ai_registry.base_url_for(
        {"protocol": "chatgpt", "base_url": "https://my.proxy/v1"}
    ) == "https://my.proxy/v1"


def test_public_config_masks_key(conn):
    key = "sk-abcdefghijklmnopqrst"
    ai_registry.save_config("default", {"api_key": key}, conn)
    pub = ai_registry.public_config("default", conn)
    assert pub["api_key"] == f"{key[:3]}…{key[-4:]}"
    assert key not in str(pub)
    assert pub["base_url_effective"] == ai_registry.DEFAULT_BASES["claude"]
    # 内部读取仍是全 key（服务端要拿去构造请求）
    assert ai_registry.get_config("default", conn)["api_key"] == key


def test_mask_key_short_and_empty():
    assert ai_registry.mask_key("") == ""
    assert ai_registry.mask_key("abc") == "a…"
    assert ai_registry.mask_key("sk-1234567890") == "sk-…7890"
