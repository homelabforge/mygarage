"""GET /api/service-descriptions: what you've typed before, per category (#320).

The suite shares one database, so every test makes its own users and vehicles
and reads the list as a non-admin who can see only those. Admin and auth-off
see the whole test database, so those tests only check that a row is there.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from tests.integration.routes.conftest import _get_or_create_user, _headers

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

URL = "/api/service-descriptions"

# A line is its description, or (description, the line's own category).
Line = str | tuple[str, str | None]


class Garage:
    """Throwaway users, vehicles and visits for one test."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.users: list[str] = []
        self.vins: list[str] = []

    async def user(self, *, admin: bool = False) -> User:
        name = f"sd_{uuid.uuid4().hex[:10]}"
        self.users.append(name)
        return await _get_or_create_user(self.db, name, is_admin=admin)

    async def vehicle(self, owner: User, *, archived: bool = False) -> str:
        vin = f"SD{uuid.uuid4().hex[:15].upper()}"
        self.db.add(
            Vehicle(
                vin=vin,
                user_id=owner.id,
                nickname=vin,
                vehicle_type="Car",
                year=2020,
                make="Test",
                model="Descriptions",
                archived_at=datetime.now(UTC).replace(tzinfo=None) if archived else None,
            )
        )
        await self.db.commit()
        self.vins.append(vin)
        return vin

    async def share(self, vin: str, owner: User, user: User, permission: str) -> None:
        self.db.add(
            VehicleShare(
                vehicle_vin=vin, user_id=user.id, permission=permission, shared_by=owner.id
            )
        )
        await self.db.commit()

    def _visit(self, vin: str, day: str, category: str | None, lines: tuple[Line, ...]) -> None:
        visit = ServiceVisit(vin=vin, date=date.fromisoformat(day), service_category=category)
        for line in lines:
            text, line_category = (line, None) if isinstance(line, str) else line
            visit.line_items.append(ServiceLineItem(description=text, category=line_category))
        self.db.add(visit)

    async def visit(self, vin: str, day: str, category: str | None, *lines: Line) -> None:
        """One visit, committed on its own, so its lines get higher ids than any before."""
        self._visit(vin, day, category, lines)
        await self.db.commit()

    async def visits(self, vin: str, rows: list[tuple[str, str | None, Line]]) -> None:
        """Many one-line visits in one commit; ids still follow the list order."""
        for day, category, line in rows:
            self._visit(vin, day, category, (line,))
        await self.db.commit()


@pytest_asyncio.fixture
async def garage(db_session: AsyncSession) -> AsyncIterator[Garage]:
    made = Garage(db_session)
    yield made
    await db_session.rollback()
    if made.vins:
        # Visits and their lines go with the vehicle (ON DELETE CASCADE).
        await db_session.execute(
            delete(VehicleShare).where(VehicleShare.vehicle_vin.in_(made.vins))
        )
        await db_session.execute(delete(Vehicle).where(Vehicle.vin.in_(made.vins)))
    if made.users:
        await db_session.execute(delete(User).where(User.username.in_(made.users)))
    await db_session.commit()


async def remembered(
    client: AsyncClient, garage: Garage, user: User | None
) -> dict[str, list[str]]:
    headers = await _headers(garage.db, user) if user is not None else {}
    resp = await client.get(URL, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["by_category"]


class TestRanking:
    async def test_most_used_first_then_most_recent(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        for day in ("2024-01-01", "2024-02-01", "2024-03-01"):
            await garage.visit(vin, day, "Maintenance", "Oil change")
        await garage.visit(vin, "2024-05-01", "Maintenance", "Air filter")
        await garage.visit(vin, "2024-06-01", "Maintenance", "Wiper blades")

        assert await remembered(client, garage, me) == {
            "Maintenance": ["Oil change", "Wiper blades", "Air filter"]
        }

    async def test_same_day_goes_to_the_later_line(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-04-01", "Maintenance", "Coolant flush", "Spark plugs")

        assert (await remembered(client, garage, me))["Maintenance"] == [
            "Spark plugs",
            "Coolant flush",
        ]

    async def test_case_and_spacing_variants_are_one_entry_spelled_as_last_typed(
        self, client, garage
    ):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Maintenance", "oil change")
        await garage.visit(vin, "2024-03-01", "Maintenance", "  OIL \t CHANGE ")
        await garage.visit(vin, "2024-02-01", "Maintenance", "Oil change")
        # Two uses: one more than any single spelling of the oil change has.
        await garage.visit(vin, "2024-04-01", "Maintenance", "Brake fluid")
        await garage.visit(vin, "2024-05-01", "Maintenance", "Brake fluid")

        assert (await remembered(client, garage, me))["Maintenance"] == [
            "OIL CHANGE",
            "Brake fluid",
        ]

    async def test_sharp_s_and_ss_are_one_entry(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Collision", "Stoßstangenwechsel")
        await garage.visit(vin, "2024-02-01", "Collision", "STOSSSTANGENWECHSEL")

        assert (await remembered(client, garage, me))["Collision"] == ["STOSSSTANGENWECHSEL"]

    async def test_a_pdfs_ligature_or_decomposed_accent_is_the_same_entry(self, client, garage):
        """The invoice reader saves what a PDF holds: a "\ufb01" ligature, an e plus
        a combining accent. The form's fold reads those as what you'd type."""
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Maintenance", "Air \ufb01lter")
        await garage.visit(vin, "2024-02-01", "Maintenance", "Air filter")
        await garage.visit(vin, "2024-03-01", "Detailing", "Cafe\u0301 wash")
        await garage.visit(vin, "2024-04-01", "Detailing", "Caf\u00e9 wash")
        await garage.visit(vin, "2024-05-01", "Upgrades", "Roof rack")
        # Where the word break was: shown as a space, like the browser reads it.
        await garage.visit(vin, "2024-06-01", "Upgrades", "Roof\ufeffrack")

        assert await remembered(client, garage, me) == {
            "Maintenance": ["Air filter"],
            "Detailing": ["Caf\u00e9 wash"],
            "Upgrades": ["Roof rack"],
        }

    async def test_a_backdated_later_line_neither_spells_nor_dates_the_entry(self, client, garage):
        """The newest visit picks the spelling and the recency together, not the
        highest line id, and not a date from one row and an id from another."""
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-06-01", "Maintenance", "Tire rotation")
        await garage.visit(vin, "2024-02-01", "Maintenance", "Cabin filter")
        await garage.visit(vin, "2024-06-01", "Maintenance", "Cabin filter")
        # Entered last, so the highest id, but for a visit back in January.
        await garage.visit(vin, "2024-01-01", "Maintenance", "TIRE ROTATION")

        # Two uses each and both newest on June 1, so the June lines' ids decide:
        # Cabin filter's came later. Its date with the January line's id would put
        # Tire rotation first, spelled in capitals.
        assert (await remembered(client, garage, me))["Maintenance"] == [
            "Cabin filter",
            "Tire rotation",
        ]

    async def test_capped_at_100_per_category(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visits(vin, [("2024-01-01", "Detailing", f"Wash {n:03d}") for n in range(101)])

        names = (await remembered(client, garage, me))["Detailing"]
        assert len(names) == 100
        assert names[0] == "Wash 100"
        assert "Wash 000" not in names


class TestCategory:
    async def test_a_line_without_one_takes_the_visits(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Detailing", ("Clay bar", None))

        assert await remembered(client, garage, me) == {"Detailing": ["Clay bar"]}

    async def test_the_lines_own_wins(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Maintenance", ("Cold air intake", "Upgrades"))

        assert await remembered(client, garage, me) == {"Upgrades": ["Cold air intake"]}

    async def test_an_empty_or_unknown_line_category_takes_the_visits(self, client, garage):
        """A line's category has no CHECK, so an old backup can hold anything."""
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Collision", ("Bumper cover", ""))
        await garage.visit(vin, "2024-02-01", "Collision", ("Door ding", "Repair"))

        assert await remembered(client, garage, me) == {"Collision": ["Door ding", "Bumper cover"]}

    async def test_no_known_category_anywhere_is_left_out(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", None, ("Mystery work", "Repair"), "Also unfiled")
        await garage.visit(vin, "2024-02-01", "Inspection", "Safety check")

        assert await remembered(client, garage, me) == {"Inspection": ["Safety check"]}


class TestLeftOut:
    async def test_a_blank_description(self, client, garage):
        me = await garage.user()
        vin = await garage.vehicle(me)
        await garage.visit(vin, "2024-01-01", "Maintenance", " \t ", "Belt")

        assert await remembered(client, garage, me) == {"Maintenance": ["Belt"]}

    async def test_one_too_long_to_save_again(self, client, garage, test_engine: AsyncEngine):
        """The form can't save more than 200 characters, so offering a longer one
        from an old backup would only fail the save. The limit is on the text
        as shown, after spaces collapse."""
        if test_engine.dialect.name != "sqlite":
            pytest.skip("PostgreSQL's VARCHAR(200) can't hold one")
        me = await garage.user()
        vin = await garage.vehicle(me)
        too_long = "x" * 201
        # 202 characters stored, 200 once the spaces collapse.
        fits = "y" * 100 + "   " + "y" * 99
        await garage.visit(vin, "2024-01-01", "Maintenance", too_long, fits, "Hoses")

        assert await remembered(client, garage, me) == {
            "Maintenance": ["Hoses", " ".join(fits.split())]
        }


class TestWhoSeesWhat:
    async def test_a_stranger_sees_only_their_own(self, client, garage):
        """The private line has a dozen uses, and the admin's unrestricted list
        shows it, so only the scope keeps it off the stranger's list."""
        owner, stranger, admin = (
            await garage.user(),
            await garage.user(),
            await garage.user(admin=True),
        )
        private = f"Private {uuid.uuid4().hex[:8]}"
        await garage.visits(
            await garage.vehicle(owner),
            [(f"2024-01-{day:02d}", "Detailing", private) for day in range(1, 13)],
        )
        await garage.visit(await garage.vehicle(stranger), "2024-01-01", "Detailing", "Wax")

        assert await remembered(client, garage, stranger) == {"Detailing": ["Wax"]}
        assert private in (await remembered(client, garage, admin))["Detailing"]

    @pytest.mark.parametrize("permission", ["read", "write"])
    async def test_a_share_sees_the_shared_vehicle(self, client, garage, permission):
        owner, friend = await garage.user(), await garage.user()
        vin = await garage.vehicle(owner)
        await garage.share(vin, owner, friend, permission)
        await garage.visit(vin, "2024-01-01", "Maintenance", "Timing belt")

        assert await remembered(client, garage, friend) == {"Maintenance": ["Timing belt"]}

    async def test_an_archived_vehicle_still_counts(self, client, garage):
        me = await garage.user()
        await garage.visit(
            await garage.vehicle(me, archived=True), "2024-01-01", "Upgrades", "Lift kit"
        )

        assert await remembered(client, garage, me) == {"Upgrades": ["Lift kit"]}

    async def test_with_auth_off_everything_shows(self, client, garage, set_auth_mode):
        owner = await garage.user()
        private = f"Unscoped {uuid.uuid4().hex[:8]}"
        await garage.visits(
            await garage.vehicle(owner),
            [(f"2024-02-{day:02d}", "Detailing", private) for day in range(1, 13)],
        )
        await set_auth_mode("none")

        assert private in (await remembered(client, garage, None))["Detailing"]

    async def test_signed_out_is_refused(self, client):
        assert (await client.get(URL)).status_code == 401
