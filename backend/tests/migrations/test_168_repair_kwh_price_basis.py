"""Migration 168: EV charges saved per volume move to per kWh where the data shows the price.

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

_EV, _EV2, _EV3, _EV4, _REX, _PHEV, _PETROL, _RV = (
    "EVONEEEEE00000001",
    "EVTWOOOOO00000002",
    "EVTHREEEE00000003",
    "EVFOURRRR00000004",
    "REXELECGA00000005",
    "PHEVGASEL00000006",
    "PETROLGAS00000007",
    "RVPROPANE00000008",
)

_DDL = (
    "CREATE TABLE vehicles (vin VARCHAR(17) PRIMARY KEY, fuel_type VARCHAR(50), "
    "fuel_type_secondary VARCHAR(20))",
    "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "kwh NUMERIC(8, 3), liters NUMERIC(9, 3), propane_liters NUMERIC(9, 3), "
    "cost NUMERIC(12, 2), rebate NUMERIC(12, 2), price_per_unit NUMERIC(13, 4), "
    "price_basis VARCHAR(12))",
)


def _load():
    return load_migration(_NAME)


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        _load().upgrade(conn=conn)


def _run(engine: Engine, sql: str, **params: object) -> None:
    """Seed with raw SQL. Amounts go as text: sqlite3 has no Decimal adapter, and
    both databases read the text into the column's type."""
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def _garage(engine: Engine) -> None:
    with engine.begin() as conn:
        for ddl in _DDL:
            conn.execute(text(ddl))
    for vin, fuel, secondary in (
        (_EV, "electric", None),
        (_EV2, "electric", ""),
        (_EV3, "Electric", None),
        (_EV4, "electric", None),
        (_REX, "electric", "gasoline"),
        (_PHEV, "gasoline", "electric"),
        (_PETROL, "gasoline", None),
        (_RV, "propane_lpg", None),
    ):
        _run(
            engine,
            "INSERT INTO vehicles (vin, fuel_type, fuel_type_secondary) VALUES (:v, :f, :s)",
            v=vin,
            f=fuel,
            s=secondary,
        )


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
    _run(
        engine,
        "INSERT INTO fuel_records (id, vin, kwh, liters, propane_liters, cost, rebate, "
        "price_per_unit, price_basis) VALUES (:id, :vin, :k, :l, :p, :c, :r, :pr, :b)",
        id=rid,
        vin=vin,
        k=kwh,
        l=liters,
        p=propane,
        c=cost,
        r=rebate,
        pr=price,
        b=basis,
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


def _kwh(price: str) -> tuple[str, Decimal, None]:
    return ("per_kwh", Decimal(price), None)


def _volume(price: str, liters: str | None = None) -> tuple[str, Decimal, Decimal | None]:
    return ("per_volume", Decimal(price), None if liters is None else Decimal(liters))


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
    _garage(engine)
    _fill(engine, 1, _EV, kwh="30", cost="7.50", price="0.2500")  # ratio 1: relabelled
    _fill(engine, 2, _EV, kwh="40", cost="5.20", price="0.0343")  # ratio 3.79: US
    _fill(engine, 3, _EV, kwh="20", cost="6.00", price="0.0660")  # ratio 4.545: UK
    _fill(engine, 4, _EV, kwh="40", cost="4.70", rebate="0.50", price="0.0343")  # net + rebate
    _fill(engine, 5, _EV, kwh="40", cost="0.00", rebate="5.20", price="0.0343")  # all rebated
    _fill(engine, 6, _EV, kwh="8", cost="1.21", price="0.0400")  # 1.21 / 8 = 0.15125, a tie
    _fill(engine, 7, _EV, kwh="40", cost="5.20", price="0")  # no price: relabelled
    _fill(engine, 8, _EV, kwh="40", cost="5.20")
    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)
    assert _rows(engine, range(1, 9)) == [
        _kwh("0.2500"),
        _kwh("0.1300"),  # the typed 0.13, not 0.0343 x 3.785 = 0.1298
        _kwh("0.3000"),
        _kwh("0.1300"),
        _kwh("0.1300"),
        _kwh("0.1513"),  # ROUND_HALF_UP, where HALF_EVEN gives 0.1512
        _kwh("0"),
        ("per_kwh", None, None),
    ]
    lines = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("168: fuel record")
    ]
    assert (
        lines[1]
        == "168: fuel record 2 per_volume -> per_kwh, price 0.0343 -> 0.1300 (cost says US gallons)"
    )
    assert lines[6].endswith("(no price)")
    assert any(
        "repaired 8 kWh records (5 prices restored), left 0" in r.getMessage()
        for r in caplog.records
    )


@_BOTH
def test_evidence_counts_within_one_percent_of_a_factor_and_no_further(
    engine_for_migration,
) -> None:
    """Rows 0.8% inside and 1.1% outside each factor, kWh 100. An outside row has
    no vote here (the vehicle's rows disagree), so it stays as it was."""
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    for rid, cost, price in (
        (1, "13.09", "0.0343"),  # US +0.82%
        (2, "12.88", "0.0343"),  # US -0.80%
        (3, "13.13", "0.0343"),  # US +1.12%
        (4, "12.84", "0.0343"),  # US -1.11%
        (5, "30.24", "0.0660"),  # UK +0.79%
        (6, "29.76", "0.0660"),  # UK -0.81%
        (7, "30.33", "0.0660"),  # UK +1.09%
        (8, "29.67", "0.0660"),  # UK -1.11%
        (9, "25.20", "0.2500"),  # litres +0.8%
        (10, "24.80", "0.2500"),  # litres -0.8%
        (11, "25.28", "0.2500"),  # litres +1.12%
        (12, "24.73", "0.2500"),  # litres -1.08%
    ):
        _fill(engine, rid, _EV, kwh="100", cost=cost, price=price)
    _upgrade(engine)
    assert _rows(engine, range(1, 13)) == [
        _kwh("0.1309"),
        _kwh("0.1288"),
        _volume("0.0343"),
        _volume("0.0343"),
        _kwh("0.3024"),
        _kwh("0.2976"),
        _volume("0.0660"),
        _volume("0.0660"),
        _kwh("0.2500"),
        _kwh("0.2500"),
        _volume("0.2500"),
        _volume("0.2500"),
    ]


@_BOTH
def test_a_row_without_evidence_follows_its_vehicle_then_the_instance(
    engine_for_migration, caplog
) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    # _EV's charges say US gallons, _EV2's say litres, _EV4's disagree.
    _fill(engine, 1, _EV, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _EV2, kwh="30", cost="7.50", price="0.2500")
    _fill(engine, 3, _EV4, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 4, _EV4, kwh="30", cost="7.50", price="0.2500")
    # No cost, or a cost that fits nothing.
    _fill(engine, 5, _EV, kwh="40", price="0.0342")  # 0.0342 x 3.785411784 = 0.12946..., rounds up
    _fill(engine, 6, _EV, kwh="40", cost="20.00", price="0.0343")
    _fill(engine, 7, _EV2, kwh="40", price="0.2500")
    _fill(engine, 8, _EV4, kwh="40", price="0.0343")  # its vehicle disagrees, so does everyone
    _fill(engine, 9, _EV3, kwh="40", price="0.0343")  # no rows of its own; everyone disagrees
    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)
    assert _rows(engine, range(5, 10)) == [
        _kwh("0.1295"),
        _kwh("0.1298"),
        _kwh("0.2500"),
        _volume("0.0343"),
        _volume("0.0343"),
    ]
    messages = [r.getMessage() for r in caplog.records]
    assert "168: fuel record 8 left as is, no evidence" in messages
    assert "168: fuel record 9 left as is, no evidence" in messages
    assert any("(this vehicle's other charges say US gallons)" in m for m in messages)


@_BOTH
def test_a_vehicle_with_no_evidence_is_left_when_the_instance_disagrees(
    engine_for_migration,
) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _fill(engine, 1, _EV, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _EV2, kwh="20", cost="6.00", price="0.0660")
    _fill(engine, 3, _EV3, kwh="40", price="0.0343")  # US and UK disagree: left
    _upgrade(engine)
    assert _row(engine, 3) == _volume("0.0343")


@_BOTH
def test_a_vehicle_with_no_evidence_follows_the_instance_when_it_agrees(
    engine_for_migration,
) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _fill(engine, 1, _EV, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _EV2, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 3, _EV3, kwh="20", price="0.0660")  # everyone says US
    _upgrade(engine)
    assert _row(engine, 3) == _kwh("0.2498")  # 0.0660 x 3.785411784


@_BOTH
def test_litres_beside_the_kwh_are_kept_and_need_the_rows_own_evidence(
    engine_for_migration,
) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _fill(engine, 1, _EV, kwh="40", cost="5.20", price="0.0343")  # _EV votes US
    # A pure EV with litres: its own cost decides, its litres stay.
    _fill(engine, 2, _EV, kwh="40", liters="12.5", cost="5.20", price="0.0343")
    _fill(engine, 3, _EV, kwh="40", liters="12.5", price="0.0343")  # no cost: no vote either
    _fill(engine, 4, _EV, kwh="40", liters="12.5", cost="5.20", price="0")
    # Litres on anything else are priced per volume on purpose, whatever the cost says.
    _fill(engine, 5, _REX, kwh="40", liters="12.5", cost="5.20", price="0.0343")
    _fill(engine, 6, _PHEV, kwh="40", liters="12.5", cost="5.20", price="0.0343")
    # A range-extender's charge with no litres is a charge like any other.
    _fill(engine, 7, _REX, kwh="40", cost="5.20", price="0.0343")
    # A blank second fuel and a capitalised fuel type are still a pure EV.
    _fill(engine, 13, _EV2, kwh="40", liters="2", cost="5.20", price="0.0343")
    _fill(engine, 14, _EV3, kwh="40", liters="2", cost="5.20", price="0.0343")
    # A record whose vehicle row is gone still gets repaired on its own cost.
    _fill(engine, 15, "GONEGONEG00000009", kwh="40", cost="5.20", price="0.0343")
    # Never touched: per kWh already, propane, petrol, no kWh.
    _fill(engine, 8, _EV, kwh="40", cost="5.20", price="0.1300", basis="per_kwh")
    _fill(engine, 9, _RV, propane="40", cost="40.00", price="1.0000")
    _fill(engine, 10, _EV, kwh="8", propane="5", cost="10.00", price="0.0343")
    _fill(engine, 11, _PETROL, liters="40", cost="45.60", price="1.1400")
    _fill(engine, 12, _EV, kwh="0", cost="5.20", price="0.0343")
    _upgrade(engine)
    assert _rows(engine, range(13, 16)) == [
        ("per_kwh", Decimal("0.1300"), Decimal("2")),
        ("per_kwh", Decimal("0.1300"), Decimal("2")),
        _kwh("0.1300"),
    ]
    assert _rows(engine, range(2, 13)) == [
        ("per_kwh", Decimal("0.1300"), Decimal("12.5")),
        _volume("0.0343", "12.5"),
        _volume("0", "12.5"),
        _volume("0.0343", "12.5"),
        _volume("0.0343", "12.5"),
        _kwh("0.1300"),
        _kwh("0.1300"),
        _volume("1.0000"),
        _volume("0.0343"),
        _volume("1.1400", "40"),
        _volume("0.0343"),
    ]


@_BOTH
def test_running_it_twice_changes_nothing_more(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _fill(engine, 1, _EV, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _EV, kwh="40", price="0.0343")
    _fill(engine, 3, _EV3, kwh="40", cost="20.00", price="0.0343")
    _fill(engine, 4, _EV2, kwh="30", cost="7.50", price="0.2500")
    _upgrade(engine)
    first = _rows(engine, range(1, 5))
    _upgrade(engine)
    assert _rows(engine, range(1, 5)) == first
    assert first == [_kwh("0.1300"), _kwh("0.1298"), _volume("0.0343"), _kwh("0.2500")]


@_BOTH
def test_a_price_that_would_overflow_is_left_whole(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _fill(engine, 1, _EV, kwh="40", cost="5.20", price="0.0343")
    _fill(engine, 2, _EV, kwh="1", price="999999999.0000")
    _upgrade(engine)
    assert _row(engine, 2) == _volume("999999999.0000")


def test_a_database_without_the_tables_is_left_alone(migration_db) -> None:
    from sqlalchemy import create_engine

    _path, url = migration_db
    engine = create_engine(url)
    try:
        _upgrade(engine)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM sqlite_master")).scalar_one() == 0
    finally:
        engine.dispose()
