"""Economy by ethanol blend, from the periods :func:`economy_periods` walks.

A period burns the tank its START endpoint left (``tank_ethanol_pct`` is the
tank after a fill), so its blend and its price come from the stop that made
that tank and the fills bought while driving, never from the fill that closes
it. Pure functions, no DB.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.constants.ethanol import ETHANOL_BANDS, band_for, gasoline_equivalent_ratio
from app.models.fuel import FuelRecord
from app.services.fuel_service import L_PER_100KM_PLACES, EconomyPeriod

BlendKind = Literal["tagged", "no_reading", "mixed"]

_L_PER_100KM_GRAIN = Decimal(1).scaleb(-L_PER_100KM_PLACES)


@dataclass(frozen=True)
class BlendTag:
    """How a period's tank is classed. ``band`` and ``reading`` are set only when tagged."""

    kind: BlendKind
    band: tuple[int, int] | None
    #: Plain mean of the start's and the during fills' readings.
    reading: Decimal | None


@dataclass(frozen=True)
class BlendBand:
    """One band's tagged periods, summed. Figures are None while it has none.

    ``mean_ethanol_pct`` and ``cost_per_km`` are unrounded; the consumption
    figures round half up to ``L_PER_100KM_PLACES``.
    """

    min_pct: int
    max_pct: int
    period_count: int
    distance_km: Decimal
    liters: Decimal
    #: Litres-weighted, so litres x ratio(mean) is the band's petrol-equivalent fuel.
    mean_ethanol_pct: Decimal | None
    l_per_100km: Decimal | None
    energy_adjusted_l_per_100km: Decimal | None
    priced_period_count: int
    #: Priced cost over priced distance only.
    cost_per_km: Decimal | None


@dataclass(frozen=True)
class FuelBlendBreakdown:
    """All four bands in ``ETHANOL_BANDS`` order, plus the periods no band took."""

    bands: tuple[BlendBand, ...]
    untagged_no_reading: int
    untagged_mixed: int
    excluded: int


def tank_reading(fill: FuelRecord) -> tuple[int, tuple[int, int]] | None:
    """A fill's tank blend and its band, or None when it has no reading.

    A stored value outside 0 to 100 got in around the API, so it isn't one.
    """
    pct = fill.tank_ethanol_pct
    if pct is None or (band := band_for(pct)) is None:
        return None
    return pct, band


def during_fills(period: EconomyPeriod) -> list[FuelRecord]:
    """Fills that went in while driving: everything before the close that isn't at its stop.

    The closing stop's own fills went in after the driving. A readingless fill
    can't be placed at a stop, so it always counts.
    """
    return [fill for fill in period.fills[:-1] if fill.odometer_km != period.record.odometer_km]


def _classify(
    period: EconomyPeriod,
) -> tuple[tuple[int, int], Decimal] | Literal["no_reading", "mixed"]:
    """The band and plain-mean reading of a period, or why it has none."""
    known: list[int] = []
    bands: set[tuple[int, int]] = set()
    missing = False
    for fill in (period.start, *during_fills(period)):
        if (reading := tank_reading(fill)) is None:
            missing = True
            continue
        pct, band = reading
        known.append(pct)
        bands.add(band)
    # Two bands are a fact even with a reading missing, so mixed goes first.
    if len(bands) > 1:
        return "mixed"
    if missing:
        return "no_reading"
    return bands.pop(), Decimal(sum(known)) / len(known)


def tag_period(period: EconomyPeriod) -> BlendTag:
    """Tag a period from its start and its during fills (the closing fill never counts)."""
    found = _classify(period)
    if isinstance(found, str):
        return BlendTag(found, None, None)
    band, reading = found
    return BlendTag("tagged", band, reading)


def period_cost(period: EconomyPeriod) -> Decimal | None:
    """What the period's litres cost, at the net price per litre of the fuel that made its tank.

    That fuel is the start stop plus the during fills. None unless every one of
    them has a cost (0 counts) and litres, and the litres add up to more than 0.
    """
    cost = Decimal(0)
    liters = Decimal(0)
    for fill in (*period.start_stop, *during_fills(period)):
        # A missed fill-up can carry a cost with no litres; counted as 0 L it would
        # skew the price per litre, so the period goes unpriced.
        if fill.cost is None or fill.liters is None:
            return None
        cost += fill.cost
        liters += fill.liters
    if liters <= 0:
        return None
    return period.liters * cost / liters


def _per_100km(liters: Decimal, distance_km: Decimal) -> Decimal:
    return (liters / distance_km * 100).quantize(_L_PER_100KM_GRAIN, rounding=ROUND_HALF_UP)


def _band(band: tuple[int, int], tagged: Sequence[tuple[EconomyPeriod, Decimal]]) -> BlendBand:
    lo, hi = band
    if not tagged:
        return BlendBand(lo, hi, 0, Decimal(0), Decimal(0), None, None, None, 0, None)
    liters = sum((period.liters for period, _ in tagged), Decimal(0))
    distance_km = sum((period.distance_km for period, _ in tagged), Decimal(0))
    mean = sum((period.liters * reading for period, reading in tagged), Decimal(0)) / liters
    priced = [(period, cost) for period, _ in tagged if (cost := period_cost(period)) is not None]
    priced_cost = sum((cost for _, cost in priced), Decimal(0))
    priced_km = sum((period.distance_km for period, _ in priced), Decimal(0))
    return BlendBand(
        min_pct=lo,
        max_pct=hi,
        period_count=len(tagged),
        distance_km=distance_km,
        liters=liters,
        mean_ethanol_pct=mean,
        l_per_100km=_per_100km(liters, distance_km),
        energy_adjusted_l_per_100km=_per_100km(
            liters * gasoline_equivalent_ratio(mean), distance_km
        ),
        priced_period_count=len(priced),
        cost_per_km=priced_cost / priced_km if priced else None,
    )


def blend_breakdown(periods: Iterable[EconomyPeriod]) -> FuelBlendBreakdown:
    """Group periods into the four bands.

    Towing and implausible periods go in no band and count as excluded, like
    the vehicle average leaves them out. The rest are tagged, mixed or have no
    reading, so every period lands in exactly one count.
    """
    tagged: dict[tuple[int, int], list[tuple[EconomyPeriod, Decimal]]] = {
        band: [] for band in ETHANOL_BANDS
    }
    no_reading = mixed = excluded = 0
    for period in periods:
        if period.towing or not period.plausible:
            excluded += 1
            continue
        found = _classify(period)
        if found == "mixed":
            mixed += 1
        elif found == "no_reading":
            no_reading += 1
        else:
            band, reading = found
            tagged[band].append((period, reading))
    return FuelBlendBreakdown(
        bands=tuple(_band(band, tagged[band]) for band in ETHANOL_BANDS),
        untagged_no_reading=no_reading,
        untagged_mixed=mixed,
        excluded=excluded,
    )
