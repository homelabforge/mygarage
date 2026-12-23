"""Lock order for the sweeps: every user row first, then everyone's auth rows.

`revoke_all_auth_sessions`, `revoke_sso_auth_state` and `enforce_two_factor_policy`
write every user's auth rows, so each locks every user row first, in id order. A
sign-in or self-service change in flight holds its own user's row, so the sweep
waits for it and then sweeps what it committed. A policy save or restore also
holds the 2FA policy lock, which the password sign-in takes shared, so an
account the sweep never locked waits for the new policy too. Row and advisory
locks only exist on PostgreSQL, so those pairs skip on SQLite. There a policy
save's `lock_auth_settings` is the fence, and the `test_sqlite_*` pair pins it.
"""

import json
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient, Response
from pyotp.totp import TOTP
from sqlalchemy import delete, event, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, SessionTransaction

from app.models.audit_log import AuditLog
from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.settings import Setting
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.routes import auth as auth_routes
from app.routes import settings as settings_routes
from app.services import backup_service
from app.services.auth_sessions import (
    purge_expired_auth_state,
    revoke_all_auth_sessions,
    revoke_sso_auth_state,
)
from app.services.backup_service import BackupService
from app.services.hashed_tokens import hash_token
from app.services.oidc import linking, validate_and_consume_pending_link
from app.utils.auth_cookies import LOGIN_CHALLENGE_COOKIE_NAME
from tests._lock_order import (
    NKU,
    PARTY_HEADER,
    Account,
    Crossing,
    Links,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    waits_on_users,
    wrap_after,
    wrong_code,
)
from tests.integration._secret_helpers import Keep

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]
type Seed = Callable[..., Awaitable[None]]

PASSWORD = "testpassword123"
NEW_PASSWORD = "N3w-passw0rd!"
WRONG_PASSWORD = "not-the-password"
LINK_EXPIRED = (None, "Link expired, please log in again")

ISSUER = "https://auth.example.com"
CLIENT = "garage-client"
USABLE = {"oidc_enabled": "true", "oidc_issuer_url": ISSUER, "oidc_client_id": CLIENT}
SIGN_IN_KEYS = (
    "auth_mode",
    "two_factor_policy",
    "oidc_enabled",
    "oidc_issuer_url",
    "oidc_client_id",
)

# What a settings route sends for its own row, and each sweep's first delete.
_SETTINGS_WRITES = ("INSERT INTO settings", "UPDATE settings", "DELETE FROM settings")
_SWEEP_DELETES = ("DELETE FROM auth_sessions", "DELETE FROM oidc_states")

_SWEEPS: dict[str, Callable[[AsyncSession], Awaitable[int]]] = {
    "revoke_all": revoke_all_auth_sessions,
    "revoke_sso": revoke_sso_auth_state,
}


@pytest_asyncio.fixture
async def seed(db_session: AsyncSession, keep_rows: Keep) -> Seed:
    """Set sign-in rows for one test (None deletes the row); keep_rows puts them back."""
    await keep_rows(*SIGN_IN_KEYS, "ntfy_server")

    async def _seed(**values: str | None) -> None:
        for key, value in values.items():
            await db_session.execute(delete(Setting).where(Setting.key == key))
            if value is not None:
                db_session.add(Setting(key=key, value=value))
        await db_session.commit()

    return _seed


def _challenge_cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{LOGIN_CHALLENGE_COOKIE_NAME}={token}"}


def _settings_file(tmp_path: Path, values: dict[str, str]) -> tuple[BackupService, str]:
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


def _policy_save(
    client: AsyncClient, admin: Account, case: str, value: str = "all"
) -> Coroutine[Any, Any, Response]:
    """The admin's save of the 2FA policy through one settings route, as the "admin" party."""
    headers = {**admin.headers, PARTY_HEADER: "admin"}
    if case == "put":
        return client.put("/api/settings/two_factor_policy", json={"value": value}, headers=headers)
    if case == "batch":
        # A mixed batch: the policy and a key no sweep cares about.
        settings = {"two_factor_policy": value, "ntfy_server": "https://ntfy.example.com"}
        return client.post("/api/settings/batch", json={"settings": settings}, headers=headers)
    return client.post(
        "/api/settings", json={"key": "two_factor_policy", "value": value}, headers=headers
    )


def _record_sql(sent: list[str]) -> Callable[[AsyncSession], None]:
    """A party setup that keeps every statement its session sends, flushes included."""

    def record(_conn: Connection, _cursor: object, statement: str, *_rest: object) -> None:
        sent.append(statement)

    def on_begin(_session: Session, _transaction: SessionTransaction, conn: Connection) -> None:
        if not event.contains(conn, "before_cursor_execute", record):
            event.listen(conn, "before_cursor_execute", record)

    return lambda session: event.listen(session.sync_session, "after_begin", on_begin)


def _park_at_session_delete(crossing: Crossing) -> dict[str, Callable[[AsyncSession], None]]:
    """The admin party parks right after its first `auth_sessions` delete, the policy sweep's."""
    return {"admin": lambda s: after_statement(s, "delete", "auth_sessions", crossing.park)}


async def _link(
    sessions: Sessions, raw: str, password: str, code: str | None = None
) -> tuple[User | None, str | None]:
    """The link step on its own session."""
    async with sessions() as session:
        return await validate_and_consume_pending_link(session, raw, password, two_factor_code=code)


async def _sessions_of(sessions: Sessions, user_id: int) -> int:
    async with sessions() as s:
        count = select(func.count()).select_from(AuthSession).where(AuthSession.user_id == user_id)
        return await s.scalar(count) or 0


async def _policy(sessions: Sessions) -> str | None:
    async with sessions() as s:
        row = await s.get(Setting, "two_factor_policy")
        return None if row is None else row.value


async def test_purge_vs_revoke_all(
    pg_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
) -> None:
    # On main R takes the challenge, then waits on DELETE FROM csrf_tokens
    # behind the purge's cascade. Sessions before their CSRF rows now.
    target = await lock_users.make()
    expired = await lock_users.session(target.id, expired=True)
    await lock_users.csrf(target.id, expired)
    await lock_users.challenge(target.id, "totp", expired=True)

    async def purge() -> None:
        async with test_sessionmaker() as p:
            after_statement(p, "delete", "auth_sessions", crossing.park)
            await purge_expired_auth_state(p)
            await p.commit()

    async def revoke() -> None:
        async with test_sessionmaker() as r:
            await revoke_all_auth_sessions(r)
            await r.commit()

    purged, revoked = await crossing.run(purge(), revoke)

    assert crossing.waited_on is not None and crossing.waited_on.startswith(
        "DELETE FROM auth_sessions"
    )
    landed(purged)
    landed(revoked)
    async with test_sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(AuthSession)) == 0
        assert await s.scalar(select(func.count()).select_from(AuthChallenge)) == 0


async def test_revoke_all_vs_password_reset(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
) -> None:
    # On main R takes the challenge, then waits on DELETE FROM csrf_tokens
    # behind the reset's cascade. The reset then wants the challenge: a deadlock.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    assert target.session_id is not None
    await lock_users.csrf(target.id, target.session_id)
    await lock_users.challenge(target.id, "totp")

    async def revoke() -> None:
        async with test_sessionmaker() as r:
            await revoke_all_auth_sessions(r)
            await r.commit()

    async with party_sessions(test_sessionmaker, _park_at_session_delete(crossing)):
        reset, revoked = await crossing.run(
            client.put(
                f"/api/auth/users/{target.id}/password",
                json={"new_password": NEW_PASSWORD},
                headers={**admin.headers, PARTY_HEADER: "admin"},
            ),
            revoke,
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(reset).status_code == 204
    landed(revoked)
    assert await _sessions_of(test_sessionmaker, target.id) == 0


async def test_revoke_all_vs_two_factor_disable(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main R waits on DELETE FROM auth_challenges and the disable commits
    # first. Sessions first without the user rows, R would take S0, then wait
    # on the other session, while the disable wants S0 at its commit.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True)
    await lock_users.session(target.id)
    await lock_users.challenge(target.id, "totp")
    wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.park)

    async def revoke() -> None:
        async with test_sessionmaker() as r:
            await revoke_all_auth_sessions(r)
            await r.commit()

    async with party_sessions(test_sessionmaker):
        disable, revoked = await crossing.run(
            client.post(
                "/api/auth/2fa/disable",
                json={"current_password": PASSWORD, "code": TOTP(secret).now()},
                headers=target.headers,
            ),
            revoke,
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 204
    landed(revoked)
    async with test_sessionmaker() as s:
        assert await s.get(UserTwoFactor, target.id) is None
    assert await _sessions_of(test_sessionmaker, target.id) == 0


async def test_revoke_all_vs_required_enrollment(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main R waits on DELETE FROM auth_challenges, behind the consumed challenge.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=False)
    token = await lock_users.challenge(target.id, "enroll")
    wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.park)

    async def revoke() -> None:
        async with test_sessionmaker() as r:
            await revoke_all_auth_sessions(r)
            await r.commit()

    async with party_sessions(test_sessionmaker):
        confirm, revoked = await crossing.run(
            client.post(
                "/api/auth/login/enroll/confirm",
                json={"code": TOTP(secret).now()},
                headers=_challenge_cookie(token),
            ),
            revoke,
        )

    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(confirm)
    assert response.status_code == 200 and len(response.json()["recovery_codes"]) == 10
    landed(revoked)
    async with test_sessionmaker() as s:
        factor = await s.get(UserTwoFactor, target.id)
        assert factor is not None and factor.confirmed_at is not None
        codes = select(func.count()).select_from(UserRecoveryCode)
        assert await s.scalar(codes.where(UserRecoveryCode.user_id == target.id)) == 10
    # The sweep ran after the enrollment committed, so the new session went too.
    assert await _sessions_of(test_sessionmaker, target.id) == 0


@pytest.mark.parametrize("case", ["mode_switch", "policy"])
async def test_settings_sweep_vs_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main the switch waits on DELETE FROM auth_challenges, behind the
    # consumed challenge, and its later session delete catches the new session.
    # The policy save never waits, and its DELETE can't see the session the
    # sign-in commits after it, so the session survives the new policy.
    admin = await lock_users.make(admin=True)
    if case == "mode_switch":
        await seed(auth_mode="oidc", two_factor_policy="off", **USABLE)
        signer = await lock_users.make()
        secret = await lock_users.factor(signer.id, confirmed=True)
        token = await lock_users.challenge(signer.id, "totp")
        wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.park)
        sign_in = client.post(
            "/api/auth/login/2fa",
            json={"code": TOTP(secret).now()},
            headers=_challenge_cookie(token),
        )
        key, value = "auth_mode", "local"
    else:
        await seed(auth_mode="local", two_factor_policy="off")
        signer = await lock_users.make(session=False)
        wrap_after(monkeypatch, auth_routes, "_required_login_step", crossing.park)
        sign_in = client.post(
            "/api/auth/login", json={"username": signer.username, "password": PASSWORD}
        )
        key, value = "two_factor_policy", "all"

    async with party_sessions(test_sessionmaker):
        signed_in, save = await crossing.run(
            sign_in,
            lambda: client.put(
                f"/api/settings/{key}", json={"value": value}, headers=admin.headers
            ),
        )

    if case == "mode_switch":
        assert waits_on_users(crossing.waited_on, NKU)
    else:
        # The sign-in holds the policy lock shared, so the save waits for it there (R2-H1).
        assert "two_factor_policy_lock" in (crossing.waited_on or "")
    assert landed(signed_in).status_code == 200
    assert landed(save).status_code == 200
    assert await _sessions_of(test_sessionmaker, signer.id) == 0


@pytest.mark.parametrize("case", ["revoke_all", "revoke_sso"])
async def test_auth_revoke_vs_sso_link(
    pg_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    case: str,
) -> None:
    # On main the link takes the account's row, then waits on its pending row
    # FOR UPDATE, behind R's delete. A link that passes its factor then revokes
    # the account's sessions and challenges, which a sweep that starts on those
    # tables may already hold.
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    await lock_users.session(target.id, auth_method="oidc")
    raw = await links.make(target.username)

    async def revoke() -> None:
        async with test_sessionmaker() as r:
            after_statement(r, "delete", "oidc_pending_links", crossing.park)
            await _SWEEPS[case](r)
            await r.commit()

    revoked, link = await crossing.run(
        revoke(), lambda: _link(test_sessionmaker, raw, PASSWORD, TOTP(secret).now())
    )

    assert waits_on_users(crossing.waited_on, NKU)
    landed(revoked)
    assert landed(link) == LINK_EXPIRED
    async with test_sessionmaker() as s:
        user = await s.get(User, target.id)
        assert user is not None and user.oidc_subject is None


@pytest.mark.parametrize("case", ["password", "code"])
async def test_revoke_vs_failed_link_attempt(
    pg_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    test_sessionmaker: Sessions,
    case: str,
) -> None:
    # On main the link takes the account's row, then waits on its pending row
    # FOR UPDATE, behind R's delete, before it counts the miss.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True) if case == "code" else None
    raw = await links.make(target.username)

    async def revoke() -> None:
        async with test_sessionmaker() as r:
            after_statement(r, "delete", "oidc_pending_links", crossing.park)
            await revoke_sso_auth_state(r)
            await r.commit()

    def attempt() -> Coroutine[Any, Any, tuple[User | None, str | None]]:
        if secret is None:
            return _link(test_sessionmaker, raw, WRONG_PASSWORD)
        return _link(test_sessionmaker, raw, PASSWORD, wrong_code(secret))

    revoked, link = await crossing.run(revoke(), attempt)

    assert waits_on_users(crossing.waited_on, NKU)
    landed(revoked)
    assert landed(link) == LINK_EXPIRED
    async with test_sessionmaker() as s:
        user = await s.get(User, target.id)
        assert user is not None and user.oidc_subject is None
        linked = (
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "oidc_account_linked", AuditLog.user_id == target.id)
        )
        assert await s.scalar(linked) == 0


async def test_restore_vs_sso_link(
    pg_only: None,
    crossing: Crossing,
    lock_users: LockUsers,
    links: Links,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # On main the restore sweeps the policy, then waits on DELETE FROM
    # oidc_pending_links behind the link's FOR UPDATE. The link then wants the
    # session the policy sweep took: a deadlock.
    await seed(auth_mode="local", two_factor_policy="off", **USABLE)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    await lock_users.session(target.id)
    raw = await links.make(target.username)
    service, filename = _settings_file(
        tmp_path,
        {
            "auth_mode": "local",
            "two_factor_policy": "all",
            "oidc_issuer_url": "https://other-auth.example.com",
        },
    )
    wrap_after(monkeypatch, linking, "verify_second_factor", crossing.park)

    async def restore() -> dict[str, Any]:
        async with test_sessionmaker() as r:
            return await service.restore_settings_backup(filename, r, create_safety=False)

    link, restored = await crossing.run(
        _link(test_sessionmaker, raw, PASSWORD, TOTP(secret).now()), restore
    )

    assert waits_on_users(crossing.waited_on, NKU)
    user, refusal = landed(link)
    # It was first, so it finished before the provider changed.
    assert user is not None and refusal is None
    landed(restored)
    assert await _sessions_of(test_sessionmaker, target.id) == 0
    async with test_sessionmaker() as s:
        assert await s.get(OIDCPendingLink, hash_token(raw)) is None


@pytest.mark.parametrize("case", ["put", "batch", "create"])
async def test_policy_save_vs_restore(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    tmp_path: Path,
    case: str,
) -> None:
    # On main the save takes no advisory lock and writes the policy row at its
    # commit, so the restore never waits, and the save's late write wins.
    await seed(auth_mode="local", two_factor_policy=None if case == "create" else "off")
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    await lock_users.session(target.id)
    service, filename = _settings_file(tmp_path, {"two_factor_policy": "admins"})

    async def restore() -> dict[str, Any]:
        async with test_sessionmaker() as r:
            return await service.restore_settings_backup(filename, r, create_safety=False)

    async with party_sessions(test_sessionmaker, _park_at_session_delete(crossing)):
        save, restored = await crossing.run(_policy_save(client, admin, case), restore)

    waited = crossing.waited_on or ""
    # The restore waits at its first lock, the sign-in one, so the save took that too.
    assert "pg_advisory_xact_lock" in waited and "two_factor_policy_lock" not in waited
    assert landed(save).status_code == (201 if case == "create" else 200)
    landed(restored)
    assert await _policy(test_sessionmaker) == "admins"
    assert await _sessions_of(test_sessionmaker, target.id) == 0


@pytest.mark.parametrize("case", ["put", "batch", "create_after_delete"])
async def test_policy_save_vs_new_account_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    case: str,
) -> None:
    # On main the sign-in reads policy off, never waits, and its session
    # survives the save. The account came after the save's user scan.
    await seed(auth_mode="local", two_factor_policy="off")
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    await lock_users.session(target.id)
    late: list[Account] = []

    async def late_sign_in() -> Response:
        account = await lock_users.make(session=False)
        late.append(account)
        return await client.post(
            "/api/auth/login", json={"username": account.username, "password": PASSWORD}
        )

    async with party_sessions(test_sessionmaker, _park_at_session_delete(crossing)):
        if case == "create_after_delete":
            removed = await client.delete("/api/settings/two_factor_policy", headers=admin.headers)
            assert removed.status_code == 204
        save, login = await crossing.run(_policy_save(client, admin, case), late_sign_in)

    waited = crossing.waited_on or ""
    assert "two_factor_policy_lock" in waited and "pg_advisory_xact_lock_shared" in waited
    assert landed(save).status_code == (201 if case == "create_after_delete" else 200)
    response = landed(login)
    assert (response.status_code, response.json()["status"]) == (200, "enrollment_required")
    assert await _sessions_of(test_sessionmaker, late[0].id) == 0


async def test_restore_vs_new_account_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    tmp_path: Path,
) -> None:
    # The restore raises the policy too, so it holds the policy lock to its
    # commit. On main the sign-in reads policy off and its session survives.
    await seed(auth_mode="local", two_factor_policy="off")
    target = await lock_users.make(session=False)
    await lock_users.session(target.id)
    service, filename = _settings_file(tmp_path, {"two_factor_policy": "all"})
    late: list[Account] = []

    async def restore() -> dict[str, Any]:
        async with test_sessionmaker() as r:
            after_statement(r, "delete", "auth_sessions", crossing.park)
            return await service.restore_settings_backup(filename, r, create_safety=False)

    async def late_sign_in() -> Response:
        account = await lock_users.make(session=False)
        late.append(account)
        return await client.post(
            "/api/auth/login", json={"username": account.username, "password": PASSWORD}
        )

    async with party_sessions(test_sessionmaker):
        restored, login = await crossing.run(restore(), late_sign_in)

    waited = crossing.waited_on or ""
    assert "two_factor_policy_lock" in waited and "pg_advisory_xact_lock_shared" in waited
    assert landed(restored)["two_factor_policy_changed"] is True
    response = landed(login)
    assert (response.status_code, response.json()["status"]) == (200, "enrollment_required")
    assert await _sessions_of(test_sessionmaker, late[0].id) == 0
    assert await _sessions_of(test_sessionmaker, target.id) == 0


async def test_policy_save_vs_two_factor_disable(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The disable read policy off and drops S0's 2FA mark at its commit. On
    # main the save's DELETE still sees S0 verified, never waits, and S0
    # outlives the new policy unverified.
    await seed(auth_mode="local", two_factor_policy="off")
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True)
    wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.park)

    async with party_sessions(test_sessionmaker):
        disable, save = await crossing.run(
            client.post(
                "/api/auth/2fa/disable",
                json={"current_password": PASSWORD, "code": TOTP(secret).now()},
                headers=target.headers,
            ),
            lambda: client.put(
                "/api/settings/two_factor_policy", json={"value": "all"}, headers=admin.headers
            ),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 204
    assert landed(save).status_code == 200
    assert await _sessions_of(test_sessionmaker, target.id) == 0


@pytest.mark.parametrize("case", ["create", "put", "batch"])
async def test_sqlite_policy_save_vs_restore(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    # Marked at the save's lock, so the restore commits while the save waits
    # there, and the save judges the row the restore left. On main the save takes
    # no lock, waits out the 5 s busy timeout behind the parked restore and answers
    # 503; unparked, as in prod, it would commit on what it read before the restore.
    await seed(auth_mode="local", two_factor_policy=None if case == "create" else "off")
    admin = await lock_users.make(admin=True)
    service, filename = _settings_file(tmp_path, {"two_factor_policy": "all"})
    # The restore parks holding the write lock its lock_auth_settings took.
    wrap_after(monkeypatch, backup_service, "lock_auth_settings", crossing.park)
    lock = settings_routes.lock_auth_settings

    async def mark_then_lock(db: AsyncSession) -> None:
        # The restore takes its own module's lock, so only the save can set the mark.
        await crossing.mark()
        await lock(db)

    monkeypatch.setattr(settings_routes, "lock_auth_settings", mark_then_lock)

    async def restore() -> dict[str, Any]:
        async with test_sessionmaker() as r:
            return await service.restore_settings_backup(filename, r, create_safety=False)

    async with party_sessions(test_sessionmaker):
        restored, save = await crossing.run(
            restore(), lambda: _policy_save(client, admin, case, "admins")
        )

    assert landed(restored)["two_factor_policy_changed"] is True
    response = landed(save)
    async with test_sessionmaker() as s:
        audited = await s.scalars(
            select(AuditLog.details).where(
                AuditLog.action == "two_factor_policy_changed", AuditLog.user_id == admin.id
            )
        )
        changes = audited.all()
    if case == "create":
        # It finds the row the restore created, not a free key.
        assert (response.status_code, response.json()) == (
            400,
            {"detail": "Setting 'two_factor_policy' already exists"},
        )
        assert await _policy(test_sessionmaker) == "all"
        assert changes == []
    else:
        assert response.status_code == 200, response.text
        assert await _policy(test_sessionmaker) == "admins"
        # It replaced the restored policy, not the one it would have read before the lock.
        assert changes == [{"old": "all", "new": "admins"}]


@pytest.mark.parametrize("route", ["create", "put", "batch", "delete"])
async def test_settings_routes_write_settings_before_users(
    client: AsyncClient,
    lock_users: LockUsers,
    seed: Seed,
    test_sessionmaker: Sessions,
    route: str,
) -> None:
    # Sessions don't autoflush, so without the routes' flush the settings row
    # goes out at the commit, after the sweep took every user's row (L3 before L2).
    await seed(auth_mode="local", two_factor_policy=None if route == "create" else "off", **USABLE)
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    await lock_users.session(target.id)
    sent: list[str] = []

    async with party_sessions(test_sessionmaker, {"admin": _record_sql(sent)}):
        if route == "delete":
            # An SSO key, so the delete sweeps the SSO sessions.
            response = await client.delete(
                "/api/settings/oidc_issuer_url", headers={**admin.headers, PARTY_HEADER: "admin"}
            )
        else:
            response = await _policy_save(client, admin, route)

    assert response.status_code == {"create": 201, "delete": 204}.get(route, 200), response.text
    writes = [at for at, sql in enumerate(sent) if sql.startswith(_SETTINGS_WRITES)]
    sweep = [
        at
        for at, sql in enumerate(sent)
        if waits_on_users(sql, NKU) or sql.startswith(_SWEEP_DELETES)
    ]
    assert writes and sweep and writes[0] < sweep[0], sent
