"""The "on your network" check holds when the document is sent (D2, D2b, D4b).

A document that passed consent by being local goes to an address that is
checked as local at send time, through a client that ignores the proxy env.
The resolver is the ``_resolve`` seam. The endpoint is an
``httpx.MockTransport`` behind a spy on the ``httpx.AsyncClient`` constructor,
because a transport alone hides what the client was built with: httpx mounts
no env proxy when it's handed one. Nothing here touches DNS or the network.
"""

from __future__ import annotations

import asyncio
import io
import json
import socket
import ssl
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

import certifi
import httpcore
import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import Setting
from app.services import llm_client, read_budget
from app.services.document_reader_service import DOCUMENT_READING_SETTING
from app.services.llm_client import CheckedEndpoint
from app.services.read_budget import ReadTimedOutError
from app.services.settings_service import SettingsService
from tests._keep_rows import Keep

pytestmark = pytest.mark.asyncio

URL_SETTING = llm_client.LLM_BASE_URL_SETTING
KEY_SETTING = llm_client.LLM_API_KEY_SETTING
LAN = "http://ollama.lan:11434/v1"
PUBLIC = "93.184.216.34"
PNG = b"\x89PNG\r\n\x1a\nfake"
ANSWER = '{"country": "FR", "A": "AB-123-CD", "D1": "Renault"}'


def _sockaddr(address: str) -> tuple[Any, ...]:
    """What ``getaddrinfo`` hands back for ``address``: IPv4 as ``(host, port)``,
    IPv6 as ``(host, port, flowinfo, scope_id)`` with the scope out of the host
    (``fe80::1%2`` comes back as ``("fe80::1", 0, 0, 2)``)."""
    if ":" not in address:
        return (address, 0)
    host, _, scope = address.partition("%")
    return (host, 0, 0, int(scope or 0))


def _infos(*addresses: str) -> list[tuple[Any, ...]]:
    return [
        (
            socket.AF_INET6 if ":" in address else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            _sockaddr(address),
        )
        for address in addresses
    ]


class Resolver:
    """Answers ``_resolve`` from ``answers`` and logs every name it's asked."""

    def __init__(self) -> None:
        self.answers: dict[str, list[str]] = {}
        self.calls: list[str] = []

    def __call__(self, name: str, *_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        self.calls.append(name)
        answer = self.answers.get(name)
        if answer is None:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return _infos(*answer)


@dataclass
class Server:
    """What the model's side saw."""

    #: The kwargs of every ``httpx.AsyncClient`` the code built.
    clients: list[dict[str, Any]] = field(default_factory=list)
    #: Every request handed to the transport, failed ones included.
    attempts: list[httpx.Request] = field(default_factory=list)
    #: The requests that got an answer.
    requests: list[httpx.Request] = field(default_factory=list)
    #: Raised instead of answering, by the request's host.
    fail: dict[str, Exception] = field(default_factory=dict)


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    llm_client.clear_locality_cache()
    yield
    llm_client.clear_locality_cache()


@pytest.fixture
def resolver(monkeypatch: pytest.MonkeyPatch) -> Resolver:
    fake = Resolver()
    monkeypatch.setattr(llm_client, "_resolve", fake)
    return fake


@pytest.fixture
def server() -> Iterator[Server]:
    seen = Server()
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen.attempts.append(request)
        failure = seen.fail.get(request.url.host)
        if failure is not None:
            raise failure
        seen.requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": ANSWER}}]})

    def make(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        seen.clients.append(kwargs)
        return real(*args, transport=httpx.MockTransport(handler), **kwargs)

    with patch("httpx.AsyncClient", side_effect=make):
        yield seen


@pytest_asyncio.fixture
async def llm_rows(db_session: AsyncSession, keep_rows: Keep) -> AsyncIterator[AsyncSession]:
    await keep_rows(
        URL_SETTING,
        KEY_SETTING,
        llm_client.LLM_MODEL_SETTING,
        llm_client.LLM_VISION_MODEL_SETTING,
        DOCUMENT_READING_SETTING,
    )
    yield db_session


async def _put(db: AsyncSession, values: dict[str, str]) -> None:
    for key, value in values.items():
        row = await db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value=value, category="integrations"))
        else:
            row.value = value
    await db.commit()


async def _read(db: AsyncSession, endpoint: CheckedEndpoint | None) -> str:
    return await llm_client.vision_completion(
        db, system="s", user_text="u", images=[(PNG, "image/png")], endpoint=endpoint
    )


def _consent_detail(base_url: str) -> dict[str, str]:
    return {
        "code": llm_client.VISION_CONSENT_REQUIRED,
        "host": llm_client.endpoint_host(base_url) or "",
        "endpoint": llm_client.endpoint_id(base_url),
    }


class TestPinnedSend:
    async def test_a_name_that_rebinds_public_after_the_check_sends_nothing(
        self, llm_rows, resolver, server
    ):
        """(1) Private when consent looked, public when the POST would go."""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        checked = await llm_client.require_vision_consent(llm_rows, approved_endpoint=None)
        assert checked == CheckedEndpoint(LAN, local_only=True)

        resolver.answers["ollama.lan"] = [PUBLIC]
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, checked)
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(LAN)
        assert server.attempts == []
        # Looked up again at send time, not read from the cache.
        assert resolver.calls == ["ollama.lan", "ollama.lan"]

    async def test_a_local_name_is_posted_to_the_address_that_was_checked(
        self, llm_rows, resolver, server
    ):
        """(2) The address in the URL, the name in Host, the key along with it."""
        await _put(llm_rows, {URL_SETTING: LAN, KEY_SETTING: "sk-local"})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        assert await _read(llm_rows, CheckedEndpoint(LAN, local_only=True)) == ANSWER
        [request] = server.requests
        assert str(request.url) == "http://192.168.1.20:11434/v1/chat/completions"
        assert request.headers["host"] == "ollama.lan:11434"
        assert request.headers["authorization"] == "Bearer sk-local"
        assert "sni_hostname" not in request.extensions

    async def test_a_local_address_literal_is_never_looked_up(self, llm_rows, resolver, server):
        """(2) A literal is its own pin."""
        literal = "http://192.168.1.20:11434/v1"
        await _put(llm_rows, {URL_SETTING: literal})
        await _read(llm_rows, CheckedEndpoint(literal, local_only=True))
        [request] = server.requests
        assert str(request.url) == f"{literal}/chat/completions"
        assert request.headers["host"] == "192.168.1.20:11434"
        assert resolver.calls == []

    async def test_https_keeps_the_name_for_tls(self, llm_rows, resolver, server):
        """(3) The certificate is checked against the name, not the address."""
        url = "https://ollama.lan/v1"
        await _put(llm_rows, {URL_SETTING: url})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        await _read(llm_rows, CheckedEndpoint(url, local_only=True))
        [request] = server.requests
        assert str(request.url) == "https://192.168.1.20/v1/chat/completions"
        assert request.extensions["sni_hostname"] == "ollama.lan"
        assert request.headers["host"] == "ollama.lan"

    async def test_an_ipv6_address_goes_in_brackets(self, llm_rows, resolver, server):
        """(4)"""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["fd00::5"]
        await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        [request] = server.requests
        assert str(request.url) == "http://[fd00::5]:11434/v1/chat/completions"
        assert request.headers["host"] == "ollama.lan:11434"

    @pytest.mark.parametrize(
        "base_url", [LAN, "http://192.168.1.20:11434/v1"], ids=["name", "literal"]
    )
    async def test_a_local_send_ignores_the_proxy_env_but_keeps_the_ca_env(
        self,
        llm_rows,
        resolver,
        server,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        base_url: str,
    ):
        """(5) A proxy would carry the document wherever it is. A private CA set
        through SSL_CERT_FILE still has to verify the endpoint."""
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.setenv(name, "http://proxy.invalid:3128")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        pem = _first_certificate()
        bundle = tmp_path / "ca.pem"
        bundle.write_text(pem)
        monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
        monkeypatch.delenv("SSL_CERT_DIR", raising=False)
        await _put(llm_rows, {URL_SETTING: base_url})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]

        await _read(llm_rows, CheckedEndpoint(base_url, local_only=True))
        [kwargs] = server.clients
        assert kwargs.get("trust_env") is False
        verify = kwargs.get("verify")
        assert isinstance(verify, ssl.SSLContext)
        assert verify.verify_mode == ssl.CERT_REQUIRED
        assert verify.check_hostname is True
        assert verify.get_ca_certs(binary_form=True) == [ssl.PEM_cert_to_DER_cert(pem)]

    async def test_an_approved_external_endpoint_goes_by_its_name(self, llm_rows, resolver, server):
        """(6) Control: the person said yes to it, so it goes as it always did."""
        url = "https://openrouter.ai/api/v1"
        await _put(llm_rows, {URL_SETTING: url, KEY_SETTING: "sk-or"})
        await _read(llm_rows, CheckedEndpoint(url, local_only=False))
        [request] = server.requests
        assert str(request.url) == f"{url}/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-or"
        assert "sni_hostname" not in request.extensions
        assert resolver.calls == []
        assert set(server.clients[0]) == {"timeout"}

    async def test_a_call_with_no_endpoint_is_unchanged(self, llm_rows, resolver, server):
        """(7) Control: Ask My Garage and the receipt text were never consent-gated."""
        await _put(llm_rows, {URL_SETTING: LAN})
        await llm_client.chat_completion(llm_rows, system="s", user="u")
        [request] = server.requests
        assert str(request.url) == f"{LAN}/chat/completions"
        assert resolver.calls == []
        assert set(server.clients[0]) == {"timeout"}

    async def test_one_public_address_among_private_ones_sends_nothing(
        self, llm_rows, resolver, server
    ):
        """(8)"""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["192.168.1.20", PUBLIC]
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(LAN)
        assert server.attempts == []

    @pytest.mark.parametrize(
        "refusal",
        [httpx.ConnectError("refused"), httpx.ConnectTimeout("no answer")],
        ids=["refused", "timed-out"],
    )
    async def test_dual_stack_moves_on_when_the_first_address_wont_connect(
        self, llm_rows, resolver, server, refusal: Exception
    ):
        """(9) ``localhost`` answers ::1 first; the model listens on IPv4 only."""
        url = "http://localhost:11434/v1"
        await _put(llm_rows, {URL_SETTING: url})
        resolver.answers["localhost"] = ["::1", "127.0.0.1"]
        server.fail["::1"] = refusal
        assert await _read(llm_rows, CheckedEndpoint(url, local_only=True)) == ANSWER
        assert [r.url.host for r in server.attempts] == ["::1", "127.0.0.1"]
        assert [r.url.host for r in server.requests] == ["127.0.0.1"]
        first, last = server.attempts
        assert first.extensions["timeout"]["connect"] == llm_client.PER_ADDRESS_CONNECT_SECONDS
        connect = last.extensions["timeout"]["connect"]
        assert llm_client.PER_ADDRESS_CONNECT_SECONDS < connect
        assert connect <= llm_client.CONNECT_TIMEOUT_SECONDS
        assert {r.headers["host"] for r in server.attempts} == {"localhost:11434"}

    async def test_a_failure_after_the_request_started_is_not_retried(
        self, llm_rows, resolver, server
    ):
        """(9) The POST may have reached the model: never replay it."""
        url = "http://localhost:11434/v1"
        await _put(llm_rows, {URL_SETTING: url})
        resolver.answers["localhost"] = ["::1", "127.0.0.1"]
        server.fail["::1"] = httpx.ReadError("connection reset")
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(url, local_only=True))
        assert exc.value.status_code == 502
        assert [r.url.host for r in server.attempts] == ["::1"]

    async def test_a_url_changed_to_a_public_one_since_consent_sends_nothing(
        self, llm_rows, resolver, server
    ):
        """(10) Consent passed the LAN URL; an admin has since saved a cloud URL
        and its key. The new URL is asked about, and nothing goes anywhere."""
        cloud = "https://llm.example.com/v1"
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        resolver.answers["llm.example.com"] = [PUBLIC]
        await _put(llm_rows, {URL_SETTING: cloud, KEY_SETTING: "sk-cloud"})
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(cloud)
        assert server.attempts == []

    async def test_a_url_changed_to_another_local_one_goes_there_with_its_own_key(
        self, llm_rows, resolver, server
    ):
        """(10) The new URL is checked as if new, it's local, and it gets the
        key saved with it, never the old one."""
        gpu = "http://gpu.lan:11434/v1"
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        resolver.answers["gpu.lan"] = ["192.168.1.30"]
        await _put(llm_rows, {URL_SETTING: gpu, KEY_SETTING: "sk-gpu"})
        await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        [request] = server.attempts
        assert str(request.url) == "http://192.168.1.30:11434/v1/chat/completions"
        assert request.headers["host"] == "gpu.lan:11434"
        assert request.headers["authorization"] == "Bearer sk-gpu"
        assert server.clients[0].get("trust_env") is False

    async def test_a_yes_to_one_external_endpoint_doesnt_cover_the_next(
        self, llm_rows, resolver, server
    ):
        """(10) D2b for an approved endpoint: no pin would catch this one, so the
        compare must. The person said yes to OpenRouter; the setting now says
        OpenAI."""
        approved = "https://openrouter.ai/api/v1"
        changed = "https://api.openai.com/v1"
        resolver.answers["api.openai.com"] = [PUBLIC]
        await _put(llm_rows, {URL_SETTING: changed, KEY_SETTING: "sk-openai"})
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(approved, local_only=False))
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(changed)
        assert server.attempts == []

    async def test_the_url_and_its_key_come_from_one_read(
        self, llm_rows, resolver, server, monkeypatch: pytest.MonkeyPatch, test_sessionmaker
    ):
        """An admin's save lands right after the send's settings read. Whatever
        that read saw, the address and the key it sends go together: the LAN
        box with the LAN key, never one URL with the other's key."""
        gpu = "http://gpu.lan:11434/v1"
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        resolver.answers["gpu.lan"] = ["192.168.1.30"]
        await _put(llm_rows, {URL_SETTING: LAN, KEY_SETTING: "sk-lan"})
        saved: list[str] = []
        async with test_sessionmaker() as request_db:
            real_execute = request_db.execute

            async def execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
                result = await real_execute(statement, *args, **kwargs)
                if not saved and _binds_any(statement, {URL_SETTING, KEY_SETTING}):
                    saved.append(gpu)
                    await _put(llm_rows, {URL_SETTING: gpu, KEY_SETTING: "sk-gpu"})
                return result

            monkeypatch.setattr(request_db, "execute", execute)
            await _read(request_db, CheckedEndpoint(LAN, local_only=True))
        assert saved == [gpu]
        [request] = server.requests
        assert (request.url.host, request.headers["authorization"]) == (
            "192.168.1.20",
            "Bearer sk-lan",
        )

    @pytest.mark.parametrize("row_held", [False, True], ids=["plain", "row-held"])
    async def test_a_save_from_another_session_is_seen_whole_at_send(
        self, llm_rows, resolver, server, test_sessionmaker, row_held: bool
    ):
        """Two real sessions: consent in the request's own, then another session
        commits a new URL and key. The send sees both, together. ``row-held`` is
        a request that already has the URL row loaded: the session hands that
        object back from its identity map on a row SELECT, old value and all."""
        gpu = "http://gpu.lan:11434/v1"
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        resolver.answers["gpu.lan"] = ["192.168.1.30"]
        await _put(llm_rows, {URL_SETTING: LAN, KEY_SETTING: "sk-lan"})
        async with test_sessionmaker() as request_db:
            held = await SettingsService.get(request_db, URL_SETTING) if row_held else None
            checked = await llm_client.require_vision_consent(request_db, approved_endpoint=None)
            assert checked == CheckedEndpoint(LAN, local_only=True)
            await _put(llm_rows, {URL_SETTING: gpu, KEY_SETTING: "sk-gpu"})
            await _read(request_db, checked)
            assert held is None or held.value == LAN  # still the old object
        [request] = server.requests
        assert str(request.url) == "http://192.168.1.30:11434/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-gpu"

    async def test_a_send_time_refusal_asks_up_front_next_time(self, llm_rows, resolver, server):
        """The cache said local and the send found otherwise: the next read
        gets the question before any OCR, not after it."""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        checked = await llm_client.require_vision_consent(llm_rows, approved_endpoint=None)
        resolver.answers["ollama.lan"] = [PUBLIC]
        with pytest.raises(HTTPException):
            await _read(llm_rows, checked)
        lookups = len(resolver.calls)

        with pytest.raises(HTTPException) as exc:
            await llm_client.require_vision_consent(llm_rows, approved_endpoint=None)
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(LAN)
        assert len(resolver.calls) == lookups  # answered from the cache
        assert server.attempts == []

    async def test_a_scoped_link_local_address_keeps_its_scope(self, llm_rows, resolver, server):
        """``fe80::`` means nothing without the interface: drop the scope and
        the connect goes nowhere."""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["fe80::1%2", "fe80::1%3"]
        await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        [request] = server.requests
        assert str(request.url) == "http://[fe80::1%2]:11434/v1/chat/completions"
        assert request.headers["host"] == "ollama.lan:11434"

    async def test_the_same_address_on_another_interface_is_its_own_target(
        self, llm_rows, resolver, server
    ):
        """``fe80::1%2`` and ``fe80::1%3`` are two boxes on two links. When the
        first won't connect, the second is tried, with its own scope."""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["fe80::1%2", "fe80::1%3"]
        server.fail["fe80::1%2"] = httpx.ConnectError("refused")
        assert await _read(llm_rows, CheckedEndpoint(LAN, local_only=True)) == ANSWER
        assert [str(request.url) for request in server.attempts] == [
            "http://[fe80::1%2]:11434/v1/chat/completions",
            "http://[fe80::1%3]:11434/v1/chat/completions",
        ]
        assert server.requests[0].headers["host"] == "ollama.lan:11434"

    async def test_a_yes_after_a_send_time_refusal_goes_by_name(self, llm_rows, resolver, server):
        """(11) Control: the answer to a send-time 409 (whose ``endpoint`` is
        ``endpoint_id``, as test 1 checks) sends by name, though the cache
        still says local and the name now resolves public."""
        await _put(llm_rows, {URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        assert await llm_client.is_local_endpoint(LAN)
        resolver.answers["ollama.lan"] = [PUBLIC]

        checked = await llm_client.require_vision_consent(
            llm_rows, approved_endpoint=llm_client.endpoint_id(LAN)
        )
        assert checked == CheckedEndpoint(LAN, local_only=False)
        await _read(llm_rows, checked)
        [request] = server.requests
        assert str(request.url) == f"{LAN}/chat/completions"

    async def test_a_name_that_no_longer_resolves_is_the_502(self, llm_rows, resolver, server):
        """(12) Unreachable, not a consent question."""
        await _put(llm_rows, {URL_SETTING: LAN})
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        assert exc.value.status_code == 502
        assert exc.value.detail == "LLM endpoint request failed"
        assert server.attempts == []

    async def test_a_resolver_slower_than_its_cap_is_the_502(
        self, llm_rows, server, monkeypatch: pytest.MonkeyPatch
    ):
        """(13)"""
        monkeypatch.setattr(llm_client, "RESOLVE_CAP_SECONDS", 0.3)
        release = _slow_resolver(monkeypatch)
        await _put(llm_rows, {URL_SETTING: LAN})
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            with pytest.raises(HTTPException) as exc:
                await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        finally:
            release.set()
        assert exc.value.status_code == 502
        assert loop.time() - started < 2.0
        assert server.attempts == []

    async def test_a_resolver_outlasting_the_reads_budget_is_read_timed_out(
        self, llm_rows, server, monkeypatch: pytest.MonkeyPatch
    ):
        """(13) Less left of the read than the cap: the read's own timeout.
        A real read arms its own timer for the same instant and either can
        win, so it isn't armed here: only the lookup's cap can fire."""
        deadline = time.monotonic() + 0.3
        monkeypatch.setattr(read_budget, "remaining", lambda: deadline - time.monotonic())
        release = _slow_resolver(monkeypatch)
        await _put(llm_rows, {URL_SETTING: LAN})
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            with pytest.raises(ReadTimedOutError):
                await _read(llm_rows, CheckedEndpoint(LAN, local_only=True))
        finally:
            release.set()
        assert loop.time() - started < 2.0
        assert server.attempts == []

    async def test_a_public_address_literal_is_refused_at_send(self, llm_rows, resolver, server):
        """Whatever the endpoint claims, a literal outside the house never goes."""
        literal = "http://8.8.8.8/v1"
        await _put(llm_rows, {URL_SETTING: literal})
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(literal, local_only=True))
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(literal)
        assert server.attempts == []
        assert resolver.calls == []

    async def test_a_url_with_no_host_is_never_local(self, llm_rows, resolver, server):
        """The answer the up-front check gives it too: the 409, and no lookup."""
        url = "http://:11434/v1"
        await _put(llm_rows, {URL_SETTING: url})
        with pytest.raises(HTTPException) as exc:
            await _read(llm_rows, CheckedEndpoint(url, local_only=True))
        assert exc.value.status_code == 409
        assert exc.value.detail == _consent_detail(url)
        assert server.attempts == []
        assert resolver.calls == []

    async def test_a_vision_call_must_say_where_it_may_go(self, llm_rows, server):
        """D4b: no default, so a document path can't forget its endpoint."""
        with pytest.raises(TypeError):
            await llm_client.vision_completion(  # pyright: ignore[reportCallIssue]  # the missing endpoint is the point
                llm_rows, system="s", user_text="u", images=[(PNG, "image/png")]
            )
        assert server.attempts == []


class _Network(httpcore.AsyncNetworkBackend):
    """A network where each host's TCP connect and TLS handshake take a set
    time, honouring the timeout httpcore hands each phase as the real backend
    does, and every reply comes ``reply_after`` seconds after it's asked for."""

    def __init__(self, phases: dict[str, tuple[float, float]], reply_after: float = 0.0) -> None:
        self.phases = phases
        self.reply_after = reply_after
        #: (host, seconds since the network was built) per TCP connect.
        self.connects: list[tuple[str, float]] = []
        self._loop = asyncio.get_running_loop()
        self._started = self._loop.time()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        self.connects.append((host, self._loop.time() - self._started))
        tcp, tls = self.phases.get(host, (0.0, 0.0))
        await _phase(tcp, timeout)
        return _Stream(tls, self.reply_after)

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> httpcore.AsyncNetworkStream:
        raise NotImplementedError

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


async def _phase(seconds: float, timeout: float | None) -> None:
    if timeout is not None and seconds > timeout:
        await asyncio.sleep(timeout)
        raise httpcore.ConnectTimeout("phase timed out")
    await asyncio.sleep(seconds)


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, tls: float, reply_after: float) -> None:
        self._tls = tls
        self._reply_after = reply_after
        body = json.dumps({"choices": [{"message": {"content": ANSWER}}]}).encode()
        self._reply = [
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        ]

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if self._reply_after:
            await asyncio.sleep(self._reply_after)
            self._reply_after = 0.0
        return self._reply.pop(0) if self._reply else b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        await _phase(self._tls, timeout)
        return self

    def get_extra_info(self, info: str) -> Any:
        return None


@contextmanager
def _on_network(network: _Network) -> Iterator[None]:
    """Every client the code builds talks to ``network`` through httpx's own
    transport and httpcore, so the connect and TLS phases and the trace hook
    are the real ones."""
    real = httpx.AsyncClient

    def make(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        transport = httpx.AsyncHTTPTransport()
        transport._pool = httpcore.AsyncConnectionPool(network_backend=network)
        return real(*args, transport=transport, **kwargs)

    with patch("httpx.AsyncClient", side_effect=make):
        yield


class TestConnectDeadline:
    async def test_a_tls_handshake_counts_against_the_address_cap(
        self, llm_rows, resolver, monkeypatch: pytest.MonkeyPatch
    ):
        """httpcore gives TCP and TLS the connect timeout each. A slow connect
        followed by a stalled handshake mustn't hold the next address back
        past its 0.8 s (httpcore's own timeouts alone would take 1.5 s)."""
        monkeypatch.setattr(llm_client, "PER_ADDRESS_CONNECT_SECONDS", 0.8)
        url = "https://ollama.lan/v1"
        await _put(llm_rows, {URL_SETTING: url})
        resolver.answers["ollama.lan"] = ["::1", "127.0.0.1"]
        network = _Network({"::1": (0.7, 10.0)})
        with _on_network(network):
            assert await _read(llm_rows, CheckedEndpoint(url, local_only=True)) == ANSWER
        assert [host for host, _ in network.connects] == ["::1", "127.0.0.1"]
        # Timed from the first connect, so the settings reads and the lookup don't count.
        assert network.connects[1][1] - network.connects[0][1] < 1.15

    async def test_a_slow_answer_after_the_request_went_out_is_waited_for(
        self, llm_rows, resolver, monkeypatch: pytest.MonkeyPatch
    ):
        """The address cap stops at the request going out. The model taking
        longer than that to answer is the model thinking: no cut, no replay."""
        monkeypatch.setattr(llm_client, "PER_ADDRESS_CONNECT_SECONDS", 0.3)
        url = "http://localhost:11434/v1"
        await _put(llm_rows, {URL_SETTING: url})
        resolver.answers["localhost"] = ["::1", "127.0.0.1"]
        network = _Network({}, reply_after=0.8)
        with _on_network(network):
            assert await _read(llm_rows, CheckedEndpoint(url, local_only=True)) == ANSWER
        assert [host for host, _ in network.connects] == ["::1"]


class TestThroughARoute:
    async def test_a_certificate_photo_reaches_the_client_pinned(
        self, client: AsyncClient, auth_headers, llm_rows, resolver, server
    ):
        """(14) The route's read keeps its endpoint all the way to httpx."""
        await _put(llm_rows, {DOCUMENT_READING_SETTING: "true", URL_SETTING: LAN})
        resolver.answers["ollama.lan"] = ["192.168.1.20"]
        r = await client.post(
            "/api/registration-certificate/parse",
            headers=auth_headers,
            files={"file": ("cg.jpg", _jpeg(), "image/jpeg")},
        )
        assert r.status_code == 200, r.text
        assert r.json()["source"] == "llm"
        [request] = server.attempts
        assert str(request.url) == "http://192.168.1.20:11434/v1/chat/completions"
        assert request.headers["host"] == "ollama.lan:11434"
        assert server.clients[0].get("trust_env") is False


def _binds_any(statement: Any, keys: set[str]) -> bool:
    """Whether a statement's bound values name any of ``keys``."""
    compiled = getattr(statement, "compile", None)
    if compiled is None:
        return False
    found: set[Any] = set()
    for value in compiled().params.values():
        found.update(value if isinstance(value, list | tuple) else [value])
    return bool(found & keys)


def _first_certificate() -> str:
    """One CA certificate out of certifi's bundle, as PEM."""
    end = "-----END CERTIFICATE-----"
    text = Path(certifi.where()).read_text()
    start = text.index("-----BEGIN CERTIFICATE-----")
    return text[start : text.index(end, start) + len(end)] + "\n"


def _slow_resolver(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """A ``_resolve`` that hangs until the returned event is set (5 s at most),
    then answers a local address."""
    release = threading.Event()

    def slow(_name: str, *_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        release.wait(5)
        return _infos("192.168.1.20")

    monkeypatch.setattr(llm_client, "_resolve", slow)
    return release


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (400, 300), (240, 240, 240)).save(buffer, format="JPEG")
    return buffer.getvalue()
