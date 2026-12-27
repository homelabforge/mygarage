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
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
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
    RFC 1918, link-local, IPv6 ULA or 100.64.0.0/10 addresses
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


async def require_vision_consent(db: AsyncSession, *, approved_endpoint: str | None) -> str:
    """The base URL a document may go to, or 409 ``vision_consent_required``
    when it is outside the network and the person has not said yes to this
    endpoint; nothing is sent before it. The 409 names the ``host`` for the
    question and the ``endpoint`` the answer carries back (``approved_endpoint``);
    a yes to the URL before a settings change is no yes to the one after it.
    Pass the URL back to ``vision_completion``: re-reading the setting would
    let a change in between send it somewhere unchecked."""
    base_url = await _base_url(db)
    endpoint = endpoint_id(base_url)
    # Not a secret: every 409 hands it out, so a plain compare.
    if approved_endpoint == endpoint:
        return base_url
    if await is_local_endpoint(base_url):
        return base_url
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": VISION_CONSENT_REQUIRED,
            "host": endpoint_host(base_url) or "",
            "endpoint": endpoint,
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


async def _endpoint(db: AsyncSession, base_url: str | None = None) -> tuple[str, dict[str, str]]:
    """The base URL (``base_url`` when given, else the setting; trailing slash
    trimmed) and the request headers."""
    base_url = base_url.rstrip("/") if base_url is not None else await _base_url(db)
    try:
        # Optional: a blank key calls without auth, so an unreadable one must stop
        # here rather than read as blank (R1-M1).
        api_key = await SettingsService.get_secret(db, LLM_API_KEY_SETTING) or ""
    except SecretUnreadableError as err:
        logger.error("LLM call refused: the stored %s can't be decrypted", err.key)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=reenter_message("LLM API key"),
        ) from err
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if is_openrouter(base_url):
        headers.update(OPENROUTER_HEADERS)
    return base_url, headers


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


async def _post_chat(
    db: AsyncSession, payload: dict[str, Any], *, timeout: float, base_url: str | None = None
) -> str:
    """POST ``/chat/completions`` and return the assistant message content.

    Every failure is a 502 with a sentence the caller can show: the endpoint
    is the operator's, and a 4xx from it (a wrong key, a model the endpoint
    does not have) is still not the user's fault. ``timeout`` bounds the whole
    request, not each read. Inside a document read's budget the call gets only
    the time left, and running out of it is ``ReadTimedOutError`` instead;
    a connect timeout is still the 502, since that's the endpoint being down.
    """
    base_url, headers = await _endpoint(db, base_url)
    # Measured after the settings read, so the time it took counts.
    left = read_budget.remaining()
    cap = timeout
    if left is not None:
        if left < read_budget.MIN_MODEL_SECONDS:
            logger.warning("Skipped the LLM call: only %.1f s left of the read's budget", left)
            raise ReadTimedOutError(
                f"Only {left:.1f} s left of the read's budget for the model call"
            )
        cap = min(timeout, left)
    # httpx's timeouts are per phase, so a reply that trickles in never trips
    # them; the asyncio timer bounds the whole thing.
    timer = asyncio.timeout(cap)
    try:
        async with timer:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(cap, connect=min(CONNECT_TIMEOUT_SECONDS, cap))
            ) as client:
                response = await client.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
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
    base_url: str | None = None,
) -> str:
    """A text-only completion with ``llm_model``. A document's text passes the
    ``base_url`` that ``require_vision_consent`` approved, as for a vision call,
    and its prompt's ``max_tokens``; without one the endpoint's default holds."""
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
    return await _post_chat(db, payload, timeout=timeout, base_url=base_url)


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
    temperature: float = 0,
    timeout: float = 90.0,
    max_tokens: int = 2000,
    base_url: str | None = None,
) -> str:
    """A completion whose user message carries images (``(bytes, mime)`` pairs).

    The OpenAI chat format: a text part followed by one ``image_url`` part per
    image, each a ``data:`` URL, which every OpenAI-compatible endpoint with a
    vision model accepts (OpenRouter, Ollama, OpenAI). ``max_tokens`` bounds
    the answer, which is a JSON object of a few dozen fields at most.
    ``base_url`` is the one ``require_vision_consent`` approved.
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
    return await _post_chat(db, payload, timeout=timeout, base_url=base_url)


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
