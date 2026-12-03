"""Repair EV charges saved on the per volume price basis, where the record shows the price.

From v2.26.2 a charge typed in the fuel form (kWh, no litres or propane) was
saved with ``price_basis = 'per_volume'``. From v2.26.3 the form also turned a
per volume price into a per litre one on gallon accounts, so those charges
stored their per kWh price divided by the gallon (3.785411784 US, 4.54609 UK).
The form stopped doing both. The server can't see the unit the person saw
(with auth off it lives in the browser), so this only changes a row on
evidence in the data:

- Rows: per volume, ``kwh > 0``, no propane, and no litres. A pure EV's row
  (fuel type electric, no second fuel) with litres beside its kWh is only taken
  on its own evidence below, and its litres stay. Anything else with litres (a
  plug-in or range-extender fill) is priced per volume on purpose and skipped.
- Row evidence: ``(cost + rebate) / (kwh * price)`` within 1% of 1, 3.785411784
  or 4.54609, with cost + rebate above zero (a fully rebated charge counts).
  Near 1 the price was never divided, so it's only relabelled. Near a gallon
  factor the price goes back to ``(cost + rebate) / kwh``, what was typed.
- No row evidence (no cost, or a ratio that fits none): the same vehicle's
  evidenced rows decide if they all agree on one factor, else the whole
  instance's if they all agree, else the row is left as it is. Left alone,
  the form still shows the number that was typed; only the label is off.
- No price (0 or NULL): relabelled to per kWh, there's no price to get wrong.
- A new price is rounded to the column's 4 places, ROUND_HALF_UP, as
  ``ScaledNumeric`` rounds a bind, and a row whose price won't fit is left.

Each row it changes or leaves is logged with its id and what decided it. No
VIN is logged. Not FATAL: the app reads these rows either way, only the shown
price is off. ``upgrade(conn)``: the work and the stamp commit together, and a
repaired row no longer matches, so running it again changes nothing.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Connection, Integer, String, column, func, inspect, select, table, update

from app.constants.fuel import FuelTypeEnum, normalize_fuel_type
from app.models._types import ScaledNumeric
from app.schemas._money import UNIT_PRICE_MAX
from app.utils.units import UnitConverter

logger = logging.getLogger(__name__)

FATAL = False

_TABLES = ("fuel_records", "vehicles")
_PRICE_PLACES = Decimal("0.0001")
#: How close the paid-over-stored ratio has to come to a factor, relative to it.
_TOLERANCE = Decimal("0.01")
#: Litres per unit for each volume unit the old form could divide by.
_FACTORS: dict[str, Decimal] = {
    "litres": Decimal(1),
    "US gallons": UnitConverter.US_GALLONS_TO_LITERS,
    "UK gallons": UnitConverter.UK_GALLONS_TO_LITERS,
}

_fuel = table(
    "fuel_records",
    column("id", Integer),
    column("vin", String),
    column("kwh", ScaledNumeric(8, 3)),
    column("liters", ScaledNumeric(9, 3)),
    column("propane_liters", ScaledNumeric(9, 3)),
    column("cost", ScaledNumeric(12, 2)),
    column("rebate", ScaledNumeric(12, 2)),
    column("price_per_unit", ScaledNumeric(13, 4)),
    column("price_basis", String),
)
_vehicles = table(
    "vehicles",
    column("vin", String),
    column("fuel_type", String),
    column("fuel_type_secondary", String),
)


def _row_unit(
    cost: Decimal | None, rebate: Decimal | None, kwh: Decimal, price: Decimal
) -> str | None:
    """The unit the stored price was divided by, going by what was paid, or None."""
    paid = (cost or Decimal(0)) + (rebate or Decimal(0))
    if cost is None or paid <= 0:
        return None
    ratio = paid / (kwh * price)
    for unit, factor in _FACTORS.items():
        if abs(ratio - factor) <= _TOLERANCE * factor:
            return unit
    return None


def _pure_ev(fuel_type: str | None, secondary: str | None) -> bool:
    return normalize_fuel_type(fuel_type) is FuelTypeEnum.ELECTRIC and not (secondary or "").strip()


def _round(value: Decimal) -> Decimal:
    return value.quantize(_PRICE_PLACES, rounding=ROUND_HALF_UP)


def _agreed(units: list[str]) -> str | None:
    """The one unit a list of evidenced rows agrees on, or None."""
    return units[0] if units and len(set(units)) == 1 else None


def upgrade(conn: Connection) -> None:
    """Move kWh charges saved per volume onto per kWh where the data shows the price."""
    if not set(inspect(conn).get_table_names()).issuperset(_TABLES):
        logger.info("168: no fuel_records or vehicles table, nothing to repair")
        return

    rows = conn.execute(
        select(
            _fuel.c.id,
            _fuel.c.vin,
            _fuel.c.kwh,
            _fuel.c.liters,
            _fuel.c.cost,
            _fuel.c.rebate,
            _fuel.c.price_per_unit,
            _vehicles.c.fuel_type,
            _vehicles.c.fuel_type_secondary,
        )
        .select_from(_fuel.outerjoin(_vehicles, _fuel.c.vin == _vehicles.c.vin))
        .where(
            _fuel.c.price_basis == "per_volume",
            _fuel.c.kwh > 0,
            func.coalesce(_fuel.c.propane_liters, 0) == 0,
        )
        .order_by(_fuel.c.id)
    ).all()

    # First pass: what each row shows on its own. The rest wait for the vote.
    plans: dict[int, tuple[Decimal | None, str]] = {}
    voters: dict[str, list[str]] = defaultdict(list)
    waiting: list[tuple[int, str, Decimal]] = []
    left: list[tuple[int, str]] = []
    for record_id, vin, kwh, liters, cost, rebate, price, fuel_type, secondary in rows:
        with_litres = liters is not None and liters > 0
        if with_litres and not _pure_ev(fuel_type, secondary):
            continue  # a plug-in or range-extender fill: per volume prices its litres
        if price is None or price <= 0:
            if with_litres:
                left.append((record_id, "litres beside the kWh and no price"))
            else:
                plans[record_id] = (price, "no price")
            continue
        unit = _row_unit(cost, rebate, kwh, price)
        if unit is None:
            if with_litres:
                left.append((record_id, "litres beside the kWh and no cost that fits the kWh"))
            else:
                waiting.append((record_id, vin, price))
            continue
        voters[vin].append(unit)
        if unit == "litres":
            plans[record_id] = (price, "cost says litres")
        else:
            paid = (cost or Decimal(0)) + (rebate or Decimal(0))
            plans[record_id] = (_round(paid / kwh), f"cost says {unit}")

    everyone = [unit for units in voters.values() for unit in units]
    for record_id, vin, price in waiting:
        unit = _agreed(voters.get(vin, []))
        source = "this vehicle's other charges"
        if unit is None:
            unit = _agreed(everyone)
            source = "every vehicle's charges"
        if unit is None:
            left.append((record_id, "no evidence"))
            continue
        plans[record_id] = (_round(price * _FACTORS[unit]), f"{source} say {unit}")

    repaired = restored = 0
    for record_id, *_, price, _fuel_type, _secondary in rows:
        if record_id not in plans:
            continue
        new_price, evidence = plans[record_id]
        if new_price is not None and new_price > UNIT_PRICE_MAX:
            left.append((record_id, f"{evidence}, but {new_price} won't fit the column"))
            continue
        values: dict[str, object] = {"price_basis": "per_kwh"}
        if new_price != price:
            values["price_per_unit"] = new_price
            restored += 1
        conn.execute(update(_fuel).where(_fuel.c.id == record_id).values(**values))
        repaired += 1
        logger.info(
            "168: fuel record %d per_volume -> per_kwh, price %s -> %s (%s)",
            record_id,
            price,
            new_price,
            evidence,
        )

    for record_id, why in sorted(left):
        logger.info("168: fuel record %d left as is, %s", record_id, why)
    logger.info(
        "168: repaired %d kWh records (%d prices restored), left %d as they were",
        repaired,
        restored,
        len(left),
    )
