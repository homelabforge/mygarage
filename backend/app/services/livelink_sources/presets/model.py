"""What a preset is: one kind of sensor, and the readings it publishes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

from app.constants.livelink_vocab import TankContents

#: How the Live tab and the settings drawer show a reading's value.
#: `value` goes through the unit adapter; `boolean` reads Yes or No; `count` is
#: a whole number; `of_max` is "3 of 3" against `PresetReading.max_value`.
ReadingFormat = Literal["value", "boolean", "count", "of_max"]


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
    #: What a sensor's tank may hold (`contents.py`), its default first. Empty
    #: for a preset whose sensors have no such setting.
    contents: tuple[TankContents, ...] = ()
    #: The reading whose newer non-zero value says the fill hasn't been
    #: measured since, if the preset has one.
    stale_suffix: str | None = None

    @property
    def default_contents(self) -> TankContents | None:
        """What a new sensor holds, and what a NULL reads as: the first contents."""
        return self.contents[0] if self.contents else None

    @property
    def fill_reading(self) -> PresetReading | None:
        """The reading the Live tab draws as the tank's fill, if the preset has one."""
        return self.reading(self.fill_suffix) if self.fill_suffix else None

    @cached_property
    def _key_pattern(self) -> re.Pattern[str]:
        # Built once per preset: every reading of every sensor goes through it.
        return re.compile(rf"^{re.escape(self.key_prefix)}_T(\d+)_(.+)$")

    def key(self, index: int, suffix: str) -> str:
        """Sensor `index`'s parameter key for one reading."""
        return f"{self.key_prefix}_T{index}_{suffix}"

    def device_id(self, index: int) -> str:
        """Sensor `index`'s device id."""
        return f"{self.device_prefix}{index}"

    def split_key(self, param_key: str) -> tuple[int, str] | None:
        """(sensor index, reading suffix) for a key this preset makes, else None.

        Only the exact key `key()` gives back: `PROPANE_T01_LEVEL_PCT` would
        read as sensor 1's level, but no sensor is made with it, so the reset
        on a contents change would miss it while the Live tab and the line
        check took it for the level.
        """
        match = self._key_pattern.match(param_key)
        if match is None:
            return None
        index, suffix = int(match.group(1)), match.group(2)
        return (index, suffix) if self.key(index, suffix) == param_key else None

    def index_of_key(self, param_key: str) -> int | None:
        """The sensor index of a key this preset makes (`split_key`), else None."""
        parts = self.split_key(param_key)
        return parts[0] if parts else None

    def suffix_of_key(self, param_key: str) -> str | None:
        """The reading suffix of a key this preset makes (`split_key`), else None."""
        parts = self.split_key(param_key)
        return parts[1] if parts else None

    def index_of_device(self, device_id: str) -> int | None:
        """The sensor index of a device id this preset makes, else None.

        Exact, like `split_key`: `mopeka-t01` would otherwise reset sensor 1's level.
        """
        match = re.match(rf"^{re.escape(self.device_prefix)}(\d+)$", device_id)
        if match is None:
            return None
        index = int(match.group(1))
        return index if self.device_id(index) == device_id else None

    def reading(self, suffix: str) -> PresetReading | None:
        """The reading with this suffix, if the preset has one."""
        return next((r for r in self.readings if r.suffix == suffix), None)

    def reading_of_key(self, param_key: str) -> PresetReading | None:
        """The reading a key this preset makes is (`split_key`), if the preset has it."""
        suffix = self.suffix_of_key(param_key)
        return self.reading(suffix) if suffix else None
