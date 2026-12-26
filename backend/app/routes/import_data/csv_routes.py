"""The ten native CSV import routes."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false, reportUnusedClass=false

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, selectinload

from app.config import settings
from app.constants.fuel import (
    PAYMENT_METHOD_VALUES,
    TRIP_TYPE_VALUES,
    FuelTypeEnum,
    normalize_fuel_type,
)
from app.constants.tax import is_tax_type, normalize_tax_type
from app.database import get_db
from app.models import (
    DEFRecord,
    FuelRecord,
    HoursRecord,
    Note,
    OdometerRecord,
    ServiceVisit,
    TaxRecord,
    WarrantyRecord,
)
from app.models.tire import Tire, TireSet
from app.models.user import User
from app.routes.import_data._common import (
    CsvHeaders,
    ImportResult,
    _blank_to_none,
    _bounds_in_file_terms,
    _FileColumn,
    _ImportBoundError,
    _in_vocabulary,
    _InsuranceRowError,
    _is_blank,
    _read_csv_with_units,
    _read_mygarage_csv,
    _RowError,
    _unexpected_reason,
    _unit_column,
    _within_api_bounds,
    _within_length,
    limiter,
    parse_bool,
    parse_date,
    parse_decimal,
    parse_int,
    router,
)
from app.routes.import_data._fuel import (
    _DRIVER_KEPT_AS_TEXT,
    _STATION_KEPT_AS_TEXT,
    _csv_fuel_price,
    _fuel_line,
    _lined_parent,
    _local_datetime,
    _portable_driver,
    _portable_station,
    _same_fuel_lines,
    _trip_seconds,
)
from app.routes.import_data._insurance import _import_insurance_row, _merge_converted
from app.routes.import_data._matching import (
    _COLUMN_SCALE,
    _MONEY_STEP,
    _at_scale,
    _canonical_cell,
    _converted_value_matches,
    _DuplicateMatcher,
    _finite,
    _label_was_car,
    _matches,
    _money_matches,
    _odometer_matches,
    _or_blank_zero,
    _same_figure,
    _text_matches,
    _zero_was_blank,
)
from app.routes.import_data._readings import _ImportReadings, _without_sync_marker
from app.routes.import_data._service import (
    _VISIT_MATCH_LOADS,
    _parse_service_row,
    _row_item_counts,
    _same_visit,
    _ServiceCsvRow,
    _visit_disagreement,
    _visit_fee_key,
    _write_service_csv_visit,
)
from app.schemas.def_record import DEFRecordCreate
from app.schemas.fuel import (
    CHARGE_LEVEL_VALUES,
    CHARGE_LOCATION_VALUES,
    FuelLineIn,
    FuelRecordCreate,
    _validate_diesel_grade,
    _validate_fuel_grade,
    _validate_octane,
    _validate_octane_scale,
    _validate_pump_ethanol_pct,
    _validate_tank_ethanol_pct,
)
from app.schemas.hours import HoursRecordCreate
from app.schemas.odometer import OdometerRecordCreate
from app.schemas.tax import TaxRecordCreate
from app.schemas.tire import TireCreate
from app.schemas.warranty import WarrantyRecordCreate
from app.services import maintenance_service
from app.services.auth import get_vehicle_or_403, require_auth
from app.services.fuel_lines import (
    LINE_FUEL_TYPES,
    LINES_MAX,
    FuelLinesError,
    LineValues,
    build_lines,
    settle_lines,
)
from app.services.insurance_service import InsuranceService
from app.services.tire_service import add_stored_tire
from app.services.tire_set_service import add_tire_set
from app.services.vehicle_lock import lock_vehicle_after_users, lock_vehicle_for_write
from app.services.wheel_layout_service import keep_wheel_tabs
from app.utils.csv_units import (
    CONSUMPTION,
    DEF_PRICE,
    DISTANCE,
    FUEL_CONSUMPTION,
    FUEL_LINE_PRICE_SPECS,
    FUEL_LINE_PRICES,
    FUEL_LINE_VOLUME_SPECS,
    FUEL_LINE_VOLUMES,
    FUEL_PRICE,
    FUEL_PROPANE_VOLUME,
    FUEL_SPEED,
    FUEL_TANK_SIZE,
    FUEL_TEMPERATURE,
    FUEL_VOLUME,
    MASS,
    MILEAGE_LIMIT_DISTANCE,
    MIN_TREAD,
    ODOMETER_DISTANCE,
    PRESSURE,
    PRICE_PER_VOLUME,
    PROPANE_VOLUME,
    READING_DISTANCE,
    SPEED,
    TEMPERATURE,
    TIRE_MIN_TREAD,
    TIRE_PRESSURE,
    TIRE_TREAD_DEPTH,
    TREAD_DEPTH,
    VOLUME,
    CsvUnitContext,
    build_csv_unit_context,
    fold_header,
)
from app.utils.def_sync import ensure_def_capable
from app.utils.file_validation import validate_csv_upload
from app.utils.fill_fuel_type import settled_fuel_type
from app.utils.logging_utils import sanitize_for_log
from app.utils.odometer_tolerance import KM_STEP, LITRE_STEP

logger = logging.getLogger(__name__)


@router.post("/vehicles/{vin}/service/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_service_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import service records from CSV file (creates ServiceVisit + ServiceLineItem)."""
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV, then settle the file's units once, before any
    # ORM write. A bad header or a self-contradictory file is refused whole
    # rather than half-imported (see `app.utils.csv_units`).
    csv_data = await validate_csv_upload(file)
    rows, fieldnames = _read_mygarage_csv(csv_data)
    units = build_csv_unit_context(fieldnames, rows, (ODOMETER_DISTANCE,))

    # The vehicle write lock, taken before the first read of stored rows and
    # before any write. On SQLite it opens the one transaction that every
    # row's savepoint nests in; without it each savepoint commits its row on
    # release (see `app.database`), and a failure later in the upload would
    # leave the rows before it behind. Every import route takes it the same way.
    await lock_vehicle_for_write(db, vin)
    # Taken before the first write; see `_converted_value_matches` for why.
    odometer_converted = units.converts(DISTANCE)
    matcher = await _DuplicateMatcher.before_import(db, ServiceVisit)
    readings = _ImportReadings()

    import_result = ImportResult()
    # The key compares only the columns the file has (T-16). Read off the
    # header row, not a data row: a row with extra cells carries a None key.
    header = CsvHeaders(fieldnames or ())
    carries_vendor = "Vendor" in header or "Vendor Name" in header
    carries_description = "Description" in header

    # Every row first, then each visit: a v8 row names its visit by number, an
    # older one belongs with the rows sharing its date, odometer, vendor and
    # category (G4-73). Counts stay per row (T-4).
    groups: dict[tuple[Any, ...], list[_ServiceCsvRow]] = {}
    for row_num, row in enumerate(rows, start=2):  # Start at 2 (header is row 1)
        try:
            parsed = _parse_service_row(row_num, row, units)
        except _RowError as e:
            import_result.add_error(row_num, e.reason)
            continue
        except Exception as e:
            # Intentional catch-all: per-row errors should not stop the import
            logger.error("Service import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid service record data"))
            continue
        groups.setdefault(parsed.group, []).append(parsed)

    for group in groups.values():
        # A MyGarage export never disagrees with itself, so this is a hand edit.
        # Refuse it rather than guess which row is right (K8).
        if (reason := _visit_disagreement(group)) is not None:
            for row in group:
                import_result.add_error(row.row_num, reason)
            continue
        first = group[0]
        try:
            # R5's service key: a stored visit on the day and odometer with the
            # same shop, fees and line items, each only where the file has it.
            if (
                skip_duplicates
                and await matcher.take(
                    db,
                    ServiceVisit,
                    ServiceVisit.vin == vin,
                    ServiceVisit.date == first.date,
                    _odometer_matches(
                        ServiceVisit,
                        first.odometer_km,
                        converted=odometer_converted,
                        last_id_before_import=matcher.last_id(ServiceVisit),
                    ),
                    *_visit_fee_key(first, header),
                    options=_VISIT_MATCH_LOADS,
                    same=lambda visit: _same_visit(
                        visit,
                        vendor_name=first.vendor_name,
                        check_vendor=carries_vendor,
                        items=_row_item_counts(group) if carries_description else None,
                    ),
                )
                is not None
            ):
                for _row in group:
                    import_result.add_skip()
                continue

            # A savepoint per visit, covering the vendor lookup/create, the
            # visit and its line items together: a CHECK or length violation
            # on any of them rolls the visit back alone instead of poisoning
            # the session for every visit and loop still to come.
            async with db.begin_nested():
                visit = await _write_service_csv_visit(db, vin, group)
        except _RowError as e:
            for row in group:
                import_result.add_error(row.row_num, e.reason)
            continue
        except Exception as e:
            # Intentional catch-all: one visit's failure should not stop the import
            logger.error(
                "Service import rows %s failed: %s",
                [r.row_num for r in group],
                sanitize_for_log(e),
            )
            for row in group:
                import_result.add_error(
                    row.row_num, _unexpected_reason(e, "Invalid service record data")
                )
            continue
        for _row in group:
            import_result.add_success()
        readings.add(
            "service_visit",
            visit.id,
            visit.date,
            odometer_km=visit.odometer_km,
            engine_hours=visit.engine_hours,
        )

    await readings.apply(db, vin, claim=False)
    await db.commit()
    # Imported services may be the newest of a rule's type: reconcile once per
    # upload (own lock, own commit), never per row.
    await maintenance_service.reconcile_vehicle(db, vin)

    return import_result.to_dict()


def _csv_driver_ids(rows: Sequence[Mapping[str, Any]]) -> list[int]:
    """Each row's Driver ID, read as the row loop reads it.

    A cell `parse_int` refuses is skipped: the loop reports it as a row error,
    as it always has.
    """
    ids: list[int] = []
    for row in rows:
        try:
            driver_id = parse_int(row.get("Driver ID") or "")
        except ValueError:
            continue
        if driver_id is not None:
            ids.append(driver_id)
    return ids


#: What a row whose own Volume or Total Cost disagrees with its fuels says (R16).
_TOTALS_FROM_FUELS = (
    "This fill-up's volume and total came from its fuels, not from the file's Volume and Total Cost"
)
#: Each Fuel group's columns that have no unit, as (type, ethanol, cost), groups 1 to 3 (#344).
_FUEL_LINE_TEXT_HEADERS = tuple(
    (f"Fuel {n} Type", f"Fuel {n} Ethanol (%)", f"Fuel {n} Cost") for n in range(1, LINES_MAX + 1)
)


def _file_has_fuel_lines(units: CsvUnitContext, rows: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the header holds any Fuel group column, in any unit (R16, Codex 1 R1-H4).

    Then every row is told apart by its fuels too, one with no group filled
    included, so a single fuel never matches a stored fill-up that had several.
    """
    if any(units.column(q) is not None for q in (*FUEL_LINE_VOLUMES, *FUEL_LINE_PRICES)):
        return True
    # Every row holds every header, blank or not.
    return bool(rows) and any(h in rows[0] for group in _FUEL_LINE_TEXT_HEADERS for h in group)


def _csv_fuel_line(units: CsvUnitContext, row: Mapping[str, Any], n: int) -> FuelLineIn:
    """The row's Fuel group `n` as a line, in litres and per litre whatever units its headers say."""
    type_header, ethanol_header, cost_header = _FUEL_LINE_TEXT_HEADERS[n - 1]
    volume, price = FUEL_LINE_VOLUMES[n - 1], FUEL_LINE_PRICES[n - 1]
    raw_type = (row.get(type_header) or "").strip()
    if not raw_type:
        raise _RowError(f"Fuel {n} needs a fuel type")
    fuel_type = normalize_fuel_type(raw_type)
    if fuel_type is None or fuel_type.value not in LINE_FUEL_TYPES:
        raise _RowError(f"Fuel {n} has to be gasoline or E85")
    # Read like Octane. A cell int() can't read goes on as typed, and the
    # validator says it's no whole number.
    raw_ethanol = (row.get(ethanol_header) or "").strip()
    ethanol: object = None
    if raw_ethanol:
        try:
            ethanol = int(raw_ethanol)
        except ValueError:
            ethanol = raw_ethanol
    try:
        ethanol_pct = _validate_pump_ethanol_pct(ethanol)
    except ValueError as e:
        raise _RowError(f"Fuel {n}: ethanol_pct: {e}") from e
    liters = _unit_figure(units, row, volume, f"Fuel {n} Volume")
    price_per_unit = _unit_figure(units, row, price, f"Fuel {n} Price Per Unit")
    try:
        cost = parse_decimal(row.get(cost_header) or "")
    except ValueError as e:
        raise _RowError(f"{cost_header} is not a number") from e
    # Refused in the file's own unit and before rounding, as the fill-up's figures are.
    with _bounds_in_file_terms(
        row,
        liters=_unit_column(units, volume),
        price_per_unit=_unit_column(units, price),
        cost=cost_header,
    ):
        _within_api_bounds(FuelLineIn, liters=liters, price_per_unit=price_per_unit, cost=cost)
    values = {
        "fuel_type": fuel_type.value,
        "ethanol_pct": ethanol_pct,
        # At the line's scale even when not converted, so a metric 17.0345 lands
        # as 17.035 like the fill-up's own Volume does (Fable F-7).
        "liters": _at_scale(liters, _COLUMN_SCALE[volume]),
        "price_per_unit": _at_scale(price_per_unit, _COLUMN_SCALE[price]),
        "cost": cost,
    }
    return _fuel_line(values, n)


def _csv_fuel_lines(
    units: CsvUnitContext, row: Mapping[str, Any]
) -> tuple[tuple[LineValues, ...], tuple[int, ...]]:
    """The row's filled Fuel groups as settled lines, and the file's number for each (R16).

    A group is filled when any of its five cells is. They're read in file
    order, so groups 1 and 3 make two lines, and an error names the file's
    group. No group filled is a single fuel: ((), ()).
    """
    lines: list[FuelLineIn] = []
    groups: list[int] = []
    for n, headers in enumerate(_FUEL_LINE_TEXT_HEADERS, start=1):
        unit_headers = (
            units.column(FUEL_LINE_VOLUMES[n - 1]),
            units.column(FUEL_LINE_PRICES[n - 1]),
        )
        cells = [row.get(header) for header in (*headers, *unit_headers) if header is not None]
        if all(_is_blank(cell) for cell in cells):
            continue
        lines.append(_csv_fuel_line(units, row, n))
        groups.append(n)
    try:
        return settle_lines(lines, numbers=groups), tuple(groups)
    except FuelLinesError as e:
        raise _RowError(str(e)) from e


@router.post("/vehicles/{vin}/fuel/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_fuel_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import fuel records from CSV file."""
    vehicle = await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # No DEF fill-level column is parsed from fuel CSV rows today, so there
    # is nothing to gate here yet. If one is ever added, gate it the same
    # way as the JSON fuel-record routes: call ensure_def_capable(vehicle)
    # before writing a DEF observation for a non-diesel vehicle.

    # Validate and parse CSV, then settle the file's units once, before any
    # ORM write (see `app.utils.csv_units`).
    csv_data = await validate_csv_upload(file)
    rows, units = _read_csv_with_units(
        csv_data,
        (
            ODOMETER_DISTANCE,
            FUEL_VOLUME,
            FUEL_PRICE,
            FUEL_TEMPERATURE,
            FUEL_CONSUMPTION,
            FUEL_SPEED,
            FUEL_PROPANE_VOLUME,
            FUEL_TANK_SIZE,
            *FUEL_LINE_VOLUME_SPECS,
            *FUEL_LINE_PRICE_SPECS,
        ),
    )

    # The users the file names before the vehicle, the order an account delete takes them.
    vehicle = await lock_vehicle_after_users(db, vehicle, current_user, _csv_driver_ids(rows))
    vehicle = await get_vehicle_or_403(vin, current_user, db, require_write=True)
    # Taken before the first write; see `_converted_value_matches` for why.
    odometer_converted = units.converts(DISTANCE)
    has_volume = units.column(VOLUME) is not None
    file_has_lines = _file_has_fuel_lines(units, rows)
    # v8 is the first fuel CSV to write a 0 L fill-up as 0, not a blank cell.
    zero_was_blank = _zero_was_blank(units.version, 8)
    # A file from before CSV v9 has the car's fuel on its plug-in fill-ups (migration 171).
    label_fuels = (
        (vehicle.fuel_type, vehicle.fuel_type_secondary)
        if _label_was_car(units.version, 9)
        else None
    )
    matcher = await _DuplicateMatcher.before_import(db, FuelRecord)
    readings = _ImportReadings()

    import_result = ImportResult()

    for row_num, row in enumerate(rows, start=2):
        try:
            # Parse required fields
            date = parse_date(row.get("Date", ""))
            if not date:
                import_result.add_error(row_num, "Date is required")
                continue

            # Every unit-bearing column, converted into canonical metric
            # storage under the file's own units. v6 spells them
            # `Odometer (mi)` / `Volume (gal_uk)` / `Price Per Unit (gal_us)`;
            # v3-v5 spell them `Odometer (km)` / `Liters` / `Price Per Liter`;
            # v2 spells them `Mileage` / `Gallons` / `Price Per Gallon` and
            # means imperial (the ORM columns are metric, so storing miles
            # into odometer_km would lose ~38% of the distance).
            odometer_km = _canonical_cell(units, row, DISTANCE)
            liters = _canonical_cell(units, row, VOLUME)
            # v8's propane, tank and kWh columns (B3-3). The price is read after
            # them, since what it's per can depend on which of them the row has.
            propane_liters = _canonical_cell(units, row, PROPANE_VOLUME)
            tank_size_kg = _canonical_cell(units, row, MASS)
            tank_quantity = parse_int(row.get("Tank Quantity") or "")
            kwh = parse_decimal(row.get("kWh") or "")
            price_per_unit, price_basis = _csv_fuel_price(
                units, row, liters=liters, propane_liters=propane_liters, kwh=kwh
            )
            # Temperature, consumption and speed have been EXPORTED since v4
            # and were dropped on the way back in until #152 phase 2b, so a
            # fuel CSV could not round-trip them at all.
            outside_temp_c = _canonical_cell(units, row, TEMPERATURE)
            obc_l_per_100km = _canonical_cell(units, row, CONSUMPTION)
            obc_avg_speed_kmh = _canonical_cell(units, row, SPEED)

            # Engine-hours: hour-metered vehicles (ATVs, side-by-sides,
            # equipment). Dimensionless — no unit conversion, never present
            # in legacy v2 CSVs.
            engine_hours = parse_decimal(row.get("Engine Hours", ""))

            cost = parse_decimal(row.get("Total Cost", "") or row.get("Cost", ""))
            rebate = parse_decimal(row.get("Rebate", ""))
            is_full_tank = parse_bool(row.get("Full Tank", "True"))
            missed_fillup = parse_bool(row.get("Missed Fill-up", "False"))
            notes = row.get("Notes", "").strip() or None

            # Fuel type — surfaced by issue #69. rc1's importer dropped this
            # column entirely. Now: read it and route through the locale-aware
            # normalizer (so Polish "Benzyna" → gasoline, etc.) into the
            # canonical `fuel_type_used` enum. Unrecognized values fall through
            # to FuelTypeEnum.OTHER (a warning is logged) — we never silently
            # drop the row over fuel-type alone.
            #
            # "Fuel Type Used" is the v5 column; "Fuel Type" is what v4-and-older
            # exports (and every third-party sheet) call it, so both are read.
            raw_fuel_type = (
                (row.get("Fuel Type Used", "") or "").strip()
                or (row.get("Fuel Type", "") or "").strip()
                or None
            )
            normalized_fuel_type: FuelTypeEnum | None = normalize_fuel_type(raw_fuel_type)
            if raw_fuel_type and normalized_fuel_type is None:
                logger.warning(
                    "Fuel import row %d: unrecognized fuel type %r → 'other'",
                    row_num,
                    raw_fuel_type,
                )
                normalized_fuel_type = FuelTypeEnum.OTHER
            fuel_type_used = (
                normalized_fuel_type.value if normalized_fuel_type is not None else None
            )
            if label_fuels is not None:
                fuel_type_used = settled_fuel_type(
                    fuel_type_used,
                    liters=liters,
                    kwh=kwh,
                    propane_liters=propane_liters,
                    tank_size_kg=tank_size_kg,
                    tank_quantity=tank_quantity,
                    fuel_type=label_fuels[0],
                    secondary=label_fuels[1],
                )

            # #164 — octane + diesel grade (v7 columns; absent/blank = NULL).
            # The constructor below bypasses Pydantic, so the shared schema
            # validators run here: an invalid value fails this ROW through
            # the per-row error handler, never silently persisted (R1-M2).
            raw_octane = (row.get("Octane", "") or "").strip()
            octane = _validate_octane(int(raw_octane)) if raw_octane else None
            # B4 — the scale it was read on (absent/blank = NULL, as is a
            # scale with no octane beside it).
            octane_scale = (
                _validate_octane_scale(row.get("Octane Scale") or "")
                if octane is not None
                else None
            )
            raw_grade = (row.get("Diesel Grade", "") or "").strip()
            diesel_grade = _validate_diesel_grade(raw_grade) if raw_grade else None
            # #211 — EN 16942 label (v8 column; absent/blank = NULL).
            fuel_grade = _validate_fuel_grade(row.get("Fuel Grade", ""))
            # The tank's blend after the fill (CSV "10"; absent/blank = NULL).
            # Read like Octane, so 42.5, 101 or True fails just this row.
            raw_ethanol = (row.get("Tank Ethanol (%)") or "").strip()
            tank_ethanol_pct = _validate_tank_ethanol_pct(int(raw_ethanol)) if raw_ethanol else None

            # The fourteen columns the export has written since v4 and this
            # importer dropped (G3a-68). A short row's missing cell is None in
            # DictReader, hence `or ""` on every text read.
            filled_at = _local_datetime(row.get("Filled At"), "Filled At")
            is_hauling = parse_bool(row.get("Is Hauling", "False"))
            station_id = parse_int(row.get("Station ID", ""))
            station_cell = (row.get("Station") or "").strip() or None
            driver_id = parse_int(row.get("Driver ID", ""))
            driver_cell = (row.get("Driver") or "").strip() or None
            payment_method = _in_vocabulary(
                _blank_to_none((row.get("Payment Method") or "").strip()),
                "payment_method",
                PAYMENT_METHOD_VALUES,
            )
            trip_type = _in_vocabulary(
                _blank_to_none((row.get("Trip Type") or "").strip()), "trip_type", TRIP_TYPE_VALUES
            )
            obc_trip_duration_s = _trip_seconds(
                row.get("OBC Trip Duration (s)", ""), "OBC Trip Duration (s)"
            )
            soc_start_pct = parse_decimal(row.get("SOC Start (%)", ""))
            soc_end_pct = parse_decimal(row.get("SOC End (%)", ""))
            battery_soh_pct = parse_decimal(row.get("Battery SOH (%)", ""))
            charge_level = _in_vocabulary(
                _blank_to_none((row.get("Charge Level") or "").strip()),
                "charge_level",
                CHARGE_LEVEL_VALUES,
            )
            charge_location = _in_vocabulary(
                _blank_to_none((row.get("Charge Location") or "").strip()),
                "charge_location",
                CHARGE_LOCATION_VALUES,
            )
            # A fill-up's fuels (#344). With them, they decide its volume, price,
            # total and label, and the file's own Volume and Total Cost only warn.
            lines, line_groups = _csv_fuel_lines(units, row) if file_has_lines else ((), ())
            totals_from_fuels = False
            if lines:
                with _bounds_in_file_terms(row, rebate="Rebate"):
                    parent = _lined_parent(
                        lines,
                        rebate,
                        {
                            "kwh": kwh,
                            "propane_liters": propane_liters,
                            "tank_size_kg": tank_size_kg,
                            "tank_quantity": tank_quantity,
                            "soc_start_pct": soc_start_pct,
                            "soc_end_pct": soc_end_pct,
                            "charge_level": charge_level,
                            "charge_location": charge_location,
                            "battery_soh_pct": battery_soh_pct,
                            "missed_fillup": missed_fillup,
                        },
                    )
                # The fuels decide the total, but a cell that's no number still fails
                # the row, as a Volume does. sNaN can't even be compared.
                _finite("Total Cost" if "Total Cost" in row else "Cost", cost)
                totals_from_fuels = (
                    liters is not None and _at_scale(liters, _COLUMN_SCALE[VOLUME]) != parent.liters
                ) or (cost is not None and _at_scale(cost, _MONEY_STEP) != parent.cost)
                liters, price_per_unit, cost = parent.liters, parent.price_per_unit, parent.cost
                price_basis, fuel_type_used = parent.price_basis, parent.fuel_type_used
                octane, octane_scale = parent.octane, parent.octane_scale
                diesel_grade, fuel_grade = parent.diesel_grade, parent.fuel_grade
            # After every read, so each figure it names has been read (R1-F1).
            with _bounds_in_file_terms(
                row,
                odometer_km=_unit_column(units, DISTANCE),
                engine_hours="Engine Hours",
                liters=_unit_column(units, VOLUME),
                propane_liters=_unit_column(units, PROPANE_VOLUME),
                tank_size_kg=_unit_column(units, MASS),
                tank_quantity="Tank Quantity",
                kwh="kWh",
                price_per_unit=_fuel_price_column(units, price_basis),
                cost="Total Cost" if "Total Cost" in row else "Cost",
                rebate="Rebate",
                outside_temp_c=_unit_column(units, TEMPERATURE),
                obc_l_per_100km=_unit_column(units, CONSUMPTION),
                obc_avg_speed_kmh=_unit_column(units, SPEED),
                soc_start_pct="SOC Start (%)",
                soc_end_pct="SOC End (%)",
                battery_soh_pct="Battery SOH (%)",
                obc_trip_duration_s="OBC Trip Duration (s)",
            ):
                _within_api_bounds(
                    FuelRecordCreate,
                    odometer_km=odometer_km,
                    engine_hours=engine_hours,
                    liters=liters,
                    propane_liters=propane_liters,
                    tank_size_kg=tank_size_kg,
                    tank_quantity=tank_quantity,
                    kwh=kwh,
                    price_per_unit=price_per_unit,
                    cost=cost,
                    rebate=rebate,
                    outside_temp_c=outside_temp_c,
                    obc_l_per_100km=obc_l_per_100km,
                    obc_avg_speed_kmh=obc_avg_speed_kmh,
                    soc_start_pct=soc_start_pct,
                    soc_end_pct=soc_end_pct,
                    battery_soh_pct=battery_soh_pct,
                    obc_trip_duration_s=obc_trip_duration_s,
                )

            # R5's fuel key. A part is compared only when the file has its
            # column (T-16), so two same-day fill-ups at one odometer both
            # import (R1-H1).
            if skip_duplicates:
                key = [
                    FuelRecord.date == date,
                    _odometer_matches(
                        FuelRecord,
                        odometer_km,
                        converted=odometer_converted,
                        last_id_before_import=matcher.last_id(FuelRecord),
                    ),
                ]
                if "Filled At" in row:
                    key.append(_matches(FuelRecord.filled_at, filled_at))
                # A lined row's litres and total are its fuels', keyed whatever
                # columns the file has (F1-5).
                if has_volume or lines:
                    volume_converted = (
                        any(units.converts(FUEL_LINE_VOLUMES[n - 1]) for n in line_groups)
                        if lines
                        else units.converts(VOLUME)
                    )
                    key.append(
                        _or_blank_zero(
                            _converted_value_matches(
                                FuelRecord.liters,
                                liters,
                                LITRE_STEP,
                                converted=volume_converted,
                                stored_before_import=FuelRecord.id <= matcher.last_id(FuelRecord),
                            ),
                            FuelRecord.liters,
                            liters,
                            zero_was_blank=zero_was_blank,
                        )
                    )
                if units.column(PROPANE_VOLUME):
                    key.append(_same_figure(FuelRecord.propane_liters, propane_liters))
                if units.column(MASS):
                    key.append(_same_figure(FuelRecord.tank_size_kg, tank_size_kg))
                if "Tank Quantity" in row:
                    key.append(_matches(FuelRecord.tank_quantity, tank_quantity))
                if "kWh" in row:
                    key.append(_same_figure(FuelRecord.kwh, kwh))
                if "Total Cost" in row or "Cost" in row or lines:
                    key.append(_money_matches(FuelRecord.cost, cost))
                # A file with any Fuel group column tells every row apart by its
                # fuels, so equal totals alone never match (Codex 1 R1-H4). One
                # without keeps the old match.
                stored = await matcher.take(
                    db,
                    FuelRecord,
                    FuelRecord.vin == vin,
                    *key,
                    options=(selectinload(FuelRecord.lines),) if file_has_lines else (),
                    same=_same_fuel_lines(lines) if file_has_lines else None,
                )
                if stored is not None:
                    import_result.add_skip()
                    continue

            # With a Driver ID the Driver cell is the linked user's username (T-5).
            station_id, station_text, station_dropped = await _portable_station(
                db, station_id, station_cell
            )
            driver_id, driver_text, driver_dropped = await _portable_driver(
                db,
                driver_id,
                username=driver_cell if driver_id is not None else None,
                freetext=None if driver_id is not None else driver_cell,
            )

            # Create record
            record = FuelRecord(
                vin=vin,
                date=date,
                odometer_km=odometer_km,
                engine_hours=engine_hours,
                liters=liters,
                propane_liters=propane_liters,
                tank_size_kg=tank_size_kg,
                tank_quantity=tank_quantity,
                kwh=kwh,
                price_per_unit=price_per_unit,
                price_basis=price_basis,
                cost=cost,
                rebate=rebate,
                is_full_tank=is_full_tank,
                missed_fillup=missed_fillup,
                notes=notes,
                fuel_type_used=fuel_type_used,
                octane=octane,
                octane_scale=octane_scale,
                diesel_grade=diesel_grade,
                fuel_grade=fuel_grade,
                tank_ethanol_pct=tank_ethanol_pct,
                outside_temp_c=outside_temp_c,
                obc_l_per_100km=obc_l_per_100km,
                obc_avg_speed_kmh=obc_avg_speed_kmh,
                filled_at=filled_at,
                is_hauling=is_hauling,
                station_address_book_id=station_id,
                station_name_freetext=station_text,
                driver_user_id=driver_id,
                driver_name_freetext=driver_text,
                payment_method=payment_method,
                trip_type=trip_type,
                obc_trip_duration_s=obc_trip_duration_s,
                soc_start_pct=soc_start_pct,
                soc_end_pct=soc_end_pct,
                charge_level=charge_level,
                charge_location=charge_location,
                battery_soh_pct=battery_soh_pct,
            )
            # A savepoint per row, flushed inside it so the end-of-import sync
            # has the record's id, and a row the database rejects rolls back
            # alone instead of failing the whole upload at the final commit.
            async with db.begin_nested():
                # On the transient record, inside the savepoint (R10). No flex
                # check: an import is history (R4).
                if lines:
                    record.lines = build_lines(lines)
                db.add(record)
                await db.flush()
            readings.add(
                "fuel",
                record.id,
                record.date,
                odometer_km=record.odometer_km,
                engine_hours=record.engine_hours,
            )
            import_result.add_success()
            if totals_from_fuels:
                import_result.add_warning(row_num, _TOTALS_FROM_FUELS)
            if station_dropped:
                import_result.add_warning(row_num, _STATION_KEPT_AS_TEXT)
            if driver_dropped:
                import_result.add_warning(row_num, _DRIVER_KEPT_AS_TEXT)

        except _RowError as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("Fuel import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid fuel record data"))

    await readings.apply(db, vin, claim=False)
    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/def/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_def_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import DEF records from CSV file."""
    vehicle = await get_vehicle_or_403(vin, current_user, db, require_write=True)
    # Same rule as the interactive create/update routes (Task 5): a fresh
    # CSV import is a new write, not a backup restore, so it is gated.
    ensure_def_capable(vehicle)

    csv_data = await validate_csv_upload(file)
    rows, units = _read_csv_with_units(csv_data, (ODOMETER_DISTANCE, FUEL_VOLUME, DEF_PRICE))

    await lock_vehicle_for_write(db, vin)
    # Taken before the first write; see `_converted_value_matches` for why.
    odometer_converted = units.converts(DISTANCE)
    has_volume = units.column(VOLUME) is not None
    # v8 is the first DEF CSV to write 0 L and a 0.00 fill level as 0, not blank.
    zero_was_blank = _zero_was_blank(units.version, 8)
    matcher = await _DuplicateMatcher.before_import(db, DEFRecord)
    readings = _ImportReadings()

    import_result = ImportResult()

    for row_num, row in enumerate(rows, start=2):
        try:
            date = parse_date(row.get("Date", ""))
            if not date:
                import_result.add_error(row_num, "Date is required")
                continue

            # v6 spells these `Odometer (mi)` / `Volume (gal_uk)` /
            # `Price Per Unit (gal_us)`; v3-v5 `Odometer (km)` / `Liters` /
            # `Price Per Unit`; v2 `Mileage` / `Gallons` in imperial. DEF's
            # price column keeps its name across all of them because that
            # name is the only key this importer has ever read.
            odometer_km = _canonical_cell(units, row, DISTANCE)
            liters = _canonical_cell(units, row, VOLUME)
            price_per_unit = _canonical_cell(units, row, PRICE_PER_VOLUME)
            cost = parse_decimal(row.get("Total Cost", "") or row.get("Cost", ""))
            fill_level = parse_decimal(row.get("Fill Level", ""))
            with _bounds_in_file_terms(
                row,
                odometer_km=_unit_column(units, DISTANCE),
                liters=_unit_column(units, VOLUME),
                price_per_unit=_unit_column(units, PRICE_PER_VOLUME),
                cost="Total Cost" if "Total Cost" in row else "Cost",
                fill_level="Fill Level",
            ):
                _within_api_bounds(
                    DEFRecordCreate,
                    odometer_km=odometer_km,
                    liters=liters,
                    price_per_unit=price_per_unit,
                    cost=cost,
                    fill_level=fill_level,
                )
            source = row.get("Source", "").strip() or None
            brand = row.get("Brand", "").strip() or None
            notes = row.get("Notes", "").strip() or None

            # R5's DEF key, each part only when the file has its column (T-16).
            # The CSV has no entry type.
            if skip_duplicates:
                key = [
                    DEFRecord.date == date,
                    _odometer_matches(
                        DEFRecord,
                        odometer_km,
                        converted=odometer_converted,
                        last_id_before_import=matcher.last_id(DEFRecord),
                    ),
                ]
                if has_volume:
                    key.append(
                        _or_blank_zero(
                            _converted_value_matches(
                                DEFRecord.liters,
                                liters,
                                LITRE_STEP,
                                converted=units.converts(VOLUME),
                                stored_before_import=DEFRecord.id <= matcher.last_id(DEFRecord),
                            ),
                            DEFRecord.liters,
                            liters,
                            zero_was_blank=zero_was_blank,
                        )
                    )
                if "Total Cost" in row or "Cost" in row:
                    key.append(_money_matches(DEFRecord.cost, cost))
                if "Fill Level" in row:
                    # NUMERIC(3,2).
                    key.append(
                        _or_blank_zero(
                            _same_figure(DEFRecord.fill_level, fill_level),
                            DEFRecord.fill_level,
                            fill_level,
                            zero_was_blank=zero_was_blank,
                        )
                    )
                if await matcher.take(db, DEFRecord, DEFRecord.vin == vin, *key) is not None:
                    import_result.add_skip()
                    continue

            record = DEFRecord(
                vin=vin,
                date=date,
                odometer_km=odometer_km,
                liters=liters,
                price_per_unit=price_per_unit,
                cost=cost,
                fill_level=fill_level,
                source=source,
                brand=brand,
                notes=notes,
            )
            # A savepoint per row, flushed inside it so the end-of-import sync
            # has the record's id, and a row the database rejects rolls back
            # alone instead of failing the whole upload at the final commit.
            async with db.begin_nested():
                db.add(record)
                await db.flush()
            readings.add("def", record.id, record.date, odometer_km=record.odometer_km)
            import_result.add_success()

        except _ImportBoundError as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("DEF import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid DEF record data"))

    await readings.apply(db, vin, claim=False)
    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/odometer/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_odometer_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import odometer records from CSV file."""
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV, then settle the file's units once, before any
    # ORM write (see `app.utils.csv_units`).
    csv_data = await validate_csv_upload(file)
    rows, units = _read_csv_with_units(csv_data, (READING_DISTANCE,))

    await lock_vehicle_for_write(db, vin)
    # Taken before the first write; see `_converted_value_matches` for why.
    odometer_converted = units.converts(DISTANCE)
    matcher = await _DuplicateMatcher.before_import(db, OdometerRecord)

    import_result = ImportResult()

    for row_num, row in enumerate(rows, start=2):
        try:
            # Parse required fields
            date = parse_date(row.get("Date", ""))
            if not date:
                import_result.add_error(row_num, "Date is required")
                continue

            # v6 spells this `Reading (mi)`; v3-v5 `Reading (km)` (or
            # `Mileage`); a bare `Reading` with no marker and no version is
            # the v2 standalone odometer export, which held MILES.
            odometer_km = _canonical_cell(units, row, DISTANCE)
            if odometer_km is None:
                import_result.add_error(row_num, "Reading is required")
                continue
            with _bounds_in_file_terms(row, odometer_km=_unit_column(units, DISTANCE)):
                _within_api_bounds(OdometerRecordCreate, odometer_km=odometer_km)

            # An old export carries sync markers as notes. This file has no source
            # column, so a note goes only when it's one whole marker.
            notes = _without_sync_marker(row.get("Notes", "").strip() or None, source=None)

            # Check for duplicates if requested
            if (
                skip_duplicates
                and await matcher.take(
                    db,
                    OdometerRecord,
                    OdometerRecord.vin == vin,
                    OdometerRecord.date == date,
                    _odometer_matches(
                        OdometerRecord,
                        odometer_km,
                        converted=odometer_converted,
                        last_id_before_import=matcher.last_id(OdometerRecord),
                    ),
                )
                is not None
            ):
                import_result.add_skip()
                continue

            # Create record
            record = OdometerRecord(vin=vin, date=date, odometer_km=odometer_km, notes=notes)
            # A savepoint per row. Without it the INSERT is only attempted at
            # the commit below, which is outside this handler: a CHECK
            # violation would escape the route as a 500 and discard every
            # valid row in the file along with the bad one.
            async with db.begin_nested():
                db.add(record)
            import_result.add_success()

        except _ImportBoundError as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("Import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid record data"))

    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/hours/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_hours_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import engine-hours records from CSV file.

    Mirrors :func:`import_odometer_csv` — the hours track's standalone
    history CSV for hour-metered vehicles. Registered under this router
    (``/api/import``), not the hours CRUD router (``/api/vehicles/{vin}/hours``),
    to avoid shadowing that router's ``GET/PUT/DELETE /{record_id}`` routes.

    Every imported row becomes a manual reading (``source='manual'``, both
    ``fuel_record_id``/``service_visit_id`` left null) regardless of what the
    exported "Source" column says — a CSV cannot carry a live foreign key to
    a fuel/service row in the *target* vehicle's tables, so re-establishing
    sync provenance on import would be fabricated.
    """
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV
    csv_data = await validate_csv_upload(file)
    csv_reader, _fields = _read_mygarage_csv(csv_data)

    await lock_vehicle_for_write(db, vin)
    matcher = await _DuplicateMatcher.before_import(db, HoursRecord)

    import_result = ImportResult()

    for row_num, row in enumerate(csv_reader, start=2):
        try:
            # Parse required fields
            date = parse_date(row.get("Date", ""))
            if not date:
                import_result.add_error(row_num, "Date is required")
                continue

            # Dimensionless — no unit conversion, no legacy-v2 fallback (the
            # hours track didn't exist in v2/v3 exports).
            engine_hours = parse_decimal(row.get("Engine Hours", ""))
            if engine_hours is None:
                import_result.add_error(row_num, "Engine Hours is required")
                continue
            with _bounds_in_file_terms(row, engine_hours="Engine Hours"):
                _within_api_bounds(HoursRecordCreate, engine_hours=engine_hours)

            # An old export carries sync markers as notes; its source says if they're cut.
            notes = _without_sync_marker(
                row.get("Notes", "").strip() or None,
                source=row.get("Source", "").strip() or None,
            )

            # Check for duplicates if requested. NUMERIC(10,1); no source (T-19).
            if (
                skip_duplicates
                and await matcher.take(
                    db,
                    HoursRecord,
                    HoursRecord.vin == vin,
                    HoursRecord.date == date,
                    _same_figure(HoursRecord.engine_hours, engine_hours),
                )
                is not None
            ):
                import_result.add_skip()
                continue

            # Create record — always a manual reading (see docstring).
            record = HoursRecord(
                vin=vin,
                date=date,
                engine_hours=engine_hours,
                notes=notes,
                source="manual",
            )
            # A savepoint per row. Leaving it flushes the insert, so a row the
            # database rejects rolls back alone instead of failing the whole
            # upload at the final commit (production sessions do not autoflush).
            async with db.begin_nested():
                db.add(record)
            import_result.add_success()

        except _ImportBoundError as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("Hours import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid hours record data"))

    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/warranties/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_warranties_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import warranties from CSV file."""
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV. Read through the unit machinery rather than a
    # bare DictReader: `Mileage Limit` is unit-bearing, so the file's own
    # marker decides whether the number is km or miles. A plain reader cannot
    # see a tokenised header at all, and would silently store miles as km.
    csv_data = await validate_csv_upload(file)
    rows, units = _read_csv_with_units(csv_data, (MILEAGE_LIMIT_DISTANCE,))

    await lock_vehicle_for_write(db, vin)
    matcher = await _DuplicateMatcher.before_import(db, WarrantyRecord)
    has_mileage_limit = units.column(DISTANCE) is not None

    import_result = ImportResult()

    for row_num, row in enumerate(rows, start=2):
        try:
            provider = row.get("Provider", "").strip() or None
            warranty_type = row.get("Type", "").strip() or None
            # `Coverage` is the pre-v3.3.0 spelling. Both are read so a file
            # exported before this release still imports rather than coming
            # back 200 with every row blamed on the user's file.
            coverage_details = (
                row.get("Coverage Details", "") or row.get("Coverage", "")
            ).strip() or None
            policy_number = row.get("Policy Number", "").strip() or None
            start_date = parse_date(row.get("Start Date", ""))
            end_date = parse_date(row.get("End Date", ""))
            mileage_limit_km = _canonical_cell(units, row, DISTANCE)
            with _bounds_in_file_terms(row, mileage_limit_km=_unit_column(units, DISTANCE)):
                _within_api_bounds(WarrantyRecordCreate, mileage_limit_km=mileage_limit_km)
            notes = row.get("Notes", "").strip() or None

            # Check for duplicates if requested. A key part is compared only
            # when the file has its column (T-16): DictReader gives every row
            # each header key, so `in row` is a header check.
            if skip_duplicates and start_date and warranty_type:
                key = [
                    WarrantyRecord.warranty_type == warranty_type,
                    _text_matches(WarrantyRecord.provider, provider),
                    WarrantyRecord.start_date == start_date,
                ]
                if "End Date" in row:
                    key.append(_matches(WarrantyRecord.end_date, end_date))
                if "Policy Number" in row:
                    key.append(_text_matches(WarrantyRecord.policy_number, policy_number))
                if has_mileage_limit:
                    key.append(
                        _converted_value_matches(
                            WarrantyRecord.mileage_limit_km,
                            mileage_limit_km,
                            KM_STEP,
                            converted=units.converts(DISTANCE),
                            stored_before_import=(
                                WarrantyRecord.id <= matcher.last_id(WarrantyRecord)
                            ),
                        )
                    )
                if (
                    await matcher.take(db, WarrantyRecord, WarrantyRecord.vin == vin, *key)
                    is not None
                ):
                    import_result.add_skip()
                    continue

            # Create record
            record = WarrantyRecord(
                vin=vin,
                provider=provider,
                warranty_type=warranty_type,
                policy_number=policy_number,
                coverage_details=coverage_details,
                start_date=start_date,
                end_date=end_date,
                mileage_limit_km=mileage_limit_km,
                notes=notes,
            )
            # A savepoint per row. Without it the INSERT is only attempted at
            # the commit below, which is outside this handler: a CHECK
            # violation would escape the route as a 500 and discard every
            # valid row in the file along with the bad one.
            async with db.begin_nested():
                db.add(record)
            import_result.add_success()

        except _ImportBoundError as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("Import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid record data"))

    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/insurance/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_insurance_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import insurance records from CSV file."""
    vehicle = await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV
    csv_data = await validate_csv_upload(file)
    csv_reader, fields = _read_mygarage_csv(csv_data)
    # The household file lists every policy in the house. Imported here it'd
    # put all of them on this one vehicle.
    if fields and "Vehicle" in fields:
        raise HTTPException(
            status_code=400, detail="This is a household export; import per vehicle"
        )

    # The actor and the owner before the vehicle, the order an account delete takes them.
    await lock_vehicle_after_users(db, vehicle, current_user, [])
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    import_result = ImportResult()

    access = await InsuranceService(db).access_for(current_user)

    for row_num, row in enumerate(csv_reader, start=2):
        try:
            record = {
                "provider": row.get("Provider", ""),
                "policy_number": row.get("Policy Number", ""),
                "policy_type": row.get("Type", "").strip() or None,
                "start_date": parse_date(row.get("Start Date", "")),
                "end_date": parse_date(row.get("End Date", "")),
                "premium": parse_decimal(row.get("Premium", "")),
                "premium_frequency": row.get("Premium Frequency", "").strip() or None,
                "deductible": parse_decimal(row.get("Deductible", "")),
                "no_claims_class": row.get("No-Claims Class", "").strip() or None,
                "notes": row.get("Notes", "").strip() or None,
            }
            # The flat file has one Coverage Limits column: converted whole,
            # the way migration 108 converts the column it replaced.
            _merge_converted(record, row.get("Coverage Limits", "").strip() or None)
            with _bounds_in_file_terms(row, premium_share="Premium", deductible="Deductible"):
                imported = await _import_insurance_row(
                    db,
                    access,
                    vin,
                    record,
                    skip_duplicates,
                )
            if imported:
                import_result.add_success()
            else:
                import_result.add_skip()
        except (_InsuranceRowError, _ImportBoundError) as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("Import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid record data"))

    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/tax/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_tax_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import tax records from CSV file."""
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV
    csv_data = await validate_csv_upload(file)
    csv_reader, _fields = _read_mygarage_csv(csv_data)

    await lock_vehicle_for_write(db, vin)
    matcher = await _DuplicateMatcher.before_import(db, TaxRecord)

    import_result = ImportResult()

    for row_num, row in enumerate(csv_reader, start=2):
        try:
            # TaxRecord has `date`, `tax_type`, `amount`, `renewal_date`,
            # `notes`. This importer previously read `Year`, `Paid Date`,
            # `Due Date` and `Jurisdiction` and constructed with four
            # attributes the model does not have, so no tax record has ever
            # imported. The export writes `Date` and `Renewal Date`; the two
            # halves now share one vocabulary.
            record_date = parse_date(row.get("Date", "")) or parse_date(row.get("Paid Date", ""))
            # #211 — a code, or a pre-146 display string, means its code; a
            # type this version does not know is filed under `other` rather
            # than failing the row (the amount and date are the record).
            tax_type = normalize_tax_type(row.get("Type", ""))
            if tax_type is not None and not is_tax_type(tax_type):
                logger.warning(
                    "Tax CSV row %d: unknown type %s imported as 'other'",
                    row_num,
                    sanitize_for_log(tax_type),
                )
                tax_type = "other"
            amount = parse_decimal(row.get("Amount", ""))
            with _bounds_in_file_terms(row, amount="Amount"):
                _within_api_bounds(TaxRecordCreate, amount=amount)
            renewal_date = parse_date(row.get("Renewal Date", "")) or parse_date(
                row.get("Due Date", "")
            )
            notes = row.get("Notes", "").strip() or None

            # Check for duplicates if requested. A key part is compared only
            # when the file has its column (T-16): DictReader gives every row
            # each header key, so `in row` is a header check.
            if skip_duplicates and record_date:
                key = [TaxRecord.date == record_date, _matches(TaxRecord.tax_type, tax_type)]
                if "Amount" in row:
                    key.append(_money_matches(TaxRecord.amount, amount))
                if "Renewal Date" in row or "Due Date" in row:
                    key.append(_matches(TaxRecord.renewal_date, renewal_date))
                if await matcher.take(db, TaxRecord, TaxRecord.vin == vin, *key) is not None:
                    import_result.add_skip()
                    continue

            # Create record
            record = TaxRecord(
                vin=vin,
                date=record_date,
                tax_type=tax_type,
                amount=amount,
                renewal_date=renewal_date,
                notes=notes,
            )
            # A savepoint per row. Without it the INSERT is only attempted at
            # the commit below, which is outside this handler: a CHECK
            # violation would escape the route as a 500 and discard every
            # valid row in the file along with the bad one.
            async with db.begin_nested():
                db.add(record)
            import_result.add_success()

        except _ImportBoundError as e:
            import_result.add_error(row_num, e.reason)
        except Exception as e:
            logger.error("Import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid record data"))

    await db.commit()

    return import_result.to_dict()


@router.post("/vehicles/{vin}/notes/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_notes_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import notes from CSV file."""
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    # Validate and parse CSV
    csv_data = await validate_csv_upload(file)
    csv_reader, _fields = _read_mygarage_csv(csv_data)

    await lock_vehicle_for_write(db, vin)
    matcher = await _DuplicateMatcher.before_import(db, Note)

    import_result = ImportResult()

    for row_num, row in enumerate(csv_reader, start=2):
        try:
            date = parse_date(row.get("Date", ""))
            title = row.get("Title", "").strip() or None
            content = row.get("Content", "").strip() or None

            # Check for duplicates if requested. A key part is compared only
            # when the file has its column (T-16): DictReader gives every row
            # each header key, so `in row` is a header check.
            if skip_duplicates and date:
                key = [Note.date == date]
                if "Title" in row:
                    key.append(_text_matches(Note.title, title))
                if "Content" in row:
                    key.append(_matches(Note.content, content))
                if await matcher.take(db, Note, Note.vin == vin, *key) is not None:
                    import_result.add_skip()
                    continue

            # Create record
            record = Note(vin=vin, date=date, title=title, content=content)
            # A savepoint per row. Without it the INSERT is only attempted at
            # the commit below, which is outside this handler: a CHECK
            # violation would escape the route as a 500 and discard every
            # valid row in the file along with the bad one.
            async with db.begin_nested():
                db.add(record)
            import_result.add_success()

        except Exception as e:
            logger.error("Import row %d failed: %s", row_num, sanitize_for_log(e))
            import_result.add_error(row_num, _unexpected_reason(e, "Invalid record data"))

    await db.commit()

    return import_result.to_dict()


def _fuel_price_column(units: CsvUnitContext, basis: str | None) -> _FileColumn | None:
    """The fuel price column in its own unit, which depends on what it's per."""
    header = units.column(PRICE_PER_VOLUME)
    if header is None:
        return None
    try:
        per_one = units.price_to_canonical(Decimal(1), basis)
    except ValueError:  # per_weight with no Tank Size, refused before this
        return None
    if per_one is None:
        return None
    return _FileColumn(header, lambda value: value / per_one)


#: What a tire CSV's Status column may say.
_TIRE_STATUSES = ("mounted", "stored", "retired")
#: Columns only the tire export has, matched without their unit. A tire file
#: needs one: Brand alone isn't enough, the DEF export has a Brand column too.
#: A test reads every export's headers to keep these the tire export's alone.
_TIRE_ONLY_NAMES = frozenset(
    {"size", "dot", "tread depth", "min tread", "pressure", "retired on", "position"}
)
#: Every column the tire import knows. A row with something in any of them is a tire.
_TIRE_CELL_NAMES = _TIRE_ONLY_NAMES | {
    "brand",
    "model",
    "set",
    "status",
    "storage location",
    "notes",
}


def _column_name(header: str) -> str:
    """A header as the tire import compares it: folded, and without the
    `(unit)` a measurement column carries."""
    folded = fold_header(header)
    open_paren = folded.rfind(" (")
    return folded[:open_paren] if folded.endswith(")") and open_paren > 0 else folded


@dataclass(frozen=True)
class _TireCsvRow:
    """One tire row, checked and ready to write."""

    row_num: int
    columns: dict[str, Any]
    set_name: str | None
    mounted: bool


def _text_length(column: InstrumentedAttribute[Any]) -> int:
    """How many characters a String(n) column holds, read off the model."""
    column_type = column.type
    if not isinstance(column_type, String) or column_type.length is None:
        raise TypeError(f"{column} is not a String(n) column")
    return column_type.length


def _tire_text(row: dict[str, Any], header: str, column: InstrumentedAttribute[Any]) -> str | None:
    """A text cell, stripped, blank as None, no longer than its column."""
    return _within_length((row.get(header) or "").strip() or None, header, _text_length(column))


def _unit_figure(
    units: CsvUnitContext, row: Mapping[str, Any], quantity: str, name: str
) -> Decimal | None:
    """A unit cell in canonical storage, whatever unit its header names; `name` when it's no number."""
    try:
        return _canonical_cell(units, row, quantity)
    except _RowError:
        raise
    except ValueError as e:
        raise _RowError(f"{name} is not a number") from e


def _parse_tire_row(
    units: CsvUnitContext, row: dict[str, Any], row_num: int, tire_columns: Sequence[str]
) -> _TireCsvRow | None:
    """Check one tire row without touching the session. A bad cell raises a row
    error; a row with nothing in any of the file's `tire_columns` is None,
    skipped without a word.

    The file's header already says it's tires, so a tire with a blank sidewall
    (only a tread or a note, say) still imports, as its own export writes it.
    """
    if all(_is_blank(row.get(header)) for header in tire_columns):
        return None
    status = _in_vocabulary(
        (row.get("Status") or "").strip().lower() or None, "Status", _TIRE_STATUSES
    )
    try:
        retired_on = parse_date(row.get("Retired On") or "")
    except ValueError as e:
        raise _RowError("Retired On is not a valid date") from e
    if status == "retired" and retired_on is None:
        raise _RowError("Retired On is required for a retired tire")
    if retired_on is not None and status in ("mounted", "stored"):
        raise _RowError(f"Retired On is set but Status is {status}")

    tread = _unit_figure(units, row, TREAD_DEPTH, "Tread Depth")
    min_tread = _unit_figure(units, row, MIN_TREAD, "Min Tread")
    pressure = _unit_figure(units, row, PRESSURE, "Pressure")
    with _bounds_in_file_terms(
        row,
        tread_depth_mm=_unit_column(units, TREAD_DEPTH),
        min_tread_mm=_unit_column(units, MIN_TREAD),
        pressure_kpa=_unit_column(units, PRESSURE),
    ):
        _within_api_bounds(
            TireCreate, tread_depth_mm=tread, min_tread_mm=min_tread, pressure_kpa=pressure
        )

    columns: dict[str, Any] = {
        "brand": _tire_text(row, "Brand", Tire.brand),
        "model_name": _tire_text(row, "Model", Tire.model_name),
        "size": _tire_text(row, "Size", Tire.size),
        "dot_code": _tire_text(row, "DOT", Tire.dot_code),
        "storage_location": _tire_text(row, "Storage Location", Tire.storage_location),
        "retired_on": retired_on,
        "tread_depth_mm": tread,
        "pressure_kpa": pressure,
        "notes": (row.get("Notes") or "").strip() or None,
    }
    # Blank or no column takes the 2.0 a new tire gets anywhere else, so it
    # still raises a low-tread reminder once it's mounted.
    if min_tread is not None:
        columns["min_tread_mm"] = min_tread
    return _TireCsvRow(
        row_num=row_num,
        columns=columns,
        set_name=_tire_text(row, "Set", TireSet.name),
        mounted=status == "mounted",
    )


async def _tire_set_named(db: AsyncSession, vin: str, name: str) -> TireSet:
    """The vehicle's set called `name`, the oldest if there are several, else a new one."""
    found = (
        (
            await db.execute(
                select(TireSet)
                .where(TireSet.vin == vin, TireSet.name == name)
                .order_by(TireSet.id)
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    return found if found is not None else await add_tire_set(db, vin, name)


@router.post("/vehicles/{vin}/tires/csv")
@limiter.limit(settings.rate_limit_uploads)
async def import_tires_csv(
    request: Request,
    vin: str,
    file: UploadFile = File(...),
    skip_duplicates: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Import tires from CSV, one per row, every one into storage.

    A row marked mounted comes in stored, with a warning; mount history and
    readings aren't in the file, the JSON backup carries those. A Set cell
    files the tire into the vehicle's oldest set of that name, made the first
    time a row that imports needs it. Every row is checked before anything is
    written, then the file goes in as one transaction, so a failure partway
    leaves nothing behind.
    """
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    csv_data = await validate_csv_upload(file)
    rows, fieldnames = _read_mygarage_csv(csv_data)
    # An odometer, fuel or DEF file would otherwise come in as a row of tires.
    if not any(_column_name(header) in _TIRE_ONLY_NAMES for header in CsvHeaders(fieldnames or ())):
        raise HTTPException(
            status_code=400,
            detail=(
                "This isn't a tire CSV: it needs a Size, DOT, Tread Depth, Min Tread, "
                "Pressure, Retired On or Position column"
            ),
        )
    units = build_csv_unit_context(
        fieldnames, rows, (TIRE_TREAD_DEPTH, TIRE_MIN_TREAD, TIRE_PRESSURE)
    )

    # The unit columns are filled on every exported row, and a row's spare
    # cells past the header have no name: neither says there's a tire.
    tire_columns = [
        header
        for header in CsvHeaders(fieldnames or ())
        if _column_name(header) in _TIRE_CELL_NAMES
    ]

    await lock_vehicle_for_write(db, vin)
    matcher = await _DuplicateMatcher.before_import(db, Tire)

    import_result = ImportResult()
    checked: list[_TireCsvRow] = []
    for row_num, row in enumerate(rows, start=2):
        try:
            parsed = _parse_tire_row(units, row, row_num, tire_columns)
        except _RowError as e:
            import_result.add_error(row_num, e.reason)
            continue
        if parsed is not None:
            checked.append(parsed)

    # No savepoints and no catch: anything that fails from here escapes, the
    # request's rollback takes every set and tire with it, and it's a 500.
    for tire_row in checked:
        fields = tire_row.columns
        # One to one on what's printed on the sidewall: two stored
        # matches soak up two of four identical rows, and the rest import.
        # A retired tire only stands for a retired row, and a kept one for a
        # kept row, so an old retired set can't swallow its replacements.
        if (
            skip_duplicates
            and await matcher.take(
                db,
                Tire,
                Tire.vin == vin,
                Tire.retired_on.is_not(None)
                if fields["retired_on"] is not None
                else Tire.retired_on.is_(None),
                _text_matches(Tire.dot_code, fields["dot_code"]),
                _text_matches(Tire.brand, fields["brand"]),
                _text_matches(Tire.model_name, fields["model_name"]),
                _text_matches(Tire.size, fields["size"]),
            )
            is not None
        ):
            import_result.add_skip()
            continue
        if tire_row.set_name is not None:
            tire_set = await _tire_set_named(db, vin, tire_row.set_name)
            fields = {**fields, "set_id": tire_set.id}
        await add_stored_tire(db, vin, fields)
        if tire_row.mounted:
            import_result.add_warning(tire_row.row_num, "was mounted, imported into storage")
        import_result.add_success()
    if import_result.success_count:
        await keep_wheel_tabs(db, vin)
    await db.commit()

    return import_result.to_dict()
