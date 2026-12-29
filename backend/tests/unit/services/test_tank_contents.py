"""What a tank sensor's tank holds, and the level lines that follow from it.

A supply (propane, fresh water) warns as it empties, a holding tank (grey,
black) as it fills. Only the fill reading's lines depend on the contents; the
battery keeps its own low line whatever the tank holds.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import get_args

import pytest
from fastapi import HTTPException

from app.constants.livelink_vocab import LINE_COLUMN, AlertLine, TankContents
from app.models.livelink_device import LiveLinkDevice
from app.services.livelink_sources.presets import PRESETS
from app.services.livelink_sources.presets.contents import (
    CONTENTS,
    ReadingLines,
    checked_contents,
    effective_contents,
    reading_lines,
)

MOPEKA = PRESETS["mopeka"]
#: The same sensor with no contents setting, as another preset might be.
PLAIN = dataclasses.replace(MOPEKA, name="plain", contents=())

#: The binding table: (kind, the fill reading's warning_min, critical_min,
#: warning_max, critical_max) for a new sensor.
TABLE: dict[TankContents, tuple[str, float | None, float | None, float | None, float | None]] = {
    "propane": ("supply", 25.0, 10.0, None, None),
    "fresh_water": ("supply", 25.0, 10.0, None, None),
    "grey_water": ("holding", None, None, 75.0, 90.0),
    "black_water": ("holding", None, None, 75.0, 90.0),
}


def _level():
    reading = MOPEKA.reading("LEVEL_PCT")
    assert reading is not None
    return reading


def _device(contents: str | None, preset_key: str | None = "mopeka") -> LiveLinkDevice:
    return LiveLinkDevice(device_id="mopeka-t1", preset_key=preset_key, tank_contents=contents)


def _columns(lines: ReadingLines) -> tuple[float | None, ...]:
    return lines.warning_min, lines.critical_min, lines.warning_max, lines.critical_max


# ---------------------------------------------------------------------------
# Meta: every value has a spec
# ---------------------------------------------------------------------------


def test_every_contents_value_has_a_spec():
    """A value with no spec would KeyError on the first sensor that picks it."""
    assert set(CONTENTS) == set(get_args(TankContents)) == set(TABLE)


@pytest.mark.parametrize("contents", list(TABLE))
def test_each_spec_is_the_tables(contents):
    kind, *lines = TABLE[contents]

    assert CONTENTS[contents].kind == kind
    assert _columns(reading_lines(MOPEKA, _level(), contents)) == tuple(lines)


def test_mopeka_offers_every_contents_and_starts_as_propane():
    assert MOPEKA.contents == ("propane", "fresh_water", "grey_water", "black_water")
    assert MOPEKA.default_contents == "propane"


def test_the_level_carries_no_lines_of_its_own():
    """One source for the fill's lines: the contents spec (Fable F-7). A
    static 25/10 left on the reading would be a second one to drift."""
    level = _level()
    assert (level.low, level.critical) == (None, None)


def test_the_default_is_the_first_contents_and_none_without_any():
    """So a preset can't default to contents it doesn't offer."""
    assert dataclasses.replace(MOPEKA, contents=("grey_water", "propane")).default_contents == (
        "grey_water"
    )
    assert PLAIN.default_contents is None


def test_the_stale_marker_is_the_rejected_count():
    assert MOPEKA.stale_suffix == "REJECTED"
    assert MOPEKA.reading("REJECTED") is not None


def test_each_alert_line_names_its_column():
    assert LINE_COLUMN == {
        "low": "warning_min",
        "critical": "critical_min",
        "high": "warning_max",
        "critical_high": "critical_max",
    }
    assert set(LINE_COLUMN) == set(get_args(AlertLine))


# ---------------------------------------------------------------------------
# reading_lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("contents", "offered"),
    [
        pytest.param("propane", ("low", "critical"), id="propane"),
        pytest.param("fresh_water", ("low", "critical"), id="fresh"),
        pytest.param("grey_water", ("high", "critical_high"), id="grey"),
        pytest.param("black_water", ("high", "critical_high"), id="black"),
    ],
)
def test_the_fill_offers_the_lines_of_its_kind(contents, offered):
    lines = reading_lines(MOPEKA, _level(), contents)

    assert lines.alert_lines == offered
    assert lines.offered_columns() == tuple(LINE_COLUMN[line] for line in offered)


@pytest.mark.parametrize("contents", list(TABLE))
def test_the_battery_keeps_low_20_whatever_the_tank_holds(contents):
    """Only the fill's lines follow the contents: the battery's Low 20 comes
    from its own reading under every one."""
    battery = MOPEKA.reading("SENSOR_BATT_PCT")
    assert battery is not None

    lines = reading_lines(MOPEKA, battery, contents)

    assert lines.alert_lines == ("low",)
    assert _columns(lines) == (20.0, None, None, None)


@pytest.mark.parametrize("contents", list(TABLE))
def test_depth_and_temperature_offer_no_lines(contents):
    """DEPTH_MM shares the level's param_class, and is still not the fill."""
    for suffix in ("DEPTH_MM", "TEMP_C"):
        reading = MOPEKA.reading(suffix)
        assert reading is not None
        lines = reading_lines(MOPEKA, reading, contents)
        assert lines.alert_lines == ()
        assert _columns(lines) == (None, None, None, None)


def test_a_preset_with_no_contents_reads_its_static_lines():
    """No contents: the fill is an ordinary reading, with whatever its preset says."""
    lines = reading_lines(PLAIN, _level(), None)

    assert lines.alert_lines == ()
    assert _columns(lines) == (None, None, None, None)


def test_only_percent_readings_offer_alert_lines():
    """The settings edit lines as 0 to 100 with no unit conversion, so a line
    on a converted reading (a temperature) would be saved in the wrong unit."""
    for contents in get_args(TankContents):
        for reading in MOPEKA.readings:
            if reading_lines(MOPEKA, reading, contents).alert_lines:
                assert reading.unit == "%", (contents, reading.suffix)


# ---------------------------------------------------------------------------
# effective_contents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("contents", list(TABLE))
def test_a_stored_value_is_the_sensors_contents(contents):
    assert effective_contents(_device(contents)) == contents


def test_a_legacy_null_reads_as_the_presets_default():
    """A sensor made before contents existed, or by a racing old request, is propane."""
    assert effective_contents(_device(None)) == "propane"


def test_an_unknown_stored_value_reads_as_the_default_and_logs_once(caplog):
    """A downgrade or a hand edit can leave one there. The lines follow the
    default, the way a lenient response reads it, and the log says so once."""
    device = _device("diesel_fuel")

    with caplog.at_level(logging.WARNING, logger="app.utils.lenient_vocab"):
        first = effective_contents(device)
        second = effective_contents(device)

    assert (first, second) == ("propane", "propane")
    warned = [r for r in caplog.records if "diesel_fuel" in r.getMessage()]
    assert len(warned) == 1


def test_no_preset_or_no_contents_means_none(monkeypatch):
    monkeypatch.setitem(PRESETS, PLAIN.name, PLAIN)

    assert effective_contents(_device("grey_water", preset_key=None)) is None
    assert effective_contents(_device("grey_water", preset_key="unknown")) is None
    assert effective_contents(_device("grey_water", preset_key=PLAIN.name)) is None


# ---------------------------------------------------------------------------
# checked_contents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("preset", "value", "checked"),
    [
        pytest.param(MOPEKA, "grey_water", "grey_water", id="offered"),
        pytest.param(MOPEKA, None, "propane", id="null-is-the-default"),
        pytest.param(PLAIN, None, None, id="no-contents-holds-none"),
    ],
)
def test_a_request_gets_the_contents_its_preset_offers(preset, value, checked):
    assert checked_contents(preset, value) == checked


@pytest.mark.parametrize(
    ("preset", "value", "detail"),
    [
        pytest.param(MOPEKA, "diesel", "A Mopeka sensor can't hold diesel", id="not-offered"),
        pytest.param(PLAIN, "propane", "A Mopeka sensor can't hold propane", id="no-contents"),
        pytest.param(None, "propane", "This device can't hold propane", id="no-preset"),
    ],
)
def test_contents_the_preset_does_not_offer_is_one_422(preset, value, detail):
    with pytest.raises(HTTPException) as refused:
        checked_contents(preset, value)

    assert (refused.value.status_code, refused.value.detail) == (422, detail)
