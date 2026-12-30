"""Unit tests for notification dispatcher service.

Tests event routing, service discovery, and priority handling.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from app.constants.units import IMPERIAL_PRESET, METRIC_PRESET
from app.services.notifications.base import NotificationService
from app.services.notifications.dispatcher import (
    EVENT_PRIORITY_MAP,
    EVENT_SETTINGS_MAP,
    EVENT_TAGS_MAP,
    NotificationDispatcher,
)
from app.utils.render_context import RenderContext


class FakeNotificationService(NotificationService):
    """Fake notification service for testing."""

    service_name = "fake"

    def __init__(self, should_succeed: bool = True):
        self.should_succeed = should_succeed
        self.sent_messages: list[dict] = []
        self.closed = False

    async def send(self, title, message, priority="default", tags=None, url=None):
        self.sent_messages.append(
            {"title": title, "message": message, "priority": priority, "tags": tags, "url": url}
        )
        return self.should_succeed

    async def test_connection(self):
        return (True, "OK")

    async def close(self):
        self.closed = True


@pytest.mark.unit
@pytest.mark.notifications
class TestEventSettingsMaps:
    """Test that event configuration maps are consistent."""

    def test_all_events_have_priority(self):
        """Every mapped event should have a priority entry."""
        for event_type in EVENT_SETTINGS_MAP:
            assert event_type in EVENT_PRIORITY_MAP, f"Missing priority for {event_type}"

    def test_all_events_have_tags(self):
        """Every mapped event should have a tags entry."""
        for event_type in EVENT_SETTINGS_MAP:
            assert event_type in EVENT_TAGS_MAP, f"Missing tags for {event_type}"

    def test_priority_values_are_valid(self):
        """All priority values should be valid ntfy priorities."""
        valid_priorities = {"min", "low", "default", "high", "urgent"}
        for event_type, priority in EVENT_PRIORITY_MAP.items():
            assert priority in valid_priorities, f"Invalid priority '{priority}' for {event_type}"

    def test_livelink_events_obey_the_switches_in_settings(self):
        """Settings -> LiveLink writes `livelink_notify_*`. The map pointed at
        `notify_livelink_*`, which nothing wrote, so those switches were dead."""
        assert {
            event: key for event, (_, key) in EVENT_SETTINGS_MAP.items() if "livelink" in event
        } == {
            "livelink_new_device": "livelink_notify_new_device",
            "livelink_device_offline": "livelink_notify_device_offline",
            "livelink_threshold_alert": "livelink_notify_threshold_alerts",
            "livelink_firmware_update": "livelink_notify_firmware_update",
        }

    def test_def_low_settings_mapping(self):
        """def_low event maps to the notify_def_low toggle, gated on ntfy_enabled like siblings."""
        assert EVENT_SETTINGS_MAP["def_low"] == ("ntfy_enabled", "notify_def_low")

    def test_def_low_priority(self):
        """def_low is high priority (DEF depletion can halt a diesel vehicle)."""
        assert EVENT_PRIORITY_MAP["def_low"] == "high"

    def test_def_low_tags(self):
        """def_low uses warning + droplet emoji tags."""
        assert EVENT_TAGS_MAP["def_low"] == ["warning", "droplet"]


@pytest.mark.unit
@pytest.mark.notifications
class TestNotificationDispatcher:
    """Test the NotificationDispatcher class."""

    @pytest.fixture
    def mock_db(self):
        """Provide a mock database session."""
        return AsyncMock()

    @pytest.fixture
    def dispatcher(self, mock_db):
        """Provide a dispatcher instance."""
        return NotificationDispatcher(mock_db)

    @pytest.mark.asyncio
    async def test_dispatch_returns_empty_when_event_disabled(self, dispatcher):
        """Test dispatch returns empty dict when event type is disabled."""
        with patch.object(dispatcher, "_is_event_enabled", return_value=False):
            results = await dispatcher.dispatch("recall_detected", "Title", "Message")

        assert results == {}

    @pytest.mark.asyncio
    async def test_dispatch_returns_empty_when_no_services(self, dispatcher):
        """Test dispatch returns empty dict when no services enabled."""
        with (
            patch.object(dispatcher, "_is_event_enabled", return_value=True),
            patch.object(dispatcher, "_get_enabled_services", return_value=[]),
        ):
            results = await dispatcher.dispatch("recall_detected", "Title", "Message")

        assert results == {}

    @pytest.mark.asyncio
    async def test_dispatch_sends_to_enabled_service(self, dispatcher):
        """Test dispatch sends to all enabled services."""
        fake_service = FakeNotificationService(should_succeed=True)

        with (
            patch.object(dispatcher, "_is_event_enabled", return_value=True),
            patch.object(dispatcher, "_get_enabled_services", return_value=[fake_service]),
            patch.object(dispatcher, "_get_setting_int", return_value=3),
            patch.object(dispatcher, "_get_setting", return_value="2.0"),
        ):
            results = await dispatcher.dispatch(
                "service_due",
                "Service Due",
                "Oil change is due",
            )

        assert results == {"fake": True}
        assert len(fake_service.sent_messages) == 1
        assert fake_service.sent_messages[0]["title"] == "Service Due"
        assert fake_service.closed is True

    @pytest.mark.asyncio
    async def test_dispatch_uses_default_priority(self, dispatcher):
        """Test dispatch uses event-specific priority when not overridden."""
        fake_service = FakeNotificationService(should_succeed=True)

        with (
            patch.object(dispatcher, "_is_event_enabled", return_value=True),
            patch.object(dispatcher, "_get_enabled_services", return_value=[fake_service]),
            patch.object(dispatcher, "_get_setting_int", return_value=3),
            patch.object(dispatcher, "_get_setting", return_value="2.0"),
        ):
            await dispatcher.dispatch("recall_detected", "Alert", "Recall found")

        assert fake_service.sent_messages[0]["priority"] == "high"

    @pytest.mark.asyncio
    async def test_dispatch_uses_retry_for_high_priority(self, dispatcher):
        """Test that high-priority events use send_with_retry."""
        fake_service = FakeNotificationService(should_succeed=True)
        fake_service.send_with_retry = AsyncMock(return_value=True)

        with (
            patch.object(dispatcher, "_is_event_enabled", return_value=True),
            patch.object(dispatcher, "_get_enabled_services", return_value=[fake_service]),
            patch.object(dispatcher, "_get_setting_int", return_value=3),
            patch.object(dispatcher, "_get_setting", return_value="2.0"),
        ):
            await dispatcher.dispatch("recall_detected", "Alert", "High priority")

        fake_service.send_with_retry.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_dispatch_handles_service_failure(self, dispatcher):
        """Test dispatch handles service exceptions gracefully."""
        failing_service = FakeNotificationService(should_succeed=False)
        failing_service.send = AsyncMock(side_effect=Exception("Connection failed"))

        with (
            patch.object(dispatcher, "_is_event_enabled", return_value=True),
            patch.object(dispatcher, "_get_enabled_services", return_value=[failing_service]),
            patch.object(dispatcher, "_get_setting_int", return_value=3),
            patch.object(dispatcher, "_get_setting", return_value="2.0"),
        ):
            results = await dispatcher.dispatch("service_due", "Title", "Message")

        assert results == {"fake": False}
        assert failing_service.closed is True

    @pytest.mark.asyncio
    async def test_dispatch_multiple_services(self, dispatcher):
        """Test dispatch sends to multiple enabled services."""
        service1 = FakeNotificationService(should_succeed=True)
        service1.service_name = "ntfy"
        service2 = FakeNotificationService(should_succeed=True)
        service2.service_name = "discord"

        with (
            patch.object(dispatcher, "_is_event_enabled", return_value=True),
            patch.object(dispatcher, "_get_enabled_services", return_value=[service1, service2]),
            patch.object(dispatcher, "_get_setting_int", return_value=3),
            patch.object(dispatcher, "_get_setting", return_value="2.0"),
        ):
            results = await dispatcher.dispatch("service_due", "Title", "Message")

        assert results == {"ntfy": True, "discord": True}
        assert len(service1.sent_messages) == 1
        assert len(service2.sent_messages) == 1

    @pytest.mark.asyncio
    async def test_is_event_enabled_unknown_event(self, dispatcher):
        """Test unknown event types are allowed by default."""
        with patch.object(dispatcher, "_has_any_service_enabled", return_value=True):
            result = await dispatcher._is_event_enabled("unknown_event")

        assert result is True

    @pytest.mark.asyncio
    async def test_is_event_enabled_no_services(self, dispatcher):
        """Test event is disabled when no services are enabled."""
        with patch.object(dispatcher, "_has_any_service_enabled", return_value=False):
            result = await dispatcher._is_event_enabled("recall_detected")

        assert result is False

    @pytest.mark.asyncio
    async def test_is_event_enabled_def_low_disabled_by_toggle(self, dispatcher):
        """Test def_low is disabled when notify_def_low toggle is false (services otherwise on)."""
        with (
            patch.object(dispatcher, "_has_any_service_enabled", return_value=True),
            patch.object(dispatcher, "_get_setting_bool", return_value=False),
        ):
            result = await dispatcher._is_event_enabled("def_low")

        assert result is False

    @pytest.mark.asyncio
    async def test_dispatch_suppressed_when_def_low_toggle_off(self, dispatcher):
        """Test dispatch sends nothing when the notify_def_low setting is 'false'."""
        fake_service = FakeNotificationService(should_succeed=True)

        with (
            patch.object(dispatcher, "_has_any_service_enabled", return_value=True),
            patch.object(dispatcher, "_get_setting_bool", return_value=False),
            patch.object(dispatcher, "_get_enabled_services", return_value=[fake_service]),
        ):
            results = await dispatcher.dispatch("def_low", "DEF Low", "DEF is low")

        assert results == {}
        assert fake_service.sent_messages == []

    @pytest.mark.asyncio
    async def test_get_setting_bool_reads_through_settings_service(self, dispatcher):
        """The dispatcher reads switches exactly as every other caller does."""
        with patch(
            "app.services.notifications.dispatcher.SettingsService.get_bool",
            new=AsyncMock(return_value=True),
        ) as get_bool:
            assert await dispatcher._get_setting_bool("key", default=True) is True

        get_bool.assert_awaited_once_with(dispatcher.db, "key", True)

    @pytest.mark.asyncio
    async def test_get_setting_int_valid(self, dispatcher):
        """Test integer setting parsing."""
        with patch.object(dispatcher, "_get_setting", return_value="42"):
            result = await dispatcher._get_setting_int("key")
            assert result == 42

    @pytest.mark.asyncio
    async def test_get_setting_int_invalid_returns_default(self, dispatcher):
        """Test integer setting returns default on parse failure."""
        with patch.object(dispatcher, "_get_setting", return_value="not-a-number"):
            result = await dispatcher._get_setting_int("key", default=5)
            assert result == 5


@pytest.mark.unit
@pytest.mark.notifications
class TestConvenienceMethods:
    """Test notification dispatcher convenience methods."""

    @pytest.fixture
    def dispatcher(self):
        """Provide a dispatcher with mocked dispatch."""
        d = NotificationDispatcher(AsyncMock())
        d.dispatch = AsyncMock(return_value={"ntfy": True})
        return d

    @pytest.mark.asyncio
    async def test_notify_recall_detected(self, dispatcher):
        """Test recall notification formatting."""
        await dispatcher.notify_recall_detected("2018 Honda Accord", 3)

        dispatcher.dispatch.assert_awaited_once()
        call_kwargs = dispatcher.dispatch.call_args
        assert call_kwargs.kwargs["event_type"] == "recall_detected"
        assert "2018 Honda Accord" in call_kwargs.kwargs["title"]
        assert "3 new recall(s)" in call_kwargs.kwargs["message"]

    @pytest.mark.asyncio
    async def test_notify_odometer_milestone(self, dispatcher):
        """Test odometer milestone notification formatting.

        The milestone is canonical km and the caller supplies the render
        context (L3). Unit-by-unit coverage lives in
        `tests/unit/services/test_notification_units.py`; this keeps the
        historical smoke assertion for a metric reader.
        """
        await dispatcher.notify_odometer_milestone(
            "My Truck",
            Decimal("100000"),
            RenderContext(units=METRIC_PRESET, show_both=False),
        )

        call_kwargs = dispatcher.dispatch.call_args
        assert "100,000 km" in call_kwargs.kwargs["message"]

    @pytest.mark.asyncio
    async def test_notify_livelink_new_device(self, dispatcher):
        """Test new device notification formatting."""
        await dispatcher.notify_livelink_new_device("wican-abc123", "3.0")

        call_kwargs = dispatcher.dispatch.call_args
        assert call_kwargs.kwargs["event_type"] == "livelink_new_device"
        assert "wican-abc123" in call_kwargs.kwargs["message"]
        assert "(3.0)" in call_kwargs.kwargs["message"]

    @pytest.mark.asyncio
    async def test_notify_livelink_threshold_alert(self, dispatcher):
        """Test threshold alert notification formatting.

        No quantity, so the value prints as stored with its own unit, whatever
        the context's units are.
        """
        await dispatcher.notify_livelink_threshold_alert(
            "My Truck",
            "Engine Temp",
            250.5,
            "high",
            230.0,
            "°F",
            ctx=RenderContext(units=METRIC_PRESET, show_both=False),
        )

        call_kwargs = dispatcher.dispatch.call_args
        assert call_kwargs.kwargs["event_type"] == "livelink_threshold_alert"
        assert "exceeded maximum" in call_kwargs.kwargs["message"]
        assert "250.5 °F" in call_kwargs.kwargs["message"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("band", "direction"),
        [("low", "dropped below minimum"), ("critical", "dropped below critical")],
    )
    async def test_notify_livelink_threshold_alert_below(self, dispatcher, band, direction):
        """A tank's low and critical lines read differently."""
        await dispatcher.notify_livelink_threshold_alert(
            "KZ Durango",
            "Tank 1 level",
            8.0,
            band,
            10.0,
            "%",
            ctx=RenderContext(units=IMPERIAL_PRESET, show_both=False),
        )

        message = dispatcher.dispatch.call_args.kwargs["message"]
        assert f"Tank 1 level {direction}: 8.0 % vs threshold 10.0 %." in message

    @pytest.mark.asyncio
    async def test_notify_livelink_threshold_alert_critical_high(self, dispatcher):
        """A holding tank's urgent line reads apart from its high one."""
        await dispatcher.notify_livelink_threshold_alert(
            "KZ Durango",
            "Grey tank level",
            95.0,
            "critical_high",
            90.0,
            "%",
            ctx=RenderContext(units=IMPERIAL_PRESET, show_both=False),
        )

        message = dispatcher.dispatch.call_args.kwargs["message"]
        assert "Grey tank level exceeded critical maximum: 95.0 % vs threshold 90.0 %." in message

    @pytest.mark.asyncio
    async def test_notify_livelink_threshold_alert_converts_with_a_quantity(self, dispatcher):
        """With a quantity both numbers are canonical and read in the context's
        unit, show-both counterpart included; the stored unit is ignored. The
        counterpart's parentheses are the only ones: no nesting."""
        await dispatcher.notify_livelink_threshold_alert(
            "My Truck",
            "Vehicle speed",
            130.0,
            "high",
            120.0,
            "km/h",
            ctx=RenderContext(units=IMPERIAL_PRESET, show_both=True),
            quantity="speed",
        )

        message = dispatcher.dispatch.call_args.kwargs["message"]
        assert message.endswith(
            "exceeded maximum: 81 mph (130 km/h) vs threshold 75 mph (120 km/h)."
        )

    @pytest.mark.asyncio
    async def test_notify_livelink_firmware_update(self, dispatcher):
        """Test firmware update notification formatting."""
        await dispatcher.notify_livelink_firmware_update("wican-abc", "2.95", "3.0")

        call_kwargs = dispatcher.dispatch.call_args
        assert call_kwargs.kwargs["event_type"] == "livelink_firmware_update"
        assert "v2.95" in call_kwargs.kwargs["message"]
        assert "3.0" in call_kwargs.kwargs["message"]

    @pytest.mark.asyncio
    async def test_notify_def_low(self, dispatcher):
        """Test DEF-low notification formatting: percent, both L and gal, and as-of date.

        The gallon flavour comes from the `RenderContext` its caller passes
        (D4b), not from an instance setting, so this needs no database. The
        flavour-precedence and forced-dual rules are covered exhaustively in
        `tests/unit/services/test_notification_units.py`.
        """
        await dispatcher.notify_def_low(
            vehicle_name="My Truck",
            identifier="1FTFW1ET5DFC10312",
            percent=Decimal("25"),
            remaining_liters=Decimal("2.50"),
            as_of_date=date(2026, 6, 15),
            ctx=RenderContext(units=IMPERIAL_PRESET, show_both=False),
        )

        call_kwargs = dispatcher.dispatch.call_args
        assert call_kwargs.kwargs["event_type"] == "def_low"
        title = call_kwargs.kwargs["title"]
        message = call_kwargs.kwargs["message"]
        assert "My Truck" in title
        assert "25" in message
        assert "2.50" in message
        assert "L" in message
        # 2.50 L -> ~0.66 US gal
        assert "gal" in message
        assert "0.66" in message
        assert "2026-06-15" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(("topic", "sends"), [("", False), ("garage-k7q2x9", True)])
async def test_ntfy_needs_a_topic_of_its_own(
    topic: str, sends: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """No shared fallback topic: a blank one leaves ntfy off (B2-4)."""
    stored = {"ntfy_server": "https://ntfy.sh", "ntfy_topic": topic}
    d = NotificationDispatcher(AsyncMock())

    async def setting(key: str, default: str = "") -> str:
        return stored.get(key) or default

    async def switch(key: str, default: bool = False) -> bool:
        return key == "ntfy_enabled"

    with (
        patch.object(d, "_get_setting", side_effect=setting),
        patch.object(d, "_get_setting_bool", side_effect=switch),
        patch(
            "app.services.notifications.dispatcher.SettingsService.get_secret",
            AsyncMock(return_value=""),
        ),
    ):
        services = await d._get_enabled_services()

    assert [s.service_name for s in services] == (["ntfy"] if sends else [])
    # A blank topic is said out loud, not skipped in silence (Fable F-6).
    assert ("its topic is blank" in caplog.text) is (not sends)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "on"),
    [("odometer_milestone", False), ("recall_detected", True), ("livelink_new_device", True)],
)
async def test_a_blank_event_switch_reads_its_seeded_value(event: str, on: bool) -> None:
    """Blank reads as what Settings shows: milestones are seeded off (B5-3)."""
    d = NotificationDispatcher(AsyncMock())
    blank = type("Row", (), {"value": ""})()

    with (
        patch.object(d, "_has_any_service_enabled", AsyncMock(return_value=True)),
        patch(
            "app.services.notifications.dispatcher.SettingsService.get",
            AsyncMock(return_value=blank),
        ),
    ):
        assert await d._is_event_enabled(event) is on
