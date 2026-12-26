"""What every importer shares: the router, the limiter, the row errors and the cell readers."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false, reportUnusedClass=false

import csv
import io
import operator
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import date as date_type
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any, TypedDict, get_args

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.schemas.financing import FinancingCategory
from app.schemas.service_visit import (
    InspectionResult,
    InspectionSeverity,
    ServiceCategory,
)
from app.schemas.tax import TaxType
from app.utils.csv_safe import unquote_csv_cell
from app.utils.csv_units import (
    PRICE_PER_VOLUME_QUANTITIES,
    CsvUnitContext,
    QuantitySpec,
    build_csv_unit_context,
    fold_header,
    volume_factor,
)
from app.utils.unit_adapters import ADAPTERS, InverseUnitAdapter

router = APIRouter(prefix="/api/import", tags=["import"])


#: The API's words for a visit's and a line item's category and an inspection's
#: result and severity (the CHECK lists, `models/service_visit.py` and
#: `models/service_line_item.py`).
_SERVICE_CATEGORIES: tuple[str, ...] = get_args(ServiceCategory)
# Valid service categories matching the ServiceVisit check constraint; the same
# list, so the two can't drift.
VALID_SERVICE_CATEGORIES = frozenset(_SERVICE_CATEGORIES)
_INSPECTION_RESULTS: tuple[str, ...] = get_args(InspectionResult)
_INSPECTION_SEVERITIES: tuple[str, ...] = get_args(InspectionSeverity)
_FINANCING_CATEGORIES: tuple[str, ...] = get_args(FinancingCategory)
_TAX_TYPES: tuple[str, ...] = get_args(TaxType)
#: TollTagCreate's statuses (schemas/toll.py:66-73); the column has no CHECK.
_TOLL_TAG_STATUSES = ("active", "inactive")
#: The check_warranty_type CHECK (models/warranty.py:48-51); the schema takes any string.
_WARRANTY_TYPES = (
    "Manufacturer",
    "Powertrain",
    "Extended",
    "Bumper-to-Bumper",
    "Emissions",
    "Corrosion",
    "Other",
)
limiter = Limiter(key_func=get_remote_address)


class _RowError(ValueError):
    """A row that cannot be imported, with a reason the user sees.

    Handlers send `e.reason`, not the exception itself: CodeQL reads any
    exception text in a response as a leaked stack trace, and the reason is
    always our own.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _InsuranceRowError(_RowError):
    """An insurance row that cannot be imported, with a user-facing reason."""


def _is_blank(raw: Any) -> bool:
    """Whether a cell holds nothing: missing, null, or only whitespace."""
    return raw is None or (isinstance(raw, str) and not raw.strip())


def _json_row_date(record_data: Mapping[str, Any], key: str = "date") -> date_type:
    """The row's date under `key`, or a row error that says what's wrong with it."""
    raw = record_data.get(key)
    if _is_blank(raw):
        raise _RowError(f"{key} is missing")
    if not isinstance(raw, str):
        raise _RowError(f"{key} is not a valid date (expected YYYY-MM-DD)")
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError as e:
        raise _RowError(f"{key} is not a valid date (expected YYYY-MM-DD)") from e


def _json_optional_date(record_data: Mapping[str, Any], key: str) -> date_type | None:
    """The row's date under `key`, None when it's blank, a row error when it won't parse."""
    return None if _is_blank(record_data.get(key)) else _json_row_date(record_data, key)


def _json_row_datetime(record_data: Mapping[str, Any], key: str) -> datetime | None:
    """The row's timestamp under `key` as naive UTC, None when it's missing.

    A naive value is read as UTC, like every timestamp column here. Anything
    that won't parse is a row error.
    """
    raw = record_data.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _RowError(f"{key} is not a valid date and time")
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as e:
        raise _RowError(f"{key} is not a valid date and time") from e
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value


# The four bounds a Create schema's Field(ge=, gt=, le=, lt=) leaves in
# `FieldInfo.metadata`, read by attribute so annotated-types stays pydantic's
# dependency and not ours, with how each reads in a row error.
_API_BOUNDS = (
    ("ge", operator.ge, "at least"),
    ("gt", operator.gt, "more than"),
    ("le", operator.le, "at most"),
    ("lt", operator.lt, "less than"),
)


class _ImportBoundError(_RowError):
    """An imported number the API would refuse, with a reason the user sees.

    `field`, `reads` and `limit` say which bound it broke, so a CSV importer can
    reword it in the file's own header and unit (`_bounds_in_file_terms`).
    """

    def __init__(
        self,
        reason: str,
        *,
        field: str | None = None,
        reads: str | None = None,
        limit: Decimal | None = None,
    ) -> None:
        super().__init__(reason)
        self.field = field
        self.reads = reads
        self.limit = limit


def _within_api_bounds(schema: type[BaseModel], **values: Decimal | int | None) -> None:
    """Refuse an imported number the API would refuse for the same field.

    Importers build ORM rows directly, so the Create schemas' bounds never
    ran on imported data and a negative cost or a NaN went straight in. Only
    the bounds are checked, not the precision rules: converted gallons run
    past the three decimal places `liters` allows, and would all fail.
    """
    for name, value in values.items():
        _within_field_bounds(schema, name, **{name: value})


def _within_field_bounds(
    schema: type[BaseModel], field: str, /, **values: Decimal | int | None
) -> None:
    """Hold each value to the bounds of one schema field, naming it by its own key.

    For file columns that borrow a field named otherwise on the schema, like a
    reminder's anchor_odometer_km against AnchorSpec.odometer_km.
    """
    # Looked up first, so a misspelt field fails every row, not only the rows
    # that happen to fill that column.
    metadata = schema.model_fields[field].metadata
    # A field typed `HoursFigure | None` shows no bounds here (D-8), and would check nothing.
    if not metadata:
        raise TypeError(f"{schema.__name__}.{field} carries no bounds")
    for name, value in values.items():
        if value is not None:
            _check_bounds(name, value, metadata)


def _check_bounds(name: str, value: Decimal | int, metadata: Iterable[Any]) -> None:
    """Refuse `value` when it isn't a number or breaks a bound in `metadata`.

    `metadata` is a FieldInfo's, so a schema field and an Annotated figure
    read the same way and say the same thing.
    """
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    # Before the bounds: comparing a NaN raises InvalidOperation, not a row error.
    if not number.is_finite():
        raise _ImportBoundError(f"{name} must be a number", field=name)
    for bound in metadata:
        for attr, holds, reads in _API_BOUNDS:
            limit = getattr(bound, attr, None)
            if limit is None:
                continue
            # A float bound (le=9999.999) compared as a float sits a hair
            # below 9999.999 and refused the value pydantic accepts.
            exact = Decimal(str(limit)) if isinstance(limit, float) else limit
            if not holds(number, exact):
                # Plain digits: str() of Decimal("1e12") reads 1E+12.
                raise _ImportBoundError(
                    f"{name} must be {reads} {exact}, not {format(number, 'f')}",
                    field=name,
                    reads=reads,
                    limit=Decimal(exact),
                )


def _as_is(value: Decimal) -> Decimal | None:
    return value


@dataclass(frozen=True)
class _FileColumn:
    """Where a checked figure came from: its header, and how a canonical value
    reads in that column's unit. `flips` for a reciprocal unit (mpg), where
    "at most" in L/100km is "at least" in the file."""

    header: str
    to_file: Callable[[Decimal], Decimal | None] = _as_is
    flips: bool = False


def _unit_column(units: CsvUnitContext, quantity: str) -> _FileColumn | None:
    """The file's column for `quantity`, in its own unit. None when it has none."""
    header = units.column(quantity)
    token = units.token(quantity)
    if header is None or not token:
        return None
    if quantity in PRICE_PER_VOLUME_QUANTITIES:
        # Per gallon is per litre times the litres in a gallon.
        factor = volume_factor(token)
        return _FileColumn(header, lambda value: value * factor)
    adapter = ADAPTERS[token]
    return _FileColumn(header, adapter.to_display, isinstance(adapter, InverseUnitAdapter))


_FLIPPED = {
    "at least": "at most",
    "at most": "at least",
    "more than": "less than",
    "less than": "more than",
}


@contextmanager
def _bounds_in_file_terms(
    row: Mapping[str, Any], **columns: _FileColumn | str | None
) -> Generator[None]:
    """Word a bounds error the way the file wrote the figure: its header, its
    unit, its cell. `columns` maps a checked field to its `_FileColumn`, or to
    a plain header for a figure with no unit. A field missing here keeps the
    API's wording.
    """
    try:
        yield
    except _ImportBoundError as e:
        named = columns.get(e.field or "")
        column = _FileColumn(named) if isinstance(named, str) else named
        if column is None:
            raise
        if e.reads is None or e.limit is None:
            raise _ImportBoundError(f"{column.header} must be a number") from e
        limit = column.to_file(e.limit)
        try:
            typed = Decimal(str(row.get(column.header) or "").strip())
        except InvalidOperation:
            typed = None
        if limit is None or typed is None:
            raise
        reads = _FLIPPED[e.reads] if column.flips else e.reads
        # Rounded inwards, so a figure that matches the shown limit passes.
        rounding = ROUND_FLOOR if reads in ("at most", "less than") else ROUND_CEILING
        shown = limit.quantize(Decimal("0.0001"), rounding=rounding).normalize()
        raise _ImportBoundError(
            f"{column.header} must be {reads} {format(shown, 'f')}, not {format(typed, 'f')}"
        ) from e


def _in_vocabulary(value: Any, field: str, vocabulary: tuple[str, ...]) -> str | None:
    """The value, or a row error when it's a word the API would refuse.

    A stored one used to break the fuel list. Blank stays allowed: that's an
    empty cell, not a word. The reason never quotes the cell, so nothing
    imported reaches the response or a log through it.
    """
    if value is None or value == "" or value in vocabulary:
        return value
    raise _RowError(f"{field} must be one of {', '.join(vocabulary)}")


#: What a row PostgreSQL refused for a value too long for its column says
#: (SQLite stores any length). No per-column bounds: SQLite writes are unbounded (NB-1).
_TOO_LONG = "a value is longer than its column allows"
#: PostgreSQL's string_data_right_truncation.
_STRING_TOO_LONG = "22001"


def _unexpected_reason(e: Exception, generic: str = "could not be imported") -> str:
    """What a row that failed unexpectedly says: too long for its column, or `generic`.

    Judged on the driver's SQLSTATE, not the wrapper class: asyncpg's 22001
    comes through as a plain DBAPIError, and a DataError can be a number too.
    asyncpg and psycopg set `sqlstate`, psycopg2 `pgcode`.
    """
    orig = getattr(e, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return _TOO_LONG if code == _STRING_TOO_LONG else generic


def _blank_to_none(value: Any) -> Any:
    """None for a blank cell. A CHECK refuses '' where it allows NULL (P2E2)."""
    return None if _is_blank(value) else value


def _json_decimal(row: Mapping[str, Any], key: str) -> Decimal | None:
    """The number under `key`, None when it's missing or blank, a row error when it isn't one."""
    value = row.get(key)
    if _is_blank(value):
        return None
    if isinstance(value, bool):
        raise _RowError(f"{key} is not a number")
    try:
        return Decimal(str(value))
    except InvalidOperation as e:
        raise _RowError(f"{key} is not a number") from e


def _json_text(row: Mapping[str, Any], key: str, *, max_length: int | None = None) -> str | None:
    """The text under `key`, None when it's missing or blank, a row error when it isn't text.

    PostgreSQL refuses a number in a text column where SQLite stores it, and a
    value past a String(`max_length`) column where SQLite keeps it, so the two
    backends would disagree about the same file.
    """
    value = _blank_to_none(row.get(key))
    if value is not None and not isinstance(value, str):
        raise _RowError(f"{key} must be text")
    return _within_length(value, key, max_length)


def _within_length(value: str | None, key: str, max_length: int | None) -> str | None:
    """The text, or a row error past the Create schema's `max_length`."""
    if value is not None and max_length is not None and len(value) > max_length:
        raise _RowError(f"{key} must be at most {max_length} characters")
    return value


def _json_first_decimal(row: Mapping[str, Any], *keys: str) -> Decimal | None:
    """The number under the first of `keys` that holds one: a v3+ name before its v2 alias.

    `row.get("odometer_km") or row.get("mileage")` read a 0 as missing (G3a-75).
    Read as `_json_decimal` reads it, so a word names its field (F-4).
    """
    for key in keys:
        if not _is_blank(row.get(key)):
            return _json_decimal(row, key)
    return None


def _json_int(row: Mapping[str, Any], key: str) -> int | None:
    """A whole number under `key`, None when it's missing, a row error otherwise."""
    raw = row.get(key)
    if _is_blank(raw):
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, float) and raw.is_integer():
        return int(raw)
    raise _RowError(f"{key} is not a whole number")


def _json_bool(row: Mapping[str, Any], key: str, *, default: bool) -> bool:
    """The flag under `key`, `default` when it's missing or null, a row error otherwise.

    Checked as a bool, not an int: bool subclasses int, so the other way round
    would let a 1 through. A backup writes true and false, nothing else.
    """
    raw = row.get(key)
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    raise _RowError(f"{key} must be true or false")


class ImportResultDict(TypedDict):
    """What an import route answers with."""

    success_count: int
    error_count: int
    skipped_count: int
    errors: list[str]
    warnings: list[str]
    total_processed: int


class ImportResult:
    """Result of an import operation."""

    def __init__(self):
        self.success_count: int = 0
        self.error_count: int = 0
        self.skipped_count: int = 0
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def add_success(self) -> None:
        self.success_count += 1

    def add_error(self, row_num: int, message: str) -> None:
        self.error_count += 1
        self.errors.append(f"Row {row_num}: {message}")

    def add_warning(self, row_num: int, message: str) -> None:
        """A row that imported, but not whole."""
        self.warnings.append(f"Row {row_num}: {message}")

    def add_skip(self) -> None:
        self.skipped_count += 1

    def to_dict(self) -> ImportResultDict:
        return {
            "success_count": self.success_count,
            "error_count": self.error_count,
            "skipped_count": self.skipped_count,
            "errors": self.errors,
            "warnings": self.warnings,
            "total_processed": self.success_count + self.error_count + self.skipped_count,
        }


def parse_date(date_str: str) -> date_type | None:
    """Parse date string in various formats."""
    if not date_str or date_str.strip() == "":
        return None

    date_str = date_str.strip()

    # Try different date formats
    formats = [
        "%Y-%m-%d",  # 2025-01-15
        "%m/%d/%Y",  # 01/15/2025
        "%m-%d-%Y",  # 01-15-2025
        "%Y/%m/%d",  # 2025/01/15
        "%d/%m/%Y",  # 15/01/2025
        "%b %d, %Y",  # Jan 15, 2025
        "%B %d, %Y",  # January 15, 2025
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue

    raise ValueError(f"Unable to parse date: {date_str}")


def parse_decimal(value: str) -> Decimal | None:
    """Parse decimal value from string."""
    if not value or value.strip() == "":
        return None

    try:
        return Decimal(value.strip())
    except InvalidOperation, ValueError:
        raise ValueError(f"Invalid decimal value: {value}")


def parse_int(value: str) -> int | None:
    """Parse integer value from string."""
    if not value or value.strip() == "":
        return None

    try:
        return int(value.strip())
    except ValueError:
        raise ValueError(f"Invalid integer value: {value}")


def parse_bool(value: str) -> bool:
    """Parse boolean value from string."""
    if not value:
        return False

    value = value.strip().lower()
    return value in ("true", "yes", "1", "y")


class CsvHeaders(tuple[str, ...]):
    """A file's header row. `in` matches whatever the case or spacing.

    Only text names count: a row's spare cells sit under a None key, which
    isn't a column.
    """

    def __new__(cls, names: Iterable[object] = ()) -> CsvHeaders:
        return super().__new__(cls, (name for name in names if isinstance(name, str)))

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and fold_header(key) in {fold_header(h) for h in self}


class _CsvRow(dict[str, Any]):
    """One row's cells by header. A lookup that misses falls back to the
    header the file spelled differently, so `Date` finds a ` date ` column."""

    def __init__(self, cells: Mapping[str, Any], spelled: Mapping[str, str]) -> None:
        super().__init__(cells)
        self._spelled = spelled

    def _key(self, key: str) -> str:
        if super().__contains__(key):
            return key
        return self._spelled.get(fold_header(key), key)

    def __contains__(self, key: object) -> bool:
        return super().__contains__(self._key(key) if isinstance(key, str) else key)

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__(self._key(key))

    def get(self, key: str, default: Any = None) -> Any:
        return super().get(self._key(key), default)


def _refuse_twin_headers(fieldnames: Sequence[object]) -> None:
    """Two named columns that fold to one name (the same, or only differing in
    case or spacing) would share a cell, the later quietly overwriting the
    first. There's no telling which one the row means, so the file is refused.
    Read off the raw header row, before spacing is tidied away."""
    seen: dict[str, str] = {}
    for header in fieldnames:
        if not isinstance(header, str) or not header.strip():
            continue
        folded = fold_header(header)
        if folded not in seen:
            seen[folded] = header
            continue
        first = seen[folded]
        # Same wording as the unit columns' own duplicate check.
        detail = (
            f"CSV has a duplicate {header!r} column. Remove the duplicate and re-import."
            if first == header
            else f"CSV has both {first!r} and {header!r} columns. Keep one and re-import."
        )
        raise HTTPException(status_code=400, detail=detail)


def _spelled_headers(fieldnames: Sequence[str]) -> dict[str, str]:
    """Each header's folded form to the header itself."""
    return {fold_header(header): header for header in fieldnames if header}


def _read_mygarage_csv(csv_data: str) -> tuple[list[dict[str, Any]], Sequence[str] | None]:
    """A MyGarage CSV's rows, each text cell with the export's formula quote taken off once.

    Done here and nowhere else (P-2): a pair that skipped it stored the quote
    and grew another one every round trip, and a second unquote eats a typed one.

    Headers are read whatever their case or spacing: a hand-typed `tread depth
    (mm)` or a stray trailing space used to drop that column without a word.
    """
    reader = csv.DictReader(io.StringIO(csv_data))
    if reader.fieldnames is None:
        return [], None
    _refuse_twin_headers(reader.fieldnames)
    headers = CsvHeaders(" ".join(h.split()) for h in reader.fieldnames)
    reader.fieldnames = list(headers)
    spelled = _spelled_headers(headers)
    rows: list[dict[str, Any]] = [
        _CsvRow(
            {
                key: unquote_csv_cell(value) if isinstance(value, str) else value
                for key, value in row.items()
            },
            spelled,
        )
        for row in reader
    ]
    return rows, headers


def _read_csv_with_units(
    csv_data: str, specs: Sequence[QuantitySpec]
) -> tuple[list[dict[str, Any]], CsvUnitContext]:
    """Every data row, plus the ONE unit context they are all read under.

    `unit_system` and `units_version` are written into every data row by
    `export.generate_csv_stream`, not once per file, so a later row can
    disagree with the first and be converted under a context it does not
    belong to. The whole upload is read up front (already size-bounded by
    `validate_csv_upload`) so that disagreement is detectable and so every
    rejection lands before a single ORM row is added.
    """
    rows, fieldnames = _read_mygarage_csv(csv_data)
    return rows, build_csv_unit_context(fieldnames, rows, specs)
