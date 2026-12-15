"""The fuel a fill-up's label should name on a car that both fills up and plugs in.

The fuel form used to put the car's own fuel on every new fill-up, so a
range-extender's petrol saved as ``electric`` and a petrol plug-in's charge as
``gasoline``. The economy never cared (litres win, and kWh already reads as a
charge), but reports print the label. This is the one rule the repair
migration and the import of an old export both use, so they can't disagree.

The vehicles it covers are the form's ``takesBoth``: one fuel plugs in (it is
or contains ``electric``, or is ``plugin_hybrid``), one has a litres box (it
doesn't contain ``electric``, or contains ``hybrid``), and the primary isn't a
plain ``hybrid``. Every fuel has to be a word the app knows.
"""

from __future__ import annotations

from decimal import Decimal

from app.constants.fuel import FuelTypeEnum, normalize_fuel_type

_KNOWN = frozenset(fuel.value for fuel in FuelTypeEnum)


def plug_in_liquid_fuel(fuel_type: str | None, secondary: str | None) -> str | None:
    """The liquid fuel of a car that fills and plugs in, or None for any other car.

    The first of the primary and the secondary that doesn't contain
    ``electric``, as the form's ``liquidFuel`` picks it: a ``plugin_hybrid``
    primary gives ``plugin_hybrid``.
    """
    if fuel_type is None or not fuel_type.strip():
        return None
    fuels = [
        fuel.strip().lower() for fuel in (fuel_type, secondary) if fuel is not None and fuel.strip()
    ]
    if any(fuel not in _KNOWN for fuel in fuels) or fuels[0] == FuelTypeEnum.HYBRID.value:
        return None
    if not any("electric" in fuel or fuel == FuelTypeEnum.PLUGIN_HYBRID.value for fuel in fuels):
        return None
    # No known fuel contains both "electric" and "hybrid", so the litres box is
    # the first fuel without "electric".
    return next((fuel for fuel in fuels if "electric" not in fuel), None)


def _some(amount: Decimal | None) -> bool:
    return amount is not None and amount > 0


def settled_fuel_type(
    label: str | None,
    *,
    liters: Decimal | None,
    kwh: Decimal | None,
    propane_liters: Decimal | None,
    tank_size_kg: Decimal | None,
    tank_quantity: int | None,
    fuel_type: str | None,
    secondary: str | None,
) -> str | None:
    """The label a fill-up should carry: ``label`` unless it contradicts the amounts.

    Only on a car that fills and plugs in. Litres with no kWh, labelled
    electric, are the car's liquid fuel. kWh with no litres and no propane (by
    volume or a tank pair) are electric, whatever they were labelled, blank
    included. Both amounts, or neither, keep the label.
    """
    liquid = plug_in_liquid_fuel(fuel_type, secondary)
    if liquid is None:
        return label
    canonical = normalize_fuel_type(label)
    if _some(liters) and not _some(kwh):
        return liquid if canonical is FuelTypeEnum.ELECTRIC else label
    propane = _some(propane_liters) or (tank_size_kg is not None and tank_quantity is not None)
    if _some(kwh) and not _some(liters) and not propane and canonical is not FuelTypeEnum.ELECTRIC:
        return FuelTypeEnum.ELECTRIC.value
    return label
