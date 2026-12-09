"""Let the brake tables take trailers: middle and single axles, no brakes, and SL/SR/ML/MR.

brake_axles.axle takes 'middle' and 'single', and widens to VARCHAR(6) since
both are six letters. brake_axles.brake_type takes 'none', for a trailer axle
with no brakes. brake_jobs.brake_type stays disc or drum: a job is always on
braked corners. The position CHECK on brake_jobs, brake_measurements and
brake_reminder_marks takes SL, SR, ML and MR. Every CHECK keeps its name.

FATAL: the API takes these values now, so a widen that failed quietly would
turn every trailer brake write into a 500. Idempotent: a CHECK that already
lists the new value is left alone, so a rerun changes nothing.

PostgreSQL drops every narrow CHECK, found by name or by its definition, adds
ours back, and widens the axle column the way 110 does. SQLite can't alter a
CHECK, so the tables are rebuilt from their own DDL with the IN-lists swapped
and the axle declared VARCHAR(6), the way 154 does it, AUTOINCREMENT counter
carried over and all.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.engine.reflection import Inspector

FATAL = True

logger = logging.getLogger(__name__)

_TABLES = ("brake_axles", "brake_jobs", "brake_measurements", "brake_reminder_marks")
_AXLE_WIDTH = 6

# The axle column's declared type, wherever it sits in the DDL.
_AXLE_COLUMN_RE = re.compile(r'((?<![\w"])"?axle"?\s+VARCHAR\s*\(\s*)(\d+)(\s*\))', re.IGNORECASE)


@dataclass(frozen=True)
class _Swap:
    """One CHECK IN-list to widen.

    `old` is on every list there is to widen and `new` only on a wide one, so a
    list with `old` and without `new` is narrow.
    """

    column: str
    values: str
    old: str
    new: str

    def regex(self) -> re.Pattern[str]:
        """The IN-list, inline the way 131 wrote it or table-level the way create_all does.

        The list has no nested parens, so [^)]* stops at its end.
        """
        return re.compile(rf'(CHECK\s*\(\s*"?{self.column}"?\s+IN\s*\()([^)]*)(\))', re.IGNORECASE)


_POSITION = _Swap(
    "position", "'FL', 'FR', 'RL', 'RR', 'F', 'R', 'SL', 'SR', 'ML', 'MR'", "'FL'", "'SL'"
)
_AXLE = _Swap("axle", "'front', 'middle', 'rear', 'single'", "'front'", "'single'")
_AXLE_TYPE = _Swap("brake_type", "'disc', 'drum', 'none'", "'disc'", "'none'")

# brake_jobs has a brake_type CHECK too, but it stays disc or drum.
_SWAPS: dict[str, tuple[_Swap, ...]] = {
    "brake_axles": (_AXLE, _AXLE_TYPE),
    "brake_jobs": (_POSITION,),
    "brake_measurements": (_POSITION,),
    "brake_reminder_marks": (_POSITION,),
}


@dataclass(frozen=True)
class _Rebuild:
    """One SQLite table to rebuild: its new DDL and the indexes to put back."""

    table: str
    ddl: str
    index_sqls: list[str]


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Let the brake tables take trailer axles, no brakes and the trailer corners."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()
    insp = inspect(engine)
    tables = [t for t in _TABLES if insp.has_table(t)]
    if not tables:
        return
    if engine.dialect.name == "postgresql":
        _upgrade_pg(engine, insp, tables)
    else:
        _upgrade_sqlite(engine, tables)


def _pg_checks(conn: Connection, table: str, swap: _Swap) -> list[tuple[str, str]]:
    """Every CHECK on the swap's column as (name, definition), by name or by definition."""
    rows = conn.execute(
        text(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = CAST(:table AS regclass) AND contype = 'c' "
            "AND (conname = :name OR pg_get_constraintdef(oid) LIKE :column) "
            "ORDER BY conname"
        ),
        {"table": table, "name": f"check_{table}_{swap.column}", "column": f"%{swap.column}%"},
    ).all()
    return [(r[0], r[1]) for r in rows]


def _swap_pg(conn: Connection, table: str, swap: _Swap) -> None:
    found = _pg_checks(conn, table, swap)
    # A CHECK that only mentions the column (say, not blank) isn't ours to drop.
    narrow = [
        name for name, definition in found if swap.old in definition and swap.new not in definition
    ]
    if not narrow:
        return
    # Any one of them left narrow would still refuse the new values, so all of them go.
    for name in narrow:
        conn.execute(text(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"'))
    target = f"check_{table}_{swap.column}"
    if target in narrow or target not in {name for name, _ in found}:
        conn.execute(
            text(
                f"ALTER TABLE {table} ADD CONSTRAINT {target} "
                f"CHECK ({swap.column} IN ({swap.values}))"
            )
        )
    logger.info("Widened the %s CHECK on %s", swap.column, table)


def _upgrade_pg(engine: Engine, insp: Inspector, tables: list[str]) -> None:
    width = None
    if "brake_axles" in tables:
        columns = {c["name"]: c for c in insp.get_columns("brake_axles")}
        if "axle" in columns:
            width = getattr(columns["axle"]["type"], "length", None)
    with engine.begin() as conn:
        # No width means unbounded, which already fits.
        if width is not None and width < _AXLE_WIDTH:
            conn.execute(
                text(f"ALTER TABLE brake_axles ALTER COLUMN axle TYPE VARCHAR({_AXLE_WIDTH})")
            )
            logger.info("Widened brake_axles.axle to VARCHAR(%d)", _AXLE_WIDTH)
        for table in tables:
            for swap in _SWAPS[table]:
                _swap_pg(conn, table, swap)


def _widen_lists(ddl: str, table: str, swap: _Swap) -> str:
    """The DDL with every narrow IN-list for the swap's column widened."""
    regex = swap.regex()
    if not regex.search(ddl):
        if swap.old in ddl:
            # There's a CHECK on that column but not one we can read. Skipping
            # it would leave the new values refused, so stop here instead.
            raise RuntimeError(f"169: can't find the {swap.column} IN-list to widen on {table}")
        return ddl
    # Widen every narrow one: a second narrow CHECK would still turn them away.
    return regex.sub(
        lambda m: (
            m.group(0) if swap.new in m.group(2) else f"{m.group(1)}{swap.values}{m.group(3)}"
        ),
        ddl,
    )


def _plan_sqlite(conn: Connection, table: str) -> _Rebuild | None:
    """What rebuilding `table` takes, or None when its DDL already takes the trailer values."""
    ddl = conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).scalar()
    if not ddl:
        return None
    new_ddl = ddl
    for swap in _SWAPS[table]:
        new_ddl = _widen_lists(new_ddl, table, swap)
    if table == "brake_axles":
        # SQLite doesn't hold a value to the width, but create_all says 6.
        new_ddl = _AXLE_COLUMN_RE.sub(
            lambda m: f"{m.group(1)}{max(int(m.group(2)), _AXLE_WIDTH)}{m.group(3)}", new_ddl
        )
    if new_ddl == ddl:
        return None
    new_ddl, renamed = re.subn(
        rf'CREATE\s+TABLE\s+"?{table}"?(?=\s*\()',
        f'CREATE TABLE "{table}_new"',
        new_ddl,
        count=1,
        flags=re.IGNORECASE,
    )
    if not renamed:
        raise RuntimeError(f"169: can't read the CREATE TABLE for {table}")
    index_sqls = [
        r[0]
        for r in conn.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
            "AND sql IS NOT NULL",
            (table,),
        ).fetchall()
    ]
    return _Rebuild(table, new_ddl, index_sqls)


def _fk_violations(cur: sqlite3.Cursor, tables: list[str]) -> set[tuple[object, ...]]:
    out: set[tuple[object, ...]] = set()
    for table in tables:
        out |= {tuple(r) for r in cur.execute(f"PRAGMA foreign_key_check({table})").fetchall()}
    return out


def _rebuild(cur: sqlite3.Cursor, plan: _Rebuild) -> None:
    table, new = plan.table, f"{plan.table}_new"
    cur.execute(f"DROP TABLE IF EXISTS {new}")
    cur.execute(plan.ddl)
    cur.execute(f"INSERT INTO {new} SELECT * FROM {table}")
    # The copy leaves the new table's counter at the highest id it copied (0 if
    # none), so put the old counter back. The INSERT is only for a SQLite that
    # skips that row. Never INSERT OR REPLACE: no unique key, it'd add a row.
    has_sequence = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    old_seq = (
        cur.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        if has_sequence
        else None
    )
    if old_seq is not None:
        updated = cur.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?", (old_seq[0], new)
        ).rowcount
        if updated == 0:
            cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (new, old_seq[0]))
    cur.execute(f"DROP TABLE {table}")
    cur.execute(f"ALTER TABLE {new} RENAME TO {table}")
    for isql in plan.index_sqls:
        cur.execute(isql)


def _upgrade_sqlite(engine: Engine, tables: list[str]) -> None:
    with engine.connect() as conn:
        plans = [p for p in (_plan_sqlite(conn, t) for t in tables) if p is not None]
    if not plans:
        return

    raw = engine.raw_connection()
    try:
        dbapi = raw.driver_connection
        assert isinstance(dbapi, sqlite3.Connection)
        prev_iso = dbapi.isolation_level
        dbapi.isolation_level = None  # we run the transaction ourselves
        cur = dbapi.cursor()
        # foreign_keys can't change inside a transaction, so it goes first.
        # With it off, dropping brake_jobs doesn't cascade into its measurements.
        cur.execute("PRAGMA foreign_keys=OFF")
        cur.execute("BEGIN")
        try:
            # Only complain about orphans the rebuild made, not ones already there.
            before = _fk_violations(cur, tables)
            for plan in plans:
                _rebuild(cur, plan)
            new_violations = _fk_violations(cur, tables) - before
            if new_violations:
                raise RuntimeError(f"169: FK violations after the rebuild: {new_violations}")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            cur.execute("PRAGMA foreign_keys=ON")
            dbapi.isolation_level = prev_iso
    finally:
        raw.close()
    for plan in plans:
        logger.info("Rebuilt %s to take the trailer values", plan.table)


def downgrade() -> None:  # pragma: no cover
    """Forward-only: narrowing it back would refuse every trailer row."""
    raise NotImplementedError("Migration 169 is forward-only.")


if __name__ == "__main__":
    upgrade()
