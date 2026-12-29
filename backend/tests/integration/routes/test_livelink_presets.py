"""A preset adds ONE sensor: its own device, and a topic map per chosen reading.

Sensor indexes are never reused and the suite shares one database, so every
index here is read from `next_sensor_index` at the start of the test, never
assumed to be 1.
"""

import dataclasses
import itertools
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_parameter import LiveLinkParameter
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.models.vehicle import Vehicle
from app.models.vehicle_telemetry import (
    TelemetryDailySummary,
    VehicleTelemetry,
    VehicleTelemetryLatest,
)
from app.services.livelink_service import LiveLinkService
from app.services.livelink_sources.presets import PRESETS
from app.services.livelink_sources.presets.sensors import next_sensor_index
from app.utils.datetime_utils import utc_now

BASE = "/api/livelink/presets"
MOPEKA = PRESETS["mopeka"]


@pytest_asyncio.fixture(autouse=True)
async def _clean(db_session):
    """Topic maps, generic devices and preset-shaped parameters, before and after.

    Parameters too: they are what keeps an index held after its device is gone,
    so a leftover one moves every later test's index along.
    """

    async def _wipe():
        await db_session.execute(delete(LiveLinkTopicMap))
        await db_session.execute(
            delete(LiveLinkDevice).where(LiveLinkDevice.kind == "generic_mqtt")
        )
        await db_session.execute(
            delete(LiveLinkParameter).where(
                LiveLinkParameter.param_key.startswith("PROPANE_T")
                | LiveLinkParameter.param_key.startswith("RV_GATEWAY_")
                | LiveLinkParameter.param_key.startswith("PLAINTEST_T")
            )
        )
        await db_session.commit()

    await _wipe()
    yield
    await _wipe()


@pytest.fixture
def no_reload():
    with patch("app.routes.livelink_admin.mqtt_subscriber.reload", new=AsyncMock()) as r:
        yield r


def _topics(tag: str, *suffixes: str) -> dict[str, str]:
    """Distinct per test: a topic already mapped anywhere is refused."""
    return {suffix: f"test/{tag}/{suffix.lower()}" for suffix in suffixes}


@pytest.fixture
def plain_preset(monkeypatch) -> None:
    """A preset with no contents setting in the catalogue for one test, as
    another kind of sensor might be."""
    plain = dataclasses.replace(
        MOPEKA,
        name="plain",
        title="Plain",
        key_prefix="PLAINTEST",
        device_prefix="plaintest-t",
        contents=None,
        default_contents=None,
    )
    monkeypatch.setitem(PRESETS, plain.name, plain)


async def _add(
    client, headers, label="Front tank", vin=None, topics=None, preset="mopeka", **extra
):
    """Apply a preset. `extra` joins the body as is, so a test can send
    `contents=None` apart from leaving it out."""
    return await client.post(
        f"{BASE}/{preset}/apply",
        json={"label": label, "vin": vin, "topics": topics or _topics(label, "LEVEL_PCT"), **extra},
        headers=headers,
    )


async def _parameter(db_session, key):
    db_session.expire_all()
    return (
        await db_session.execute(
            select(LiveLinkParameter).where(LiveLinkParameter.param_key == key)
        )
    ).scalar_one_or_none()


async def _sensor_count(db_session) -> int:
    return (
        await db_session.execute(
            select(func.count())
            .select_from(LiveLinkDevice)
            .where(LiveLinkDevice.preset_key == "mopeka")
        )
    ).scalar_one()


# ---------------------------------------------------------------------------
# The catalogue
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_catalogue_describes_one_sensor(client, auth_headers):
    resp = await client.get(BASE, headers=auth_headers)

    assert resp.status_code == 200
    mopeka = {p["name"]: p for p in resp.json()}["mopeka"]
    assert mopeka["title"] == "Mopeka"
    assert [r["suffix"] for r in mopeka["readings"]] == [
        "LEVEL_PCT",
        "TEMP_C",
        "SENSOR_BATT_PCT",
        "QUALITY",
        "DEPTH_MM",
        "REJECTED",
        "AVAILABLE",
    ]
    assert [r["suffix"] for r in mopeka["readings"] if r["required"]] == ["LEVEL_PCT"]
    level = mopeka["readings"][0]
    assert level["default_topic"] == "level_percent"
    assert "level" in level["keywords"]


@pytest.mark.asyncio
async def test_the_catalogue_offers_the_contents(client, auth_headers, plain_preset):
    """The add-sensor form shows a Contents select when a preset has some, and
    starts it on the default. A preset with none offers an empty list."""
    resp = await client.get(BASE, headers=auth_headers)

    assert resp.status_code == 200
    by_name = {p["name"]: p for p in resp.json()}
    mopeka, plain = by_name["mopeka"], by_name["plain"]
    assert mopeka["contents"] == ["propane", "fresh_water", "grey_water", "black_water"]
    assert mopeka["default_contents"] == "propane"
    assert (plain["contents"], plain["default_contents"]) == ([], None)


def test_the_description_names_every_tank():
    assert MOPEKA.description == (
        "Mopeka Pro Check tank sensors: propane, fresh, grey or black water."
    )


def test_no_reading_belongs_to_the_gateway():
    """The relay's Wi-Fi signal and uptime are the gateway's, not a tank's."""
    for reading in MOPEKA.readings:
        assert "GATEWAY" not in reading.suffix
        assert "gateway" not in reading.name


def test_the_description_assumes_no_count_layout_or_bottle():
    """Somebody else's setup might be different: one tank or three, another
    gateway, another bottle."""
    for word in ("Two", "ESPHome", "30 lb", "gateway"):
        assert word not in MOPEKA.description


def test_each_reading_says_how_it_is_shown():
    """The tank card and the settings drawer read these: "sensor heard" is Yes
    or No, not 1.0, and quality is a grade out of 3."""
    shown = {r.suffix: (r.format, r.max_value) for r in MOPEKA.readings}

    assert shown["AVAILABLE"] == ("boolean", None)
    assert shown["REJECTED"] == ("count", None)
    assert shown["QUALITY"] == ("of_max", 3)
    assert shown["TEMP_C"] == ("value", None)
    assert shown["DEPTH_MM"] == ("value", None)


def test_the_tank_is_filled_by_the_level():
    assert MOPEKA.fill_suffix == "LEVEL_PCT"
    assert MOPEKA.reading(MOPEKA.fill_suffix) is not None


def test_every_default_topic_is_one_exact_segment():
    """It is appended to the level topic's folder, so it cannot carry a slash
    or a wildcard."""
    for reading in MOPEKA.readings:
        assert not {"/", "+", "#"} & set(reading.default_topic)


# ---------------------------------------------------------------------------
# Adding a sensor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adding_a_sensor_creates_its_device_maps_and_names(
    client, auth_headers, db_session, test_vehicle, no_reload
):
    n = await next_sensor_index(db_session, MOPEKA)

    resp = await _add(
        client,
        auth_headers,
        vin=test_vehicle["vin"],
        topics=_topics("front", "LEVEL_PCT", "TEMP_C"),
    )

    assert resp.status_code == 201
    assert resp.json()["device_id"] == f"mopeka-t{n}"
    assert resp.json()["preset_key"] == "mopeka"
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == f"mopeka-t{n}")
        )
    ).scalar_one()
    assert (device.kind, device.label, device.vin) == (
        "generic_mqtt",
        "Front tank",
        test_vehicle["vin"],
    )
    maps = (
        (
            await db_session.execute(
                select(LiveLinkTopicMap)
                .where(LiveLinkTopicMap.device_id == f"mopeka-t{n}")
                .order_by(LiveLinkTopicMap.id)
            )
        )
        .scalars()
        .all()
    )
    # Level first: the readings list shows keys in mapping order.
    assert [(m.topic, m.param_key) for m in maps] == [
        ("test/front/level_pct", f"PROPANE_T{n}_LEVEL_PCT"),
        ("test/front/temp_c", f"PROPANE_T{n}_TEMP_C"),
    ]
    # One at a time: `_parameter` expires everything it did not just load.
    level = await _parameter(db_session, f"PROPANE_T{n}_LEVEL_PCT")
    level_fields = (level.display_name, level.storage_interval_seconds)
    temp = await _parameter(db_session, f"PROPANE_T{n}_TEMP_C")
    temp_fields = (temp.display_name, temp.storage_interval_seconds)
    # Retained messages replay on every resubscribe; without an interval each
    # reconnect writes a row.
    assert level_fields == ("Front tank level", 300)
    assert temp_fields == ("Front tank temperature", 300)


@pytest.mark.asyncio
async def test_a_new_sensor_starts_with_the_default_alert_lines(
    client, auth_headers, db_session, no_reload
):
    n = await next_sensor_index(db_session, MOPEKA)

    resp = await _add(
        client, auth_headers, topics=_topics("lines", "LEVEL_PCT", "SENSOR_BATT_PCT", "TEMP_C")
    )

    assert resp.status_code == 201
    level = await _parameter(db_session, f"PROPANE_T{n}_LEVEL_PCT")
    level_lines = (level.warning_min, level.critical_min)
    battery = await _parameter(db_session, f"PROPANE_T{n}_SENSOR_BATT_PCT")
    battery_lines = (battery.warning_min, battery.critical_min)
    temp = await _parameter(db_session, f"PROPANE_T{n}_TEMP_C")
    temp_lines = (temp.warning_min, temp.critical_min)
    assert level_lines == (25.0, 10.0)
    assert battery_lines == (20.0, None)
    assert temp_lines == (None, None)


async def _lines(db_session, key) -> tuple[float | None, ...]:
    """(warning_min, critical_min, warning_max, critical_max) as stored."""
    param = await _parameter(db_session, key)
    assert param is not None, key
    return param.warning_min, param.critical_min, param.warning_max, param.critical_max


async def _stored_contents(db_session, device_id) -> str | None:
    db_session.expire_all()
    return (
        await db_session.execute(
            select(LiveLinkDevice.tank_contents).where(LiveLinkDevice.device_id == device_id)
        )
    ).scalar_one()


#: The level lines a new sensor starts with: (warning_min, critical_min,
#: warning_max, critical_max). A holding tank's are on the high side only.
STARTING_LINES = {
    "propane": (25.0, 10.0, None, None),
    "fresh_water": (25.0, 10.0, None, None),
    "grey_water": (None, None, 75.0, 90.0),
    "black_water": (None, None, 75.0, 90.0),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("contents", list(STARTING_LINES))
async def test_a_new_sensor_starts_with_its_contents_lines(
    client, auth_headers, db_session, no_reload, contents
):
    """And the battery keeps its own low line at 20 whatever the tank holds
    (a guard: that part passes on main, the level part doesn't)."""
    n = await next_sensor_index(db_session, MOPEKA)

    resp = await _add(
        client,
        auth_headers,
        topics=_topics(f"starts-{contents}", "LEVEL_PCT", "SENSOR_BATT_PCT"),
        contents=contents,
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["tank_contents"] == contents
    assert await _stored_contents(db_session, f"mopeka-t{n}") == contents
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES[contents]
    assert await _lines(db_session, f"PROPANE_T{n}_SENSOR_BATT_PCT") == (20.0, None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra", [pytest.param({}, id="omitted"), pytest.param({"contents": None}, id="null")]
)
async def test_no_contents_means_the_presets_default(
    client, auth_headers, db_session, no_reload, extra
):
    """An old client sends no contents at all, and keeps getting propane."""
    n = await next_sensor_index(db_session, MOPEKA)

    resp = await _add(client, auth_headers, topics=_topics("default", "LEVEL_PCT"), **extra)

    assert resp.status_code == 201, resp.text
    assert resp.json()["tank_contents"] == "propane"
    assert await _stored_contents(db_session, f"mopeka-t{n}") == "propane"
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["propane"]


@pytest.mark.asyncio
async def test_unknown_contents_is_422_and_creates_nothing(
    client, auth_headers, db_session, no_reload
):
    resp = await _add(client, auth_headers, contents="diesel")

    assert resp.status_code == 422
    assert await _sensor_count(db_session) == 0


@pytest.mark.asyncio
async def test_contents_on_a_preset_without_any_is_422_and_creates_nothing(
    client, auth_headers, db_session, no_reload, plain_preset
):
    resp = await _add(client, auth_headers, preset="plain", contents="propane")

    assert resp.status_code == 422, resp.text
    devices = await db_session.execute(
        select(func.count()).select_from(LiveLinkDevice).where(LiveLinkDevice.preset_key == "plain")
    )
    assert devices.scalar_one() == 0


@pytest.mark.asyncio
async def test_a_preset_without_contents_still_adds_a_sensor_without_any(
    client, auth_headers, db_session, no_reload, plain_preset
):
    """A null contents there is no contents, not a 422."""
    resp = await _add(client, auth_headers, preset="plain", contents=None)

    assert resp.status_code == 201, resp.text
    assert resp.json()["tank_contents"] is None


@pytest.mark.asyncio
async def test_a_reading_left_blank_is_not_mapped(client, auth_headers, db_session, no_reload):
    topics = {**_topics("blank", "LEVEL_PCT"), "TEMP_C": "  "}

    resp = await _add(client, auth_headers, topics=topics)

    assert resp.status_code == 201
    maps = (
        (
            await db_session.execute(
                select(LiveLinkTopicMap.param_key).where(
                    LiveLinkTopicMap.device_id == resp.json()["device_id"]
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(maps) == 1 and maps[0].endswith("_LEVEL_PCT")


@pytest.mark.asyncio
async def test_each_sensor_gets_the_next_index(client, auth_headers, db_session, no_reload):
    n = await next_sensor_index(db_session, MOPEKA)

    first = await _add(client, auth_headers, label="Front tank")
    second = await _add(client, auth_headers, label="Rear tank")

    assert first.json()["device_id"] == f"mopeka-t{n}"
    assert second.json()["device_id"] == f"mopeka-t{n + 1}"


@pytest.mark.asyncio
async def test_a_new_sensor_never_takes_an_older_sensors_index(
    client, auth_headers, db_session, no_reload
):
    """One more than the highest index held, so the gap a deleted sensor
    leaves stays a gap: a third tank is t3, never a second t1."""
    n = await next_sensor_index(db_session, MOPEKA)
    await _add(client, auth_headers, label="Front tank")
    await _add(client, auth_headers, label="Rear tank")

    deleted = await client.delete(f"/api/livelink/devices/mopeka-t{n}", headers=auth_headers)
    third = await _add(client, auth_headers, label="Spare tank")

    assert deleted.status_code == 204
    assert third.json()["device_id"] == f"mopeka-t{n + 2}"


@pytest.mark.asyncio
async def test_deleting_a_sensor_deletes_its_readings(
    client, auth_headers, db_session, test_user, test_vehicle, no_reload
):
    """A sensor's keys are its own, so once it is gone nothing can show them in
    context: left behind they were loose tiles on the Live tab and a second
    "Front tank level" in Charts. Every vehicle it reported to, and a reading
    whose mapping was removed earlier, go with it. A key mapped by hand on the
    sensor may be shared with another device, and stays, as does every other
    sensor's: t10, which shares t1's digits, and a hand-made lowercase key,
    which SQLite's case-blind LIKE would otherwise match."""
    n = await next_sensor_index(db_session, MOPEKA)
    vin = test_vehicle["vin"]
    old_vin = "SENSORMOVEDFROM01"
    moved_from = Vehicle(
        vin=old_vin,
        user_id=test_user["id"],
        nickname="Old trailer",
        vehicle_type="Car",
        year=2010,
        make="Test",
        model="Trailer",
    )
    db_session.add(moved_from)
    await db_session.commit()
    await _add(client, auth_headers, vin=vin, topics=_topics("gone", "LEVEL_PCT", "TEMP_C"))
    await _add(
        client, auth_headers, label="Rear tank", vin=vin, topics=_topics("kept", "LEVEL_PCT")
    )
    unmapped = f"PROPANE_T{n}_DEPTH_MM"
    shared = "TEST_SENSOR_SHARED_CABIN_TEMP"
    db_session.add(
        LiveLinkTopicMap(
            device_id=f"mopeka-t{n}", topic="test/gone/cabin", role="telemetry", param_key=shared
        )
    )
    gone = [f"PROPANE_T{n}_LEVEL_PCT", f"PROPANE_T{n}_TEMP_C", unmapped]
    lookalikes = [f"PROPANE_T{n}0_LEVEL_PCT", f"propane_t{n}_level_pct"]
    kept = [f"PROPANE_T{n + 1}_LEVEL_PCT", *lookalikes, shared]
    at = utc_now()
    for key in [unmapped, shared, *lookalikes]:
        db_session.add(LiveLinkParameter(param_key=key))
    for key in gone + kept:
        # Apart in time: history is unique per (device, key, timestamp).
        for on, when in ((vin, at), (old_vin, at - timedelta(days=1))):
            db_session.add(VehicleTelemetryLatest(vin=on, param_key=key, value=1.0, timestamp=when))
            db_session.add(
                VehicleTelemetry(
                    vin=on, device_id=f"mopeka-t{n}", param_key=key, value=1.0, timestamp=when
                )
            )
            db_session.add(TelemetryDailySummary(vin=on, param_key=key, date=when, sample_count=1))
    await db_session.commit()

    try:
        resp = await client.delete(f"/api/livelink/devices/mopeka-t{n}", headers=auth_headers)

        assert resp.status_code == 204
        db_session.expire_all()
        left = {}
        for model in (
            VehicleTelemetryLatest,
            VehicleTelemetry,
            TelemetryDailySummary,
            LiveLinkParameter,
        ):
            keys = await db_session.execute(
                select(model.param_key).where(model.param_key.in_(gone + kept))
            )
            left[model.__name__] = sorted(set(keys.scalars()))
        assert left == dict.fromkeys(left, sorted(kept))
    finally:
        for model in (VehicleTelemetryLatest, VehicleTelemetry, TelemetryDailySummary):
            await db_session.execute(delete(model).where(model.param_key.in_(gone + kept)))
        # `_clean` takes the rest, but its prefix match is case-blind on SQLite
        # only, so the lowercase key goes here for PostgreSQL.
        await db_session.execute(
            delete(LiveLinkParameter).where(LiveLinkParameter.param_key.in_([shared, *lookalikes]))
        )
        await db_session.execute(delete(Vehicle).where(Vehicle.vin == old_vin))
        await db_session.commit()


@pytest.mark.asyncio
async def test_deleting_a_handmade_device_keeps_its_readings(
    client, auth_headers, db_session, test_vehicle, no_reload
):
    """Only a preset sensor's keys are its own. A device made by hand, even one
    named like a sensor, maps keys another device may share."""
    n = await next_sensor_index(db_session, MOPEKA)
    vin = test_vehicle["vin"]
    key = f"PROPANE_T{n}_LEVEL_PCT"
    db_session.add(LiveLinkDevice(device_id=f"mopeka-t{n}", kind="generic_mqtt", vin=vin))
    db_session.add(LiveLinkParameter(param_key=key))
    db_session.add(VehicleTelemetryLatest(vin=vin, param_key=key, value=1.0, timestamp=utc_now()))
    await db_session.commit()

    try:
        resp = await client.delete(f"/api/livelink/devices/mopeka-t{n}", headers=auth_headers)

        assert resp.status_code == 204
        db_session.expire_all()
        latest = await db_session.execute(
            select(VehicleTelemetryLatest.param_key).where(VehicleTelemetryLatest.param_key == key)
        )
        assert list(latest.scalars()) == [key]
        assert await _parameter(db_session, key) is not None
    finally:
        await db_session.execute(
            delete(VehicleTelemetryLatest).where(VehicleTelemetryLatest.param_key == key)
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_an_index_held_only_by_a_parameter_is_skipped(
    client, auth_headers, db_session, no_reload
):
    """The device and its maps are gone; the parameter is what remembers."""
    n = await next_sensor_index(db_session, MOPEKA)
    db_session.add(LiveLinkParameter(param_key=f"PROPANE_T{n}_LEVEL_PCT"))
    await db_session.commit()

    resp = await _add(client, auth_headers)

    assert resp.json()["device_id"] == f"mopeka-t{n + 1}"


@pytest.mark.asyncio
async def test_an_index_held_only_by_a_device_id_is_skipped(
    client, auth_headers, db_session, no_reload
):
    """A device made by hand under a sensor's name: creating over it would 500
    on the primary key."""
    n = await next_sensor_index(db_session, MOPEKA)
    db_session.add(LiveLinkDevice(device_id=f"mopeka-t{n}", kind="generic_mqtt"))
    await db_session.commit()

    resp = await _add(client, auth_headers)

    assert resp.json()["device_id"] == f"mopeka-t{n + 1}"


@pytest.mark.asyncio
async def test_a_topic_mapped_by_another_device_is_409_and_creates_nothing(
    client, auth_headers, db_session, no_reload
):
    """One topic, one device: the subscriber ignores a topic two devices map."""
    db_session.add(
        LiveLinkTopicMap(
            device_id="handmade1", topic="test/taken/level", role="telemetry", param_key="HM_LEVEL"
        )
    )
    await db_session.commit()

    resp = await _add(client, auth_headers, topics={"LEVEL_PCT": "test/taken/level"})

    assert resp.status_code == 409
    assert "test/taken/level" in resp.json()["detail"]
    assert "handmade1" in resp.json()["detail"]
    assert await _sensor_count(db_session) == 0
    no_reload.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "topics"),
    [
        pytest.param("Front tank", {"TEMP_C": "test/v/temp"}, id="no-level"),
        pytest.param("Front tank", {"LEVEL_PCT": "  "}, id="blank-level"),
        pytest.param("Front tank", {"LEVEL_PCT": "test/v/+/level"}, id="wildcard-plus"),
        pytest.param("Front tank", {"LEVEL_PCT": "test/v/#"}, id="wildcard-hash"),
        pytest.param(
            "Front tank", {"LEVEL_PCT": "test/v/level", "BOGUS": "test/v/b"}, id="unknown-reading"
        ),
        pytest.param(
            "Front tank", {"LEVEL_PCT": "test/v/same", "TEMP_C": "test/v/same"}, id="same-topic"
        ),
        pytest.param("Front tank", {"LEVEL_PCT": "t/" + "x" * 254}, id="topic-too-long"),
        pytest.param("   ", {"LEVEL_PCT": "test/v/level"}, id="blank-label"),
        pytest.param("x" * 61, {"LEVEL_PCT": "test/v/level"}, id="label-too-long"),
    ],
)
async def test_an_invalid_sensor_is_422_and_creates_nothing(
    client, auth_headers, db_session, no_reload, label, topics
):
    resp = await _add(client, auth_headers, label=label, topics=topics)

    assert resp.status_code == 422
    assert await _sensor_count(db_session) == 0


@pytest.mark.asyncio
async def test_adding_a_sensor_resubscribes(client, auth_headers, no_reload):
    await _add(client, auth_headers)

    no_reload.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_unknown_preset_is_404(client, auth_headers):
    resp = await client.post(
        f"{BASE}/nope/apply",
        json={"label": "x", "topics": {"LEVEL_PCT": "test/nope/level"}},
        headers=auth_headers,
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_non_admins_are_refused(client, non_admin_headers):
    assert (await _add(client, non_admin_headers)).status_code in (401, 403)


@pytest.mark.asyncio
async def test_a_sensor_says_which_preset_made_it(client, auth_headers, no_reload):
    """The drawers group and title a device by it."""
    device_id = (await _add(client, auth_headers)).json()["device_id"]

    resp = await client.get(f"/api/livelink/devices/{device_id}", headers=auth_headers)

    assert resp.json()["preset_key"] == "mopeka"


# ---------------------------------------------------------------------------
# Renaming a sensor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_renaming_a_sensor_renames_its_readings(
    client, auth_headers, db_session, test_vehicle, no_reload
):
    """The Live tab shows two tanks' readings side by side, by these names."""
    device_id = (
        await _add(
            client,
            auth_headers,
            vin=test_vehicle["vin"],
            topics=_topics("rename", "LEVEL_PCT", "TEMP_C"),
        )
    ).json()["device_id"]
    n = MOPEKA.index_of_device(device_id)
    temp = await _parameter(db_session, f"PROPANE_T{n}_TEMP_C")
    temp.display_name = "Bottle temp"  # set by hand: theirs
    await db_session.commit()

    resp = await client.put(
        f"/api/livelink/devices/{device_id}", json={"label": "Rear tank"}, headers=auth_headers
    )

    assert resp.status_code == 200
    assert (await _parameter(db_session, f"PROPANE_T{n}_LEVEL_PCT")).display_name == (
        "Rear tank level"
    )
    assert (await _parameter(db_session, f"PROPANE_T{n}_TEMP_C")).display_name == "Bottle temp"


@pytest.mark.asyncio
async def test_a_change_that_is_not_a_rename_leaves_the_names_alone(
    client, auth_headers, db_session, test_vehicle, no_reload
):
    device_id = (await _add(client, auth_headers)).json()["device_id"]
    n = MOPEKA.index_of_device(device_id)

    resp = await client.put(
        f"/api/livelink/devices/{device_id}", json={"enabled": False}, headers=auth_headers
    )

    assert resp.status_code == 200
    assert (await _parameter(db_session, f"PROPANE_T{n}_LEVEL_PCT")).display_name == (
        "Front tank level"
    )


# ---------------------------------------------------------------------------
# A sensor's keys are its own (E10)
# ---------------------------------------------------------------------------

MAPS = "/api/livelink/topic-maps"


@pytest.mark.asyncio
async def test_another_device_cannot_map_a_sensors_key(client, auth_headers, db_session, no_reload):
    """The key carries the sensor's name ("Front tank level"), so another
    device writing it would file its readings under that name."""
    device_id = (await _add(client, auth_headers)).json()["device_id"]
    n = MOPEKA.index_of_device(device_id)

    resp = await client.post(
        MAPS,
        json={
            "device_id": "handmade1",
            "topic": "test/foreign/level",
            "param_key": f"PROPANE_T{n}_LEVEL_PCT",
        },
        headers=auth_headers,
    )

    assert resp.status_code == 409
    assert device_id in resp.json()["detail"]


@pytest.mark.asyncio
async def test_a_sensor_can_map_another_reading_of_its_own(
    client, auth_headers, db_session, no_reload
):
    """The Topic mappings editor inside the sensor's block."""
    device_id = (await _add(client, auth_headers)).json()["device_id"]
    n = MOPEKA.index_of_device(device_id)

    resp = await client.post(
        MAPS,
        json={
            "device_id": device_id,
            "topic": "test/own/depth",
            "param_key": f"PROPANE_T{n}_DEPTH_MM",
        },
        headers=auth_headers,
    )

    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_a_mapping_cannot_be_repointed_at_a_sensors_key(
    client, auth_headers, db_session, no_reload
):
    device_id = (await _add(client, auth_headers)).json()["device_id"]
    n = MOPEKA.index_of_device(device_id)
    own = await client.post(
        MAPS,
        json={"device_id": "handmade1", "topic": "test/hm/level", "param_key": "HM_LEVEL"},
        headers=auth_headers,
    )

    resp = await client.patch(
        f"{MAPS}/{own.json()['id']}",
        json={"param_key": f"PROPANE_T{n}_LEVEL_PCT"},
        headers=auth_headers,
    )

    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_an_older_mapping_of_a_sensor_key_can_still_be_edited(
    client, auth_headers, db_session, no_reload
):
    """A key mapped before the rule existed (the two-tank preset's `rvgateway`
    on the dev database) is refused only a NEW claim: switching it off must
    still work, or it can never be retired."""
    row = LiveLinkTopicMap(
        device_id="rvgateway",
        topic="test/old/level",
        role="telemetry",
        param_key="PROPANE_T1_LEVEL_PCT",
    )
    db_session.add(row)
    await db_session.commit()

    resp = await client.patch(f"{MAPS}/{row.id}", json={"enabled": False}, headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["enabled"] is False


@pytest.mark.asyncio
async def test_other_keys_stay_shareable(client, auth_headers, db_session, no_reload):
    """Two handmade gateways on two vehicles publishing the same kind of
    reading is a supported setup."""
    for device_id in ("handmade1", "handmade2"):
        resp = await client.post(
            MAPS,
            json={"device_id": device_id, "topic": f"test/{device_id}/t", "param_key": "CABIN_T"},
            headers=auth_headers,
        )
        assert resp.status_code == 201


# ---------------------------------------------------------------------------
# Who may delete a sensor (R6), and a racing apply (B-13)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def owned_by_non_admin(db_session, non_admin_user):
    """A vehicle the non-admin user owns, so their delete passes the owner check."""
    vin = "SENSOROWNERNA0001"
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=non_admin_user["id"],
            nickname="Their trailer",
            vehicle_type="Car",
            year=2015,
            make="Test",
            model="Trailer",
        )
    )
    await db_session.commit()
    yield vin
    await db_session.rollback()
    await db_session.execute(delete(LiveLinkDevice).where(LiveLinkDevice.vin == vin))
    await db_session.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db_session.commit()


@pytest.mark.asyncio
async def test_an_owner_who_is_not_an_admin_cannot_delete_a_preset_sensor(
    client, auth_headers, non_admin_headers, db_session, owned_by_non_admin, no_reload
):
    """Deleting a sensor drops its global topic maps and its readings on every
    vehicle it ever reported to, so it's global LiveLink infra: admin only."""
    added = await _add(client, auth_headers, vin=owned_by_non_admin)
    assert added.status_code == 201, added.text
    device_id = added.json()["device_id"]

    resp = await client.delete(f"/api/livelink/devices/{device_id}", headers=non_admin_headers)

    assert resp.status_code == 403, resp.text
    db_session.expire_all()
    assert await db_session.get(LiveLinkDevice, added.json()["id"]) is not None
    maps = await db_session.execute(
        select(LiveLinkTopicMap.id).where(LiveLinkTopicMap.device_id == device_id)
    )
    assert len(maps.all()) == 1


@pytest.mark.asyncio
async def test_an_admin_can_delete_a_preset_sensor_on_someone_elses_vehicle(
    client, auth_headers, db_session, owned_by_non_admin, no_reload
):
    """The other side of the admin-only rule. Seeded straight in, so the only
    admin check on the way is the one on delete."""
    db_session.add(
        LiveLinkDevice(
            device_id="sensor-admin-delete",
            kind="generic_mqtt",
            preset_key="mopeka",
            vin=owned_by_non_admin,
        )
    )
    await db_session.commit()

    resp = await client.delete("/api/livelink/devices/sensor-admin-delete", headers=auth_headers)

    assert resp.status_code == 204, resp.text


@pytest.mark.asyncio
async def test_an_owner_can_still_delete_a_handmade_device(
    client, non_admin_headers, db_session, owned_by_non_admin, no_reload
):
    """Regression guard: a device no preset made keeps owner delete."""
    db_session.add(
        LiveLinkDevice(device_id="handmade-owned", kind="generic_mqtt", vin=owned_by_non_admin)
    )
    await db_session.commit()

    resp = await client.delete("/api/livelink/devices/handmade-owned", headers=non_admin_headers)

    assert resp.status_code == 204, resp.text


@pytest.mark.asyncio
async def test_an_apply_that_loses_a_race_is_409_and_creates_nothing(
    client, auth_headers, db_session, test_sessionmaker, no_reload
):
    """Two applies read the same free index; the second insert hits the unique
    device id. The rival commits from its own connection between this request's
    index read and its insert, which is exactly the window a concurrent request has."""
    from app.services.livelink_sources.presets import sensors

    real_next = sensors.next_sensor_index

    async def _rival_wins(db, preset):
        index = await real_next(db, preset)
        async with test_sessionmaker() as rival:
            rival.add(
                LiveLinkDevice(
                    device_id=preset.device_id(index),
                    kind=preset.kind,
                    label="Rival",
                    preset_key=preset.name,
                    enabled=True,
                )
            )
            await rival.commit()
        return index

    with patch.object(sensors, "next_sensor_index", new=_rival_wins):
        resp = await _add(client, auth_headers, label="Loser", topics=_topics("race", "LEVEL_PCT"))

    assert resp.status_code == 409, resp.text
    db_session.expire_all()
    labels = await db_session.execute(
        select(LiveLinkDevice.label).where(LiveLinkDevice.preset_key == "mopeka")
    )
    assert list(labels.scalars()) == ["Rival"]
    maps = await db_session.execute(
        select(LiveLinkTopicMap.id).where(LiveLinkTopicMap.topic == "test/race/level_pct")
    )
    assert maps.all() == []
    no_reload.assert_not_awaited()


# ---------------------------------------------------------------------------
# What the tank holds, changed later (2b): PUT /livelink/devices/{device_id}
# ---------------------------------------------------------------------------

DEVICES = "/api/livelink/devices"


async def _sensor(
    client, headers, db_session, contents="propane", vin=None, extra=("SENSOR_BATT_PCT",)
) -> tuple[str, int]:
    """A new sensor holding `contents`, its level and `extra` mapped: (device id, index)."""
    added = await _add(
        client,
        headers,
        vin=vin,
        topics=_topics(f"sensor-{next(_TAGS)}", "LEVEL_PCT", *extra),
        contents=contents,
    )
    assert added.status_code == 201, added.text
    device_id = added.json()["device_id"]
    index = MOPEKA.index_of_device(device_id)
    assert index is not None
    return device_id, index


#: A topic folder per sensor: a topic already mapped anywhere is refused.
_TAGS = itertools.count()


async def _set(db_session, key, **fields: Any) -> None:
    """Write a parameter's columns by hand, as a user's edits or a send would."""
    param = await _parameter(db_session, key)
    assert param is not None, key
    for name, value in fields.items():
        setattr(param, name, value)
    await db_session.commit()


async def _alert(db_session, key) -> tuple[str | None, object]:
    """(alert_state, alert_retry_at) as stored."""
    param = await _parameter(db_session, key)
    assert param is not None, key
    return param.alert_state, param.alert_retry_at


async def _change(client, headers, device_id, body: dict[str, Any]):
    return await client.put(f"{DEVICES}/{device_id}", json=body, headers=headers)


@pytest.mark.asyncio
async def test_a_flip_to_a_holding_tank_resets_the_level_and_its_alert(
    client, auth_headers, db_session, no_reload
):
    """Low lines on a waste tank would warn as it empties. All four of the
    level's lines go to the grey tank's, and the band and hold it was sitting
    on go with the old lines. The battery is not the level and keeps its own."""
    device_id, n = await _sensor(client, auth_headers, db_session)
    level, battery = f"PROPANE_T{n}_LEVEL_PCT", f"PROPANE_T{n}_SENSOR_BATT_PCT"
    await _set(
        db_session,
        level,
        warning_min=30.0,
        critical_min=12.0,
        alert_state="low",
        alert_retry_at=utc_now() + timedelta(minutes=30),
    )
    await _set(db_session, battery, warning_min=15.0)

    resp = await _change(client, auth_headers, device_id, {"tank_contents": "grey_water"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["tank_contents"] == "grey_water"
    assert await _stored_contents(db_session, device_id) == "grey_water"
    assert await _lines(db_session, level) == STARTING_LINES["grey_water"]
    assert await _alert(db_session, level) == (None, None)
    assert await _lines(db_session, battery) == (15.0, None, None, None)


@pytest.mark.asyncio
async def test_a_flip_back_to_a_supply_brings_low_and_critical_back(
    client, auth_headers, db_session, no_reload
):
    device_id, n = await _sensor(client, auth_headers, db_session, contents="black_water")
    level = f"PROPANE_T{n}_LEVEL_PCT"
    await _set(db_session, level, warning_max=60.0, alert_state="critical_high")

    resp = await _change(client, auth_headers, device_id, {"tank_contents": "fresh_water"})

    assert resp.status_code == 200, resp.text
    assert await _lines(db_session, level) == STARTING_LINES["fresh_water"]
    assert await _alert(db_session, level) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "after", "lines", "state"),
    [
        pytest.param("propane", "fresh_water", (30.0, 12.0, None, None), "low", id="supply"),
        pytest.param("grey_water", "black_water", (None, None, 70.0, 85.0), "high", id="holding"),
    ],
)
async def test_a_same_kind_change_keeps_the_users_lines(
    client, auth_headers, db_session, no_reload, before, after, lines, state
):
    """Propane to fresh water still warns as it empties, so the lines someone
    moved stay where they put them, and so does the band they're in."""
    device_id, n = await _sensor(client, auth_headers, db_session, contents=before)
    level = f"PROPANE_T{n}_LEVEL_PCT"
    columns = ("warning_min", "critical_min", "warning_max", "critical_max")
    await _set(db_session, level, **dict(zip(columns, lines, strict=True)), alert_state=state)

    resp = await _change(client, auth_headers, device_id, {"tank_contents": after})

    assert resp.status_code == 200, resp.text
    assert await _stored_contents(db_session, device_id) == after
    assert await _lines(db_session, level) == lines
    assert (await _alert(db_session, level))[0] == state


@pytest.mark.asyncio
async def test_a_legacy_sensor_with_no_contents_flips_as_propane(
    client, auth_headers, db_session, no_reload
):
    """A sensor from before contents (NULL) is propane, so grey water is a flip."""
    device_id, n = await _sensor(client, auth_headers, db_session)
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
        )
    ).scalar_one()
    device.tank_contents = None
    await db_session.commit()

    resp = await _change(client, auth_headers, device_id, {"tank_contents": "grey_water"})

    assert resp.status_code == 200, resp.text
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["grey_water"]


@pytest.mark.asyncio
async def test_a_null_contents_is_422_and_changes_nothing(
    client, auth_headers, db_session, no_reload
):
    """There's no 'nothing' to switch a tank to. Leaving the field out is how
    a request keeps it."""
    device_id, n = await _sensor(client, auth_headers, db_session)

    resp = await _change(client, auth_headers, device_id, {"tank_contents": None, "label": "Gone"})

    assert resp.status_code == 422, resp.text
    assert await _stored_contents(db_session, device_id) == "propane"
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["propane"]
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
        )
    ).scalar_one()
    assert device.label == "Front tank"


@pytest.mark.asyncio
async def test_an_omitted_contents_changes_nothing(client, auth_headers, db_session, no_reload):
    """Regression guard: a rename alone leaves the tank as it was. Paired
    with the flip tests above, which fail on main."""
    device_id, n = await _sensor(client, auth_headers, db_session, contents="grey_water")

    resp = await _change(client, auth_headers, device_id, {"label": "Grey tank"})

    assert resp.status_code == 200, resp.text
    assert await _stored_contents(db_session, device_id) == "grey_water"
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["grey_water"]


@pytest.mark.asyncio
async def test_contents_on_a_device_no_preset_made_is_422(client, auth_headers, db_session):
    db_session.add(LiveLinkDevice(device_id="handmade-contents", kind="generic_mqtt"))
    await db_session.commit()

    resp = await _change(client, auth_headers, "handmade-contents", {"tank_contents": "propane"})

    assert resp.status_code == 422, resp.text
    assert await _stored_contents(db_session, "handmade-contents") is None


@pytest.mark.asyncio
async def test_contents_on_a_preset_without_any_is_422_on_change(
    client, auth_headers, db_session, no_reload, plain_preset
):
    added = await _add(client, auth_headers, preset="plain")
    assert added.status_code == 201, added.text
    device_id = added.json()["device_id"]

    resp = await _change(client, auth_headers, device_id, {"tank_contents": "propane"})

    assert resp.status_code == 422, resp.text
    assert await _stored_contents(db_session, device_id) is None


@pytest.mark.asyncio
async def test_an_owner_who_is_not_an_admin_cannot_change_the_contents(
    client, auth_headers, non_admin_headers, db_session, owned_by_non_admin, no_reload
):
    """The change rewrites the level's lines, which only an admin may edit
    (R1-H3). Nothing else in the request lands either."""
    device_id, n = await _sensor(client, auth_headers, db_session, vin=owned_by_non_admin)

    resp = await _change(
        client, non_admin_headers, device_id, {"tank_contents": "grey_water", "label": "Mine"}
    )

    assert resp.status_code == 403, resp.text
    assert await _stored_contents(db_session, device_id) == "propane"
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["propane"]
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
        )
    ).scalar_one()
    assert device.label == "Front tank"


@pytest.mark.asyncio
async def test_an_owner_who_is_not_an_admin_can_still_rename_their_sensor(
    client, auth_headers, non_admin_headers, db_session, owned_by_non_admin, no_reload
):
    """Regression guard: every other field keeps its owner rules. Paired with
    the 403 above, which fails on main."""
    device_id, n = await _sensor(client, auth_headers, db_session, vin=owned_by_non_admin)

    resp = await _change(client, non_admin_headers, device_id, {"label": "Rear tank"})

    assert resp.status_code == 200, resp.text
    assert (await _parameter(db_session, f"PROPANE_T{n}_LEVEL_PCT")).display_name == (
        "Rear tank level"
    )


@pytest.mark.asyncio
async def test_a_flip_that_fails_the_odometer_check_changes_nothing(
    client, auth_headers, db_session, no_reload
):
    """The flip is staged after the checks that 409, so a 409 leaves neither
    the device nor its level changed (R1-F2)."""
    device_id, n = await _sensor(client, auth_headers, db_session)

    with patch.object(
        LiveLinkService, "device_has_odometer_history", new=AsyncMock(return_value=True)
    ):
        resp = await _change(
            client, auth_headers, device_id, {"tank_contents": "grey_water", "odometer_unit": "mi"}
        )

    assert resp.status_code == 409, resp.text
    assert await _stored_contents(db_session, device_id) == "propane"
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["propane"]


@pytest.mark.asyncio
async def test_a_flip_whose_commit_fails_changes_nothing(
    client, auth_headers, db_session, no_reload
):
    """The contents and the reset land in the one commit, or neither does: a
    reset committed on its own would leave grey lines on a propane tank."""
    device_id, n = await _sensor(client, auth_headers, db_session)
    level = f"PROPANE_T{n}_LEVEL_PCT"
    await _set(db_session, level, alert_state="low")

    async def _fails() -> None:
        raise RuntimeError("disk full")

    with (
        patch.object(db_session, "commit", new=_fails),
        pytest.raises(RuntimeError, match="disk full"),
    ):
        await _change(client, auth_headers, device_id, {"tank_contents": "grey_water"})

    assert await _stored_contents(db_session, device_id) == "propane"
    assert await _lines(db_session, level) == STARTING_LINES["propane"]
    assert (await _alert(db_session, level))[0] == "low"


@pytest.mark.asyncio
async def test_a_failure_after_the_flip_is_staged_changes_nothing(
    client, auth_headers, db_session, no_reload
):
    """The reset is staged, not committed: anything that fails before the one
    commit takes it back with the rest. A reset that committed on its own
    would outlive the failed request."""
    device_id, n = await _sensor(client, auth_headers, db_session)

    with (
        patch("app.services.livelink_service.utc_now", side_effect=RuntimeError("clock")),
        pytest.raises(RuntimeError, match="clock"),
    ):
        await _change(client, auth_headers, device_id, {"tank_contents": "grey_water"})

    assert await _stored_contents(db_session, device_id) == "propane"
    assert await _lines(db_session, f"PROPANE_T{n}_LEVEL_PCT") == STARTING_LINES["propane"]


@pytest.mark.asyncio
async def test_the_device_says_what_its_tank_holds(client, auth_headers, db_session, no_reload):
    """The settings select starts on it. A sensor from before contents reads
    as propane, and so does a value this build doesn't know (read leniently,
    not a 500). A device no preset made holds no tank."""
    device_id, _n = await _sensor(client, auth_headers, db_session, contents="black_water")
    legacy_id, _m = await _sensor(client, auth_headers, db_session)
    odd_id, _o = await _sensor(client, auth_headers, db_session)
    for target, stored in ((legacy_id, None), (odd_id, "diesel")):
        device = (
            await db_session.execute(
                select(LiveLinkDevice).where(LiveLinkDevice.device_id == target)
            )
        ).scalar_one()
        device.tank_contents = stored
    db_session.add(LiveLinkDevice(device_id="handmade-holds", kind="generic_mqtt"))
    await db_session.commit()

    read = {}
    for target in (device_id, legacy_id, odd_id, "handmade-holds"):
        resp = await client.get(f"{DEVICES}/{target}", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        read[target] = resp.json()["tank_contents"]
    listed = await client.get(DEVICES, headers=auth_headers)

    assert read == {
        device_id: "black_water",
        legacy_id: "propane",
        odd_id: "propane",
        "handmade-holds": None,
    }
    assert listed.status_code == 200, listed.text
    in_list = {d["device_id"]: d["tank_contents"] for d in listed.json()["devices"]}
    assert {k: in_list[k] for k in read} == read


# ---------------------------------------------------------------------------
# The level's lines follow the kind (R1-H4): PUT /livelink/parameters/{key}
# ---------------------------------------------------------------------------

PARAMS = "/api/livelink/parameters"


async def _put_lines(client, headers, key, body: dict[str, Any]):
    return await client.put(f"{PARAMS}/{key}", json=body, headers=headers)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"warning_min": 30}, id="low"),
        pytest.param({"critical_min": 5}, id="critical"),
        pytest.param({"warning_max": 70, "warning_min": 20}, id="low-beside-high"),
    ],
)
async def test_a_holding_tank_refuses_a_low_side_line(
    client, auth_headers, db_session, no_reload, body
):
    """A low line saved from a form loaded before the flip would warn as the
    waste tank empties."""
    device_id, n = await _sensor(client, auth_headers, db_session)
    flipped = await _change(client, auth_headers, device_id, {"tank_contents": "grey_water"})
    assert flipped.status_code == 200, flipped.text
    level = f"PROPANE_T{n}_LEVEL_PCT"

    resp = await _put_lines(client, auth_headers, level, body)

    assert resp.status_code == 422, resp.text
    assert await _lines(db_session, level) == STARTING_LINES["grey_water"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"warning_max": 80}, id="high"),
        pytest.param({"critical_max": 95}, id="critical-high"),
    ],
)
async def test_a_supply_refuses_a_high_side_line(client, auth_headers, db_session, no_reload, body):
    device_id, n = await _sensor(client, auth_headers, db_session, contents="grey_water")
    flipped = await _change(client, auth_headers, device_id, {"tank_contents": "propane"})
    assert flipped.status_code == 200, flipped.text
    level = f"PROPANE_T{n}_LEVEL_PCT"

    resp = await _put_lines(client, auth_headers, level, body)

    assert resp.status_code == 422, resp.text
    assert await _lines(db_session, level) == STARTING_LINES["propane"]


@pytest.mark.asyncio
async def test_a_legacy_sensor_is_held_to_a_supplys_lines(
    client, auth_headers, db_session, no_reload
):
    """NULL contents reads as propane here too."""
    device_id, n = await _sensor(client, auth_headers, db_session)
    device = (
        await db_session.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
        )
    ).scalar_one()
    device.tank_contents = None
    await db_session.commit()

    resp = await _put_lines(client, auth_headers, f"PROPANE_T{n}_LEVEL_PCT", {"warning_max": 80})

    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_each_kind_takes_its_own_lines(client, auth_headers, db_session, no_reload):
    """The other side of the refusals: a holding tank's high pair and a
    supply's low pair save."""
    grey_id, g = await _sensor(client, auth_headers, db_session, contents="grey_water")
    propane_id, p = await _sensor(client, auth_headers, db_session)

    grey = await _put_lines(
        client, auth_headers, f"PROPANE_T{g}_LEVEL_PCT", {"warning_max": 70, "critical_max": 85}
    )
    propane = await _put_lines(
        client, auth_headers, f"PROPANE_T{p}_LEVEL_PCT", {"warning_min": 30, "critical_min": 12}
    )

    assert (grey.status_code, propane.status_code) == (200, 200), (grey.text, propane.text)
    assert await _lines(db_session, f"PROPANE_T{g}_LEVEL_PCT") == (None, None, 70.0, 85.0)
    assert await _lines(db_session, f"PROPANE_T{p}_LEVEL_PCT") == (30.0, 12.0, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("contents", "seed"),
    [
        pytest.param("grey_water", {"warning_min": 30.0, "critical_min": 12.0}, id="holding"),
        pytest.param("propane", {"warning_max": 70.0, "critical_max": 85.0}, id="supply"),
    ],
)
async def test_clearing_a_line_off_the_kind_is_allowed(
    client, auth_headers, db_session, no_reload, contents, seed
):
    """Regression guard: a null only switches a line off, and that is always
    allowed, so a pair a sensor kept from before (a backup, a hand edit) can
    still be cleared. Paired with the refusals above, which fail on main."""
    _device_id, n = await _sensor(client, auth_headers, db_session, contents=contents)
    key = f"PROPANE_T{n}_LEVEL_PCT"
    await _set(db_session, key, **seed)

    resp = await _put_lines(client, auth_headers, key, dict.fromkeys(seed))

    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    param = await _parameter(db_session, key)
    assert param is not None
    assert {name: getattr(param, name) for name in seed} == dict.fromkeys(seed)


@pytest.mark.asyncio
async def test_depth_and_battery_are_not_held_to_the_kind(
    client, auth_headers, db_session, no_reload
):
    """Regression guard: only the level's lines follow the contents. DEPTH_MM
    shares its param_class and is still not the fill. Paired with the
    refusals above, which fail on main."""
    device_id, n = await _sensor(
        client, auth_headers, db_session, extra=("SENSOR_BATT_PCT", "DEPTH_MM")
    )
    flipped = await _change(client, auth_headers, device_id, {"tank_contents": "grey_water"})
    assert flipped.status_code == 200, flipped.text

    battery = await _put_lines(
        client, auth_headers, f"PROPANE_T{n}_SENSOR_BATT_PCT", {"warning_min": 15}
    )
    depth = await _put_lines(
        client, auth_headers, f"PROPANE_T{n}_DEPTH_MM", {"warning_min": 40, "warning_max": 300}
    )

    assert (battery.status_code, depth.status_code) == (200, 200), (battery.text, depth.text)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handmade", [pytest.param(False, id="device-gone"), pytest.param(True, id="handmade-device")]
)
async def test_a_level_key_no_sensor_owns_is_an_ordinary_parameter(
    client, auth_headers, db_session, handmade
):
    """Regression guard (Fable F-9): with no preset sensor behind the key
    there's no contents to hold it to, so either side saves. Paired with the
    refusals above, which fail on main."""
    n = await next_sensor_index(db_session, MOPEKA)
    key = f"PROPANE_T{n}_LEVEL_PCT"
    db_session.add(LiveLinkParameter(param_key=key, unit="%", param_class="propane"))
    if handmade:
        db_session.add(LiveLinkDevice(device_id=f"mopeka-t{n}", kind="generic_mqtt"))
    await db_session.commit()

    high = await _put_lines(client, auth_headers, key, {"warning_max": 80})
    low = await _put_lines(client, auth_headers, key, {"warning_min": 20})

    assert (high.status_code, low.status_code) == (200, 200), (high.text, low.text)
