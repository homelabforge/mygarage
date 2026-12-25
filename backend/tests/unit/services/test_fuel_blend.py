"""Economy by ethanol blend: tagging, bands, energy and cost (pure, no DB).

A period burns the tank its START endpoint left, so its blend and its price
come from the start stop and the fills bought while driving, never from the
fill that closes it.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from app.constants.ethanol import band_for, gasoline_equivalent_ratio
from app.models.fuel import FuelRecord
from app.services.fuel_blend import (
    BlendBand,
    BlendTag,
    blend_breakdown,
    during_fills,
    period_cost,
    tag_period,
)
from app.services.fuel_service import EconomyPeriod, economy_periods, economy_sequence

pytestmark = pytest.mark.unit

MIXED = BlendTag("mixed", None, None)
NO_READING = BlendTag("no_reading", None, None)


def _fr(
    id: int,
    day: int,
    odo: str | None,
    liters: str | None,
    *,
    full: bool,
    pct: int | None = None,
    cost: str | None = None,
    **fields: Any,
) -> FuelRecord:
    """A fill-up on day ``day`` of 2026. ``pct`` is the tank's ethanol after it."""
    return FuelRecord(
        id=id,
        vin="ETHANOLBLEND00004",
        date=date(2026, 1, 1) + timedelta(days=day - 1),
        odometer_km=Decimal(odo) if odo is not None else None,
        liters=Decimal(liters) if liters is not None else None,
        is_full_tank=full,
        tank_ethanol_pct=pct,
        cost=Decimal(cost) if cost is not None else None,
        **fields,
    )


def _tags(periods: list[EconomyPeriod]) -> list[BlendTag]:
    return [tag_period(period) for period in periods]


def _cents(value: Decimal | None) -> Decimal:
    assert value is not None
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _per_km(value: Decimal | None) -> Decimal:
    assert value is not None
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


# --- 1. The off-by-one ---


def test_a_period_takes_the_blend_of_the_tank_it_started_with() -> None:
    """Parent §6: the period ending at fill 3 burned fill 2's E40, not fill 3's E80."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=10),
            _fr(2, 10, "10500", "40", full=True, pct=40),
            _fr(3, 20, "11000", "40", full=True, pct=80),
        ]
    )

    assert [period.record.id for period in periods] == [2, 3]
    assert _tags(periods) == [
        BlendTag("tagged", (0, 15), Decimal(10)),
        BlendTag("tagged", (36, 50), Decimal(40)),
    ]


# --- 2 and 3. Mixed and no reading ---


@pytest.mark.parametrize(
    ("during", "tag"),
    [(80, MIXED), (12, BlendTag("tagged", (0, 15), Decimal(11)))],
    ids=["another-band", "same-band"],
)
def test_a_readingless_partial_joins_the_tag(during: int, tag: BlendTag) -> None:
    """Fuel bought while driving changes the tank: E80 makes it mixed, E12 keeps E0-15."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=10),
            _fr(2, 5, None, "20", full=False, pct=during),
            _fr(3, 10, "10500", "30", full=True),
        ]
    )

    assert _tags(periods) == [tag]


def test_a_start_with_no_reading_has_no_reading() -> None:
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True),
            _fr(2, 10, "10500", "40", full=True, pct=10),
        ]
    )

    assert _tags(periods) == [NO_READING]


def test_a_during_fill_with_no_reading_leaves_the_period_untagged() -> None:
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=10),
            _fr(2, 5, "10250", "20", full=False),
            _fr(3, 10, "10500", "20", full=True, pct=10),
        ]
    )

    assert _tags(periods) == [NO_READING]


def test_two_bands_win_over_a_missing_reading() -> None:
    """Two bands are a fact even when a reading is missing, so mixed wins."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=10),
            _fr(2, 4, "10200", "15", full=False, pct=80),
            _fr(3, 7, "10350", "10", full=False),
            _fr(4, 10, "10500", "15", full=True, pct=10),
        ]
    )

    assert _tags(periods) == [MIXED]


# --- 4. Band edges ---


@pytest.mark.parametrize(
    ("pct", "band"),
    [
        (0, (0, 15)),
        (15, (0, 15)),
        (16, (16, 35)),
        (35, (16, 35)),
        (36, (36, 50)),
        (50, (36, 50)),
        (51, (51, 100)),
        (100, (51, 100)),
        (101, None),
        (-1, None),
    ],
)
def test_band_edges(pct: int, band: tuple[int, int] | None) -> None:
    """R7's edges; a stored value outside 0 to 100 isn't a reading at all."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=pct),
            _fr(2, 10, "10500", "40", full=True),
        ]
    )

    assert band_for(pct) == band
    expected = NO_READING if band is None else BlendTag("tagged", band, Decimal(pct))
    assert _tags(periods) == [expected]


# --- 5. Excluded periods ---


def test_towing_and_implausible_periods_are_excluded_from_every_band() -> None:
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=10),
            _fr(2, 5, "10500", "40", full=True, pct=10, is_hauling=True),  # towing
            _fr(3, 10, "11000", "40", full=True, pct=10),  # E0-15
            _fr(4, 12, "11100", "60", full=True, pct=10),  # 60 L/100km, implausible
            _fr(5, 15, "11600", "40", full=True, pct=80, missed_fillup=True),  # void
            _fr(6, 20, "12100", "40", full=True),  # E80 from the missed one
            _fr(7, 25, "12600", "40", full=True, pct=10),  # no reading at 6
            _fr(8, 27, None, "20", full=False, pct=80),
            _fr(9, 30, "13100", "20", full=True),  # mixed
            _fr(10, 35, "13600", "40", full=True),  # no reading at 9
        ]
    )

    breakdown = blend_breakdown(periods)

    assert [period.record.id for period in periods] == [2, 3, 4, 6, 7, 9, 10]
    assert [(b.min_pct, b.max_pct) for b in breakdown.bands] == [
        (0, 15),
        (16, 35),
        (36, 50),
        (51, 100),
    ]
    assert [b.period_count for b in breakdown.bands] == [1, 0, 0, 1]
    assert [b.distance_km for b in breakdown.bands] == [500, 0, 0, 500]
    assert breakdown.untagged_no_reading == 2
    assert breakdown.untagged_mixed == 1
    assert breakdown.excluded == 2
    counted = (
        sum(b.period_count for b in breakdown.bands)
        + breakdown.untagged_no_reading
        + breakdown.untagged_mixed
        + breakdown.excluded
    )
    assert counted == len(periods)
    # The missed endpoint re-anchors, and its E80 tags the next period.
    assert periods[3].start.id == 5
    assert tag_period(periods[3]) == BlendTag("tagged", (51, 100), Decimal(80))
    assert breakdown.bands[1] == BlendBand(
        min_pct=16,
        max_pct=35,
        period_count=0,
        distance_km=Decimal(0),
        liters=Decimal(0),
        mean_ethanol_pct=None,
        l_per_100km=None,
        energy_adjusted_l_per_100km=None,
        priced_period_count=0,
        cost_per_km=None,
    )


# --- 6 and 7. Energy and band figures ---


def test_energy_ratio_anchors() -> None:
    assert gasoline_equivalent_ratio(0) == 1
    assert gasoline_equivalent_ratio(70) == Decimal(88051) / Decimal(115400)
    ten_at_e70 = Decimal(10) * gasoline_equivalent_ratio(Decimal(70))
    assert ten_at_e70.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) == Decimal("7.6301")


def test_band_figures_by_hand() -> None:
    """40 L over 500 km at E70 and 30 L over 400 km at E80.

    The mean is litres-weighted, 5200 / 70 = E74.2857..., and the energy figure
    uses it unrounded: 5.8216, where E74.3 would give 5.8213.
    """
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "50", full=True, pct=70),
            _fr(2, 10, "10500", "40", full=True, pct=80),
            _fr(3, 20, "10900", "30", full=True),
        ]
    )

    band = blend_breakdown(periods).bands[3]

    assert (band.period_count, band.distance_km, band.liters) == (2, 900, 70)
    assert band.l_per_100km == Decimal("7.7778")
    assert band.mean_ethanol_pct is not None
    assert band.mean_ethanol_pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) == Decimal("74.3")
    assert band.energy_adjusted_l_per_100km == Decimal("5.8216")


def test_band_consumption_rounds_half_up() -> None:
    """155.557 L over 2000 km is exactly 7.77785; half-even would say 7.7778."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, pct=0),
            _fr(2, 30, "12000", "155.557", full=True),
        ]
    )

    assert blend_breakdown(periods).bands[0].l_per_100km == Decimal("7.7779")


# --- 8. Cost from the start stop ---


def test_cost_comes_from_the_start_stop_not_the_refill() -> None:
    """50 L for 50.00 made the tank, so 40 L of it cost 40.00: 0.08 per km, not 0.12."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "50", full=True, pct=85, cost="50.00"),
            _fr(2, 10, "10500", "40", full=True, pct=10, cost="60.00"),
        ]
    )

    assert [period_cost(period) for period in periods] == [Decimal("40.00")]
    assert _per_km(blend_breakdown(periods).bands[3].cost_per_km) == Decimal("0.0800")


def test_an_unpriced_start_leaves_its_period_out_of_cost_per_km() -> None:
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "50", full=True, pct=85, cost="50.00"),
            _fr(2, 10, "10500", "40", full=True, pct=85),
            _fr(3, 20, "11000", "40", full=True, pct=10, cost="60.00"),
        ]
    )

    band = blend_breakdown(periods).bands[3]

    assert [period_cost(period) for period in periods] == [Decimal("40.00"), None]
    assert (band.period_count, band.priced_period_count) == (2, 1)
    assert band.cost_per_km == Decimal("0.08")  # 40.00 over the priced 500 km only


def test_a_free_start_is_priced_at_zero() -> None:
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "50", full=True, pct=85, cost="0.00"),
            _fr(2, 10, "10500", "40", full=True, cost="60.00"),
        ]
    )

    assert [period_cost(period) for period in periods] == [Decimal(0)]
    assert blend_breakdown(periods).bands[3].cost_per_km == Decimal(0)


def test_a_during_fill_counts_in_the_price() -> None:
    """50 L burned at 70.00 / 60 L: 0.1167 per km, 0.1000 without the partial."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "50", full=True, pct=75, cost="50.00"),
            _fr(2, 5, "10250", "10", full=False, pct=72, cost="20.00"),
            _fr(3, 10, "10500", "40", full=True, pct=10, cost="60.00"),
        ]
    )

    (period,) = periods
    assert _cents(period_cost(period)) == Decimal("58.33")
    assert _per_km(blend_breakdown(periods).bands[3].cost_per_km) == Decimal("0.1167")


def test_a_during_fill_with_no_cost_leaves_the_period_unpriced() -> None:
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "50", full=True, cost="50.00"),
            _fr(2, 5, "10250", "10", full=False),
            _fr(3, 10, "10500", "40", full=True, cost="60.00"),
        ]
    )

    assert [period_cost(period) for period in periods] == [None]


@pytest.mark.parametrize("liters", [None, "0"], ids=["unknown-size", "zero-litres"])
def test_a_start_stop_with_no_litres_leaves_the_period_unpriced(liters: str | None) -> None:
    """A missed fill-up of unknown or zero size has no price per litre, even for free."""
    periods = economy_periods(
        [
            _fr(1, 1, "10000", liters, full=True, cost="0.00", missed_fillup=True),
            _fr(2, 10, "10500", "40", full=True, cost="60.00"),
        ]
    )

    assert [period_cost(period) for period in periods] == [None]


def test_a_priced_fill_with_no_litres_leaves_the_period_unpriced() -> None:
    """A missed full can carry a cost with no litres. Counting it as 0 L would price
    the next tank at 80.00 / 20 L, so it goes unpriced instead."""
    partial = _fr(2, 10, "10500", "20", full=False, cost="30.00")
    missed = _fr(3, 10, "10500", None, full=True, cost="50.00", missed_fillup=True)
    periods = economy_periods(
        [
            _fr(1, 1, "10000", "40", full=True, cost="40.00"),
            partial,
            missed,
            _fr(4, 20, "11000", "40", full=True, cost="60.00"),
        ]
    )

    assert [period.start_stop for period in periods] == [(partial, missed)]
    assert [period_cost(period) for period in periods] == [None]


# --- 9, 10. Stops ---


def test_a_stop_partial_is_fuel_for_the_next_period() -> None:
    """A partial at the closing odometer went in after the driving, so it's not a
    during fill there; it's part of the stop that makes the next tank."""
    records = [
        _fr(1, 1, "10000", "40", full=True, pct=10, cost="40.00"),
        _fr(2, 10, "10500", "20", full=False, pct=70, cost="30.00"),
        _fr(3, 10, "10500", "30", full=True, pct=10, cost="30.00"),
        _fr(4, 20, "11000", "40", full=True),
    ]

    first, second = economy_periods(records)

    assert during_fills(first) == []
    assert tag_period(first) == BlendTag("tagged", (0, 15), Decimal(10))
    assert [record.id for record in second.start_stop] == [2, 3]
    assert period_cost(second) == Decimal("48.00")  # 40 L at 60.00 / 50 L


def _lined_stop() -> list[FuelRecord]:
    return [
        _fr(1, 1, "10000", "40", full=True, pct=10, cost="40.00"),
        _fr(2, 10, "10500", "50", full=True, pct=40, cost="60.00"),
        _fr(4, 20, "11000", "40", full=True, cost="50.00"),
    ]


def _pair_stop() -> list[FuelRecord]:
    return [
        _fr(1, 1, "10000", "40", full=True, pct=10, cost="40.00"),
        _fr(2, 10, "10500", "20", full=False, cost="30.00"),
        _fr(3, 10, "10500", "30", full=True, pct=40, cost="30.00"),
        _fr(4, 20, "11000", "40", full=True, cost="50.00"),
    ]


def test_one_record_and_a_partial_plus_full_stop_agree() -> None:
    lined = blend_breakdown(economy_periods(_lined_stop()))
    pair = blend_breakdown(economy_periods(_pair_stop()))

    assert [b.period_count for b in lined.bands] == [1, 0, 1, 0]
    assert pair == lined


# --- 11. What a period knows about its walk ---


def test_a_period_knows_its_start_its_start_stop_and_its_fills() -> None:
    a = _fr(1, 1, "10000", "40", full=True)
    partial = _fr(2, 5, "10200", "10", full=False)
    b = _fr(3, 10, "10500", "30", full=True)
    c = _fr(4, 20, "11000", "40", full=True)

    first, second = economy_periods([c, b, partial, a])

    assert first.start is a
    assert first.start_stop == (a,)
    assert first.fills == (partial, b)
    assert second.start is b
    assert second.start_stop[-1] is b
    assert second.fills == (c,)


# --- 12. A readingless partial inside a stop (R2-H1) ---


def test_a_readingless_partial_between_a_stops_fills_stays_a_during_fill() -> None:
    a = _fr(1, 1, "10000", "40", full=True, pct=10, cost="40.00")
    readingless = _fr(2, 3, None, "10", full=False, pct=12, cost="12.00")
    partial = _fr(3, 5, "10500", "20", full=False, pct=70, cost="30.00")
    full = _fr(4, 5, "10500", "30", full=True, pct=70, cost="30.00")
    last = _fr(5, 10, "11000", "40", full=True)
    records = [last, full, partial, readingless, a]

    assert economy_sequence(records, "odometer_km") == [a, partial, readingless, full, last]

    first, second = economy_periods(records)

    assert during_fills(first) == [readingless]
    assert tag_period(first) == BlendTag("tagged", (0, 15), Decimal(11))
    assert second.start_stop == (partial, full)
    assert period_cost(second) == Decimal("48.00")  # 40 L at 60.00 / 50 L


# --- 13. Top-off (F-8) and a missed endpoint ---


def test_a_top_off_stop_takes_in_the_tank_before_it() -> None:
    first_full = _fr(1, 1, "10000", "40", full=True, cost="40.00")
    tank = _fr(2, 10, "10500", "30", full=True, cost="36.00")
    top_off = _fr(3, 10, "10500", "5", full=True, pct=40, cost="7.50")
    last = _fr(4, 20, "11000", "40", full=True)

    periods = economy_periods([last, top_off, tank, first_full])

    assert [period.record.id for period in periods] == [2, 4]
    after = periods[1]
    assert after.start is top_off
    assert after.start_stop == (tank, top_off)
    assert _cents(period_cost(after)) == Decimal("49.71")  # 40 L at 43.50 / 35 L
    assert tag_period(after) == BlendTag("tagged", (36, 50), Decimal(40))


def test_a_missed_endpoint_hands_its_stop_on() -> None:
    start = _fr(1, 1, "10000", "40", full=True, cost="40.00")
    partial = _fr(2, 10, "10500", "20", full=False, cost="30.00")
    missed = _fr(3, 10, "10500", "30", full=True, pct=40, cost="30.00", missed_fillup=True)
    last = _fr(4, 20, "11000", "40", full=True)

    (period,) = economy_periods([start, partial, missed, last])

    assert period.start is missed
    assert period.start_stop == (partial, missed)
    assert period_cost(period) == Decimal("48.00")


def _top_off_run(count: int) -> list[FuelRecord]:
    """A full tank, ``count`` top-offs at the next reading, then a tank that burns them all."""
    return [
        _fr(1, 1, "10000", "40", full=True),
        *(_fr(2 + n, 10, "10500", "1", full=True) for n in range(count)),
        _fr(count + 2, 20, "11000", "40", full=True),
    ]


def _best_of_three(records: list[FuelRecord]) -> tuple[float, list[EconomyPeriod]]:
    times: list[float] = []
    periods: list[EconomyPeriod] = []
    for _ in range(3):
        began = time.perf_counter()
        periods = economy_periods(records)
        times.append(time.perf_counter() - began)
    return min(times), periods


def test_a_run_of_top_offs_costs_linear_time() -> None:
    # Each top-off used to copy the whole stop before it, so a run of them cost its square.
    small, _ = _best_of_three(_top_off_run(5000))
    run = _top_off_run(20000)
    large, periods = _best_of_three(run)

    assert periods[-1].start_stop == tuple(run[1:-1])
    # Linear is about 4x for 4x the fills; the copying was past 10x.
    assert large < 7 * small, (small, large)
