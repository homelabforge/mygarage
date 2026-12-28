"""The vision side of the shared LLM client (#211).

What the endpoint receives is the contract: a text part followed by one
``image_url`` part per image, the vision model (or the text model when none
is set), OpenRouter's identification headers only when the endpoint is
OpenRouter, and a 502 for every transport failure. ``chat_completion`` is
exercised too, because it now shares ``_post_chat`` and must send exactly
what it sent before the refactor.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import Setting
from app.services import llm_client, read_budget
from app.services.read_budget import ReadTimedOutError

LLM_KEYS = ("llm_base_url", "llm_model", "llm_api_key", "llm_vision_model")


async def _set(db: AsyncSession, values: dict[str, str]) -> None:
    for key, value in values.items():
        row = (await db.execute(select(Setting).where(Setting.key == key))).scalar_one_or_none()
        if row is None:
            db.add(Setting(key=key, value=value, category="integrations"))
        else:
            row.value = value
    await db.commit()


@pytest_asyncio.fixture
async def llm_settings(db_session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Snapshot the LLM rows and put them back: the test DB is shared."""
    before: dict[str, str | None] = {}
    for key in LLM_KEYS:
        row = (
            await db_session.execute(select(Setting).where(Setting.key == key))
        ).scalar_one_or_none()
        before[key] = row.value if row is not None else None
    try:
        yield db_session
    finally:
        for key, value in before.items():
            row = (
                await db_session.execute(select(Setting).where(Setting.key == key))
            ).scalar_one_or_none()
            if value is None:
                if row is not None:
                    await db_session.delete(row)
            elif row is None:
                db_session.add(Setting(key=key, value=value, category="integrations"))
            else:
                row.value = value
        await db_session.commit()


def _mock_client(content: Any = "OK") -> tuple[Any, AsyncMock]:
    """A patched ``httpx.AsyncClient`` whose ``post`` returns ``content``."""
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={"choices": [{"message": {"content": content}}]})
    instance = AsyncMock()
    instance.post = AsyncMock(return_value=response)
    instance.__aenter__ = AsyncMock(return_value=instance)
    instance.__aexit__ = AsyncMock(return_value=None)
    patcher = patch("httpx.AsyncClient", return_value=instance)
    return patcher, instance.post


PNG = b"\x89PNG\r\n\x1a\nfake"
JPG = b"\xff\xd8\xff\xe0fake"


def _public_resolver(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
    """``_resolve`` for a public endpoint: OpenRouter's address."""
    return [(2, 1, 6, "", ("104.18.2.115", 0))]


@pytest.mark.asyncio
class TestVisionCompletion:
    async def test_user_message_carries_text_then_one_part_per_image(self, llm_settings):
        await _set(llm_settings, {"llm_model": "llava", "llm_vision_model": ""})
        patcher, post = _mock_client('{"A": "AB-123-CD"}')
        with patcher:
            answer = await llm_client.vision_completion(
                llm_settings,
                system="SYS",
                user_text="Read it",
                images=[(PNG, "image/png"), (JPG, "image/jpeg")],
                endpoint=None,
            )
        assert answer == '{"A": "AB-123-CD"}'
        payload = post.call_args.kwargs["json"]
        assert payload["model"] == "llava"
        assert payload["temperature"] == 0
        assert payload["max_tokens"] == 2000
        system, user = payload["messages"]
        assert system == {"role": "system", "content": "SYS"}
        assert user["role"] == "user"
        parts = user["content"]
        assert parts[0] == {"type": "text", "text": "Read it"}
        assert [p["type"] for p in parts[1:]] == ["image_url", "image_url"]
        assert parts[1]["image_url"]["url"] == (
            "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")
        )
        assert parts[2]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    async def test_vision_model_setting_wins_over_text_model(self, llm_settings):
        await _set(llm_settings, {"llm_model": "llama3.2", "llm_vision_model": "qwen2.5vl"})
        patcher, post = _mock_client()
        with patcher:
            await llm_client.vision_completion(
                llm_settings, system="s", user_text="u", images=[(PNG, "image/png")], endpoint=None
            )
        assert post.call_args.kwargs["json"]["model"] == "qwen2.5vl"
        assert await llm_client.vision_model(llm_settings) == "qwen2.5vl"

    async def test_blank_vision_model_falls_back_to_text_model(self, llm_settings):
        await _set(llm_settings, {"llm_model": "llama3.2", "llm_vision_model": "   "})
        assert await llm_client.vision_model(llm_settings) == "llama3.2"

    async def test_no_images_is_a_programming_error(self, llm_settings):
        with pytest.raises(ValueError):
            await llm_client.vision_completion(
                llm_settings, system="s", user_text="u", images=[], endpoint=None
            )

    async def test_openrouter_gets_its_identification_headers(self, llm_settings):
        await _set(
            llm_settings,
            {"llm_base_url": "https://openrouter.ai/api/v1/", "llm_api_key": "sk-or-test"},
        )
        patcher, post = _mock_client()
        with patcher:
            await llm_client.vision_completion(
                llm_settings, system="s", user_text="u", images=[(PNG, "image/png")], endpoint=None
            )
        assert post.call_args.args[0] == "https://openrouter.ai/api/v1/chat/completions"
        headers = post.call_args.kwargs["headers"]
        assert headers["Authorization"] == "Bearer sk-or-test"
        assert headers["HTTP-Referer"] == llm_client.OPENROUTER_HEADERS["HTTP-Referer"]
        assert headers["X-Title"] == "MyGarage"

    async def test_a_url_changed_since_consent_is_asked_about_not_sent_to(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch
    ):
        """D2b, superseding FB-2: consent approved the local URL, the setting
        now says OpenRouter. The send checks the new URL as if new, so it's
        the 409 for it, and neither URL gets the document."""
        await _set(llm_settings, {"llm_base_url": "https://openrouter.ai/api/v1"})
        monkeypatch.setattr(llm_client, "_resolve", _public_resolver)
        llm_client.clear_locality_cache()
        patcher, post = _mock_client()
        with patcher, pytest.raises(HTTPException) as exc:
            await llm_client.vision_completion(
                llm_settings,
                system="s",
                user_text="u",
                images=[(PNG, "image/png")],
                endpoint=llm_client.CheckedEndpoint("http://127.0.0.1:11434/v1", local_only=True),
            )
        assert exc.value.status_code == 409
        assert exc.value.detail == {
            "code": llm_client.VISION_CONSENT_REQUIRED,
            "host": "openrouter.ai",
            "endpoint": llm_client.endpoint_id("https://openrouter.ai/api/v1"),
        }
        assert post.await_count == 0

    async def test_a_text_completion_under_a_stale_approval_is_asked_about_too(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch
    ):
        """A document's text, like its images (D2b)."""
        await _set(llm_settings, {"llm_base_url": "https://openrouter.ai/api/v1"})
        monkeypatch.setattr(llm_client, "_resolve", _public_resolver)
        llm_client.clear_locality_cache()
        patcher, post = _mock_client()
        with patcher, pytest.raises(HTTPException) as exc:
            await llm_client.chat_completion(
                llm_settings,
                system="s",
                user="u",
                max_tokens=6000,
                endpoint=llm_client.CheckedEndpoint("http://127.0.0.1:11434/v1", local_only=True),
            )
        assert exc.value.status_code == 409
        assert post.await_count == 0

    async def test_a_text_completion_carries_its_prompts_answer_limit(self, llm_settings):
        await _set(llm_settings, {"llm_base_url": "http://127.0.0.1:11434/v1"})
        patcher, post = _mock_client()
        with patcher:
            await llm_client.chat_completion(
                llm_settings,
                system="s",
                user="u",
                max_tokens=6000,
                endpoint=llm_client.CheckedEndpoint("http://127.0.0.1:11434/v1", local_only=True),
            )
        assert post.call_args.args[0] == "http://127.0.0.1:11434/v1/chat/completions"
        assert post.call_args.kwargs["json"]["max_tokens"] == 6000

    async def test_other_endpoints_get_no_openrouter_headers(self, llm_settings):
        await _set(llm_settings, {"llm_base_url": "http://127.0.0.1:11434/v1", "llm_api_key": ""})
        patcher, post = _mock_client()
        with patcher:
            await llm_client.chat_completion(llm_settings, system="s", user="u")
        headers = post.call_args.kwargs["headers"]
        assert "HTTP-Referer" not in headers
        assert "X-Title" not in headers
        assert "Authorization" not in headers

    async def test_transport_failure_is_a_502(self, llm_settings):
        instance = AsyncMock()
        instance.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        instance.__aenter__ = AsyncMock(return_value=instance)
        instance.__aexit__ = AsyncMock(return_value=None)
        with patch("httpx.AsyncClient", return_value=instance):
            with pytest.raises(HTTPException) as exc:
                await llm_client.vision_completion(
                    llm_settings,
                    system="s",
                    user_text="u",
                    images=[(PNG, "image/png")],
                    endpoint=None,
                )
        assert exc.value.status_code == 502

    async def test_unexpected_shape_is_a_502(self, llm_settings):
        response = MagicMock()
        response.raise_for_status = MagicMock()
        response.json = MagicMock(return_value={"error": "nope"})
        instance = AsyncMock()
        instance.post = AsyncMock(return_value=response)
        instance.__aenter__ = AsyncMock(return_value=instance)
        instance.__aexit__ = AsyncMock(return_value=None)
        with patch("httpx.AsyncClient", return_value=instance):
            with pytest.raises(HTTPException) as exc:
                await llm_client.chat_completion(llm_settings, system="s", user="u")
        assert exc.value.status_code == 502


@pytest.mark.asyncio
class TestChatCompletionUnchanged:
    async def test_text_payload_is_the_pre_refactor_shape(self, llm_settings):
        await _set(llm_settings, {"llm_model": "llama3.2", "llm_vision_model": "qwen2.5vl"})
        patcher, post = _mock_client("hello")
        with patcher:
            answer = await llm_client.chat_completion(
                llm_settings, system="SYS", user="USER", temperature=0.2
            )
        assert answer == "hello"
        payload = post.call_args.kwargs["json"]
        # The text path ignores the vision model and sends no max_tokens.
        assert payload == {
            "model": "llama3.2",
            "messages": [
                {"role": "system", "content": "SYS"},
                {"role": "user", "content": "USER"},
            ],
            "temperature": 0.2,
        }


class TestIsHttpUrl:
    @pytest.mark.parametrize(
        "value",
        [
            "http://127.0.0.1:11434/v1",
            "https://openrouter.ai/api/v1",
            "https://api.openai.com/v1/",
            "  http://ollama.lan:11434/v1  ",
        ],
    )
    def test_accepts_absolute_http_urls(self, value: str):
        assert llm_client.is_http_url(value)

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "localhost:11434",
            "127.0.0.1:11434/v1",
            "ftp://x/v1",
            "http://",
            "/v1",
            "https:///v1",
        ],
    )
    def test_rejects_anything_else(self, value: str):
        assert not llm_client.is_http_url(value)


@pytest.mark.asyncio
class TestProbe:
    async def test_text_only_when_vision_not_requested(self, llm_settings):
        await _set(llm_settings, {"llm_model": "llama3.2", "llm_vision_model": ""})
        patcher, post = _mock_client("OK")
        with patcher:
            result = await llm_client.probe(llm_settings, check_vision=False)
        assert result.valid is True
        assert result.text_ok is True
        assert result.vision_ok is None
        assert result.model == "llama3.2"
        assert result.vision_model == "llama3.2"
        assert post.await_count == 1

    async def test_text_and_vision_both_pass(self, llm_settings):
        await _set(llm_settings, {"llm_model": "llama3.2", "llm_vision_model": "llava"})
        patcher, post = _mock_client("red")
        with patcher:
            result = await llm_client.probe(llm_settings, check_vision=True)
        assert result.valid is True
        assert (result.text_ok, result.vision_ok) == (True, True)
        assert result.vision_model == "llava"
        assert post.await_count == 2
        vision_payload = post.call_args_list[1].kwargs["json"]
        assert vision_payload["model"] == "llava"
        parts = vision_payload["messages"][1]["content"]
        assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")

    async def test_text_failure_stops_before_vision(self, llm_settings):
        instance = AsyncMock()
        instance.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        instance.__aenter__ = AsyncMock(return_value=instance)
        instance.__aexit__ = AsyncMock(return_value=None)
        with patch("httpx.AsyncClient", return_value=instance):
            result = await llm_client.probe(llm_settings, check_vision=True)
        assert result.valid is False
        assert result.text_ok is False
        assert result.vision_ok is None
        assert "failed" in result.message
        assert instance.post.await_count == 1

    async def test_vision_failure_is_reported_not_raised(self, llm_settings):
        ok = MagicMock()
        ok.raise_for_status = MagicMock()
        ok.json = MagicMock(return_value={"choices": [{"message": {"content": "OK"}}]})
        instance = AsyncMock()
        instance.post = AsyncMock(side_effect=[ok, httpx.ReadTimeout("slow")])
        instance.__aenter__ = AsyncMock(return_value=instance)
        instance.__aexit__ = AsyncMock(return_value=None)
        with patch("httpx.AsyncClient", return_value=instance):
            result = await llm_client.probe(llm_settings, check_vision=True)
        assert result.valid is False
        assert (result.text_ok, result.vision_ok) == (True, False)
        assert result.message.startswith("Text model OK; vision model failed")

    async def test_empty_answer_is_not_ok(self, llm_settings):
        patcher, _post = _mock_client("   ")
        with patcher:
            result = await llm_client.probe(llm_settings, check_vision=False)
        assert result.valid is False
        assert "empty" in result.message


def _timing_out_client(error: httpx.TimeoutException | None = None) -> Any:
    """A patched ``httpx.AsyncClient`` whose ``post`` times out."""
    instance = AsyncMock()
    instance.post = AsyncMock(side_effect=error or httpx.ReadTimeout("slow model"))
    instance.__aenter__ = AsyncMock(return_value=instance)
    instance.__aexit__ = AsyncMock(return_value=None)
    return patch("httpx.AsyncClient", return_value=instance)


def _timeout_of(client_cls: Any) -> httpx.Timeout:
    """The timeout the code handed ``httpx.AsyncClient``."""
    timeout = client_cls.call_args.kwargs["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    return timeout


def _slow_endpoint(seconds: float) -> Any:
    """An ``_endpoint`` stand-in that takes ``seconds`` to read the settings."""

    async def endpoint(
        _db: Any, _endpoint: llm_client.CheckedEndpoint | None
    ) -> tuple[str, dict[str, str], bool]:
        await asyncio.sleep(seconds)
        return "http://127.0.0.1:11434/v1", {}, False

    return endpoint


class _Trickle(httpx.AsyncByteStream):
    """A reply that sends one byte every 0.1 s: no single read is slow."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for index in range(len(self._body)):
            await asyncio.sleep(0.1)
            yield self._body[index : index + 1]


def _trickling_client() -> Any:
    """A real ``httpx.AsyncClient`` on a transport that trickles a valid reply
    for about four seconds."""
    body = json.dumps({"choices": [{"message": {"content": "late"}}]}).encode()
    body = body + b" " * max(0, 40 - len(body))

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_Trickle(body))

    real = httpx.AsyncClient

    def make(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(handler), **kwargs)

    return patch("httpx.AsyncClient", side_effect=make)


@pytest.mark.asyncio
class TestReadBudget:
    """A document read shares one deadline; the model call draws it down.
    Outside a read (Ask My Garage, the connection test) the call keeps its own
    cap, now a bound on the whole request."""

    async def test_too_little_time_left_sends_nothing(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", read_budget.MIN_MODEL_SECONDS - 1)
        patcher, post = _mock_client()
        with patcher as client_cls:
            async with read_budget.read_budget():
                with pytest.raises(ReadTimedOutError):
                    await llm_client.chat_completion(llm_settings, system="s", user="u")
        client_cls.assert_not_called()
        assert post.await_count == 0

    async def test_time_spent_reading_settings_counts(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch
    ):
        """Enough time when the call starts, not after the endpoint lookup: no POST."""
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", read_budget.MIN_MODEL_SECONDS + 0.3)
        monkeypatch.setattr(llm_client, "_endpoint", _slow_endpoint(0.6))
        patcher, post = _mock_client()
        with patcher as client_cls:
            async with read_budget.read_budget():
                with pytest.raises(ReadTimedOutError):
                    await llm_client.chat_completion(llm_settings, system="s", user="u")
        client_cls.assert_not_called()
        assert post.await_count == 0

    async def test_the_call_gets_only_the_time_left_after_setup(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 30.0)
        monkeypatch.setattr(llm_client, "_endpoint", _slow_endpoint(0.6))
        patcher, post = _mock_client()
        with patcher as client_cls:
            async with read_budget.read_budget():
                await llm_client.chat_completion(llm_settings, system="s", user="u", timeout=60.0)
        timeout = _timeout_of(client_cls)
        assert timeout.read is not None
        # The half second the settings took is gone from the cap.
        assert read_budget.MIN_MODEL_SECONDS <= timeout.read <= 29.5
        assert timeout.connect == llm_client.CONNECT_TIMEOUT_SECONDS
        assert post.await_count == 1

    async def test_outside_a_budget_the_call_keeps_its_own_cap(self, llm_settings):
        patcher, _post = _mock_client()
        with patcher as client_cls:
            await llm_client.chat_completion(llm_settings, system="s", user="u", timeout=60.0)
        timeout = _timeout_of(client_cls)
        assert (timeout.read, timeout.write, timeout.pool) == (60.0, 60.0, 60.0)
        assert timeout.connect == 10.0

    async def test_connect_never_waits_longer_than_the_cap(self, llm_settings):
        patcher, _post = _mock_client()
        with patcher as client_cls:
            await llm_client.chat_completion(llm_settings, system="s", user="u", timeout=4.0)
        assert _timeout_of(client_cls).connect == 4.0

    async def test_a_model_timeout_inside_a_budget_is_read_timed_out(
        self, llm_settings, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.INFO, logger="app.services.llm_client"):
            with _timing_out_client():
                async with read_budget.read_budget():
                    with pytest.raises(ReadTimedOutError):
                        await llm_client.vision_completion(
                            llm_settings,
                            system="s",
                            user_text="u",
                            images=[(PNG, "image/png")],
                            endpoint=None,
                        )
        ours = [r for r in caplog.records if r.name == "app.services.llm_client"]
        assert [r.levelno for r in ours] == [logging.WARNING]

    async def test_the_models_own_cap_is_logged_as_the_model(
        self, llm_settings, caplog: pytest.LogCaptureFixture
    ):
        """90 s of budget against a 60 s cap: the model was slow, the read wasn't."""
        with caplog.at_level(logging.INFO, logger="app.services.llm_client"):
            with _timing_out_client():
                async with read_budget.read_budget():
                    with pytest.raises(ReadTimedOutError):
                        await llm_client.chat_completion(
                            llm_settings, system="s", user="u", timeout=60.0
                        )
        ours = [r.getMessage() for r in caplog.records if r.name == "app.services.llm_client"]
        assert len(ours) == 1
        assert "longer than its 60 s cap" in ours[0]

    async def test_the_budget_running_out_is_logged_as_the_budget(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ):
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 30.0)
        with caplog.at_level(logging.INFO, logger="app.services.llm_client"):
            with _timing_out_client():
                async with read_budget.read_budget():
                    with pytest.raises(ReadTimedOutError):
                        await llm_client.chat_completion(
                            llm_settings, system="s", user="u", timeout=60.0
                        )
        ours = [r.getMessage() for r in caplog.records if r.name == "app.services.llm_client"]
        assert len(ours) == 1
        assert "budget" in ours[0]
        assert "longer than its" not in ours[0]

    async def test_an_unreachable_endpoint_is_the_502_even_inside_a_budget(
        self, llm_settings, caplog: pytest.LogCaptureFixture
    ):
        """A connect timeout is the endpoint being down, not a slow read."""
        with caplog.at_level(logging.INFO, logger="app.services.llm_client"):
            with _timing_out_client(httpx.ConnectTimeout("no route")):
                async with read_budget.read_budget():
                    with pytest.raises(HTTPException) as exc:
                        await llm_client.chat_completion(llm_settings, system="s", user="u")
        assert exc.value.status_code == 502
        assert exc.value.detail == "LLM endpoint request failed"
        ours = [r for r in caplog.records if r.name == "app.services.llm_client"]
        assert [r.levelno for r in ours] == [logging.ERROR]

    async def test_a_model_timeout_outside_a_budget_is_still_the_502(self, llm_settings):
        with _timing_out_client():
            with pytest.raises(HTTPException) as exc:
                await llm_client.chat_completion(llm_settings, system="s", user="u")
        assert exc.value.status_code == 502
        assert exc.value.detail == "LLM endpoint request failed"

    async def test_a_trickling_reply_is_cut_at_the_cap_outside_a_budget(self, llm_settings):
        """Every byte comes quickly, so httpx's per-read timeout never fires;
        the cap bounds the whole request."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        with _trickling_client():
            with pytest.raises(HTTPException) as exc:
                await llm_client.chat_completion(llm_settings, system="s", user="u", timeout=0.5)
        assert exc.value.status_code == 502
        assert exc.value.detail == "LLM endpoint request failed"
        assert loop.time() - started < 2.5

    async def test_a_trickling_reply_inside_a_budget_is_read_timed_out(
        self, llm_settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ):
        monkeypatch.setattr(read_budget, "MIN_MODEL_SECONDS", 0.0)
        loop = asyncio.get_running_loop()
        started = loop.time()
        with caplog.at_level(logging.INFO, logger="app.services.llm_client"):
            with _trickling_client():
                async with read_budget.read_budget():
                    with pytest.raises(ReadTimedOutError):
                        await llm_client.chat_completion(
                            llm_settings, system="s", user="u", timeout=0.5
                        )
        assert loop.time() - started < 2.5
        ours = [r.getMessage() for r in caplog.records if r.name == "app.services.llm_client"]
        assert len(ours) == 1
        # The timer's TimeoutError has no text of its own; the line still says what happened.
        assert not ours[0].rstrip().endswith(":")
        # It names the cap once, and doesn't repeat it as the reason.
        assert ours[0].count("0.5 s") == 1
