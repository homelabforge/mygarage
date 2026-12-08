"""Wheel layouts (#272): which tire and brake corners a vehicle has.

A vehicle stores a layout id, or NULL for "whatever its type usually has".
A trailer's layout comes from its axle count instead. The position codes and
the trailer types live here, not in the schemas, because the schemas import
this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, TypeIs, get_args

from app.utils.lenient_vocab import warn_once
from app.utils.logging_utils import sanitize_for_log

#: What `vehicles.wheel_layout` may hold. The trailer ids never get stored.
StoredWheelLayoutId = Literal["four", "two", "trike_2f1r", "trike_1f2r", "dually", "none"]
WheelLayoutId = Literal[StoredWheelLayoutId, "trailer_single", "trailer_tandem", "trailer_triple"]
#: F and R are a two-wheeler's (or a trike's single) wheel. FL never means "front".
#: SL and SR are a single axle trailer's, ML and MR a triple's middle axle.
TirePosition = Literal[
    "FL", "FR", "RL", "RR", "F", "R", "RLO", "RLI", "RRI", "RRO", "SL", "SR", "ML", "MR", "SPARE"
]
#: A dually's inner and outer rear tires share one brake, so no RLO-style codes here.
BrakePosition = Literal["FL", "FR", "RL", "RR", "F", "R", "SL", "SR", "ML", "MR"]
#: The brake schemas and wear math share this one. `single` is a one-axle trailer's.
Axle = Literal["front", "middle", "rear", "single"]
#: A brake job's type, and what pad history can show: a job is always on brakes.
BrakeType = Literal["disc", "drum"]
#: What an axle's brakes are. Only a trailer axle can have none.
AxleBrakeType = Literal[BrakeType, "none"]

#: Towed, no engine, no odometer. `schemas.vehicle` re-exports it.
TRAILER_TYPES: frozenset[str] = frozenset({"Trailer", "FifthWheel", "TravelTrailer"})

_WHEEL_LAYOUT_IDS: frozenset[str] = frozenset(get_args(WheelLayoutId))
_STORED_WHEEL_LAYOUT_IDS: frozenset[str] = frozenset(get_args(StoredWheelLayoutId))


@dataclass(frozen=True)
class WheelLayout:
    """One layout's corners, in the order the UI lists them."""

    id: WheelLayoutId
    tire_positions: tuple[TirePosition, ...]
    brake_positions: tuple[BrakePosition, ...]
    rotates: bool


# Rotation patterns only know a car's four corners, so only `four` rotates.
# Not even a tandem trailer, which has the same corners.
WHEEL_LAYOUTS: Mapping[WheelLayoutId, WheelLayout] = MappingProxyType(
    {
        "four": WheelLayout(
            "four", ("FL", "FR", "RL", "RR", "SPARE"), ("FL", "FR", "RL", "RR"), rotates=True
        ),
        "two": WheelLayout("two", ("F", "R"), ("F", "R"), rotates=False),
        "trike_2f1r": WheelLayout(
            "trike_2f1r", ("FL", "FR", "R"), ("FL", "FR", "R"), rotates=False
        ),
        "trike_1f2r": WheelLayout(
            "trike_1f2r", ("F", "RL", "RR"), ("F", "RL", "RR"), rotates=False
        ),
        "dually": WheelLayout(
            "dually",
            ("FL", "FR", "RLO", "RLI", "RRI", "RRO", "SPARE"),
            ("FL", "FR", "RL", "RR"),
            rotates=False,
        ),
        "none": WheelLayout("none", (), (), rotates=False),
        "trailer_single": WheelLayout(
            "trailer_single", ("SL", "SR", "SPARE"), ("SL", "SR"), rotates=False
        ),
        "trailer_tandem": WheelLayout(
            "trailer_tandem",
            ("FL", "FR", "RL", "RR", "SPARE"),
            ("FL", "FR", "RL", "RR"),
            rotates=False,
        ),
        "trailer_triple": WheelLayout(
            "trailer_triple",
            ("FL", "FR", "ML", "MR", "RL", "RR", "SPARE"),
            ("FL", "FR", "ML", "MR", "RL", "RR"),
            rotates=False,
        ),
    }
)

BRAKE_AXLE_OF: Mapping[BrakePosition, Axle] = MappingProxyType(
    {
        "FL": "front",
        "FR": "front",
        "F": "front",
        "RL": "rear",
        "RR": "rear",
        "R": "rear",
        "ML": "middle",
        "MR": "middle",
        "SL": "single",
        "SR": "single",
    }
)

_TWO_WHEEL_TYPES: frozenset[str] = frozenset({"Motorcycle", "Bicycle", "EBike"})
_NO_WHEEL_TYPES: frozenset[str] = frozenset(
    {"Boat", "Snowmobile", "Generator", "SmallEngine", "Attachment"}
)
# Any other count, like 4 to 10 axles, resolves to `none`: no corners beats the wrong corners.
_TRAILER_LAYOUT_BY_AXLES: Mapping[int, WheelLayoutId] = MappingProxyType(
    {1: "trailer_single", 2: "trailer_tandem", 3: "trailer_triple"}
)


def default_wheel_layout(vehicle_type: str | None, axle_count: int | None = None) -> WheelLayoutId:
    """The layout a vehicle type gets when none is stored. Unknown or NULL is `four`.

    A trailer's axle count picks its layout. Without one, a plain Trailer reads
    as a single axle and a fifth wheel or travel trailer as a tandem. Every
    other type ignores `axle_count`.
    """
    if vehicle_type in TRAILER_TYPES:
        if axle_count is None:
            return "trailer_single" if vehicle_type == "Trailer" else "trailer_tandem"
        return _TRAILER_LAYOUT_BY_AXLES.get(axle_count, "none")
    if vehicle_type in _TWO_WHEEL_TYPES:
        return "two"
    if vehicle_type in _NO_WHEEL_TYPES:
        return "none"
    return "four"


def _is_stored_layout_id(value: str) -> TypeIs[StoredWheelLayoutId]:
    return value in _STORED_WHEEL_LAYOUT_IDS


def resolve_wheel_layout(
    stored: str | None,
    vehicle_type: str | None,
    *,
    axle_count: int | None = None,
    vin: str | None = None,
) -> WheelLayout:
    """The stored layout, or the type's default when it's NULL, empty or one we don't know.

    A trailer only honours a stored `none`; its axle count picks everything
    else. A restore or a downgrade can leave a layout this build doesn't know.
    That reads as the default and gets logged once, rather than 500ing the
    vehicle. `vin` only names the row in that log line.
    """
    is_trailer = vehicle_type in TRAILER_TYPES
    if is_trailer and stored == "none":
        return WHEEL_LAYOUTS["none"]
    # A trailer id on a motor vehicle can only be a hand edit, so it's garbage too.
    if not is_trailer and stored and _is_stored_layout_id(stored):
        return WHEEL_LAYOUTS[stored]
    fallback = default_wheel_layout(vehicle_type, axle_count)
    # An empty string is just "nothing stored", same as NULL. A layout we know
    # left on a trailer (say from when it was a Car) is quietly ignored.
    if stored and not (is_trailer and stored in _WHEEL_LAYOUT_IDS):
        warn_once(
            "Vehicle",
            "wheel_layout",
            stored,
            fallback,
            lambda: f"vin={sanitize_for_log(vin)} vehicle_type={sanitize_for_log(vehicle_type)}",
        )
    return WHEEL_LAYOUTS[fallback]


def layout_axles(layout: WheelLayout) -> tuple[Axle, ...]:
    """Each axle the layout has brakes on, once, in corner order."""
    return tuple(dict.fromkeys(BRAKE_AXLE_OF[p] for p in layout.brake_positions))


def default_axle_brake_type(
    vehicle_type: str | None, trailer_brake_type: str | None
) -> AxleBrakeType:
    """What an axle's brakes read as until someone saves Axle setup.

    Motor vehicles start on disc, as they always have. A trailer goes by its
    Brake Type: electric brakes are drums, hydraulic ones usually discs. With
    none set, a fifth wheel or travel trailer reads as drums and a plain
    Trailer as no brakes.
    """
    if vehicle_type not in TRAILER_TYPES:
        return "disc"
    match trailer_brake_type:
        case "None":
            return "none"
        case "Electric":
            return "drum"
        case "Hydraulic":
            return "disc"
        case _:
            return "none" if vehicle_type == "Trailer" else "drum"


def brakes_tracked(vehicle_type: str | None, trailer_brake_type: str | None) -> bool:
    """Whether the vehicle gets brake tracking at all. Every motor vehicle does."""
    return default_axle_brake_type(vehicle_type, trailer_brake_type) != "none"


@dataclass(frozen=True)
class VehicleWheels:
    """A vehicle's layout plus what its brakes start as.

    `is_trailer` gates every trailer-only brake rule, so a motor vehicle can't
    pick one up by accident.
    """

    layout: WheelLayout
    default_brake_type: AxleBrakeType
    is_trailer: bool

    @property
    def brakes_tracked(self) -> bool:
        """False for a trailer with Brake Type None, or a plain Trailer with none set. True otherwise."""
        return self.default_brake_type != "none"


def wheels_for(
    *,
    vehicle_type: str | None,
    wheel_layout: str | None,
    axle_count: int | None,
    trailer_brake_type: str | None,
    vin: str | None = None,
) -> VehicleWheels:
    """The layout and starting brake type, from the vehicle row and its trailer details."""
    return VehicleWheels(
        layout=resolve_wheel_layout(wheel_layout, vehicle_type, axle_count=axle_count, vin=vin),
        default_brake_type=default_axle_brake_type(vehicle_type, trailer_brake_type),
        is_trailer=vehicle_type in TRAILER_TYPES,
    )
