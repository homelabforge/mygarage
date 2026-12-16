"""Tire CSV export and import: one row per tire, and every import goes into storage."""

import csv
import io
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.units import METRIC_PRESET
from app.models.reminder import Reminder
from app.models.tire import Tire, TireSet
from app.models.user import User
from app.models.vehicle_share import VehicleShare
from app.routes.import_data import csv_routes
from tests._users import TEST_PASSWORD_HASH
from tests.auth_helpers import session_headers

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

HEADER = (
    "units_version,unit_system,Brand,Model,Size,DOT,Set,Status,Position,Storage Location,"
    "Tread Depth (mm),Min Tread (mm),Pressure (kpa),Retired On,Notes"
)
# Four of the same tire, as a seasonal set exports.
SAME_ROW = "8,metric,Nokian,Hakka 10,225/45R17,2324,,stored,,,7.00,2.00,240.00,,"


async def _headers_for(db_session: AsyncSession, user: User) -> dict[str, str]:
    return await session_headers(db_session, user)


@pytest_asyncio.fixture
async def in32_bar_user(db_session: AsyncSession) -> AsyncIterator[User]:
    """A custom account reading tread in 32nds and pressure in bar, the rest metric."""
    units = METRIC_PRESET.model_copy(update={"tread": "in32", "pressure": "bar"})
    username = f"tirecsv_{uuid.uuid4().hex[:8]}"
    user = User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=False,
        unit_preference="custom",
        show_both_units=False,
        unit_distance=units.distance,
        unit_speed=units.speed,
        unit_length=units.length,
        unit_volume=units.volume,
        unit_consumption=units.consumption,
        unit_pressure=units.pressure,
        unit_temperature=units.temperature,
        unit_mass=units.mass,
        unit_torque=units.torque,
        unit_tread=units.tread,
        secondary_gallon=units.secondary_gallon,
    )
    db_session.add(user)
    await db_session.commit()
    user_id = user.id
    yield user
    await db_session.rollback()
    await db_session.execute(delete(VehicleShare).where(VehicleShare.user_id == user_id))
    await db_session.execute(delete(User).where(User.id == user_id))
    await db_session.commit()


async def _share(
    db: AsyncSession, vin: str, user_id: int, owner_id: Any, permission: str = "write"
) -> None:
    db.add(
        VehicleShare(vehicle_vin=vin, user_id=user_id, permission=permission, shared_by=owner_id)
    )
    await db.commit()


async def _export(
    client: AsyncClient, headers: dict[str, str], vin: str, units: str | None = None
) -> str:
    query = f"?units={units}" if units else ""
    response = await client.get(f"/api/export/vehicles/{vin}/tires/csv{query}", headers=headers)
    assert response.status_code == 200, response.text
    return response.text


def _rows(body: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(body)))


async def _import(
    client: AsyncClient, headers: dict[str, str], vin: str, body: str, *, skip: bool = True
) -> Response:
    return await client.post(
        f"/api/import/vehicles/{vin}/tires/csv",
        headers=headers,
        files={"file": ("tires.csv", io.BytesIO(body.encode()), "text/csv")},
        data={"skip_duplicates": "true" if skip else "false"},
    )


async def _tires(db: AsyncSession, vin: str) -> list[Tire]:
    result = await db.execute(
        select(Tire)
        .where(Tire.vin == vin)
        .options(selectinload(Tire.tire_set))
        .order_by(Tire.id)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


async def _sets(db: AsyncSession, vin: str) -> list[TireSet]:
    result = await db.execute(select(TireSet).where(TireSet.vin == vin).order_by(TireSet.id))
    return list(result.scalars().all())


def _portable(tire: Tire) -> tuple[Any, ...]:
    """Everything the CSV carries for one tire, as stored."""
    return (
        tire.brand,
        tire.model_name,
        tire.size,
        tire.dot_code,
        tire.tire_set.name if tire.tire_set is not None else None,
        tire.storage_location,
        tire.tread_depth_mm,
        tire.min_tread_mm,
        tire.pressure_kpa,
        tire.retired_on,
        tire.notes,
    )


def _expected(tire: Tire) -> tuple[Any, ...]:
    """What an import of `tire`'s row stores: a missing threshold comes back the usual 2.00."""
    fields = list(_portable(tire))
    if fields[7] is None:
        fields[7] = Decimal("2.00")
    return tuple(fields)


async def _seed_garage(db: AsyncSession, vin: str) -> None:
    """A winter pair (one fitted), a summer tire, a retired one with no threshold."""
    winter = TireSet(vin=vin, name="Winter")
    summer = TireSet(vin=vin, name="Summer")
    db.add_all([winter, summer])
    await db.flush()
    db.add_all(
        [
            Tire(
                vin=vin,
                position="FL",
                brand="Nokian",
                model_name="Hakka 10",
                size="225/45R17",
                dot_code="2324",
                set_id=winter.id,
                tread_depth_mm=Decimal("7.50"),
                pressure_kpa=Decimal("240.00"),
                min_tread_mm=Decimal("3.00"),
                notes="quiet",
            ),
            # A genuine 0 on both figures stays 0.
            Tire(
                vin=vin,
                brand="Nokian",
                model_name="Hakka 10",
                size="225/45R17",
                dot_code="2424",
                set_id=winter.id,
                storage_location="Shed",
                tread_depth_mm=Decimal("0.00"),
                pressure_kpa=Decimal("0.00"),
                min_tread_mm=Decimal("2.00"),
            ),
            Tire(
                vin=vin,
                brand="Michelin",
                size="225/45R17",
                set_id=summer.id,
                tread_depth_mm=Decimal("6.10"),
                min_tread_mm=Decimal("1.60"),
                storage_location="Attic",
            ),
            Tire(
                vin=vin,
                brand="Firestone",
                retired_on=date(2026, 5, 1),
                tread_depth_mm=Decimal("1.40"),
                min_tread_mm=None,
                notes="worn out",
            ),
        ]
    )
    await db.commit()
    # min_tread None took the column's 2.0 on insert; the retired tire has no threshold.
    retired = (
        await db.execute(select(Tire).where(Tire.vin == vin, Tire.brand == "Firestone"))
    ).scalar_one()
    retired.min_tread_mm = None
    await db.commit()


class TestExport:
    async def test_one_row_per_tire_with_status_and_position(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        await _seed_garage(db_session, vin)

        rows = _rows(await _export(client, auth_headers, vin, "metric"))

        assert [(r["Brand"], r["Status"], r["Position"], r["Set"]) for r in rows] == [
            ("Nokian", "mounted", "FL", "Winter"),
            ("Nokian", "stored", "", "Winter"),
            ("Michelin", "stored", "", "Summer"),
            ("Firestone", "retired", "", ""),
        ]
        assert rows[1]["Tread Depth (mm)"] == "0.00"
        assert rows[1]["Pressure (kpa)"] == "0.00"
        assert rows[3]["Min Tread (mm)"] == ""
        assert rows[3]["Retired On"] == "2026-05-01"

    async def test_an_imperial_export_spells_its_units(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        await _seed_garage(db_session, vin)

        rows = _rows(await _export(client, auth_headers, vin, "imperial"))

        assert rows[0]["unit_system"] == "imperial"
        assert rows[0]["Tread Depth (in32)"] == "9.4488"
        assert rows[0]["Min Tread (in32)"] == "3.7795"
        assert rows[0]["Pressure (psi)"] == "34.8091"

    async def test_a_read_share_can_export(
        self,
        client: AsyncClient,
        reader_user,
        reader_headers,
        test_user,
        db_session: AsyncSession,
        new_vehicle,
    ):
        vin = await new_vehicle()
        await _seed_garage(db_session, vin)
        await _share(db_session, vin, reader_user.id, test_user["id"], "read")

        assert len(_rows(await _export(client, reader_headers, vin, "metric"))) == 4

    async def test_a_stranger_cannot_export(
        self, client: AsyncClient, non_admin_headers, new_vehicle
    ):
        vin = await new_vehicle()
        response = await client.get(
            f"/api/export/vehicles/{vin}/tires/csv", headers=non_admin_headers
        )
        assert response.status_code == 403


class TestRoundTrip:
    async def test_imperial_export_imports_back_field_for_field_into_storage(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        source = await new_vehicle()
        target = await new_vehicle()
        await _seed_garage(db_session, source)
        body = await _export(client, auth_headers, source, "imperial")

        response = await _import(client, auth_headers, target, body)

        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["success_count"], data["skipped_count"], data["error_count"]) == (4, 0, 0)
        # The fitted tire comes in stored, and says so.
        assert data["warnings"] == ["Row 2: was mounted, imported into storage"]
        imported = await _tires(db_session, target)
        assert [_portable(t) for t in imported] == [
            _expected(t) for t in await _tires(db_session, source)
        ]
        assert [t.position for t in imported] == [None, None, None, None]
        assert [t.retired_on for t in imported] == [None, None, None, date(2026, 5, 1)]
        # Winter named twice, made once.
        assert [s.name for s in await _sets(db_session, target)] == ["Winter", "Summer"]

    async def test_a_metric_file_imports_into_a_bar_account_unchanged(
        self,
        client: AsyncClient,
        auth_headers,
        test_user,
        in32_bar_user: User,
        db_session: AsyncSession,
        new_vehicle,
    ):
        source = await new_vehicle()
        target = await new_vehicle()
        await _seed_garage(db_session, source)
        await _share(db_session, target, in32_bar_user.id, test_user["id"])
        body = await _export(client, auth_headers, source, "metric")

        response = await _import(
            client, await _headers_for(db_session, in32_bar_user), target, body
        )

        assert response.status_code == 200, response.text
        assert [_portable(t) for t in await _tires(db_session, target)] == [
            _expected(t) for t in await _tires(db_session, source)
        ]

    async def test_a_second_import_of_the_same_file_adds_nothing(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        source = await new_vehicle()
        target = await new_vehicle()
        await _seed_garage(db_session, source)
        body = await _export(client, auth_headers, source, "metric")
        assert (await _import(client, auth_headers, target, body)).json()["success_count"] == 4

        again = (await _import(client, auth_headers, target, body)).json()

        assert (again["success_count"], again["skipped_count"]) == (0, 4)
        assert len(await _tires(db_session, target)) == 4
        assert [s.name for s in await _sets(db_session, target)] == ["Winter", "Summer"]


class TestPrecision:
    """Tread and pressure come back to the stored hundredth through 32nds, psi and bar."""

    async def _seed_fine(self, db: AsyncSession, vin: str) -> None:
        db.add_all(
            [
                Tire(
                    vin=vin,
                    brand="A",
                    tread_depth_mm=Decimal("0.27"),
                    pressure_kpa=Decimal("241.32"),
                ),
                Tire(
                    vin=vin,
                    brand="B",
                    tread_depth_mm=Decimal("0.01"),
                    pressure_kpa=Decimal("200.01"),
                ),
            ]
        )
        await db.commit()

    async def _figures(self, db: AsyncSession, vin: str) -> list[tuple[Any, ...]]:
        return [(t.tread_depth_mm, t.pressure_kpa) for t in await _tires(db, vin)]

    async def test_in32_and_psi(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        source = await new_vehicle()
        target = await new_vehicle()
        await self._seed_fine(db_session, source)
        body = await _export(client, auth_headers, source, "imperial")
        rows = _rows(body)
        assert [(r["Tread Depth (in32)"], r["Pressure (psi)"]) for r in rows] == [
            ("0.3402", "35.0005"),
            ("0.0126", "29.0090"),
        ]

        assert (await _import(client, auth_headers, target, body)).json()["success_count"] == 2

        assert await self._figures(db_session, target) == [
            (Decimal("0.27"), Decimal("241.32")),
            (Decimal("0.01"), Decimal("200.01")),
        ]

    async def test_in32_and_bar(
        self,
        client: AsyncClient,
        auth_headers,
        test_user,
        in32_bar_user: User,
        db_session: AsyncSession,
        new_vehicle,
    ):
        source = await new_vehicle()
        target = await new_vehicle()
        await self._seed_fine(db_session, source)
        await _share(db_session, source, in32_bar_user.id, test_user["id"], "read")
        # No ?units: the account's own in32 and bar.
        body = await _export(client, await _headers_for(db_session, in32_bar_user), source)
        rows = _rows(body)
        assert rows[0]["unit_system"] == "custom"
        assert [(r["Tread Depth (in32)"], r["Pressure (bar)"]) for r in rows] == [
            ("0.3402", "2.41320"),
            ("0.0126", "2.00010"),
        ]

        assert (await _import(client, auth_headers, target, body)).json()["success_count"] == 2

        assert await self._figures(db_session, target) == [
            (Decimal("0.27"), Decimal("241.32")),
            (Decimal("0.01"), Decimal("200.01")),
        ]


class TestDuplicates:
    async def test_four_rows_against_two_stored_import_two(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        for _ in range(2):
            db_session.add(
                Tire(
                    vin=vin,
                    brand="Nokian",
                    model_name="Hakka 10",
                    size="225/45R17",
                    dot_code="2324",
                )
            )
        await db_session.commit()

        data = (
            await _import(client, auth_headers, vin, "\n".join([HEADER, *[SAME_ROW] * 4]))
        ).json()

        assert (data["success_count"], data["skipped_count"]) == (2, 2)
        assert len(await _tires(db_session, vin)) == 4

    async def test_four_rows_into_an_empty_vehicle_import_four(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()

        data = (
            await _import(client, auth_headers, vin, "\n".join([HEADER, *[SAME_ROW] * 4]))
        ).json()

        assert (data["success_count"], data["skipped_count"]) == (4, 0)
        assert len(await _tires(db_session, vin)) == 4

    async def test_a_different_dot_is_a_different_tire(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        db_session.add(
            Tire(vin=vin, brand="Nokian", model_name="Hakka 10", size="225/45R17", dot_code="0119")
        )
        await db_session.commit()

        data = (await _import(client, auth_headers, vin, f"{HEADER}\n{SAME_ROW}")).json()

        assert (data["success_count"], data["skipped_count"]) == (1, 0)


class TestSets:
    async def test_a_named_set_reuses_the_oldest_of_that_name(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        first = TireSet(vin=vin, name="Winter")
        db_session.add(first)
        await db_session.flush()
        db_session.add(TireSet(vin=vin, name="Winter"))
        await db_session.commit()
        first_id = first.id
        row = SAME_ROW.replace(",2324,,", ",2324,Winter,")

        data = (await _import(client, auth_headers, vin, f"{HEADER}\n{row}")).json()

        assert data["success_count"] == 1
        assert [t.set_id for t in await _tires(db_session, vin)] == [first_id]
        assert len(await _sets(db_session, vin)) == 2

    async def test_no_set_for_a_row_that_doesnt_import(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        db_session.add(
            Tire(vin=vin, brand="Nokian", model_name="Hakka 10", size="225/45R17", dot_code="2324")
        )
        await db_session.commit()
        # A duplicate and a bad row each name a set nothing else does.
        duplicate = SAME_ROW.replace(",2324,,", ",2324,Skipped,")
        bad = "8,metric,Other,X,1,9999,Ghost,stored,,,deep,2.00,240.00,,"

        data = (
            await _import(client, auth_headers, vin, "\n".join([HEADER, duplicate, bad]))
        ).json()

        assert (data["success_count"], data["skipped_count"], data["error_count"]) == (0, 1, 1)
        assert await _sets(db_session, vin) == []


class TestBadRows:
    async def test_a_bad_tread_is_a_row_error_and_the_good_rows_import(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        body = "\n".join(
            [
                HEADER,
                SAME_ROW,
                "8,metric,Bad,Tread,1,1,,stored,,,deep,2.00,240.00,,",
                "8,metric,Too,Deep,1,2,,stored,,,31.00,2.00,240.00,,",
                SAME_ROW.replace(",2324,", ",2525,"),
            ]
        )

        response = await _import(client, auth_headers, vin, body)

        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["success_count"], data["error_count"]) == (2, 2)
        assert data["errors"] == [
            "Row 3: Tread Depth is not a number",
            "Row 4: Tread Depth (mm) must be at most 30, not 31.00",
        ]
        assert [t.dot_code for t in await _tires(db_session, vin)] == ["2324", "2525"]

    @pytest.mark.parametrize(
        ("status", "retired_on", "reason"),
        [
            ("retired", "", "Retired On is required for a retired tire"),
            ("stored", "2026-05-01", "Retired On is set but Status is stored"),
            ("gone", "", "Status must be one of mounted, stored, retired"),
            ("retired", "someday", "Retired On is not a valid date"),
        ],
    )
    async def test_status_and_retired_on_must_agree(
        self,
        status: str,
        retired_on: str,
        reason: str,
        client: AsyncClient,
        auth_headers,
        db_session: AsyncSession,
        new_vehicle,
    ):
        vin = await new_vehicle()
        row = f"8,metric,Nokian,Hakka 10,225/45R17,2324,,{status},,,7.00,2.00,240.00,{retired_on},"

        data = (await _import(client, auth_headers, vin, f"{HEADER}\n{row}")).json()

        assert data["errors"] == [f"Row 2: {reason}"]
        assert await _tires(db_session, vin) == []

    @pytest.mark.parametrize(
        ("header", "spelled"),
        [
            ("Tread Depth", "Tread Depth (mm)"),
            ("Min Tread", "Min Tread (mm)"),
            ("Pressure", "Pressure (kpa)"),
        ],
    )
    async def test_a_unit_column_with_no_unit_refuses_the_file(
        self,
        header: str,
        spelled: str,
        client: AsyncClient,
        auth_headers,
        db_session: AsyncSession,
        new_vehicle,
    ):
        vin = await new_vehicle()
        body = f"Brand,{header}\nNokian,7.00\n"

        response = await _import(client, auth_headers, vin, body)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == f"{header} needs a unit, like {spelled}."
        assert await _tires(db_session, vin) == []

    async def test_a_blank_min_tread_takes_the_default(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        row = "8,metric,Nokian,Hakka 10,225/45R17,2324,,stored,,,7.00,,240.00,,"

        data = (await _import(client, auth_headers, vin, f"{HEADER}\n{row}")).json()

        assert data["success_count"] == 1
        assert [t.min_tread_mm for t in await _tires(db_session, vin)] == [Decimal("2.00")]

    async def test_a_file_with_no_min_tread_column_takes_the_default(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        body = "Brand,Tread Depth (mm)\nNokian,7.00\n"

        data = (await _import(client, auth_headers, vin, body)).json()

        assert data["success_count"] == 1
        assert [t.min_tread_mm for t in await _tires(db_session, vin)] == [Decimal("2.00")]


async def _pending_low_tread(db: AsyncSession, tire_id: int) -> int:
    result = await db.execute(
        select(Reminder).where(
            Reminder.tire_id == tire_id,
            Reminder.source == "low_tread",
            Reminder.status == "pending",
        )
    )
    return len(result.scalars().all())


class TestLowTread:
    async def test_an_imported_tire_raises_its_reminder_like_a_hand_added_one(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        # Below the default 2.00, entered with a blank Min Tread and by hand.
        vin = await new_vehicle()
        row = "8,metric,Imported,X,1,1,,stored,,,1.50,,,,"
        assert (await _import(client, auth_headers, vin, f"{HEADER}\n{row}")).json()[
            "success_count"
        ] == 1
        created = await client.post(
            f"/api/vehicles/{vin}/tires",
            headers=auth_headers,
            json={"vin": vin, "brand": "Hand", "tread_depth_mm": "1.50"},
        )
        assert created.status_code == 201, created.text
        imported_id, hand_id = [t.id for t in await _tires(db_session, vin)]

        # In storage neither raises one.
        assert [await _pending_low_tread(db_session, i) for i in (imported_id, hand_id)] == [0, 0]

        for tire_id, corner in ((imported_id, "FL"), (hand_id, "FR")):
            mounted = await client.post(
                f"/api/vehicles/{vin}/tires/{tire_id}/mount",
                headers=auth_headers,
                json={"position": corner},
            )
            assert mounted.status_code == 200, mounted.text

        # Mounted, both do.
        assert [await _pending_low_tread(db_session, i) for i in (imported_id, hand_id)] == [1, 1]


class TestAllOrNothing:
    async def test_a_failure_after_two_rows_leaves_no_tire_and_no_set(
        self,
        client: AsyncClient,
        auth_headers,
        db_session: AsyncSession,
        new_vehicle,
        monkeypatch: pytest.MonkeyPatch,
    ):
        vin = await new_vehicle()
        real = csv_routes._tire_set_named
        calls: list[str] = []

        async def failing_third(db: AsyncSession, set_vin: str, name: str) -> TireSet:
            calls.append(name)
            if len(calls) == 3:
                raise RuntimeError("injected")
            return await real(db, set_vin, name)

        monkeypatch.setattr(csv_routes, "_tire_set_named", failing_third)
        rows = [SAME_ROW.replace(",2324,,", f",{dot},Winter,") for dot in ("0101", "0202", "0303")]

        # This client raises what the app raised; in production it's a 500.
        with pytest.raises(RuntimeError, match="injected"):
            await _import(client, auth_headers, vin, "\n".join([HEADER, *rows]))

        assert calls == ["Winter", "Winter", "Winter"]
        assert await _tires(db_session, vin) == []
        assert await _sets(db_session, vin) == []


class TestAccess:
    async def test_a_read_share_cannot_import(
        self,
        client: AsyncClient,
        reader_user,
        reader_headers,
        test_user,
        db_session: AsyncSession,
        new_vehicle,
    ):
        vin = await new_vehicle()
        await _share(db_session, vin, reader_user.id, test_user["id"], "read")

        response = await _import(client, reader_headers, vin, f"{HEADER}\n{SAME_ROW}")

        assert response.status_code == 403
        assert await _tires(db_session, vin) == []

    async def test_a_write_share_can(
        self,
        client: AsyncClient,
        writer_user,
        writer_headers,
        test_user,
        db_session: AsyncSession,
        new_vehicle,
    ):
        vin = await new_vehicle()
        await _share(db_session, vin, writer_user.id, test_user["id"], "write")

        response = await _import(client, writer_headers, vin, f"{HEADER}\n{SAME_ROW}")

        assert response.status_code == 200, response.text
        assert len(await _tires(db_session, vin)) == 1


async def _effective_layout(client: AsyncClient, headers: dict[str, str], vin: str) -> str:
    response = await client.get(f"/api/vehicles/{vin}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["effective_wheel_layout"]


class TestWheelTabs:
    async def test_tires_onto_a_boat_keep_their_tab(
        self, client: AsyncClient, auth_headers, new_vehicle: Callable[..., Any]
    ):
        # Same rule as the JSON import: an import that brings tires pins `four`.
        vin = await new_vehicle(vehicle_type="Boat")
        assert await _effective_layout(client, auth_headers, vin) == "none"

        await _import(client, auth_headers, vin, f"{HEADER}\n{SAME_ROW}")

        assert await _effective_layout(client, auth_headers, vin) == "four"


async def _post_odometer(client: AsyncClient, headers: dict[str, str], vin: str) -> None:
    response = await client.post(
        f"/api/vehicles/{vin}/odometer",
        json={"vin": vin, "date": "2026-03-01", "odometer_km": 12345, "notes": "seed"},
        headers=headers,
    )
    assert response.status_code in (200, 201), response.text


class TestNotATireFile:
    async def test_an_odometer_export_is_refused_and_changes_nothing(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """A real odometer export, picked from the wrong drawer: no blank
        tires, no set, and the boat's wheel tab stays off."""
        vin = await new_vehicle(vehicle_type="Boat")
        await _post_odometer(client, auth_headers, vin)
        exported = await client.get(
            f"/api/export/vehicles/{vin}/odometer/csv", headers=auth_headers
        )
        assert exported.status_code == 200, exported.text

        response = await _import(client, auth_headers, vin, exported.text)

        assert response.status_code == 400, response.text
        assert "isn't a tire CSV" in response.json()["detail"]
        assert await _tires(db_session, vin) == []
        assert await _sets(db_session, vin) == []
        assert await _effective_layout(client, auth_headers, vin) == "none"

    async def test_a_def_export_with_a_brand_is_refused_and_changes_nothing(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """The DEF export has a Brand column too. Brand alone used to pass the
        file check, so each DEF fill came in as a stored tire named BlueDEF."""
        vin = await new_vehicle(vehicle_type="Boat", fuel_type="diesel")
        created = await client.post(
            f"/api/vehicles/{vin}/def",
            json={"vin": vin, "date": "2031-09-11", "liters": 9.5, "brand": "BlueDEF"},
            headers=auth_headers,
        )
        assert created.status_code == 201, created.text
        exported = await client.get(f"/api/export/vehicles/{vin}/def/csv", headers=auth_headers)
        assert exported.status_code == 200, exported.text
        assert "BlueDEF" in exported.text

        response = await _import(client, auth_headers, vin, exported.text)

        assert response.status_code == 400, response.text
        assert "isn't a tire CSV" in response.json()["detail"]
        assert await _tires(db_session, vin) == []
        assert await _sets(db_session, vin) == []
        assert await _effective_layout(client, auth_headers, vin) == "none"

    async def test_a_hand_made_sheet_needs_more_than_a_brand(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()

        brand_only = await _import(client, auth_headers, vin, "Brand,Notes\nNokian,spare\n")
        with_tread = await _import(client, auth_headers, vin, "brand,tread depth (mm)\nKumho,6\n")

        assert brand_only.status_code == 400, brand_only.text
        assert with_tread.status_code == 200, with_tread.text
        assert [(t.brand, t.tread_depth_mm) for t in await _tires(db_session, vin)] == [
            ("Kumho", Decimal("6.00"))
        ]

    async def test_a_hand_made_sheet_with_size_imports(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()

        response = await _import(client, auth_headers, vin, "Brand,Size\nNokian,225/45R17\n")

        assert response.status_code == 200, response.text
        assert [(t.brand, t.size) for t in await _tires(db_session, vin)] == [
            ("Nokian", "225/45R17")
        ]

    async def test_trailing_comma_rows_are_skipped_without_a_word(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        body = "\n".join([HEADER, SAME_ROW, ",,,,,,,,,,,,,,", ",,,,", ",,,,,,,,,,,,,,,,,,,,", ""])

        data = (await _import(client, auth_headers, vin, body)).json()

        assert (data["success_count"], data["error_count"], data["total_processed"]) == (1, 0, 1)
        assert [t.dot_code for t in await _tires(db_session, vin)] == ["2324"]

    async def test_a_row_with_nothing_on_the_sidewall_still_imports(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """The file is a tire file by its header, so a row with a tread and a
        note is a tire, even with a blank sidewall."""
        vin = await new_vehicle()
        body = f"{HEADER}\n8,metric,,,,,,stored,,,7.00,,,,just a note"

        data = (await _import(client, auth_headers, vin, body)).json()

        assert (data["success_count"], data["errors"]) == (1, [])
        assert [(t.brand, t.tread_depth_mm, t.notes) for t in await _tires(db_session, vin)] == [
            (None, Decimal("7.00"), "just a note")
        ]

    async def test_a_tire_with_a_blank_sidewall_round_trips_once(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """Made through the API with only measurements and a note, exported, and
        imported twice: it comes back once, field for field."""
        source = await new_vehicle()
        target = await new_vehicle()
        created = await client.post(
            f"/api/vehicles/{source}/tires",
            json={
                "vin": source,
                "tread_depth_mm": "5.25",
                "min_tread_mm": "1.60",
                "pressure_kpa": "230.00",
                "notes": "the spare under the bed",
            },
            headers=auth_headers,
        )
        assert created.status_code == 201, created.text
        body = await _export(client, auth_headers, source, "metric")

        first = (await _import(client, auth_headers, target, body)).json()
        second = (await _import(client, auth_headers, target, body)).json()

        assert (first["success_count"], first["error_count"]) == (1, 0), first
        assert (second["success_count"], second["skipped_count"]) == (0, 1), second
        assert [_portable(t) for t in await _tires(db_session, target)] == [
            _portable(t) for t in await _tires(db_session, source)
        ]


async def test_no_other_export_carries_a_tire_only_column():
    """The tire file check leans on these columns being the tire export's alone.
    Every export's header list is read off export.py, so a new one that adds
    one of them fails here instead of letting its files into the tire import."""
    import ast
    from pathlib import Path

    from app.routes import export

    tree = ast.parse(Path(export.__file__).read_text())
    found: dict[str, list[str]] = {}
    for func in ast.walk(tree):
        if not isinstance(func, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        for node in ast.walk(func):
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "headers" for t in node.targets)
                and isinstance(node.value, ast.List)
            ):
                names = [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
                found[func.name] = [str(n) for n in names]
    assert "export_tires_csv" in found, sorted(found)
    tire_only = {
        name: [h for h in headers if csv_routes._column_name(h) in csv_routes._TIRE_ONLY_NAMES]
        for name, headers in found.items()
    }
    assert tire_only.pop("export_tires_csv")
    assert {name: hits for name, hits in tire_only.items() if hits} == {}


class TestRetiredTiresMatchRetiredRows:
    async def test_a_retired_tire_does_not_swallow_a_stored_one(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """Last season's retired tire and the new one share every sidewall
        value. The stored row is a different tire and imports; the second time
        it's the duplicate."""
        vin = await new_vehicle()
        db_session.add(
            Tire(
                vin=vin,
                brand="Nokian",
                model_name="Hakka 10",
                size="225/45R17",
                dot_code="2324",
                retired_on=date(2025, 4, 1),
            )
        )
        await db_session.commit()

        first = (await _import(client, auth_headers, vin, f"{HEADER}\n{SAME_ROW}")).json()
        again = (await _import(client, auth_headers, vin, f"{HEADER}\n{SAME_ROW}")).json()

        assert (first["success_count"], first["skipped_count"]) == (1, 0)
        assert (again["success_count"], again["skipped_count"]) == (0, 1)
        stored = [t.retired_on for t in await _tires(db_session, vin)]
        assert stored == [date(2025, 4, 1), None]

    async def test_a_retired_row_still_matches_its_retired_tire(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        retired_row = "8,metric,Nokian,Hakka 10,225/45R17,2324,,retired,,,3.00,2.00,,2025-04-01,"

        first = (await _import(client, auth_headers, vin, f"{HEADER}\n{retired_row}")).json()
        again = (await _import(client, auth_headers, vin, f"{HEADER}\n{retired_row}")).json()

        assert (first["success_count"], again["skipped_count"]) == (1, 1)
        assert len(await _tires(db_session, vin)) == 1


class TestMeasurementsThatAreNoNumber:
    async def test_nan_and_infinity_are_row_errors_and_the_good_rows_import(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        body = "\n".join(
            [
                HEADER,
                SAME_ROW,
                "8,metric,A,B,1,11,,stored,,,7.00,2.00,sNaN,,",
                "8,metric,A,B,1,12,,stored,,,Infinity,2.00,240.00,,",
                "8,metric,A,B,1,13,,stored,,,7.00,NaN,240.00,,",
                SAME_ROW.replace(",2324,", ",2525,"),
            ]
        )

        response = await _import(client, auth_headers, vin, body)

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["errors"] == [
            "Row 3: Pressure (kpa) must be a number",
            "Row 4: Tread Depth (mm) must be a number",
            "Row 5: Min Tread (mm) must be a number",
        ]
        assert [t.dot_code for t in await _tires(db_session, vin)] == ["2324", "2525"]

    async def test_a_pressure_too_big_to_convert_is_a_row_error(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        header = "Brand,Model,Size,DOT,Status,Pressure (bar)"
        body = f"{header}\nA,B,1,1,stored,1e999999\nA,B,1,2,stored,2.4"

        data = (await _import(client, auth_headers, vin, body)).json()

        assert data["errors"] == ["Row 2: Pressure (bar) is too large"]
        assert [t.pressure_kpa for t in await _tires(db_session, vin)] == [Decimal("240.00")]


class TestHeadersAsTyped:
    async def test_case_and_spacing_dont_drop_a_column(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """A hand-made sheet: lowercase names and stray spaces still land."""
        vin = await new_vehicle()
        body = " brand ,MODEL,size,dot ,tread depth  (mm), Pressure (kpa)\nNokian,Hakka,225/45R17,2324,7.5,240"

        data = (await _import(client, auth_headers, vin, body)).json()

        assert data["success_count"] == 1, data
        (tire,) = await _tires(db_session, vin)
        assert (tire.brand, tire.model_name, tire.dot_code) == ("Nokian", "Hakka", "2324")
        assert (tire.tread_depth_mm, tire.pressure_kpa) == (Decimal("7.50"), Decimal("240.00"))

    async def test_a_unitless_column_in_any_case_is_refused(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """`tread depth` with no unit is the same mistake as `Tread Depth`."""
        vin = await new_vehicle()
        body = "Brand,Model,tread depth\nNokian,Hakka,7"

        response = await _import(client, auth_headers, vin, body)

        assert response.status_code == 400, response.text
        assert "needs a unit" in response.json()["detail"]
        assert await _tires(db_session, vin) == []

    async def test_two_spellings_of_one_column_are_refused(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        vin = await new_vehicle()
        body = "Brand,brand,Model\nNokian,Other,Hakka"

        response = await _import(client, auth_headers, vin, body)

        assert response.status_code == 400, response.text
        assert await _tires(db_session, vin) == []


class TestBoundsInTheFilesTerms:
    async def test_an_in32_file_hears_about_its_own_unit(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, new_vehicle
    ):
        """30 mm is the cap; the file says 32nds, so the error does too."""
        vin = await new_vehicle()
        body = "Brand,Model,Size,DOT,Status,Tread Depth (in32)\nA,B,1,1,stored,40"

        data = (await _import(client, auth_headers, vin, body)).json()

        assert data["errors"] == ["Row 2: Tread Depth (in32) must be at most 37.7952, not 40"]
