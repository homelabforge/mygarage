"""The label rule shared by migration 171 and the import of an old export."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.models.fuel import FuelRecord
from app.services.fuel_service import compute_full_tank_economy, is_non_liquid_fill
from app.utils.fill_fuel_type import plug_in_liquid_fuel, settled_fuel_type

REX = ("electric", "gasoline")
PHEV = ("gasoline", "electric")


@pytest.mark.parametrize(
    ("fuels", "liquid"),
    [
        (REX, "gasoline"),
        (PHEV, "gasoline"),
        (("diesel", "electric"), "diesel"),
        (("plugin_hybrid", None), "plugin_hybrid"),
        (("Electric", "Gasoline"), "gasoline"),
        # Not a car that fills and plugs in.
        (("gasoline", None), None),
        (("gasoline", "e85"), None),
        (("electric", None), None),
        (("hybrid", None), None),
        (("hybrid", "electric"), None),
        (("electric", "kerosene"), None),
        ((None, "electric"), None),
        (("", "electric"), None),
    ],
)
def test_plug_in_liquid_fuel(fuels: tuple[str | None, str | None], liquid: str | None) -> None:
    assert plug_in_liquid_fuel(*fuels) == liquid


def _settled(
    label: str | None, fuels: tuple[str | None, str | None] = REX, **amounts: Any
) -> str | None:
    shape: dict[str, Any] = {
        "liters": None,
        "kwh": None,
        "propane_liters": None,
        "tank_size_kg": None,
        "tank_quantity": None,
    }
    shape.update(
        {
            k: Decimal(str(v)) if isinstance(v, (int, float)) and k != "tank_quantity" else v
            for k, v in amounts.items()
        }
    )
    return settled_fuel_type(label, fuel_type=fuels[0], secondary=fuels[1], **shape)


def test_litres_labelled_electric_are_the_liquid_fuel() -> None:
    assert _settled("electric", REX, liters=30) == "gasoline"
    assert _settled("electric", PHEV, liters=30) == "gasoline"
    assert _settled("electric", ("plugin_hybrid", None), liters=30) == "plugin_hybrid"


def test_a_stored_label_in_another_case_still_counts() -> None:
    assert _settled("Electric", REX, liters=30) == "gasoline"
    # A charge already says electric, so it isn't rewritten just for its case.
    assert _settled("Electric", PHEV, kwh=20) == "Electric"


def test_litres_beside_a_zero_kwh_are_still_litres() -> None:
    assert _settled("electric", REX, liters=30, kwh=0) == "gasoline"


def test_kwh_alone_is_electric() -> None:
    assert _settled("gasoline", PHEV, kwh=20) == "electric"
    assert _settled(None, PHEV, kwh=20) == "electric"
    assert _settled("electric", PHEV, kwh=20) == "electric"


def test_kwh_beside_litres_of_zero_is_still_kwh() -> None:
    assert _settled("gasoline", PHEV, kwh=20, liters=0) == "electric"


@pytest.mark.parametrize(
    "amounts",
    [
        {"liters": 10, "kwh": 5},
        {"kwh": 20, "propane_liters": 8},
        {"kwh": 20, "tank_size_kg": 9, "tank_quantity": 1},
        {},
    ],
    ids=["both amounts", "kwh beside propane", "kwh beside a tank pair", "no amount"],
)
def test_a_label_the_amounts_dont_settle_stays(amounts: dict[str, Any]) -> None:
    assert _settled("gasoline", PHEV, **amounts) == "gasoline"
    assert _settled("electric", REX, **amounts) == "electric"


def test_half_a_tank_pair_isnt_propane() -> None:
    assert _settled("gasoline", PHEV, kwh=20, tank_size_kg=9) == "electric"
    assert _settled("gasoline", PHEV, kwh=20, tank_quantity=1) == "electric"


@pytest.mark.parametrize(
    "fuels",
    [
        ("gasoline", "e85"),
        ("gasoline", None),
        ("electric", None),
        ("hybrid", "electric"),
        ("electric", "kerosene"),
    ],
)
def test_other_cars_keep_their_labels(fuels: tuple[str, str | None]) -> None:
    assert _settled("electric", fuels, liters=30) == "electric"
    assert _settled("gasoline", fuels, kwh=20) == "gasoline"


# A pin, not a bug test: both rules sit where the economy already ignores the
# label (litres win; kWh is a charge field), so this holds today too. It fails
# if the rule ever relabels a fill-up the economy reads by its label.
def _fill(day: int, **fields: Any) -> FuelRecord:
    shape: dict[str, Any] = {
        "vin": "TESTVIN0000000000",
        "date": date(2026, 3, day),
        "odometer_km": None,
        "liters": None,
        "kwh": None,
        "propane_liters": None,
        "tank_size_kg": None,
        "tank_quantity": None,
        "is_full_tank": False,
        "missed_fillup": False,
        "is_hauling": False,
        "fuel_type_used": None,
        "price_basis": None,
    }
    shape.update(fields)
    return FuelRecord(**shape)


def _vehicle_rows() -> list[FuelRecord]:
    return [
        _fill(
            1,
            odometer_km=Decimal(10000),
            liters=Decimal(40),
            is_full_tank=True,
            fuel_type_used="electric",
        ),
        _fill(3, odometer_km=Decimal(10150), kwh=Decimal(20), fuel_type_used="gasoline"),
        _fill(
            5,
            odometer_km=Decimal(10300),
            liters=Decimal(18),
            is_full_tank=True,
            fuel_type_used="electric",
        ),
        _fill(
            7,
            odometer_km=Decimal(10400),
            missed_fillup=True,
            is_full_tank=True,
            fuel_type_used="gasoline",
        ),
        _fill(
            9,
            odometer_km=Decimal(10700),
            liters=Decimal(21),
            kwh=Decimal(4),
            is_full_tank=True,
            fuel_type_used="electric",
        ),
        _fill(
            11,
            odometer_km=Decimal(11000),
            liters=Decimal(24),
            is_full_tank=True,
            fuel_type_used="electric",
        ),
    ]


def _settle(rows: list[FuelRecord]) -> list[FuelRecord]:
    for row in rows:
        row.fuel_type_used = settled_fuel_type(
            row.fuel_type_used,
            liters=row.liters,
            kwh=row.kwh,
            propane_liters=row.propane_liters,
            tank_size_kg=row.tank_size_kg,
            tank_quantity=row.tank_quantity,
            fuel_type=REX[0],
            secondary=REX[1],
        )
    return rows


def test_the_rule_never_moves_the_economy() -> None:
    before, after = _vehicle_rows(), _settle(_vehicle_rows())
    assert [row.fuel_type_used for row in after] != [row.fuel_type_used for row in before]
    assert [is_non_liquid_fill(row) for row in after] == [is_non_liquid_fill(row) for row in before]
    figures = [(row.date, value) for row, value in compute_full_tank_economy(before)]
    assert figures
    assert [(row.date, value) for row, value in compute_full_tank_economy(after)] == figures
