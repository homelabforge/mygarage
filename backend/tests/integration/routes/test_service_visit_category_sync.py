"""Adding or deleting a single line item keeps the visit's stored category current.

While any line is blank (or unknown) the stored category never changes, whatever
it is, no category included: the split counts that line under its visit's
category. Otherwise a valid one stays while a line carries it, else it moves to
the first line's category in id order, and with no lines it's left alone.
"""

from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.service_line_item import ServiceLineItem
from app.models.vehicle import Vehicle

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _create(
    client: AsyncClient,
    headers: dict[str, str],
    vin: str,
    items: list[dict[str, Any]],
    *,
    service_category: str | None = None,
) -> dict[str, Any]:
    """POST a visit with these line items (and a visit-level category, if given)."""
    payload: dict[str, Any] = {"date": "2026-03-01", "line_items": items}
    if service_category is not None:
        payload["service_category"] = service_category
    r = await client.post(f"/api/vehicles/{vin}/service-visits", json=payload, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def _get(
    client: AsyncClient, headers: dict[str, str], vin: str, visit_id: int
) -> dict[str, Any]:
    """The visit as GET reads it back."""
    r = await client.get(f"/api/vehicles/{vin}/service-visits/{visit_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _add(
    client: AsyncClient, headers: dict[str, str], vin: str, visit_id: int, item: dict[str, Any]
) -> None:
    """POST one line item to the visit."""
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits/{visit_id}/line-items", json=item, headers=headers
    )
    assert r.status_code == 201, r.text


async def _delete(
    client: AsyncClient, headers: dict[str, str], vin: str, visit_id: int, item_id: int
) -> None:
    """DELETE one line item from the visit."""
    r = await client.delete(
        f"/api/vehicles/{vin}/service-visits/{visit_id}/line-items/{item_id}", headers=headers
    )
    assert r.status_code == 204, r.text


async def _breakdown(
    client: AsyncClient, headers: dict[str, str], vin: str
) -> list[tuple[str, Decimal]]:
    """The vehicle's service cost by category, as its Analytics page reads it."""
    r = await client.get(f"/api/analytics/vehicles/{vin}", headers=headers)
    assert r.status_code == 200, r.text
    return [
        (row["category"], Decimal(str(row["amount"])))
        for row in r.json()["cost_analysis"]["service_category_breakdown"]
    ]


async def test_adding_the_first_categorized_line_sets_the_visit_category(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A visit with no category and no lines left picks up the first categorized
    line added to it. With a blank line still there it wouldn't (see below)."""
    vin = str(test_vehicle["vin"])
    body = await _create(client, auth_headers, vin, [{"description": "Wash"}])
    assert body["service_category"] is None
    await _delete(client, auth_headers, vin, body["id"], body["line_items"][0]["id"])

    await _add(
        client,
        auth_headers,
        vin,
        body["id"],
        {"description": "Frame sliders", "category": "Upgrades", "cost": "189.00"},
    )

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Upgrades"


async def test_a_blank_line_holds_a_visit_with_no_category_when_a_line_is_added(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """No category reads as Maintenance, so the blank brake pads count there. An LED
    line added next to them mustn't drag their $400 into Upgrades."""
    vin = own_vehicle.vin
    body = await _create(
        client, auth_headers, vin, [{"description": "Brake pads", "cost": "400.00"}]
    )
    assert body["service_category"] is None

    await _add(
        client,
        auth_headers,
        vin,
        body["id"],
        {"description": "LED", "category": "Upgrades", "cost": "150.00"},
    )

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] is None
    assert await _breakdown(client, auth_headers, vin) == [
        ("Maintenance", Decimal("400.00")),
        ("Upgrades", Decimal("150.00")),
    ]


async def test_adding_a_line_keeps_an_existing_first_category(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A line added after the first categorized one doesn't take the visit over."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client, auth_headers, vin, [{"description": "Oil change", "category": "Maintenance"}]
    )
    assert body["service_category"] == "Maintenance"

    await _add(
        client, auth_headers, vin, body["id"], {"description": "Exhaust", "category": "Upgrades"}
    )

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Maintenance"


async def test_a_blank_line_holds_the_visit_category_when_a_line_is_added(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """A blank line counts under its visit's category, so an Upgrades line added next
    to it leaves the visit Maintenance and only its own $100 moves to Upgrades."""
    vin = own_vehicle.vin
    body = await _create(
        client,
        auth_headers,
        vin,
        [{"description": "Wash", "cost": "25.00"}],
        service_category="Maintenance",
    )
    assert body["service_category"] == "Maintenance"
    assert body["line_items"][0]["category"] is None

    await _add(
        client,
        auth_headers,
        vin,
        body["id"],
        {"description": "Exhaust", "category": "Upgrades", "cost": "100.00"},
    )

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Maintenance"
    assert await _breakdown(client, auth_headers, vin) == [
        ("Maintenance", Decimal("25.00")),
        ("Upgrades", Decimal("100.00")),
    ]


async def test_deleting_the_first_categorized_line_moves_the_category_on(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """With no line left holding the stored category, the next line's takes over."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client,
        auth_headers,
        vin,
        [
            {"description": "Oil change", "category": "Maintenance"},
            {"description": "Frame sliders", "category": "Upgrades"},
        ],
    )
    assert body["service_category"] == "Maintenance"
    oil = body["line_items"][0]["id"]

    await _delete(client, auth_headers, vin, body["id"], oil)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Upgrades"


async def test_deleting_a_line_leaves_the_category_a_blank_line_holds(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """A Collision visit keeps Collision while its blank line is left, even with an
    Upgrades line the old rule would have moved it to."""
    vin = own_vehicle.vin
    body = await _create(
        client,
        auth_headers,
        vin,
        [
            {"description": "Bumper", "cost": "3000.00"},
            {"description": "Oil change", "category": "Maintenance", "cost": "60.00"},
            {"description": "Exhaust", "category": "Upgrades", "cost": "100.00"},
        ],
        service_category="Collision",
    )
    oil = body["line_items"][1]["id"]

    await _delete(client, auth_headers, vin, body["id"], oil)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Collision"
    assert await _breakdown(client, auth_headers, vin) == [
        ("Upgrades", Decimal("100.00")),
        ("Collision", Decimal("3000.00")),
    ]


async def test_an_unknown_line_holds_the_visit_category_on_delete(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    db_session: AsyncSession,
) -> None:
    """A line still holding an old value (a restored backup) counts under the visit's
    category, like a blank one, so it keeps that category when its other line goes."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client,
        auth_headers,
        vin,
        [
            {"description": "Oil change", "category": "Maintenance"},
            {"description": "Bumper", "category": "Collision"},
            {"description": "Exhaust", "category": "Upgrades"},
        ],
    )
    assert body["service_category"] == "Maintenance"
    oil, bumper, _exhaust = (li["id"] for li in body["line_items"])
    await db_session.execute(
        update(ServiceLineItem).where(ServiceLineItem.id == bumper).values(category="Bodywork")
    )
    await db_session.commit()

    await _delete(client, auth_headers, vin, body["id"], oil)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Maintenance"


async def test_an_unknown_line_holds_a_visit_with_no_category_until_it_goes(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    db_session: AsyncSession,
) -> None:
    """A line still holding an old value (a restored backup) counts as Maintenance on
    a visit with no category, like a blank one, so the visit stays as it is. Once it's
    gone, the Upgrades line left takes over."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client,
        auth_headers,
        vin,
        [{"description": "Bumper"}, {"description": "Wash"}, {"description": "Exhaust"}],
    )
    assert body["service_category"] is None
    bumper, wash, exhaust = (li["id"] for li in body["line_items"])
    await db_session.execute(
        update(ServiceLineItem).where(ServiceLineItem.id == bumper).values(category="Bodywork")
    )
    await db_session.execute(
        update(ServiceLineItem).where(ServiceLineItem.id == exhaust).values(category="Upgrades")
    )
    await db_session.commit()

    await _delete(client, auth_headers, vin, body["id"], wash)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] is None

    await _delete(client, auth_headers, vin, body["id"], bumper)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Upgrades"


async def test_deleting_the_only_categorized_line_leaves_the_category_alone(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """No line left with a category: the stored one stays, never NULLed."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client,
        auth_headers,
        vin,
        [{"description": "Oil change", "category": "Maintenance"}, {"description": "Wash"}],
    )
    assert body["service_category"] == "Maintenance"
    oil = body["line_items"][0]["id"]

    await _delete(client, auth_headers, vin, body["id"], oil)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Maintenance"


async def test_deleting_the_last_line_leaves_the_category_alone(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A visit with no lines left keeps the category it had."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client, auth_headers, vin, [{"description": "Exhaust", "category": "Upgrades"}]
    )
    assert body["service_category"] == "Upgrades"
    exhaust = body["line_items"][0]["id"]

    await _delete(client, auth_headers, vin, body["id"], exhaust)

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["line_items"] == []
    assert visit["service_category"] == "Upgrades"


async def test_an_add_never_reverses_the_category_a_full_update_picked(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A full update picks by the order the request sent, not by id. An add after
    it keeps that pick while a line still holds it."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client,
        auth_headers,
        vin,
        [
            {"description": "Oil change", "category": "Maintenance"},
            {"description": "Exhaust", "category": "Upgrades"},
        ],
    )
    assert body["service_category"] == "Maintenance"
    oil, exhaust = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": exhaust, "description": "Exhaust"},
                {"id": oil, "description": "Oil change"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Upgrades"

    await _add(client, auth_headers, vin, body["id"], {"description": "Wash"})

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Upgrades"
