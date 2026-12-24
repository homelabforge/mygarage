"""Add vehicle_reminders.retest: the inspection engine's re-test reminder (#211).

The engine sets it on its pending reminder when the newest test failed. A
reminder done with it still set was a re-test ticked off without a service
record, which the engine reads as the pass it was (D-F). Completing one with
a service record clears it, so the record decides instead.

NOT NULL, default false: no reminder is a re-test yet, and the next sync sets
the flag where the history says so. FATAL: the model maps it NOT NULL and every
reminder SELECT reads it. Idempotent: added only when absent.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "vehicle_reminders"
_COLUMN = "retest"


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Add vehicle_reminders.retest, NOT NULL DEFAULT false."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    inspector = inspect(engine)
    if not inspector.has_table(_TABLE):
        logger.info("177: %s missing; nothing to add", _TABLE)
        return
    if _COLUMN in {c["name"] for c in inspector.get_columns(_TABLE)}:
        logger.info("177: %s.%s already there", _TABLE, _COLUMN)
        return

    # The literal the model's false() renders on each dialect, so the default
    # reflects the same as create_all's.
    false = "FALSE" if engine.dialect.name == "postgresql" else "0"
    with engine.begin() as conn:
        conn.execute(
            text(f"ALTER TABLE {_TABLE} ADD COLUMN {_COLUMN} BOOLEAN NOT NULL DEFAULT {false}")
        )
    logger.info("177: added %s.%s", _TABLE, _COLUMN)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 177 is forward-only.")


if __name__ == "__main__":
    upgrade()
