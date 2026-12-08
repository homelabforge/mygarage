"""Fuel records keep attachments, and uploads are serialised with the deletes.

An upload checks its parent record under the vehicle write lock, so a delete
that commits first wins and the upload is a 404 with nothing stored. A
failure after the file is written takes the file back off the disk.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

import app.routes.attachments as attachments_route
import app.services.vehicle_lock as vehicle_lock_module
import app.services.vehicle_service as vehicle_service_module
from app.models.attachment import Attachment
from app.models.fuel import FuelRecord
from app.models.service_visit import ServiceVisit
from app.models.user import User
from app.models.vehicle import Vehicle
from app.services import file_upload_service

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# A fixed past day keeps these rows out of every "today" guard.
_DAY = date(2024, 3, 1)
_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


def _jpeg(name: str = "receipt.jpg") -> dict[str, tuple[str, BytesIO, str]]:
    return {"file": (name, BytesIO(_JPEG), "image/jpeg")}


def _url(vin: str, record_id: int) -> str:
    return f"/api/vehicles/{vin}/fuel/{record_id}/attachments"


def _stored(record_type: str, record_id: int) -> set[Path]:
    """Files under the record's upload directory right now."""
    folder = file_upload_service.ATTACHMENT_UPLOAD_CONFIG.base_dir / record_type / str(record_id)
    return set(folder.glob("*")) if folder.exists() else set()


async def _fuel(db: AsyncSession, vin: str) -> int:
    record = FuelRecord(vin=vin, date=_DAY)
    db.add(record)
    await db.commit()
    return record.id


async def _visit(db: AsyncSession, vin: str) -> int:
    visit = ServiceVisit(vin=vin, date=_DAY, service_category="Maintenance")
    db.add(visit)
    await db.commit()
    return visit.id


async def _rows(db: AsyncSession, record_type: str, record_id: int) -> int:
    await db.rollback()
    return (
        await db.execute(
            select(func.count())
            .select_from(Attachment)
            .where(Attachment.record_type == record_type, Attachment.record_id == record_id)
        )
    ).scalar_one()


@pytest_asyncio.fixture
async def made(db_session: AsyncSession) -> AsyncIterator[list[tuple[str, int]]]:
    """(record_type, record_id) pairs a test attaches to; their rows and files go after."""
    owners: list[tuple[str, int]] = []
    yield owners
    await db_session.rollback()
    for record_type, record_id in owners:
        rows = (
            await db_session.scalars(
                select(Attachment).where(
                    Attachment.record_type == record_type, Attachment.record_id == record_id
                )
            )
        ).all()
        for row in rows:
            Path(row.file_path).unlink(missing_ok=True)
        await db_session.execute(delete(Attachment).where(Attachment.id.in_([r.id for r in rows])))
    await db_session.commit()


def _failing_commit(*_args: Any, **_kwargs: Any) -> Any:
    raise OperationalError("COMMIT", {}, Exception("disk I/O error"))


async def test_upload_and_list_fuel_attachment(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session, made
):
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))

    r = await client.post(_url(vin, record_id), headers=auth_headers, files=_jpeg())

    assert r.status_code == 201, r.text
    uploaded = r.json()
    assert (uploaded["record_type"], uploaded["record_id"]) == ("fuel", record_id)
    listed = await client.get(_url(vin, record_id), headers=auth_headers)
    assert listed.status_code == 200, listed.text
    assert [a["id"] for a in listed.json()["attachments"]] == [uploaded["id"]]
    view = await client.get(f"/api/attachments/{uploaded['id']}/view", headers=auth_headers)
    assert view.status_code == 200, view.text
    assert view.content == _JPEG


async def test_fuel_attachment_wrong_vin_is_404(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_vehicle, db_session, made
):
    """A record of vehicle A addressed under vehicle B, both the caller's."""
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    other = test_vehicle["vin"]

    posted = await client.post(_url(other, record_id), headers=auth_headers, files=_jpeg())
    listed = await client.get(_url(other, record_id), headers=auth_headers)

    assert (posted.status_code, listed.status_code) == (404, 404)
    assert await _rows(db_session, "fuel", record_id) == 0
    # Control: under its own vehicle the same record answers.
    control = await client.get(_url(vin, record_id), headers=auth_headers)
    assert control.status_code == 200, control.text


async def test_fuel_attachment_unauthorized_vehicle_hides_records(
    client: AsyncClient, auth_headers, non_admin_headers, own_vehicle: Vehicle, db_session, made
):
    """Someone without the vehicle gets one answer whether or not the record exists."""
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    missing = record_id + 1_000_000

    real = await client.post(_url(vin, record_id), headers=non_admin_headers, files=_jpeg())
    ghost = await client.post(_url(vin, missing), headers=non_admin_headers, files=_jpeg())
    real_list = await client.get(_url(vin, record_id), headers=non_admin_headers)
    ghost_list = await client.get(_url(vin, missing), headers=non_admin_headers)

    assert real.status_code in (403, 404)
    assert (real.status_code, real_list.status_code, ghost_list.status_code) == (
        ghost.status_code,
        ghost.status_code,
        ghost.status_code,
    )
    assert await _rows(db_session, "fuel", record_id) == 0
    # Control: the record is there for its owner.
    control = await client.get(_url(vin, record_id), headers=auth_headers)
    assert control.status_code == 200, control.text


async def test_fuel_attachment_needs_write(
    client: AsyncClient,
    owned_vehicle: Vehicle,
    reader_headers,
    writer_headers,
    owner_headers,
    db_session,
    made,
):
    record_id = await _fuel(db_session, owned_vehicle.vin)
    made.append(("fuel", record_id))
    url = _url(owned_vehicle.vin, record_id)
    try:
        assert (await client.post(url, headers=reader_headers, files=_jpeg())).status_code == 403
        assert (await client.get(url, headers=reader_headers)).status_code == 200
        assert (await client.post(url, headers=writer_headers, files=_jpeg())).status_code == 201
        assert (await client.post(url, headers=owner_headers, files=_jpeg())).status_code == 201
    finally:
        await db_session.rollback()
        await db_session.execute(delete(FuelRecord).where(FuelRecord.id == record_id))
        await db_session.commit()


async def test_fuel_attachment_db_failure_leaves_no_file(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session, made, monkeypatch
):
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    before = _stored("fuel", record_id)
    monkeypatch.setattr(db_session, "commit", _failing_commit)

    r = await client.post(_url(vin, record_id), headers=auth_headers, files=_jpeg())

    monkeypatch.undo()
    assert r.status_code == 503, r.text
    assert await _rows(db_session, "fuel", record_id) == 0
    assert _stored("fuel", record_id) == before


async def test_fuel_attachment_reread_failure_leaves_no_row_and_no_file(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session, made, monkeypatch
):
    """The row is read back before its commit, so a failed read takes both away.

    Read back after the commit, a failure left a committed row whose file was gone.
    """
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    before = _stored("fuel", record_id)

    async def failing_refresh(*_args: Any, **_kwargs: Any) -> None:
        raise OperationalError("SELECT attachments", {}, Exception("disk I/O error"))

    monkeypatch.setattr(db_session, "refresh", failing_refresh)

    r = await client.post(_url(vin, record_id), headers=auth_headers, files=_jpeg())

    monkeypatch.undo()
    assert r.status_code == 503, r.text
    assert await _rows(db_session, "fuel", record_id) == 0
    assert _stored("fuel", record_id) == before


async def test_fuel_attachment_recheck_sees_a_delete_that_won_the_lock(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    db_session,
    test_sessionmaker,
    made,
    monkeypatch,
):
    """The record goes, from another session, just as the upload takes the lock."""
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    before = _stored("fuel", record_id)
    lock = attachments_route.lock_vehicle_for_write

    async def deleted_first(db: AsyncSession, at_vin: str) -> None:
        async with test_sessionmaker() as other:
            await other.execute(delete(FuelRecord).where(FuelRecord.id == record_id))
            await other.commit()
        await lock(db, at_vin)

    monkeypatch.setattr(attachments_route, "lock_vehicle_for_write", deleted_first)

    r = await client.post(_url(vin, record_id), headers=auth_headers, files=_jpeg())

    assert r.status_code == 404, r.text
    assert await _rows(db_session, "fuel", record_id) == 0
    assert _stored("fuel", record_id) == before


def _order_spy(monkeypatch, test_engine, module: Any, table: str) -> tuple[list[str], Any]:
    """Record the upload lock and every SELECT from `table`, in order."""
    order: list[str] = []
    lock = module.lock_vehicle_for_write

    async def recording(db: AsyncSession, vin: str) -> None:
        order.append("lock")
        await lock(db, vin)

    def statements(_conn, _cursor, statement, *_args) -> None:
        if statement.lstrip().upper().startswith("SELECT") and f"FROM {table}" in statement:
            order.append(f"select {table}")

    monkeypatch.setattr(module, "lock_vehicle_for_write", recording)
    event.listen(test_engine.sync_engine, "before_cursor_execute", statements)
    return order, statements


async def test_fuel_attachment_locks_before_reading_the_record(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    db_session,
    test_engine,
    made,
    monkeypatch,
):
    vin = own_vehicle.vin
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    order, listener = _order_spy(monkeypatch, test_engine, attachments_route, "fuel_records")
    try:
        r = await client.post(_url(vin, record_id), headers=auth_headers, files=_jpeg())
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", listener)

    assert r.status_code == 201, r.text
    assert order.count("lock") == 1
    assert order.index("lock") < order.index("select fuel_records")


async def test_service_attachment_recheck_sees_a_delete_that_won_the_lock(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    db_session,
    test_sessionmaker,
    made,
    monkeypatch,
):
    visit_id = await _visit(db_session, own_vehicle.vin)
    made.append(("service_visit", visit_id))
    before = _stored("service_visit", visit_id)
    lock = attachments_route.lock_vehicle_for_write

    async def deleted_first(db: AsyncSession, at_vin: str) -> None:
        async with test_sessionmaker() as other:
            await other.execute(delete(ServiceVisit).where(ServiceVisit.id == visit_id))
            await other.commit()
        await lock(db, at_vin)

    monkeypatch.setattr(attachments_route, "lock_vehicle_for_write", deleted_first)

    r = await client.post(
        f"/api/service-visits/{visit_id}/attachments", headers=auth_headers, files=_jpeg()
    )

    assert r.status_code == 404, r.text
    assert await _rows(db_session, "service_visit", visit_id) == 0
    assert _stored("service_visit", visit_id) == before


async def test_service_attachment_locks_before_reselecting(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    db_session,
    test_engine,
    made,
    monkeypatch,
):
    visit_id = await _visit(db_session, own_vehicle.vin)
    made.append(("service_visit", visit_id))
    order, listener = _order_spy(monkeypatch, test_engine, attachments_route, "service_visits")
    try:
        r = await client.post(
            f"/api/service-visits/{visit_id}/attachments", headers=auth_headers, files=_jpeg()
        )
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", listener)

    assert r.status_code == 201, r.text
    assert order.count("lock") == 1
    # The first read only learns the vin; the one that counts comes after the lock.
    assert "select service_visits" in order[order.index("lock") :]


async def test_service_attachment_db_failure_leaves_no_file(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session, made, monkeypatch
):
    visit_id = await _visit(db_session, own_vehicle.vin)
    made.append(("service_visit", visit_id))
    before = _stored("service_visit", visit_id)
    monkeypatch.setattr(db_session, "commit", _failing_commit)

    r = await client.post(
        f"/api/service-visits/{visit_id}/attachments", headers=auth_headers, files=_jpeg()
    )

    monkeypatch.undo()
    assert r.status_code == 503, r.text
    assert await _rows(db_session, "service_visit", visit_id) == 0
    assert _stored("service_visit", visit_id) == before


async def test_vehicle_delete_takes_the_lock_before_purging(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, monkeypatch
):
    order: list[str] = []
    lock = vehicle_lock_module.lock_vehicle_for_write
    purge = vehicle_service_module.purge_vehicle_attachments

    async def recording_lock(db: AsyncSession, vin: str) -> None:
        order.append("lock")
        await lock(db, vin)

    async def recording_purge(db: AsyncSession, vins: Any) -> list[str]:
        order.append("purge")
        return await purge(db, vins)

    monkeypatch.setattr(vehicle_service_module, "lock_vehicle_for_write", recording_lock)
    monkeypatch.setattr(vehicle_service_module, "purge_vehicle_attachments", recording_purge)

    r = await client.delete(f"/api/vehicles/{own_vehicle.vin}", headers=auth_headers)

    assert r.status_code == 204, r.text
    assert order == ["lock", "purge"]


async def _leaver(
    db: AsyncSession, made_users: list[str], *, with_vehicle: bool
) -> tuple[int, str]:
    """A plain user to delete, optionally owning one vehicle."""
    import uuid

    leaver = User(
        username="fa_leaver_" + uuid.uuid4().hex[:6],
        email=f"fa-leaver-{uuid.uuid4().hex[:6]}@example.com",
        hashed_password="x",
        is_active=True,
        is_admin=False,
    )
    db.add(leaver)
    made_users.append(leaver.username)
    await db.flush()
    vin = "FAL" + uuid.uuid4().hex[:14].upper()
    if with_vehicle:
        db.add(Vehicle(vin=vin, user_id=leaver.id, nickname="Leaver", vehicle_type="Car"))
    await db.commit()
    return leaver.id, vin


async def test_account_delete_takes_the_lock_before_its_first_write(
    client: AsyncClient, auth_headers, db_session, made_users, test_engine, monkeypatch
):
    leaver_id, vin = await _leaver(db_session, made_users, with_vehicle=True)
    order: list[str] = []
    lock = vehicle_lock_module.lock_vehicles_for_write

    async def recording(db: AsyncSession, vins: Any) -> None:
        order.append(f"lock {sorted(vins)}")
        await lock(db, vins)

    def statements(_conn, _cursor, statement, *_args) -> None:
        if statement.lstrip().upper().startswith("DELETE"):
            order.append("delete")

    monkeypatch.setattr(vehicle_lock_module, "lock_vehicles_for_write", recording)
    event.listen(test_engine.sync_engine, "before_cursor_execute", statements)
    try:
        r = await client.delete(f"/api/auth/users/{leaver_id}", headers=auth_headers)
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", statements)

    assert r.status_code == 204, r.text
    assert order[0] == f"lock {[vin]}"
    assert "delete" in order[1:]


async def test_account_delete_spares_a_vehicle_transferred_before_its_lock(
    client: AsyncClient,
    auth_headers,
    db_session,
    test_sessionmaker,
    made,
    made_users,
    monkeypatch,
):
    """A transfer commits after the delete reads the vehicles, before it locks them.

    The vehicle has a new owner, so it stays, and so do its receipts.
    """
    leaver_id, vin = await _leaver(db_session, made_users, with_vehicle=True)
    keeper_id, _ = await _leaver(db_session, made_users, with_vehicle=False)
    record_id = await _fuel(db_session, vin)
    made.append(("fuel", record_id))
    folder = file_upload_service.ATTACHMENT_UPLOAD_CONFIG.base_dir / "fuel" / str(record_id)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "kept.jpg"
    receipt.write_bytes(_JPEG)
    db_session.add(
        Attachment(
            record_type="fuel",
            record_id=record_id,
            file_path=str(receipt),
            file_type="image/jpeg",
            file_size=len(_JPEG),
        )
    )
    await db_session.commit()
    lock = vehicle_lock_module.lock_vehicles_for_write

    async def transferred_first(db: AsyncSession, vins: Any) -> None:
        async with test_sessionmaker() as other:
            await other.execute(update(Vehicle).where(Vehicle.vin == vin).values(user_id=keeper_id))
            await other.commit()
        await lock(db, vins)

    monkeypatch.setattr(vehicle_lock_module, "lock_vehicles_for_write", transferred_first)

    r = await client.delete(f"/api/auth/users/{leaver_id}", headers=auth_headers)

    assert r.status_code == 204, r.text
    await db_session.rollback()
    kept = await db_session.get(Vehicle, vin)
    assert kept is not None
    assert kept.user_id == keeper_id
    assert await _rows(db_session, "fuel", record_id) == 1
    assert receipt.exists()


async def test_account_delete_takes_a_vehicle_transferred_in_before_its_lock(
    client: AsyncClient,
    auth_headers,
    db_session,
    test_engine,
    test_sessionmaker,
    made,
    made_users,
    monkeypatch,
):
    """A vehicle that arrives between the read and the lock goes with the account, receipts too."""
    if test_engine.dialect.name == "postgresql":
        pytest.skip("The user row lock holds a transfer in back there; the next test covers it")
    leaver_id, _ = await _leaver(db_session, made_users, with_vehicle=True)
    giver_id, given_vin = await _leaver(db_session, made_users, with_vehicle=True)
    record_id = await _fuel(db_session, given_vin)
    made.append(("fuel", record_id))
    folder = file_upload_service.ATTACHMENT_UPLOAD_CONFIG.base_dir / "fuel" / str(record_id)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "given.jpg"
    receipt.write_bytes(_JPEG)
    db_session.add(
        Attachment(
            record_type="fuel",
            record_id=record_id,
            file_path=str(receipt),
            file_type="image/jpeg",
            file_size=len(_JPEG),
        )
    )
    await db_session.commit()
    lock = vehicle_lock_module.lock_vehicles_for_write
    calls: list[list[str]] = []

    async def given_first(db: AsyncSession, vins: Any) -> None:
        calls.append(sorted(vins))
        if len(calls) == 1:
            async with test_sessionmaker() as other:
                await other.execute(
                    update(Vehicle).where(Vehicle.vin == given_vin).values(user_id=leaver_id)
                )
                await other.commit()
        await lock(db, vins)

    monkeypatch.setattr(vehicle_lock_module, "lock_vehicles_for_write", given_first)

    r = await client.delete(f"/api/auth/users/{leaver_id}", headers=auth_headers)

    assert r.status_code == 204, r.text
    await db_session.rollback()
    assert await db_session.get(Vehicle, given_vin) is None
    assert await _rows(db_session, "fuel", record_id) == 0
    assert not receipt.exists()
    assert giver_id is not None


async def test_on_postgresql_a_transfer_in_waits_for_the_account_delete(
    client: AsyncClient,
    auth_headers,
    db_session,
    test_engine,
    test_sessionmaker,
    made,
    made_users,
    monkeypatch,
):
    """The user row is locked before the vehicles are read, so nothing can move in after.

    The transfer's FK check waits on that lock. Here it gives up, and the giver keeps it all.
    """
    if test_engine.dialect.name != "postgresql":
        pytest.skip("SQLite has no row locks; the test above covers it")
    leaver_id, _ = await _leaver(db_session, made_users, with_vehicle=True)
    giver_id, given_vin = await _leaver(db_session, made_users, with_vehicle=True)
    record_id = await _fuel(db_session, given_vin)
    made.append(("fuel", record_id))
    folder = file_upload_service.ATTACHMENT_UPLOAD_CONFIG.base_dir / "fuel" / str(record_id)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "held.jpg"
    receipt.write_bytes(_JPEG)
    db_session.add(
        Attachment(
            record_type="fuel",
            record_id=record_id,
            file_path=str(receipt),
            file_type="image/jpeg",
            file_size=len(_JPEG),
        )
    )
    await db_session.commit()
    lock = vehicle_lock_module.lock_vehicles_for_write
    blocked: list[bool] = []

    async def given_first(db: AsyncSession, vins: Any) -> None:
        async with test_sessionmaker() as other:
            await other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            try:
                await other.execute(
                    update(Vehicle).where(Vehicle.vin == given_vin).values(user_id=leaver_id)
                )
            except DBAPIError:
                blocked.append(True)
            await other.rollback()
        await lock(db, vins)

    monkeypatch.setattr(vehicle_lock_module, "lock_vehicles_for_write", given_first)

    r = await client.delete(f"/api/auth/users/{leaver_id}", headers=auth_headers)

    assert blocked == [True]
    assert r.status_code == 204, r.text
    await db_session.rollback()
    held = await db_session.get(Vehicle, given_vin)
    assert held is not None
    assert held.user_id == giver_id
    assert await _rows(db_session, "fuel", record_id) == 1
    assert receipt.exists()


async def test_deleting_a_user_with_no_vehicles(
    client: AsyncClient, auth_headers, db_session, made_users
):
    """Guard: the lock has nothing to take. On PostgreSQL this runs the empty-list path."""
    leaver_id, _ = await _leaver(db_session, made_users, with_vehicle=False)

    r = await client.delete(f"/api/auth/users/{leaver_id}", headers=auth_headers)

    assert r.status_code == 204, r.text
    await db_session.rollback()
    assert await db_session.get(User, leaver_id) is None


async def test_fuel_list_carries_attachment_count(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session, made
):
    vin = own_vehicle.vin
    kept, bare = await _fuel(db_session, vin), await _fuel(db_session, vin)
    made.append(("fuel", kept))
    for name in ("a.jpg", "b.jpg"):
        r = await client.post(_url(vin, kept), headers=auth_headers, files=_jpeg(name))
        assert r.status_code == 201, r.text

    listed = await client.get(f"/api/vehicles/{vin}/fuel", headers=auth_headers)
    single = await client.get(f"/api/vehicles/{vin}/fuel/{kept}", headers=auth_headers)

    assert listed.status_code == 200, listed.text
    counts = {r["id"]: r["attachment_count"] for r in listed.json()["records"]}
    assert counts == {kept: 2, bare: 0}
    assert single.json()["attachment_count"] == 2


async def test_parse_receipt_reports_attachable(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, monkeypatch
):
    """True only for a file the attachment upload would take."""
    import app.routes.fuel as fuel_route

    async def draft(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"draft": {}, "source": "llm"}

    monkeypatch.setattr(fuel_route, "parse_receipt_draft", draft)
    url = f"/api/vehicles/{own_vehicle.vin}/fuel/parse-receipt"

    png = await client.post(
        url, headers=auth_headers, files={"file": ("r.png", BytesIO(_PNG), "image/png")}
    )
    webp = await client.post(
        url, headers=auth_headers, files={"file": ("r.webp", BytesIO(_PNG), "image/webp")}
    )
    text = await client.post(url, headers=auth_headers, data={"text": "Shell 40 L"})

    assert [r.status_code for r in (png, webp, text)] == [200, 200, 200]
    assert [r.json()["attachable"] for r in (png, webp, text)] == [True, False, False]
