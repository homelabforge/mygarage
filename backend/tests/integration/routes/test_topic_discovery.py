"""Discovery is bounded. Every limit is enforced server-side."""

from collections.abc import AsyncIterator, Coroutine
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from app.services.mqtt_subscriber import DiscoveryBusyError
from app.services.settings_service import reenter_message
from tests.integration._secret_helpers import seed_rows, unreadable_ciphertext

URL = "/api/livelink/topic-discovery"


@pytest.mark.asyncio
async def test_returns_observed_topics_with_samples(client, auth_headers):
    with patch(
        "app.routes.livelink_admin.mqtt_subscriber.discover_topics",
        new=AsyncMock(return_value=[{"topic": "mygarage/rv/status", "sample": "online"}]),
    ):
        resp = await client.post(URL, json={"prefix": "mygarage/rv/#"}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()[0]["topic"] == "mygarage/rv/status"


@pytest.mark.asyncio
async def test_an_out_of_range_duration_is_rejected_by_the_schema(client, auth_headers):
    """The schema is the contract: ge=1, le=60. 9999 is a 422, not a clamp."""
    resp = await client.post(URL, json={"prefix": "a/#", "seconds": 9999}, headers=auth_headers)
    assert resp.status_code == 422


class _FakeClient:
    """Stands in for aiomqtt.Client: connects, subscribes, never delivers."""

    def __init__(self, **_: object) -> None:
        self.subscribe = AsyncMock()
        self.messages = self._nothing()

    @staticmethod
    async def _nothing() -> AsyncIterator[object]:
        return
        yield

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize(("asked", "listened"), [(9999, 60), (0, 1), (15, 15)])
async def test_the_service_clamps_defensively_for_non_http_callers(asked: int, listened: int):
    """Belt and braces: the service is also callable from a task or shell.

    Regression guard (B-12): the clamp is main's. The old version returned at
    the concurrency guard before it got here. This one runs the real
    `discover_topics` against a fake client and checks the timeout it listens
    for.
    """
    from app.services import mqtt_subscriber as mod

    timeouts: list[float] = []

    async def _wait_for(coro: Coroutine[Any, Any, Any], timeout: float) -> None:
        timeouts.append(timeout)
        coro.close()
        raise TimeoutError

    config = {"host": "broker", "port": 1883, "username": None, "password": None, "use_tls": False}
    sub = mod.MQTTSubscriber()
    # `mod.asyncio` is the real asyncio module, so this patch is process-wide.
    # Safe only because nothing else awaits wait_for while this block runs.
    with (
        patch.object(sub, "_load_config", new=AsyncMock(return_value=config)),
        patch("aiomqtt.Client", _FakeClient),
        patch.object(mod.asyncio, "wait_for", _wait_for),
    ):
        assert await sub.discover_topics(prefix="a/#", seconds=asked) == []
    assert timeouts == [listened]
    assert mod.MAX_DISCOVERY_SECONDS == 60
    assert sub._discovering is False


@pytest.mark.asyncio
async def test_a_concurrent_sniff_is_refused(client, auth_headers):
    with patch(
        "app.routes.livelink_admin.mqtt_subscriber.discover_topics",
        new=AsyncMock(side_effect=DiscoveryBusyError("A discovery run is already in progress")),
    ):
        resp = await client.post(URL, json={"prefix": "a/#"}, headers=auth_headers)
    # A 409 is the one the add-sensor form waits out and retries.
    assert resp.status_code == 409
    assert resp.json()["detail"] == "A discovery run is already in progress"


@pytest.mark.asyncio
async def test_the_busy_guard_raises_its_own_error():
    """The real guard, not a mock: the route's 409 hangs on this class."""
    from app.services import mqtt_subscriber as mod

    sub = mod.MQTTSubscriber()
    sub._discovering = True

    with pytest.raises(DiscoveryBusyError, match="already in progress"):
        await sub.discover_topics(prefix="a/#", seconds=1)
    # A refused run leaves the guard to the run that holds it.
    assert sub._discovering is True


@pytest.mark.asyncio
async def test_any_other_runtime_error_is_a_502_not_a_retryable_409(client, auth_headers):
    """aiomqtt raises a RuntimeError of its own. It used to read as busy, so the
    add-sensor form waited 12 s on it, and a bare 500 would lose the reason."""
    with patch(
        "app.routes.livelink_admin.mqtt_subscriber.discover_topics",
        new=AsyncMock(side_effect=RuntimeError("Request id 7 is already pending")),
    ):
        resp = await client.post(URL, json={"prefix": "a/#"}, headers=auth_headers)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "MQTT listen failed: Request id 7 is already pending"


@pytest.mark.asyncio
async def test_non_admins_are_refused(client, non_admin_headers):
    resp = await client.post(URL, json={"prefix": "a/#"}, headers=non_admin_headers)
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_topic_cap_and_payload_truncation():
    """Unit-level: the collector itself must bound what it keeps."""
    from app.services.mqtt_subscriber import _DiscoveryCollector

    c = _DiscoveryCollector(max_topics=2, max_sample=4)
    c.observe("a", b"0123456789")
    c.observe("b", b"xy")
    c.observe("c", b"z")
    assert len(c.results()) == 2
    assert c.results()[0]["sample"] == "0123"


def test_collector_keeps_one_sample_per_topic():
    from app.services.mqtt_subscriber import _DiscoveryCollector

    c = _DiscoveryCollector(max_topics=10, max_sample=16)
    c.observe("a", b"first")
    c.observe("a", b"second")
    assert len(c.results()) == 1
    assert c.results()[0]["sample"] == "first"


# ---------------------------------------------------------------------------
# B-4: a run that can't happen says why
# ---------------------------------------------------------------------------

_MQTT = {
    "livelink_mqtt_enabled": "true",
    "livelink_mqtt_broker_host": "mqtt.example.com",
    "livelink_mqtt_broker_port": "1883",
    "livelink_mqtt_username": "",
    "livelink_mqtt_password": "",
}


@pytest.fixture
def subscriber_db(test_sessionmaker):
    """`_get_config` opens its own session; point it at the test database."""
    with (
        patch("app.services.mqtt_subscriber.AsyncSessionLocal", test_sessionmaker),
        patch("app.services.mqtt_subscriber.load_household_zone", new=AsyncMock()),
    ):
        yield


@pytest.mark.asyncio
async def test_discovery_with_mqtt_off_is_503_saying_so(
    client, auth_headers, db_session, keep_rows, subscriber_db
):
    """It used to answer 200 with no topics, which reads as "nothing is publishing".

    503, not 409: the add-sensor form retries a 409, and asking again won't
    turn MQTT on."""
    await seed_rows(db_session, keep_rows, {**_MQTT, "livelink_mqtt_enabled": "false"})

    resp = await client.post(URL, json={"prefix": "a/#", "seconds": 1}, headers=auth_headers)

    assert resp.status_code == 503, resp.text
    assert "MQTT is off" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_discovery_with_no_broker_host_is_503_saying_so(
    client, auth_headers, db_session, keep_rows, subscriber_db
):
    await seed_rows(db_session, keep_rows, {**_MQTT, "livelink_mqtt_broker_host": ""})

    resp = await client.post(URL, json={"prefix": "a/#", "seconds": 1}, headers=auth_headers)

    assert resp.status_code == 503, resp.text
    assert "broker host" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_discovery_with_an_unreadable_password_is_503_saying_so(
    client, auth_headers, db_session, keep_rows, subscriber_db
):
    """Optional credential, so None would mean "connect anonymously". It stops
    with the re-enter advice instead, and never opens a connection.

    Regression guard for T9's B-4 change (green on 9e7b0e8e, red before it)."""
    await seed_rows(
        db_session,
        keep_rows,
        {**_MQTT, "livelink_mqtt_password": unreadable_ciphertext("livelink_mqtt_password")},
    )

    with patch("aiomqtt.Client") as mqtt_client:
        resp = await client.post(URL, json={"prefix": "a/#", "seconds": 1}, headers=auth_headers)

    assert resp.status_code == 503, resp.text
    assert reenter_message("MQTT password") in resp.json()["detail"]
    mqtt_client.assert_not_called()


@pytest.mark.asyncio
async def test_a_broker_that_refuses_is_502_with_its_message(
    client, auth_headers, db_session, keep_rows, subscriber_db
):
    """aiomqtt's error isn't a RuntimeError, so it used to escape the route as a 500."""
    import aiomqtt

    await seed_rows(db_session, keep_rows, _MQTT)

    class _Refused:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            raise aiomqtt.MqttError("[code:5] Connection refused: not authorised")

        async def __aexit__(self, *_exc) -> bool:
            return False

    with patch("aiomqtt.Client", _Refused):
        resp = await client.post(URL, json={"prefix": "a/#", "seconds": 1}, headers=auth_headers)

    assert resp.status_code == 502, resp.text
    assert "Connection refused: not authorised" in resp.json()["detail"]
    # The guard is released, so the next run isn't refused as "in progress".
    from app.services.mqtt_subscriber import mqtt_subscriber

    assert mqtt_subscriber._discovering is False
