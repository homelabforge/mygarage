"""Database configuration and session management."""

import logging
from collections.abc import AsyncGenerator
from pathlib import Path

from sqlalchemy import Connection, event, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import ConnectionPoolEntry

from app.config import settings
from app.utils.pg_session import create_utc_async_engine

logger = logging.getLogger(__name__)


def is_sqlite_url(url: str) -> bool:
    """Whether a database URL is SQLite, by its dialect.

    A substring test took a PostgreSQL URL with "sqlite" in its password or database name for SQLite.
    """
    return make_url(url).get_backend_name() == "sqlite"


# Create async engine with database-specific configuration
# SQLite: aiosqlite pools file connections (AsyncAdaptedQueuePool); the pool settings below are PostgreSQL's
# PostgreSQL/MySQL: Connection pooling settings apply
is_sqlite = is_sqlite_url(settings.database_url)


def _sqlite_connection_pragmas(
    dbapi_connection: DBAPIConnection, connection_record: ConnectionPoolEntry
) -> None:
    """Per-connection SQLite pragmas (runs once per new pooled connection).

    - journal_mode=WAL: concurrent readers + a single writer without
      reader/writer blocking; synchronous=NORMAL is durable and fast under WAL.
    - foreign_keys=ON: SQLite ships with FK enforcement OFF per connection.
      Without it every declared ``ON DELETE CASCADE`` is decorative and bulk
      deletes silently orphan child rows (vehicle delete orphaned all child
      tables until v2.30.1). PG enforces FKs unconditionally; this aligns the
      SQLite engine with the behavior the models already declare.
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def configure_sqlite_engine(async_engine: AsyncEngine) -> None:
    """Attach the standard SQLite pragmas to an async engine.

    Exported so the test suite can configure its own engine identically to
    production — FK-enforcement behavior must not differ between the two.
    """
    event.listens_for(async_engine.sync_engine, "connect")(_sqlite_connection_pragmas)


def sqlite_database_path(url: URL) -> Path | None:
    """The file a SQLite URL opens, as the engine sees it: decoded, and None for in-memory.

    Not for `uri=true` URLs (the database part is then a URI, not a path); no deployment uses one.
    """
    if url.get_backend_name() != "sqlite":
        return None
    return Path(url.database) if url.database and url.database != ":memory:" else None


if is_sqlite:
    # Tune for concurrent writers so the MQTT ingest + scheduler + request
    # paths don't raise "database is locked":
    #   busy_timeout (via connect_args "timeout") makes a writer WAIT up to 30s for
    #   the lock instead of erroring immediately. aiosqlite blocks in its worker
    #   thread, so the event loop is not stalled.
    # Transactions stay under the pysqlite driver's legacy control, which
    # issues an implicit BEGIN only before INSERT, UPDATE or DELETE. A
    # SAVEPOINT issued with no transaction open starts one of its own and its
    # RELEASE commits it, so a `begin_nested()` block that runs first commits
    # its writes on exit, beyond the reach of a later rollback. Code that must
    # stay all-or-nothing across such savepoints opens the transaction first:
    # every import route takes `lock_vehicle_for_write` (a BEGIN IMMEDIATE on
    # SQLite) before its first write for exactly this reason.
    engine = create_async_engine(
        settings.database_url,
        echo=settings.debug,
        future=True,
        # A failed statement's message names its bound values, and the error
        # handlers log that message: a failed settings write would log the secret.
        hide_parameters=True,
        connect_args={"timeout": 30},
    )
    configure_sqlite_engine(engine)

    logger.info("Database engine created for SQLite (WAL, busy_timeout=30s, foreign_keys=ON)")
else:
    # PostgreSQL/MySQL: Use connection pooling for production.
    # PG sessions are pinned to UTC: func.now() defaults land in the session's
    # zone, and a server with a TZ set would store them hours off (RD-6).
    engine = create_utc_async_engine(
        settings.database_url,
        echo=settings.debug,
        future=True,
        hide_parameters=True,  # Bound values stay out of error messages and logs, as above
        pool_size=5,  # Maintain 5 connections in the pool
        max_overflow=10,  # Allow up to 10 additional connections if needed
        pool_timeout=30,  # Wait up to 30 seconds for a connection
        pool_recycle=3600,  # Recycle connections every hour
        pool_pre_ping=True,  # Test connections before use to catch stale connections
    )
    logger.info("Database engine created with connection pooling")

# Create async session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    """Base class for all database models."""

    pass


async def get_db() -> AsyncGenerator[AsyncSession]:
    """
    Dependency function that yields database sessions.

    Route handlers are responsible for calling commit() or rollback() explicitly.
    This provides better transaction control and avoids double-commits.

    Usage:
        @app.get("/items")
        async def get_items(db: AsyncSession = Depends(get_db)):
            # ... do work ...
            await db.commit()  # Explicit commit
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            # Note: No auto-commit here - handlers must commit explicitly
            # This prevents double-commit issues and gives handlers full control
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def refresh_if_expired(db: AsyncSession, instance: Base) -> None:
    """Reload a row a rollback expired, and only then.

    A sync that runs after a save logs its failure and rolls back, which
    expires every row the session holds, and the response or the next step
    still reads them. Nothing to reload otherwise. Not `expired_attributes`:
    relationships that were never loaded sit in it for good.
    """
    if inspect(instance).expired:
        await db.refresh(instance)


def get_db_context():
    """
    Context manager for database sessions outside of request context.

    Usage:
        async with get_db_context() as db:
            # use db here
    """
    return AsyncSessionLocal()


async def init_db():
    """Initialize database tables and run migrations."""
    async with engine.begin() as conn:
        logger.info("Creating database tables...")
        await conn.run_sync(Base.metadata.create_all)
        logger.info("Database tables created successfully")

    # Run migrations using the migration runner
    logger.info("Running database migrations...")
    try:
        # Convert async database URL to sync for migrations. Shared with the
        # maintenance tools under backend/tools/, which need the same mapping.
        from app.utils.db_url import to_sync_url

        sync_url = to_sync_url(settings.database_url)

        # Import and run migration runner
        from app.migrations.runner import run_migrations

        migrations_dir = Path(__file__).parent / "migrations"

        run_migrations(sync_url, migrations_dir)

    except Exception as e:
        logger.error("Migration error: %s", e)
        import traceback

        traceback.print_exc()
        # If the failing migration set FATAL = True, the runner annotates the
        # raised exception with __migration_fatal__. Re-raise so the app does
        # NOT serve requests against a half-migrated schema. Migration 053
        # (metric-canonical storage) opts in to this behaviour.
        if getattr(e, "__migration_fatal__", False):
            raise
        # Otherwise: log-and-continue (preserves the historical behaviour for
        # additive migrations that are safe to run alongside the old schema).

    # Whatever happened above, PG doesn't start until the timestamp repair is in.
    await require_timestamp_repair()
    # Neither dialect starts without cost_estimated, which a failed 161 leaves unadded.
    await require_supply_usage_flag()
    # Nor without the owner backfill: unstamped, every synced reading looks manual.
    await require_reading_owners()
    # Nor without the trailer brake widen: unstamped, every trailer brake write is a 500.
    await require_trailer_brake_axles()
    # Nor without the inspection engine's columns: every reminder read embeds its rule.
    await require_inspection_columns()
    # Nor without the tank blend column: every fuel read selects it.
    await require_tank_ethanol_column()


async def require_timestamp_repair() -> None:
    """On PostgreSQL, refuse to start unless the timestamp repair is stamped (R5b).

    The runner's own handler can't catch everything: its bootstrap and history
    read run outside it, and a non-FATAL failure is logged and shrugged off. The
    app is pinned to UTC, so booting with the repair pending would write UTC rows
    that a later repair then shifts.

    Raises:
        RuntimeError: the stem isn't in ``schema_migrations``, or it can't be read.
    """
    if engine.dialect.name != "postgresql":
        return
    from app.migrations import runner

    stem = runner.TIMESTAMP_REPAIR_STEM
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE migration_name = :stem"),
                {"stem": stem},
            )
            found = result.first()
    except Exception as e:
        raise RuntimeError(
            f"Couldn't check that the PostgreSQL timestamp repair ({stem}) ran, "
            f"so startup stops: {e}"
        ) from e
    if found is None:
        raise RuntimeError(
            f"The PostgreSQL timestamp repair ({stem}) hasn't run, so startup stops. "
            "Fix the migration error logged above and restart."
        )


async def require_supply_usage_flag() -> None:
    """Refuse to start unless ``supply_usages.cost_estimated`` exists (#307).

    Migration 162 adds it and is FATAL, but the runner stops at the first failed
    migration and only a FATAL failure stops startup. A failing 161, which isn't
    FATAL, would leave 162 unrun and the app serving every usage query against a
    column that isn't there. Checked on both dialects.

    Raises:
        RuntimeError: the column is missing, or the table can't be read.
    """

    def columns(sync_conn: Connection) -> set[str]:
        return {c["name"] for c in inspect(sync_conn).get_columns("supply_usages")}

    try:
        async with engine.connect() as conn:
            found = await conn.run_sync(columns)
    except Exception as e:
        raise RuntimeError(
            f"Couldn't check supply_usages for cost_estimated, so startup stops: {e}"
        ) from e
    if "cost_estimated" not in found:
        raise RuntimeError(
            "supply_usages.cost_estimated is missing, so startup stops. Migration "
            "162_add_supply_usage_cost_estimated adds it, and the runner stops at the "
            "first failure: a migration before 162 failed, most likely "
            "161_price_unpriced_supply_usages. Fix the migration error logged above "
            "and restart."
        )


async def require_reading_owners() -> None:
    """Refuse to start unless the reading owner backfill (167) is stamped.

    The app finds a synced reading by its owner column now, not its marker, so
    a database without 167 would treat every synced row as a manual one. 167
    is FATAL, but an earlier non-FATAL failure stops the run before it and
    startup goes on, so this checks the stamp itself. Checked on both dialects.

    Raises:
        RuntimeError: the stem isn't in ``schema_migrations``, or it can't be read.
    """
    from app.migrations import runner

    stem = runner.READING_OWNERS_STEM
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE migration_name = :stem"),
                {"stem": stem},
            )
            found = result.first()
    except Exception as e:
        raise RuntimeError(
            f"Couldn't check that the reading owner backfill ({stem}) ran, so startup stops: {e}"
        ) from e
    if found is None:
        raise RuntimeError(
            f"The reading owner backfill ({stem}) hasn't run, so startup stops. The runner "
            "stops at the first failed migration: fix the migration error logged above "
            "and restart."
        )


async def require_trailer_brake_axles() -> None:
    """Refuse to start unless the trailer brake widen (169) is stamped.

    The API takes middle and single axles, no brakes and SL/SR/ML/MR now, so a
    database still on the narrow CHECKs (and a VARCHAR(5) axle on PG) would
    answer every trailer brake write with a 500. 169 is FATAL, but a non-FATAL
    failure before it (168) stops the run and startup goes on, so this checks
    the stamp itself. Checked on both dialects.

    Raises:
        RuntimeError: the stem isn't in ``schema_migrations``, or it can't be read.
    """
    from app.migrations import runner

    stem = runner.TRAILER_BRAKE_AXLES_STEM
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE migration_name = :stem"),
                {"stem": stem},
            )
            found = result.first()
    except Exception as e:
        raise RuntimeError(
            f"Couldn't check that the trailer brake widen ({stem}) ran, so startup stops: {e}"
        ) from e
    if found is None:
        raise RuntimeError(
            f"The trailer brake widen ({stem}) hasn't run, so startup stops. The runner "
            "stops at the first failed migration: fix the migration error logged above "
            "and restart."
        )


#: Every column the inspection engine reads (#211): (table, column, the migration that adds it).
_INSPECTION_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("vehicle_maintenance_rules", "due_offset_days", "176_add_rule_inspection_state"),
    ("vehicle_maintenance_rules", "due_offset_anchor_date", "176_add_rule_inspection_state"),
    ("vehicle_maintenance_rules", "inspection_pause_reason", "176_add_rule_inspection_state"),
    ("vehicle_reminders", "retest", "177_add_reminder_retest"),
)


async def require_inspection_columns() -> None:
    """Refuse to start unless every inspection engine column exists (#211).

    The model maps them and every reminder read embeds its rule, so a missing
    one turns every reminder request into a 500. Their migrations are FATAL,
    but the runner stops at the first failed migration and only a FATAL
    failure stops startup: a non-FATAL failure before them (174, 175) would
    leave them unrun. Checked on both dialects, in table order, so a database
    missing several names the earliest migration.

    Raises:
        RuntimeError: a column is missing, or its table can't be read.
    """
    await _require_columns(_INSPECTION_COLUMNS, "the inspection engine's columns")


#: The tank blend column every fuel read selects: (table, column, the migration that adds it).
_TANK_ETHANOL_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("fuel_records", "tank_ethanol_pct", "178_add_tank_ethanol"),
)


async def require_tank_ethanol_column() -> None:
    """Refuse to start unless ``fuel_records.tank_ethanol_pct`` exists.

    The model maps it and every fuel read selects it, so without it every
    fill-up request is a 500. 178 is FATAL, but a non-FATAL failure before it
    stops the run and startup goes on, so this checks the column itself, which
    also survives a renumber at merge. Checked on both dialects.

    Raises:
        RuntimeError: the column is missing, or its table can't be read.
    """
    await _require_columns(_TANK_ETHANOL_COLUMNS, "the tank blend column")


async def _require_columns(spec: tuple[tuple[str, str, str], ...], purpose: str) -> None:
    """Raise unless every (table, column, stem) in ``spec`` exists, in order.

    ``purpose`` names what's being checked in the can't-read message. The first
    missing column wins, so list them in migration order.

    Raises:
        RuntimeError: a column is missing, or its table can't be read.
    """
    tables = list(dict.fromkeys(table for table, _column, _stem in spec))

    def columns(sync_conn: Connection) -> dict[str, set[str]]:
        found = inspect(sync_conn)
        return {table: {c["name"] for c in found.get_columns(table)} for table in tables}

    try:
        async with engine.connect() as conn:
            found = await conn.run_sync(columns)
    except Exception as e:
        raise RuntimeError(
            f"Couldn't check {', '.join(tables)} for {purpose}, so startup stops: {e}"
        ) from e
    for table, column, stem in spec:
        if column not in found[table]:
            raise RuntimeError(
                f"{table}.{column} is missing, so startup stops. Migration {stem} adds it, "
                "and the runner stops at the first failure: a migration before it failed. "
                "Fix the migration error logged above and restart."
            )
