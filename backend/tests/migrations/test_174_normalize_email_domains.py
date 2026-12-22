"""Migration 174: stored account emails get the domain spelling a new one would.

Accounts saved before the domain was normalized can hold ``bob@Example.COM``.
This stores each one normalized, once. Twins, rows that normalize to the same
address, end up with one exact holder at most, and the logs only name ids.
"""

import logging

import pytest
from sqlalchemy import Engine, event, text

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "174_normalize_email_domains"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)

# username only makes the table wider than its email index, like the real one.
# Then SQLite reads that index, in spelling order, unless the query asks for ids.
_DDL = (
    "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(255) NOT NULL UNIQUE, "
    "username VARCHAR(50))"
)

# id: (stored before, stored after)
_ROWS = {
    1: ("Bob@Example.COM", "Bob@example.com"),
    2: ("x@XN--BCHER-KVA.de", "x@bücher.de"),
    3: ("admin@LOCALHOST", "admin@localhost"),
    4: ("carol@example.com", "carol@example.com"),
    9: ("Support@EXAMPLE.COM", "support@example.com"),  # RFC 2142 role name, as EmailStr does
    10: ("admin@İNTRANET", "admin@İntranet"),  # the validator refuses it, the fallback lowers ASCII
}
_BEFORE = {user_id: before for user_id, (before, _after) in _ROWS.items()}
_AFTER = {user_id: after for user_id, (_before, after) in _ROWS.items()}

# 6 already holds dan's normal spelling; nobody holds eve's.
_TWINS = {5: "dan@Example.com", 6: "dan@example.com", 7: "eve@EXAMPLE.com", 8: "eve@Example.COM"}


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        load_migration(_NAME).upgrade(conn=conn)


def _users(engine: Engine, emails: dict[int, str]) -> None:
    with engine.begin() as conn:
        conn.execute(text(_DDL))
        for user_id, email in emails.items():
            conn.execute(
                text("INSERT INTO users (id, email) VALUES (:id, :email)"),
                {"id": user_id, "email": email},
            )


def _emails(engine: Engine) -> dict[int, str]:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT id, email FROM users ORDER BY id")).all())


def _exact_holders(engine: Engine, email: str) -> list[int]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id FROM users WHERE email = :email ORDER BY id"), {"email": email}
        )
        return list(rows.scalars())


def _updates_during_upgrade(engine: Engine) -> int:
    """Run it and count the UPDATE statements it sends."""
    statements: list[str] = []

    def _record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        _upgrade(engine)
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    return sum(1 for s in statements if s.lstrip().upper().startswith("UPDATE"))


def _logged(caplog: pytest.LogCaptureFixture, level: int | None = None) -> list[str]:
    """The migration's own log lines, at one level or all of them."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _NAME and (level is None or r.levelno == level)
    ]


@_BOTH
def test_normalizes_each_address(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    _dialect, engine, _url = engine_for_migration
    _users(engine, _BEFORE)
    with caplog.at_level(logging.INFO):
        _upgrade(engine)

    assert _emails(engine) == _AFTER
    infos = _logged(caplog, logging.INFO)
    assert len(infos) == 1, infos
    assert "5 account emails" in infos[0]
    assert "[1, 2, 3, 9, 10]" in infos[0]
    assert _logged(caplog, logging.WARNING) == []


@_BOTH
def test_near_twins_keep_one_holder(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    _dialect, engine, _url = engine_for_migration
    _users(engine, _TWINS)
    with caplog.at_level(logging.INFO):
        _upgrade(engine)

    assert _emails(engine) == {
        5: "dan@Example.com",
        6: "dan@example.com",
        7: "eve@example.com",
        8: "eve@Example.COM",
    }
    assert _exact_holders(engine, "eve@example.com") == [7]
    assert _exact_holders(engine, "dan@example.com") == [6]

    warnings = _logged(caplog, logging.WARNING)
    assert len(warnings) == 2, warnings
    (dan,) = [w for w in warnings if "[5, 6]" in w]
    (eve,) = [w for w in warnings if "[7, 8]" in w]
    assert "user 6 already has" in dan
    assert "took" not in dan
    assert "user 7 took" in eve
    infos = _logged(caplog, logging.INFO)
    assert len(infos) == 1, infos
    assert "[7]" in infos[0]
    assert not any("@" in message for message in _logged(caplog))


@_BOTH
def test_leaves_a_non_bare_address_alone(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    """A display name or a lookalike domain would fold onto 13's address, so neither is promoted.

    Both sort below 13, so promoting either would take the address from it.
    """
    _dialect, engine, _url = engine_for_migration
    rows = {
        11: "Evil <x@Example.com>",
        12: "x@ｅｘａｍｐｌｅ.com",  # fullwidth domain
        13: "x@EXAMPLE.com",
    }
    _users(engine, rows)
    with caplog.at_level(logging.INFO):
        _upgrade(engine)

    assert _emails(engine) == {11: rows[11], 12: rows[12], 13: "x@example.com"}
    warnings = _logged(caplog, logging.WARNING)
    assert len(warnings) == 1, warnings
    assert "[11, 12]" in warnings[0]
    infos = _logged(caplog, logging.INFO)
    assert len(infos) == 1, infos
    assert "[13]" in infos[0]
    assert not any("@" in message for message in _logged(caplog))


@_BOTH
def test_normalizes_punycode_and_greek_spellings(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    """A Unicode local part with an A-label domain, and Greek capitals, are bare and normalized.

    A final sigma is another letter, so 16 keeps its spelling and stays its own address.
    """
    _dialect, engine, _url = engine_for_migration
    rows = {
        14: ("\u00f1@XN--BCHER-KVA.de", "\u00f1@b\u00fccher.de"),
        15: ("x@\u039a\u039f\u03a3-1.gr", "x@\u03ba\u03bf\u03c3-1.gr"),  # Greek capitals KOS
        16: ("x@\u03ba\u03bf\u03c2-1.gr", "x@\u03ba\u03bf\u03c2-1.gr"),  # ends in a final sigma
    }
    _users(engine, {user_id: before for user_id, (before, _after) in rows.items()})
    with caplog.at_level(logging.INFO):
        _upgrade(engine)

    assert _emails(engine) == {user_id: after for user_id, (_before, after) in rows.items()}
    assert _logged(caplog, logging.WARNING) == []
    infos = _logged(caplog, logging.INFO)
    assert len(infos) == 1, infos
    assert "[14, 15]" in infos[0]


@_BOTH
def test_second_run_writes_nothing(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    _dialect, engine, _url = engine_for_migration
    _users(engine, _BEFORE)
    assert _updates_during_upgrade(engine) == 5
    with caplog.at_level(logging.INFO):
        updates = _updates_during_upgrade(engine)

    assert updates == 0
    assert _emails(engine) == _AFTER
    assert _logged(caplog, logging.WARNING) == []


@_BOTH
def test_second_run_over_twins_writes_nothing(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """The twins warn again, which is fine: the runner never re-runs a stamped migration."""
    _dialect, engine, _url = engine_for_migration
    _users(engine, _TWINS)
    assert _updates_during_upgrade(engine) == 1
    after_first = _emails(engine)

    assert _updates_during_upgrade(engine) == 0
    assert _emails(engine) == after_first


@_BOTH
def test_no_users_table(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _upgrade(engine)
