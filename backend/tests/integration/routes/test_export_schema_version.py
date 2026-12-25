"""Pins the #152 Task 1 split of the shared export schema-version constant.

Before this task, `EXPORT_SCHEMA_VERSION = "5"` was written into both the CSV
`units_version` cell (every data row, `generate_csv_stream`) and the JSON
backup's top-level `"export_version"` field. Bumping it for the CSV surface
(unit-preference-aware headers land in later tasks of this phase) would have
silently moved the JSON backup contract too, since both endpoints read one
name. This module proves the fix: `CSV_SCHEMA_VERSION` and
`JSON_SCHEMA_VERSION` are independent, `EXPORT_SCHEMA_VERSION` is gone,
(current literals: CSV "10" / JSON "11" since migration 178's tank ethanol %;
CSV "9" / JSON "10" were migration 171's plug-in fill-up labels;
CSV "8" / JSON "9" were batch 3a's whole service visits,
which also carry the #211 EN 16942 fuel grade and insurance no-claims class;
CSV "7" / JSON "6" were the #164 octane / diesel grade columns)
and the five dimensionless CSV pairs (hours, warranties, insurance, tax,
notes -- the ones that call `generate_csv_stream` directly rather than going
through `build_csv`) change ONLY in the version cell.

Every expected value below is a hand-written literal, never read back from
`app.routes.export.CSV_SCHEMA_VERSION` / `JSON_SCHEMA_VERSION`: both sides of
an assertion tracing to one definition would prove nothing (this project's
most common test defect, per the phase brief).

Each test uses a dedicated VIN rather than the shared `test_vehicle` /
`test_vehicle_with_records` fixtures, so a record from an unrelated test
sharing the fixed session VIN can't leak into a single-row assertion (see
`TestFuelCSVExportEngineHours` in test_export.py for the precedent).
"""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.vehicle import Vehicle
from tests._policy_scope import PolicyScope

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


#: VINs `_make_vehicle` made in the running test, deleted after it.
_made_vins: list[str] = []
policies = PolicyScope()


@pytest_asyncio.fixture(autouse=True)
async def _drop_what_each_test_made(db_session: AsyncSession) -> AsyncIterator[None]:
    """Each vehicle goes after its test, with every row on it (FK cascade), and so
    does any policy the test made: a policy is a household row and would
    outlive its vehicle."""
    await policies.start(db_session)
    yield
    await db_session.rollback()
    await policies.drop(db_session)
    if _made_vins:
        await db_session.execute(delete(Vehicle).where(Vehicle.vin.in_(_made_vins)))
    await db_session.commit()
    _made_vins.clear()


async def _make_vehicle(db_session, test_user, vin: str, model: str) -> None:
    _made_vins.append(vin)
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=test_user["id"],
            nickname=f"Schema Version {model}",
            vehicle_type="Car",
            year=2024,
            make="Test",
            model=model,
        )
    )
    await db_session.commit()


class TestDimensionlessCSVPairsVersionCellOnly:
    """The five `generate_csv_stream`-direct pairs: only the version cell moves.

    Each test seeds exactly one row with every exportable field populated,
    then asserts the full header set AND every data cell by hand-written
    literal, plus `units_version == "10"`. If the constant split had touched
    anything besides that one cell, one of the non-version assertions would
    fail.
    """

    async def test_hours_csv_unchanged_except_version_cell(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.hours import HoursRecord

        vin = "SCHVERHOURS000001"
        await _make_vehicle(db_session, test_user, vin, "HoursSchemaVer")
        db_session.add(
            HoursRecord(
                vin=vin,
                date=date(2026, 5, 1),
                engine_hours=Decimal("42.0"),
                notes="v6 pin",
                source="manual",
            )
        )
        await db_session.commit()

        response = await client.get(f"/api/export/vehicles/{vin}/hours/csv", headers=auth_headers)
        assert response.status_code == 200, response.text

        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert reader.fieldnames is not None
        assert set(reader.fieldnames) == {
            "units_version",
            "unit_system",
            "Date",
            "Engine Hours",
            "Notes",
            "Source",
        }
        assert len(rows) == 1
        row = rows[0]
        assert row["units_version"] == "10"
        assert row["unit_system"] == "metric"
        assert row["Date"] == "2026-05-01"
        assert row["Engine Hours"] == "42.0"
        assert row["Notes"] == "v6 pin"
        assert row["Source"] == "manual"

    async def test_tax_csv_unchanged_except_version_cell(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.tax import TaxRecord

        vin = "SCHVERTAX0000001"
        await _make_vehicle(db_session, test_user, vin, "TaxSchemaVer")
        db_session.add(
            TaxRecord(
                vin=vin,
                date=date(2026, 5, 2),
                tax_type="registration",
                amount=Decimal("120.50"),
                renewal_date=date(2027, 5, 2),
                notes="Annual renewal",
            )
        )
        await db_session.commit()

        response = await client.get(f"/api/export/vehicles/{vin}/tax/csv", headers=auth_headers)
        assert response.status_code == 200, response.text

        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert reader.fieldnames is not None
        assert set(reader.fieldnames) == {
            "units_version",
            "unit_system",
            "Date",
            "Type",
            "Amount",
            "Renewal Date",
            "Notes",
        }
        assert len(rows) == 1
        row = rows[0]
        assert row["units_version"] == "10"
        assert row["unit_system"] == "metric"
        assert row["Date"] == "2026-05-02"
        assert row["Type"] == "registration"
        assert row["Amount"] == "120.50"
        assert row["Renewal Date"] == "2027-05-02"
        assert row["Notes"] == "Annual renewal"

    async def test_notes_csv_unchanged_except_version_cell(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.note import Note

        vin = "SCHVERNOTES000001"
        await _make_vehicle(db_session, test_user, vin, "NotesSchemaVer")
        db_session.add(
            Note(
                vin=vin,
                date=date(2026, 5, 3),
                title="Reminder",
                content="Check tire pressure",
            )
        )
        await db_session.commit()

        response = await client.get(f"/api/export/vehicles/{vin}/notes/csv", headers=auth_headers)
        assert response.status_code == 200, response.text

        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert reader.fieldnames is not None
        assert set(reader.fieldnames) == {
            "units_version",
            "unit_system",
            "Date",
            "Title",
            "Content",
        }
        assert len(rows) == 1
        row = rows[0]
        assert row["units_version"] == "10"
        assert row["unit_system"] == "metric"
        assert row["Date"] == "2026-05-03"
        assert row["Title"] == "Reminder"
        assert row["Content"] == "Check tire pressure"


class TestWarrantyInsuranceCSVSchemaVersion:
    """The other two dimensionless pairs, pinned by a real row.

    These two tests were originally written inverted, as
    `TestWarrantyInsuranceCSVPreExistingBug`, asserting
    `pytest.raises(AttributeError, match="coverage")` and `match="premium"`.
    They passed **because** the export was broken: `export_warranties_csv` read
    `record.coverage` / `cost` / `deductible` / `max_claims` / `terms` and
    `export_insurance_csv` read `record.premium`, none of which exist on their
    models, so any seeded row 500'd before a single CSV cell was written.

    That was the honest thing to do at the time -- the fix was a data-model
    question, out of scope for a task that only split a constant, and recording
    it as an executable assertion beat filing an issue. v3.3.0 fixes the
    exports, so the assertions are inverted here rather than deleted: this is a
    deliberate inversion, not someone removing failing tests.

    See also `test_warranty_insurance_tax_csv.py`, which covers the round trip
    and the tax importer that this pair never reached.
    """

    async def test_warranty_csv_emits_the_schema_version(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.warranty import WarrantyRecord

        vin = "SCHVERWARR0000001"
        await _make_vehicle(db_session, test_user, vin, "WarrantySchemaVer")
        db_session.add(
            WarrantyRecord(
                vin=vin,
                warranty_type="Manufacturer",
                provider="Acme",
                start_date=date(2026, 1, 1),
            )
        )
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{vin}/warranties/csv", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        rows = list(csv.DictReader(io.StringIO(response.text)))
        assert rows[0]["units_version"] == "10"

    async def test_insurance_csv_emits_the_schema_version(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.insurance import InsurancePolicy, InsurancePolicyVehicle

        vin = "SCHVERINS00000001"
        await _make_vehicle(db_session, test_user, vin, "InsuranceSchemaVer")
        policy = InsurancePolicy(
            provider="Acme",
            policy_number="P123",
            start_date=date(2026, 1, 1),
            end_date=date(2027, 1, 1),
        )
        policy.vehicle_links.append(InsurancePolicyVehicle(vin=vin, policy_type="Liability"))
        db_session.add(policy)
        await db_session.commit()

        response = await client.get(
            f"/api/export/vehicles/{vin}/insurance/csv", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        rows = list(csv.DictReader(io.StringIO(response.text)))
        assert rows[0]["units_version"] == "10"


class TestCSVSchemaVersionAlsoAppliesToUnitBearingPairs:
    """`build_csv` (the four unit-bearing pairs) delegates to the same
    `generate_csv_stream`, so it must also emit "10". This is not one of the
    five dimensionless pairs from the phase brief, and no per-column pin is
    asserted here (that belongs to the later task that adds unit tokens to
    these headers) -- just confirmation the version split reaches this path
    too.
    """

    async def test_fuel_csv_emits_the_csv_schema_version(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.fuel import FuelRecord

        vin = "SCHVERFUEL0000001"
        await _make_vehicle(db_session, test_user, vin, "FuelSchemaVer")
        db_session.add(
            FuelRecord(
                vin=vin,
                date=date(2026, 5, 4),
                odometer_km=Decimal("1000.00"),
                liters=Decimal("40.0"),
                cost=Decimal("60.00"),
                is_full_tank=True,
            )
        )
        await db_session.commit()

        # `?units=metric` is explicit: from phase 2b task 3 an omitted
        # parameter exports in the CALLER's own units, and conftest's
        # `test_user` is an imperial-preset account. This test is about the
        # version cell, so it pins the unit system rather than inheriting it.
        response = await client.get(
            f"/api/export/vehicles/{vin}/fuel/csv?units=metric", headers=auth_headers
        )
        assert response.status_code == 200, response.text

        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
        assert len(rows) == 1
        row = rows[0]
        assert row["units_version"] == "10"
        assert row["unit_system"] == "metric"


class TestJSONExportVersionUnchanged:
    """The JSON backup's `export_version` is the current JSON literal ("11" since
    migration 178's tank ethanol %; "10" was migration 171's plug-in fill-up
    labels; "9" since
    every section is complete, fuel records carry the EN 16942 `fuel_grade` and
    insurance rows the `no_claims_class`, #211; "8" was insurance entries
    carrying `coverages`, "7" the household `insurance_policies` list, "6" the
    #164 fuel-grade keys).

    Proves JSON_SCHEMA_VERSION did not silently move alongside CSV_SCHEMA_VERSION.
    """

    async def test_json_export_emits_the_json_schema_version(
        self, client: AsyncClient, auth_headers, test_user, db_session
    ):
        from app.models.hours import HoursRecord

        vin = "SCHVERJSON0000001"
        await _make_vehicle(db_session, test_user, vin, "JsonSchemaVer")
        db_session.add(
            HoursRecord(
                vin=vin,
                date=date(2026, 5, 5),
                engine_hours=Decimal("99.9"),
                notes="JSON pin",
                source="manual",
            )
        )
        await db_session.commit()

        response = await client.get(f"/api/export/vehicles/{vin}/json", headers=auth_headers)
        assert response.status_code == 200, response.text

        data = response.json()
        assert data["export_version"] == "11"
        assert data["units"] == "metric"
        matching = [r for r in data["hours_records"] if r["date"] == "2026-05-05"]
        assert len(matching) == 1
        assert matching[0]["engine_hours"] == 99.9
        assert matching[0]["notes"] == "JSON pin"
