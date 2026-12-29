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

from app.services.livelink_sources.presets.model import AlertLine
from app.utils.lenient_vocab import warn_once
from app.utils.logging_utils import sanitize_for_log

if TYPE_CHECKING:
    from app.models.livelink_device import LiveLinkDevice
    from app.services.livelink_sources.presets.model import Preset, PresetReading

TankContents = Literal["propane", "fresh_water", "grey_water", "black_water"]

#: A supply warns as it empties, a holding tank as it fills.
ContentsKind = Literal["supply", "holding"]


@dataclass(frozen=True)
class ContentsSpec:
    """One contents value: its kind, and where a new sensor's level lines start."""

    kind: ContentsKind
    #: The warning line: Low for a supply, High for a holding tank.
    warning: float
    #: The urgent line past it: below Low for a supply, above High for a holding tank.
    critical: float


_SUPPLY = ContentsSpec("supply", warning=25.0, critical=10.0)
_HOLDING = ContentsSpec("holding", warning=75.0, critical=90.0)

CONTENTS: dict[TankContents, ContentsSpec] = {
    "propane": _SUPPLY,
    "fresh_water": _SUPPLY,
    "grey_water": _HOLDING,
    "black_water": _HOLDING,
}

#: The parameter column each alert line is stored in.
LINE_COLUMN: dict[AlertLine, str] = {
    "low": "warning_min",
    "critical": "critical_min",
    "high": "warning_max",
    "critical_high": "critical_max",
}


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


def effective_contents(device: LiveLinkDevice, preset: Preset | None) -> TankContents | None:
    """What a sensor's tank holds, as every reader takes it.

    The stored value, or the preset's default when it's NULL: a sensor made
    before contents existed, or by an old request racing the upgrade, holds
    propane. A value this preset doesn't offer (a downgrade, a hand edit)
    reads as the default too, logged once, the way a lenient response reads
    an unknown value. None when there's no preset or it has no contents.
    """
    if preset is None or preset.contents is None or preset.default_contents is None:
        return None
    stored = device.tank_contents
    if stored is None:
        return preset.default_contents
    for offered in preset.contents:
        if offered == stored:
            return offered
    warn_once(
        "LiveLinkDevice",
        "tank_contents",
        stored,
        preset.default_contents,
        lambda: f"device_id={sanitize_for_log(device.device_id)}",
    )
    return preset.default_contents


def reading_lines(
    preset: Preset, reading: PresetReading, contents: TankContents | None
) -> ReadingLines:
    """One reading's starting lines and the lines it offers, for a sensor holding `contents`.

    The fill reading's come from the contents spec, everything else's from
    the reading itself. With no contents the fill is an ordinary reading too.
    """
    if contents is not None and reading.suffix == preset.fill_suffix:
        spec = CONTENTS[contents]
        if spec.kind == "holding":
            return ReadingLines(
                ("high", "critical_high"), warning_max=spec.warning, critical_max=spec.critical
            )
        return ReadingLines(
            ("low", "critical"), warning_min=spec.warning, critical_min=spec.critical
        )
    offered: list[AlertLine] = []
    if reading.low is not None:
        offered.append("low")
    if reading.critical is not None:
        offered.append("critical")
    return ReadingLines(tuple(offered), warning_min=reading.low, critical_min=reading.critical)
