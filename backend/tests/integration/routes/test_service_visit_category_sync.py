"""Adding or deleting a single line item keeps the visit's stored category current.

The stored category stays while any line still carries it. Otherwise it moves
to the first line, in id order, whose category the visit's CHECK takes, and
with no such line it's left alone.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.service_line_item import ServiceLineItem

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


async def test_adding_the_first_categorized_line_sets_the_visit_category(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A visit with no category picks up the first categorized line added to it."""
    vin = str(test_vehicle["vin"])
    body = await _create(client, auth_headers, vin, [{"description": "Wash"}])
    assert body["service_category"] is None

    await _add(
        client,
        auth_headers,
        vin,
        body["id"],
        {"description": "Frame sliders", "category": "Upgrades", "cost": "189.00"},
    )

    visit = await _get(client, auth_headers, vin, body["id"])
    assert visit["service_category"] == "Upgrades"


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


async def test_adding_a_line_replaces_a_category_no_line_holds(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A category set on the visit alone, with no line carrying it, gives way to the
    first categorized line added, as a full update already does."""
    vin = str(test_vehicle["vin"])
    body = await _create(
        client, auth_headers, vin, [{"description": "Wash"}], service_category="Maintenance"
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
    assert visit["service_category"] == "Upgrades"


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


async def test_delete_skips_a_stored_line_category_outside_the_vocabulary(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    db_session: AsyncSession,
) -> None:
    """A line still holding an old value (a restored backup) is passed over, since
    the visit's CHECK would refuse it."""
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
