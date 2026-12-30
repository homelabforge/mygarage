"""Vehicle-specific LiveLink endpoints for status, telemetry, sessions, and DTCs."""

import csv
import io
import json
import logging
from collections.abc import Sequence
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.livelink_device import LiveLinkDevice
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.drive_session import (
    DriveSessionDetailResponse,
    DriveSessionListResponse,
    DriveSessionResponse,
)
from app.schemas.dtc import (
    DTCClearRequest,
    DTCClearResponse,
    VehicleDTCListResponse,
    VehicleDTCResponse,
    VehicleDTCUpdate,
)
from app.schemas.livelink import (
    LiveLinkParameterListResponse,
    LiveLinkParameterResponse,
)
from app.schemas.telemetry import (
    TelemetryLatestValue,
    TelemetryQueryResponse,
    TelemetrySeriesResponse,
    VehicleLiveLinkStatus,
)
from app.schemas.torque import (
    LastLocationResponse,
    LocationPointOut,
    LocationTrackingResponse,
    LocationTrackingUpdate,
    TorqueSourceCreate,
    TorqueSourceCreateResponse,
    TorqueSourceListResponse,
    TorqueSourceResponse,
    TripListResponse,
    TripPointsResponse,
    TripSummary,
)
from app.services.auth import get_vehicle_for_owner_or_403, get_vehicle_or_403, require_auth
from app.services.dtc_service import DTCService
from app.services.livelink_alerts import alert_band
from app.services.livelink_integrations import device_is_online
from app.services.livelink_service import LiveLinkService
from app.services.livelink_sources.base import Capability
from app.services.livelink_sources.presets.sensors import live_sensors
from app.services.livelink_sources.registry import default_registry
from app.services.location_service import LocationService
from app.services.session_service import SessionService
from app.services.settings_service import SettingsService
from app.services.telemetry_service import TelemetryService
from app.services.torque_service import TorqueService
from app.utils.csv_safe import sanitize_csv_row
from app.utils.datetime_utils import utc_now
from app.utils.request_scheme import get_external_base_url
from app.utils.vehicle_key import download_tag

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/vehicles/{vin}/livelink", tags=["Vehicle LiveLink"])


async def _integration_base_url(request: Request, db: AsyncSession) -> str:
    """Absolute origin for ingest URLs a user copies into an external device.

    Prefers the operator-set `app_base_url`, and otherwise derives it from the
    request. That fallback is the fix for #129: nothing has ever written
    `app_base_url` — it is not seeded, has no settings UI and is in no
    documentation — so it was always unset, and every integration URL was
    handed to the user as a bare path like `/api/v1/torque/<token>/upload`.
    Unusable in Torque Pro's Web Upload field, which is why the reporter fell
    back to the WiCAN ingest endpoint and got 405 (that one is POST-only;
    Torque sends GET).
    """
    configured = await SettingsService.get(db, "app_base_url")
    if configured and configured.value and configured.value.strip():
        return configured.value.strip().rstrip("/")
    return get_external_base_url(request)


async def verify_vehicle_access(
    db: AsyncSession,
    vin: str,
    current_user: User | None,
    require_write: bool = False,
) -> Vehicle:
    """Verify vehicle exists and user has access, return it.

    Shared by all vehicle-LiveLink endpoints. ``require_write=True`` (passed by
    the two mutating DTC routes) demands a write-share; reads keep the default.
    """
    vin = vin.upper().strip()
    return await get_vehicle_or_403(vin, current_user, db, require_write=require_write)


def _union_capabilities(devices: Sequence[LiveLinkDevice]) -> list[str]:
    """Capability values every linked device collectively supports.

    A kind with no registered module contributes nothing. That is the safe
    direction: an unknown source shows no capability-gated tab rather than
    all of them, and the warning says which kind to go look at.
    """
    registry = default_registry()
    caps: set[str] = set()
    for device in devices:
        module = registry.get_module(device.kind)
        if module is None:
            logger.warning(
                "Device %s has unregistered kind %r; it contributes no capabilities",
                device.device_id,
                device.kind,
            )
            continue
        caps.update(c.value for c in module.capabilities)
    return sorted(caps)


def _drive_source(devices: Sequence[LiveLinkDevice]) -> LiveLinkDevice | None:
    """The device a vehicle's status describes.

    The most recently seen one that can drive a session (`devices` comes
    newest first), else the most recently seen of any kind. Enabled ones
    first: a dongle switched off mid-drive freezes at ECU on, and it may well
    have been heard from after the one that replaced it (FB-6).
    """
    registry = default_registry()
    for device in _enabled_first(devices):
        if Capability.DRIVE_SESSION in registry.capabilities_for(device.kind):
            return device
    return next(iter(_enabled_first(devices)), None)


def _enabled_first(devices: Sequence[LiveLinkDevice]) -> list[LiveLinkDevice]:
    """`devices` with the enabled ones first, each group still newest first."""
    return sorted(devices, key=lambda device: not device.enabled)


# =============================================================================
# Status Endpoint (for live dashboard polling)
# =============================================================================


@router.get("/status", response_model=VehicleLiveLinkStatus)
async def get_vehicle_livelink_status(
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get live status for a vehicle's LiveLink connection.

    This endpoint is polled every 5 seconds by the frontend for live updates.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Returns:**
    - Device status (online/offline)
    - ECU status
    - Last seen timestamp
    - Current session info
    - Latest telemetry values

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    livelink_service = LiveLinkService(db)
    telemetry_service = TelemetryService(db)
    session_service = SessionService(db)

    # Every linked device, not just the most recent one: `capabilities` is a
    # union and a vehicle may carry more than one source.
    devices = await livelink_service.list_devices_by_vin(vin)
    # The ECU, signal, battery and drive chip come from the vehicle's drive
    # source, the most recently seen DRIVE_SESSION device (R7). Taking them
    # from whichever device reported last let a propane sensor that publishes
    # every few seconds blank them between WiCAN frames.
    device = _drive_source(devices)
    capabilities = _union_capabilities(devices)
    # The integrations card's rule, not `device_status == 'online'`: Torque
    # never leaves 'unknown', and a disabled device freezes at its last status.
    # Any linked device reporting means the vehicle is reachable. No device,
    # nothing to be online and no setting worth reading.
    timeout = await livelink_service.get_device_offline_timeout_minutes() if devices else 0
    now = utc_now()
    online = any(device_is_online(d, timeout, now) for d in devices)
    sensors = await live_sensors(db, devices, timeout, now)

    # Get latest telemetry values
    latest_values = await telemetry_service.get_latest_values(vin)
    all_params = await telemetry_service.get_all_parameters()

    # Build latest values with thresholds
    latest_with_thresholds = []
    for lv in latest_values:
        param = all_params.get(lv.param_key)
        band = alert_band(lv.value, param) if param else None

        latest_with_thresholds.append(
            TelemetryLatestValue(
                param_key=lv.param_key,
                value=lv.value,
                unit=param.unit if param else None,
                display_name=param.display_name if param else lv.param_key,
                timestamp=lv.timestamp,
                warning_min=param.warning_min if param else None,
                warning_max=param.warning_max if param else None,
                critical_max=param.critical_max if param else None,
                in_warning=band is not None,
                alert_band=band,
                show_on_dashboard=bool(param.show_on_dashboard) if param else True,
            )
        )

    # Get current session info
    current_session_id = None
    session_started_at = None
    session_duration_seconds = None

    if device and device.current_session_id:
        current_session = await session_service.get_session(device.current_session_id)
        # The pointer can hold a closed session (one awaiting a reopen). That's
        # not a drive in progress, so it isn't reported as one.
        if current_session and current_session.ended_at is None:
            current_session_id = current_session.id
            session_started_at = current_session.started_at
            if session_started_at:
                # Normalize to naive UTC for comparison
                if session_started_at.tzinfo is not None:
                    session_started_at = session_started_at.replace(tzinfo=None)
                session_duration_seconds = int((utc_now() - session_started_at).total_seconds())

    return VehicleLiveLinkStatus(
        vin=vin,
        device_id=device.device_id if device else None,
        kind=device.kind if device else None,
        capabilities=capabilities,
        # Follows `online`, so the two can't disagree on a multi-device vehicle.
        device_status="online" if online else "offline",
        online=online,
        ecu_status=device.ecu_status if device else "unknown",  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
        # The vehicle's last contact, from whichever enabled device that was.
        last_seen=_enabled_first(devices)[0].last_seen if devices else None,
        battery_voltage=device.battery_voltage if device else None,
        rssi=device.rssi if device else None,
        current_session_id=current_session_id,
        session_started_at=session_started_at,
        session_duration_seconds=session_duration_seconds,
        latest_values=latest_with_thresholds,
        sensors=sensors,
    )


@router.get("/parameters", response_model=LiveLinkParameterListResponse)
async def list_vehicle_parameters(
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    List the parameters this vehicle actually reports.

    The admin `/api/livelink/parameters` catalog is global: it holds every
    parameter any device has ever sent, fleet-wide. Charting from it offers a
    propane trailer a list of engine PIDs that can only ever draw an empty
    graph. Scoping to `get_latest_values` reuses its staleness rule, so a
    parameter the rest of the vehicle has left behind drops out of the picker
    the same way it drops off the live dashboard.

    **Security:**
    - Requires authentication and access to the vehicle
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    service = TelemetryService(db)
    reported = {lv.param_key for lv in await service.get_latest_values(vin)}
    catalog = await service.get_all_parameters()
    rows = [p for key, p in catalog.items() if key in reported]

    return LiveLinkParameterListResponse(
        parameters=[LiveLinkParameterResponse.model_validate(p) for p in rows],
        total=len(rows),
    )


# =============================================================================
# Telemetry Endpoints
# =============================================================================


@router.get("/telemetry", response_model=TelemetryQueryResponse)
async def get_vehicle_telemetry(
    vin: str,
    start: datetime = Query(..., description="Start of time range"),
    end: datetime = Query(..., description="End of time range"),
    param_keys: str | None = Query(None, description="Comma-separated parameter keys"),
    limit: int = Query(10000, ge=1, le=100000, description="Max data points per parameter"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get historical telemetry data for a vehicle.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Query Parameters:**
    - **start**: Start timestamp (required)
    - **end**: End timestamp (required)
    - **param_keys**: Comma-separated list of parameter keys (optional, all if not specified)
    - **limit**: Maximum data points per parameter (default 10000)

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    telemetry_service = TelemetryService(db)

    # Parse param_keys
    keys_list = None
    if param_keys:
        keys_list = [k.strip() for k in param_keys.split(",") if k.strip()]

    # Query telemetry
    telemetry_data = await telemetry_service.get_telemetry_range(
        vin=vin,
        start=start,
        end=end,
        param_keys=keys_list,
        limit=limit,
    )

    # Group by param_key and calculate stats
    all_params = await telemetry_service.get_all_parameters()
    series_by_key: dict[str, list] = {}

    for point in telemetry_data:
        if point.param_key not in series_by_key:
            series_by_key[point.param_key] = []
        series_by_key[point.param_key].append({"timestamp": point.timestamp, "value": point.value})

    # Build response series
    series = []
    total_points = 0
    for param_key, data_points in series_by_key.items():
        param = all_params.get(param_key)
        values = [p["value"] for p in data_points]

        series.append(
            TelemetrySeriesResponse(
                param_key=param_key,
                display_name=param.display_name if param else param_key,
                unit=param.unit if param else None,
                data=data_points,
                min_value=min(values) if values else None,
                max_value=max(values) if values else None,
                avg_value=sum(values) / len(values) if values else None,
            )
        )
        total_points += len(data_points)

    return TelemetryQueryResponse(
        vin=vin,
        start=start,
        end=end,
        series=series,
        total_points=total_points,
    )


# =============================================================================
# Session Endpoints
# =============================================================================


@router.get("/sessions", response_model=DriveSessionListResponse)
async def list_vehicle_sessions(
    vin: str,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    start: datetime | None = Query(None, description="Filter sessions starting after this time"),
    end: datetime | None = Query(None, description="Filter sessions ending before this time"),
    include_stationary: bool = Query(
        True, description="Include sessions with no evidence the vehicle moved"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get drive sessions for a vehicle.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Query Parameters:**
    - **limit**: Max results (default 50)
    - **offset**: Pagination offset
    - **start**: Filter by start time
    - **end**: Filter by end time
    - **include_stationary**: Include sessions in which nothing moved. The
      pre-v3.3.0 rule opened a drive whenever the dongle reached the broker, so
      a parked vehicle checking in became one. Defaults True, so no existing
      caller loses history. Filters on MOVEMENT rather than on which rule cut
      the session, because plenty of pre-v3.3.0 sessions are real journeys.

    `stationary_total` is reported either way, so a view that hides them can say
    how many it is holding back rather than appear empty for no reason.

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    session_service = SessionService(db)

    sessions = await session_service.get_vehicle_sessions(
        vin=vin,
        limit=limit,
        offset=offset,
        start=start,
        end=end,
        include_stationary=include_stationary,
    )
    total = await session_service.get_session_count(vin, include_stationary=include_stationary)
    stationary_total = await session_service.get_stationary_session_count(vin)

    return DriveSessionListResponse(
        sessions=[DriveSessionResponse.model_validate(s) for s in sessions],
        total=total,
        stationary_total=stationary_total,
    )


@router.get("/sessions/{session_id}", response_model=DriveSessionDetailResponse)
async def get_session_detail(
    vin: str,
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get detailed information about a drive session.

    **Path Parameters:**
    - **vin**: Vehicle VIN
    - **session_id**: Session ID

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    session_service = SessionService(db)
    session = await session_service.get_session(session_id)

    if not session:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")

    if session.vin != vin:
        raise HTTPException(status_code=404, detail="Session does not belong to this vehicle")

    # The drive's own window, the one its figures come from: this device's
    # rows only, and a touching earlier drive keeps the sample they share.
    parameters_recorded, data_points_count = await session_service.recorded_telemetry(session)

    # Get DTCs that appeared/cleared during session
    # This is a simplified implementation
    dtcs_appeared = []
    dtcs_cleared = []

    return DriveSessionDetailResponse(
        id=session.id,
        vin=session.vin,
        device_id=session.device_id,
        started_at=session.started_at,
        ended_at=session.ended_at,
        duration_seconds=session.duration_seconds,
        start_odometer=session.start_odometer,
        end_odometer=session.end_odometer,
        distance_km=session.distance_km,
        avg_speed=session.avg_speed,
        max_speed=session.max_speed,
        avg_rpm=session.avg_rpm,
        max_rpm=session.max_rpm,
        avg_coolant_temp=session.avg_coolant_temp,
        max_coolant_temp=session.max_coolant_temp,
        avg_throttle=session.avg_throttle,
        max_throttle=session.max_throttle,
        avg_fuel_level=session.avg_fuel_level,
        fuel_used_estimate=session.fuel_used_estimate,
        created_at=session.created_at,
        parameters_recorded=parameters_recorded,
        data_points_count=data_points_count,
        dtcs_appeared=dtcs_appeared,
        dtcs_cleared=dtcs_cleared,
    )


# =============================================================================
# DTC Endpoints
# =============================================================================


@router.get("/dtcs", response_model=VehicleDTCListResponse)
async def list_vehicle_dtcs(
    vin: str,
    include_cleared: bool = Query(False, description="Include cleared DTCs"),
    cleared_only: bool = Query(False, description="Only cleared DTCs (filtered before the limit)"),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get DTCs for a vehicle.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Query Parameters:**
    - **include_cleared**: Include cleared DTCs (default false)
    - **cleared_only**: Only cleared DTCs, filtered before the limit (default false)
    - **limit**: Max results

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    dtc_service = DTCService(db)

    if cleared_only:
        dtcs = await dtc_service.get_dtc_history(vin, include_active=False, limit=limit)
    elif include_cleared:
        dtcs = await dtc_service.get_dtc_history(vin, include_active=True, limit=limit)
    else:
        dtcs = await dtc_service.get_active_dtcs(vin, limit=limit)

    counts = await dtc_service.get_dtc_counts(vin)

    # Enrich with lookup data
    enriched = []
    for dtc in dtcs:
        enriched_data = await dtc_service.enrich_dtc_response(dtc)
        enriched.append(VehicleDTCResponse(**enriched_data))

    return VehicleDTCListResponse(
        dtcs=enriched,
        total=len(enriched),
        active_count=counts["active"],
        critical_count=counts["critical"],
    )


@router.get("/dtcs/{dtc_id}", response_model=VehicleDTCResponse)
async def get_dtc_detail(
    vin: str,
    dtc_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get detailed information about a DTC.

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)

    dtc_service = DTCService(db)

    # Get DTC by ID
    from app.models.vehicle_dtc import VehicleDTC

    result = await db.execute(select(VehicleDTC).where(VehicleDTC.id == dtc_id))
    dtc = result.scalar_one_or_none()

    if not dtc:
        raise HTTPException(status_code=404, detail=f"DTC {dtc_id} not found")

    if dtc.vin.upper() != vin.upper():
        raise HTTPException(status_code=404, detail="DTC does not belong to this vehicle")

    enriched = await dtc_service.enrich_dtc_response(dtc)
    return VehicleDTCResponse(**enriched)


@router.put("/dtcs/{dtc_id}", response_model=VehicleDTCResponse)
async def update_dtc(
    vin: str,
    dtc_id: int,
    updates: VehicleDTCUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Update a DTC (user notes, custom description/severity).

    **Security:**
    - Requires authentication
    """
    # Annotating a DTC is a child-record write -> write-share required (D-4).
    await verify_vehicle_access(db, vin, current_user, require_write=True)

    dtc_service = DTCService(db)

    # Verify DTC belongs to vehicle
    from app.models.vehicle_dtc import VehicleDTC

    result = await db.execute(select(VehicleDTC).where(VehicleDTC.id == dtc_id))
    dtc = result.scalar_one_or_none()

    if not dtc or dtc.vin.upper() != vin.upper():
        raise HTTPException(status_code=404, detail=f"DTC {dtc_id} not found for this vehicle")

    # Update
    updated = await dtc_service.update_dtc(dtc, updates.model_dump(exclude_unset=True))

    enriched = await dtc_service.enrich_dtc_response(updated)
    return VehicleDTCResponse(**enriched)


@router.post("/dtcs/{dtc_id}/clear", response_model=DTCClearResponse)
async def clear_dtc(
    vin: str,
    dtc_id: int,
    request: DTCClearRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Mark a DTC as cleared.

    **Security:**
    - Requires authentication
    """
    # Clearing a DTC mutates the child record -> write-share required (D-4).
    await verify_vehicle_access(db, vin, current_user, require_write=True)

    # Verify DTC belongs to vehicle
    from app.models.vehicle_dtc import VehicleDTC

    result = await db.execute(select(VehicleDTC).where(VehicleDTC.id == dtc_id))
    dtc = result.scalar_one_or_none()

    if not dtc or dtc.vin.upper() != vin.upper():
        raise HTTPException(status_code=404, detail=f"DTC {dtc_id} not found for this vehicle")

    dtc_service = DTCService(db)
    cleared_at = await dtc_service.clear_dtc(dtc_id, notes=request.notes)

    if cleared_at is None:
        raise HTTPException(status_code=404, detail=f"DTC {dtc_id} not found")

    return DTCClearResponse(
        success=True,
        dtc_id=dtc_id,
        code=dtc.code,
        cleared_at=cleared_at,
    )


# =============================================================================
# Export Endpoints
# =============================================================================


@router.get("/export/telemetry")
async def export_telemetry(
    vin: str,
    start: datetime = Query(..., description="Start of export range"),
    end: datetime = Query(..., description="End of export range"),
    format: str = Query("csv", description="Export format: csv or json"),
    param_keys: str | None = Query(None, description="Comma-separated parameter keys"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Export telemetry data as CSV or JSON.

    **Query Parameters:**
    - **start**: Start timestamp
    - **end**: End timestamp
    - **format**: 'csv' or 'json' (default csv)
    - **param_keys**: Comma-separated parameter keys (optional)

    **Security:**
    - Requires authentication
    """
    vehicle = await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()
    tag = download_tag(vehicle, vehicle.nickname)

    telemetry_service = TelemetryService(db)

    keys_list = None
    if param_keys:
        keys_list = [k.strip() for k in param_keys.split(",") if k.strip()]

    telemetry_data = await telemetry_service.get_telemetry_range(
        vin=vin,
        start=start,
        end=end,
        param_keys=keys_list,
        limit=100000,
    )

    if format.lower() == "json":
        # JSON export
        export_data = [
            {
                "timestamp": t.timestamp.isoformat(),
                "param_key": t.param_key,
                "value": t.value,
            }
            for t in telemetry_data
        ]

        return StreamingResponse(
            iter([json.dumps(export_data, indent=2)]),
            media_type="application/json",
            headers={
                "Content-Disposition": f"attachment; filename=telemetry_{tag}_{start.date()}_{end.date()}.json"
            },
        )

    # CSV export
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["timestamp", "param_key", "value"])

    for t in telemetry_data:
        # param_key is device-supplied -> sanitize against CSV formula injection.
        writer.writerow(sanitize_csv_row([t.timestamp.isoformat(), t.param_key, t.value]))

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=telemetry_{tag}_{start.date()}_{end.date()}.csv"
        },
    )


@router.get("/export/sessions")
async def export_sessions(
    vin: str,
    start: datetime | None = Query(None, description="Filter by start time"),
    end: datetime | None = Query(None, description="Filter by end time"),
    format: str = Query("csv", description="Export format: csv or json"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Export drive sessions as CSV or JSON.

    **Query Parameters:**
    - **start**: Filter sessions starting after this time
    - **end**: Filter sessions ending before this time
    - **format**: 'csv' or 'json' (default csv)

    **Security:**
    - Requires authentication
    """
    vehicle = await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()
    tag = download_tag(vehicle, vehicle.nickname)

    session_service = SessionService(db)

    sessions = await session_service.get_vehicle_sessions(
        vin=vin,
        limit=1000,
        start=start,
        end=end,
    )

    if format.lower() == "json":
        export_data = [
            {
                "id": s.id,
                "started_at": s.started_at.isoformat() if s.started_at else None,
                "ended_at": s.ended_at.isoformat() if s.ended_at else None,
                "duration_seconds": s.duration_seconds,
                "distance_km": s.distance_km,
                "avg_speed": s.avg_speed,
                "max_speed": s.max_speed,
                "avg_rpm": s.avg_rpm,
                "max_rpm": s.max_rpm,
            }
            for s in sessions
        ]

        return StreamingResponse(
            iter([json.dumps(export_data, indent=2)]),
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=sessions_{tag}.json"},
        )

    # CSV export
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "id",
            "started_at",
            "ended_at",
            "duration_seconds",
            "distance_km",
            "avg_speed",
            "max_speed",
            "avg_rpm",
            "max_rpm",
        ]
    )

    for s in sessions:
        # Blank only for None: a parked session's 0 s and 0.0 km are values (G4-05).
        measured = [
            s.duration_seconds,
            s.distance_km,
            s.avg_speed,
            s.max_speed,
            s.avg_rpm,
            s.max_rpm,
        ]
        writer.writerow(
            sanitize_csv_row(
                [
                    s.id,
                    s.started_at.isoformat() if s.started_at else "",
                    s.ended_at.isoformat() if s.ended_at else "",
                    *("" if v is None else v for v in measured),
                ]
            )
        )

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=sessions_{tag}.csv"},
    )


# =============================================================================
# Trip + Location Endpoints (#118, Task 10)
# =============================================================================


@router.get("/trips", response_model=TripListResponse)
async def get_trips(
    vin: str,
    limit: int = Query(50, ge=1, le=500, description="Max trips to return"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> TripListResponse:
    """
    Get GPS-tracked trips (drive sessions with >=1 location point) for a vehicle.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Query Parameters:**
    - **limit**: Max trips to return, newest first (default 50)

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    trips = await LocationService(db).get_trips(vin, limit=limit)
    return TripListResponse(trips=[TripSummary(**t) for t in trips])


@router.get("/trips/{session_id}/points", response_model=TripPointsResponse)
async def get_trip_points(
    vin: str,
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> TripPointsResponse:
    """
    Get a trip's GPS points as an ordered polyline (for map rendering).

    **Path Parameters:**
    - **vin**: Vehicle VIN
    - **session_id**: Drive session ID

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    session_service = SessionService(db)
    session = await session_service.get_session(session_id)

    if not session:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")

    if session.vin != vin:
        raise HTTPException(status_code=404, detail="Session does not belong to this vehicle")

    points = await LocationService(db).get_trip_points(vin, session_id)
    return TripPointsResponse(
        session_id=session_id,
        points=[
            LocationPointOut(
                id=p.id,
                timestamp=p.timestamp,
                latitude=float(p.latitude),
                longitude=float(p.longitude),
                speed=float(p.speed) if p.speed is not None else None,
                heading=float(p.heading) if p.heading is not None else None,
                altitude=float(p.altitude) if p.altitude is not None else None,
            )
            for p in points
        ],
    )


@router.get("/location/last", response_model=LastLocationResponse | None)
async def get_last_location(
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> LastLocationResponse | None:
    """
    Get the vehicle's most recent GPS location point, if any.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Security:**
    - Requires authentication
    """
    await verify_vehicle_access(db, vin, current_user)
    vin = vin.upper().strip()

    point = await LocationService(db).get_last_location(vin)
    if point is None:
        return None

    return LastLocationResponse(
        latitude=float(point.latitude),
        longitude=float(point.longitude),
        timestamp=point.timestamp,
        speed=float(point.speed) if point.speed is not None else None,
        heading=float(point.heading) if point.heading is not None else None,
        altitude=float(point.altitude) if point.altitude is not None else None,
        drive_session_id=point.drive_session_id,
    )


@router.patch("/location-tracking", response_model=LocationTrackingResponse)
async def update_location_tracking(
    vin: str,
    payload: LocationTrackingUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> LocationTrackingResponse:
    """
    Set the vehicle's GPS location-tracking opt-out flag (R1-H4).

    Torque ingest reads ``Vehicle.location_tracking_enabled`` to decide
    whether to persist GPS breadcrumbs; this is the only setter for it.

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Security:**
    - Requires authentication AND a write-share (or ownership/admin) --
      a read-only share must be rejected.
    """
    vehicle = await verify_vehicle_access(db, vin, current_user, require_write=True)

    vehicle.location_tracking_enabled = payload.enabled
    await db.commit()

    return LocationTrackingResponse(location_tracking_enabled=vehicle.location_tracking_enabled)


# =============================================================================
# Torque Source Registration Endpoints (Task 13, owner-scoped)
# =============================================================================


@router.post("/torque-sources", response_model=TorqueSourceCreateResponse)
async def create_torque_source(
    vin: str,
    payload: TorqueSourceCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> TorqueSourceCreateResponse:
    """
    Register a new Torque Pro upload source for this vehicle.

    Returns the ready-to-paste Torque "Upload URL" plus the raw device token
    embedded in it -- both are shown ONCE; the token is stored hashed and
    cannot be retrieved again (revoke and create a new source instead).

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Security:**
    - Requires vehicle OWNERSHIP (a write-share does NOT pass) -- matches the
      per-device admin ops in livelink_admin.py.
    """
    vin = vin.upper().strip()
    await get_vehicle_for_owner_or_403(vin, current_user, db)

    device, raw_token = await TorqueService(db).create_source(vin, payload.label)
    await db.commit()

    base_url = await _integration_base_url(request, db)
    upload_url = f"{base_url}/api/v1/torque/{raw_token}/upload"

    return TorqueSourceCreateResponse(
        device_id=device.device_id,
        label=device.label,
        upload_url=upload_url,
        token=raw_token,
    )


@router.get("/torque-sources", response_model=TorqueSourceListResponse)
async def list_torque_sources(
    vin: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> TorqueSourceListResponse:
    """
    List this vehicle's registered Torque Pro sources (no token).

    **Path Parameters:**
    - **vin**: Vehicle VIN

    **Security:**
    - Requires vehicle OWNERSHIP (a write-share does NOT pass).
    """
    vin = vin.upper().strip()
    await get_vehicle_for_owner_or_403(vin, current_user, db)

    result = await db.execute(
        select(LiveLinkDevice)
        .where(LiveLinkDevice.vin == vin, LiveLinkDevice.kind == "torque")
        .order_by(LiveLinkDevice.created_at.desc())
    )
    devices = result.scalars().all()

    return TorqueSourceListResponse(
        sources=[
            TorqueSourceResponse(
                device_id=d.device_id,
                label=d.label,
                device_status=d.device_status,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
                last_seen=d.last_seen,
                created_at=d.created_at,
            )
            for d in devices
        ]
    )


@router.delete("/torque-sources/{device_id}", status_code=204)
async def delete_torque_source(
    vin: str,
    device_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> None:
    """
    Revoke (delete) a Torque Pro source.

    **R1-H5:** loads the device and verifies it belongs to THIS vin (the
    normalized path vin) AND is kind='torque' before deleting -- an owner of
    VIN-A must not be able to delete VIN-B's device by supplying B's
    device_id. Never hands device_id to the unscoped
    ``LiveLinkService.delete_device``.

    **Path Parameters:**
    - **vin**: Vehicle VIN
    - **device_id**: Torque source device id

    **Security:**
    - Requires vehicle OWNERSHIP (a write-share does NOT pass).
    """
    vin = vin.upper().strip()
    await get_vehicle_for_owner_or_403(vin, current_user, db)

    device = await LiveLinkService(db).get_device_by_id(device_id)
    if device is None or device.vin != vin or device.kind != "torque":
        raise HTTPException(status_code=404, detail="Torque source not found")

    await db.delete(device)
    await db.commit()
