"""Add the revocation generation, the counter an SSO sign-in checks against the sweeps.

One row, id 1, starting at 0. The sweeps that end SSO sign-ins bump it, and an
SSO sign-in refuses to commit once it moved since the sign-in started.

Not FATAL: ``init_db`` runs ``create_all`` before the runner, so the table is
there whether or not this runs, and the code reads a missing row as 0 and puts
it back before it locks it. A failure is logged and retried next boot.
``upgrade(conn)``: the work and the stamp commit together. A second run changes
nothing, so a count a sign-in already read stays put.
"""

from __future__ import annotations

from sqlalchemy import Connection, text

FATAL = False


def upgrade(conn: Connection) -> None:
    """Create the table and its one row, unless they're there already."""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS auth_revocation_generation "
            "(id INTEGER PRIMARY KEY, generation INTEGER NOT NULL DEFAULT 0)"
        )
    )
    conn.execute(
        text(
            "INSERT INTO auth_revocation_generation (id, generation) SELECT 1, 0 "
            "WHERE NOT EXISTS (SELECT 1 FROM auth_revocation_generation WHERE id = 1)"
        )
    )
