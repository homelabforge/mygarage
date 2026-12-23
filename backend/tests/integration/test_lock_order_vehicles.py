"""Lock order for a vehicle transfer: its users, then the vehicle, then the policy.

An account delete holds the user's row and then wants their vehicles and the
policies on them. A transfer used to hold the vehicle and a policy first and
want a key share on its owner, recipient or actor at the commit, so the two
deadlocked. Now it key-shares those users, then takes the vehicle lock, then
re-reads the actor and the vehicle before it writes. Row locks only exist on
PostgreSQL, so those pairs skip on SQLite. There the vehicle lock's
`BEGIN IMMEDIATE` is the only wait, and the `test_sqlite_*` pairs pin the
re-reads after it.
"""

import logging
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.insurance import InsurancePolicy, InsurancePolicyVehicle
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_transfer import VehicleTransfer
from app.routes import auth as auth_routes
from app.schemas.family import VehicleTransferRequest
from app.services import auth as auth_service
from app.services import vehicle_lock, vehicle_service
from app.services.transfer_service import TransferService
from app.services.vehicle_lock import LOCK_BUSY_DETAIL
from tests._lock_order import (
    KS,
    NKU,
    Account,
    Crossing,
    LockUsers,
    landed,
    party_sessions,
    waits_on_users,
    wrap_after,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]

SIGNED_OUT = {"detail": "Could not validate credentials"}
ADMINS_ONLY = {"detail": "Only admins can transfer vehicles"}
NO_VEHICLE = {"detail": "Vehicle not found"}
NO_RECIPIENT = {"detail": "Recipient user not found"}
BUSY = {"detail": LOCK_BUSY_DETAIL}


@dataclass(frozen=True)
class Cast:
    """Admins A and B, owner X of `vin`, recipient Y and a bystander Z."""

    a: Account
    b: Account
    x: Account
    y: Account
    z: Account
    vin: str


type Send = Callable[[AsyncClient, Cast], Coroutine[Any, Any, Response]]


@pytest_asyncio.fixture
async def cast(lock_users: LockUsers, test_sessionmaker: Sessions) -> Cast:
    """The accounts and X's vehicle, all committed; the vehicle goes with its owner."""
    a = await lock_users.make(admin=True)
    b = await lock_users.make(admin=True)
    x = await lock_users.make(session=False)
    y = await lock_users.make(session=False)
    z = await lock_users.make(session=False)
    # 17 characters, like a real VIN.
    vin = f"LOCKXFER{uuid.uuid4().hex[:9].upper()}"
    async with test_sessionmaker() as s:
        s.add(Vehicle(vin=vin, user_id=x.id, nickname="Lock order", vehicle_type="Car"))
        await s.commit()
    return Cast(a=a, b=b, x=x, y=y, z=z, vin=vin)


def _transfer(
    client: AsyncClient, actor: Account, vin: str, to: Account
) -> Coroutine[Any, Any, Response]:
    return client.post(
        f"/api/family/vehicles/{vin}/transfer", json={"to_user_id": to.id}, headers=actor.headers
    )


def _delete_user(
    client: AsyncClient, admin: Account, target: Account
) -> Coroutine[Any, Any, Response]:
    return client.delete(f"/api/auth/users/{target.id}", headers=admin.headers)


def _demote(client: AsyncClient, admin: Account, target: Account) -> Coroutine[Any, Any, Response]:
    return client.put(
        f"/api/auth/users/{target.id}", json={"is_admin": False}, headers=admin.headers
    )


async def _owner(sessions: Sessions, vin: str) -> int | None:
    """V's owner now. The vehicle must still be there."""
    async with sessions() as s:
        vehicle = await s.get(Vehicle, vin)
        assert vehicle is not None, f"vehicle {vin} is gone"
        return vehicle.user_id


async def _gone(sessions: Sessions, vin: str) -> bool:
    async with sessions() as s:
        return await s.get(Vehicle, vin) is None


async def _transfers(sessions: Sessions, vin: str) -> int:
    async with sessions() as s:
        counted = select(func.count()).select_from(VehicleTransfer)
        found = await s.scalar(counted.where(VehicleTransfer.vehicle_vin == vin))
        assert found is not None
        return found


def _owner_change_logged(caplog: pytest.LogCaptureFixture, cast: Cast) -> None:
    lines = [r.getMessage() for r in caplog.records if r.name == "app.services.vehicle_lock"]
    moved = f"from user {cast.x.id} to user {cast.z.id}"
    assert any(cast.vin in line and moved in line for line in lines), lines


@pytest.mark.parametrize("target", ["owner", "recipient"])
async def test_delete_vs_transfer(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    cast: Cast,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    # On main the owner case waits on INSERT INTO vehicle_transfers and
    # deadlocks with the delete's vehicle lock. The recipient case waits on
    # UPDATE vehicles, then fails its FK once the delete commits.
    deleted_user = cast.x if target == "owner" else cast.y
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        deleted, transfer = await crossing.run(
            _delete_user(client, cast.a, deleted_user),
            lambda: _transfer(client, cast.a, cast.vin, cast.y),
        )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(transfer)
    expected = NO_VEHICLE if target == "owner" else NO_RECIPIENT
    assert (response.status_code, response.json()) == (404, expected)
    if target == "owner":
        assert await _gone(test_sessionmaker, cast.vin)
    else:
        assert await _owner(test_sessionmaker, cast.vin) == cast.x.id
        assert await _transfers(test_sessionmaker, cast.vin) == 0


async def test_vehicle_delete_vs_transfer(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    cast: Cast,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the transfer takes the policy row in release_vehicle, then waits
    # on UPDATE vehicles at its commit, and the delete's release deadlocks on it.
    async with test_sessionmaker() as s:
        policy = InsurancePolicy(
            provider="Lock order",
            policy_number="P-LOCK",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 7, 1),
            premium_amount=Decimal("600.00"),
            premium_frequency="Semi-Annual",
        )
        policy.vehicle_links.append(
            InsurancePolicyVehicle(vin=cast.vin, policy_type="Full Coverage")
        )
        s.add(policy)
        await s.commit()
        policy_id = policy.id
    try:
        wrap_after(monkeypatch, vehicle_service, "lock_vehicle_for_write", crossing.park)

        async with party_sessions(test_sessionmaker):
            deleted, transfer = await crossing.run(
                client.delete(f"/api/vehicles/{cast.vin}", headers=cast.a.headers),
                lambda: _transfer(client, cast.a, cast.vin, cast.y),
            )

        waited = crossing.waited_on
        assert (
            waited is not None and waited.startswith("SELECT vin FROM vehicles") and NKU in waited
        )
        assert landed(deleted).status_code == 204
        response = landed(transfer)
        assert (response.status_code, response.json()) == (404, NO_VEHICLE)
        assert await _gone(test_sessionmaker, cast.vin)
    finally:
        async with test_sessionmaker() as s:
            await s.execute(delete(InsurancePolicy).where(InsurancePolicy.id == policy_id))
            await s.commit()


@pytest.mark.parametrize("change", ["delete", "demote"])
async def test_actor_change_vs_transfer(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    cast: Cast,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    # On main the transfer waits on INSERT INTO vehicle_transfers, behind the
    # lock on A's row. Then the delete case fails the transferred_by FK, a
    # 500, and the demote case lands the transfer for an admin who isn't one.
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    first = _delete_user if change == "delete" else _demote

    async with party_sessions(test_sessionmaker):
        changed, transfer = await crossing.run(
            first(client, cast.b, cast.a), lambda: _transfer(client, cast.a, cast.vin, cast.y)
        )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(changed).status_code == (204 if change == "delete" else 200)
    response = landed(transfer)
    expected = (401, SIGNED_OUT) if change == "delete" else (403, ADMINS_ONLY)
    assert (response.status_code, response.json()) == expected
    assert await _owner(test_sessionmaker, cast.vin) == cast.x.id
    assert await _transfers(test_sessionmaker, cast.vin) == 0


async def test_transfer_vs_transfer(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    cast: Cast,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The second transfer shared X's row, not Z's, so once the first moves V
    # to Z it refuses instead of writing from Z. On main neither transfer takes
    # the vehicle lock, so the first never parks.
    caplog.set_level(logging.WARNING, logger="app.services.vehicle_lock")
    wrap_after(monkeypatch, vehicle_lock, "lock_vehicle_for_write", crossing.park)

    async with party_sessions(test_sessionmaker):
        first, second = await crossing.run(
            _transfer(client, cast.a, cast.vin, cast.z),
            lambda: _transfer(client, cast.a, cast.vin, cast.y),
        )

    waited = crossing.waited_on
    assert waited is not None and waited.startswith("SELECT vin FROM vehicles") and NKU in waited
    assert landed(first).status_code == 200
    response = landed(second)
    assert (response.status_code, response.json()) == (503, BUSY)
    assert await _owner(test_sessionmaker, cast.vin) == cast.z.id
    assert await _transfers(test_sessionmaker, cast.vin) == 1
    _owner_change_logged(caplog, cast)


@pytest.mark.parametrize("mark", ["after_auth", "at_lock"])
async def test_sqlite_demotion_vs_transfer(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    cast: Cast,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    mark: str,
) -> None:
    # The demotion parks holding the write lock from lock_auth_settings. On
    # main the transfer judges A before it waits: it lands, or with no vehicle
    # lock to mark at, runs into the parked write lock for a 503. Marked at the
    # lock, a re-read moved ahead of it would still see A as an admin.
    lock = vehicle_lock.lock_vehicle_for_write

    async def mark_then_lock(db: AsyncSession, vin: str) -> None:
        await crossing.mark()
        await lock(db, vin)

    async def park_then_watch() -> None:
        # Installed now, so B's own sign-in check can't set the mark.
        if mark == "after_auth":
            wrap_after(monkeypatch, auth_service, "authenticate_session", crossing.mark)
        else:
            monkeypatch.setattr(vehicle_lock, "lock_vehicle_for_write", mark_then_lock)
        await crossing.park()

    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        changed, transfer = await crossing.run(
            _demote(client, cast.b, cast.a), lambda: _transfer(client, cast.a, cast.vin, cast.y)
        )

    assert crossing.waited_on is None
    assert landed(changed).status_code == 200
    response = landed(transfer)
    assert (response.status_code, response.json()) == (403, ADMINS_ONLY)
    assert await _owner(test_sessionmaker, cast.vin) == cast.x.id
    assert await _transfers(test_sessionmaker, cast.vin) == 0


@dataclass(frozen=True)
class SQLiteChange:
    """A write that parks holding SQLite's write lock while A's transfer of V to Y waits."""

    send: Send
    park_at: tuple[object, str]
    status: int
    refusal: tuple[int, dict[str, str]]
    #: V's owner afterwards, by cast letter, or None when V is gone.
    owner: Literal["x", "z"] | None


_SQLITE_CHANGES: dict[str, SQLiteChange] = {
    "owner_deleted": SQLiteChange(
        send=lambda client, c: _delete_user(client, c.a, c.x),
        park_at=(auth_routes, "_locked_target"),
        status=204,
        refusal=(404, NO_VEHICLE),
        owner=None,
    ),
    "recipient_deleted": SQLiteChange(
        send=lambda client, c: _delete_user(client, c.a, c.y),
        park_at=(auth_routes, "_locked_target"),
        status=204,
        refusal=(404, NO_RECIPIENT),
        owner="x",
    ),
    "actor_deleted": SQLiteChange(
        send=lambda client, c: _delete_user(client, c.b, c.a),
        park_at=(auth_routes, "_locked_target"),
        status=204,
        refusal=(401, SIGNED_OUT),
        owner="x",
    ),
    "vehicle_deleted": SQLiteChange(
        send=lambda client, c: client.delete(f"/api/vehicles/{c.vin}", headers=c.a.headers),
        park_at=(vehicle_service, "lock_vehicle_for_write"),
        status=204,
        refusal=(404, NO_VEHICLE),
        owner=None,
    ),
    "moved": SQLiteChange(
        send=lambda client, c: _transfer(client, c.a, c.vin, c.z),
        park_at=(vehicle_lock, "lock_vehicle_for_write"),
        status=200,
        refusal=(503, BUSY),
        owner="z",
    ),
}


@pytest.mark.parametrize("case", list(_SQLITE_CHANGES))
async def test_sqlite_change_vs_transfer(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    cast: Cast,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    # Marked at the transfer's vehicle lock, so the change commits while it
    # waits there, and every re-read its refusal rests on comes after. On main
    # there's no such lock: the transfer runs into the parked write lock for a
    # 503, and the moving transfer never parks.
    caplog.set_level(logging.WARNING, logger="app.services.vehicle_lock")
    change = _SQLITE_CHANGES[case]
    lock = vehicle_lock.lock_vehicle_for_write

    async def mark_then_lock(db: AsyncSession, vin: str) -> None:
        await crossing.mark()
        await lock(db, vin)

    async def park_then_watch() -> None:
        # Installed now: the first party has passed any vehicle lock it takes.
        monkeypatch.setattr(vehicle_lock, "lock_vehicle_for_write", mark_then_lock)
        await crossing.park()

    owner_module, name = change.park_at
    wrap_after(monkeypatch, owner_module, name, park_then_watch)

    async with party_sessions(test_sessionmaker):
        changed, transfer = await crossing.run(
            change.send(client, cast), lambda: _transfer(client, cast.a, cast.vin, cast.y)
        )

    assert crossing.waited_on is None
    assert landed(changed).status_code == change.status
    response = landed(transfer)
    assert (response.status_code, response.json()) == change.refusal
    if change.owner is None:
        assert await _gone(test_sessionmaker, cast.vin)
        return
    owner = cast.x if change.owner == "x" else cast.z
    assert await _owner(test_sessionmaker, cast.vin) == owner.id
    assert await _transfers(test_sessionmaker, cast.vin) == (1 if change.owner == "z" else 0)
    if case == "moved":
        _owner_change_logged(caplog, cast)


async def test_transfer_rereads_a_held_recipient(cast: Cast, test_sessionmaker: Sessions) -> None:
    # A caller's session can already hold the recipient, as the service's own
    # unit tests hand it one. The checks after the lock judge the stored row.
    async with test_sessionmaker() as s:
        actor = await s.get(User, cast.a.id)
        assert actor is not None
        held = await s.get(User, cast.y.id)
        assert held is not None and held.is_active
        async with test_sessionmaker() as other:
            await other.execute(update(User).where(User.id == cast.y.id).values(is_active=False))
            await other.commit()
        with pytest.raises(HTTPException) as refused:
            await TransferService(s).transfer_vehicle(
                cast.vin, VehicleTransferRequest(to_user_id=cast.y.id), actor
            )

    assert (refused.value.status_code, refused.value.detail) == (
        400,
        "Cannot transfer to disabled user",
    )
    assert await _owner(test_sessionmaker, cast.vin) == cast.x.id
    assert await _transfers(test_sessionmaker, cast.vin) == 0
