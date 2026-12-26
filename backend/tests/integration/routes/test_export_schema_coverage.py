"""Schema↔serializer coverage tests for CSV export endpoints.

What this catches
-----------------
The rc1 CSV export shipped missing every column added by migration 054
(filled_at, station_*, driver_*, payment_method, trip_type,
outside_temp_c, obc_*). The existing fuel CSV test passed because it
only verified the response was 200 and content-type was CSV — it
didn't check WHICH columns came back, and the round-trip tests
asserted the same stale column list the exporter produces (so adding
a model column without updating the exporter was structurally
invisible to the test suite).

This module asserts the contract:

    every public column on a model with an exporter MUST be present
    in the exported CSV header set, OR explicitly excluded by name.

If a column is added to the model and the exporter is not updated,
the test fails. If a column is removed from the model, the test
fails (forces explicit decision via EXCLUDE list).

Adding new exported models
--------------------------
Append an entry to ``EXPORT_COVERAGE_SPECS`` with:
- the SQLAlchemy model
- the export URL pattern (uses ``{vin}`` placeholder)
- a ``header_to_attr`` dict mapping CSV column header → model attr
- an ``exclude`` set listing columns intentionally not exported
  (PKs, FK ids that are implied, internal timestamps, relationships)

Tests against rc1 baseline (FuelRecord) are expected to FAIL until
Phase 2.3 expands the exporter. That failure is the point: it proves
the test fires when coverage is incomplete.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import inspect

from app.models.def_record import DEFRecord
from app.models.financing import FinancingRecord
from app.models.fuel import FuelRecord, FuelRecordLine
from app.models.hours import HoursRecord
from app.models.note import Note
from app.models.odometer import OdometerRecord
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.tax import TaxRecord
from app.models.tire import Tire
from app.models.warranty import WarrantyRecord


@dataclass
class ExportCoverageSpec:
    name: str
    model: type[Any]
    url_pattern: str
    header_to_attr: dict[str, str]
    exclude: set[str] = field(default_factory=set)
    #: Headers the file carries for another spec's model, or for the file itself.
    shared_headers: set[str] = field(default_factory=set)


# Header → model attribute mapping for each model with a CSV exporter.
# Keep this in sync with the actual headers list in app/routes/export.py.
#
# These are the schema v6 METRIC spellings, which is why the request below
# passes `?units=metric` explicitly. From #152 phase 2b task 3 a unit-bearing
# header names its own unit with a phase-1 vocabulary token, so the same
# column is `Volume (L)` here and `Volume (gal_uk)` for a UK account, and an
# omitted `?units` follows the CALLER's preferences. Column COVERAGE is what
# this module tests, so it pins one unit system and lets
# test_export_csv_v6_units.py own the rest.
# When adding a model column, add the corresponding entry here AND wire
# the column into the exporter's row builder. The test fails if the two
# diverge.
_FUEL_HEADERS: dict[str, str] = {
    "Date": "date",
    "Filled At": "filled_at",
    "Odometer (km)": "odometer_km",
    "Volume (L)": "liters",
    "Propane Volume (L)": "propane_liters",
    "Tank Size (kg)": "tank_size_kg",
    "Tank Quantity": "tank_quantity",
    "kWh": "kwh",
    "Price Per Unit (L)": "price_per_unit",
    "Price Basis": "price_basis",
    "Rebate": "rebate",
    "Total Cost": "cost",
    "Full Tank": "is_full_tank",
    "Missed Fill-up": "missed_fillup",
    "Is Hauling": "is_hauling",
    "Fuel Type Used": "fuel_type_used",
    "Octane": "octane",
    "Octane Scale": "octane_scale",
    "Diesel Grade": "diesel_grade",
    "Fuel Grade": "fuel_grade",
    "Tank Ethanol (%)": "tank_ethanol_pct",
    "Station ID": "station_address_book_id",
    "Station": "station_name_freetext",
    "Driver ID": "driver_user_id",
    "Driver": "driver_name_freetext",
    "Payment Method": "payment_method",
    "Trip Type": "trip_type",
    "Outside Temp (c)": "outside_temp_c",
    "OBC Economy (l_100km)": "obc_l_per_100km",
    "OBC Avg Speed (kmh)": "obc_avg_speed_kmh",
    "OBC Trip Duration (s)": "obc_trip_duration_s",
    "Engine Hours": "engine_hours",
    "SOC Start (%)": "soc_start_pct",
    "SOC End (%)": "soc_end_pct",
    "Charge Level": "charge_level",
    "Charge Location": "charge_location",
    "Battery SOH (%)": "battery_soh_pct",
    "Notes": "notes",
}
# A fill-up's fuels (#344): three groups on the fill-up's own row, so the fuel
# spec and the line spec each name the other's headers as shared.
_FUEL_LINE_HEADERS: dict[str, str] = {
    "Fuel 1 Type": "fuel_type",
    "Fuel 1 Ethanol (%)": "ethanol_pct",
    "Fuel 1 Volume (L)": "liters",
    "Fuel 1 Price Per Unit (L)": "price_per_unit",
    "Fuel 1 Cost": "cost",
    "Fuel 2 Type": "fuel_type",
    "Fuel 2 Ethanol (%)": "ethanol_pct",
    "Fuel 2 Volume (L)": "liters",
    "Fuel 2 Price Per Unit (L)": "price_per_unit",
    "Fuel 2 Cost": "cost",
    "Fuel 3 Type": "fuel_type",
    "Fuel 3 Ethanol (%)": "ethanol_pct",
    "Fuel 3 Volume (L)": "liters",
    "Fuel 3 Price Per Unit (L)": "price_per_unit",
    "Fuel 3 Cost": "cost",
}
EXPORT_COVERAGE_SPECS: list[ExportCoverageSpec] = [
    ExportCoverageSpec(
        name="fuel",
        model=FuelRecord,
        url_pattern="/api/export/vehicles/{vin}/fuel/csv",
        header_to_attr=_FUEL_HEADERS,
        exclude={
            # Surrogate keys + foreign keys implied by the export URL/scope:
            "id",
            "vin",
            # Internal bookkeeping not meaningful in user-facing exports:
            "created_at",
        },
        shared_headers=set(_FUEL_LINE_HEADERS),
    ),
    ExportCoverageSpec(
        name="fuel_record_line",
        model=FuelRecordLine,
        url_pattern="/api/export/vehicles/{vin}/fuel/csv",
        header_to_attr=_FUEL_LINE_HEADERS,
        exclude={
            "id",
            # The row it sits on is its fill-up, and its group number is its place.
            "fuel_record_id",
            "position",
        },
        shared_headers=set(_FUEL_HEADERS),
    ),
    # Service is one row per line item (J6): the visit's columns repeat on each of
    # its rows, so each model's spec names the other's headers as shared.
    ExportCoverageSpec(
        name="service_visit",
        model=ServiceVisit,
        url_pattern="/api/export/vehicles/{vin}/service/csv",
        header_to_attr={
            "Date": "date",
            "Category": "service_category",
            "Odometer (km)": "odometer_km",
            "Engine Hours": "engine_hours",
            "Vendor": "vendor_id",
            "Tax": "tax_amount",
            "Shop Supplies": "shop_supplies",
            "Misc Fees": "misc_fees",
            "Insurance Claim": "insurance_claim_number",
            "Invoice #": "invoice_number",
            "PO #": "po_number",
            "WO #": "work_order_number",
            "Visit Notes": "notes",
        },
        exclude={
            "id",
            "vin",
            # Recomputed from the items and fees on import.
            "total_cost",
            "created_at",
            "updated_at",
        },
        shared_headers={"Visit", "Description", "Cost", "Item Notes"},
    ),
    ExportCoverageSpec(
        name="service_line_item",
        model=ServiceLineItem,
        url_pattern="/api/export/vehicles/{vin}/service/csv",
        header_to_attr={"Description": "description", "Cost": "cost", "Item Notes": "notes"},
        exclude={
            "id",
            # The row's Visit number groups it.
            "visit_id",
            # JSON only: the CSV keeps J6's columns.
            "category",
            "maintenance_type",
            "is_inspection",
            "inspection_result",
            "inspection_severity",
            "triggered_by_inspection_id",
            # Links live in the JSON backup (D15).
            "is_recall",
            "recall_id",
            "is_warranty",
            "warranty_id",
            "created_at",
        },
        shared_headers={
            "Visit",
            "Date",
            "Category",
            "Odometer (km)",
            "Engine Hours",
            "Vendor",
            "Tax",
            "Shop Supplies",
            "Misc Fees",
            "Insurance Claim",
            "Invoice #",
            "PO #",
            "WO #",
            "Visit Notes",
        },
    ),
    ExportCoverageSpec(
        name="def",
        model=DEFRecord,
        url_pattern="/api/export/vehicles/{vin}/def/csv",
        header_to_attr={
            "Date": "date",
            "Odometer (km)": "odometer_km",
            "Volume (L)": "liters",
            "Price Per Unit (L)": "price_per_unit",
            "Total Cost": "cost",
            "Fill Level": "fill_level",
            "Source": "source",
            "Brand": "brand",
            "Notes": "notes",
        },
        exclude={
            "id",
            "vin",
            "created_at",
            # JSON only (the DEF CSV is unchanged this batch).
            "entry_type",
            # A fuel row on this instance.
            "origin_fuel_record_id",
        },
    ),
    ExportCoverageSpec(
        name="odometer",
        model=OdometerRecord,
        url_pattern="/api/export/vehicles/{vin}/odometer/csv",
        header_to_attr={"Date": "date", "Reading (km)": "odometer_km", "Notes": "notes"},
        exclude={
            "id",
            "vin",
            "created_at",
            # A CSV reading always imports as manual, so it has no owner.
            "source",
            "fuel_record_id",
            "service_visit_id",
            "def_record_id",
            "tire_id",
            "tire_mount_period_id",
            "tire_set_id",
        },
    ),
    ExportCoverageSpec(
        name="hours",
        model=HoursRecord,
        url_pattern="/api/export/vehicles/{vin}/hours/csv",
        header_to_attr={
            "Date": "date",
            "Engine Hours": "engine_hours",
            "Notes": "notes",
            "Source": "source",
        },
        exclude={
            "id",
            "vin",
            "created_at",
            "fuel_record_id",
            "service_visit_id",
            "tire_id",
            "tire_mount_period_id",
            "tire_set_id",
        },
    ),
    ExportCoverageSpec(
        name="warranty",
        model=WarrantyRecord,
        url_pattern="/api/export/vehicles/{vin}/warranties/csv",
        header_to_attr={
            "Provider": "provider",
            "Type": "warranty_type",
            "Policy Number": "policy_number",
            "Coverage Details": "coverage_details",
            "Start Date": "start_date",
            "End Date": "end_date",
            "Mileage Limit (km)": "mileage_limit_km",
            "Notes": "notes",
        },
        # Notification marker.
        exclude={"id", "vin", "created_at", "last_notified_at"},
    ),
    ExportCoverageSpec(
        name="tax",
        model=TaxRecord,
        url_pattern="/api/export/vehicles/{vin}/tax/csv",
        header_to_attr={
            "Date": "date",
            "Type": "tax_type",
            "Amount": "amount",
            "Renewal Date": "renewal_date",
            "Notes": "notes",
        },
        exclude={"id", "vin", "created_at"},
    ),
    ExportCoverageSpec(
        name="financing",
        model=FinancingRecord,
        url_pattern="/api/export/vehicles/{vin}/financing/csv",
        header_to_attr={
            "Date": "date",
            "Category": "category",
            "Amount": "amount",
            # Written as the lender's name, not the id.
            "Lender": "vendor_id",
            "Notes": "notes",
        },
        exclude={"id", "vin", "created_at", "updated_at"},
    ),
    ExportCoverageSpec(
        name="tires",
        model=Tire,
        url_pattern="/api/export/vehicles/{vin}/tires/csv",
        header_to_attr={
            "Brand": "brand",
            "Model": "model_name",
            "Size": "size",
            "DOT": "dot_code",
            # Written as the set's name, not the id.
            "Set": "set_id",
            "Position": "position",
            "Storage Location": "storage_location",
            "Tread Depth (mm)": "tread_depth_mm",
            "Min Tread (mm)": "min_tread_mm",
            "Pressure (kpa)": "pressure_kpa",
            "Retired On": "retired_on",
            "Notes": "notes",
        },
        exclude={"id", "vin", "created_at", "updated_at"},
        # Derived from position and retired_on.
        shared_headers={"Status"},
    ),
    ExportCoverageSpec(
        name="notes",
        model=Note,
        url_pattern="/api/export/vehicles/{vin}/notes/csv",
        header_to_attr={"Date": "date", "Title": "title", "Content": "content"},
        exclude={"id", "vin", "created_at", "updated_at"},
    ),
]


def _model_column_names(model: type[Any]) -> set[str]:
    """All column names on a SQLAlchemy model (excluding relationships)."""
    return {col.key for col in inspect(model).columns}


# Format markers generate_csv_stream() prepends to every export. They describe
# the file, not the model, so they are stripped before comparing to model attrs.
_MARKER_COLUMNS = ("units_version", "unit_system")


def _csv_headers(body: str) -> list[str]:
    reader = csv.reader(io.StringIO(body))
    full_header = next(reader)
    index = 0
    while index < len(full_header) and full_header[index] in _MARKER_COLUMNS:
        index += 1
    return full_header[index:]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("spec", EXPORT_COVERAGE_SPECS, ids=lambda s: s.name)
async def test_export_covers_all_model_columns(
    spec: ExportCoverageSpec,
    client: AsyncClient,
    auth_headers: dict[str, str],
    test_vehicle_with_records: dict[str, Any],
):
    """Every public model column must be either exported or explicitly
    excluded. Diverge in either direction and this fails."""
    # 0. A column can't be both mapped and excluded. A stale exclude would
    # keep covering it after the header goes away.
    both = spec.exclude & set(spec.header_to_attr.values())
    assert not both, (
        f"{spec.name}: EXCLUDE lists columns the spec also maps to a header: {sorted(both)}. "
        "Drop them from .exclude."
    )

    vin = test_vehicle_with_records["vin"]
    response = await client.get(
        f"{spec.url_pattern.format(vin=vin)}?units=metric", headers=auth_headers
    )
    assert response.status_code == 200, (
        f"{spec.name} export endpoint returned {response.status_code}"
    )

    exported_headers = set(_csv_headers(response.text))
    spec_headers = set(spec.header_to_attr.keys()) | spec.shared_headers

    # 1. Headers in the CSV must match what the spec claims.
    extra_in_csv = exported_headers - spec_headers
    missing_from_csv = spec_headers - exported_headers
    assert not extra_in_csv, (
        f"{spec.name}: exporter emits headers not declared in spec: {sorted(extra_in_csv)}. "
        "Add to EXPORT_COVERAGE_SPECS.header_to_attr."
    )
    assert not missing_from_csv, (
        f"{spec.name}: spec declares headers the exporter doesn't emit: {sorted(missing_from_csv)}. "
        "Update app/routes/export.py to emit them."
    )

    # 2. Every model column must be reachable: in the spec mapping or excluded.
    model_cols = _model_column_names(spec.model)
    spec_attrs = set(spec.header_to_attr.values())
    uncovered = model_cols - spec_attrs - spec.exclude
    assert not uncovered, (
        f"{spec.name}: model columns not in any exporter header and not in EXCLUDE: "
        f"{sorted(uncovered)}. Either wire them into export.py + add to "
        f"EXPORT_COVERAGE_SPECS.header_to_attr, or add to .exclude with a comment "
        f"explaining why they're intentionally hidden."
    )

    # 3. Every excluded name must actually be a model column (catches typos
    # that would otherwise silently weaken coverage).
    bogus_excludes = spec.exclude - model_cols
    assert not bogus_excludes, (
        f"{spec.name}: EXCLUDE contains names that are not model columns: "
        f"{sorted(bogus_excludes)}. Probably stale after a model rename."
    )
