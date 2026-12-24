"""The lock-order pair tests' harness: two parties, one parked, and what the other waits on.

The first party parks right after it takes its first lock. While it's parked,
`blocked_statement` polls `pg_stat_activity` until the second party either
reaches its mark or is found waiting on a lock. The statement it waits on tells
the fixed order (a helper's id-only lock on `users`) from main's (anything
else, or no wait at all). On SQLite there's no lock to find, so the park just
waits for the mark.
"""

from __future__ import annotations

import asyncio
import functools
import json
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Final, Literal

import pyotp
import pytest
from fastapi import Request
from pyotp.totp import TOTP
from sqlalchemy import Select, UpdateBase, delete, event, or_, select, text, update
from sqlalchemy.engine import Result
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import ORMExecuteState
from sqlalchemy.sql.util import find_tables
from sqlalchemy.util import await_

from app.config import settings
from app.database import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.two_factor import UserRecoveryCode, UserTwoFactor, two_factor_secret_name
from app.models.user import User
from app.models.vehicle_share import VehicleShare
from app.models.vehicle_transfer import VehicleTransfer
from app.services.auth_sessions import (
    AUTH_CHALLENGE_TTL,
    create_auth_challenge,
    create_auth_session,
)
from app.services.backup_service import BackupService
from app.services.hashed_tokens import TOKEN_BYTES, hash_token
from app.services.oidc import create_pending_link_token
from app.services.two_factor import RECOVERY_CODE_COUNT, begin_enrollment
from app.utils.datetime_utils import utc_now
from app.utils.settings_crypto import encrypt
from tests._users import TEST_PASSWORD_HASH
from tests.auth_helpers import session_headers

NKU: Final = "FOR NO KEY UPDATE"
KS: Final = "FOR KEY SHARE"
PARTY_HEADER: Final = "X-Lock-Party"

#: How long a party may take to park, or to reach its mark while the other is parked.
PARK_DEADLINE: Final = 10.0

_POLL_SECONDS: Final = 0.02

# No LIMIT: two waiters must fail the test, not let a stray one pass for the second party.
# The query and state come from the transaction's snapshot but the wait is read live, so
# a backend snapshotted between statements shows its last one as idle. Active rows only.
_LOCK_WAITERS: Final = (
    "SELECT pid, query FROM pg_stat_activity WHERE datname = current_database() "
    "AND pid <> pg_backend_pid() AND backend_type = 'client backend' "
    "AND wait_event_type = 'Lock' AND state = 'active' ORDER BY pid"
)

type Hook = Callable[[], Coroutine[Any, Any, None]]
type Sessions = async_sessionmaker[AsyncSession]


def waits_on_users(statement: str | None, mode: str) -> bool:
    """Whether the statement a party waited on is a lock on `users` in this mode."""
    return statement is not None and "FROM users" in statement and mode in statement


async def _lock_waiters(observer: Sessions) -> list[tuple[int, str]]:
    """The client backends waiting on a lock right now, by pid.

    A transaction of its own, rolled back after the read: `pg_stat_activity` is
    snapshotted per transaction, so a longer one would keep seeing its first look.
    """
    async with observer() as s:
        try:
            rows = (await s.execute(text(_LOCK_WAITERS))).all()
        finally:
            await s.rollback()
    return [(int(row.pid), str(row.query)) for row in rows]


def _describe(waiters: list[tuple[int, str]]) -> str:
    return "; ".join(f"pid {pid}: {query}" for pid, query in waiters)


async def blocked_statement(
    reached: asyncio.Event, observer: Sessions, *, timeout: float = PARK_DEADLINE
) -> str | None:
    """The SQL the one client backend waiting on a lock runs, or None once `reached` is set.

    Polls every 20 ms and answers once two polls in a row show the same backend
    on the same statement. A poll that finds `reached` set afterwards answers None:
    the second party got past its mark, so whatever it waits on now came later.

    Raises:
        AssertionError: Two or more backends wait at once (all named), or
            neither outcome happened within `timeout` seconds.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    seen: tuple[int, str] | None = None
    while not reached.is_set():
        waiters = await _lock_waiters(observer)
        if reached.is_set():
            break
        if len(waiters) > 1:
            raise AssertionError(
                f"{len(waiters)} client backends wait on a lock, expected one: "
                + _describe(waiters)
            )
        # One poll can still pair an older active statement with a newer wait, so
        # take the statement only when the next poll, a fresh snapshot, agrees.
        if waiters and waiters[0] == seen:
            return waiters[0][1]
        seen = waiters[0] if waiters else None
        if loop.time() >= deadline:
            raise AssertionError(f"Nobody waited on a lock or reached the mark in {timeout:g} s")
        await asyncio.sleep(_POLL_SECONDS)
    return None


async def until_lock_waiters(observer: Sessions, count: int, *, timeout: float = 5.0) -> None:
    """Wait until `count` client backends wait on a lock.

    Raises:
        AssertionError: Fewer were waiting at the deadline.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        waiters = await _lock_waiters(observer)
        if len(waiters) >= count:
            return
        if loop.time() >= deadline:
            raise AssertionError(
                f"{len(waiters)} of {count} client backends wait on a lock after "
                f"{timeout:g} s: {_describe(waiters)}"
            )
        await asyncio.sleep(_POLL_SECONDS)


def landed[T](result: T | BaseException) -> T:
    """A party's result from `Crossing.run`, or its exception re-raised."""
    if isinstance(result, BaseException):
        raise result
    return result


class Crossing:
    """Two parties: the first parks holding its lock, and this records what the second waits on."""

    def __init__(self, observer: Sessions, dialect: str) -> None:
        self.observer = observer
        self.dialect = dialect
        self.holding = asyncio.Event()
        self.reached = asyncio.Event()
        self.waited_on: str | None = None
        self._parked = False

    async def park(self) -> None:
        """Hold the first party here until the second waits on a lock or reaches its mark.

        Only the first call parks. On SQLite there's no lock to find, so it waits
        for the mark and `waited_on` stays None.

        Raises:
            AssertionError: Nothing happened within the deadline, or (PostgreSQL)
                two backends waited at once.
        """
        if self._parked:
            return
        self._parked = True
        self.holding.set()
        if self.dialect == "postgresql":
            self.waited_on = await blocked_statement(self.reached, self.observer)
            return
        try:
            await asyncio.wait_for(self.reached.wait(), PARK_DEADLINE)
        except TimeoutError:
            raise AssertionError(
                f"The second party didn't reach its mark in {PARK_DEADLINE:g} s"
            ) from None

    async def mark(self) -> None:
        """The second party got to the point the test cares about."""
        self.reached.set()

    async def run[A, B](
        self,
        first: Coroutine[Any, Any, A],
        second: Callable[[], Coroutine[Any, Any, B]],
        *,
        timeout: float = 60.0,
    ) -> tuple[A | BaseException, B | BaseException]:
        """Start `first`, wait for it to park, then run `second()`; return both outcomes.

        The second finishing counts as its mark, so a test only marks earlier
        than that when the first party would otherwise hold it up.

        Raises:
            AssertionError: The first party finished, or took over 10 s, without parking.
            TimeoutError: The two didn't both finish within `timeout` seconds.
        """
        first_task = asyncio.create_task(first)
        parked = asyncio.create_task(self.holding.wait())
        await asyncio.wait(
            {first_task, parked}, timeout=PARK_DEADLINE, return_when=asyncio.FIRST_COMPLETED
        )
        parked.cancel()
        await asyncio.gather(parked, return_exceptions=True)
        if not self.holding.is_set():
            if first_task.done():
                if first_task.cancelled():
                    raise AssertionError("The first party was cancelled before it parked")
                failure = first_task.exception()
                if failure is not None:
                    raise AssertionError(
                        f"The first party raised before it parked: {failure!r}"
                    ) from failure
                raise AssertionError(
                    f"The first party finished without parking: {first_task.result()!r}"
                )
            first_task.cancel()
            await asyncio.gather(first_task, return_exceptions=True)
            raise AssertionError(f"The first party didn't park in {PARK_DEADLINE:g} s")
        second_task = asyncio.create_task(second())
        second_task.add_done_callback(lambda _: self.reached.set())
        return await asyncio.wait_for(
            asyncio.gather(first_task, second_task, return_exceptions=True), timeout
        )


def wrap_after(monkeypatch: pytest.MonkeyPatch, owner: object, name: str, hook: Hook) -> None:
    """Replace `owner.name` with a wrapper that awaits the original, then the hook, once."""
    original = getattr(owner, name)
    fired = False

    @functools.wraps(original)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        nonlocal fired
        result = await original(*args, **kwargs)
        if not fired:
            fired = True
            await hook()
        return result

    monkeypatch.setattr(owner, name, wrapper)


def _names_table(
    state: ORMExecuteState, verb: Literal["insert", "update", "delete", "select"], table: str
) -> bool:
    """Whether this execute is a `verb` on `table`; a SELECT counts when its FROM names it."""
    statement = state.statement
    if verb == "select":
        froms = list(statement.get_final_froms()) if isinstance(statement, Select) else []
    else:
        is_verb = {"insert": state.is_insert, "update": state.is_update, "delete": state.is_delete}
        froms = [statement.table] if is_verb[verb] and isinstance(statement, UpdateBase) else []
    return any(found.name == table for clause in froms for found in find_tables(clause))


def after_statement(
    session: AsyncSession,
    verb: Literal["insert", "update", "delete", "select"],
    table: str,
    hook: Hook,
) -> None:
    """Run `hook` right after the session's first `verb` on `table`, then hand back its result.

    It listens on `do_orm_execute`, so it sees `session.execute(...)` (and `get`)
    calls, never a flush. The statement has run, and its locks are held, when the
    hook starts. The hook must not use this session: it's mid-execute.
    """
    fired = False

    def listener(state: ORMExecuteState) -> Result[*tuple[Any, ...]] | None:
        nonlocal fired
        if fired or not _names_table(state, verb, table):
            return None
        fired = True
        result = state.invoke_statement()
        await_(hook())
        return result

    event.listen(session.sync_session, "do_orm_execute", listener)


@asynccontextmanager
async def party_sessions(
    maker: Sessions, setup: Mapping[str, Callable[[AsyncSession], None]] | None = None
) -> AsyncIterator[None]:
    """Give every request its own session, so two parties never share one.

    A request whose `PARTY_HEADER` names a party in `setup` gets `setup[party]`
    called on its session first, to install a park or a mark. The previous
    `get_db` override comes back on exit.
    """
    parties = dict(setup or {})

    async def per_request(request: Request) -> AsyncIterator[AsyncSession]:
        # As get_db: a route that raises leaves nothing uncommitted behind.
        async with maker() as session:
            party = request.headers.get(PARTY_HEADER)
            if party is not None and party in parties:
                parties[party](session)
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = per_request
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous


def settings_backup(tmp_path: Path, values: dict[str, str]) -> tuple[BackupService, str]:
    """A settings backup of `values`, in key order as the app writes one, and a service for it."""
    backups = tmp_path / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    service = BackupService(
        backup_dir=backups,
        database_path=tmp_path / "mygarage.db",
        data_dir=tmp_path / "data",
        is_sqlite=True,
    )
    filename = "mygarage-settings-test.json"
    rows = [{"key": key, "value": value} for key, value in sorted(values.items())]
    payload = {"version": "2.0", "type": "settings", "settings": rows}
    (backups / filename).write_text(json.dumps(payload))
    return service, filename


def wrong_code(secret: str) -> str:
    """Six digits that no step near now accepts, with room for a step to tick over."""
    totp = TOTP(secret)
    now = time.time()
    near = {totp.at(now, counter_offset=offset) for offset in range(-2, 3)}
    return next(code for code in (f"{n:06d}" for n in range(1_000_000)) if code not in near)


@dataclass(frozen=True)
class Account:
    """A user `LockUsers` made, with its session cookie when it has one."""

    id: int
    username: str
    headers: dict[str, str]
    session_id: int | None


class LockUsers:
    """Accounts for the pair tests, seeded and committed on one session, deleted afterwards."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._ids: list[int] = []

    async def _user(self, user_id: int) -> User:
        user = await self._db.get(User, user_id)
        assert user is not None, f"no user {user_id}"
        return user

    async def make(self, *, admin: bool = False, session: bool = True) -> Account:
        """A new active account with the test password, signed in unless `session` is False."""
        tag = uuid.uuid4().hex[:12]
        user = User(
            username=f"lockorder_{tag}",
            email=f"lockorder_{tag}@example.com",
            hashed_password=TEST_PASSWORD_HASH,
            is_active=True,
            is_admin=admin,
        )
        self._db.add(user)
        await self._db.commit()
        self._ids.append(user.id)
        if not session:
            return Account(id=user.id, username=user.username, headers={}, session_id=None)
        headers = await session_headers(self._db, user)
        # A brand new account, so the session session_headers made is its only one.
        found = await self._db.execute(select(AuthSession.id).where(AuthSession.user_id == user.id))
        session_id = found.scalar_one()
        await self._db.commit()
        return Account(id=user.id, username=user.username, headers=headers, session_id=session_id)

    async def factor(self, user_id: int, *, confirmed: bool, recovery_codes: bool = False) -> str:
        """Give the user a TOTP factor, confirmed or pending, and return its secret."""
        if confirmed:
            secret = pyotp.random_base32()
            self._db.add(
                UserTwoFactor(
                    user_id=user_id,
                    secret_ciphertext=encrypt(two_factor_secret_name(user_id), secret),
                    confirmed_at=utc_now(),
                )
            )
        else:
            # The service's own start, so pending_expires_at is what a real enrollment gets.
            secret = (await begin_enrollment(self._db, await self._user(user_id))).secret
        if recovery_codes:
            self._db.add_all(
                UserRecoveryCode(user_id=user_id, code_hash=hash_token(uuid.uuid4().hex))
                for _ in range(RECOVERY_CODE_COUNT)
            )
        await self._db.commit()
        return secret

    async def challenge(self, user_id: int, purpose: str, *, expired: bool = False) -> str:
        """A login challenge waiting on `purpose`; returns the raw cookie token."""
        now = utc_now() - AUTH_CHALLENGE_TTL - timedelta(minutes=1) if expired else None
        issued = await create_auth_challenge(self._db, await self._user(user_id), purpose, now=now)
        await self._db.commit()
        return issued.token

    async def session(
        self, user_id: int, *, expired: bool = False, auth_method: str = "local"
    ) -> int:
        """Another session for the user, not 2FA-verified; returns its id.

        An expired one was created and last seen just past the idle cutoff.
        """
        now = (
            utc_now() - timedelta(minutes=settings.session_idle_timeout_minutes + 1)
            if expired
            else None
        )
        issued = await create_auth_session(
            self._db, await self._user(user_id), auth_method=auth_method, now=now
        )
        await self._db.commit()
        return issued.session.id

    async def csrf(self, user_id: int, session_id: int, *, expired: bool = False) -> None:
        """A CSRF row on the session, live for an hour or a minute past its expiry."""
        lifetime = timedelta(minutes=-1) if expired else timedelta(hours=1)
        self._db.add(
            CSRFToken(
                token=hash_token(secrets.token_urlsafe(TOKEN_BYTES)),
                user_id=user_id,
                session_id=session_id,
                expires_at=utc_now() + lifetime,
            )
        )
        await self._db.commit()

    async def cleanup(self) -> None:
        """Delete the accounts; the FK cascade takes their auth rows and vehicles.

        Transfers, shares they made and audit rows don't cascade, so they go first.
        """
        if not self._ids:
            return
        ids = list(self._ids)
        db = self._db
        await db.rollback()
        await db.execute(
            delete(VehicleTransfer).where(
                or_(
                    VehicleTransfer.from_user_id.in_(ids),
                    VehicleTransfer.to_user_id.in_(ids),
                    VehicleTransfer.transferred_by.in_(ids),
                )
            )
        )
        # shared_by has no ondelete, and the vehicle and recipient can be someone else's.
        await db.execute(delete(VehicleShare).where(VehicleShare.shared_by.in_(ids)))
        await db.execute(
            delete(AuditLog).where(
                or_(AuditLog.user_id.in_(ids), AuditLog.resource_id.in_([str(i) for i in ids]))
            )
        )
        await db.execute(delete(User).where(User.id.in_(ids)))
        await db.commit()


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
