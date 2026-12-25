"""Unit tests for the fuel capability predicates and the DEF HTTP gate.

Covers `is_diesel_vehicle` and `is_flex_vehicle` (app/constants/fuel.py) and
`ensure_def_capable` (app/utils/def_sync.py). All of them must normalize
internally so gates work against legacy, non-canonical DB values even before
migration 061 runs.
"""

import pytest
from fastapi import HTTPException

from app.constants.fuel import is_diesel_vehicle, is_flex_vehicle
from app.models.vehicle import Vehicle
from app.utils.def_sync import ensure_def_capable


class TestIsDieselVehicle:
    """Pure predicate: True iff either fuel slot normalizes to diesel."""

    def test_diesel_primary(self) -> None:
        assert is_diesel_vehicle("diesel", "gasoline") is True

    def test_diesel_secondary(self) -> None:
        assert is_diesel_vehicle("gasoline", "diesel") is True

    def test_legacy_cased_diesel_primary(self) -> None:
        assert is_diesel_vehicle("Diesel", None) is True

    def test_legacy_biodiesel_alias(self) -> None:
        assert is_diesel_vehicle("biodiesel", None) is True

    def test_gasoline_only_is_false(self) -> None:
        assert is_diesel_vehicle("gasoline", None) is False

    def test_none_none_is_false(self) -> None:
        assert is_diesel_vehicle(None, None) is False

    def test_secondary_defaults_to_none(self) -> None:
        assert is_diesel_vehicle("gasoline") is False


class TestIsFlexVehicle:
    """True iff either fuel slot normalizes to E85, so the form offers the tank blend."""

    @pytest.mark.parametrize(
        ("primary", "secondary"),
        [
            ("e85", None),
            ("gasoline", "e85"),
            ("e85", "propane_lpg"),
            ("Flex Fuel", None),
            ("gasoline", "Flex Fuel"),
        ],
    )
    def test_flex(self, primary: str, secondary: str | None) -> None:
        assert is_flex_vehicle(primary, secondary) is True

    @pytest.mark.parametrize(
        ("primary", "secondary"),
        [
            ("gasoline", None),
            ("diesel", None),
            ("gasoline", "electric"),
            (None, None),
        ],
    )
    def test_not_flex(self, primary: str | None, secondary: str | None) -> None:
        assert is_flex_vehicle(primary, secondary) is False


class TestEnsureDefCapable:
    """HTTP gate: raises 400 unless the vehicle can use DEF."""

    def test_no_raise_on_diesel_primary(self) -> None:
        vehicle = Vehicle(fuel_type="diesel", fuel_type_secondary=None)
        ensure_def_capable(vehicle)  # should not raise

    def test_no_raise_on_diesel_secondary(self) -> None:
        vehicle = Vehicle(fuel_type="gasoline", fuel_type_secondary="diesel")
        ensure_def_capable(vehicle)  # should not raise

    def test_raises_400_on_gasoline(self) -> None:
        vehicle = Vehicle(fuel_type="gasoline", fuel_type_secondary=None)
        with pytest.raises(HTTPException) as exc_info:
            ensure_def_capable(vehicle)
        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "DEF tracking applies only to diesel vehicles"
