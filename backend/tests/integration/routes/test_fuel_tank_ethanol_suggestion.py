"""`GET /api/vehicles/{vin}/fuel/tank-ethanol-suggestion` and its batch twin.

The LiveLink tank blend (OBD PID 0x52) is only ever offered: R16 to R18 and
R25 of the ethanol blend plan. The form asks the single route about the fill
it's showing; the fill-up list asks the batch route about stored fill-ups with
no figure. Both run one service, so the batch tests compare the two answers
field by field.

Every test runs in a UTC household unless it moves it, so a reading's naive
UTC stamp reads as the same wall clock as the fill-up's.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient, Response
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models.fuel import FuelRecord
from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_parameter import LiveLinkParameter
from app.models.settings import Setting
from app.models.vehicle import Vehicle
from app.models.vehicle_telemetry import VehicleTelemetry, VehicleTelemetryLatest
from app.services.sd_log_parser import SdRow
from app.services.tank_ethanol_suggestion import KEY_GROUP_MAX, load_suggestion_context
from app.services.telemetry_service import TelemetryService
from app.services.torque_service import TorqueService
from tests._fuel_lines import lined_columns, two_fuel_lines

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    # A flex car. The routes don't check it (the form and the list do), but it's the real case.
    pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85"),
]

SINGLE = "/api/vehicles/{vin}/fuel/tank-ethanol-suggestion"
BATCH = "/api/vehicles/{vin}/fuel/tank-ethanol-suggestions"
KEY = "52-EthanolFuel"
DEVICE = "ethsugg00001"
OTHER_DEVICE = "ethsugg00002"
D = date(2026, 9, 1)
NEXT = D + timedelta(days=1)

Keep = Callable[..., Awaitable[None]]
Reading = tuple[datetime, float]


def at(day: date, clock: str) -> datetime:
    """A naive wall clock on ``day``, from "10:00" or "10:00:40"."""
    return datetime.combine(day, time.fromisoformat(clock))


def every_minute(start: datetime, count: int, value: float) -> list[Reading]:
    return [(start + timedelta(minutes=i), value) for i in range(count)]


#: The usual drive: the engine starts at 10:02 on the old blend, and from 10:13,
#: past the re-learn, it reads E42.
AFTER_TEN: list[Reading] = [
    (at(D, "10:02"), 10.0),
    (at(D, "10:06"), 10.0),
    *every_minute(at(D, "10:13"), 5, 42.0),
]
#: The same the morning after a date-only fill on D.
NEXT_MORNING: list[Reading] = [(at(NEXT, "00:05"), 10.0), *every_minute(at(NEXT, "00:20"), 5, 42.0)]


def reading(
    pct: int,
    first: datetime,
    count: int,
    *,
    after: int | None = None,
    key: str = KEY,
    same_day: bool = True,
) -> dict[str, Any]:
    """A suggestion as the API sends it. ``first`` is naive UTC."""
    return {
        "ethanol_pct": pct,
        "first_read_at": first.isoformat(),
        "minutes_after_fill": after,
        "reading_count": count,
        "param_key": key,
        "same_day_as_fill": same_day,
    }


async def _household(db: AsyncSession, keep_rows: Keep, zone: str) -> None:
    await keep_rows("timezone")
    await db.execute(delete(Setting).where(Setting.key == "timezone"))
    db.add(Setting(key="timezone", value=zone))
    await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _utc_household(db_session: AsyncSession, keep_rows: Keep) -> None:
    await _household(db_session, keep_rows, "UTC")


async def _switch_off(db: AsyncSession, keep_rows: Keep) -> None:
    await keep_rows("livelink_enabled")
    await db.execute(delete(Setting).where(Setting.key == "livelink_enabled"))
    db.add(Setting(key="livelink_enabled", value="false"))
    await db.commit()


async def _readings(
    db: AsyncSession,
    vin: str,
    rows: Iterable[Reading],
    *,
    key: str = KEY,
    device: str = DEVICE,
) -> None:
    """Telemetry rows, flushed one at a time so their ids follow the list, plus the
    latest row the key discovery reads (every real insert path writes one)."""
    rows = list(rows)
    for stamp, value in rows:
        db.add(
            VehicleTelemetry(vin=vin, device_id=device, param_key=key, value=value, timestamp=stamp)
        )
        await db.flush()
    known = await db.scalar(
        select(VehicleTelemetryLatest.id).where(
            VehicleTelemetryLatest.vin == vin, VehicleTelemetryLatest.param_key == key
        )
    )
    if known is None and rows:
        stamp, value = rows[-1]
        db.add(VehicleTelemetryLatest(vin=vin, param_key=key, value=value, timestamp=stamp))
    await db.commit()


def _fill(
    vin: str,
    day: date,
    clock: str | None = None,
    *,
    odo: str | None = None,
    full: bool = True,
    liters: str | None = "40",
    pct: int | None = None,
    **extra: Any,
) -> FuelRecord:
    """A fill-up on ``day``, timed when ``clock`` is given."""
    return FuelRecord(
        vin=vin,
        date=day,
        filled_at=at(day, clock) if clock is not None else None,
        odometer_km=Decimal(odo) if odo is not None else None,
        liters=Decimal(liters) if liters is not None else None,
        is_full_tank=full,
        tank_ethanol_pct=pct,
        **extra,
    )


async def _seed(db: AsyncSession, *fills: FuelRecord) -> list[FuelRecord]:
    db.add_all(fills)
    await db.commit()
    return list(fills)


def ask(
    day: date,
    clock: str | None = None,
    *,
    odo: str | None = None,
    full: bool | None = None,
    record_id: int | None = None,
) -> dict[str, str]:
    """The query the form sends, with only what's set: "HH:mm" on the form's date."""
    params = {"fill_date": day.isoformat()}
    if clock is not None:
        params["filled_at"] = f"{day.isoformat()}T{clock}"
    if odo is not None:
        params["odometer_km"] = odo
    if full is not None:
        params["is_full_tank"] = "true" if full else "false"
    if record_id is not None:
        params["record_id"] = str(record_id)
    return params


def as_edit(fill: FuelRecord) -> dict[str, str]:
    """What the edit form sends for a stored fill-up nobody touched: its own fields and id.

    Read before any request: a refused one rolls the shared session back and
    expires the row.
    """
    params = {
        "fill_date": fill.date.isoformat(),
        "record_id": str(fill.id),
        "is_full_tank": "true" if fill.is_full_tank else "false",
    }
    if fill.filled_at is not None:
        params["filled_at"] = fill.filled_at.isoformat()
    if fill.odometer_km is not None:
        params["odometer_km"] = str(fill.odometer_km)
    return params


async def _single(
    client: AsyncClient, headers: dict[str, str], vin: str, params: dict[str, str]
) -> dict[str, Any] | None:
    r = await client.get(SINGLE.format(vin=vin), params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["suggestion"]


async def _batch(
    client: AsyncClient, headers: dict[str, str], vin: str, record_ids: str
) -> dict[int, dict[str, Any]]:
    r = await client.get(BATCH.format(vin=vin), params={"record_ids": record_ids}, headers=headers)
    assert r.status_code == 200, r.text
    items = r.json()["suggestions"]
    found = {item["record_id"]: item["suggestion"] for item in items}
    assert len(found) == len(items), items
    return found


# --- 2. The reading rule ---


async def test_the_readings_past_the_relearn_suggest_their_median(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    # An ordinary fill the day before is just history.
    fills = await _seed(
        db_session,
        _fill(vin, D - timedelta(days=1), "18:00", odo="10000"),
        _fill(vin, D, "10:00", odo="10500"),
    )
    params = as_edit(fills[1])
    await _readings(db_session, vin, AFTER_TEN)

    expected = reading(42, at(D, "10:13"), 5, after=13)
    assert await _single(client, auth_headers, vin, params) == expected
    # The path VIN is normalised before the gate.
    assert await _single(client, auth_headers, vin.lower(), params) == expected


@pytest.mark.parametrize(
    ("values", "pct"),
    [
        pytest.param([40, 41, 42, 90, 43], 42, id="five"),
        pytest.param([40], 40, id="one"),
        # 40.5 half up; half even would say 40.
        pytest.param([40, 41], 41, id="two"),
        pytest.param([40, 41, 42], 41, id="three"),
        # 41.5 half up.
        pytest.param([40, 41, 42, 43], 42, id="four"),
        # The first five. All seven would say 43.
        pytest.param([40, 41, 42, 43, 44, 90, 90], 42, id="first-five-of-seven"),
    ],
)
async def test_one_to_five_readings_give_their_median_rounded_half_up(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    values: list[int],
    pct: int,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D - timedelta(days=1), odo="10000"))
    samples = [(at(D, "10:13") + timedelta(minutes=i), float(v)) for i, v in enumerate(values)]
    await _readings(db_session, vin, [(at(D, "10:02"), 10.0), *samples])

    suggestion = await _single(client, auth_headers, vin, ask(D, "10:00"))

    assert suggestion == reading(pct, at(D, "10:13"), min(len(values), 5), after=13)


async def test_readings_at_one_instant_are_taken_in_id_order(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _readings(
        db_session,
        vin,
        [
            (at(D, "10:02"), 10.0),
            (at(D, "10:13"), 40.0),
            (at(D, "10:14"), 41.0),
            (at(D, "10:15"), 50.0),
            (at(D, "10:16"), 51.0),
            (at(D, "10:17"), 90.0),
        ],
    )
    # A second device at the same instant, stored later: the sixth reading.
    await _readings(db_session, vin, [(at(D, "10:17"), 0.0)], device=OTHER_DEVICE)

    # 40, 41, 50, 51, 90 is 50. Taking the later row at 10:17 instead would say 41.
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        50, at(D, "10:13"), 5, after=13
    )


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        pytest.param(
            [(at(D, "10:13"), 120.0), (at(D, "10:14"), 42.0)],
            reading(42, at(D, "10:14"), 1, after=14),
            id="120-dropped",
        ),
        pytest.param(
            [(at(D, "10:13"), -5.0), (at(D, "10:14"), 42.0)],
            reading(42, at(D, "10:14"), 1, after=14),
            id="negative-dropped",
        ),
        pytest.param([(at(D, "10:13"), 0.0)], reading(0, at(D, "10:13"), 1, after=13), id="zero"),
    ],
)
async def test_a_value_past_100_is_dropped_and_0_is_a_reading(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    samples: list[Reading],
    expected: dict[str, Any],
) -> None:
    vin = own_vehicle.vin
    await _readings(db_session, vin, [(at(D, "10:02"), 10.0), *samples])

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == expected


async def test_a_first_reading_out_of_range_still_anchors_the_relearn(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    # Any reading proves the engine ran; the 0 to 100 drop comes after the anchor.
    await _readings(
        db_session, vin, [(at(D, "10:01"), 255.0), *every_minute(at(D, "10:05"), 16, 42.0)]
    )

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        42, at(D, "10:11"), 5, after=11
    )


async def test_a_first_reading_on_the_next_day_is_not_the_same_day(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _readings(
        db_session, vin, [(at(D, "23:56"), 10.0), *every_minute(at(NEXT, "00:10"), 5, 42.0)]
    )

    assert await _single(client, auth_headers, vin, ask(D, "23:55")) == reading(
        42, at(NEXT, "00:10"), 5, after=15, same_day=False
    )


# --- 3. Torque ---


@pytest_asyncio.fixture
async def torque_token(db_session: AsyncSession, own_vehicle: Vehicle) -> AsyncIterator[str]:
    """A Torque source on own_vehicle. The device and a K52 parameter it registered go afterwards."""
    had_k52 = await db_session.scalar(
        select(LiveLinkParameter.id).where(LiveLinkParameter.param_key == "K52")
    )
    device, token = await TorqueService(db_session).create_source(own_vehicle.vin)
    device_id = device.device_id
    await db_session.commit()
    yield token
    await db_session.rollback()
    await db_session.execute(delete(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id))
    if had_k52 is None:
        await db_session.execute(
            delete(LiveLinkParameter).where(LiveLinkParameter.param_key == "K52")
        )
    await db_session.commit()


async def test_a_torque_k52_upload_is_stored_under_its_own_key_and_read(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    torque_token: str,
) -> None:
    vin = own_vehicle.vin
    for clock in ("10:02", "10:13"):
        stamp = at(D, clock).replace(tzinfo=UTC)
        r = await client.get(
            f"/api/v1/torque/{torque_token}/upload",
            params={
                "session": "E1",
                "id": "ethanol",
                "time": str(int(stamp.timestamp() * 1000)),
                "k52": "42",
            },
        )
        assert (r.status_code, r.text) == (200, "OK!")

    stored = await db_session.scalars(
        select(VehicleTelemetry.param_key).where(VehicleTelemetry.vin == vin)
    )
    # No remap: K52 history and its per-key settings stay put.
    assert list(stored) == ["K52", "K52"]
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        42, at(D, "10:13"), 1, after=13, key="K52"
    )


# --- 4. Before and after ---


async def test_a_reading_before_the_fill_only_is_nothing(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _readings(db_session, vin, [(at(D, "09:55"), 42.0)])

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) is None


@pytest.mark.parametrize(
    "readings",
    [
        pytest.param(
            [(at(D, "12:00"), 10.0), *every_minute(at(D, "12:10"), 5, 42.0)],
            id="from-the-next-fill-on",
        ),
        # Anchored before noon, the 12:00 reading would be the first used if U were inclusive.
        pytest.param(
            [(at(D, "11:50"), 10.0), (at(D, "12:00"), 42.0), (at(D, "12:01"), 42.0)],
            id="exactly-at-the-next-fill",
        ),
    ],
)
async def test_the_next_fill_ends_the_window_and_is_left_out(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    readings: list[Reading],
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D, "12:00", odo="10800"))
    await _readings(db_session, vin, readings)

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) is None


async def test_a_next_fills_stored_seconds_do_not_stretch_the_window(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    # Stored with seconds, the next fill still starts at 12:00, its minute.
    await _seed(db_session, _fill(vin, D, "12:00:40", odo="10800"))
    await _readings(
        db_session,
        vin,
        [(at(D, "10:02"), 10.0), (at(D, "11:59"), 40.0), (at(D, "12:00:20"), 90.0)],
    )

    # Reaching 12:00:40, the 90 would be read too: 65 from two.
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        40, at(D, "11:59"), 1, after=119
    )


async def test_the_master_switch_off_offers_nothing_on_either_route(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    keep_rows: Keep,
) -> None:
    vin = own_vehicle.vin
    await _switch_off(db_session, keep_rows)
    (fill,) = await _seed(db_session, _fill(vin, D, "10:00", odo="10500"))
    params, record_ids = as_edit(fill), str(fill.id)
    await _readings(db_session, vin, AFTER_TEN)

    assert await _single(client, auth_headers, vin, params) is None
    r = await client.get(
        BATCH.format(vin=vin), params={"record_ids": record_ids}, headers=auth_headers
    )
    assert (r.status_code, r.json()) == (200, {"suggestions": []})


async def test_nothing_eight_days_later(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    later = D + timedelta(days=8)
    await _readings(
        db_session, vin, [(at(later, "10:05"), 10.0), *every_minute(at(later, "10:20"), 5, 42.0)]
    )

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) is None


async def test_the_cap_is_seven_days_to_the_minute(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    week = D + timedelta(days=7)
    await _readings(
        db_session,
        vin,
        [
            (at(week, "09:40"), 10.0),
            (at(week, "09:55"), 42.0),
            (at(week, "10:00"), 80.0),
            (at(week, "10:01"), 80.0),
        ],
    )

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        42, at(week, "09:55"), 1, after=7 * 24 * 60 - 5, same_day=False
    )


# --- 5. Order ---


@pytest.mark.parametrize(
    "clock", [pytest.param("10:00", id="timed-at-10"), pytest.param(None, id="date-only")]
)
async def test_another_fill_the_same_day_with_no_order_offers_nothing(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    clock: str | None,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D, clock, odo="10800"))
    await _readings(db_session, vin, AFTER_TEN)

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) is None


async def test_a_date_only_fill_followed_by_one_the_next_day_gets_nothing(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, NEXT, odo="10800"))
    await _readings(db_session, vin, NEXT_MORNING)

    # Every reading on the next day could be after the second fill.
    assert await _single(client, auth_headers, vin, ask(D)) is None


async def test_a_date_only_fill_reads_from_the_next_midnight_to_the_next_fill(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, NEXT, "08:00", odo="10800"))
    await _readings(
        db_session,
        vin,
        [
            # Day D itself: the fill may have come after these.
            (at(D, "15:00"), 10.0),
            *every_minute(at(D, "15:15"), 5, 80.0),
            (at(NEXT, "00:00"), 10.0),
            (at(NEXT, "00:10"), 42.0),
            (at(NEXT, "00:11"), 42.0),
            # From 08:00 it's the next fill's tank.
            (at(NEXT, "08:00"), 80.0),
            (at(NEXT, "08:05"), 80.0),
        ],
    )

    assert await _single(client, auth_headers, vin, ask(D)) == reading(
        42, at(NEXT, "00:10"), 2, same_day=False
    )


async def test_a_same_stop_full_owns_the_readings_and_its_partial_gets_none(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    partial, full = await _seed(
        db_session, _fill(vin, D, odo="20000", full=False, liters="10"), _fill(vin, D, odo="20000")
    )
    as_full, as_partial = as_edit(full), as_edit(partial)
    await _readings(db_session, vin, NEXT_MORNING)

    expected = reading(42, at(NEXT, "00:20"), 5, same_day=False)
    assert await _single(client, auth_headers, vin, as_full) == expected
    assert await _single(client, auth_headers, vin, as_partial) is None
    # The form sends canonical km, maybe with a third decimal; the column keeps two, half up.
    assert (
        await _single(client, auth_headers, vin, {**as_full, "odometer_km": "20000.004"})
        == expected
    )
    assert await _single(client, auth_headers, vin, {**as_full, "odometer_km": "20000.006"}) is None


@pytest.mark.parametrize(
    "full",
    [
        pytest.param(True, id="full-after-a-stored-partial"),
        # An unsaved fill comes last in its stop: it gets the highest id when saved.
        pytest.param(False, id="second-partial"),
    ],
)
async def test_a_new_fill_at_a_stored_fills_stop_comes_after_it(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    full: bool,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D, odo="20000", full=False, liters="10"))
    await _readings(db_session, vin, NEXT_MORNING)

    assert await _single(client, auth_headers, vin, ask(D, odo="20000", full=full)) == reading(
        42, at(NEXT, "00:20"), 5, same_day=False
    )


async def test_a_partial_and_full_at_two_odometers_the_same_day_are_unordered(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    partial, full = await _seed(
        db_session, _fill(vin, D, odo="20000", full=False, liters="10"), _fill(vin, D, odo="20050")
    )
    edits = [as_edit(full), as_edit(partial)]
    await _readings(db_session, vin, NEXT_MORNING)

    assert [await _single(client, auth_headers, vin, params) for params in edits] == [None, None]


@pytest.mark.parametrize(
    ("full_clock", "partial_clock", "after"),
    [
        pytest.param("10:00", "10:05", 30, id="full-then-partial"),
        pytest.param("10:05", "10:00", 25, id="partial-then-full"),
        pytest.param("10:00", None, 30, id="date-only-partial"),
    ],
)
async def test_time_never_orders_a_stop(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    full_clock: str,
    partial_clock: str | None,
    after: int,
) -> None:
    vin = own_vehicle.vin
    full, partial = await _seed(
        db_session,
        _fill(vin, D, full_clock, odo="20000"),
        _fill(vin, D, partial_clock, odo="20000", full=False, liters="10"),
    )
    as_full, as_partial = as_edit(full), as_edit(partial)
    await _readings(
        db_session, vin, [(at(D, "10:20"), 10.0), *every_minute(at(D, "10:30"), 5, 42.0)]
    )

    # The walk puts the partial first and tags the next tank from the full.
    assert await _single(client, auth_headers, vin, as_full) == reading(
        42, at(D, "10:30"), 5, after=after
    )
    assert await _single(client, auth_headers, vin, as_partial) is None


async def test_two_full_tanks_at_one_stop_go_in_id_order(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    # A top-off at the same odometer: the walk puts the later id last.
    first, second = await _seed(db_session, _fill(vin, D, odo="20000"), _fill(vin, D, odo="20000"))
    as_first, as_second = as_edit(first), as_edit(second)
    await _readings(db_session, vin, NEXT_MORNING)

    assert await _single(client, auth_headers, vin, as_second) == reading(
        42, at(NEXT, "00:20"), 5, same_day=False
    )
    assert await _single(client, auth_headers, vin, as_first) is None


async def test_another_fill_in_the_same_minute_is_unordered(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D, "10:00:20", odo="10800"))
    await _readings(db_session, vin, AFTER_TEN)

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) is None
    # Uncut, 10:00:20 would come before 10:00:40 and the drive would be this fill's.
    assert await _single(client, auth_headers, vin, ask(D, "10:00:40")) is None


async def test_the_batch_cuts_stored_seconds_too(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    first, second = await _seed(
        db_session, _fill(vin, D, "10:00:20", odo="10800"), _fill(vin, D, "10:00:40", odo="10900")
    )
    record_ids = f"{first.id},{second.id}"
    await _readings(db_session, vin, AFTER_TEN)

    # Uncut, the 10:00:40 fill would read E42.
    assert await _batch(client, auth_headers, vin, record_ids) == {}


# --- 6. Bounding kinds ---


@pytest.mark.parametrize(
    ("other", "bounds"),
    [
        pytest.param(
            {"missed_fillup": True, "liters": None, "kwh": Decimal("20")}, False, id="missed-charge"
        ),
        pytest.param({"missed_fillup": True, "liters": None}, True, id="missed-liquid"),
        pytest.param({"liters": None, "propane_liters": Decimal("20")}, False, id="propane-only"),
    ],
)
async def test_only_a_liquid_fill_ends_the_window(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    other: dict[str, Any],
    bounds: bool,
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D, "11:00", **other))
    await _readings(
        db_session, vin, [(at(D, "10:55"), 10.0), *every_minute(at(D, "11:05"), 5, 42.0)]
    )

    expected = None if bounds else reading(42, at(D, "11:05"), 5, after=65)
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == expected


# --- 7. A stale clock ---


@pytest.mark.parametrize(
    ("readings", "expected"),
    [
        pytest.param(
            [(at(D, "10:55"), 10.0), *every_minute(at(D, "11:05"), 5, 42.0)],
            reading(42, at(D, "11:05"), 5, after=65),
            id="not-ended-at-11-today",
        ),
        pytest.param(
            [(at(NEXT, "11:00"), 10.0), *every_minute(at(NEXT, "11:15"), 5, 42.0)],
            None,
            id="ended-at-11-tomorrow",
        ),
    ],
)
async def test_a_moved_date_moves_the_next_fill_whatever_filled_at_still_says(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    readings: list[Reading],
    expected: dict[str, Any] | None,
) -> None:
    vin = own_vehicle.vin
    # A PUT of the date alone leaves filled_at on the old day.
    moved = _fill(vin, NEXT, odo="10800")
    moved.filled_at = at(D, "11:00")
    await _seed(db_session, moved)
    await _readings(db_session, vin, readings)

    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == expected


# --- 8. Discovery ---


@pytest_asyncio.fixture
async def sd_device(db_session: AsyncSession, own_vehicle: Vehicle) -> AsyncIterator[str]:
    """A WiCAN on own_vehicle for the SD backfill, deleted afterwards (its VIN link is SET NULL)."""
    device_id = "ethsdcard0001"
    db_session.add(LiveLinkDevice(device_id=device_id, vin=own_vehicle.vin, enabled=True))
    await db_session.commit()
    yield device_id
    await db_session.rollback()
    await db_session.execute(delete(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id))
    await db_session.commit()


async def test_sd_backfilled_telemetry_is_found_with_no_parameter_row(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    sd_device: str,
) -> None:
    vin = own_vehicle.vin
    key = "52-EthanolSdCard"
    rows = [SdRow(key, value, stamp.replace(tzinfo=UTC)) for stamp, value in AFTER_TEN]

    assert await TelemetryService(db_session).bulk_backfill(vin, sd_device, rows) == len(rows)

    # Backfill never registers its keys, so only the latest table names this one.
    assert (
        await db_session.scalar(
            select(LiveLinkParameter.id).where(LiveLinkParameter.param_key == key)
        )
        is None
    )
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        42, at(D, "10:13"), 5, after=13, key=key
    )


async def test_rows_from_a_deleted_device_still_count(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    device = LiveLinkDevice(device_id="ethgone00001", vin=vin, enabled=True)
    db_session.add(device)
    await db_session.commit()
    await _readings(db_session, vin, AFTER_TEN, device="ethgone00001")
    await db_session.delete(device)
    await db_session.commit()

    assert (
        await db_session.scalar(
            select(LiveLinkDevice.id).where(LiveLinkDevice.device_id == "ethgone00001")
        )
        is None
    )
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        42, at(D, "10:13"), 5, after=13
    )


async def test_two_devices_with_different_ethanol_keys_are_both_read(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    await _readings(
        db_session,
        vin,
        [
            (at(D, "10:02"), 10.0),
            *((at(D, f"10:{m}"), float(v)) for m, v in ((13, 40), (15, 42), (19, 46), (21, 48))),
        ],
    )
    await _readings(
        db_session,
        vin,
        [(at(D, "10:14"), 41.0), (at(D, "10:16"), 39.0), (at(D, "10:17"), 44.0)],
        key="K52",
        device=OTHER_DEVICE,
    )
    # The fuel type PID is not a blend; read, it would be a sample of 0.
    await _readings(db_session, vin, [(at(D, "10:12"), 0.0)], key="51-FuelType")

    # 40, 41, 42, 39, 44 is 41 from 10:13 and both keys. The first device alone
    # would say 44, the second 41 from 10:14 over three.
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        41, at(D, "10:13"), 5, after=13
    )


async def test_two_keys_merge_by_time_then_id(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    # K52 goes in first, so at 10:11 its id is the lower one, though its key sorts last.
    await _readings(
        db_session,
        vin,
        [(at(D, "10:01"), 10.0), (at(D, "10:11"), 30.0), (at(D, "10:13"), 31.0)]
        + [(at(D, "10:16"), 32.0)],
        key="K52",
        device=OTHER_DEVICE,
    )
    await _readings(
        db_session,
        vin,
        [(at(D, "10:05"), 10.0), (at(D, "10:11"), 50.0), (at(D, "10:14"), 51.0)]
        + [(at(D, "10:15"), 52.0), (at(D, "10:17"), 53.0)],
    )

    # K52 anchors at 10:01. Then 30 and 50 at 10:11 (id order), 31, 51, 52: 50 over five.
    # Anchored on the first key alone it would start at 10:15; by time alone, at 50.
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) == reading(
        50, at(D, "10:11"), 5, after=11, key="K52"
    )


# --- 9. Time zones ---


async def test_a_chicago_fill_reads_utc_telemetry_from_its_own_minute(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
) -> None:
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, "America/Chicago")
    await _readings(
        db_session,
        vin,
        [
            # 07:10 UTC is 02:10 in Chicago, hours before the fill.
            (datetime(2026, 9, 1, 7, 10), 10.0),
            *every_minute(datetime(2026, 9, 1, 7, 20), 5, 80.0),
            # 07:05 CDT is 12:05 UTC.
            (datetime(2026, 9, 1, 12, 7), 10.0),
            *every_minute(datetime(2026, 9, 1, 12, 20), 5, 42.0),
        ],
    )

    assert await _single(client, auth_headers, vin, ask(D, "07:05")) == reading(
        42, datetime(2026, 9, 1, 12, 20), 5, after=15
    )


async def test_the_same_day_is_the_households_day(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
) -> None:
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, "America/Chicago")
    # 21:00 CDT is 02:00 UTC the next day; 21:15 is still the fill's evening at home.
    await _readings(
        db_session,
        vin,
        [(datetime(2026, 9, 2, 2, 2), 10.0), *every_minute(datetime(2026, 9, 2, 2, 15), 5, 42.0)],
    )

    assert await _single(client, auth_headers, vin, ask(D, "21:00")) == reading(
        42, datetime(2026, 9, 2, 2, 15), 5, after=15, same_day=True
    )


@pytest.mark.parametrize(
    ("day", "midnight"),
    [
        # A 23-hour day: the next midnight is CDT.
        pytest.param(date(2027, 3, 14), datetime(2027, 3, 15, 5, 0), id="spring-forward"),
        # A 25-hour day: the next midnight is CST.
        pytest.param(date(2026, 11, 1), datetime(2026, 11, 2, 6, 0), id="fall-back"),
    ],
)
async def test_a_date_only_fill_the_night_the_clocks_change_ends_at_its_own_midnight(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
    day: date,
    midnight: datetime,
) -> None:
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, "America/Chicago")
    await _readings(
        db_session,
        vin,
        [
            # The last half hour of the fill's own day.
            (midnight - timedelta(minutes=30), 10.0),
            *every_minute(midnight - timedelta(minutes=20), 5, 80.0),
            (midnight + timedelta(minutes=5), 10.0),
            *every_minute(midnight + timedelta(minutes=15), 5, 42.0),
            # An hour on, where a 24-hour day would put the spring midnight.
            *every_minute(midnight + timedelta(hours=1), 20, 80.0),
        ],
    )

    assert await _single(client, auth_headers, vin, ask(day)) == reading(
        42, midnight + timedelta(minutes=15), 5, same_day=False
    )


# --- 10. record_id, and the read gate on both routes (14) ---


async def test_record_id_leaves_the_record_out_of_its_own_bounds(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    (fill,) = await _seed(db_session, _fill(vin, D, "10:00", odo="10500"))
    record_id = fill.id
    await _readings(db_session, vin, AFTER_TEN)

    assert await _single(
        client, auth_headers, vin, ask(D, "10:00", record_id=record_id)
    ) == reading(42, at(D, "10:13"), 5, after=13)
    # Asked as a new fill-up, the stored one sits in the same minute.
    assert await _single(client, auth_headers, vin, ask(D, "10:00")) is None


async def test_another_vehicles_charge_id_is_just_an_id_this_car_lacks(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    new_vehicle: Callable[..., Awaitable[str]],
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    other_vin = await new_vehicle(fuel_type="gasoline", fuel_type_secondary="electric")
    (charge,) = await _seed(
        db_session, _fill(other_vin, D - timedelta(days=3), "10:00", liters=None, kwh=Decimal("20"))
    )
    charge_id = charge.id
    await _readings(db_session, vin, AFTER_TEN)

    # The charge check looks at this car's records only, so it can't tell what another car's id is.
    assert await _single(
        client, auth_headers, vin, ask(D, "10:00", record_id=charge_id)
    ) == reading(42, at(D, "10:13"), 5, after=13)


@pytest_asyncio.fixture
async def authz(
    db_session: AsyncSession, owned_vehicle: Vehicle
) -> AsyncIterator[tuple[str, list[int]]]:
    """The shared authz vehicle's VIN and a list for the fill-up ids a test puts on it.

    Those fill-ups and this module's telemetry on it go afterwards.
    """
    vin = owned_vehicle.vin
    made: list[int] = []
    yield vin, made
    await db_session.rollback()
    await db_session.execute(
        delete(FuelRecord).where(FuelRecord.vin == vin, FuelRecord.id.in_(made))
    )
    await db_session.execute(
        delete(VehicleTelemetry).where(
            VehicleTelemetry.vin == vin, VehicleTelemetry.device_id == DEVICE
        )
    )
    await db_session.execute(
        delete(VehicleTelemetryLatest).where(
            VehicleTelemetryLatest.vin == vin, VehicleTelemetryLatest.param_key == KEY
        )
    )
    await db_session.commit()


async def test_a_read_share_gets_both_answers_and_a_stranger_the_gates_refusal(
    client: AsyncClient,
    db_session: AsyncSession,
    authz: tuple[str, list[int]],
    livelink_enabled: None,
    owner_headers: dict[str, str],
    reader_headers: dict[str, str],
    unrelated_headers: dict[str, str],
) -> None:
    vin, made = authz
    (fill,) = await _seed(db_session, _fill(vin, D, "10:00", odo="10500"))
    record_id = fill.id
    made.append(record_id)
    params = as_edit(fill)
    await _readings(db_session, vin, AFTER_TEN)

    expected = reading(42, at(D, "10:13"), 5, after=13)
    for headers in (owner_headers, reader_headers):
        assert await _single(client, headers, vin, params) == expected
        assert await _batch(client, headers, vin, str(record_id)) == {record_id: expected}
    for url, query in ((SINGLE, params), (BATCH, {"record_ids": str(record_id)})):
        r = await client.get(url.format(vin=vin), params=query, headers=unrelated_headers)
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == "Not authorized to access this vehicle"


async def test_an_unknown_vin_is_the_gates_404_on_both_routes(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    for url, query in ((SINGLE, ask(D)), (BATCH, {"record_ids": "1"})):
        r = await client.get(
            url.format(vin="NOSUCHVIN00000000"), params=query, headers=auth_headers
        )
        assert r.status_code == 404, r.text
        # The gate's own 404, not a route that isn't there.
        assert r.json()["detail"] == "Vehicle not found"


# --- 11. The batch answers what the form would ---


async def test_the_batch_answers_what_the_form_would_for_each_stored_fill(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    a, b, c, e = (D + timedelta(days=n) for n in (0, 10, 20, 30))
    day = timedelta(days=1)
    fills = await _seed(
        db_session,
        _fill(vin, a, "10:00", odo="10000"),
        # Date-only, then timed the next morning.
        _fill(vin, b, odo="11000"),
        _fill(vin, b + day, "08:00", odo="11300"),
        # A same-stop partial and its full.
        _fill(vin, c, odo="12000", full=False, liters="10"),
        _fill(vin, c, odo="12000"),
        # Date-only, then date-only the next day: the first one's window is empty.
        _fill(vin, e, odo="13000"),
        _fill(vin, e + day, odo="13400"),
    )
    edits = {fill.id: as_edit(fill) for fill in fills}
    await _readings(
        db_session,
        vin,
        [
            (at(a, "10:02"), 10.0),
            *every_minute(at(a, "10:13"), 5, 42.0),
            (at(b + day, "00:05"), 10.0),
            *every_minute(at(b + day, "00:20"), 5, 40.0),
            (at(b + day, "08:01"), 10.0),
            *every_minute(at(b + day, "08:15"), 5, 45.0),
            (at(c + day, "00:05"), 10.0),
            *every_minute(at(c + day, "00:20"), 5, 50.0),
            (at(e + day, "00:05"), 10.0),
            *every_minute(at(e + day, "00:20"), 5, 55.0),
            (at(e + 2 * day, "00:05"), 10.0),
            *every_minute(at(e + 2 * day, "00:20"), 5, 60.0),
        ],
    )

    single = {
        record_id: await _single(client, auth_headers, vin, params)
        for record_id, params in edits.items()
    }
    expected = {record_id: answer for record_id, answer in single.items() if answer is not None}

    # The partial and the empty window get nothing; the other five differ by value.
    assert sorted(answer["ethanol_pct"] for answer in expected.values()) == [40, 42, 45, 50, 60]
    assert await _batch(client, auth_headers, vin, ",".join(map(str, edits))) == expected


async def test_the_batch_cuts_a_stored_time_to_its_minute_as_the_form_does(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    (fill,) = await _seed(db_session, _fill(vin, D, "10:00:40", odo="10500"))
    record_id = fill.id
    await _readings(
        db_session,
        vin,
        [
            (at(D, "10:00:20"), 10.0),
            (at(D, "10:05"), 10.0),
            (at(D, "10:12"), 42.0),
            (at(D, "10:13"), 42.0),
        ],
    )

    expected = reading(42, at(D, "10:12"), 2, after=12)
    form = ask(D, "10:00", odo="10500", full=True, record_id=record_id)
    assert await _single(client, auth_headers, vin, form) == expected
    # From 10:00:40 the anchor would be 10:05, and nothing is left after 10:15.
    assert await _batch(client, auth_headers, vin, str(record_id)) == {record_id: expected}
    # The path VIN is normalised before the gate here too.
    assert await _batch(client, auth_headers, vin.lower(), str(record_id)) == {record_id: expected}


async def test_a_fill_with_fuel_lines_gets_the_same_item_from_the_batch_as_from_the_form(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    """Two pumps on one fill-up (#344). It has litres, so the batch offers it like any
    fill (R25). A regression guard: nothing in the suggestion reads the lines."""
    vin = own_vehicle.vin
    fills = await _seed(
        db_session,
        _fill(vin, D - timedelta(days=1), "18:00", odo="10000"),
        FuelRecord(
            vin=vin,
            date=D,
            filled_at=at(D, "10:00"),
            odometer_km=Decimal("10500"),
            is_full_tank=True,
            **lined_columns(two_fuel_lines()),
        ),
    )
    params = as_edit(fills[1])
    record_id = fills[1].id
    assert len(fills[1].lines) == 2 and fills[1].tank_ethanol_pct is None
    await _readings(db_session, vin, AFTER_TEN)

    expected = reading(42, at(D, "10:13"), 5, after=13)
    assert await _single(client, auth_headers, vin, params) == expected
    assert await _batch(client, auth_headers, vin, str(record_id)) == {record_id: expected}


# --- 12. What the batch leaves out ---


async def test_the_batch_leaves_out_stored_figures_and_other_vehicles_records(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    new_vehicle: Callable[..., Awaitable[str]],
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    other_vin = await new_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")
    days = [D + timedelta(days=n) for n in (0, 10, 20)]
    stored_42, stored_0 = await _seed(
        db_session,
        _fill(vin, days[0], "10:00", odo="10500", pct=42),
        _fill(vin, days[1], "10:00", odo="11000", pct=0),
    )
    # Unfiltered by VIN, this one would read this car's telemetry on its day.
    (foreign,) = await _seed(db_session, _fill(other_vin, days[2], "10:00", odo="500"))
    edits = [as_edit(stored_42), as_edit(stored_0)]
    record_ids = f"{stored_42.id},{stored_0.id},{foreign.id},2147483000"
    for day in days:
        await _readings(
            db_session, vin, [(at(day, "10:02"), 10.0), *every_minute(at(day, "10:13"), 5, 42.0)]
        )

    # The form still offers one for each, 0 included: it's the user's box.
    assert [await _single(client, auth_headers, vin, params) for params in edits] == [
        reading(42, at(day, "10:13"), 5, after=13) for day in days[:2]
    ]
    assert await _batch(client, auth_headers, vin, record_ids) == {}


@pytest.mark.own_vehicle(fuel_type="e85", fuel_type_secondary="propane")
async def test_charges_and_propane_bottles_get_nothing_from_either_route(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
) -> None:
    vin = own_vehicle.vin
    days = [D, D + timedelta(days=10)]
    charge, bottle = await _seed(
        db_session,
        _fill(vin, days[0], "10:00", liters=None, kwh=Decimal("20")),
        _fill(vin, days[1], "10:00", liters=None, propane_liters=Decimal("20")),
    )
    edits = [as_edit(charge), as_edit(bottle)]
    record_ids = f"{charge.id},{bottle.id}"
    for day in days:
        await _readings(
            db_session, vin, [(at(day, "10:02"), 10.0), *every_minute(at(day, "10:13"), 5, 42.0)]
        )

    # The distance walk skips them, so their figure is never read.
    assert [await _single(client, auth_headers, vin, params) for params in edits] == [None, None]
    assert await _batch(client, auth_headers, vin, record_ids) == {}


# --- 13. Batch bounds ---


@pytest_asyncio.fixture
async def armed(db_session: AsyncSession, own_vehicle: Vehicle, livelink_enabled: None) -> str:
    """own_vehicle with the switch on and an ethanol key, so a request reaches the record query."""
    await _readings(db_session, own_vehicle.vin, [(at(D, "10:02"), 10.0)])
    return own_vehicle.vin


def _refused_ids(r: Response) -> None:
    """The batch's own 422 for record_ids, a string detail, not another route's path error."""
    assert r.status_code == 422, r.text
    assert "record_ids" in r.json()["detail"], r.text


def _invalid_query(r: Response, name: str) -> None:
    """The validation 422 for the query parameter ``name`` alone."""
    assert r.status_code == 422, r.text
    assert [detail["loc"] for detail in r.json()["details"]] == [["query", name]], r.text


async def test_fifty_distinct_ids_are_the_most(
    client: AsyncClient, auth_headers: dict[str, str], armed: str
) -> None:
    fifty = ",".join(str(n) for n in range(1, 51))

    assert await _batch(client, auth_headers, armed, fifty) == {}
    # A repeat counts once.
    assert await _batch(client, auth_headers, armed, f"{fifty},7") == {}
    r = await client.get(
        BATCH.format(vin=armed), params={"record_ids": f"{fifty},51"}, headers=auth_headers
    )
    _refused_ids(r)


@pytest.mark.parametrize(
    "keys",
    [
        pytest.param((KEY, "K52"), id="two-keys"),
        pytest.param((KEY, "K52", "EthanolPct"), id="three-keys"),
    ],
)
async def test_a_full_batch_reads_telemetry_twice_a_fill_whatever_the_keys(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    test_engine: AsyncEngine,
    keys: tuple[str, ...],
) -> None:
    # Every fill reaches both reads: an anchor at 10:02 on each key, then E42 from 10:13.
    vin = own_vehicle.vin
    fills = await _seed(
        db_session,
        *(_fill(vin, D + timedelta(days=n), "10:00", odo=str(10000 + 100 * n)) for n in range(50)),
    )
    record_ids = ",".join(str(fill.id) for fill in fills)
    for key in keys:
        drive = [
            row
            for n in range(50)
            for row in [
                (at(D + timedelta(days=n), "10:02"), 10.0),
                *every_minute(at(D + timedelta(days=n), "10:13"), 5, 42.0),
            ]
        ]
        db_session.add_all(
            VehicleTelemetry(vin=vin, device_id=DEVICE, param_key=key, value=value, timestamp=stamp)
            for stamp, value in drive
        )
        db_session.add(
            VehicleTelemetryLatest(vin=vin, param_key=key, value=42.0, timestamp=drive[-1][0])
        )
    await db_session.commit()

    telemetry_reads: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        # vehicle_telemetry_latest is the key lookup, not a reading.
        if re.search(r"\bvehicle_telemetry\b", statement):
            telemetry_reads.append(statement)

    event.listen(test_engine.sync_engine, "before_cursor_execute", count)
    try:
        found = await _batch(client, auth_headers, vin, record_ids)
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", count)

    assert sorted(found) == sorted(fill.id for fill in fills if fill.id is not None)
    assert {item["ethanol_pct"] for item in found.values()} == {42}
    assert len(telemetry_reads) <= 2 * len(fills), len(telemetry_reads)


async def test_more_keys_than_one_statement_holds_are_all_read(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    test_engine: AsyncEngine,
) -> None:
    # SQLite refuses a UNION ALL past 500 members, and each key is one.
    vin = own_vehicle.vin
    keys = [f"ETHANOL_{n:03d}" for n in range(501)]
    (fill,) = await _seed(db_session, _fill(vin, D, "10:00"))
    params = as_edit(fill)
    # The last key's group anchors at 10:01 and its 10:11 reading goes in first.
    await _readings(
        db_session,
        vin,
        [(at(D, "10:01"), 10.0), (at(D, "10:11"), 30.0), (at(D, "10:20"), 60.0)],
        key=keys[500],
    )
    await _readings(
        db_session,
        vin,
        [(at(D, "10:05"), 10.0), (at(D, "10:11"), 31.0), (at(D, "10:14"), 33.0)]
        + every_minute(at(D, "10:16"), 3, 80.0),
        key=keys[0],
    )
    # The last key of the second group, so a group can't drop its end.
    await _readings(db_session, vin, [(at(D, "10:12"), 32.0)], key=keys[199])
    await _readings(db_session, vin, [(at(D, "10:15"), 34.0)], key=keys[250])
    read = {keys[0], keys[199], keys[250], keys[500]}
    db_session.add_all(
        VehicleTelemetryLatest(vin=vin, param_key=key, value=0.0, timestamp=at(D, "09:00"))
        for key in keys
        if key not in read
    )
    await db_session.commit()

    telemetry_reads: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if re.search(r"\bvehicle_telemetry\b", statement):
            telemetry_reads.append(statement)

    event.listen(test_engine.sync_engine, "before_cursor_execute", count)
    try:
        single = await _single(client, auth_headers, vin, params)
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", count)

    # Anchored at 10:01 on the last group, then 30 (lower id) and 31 at 10:11, 32, 33
    # and 34 from four groups: 32 over five. The first group alone would anchor at
    # 10:05, and a merge that skipped the id would start on ETHANOL_000.
    expected = reading(32, at(D, "10:11"), 5, after=11, key=keys[500])
    assert single == expected
    assert await _batch(client, auth_headers, vin, str(fill.id)) == {fill.id: expected}
    # One statement per group for the anchor and one for the samples.
    groups = -(-len(keys) // KEY_GROUP_MAX)
    assert len(telemetry_reads) == 2 * groups, len(telemetry_reads)


@pytest.mark.parametrize("bad", ["abc", "0", "-3", "1.5", "2147483648", ""])
async def test_a_part_that_isnt_a_record_id_is_a_422(
    client: AsyncClient, auth_headers: dict[str, str], armed: str, bad: str
) -> None:
    r = await client.get(
        BATCH.format(vin=armed), params={"record_ids": f"1,{bad}"}, headers=auth_headers
    )
    _refused_ids(r)


async def test_the_largest_id_answers_with_nothing_and_an_empty_list_with_an_empty_list(
    client: AsyncClient, auth_headers: dict[str, str], armed: str
) -> None:
    assert await _batch(client, auth_headers, armed, "2147483647") == {}
    r = await client.get(BATCH.format(vin=armed), params={"record_ids": ""}, headers=auth_headers)
    assert (r.status_code, r.json()) == (200, {"suggestions": []})


async def test_no_record_ids_is_a_422(
    client: AsyncClient, auth_headers: dict[str, str], armed: str
) -> None:
    r = await client.get(BATCH.format(vin=armed), headers=auth_headers)
    _invalid_query(r, "record_ids")


async def test_the_single_routes_record_id_has_the_same_bounds(
    client: AsyncClient, auth_headers: dict[str, str], armed: str
) -> None:
    assert await _single(client, auth_headers, armed, ask(D, record_id=2147483647)) is None
    for bad in (0, 2147483648):
        r = await client.get(
            SINGLE.format(vin=armed), params=ask(D, record_id=bad), headers=auth_headers
        )
        _invalid_query(r, "record_id")


@pytest.mark.parametrize(
    ("zone", "params"),
    [
        pytest.param("UTC", ask(date(9999, 12, 31)), id="last-day"),
        pytest.param("UTC", ask(date(9999, 12, 31), "23:59"), id="last-minute"),
        pytest.param("Asia/Tokyo", ask(date(1, 1, 1), "00:30"), id="before-year-one-in-utc"),
    ],
)
async def test_a_date_at_the_end_of_the_calendar_offers_nothing(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    keep_rows: Keep,
    armed: str,
    zone: str,
    params: dict[str, str],
) -> None:
    await _household(db_session, keep_rows, zone)

    assert await _single(client, auth_headers, armed, params) is None


@pytest.mark.parametrize(
    ("zone", "day", "clock"),
    [
        pytest.param("UTC", date(9999, 12, 31), None, id="last-day"),
        pytest.param("America/Chicago", date(9999, 12, 31), "23:00", id="past-the-end-in-utc"),
        pytest.param("Asia/Tokyo", date(1, 1, 1), "00:30", id="before-year-one-in-utc"),
    ],
)
async def test_a_record_at_the_calendars_edge_leaves_the_rest_of_the_page_alone(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
    zone: str,
    day: date,
    clock: str | None,
) -> None:
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, zone)
    normal, edge = await _seed(
        db_session, _fill(vin, D, "10:00", odo="10500"), _fill(vin, day, clock, odo="10900")
    )
    normal_id, edge_id = normal.id, edge.id
    normal_params, edge_params = as_edit(normal), as_edit(edge)
    await _readings(db_session, vin, NEXT_MORNING)

    expected = await _single(client, auth_headers, vin, normal_params)
    assert expected is not None
    assert await _single(client, auth_headers, vin, edge_params) is None
    # The edge record can't be placed in time, and that's its own business.
    assert await _batch(client, auth_headers, vin, f"{normal_id},{edge_id}") == {
        normal_id: expected
    }


@pytest.mark.parametrize(
    ("zone", "day", "clock", "readings", "expected"),
    [
        # Anchored at 23:55, the re-learn would run into year 10000.
        pytest.param(
            "UTC",
            date(9999, 12, 24),
            "23:59",
            [(datetime(9999, 12, 31, 23, 55), 10.0)],
            None,
            id="relearn-past-the-end",
        ),
        # 22:00 UTC is already 10000-01-01 in Tokyo, and still not the fill's day.
        pytest.param(
            "Asia/Tokyo",
            date(9999, 12, 25),
            "08:00",
            [
                (datetime(9999, 12, 31, 12, 0), 10.0),
                (datetime(9999, 12, 31, 22, 0), 42.0),
                (datetime(9999, 12, 31, 22, 1), 42.0),
            ],
            reading(42, datetime(9999, 12, 31, 22, 0), 2, after=10020, same_day=False),
            id="household-day-past-the-end",
        ),
        # Tokyo ran 9:18:59 ahead then, so this day starts before year 1 in UTC.
        # It ends at 14:41:01 UTC, and only the end is needed.
        pytest.param(
            "Asia/Tokyo",
            date(1, 1, 1),
            "10:00",
            [
                (datetime(1, 1, 1, 1, 0), 10.0),
                (datetime(1, 1, 1, 1, 15), 42.0),
                (datetime(1, 1, 1, 1, 16), 42.0),
            ],
            reading(42, datetime(1, 1, 1, 1, 15), 2, after=33),
            id="timed-on-the-first-day",
        ),
        pytest.param(
            "Asia/Tokyo",
            date(1, 1, 1),
            None,
            [
                (datetime(1, 1, 1, 15, 0), 10.0),
                (datetime(1, 1, 1, 15, 15), 42.0),
                (datetime(1, 1, 1, 15, 16), 42.0),
            ],
            reading(42, datetime(1, 1, 1, 15, 15), 2, same_day=False),
            id="date-only-on-the-first-day",
        ),
    ],
)
async def test_a_fill_in_the_calendars_first_or_last_week_answers_on_both_routes(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
    zone: str,
    day: date,
    clock: str | None,
    readings: list[Reading],
    expected: dict[str, Any] | None,
) -> None:
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, zone)
    (fill,) = await _seed(db_session, _fill(vin, day, clock, odo="10500"))
    record_id, params = fill.id, as_edit(fill)
    # A device with a wrong clock can stamp readings this late, or this early.
    await _readings(db_session, vin, readings)

    assert await _single(client, auth_headers, vin, params) == expected
    assert await _batch(client, auth_headers, vin, str(record_id)) == (
        {} if expected is None else {record_id: expected}
    )


@pytest.mark.parametrize(("zone", "offset"), [("UTC", 0), ("America/Chicago", 6)])
async def test_a_date_only_fill_on_the_last_day_still_ends_a_window_a_week_before(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
    zone: str,
    offset: int,
) -> None:
    # Only its start counts as a neighbour; the end of 9999-12-31 is past the calendar.
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, zone)
    day = date(9999, 12, 24)
    fill, last = await _seed(
        db_session,
        _fill(vin, day, "10:00", odo="10500"),
        _fill(vin, date(9999, 12, 31), odo="11000"),
    )
    params, fill_id, record_ids = as_edit(fill), fill.id, f"{fill.id},{last.id}"
    # The household clock as UTC: Chicago is six hours behind in December.
    shift = timedelta(hours=offset)
    drive = [(at(day, "10:02"), 10.0), *every_minute(at(day, "10:13"), 5, 42.0)]
    await _readings(db_session, vin, [(stamp + shift, value) for stamp, value in drive])

    expected = reading(42, at(day, "10:13") + shift, 5, after=13)
    assert await _single(client, auth_headers, vin, params) == expected
    assert await _batch(client, auth_headers, vin, record_ids) == {fill_id: expected}


async def test_a_date_only_neighbour_starts_at_the_households_midnight_not_utcs(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
) -> None:
    # 19:30 in Chicago is past midnight UTC, so a UTC midnight would end the window first.
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, "America/Chicago")
    fill, after = await _seed(
        db_session,
        _fill(vin, D, "19:30", odo="10500"),
        _fill(vin, NEXT, odo="11000"),
    )
    params, fill_id, record_ids = as_edit(fill), fill.id, f"{fill.id},{after.id}"
    # Chicago is five hours behind UTC in September.
    shift = timedelta(hours=5)
    drive = [(at(D, "19:32"), 10.0), *every_minute(at(D, "19:43"), 5, 42.0)]
    await _readings(db_session, vin, [(stamp + shift, value) for stamp, value in drive])

    expected = reading(42, at(D, "19:43") + shift, 5, after=13)
    assert await _single(client, auth_headers, vin, params) == expected
    assert await _batch(client, auth_headers, vin, record_ids) == {fill_id: expected}


# --- 15. The date range the bounding fills are read over ---


async def test_the_bounding_fills_run_from_the_date_to_eight_days_on(
    db_session: AsyncSession, own_vehicle: Vehicle, livelink_enabled: None
) -> None:
    vin = own_vehicle.vin
    await _seed(
        db_session,
        *(_fill(vin, D + timedelta(days=n), odo=str(10000 + 100 * n)) for n in (-1, 0, 8, 9)),
    )
    await _readings(db_session, vin, AFTER_TEN)

    ctx = await load_suggestion_context(db_session, vin, [D])

    assert ctx is not None
    assert ctx.keys == (KEY,)
    assert sorted(fill.date for fill in ctx.fills) == [D, D + timedelta(days=8)]


async def test_no_context_without_an_ethanol_key(
    db_session: AsyncSession, own_vehicle: Vehicle, livelink_enabled: None
) -> None:
    vin = own_vehicle.vin
    await _seed(db_session, _fill(vin, D, odo="10000"))
    await _readings(db_session, vin, AFTER_TEN, key="51-FuelType")

    assert await load_suggestion_context(db_session, vin, [D]) is None


async def test_a_fill_eight_days_on_still_bounds_a_week_with_a_short_day(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    own_vehicle: Vehicle,
    livelink_enabled: None,
    keep_rows: Keep,
) -> None:
    vin = own_vehicle.vin
    await _household(db_session, keep_rows, "America/Chicago")
    # The clocks go forward on the 14th, so 00:30 on the 18th is under 168 hours
    # after the 10th ends.
    fill, _ = await _seed(
        db_session,
        _fill(vin, date(2027, 3, 10), odo="10000"),
        _fill(vin, date(2027, 3, 18), "00:30", odo="10500"),
    )
    params, record_ids = as_edit(fill), str(fill.id)
    # 00:35 to 00:50 CDT on the 18th, all after the 00:30 fill.
    await _readings(
        db_session,
        vin,
        [
            (datetime(2027, 3, 18, 5, 35), 10.0),
            (datetime(2027, 3, 18, 5, 46), 42.0),
            (datetime(2027, 3, 18, 5, 48), 42.0),
            (datetime(2027, 3, 18, 5, 50), 42.0),
        ],
    )

    # Reading fills only to D+7 would miss the 18th and suggest E42.
    assert await _single(client, auth_headers, vin, params) is None
    assert await _batch(client, auth_headers, vin, record_ids) == {}
