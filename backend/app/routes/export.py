import csv
import io
import json
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapper, selectinload

from app.config import settings
from app.constants.units import IMPERIAL_PRESET, METRIC_PRESET, UnitSet
from app.database import get_db
from app.models import (
    DEFRecord,
    FinancingRecord,
    FuelRecord,
    FuelRecordLine,
    HoursRecord,
    InsurancePolicy,
    InsurancePolicyVehicle,
    Note,
    OdometerRecord,
    ServiceLineItem,
    ServiceVisit,
    SpotRental,
    TaxRecord,
    TollTag,
    TollTransaction,
    WarrantyRecord,
)
from app.models.address_book import AddressBookEntry
from app.models.brake import BrakeAxle, BrakeJob, BrakeMeasurement
from app.models.maintenance_rule import MaintenanceRule
from app.models.recall import Recall
from app.models.reminder import Reminder
from app.models.supply import Supply, SupplyPurchase, SupplyUsage
from app.models.tire import Tire, TireMountPeriod, TireReading, TireSet
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_dtc import VehicleDTC
from app.schemas.insurance import InsurancePolicyResponse, PolicyVehicleResponse
from app.services import maintenance_service
from app.services.auth import get_vehicle_or_403, require_auth, visible_vehicles_filter
from app.services.fuel_lines import LINES_MAX
from app.services.fuel_service import resolve_station_names
from app.services.insurance_service import InsuranceService
from app.utils.csv_emission import BasisPrice, apply_unit_set, marker_for
from app.utils.csv_safe import sanitize_csv_row
from app.utils.household_time import household_today
from app.utils.insurance_coverages import coverage_text
from app.utils.insurance_shares import effective_shares
from app.utils.render_context import render_context_for_request
from app.utils.vehicle_key import export_basename

router = APIRouter(prefix="/api/export", tags=["export"])

# Initialize rate limiter for export endpoints
limiter = Limiter(key_func=get_remote_address)

# CSV and JSON export schema versions.
#
# Before issue #152 Task 1, CSV and JSON shared one EXPORT_SCHEMA_VERSION
# constant, so this history applies to both surfaces up to v5:
# - v2: legacy imperial.
# - v3: SI-metric canonical (issue #67).
# - v4: v3 + extended fuel-tracking columns (issue #69 / v2.27.0-rc2):
#       Filled At, Fuel Type Used, Station, Driver, Payment Method,
#       Trip Type, Outside Temp, OBC values. Purely additive, v3
#       importers continue to work.
# - v5: drops the fuel "Fuel Type" column, retired with the legacy
#       `fuel_records.fuel_type` DB column (migration 089). "Fuel Type Used"
#       carries the canonical enum. NOT additive, so the version moves; the
#       importer still reads "Fuel Type" from v4-and-older files.
#
# From v5 the two diverge, so the per-column unit headers (#152) could move
# the CSV schema without dragging the JSON backup contract along:
# - CSV "6": every unit-bearing column names its unit in the header, e.g.
#   `Odometer (mi)` or `Volume (gal_uk)` (`app/utils/csv_units.py`), and
#   `unit_system` never says `imperial_uk` again.
# - JSON "5": unchanged. The per-column headers are a CSV thing.
#
# CSV exports prepend a `units_version` column with CSV_SCHEMA_VERSION to
# every row; JSON exports include a top-level `"export_version"` set to
# JSON_SCHEMA_VERSION plus a `"units"` field.
# The importer (`app/routes/import_data.py`) reads the marker and falls back
# to v2 imperial conversion when it's missing (legacy v2 backups).
# - CSV "7" / JSON "6": additive fuel grade columns, #164 — `Octane` and
#   `Diesel Grade` in the fuel CSV, `octane`/`diesel_grade` keys in the JSON
#   fuel records (same additive treatment as the v3→v4 fuel columns).
# - JSON "7": additive `insurance_policies` list (household insurance,
#   migration 107). The CSV shape is unchanged, so its version is too.
# - JSON "8": each insurance entry carries `coverages` (the standard coverage
#   catalogue, migration 108) in place of the `coverage_limits` text box. The
#   CSV keeps its `Coverage Limits` column, now rendered from those rows and
#   read back through the same parser, so its shape and version are unchanged.
# - CSV "8": the service CSV numbers each visit in a `Visit` column, splits
#   `Notes` into `Item Notes` and `Visit Notes`, and adds `Tax`,
#   `Shop Supplies`, `Misc Fees` and `Insurance Claim` (J6). Rows sharing a
#   number import as one visit; an older file groups by date, odometer,
#   vendor and category. The fuel CSV adds Propane Volume, Tank Size, Tank
#   Quantity, kWh and Price Basis, and writes a price that isn't per volume by
#   its basis (B3-3, K9). The other CSVs keep their shape.
# - JSON "9": every section writes every column (R1): `service_visits` with
#   nested `line_items` replaces `service_records`, the fuel, DEF, odometer
#   and hours rows carry the rest of their columns, the vehicle is written
#   whole, and `financing_records`, `tax_records`, `toll_tags`,
#   `toll_transactions`, `warranties` and `spot_rentals` are new. The
#   importer still reads v2 to v8, and a section a file lacks is empty.
#   Batch 3b adds `maintenance_rules` (each rule with its nested
#   `reminders`), `manual_reminders` (every status; `reminders` stays the
#   v2 list), `recalls`, `dtcs`, `tire_sets` and `tires` (each tire with
#   its nested `mount_periods` and `readings`), `brake_axles`, `brake_jobs`,
#   `brake_measurements` and `supplies` (each pinned supply with its nested
#   `purchases`, standalone `usages` and `used_elsewhere`, its uses on
#   another vehicle's visits; a line item carries its own `supply_usages`)
#   to v9 without a bump: a 3a file simply has none.
# - The European additions (#211) ride CSV "8" / JSON "9" without a bump,
#   since they ship in the same release: a `Fuel Grade` column / `fuel_grade`
#   key, the EN 16942 pump label of a fill-up (migration 144), and a
#   `No-Claims Class` column / `no_claims_class` key on a vehicle's insurance
#   row, the bonus-malus coefficient or class it is rated at (migration 149),
#   and an `Octane Scale` column / `octane_scale` key, the RON or AKI scale a
#   fill-up's octane was read on (migration 151). Same additive treatment as
#   the #164 grade columns: an older file imports with NULLs.
# - A visit's invoice, PO and work order numbers (migration 157) ride CSV "8"
#   (`Invoice #`, `PO #`, `WO #` after `Insurance Claim`) and JSON "9" without
#   a bump too. An older file imports them as NULL; they stay out of the
#   import's duplicate key so that file still matches its visits.
# - A line item's `is_recall` and `is_warranty`, and its `recall` and
#   `warranty` (places in the file's lists), plus a recall's `resolved_via`
#   (migration 158) ride JSON "9" without a bump. An older file imports with
#   no links. The CSV doesn't carry them (D15).
# - CSV "9" / JSON "10": same shape. A fill-up's fuel type says what was
#   pumped from here on: up to CSV "8" / JSON "9" the form put the car's own
#   fuel on every new fill-up, so a plug-in's petrol could read electric. An
#   older file's plug-in fill-ups are relabelled on import the way migration
#   171 relabelled the stored ones; a newer file restores as written.
# - CSV "10" / JSON "11": a fill-up's `Tank Ethanol (%)` / `tank_ethanol_pct`,
#   the tank's ethanol share after the fill (migration 178). An older file
#   imports it as NULL; it stays out of both duplicate keys. A fill-up's fuels
#   ride the same versions (migration 179): JSON nests them as `lines` in pump
#   order, and the CSV adds `Fuel 1` to `Fuel 3` groups (`Type`, `Ethanol (%)`,
#   `Volume`, `Price Per Unit`, `Cost`) after `Tank Ethanol (%)`. An older file
#   imports its fill-ups as single fuels.
CSV_SCHEMA_VERSION = "10"
JSON_SCHEMA_VERSION = "11"
EXPORT_UNITS = "metric"


_UNITS_QUERY_DESCRIPTION = (
    "Unit system for the exported values. OMIT this parameter to export in the "
    "caller's own unit preferences (the instance default on an auth_mode=none "
    "instance), which is the only way to receive a mixed set such as kilometres "
    "with UK gallons. Pass `metric` or `imperial` to force that preset instead. "
    "Every unit-bearing column names its unit in the header, e.g. `Odometer (mi)`, "
    "`Volume (gal_uk)`, `Price Per Unit (gal_uk)`."
)


async def resolve_export_units(
    requested: str | None, current_user: User | None, db: AsyncSession, *, vehicle: Vehicle
) -> UnitSet:
    """The unit set one CSV export is written in.

    Precedence: an explicit `?units=metric|imperial` wins outright and
    produces a clean PRESET export, whoever asked for it. Omitting the
    parameter uses the caller's own resolved set, and on an `auth_mode=none`
    instance -- where there is no caller to resolve from -- the instance
    default.

    The parameter has no default, deliberately. While it defaulted to
    `"metric"`, an omitted `?units` and an explicit `?units=metric` were
    indistinguishable here, so an account with mixed preferences could never
    receive its own headers: the frontend sent the binary system it had
    already collapsed that account into, and got a clean preset back.

    `resolve_gallon_flavour` deliberately plays no part any more. The
    instance-wide `imperial_gallon_standard` row used to decide which gallon
    an `?units=imperial` export was written in, which is how a UK instance
    emitted UK gallons under the marker `imperial_uk`. v6 stops emitting that
    marker: the gallon flavour travels in the header token, and it comes from
    the account (or from the explicitly requested preset), never from an
    instance setting.
    """
    if requested == "metric":
        return METRIC_PRESET
    if requested == "imperial":
        return IMPERIAL_PRESET
    # An explicit preset above is a clean preset and ignores the vehicle. The
    # default applies the vehicle's own odometer unit (#172); `vehicle` is
    # required so no export can forget it.
    return (await render_context_for_request(current_user, db, vehicle=vehicle)).units


def generate_csv_stream(
    headers: list[str], rows: list[list[Any]], unit_system: str = EXPORT_UNITS
) -> io.StringIO:
    """Generate CSV content with leading `units_version` + `unit_system` columns.

    `units_version` is the SCHEMA version; `unit_system` says which units the
    values are actually in. They are separate because they change for different
    reasons - conflating them is what let a v4 metric export be re-imported as
    imperial (#128). The importer reads `unit_system` first.
    """
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["units_version", "unit_system", *headers])
    # Neutralise CSV formula-injection in every data cell (header is static).
    writer.writerows([sanitize_csv_row([CSV_SCHEMA_VERSION, unit_system, *row]) for row in rows])
    output.seek(0)
    return output


def build_csv(headers: list[str], rows: list[list[Any]], units: UnitSet) -> io.StringIO:
    """Convert a canonical-metric table into `units` and stream it.

    One resolved `UnitSet` drives both halves of the file, so the values and
    the header tokens can never disagree: `app.utils.csv_emission` renames
    each unit-bearing header to `Base (token)` and converts that column's
    cells in the same pass, and the `unit_system` marker is derived from the
    same set.
    """
    headers, rows = apply_unit_set(headers, rows, units)
    return generate_csv_stream(headers, rows, unit_system=marker_for(units))


def _money_cell(value: Decimal | None) -> str:
    """A money cell: two places, blank only when there's no amount."""
    return f"{value:.2f}" if value is not None else ""


def _fuel_line_cells(lines: Sequence[FuelRecordLine]) -> list[Any]:
    """A fill-up's Fuel 1 to Fuel 3 groups, in pump order, blank past its last fuel (#344).

    Volume and price go out raw for `build_csv` to convert; 0 ethanol is a reading.
    """
    cells: list[Any] = []
    for position in range(LINES_MAX):
        if position < len(lines):
            line = lines[position]
            ethanol = line.ethanol_pct if line.ethanol_pct is not None else ""
            cells += [line.fuel_type, ethanol, line.liters, line.price_per_unit]
            cells.append(_money_cell(line.cost))
        else:
            cells += ["", "", None, None, ""]
    return cells


def _json_value(value: Any) -> Any:
    """A column value for the JSON backup: Decimal as a number, dates as ISO text."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


def _json_quantity(value: Decimal | None) -> str | None:
    """A supply quantity as decimal text. The column holds 25 digits and a float about 16."""
    return format(value, "f") if value is not None else None


def _json_columns(row: Any, exclude: frozenset[str]) -> dict[str, Any]:
    """Every column of `row` but `exclude`, in model order (R1).

    A column added to the model is exported by default; the JSON coverage test
    fails until it is named there as exported or excluded.
    """
    mapper: Mapper[Any] = sa_inspect(type(row))
    return {
        column.key: _json_value(getattr(row, column.key))
        for column in mapper.columns
        if column.key not in exclude
    }


#: Left out of every section: the row's key, its vehicle (the file is the
#: vehicle's) and the bookkeeping timestamps.
_ALWAYS_EXCLUDED = frozenset({"id", "vin", "created_at", "updated_at"})
#: The vendor travels by name; the total is recomputed from the items and fees.
_SERVICE_VISIT_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"vendor_id", "total_cost"}
#: The visit is the parent; the inspection link travels as an index in the visit.
#: recall_id and warranty_id are this database's ids, so they go out as places
#: in the file's recalls and warranties instead.
_LINE_ITEM_JSON_EXCLUDE = frozenset(
    {"id", "visit_id", "triggered_by_inspection_id", "recall_id", "warranty_id", "created_at"}
)
#: Every fuel column travels; the station and driver links go with their names.
_FUEL_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: The fill-up is the parent, and the list's order is the pump order, so a
#: file can't say two different orders (R15).
_FUEL_LINE_JSON_EXCLUDE = frozenset({"id", "fuel_record_id", "position"})
#: The fill-up that wrote a synced DEF row is a fuel row on this instance.
_DEF_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"origin_fuel_record_id"}
#: The record that owned the reading here, an id on this instance only; an
#: imported reading is never owned.
_ODOMETER_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {
    "fuel_record_id",
    "service_visit_id",
    "def_record_id",
    "tire_id",
    "tire_mount_period_id",
    "tire_set_id",
}
#: The same for the record an hours reading was synced from.
_HOURS_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {
    "fuel_record_id",
    "service_visit_id",
    "tire_id",
    "tire_mount_period_id",
    "tire_set_id",
}
#: The owner here (the import targets a vehicle that exists), the photo and
#: sticker files (full backup only, J4), the legacy hours cache (the hours
#: history carries the readings), two notification markers, and the read-only
#: copies of trailer_details, which aren't vehicles columns.
_VEHICLE_JSON_EXCLUDE = frozenset(
    {
        "user_id",
        "main_photo",
        "window_sticker_file_path",
        "window_sticker_uploaded_at",
        "current_hours",
        "last_milestone_notified_km",
        "def_low_notified_at",
        "created_at",
        "updated_at",
        "trailer_axle_count",
        "trailer_brake_type",
    }
)
_NOTE_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: The lender travels by name, like a service visit's vendor.
_FINANCING_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"vendor_id"}
_TAX_JSON_EXCLUDE = _ALWAYS_EXCLUDED
_TOLL_TAG_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: The tag travels as its place in this file's toll_tags.
_TOLL_TRANSACTION_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"toll_tag_id"}
#: Notification marker.
_WARRANTY_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"last_notified_at"}
_SPOT_RENTAL_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: The rental is the parent.
_BILLING_JSON_EXCLUDE = frozenset({"id", "spot_rental_id", "created_at"})
#: Every recall column travels; the resolution and notes are the user's.
_RECALL_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: device_id travels as text: it has no FK and every DTC list reads by vin (K11).
_DTC_JSON_EXCLUDE = _ALWAYS_EXCLUDED
_RULE_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: A reminder keeps its `created_at` (K5).
_REMINDER_JSON_EXCLUDE = frozenset(
    {
        "id",
        "vin",
        "updated_at",
        "rule_id",  # the rule is the parent, or there's none
        "line_item_id",  # line items here; a service anchor imports as a completion (S8)
        "completed_line_item_id",  # as above
        "superseded_by_id",  # another reminder here
        "last_notified_at",  # notification marker
        "tire_id",  # sync-owned reminders don't travel (J1)
        "source",  # as above
        "tread_depth_mm",  # as above
        "tread_threshold_mm",  # as above
    }
)
_TIRE_SET_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: The set travels as its place in this file's tire_sets.
_TIRE_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"set_id"}
#: The tire is the parent.
_MOUNT_PERIOD_JSON_EXCLUDE = frozenset({"id", "tire_id", "created_at"})
#: The tire is the parent. The period link is unused since 140, so it stays home (D2).
_TIRE_READING_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"tire_id", "mount_period_id"}
_BRAKE_AXLE_JSON_EXCLUDE = _ALWAYS_EXCLUDED
_BRAKE_JOB_JSON_EXCLUDE = _ALWAYS_EXCLUDED
#: The job travels as its place in this file's brake_jobs.
_BRAKE_MEASUREMENT_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"brake_job_id"}
#: Pinned to this vehicle by being in the file; who made it is a user here.
_SUPPLY_JSON_EXCLUDE = _ALWAYS_EXCLUDED | {"created_by_user_id"}
#: The supply is the parent; the supplier travels by name, like a vendor.
_SUPPLY_PURCHASE_JSON_EXCLUDE = frozenset({"id", "supply_id", "supplier_id", "created_at"})
#: A standalone usage keeps its `created_at`: it's the only date it has.
_SUPPLY_ADJUSTMENT_JSON_EXCLUDE = frozenset({"id", "supply_id", "service_line_item_id"})
#: The line item is the parent, and its visit dates the usage.
_LINE_ITEM_USAGE_JSON_EXCLUDE = frozenset({"id", "supply_id", "service_line_item_id", "created_at"})
#: What the service CSV exports read off a visit.
_SERVICE_VISIT_EXPORT_LOADS = (
    selectinload(ServiceVisit.line_items),
    selectinload(ServiceVisit.vendor),
)
#: The JSON backup also writes what each line item used, naming the supply.
_SERVICE_VISIT_JSON_LOADS = (
    selectinload(ServiceVisit.line_items)
    .selectinload(ServiceLineItem.supply_usages)
    .selectinload(SupplyUsage.supply),
    selectinload(ServiceVisit.vendor),
)


async def _driver_usernames(db: AsyncSession, records: Sequence[FuelRecord]) -> dict[int, str]:
    """Each linked driver's username by user id, in one query, so a restore can check the link."""
    ids = {r.driver_user_id for r in records if r.driver_user_id}
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.username).where(User.id.in_(ids)))
    return {user_id: username for user_id, username in rows.all()}


def _rule_reminder_json(
    reminder: Reminder,
    rule: MaintenanceRule,
    work: dict[int, tuple[ServiceLineItem, ServiceVisit]],
) -> dict[str, Any]:
    """One of a rule's reminders, a done one as its rule counts it now.

    A completion that wrote or linked a line item counts from that visit as it
    is now, and not at all once the item is retyped away. The link stays home,
    so the visit's date, readings and type go in place of the stale snapshot (K1).
    """
    row = _json_columns(reminder, _REMINDER_JSON_EXCLUDE)
    found = (
        work.get(reminder.completed_line_item_id)
        if reminder.status == "done" and reminder.completed_line_item_id is not None
        else None
    )
    if found is None:
        return row
    item, visit = found
    row["completed_date"] = _json_value(visit.date)
    row["completed_odometer_km"] = _json_value(visit.odometer_km)
    row["completed_hours"] = _json_value(visit.engine_hours)
    # The reminder's own type is checked first, so it wins when it already rules this out.
    ruled_out = maintenance_service.of_another_type(rule, reminder.maintenance_type)
    if not ruled_out and item.maintenance_type is not None:
        row["maintenance_type"] = item.maintenance_type
    return row


def _tire_json(tire: Tire, set_index: dict[int, int]) -> dict[str, Any]:
    """A tire with its periods and readings; its set travels as a place in this file (R6).

    Periods and readings go out by id, so every export of the same rows reads the
    same. The relationship sorts periods by `mounted_on`, which ties (S2).
    """
    periods: list[TireMountPeriod] = sorted(tire.mount_periods, key=lambda p: p.id)
    readings: list[TireReading] = sorted(tire.readings, key=lambda r: r.id)
    return {
        **_json_columns(tire, _TIRE_JSON_EXCLUDE),
        "set_index": set_index.get(tire.set_id) if tire.set_id is not None else None,
        "mount_periods": [_json_columns(p, _MOUNT_PERIOD_JSON_EXCLUDE) for p in periods],
        "readings": [_json_columns(r, _TIRE_READING_JSON_EXCLUDE) for r in readings],
    }


def _line_items_json(
    visit: ServiceVisit,
    supply_index: dict[int, int],
    readable_vins: set[str],
    recall_index: dict[int, int],
    warranty_index: dict[int, int],
) -> list[dict[str, Any]]:
    """A visit's line items; an inspection link is the linked item's index here, and a
    recall or warranty link its place in the file's recalls or warranties."""
    position = {item.id: index for index, item in enumerate(visit.line_items)}
    return [
        {
            **_json_columns(item, _LINE_ITEM_JSON_EXCLUDE),
            # A link outside the visit has no index here, so it drops.
            "triggered_by_inspection": (
                position.get(item.triggered_by_inspection_id)
                if item.triggered_by_inspection_id is not None
                else None
            ),
            "recall": recall_index.get(item.recall_id) if item.recall_id is not None else None,
            "warranty": (
                warranty_index.get(item.warranty_id) if item.warranty_id is not None else None
            ),
            "supply_usages": [
                _line_item_usage_json(u, supply_index, readable_vins)
                for u in sorted(item.supply_usages, key=lambda u: u.id)
            ],
        }
        for item in visit.line_items
    ]


def _line_item_usage_json(
    usage: SupplyUsage, supply_index: dict[int, int], readable_vins: set[str]
) -> dict[str, Any]:
    """What a line item used. A supply in this file goes by its index, any other by its name key.

    One kept for another vehicle you can read also names that vehicle, so a
    shared supply with the same key can't take its use on restore.
    """
    supply = usage.supply
    index = supply_index.get(supply.id)
    if index is not None:
        ref: dict[str, Any] = {"index": index}
    else:
        ref = {
            "name": supply.name,
            "part_number": supply.part_number,
            "unit_type": supply.unit_type,
            "volume_unit": supply.volume_unit,
        }
        if supply.vin is not None and supply.vin in readable_vins:
            ref["vin"] = supply.vin
    return {
        **_json_columns(usage, _LINE_ITEM_USAGE_JSON_EXCLUDE),
        "quantity": _json_quantity(usage.quantity),
        "supply": ref,
    }


def _used_elsewhere_json(usage: SupplyUsage, readable_vins: set[str]) -> dict[str, Any]:
    """A use of this supply on another vehicle's visit, named by that visit, not copied.

    The visit's date goes out as written, so no zone can move it a day.
    """
    line_item = cast(ServiceLineItem, usage.line_item)
    # Can't read that vehicle? Then you get how much was used and nothing about it.
    if line_item.visit.vin not in readable_vins:
        return {"quantity": _json_quantity(usage.quantity)}
    return {
        "vin": line_item.visit.vin,
        "date": line_item.visit.date.isoformat(),
        "description": line_item.description,
        # The item's place in its visit and its cost, so a twin with the same
        # description that day isn't taken for it.
        "item_index": [i.id for i in line_item.visit.line_items].index(line_item.id),
        "item_cost": _json_value(line_item.cost),
        "quantity": _json_quantity(usage.quantity),
        "unit_cost_snapshot": _json_value(usage.unit_cost_snapshot),
        "cost_snapshot": _json_value(usage.cost_snapshot),
        # An estimate settles once an earlier purchase is in, so a restore has
        # to know this price can move (#307).
        "cost_estimated": usage.cost_estimated,
    }


def _supply_json(
    supply: Supply, vin: str, supplier_names: dict[int, str], readable_vins: set[str]
) -> dict[str, Any]:
    """A pinned supply and its whole ledger, each entry once.

    A usage on this vehicle's visit goes under its line item, and a standalone
    one comes along here. One on another vehicle's visit goes in
    `used_elsewhere`, so a restore can find it there instead of counting it twice.
    """
    purchases: list[SupplyPurchase] = sorted(supply.purchases, key=lambda p: p.id)
    usages: list[SupplyUsage] = sorted(supply.usages, key=lambda u: u.id)
    standalone = [
        {
            **_json_columns(usage, _SUPPLY_ADJUSTMENT_JSON_EXCLUDE),
            "quantity": _json_quantity(usage.quantity),
        }
        for usage in usages
        if usage.line_item is None
    ]
    used_elsewhere = [
        _used_elsewhere_json(usage, readable_vins)
        for usage in usages
        if usage.line_item is not None and usage.line_item.visit.vin != vin
    ]
    return {
        **_json_columns(supply, _SUPPLY_JSON_EXCLUDE),
        "purchases": [
            {
                **_json_columns(p, _SUPPLY_PURCHASE_JSON_EXCLUDE),
                "quantity": _json_quantity(p.quantity),
                "supplier_name": supplier_names.get(p.supplier_id)
                if p.supplier_id is not None
                else None,
            }
            for p in purchases
        ],
        "usages": standalone,
        "used_elsewhere": used_elsewhere,
    }


@router.get("/vehicles/{vin}/service/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_service_records_csv(
    request: Request,
    vin: str,
    units: str | None = Query(
        None,
        pattern="^(metric|imperial)$",
        description=_UNITS_QUERY_DESCRIPTION,
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export service records as CSV (from ServiceVisit model)."""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Every service visit with its line items and vendor. The rows carry each
    # item's own cost and the visit's fees, not the supply-inclusive total, so
    # supply usages aren't loaded.
    result = await db.execute(
        select(ServiceVisit)
        .where(ServiceVisit.vin == vin)
        .options(*_SERVICE_VISIT_EXPORT_LOADS)
        # A day's visits in id order, so same-day twins pair up with the
        # stored ones on a re-import (R1-H2).
        .order_by(ServiceVisit.date.desc(), ServiceVisit.id)
    )
    visits = result.scalars().all()

    # One row per line item, numbered by visit (J6): rows sharing a `Visit`
    # number import as one visit. A visit with no items is one row with the
    # item's cells blank.
    headers = [
        "Visit",
        "Date",
        "Category",
        "Description",
        "Odometer (km)",
        "Engine Hours",
        "Cost",
        "Vendor",
        "Item Notes",
        "Tax",
        "Shop Supplies",
        "Misc Fees",
        "Insurance Claim",
        "Invoice #",
        "PO #",
        "WO #",
        "Visit Notes",
    ]

    rows: list[list[Any]] = []
    for number, visit in enumerate(visits, start=1):
        vendor_name = visit.vendor.name if visit.vendor else ""
        # engine_hours: hour-metered vehicles (ATVs, side-by-sides, equipment).
        # Dimensionless — no unit conversion. `is not None` (not `or ""`) so a
        # genuine 0.0 reading isn't dropped, matching fuel's outside_temp_c/
        # obc_l_per_100km convention.
        engine_hours = f"{visit.engine_hours:.1f}" if visit.engine_hours is not None else ""
        # Description, Cost and Item Notes; blank on a visit with no items.
        item_cells = [
            [item.description, _money_cell(item.cost), item.notes or ""]
            for item in visit.line_items
        ] or [["", "", ""]]
        for description, cost, item_notes in item_cells:
            rows.append(
                [
                    str(number),
                    visit.date.isoformat(),
                    visit.service_category or "",
                    description,
                    visit.odometer_km,  # canonical Decimal or None; build_csv converts it
                    engine_hours,
                    cost,
                    vendor_name,
                    item_notes,
                    _money_cell(visit.tax_amount),
                    _money_cell(visit.shop_supplies),
                    _money_cell(visit.misc_fees),
                    visit.insurance_claim_number or "",
                    visit.invoice_number or "",
                    visit.po_number or "",
                    visit.work_order_number or "",
                    visit.notes or "",
                ]
            )

    output = build_csv(
        headers, rows, await resolve_export_units(units, current_user, db, vehicle=vehicle)
    )

    # Generate filename
    filename = (
        f"{export_basename(vehicle)}_service_records_{household_today().strftime('%Y%m%d')}.csv"
    )

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/fuel/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_fuel_records_csv(
    request: Request,
    vin: str,
    units: str | None = Query(
        None,
        pattern="^(metric|imperial)$",
        description=_UNITS_QUERY_DESCRIPTION,
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export fuel records as CSV"""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Same-day fill-ups in id order: the import numbers them as it reads them, and the
    # economy walk orders a stop by id, so a reversed pair moves the stop's figures.
    result = await db.execute(
        select(FuelRecord)
        .where(FuelRecord.vin == vin)
        .options(selectinload(FuelRecord.lines))
        .order_by(FuelRecord.date.desc(), FuelRecord.id)
    )
    records = result.scalars().all()
    # "Station" showed only freetext, so it came out blank for every station
    # picked from the address book — issue #108 in CSV form. "Station ID" still
    # carries the FK, so the round-trip keeps its fidelity.
    station_names = await resolve_station_names(db, list(records))
    # "Driver" carries a linked driver's username the same way (T-5), so a
    # restore can tell whether this instance has that user.
    driver_usernames = await _driver_usernames(db, records)

    # Generate CSV.
    # NOTE: column set extended for v2.27.0-rc2 (#69 issue follow-up).
    # The ``CSV_SCHEMA_VERSION`` bump from "3" to "4" signalled importers
    # that the new columns may be present; "5" says the redundant legacy
    # "Fuel Type" column is gone and "Fuel Type Used" is the fuel type.
    headers = [
        "Date",
        "Filled At",
        "Odometer (km)",
        "Engine Hours",
        "Liters",
        "Propane Volume (L)",
        "Tank Size (kg)",
        "Tank Quantity",
        "kWh",
        "Price Per Liter",
        "Price Basis",
        "Rebate",
        "Total Cost",
        "Full Tank",
        "Missed Fill-up",
        "Is Hauling",
        "Fuel Type Used",
        "Octane",
        "Octane Scale",
        "Diesel Grade",
        "Fuel Grade",
        "Tank Ethanol (%)",
        # A fill-up's fuels (#344), in pump order; a single fuel leaves all three blank.
        "Fuel 1 Type",
        "Fuel 1 Ethanol (%)",
        "Fuel 1 Volume (L)",
        "Fuel 1 Price Per Unit (L)",
        "Fuel 1 Cost",
        "Fuel 2 Type",
        "Fuel 2 Ethanol (%)",
        "Fuel 2 Volume (L)",
        "Fuel 2 Price Per Unit (L)",
        "Fuel 2 Cost",
        "Fuel 3 Type",
        "Fuel 3 Ethanol (%)",
        "Fuel 3 Volume (L)",
        "Fuel 3 Price Per Unit (L)",
        "Fuel 3 Cost",
        "Station ID",
        "Station",
        "Driver ID",
        "Driver",
        "Payment Method",
        "Trip Type",
        "Outside Temp (C)",
        "OBC L/100km",
        "OBC Avg Speed (km/h)",
        "OBC Trip Duration (s)",
        "SOC Start (%)",
        "SOC End (%)",
        "Charge Level",
        "Charge Location",
        "Battery SOH (%)",
        "Notes",
    ]

    rows = []
    for record in records:
        rows.append(
            [
                record.date.isoformat() if record.date else "",
                record.filled_at.isoformat() if record.filled_at else "",
                # Unit-bearing columns hand `build_csv` the raw canonical
                # `Decimal`: `csv_emission` owns both the conversion and the
                # per-column decimal places, so a cell's precision cannot
                # differ between the metric and non-metric spellings of the
                # same column.
                record.odometer_km,
                # Dimensionless — no unit conversion. `is not None` (not `or ""`)
                # so a genuine 0.0 reading isn't dropped, matching outside_temp_c
                # / obc_l_per_100km below.
                f"{record.engine_hours:.1f}" if record.engine_hours is not None else "",
                record.liters,
                record.propane_liters,
                record.tank_size_kg,
                record.tank_quantity if record.tank_quantity is not None else "",
                f"{record.kwh:.3f}" if record.kwh is not None else "",
                # The price goes out by its basis, so a per-kg or per-kWh price
                # isn't scaled like a per-litre one (K9).
                BasisPrice(record.price_per_unit, record.price_basis),
                record.price_basis or "",
                _money_cell(record.rebate),
                _money_cell(record.cost),
                "Yes" if record.is_full_tank else "No",
                "Yes" if record.missed_fillup else "No",
                "Yes" if record.is_hauling else "No",
                record.fuel_type_used or "",
                # Dimensionless grade fields (#164) — an octane is an int label,
                # not a unit-bearing quantity, so no csv_emission conversion.
                record.octane if record.octane is not None else "",
                record.octane_scale or "",
                record.diesel_grade or "",
                record.fuel_grade or "",
                # `is not None` so an E0 tank goes out as 0, not a blank.
                record.tank_ethanol_pct if record.tank_ethanol_pct is not None else "",
                *_fuel_line_cells(record.lines),
                record.station_address_book_id or "",
                station_names.get(record.id) or "",
                record.driver_user_id or "",
                (driver_usernames.get(record.driver_user_id) if record.driver_user_id else None)
                or record.driver_name_freetext
                or "",
                record.payment_method or "",
                record.trip_type or "",
                # Unit-bearing, and `is not None` rather than truthy: a
                # genuine 0.0 C or 0.0 km/h is a real reading. `csv_emission`
                # renders `None` as a blank cell.
                record.outside_temp_c,
                record.obc_l_per_100km,
                record.obc_avg_speed_kmh,
                record.obc_trip_duration_s if record.obc_trip_duration_s is not None else "",
                f"{record.soc_start_pct:.1f}" if record.soc_start_pct is not None else "",
                f"{record.soc_end_pct:.1f}" if record.soc_end_pct is not None else "",
                record.charge_level or "",
                record.charge_location or "",
                f"{record.battery_soh_pct:.1f}" if record.battery_soh_pct is not None else "",
                record.notes or "",
            ]
        )

    output = build_csv(
        headers, rows, await resolve_export_units(units, current_user, db, vehicle=vehicle)
    )

    # Generate filename
    filename = f"{export_basename(vehicle)}_fuel_records_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/def/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_def_records_csv(
    request: Request,
    vin: str,
    units: str | None = Query(
        None,
        pattern="^(metric|imperial)$",
        description=_UNITS_QUERY_DESCRIPTION,
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export DEF records as CSV."""
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    result = await db.execute(
        select(DEFRecord).where(DEFRecord.vin == vin).order_by(DEFRecord.date.desc())
    )
    records = result.scalars().all()

    headers = [
        "Date",
        "Odometer (km)",
        "Liters",
        "Price Per Unit",
        "Total Cost",
        "Fill Level",
        "Source",
        "Brand",
        "Notes",
    ]

    rows = []
    for record in records:
        rows.append(
            [
                record.date.isoformat() if record.date else "",
                record.odometer_km,
                record.liters,
                record.price_per_unit,
                _money_cell(record.cost),
                f"{record.fill_level:.2f}" if record.fill_level is not None else "",
                record.source or "",
                record.brand or "",
                record.notes or "",
            ]
        )

    output = build_csv(
        headers, rows, await resolve_export_units(units, current_user, db, vehicle=vehicle)
    )

    filename = f"{export_basename(vehicle)}_def_records_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/odometer/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_odometer_records_csv(
    request: Request,
    vin: str,
    units: str | None = Query(
        None,
        pattern="^(metric|imperial)$",
        description=_UNITS_QUERY_DESCRIPTION,
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export odometer records as CSV"""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Get all odometer records
    result = await db.execute(
        select(OdometerRecord)
        .where(OdometerRecord.vin == vin)
        .order_by(OdometerRecord.date.desc(), OdometerRecord.id.desc())
    )
    records = result.scalars().all()

    # Generate CSV
    headers = ["Date", "Reading (km)", "Notes"]

    rows = []
    for record in records:
        rows.append(
            [
                record.date.isoformat() if record.date else "",
                record.odometer_km,
                record.notes or "",
            ]
        )

    output = build_csv(
        headers, rows, await resolve_export_units(units, current_user, db, vehicle=vehicle)
    )

    # Generate filename
    filename = (
        f"{export_basename(vehicle)}_odometer_records_{household_today().strftime('%Y%m%d')}.csv"
    )

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/hours/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_hours_records_csv(
    request: Request,
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export engine-hours records as CSV.

    Mirrors :func:`export_odometer_records_csv` — the hours track's
    standalone history CSV for hour-metered vehicles (ATVs, side-by-sides,
    equipment). Registered under this router (``/api/export``), not the
    hours CRUD router (``/api/vehicles/{vin}/hours``), to avoid shadowing
    that router's ``GET /{record_id}`` route.
    """
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Get all hours records
    result = await db.execute(
        select(HoursRecord).where(HoursRecord.vin == vin).order_by(HoursRecord.date.desc())
    )
    records = result.scalars().all()

    # Generate CSV. `source` documents provenance (manual/fuel/service_visit)
    # for the operator's reference — the importer always writes 'manual' on
    # re-import (see import_hours_csv), since a CSV can't carry a live FK to
    # a fuel/service row in the target vehicle's tables.
    headers = ["Date", "Engine Hours", "Notes", "Source"]

    rows = []
    for record in records:
        rows.append(
            [
                record.date.isoformat() if record.date else "",
                # Dimensionless — no unit conversion. `is not None` (not
                # `or ""`) so a genuine 0.0 reading isn't dropped.
                f"{record.engine_hours:.1f}" if record.engine_hours is not None else "",
                record.notes or "",
                record.source or "",
            ]
        )

    output = generate_csv_stream(headers, rows)

    # Generate filename
    filename = (
        f"{export_basename(vehicle)}_hours_records_{household_today().strftime('%Y%m%d')}.csv"
    )

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/warranties/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_warranties_csv(
    request: Request,
    vin: str,
    units: str | None = Query(
        None,
        pattern="^(metric|imperial)$",
        description=_UNITS_QUERY_DESCRIPTION,
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export warranties as CSV"""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Get all warranties
    result = await db.execute(
        select(WarrantyRecord)
        .where(WarrantyRecord.vin == vin)
        .order_by(WarrantyRecord.start_date.desc())
    )
    records = result.scalars().all()

    # Generate CSV
    # Every column here maps to a real WarrantyRecord attribute. The previous
    # set named five that do not exist (`coverage`, `cost`, `deductible`,
    # `max_claims`, `terms`), so this route returned 500 for any vehicle with a
    # warranty. `Mileage Limit (km)` is unit-bearing and resolved by build_csv.
    headers = [
        "Provider",
        "Type",
        "Policy Number",
        "Coverage Details",
        "Start Date",
        "End Date",
        "Mileage Limit (km)",
        "Notes",
    ]

    rows = []
    for record in records:
        rows.append(
            [
                record.provider or "",
                record.warranty_type or "",
                record.policy_number or "",
                record.coverage_details or "",
                record.start_date.isoformat() if record.start_date else "",
                record.end_date.isoformat() if record.end_date else "",
                # Canonical km. build_csv converts the cell and renames the
                # header token together, so the two cannot disagree.
                record.mileage_limit_km if record.mileage_limit_km is not None else None,
                record.notes or "",
            ]
        )

    output = build_csv(
        headers, rows, await resolve_export_units(units, current_user, db, vehicle=vehicle)
    )

    # Generate filename
    filename = f"{export_basename(vehicle)}_warranties_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


#: Reaching a policy THROUGH one of its links does not eager-load the policy's
#: own collections: SQLAlchemy will not walk back down the relationship it just
#: came up. Spell them out, or the first read is an async lazy load.
#: The sibling links are loaded only so `_insurance_share` can read their ids
#: and shares; `raiseload` keeps each of them from dragging its own coverages,
#: and shouts if anything ever reads one, which this export never does off a sibling.
_INSURANCE_LINK_LOADS = (
    selectinload(InsurancePolicyVehicle.policy)
    .selectinload(InsurancePolicy.vehicle_links)
    .raiseload(InsurancePolicyVehicle.coverages),
    selectinload(InsurancePolicyVehicle.policy).selectinload(InsurancePolicy.all_fields),
)


def _insurance_share(link: InsurancePolicyVehicle) -> float | None:
    """One vehicle's effective per-period share of its policy, for JSON."""
    policy = link.policy
    share = effective_shares(
        policy.premium_amount, [(item.id, item.premium_share) for item in policy.vehicle_links]
    ).get(link.id)
    return float(share) if share is not None else None


def _insurance_cells(
    policy: InsurancePolicy | InsurancePolicyResponse,
    link: InsurancePolicyVehicle | PolicyVehicleResponse | None,
    share: Decimal | None,
) -> list[str]:
    """One insurance CSV row, Provider through Notes, for both insurance exports.

    `share` is what goes in Premium: the vehicle's effective share, or a
    vehicle-less policy's whole premium. With no link the vehicle's own columns
    come out blank.
    """
    return [
        policy.provider or "",
        policy.policy_number or "",
        (link.policy_type or "") if link else "",
        policy.start_date.isoformat() if policy.start_date else "",
        policy.end_date.isoformat() if policy.end_date else "",
        _money_cell(share),
        policy.premium_frequency or "",
        _money_cell(link.deductible) if link else "",
        (link.no_claims_class or "") if link else "",
        coverage_text(link.coverages) if link else "",
        (link.notes or "") if link else "",
    ]


@router.get("/vehicles/{vin}/insurance/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_insurance_csv(
    request: Request,
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export insurance records as CSV"""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # One row per policy covering THIS vehicle. The columns are unchanged from
    # the per-vehicle era, so older files still import: Type, Deductible,
    # Coverage Limits and Notes are this vehicle's own, and Premium is its
    # effective share of the household policy.
    result = await db.execute(
        select(InsurancePolicyVehicle)
        .join(InsurancePolicy, InsurancePolicy.id == InsurancePolicyVehicle.policy_id)
        .where(InsurancePolicyVehicle.vin == vin)
        .options(*_INSURANCE_LINK_LOADS)
        .order_by(InsurancePolicy.start_date.desc())
    )
    links = result.scalars().all()

    # Generate CSV
    headers = [
        "Provider",
        "Policy Number",
        "Type",
        "Start Date",
        "End Date",
        "Premium",
        "Premium Frequency",
        "Deductible",
        "No-Claims Class",
        "Coverage Limits",
        "Notes",
    ]

    rows: list[list[str]] = []
    for link in links:
        policy = link.policy
        share = effective_shares(
            policy.premium_amount, [(item.id, item.premium_share) for item in policy.vehicle_links]
        ).get(link.id)
        rows.append(_insurance_cells(policy, link, share))

    output = generate_csv_stream(headers, rows)

    # Generate filename
    filename = f"{export_basename(vehicle)}_insurance_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/insurance/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_household_insurance_csv(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Every policy the caller can read, past ones too, one row per vehicle they can see.

    Export only: the per-vehicle import refuses this file.
    """
    # The service already drops the vehicles this caller can't see and works out
    # each link's share against the whole policy, so a family member's row
    # never picks up the premium of a vehicle they can't see.
    policies = await InsuranceService(db).list_policies(current_user, status="all")

    headers = [
        "Vehicle",
        "Provider",
        "Policy Number",
        "Type",
        "Start Date",
        "End Date",
        "Premium",
        "Premium Frequency",
        "Deductible",
        "No-Claims Class",
        "Coverage Limits",
        "Notes",
    ]

    entries: list[tuple[date, str, list[str]]] = []
    for policy in policies:
        if not policy.vehicles:
            # An umbrella with no vehicles keeps its premium. One whose vehicles
            # are all hidden from you doesn't, or a total would count them.
            share = policy.premium_amount if policy.other_vehicle_count == 0 else None
            entries.append((policy.start_date, "", ["", *_insurance_cells(policy, None, share)]))
        for link in policy.vehicles:
            cells = [link.vehicle_name, *_insurance_cells(policy, link, link.effective_share)]
            entries.append((policy.start_date, link.vehicle_name, cells))
    # Newest start first, then by vehicle. Both sorts are stable.
    entries.sort(key=lambda entry: entry[1].casefold())
    entries.sort(key=lambda entry: entry[0], reverse=True)

    output = generate_csv_stream(headers, [cells for _, _, cells in entries])
    filename = f"mygarage_insurance_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/tax/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_tax_records_csv(
    request: Request,
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export tax records as CSV"""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Get all tax records
    result = await db.execute(
        select(TaxRecord).where(TaxRecord.vin == vin).order_by(TaxRecord.date.desc())
    )
    records = result.scalars().all()

    # Generate CSV
    headers = [
        "Date",
        "Type",
        "Amount",
        "Renewal Date",
        "Notes",
    ]

    rows = []
    for record in records:
        rows.append(
            [
                record.date.isoformat() if record.date else "",
                record.tax_type or "",
                _money_cell(record.amount),
                record.renewal_date.isoformat() if record.renewal_date else "",
                record.notes or "",
            ]
        )

    output = generate_csv_stream(headers, rows)

    # Generate filename
    filename = f"{export_basename(vehicle)}_tax_records_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/financing/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_financing_records_csv(
    request: Request,
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export financing records as CSV, newest first."""
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Vendors come in with the records so the name column doesn't lazy load per row.
    result = await db.execute(
        select(FinancingRecord)
        .where(FinancingRecord.vin == vin)
        .options(selectinload(FinancingRecord.vendor))
        .order_by(FinancingRecord.date.desc(), FinancingRecord.id.desc())
    )
    records = result.scalars().all()

    headers = ["Date", "Category", "Amount", "Lender", "Notes"]

    # Category is the stored code, so the file reads the same in any language.
    rows = [
        [
            record.date.isoformat(),
            record.category,
            _money_cell(record.amount),
            record.vendor.name if record.vendor else "",
            record.notes or "",
        ]
        for record in records
    ]

    output = generate_csv_stream(headers, rows)

    filename = (
        f"{export_basename(vehicle)}_financing_records_{household_today().strftime('%Y%m%d')}.csv"
    )

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/notes/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_notes_csv(
    request: Request,
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export notes as CSV"""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Get all notes
    result = await db.execute(select(Note).where(Note.vin == vin).order_by(Note.date.desc()))
    records = result.scalars().all()

    # Generate CSV
    headers = [
        "Date",
        "Title",
        "Content",
    ]

    rows = []
    for record in records:
        rows.append(
            [
                record.date.isoformat() if record.date else "",
                record.title or "",
                record.content or "",
            ]
        )

    output = generate_csv_stream(headers, rows)

    # Generate filename
    filename = f"{export_basename(vehicle)}_notes_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _tire_status(tire: Tire) -> str:
    """Where a tire is: retired, mounted, or in storage."""
    if tire.retired_on is not None:
        return "retired"
    return "mounted" if tire.position is not None else "stored"


@router.get("/vehicles/{vin}/tires/csv")
@limiter.limit(settings.rate_limit_exports)
async def export_tires_csv(
    request: Request,
    vin: str,
    units: str | None = Query(
        None,
        pattern="^(metric|imperial)$",
        description=_UNITS_QUERY_DESCRIPTION,
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export a vehicle's tires as CSV, one row per tire, retired ones included.

    Mount history and readings aren't in it; the JSON backup carries those.
    Tread and pressure follow the caller's units, with enough places that the
    import lands on the stored figure exactly.
    """
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    result = await db.execute(
        select(Tire).where(Tire.vin == vin).options(selectinload(Tire.tire_set)).order_by(Tire.id)
    )
    tires = result.scalars().all()

    headers = [
        "Brand",
        "Model",
        "Size",
        "DOT",
        "Set",
        "Status",
        "Position",
        "Storage Location",
        "Tread Depth (mm)",
        "Min Tread (mm)",
        "Pressure (kpa)",
        "Retired On",
        "Notes",
    ]

    rows = [
        [
            tire.brand or "",
            tire.model_name or "",
            tire.size or "",
            tire.dot_code or "",
            tire.tire_set.name if tire.tire_set is not None else "",
            _tire_status(tire),
            tire.position or "",
            tire.storage_location or "",
            # Decimals straight through; build_csv converts them and keeps a 0 a 0.
            tire.tread_depth_mm,
            tire.min_tread_mm,
            tire.pressure_kpa,
            tire.retired_on.isoformat() if tire.retired_on else "",
            tire.notes or "",
        ]
        for tire in tires
    ]

    output = build_csv(
        headers, rows, await resolve_export_units(units, current_user, db, vehicle=vehicle)
    )

    filename = f"{export_basename(vehicle)}_tires_{household_today().strftime('%Y%m%d')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vehicles/{vin}/json")
@limiter.limit(settings.rate_limit_exports)
async def export_vehicle_json(
    request: Request,
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Export the vehicle and most of its records as JSON."""
    # Verify vehicle exists and user has access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Get all related records. A visit carries its line items, what each used
    # and its vendor name.
    service_result = await db.execute(
        select(ServiceVisit)
        .where(ServiceVisit.vin == vin)
        .options(*_SERVICE_VISIT_JSON_LOADS)
        # Same-day visits in id order. The duplicate check takes the lowest
        # unspent id, so an estimate listed first could steal a frozen twin's match.
        .order_by(ServiceVisit.date.desc(), ServiceVisit.id)
    )
    service_visits = service_result.scalars().all()

    # Same-day fill-ups in id order, as the CSV has them. The lines come in pump order.
    fuel_result = await db.execute(
        select(FuelRecord)
        .where(FuelRecord.vin == vin)
        .options(selectinload(FuelRecord.lines))
        .order_by(FuelRecord.date.desc(), FuelRecord.id)
    )
    fuel_records = fuel_result.scalars().all()
    station_names = await resolve_station_names(db, list(fuel_records))
    driver_usernames = await _driver_usernames(db, fuel_records)

    odometer_result = await db.execute(
        select(OdometerRecord)
        .where(OdometerRecord.vin == vin)
        .order_by(OdometerRecord.date.desc(), OdometerRecord.id.desc())
    )
    odometer_records = odometer_result.scalars().all()

    hours_result = await db.execute(
        select(HoursRecord).where(HoursRecord.vin == vin).order_by(HoursRecord.date.desc())
    )
    hours_records = hours_result.scalars().all()

    note_result = await db.execute(select(Note).where(Note.vin == vin).order_by(Note.date.desc()))
    notes = note_result.scalars().all()

    insurance_result = await db.execute(
        select(InsurancePolicyVehicle)
        .where(InsurancePolicyVehicle.vin == vin)
        .options(*_INSURANCE_LINK_LOADS)
        .order_by(InsurancePolicyVehicle.id)
    )
    insurance_links = insurance_result.scalars().all()

    def_result = await db.execute(
        select(DEFRecord).where(DEFRecord.vin == vin).order_by(DEFRecord.date.desc())
    )
    def_records = def_result.scalars().all()

    financing_result = await db.execute(
        select(FinancingRecord)
        .where(FinancingRecord.vin == vin)
        .options(selectinload(FinancingRecord.vendor))
        .order_by(FinancingRecord.date.desc(), FinancingRecord.id)
    )
    financing = financing_result.scalars().all()

    tax_result = await db.execute(
        select(TaxRecord).where(TaxRecord.vin == vin).order_by(TaxRecord.date.desc(), TaxRecord.id)
    )
    taxes = tax_result.scalars().all()

    toll_tag_result = await db.execute(
        select(TollTag).where(TollTag.vin == vin).order_by(TollTag.id)
    )
    toll_tags = toll_tag_result.scalars().all()

    recalls = (
        (await db.execute(select(Recall).where(Recall.vin == vin).order_by(Recall.id)))
        .scalars()
        .all()
    )

    dtcs = (
        (await db.execute(select(VehicleDTC).where(VehicleDTC.vin == vin).order_by(VehicleDTC.id)))
        .scalars()
        .all()
    )

    toll_result = await db.execute(
        select(TollTransaction)
        .where(TollTransaction.vin == vin)
        .order_by(TollTransaction.date.desc(), TollTransaction.id)
    )
    toll_transactions = toll_result.scalars().all()

    warranty_result = await db.execute(
        select(WarrantyRecord)
        .where(WarrantyRecord.vin == vin)
        .order_by(WarrantyRecord.start_date.desc(), WarrantyRecord.id)
    )
    warranties = warranty_result.scalars().all()

    rental_result = await db.execute(
        select(SpotRental)
        .where(SpotRental.vin == vin)
        .options(selectinload(SpotRental.billings))
        .order_by(SpotRental.check_in_date.desc(), SpotRental.id)
    )
    spot_rentals = rental_result.scalars().all()

    rules = (
        (
            await db.execute(
                select(MaintenanceRule)
                .where(MaintenanceRule.vin == vin)
                .order_by(MaintenanceRule.id)
            )
        )
        .scalars()
        .all()
    )
    # Every status travels under its rule: a done one is what the next counts from (K1).
    rule_reminders: dict[int, list[Reminder]] = {}
    for reminder in (
        (
            await db.execute(
                select(Reminder)
                .where(Reminder.vin == vin, Reminder.rule_id.isnot(None))
                .order_by(Reminder.id)
            )
        )
        .scalars()
        .all()
    ):
        # The query filters NULL out.
        rule_reminders.setdefault(cast(int, reminder.rule_id), []).append(reminder)
    # The live work behind each done reminder, as `_latest_completion` reads it.
    completed_ids = {
        r.completed_line_item_id
        for reminders in rule_reminders.values()
        for r in reminders
        if r.status == "done" and r.completed_line_item_id is not None
    }
    completed_work = {
        item.id: (item, visit)
        for item, visit in (
            await db.execute(
                select(ServiceLineItem, ServiceVisit)
                .join(ServiceVisit, ServiceLineItem.visit_id == ServiceVisit.id)
                .where(ServiceLineItem.id.in_(completed_ids), ServiceVisit.vin == vin)
            )
        ).all()
    }

    # The reminders a person made, every status. Sync-owned ones stay home (J1).
    manual_reminders = (
        (
            await db.execute(
                select(Reminder)
                .where(Reminder.vin == vin, Reminder.rule_id.is_(None), Reminder.source.is_(None))
                .order_by(Reminder.id)
            )
        )
        .scalars()
        .all()
    )

    tire_set_result = await db.execute(
        select(TireSet).where(TireSet.vin == vin).order_by(TireSet.id)
    )
    tire_sets = tire_set_result.scalars().all()

    tire_result = await db.execute(
        select(Tire)
        .where(Tire.vin == vin)
        .options(selectinload(Tire.mount_periods), selectinload(Tire.readings))
        .order_by(Tire.id)
    )
    tires = tire_result.scalars().all()
    # A tire names its set by the set's place in `tire_sets` (R6).
    set_index = {tire_set.id: index for index, tire_set in enumerate(tire_sets)}

    brake_axles = (
        (await db.execute(select(BrakeAxle).where(BrakeAxle.vin == vin).order_by(BrakeAxle.id)))
        .scalars()
        .all()
    )
    brake_jobs = (
        (await db.execute(select(BrakeJob).where(BrakeJob.vin == vin).order_by(BrakeJob.id)))
        .scalars()
        .all()
    )
    brake_measurements = (
        (
            await db.execute(
                select(BrakeMeasurement)
                .where(BrakeMeasurement.vin == vin)
                .order_by(BrakeMeasurement.id)
            )
        )
        .scalars()
        .all()
    )
    # A measurement names the job that wrote it by the job's place in
    # `brake_jobs` (R6). The reminder marks stay home: they key on measurement
    # ids, which a restore doesn't keep (N-5).
    job_index = {job.id: index for index, job in enumerate(brake_jobs)}
    # A transaction names its tag by the tag's place in `toll_tags` (R6).
    tag_index = {tag.id: index for index, tag in enumerate(toll_tags)}
    # A line item names its recall and warranty the same way (Task 8).
    recall_index = {recall.id: index for index, recall in enumerate(recalls)}
    warranty_index = {warranty.id: index for index, warranty in enumerate(warranties)}

    pinned_supplies = (
        (
            await db.execute(
                select(Supply)
                .where(Supply.vin == vin)
                .options(
                    selectinload(Supply.purchases),
                    selectinload(Supply.usages)
                    .selectinload(SupplyUsage.line_item)
                    .selectinload(ServiceLineItem.visit)
                    .selectinload(ServiceVisit.line_items),
                )
                .order_by(Supply.id)
            )
        )
        .scalars()
        .all()
    )
    # A line item names a pinned supply by its place in `supplies`.
    supply_index = {supply.id: index for index, supply in enumerate(pinned_supplies)}
    # The other vehicles a pinned supply was used on, narrowed to the ones this
    # user can read, by the same rule as get_vehicle_or_403.
    other_vins = {
        u.line_item.visit.vin
        for s in pinned_supplies
        for u in s.usages
        if u.line_item is not None and u.line_item.visit.vin != vin
    } | {
        # And the ones whose pinned supply this vehicle's visits used.
        u.supply.vin
        for v in service_visits
        for i in v.line_items
        for u in i.supply_usages
        if u.supply.vin is not None and u.supply.vin != vin
    }
    scope = visible_vehicles_filter(current_user)
    readable_vins: set[str] = (
        set(
            (
                await db.execute(
                    select(Vehicle.vin).where(
                        Vehicle.vin.in_(other_vins), *([scope] if scope is not None else [])
                    )
                )
            )
            .scalars()
            .all()
        )
        if other_vins
        else set()
    )
    supplier_ids = {
        p.supplier_id for s in pinned_supplies for p in s.purchases if p.supplier_id is not None
    }
    supplier_names: dict[int, str] = (
        {
            entry_id: name
            for entry_id, name in (
                await db.execute(
                    select(AddressBookEntry.id, AddressBookEntry.business_name).where(
                        AddressBookEntry.id.in_(supplier_ids)
                    )
                )
            ).all()
        }
        if supplier_ids
        else {}
    )

    # Build export data
    export_data = {
        "export_version": JSON_SCHEMA_VERSION,
        "units": EXPORT_UNITS,
        "export_date": datetime.now().isoformat(),
        # Read-only on import: the backup restores into a vehicle that exists (J4).
        "vehicle": _json_columns(vehicle, _VEHICLE_JSON_EXCLUDE),
        "service_visits": [
            {
                **_json_columns(v, _SERVICE_VISIT_JSON_EXCLUDE),
                "vendor_name": v.vendor.name if v.vendor else None,
                "line_items": _line_items_json(
                    v, supply_index, readable_vins, recall_index, warranty_index
                ),
            }
            for v in service_visits
        ],
        # The station and driver ids go with their names, so a restore keeps a
        # link only where this instance has the same entry or user (R6).
        "fuel_records": [
            {
                **_json_columns(r, _FUEL_JSON_EXCLUDE),
                "station_name": station_names.get(r.id),
                "driver_username": driver_usernames.get(r.driver_user_id)
                if r.driver_user_id
                else None,
                # [] for a single fuel, so every row says how many it had.
                "lines": [_json_columns(line, _FUEL_LINE_JSON_EXCLUDE) for line in r.lines],
            }
            for r in fuel_records
        ],
        "def_records": [_json_columns(r, _DEF_JSON_EXCLUDE) for r in def_records],
        "odometer_records": [_json_columns(r, _ODOMETER_JSON_EXCLUDE) for r in odometer_records],
        "hours_records": [_json_columns(r, _HOURS_JSON_EXCLUDE) for r in hours_records],
        "notes": [_json_columns(n, _NOTE_JSON_EXCLUDE) for n in notes],
        # This vehicle's place on each household policy. `premium_share` is the
        # EFFECTIVE share, so a restore reproduces what this vehicle cost even
        # when the other vehicles on the policy are not part of the backup.
        "insurance_policies": [
            {
                "provider": link.policy.provider,
                "policy_number": link.policy.policy_number,
                "start_date": link.policy.start_date.isoformat(),
                "end_date": link.policy.end_date.isoformat(),
                "premium_frequency": link.policy.premium_frequency,
                "policy_notes": link.policy.notes,
                "policy_fields": [{"label": f.label, "value": f.value} for f in link.policy.fields],
                "policy_type": link.policy_type,
                "premium_share": _insurance_share(link),
                "deductible": float(link.deductible) if link.deductible is not None else None,
                "no_claims_class": link.no_claims_class,
                "coverages": [
                    {
                        "coverage_key": c.coverage_key,
                        "limit_primary": float(c.limit_primary)
                        if c.limit_primary is not None
                        else None,
                        "limit_secondary": float(c.limit_secondary)
                        if c.limit_secondary is not None
                        else None,
                        "deductible": float(c.deductible) if c.deductible is not None else None,
                        "premium": float(c.premium) if c.premium is not None else None,
                    }
                    for c in link.coverages
                ],
                "notes": link.notes,
                # Without it a restore silently puts a vehicle that LEFT the
                # policy back on it for the whole term.
                "effective_to": link.effective_to.isoformat() if link.effective_to else None,
                "fields": [{"label": f.label, "value": f.value} for f in link.fields],
            }
            for link in insurance_links
        ],
        "financing_records": [
            {
                **_json_columns(f, _FINANCING_JSON_EXCLUDE),
                "vendor_name": f.vendor.name if f.vendor else None,
            }
            for f in financing
        ],
        "tax_records": [_json_columns(t, _TAX_JSON_EXCLUDE) for t in taxes],
        "toll_tags": [_json_columns(t, _TOLL_TAG_JSON_EXCLUDE) for t in toll_tags],
        "toll_transactions": [
            {
                **_json_columns(t, _TOLL_TRANSACTION_JSON_EXCLUDE),
                "toll_tag_index": (
                    tag_index.get(t.toll_tag_id) if t.toll_tag_id is not None else None
                ),
            }
            for t in toll_transactions
        ],
        "warranties": [_json_columns(w, _WARRANTY_JSON_EXCLUDE) for w in warranties],
        # A rental carries its bills; a bill's rental is the one it's under (R6).
        "spot_rentals": [
            {
                **_json_columns(r, _SPOT_RENTAL_JSON_EXCLUDE),
                "billings": [_json_columns(b, _BILLING_JSON_EXCLUDE) for b in r.billings],
            }
            for r in spot_rentals
        ],
        "supplies": [_supply_json(s, vin, supplier_names, readable_vins) for s in pinned_supplies],
        "maintenance_rules": [
            {
                **_json_columns(rule, _RULE_JSON_EXCLUDE),
                "reminders": [
                    _rule_reminder_json(r, rule, completed_work)
                    for r in rule_reminders.get(rule.id, [])
                ],
            }
            for rule in rules
        ],
        "manual_reminders": [_json_columns(r, _REMINDER_JSON_EXCLUDE) for r in manual_reminders],
        "recalls": [_json_columns(r, _RECALL_JSON_EXCLUDE) for r in recalls],
        "dtcs": [_json_columns(d, _DTC_JSON_EXCLUDE) for d in dtcs],
        "tire_sets": [_json_columns(s, _TIRE_SET_JSON_EXCLUDE) for s in tire_sets],
        "tires": [_tire_json(t, set_index) for t in tires],
        "brake_axles": [_json_columns(a, _BRAKE_AXLE_JSON_EXCLUDE) for a in brake_axles],
        "brake_jobs": [_json_columns(j, _BRAKE_JOB_JSON_EXCLUDE) for j in brake_jobs],
        "brake_measurements": [
            {
                **_json_columns(m, _BRAKE_MEASUREMENT_JSON_EXCLUDE),
                "brake_job_index": job_index.get(m.brake_job_id)
                if m.brake_job_id is not None
                else None,
            }
            for m in brake_measurements
        ],
    }

    # Generate filename
    filename = (
        f"{export_basename(vehicle)}_complete_data_{household_today().strftime('%Y%m%d')}.json"
    )

    # Convert to JSON string
    json_str = json.dumps(export_data, indent=2)

    return StreamingResponse(
        iter([json_str]),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
