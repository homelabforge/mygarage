"""One deadline per AI document read.

Cloudflare's default proxy timeout is 100 s, so a read gets 90 s in all and
answers its own 422 `read_timed_out` when that runs out. Only the budget's own
expiry turns into that error: a timeout from inside (the PDF reader's wait,
which answers 503) stays what it was.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.services import read_budget
from app.services.read_budget import ReadTimedOutError


@pytest.fixture
def short_budget(monkeypatch: pytest.MonkeyPatch) -> float:
    """A budget short enough to run out inside a test."""
    monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 0.2)
    return 0.2


def test_the_numbers_leave_room_under_cloudflares_100s() -> None:
    assert read_budget.READ_BUDGET_SECONDS == 90.0
    assert read_budget.MIN_MODEL_SECONDS == 15.0


async def test_a_body_past_the_deadline_is_read_timed_out(short_budget: float) -> None:
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(ReadTimedOutError):
        async with read_budget.read_budget():
            await asyncio.sleep(5)
    # It stopped at the deadline, not when the body would have finished.
    assert loop.time() - started < 2


async def test_the_bodys_own_timeout_is_not_converted() -> None:
    """The PDF reader's `wait_for` maps its own timeout to a 503; the budget
    must not swap that for `read_timed_out`."""
    with pytest.raises(TimeoutError) as caught:
        async with read_budget.read_budget():
            await asyncio.wait_for(asyncio.sleep(5), 0.01)
    assert not isinstance(caught.value, ReadTimedOutError)


async def test_remaining_is_only_there_inside_a_budget() -> None:
    assert read_budget.remaining() is None
    async with read_budget.read_budget():
        left = read_budget.remaining()
        assert left is not None
        assert 0 < left <= read_budget.READ_BUDGET_SECONDS
    assert read_budget.remaining() is None


async def test_remaining_is_cleared_after_a_timeout(short_budget: float) -> None:
    with pytest.raises(ReadTimedOutError):
        async with read_budget.read_budget():
            await asyncio.sleep(5)
    assert read_budget.remaining() is None


async def test_a_nested_budget_keeps_the_outer_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 5.0)
    async with read_budget.read_budget():
        await asyncio.sleep(0.3)
        outer_left = read_budget.remaining()
        assert outer_left is not None
        async with read_budget.read_budget():
            inner_left = read_budget.remaining()
            assert inner_left is not None
            # A fresh deadline would have handed back all five seconds.
            assert inner_left <= outer_left
        after = read_budget.remaining()
        assert after is not None
        assert after <= outer_left


def _app(*, debug: bool) -> FastAPI:
    """An app registered the way main.py registers its own."""
    from app.utils.error_handlers import register_error_handlers

    app = FastAPI(debug=debug)
    register_error_handlers(app, debug=debug)

    @app.get("/slow-read")
    async def slow_read() -> None:
        raise ReadTimedOutError("the read ran out of time")

    return app


@pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
async def test_the_handler_answers_422_read_timed_out_at_warning(
    debug: bool, caplog: pytest.LogCaptureFixture
) -> None:
    transport = ASGITransport(app=_app(debug=debug))
    with caplog.at_level(logging.INFO, logger="app.utils.error_handlers"):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/slow-read")
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": "read_timed_out"}
    ours = [r for r in caplog.records if r.name == "app.utils.error_handlers"]
    assert [r.levelno for r in ours] == [logging.WARNING]
