"""Add per-user TOTP credentials, recovery codes, and the policy setting."""

from __future__ import annotations

from sqlalchemy import Engine, inspect, text

#: Sign-in reads the local factor, so startup must stop if this schema is absent.
FATAL = True


def upgrade(engine: Engine | None = None) -> None:
    """Create the local 2FA tables and seed the opt-in policy."""
    if engine is None:
        raise RuntimeError("migration 173 requires the runner engine")
    is_postgres = engine.dialect.name == "postgresql"
    pk = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    false = "FALSE" if is_postgres else "0"
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS user_two_factor (
                    user_id INTEGER PRIMARY KEY,
                    secret_ciphertext TEXT NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    confirmed_at TIMESTAMP,
                    pending_expires_at TIMESTAMP,
                    last_used_step INTEGER,
                    failed_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
        )
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS user_recovery_codes (
                    id {pk},
                    user_id INTEGER NOT NULL,
                    code_hash VARCHAR(64) NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    used_at TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_user_recovery_codes_user_id "
                "ON user_recovery_codes(user_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_user_recovery_codes_user_used "
                "ON user_recovery_codes(user_id, used_at)"
            )
        )
        if inspect(conn).has_table("settings"):
            exists = conn.execute(
                text("SELECT 1 FROM settings WHERE key = 'two_factor_policy'")
            ).scalar_one_or_none()
            if exists is None:
                conn.execute(
                    text(
                        "INSERT INTO settings (key, value, category, description, encrypted) "
                        "VALUES ('two_factor_policy', 'off', 'security', "
                        "'Require local two-factor authentication (off, admins, all)', "
                        f"{false})"
                    )
                )


def downgrade(engine: Engine | None = None) -> None:
    """Remove local 2FA storage and its policy setting."""
    if engine is None:
        raise RuntimeError("migration 173 requires the runner engine")
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS user_recovery_codes"))
        conn.execute(text("DROP TABLE IF EXISTS user_two_factor"))
        if inspect(conn).has_table("settings"):
            conn.execute(text("DELETE FROM settings WHERE key = 'two_factor_policy'"))
