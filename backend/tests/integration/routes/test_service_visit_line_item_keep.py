"""A visit update keeps the line-item fields it leaves out (Ruling 11).

On an existing line item, omitted keeps the stored value and null clears it.
Links between items stay inside the visit, and a new visit keeps the repair
links it made through temp ids.
"""

from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.service_line_item import ServiceLineItem
from app.models.vehicle import Vehicle
from tests.integration.routes._category_breakdown import category_breakdown

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _visit(client: AsyncClient, headers: dict[str, str], vin: str) -> tuple[int, int, int]:
    """A visit with an inspection (needs attention) and the repair it triggered."""
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-01",
            "line_items": [
                {
                    "temp_id": -1,
                    "description": "Brake inspection",
                    "category": "Inspection",
                    "cost": "45.50",
                    "notes": "Front pads 4 mm",
                    "is_inspection": True,
                    "inspection_result": "needs_attention",
                    "inspection_severity": "yellow",
                },
                {
                    "description": "Front pads",
                    "category": "Maintenance",
                    "cost": "180.00",
                    "notes": "OEM pads",
                    "triggered_by_inspection_id": -1,
                },
            ],
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    insp, repair = body["line_items"]
    assert repair["triggered_by_inspection_id"] == insp["id"]
    return body["id"], insp["id"], repair["id"]


async def _items(
    client: AsyncClient, headers: dict[str, str], vin: str, visit_id: int
) -> dict[int, dict[str, Any]]:
    """The visit's line items by id, read back through GET."""
    r = await client.get(f"/api/vehicles/{vin}/service-visits/{visit_id}", headers=headers)
    assert r.status_code == 200
    return {li["id"]: li for li in r.json()["line_items"]}


def _cost(item: dict[str, Any]) -> Decimal | None:
    """A line item's cost as a Decimal (the API sends money as a string)."""
    return None if item["cost"] is None else Decimal(str(item["cost"]))


_FORM_FIELDS = (
    "description",
    "category",
    "maintenance_type",
    "cost",
    "notes",
    "is_inspection",
    "inspection_result",
    "inspection_severity",
    "triggered_by_inspection_id",
)


def _as_form(item: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A stored item as the edit form sends it back: every field, plus changes."""
    sent = {"id": item["id"], **{k: item[k] for k in _FORM_FIELDS}, "supplies_used": []}
    return {**sent, **changes}


async def test_omitted_fields_keep_their_values(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """An item sent with only its id and description keeps everything else."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": insp, "description": "Brake inspection"},
                {"id": repair, "description": "Front pads"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    i, p = items[insp], items[repair]
    assert i["category"] == "Inspection"
    assert _cost(i) == Decimal("45.50")
    assert i["notes"] == "Front pads 4 mm"
    assert i["is_inspection"] is True
    assert i["inspection_result"] == "needs_attention"
    assert i["inspection_severity"] == "yellow"
    assert p["category"] == "Maintenance"
    assert _cost(p) == Decimal("180.00")
    assert p["notes"] == "OEM pads"
    assert p["triggered_by_inspection_id"] == insp


async def test_explicit_nulls_clear(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """null clears a field, and is_inspection takes false."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    cleared: dict[str, Any] = {
        "category": None,
        "cost": None,
        "notes": None,
        "is_inspection": False,
        "inspection_result": None,
        "inspection_severity": None,
        "triggered_by_inspection_id": None,
    }

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": insp, "description": "Brake inspection", **cleared},
                {"id": repair, "description": "Front pads", **cleared},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    for item in (items[insp], items[repair]):
        assert item["category"] is None
        assert item["cost"] is None
        assert item["notes"] is None
        assert item["is_inspection"] is False
        assert item["inspection_result"] is None
        assert item["inspection_severity"] is None
        assert item["triggered_by_inspection_id"] is None


async def test_sent_values_overwrite(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A sent value replaces the stored one."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    new_values: dict[str, Any] = {"category": "Detailing", "cost": "10.00", "notes": "x"}

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {
                    "id": insp,
                    "description": "Brake inspection",
                    **new_values,
                    "inspection_result": "passed",
                    "inspection_severity": "green",
                },
                {"id": repair, "description": "Front pads", **new_values},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    for item in (items[insp], items[repair]):
        assert item["category"] == "Detailing"
        assert _cost(item) == Decimal("10.00")
        assert item["notes"] == "x"
    assert items[insp]["inspection_result"] == "passed"
    assert items[insp]["inspection_severity"] == "green"


async def test_null_is_inspection_is_rejected(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """is_inspection takes false, not null: a 422 and nothing changes."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": insp, "description": "Brake inspection", "is_inspection": None},
                {"id": repair, "description": "Front pads"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 422

    items = await _items(client, auth_headers, vin, visit_id)
    assert items[insp]["is_inspection"] is True
    assert items[insp]["inspection_result"] == "needs_attention"
    assert items[repair]["triggered_by_inspection_id"] == insp


async def test_dropping_the_inspection_clears_its_repairs_link(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A kept repair whose inspection is dropped can't keep a dangling link."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={"line_items": [{"id": repair, "description": "Front pads"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert insp not in items
    assert items[repair]["triggered_by_inspection_id"] is None


async def test_dropping_the_inspection_clears_a_link_sent_unchanged(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The form keeps sending the repair's link after the inspection is removed.

    The link names an item this PUT drops: that's allowed, and it ends up null.
    """
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {
                    "id": repair,
                    "description": "Front pads",
                    "category": "Maintenance",
                    "maintenance_type": None,
                    "cost": "180.00",
                    "notes": "OEM pads",
                    "is_inspection": False,
                    "inspection_result": None,
                    "inspection_severity": None,
                    "triggered_by_inspection_id": insp,
                    "supplies_used": [],
                }
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert insp not in items
    assert items[repair]["triggered_by_inspection_id"] is None


async def test_create_ignores_a_positive_link(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """Every item on a create is new, so only a temp id can link."""
    vin = str(test_vehicle["vin"])
    other = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-02",
            "line_items": [
                {
                    "description": "Other inspection",
                    "is_inspection": True,
                    "inspection_result": "failed",
                }
            ],
        },
        headers=auth_headers,
    )
    assert other.status_code == 201, other.text
    other_insp = other.json()["line_items"][0]["id"]

    for ref in (999999, other_insp):
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            json={
                "date": "2026-03-03",
                "line_items": [{"description": "Wipers", "triggered_by_inspection_id": ref}],
            },
            headers=auth_headers,
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["line_items"][0]["triggered_by_inspection_id"] is None
        items = await _items(client, auth_headers, vin, body["id"])
        assert [li["triggered_by_inspection_id"] for li in items.values()] == [None]


async def test_update_refuses_a_link_to_another_visits_item(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A new item can't link to an item on another visit; its own visit's is fine."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    _other_visit, other_insp, _other_repair = await _visit(client, auth_headers, vin)

    def payload(ref: int) -> dict[str, Any]:
        return {
            "line_items": [
                {"id": insp, "description": "Brake inspection"},
                {"id": repair, "description": "Front pads"},
                {"description": "Rotors", "triggered_by_inspection_id": ref},
            ]
        }

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json=payload(other_insp),
        headers=auth_headers,
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == f"Line item {other_insp} does not belong to this service visit"
    assert set(await _items(client, auth_headers, vin, visit_id)) == {insp, repair}

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json=payload(insp),
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    items = await _items(client, auth_headers, vin, visit_id)
    (rotors,) = [li for li in items.values() if li["description"] == "Rotors"]
    assert rotors["triggered_by_inspection_id"] == insp


async def test_update_refuses_to_link_an_existing_item_to_another_visit(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """An existing item's link is checked the same way, before anything is written."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    _other_visit, other_insp, _other_repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "notes": "Should not stick",
            "line_items": [
                {"id": insp, "description": "Brake inspection", "notes": "Should not stick"},
                {
                    "id": repair,
                    "description": "Front pads",
                    "triggered_by_inspection_id": other_insp,
                },
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == f"Line item {other_insp} does not belong to this service visit"

    visit = await client.get(f"/api/vehicles/{vin}/service-visits/{visit_id}", headers=auth_headers)
    assert visit.json()["notes"] is None
    items = await _items(client, auth_headers, vin, visit_id)
    assert items[insp]["notes"] == "Front pads 4 mm"
    assert items[repair]["triggered_by_inspection_id"] == insp


async def test_update_refuses_an_item_linked_to_itself(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """An existing item sent with its own id as the link is a 400, and nothing is written."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "notes": "Should not stick",
            "line_items": [
                {"id": insp, "description": "Brake inspection", "notes": "Should not stick"},
                {"id": repair, "description": "Front pads", "triggered_by_inspection_id": repair},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == f"Line item {repair} cannot link to itself"

    visit = await client.get(f"/api/vehicles/{vin}/service-visits/{visit_id}", headers=auth_headers)
    assert visit.json()["notes"] is None
    items = await _items(client, auth_headers, vin, visit_id)
    assert items[insp]["notes"] == "Front pads 4 mm"
    assert items[repair]["triggered_by_inspection_id"] == insp


async def test_update_refuses_a_new_item_linked_to_its_own_temp_id(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A new item can't name its own temp id as the link either."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": insp, "description": "Brake inspection"},
                {"id": repair, "description": "Front pads"},
                {"temp_id": -1, "description": "Rotors", "triggered_by_inspection_id": -1},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 422, r.text
    assert "can't be the repair for its own inspection" in r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert sorted(items) == sorted([insp, repair])


async def test_create_refuses_an_item_linked_to_its_own_temp_id(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A new visit's item can't name its own temp id as the link, and no visit is made."""
    vin = str(test_vehicle["vin"])
    url = f"/api/vehicles/{vin}/service-visits"
    before = (await client.get(url, headers=auth_headers)).json()["total"]

    r = await client.post(
        url,
        json={
            "date": "2026-03-06",
            "line_items": [
                {"temp_id": -1, "description": "Rotors", "triggered_by_inspection_id": -1}
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 422, r.text
    assert "can't be the repair for its own inspection" in r.text
    assert (await client.get(url, headers=auth_headers)).json()["total"] == before


async def test_update_links_new_items_by_temp_id(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A temp id isn't a foreign item: new items added on edit can still link."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": insp, "description": "Brake inspection"},
                {"id": repair, "description": "Front pads"},
                {
                    "temp_id": -1,
                    "description": "Tire inspection",
                    "is_inspection": True,
                    "inspection_result": "failed",
                },
                {"description": "Tires", "triggered_by_inspection_id": -1},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    by_name = {li["description"]: li for li in items.values()}
    assert by_name["Tires"]["triggered_by_inspection_id"] == by_name["Tire inspection"]["id"]


async def test_form_shaped_put_with_nothing_changed_keeps_everything(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The form sends every field back, the repair's link included: all kept."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    before = await _items(client, auth_headers, vin, visit_id)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={"line_items": [_as_form(before[insp]), _as_form(before[repair])]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    after = await _items(client, auth_headers, vin, visit_id)
    for item_id in (insp, repair):
        for field in _FORM_FIELDS:
            assert after[item_id][field] == before[item_id][field], field
    assert after[repair]["triggered_by_inspection_id"] == insp


async def test_an_existing_repair_can_link_to_a_new_inspection(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The form's edit: add a failed inspection and point the existing repair at it."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    before = await _items(client, auth_headers, vin, visit_id)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                _as_form(before[insp]),
                _as_form(before[repair], triggered_by_inspection_id=-1),
                {
                    "temp_id": -1,
                    "description": "Rotor inspection",
                    "category": "Inspection",
                    "maintenance_type": None,
                    "cost": None,
                    "notes": None,
                    "is_inspection": True,
                    "inspection_result": "failed",
                    "inspection_severity": "red",
                    "triggered_by_inspection_id": None,
                    "supplies_used": [],
                },
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    (new_insp,) = [li for li in items.values() if li["description"] == "Rotor inspection"]
    assert items[repair]["triggered_by_inspection_id"] == new_insp["id"]


async def test_a_new_item_before_a_kept_repair_whose_inspection_is_dropped(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The repair's link, sent unchanged, still clears when a new item comes first."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"description": "Wipers"},
                {"id": repair, "description": "Front pads", "triggered_by_inspection_id": insp},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert insp not in items
    assert items[repair]["triggered_by_inspection_id"] is None
    assert [li["description"] for li in items.values()].count("Wipers") == 1


async def test_a_new_items_link_to_a_dropped_item_clears(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A new item linked to an item this PUT drops is saved unlinked."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": repair, "description": "Front pads"},
                {"description": "Rotors", "triggered_by_inspection_id": insp},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert insp not in items
    (rotors,) = [li for li in items.values() if li["description"] == "Rotors"]
    assert rotors["triggered_by_inspection_id"] is None
    assert items[repair]["triggered_by_inspection_id"] is None


async def test_an_existing_items_link_changed_to_a_dropped_item_clears(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """An unlinked item pointed at an item this PUT drops stays unlinked."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": insp, "description": "Brake inspection"},
                {"id": repair, "description": "Front pads", "triggered_by_inspection_id": None},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={
            "line_items": [
                {"id": repair, "description": "Front pads", "triggered_by_inspection_id": insp}
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert insp not in items
    assert items[repair]["triggered_by_inspection_id"] is None


async def _two_inspection_visit(
    client: AsyncClient, headers: dict[str, str], vin: str
) -> tuple[int, int, int, int]:
    """A visit with failed inspections A and B, and a repair linked to A.

    The link is set by a PUT with real ids, so this also stands on v3.8.0,
    where a temp-id link made on create was lost.
    """
    url = f"/api/vehicles/{vin}/service-visits"
    r = await client.post(
        url,
        json={
            "date": "2026-03-05",
            "line_items": [
                {
                    "description": "Brake inspection",
                    "is_inspection": True,
                    "inspection_result": "failed",
                },
                {
                    "description": "Tire inspection",
                    "is_inspection": True,
                    "inspection_result": "failed",
                },
                {"description": "Front pads", "category": "Maintenance"},
            ],
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    a, b, repair = body["line_items"]
    r = await client.put(
        f"{url}/{body['id']}",
        json={
            "line_items": [
                _as_form(a),
                _as_form(b),
                _as_form(repair, triggered_by_inspection_id=a["id"]),
            ]
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    items = await _items(client, headers, vin, body["id"])
    assert items[repair["id"]]["triggered_by_inspection_id"] == a["id"]
    return body["id"], a["id"], b["id"], repair["id"]


@pytest.mark.parametrize("shape", ["api", "form"])
@pytest.mark.parametrize("with_new_item", [False, True])
@pytest.mark.parametrize("order", ["b_first", "repair_first"])
async def test_a_repair_moved_off_a_dropped_inspection_keeps_its_new_link(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    shape: str,
    with_new_item: bool,
    order: str,
) -> None:
    """Remove inspection A and point its repair at B instead.

    Deleting A must not clear the link the request just set, whatever else
    the PUT carries. The "api" shape sends no supplies_used and so nothing
    else flushes before the links are set. The form lists items in id order,
    so the repair comes first when B was added after it: v3.8.0 lost the
    link in that order.
    """
    vin = str(test_vehicle["vin"])
    visit_id, a, b, repair = await _two_inspection_visit(client, auth_headers, vin)
    before = await _items(client, auth_headers, vin, visit_id)
    if shape == "api":
        line_items: list[dict[str, Any]] = [
            {"id": b, "description": "Tire inspection"},
            {"id": repair, "description": "Front pads", "triggered_by_inspection_id": b},
        ]
    else:
        line_items = [
            _as_form(before[b]),
            _as_form(before[repair], triggered_by_inspection_id=b),
        ]
    if order == "repair_first":
        line_items.reverse()
    if with_new_item:
        line_items.append({"description": "Wipers"})

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{visit_id}",
        json={"line_items": line_items},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text

    items = await _items(client, auth_headers, vin, visit_id)
    assert a not in items
    assert items[repair]["triggered_by_inspection_id"] == b


async def test_a_new_visit_keeps_its_temp_id_link(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A repair linked to its inspection by temp id stays linked once saved."""
    vin = str(test_vehicle["vin"])
    # _visit checks the link on the POST response itself.
    visit_id, insp, repair = await _visit(client, auth_headers, vin)

    items = await _items(client, auth_headers, vin, visit_id)
    assert items[repair]["triggered_by_inspection_id"] == insp


async def test_service_category_follows_effective_categories(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The visit's category comes from the items' categories as stored after the PUT."""
    vin = str(test_vehicle["vin"])
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "line_items": [
                {"description": "Bumper repair", "category": "Collision"},
                {"description": "Oil change", "category": "Maintenance"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Collision"
    first, second = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": first, "description": "Bumper repair"},
                {"id": second, "description": "Oil change", "category": "Detailing"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Collision"

    # Cleared on both, so a new item's category is the first one left. The bumper
    # line gave the visit its Collision, so clearing it doesn't hold it.
    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": first, "description": "Bumper repair", "category": None},
                {"id": second, "description": "Oil change", "category": None},
                {"description": "Wax", "category": "Detailing"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Detailing"


async def test_a_blank_line_keeps_the_visit_category_through_an_update(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """An import's shape: the category is on the visit and its lines are blank. Setting
    one line to Maintenance leaves the other counting as Collision, so the visit stays."""
    vin = str(test_vehicle["vin"])
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "service_category": "Collision",
            "line_items": [
                {"description": "Bumper repair", "cost": "2000.00"},
                {"description": "Paint", "cost": "1000.00"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Collision"
    bumper, paint = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": bumper, "description": "Bumper repair"},
                {"id": paint, "description": "Paint", "category": "Maintenance"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Collision"


async def test_editing_the_line_that_set_the_category_picks_again(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """The sliders gave the visit its Upgrades. Moving them to Maintenance picks from
    the lines again, so the blank oil change follows them and it's all Maintenance."""
    vin = own_vehicle.vin
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "line_items": [
                {"description": "Oil change", "cost": "60.00"},
                {"description": "Frame sliders", "category": "Upgrades", "cost": "189.00"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Upgrades"
    oil, sliders = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": oil, "description": "Oil change"},
                {"id": sliders, "description": "Frame sliders", "category": "Maintenance"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Maintenance"
    assert await category_breakdown(client, auth_headers, vin) == [
        ("Maintenance", Decimal("249.00"))
    ]


async def test_a_blank_line_follows_the_line_it_got_its_category_from(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """A form visit: the oil change set Maintenance and the wash is blank. Making the
    oil change Upgrades moves the visit, and the wash with it, to Upgrades."""
    vin = own_vehicle.vin
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "line_items": [
                {"description": "Oil change", "category": "Maintenance", "cost": "60.00"},
                {"description": "Wash", "cost": "20.00"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Maintenance"
    oil, wash = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": oil, "description": "Oil change", "category": "Upgrades"},
                {"id": wash, "description": "Wash"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Upgrades"
    assert await category_breakdown(client, auth_headers, vin) == [("Upgrades", Decimal("80.00"))]


async def test_a_line_the_update_deletes_still_counts_as_there_before(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """The bumper gave the visit its Collision. Deleting it in the same PUT that adds
    an oil change is still editing the line it came from, so the visit picks from the
    lines again and the blank wash follows the oil change into Maintenance."""
    vin = own_vehicle.vin
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "line_items": [
                {"description": "Bumper repair", "category": "Collision", "cost": "500.00"},
                {"description": "Wash", "cost": "20.00"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Collision"
    wash = body["line_items"][1]["id"]

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": wash, "description": "Wash"},
                {"description": "Oil change", "category": "Maintenance", "cost": "60.00"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Maintenance"
    assert await category_breakdown(client, auth_headers, vin) == [
        ("Maintenance", Decimal("80.00"))
    ]


async def test_an_update_keeps_the_category_it_sends_for_a_blank_line(
    client: AsyncClient, auth_headers: dict[str, str], own_vehicle: Vehicle
) -> None:
    """An API PUT that sends Collision, with a blank line and no line that was ever
    Collision, keeps Collision, so the blank wash counts there."""
    vin = own_vehicle.vin
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "line_items": [
                {"description": "Wash", "cost": "20.00"},
                {"description": "Oil change", "category": "Maintenance", "cost": "60.00"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Maintenance"
    wash, oil = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "service_category": "Collision",
            "line_items": [
                {"id": wash, "description": "Wash"},
                {"id": oil, "description": "Oil change"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Collision"
    assert await category_breakdown(client, auth_headers, vin) == [
        ("Maintenance", Decimal("60.00")),
        ("Collision", Decimal("20.00")),
    ]


async def test_an_all_categorized_update_still_follows_its_first_line(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """With no blank line, the update takes the first line's category in the order it
    was sent, as it always has, even while another line still carries the old one."""
    vin = str(test_vehicle["vin"])
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-04",
            "line_items": [
                {"description": "Exhaust", "category": "Collision"},
                {"description": "Oil change", "category": "Maintenance"},
                {"description": "Bumper repair", "category": "Collision"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] == "Collision"
    exhaust, oil, bumper = (li["id"] for li in body["line_items"])

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": exhaust, "description": "Exhaust", "category": "Upgrades"},
                {"id": oil, "description": "Oil change"},
                {"id": bumper, "description": "Bumper repair"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Upgrades"


async def test_an_unknown_stored_item_category_holds_the_visit_category(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    db_session: AsyncSession,
) -> None:
    """A kept item still holding an old value (a restored backup) counts under the
    visit's category, like a blank one, so the visit keeps it through an update."""
    vin = str(test_vehicle["vin"])
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-05",
            "line_items": [
                {"description": "Bumper repair", "category": "Collision"},
                {"description": "Oil change", "category": "Maintenance"},
            ],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    first, second = (li["id"] for li in body["line_items"])
    await db_session.execute(
        update(ServiceLineItem).where(ServiceLineItem.id == first).values(category="Bodywork")
    )
    await db_session.commit()

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": first, "description": "Bumper repair"},
                {"id": second, "description": "Oil change"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Collision"


async def test_an_unknown_stored_item_category_is_not_copied_to_the_visit(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    db_session: AsyncSession,
) -> None:
    """Items have no CHECK on category but the visit does, so with no category on
    the visit a kept item still holding an old value (a restored backup) must be
    skipped, not copied onto the visit, where the CHECK refuses it."""
    vin = str(test_vehicle["vin"])
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={
            "date": "2026-03-05",
            "line_items": [{"description": "Bumper repair"}, {"description": "Oil change"}],
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["service_category"] is None
    first, second = (li["id"] for li in body["line_items"])
    await db_session.execute(
        update(ServiceLineItem).where(ServiceLineItem.id == first).values(category="Bodywork")
    )
    await db_session.commit()

    r = await client.put(
        f"/api/vehicles/{vin}/service-visits/{body['id']}",
        json={
            "line_items": [
                {"id": first, "description": "Bumper repair"},
                {"id": second, "description": "Oil change", "category": "Maintenance"},
            ]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["service_category"] == "Maintenance"


async def _add_item(
    client: AsyncClient, headers: dict[str, str], vin: str, visit_id: int, ref: int
) -> Response:
    """POST one line item to the visit, linked to `ref`."""
    return await client.post(
        f"/api/vehicles/{vin}/service-visits/{visit_id}/line-items",
        json={"description": "Rotors", "triggered_by_inspection_id": ref},
        headers=headers,
    )


@pytest.mark.parametrize("which", ["other_visit", "negative"])
async def test_add_line_item_refuses_a_link_outside_the_visit(
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle: dict[str, object],
    which: str,
) -> None:
    """Adding an item checks its link like an update does, before anything is written."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, repair = await _visit(client, auth_headers, vin)
    _other_visit, other_insp, _other_repair = await _visit(client, auth_headers, vin)
    ref = other_insp if which == "other_visit" else -1

    r = await _add_item(client, auth_headers, vin, visit_id, ref)
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == f"Line item {ref} does not belong to this service visit"
    assert set(await _items(client, auth_headers, vin, visit_id)) == {insp, repair}


async def test_add_line_item_links_this_visits_inspection(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A link to an item already on the visit is kept."""
    vin = str(test_vehicle["vin"])
    visit_id, insp, _repair = await _visit(client, auth_headers, vin)

    r = await _add_item(client, auth_headers, vin, visit_id, insp)
    assert r.status_code == 201, r.text
    assert r.json()["triggered_by_inspection_id"] == insp
    items = await _items(client, auth_headers, vin, visit_id)
    assert items[r.json()["id"]]["triggered_by_inspection_id"] == insp
