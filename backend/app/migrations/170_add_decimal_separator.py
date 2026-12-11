"""Add users.decimal_separator: the decimal mark a person types and reads (#332).

'period' or 'comma'. NULL means the language's own mark, which is what the app
has always used, so nobody's numbers change on upgrade. Nullable with no
default, so neither dialect needs a backfill.

FATAL: the model maps it and every auth path selects the user row, so a silent
failure would boot against a missing column. Idempotent: added only when absent.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "users"
_COLUMN = "decimal_separator"


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Add users.decimal_separator, VARCHAR(10) NULL."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    inspector = inspect(engine)
    if not inspector.has_table(_TABLE):
        logger.info("170: %s missing; nothing to add", _TABLE)
        return
    if _COLUMN in {c["name"] for c in inspector.get_columns(_TABLE)}:
        logger.info("170: %s.%s already there", _TABLE, _COLUMN)
        return

    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN {_COLUMN} VARCHAR(10)"))
    logger.info("170: added %s.%s", _TABLE, _COLUMN)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 170 is forward-only.")


if __name__ == "__main__":
    upgrade()
