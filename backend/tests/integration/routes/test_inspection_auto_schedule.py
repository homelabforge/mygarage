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
from datetime import date, datetime, timedelta

import pytest
import pytest_asyncio
from dateutil.relativedelta import relativedelta
from httpx import AsyncClient
from sqlalchemy import delete, event, select, update

from app.models.maintenance_rule import MaintenanceRule
from app.models.reminder import Reminder
from app.models.reminder_pack import ReminderPack
from app.models.settings import Setting
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.country_profile import CountryProfile, InspectionSchedule
from app.services import inspection_schedule_service, maintenance_service
from app.services.country_profile_service import load_profile
from app.services.inspection_schedule_service import (
    INSPECTION_AUTO_SCHEDULE_SETTING,
    INSPECTION_SOURCE,
    INSPECTION_TYPE,
    RecordedTest,
    lead_days_for,
    sync_all,
    sync_vehicle,
)
from app.services.maintenance_service import NO_DUE_TARGET
from app.services.settings_service import SettingsService
from app.tasks import scheduled
from app.utils.household_time import household_today
from tests.integration.routes._json_backup import export_json, import_json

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


def _lead_days(country: str, due: date) -> int | None:
    """The profile's window for `due`, in days."""
    profile = load_profile(country)
    assert profile is not None and profile.inspection is not None
    return lead_days_for(profile.inspection, due)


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


async def _setting(db_session, key: str, value: str | None) -> str | None:
    """An instance setting written straight to the table, None dropping the row.
    Returns what it held before, so the test can put it back."""
    await db_session.rollback()
    row = await SettingsService.get(db_session, key)
    before = row.value if row is not None else None
    if value is None:
        await db_session.execute(delete(Setting).where(Setting.key == key))
    else:
        await SettingsService.set(db_session, key, value)
    await db_session.commit()
    return before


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
    client: AsyncClient, headers: dict, vin: str, *, on: date, result: str | None = "passed"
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
    client: AsyncClient,
    headers: dict,
    country: str,
    days: int,
    *,
    passed_due: date,
    passed_lead: int,
) -> None:
    """A failed visit five days ago, on a car of nine: the re-test is due `days`
    after it, then a pass two days ago puts the rule back on the yearly cycle,
    due on `passed_due` with `passed_lead` days of window before it.
    F-8: the day interval has to make it through the sync's RecurrenceSpec, or
    the sync fails and the reminder keeps the old cycle."""
    first = _today() - relativedelta(years=9)
    vin = await _vehicle(client, headers, country=country, first_registration=first)

    failed_on = _today() - relativedelta(days=5)
    await _inspection_visit(client, headers, vin, on=failed_on, result="failed")
    [mine] = await _pending(client, headers, vin)
    # The plan's date: the window after its own failure, so no offset.
    assert mine["due_date"] == (failed_on + timedelta(days=days)).isoformat()
    assert mine["anchor_kind"] == "service"
    assert mine["anchor_date"] == failed_on.isoformat()
    assert mine["retest"] is True
    assert mine["rule"]["interval_months"] is None
    assert mine["rule"]["interval_days"] == days
    assert mine["rule"]["lead_days"] is None
    assert mine["rule"]["due_offset_days"] is None

    # The pass has to clear the days, or every cycle after it stays a re-test.
    passed_on = _today() - relativedelta(days=2)
    await _inspection_visit(client, headers, vin, on=passed_on)
    [mine] = await _pending(client, headers, vin)
    assert mine["anchor_date"] == passed_on.isoformat()
    assert mine["due_date"] == passed_due.isoformat()
    assert mine["retest"] is False
    assert mine["rule"]["interval_days"] is None
    assert mine["rule"]["interval_months"] == 12
    assert mine["rule"]["lead_days"] == passed_lead


def _nl_grid() -> tuple[date, date, date]:
    """The Dutch petrol car that turns 8 in 20 days: its first registration,
    its six-year APK and its eight-year one, chained like the walk."""
    first = _today() + relativedelta(days=20) - relativedelta(years=8)
    grid6 = first + relativedelta(years=4) + relativedelta(years=2)
    grid8 = grid6 + relativedelta(years=2)
    return first, grid6, grid8


def _failed_on() -> date:
    """Ten days ago: inside the eight-year APK's two-month window."""
    return _today() - relativedelta(days=10)


async def _young_nl_car(client: AsyncClient, headers: dict, first: date) -> tuple[str, dict]:
    """A Dutch petrol car first registered on `first`, nothing logged: the VIN
    and its pending APK."""
    vin = await _vehicle(
        client, headers, country="NL", first_registration=first, fuel_type="gasoline"
    )
    (pending,) = await _pending(client, headers, vin)
    return vin, pending


async def _edit_vehicle(client: AsyncClient, headers: dict, vin: str, **fields) -> None:
    """A vehicle PUT of `fields`, which runs the vehicle's inspection hook."""
    await _put(client, headers, f"/api/vehicles/{vin}", fields)


async def _nl_car(client: AsyncClient, headers: dict, *, x1: bool = True) -> str:
    """The Dutch car of `_nl_grid` with its six-year APK passed and logged.

    Its X.1 still says the six-year date, so the app knows that pass renewed
    it and grid8 is a known expiry. Without one the pass is only an estimate
    and the next APK counts from itself (R1-H1).
    """
    first, grid6, _grid8 = _nl_grid()
    extra = {"inspection_due_date": grid6.isoformat()} if x1 else {}
    vin = await _vehicle(
        client, headers, country="NL", first_registration=first, fuel_type="gasoline", **extra
    )
    await _inspection_visit(client, headers, vin, on=grid6)
    return vin


async def _nl_failed(client: AsyncClient, headers: dict, db_session) -> tuple[str, int, dict, int]:
    """The Dutch car whose eight-year APK failed on `_failed_on()`: still due
    `grid8`, with the pair bound to the failed day.

    Returns the VIN, the rule id, the pending reminder and the failed line item.
    """
    _first, _grid6, grid8 = _nl_grid()
    failed_on = _failed_on()
    vin = await _nl_car(client, headers)
    visit = await _inspection_visit(client, headers, vin, on=failed_on, result="failed")
    (pending,) = await _pending(client, headers, vin)
    assert pending["due_date"] == grid8.isoformat()
    assert pending["anchor_date"] == failed_on.isoformat()
    assert pending["retest"] is True
    rule_id = pending["rule"]["id"]
    assert await _pair(db_session, rule_id) == (
        (grid8 - (failed_on + relativedelta(months=12))).days,
        failed_on,
    )
    return vin, rule_id, pending, visit["line_items"][0]["id"]


async def _french_retest(client: AsyncClient, headers: dict, *, on: date) -> tuple[str, dict]:
    """A French car of eleven whose CT failed on `on`: its re-test reminder."""
    first = _today() - relativedelta(years=11, months=1)
    vin = await _vehicle(client, headers, first_registration=first)
    await _inspection_visit(client, headers, vin, on=on, result="failed")
    (retest,) = await _pending(client, headers, vin)
    assert retest["due_date"] == (on + relativedelta(months=2)).isoformat()
    assert retest["retest"] is True
    assert retest["rule"]["interval_months"] == 2
    return vin, retest


async def _inspection_reminders(
    client: AsyncClient, headers: dict, vin: str, status: str
) -> list[dict]:
    """The vehicle's inspection reminders in `status`, whoever's rule they're on."""
    return [
        x
        for x in await _reminders(client, headers, vin, status)
        if x["maintenance_type"] == INSPECTION_TYPE
    ]


async def _mark_done(
    client: AsyncClient, headers: dict, vin: str, reminder_id: int, on: date
) -> dict:
    """Tick the reminder off on `on` with no service record; the response body."""
    r = await client.post(
        f"/api/vehicles/{vin}/reminders/{reminder_id}/complete",
        headers=headers,
        json={"mode": "mark_only", "completed_date": on.isoformat()},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _reconcile(client: AsyncClient, headers: dict, vin: str) -> None:
    r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=headers)
    assert r.status_code == 200, r.text


async def _restore(client: AsyncClient, headers: dict, db_session, vin: str, backup: dict) -> None:
    """The JSON backup restored onto a rule-free target.

    The vehicle's reminders and rules go first, committed: the import's lock
    can't open on a connection already in a transaction, and a vehicle that
    still has a rule skips the whole family.
    """
    await db_session.execute(delete(Reminder).where(Reminder.vin == vin))
    await db_session.execute(delete(MaintenanceRule).where(MaintenanceRule.vin == vin))
    await db_session.commit()
    body = await import_json(client, headers, vin, backup)
    assert body["maintenance_rules"]["success_count"] == 1
    assert body["maintenance_rules"]["skipped_count"] == 0


def _without_retest(backup: dict) -> dict:
    """The backup as an older release wrote it: no reminder carries `retest`."""
    rules = [
        {
            **rule,
            "reminders": [
                {k: v for k, v in reminder.items() if k != "retest"}
                for reminder in rule["reminders"]
            ],
        }
        for rule in backup["maintenance_rules"]
    ]
    return {**backup, "maintenance_rules": rules}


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
        # Nothing says what it answered, so it counts from itself: no offset.
        assert mine[0]["due_date"] == (_today() + relativedelta(months=12)).isoformat()
        assert mine[0]["rule"]["due_offset_days"] is None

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
        assert mine[0]["retest"] is True
        # Six months of window before a two-month re-test is just noise.
        assert mine[0]["rule"]["lead_days"] is None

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
        # The pass two days ago is inside today's anniversary window, so it
        # answers today's and the next one is a year out (L8), not a year after it.
        due = _today() + relativedelta(months=12)
        await _assert_day_counted_retest(
            client,
            auth_headers,
            "PT",
            30,
            passed_due=due,
            passed_lead=(due - (due - relativedelta(months=3))).days,
        )

    async def test_a_failed_luxembourg_inspection_is_due_again_within_four_weeks(
        self, client, auth_headers
    ):
        # Nothing known before the failure, so the pass counts from itself.
        await _assert_day_counted_retest(
            client,
            auth_headers,
            "LU",
            28,
            passed_due=_today() - relativedelta(days=2) + relativedelta(months=12),
            passed_lead=56,
        )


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
        # An engine-issued name follows the country back, on the rule too.
        assert again["title"] == again["rule"]["title"] == "Contrôle technique"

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

    # F-6: the engine writes down why it paused its rule, and any sync that finds
    # the cause gone wakes it. A type or fuel edit passes no force_reactivate,
    # so an owner's stop (no reason) stays stopped through all of it. The Dutch
    # profile has no motorcycle schedule, and no schedule for fuel "other".
    # Each stop test runs an engine-paused control car through the same edits,
    # and that one has to wake, or the test proves nothing.

    async def test_a_type_with_no_schedule_pauses_and_the_correction_resumes(
        self, client, auth_headers, db_session
    ):
        first = _first_cycle_registration()
        vin, before = await _young_nl_car(client, auth_headers, first)
        rule_id = before["rule"]["id"]
        # Petrol: the first APK at four, counted from the registration.
        assert before["due_date"] == (first + relativedelta(years=4)).isoformat()

        await _edit_vehicle(client, auth_headers, vin, vehicle_type="Motorcycle")
        assert await _pending(client, auth_headers, vin) == []
        assert (await _rule_row(db_session, rule_id)).is_active is False
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

        await _edit_vehicle(client, auth_headers, vin, vehicle_type="Car")
        (after,) = await _pending(client, auth_headers, vin)
        assert after["rule"]["id"] == rule_id
        assert after["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert after["rule"]["interval_months"] == 48
        assert (await _rule_row(db_session, rule_id)).is_active is True
        assert await _pause_reason(db_session, rule_id) is None

    async def test_a_release_that_adds_a_schedule_wakes_the_pause(
        self, client, auth_headers, db_session, monkeypatch
    ):
        first = _first_cycle_registration()
        vin, before = await _young_nl_car(client, auth_headers, first)
        rule_id = before["rule"]["id"]
        await _edit_vehicle(client, auth_headers, vin, vehicle_type="Motorcycle")
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

        real = inspection_schedule_service.schedule_for

        def with_motorcycles(
            profile: CountryProfile,
            vehicle_type: str | None,
            fuel_type: str | None = None,
            fuel_type_secondary: str | None = None,
        ) -> InspectionSchedule | None:
            # The release: Dutch motorcycles get the car's APK.
            if vehicle_type == "Motorcycle":
                vehicle_type = "Car"
            return real(profile, vehicle_type, fuel_type, fuel_type_secondary)

        monkeypatch.setattr(inspection_schedule_service, "schedule_for", with_motorcycles)
        await sync_all(db_session)
        (woken,) = await _pending(client, auth_headers, vin)
        assert woken["rule"]["id"] == rule_id
        assert woken["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert (await _rule_row(db_session, rule_id)).is_active is True
        assert await _pause_reason(db_session, rule_id) is None

    async def test_a_dismissal_survives_car_to_motorcycle_to_car(
        self, client, auth_headers, db_session
    ):
        first = _first_cycle_registration()
        vin, reminder = await _young_nl_car(client, auth_headers, first)
        rule_id = reminder["rule"]["id"]
        await _dismiss(client, auth_headers, vin, reminder["id"])
        control, _control_pending = await _young_nl_car(client, auth_headers, first)

        for vehicle_type in ("Motorcycle", "Car"):
            await _edit_vehicle(client, auth_headers, vin, vehicle_type=vehicle_type)
            await _edit_vehicle(client, auth_headers, control, vehicle_type=vehicle_type)

        assert await _pending(client, auth_headers, vin) == []
        assert (await _rule_row(db_session, rule_id)).is_active is False
        # The engine never claimed the owner's stop, not even while it had no schedule.
        assert await _pause_reason(db_session, rule_id) is None
        (woken,) = await _pending(client, auth_headers, control)
        assert woken["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert woken["rule"]["is_active"] is True

    async def test_an_owner_switching_a_paused_rule_off_keeps_it_off(
        self, client, auth_headers, db_session
    ):
        first = _first_cycle_registration()
        vin, reminder = await _young_nl_car(client, auth_headers, first)
        rule_id = reminder["rule"]["id"]
        control, _control_pending = await _young_nl_car(client, auth_headers, first)
        for car in (vin, control):
            await _edit_vehicle(client, auth_headers, car, vehicle_type="Motorcycle")
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

        # The owner's own switch-off: it's their stop now, not the engine's pause.
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"is_active": False},
        )
        assert body["is_active"] is False
        assert await _pause_reason(db_session, rule_id) is None

        for car in (vin, control):
            await _edit_vehicle(client, auth_headers, car, vehicle_type="Car")
        assert await _pending(client, auth_headers, vin) == []
        assert (await _rule_row(db_session, rule_id)).is_active is False
        (woken,) = await _pending(client, auth_headers, control)
        assert woken["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert woken["rule"]["is_active"] is True

    async def test_a_fuel_change_keeps_a_dismissed_reminder_dismissed(
        self, client, auth_headers, db_session
    ):
        first = _first_cycle_registration()
        vin, reminder = await _young_nl_car(client, auth_headers, first)
        rule_id = reminder["rule"]["id"]
        await _dismiss(client, auth_headers, vin, reminder["id"])
        await _edit_vehicle(client, auth_headers, vin, fuel_type="diesel")
        assert await _pending(client, auth_headers, vin) == []

        # The control car's fuel has no schedule, so the engine pauses it. Both
        # cars then go back to diesel: only the engine's pause wakes.
        control, _control_pending = await _young_nl_car(client, auth_headers, first)
        for car in (vin, control):
            await _edit_vehicle(client, auth_headers, car, fuel_type="other")
        assert await _pending(client, auth_headers, control) == []
        (control_rule,) = await _rules(db_session, control)
        assert await _pause_reason(db_session, control_rule.id) == "no_schedule"
        for car in (vin, control):
            await _edit_vehicle(client, auth_headers, car, fuel_type="diesel")

        assert await _pending(client, auth_headers, vin) == []
        assert (await _rule_row(db_session, rule_id)).is_active is False
        assert await _pause_reason(db_session, rule_id) is None
        # Diesel: the first APK was due at three, so yearly from there.
        (woken,) = await _pending(client, auth_headers, control)
        assert woken["anchor_date"] == (first + relativedelta(years=3)).isoformat()
        assert woken["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert woken["rule"]["interval_months"] == 12
        assert woken["rule"]["is_active"] is True

    async def test_an_engine_pause_takes_the_latest_reason(self, client, auth_headers, db_session):
        first = _first_cycle_registration()
        vin, reminder = await _young_nl_car(client, auth_headers, first)
        rule_id = reminder["rule"]["id"]
        await _edit_vehicle(client, auth_headers, vin, vehicle_type="Motorcycle")
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

        r = await client.post(
            f"/api/vehicles/{vin}/archive",
            headers=auth_headers,
            json={"reason": "Other", "visible": True},
        )
        assert r.status_code == 200, r.text
        assert await _pause_reason(db_session, rule_id) == "archived"
        # Unarchived, it's still a motorcycle the profile has no schedule for.
        r = await client.post(f"/api/vehicles/{vin}/unarchive", headers=auth_headers)
        assert r.status_code == 200, r.text
        assert await _pending(client, auth_headers, vin) == []
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

        # Same reason again, as every daily sync finds it: nothing to write.
        db_session.expire_all()
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        outcome = await sync_vehicle(db_session, vehicle)
        assert (outcome.action, outcome.reason) == ("skipped", "no_schedule")
        await db_session.rollback()

    async def test_a_sync_clears_a_reason_left_on_an_active_rule(
        self, client, auth_headers, db_session
    ):
        """Every sync that schedules clears it, not only a wake. An import can
        leave one on an active rule when its own sync can't schedule."""
        first = _first_cycle_registration()
        vin, before = await _young_nl_car(client, auth_headers, first)
        rule_id = before["rule"]["id"]
        rule = await _rule_row(db_session, rule_id)
        rule.inspection_pause_reason = "no_schedule"
        await db_session.commit()

        await _reconcile(client, auth_headers, vin)
        assert await _pause_reason(db_session, rule_id) is None
        assert (await _rule_row(db_session, rule_id)).is_active is True
        (after,) = await _pending(client, auth_headers, vin)
        assert (after["id"], after["due_date"]) == (
            before["id"],
            (first + relativedelta(years=4)).isoformat(),
        )

    async def test_stopping_the_repeat_on_a_paused_rule_is_the_owners_stop(
        self, client, auth_headers, db_session
    ):
        """API only, since the form sends no repeat only on an active rule. A
        "don't repeat" on the engine-paused rule's dismissed reminder makes the
        stop the owner's, so setting the type back doesn't wake it."""
        first = _first_cycle_registration()
        vin, reminder = await _young_nl_car(client, auth_headers, first)
        rule_id = reminder["rule"]["id"]
        control, _control_pending = await _young_nl_car(client, auth_headers, first)
        for car in (vin, control):
            await _edit_vehicle(client, auth_headers, car, vehicle_type="Motorcycle")
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{reminder['id']}",
            {"recurrence": None},
        )
        assert body["status"] == "dismissed"
        assert await _pause_reason(db_session, rule_id) is None

        for car in (vin, control):
            await _edit_vehicle(client, auth_headers, car, vehicle_type="Car")
        assert await _pending(client, auth_headers, vin) == []
        assert (await _rule_row(db_session, rule_id)).is_active is False
        (woken,) = await _pending(client, auth_headers, control)
        assert woken["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert woken["rule"]["is_active"] is True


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

    async def test_auto_archiving_pauses_and_unarchiving_resumes(
        self, client, auth_headers, db_session, test_sessionmaker, monkeypatch
    ):
        """The daily auto-archive pauses the engine like the archive routes do.
        The daily sync skips archived vehicles, so nothing else would."""
        first = _first_cycle_registration()
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (before,) = await _pending(client, auth_headers, vin)
        rule_id = before["rule"]["id"]
        # Quiet since 2001, against a cutoff of 2002 that no other vehicle in
        # the shared database is that quiet for.
        quiet = datetime(2001, 1, 1)
        await db_session.execute(
            update(Vehicle).where(Vehicle.vin == vin).values(created_at=quiet, updated_at=quiet)
        )
        await db_session.commit()
        days = (_today() - date(2002, 1, 1)).days
        monkeypatch.setattr(scheduled, "AsyncSessionLocal", test_sessionmaker)
        previous = await _setting(db_session, "auto_archive_inactive_days", str(days))
        try:
            await scheduled.auto_archive_inactive_vehicles()
        finally:
            await _setting(db_session, "auto_archive_inactive_days", previous)

        archived_at = await db_session.scalar(select(Vehicle.archived_at).where(Vehicle.vin == vin))
        assert archived_at is not None
        assert await _pending(client, auth_headers, vin) == []
        assert (await _rule_row(db_session, rule_id)).is_active is False
        assert await _pause_reason(db_session, rule_id) == "archived"

        r = await client.post(f"/api/vehicles/{vin}/unarchive", headers=auth_headers)
        assert r.status_code == 200, r.text
        (back,) = await _pending(client, auth_headers, vin)
        assert back["rule"]["id"] == rule_id
        assert back["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert (await _rule_row(db_session, rule_id)).is_active is True
        assert await _pause_reason(db_session, rule_id) is None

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

    async def test_renaming_the_rule_keeps_it_the_engines(self, client, auth_headers, db_session):
        # Jamey's ruling: a rename stays automatic, and the sync keeps the name.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        r = await client.put(
            f"/api/vehicles/{vin}/maintenance-rules/{rule.id}",
            headers=auth_headers,
            json={"title": "CT chez Dupont"},
        )
        assert r.status_code == 200, r.text
        rule = await self._reconcile_and_restart(client, auth_headers, vin, db_session)
        assert (rule.source, rule.title, rule.interval_months) == (
            INSPECTION_SOURCE,
            "CT chez Dupont",
            24,
        )
        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["title"] == "CT chez Dupont"

    async def test_a_form_rename_stays_automatic_and_follows_the_law(
        self, client, auth_headers, db_session
    ):
        # Jamey's ruling: the form re-sends what it loaded, only the title moved.
        # A Spanish car turning 10 inside its window: still the engine's, so the
        # next ITV steps down to yearly from the expiry (L4, D1), name and all.
        first = _today() + timedelta(days=20) - relativedelta(years=10)
        expiry = first + relativedelta(years=10)
        vin = await _vehicle(client, auth_headers, country="ES", first_registration=first)
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["due_date"], pending["rule"]["interval_months"]) == (
            expiry.isoformat(),
            24,
        )
        rule_id = pending["rule"]["id"]
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("ITV del Seat", 24),
        )
        assert (body["title"], body["source"], body["due_date"]) == (
            "ITV del Seat",
            INSPECTION_SOURCE,
            expiry.isoformat(),
        )
        await sync_all(db_session)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.title) == (INSPECTION_SOURCE, "ITV del Seat")

        await _inspection_visit(client, auth_headers, vin, on=_today())
        await sync_all(db_session)
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["title"], mine["due_date"]) == (
            "ITV del Seat",
            (expiry + relativedelta(years=1)).isoformat(),
        )
        assert mine["rule"]["interval_months"] == 12
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.title) == (INSPECTION_SOURCE, "ITV del Seat")

    async def test_a_custom_title_survives_a_country_change(self, client, auth_headers, db_session):
        # The dates follow the new country; the owner's name stays.
        first = _today() - relativedelta(years=6, months=6)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"title": "CT de la Clio"},
        )
        for country, due, months in (
            ("LU", first + relativedelta(years=7), 12),
            ("FR", first + relativedelta(years=8), 24),
        ):
            r = await client.put(
                f"/api/vehicles/{vin}",
                headers=auth_headers,
                json={"registration_country": country},
            )
            assert r.status_code == 200, r.text
            (mine,) = await _pending(client, auth_headers, vin)
            assert (mine["title"], mine["due_date"], mine["rule"]["interval_months"]) == (
                "CT de la Clio",
                due.isoformat(),
                months,
            )
            rule = await _rule_row(db_session, rule_id)
            assert (rule.source, rule.title) == (INSPECTION_SOURCE, "CT de la Clio")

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
        # Still the engine's, pair and all: a rename is no takeover.
        assert body["rule"]["source"] == INSPECTION_SOURCE
        assert (body["rule"]["due_offset_days"], body["rule"]["due_offset_anchor_date"]) == (
            30,
            anchor.isoformat(),
        )
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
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
        assert (body["rule"]["source"], body["rule"]["title"]) == (INSPECTION_SOURCE, "My CT")
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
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
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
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
        assert renamed["rule"]["source"] == INSPECTION_SOURCE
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
        assert (mine["title"], mine["source"]) == ("My CT", INSPECTION_SOURCE)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months, rule.title) == (
            INSPECTION_SOURCE,
            True,
            24,
            "My CT",
        )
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

    async def test_retyping_a_renamed_rule_keeps_the_date_once(
        self, client, auth_headers, db_session
    ):
        today = _today()
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=today)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        renamed = await _put(client, auth_headers, url, {"title": "My CT"})
        assert renamed["due_date"] == pending["due_date"]
        assert renamed["rule"]["source"] == INSPECTION_SOURCE
        assert await _pair(db_session, rule_id) == (30, today)

        # Still the engine's, so the retype is the takeover and keeps its date (D9a).
        body = await _put(client, auth_headers, url, {"maintenance_type": "emissions_test"})
        assert (body["maintenance_type"], body["anchor_kind"], body["anchor_date"]) == (
            "emissions_test",
            "baseline",
            today.isoformat(),
        )
        assert body["due_date"] == pending["due_date"]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type) == ("manual", "emissions_test")
        assert await _pair(db_session, rule_id) == (30, today)

        # The owner's now: another retype is no takeover, and drops the kept date.
        body = await _put(client, auth_headers, url, {"maintenance_type": "brake_fluid"})
        assert body["due_date"] == (today + relativedelta(months=24)).isoformat()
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
                assert renamed["rule"]["source"] == INSPECTION_SOURCE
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
        # The engine's own 24 months after its sync: still the engine's (N-2).
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, True)
        assert await _pair(db_session, rule_id) == (None, None)

    @pytest.mark.parametrize("case", ["dismissed", "stopped", "renamed_then_stopped"])
    async def test_a_switch_on_the_engine_cannot_schedule_counts_plainly(
        self, case, client, auth_headers, db_session, test_user
    ):
        # The preference is off, so the switch-on's sync pauses instead: the
        # owner's then (OT), on the regular cycle, keeping the date it showed.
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
                source, pair = "manual", (None, None)
            else:
                if case == "renamed_then_stopped":
                    renamed = await _put(client, auth_headers, url, {"title": "My CT"})
                    assert renamed["due_date"] == kept
                    assert renamed["rule"]["source"] == INSPECTION_SOURCE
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
                # The kept date stays, so the pair holds it on the regular cycle.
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
        on = _today()
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        # A retype makes it the owner's with its date kept, from a baseline
        # today; a rename would leave it the engine's.
        retyped = await _put(client, auth_headers, url, {"maintenance_type": "emissions_test"})
        assert retyped["due_date"] == pending["due_date"]
        assert retyped["rule"]["source"] == "manual"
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

    @pytest.mark.parametrize("done_today", [False, True])
    async def test_a_pack_previews_and_applies_one_kept_date(
        self, client, auth_headers, db_session, done_today
    ):
        # R1-H5, R1-M1. Codex took a French re-test over with a rename, which
        # keeps it the engine's now. A retype onto an oil change logged today
        # keeps a pair bound to today just the same. Only "done today" ends it.
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        kept = first + relativedelta(years=12)
        assert engine["due_date"] == kept.isoformat()
        rule_id = engine["rule"]["id"]
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": _today().isoformat(),
                "line_items": [
                    {"description": "Oil change", "maintenance_type": "engine_oil_filter"}
                ],
            },
        )
        assert r.status_code == 201, r.text
        url = f"/api/vehicles/{vin}/maintenance-rules/{rule_id}"
        body = await _put(client, auth_headers, url, {"maintenance_type": "engine_oil_filter"})
        assert (body["source"], body["interval_months"]) == ("manual", 24)
        plain = _today() + relativedelta(months=24)
        pair = ((kept - plain).days, _today())
        assert await _pair(db_session, rule_id) == pair

        expected, after = (plain, (None, None)) if done_today else (kept, pair)
        body: dict = {"pack_id": "oil_and_filter"}
        if done_today:
            body["anchors"] = {"oil_filter": {"done_today": True}}
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/apply-pack/preview", headers=auth_headers, json=body
        )
        assert r.status_code == 200, r.text
        (item,) = [i for i in r.json()["items"] if i["key"] == "oil_filter"]
        assert item["due_date"] == expected.isoformat()
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
        )
        assert r.status_code == 201, r.text
        (oil,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ]
        assert oil["due_date"] == expected.isoformat()
        assert await _pair(db_session, rule_id) == after

    @pytest.mark.parametrize("start", ["baseline", "service", "completion"])
    async def test_a_pack_picking_a_same_day_service_previews_what_it_applies(
        self, client, auth_headers, db_session, start
    ):
        # R1-M1 residual. Retyped onto an oil change, the kept date sits on a
        # baseline today (no typed one) or on today's typed one. The pack picks
        # another untyped service from today: apply types it, and a new event
        # ends the kept date. The preview has to say so too. A bare completion
        # (a restored anchor has no line item) is that service found again, so
        # the date stays.
        typed_first = start == "service"
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        kept = first + relativedelta(years=12)
        rule_id = engine["rule"]["id"]
        if typed_first:
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={
                    "date": _today().isoformat(),
                    "line_items": [
                        {"description": "Oil change", "maintenance_type": "engine_oil_filter"}
                    ],
                },
            )
            assert r.status_code == 201, r.text
        url = f"/api/vehicles/{vin}/maintenance-rules/{rule_id}"
        await _put(client, auth_headers, url, {"maintenance_type": "engine_oil_filter"})
        plain = _today() + relativedelta(months=24)
        assert await _pair(db_session, rule_id) == ((kept - plain).days, _today())
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        kind = "service" if typed_first else "baseline"
        assert (mine["anchor_kind"], mine["due_date"]) == (kind, kept.isoformat())
        if start == "completion":
            row = await db_session.get(Reminder, mine["id"])
            assert row is not None
            row.anchor_kind = "completion"
            await db_session.commit()

        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={"date": _today().isoformat(), "line_items": [{"description": "Shop work"}]},
        )
        assert r.status_code == 201, r.text
        (untyped,) = r.json()["line_items"]
        assert untyped["maintenance_type"] is None
        body = {
            "pack_id": "oil_and_filter",
            "anchors": {"oil_filter": {"line_item_id": untyped["id"]}},
        }
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/apply-pack/preview", headers=auth_headers, json=body
        )
        assert r.status_code == 200, r.text
        (item,) = [i for i in r.json()["items"] if i["key"] == "oil_filter"]
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
        )
        assert r.status_code == 201, r.text
        (oil,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ]
        ends = start != "completion"
        expected = plain if ends else kept
        assert (oil["line_item_id"], oil["due_date"]) == (untyped["id"], expected.isoformat())
        assert item["due_date"] == oil["due_date"]
        pair = (None, None) if ends else ((kept - plain).days, _today())
        assert await _pair(db_session, rule_id) == pair

    @pytest.mark.parametrize("car", ["fr_first_cycle", "nl_kept_expiry", "nl_same_day_pick"])
    async def test_a_pack_of_the_engines_own_rule_leaves_it_the_engines(
        self, client, auth_headers, db_session, car
    ):
        # N-2: a pack saved from the car's own reminders carries the engine's
        # first-cycle 48 months. Applied back it changes nothing, so the rule
        # stays the engine's and the next test still follows the law. The
        # Dutch car's early APK keeps its expiry through a pair, which stays,
        # even when the pack picks a second service from that day (R1-M1).
        if car == "fr_first_cycle":
            first = _today() - relativedelta(years=3, months=8)
            vin = await _vehicle(client, auth_headers, first_registration=first)
            (engine,) = await _pending(client, auth_headers, vin)
            assert engine["due_date"] == (first + relativedelta(years=4)).isoformat()
            months = 48
        else:
            first, _grid6, grid8 = _nl_grid()
            vin = await _vehicle(
                client,
                auth_headers,
                country="NL",
                first_registration=first,
                fuel_type="gasoline",
                inspection_due_date=grid8.isoformat(),
            )
            await _inspection_visit(client, auth_headers, vin, on=_today())
            (engine,) = await _pending(client, auth_headers, vin)
            months = (await _rule_row(db_session, engine["rule"]["id"])).interval_months
        rule_id = engine["rule"]["id"]
        assert (await _rule_row(db_session, rule_id)).interval_months == months
        pair = await _pair(db_session, rule_id)
        if car != "fr_first_cycle":
            assert pair == (20, _today())
        r = await client.post(
            "/api/reminder-packs",
            headers=auth_headers,
            json={"vin": vin, "name": f"Inspection {vin[-6:]}", "rule_ids": [rule_id]},
        )
        assert r.status_code == 201, r.text
        pack_id = r.json()["id"]
        (key,) = [i["key"] for i in r.json()["reminders"]]
        body: dict = {"pack_id": pack_id}
        if car == "nl_same_day_pick":
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={"date": _today().isoformat(), "line_items": [{"description": "Shop work"}]},
            )
            assert r.status_code == 201, r.text
            (picked,) = r.json()["line_items"]
            body["anchors"] = {key: {"line_item_id": picked["id"]}}
        try:
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack/preview",
                headers=auth_headers,
                json=body,
            )
            assert r.status_code == 200, r.text
            (item,) = r.json()["items"]
            assert (item["rule_action"], item["due_date"]) == ("reuse", engine["due_date"])
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await db_session.execute(delete(ReminderPack).where(ReminderPack.pack_id == pack_id))
            await db_session.commit()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months) == (INSPECTION_SOURCE, months)
        assert await _pair(db_session, rule_id) == pair
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"]) == (engine["id"], engine["due_date"])
        if car != "fr_first_cycle":
            return

        await _inspection_visit(client, auth_headers, vin, on=_today())
        (after,) = await _pending(client, auth_headers, vin)
        assert after["due_date"] == (_today() + relativedelta(years=2)).isoformat()
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

    @pytest.mark.parametrize(("months", "source"), [(48, INSPECTION_SOURCE), (12, "manual")])
    async def test_a_create_onto_the_engines_active_rule_takes_it_over_on_new_intervals(
        self, client, auth_headers, db_session, months, source
    ):
        first = _today() - relativedelta(years=3, months=8)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": engine["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": months},
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["id"] == engine["id"]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months) == (source, months)
        if source == INSPECTION_SOURCE:
            assert r.json()["due_date"] == engine["due_date"]

    @pytest.mark.parametrize("car", ["fr_first_cycle", "nl_kept_expiry"])
    async def test_a_create_with_its_own_start_on_the_engines_rule_logs_a_pass(
        self, client, auth_headers, db_session, car
    ):
        # C5 (I3): the owner's "last done" on the engine's own intervals is an
        # inspection the engine reads, a done row on that day, so the rule stays
        # the engine's and the law plans from it. France: two years after the
        # first cycle's test. The Dutch early APK keeps its expiry, as a visit would.
        if car == "fr_first_cycle":
            first = _today() - relativedelta(years=3, months=8)
            vin = await _vehicle(client, auth_headers, first_registration=first)
            mine, pair = _today() + relativedelta(months=24), (None, None)
        else:
            first, _grid6, grid8 = _nl_grid()
            vin = await _vehicle(
                client,
                auth_headers,
                country="NL",
                first_registration=first,
                fuel_type="gasoline",
                inspection_due_date=grid8.isoformat(),
            )
            # What `_inspection_visit(on=today)` gives this car (the P1 test's fixture).
            mine = _today() + relativedelta(months=12) + timedelta(days=20)
            pair = (20, _today())
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        stored = await _rule_row(db_session, rule_id)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": engine["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": stored.interval_months},
                "anchor": {"date": _today().isoformat()},
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["due_date"] == mine.isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert rule.source == INSPECTION_SOURCE
        assert await _pair(db_session, rule_id) == pair
        (done,) = await _inspection_reminders(client, auth_headers, vin, "done")
        assert (done["id"], done["completed_date"]) == (engine["id"], _today().isoformat())
        await _reconcile(client, auth_headers, vin)
        (still,) = await _pending(client, auth_headers, vin)
        assert still["due_date"] == mine.isoformat()

    @pytest.mark.parametrize(("months", "kept"), [(12, 12)])
    async def test_a_create_with_its_own_start_on_the_engines_rule_takes_it_over(
        self, client, auth_headers, db_session, months, kept
    ):
        # C8 (I4): twelve months the owner typed, with a "last done", make the
        # rule theirs, counted from that day.
        first = _today() - relativedelta(years=3, months=8)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        assert (await _rule_row(db_session, rule_id)).interval_months == 48
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": engine["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": months},
                "anchor": {"date": _today().isoformat()},
            },
        )
        assert r.status_code == 201, r.text
        mine = _today() + relativedelta(months=kept)
        assert r.json()["due_date"] == mine.isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == ("manual", kept, None)
        if months == 48:
            assert rule.lead_days == _lead_days("FR", mine)
        await _reconcile(client, auth_headers, vin)
        (still,) = await _reminders(client, auth_headers, vin, "pending")
        assert still["due_date"] == mine.isoformat()

    async def test_a_start_read_at_the_age_on_its_day_logs_a_pass(
        self, client, auth_headers, db_session
    ):
        # A Dutch petrol car of seven goes yearly, but the owner's last APK was
        # at six, which runs two years: the age on that day, not today's. The
        # engine reads it as a pass then and stays in charge (C5).
        first = _today() - relativedelta(years=7, months=2)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (engine,) = await _pending(client, auth_headers, vin)
        rule = await _rule_row(db_session, engine["rule"]["id"])
        done = _today() - relativedelta(months=3)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": engine["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": rule.interval_months},
                "anchor": {"date": done.isoformat()},
            },
        )
        assert r.status_code == 201, r.text
        mine = done + relativedelta(months=24)
        assert r.json()["due_date"] == mine.isoformat()
        rule = await _rule_row(db_session, engine["rule"]["id"])
        assert (rule.source, rule.interval_months, rule.lead_days) == (
            INSPECTION_SOURCE,
            24,
            _lead_days("NL", mine),
        )
        (logged,) = await _inspection_reminders(client, auth_headers, vin, "done")
        assert logged["completed_date"] == done.isoformat()

    async def test_a_start_with_the_window_before_its_due_date_logs_a_pass(
        self, client, auth_headers, db_session
    ):
        # Last done 2026-03-01 is due 2028-03-01, and that date's six months
        # hold a leap February (182 days) the start's don't (181). A pass the
        # engine reads, so the rule stays the engine's (C5).
        vin = await _vehicle(client, auth_headers, first_registration=date(2018, 1, 1))
        (engine,) = await _pending(client, auth_headers, vin)
        rule = await _rule_row(db_session, engine["rule"]["id"])
        done, mine = date(2026, 3, 1), date(2028, 3, 1)
        assert _lead_days("FR", mine) != _lead_days("FR", done)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": engine["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": rule.interval_months},
                "anchor": {"date": done.isoformat()},
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["due_date"] == mine.isoformat()
        rule = await _rule_row(db_session, engine["rule"]["id"])
        assert (rule.source, rule.interval_months, rule.lead_days) == (
            INSPECTION_SOURCE,
            24,
            _lead_days("FR", mine),
        )
        (logged,) = await _inspection_reminders(client, auth_headers, vin, "done")
        assert logged["completed_date"] == done.isoformat()

    @pytest.mark.parametrize(
        ("column", "value", "reason"),
        [
            ("first_registration_date", None, "no_first_registration_date"),
            ("registration_country", "US", "no_profile"),
            ("vehicle_type", "Trailer", "no_schedule"),
        ],
    )
    async def test_a_start_the_engine_cannot_plan_is_refused(
        self, client, auth_headers, db_session, column, value, reason
    ):
        # C9 (OT): no age, no profile or no schedule for the car, so the engine
        # can't read the start. A 422 naming what to add, and nothing written.
        # Written behind the API's back, so no sync tidies the rule first.
        first = _today() - relativedelta(years=3, months=8)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        setattr(vehicle, column, value)
        await db_session.commit()
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": engine["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 48},
                "anchor": {"date": _today().isoformat()},
            },
        )
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == maintenance_service.DATA_GAP_DETAILS[reason]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.is_active) == (INSPECTION_SOURCE, 48, True)
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"]) == (engine["id"], engine["due_date"])
        assert await _inspection_reminders(client, auth_headers, vin, "done") == []

    async def test_a_pack_done_today_on_the_engines_rule_logs_a_pass(
        self, client, auth_headers, db_session
    ):
        # P3 (I3): done today is a pass the engine reads, so the rule stays the
        # engine's: two years from today rather than the first cycle's four, and
        # the preview says so too. The pack sends the stored 48 (RQ), not the 24
        # it shows, or that would read as new intervals and take it over.
        first = _today() - relativedelta(years=3, months=8)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        r = await client.post(
            "/api/reminder-packs",
            headers=auth_headers,
            json={"vin": vin, "name": f"Inspection {vin[-6:]}", "rule_ids": [rule_id]},
        )
        assert r.status_code == 201, r.text
        pack_id = r.json()["id"]
        (key,) = [i["key"] for i in r.json()["reminders"]]
        assert r.json()["reminders"][0]["interval_months"] == 48
        mine = _today() + relativedelta(months=24)
        try:
            body = {"pack_id": pack_id, "anchors": {key: {"done_today": True}}}
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack/preview",
                headers=auth_headers,
                json=body,
            )
            assert r.status_code == 200, r.text
            (item,) = r.json()["items"]
            assert (item["interval_months"], item["interval_days"], item["due_date"]) == (
                24,
                None,
                mine.isoformat(),
            )
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await db_session.execute(delete(ReminderPack).where(ReminderPack.pack_id == pack_id))
            await db_session.commit()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            24,
            None,
        )
        assert rule.lead_days == _lead_days("FR", mine)
        (logged,) = await _inspection_reminders(client, auth_headers, vin, "done")
        assert (logged["id"], logged["completed_date"]) == (engine["id"], _today().isoformat())
        await _reconcile(client, auth_headers, vin)
        (kept,) = await _reminders(client, auth_headers, vin, "pending")
        assert kept["due_date"] == mine.isoformat()

    async def test_a_pack_done_today_counts_the_age_today(self, client, auth_headers, db_session):
        # A Dutch petrol car of six goes two-yearly, and yearly from seven,
        # which its pending APK is past: done today counts the age today.
        first = _today() - relativedelta(years=6, months=10)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (engine,) = await _pending(client, auth_headers, vin)
        assert date.fromisoformat(engine["due_date"]) >= first + relativedelta(years=7)
        rule_id = engine["rule"]["id"]
        r = await client.post(
            "/api/reminder-packs",
            headers=auth_headers,
            json={"vin": vin, "name": f"APK {vin[-6:]}", "rule_ids": [rule_id]},
        )
        assert r.status_code == 201, r.text
        pack_id = r.json()["id"]
        (key,) = [i["key"] for i in r.json()["reminders"]]
        mine = _today() + relativedelta(months=24)
        try:
            body = {"pack_id": pack_id, "anchors": {key: {"done_today": True}}}
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack/preview",
                headers=auth_headers,
                json=body,
            )
            assert r.status_code == 200, r.text
            (item,) = r.json()["items"]
            assert (item["interval_months"], item["due_date"]) == (24, mine.isoformat())
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await db_session.execute(delete(ReminderPack).where(ReminderPack.pack_id == pack_id))
            await db_session.commit()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.lead_days) == (
            INSPECTION_SOURCE,
            24,
            _lead_days("NL", mine),
        )

    async def test_a_pack_done_today_with_a_typed_interval_keeps_it(
        self, client, auth_headers, db_session
    ):
        # The control: twelve months typed in the dialog are the person's own.
        first = _today() - relativedelta(years=3, months=8)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        r = await client.post(
            "/api/reminder-packs",
            headers=auth_headers,
            json={"vin": vin, "name": f"Inspection {vin[-6:]}", "rule_ids": [rule_id]},
        )
        assert r.status_code == 201, r.text
        pack_id = r.json()["id"]
        (key,) = [i["key"] for i in r.json()["reminders"]]
        mine = _today() + relativedelta(months=12)
        try:
            body = {
                "pack_id": pack_id,
                "anchors": {key: {"done_today": True}},
                "overrides": {key: {"interval_months": 12}},
            }
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack/preview",
                headers=auth_headers,
                json=body,
            )
            assert r.status_code == 200, r.text
            (item,) = r.json()["items"]
            assert (item["interval_months"], item["due_date"]) == (12, mine.isoformat())
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await db_session.execute(delete(ReminderPack).where(ReminderPack.pack_id == pack_id))
            await db_session.commit()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == ("pack", 12, None)
        (kept,) = await _reminders(client, auth_headers, vin, "pending")
        assert kept["due_date"] == mine.isoformat()

    @pytest.mark.parametrize("country", ["FR", "PT", "LU"])
    async def test_a_start_on_a_retest_logs_a_pass_onto_the_regular_cycle(
        self, client, auth_headers, db_session, country
    ):
        # C5: a start on the re-test's own window is the re-test passed (D-F),
        # so the engine goes back to the regular cycle and keeps the rule. All
        # three cars are past the age it settles: two years in France, yearly
        # otherwise. Portugal's next anniversary is today + 12 as well.
        failed = _today() - timedelta(days=5)
        if country == "FR":
            vin, retest = await _french_retest(client, auth_headers, on=failed)
            regular = 24
        else:
            first = _today() - relativedelta(years=9)
            vin = await _vehicle(client, auth_headers, country=country, first_registration=first)
            await _inspection_visit(client, auth_headers, vin, on=failed, result="failed")
            (retest,) = await _pending(client, auth_headers, vin)
            regular = 12
        assert retest["retest"] is True
        rule_id = retest["rule"]["id"]
        engine = await _rule_row(db_session, rule_id)
        window = {"interval_months": engine.interval_months, "interval_days": engine.interval_days}
        assert (
            window
            == {
                "FR": {"interval_months": 2, "interval_days": None},
                "PT": {"interval_months": None, "interval_days": 30},
                "LU": {"interval_months": None, "interval_days": 28},
            }[country]
        )
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": retest["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {k: v for k, v in window.items() if v is not None},
                "anchor": {"date": _today().isoformat()},
            },
        )
        assert r.status_code == 201, r.text
        mine = _today() + relativedelta(months=regular)
        assert (r.json()["due_date"], r.json()["retest"]) == (mine.isoformat(), False)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            regular,
            None,
        )
        assert rule.lead_days == _lead_days(country, mine)

    async def test_a_stopped_retest_with_the_owners_date_gets_the_regular_cycle(
        self, client, auth_headers, db_session
    ):
        # R2-H1's one-off takeover keeps the owner's date, and the re-test's two
        # months don't come along: the cycle at the car's age on that date.
        vin, retest = await _french_retest(client, auth_headers, on=_today() - timedelta(days=5))
        rule_id = retest["rule"]["id"]
        # Fixed so its six months hold a leap February the date two years on
        # doesn't (182 days, not 181): the window is this date's.
        mine = date(2028, 3, 1)
        assert _lead_days("FR", mine) != _lead_days("FR", mine + relativedelta(years=2))
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            self._stop_form(retest, mine.isoformat()),
        )
        assert (body["due_date"], body["rule"]["is_active"]) == (mine.isoformat(), False)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == ("manual", 24, None)
        assert rule.lead_days == _lead_days("FR", mine)

    async def test_a_retype_with_a_stop_and_a_date_keeps_the_intervals(
        self, client, auth_headers, db_session
    ):
        # F-3: retyped to an oil change in the same save, it's not an inspection
        # anymore, so no inspection cycle lands on it. It keeps what it had.
        first = _today() - relativedelta(years=3, months=8)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        engine = await _rule_row(db_session, rule_id)
        had = (engine.interval_months, engine.interval_days, engine.lead_days)
        assert had[0] == 48
        mine = (_today() + relativedelta(months=9)).isoformat()
        form = self._stop_form(pending, mine) | {"maintenance_type": "oil_change"}
        body = await _put(
            client, auth_headers, f"/api/vehicles/{vin}/reminders/{pending['id']}", form
        )
        # F9: the owner's date, not the one the retype's re-anchor counted.
        assert body["due_date"] == mine
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type, rule.is_active) == (
            "manual",
            "oil_change",
            False,
        )
        assert (rule.interval_months, rule.interval_days, rule.lead_days) == had

    @pytest.mark.parametrize("retest", [False, True])
    async def test_a_pack_switching_a_stopped_engine_rule_on_keeps_its_date(
        self, client, auth_headers, db_session, retest
    ):
        # P5 (I2): a pack reactivating the engine's stopped rule on its own
        # intervals syncs first, so the rule stays the engine's on its own
        # cycle (the first four years, or the re-test's two months), and the
        # date it showed stays: neither a cycle early nor a re-test two years late.
        if retest:
            vin, pending = await _french_retest(
                client, auth_headers, on=_today() - timedelta(days=5)
            )
        else:
            first = _today() - relativedelta(years=3, months=8)
            vin = await _vehicle(client, auth_headers, first_registration=first)
            (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        # Saved while it's on (a stopped rule can't be), then stopped.
        r = await client.post(
            "/api/reminder-packs",
            headers=auth_headers,
            json={"vin": vin, "name": f"Inspection {vin[-6:]}", "rule_ids": [rule_id]},
        )
        assert r.status_code == 201, r.text
        pack_id = r.json()["id"]
        try:
            url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
            await _put(client, auth_headers, url, self._stop_form(pending, pending["due_date"]))
            assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack/preview",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 200, r.text
            # The preview shows what the apply does (R1-M1).
            (item,) = r.json()["items"]
            assert (item["rule_action"], item["interval_months"], item["interval_days"]) == (
                "reactivate",
                2 if retest else 48,
                None,
            )
            assert item["due_date"] == pending["due_date"]
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await db_session.execute(delete(ReminderPack).where(ReminderPack.pack_id == pack_id))
            await db_session.commit()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            True,
            2 if retest else 48,
            None,
        )
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["id"], mine["due_date"]) == (pending["id"], pending["due_date"])
        # A re-test has no window of its own.
        lead = None if retest else _lead_days("FR", date.fromisoformat(pending["due_date"]))
        assert rule.lead_days == lead

    @pytest.mark.parametrize("recurrence", [{"interval_km": 10000}, {"interval_hours": 100}])
    async def test_a_create_with_nothing_to_count_from_leaves_a_dismissed_rule(
        self, client, auth_headers, db_session, recurrence
    ):
        # R1-H4: the sync-first create finds the engine's fresh reminder, but a
        # distance or hours interval has no reading to count from. A 422, and
        # the rollback leaves the dismissal, the source and the pair.
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        await _dismiss(client, auth_headers, vin, pending["id"])
        rule = await _rule_row(db_session, rule_id)
        assert (rule.is_active, rule.source) == (False, INSPECTION_SOURCE)
        reason = await _pause_reason(db_session, rule_id)

        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Contrôle technique",
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": recurrence,
            },
        )
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == NO_DUE_TARGET
        rule = await _rule_row(db_session, rule_id)
        assert (
            rule.is_active,
            rule.source,
            rule.interval_months,
            rule.interval_km,
            rule.interval_hours,
        ) == (False, INSPECTION_SOURCE, 24, None, None)
        assert await _pause_reason(db_session, rule_id) == reason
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
        vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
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
        # M2 (OQ4): the keeper is the engine's reminder now, on the law's date.
        (kept,) = await _pending(client, auth_headers, vin)
        assert (kept["id"], kept["due_date"]) == (
            loose["id"],
            (anchor + relativedelta(months=24)).isoformat(),
        )
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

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

    async def test_renaming_a_paused_rule_keeps_it_the_engines_and_its_reason(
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
        assert (body["source"], body["is_active"], body["title"]) == (
            INSPECTION_SOURCE,
            False,
            "My CT",
        )
        # Still the engine's pause, so the engine still wakes it once the cause is gone.
        assert await _pause_reason(db_session, rule_id) == "no_schedule"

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

    @pytest.mark.parametrize("edit", ["renamed", "retyped"])
    async def test_switching_a_dismissed_edited_rule_back_on_by_its_rule_counts_plainly(
        self, edit, client, auth_headers, db_session
    ):
        on = _today() - relativedelta(days=10)
        vin, rule_id, pending = await self._visited_pair(client, auth_headers, db_session, on=on)
        change = {"title": "My CT"} if edit == "renamed" else {"maintenance_type": "emissions_test"}
        edited = await _put(
            client, auth_headers, f"/api/vehicles/{vin}/reminders/{pending['id']}", change
        )
        assert edited["due_date"] == pending["due_date"]
        if edit == "renamed":
            # Still the engine's: the switch-on's sync rebuilds it from the
            # visit and keeps the owner's name.
            source, anchor, title = INSPECTION_SOURCE, on, "My CT"
            assert await _pair(db_session, rule_id) == (30, on)
        else:
            # The owner's, kept from a baseline today (D9a).
            source, anchor, title = "manual", _today(), pending["title"]
            assert await _pair(db_session, rule_id) == (20, _today())
        assert edited["rule"]["source"] == source
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"is_active": True},
        )
        assert (body["is_active"], body["source"]) == (True, source)
        # Nobody held the kept date's cycle, so it counts plainly.
        (mine,) = await _reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_date"], mine["title"]) == (anchor.isoformat(), title)
        assert mine["due_date"] == (anchor + relativedelta(months=24)).isoformat()
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_the_form_resending_what_it_loaded_keeps_the_engines_rebuilt_rule(
        self, client, auth_headers, db_session
    ):
        vin, rule_id, pending, anchor = await self._kept_pair(
            client, auth_headers, db_session, cleared=True
        )
        await _dismiss(client, auth_headers, vin, pending["id"])
        # What the dismissed reminder's form loaded: an older name and cadence,
        # from before the switch-on's sync rebuilds the rule. The form loads the
        # reminder's title (R1-F2), and an engine-issued one from an old country
        # is what the sync renames.
        rule = await _rule_row(db_session, rule_id)
        engine_title = rule.title
        rule.title = "APK"
        rule.interval_months = 36
        dismissed = await db_session.get(Reminder, pending["id"])
        assert dismissed is not None
        dismissed.title = "APK"
        await db_session.commit()
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("APK", 36),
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
        assert renamed["rule"]["source"] == INSPECTION_SOURCE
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

    @staticmethod
    def _stop_form(reminder: dict, due_date: str) -> dict:
        """The form's save with "Don't repeat" on a date reminder (`ReminderForm.tsx`)."""
        return {
            "title": reminder["title"],
            "reminder_type": reminder["reminder_type"],
            "due_date": due_date,
            "due_mileage_km": None,
            "due_hours": None,
            "notes": None,
            "recurrence": None,
        }

    async def _force_reactivation(self, client, auth_headers, vin: str, how: str) -> None:
        if how == "x1":
            await _edit_vehicle(
                client,
                auth_headers,
                vin,
                inspection_due_date=(_today() + relativedelta(months=5)).isoformat(),
            )
            return
        r = await client.post(
            f"/api/vehicles/{vin}/archive",
            headers=auth_headers,
            json={"reason": "Sold", "visible": True},
        )
        assert r.status_code == 200, r.text
        r = await client.post(f"/api/vehicles/{vin}/unarchive", headers=auth_headers)
        assert r.status_code == 200, r.text

    @pytest.mark.parametrize("how", ["x1", "unarchive"])
    async def test_stopping_with_a_new_date_makes_the_date_the_owners(
        self, client, auth_headers, db_session, how
    ):
        # R2-H1: the owner's own date on a stopped repeat. A forced
        # reactivation would wake the engine's rule over it, so it's theirs.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        mine = (_today() + relativedelta(months=9)).isoformat()
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        body = await _put(client, auth_headers, url, self._stop_form(pending, mine))
        assert (body["due_date"], body["rule"]["is_active"]) == (mine, False)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.inspection_pause_reason) == ("manual", None)

        await self._force_reactivation(client, auth_headers, vin, how)
        (kept,) = await _reminders(client, auth_headers, vin, "pending")
        assert (kept["id"], kept["due_date"], kept["rule"]["is_active"]) == (
            pending["id"],
            mine,
            False,
        )
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        outcome = await sync_vehicle(db_session, vehicle)
        assert (outcome.action, outcome.reason) == ("skipped", "owner_rule")

    @pytest.mark.parametrize(
        ("reminder_type", "target"),
        [("both", {"due_mileage_km": 150000}), ("smart", {"due_hours": 500})],
    )
    async def test_stopping_with_a_new_reading_target_makes_it_the_owners(
        self, client, auth_headers, db_session, reminder_type, target
    ):
        # Same for a distance or hours target added with the loaded date.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        form = self._stop_form(pending, pending["due_date"]) | {"reminder_type": reminder_type}
        body = await _put(client, auth_headers, url, form | target)
        assert body["reminder_type"] == reminder_type
        assert (await _rule_row(db_session, rule_id)).source == "manual"

        await self._force_reactivation(client, auth_headers, vin, "unarchive")
        (kept,) = await _reminders(client, auth_headers, vin, "pending")
        assert (kept["reminder_type"], kept["rule"]["is_active"]) == (reminder_type, False)

    async def test_a_new_date_on_a_stopped_repeat_makes_it_the_owners(
        self, client, auth_headers, db_session
    ):
        # Stopped first, dated later: the form sends no repeat for an inactive
        # rule, just the values. Same as typing it with the stop.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        await _put(client, auth_headers, url, self._stop_form(pending, pending["due_date"]))
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
        mine = (_today() + relativedelta(months=9)).isoformat()
        form = {k: v for k, v in self._stop_form(pending, mine).items() if k != "recurrence"}
        await _put(client, auth_headers, url, form)
        rule = await _rule_row(db_session, rule_id)
        # Two years at its age on that date, not the first cycle's 48 (Follow-up 4).
        assert (rule.source, rule.interval_months, rule.interval_days) == ("manual", 24, None)

        await self._force_reactivation(client, auth_headers, vin, "x1")
        (kept,) = await _reminders(client, auth_headers, vin, "pending")
        assert (kept["due_date"], kept["rule"]["is_active"]) == (mine, False)

    async def test_a_new_date_on_a_done_row_is_only_a_stop(self, client, auth_headers, db_session):
        # A done row's date is history, not the engine's pending one.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        await _inspection_visit(client, auth_headers, vin, on=_today() - timedelta(days=10))
        (done,) = [x for x in await _reminders(client, auth_headers, vin, "done") if x["source"]]
        rule_id = done["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{done['id']}"
        history = (_today() - timedelta(days=12)).isoformat()
        await _put(client, auth_headers, url, self._stop_form(done, history))
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

        await self._force_reactivation(client, auth_headers, vin, "x1")
        (woken,) = await _pending(client, auth_headers, vin)
        assert woken["rule"]["is_active"] is True

    @pytest.mark.parametrize("repeating", [True, False])
    async def test_saving_a_done_row_leaves_the_rules_name_alone(
        self, client, auth_headers, db_session, repeating
    ):
        # N-3: a done row is history. Saved as the form loads it, plus a note,
        # its old title doesn't rename the rule or the pending reminder back.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        await _inspection_visit(client, auth_headers, vin, on=_today() - timedelta(days=10))
        (done,) = [x for x in await _reminders(client, auth_headers, vin, "done") if x["source"]]
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        months = (await _rule_row(db_session, rule_id)).interval_months
        assert months is not None
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("Mon CT", months),
        )
        form = _form(done["title"], months) | {"notes": "Paid at the garage"}
        if not repeating:
            del form["recurrence"]
        body = await _put(client, auth_headers, f"/api/vehicles/{vin}/reminders/{done['id']}", form)
        assert (body["title"], body["notes"]) == (done["title"], "Paid at the garage")
        rule = await _rule_row(db_session, rule_id)
        assert (rule.title, rule.notes, rule.source) == ("Mon CT", None, INSPECTION_SOURCE)
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["title"], still["notes"]) == ("Mon CT", None)

    @pytest.mark.parametrize("how", ["x1", "unarchive"])
    async def test_stopping_with_the_loaded_date_is_only_a_stop(
        self, client, auth_headers, db_session, how
    ):
        # The form re-sends the date it loaded: no new date, so the stop is
        # all it is, and a forced reactivation wakes the engine as before.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        body = await _put(client, auth_headers, url, self._stop_form(pending, pending["due_date"]))
        assert body["rule"]["is_active"] is False
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

        await self._force_reactivation(client, auth_headers, vin, how)
        (woken,) = await _pending(client, auth_headers, vin)
        assert woken["rule"]["is_active"] is True
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

    # ------------------------------------------------------------------
    # Round 2: every path that re-arms, takes over or dates the engine's rule.
    # ------------------------------------------------------------------

    @staticmethod
    async def _save_pack(client, headers, vin: str, rule_id: int) -> tuple[str, str]:
        """A pack saved from the rule while it's on (a stopped rule can't be): its id and key."""
        r = await client.post(
            "/api/reminder-packs",
            headers=headers,
            json={"vin": vin, "name": f"Inspection {vin[-6:]}", "rule_ids": [rule_id]},
        )
        assert r.status_code == 201, r.text
        (key,) = [i["key"] for i in r.json()["reminders"]]
        return r.json()["id"], key

    @staticmethod
    async def _drop_pack(db_session, pack_id: str) -> None:
        await db_session.rollback()
        await db_session.execute(delete(ReminderPack).where(ReminderPack.pack_id == pack_id))
        await db_session.commit()

    @staticmethod
    async def _preview(client, headers, vin: str, body: dict) -> dict:
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/apply-pack/preview", headers=headers, json=body
        )
        assert r.status_code == 200, r.text
        (item,) = r.json()["items"]
        return item

    @staticmethod
    async def _loose(client, headers, vin: str, *, months: int = 2) -> dict:
        """A hand-made one-off inspection reminder, no rule (C12's shape)."""
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=headers,
            json={
                "title": "CT at the garage",
                "reminder_type": "date",
                "due_date": (_today() + relativedelta(months=months)).isoformat(),
                "maintenance_type": INSPECTION_TYPE,
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["rule_id"] is None
        return r.json()

    @staticmethod
    async def _follow_up(client, headers, vin: str, months: int) -> dict:
        """A passed inspection logged today with a repeating follow-up on its line item."""
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=headers,
            json={
                "date": _today().isoformat(),
                "line_items": [
                    {
                        "description": "Contrôle technique",
                        "category": "Inspection",
                        "maintenance_type": INSPECTION_TYPE,
                        "is_inspection": True,
                        "inspection_result": "passed",
                        "reminder": {
                            "title": "Contrôle technique",
                            "recurrence": {"interval_months": months},
                        },
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        return r.json()

    @staticmethod
    async def _held_by_another_rule(
        client, headers, vin: str, on: date, description: str = "Shop work"
    ) -> int:
        """An untyped service whose own repeating follow-up holds it: its line item id."""
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=headers,
            json={
                "date": on.isoformat(),
                "line_items": [
                    {
                        "description": description,
                        "reminder": {
                            "title": "Garage visit",
                            "recurrence": {"interval_months": 6},
                        },
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        line_item_id = r.json()["line_items"][0]["id"]
        holders = [
            x
            for x in await _reminders(client, headers, vin, "pending")
            if x["line_item_id"] == line_item_id
        ]
        assert [(x["rule_id"] is not None, x["maintenance_type"]) for x in holders] == [
            (True, None)
        ]
        return line_item_id

    async def test_renaming_a_stray_rule_leaves_its_reminder_alone(
        self, client, auth_headers, db_session
    ):
        # EP (F-5): a rule with the engine's source on another type is a
        # person's for every check, so renaming it doesn't rename its reminder.
        vin = await _vehicle(client, auth_headers, country=None)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Wipers",
                "maintenance_type": "wiper_blades",
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        rule_id = r.json()["rule_id"]
        rule = await _rule_row(db_session, rule_id)
        rule.source = INSPECTION_SOURCE
        await db_session.commit()
        (pending,) = await _reminders(client, auth_headers, vin, "pending")
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"title": "Blades"},
        )
        (still,) = await _reminders(client, auth_headers, vin, "pending")
        assert (still["id"], still["title"]) == (pending["id"], pending["title"])

    @pytest.mark.parametrize("due", ["loaded", "own"])
    async def test_a_retype_with_a_stop_takes_it_over(self, client, auth_headers, db_session, due):
        # F8, F9 (API only): "Don't repeat" plus a retype makes the one-off the
        # owner's, on the values it was saved with, the loaded ones or their own.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        sent = (
            pending["due_date"]
            if due == "loaded"
            else (_today() + relativedelta(months=9)).isoformat()
        )
        form = self._stop_form(pending, sent) | {"maintenance_type": "oil_change"}
        body = await _put(
            client, auth_headers, f"/api/vehicles/{vin}/reminders/{pending['id']}", form
        )
        assert (body["reminder_type"], body["due_date"]) == ("date", sent)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type, rule.is_active) == (
            "manual",
            "oil_change",
            False,
        )
        await self._force_reactivation(client, auth_headers, vin, "x1")
        (kept,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["id"] == pending["id"]
        ]
        assert (kept["due_date"], kept["rule"]["is_active"]) == (sent, False)

    @pytest.mark.parametrize("shape", ["omitted", "explicit_null", "explicit_null_dated"])
    async def test_retyping_a_stopped_engine_reminder_takes_it_over(
        self, client, auth_headers, db_session, shape
    ):
        # F11, F19 (API only): stopped first, retyped later. The rule follows
        # its pending row and becomes the owner's on the values sent, or a
        # forced reactivation would wake the inspection over that row.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        await _put(client, auth_headers, url, self._stop_form(pending, pending["due_date"]))
        had = await _rule_row(db_session, rule_id)
        intervals = (had.interval_months, had.interval_days)
        sent = (
            (_today() + relativedelta(months=9)).isoformat()
            if shape == "explicit_null_dated"
            else pending["due_date"]
        )
        form = self._stop_form(pending, sent) | {"maintenance_type": "oil_change"}
        if shape == "omitted":
            del form["recurrence"]
        body = await _put(client, auth_headers, url, form)
        assert (body["maintenance_type"], body["due_date"]) == ("oil_change", sent)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type, rule.is_active) == (
            "manual",
            "oil_change",
            False,
        )
        assert (rule.interval_months, rule.interval_days) == intervals
        await self._force_reactivation(client, auth_headers, vin, "x1")
        (kept,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["id"] == pending["id"]
        ]
        assert (kept["maintenance_type"], kept["due_date"]) == ("oil_change", sent)
        assert (await _rule_row(db_session, rule_id)).maintenance_type == "oil_change"

    @pytest.mark.parametrize(
        ("site", "months"),
        [
            ("reminder", 2),
            ("reminder", 24),
            ("reminder", 12),
            ("rule", 2),
            ("rule", 24),
            ("rule", 12),
        ],
    )
    async def test_a_switch_on_compares_with_the_stored_intervals(
        self, client, auth_headers, db_session, site, months
    ):
        # F13, U5 (R1-H1): the re-test's stored two months are the engine's own,
        # whatever its sync rebuilt from the pass logged while it was dismissed.
        # Sent back, the rule stays the engine's on 24; 24 or 12 are the owner's.
        vin, retest = await _french_retest(client, auth_headers, on=_failed_on())
        rule_id = retest["rule"]["id"]
        await _dismiss(client, auth_headers, vin, retest["id"])
        await _inspection_visit(client, auth_headers, vin, on=_today())
        if site == "reminder":
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/reminders/{retest['id']}",
                _form("My CT", months),
            )
        else:
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
                {"is_active": True, "recurrence": {"interval_months": months}},
            )
        expected = {2: (INSPECTION_SOURCE, 24), 24: ("manual", 24), 12: ("manual", 12)}[months]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.is_active) == (*expected, True)
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        pair = await _pair(db_session, rule_id)
        await _reconcile(client, auth_headers, vin)
        (still,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (still["id"], still["due_date"]) == (mine["id"], mine["due_date"])
        assert await _pair(db_session, rule_id) == pair

    async def test_a_new_reminder_on_a_dismissed_retest_compares_the_stored_interval(
        self, client, auth_headers, db_session
    ):
        # C3 (OQ5): a create with the re-test's stored two months, after a pass
        # logged while it was dismissed, is the engine's own: synced to 24.
        vin, retest = await _french_retest(client, auth_headers, on=_failed_on())
        rule_id = retest["rule"]["id"]
        await _dismiss(client, auth_headers, vin, retest["id"])
        await _inspection_visit(client, auth_headers, vin, on=_today())
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "My CT",
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 2},
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.is_active) == (INSPECTION_SOURCE, 24, True)

    # OT-off: the engine is off for the car, so a person's re-arm takes the rule
    # over on the regular cycle, keeping the date a kept reminder showed.
    @pytest.mark.parametrize(
        ("site", "fixture"),
        [
            ("reminder_put", "retest"),
            ("reminder_put", "first_cycle"),
            ("reminder_put", "kept_pending"),
            ("reminder_put", "archived"),
            ("rule_put", "retest"),
            ("rule_put", "first_cycle"),
            ("rule_put", "kept_pending"),
            ("create", "retest"),
            ("create", "first_cycle"),
            ("create", "kept_pending"),
            ("pack", "retest"),
            ("pack", "first_cycle"),
            ("pack", "kept_pending"),
            ("follow_up", "retest"),
            ("follow_up", "first_cycle"),
            ("follow_up", "kept_pending"),
            # A one-off beside a kept reminder is a 409, as before (X1).
            ("one_off", "retest"),
            ("one_off", "first_cycle"),
            # A merge needs the engine's reminder pending, so it loses one.
            ("merge", "kept_pending"),
            ("merge", "retest_kept"),
        ],
    )
    async def test_a_switch_on_with_the_engine_off_takes_over_on_the_regular_cycle(
        self, client, auth_headers, db_session, test_user, site, fixture
    ):
        if fixture.startswith("retest"):
            vin, reminder = await _french_retest(
                client, auth_headers, on=_today() - timedelta(days=5)
            )
            stored = {"interval_months": 2}
        else:
            first = _today() - relativedelta(years=3, months=8)
            vin = await _vehicle(client, auth_headers, first_registration=first)
            (reminder,) = await _pending(client, auth_headers, vin)
            stored = {"interval_months": 48}
        rule_id = reminder["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{reminder['id']}"
        pack_id = key = None
        if site == "pack":
            pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        kept = fixture in ("kept_pending", "retest_kept")
        loose: dict = {}
        if kept:
            await _put(client, auth_headers, url, self._stop_form(reminder, reminder["due_date"]))
        elif fixture == "archived":
            r = await client.post(
                f"/api/vehicles/{vin}/archive",
                headers=auth_headers,
                json={"reason": "Sold", "visible": True},
            )
            assert r.status_code == 200, r.text
            assert await _pause_reason(db_session, rule_id) == "archived"
        else:
            await _dismiss(client, auth_headers, vin, reminder["id"])
        if fixture != "archived":
            await _auto_schedule(db_session, test_user["id"], False)
        source = "manual"
        try:
            if site == "reminder_put":
                await _put(
                    client, auth_headers, url, _form(reminder["title"], 0) | {"recurrence": stored}
                )
            elif site == "rule_put":
                await _put(
                    client,
                    auth_headers,
                    f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
                    {"is_active": True},
                )
            elif site == "create":
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders",
                    headers=auth_headers,
                    json={
                        "title": "My CT",
                        "maintenance_type": INSPECTION_TYPE,
                        "recurrence": stored,
                    },
                )
                assert r.status_code == 201, r.text
            elif site == "pack":
                source = "pack"
                item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
                assert (item["rule_action"], item["interval_months"]) == ("reactivate", 24)
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/apply-pack",
                    headers=auth_headers,
                    json={"pack_id": pack_id},
                )
                assert r.status_code == 201, r.text
                (applied,) = r.json()
                assert applied["due_date"] == item["due_date"]
            elif site == "follow_up":
                source = "service"
                await self._follow_up(client, auth_headers, vin, stored["interval_months"])
            elif site == "one_off":
                loose = await self._loose(client, auth_headers, vin)
                body = await _put(
                    client,
                    auth_headers,
                    f"/api/vehicles/{vin}/reminders/{loose['id']}",
                    _form("CT at the garage", 0) | {"recurrence": stored},
                )
                assert body["rule_id"] == rule_id
            else:
                loose = await self._loose(client, auth_headers, vin)
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/reconcile-duplicates",
                    headers=auth_headers,
                    json={"keep_id": loose["id"], "supersede_ids": [reminder["id"]]},
                )
                assert r.status_code == 200, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            if pack_id is not None:
                await self._drop_pack(db_session, pack_id)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months, rule.interval_days) == (
            source,
            True,
            24,
            None,
        )
        assert rule.inspection_pause_reason is None
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert mine["rule_id"] == rule_id
        if site == "merge":
            # The reminder the owner kept keeps its own date (D9a).
            assert (mine["id"], mine["due_date"]) == (loose["id"], loose["due_date"])
        elif site == "one_off":
            assert mine["id"] == loose["id"]
        elif site == "follow_up":
            # Counted from the inspection the visit just logged.
            assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        elif kept:
            assert (mine["id"], mine["due_date"]) == (reminder["id"], reminder["due_date"])

    @staticmethod
    async def _gap_state(
        client, headers, db_session, vin: str, pending: dict, state: str
    ) -> str | None:
        """The engine's rule stopped for missing data; the reason it's left with."""
        if state == "owner_stopped":
            await _dismiss(client, headers, vin, pending["id"])
        if state in ("engine_paused", "owner_stopped"):
            await _edit_vehicle(client, headers, vin, first_registration_date=None)
            return "no_first_registration_date" if state == "engine_paused" else None
        if state == "no_profile":
            await _edit_vehicle(client, headers, vin, registration_country="US")
            return "no_profile"
        assert state == "no_schedule"
        await _edit_vehicle(client, headers, vin, vehicle_type="Trailer")
        return "no_schedule"

    @staticmethod
    async def _restore_data(client, headers, vin: str, state: str, first: date) -> None:
        if state == "no_profile":
            await _edit_vehicle(client, headers, vin, registration_country="FR")
        elif state == "no_schedule":
            await _edit_vehicle(client, headers, vin, vehicle_type="Car")
        else:
            await _edit_vehicle(client, headers, vin, first_registration_date=first.isoformat())

    # OT-gap: the engine lacks data, so a person's re-arm waits for it.
    @pytest.mark.parametrize(
        ("site", "state"),
        [
            ("reminder_put", "engine_paused"),
            ("reminder_put", "owner_stopped"),
            ("reminder_put", "no_profile"),
            ("reminder_put", "no_schedule"),
            ("rule_put", "engine_paused"),
            ("rule_put", "owner_stopped"),
            ("create", "engine_paused"),
            ("create", "owner_stopped"),
            ("create_with_start", "engine_paused"),
            ("create_with_start", "owner_stopped"),
            ("pack", "engine_paused"),
            ("pack", "owner_stopped"),
            ("follow_up", "engine_paused"),
            ("follow_up", "owner_stopped"),
            ("one_off", "engine_paused"),
            ("one_off", "owner_stopped"),
            ("merge", "engine_paused"),
        ],
    )
    async def test_a_switch_on_missing_data_is_refused(
        self, client, auth_headers, db_session, site, state
    ):
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        first = await _first_registration(client, auth_headers, vin)
        (pending,) = await _pending(client, auth_headers, vin)
        pack_id = key = None
        if site == "pack":
            pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        reason = await self._gap_state(client, auth_headers, db_session, vin, pending, state)
        if site == "merge":
            # F-1: a merge needs the engine's reminder pending, so the pause's
            # dismissal is undone behind the API, as the paused merge test does.
            await db_session.execute(
                update(Reminder).where(Reminder.id == pending["id"]).values(status="pending")
            )
            await db_session.commit()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.is_active, rule.inspection_pause_reason) == (False, reason)
        pair = await _pair(db_session, rule_id)
        detail = maintenance_service.DATA_GAP_DETAILS[
            "no_first_registration_date" if reason is None else reason
        ]
        r = None
        try:
            if site == "reminder_put":
                r = await client.put(
                    f"/api/vehicles/{vin}/reminders/{pending['id']}",
                    headers=auth_headers,
                    json=_form(pending["title"], 24),
                )
            elif site == "rule_put":
                r = await client.put(
                    f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
                    headers=auth_headers,
                    json={"is_active": True},
                )
            elif site in ("create", "create_with_start"):
                payload: dict = {
                    "title": "My CT",
                    "maintenance_type": INSPECTION_TYPE,
                    "recurrence": {"interval_months": 24},
                }
                if site == "create_with_start":
                    payload["anchor"] = {"date": (_today() - timedelta(days=10)).isoformat()}
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders", headers=auth_headers, json=payload
                )
            elif site == "one_off":
                loose = await self._loose(client, auth_headers, vin)
                r = await client.put(
                    f"/api/vehicles/{vin}/reminders/{loose['id']}",
                    headers=auth_headers,
                    json=_form("CT at the garage", 24),
                )
            elif site == "merge":
                loose = await self._loose(client, auth_headers, vin)
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/reconcile-duplicates",
                    headers=auth_headers,
                    json={"keep_id": loose["id"], "supersede_ids": [pending["id"]]},
                )
            elif site == "pack":
                item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/apply-pack",
                    headers=auth_headers,
                    json={"pack_id": pack_id},
                )
                assert r.status_code == 201, r.text
                assert r.json() == []
                assert (item["rule_action"], item["skip_code"]) == (
                    "skip",
                    "no_first_registration_date",
                )
                assert item["skip_reason"] == detail
            else:
                visit = await self._follow_up(client, auth_headers, vin, 24)
                assert visit["line_items"][0]["id"] is not None
            if site not in ("pack", "follow_up"):
                assert r is not None
                assert r.status_code == 422, r.text
                assert r.json()["detail"] == detail
        finally:
            if pack_id is not None:
                await self._drop_pack(db_session, pack_id)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.inspection_pause_reason) == (
            INSPECTION_SOURCE,
            False,
            reason,
        )
        assert await _pair(db_session, rule_id) == pair
        assert [
            x["id"]
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ] == ([pending["id"]] if site == "merge" else [])
        # The data back, the engine schedules it again: a date or a country
        # wakes even the owner's stop, a type only the engine's own pause.
        await self._restore_data(client, auth_headers, vin, state, first)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, True)
        assert len(await _pending(client, auth_headers, vin)) == 1

    @pytest.mark.parametrize(
        ("site", "change"),
        [
            ("reminder_put", "new_intervals"),
            ("reminder_put", "retype"),
            ("rule_put", "new_intervals"),
        ],
    )
    async def test_a_switch_on_missing_data_with_new_intervals_or_a_type_takes_it_over(
        self, client, auth_headers, db_session, site, change
    ):
        # Addendum 2: OT's refusal is for the engine's own intervals and type.
        # New ones are the owner's rule, whatever the engine lacks (I4).
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (pending,) = await _pending(client, auth_headers, vin)
        await _edit_vehicle(client, auth_headers, vin, first_registration_date=None)
        assert (await _rule_row(db_session, rule_id)).is_active is False
        if site == "reminder_put":
            form = (
                _form(pending["title"], 12)
                if change == "new_intervals"
                else _form(pending["title"], 24, "oil_change")
            )
            await _put(client, auth_headers, f"/api/vehicles/{vin}/reminders/{pending['id']}", form)
        else:
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
                {"is_active": True, "recurrence": {"interval_months": 12}},
            )
        rule = await _rule_row(db_session, rule_id)
        expected = ("manual", True, 24 if change == "retype" else 12)
        assert (rule.source, rule.is_active, rule.interval_months) == expected
        assert rule.maintenance_type == ("oil_change" if change == "retype" else INSPECTION_TYPE)

    @pytest.mark.parametrize("case", ["on_failed_day", "before_newest", "tomorrow"])
    async def test_a_create_with_a_last_done_is_bounded(
        self, client, auth_headers, db_session, case
    ):
        # F-4: a last done on or before the newest inspection on record would
        # turn a failure into a pass, and one in the future hasn't happened.
        failed = _today() - timedelta(days=5)
        vin, retest = await _french_retest(client, auth_headers, on=failed)
        rule_id = retest["rule"]["id"]
        pair = await _pair(db_session, rule_id)
        done = await _inspection_reminders(client, auth_headers, vin, "done")
        on = {
            "on_failed_day": failed,
            "before_newest": failed - timedelta(days=3),
            "tomorrow": _today() + timedelta(days=1),
        }[case]
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": retest["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 2},
                "anchor": {"date": on.isoformat()},
            },
        )
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == maintenance_service.START_OUT_OF_ORDER
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.is_active) == (INSPECTION_SOURCE, 2, True)
        assert await _pair(db_session, rule_id) == pair
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"], still["retest"]) == (
            retest["id"],
            retest["due_date"],
            True,
        )
        assert await _inspection_reminders(client, auth_headers, vin, "done") == done

    async def test_a_create_with_a_last_done_on_a_stopped_engine_rule_logs_a_pass(
        self, client, auth_headers, db_session
    ):
        # C6: sync first switches it back on as the engine's, then the start
        # is a pass on its day, which the engine plans from.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (pending,) = await _pending(client, auth_headers, vin)
        await _dismiss(client, auth_headers, vin, pending["id"])
        on = _today() - timedelta(days=10)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "My CT",
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 24},
                "anchor": {"date": on.isoformat(), "odometer_km": 61234},
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["due_date"] == (on + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, True)
        # The pass is on that day at the reading typed with it.
        done = [
            (x["completed_date"], x["completed_odometer_km"])
            for x in await _inspection_reminders(client, auth_headers, vin, "done")
        ]
        assert done == [(on.isoformat(), "61234.00")]

    async def test_a_new_reminder_with_the_engine_off_leaves_its_active_rule_alone(
        self, client, auth_headers, db_session, test_user
    ):
        # C1 (N-2): the engine's own interval on its rule while it's on is
        # reused untouched, with no sync first, even with the preference off
        # and no resync yet. Only a start (F-15) or new intervals change hands.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (pending,) = await _pending(client, auth_headers, vin)
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            r = await client.post(
                f"/api/vehicles/{vin}/reminders",
                headers=auth_headers,
                json={
                    "title": pending["title"],
                    "maintenance_type": INSPECTION_TYPE,
                    "recurrence": {"interval_months": 24},
                },
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        assert (r.json()["id"], r.json()["due_date"]) == (pending["id"], pending["due_date"])
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == (INSPECTION_SOURCE, True, 24)
        assert rule.inspection_pause_reason is None

    async def test_a_start_with_the_engine_off_counts_as_the_owners(
        self, client, auth_headers, db_session, test_user
    ):
        # Fable F-15: the engine's ACTIVE rule whose plan declines (the
        # preference off, no resync yet) follows OT too: the owner's, and the
        # start counts as theirs, on the regular cycle.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        on = _today() - timedelta(days=10)
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            r = await client.post(
                f"/api/vehicles/{vin}/reminders",
                headers=auth_headers,
                json={
                    "title": "My CT",
                    "maintenance_type": INSPECTION_TYPE,
                    "recurrence": {"interval_months": 24},
                    "anchor": {"date": on.isoformat()},
                },
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        assert r.json()["due_date"] == (on + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.is_active) == ("manual", 24, True)
        assert await _inspection_reminders(client, auth_headers, vin, "done") == []

    @pytest.mark.parametrize(
        "item",
        ["typed_pass", "typed_failure", "untyped", "other_type", "other_rules", "other_vehicle"],
    )
    async def test_a_create_from_an_inspection_service(
        self, client, auth_headers, db_session, item
    ):
        # C7 (OQ6, R1-H3): a chosen service is the record. An inspection is
        # history already, an untyped one becomes it, and another type's work
        # or another rule's can't be (EL); another car's is a 400 as before.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        on = _today() - timedelta(days=10)
        stored = 24
        if item in ("typed_pass", "typed_failure"):
            result = "passed" if item == "typed_pass" else "failed"
            visit = await _inspection_visit(client, auth_headers, vin, on=on, result=result)
            line_item_id = visit["line_items"][0]["id"]
            stored = (await _rule_row(db_session, rule_id)).interval_months or 0
        elif item == "other_vehicle":
            other = await _vehicle(client, auth_headers, country=None)
            r = await client.post(
                f"/api/vehicles/{other}/service-visits",
                headers=auth_headers,
                json={"date": on.isoformat(), "line_items": [{"description": "Shop work"}]},
            )
            assert r.status_code == 201, r.text
            line_item_id = r.json()["line_items"][0]["id"]
        elif item == "other_rules":
            line_item_id = await self._held_by_another_rule(client, auth_headers, vin, on)
        else:
            items: list[dict] = [{"description": "Shop work"}]
            if item == "other_type":
                items[0]["maintenance_type"] = "oil_change"
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={"date": on.isoformat(), "line_items": items},
            )
            assert r.status_code == 201, r.text
            line_item_id = r.json()["line_items"][0]["id"]
        (before,) = await _pending(client, auth_headers, vin)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": before["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": stored},
                "line_item_id": line_item_id,
            },
        )
        if item in ("other_type", "other_rules"):
            assert r.status_code == 422, r.text
            detail = {
                "other_type": maintenance_service.START_OTHER_TYPE,
                "other_rules": maintenance_service.START_OWNED_ELSEWHERE,
            }[item]
            assert r.json()["detail"] == detail
        elif item == "other_vehicle":
            assert r.status_code == 400, r.text
        else:
            assert r.status_code == 201, r.text
        rule = await _rule_row(db_session, rule_id)
        assert rule.source == INSPECTION_SOURCE
        (after,) = await _pending(client, auth_headers, vin)
        if item in ("typed_pass", "typed_failure"):
            # The sync had planned from it already: nothing moves.
            assert (after["id"], after["due_date"]) == (before["id"], before["due_date"])
        elif item == "untyped":
            assert (after["due_date"], after["anchor_date"]) == (
                (on + relativedelta(months=24)).isoformat(),
                on.isoformat(),
            )
        else:
            assert (after["id"], after["due_date"]) == (before["id"], before["due_date"])

    async def test_a_reading_only_start_on_the_engines_rule_is_refused(
        self, client, auth_headers, db_session
    ):
        # F-3: the engine counts from the inspection date, so an odometer alone
        # can't be one. Without this it'd log a pass today.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (pending,) = await _pending(client, auth_headers, vin)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": pending["title"],
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_months": 24},
                "anchor": {"odometer_km": 50000},
            },
        )
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == maintenance_service.START_NEEDS_DATE
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
        assert await _inspection_reminders(client, auth_headers, vin, "done") == []

    async def test_a_one_off_made_repeating_beside_a_stopped_engine_rule_is_refused(
        self, client, auth_headers, db_session
    ):
        # X2 (OQ7, R1-F5): sync first gives the engine its own reminder again,
        # so the one-off would be a second one. The 409 names the way back, not
        # an id the rollback removes.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (pending,) = await _pending(client, auth_headers, vin)
        await _dismiss(client, auth_headers, vin, pending["id"])
        loose = await self._loose(client, auth_headers, vin)
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{loose['id']}",
            headers=auth_headers,
            json=_form("CT at the garage", 24),
        )
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == maintenance_service.ENGINE_ALREADY_TRACKS
        assert not any(ch.isdigit() for ch in r.json()["detail"])
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, False)

    @pytest.mark.parametrize("state", ["active", "stopped"])
    async def test_a_follow_up_on_the_engines_rule(self, client, auth_headers, db_session, state):
        # L1, L3: a line item's follow-up on the engine's own interval leaves it
        # the engine's; stopped, sync first switches it back on (I2).
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        if state == "stopped":
            (pending,) = await _pending(client, auth_headers, vin)
            await _dismiss(client, auth_headers, vin, pending["id"])
        await self._follow_up(client, auth_headers, vin, 24)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == (INSPECTION_SOURCE, True, 24)
        (mine,) = await _pending(client, auth_headers, vin)
        # What the visit alone gives the engine.
        assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()

    @pytest.mark.parametrize("state", ["active", "stopped"])
    async def test_a_follow_up_with_new_intervals_takes_it_over(
        self, client, auth_headers, db_session, state
    ):
        # L2, L4 (I4): twelve months typed on the follow-up are the owner's.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        if state == "stopped":
            (pending,) = await _pending(client, auth_headers, vin)
            await _dismiss(client, auth_headers, vin, pending["id"])
        await self._follow_up(client, auth_headers, vin, 12)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("service", True, 12)
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert mine["due_date"] == (_today() + relativedelta(months=12)).isoformat()

    @pytest.mark.parametrize("car", ["nl_kept_expiry", "fr_same_day_failure"])
    async def test_a_pack_done_today_is_a_pass_the_engine_plans_from(
        self, client, auth_headers, db_session, car
    ):
        # P3 (I3, R1-M1): the preview plans today's pass the way the apply
        # records it. The Dutch early APK keeps its expiry; the French re-test
        # ticked off the day it failed passes that day (D-F).
        if car == "nl_kept_expiry":
            first, _grid6, grid8 = _nl_grid()
            vin = await _vehicle(
                client,
                auth_headers,
                country="NL",
                first_registration=first,
                fuel_type="gasoline",
                inspection_due_date=grid8.isoformat(),
            )
            mine = _today() + relativedelta(months=12) + timedelta(days=20)
        else:
            vin, _retest = await _french_retest(client, auth_headers, on=_today())
            mine = _today() + relativedelta(months=24)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        body = {"pack_id": pack_id, "anchors": {key: {"done_today": True}}}
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert item["due_date"] == applied["due_date"] == mine.isoformat()
        assert applied["retest"] is False
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

    @pytest.mark.parametrize("case", ["newer", "other_rules"])
    async def test_a_pack_picking_a_newer_inspection_lands_on_the_law(
        self, client, auth_headers, db_session, case
    ):
        # P4: a chosen service the pack types is an inspection the sync plans
        # from in the same request, so the Dutch early APK carries its known
        # expiry over. One another rule's reminder holds is a 422 from both (EL).
        vin = await _nl_car(client, auth_headers)
        (engine,) = await _pending(client, auth_headers, vin)
        rule_id = engine["rule"]["id"]
        if case == "other_rules":
            line_item_id = await self._held_by_another_rule(client, auth_headers, vin, _today())
        else:
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={"date": _today().isoformat(), "line_items": [{"description": "Shop work"}]},
            )
            assert r.status_code == 201, r.text
            line_item_id = r.json()["line_items"][0]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        body = {"pack_id": pack_id, "anchors": {key: {"line_item_id": line_item_id}}}
        item: dict = {}
        try:
            if case == "other_rules":
                for path in ("apply-pack/preview", "apply-pack"):
                    r = await client.post(
                        f"/api/vehicles/{vin}/reminders/{path}", headers=auth_headers, json=body
                    )
                    assert r.status_code == 422, r.text
                    assert r.json()["detail"] == maintenance_service.START_OWNED_ELSEWHERE
            else:
                item = await self._preview(client, auth_headers, vin, body)
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
                )
                assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        if case == "other_rules":
            (still,) = await _pending(client, auth_headers, vin)
            assert (still["id"], still["due_date"]) == (engine["id"], engine["due_date"])
            visit = await client.get(f"/api/vehicles/{vin}/service-visits", headers=auth_headers)
            assert visit.status_code == 200, visit.text
            typed = [
                li["maintenance_type"]
                for v in visit.json()["visits"]
                for li in v["line_items"]
                if li["id"] == line_item_id
            ]
            assert typed == [None]
            return
        mine = _today() + relativedelta(months=12) + timedelta(days=20)
        (applied,) = r.json()
        assert item["due_date"] == applied["due_date"] == mine.isoformat()
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
        assert await _pair(db_session, rule_id) == (20, _today())

    async def test_a_pack_preview_offers_no_service_another_rule_holds(
        self, client, auth_headers, db_session
    ):
        # Addendum 5 (EL): an untyped service the inspection's patterns match is
        # offered, unless another rule's reminder counts from it already.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        both = "Contrôle technique and oil change"
        held = await self._held_by_another_rule(
            client, auth_headers, vin, _today() - timedelta(days=10), both
        )
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": (_today() - timedelta(days=20)).isoformat(),
                "line_items": [{"description": both}],
            },
        )
        assert r.status_code == 201, r.text
        free = r.json()["line_items"][0]["id"]
        pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
        finally:
            await self._drop_pack(db_session, pack_id)
        offered = [c["line_item_id"] for c in item["untyped_candidates"]]
        assert held != free
        assert offered == [free]

    @pytest.mark.parametrize("car", ["nl_failed_apk", "same_day_pick"])
    async def test_a_pack_switching_a_stopped_engine_rule_on_previews_what_it_applies(
        self, client, auth_headers, db_session, car
    ):
        # P5, P6 (R3-H1, R3-M1): sync first in the apply and PL in the preview,
        # so the failed Dutch APK keeps its expiry, pair and all, and a same-day
        # pick shows the date it lands on.
        anchor = _today()
        if car == "nl_failed_apk":
            vin, rule_id, pending, _line_item = await _nl_failed(client, auth_headers, db_session)
        else:
            vin, rule_id, pending, anchor = await self._kept_pair(client, auth_headers, db_session)
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        pair = await _pair(db_session, rule_id)
        await _put(client, auth_headers, url, self._stop_form(pending, pending["due_date"]))
        body: dict = {"pack_id": pack_id}
        if car == "same_day_pick":
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={"date": anchor.isoformat(), "line_items": [{"description": "Shop work"}]},
            )
            assert r.status_code == 201, r.text
            body["anchors"] = {key: {"line_item_id": r.json()["line_items"][0]["id"]}}
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert item["due_date"] == applied["due_date"]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, True)
        if car == "nl_failed_apk":
            assert (applied["id"], applied["due_date"]) == (pending["id"], pending["due_date"])
            assert await _pair(db_session, rule_id) == pair
        else:
            assert applied["due_date"] == (anchor + relativedelta(months=24)).isoformat()

    @pytest.mark.parametrize("car", ["plain", "fr_same_day_failure_dismissed"])
    async def test_a_pack_done_today_on_a_stopped_engine_rule(
        self, client, auth_headers, db_session, car
    ):
        # P7 (OQ1): sync first, then today's pass; the rule stays the engine's
        # and the preview shows the date the apply lands on.
        if car == "plain":
            vin, rule = await self._engine_rule(client, auth_headers, db_session)
            (pending,) = await _pending(client, auth_headers, vin)
        else:
            vin, pending = await _french_retest(client, auth_headers, on=_today())
        rule_id = pending["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = {"pack_id": pack_id, "anchors": {key: {"done_today": True}}}
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        mine = (_today() + relativedelta(months=24)).isoformat()
        assert (item["due_date"], applied["due_date"], applied["retest"]) == (mine, mine, False)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == (INSPECTION_SOURCE, True, 24)

    @pytest.mark.parametrize("keeper", ["anchorless", "service_older"])
    async def test_a_pack_on_a_dismissed_engine_rule_adopts_the_loose_reminder(
        self, client, auth_headers, db_session, keeper
    ):
        # P10 (KR, F-10): the keeper joins the rule before its sync, so the
        # sync makes it the engine's reminder, and one counting from a service
        # older than the newest inspection isn't completed on the way.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        if keeper == "service_older":
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={
                    "date": (_today() - timedelta(days=100)).isoformat(),
                    "line_items": [
                        {
                            "description": "Contrôle technique",
                            "maintenance_type": INSPECTION_TYPE,
                            "is_inspection": True,
                            "inspection_result": "passed",
                            "reminder": {
                                "title": "CT reminder",
                                "reminder_type": "date",
                                "due_date": (_today() + relativedelta(months=3)).isoformat(),
                            },
                        }
                    ],
                },
            )
            assert r.status_code == 201, r.text
            await _inspection_visit(client, auth_headers, vin, on=_today() - timedelta(days=10))
        (engine,) = await _pending(client, auth_headers, vin)
        pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        await _dismiss(client, auth_headers, vin, engine["id"])
        loser: dict = {}
        if keeper == "anchorless":
            loser = await self._loose(client, auth_headers, vin, months=2)
            await self._loose(client, auth_headers, vin, months=3)
        loose = [
            x
            for x in await _inspection_reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] is None
        ]
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert applied["id"] == item["keep_reminder_id"]
        assert applied["id"] in {x["id"] for x in loose}
        # R1-M1: the preview tells what KR does, so the keeper isn't
        # completed: it counts from the newest inspection, else from the law's
        # date off the registration.
        assert item["newer_service"] is None
        anchor = item["anchor"] or {}
        if keeper == "service_older":
            assert (anchor.get("date"), anchor.get("origin")) == (
                (_today() - timedelta(days=10)).isoformat(),
                "history",
            )
        else:
            first = await _first_registration(client, auth_headers, vin)
            assert (anchor.get("kind"), anchor.get("date"), anchor.get("origin")) == (
                "baseline",
                (first + relativedelta(years=4)).isoformat(),
                "registration",
            )
        assert (applied["status"], applied["source"]) == ("pending", INSPECTION_SOURCE)
        assert applied["due_date"] == engine["due_date"] == item["due_date"]
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert mine["id"] == applied["id"]
        if keeper == "anchorless":
            superseded = {x["id"] for x in await _reminders(client, auth_headers, vin, "dismissed")}
            assert loser["id"] in superseded

    @pytest.mark.parametrize(
        "case",
        ["none_on_record", "inspection_before_keeper", "inspection_after_keeper", "service_older"],
    )
    async def test_a_merge_onto_the_engines_rule_lands_on_the_law(
        self, client, auth_headers, db_session, case
    ):
        # M1 (OQ4, KR): the reminder kept is the engine's in this response, on
        # the law's date, whichever way round it and the newest inspection are.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        on = _today() - timedelta(days=10)
        if case == "service_older":
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={
                    "date": (_today() - timedelta(days=100)).isoformat(),
                    "line_items": [
                        {
                            "description": "Contrôle technique",
                            "maintenance_type": INSPECTION_TYPE,
                            "is_inspection": True,
                            "inspection_result": "passed",
                            "reminder": {
                                "title": "CT reminder",
                                "reminder_type": "date",
                                "due_date": (_today() + relativedelta(months=3)).isoformat(),
                            },
                        }
                    ],
                },
            )
            assert r.status_code == 201, r.text
            (loose,) = [
                x
                for x in await _inspection_reminders(client, auth_headers, vin, "pending")
                if x["rule_id"] is None
            ]
            await _inspection_visit(client, auth_headers, vin, on=on)
        elif case == "inspection_before_keeper":
            await _inspection_visit(client, auth_headers, vin, on=on)
            loose = await self._loose(client, auth_headers, vin)
        elif case == "inspection_after_keeper":
            loose = await self._loose(client, auth_headers, vin)
            await db_session.execute(
                update(Reminder)
                .where(Reminder.id == loose["id"])
                .values(
                    created_at=datetime.combine(_today() - timedelta(days=30), datetime.min.time())
                )
            )
            await db_session.commit()
            await _inspection_visit(client, auth_headers, vin, on=on)
        else:
            loose = await self._loose(client, auth_headers, vin)
        (engine,) = await _pending(client, auth_headers, vin)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/reconcile-duplicates",
            headers=auth_headers,
            json={"keep_id": loose["id"], "supersede_ids": [engine["id"]]},
        )
        assert r.status_code == 200, r.text
        kept = r.json()[0]
        assert (kept["id"], kept["status"], kept["source"]) == (
            loose["id"],
            "pending",
            INSPECTION_SOURCE,
        )
        assert kept["due_date"] == engine["due_date"]
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["id"], mine["due_date"]) == (loose["id"], engine["due_date"])
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE

    @pytest.mark.parametrize("via", ["done", "webhook"])
    async def test_marking_a_dismissed_engine_reminder_done_logs_a_pass(
        self, client, auth_headers, db_session, via
    ):
        # K3 (F-8.4): a dismissed automatic reminder marked done is an
        # inspection on that day, so switching it back on plans from it.
        vin, retest = await _french_retest(client, auth_headers, on=_failed_on())
        await _dismiss(client, auth_headers, vin, retest["id"])
        if via == "done":
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/{retest['id']}/done", headers=auth_headers
            )
            assert r.status_code == 200, r.text
        else:
            before = await _setting(db_session, "webhook_ingest_token", "secret-webhook")
            try:
                r = await client.post(
                    "/api/v1/webhooks/reminders/complete",
                    json={"vin": vin, "reminder_id": retest["id"]},
                    headers={"X-Webhook-Token": "secret-webhook"},
                )
                assert r.status_code == 200, r.text
            finally:
                await _setting(db_session, "webhook_ingest_token", before)
        (done,) = [
            x
            for x in await _inspection_reminders(client, auth_headers, vin, "done")
            if x["id"] == retest["id"]
        ]
        assert done["completed_date"] == _today().isoformat()
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            _form("My CT", 2),
        )
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["due_date"], mine["retest"]) == (
            (_today() + relativedelta(months=24)).isoformat(),
            False,
        )

    @pytest.mark.parametrize("row", ["done_again", "dismissed_other"])
    async def test_marking_done_logs_a_pass_only_off_the_engines_dismissed_row(
        self, client, auth_headers, db_session, row
    ):
        # Addendum 4: only a dismissed row of the engine's rule logs a pass. A
        # done one keeps its completion, and another rule's just reads done.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        on = _today() - timedelta(days=10)
        await _inspection_visit(client, auth_headers, vin, on=on)
        (pending,) = await _pending(client, auth_headers, vin)
        if row == "done_again":
            (target,) = await _inspection_reminders(client, auth_headers, vin, "done")
        else:
            r = await client.post(
                f"/api/vehicles/{vin}/reminders",
                headers=auth_headers,
                json={
                    "title": "Wipers",
                    "maintenance_type": "wiper_blades",
                    "recurrence": {"interval_months": 12},
                },
            )
            assert r.status_code == 201, r.text
            target = r.json()
            await _dismiss(client, auth_headers, vin, target["id"])
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{target['id']}/done", headers=auth_headers
        )
        assert r.status_code == 200, r.text
        assert (r.json()["status"], r.json()["completed_date"]) == (
            "done",
            target["completed_date"],
        )
        assert r.json()["completed_line_item_id"] == target["completed_line_item_id"]
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"]) == (pending["id"], pending["due_date"])

    async def test_a_restored_stray_keeps_no_pause_reason(self, client, auth_headers, db_session):
        # E8: only the engine's rule keeps a pause reason through a restore; a
        # stray with its source on another type is a person's.
        vin = await _vehicle(client, auth_headers, country=None)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Oil",
                "maintenance_type": "oil_change",
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        rule_id = r.json()["rule_id"]
        rule = await _rule_row(db_session, rule_id)
        rule.source = INSPECTION_SOURCE
        rule.is_active = False
        rule.inspection_pause_reason = "no_schedule"
        await db_session.commit()
        backup = await export_json(client, auth_headers, vin)
        await _restore(client, auth_headers, db_session, vin, backup)
        db_session.expire_all()
        (restored,) = (
            (await db_session.execute(select(MaintenanceRule).where(MaintenanceRule.vin == vin)))
            .scalars()
            .all()
        )
        assert (restored.source, restored.maintenance_type) == (INSPECTION_SOURCE, "oil_change")
        assert restored.inspection_pause_reason is None

    @pytest.mark.parametrize("via", ["reminder", "rule"])
    async def test_retyping_a_rule_into_the_inspection_leaves_the_engines_alone(
        self, client, auth_headers, db_session, via
    ):
        # F20 (pin): an owner's rule retyped into the inspection is a second rule
        # of the type, so the engine stands down (`two_rules`) as on main.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (engine,) = await _pending(client, auth_headers, vin)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Oil",
                "maintenance_type": "oil_change",
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        mine_id = r.json()["rule_id"]
        if via == "rule":
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/maintenance-rules/{mine_id}",
                {"maintenance_type": INSPECTION_TYPE},
            )
        else:
            (oil,) = [
                x
                for x in await _reminders(client, auth_headers, vin, "pending")
                if x["rule_id"] == mine_id
            ]
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/reminders/{oil['id']}",
                _form("Oil", 12, INSPECTION_TYPE),
            )
        await _reconcile(client, auth_headers, vin)
        row = await _rule_row(db_session, rule_id)
        assert (row.source, row.is_active, row.interval_months) == (INSPECTION_SOURCE, True, 24)
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"]) == (engine["id"], engine["due_date"])
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        outcome = await sync_vehicle(db_session, vehicle)
        assert (outcome.action, outcome.reason) == ("skipped", "two_rules")
        await db_session.rollback()

    async def test_a_one_off_inspection_reminder_leaves_the_engines_rule(
        self, client, auth_headers, db_session
    ):
        # C12 (pin): a one-off of the type is a person's, with no rule.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (engine,) = await _pending(client, auth_headers, vin)
        loose = await self._loose(client, auth_headers, vin)
        assert loose["rule_id"] is None
        row = await _rule_row(db_session, rule_id)
        assert (row.source, row.is_active, row.interval_months) == (INSPECTION_SOURCE, True, 24)
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"]) == (engine["id"], engine["due_date"])

    async def test_retyping_a_stray_into_the_inspection_makes_it_the_owners(
        self, client, auth_headers, db_session
    ):
        # Addendum 7 (Codex R2-H1): a stray with the engine's source retyped
        # into the inspection is the owner's in the same step, or the engine
        # would adopt it and put the law's intervals on it.
        vin = await _vehicle(client, auth_headers)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Oil",
                "maintenance_type": "oil_change",
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        rule_id = r.json()["rule_id"]
        rule = await _rule_row(db_session, rule_id)
        rule.source = INSPECTION_SOURCE
        await db_session.commit()
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"maintenance_type": INSPECTION_TYPE},
        )
        # The only inspection rule, and now the car can be scheduled.
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        vehicle.first_registration_date = _today() - relativedelta(years=5, months=1)
        await db_session.commit()
        await sync_all(db_session)
        (only,) = await _rules(db_session, vin)
        assert (only.id, only.source, only.interval_months) == (rule_id, "manual", 12)

    async def test_stopping_with_a_new_reading_target_makes_it_the_owners_mileage_only(
        self, client, auth_headers, db_session
    ):
        # Section 3's pin: a stop with a distance and no date has nothing to
        # read the age on, so the regular cycle is the one at today's age.
        vin = await _vehicle(client, auth_headers, first_registration=_first_cycle_registration())
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        form = self._stop_form(pending, pending["due_date"]) | {
            "reminder_type": "mileage",
            "due_date": None,
            "due_mileage_km": 150000,
        }
        body = await _put(client, auth_headers, url, form)
        assert (body["reminder_type"], body["due_date"]) == ("mileage", None)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == ("manual", 24, None)

    # -- Fix round 1 ------------------------------------------------------------

    @staticmethod
    async def _clear_first_registration(db_session, vin: str) -> None:
        """The first registration date dropped behind the API, with no sync."""
        await db_session.rollback()
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        vehicle.first_registration_date = None
        await db_session.commit()

    # R1-H1, F-2: with the engine off and the data missing too, there's no
    # regular cycle to hand over, so the switch-on waits for the data.
    @pytest.mark.parametrize(
        ("site", "fixture"),
        [
            ("reminder_put", "disabled"),
            ("reminder_put", "archived"),
            ("rule_put", "disabled"),
            ("rule_put", "archived"),
            ("create", "disabled"),
            ("create", "archived"),
            ("create_with_start", "disabled"),
            ("pack", "disabled"),
            ("pack", "archived"),
            ("follow_up", "disabled"),
            ("one_off", "disabled"),
            ("merge", "disabled_kept"),
        ],
    )
    async def test_a_switch_on_with_the_engine_off_and_no_regular_cycle_is_refused(
        self, client, auth_headers, db_session, test_user, site, fixture
    ):
        vin, retest = await _french_retest(client, auth_headers, on=_today() - timedelta(days=5))
        rule_id = retest["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{retest['id']}"
        stored = {"interval_months": 2}
        pack_id = None
        if site == "pack":
            pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        if fixture == "disabled_kept":
            await _put(client, auth_headers, url, self._stop_form(retest, retest["due_date"]))
        else:
            await _dismiss(client, auth_headers, vin, retest["id"])
            await _edit_vehicle(client, auth_headers, vin, first_registration_date=None)
        if fixture == "archived":
            r = await client.post(
                f"/api/vehicles/{vin}/archive",
                headers=auth_headers,
                json={"reason": "Sold", "visible": True},
            )
            assert r.status_code == 200, r.text
        else:
            await _auto_schedule(db_session, test_user["id"], False)
        if fixture == "disabled_kept":
            # A vehicle edit would sync and dismiss the kept reminder.
            await self._clear_first_registration(db_session, vin)
        pair = await _pair(db_session, rule_id)
        paused_for = (await _rule_row(db_session, rule_id)).inspection_pause_reason
        detail = maintenance_service.DATA_GAP_DETAILS["no_first_registration_date"]
        r = None
        try:
            if site == "reminder_put":
                r = await client.put(
                    url,
                    headers=auth_headers,
                    json=_form(retest["title"], 0) | {"recurrence": stored},
                )
            elif site == "rule_put":
                r = await client.put(
                    f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
                    headers=auth_headers,
                    json={"is_active": True},
                )
            elif site in ("create", "create_with_start"):
                payload: dict = {
                    "title": "My CT",
                    "maintenance_type": INSPECTION_TYPE,
                    "recurrence": stored,
                }
                if site == "create_with_start":
                    payload["anchor"] = {"date": (_today() - timedelta(days=2)).isoformat()}
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders", headers=auth_headers, json=payload
                )
            elif site == "pack":
                item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
                assert (item["rule_action"], item["skip_code"], item["skip_reason"]) == (
                    "skip",
                    "no_first_registration_date",
                    detail,
                )
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/apply-pack",
                    headers=auth_headers,
                    json={"pack_id": pack_id},
                )
                assert r.status_code == 201, r.text
                assert r.json() == []
            elif site == "follow_up":
                visit = await self._follow_up(client, auth_headers, vin, 2)
                assert visit["line_items"][0]["id"] is not None
            elif site == "one_off":
                loose = await self._loose(client, auth_headers, vin)
                r = await client.put(
                    f"/api/vehicles/{vin}/reminders/{loose['id']}",
                    headers=auth_headers,
                    json=_form("CT at the garage", 2),
                )
            else:
                loose = await self._loose(client, auth_headers, vin)
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/reconcile-duplicates",
                    headers=auth_headers,
                    json={"keep_id": loose["id"], "supersede_ids": [retest["id"]]},
                )
            if site not in ("pack", "follow_up"):
                assert r is not None
                assert r.status_code == 422, r.text
                assert r.json()["detail"] == detail
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            if pack_id is not None:
                await self._drop_pack(db_session, pack_id)
        rule = await _rule_row(db_session, rule_id)
        # Not a manual rule every two months: it waits as it was.
        assert (rule.source, rule.is_active, rule.interval_months) == (
            INSPECTION_SOURCE,
            False,
            2,
        )
        assert rule.inspection_pause_reason == paused_for
        assert await _pair(db_session, rule_id) == pair
        mine = [
            x["id"]
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ]
        assert mine == ([retest["id"]] if fixture == "disabled_kept" else [])

    async def test_a_pack_done_today_reads_the_retest_off_the_engines_plan(
        self, client, auth_headers, db_session
    ):
        # R1-H2: a done re-test retyped away leaves the pending row's flag
        # stale. The apply's pass reads the plan, as the preview does.
        vin = await _vehicle(
            client, auth_headers, first_registration=_today() - relativedelta(years=3, months=8)
        )
        await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")
        (retest,) = await _pending(client, auth_headers, vin)
        assert retest["retest"] is True
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{retest['id']}/done", headers=auth_headers
        )
        assert r.status_code == 200, r.text
        mine = (_today() + relativedelta(months=24)).isoformat()
        (regular,) = await _pending(client, auth_headers, vin)
        assert (regular["retest"], regular["due_date"]) == (False, mine)
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            {"maintenance_type": "oil_change"},
        )
        pack_id, key = await self._save_pack(client, auth_headers, vin, regular["rule"]["id"])
        body = {"pack_id": pack_id, "anchors": {key: {"done_today": True}}}
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert (item["due_date"], applied["due_date"], applied["retest"]) == (mine, mine, False)

    @pytest.mark.parametrize("state", ["active", "stopped"])
    async def test_a_start_with_the_engine_off_reads_the_regular_cycle_at_the_start(
        self, client, auth_headers, db_session, test_user, state
    ):
        # R1-H3, F-5: a Dutch petrol car of seven years two months. Its APK
        # falls when it's eight (yearly), the start the owner gives at six
        # (every two years), and the start's cycle is the one that counts.
        first = _today() - relativedelta(years=7, months=2)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        stored = {"interval_months": pending["rule"]["interval_months"]}
        if state == "stopped":
            await _dismiss(client, auth_headers, vin, pending["id"])
        start = _today() - relativedelta(months=14)
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            r = await client.post(
                f"/api/vehicles/{vin}/reminders",
                headers=auth_headers,
                json={
                    "title": "My APK",
                    "maintenance_type": INSPECTION_TYPE,
                    "recurrence": stored,
                    "anchor": {"date": start.isoformat()},
                },
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        assert r.json()["due_date"] == (start + relativedelta(months=24)).isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 24)

    @pytest.mark.parametrize("start", ["done_today", "same_day_service"])
    async def test_an_off_engine_pack_counts_a_new_start_from_itself(
        self, client, auth_headers, db_session, test_user, start
    ):
        # R1-H4: a pack that records a start takes the rule over on a cycle
        # counted from it, so the date the re-test showed isn't kept.
        vin, retest = await _french_retest(client, auth_headers, on=_today())
        rule_id = retest["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        url = f"/api/vehicles/{vin}/reminders/{retest['id']}"
        await _put(client, auth_headers, url, self._stop_form(retest, retest["due_date"]))
        choice: dict = {"done_today": True}
        if start == "same_day_service":
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={
                    "date": _today().isoformat(),
                    "line_items": [{"description": "Garage visit"}],
                },
            )
            assert r.status_code == 201, r.text
            choice = {"line_item_id": r.json()["line_items"][0]["id"]}
        body = {"pack_id": pack_id, "anchors": {key: choice}}
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        mine = (_today() + relativedelta(months=24)).isoformat()
        assert (item["interval_months"], item["due_date"], applied["due_date"]) == (24, mine, mine)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("pack", True, 24)
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_an_off_engine_pack_on_a_live_rule_counts_done_today_at_todays_age(
        self, client, auth_headers, db_session, test_user
    ):
        # R1-H4 on a rule the engine still holds on: a Dutch petrol car of six
        # and a bit. Its APK falls at eight (yearly from seven), but done today
        # it's tested at six, so the cycle is two years from today, and so is
        # the window: the age picks a due date whose two months differ in length.
        def lead(due: date) -> int:
            return (due - (due - relativedelta(months=2))).days

        mine_day = _today() + relativedelta(months=24)
        months = next(
            m
            for m in range(1, 12)
            if lead(_today() - relativedelta(years=6, months=m) + relativedelta(years=8))
            != lead(mine_day)
        )
        first = _today() - relativedelta(years=6, months=months)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (pending,) = await _pending(client, auth_headers, vin)
        assert pending["due_date"] == (first + relativedelta(years=8)).isoformat()
        rule_id = pending["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        body = {"pack_id": pack_id, "anchors": {key: {"done_today": True}}}
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        mine = mine_day.isoformat()
        assert (item["interval_months"], item["due_date"], applied["due_date"]) == (24, mine, mine)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months, rule.lead_days) == (
            "pack",
            True,
            24,
            lead(mine_day),
        )
        assert await _pair(db_session, rule_id) == (None, None)

    @pytest.mark.parametrize("order", ["inspection_first", "oil_first"])
    async def test_a_pack_naming_one_service_for_two_items_is_refused(
        self, client, auth_headers, db_session, order
    ):
        # R1-H5: one service can't be the inspection and the oil change both;
        # the second item would retype what the first just scheduled from.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Oil",
                "maintenance_type": "oil_change",
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        oil = r.json()
        rule_ids = [rule.id, oil["rule_id"]]
        if order == "oil_first":
            rule_ids.reverse()
        r = await client.post(
            "/api/reminder-packs",
            headers=auth_headers,
            json={"vin": vin, "name": f"Two {vin[-6:]}", "rule_ids": rule_ids},
        )
        assert r.status_code == 201, r.text
        pack_id = r.json()["id"]
        keys = {i["maintenance_type"]: i["key"] for i in r.json()["reminders"]}
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": (_today() - timedelta(days=3)).isoformat(),
                "line_items": [{"description": "Garage visit"}],
            },
        )
        assert r.status_code == 201, r.text
        line_item_id = r.json()["line_items"][0]["id"]
        (engine,) = await _pending(client, auth_headers, vin)
        same = {"line_item_id": line_item_id}
        body = {
            "pack_id": pack_id,
            "anchors": {keys[INSPECTION_TYPE]: same, keys["oil_change"]: same},
        }
        try:
            for path in ("apply-pack/preview", "apply-pack"):
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders/{path}", headers=auth_headers, json=body
                )
                assert r.status_code == 422, r.text
                assert r.json()["detail"] == maintenance_service.PACK_SHARED_SERVICE
        finally:
            await self._drop_pack(db_session, pack_id)
        (still,) = await _pending(client, auth_headers, vin)
        assert (still["id"], still["due_date"]) == (engine["id"], engine["due_date"])
        oil_now = [
            (x["id"], x["due_date"])
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == oil["rule_id"]
        ]
        assert oil_now == [(oil["id"], oil["due_date"])]
        r = await client.get(f"/api/vehicles/{vin}/service-visits", headers=auth_headers)
        assert r.status_code == 200, r.text
        typed = [
            li["maintenance_type"]
            for v in r.json()["visits"]
            for li in v["line_items"]
            if li["id"] == line_item_id
        ]
        assert typed == [None]

    async def test_a_pack_on_a_dismissed_first_cycle_counts_from_the_registration(
        self, client, auth_headers, db_session
    ):
        # R1-M1: nothing on record, so the engine counts from the first
        # registration date, and the preview says so instead of "from today".
        first = _first_cycle_registration()
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (engine,) = await _pending(client, auth_headers, vin)
        pack_id, _key = await self._save_pack(client, auth_headers, vin, engine["rule"]["id"])
        await _dismiss(client, auth_headers, vin, engine["id"])
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        anchor = item["anchor"]
        assert (anchor["kind"], anchor["date"], anchor["origin"]) == (
            "baseline",
            first.isoformat(),
            "registration",
        )
        (applied,) = r.json()
        assert (applied["anchor_kind"], applied["anchor_date"]) == ("baseline", first.isoformat())
        assert applied["due_date"] == item["due_date"] == engine["due_date"]

    # -- Fix round 2 ------------------------------------------------------------

    @pytest.mark.parametrize("whose", ["person", "engine"])
    async def test_a_pack_preview_counts_from_a_pass_marked_after_the_service(
        self, client, auth_headers, db_session, whose
    ):
        # R1-M1: a service, then a later pass ticked off with no service, then
        # the next reminder dismissed. Apply counts from the pass, so the
        # preview has to say so, not the older service.
        vin = await _vehicle(
            client, auth_headers, first_registration=_today() - relativedelta(years=5)
        )
        kind, title = ("oil_change", "Oil change") if whose == "person" else (INSPECTION_TYPE, "CT")
        line: dict = {"description": title, "maintenance_type": kind}
        if whose == "engine":
            line |= {"category": "Inspection", "is_inspection": True, "inspection_result": "passed"}
        else:
            line |= {"reminder": {"title": title, "recurrence": {"interval_months": 6}}}
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={"date": (_today() - timedelta(days=60)).isoformat(), "line_items": [line]},
        )
        assert r.status_code == 201, r.text
        (pending,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["maintenance_type"] == kind
        ]
        assert (pending["anchor_kind"], pending["anchor_date"]) == (
            "service",
            (_today() - timedelta(days=60)).isoformat(),
        )
        pack_id, _key = await self._save_pack(client, auth_headers, vin, pending["rule"]["id"])
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{pending['id']}/done", headers=auth_headers
        )
        assert r.status_code == 200, r.text
        (successor,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["maintenance_type"] == kind
        ]
        await _dismiss(client, auth_headers, vin, successor["id"])
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert (applied["anchor_kind"], applied["anchor_date"]) == (
            "completion",
            _today().isoformat(),
        )
        anchor = item["anchor"] or {}
        assert (anchor.get("kind"), anchor.get("date")) == ("completion", _today().isoformat())
        assert item["due_date"] == applied["due_date"]

    @pytest.mark.parametrize("keeper", ["service", "baseline"])
    async def test_a_pack_preview_lets_a_later_pass_complete_the_adopted_reminder(
        self, client, auth_headers, db_session, keeper
    ):
        # R1-M1 with a reminder to adopt: a one-off oil change off an older
        # service. The pass ticked off since is newer, so apply completes the
        # one-off with it and counts from the pass, and the preview does too.
        # On a placeholder baseline of today the pass replaces it instead (F-3).
        vin = await _vehicle(client, auth_headers)

        async def oil_visit(days_ago: int, reminder: dict) -> None:
            r = await client.post(
                f"/api/vehicles/{vin}/service-visits",
                headers=auth_headers,
                json={
                    "date": (_today() - timedelta(days=days_ago)).isoformat(),
                    "line_items": [
                        {
                            "description": "Oil change",
                            "maintenance_type": "oil_change",
                            "reminder": {"title": "Oil change"} | reminder,
                        }
                    ],
                },
            )
            assert r.status_code == 201, r.text

        async def oil_pending() -> list[dict]:
            pending = await _reminders(client, auth_headers, vin, "pending")
            return [x for x in pending if x["maintenance_type"] == "oil_change"]

        await oil_visit(60, {"recurrence": {"interval_months": 6}})
        (pending,) = await oil_pending()
        pack_id, _key = await self._save_pack(client, auth_headers, vin, pending["rule"]["id"])
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{pending['id']}/done", headers=auth_headers
        )
        assert r.status_code == 200, r.text
        (successor,) = await oil_pending()
        await _dismiss(client, auth_headers, vin, successor["id"])
        due = (_today() + timedelta(days=90)).isoformat()
        await oil_visit(30, {"reminder_type": "date", "due_date": due})
        (loose,) = await oil_pending()
        assert (loose["rule_id"], loose["anchor_date"]) == (
            None,
            (_today() - timedelta(days=30)).isoformat(),
        )
        if keeper == "baseline":
            await db_session.execute(
                update(Reminder)
                .where(Reminder.id == loose["id"])
                .values(anchor_kind="baseline", anchor_date=_today())
            )
            await db_session.commit()
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert (applied["anchor_kind"], applied["anchor_date"]) == (
            "completion",
            _today().isoformat(),
        )
        assert item["keep_reminder_id"] == loose["id"]
        anchor = item["anchor"] or {}
        assert (anchor.get("kind"), anchor.get("date")) == ("completion", _today().isoformat())
        assert item["due_date"] == applied["due_date"]
        # F-4: no service to name, so the anchor itself says what completes it.
        assert (item["newer_service"], anchor.get("origin"), anchor.get("note")) == (
            (
                None,
                "completion",
                "a newer completion completes this reminder and starts the next cycle",
            )
            if keeper == "service"
            else (None, "completion", "an older completion replaces the placeholder baseline")
        )

    async def test_a_pack_preview_names_an_older_service_over_a_placeholder_baseline(
        self, client, auth_headers, db_session
    ):
        # Round 4 F-3's other half: an older service replacing the placeholder
        # baseline is history, the matching service the dialog names.
        vin = await _vehicle(client, auth_headers)
        serviced = _today() - timedelta(days=60)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": serviced.isoformat(),
                "line_items": [
                    {
                        "description": "Oil change",
                        "maintenance_type": "oil_change",
                        "reminder": {"title": "Oil change", "recurrence": {"interval_months": 6}},
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        (pending,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["maintenance_type"] == "oil_change"
        ]
        pack_id, _key = await self._save_pack(client, auth_headers, vin, pending["rule"]["id"])
        await db_session.execute(
            update(Reminder)
            .where(Reminder.id == pending["id"])
            .values(anchor_kind="baseline", anchor_date=_today(), line_item_id=None)
        )
        await db_session.commit()
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
        finally:
            await self._drop_pack(db_session, pack_id)
        assert item["keep_reminder_id"] == pending["id"]
        anchor = item["anchor"] or {}
        assert (
            anchor.get("kind"),
            anchor.get("date"),
            anchor.get("origin"),
            anchor.get("note"),
        ) == (
            "service",
            serviced.isoformat(),
            "history",
            "an older service replaces the placeholder baseline",
        )

    async def test_an_off_engine_pack_counts_a_chosen_service_at_its_own_age(
        self, client, auth_headers, db_session, test_user
    ):
        # R2-H1: the rule's reminder was dismissed, so nothing is pending and
        # the service the pack picks is the start. A Dutch petrol car of seven
        # serviced at six: two years from the service, not the yearly cycle.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        await _dismiss(client, auth_headers, vin, pending["id"])
        serviced = first + relativedelta(years=6, months=1)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={"date": serviced.isoformat(), "line_items": [{"description": "Garage visit"}]},
        )
        assert r.status_code == 201, r.text
        body = {
            "pack_id": pack_id,
            "anchors": {key: {"line_item_id": r.json()["line_items"][0]["id"]}},
        }
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        mine = (serviced + relativedelta(months=24)).isoformat()
        assert (item["interval_months"], item["due_date"], applied["due_date"]) == (24, mine, mine)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("pack", True, 24)

    async def test_an_off_engine_pack_picking_an_older_service_keeps_the_shown_date(
        self, client, auth_headers, db_session, test_user
    ):
        # R2-H1's other side: with a reminder pending, a service older than its
        # own start isn't a new one, so the date the re-test showed is kept.
        vin, retest = await _french_retest(client, auth_headers, on=_today())
        rule_id = retest["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        url = f"/api/vehicles/{vin}/reminders/{retest['id']}"
        await _put(client, auth_headers, url, self._stop_form(retest, retest["due_date"]))
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": (_today() - timedelta(days=400)).isoformat(),
                "line_items": [{"description": "Garage visit"}],
            },
        )
        assert r.status_code == 201, r.text
        body = {
            "pack_id": pack_id,
            "anchors": {key: {"line_item_id": r.json()["line_items"][0]["id"]}},
        }
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert (item["due_date"], applied["due_date"]) == (retest["due_date"], retest["due_date"])
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("pack", True, 24)

    # -- Fix round 3 ------------------------------------------------------------

    async def test_an_off_engine_pack_counts_the_newest_inspection_at_its_own_age(
        self, client, auth_headers, db_session, test_user
    ):
        # F-1 (Fable's repro): nothing pending and nothing picked, so the pack
        # counts from the newest inspection on record, and that's the start. A
        # Dutch petrol car of seven, passed at six: two years from that test.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        passed = first + relativedelta(years=6, months=1)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": passed.isoformat(),
                "line_items": [
                    {
                        "description": "APK",
                        "category": "Inspection",
                        "maintenance_type": INSPECTION_TYPE,
                        "is_inspection": True,
                        "inspection_result": "passed",
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        (pending,) = await _pending(client, auth_headers, vin)
        mine = (passed + relativedelta(months=24)).isoformat()
        assert pending["due_date"] == mine
        rule_id = pending["rule"]["id"]
        pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        await _dismiss(client, auth_headers, vin, pending["id"])
        body = {"pack_id": pack_id}
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert (item["interval_months"], item["due_date"], applied["due_date"]) == (24, mine, mine)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("pack", True, 24)

    @pytest.mark.parametrize("site", ["reminder_put", "rule_put", "create"])
    async def test_an_off_engine_switch_on_counts_the_newest_inspection_at_its_own_age(
        self, client, auth_headers, db_session, test_user, site
    ):
        # F-1 at the person sites: nothing pending, so the newest inspection
        # on record is where the cycle counts from, at the car's age on it. A
        # Dutch petrol car of seven, passed at six: two years from that test.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        passed = first + relativedelta(years=6, months=1)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": passed.isoformat(),
                "line_items": [
                    {
                        "description": "APK",
                        "category": "Inspection",
                        "maintenance_type": INSPECTION_TYPE,
                        "is_inspection": True,
                        "inspection_result": "passed",
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        (pending,) = await _pending(client, auth_headers, vin)
        mine = (passed + relativedelta(months=24)).isoformat()
        assert pending["due_date"] == mine
        rule_id = pending["rule"]["id"]
        stored = {"interval_months": pending["rule"]["interval_months"]}
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            if site == "reminder_put":
                r = await client.put(
                    f"/api/vehicles/{vin}/reminders/{pending['id']}",
                    headers=auth_headers,
                    json=_form(pending["title"], 0) | {"recurrence": stored},
                )
            elif site == "rule_put":
                r = await client.put(
                    f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
                    headers=auth_headers,
                    json={"is_active": True},
                )
            else:
                r = await client.post(
                    f"/api/vehicles/{vin}/reminders",
                    headers=auth_headers,
                    json={
                        "title": "APK",
                        "maintenance_type": INSPECTION_TYPE,
                        "recurrence": stored,
                    },
                )
            assert r.status_code in (200, 201), r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 24)
        (now,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ]
        assert now["due_date"] == mine

    @pytest.mark.parametrize("state", ["newer", "own", "own_newer", "baseline", "done"])
    async def test_an_off_engine_put_making_a_loose_reminder_repeat_reads_the_age_it_counts_from(
        self, client, auth_headers, db_session, test_user, state
    ):
        # F-1 (rounds 4 and 7): a one-off inspection reminder off the APK at six,
        # made repeating with the engine off. The cycle is the one at the event
        # the next reconcile leaves it counting from: the newer APK at seven
        # (yearly), else its own (two years at six, yearly once seven), and any
        # real event over a placeholder baseline. A done one is history.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        at_six = first + relativedelta(years=6, months=1)
        at_seven = first + relativedelta(years=7, months=1)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": at_six.isoformat(),
                "line_items": [
                    {
                        "description": "APK",
                        "category": "Inspection",
                        "maintenance_type": INSPECTION_TYPE,
                        "is_inspection": True,
                        "inspection_result": "passed",
                        "reminder": {
                            "title": "APK at the garage",
                            "reminder_type": "date",
                            "due_date": (_today() + timedelta(days=30)).isoformat(),
                        },
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        if state in ("newer", "done"):
            await _inspection_visit(client, auth_headers, vin, on=at_seven)
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        stored = pending["rule"]["interval_months"]
        assert stored == (12 if state in ("newer", "done") else 24)
        (loose,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] is None and x["maintenance_type"] == INSPECTION_TYPE
        ]
        assert (loose["anchor_kind"], loose["anchor_date"]) == ("service", at_six.isoformat())
        if state in ("own_newer", "baseline"):
            # A row counting from today: marked done in a pack, or a placeholder.
            kind = "completion" if state == "own_newer" else "baseline"
            await db_session.execute(
                update(Reminder)
                .where(Reminder.id == loose["id"])
                .values(anchor_kind=kind, anchor_date=_today(), line_item_id=None)
            )
            await db_session.commit()
        if state == "done":
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/{loose['id']}/done", headers=auth_headers
            )
            assert r.status_code == 200, r.text
            (pending,) = await _pending(client, auth_headers, vin)
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            r = await client.put(
                f"/api/vehicles/{vin}/reminders/{loose['id']}",
                headers=auth_headers,
                json=_form(loose["title"], stored),
            )
            assert r.status_code == 200, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        rule = await _rule_row(db_session, rule_id)
        if state == "done":
            assert r.json()["status"] == "done"
            assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, 12)
            return
        # The next reconcile keeps the cycle the PUT read (fix 7).
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        counts_from, months = {
            "newer": (at_seven, 12),
            "own": (at_six, 24),
            "own_newer": (_today(), 12),
            "baseline": (at_six, 24),
        }[state]
        (after,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ]
        assert (after["anchor_date"], after["due_date"]) == (
            counts_from.isoformat(),
            (counts_from + relativedelta(months=months)).isoformat(),
        )
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("manual", True, months)
        assert (after["id"] == loose["id"]) is (state != "newer")

    async def _loose_oil_follow_up(
        self, client, headers, vin: str, on: date, *, delete_service: bool = False
    ) -> dict:
        """A one-off oil change follow-up, no rule, anchored on its service,
        or on a deleted one (the link goes, ON DELETE SET NULL)."""
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=headers,
            json={
                "date": on.isoformat(),
                "line_items": [
                    {
                        "description": "Oil change",
                        "maintenance_type": "oil_change",
                        "reminder": {
                            "title": "Oil change",
                            "reminder_type": "date",
                            "due_date": (_today() + timedelta(days=30)).isoformat(),
                        },
                    },
                    {"description": "Wiper blades"},
                ],
            },
        )
        assert r.status_code == 201, r.text
        if delete_service:
            visit = r.json()
            r = await client.delete(
                f"/api/vehicles/{vin}/service-visits/{visit['id']}"
                f"/line-items/{visit['line_items'][0]['id']}",
                headers=headers,
            )
            assert r.status_code == 204, r.text
        (loose,) = [
            x
            for x in await _reminders(client, headers, vin, "pending")
            if x["rule_id"] is None and x["maintenance_type"] == "oil_change"
        ]
        assert (loose["anchor_kind"], loose["anchor_date"]) == ("service", on.isoformat())
        assert (loose["line_item_id"] is None) is delete_service
        return loose

    @staticmethod
    def _state(reminder: dict, rule: MaintenanceRule) -> tuple:
        return (
            reminder["anchor_kind"],
            reminder["anchor_date"],
            reminder["line_item_id"],
            reminder["due_date"],
            rule.interval_months,
        )

    @pytest.mark.parametrize("state", ["retyped", "retyped_no_history", "deleted_service"])
    async def test_an_off_engine_put_retyping_a_loose_reminder_into_inspection_lands_where_reconcile_does(
        self, client, auth_headers, db_session, test_user, state
    ):
        # Fix 8: an oil follow-up from the oil change at seven, retyped to the
        # inspection and made repeating in one save with the engine off. Its
        # service is another type's work, so reconcile counts it from the APK
        # at six (two years) or, with none, from today; the save does the same.
        # A deleted service is step 0's to replace too.
        history = state != "retyped_no_history"
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        at_six = first + relativedelta(years=6, months=1)
        if history:
            await _inspection_visit(client, auth_headers, vin, on=at_six)
        loose = await self._loose_oil_follow_up(
            client,
            auth_headers,
            vin,
            first + relativedelta(years=7, months=1),
            delete_service=state == "deleted_service",
        )
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        stored = pending["rule"]["interval_months"]
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            r = await client.put(
                f"/api/vehicles/{vin}/reminders/{loose['id']}",
                headers=auth_headers,
                json=_form(loose["title"], stored),
            )
            assert r.status_code == 200, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        edited = self._state(r.json(), await _rule_row(db_session, rule_id))
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        (after,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["id"] == loose["id"]
        ]
        assert self._state(after, await _rule_row(db_session, rule_id)) == edited
        if history:
            assert (edited[0], edited[1], edited[3], edited[4]) == (
                "service",
                at_six.isoformat(),
                (at_six + relativedelta(months=24)).isoformat(),
                24,
            )
        else:
            # Step 0 drops the oil service's link with it.
            assert (edited[0], edited[1], edited[2]) == ("baseline", _today().isoformat(), None)

    async def test_an_off_engine_put_making_a_loose_reminder_repeat_counts_from_its_visit_as_it_is_now(
        self, client, auth_headers, db_session, test_user
    ):
        # Fix 8: a loose follow-up keeps its visit's old date when the visit is
        # moved (nothing reconciles a rule-less row). Step 0 re-reads it, so the
        # save that makes it repeat counts from the moved date too.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        at_six = first + relativedelta(years=6, months=1)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": at_six.isoformat(),
                "line_items": [
                    {
                        "description": "APK",
                        "category": "Inspection",
                        "maintenance_type": INSPECTION_TYPE,
                        "is_inspection": True,
                        "inspection_result": "passed",
                        "reminder": {
                            "title": "APK at the garage",
                            "reminder_type": "date",
                            "due_date": (_today() + timedelta(days=30)).isoformat(),
                        },
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        moved = at_six - relativedelta(months=1)
        r = await client.put(
            f"/api/vehicles/{vin}/service-visits/{r.json()['id']}",
            headers=auth_headers,
            json={"date": moved.isoformat()},
        )
        assert r.status_code == 200, r.text
        (loose,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] is None and x["maintenance_type"] == INSPECTION_TYPE
        ]
        assert loose["anchor_date"] == at_six.isoformat()
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        stored = pending["rule"]["interval_months"]
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            r = await client.put(
                f"/api/vehicles/{vin}/reminders/{loose['id']}",
                headers=auth_headers,
                json=_form(loose["title"], stored),
            )
            assert r.status_code == 200, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
        edited = self._state(r.json(), await _rule_row(db_session, rule_id))
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        (after,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["id"] == loose["id"]
        ]
        assert self._state(after, await _rule_row(db_session, rule_id)) == edited
        assert (edited[0], edited[1], edited[3], edited[4]) == (
            "service",
            moved.isoformat(),
            (moved + relativedelta(months=24)).isoformat(),
            24,
        )

    async def test_an_off_engine_pack_adopting_a_keeper_retyped_into_inspection_reads_where_reconcile_counts(
        self, client, auth_headers, db_session, test_user
    ):
        # Fix 8, the pack: the same oil follow-up retyped to the inspection but
        # left one-off, then adopted by a pack with the engine off. Apply's
        # reconcile counts it from the APK at six, so the cycle is the one at
        # six (two years) and the preview shows the date apply writes.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        at_six = first + relativedelta(years=6, months=1)
        await _inspection_visit(client, auth_headers, vin, on=at_six)
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        loose = await self._loose_oil_follow_up(
            client, auth_headers, vin, first + relativedelta(years=7, months=1)
        )
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{loose['id']}",
            headers=auth_headers,
            json={"title": loose["title"], "maintenance_type": INSPECTION_TYPE, "recurrence": None},
        )
        assert r.status_code == 200, r.text
        assert (r.json()["rule_id"], r.json()["maintenance_type"]) == (None, INSPECTION_TYPE)
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert applied["id"] == item["keep_reminder_id"] == loose["id"]
        edited = self._state(applied, await _rule_row(db_session, rule_id))
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        (after,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["id"] == loose["id"]
        ]
        assert self._state(after, await _rule_row(db_session, rule_id)) == edited
        due = (at_six + relativedelta(months=24)).isoformat()
        assert (edited[0], edited[1], edited[3], edited[4]) == (
            "service",
            at_six.isoformat(),
            due,
            24,
        )
        anchor = item["anchor"] or {}
        assert (anchor.get("date"), item["interval_months"], item["due_date"]) == (
            at_six.isoformat(),
            24,
            due,
        )

    async def test_an_off_engine_pack_counts_a_keeper_retyped_into_inspection_with_no_history_from_today(
        self, client, auth_headers, db_session, test_user
    ):
        # Fix 9: as fix 8's pack case, with no inspection on record. Apply's
        # reconcile re-anchors the keeper on today's baseline, so the preview
        # counts from today at the car's age today (yearly at seven), as apply does.
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (pending,) = await _pending(client, auth_headers, vin)
        rule_id = pending["rule"]["id"]
        pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        loose = await self._loose_oil_follow_up(
            client, auth_headers, vin, first + relativedelta(years=7, months=1)
        )
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{loose['id']}",
            headers=auth_headers,
            json={"title": loose["title"], "maintenance_type": INSPECTION_TYPE, "recurrence": None},
        )
        assert r.status_code == 200, r.text
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack",
                headers=auth_headers,
                json={"pack_id": pack_id},
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert applied["id"] == item["keep_reminder_id"] == loose["id"]
        edited = self._state(applied, await _rule_row(db_session, rule_id))
        r = await client.post(f"/api/vehicles/{vin}/reminders/reconcile", headers=auth_headers)
        assert r.status_code == 200, r.text
        (after,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["id"] == loose["id"]
        ]
        assert self._state(after, await _rule_row(db_session, rule_id)) == edited
        due = (_today() + relativedelta(months=12)).isoformat()
        assert edited == ("baseline", _today().isoformat(), None, due, 12)
        anchor = item["anchor"] or {}
        assert (
            anchor.get("kind"),
            anchor.get("date"),
            item["interval_months"],
            item["due_date"],
        ) == (
            "baseline",
            _today().isoformat(),
            12,
            due,
        )

    async def test_an_off_engine_pack_on_an_anchorless_reminder_reads_its_due_dates_age(
        self, client, auth_headers, db_session, test_user
    ):
        # F-2: a legacy reminder with no anchor is still pending, so a service
        # the pack picks isn't the start: the cycle is the one at the age on the
        # due date it shows. A Dutch petrol car of seven, due at eight (yearly).
        first = _today() - relativedelta(years=7, months=3)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (pending,) = await _pending(client, auth_headers, vin)
        assert pending["due_date"] == (first + relativedelta(years=8)).isoformat()
        rule_id = pending["rule"]["id"]
        pack_id, key = await self._save_pack(client, auth_headers, vin, rule_id)
        serviced = first + relativedelta(years=6, months=1)
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={"date": serviced.isoformat(), "line_items": [{"description": "Garage visit"}]},
        )
        assert r.status_code == 201, r.text
        choice = {"line_item_id": r.json()["line_items"][0]["id"]}
        # Behind the API, after the visit: its sync would anchor the reminder again.
        await db_session.execute(
            update(Reminder)
            .where(Reminder.id == pending["id"])
            .values(anchor_kind=None, anchor_date=None, anchor_odometer_km=None)
        )
        await db_session.commit()
        body = {"pack_id": pack_id, "anchors": {key: choice}}
        await _auto_schedule(db_session, test_user["id"], False)
        try:
            item = await self._preview(client, auth_headers, vin, body)
            r = await client.post(
                f"/api/vehicles/{vin}/reminders/apply-pack", headers=auth_headers, json=body
            )
            assert r.status_code == 201, r.text
        finally:
            await _auto_schedule(db_session, test_user["id"], True)
            await self._drop_pack(db_session, pack_id)
        (applied,) = r.json()
        assert item["interval_months"] == 12
        assert item["due_date"] == applied["due_date"]
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == ("pack", True, 12)

    @pytest.mark.parametrize("row", ["retyped", "stale"])
    async def test_marking_done_logs_no_pass_off_a_row_the_engine_doesnt_read(
        self, client, auth_headers, db_session, row
    ):
        # R1-M2, F-3: K3 is for the stopped rule's own dismissed reminder. A
        # row retyped away, or a stale one beside a live reminder, just reads done.
        failed_on = _today() - timedelta(days=10)
        vin, retest = await _french_retest(client, auth_headers, on=failed_on)
        rule_id = retest["rule"]["id"]
        await _dismiss(client, auth_headers, vin, retest["id"])
        url = f"/api/vehicles/{vin}/reminders/{retest['id']}"
        rule_url = f"/api/vehicles/{vin}/maintenance-rules/{rule_id}"
        live: dict = {}
        if row == "retyped":
            await _put(client, auth_headers, url, {"maintenance_type": "oil_change"})
        else:
            await _put(client, auth_headers, rule_url, {"is_active": True})
            (live,) = await _pending(client, auth_headers, vin)
            assert live["id"] != retest["id"]
        r = await client.post(f"{url}/done", headers=auth_headers)
        assert r.status_code == 200, r.text
        assert (r.json()["status"], r.json()["completed_date"]) == ("done", None)
        if row == "retyped":
            await _put(client, auth_headers, rule_url, {"is_active": True})
        (mine,) = await _pending(client, auth_headers, vin)
        if row == "stale":
            assert (mine["id"], mine["due_date"], mine["anchor_date"]) == (
                live["id"],
                live["due_date"],
                live["anchor_date"],
            )
        # No inspection today on record: still the re-test after the failure.
        assert (mine["due_date"], mine["retest"]) == (
            (failed_on + relativedelta(months=2)).isoformat(),
            True,
        )

    async def test_marking_the_dismissed_reminder_done_wakes_a_stale_engine_pause(
        self, client, auth_headers, db_session
    ):
        # F-7, K3's reconcile: the engine paused the rule for a cause that's
        # gone since, with no sync in between (a profile an update fixed, say).
        # The pass it logs wakes the rule, counted from today.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        (pending,) = await _pending(client, auth_headers, vin)
        await _engine_pause(db_session, rule_id, dismiss=True)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders/{pending['id']}/done", headers=auth_headers
        )
        assert r.status_code == 200, r.text
        assert r.json()["completed_date"] == _today().isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.inspection_pause_reason) == (
            INSPECTION_SOURCE,
            True,
            None,
        )
        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()

    @pytest.mark.parametrize("shape", ["omitted", "explicit_null"])
    async def test_retyping_a_persons_stopped_reminder_retypes_only_the_row(
        self, client, auth_headers, db_session, shape
    ):
        # F-4: F11 and F19 are the engine's. A person's stopped rule keeps its
        # type as before, and only the row's changes.
        vin = await _vehicle(client, auth_headers, country=None)
        r = await client.post(
            f"/api/vehicles/{vin}/reminders",
            headers=auth_headers,
            json={
                "title": "Oil",
                "maintenance_type": "oil_change",
                "recurrence": {"interval_months": 12},
            },
        )
        assert r.status_code == 201, r.text
        mine = r.json()
        rule_id = mine["rule_id"]
        url = f"/api/vehicles/{vin}/reminders/{mine['id']}"
        await _put(client, auth_headers, url, self._stop_form(mine, mine["due_date"]))
        form = self._stop_form(mine, mine["due_date"]) | {"maintenance_type": "wiper_blades"}
        if shape == "omitted":
            del form["recurrence"]
        body = await _put(client, auth_headers, url, form)
        assert (body["maintenance_type"], body["due_date"]) == ("wiper_blades", mine["due_date"])
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type, rule.is_active) == (
            "manual",
            "oil_change",
            False,
        )

    async def test_a_one_off_made_repeating_beside_the_engines_live_reminder_names_it(
        self, client, auth_headers, db_session
    ):
        # F-8: X1 as before. The engine's reminder is real, so the 409 names it.
        vin, _rule = await self._engine_rule(client, auth_headers, db_session)
        (engine,) = await _pending(client, auth_headers, vin)
        loose = await self._loose(client, auth_headers, vin)
        r = await client.put(
            f"/api/vehicles/{vin}/reminders/{loose['id']}",
            headers=auth_headers,
            json=_form("CT at the garage", 24),
        )
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == (
            f"Reminder {engine['id']} already tracks this rule; reconcile the duplicates first"
        )

    async def test_a_pack_preview_offers_a_free_service_behind_five_held_ones(
        self, client, auth_headers, db_session
    ):
        # R1-F2: the ownership check runs in the query, before the limit, so
        # five held matches can't hide a sixth that's free.
        vin, rule = await self._engine_rule(client, auth_headers, db_session)
        rule_id = rule.id
        both = "Contrôle technique and oil change"
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": (_today() - timedelta(days=60)).isoformat(),
                "line_items": [{"description": both}],
            },
        )
        assert r.status_code == 201, r.text
        free = r.json()["line_items"][0]["id"]
        for days in (10, 20, 30, 40, 50):
            await self._held_by_another_rule(
                client, auth_headers, vin, _today() - timedelta(days=days), both
            )
        pack_id, _key = await self._save_pack(client, auth_headers, vin, rule_id)
        try:
            item = await self._preview(client, auth_headers, vin, {"pack_id": pack_id})
        finally:
            await self._drop_pack(db_session, pack_id)
        assert [c["line_item_id"] for c in item["untyped_candidates"]] == [free]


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

    async def test_the_instance_setting_pauses_and_wakes_ownerless_vehicles(
        self, client, auth_headers, db_session
    ):
        """No owner (auth_mode=none), so the instance setting decides, and no hook
        sees it change. The daily job pauses with `disabled` and wakes that pause
        once it's back on. A dismissed one stays off."""
        first = _first_cycle_registration()
        woken_vin, dismissed_vin = _vin(), _vin()
        for vin in (woken_vin, dismissed_vin):
            db_session.add(
                Vehicle(
                    vin=vin,
                    user_id=None,
                    nickname=f"ownerless-{vin[-4:]}",
                    vehicle_type="Car",
                    registration_country="FR",
                    first_registration_date=first,
                )
            )
        await db_session.commit()
        await sync_all(db_session)
        (mine,) = await _pending(client, auth_headers, woken_vin)
        rule_id = mine["rule"]["id"]
        (theirs,) = await _pending(client, auth_headers, dismissed_vin)
        dismissed_rule_id = theirs["rule"]["id"]
        await _dismiss(client, auth_headers, dismissed_vin, theirs["id"])

        previous = await _setting(db_session, INSPECTION_AUTO_SCHEDULE_SETTING, "false")
        try:
            await sync_all(db_session)
            assert await _pending(client, auth_headers, woken_vin) == []
            assert (await _rule_row(db_session, rule_id)).is_active is False
            assert await _pause_reason(db_session, rule_id) == "disabled"
            assert await _pause_reason(db_session, dismissed_rule_id) is None

            await _setting(db_session, INSPECTION_AUTO_SCHEDULE_SETTING, "true")
            await sync_all(db_session)
        finally:
            await _setting(db_session, INSPECTION_AUTO_SCHEDULE_SETTING, previous)
        (back,) = await _pending(client, auth_headers, woken_vin)
        assert back["rule"]["id"] == rule_id
        assert back["due_date"] == (first + relativedelta(years=4)).isoformat()
        assert (await _rule_row(db_session, rule_id)).is_active is True
        assert await _pause_reason(db_session, rule_id) is None
        assert await _pending(client, auth_headers, dismissed_vin) == []
        assert (await _rule_row(db_session, dismissed_rule_id)).is_active is False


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

    @pytest.mark.parametrize("failed", [False, True])
    async def test_no_window_notification_for_a_retest(
        self, client, auth_headers, db_session, monkeypatch, failed
    ):
        # Folded with F-6: the Dutch re-test has no window of its own and stays
        # due on the expiry, rule lead days and all. Its window isn't news.
        from app.services import reminder_service

        if failed:
            vin, rule_id, pending, _line_item = await _nl_failed(client, auth_headers, db_session)
        else:
            vin = await _nl_car(client, auth_headers)
            (pending,) = await _pending(client, auth_headers, vin)
            rule_id = pending["rule"]["id"]
        assert pending["retest"] is failed
        assert (await _rule_row(db_session, rule_id)).lead_days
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
        mine = [t for t in sent if t.endswith(pending["title"])]
        assert mine, sent
        window = [t for t in mine if t.startswith("Inspection window open")]
        assert len(window) == (0 if failed else 1), mine
        # The compliance panel reads the same window.
        r = await client.get(f"/api/vehicles/{vin}/compliance", headers=auth_headers)
        assert r.status_code == 200, r.text
        assert (r.json()["inspection"]["window_opens_on"] is None) is failed

    async def test_no_window_notification_once_retyped(
        self, client, auth_headers, db_session, monkeypatch
    ):
        # V2: a rule retyped away keeps its lead days (U3), but an oil change
        # has no inspection window, so the sweep has nothing to say about it.
        from app.services import reminder_service

        first = _today() + relativedelta(days=100) - relativedelta(years=4)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (reminder,) = await _pending(client, auth_headers, vin)
        rule_id = reminder["rule"]["id"]
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"maintenance_type": "oil_change"},
        )
        rule = await _rule_row(db_session, rule_id)
        assert (rule.maintenance_type, rule.source) == ("oil_change", "manual")
        assert rule.lead_days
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
        db_session.expire_all()
        row = await db_session.get(Reminder, reminder["id"])
        assert row is not None
        assert (row.maintenance_type, row.status, row.last_notified_at) == (
            "oil_change",
            "pending",
            None,
        )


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


class TestTheWholeHistory:
    """Task 7: the sync reads every inspection day, and the engine's reminder
    lands on the plan's date, its window counted back from that date."""

    async def test_an_early_apk_after_a_logged_one_carries_over(self, client, auth_headers):
        _first, _grid6, grid8 = _nl_grid()
        vin = await _nl_car(client, auth_headers)
        await _inspection_visit(client, auth_headers, vin, on=_today())

        (mine,) = await _pending(client, auth_headers, vin)
        due = grid8 + relativedelta(months=12)
        assert mine["due_date"] == due.isoformat()
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("service", _today().isoformat())
        assert mine["retest"] is False
        assert mine["rule"]["interval_months"] == 12
        assert mine["rule"]["due_offset_days"] == (due - (_today() + relativedelta(months=12))).days
        assert mine["rule"]["due_offset_anchor_date"] == _today().isoformat()
        # The window opens two calendar months before the date it lands on.
        assert mine["rule"]["lead_days"] == (due - (due - relativedelta(months=2))).days

    async def test_an_early_apk_after_an_estimated_one_counts_from_itself(
        self, client, auth_headers
    ):
        # R1-H1: no X.1, so the six-year pass only estimates grid8. A test
        # before it can't carry over to a date the app doesn't know.
        vin = await _nl_car(client, auth_headers, x1=False)
        await _inspection_visit(client, auth_headers, vin, on=_today())

        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["due_date"] == (_today() + relativedelta(months=12)).isoformat()
        assert (mine["anchor_kind"], mine["anchor_date"]) == ("service", _today().isoformat())
        assert (mine["rule"]["due_offset_days"], mine["rule"]["due_offset_anchor_date"]) == (
            None,
            None,
        )

    async def test_a_second_sync_writes_nothing(
        self, client, auth_headers, db_session, test_engine
    ):
        _first, _grid6, grid8 = _nl_grid()
        vin = await _nl_car(client, auth_headers)
        await _inspection_visit(client, auth_headers, vin, on=_today())
        await sync_all(db_session)
        (mine,) = await _pending(client, auth_headers, vin)
        due = grid8 + relativedelta(months=12)
        assert mine["due_date"] == due.isoformat()
        assert await _pair(db_session, mine["rule"]["id"]) == (
            (due - (_today() + relativedelta(months=12))).days,
            _today(),
        )

        statements: list[str] = []

        def record(_conn, _cursor, statement: str, *_args) -> None:
            statements.append(" ".join(statement.split()))

        event.listen(test_engine.sync_engine, "before_cursor_execute", record)
        try:
            await _reconcile(client, auth_headers, vin)
            counts = await sync_all(db_session)
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", record)

        assert "failed" not in counts
        # The capture saw the syncs read the rules, so an empty one can't pass.
        assert any(
            s.startswith("SELECT") and "FROM vehicle_maintenance_rules" in s for s in statements
        )
        written = [
            s
            for s in statements
            if s.startswith(("UPDATE vehicle_maintenance_rules", "UPDATE vehicle_reminders"))
        ]
        assert written == []
        (again,) = await _pending(client, auth_headers, vin)
        assert (again["id"], again["due_date"]) == (mine["id"], due.isoformat())

    async def test_a_failed_apk_keeps_the_old_due_date(self, client, auth_headers):
        _first, _grid6, grid8 = _nl_grid()
        vin = await _nl_car(client, auth_headers)
        await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")

        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["due_date"] == grid8.isoformat()
        assert mine["anchor_date"] == _today().isoformat()
        assert mine["retest"] is True
        assert mine["rule"]["interval_months"] == 12
        offset = (grid8 - (_today() + relativedelta(months=12))).days
        assert offset < 0
        assert mine["rule"]["due_offset_days"] == offset
        assert mine["rule"]["due_offset_anchor_date"] == _today().isoformat()
        # No re-test window in NL, so the APK's own window stays.
        assert mine["rule"]["lead_days"] == (grid8 - (grid8 - relativedelta(months=2))).days

    async def test_a_first_logged_failed_apk_is_due_that_day(self, client, auth_headers):
        first, _grid6, _grid8 = _nl_grid()
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")

        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["due_date"] == _today().isoformat()
        assert mine["retest"] is True
        assert mine["rule"]["interval_months"] == 12
        assert (
            mine["rule"]["due_offset_days"]
            == (_today() - (_today() + relativedelta(months=12))).days
        )
        assert mine["rule"]["due_offset_anchor_date"] == _today().isoformat()

    @pytest.mark.parametrize("day", ["today", "failed_on"])
    async def test_two_rules_and_a_mark_done_count_plainly(
        self, client, auth_headers, db_session, day
    ):
        vin, rule_id, pending, _l1 = await _nl_failed(client, auth_headers, db_session)
        r = await client.post(
            f"/api/vehicles/{vin}/maintenance-rules",
            headers=auth_headers,
            json={"title": "My APK", "maintenance_type": INSPECTION_TYPE, "interval_months": 12},
        )
        assert r.status_code == 201, r.text
        on = _today() if day == "today" else _failed_on()

        body = await _mark_done(client, auth_headers, vin, pending["id"], on)
        # No sync runs with two rules, so nothing writes the pair back.
        assert body["next_reminder"]["due_date"] == (on + relativedelta(months=12)).isoformat()
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_a_swallowed_sync_after_a_pass_counts_plainly(
        self, client, auth_headers, db_session, monkeypatch
    ):
        _first, _grid6, grid8 = _nl_grid()
        vin, _rule_id, _pending_row, _l1 = await _nl_failed(client, auth_headers, db_session)

        async def boom(db, vin_, *, force_reactivate=False):
            raise RuntimeError("sync blew up")

        monkeypatch.setattr(inspection_schedule_service, "sync_vehicle_by_vin", boom)
        await _inspection_visit(client, auth_headers, vin, on=_today())
        # No sync, so no engine mark on the successor either.
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        # The pair is bound to the failed day, so today's pass counts plainly.
        assert mine["anchor_date"] == _today().isoformat()
        assert mine["due_date"] == (_today() + relativedelta(months=12)).isoformat()

        monkeypatch.undo()
        await _reconcile(client, auth_headers, vin)
        (again,) = await _pending(client, auth_headers, vin)
        assert again["id"] == mine["id"]
        assert again["due_date"] == (grid8 + relativedelta(months=12)).isoformat()

    async def test_switching_a_dismissed_rule_back_on_carries_over_a_pass_logged_while_off(
        self, client, auth_headers, db_session
    ):
        _first, _grid6, grid8 = _nl_grid()
        vin, rule_id, pending, _l1 = await _nl_failed(client, auth_headers, db_session)
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _inspection_visit(client, auth_headers, vin, on=_today())
        assert await _pending(client, auth_headers, vin) == []

        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/maintenance-rules/{rule_id}",
            {"is_active": True},
        )
        (mine,) = await _pending(client, auth_headers, vin)
        due = grid8 + relativedelta(months=12)
        assert (mine["anchor_date"], mine["due_date"]) == (_today().isoformat(), due.isoformat())
        assert mine["source"] == INSPECTION_SOURCE
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, True)
        assert await _pair(db_session, rule_id) == (
            (due - (_today() + relativedelta(months=12))).days,
            _today(),
        )

    async def test_a_pass_on_the_failed_day_of_a_renamed_apk_carries_over(
        self, client, auth_headers, db_session
    ):
        _first, _grid6, grid8 = _nl_grid()
        failed_on = _failed_on()
        vin, rule_id, pending, _l1 = await _nl_failed(client, auth_headers, db_session)
        pair = await _pair(db_session, rule_id)
        renamed = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"title": "My APK"},
        )
        assert renamed["due_date"] == grid8.isoformat()
        assert renamed["rule"]["source"] == INSPECTION_SOURCE
        assert await _pair(db_session, rule_id) == pair

        # Still the engine's, so the pass carries over to grid8 like any other.
        visit = await _inspection_visit(client, auth_headers, vin, on=failed_on)
        l2 = visit["line_items"][0]["id"]
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_date"], mine["line_item_id"]) == (failed_on.isoformat(), l2)
        due = grid8 + relativedelta(months=12)
        assert (mine["due_date"], mine["retest"], mine["title"]) == (
            due.isoformat(),
            False,
            "My APK",
        )
        assert (await _rule_row(db_session, rule_id)).source == INSPECTION_SOURCE
        assert await _pair(db_session, rule_id) == (
            (due - (failed_on + relativedelta(months=12))).days,
            failed_on,
        )

    async def test_a_renamed_failed_apk_keeps_its_date_and_name_through_a_restore(
        self, client, auth_headers, db_session
    ):
        _first, _grid6, grid8 = _nl_grid()
        failed_on = _failed_on()
        vin, rule_id, pending, l1 = await _nl_failed(client, auth_headers, db_session)
        pair = ((grid8 - (failed_on + relativedelta(months=12))).days, failed_on)
        renamed = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"title": "My APK"},
        )
        assert (renamed["rule"]["source"], renamed["rule"]["interval_months"]) == (
            INSPECTION_SOURCE,
            12,
        )
        # The engine's re-test still: a rename doesn't touch the flag.
        assert (renamed["due_date"], renamed["retest"]) == (grid8.isoformat(), True)
        assert await _pair(db_session, rule_id) == pair

        backup = await export_json(client, auth_headers, vin)
        await _restore(client, auth_headers, db_session, vin, backup)

        async def check() -> None:
            (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
            assert mine["title"] == "My APK"
            assert (mine["anchor_kind"], mine["anchor_date"]) == ("service", failed_on.isoformat())
            assert mine["line_item_id"] == l1
            assert (mine["due_date"], mine["retest"]) == (grid8.isoformat(), True)
            (rule,) = await _rules(db_session, vin)
            assert (rule.source, rule.interval_months, rule.title) == (
                INSPECTION_SOURCE,
                12,
                "My APK",
            )
            assert await _pair(db_session, rule.id) == pair

        await check()
        await _reconcile(client, auth_headers, vin)
        await check()

    async def test_a_renamed_failed_apk_completed_the_same_day_carries_over(
        self, client, auth_headers, db_session
    ):
        _first, _grid6, grid8 = _nl_grid()
        vin = await _nl_car(client, auth_headers)
        await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["anchor_date"], pending["due_date"]) == (
            _today().isoformat(),
            grid8.isoformat(),
        )
        assert pending["retest"] is True
        assert pending["rule"]["interval_months"] == 12
        rule_id = pending["rule"]["id"]
        pair = ((grid8 - (_today() + relativedelta(months=12))).days, _today())
        assert await _pair(db_session, rule_id) == pair

        await _dismiss(client, auth_headers, vin, pending["id"])
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("My APK", 12),
        )
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_date"], mine["due_date"]) == (_today().isoformat(), grid8.isoformat())
        assert (mine["retest"], mine["title"]) == (True, "My APK")
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months) == (INSPECTION_SOURCE, 12)
        assert await _pair(db_session, rule_id) == pair

        # The engine's still, so the re-test's pass carries over to grid8.
        body = await _mark_done(client, auth_headers, vin, mine["id"], _today())
        due = grid8 + relativedelta(months=12)
        assert body["next_reminder"]["due_date"] == due.isoformat()
        assert await _pair(db_session, rule_id) == (
            (due - (_today() + relativedelta(months=12))).days,
            _today(),
        )
        assert len(await _inspection_reminders(client, auth_headers, vin, "pending")) == 1

    @pytest.mark.parametrize("requests", ["one_request", "two_requests"])
    async def test_a_pass_logged_while_a_failed_apk_is_dismissed_reopens_on_the_engines_date(
        self, client, auth_headers, db_session, requests
    ):
        _first, _grid6, grid8 = _nl_grid()
        failed_on = _failed_on()
        vin, rule_id, pending, _l1 = await _nl_failed(client, auth_headers, db_session)
        title = pending["rule"]["title"]
        await _dismiss(client, auth_headers, vin, pending["id"])
        visit = await _inspection_visit(client, auth_headers, vin, on=failed_on)
        l2 = visit["line_items"][0]["id"]
        assert await _inspection_reminders(client, auth_headers, vin, "pending") == []
        # Nothing touched the inactive rule, so the pair still holds the failed day.
        assert await _pair(db_session, rule_id) == (
            (grid8 - (failed_on + relativedelta(months=12))).days,
            failed_on,
        )

        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        due = grid8 + relativedelta(months=12)
        if requests == "one_request":
            await _put(client, auth_headers, url, _form("My APK", 12))
        else:
            await _put(client, auth_headers, url, _form(title, 12))
            (engines,) = await _pending(client, auth_headers, vin)
            assert (engines["due_date"], engines["retest"]) == (due.isoformat(), False)
            assert (engines["rule"]["source"], engines["rule"]["is_active"]) == (
                INSPECTION_SOURCE,
                True,
            )
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/reminders/{engines['id']}",
                {"title": "My APK"},
            )

        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_date"], mine["line_item_id"]) == (failed_on.isoformat(), l2)
        assert (mine["due_date"], mine["retest"]) == (due.isoformat(), False)
        assert mine["title"] == "My APK"
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months) == (INSPECTION_SOURCE, 12)
        assert await _pair(db_session, rule_id) == (
            (due - (failed_on + relativedelta(months=12))).days,
            failed_on,
        )

    async def test_switching_on_a_stopped_repeat_carries_over_a_pass_logged_while_stopped(
        self, client, auth_headers, db_session
    ):
        # The sync's own reconcile completes the stopped reminder here, so it
        # has to keep the pair it just wrote.
        _first, _grid6, grid8 = _nl_grid()
        vin = await _nl_car(client, auth_headers)
        (pending,) = await _pending(client, auth_headers, vin)
        assert pending["due_date"] == grid8.isoformat()
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        stopped = await _put(client, auth_headers, url, {"recurrence": None})
        assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
        visit = await _inspection_visit(client, auth_headers, vin, on=_today())
        (still,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (still["id"], still["due_date"]) == (pending["id"], grid8.isoformat())

        await _put(client, auth_headers, url, _form(pending["rule"]["title"], 24))
        (mine,) = await _pending(client, auth_headers, vin)
        due = grid8 + relativedelta(months=12)
        assert (mine["anchor_date"], mine["line_item_id"]) == (
            _today().isoformat(),
            visit["line_items"][0]["id"],
        )
        assert mine["due_date"] == due.isoformat()
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months) == (INSPECTION_SOURCE, True, 12)
        assert await _pair(db_session, rule_id) == (
            (due - (_today() + relativedelta(months=12))).days,
            _today(),
        )

    async def test_switching_on_a_stopped_repeat_after_a_pass_on_the_failed_day_carries_over(
        self, client, auth_headers, db_session
    ):
        # Same day, another service: the sync's reconcile moves the anchor to
        # it and has to keep the pair.
        _first, _grid6, grid8 = _nl_grid()
        failed_on = _failed_on()
        vin, rule_id, pending, _l1 = await _nl_failed(client, auth_headers, db_session)
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        stopped = await _put(client, auth_headers, url, {"recurrence": None})
        assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
        visit = await _inspection_visit(client, auth_headers, vin, on=failed_on)
        l2 = visit["line_items"][0]["id"]

        await _put(client, auth_headers, url, _form(pending["rule"]["title"], 12))
        (mine,) = await _pending(client, auth_headers, vin)
        due = grid8 + relativedelta(months=12)
        assert (mine["id"], mine["anchor_date"], mine["line_item_id"]) == (
            pending["id"],
            failed_on.isoformat(),
            l2,
        )
        assert (mine["due_date"], mine["retest"]) == (due.isoformat(), False)
        assert await _pair(db_session, rule_id) == (
            (due - (failed_on + relativedelta(months=12))).days,
            failed_on,
        )

    async def test_switching_on_a_stopped_repeat_after_a_test_before_its_baseline_carries_over(
        self, client, auth_headers, db_session
    ):
        # A Portuguese test ten days before the anniversary the baseline sits
        # on replaces the baseline, and the sync's reconcile has to keep the pair.
        first = _today() - relativedelta(years=9, months=1)
        a9 = first + relativedelta(years=9)
        a10 = first + relativedelta(years=10)
        vin = await _vehicle(client, auth_headers, country="PT", first_registration=first)
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["anchor_kind"], pending["anchor_date"]) == ("baseline", a9.isoformat())
        assert pending["due_date"] == a10.isoformat()
        rule_id = pending["rule"]["id"]
        url = f"/api/vehicles/{vin}/reminders/{pending['id']}"
        stopped = await _put(client, auth_headers, url, {"recurrence": None})
        assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
        tested = a9 - relativedelta(days=10)
        await _inspection_visit(client, auth_headers, vin, on=tested)

        await _put(client, auth_headers, url, _form(pending["rule"]["title"], 12))
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["id"], mine["anchor_kind"], mine["anchor_date"]) == (
            pending["id"],
            "service",
            tested.isoformat(),
        )
        assert mine["due_date"] == a10.isoformat()
        assert await _pair(db_session, rule_id) == (
            (a10 - (tested + relativedelta(months=12))).days,
            tested,
        )

    @pytest.mark.parametrize("fuel", ["cng", "hydrogen"])
    async def test_a_dutch_gas_car_scheduled_on_the_petrol_grid_moves_to_the_gas_grid(
        self, client, auth_headers, db_session, fuel
    ):
        # Before the gas grid listed them, CNG and hydrogen cars got the petrol one.
        first = _today() - relativedelta(years=4, months=6)
        vin = await _vehicle(
            client, auth_headers, country="NL", first_registration=first, fuel_type="gasoline"
        )
        (before,) = await _pending(client, auth_headers, vin)
        assert (before["anchor_date"], before["due_date"]) == (
            (first + relativedelta(years=4)).isoformat(),
            (first + relativedelta(years=4) + relativedelta(years=2)).isoformat(),
        )
        assert before["rule"]["interval_months"] == 24
        # The fuel as a release before the gas grid left it, with no hook run.
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        vehicle.fuel_type = fuel
        await db_session.commit()

        await sync_all(db_session)
        (after,) = await _pending(client, auth_headers, vin)
        assert after["id"] == before["id"]
        assert (after["anchor_kind"], after["anchor_date"]) == (
            "baseline",
            (first + relativedelta(years=3) + relativedelta(years=1)).isoformat(),
        )
        assert (
            after["due_date"]
            == (
                first + relativedelta(years=3) + relativedelta(years=1) + relativedelta(years=1)
            ).isoformat()
        )
        assert after["rule"]["interval_months"] == 12


class TestLandingDates:
    """Each country's reminder lands on its plan's date from a logged history."""

    async def test_a_spanish_itv_ten_days_early_carries_over_at_the_age_it_starts(
        self, client, auth_headers
    ):
        # Ten in ten days: the cycle the early test starts is a yearly one.
        first = _today() + relativedelta(days=10) - relativedelta(years=10)
        grid8 = first + relativedelta(years=4) + relativedelta(years=2) + relativedelta(years=2)
        vin = await _vehicle(client, auth_headers, country="ES", first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=grid8)
        await _inspection_visit(client, auth_headers, vin, on=_today())

        (mine,) = await _pending(client, auth_headers, vin)
        due = grid8 + relativedelta(years=2) + relativedelta(months=12)
        assert (mine["anchor_date"], mine["due_date"]) == (_today().isoformat(), due.isoformat())
        assert mine["retest"] is False
        assert mine["rule"]["interval_months"] == 12
        assert mine["rule"]["due_offset_days"] == (due - (_today() + relativedelta(months=12))).days
        assert mine["rule"]["lead_days"] == 30

    async def test_a_failed_belgian_keuring_stays_due_on_the_last_pass_expiry(
        self, client, auth_headers
    ):
        first = _today() - relativedelta(years=11)
        passed = _today() - relativedelta(months=12) + relativedelta(days=10)
        vin = await _vehicle(client, auth_headers, country="BE", first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=passed)
        await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")

        (mine,) = await _pending(client, auth_headers, vin)
        due = passed + relativedelta(months=12)
        assert (mine["anchor_date"], mine["due_date"]) == (_today().isoformat(), due.isoformat())
        assert mine["retest"] is True
        assert mine["rule"]["interval_months"] == 12
        assert mine["rule"]["due_offset_days"] == (due - (_today() + relativedelta(months=12))).days
        assert mine["rule"]["lead_days"] == (due - (due - relativedelta(months=2))).days

    async def test_a_failed_eu_baseline_inspection_stays_due_on_the_last_pass_expiry(
        self, client, auth_headers
    ):
        # Austria has no profile of its own, so it reads the EU minimum.
        first = _today() - relativedelta(years=11)
        passed = _today() - relativedelta(months=24) + relativedelta(days=10)
        vin = await _vehicle(client, auth_headers, country="AT", first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=passed)
        await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")

        (mine,) = await _pending(client, auth_headers, vin)
        due = passed + relativedelta(months=24)
        assert (mine["anchor_date"], mine["due_date"]) == (_today().isoformat(), due.isoformat())
        assert mine["retest"] is True
        assert mine["rule"]["interval_months"] == 24
        assert mine["rule"]["due_offset_days"] == (due - (_today() + relativedelta(months=24))).days
        assert mine["rule"]["lead_days"] is None


class TestRetest:
    """The re-test reminder's flag (migration 177): set by the engine, cleared
    by a takeover or a completion with a service record, and read back as a
    pass when the re-test was ticked off without one (D-F)."""

    async def test_renaming_a_retest_keeps_it_the_engines(self, client, auth_headers, db_session):
        failed_on = _failed_on()
        vin, retest = await _french_retest(client, auth_headers, on=failed_on)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            {"title": "My CT"},
        )
        assert body["due_date"] == (failed_on + relativedelta(months=2)).isoformat()
        # Still the engine's re-test, so its pass goes back to the regular cycle.
        assert body["retest"] is True
        assert (body["rule"]["source"], body["rule"]["interval_months"]) == (INSPECTION_SOURCE, 2)

        done = await _mark_done(client, auth_headers, vin, retest["id"], _today())
        assert (
            done["next_reminder"]["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        )

    async def test_renaming_a_retest_from_the_form_keeps_it_the_engines(
        self, client, auth_headers, db_session
    ):
        failed_on = _failed_on()
        vin, retest = await _french_retest(client, auth_headers, on=failed_on)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            _form("My CT", 2),
        )
        assert body["due_date"] == (failed_on + relativedelta(months=2)).isoformat()
        assert (body["retest"], body["title"]) == (True, "My CT")
        rule = await _rule_row(db_session, retest["rule"]["id"])
        assert (rule.source, rule.interval_months, rule.title) == (INSPECTION_SOURCE, 2, "My CT")
        assert await _pair(db_session, rule.id) == (None, None)

        done = await _mark_done(client, auth_headers, vin, retest["id"], _today())
        assert (
            done["next_reminder"]["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        )

    async def test_reopening_a_dismissed_retest_with_a_rename_keeps_it_the_engines(
        self, client, auth_headers, db_session
    ):
        failed_on = _failed_on()
        vin, retest = await _french_retest(client, auth_headers, on=failed_on)
        rule_id = retest["rule"]["id"]
        await _dismiss(client, auth_headers, vin, retest["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            _form("My CT", 2),
        )
        assert body["status"] == "dismissed"

        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        due = failed_on + relativedelta(months=2)
        assert (mine["anchor_date"], mine["due_date"]) == (failed_on.isoformat(), due.isoformat())
        assert (mine["retest"], mine["title"]) == (True, "My CT")
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            True,
            2,
            None,
        )
        assert await _pair(db_session, rule_id) == (None, None)

        done = await _mark_done(client, auth_headers, vin, mine["id"], _today())
        assert (
            done["next_reminder"]["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        )
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_reopening_a_dismissed_retest_after_a_pass_keeps_the_engines_interval(
        self, client, auth_headers, db_session
    ):
        vin, retest = await _french_retest(client, auth_headers, on=_failed_on())
        rule_id = retest["rule"]["id"]
        await _dismiss(client, auth_headers, vin, retest["id"])
        await _inspection_visit(client, auth_headers, vin, on=_today())
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            _form("My CT", 2),
        )
        assert body["status"] == "dismissed"

        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["anchor_date"], mine["due_date"]) == (
            _today().isoformat(),
            (_today() + relativedelta(months=24)).isoformat(),
        )
        assert (mine["retest"], mine["title"]) == (False, "My CT")
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            True,
            24,
            None,
        )
        assert await _pair(db_session, rule_id) == (None, None)

    async def test_renaming_a_portuguese_retest_keeps_its_window(
        self, client, auth_headers, db_session
    ):
        first = _today() - relativedelta(years=9)
        pt_failed = _today() - relativedelta(days=5)
        vin = await _vehicle(client, auth_headers, country="PT", first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=pt_failed, result="failed")
        (retest,) = await _pending(client, auth_headers, vin)
        due = pt_failed + timedelta(days=30)
        assert (retest["due_date"], retest["retest"]) == (due.isoformat(), True)
        assert (retest["rule"]["interval_days"], retest["rule"]["interval_months"]) == (30, None)
        rule_id = retest["rule"]["id"]

        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            {
                "title": "My IPO",
                "notes": None,
                "maintenance_type": INSPECTION_TYPE,
                "recurrence": {"interval_days": 30},
            },
        )
        assert (body["due_date"], body["retest"]) == (due.isoformat(), True)
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            None,
            30,
        )
        assert await _pair(db_session, rule_id) == (None, None)

        done = await _mark_done(client, auth_headers, vin, retest["id"], _today())
        assert (
            done["next_reminder"]["due_date"] == (_today() + relativedelta(months=12)).isoformat()
        )

    async def test_a_same_day_retest_marked_done_goes_back_to_the_normal_cycle(
        self, client, auth_headers
    ):
        vin, retest = await _french_retest(client, auth_headers, on=_today())
        done = await _mark_done(client, auth_headers, vin, retest["id"], _today())
        successor = done["next_reminder"]
        assert successor["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        assert successor["rule"]["interval_months"] == 24
        assert successor["retest"] is False
        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["id"] == successor["id"]

    async def test_a_reactivated_retest_marked_done_goes_back_to_the_normal_cycle(
        self, client, auth_headers, db_session
    ):
        vin, retest = await _french_retest(client, auth_headers, on=_today())
        rule_id = retest["rule"]["id"]
        await _dismiss(client, auth_headers, vin, retest["id"])
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            _form(retest["rule"]["title"], 2),
        )
        assert body["status"] == "dismissed"
        (rebuilt,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert rebuilt["due_date"] == (_today() + relativedelta(months=2)).isoformat()
        assert rebuilt["retest"] is True
        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.is_active) == (INSPECTION_SOURCE, True)

        done = await _mark_done(client, auth_headers, vin, rebuilt["id"], _today())
        successor = done["next_reminder"]
        due = (_today() + relativedelta(months=24)).isoformat()
        assert (successor["due_date"], successor["retest"]) == (due, False)
        assert (await _rule_row(db_session, rule_id)).interval_months == 24
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert mine["id"] == successor["id"]

        await sync_all(db_session)
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["id"], mine["due_date"]) == (successor["id"], due)

        await _restore(
            client, auth_headers, db_session, vin, await export_json(client, auth_headers, vin)
        )
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["due_date"], mine["retest"]) == (due, False)

    async def test_a_same_day_retest_survives_a_json_restore(
        self, client, auth_headers, db_session
    ):
        vin, retest = await _french_retest(client, auth_headers, on=_today())
        await _mark_done(client, auth_headers, vin, retest["id"], _today())
        backup = await export_json(client, auth_headers, vin)

        await _restore(client, auth_headers, db_session, vin, backup)
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()
        assert mine["retest"] is False

        # Control: without the flag the ticked-off re-test is a plain
        # completion, the failed visit decides the day, and it's a re-test again.
        await _restore(client, auth_headers, db_session, vin, _without_retest(backup))
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert mine["due_date"] == (_today() + relativedelta(months=2)).isoformat()
        assert mine["retest"] is True

    @pytest.mark.parametrize("history", ["retest", "baseline"])
    async def test_a_restored_dismissed_reminder_reopened_with_a_rename_keeps_its_date(
        self, client, auth_headers, db_session, history
    ):
        failed_on = _failed_on()
        if history == "retest":
            first = _today() - relativedelta(years=11, months=1)
            vin, pending = await _french_retest(client, auth_headers, on=failed_on)
            months = 2
        else:
            first = _today() - relativedelta(years=5, months=1)
            vin = await _vehicle(client, auth_headers, first_registration=first)
            (pending,) = await _pending(client, auth_headers, vin)
            assert (pending["anchor_kind"], pending["anchor_date"]) == (
                "baseline",
                (first + relativedelta(years=4)).isoformat(),
            )
            assert pending["due_date"] == (first + relativedelta(years=6)).isoformat()
            months = 24
        await _dismiss(client, auth_headers, vin, pending["id"])
        await _restore(
            client, auth_headers, db_session, vin, await export_json(client, auth_headers, vin)
        )
        assert await _inspection_reminders(client, auth_headers, vin, "pending") == []
        (dismissed,) = await _inspection_reminders(client, auth_headers, vin, "dismissed")

        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{dismissed['id']}",
            _form("My CT", months),
        )
        assert body["status"] == "dismissed"
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["title"], mine["retest"]) == ("My CT", history == "retest")
        (rule,) = await _rules(db_session, vin)
        assert (rule.source, rule.is_active, rule.interval_months, rule.interval_days) == (
            INSPECTION_SOURCE,
            True,
            months,
            None,
        )
        if history == "retest":
            due = failed_on + relativedelta(months=2)
            assert (mine["anchor_date"], mine["due_date"]) == (
                failed_on.isoformat(),
                due.isoformat(),
            )
            assert await _pair(db_session, rule.id) == (None, None)
            done = await _mark_done(client, auth_headers, vin, mine["id"], _today())
            assert (
                done["next_reminder"]["due_date"]
                == (_today() + relativedelta(months=24)).isoformat()
            )
            assert await _pair(db_session, rule.id) == (None, None)
        else:
            assert (mine["anchor_kind"], mine["anchor_date"]) == (
                "baseline",
                (first + relativedelta(years=4)).isoformat(),
            )
            assert mine["due_date"] == (first + relativedelta(years=6)).isoformat()
            assert await _pair(db_session, rule.id) == (None, None)

    async def test_a_retest_completed_by_a_failed_visit_stays_a_retest_through_a_restore(
        self, client, auth_headers, db_session
    ):
        # The visit says how the re-test went, so the done reminder drops the
        # flag. Restored without its line item, it mustn't pass the day.
        first_fail = _today() - relativedelta(days=20)
        vin, retest = await _french_retest(client, auth_headers, on=first_fail)
        await _inspection_visit(client, auth_headers, vin, on=_failed_on(), result="failed")
        done = await _inspection_reminders(client, auth_headers, vin, "done")
        assert [x["retest"] for x in done if x["id"] == retest["id"]] == [False]
        due = (first_fail + relativedelta(months=2)).isoformat()
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["due_date"], mine["retest"]) == (due, True)

        await _restore(
            client, auth_headers, db_session, vin, await export_json(client, auth_headers, vin)
        )
        (mine,) = await _inspection_reminders(client, auth_headers, vin, "pending")
        assert (mine["due_date"], mine["retest"]) == (due, True)

    async def test_new_intervals_on_a_retest_are_the_persons(
        self, client, auth_headers, db_session
    ):
        failed_on = _failed_on()
        vin, retest = await _french_retest(client, auth_headers, on=failed_on)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{retest['id']}",
            _form("My CT", 6),
        )
        assert (body["due_date"], body["retest"]) == (
            (failed_on + relativedelta(months=6)).isoformat(),
            False,
        )
        rule = await _rule_row(db_session, retest["rule"]["id"])
        assert (rule.source, rule.interval_months) == ("manual", 6)

    @pytest.mark.parametrize("via", ["reminder_form", "rule"])
    async def test_retyping_a_retest_keeps_the_intervals_it_had(
        self, client, auth_headers, db_session, via
    ):
        # Moved onto another type's history it's no inspection re-test, so no
        # inspection cycle lands on, say, an oil change.
        failed_on = _failed_on()
        vin, retest = await _french_retest(client, auth_headers, on=failed_on)
        rule_id = retest["rule"]["id"]
        if via == "reminder_form":
            url = f"/api/vehicles/{vin}/reminders/{retest['id']}"
            await _put(client, auth_headers, url, _form("Oil change", 2, "engine_oil_filter"))
        else:
            url = f"/api/vehicles/{vin}/maintenance-rules/{rule_id}"
            await _put(client, auth_headers, url, {"maintenance_type": "engine_oil_filter"})

        rule = await _rule_row(db_session, rule_id)
        assert (rule.source, rule.maintenance_type) == ("manual", "engine_oil_filter")
        assert (rule.interval_months, rule.interval_days) == (2, None)
        (mine,) = [
            x
            for x in await _reminders(client, auth_headers, vin, "pending")
            if x["rule_id"] == rule_id
        ]
        assert (mine["maintenance_type"], mine["retest"]) == ("engine_oil_filter", False)
        assert mine["due_date"] == (failed_on + relativedelta(months=2)).isoformat()

    async def test_one_sync_reads_the_best_anchor_once(
        self, client, auth_headers, db_session, monkeypatch
    ):
        # R1-F6: the sync hands its anchor to the reconcile instead of reading it twice.
        vin = await _nl_car(client, auth_headers)
        await _inspection_visit(client, auth_headers, vin, on=_today())
        real = maintenance_service.best_anchor
        calls: list[int] = []

        async def counted(db, rule):
            calls.append(rule.id)
            return await real(db, rule)

        monkeypatch.setattr(maintenance_service, "best_anchor", counted)
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        outcome = await sync_vehicle(db_session, vehicle)
        assert outcome.action == "scheduled"
        assert calls == [outcome.rule_id]

    async def test_renaming_an_ordinary_reminder_keeps_it_the_engines(
        self, client, auth_headers, db_session
    ):
        # The eight-year APK came from the six-year one's two years, but the car
        # is 7 now and yearly after. Renamed it stays the engine's, so the next
        # APK steps down to a year where a rule the owner held would keep 24.
        _first, _grid6, grid8 = _nl_grid()
        vin = await _nl_car(client, auth_headers)
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["due_date"], pending["rule"]["interval_months"]) == (grid8.isoformat(), 24)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            {"title": "My APK"},
        )
        assert body["due_date"] == grid8.isoformat()
        rule = await _rule_row(db_session, pending["rule"]["id"])
        assert (rule.source, rule.interval_months, rule.title) == (INSPECTION_SOURCE, 24, "My APK")
        assert await _pair(db_session, rule.id) == (None, None)

        await _inspection_visit(client, auth_headers, vin, on=_today())
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["due_date"], mine["title"]) == (
            (grid8 + relativedelta(months=12)).isoformat(),
            "My APK",
        )
        assert mine["rule"]["interval_months"] == 12

    async def test_a_renamed_first_cycle_counts_two_years_from_the_first_ct(
        self, client, auth_headers, db_session
    ):
        # F-1, Fable's Clio: renamed before its first CT. A rule the owner held
        # would count the 4 years again; the engine's counts 2 from the CT.
        first = _today() - relativedelta(years=3, months=8)
        g1 = first + relativedelta(years=4)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["due_date"], pending["rule"]["interval_months"]) == (g1.isoformat(), 48)
        body = await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("CT Clio", 48),
        )
        assert body["due_date"] == g1.isoformat()
        rule = await _rule_row(db_session, pending["rule"]["id"])
        assert (rule.source, rule.interval_months, rule.title) == (INSPECTION_SOURCE, 48, "CT Clio")

        await _inspection_visit(client, auth_headers, vin, on=_today())
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["due_date"], mine["title"]) == (
            (_today() + relativedelta(months=24)).isoformat(),
            "CT Clio",
        )
        assert mine["rule"]["interval_months"] == 24

    async def test_a_renamed_luxembourg_rule_carries_the_second_test_over(
        self, client, auth_headers, db_session
    ):
        # F-1, Fable's LU car: its first test on G1 runs two years, to G2 in ten
        # days, and from there it's yearly. Still the engine's after the rename,
        # so the second test carries over to G2 plus a year (L6).
        g2 = _today() + timedelta(days=10)
        first = g2 - relativedelta(years=6)
        g1 = first + relativedelta(years=4)
        vin = await _vehicle(client, auth_headers, country="LU", first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=g1)
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["due_date"], pending["rule"]["interval_months"]) == (g2.isoformat(), 24)
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("Mon CT", 24),
        )
        rule = await _rule_row(db_session, pending["rule"]["id"])
        assert (rule.source, rule.title) == (INSPECTION_SOURCE, "Mon CT")

        await _inspection_visit(client, auth_headers, vin, on=_today())
        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["due_date"] == (g2 + relativedelta(years=1)).isoformat()
        assert mine["rule"]["interval_months"] == 12

    async def test_a_renamed_rule_after_a_voluntary_luxembourg_test_counts_two_years(
        self, client, auth_headers, db_session
    ):
        # F-2, Fable's scratch car: a test before the first window only runs to
        # G1. The first compulsory test in G1's window gets two years from its
        # own day (D8a), renamed or not.
        g1 = _today() + timedelta(days=30)
        first = g1 - relativedelta(years=4)
        vin = await _vehicle(client, auth_headers, country="LU", first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=_today() - relativedelta(months=6))
        (pending,) = await _pending(client, auth_headers, vin)
        assert (pending["due_date"], pending["rule"]["interval_months"]) == (g1.isoformat(), 24)
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/reminders/{pending['id']}",
            _form("Mon CT", pending["rule"]["interval_months"]),
        )

        await _inspection_visit(client, auth_headers, vin, on=_today())
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["due_date"], mine["title"]) == (
            (_today() + relativedelta(months=24)).isoformat(),
            "Mon CT",
        )

    async def test_inspection_history_reads_what_best_anchor_reads(
        self, client, auth_headers, db_session
    ):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        other = await _vehicle(client, auth_headers, first_registration=first)
        d0, d1, d2, d3 = (_today() - relativedelta(days=n) for n in (40, 30, 20, 10))
        # No result recorded reads as a pass, as it always has.
        unsure = await _inspection_visit(client, auth_headers, vin, on=d0, result=None)
        theirs = await _inspection_visit(client, auth_headers, other, on=d3, result="failed")
        r = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": d3.isoformat(),
                "line_items": [
                    {
                        "description": "Oil",
                        "category": "Maintenance",
                        "maintenance_type": "oil_change",
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text
        oil = r.json()["line_items"][0]["id"]
        (rule,) = await _rules(db_session, vin)

        def done(on: date, **extra) -> Reminder:
            row = {"maintenance_type": INSPECTION_TYPE, **extra}
            return Reminder(
                vin=vin,
                rule_id=rule.id,
                title="CT",
                reminder_type="date",
                status="done",
                completed_date=on,
                **row,
            )

        db_session.add_all(
            [
                # Another vehicle's line item: the completion's own snapshot stands.
                done(d1, completed_line_item_id=theirs["line_items"][0]["id"], retest=True),
                # Work of another type, whichever way it says so, isn't this rule's.
                done(d2, maintenance_type="oil_change"),
                done(d3, completed_line_item_id=oil),
            ]
        )
        await db_session.commit()

        tests = await inspection_schedule_service.inspection_history(db_session, vin, rule)
        assert sorted(tests, key=lambda t: t.on) == [
            RecordedTest(d0, False, unsure["id"], unsure["line_items"][0]["id"]),
            RecordedTest(d1, False, retest_done=True),
        ]
        anchor = await maintenance_service.best_anchor(db_session, rule)
        assert anchor is not None and anchor.date == d1

    async def test_an_item_added_to_an_older_visit_does_not_outvote_a_newer_pass(
        self, client, auth_headers
    ):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        older = await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")
        await _inspection_visit(client, auth_headers, vin, on=_today())
        item = older["line_items"][0]
        kept = {
            k: item[k]
            for k in ("id", "description", "category", "maintenance_type", "is_inspection")
        }
        added = {
            "description": "Contrôle technique (second item)",
            "category": "Inspection",
            "maintenance_type": INSPECTION_TYPE,
            "is_inspection": True,
            "inspection_result": "failed",
        }
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/service-visits/{older['id']}",
            {"line_items": [{**kept, "inspection_result": "failed"}, added]},
        )

        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["retest"] is False
        assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()

    @pytest.mark.parametrize("reconciled", [True, False])
    async def test_a_deleted_retest_completion_binds_the_pair_to_the_kept_anchor(
        self, client, auth_headers, db_session, test_engine, reconciled
    ):
        # R1-H2, Codex's French car: two failures, the re-test ticked off, then
        # that completion deleted. Reconcile keeps the successor's own (newer)
        # anchor, so the pair has to be bound there, or it counts plainly from
        # the tick and the first failure's deadline slips by the gap. The
        # delete reconciles itself, so it's right with no reconcile after (S4).
        first = _today() - relativedelta(years=11, months=1)
        failed_first = _today() - timedelta(days=53)
        ticked = failed_first + timedelta(days=19)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        await _inspection_visit(client, auth_headers, vin, on=failed_first, result="failed")
        await _inspection_visit(
            client, auth_headers, vin, on=failed_first + timedelta(days=9), result="failed"
        )
        (retest,) = await _pending(client, auth_headers, vin)
        done = await _mark_done(client, auth_headers, vin, retest["id"], ticked)
        assert done["reminder"]["retest"] is True
        r = await client.delete(
            f"/api/vehicles/{vin}/reminders/{retest['id']}", headers=auth_headers
        )
        assert r.status_code == 204, r.text

        deadline = failed_first + relativedelta(months=2)

        async def check() -> None:
            (mine,) = await _pending(client, auth_headers, vin)
            assert (mine["due_date"], mine["retest"]) == (deadline.isoformat(), True)
            assert (mine["anchor_kind"], mine["anchor_date"]) == ("completion", ticked.isoformat())
            assert await _pair(db_session, mine["rule"]["id"]) == (
                (deadline - (ticked + relativedelta(months=2))).days,
                ticked,
            )

        if reconciled:
            await _reconcile(client, auth_headers, vin)
        await check()
        # Bound right the first time: the next sync writes nothing, where a pair
        # bound to the failure and fixed up after would be written twice a sync.
        statements: list[str] = []

        def record(_conn, _cursor, statement: str, *_args) -> None:
            statements.append(" ".join(statement.split()))

        event.listen(test_engine.sync_engine, "before_cursor_execute", record)
        try:
            await _reconcile(client, auth_headers, vin)
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", record)
        assert any("FROM vehicle_maintenance_rules" in x for x in statements)
        assert [x for x in statements if x.startswith("UPDATE vehicle_maintenance_rules")] == []
        await check()

    @pytest.mark.parametrize("switch_on", ["form", "x1"])
    async def test_a_pending_anchor_retyped_away_takes_the_pair_with_it(
        self, client, auth_headers, db_session, switch_on
    ):
        # A stopped repeat counts from a newer visit whose line item stops being
        # an inspection meanwhile. Nothing reconciles a stopped rule, so the
        # switch-on's own reconcile moves it back to the failed visit, and the
        # pair has to follow it there (the sync can't see that coming).
        vin, rule_id, pending, l1 = await _nl_failed(client, auth_headers, db_session)
        _first, _grid6, grid8 = _nl_grid()
        failed_on = _failed_on()
        later = await _inspection_visit(client, auth_headers, vin, on=_today())
        (moved,) = await _pending(client, auth_headers, vin)
        assert moved["anchor_date"] == _today().isoformat()
        assert await _pair(db_session, rule_id) == (
            (grid8 + relativedelta(months=12) - (_today() + relativedelta(months=12))).days,
            _today(),
        )
        url = f"/api/vehicles/{vin}/reminders/{moved['id']}"
        stopped = await _put(client, auth_headers, url, {"recurrence": None})
        assert (stopped["status"], stopped["rule"]["is_active"]) == ("pending", False)
        item = later["line_items"][0]
        r = await client.put(
            f"/api/vehicles/{vin}/service-visits/{later['id']}",
            headers=auth_headers,
            json={
                "line_items": [
                    {
                        "id": item["id"],
                        "description": "Oil change",
                        "category": "Maintenance",
                        "maintenance_type": "engine_oil_filter",
                        "is_inspection": False,
                    }
                ]
            },
        )
        assert r.status_code == 200, r.text
        (still,) = await _reminders(client, auth_headers, vin, "pending")
        assert still["anchor_date"] == _today().isoformat()

        if switch_on == "form":
            await _put(client, auth_headers, url, _form(moved["rule"]["title"], 12))
        else:
            # An X.1 edit wakes the rule too, with nothing reanchoring after the
            # sync. A day earlier still leaves grid8 the six-year pass's expiry.
            _first, grid6, _grid8 = _nl_grid()
            r = await client.put(
                f"/api/vehicles/{vin}",
                headers=auth_headers,
                json={"inspection_due_date": (grid6 - timedelta(days=1)).isoformat()},
            )
            assert r.status_code == 200, r.text
        (mine,) = await _pending(client, auth_headers, vin)
        assert (mine["anchor_date"], mine["line_item_id"]) == (failed_on.isoformat(), l1)
        assert (mine["due_date"], mine["retest"]) == (grid8.isoformat(), True)
        assert await _pair(db_session, rule_id) == (
            (grid8 - (failed_on + relativedelta(months=12))).days,
            failed_on,
        )

    async def test_deleting_the_failed_visit_leaves_its_completion_as_a_pass(
        self, client, auth_headers
    ):
        first = _today() - relativedelta(years=11, months=1)
        vin = await _vehicle(client, auth_headers, first_registration=first)
        visit = await _inspection_visit(client, auth_headers, vin, on=_today(), result="failed")
        r = await client.delete(
            f"/api/vehicles/{vin}/service-visits/{visit['id']}", headers=auth_headers
        )
        assert r.status_code == 204, r.text

        (mine,) = await _pending(client, auth_headers, vin)
        assert mine["retest"] is False
        assert mine["due_date"] == (_today() + relativedelta(months=24)).isoformat()

    async def test_a_portuguese_leap_day_registration_is_due_on_the_29th(
        self, db_session, test_user
    ):
        vin = _vin()
        vehicle = Vehicle(
            vin=vin,
            user_id=test_user["id"],
            nickname="leap",
            vehicle_type="Car",
            registration_country="PT",
            first_registration_date=date(2016, 2, 29),
        )
        db_session.add(vehicle)
        await db_session.commit()
        outcome = await sync_vehicle(db_session, vehicle, today=date(2027, 6, 1))
        await db_session.commit()
        assert outcome.action == "scheduled"

        (rule,) = await _rules(db_session, vin)
        assert rule.interval_months == 12
        assert await _pair(db_session, rule.id) == (1, date(2027, 2, 28))
        pending = await maintenance_service.pending_reminder(db_session, rule.id)
        assert pending is not None
        assert (pending.anchor_date, pending.due_date) == (date(2027, 2, 28), date(2028, 2, 29))

    async def test_inspection_history_reads_in_a_fixed_number_of_statements(
        self, client, auth_headers, test_engine, test_sessionmaker
    ):
        first = _today() - relativedelta(years=11, months=1)
        short = await _vehicle(client, auth_headers, first_registration=first)
        await _inspection_visit(client, auth_headers, short, on=_today() - relativedelta(months=6))
        long = await _vehicle(client, auth_headers, first_registration=first)
        for months in (60, 40, 30, 20):
            await _inspection_visit(
                client, auth_headers, long, on=_today() - relativedelta(months=months)
            )
        for on in (_today() - relativedelta(days=5), _today()):
            (pending,) = await _pending(client, auth_headers, long)
            await _mark_done(client, auth_headers, long, pending["id"], on)

        statements: list[str] = []

        def record(_conn, _cursor, statement: str, *_args) -> None:
            statements.append(" ".join(statement.split()))

        async def reads(vin: str) -> tuple[int, int]:
            async with test_sessionmaker() as db:
                (rule,) = (
                    (await db.execute(select(MaintenanceRule).where(MaintenanceRule.vin == vin)))
                    .scalars()
                    .all()
                )
                statements.clear()
                event.listen(test_engine.sync_engine, "before_cursor_execute", record)
                try:
                    tests = await inspection_schedule_service.inspection_history(db, vin, rule)
                finally:
                    event.remove(test_engine.sync_engine, "before_cursor_execute", record)
            return len(tests), sum(1 for s in statements if s.startswith("SELECT"))

        short_tests, short_reads = await reads(short)
        long_tests, long_reads = await reads(long)
        # Typed history, the done reminders, one read of their line items.
        assert (short_tests, long_tests) == (1, 6)
        assert short_reads == long_reads == 3
