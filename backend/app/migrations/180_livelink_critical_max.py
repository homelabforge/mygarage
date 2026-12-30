"""Add an urgent high alert line to ``livelink_parameters``, and room for its band.

- ``critical_max``: an urgent line above the high one (``warning_max``). A grey
  or black water tank warns at its high line and again at its critical one.
- ``alert_state`` widens from VARCHAR(10) (migration 117) to VARCHAR(20). The
  new band, ``critical_high``, is 13 characters, and PostgreSQL enforces the
  width, so a holding tank's alert would fail its write-back there. SQLite
  doesn't enforce VARCHAR length, so there's nothing to widen. Widened only
  when narrower, as migration 110 did, so an unbounded column stays unbounded.

No backfill: no reading has an urgent high line yet.

FATAL = True: the ORM maps ``critical_max``, so every parameter SELECT names it
and a silent skip would fail every LiveLink read and ingest.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "livelink_parameters"
#: Wide enough for every band `livelink_alerts.AlertBand` names, with room.
_STATE_WIDTH = 20


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Add critical_max, then widen alert_state where the dialect enforces width."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    inspector = inspect(engine)
    if not inspector.has_table(_TABLE):
        logger.info("180: %s missing; skip (run the earlier migrations first)", _TABLE)
        return

    columns = {c["name"]: c for c in inspector.get_columns(_TABLE)}
    with engine.begin() as conn:
        if "critical_max" in columns:
            logger.info("180: %s.critical_max already there", _TABLE)
        else:
            conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN critical_max FLOAT"))
            logger.info("180: added %s.critical_max", _TABLE)

        if engine.dialect.name != "postgresql":
            return
        width = getattr(columns["alert_state"]["type"], "length", None)
        if width is None or width >= _STATE_WIDTH:
            logger.info("180: %s.alert_state already wide enough", _TABLE)
            return
        conn.execute(
            text(f"ALTER TABLE {_TABLE} ALTER COLUMN alert_state TYPE VARCHAR({_STATE_WIDTH})")
        )
        logger.info("180: widened %s.alert_state to VARCHAR(%d)", _TABLE, _STATE_WIDTH)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 180 is forward-only.")


if __name__ == "__main__":
    upgrade()
