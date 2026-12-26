"""A fill-up with two fuels reads as one stop to economy and the blend section (#344, R19).

The same stop logged as one lined fill-up, or as a partial and a full at the
same reading and date with the same litres and total, gives the same L/100km,
L/hr, vehicle averages and blend bands. Nothing in economy or fuel_blend reads
the lines; the lined record's own row carries the totals. So these are
regression guards on R19: before the lines existed they went red only because
the lined POST did.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient

from app.models.vehicle import Vehicle
from tests._fuel_lines import decimal_or_none, two_fuel_lines

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85"),
]

FLEX = {"fuel_type": "gasoline", "fuel_type_secondary": "e85"}
BLENDS = "/api/analytics/vehicles/{vin}/fuel-blends"
DAYS = ("2026-10-01", "2026-10-15", "2026-11-01")


async def _post(client: AsyncClient, headers: dict[str, str], vin: str, **fields: Any) -> int:
    body = {"vin": vin, "is_full_tank": True, **fields}
    r = await client.post(f"/api/vehicles/{vin}/fuel", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _three_stops(
    client: AsyncClient,
    headers: dict[str, str],
    vin: str,
    axis: str,
    readings: tuple[int, int, int],
    *,
    lined: bool,
    pcts: tuple[int | None, int | None, int | None] = (None, None, None),
) -> tuple[int, int]:
    """A full tank, the two-pump stop, then a full tank: the stop's and the last fill's ids.

    The stop is one lined fill-up, or E85 as a partial then gasoline as a full,
    same reading, same day, same 50 L for 60.00. Only the full carries the tank
    figure, as the form would put it.
    """
    start, middle, last = readings

    def at(n: int, reading: int, pct: int | None) -> dict[str, Any]:
        return {"date": DAYS[n], axis: reading, "tank_ethanol_pct": pct}

    await _post(client, headers, vin, **at(0, start, pcts[0]), liters="40.000", cost="48.00")
    if lined:
        stop = await _post(client, headers, vin, **at(1, middle, pcts[1]), lines=two_fuel_lines())
    else:
        await _post(
            client,
            headers,
            vin,
            **at(1, middle, None),
            is_full_tank=False,
            fuel_type_used="e85",
            liters="20.000",
            cost="30.00",
        )
        stop = await _post(
            client,
            headers,
            vin,
            **at(1, middle, pcts[1]),
            fuel_type_used="gasoline",
            liters="30.000",
            cost="30.00",
        )
    end = await _post(client, headers, vin, **at(2, last, pcts[2]), liters="45.000", cost="54.00")
    return stop, end


@pytest.mark.parametrize(
    ("axis", "readings", "figure", "average", "expected"),
    [
        pytest.param(
            "odometer_km",
            (10000, 10500, 11000),
            "l_per_100km",
            "average_l_per_100km",
            # 50 L over 500 km, 45 L over 500 km, 95 L over 1000 km.
            (Decimal("10.0000"), Decimal("9.0000"), Decimal("9.5")),
            id="distance",
        ),
        pytest.param(
            "engine_hours",
            (100, 110, 120),
            "l_per_hr",
            "average_l_per_hr",
            (Decimal("5"), Decimal("4.5"), Decimal("4.75")),
            id="hours",
        ),
    ],
)
async def test_one_stop_reads_the_same_as_a_partial_and_a_full(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    new_vehicle: Any,
    axis: str,
    readings: tuple[int, int, int],
    figure: str,
    average: str,
    expected: tuple[Decimal, Decimal, Decimal],
) -> None:
    lined_vin = own_vehicle.vin
    paired_vin = await new_vehicle(**FLEX)
    lined_ids = await _three_stops(client, auth_headers, lined_vin, axis, readings, lined=True)
    paired_ids = await _three_stops(client, auth_headers, paired_vin, axis, readings, lined=False)

    seen: list[tuple[Decimal | None, ...]] = []
    for vin, ids in ((lined_vin, lined_ids), (paired_vin, paired_ids)):
        r = await client.get(f"/api/vehicles/{vin}/fuel", headers=auth_headers)
        assert r.status_code == 200, r.text
        by_id = {record["id"]: record for record in r.json()["records"]}
        seen.append(
            (
                *(decimal_or_none(by_id[record_id][figure]) for record_id in ids),
                decimal_or_none(r.json()[average]),
            )
        )

    assert seen[0] == seen[1] == expected, seen


async def test_one_stop_gives_the_same_blend_bands_as_a_partial_and_a_full(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    new_vehicle: Any,
) -> None:
    """Blend plan section 5: the full at the stop carries the lined fill's figure, the partial none."""
    lined_vin = own_vehicle.vin
    paired_vin = await new_vehicle(**FLEX)
    readings = (10000, 10500, 11000)
    pcts = (10, 40, 60)
    await _three_stops(
        client, auth_headers, lined_vin, "odometer_km", readings, lined=True, pcts=pcts
    )
    await _three_stops(
        client, auth_headers, paired_vin, "odometer_km", readings, lined=False, pcts=pcts
    )

    summaries: list[dict[str, Any]] = []
    for vin in (lined_vin, paired_vin):
        r = await client.get(BLENDS.format(vin=vin), headers=auth_headers)
        assert r.status_code == 200, r.text
        body = r.json()
        summaries.append(
            {
                "bands": [
                    {
                        key: decimal_or_none(v) if isinstance(v, str) else v
                        for key, v in band.items()
                    }
                    for band in body["bands"]
                ],
                **{key: body[key] for key in ("untagged_no_reading", "untagged_mixed", "excluded")},
            }
        )

    lined, paired = summaries
    # Both tanks land in a band, so equal can't mean two empty sections.
    assert sum(band["period_count"] for band in lined["bands"]) == 2
    assert lined == paired
