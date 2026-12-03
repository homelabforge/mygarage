"""Migration 168: EV charges saved per volume move to per kWh, with a divided price restored.

The numbers are the bug's own. A US gallon account typed $0.13/kWh for 40 kWh
($5.20) and the form stored 0.13 / 3.785411784 = 0.0343. A UK gallon account
typed $0.30/kWh for 20 kWh ($6.00) and got 0.30 / 4.54609 = 0.0660. A litre
account typed $0.25/kWh for 30 kWh ($7.50) and only the basis was wrong.
"""

import logging
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text

from app.utils.default_unit_prefs import UK_IMPERIAL_PRESET
from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "168_repair_kwh_price_basis"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)

#: The stored price on each account, and what the person typed, as the migration rounds it.
_US_STORED, _US_TYPED = "0.0343", Decimal("0.1298")  # 0.0343 * 3.785411784 = 0.12984...
_UK_STORED, _UK_TYPED = "0.0660", Decimal("0.3000")  # 0.0660 * 4.54609 = 0.30004...


def _load():
    return load_migration(_NAME)


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        _load().upgrade(conn=conn)


_DDL = (
    "CREATE TABLE users (id INTEGER PRIMARY KEY, unit_preference VARCHAR(20) NOT NULL, "
    "unit_volume VARCHAR(12))",
    "CREATE TABLE settings (key VARCHAR(50) PRIMARY KEY, value TEXT)",
    "CREATE TABLE vehicles (vin VARCHAR(17) PRIMARY KEY, fuel_type VARCHAR(50), "
    "fuel_type_secondary VARCHAR(20), user_id INTEGER)",
    "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "kwh NUMERIC(8, 3), liters NUMERIC(9, 3), propane_liters NUMERIC(9, 3), "
    "cost NUMERIC(12, 2), rebate NUMERIC(12, 2), price_per_unit NUMERIC(13, 4), "
    "price_basis VARCHAR(12))",
)

# One owner per volume unit: metric is litres, imperial is US gallons, and an
# imperial account with the UK override is UK gallons.
_LITRES, _US, _UK = 1, 2, 3
_EV_L, _EV_US, _EV_UK, _PHEV, _PETROL, _RV = (
    "EVLITRES000000001",
    "EVUSGALS000000002",
    "EVUKGALS000000003",
    "PHEVUSGA000000004",
    "PETROLUS000000005",
    "RVPROPAN000000006",
)


def _run(engine: Engine, sql: str, **params: object) -> None:
    """Seed with raw SQL. Amounts go as text: sqlite3 has no Decimal adapter, and
    both databases read the text into the column's type."""
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def _garage(engine: Engine) -> None:
    with engine.begin() as conn:
        for ddl in _DDL:
            conn.execute(text(ddl))
    for uid, preference, volume in (
        (_LITRES, "metric", None),
        (_US, "imperial", None),
        (_UK, "imperial", "gal_uk"),
    ):
        _run(
            engine,
            "INSERT INTO users (id, unit_preference, unit_volume) VALUES (:id, :p, :v)",
            id=uid,
            p=preference,
            v=volume,
        )
    for vin, fuel, secondary, owner in (
        (_EV_L, "electric", None, _LITRES),
        (_EV_US, "electric", "", _US),
        (_EV_UK, "electric", None, _UK),
        (_PHEV, "gasoline", "electric", _US),
        (_PETROL, "gasoline", None, _US),
        (_RV, "propane_lpg", None, _US),
    ):
        _run(
            engine,
            "INSERT INTO vehicles (vin, fuel_type, fuel_type_secondary, user_id) "
            "VALUES (:v, :f, :s, :u)",
            v=vin,
            f=fuel,
            s=secondary,
            u=owner,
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


def _setting(engine: Engine, key: str, value: str) -> None:
    _run(engine, "INSERT INTO settings (key, value) VALUES (:k, :v)", k=key, v=value)


def test_the_migration_is_not_fatal() -> None:
    assert _load().FATAL is False


def test_the_gallon_factors_are_the_apps() -> None:
    from app.utils.units import UnitConverter

    factors = _load()._LITRES_PER
    assert factors["gal_us"] == UnitConverter.US_GALLONS_TO_LITERS == Decimal("3.785411784")
    assert factors["gal_uk"] == UnitConverter.UK_GALLONS_TO_LITERS == Decimal("4.54609")


@_BOTH
def test_every_evidence_path_and_what_it_leaves_alone(engine_for_migration, caplog) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    # What was paid decides first, whoever owns the car.
    _fill(engine, 1, _EV_US, kwh="30", cost="7.50", price="0.2500")  # ratio 1
    _fill(engine, 2, _EV_L, kwh="40", cost="5.20", price=_US_STORED)  # ratio 3.79
    _fill(engine, 3, _EV_L, kwh="20", cost="6.00", price=_UK_STORED)  # ratio 4.545
    _fill(engine, 4, _EV_L, kwh="40", cost="4.70", rebate="0.50", price=_US_STORED)  # net + rebate
    # A ratio that fits nothing falls back to the owner's unit.
    _fill(engine, 5, _EV_L, kwh="40", cost="10.00", price="0.0343")
    _fill(engine, 6, _EV_US, kwh="40", cost="10.00", price=_US_STORED)
    _fill(engine, 7, _EV_UK, kwh="40", cost="20.00", price=_UK_STORED)
    # No cost: the owner's unit too.
    _fill(engine, 8, _EV_L, kwh="40", price="0.2500")
    _fill(engine, 9, _EV_US, kwh="40", price="0.0342")  # 0.129461..., rounds up
    _fill(engine, 10, _EV_UK, kwh="20", price=_UK_STORED)
    # No price: only the basis was wrong.
    _fill(engine, 11, _EV_US, kwh="40", cost="5.20", price="0")
    _fill(engine, 12, _EV_US, kwh="40", cost="5.20")
    # A pure EV's leaked litres go, and its price is repaired like any other.
    _fill(engine, 13, _EV_US, kwh="40", liters="12.5", cost="5.20", price=_US_STORED)
    # Left alone: a plug-in hybrid's fill with litres, a per kWh row, propane, petrol.
    _fill(engine, 14, _PHEV, kwh="8", liters="30", cost="50.00", price="1.1000")
    _fill(engine, 15, _EV_US, kwh="40", cost="5.20", price="0.1300", basis="per_kwh")
    _fill(engine, 16, _RV, propane="40", cost="40.00", price="1.0000")
    _fill(engine, 17, _PHEV, kwh="8", propane="5", cost="10.00", price="0.0343")
    _fill(engine, 18, _PETROL, liters="40", cost="45.60", price="1.1400")
    _fill(engine, 19, _EV_US, kwh="0", cost="5.20", price=_US_STORED)

    with caplog.at_level(logging.INFO, logger=_load().__name__):
        _upgrade(engine)

    assert _row(engine, 1) == ("per_kwh", Decimal("0.2500"), None)
    assert _row(engine, 2) == ("per_kwh", _US_TYPED, None)
    assert _row(engine, 3) == ("per_kwh", _UK_TYPED, None)
    assert _row(engine, 4) == ("per_kwh", _US_TYPED, None)
    assert _row(engine, 5) == ("per_kwh", Decimal("0.0343"), None)
    assert _row(engine, 6) == ("per_kwh", _US_TYPED, None)
    assert _row(engine, 7) == ("per_kwh", _UK_TYPED, None)
    assert _row(engine, 8) == ("per_kwh", Decimal("0.2500"), None)
    assert _row(engine, 9) == ("per_kwh", Decimal("0.1295"), None)
    assert _row(engine, 10) == ("per_kwh", _UK_TYPED, None)
    assert _row(engine, 11) == ("per_kwh", Decimal("0"), None)
    assert _row(engine, 12) == ("per_kwh", None, None)
    assert _row(engine, 13) == ("per_kwh", _US_TYPED, None)
    assert _row(engine, 14) == ("per_volume", Decimal("1.1000"), Decimal("30"))
    assert _row(engine, 15) == ("per_kwh", Decimal("0.1300"), None)
    assert _row(engine, 16) == ("per_volume", Decimal("1.0000"), None)
    assert _row(engine, 17) == ("per_volume", Decimal("0.0343"), None)
    assert _row(engine, 18) == ("per_volume", Decimal("1.1400"), Decimal("40"))
    assert _row(engine, 19) == ("per_volume", Decimal(_US_STORED), None)

    # One line per row it changed, saying what decided, and a count at the end.
    lines = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("168: fuel record")
    ]
    assert len(lines) == 13
    assert (
        "fuel record 2 per_volume -> per_kwh, price 0.0343 -> 0.1298 (cost says US gallons)"
        in (lines[1])
    )
    assert "(the owner's unit, gal_uk)" in lines[6]
    assert lines[10].endswith("(no price)")
    assert lines[12].endswith("leaked litres cleared")
    assert any(
        "repaired 13 kWh records (8 prices restored" in r.getMessage() for r in caplog.records
    )

    # Run again: the repaired rows don't match any more, so nothing moves.
    before = [_row(engine, rid) for rid in range(1, 20)]
    _upgrade(engine)
    assert [_row(engine, rid) for rid in range(1, 20)] == before


@_BOTH
def test_with_auth_off_the_instance_default_decides(engine_for_migration) -> None:
    """Every client skips /auth/me with auth off, so the owner's own unit was never shown."""
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _setting(engine, "auth_mode", "none")
    # The UK imperial set an instance gets when it's on UK gallons.
    _setting(engine, "default_unit_prefs", UK_IMPERIAL_PRESET.model_dump_json())
    _fill(engine, 1, _EV_L, kwh="20", price=_UK_STORED)  # a metric owner
    _upgrade(engine)
    assert _row(engine, 1) == ("per_kwh", _UK_TYPED, None)


@_BOTH
def test_a_car_with_no_owner_takes_the_instance_default(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _run(engine, "UPDATE vehicles SET user_id = NULL WHERE vin = :v", v=_EV_L)
    _fill(engine, 1, _EV_L, kwh="40", price=_US_STORED)
    _upgrade(engine)
    # No default_unit_prefs row: the imperial preset, US gallons.
    assert _row(engine, 1) == ("per_kwh", _US_TYPED, None)


@_BOTH
def test_a_price_that_would_overflow_is_left_whole(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _garage(engine)
    _fill(engine, 1, _EV_US, kwh="1", price="999999999.0000")
    _fill(engine, 2, _EV_US, kwh="40", price=_US_STORED)
    _upgrade(engine)
    assert _row(engine, 1) == ("per_volume", Decimal("999999999.0000"), None)
    assert _row(engine, 2) == ("per_kwh", _US_TYPED, None)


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
