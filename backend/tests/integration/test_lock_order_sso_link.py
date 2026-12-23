"""Lock order for SSO account linking: the account's row, then its pending link.

The link step finds the account by username, locks its row, then reads its
pending link again under a lock, so every check, attempt count and delete acts
on rows it holds. A disable, another attempt or a revoke that lands meanwhile
either shows on those re-reads or waits for the link. Row locks only exist on
PostgreSQL, so those pairs skip on SQLite. There the fence before the row lock
is the only wait, and the `test_sqlite_*` pair pins it.
"""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from pyotp.totp import TOTP
from sqlalchemy import Executable, delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.exceptions import OIDCLinkTwoFactorRequiredError, OIDCLoginRefusedError
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.two_factor import UserTwoFactor
from app.models.user import User
from app.routes import auth as auth_routes
from app.services.hashed_tokens import hash_token
from app.services.oidc import create_pending_link_token, linking, validate_and_consume_pending_link
from app.services.two_factor import MAX_FAILED_ATTEMPTS
from app.services.user_lock import lock_user_row, take_sqlite_write_lock
from app.utils.datetime_utils import utc_now
from tests._lock_order import (
    NKU,
    PARK_DEADLINE,
    Crossing,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    waits_on_users,
    wrap_after,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]
type Outcome = tuple[User | None, str | None] | OIDCLoginRefusedError

PASSWORD = "testpassword123"
WRONG_PASSWORD = "not-the-password"
LINK_EXPIRED = (None, "Link expired, please log in again")


def _wrong_code(secret: str) -> str:
    """Six digits that no step near now accepts, with room for a step to tick over."""
    totp = TOTP(secret)
    now = time.time()
    near = {totp.at(now, counter_offset=offset) for offset in range(-2, 3)}
    return next(code for code in (f"{n:06d}" for n in range(1_000_000)) if code not in near)


class Links:
    """Pending SSO links for the pair tests, made by the service, deleted afterwards."""

    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions
        self._digests: list[str] = []

    async def make(self, username: str, *, attempts: int = 0) -> str:
        """A live link to `username`'s account with `attempts` misses on it; returns the token."""
        claims = {"sub": f"sub-{uuid.uuid4().hex}"}
        async with self._sessions() as s:
            raw = await create_pending_link_token(s, username, claims, None, {})
            if attempts:
                await s.execute(
                    update(OIDCPendingLink)
                    .where(OIDCPendingLink.token == hash_token(raw))
                    .values(attempt_count=attempts)
                )
                await s.commit()
        self._digests.append(hash_token(raw))
        return raw

    async def cleanup(self) -> None:
        """Delete whatever the tests' links left behind."""
        async with self._sessions() as s:
            await s.execute(delete(OIDCPendingLink).where(OIDCPendingLink.token.in_(self._digests)))
            await s.commit()


@pytest_asyncio.fixture
async def links(test_sessionmaker: Sessions) -> AsyncIterator[Links]:
    made = Links(test_sessionmaker)
    yield made
    await made.cleanup()


async def _link(
    sessions: Sessions,
    raw: str,
    password: str,
    code: str | None = None,
    *,
    setup: Callable[[AsyncSession], None] | None = None,
) -> Outcome:
    """The link step on its own session; a disabled account's refusal comes back as a value."""
    async with sessions() as session:
        if setup is not None:
            setup(session)
        try:
            return await validate_and_consume_pending_link(
                session, raw, password, two_factor_code=code
            )
        except OIDCLoginRefusedError as exc:
            return exc


def _count_a_miss(raw: str) -> Executable:
    """What another wrong-password attempt on the same link writes."""
    return (
        update(OIDCPendingLink)
        .where(OIDCPendingLink.token == hash_token(raw))
        .values(attempt_count=OIDCPendingLink.attempt_count + 1)
    )


def _expire(raw: str) -> Executable:
    return (
        update(OIDCPendingLink)
        .where(OIDCPendingLink.token == hash_token(raw))
        .values(expires_at=utc_now() - timedelta(minutes=1))
    )


async def _subject(sessions: Sessions, user_id: int) -> str | None:
    async with sessions() as s:
        user = await s.get(User, user_id)
        assert user is not None
        return user.oidc_subject


async def _pending(sessions: Sessions, raw: str) -> OIDCPendingLink | None:
    async with sessions() as s:
        return await s.get(OIDCPendingLink, hash_token(raw))


async def test_disable_vs_sso_link(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the link reaches its revoke, then deadlocks with the guard's.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    await lock_users.session(target.id)
    raw = await links.make(target.username)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, linking, "revoke_auth_sessions_for_user", crossing.mark)

    async with party_sessions(test_sessionmaker):
        disable, link = await crossing.run(
            client.put(
                f"/api/auth/users/{target.id}", json={"is_active": False}, headers=admin.headers
            ),
            lambda: _link(test_sessionmaker, raw, PASSWORD, TOTP(secret).now()),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 200
    # _link hands the refusal back as a value, so landed() would raise it.
    assert isinstance(link, OIDCLoginRefusedError)
    assert await _subject(test_sessionmaker, target.id) is None
    assert await _pending(test_sessionmaker, raw) is None


async def test_wrong_link_password_counts_a_concurrent_miss(
    pg_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
) -> None:
    # On main the link never waits for the user. Its own count waits on the
    # holder's row, then writes 1 over the holder's 1.
    target = await lock_users.make(session=False)
    raw = await links.make(target.username)

    async def hold() -> None:
        # Another wrong-password attempt, mid-flight.
        async with test_sessionmaker() as holder:
            await holder.execute(
                text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": target.id}
            )
            await holder.execute(_count_a_miss(raw))
            await crossing.park()
            await holder.commit()

    held, link = await crossing.run(hold(), lambda: _link(test_sessionmaker, raw, WRONG_PASSWORD))

    landed(held)
    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(link) == (None, "Invalid password. 1 attempt(s) remaining.")
    pending = await _pending(test_sessionmaker, raw)
    assert pending is not None and pending.attempt_count == 2


async def test_link_expires_while_it_waits(
    pg_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
) -> None:
    # On main the link read a live row before the holder committed. It waits at
    # its commit on the holder's user row (UPDATE users ...), then links.
    target = await lock_users.make(session=False)
    raw = await links.make(target.username)

    async def hold() -> None:
        async with test_sessionmaker() as holder:
            await holder.execute(
                text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": target.id}
            )
            await holder.execute(_expire(raw))
            await crossing.park()
            await holder.commit()

    held, link = await crossing.run(hold(), lambda: _link(test_sessionmaker, raw, PASSWORD))

    landed(held)
    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(link) == LINK_EXPIRED
    assert await _subject(test_sessionmaker, target.id) is None
    assert await _pending(test_sessionmaker, raw) is None


async def test_two_link_misses_both_count(
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
) -> None:
    # Another wrong password commits between this attempt's first read and its
    # lock. On main this one counted from the row it read at 0, so two misses
    # stored 1. No parked holder: on SQLite the link's cleanup DELETE would wait
    # on its write lock before the settings read could mark.
    target = await lock_users.make(session=False)
    raw = await links.make(target.username)

    async def other_miss() -> None:
        async with test_sessionmaker() as other:
            await other.execute(_count_a_miss(raw))
            await other.commit()

    link = await _link(
        test_sessionmaker,
        raw,
        WRONG_PASSWORD,
        setup=lambda s: after_statement(s, "select", "settings", other_miss),
    )

    assert link == (None, "Invalid password. 1 attempt(s) remaining.")
    pending = await _pending(test_sessionmaker, raw)
    assert pending is not None and pending.attempt_count == 2


async def test_cleanup_skips_a_link_in_progress(
    pg_only: None,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The link holds its pending row, so another sign-in's housekeeping skips
    # it even once it's past its expiry. On main the cleanup deletes it, and
    # the miss's count finds no row: StaleDataError.
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    raw = await links.make(target.username)

    async def cleanup_later() -> None:
        # After the right password, with the link's rows held. The clock is moved
        # for the cleanup only, past the link's expiry.
        later = utc_now() + timedelta(minutes=10)
        with monkeypatch.context() as m:
            m.setattr(linking, "utc_now", lambda: later)
            async with test_sessionmaker() as other:
                await linking._cleanup_expired_pending_links(other)

    wrap_after(monkeypatch, linking, "get_two_factor_record", cleanup_later)

    link = await _link(test_sessionmaker, raw, PASSWORD, _wrong_code(secret))

    assert link == (None, "Invalid authentication code. 2 attempt(s) remaining.")
    pending = await _pending(test_sessionmaker, raw)
    assert pending is not None and pending.attempt_count == 1


@pytest.mark.parametrize("case", ["code_prompt", "revoked"])
async def test_a_link_that_writes_nothing_lets_go_of_the_account(
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    impatient: Sessions,
    case: str,
) -> None:
    # Asking for the code, or finding the link revoked once it holds the
    # account, writes nothing, so the link ends its transaction there.
    # Otherwise the account's row, or SQLite's write lock, stays held until the
    # route's session closes. On main a revoked link still links, and its
    # delete finds no row.
    target = await lock_users.make(session=False)
    if case == "code_prompt":
        await lock_users.factor(target.id, confirmed=True)
    raw = await links.make(target.username)

    async def revoke() -> None:
        # Between the link's first read and its lock.
        async with test_sessionmaker() as other:
            await other.execute(
                delete(OIDCPendingLink).where(OIDCPendingLink.token == hash_token(raw))
            )
            await other.commit()

    async with test_sessionmaker() as session:
        if case == "code_prompt":
            with pytest.raises(OIDCLinkTwoFactorRequiredError):
                await validate_and_consume_pending_link(session, raw, PASSWORD)
        else:
            after_statement(session, "select", "settings", revoke)
            assert await validate_and_consume_pending_link(session, raw, PASSWORD) == LINK_EXPIRED
        # The link's session is still open, as a route's is while it answers.
        async with impatient() as other:
            await take_sqlite_write_lock(other)
            assert await lock_user_row(other, target.id) is not None
            await other.rollback()

    pending = await _pending(test_sessionmaker, raw)
    if case == "code_prompt":
        assert pending is not None and pending.attempt_count == 0
    else:
        assert pending is None
        assert await _subject(test_sessionmaker, target.id) is None


@pytest.mark.parametrize("with_code", [False, True], ids=["without_code", "with_code"])
async def test_step_up_right_password_vs_sso_link_factor_miss(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    with_code: bool,
) -> None:
    # The link's fifth factor miss would arm the lock. It takes the account's
    # row first now, so it can't land while a step-up holds the row through its
    # password check, and the step-up's second look at the lock never sees a
    # change. On main the miss arms the lock mid-check and the step-up answers
    # 429. Without a code that second look is the only lock read the step-up has.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True)
    async with test_sessionmaker() as s:
        await s.execute(
            update(UserTwoFactor)
            .where(UserTwoFactor.user_id == target.id)
            .values(failed_attempts=MAX_FAILED_ATTEMPTS - 1)
        )
        await s.commit()
    raw = await links.make(target.username)
    moved = f"moved_{uuid.uuid4().hex[:12]}@example.com"
    body = {"email": moved, "current_password": PASSWORD}
    if with_code:
        body["two_factor_code"] = TOTP(secret).now()
    # The step-up's first read of the factor, with the row and S0 held.
    wrap_after(monkeypatch, auth_routes, "fresh_two_factor_record", crossing.park)

    async with party_sessions(test_sessionmaker):
        change, link = await crossing.run(
            client.put("/api/auth/me", json=body, headers=target.headers),
            lambda: _link(test_sessionmaker, raw, PASSWORD, _wrong_code(secret)),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(change)
    # The miss counts after the step-up, against the factor it left.
    assert landed(link) == (None, "Invalid authentication code. 2 attempt(s) remaining.")
    async with test_sessionmaker() as s:
        factor = await s.get(UserTwoFactor, target.id)
        user = await s.get(User, target.id)
    assert factor is not None and user is not None
    if with_code:
        assert response.status_code == 200, response.text
        assert user.email == moved
        # The step-up's code reset the count, so this miss is the first.
        assert (factor.failed_attempts, factor.locked_until) == (1, None)
    else:
        assert (response.status_code, response.json()) == (
            400,
            {"detail": "A current two-factor code is required"},
        )
        assert user.email != moved
        assert factor.locked_until is not None


async def _cross_at_the_fence(
    crossing: Crossing, sessions: Sessions, raw: str, password: str, change: Executable
) -> tuple[Outcome | BaseException, None | BaseException]:
    """Run the link while another request's write holds SQLite's write lock.

    The writer starts at the link's settings read: its cleanup DELETE is a write
    too, and would wait on the writer's lock before the link got anywhere. The
    writer parks holding the lock until the link reaches its fence. Both
    outcomes come back the way `Crossing.run` hands them over.
    """
    writers: list[asyncio.Task[None]] = []

    async def write() -> None:
        async with sessions() as writer:
            await writer.execute(change)
            await crossing.park()
            await writer.commit()

    async def start_writer() -> None:
        writers.append(asyncio.create_task(write()))
        await asyncio.wait_for(crossing.holding.wait(), PARK_DEADLINE)

    (link,) = await asyncio.gather(
        _link(
            sessions,
            raw,
            password,
            setup=lambda s: after_statement(s, "select", "settings", start_writer),
        ),
        return_exceptions=True,
    )
    written = await asyncio.gather(*writers, return_exceptions=True)
    assert len(written) == 1, "the writer never started"
    return link, written[0]


@pytest.mark.parametrize("case", ["miss", "used_up", "expired", "revoked", "disabled"])
async def test_sqlite_link_judged_after_its_fence(
    sqlite_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # Marked at the fence, so the writer commits while the link waits there,
    # and every read the answer rests on comes after. On main nothing calls the
    # fence: the link judges what it read first, then its own write waits out
    # the parked writer.
    target = await lock_users.make(session=False)
    raw = await links.make(target.username, attempts=2 if case == "used_up" else 0)
    digest = hash_token(raw)
    change: Executable = {
        "miss": _count_a_miss(raw),
        "used_up": _count_a_miss(raw),
        "expired": _expire(raw),
        "revoked": delete(OIDCPendingLink).where(OIDCPendingLink.token == digest),
        "disabled": update(User).where(User.id == target.id).values(is_active=False),
    }[case]
    fence = linking.take_sqlite_write_lock

    async def mark_then_fence(db: AsyncSession) -> None:
        await crossing.mark()
        await fence(db)

    monkeypatch.setattr(linking, "take_sqlite_write_lock", mark_then_fence)

    link, written = await _cross_at_the_fence(
        crossing,
        test_sessionmaker,
        raw,
        WRONG_PASSWORD if case == "miss" else PASSWORD,
        change,
    )

    landed(written)
    pending = await _pending(test_sessionmaker, raw)
    if case == "disabled":
        assert isinstance(link, OIDCLoginRefusedError)
    elif case == "miss":
        assert landed(link) == (None, "Invalid password. 1 attempt(s) remaining.")
        assert pending is not None and pending.attempt_count == 2
        return
    elif case == "used_up":
        assert landed(link) == (None, "Too many failed attempts. Please log in again.")
    else:
        assert landed(link) == LINK_EXPIRED
    assert pending is None
    assert await _subject(test_sessionmaker, target.id) is None
