"""A tank sensor's level lines always match what its tank holds.

Whatever lands in between: a contents flip committed while a line edit or
another flip was on its way, a rename that fails after the flip was staged, or
a level mapped under a key that only looks like the sensor's. Each race is
replayed with a second session that commits at the exact point, so it runs the
same on SQLite and PostgreSQL.
"""

from __future__ import annotations

import itertools
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.livelink_vocab import TankContents
from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_parameter import LiveLinkParameter
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.routes import livelink_admin
from app.services import livelink_service
from app.services.livelink_service import LiveLinkService
from app.services.livelink_sources.presets import PRESETS
from app.services.livelink_sources.presets import sensors as preset_sensors
from app.services.livelink_sources.presets.sensors import (
    create_sensor,
    delete_sensor_readings,
    live_sensors,
)
from app.utils.datetime_utils import utc_now

MOPEKA = PRESETS["mopeka"]
DEVICES = "/api/livelink/devices"
PARAMS = "/api/livelink/parameters"
MAPS = "/api/livelink/topic-maps"

#: (warning_min, critical_min, warning_max, critical_max) a new sensor starts with.
SUPPLY = (25.0, 10.0, None, None)
HOLDING = (None, None, 75.0, 90.0)

_TAGS = itertools.count()


@dataclass(frozen=True)
class _Sensor:
    device_id: str
    index: int
    #: The level's parameter key.
    key: str


MakeSensor = Callable[[TankContents], Awaitable[_Sensor]]


@pytest_asyncio.fixture
async def sensors(db_session: AsyncSession) -> AsyncGenerator[MakeSensor]:
    """Makes Mopeka sensors the way the preset does, level mapped. Gone afterwards."""
    made: list[str] = []

    async def make(contents: TankContents) -> _Sensor:
        topic = f"test/consistency/{next(_TAGS)}/level_percent"
        device = await create_sensor(
            db_session, MOPEKA, "Tank", None, {"LEVEL_PCT": topic}, contents=contents
        )
        await db_session.commit()
        made.append(device.device_id)
        index = MOPEKA.index_of_device(device.device_id)
        assert index is not None
        return _Sensor(device.device_id, index, MOPEKA.key(index, "LEVEL_PCT"))

    yield make

    await db_session.rollback()
    for device_id in made:
        device = (
            await db_session.execute(
                select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
            )
        ).scalar_one_or_none()
        if device is not None:
            await delete_sensor_readings(db_session, device)
        await db_session.execute(
            delete(LiveLinkTopicMap).where(LiveLinkTopicMap.device_id == device_id)
        )
        await db_session.execute(
            delete(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
        )
    # The padded keys below are no sensor's, so deleting the sensor leaves them.
    await db_session.execute(
        delete(LiveLinkParameter).where(
            LiveLinkParameter.param_key.like("PROPANE\\_T0%", escape="\\")
        )
    )
    await db_session.commit()


@pytest.fixture
def no_reload():
    """A mapping change resubscribes the live MQTT connection; there is none here."""
    with patch("app.routes.livelink_admin.mqtt_subscriber.reload", new=AsyncMock()) as reload:
        yield reload


def _other(db_session: AsyncSession) -> AsyncSession:
    """A second session on the same database, as a second request would have."""
    return AsyncSession(db_session.bind, expire_on_commit=False, autoflush=False)


async def _flip_elsewhere(db_session: AsyncSession, device_id: str, contents: TankContents) -> None:
    """Another admin's contents change, committed from its own session."""
    async with _other(db_session) as other:
        changed = await LiveLinkService(other).update_device(device_id, {"tank_contents": contents})
        assert changed is not None


async def _stored(
    db_session: AsyncSession, sensor: _Sensor, key: str | None = None
) -> tuple[Any, ...]:
    """(contents, lines, alert_state, alert_retry_at, label) as committed, read
    from a session of its own so nothing the request's session holds can answer."""
    async with _other(db_session) as other:
        device = (
            await other.execute(
                select(LiveLinkDevice).where(LiveLinkDevice.device_id == sensor.device_id)
            )
        ).scalar_one()
        param = (
            await other.execute(
                select(LiveLinkParameter).where(LiveLinkParameter.param_key == (key or sensor.key))
            )
        ).scalar_one()
        lines = (param.warning_min, param.critical_min, param.warning_max, param.critical_max)
        return device.tank_contents, lines, param.alert_state, param.alert_retry_at, device.label


# ---------------------------------------------------------------------------
# C-H1: a line edit checked against the contents before a flip committed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "held", [pytest.param(False, id="device-not-held"), pytest.param(True, id="device-held")]
)
async def test_a_flip_committed_between_the_line_check_and_its_write_is_409(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor, monkeypatch, held: bool
):
    """The edit checked a Low line against a propane tank, then grey water
    committed before the edit wrote it. Written anyway, a waste tank would
    warn as it empties. Red before the fix: 200, and Low 30 beside High 75.

    `held`: the request's session already holds the device, loaded before the
    flip, so a second look that asks the session instead of the database
    still says propane."""
    sensor = await sensors("propane")
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == sensor.device_id)
        )
    ).scalar_one()
    if not held:
        del device
    check = livelink_admin.fill_key_lines
    flipped: list[bool] = []

    async def _flip_after_the_check(db: AsyncSession, param_key: str):
        lines = await check(db, param_key)
        if not flipped:
            flipped.append(True)
            await _flip_elsewhere(db_session, sensor.device_id, "grey_water")
        return lines

    monkeypatch.setattr(livelink_admin, "fill_key_lines", _flip_after_the_check)

    resp = await client.put(
        f"{PARAMS}/{sensor.key}", json={"warning_min": 30}, headers=auth_headers
    )

    assert flipped == [True]
    assert resp.status_code == 409, resp.text
    contents, lines, *_rest = await _stored(db_session, sensor)
    assert (contents, lines) == ("grey_water", HOLDING)


async def test_a_line_edit_with_no_flip_in_between_still_saves(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor
):
    """Guard: the re-check after the write passes when nothing moved. Paired
    with the 409 above, which is red before the fix."""
    sensor = await sensors("grey_water")

    resp = await client.put(
        f"{PARAMS}/{sensor.key}", json={"warning_max": 70, "critical_max": 85}, headers=auth_headers
    )

    assert resp.status_code == 200, resp.text
    contents, lines, *_rest = await _stored(db_session, sensor)
    assert (contents, lines) == ("grey_water", (None, None, 70.0, 85.0))


# ---------------------------------------------------------------------------
# C-H2: two flips from the same loaded contents
# ---------------------------------------------------------------------------


async def test_a_flip_that_loaded_contents_changed_since_is_409(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor, monkeypatch
):
    """Both started from propane. Grey water committed first, so fresh water,
    a supply like the propane it loaded, kept no reset and left a fresh water
    tank on grey's High lines. Red before the fix: 200, fresh water, High 75."""
    sensor = await sensors("propane")
    stage = livelink_service.stage_contents_change
    staged: list[str] = []

    async def _grey_lands_first(db: AsyncSession, *args: Any) -> None:
        staged.append(args[-1])
        if len(staged) == 1:
            await _flip_elsewhere(db_session, sensor.device_id, "grey_water")
        await stage(db, *args)

    monkeypatch.setattr(livelink_service, "stage_contents_change", _grey_lands_first)

    resp = await client.put(
        f"{DEVICES}/{sensor.device_id}", json={"tank_contents": "fresh_water"}, headers=auth_headers
    )

    assert staged == ["fresh_water", "grey_water"]
    assert resp.status_code == 409, resp.text
    contents, lines, *_rest = await _stored(db_session, sensor)
    assert (contents, lines) == ("grey_water", HOLDING)


async def test_a_legacy_sensor_still_flips(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor
):
    """Guard: the compare is on the stored NULL, not the propane it reads as,
    so a sensor from before contents isn't refused as changed. Paired with the
    409 above."""
    sensor = await sensors("propane")
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == sensor.device_id)
        )
    ).scalar_one()
    device.tank_contents = None
    await db_session.commit()

    resp = await client.put(
        f"{DEVICES}/{sensor.device_id}", json={"tank_contents": "black_water"}, headers=auth_headers
    )

    assert resp.status_code == 200, resp.text
    contents, lines, *_rest = await _stored(db_session, sensor)
    assert (contents, lines) == ("black_water", HOLDING)


# ---------------------------------------------------------------------------
# C-H3: a rename and a flip in one request
# ---------------------------------------------------------------------------


async def _seed_low_band(db_session: AsyncSession, sensor: _Sensor) -> datetime:
    """Low lines 30/12 on the sensor's level, a notified Low band and a hold. Returns the hold."""
    hold = utc_now().replace(microsecond=0) + timedelta(minutes=30)
    param = (
        await db_session.execute(
            select(LiveLinkParameter).where(LiveLinkParameter.param_key == sensor.key)
        )
    ).scalar_one()
    param.warning_min, param.critical_min = 30.0, 12.0
    param.alert_state, param.alert_retry_at = "low", hold
    await db_session.commit()
    return hold


async def _display_name(db_session: AsyncSession, sensor: _Sensor) -> str | None:
    """The level's display name as committed, from a session of its own."""
    async with _other(db_session) as other:
        return (
            await other.execute(
                select(LiveLinkParameter.display_name).where(
                    LiveLinkParameter.param_key == sensor.key
                )
            )
        ).scalar_one()


async def test_a_rename_that_fails_saves_none_of_the_edit(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor, monkeypatch
):
    """The flip and its reset committed before the rename ran, so a failed
    rename answered with an error and still threw away the old lines. Red
    before the fix: grey water and High 75 in a fresh session. The rename now
    runs before the flip is staged, so this one fails with nothing of the
    flip in the session yet; the test below fails after it's staged."""
    sensor = await sensors("propane")
    hold = await _seed_low_band(db_session, sensor)

    def _fails(*_args: Any) -> str:
        raise RuntimeError("rename failed")

    monkeypatch.setattr(preset_sensors, "reading_display_name", _fails)

    with pytest.raises(RuntimeError, match="rename failed"):
        await client.put(
            f"{DEVICES}/{sensor.device_id}",
            json={"label": "Grey tank", "tank_contents": "grey_water"},
            headers=auth_headers,
        )

    assert await _stored(db_session, sensor) == (
        "propane",
        (30.0, 12.0, None, None),
        "low",
        hold,
        "Tank",
    )


async def test_a_failure_after_the_flip_is_staged_takes_the_rename_with_it(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor, monkeypatch
):
    """It fails after the flip is staged, with everything flushed into the
    transaction: the label, the renamed readings, the contents and the reset
    lines. None of it may land. A step that committed on its own (the rename,
    the flip) would outlive the failed request."""
    sensor = await sensors("propane")
    hold = await _seed_low_band(db_session, sensor)
    name_before = await _display_name(db_session, sensor)
    stage = livelink_service.stage_contents_change
    staged: list[tuple[Any, ...]] = []

    async def _stage_then_fail(db: AsyncSession, *args: Any) -> None:
        await stage(db, *args)
        await db.flush()
        # What the request had staged, read inside its own transaction.
        device = (
            await db.execute(
                select(LiveLinkDevice.tank_contents, LiveLinkDevice.label).where(
                    LiveLinkDevice.device_id == sensor.device_id
                )
            )
        ).one()
        level = (
            await db.execute(
                select(LiveLinkParameter.warning_max, LiveLinkParameter.display_name).where(
                    LiveLinkParameter.param_key == sensor.key
                )
            )
        ).one()
        staged.append((*device, *level))
        raise RuntimeError("after the stage")

    monkeypatch.setattr(livelink_service, "stage_contents_change", _stage_then_fail)

    with pytest.raises(RuntimeError, match="after the stage"):
        await client.put(
            f"{DEVICES}/{sensor.device_id}",
            json={"label": "Grey tank", "tank_contents": "grey_water"},
            headers=auth_headers,
        )

    # The flip, its reset and the rename were all in the transaction.
    assert staged == [("grey_water", "Grey tank", HOLDING[2], "Grey tank level")]
    assert await _stored(db_session, sensor) == (
        "propane",
        (30.0, 12.0, None, None),
        "low",
        hold,
        "Tank",
    )
    assert await _display_name(db_session, sensor) == name_before


async def test_a_rename_and_a_flip_land_together(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor
):
    """Guard: one commit takes both. Paired with the failure above."""
    sensor = await sensors("propane")

    resp = await client.put(
        f"{DEVICES}/{sensor.device_id}",
        json={"label": "Grey tank", "tank_contents": "grey_water"},
        headers=auth_headers,
    )

    assert resp.status_code == 200, resp.text
    contents, lines, _state, _hold, label = await _stored(db_session, sensor)
    assert (contents, lines, label) == ("grey_water", HOLDING, "Grey tank")
    async with _other(db_session) as other:
        name = (
            await other.execute(
                select(LiveLinkParameter.display_name).where(
                    LiveLinkParameter.param_key == sensor.key
                )
            )
        ).scalar_one()
    assert name == "Grey tank level"


# ---------------------------------------------------------------------------
# C-H4: a level mapped under a key that only parses to the sensor's
# ---------------------------------------------------------------------------


def test_only_the_exact_key_a_sensor_is_made_with_is_its():
    """`PROPANE_T01_LEVEL_PCT` parsed as sensor 1's level once the zero was
    dropped, so it was the level to the Live tab and the line check while the
    reset only knew `PROPANE_T1_LEVEL_PCT`. Same for a padded device id."""
    assert MOPEKA.split_key("PROPANE_T1_LEVEL_PCT") == (1, "LEVEL_PCT")
    assert MOPEKA.split_key("PROPANE_T12_SENSOR_BATT_PCT") == (12, "SENSOR_BATT_PCT")
    assert MOPEKA.index_of_device("mopeka-t12") == 12
    for padded in ("PROPANE_T01_LEVEL_PCT", "PROPANE_T001_LEVEL_PCT", "PROPANE_T012_DEPTH_MM"):
        assert MOPEKA.split_key(padded) is None, padded
        assert MOPEKA.index_of_key(padded) is None, padded
        assert MOPEKA.reading_of_key(padded) is None, padded
    assert MOPEKA.index_of_device("mopeka-t01") is None


async def test_a_level_mapped_under_a_padded_key_is_an_ordinary_parameter(
    client, auth_headers, db_session: AsyncSession, sensors: MakeSensor, no_reload
):
    """Repoint the level at `PROPANE_T0{n}_LEVEL_PCT`. The Live tab, the flip
    and the line check all take it as an ordinary reading: no tank drawn from
    it, its lines left alone by the flip, and either side of line allowed.
    Red before the fix: it was the card's level, kept its Low line through the
    flip, and refused one after it."""
    sensor = await sensors("propane")
    padded = f"PROPANE_T0{sensor.index}_LEVEL_PCT"
    level_map = (
        await db_session.execute(
            select(LiveLinkTopicMap.id).where(LiveLinkTopicMap.param_key == sensor.key)
        )
    ).scalar_one()
    repointed = await client.patch(
        f"{MAPS}/{level_map}", json={"param_key": padded}, headers=auth_headers
    )
    assert repointed.status_code == 200, repointed.text
    seeded = await client.put(f"{PARAMS}/{padded}", json={"warning_min": 30}, headers=auth_headers)
    assert seeded.status_code == 200, seeded.text

    db_session.expire_all()
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == sensor.device_id)
        )
    ).scalar_one()
    (card,) = await live_sensors(db_session, [device], 5, utc_now())
    assert card.fill_key is None
    assert [reading.param_key for reading in card.readings] == [padded]

    flipped = await client.put(
        f"{DEVICES}/{sensor.device_id}", json={"tank_contents": "grey_water"}, headers=auth_headers
    )
    assert flipped.status_code == 200, flipped.text
    _contents, padded_lines, *_rest = await _stored(db_session, sensor, padded)
    assert padded_lines == (30.0, None, None, None)
    # The sensor's own level key, mapped or not, is what the flip resets.
    _contents, own_lines, *_rest = await _stored(db_session, sensor)
    assert own_lines == HOLDING

    low = await client.put(f"{PARAMS}/{padded}", json={"warning_min": 20}, headers=auth_headers)
    assert low.status_code == 200, low.text

    readings = await client.get(f"{DEVICES}/{sensor.device_id}/readings", headers=auth_headers)
    assert readings.status_code == 200, readings.text
    (only,) = readings.json()["readings"]
    assert (only["param_key"], only["alert_lines"]) == (padded, [])
