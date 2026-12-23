"""SSO sign-ins against the sweeps: the revocation generation, and the user row at issuance.

Both SSO routes commit the account change in their service, then issue the
session in the route's next transaction, so a sweep can run whole in between.
Each route reads the revocation generation before its first step, and checks it
before every commit after that: the callback's account change and pending link,
and both issuances, which take the account's row first. A sweep that ran since
moved it, so the sign-in answers the refusal a sweep that beat it already gets.
The login start checks it too, before its state row commits.

The gap tests run on both dialects with no crossing, since the sign-in holds
nothing in the gap and the sweep never waits. The row and generation locks
only exist on PostgreSQL, so those pairs skip on SQLite. There the fence before
the issuance's re-read is the only wait, and the `test_sqlite_*` pair pins it.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Generator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import DEFAULT, AsyncMock, patch
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from httpx import AsyncClient, Response
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.util import await_

from app.database import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.auth_session import AuthSession
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.oidc_state import OIDCState
from app.models.settings import Setting
from app.models.user import User
from app.routes import oidc as oidc_routes
from app.routes import settings as settings_routes
from app.services import backup_service
from app.services import oidc as oidc_service
from app.services.auth_revocation import (
    bump_revocation_generation,
    read_revocation_generation,
    revocation_generation_unchanged,
)
from app.services.hashed_tokens import hash_token
from app.services.oidc import linking
from app.services.oidc import users as oidc_users
from app.services.user_lock import lock_user_row, take_sqlite_write_lock
from app.utils.datetime_utils import utc_now
from tests._lock_order import (
    NKU,
    PARK_DEADLINE,
    PARTY_HEADER,
    Account,
    Crossing,
    Hook,
    Links,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    settings_backup,
    waits_on_users,
    wrap_after,
)
from tests._lock_waits import gave_up_waiting
from tests.integration._oidc_refusals import assert_sent_to_login, sets_auth_cookie
from tests.integration._secret_helpers import Keep

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]
type Seed = Callable[..., Coroutine[Any, Any, None]]

PASSWORD = "testpassword123"
LINK_EXPIRED = {"detail": "Link expired, please log in again"}

ISSUER = "https://auth.example.com"
OTHER_ISSUER = "https://other.example.com"
CLIENT = "garage-client"
USABLE = {"oidc_enabled": "true", "oidc_issuer_url": ISSUER, "oidc_client_id": CLIENT}

# The service each route commits the account change in, before it issues.
GAP = {
    "callback": "create_or_update_user_from_oidc",
    "link": "validate_and_consume_pending_link",
}

_STATE = {
    "redirect_uri": "http://test/api/auth/oidc/callback",
    "code_verifier": "verifier",
    "nonce": "nonce",
}
_METADATA = {
    "issuer": "https://idp.example",
    "authorization_endpoint": "https://idp.example/authorize",
    "token_endpoint": "https://idp.example/token",
    "jwks_uri": "https://idp.example/jwks",
}
_TOKENS = {"id_token": "id-token"}


@pytest_asyncio.fixture(autouse=True)
async def _oidc_rows(db_session: AsyncSession) -> AsyncIterator[None]:
    """Start with no oidc_* settings and put the originals back afterwards."""
    rows = (await db_session.execute(select(Setting).where(Setting.key.like("oidc_%")))).scalars()
    saved = [(r.key, r.value, r.category, r.description, r.encrypted) for r in rows]
    await db_session.execute(delete(Setting).where(Setting.key.like("oidc_%")))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(Setting).where(Setting.key.like("oidc_%")))
    for key, value, category, description, encrypted in saved:
        db_session.add(
            Setting(
                key=key,
                value=value,
                category=category,
                description=description,
                encrypted=encrypted,
            )
        )
    await db_session.commit()


@pytest_asyncio.fixture
async def seed(db_session: AsyncSession, keep_rows: Keep) -> Seed:
    """Set sign-in rows for one test; keep_rows and `_oidc_rows` put them back."""
    await keep_rows("auth_mode", "two_factor_policy")

    async def _seed(**values: str) -> None:
        for key, value in values.items():
            await db_session.execute(delete(Setting).where(Setting.key == key))
            db_session.add(Setting(key=key, value=value))
        await db_session.commit()

    return _seed


def _claims(**given: Any) -> dict[str, Any]:
    """ID token claims; anything not given is unique, so it matches nothing."""
    tag = uuid.uuid4().hex[:10]
    return {
        "sub": f"sub-{tag}",
        "email": f"sso_{tag}@example.com",
        "preferred_username": f"sso_{tag}",
        "name": "Claimed Name",
        **given,
    }


@contextmanager
def _idp(claims: dict[str, Any], *, after_state: Hook | None = None) -> Generator[None]:
    """A valid state, then discovery, a token exchange and these claims.

    `after_state` runs once, inside the state consume. That's a mock here, and
    wrap_after's patch of it would outlive this one, so it's the mock's side
    effect instead (PF-4).
    """
    fired = False

    async def consume(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal fired
        if after_state is not None and not fired:
            fired = True
            await after_state()
        return DEFAULT

    with (
        patch(
            "app.services.oidc.validate_and_consume_state",
            new_callable=AsyncMock,
            return_value=dict(_STATE),
            side_effect=consume,
        ),
        patch(
            "app.services.oidc.get_provider_metadata",
            new_callable=AsyncMock,
            return_value=dict(_METADATA),
        ),
        patch(
            "app.services.oidc.exchange_code_for_tokens",
            new_callable=AsyncMock,
            return_value=dict(_TOKENS),
        ),
        patch("app.services.oidc.verify_id_token", new_callable=AsyncMock, return_value=claims),
    ):
        yield


def _callback(client: AsyncClient) -> Coroutine[Any, Any, Response]:
    return client.get(
        "/api/auth/oidc/callback",
        params={"code": "code", "state": "state"},
        follow_redirects=False,
    )


def _link_account(
    client: AsyncClient, raw: str, user_agent: str | None = None
) -> Coroutine[Any, Any, Response]:
    headers = {} if user_agent is None else {"User-Agent": user_agent}
    return client.post(
        "/api/auth/oidc/link-account",
        json={"token": raw, "password": PASSWORD},
        headers=headers,
    )


def _provider_change(
    client: AsyncClient, admin: Account, issuer: str = OTHER_ISSUER
) -> Coroutine[Any, Any, Response]:
    """The admin's save of a new issuer, as the "admin" party."""
    return client.put(
        "/api/settings/oidc_issuer_url",
        json={"value": issuer},
        headers={**admin.headers, PARTY_HEADER: "admin"},
    )


async def _email(sessions: Sessions, user_id: int) -> str:
    async with sessions() as s:
        user = await s.get(User, user_id)
        assert user is not None
        return user.email


async def _pending_sub(sessions: Sessions, raw: str) -> str:
    """The subject a pending link carries, read straight off its row."""
    async with sessions() as s:
        link = await s.get(OIDCPendingLink, hash_token(raw))
        assert link is not None
        sub = json.loads(link.oidc_claims)["sub"]
        assert isinstance(sub, str)
        return sub


async def _sessions_of(sessions: Sessions, user_id: int) -> int:
    async with sessions() as s:
        count = select(func.count()).select_from(AuthSession).where(AuthSession.user_id == user_id)
        return await s.scalar(count) or 0


async def _linked(sessions: Sessions, sub: str) -> bool:
    """Whether any account is linked to `sub`."""
    async with sessions() as s:
        return await s.scalar(select(User.id).where(User.oidc_subject == sub)) is not None


async def _forget(sessions: Sessions, sub: str) -> None:
    """Delete the account a callback created for `sub`, if it made one."""
    async with sessions() as s:
        ids = list((await s.scalars(select(User.id).where(User.oidc_subject == sub))).all())
        if ids:
            await s.execute(delete(AuditLog).where(AuditLog.user_id.in_(ids)))
            await s.execute(delete(User).where(User.id.in_(ids)))
            await s.commit()


async def _sign_in(
    route: str,
    lock_users: LockUsers,
    links: Links,
    db_session: AsyncSession,
    sessions: Sessions,
) -> tuple[Account, str, dict[str, Any] | None, str | None]:
    """Seed one SSO sign-in: the signer, the subject it proves, and its claims or link token.

    The callback signs into an account already linked to the subject. The link
    signs a password account in through a pending link to a new subject.
    """
    signer = await lock_users.make(session=False)
    if route == "callback":
        sub = f"sub-{uuid.uuid4().hex[:10]}"
        await db_session.execute(
            update(User).where(User.id == signer.id).values(oidc_subject=sub, auth_method="oidc")
        )
        await db_session.commit()
        return signer, sub, _claims(sub=sub), None
    raw = await links.make(signer.username)
    return signer, await _pending_sub(sessions, raw), None, raw


def _drive(
    client: AsyncClient,
    claims: dict[str, Any] | None,
    raw: str | None,
    user_agent: str | None = None,
) -> Coroutine[Any, Any, Response]:
    """The sign-in's request: the callback with `claims`, or the link with `raw`.

    `user_agent` tags the link's audit rows, so a test can find its own.
    """
    if claims is not None:
        return _callback(client)
    assert raw is not None
    return _link_account(client, raw, user_agent)


@pytest_asyncio.fixture
async def link_agent(test_sessionmaker: Sessions) -> AsyncIterator[str]:
    """A user agent only this test's link sends; its audit rows go afterwards."""
    agent = f"lockorder-link/{uuid.uuid4().hex}"
    yield agent
    async with test_sessionmaker() as s:
        await s.execute(delete(AuditLog).where(AuditLog.user_agent == agent))
        await s.commit()


async def _link_failures(sessions: Sessions, agent: str) -> list[Any]:
    """The reasons on this test's committed `oidc_link_failed` rows, oldest first."""
    async with sessions() as s:
        rows = await s.execute(
            select(AuditLog)
            .where(AuditLog.user_agent == agent, AuditLog.action == "oidc_link_failed")
            .order_by(AuditLog.id)
        )
        return [(row.user_id, (row.details or {}).get("reason")) for row in rows.scalars()]


async def _free(impatient: Sessions, user_id: int) -> bool:
    """Whether another writer gets SQLite's write lock and the user's row right now."""
    async with impatient() as s:
        try:
            await take_sqlite_write_lock(s)
            await lock_user_row(s, user_id)
        except DBAPIError as exc:
            if gave_up_waiting(exc):
                return False
            raise
        await s.rollback()
    return True


async def _generation_free(impatient: Sessions) -> bool:
    """Whether a sweep's bump gets the generation row right now. It's rolled back."""
    async with impatient() as s:
        try:
            await bump_revocation_generation(s)
        except DBAPIError as exc:
            if gave_up_waiting(exc):
                return False
            raise
        await s.rollback()
    return True


def _on_return(
    monkeypatch: pytest.MonkeyPatch,
    sessions: Sessions,
    probe: Callable[[], Coroutine[Any, Any, bool]],
) -> list[bool]:
    """Give each request its own session, and record `probe()` once the route returns.

    That's after the route's last statement and before its session closes, so a
    refusal that kept its locks until the close shows up as False.
    """
    free: list[bool] = []

    async def per_request() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session
            free.append(await probe())

    monkeypatch.setitem(app.dependency_overrides, get_db, per_request)
    return free


def _free_on_return(
    monkeypatch: pytest.MonkeyPatch, sessions: Sessions, impatient: Sessions, user_id: int
) -> list[bool]:
    """`_on_return` with `_free`: SQLite's write lock and the user's row."""
    return _on_return(monkeypatch, sessions, lambda: _free(impatient, user_id))


def _free_at_link_audit(
    monkeypatch: pytest.MonkeyPatch, sessions: Sessions, impatient: Sessions, user_id: int
) -> list[bool]:
    """Give each request its own session, and record `_free` as it flushes a link failure.

    That's the `oidc_link_failed` row's flush, so a refusal that wrote its row
    while still holding the fence and the user's row shows up as False.
    """
    free: list[bool] = []

    def before_flush(session: Any, _context: Any, _instances: Any) -> None:
        if any(
            isinstance(row, AuditLog) and row.action == "oidc_link_failed" for row in session.new
        ):
            free.append(await_(_free(impatient, user_id)))

    async def per_request() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            event.listen(session.sync_session, "before_flush", before_flush)
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, per_request)
    return free


def _sweeper(
    kind: str,
    client: AsyncClient,
    admin: Account,
    sessions: Sessions,
    tmp_path: Path,
    swept: list[Any],
) -> Hook:
    """A sweep run to completion; each step's result, or its exception, goes in `swept`."""

    async def run() -> None:
        try:
            if kind == "provider":
                swept.append(await _provider_change(client, admin))
            elif kind == "provider_round_trip":
                swept.append(await _provider_change(client, admin))
                swept.append(await _provider_change(client, admin, ISSUER))
            elif kind in ("mode_switch", "mode_to_oidc"):
                mode = "local" if kind == "mode_switch" else "oidc"
                swept.append(
                    await client.put(
                        "/api/settings/auth_mode", json={"value": mode}, headers=admin.headers
                    )
                )
            elif kind == "sso_off":
                swept.append(
                    await client.put(
                        "/api/settings/oidc_enabled", json={"value": "false"}, headers=admin.headers
                    )
                )
            else:
                service, filename = settings_backup(tmp_path, {"oidc_issuer_url": OTHER_ISSUER})
                async with sessions() as r:
                    swept.append(
                        await service.restore_settings_backup(filename, r, create_safety=False)
                    )
        except Exception as exc:
            swept.append(exc)

    return run


@pytest.mark.parametrize(
    "sweep_kind", ["provider", "provider_round_trip", "mode_switch", "mode_to_oidc", "restore"]
)
@pytest.mark.parametrize("route", ["callback", "link"])
async def test_sweep_in_the_sso_issuance_gap(
    client: AsyncClient,
    db_session: AsyncSession,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    link_agent: str,
    route: str,
    sweep_kind: str,
) -> None:
    # On main the route issues its session after the sweep's delete, and it
    # survives. Pass 3's settings compare refused the other three, but let the
    # round trip through. Switching local to oidc leaves SSO alone, so only
    # revoke-all runs and its own bump has to refuse the sign-in.
    mode = "local" if sweep_kind == "mode_to_oidc" else "oidc"
    await seed(auth_mode=mode, two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    signer, sub, claims, raw = await _sign_in(
        route, lock_users, links, db_session, test_sessionmaker
    )
    swept: list[Any] = []
    sweep = _sweeper(sweep_kind, client, admin, test_sessionmaker, tmp_path, swept)
    wrap_after(monkeypatch, oidc_service, GAP[route], sweep)

    async with party_sessions(test_sessionmaker):
        with _idp(claims) if claims is not None else nullcontext():
            response = await _drive(client, claims, raw, link_agent)

    results = [landed(outcome) for outcome in swept]
    assert len(results) == (2 if sweep_kind == "provider_round_trip" else 1)
    if sweep_kind != "restore":
        # The round trip keeps both responses and checks each.
        assert [result.status_code for result in results] == [200] * len(results)
    if sweep_kind == "provider_round_trip":
        async with test_sessionmaker() as s:
            issuer = await s.get(Setting, "oidc_issuer_url")
            assert issuer is not None and issuer.value == ISSUER
    if route == "callback":
        assert_sent_to_login(response, "expired")
        assert not sets_auth_cookie(response)
    else:
        assert (response.status_code, response.json()) == (401, LINK_EXPIRED)
        # b4c17838 wrote no row for a refusal at issuance.
        assert await _link_failures(test_sessionmaker, link_agent) == [
            (None, LINK_EXPIRED["detail"])
        ]
    assert await _sessions_of(test_sessionmaker, signer.id) == 0
    if route == "link":
        # The link landed before the sweep; only its session is refused.
        async with test_sessionmaker() as s:
            user = await s.get(User, signer.id)
            assert user is not None and user.oidc_subject == sub


@pytest.mark.parametrize("route", ["callback", "link"])
async def test_sso_issuance_holds_the_user_row(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    db_session: AsyncSession,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    # On main the sign-in holds only the session insert's key share on its user
    # row there. The save doesn't wait, its delete can't see the uncommitted
    # session, and the session survives.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    signer, _sub, claims, raw = await _sign_in(
        route, lock_users, links, db_session, test_sessionmaker
    )
    wrap_after(monkeypatch, oidc_routes, "issue_authenticated_session", crossing.park)

    async with party_sessions(test_sessionmaker):
        with _idp(claims) if claims is not None else nullcontext():
            sign_in, save = await crossing.run(
                _drive(client, claims, raw), lambda: _provider_change(client, admin)
            )

    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(sign_in)
    if route == "callback":
        assert response.status_code == 302, response.text
        assert urlsplit(response.headers["location"]).path == "/auth/oidc/success"
    else:
        assert response.status_code == 200, response.text
    assert landed(save).status_code == 200
    # It held the row first, so it signed in, and the save then signed it out.
    assert await _sessions_of(test_sessionmaker, signer.id) == 0


async def test_sweep_before_the_pending_link_commits(
    client: AsyncClient,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # On main the pending link lands after the sweep's delete. The callback
    # redirects to /auth/link-account with the token in the fragment, and a link
    # request then accepts claims from the provider the admin just replaced.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    account = await lock_users.make(session=False)
    # The claimed username matches nothing, so only the email step finds the account.
    claims = _claims(email=await _email(test_sessionmaker, account.id))
    swept: list[Any] = []
    sweep = _sweeper("provider", client, admin, test_sessionmaker, tmp_path, swept)
    wrap_after(monkeypatch, linking, "_cleanup_expired_pending_links", sweep)

    async with party_sessions(test_sessionmaker):
        with _idp(claims):
            response = await _callback(client)

    (result,) = swept
    assert landed(result).status_code == 200
    assert_sent_to_login(response, "expired")
    async with test_sessionmaker() as s:
        pending = (
            select(func.count())
            .select_from(OIDCPendingLink)
            .where(OIDCPendingLink.username == account.username)
        )
        assert await s.scalar(pending) == 0


async def _first_sign_in_while_parked[T](
    client: AsyncClient,
    crossing: Crossing,
    sessions: Sessions,
    claims: dict[str, Any],
    sweep: Callable[[], Coroutine[Any, Any, T]],
) -> tuple[Response, T | BaseException, bool]:
    """Run a first SSO sign-in while `sweep` sits parked, holding what it took.

    The sweep starts inside the callback, right after its state consume, so after
    the snapshot and before the new account exists. The callback then goes on
    while it's parked. Returns whether an account for the claims was left once
    both finished; it's deleted afterwards either way.
    """
    sweeps: list[asyncio.Task[T]] = []

    async def launch() -> None:
        sweeps.append(asyncio.create_task(sweep()))
        await asyncio.wait_for(crossing.holding.wait(), PARK_DEADLINE)

    try:
        with _idp(claims, after_state=launch):
            response = await _callback(client)
        await crossing.mark()
        assert len(sweeps) == 1, "the sweep never started"
        (outcome,) = await asyncio.gather(*sweeps, return_exceptions=True)
        created = await _linked(sessions, claims["sub"])
    finally:
        await crossing.mark()
        await asyncio.gather(*sweeps, return_exceptions=True)
        await _forget(sessions, claims["sub"])
    return response, outcome, created


async def test_sweep_vs_first_sso_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
) -> None:
    # On main, and with pass 3's settings compare, the callback never waits. Its
    # session lands after the save's delete and survives it.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    claims = _claims()  # matches no account, and auto-create is on by default
    park = {"admin": lambda s: after_statement(s, "delete", "auth_sessions", crossing.park)}

    async with party_sessions(test_sessionmaker, park):
        response, save, created = await _first_sign_in_while_parked(
            client, crossing, test_sessionmaker, claims, lambda: _provider_change(client, admin)
        )

    assert "auth_revocation_generation" in (
        crossing.waited_on or ""
    )  # the check's insert or its FOR SHARE
    assert landed(save).status_code == 200
    assert_sent_to_login(response, "expired")
    # An overtaken callback commits nothing, its new account included (R1-H4).
    assert created is False


async def test_policy_restore_vs_first_sso_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    tmp_path: Path,
) -> None:
    # The restore's sweeps go SSO revoke, then policy, so its first session
    # delete comes after the bump. With the policy sweep first (Task 8's M5) that
    # delete comes before it: the callback never waits and signs in.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    await lock_users.make(admin=True)
    claims = _claims()
    service, filename = settings_backup(
        tmp_path, {"two_factor_policy": "all", "oidc_issuer_url": OTHER_ISSUER}
    )

    async def restore() -> dict[str, Any]:
        async with test_sessionmaker() as r:
            after_statement(r, "delete", "auth_sessions", crossing.park)
            return await service.restore_settings_backup(filename, r, create_safety=False)

    async with party_sessions(test_sessionmaker):
        response, restored, created = await _first_sign_in_while_parked(
            client, crossing, test_sessionmaker, claims, restore
        )

    assert "auth_revocation_generation" in (crossing.waited_on or "")
    assert landed(restored)["two_factor_policy_changed"] is True
    assert_sent_to_login(response, "expired")
    assert created is False


@pytest.mark.parametrize("step", ["subject_match", "new_account"])
async def test_overtaken_callback_commits_nothing(
    client: AsyncClient,
    db_session: AsyncSession,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    tmp_path: Path,
    step: str,
) -> None:
    # Without the check before the service's commit, the account change lands
    # even though the sweep refuses the session: the arm gets spent, or a new
    # account gets made, for a sign-in that never finishes (R1-H4).
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    account: Account | None = None
    claims = _claims()
    if step == "subject_match":
        account = await lock_users.make(session=False)
        await db_session.execute(
            update(User)
            .where(User.id == account.id)
            .values(
                oidc_subject=claims["sub"],
                auth_method="oidc",
                oidc_relink_until=utc_now() + timedelta(minutes=30),
            )
        )
        await db_session.commit()
    swept: list[Any] = []
    sweep = _sweeper("provider", client, admin, test_sessionmaker, tmp_path, swept)

    try:
        async with party_sessions(test_sessionmaker):
            with _idp(claims, after_state=sweep):
                response = await _callback(client)
        created = await _linked(test_sessionmaker, claims["sub"])
    finally:
        if account is None:
            await _forget(test_sessionmaker, claims["sub"])

    (result,) = swept
    assert landed(result).status_code == 200
    assert_sent_to_login(response, "expired")
    if account is None:
        assert created is False
        return
    async with test_sessionmaker() as s:
        user = await s.get(User, account.id)
        assert user is not None
        # Step 1 would have cleared the arm and stamped the sign-in.
        assert user.oidc_relink_until is not None and user.last_login is None
    assert await _sessions_of(test_sessionmaker, account.id) == 0


async def test_matched_account_deleted_before_its_update(
    client: AsyncClient,
    db_session: AsyncSession,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The subject match reads the account without a lock, so a delete can land
    # before its UPDATE. That UPDATE matches nothing, and b4c17838 let the
    # StaleDataError out as a 500 (Fable F-1).
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    account = await lock_users.make(session=False)
    claims = _claims()
    await db_session.execute(
        update(User)
        .where(User.id == account.id)
        .values(oidc_subject=claims["sub"], auth_method="oidc")
    )
    await db_session.commit()
    dropped: list[int] = []

    async def drop() -> None:
        # An admin deleted the account right after the sign-in matched it.
        async with test_sessionmaker() as s:
            gone = await s.execute(delete(User).where(User.id == account.id))
            await s.commit()
            dropped.append(cast(CursorResult[Any], gone).rowcount)

    async def per_request() -> AsyncIterator[AsyncSession]:
        async with test_sessionmaker() as session:
            # Nothing before the service reads users, so this is the subject match.
            after_statement(session, "select", "users", drop)
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, per_request)

    with _idp(claims):
        response = await _callback(client)

    assert dropped == [1]
    assert_sent_to_login(response, "expired")
    assert not sets_auth_cookie(response)
    async with test_sessionmaker() as s:
        assert await s.get(User, account.id) is None
    assert await _sessions_of(test_sessionmaker, account.id) == 0


async def test_account_change_holds_the_user_row(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    db_session: AsyncSession,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The account change goes out before its check, so the sign-in holds its
    # user row before the generation row. Checked first, the save's bump would
    # wait on the check, and the sign-in's commit on the save's user rows.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    signer, _sub, claims, _raw = await _sign_in(
        "callback", lock_users, links, db_session, test_sessionmaker
    )
    assert claims is not None
    wrap_after(monkeypatch, oidc_users, "revocation_generation_unchanged", crossing.park)

    async with party_sessions(test_sessionmaker):
        with _idp(claims):
            sign_in, save = await crossing.run(
                _callback(client), lambda: _provider_change(client, admin)
            )

    assert waits_on_users(crossing.waited_on, NKU)
    assert_sent_to_login(landed(sign_in), "expired")
    assert landed(save).status_code == 200
    assert await _sessions_of(test_sessionmaker, signer.id) == 0


async def test_sweep_waits_for_a_checked_pending_link(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The check holds the generation row FOR SHARE, so a save that starts after
    # it waits for the link's commit and its delete then takes the link. With a
    # plain read the delete runs first, can't see the link yet, and it outlives
    # the provider change.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    account = await lock_users.make(session=False)
    claims = _claims(email=await _email(test_sessionmaker, account.id))
    async with test_sessionmaker() as s:
        # The row exists, so the check's insert takes nothing and only its
        # share lock holds the bump.
        await revocation_generation_unchanged(s, 0)
        await s.commit()
    wrap_after(monkeypatch, linking, "revocation_generation_unchanged", crossing.park)

    async with party_sessions(test_sessionmaker):
        with _idp(claims):
            sign_in, save = await crossing.run(
                _callback(client), lambda: _provider_change(client, admin)
            )

    assert "auth_revocation_generation" in (crossing.waited_on or "")
    response = landed(sign_in)
    assert response.status_code == 302, response.text
    assert urlsplit(response.headers["location"]).path == "/auth/link-account"
    assert landed(save).status_code == 200
    async with test_sessionmaker() as s:
        pending = (
            select(func.count())
            .select_from(OIDCPendingLink)
            .where(OIDCPendingLink.username == account.username)
        )
        assert await s.scalar(pending) == 0


def _late_issuance(
    lock_users: LockUsers, sessions: Sessions, seen: int
) -> Callable[[], Coroutine[Any, Any, bool]]:
    """An issuance's two waits, for an account committed after the sweep's user scan.

    A real callback gets there when its account change checked the generation
    before the sweep's bump, and committed while the bump waited for that check.
    """

    async def issue() -> bool:
        late = await lock_users.make(session=False)
        async with sessions() as i:
            await lock_user_row(i, late.id)
            checked = await revocation_generation_unchanged(i, seen)
            await i.rollback()
            return checked

    return issue


async def test_one_user_scan_per_sweep_transaction(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main there's no generation. With pass 4's second scan, revoke-all wants
    # the late account's row, which I holds while it waits on the generation
    # row: a deadlock.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    async with test_sessionmaker() as s0:
        seen = await read_revocation_generation(s0)
    # After the SSO revoke scanned the users and bumped, before revoke-all.
    wrap_after(monkeypatch, settings_routes, "revoke_sso_sessions_if_needed", crossing.park)

    async with party_sessions(test_sessionmaker):
        switch, checked = await crossing.run(
            client.put("/api/settings/auth_mode", json={"value": "local"}, headers=admin.headers),
            _late_issuance(lock_users, test_sessionmaker, seen),
        )

    assert "auth_revocation_generation" in (crossing.waited_on or "")
    assert landed(switch).status_code == 200
    assert landed(checked) is False  # it waited for the switch, then saw the bump


@pytest.mark.parametrize("case", ["batch", "restore"])
async def test_one_user_scan_across_three_sweeps(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    # The mode, SSO and the policy change together, so the SSO revoke, revoke-all
    # and the policy sweep run in one transaction. A scan in the policy sweep,
    # after revoke-all's bump, would want the late account's row, which I holds
    # while it waits on the generation row: a deadlock.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    async with test_sessionmaker() as s0:
        seen = await read_revocation_generation(s0)
    changes = {"auth_mode": "local", "two_factor_policy": "all"}
    first: Coroutine[Any, Any, Any]
    if case == "batch":
        wrap_after(monkeypatch, settings_routes, "revoke_all_auth_sessions", crossing.park)
        first = client.post(
            "/api/settings/batch", json={"settings": changes}, headers=admin.headers
        )
    else:
        wrap_after(monkeypatch, backup_service, "revoke_all_auth_sessions", crossing.park)
        service, filename = settings_backup(tmp_path, changes)

        async def restore() -> dict[str, Any]:
            async with test_sessionmaker() as r:
                return await service.restore_settings_backup(filename, r, create_safety=False)

        first = restore()

    async with party_sessions(test_sessionmaker):
        saved, checked = await crossing.run(
            first, _late_issuance(lock_users, test_sessionmaker, seen)
        )

    assert "auth_revocation_generation" in (crossing.waited_on or "")
    result = landed(saved)
    if case == "batch":
        assert isinstance(result, Response) and result.status_code == 200
    else:
        assert isinstance(result, dict)
        assert result["auth_mode_changed"] is True
        assert result["two_factor_policy_changed"] is True
    assert landed(checked) is False


@pytest.mark.parametrize("route", ["callback", "link"])
async def test_subject_changed_before_issuance(
    client: AsyncClient,
    db_session: AsyncSession,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    impatient: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    link_agent: str,
    route: str,
) -> None:
    # On main the route issues the session to an account now linked to another subject.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    signer, _sub, claims, raw = await _sign_in(
        route, lock_users, links, db_session, test_sessionmaker
    )

    async def relink() -> None:
        # Another callback that relinked the account in the gap.
        async with test_sessionmaker() as s:
            await s.execute(
                update(User).where(User.id == signer.id).values(oidc_subject="sub-other")
            )
            await s.commit()

    wrap_after(monkeypatch, oidc_service, GAP[route], relink)
    if route == "callback":
        free = _free_on_return(monkeypatch, test_sessionmaker, impatient, signer.id)
    else:
        free = _free_at_link_audit(monkeypatch, test_sessionmaker, impatient, signer.id)

    with _idp(claims) if claims is not None else nullcontext():
        response = await _drive(client, claims, raw, link_agent)

    if route == "callback":
        assert_sent_to_login(response, "failed")
        # It let the fence and the row go at the refusal, not when its session closed.
        assert free == [True]
    else:
        assert (response.status_code, response.json()) == (401, LINK_EXPIRED)
        # b4c17838 wrote no row for a refusal at issuance.
        assert await _link_failures(test_sessionmaker, link_agent) == [
            (None, LINK_EXPIRED["detail"])
        ]
        # It let the fence and the row go before that row, not at its commit.
        assert free == [True]
    assert await _sessions_of(test_sessionmaker, signer.id) == 0
    async with test_sessionmaker() as s:
        user = await s.get(User, signer.id)
        assert user is not None and user.oidc_subject == "sub-other"


@pytest.mark.parametrize("route", ["callback", "link"])
async def test_account_deleted_before_issuance(
    client: AsyncClient,
    db_session: AsyncSession,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    impatient: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    link_agent: str,
    route: str,
) -> None:
    # On main the route issues to the account it already had, and the session's
    # FK answers a 500. The re-read under the lock finds nothing and refuses.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    signer, _sub, claims, raw = await _sign_in(
        route, lock_users, links, db_session, test_sessionmaker
    )

    async def drop() -> None:
        # An admin deleted the account in the gap.
        async with test_sessionmaker() as s:
            await s.execute(delete(User).where(User.id == signer.id))
            await s.commit()

    wrap_after(monkeypatch, oidc_service, GAP[route], drop)
    if route == "callback":
        free = _free_on_return(monkeypatch, test_sessionmaker, impatient, signer.id)
    else:
        free = _free_at_link_audit(monkeypatch, test_sessionmaker, impatient, signer.id)

    with _idp(claims) if claims is not None else nullcontext():
        response = await _drive(client, claims, raw, link_agent)

    if route == "callback":
        assert_sent_to_login(response, "failed")
        # It let the fence go at the refusal, not when its session closed.
        assert free == [True]
    else:
        assert (response.status_code, response.json()) == (401, LINK_EXPIRED)
        # b4c17838 wrote no row for a refusal at issuance.
        assert await _link_failures(test_sessionmaker, link_agent) == [
            (None, LINK_EXPIRED["detail"])
        ]
        # It let the fence and the row go before that row, not at its commit.
        assert free == [True]
    async with test_sessionmaker() as s:
        assert await s.get(User, signer.id) is None
    assert await _sessions_of(test_sessionmaker, signer.id) == 0


async def test_stale_callback_keeps_a_new_relink(
    client: AsyncClient,
    db_session: AsyncSession,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    tmp_path: Path,
) -> None:
    # On main the stale callback spends the arm, moves the subject and signs in
    # after the sweep. With pass 4's plan only its session is refused.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    account = await lock_users.make(session=False)
    await db_session.execute(
        update(User)
        .where(User.id == account.id)
        .values(oidc_relink_until=utc_now() + timedelta(minutes=30), oidc_subject="sub-old")
    )
    await db_session.commit()
    # A new subject on the account's email, so the callback takes the relink path.
    claims = _claims(email=await _email(test_sessionmaker, account.id))
    swept: list[Any] = []
    sweep = _sweeper("provider", client, admin, test_sessionmaker, tmp_path, swept)

    async with party_sessions(test_sessionmaker):
        with _idp(claims, after_state=sweep):
            response = await _callback(client)

    (result,) = swept
    assert landed(result).status_code == 200
    assert_sent_to_login(response, "expired")
    async with test_sessionmaker() as s:
        user = await s.get(User, account.id)
        assert user is not None
        assert user.oidc_subject == "sub-old" and user.oidc_relink_until is not None
        used = (
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "oidc_relink_used", AuditLog.user_id == account.id)
        )
        assert await s.scalar(used) == 0
    assert await _sessions_of(test_sessionmaker, account.id) == 0


async def test_disable_during_sso_login_start(
    client: AsyncClient,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    tmp_path: Path,
) -> None:
    # On main the login redirects to the provider, and its state row outlives the
    # disable. The callback never reads oidc_enabled, so it could still finish it.
    await seed(auth_mode="local", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    sweeps: list[Any] = []
    disable = _sweeper("sso_off", client, admin, test_sessionmaker, tmp_path, sweeps)

    async def disable_then_discover(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        # After the login read the generation and found SSO on, before its state row.
        await disable()
        return {"authorization_endpoint": "https://auth.example.com/authorize"}

    async with party_sessions(test_sessionmaker):
        with patch(
            "app.services.oidc.get_provider_metadata",
            new_callable=AsyncMock,
            side_effect=disable_then_discover,
        ):
            response = await client.get("/api/auth/oidc/login", follow_redirects=False)

    (swept,) = sweeps
    assert landed(swept).status_code == 200
    assert_sent_to_login(response, "failed")
    async with test_sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(OIDCState)) == 0


async def test_disable_after_the_login_reads_its_config(
    client: AsyncClient,
    impatient: Sessions,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Read after the config, the generation would already hold this disable, and
    # the state row would commit after it. The refusal also lets the generation
    # row go right then, not when its session closes.
    await seed(auth_mode="local", two_factor_policy="off", **USABLE)
    admin = await lock_users.make(admin=True)
    sweeps: list[Any] = []
    disable = _sweeper("sso_off", client, admin, test_sessionmaker, tmp_path, sweeps)
    wrap_after(monkeypatch, oidc_service, "get_oidc_config", disable)
    free = _on_return(monkeypatch, test_sessionmaker, lambda: _generation_free(impatient))

    with patch(
        "app.services.oidc.get_provider_metadata",
        new_callable=AsyncMock,
        return_value={"authorization_endpoint": "https://auth.example.com/authorize"},
    ):
        response = await client.get("/api/auth/oidc/login", follow_redirects=False)

    (swept,) = sweeps
    assert landed(swept).status_code == 200
    assert_sent_to_login(response, "failed")
    # The disable's request returned first, then the login's.
    assert free == [True, True]
    async with test_sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(OIDCState)) == 0


@pytest.mark.parametrize("route", ["callback", "link"])
async def test_sqlite_issuance_judged_after_its_fence(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    db_session: AsyncSession,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    # Marked at the fence, so the disable commits while the issuance waits there,
    # and its re-read comes after. On main there's no fence and no re-read: the
    # route issues to the account it had, and its insert waits out the parked writer.
    await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
    signer, _sub, claims, raw = await _sign_in(
        route, lock_users, links, db_session, test_sessionmaker
    )
    fence = oidc_routes.take_sqlite_write_lock

    async def mark_then_fence(db: AsyncSession) -> None:
        await crossing.mark()
        await fence(db)

    monkeypatch.setattr(oidc_routes, "take_sqlite_write_lock", mark_then_fence)
    writers: list[asyncio.Task[None]] = []

    async def disable() -> None:
        async with test_sessionmaker() as writer:
            await writer.execute(update(User).where(User.id == signer.id).values(is_active=False))
            await crossing.park()
            await writer.commit()

    async def start_writer() -> None:
        # In the gap, so the service has committed and holds nothing.
        writers.append(asyncio.create_task(disable()))
        await asyncio.wait_for(crossing.holding.wait(), PARK_DEADLINE)

    wrap_after(monkeypatch, oidc_service, GAP[route], start_writer)

    try:
        async with party_sessions(test_sessionmaker):
            with _idp(claims) if claims is not None else nullcontext():
                response = await _drive(client, claims, raw)
        written = await asyncio.gather(*writers, return_exceptions=True)
    finally:
        await crossing.mark()
        await asyncio.gather(*writers, return_exceptions=True)
        async with test_sessionmaker() as s:
            # The backstop's refusal row names the account, not its id.
            await s.execute(delete(AuditLog).where(AuditLog.username == signer.username))
            await s.commit()

    assert len(written) == 1, "the writer never started"
    landed(written[0])
    if route == "callback":
        assert_sent_to_login(response, "account_disabled")
    else:
        assert (response.status_code, response.json()) == (
            403,
            {"detail": "User account is disabled"},
        )
    assert await _sessions_of(test_sessionmaker, signer.id) == 0
