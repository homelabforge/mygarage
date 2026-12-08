"""File attachment API routes for service records and other entities."""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.attachment import Attachment
from app.models.fuel import FuelRecord
from app.models.service_visit import ServiceVisit
from app.models.user import User
from app.schemas.attachment import AttachmentListResponse, AttachmentResponse
from app.services.attachment_cleanup import unlink_contained
from app.services.auth import get_vehicle_or_403, require_auth
from app.services.file_upload_service import ATTACHMENT_UPLOAD_CONFIG, FileUploadService
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils.logging_utils import sanitize_for_log

router = APIRouter(prefix="/api", tags=["Attachments"])
logger = logging.getLogger(__name__)

# Configuration
UPLOAD_DIR = settings.attachments_dir


def get_file_extension(filename: str) -> str:
    """Get file extension from filename."""
    return Path(filename).suffix.lower()


async def get_attachment_vin(
    attachment: Attachment,
    db: AsyncSession,
) -> str:
    """Resolve an attachment to its vehicle VIN.

    Args:
        attachment: Attachment record
        db: Database session

    Returns:
        VIN string

    Raises:
        HTTPException 404: If parent record not found
    """
    if attachment.record_type in ("service_visit", "service"):
        # "service" is a legacy record_type from before the ServiceVisit migration
        result = await db.execute(
            select(ServiceVisit).where(ServiceVisit.id == attachment.record_id)
        )
        service_visit = result.scalar_one_or_none()
        if not service_visit:
            raise HTTPException(status_code=404, detail="Parent service visit not found")
        return service_visit.vin

    elif attachment.record_type == "fuel":
        fuel_record = await db.get(FuelRecord, attachment.record_id)
        if not fuel_record:
            raise HTTPException(status_code=404, detail="Parent fuel record not found")
        return fuel_record.vin

    else:
        raise HTTPException(
            status_code=500, detail=f"Unknown attachment type: {attachment.record_type}"
        )


@router.get("/attachments/{attachment_id}/view")
async def view_attachment(
    attachment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """View an attachment file inline (for preview)."""
    try:
        # Get attachment
        result = await db.execute(select(Attachment).where(Attachment.id == attachment_id))
        attachment = result.scalar_one_or_none()
        if not attachment:
            raise HTTPException(status_code=404, detail="Attachment not found")

        # Verify user has access to the vehicle
        vin = await get_attachment_vin(attachment, db)
        _ = await get_vehicle_or_403(vin, current_user, db)

        # Check if file exists
        file_path = Path(attachment.file_path)
        if not file_path.exists():
            logger.error(
                "Attachment file not found: %s",
                sanitize_for_log(str(attachment.file_path)),
            )
            raise HTTPException(status_code=404, detail="Attachment file not found on disk")

        # Return file for inline viewing (no Content-Disposition header)
        return FileResponse(
            path=str(file_path),
            media_type=attachment.file_type or "application/octet-stream",
        )

    except HTTPException:
        raise
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Attachment file not found")
    except PermissionError as e:
        logger.error("Permission denied viewing attachment: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=403, detail="Permission denied")
    except OSError as e:
        logger.error("File system error viewing attachment: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=500, detail="Error reading attachment file")


@router.get("/attachments/{attachment_id}/download")
async def download_attachment(
    attachment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Download an attachment file."""
    try:
        # Get attachment
        result = await db.execute(select(Attachment).where(Attachment.id == attachment_id))
        attachment = result.scalar_one_or_none()
        if not attachment:
            raise HTTPException(status_code=404, detail="Attachment not found")

        # Verify user has access to the vehicle
        vin = await get_attachment_vin(attachment, db)
        _ = await get_vehicle_or_403(vin, current_user, db)

        # Check if file exists
        file_path = Path(attachment.file_path)
        if not file_path.exists():
            logger.error(
                "Attachment file not found: %s",
                sanitize_for_log(str(attachment.file_path)),
            )
            raise HTTPException(status_code=404, detail="Attachment file not found on disk")

        # Extract original filename
        filename = file_path.name
        if "_" in filename:
            parts = filename.split("_", 2)
            if len(parts) >= 3:
                filename = parts[2]

        # Return file
        return FileResponse(
            path=str(file_path),
            filename=filename,
            media_type=attachment.file_type or "application/octet-stream",
        )

    except HTTPException:
        raise
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Attachment file not found")
    except PermissionError as e:
        logger.error("Permission denied downloading attachment: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=403, detail="Permission denied")
    except OSError as e:
        logger.error("File system error downloading attachment: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=500, detail="Error reading attachment file")


@router.delete("/attachments/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attachment(
    attachment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Delete an attachment."""
    try:
        # Get attachment
        result = await db.execute(select(Attachment).where(Attachment.id == attachment_id))
        attachment = result.scalar_one_or_none()
        if not attachment:
            raise HTTPException(status_code=404, detail="Attachment not found")

        # Verify user has write access to the vehicle
        vin = await get_attachment_vin(attachment, db)
        _ = await get_vehicle_or_403(vin, current_user, db, require_write=True)

        # Delete file from disk
        file_path = Path(attachment.file_path)
        if file_path.exists():
            file_path.unlink()
            logger.info("Deleted file: %s", sanitize_for_log(str(attachment.file_path)))

        # Delete database record
        await db.execute(delete(Attachment).where(Attachment.id == attachment_id))
        await db.commit()

        logger.info("Deleted attachment %s", sanitize_for_log(attachment_id))
        return None

    except HTTPException:
        raise
    except OperationalError as e:
        await db.rollback()
        logger.error(
            "Database connection error deleting attachment: %s",
            sanitize_for_log(str(e)),
        )
        raise HTTPException(status_code=503, detail="Database temporarily unavailable")
    except OSError as e:
        await db.rollback()
        logger.error("File system error deleting attachment: %s", sanitize_for_log(str(e)))
        raise HTTPException(status_code=500, detail="Error deleting attachment file")


# ============================================================================
# Shared upload and listing
# ============================================================================


def _attachment_response(attachment: Attachment, file_name: str) -> AttachmentResponse:
    return AttachmentResponse(
        id=attachment.id,
        record_type=attachment.record_type,
        record_id=attachment.record_id,
        file_name=file_name,
        file_type=attachment.file_type,
        file_size=attachment.file_size,
        uploaded_at=attachment.uploaded_at,
        download_url=f"/api/attachments/{attachment.id}/download",
        view_url=f"/api/attachments/{attachment.id}/view",
    )


def _stored_file_name(file_path: str) -> str:
    """The uploaded name back from a stored path (`<date>_<time>_<name>`)."""
    filename = Path(file_path).name
    if "_" in filename:
        parts = filename.split("_", 2)
        if len(parts) >= 3:
            return parts[2]
    return filename


async def _store_attachment(
    db: AsyncSession,
    file: UploadFile,
    record_type: str,
    record_id: int,
    subdirectory: str,
) -> AttachmentResponse:
    """Store the file, insert its row and commit.

    The caller has checked access, taken the vehicle lock and re-read the
    parent under it. If anything after the file write fails, the row rolls
    back and the file comes off the disk again, so no file is left that no
    row points at. The row is read back before the commit, so nothing that
    can fail comes after it: a committed row always keeps its file.
    """
    upload_result = await FileUploadService.upload_file(
        file, ATTACHMENT_UPLOAD_CONFIG, subdirectory=subdirectory
    )
    try:
        attachment = Attachment(
            record_type=record_type,
            record_id=record_id,
            file_path=str(upload_result.file_path),
            file_type=upload_result.content_type,
            file_size=upload_result.file_size,
        )
        db.add(attachment)
        await db.flush()
        # For the id and the server's upload time.
        await db.refresh(attachment)
        response = _attachment_response(attachment, file.filename or "attachment")
        await db.commit()
    except IntegrityError, OperationalError, OSError:
        await db.rollback()
        try:
            unlink_contained([str(upload_result.file_path)])
        except OSError as e:
            logger.warning(
                "Couldn't remove an upload whose row failed: %s", sanitize_for_log(str(e))
            )
        raise
    logger.info(
        "Uploaded attachment %s for %s %s",
        attachment.id,
        sanitize_for_log(record_type),
        sanitize_for_log(record_id),
    )
    return response


async def _list_attachments(
    db: AsyncSession, record_type: str, record_id: int
) -> AttachmentListResponse:
    attachments = (
        (
            await db.execute(
                select(Attachment)
                .where(Attachment.record_type == record_type)
                .where(Attachment.record_id == record_id)
                .order_by(Attachment.uploaded_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return AttachmentListResponse(
        attachments=[_attachment_response(a, _stored_file_name(a.file_path)) for a in attachments],
        total=len(attachments),
    )


def _upload_failed(e: Exception) -> HTTPException:
    """The answer for an upload whose write failed (the file is already gone)."""
    if isinstance(e, IntegrityError):
        logger.error(
            "Database constraint violation uploading attachment: %s", sanitize_for_log(str(e))
        )
        return HTTPException(status_code=409, detail="Attachment record already exists")
    if isinstance(e, OperationalError):
        logger.error("Database connection error uploading attachment: %s", sanitize_for_log(str(e)))
        return HTTPException(status_code=503, detail="Database temporarily unavailable")
    logger.error("File system error uploading attachment: %s", sanitize_for_log(str(e)))
    return HTTPException(status_code=500, detail="Failed to save attachment file")


# ============================================================================
# Service Visit Attachment Endpoints
# ============================================================================


@router.post(
    "/service-visits/{visit_id}/attachments",
    response_model=AttachmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_service_visit_attachment(
    visit_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Upload a file attachment to a service visit.

    Supported file types: JPG, PNG, GIF, PDF
    Max file size: 10MB
    """
    try:
        # This read only learns the vin; the one that counts is under the lock.
        result = await db.execute(select(ServiceVisit.vin).where(ServiceVisit.id == visit_id))
        vin = result.scalar_one_or_none()
        if vin is None:
            raise HTTPException(status_code=404, detail=f"Service visit {visit_id} not found")

        _ = await get_vehicle_or_403(vin, current_user, db, require_write=True)

        # Under the lock the visit's delete can't interleave: it either went
        # first (404 here) or waits for this upload and purges it.
        await lock_vehicle_for_write(db, vin)
        result = await db.execute(
            select(ServiceVisit.id).where(ServiceVisit.id == visit_id, ServiceVisit.vin == vin)
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail=f"Service visit {visit_id} not found")

        return await _store_attachment(
            db, file, "service_visit", visit_id, subdirectory=f"service_visit/{visit_id}"
        )

    except HTTPException:
        raise
    except (IntegrityError, OperationalError, OSError) as e:
        await db.rollback()
        raise _upload_failed(e) from e


@router.get("/service-visits/{visit_id}/attachments", response_model=AttachmentListResponse)
async def list_service_visit_attachments(
    visit_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Get all attachments for a service visit."""
    try:
        # Verify service visit exists
        result = await db.execute(select(ServiceVisit).where(ServiceVisit.id == visit_id))
        service_visit = result.scalar_one_or_none()
        if not service_visit:
            raise HTTPException(status_code=404, detail=f"Service visit {visit_id} not found")

        # Verify user has access to the vehicle
        _ = await get_vehicle_or_403(service_visit.vin, current_user, db)

        return await _list_attachments(db, "service_visit", visit_id)

    except HTTPException:
        raise
    except OperationalError as e:
        logger.error(
            "Database connection error listing attachments: %s",
            sanitize_for_log(str(e)),
        )
        raise HTTPException(status_code=503, detail="Database temporarily unavailable")


# ============================================================================
# Fuel Record Attachment Endpoints
# ============================================================================


@router.post(
    "/vehicles/{vin}/fuel/{record_id}/attachments",
    response_model=AttachmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_fuel_attachment(
    vin: str,
    record_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """Upload a receipt (JPG, PNG, GIF or PDF, up to 10 MB) to a fill-up.

    Access comes first, so a vehicle you can't write answers the same whatever
    the record id. Then the record, under the vehicle lock the delete takes too.
    """
    vin = vin.upper().strip()
    try:
        await get_vehicle_or_403(vin, current_user, db, require_write=True)
        await lock_vehicle_for_write(db, vin)
        result = await db.execute(
            select(FuelRecord.id).where(FuelRecord.id == record_id, FuelRecord.vin == vin)
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail=f"Fuel record {record_id} not found")

        return await _store_attachment(
            db, file, "fuel", record_id, subdirectory=f"fuel/{record_id}"
        )

    except HTTPException:
        raise
    except (IntegrityError, OperationalError, OSError) as e:
        await db.rollback()
        raise _upload_failed(e) from e


@router.get("/vehicles/{vin}/fuel/{record_id}/attachments", response_model=AttachmentListResponse)
async def list_fuel_attachments(
    vin: str,
    record_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """A fill-up's attachments, newest first."""
    vin = vin.upper().strip()
    try:
        await get_vehicle_or_403(vin, current_user, db)
        result = await db.execute(
            select(FuelRecord.id).where(FuelRecord.id == record_id, FuelRecord.vin == vin)
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail=f"Fuel record {record_id} not found")

        return await _list_attachments(db, "fuel", record_id)

    except HTTPException:
        raise
    except OperationalError as e:
        logger.error(
            "Database connection error listing attachments: %s",
            sanitize_for_log(str(e)),
        )
        raise HTTPException(status_code=503, detail="Database temporarily unavailable")
