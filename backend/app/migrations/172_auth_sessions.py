"""Add server-side browser sessions and challenge-gated sign-in.

CSRF tokens become session-bound. The old tokens cannot be attached to a
session that did not exist when they were issued, so this migration clears
them and recreates the table; every browser signs in again once.
"""

from __future__ import annotations

from sqlalchemy import Connection, Engine, inspect, text

#: The auth model maps the new columns and tables, so the app cannot run
#: against a database this migration did not reach.
FATAL = True


def _is_postgres(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


def _create_sessions(conn: Connection, is_postgres: bool) -> None:
    pk = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    false = "FALSE" if is_postgres else "0"
    conn.execute(
        text(f"""
            CREATE TABLE IF NOT EXISTS auth_sessions (
                id {pk},
                user_id INTEGER NOT NULL,
                token_hash VARCHAR(64) NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                auth_method VARCHAR(20) NOT NULL DEFAULT 'local',
                two_factor_verified BOOLEAN NOT NULL DEFAULT {false},
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
    )
    for _name, sql in (
        (
            "ix_auth_sessions_token_hash",
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_auth_sessions_token_hash "
            "ON auth_sessions(token_hash)",
        ),
        (
            "ix_auth_sessions_user_id",
            "CREATE INDEX IF NOT EXISTS ix_auth_sessions_user_id ON auth_sessions(user_id)",
        ),
        (
            "ix_auth_sessions_last_seen",
            "CREATE INDEX IF NOT EXISTS ix_auth_sessions_last_seen ON auth_sessions(last_seen_at)",
        ),
        (
            "ix_auth_sessions_user_last_seen",
            "CREATE INDEX IF NOT EXISTS ix_auth_sessions_user_last_seen "
            "ON auth_sessions(user_id, last_seen_at)",
        ),
    ):
        conn.execute(text(sql))


def _create_challenges(conn: Connection, is_postgres: bool) -> None:
    pk = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.execute(
        text(f"""
            CREATE TABLE IF NOT EXISTS auth_challenges (
                id {pk},
                user_id INTEGER NOT NULL,
                token_hash VARCHAR(64) NOT NULL,
                purpose VARCHAR(20) NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP NOT NULL,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
    )
    for _name, sql in (
        (
            "ix_auth_challenges_token_hash",
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_auth_challenges_token_hash "
            "ON auth_challenges(token_hash)",
        ),
        (
            "ix_auth_challenges_user_id",
            "CREATE INDEX IF NOT EXISTS ix_auth_challenges_user_id ON auth_challenges(user_id)",
        ),
        (
            "ix_auth_challenges_expires_at",
            "CREATE INDEX IF NOT EXISTS ix_auth_challenges_expires_at ON auth_challenges(expires_at)",
        ),
        (
            "ix_auth_challenges_user_purpose",
            "CREATE INDEX IF NOT EXISTS ix_auth_challenges_user_purpose "
            "ON auth_challenges(user_id, purpose)",
        ),
    ):
        conn.execute(text(sql))


def _create_csrf(conn: Connection, is_postgres: bool, *, with_session: bool) -> None:
    pk = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    session_column = "session_id INTEGER NOT NULL," if with_session else ""
    session_fk = (
        "FOREIGN KEY (session_id) REFERENCES auth_sessions(id) ON DELETE CASCADE,"
        if with_session
        else ""
    )
    token_type = "VARCHAR(64)" if with_session else "TEXT"
    conn.execute(
        text(f"""
            CREATE TABLE csrf_tokens (
                id {pk},
                token {token_type} NOT NULL,
                user_id INTEGER NOT NULL,
                {session_column}
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                {session_fk}
                UNIQUE (token)
            )
        """)
    )
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_csrf_tokens_user_id ON csrf_tokens(user_id)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_csrf_tokens_token ON csrf_tokens(token)"))
    if with_session:
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_csrf_tokens_session_id ON csrf_tokens(session_id)")
        )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_csrf_user_token ON csrf_tokens(user_id, token)")
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_csrf_session_token ON csrf_tokens(session_id, token)"
            )
        )


def upgrade(engine: Engine | None = None) -> None:
    """Create session/challenge tables and replace the CSRF token table."""
    if engine is None:
        raise RuntimeError("migration 172 requires the runner engine")
    is_postgres = _is_postgres(engine)
    with engine.begin() as conn:
        _create_sessions(conn, is_postgres)
        _create_challenges(conn, is_postgres)

        inspector = inspect(conn)
        if inspector.has_table("csrf_tokens"):
            columns = {column["name"] for column in inspector.get_columns("csrf_tokens")}
            if "session_id" not in columns:
                conn.execute(text("DROP TABLE csrf_tokens"))
                _create_csrf(conn, is_postgres, with_session=True)
        else:
            _create_csrf(conn, is_postgres, with_session=True)


def downgrade(engine: Engine | None = None) -> None:
    """Return CSRF to user-bound tokens and remove auth sessions."""
    if engine is None:
        raise RuntimeError("migration 172 requires the runner engine")
    is_postgres = _is_postgres(engine)
    with engine.begin() as conn:
        inspector = inspect(conn)
        if inspector.has_table("csrf_tokens"):
            columns = {column["name"] for column in inspector.get_columns("csrf_tokens")}
            if "session_id" in columns:
                conn.execute(text("DROP TABLE csrf_tokens"))
                _create_csrf(conn, is_postgres, with_session=False)
        conn.execute(text("DROP TABLE IF EXISTS auth_challenges"))
        conn.execute(text("DROP TABLE IF EXISTS auth_sessions"))
