"""Lock order for the vehicle and policy writers: their users first.

An account delete holds the user's row and then wants their vehicles and the
policies on them. A transfer used to hold the vehicle and a policy first and
want a key share on its owner, recipient or actor at the commit, so the two
deadlocked. Now it key-shares those users, then takes the vehicle lock, then
re-reads the actor and the vehicle before it writes. A fill-up with a driver
goes through the same helper after its gate, then gates again. A share, a
pinned supply and a policy's renewal or switch do the same with the users
they name, ahead of their write fence or policy lock. The fuel CSV, insurance
CSV and vehicle JSON imports go through the helper too, and the JSON import
locks the other vehicles its usages move to along with its own.

Row locks only exist on PostgreSQL, so those pairs skip on SQLite. There the
write lock is the only wait, and the `test_sqlite_*` pairs pin the re-reads
after it.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Sequence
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
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.supply import Supply, SupplyUsage
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.models.vehicle_transfer import VehicleTransfer
from app.routes import auth as auth_routes
from app.routes.import_data._matching import _DuplicateMatcher
from app.schemas.family import VehicleTransferRequest
from app.services import auth as auth_service
from app.services import fuel_service, sharing_service, user_lock, vehicle_lock, vehicle_service
from app.services.insurance_service import InsuranceService
from app.services.transfer_service import TransferService
from app.services.vehicle_lock import LOCK_BUSY_DETAIL
from app.utils.household_time import household_today
from tests._lock_order import (
    KS,
    NKU,
    PARTY_HEADER,
    Account,
    Crossing,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    until_lock_waiters,
    waits_on_users,
    wrap_after,
)
from tests._policy_scope import PolicyScope
from tests.integration.routes._json_backup import V9

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]

SIGNED_OUT = {"detail": "Could not validate credentials"}
ADMINS_ONLY = {"detail": "Only admins can transfer vehicles"}
NO_VEHICLE = {"detail": "Vehicle not found"}
NO_RECIPIENT = {"detail": "Recipient user not found"}
ONLY_OWNER = {"detail": "Only the owner or an admin can share this vehicle"}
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
    # nothing. A share-first order would key-share X and wait out the delete
    # (on SQLite, run into the write lock).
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


async def _settle(locked: asyncio.Task[Any]) -> None:
    """Let a held-row test's helper call finish, and raise its own error if it failed.

    Called from the test's `finally`, before its session closes: a helper still
    running there leaks a transaction that hangs the next test's teardown. A helper
    that failed before it marked is the real cause, not the mark's timeout.
    """
    await asyncio.wait([locked], timeout=10)
    if locked.done() and not locked.cancelled() and (error := locked.exception()) is not None:
        # Raised from the test's finally, it would take on whatever that finally is
        # unwinding as its context, so the helper's own goes back on after.
        context = error.__context__
        try:
            raise error
        finally:
            error.__context__ = context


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
            await _settle(locked)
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


@pytest.mark.parametrize("case", ["recipient_deleted", "caller_deleted", "no_vehicle"])
async def test_no_access_share_is_refused_before_any_lock(
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # The gate runs on plain reads, ahead of the key shares and the write lock,
    # so a caller with no way in is refused holding nothing. On b4c17838 the
    # share took those first and waited out the delete.
    g = garage
    nobody = await lock_users.make()
    gone = nobody if case == "caller_deleted" else g.z
    if case == "no_vehicle":
        actor, vin, refusal = g.x, f"LOCKNONE{uuid.uuid4().hex[:9].upper()}", (404, NO_VEHICLE)
    else:
        actor, vin, refusal = nobody, g.vin, (403, ONLY_OWNER)
    locked: list[AsyncSession] = []
    take_lock = sharing_service.take_sqlite_write_lock

    async def watched(db: AsyncSession) -> None:
        # Marks too, so on b4c17838 SQLite's wait here fails the test, not the deadline.
        locked.append(db)
        await crossing.mark()
        await take_lock(db)

    monkeypatch.setattr(sharing_service, "take_sqlite_write_lock", watched)

    deleted, share = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _delete_user(client, g.a, gone),
        lambda: _share(client, actor, vin, g.z),
    )

    assert crossing.waited_on is None
    assert locked == []
    assert landed(deleted).status_code == 204
    response = landed(share)
    assert (response.status_code, response.json()) == refusal
    assert await _share_count(test_sessionmaker, g.vin) == 0


async def test_demotion_vs_share(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A passes the first gate as an admin, then waits on its own key share.
    # The second gate, after the wait, sees the demotion.
    g = garage

    demoted, share = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _demote(client, g.b, g.a),
        lambda: _share(client, g.a, g.vin, g.z),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(demoted).status_code == 200
    response = landed(share)
    assert (response.status_code, response.json()) == (403, ONLY_OWNER)
    assert await _share_count(test_sessionmaker, g.vin) == 0


async def test_owner_change_after_the_share_gate(
    client: AsyncClient,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both dialects, no crossing: V goes to B between X's first gate and the
    # locks. The second gate has to read V again, not the first gate's copy.
    g = garage
    share_rows = sharing_service.share_user_rows

    async def transferred_first(db: AsyncSession, user_ids: Iterable[int | None]) -> None:
        async with test_sessionmaker() as s:
            await s.execute(update(Vehicle).where(Vehicle.vin == g.vin).values(user_id=g.b.id))
            await s.commit()
        await share_rows(db, user_ids)

    monkeypatch.setattr(sharing_service, "share_user_rows", transferred_first)

    response = await _share(client, g.x, g.vin, g.z)

    assert (response.status_code, response.json()) == (403, ONLY_OWNER)
    assert await _owner(test_sessionmaker, g.vin) == g.b.id
    assert await _share_count(test_sessionmaker, g.vin) == 0


async def test_share_refuses_an_actor_whose_id_was_reused(
    client: AsyncClient,
    garage: Garage,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both dialects, no crossing: A's account goes and a new admin takes its id
    # just before the share's first lock. On b4c17838 the re-read matched on the
    # id alone, so the share went on as the new account.
    g = garage
    share_rows = sharing_service.share_user_rows

    async def replace_a_first(db: AsyncSession, user_ids: Iterable[int | None]) -> None:
        async with test_sessionmaker() as s:
            created_at = await s.scalar(select(User.created_at).where(User.id == g.a.id))
            assert created_at is not None
            await s.execute(delete(User).where(User.id == g.a.id))
            tag = uuid.uuid4().hex[:12]
            s.add(
                User(
                    id=g.a.id,
                    username=f"lockorder_{tag}",
                    email=f"lockorder_{tag}@example.com",
                    is_active=True,
                    is_admin=True,
                    created_at=created_at + timedelta(seconds=1),
                )
            )
            await s.commit()
        await share_rows(db, user_ids)

    monkeypatch.setattr(sharing_service, "share_user_rows", replace_a_first)

    response = await _share(client, g.a, g.vin, g.z)

    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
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
    "share_demoted": SQLiteWrite("demote_a", "share", (403, ONLY_OWNER)),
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


# ---- imports -----------------------------------------------------------------

type ImportKind = Literal["fuel_csv", "insurance_csv", "vehicle_json"]

IMPORT_KINDS: list[ImportKind] = ["fuel_csv", "insurance_csv", "vehicle_json"]

_IMPORT_ROUTES: dict[ImportKind, tuple[str, str, str]] = {
    "fuel_csv": ("fuel/csv", "fuel.csv", "text/csv"),
    "insurance_csv": ("insurance/csv", "insurance.csv", "text/csv"),
    "vehicle_json": ("json", "vehicle.json", "application/json"),
}

_FUEL_CSV_HEADER = "Date,Odometer (km),Liters,Full Tank,Driver ID,Driver"
_INSURANCE_CSV = (
    "Provider,Policy Number,Type,Start Date,End Date,Premium,Premium Frequency,"
    "Deductible,Coverage Limits,Notes\n"
    "Progressive,P-LOCK,Full Coverage,2026-01-01,2026-07-01,600.00,Semi-Annual,500.00,,\n"
)
#: The day of the job a can was used on, at the visit `Cans.seed` makes.
_JOB_DAY = "2026-03-01"


@dataclass(frozen=True)
class Can:
    """A shared can used on the job at a visit to `vin`, as that vehicle's own restore leaves it."""

    id: int
    name: str
    vin: str
    visit_id: int


class Cans:
    """Shared cans for the import tests, deleted afterwards. They outlive the vehicles."""

    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions
        self._ids: list[int] = []

    async def seed(self, vin: str) -> Can:
        """A visit to `vin` whose one job used 2 of a new shared can."""
        name = f"Can {uuid.uuid4().hex[:8]}"
        async with self._sessions() as s:
            can = Supply(name=name, unit_type="count")
            visit = ServiceVisit(
                vin=vin, date=date.fromisoformat(_JOB_DAY), service_category="Maintenance"
            )
            s.add_all([can, visit])
            await s.flush()
            job = ServiceLineItem(visit_id=visit.id, description="Job")
            s.add(job)
            await s.flush()
            s.add(SupplyUsage(supply_id=can.id, service_line_item_id=job.id, quantity=Decimal("2")))
            await s.commit()
            self._ids.append(can.id)
            return Can(id=can.id, name=name, vin=vin, visit_id=visit.id)

    async def cleanup(self) -> None:
        async with self._sessions() as s:
            await s.execute(delete(Supply).where(Supply.id.in_(self._ids)))
            await s.commit()


@pytest_asyncio.fixture
async def cans(test_sessionmaker: Sessions) -> AsyncIterator[Cans]:
    """Shared cans, deleted afterwards."""
    made = Cans(test_sessionmaker)
    yield made
    await made.cleanup()


def _upload(
    client: AsyncClient,
    actor: Account,
    vin: str,
    kind: ImportKind,
    content: str,
    *,
    party: str | None = None,
) -> Coroutine[Any, Any, Response]:
    """Post `content` to `kind`'s import into `vin`, tagged with `party` when given."""
    route, filename, media = _IMPORT_ROUTES[kind]
    headers = actor.headers if party is None else actor.headers | {PARTY_HEADER: party}
    return client.post(
        f"/api/import/vehicles/{vin}/{route}",
        files={"file": (filename, content.encode(), media)},
        headers=headers,
    )


def _fuel_csv(driver: Account | None) -> str:
    """One fill-up, with `driver` driving when given."""
    cells = f"{driver.id},{driver.username}" if driver is not None else ","
    return f"{_FUEL_CSV_HEADER}\n2032-03-01,5000,40,True,{cells}\n"


def _fuel_row(driver: Account | None) -> dict[str, Any]:
    """A backup's fill-up, with `driver` driving when given."""
    row: dict[str, Any] = {"date": "2032-03-02", "odometer_km": 5000, "liters": 40}
    if driver is not None:
        row |= {"driver_user_id": driver.id, "driver_username": driver.username}
    return row


def _one_row(kind: ImportKind, driver: Account | None) -> str:
    """One row of `kind`: a fill-up with `driver` driving, a policy, or a pinned supply."""
    if kind == "fuel_csv":
        return _fuel_csv(driver)
    if kind == "insurance_csv":
        return _INSURANCE_CSV
    supply = {"name": f"Lock order {uuid.uuid4().hex[:8]}", "unit_type": "count"}
    return json.dumps({**V9, "supplies": [supply]})


def _moving(can: Can, *, driver: Account | None = None) -> str:
    """A backup whose pinned can was used on `can`'s job, plus a fill-up when `driver` is given."""
    use = {"vin": can.vin, "date": _JOB_DAY, "description": "Job", "quantity": "2"}
    backup: dict[str, Any] = {
        **V9,
        "supplies": [{"name": can.name, "unit_type": "count", "used_elsewhere": [use]}],
    }
    if driver is not None:
        backup["fuel_records"] = [_fuel_row(driver)]
    return json.dumps(backup)


def _unmatched(can: Can) -> str:
    """The import's warning for a use of `can` it didn't place."""
    return (
        f'2 of supply "{can.name}" was used on {can.vin}\'s service on {_JOB_DAY} '
        "and couldn't be matched here, so it isn't counted"
    )


async def _job_supplies(sessions: Sessions, can: Can) -> list[int]:
    """The supplies the usages on `can`'s job name now."""
    async with sessions() as s:
        found = await s.scalars(
            select(SupplyUsage.supply_id)
            .join(ServiceLineItem, SupplyUsage.service_line_item_id == ServiceLineItem.id)
            .where(ServiceLineItem.visit_id == can.visit_id)
            .order_by(SupplyUsage.id)
        )
        return list(found)


async def _pinned_id(sessions: Sessions, vin: str) -> int:
    """The one supply pinned to `vin`."""
    async with sessions() as s:
        return (await s.scalars(select(Supply.id).where(Supply.vin == vin))).one()


async def _imported(sessions: Sessions, kind: ImportKind, vin: str, scope: PolicyScope) -> int:
    """What an import of `kind` wrote: V's fill-ups, this test's policies or V's pinned supplies."""
    if kind == "fuel_csv":
        counted = select(func.count()).select_from(FuelRecord).where(FuelRecord.vin == vin)
    elif kind == "insurance_csv":
        counted = select(func.count()).select_from(InsurancePolicy).where(scope.mine())
    else:
        counted = select(func.count()).select_from(Supply).where(Supply.vin == vin)
    async with sessions() as s:
        found = await s.scalar(counted)
        assert found is not None
        return found


@pytest.mark.parametrize("kind", IMPORT_KINDS)
async def test_delete_vs_import_by_owner(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    policies: PolicyScope,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: ImportKind,
) -> None:
    # On main the import holds V and waits on its first insert that names X:
    # the fill-up's driver, or the policy's or the supply's creator. The delete
    # then wants V, and they deadlock.
    g = garage

    deleted, imported = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        _delete_user(client, g.a, g.x),
        lambda: _upload(client, g.x, g.vin, kind, _one_row(kind, g.x)),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(imported)
    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
    assert await _gone(test_sessionmaker, g.vin)
    assert await _imported(test_sessionmaker, kind, g.vin, policies) == 0


@pytest.mark.parametrize("kind", ["fuel_csv", "vehicle_json"])
async def test_delete_vs_import_naming_another_user(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    cans: Cans,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    kind: ImportKind,
) -> None:
    # The import shares every user its file names before it locks anything.
    # On main X's fill-up with Z driving waits on INSERT INTO fuel_records,
    # then fails Z's FK. A's backup moves X's usage off V first, then its
    # fill-up waits on X, and X's delete wants that usage row: a deadlock.
    g = garage
    setup: dict[str, Callable[[AsyncSession], None]] = {}
    if kind == "fuel_csv":
        gone, actor, vin, content = g.z, g.x, g.vin, _fuel_csv(g.z)
    else:
        gone, actor = g.x, g.a
        vin = await _seed_vehicle(test_sessionmaker, g.a, "LOCKIMPA")
        content = _moving(await cans.seed(g.vin), driver=g.x)
        # A move before the wait would set the mark, and nothing would be waited on.
        setup["import"] = lambda s: after_statement(s, "update", "supply_usages", crossing.mark)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker, setup):
        deleted, imported = await crossing.run(
            _delete_user(client, g.b, gone),
            lambda: _upload(client, actor, vin, kind, content, party="import"),
        )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(deleted).status_code == 204
    response = landed(imported)
    assert response.status_code == 200, response.text
    async with test_sessionmaker() as s:
        fuel = (await s.scalars(select(FuelRecord).where(FuelRecord.vin == vin))).one()
        assert (fuel.driver_user_id, fuel.driver_name_freetext) == (None, gone.username)
    if kind == "vehicle_json":
        assert await _gone(test_sessionmaker, g.vin)


async def test_import_moves_a_used_elsewhere_usage(
    client: AsyncClient, garage: Garage, cans: Cans, test_sessionmaker: Sessions
) -> None:
    """Control (passes on main by design): the cross-owner seed reaches the move, so
    the tests that mark there can fire. It fails if the import's pre-pass misses V,
    since the move then never runs."""
    g = garage
    vin_a = await _seed_vehicle(test_sessionmaker, g.a, "LOCKIMPA")
    can = await cans.seed(g.vin)

    async with party_sessions(test_sessionmaker):
        response = await _upload(client, g.a, vin_a, "vehicle_json", _moving(can, driver=g.x))

    assert response.status_code == 200, response.text
    assert (response.json()["errors"], response.json()["warnings"]) == ([], [])
    assert await _job_supplies(test_sessionmaker, can) == [
        await _pinned_id(test_sessionmaker, vin_a)
    ]


async def test_import_places_a_use_on_its_own_vehicle(
    client: AsyncClient,
    garage: Garage,
    cans: Cans,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backup brought into the vehicle its use names still places it. That vehicle
    is the import's own, locked already, so the import takes the single lock and
    no other."""
    g = garage
    can = await cans.seed(g.vin)
    taken: list[tuple[str, list[str]]] = []
    one, many = vehicle_lock.lock_vehicle_for_write, vehicle_lock.lock_vehicles_for_write

    async def lock_one(db: AsyncSession, vin: str) -> None:
        taken.append(("one", [vin]))
        await one(db, vin)

    async def lock_many(db: AsyncSession, vins: Sequence[str], **kwargs: Any) -> None:
        taken.append(("many", list(vins)))
        await many(db, vins, **kwargs)

    monkeypatch.setattr(vehicle_lock, "lock_vehicle_for_write", lock_one)
    monkeypatch.setattr(vehicle_lock, "lock_vehicles_for_write", lock_many)

    async with party_sessions(test_sessionmaker):
        response = await _upload(client, g.x, g.vin, "vehicle_json", _moving(can))

    assert response.status_code == 200, response.text
    assert (response.json()["errors"], response.json()["warnings"]) == ([], [])
    assert await _job_supplies(test_sessionmaker, can) == [
        await _pinned_id(test_sessionmaker, g.vin)
    ]
    assert taken == [("one", [g.vin])]


@pytest.mark.parametrize("kind", IMPORT_KINDS)
@pytest.mark.parametrize("change", ["delete", "demote"])
async def test_actor_change_vs_import(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    policies: PolicyScope,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    kind: ImportKind,
) -> None:
    # A reaches X's V only as an admin, so the gate runs again after the waits.
    # On main the fill-up never waits on A and lands. The policy and the
    # supply wait on their creator's insert, then fail its FK or land.
    g = garage
    first = _delete_user if change == "delete" else _demote

    changed, imported = await _crossed(
        crossing,
        test_sessionmaker,
        monkeypatch,
        first(client, g.b, g.a),
        lambda: _upload(client, g.a, g.vin, kind, _one_row(kind, None)),
    )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(changed).status_code == (204 if change == "delete" else 200)
    response = landed(imported)
    expected = (401, SIGNED_OUT) if change == "delete" else (403, NOT_YOURS)
    assert (response.status_code, response.json()) == expected
    assert await _imported(test_sessionmaker, kind, g.vin, policies) == 0


@pytest.mark.parametrize("kind", IMPORT_KINDS)
@pytest.mark.parametrize("mark", ["after_auth", "at_lock"])
async def test_sqlite_demotion_vs_import(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    policies: PolicyScope,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    mark: str,
    kind: ImportKind,
) -> None:
    # The demotion parks holding the write lock from lock_auth_settings. On
    # main the import judges A before it waits at its vehicle lock, and lands
    # once the demotion commits. Marked at the lock, a re-read moved ahead of
    # it would still see an admin.
    g = garage
    take = vehicle_lock.sqlite_begin_immediate

    async def mark_then_lock(db: AsyncSession, contract: str) -> None:
        await crossing.mark()
        await take(db, contract)

    async def park_then_watch() -> None:
        # Installed now, so B's own sign-in check can't set the mark.
        if mark == "after_auth":
            wrap_after(monkeypatch, auth_service, "authenticate_session", crossing.mark)
        else:
            monkeypatch.setattr(vehicle_lock, "sqlite_begin_immediate", mark_then_lock)
        await crossing.park()

    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        changed, imported = await crossing.run(
            _demote(client, g.b, g.a),
            lambda: _upload(client, g.a, g.vin, kind, _one_row(kind, None)),
        )

    assert crossing.waited_on is None
    assert landed(changed).status_code == 200
    response = landed(imported)
    assert (response.status_code, response.json()) == (403, NOT_YOURS)
    assert await _imported(test_sessionmaker, kind, g.vin, policies) == 0


async def test_demotion_vs_import_moving_a_usage(
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    cans: Cans,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A's backup goes into A's own vehicle but moves a usage off X's V, which A
    # reaches only as an admin. The move is judged again on A after the waits.
    # On main A is judged once, before the demotion commits, and the usage moves.
    g = garage
    vin_a = await _seed_vehicle(test_sessionmaker, g.a, "LOCKIMPA")
    can = await cans.seed(g.vin)
    take = vehicle_lock.sqlite_begin_immediate

    async def mark_then_lock(db: AsyncSession, contract: str) -> None:
        await crossing.mark()
        await take(db, contract)

    async def park_then_watch() -> None:
        if crossing.dialect != "postgresql":
            # No lock to find on SQLite: mark the import where it takes the write lock.
            monkeypatch.setattr(vehicle_lock, "sqlite_begin_immediate", mark_then_lock)
        await crossing.park()

    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        demoted, imported = await crossing.run(
            _demote(client, g.b, g.a),
            lambda: _upload(client, g.a, vin_a, "vehicle_json", _moving(can)),
        )

    if crossing.dialect == "postgresql":
        assert waits_on_users(crossing.waited_on, KS)
    else:
        assert crossing.waited_on is None
    assert landed(demoted).status_code == 200
    response = landed(imported)
    assert response.status_code == 200, response.text
    assert (response.json()["errors"], response.json()["warnings"]) == ([], [_unmatched(can)])
    assert await _job_supplies(test_sessionmaker, can) == [can.id]


async def test_vehicle_delete_vs_import_moving_its_usage(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    cans: Cans,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A's backup moves a usage off X's V, so the import locks V with its own
    # vehicle before it moves anything. On main it moves the usage holding only
    # its own vehicle, and V's delete then waits on that usage row.
    g = garage
    vin_a = await _seed_vehicle(test_sessionmaker, g.a, "LOCKIMPA")
    can = await cans.seed(g.vin)
    wrap_after(monkeypatch, vehicle_service, "lock_vehicle_for_write", crossing.park)
    setup: dict[str, Callable[[AsyncSession], None]] = {
        "import": lambda s: after_statement(s, "update", "supply_usages", crossing.mark)
    }

    async with party_sessions(test_sessionmaker, setup):
        deleted, imported = await crossing.run(
            client.delete(f"/api/vehicles/{g.vin}", headers=g.x.headers),
            lambda: _upload(client, g.a, vin_a, "vehicle_json", _moving(can), party="import"),
        )

    waited = crossing.waited_on
    assert waited is not None and waited.startswith("SELECT vehicles.vin") and NKU in waited
    assert landed(deleted).status_code == 204
    response = landed(imported)
    assert response.status_code == 200, response.text
    assert (response.json()["errors"], response.json()["warnings"]) == ([], [_unmatched(can)])
    assert await _gone(test_sessionmaker, g.vin)


async def test_import_leaves_a_vehicle_it_cannot_edit_alone(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    garage: Garage,
    cans: Cans,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guard (passes on main, which locks no other vehicle): X can't write to Z's
    vehicle, so the import neither waits on it nor moves anything there."""
    g = garage
    vin_z = await _seed_vehicle(test_sessionmaker, g.z, "LOCKIMPZ")
    can = await cans.seed(vin_z)
    wrap_after(monkeypatch, vehicle_service, "lock_vehicle_for_write", crossing.park)

    async with party_sessions(test_sessionmaker):
        deleted, imported = await crossing.run(
            client.delete(f"/api/vehicles/{vin_z}", headers=g.a.headers),
            lambda: _upload(client, g.x, g.vin, "vehicle_json", _moving(can)),
        )

    assert crossing.waited_on is None
    assert landed(deleted).status_code == 204
    response = landed(imported)
    assert response.status_code == 200, response.text
    assert (response.json()["errors"], response.json()["warnings"]) == ([], [_unmatched(can)])


async def test_import_skips_a_vehicle_it_did_not_lock(
    client: AsyncClient,
    garage: Garage,
    cans: Cans,
    test_engine: AsyncEngine,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # X gets a write share on Z's vehicle after the import looked, so that
    # vehicle isn't locked and the use stays where it is. On main X's rights
    # are read only at the move, which lands.
    g = garage
    vin_z = await _seed_vehicle(test_sessionmaker, g.z, "LOCKIMPZ")
    can = await cans.seed(vin_z)

    async def grant() -> None:
        async with test_sessionmaker() as s:
            s.add(
                VehicleShare(
                    vehicle_vin=vin_z, user_id=g.x.id, permission="write", shared_by=g.z.id
                )
            )
            await s.commit()

    if test_engine.dialect.name == "postgresql":
        # Right after the lock, the same spot on main and now.
        wrap_after(monkeypatch, _DuplicateMatcher, "before_import", grant)
    else:
        # SQLite's write lock would hold the grant up, so it lands just before.
        # Once: the reconcile after the commit takes the lock again.
        take = vehicle_lock.sqlite_begin_immediate

        async def grant_then_lock(db: AsyncSession, contract: str) -> None:
            monkeypatch.setattr(vehicle_lock, "sqlite_begin_immediate", take)
            await grant()
            await take(db, contract)

        monkeypatch.setattr(vehicle_lock, "sqlite_begin_immediate", grant_then_lock)

    async with party_sessions(test_sessionmaker):
        response = await _upload(client, g.x, g.vin, "vehicle_json", _moving(can))

    assert response.status_code == 200, response.text
    assert (response.json()["errors"], response.json()["warnings"]) == ([], [_unmatched(can)])
    assert await _job_supplies(test_sessionmaker, can) == [can.id]


@pytest.mark.parametrize("held", ["own_share", "other_share", "other_owner"])
async def test_lock_rereads_held_rows_on_every_vehicle(
    garage: Garage,
    lock_users: LockUsers,
    test_engine: AsyncEngine,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    held: str,
) -> None:
    # The JSON import locks the vehicles its usages move to along with its own,
    # then judges each again. A caller that kept one of those vehicles or the
    # actor's share of it gets it back unchanged from a plain select. A holder
    # changes it and commits while the helper waits, so only a refresh after
    # the lock sees it.
    g = garage
    vin_b = await _seed_vehicle(test_sessionmaker, g.x, "LOCKOTHR")
    sharee = await lock_users.make()
    async with test_sessionmaker() as s:
        s.add_all(
            VehicleShare(vehicle_vin=v, user_id=sharee.id, permission="write", shared_by=g.x.id)
            for v in (g.vin, vin_b)
        )
        await s.commit()
    changed_vin = g.vin if held == "own_share" else vin_b
    lock = vehicle_lock.lock_vehicle_for_write
    lock_all = vehicle_lock.lock_vehicles_for_write
    waiting = asyncio.Event()

    async def mark_then_lock(db: AsyncSession, vins: list[str]) -> None:
        waiting.set()
        await lock_all(db, vins)

    # The holder takes the single lock, so only the helper's call marks.
    monkeypatch.setattr(vehicle_lock, "lock_vehicles_for_write", mark_then_lock)
    mine = VehicleShare.vehicle_vin == changed_vin, VehicleShare.user_id == sharee.id

    async with test_sessionmaker() as holder, test_sessionmaker() as s:
        actor = await s.get(User, (g.x if held == "other_owner" else sharee).id)
        assert actor is not None
        vehicle = await auth_service.get_vehicle_or_403(g.vin, actor, s, require_write=True)
        other = await auth_service.get_vehicle_or_403(vin_b, actor, s, require_write=True)
        share: VehicleShare | None = None
        if held == "other_owner":
            change = update(Vehicle).where(Vehicle.vin == vin_b).values(user_id=g.z.id)
        else:
            share = (await s.execute(select(VehicleShare).where(*mine))).scalar_one()
            assert share.permission == "write"
            change = update(VehicleShare).where(*mine).values(permission="read")
        await lock(holder, changed_vin)
        await holder.execute(change)

        locked = asyncio.create_task(
            vehicle_lock.lock_vehicle_after_users(s, vehicle, actor, [], other_vins=[vin_b])
        )
        try:
            await asyncio.wait_for(waiting.wait(), 5)
            if test_engine.dialect.name == "postgresql":
                await until_lock_waiters(test_sessionmaker, 1)
        finally:
            await holder.commit()
            await _settle(locked)
        await locked
        with pytest.raises(HTTPException) as refused:
            await auth_service.get_vehicle_or_403(changed_vin, actor, s, require_write=True)
        if share is None:
            assert other.user_id == g.z.id
        else:
            assert share.permission == "read"

    expected = NOT_YOURS if held == "other_owner" else WRITE_NEEDED
    assert (refused.value.status_code, refused.value.detail) == (403, expected["detail"])


@pytest.mark.parametrize("kind", ["fuel_csv", "vehicle_json"])
async def test_a_bad_driver_cell_fails_only_its_row(
    client: AsyncClient,
    garage: Garage,
    test_engine: AsyncEngine,
    test_sessionmaker: Sessions,
    kind: ImportKind,
) -> None:
    """Guard (passes on main by design): the driver ids an import shares come
    straight from the file, so a cell nobody can read, or an id no user can
    have, fails its own row as it does on main, never the whole upload."""
    g = garage
    huge = 2**40
    if kind == "fuel_csv":
        content = (
            f"{_FUEL_CSV_HEADER}\n"
            "2032-03-01,5000,40,True,abc,someone\n"
            f"2032-03-02,5100,40,True,{huge},someone\n"
            "2032-03-03,5200,40,True,,\n"
        )
    else:
        fuel = [
            {"date": "2032-03-01", "odometer_km": 5000, "liters": 40, "driver_user_id": "abc"},
            "not a fill-up",
            {"date": "2032-03-02", "odometer_km": 5100, "liters": 40, "driver_user_id": huge},
            {"date": "2032-03-03", "odometer_km": 5200, "liters": 40},
        ]
        content = json.dumps({**V9, "fuel_records": fuel})

    async with party_sessions(test_sessionmaker):
        response = await _upload(client, g.x, g.vin, kind, content)

    assert response.status_code == 200, response.text
    data = response.json()
    # PostgreSQL can't bind the huge id when the row looks its driver up, so
    # that row fails; SQLite finds nobody and keeps it without one. As on main.
    on_pg = test_engine.dialect.name == "postgresql"
    if kind == "fuel_csv":
        unreadable = "Row 2: Invalid fuel record data"
        huge_row = "Row 3: driver not on this instance, kept as text"
        assert (data["errors"], data["warnings"]) == (
            ([unreadable, "Row 3: Invalid fuel record data"], [])
            if on_pg
            else ([unreadable], [huge_row])
        )
    else:
        unreadable = "Fuel record 0: driver_user_id is not a whole number"
        not_an_object = "Fuel record 1: could not be imported"
        huge_row = "Fuel record 2: driver not on this instance, kept as text"
        assert (data["errors"], data["warnings"]) == (
            ([unreadable, not_an_object, "Fuel record 2: could not be imported"], [])
            if on_pg
            else ([unreadable, not_an_object], [huge_row])
        )
    async with test_sessionmaker() as s:
        stored = await s.scalars(
            select(FuelRecord.odometer_km)
            .where(FuelRecord.vin == g.vin, FuelRecord.driver_user_id.is_(None))
            .order_by(FuelRecord.odometer_km)
        )
        expected = [Decimal("5200.00")] if on_pg else [Decimal("5100.00"), Decimal("5200.00")]
        assert list(stored) == expected
