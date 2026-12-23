"""The last active admin can't be disabled, demoted or deleted.

`PUT /auth/users/{id}` had no last-admin check at all, so an admin could
disable or demote the only admin left and lock everyone out of the admin
pages. `DELETE` counted every admin, disabled ones included, and took no
lock, so "disable yourself" racing "delete the other admin" left none.

The guard takes the sign-in settings lock, pre-reads the active admins,
re-reads the target (row-locked on PostgreSQL), then writes, flushes and
re-counts. The race tests hand the pre-read a stale count and lean on the
re-count; the stale re-count tests do the opposite, so each half has a test
that fails without it. The target is judged from the re-read, never the
route's first read, because a disabled admin can be enabled in between.

The shared database already holds active admins (`testuser`, `family_admin`),
so `sole_admin` switches every other active admin off, checks the target is
the only one left, and `flags_restored` puts every user's flags back.

In local mode with SSO off only an admin with a password can sign in, so the
same guard, pre-read and re-count both, also keeps the last active admin with
a password there (`TestWithSsoOffTheLastPasswordAdminStays`).
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import pytest
import pytest_asyncio
from fastapi import Depends, HTTPException
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.database import get_db
from app.main import app
from app.models.settings import Setting
from app.models.user import User
from app.routes import auth as auth_routes
from app.services.auth import get_current_admin_user
from app.services.auth_settings import (
    SSO_OFF_NO_ADMIN_DETAIL,
    AuthSettingsConflictError,
    admins_need_a_password,
    ensure_local_mode_usable,
    lock_auth_settings,
    password_admin_filter,
)
from app.utils.datetime_utils import utc_now
from tests._lock_waits import gave_up_waiting, impatient_engine
from tests.auth_helpers import session_headers

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# argon2id of "testpassword123", as in tests/conftest.py.
_HASH = "$argon2id$v=19$m=102400,t=2,p=8$NNbLa8SMLODWY2Es68EvLw$hiGLA+DtO213EMAMi8D8gXvvyjP8EVMFIHWp7SlUVnI"
_NAME = "Original Name"
_REFUSED = {
    "disable": "Cannot disable or demote the last active admin",
    "demote": "Cannot disable or demote the last active admin",
    "delete": "Cannot delete the last active admin",
}
_SIGN_IN_KEYS = ("auth_mode", "oidc_enabled", "oidc_issuer_url", "oidc_client_id")
_ISSUER = "https://auth.example.com"
_CLIENT = "garage-client"


@dataclass(frozen=True)
class _Account:
    """Plain values of a created user. A 400 rolls the shared session back and expires the ORM object."""

    id: int
    headers: dict[str, str]


@dataclass(frozen=True)
class _Stored:
    """The committed flags and name of a user row."""

    is_active: bool
    is_admin: bool
    full_name: str | None


@pytest_asyncio.fixture
async def made_users(db_session: AsyncSession) -> AsyncIterator[list[int]]:
    """Collects users a test creates and deletes them afterwards."""
    ids: list[int] = []
    yield ids
    await db_session.rollback()
    await db_session.execute(delete(User).where(User.id.in_(ids)))
    await db_session.commit()


async def _user(
    db_session: AsyncSession,
    made_users: list[int],
    *,
    active: bool,
    admin: bool = True,
    sso_only: bool = False,
) -> _Account:
    """A user with a known name, an admin unless told otherwise, and its own session.

    An SSO-only one has no password and an SSO session, like an account SSO created.
    """
    tag = uuid.uuid4().hex[:10]
    user = User(
        username=f"lastadmin_{tag}",
        email=f"lastadmin_{tag}@example.com",
        hashed_password=None if sso_only else _HASH,
        full_name=_NAME,
        is_active=active,
        is_admin=admin,
    )
    if sso_only:
        user.oidc_subject = f"sub-{tag}"
        user.oidc_provider = "Rauthy"
        user.auth_method = "oidc"
    db_session.add(user)
    await db_session.commit()
    made_users.append(user.id)
    headers = await session_headers(db_session, user, auth_method="oidc" if sso_only else "local")
    return _Account(user.id, headers)


async def _stored(sessionmaker: async_sessionmaker[AsyncSession], user_id: int) -> _Stored | None:
    """The committed row, read over a second session so nothing in the test's identity map leaks in."""
    async with sessionmaker() as fresh:
        user = await fresh.get(User, user_id)
        if user is None:
            return None
        return _Stored(user.is_active, user.is_admin, user.full_name)


async def _active_admin_ids(sessionmaker: async_sessionmaker[AsyncSession]) -> list[int]:
    """The committed active admins, read over a second session."""
    async with sessionmaker() as fresh:
        rows = await fresh.execute(
            select(User.id).where(User.is_admin.is_(True), User.is_active.is_(True))
        )
        return sorted(rows.scalars())


async def _others_commit(
    sessionmaker: async_sessionmaker[AsyncSession], *, enable: int, disable: int
) -> None:
    """Two other admins' requests land: one enables `enable`, one disables `disable`."""
    async with sessionmaker() as other:
        await other.execute(update(User).where(User.id == enable).values(is_active=True))
        await other.execute(update(User).where(User.id == disable).values(is_active=False))
        await other.commit()


@pytest_asyncio.fixture
async def impatient(test_engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions that give up on a held lock after 200 ms instead of waiting it out."""
    engine = impatient_engine(test_engine)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    await engine.dispose()


async def _promote(sessionmaker: async_sessionmaker[AsyncSession], user_id: int) -> str:
    """Another admin makes `user_id` an admin: "landed", or "blocked" on a held lock."""
    async with sessionmaker() as other:
        try:
            await other.execute(update(User).where(User.id == user_id).values(is_admin=True))
            await other.commit()
        except DBAPIError as exc:
            if not gave_up_waiting(exc):
                raise
            return "blocked"
    return "landed"


async def _sso_off_save(sessionmaker: async_sessionmaker[AsyncSession]) -> str:
    """A sign-in settings save turning SSO off, run the way the settings routes run it.

    "landed", "refused" for want of an admin with a password, or "blocked" on a held lock.
    """
    async with sessionmaker() as other:
        try:
            await lock_auth_settings(other)
            await ensure_local_mode_usable(other, {"oidc_enabled": "false"})
        except AuthSettingsConflictError as exc:
            if exc.detail != SSO_OFF_NO_ADMIN_DETAIL:
                raise
            return "refused"
        except (HTTPException, DBAPIError) as exc:
            if not gave_up_waiting(exc):
                raise
            return "blocked"
        await other.execute(
            update(Setting).where(Setting.key == "oidc_enabled").values(value="false")
        )
        await other.commit()
    return "landed"


async def _the_password_rule_holds(sessionmaker: async_sessionmaker[AsyncSession]) -> bool:
    """Whether local sign-in without usable SSO still has an active admin with a password."""
    async with sessionmaker() as fresh:
        if not await admins_need_a_password(fresh):
            return True
        count = await fresh.scalar(select(func.count(User.id)).where(password_admin_filter()))
        return bool(count)


@pytest_asyncio.fixture
async def flags_restored(
    db_session: AsyncSession, test_user: dict[str, object]
) -> AsyncIterator[None]:
    """Snapshot every user's flags and put them back afterwards.

    Takes `test_user` so `testuser` exists before the snapshot. The restore is
    this fixture's teardown, so it still runs when a fixture built on it fails
    its precondition; otherwise `family_admin` and friends would stay disabled
    for the rest of the run.
    """
    rows = await db_session.execute(select(User.id, User.is_active, User.is_admin))
    snapshot = {uid: (active, admin) for uid, active, admin in rows.all()}
    yield
    await db_session.rollback()
    rows = await db_session.execute(select(User.id, User.is_active, User.is_admin))
    for uid, active, admin in rows.all():
        saved = snapshot.get(uid)
        if saved is not None and saved != (active, admin):
            await db_session.execute(
                update(User).where(User.id == uid).values(is_active=saved[0], is_admin=saved[1])
            )
    await db_session.commit()


async def _disable_active_admins(db_session: AsyncSession, *, keep: tuple[int, ...] = ()) -> None:
    """Switch off every active admin except the ones in `keep`."""
    query = update(User).where(User.is_admin.is_(True), User.is_active.is_(True))
    if keep:
        query = query.where(User.id.not_in(keep))
    await db_session.execute(query.values(is_active=False))
    await db_session.commit()


@pytest_asyncio.fixture
async def sole_admin(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    flags_restored: None,
    made_users: list[int],
) -> _Account:
    """A new admin who is the only active one."""
    target = await _user(db_session, made_users, active=True)
    await _disable_active_admins(db_session, keep=(target.id,))
    assert await _active_admin_ids(test_sessionmaker) == [target.id]
    return target


@pytest_asyncio.fixture
async def no_active_admin(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    flags_restored: None,
) -> None:
    """Nobody is an active admin, the state the recovery path starts from."""
    await _disable_active_admins(db_session)
    assert await _active_admin_ids(test_sessionmaker) == []


async def _disabled_admin_calls(db_session: AsyncSession, made_users: list[int]) -> _Account:
    """Make an admin whose row is disabled, and resolve `get_current_admin_user` to them.

    The caller pops the override.
    """
    caller = await _user(db_session, made_users, active=False)

    async def admin_who_was_just_disabled(db: AsyncSession = Depends(get_db)) -> User | None:
        return await db.get(User, caller.id)

    app.dependency_overrides[get_current_admin_user] = admin_who_was_just_disabled
    return caller


@pytest_asyncio.fixture
async def disabled_caller(
    db_session: AsyncSession, made_users: list[int]
) -> AsyncIterator[_Account]:
    """The caller is an admin whose row is already disabled.

    That's the state a delete sees when the caller's own disable committed after
    this request got past auth. The caller is never the target, so this is the
    only way a delete can take out the last active admin.
    """
    yield await _disabled_admin_calls(db_session, made_users)
    app.dependency_overrides.pop(get_current_admin_user, None)


@pytest_asyncio.fixture
async def uncounted_caller(
    op: str,
    db_session: AsyncSession,
    made_users: list[int],
    set_auth_mode: Callable[[str], Awaitable[None]],
) -> AsyncIterator[None]:
    """Who `_reduce` acts as: nobody counted as an active admin, so the target can be the last.

    Every op re-reads its caller after the wait and refuses a disabled admin, so
    this runs with auth off. A disabled admin's row is still there for the
    counts to leave out.
    """
    await set_auth_mode("none")
    await _user(db_session, made_users, active=False)
    yield


@pytest_asyncio.fixture
async def sign_in(
    db_session: AsyncSession, keep_rows: Callable[..., Awaitable[None]]
) -> Callable[..., Awaitable[None]]:
    """Set sign-in rows for one test (None deletes one); keep_rows puts them back."""
    await keep_rows(*_SIGN_IN_KEYS)

    async def _set(**values: str | None) -> None:
        for key, value in values.items():
            await db_session.execute(delete(Setting).where(Setting.key == key))
            if value is not None:
                db_session.add(Setting(key=key, value=value))
        await db_session.commit()

    return _set


@pytest_asyncio.fixture
async def sso_usable(sign_in: Callable[..., Awaitable[None]]) -> None:
    """Local sign-in with working SSO, so an SSO-only admin can sign in too.

    That leaves the plain count as the whole guard. The test database has no
    sign-in rows, which reads as local with SSO off, where the password half
    applies as well.
    """
    await sign_in(
        auth_mode="local", oidc_enabled="true", oidc_issuer_url=_ISSUER, oidc_client_id=_CLIENT
    )


async def _put(client: AsyncClient, target: _Account, body: dict[str, object]) -> Response:
    """The target edits itself, like an admin saving their own Edit User dialog."""
    return await client.put(f"/api/auth/users/{target.id}", json=body, headers=target.headers)


async def _reduce(client: AsyncClient, op: str, target: _Account) -> Response:
    """Disable, demote or delete the target, as whoever `get_current_admin_user` resolves to."""
    if op == "disable":
        return await client.put(f"/api/auth/users/{target.id}", json={"is_active": False})
    if op == "demote":
        return await client.put(f"/api/auth/users/{target.id}", json={"is_admin": False})
    return await client.delete(f"/api/auth/users/{target.id}")


class TestUpdate:
    @pytest.mark.parametrize(
        "change", [{"is_active": False}, {"is_admin": False}], ids=["disable", "demote"]
    )
    async def test_the_last_active_admin_is_refused_and_nothing_is_written(
        self,
        client: AsyncClient,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sole_admin: _Account,
        change: dict[str, object],
    ):
        # A name change rides along, so "nothing written" covers the whole request.
        response = await _put(client, sole_admin, {**change, "full_name": "Changed"})

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _REFUSED["disable"]
        assert await _stored(test_sessionmaker, sole_admin.id) == _Stored(True, True, _NAME)

    async def test_an_inactive_admin_does_not_count(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        sole_admin: _Account,
    ):
        spare = await _user(db_session, made_users, active=False)
        assert await _stored(test_sessionmaker, spare.id) == _Stored(False, True, _NAME)

        response = await _put(client, sole_admin, {"is_active": False})

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _REFUSED["disable"]
        assert await _stored(test_sessionmaker, sole_admin.id) == _Stored(True, True, _NAME)

    async def test_resending_the_flags_unchanged_is_allowed(
        self,
        client: AsyncClient,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sole_admin: _Account,
    ):
        """What the Edit User dialog sends when the flags weren't touched."""
        response = await _put(
            client, sole_admin, {"is_active": True, "is_admin": True, "full_name": "Resaved"}
        )

        assert response.status_code == 200, response.text
        assert await _stored(test_sessionmaker, sole_admin.id) == _Stored(True, True, "Resaved")

    @pytest.mark.parametrize(
        ("other_active", "change", "after"),
        [
            (True, {"is_active": False}, _Stored(False, True, _NAME)),
            (False, {"is_admin": False}, _Stored(False, False, _NAME)),
        ],
        ids=["disable-a-second-active-admin", "demote-an-inactive-admin"],
    )
    async def test_allowed_while_another_active_admin_remains(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        sole_admin: _Account,
        other_active: bool,
        change: dict[str, object],
        after: _Stored,
    ):
        other = await _user(db_session, made_users, active=other_active)
        expected_active = sorted([sole_admin.id, other.id]) if other_active else [sole_admin.id]
        assert await _active_admin_ids(test_sessionmaker) == expected_active
        assert await _stored(test_sessionmaker, other.id) == _Stored(other_active, True, _NAME)

        response = await client.put(
            f"/api/auth/users/{other.id}", json=change, headers=sole_admin.headers
        )

        assert response.status_code == 200, response.text
        assert await _stored(test_sessionmaker, other.id) == after


class TestDelete:
    async def test_a_disabled_caller_cannot_delete_the_last_active_admin(
        self,
        client: AsyncClient,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sole_admin: _Account,
        disabled_caller: _Account,
    ):
        """The old count included disabled admins, so this was a 204 and left none.

        The count still leaves them out, but the caller's re-read after the guard
        lock refuses a disabled admin before it gets that far.
        """
        assert await _stored(test_sessionmaker, disabled_caller.id) == _Stored(False, True, _NAME)

        response = await client.delete(f"/api/auth/users/{sole_admin.id}")

        assert (response.status_code, response.json()) == (
            403,
            {"detail": "User account is inactive"},
        )
        assert await _stored(test_sessionmaker, sole_admin.id) == _Stored(True, True, _NAME)

    @pytest.mark.parametrize(
        "other_active", [True, False], ids=["a-second-active-admin", "an-inactive-admin"]
    )
    async def test_allowed_while_another_active_admin_remains(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        sole_admin: _Account,
        other_active: bool,
    ):
        other = await _user(db_session, made_users, active=other_active)
        assert await _stored(test_sessionmaker, other.id) == _Stored(other_active, True, _NAME)

        response = await client.delete(f"/api/auth/users/{other.id}", headers=sole_admin.headers)

        assert response.status_code == 204, response.text
        assert await _stored(test_sessionmaker, other.id) is None
        assert await _active_admin_ids(test_sessionmaker) == [sole_admin.id]


@pytest.mark.usefixtures("sso_usable")
@pytest.mark.parametrize("op", ["disable", "delete"])
class TestEachHalfOfTheGuardHoldsAlone:
    """With SSO usable, or the password half's own pre-read refuses the sole admin first."""

    async def test_the_recount_catches_a_stale_pre_read(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sole_admin: _Account,
        uncounted_caller: None,
        op: str,
    ):
        """A competitor committed between the pre-read and the write.

        The pre-read says two active admins, the database really has one. Only the
        re-count after the flush can see it.
        """
        real_pre_read = auth_routes._locked_admin_counts
        pre_reads: list[AsyncSession] = []

        async def stale_count(db: AsyncSession) -> auth_routes._AdminCounts:
            pre_reads.append(db)
            return (await real_pre_read(db))._replace(active=2)

        monkeypatch.setattr(auth_routes, "_locked_admin_counts", stale_count)

        response = await _reduce(client, op, sole_admin)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _REFUSED[op]
        # The patched pre-read is the only one; a second, unpatched one would have
        # refused first and this test would prove nothing about the re-count.
        assert len(pre_reads) == 1
        assert await _stored(test_sessionmaker, sole_admin.id) == _Stored(True, True, _NAME)

    async def test_the_pre_read_refuses_before_anything_is_written(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sole_admin: _Account,
        uncounted_caller: None,
        op: str,
    ):
        """With a re-count that would wave it through, the locked pre-read still says no."""
        recounts: list[AsyncSession] = []

        async def stale_recount(db: AsyncSession) -> int:
            recounts.append(db)
            return 1

        monkeypatch.setattr(auth_routes, "_active_admin_count", stale_recount)

        response = await _reduce(client, op, sole_admin)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _REFUSED[op]
        assert recounts == []
        assert await _stored(test_sessionmaker, sole_admin.id) == _Stored(True, True, _NAME)


class TestTheTargetIsJudgedUnderTheLock:
    """The target's flags come from a re-read under the lock, not the route's first read.

    The race: T is a disabled admin and A the only active one. One request
    demotes (or deletes) T and reads it as disabled, so it used to skip the
    guard. Before it writes, another admin enables T and a third disables A.
    The demote then took the last active admin with it.
    """

    @pytest.mark.parametrize("op", ["demote", "delete"])
    async def test_a_target_enabled_after_the_first_read_is_still_guarded(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        sole_admin: _Account,
        uncounted_caller: None,
        op: str,
    ):
        target = await _user(db_session, made_users, active=False)
        assert await _stored(test_sessionmaker, target.id) == _Stored(False, True, _NAME)
        real_lock = auth_routes.lock_auth_settings
        landed: list[bool] = []

        async def others_commit_first(db: AsyncSession) -> None:
            # After the route's first read of T, before its lock.
            await _others_commit(test_sessionmaker, enable=target.id, disable=sole_admin.id)
            landed.append(True)
            await real_lock(db)

        monkeypatch.setattr(auth_routes, "lock_auth_settings", others_commit_first)
        real_recount = auth_routes._active_admin_count
        recounts: list[AsyncSession] = []

        async def recount(db: AsyncSession) -> int:
            recounts.append(db)
            return await real_recount(db)

        monkeypatch.setattr(auth_routes, "_active_admin_count", recount)

        response = await _reduce(client, op, target)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _REFUSED[op]
        assert landed == [True]
        # The locked re-read refused it. A stale one gets the same 400 from the
        # re-count after the write, so this is what tells them apart.
        assert recounts == []
        assert await _stored(test_sessionmaker, target.id) == _Stored(True, True, _NAME)
        assert await _active_admin_ids(test_sessionmaker) == [target.id]

    @pytest.mark.parametrize("op", ["demote", "delete"])
    async def test_on_postgresql_a_target_enabled_just_before_the_re_read_is_judged_on_its_fresh_row(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
        test_engine: AsyncEngine,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        no_active_admin: None,
        uncounted_caller: None,
        op: str,
    ):
        """The pre-read found no active admin, so there's no re-count to fall back on.

        T is enabled between the pre-read and the re-read, which makes it the only
        active admin. Only the re-read can see that; a stale row would let the
        write take the last active admin.
        """
        if test_engine.dialect.name != "postgresql":
            pytest.skip("SQLite's write lock is held from the pre-read on; the next test covers it")
        target = await _user(db_session, made_users, active=False)
        real_re_read = auth_routes._locked_target
        landed: list[bool] = []

        async def enabled_first(db: AsyncSession, user_id: int) -> User:
            async with test_sessionmaker() as other:
                await other.execute(update(User).where(User.id == target.id).values(is_active=True))
                await other.commit()
            landed.append(True)
            return await real_re_read(db, user_id)

        monkeypatch.setattr(auth_routes, "_locked_target", enabled_first)

        response = await _reduce(client, op, target)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _REFUSED[op]
        assert landed == [True]
        assert await _stored(test_sessionmaker, target.id) == _Stored(True, True, _NAME)

    @pytest.mark.parametrize(
        ("op", "status", "after"),
        [("demote", 200, _Stored(False, False, _NAME)), ("delete", 204, None)],
        ids=["demote", "delete"],
    )
    async def test_after_the_re_read_nobody_can_enable_the_target_until_this_write_commits(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        impatient: async_sessionmaker[AsyncSession],
        made_users: list[int],
        sole_admin: _Account,
        uncounted_caller: None,
        op: str,
        status: int,
        after: _Stored | None,
    ):
        """PostgreSQL holds T's row lock, and SQLite the write lock the guard took first."""
        target = await _user(db_session, made_users, active=False)
        real_re_read = auth_routes._locked_target
        outcomes: list[str] = []

        async def others_try_after(db: AsyncSession, user_id: int) -> User:
            user = await real_re_read(db, user_id)
            async with impatient() as other:
                try:
                    await other.execute(
                        update(User).where(User.id == target.id).values(is_active=True)
                    )
                    await other.commit()
                    outcomes.append("landed")
                except DBAPIError as exc:
                    if not gave_up_waiting(exc):
                        raise
                    outcomes.append("blocked")
            return user

        monkeypatch.setattr(auth_routes, "_locked_target", others_try_after)

        response = await _reduce(client, op, target)

        assert outcomes == ["blocked"]
        assert response.status_code == status, response.text
        assert await _stored(test_sessionmaker, target.id) == after
        assert await _active_admin_ids(test_sessionmaker) == [sole_admin.id]


class TestTheRecoveryPath:
    @pytest.mark.parametrize(
        ("op", "status", "after"),
        [("demote", 200, _Stored(False, False, _NAME)), ("delete", 204, None)],
        ids=["demote", "delete"],
    )
    async def test_with_no_active_admin_a_disabled_admin_can_still_be_changed(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        no_active_admin: None,
        uncounted_caller: None,
        op: str,
        status: int,
        after: _Stored | None,
    ):
        """There's no active admin left to protect, so the re-count mustn't refuse this."""
        target = await _user(db_session, made_users, active=False)
        assert await _stored(test_sessionmaker, target.id) == _Stored(False, True, _NAME)

        response = await _reduce(client, op, target)

        assert response.status_code == status, response.text
        assert await _stored(test_sessionmaker, target.id) == after


class TestAuthModeNone:
    """With auth off, `get_current_admin_user` is None: there's no caller to compare or log."""

    async def test_an_update_works_without_a_caller(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        set_auth_mode,
    ):
        member = await _user(db_session, made_users, active=True, admin=False)
        await set_auth_mode("none")

        response = await client.put(f"/api/auth/users/{member.id}", json={"full_name": "Renamed"})

        assert response.status_code == 200, response.text
        assert await _stored(test_sessionmaker, member.id) == _Stored(True, False, "Renamed")

    async def test_a_delete_works_without_a_caller(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        set_auth_mode,
    ):
        member = await _user(db_session, made_users, active=True, admin=False)
        assert await _stored(test_sessionmaker, member.id) is not None
        await set_auth_mode("none")

        response = await client.delete(f"/api/auth/users/{member.id}")

        assert response.status_code == 204, response.text
        assert await _stored(test_sessionmaker, member.id) is None


# Written out, not imported, like `_REFUSED`.
_NO_PASSWORD_ADMIN_LEFT = {
    "disable": (
        "Cannot disable or demote the last active admin with a password while SSO is off "
        "or not set up: no other admin could sign in"
    ),
    "demote": (
        "Cannot disable or demote the last active admin with a password while SSO is off "
        "or not set up: no other admin could sign in"
    ),
    "delete": (
        "Cannot delete the last active admin with a password while SSO is off or not set up: "
        "no other admin could sign in"
    ),
}
_OPS = ["disable", "demote", "delete"]
_STATUS = {"disable": 200, "demote": 200, "delete": 204}
# What a write that goes through leaves; `_take_out` renames on every update.
_AFTER = {
    "disable": _Stored(False, True, "Changed"),
    "demote": _Stored(True, False, "Changed"),
    "delete": None,
}


@dataclass(frozen=True)
class _Admins:
    """The only two active admins: one with a password, one who only has SSO."""

    password: _Account
    sso: _Account


@pytest_asyncio.fixture
async def sso_off_admins(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    flags_restored: None,
    made_users: list[int],
    sign_in: Callable[..., Awaitable[None]],
) -> _Admins:
    """Local sign-in with SSO set up but off, and two active admins.

    The SSO-only one is left over from when SSO was on. It kept the session it
    turned SSO off with, so it can still act.
    """
    await sign_in(
        auth_mode="local", oidc_enabled="false", oidc_issuer_url=_ISSUER, oidc_client_id=_CLIENT
    )
    admins = _Admins(
        password=await _user(db_session, made_users, active=True),
        sso=await _user(db_session, made_users, active=True, sso_only=True),
    )
    await _disable_active_admins(db_session, keep=(admins.password.id, admins.sso.id))
    assert await _active_admin_ids(test_sessionmaker) == sorted([admins.password.id, admins.sso.id])
    return admins


async def _take_out(client: AsyncClient, op: str, target: _Account, actor: _Account) -> Response:
    """`actor` disables, demotes or deletes `target`. An update renames it too."""
    if op == "delete":
        return await client.delete(f"/api/auth/users/{target.id}", headers=actor.headers)
    change = {"is_active": False} if op == "disable" else {"is_admin": False}
    return await client.put(
        f"/api/auth/users/{target.id}",
        json={**change, "full_name": "Changed"},
        headers=actor.headers,
    )


async def _take_out_password_admin(client: AsyncClient, op: str, admins: _Admins) -> Response:
    """The password admin disables or demotes themselves.

    Nobody can delete themselves, so the SSO admin does the delete.
    """
    actor = admins.sso if op == "delete" else admins.password
    return await _take_out(client, op, admins.password, actor)


class TestWithSsoOffTheLastPasswordAdminStays:
    """In local mode with SSO off, only an admin with a password can sign in.

    The plain count let the password admin go while an SSO-only admin was still
    active, and then nobody could sign in. With SSO usable (hybrid) the SSO
    admin can sign in, so the plain count is still the rule there.
    """

    @pytest.mark.parametrize("op", _OPS)
    async def test_the_last_password_admin_is_refused_and_nothing_is_written(
        self,
        client: AsyncClient,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sso_off_admins: _Admins,
        op: str,
    ):
        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _NO_PASSWORD_ADMIN_LEFT[op]
        assert await _stored(test_sessionmaker, sso_off_admins.password.id) == _Stored(
            True, True, _NAME
        )

    @pytest.mark.parametrize("op", _OPS)
    async def test_with_sso_usable_the_sso_admin_can_still_sign_in_so_it_goes_through(
        self,
        client: AsyncClient,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sign_in: Callable[..., Awaitable[None]],
        sso_off_admins: _Admins,
        op: str,
    ):
        await sign_in(oidc_enabled="true")

        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert response.status_code == _STATUS[op], response.text
        assert await _stored(test_sessionmaker, sso_off_admins.password.id) == _AFTER[op]

    @pytest.mark.parametrize("op", _OPS)
    async def test_allowed_while_another_password_admin_remains(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        made_users: list[int],
        sso_off_admins: _Admins,
        op: str,
    ):
        other = await _user(db_session, made_users, active=True)

        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert response.status_code == _STATUS[op], response.text
        assert await _stored(test_sessionmaker, sso_off_admins.password.id) == _AFTER[op]
        assert await _stored(test_sessionmaker, other.id) == _Stored(True, True, _NAME)

    @pytest.mark.parametrize("op", _OPS)
    async def test_the_sso_only_admin_can_go_while_the_password_admin_remains(
        self,
        client: AsyncClient,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sso_off_admins: _Admins,
        op: str,
    ):
        response = await _take_out(client, op, sso_off_admins.sso, sso_off_admins.password)

        assert response.status_code == _STATUS[op], response.text
        assert await _stored(test_sessionmaker, sso_off_admins.sso.id) == _AFTER[op]


@pytest.mark.parametrize("op", ["disable", "delete"])
class TestEachHalfOfThePasswordGuardHoldsAlone:
    async def test_the_recount_catches_a_stale_pre_read(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sso_off_admins: _Admins,
        op: str,
    ):
        """Another password admin went between the pre-read and the write.

        The pre-read says two admins with a password, the database really has
        one. Only the re-count after the flush can see it.
        """
        real_pre_read = auth_routes._locked_admin_counts
        pre_reads: list[AsyncSession] = []

        async def stale_count(db: AsyncSession) -> auth_routes._AdminCounts:
            pre_reads.append(db)
            return (await real_pre_read(db))._replace(with_password=2)

        monkeypatch.setattr(auth_routes, "_locked_admin_counts", stale_count)

        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _NO_PASSWORD_ADMIN_LEFT[op]
        assert len(pre_reads) == 1
        assert await _stored(test_sessionmaker, sso_off_admins.password.id) == _Stored(
            True, True, _NAME
        )

    async def test_the_pre_read_refuses_before_anything_is_written(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sso_off_admins: _Admins,
        op: str,
    ):
        """With a re-count that would wave it through, the locked pre-read still says no."""
        recounts: list[AsyncSession] = []

        async def stale_recount(db: AsyncSession) -> int:
            recounts.append(db)
            return 1

        monkeypatch.setattr(auth_routes, "_password_admin_count", stale_recount)

        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _NO_PASSWORD_ADMIN_LEFT[op]
        assert recounts == []
        assert await _stored(test_sessionmaker, sso_off_admins.password.id) == _Stored(
            True, True, _NAME
        )


@pytest.mark.usefixtures("sso_usable")
@pytest.mark.parametrize("op", ["disable", "delete"])
class TestTheGuardAndSignInSavesTakeOneLock:
    """Family Management's guard and every sign-in settings save take the same lock.

    The race (Codex R1-H1): SSO works and the only active admin is SSO-only.
    Disabling or deleting B, a member with a password, counts no admin with a
    password, so the re-count stands down: that's the recovery path. Meanwhile
    B is promoted and a save turns SSO off, which passes because B has a
    password now. Then B goes and nobody can sign in. SQLite has no row locks,
    so nothing held either of them back there.
    """

    async def test_a_promotion_and_an_sso_off_save_wait_for_the_guard(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        impatient: async_sessionmaker[AsyncSession],
        flags_restored: None,
        made_users: list[int],
        op: str,
    ):
        admin = await _user(db_session, made_users, active=True, sso_only=True)
        member = await _user(db_session, made_users, active=True, admin=False)
        await _disable_active_admins(db_session, keep=(admin.id,))
        real_pre_read = auth_routes._password_guard_pre_read
        outcomes: dict[str, str] = {}

        async def others_save_meanwhile(
            db: AsyncSession, target: User, password_admins: int, detail: str
        ) -> None:
            await real_pre_read(db, target, password_admins, detail)
            outcomes["promote"] = await _promote(impatient, member.id)
            outcomes["sso_off"] = await _sso_off_save(impatient)

        monkeypatch.setattr(auth_routes, "_password_guard_pre_read", others_save_meanwhile)

        response = await _take_out(client, op, member, admin)

        assert response.status_code == _STATUS[op], response.text
        assert await _the_password_rule_holds(test_sessionmaker)
        assert outcomes == {"promote": "blocked", "sso_off": "blocked"}
        # The same save after the guard sees nobody with a password and says no.
        assert await _sso_off_save(test_sessionmaker) == "refused"

    async def test_on_postgresql_other_admins_can_still_sign_in_meanwhile(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
        test_engine: AsyncEngine,
        impatient: async_sessionmaker[AsyncSession],
        flags_restored: None,
        made_users: list[int],
        op: str,
    ):
        """The guard doesn't row-lock every active admin any more; the shared lock does that job.

        Those row locks made every admin's sign-in wait out the guard, and a
        sign-in that had already deleted a row the guard deletes next deadlocked with it.
        """
        if test_engine.dialect.name != "postgresql":
            pytest.skip("SQLite's write lock is database-wide by design")
        target = await _user(db_session, made_users, active=True)
        other = await _user(db_session, made_users, active=True)
        real_pre_read = auth_routes._locked_admin_counts
        outcomes: list[str] = []

        async def other_signs_in_meanwhile(db: AsyncSession) -> auth_routes._AdminCounts:
            counts = await real_pre_read(db)
            async with impatient() as signing_in:
                try:
                    await signing_in.execute(
                        update(User).where(User.id == other.id).values(last_login=utc_now())
                    )
                    await signing_in.commit()
                    outcomes.append("landed")
                except DBAPIError as exc:
                    if not gave_up_waiting(exc):
                        raise
                    outcomes.append("blocked")
            return counts

        monkeypatch.setattr(auth_routes, "_locked_admin_counts", other_signs_in_meanwhile)

        response = await _take_out(client, op, target, other)

        assert response.status_code == _STATUS[op], response.text
        assert outcomes == ["landed"]


@pytest.mark.parametrize("op", ["disable", "delete"])
class TestSsoTurnedOffDuringTheGuard:
    """A sign-in settings save turns SSO off while the guard runs.

    That save checks for an admin with a password, and the target still has
    one. So the save waits for the guard on their shared lock, and the guard's
    re-count reads the settings again in case a writer skips it.
    """

    async def test_the_recount_reads_the_sign_in_settings_again(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        sso_off_admins: _Admins,
        op: str,
    ):
        """SSO still worked at the first read and is off by the re-count.

        The pre-read can't refuse, since the rule was off then. Only the
        re-count's own read of the settings can.
        """
        real_read = auth_routes.admins_need_a_password
        reads: list[bool] = []

        async def sso_goes_off_after_the_first_read(db: AsyncSession) -> bool:
            result = await real_read(db) if reads else False
            reads.append(result)
            return result

        monkeypatch.setattr(
            auth_routes, "admins_need_a_password", sso_goes_off_after_the_first_read
        )

        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == _NO_PASSWORD_ADMIN_LEFT[op]
        assert reads == [False, True]
        assert await _stored(test_sessionmaker, sso_off_admins.password.id) == _Stored(
            True, True, _NAME
        )

    async def test_a_save_turning_sso_off_waits_for_the_guard(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        impatient: async_sessionmaker[AsyncSession],
        sign_in: Callable[..., Awaitable[None]],
        sso_off_admins: _Admins,
        op: str,
    ):
        """With SSO usable the password admin can go. A save turning SSO off meanwhile waits.

        Once the guard commits, the save sees nobody with a password left and refuses.
        """
        await sign_in(oidc_enabled="true")
        real_pre_read = auth_routes._locked_admin_counts
        outcomes: list[str] = []

        async def a_save_turns_sso_off_meanwhile(db: AsyncSession) -> auth_routes._AdminCounts:
            counts = await real_pre_read(db)
            outcomes.append(await _sso_off_save(impatient))
            return counts

        monkeypatch.setattr(auth_routes, "_locked_admin_counts", a_save_turns_sso_off_meanwhile)

        response = await _take_out_password_admin(client, op, sso_off_admins)

        assert outcomes == ["blocked"]
        assert response.status_code == _STATUS[op], response.text
        assert await _sso_off_save(test_sessionmaker) == "refused"
