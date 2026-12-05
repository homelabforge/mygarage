"""Service visits and line items: the CSV row, the visit key, the total and the write."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false, reportUnusedClass=false

from collections import Counter
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date as date_type
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, selectinload

from app.models import (
    ServiceLineItem,
    ServiceVisit,
)
from app.models._types import ScaledNumeric
from app.models.supply import SupplyUsage
from app.models.vendor import Vendor
from app.routes.import_data._common import (
    _INSPECTION_RESULTS,
    _INSPECTION_SEVERITIES,
    _SERVICE_CATEGORIES,
    VALID_SERVICE_CATEGORIES,
    _blank_to_none,
    _bounds_in_file_terms,
    _ImportBoundError,
    _in_vocabulary,
    _json_bool,
    _json_decimal,
    _json_text,
    _RowError,
    _unit_column,
    _within_api_bounds,
    _within_length,
    parse_date,
    parse_decimal,
)
from app.routes.import_data._matching import (
    _MONEY_STEP,
    _at_scale,
    _canonical_cell,
    _column_step,
    _money_matches,
    _text_matches,
)
from app.schemas._money import MONEY_MAX
from app.schemas.maintenance import validate_maintenance_type
from app.schemas.service_visit import (
    ServiceLineItemCreate,
    ServiceVisitCreate,
)
from app.utils.csv_units import (
    DISTANCE,
    CsvUnitContext,
)
from app.utils.maintenance_types import classify, resolve_type
from app.utils.money_fits import too_large

#: What a dropped recall or warranty link says, after the item it's on.
_LINK_DROPPED = "so it was saved without the link"


@dataclass(frozen=True)
class _ItemLinks:
    """A line item's recall and warranty, as places in the file's lists (Task 8).

    `dropped` says why a link the item carried won't be restored. The route
    sets the links once both lists are in.
    """

    recall: int | None = None
    warranty: int | None = None
    dropped: tuple[str, ...] = ()


def _item_links(position: int, item: Mapping[str, Any], flags: Mapping[str, bool]) -> _ItemLinks:
    """The item's recall and warranty indexes. A bad one or one with its flag off drops,
    with a reason, so the visit still comes in."""
    found: dict[str, int | None] = {}
    dropped: list[str] = []
    for kind in ("recall", "warranty"):
        index = item.get(kind)
        found[kind] = None
        if index is None:
            continue
        if not flags[kind]:
            dropped.append(
                f"line item {position}: {kind} is set but is_{kind} is false, {_LINK_DROPPED}"
            )
        elif isinstance(index, bool) or not isinstance(index, int) or index < 0:
            dropped.append(
                f"line item {position}: {kind} must be the index of a {kind} in this file, "
                f"{_LINK_DROPPED}"
            )
        else:
            found[kind] = index
    return _ItemLinks(found["recall"], found["warranty"], tuple(dropped))


def _line_item_from_json(
    position: int, item: Any, count: int
) -> tuple[dict[str, Any], int | None, _ItemLinks]:
    """One v9 line item's columns, the index of the item that triggered it, and its
    recall and warranty links.

    The API's rules re-applied (R2); a row error names the item by `position`.
    """
    try:
        if not isinstance(item, Mapping):
            raise _RowError("must be an object")
        item = cast(Mapping[str, Any], item)
        description = _json_text(item, "description")
        if description is None:
            raise _RowError("description is missing")
        notes = _json_text(item, "notes")
        cost = _json_decimal(item, "cost")
        _within_api_bounds(ServiceLineItemCreate, cost=cost)
        category = _in_vocabulary(
            _blank_to_none(item.get("category")), "category", _SERVICE_CATEGORIES
        )
        inspection_result = _in_vocabulary(
            _blank_to_none(item.get("inspection_result")), "inspection_result", _INSPECTION_RESULTS
        )
        inspection_severity = _in_vocabulary(
            _blank_to_none(item.get("inspection_severity")),
            "inspection_severity",
            _INSPECTION_SEVERITIES,
        )
        try:
            maintenance_type = validate_maintenance_type(
                _blank_to_none(item.get("maintenance_type"))
            )
        except (ValueError, TypeError) as e:
            raise _RowError(
                "maintenance_type must be a lowercase snake_case code (2-50 chars)"
            ) from e
        link = item.get("triggered_by_inspection")
        if link is not None and (
            isinstance(link, bool)
            or not isinstance(link, int)
            or link not in range(count)
            or link == position
        ):
            raise _RowError(
                "triggered_by_inspection must be the index of another line item in this visit"
            )
        is_recall = _json_bool(item, "is_recall", default=False)
        is_warranty = _json_bool(item, "is_warranty", default=False)
    except _RowError as e:
        raise _RowError(f"line item {position}: {e.reason}") from e
    columns = {
        "description": description,
        "category": category,
        "maintenance_type": resolve_type(maintenance_type, description),
        "cost": cost,
        "notes": notes,
        "is_inspection": bool(item.get("is_inspection", False)),
        "inspection_result": inspection_result,
        "inspection_severity": inspection_severity,
        "is_recall": is_recall,
        "is_warranty": is_warranty,
    }
    links = _item_links(position, item, {"recall": is_recall, "warranty": is_warranty})
    return columns, link, links


@dataclass(frozen=True)
class _ServiceCsvRow:
    """One service CSV row: its visit's columns and its own line item."""

    row_num: int
    visit_number: str | None
    date: date_type
    category: str | None
    odometer_km: Decimal | None
    engine_hours: Decimal | None
    vendor_name: str | None
    tax_amount: Decimal | None
    shop_supplies: Decimal | None
    misc_fees: Decimal | None
    insurance_claim_number: str | None
    invoice_number: str | None
    po_number: str | None
    work_order_number: str | None
    split_notes: bool  # the file has Item Notes and Visit Notes (v8)
    visit_notes: str | None
    item_notes: str | None  # a v<=7 file's one Notes cell lands here and in visit_notes
    description: str | None
    cost: Decimal | None
    has_item: bool

    @property
    def group(self) -> tuple[Any, ...]:
        """The visit the row belongs to: its number, else what one visit's rows share."""
        if self.visit_number:
            return ("visit", self.visit_number)
        # Hours too: an hours-only vehicle has no odometer to tell two same-day visits apart.
        return (
            "shared",
            self.date,
            self.odometer_km,
            self.engine_hours,
            self.vendor_name,
            self.category,
        )


#: What a v8 export repeats on each of a visit's rows, as (attribute, column).
_VISIT_FIELDS: tuple[tuple[str, str], ...] = (
    ("date", "Date"),
    ("category", "Category"),
    ("odometer_km", "Odometer"),
    ("engine_hours", "Engine Hours"),
    ("vendor_name", "Vendor"),
    ("tax_amount", "Tax"),
    ("shop_supplies", "Shop Supplies"),
    ("misc_fees", "Misc Fees"),
    ("insurance_claim_number", "Insurance Claim"),
    ("invoice_number", "Invoice #"),
    ("po_number", "PO #"),
    ("work_order_number", "WO #"),
    ("visit_notes", "Visit Notes"),
)


def _visit_disagreement(group: list[_ServiceCsvRow]) -> str | None:
    """Why one Visit's rows can't be one visit, or None when they agree.

    Only a Visit-numbered group is checked. An older file groups its rows by
    date, odometer, hours, vendor and category, and has no visit-only columns.
    Values compare as parsed, so 1000 and 1000.00 agree.
    """
    first = group[0]
    if not first.visit_number:
        return None
    for attribute, column in _VISIT_FIELDS:
        # One Notes column holds each row's item note, and the writer sorts those out (T-13).
        if attribute == "visit_notes" and not first.split_notes:
            continue
        expected = getattr(first, attribute)
        for row in group[1:]:
            if getattr(row, attribute) != expected:
                return (
                    f"Visit {first.visit_number}: rows {row.row_num} and {first.row_num} "
                    f"disagree on {column}"
                )
    return None


def _parse_service_row(
    row_num: int, row: Mapping[str, Any], units: CsvUnitContext
) -> _ServiceCsvRow:
    """One service CSV row read and held to the API's bounds; a row error says what's wrong."""

    def text(column: str) -> str | None:
        # The formula quote is already off (`_read_mygarage_csv`, T-21).
        return (row.get(column) or "").strip() or None

    date = parse_date(row.get("Date") or "")
    if not date:
        raise _RowError("Date is required")

    # Parse optional fields; accept both old and new header names
    raw_category = text("Category")
    service_type = text("Service Type")
    raw_description = text("Description")

    # "Category" maps to service_category if valid; "Service Type" is the description
    if raw_category and raw_category in VALID_SERVICE_CATEGORIES:
        category = raw_category
    elif service_type and service_type in VALID_SERVICE_CATEGORIES:
        category = service_type
    else:
        category = None

    # Distance arrives as a v6 token header (`Odometer (mi)`), as
    # `Odometer (km)`, or as legacy v2 `Mileage` in miles. `units`
    # already resolved which, from the file and nothing else.
    odometer_km = _canonical_cell(units, row, DISTANCE)
    # Engine-hours: hour-metered vehicles (ATVs, side-by-sides, equipment).
    # Dimensionless, no unit conversion (never present in legacy v2 CSVs).
    engine_hours = parse_decimal(row.get("Engine Hours") or "")
    cost = parse_decimal(row.get("Cost") or "")
    tax_amount = parse_decimal(row.get("Tax") or "")
    shop_supplies = parse_decimal(row.get("Shop Supplies") or "")
    misc_fees = parse_decimal(row.get("Misc Fees") or "")
    with _bounds_in_file_terms(
        row,
        odometer_km=_unit_column(units, DISTANCE),
        engine_hours="Engine Hours",
        tax_amount="Tax",
        shop_supplies="Shop Supplies",
        misc_fees="Misc Fees",
        cost="Cost",
    ):
        _within_api_bounds(
            ServiceVisitCreate,
            odometer_km=odometer_km,
            engine_hours=engine_hours,
            tax_amount=tax_amount,
            shop_supplies=shop_supplies,
            misc_fees=misc_fees,
        )
        _within_api_bounds(ServiceLineItemCreate, cost=cost)

    split_notes = "Item Notes" in row or "Visit Notes" in row
    if split_notes:
        item_notes = text("Item Notes")
        visit_notes = text("Visit Notes")
    else:
        item_notes = visit_notes = text("Notes")
    return _ServiceCsvRow(
        row_num=row_num,
        visit_number=(row.get("Visit") or "").strip() or None,
        date=date,
        category=category,
        odometer_km=odometer_km,
        engine_hours=engine_hours,
        vendor_name=text("Vendor") or text("Vendor Name"),
        tax_amount=tax_amount,
        shop_supplies=shop_supplies,
        misc_fees=misc_fees,
        # Capped at the column, or PG refuses what SQLite keeps.
        insurance_claim_number=_within_length(text("Insurance Claim"), "Insurance Claim", 50),
        # Not in the dedupe key (D7): an older file lacks them.
        invoice_number=_within_length(text("Invoice #"), "Invoice #", 50),
        po_number=_within_length(text("PO #"), "PO #", 50),
        work_order_number=_within_length(text("WO #"), "WO #", 50),
        split_notes=split_notes,
        visit_notes=visit_notes,
        item_notes=item_notes,
        # Use service_type or raw_category as description fallback
        description=raw_description or service_type or raw_category,
        cost=cost,
        # In v8 a row with no item cells is a visit with no line items, the
        # one row the export writes for one. An older file has no such row.
        has_item=(
            not split_notes
            or raw_description is not None
            or cost is not None
            or item_notes is not None
        ),
    )


async def _vendor_id_for(db: AsyncSession, name: str | None) -> int | None:
    """The vendor called `name`, made when there's none yet; None for no name."""
    if not name:
        return None
    vendor = (
        (await db.execute(select(Vendor).where(Vendor.name == name).limit(1))).scalars().first()
    )
    if vendor is None:
        vendor = Vendor(name=name)
        db.add(vendor)
        await db.flush()
    return vendor.id


def _visit_fee_key(row: _ServiceCsvRow, header: Container[str]) -> list[ColumnElement[bool]]:
    """A visit's own amounts and claim number as match conditions; 0 and NULL alike.

    Without them two visits that differ only in tax match the same stored
    visit, and the first spends it (Codex R2). Each only when the sheet has
    its column (T-16, F-3): a hand-made sheet can carry Tax and no claim.
    """
    return [
        condition
        for column, condition in (
            ("Tax", _money_matches(ServiceVisit.tax_amount, row.tax_amount)),
            ("Shop Supplies", _money_matches(ServiceVisit.shop_supplies, row.shop_supplies)),
            ("Misc Fees", _money_matches(ServiceVisit.misc_fees, row.misc_fees)),
            (
                "Insurance Claim",
                _text_matches(ServiceVisit.insurance_claim_number, row.insurance_claim_number),
            ),
        )
        if column in header
    ]


#: What `_same_visit` reads off a stored visit, down to the supply each item used.
_VISIT_MATCH_LOADS = (
    selectinload(ServiceVisit.vendor),
    selectinload(ServiceVisit.line_items)
    .selectinload(ServiceLineItem.supply_usages)
    .selectinload(SupplyUsage.supply),
)


#: What else tells two line items apart: the work's category and how an
#: inspection came out (R1-H1). Notes are commentary, like a visit's, and
#: maintenance_type follows the classifier, which grows between versions.
_ITEM_KEY_FIELDS = ("category", "is_inspection", "inspection_result", "inspection_severity")


def _item_key_value(field: str, value: Any) -> Any:
    """One of `_ITEM_KEY_FIELDS` as the key reads it: a NULL flag is False, blank text None."""
    return bool(value) if field == "is_inspection" else _blank_to_none(value)


def _item_counts(keys: Iterable[tuple[Any, ...]]) -> Counter[tuple[Any, ...]]:
    """(description, cost, *rest) keys as counts, the cost at the cent, a missing one as 0 (v7 wrote $0 blank).

    The cent is the column's scale; a stored row reads back at it through the ORM (T-20).
    """
    # The description is trimmed on both sides: the CSV import strips its cell,
    # and the API keeps a stored one's spaces (Q-3).
    return Counter(
        (
            _blank_to_none(description.strip()) if isinstance(description, str) else description,
            _at_scale(cost, _MONEY_STEP) or Decimal(0),
            *rest,
        )
        for description, cost, *rest in keys
    )


#: Each usage figure's column step, so the file's figure and the stored one round alike (T-20).
_USAGE_STEPS = (
    _column_step(SupplyUsage.quantity),
    _column_step(SupplyUsage.unit_cost_snapshot),
    _column_step(SupplyUsage.cost_snapshot),
)


#: One usage as `usage_counts` reads it: name, part number, unit type,
#: quantity, unit cost, cost, and whether that cost is an estimate.
UsageEntry = tuple[str, str | None, str, Decimal | None, Decimal | None, Decimal | None, bool]


@dataclass(frozen=True)
class UsageCounts:
    """One line item's usages as an order-free multiset, and which are estimates.

    `counts` holds each (name, part number, unit type, quantity, unit cost,
    cost) key and how many usages have it; `estimated` how many of those are
    priced at an estimate (#307). The flag rides beside the key, not in it, so
    `_USAGE_COST` and `_USAGE_NAMED_BY` keep their places (D7). It still counts
    toward equality: two twin items that differ only in it stay two keys in an
    item Counter, each with its own flags.
    """

    counts: frozenset[tuple[tuple[Any, ...], int]]
    estimated: frozenset[tuple[tuple[Any, ...], int]]


def usage_counts(entries: Iterable[UsageEntry]) -> UsageCounts:
    """One line item's usages as an order-free multiset (`UsageCounts`).

    No volume unit: it's how the supply shows, and the quantity is canonical.
    A blank part number reads as none, as the file's does.
    """
    keyed = [
        (
            (
                name,
                _blank_to_none(part_number),
                unit_type,
                *(
                    _at_scale(value, step)
                    for value, step in zip((quantity, unit_cost, cost), _USAGE_STEPS, strict=True)
                ),
            ),
            estimated,
        )
        for name, part_number, unit_type, quantity, unit_cost, cost, estimated in entries
    ]
    counts = Counter(key for key, _estimated in keyed)
    estimates = Counter(key for key, estimated in keyed if estimated)
    return UsageCounts(frozenset(counts.items()), frozenset(estimates.items()))


#: A usage key's cost snapshot, and the fields before it that name the usage:
#: name, part number, unit type, quantity.
_USAGE_COST = 5
_USAGE_NAMED_BY = 4


def _usages_match(file: UsageCounts, stored: UsageCounts) -> bool:
    """Whether a stored item's usages are the file's; one with no cost or an estimate at any price.

    A usage exported before its supply had a cost gets priced once it has one
    (#301: migration 161, or the import's own pass), so the stored row reads
    priced while the file still says unpriced. An estimate moves too: it
    settles once a purchase on or before its visit is in, and deleting a
    receipt can put it back (#307). So when either side is an estimate it
    takes any price, and the stored row stays as it is (D7). Everything else
    needs its exact match, and a file usage takes its own price before a
    stored estimate, which could stand in for any price.
    """
    file_estimated = Counter(dict(file.estimated))
    stored_estimated = Counter(dict(stored.estimated))
    # Stored usages a frozen file usage has to meet at its price, and the
    # stored estimates by supply and quantity.
    left = Counter(dict(stored.counts)) - stored_estimated
    stand_ins: Counter[tuple[Any, ...]] = Counter()
    for key, count in stored_estimated.items():
        stand_ins[key[:_USAGE_NAMED_BY]] += count
    any_price: Counter[tuple[Any, ...]] = Counter()
    for key, count in file.counts:
        named = key[:_USAGE_NAMED_BY]
        if key[_USAGE_COST] is None:
            any_price[named] += count
            continue
        any_price[named] += file_estimated[key]
        frozen = count - file_estimated[key]
        taken = min(frozen, left[key])
        left[key] -= taken
        short = frozen - taken
        if short > stand_ins[named]:
            return False
        stand_ins[named] -= short
    rest: Counter[tuple[Any, ...]] = Counter()
    for key, count in left.items():
        rest[key[:_USAGE_NAMED_BY]] += count
    rest.update(stand_ins)
    return +rest == +any_price


def _items_match(file: Counter[tuple[Any, ...]], stored: Counter[tuple[Any, ...]]) -> bool:
    """File and stored item keys, each ending in its usages, paired one to one by `_usages_match`."""
    wanted = list(file.elements())
    have = list(stored.elements())
    if len(wanted) != len(have):
        return False
    # Which stored items each file item could be, worked out once.
    options = [
        [j for j, s in enumerate(have) if f[:-1] == s[:-1] and _usages_match(f[-1], s[-1])]
        for f in wanted
    ]
    holder: list[int | None] = [None] * len(have)

    def place(i: int, seen: set[int]) -> bool:
        # Augmenting paths: an item may take a stored one another holds if that
        # one can move. A visit has a handful of items.
        for j in options[i]:
            if j in seen:
                continue
            seen.add(j)
            current = holder[j]
            if current is None or place(current, seen):
                holder[j] = i
                return True
        return False

    return all(place(i, set()) for i in range(len(wanted)))


def _row_item_counts(group: list[_ServiceCsvRow]) -> Counter[tuple[Any, ...]]:
    """The line items a group of rows writes, as `_write_service_csv_visit` names them."""
    return _item_counts(
        (row.description or row.category or "Service", row.cost) for row in group if row.has_item
    )


def _same_visit(
    visit: ServiceVisit,
    *,
    vendor_name: str | None,
    check_vendor: bool,
    items: Counter[tuple[Any, ...]] | None,
    item_fields: Sequence[str] = (),
    compare_usages: bool = False,
) -> bool:
    """Whether a stored visit (vendor and items loaded) is the file's visit (R5).

    `items` None means the file doesn't carry them, so they aren't compared.
    `item_fields` are the `_ITEM_KEY_FIELDS` the file's items carry, in order.
    With `compare_usages`, each file item's key ends in its `usage_counts`, so
    each stored item's key gets its own (R1-H4).
    """
    if check_vendor and (visit.vendor.name if visit.vendor else None) != vendor_name:
        return False
    if items is None:
        return True
    stored = _item_counts(
        (
            i.description,
            i.cost,
            *(_item_key_value(f, getattr(i, f)) for f in item_fields),
            *([_stored_usage_counts(i)] if compare_usages else []),
        )
        for i in visit.line_items
    )
    return stored == items or (compare_usages and _items_match(items, stored))


def _stored_usage_counts(item: ServiceLineItem) -> UsageCounts:
    """A stored line item's `usage_counts`, its usages and their supplies loaded."""
    return usage_counts(
        (
            u.supply.name,
            u.supply.part_number,
            u.supply.unit_type,
            u.quantity,
            u.unit_cost_snapshot,
            u.cost_snapshot,
            u.cost_estimated,
        )
        for u in item.supply_usages
    )


def _as_stored(column: InstrumentedAttribute[Any], value: Decimal | None) -> Decimal | None:
    """`value` as `column` will store it: its own ScaledNumeric rounding."""
    column_type = column.type
    if not isinstance(column_type, ScaledNumeric):
        raise TypeError(f"{column} is not a ScaledNumeric column")
    return column_type.rounded(value)


def _visit_total(
    item_costs: Iterable[Decimal | None],
    tax_amount: Decimal | None,
    shop_supplies: Decimal | None,
    misc_fees: Decimal | None,
    usage_costs: Iterable[Decimal | None] = (),
) -> Decimal:
    """A written visit's total: its items' costs, the supplies they used and its fees.

    Each part is rounded the way its own column stores it before it's added, so
    the total is the sum of what's stored, not 20.01 for two items of 10.01 (Q-2).
    A row error past the largest amount the column holds, though each part fits.
    """
    parts = [
        *(_as_stored(ServiceLineItem.cost, cost) for cost in item_costs),
        # The app's own total counts each usage's cost snapshot too (K12).
        *(_as_stored(SupplyUsage.cost_snapshot, cost) for cost in usage_costs),
        _as_stored(ServiceVisit.tax_amount, tax_amount),
        _as_stored(ServiceVisit.shop_supplies, shop_supplies),
        _as_stored(ServiceVisit.misc_fees, misc_fees),
    ]
    total = sum((amount for amount in parts if amount is not None), Decimal(0))
    if total > MONEY_MAX:
        raise _ImportBoundError(too_large("The visit total"))
    return total


async def _write_service_csv_visit(
    db: AsyncSession, vin: str, group: list[_ServiceCsvRow]
) -> ServiceVisit:
    """One visit and its line items from a group of rows; the first row supplies the visit's columns."""
    first = group[0]
    if first.split_notes:
        visit_notes = first.visit_notes
        visit_took_notes = False
    else:
        # A v<=7 row's Notes were its item's, or the visit's when the item had
        # none, so the same Notes on every row are the visit's (T-13).
        visit_took_notes = len({row.item_notes for row in group}) == 1
        visit_notes = first.item_notes if visit_took_notes else None
    item_rows = [row for row in group if row.has_item]
    total_cost = _visit_total(
        (row.cost for row in item_rows), first.tax_amount, first.shop_supplies, first.misc_fees
    )

    visit = ServiceVisit(
        vin=vin,
        date=first.date,
        odometer_km=first.odometer_km,
        engine_hours=first.engine_hours,
        service_category=first.category or "Maintenance",
        vendor_id=await _vendor_id_for(db, first.vendor_name),
        tax_amount=first.tax_amount,
        shop_supplies=first.shop_supplies,
        misc_fees=first.misc_fees,
        insurance_claim_number=first.insurance_claim_number,
        invoice_number=first.invoice_number,
        po_number=first.po_number,
        work_order_number=first.work_order_number,
        notes=visit_notes,
        total_cost=total_cost,
    )
    db.add(visit)
    await db.flush()
    for row in item_rows:
        description = row.description or row.category or "Service"
        db.add(
            ServiceLineItem(
                visit_id=visit.id,
                description=description,
                maintenance_type=classify(description),
                # A blank cost stays blank (R2); it used to be written as 0.
                cost=row.cost,
                notes=None if visit_took_notes else row.item_notes,
            )
        )
    await db.flush()
    return visit
