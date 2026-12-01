"""Registration certificate import (#211).

``POST /api/registration-certificate/parse`` reads a certificate without
touching anything (the wizard uses it before the vehicle exists);
``POST /api/vehicles/{vin}/registration-certificate`` stores the file as a
document of the vehicle, fills its empty fields and records the last
inspection. Both relay the document reader's 409
``ai_reading_not_configured`` as is: the form then says to configure AI
document reading, or to type the values. Both also relay its 409
``vision_consent_required`` (the vision model is outside the network): the
form asks the person and retries with ``allow_external_vision=true``.
A read that runs out of its 90 s budget is 422 ``read_timed_out`` on both,
our own answer before Cloudflare's default 100 s proxy timeout.
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.document import Document
from app.models.user import User
from app.schemas.document import DocumentResponse
from app.schemas.registration_certificate import (
    RegistrationImportResponse,
    RegistrationParseResponse,
    SuggestedTaxRecord,
)
from app.services import registration_certificate_service as certificates
from app.services.auth import get_vehicle_for_owner_or_403, require_auth
from app.services.read_budget import read_budget
from app.utils.error_handlers import (
    NUMERIC_OVERFLOW_DETAIL,
    PHOTO_TOO_LARGE,
    READ_TIMED_OUT,
    document_read_422,
)
from app.utils.file_validation import verify_file_content_type
from app.utils.household_time import household_today
from app.utils.logging_utils import sanitize_for_log
from app.utils.vehicle_key import is_vehicle_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["registration-certificate"])
#: A read can reach a vision model: the receipt parse's upload budget (B6).
limiter = Limiter(key_func=get_remote_address)

ALLOWED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif"}
ALLOWED_MIMES = {"application/pdf", "image/jpeg", "image/png", "image/heic", "image/heif"}
HEIC_MIMES = {"image/heic", "image/heif"}
#: A phone photo of a certificate is a few megabytes; a scan can be more.
MAX_FILE_SIZE = 25 * 1024 * 1024

#: The person's yes to sending the document to a vision model outside the
#: household's network, after the 409 ``vision_consent_required`` asked.
AllowExternalVision = Annotated[
    bool,
    Query(description="Consent to send the document to a vision model outside the network"),
]


async def _read_certificate(file: UploadFile) -> bytes:
    """The upload's bytes once its name, type, size and header agree."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file selected")
    extension = Path(file.filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed types: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_MIMES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid content type. Allowed: {', '.join(sorted(ALLOWED_MIMES))}",
        )
    # One byte past the limit is enough to know it is too large (B9): the
    # rest of an oversized upload is never read into memory.
    content = await file.read(MAX_FILE_SIZE + 1)
    if not content:
        raise HTTPException(status_code=400, detail="File is empty")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File too large. Maximum size is {MAX_FILE_SIZE // (1024 * 1024)}MB",
        )
    if content_type in HEIC_MIMES:
        genuine = len(content) > 12 and content[4:8] == b"ftyp"
    else:
        genuine = verify_file_content_type(content[:16], content_type)
    if not genuine:
        raise HTTPException(status_code=400, detail="File content does not match its declared type")
    return content


def _to_response(
    result: certificates.RegistrationParseResult, *, parse_token: str | None = None
) -> RegistrationParseResponse:
    return RegistrationParseResponse(
        source=result.source,
        country=result.data.country,
        confidence=result.confidence,
        fields=result.fields(),
        field_confidence=dict(result.data.field_confidence),
        vehicle_patch=result.vehicle_patch,
        inspection_due_date=result.inspection_due_date,
        suggested_tax_records=[
            SuggestedTaxRecord(
                code=s["code"],
                tax_type=s["tax_type"],
                amount=Decimal(str(s["amount"])),
                date=s["date"],
            )
            for s in result.suggested_tax_records
        ],
        warnings=list(result.warnings),
        model=result.model,
        pages=result.pages,
        parse_token=parse_token,
    )


@router.post(
    "/registration-certificate/parse",
    response_model=RegistrationParseResponse,
    responses=document_read_422(READ_TIMED_OUT, PHOTO_TOO_LARGE),
)
@limiter.limit(settings.rate_limit_uploads)
async def parse_registration_certificate(
    request: Request,
    file: Annotated[UploadFile, File(...)],
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: User | None = Depends(require_auth),
    country: str | None = Query(
        None,
        description="A hint for the plate format and the energy codes; the document wins",
        max_length=2,
    ),
    allow_external_vision: AllowExternalVision = False,
) -> RegistrationParseResponse:
    """Read a certificate and return what it would fill. Writes nothing.

    The read is kept for 30 minutes under ``parse_token``, so the import that
    files the certificate on the new vehicle does not read it a second time.
    A read past its 90 s budget is 422 ``read_timed_out``.
    """
    content = await _read_certificate(file)
    async with read_budget():
        result = await certificates.parse_upload(
            db,
            file_bytes=content,
            filename=file.filename,
            content_type=file.content_type,
            country=country,
            allow_external_vision=allow_external_vision,
        )
    token = certificates.remember_parse(
        result,
        user_id=current_user.id if current_user is not None else None,
        file_sha256=certificates.file_digest(content),
    )
    return _to_response(result, parse_token=token)


@router.post(
    "/vehicles/{vin}/registration-certificate",
    response_model=RegistrationImportResponse,
    status_code=201,
    # It writes the vehicle and tax rows, so PostgreSQL's overflow 422 can answer here too.
    responses=document_read_422(READ_TIMED_OUT, PHOTO_TOO_LARGE, NUMERIC_OVERFLOW_DETAIL),
)
@limiter.limit(settings.rate_limit_uploads)
async def import_registration_certificate(
    request: Request,
    vin: str,
    file: Annotated[UploadFile, File(...)],
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: User | None = Depends(require_auth),
    overwrite: bool = Query(
        False, description="Replace values already set on the vehicle (never the VIN)"
    ),
    allow_external_vision: AllowExternalVision = False,
    parse_token: Annotated[
        str | None,
        Form(
            description="The parse route's token for this same file: reuse that read",
            max_length=64,
        ),
    ] = None,
    tax_codes: Annotated[
        list[str] | None,
        Form(description="The suggested tax records to create, by code (Y.1, Y.3, Y.6)"),
    ] = None,
) -> RegistrationImportResponse:
    """Store the certificate as a document, fill the vehicle, keep X.1 as the
    vehicle's inspection deadline, and create the suggested tax records named
    in ``tax_codes``.

    Owner only: it writes the vehicle row. The file is kept under the
    vehicle's documents whatever the read found, so a certificate a model
    could not read is still filed. With a ``parse_token`` from this user's
    parse of this same file, that read is reused; otherwise (expired, another
    file) the file is read again, consent included. A read past its 90 s
    budget is 422 ``read_timed_out`` and files nothing.
    """
    vin = vin.upper().strip()
    # The key ends up in the upload folder's path, so it's checked like the
    # photo and window sticker uploads do, not left to the vehicle lookup.
    if not is_vehicle_key(vin):
        raise HTTPException(status_code=400, detail="Invalid vehicle key")
    vehicle = await get_vehicle_for_owner_or_403(vin, current_user, db)
    content = await _read_certificate(file)
    assert file.filename is not None  # _read_certificate refused a nameless upload
    result = None
    if parse_token:
        result = certificates.recall_parse(
            parse_token,
            user_id=current_user.id if current_user is not None else None,
            file_sha256=certificates.file_digest(content),
        )
    if result is None:
        async with read_budget():
            result = await certificates.parse_upload(
                db,
                file_bytes=content,
                filename=file.filename,
                content_type=file.content_type,
                country=vehicle.registration_country,
                allow_external_vision=allow_external_vision,
            )

    destination_dir = Path(settings.documents_dir) / vin
    destination_dir.mkdir(parents=True, exist_ok=True)
    extension = Path(file.filename).suffix.lower()
    destination = destination_dir / f"registration-certificate-{uuid.uuid4().hex[:12]}{extension}"
    try:
        destination.write_bytes(content)
    except OSError as exc:
        logger.error("Failed to save registration certificate: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to save file") from exc

    plate = result.data.plate
    title = f"Registration certificate ({plate})" if plate else "Registration certificate"
    document = Document(
        vin=vin,
        file_path=str(destination),
        file_name=file.filename[:255],
        file_size=len(content),
        mime_type=(file.content_type or "application/octet-stream")[:100],
        document_type=certificates.DOCUMENT_TYPE,
        title=title[:200],
        description=f"Imported {household_today().isoformat()} ({result.source})",
    )
    db.add(document)
    await db.commit()
    await db.refresh(document)
    # Serialised now: applying the patch commits (and may roll back) again,
    # which expires the row, and an expired attribute cannot be loaded
    # outside the session's greenlet.
    document_response = DocumentResponse.model_validate(document)

    outcome = await certificates.apply_to_vehicle(
        db, vehicle, result, overwrite=overwrite, current_user=current_user
    )
    taxes_created = (
        await certificates.create_suggested_taxes(db, vin, result, tax_codes, current_user)
        if tax_codes
        else []
    )
    logger.info(
        "Registration certificate imported for %s: applied=%s skipped=%s inspection_due=%s",
        sanitize_for_log(vin),
        ",".join(outcome.applied) or "-",
        ",".join(outcome.skipped) or "-",
        outcome.inspection_due_recorded,
    )
    return RegistrationImportResponse(
        document=document_response,
        applied=outcome.applied,
        skipped=outcome.skipped,
        inspection_due_recorded=outcome.inspection_due_recorded,
        taxes_created=taxes_created,
        parse=_to_response(result),
    )
