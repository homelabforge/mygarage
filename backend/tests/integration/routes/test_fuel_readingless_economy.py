"""Issue #337 end to end: a fill-up with no odometer counts on every surface.

The reporter imported a partial fill-up with a blank odometer. It showed in
the history but its litres dropped out of the next full tank's figure, which
read 4.3045 L/100km instead of 58.04 L over 739 km = 7.8539.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fuel import FuelRecord
from app.models.vehicle import Vehicle

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.own_vehicle()]

REPORTER_CSV = """Date,Odometer (km),Liters,Full Tank
2032-01-01,10000,40,True
2032-01-10,,26.23,False
2032-01-20,10739,31.81,True
"""


async def _import(client: AsyncClient, headers: dict, vin: str, body: str) -> None:
    r = await client.post(
        f"/api/import/vehicles/{vin}/fuel/csv",
        headers=headers,
        files={"file": ("fuel.csv", BytesIO(body.encode()), "text/csv")},
        data={"skip_duplicates": "false"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["error_count"] == 0, data
    assert data["success_count"] == body.strip().count("\n"), data


async def _fuel_list(client: AsyncClient, headers: dict, vin: str) -> dict[str, Any]:
    r = await client.get(f"/api/vehicles/{vin}/fuel", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _figures(listing: dict[str, Any]) -> list[tuple[Decimal, Decimal | None]]:
    """``(odometer, l_per_100km)`` for each scored record, oldest first."""
    scored = [r for r in listing["records"] if r["l_per_100km"] is not None]
    scored.sort(key=lambda r: Decimal(str(r["odometer_km"])))
    return [(Decimal(str(r["odometer_km"])), _dec(r["l_per_100km"])) for r in scored]


async def test_csv_imported_partial_with_no_odometer_counts(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle
) -> None:
    vin = own_vehicle.vin
    await _import(client, auth_headers, vin, REPORTER_CSV)

    listing = await _fuel_list(client, auth_headers, vin)
    closing = next(r for r in listing["records"] if _dec(r["odometer_km"]) == Decimal("10739"))
    assert _dec(closing["l_per_100km"]) == Decimal("7.8539")
    assert _dec(listing["average_l_per_100km"]) == Decimal("7.8539")

    detail = await client.get(f"/api/vehicles/{vin}/fuel/{closing['id']}", headers=auth_headers)
    assert detail.status_code == 200, detail.text
    assert _dec(detail.json()["l_per_100km"]) == Decimal("7.8539")

    dashboard = await client.get("/api/dashboard", headers=auth_headers)
    assert dashboard.status_code == 200, dashboard.text
    card = next(v for v in dashboard.json()["vehicles"] if v["vin"] == vin)
    assert _dec(card["average_l_per_100km"]) == Decimal("7.8539")

    analytics = await client.get(f"/api/analytics/vehicles/{vin}", headers=auth_headers)
    assert analytics.status_code == 200, analytics.text
    assert _dec(analytics.json()["fuel_economy"]["average_l_per_100km"]) == Decimal("7.8539")


async def test_compare_counts_an_unpriced_partial(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle
) -> None:
    """The partial has no cost. Compare used to load priced fill-ups only."""
    vin = own_vehicle.vin
    await _import(
        client,
        auth_headers,
        vin,
        """Date,Odometer (km),Liters,Full Tank,Total Cost
2032-01-01,10000,40,True,60
2032-01-10,,26.23,False,
2032-01-20,10739,31.81,True,48
""",
    )

    r = await client.get(
        f"/api/analytics/vehicles/{vin}/compare",
        params={
            "period1_start": "2032-01-01",
            "period1_end": "2032-01-31",
            "period2_start": "2032-02-01",
            "period2_end": "2032-02-28",
        },
        headers=auth_headers,
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert _dec(body["period1_avg_l_per_100km"]) == Decimal("7.8539")
    assert _dec(body["period1_total_cost"]) == Decimal("108")


async def test_creating_the_closing_tank_scores_it_with_the_partial(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session: AsyncSession
) -> None:
    vin = own_vehicle.vin
    db_session.add_all(
        [
            FuelRecord(
                vin=vin,
                date=date(2032, 1, 1),
                odometer_km=Decimal("10000"),
                liters=Decimal("40"),
                is_full_tank=True,
            ),
            FuelRecord(
                vin=vin, date=date(2032, 1, 10), liters=Decimal("26.23"), is_full_tank=False
            ),
        ]
    )
    await db_session.commit()

    r = await client.post(
        f"/api/vehicles/{vin}/fuel",
        json={
            "vin": vin,
            "date": "2032-01-20",
            "odometer_km": 10739,
            "liters": 31.81,
            "is_full_tank": True,
        },
        headers=auth_headers,
    )

    assert r.status_code == 201, r.text
    assert _dec(r.json()["l_per_100km"]) == Decimal("7.8539")


async def test_a_date_only_edit_moves_a_timed_partial(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session: AsyncSession
) -> None:
    """A PUT of the date alone keeps filled_at on the old day. The partial
    follows its new date, after the 08:00 tank (Codex R1-H1)."""
    vin = own_vehicle.vin
    partial = FuelRecord(
        vin=vin,
        date=date(2032, 1, 19),
        filled_at=datetime(2032, 1, 19, 18, 0),
        liters=Decimal("10"),
        is_full_tank=False,
    )
    db_session.add_all(
        [
            FuelRecord(
                vin=vin,
                date=date(2032, 1, 1),
                odometer_km=Decimal("10000"),
                liters=Decimal("40"),
                is_full_tank=True,
            ),
            FuelRecord(
                vin=vin,
                date=date(2032, 1, 20),
                filled_at=datetime(2032, 1, 20, 8, 0),
                odometer_km=Decimal("10739"),
                liters=Decimal("31.81"),
                is_full_tank=True,
            ),
            partial,
            FuelRecord(
                vin=vin,
                date=date(2032, 2, 10),
                odometer_km=Decimal("11400"),
                liters=Decimal("40"),
                is_full_tank=True,
            ),
        ]
    )
    await db_session.commit()
    before = [(Decimal("10739"), Decimal("5.6576")), (Decimal("11400"), Decimal("6.0514"))]
    assert _figures(await _fuel_list(client, auth_headers, vin)) == before

    r = await client.put(
        f"/api/vehicles/{vin}/fuel/{partial.id}", json={"date": "2032-01-20"}, headers=auth_headers
    )
    assert r.status_code == 200, r.text

    after = [(Decimal("10739"), Decimal("4.3045")), (Decimal("11400"), Decimal("7.5643"))]
    assert _figures(await _fuel_list(client, auth_headers, vin)) == after


# A reading-less fill-up on a full tank's day, and a partial at a full tank's
# own reading and day. Both have to land in the same tank after a round trip,
# which renumbers every record.
SAME_DAY_CSV = """Date,Odometer (km),Liters,Full Tank
2032-01-01,10000,40,True
2032-01-20,10739,31.81,True
2032-01-20,,10,False
2032-02-10,11400,40,True
2032-03-01,12000,30,True
2032-03-01,12000,10,False
2032-03-20,12600,40,True
"""
SAME_DAY_FIGURES = [
    (Decimal("10739"), Decimal("5.6576")),
    (Decimal("11400"), Decimal("6.0514")),
    (Decimal("12000"), Decimal("6.6667")),
    (Decimal("12600"), Decimal("6.6667")),
]


async def test_same_day_placement_survives_an_export_round_trip(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    db_session: AsyncSession,
    test_user: dict[str, Any],
) -> None:
    vin_a = own_vehicle.vin
    await _import(client, auth_headers, vin_a, SAME_DAY_CSV)
    assert _figures(await _fuel_list(client, auth_headers, vin_a)) == SAME_DAY_FIGURES

    exported = await client.get(
        f"/api/export/vehicles/{vin_a}/fuel/csv", params={"units": "metric"}, headers=auth_headers
    )
    assert exported.status_code == 200, exported.text

    vin_b = "RTB" + vin_a[3:]
    db_session.add(
        Vehicle(
            vin=vin_b,
            user_id=test_user["id"],
            nickname="Round Trip",
            vehicle_type="Car",
            year=2015,
            make="Honda",
            model="Fit",
        )
    )
    await db_session.commit()
    try:
        await _import(client, auth_headers, vin_b, exported.text)
        assert _figures(await _fuel_list(client, auth_headers, vin_b)) == SAME_DAY_FIGURES
    finally:
        await db_session.rollback()
        stored = await db_session.get(Vehicle, vin_b)
        if stored is not None:
            await db_session.delete(stored)
            await db_session.commit()
