"""Quick Entry API — lightweight vehicle list for mobile quick logging."""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, computed_field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import wheel_layouts
from app.constants.wheel_layouts import WheelLayoutId
from app.database import get_db
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.vehicle import LenientUsageUnit, LenientVehicleType, LenientWheelLayout
from app.services.auth import require_auth, writable_vehicles_filter
from app.utils.unit_resolution import LenientDistanceUnit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/quick-entry", tags=["Quick Entry"])


class QuickEntryVehicle(BaseModel):
    """Lightweight vehicle summary for the Quick Entry selector."""

    vin: str
    nickname: str
    year: int | None
    make: str | None
    model: str | None
    vehicle_type: LenientVehicleType
    # Both fuel slots: DEF is offered only where the API accepts it, a diesel
    # in either slot (`app.utils.def_sync`).
    fuel_type: str | None = None
    fuel_type_secondary: str | None = None
    usage_unit: LenientUsageUnit = "distance"
    secondary_usage_enabled: bool = False
    # The vehicle's own odometer unit, so a Quick Entry form opens in it (#172).
    distance_unit: LenientDistanceUnit = None
    thumbnail_url: str | None
    # The tire check and brakes show only where the vehicle page has those tabs.
    wheel_layout: LenientWheelLayout = Field(default=None)
    # Inputs to the two below, never served, as on VehicleResponse.
    trailer_axle_count: int | None = Field(default=None, exclude=True)
    trailer_brake_type: str | None = Field(default=None, exclude=True)

    model_config = ConfigDict(from_attributes=True)

    @computed_field
    @property
    def effective_wheel_layout(self) -> WheelLayoutId:
        """The layout in force: a known stored override, else the default for the type and axles.

        A trailer honours only a stored none (#272).
        """
        return wheel_layouts.resolve_wheel_layout(
            self.wheel_layout, self.vehicle_type, axle_count=self.trailer_axle_count, vin=self.vin
        ).id

    @computed_field
    @property
    def brakes_tracked(self) -> bool:
        """False for a trailer with Brake Type None, or a plain Trailer with none set. True otherwise."""
        return wheel_layouts.brakes_tracked(self.vehicle_type, self.trailer_brake_type)


class QuickEntryVehicleList(BaseModel):
    """Response for the quick-entry vehicle list."""

    vehicles: list[QuickEntryVehicle]


@router.get("/vehicles", response_model=QuickEntryVehicleList)
async def list_quick_entry_vehicles(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> QuickEntryVehicleList:
    """Return writable, non-archived vehicles for the Quick Entry page.

    Quick Entry only writes, so the rule is `writable_vehicles_filter`: an admin
    (and `auth_mode='none'`, where ``require_auth`` returns ``None``) gets every
    vehicle, anyone else what they own plus what is write-shared to them.
    Archived vehicles are left out either way. Sorted like the garage page
    (`VehicleService.list_vehicles`) so the picker reads the same.
    """
    query = (
        select(Vehicle)
        .where(Vehicle.archived_at.is_(None))
        .order_by(Vehicle.created_at.desc(), Vehicle.vin)
    )
    scope = writable_vehicles_filter(current_user)
    if scope is not None:
        query = query.where(scope)
    all_vehicles = (await db.execute(query)).scalars().all()

    result: list[QuickEntryVehicle] = []
    for vehicle in all_vehicles:
        thumbnail_url: str | None = None
        if vehicle.main_photo:
            filename = Path(vehicle.main_photo).name
            thumbnail_url = f"/api/vehicles/{vehicle.vin}/photos/{filename}"

        result.append(
            QuickEntryVehicle(
                vin=vehicle.vin,
                nickname=vehicle.nickname,
                year=vehicle.year,
                make=vehicle.make,
                model=vehicle.model,
                vehicle_type=vehicle.vehicle_type,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
                fuel_type=vehicle.fuel_type,
                fuel_type_secondary=vehicle.fuel_type_secondary,
                usage_unit=vehicle.usage_unit or "distance",  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
                secondary_usage_enabled=bool(vehicle.secondary_usage_enabled),
                distance_unit=vehicle.distance_unit,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
                thumbnail_url=thumbnail_url,
                wheel_layout=vehicle.wheel_layout,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
                trailer_axle_count=vehicle.trailer_axle_count,
                trailer_brake_type=vehicle.trailer_brake_type,
            )
        )

    return QuickEntryVehicleList(vehicles=result)
