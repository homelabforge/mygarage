"""Relabel plug-in fill-ups the form saved with the car's fuel instead of the pump's.

Up to this release a new fill-up got the vehicle's own fuel type, so on a car
that fills and plugs in a range-extender's petrol saved as ``electric`` and a
petrol plug-in's charge as ``gasoline``. The form follows the amounts now. This
fixes the rows already stored, by ``app.utils.fill_fuel_type.settled_fuel_type``
(the same rule an old export goes through on import):

- Only vehicles that fill and plug in are read; every other vehicle's rows are
  never touched.
- Litres with no kWh, labelled electric (any case): the car's liquid fuel.
- kWh with no litres and no propane (by volume or a tank pair): ``electric``,
  whatever the label, blank included.
- Rows with both amounts, or neither, keep their label.

The economy doesn't move: litres win over the label, and kWh already reads as
a charge. The stored data can't tell the old default from a deliberate pick;
nearly every contradiction came from the default, so history is repaired once,
and a pick made after this stands.

Each changed row is logged with its id and old and new label, never its VIN.
Not FATAL: only a report's label is off. ``upgrade(conn)``: the work and the
stamp commit together. A second run changes nothing, since a settled row no
longer contradicts its amounts.
"""

from __future__ import annotations

import logging

from sqlalchemy import Connection, Integer, String, column, inspect, select, table, update

from app.models._types import ScaledNumeric
from app.utils.fill_fuel_type import plug_in_liquid_fuel, settled_fuel_type

logger = logging.getLogger(__name__)

FATAL = False

_TABLES = ("fuel_records", "vehicles")

_vehicles = table(
    "vehicles",
    column("vin", String),
    column("fuel_type", String),
    column("fuel_type_secondary", String),
)

_fuel = table(
    "fuel_records",
    column("id", Integer),
    column("vin", String),
    column("liters", ScaledNumeric(9, 3)),
    column("kwh", ScaledNumeric(8, 3)),
    column("propane_liters", ScaledNumeric(9, 3)),
    column("tank_size_kg", ScaledNumeric(7, 3)),
    column("tank_quantity", Integer),
    column("fuel_type_used", String),
)


def upgrade(conn: Connection) -> None:
    """Give plug-in fill-ups the label their amounts say."""
    if not set(inspect(conn).get_table_names()).issuperset(_TABLES):
        logger.info("171: no fuel_records or vehicles table, nothing to relabel")
        return

    fuels = {
        vin: (fuel_type, secondary)
        for vin, fuel_type, secondary in conn.execute(
            select(_vehicles.c.vin, _vehicles.c.fuel_type, _vehicles.c.fuel_type_secondary)
        )
        if plug_in_liquid_fuel(fuel_type, secondary) is not None
    }
    if not fuels:
        logger.info("171: no vehicle fills and plugs in, nothing to relabel")
        return

    rows = conn.execute(
        select(
            _fuel.c.id,
            _fuel.c.vin,
            _fuel.c.liters,
            _fuel.c.kwh,
            _fuel.c.propane_liters,
            _fuel.c.tank_size_kg,
            _fuel.c.tank_quantity,
            _fuel.c.fuel_type_used,
        )
        .where(_fuel.c.vin.in_(list(fuels)))
        .order_by(_fuel.c.id)
    ).all()

    relabelled = 0
    for record_id, vin, liters, kwh, propane, tank_kg, tank_qty, label in rows:
        fuel_type, secondary = fuels[vin]
        settled = settled_fuel_type(
            label,
            liters=liters,
            kwh=kwh,
            propane_liters=propane,
            tank_size_kg=tank_kg,
            tank_quantity=tank_qty,
            fuel_type=fuel_type,
            secondary=secondary,
        )
        if settled == label:
            continue
        conn.execute(update(_fuel).where(_fuel.c.id == record_id).values(fuel_type_used=settled))
        relabelled += 1
        logger.info("171: fuel record %d fuel type %s -> %s", record_id, label, settled)

    logger.info("171: relabelled %d fill-ups on %d plug-in vehicles", relabelled, len(fuels))
