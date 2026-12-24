"""The automatic periodic inspection reminder, end to end over HTTP (#211).

A vehicle registered in a profiled country with a first registration date
gets one rule of type `state_inspection` (`source='inspection'`) and one
pending reminder, through the same hooks every other rule uses: vehicle
create and update, a service visit, the owner's preference, archiving, the
explicit reconcile.

Dates are relative to the household's today so the file does not expire:
a car registered three and a half years ago is in its first cycle in every
profiled country (first inspection at four years, three in Germany and the
Dutch diesel grid). Every test creates its own vehicle (the shared
`test_vehicle` has no country and no date, so the engine leaves it alone).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
import pytest_asyncio
from dateutil.relativedelta import relativedelta
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.models.maintenance_rule import MaintenanceRule
from app.models.reminder import Reminder
from app.models.user import User
from app.models.vehicle import Vehicle
from app.services import inspection_schedule_service, maintenance_service
from app.services.inspection_schedule_service import (
    INSPECTION_SOURCE,
    INSPECTION_TYPE,
    sync_all,
    sync_vehicle,
)
from app.services.maintenance_service import NO_DUE_TARGET
from app.utils.household_time import household_today

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture(autouse=True)
async def _drop_inspection_vehicles(db_session):
    """Delete every vehicle this file created, after each test (cascades to
    visits, reminders and rules)."""
    yield
    await db_session.rollback()
    await db_session.execute(delete(Vehicle).where(Vehicle.vin.like("MNSP%")))
    await db_session.commit()


def _vin() -> str:
    # 'M' is a non-North-American WMI, so no check digit applies.
    return ("MNSP" + uuid.uuid4().hex.upper())[:17]


def _today() -> date:
    return household_today()


def _first_cycle_registration() -> date:
    """Three and a half years ago: first inspection still ahead everywhere."""
    return _today() - relativedelta(years=3, months=6)


async def _vehicle(
    client: AsyncClient,
    headers: dict,
    *,
    country: str | None = "FR",
    first_registration: date | None = None,
    vehicle_type: str = "Car",
    **extra,
) -> str:
    vin = _vin()
    payload: dict = {"vin": vin, "nickname": f"insp-{vin[-4:]}", "vehicle_type": vehicle_type}
    if country is not None:
        payload["registration_country"] = country
    if first_registration is not None:
        payload["first_registration_date"] = first_registration.isoformat()
    payload.update(extra)
    r = await client.post("/api/vehicles", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()["vin"]


async def _pending(client: AsyncClient, headers: dict, vin: str) -> list[dict]:
    r = await client.get(
        f"/api/vehicles/{vin}/reminders", headers=headers, params={"status": "pending"}
    )
    assert r.status_code == 200, r.text
    return [x for x in r.json() if x.get("source") == INSPECTION_SOURCE]


async def _reminders(client: AsyncClient, headers: dict, vin: str, status: str) -> list[dict]:
    r = await client.get(
        f"/api/vehicles/{vin}/reminders", headers=headers, params={"status": status}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _rules(db_session, vin: str) -> list[MaintenanceRule]:
    db_session.expire_all()
    result = await db_session.execute(
        select(MaintenanceRule).where(
            MaintenanceRule.vin == vin, MaintenanceRule.maintenance_type == INSPECTION_TYPE
        )
    )
    return list(result.scalars().all())


async def _pair(db_session, rule_id: int) -> tuple[int | None, date | None]:
    """The rule's kept due offset and the anchor date it's bound to, read from the table.

    Never off the session's instance: there an assignment to a column the
    model lacks is a plain attribute that reads back whatever was set.
    """
    row = (
        await db_session.execute(
            select(MaintenanceRule.due_offset_days, MaintenanceRule.due_offset_anchor_date).where(
                MaintenanceRule.id == rule_id
            )
        )
    ).one()
    return row[0], row[1]


async def _pause_reason(db_session, rule_id: int) -> str | None:
    """Why the engine paused the rule, read from the table like `_pair`."""
    return (
        await db_session.execute(
            select(MaintenanceRule.inspection_pause_reason).where(MaintenanceRule.id == rule_id)
        )
    ).scalar_one()


async def _rule_row(db_session, rule_id: int) -> MaintenanceRule:
    """The rule as the table holds it now."""
    db_session.expire_all()
    return (
        await db_session.execute(select(MaintenanceRule).where(MaintenanceRule.id == rule_id))
    ).scalar_one()


async def _set_pair(db_session, rule_id: int, offset: int | None, anchor_date: date | None) -> None:
    """A kept pair set by hand, then the rule reconciled onto it and committed."""
    rule = await _rule_row(db_session, rule_id)
    rule.due_offset_days = offset
    rule.due_offset_anchor_date = anchor_date
    await maintenance_service.reconcile_rule(db_session, rule)
    await db_session.commit()


async def _engine_pause(db_session, rule_id: int, *, dismiss: bool) -> None:
    """The engine's rule switched off with a reason; `dismiss` also dismisses its
    pending reminder, which is how `pause_vehicle` leaves it."""
    rule = await _rule_row(db_session, rule_id)
    rule.is_active = False
    rule.inspection_pause_reason = "no_schedule"
    if dismiss:
        pending = await maintenance_service.pending_reminder(db_session, rule_id)
        assert pending is not None
        pending.status = "dismissed"
    await db_session.commit()


async def _auto_schedule(db_session, user_id: int, enabled: bool) -> None:
    """The owner's preference written straight to the table, with no resync."""
    await db_session.rollback()
    owner = await db_session.get(User, user_id)
    assert owner is not None
    owner.inspection_auto_schedule = enabled
    await db_session.commit()


async def _first_registration(client: AsyncClient, headers: dict, vin: str) -> date:
    r = await client.get(f"/api/vehicles/{vin}", headers=headers)
    assert r.status_code == 200, r.text
    return date.fromisoformat(r.json()["first_registration_date"])


async def _put(client: AsyncClient, headers: dict, url: str, body: dict) -> dict:
    r = await client.put(url, headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def _dismiss(client: AsyncClient, headers: dict, vin: str, reminder_id: int) -> None:
    r = await client.post(f"/api/vehicles/{vin}/reminders/{reminder_id}/dismiss", headers=headers)
    assert r.status_code == 200, r.text


def _form(title: str, months: int, maintenance_type: str = INSPECTION_TYPE) -> dict:
    """What the reminder form sends on a save of a repeating reminder.

    It re-sends the title and intervals it loaded; unset intervals are
    undefined in the draft and drop out of the JSON (`ReminderForm.tsx`).
    """
    return {
        "title": title,
        "notes": None,
        "maintenance_type": maintenance_type,
        "recurrence": {"interval_months": months},
    }


async def _inspection_visit(
    client: AsyncClient, headers: dict, vin: str, *, on: date, result: str = "passed"
) -> dict:
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        headers=headers,
        json={
            "date": on.isoformat(),
            "line_items": [
                {
                    "description": "Contrôle technique",
                    "category": "Inspection",
                    "maintenance_type": INSPECTION_TYPE,
                    "is_inspection": True,
                    "inspection_result": result,
                }
            ],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _assert_day_counted_retest(
    client: AsyncClient, headers: dict, country: str, days: int
) -> None:
    """A failed visit five days ago, on a car of nine: the re-test is due `days`
    after it, then a pass two days ago puts the rule back on the yearly cycle.
    F-8: the day interval has to make it through the sync's RecurrenceSpec, or
    the sync fails and the reminder keeps the old cycle."""
    first = _today() - relativedelta(years=9)
    vin = await _vehicle(client, headers, country=country, first_registration=first)

    failed_on = _today() - relativedelta(days=5)
    await _inspection_visit(client, headers, vin, on=failed_on, result="failed")
    [mine] = await _pending(client, headers, vin)
    # Counted from its own failure, so it's due exactly the window after it.
    assert mine["due_date"] == (failed_on + timedelta(days=days)).isoformat()
    assert mine["anchor_kind"] == "service"
    assert mine["anchor_date"] == failed_on.isoformat()
    assert mine["rule"]["interval_months"] is None
    assert mine["rule"]["interval_days"] == days
    assert mine["rule"]["lead_days"] is None

    # The pass has to clear the days, or every cycle after it stays a re-test.
    passed_on = _today() - relativedelta(days=2)
    await _inspection_visit(client, headers, vin, on=passed_on)
    [mine] = await _pending(client, headers, vin)
    assert mine["anchor_date"] == passed_on.isoformat()
    assert mine["rule"]["interval_days"] is None
    assert mine["rule"]["interval_months"] == 12


class TestScheduling:
    async def test_a_french_car_gets_its_contrôle_technique_from_the_registration(
        self, client, auth_headers, db_session
    ):
        first = _first_cycle_registration()
        vin = await _vehicle(client, auth_headers, first_registration=first)

        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1, mine
        reminder = mine[0]
        assert reminder["title"] == "Contrôle technique"
        assert reminder["maintenance_type"] == INSPECTION_TYPE
        assert reminder["anchor_kind"] == "baseline"
        assert reminder["anchor_date"] == first.isoformat()
        due = first + relativedelta(years=4)
        assert reminder["due_date"] == due.isoformat()
        assert reminder["reminder_type"] == "date"
        assert reminder["rule"]["source"] == INSPECTION_SOURCE
        assert reminder["rule"]["interval_months"] == 48
        # Six calendar months before the due date, not 180 days.
        assert reminder["rule"]["lead_days"] == (due - (due - relativedelta(months=6))).days
        assert reminder["rule"]["is_active"] is True
        # Six months of lead window does not make it "due soon" today.
        assert reminder["due_status"] == "on_track"

    async def test_without_a_first_registration_date_nothing_is_scheduled(
        self, client, auth_headers, db_session
    ):
        vin = await _vehicle(client, auth_headers)
        assert await _pending(client, auth_headers, vin) == []
        assert await _rules(db_session, vin) == []

        # The date arrives later: the vehicle update schedules it.
        first = _first_cycle_registration()
        r = await client.put(
            f"/api/vehicles/{vin}",
            headers=auth_headers,
            json={"first_registration_date": first.isoformat()},
        )
        assert r.status_code == 200, r.text
        mine = await _pending(client, auth_headers, vin)
        assert (
            len(mine) == 1 and mine[0]["due_date"] == (first + relativedelta(years=4)).isoformat()
        )

    async def test_a_country_without_a_profile_schedules_nothing(
        self, client, auth_headers, db_session
    ):
        vin = await _vehicle(
            client, auth_headers, country="US", first_registration=_first_cycle_registration()
        )
        assert await _pending(client, auth_headers, vin) == []
        assert await _rules(db_session, vin) == []

    async def test_a_past_theoretical_cycle_counts_from_the_last_theoretical_date(
        self, client, auth_headers
    ):
        # Eleven years and a month ago: due at 4, 6, 8, 10 (past) and 12 years.
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1
        assert mine[0]["anchor_date"] == (first + relativedelta(years=10)).isoformat()
        assert mine[0]["due_date"] == (first + relativedelta(years=12)).isoformat()
        assert mine[0]["rule"]["interval_months"] == 24

    async def test_double_reconcile_changes_nothing(self, client, auth_headers, db_session):
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        before = await _pending(client, auth_headers, vin)
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        after = await _pending(client, auth_headers, vin)
        assert [(x["id"], x["due_date"], x["anchor_date"]) for x in after] == [
            (x["id"], x["due_date"], x["anchor_date"]) for x in before
        ]
        assert len(await _rules(db_session, vin)) == 1


class TestRecordedInspections:
    async def test_a_passed_inspection_completes_the_reminder_and_starts_the_next_cycle(
        self, client, auth_headers
    ):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        placeholder = (await _pending(client, auth_headers, vin))[0]

        done_on = _today() - relativedelta(days=60)
        await _inspection_visit(client, auth_headers, vin, on=done_on)

        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1
        successor = mine[0]
        assert successor["id"] != placeholder["id"]
        assert successor["anchor_kind"] == "service"
        assert successor["anchor_date"] == done_on.isoformat()
        assert successor["due_date"] == (done_on + relativedelta(months=24)).isoformat()
        assert successor["rule"]["interval_months"] == 24
        assert successor["source"] == INSPECTION_SOURCE

        done = await _reminders(client, auth_headers, vin, "done")
        assert [x["id"] for x in done] == [placeholder["id"]]
        assert done[0]["completed_date"] == done_on.isoformat()

    async def test_an_inspection_before_the_theoretical_date_re_anchors_without_completing(
        self, client, auth_headers
    ):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        placeholder = (await _pending(client, auth_headers, vin))[0]

        # Done two months BEFORE the theoretical date the placeholder counts from.
        done_on = first + relativedelta(years=10) - relativedelta(months=2)
        await _inspection_visit(client, auth_headers, vin, on=done_on)

        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1 and mine[0]["id"] == placeholder["id"]
        assert mine[0]["anchor_kind"] == "service"
        assert mine[0]["due_date"] == (done_on + relativedelta(months=24)).isoformat()

    async def test_an_early_eight_year_apk_opens_a_yearly_cycle(self, client, auth_headers):
        # Due in 20 days, done today while the car is still 7: yearly.
        first = _today() + relativedelta(days=20) - relativedelta(years=8)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        await _inspection_visit(client, auth_headers, vin, on=_today())

        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1
        assert mine[0]["rule"]["interval_months"] == 12
        assert mine[0]["due_date"] == (_today() + relativedelta(months=12)).isoformat()

    async def test_marking_the_inspection_done_at_the_yearly_age_opens_a_yearly_cycle(
        self, client, auth_headers
    ):
        # Same car, but ticked off on the reminder with no visit logged.
        first = _today() + relativedelta(days=20) - relativedelta(years=8)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        [pending] = await _pending(client, auth_headers, vin)

        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{pending['id']}/complete",
            headers=auth_headers,
            json={"completed_date": _today().isoformat(), "mode": "mark_only"},
        )
        assert r.status_code == 200, r.text
        due = (_today() + relativedelta(months=12)).isoformat()
        successor = r.json()["next_reminder"]
        assert successor["due_date"] == due
        assert successor["rule"]["interval_months"] == 12

        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1
        assert mine[0]["id"] == successor["id"]
        assert mine[0]["due_date"] == due
        assert mine[0]["rule"]["interval_months"] == 12

    async def test_marking_a_retest_done_goes_back_to_the_normal_cycle(self, client, auth_headers):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        await _inspection_visit(
            client, auth_headers, vin, on=_today() - relativedelta(days=10), result="failed"
        )
        [retest] = await _pending(client, auth_headers, vin)
        assert retest["rule"]["interval_months"] == 2

        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{retest['id']}/complete",
            headers=auth_headers,
            json={"completed_date": _today().isoformat(), "mode": "mark_only"},
        )
        assert r.status_code == 200, r.text
        successor = r.json()["next_reminder"]
        due = (_today() + relativedelta(months=24)).isoformat()
        assert successor["due_date"] == due
        assert successor["rule"]["interval_months"] == 24
        [mine] = await _pending(client, auth_headers, vin)
        assert mine["id"] == successor["id"]

    async def test_marking_done_when_the_engine_pauses_returns_no_successor(
        self, client, auth_headers, db_session
    ):
        vin = await _vehicle(
            client,
            auth_headers,
            country="NL",
            first_registration=_first_cycle_registration(),
            fuel_type="gasoline",
        )
        [pending] = await _pending(client, auth_headers, vin)
        # Pull the date out behind the API's back, so the next sync pauses.
        vehicle = (await db_session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one()
        vehicle.first_registration_date = None
        await db_session.commit()

        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{pending['id']}/complete",
            headers=auth_headers,
            json={"completed_date": _today().isoformat(), "mode": "mark_only"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["next_reminder"] is None
        still_pending = await _reminders(client, auth_headers, vin, "pending")
        assert [x for x in still_pending if x["maintenance_type"] == INSPECTION_TYPE] == []
        assert [rule.is_active for rule in await _rules(db_session, vin)] == [False]

    async def test_a_failed_inspection_is_due_again_within_two_months(self, client, auth_headers):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)

        failed_on = _today() - relativedelta(days=10)
        await _inspection_visit(client, auth_headers, vin, on=failed_on, result="failed")
        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1
        assert mine[0]["due_date"] == (failed_on + relativedelta(months=2)).isoformat()
        assert mine[0]["rule"]["interval_months"] == 2

        # The re-test passes: back to the ordinary two-year cycle.
        passed_on = _today() - relativedelta(days=3)
        await _inspection_visit(client, auth_headers, vin, on=passed_on)
        mine = await _pending(client, auth_headers, vin)
        assert len(mine) == 1
        assert mine[0]["due_date"] == (passed_on + relativedelta(months=24)).isoformat()
        assert mine[0]["rule"]["interval_months"] == 24

    async def test_a_failed_portuguese_inspection_is_due_again_within_thirty_days(
        self, client, auth_headers
    ):
        await _assert_day_counted_retest(client, auth_headers, "PT", 30)

    async def test_a_failed_luxembourg_inspection_is_due_again_within_four_weeks(
        self, client, auth_headers
    ):
        await _assert_day_counted_retest(client, auth_headers, "LU", 28)


class TestPreferenceAndCountry:
    async def test_the_owner_preference_pauses_and_resumes(self, client, auth_headers, db_session):
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        assert len(await _pending(client, auth_headers, vin)) == 1
        try:
            r = await client.put(
                "/api/auth/me", headers=auth_headers, json={"inspection_auto_schedule": False}
            )
            assert r.status_code == 200, r.text
            assert await _pending(client, auth_headers, vin) == []
            (rule,) = await _rules(db_session, vin)
            assert rule.is_active is False
            dismissed = await _reminders(client, auth_headers, vin, "dismissed")
            assert len(dismissed) == 1 and dismissed[0]["source"] == INSPECTION_SOURCE

            r = await client.put(
                "/api/auth/me", headers=auth_headers, json={"inspection_auto_schedule": True}
            )
            assert r.status_code == 200, r.text
            mine = await _pending(client, auth_headers, vin)
            assert len(mine) == 1 and mine[0]["rule"]["is_active"] is True
            assert len(await _rules(db_session, vin)) == 1
        finally:
            await client.put(
                "/api/auth/me", headers=auth_headers, json={"inspection_auto_schedule": True}
            )

    async def test_moving_the_registration_recomputes_or_pauses(
        self, client, auth_headers, db_session
    ):
        first = _today() - relativedelta(years=6, months=6)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        fr = (await _pending(client, auth_headers, vin))[0]
        assert fr["due_date"] == (first + relativedelta(years=8)).isoformat()

        # Luxembourg: yearly from age six, so the next one is at seven.
        r = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"registration_country": "LU"}
        )
        assert r.status_code == 200, r.text
        lu = (await _pending(client, auth_headers, vin))[0]
        assert lu["title"] == "Contrôle technique (SNCT)"
        assert lu["due_date"] == (first + relativedelta(years=7)).isoformat()
        assert lu["rule"]["interval_months"] == 12
        assert lu["rule"]["lead_days"] == 56

        # The United States: no profile, the engine stands down.
        r = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"registration_country": "US"}
        )
        assert r.status_code == 200, r.text
        assert await _pending(client, auth_headers, vin) == []
        (rule,) = await _rules(db_session, vin)
        assert rule.is_active is False

        # And back to France: recomputed, same rule.
        r = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"registration_country": "FR"}
        )
        assert r.status_code == 200, r.text
        again = (await _pending(client, auth_headers, vin))[0]
        assert again["due_date"] == fr["due_date"]
        assert again["rule"]["id"] == rule.id

    async def test_the_x1_deadline_can_be_read_corrected_and_cleared(
        self, client, auth_headers, db_session
    ):
        """Fable F-2: the deadline is on the vehicle, not write-only. Setting it
        holds the reminder to it, even one dismissed meanwhile; clearing it
        goes back to the theoretical date."""
        first = _today() - relativedelta(years=11, months=1)
        theoretical = (first + relativedelta(years=12)).isoformat()
        deadline = (first + relativedelta(years=10, months=6)).isoformat()
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (reminder,) = await _pending(client, auth_headers, vin)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{reminder['id']}/dismiss", headers=auth_headers
        )
        assert r.status_code == 200, r.text

        r = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"inspection_due_date": deadline}
        )
        assert r.status_code == 200, r.text
        assert r.json()["inspection_due_date"] == deadline
        r = await client.get(f"/api/vehicles/{vin}", headers=auth_headers)
        assert r.json()["inspection_due_date"] == deadline
        (held,) = await _pending(client, auth_headers, vin)
        assert held["due_date"] == deadline

        r = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"inspection_due_date": None}
        )
        assert r.status_code == 200, r.text
        assert r.json()["inspection_due_date"] is None
        (back,) = await _pending(client, auth_headers, vin)
        assert back["due_date"] == theoretical

    async def test_a_dismissed_reminder_stays_dismissed_on_a_routine_sync(
        self, client, auth_headers, db_session
    ):
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (reminder,) = await _pending(client, auth_headers, vin)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{reminder['id']}/dismiss", headers=auth_headers
        )
        assert r.status_code == 200, r.text
        # The explicit reconcile and the daily sweep respect the stop.
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        assert await _pending(client, auth_headers, vin) == []
        await sync_all(db_session)
        assert await _pending(client, auth_headers, vin) == []
        (rule,) = await _rules(db_session, vin)
        assert rule.is_active is False


class TestArchiveAndRules:
    async def test_archiving_pauses_and_unarchiving_resumes(self, client, auth_headers, db_session):
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        assert len(await _pending(client, auth_headers, vin)) == 1
        r = await client.post(
            f"/api/vehicles/{vin}/archive",
            headers=auth_headers,
            json={"reason": "Sold", "visible": True},
        )
        assert r.status_code == 200, r.text
        assert await _pending(client, auth_headers, vin) == []
        (rule,) = await _rules(db_session, vin)
        assert rule.is_active is False

        r = await client.post(f"/api/vehicles/{vin}/unarchive", headers=auth_headers)
        assert r.status_code == 200, r.text
        assert len(await _pending(client, auth_headers, vin)) == 1

    async def test_an_existing_manual_rule_of_the_type_makes_the_engine_skip(
        self, client, auth_headers, db_session
    ):
        """B7 (R1-F5): the engine only manages its own rules. A rule the
        owner made for the same test is theirs: no adoption, no interval or
        title overwrite, through reconciles and a restart's daily sync."""
        vin = await _vehicle(client, auth_headers)  # no date yet: no engine rule
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "CT at the garage",
                "reminder_type": "date",
                "due_date": (_today() + relativedelta(months=3)).isoformat(),
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        r = await client.put(
            f"/api/vehicles/{vin}",
            headers=auth_headers,
            json={"first_registration_date": _first_cycle_registration().isoformat()},
        )
        assert r.status_code == 200, r.text
        for _ in range(2):
            r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
            assert r.status_code == 200, r.text
        await sync_all(db_session)

        (rule,) = await _rules(db_session, vin)
        assert (rule.source, rule.title, rule.interval_months) == ("manual", "CT at the garage", 12)
        assert await _pending(client, auth_headers, vin) == []
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        outcome = await sync_vehicle(db_session, vehicle)
        assert (outcome.action, outcome.reason) == ("skipped", "owner_rule")

    async def test_two_rules_of_the_type_are_left_alone(self, client, auth_headers, db_session):
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        for title in ("Second CT rule", "Third CT rule"):
            r = await client.post(
                f"/api/vehicles/{vin}/maintenance-rules",
                headers=auth_headers,
                json={"title": title, "maintenance_type": INSPECTION_TYPE, "interval_months": 6},
            )
            assert r.status_code == 201, r.text
        rules_before = {(r.id, r.interval_months) for r in await _rules(db_session, vin)}
        assert len(rules_before) == 3
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        assert {(r.id, r.interval_months) for r in await _rules(db_session, vin)} == rules_before


class TestOwnership:
    """B7 (F-1, F-11): a person editing the engine's rule takes it over, so
    the engine stops rewriting it; switching it off does not."""

    @staticmethod
    async def _engine_rule(client, headers, db_session) -> tuple[str, MaintenanceRule]:
        # Five years old: past the first cycle, so the engine's rule is 24 months.
        first = _today() - relativedelta(years=5, months=1)
        vin = await _vehicle(client, headers, first_registration=first)
        (rule,) = await _rules(db_session, vin)
        assert (rule.source, rule.interval_months) == (INSPECTION_SOURCE, 24)
        return vin, rule

    @staticmethod
    async def _reconcile_and_restart(client, headers, vin, db_session) -> MaintenanceRule:
        for _ in range(2):
            r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=headers)
            assert r.status_code == 200, r.text
        await sync_all(db_session)
        (rule,) = await _rules(db_session, vin)
        return rule

    async def test_the_reminder_form_takes_over_the_engine_rule(
        self, client, auth_headers, db_session
    ):
        vin, _rule = await self._engine_rule(client, auth_headers, db_session)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Yearly CT (my garage does it every year)",
                "reminder_type": "date",
                "due_date": (_today() + relativedelta(months=3)).isoformat(),
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert (rule.source, rule.interval_months) == ("manual", 12)
        assert rule.title == "Yearly CT (my garage does it every year)"
        # Its reminder is the person's too: no "automatic inspection" badge.
        assert await _pending(client, auth_headers, vin) == []

    async def test_editing_the_rule_takes_it_over(self, client, auth_headers, db_session):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        r = await client.put(
            f"/api/vehicles/{vin}/maintenance-rules/{rule.id}",
            headers=auth_headers,
            json={"recurrence": {"interval_months": 12}},
        )
        assert r.status_code == 200, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert (rule.source, rule.interval_months) == ("manual", 12)

    async def test_renaming_the_rule_takes_it_over(self, client, auth_headers, db_session):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        r = await client.put(
            f"/api/vehicles/{vin}/maintenance-rules/{rule.id}",
            headers=auth_headers,
            json={"title": "CT chez Dupont"},
        )
        assert r.status_code == 200, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert (rule.source, rule.title, rule.interval_months) == ("manual", "CT chez Dupont", 24)

    async def test_editing_the_reminder_recurrence_takes_it_over(
        self, client, auth_headers, db_session
    ):
        vin, _rule = await self._engine_rule(client, auth_headers, db_session)
        (reminder,) = await _pending(client, auth_headers, vin)
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{reminder['id']}",
            headers=auth_headers,
            json={"recurrence": {"interval_months": 12}},
        )
        assert r.status_code == 200, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert (rule.source, rule.interval_months) == ("manual", 12)

    async def test_saving_the_reminder_unchanged_keeps_it_the_engines(
        self, client, auth_headers, db_session
    ):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        (reminder,) = await _pending(client, auth_headers, vin)
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{reminder['id']}",
            headers=auth_headers,
            json={
                "title": reminder["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 24},
            },
        )
        assert r.status_code == 200, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert rule.source == INSPECTION_SOURCE

    async def test_switching_it_off_does_not_take_it_over(self, client, auth_headers, db_session):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        r = await client.put(
            f"/api/vehicles/{vin}/maintenance-rules/{rule.id}",
            headers=auth_headers,
            json={"is_active": False},
        )
        assert r.status_code == 200, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, False)
        # Still the engine's: a new first registration date turns it back on.
        r = await client.put(
            f"/api/vehicles/{vin}",
            headers=auth_headers,
            json={"first_registration_date": _first_cycle_registration().isoformat()},
        )
        assert r.status_code == 200, r.text
        (rule,) = await _rules(db_session, vin)
        assert (rule.source, rule.is_active, rule.interval_months) == (INSPECTION_SOURCE, True, 48)

    # -- The kept due date (D-A, D9a) and the pause reason --------------------------

    @staticmethod
    async def _kept_pair(
        client, headers, db_session, *, cleared: bool = False
    ) -> tuple[str, int, dict, date]:
        """The engine's rule with a hand-set pair of 30 days on its baseline.

        Returns the VIN, the rule id, the pending reminder and its anchor date.
        With `cleared` the pair goes back to NULL afterwards, so the reminder is
        due on the engine's own date again.
        """
        vin, rule = await TestOwnership._engine_rule(client, headers, db_session)
        rule_id = rule.id
        first = await _first_registration(client, headers, vin)
        (pending,) = await _reminders(client, headers, vin, "pending")
        anchor = date.fromisoformat(pending["anchor_date"])
        assert (pending["anchor_kind"], anchor) == ("baseline", first + relativedelta(years=4))
        await _set_pair(db_session, rule_id, 30, anchor)
        (pending,) = await _reminders(client, headers, vin, "pending")
        assert (
            pending["due_date"]
            == (anchor + relativedelta(months=24) + timedelta(days=30)).isoformat()
        )
        assert await _pair(db_session, rule_id) == (30, anchor)
        if cleared:
            await _set_pair(db_session, rule_id, None, None)
            (pending,) = await _reminders(client, headers, vin, "pending")
            assert pending["due_date"] == (anchor + relativedelta(months=24)).isoformat()
            assert await _pair(db_session, rule_id) == (None, None)
        return vin, rule_id, pending, anchor

    @staticmethod
    async def _visited_pair(client, headers, db_session, *, on: date) -> tuple[str, int, dict]:
        """The engine's rule after a passed test on `on`, with a hand-set pair of 30 days on it."""
        vin, rule = await TestOwnership._engine_rule(client, headers, db_session)
        rule_id = rule.id
        await _inspection_visit(client, headers, vin, on=on)
        (pending,) = await _reminders(client, headers, vin, "pending")
        assert (pending["anchor_kind"], pending["anchor_date"]) == ("service", on.isoformat())
        assert pending["due_date"] == (on + relativedelta(months=24)).isoformat()
        await _set_pair(db_session, rule_id, 30, on)
        (pending,) = await _reminders(client, headers, vin, "pending")
        assert (
            pending["due_date"] == (on + relativedelta(months=24) + timedelta(days=30)).isoformat()
        )
        assert await _pair(db_session, rule_id) == (30, on)
        return vin, rule_id, pending

    async def test_taking_over_the_rule_by_its_interval_drops_the_offset(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, _shown, anchor = await self._kept_pair(client, auth_headers, db_session)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"recurrence": {"interval_months": 12}},
        )
        assert (body["source"], body["interval_months"]) == ("manual", 12)
        assert (body["due_offset_days"], body["due_offset_anchor_date"]) == (None, None)
        assert await _pair(db_session, rule_id) == (None, None)
        (pending,) = await _reminders(client, auth_headers, vin, "pending")
        assert pending["due_date"] == (anchor + relativedelta(months=12)).isoformat()

    async def test_renaming_the_reminder_keeps_its_due_date(self, client, auth_headers, db_session):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        body = await _put(client, auth_headers, url, {"title": "My CT"})
        assert body["due_date"] == pending["due_date"]
        assert body["rule"]["source"] == "manual"
        assert (body["rule"]["due_offset_days"], body["rule"]["due_offset_anchor_date"]) == (
            30,
            anchor.isoformat(),
        )
        assert (await _rule_row(db_session, rule_id)).source == "manual"
        assert await _pair(db_session, rule_id) == (30, anchor)
        (shown,) = await _reminders(client, auth_headers, vin, "pending")
        assert shown["due_date"] == pending["due_date"]

        done_on = anchor + timedelta(days=400)
        r = await client.post(
            f"{url}/complete",
            headers=auth_headers,
            json={"mode": "mark_only", "completed_date": done_on.isoformat()},
        )
        assert r.status_code == 200, r.text
        assert (
            r.json()["next_reminder"]["due_date"]
            == (done_on + relativedelta(months=24)).isoformat()
        )

    async def test_the_reminder_form_save_keeps_the_due_date(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("My CT", 24),
        )
        assert body["due_date"] == pending["due_date"]
        assert body["rule"]["source"] == "manual"
        assert (await _rule_row(db_session, rule_id)).source == "manual"
        assert await _pair(db_session, rule_id) == (30, anchor)

    @pytest.mark.parametrize(
        "payload",
        [{"title": "My CT"}, {"title": "My CT", "recurrence": {"interval_months": 24}}],
        ids=["no_recurrence", "recurrence"],
    )
    async def test_renaming_a_done_inspection_reminder_keeps_the_pending_date(
        self, payload, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        rule = await _rule_row(db_session, rule_id)
        # What `routes/reminders.py`'s /done leaves on a reminder that isn't
        # pending: no completed_date, so it's no anchor.
        done = Reminder(
            vin=vin,
            rule_id=rule_id,
            maintenance_type=INSPECTION_TYPE,
            title=rule.title,
            status="done",
            reminder_type="date",
            due_date=anchor + timedelta(days=1),
        )
        db_session.add(done)
        await db_session.commit()
        done_id = done.id

        body = await _put(client, auth_headers, f"/api/vehicles/{vin}/reminders/{done_id}", payload)
        assert (body["id"], body["status"]) == (done_id, "done")
        assert body["due_date"] == (anchor + timedelta(days=1)).isoformat()
        (still,) = await _reminders(client, auth_headers, vin, "pending")
        assert (still["id"], still["due_date"]) == (pending["id"], pending["due_date"])
        assert (await _rule_row(db_session, rule_id)).source == "manual"
        assert await _pair(db_session, rule_id) == (30, anchor)

    async def test_retyping_the_reminder_takes_it_over_and_keeps_the_date(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(client, auth_headers, db_session)
        today = _today()
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"maintenance_type": "emissions_test"},
        )
        assert body["due_date"] == pending["due_date"]
        # No emissions_test history: a baseline today.
        assert (body["anchor_kind"], body["anchor_date"]) == ("baseline", today.isoformat())
        assert body["rule"]["source"] == "manual"
        kept = date.fromisoformat(pending["due_date"])
        offset = (kept - (today + relativedelta(months=24))).days
        assert await _pair(db_session, rule_id) == (offset, today)

        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        (mine,) = [x for x in r.json() if x["maintenance_type"] == "emissions_test"]
        assert (mine["id"], mine["due_date"]) == (pending["id"], pending["due_date"])

    async def test_retyping_the_rule_keeps_the_date(self, client, auth_headers, db_session):
        vin, rule_id, pending, _anchor = await self._kept_pair(client, auth_headers, db_session)
        today = _today()
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"maintenance_type": "emissions_test"},
        )
        kept = date.fromisoformat(pending["due_date"])
        offset = (kept - (today + relativedelta(months=24))).days
        assert (body["source"], body["maintenance_type"]) == ("manual", "emissions_test")
        assert (body["due_offset_days"], body["due_offset_anchor_date"]) == (
            offset,
            today.isoformat(),
        )
        assert await _pair(db_session, rule_id) == (offset, today)
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["maintenance_type"], mine["anchor_kind"], mine["anchor_date"]) == (
            "emissions_test",
            "baseline",
            today.isoformat(),
        )
        assert mine["due_date"] == pending["due_date"]

    async def test_changing_the_reminder_interval_drops_the_offset(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"recurrence": {"interval_months": 12}},
        )
        assert body["due_date"] == (anchor + relativedelta(months=12)).isoformat()
        assert (
            body["rule"]["source"],
            body["rule"]["due_offset_days"],
            body["rule"]["due_offset_anchor_date"],
        ) == ("manual", None, None)
        assert await _pair(db_session, rule_id) == (None, None)

    @pytest.mark.parametrize("via", ["reminder", "rule"])
    async def test_an_interval_edit_after_a_rename_drops_the_kept_offset(
        self, via, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        renamed = await _put(client, auth_headers, url, {"title": "My CT"})
        assert renamed["rule"]["source"] == "manual"
        assert await _pair(db_session, rule_id) == (30, anchor)

        twelve = {"recurrence": {"interval_months": 12}}
        if via == "reminder":
            body = await _put(client, auth_headers, url, twelve)
            assert body["due_date"] == (anchor + relativedelta(months=12)).isoformat()
        else:
            body = await _put(
                client, auth_headers, f"/api/vehicles/{vin}/maintenance-rules/{rule_id}", twelve
            )
            assert (
                body["interval_months"],
                body["due_offset_days"],
                body["due_offset_anchor_date"],
            ) == (12, None, None)
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert mine["due_date"] == (anchor + relativedelta(months=12)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months) == ("manual", 12)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_new_intervals_on_a_dismissed_engine_reminder_count_plainly(
        self, client, auth_headers, db_session
    ):
        on = _today() - relativedelta(days=10)
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"title": pending["rule"]["title"], "recurrence": {"interval_months": 12}},
        )
        assert body["status"] == "dismissed"
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert mine["anchor_date"] == on.isoformat()
        assert mine["due_date"] == (on + relativedelta(months=12)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 12)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_switching_a_dismissed_baseline_reminder_back_on_with_a_rename_keeps_its_date(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("My CT", 24),
        )
        assert body["status"] == "dismissed"
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("baseline", anchor.isoformat())
        assert mine["due_date"] == (anchor + relativedelta(months=24)).isoformat()
        assert mine["title"] == "My CT"
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 24)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_new_intervals_on_a_dismissed_baseline_reminder_count_from_its_baseline(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form(pending["rule"]["title"], 12),
        )
        assert body["status"] == "dismissed"
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("baseline", anchor.isoformat())
        assert mine["due_date"] == (anchor + relativedelta(months=12)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 12)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_retyping_a_dismissed_engine_reminder_keeps_the_date_it_showed(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        engine_date = await _first_registration(client, auth_headers, vin) + relativedelta(years=6)
        today = _today()
        await _dismiss(client, auth_headers, vin, pending["id"])
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            headers=auth_headers,
            json=_form(pending["rule"]["title"], 24, "emissions_test"),
        )
        assert r.status_code == 200, r.text
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["maintenance_type"], mine["anchor_kind"], mine["anchor_date"]) == (
            "emissions_test",
            "baseline",
            today.isoformat(),
        )
        assert mine["due_date"] == engine_date.isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type) == ("manual", "emissions_test")
        assert await _pair(db_session, rule_id) == (
            (engine_date - (today + relativedelta(months=24))).days,
            today,
        )

    async def test_retyping_a_renamed_rule_drops_the_kept_offset(
        self, client, auth_headers, db_session
    ):
        today = _today()
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=today)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        renamed = await _put(client, auth_headers, url, {"title": "My CT"})
        assert renamed["due_date"] == pending["due_date"]
        assert renamed["rule"]["source"] == "manual"
        assert await _pair(db_session, rule_id) == (30, today)

        body = await _put(client, auth_headers, url, {"maintenance_type": "emissions_test"})
        assert (body["maintenance_type"], body["anchor_kind"], body["anchor_date"]) == (
            "emissions_test",
            "baseline",
            today.isoformat(),
        )
        assert body["due_date"] == (today + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type) == ("manual", "emissions_test")
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_an_event_replacing_a_kept_baseline_drops_the_offset(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        engine_date = await _first_registration(client, auth_headers, vin) + relativedelta(years=6)
        today = _today()
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"maintenance_type": "emissions_test"},
        )
        assert body["due_date"] == engine_date.isoformat()
        assert (await _rule_row(db_session, rule_id)).source == "manual"
        assert await _pair(db_session, rule_id) == (
            (engine_date - (today + relativedelta(months=24))).days,
            today,
        )

        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": today.isoformat(),
                "line_items": [
                    {"description": "Emissions test", "maintenance_type": "emissions_test"}
                ],
            },
        )
        assert r.status_code == 201, r.text
        line_item_id = r.json()["line_items"][0]["id"]
        # The visit's sync schedules a fresh inspection rule of its own; this is the other one.
        (mine,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["maintenance_type"] == "emissions_test"
        ]
        assert (mine["anchor_kind"], mine["anchor_date"], mine["line_item_id"]) == (
            "service",
            today.isoformat(),
            line_item_id,
        )
        assert mine["due_date"] == (today + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type) == ("manual", "emissions_test")
        assert await _pair(db_session, rule_id) == (None, None)

    @pytest.mark.parametrize("case", ["engine", "renamed", "engine_baseline"])
    async def test_a_new_reminder_on_a_dismissed_engine_rule_counts_plainly(
        self, case, client, auth_headers, db_session
    ):
        on = _today() - relativedelta(days=10)
        if case == "engine_baseline":
            vin, rule_id, pending, _anchor = await self._kept_pair(
                client, auth_headers, db_session, cleared=True
            )
            first = await _first_registration(client, auth_headers, vin)
            # What the same POST gives while the rule is still on.
            expected = (
                "baseline",
                (first + relativedelta(years=4)).isoformat(),
                (first + relativedelta(years=6)).isoformat(),
            )
        else:
            vin, rule_id, pending = await self._visited_pair(
                client, auth_headers, db_session, on=on
            )
            expected = ("service", on.isoformat(), (on + relativedelta(months=24)).isoformat())
            if case == "renamed":
                renamed = await _put(
                    client,
                    auth_headers,
                    f"/api/vehicles/{vin}/reminders/{pending['id']}",
                    {"title": "My CT"},
                )
                assert renamed["due_date"] == pending["due_date"]
                assert renamed["rule"]["source"] == "manual"
                assert await _pair(db_session, rule_id) == (30, on)
        await _dismiss(client, auth_headers, vin, pending["id"])

        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "My CT",
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 24},
            },
        )
        assert r.status_code == 201, r.text
        created = r.json()
        assert (created["anchor_kind"], created["anchor_date"], created["due_date"]) == expected
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert mine["id"] == created["id"]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == ("manual", True)
        assert await _pair(db_session, rule_id) == (None, None)

    @pytest.mark.parametrize("case", ["dismissed", "stopped", "renamed_then_stopped"])
    async def test_a_switch_on_the_engine_cannot_schedule_counts_plainly(
        self, case, client, auth_headers, db_session, test_user
    ):
        on = _today() - relativedelta(days=10)
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        kept = (on + relativedelta(months=24) + timedelta(days=30)).isoformat()
        # The switch-on's sync pauses instead of scheduling; no resync now.
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            if case == "dismissed":
                await _dismiss(client, auth_headers, vin, pending["id"])
                body = await _put(client, auth_headers, url, _form(pending["rule"]["title"], 24))
                assert body["status"] == "dismissed"
                (mine,) = await _reminders(client, auth_headers, vin, "pending")
                assert mine["anchor_date"] == on.isoformat()
                assert mine["due_date"] == (on + relativedelta(months=24)).isoformat()
                source, pair = INSPECTION_SOURCE, (None, None)
            else:
                if case == "renamed_then_stopped":
                    renamed = await _put(client, auth_headers, url, {"title": "My CT"})
                    assert renamed["due_date"] == kept
                    assert renamed["rule"]["source"] == "manual"
                    assert await _pair(db_session, rule_id) == (30, on)
                stopped = await _put(client, auth_headers, url, {"recurrence": None})
                assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
                body = await _put(client, auth_headers, url, _form("My CT", 24))
                assert (body["id"], body["status"], body["title"]) == (
                    pending["id"],
                    "pending",
                    "My CT",
                )
                assert body["due_date"] == kept
                (mine,) = await _reminders(client, auth_headers, vin, "pending")
                assert mine["id"] == pending["id"]
                source, pair = "manual", (30, on)
            rule = await _rule_row(db_session, rule_id)
            assert (rule.source, rule.is_active, rule.interval_months) == (source, True, 24)
            assert await _pair(db_session, rule_id) == pair
        finally:
            await _auto_schedule(db_session, test_user["id"], True)

    async def test_switching_on_a_stopped_repeat_after_a_service_edits_the_successor(
        self, client, auth_headers, db_session
    ):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        on = _today() - relativedelta(days=10)
        await _inspection_visit(client, auth_headers, vin, on=on)
        (pending,) = await _reminders(client, auth_headers, vin, "pending")
        assert (pending["anchor_date"], pending["due_date"]) == (
            on.isoformat(),
            (on + relativedelta(months=24)).isoformat(),
        )
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        stopped = await _put(client, auth_headers, url, {"recurrence": None})
        assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
        visit = await _inspection_visit(client, auth_headers, vin, on=_today())
        line_item_id = visit["line_items"][0]["id"]
        # Nothing reconciles an inactive rule, so today's pass waits.
        (still,) = await _reminders(client, auth_headers, vin, "pending")
        assert (still["id"], still["due_date"]) == (pending["id"], pending["due_date"])

        body = await _put(client, auth_headers, url, _form("My CT", 12))
        # The sync completed the edited reminder from today's pass, so the edit
        # goes to the successor and the done row keeps its date.
        assert (body["id"], body["status"], body["title"]) == (pending["id"], "done", "My CT")
        assert body["due_date"] == (on + relativedelta(months=24)).isoformat()
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_date"], mine["line_item_id"]) == (_today().isoformat(), line_item_id)
        assert mine["due_date"] == (_today() + relativedelta(months=12)).isoformat()
        assert mine["title"] == "My CT"
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 12)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_completing_a_kept_cycle_on_its_own_day_ends_the_offset(
        self, client, auth_headers, db_session
    ):
        on = _today() - relativedelta(days=10)
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        renamed = await _put(client, auth_headers, url, {"title": "My CT"})
        assert renamed["due_date"] == pending["due_date"]
        assert renamed["rule"]["source"] == "manual"
        assert await _pair(db_session, rule_id) == (30, on)

        r = await client.post(
            f"{url}/complete",
            headers=auth_headers,
            json={"mode": "mark_only", "completed_date": on.isoformat()},
        )
        assert r.status_code == 200, r.text
        successor = r.json()["next_reminder"]
        assert (successor["anchor_date"], successor["due_date"]) == (
            on.isoformat(),
            (on + relativedelta(months=24)).isoformat(),
        )
        assert await _pair(db_session, rule_id) == (None, None)
        assert len(await _reminders(client, auth_headers, vin, "pending")) == 1

    async def test_a_refused_edit_of_the_pending_reminder_leaves_the_pair(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        # No odometer reading: a distance interval has nothing to count from.
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            headers=auth_headers,
            json={"recurrence": {"interval_km": 10000}},
        )
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == NO_DUE_TARGET
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_km) == (
            INSPECTION_SOURCE,
            24,
            None,
        )
        assert await _pair(db_session, rule_id) == (30, anchor)
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["id"], mine["due_date"], mine["source"]) == (
            pending["id"],
            pending["due_date"],
            INSPECTION_SOURCE,
        )

    async def test_a_refused_edit_of_a_paused_reminder_leaves_the_pair(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        await _engine_pause(db_session, rule_id, dismiss=True)
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            headers=auth_headers,
            json={"recurrence": {"interval_km": 10000}},
        )
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == NO_DUE_TARGET
        # The switch-on's sync went down with the request.
        rule = await _rule_row(db_session, rule_id)
        assert (rule.is_active, rule.source, rule.interval_months) == (
            False,
            INSPECTION_SOURCE,
            24,
        )
        assert await _pause_reason(db_session, rule_id) == "no_schedule"
        assert await _pair(db_session, rule_id) == (30, anchor)
        assert await _reminders(client, auth_headers, vin, "pending") == []
        (dismissed,) = await _reminders(client, auth_headers, vin, "dismissed")
        assert dismissed["id"] == pending["id"]

    async def test_an_owner_switch_clears_the_engines_pause_reason(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, _pending_row, _anchor = await self._kept_pair(
            client, auth_headers, db_session
        )
        await _engine_pause(db_session, rule_id, dismiss=False)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"is_active": True},
        )
        assert (body["is_active"], body["source"]) == (True, INSPECTION_SOURCE)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.is_active, rule.source) == (True, INSPECTION_SOURCE)
        assert await _pause_reason(db_session, rule_id) is None

    async def test_deleting_a_paused_rule_clears_its_reason(self, client, auth_headers, db_session):
        vin, rule_id, _pending_row, _anchor = await self._kept_pair(
            client, auth_headers, db_session
        )
        await _engine_pause(db_session, rule_id, dismiss=False)
        r = await client.delete(
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}", headers=auth_headers
        )
        assert r.status_code == 204, r.text
        # Its reminder references it, so it's deactivated, not deleted.
        assert (await _rule_row(db_session, rule_id)).is_active is False
        assert await _pause_reason(db_session, rule_id) is None

    async def test_the_repeat_toggle_clears_the_engines_pause_reason(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        await _engine_pause(db_session, rule_id, dismiss=True)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"recurrence": {"interval_months": 24}},
        )
        assert body["status"] == "dismissed"
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("baseline", anchor.isoformat())
        assert mine["due_date"] == (anchor + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.is_active, rule.source) == (True, INSPECTION_SOURCE)
        assert await _pause_reason(db_session, rule_id) is None
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_dismissing_clears_a_stale_pause_reason(self, client, auth_headers, db_session):
        vin, rule_id, pending, _anchor = await self._kept_pair(client, auth_headers, db_session)
        rule = await _rule_row(db_session, rule_id)
        rule.inspection_pause_reason = "no_schedule"
        await db_session.commit()
        await _dismiss(client, auth_headers, vin, pending["id"])
        assert (await _rule_row(db_session, rule_id)).is_active is False
        assert await _pause_reason(db_session, rule_id) is None
        await sync_all(db_session)
        assert (await _rule_row(db_session, rule_id)).is_active is False

    async def test_merging_onto_a_paused_engine_rule_clears_its_reason_and_pair(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(client, auth_headers, db_session)
        # Paused with its reminder still pending, so it can lose a merge.
        await _engine_pause(db_session, rule_id, dismiss=False)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "CT at the garage",
                "reminder_type": "date",
                "due_date": (_today() + relativedelta(months=2)).isoformat(),
                "maintenance_type": INSPECTION_TYPE,
            },
        )
        assert r.status_code == 201, r.text
        loose = r.json()
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/reconcile-duplicates",
            headers=auth_headers,
            json={"keep_id": loose["id"], "supersede_ids": [pending["id"]]},
        )
        assert r.status_code == 200, r.text
        assert (await _rule_row(db_session, rule_id)).is_active is True
        assert await _pause_reason(db_session, rule_id) is None
        # Its pending reminder lost, so the kept date has no cycle left.
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_stopping_the_repeat_clears_a_stale_pause_reason(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(client, auth_headers, db_session)
        rule = await _rule_row(db_session, rule_id)
        rule.inspection_pause_reason = "no_schedule"
        await db_session.commit()
        stopped = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"recurrence": None},
        )
        assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
        assert await _pause_reason(db_session, rule_id) is None
        await sync_all(db_session)
        assert (await _rule_row(db_session, rule_id)).is_active is False

    async def test_renaming_a_paused_rule_takes_it_over_and_clears_its_reason(
        self, client, auth_headers, db_session
    ):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        await _engine_pause(db_session, rule_id, dismiss=True)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"title": "My CT"},
        )
        assert (body["source"], body["is_active"], body["title"]) == ("manual", False, "My CT")
        # It's the person's now, so the engine's pause explains nothing anymore.
        assert await _pause_reason(db_session, rule_id) is None

    async def test_superseding_a_paused_engine_reminder_clears_its_reason(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(client, auth_headers, db_session)
        await _engine_pause(db_session, rule_id, dismiss=False)
        # A second rule of the type, as an import can bring one, with its own reminder.
        theirs = MaintenanceRule(
            vin=vin,
            maintenance_type=INSPECTION_TYPE,
            title="My CT",
            interval_months=12,
            source="manual",
            is_active=True,
        )
        db_session.add(theirs)
        await db_session.flush()
        keeper = Reminder(
            vin=vin,
            rule_id=theirs.id,
            maintenance_type=INSPECTION_TYPE,
            title="My CT",
            status="pending",
            reminder_type="date",
            due_date=_today() + relativedelta(months=2),
        )
        db_session.add(keeper)
        await db_session.commit()
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/reconcile-duplicates",
            headers=auth_headers,
            json={"keep_id": keeper.id, "supersede_ids": [pending["id"]]},
        )
        assert r.status_code == 200, r.text
        assert (await _rule_row(db_session, rule_id)).is_active is False
        # The owner stopped it by keeping the other one, so it's not the engine's pause now.
        assert await _pause_reason(db_session, rule_id) is None

    async def test_switching_a_dismissed_rule_back_on_by_its_rule_gets_the_engines_reminder(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"is_active": True},
        )
        assert (body["is_active"], body["source"]) == (True, INSPECTION_SOURCE)
        # The sync rebuilt the engine's own baseline, not a fresh one from today.
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("baseline", anchor.isoformat())
        assert mine["due_date"] == (anchor + relativedelta(months=24)).isoformat()
        assert mine["source"] == INSPECTION_SOURCE

    async def test_switching_a_dismissed_renamed_rule_back_on_by_its_rule_counts_plainly(
        self, client, auth_headers, db_session
    ):
        on = _today() - relativedelta(days=10)
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        renamed = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"title": "My CT"},
        )
        assert renamed["rule"]["source"] == "manual"
        assert await _pair(db_session, rule_id) == (30, on)
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"is_active": True},
        )
        assert (body["is_active"], body["source"]) == (True, "manual")
        # Nobody held the kept date's cycle, so the visit counts plainly.
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert mine["anchor_date"] == on.isoformat()
        assert mine["due_date"] == (on + relativedelta(months=24)).isoformat()
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_the_form_resending_what_it_loaded_keeps_the_engines_rebuilt_rule(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        await _dismiss(client, auth_headers, vin, pending["id"])
        # What the dismissed reminder's form loaded: an older name and cadence,
        # from before the switch-on's sync rebuilds the rule.
        rule = await _rule_row(db_session, rule_id)
        engine_title = rule.title
        rule.title = "Old CT name"
        rule.interval_months = 36
        await db_session.commit()
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("Old CT name", 36),
        )
        assert body["status"] == "dismissed"
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.title, rule.interval_months) == (
            INSPECTION_SOURCE,
            True,
            engine_title,
            24,
        )
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("baseline", anchor.isoformat())
        assert (mine["title"], mine["due_date"]) == (
            engine_title,
            (anchor + relativedelta(months=24)).isoformat(),
        )

    async def test_a_new_reminder_with_new_intervals_drops_a_renamed_rules_offset(
        self, client, auth_headers, db_session
    ):
        on = _today() - relativedelta(days=10)
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        renamed = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"title": "My CT"},
        )
        assert renamed["rule"]["source"] == "manual"
        assert await _pair(db_session, rule_id) == (30, on)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "My CT",
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        created = r.json()
        # The rule's own pending reminder, counted plainly on the new interval.
        assert created["id"] == pending["id"]
        assert (created["anchor_date"], created["due_date"]) == (
            on.isoformat(),
            (on + relativedelta(months=12)).isoformat(),
        )
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months) == ("manual", 12)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_switching_on_another_engine_source_rule_leaves_the_paused_one_alone(
        self, client, auth_headers, db_session
    ):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        await _engine_pause(db_session, rule_id, dismiss=True)
        # The engine's source on another type, as an import can leave it.
        other = MaintenanceRule(
            vin=vin,
            maintenance_type="emissions_test",
            title="Emissions test",
            interval_months=12,
            source=INSPECTION_SOURCE,
            is_active=False,
        )
        db_session.add(other)
        await db_session.commit()
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{other.id}",
            {"is_active": True},
        )
        assert body["is_active"] is True
        # Its sync scheduled the engine's own rule, not this one, so that all rolled back.
        assert (await _rule_row(db_session, rule_id)).is_active is False
        assert await _pause_reason(db_session, rule_id) == "no_schedule"
        pending = await _reminders(client, auth_headers, vin, "pending")
        assert [x for x in pending if x["maintenance_type"] == INSPECTION_TYPE] == []

    async def test_a_switch_on_whose_sync_fails_counts_plainly(
        self, client, auth_headers, db_session, monkeypatch
    ):
        vin, rule_id, pending, _anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        await _dismiss(client, auth_headers, vin, pending["id"])
        title = pending["rule"]["title"]
        real = inspection_schedule_service.sync_vehicle_by_vin

        async def half_done(db, vin_, *, force_reactivate=False):
            if not force_reactivate:
                return await real(db, vin_)
            # Writes the rule and the edited reminder, then blows up.
            rule = await db.get(MaintenanceRule, rule_id)
            dismissed = await db.get(Reminder, pending["id"])
            assert rule is not None and dismissed is not None
            rule.title = "Half-written"
            dismissed.title = "Half-written"
            await db.flush()
            raise RuntimeError("sync blew up")

        monkeypatch.setattr(inspection_schedule_service, "sync_vehicle_by_vin", half_done)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form(title, 24),
        )
        assert (body["status"], body["title"]) == ("dismissed", title)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.title) == (INSPECTION_SOURCE, True, title)
        # No engine reminder to edit, so #350's reconcile counts a baseline from today.
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("baseline", _today().isoformat())
        assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()


class TestDailySync:
    async def test_sync_all_schedules_what_no_hook_saw_and_is_idempotent(
        self, client, auth_headers, db_session, test_user
    ):
        # A vehicle written straight to the database, as a backup restore or
        # an older release would leave it: no hook ran.
        vin = _vin()
        first = _first_cycle_registration()
        db_session.add(
            Vehicle(
                vin=vin,
                user_id=test_user["id"],
                nickname="daily",
                vehicle_type="Car",
                registration_country="FR",
                first_registration_date=first,
            )
        )
        await db_session.commit()
        assert await _pending(client, auth_headers, vin) == []

        counts = await sync_all(db_session)
        assert counts.get("scheduled", 0) >= 1
        mine = await _pending(client, auth_headers, vin)
        assert (
            len(mine) == 1 and mine[0]["due_date"] == (first + relativedelta(years=4)).isoformat()
        )

        again = await sync_all(db_session)
        assert again.get("failed", 0) == 0
        assert [x["id"] for x in await _pending(client, auth_headers, vin)] == [mine[0]["id"]]

    async def test_sync_vehicle_reports_why_it_stands_down(self, db_session, test_user):
        vin = _vin()
        vehicle = Vehicle(
            vin=vin,
            user_id=test_user["id"],
            nickname="why",
            vehicle_type="Boat",
            registration_country="FR",
            first_registration_date=_today(),
        )
        db_session.add(vehicle)
        await db_session.commit()
        outcome = await sync_vehicle(db_session, vehicle)
        assert outcome.action == "skipped" and outcome.reason == "no_schedule"


class TestWindowNotification:
    async def test_one_notification_when_the_lead_window_opens(
        self, client, auth_headers, db_session, monkeypatch
    ):
        from app.services import reminder_service

        # Registered so that the first inspection is due in 100 days: inside
        # the French six-month window, outside the 30-day due-soon horizon.
        first = _today() + relativedelta(days=100) - relativedelta(years=4)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (reminder,) = await _pending(client, auth_headers, vin)
        assert reminder["due_status"] == "on_track"

        sent: list[tuple[str, str]] = []

        class _Dispatcher:
            def __init__(self, _db):
                pass

            async def dispatch(
                self, *, event_type: str, title: str, message: str
            ) -> dict[str, bool]:
                sent.append((title, message))
                # Delivered by one provider: the sweep stamps only what got out.
                return {"test": True}

        monkeypatch.setattr(
            "app.services.notifications.dispatcher.NotificationDispatcher", _Dispatcher
        )
        await reminder_service.check_due_reminders(db_session)
        mine = [s for s in sent if s[0].endswith("Contrôle technique")]
        assert len(mine) == 1, sent
        assert mine[0][0].startswith("Inspection window open")
        assert f"Due date: {reminder['due_date']}" in mine[0][1]

        # Once only: the next sweep sends nothing for it.
        sent.clear()
        await reminder_service.check_due_reminders(db_session)
        assert not [s for s in sent if s[0].endswith("Contrôle technique")]
        db_session.expire_all()
        row = await db_session.get(Reminder, reminder["id"])
        assert row is not None and row.last_notified_at is not None

    async def test_no_window_notification_before_the_window(
        self, client, auth_headers, db_session, monkeypatch
    ):
        from app.services import reminder_service

        # Due in 200 days, so the window (six calendar months, 184 days at
        # most) is still ahead. Three and a half years back lands on the
        # window's first day now that it counts calendar months.
        first = _today() + relativedelta(days=200) - relativedelta(years=4)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        assert len(await _pending(client, auth_headers, vin)) == 1
        sent: list[str] = []

        class _Dispatcher:
            def __init__(self, _db):
                pass

            async def dispatch(
                self, *, event_type: str, title: str, message: str
            ) -> dict[str, bool]:
                sent.append(title)
                return {"test": True}

        monkeypatch.setattr(
            "app.services.notifications.dispatcher.NotificationDispatcher", _Dispatcher
        )
        await reminder_service.check_due_reminders(db_session)
        assert not [s for s in sent if s.endswith("Contrôle technique")]


async def _owner_country(db_session, user_id: int) -> str | None:
    user = await db_session.get(User, user_id)
    return user.country if user else None


class TestOwnerCountry:
    async def test_the_owner_country_applies_when_the_vehicle_has_none(
        self, client, auth_headers, db_session, test_user
    ):
        assert await _owner_country(db_session, test_user["id"]) is None
        vin = await _vehicle(
            client, auth_headers, country=None, first_registration=_first_cycle_registration()
        )
        assert await _pending(client, auth_headers, vin) == []
        try:
            r = await client.put("/api/auth/me", headers=auth_headers, json={"country": "DE"})
            assert r.status_code == 200, r.text
            mine = await _pending(client, auth_headers, vin)
            assert len(mine) == 1
            assert mine[0]["title"] == "Hauptuntersuchung (HU)"
            # Germany tests at three years, so at three and a half the first
            # one is past: the second cycle, due at five.
            first = date.fromisoformat(
                (await client.get(f"/api/vehicles/{vin}", headers=auth_headers)).json()[
                    "first_registration_date"
                ]
            )
            assert mine[0]["due_date"] == (first + relativedelta(years=5)).isoformat()
            assert mine[0]["rule"]["interval_months"] == 24
            r = await client.put("/api/auth/me", headers=auth_headers, json={"country": None})
            assert r.status_code == 200, r.text
            assert await _pending(client, auth_headers, vin) == []
        finally:
            await client.put("/api/auth/me", headers=auth_headers, json={"country": None})
            # The engine's rule on the shared user's other vehicles, if any,
            # was paused by the country reset above; nothing else to undo.
            await maintenance_service.reconcile_vehicle(db_session, vin)
