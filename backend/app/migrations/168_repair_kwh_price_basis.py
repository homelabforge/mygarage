"""Repair EV charges saved on the per volume price basis, where the data proves the price.

From v2.26.2 a charge typed in the fuel form (kWh, no litres or propane) was
saved with ``price_basis = 'per_volume'``. From v2.26.3 the form also turned a
per volume price into a per litre one on gallon accounts, so those charges
stored their per kWh price divided by the gallon (3.785411784 US, 4.54609 UK).
The form stopped doing both. The server can't see the unit the person saw
(with auth off it lives in the browser), so this only changes a row on
evidence in the data:

- Rows: per volume, ``kwh > 0``, no propane and no litres (0 counts as none).
  A row with litres is left whole and logged: its price can be a real price
  per litre, and it doesn't vote.
- A row's own evidence: what was paid (cost + rebate, cost present, the sum
  above zero) equals ``kwh * price * f`` for f = 1, 3.785411784 or 4.54609,
  within the rounding the stored numbers carry: half a cent on the total plus
  half the price's last place times ``kwh * f``. f = 1 means the price was
  never divided, so it's only relabelled; a gallon gives back what was typed,
  ``(cost + rebate) / kwh``. A total that fits more than one factor (a few
  cents can fit both gallons) is no evidence at all: it isn't repaired on it
  and doesn't vote.
- A row without its own evidence (no cost, or one that fits no factor)
  follows its vehicle when at least two of that vehicle's rows have their own
  evidence and all of them agree. Otherwise it's left whole and logged.
- No price (0 or NULL): relabelled per kWh, there's no price to get wrong.
- A new price is rounded to the column's 4 places, ROUND_HALF_UP, as
  ``ScaledNumeric`` rounds a bind. A row whose new price won't fit is left
  whole and logged, and doesn't vote.

Each row it changes or leaves is logged with its id and what decided it. No
VIN is logged. Not FATAL: the app reads these rows either way, only the shown
price is off. ``upgrade(conn)``: the work and the stamp commit together. A
second run changes nothing: every voter is repaired by the first (so it no
longer matches), and the rows it left have no voters on the next run.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Connection, Integer, String, column, func, inspect, select, table, update

from app.models._types import ScaledNumeric
from app.schemas._money import UNIT_PRICE_MAX
from app.utils.units import UnitConverter

logger = logging.getLogger(__name__)

FATAL = False

_TABLES = ("fuel_records",)
_PRICE_PLACES = Decimal("0.0001")
#: Half a step of each stored number's last place: the cost (and rebate) to the
#: cent, the price to 4 places.
_HALF_CENT = Decimal("0.005")
_HALF_PRICE_STEP = Decimal("0.00005")
#: Rows of a vehicle with their own evidence it takes before the rest follow them.
_VOTERS_NEEDED = 2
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


def _row_unit(
    cost: Decimal | None, rebate: Decimal | None, kwh: Decimal, price: Decimal
) -> str | None:
    """The unit the stored price was divided by, going by what was paid, or None.

    The paid total is rounded to the cent and the stored price to 4 places, so
    they can only agree to within half a cent plus half a price step times
    ``kwh * f``. A wider band lets a coincidence (a fee, a hand-typed total) in.
    A total that fits two factors says nothing about which one it was.
    """
    if cost is None:
        return None
    paid = cost + (rebate or Decimal(0))
    if paid <= 0:
        return None
    fits = [
        unit
        for unit, factor in _FACTORS.items()
        if abs(paid - kwh * price * factor) <= _HALF_CENT + kwh * factor * _HALF_PRICE_STEP
    ]
    return fits[0] if len(fits) == 1 else None


def _round(value: Decimal) -> Decimal:
    return value.quantize(_PRICE_PLACES, rounding=ROUND_HALF_UP)


def _agreed(units: list[str]) -> str | None:
    """The unit enough evidenced rows of one vehicle agree on, or None."""
    if len(units) >= _VOTERS_NEEDED and len(set(units)) == 1:
        return units[0]
    return None


def upgrade(conn: Connection) -> None:
    """Move kWh charges saved per volume onto per kWh where the data proves the price."""
    if not set(inspect(conn).get_table_names()).issuperset(_TABLES):
        logger.info("168: no fuel_records table, nothing to repair")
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
        ).where(
            _fuel.c.price_basis == "per_volume",
            _fuel.c.kwh > 0,
            func.coalesce(_fuel.c.propane_liters, 0) == 0,
        )
    ).all()

    # First pass: what each row shows on its own. The rest wait for the vote. Row
    # order can't change an outcome: writes and logs go in id order below.
    plans: dict[int, tuple[Decimal | None, Decimal | None, str]] = {}
    voters: dict[str, list[str]] = defaultdict(list)
    waiting: list[tuple[int, str, Decimal]] = []
    left: list[tuple[int, str]] = []
    for record_id, vin, kwh, liters, cost, rebate, price in rows:
        if liters is not None and liters > 0:
            left.append((record_id, "litres beside the kWh, its price can be per litre"))
            continue
        if price is None or price <= 0:
            plans[record_id] = (price, price, "no price")
            continue
        unit = _row_unit(cost, rebate, kwh, price)
        if unit is None:
            waiting.append((record_id, vin, price))
            continue
        if unit == "litres":
            new_price = price
        else:
            new_price = _round((cost + (rebate or Decimal(0))) / kwh)
        if new_price > UNIT_PRICE_MAX:
            left.append((record_id, f"cost says {unit}, but {new_price} won't fit the column"))
            continue  # and it doesn't vote: a second run would see it again
        voters[vin].append(unit)
        plans[record_id] = (price, new_price, f"cost says {unit}")

    for record_id, vin, price in waiting:
        unit = _agreed(voters.get(vin, []))
        if unit is None:
            left.append((record_id, "no evidence"))
            continue
        new_price = _round(price * _FACTORS[unit])
        if new_price > UNIT_PRICE_MAX:
            left.append((record_id, f"its vehicle says {unit}, but {new_price} won't fit"))
            continue
        plans[record_id] = (price, new_price, f"this vehicle's other charges say {unit}")

    repaired = restored = 0
    for record_id in sorted(plans):
        price, new_price, evidence = plans[record_id]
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
