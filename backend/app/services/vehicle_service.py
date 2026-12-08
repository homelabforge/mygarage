"""Vehicle business logic service layer."""

import logging
import shutil
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.constants.fuel import has_def_capacity, is_diesel_vehicle
from app.constants.wheel_layouts import TRAILER_TYPES
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.vehicle import VehicleCreate, VehicleUpdate
from app.services.attachment_cleanup import purge_vehicle_attachments, unlink_contained
from app.services.hours_service import set_manual_current_hours
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils.logging_utils import sanitize_for_log
from app.utils.vehicle_key import generate_vehicle_key, is_synthetic_key
from app.utils.vin import validate_vin

logger = logging.getLogger(__name__)

# #211 — vehicle fields the periodic inspection engine reads. The first set
# may turn the engine on or off for the vehicle, so a change reactivates a
# paused rule, and so does a corrected X.1 deadline (someone who dismissed a
# reminder a misread X.1 made overdue); the second only changes the cadence.
_INSPECTION_REACTIVATING_FIELDS = frozenset(
    {"first_registration_date", "registration_country", "sold_date", "inspection_due_date"}
)
_INSPECTION_CADENCE_FIELDS = frozenset({"vehicle_type", "fuel_type", "fuel_type_secondary"})

DEF_CAPACITY_NON_DIESEL_DETAIL = "DEF tank capacity applies only to diesel vehicles"
DEF_CAPACITY_CLEAR_FIRST_DETAIL = (
    "Changing fuel type away from diesel requires clearing the DEF tank capacity first"
)


def _check_def_capacity_gate(
    *,
    fuel_type: str | None,
    fuel_type_secondary: str | None,
    def_tank_capacity_liters: Decimal | float | int | None,
    capacity_was_explicitly_set: bool,
) -> None:
    """Reject 400 when the resulting state has DEF capacity on a non-diesel vehicle.

    Evaluates the *prospective* (post-write) combination of fuel type and
    capacity. Setting capacity to None/0 is always allowed regardless of
    fuel type. When capacity is left as-is (not part of this write) but the
    resulting fuel type is non-diesel, the message tells the caller to
    clear the capacity explicitly rather than silently nulling a value the
    user set.
    """
    if not has_def_capacity(def_tank_capacity_liters):
        return
    if is_diesel_vehicle(fuel_type, fuel_type_secondary):
        return
    if capacity_was_explicitly_set:
        raise HTTPException(status_code=400, detail=DEF_CAPACITY_NON_DIESEL_DETAIL)
    raise HTTPException(status_code=400, detail=DEF_CAPACITY_CLEAR_FIRST_DETAIL)


def _apply_identity_change(vehicle: Vehicle, update_data: dict[str, Any]) -> None:
    """Check an identifier change against the stored key, in place (#226).

    The key never changes. A vehicle whose key is a real VIN (including one
    entered with a generated VIN as a workaround) can switch to a serial, HIN,
    chassis number, asset tag or none, and back to 'vin'. A vehicle keyed by a
    generated Q key has no VIN to go back to: claiming one would need a primary
    key rewrite across every table, so it is refused.
    """
    if "identifier_type" not in update_data and "identifier" not in update_data:
        return
    kind = update_data.get("identifier_type", vehicle.identifier_type)
    value = update_data.get("identifier", vehicle.identifier)
    if kind == "vin":
        if is_synthetic_key(vehicle.vin) or not validate_vin(vehicle.vin)[0]:
            raise HTTPException(
                status_code=422,
                detail="This vehicle was added without a VIN, so it can't be switched to one",
            )
        update_data["identifier"] = None
    elif kind == "none":
        update_data["identifier"] = None
    elif not value:
        raise HTTPException(status_code=422, detail=f"An identifier is required for '{kind}'")


def _type_change_moves_brakes(old: str | None, new: str | None) -> bool:
    """Whether a type change can move the brakes: into or out of a trailer type.

    A trailer's axles and brakes come from its trailer details and a motor
    vehicle's don't, so only these changes can leave a brake reminder stale.
    """
    return old != new and (old in TRAILER_TYPES or new in TRAILER_TYPES)


class VehicleService:
    """Service for managing vehicle business logic."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_vehicles(
        self, current_user: User | None, skip: int = 0, limit: int = 100
    ) -> tuple[list[Vehicle], int]:
        """
        Get list of vehicles for the current user.

        Includes both owned vehicles and vehicles shared with the user.

        Args:
            current_user: The authenticated user (None if auth_mode='none')
            skip: Number of records to skip (pagination)
            limit: Maximum number of records to return

        Returns:
            Tuple of (vehicles list, total count)
        """
        try:
            # One filter for the results query AND the count below it: a scoped
            # list reported with an unscoped total leaks how many vehicles exist.
            # Imported here, not at module scope, like every other auth import in
            # this file.
            from app.services.auth import visible_vehicles_filter

            ownership_filter = visible_vehicles_filter(current_user)

            # Get vehicles with pagination. The vin breaks created_at ties, so
            # vehicles added in the same second don't swap pages between requests.
            query = select(Vehicle).order_by(Vehicle.created_at.desc(), Vehicle.vin)
            if ownership_filter is not None:
                query = query.where(ownership_filter)
            result = await self.db.execute(query.offset(skip).limit(limit))
            vehicles = list(result.scalars().all())

            # Get total count with same filter
            count_query = select(func.count()).select_from(Vehicle)
            if ownership_filter is not None:
                count_query = count_query.where(ownership_filter)
            count_result = await self.db.execute(count_query)
            total = count_result.scalar_one()

            return vehicles, total

        except OperationalError as e:
            logger.error("Database connection error listing vehicles: %s", sanitize_for_log(e))
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    async def get_vehicle(self, vin: str, current_user: User | None) -> Vehicle:
        """
        Get a specific vehicle by VIN with ownership check.

        Args:
            vin: Vehicle VIN
            current_user: The authenticated user

        Returns:
            Vehicle object

        Raises:
            HTTPException: 404 if not found, 403 if not authorized
        """
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        vehicle = await get_vehicle_or_403(vin, current_user, self.db)
        return vehicle

    async def _resync_inspection(self, vehicle: Vehicle, *, force_reactivate: bool) -> bool:
        """Hand the vehicle to the inspection engine after its own commit (#211).

        A failed sync logs and rolls back, which expires the saved vehicle, and
        the response still reads it, so it's reloaded then. Only then: a lock
        that timed out on PostgreSQL leaves no rollback and a dead transaction.
        Returns False for that one, from `resync_vehicle`.
        """
        from app.services.inspection_schedule_service import resync_vehicle

        ran = await resync_vehicle(self.db, vehicle.vin, force_reactivate=force_reactivate)
        # Not expired_attributes: relationships that were never loaded sit in it for good.
        if inspect(vehicle).expired:
            await self.db.refresh(vehicle)
        return ran

    async def _resync_brakes(self, vehicle: Vehicle) -> None:
        """Bring the brake reminders in step after a type change into or out of a trailer.

        Runs after the vehicle's own commit, in its own transaction. A failure
        only logs, since the type change is already saved.
        """
        from app.services.brake_service import BrakeService

        vin = vehicle.vin
        try:
            await BrakeService(self.db).resync_after_type_change(vin)
        except Exception as e:
            await self.db.rollback()
            logger.error(
                "Brake reminder sync failed for %s: %s", sanitize_for_log(vin), sanitize_for_log(e)
            )
            # The rollback expired the saved vehicle, and the response still reads it.
            await self.db.refresh(vehicle)

    async def create_vehicle(
        self, vehicle_data: VehicleCreate, current_user: User | None
    ) -> Vehicle:
        """
        Create a new vehicle.

        Args:
            vehicle_data: Vehicle creation data
            current_user: The authenticated user (will be assigned as owner, None if auth_mode='none')

        Returns:
            Created Vehicle object

        Raises:
            HTTPException: 400 if VIN already exists
        """
        try:
            vehicle_dict = vehicle_data.model_dump()
            if vehicle_data.identifier_type == "vin":
                # Check if VIN already exists
                result = await self.db.execute(
                    select(Vehicle).where(Vehicle.vin == vehicle_data.vin)
                )
                if result.scalar_one_or_none():
                    raise HTTPException(
                        status_code=400,
                        detail=f"Vehicle with VIN {vehicle_data.vin} already exists",
                    )
            else:
                # No VIN (#226): the vehicle is keyed by a generated Q key. A
                # collision is ~33^-16; checking costs one indexed lookup.
                vehicle_dict["vin"] = await self._unused_vehicle_key()

            # R2-H1: current_hours is retired as a source-of-truth column write —
            # pop it out of the setattr dict and route it into the authoritative
            # hours_records history instead (see set_manual_current_hours). It
            # stays in VehicleCreate/VehicleBase for API compat only.
            submitted_current_hours: Decimal | None = vehicle_dict.pop("current_hours", None)
            _check_def_capacity_gate(
                fuel_type=vehicle_dict.get("fuel_type"),
                fuel_type_secondary=vehicle_dict.get("fuel_type_secondary"),
                def_tank_capacity_liters=vehicle_dict.get("def_tank_capacity_liters"),
                capacity_was_explicitly_set=True,
            )
            if current_user is not None:
                vehicle_dict["user_id"] = current_user.id  # Assign ownership
                username = current_user.username
            else:
                username = "guest"

            vehicle = Vehicle(**vehicle_dict)
            self.db.add(vehicle)
            if submitted_current_hours is not None:
                # Flush first so vehicle.vin exists for the hours row's FK
                # (PRAGMA foreign_keys=ON in prod/tests) before it's inserted.
                await self.db.flush()
                await set_manual_current_hours(
                    self.db, vehicle.vin, submitted_current_hours, commit=False
                )
            await self.db.commit()
            await self.db.refresh(vehicle)

            logger.info(
                "Created vehicle: %s (%s) for user %s",
                sanitize_for_log(vehicle.vin),
                sanitize_for_log(vehicle.nickname),
                sanitize_for_log(username),
            )

            # #211 — a first registration date is what the inspection engine
            # schedules from; without one it has nothing to do yet.
            if vehicle.first_registration_date is not None:
                await self._resync_inspection(vehicle, force_reactivate=True)

            return vehicle

        except HTTPException:
            raise
        except IntegrityError as e:
            await self.db.rollback()
            logger.error(
                "Database constraint violation creating vehicle: %s",
                sanitize_for_log(e),
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Vehicle with VIN {vehicle_data.vin} already exists"
                    if vehicle_data.vin
                    else "Vehicle could not be created (duplicate key)"
                ),
            )
        except OperationalError as e:
            await self.db.rollback()
            logger.error("Database connection error creating vehicle: %s", sanitize_for_log(e))
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    async def _unused_vehicle_key(self) -> str:
        """A generated key no vehicle holds yet (#226)."""
        for _ in range(5):
            key = generate_vehicle_key()
            taken = await self.db.execute(select(Vehicle.vin).where(Vehicle.vin == key))
            if taken.scalar_one_or_none() is None:
                return key
        raise HTTPException(status_code=503, detail="Could not allocate a vehicle key")

    async def update_vehicle(
        self, vin: str, vehicle_data: VehicleUpdate, current_user: User | None
    ) -> Vehicle:
        """
        Update an existing vehicle.

        Args:
            vin: Vehicle VIN
            vehicle_data: Vehicle update data
            current_user: The authenticated user

        Returns:
            Updated Vehicle object

        Raises:
            HTTPException: 404 if not found, 403 if not authorized
        """
        from app.services.auth import get_vehicle_for_owner_or_403

        vin = vin.upper().strip()

        try:
            # Editing identity metadata (make/model/VIN/nickname/color) is
            # OWNER-only (D-2): a write-share may add child records but must not
            # mutate the vehicle row itself.
            vehicle = await get_vehicle_for_owner_or_403(vin, current_user, self.db)
            # Off the row, not the copy the session holds: the certificate import
            # loads it before a read of up to 90 s, and the type can change meanwhile.
            await self.db.refresh(vehicle)
            old_type = vehicle.vehicle_type

            # Update fields (only fields explicitly present in the payload)
            update_data = vehicle_data.model_dump(exclude_unset=True)
            # R2-H1: current_hours is retired as a source-of-truth column write —
            # pop it out of the setattr dict (exclude_unset means an omitted
            # current_hours does nothing) and route a submitted value into the
            # authoritative hours_records history instead. An explicit `null`
            # is popped too (never setattr'd) but does not create a row — a
            # manual hours reading can't be a null Decimal.
            submitted_current_hours: Decimal | None = update_data.pop("current_hours", None)
            _check_def_capacity_gate(
                fuel_type=update_data.get("fuel_type", vehicle.fuel_type),
                fuel_type_secondary=update_data.get(
                    "fuel_type_secondary", vehicle.fuel_type_secondary
                ),
                def_tank_capacity_liters=update_data.get(
                    "def_tank_capacity_liters", vehicle.def_tank_capacity_liters
                ),
                capacity_was_explicitly_set="def_tank_capacity_liters" in update_data,
            )
            _apply_identity_change(vehicle, update_data)
            for field, value in update_data.items():
                setattr(vehicle, field, value)

            if submitted_current_hours is not None:
                await set_manual_current_hours(
                    self.db, vehicle.vin, submitted_current_hours, commit=False
                )

            await self.db.commit()
            await self.db.refresh(vehicle)

            logger.info("Updated vehicle: %s", sanitize_for_log(vehicle.vin))

            # #211 — the fields the inspection engine reads. A country, a
            # date or a sale may turn it on or off, so those reactivate a
            # paused rule; a type or fuel change only recomputes the cadence.
            inspection_ran = True
            if update_data.keys() & _INSPECTION_REACTIVATING_FIELDS:
                inspection_ran = await self._resync_inspection(vehicle, force_reactivate=True)
            elif update_data.keys() & _INSPECTION_CADENCE_FIELDS:
                inspection_ran = await self._resync_inspection(vehicle, force_reactivate=False)
            if _type_change_moves_brakes(old_type, vehicle.vehicle_type):
                if not inspection_ran:
                    # Its lock timed out, and on PostgreSQL that leaves the transaction
                    # dead, so the brake lock would fail on it too. Start clean.
                    await self.db.rollback()
                    await self.db.refresh(vehicle)
                await self._resync_brakes(vehicle)

            return vehicle

        except HTTPException:
            raise
        except IntegrityError as e:
            await self.db.rollback()
            logger.error(
                "Database constraint violation updating vehicle %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=409, detail="Database constraint violation")
        except OperationalError as e:
            await self.db.rollback()
            logger.error(
                "Database connection error updating vehicle %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    async def delete_vehicle(self, vin: str, current_user: User | None) -> None:
        """
        Delete a vehicle.

        Args:
            vin: Vehicle VIN
            current_user: The authenticated user

        Raises:
            HTTPException: 404 if not found, 403 if not authorized
        """
        from app.services.auth import get_vehicle_for_owner_or_403

        vin = vin.upper().strip()

        try:
            # Vehicle delete is OWNER-only (D-3): even a write-share must not be
            # able to delete the vehicle and cascade its records.
            vehicle = await get_vehicle_for_owner_or_403(vin, current_user, self.db)
            sticker_path = vehicle.window_sticker_file_path
            # Locked so an attachment upload can't land between the purge and the cascade.
            await lock_vehicle_for_write(self.db, vin)

            # Attachments are polymorphic (record_type/record_id, no vehicle
            # FK), so no cascade reaches them. Resolve rows + file paths for
            # this vehicle's records before the parent rows disappear.
            attachment_paths = await purge_vehicle_attachments(self.db, [vin])

            # Insurance is a household record: the cascade below would remove
            # this vehicle's LINK but leave the policy's premium counting it, so
            # the remaining vehicles' shares would no longer add up. Release it
            # properly first (the premium drops by this vehicle's share).
            from app.services.insurance_service import InsuranceService

            await InsuranceService(self.db).release_vehicle(vin)

            # ORM delete, not a bulk DELETE statement: bulk deletes bypass ORM
            # relationship cascades, and on SQLite the DB-level ON DELETE
            # CASCADE clauses only fire because the engine now enforces FKs
            # (PRAGMA foreign_keys=ON). Both layers together cover every child
            # table on both engines. Odometer and hours rows are the DB's alone
            # (passive_deletes on Vehicle), since some of them also cascade with
            # the fuel records and visits the ORM deletes first.
            await self.db.delete(vehicle)
            await self.db.commit()

            # Filesystem cleanup only after a successful commit — a rolled-back
            # delete must not lose files.
            self.remove_vehicle_files(vin, attachment_paths, sticker_path)

            logger.info("Deleted vehicle: %s", sanitize_for_log(vin))

        except HTTPException:
            raise
        except IntegrityError as e:
            await self.db.rollback()
            logger.error(
                "Database constraint violation deleting vehicle %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(
                status_code=409, detail="Cannot delete vehicle with dependent records"
            )
        except OperationalError as e:
            await self.db.rollback()
            logger.error(
                "Database connection error deleting vehicle %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    @staticmethod
    def remove_vehicle_files(
        vin: str, attachment_paths: list[str], sticker_path: str | None
    ) -> None:
        """Best-effort filesystem cleanup for a deleted vehicle.

        Removes VIN-keyed upload directories plus resolved attachment files.
        Every path is containment-checked against the data directory; the VIN
        is a validated primary key by the time we get here, but stays guarded
        anyway since it becomes a path component.

        MUST NOT raise: it runs after the delete has committed, so a
        filesystem error here must degrade to a logged orphan-file warning —
        never a failed API response for a delete that already happened.
        """
        try:
            if not vin.isalnum():
                logger.warning("Skipping file cleanup for non-alphanumeric VIN")
                return

            unlink_contained([*attachment_paths, sticker_path])

            for base in (settings.photos_dir, settings.documents_dir, settings.attachments_dir):
                vin_dir = (base / vin).resolve()
                if vin_dir.is_relative_to(base.resolve()) and vin_dir.is_dir():
                    shutil.rmtree(vin_dir, ignore_errors=True)
        except OSError as e:
            logger.warning(
                "File cleanup after deleting vehicle %s left orphans (delete itself succeeded): %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
