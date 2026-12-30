"""What a tank sensor's tank holds, and the level lines that follow from it.

A Mopeka reads a propane bottle and a waste tank the same way; only what's in
the tank differs, so it's a setting on the sensor rather than another preset.
A supply (propane, fresh water) warns as it empties: Low, then Critical below
it. A holding tank (grey, black water) warns as it fills: High, then Critical
above it, and has no low lines.

Only the fill reading's lines (`Preset.fill_suffix`) depend on the contents,
and they come from here alone. Every other reading keeps the static lines its
`PresetReading` carries, like the battery's Low 20.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException

from app.constants.livelink_vocab import LINE_COLUMN, AlertLine, TankContents
from app.services.livelink_sources.presets import PRESETS
from app.utils.lenient_vocab import warn_once
from app.utils.logging_utils import sanitize_for_log

if TYPE_CHECKING:
    from app.models.livelink_device import LiveLinkDevice
    from app.services.livelink_sources.presets.model import Preset, PresetReading

#: A supply warns as it empties, a holding tank as it fills.
ContentsKind = Literal["supply", "holding"]


@dataclass(frozen=True)
class ReadingLines:
    """A reading's starting alert lines, and the lines Settings offers for it."""

    #: In the order Settings shows them.
    alert_lines: tuple[AlertLine, ...]
    warning_min: float | None = None
    critical_min: float | None = None
    warning_max: float | None = None
    critical_max: float | None = None

    def offered_columns(self) -> tuple[str, ...]:
        """The parameter columns these alert lines are stored in, in the same order."""
        return tuple(LINE_COLUMN[line] for line in self.alert_lines)

    def columns(self) -> dict[str, float | None]:
        """All four line columns and their values, for a row write."""
        return {column: getattr(self, column) for column in LINE_COLUMN.values()}


@dataclass(frozen=True)
class ContentsSpec:
    """One contents value: its kind, and the fill reading's lines under it."""

    kind: ContentsKind
    #: Where a new sensor's level lines start, and the ones Settings offers:
    #: Low and Critical below it for a supply, High and Critical above it for
    #: a holding tank.
    lines: ReadingLines


_SUPPLY = ContentsSpec(
    "supply", ReadingLines(("low", "critical"), warning_min=25.0, critical_min=10.0)
)
_HOLDING = ContentsSpec(
    "holding", ReadingLines(("high", "critical_high"), warning_max=75.0, critical_max=90.0)
)

CONTENTS: dict[TankContents, ContentsSpec] = {
    "propane": _SUPPLY,
    "fresh_water": _SUPPLY,
    "grey_water": _HOLDING,
    "black_water": _HOLDING,
}


def checked_contents(preset: Preset | None, value: TankContents | None) -> TankContents | None:
    """What a request asks a sensor of `preset` to hold, once the preset offers it.

    None is the preset's default, and stays None for a preset with no
    contents. Raises 422 for a value the preset doesn't offer, which is any
    value at all on a device no preset made.
    """
    if value is None:
        return preset.default_contents if preset else None
    if preset is None or value not in preset.contents:
        sensor = f"A {preset.title} sensor" if preset else "This device"
        raise HTTPException(status_code=422, detail=f"{sensor} can't hold {value}")
    return value


def effective_contents(device: LiveLinkDevice) -> TankContents | None:
    """What a sensor's tank holds, as every reader takes it.

    The stored value, or its preset's default when it's NULL: a sensor made
    before contents existed, or by an old request racing the upgrade, holds
    propane. A value the preset doesn't offer (a downgrade, a hand edit)
    reads as the default too, logged once, the way a lenient response reads
    an unknown value. None when no preset made it or the preset has no
    contents.
    """
    preset = PRESETS.get(device.preset_key or "")
    default = preset.default_contents if preset else None
    if preset is None or default is None:
        return None
    stored = device.tank_contents
    if stored is None:
        return default
    for offered in preset.contents:
        if offered == stored:
            return offered
    warn_once(
        "LiveLinkDevice",
        "tank_contents",
        stored,
        default,
        lambda: f"device_id={sanitize_for_log(device.device_id)}",
    )
    return default


def reading_lines(
    preset: Preset, reading: PresetReading, contents: TankContents | None
) -> ReadingLines:
    """One reading's starting lines and the lines it offers, for a sensor holding `contents`.

    The fill reading's come from the contents spec, everything else's from
    the reading itself. With no contents the fill is an ordinary reading too.
    """
    if contents is not None and reading.suffix == preset.fill_suffix:
        return CONTENTS[contents].lines
    offered: list[AlertLine] = []
    if reading.low is not None:
        offered.append("low")
    if reading.critical is not None:
        offered.append("critical")
    return ReadingLines(tuple(offered), warning_min=reading.low, critical_min=reading.critical)
