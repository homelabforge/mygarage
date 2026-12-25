"""Vehicle transfer service for ownership transfers between users."""

from __future__ import annotations

import json
import logging

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import refresh_if_expired
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.models.vehicle_transfer import VehicleTransfer
from app.schemas.family import (
    EligibleRecipient,
    UserMinimal,
    VehicleTransferRequest,
    VehicleTransferResponse,
)
from app.services.auth import acts_as_admin, sign_in_required
from app.services.inspection_schedule_service import resync_vehicle
from app.services.insurance_service import InsuranceService
from app.services.vehicle_lock import lock_vehicle_after_users
from app.utils.datetime_utils import utc_now
from app.utils.logging_utils import sanitize_for_log

logger = logging.getLogger(__name__)


def _require_admin(user: User | None) -> None:
    """403 unless the transfer's caller acts as an admin."""
    if not acts_as_admin(user):
        raise HTTPException(
            status_code=403,
            detail="Only admins can transfer vehicles",
        )


class TransferService:
    """Service for managing vehicle ownership transfers."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def transfer_vehicle(
        self,
        vin: str,
        transfer_request: VehicleTransferRequest,
        current_user: User | None,
    ) -> VehicleTransferResponse:
        """
        Transfer vehicle ownership from one user to another.

        This is an admin-only operation. The transfer:
        1. Updates vehicle.user_id to the new owner
        2. Creates an audit record in vehicle_transfers
        3. Removes any existing share for the new owner (they now own it)

        Args:
            vin: Vehicle VIN to transfer
            transfer_request: Transfer details (to_user_id, notes, data_included)
            current_user: Admin performing the transfer, None if auth_mode='none'

        Returns:
            VehicleTransferResponse with transfer details

        Raises:
            HTTPException 400: requires_sign_in if auth_mode='none'
            HTTPException 401: "Could not validate credentials" if current_user
                was deleted while the transfer waited for its locks
            HTTPException 403: "Only admins can transfer vehicles" if current_user
                is not admin, checked again after the locks; "User account is
                inactive" if they were disabled while it waited
            HTTPException 404: If vehicle or recipient not found
            HTTPException 400: If recipient is current owner or disabled
            HTTPException 503: LOCK_BUSY_DETAIL if the vehicle changed owner
                while the transfer waited, or its lock couldn't be taken in time;
                "Database temporarily unavailable" from this method's own
                handler, for any other OperationalError in the transfer, such
                as a disk I/O error
        """
        # The audit row has to say who did it (transferred_by can't be null),
        # and with auth off there's nobody to put there.
        if current_user is None:
            raise sign_in_required("Transferring a vehicle")

        _require_admin(current_user)
        # Note: vehicles with user_id=None are allowed (initial ownership assignment).

        try:
            # Get the vehicle
            result = await self.db.execute(select(Vehicle).where(Vehicle.vin == vin))
            vehicle = result.scalar_one_or_none()

            if not vehicle:
                raise HTTPException(status_code=404, detail="Vehicle not found")

            # Its users, then the vehicle, then its policies in release_vehicle:
            # the order an account delete takes them. Only reads come before, so
            # on SQLite the vehicle lock's BEGIN IMMEDIATE opens the transaction.
            vehicle = await lock_vehicle_after_users(
                self.db, vehicle, current_user, [transfer_request.to_user_id]
            )
            # Refreshed after the lock, so a demotion that landed while this
            # waited refuses here instead of transferring.
            _require_admin(current_user)

            # Current owner may be None (ownerless / pre-multi-user vehicle).
            # Admins may assign ownership in that case; audit stores from_user_id=NULL.
            from_user_id = vehicle.user_id
            from_user = None
            if from_user_id is not None:
                result = await self.db.execute(select(User).where(User.id == from_user_id))
                from_user = result.scalar_one_or_none()

            # Get the recipient user. The caller's session may already hold them,
            # so the row is read as stored now, under the lock.
            result = await self.db.execute(
                select(User)
                .where(User.id == transfer_request.to_user_id)
                .execution_options(populate_existing=True)
            )
            to_user = result.scalar_one_or_none()

            if not to_user:
                raise HTTPException(status_code=404, detail="Recipient user not found")

            if not to_user.is_active:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot transfer to disabled user",
                )

            if from_user_id is not None and to_user.id == from_user_id:
                raise HTTPException(
                    status_code=400,
                    detail="Recipient is already the owner",
                )

            # Update vehicle ownership
            vehicle.user_id = to_user.id
            vehicle.updated_at = utc_now()

            # Remove any existing share for the new owner (they now own it)
            await self.db.execute(
                delete(VehicleShare).where(
                    VehicleShare.vehicle_vin == vin,
                    VehicleShare.user_id == to_user.id,
                )
            )

            # Insurance is a household record whose access derives from the
            # vehicles it covers, so the vehicle leaves the old owner's policies
            # with the transfer; they keep the policy and its other vehicles.
            released = await InsuranceService(self.db).release_vehicle(vin)

            # Create audit record
            transfer = VehicleTransfer(
                vehicle_vin=vin,
                from_user_id=from_user_id,
                to_user_id=to_user.id,
                transferred_at=utc_now(),
                transferred_by=current_user.id,
                transfer_notes=transfer_request.transfer_notes,
                data_included=json.dumps(transfer_request.data_included),
            )
            self.db.add(transfer)

            await self.db.commit()
            await self.db.refresh(transfer)

            # The new owner's preference and country decide the inspection
            # reminder now (E11). Not forced, so an owner's stop stays put.
            await resync_vehicle(self.db, vin)
            # A rollback there expires what the response reads.
            for row in (transfer, to_user, from_user, current_user):
                if row is not None:
                    await refresh_if_expired(self.db, row)

            logger.info(
                "Vehicle %s transferred from user %s to user %s by admin %s "
                "(removed from %d insurance policy(ies))",
                sanitize_for_log(vin),
                from_user_id,
                to_user.id,
                sanitize_for_log(current_user.username),
                released,
            )

            # Build response
            return VehicleTransferResponse(
                id=transfer.id,
                vehicle_vin=transfer.vehicle_vin,
                from_user=UserMinimal.model_validate(from_user) if from_user else None,
                to_user=UserMinimal.model_validate(to_user),
                transferred_at=transfer.transferred_at,
                transferred_by=UserMinimal.model_validate(current_user),
                transfer_notes=transfer.transfer_notes,
                data_included=json.loads(transfer.data_included)
                if transfer.data_included
                else None,
            )

        except OperationalError as e:
            logger.error("Database error during transfer: %s", sanitize_for_log(e))
            raise HTTPException(
                status_code=503,
                detail="Database temporarily unavailable",
            )

    async def get_transfer_history(
        self,
        vin: str,
        current_user: User | None,
    ) -> tuple[list[VehicleTransferResponse], int]:
        """
        Get transfer history for a vehicle.

        Args:
            vin: Vehicle VIN
            current_user: Current authenticated user (None if auth_mode='none')

        Returns:
            Tuple of (transfers list, total count)

        Raises:
            HTTPException 403/404: User does not have access to this vehicle
        """
        from app.services.auth import get_vehicle_or_403

        # Read access is sufficient: history exposes prior owners' user objects.
        # Gate before querying so an unrelated user cannot enumerate transfers.
        await get_vehicle_or_403(vin, current_user, self.db)

        try:
            # Get transfers ordered by date descending
            result = await self.db.execute(
                select(VehicleTransfer)
                .where(VehicleTransfer.vehicle_vin == vin)
                .order_by(VehicleTransfer.transferred_at.desc())
            )
            transfers = result.scalars().all()

            # Build responses with user details
            responses = []
            for transfer in transfers:
                # Get user details
                from_result = await self.db.execute(
                    select(User).where(User.id == transfer.from_user_id)
                )
                from_user = from_result.scalar_one_or_none()

                to_result = await self.db.execute(
                    select(User).where(User.id == transfer.to_user_id)
                )
                to_user = to_result.scalar_one()  # NOT NULL foreign key

                by_result = await self.db.execute(
                    select(User).where(User.id == transfer.transferred_by)
                )
                by_user = by_result.scalar_one()  # NOT NULL foreign key

                responses.append(
                    VehicleTransferResponse(
                        id=transfer.id,
                        vehicle_vin=transfer.vehicle_vin,
                        from_user=UserMinimal.model_validate(from_user) if from_user else None,
                        to_user=UserMinimal.model_validate(to_user),
                        transferred_at=transfer.transferred_at,
                        transferred_by=UserMinimal.model_validate(by_user),
                        transfer_notes=transfer.transfer_notes,
                        data_included=json.loads(transfer.data_included)
                        if transfer.data_included
                        else None,
                    )
                )

            return responses, len(responses)

        except OperationalError as e:
            logger.error("Database error getting transfer history: %s", sanitize_for_log(e))
            raise HTTPException(
                status_code=503,
                detail="Database temporarily unavailable",
            )

    async def get_eligible_recipients(
        self,
        vin: str,
        current_user: User | None,
    ) -> list[EligibleRecipient]:
        """
        Get list of users eligible to receive a vehicle transfer.

        Returns active users excluding the current owner.

        Args:
            vin: Vehicle VIN
            current_user: Admin requesting the list, None if auth_mode='none'

        Returns:
            List of eligible recipient users
        """
        # Verify admin. Auth off passes like an admin.
        if not acts_as_admin(current_user):
            raise HTTPException(
                status_code=403,
                detail="Only admins can view eligible recipients",
            )

        try:
            # Get the vehicle to find current owner
            result = await self.db.execute(select(Vehicle).where(Vehicle.vin == vin))
            vehicle = result.scalar_one_or_none()

            if not vehicle:
                raise HTTPException(status_code=404, detail="Vehicle not found")

            current_owner_id = vehicle.user_id

            # Get active users excluding current owner
            query = select(User).where(
                User.is_active == True,  # noqa: E712
            )
            if current_owner_id:
                query = query.where(User.id != current_owner_id)

            result = await self.db.execute(query.order_by(User.username))
            users = result.scalars().all()

            return [
                EligibleRecipient(
                    id=user.id,
                    username=user.username,
                    full_name=user.full_name,
                    relationship=user.relationship,
                )
                for user in users
            ]

        except OperationalError as e:
            logger.error("Database error getting eligible recipients: %s", sanitize_for_log(e))
            raise HTTPException(
                status_code=503,
                detail="Database temporarily unavailable",
            )
