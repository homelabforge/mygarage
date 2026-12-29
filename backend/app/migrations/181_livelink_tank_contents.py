"""Add ``livelink_devices.tank_contents``: what a tank sensor's tank holds.

A Mopeka can sit on a propane bottle or a fresh, grey or black water tank, and
a holding tank warns as it fills, not as it empties. The value picks the
level's alert lines (``presets/contents.py``). Nullable VARCHAR(20), validated
by the API rather than a CHECK.

Backfill: every Mopeka sensor made before this held propane, so a NULL on a
``mopeka`` row becomes ``'propane'``. Only a NULL, so a rerun never undoes a
sensor someone has since switched to grey water. Every other device stays
NULL. The preset name and value are inlined, per migration 113: a migration
has to keep working after the code it would have imported moves on.

FATAL = True: the ORM maps the column, so every device SELECT names it and a
silent skip would fail every LiveLink read and ingest.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "livelink_devices"
_COLUMN = "tank_contents"
#: Inlined on purpose. See the module docstring.
_PRESET = "mopeka"
_DEFAULT = "propane"


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Add tank_contents, then fill propane into the Mopeka sensors that have none."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    inspector = inspect(engine)
    if not inspector.has_table(_TABLE):
        logger.info("181: %s missing; skip (run the earlier migrations first)", _TABLE)
        return

    with engine.begin() as conn:
        if _COLUMN in {c["name"] for c in inspector.get_columns(_TABLE)}:
            logger.info("181: %s.%s already there", _TABLE, _COLUMN)
        else:
            conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN {_COLUMN} VARCHAR(20)"))
            logger.info("181: added %s.%s", _TABLE, _COLUMN)

        filled = conn.execute(
            text(
                f"UPDATE {_TABLE} SET {_COLUMN} = :contents "
                f"WHERE preset_key = :preset AND {_COLUMN} IS NULL"
            ),
            {"contents": _DEFAULT, "preset": _PRESET},
        )
        if filled.rowcount:
            logger.info("181: %d %s sensor(s) hold %s", filled.rowcount, _PRESET, _DEFAULT)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 181 is forward-only.")


if __name__ == "__main__":
    upgrade()
