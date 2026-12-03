"""Repair EV charges saved on the per volume price basis.

From v2.26.2 a charge typed in the fuel form (kWh, no litres or propane) was
saved with ``price_basis = 'per_volume'``. From v2.26.3 the form also turned a
per volume price into a per litre one on gallon accounts, so those charges
stored their per kWh price divided by the gallon (3.785411784 US, 4.54609 UK).
The form stopped doing both; this repairs the rows already saved:

- per volume, ``kwh > 0``, no propane, and either no litres or a pure EV
  (fuel type electric, no secondary) whose litres leaked in beside the kWh;
- the basis becomes ``per_kwh``, and a pure EV's leaked litres are cleared;
- a price above zero is checked for the gallon division. The cost decides
  first: ``(cost + rebate) / (kwh * price)`` within 2% of 1 leaves the price,
  within 2% of a gallon factor multiplies it back. With no cost, or a ratio
  that fits none, the owner's volume unit today decides (the instance default
  when there's no owner or auth is off, since that's the unit those clients
  use). A record doesn't store who saved it, so that's the best evidence left.
- the new price is rounded to the column's 4 places, ROUND_HALF_UP, as
  ``ScaledNumeric`` rounds a bind.

Each row it changes is logged with what decided it. A row whose new price won't
fit its column is logged and left. A plug-in hybrid's charge with litres, a
per kWh row, a propane row and a petrol fill are never touched.

Not FATAL: the app reads these rows either way, only the shown price is off.
``upgrade(conn)``: the work and the stamp commit together, and a repaired row no
longer matches, so running it again changes nothing.
"""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from sqlalchemy import (
    Connection,
    Integer,
    String,
    Text,
    column,
    func,
    inspect,
    select,
    table,
    update,
)

from app.constants.fuel import FuelTypeEnum, normalize_fuel_type
from app.constants.units import UNIT_COLUMN_NAMES, UnitSet
from app.models._types import ScaledNumeric
from app.schemas._money import UNIT_PRICE_MAX
from app.utils.default_unit_prefs import DEFAULT_UNIT_PREFS_KEY, parse_default_unit_prefs
from app.utils.unit_resolution import resolve_units
from app.utils.units import UnitConverter

if TYPE_CHECKING:
    from app.utils.unit_resolution import UnitPreferenceShape

logger = logging.getLogger(__name__)

FATAL = False

_TABLES = ("fuel_records", "vehicles", "users", "settings")
_PRICE_PLACES = Decimal("0.0001")
#: How close the paid-over-stored ratio has to come to a factor to count as it.
_TOLERANCE = Decimal("0.02")
#: Litres per unit for each volume unit the app knows.
_LITRES_PER: dict[str, Decimal] = {
    "L": Decimal(1),
    "gal_us": UnitConverter.US_GALLONS_TO_LITERS,
    "gal_uk": UnitConverter.UK_GALLONS_TO_LITERS,
}
_COST_SAYS = {
    "L": "cost says litres",
    "gal_us": "cost says US gallons",
    "gal_uk": "cost says UK gallons",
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
    column("user_id", Integer),
)
_settings = table("settings", column("key", String), column("value", Text))


def _setting(conn: Connection, key: str) -> str | None:
    return conn.execute(
        select(_settings.c.value).where(_settings.c.key == key)
    ).scalar_one_or_none()


class _Units:
    """The volume unit each owner's clients show prices in today."""

    def __init__(self, conn: Connection) -> None:
        self.default: UnitSet = parse_default_unit_prefs(_setting(conn, DEFAULT_UNIT_PREFS_KEY))
        # With auth off every client skips /auth/me and uses the instance default.
        self.auth_off = (_setting(conn, "auth_mode") or "local").lower() == "none"
        present = {c["name"] for c in inspect(conn).get_columns("users")}
        names = [name for name in ("unit_preference", *UNIT_COLUMN_NAMES) if name in present]
        users = table("users", column("id", Integer), *(column(name, String) for name in names))
        rows = conn.execute(select(users.c.id, *(users.c[name] for name in names))).all()
        self.owners: dict[int, dict[str, object]] = {
            row[0]: dict(zip(names, row[1:], strict=True)) for row in rows
        }

    def volume(self, user_id: int | None) -> tuple[str, str]:
        """(volume unit, where it came from) for a vehicle's owner."""
        if self.auth_off:
            return self.default.volume, "the instance default unit (auth is off)"
        values = self.owners.get(user_id) if user_id is not None else None
        if values is None:
            return self.default.volume, "the instance default unit (no owner)"
        shape = SimpleNamespace(**(dict.fromkeys(["unit_preference", *UNIT_COLUMN_NAMES]) | values))
        unit = resolve_units(cast("UnitPreferenceShape", shape)).volume
        return unit, "the owner's unit"


def _cost_unit(
    cost: Decimal | None, rebate: Decimal | None, kwh: Decimal, price: Decimal
) -> str | None:
    """The volume unit the stored price was divided by, going by what was paid."""
    if cost is None or cost <= 0:
        return None
    ratio = (cost + (rebate or Decimal(0))) / (kwh * price)
    for unit, factor in _LITRES_PER.items():
        if abs(ratio - factor) <= _TOLERANCE * factor:
            return unit
    return None


def _pure_ev(fuel_type: str | None, secondary: str | None) -> bool:
    return normalize_fuel_type(fuel_type) is FuelTypeEnum.ELECTRIC and not (secondary or "").strip()


def upgrade(conn: Connection) -> None:
    """Move kWh charges saved per volume onto per kWh, restoring a divided price."""
    present = set(inspect(conn).get_table_names())
    if not present.issuperset(_TABLES):
        logger.info("168: fuel, vehicle, user or settings table missing, nothing to repair")
        return

    rows = conn.execute(
        select(
            _fuel.c.id,
            _fuel.c.kwh,
            _fuel.c.liters,
            _fuel.c.cost,
            _fuel.c.rebate,
            _fuel.c.price_per_unit,
            _vehicles.c.fuel_type,
            _vehicles.c.fuel_type_secondary,
            _vehicles.c.user_id,
        )
        .select_from(_fuel.outerjoin(_vehicles, _fuel.c.vin == _vehicles.c.vin))
        .where(
            _fuel.c.price_basis == "per_volume",
            _fuel.c.kwh > 0,
            func.coalesce(_fuel.c.propane_liters, 0) == 0,
        )
        .order_by(_fuel.c.id)
    ).all()

    units = _Units(conn)
    repaired = restored = cleared = skipped = 0
    for record_id, kwh, liters, cost, rebate, price, fuel_type, secondary, user_id in rows:
        leaked = bool(liters) and liters > 0
        if leaked and not _pure_ev(fuel_type, secondary):
            continue  # a plug-in hybrid's fill with litres: per volume prices the litres
        values: dict[str, object] = {"price_basis": "per_kwh"}
        if leaked:
            values["liters"] = None
        new_price = price
        if price is not None and price > 0:
            unit = _cost_unit(cost, rebate, kwh, price)
            evidence = _COST_SAYS[unit] if unit is not None else ""
            if unit is None:
                unit, evidence = units.volume(user_id)
                evidence = f"{evidence}, {unit}"
            new_price = (price * _LITRES_PER[unit]).quantize(_PRICE_PLACES, rounding=ROUND_HALF_UP)
            if new_price > UNIT_PRICE_MAX:
                logger.warning(
                    "168: fuel record %d left as it was: %s would make its price %s, too big",
                    record_id,
                    evidence,
                    new_price,
                )
                skipped += 1
                continue
            values["price_per_unit"] = new_price
        else:
            evidence = "no price"
        conn.execute(
            update(_fuel)
            .where(_fuel.c.id == record_id, _fuel.c.price_basis == "per_volume")
            .values(**values)
        )
        repaired += 1
        restored += int(new_price != price)
        cleared += int(leaked)
        logger.info(
            "168: fuel record %d per_volume -> per_kwh, price %s -> %s (%s)%s",
            record_id,
            price,
            new_price,
            evidence,
            ", leaked litres cleared" if leaked else "",
        )

    logger.info(
        "168: repaired %d kWh records (%d prices restored, %d leaked litres cleared), left %d",
        repaired,
        restored,
        cleared,
        skipped,
    )
