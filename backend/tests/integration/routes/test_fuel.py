"""
Integration tests for fuel record routes.

Tests fuel record CRUD operations and MPG calculations.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AddressBookEntry, FuelRecord, Vehicle, Vendor


@pytest_asyncio.fixture
async def fresh_vin(db_session: AsyncSession, test_user: dict[str, object]) -> AsyncIterator[str]:
    """A vehicle of the test's own, deleted after (its fill-ups cascade)."""
    vin = f"STN{uuid.uuid4().hex[:14].upper()}"
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=test_user["id"],
            nickname="Station picker",
            vehicle_type="Car",
            year=2019,
            make="Mazda",
            model="3",
        )
    )
    await db_session.commit()
    yield vin
    await db_session.rollback()
    await db_session.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db_session.commit()


@pytest.mark.integration
@pytest.mark.fuel
@pytest.mark.asyncio
class TestFuelRecordRoutes:
    """Test fuel record API endpoints."""

    async def test_list_fuel_records(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test listing fuel records for a vehicle."""
        vehicle = test_vehicle_with_records
        response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert "records" in data
        assert "total" in data
        assert "average_l_per_100km" in data
        assert isinstance(data["records"], list)

    async def test_get_fuel_record_by_id(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test retrieving a specific fuel record."""
        vehicle = test_vehicle_with_records

        # First create a fuel record (vin required in body)
        create_response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-15",
                "liters": 47.318,
                "cost": 45.00,
                "odometer_km": 24944.77,
                "is_full_tank": True,
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )
        assert create_response.status_code == 201
        record = create_response.json()

        # Get the fuel record
        response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel/{record['id']}",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == record["id"]
        # Decimal fields are serialized as strings
        assert float(data["liters"]) == pytest.approx(47.318, abs=0.01)
        assert float(data["cost"]) == 45.00

    async def test_create_fuel_record(
        self, client: AsyncClient, auth_headers, test_vehicle, sample_fuel_payload
    ):
        """Test creating a new fuel record."""
        # Add vin to payload (required by API)
        payload = {**sample_fuel_payload, "vin": test_vehicle["vin"]}
        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/fuel",
            json=payload,
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        # Decimal fields are serialized as strings
        assert float(data["liters"]) == pytest.approx(payload["liters"], abs=0.01)
        assert float(data["cost"]) == payload["cost"]
        assert "id" in data
        # L/100km might be null for first record
        assert "l_per_100km" in data

    async def test_create_propane_tank_refill_without_odometer(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """The propane tab must be able to save a tank refill.

        This is verbatim what PropaneRecordForm posts: no odometer_km (a
        travel trailer has none, and a motorhome's reading says nothing
        about a grill bottle), no liters, propane volume plus the tank
        size/quantity pair. The schema-level "odometer_km is always
        required" rule added for issue #69 rejected every one of these
        with a 422, so the propane tab could not create a record at all.
        The unit tests of that rule only ever built propane records that
        also carried an odometer, which is a shape the UI never sends.
        """
        payload = {
            "vin": test_vehicle["vin"],
            "date": "2026-08-22",
            "propane_liters": 8.5,
            "tank_size_kg": 14.97,
            "tank_quantity": 1,
            "price_per_unit": 0.948,
            "price_basis": "per_volume",
            "cost": 8.06,
            "fuel_type": "Propane",
            "is_full_tank": False,
            "missed_fillup": False,
            "is_hauling": False,
            "notes": "Vendor: Tractor Supply",
        }

        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/fuel",
            json=payload,
            headers=auth_headers,
        )

        assert response.status_code == 201, response.text
        data = response.json()
        assert data["odometer_km"] is None
        assert float(data["propane_liters"]) == pytest.approx(8.5, abs=0.001)
        assert float(data["tank_size_kg"]) == pytest.approx(14.97, abs=0.01)
        assert data["tank_quantity"] == 1
        assert data["liters"] is None
        assert data["l_per_100km"] is None

    async def test_create_fuel_record_without_odometer_rejected(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """The propane exemption must not open the gate for liquid fuel."""
        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/fuel",
            json={
                "vin": test_vehicle["vin"],
                "date": "2026-08-22",
                "liters": 40.0,
                "cost": 45.00,
                "is_full_tank": True,
            },
            headers=auth_headers,
        )

        assert response.status_code == 422

    async def test_update_fuel_record(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test updating a fuel record."""
        vehicle = test_vehicle_with_records

        # Create a fuel record
        create_response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-15",
                "liters": 47.318,
                "cost": 45.00,
                "odometer_km": 24944.77,
                "is_full_tank": True,
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )
        record = create_response.json()

        # Update the record
        update_data = {
            "cost": 50.00,
            "notes": "Updated cost",
        }

        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{record['id']}",
            json=update_data,
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert float(data["cost"]) == 50.00
        assert data["notes"] == "Updated cost"

    async def test_delete_fuel_record(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test deleting a fuel record."""
        vehicle = test_vehicle_with_records

        # Create a fuel record
        create_response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-15",
                "liters": 47.318,
                "cost": 45.00,
                "odometer_km": 24944.77,
                "is_full_tank": True,
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )
        record = create_response.json()

        # Delete the record
        response = await client.delete(
            f"/api/vehicles/{vehicle['vin']}/fuel/{record['id']}",
            headers=auth_headers,
        )

        assert response.status_code == 204

        # Verify it's deleted
        get_response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel/{record['id']}",
            headers=auth_headers,
        )
        assert get_response.status_code == 404

    async def test_fuel_mpg_calculation(self, client: AsyncClient, auth_headers, own_vehicle):
        """Test that MPG is calculated correctly for consecutive full tanks."""
        # Its own vehicle: the shared one carries other tests' fill-ups, and one
        # at a lower odometer would be this first tank's previous one.
        vehicle = {"vin": own_vehicle.vin}

        # First fill-up (baseline)
        first_response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-01",
                "liters": 45.425,
                "cost": 43.20,
                "odometer_km": 16093.40,
                "is_full_tank": True,
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )
        assert first_response.status_code == 201
        first_record = first_response.json()
        # First record should have no L/100km (no previous record)
        assert first_record["l_per_100km"] is None

        # Second fill-up (should calculate L/100km)
        second_response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-15",
                "liters": 45.425,
                "cost": 43.20,
                "odometer_km": 16576.20,  # ~300 mi (482.80 km) driven
                "is_full_tank": True,
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )
        assert second_response.status_code == 201
        second_record = second_response.json()
        # 25 MPG = 9.41 L/100km (235.2145833... / 25)
        assert second_record["l_per_100km"] is not None
        assert float(second_record["l_per_100km"]) == pytest.approx(9.41, rel=0.1)

    async def test_partial_fillup_no_mpg(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test that partial fill-ups don't calculate MPG."""
        vehicle = test_vehicle

        # Full tank baseline
        await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-01",
                "liters": 45.425,
                "cost": 43.20,
                "odometer_km": 16093.40,
                "is_full_tank": True,
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )

        # Partial fill-up
        partial_response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-15",
                "liters": 30.283,
                "cost": 28.80,
                "odometer_km": 16576.20,
                "is_full_tank": False,  # Partial
                "price_per_unit": 3.60,
            },
            headers=auth_headers,
        )
        assert partial_response.status_code == 201
        partial_record = partial_response.json()
        # Partial fill-ups should not have L/100km
        assert partial_record["l_per_100km"] is None

    async def test_fuel_record_unauthorized(self, client: AsyncClient, test_vehicle_with_records):
        """Test that unauthenticated users cannot access fuel records."""
        vehicle = test_vehicle_with_records
        response = await client.get(f"/api/vehicles/{vehicle['vin']}/fuel")

        assert response.status_code == 401

    async def test_create_fuel_record_validation(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that invalid fuel records are rejected."""
        invalid_payload = {
            "vin": test_vehicle["vin"],
            "date": "2024-01-15",
            "liters": -47.318,  # Negative liters should fail
            "cost": 45.00,
            "odometer_km": 24944.77,
            "is_full_tank": True,
        }

        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/fuel",
            json=invalid_payload,
            headers=auth_headers,
        )

        assert response.status_code == 422  # Validation error

    @pytest.mark.parametrize("duration", ["9999999999", "600000:00", "10000:00:01"])
    async def test_a_trip_duration_past_the_cap_is_refused_on_create_and_edit(
        self, client: AsyncClient, auth_headers, test_vehicle, duration: str
    ):
        """The column is a 32-bit integer, so on PostgreSQL anything over
        2,147,483,647 seconds was a 500 from the driver. 10,000 hours is the cap."""
        vin = test_vehicle["vin"]
        body = {
            "vin": vin,
            "date": "2024-01-15",
            "liters": 40.0,
            "odometer_km": 24944.77,
            "is_full_tank": True,
        }
        created = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={**body, "obc_trip_duration_s": duration},
            headers=auth_headers,
        )
        assert created.status_code == 422, created.text
        (problem,) = created.json()["details"]
        assert problem["loc"] == ["body", "obc_trip_duration_s"]
        assert problem["msg"] == "Input should be less than or equal to 36000000"

        saved = await client.post(f"/api/vehicles/{vin}/fuel", json=body, headers=auth_headers)
        assert saved.status_code == 201, saved.text
        edited = await client.put(
            f"/api/vehicles/{vin}/fuel/{saved.json()['id']}",
            json={"obc_trip_duration_s": duration},
            headers=auth_headers,
        )
        assert edited.status_code == 422, edited.text
        assert edited.json()["details"][0]["loc"] == ["body", "obc_trip_duration_s"]

    async def test_a_trip_duration_at_the_cap_saves(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        vin = test_vehicle["vin"]
        response = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-01-15",
                "liters": 40.0,
                "odometer_km": 24944.77,
                "is_full_tank": True,
                "obc_trip_duration_s": "10000:00",
            },
            headers=auth_headers,
        )
        assert response.status_code == 201, response.text
        assert response.json()["obc_trip_duration_s"] == 36_000_000

    async def test_fuel_record_pagination(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test fuel record pagination."""
        vehicle = test_vehicle_with_records

        # Test pagination with limit
        response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel?skip=0&limit=5",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["records"]) <= 5

    async def test_fuel_record_hauling_filter(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test fuel record filtering for hauling/towing."""
        vehicle = test_vehicle

        # Create normal fill-up
        await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-01",
                "liters": 45.425,
                "cost": 43.20,
                "odometer_km": 16093.40,
                "is_full_tank": True,
                "is_hauling": False,
            },
            headers=auth_headers,
        )

        # Create hauling fill-up
        await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-01-15",
                "liters": 56.781,
                "cost": 54.00,
                "odometer_km": 16495.74,
                "is_full_tank": True,
                "is_hauling": True,
            },
            headers=auth_headers,
        )

        # Test with include_hauling=false
        response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel?include_hauling=false",
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        # Average L/100km should exclude hauling records
        assert "average_l_per_100km" in data


@pytest.mark.integration
@pytest.mark.fuel
@pytest.mark.def_records
@pytest.mark.asyncio
class TestFuelDEFSync:
    """Test DEF auto-sync from fuel records."""

    async def test_create_fuel_with_def_creates_linked_def_record(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that creating a fuel record with def_fill_level auto-creates a DEF record."""
        vin = test_vehicle["vin"]

        # Create fuel record with DEF fill level (backend expects 0.00-1.00)
        response = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-08-01",
                "liters": 56.781,
                "cost": 54.00,
                "odometer_km": 96560.40,
                "is_full_tank": True,
                "def_fill_level": 0.50,
            },
            headers=auth_headers,
        )
        assert response.status_code == 201
        fuel_record = response.json()

        # Check DEF records for this vehicle
        def_response = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        assert def_response.status_code == 200
        def_data = def_response.json()

        # Find the auto-synced DEF record
        auto_records = [r for r in def_data["records"] if r.get("entry_type") == "auto_fuel_sync"]
        assert len(auto_records) >= 1

        synced = auto_records[-1]
        assert synced["origin_fuel_record_id"] == fuel_record["id"]
        assert float(synced["fill_level"]) == pytest.approx(0.50, abs=0.01)
        assert float(synced["odometer_km"]) == pytest.approx(96560.40, abs=0.01)
        assert synced["date"] == "2024-08-01"

    async def test_create_fuel_without_def_no_def_record(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that creating a fuel record without def_fill_level does NOT create a DEF record."""
        vin = test_vehicle["vin"]

        # Get initial DEF record count
        initial_def = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        initial_count = initial_def.json()["total"]

        # Create fuel record WITHOUT DEF level
        response = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-08-05",
                "liters": 45.425,
                "cost": 43.20,
                "odometer_km": 97364.87,
                "is_full_tank": True,
            },
            headers=auth_headers,
        )
        assert response.status_code == 201

        # DEF record count should not change
        after_def = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        assert after_def.json()["total"] == initial_count

    async def test_update_fuel_def_updates_linked_record(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that updating def_fill_level on a fuel record updates the linked DEF record."""
        vin = test_vehicle["vin"]

        # Create fuel record with DEF level
        create_resp = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-09-01",
                "liters": 52.996,
                "cost": 50.00,
                "odometer_km": 99779.08,
                "is_full_tank": True,
                "def_fill_level": 0.75,
            },
            headers=auth_headers,
        )
        assert create_resp.status_code == 201
        fuel_id = create_resp.json()["id"]

        # Update the fuel record with a new DEF level
        update_resp = await client.put(
            f"/api/vehicles/{vin}/fuel/{fuel_id}",
            json={
                "def_fill_level": 0.25,
            },
            headers=auth_headers,
        )
        assert update_resp.status_code == 200

        # Verify the linked DEF record was updated
        def_response = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        auto_records = [
            r for r in def_response.json()["records"] if r.get("origin_fuel_record_id") == fuel_id
        ]
        assert len(auto_records) == 1
        assert float(auto_records[0]["fill_level"]) == pytest.approx(0.25, abs=0.01)

    async def test_update_fuel_clear_def_removes_linked_record(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that setting def_fill_level to null removes the linked DEF record."""
        vin = test_vehicle["vin"]

        # Create fuel record with DEF level
        create_resp = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-10-01",
                "liters": 49.210,
                "cost": 47.00,
                "odometer_km": 102997.76,
                "is_full_tank": True,
                "def_fill_level": 0.60,
            },
            headers=auth_headers,
        )
        assert create_resp.status_code == 201
        fuel_id = create_resp.json()["id"]

        # Verify DEF record exists
        def_response = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        linked = [
            r for r in def_response.json()["records"] if r.get("origin_fuel_record_id") == fuel_id
        ]
        assert len(linked) == 1

        # Update fuel record with null DEF level (clear it)
        update_resp = await client.put(
            f"/api/vehicles/{vin}/fuel/{fuel_id}",
            json={
                "def_fill_level": None,
            },
            headers=auth_headers,
        )
        assert update_resp.status_code == 200

        # Verify DEF record was removed
        def_after = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        linked_after = [
            r for r in def_after.json()["records"] if r.get("origin_fuel_record_id") == fuel_id
        ]
        assert len(linked_after) == 0

    async def test_delete_fuel_cascades_def_record(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that deleting a fuel record also removes the linked DEF record."""
        vin = test_vehicle["vin"]

        # Create fuel record with DEF level
        create_resp = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-11-01",
                "liters": 60.567,
                "cost": 58.00,
                "odometer_km": 106216.44,
                "is_full_tank": True,
                "def_fill_level": 0.80,
            },
            headers=auth_headers,
        )
        assert create_resp.status_code == 201
        fuel_id = create_resp.json()["id"]

        # Verify DEF record exists
        def_response = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        linked = [
            r for r in def_response.json()["records"] if r.get("origin_fuel_record_id") == fuel_id
        ]
        assert len(linked) == 1

        # Delete the fuel record
        del_resp = await client.delete(
            f"/api/vehicles/{vin}/fuel/{fuel_id}",
            headers=auth_headers,
        )
        assert del_resp.status_code == 204

        # Verify DEF record was also deleted
        def_after = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        linked_after = [
            r for r in def_after.json()["records"] if r.get("origin_fuel_record_id") == fuel_id
        ]
        assert len(linked_after) == 0

    async def test_def_response_includes_entry_type(
        self, client: AsyncClient, auth_headers, test_vehicle
    ):
        """Test that DEF records include entry_type and origin_fuel_record_id in response."""
        vin = test_vehicle["vin"]

        # Create a manual DEF record (purchase)
        manual_resp = await client.post(
            f"/api/vehicles/{vin}/def",
            json={
                "vin": vin,
                "date": "2024-12-01",
                "liters": 9.464,
                "cost": 15.00,
                "fill_level": 1.0,
            },
            headers=auth_headers,
        )
        assert manual_resp.status_code == 201
        manual_data = manual_resp.json()
        assert manual_data["entry_type"] == "purchase"
        assert manual_data["origin_fuel_record_id"] is None

        # Create a fuel record with DEF → auto-synced DEF record
        fuel_resp = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-12-15",
                "liters": 52.996,
                "cost": 50.00,
                "odometer_km": 109435.12,
                "is_full_tank": True,
                "def_fill_level": 0.50,
            },
            headers=auth_headers,
        )
        assert fuel_resp.status_code == 201
        fuel_id = fuel_resp.json()["id"]

        # Verify the auto-synced record has correct entry_type
        def_response = await client.get(
            f"/api/vehicles/{vin}/def",
            headers=auth_headers,
        )
        auto_records = [
            r for r in def_response.json()["records"] if r.get("origin_fuel_record_id") == fuel_id
        ]
        assert len(auto_records) == 1
        assert auto_records[0]["entry_type"] == "auto_fuel_sync"

    async def test_create_fuel_record_with_rebate(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """A rebate is stored and returned; `cost` holds the net the client sends
        (price × volume − rebate), so cost analytics reflect actual spend."""
        vehicle = test_vehicle_with_records
        response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-02-20",
                "liters": 40.0,
                "price_per_unit": 0.90,  # gross 36.00; $8 rebate → net 28.00
                "rebate": 8.00,
                "cost": 28.00,
                "odometer_km": 25000.0,
                "is_full_tank": True,
            },
            headers=auth_headers,
        )
        assert response.status_code == 201
        record = response.json()
        assert float(record["rebate"]) == 8.00
        assert float(record["cost"]) == 28.00

    async def test_fuel_rebate_defaults_null(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """A fill-up without a rebate leaves the field null (not zero)."""
        vehicle = test_vehicle_with_records
        response = await client.post(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            json={
                "vin": vehicle["vin"],
                "date": "2024-03-05",
                "liters": 30.0,
                "cost": 27.00,
                "odometer_km": 25500.0,
                "is_full_tank": True,
                "price_per_unit": 0.90,
            },
            headers=auth_headers,
        )
        assert response.status_code == 201
        assert response.json()["rebate"] is None


@pytest.mark.integration
@pytest.mark.fuel
@pytest.mark.asyncio
class TestFuelRecordStationName:
    """Issue #108: a saved station must be readable back off the record.

    Picking an address-book station stores the FK and nulls
    ``station_name_freetext`` (fuel_station_sync case 1). The record therefore
    carried no readable station name at all, so the edit form rendered a blank
    box and the reporter concluded the station "won't save" unless he used
    "one-time visit" (the only path that writes freetext). The API now returns
    a resolved ``station_name`` on every read path.
    """

    async def _gas_station(self, client: AsyncClient, auth_headers, name: str) -> int:
        """Create a gas-station address-book entry, return its id."""
        response = await client.post(
            "/api/address-book",
            json={"business_name": name, "poi_category": "gas_station"},
            headers=auth_headers,
        )
        assert response.status_code == 201
        return response.json()["id"]

    async def _fill_up(self, client: AsyncClient, auth_headers, vin: str, **station) -> dict:
        """Create a fill-up carrying the given station fields."""
        response = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": "2024-04-01",
                "liters": 35.0,
                "cost": 31.50,
                "price_per_unit": 0.90,
                "odometer_km": 26000.0,
                "is_full_tank": True,
                **station,
            },
            headers=auth_headers,
        )
        assert response.status_code == 201
        return response.json()

    async def test_create_returns_picked_station_name(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Picking an address-book station resolves its name on the response."""
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Exxon Mobil #42")

        record = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        assert record["station_address_book_id"] == station_id
        # The FK path nulls freetext — station_name is the only readable name.
        assert record["station_name_freetext"] is None
        assert record["station_name"] == "Exxon Mobil #42"

    async def test_get_returns_picked_station_name(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """#108 core: re-reading the record (the edit form's load) shows the station."""
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Costco Fuel")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["station_name"] == "Costco Fuel", (
            "editing a fill-up showed a blank station box because the API "
            "returned only the FK with no resolvable name (issue #108)"
        )

    async def test_list_returns_picked_station_name(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """The list path resolves names too (batched, no N+1)."""
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Shell Highway 6")
        await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        response = await client.get(
            f"/api/vehicles/{vehicle['vin']}/fuel",
            headers=auth_headers,
        )

        assert response.status_code == 200
        names = [r["station_name"] for r in response.json()["records"]]
        assert "Shell Highway 6" in names

    async def test_one_time_visit_station_name_falls_back_to_freetext(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """A one-time visit has no FK — station_name mirrors the freetext."""
        vehicle = test_vehicle_with_records

        record = await self._fill_up(
            client,
            auth_headers,
            vehicle["vin"],
            station_name_freetext="Roadside Pumps",
            one_time_visit=True,
        )

        assert record["station_address_book_id"] is None
        assert record["station_name_freetext"] == "Roadside Pumps"
        assert record["station_name"] == "Roadside Pumps"

    async def test_no_station_yields_null_name(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """A fill-up with no station at all reports no name."""
        vehicle = test_vehicle_with_records

        record = await self._fill_up(client, auth_headers, vehicle["vin"])

        assert record["station_name"] is None

    async def test_update_renames_station_via_freetext(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """#108 second half: typing a new name over a picked station must win.

        The form previously kept the stale FK when the user retyped, and
        fuel_station_sync case 1 lets the FK beat the freetext — so the typed
        name was silently discarded. Sending freetext WITHOUT the FK (what the
        fixed form does on divergence) must re-point the record.
        """
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Old Station")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={
                "station_address_book_id": None,
                "station_name_freetext": "New Roadside Stop",
                "one_time_visit": True,
            },
            headers=auth_headers,
        )

        assert response.status_code == 200
        record = response.json()
        assert record["station_name"] == "New Roadside Stop"
        assert record["station_address_book_id"] is None

    async def test_update_promotes_typed_station_to_address_book(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Editing a fill-up must promote a typed station like creating one does.

        ``update_fuel_record`` bypassed ``resolve_fuel_station`` and raw-wrote
        the columns, so a station typed during an edit was never added to the
        address book (create has always promoted it). Both paths now resolve.
        """
        vehicle = test_vehicle_with_records
        created = await self._fill_up(client, auth_headers, vehicle["vin"])

        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={"station_name_freetext": "Buc-ees Luling", "one_time_visit": False},
            headers=auth_headers,
        )

        assert response.status_code == 200
        record = response.json()
        assert record["station_name"] == "Buc-ees Luling"
        assert record["station_address_book_id"] is not None, (
            "a station typed while editing was stored as raw freetext and never "
            "promoted to the address book, unlike the create path (issue #108)"
        )

        # It must be a real, reusable gas-station entry in the address book.
        book = await client.get("/api/address-book", headers=auth_headers)
        assert book.status_code == 200
        entries = book.json()
        entries = entries["entries"] if isinstance(entries, dict) else entries
        match = [e for e in entries if e["id"] == record["station_address_book_id"]]
        assert match, "promoted station is not in the address book"
        assert match[0]["business_name"] == "Buc-ees Luling"
        assert match[0]["poi_category"] == "gas_station"

    async def test_retyped_name_beats_a_stale_fk_server_side(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """The FK must not silently beat a name the caller typed.

        This is #108's actual mechanism, pinned at the API rather than the
        form: resolve_fuel_station case 1 honored the FK and dropped the
        freetext, so any client that did not remember to null the FK itself
        had its typed station discarded. The server now arbitrates.
        """
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Old Station")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        # Both fields sent, and they disagree — the typed name is the intent.
        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={
                "station_address_book_id": station_id,
                "station_name_freetext": "Chevron On Main",
            },
            headers=auth_headers,
        )

        assert response.status_code == 200
        record = response.json()
        assert record["station_name"] == "Chevron On Main", (
            "the stale FK won over the typed station name — issue #108's "
            "mechanism, still reachable by any non-form API client"
        )
        assert record["station_address_book_id"] != station_id

    async def test_typed_name_matching_the_link_keeps_the_link(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Sending the linked station's own name is not a re-point."""
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Same Station")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={
                "station_address_book_id": station_id,
                "station_name_freetext": "same station",  # case-insensitive match
            },
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["station_address_book_id"] == station_id

    async def test_update_preserves_a_one_time_visit_station(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Editing a one-time-visit station must not promote it.

        The user deliberately kept this stop out of the address book. Routing
        update through the resolver made a typo fix promote it whenever the
        caller did not re-assert one_time_visit.
        """
        vehicle = test_vehicle_with_records
        created = await self._fill_up(
            client,
            auth_headers,
            vehicle["vin"],
            station_name_freetext="Roadside Pumps",
            one_time_visit=True,
        )
        assert created["station_address_book_id"] is None

        # one_time_visit deliberately NOT sent: the flag isn't stored, so the
        # server must infer it from the record's shape (freetext, no FK) rather
        # than defaulting to False and promoting.
        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={"station_name_freetext": "Roadside Pumps 2"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        record = response.json()
        assert record["station_name"] == "Roadside Pumps 2"
        assert record["station_address_book_id"] is None, (
            "a one-time-visit station was promoted into the address book on edit"
        )

        # And it must not have leaked into the address book as a side effect.
        book = await client.get("/api/address-book", headers=auth_headers)
        entries = book.json()
        entries = entries["entries"] if isinstance(entries, dict) else entries
        assert not [e for e in entries if e["business_name"] == "Roadside Pumps 2"]

    async def test_partial_update_does_not_wipe_the_linked_station(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """An omitted station field must not be read as 'clear the station'.

        ``exclude_unset`` means an absent key carries no intent; defaulting it
        to None would let a caller that sends only one station field silently
        wipe the other.
        """
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Kept Station")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        # Only freetext sent, and it is null — the FK was never mentioned.
        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={"station_name_freetext": None},
            headers=auth_headers,
        )

        assert response.status_code == 200
        record = response.json()
        assert record["station_address_book_id"] == station_id
        assert record["station_name"] == "Kept Station"

    async def test_unrelated_save_does_not_inflate_station_usage(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records, db_session
    ):
        """Re-sending an unchanged station must not bump its usage_count.

        The form posts the station fields on every save. usage_count orders the
        station autocomplete and the POI list, so bumping it per save (rather
        than per fill-up) would quietly reorder the user's suggestions.
        """
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Counted Station")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        # usage_count is not exposed by the API (it only orders the
        # autocomplete), so read it off the row the client session shares.
        async def usage() -> int:
            entry = await db_session.get(AddressBookEntry, station_id)
            await db_session.refresh(entry)
            return entry.usage_count or 0

        before = await usage()

        # Exactly what the form sends on an unrelated edit: station unchanged.
        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={
                "notes": "topped off",
                "station_address_book_id": station_id,
                "station_name_freetext": None,
            },
            headers=auth_headers,
        )
        assert response.status_code == 200

        assert await usage() == before, (
            "an unrelated edit bumped the station's usage_count — it counts fill-ups, not saves"
        )

    async def test_update_of_other_field_preserves_station(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Editing an unrelated field must not disturb the linked station."""
        vehicle = test_vehicle_with_records
        station_id = await self._gas_station(client, auth_headers, "Sticky Station")
        created = await self._fill_up(
            client, auth_headers, vehicle["vin"], station_address_book_id=station_id
        )

        response = await client.put(
            f"/api/vehicles/{vehicle['vin']}/fuel/{created['id']}",
            json={"notes": "topped off"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        record = response.json()
        assert record["station_address_book_id"] == station_id
        assert record["station_name"] == "Sticky Station"

    async def test_a_typed_station_links_the_manual_entry_of_that_name(
        self, client: AsyncClient, auth_headers, db_session, fresh_vin
    ):
        """A station saved on the Address Book page has category "Gas Station" and no
        poi_category. Typing its name on a fill-up looked at poi_category only,
        missed it and made a second entry of the same name (#194)."""
        name = f"ZZ Typed Fuel {uuid.uuid4().hex[:8]}"
        same_name = func.lower(AddressBookEntry.business_name) == name.lower()
        try:
            manual = await client.post(
                "/api/address-book",
                json={"business_name": name, "category": "Gas Station"},
                headers=auth_headers,
            )
            assert manual.status_code == 201, manual.text

            created = await self._fill_up(
                client, auth_headers, fresh_vin, station_name_freetext=name.upper()
            )
            reread = await client.get(
                f"/api/vehicles/{fresh_vin}/fuel/{created['id']}", headers=auth_headers
            )
            assert reread.status_code == 200, reread.text
            assert reread.json()["station_address_book_id"] == manual.json()["id"]

            entries = (
                await db_session.execute(
                    select(func.count()).select_from(AddressBookEntry).where(same_name)
                )
            ).scalar_one()
            assert entries == 1
        finally:
            await db_session.rollback()
            await db_session.execute(delete(FuelRecord).where(FuelRecord.vin == fresh_vin))
            await db_session.execute(delete(AddressBookEntry).where(same_name))
            # Before #194 the manual create copied the station into vendors too.
            await db_session.execute(delete(Vendor).where(func.lower(Vendor.name) == name.lower()))
            await db_session.commit()

    async def test_a_typed_station_links_the_poi_twin_over_the_manual_copy(
        self, client: AsyncClient, auth_headers, db_session, fresh_vin
    ):
        """Guard: it passes before #194's fix too, because the manual row wasn't a
        candidate at all. Now it is, so the lookup needs an order.

        Users who hit #194 already have a manual "Gas Station" entry and a
        poi_category twin of the same name, and ``.limit(1)`` with no order links
        whichever row comes back first. Mutants that kill it: dropping the ORDER BY
        (the manual row, inserted first, wins), and the bare comparison in place of
        ``.is_(True)`` (its NULL sorts first under DESC on PostgreSQL only, so that
        one dies in the PG sidecar).
        """
        name = f"ZZ Twin Fuel {uuid.uuid4().hex[:8]}"
        try:
            manual = AddressBookEntry(business_name=name, category="Gas Station", usage_count=0)
            db_session.add(manual)
            await db_session.commit()
            twin = AddressBookEntry(business_name=name, poi_category="gas_station", usage_count=3)
            db_session.add(twin)
            await db_session.commit()
            assert manual.id < twin.id

            created = await self._fill_up(
                client, auth_headers, fresh_vin, station_name_freetext=name.lower()
            )

            assert created["station_address_book_id"] == twin.id
        finally:
            await db_session.rollback()
            await db_session.execute(delete(FuelRecord).where(FuelRecord.vin == fresh_vin))
            await db_session.execute(
                delete(AddressBookEntry).where(AddressBookEntry.business_name == name)
            )
            await db_session.commit()


@pytest.mark.integration
@pytest.mark.fuel
@pytest.mark.asyncio
async def test_a_vehicle_tracked_by_hours_can_log_a_fill_up(client: AsyncClient, auth_headers):
    """The fuel form hides Mileage for an hours-only vehicle, so it posts no
    odometer. That used to be a 422 on every save; the hours reading counts."""
    vin = "HRSBTF1234567890X"
    created = await client.post(
        "/api/vehicles",
        json={"vin": vin, "nickname": "Boat", "vehicle_type": "Boat", "usage_unit": "hours"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text

    for day, hours, litres in [("2026-09-01", "100.0", "40"), ("2026-09-08", "120.0", "30")]:
        response = await client.post(
            f"/api/vehicles/{vin}/fuel",
            json={
                "vin": vin,
                "date": day,
                "engine_hours": hours,
                "liters": litres,
                "is_full_tank": True,
            },
            headers=auth_headers,
        )
        assert response.status_code == 201, response.text

    listed = await client.get(f"/api/vehicles/{vin}/fuel", headers=auth_headers)
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    # 30 L over 20 h.
    assert listed.json()["average_l_per_hr"] == "1.50"
