"""Migration 175: the one-row revocation generation an SSO sign-in checks.

It makes the table and its row once. A second run keeps the count, since a
sign-in in flight holds the number it read.
"""

import pytest
from sqlalchemy import Engine, text

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "175_auth_revocation_generation"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        load_migration(_NAME).upgrade(conn=conn)


def _rows(engine: Engine) -> list[tuple[int, int]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id, generation FROM auth_revocation_generation ORDER BY id")
        )
        return [(row.id, row.generation) for row in rows]


@_BOTH
def test_creates_the_row(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _upgrade(engine)

    assert _rows(engine) == [(1, 0)]


@_BOTH
def test_a_second_run_keeps_the_count(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _upgrade(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE auth_revocation_generation SET generation = 5 WHERE id = 1"))

    _upgrade(engine)

    assert _rows(engine) == [(1, 5)]
