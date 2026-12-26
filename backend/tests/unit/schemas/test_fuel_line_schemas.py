"""The fuel line schemas (#344): one fuel at the pump in, and as stored out.

FuelLineIn is metric like the top fields and carries the policy caps. FuelLineOut
carries no rules at all, so whatever a line row holds still reads.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.models.fuel import FuelRecordLine
from app.schemas._money import MONEY_MAX
from app.schemas.fuel import (
    FuelLineIn,
    FuelLineOut,
    _validate_pump_ethanol_pct,
    _validate_tank_ethanol_pct,
)

pytestmark = pytest.mark.unit


def _line(**fields: object) -> FuelLineIn:
    return FuelLineIn.model_validate({"fuel_type": "gasoline", "liters": "10.000", **fields})


def _refusal(**fields: object) -> dict[str, object]:
    """The one error a line with these fields gets."""
    with pytest.raises(ValidationError) as caught:
        _line(**fields)
    errors = caught.value.errors()
    assert len(errors) == 1, errors
    return dict(errors[0])


def _our_words(error: dict[str, object]) -> str:
    """The message one of our validators raised, without pydantic's prefix."""
    ctx = error.get("ctx")
    assert isinstance(ctx, dict), error
    return str(ctx["error"])


# ---------------------------------------------------------------------------
# FuelLineIn
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fuel_type", ["gasoline", "e85"])
def test_a_line_takes_gasoline_or_e85(fuel_type: str) -> None:
    assert _line(fuel_type=fuel_type).fuel_type == fuel_type


@pytest.mark.parametrize("fuel_type", ["diesel", "E85", ""])
def test_a_line_refuses_any_other_fuel(fuel_type: str) -> None:
    assert _refusal(fuel_type=fuel_type)["loc"] == ("fuel_type",)


@pytest.mark.parametrize("liters", [0, -1, 10000, 1.0005])
def test_a_line_refuses_litres_out_of_range_or_too_fine(liters: object) -> None:
    assert _refusal(liters=liters)["loc"] == ("liters",)


def test_a_line_takes_the_most_litres_a_fill_up_holds() -> None:
    assert _line(liters=9999.999).liters == Decimal("9999.999")


@pytest.mark.parametrize(("raw", "expected"), [(0, 0), (100, 100), ("42", 42)])
def test_a_line_takes_a_pump_ethanol_figure(raw: object, expected: int) -> None:
    assert _line(ethanol_pct=raw).ethanol_pct == expected


@pytest.mark.parametrize("raw", [101, -1])
def test_a_pump_ethanol_figure_past_the_range_says_so(raw: int) -> None:
    error = _refusal(ethanol_pct=raw)
    assert error["loc"] == ("ethanol_pct",)
    assert _our_words(error) == "The pump ethanol % has to be between 0 and 100"


def test_a_pump_ethanol_figure_of_true_says_so() -> None:
    error = _refusal(ethanol_pct=True)
    assert error["loc"] == ("ethanol_pct",)
    assert _our_words(error) == "That has to be a number, not true or false"


@pytest.mark.parametrize("raw", [42.5, "abc"])
def test_a_pump_ethanol_figure_that_isnt_an_int_fails(raw: object) -> None:
    """Pydantic's own int error gets there first, as on the tank field; its words aren't ours."""
    assert _refusal(ethanol_pct=raw)["loc"] == ("ethanol_pct",)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (42.5, "The pump ethanol % has to be a whole number"),
        (101, "The pump ethanol % has to be between 0 and 100"),
        (True, "That has to be a number, not true or false"),
    ],
)
def test_the_pump_guard_called_directly_says_why(raw: object, message: str) -> None:
    """The importers hand it what they parsed, so a fraction reaches it there."""
    with pytest.raises(ValueError) as caught:
        _validate_pump_ethanol_pct(raw)
    assert str(caught.value) == message


@pytest.mark.parametrize(("raw", "expected"), [(None, None), (42.0, 42), (0, 0)])
def test_the_pump_guard_passes_a_whole_figure_or_none(raw: object, expected: int | None) -> None:
    assert _validate_pump_ethanol_pct(raw) == expected


@pytest.mark.parametrize("field", ["price_per_unit", "cost"])
def test_a_line_refuses_a_negative_price_or_cost(field: str) -> None:
    assert _refusal(**{field: "-0.01"})["loc"] == (field,)


def test_a_line_refuses_a_cost_past_what_money_holds() -> None:
    assert _refusal(cost=str(MONEY_MAX + Decimal("0.01")))["loc"] == ("cost",)


def test_a_line_takes_a_cost_at_what_money_holds() -> None:
    assert _line(cost=str(MONEY_MAX)).cost == MONEY_MAX


# ---------------------------------------------------------------------------
# FuelLineOut
# ---------------------------------------------------------------------------


def test_a_line_out_reads_a_stored_row_by_attribute() -> None:
    row = FuelRecordLine(
        fuel_record_id=1,
        position=0,
        fuel_type="e85",
        ethanol_pct=70,
        liters=Decimal("20.000"),
        price_per_unit=Decimal("1.2500"),
        cost=Decimal("25.00"),
    )
    out = FuelLineOut.model_validate(row)
    assert out.model_dump() == {
        "fuel_type": "e85",
        "ethanol_pct": 70,
        "liters": Decimal("20.000"),
        "price_per_unit": Decimal("1.2500"),
        "cost": Decimal("25.00"),
    }


def test_a_line_out_reads_a_fuel_the_input_wouldnt_take() -> None:
    """A response reads what's stored, so a row from some later writer can't 500 the fill-up."""
    row = FuelRecordLine(
        fuel_type="diesel",
        ethanol_pct=None,
        liters=Decimal("1.000"),
        price_per_unit=Decimal("1.0000"),
        cost=Decimal("1.00"),
    )
    assert FuelLineOut.model_validate(row).fuel_type == "diesel"


# ---------------------------------------------------------------------------
# The tank guard after the shared whole-percent body moved out
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (42.5, "The tank ethanol % has to be a whole number"),
        (float("inf"), "The tank ethanol % has to be a whole number"),
        ("42", "The tank ethanol % has to be a whole number"),
        (101, "The tank ethanol % has to be between 0 and 100"),
        (-1, "The tank ethanol % has to be between 0 and 100"),
        (True, "That has to be a number, not true or false"),
    ],
)
def test_the_tank_guard_says_what_it_said_before(raw: object, message: str) -> None:
    """Regression guard: these passed before the extraction too, word for word."""
    with pytest.raises(ValueError) as caught:
        _validate_tank_ethanol_pct(raw)
    assert str(caught.value) == message
