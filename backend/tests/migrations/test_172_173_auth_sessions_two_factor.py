"""Migrations 172/173: revocable sessions, session-bound CSRF, and local 2FA."""

from __future__ import annotations

from sqlalchemy import Engine, inspect, text

from tests.migrations._loader import load_migration


def _setup(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50) NOT NULL)")
        )
        conn.execute(text("INSERT INTO users (id, username) VALUES (1, 'existing')"))
        conn.execute(
            text(
                """
                CREATE TABLE csrf_tokens (
                    id INTEGER PRIMARY KEY,
                    token TEXT NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                "INSERT INTO csrf_tokens (id, token, user_id, expires_at) "
                "VALUES (1, 'old-token', 1, '2099-01-01 00:00:00')"
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE settings (
                    key VARCHAR(50) PRIMARY KEY,
                    value TEXT,
                    category VARCHAR(50) DEFAULT 'general',
                    description TEXT,
                    encrypted BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )


def test_session_and_policy_schema_upgrades_a_legacy_database(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _setup(engine)

    load_migration("172_auth_sessions").upgrade(engine)
    inspector = inspect(engine)
    assert inspector.has_table("auth_sessions")
    assert inspector.has_table("auth_challenges")

    csrf_columns = {column["name"] for column in inspector.get_columns("csrf_tokens")}
    assert "session_id" in csrf_columns
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM csrf_tokens")).scalar_one() == 0

    load_migration("173_two_factor").upgrade(engine)
    inspector = inspect(engine)
    assert inspector.has_table("user_two_factor")
    assert inspector.has_table("user_recovery_codes")
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT value FROM settings WHERE key = 'two_factor_policy'")
            ).scalar_one()
            == "off"
        )


def test_the_schema_migrations_are_idempotent(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _setup(engine)
    sessions = load_migration("172_auth_sessions")
    factors = load_migration("173_two_factor")
    sessions.upgrade(engine)
    factors.upgrade(engine)
    sessions.upgrade(engine)
    factors.upgrade(engine)

    assert inspect(engine).has_table("auth_sessions")
    assert inspect(engine).has_table("user_two_factor")


def test_both_migrations_are_fatal_when_their_schema_is_missing() -> None:
    assert load_migration("172_auth_sessions").FATAL is True
    assert load_migration("173_two_factor").FATAL is True
