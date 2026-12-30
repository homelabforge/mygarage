"""Insurance API routes.

Authorization model
-------------------
A policy is a HOUSEHOLD record, not a vehicle-owned row, so `router` is keyed on
the policy id and its access derives from the vehicles the policy covers. Every
rule lives in `InsuranceService` (see its module docstring); the handlers here
only pass the caller through. The `vin` query parameter on the list is a filter
that the service ALSO gates with `get_vehicle_or_403`.

`vehicle_insurance_router` is the vin-scoped view used by a vehicle's Insurance
tab, gated on the vehicle like any other child collection.
"""

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.user import User
from app.schemas.insurance import (
    InsurancePolicyCreate,
    InsurancePolicyRenew,
    InsurancePolicyReplace,
    InsurancePolicyResponse,
    InsurancePolicyUpdate,
    PolicyHistoryEntry,
    PolicyVehicleCreate,
    PolicyVehicleUpdate,
)
from app.services import document_ocr, document_reader_service
from app.services.auth import get_current_admin_user, require_auth
from app.services.document_images import is_pdf
from app.services.document_ocr import document_ocr_service
from app.services.document_parsers.insurance import InsuranceDocumentParser, from_llm_fields
from app.services.insurance_service import InsuranceService, plate_key
from app.services.llm_client import ApprovedEndpoint
from app.services.read_budget import read_budget
from app.utils.error_handlers import PHOTO_TOO_LARGE, READ_TIMED_OUT, document_read_422
from app.utils.logging_utils import sanitize_for_log

router = APIRouter(prefix="/api/insurance", tags=["Insurance"])
vehicle_insurance_router = APIRouter(prefix="/api/vehicles", tags=["Insurance"])
logger = logging.getLogger(__name__)
#: A read can reach a vision model: the receipt parse's upload budget (B6).
limiter = Limiter(key_func=get_remote_address)

#: A PDF is read from its text layer; a photo or a scan (JPEG, PNG, HEIC)
#: goes to the vision model when document reading is on (#211), else to Tesseract.
_ALLOWED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif"}
#: The insurance hint reuses registrationImport.fileTypes, so change both 25 MB caps together.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
#: What `parse_insurance_text` needs to read anything at all.
_MIN_OFFLINE_TEXT = 30
#: The OCR time a scanned PDF gets when the vision model reads it next, so the
#: model keeps about 60 s of the 90 s read (less when the PDF reader was busy).
AI_SCAN_OCR_SECONDS = 30.0
#: The 422 detail the frontend matches on: a photo Tesseract got nothing out of.
PHOTO_UNREADABLE = "photo_unreadable"
#: Said with a scan the OCR clock stopped early when there's no model to read the rest.
PARTIAL_SCAN_WARNING = (
    "Some pages of this scan couldn't be read in time, so check the policy against the document."
)


def _found_nothing(parsed: dict[str, Any], text: str) -> bool:
    """No provider, policy number or date. OCR noise parses "successfully", and a
    failed parse carries none of them either."""
    provider = parsed.get("provider")
    # A hinted parser stamps its own name on anything, so the text has to say it.
    if provider and provider != InsuranceDocumentParser.PROVIDER_NAME and _says(text, provider):
        return False
    return not any(parsed.get(key) for key in ("policy_number", "start_date", "end_date"))


def _says(text: str, name: str) -> bool:
    """Whether ``text`` names ``name``, ignoring case and OCR's spacing."""
    return " ".join(name.casefold().split()) in " ".join(text.casefold().split())


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


@router.get("/policies", response_model=list[InsurancePolicyResponse])
async def list_policies(
    vin: str | None = Query(None, description="Only policies covering this vehicle"),
    status: Literal["current", "active", "upcoming", "expired", "all"] = Query(
        "current", description="current = active + upcoming"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> list[InsurancePolicyResponse]:
    """Household policies the caller may see, each with its vehicles beneath it."""
    return await InsuranceService(db).list_policies(current_user, vin=vin, status=status)


@router.post("/policies", response_model=InsurancePolicyResponse, status_code=201)
async def create_policy(
    data: InsurancePolicyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    """Create a policy, optionally with the vehicles it covers."""
    return await InsuranceService(db).create_policy(data, current_user)


@router.get("/policies/{policy_id}", response_model=InsurancePolicyResponse)
async def read_policy(
    policy_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    return await InsuranceService(db).read_policy(policy_id, current_user)


@router.put("/policies/{policy_id}", response_model=InsurancePolicyResponse)
async def update_policy(
    policy_id: int,
    data: InsurancePolicyUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    return await InsuranceService(db).update_policy(policy_id, data, current_user)


@router.delete("/policies/{policy_id}", status_code=204)
async def delete_policy(
    policy_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> None:
    await InsuranceService(db).delete_policy(policy_id, current_user)


@router.get("/policies/{policy_id}/history", response_model=list[PolicyHistoryEntry])
async def policy_history(
    policy_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> list[PolicyHistoryEntry]:
    """Every term and insurer in this policy's chain, oldest first."""
    return await InsuranceService(db).history(policy_id, current_user)


@router.post("/policies/{policy_id}/renew", response_model=InsurancePolicyResponse, status_code=201)
async def renew_policy(
    policy_id: int,
    data: InsurancePolicyRenew,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    """Enter the next term. Allowed before the current one ends."""
    return await InsuranceService(db).renew(policy_id, data, current_user)


@router.post(
    "/policies/{policy_id}/replace", response_model=InsurancePolicyResponse, status_code=201
)
async def replace_policy(
    policy_id: int,
    data: InsurancePolicyReplace,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    """Switch insurers: a new policy takes over this one's vehicles."""
    return await InsuranceService(db).replace(policy_id, data, current_user)


# ---------------------------------------------------------------------------
# Vehicles on a policy
# ---------------------------------------------------------------------------


@router.post(
    "/policies/{policy_id}/vehicles", response_model=InsurancePolicyResponse, status_code=201
)
async def attach_vehicle(
    policy_id: int,
    data: PolicyVehicleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    return await InsuranceService(db).attach_vehicle(policy_id, data, current_user)


@router.patch("/policies/{policy_id}/vehicles/{link_id}", response_model=InsurancePolicyResponse)
async def update_policy_vehicle(
    policy_id: int,
    link_id: int,
    data: PolicyVehicleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    return await InsuranceService(db).update_link(policy_id, link_id, data, current_user)


@router.delete("/policies/{policy_id}/vehicles/{link_id}", response_model=InsurancePolicyResponse)
async def detach_vehicle(
    policy_id: int,
    link_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> InsurancePolicyResponse:
    return await InsuranceService(db).detach_vehicle(policy_id, link_id, current_user)


@vehicle_insurance_router.get("/{vin}/insurance", response_model=list[InsurancePolicyResponse])
async def list_vehicle_insurance(
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> list[InsurancePolicyResponse]:
    """Every policy, past and present, covering one vehicle."""
    return await InsuranceService(db).list_policies_for_vin(vin, current_user)


# ---------------------------------------------------------------------------
# Document parsing (dry runs: nothing is persisted)
# ---------------------------------------------------------------------------


async def _read_upload(file: UploadFile) -> bytes:
    extension = (
        "." + file.filename.lower().split(".")[-1] if file.filename and "." in file.filename else ""
    )
    if extension not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid file type. Allowed: {', '.join(sorted(_ALLOWED_EXTENSIONS))}. "
                f"Got: {extension or 'no extension'}"
            ),
        )
    # Bounded while reading (B9): one byte past the limit says it is too
    # large, and the rest is never read into memory.
    contents = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(contents) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="File size exceeds 25MB limit")
    return contents


@router.post(
    "/parse-pdf",
    responses=document_read_422(READ_TIMED_OUT, PHOTO_TOO_LARGE, PHOTO_UNREADABLE),
)
@limiter.limit(settings.rate_limit_uploads)
async def parse_insurance_pdf(
    request: Request,
    file: UploadFile = File(...),
    provider: str | None = Query(
        None, description="Optional provider hint (progressive, statefarm, geico, allstate)"
    ),
    approved_endpoint: ApprovedEndpoint = None,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> dict[str, Any]:
    """Read a policy document and return what it says, persisting nothing.

    A PDF with a text layer is read on the server (the North American
    parsers, the French one, the generic fallback); a photo or a scan goes
    to the vision model when document reading is on (#211). With it off, a
    photo goes through Tesseract and the same parsers, and one it can't read
    is 422 `photo_unreadable`; a scan nothing reads offline is 409
    `ai_reading_not_configured`. A scan the OCR clock stopped before its
    last page goes to the model when reading is on; with it off, what was
    read comes back with a warning that some pages weren't. A photo over
    the pixel budget is 422 `photo_too_large` on either path, and a PDF
    reader still busy with other uploads is a 503 with Retry-After (code
    `pdf_busy`), except that with reading on a scan whose render found it
    busy goes to the model, which waits its own turn. A read that runs out of its
    90 s budget is 422 `read_timed_out`. `source` says which path read it.
    A vision model outside the household's network answers 409
    `vision_consent_required` first, until the request carries the 409's
    `endpoint` as `approved_endpoint`.

    `vehicles` lists every VIN on the document with its own premium and
    deductible where the parser finds a per-vehicle section, and every
    registration plate when the document names no VIN (`matched_by` is
    `vin` or `plate`). `matched` marks the ones the caller has WRITE access
    to, which is what attaching one takes.
    """
    contents = await _read_upload(file)
    # A PDF is read offline first: its text layer, else Tesseract on the
    # rendered pages, as before #211. Only a PDF neither yields text for, or a
    # photo with reading on, goes to the document reader (the vision model, or 409).
    offline_text = ""
    offline_photo = False
    offline_pdf = is_pdf(file.filename, file.content_type)
    # The OCR clock stopped a scan before its last page, and the model can't read the rest.
    partial_scan = False
    # One 90 s deadline for the read, so a slow one answers our own 422 before
    # Cloudflare's default 100 s proxy timeout. The parse and matching stay outside it.
    async with read_budget():
        if offline_pdf:
            # With AI reading on, a scan nothing reads offline goes on to the
            # model, so the OCR gets less time and the model keeps about 60 s.
            reading_on = await document_reader_service.reading_enabled(db)
            scan = await document_ocr_service.read_pdf(
                contents,
                ocr_seconds=AI_SCAN_OCR_SECONDS if reading_on else document_ocr.SCAN_OCR_SECONDS,
                # With reading on, a busy reader during the scan's short render wait goes to the model.
                vision_next=reading_on,
            )
            # A scan the clock cut short would parse like a clean read with the
            # later pages' vehicles missing, so the model reads it instead.
            offline_text = "" if scan.cut_short and reading_on else scan.text
            partial_scan = scan.cut_short and not reading_on
        elif not await document_reader_service.reading_enabled(db):
            # No AI reading: Tesseract reads the photo like a scanned page.
            offline_photo = True
            offline_text = await document_ocr_service.extract_text_from_bytes(
                contents, is_pdf=False
            )
        if len(offline_text.strip()) >= _MIN_OFFLINE_TEXT:
            read = document_reader_service.DocumentReadResult(
                kind="insurance_policy", source="text", raw_text=offline_text
            )
        elif offline_photo:
            raise HTTPException(status_code=422, detail=PHOTO_UNREADABLE)
        else:
            read = await document_reader_service.read_document(
                db,
                kind="insurance_policy",
                file_bytes=contents,
                filename=file.filename,
                content_type=file.content_type,
                approved_endpoint=approved_endpoint,
                # The text layer and the scan were just read, inside their own clock.
                offline_read_done=offline_pdf,
            )
    try:
        if read.source == "text":
            parsed = document_ocr_service.parse_insurance_text(
                read.raw_text, provider_hint=provider
            )
            if offline_photo and _found_nothing(parsed, offline_text):
                raise HTTPException(status_code=422, detail=PHOTO_UNREADABLE)
            if not parsed.get("success"):
                raise ValueError(parsed.get("error", "Failed to extract data"))
        else:
            data = from_llm_fields(read.fields, model=read.model)
            parsed = data.to_dict()
            parsed["validation_warnings"] = [*read.warnings, *data.get_validation_warnings()]

        # Only plain, user-facing warnings: never anything resembling a trace.
        warnings = [
            str(w)
            for w in parsed.get("validation_warnings", [])
            if not any(
                marker in str(w).lower()
                for marker in ("traceback", "exception", "error:", "line ", "file ")
            )
        ]
        warnings.extend(
            f"Coverage not in the catalogue: {name}"
            for name in parsed.get("unmatched_coverages") or []
        )
        if partial_scan and read.source == "text":
            warnings.append(PARTIAL_SCAN_WARNING)

        service = InsuranceService(db)
        attachable = await service.attachable_vehicles(current_user)
        details = parsed.get("vehicle_details", {})
        per_vehicle_coverages = parsed.get("vehicle_coverages", {})
        # A page that lists its coverages once, above the vehicles, still has
        # to fill each vehicle's form: the document-wide read is the fallback
        # for any vehicle with no section of its own.
        document_coverages = parsed.get("coverages") or []
        no_claims_class = parsed.get("no_claims_class")
        vehicles = []
        for found in parsed.get("vehicles_found", []):
            vin = found.upper()
            figures = details.get(vin, {})
            vehicles.append(
                {
                    "vin": vin,
                    "plate": None,
                    "matched": vin in attachable,
                    "matched_by": "vin",
                    "vehicle_name": attachable.get(vin),
                    "premium_share": figures.get("premium_amount"),
                    "deductible": figures.get("deductible"),
                    "no_claims_class": no_claims_class,
                    # `in`, not `or`: a vehicle whose own section listed no
                    # coverage gets none, never the next vehicle's.
                    "coverages": (
                        per_vehicle_coverages[vin]
                        if vin in per_vehicle_coverages
                        else document_coverages
                    ),
                }
            )
        # A plate names a vehicle only when no VIN already did: a French
        # document prints the plate alone, and the garage knows it.
        listed = {vehicle["vin"] for vehicle in vehicles}
        by_plate = await service.attachable_vehicles_by_plate(current_user)
        for plate in parsed.get("plates_found", []):
            match = by_plate.get(plate_key(plate))
            vin = match[0] if match else None
            if vin in listed:
                continue
            vehicles.append(
                {
                    "vin": vin,
                    "plate": plate,
                    "matched": match is not None,
                    "matched_by": "plate",
                    "vehicle_name": match[1] if match else None,
                    "premium_share": None,
                    "deductible": parsed.get("deductible"),
                    "no_claims_class": no_claims_class,
                    "coverages": document_coverages,
                }
            )
            if vin:
                listed.add(vin)

        logger.info(
            "Parsed insurance document with %s (%s): %d vehicle(s), confidence %.0f%%",
            sanitize_for_log(str(parsed.get("parser_name"))),
            read.source,
            len(vehicles),
            parsed.get("confidence_score", 0),
        )
        return {
            "success": True,
            "source": read.source,
            "data": {
                "provider": parsed.get("provider"),
                "policy_number": parsed.get("policy_number"),
                "policy_type": parsed.get("policy_type"),
                "start_date": parsed.get("start_date"),
                "end_date": parsed.get("end_date"),
                "premium_amount": parsed.get("premium_amount"),
                "premium_frequency": parsed.get("premium_frequency"),
                "deductible": parsed.get("deductible"),
                "no_claims_class": no_claims_class,
                "notes": parsed.get("notes"),
            },
            "vehicles": vehicles,
            "plates": parsed.get("plates_found", []),
            # The document-wide coverages, for a vehicle the form already
            # holds when the document names none the garage knows.
            "coverages": document_coverages,
            "confidence": parsed.get("field_confidence", {}),
            "confidence_score": parsed.get("confidence_score", 0),
            "parser_used": parsed.get("parser_name"),
            "warnings": warnings,
        }
    except ValueError as e:
        logger.error("Document parsing error: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=400, detail="Invalid insurance document format")
    except OSError as e:
        logger.error("File system error parsing document: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=500, detail="Error reading uploaded document")


@router.get("/parsers")
async def list_insurance_parsers(
    current_user: User | None = Depends(require_auth),
) -> dict[str, Any]:
    """List available insurance document parsers."""
    return {
        "parsers": document_ocr_service.list_available_insurance_parsers(),
        "ocr_status": document_ocr_service.get_ocr_status(),
    }


@router.post("/test-parse")
async def test_parse_insurance_pdf(
    file: UploadFile = File(...),
    provider: str | None = Query(None, description="Optional provider hint"),
    current_user: User | None = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """Debug parse, returning the document's full raw text.

    ADMIN only: a declarations page names every driver, address and VIN in the
    household, and this endpoint returns all of it verbatim.
    """
    contents = await _read_upload(file)
    return await document_ocr_service.test_insurance_extraction(
        file_bytes=contents, provider_hint=provider
    )
