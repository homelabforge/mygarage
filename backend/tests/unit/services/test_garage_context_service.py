"""Unit tests for the Ask My Garage context builder."""

import re
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.vehicle import Vehicle
from app.services.garage_context_service import extract_dtc_codes


@pytest_asyncio.fixture
async def own_vin(db_session: AsyncSession, test_user: dict[str, object]) -> AsyncIterator[str]:
    """A vehicle for one test, deleted after with its visits, tires and trailer.

    These tests rewrite the vehicle's specs and units and add 2099 visits, which
    on the shared test_vehicle turned up in every later test.
    """
    vin = "CTX" + uuid.uuid4().hex[:14].upper()
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=test_user["id"],
            nickname="Context",
            vehicle_type="Car",
            year=2018,
            make="Honda",
            model="Accord",
        )
    )
    await db_session.commit()
    yield vin
    await db_session.rollback()
    await db_session.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db_session.commit()


def test_extract_dtc_codes_normalizes_and_dedupes():
    assert extract_dtc_codes("What does p0420 and B0001 mean?") == ["P0420", "B0001"]
    assert extract_dtc_codes("P0420 then p0420 again") == ["P0420"]


def test_extract_dtc_codes_ignores_non_codes():
    assert extract_dtc_codes("no codes here") == []
    assert extract_dtc_codes("") == []
    assert extract_dtc_codes("P42 is too short") == []


class TestContextRendersInTheReadersUnits:
    """The assistant quotes what it is handed, so every measurement must already
    be in the reader's units.

    #237: the context carried `lug_nut_torque_nm` and `oil_capacity_liters`
    beside the rendered strings, and the model quoted the canonical number
    (100 lb-ft came back as "135.6"). No frontend adapter can reach a unit
    already baked into model output, so this is the only place to pin it.
    """

    @pytest.mark.asyncio
    async def test_renders_specs_in_the_readers_units(self, db_session, own_vin):
        from app.constants.units import IMPERIAL_PRESET, METRIC_PRESET
        from app.services.garage_context_service import build_garage_context
        from app.utils.render_context import RenderContext

        vehicle = await db_session.get(Vehicle, own_vin)
        assert vehicle is not None
        vehicle.oil_capacity_liters = Decimal("4.7")
        vehicle.lug_nut_torque_nm = Decimal("135")
        await db_session.commit()

        imperial = await build_garage_context(
            db_session,
            own_vin,
            ctx=RenderContext(units=IMPERIAL_PRESET, show_both=False),
        )
        metric = await build_garage_context(
            db_session,
            own_vin,
            ctx=RenderContext(units=METRIC_PRESET, show_both=False),
        )

        imp = imperial["maintenance_specs"]
        met = metric["maintenance_specs"]

        # The whole point: the same canonical row reads differently per reader.
        assert imp["lug_nut_torque"] == "99.6 lb-ft"
        assert met["lug_nut_torque"] == "135.0 Nm"
        assert "gal" in imp["oil_capacity"]
        assert met["oil_capacity"].endswith(" L")

    @pytest.mark.asyncio
    async def test_mixed_set_renders_torque_the_binary_flag_would_miss(self, db_session, own_vin):
        """Litres with lb-ft: the pair a single imperial/metric flag cannot hold."""
        from app.constants.units import IMPERIAL_PRESET
        from app.services.garage_context_service import build_garage_context
        from app.utils.render_context import RenderContext

        vehicle = await db_session.get(Vehicle, own_vin)
        assert vehicle is not None
        vehicle.oil_capacity_liters = Decimal("4.7")
        vehicle.lug_nut_torque_nm = Decimal("135")
        await db_session.commit()

        mixed = IMPERIAL_PRESET.model_copy(update={"volume": "L"})
        context = await build_garage_context(
            db_session,
            own_vin,
            ctx=RenderContext(units=mixed, show_both=False),
        )
        specs = context["maintenance_specs"]

        assert "L" in specs["oil_capacity"]
        assert "gal" not in specs["oil_capacity"]
        assert "lb-ft" in specs["lug_nut_torque"]
        assert "Nm" not in specs["lug_nut_torque"]

    @pytest.mark.asyncio
    async def test_no_canonical_measurement_reaches_the_model(self, db_session, own_vin):
        """Every unit-bearing row, not just the two specs #237 was reported on."""
        import datetime as dt
        import json

        from app.constants.units import IMPERIAL_PRESET
        from app.models.reminder import Reminder
        from app.models.service_visit import ServiceVisit
        from app.models.tire import Tire
        from app.models.vehicle import TrailerDetails
        from app.services.garage_context_service import build_garage_context
        from app.utils.render_context import RenderContext

        vin = own_vin
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        vehicle.oil_capacity_liters = Decimal("4.73")
        vehicle.lug_nut_torque_nm = Decimal("135.6")
        vehicle.def_tank_capacity_liters = Decimal("18.93")
        # The lookups below find ours by value instead of trusting [0].
        db_session.add_all(
            [
                ServiceVisit(vin=vin, date=dt.date(2099, 12, 31), odometer_km=Decimal("16093.44")),
                Reminder(
                    vin=vin,
                    title="Oil change #237",
                    reminder_type="both",
                    status="pending",
                    due_date=dt.date(2000, 1, 1),
                    due_mileage_km=Decimal("24140.16"),
                ),
            ]
        )
        tire = (
            await db_session.execute(select(Tire).where(Tire.vin == vin, Tire.position == "FL"))
        ).scalar_one_or_none()
        if tire is None:
            tire = Tire(vin=vin, position="FL")
            db_session.add(tire)
        tire.pressure_kpa = Decimal("241.32")
        tire.tread_depth_mm = Decimal("7.94")
        await db_session.merge(
            TrailerDetails(
                vin=vin,
                gvwr_kg=Decimal("3175.15"),
                length_m=Decimal("6.10"),
                width_m=Decimal("2.44"),
                height_m=Decimal("2.13"),
            )
        )
        await db_session.commit()

        context = await build_garage_context(
            db_session, vin, ctx=RenderContext(units=IMPERIAL_PRESET, show_both=False)
        )
        serialized = json.dumps(context, default=str)

        # The reporter's exact answers, and every other canonical figure seeded.
        for canonical in (
            "135.6",
            "4.73",
            "18.93",
            "16093",
            "24140",
            "241.3",
            "7.94",
            "3175",
            "6.1",
            "2.44",
        ):
            assert canonical not in serialized, canonical

        visit = next(v for v in context["service_visits"] if v["date"] == "2099-12-31")
        reminder = next(r for r in context["reminders"] if r["title"] == "Oil change #237")
        front_left = next(t for t in context["tires"] if t["position"] == "FL")
        assert visit["odometer"] == "10,000 mi"
        assert reminder["due_mileage"] == "15,000 mi"
        assert front_left["pressure"] == "35.0 PSI"
        assert "lb" in context["trailer"]["gvwr"]
        assert "ft" in context["trailer"]["length"]

        # No key may name a canonical unit: a model reads `_nm` as the unit.
        # displacement_l stays: it is the engine's name ("6.7"), not a reading.
        unit_suffix = re.compile(r"_(nm|liters|km|kpa|mm|kg|m)$")

        def keys(node: object) -> list[str]:
            if isinstance(node, dict):
                return [k for k in node] + [k for v in node.values() for k in keys(v)]
            if isinstance(node, list):
                return [k for v in node for k in keys(v)]
            return []

        assert [k for k in keys(context) if unit_suffix.search(k)] == []

    @pytest.mark.asyncio
    async def test_odometer_follows_the_vehicles_own_distance_unit(self, db_session, own_vin):
        """A km-odometer import read by an imperial user still reads in km (#172)."""
        import datetime as dt

        from app.constants.units import IMPERIAL_PRESET
        from app.models.service_visit import ServiceVisit
        from app.services.garage_context_service import build_garage_context
        from app.utils.render_context import RenderContext

        vin = own_vin
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        vehicle.distance_unit = "km"
        db_session.add(
            ServiceVisit(vin=vin, date=dt.date(2099, 12, 30), odometer_km=Decimal("16093.44"))
        )
        await db_session.commit()

        context = await build_garage_context(
            db_session, vin, ctx=RenderContext(units=IMPERIAL_PRESET, show_both=False)
        )

        visit = next(v for v in context["service_visits"] if v["date"] == "2099-12-30")
        assert visit["odometer"] == "16,093 km"


class TestTowVehicle:
    """The trailer's tow vehicle goes to the model by name, never by key: a
    tractor towing a trailer is keyed by a generated value that isn't a VIN
    (#226)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("nickname", "expected"),
        [
            pytest.param("Kubota", "Kubota", id="nickname"),
            pytest.param("", "2019 Kubota BX23S", id="year-make-model"),
        ],
    )
    async def test_the_tow_vehicle_is_named_not_keyed(
        self, db_session, own_vin, test_user, nickname: str, expected: str
    ):
        import json

        from app.models.vehicle import TrailerDetails
        from app.services.garage_context_service import build_garage_context

        tractor_key = "Q" + uuid.uuid4().hex[:16].upper().replace("O", "P").replace(
            "I", "J"
        ).replace("Q", "R")
        db_session.add(
            Vehicle(
                vin=tractor_key,
                user_id=test_user["id"],
                nickname=nickname,
                vehicle_type="Tractor",
                identifier_type="serial",
                identifier="KBT-77",
                year=2019,
                make="Kubota",
                model="BX23S",
            )
        )
        await db_session.commit()
        try:
            await db_session.merge(TrailerDetails(vin=own_vin, tow_vehicle_vin=tractor_key))
            await db_session.commit()

            context = await build_garage_context(db_session, own_vin)

            assert context["trailer"]["tow_vehicle"] == expected
            assert "tow_vehicle_vin" not in context["trailer"]
            assert tractor_key not in json.dumps(context, default=str)
        finally:
            await db_session.rollback()
            await db_session.execute(delete(TrailerDetails).where(TrailerDetails.vin == own_vin))
            await db_session.execute(delete(Vehicle).where(Vehicle.vin == tractor_key))
            await db_session.commit()

    @pytest.mark.asyncio
    async def test_no_tow_vehicle_is_none(self, db_session, own_vin):
        from app.models.vehicle import TrailerDetails
        from app.services.garage_context_service import build_garage_context

        await db_session.merge(TrailerDetails(vin=own_vin))
        await db_session.commit()
        try:
            context = await build_garage_context(db_session, own_vin)
            assert context["trailer"]["tow_vehicle"] is None
        finally:
            await db_session.rollback()
            await db_session.execute(delete(TrailerDetails).where(TrailerDetails.vin == own_vin))
            await db_session.commit()


class TestContextWheelLayout:
    """The assistant reads the corners off the context, so it needs the layout (#272)."""

    @pytest.mark.asyncio
    async def test_a_bike_reads_two_and_an_override_wins(self, db_session, own_vin):
        from app.services.garage_context_service import build_garage_context

        vehicle = await db_session.get(Vehicle, own_vin)
        assert vehicle is not None
        vehicle.vehicle_type = "Motorcycle"
        await db_session.commit()
        assert (await build_garage_context(db_session, own_vin))["vehicle"]["wheel_layout"] == "two"

        vehicle = await db_session.get(Vehicle, own_vin)
        assert vehicle is not None
        vehicle.vehicle_type = "Truck"
        vehicle.wheel_layout = "dually"
        await db_session.commit()
        context = await build_garage_context(db_session, own_vin)
        assert context["vehicle"]["wheel_layout"] == "dually"

    @pytest.mark.asyncio
    async def test_a_trailer_reads_its_axle_count(self, db_session, own_vin):
        from app.models.vehicle import TrailerDetails
        from app.services.garage_context_service import build_garage_context

        await db_session.execute(
            update(Vehicle).where(Vehicle.vin == own_vin).values(vehicle_type="FifthWheel")
        )
        db_session.add(TrailerDetails(vin=own_vin, axle_count=3))
        await db_session.commit()
        context = await build_garage_context(db_session, own_vin)
        # A fifth wheel with no axle count reads as a tandem.
        assert context["vehicle"]["wheel_layout"] == "trailer_triple"
