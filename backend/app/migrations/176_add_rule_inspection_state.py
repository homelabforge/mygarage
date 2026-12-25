"""Add the inspection engine's state to vehicle_maintenance_rules (#211).

- `due_offset_days` (INTEGER, signed) and `due_offset_anchor_date` (DATE): the
  days the engine adds to the rule's due date, applied only while the
  reminder counts from that anchor date. That's how a carried-over expiry or
  a kept date after a takeover survives reconcile.
- `inspection_pause_reason` (VARCHAR(32)): why the engine paused its rule.
  NULL on an inactive engine rule means the owner stopped it.

No backfill: no rule has either yet. FATAL: the model declares the columns and
every reminder read embeds its rule, so a silent failure would boot the app
against missing columns. Idempotent: each column is added only when absent.
No CHECK, so SQLite needs no table rebuild and both dialects take the same DDL.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "vehicle_maintenance_rules"
_COLUMNS: tuple[tuple[str, str], ...] = (
    ("due_offset_days", "INTEGER"),
    ("due_offset_anchor_date", "DATE"),
    ("inspection_pause_reason", "VARCHAR(32)"),
)


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Add the three nullable columns, each only when absent."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    inspector = inspect(engine)
    if not inspector.has_table(_TABLE):
        logger.info("176: %s missing; nothing to add", _TABLE)
        return
    existing = {c["name"] for c in inspector.get_columns(_TABLE)}
    with engine.begin() as conn:
        for name, ddl in _COLUMNS:
            if name in existing:
                logger.info("176: %s.%s already there", _TABLE, name)
                continue
            conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN {name} {ddl}"))
            logger.info("176: added %s.%s", _TABLE, name)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 176 is forward-only.")


if __name__ == "__main__":
    upgrade()
