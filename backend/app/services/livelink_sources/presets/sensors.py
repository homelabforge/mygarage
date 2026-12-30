"""Creating, renaming and guarding a preset-made sensor.

Each sensor made from a preset is its own `generic_mqtt` device with one topic
map per reading its owner chose.

Two facts shape everything here:

- Parameter metadata is global per `param_key` (`livelink_parameters` has no
  device or VIN column), and `vehicle_telemetry_latest` is UNIQUE(vin,
  param_key). So each sensor's keys must be unique across ALL sensors, not just
  those on one vehicle: `{key_prefix}_T{n}_{suffix}`, with `n` never used
  before.
- One topic, one device: `generic_mqtt` ignores a topic mapped to more than one
  device, with an ERROR log. So a topic already mapped anywhere is refused up
  front instead of becoming a mapping the subscriber silently drops.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.livelink_vocab import TankContents
from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_parameter import DISPLAY_NAME_MAX_LENGTH, LiveLinkParameter
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.models.vehicle_telemetry import (
    TelemetryDailySummary,
    VehicleTelemetry,
    VehicleTelemetryLatest,
)
from app.schemas.telemetry import LiveSensor, LiveSensorReading
from app.services.livelink_alerts import clear_hold
from app.services.livelink_integrations import device_is_online
from app.services.livelink_sources.presets import PRESETS, Preset, PresetReading
from app.services.livelink_sources.presets.contents import (
    CONTENTS,
    ReadingLines,
    checked_contents,
    effective_contents,
    reading_lines,
)
from app.services.telemetry_service import TelemetryService

#: A long sensor name plus "rejected readings" can pass the column's width, and
#: PostgreSQL refuses where SQLite stores.
_DISPLAY_NAME_MAX = DISPLAY_NAME_MAX_LENGTH


def reading_display_name(label: str, reading: PresetReading) -> str:
    """What the Live tab calls one of a sensor's readings: "Front tank level"."""
    return f"{label} {reading.name}"[:_DISPLAY_NAME_MAX]


async def next_sensor_index(db: AsyncSession, preset: Preset) -> int:
    """One more than the highest sensor index ever used. Never reuses one.

    Held means a parameter row or a device id carries the index. Parameters
    are the durable record: every mapped key has one (the mapping routes
    register it, migration 113 backfilled older maps) and they outlive a
    removed mapping. So a new sensor never lands in the gap an older, deleted
    one left.

    Deleting the NEWEST sensor does free its index, and that is safe:
    `delete_sensor_readings` takes its parameters and every reading with it,
    so there is no history left for the next sensor to merge into (charts are
    queried by VIN and key).
    """
    held: set[int] = set()

    keys = await db.execute(
        select(LiveLinkParameter.param_key).where(
            LiveLinkParameter.param_key.startswith(f"{preset.key_prefix}_T", autoescape=True)
        )
    )
    for (key,) in keys.all():
        index = preset.index_of_key(key)
        if index is not None:
            held.add(index)

    ids = await db.execute(
        select(LiveLinkDevice.device_id).where(
            LiveLinkDevice.device_id.startswith(preset.device_prefix, autoescape=True)
        )
    )
    for (device_id,) in ids.all():
        index = preset.index_of_device(device_id)
        if index is not None:
            held.add(index)

    return max(held, default=0) + 1


async def delete_sensor_readings(db: AsyncSession, device: LiveLinkDevice) -> None:
    """Delete what a preset sensor recorded: its parameters, and every reading
    under them on every vehicle it has reported to.

    A sensor's keys are its own (`reject_foreign_preset_key`), and once its
    device is gone nothing can show them in context. Left behind they were
    loose tiles on the Live tab and a second "Front tank level" in Charts until
    the staleness rule in `get_latest_values` dropped them, and unreachable
    after that.

    Every key of the sensor's index, mapped or not: a reading whose mapping was
    removed earlier is still the sensor's. A key mapped by hand on it (say
    `CABIN_TEMP`) may be shared with another device and stays. A device no
    preset made keeps everything: its keys are not its own.

    Does not commit.
    """
    preset = PRESETS.get(device.preset_key or "")
    index = preset.index_of_device(device.device_id) if preset else None
    if preset is None or index is None:
        return

    # Parameters, because every stored reading's key has one (ingest
    # auto-registers it) and they outlive a removed mapping. The prefix only
    # narrows the fetch: SQLite's LIKE ignores case, so the exact index check
    # (a case-sensitive match that also keeps t1 off t10's keys) decides.
    candidates = await db.execute(
        select(LiveLinkParameter.param_key).where(
            LiveLinkParameter.param_key.startswith(
                f"{preset.key_prefix}_T{index}_", autoescape=True
            )
        )
    )
    # Exact keys, so each delete below is an indexed IN on a table that holds
    # every vehicle's history, not a LIKE scan of it.
    keys = [key for key in candidates.scalars() if preset.index_of_key(key) == index]
    if not keys:
        return

    await db.execute(
        delete(VehicleTelemetryLatest).where(VehicleTelemetryLatest.param_key.in_(keys))
    )
    await db.execute(delete(VehicleTelemetry).where(VehicleTelemetry.param_key.in_(keys)))
    await db.execute(delete(TelemetryDailySummary).where(TelemetryDailySummary.param_key.in_(keys)))
    await db.execute(delete(LiveLinkParameter).where(LiveLinkParameter.param_key.in_(keys)))


def reject_foreign_preset_key(param_key: str | None, device_id: str) -> None:
    """A preset sensor's keys belong to that sensor's device alone.

    Only a key a preset makes (`split_key`): two handmade gateways on two
    vehicles may both map, say, `CABIN_TEMP`, and the readings endpoint is
    built for that. A preset key carries one sensor's display name ("Front
    tank level"), so another device writing it would put its readings under
    that name.

    Raises 409.
    """
    if not param_key:
        return
    for preset in PRESETS.values():
        index = preset.index_of_key(param_key)
        if index is not None and device_id != preset.device_id(index):
            raise HTTPException(
                status_code=409,
                detail=f"{param_key} belongs to {preset.title} sensor {preset.device_id(index)}",
            )


async def create_sensor(
    db: AsyncSession,
    preset: Preset,
    label: str,
    vin: str | None,
    topics: dict[str, str],
    contents: TankContents | None,
) -> LiveLinkDevice:
    """Create one sensor device and a topic map per chosen reading.

    Does not commit. `topics` is keyed by reading suffix and the caller has
    already checked it against the preset (required readings present, known
    suffixes, exact and distinct topics), as it has `contents`
    (`checked_contents`, so None only for a preset with no contents).

    Raises 409 when a topic is already mapped by any device.
    """
    taken = (
        await db.execute(
            select(LiveLinkTopicMap.topic, LiveLinkTopicMap.device_id).where(
                LiveLinkTopicMap.topic.in_(list(topics.values()))
            )
        )
    ).first()
    if taken is not None:
        topic, owner = taken
        raise HTTPException(
            status_code=409,
            detail=f"Topic {topic} is already mapped by device {owner}",
        )

    # Device ids count as held, so this id cannot already exist.
    index = await next_sensor_index(db, preset)
    device = LiveLinkDevice(
        device_id=preset.device_id(index),
        kind=preset.kind,
        label=label,
        preset_key=preset.name,
        vin=vin,
        enabled=True,
        tank_contents=contents,
    )
    db.add(device)

    telemetry = TelemetryService(db)
    # In the preset's order: the readings list shows a device's keys in the
    # order they were mapped, so level comes first.
    for reading in preset.readings:
        topic = topics.get(reading.suffix)
        if not topic:
            continue
        key = preset.key(index, reading.suffix)
        db.add(
            LiveLinkTopicMap(
                device_id=device.device_id,
                topic=topic,
                role="telemetry",
                param_key=key,
                unit=reading.unit,
                param_class=reading.param_class,
            )
        )
        param = await telemetry.get_or_create_parameter(
            key, unit=reading.unit, param_class=reading.param_class
        )
        # REQUIRED, not tuning: the gateway republishes every few seconds
        # and the storage path stamps server time, so without an interval
        # a sensor writes a row per message.
        param.storage_interval_seconds = preset.storage_interval_seconds
        param.display_name = reading_display_name(label, reading)
        for column, line in reading_lines(preset, reading, contents).columns().items():
            setattr(param, column, line)
    return device


async def stage_contents_change(
    db: AsyncSession, preset: Preset | None, device: LiveLinkDevice, new: TankContents
) -> None:
    """Set what a sensor's tank holds.

    From a supply to a holding tank or back, the level's four lines go to the
    new contents' starting ones, and its band and retry hold are cleared
    (`clear_hold`). Propane to fresh water, or grey to black, keeps the lines
    someone set.

    The write only lands on the contents this request loaded (NULL for a
    sensor from before contents), so a change another request committed since
    is a 409, not a kind comparison against contents that are gone: two flips
    from propane, grey water first, would leave fresh water on grey's lines.

    Does not commit: the caller's one commit takes the device and the reset
    together. Raises 422 for contents the device's preset doesn't offer
    (`checked_contents`). The caller checks the admin rule.
    """
    checked_contents(preset, new)
    old = effective_contents(device)
    written = await db.execute(
        update(LiveLinkDevice)
        .where(
            LiveLinkDevice.id == device.id,
            LiveLinkDevice.tank_contents.is_not_distinct_from(device.tank_contents),
        )
        .values(tank_contents=new)
    )
    if not cast(CursorResult[Any], written).rowcount:
        raise HTTPException(
            status_code=409,
            detail="Someone else changed what this tank holds. Reload and try again.",
        )
    # A device no preset made never gets here: checked_contents refused it.
    if preset is None or (old is not None and CONTENTS[old].kind == CONTENTS[new].kind):
        return

    index = preset.index_of_device(device.device_id)
    fill = preset.fill_reading
    if index is not None and fill is not None:
        await clear_hold(
            db,
            LiveLinkParameter.param_key == preset.key(index, fill.suffix),
            lines=reading_lines(preset, fill, new).columns(),
            clear_band=True,
        )


async def fill_key_lines(db: AsyncSession, param_key: str) -> ReadingLines | None:
    """The lines a preset sensor's level takes under its tank's contents.

    None for anything else, which is an ordinary parameter: a key no preset
    makes, a reading that isn't the fill, a sensor whose device row is gone
    or wasn't made by the preset, or a preset with no contents (Fable F-9).

    Reads the device fresh, not from the session: `PUT /parameters` asks
    again after its write, to catch a flip that committed since it first asked.
    """
    for preset in PRESETS.values():
        parts = preset.split_key(param_key)
        # A preset with no fill has no suffix to match.
        if parts is None or parts[1] != preset.fill_suffix:
            continue
        fill = preset.fill_reading
        device = (
            await db.execute(
                select(LiveLinkDevice)
                .where(LiveLinkDevice.device_id == preset.device_id(parts[0]))
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if fill is None or device is None or device.preset_key != preset.name:
            return None
        contents = effective_contents(device)
        return reading_lines(preset, fill, contents) if contents else None
    return None


async def rename_sensor_parameters(
    db: AsyncSession, preset: Preset, device: LiveLinkDevice, old_label: str
) -> None:
    """Carry a sensor's rename into its readings' display names.

    Only names that still read "{old label} {reading}": one someone changed by
    hand is theirs. Does not commit.
    """
    if not device.label:
        return
    by_suffix = {reading.suffix: reading for reading in preset.readings}
    rows = await db.execute(
        select(LiveLinkParameter, LiveLinkTopicMap.param_key)
        .join(LiveLinkTopicMap, LiveLinkTopicMap.param_key == LiveLinkParameter.param_key)
        .where(
            LiveLinkTopicMap.device_id == device.device_id,
            LiveLinkTopicMap.role == "telemetry",
        )
    )
    for param, key in rows.all():
        parts = preset.split_key(key or "")
        reading = by_suffix.get(parts[1]) if parts else None
        if reading and param.display_name == reading_display_name(old_label, reading):
            param.display_name = reading_display_name(device.label, reading)


def reading_of(param_key: str, preset: Preset | None) -> PresetReading | None:
    """The preset reading one of a sensor's mapped keys is. None for a key
    mapped by hand, or a device no preset made: those show as a plain value."""
    return preset.reading_of_key(param_key) if preset else None


async def live_sensors(
    db: AsyncSession,
    devices: list[LiveLinkDevice],
    offline_timeout_minutes: int,
    now: datetime,
) -> list[LiveSensor]:
    """The Live tab's cards: one per preset sensor among `devices`.

    In the order the sensors were added (`mopeka-t1` before `t2`, `t10`
    after), and each sensor's readings in its preset's order, level first.
    Which keys are a sensor's comes from its own topic maps, so a key mapped by
    hand on the sensor is on its card too, after the preset's readings.
    """
    sensors = [d for d in devices if d.preset_key in PRESETS]
    if not sensors:
        return []

    rows = await db.execute(
        select(LiveLinkTopicMap.device_id, LiveLinkTopicMap.param_key)
        .where(
            LiveLinkTopicMap.device_id.in_([d.device_id for d in sensors]),
            LiveLinkTopicMap.role == "telemetry",
            LiveLinkTopicMap.param_key.is_not(None),
        )
        .order_by(LiveLinkTopicMap.id)
    )
    keys_by_device: dict[str, list[str]] = {}
    for device_id, key in rows.all():
        keys = keys_by_device.setdefault(device_id, [])
        # The query skips null keys; the first test only narrows the type.
        if key is not None and key not in keys:
            keys.append(key)

    def added(device: LiveLinkDevice) -> tuple[str, bool, int, str]:
        index = PRESETS[device.preset_key or ""].index_of_device(device.device_id)
        return (device.preset_key or "", index is None, index or 0, device.device_id)

    cards: list[LiveSensor] = []
    for device in sorted(sensors, key=added):
        preset = PRESETS[device.preset_key or ""]
        rank = {reading.suffix: n for n, reading in enumerate(preset.readings)}
        # Each key's reading suffix, worked out once. None for a key mapped by hand.
        suffix_of = {
            key: preset.suffix_of_key(key) for key in keys_by_device.get(device.device_id, [])
        }
        # Stable: keys the preset does not know keep their mapping order.
        keys = sorted(
            suffix_of,
            key=lambda key, rank=rank, suffix_of=suffix_of: rank.get(
                suffix_of[key] or "", len(rank)
            ),
        )
        # The first of the keys with each suffix. A hand-mapped key has none,
        # so a preset with no fill or stale reading matches nothing.
        first: dict[str, str] = {}
        for key in keys:
            suffix = suffix_of[key]
            if suffix is not None:
                first.setdefault(suffix, key)
        cards.append(
            LiveSensor(
                device_id=device.device_id,
                label=device.label or device.device_id,
                preset_key=preset.name,
                online=device_is_online(device, offline_timeout_minutes, now),
                last_seen=device.last_seen,
                fill_key=first.get(preset.fill_suffix) if preset.fill_suffix else None,
                stale_key=first.get(preset.stale_suffix) if preset.stale_suffix else None,
                tank_contents=effective_contents(device),
                readings=[_live_reading(key, preset.reading(suffix_of[key] or "")) for key in keys],
            )
        )
    return cards


def _live_reading(param_key: str, reading: PresetReading | None) -> LiveSensorReading:
    if reading is None:
        return LiveSensorReading(param_key=param_key)
    return LiveSensorReading(
        param_key=param_key, format=reading.format, max_value=reading.max_value
    )
