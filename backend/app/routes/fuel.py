"""Fuel Record CRUD API endpoints with MPG calculation."""

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.drive_session import DriveSession
from app.models.user import User
from app.schemas.fuel import (
    FuelReceiptParseResponse,
    FuelRecordCreate,
    FuelRecordListResponse,
    FuelRecordResponse,
    FuelRecordUpdate,
    ObcSuggestionResponse,
    TankEthanolSuggestionBatchResponse,
    TankEthanolSuggestionItem,
    TankEthanolSuggestionResponse,
)
from app.services.auth import get_vehicle_or_403, require_auth
from app.services.file_upload_service import ATTACHMENT_UPLOAD_CONFIG, FileUploadService
from app.services.fuel_service import FuelRecordService, build_fuel_response
from app.services.read_budget import read_budget
from app.services.receipt_parse_service import parse_receipt_draft
from app.services.tank_ethanol_suggestion import (
    RECORD_ID_MAX,
    SUGGESTION_BATCH_MAX,
    FillPoint,
    tank_ethanol_suggestion,
    tank_ethanol_suggestions,
)
from app.utils.error_handlers import PHOTO_TOO_LARGE, READ_TIMED_OUT, document_read_422
from app.utils.household_time import household_wall_clock_to_utc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/vehicles/{vin}/fuel", tags=["Fuel Records"])
limiter = Limiter(key_func=get_remote_address)
# Receipt images go through OCR + an LLM call — cap like other uploads.
MAX_RECEIPT_UPLOAD_BYTES = settings.max_upload_size_bytes
MAX_RECEIPT_TEXT_CHARS = 16_000


@router.get("", response_model=FuelRecordListResponse)
async def list_fuel_records(
    vin: str,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    include_hauling: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get all fuel records for a vehicle with MPG calculations.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Query Parameters:**
    - **skip**: Number of records to skip (pagination)
    - **limit**: Maximum number of records to return
    - **include_hauling**: Include towing/hauling records in MPG calculation (default: False)

    **Returns:**
    - List of fuel records with MPG and average MPG

    **Security:**
    - Users can only access fuel records for their own vehicles
    - Admin users can access all fuel records
    """
    service = FuelRecordService(db)
    responses, total, avg_value, avg_l_per_hr, avg_cost_per_hr = await service.list_fuel_records(
        vin, current_user, skip, limit, include_hauling
    )

    return FuelRecordListResponse(
        records=responses,
        total=total,
        average_l_per_100km=avg_value,
        average_l_per_hr=avg_l_per_hr,
        average_cost_per_hr=avg_cost_per_hr,
    )


# Maximum window between a DriveSession's `ended_at` and the fuel record's
# `filled_at` for OBC auto-suggest. Keeps suggestions tightly coupled to the
# drive that immediately preceded the fill-up.
OBC_SUGGESTION_WINDOW = timedelta(hours=24)


# IMPORTANT: must be declared BEFORE `/{record_id}` so FastAPI's declaration-
# order routing doesn't try to parse path segments as an int record_id.
@router.post(
    "/parse-receipt",
    response_model=FuelReceiptParseResponse,
    responses=document_read_422(READ_TIMED_OUT, PHOTO_TOO_LARGE),
)
@limiter.limit(settings.rate_limit_uploads)
async def parse_fuel_receipt(
    request: Request,
    vin: str,
    text: str | None = Form(None),
    file: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Parse a fuel receipt into a draft FuelRecord payload (does not persist).

    Requires ``llm_receipt_parse_enabled``. Accepts multipart image/file and/or
    a ``text`` form field. Returns draft fields only and never writes FuelRecord.
    A read that runs out of its 90 s budget (OCR plus the model) is 422
    ``read_timed_out``.
    """
    vin = vin.upper().strip()
    await get_vehicle_or_403(vin, current_user, db, require_write=True)

    if text is not None and len(text) > MAX_RECEIPT_TEXT_CHARS:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Receipt text exceeds maximum of {MAX_RECEIPT_TEXT_CHARS} characters",
        )

    file_bytes: bytes | None = None
    if file is not None and file.filename:
        # Size comes from the spooled temp file BEFORE the read, matching
        # file_upload_service.py and insurance.py. Checking len() after
        # `await file.read()` still materialises the whole upload as a bytes
        # object first, so the 413 was cosmetic on a single-worker process.
        # This does not avoid the multipart spool itself, only the RAM copy.
        file.file.seek(0, 2)
        file_size = file.file.tell()
        file.file.seek(0)
        if file_size > MAX_RECEIPT_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=(
                    f"Receipt file exceeds maximum of {MAX_RECEIPT_UPLOAD_BYTES // (1024 * 1024)}MB"
                ),
            )
        file_bytes = await file.read()

    # One 90 s deadline for OCR plus the model, so a slow read answers our own
    # 422 before Cloudflare's default 100 s proxy timeout.
    async with read_budget():
        result = await parse_receipt_draft(
            db,
            text=text,
            file_bytes=file_bytes,
        )
    # The attachment upload's own checks, so the form only offers what it takes.
    attachable = False
    if file_bytes is not None and file is not None:
        try:
            await FileUploadService.validate_upload(file, ATTACHMENT_UPLOAD_CONFIG)
            attachable = True
        except HTTPException:
            attachable = False
    return FuelReceiptParseResponse.model_validate({**result, "attachable": attachable})


@router.get("/obc-suggestion", response_model=ObcSuggestionResponse)
async def obc_suggestion(
    vin: str,
    at: datetime = Query(
        ...,
        description=(
            "Fill-up timestamp, naive in the household's zone (or with an offset). "
            "Returns the most recent "
            "DriveSession that ended on or before this time within a 24-hour window."
        ),
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> ObcSuggestionResponse:
    """Return OBC values from the DriveSession that immediately preceded a fill-up.

    Used by the fuel form's "Auto-fill from last drive" button. Always
    returns 404 when there's no usable session — the frontend then hides
    the button entirely.
    """
    vin = vin.upper().strip()
    await get_vehicle_or_403(vin, current_user, db)

    # `at` is what the user typed, household wall clock; sessions end in UTC.
    at = household_wall_clock_to_utc(at)
    cutoff = at - OBC_SUGGESTION_WINDOW
    result = await db.execute(
        select(DriveSession)
        .where(DriveSession.vin == vin)
        .where(DriveSession.ended_at.isnot(None))
        .where(DriveSession.ended_at <= at)
        .where(DriveSession.ended_at >= cutoff)
        .where(DriveSession.distance_km.isnot(None))
        .order_by(DriveSession.ended_at.desc())
        .limit(1)
    )
    session = result.scalar_one_or_none()
    # The query only returns ended sessions; the second check just narrows the type.
    if session is None or session.ended_at is None:
        raise HTTPException(
            status_code=404,
            detail="No matching drive session within the 24-hour window",
        )

    # Compute L/100km from session aggregates when fuel_used_estimate is set.
    obc_l_per_100km: Decimal | None = None
    if (
        session.fuel_used_estimate is not None
        and session.distance_km is not None
        and session.distance_km > 0
    ):
        try:
            obc_l_per_100km = (
                Decimal(str(session.fuel_used_estimate))
                / Decimal(str(session.distance_km))
                * Decimal("100")
            ).quantize(Decimal("0.0001"))  # the column's four places
        except Exception:
            obc_l_per_100km = None

    avg_speed = (
        Decimal(str(session.avg_speed)).quantize(Decimal("0.1"))
        if session.avg_speed is not None
        else None
    )
    distance = (
        Decimal(str(session.distance_km)).quantize(Decimal("0.01"))
        if session.distance_km is not None
        else None
    )

    return ObcSuggestionResponse(
        session_id=session.id,
        ended_at=session.ended_at,
        distance_km=distance,
        obc_l_per_100km=obc_l_per_100km,
        obc_avg_speed_kmh=avg_speed,
        obc_trip_duration_s=session.duration_seconds,
    )


@router.get("/tank-ethanol-suggestion", response_model=TankEthanolSuggestionResponse)
async def get_tank_ethanol_suggestion(
    vin: str,
    fill_date: date = Query(..., description="The fill-up's date, the household's day"),
    filled_at: datetime | None = Query(
        default=None,
        description=(
            "The fill-up's time, household wall clock. Only its clock counts, to the minute; "
            "the day is fill_date."
        ),
    ),
    odometer_km: Decimal | None = Query(
        default=None,
        ge=0,
        le=99999999.99,
        description="Canonical km, as the save would send it. Places the fill in a same-day stop",
    ),
    is_full_tank: bool | None = Query(default=None, description="As the save would send it"),
    record_id: int | None = Query(
        default=None,
        ge=1,
        le=RECORD_ID_MAX,
        description="The fill-up being edited, left out of its own bounds. Unset on a create",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> TankEthanolSuggestionResponse:
    """The tank ethanol figure LiveLink read after this fill-up, for the form to offer.

    Null when there's nothing to offer, the master switch is off, or the fill
    is a stored charge or propane bottle. Never cached and never saved.
    """
    vin = vin.upper().strip()
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    fill = FillPoint(
        id=record_id,
        date=fill_date,
        filled_at=filled_at,
        odometer_km=odometer_km,
        is_full_tank=is_full_tank,
    )
    return TankEthanolSuggestionResponse(
        suggestion=await tank_ethanol_suggestion(db, vehicle.vin, fill)
    )


#: The message for any part of record_ids that isn't an id.
_RECORD_IDS_PART = f"record_ids takes whole numbers from 1 to {RECORD_ID_MAX}, comma-separated"


def _parse_record_ids(raw: str) -> set[int]:
    """The batch's ids, each a whole number from 1 to the INTEGER max, repeats counted once.

    An empty value is no ids. A 422 for any other part, or for more distinct ids
    than a list page holds.
    """
    if not raw.strip():
        return set()
    ids: set[int] = set()
    for part in raw.split(","):
        digits = part.strip()
        # Ten digits at most, so int() never sees a huge string.
        if not (digits.isascii() and digits.isdigit() and len(digits) <= 10):
            raise HTTPException(status_code=422, detail=_RECORD_IDS_PART)
        record_id = int(digits)
        if not 1 <= record_id <= RECORD_ID_MAX:
            raise HTTPException(status_code=422, detail=_RECORD_IDS_PART)
        ids.add(record_id)
    if len(ids) > SUGGESTION_BATCH_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"record_ids takes at most {SUGGESTION_BATCH_MAX} distinct ids",
        )
    return ids


@router.get("/tank-ethanol-suggestions", response_model=TankEthanolSuggestionBatchResponse)
async def get_tank_ethanol_suggestions(
    vin: str,
    record_ids: str = Query(
        ...,
        description=(
            f"Comma-separated fuel record ids, at most {SUGGESTION_BATCH_MAX} distinct. "
            "Empty asks about none"
        ),
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> TankEthanolSuggestionBatchResponse:
    """Suggestions for the fill-up list: the same answer the form gets, per stored fill-up.

    Only this vehicle's liquid fill-ups with no tank figure are asked about;
    any other id is left out of the answer, as is a fill-up with nothing to
    offer. Empty while the master switch is off. Never saves anything.
    """
    vin = vin.upper().strip()
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    found = await tank_ethanol_suggestions(db, vehicle.vin, _parse_record_ids(record_ids))
    return TankEthanolSuggestionBatchResponse(
        suggestions=[
            TankEthanolSuggestionItem(record_id=record_id, suggestion=suggestion)
            for record_id, suggestion in found.items()
        ]
    )


@router.get("/{record_id}", response_model=FuelRecordResponse)
async def get_fuel_record(
    vin: str,
    record_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get a specific fuel record with MPG calculation.

    **Path Parameters:**
    - **vin**: Vehicle VIN
    - **record_id**: Fuel record ID

    **Returns:**
    - Fuel record details with MPG

    **Raises:**
    - **404**: Record not found
    - **403**: Not authorized

    **Security:**
    - Users can only access fuel records for their own vehicles
    - Admin users can access all fuel records
    """
    service = FuelRecordService(db)
    record, mpg, l_per_hr = await service.get_fuel_record(vin, record_id, current_user)

    return await build_fuel_response(db, record, mpg, l_per_hr)


@router.post("", response_model=FuelRecordResponse, status_code=201)
async def create_fuel_record(
    vin: str,
    record_data: FuelRecordCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Create a new fuel record with MPG calculation.

    **Security:**
    - Users can only create fuel records for their own vehicles
    - Admin users can create fuel records for all vehicles
    """
    service = FuelRecordService(db)
    record, mpg, l_per_hr = await service.create_fuel_record(vin, record_data, current_user)

    return await build_fuel_response(db, record, mpg, l_per_hr)


@router.put("/{record_id}", response_model=FuelRecordResponse)
async def update_fuel_record(
    vin: str,
    record_id: int,
    record_data: FuelRecordUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Update an existing fuel record.

    **Security:**
    - Users can only update fuel records for their own vehicles
    - Admin users can update all fuel records
    """
    service = FuelRecordService(db)
    record, mpg, l_per_hr = await service.update_fuel_record(
        vin, record_id, record_data, current_user
    )

    return await build_fuel_response(db, record, mpg, l_per_hr)


@router.delete("/{record_id}", status_code=204)
async def delete_fuel_record(
    vin: str,
    record_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Delete a fuel record.

    **Security:**
    - Users can only delete fuel records for their own vehicles
    - Admin users can delete all fuel records
    """
    service = FuelRecordService(db)
    await service.delete_fuel_record(vin, record_id, current_user)

    return None
