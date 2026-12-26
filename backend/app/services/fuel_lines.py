"""The rules for a fill-up with two or three fuels on it (#344), in one place.

Pure: no database session, no FastAPI, nothing written. It's the one copy of
the line rules for create, update and both importers, so a line is counted,
priced, capped and summed the same way on each, and a caller can run every
check before it touches the database.

Money is all Decimal, rounded half up through the matching column's own
ScaledNumeric, so what's compared here is what gets stored. A line's cost is
gross at the pump; the rebate comes off the fill-up's cost once.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.orm import InstrumentedAttribute

from app.constants.fuel import is_flex_vehicle
from app.models._types import ScaledNumeric
from app.models.fuel import FuelRecord, FuelRecordLine
from app.schemas._money import MONEY_MAX, UNIT_PRICE_MAX
from app.schemas.fuel import FuelLineIn

LINE_FUEL_TYPES = ("gasoline", "e85")
LINES_MIN = 2
LINES_MAX = 3

#: The most litres one fill-up holds: FuelRecordBase.liters' `le`, which a unit test pins.
LITERS_MAX = Decimal("9999.999")

#: The fill-up's own fields its lines decide.
DERIVED_FIELDS = (
    "liters",
    "price_per_unit",
    "cost",
    "price_basis",
    "fuel_type_used",
    "fuel_grade",
    "octane",
    "octane_scale",
    "diesel_grade",
)

#: Fields that make a fill-up a charge, a propane fill or a missed one, none of
#: which can also carry fuel lines.
INCOMPATIBLE_FIELDS = (
    "kwh",
    "propane_liters",
    "tank_size_kg",
    "tank_quantity",
    "soc_start_pct",
    "soc_end_pct",
    "charge_level",
    "charge_location",
    "battery_soh_pct",
    "missed_fillup",
)

COUNT_ERROR = "A fill-up with more than one fuel takes 2 or 3 of them"
GATE_ERROR = "Only a flex fuel vehicle (E85) can have more than one fuel on a fill-up"
INCOMPATIBLE_ERROR = (
    "A fill-up with more than one fuel can't also be a charge, a propane fill or a missed fill-up"
)
REBATE_ERROR = "The rebate can't be more than the fuels cost"
BOUNDS_ERROR = "The fuels add up to more than one fill-up can hold"


class FuelLinesError(ValueError):
    """A fuel line rule refused the request. The message is plain English for the user.

    `field` says which bound tripped where several share one message.
    """

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class LineValues:
    """One line at column scale, exactly what gets stored."""

    fuel_type: str
    ethanol_pct: int | None
    liters: Decimal
    price_per_unit: Decimal
    cost: Decimal


@dataclass(frozen=True)
class DerivedParent:
    """The fill-up's own fields as its lines decide them."""

    liters: Decimal
    cost: Decimal
    price_per_unit: Decimal
    price_basis: str
    fuel_type_used: str
    fuel_grade: None = None
    octane: None = None
    octane_scale: None = None
    diesel_grade: None = None

    def as_columns(self) -> dict[str, object]:
        """The nine derived fields by column name, ready to write onto the fill-up."""
        return {name: getattr(self, name) for name in DERIVED_FIELDS}


@dataclass(frozen=True)
class LineUpdate:
    """What an update does with the lines: R9's four cases, and the new lines for "set"."""

    kind: Literal["none", "keep", "set", "collapse"]
    lines: tuple[LineValues, ...] = ()


def _scaled(column: InstrumentedAttribute[Any]) -> ScaledNumeric:
    """The column's ScaledNumeric, so a value here rounds the way its bind will."""
    column_type = column.type
    if not isinstance(column_type, ScaledNumeric):
        raise TypeError(f"{column} is not a ScaledNumeric column")
    return column_type


_LINE_LITERS = _scaled(FuelRecordLine.liters)
_LINE_PRICE = _scaled(FuelRecordLine.price_per_unit)
_LINE_COST = _scaled(FuelRecordLine.cost)
_REBATE = _scaled(FuelRecord.rebate)

#: The parent's numeric derived fields and the columns they're compared at.
_PARENT_NUMBERS = {
    "liters": _scaled(FuelRecord.liters),
    "price_per_unit": _scaled(FuelRecord.price_per_unit),
    "cost": _scaled(FuelRecord.cost),
}


def _rounded(column: ScaledNumeric, value: Decimal) -> Decimal:
    """`value` at the column's scale. `rounded` is typed Any; a Decimal in is a Decimal out."""
    result: Decimal = column.rounded(value)
    return result


def _settle_one(line: FuelLineIn, number: int) -> LineValues:
    """One line rounded, its missing price or total worked out, and held to its columns."""
    liters = _rounded(_LINE_LITERS, line.liters)
    price = None if line.price_per_unit is None else _rounded(_LINE_PRICE, line.price_per_unit)
    cost = None if line.cost is None else _rounded(_LINE_COST, line.cost)
    if cost is None:
        if price is None:
            raise FuelLinesError(f"Fuel {number} needs a price or a total")
        cost = _rounded(_LINE_COST, liters * price)
    elif price is None:
        price = _rounded(_LINE_PRICE, cost / liters)
    # A sent value is already bounded by FuelLineIn, a worked out one isn't, and
    # SQLite would store what PG refuses.
    if price > UNIT_PRICE_MAX or cost > MONEY_MAX:
        raise FuelLinesError(
            f"Fuel {number} works out to a price or total too large to store", field="lines"
        )
    return LineValues(
        fuel_type=line.fuel_type,
        ethanol_pct=line.ethanol_pct,
        liters=liters,
        price_per_unit=price,
        cost=cost,
    )


def settle_lines(
    lines: Sequence[FuelLineIn], numbers: Sequence[int] | None = None
) -> tuple[LineValues, ...]:
    """The lines as they'd be stored, in pump order; none at all is a single fuel.

    `numbers` is what each line is called in its errors, 1 up by default, so a
    CSV row's errors can use the file's own group numbers.
    """
    # A caller's mistake, so a TypeError. zip's ValueError would pass for a
    # FuelLinesError (one of those) and reach the user as a row error.
    if numbers is not None and len(numbers) != len(lines):
        raise TypeError(f"settle_lines got {len(numbers)} numbers for {len(lines)} lines")
    if not lines:
        return ()
    if not LINES_MIN <= len(lines) <= LINES_MAX:
        raise FuelLinesError(COUNT_ERROR)
    names = range(1, len(lines) + 1) if numbers is None else numbers
    return tuple(_settle_one(line, n) for line, n in zip(lines, names, strict=True))


def derive_parent(lines: tuple[LineValues, ...], rebate: Decimal | None) -> DerivedParent:
    """The fill-up's totals from its settled lines (two or three of them).

    Gross is the lines' costs; the parent's cost is net of the rebate and its
    price is the gross one. E85 labels a gasoline and E85 mix; lines of one
    fuel give that fuel.
    """
    # Only settled lines have a parent. None is a caller's mistake, not a 0/0.
    if not lines:
        raise TypeError("derive_parent needs the settled lines, and got none")
    liters = sum((line.liters for line in lines), Decimal(0))
    gross = sum((line.cost for line in lines), Decimal(0))
    if liters > LITERS_MAX:
        raise FuelLinesError(BOUNDS_ERROR, field="liters")
    if gross > MONEY_MAX:
        raise FuelLinesError(BOUNDS_ERROR, field="cost")
    price = _rounded(_PARENT_NUMBERS["price_per_unit"], gross / liters)
    if price > UNIT_PRICE_MAX:
        raise FuelLinesError(BOUNDS_ERROR, field="price_per_unit")
    cost = gross - _rounded(_REBATE, rebate or Decimal(0))
    if cost < 0:
        raise FuelLinesError(REBATE_ERROR)
    fuels = {line.fuel_type for line in lines}
    return DerivedParent(
        liters=liters,
        cost=cost,
        price_per_unit=price,
        price_basis="per_volume",
        fuel_type_used=fuels.pop() if len(fuels) == 1 else "e85",
    )


def check_compatible(values: Mapping[str, object]) -> None:
    """Refuse lines on a fill-up that's also a charge, a propane fill or a missed one.

    Any of those fields set counts, 0 included; `missed_fillup` only when it's True.
    """
    others = (name for name in INCOMPATIBLE_FIELDS if name != "missed_fillup")
    if values.get("missed_fillup") is True or any(values.get(name) is not None for name in others):
        raise FuelLinesError(INCOMPATIBLE_ERROR)


def require_flex(fuel_type: str | None, fuel_type_secondary: str | None) -> None:
    """Refuse lines on a vehicle that can't take E85 (R3).

    For the API only: an import is history, so it never checks the gate (R4).
    """
    if not is_flex_vehicle(fuel_type, fuel_type_secondary):
        raise FuelLinesError(GATE_ERROR)


def stored_line_values(lines: Sequence[FuelRecordLine]) -> tuple[LineValues, ...]:
    """A fill-up's stored lines as values, in the order given (the relationship's: pump order)."""
    return tuple(
        LineValues(
            fuel_type=line.fuel_type,
            ethanol_pct=line.ethanol_pct,
            liters=line.liters,
            price_per_unit=line.price_per_unit,
            cost=line.cost,
        )
        for line in lines
    )


def build_lines(lines: tuple[LineValues, ...]) -> list[FuelRecordLine]:
    """New line rows for settled values, positions 0 up in pump order."""
    return [
        FuelRecordLine(
            position=position,
            fuel_type=line.fuel_type,
            ethanol_pct=line.ethanol_pct,
            liters=line.liters,
            price_per_unit=line.price_per_unit,
            cost=line.cost,
        )
        for position, line in enumerate(lines)
    ]


def derived_conflicts(sent: Mapping[str, object], derived: DerivedParent) -> list[str]:
    """The derived fields `sent` holds that differ from the lines' figures, at column scale."""
    conflicts: list[str] = []
    for name in DERIVED_FIELDS:
        if name not in sent:
            continue
        value = getattr(derived, name)
        column = _PARENT_NUMBERS.get(name)
        if column is None:
            differs = sent[name] != value
        else:
            differs = column.rounded(sent[name]) != value
        if differs:
            conflicts.append(name)
    return conflicts


def conflict_error(field: str) -> FuelLinesError:
    """The refusal for a derived field changed on its own while the lines stay."""
    return FuelLinesError(
        f"{field} comes from the fill-up's fuels, so it can't be changed on its own", field=field
    )


def resolve_line_update(
    stored: tuple[LineValues, ...], sent_lines: Sequence[FuelLineIn] | None, was_sent: bool
) -> LineUpdate:
    """Which of R9's cases an update is, judged by value.

    A resend of the stored lines keeps them, even as the original price-only
    input, since it settles to the same five values per line. Any other
    non-empty list replaces them; [] or null turns a lined fill-up back into a
    single fuel and means nothing on one that never had lines.
    """
    if not was_sent:
        return LineUpdate("keep" if stored else "none")
    if not sent_lines:
        return LineUpdate("collapse" if stored else "none")
    settled = settle_lines(sent_lines)
    if settled == stored:
        return LineUpdate("keep")
    return LineUpdate("set", settled)
