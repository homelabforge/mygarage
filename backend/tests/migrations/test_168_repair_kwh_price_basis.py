"""Migration 168: EV charges saved per volume move to per kWh where the data proves the price.

The numbers are the bug's own. A US gallon account typed $0.13/kWh for 40 kWh
($5.20) and the form stored 0.13 / 3.785411784 = 0.0343. A UK gallon account
typed $0.30/kWh for 20 kWh ($6.00) and got 0.30 / 4.54609 = 0.0660. A litre
account typed $0.25/kWh for 30 kWh ($7.50) and only the basis was wrong.
"""

import logging
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "168_repair_kwh_price_basis"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)

_A, _B, _C, _D = "VEHICLEAA00000001", "VEHICLEBB00000002", "VEHICLECC00000003", "VEHICLEDD00000004"

#: Only fuel_records: the migration reads no other table.
_DDL = (
    "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "kwh NUMERIC(8, 3), liters NUMERIC(9, 3), propane_liters NUMERIC(9, 3), "
    "cost NUMERIC(12, 2), rebate NUMERIC(12, 2), price_per_unit NUMERIC(13, 4), "
    "price_basis VARCHAR(12))"
)


def _load():
    return load_migration(_NAME)


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        _load().upgrade(conn=conn)


def _table(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(_DDL))


def _fill(
    engine: Engine,
    rid: int,
    vin: str,
    *,
    kwh: str | None = None,
    liters: str | None = None,
    propane: str | None = None,
    cost: str | None = None,
    rebate: str | None = None,
    price: str | None = None,
    basis: str | None = "per_volume",
) -> None:
    """Seed a row. Amounts go as text: sqlite3 has no Decimal adapter, and both
    databases read the text into the column's type."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO fuel_records (id, vin, kwh, liters, propane_liters, cost, rebate, "
                "price_per_unit, price_basis) VALUES (:id, :vin, :k, :l, :p, :c, :r, :pr, :b)"
            ),
            {
                "id": rid,
                "vin": vin,
                "k": kwh,
                "l": liters,
                "p": propane,
                "c": cost,
                "r": rebate,
                "pr": price,
                "b": basis,
            },
        )


def _row(engine: Engine, rid: int) -> tuple[str | None, Decimal | None, Decimal | None]:
    """(basis, price, litres) of one record."""
    with engine.connect() as conn:
        basis, price, liters = conn.execute(
            text("SELECT price_basis, price_per_unit, liters FROM fuel_records WHERE id = :id"),
            {"id": rid},
        ).one()
    return (
        basis,
        None if price is None else Decimal(str(price)),
        None if liters is None else Decimal(str(liters)),
    )


def _rows(engine: Engine, ids: range) -> list[tuple[str | None, Decimal | None, Decimal | None]]:
    return [_row(engine, rid) for rid in ids]


def _kwh(price: str | None, liters: str | None = None) -> tuple:
    return (
        "per_kwh",
        None if price is None else Decimal(price),
        None if liters is None else Decimal(liters),
    )


def _volume(price: str, liters: str | None = None) -> tuple:
    return ("per_volume", Decimal(price), None if liters is None else Decimal(liters))


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("168: fuel record")]


def test_the_migration_is_not_fatal() -> None:
    assert _load().FATAL is False


def test_the_gallon_factors_are_the_apps() -> None:
    from app.utils.units import UnitConverter

    factors = _load()._FACTORS
    assert factors["US gallons"] == UnitConverter.US_GALLONS_TO_LITERS == Decimal("3.785411784")
    assert factors["UK gallons"] == UnitConverter.UK_GALLONS_TO_LITERS == Decimal("4.54609")


@_BOTH
def test_a_rows_own_cost_restores_what_was_typed(engine_for_migration, caplog) -> None:
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    _fill(engine, 1, _A, kwh="30", cost="7.50", price="0.2500")  # litres: relabelled
    _fill(engine, 2, _A, kwh="40", cost="5.20", price="0.0343")  # US
    _fill(engine, 3, _A, kwh="20", cost="6.00", price="0.0660")  # UK
    _fill(engine, 4, _A, kwh="40", cost="4.70", rebate="0.50", price="0.0343")  # net + rebate
    _fill(engine, 5, _A, kwh="40", cost="0.00", rebate="5.20", price="0.0343")  # all rebated
    _fill(engine, 6, _A, kwh="8", cost="1.21", price="0.0400")  # 1.21 / 8 = 0.15125, a tie
    _fill(engine, 7, _A, kwh="3.2", cost="0.42", price="0.0343")  # a small session, cent rounding
    _fill(engine, 8, _A, kwh="40", cost="5.20", price="0")  # no price: relabelled
    _fill(engine, 9, _A, kwh="40", cost="5.20")
    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)
    assert _rows(engine, range(1, 10)) == [
        _kwh("0.2500"),
        _kwh("0.1300"),  # what was typed, not 0.0343 x 3.785 = 0.1298
        _kwh("0.3000"),
        _kwh("0.1300"),
        _kwh("0.1300"),
        _kwh("0.1513"),  # ROUND_HALF_UP, where HALF_EVEN gives 0.1512
        _kwh("0.1313"),  # 0.42 / 3.2
        _kwh("0"),
        _kwh(None),
    ]
    lines = _lines(caplog)
    assert lines[1] == (
        "168: fuel record 2 per_volume -> per_kwh, price 0.0343 -> 0.1300 (cost says US gallons)"
    )
    assert lines[7].endswith("(no price)")
    summary = [r.getMessage() for r in caplog.records if "repaired" in r.getMessage()]
    assert summary == ["168: repaired 9 kWh records (6 prices restored), left 0 as they were"]


@_BOTH
def test_own_evidence_is_the_rounding_the_stored_numbers_carry(engine_for_migration) -> None:
    """kWh 100: the band is half a cent plus 100 x f x 0.00005 (0.0239 for US,
    0.0277 for UK, 0.01 for litres). Each factor gets a row just inside and one
    just outside; the vehicle's own rows disagree, so an outside row is left."""
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    for rid, cost, price in (
        (1, "13.00", "0.0343"),  # US: 12.98396 + 0.016
        (2, "12.97", "0.0343"),  # US: - 0.014
        (3, "13.01", "0.0343"),  # US: + 0.026, outside
        (4, "12.96", "0.0343"),  # US: - 0.02396, just outside 0.023927
        (5, "30.03", "0.0660"),  # UK: 30.0042 + 0.026
        (6, "29.98", "0.0660"),  # UK: - 0.024
        (7, "30.04", "0.0660"),  # UK: + 0.036, outside
        (8, "29.97", "0.0660"),  # UK: - 0.034, outside
        (9, "25.01", "0.2500"),  # litres: + 0.01, the edge itself
        (10, "24.99", "0.2500"),  # litres: - 0.01
        (11, "25.02", "0.2500"),  # litres: + 0.02, outside
        (12, "38.00", "0.2500"),  # 3.8x the energy price: a fee, not a gallon
    ):
        _fill(engine, rid, _A, kwh="100", cost=cost, price=price)
    _upgrade(engine)
    assert _rows(engine, range(1, 13)) == [
        _kwh("0.1300"),
        _kwh("0.1297"),
        _volume("0.0343"),
        _volume("0.0343"),
        _kwh("0.3003"),
        _kwh("0.2998"),
        _volume("0.0660"),
        _volume("0.0660"),
        _kwh("0.2500"),
        _kwh("0.2500"),
        _volume("0.2500"),
        _volume("0.2500"),
    ]


@_BOTH
def test_a_row_without_evidence_follows_two_agreeing_rows_of_its_vehicle(
    engine_for_migration, caplog
) -> None:
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    # _A: two rows say US. _B: one row says US. _C: one US, one litres. _D: none.
    _fill(engine, 1, _A, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _A, kwh="20", cost="2.60", price="0.0343")
    _fill(engine, 3, _B, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 4, _C, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 5, _C, kwh="30", cost="7.50", price="0.2500")
    # No cost, or a cost that fits nothing (cost NULL beside a rebate is no cost).
    _fill(engine, 6, _A, kwh="40", price="0.0342")  # 0.0342 x 3.785411784 = 0.12946..., up
    _fill(engine, 7, _A, kwh="40", cost="20.00", price="0.0343")
    _fill(engine, 8, _A, kwh="40", rebate="5.20", price="0.0343")
    _fill(engine, 9, _B, kwh="40", price="0.0343")  # one voter isn't enough
    _fill(engine, 10, _C, kwh="40", price="0.0343")  # its voters disagree
    _fill(engine, 11, _D, kwh="40", price="0.0343")  # no instance-wide vote
    _fill(engine, 12, _A, kwh="10", cost="1.30", price="0.0343")  # a third US row, after the rest
    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)
    assert _rows(engine, range(6, 12)) == [
        _kwh("0.1295"),
        _kwh("0.1298"),
        _kwh("0.1298"),
        _volume("0.0343"),
        _volume("0.0343"),
        _volume("0.0343"),
    ]
    lines = _lines(caplog)
    for rid in (9, 10, 11):
        assert f"168: fuel record {rid} left as is, no evidence" in lines
    # Written and logged in id order, voted rows among the rest.
    changed = [int(line.split()[3]) for line in lines if "->" in line]
    assert changed == [1, 2, 3, 4, 5, 6, 7, 8, 12]
    assert any("(this vehicle's other charges say US gallons)" in line for line in lines)


@_BOTH
def test_a_row_with_litres_is_left_and_doesnt_vote(engine_for_migration, caplog) -> None:
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    # _A has one US voter; its second US row has litres, so it can't make two.
    _fill(engine, 1, _A, kwh="40", cost="5.20", price="0.0343")
    # Litres beside the kWh: a 30 L fill at 1.20 that fits 30 kWh x 1.20 too.
    _fill(engine, 2, _D, kwh="30", liters="30", cost="36.00", price="1.2000")
    _fill(engine, 3, _A, kwh="40", liters="12.5", cost="5.20", price="0.0343")
    _fill(engine, 4, _A, kwh="40", liters="12.5", cost="5.20", price="0")
    _fill(engine, 5, _A, kwh="40", price="0.0343")  # one voter, the litres row doesn't count
    _fill(engine, 6, _B, kwh="40", liters="0", cost="5.20", price="0.0343")  # 0 L is no litres
    _fill(engine, 15, _B, kwh="40", propane="0", cost="5.20", price="0.0343")  # 0 propane: none
    # A paid total of 0 is no evidence, even where it would fit litres alone.
    _fill(engine, 16, _D, kwh="50", cost="0.00", price="0.0001")
    _fill(engine, 17, _D, kwh="10", liters="5", cost="1.00", price="0.1000")  # left, after 16
    # Never touched, even where the cost (or _C's two US votes) would fit: per kWh
    # already, per tank, propane alone or beside kWh, petrol, no kWh.
    _fill(engine, 7, _C, kwh="40", cost="5.20", price="0.0343", basis="per_kwh")
    _fill(engine, 8, _C, propane="40", cost="40.00", price="1.0000")
    _fill(engine, 9, _C, kwh="40", propane="5", cost="5.20", price="0.0343")
    _fill(engine, 10, _C, liters="40", cost="45.60", price="1.1400")
    _fill(engine, 11, _C, kwh="0", price="0.0343")
    _fill(engine, 12, _C, kwh="40", cost="5.20", price="0.0343", basis="per_tank")
    _fill(engine, 13, _C, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 14, _C, kwh="20", cost="2.60", price="0.0343")
    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)
    assert _rows(engine, range(2, 13)) == [
        _volume("1.2000", "30"),
        _volume("0.0343", "12.5"),
        _volume("0", "12.5"),
        _volume("0.0343"),
        _kwh("0.1300", "0"),
        ("per_kwh", Decimal("0.0343"), None),
        _volume("1.0000"),
        _volume("0.0343"),
        _volume("1.1400", "40"),
        _volume("0.0343"),
        ("per_tank", Decimal("0.0343"), None),
    ]
    assert _rows(engine, range(15, 18)) == [
        _kwh("0.1300"),
        _volume("0.0001"),
        _volume("0.1000", "5"),
    ]
    lines = _lines(caplog)
    assert "168: fuel record 2 left as is, litres beside the kWh, its price can be per litre" in (
        lines
    )
    # Left rows are logged in id order, whichever pass left them.
    left = [int(line.split()[3]) for line in lines if "left as is" in line]
    assert left == [2, 3, 4, 5, 16, 17]


@_BOTH
def test_a_row_that_would_overflow_is_left_and_doesnt_vote(engine_for_migration) -> None:
    """Codex's case: an overflowing voter that counted would, on a second run once
    its opposing voter was repaired away, reprice a row the first run left."""
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    # Two US rows whose typed price (cost / kWh) won't fit NUMERIC(13, 4).
    _fill(engine, 1, _A, kwh="0.001", cost="1135623.54", price="300000000.0000")
    _fill(engine, 2, _A, kwh="0.001", cost="1135623.54", price="300000000.0000")
    _fill(engine, 3, _A, kwh="30", cost="7.50", price="0.2500")  # a litres voter
    _fill(engine, 4, _A, kwh="40", price="0.0343")  # nothing of its own
    _upgrade(engine)
    first = _rows(engine, range(1, 5))
    assert first == [
        _volume("300000000.0000"),
        _volume("300000000.0000"),
        _kwh("0.2500"),
        _volume("0.0343"),
    ]
    _upgrade(engine)
    assert _rows(engine, range(1, 5)) == first


@_BOTH
def test_a_voted_price_that_would_overflow_is_left(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    _fill(engine, 1, _A, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _A, kwh="20", cost="2.60", price="0.0343")
    _fill(engine, 3, _A, kwh="1", price="999999999.0000")
    _upgrade(engine)
    assert _row(engine, 3) == _volume("999999999.0000")


@_BOTH
def test_running_it_twice_changes_nothing_more(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    _fill(engine, 1, _A, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _A, kwh="20", cost="2.60", price="0.0343")
    _fill(engine, 3, _A, kwh="40", price="0.0343")
    _fill(engine, 4, _B, kwh="40", cost="20.00", price="0.0343")
    _fill(engine, 5, _B, kwh="30", cost="7.50", price="0.2500")
    _upgrade(engine)
    first = _rows(engine, range(1, 6))
    _upgrade(engine)
    assert _rows(engine, range(1, 6)) == first
    assert first == [
        _kwh("0.1300"),
        _kwh("0.1300"),
        _kwh("0.1298"),
        _volume("0.0343"),
        _kwh("0.2500"),
    ]


def test_a_database_without_the_table_is_left_alone(migration_db) -> None:
    from sqlalchemy import create_engine

    _path, url = migration_db
    engine = create_engine(url)
    try:
        _upgrade(engine)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM sqlite_master")).scalar_one() == 0
    finally:
        engine.dispose()


@_BOTH
def test_a_total_that_fits_two_factors_is_no_evidence(engine_for_migration, caplog) -> None:
    """A few cents can fit both gallons. Such a row isn't repaired on its cost and
    doesn't vote, but it follows a vote like any row without evidence."""
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    # Codex's case: 20 kWh at 0.0001 paying 0.01 fits US (0.0076) and UK (0.0091).
    _fill(engine, 1, _A, kwh="20", cost="0.01", price="0.0001")
    _fill(engine, 2, _A, kwh="20", cost="0.01", price="0.0001")
    _fill(engine, 3, _A, kwh="40", price="0.0660")  # typed 0.30 on a UK gallon
    # Fable's UK account: two 0.02 sessions at 0.0099 fit both gallons.
    _fill(engine, 4, _B, kwh="0.5", cost="0.02", price="0.0099")
    _fill(engine, 5, _B, kwh="0.4", cost="0.02", price="0.0099")
    _fill(engine, 6, _B, kwh="40", price="0.0660")
    # _C: two clear US rows, and an ambiguous one that follows them.
    _fill(engine, 7, _C, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 8, _C, kwh="20", cost="2.60", price="0.0343")
    _fill(engine, 9, _C, kwh="20", cost="0.01", price="0.0001")
    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)
    assert _rows(engine, range(1, 10)) == [
        _volume("0.0001"),
        _volume("0.0001"),
        _volume("0.0660"),
        _volume("0.0099"),
        _volume("0.0099"),
        _volume("0.0660"),
        _kwh("0.1300"),
        _kwh("0.1300"),
        _kwh("0.0004"),  # 0.0001 x 3.785411784, the vehicle's unit
    ]
    assert "168: fuel record 3 left as is, no evidence" in _lines(caplog)


@_BOTH
def test_a_price_at_the_columns_maximum_fits(engine_for_migration) -> None:
    """NUMERIC(13, 4) holds 999999999.9999. A litres row (own cost or vote) keeps
    its price, so one stored at the maximum is relabelled. A voted US price lands
    on 999999999.9998 (fits) or 1000000000.0002 (left): with a 4-place price and
    these factors, no price restores to exactly the maximum or one step over."""
    _dialect, engine, _url = engine_for_migration
    _table(engine)
    _fill(engine, 1, _A, kwh="0.001", cost="1000000.00", price="999999999.9999")  # own: litres
    _fill(engine, 2, _B, kwh="30", cost="7.50", price="0.2500")
    _fill(engine, 3, _B, kwh="20", cost="5.00", price="0.2500")
    _fill(engine, 4, _B, kwh="1", price="999999999.9999")  # voted litres
    _fill(engine, 5, _C, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 6, _C, kwh="20", cost="2.60", price="0.0343")
    _fill(engine, 7, _C, kwh="1", price="264172052.3581")  # voted US: 999999999.9998
    _fill(engine, 8, _C, kwh="1", price="264172052.3582")  # voted US: 1000000000.0002
    _upgrade(engine)
    assert _row(engine, 1) == _kwh("999999999.9999")
    assert _row(engine, 4) == _kwh("999999999.9999")
    assert _row(engine, 7) == _kwh("999999999.9998")
    assert _row(engine, 8) == _volume("264172052.3582")
