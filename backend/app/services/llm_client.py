"""Shared OpenAI-compatible chat client for opt-in LLM features.

Reads ``llm_base_url``, ``llm_model``, and ``llm_api_key`` from settings.
Used by fuel receipt parse, Ask My Garage and, with ``vision_completion``,
the document reader (#211): the same ``/chat/completions`` endpoint, with
the images of a document sent as ``image_url`` parts, to the model named by
``llm_vision_model`` (or ``llm_model`` when blank). Nothing here decides
whether a feature is on; the services check their own flag first.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import ipaddress
import json
import logging
import re
import socket
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import read_budget
from app.services.read_budget import ReadTimedOutError
from app.services.settings_service import SecretUnreadableError, SettingsService, reenter_message
from app.utils.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
#: Opening the connection gets this long at most. Past it the endpoint is
#: down or unreachable, which a longer wait won't fix.
CONNECT_TIMEOUT_SECONDS = 10.0
#: A local endpoint's name is looked up again when a document is sent; past
#: this long it counts as unreachable.
RESOLVE_CAP_SECONDS = 5.0
#: With more than one address, each but the last gets this long to connect.
PER_ADDRESS_CONNECT_SECONDS = 2.0
DEFAULT_MODEL = "llama3.2"

#: The settings keys the client reads (and the settings route validates).
LLM_BASE_URL_SETTING = "llm_base_url"
LLM_MODEL_SETTING = "llm_model"
LLM_API_KEY_SETTING = "llm_api_key"
LLM_VISION_MODEL_SETTING = "llm_vision_model"
LLM_PRESET_SETTING = "llm_provider_preset"
#: What the settings card may store in ``llm_provider_preset``: a hint for
#: the UI, never read by the client itself.
LLM_PROVIDER_PRESETS: tuple[str, ...] = ("custom", "openrouter", "ollama", "openai")

#: Sent when the endpoint is OpenRouter, which asks apps to identify
#: themselves this way (both headers are optional and ignored elsewhere).
OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://github.com/homelabforge/mygarage",
    "X-Title": "MyGarage",
}


#: The 409 code a document read answers with when the vision model sits
#: outside the household's network and the request carries no consent.
VISION_CONSENT_REQUIRED = "vision_consent_required"

#: The person's yes, as the request carries it back: the ``endpoint`` of the
#: 409 they answered. A yes to one endpoint is no yes to another, so a change
#: of ``llm_base_url`` between the question and the answer asks again.
ApprovedEndpoint = Annotated[
    str | None,
    Query(
        max_length=64,
        description=(
            "The `endpoint` of the 409 `vision_consent_required` the person said yes to: "
            "consent to send the document to that model outside the network"
        ),
    ),
]


@dataclass(frozen=True)
class CheckedEndpoint:
    """Where consent said a document may go, as ``require_vision_consent``
    hands it back: ``base_url``, and ``local_only`` when it passed by being on
    the network rather than by the person's yes. A ``local_only`` send only
    connects to addresses that are still local when it's sent."""

    base_url: str
    local_only: bool


@dataclass(frozen=True)
class PinnedTarget:
    """One checked address a ``local_only`` send may POST to: the URL with the
    address for the name, and the ``Host`` header and TLS name that keep it."""

    url: httpx.URL
    headers: dict[str, str]
    extensions: dict[str, Any]


#: Carrier-grade NAT space: Tailscale hands out addresses from it.
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")
#: The only ranges that count as the household's network. A list, not
#: ``is_private``: that one also takes NAT64, 6to4, Teredo, benchmarking and
#: documentation space, and some of those land on a public IPv4.
_LOCAL_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    _SHARED_ADDRESS_SPACE,
    ipaddress.ip_network("0.0.0.0/32"),  # Linux connects this to the host itself
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("::/128"),
)
#: A base URL's locality, believed for five minutes before it is looked up again.
_locality_cache: TTLCache[str, bool] = TTLCache(ttl_seconds=300.0, max_size=32)


def clear_locality_cache() -> None:
    """Forget every cached locality answer (tests, and a settings change)."""
    _locality_cache.clear()


def endpoint_id(base_url: str) -> str:
    """What a 409 names an endpoint by and its answer carries back: a digest
    of the base URL, so a credential in the URL isn't handed to the page."""
    return hashlib.sha256(base_url.encode()).hexdigest()[:32]


def endpoint_host(base_url: str) -> str | None:
    """The host of ``base_url``, without port or credentials."""
    try:
        return urlparse(base_url.strip()).hostname
    except ValueError:
        return None


def _is_address_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return True


def _is_local_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in network for network in _LOCAL_NETWORKS)


def _resolve(name: str) -> list[tuple[Any, ...]]:
    """``getaddrinfo`` for one endpoint name.

    Its own seam so a test can answer for the endpoint without patching
    ``socket.getaddrinfo`` for the whole process, which the database driver
    resolves its own host through.
    """
    return socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)


def _host_is_local(host: str) -> bool:
    """Blocking: an address literal is classified as is; every name is
    resolved, ``ollama``, ``localhost`` and ``*.local`` included, and is local
    only when EVERY address it resolves to is. A name that does not resolve
    is external: fail closed."""
    if _is_address_literal(host):
        return _is_local_address(host)
    name = host.rstrip(".").lower()
    if not name:
        return False
    # No trusting a name by its shape: a search domain can turn ``ollama``
    # into a public host, and ``.local`` is whatever the resolver says.
    try:
        infos = _resolve(name)
    except OSError, UnicodeError:
        return False
    addresses = {str(info[4][0]) for info in infos}
    return bool(addresses) and all(_is_local_address(a) for a in addresses)


async def is_local_endpoint(base_url: str) -> bool:
    """Whether the endpoint sits on the household's own network: loopback,
    RFC 1918, link-local, IPv6 ULA, 100.64.0.0/10 or unspecified addresses
    (``_LOCAL_NETWORKS``), so ``host.docker.internal``, a ``*.lan`` name and a
    Tailscale address all count. A name counts by what it resolves to, never
    by its shape, so ``ollama`` or ``nas.local`` is local only when it
    resolves to such addresses. Cached per base URL."""
    cached = _locality_cache.get(base_url)
    if cached is not None:
        return cached
    host = endpoint_host(base_url)
    local = False if not host else await asyncio.to_thread(_host_is_local, host)
    _locality_cache.put(base_url, local)
    return local


async def require_vision_consent(
    db: AsyncSession, *, approved_endpoint: str | None
) -> CheckedEndpoint:
    """Where a document may go, or 409 ``vision_consent_required`` when the
    endpoint is outside the network and the person has not said yes to it;
    nothing is sent before it. The 409 names the ``host`` for the question and
    the ``endpoint`` the answer carries back (``approved_endpoint``); a yes to
    the URL before a settings change is no yes to the one after it. Pass the
    result to ``vision_completion`` / ``chat_completion``: the send checks it
    against the setting again and, when it passed by being local, the address."""
    return await _checked(await _base_url(db), approved_endpoint)


async def _checked(base_url: str, approved_endpoint: str | None) -> CheckedEndpoint:
    """``require_vision_consent`` for a URL already read."""
    # Not a secret: every 409 hands it out, so a plain compare. A yes wins
    # over a cached "local", so the answer to a send-time 409 goes by name.
    if approved_endpoint == endpoint_id(base_url):
        return CheckedEndpoint(base_url, local_only=False)
    if await is_local_endpoint(base_url):
        return CheckedEndpoint(base_url, local_only=True)
    raise _consent_required(base_url)


def _consent_required(base_url: str) -> HTTPException:
    """The 409 that asks the person about sending to ``base_url``."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": VISION_CONSENT_REQUIRED,
            "host": endpoint_host(base_url) or "",
            "endpoint": endpoint_id(base_url),
        },
    )


def is_http_url(value: str) -> bool:
    """Whether ``value`` is an absolute http(s) URL with a host."""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


async def setting(db: AsyncSession, key: str, default: str = "") -> str:
    row = await SettingsService.get(db, key)
    return (row.value if row and row.value is not None else default) or default


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from an LLM response, tolerating surrounding prose."""
    text = text.strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        # JSONDecodeError is a ValueError, and so is an int past 4300 digits.
        pass
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="LLM response did not contain a JSON object",
        )
    try:
        data = json.loads(match.group(0))
    except ValueError as err:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="LLM response JSON was invalid",
        ) from err
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="LLM response JSON must be an object",
        )
    return data


def is_openrouter(base_url: str) -> bool:
    """Whether the configured endpoint is OpenRouter."""
    return "openrouter.ai" in base_url.lower()


async def _base_url(db: AsyncSession) -> str:
    """The configured base URL, trailing slash trimmed."""
    return (await setting(db, LLM_BASE_URL_SETTING, DEFAULT_BASE_URL)).rstrip("/")


async def _endpoint(
    db: AsyncSession, endpoint: CheckedEndpoint | None
) -> tuple[str, dict[str, str], bool]:
    """The base URL to call (trailing slash trimmed), the request headers, and
    whether the send must be pinned to checked local addresses.

    The URL and the key come from one statement, so one snapshot: a save
    lands wholly before it or wholly after it, and a key always goes with the
    URL it was saved with. With an ``endpoint``, a URL that no longer matches
    it is checked as if new (a yes doesn't carry over): local goes pinned
    there, anything else is the 409 for it. Without one (Ask My Garage,
    receipts, the connection test) it's the setting as is."""
    rows = await SettingsService.read_together(db, LLM_BASE_URL_SETTING, LLM_API_KEY_SETTING)
    url_row = rows.get(LLM_BASE_URL_SETTING)
    base_url = ((url_row.value if url_row is not None else None) or DEFAULT_BASE_URL).rstrip("/")
    try:
        # Optional: a blank key calls without auth, so an unreadable one must stop
        # here rather than read as blank (R1-M1).
        api_key = SettingsService.secret_of(rows.get(LLM_API_KEY_SETTING)) or ""
    except SecretUnreadableError as err:
        logger.error("LLM call refused: the stored %s can't be decrypted", err.key)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=reenter_message("LLM API key"),
        ) from err
    local_only = False
    if endpoint is not None:
        local_only = endpoint.local_only
        if endpoint.base_url.rstrip("/") != base_url:
            local_only = (await _checked(base_url, approved_endpoint=None)).local_only
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if is_openrouter(base_url):
        headers.update(OPENROUTER_HEADERS)
    return base_url, headers, local_only


def _endpoint_failed(err: Exception) -> HTTPException:
    """The 502 for a transport or HTTP failure, logged."""
    logger.error("LLM chat completion HTTP error: %s", str(err) or type(err).__name__)
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="LLM endpoint request failed",
    )


def _out_of_time(err: Exception, *, cap: float, own_cap: float, left: float) -> ReadTimedOutError:
    """The read's timeout for a model call that ran out of time inside a budget, logged."""
    # The cap's own timer raises a TimeoutError with no text; then the line just ends.
    why = f": {err}" if str(err) else ""
    if left > own_cap:
        logger.warning("LLM call took longer than its %g s cap%s", own_cap, why)
    else:
        logger.warning("LLM call ran out of the read's budget after %.1f s%s", cap, why)
    return ReadTimedOutError("The model didn't answer inside the read's budget")


def _refused_at_send(base_url: str) -> HTTPException:
    """The send-time 409. The cache hears it too, so the next read is asked
    up front instead of after its OCR."""
    _locality_cache.put(base_url, False)
    return _consent_required(base_url)


def _connect_host(sockaddr: tuple[Any, ...]) -> str:
    """A resolver answer as a host to connect to. A nonzero IPv6 scope stays
    on as ``%scope``, the way AnyIO keeps it: ``fe80::`` without its
    interface goes nowhere."""
    host = str(sockaddr[0])
    if len(sockaddr) == 4 and sockaddr[3]:
        return f"{host.split('%', 1)[0]}%{sockaddr[3]}"
    return host


async def _pinned_targets(base_url: str) -> list[PinnedTarget]:
    """Where a ``local_only`` send may connect, looked up now: one target per
    address, in the resolver's order.

    The name is resolved again, never from the cache, and EVERY address must
    be local or nothing is sent: the 409 asks about it as if it were new. An
    address literal is its own only target. A name that doesn't resolve, or
    not inside ``RESOLVE_CAP_SECONDS``, is the endpoint being unreachable: the
    502, or the read's timeout when what ran out was the read's budget."""
    try:
        url = httpx.URL(f"{base_url}/chat/completions")
    except httpx.InvalidURL as err:
        raise _endpoint_failed(err) from err
    if _is_address_literal(url.host):
        if not _is_local_address(url.host):
            raise _refused_at_send(base_url)
        return [PinnedTarget(url, {}, {})]
    name = url.raw_host.decode("ascii")
    if not name:
        raise _refused_at_send(base_url)
    left = read_budget.remaining()
    cap = RESOLVE_CAP_SECONDS if left is None else min(RESOLVE_CAP_SECONDS, left)
    timer = asyncio.timeout(cap)
    try:
        async with timer:
            infos = await asyncio.to_thread(_resolve, name)
    except TimeoutError as err:
        if not timer.expired():
            raise
        if left is not None and left <= RESOLVE_CAP_SECONDS:
            logger.warning("The LLM endpoint's name didn't resolve inside the read's budget")
            raise ReadTimedOutError(
                "The model's name didn't resolve inside the read's budget"
            ) from err
        raise _endpoint_failed(err) from err
    except (OSError, UnicodeError) as err:
        raise _endpoint_failed(err) from err
    addresses = list(dict.fromkeys(_connect_host(info[4]) for info in infos))
    if not addresses:
        raise _endpoint_failed(OSError(f"{name} resolved to no address"))
    if not all(_is_local_address(address) for address in addresses):
        # Local when consent looked, not now: the page asks, so say why here.
        logger.warning("Didn't send to %s: it no longer resolves to household addresses only", name)
        raise _refused_at_send(base_url)
    # The name stays in Host (a reverse proxy routes on it) and in TLS, so
    # the certificate is still checked against it.
    headers = {"Host": url.netloc.decode("ascii")}
    extensions: dict[str, Any] = {"sni_hostname": name} if url.scheme == "https" else {}
    return [PinnedTarget(url.copy_with(host=address), headers, extensions) for address in addresses]


async def _post_pinned(
    client: httpx.AsyncClient,
    targets: list[PinnedTarget],
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    cap: float,
    connect: float,
) -> httpx.Response:
    """POST to each target in turn, moving on only when the connection
    couldn't be made, so nothing went out yet: a POST is never replayed.
    One connect deadline for all of them; each but the last gets
    ``PER_ADDRESS_CONNECT_SECONDS`` of it, so a dead ``::1`` costs 2 s, not 10."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + connect
    last = len(targets) - 1
    for index, target in enumerate(targets):
        now = loop.time()
        allowance = deadline - now
        if index != last:
            allowance = min(PER_ADDRESS_CONNECT_SECONDS, allowance)
        try:
            return await _post_to_address(
                client,
                target,
                until=now + allowance,
                allowance=allowance,
                headers=headers,
                payload=payload,
                cap=cap,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as err:
            if index == last or deadline <= loop.time():
                raise
            logger.debug(
                "LLM endpoint %s didn't connect (%s); trying its next address",
                target.url.host,
                type(err).__name__,
            )
    raise ValueError("_post_pinned needs at least one target")


async def _post_to_address(
    client: httpx.AsyncClient,
    target: PinnedTarget,
    *,
    until: float,
    allowance: float,
    headers: dict[str, str],
    payload: dict[str, Any],
    cap: float,
) -> httpx.Response:
    """One address, connected by ``until`` (loop time) or ``httpx.ConnectTimeout``.

    httpcore gives TCP and TLS the connect timeout each, so the deadline is
    our own timer, TLS included. It's called off when the request starts
    going out (httpcore's ``send_request_headers`` trace event); from then on
    the whole call's timer covers the model, and a failure is the request's,
    never a reason to try the next address.
    """
    attempt = asyncio.timeout_at(until)
    sending = False

    async def trace(event: str, _info: dict[str, Any]) -> None:
        nonlocal sending
        if event.endswith("send_request_headers.started"):
            sending = True
            if not attempt.expired():
                attempt.reschedule(None)

    try:
        async with attempt:
            return await client.post(
                target.url,
                headers={**headers, **target.headers},
                json=payload,
                timeout=httpx.Timeout(cap, connect=allowance),
                extensions={**target.extensions, "trace": trace},
            )
    except TimeoutError as err:
        if not attempt.expired():
            raise
        if sending:
            # Ran out just as the request started out: it may have gone, so no retry.
            raise httpx.WriteTimeout("The request ran out of time going out") from err
        raise httpx.ConnectTimeout(f"{target.url.host} didn't connect in time") from err


def _client(timeout: httpx.Timeout, *, pinned: bool) -> httpx.AsyncClient:
    """The client for one call. A pinned one ignores the proxy env, since a
    proxy would take the document wherever it is, but keeps the CA env, so an
    endpoint signed by a private CA (``SSL_CERT_FILE``) still verifies."""
    if not pinned:
        return httpx.AsyncClient(timeout=timeout)
    return httpx.AsyncClient(
        timeout=timeout, trust_env=False, verify=httpx.create_ssl_context(trust_env=True)
    )


async def _post_chat(
    db: AsyncSession, payload: dict[str, Any], *, timeout: float, endpoint: CheckedEndpoint | None
) -> str:
    """POST ``/chat/completions`` and return the assistant message content.

    Every failure is a 502 with a sentence the caller can show: the endpoint
    is the operator's, and a 4xx from it (a wrong key, a model the endpoint
    does not have) is still not the user's fault. ``timeout`` bounds the whole
    request, not each read. Inside a document read's budget the call gets only
    the time left, and running out of it is ``ReadTimedOutError`` instead;
    a connect timeout is still the 502, since that's the endpoint being down.
    An ``endpoint`` that passed consent by being local is sent pinned
    (``_pinned_targets``), or not at all.
    """
    base_url, headers, local_only = await _endpoint(db, endpoint)
    targets = await _pinned_targets(base_url) if local_only else None
    # Measured after the settings read and the lookup, so the time they took counts.
    left = read_budget.remaining()
    cap = timeout
    if left is not None:
        if left < read_budget.MIN_MODEL_SECONDS:
            logger.warning("Skipped the LLM call: only %.1f s left of the read's budget", left)
            raise ReadTimedOutError(
                f"Only {left:.1f} s left of the read's budget for the model call"
            )
        cap = min(timeout, left)
    connect = min(CONNECT_TIMEOUT_SECONDS, cap)
    # httpx's timeouts are per phase, so a reply that trickles in never trips
    # them; the asyncio timer bounds the whole thing.
    timer = asyncio.timeout(cap)
    try:
        async with timer:
            async with _client(
                httpx.Timeout(cap, connect=connect), pinned=targets is not None
            ) as client:
                if targets is None:
                    response = await client.post(
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                else:
                    response = await _post_pinned(
                        client, targets, headers=headers, payload=payload, cap=cap, connect=connect
                    )
                response.raise_for_status()
                body = response.json()
    except TimeoutError as err:
        if not timer.expired():
            raise
        if left is None:
            raise _endpoint_failed(err) from err
        raise _out_of_time(err, cap=cap, own_cap=timeout, left=left) from err
    except httpx.ConnectTimeout as err:
        raise _endpoint_failed(err) from err
    except httpx.TimeoutException as err:
        if left is None:
            raise _endpoint_failed(err) from err
        raise _out_of_time(err, cap=cap, own_cap=timeout, left=left) from err
    except httpx.HTTPError as err:
        raise _endpoint_failed(err) from err

    try:
        return str(body["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError) as err:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unexpected LLM response shape",
        ) from err


async def chat_completion(
    db: AsyncSession,
    *,
    system: str,
    user: str,
    temperature: float = 0,
    timeout: float = 60.0,
    max_tokens: int | None = None,
    endpoint: CheckedEndpoint | None = None,
) -> str:
    """A text-only completion with ``llm_model``. A document's text passes the
    ``endpoint`` that ``require_vision_consent`` approved, as for a vision call,
    and its prompt's ``max_tokens``; without one the endpoint's default holds.
    No ``endpoint`` (Ask My Garage, receipts) calls the setting as always."""
    model = await setting(db, LLM_MODEL_SETTING, DEFAULT_MODEL)
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    return await _post_chat(db, payload, timeout=timeout, endpoint=endpoint)


async def vision_model(db: AsyncSession) -> str:
    """The model the document reader uses: ``llm_vision_model``, else ``llm_model``."""
    return (await setting(db, LLM_VISION_MODEL_SETTING, "")).strip() or await setting(
        db, LLM_MODEL_SETTING, DEFAULT_MODEL
    )


def image_part(image: bytes, mime: str) -> dict[str, Any]:
    """One ``image_url`` content part carrying the image inline (base64)."""
    encoded = base64.b64encode(image).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


async def vision_completion(
    db: AsyncSession,
    *,
    system: str,
    user_text: str,
    images: list[tuple[bytes, str]],
    endpoint: CheckedEndpoint | None,
    temperature: float = 0,
    timeout: float = 90.0,
    max_tokens: int = 2000,
) -> str:
    """A completion whose user message carries images (``(bytes, mime)`` pairs).

    The OpenAI chat format: a text part followed by one ``image_url`` part per
    image, each a ``data:`` URL, which every OpenAI-compatible endpoint with a
    vision model accepts (OpenRouter, Ollama, OpenAI). ``max_tokens`` bounds
    the answer, which is a JSON object of a few dozen fields at most.
    ``endpoint`` is what ``require_vision_consent`` approved, and has no
    default so a document path can't forget it; only the connection test,
    which sends a generated image, passes None.
    """
    if not images:
        raise ValueError("vision_completion needs at least one image")
    model = await vision_model(db)
    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    content.extend(image_part(image, mime) for image, mime in images)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    return await _post_chat(db, payload, timeout=timeout, endpoint=endpoint)


# --- Connection test ---------------------------------------------------------


@dataclass
class ProbeResult:
    """What ``POST /api/settings/test/llm`` reports."""

    text_ok: bool
    #: None when the vision check was not run (document reading is off).
    vision_ok: bool | None
    message: str
    model: str
    vision_model: str

    @property
    def valid(self) -> bool:
        return self.text_ok and self.vision_ok is not False


def _probe_image() -> bytes:
    """A 64×64 solid red PNG, built in memory: the smallest image a vision
    model can be asked a question about."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), (220, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


async def probe(db: AsyncSession, *, check_vision: bool, timeout: float = 30.0) -> ProbeResult:
    """Exercise the configured endpoint once as text and, when asked, once as vision.

    Never raises for an endpoint failure: the 502 detail becomes the message,
    which is what the settings card shows. The checks are cheap on purpose
    (a one-word answer, a 64×64 image) so an operator can press the button
    freely while tuning the settings.
    """
    model = await setting(db, LLM_MODEL_SETTING, DEFAULT_MODEL)
    vision = await vision_model(db)
    try:
        answer = await chat_completion(
            db,
            system="You are a connectivity check. Reply with the single word OK.",
            user="Reply with OK.",
            timeout=timeout,
        )
    except HTTPException as exc:
        return ProbeResult(
            text_ok=False,
            vision_ok=None,
            message=str(exc.detail),
            model=model,
            vision_model=vision,
        )
    if not answer.strip():
        return ProbeResult(
            text_ok=False,
            vision_ok=None,
            message="The endpoint answered with an empty message",
            model=model,
            vision_model=vision,
        )
    if not check_vision:
        return ProbeResult(
            text_ok=True, vision_ok=None, message="Text model OK", model=model, vision_model=vision
        )
    try:
        colour = await vision_completion(
            db,
            system="You describe images in one word.",
            user_text="What colour is this square? Answer with one word.",
            images=[(_probe_image(), "image/png")],
            endpoint=None,
            timeout=timeout,
            max_tokens=20,
        )
    except HTTPException as exc:
        return ProbeResult(
            text_ok=True,
            vision_ok=False,
            message=f"Text model OK; vision model failed: {exc.detail}",
            model=model,
            vision_model=vision,
        )
    if not colour.strip():
        return ProbeResult(
            text_ok=True,
            vision_ok=False,
            message="Text model OK; the vision model answered with an empty message",
            model=model,
            vision_model=vision,
        )
    return ProbeResult(
        text_ok=True,
        vision_ok=True,
        message="Text model OK; vision model OK",
        model=model,
        vision_model=vision,
    )
