"""A threshold alert is sent after the commit, off the ingest path (B6-1).

`check_thresholds` used to await the notification inline, so a slow service
held up the MQTT frame (and every frame behind it on the one subscriber) once
per cooldown. Now ingest decides, holds the parameter (`alert_retry_at`) and
queues the send for after the commit. The send stamps the cooldown when a
service takes it and leaves the hold when none does, as T6 did inline.

Committed, not flushed: the send runs in its own session after the commit.

A send's result can land after its lines changed. The retry hold is what says
the result still belongs to the row: every decision stamps a new one, a line
change clears it, and the write-back only lands while the row still carries
the hold its send was decided with (R1-M2).
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_parameter import LiveLinkParameter
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.services import livelink_alerts, livelink_service
from app.services.livelink_alerts import ThresholdAlert
from app.services.livelink_ingest import ingest
from app.services.livelink_sources.base import MqttEnvelope
from app.services.livelink_sources.generic_mqtt import GenericMqttModule
from app.services.livelink_sources.presets import PRESETS
from app.services.livelink_sources.presets.contents import TankContents
from app.services.livelink_sources.presets.sensors import create_sensor, delete_sensor_readings
from app.services.livelink_sources.wican import WicanModule
from app.services.post_commit import drain
from app.services.telemetry_service import TelemetryService

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("livelink_enabled")]

#: A key nothing else registers: parameter rows are global.
KEY = "B61_COOLANT_TEMP"
SEND = (
    "app.services.notifications.dispatcher.NotificationDispatcher.notify_livelink_threshold_alert"
)

_SEQ = itertools.count()


@pytest_asyncio.fixture
async def coolant(db_session: AsyncSession) -> AsyncGenerator[None]:
    """The key's row, with a high line at 105, gone again afterwards."""
    await db_session.execute(delete(LiveLinkParameter).where(LiveLinkParameter.param_key == KEY))
    db_session.add(
        LiveLinkParameter(
            param_key=KEY,
            display_name="Coolant",
            unit="°C",
            param_class="temperature",
            category="engine",
            warning_max=105.0,
            show_on_dashboard=True,
            archive_only=False,
            storage_interval_seconds=0,
        )
    )
    await db_session.commit()
    yield
    await drain()
    await db_session.rollback()
    await db_session.execute(delete(LiveLinkParameter).where(LiveLinkParameter.param_key == KEY))
    await db_session.commit()


async def _wican(db: AsyncSession, make_livelink_vehicle) -> str:
    _vin, device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    device_id = device.device_id
    await db.commit()
    return device_id


def _frame(device_id: str, value: float = 120.0) -> MqttEnvelope:
    return MqttEnvelope(f"wican/{device_id}/can/rx", f'{{"{KEY}": {value}}}'.encode())


async def _param(db: AsyncSession) -> LiveLinkParameter:
    db.expire_all()
    return (
        await db.execute(select(LiveLinkParameter).where(LiveLinkParameter.param_key == KEY))
    ).scalar_one()


class _Slow:
    """A notification service that answers when the test says so."""

    def __init__(self, results: dict[str, bool]) -> None:
        self.results = results
        self.release = asyncio.Event()
        self.calls = 0
        self._gates = [self.release]
        #: The post-commit job each send runs in, in call order, so a test can
        #: wait for one send's write-back and commit without draining the rest.
        self.jobs: list[asyncio.Task[Any]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> dict[str, bool]:
        self.calls += 1
        job = asyncio.current_task()
        if job is not None:
            self.jobs.append(job)
        await self.release.wait()
        return self.results

    def hold_later_sends(self) -> asyncio.Event:
        """The gate the sends already out wait on. `release` now answers only later ones."""
        earlier = self.release
        self.release = asyncio.Event()
        self._gates.append(self.release)
        return earlier

    def release_all(self) -> None:
        for gate in self._gates:
            gate.set()


@pytest_asyncio.fixture
async def slow(monkeypatch) -> AsyncGenerator[_Slow]:
    """A service that answers when told, and always answers by teardown: a
    send left waiting would hold `drain` (and the next test) for ever."""
    service = _Slow({"ntfy": True})
    monkeypatch.setattr(SEND, service)
    yield service
    service.release_all()
    await drain()


@pytest.mark.usefixtures("coolant")
async def test_ingest_returns_without_waiting_for_the_send(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow
):
    """Red on 4954e3a3: ingest awaited the send, so it was still waiting at
    the timeout."""
    device_id = await _wican(db_session, make_livelink_vehicle)

    await asyncio.wait_for(ingest(WicanModule(), _frame(device_id), db_session), timeout=2)
    await db_session.commit()

    held = await _param(db_session)
    # Held while the send is out, and not stamped until a service takes it.
    assert held.alert_retry_at is not None
    assert held.warning_last_notified_at is None

    slow.release.set()
    await drain()

    sent = await _param(db_session)
    assert slow.calls == 1
    assert sent.warning_last_notified_at is not None
    assert sent.alert_retry_at is None


@pytest.mark.usefixtures("coolant")
async def test_a_breach_while_the_send_is_out_sends_nothing_more(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow
):
    """The hold taken at the decision is what keeps the next frames from
    queueing sends of their own (kills dropping it). On 4954e3a3 the first
    frame waits on the send, so this times out there."""
    device_id = await _wican(db_session, make_livelink_vehicle)

    for _ in range(3):
        await asyncio.wait_for(ingest(WicanModule(), _frame(device_id), db_session), timeout=2)
        await db_session.commit()
        await asyncio.sleep(0)
    slow.release.set()
    await drain()

    assert slow.calls == 1


@pytest.mark.usefixtures("coolant")
async def test_a_send_no_service_takes_keeps_the_hold(
    db_session: AsyncSession, make_livelink_vehicle, monkeypatch
):
    """Regression guard: T6's rule (R2), now in the background. No stamp, and
    the next try waits out one cooldown. Kills a send that doesn't hold."""
    device_id = await _wican(db_session, make_livelink_vehicle)
    monkeypatch.setattr(SEND, AsyncMock(return_value={"discord": False}))

    await ingest(WicanModule(), _frame(device_id), db_session)
    await db_session.commit()
    await drain()

    after = await _param(db_session)
    assert after.warning_last_notified_at is None
    assert after.alert_retry_at is not None


@pytest.mark.usefixtures("coolant")
async def test_a_rolled_back_ingest_sends_nothing(
    db_session: AsyncSession, make_livelink_vehicle, monkeypatch
):
    """The frame's own transaction failed, so its alert never happened."""
    device_id = await _wican(db_session, make_livelink_vehicle)
    send = AsyncMock(return_value={"ntfy": True})
    monkeypatch.setattr(SEND, send)

    await ingest(WicanModule(), _frame(device_id), db_session)
    await db_session.rollback()
    await drain()

    send.assert_not_awaited()
    assert (await _param(db_session)).alert_retry_at is None


#: A preset sensor's level: notify once per crossing (`once`).
TANK = "B61_TANK_LEVEL_PCT"


@pytest_asyncio.fixture
async def tank(db_session: AsyncSession) -> AsyncGenerator[None]:
    """The tank's row, with a low line at 25%, gone again afterwards."""
    await db_session.execute(delete(LiveLinkParameter).where(LiveLinkParameter.param_key == TANK))
    db_session.add(
        LiveLinkParameter(
            param_key=TANK,
            display_name="Tank 1 level",
            unit="%",
            param_class="propane",
            warning_min=25.0,
            show_on_dashboard=True,
            archive_only=False,
            storage_interval_seconds=0,
        )
    )
    await db_session.commit()
    yield
    await drain()
    await db_session.rollback()
    await db_session.execute(delete(LiveLinkParameter).where(LiveLinkParameter.param_key == TANK))
    await db_session.commit()


async def _tank_state(db: AsyncSession) -> str | None:
    db.expire_all()
    return (
        await db.execute(
            select(LiveLinkParameter.alert_state).where(LiveLinkParameter.param_key == TANK)
        )
    ).scalar_one()


async def _level(db: AsyncSession, vin: str, value: float) -> None:
    await TelemetryService(db).check_thresholds(vin, TANK, value, once=True)
    await db.commit()
    await asyncio.sleep(0)  # the send starts


@pytest.mark.usefixtures("tank")
async def test_a_refill_while_the_send_is_out_rearms_it(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow
):
    """The delivery stored the band over the refill that landed while it was
    out, so the next drop said nothing. Red on 1083b351 (state 'low', one send)."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    await _level(db_session, vin, 40.0)
    slow.release.set()
    await drain()

    assert await _tank_state(db_session) is None

    await _level(db_session, vin, 20.0)
    await drain()

    assert slow.calls == 2
    assert await _tank_state(db_session) == "low"
    # Delivered sends aren't tracked any more.
    tank_id = (
        await db_session.execute(
            select(LiveLinkParameter.id).where(LiveLinkParameter.param_key == TANK)
        )
    ).scalar_one()
    assert tank_id not in livelink_alerts._in_flight


@pytest.mark.usefixtures("tank")
async def test_jitter_while_the_send_is_out_keeps_the_band(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow
):
    """Regression guard: only a reading clear of the margin re-arms, as when
    the band was stored inline. Kills counting any reading above the line."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    await _level(db_session, vin, 27.0)
    slow.release.set()
    await drain()

    assert await _tank_state(db_session) == "low"


# ---------------------------------------------------------------------------
# A line change while the send is out (R1-M2)
# ---------------------------------------------------------------------------


async def _put(client, headers, key: str, body: dict[str, object]) -> None:
    resp = await client.put(f"/api/livelink/parameters/{key}", json=body, headers=headers)
    assert resp.status_code == 200, resp.text


async def _row(db: AsyncSession, key: str) -> LiveLinkParameter:
    db.expire_all()
    return (
        await db.execute(select(LiveLinkParameter).where(LiveLinkParameter.param_key == key))
    ).scalar_one()


async def _outcome(db: AsyncSession, key: str = TANK) -> tuple[object, ...]:
    """(alert_state, alert_retry_at, warning_last_notified_at) as stored."""
    row = await _row(db, key)
    return row.alert_state, row.alert_retry_at, row.warning_last_notified_at


@pytest.mark.usefixtures("tank")
async def test_a_line_change_while_the_send_is_out_drops_its_result(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow, client, auth_headers
):
    """The send was decided on the old lines, so its band and stamp don't
    land. Red on main: it stored 'low' and stamped the cooldown."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    await _put(client, auth_headers, TANK, {"warning_min": 30})
    slow.release.set()
    await drain()

    assert slow.calls == 1
    assert await _outcome(db_session) == (None, None, None)


@pytest.mark.usefixtures("tank")
async def test_a_line_change_between_the_send_and_its_write_back_drops_it(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow, client, auth_headers, monkeypatch
):
    """By then the send has left `_in_flight`, so nothing in memory can tell:
    only the hold can. The change commits before the UPDATE runs, while the
    job's own session holds no write lock."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()
    write_back = livelink_alerts._write_back
    changed: list[bool] = []

    async def _change_first(db: AsyncSession, alert: ThresholdAlert) -> None:
        changed.append(alert.param_id not in livelink_alerts._in_flight)
        await _put(client, auth_headers, TANK, {"warning_min": 30})
        await write_back(db, alert)

    monkeypatch.setattr(livelink_alerts, "_write_back", _change_first)

    await _level(db_session, vin, 20.0)
    slow.release.set()
    await drain()

    assert changed == [True]
    assert await _outcome(db_session) == (None, None, None)


@pytest.mark.usefixtures("tank")
async def test_a_line_changed_and_changed_back_still_drops_the_result(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow, client, auth_headers
):
    """ABA: the lines end up as they were at the decision, so a check on the
    lines would let the result through. The hold it was decided with is gone."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    await _put(client, auth_headers, TANK, {"warning_min": 30})
    await _put(client, auth_headers, TANK, {"warning_min": 25})
    slow.release.set()
    await drain()

    assert (await _row(db_session, TANK)).warning_min == 25.0
    assert await _outcome(db_session) == (None, None, None)


@pytest.mark.usefixtures("tank")
async def test_a_late_result_leaves_a_newer_hold_and_its_send_alone(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow, client, auth_headers
):
    """After the change the next reading decides again, with a hold of its
    own. The first send answers while the second is still out: it must not
    clear that hold or store its band. The second still lands."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    first = slow.hold_later_sends()
    await _put(client, auth_headers, TANK, {"warning_min": 30})
    await _level(db_session, vin, 28.0)
    _state, newer, _stamp = await _outcome(db_session)
    assert newer is not None

    assert len(slow.jobs) == 2
    first.set()
    await slow.jobs[0]

    assert await _outcome(db_session) == (None, newer, None)

    slow.release.set()
    await drain()

    state, hold, stamp = await _outcome(db_session)
    assert (slow.calls, state, hold) == (2, "low", None)
    assert stamp is not None


@pytest.mark.usefixtures("coolant")
async def test_a_hold_committed_after_the_edit_loaded_the_row_is_still_cleared(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow, client, auth_headers, monkeypatch
):
    """F-1: the edit loaded the row before an ingest committed a new hold, so
    the row it holds says there's none. Writing None to that attribute is a
    no-op and the hold would survive; the clear is an UPDATE instead. Red on
    main: nothing clears it."""
    device_id = await _wican(db_session, make_livelink_vehicle)
    get_parameter = TelemetryService.get_parameter
    ingested: list[bool] = []

    async def _then_ingest(self: TelemetryService, param_key: str) -> LiveLinkParameter | None:
        param = await get_parameter(self, param_key)
        if not ingested:
            ingested.append(True)
            async with AsyncSession(
                db_session.bind, expire_on_commit=False, autoflush=False
            ) as other:
                await ingest(WicanModule(), _frame(device_id), other)
                await other.commit()
            await asyncio.sleep(0)  # the send starts
        return param

    monkeypatch.setattr(TelemetryService, "get_parameter", _then_ingest)
    await _put(client, auth_headers, KEY, {"warning_max": 110})

    assert ingested == [True]
    assert slow.calls == 1
    state, hold, _stamp = await _outcome(db_session, KEY)
    assert (state, hold) == (None, None)

    slow.release.set()
    await drain()

    assert await _outcome(db_session, KEY) == (None, None, None)


@pytest.mark.usefixtures("tank")
async def test_with_nothing_changed_the_write_back_still_lands(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow
):
    """Regression guard: the band stored and the hold cleared, as before the
    guard. Paired with the line-change tests above, which fail on main."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    slow.release.set()
    await drain()

    state, hold, stamp = await _outcome(db_session)
    assert (state, hold) == ("low", None)
    assert stamp is not None


@pytest.mark.usefixtures("tank")
async def test_a_parameter_deleted_while_the_send_is_out_writes_nothing(
    db_session: AsyncSession, make_livelink_vehicle, slow: _Slow, caplog_only, caplog
) -> None:
    """Regression guard: the UPDATE matches no row, and the job doesn't fail.
    Paired with the line-change tests above, which fail on main."""
    vin, _device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    await db_session.commit()

    await _level(db_session, vin, 20.0)
    await db_session.execute(delete(LiveLinkParameter).where(LiveLinkParameter.param_key == TANK))
    await db_session.commit()
    with caplog_only("app.services.post_commit"):
        slow.release.set()
        await drain()

    assert slow.calls == 1
    assert [r.getMessage() for r in caplog.records if r.name == "app.services.post_commit"] == []
    gone = await db_session.execute(
        select(LiveLinkParameter.id).where(LiveLinkParameter.param_key == TANK)
    )
    assert gone.first() is None


# ---------------------------------------------------------------------------
# A holding tank, through a real preset ingest
# ---------------------------------------------------------------------------

MOPEKA = PRESETS["mopeka"]


@dataclass(frozen=True)
class _Sensor:
    vin: str
    device_id: str
    topic: str
    #: The level's parameter key.
    key: str


async def _make_sensor(db: AsyncSession, make_livelink_vehicle, contents: TankContents) -> _Sensor:
    """A Mopeka sensor made the way the preset makes one, its level mapped."""
    vin, _wican_device = await make_livelink_vehicle("b61", str(next(_SEQ)))
    topic = f"test/b61/{next(_SEQ)}/{contents}/level_percent"
    device = await create_sensor(db, MOPEKA, "Tank", vin, {"LEVEL_PCT": topic}, contents=contents)
    await db.commit()
    index = MOPEKA.index_of_device(device.device_id)
    assert index is not None
    return _Sensor(vin, device.device_id, topic, MOPEKA.key(index, "LEVEL_PCT"))


async def _remove_sensor(db: AsyncSession, device_id: str) -> None:
    await drain()
    await db.rollback()
    # The rollback expired it; read it again rather than lazy load in async.
    device = (
        await db.execute(select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id))
    ).scalar_one()
    await delete_sensor_readings(db, device)
    await db.execute(delete(LiveLinkTopicMap).where(LiveLinkTopicMap.device_id == device_id))
    await db.execute(delete(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id))
    await db.commit()


@pytest_asyncio.fixture
async def grey_sensor(
    db_session: AsyncSession, make_livelink_vehicle
) -> AsyncGenerator[tuple[str, str]]:
    """A grey water sensor, its level on the high side from the start.
    (topic, level key); gone afterwards."""
    sensor = await _make_sensor(db_session, make_livelink_vehicle, "grey_water")
    yield sensor.topic, sensor.key
    await _remove_sensor(db_session, sensor.device_id)


async def test_a_holding_tank_through_a_preset_ingest_notifies_twice_until_emptied(
    db_session: AsyncSession, grey_sensor: tuple[str, str], monkeypatch
):
    """High, critical high, back under critical, then emptied: two sends, and
    the next fill sends again. Each reading is ingested, committed and sent
    after the commit, and the parameter is read back from the database."""
    topic, key = grey_sensor
    send = AsyncMock(return_value={"ntfy": True})
    monkeypatch.setattr(SEND, send)
    module = GenericMqttModule()
    await module.refresh(db_session)

    states: list[str | None] = []
    for level in (80.0, 95.0, 85.0, 80.0, 70.0):
        await ingest(module, MqttEnvelope(topic, str(level).encode()), db_session)
        await db_session.commit()
        await drain()
        states.append((await _row(db_session, key)).alert_state)

    bands = [call.kwargs["band"] for call in send.await_args_list]
    assert bands == ["high", "critical_high"]
    assert states == ["high", "critical_high", "critical_high", "critical_high", None]
    assert [call.kwargs["threshold_value"] for call in send.await_args_list] == [75.0, 90.0]

    await ingest(module, MqttEnvelope(topic, b"80"), db_session)
    await db_session.commit()
    await drain()

    assert [call.kwargs["band"] for call in send.await_args_list][2:] == ["high"]
    assert (await _row(db_session, key)).alert_state == "high"


# ---------------------------------------------------------------------------
# A contents flip while the send is out (R1-M2), through the real device PUT
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def propane_sensor(
    db_session: AsyncSession, make_livelink_vehicle
) -> AsyncGenerator[_Sensor]:
    """A propane sensor: Low 25, Critical 10. Gone afterwards."""
    sensor = await _make_sensor(db_session, make_livelink_vehicle, "propane")
    yield sensor
    await _remove_sensor(db_session, sensor.device_id)


async def _flip(client, headers, device_id: str, contents: str) -> None:
    resp = await client.put(
        f"/api/livelink/devices/{device_id}", json={"tank_contents": contents}, headers=headers
    )
    assert resp.status_code == 200, resp.text


async def _lines(db: AsyncSession, key: str) -> tuple[float | None, ...]:
    row = await _row(db, key)
    return row.warning_min, row.critical_min, row.warning_max, row.critical_max


async def _empties(db: AsyncSession, sensor: _Sensor, value: float = 20.0) -> None:
    """The propane level drops past Low: a send goes out, decided on the supply's lines."""
    await TelemetryService(db).check_thresholds(sensor.vin, sensor.key, value, once=True)
    await db.commit()
    await asyncio.sleep(0)  # the send starts


async def test_a_flip_while_the_send_is_out_drops_its_result(
    db_session: AsyncSession, propane_sensor: _Sensor, slow: _Slow, client, auth_headers
):
    """(a) The 'low' was decided on a propane tank's lines. Stored over a grey
    tank's, it would sit there until the tank happened to cross back."""
    await _empties(db_session, propane_sensor)
    await _flip(client, auth_headers, propane_sensor.device_id, "grey_water")
    slow.release.set()
    await drain()

    assert slow.calls == 1
    assert await _outcome(db_session, propane_sensor.key) == (None, None, None)
    assert await _lines(db_session, propane_sensor.key) == (None, None, 75.0, 90.0)


async def test_a_flip_between_the_send_and_its_write_back_drops_it(
    db_session: AsyncSession,
    propane_sensor: _Sensor,
    slow: _Slow,
    client,
    auth_headers,
    monkeypatch,
):
    """(b) The send has left `_in_flight` by then, so only the hold can tell.
    The flip commits before the UPDATE runs, while the job's own session holds
    no write lock."""
    write_back = livelink_alerts._write_back
    flipped: list[bool] = []

    async def _flip_first(db: AsyncSession, alert: ThresholdAlert) -> None:
        flipped.append(alert.param_id not in livelink_alerts._in_flight)
        await _flip(client, auth_headers, propane_sensor.device_id, "black_water")
        await write_back(db, alert)

    monkeypatch.setattr(livelink_alerts, "_write_back", _flip_first)

    await _empties(db_session, propane_sensor)
    slow.release.set()
    await drain()

    assert flipped == [True]
    assert await _outcome(db_session, propane_sensor.key) == (None, None, None)


async def test_a_flip_and_a_flip_back_still_drop_the_result(
    db_session: AsyncSession, propane_sensor: _Sensor, slow: _Slow, client, auth_headers
):
    """(c) ABA: grey and back to propane puts the decision's very lines back,
    so a check on the lines would let the result through. The hold is gone."""
    await _empties(db_session, propane_sensor)
    await _flip(client, auth_headers, propane_sensor.device_id, "grey_water")
    await _flip(client, auth_headers, propane_sensor.device_id, "propane")
    slow.release.set()
    await drain()

    assert await _lines(db_session, propane_sensor.key) == (25.0, 10.0, None, None)
    assert await _outcome(db_session, propane_sensor.key) == (None, None, None)


async def test_a_hold_committed_after_the_flip_loaded_the_row_is_still_cleared(
    db_session: AsyncSession,
    propane_sensor: _Sensor,
    slow: _Slow,
    client,
    auth_headers,
    monkeypatch,
):
    """F-1: the flip holds the device and the level's row as they were before
    an ingest committed a new hold. Writing None over that loaded None writes
    nothing and the hold would survive; the clear is an UPDATE instead."""
    module = GenericMqttModule()
    await module.refresh(db_session)
    stage = livelink_service.stage_contents_change
    ingested: list[bool] = []

    async def _ingest_first(db: AsyncSession, *args: Any) -> bool:
        loaded = (
            await db.execute(
                select(LiveLinkParameter).where(LiveLinkParameter.param_key == propane_sensor.key)
            )
        ).scalar_one()
        assert loaded.alert_retry_at is None
        async with AsyncSession(db_session.bind, expire_on_commit=False, autoflush=False) as other:
            await ingest(module, MqttEnvelope(propane_sensor.topic, b"20"), other)
            await other.commit()
        await asyncio.sleep(0)  # the send starts
        ingested.append(True)
        return await stage(db, *args)

    monkeypatch.setattr(livelink_service, "stage_contents_change", _ingest_first)
    await _flip(client, auth_headers, propane_sensor.device_id, "grey_water")

    assert ingested == [True]
    assert slow.calls == 1
    state, hold, _stamp = await _outcome(db_session, propane_sensor.key)
    assert (state, hold) == (None, None)

    slow.release.set()
    await drain()

    assert await _outcome(db_session, propane_sensor.key) == (None, None, None)
