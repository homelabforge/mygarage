"""What a preset is: one kind of sensor, and the readings it publishes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.services.livelink_sources.presets.contents import TankContents

#: How the Live tab and the settings drawer show a reading's value.
#: `value` goes through the unit adapter; `boolean` reads Yes or No; `count` is
#: a whole number; `of_max` is "3 of 3" against `PresetReading.max_value`.
ReadingFormat = Literal["value", "boolean", "count", "of_max"]

#: An alert line Settings can offer on a reading: `low` is `warning_min`,
#: `critical` is `critical_min` below it, `high` is `warning_max`, and
#: `critical_high` is `critical_max` above it.
AlertLine = Literal["low", "critical", "high", "critical_high"]


@dataclass(frozen=True)
class PresetReading:
    """One reading a preset's sensor publishes."""

    #: Sensor n's key for this reading is f"{key_prefix}_T{n}_{suffix}".
    suffix: str
    #: Lowercase, shown after the sensor's name: "Front tank level".
    name: str
    unit: str | None
    param_class: str
    #: The last topic segment in the reference layout: the suggestion when the
    #: broker has published nothing to learn from.
    default_topic: str
    #: Lowercase substrings that identify this reading's topic in any layout.
    keywords: tuple[str, ...]
    required: bool = False
    format: ReadingFormat = "value"
    #: The top of the scale for an `of_max` reading.
    max_value: int | None = None
    #: The alert lines a new sensor starts with, which its owner can move or
    #: switch off in Settings: below `low` warns, below `critical` is urgent.
    #: None means the reading offers no such line. Not the fill's when its
    #: preset has contents: those come from the contents
    #: (`contents.reading_lines`, which every reader goes through).
    low: float | None = None
    critical: float | None = None


@dataclass(frozen=True)
class Preset:
    """One sensor template."""

    name: str
    title: str
    description: str
    kind: str
    key_prefix: str
    device_prefix: str
    readings: tuple[PresetReading, ...]
    storage_interval_seconds: int
    #: The reading the Live tab draws as the tank's fill, if the preset has one.
    fill_suffix: str | None = None
    #: What a sensor's tank may hold, if it says (`contents.py`). None for a
    #: preset whose sensors have no such setting.
    contents: tuple[TankContents, ...] | None = None
    #: What a new sensor holds, and what a NULL reads as. Set with `contents`.
    default_contents: TankContents | None = None
    #: The reading whose newer non-zero value says the fill hasn't been
    #: measured since, if the preset has one.
    stale_suffix: str | None = None

    def __post_init__(self) -> None:
        """Contents and their default come together, the default among them."""
        if (self.contents is None) != (self.default_contents is None):
            raise ValueError(f"{self.name}: contents and default_contents are set together")
        if self.contents is not None and self.default_contents not in self.contents:
            raise ValueError(f"{self.name}: default_contents isn't one of its contents")

    def key(self, index: int, suffix: str) -> str:
        """Sensor `index`'s parameter key for one reading."""
        return f"{self.key_prefix}_T{index}_{suffix}"

    def device_id(self, index: int) -> str:
        """Sensor `index`'s device id."""
        return f"{self.device_prefix}{index}"

    def split_key(self, param_key: str) -> tuple[int, str] | None:
        """(sensor index, reading suffix) for a key of this preset's shape."""
        match = re.match(rf"^{re.escape(self.key_prefix)}_T(\d+)_(.+)$", param_key)
        return (int(match.group(1)), match.group(2)) if match else None

    def index_of_key(self, param_key: str) -> int | None:
        """The sensor index a key of this preset's shape carries, else None."""
        parts = self.split_key(param_key)
        return parts[0] if parts else None

    def index_of_device(self, device_id: str) -> int | None:
        """The sensor index a device id of this preset's shape carries, else None."""
        match = re.match(rf"^{re.escape(self.device_prefix)}(\d+)$", device_id)
        return int(match.group(1)) if match else None

    def reading(self, suffix: str) -> PresetReading | None:
        """The reading with this suffix, if the preset has one."""
        return next((r for r in self.readings if r.suffix == suffix), None)

    def reading_of_key(self, param_key: str) -> PresetReading | None:
        """The reading a key of this preset's shape is, if the preset has it."""
        parts = self.split_key(param_key)
        return self.reading(parts[1]) if parts else None
