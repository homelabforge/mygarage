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

Then a supply tank's level (propane, fresh water) loses its high pair,
``warning_max`` and ``critical_max``: a supply warns as it empties, and a High
line carried from before would alert on a full bottle. The retry hold goes
with them, and so does a High or Critical high band they notified. Only the level a
Mopeka sensor's id makes (``mopeka-t3`` makes ``PROPANE_T3_LEVEL_PCT``), so a
battery's lines and a key no sensor makes are left alone. A rerun leaves a
sensor switched to grey or black water since, whose high lines are its own.

FATAL = True: the ORM maps the column, so every device SELECT names it and a
silent skip would fail every LiveLink read and ingest.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "livelink_devices"
_COLUMN = "tank_contents"
#: Inlined on purpose. See the module docstring.
_PRESET = "mopeka"
_DEFAULT = "propane"
_SUPPLY = ("propane", "fresh_water")
_PARAMS = "livelink_parameters"
_HIGH_LINES = ("warning_max", "critical_max")
#: The bands those lines notify. Inlined like the rest.
_HIGH_BANDS = ("high", "critical_high")
#: The id a Mopeka sensor is made with, and the level key that index makes.
_SENSOR_ID = re.compile(r"^mopeka-t([1-9][0-9]*)$")
_LEVEL_KEY = "PROPANE_T{index}_LEVEL_PCT"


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

        _drop_supply_high_lines(conn)


def _drop_supply_high_lines(conn: Connection) -> None:
    """Null the high pair on every supply tank's level. See the module docstring."""
    inspector = inspect(conn)
    if not inspector.has_table(_PARAMS):
        return
    present = {c["name"] for c in inspector.get_columns(_PARAMS)}
    columns = [c for c in _HIGH_LINES if c in present]
    if not columns:
        return
    rows = conn.execute(
        text(
            f"SELECT device_id FROM {_TABLE} WHERE preset_key = :preset AND {_COLUMN} IN (:a, :b)"
        ),
        {"preset": _PRESET, "a": _SUPPLY[0], "b": _SUPPLY[1]},
    ).scalars()
    keys = [
        _LEVEL_KEY.format(index=match.group(1))
        for device_id in rows
        if (match := _SENSOR_ID.match(device_id)) is not None
    ]
    carried = " OR ".join(f"{c} IS NOT NULL" for c in columns)
    # Every line change clears the retry hold, as the app does: a failed High
    # send leaves a hold with no band, which would hold back a real Low alert.
    hold = ["alert_retry_at"] if "alert_retry_at" in present else []
    sets = ", ".join(f"{c} = NULL" for c in [*columns, *hold])
    # A High band was notified by the lines going, so it goes too. A Low one
    # came from lines that stay.
    band_sets = ", ".join(f"{c} = NULL" for c in ("alert_state", *hold))
    dropped = cleared = 0
    for key in keys:
        dropped += conn.execute(
            text(f"UPDATE {_PARAMS} SET {sets} WHERE param_key = :key AND ({carried})"),
            {"key": key},
        ).rowcount
        if "alert_state" in present:
            cleared += conn.execute(
                text(
                    f"UPDATE {_PARAMS} SET {band_sets} "
                    "WHERE param_key = :key AND alert_state IN (:high, :critical_high)"
                ),
                {"key": key, "high": _HIGH_BANDS[0], "critical_high": _HIGH_BANDS[1]},
            ).rowcount
    if dropped:
        logger.info("181: dropped the high lines on %d supply tank level(s)", dropped)
    if cleared:
        logger.info("181: cleared the high band on %d supply tank level(s)", cleared)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 181 is forward-only.")


if __name__ == "__main__":
    upgrade()
