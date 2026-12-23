"""Lock order for the vehicle and policy writers: their users first.

An account delete holds the user's row and then wants their vehicles and the
policies on them. A transfer used to hold the vehicle and a policy first and
want a key share on its owner, recipient or actor at the commit, so the two
deadlocked. Now it key-shares those users, then takes the vehicle lock, then
re-reads the actor and the vehicle before it writes. A fill-up with a driver
goes through the same helper after its gate, then gates again. A share, a
pinned supply and a policy's renewal or switch do the same with the users
they name, ahead of their write fence or policy lock.

Row locks only exist on PostgreSQL, so those pairs skip on SQLite. There the
write lock is the only wait, and the `test_sqlite_*` pairs pin the re-reads
after it.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models.fuel import FuelRecord
from app.models.insurance import InsurancePolicy, InsurancePolicyVehicle
from app.models.supply import Supply
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.models.vehicle_transfer import VehicleTransfer
from app.routes import auth as auth_routes
from app.schemas.family import VehicleTransferRequest
from app.services import auth as auth_service
from app.services import fuel_service, user_lock, vehicle_lock, vehicle_service
from app.services.insurance_service import InsuranceService
from app.services.transfer_service import TransferService
from app.services.vehicle_lock import LOCK_BUSY_DETAIL
from app.utils.household_time import household_today
from tests._lock_order import (
    KS,
    NKU,
    Account,
    Crossing,
    LockUsers,
    landed,
    party_sessions,
    until_lock_waiters,
    waits_on_users,
    wrap_after,
)
from tests._policy_scope import PolicyScope

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]

SIGNED_OUT = {"detail": "Could not validate credentials"}
ADMINS_ONLY = {"detail": "Only admins can transfer vehicles"}
NO_VEHICLE = {"detail": "Vehicle not found"}
NO_RECIPIENT = {"detail": "Recipient user not found"}
NO_DRIVER = {"detail": "driver_user_id: no such user"}
NOT_YOURS = {"detail": "Not authorized to access this vehicle"}
WRITE_NEEDED = {"detail": "Write permission required for this action"}
NO_POLICY = {"detail": "Insurance policy not found"}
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
    vin = await _seed_vehicle(test_sessionmaker, x, "LOCKXFER")
    return Cast(a=a, b=b, x=x, y=y, z=z, vin=vin)


async def _seed_vehicle(sessions: Sessions, owner: Account, prefix: str) -> str:
    """A committed vehicle for `owner`; it goes with its owner."""
    # 17 characters, like a real VIN.
    vin = f"{prefix}{uuid.uuid4().hex[: 17 - len(prefix)].upper()}"
    async with sessions() as s:
        s.add(Vehicle(vin=vin, user_id=owner.id, nickname="Lock order", vehicle_type="Car"))
        await s.commit()
    return vin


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


# ---- fill-ups, shares, pinned supplies and policy successors ----------------

type WriteKind = Literal["fuel_create", "fuel_update", "share", "supply", "renew", "replace"]
type Sender = Callable[[Account], Coroutine[Any, Any, Response]]

FILL_UP = {"date": "2032-02-10", "odometer_km": 5000, "liters": 40.0}


@dataclass(frozen=True)
class Garage:
    """Admins A and B, owner X of `vin`, all signed in, and a bystander Z."""

    a: Account
    b: Account
    x: Account
    z: Account
    vin: str


@pytest_asyncio.fixture
async def garage(lock_users: LockUsers, test_sessionmaker: Sessions) -> Garage:
    """The accounts and X's vehicle, all committed."""
    a = await lock_users.make(admin=True)
    b = await lock_users.make(admin=True)
    x = await lock_users.make()
    z = await lock_users.make(session=False)
    vin = await _seed_vehicle(test_sessionmaker, x, "LOCKWRIT")
    return Garage(a=a, b=b, x=x, z=z, vin=vin)


@pytest_asyncio.fixture
async def policies(test_sessionmaker: Sessions) -> AsyncIterator[PolicyScope]:
    """The policies this test makes, deleted afterwards. An account delete leaves them."""
    scope = PolicyScope()
    async with test_sessionmaker() as s:
        await scope.start(s)
    yield scope
    async with test_sessionmaker() as s:
        await scope.drop(s)
        await s.commit()


def _fill_up(client: AsyncClient, actor: Account, vin: str) -> Coroutine[Any, Any, Response]:
    """A fill-up with no driver."""
    body = FILL_UP | {"vin": vin}
    return client.post(f"/api/vehicles/{vin}/fuel", json=body, headers=actor.headers)


def _drive(
    client: AsyncClient, actor: Account, vin: str, driver: Account, record_id: int | None
) -> Coroutine[Any, Any, Response]:
    """A new fill-up with `driver` driving, or `driver` set on fill-up `record_id`."""
    if record_id is None:
        body = FILL_UP | {"vin": vin, "driver_user_id": driver.id}
        return client.post(f"/api/vehicles/{vin}/fuel", json=body, headers=actor.headers)
    return client.put(
        f"/api/vehicles/{vin}/fuel/{record_id}",
        json={"driver_user_id": driver.id},
        headers=actor.headers,
    )


def _share(
    client: AsyncClient, actor: Account, vin: str, to: Account
) -> Coroutine[Any, Any, Response]:
    return client.post(
        f"/api/family/vehicles/{vin}/shares",
        json={"user_id": to.id, "permission": "read"},
        headers=actor.headers,
    )


def _supply(client: AsyncClient, actor: Account, vin: str | None) -> Coroutine[Any, Any, Response]:
    body: dict[str, str] = {"name": "Oil filter", "unit_type": "count"}
    if vin is not None:
        body["vin"] = vin
    return client.post("/api/supplies", json=body, headers=actor.headers)


def _successor(
    client: AsyncClient, actor: Account, policy_id: int, kind: Literal["renew", "replace"]
) -> Coroutine[Any, Any, Response]:
    """The policy's next term, or a switch of all its vehicles to a new insurer."""
    url = f"/api/insurance/policies/{policy_id}/{kind}"
    if kind == "renew":
        return client.post(url, json={}, headers=actor.headers)
    today = household_today()
    switch = {
        "provider": "GEICO",
        "policy_number": "G-9",
        "start_date": today.isoformat(),
        "end_date": (today + timedelta(days=180)).isoformat(),
        "end_old_on": today.isoformat(),
    }
    return client.post(url, json=switch, headers=actor.headers)


async def _seed_fill_up(client: AsyncClient, g: Garage) -> int:
    """X's fill-up on V with no driver."""
    response = await _fill_up(client, g.x, g.vin)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _seed_policy(client: AsyncClient, g: Garage) -> int:
    """A policy X creates over V."""
    today = household_today()
    body = {
        "provider": "Progressive",
        "policy_number": "P-100",
        "start_date": (today - timedelta(days=30)).isoformat(),
        "end_date": (today + timedelta(days=150)).isoformat(),
        "premium_amount": "600.00",
        "premium_frequency": "Semi-Annual",
        "vehicles": [{"vin": g.vin, "policy_type": "Full Coverage"}],
    }
    response = await client.post("/api/insurance/policies", json=body, headers=g.x.headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _writer(client: AsyncClient, g: Garage, kind: WriteKind) -> Sender:
    """Seed what the write needs; it names X (as driver or creator) or shares V with Z."""
    if kind == "fuel_create":
        return lambda actor: _drive(client, actor, g.vin, g.x, None)
    if kind == "fuel_update":
        record_id = await _seed_fill_up(client, g)
        return lambda actor: _drive(client, actor, g.vin, g.x, record_id)
    if kind == "share":
        return lambda actor: _share(client, actor, g.vin, g.z)
    if kind == "supply":
        return lambda actor: _supply(client, actor, g.vin)
    policy_id = await _seed_policy(client, g)
    return lambda actor: _successor(client, actor, policy_id, kind)


async def _crossed(
    crossing: Crossing,
    sessions: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    change: Coroutine[Any, Any, Response],
    write: Callable[[], Coroutine[Any, Any, Response]],
) -> tuple[Response | BaseException, Response | BaseException]:
    """The account change parks at its user row lock while the write runs."""
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    async with party_sessions(sessions):
        return await crossing.run(change, write)


async def _policy_count(sessions: Sessions, scope: PolicyScope) -> int:
    async with sessions() as s:
        found = await s.scalar(
            select(func.count()).select_from(InsurancePolicy).where(scope.mine())
        )
        assert found is not None
        return found


async def _driven_by(sessions: Sessions, vin: str, driver: Account) -> int:
    """V's fill-ups with `driver` driving."""
    async with sessions() as s:
        counted = select(func.count()).select_from(FuelRecord).where(FuelRecord.vin == vin)
        found = await s.scalar(counted.where(FuelRecord.driver_user_id == driver.id))
        assert found is not None
        return found


async def _share_count(sessions: Sessions, vin: str) -> int:
    async with sessions() as s:
        counted = select(func.count()).select_from(VehicleShare)
        found = await s.scalar(counted.where(VehicleShare.vehicle_vin == vin))
        assert found is not None
        return found


@pytest.mark.parametrize(
    "kind", [pytest.param("fuel_create", id="create"), pytest.param("fuel_update", id="update")]
)
async def test_delete_vs_fuel_with_owner_driving(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: WriteKind,
) -> None:
    # On main the fill-up holds the vehicle lock and waits on its own write's
    # key share on X, and the delete's vehicle lock deadlocks with it.
    g = garage
    send = await _writer(client, g, kind)

    deleted, fuel = await _crossed(
        crossing, test_sessionmaker, monkeypatch, _delete_user(client, g.a, g.x), lambda: send(g.x)
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(fuel)
    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
    assert await _gone(test_sessionmaker, g.vin)


@pytest.mark.parametrize("deleted_user", ["driver", "actor"])
async def test_delete_vs_fuel_by_another(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    deleted_user: str,
) -> None:
    # The share names the driver and the actor even when they're different
    # people. On main a deleted driver fails the insert's FK for a 409, and an
    # admin deleted mid-write logs the fill-up without waiting at all.
    g = garage
    if deleted_user == "driver":
        change = _delete_user(client, g.a, g.z)
        actor, driver, expected = g.x, g.z, (422, NO_DRIVER)
    else:
        change = _delete_user(client, g.b, g.a)
        actor, driver, expected = g.a, g.x, (401, SIGNED_OUT)

    deleted, fuel = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        change,
        lambda: _drive(client, actor, g.vin, driver, None),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(fuel)
    assert (response.status_code, response.json()) == expected
    async with test_sessionmaker() as s:
        counted = select(func.count()).select_from(FuelRecord).where(FuelRecord.vin == g.vin)
        assert await s.scalar(counted) == 0


@pytest.mark.parametrize(
    "kind", [pytest.param("fuel_create", id="create"), pytest.param("fuel_update", id="update")]
)
async def test_demotion_vs_fuel_with_a_driver(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: WriteKind,
) -> None:
    # A reaches X's vehicle only as an admin, so the gate has to run after the
    # waits. On main nothing in the fill-up names A, and it lands.
    g = garage
    send = await _writer(client, g, kind)

    demoted, fuel = await _crossed(
        crossing, test_sessionmaker, monkeypatch, _demote(client, g.b, g.a), lambda: send(g.a)
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(demoted).status_code == 200
    response = landed(fuel)
    assert (response.status_code, response.json()) == (403, NOT_YOURS)
    assert await _driven_by(test_sessionmaker, g.vin, g.x) == 0


async def test_no_access_fill_up_is_refused_before_any_lock(
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Guard (passes on main, which gates first too): the gate stays ahead of
    # the users and V, so a caller with no way into V is refused holding
    # nothing. A share-first order would key-share X and wait out the delete.
    g = garage
    nobody = await lock_users.make()

    deleted, fuel = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _delete_user(client, g.a, g.x),
        lambda: _drive(client, nobody, g.vin, g.x, None),
    )

    assert crossing.waited_on is None
    assert landed(deleted).status_code == 204
    response = landed(fuel)
    assert (response.status_code, response.json()) == (403, NOT_YOURS)
    assert await _gone(test_sessionmaker, g.vin)


@pytest.mark.parametrize(
    "kind", [pytest.param("fuel_create", id="create"), pytest.param("fuel_update", id="update")]
)
async def test_transfer_vs_fuel_with_a_driver(
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: WriteKind,
) -> None:
    # X's fill-up passed its gate before A's transfer moved V to Z. The helper
    # re-reads V after its lock and refuses. A second gate alone would get back
    # the V the first one loaded and land; one gate after the lock would say 403.
    g = garage
    send = await _writer(client, g, kind)
    lock = vehicle_lock.lock_vehicle_for_write

    async def mark_then_lock(db: AsyncSession, vin: str) -> None:
        await crossing.mark()
        await lock(db, vin)

    async def park_then_watch() -> None:
        if crossing.dialect != "postgresql":
            # No lock to find on SQLite: mark the fill-up where it takes the
            # write lock, under main's name for it too.
            monkeypatch.setattr(vehicle_lock, "lock_vehicle_for_write", mark_then_lock)
            monkeypatch.setattr(fuel_service, "lock_vehicle_for_write", mark_then_lock)
        await crossing.park()

    wrap_after(monkeypatch, vehicle_lock, "lock_vehicle_for_write", park_then_watch)

    async with party_sessions(test_sessionmaker):
        moved, fuel = await crossing.run(_transfer(client, g.a, g.vin, g.z), lambda: send(g.x))

    waited = crossing.waited_on
    if crossing.dialect == "postgresql":
        assert waited is not None and waited.startswith("SELECT vin FROM vehicles")
        assert NKU in waited
    else:
        assert waited is None
    assert landed(moved).status_code == 200
    response = landed(fuel)
    assert (response.status_code, response.json()) == (503, BUSY)
    assert await _owner(test_sessionmaker, g.vin) == g.z.id
    assert await _driven_by(test_sessionmaker, g.vin, g.x) == 0


async def test_lock_rereads_a_held_share(
    garage: Garage,
    lock_users: LockUsers,
    test_engine: AsyncEngine,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A caller that keeps the actor's share for V after its first gate gets it
    # back unchanged from a plain select. A holder lowers it to read and commits
    # while the helper waits on V, so only a refresh after the lock sees it.
    g = garage
    sharee = await lock_users.make()
    async with test_sessionmaker() as s:
        s.add(
            VehicleShare(vehicle_vin=g.vin, user_id=sharee.id, permission="write", shared_by=g.x.id)
        )
        await s.commit()
    lock = vehicle_lock.lock_vehicle_for_write
    waiting = asyncio.Event()

    async def mark_then_lock(db: AsyncSession, vin: str) -> None:
        waiting.set()
        await lock(db, vin)

    # The holder calls the real lock, so only the helper's call marks.
    monkeypatch.setattr(vehicle_lock, "lock_vehicle_for_write", mark_then_lock)
    mine = VehicleShare.vehicle_vin == g.vin, VehicleShare.user_id == sharee.id

    async with test_sessionmaker() as holder, test_sessionmaker() as s:
        actor = await s.get(User, sharee.id)
        assert actor is not None
        vehicle = await auth_service.get_vehicle_or_403(g.vin, actor, s, require_write=True)
        held = (await s.execute(select(VehicleShare).where(*mine))).scalar_one()
        assert held.permission == "write"
        await lock(holder, g.vin)
        await holder.execute(update(VehicleShare).where(*mine).values(permission="read"))

        locked = asyncio.create_task(
            vehicle_lock.lock_vehicle_after_users(s, vehicle, actor, [g.x.id])
        )
        try:
            await asyncio.wait_for(waiting.wait(), 5)
            if test_engine.dialect.name == "postgresql":
                await until_lock_waiters(test_sessionmaker, 1)
        finally:
            await holder.commit()
        vehicle = await locked
        with pytest.raises(HTTPException) as refused:
            await auth_service.get_vehicle_or_403(g.vin, actor, s, require_write=True)
        assert held.permission == "read"

    assert (refused.value.status_code, refused.value.detail) == (403, WRITE_NEEDED["detail"])


async def test_delete_vs_share_by_owner(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the share waits on INSERT INTO vehicle_shares, its shared_by key
    # share on X.
    g = garage

    deleted, share = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _delete_user(client, g.a, g.x),
        lambda: _share(client, g.x, g.vin, g.z),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(share)
    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
    assert await _gone(test_sessionmaker, g.vin)


async def test_delete_vs_share_recipient(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the share waits on INSERT INTO vehicle_shares, its key share on
    # Z, then fails that FK for a 409 that says the share already exists.
    g = garage

    deleted, share = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _delete_user(client, g.a, g.z),
        lambda: _share(client, g.x, g.vin, g.z),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(share)
    assert (response.status_code, response.json()) == (404, NO_RECIPIENT)
    assert await _share_count(test_sessionmaker, g.vin) == 0


async def test_delete_vs_pinned_supply(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the supply waits on INSERT INTO supplies. It deadlocks if its vin
    # FK check comes first, else its creator's FK fails for a 500.
    g = garage
    named = select(func.count()).select_from(Supply).where(Supply.name == "Oil filter")
    async with test_sessionmaker() as s:
        before = await s.scalar(named)

    deleted, supply = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _delete_user(client, g.a, g.x),
        lambda: _supply(client, g.x, g.vin),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(supply)
    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
    assert await _gone(test_sessionmaker, g.vin)
    async with test_sessionmaker() as s:
        assert await s.get(User, g.x.id) is None
        assert await s.scalar(named) == before


@pytest.mark.parametrize("kind", ["renew", "replace"])
async def test_delete_vs_policy_successor(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    policies: PolicyScope,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: WriteKind,
) -> None:
    # On main the successor holds the old policy FOR UPDATE and waits on
    # INSERT INTO insurance_policies, its creator's key share on X. The
    # delete's release_vehicle then wants the old policy, and they deadlock.
    g = garage
    send = await _writer(client, g, kind)

    deleted, successor = await _crossed(
        crossing, test_sessionmaker, monkeypatch, _delete_user(client, g.a, g.x), lambda: send(g.x)
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(successor)
    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
    assert await _policy_count(test_sessionmaker, policies) == 1


@pytest.mark.parametrize("kind", ["renew", "replace"])
async def test_demotion_vs_policy_successor(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    policies: PolicyScope,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: WriteKind,
) -> None:
    # A reaches X's policy only as an admin. On main the successor waits on its
    # creator's key share on A, then lands once the demotion commits.
    g = garage
    send = await _writer(client, g, kind)

    demoted, successor = await _crossed(
        crossing, test_sessionmaker, monkeypatch, _demote(client, g.b, g.a), lambda: send(g.a)
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(demoted).status_code == 200
    response = landed(successor)
    assert (response.status_code, response.json()) == (404, NO_POLICY)
    assert await _policy_count(test_sessionmaker, policies) == 1


@pytest.mark.parametrize("write", ["fuel", "supply"])
async def test_unlocked_writes_take_no_user_lock(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    write: str,
) -> None:
    """Guard (passes on main): a fill-up with no driver and an unpinned supply hold
    nothing an account change wants, so they take no user lock (fork F6)."""
    g = garage
    try:
        demoted, sent = await _crossed(
            crossing,
            test_sessionmaker,
            monkeypatch,
            _demote(client, g.b, g.a),
            lambda: _fill_up(client, g.a, g.vin) if write == "fuel" else _supply(client, g.a, None),
        )

        # The fill-up names no user. The supply's creator FK waits at its insert.
        waited = crossing.waited_on
        if write == "fuel":
            assert waited is None
        else:
            assert waited is not None and waited.startswith("INSERT INTO supplies")
        assert landed(demoted).status_code == 200
        assert landed(sent).status_code == 201
    finally:
        async with test_sessionmaker() as s:
            await s.execute(delete(Supply).where(Supply.created_by_user_id == g.a.id))
            await s.commit()


@dataclass(frozen=True)
class SQLiteWrite:
    """An account change that parks holding SQLite's write lock while a write waits on it."""

    change: Literal["delete_x", "delete_z", "demote_a"]
    write: WriteKind
    refusal: tuple[int, dict[str, str]]


_SQLITE_WRITES: dict[str, SQLiteWrite] = {
    "fuel_create": SQLiteWrite("delete_x", "fuel_create", (401, SIGNED_OUT)),
    "fuel_update": SQLiteWrite("delete_x", "fuel_update", (401, SIGNED_OUT)),
    "fuel_create_demoted": SQLiteWrite("demote_a", "fuel_create", (403, NOT_YOURS)),
    "fuel_update_demoted": SQLiteWrite("demote_a", "fuel_update", (403, NOT_YOURS)),
    "share": SQLiteWrite("delete_x", "share", (401, SIGNED_OUT)),
    "share_recipient": SQLiteWrite("delete_z", "share", (404, NO_RECIPIENT)),
    "supply": SQLiteWrite("delete_x", "supply", (401, SIGNED_OUT)),
    "renew": SQLiteWrite("delete_x", "renew", (401, SIGNED_OUT)),
    "replace": SQLiteWrite("delete_x", "replace", (401, SIGNED_OUT)),
    "renew_demoted": SQLiteWrite("demote_a", "renew", (404, NO_POLICY)),
    "replace_demoted": SQLiteWrite("demote_a", "replace", (404, NO_POLICY)),
}

#: Where each write takes SQLite's write lock: the vehicle lock, the fence, `_lock`.
_WRITE_LOCK: dict[WriteKind, tuple[object, str]] = {
    "fuel_create": (vehicle_lock, "lock_vehicle_for_write"),
    "fuel_update": (vehicle_lock, "lock_vehicle_for_write"),
    "share": (user_lock, "sqlite_begin_immediate"),
    "supply": (user_lock, "sqlite_begin_immediate"),
    "renew": (InsuranceService, "_lock"),
    "replace": (InsuranceService, "_lock"),
}


def _change(
    client: AsyncClient, g: Garage, change: Literal["delete_x", "delete_z", "demote_a"]
) -> Coroutine[Any, Any, Response]:
    if change == "delete_x":
        return _delete_user(client, g.a, g.x)
    if change == "delete_z":
        return _delete_user(client, g.a, g.z)
    return _demote(client, g.b, g.a)


@pytest.mark.parametrize("case", list(_SQLITE_WRITES))
async def test_sqlite_change_vs_write(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    policies: PolicyScope,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # Marked where the write takes the write lock, so the change commits while
    # it waits there and every re-read its refusal rests on comes after. On
    # main the share and the supply take no lock before their insert, which
    # runs into the parked one for a 503; the others judge X or A before it.
    spec = _SQLITE_WRITES[case]
    g = garage
    send = await _writer(client, g, spec.write)
    actor = g.a if spec.change == "demote_a" else g.x
    owner, name = _WRITE_LOCK[spec.write]
    take_lock = getattr(owner, name)

    async def mark_then_lock(*args: Any, **kwargs: Any) -> Any:
        await crossing.mark()
        return await take_lock(*args, **kwargs)

    async def park_then_watch() -> None:
        # Installed now, so nothing the change takes before its park can set the mark.
        monkeypatch.setattr(owner, name, mark_then_lock)
        await crossing.park()

    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        changed, write = await crossing.run(_change(client, g, spec.change), lambda: send(actor))

    assert crossing.waited_on is None
    assert landed(changed).status_code == (200 if spec.change == "demote_a" else 204)
    response = landed(write)
    assert (response.status_code, response.json()) == spec.refusal
    if spec.change == "delete_x":
        assert await _gone(test_sessionmaker, g.vin)
    else:
        assert await _share_count(test_sessionmaker, g.vin) == 0
        assert await _driven_by(test_sessionmaker, g.vin, g.x) == 0
    seeded = 1 if spec.write in ("renew", "replace") else 0
    assert await _policy_count(test_sessionmaker, policies) == seeded
