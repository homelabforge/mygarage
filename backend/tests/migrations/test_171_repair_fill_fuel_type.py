"""Migration 171: plug-in fill-ups saved with the car's fuel get the pump's.

A range-extender's petrol was saved as electric and a petrol plug-in's charge
as gasoline, because the form put the vehicle's own fuel on every new fill-up.
"""

import logging

import pytest
from sqlalchemy import Engine, text

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "171_repair_fill_fuel_type"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)

_DDL = (
    "CREATE TABLE vehicles (vin VARCHAR(17) PRIMARY KEY, fuel_type VARCHAR(50), fuel_type_secondary VARCHAR(20))",
    "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "liters NUMERIC(9, 3), kwh NUMERIC(8, 3), propane_liters NUMERIC(9, 3), "
    "tank_size_kg NUMERIC(7, 3), tank_quantity INTEGER, fuel_type_used VARCHAR(20))",
)

_VEHICLES = {
    "REX00000000000001": ("electric", "gasoline"),
    "PHEV0000000000002": ("gasoline", "electric"),
    "PLUGIN00000000003": ("plugin_hybrid", None),
    "FLEX0000000000004": ("gasoline", "e85"),
    "PETROL00000000005": ("gasoline", None),
    "HYBRID00000000006": ("hybrid", "electric"),
    "EV000000000000007": ("electric", None),
    "LEGACY00000000008": ("electric", "Petrol Turbo"),
}
_REX, _PHEV, _PLUGIN = "REX00000000000001", "PHEV0000000000002", "PLUGIN00000000003"
_OUT_OF_SCOPE = [
    "FLEX0000000000004",
    "PETROL00000000005",
    "HYBRID00000000006",
    "EV000000000000007",
    "LEGACY00000000008",
]


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        load_migration(_NAME).upgrade(conn=conn)


def _tables(engine: Engine) -> None:
    with engine.begin() as conn:
        for ddl in _DDL:
            conn.execute(text(ddl))
        for vin, (fuel_type, secondary) in _VEHICLES.items():
            conn.execute(
                text(
                    "INSERT INTO vehicles (vin, fuel_type, fuel_type_secondary) VALUES (:v, :f, :s)"
                ),
                {"v": vin, "f": fuel_type, "s": secondary},
            )


def _fill(engine: Engine, rid: int, vin: str, label: str | None, **amounts: str | int) -> None:
    """Seed a row. Amounts go as text: sqlite3 has no Decimal adapter."""
    row: dict[str, str | int | None] = {
        "liters": None,
        "kwh": None,
        "propane_liters": None,
        "tank_size_kg": None,
        "tank_quantity": None,
    }
    row.update(amounts)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO fuel_records (id, vin, liters, kwh, propane_liters, tank_size_kg, tank_quantity, "
                "fuel_type_used) VALUES (:id, :vin, :liters, :kwh, :propane_liters, :tank_size_kg, "
                ":tank_quantity, :label)"
            ),
            {"id": rid, "vin": vin, "label": label, **row},
        )


def _labels(engine: Engine) -> dict[int, str | None]:
    with engine.connect() as conn:
        return dict(
            conn.execute(text("SELECT id, fuel_type_used FROM fuel_records ORDER BY id")).all()
        )


@_BOTH
def test_litres_labelled_electric_get_the_cars_liquid_fuel(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fill(engine, 1, _REX, "electric", liters="30")
    _fill(engine, 2, _PHEV, "electric", liters="30")
    _fill(engine, 3, _PLUGIN, "electric", liters="30")
    _fill(engine, 4, _REX, "Electric", liters="30", kwh="0")
    _upgrade(engine)

    assert _labels(engine) == {
        1: "gasoline",
        2: "gasoline",
        3: "plugin_hybrid",
        4: "gasoline",
    }


@_BOTH
def test_kwh_alone_is_electric(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fill(engine, 1, _PHEV, "gasoline", kwh="20")
    _fill(engine, 2, _PHEV, None, kwh="20", liters="0")
    _fill(engine, 3, _REX, "electric", kwh="20")
    _upgrade(engine)

    assert _labels(engine) == {1: "electric", 2: "electric", 3: "electric"}


@_BOTH
def test_rows_the_amounts_dont_settle_keep_their_label(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fill(engine, 1, _PHEV, "electric", liters="10", kwh="5")
    _fill(engine, 2, _PHEV, "gasoline", kwh="20", propane_liters="8")
    _fill(engine, 3, _PHEV, "propane_lpg", kwh="20", tank_size_kg="9", tank_quantity=1)
    _fill(engine, 4, _REX, "electric")
    _upgrade(engine)

    assert _labels(engine) == {
        1: "electric",
        2: "gasoline",
        3: "propane_lpg",
        4: "electric",
    }


@_BOTH
def test_other_vehicles_are_never_touched(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    for n, vin in enumerate(_OUT_OF_SCOPE):
        _fill(engine, 2 * n + 1, vin, "electric", liters="30")
        _fill(engine, 2 * n + 2, vin, "gasoline", kwh="20")
    before = _labels(engine)
    _upgrade(engine)

    assert _labels(engine) == before


@_BOTH
def test_a_second_run_changes_nothing(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fill(engine, 1, _REX, "electric", liters="30")
    _fill(engine, 2, _PHEV, "gasoline", kwh="20")
    _upgrade(engine)
    after_first = _labels(engine)
    with caplog.at_level(logging.INFO):
        _upgrade(engine)

    assert _labels(engine) == after_first
    assert "relabelled 0 fill-ups" in caplog.text


@_BOTH
def test_logs_ids_never_vins(
    engine_for_migration: tuple[str, Engine, str], caplog: pytest.LogCaptureFixture
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fill(engine, 7, _REX, "electric", liters="30")
    with caplog.at_level(logging.INFO):
        _upgrade(engine)

    assert "fuel record 7 fuel type electric -> gasoline" in caplog.text
    assert not any(vin in caplog.text for vin in _VEHICLES)


@_BOTH
def test_no_tables_is_a_no_op(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _upgrade(engine)
