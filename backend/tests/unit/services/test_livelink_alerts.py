"""When a reading's alert lines notify: the band a value is in, and the
notify-once crossing a preset sensor's readings use.

A tank sits below its low line for days, so a cooldown would repeat the same
alert every half hour until the refill. Once per crossing instead: notify on
entering a band, again only for a worse one, and re-arm only after the value
climbs clear of the line. A holding tank is the same story upside down: it
fills past its high line, then its critical one, and re-arms once emptied.
"""

from dataclasses import dataclass

import pytest

from app.services.livelink_alerts import REARM_MARGIN, alert_band, band_line, crossing


@dataclass
class Lines:
    warning_min: float | None = None
    critical_min: float | None = None
    warning_max: float | None = None
    critical_max: float | None = None


TANK = Lines(warning_min=25.0, critical_min=10.0)
BATTERY = Lines(warning_min=20.0)
#: A grey or black water tank: it warns as it fills.
HOLDING = Lines(warning_max=75.0, critical_max=90.0)


@pytest.mark.unit
class TestAlertBand:
    @pytest.mark.parametrize(
        ("value", "band"),
        [
            (72.0, None),
            (25.0, None),
            (24.9, "low"),
            (10.0, "low"),
            (9.9, "critical"),
            (0.0, "critical"),
        ],
    )
    def test_a_tank(self, value, band):
        assert alert_band(value, TANK) == band

    def test_critical_alone_is_still_a_line(self):
        assert alert_band(5.0, Lines(critical_min=10.0)) == "critical"
        assert alert_band(15.0, Lines(critical_min=10.0)) is None

    def test_high(self):
        lines = Lines(warning_max=100.0)
        assert alert_band(100.1, lines) == "high"
        assert alert_band(100.0, lines) is None

    def test_no_lines_no_band(self):
        assert alert_band(-1000.0, Lines()) is None

    @pytest.mark.parametrize(
        ("value", "band"),
        [
            # Guards: the high line alone already read these on main. Paired
            # with the two critical_high rows, which fail there.
            pytest.param(40.0, None, id="guard-inside"),
            pytest.param(75.0, None, id="guard-at-high"),
            pytest.param(75.1, "high", id="guard-past-high"),
            pytest.param(90.0, "high", id="guard-at-critical"),
            pytest.param(90.1, "critical_high", id="past-critical"),
            pytest.param(100.0, "critical_high", id="full"),
        ],
    )
    def test_a_holding_tank(self, value, band):
        """critical_max is checked before warning_max, or a full tank only ever reads high."""
        assert alert_band(value, HOLDING) == band

    def test_critical_high_alone_is_still_a_line(self):
        assert alert_band(95.0, Lines(critical_max=90.0)) == "critical_high"
        assert alert_band(85.0, Lines(critical_max=90.0)) is None

    @pytest.mark.parametrize(
        ("value", "band"),
        [
            pytest.param(95.0, "critical_high", id="critical-high"),
            # Guards: three lines read these the same on main. Paired with the
            # critical-high row, which fails there.
            pytest.param(80.0, "high", id="guard-high"),
            pytest.param(50.0, None, id="guard-inside"),
            pytest.param(20.0, "low", id="guard-low"),
            pytest.param(5.0, "critical", id="guard-critical"),
        ],
    )
    def test_all_four_lines(self, value, band):
        lines = Lines(warning_min=25.0, critical_min=10.0, warning_max=75.0, critical_max=90.0)
        assert alert_band(value, lines) == band


@pytest.mark.unit
class TestBandLine:
    def test_each_band_names_its_line(self):
        lines = Lines(warning_min=25.0, critical_min=10.0, warning_max=75.0, critical_max=90.0)
        bands = ("low", "critical", "high", "critical_high")
        assert [band_line(b, lines) for b in bands] == [25.0, 10.0, 75.0, 90.0]

    def test_a_band_without_its_line_is_an_error(self):
        with pytest.raises(ValueError):
            band_line("critical", Lines(warning_min=25.0))
        with pytest.raises(ValueError):
            band_line("critical_high", Lines(warning_max=75.0))


@pytest.mark.unit
class TestCrossing:
    def test_dropping_below_low_notifies_low(self):
        assert crossing(None, 24.0, TANK) == ("low", None)

    def test_staying_below_low_is_silent(self):
        assert crossing("low", 22.0, TANK) == (None, "low")

    def test_falling_below_critical_notifies_once_more(self):
        assert crossing("low", 9.0, TANK) == ("critical", "low")

    def test_staying_below_critical_is_silent(self):
        assert crossing("critical", 5.0, TANK) == (None, "critical")

    def test_straight_to_critical_skips_low(self):
        assert crossing(None, 5.0, TANK) == ("critical", None)

    def test_climbing_back_between_the_lines_is_silent_and_stays_critical(self):
        """A partial recovery is not a refill: back below critical must not
        notify again."""
        assert crossing("critical", 20.0, TANK) == (None, "critical")

    def test_jitter_just_above_the_line_keeps_the_state(self):
        assert crossing("low", 25.0 + REARM_MARGIN - 0.1, TANK) == (None, "low")
        assert crossing("critical", 26.0, TANK) == (None, "critical")

    def test_clearing_the_low_line_by_the_margin_rearms(self):
        assert crossing("low", 25.0 + REARM_MARGIN, TANK) == (None, None)
        assert crossing("critical", 100.0, TANK) == (None, None)

    def test_after_rearming_the_next_drop_notifies_again(self):
        notify, state = crossing("critical", 100.0, TANK)
        assert (notify, state) == (None, None)
        assert crossing(state, 24.0, TANK) == ("low", None)

    def test_a_critical_line_alone_rearms_against_itself(self):
        lines = Lines(critical_min=10.0)
        assert crossing("critical", 10.0 + REARM_MARGIN - 0.1, lines) == (None, "critical")
        assert crossing("critical", 10.0 + REARM_MARGIN, lines) == (None, None)

    def test_clearing_every_line_rearms(self):
        """Someone switched the alerts off while one was held."""
        assert crossing("low", 3.0, Lines()) == (None, None)

    def test_the_battery(self):
        assert crossing(None, 19.0, BATTERY) == ("low", None)
        assert crossing("low", 5.0, BATTERY) == (None, "low")
        assert crossing("low", 20.0 + REARM_MARGIN, BATTERY) == (None, None)

    def test_high_notifies_once_and_rearms_below_the_line(self):
        lines = Lines(warning_max=60.0)
        assert crossing(None, 61.0, lines) == ("high", None)
        assert crossing("high", 70.0, lines) == (None, "high")
        assert crossing("high", 60.0 - REARM_MARGIN + 0.1, lines) == (None, "high")
        assert crossing("high", 60.0 - REARM_MARGIN, lines) == (None, None)

    def test_high_line_gone_rearms(self):
        assert crossing("high", 70.0, Lines(warning_min=10.0)) == (None, None)

    def test_the_other_direction_notifies(self):
        lines = Lines(warning_min=10.0, warning_max=60.0)
        assert crossing("high", 5.0, lines) == ("low", "high")
        assert crossing("low", 61.0, lines) == ("high", "low")


@pytest.mark.unit
class TestCrossingHigh:
    """The high side mirrors the low one: high, then critical_high, and back."""

    def test_filling_past_high_notifies_high(self):
        """Regression guard: the high line did this on main. Paired with
        test_filling_past_critical_notifies_once_more, which fails there."""
        assert crossing(None, 80.0, HOLDING) == ("high", None)

    def test_filling_past_critical_notifies_once_more(self):
        assert crossing("high", 95.0, HOLDING) == ("critical_high", "high")

    def test_straight_to_critical_high_skips_high(self):
        assert crossing(None, 95.0, HOLDING) == ("critical_high", None)

    def test_staying_past_critical_is_silent(self):
        assert crossing("critical_high", 97.0, HOLDING) == (None, "critical_high")

    def test_falling_back_between_the_lines_is_a_recovery_not_an_alert(self):
        """Dumping a little isn't emptying the tank: high again must not notify."""
        assert crossing("critical_high", 85.0, HOLDING) == (None, "critical_high")

    @pytest.mark.parametrize(
        "state",
        [
            # Guard: high re-armed here on main. Paired with the critical_high row.
            pytest.param("high", id="guard-high"),
            pytest.param("critical_high", id="critical-high"),
        ],
    )
    def test_rearms_at_the_high_line_less_the_margin(self, state):
        assert crossing(state, 75.0 - REARM_MARGIN + 0.1, HOLDING) == (None, state)
        assert crossing(state, 75.0 - REARM_MARGIN, HOLDING) == (None, None)

    @pytest.mark.parametrize("state", ["high", "critical_high"])
    def test_without_a_high_line_rearms_at_critical_less_the_margin(self, state):
        """Its own line, as a lone critical_min rearms against itself."""
        lines = Lines(critical_max=90.0)
        assert crossing(state, 90.0 - REARM_MARGIN + 0.1, lines) == (None, state)
        assert crossing(state, 90.0 - REARM_MARGIN, lines) == (None, None)

    def test_both_high_lines_gone_rearms(self):
        """Regression guard: main re-armed it too, through the low side. Paired
        with test_without_a_high_line_rearms_at_critical_less_the_margin, which
        fails there."""
        assert crossing("critical_high", 95.0, Lines(warning_min=10.0)) == (None, None)

    def test_the_other_direction_still_notifies(self):
        lines = Lines(warning_min=10.0, warning_max=60.0, critical_max=80.0)
        assert crossing("critical_high", 5.0, lines) == ("low", "critical_high")
        assert crossing("critical", 85.0, lines) == ("critical_high", "critical")

    def test_high_critical_high_high_then_rearmed_notifies_twice(self):
        """Stored as a delivered send would: the band once it notifies."""
        state: str | None = None
        sent: list[str] = []
        for level in (80.0, 95.0, 85.0, 80.0, 70.0):
            band, state = crossing(state, level, HOLDING)
            if band is not None:
                sent.append(band)
                state = band
        assert (sent, state) == (["high", "critical_high"], None)

        band, _state = crossing(state, 80.0, HOLDING)
        assert band == "high"
