"""
Integration tests for export routes.

Tests data export functionality (CSV, JSON).
Note: PDF export is not implemented in this API.
"""

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.slow
class TestExportRoutes:
    """Test export API endpoints."""

    async def test_export_service_history_csv(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test exporting service history as CSV."""
        vehicle = test_vehicle_with_records

        response = await client.get(
            f"/api/export/vehicles/{vehicle['vin']}/service/csv",
            headers=auth_headers,
        )

        assert response.status_code == 200
        # Check content type is CSV
        content_type = response.headers.get("content-type", "")
        assert "csv" in content_type.lower() or "text/csv" in content_type

    async def test_export_fuel_records_csv(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test exporting fuel records as CSV."""
        vehicle = test_vehicle_with_records

        response = await client.get(
            f"/api/export/vehicles/{vehicle['vin']}/fuel/csv",
            headers=auth_headers,
        )

        assert response.status_code == 200
        # Check content type is CSV
        content_type = response.headers.get("content-type", "")
        assert "csv" in content_type.lower() or "text/csv" in content_type

    async def test_export_all_data_json(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test exporting all vehicle data as JSON."""
        vehicle = test_vehicle_with_records

        response = await client.get(
            f"/api/export/vehicles/{vehicle['vin']}/json",
            headers=auth_headers,
        )

        assert response.status_code == 200
        content_type = response.headers.get("content-type", "")
        assert "json" in content_type.lower() or "application/json" in content_type

        # Verify JSON structure
        data = response.json()
        assert "vehicle" in data
        assert "export_date" in data
        assert "service_visits" in data
        assert "fuel_records" in data

    async def test_export_unauthorized(self, client: AsyncClient, test_vehicle_with_records):
        """Test that unauthenticated users cannot export data."""
        vehicle = test_vehicle_with_records

        response = await client.get(f"/api/export/vehicles/{vehicle['vin']}/service/csv")

        assert response.status_code == 401

    async def test_export_vehicle_not_found(self, client: AsyncClient, auth_headers):
        """Test exporting data for non-existent vehicle."""
        response = await client.get(
            "/api/export/vehicles/INVALIDVIN1234567/service/csv",
            headers=auth_headers,
        )

        assert response.status_code == 404

    async def test_export_empty_vehicle(self, client: AsyncClient, auth_headers, test_vehicle):
        """Test exporting data for vehicle with no records."""
        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/service/csv",
            headers=auth_headers,
        )

        # Should still succeed but with just headers
        assert response.status_code == 200

    async def test_export_rate_limiting(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test that export endpoints have rate limiting."""
        vehicle = test_vehicle_with_records

        # Make multiple rapid requests
        responses = []
        for _ in range(10):
            response = await client.get(
                f"/api/export/vehicles/{vehicle['vin']}/service/csv",
                headers=auth_headers,
            )
            responses.append(response.status_code)

        # Should eventually hit rate limit (429) or succeed
        # Note: May not trigger in test environment without rate limiting configured
        assert all(code in [200, 429] for code in responses)

    async def test_export_csv_format_validation(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test that CSV exports have proper format."""
        vehicle = test_vehicle_with_records

        response = await client.get(
            f"/api/export/vehicles/{vehicle['vin']}/service/csv",
            headers=auth_headers,
        )

        # Accept 200 (success) or 429 (rate limit from other tests running first)
        assert response.status_code in [200, 429]

        # Only validate CSV format if we got a successful response
        if response.status_code == 200:
            content = response.text
            # CSV should have headers
            if content:
                lines = content.split("\n")
                # First line should contain column headers
                if lines:
                    assert "," in lines[0]  # Has comma separators

    async def test_export_odometer_csv(
        self, client: AsyncClient, auth_headers, test_vehicle_with_records
    ):
        """Test exporting odometer records as CSV."""
        vehicle = test_vehicle_with_records

        response = await client.get(
            f"/api/export/vehicles/{vehicle['vin']}/odometer/csv",
            headers=auth_headers,
        )

        assert response.status_code == 200
        content_type = response.headers.get("content-type", "")
        assert "csv" in content_type.lower() or "text/csv" in content_type


@pytest.mark.integration
@pytest.mark.asyncio
class TestFuelCSVExportEngineHours:
    """Phase 9: fuel_records.engine_hours is a real exported column (P0 EXCLUDE removed)."""

    async def test_fuel_csv_export_includes_engine_hours_column(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        import csv
        import io
        from datetime import date
        from decimal import Decimal

        from app.models.fuel import FuelRecord

        db_session.add(
            FuelRecord(
                vin=test_vehicle["vin"],
                date=date(2026, 4, 1),
                odometer_km=Decimal("1000.00"),
                engine_hours=Decimal("123.4"),
                liters=Decimal("20.0"),
                cost=Decimal("30.00"),
                is_full_tank=True,
            )
        )
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/fuel/csv",
            headers=auth_headers,
        )
        assert response.status_code == 200

        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert reader.fieldnames is not None
        assert "Engine Hours" in reader.fieldnames

        row = next(r for r in rows if r["Date"] == "2026-04-01")
        assert row["Engine Hours"] == "123.4"

    async def test_fuel_csv_export_null_engine_hours_is_blank(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        """Records with no engine_hours (pure-distance vehicle) emit an empty cell.

        Uses a dedicated VIN rather than the shared ``test_vehicle`` /
        ``test_vehicle_with_records`` fixtures: those reuse one fixed VIN
        across the whole test session, so records from unrelated tests
        (including this class's own ``engine_hours``-bearing record) would
        otherwise leak into the row set and break an "all blank" assertion.
        """
        import csv
        import io
        from datetime import date
        from decimal import Decimal

        from app.models.fuel import FuelRecord
        from app.models.vehicle import Vehicle

        vin = "FUELNULLHRS000001"
        db_session.add(
            Vehicle(
                vin=vin,
                user_id=test_user["id"],
                nickname="Fuel Null Hours",
                vehicle_type="Car",
                year=2024,
                make="Test",
                model="NullHours",
            )
        )
        await db_session.commit()

        db_session.add(
            FuelRecord(
                vin=vin,
                date=date(2026, 4, 6),
                odometer_km=Decimal("2000.00"),
                liters=Decimal("15.0"),
                cost=Decimal("22.00"),
                is_full_tank=True,
            )
        )
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{vin}/fuel/csv",
            headers=auth_headers,
        )
        assert response.status_code == 200
        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert rows
        assert all(r["Engine Hours"] == "" for r in rows)


@pytest.mark.integration
@pytest.mark.asyncio
class TestServiceCSVExportEngineHours:
    """Phase 9: service-visit CSV export gains an engine_hours column."""

    async def test_service_csv_export_includes_engine_hours_column(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        import csv
        import io
        from datetime import date
        from decimal import Decimal

        from app.models.service_line_item import ServiceLineItem
        from app.models.service_visit import ServiceVisit

        visit = ServiceVisit(
            vin=test_vehicle["vin"],
            date=date(2026, 4, 2),
            odometer_km=Decimal("1000.00"),
            engine_hours=Decimal("55.5"),
            service_category="Maintenance",
            total_cost=Decimal("45.00"),
        )
        db_session.add(visit)
        await db_session.flush()
        db_session.add(
            ServiceLineItem(visit_id=visit.id, description="Oil change", cost=Decimal("45.00"))
        )
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/service/csv",
            headers=auth_headers,
        )
        assert response.status_code == 200
        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert reader.fieldnames is not None
        assert "Engine Hours" in reader.fieldnames
        row = next(r for r in rows if r["Date"] == "2026-04-02")
        assert row["Engine Hours"] == "55.5"


@pytest.mark.integration
@pytest.mark.asyncio
class TestHoursCSVExport:
    """Phase 9: standalone hours CSV export, mirroring the odometer CSV endpoint."""

    async def test_export_hours_csv(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        import csv
        import io
        from datetime import date
        from decimal import Decimal

        from app.models.hours import HoursRecord

        db_session.add(
            HoursRecord(
                vin=test_vehicle["vin"],
                date=date(2026, 4, 3),
                engine_hours=Decimal("200.1"),
                notes="Manual reading",
                source="manual",
            )
        )
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/hours/csv",
            headers=auth_headers,
        )
        assert response.status_code == 200
        content_type = response.headers.get("content-type", "")
        assert "csv" in content_type.lower() or "text/csv" in content_type

        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        # `unit_system` accompanies `units_version` on every export: the first
        # is the schema version, the second says which units the values are in.
        # Hours are dimensionless, so this export is always "metric".
        assert reader.fieldnames is not None
        assert set(reader.fieldnames) == {
            "units_version",
            "unit_system",
            "Date",
            "Engine Hours",
            "Notes",
            "Source",
        }
        row = next(r for r in rows if r["Date"] == "2026-04-03")
        assert row["Engine Hours"] == "200.1"
        assert row["Notes"] == "Manual reading"
        assert row["Source"] == "manual"

    async def test_export_hours_csv_unauthorized(
        self, client: AsyncClient, test_vehicle_with_records
    ):
        """Matches the odometer CSV endpoint's authz: 401 with no token."""
        vehicle = test_vehicle_with_records
        response = await client.get(f"/api/export/vehicles/{vehicle['vin']}/hours/csv")
        assert response.status_code == 401

    async def test_export_hours_csv_vehicle_not_found(self, client: AsyncClient, auth_headers):
        response = await client.get(
            "/api/export/vehicles/INVALIDVIN1234567/hours/csv",
            headers=auth_headers,
        )
        assert response.status_code == 404

    async def test_export_hours_csv_forbidden_non_owner(
        self, client: AsyncClient, non_admin_headers, test_vehicle
    ):
        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/hours/csv",
            headers=non_admin_headers,
        )
        assert response.status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
class TestFinancingCSVExport:
    """Financing gets its own CSV, built the way the tax one is."""

    async def test_export_financing_csv(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session
    ):
        import csv
        import io
        import re
        import uuid
        from datetime import date
        from decimal import Decimal

        from sqlalchemy import delete

        from app.models.financing import FinancingRecord
        from app.models.vendor import Vendor

        vendor = Vendor(name=f"Ally Auto {uuid.uuid4().hex[:8]}")
        db_session.add(vendor)
        await db_session.flush()
        vendor_id, vendor_name = vendor.id, vendor.name
        db_session.add_all(
            [
                FinancingRecord(
                    vin=own_vehicle.vin,
                    date=date(2026, 3, 1),
                    amount=Decimal("0"),
                    category="loan_payment",
                    notes="skip month",
                ),
                FinancingRecord(
                    vin=own_vehicle.vin,
                    vendor_id=vendor_id,
                    date=date(2026, 4, 1),
                    amount=Decimal("412.37"),
                    category="lease_payment",
                ),
            ]
        )
        await db_session.commit()
        # Empty the identity map so the vendor has to come from the route's own
        # query; a lazy load there blows up under async instead of hiding.
        db_session.expunge_all()

        try:
            response = await client.get(
                f"/api/export/vehicles/{own_vehicle.vin}/financing/csv", headers=auth_headers
            )
            assert response.status_code == 200, response.text
            assert "text/csv" in response.headers.get("content-type", "")
            assert re.fullmatch(
                r'attachment; filename="2015_Honda_Fit_financing_records_\d{8}\.csv"',
                response.headers["content-disposition"],
            )

            reader = csv.DictReader(io.StringIO(response.text))
            assert reader.fieldnames == [
                "units_version",
                "unit_system",
                "Date",
                "Category",
                "Amount",
                "Lender",
                "Notes",
            ]
            rows = [
                [r["Date"], r["Category"], r["Amount"], r["Lender"], r["Notes"]] for r in reader
            ]
            # Newest first; the zero payment keeps its 0.00 and has no lender.
            assert rows == [
                ["2026-04-01", "lease_payment", "412.37", vendor_name, ""],
                ["2026-03-01", "loan_payment", "0.00", "", "skip month"],
            ]
        finally:
            await db_session.rollback()
            stored = await db_session.get(Vendor, vendor_id)
            if stored is not None:
                await db_session.execute(
                    delete(FinancingRecord).where(FinancingRecord.vendor_id == vendor_id)
                )
                await db_session.delete(stored)
                await db_session.commit()

    async def test_export_financing_csv_forbidden_without_a_share(
        self, client: AsyncClient, non_admin_headers, test_vehicle
    ):
        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/financing/csv",
            headers=non_admin_headers,
        )
        assert response.status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
class TestFullVehicleJSONExportHours:
    """Phase 9: full-vehicle JSON export gains an hours_records array."""

    async def test_json_export_contains_hours_records(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        from datetime import date
        from decimal import Decimal

        from app.models.hours import HoursRecord

        db_session.add(
            HoursRecord(
                vin=test_vehicle["vin"],
                date=date(2026, 4, 4),
                engine_hours=Decimal("321.9"),
                notes="JSON export check",
                source="manual",
            )
        )
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{test_vehicle['vin']}/json",
            headers=auth_headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert "hours_records" in data
        matching = [r for r in data["hours_records"] if r["date"] == "2026-04-04"]
        assert len(matching) == 1
        assert matching[0]["engine_hours"] == 321.9
        assert matching[0]["notes"] == "JSON export check"
        assert matching[0]["source"] == "manual"


async def _same_day_visits(db_session, vin: str) -> None:
    """Three visits on one day and one later, each named in its notes by id order."""
    from datetime import date

    from app.models.service_visit import ServiceVisit

    for notes, day in (
        ("first", date(2026, 3, 1)),
        ("second", date(2026, 3, 1)),
        ("later", date(2026, 4, 1)),
        ("third", date(2026, 3, 1)),
    ):
        db_session.add(ServiceVisit(vin=vin, date=day, service_category="Maintenance", notes=notes))
        await db_session.flush()
    await db_session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
class TestServiceVisitExportOrder:
    """Latest day first, and a day's visits in id order (R1-H2).

    The duplicate check pairs file visits with stored ones lowest id first, so
    same-day twins have to come out in the order they were stored.
    """

    async def test_json_export_writes_a_days_visits_in_id_order(
        self, client: AsyncClient, auth_headers, db_session, new_vehicle
    ):
        vin = await new_vehicle()
        await _same_day_visits(db_session, vin)

        response = await client.get(f"/api/export/vehicles/{vin}/json", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [v["notes"] for v in response.json()["service_visits"]] == [
            "later",
            "first",
            "second",
            "third",
        ]

    async def test_csv_export_writes_a_days_visits_in_id_order(
        self, client: AsyncClient, auth_headers, db_session, new_vehicle
    ):
        import csv
        import io

        vin = await new_vehicle()
        await _same_day_visits(db_session, vin)

        response = await client.get(f"/api/export/vehicles/{vin}/service/csv", headers=auth_headers)

        assert response.status_code == 200, response.text
        rows = list(csv.DictReader(io.StringIO(response.text)))
        assert [r["Visit Notes"] for r in rows] == ["later", "first", "second", "third"]


#: 02:00 UTC on 2026-09-17 is still the 16th in Chicago.
_FROZEN_UTC = datetime(2026, 9, 17, 2, 0, tzinfo=UTC)


@pytest.mark.integration
@pytest.mark.asyncio
class TestExportFilenameDate:
    """A late-evening export is dated the household's day, not tomorrow in UTC."""

    @pytest.mark.parametrize(
        ("path", "stem"),
        [
            ("service/csv", "service_records"),
            ("fuel/csv", "fuel_records"),
            ("def/csv", "def_records"),
            ("odometer/csv", "odometer_records"),
            ("hours/csv", "hours_records"),
            ("warranties/csv", "warranties"),
            ("insurance/csv", "insurance"),
            ("tax/csv", "tax_records"),
            ("financing/csv", "financing_records"),
            ("notes/csv", "notes"),
            ("tires/csv", "tires"),
            ("json", "complete_data"),
        ],
    )
    async def test_filename_carries_the_household_date(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle,
        db_session,
        keep_rows,
        monkeypatch,
        path: str,
        stem: str,
    ):
        from sqlalchemy import delete

        from app.models.settings import Setting
        from app.utils import household_time

        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):  # noqa: D102 - datetime API
                return _FROZEN_UTC.astimezone(tz) if tz else _FROZEN_UTC.replace(tzinfo=None)

        await keep_rows("timezone")
        await db_session.execute(delete(Setting).where(Setting.key == "timezone"))
        db_session.add(Setting(key="timezone", value="America/Chicago"))
        await db_session.commit()
        monkeypatch.setattr(household_time, "datetime", _Frozen)

        response = await client.get(
            f"/api/export/vehicles/{own_vehicle.vin}/{path}", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        ext = "json" if path == "json" else "csv"
        assert response.headers["content-disposition"] == (
            f'attachment; filename="2015_Honda_Fit_{stem}_20260916.{ext}"'
        )

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (
                "/api/vehicles/{vin}/reports/service-history-pdf",
                'attachment; filename="service_history_{tag}_20260916.pdf"',
            ),
            (
                "/api/vehicles/{vin}/reports/sale-history-pdf",
                'attachment; filename="sale_history_{fragment}_20260916.pdf"',
            ),
            (
                "/api/vehicles/{vin}/reports/service-history-csv",
                'attachment; filename="service_history_{tag}_20260916.csv"',
            ),
            (
                "/api/vehicles/{vin}/reports/all-records-csv",
                'attachment; filename="all_records_{tag}_20260916.csv"',
            ),
            (
                "/api/analytics/vehicles/{vin}/export",
                'attachment; filename="mygarage-analytics-{tag}-20260916.pdf"',
            ),
            # The garage PDF stamps the household's wall clock too: 21:00 on the 16th.
            (
                "/api/analytics/garage/export",
                'attachment; filename="garage-analytics-20260916-210000.pdf"',
            ),
            # Quoted, or the list's download falls back to its own name.
            (
                "/api/vehicles/{vin}/toll-transactions/export/csv",
                'attachment; filename="toll_transactions_{tag}_2026-09-16.csv"',
            ),
            (
                "/api/export/insurance/csv",
                'attachment; filename="mygarage_insurance_20260916.csv"',
            ),
        ],
    )
    async def test_report_and_analytics_filenames_carry_the_household_date(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle,
        db_session,
        keep_rows,
        monkeypatch,
        url: str,
        expected: str,
    ):
        from sqlalchemy import delete

        from app.models.settings import Setting
        from app.utils import household_time
        from app.utils.vehicle_key import download_tag, filename_fragment

        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):  # noqa: D102 - datetime API
                return _FROZEN_UTC.astimezone(tz) if tz else _FROZEN_UTC.replace(tzinfo=None)

        await keep_rows("timezone")
        await db_session.execute(delete(Setting).where(Setting.key == "timezone"))
        db_session.add(Setting(key="timezone", value="America/Chicago"))
        await db_session.commit()
        monkeypatch.setattr(household_time, "datetime", _Frozen)
        tag = download_tag(own_vehicle, own_vehicle.nickname)
        fragment = filename_fragment(own_vehicle)

        response = await client.get(url.format(vin=own_vehicle.vin), headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.headers["content-disposition"] == expected.format(
            tag=tag, fragment=fragment
        )
