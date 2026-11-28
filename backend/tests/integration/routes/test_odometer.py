"""
Integration tests for odometer record routes.

Tests odometer record CRUD operations and mileage tracking.
"""

from datetime import date as date_type
from datetime import datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.odometer import OdometerRecord
from tests._readings import odometer_rows, owned


@pytest.mark.integration
@pytest.mark.asyncio
class TestOdometerRecordRoutes:
    """Test odometer record API endpoints."""

    async def test_list_odometer_records(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test listing odometer records for a vehicle."""
        response = await client.get(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert "records" in data
        assert "total" in data
        assert "latest_odometer_km" in data
        assert isinstance(data["records"], list)

    async def test_get_odometer_record_by_id(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test retrieving a specific odometer record."""
        # First create an odometer record
        create_response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json={
                "vin": test_vehicle["vin"],
                "date": "2024-01-15",
                "odometer_km": 80467.0,
                "notes": "Monthly reading",
            },
            headers=auth_headers,
        )
        assert create_response.status_code == 201
        record = create_response.json()

        # Get the odometer record
        response = await client.get(
            f"/api/vehicles/{test_vehicle['vin']}/odometer/{record['id']}",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == record["id"]
        assert float(data["odometer_km"]) == 80467.0
        assert data["notes"] == "Monthly reading"

    async def test_create_odometer_record(self, client: AsyncClient, auth_headers, own_vehicle):
        """Test creating a new odometer record."""
        payload = {
            "vin": own_vehicle.vin,
            "date": datetime.now().date().isoformat(),
            "odometer_km": 88513.7,
            "notes": "Test odometer reading",
        }
        response = await client.post(
            f"/api/vehicles/{own_vehicle.vin}/odometer",
            json=payload,
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        assert float(data["odometer_km"]) == payload["odometer_km"]
        assert data["notes"] == payload["notes"]
        assert "id" in data
        assert "created_at" in data

    async def test_update_odometer_record(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test updating an odometer record."""
        # Create an odometer record
        create_response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json={
                "vin": test_vehicle["vin"],
                "date": "2024-02-01",
                "odometer_km": 83685.68,
                "notes": "Original reading",
            },
            headers=auth_headers,
        )
        record = create_response.json()

        # Update the record
        update_data = {
            "odometer_km": 83846.61,
            "notes": "Corrected reading",
        }

        response = await client.put(
            f"/api/vehicles/{test_vehicle['vin']}/odometer/{record['id']}",
            json=update_data,
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert float(data["odometer_km"]) == 83846.61
        assert data["notes"] == "Corrected reading"

    async def test_delete_odometer_record(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test deleting an odometer record."""
        # Create an odometer record
        create_response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json={
                "vin": test_vehicle["vin"],
                "date": "2024-02-15",
                "odometer_km": 85295.02,
            },
            headers=auth_headers,
        )
        record = create_response.json()

        # Delete the record
        response = await client.delete(
            f"/api/vehicles/{test_vehicle['vin']}/odometer/{record['id']}",
            headers=auth_headers,
        )

        assert response.status_code == 204

        # Verify it's deleted
        get_response = await client.get(
            f"/api/vehicles/{test_vehicle['vin']}/odometer/{record['id']}",
            headers=auth_headers,
        )
        assert get_response.status_code == 404

    async def test_odometer_record_unauthorized(self, client: AsyncClient, test_vehicle):
        """Test that unauthenticated users cannot access odometer records."""
        response = await client.get(f"/api/vehicles/{test_vehicle['vin']}/odometer")

        assert response.status_code == 401

    async def test_create_odometer_record_validation(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that invalid odometer records are rejected."""
        invalid_payload = {
            "vin": test_vehicle["vin"],
            "date": "2024-01-15",
            "odometer_km": -1609.34,  # Negative mileage should fail
        }

        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json=invalid_payload,
            headers=auth_headers,
        )

        assert response.status_code == 422  # Validation error

    async def test_odometer_record_pagination(self, client: AsyncClient, auth_headers, own_vehicle):
        """Two pages of five split ten readings newest-first, no overlap."""
        vin = own_vehicle.vin
        dates = [f"2025-{m:02d}-15" for m in range(1, 11)]
        for i, on in enumerate(dates):
            created = await client.post(
                f"/api/vehicles/{vin}/odometer",
                json={"vin": vin, "date": on, "odometer_km": 10000 + i * 1000},
                headers=auth_headers,
            )
            assert created.status_code == 201, created.text

        first = await client.get(
            f"/api/vehicles/{vin}/odometer?skip=0&limit=5", headers=auth_headers
        )
        assert first.status_code == 200, first.text
        second = await client.get(
            f"/api/vehicles/{vin}/odometer?skip=5&limit=5", headers=auth_headers
        )
        assert second.status_code == 200, second.text

        page1, page2 = first.json(), second.json()
        assert page1["total"] == 10
        assert [x["date"] for x in page1["records"] + page2["records"]] == dates[::-1]

    async def test_odometer_record_vehicle_not_found(self, client: AsyncClient, auth_headers):
        """Test odometer record with non-existent vehicle."""
        response = await client.get(
            "/api/vehicles/NONEXISTENT12345VN/odometer",
            headers=auth_headers,
        )

        assert response.status_code == 404

    async def test_odometer_latest_mileage_tracking(
        self, client: AsyncClient, auth_headers, own_vehicle
    ):
        """Test that latest_mileage is correctly tracked."""
        # Use far-future dates to ensure this is the latest record
        # Create multiple odometer records with different dates
        records = [
            {"date": "2030-01-01", "odometer_km": 225307.6},
            {"date": "2030-02-01", "odometer_km": 228526.28},
            {"date": "2030-03-01", "odometer_km": 231744.96},  # Latest by date
        ]

        for record in records:
            await client.post(
                f"/api/vehicles/{own_vehicle.vin}/odometer",
                json={
                    "vin": own_vehicle.vin,
                    "date": record["date"],
                    "odometer_km": record["odometer_km"],
                },
                headers=auth_headers,
            )

        # Get list and check latest_mileage
        response = await client.get(
            f"/api/vehicles/{own_vehicle.vin}/odometer",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        # Latest mileage should be from the most recent date
        assert float(data["latest_odometer_km"]) == 231744.96

    async def test_odometer_record_ordering(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test that odometer records are ordered by date descending."""
        # Create records out of order (km values)
        dates_and_kms = [
            ("2024-02-01", 67592.28),
            ("2024-01-01", 64373.6),
            ("2024-03-01", 70810.96),
        ]

        for date, km in dates_and_kms:
            await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/odometer",
                json={
                    "vin": test_vehicle["vin"],
                    "date": date,
                    "odometer_km": km,
                },
                headers=auth_headers,
            )

        # Get list
        response = await client.get(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        records = data["records"]

        # Records should be ordered by date descending
        if len(records) >= 2:
            for i in range(len(records) - 1):
                assert records[i]["date"] >= records[i + 1]["date"]

    async def test_create_odometer_record_with_notes(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test creating odometer record with optional notes."""
        # Without notes
        response_no_notes = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json={
                "vin": test_vehicle["vin"],
                "date": "2024-04-01",
                "odometer_km": 112653.8,
            },
            headers=auth_headers,
        )
        assert response_no_notes.status_code == 201
        data_no_notes = response_no_notes.json()
        assert data_no_notes["notes"] is None

        # With notes
        response_with_notes = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json={
                "vin": test_vehicle["vin"],
                "date": "2024-04-15",
                "odometer_km": 114263.14,
                "notes": "Annual inspection reading",
            },
            headers=auth_headers,
        )
        assert response_with_notes.status_code == 201
        data_with_notes = response_with_notes.json()
        assert data_with_notes["notes"] == "Annual inspection reading"

    async def test_update_odometer_record_partial(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test partial update of odometer record (only some fields)."""
        # Create an odometer record
        create_response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/odometer",
            json={
                "vin": test_vehicle["vin"],
                "date": "2024-05-01",
                "odometer_km": 120700.5,
                "notes": "Original notes",
            },
            headers=auth_headers,
        )
        record = create_response.json()

        # Update only notes (leave mileage unchanged)
        response = await client.put(
            f"/api/vehicles/{test_vehicle['vin']}/odometer/{record['id']}",
            json={"notes": "Updated notes only"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert float(data["odometer_km"]) == 120700.5  # Unchanged
        assert data["notes"] == "Updated notes only"


async def _synced_row(
    client: AsyncClient, headers: dict, db: AsyncSession, vin: str
) -> tuple[dict, dict]:
    """A service visit and the odometer row it synced."""
    made = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={"date": "2026-08-06", "odometer_km": 5000, "line_items": [{"description": "Oil"}]},
        headers=headers,
    )
    assert made.status_code == 201, made.text
    visit = made.json()
    rows = await odometer_rows(db, vin)
    synced = owned(rows, "service_visit", visit["id"])
    assert len(synced) == 1, rows
    return visit, synced[0]


async def _odometer_rows(client: AsyncClient, headers: dict, vin: str) -> list[dict]:
    listed = await client.get(f"/api/vehicles/{vin}/odometer", headers=headers)
    assert listed.status_code == 200, listed.text
    return listed.json()["records"]


@pytest.mark.integration
@pytest.mark.asyncio
class TestSyncedRowNoteEdit:
    """A synced row's note is the user's: an edit sticks, and the row still goes with its source."""

    @pytest.mark.parametrize("notes", ["fixed typo", "", None])
    async def test_a_note_edit_sticks(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session, notes
    ):
        vin = own_vehicle.vin
        _visit, row = await _synced_row(client, auth_headers, db_session, vin)

        edited = await client.put(
            f"/api/vehicles/{vin}/odometer/{row['id']}",
            json={"notes": "first"},
            headers=auth_headers,
        )
        assert edited.status_code == 200, edited.text
        edited = await client.put(
            f"/api/vehicles/{vin}/odometer/{row['id']}", json={"notes": notes}, headers=auth_headers
        )
        assert edited.status_code == 200, edited.text
        # main: the lock kept the marker
        assert edited.json()["notes"] == notes

    async def test_deleting_the_visit_still_removes_the_edited_row(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session
    ):
        vin = own_vehicle.vin
        visit, row = await _synced_row(client, auth_headers, db_session, vin)
        edited = await client.put(
            f"/api/vehicles/{vin}/odometer/{row['id']}",
            json={"notes": "fixed typo"},
            headers=auth_headers,
        )
        assert edited.status_code == 200, edited.text

        gone = await client.delete(
            f"/api/vehicles/{vin}/service-visits/{visit['id']}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text
        assert [
            r for r in await _odometer_rows(client, auth_headers, vin) if r["id"] == row["id"]
        ] == []

    async def test_a_figure_and_note_edit_changes_both(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session
    ):
        vin = own_vehicle.vin
        _visit, row = await _synced_row(client, auth_headers, db_session, vin)
        edited = await client.put(
            f"/api/vehicles/{vin}/odometer/{row['id']}",
            json={"odometer_km": 5100, "notes": "fixed typo"},
            headers=auth_headers,
        )
        assert edited.status_code == 200, edited.text
        assert float(edited.json()["odometer_km"]) == 5100
        # main: the lock kept the marker
        assert edited.json()["notes"] == "fixed typo"

    @pytest.mark.parametrize(
        "original",
        ["Monthly reading", "[AUTO-SYNC from fuel #1]", "[AUTO-SYNC from fuel #1] copied by hand"],
    )
    async def test_a_manual_rows_note_still_changes(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session, original
    ):
        """An old marker left in a note is just text now, so an edit replaces it.

        Seeded directly, as an old row could still hold one.
        """
        vin = own_vehicle.vin
        row = OdometerRecord(
            vin=vin, date=date_type(2026, 8, 1), odometer_km=Decimal(4000), notes=original
        )
        db_session.add(row)
        await db_session.commit()
        edited = await client.put(
            f"/api/vehicles/{vin}/odometer/{row.id}",
            json={"notes": "fixed typo"},
            headers=auth_headers,
        )
        assert edited.status_code == 200, edited.text
        # main: a whole marker was locked, so the edit kept it
        assert edited.json()["notes"] == "fixed typo"


@pytest.mark.integration
@pytest.mark.asyncio
class TestAPastedMarkerIsJustANote:
    """Nothing finds a reading by its note any more, so marker text is kept as typed."""

    @pytest.mark.parametrize(
        "notes",
        [
            "[AUTO-SYNC from service_visit #1]",
            "see [AUTO-SYNC from fuel #2]",
            "[AUTO-SYNC from fuel #2",
        ],
    )
    async def test_a_create_keeps_the_note(
        self, client: AsyncClient, auth_headers, own_vehicle, notes
    ):
        vin = own_vehicle.vin
        made = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={"vin": vin, "date": "2026-08-01", "odometer_km": 4000, "notes": notes},
            headers=auth_headers,
        )
        assert made.status_code == 201, made.text
        # main: the marker was stripped out
        assert made.json()["notes"] == notes

    async def test_a_same_day_fill_up_leaves_a_hand_typed_marker_row_alone(
        self, client: AsyncClient, auth_headers, own_vehicle
    ):
        vin = own_vehicle.vin
        made = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={
                "vin": vin,
                "date": "2026-08-01",
                "odometer_km": 4000,
                "notes": "[AUTO-SYNC from fuel #2]",
            },
            headers=auth_headers,
        )
        assert made.status_code == 201, made.text
        fuel = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={"vin": vin, "date": "2026-08-01", "odometer_km": 4010, "liters": 40.0},
            headers=auth_headers,
        )
        assert fuel.status_code == 201, fuel.text
        rows = await _odometer_rows(client, auth_headers, vin)
        [manual] = [r for r in rows if r["id"] == made.json()["id"]]
        # Still the hand-entered reading and note, not the fill-up's.
        # main: the note was stripped to None
        assert (float(manual["odometer_km"]), manual["notes"]) == (
            4000.0,
            "[AUTO-SYNC from fuel #2]",
        )

    async def test_a_put_keeps_the_note(self, client: AsyncClient, auth_headers, own_vehicle):
        vin = own_vehicle.vin
        made = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={"vin": vin, "date": "2026-08-01", "odometer_km": 4000, "notes": "mine"},
            headers=auth_headers,
        )
        assert made.status_code == 201, made.text
        edited = await client.put(
            f"/api/vehicles/{vin}/odometer/{made.json()['id']}",
            json={"notes": "[AUTO-SYNC from service_visit #1]"},
            headers=auth_headers,
        )
        assert edited.status_code == 200, edited.text
        # main: the marker was stripped to None
        assert edited.json()["notes"] == "[AUTO-SYNC from service_visit #1]"

    @pytest.mark.own_vehicle(fuel_type="diesel")
    async def test_a_hand_typed_marker_is_just_a_note(
        self, client: AsyncClient, auth_headers, own_vehicle
    ):
        vin = own_vehicle.vin
        purchase = await client.post(
            f"/api/vehicles/{vin}/def",
            json={"vin": vin, "date": "2026-08-01"},
            headers=auth_headers,
        )
        assert purchase.status_code == 201, purchase.text
        def_id = purchase.json()["id"]
        typed = f"[AUTO-SYNC from def #{def_id}]"
        made = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={"vin": vin, "date": "2026-08-01", "odometer_km": 4000, "notes": typed},
            headers=auth_headers,
        )
        assert made.status_code == 201, made.text
        # main: the note was stripped to None
        assert made.json()["notes"] == typed

        gone = await client.delete(f"/api/vehicles/{vin}/def/{def_id}", headers=auth_headers)
        assert gone.status_code == 204, gone.text
        rows = await _odometer_rows(client, auth_headers, vin)
        assert [(r["id"], r["notes"]) for r in rows] == [(made.json()["id"], typed)]


async def _rotate(client: AsyncClient, headers: dict, vin: str, **figure: str) -> None:
    """Two tires mounted, then swapped on 2026-08-02 at `figure`."""
    ids = []
    for position in ("FL", "FR"):
        made = await client.post(
            f"/api/vehicles/{vin}/tires/create-and-mount",
            json={"vin": vin, "position": position, "mounted_on": "2026-07-01"},
            headers=headers,
        )
        assert made.status_code == 201, made.text
        ids.append(made.json()["id"])
    rotated = await client.post(
        f"/api/vehicles/{vin}/tires/rotate",
        json={
            "rotated_on": "2026-08-02",
            "moves": [
                {"tire_id": ids[0], "position": "FR"},
                {"tire_id": ids[1], "position": "FL"},
            ],
            **figure,
        },
        headers=headers,
    )
    assert rotated.status_code == 200, rotated.text


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheListSaysWhereEachReadingCameFrom:
    """The list carries each row's source and whether a record still owns it."""

    async def test_source_and_synced_per_row(self, client: AsyncClient, auth_headers, own_vehicle):
        vin = own_vehicle.vin
        manual = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={"vin": vin, "date": "2026-07-30", "odometer_km": 3900},
            headers=auth_headers,
        )
        assert manual.status_code == 201, manual.text
        fuel = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={"vin": vin, "date": "2026-08-01", "odometer_km": 4000, "liters": 40.0},
            headers=auth_headers,
        )
        assert fuel.status_code == 201, fuel.text
        await _rotate(client, auth_headers, vin, odometer_km="4100")

        rows = await _odometer_rows(client, auth_headers, vin)
        # main: neither key is in the response
        assert sorted((r["date"], r.get("source"), r.get("synced")) for r in rows) == [
            ("2026-07-30", "manual", False),
            ("2026-08-01", "fuel", True),
            # A rotation has no record to own its row, so nothing to edit it from.
            ("2026-08-02", "tire_rotation", False),
        ]


def test_a_null_source_reads_as_manual() -> None:
    """The column is nullable on old installs, and a bare str would 500 the list."""
    from app.schemas.odometer import OdometerRecordResponse

    record = OdometerRecordResponse.model_validate(
        {
            "id": 1,
            "vin": "ML32A5HJ9KH009478",
            "date": "2026-08-01",
            "odometer_km": "4000",
            "notes": None,
            "source": None,
            "synced": False,
            "created_at": "2026-08-01T09:00:00",
        }
    )
    # main: no source field at all, so this read None back
    assert getattr(record, "source", None) == "manual"
