"""One deadline per AI document read.

Behind Cloudflare a proxied request hits its default 100 s proxy timeout, and
the user gets Cloudflare's error page while the backend keeps calling the model
for nobody.
So a read (OCR, PDF work and the model call, in one request) runs under one
budget, and the model call only gets what's left of it. Running out answers
our own 422 ``read_timed_out``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar

#: The whole read, from the route entering the budget (the upload is already
#: in). Cloudflare's default proxy timeout is 100 s; the 10 s left covers the
#: rest of the request.
READ_BUDGET_SECONDS: float = 90.0
#: With less than this left, a model call isn't worth starting.
MIN_MODEL_SECONDS: float = 15.0

_deadline: ContextVar[float | None] = ContextVar("read_deadline", default=None)


class ReadTimedOutError(RuntimeError):
    """A document read ran out of its budget."""


def remaining() -> float | None:
    """Seconds left of the current read's budget, or None outside one."""
    deadline = _deadline.get()
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())


@asynccontextmanager
async def read_budget() -> AsyncGenerator[None]:
    """Run the body under the read's deadline; its expiry is ``ReadTimedOutError``.

    Only the budget's own expiry is converted: a ``TimeoutError`` raised inside
    goes up as it was. A budget entered inside another one keeps the outer
    deadline. Cancelling doesn't kill a running Tesseract thread, which finishes
    under its own clock; a PDF job whose caller is cancelled has its reader
    killed.
    """
    if _deadline.get() is not None:
        # Already inside a read: the outer deadline stands.
        yield
        return
    deadline = time.monotonic() + READ_BUDGET_SECONDS
    token = _deadline.set(deadline)
    timer = asyncio.timeout(READ_BUDGET_SECONDS)
    try:
        async with timer:
            yield
    except TimeoutError as exc:
        if timer.expired():
            raise ReadTimedOutError(
                f"The read ran past its {READ_BUDGET_SECONDS:g} s budget"
            ) from exc
        raise
    finally:
        _deadline.reset(token)
