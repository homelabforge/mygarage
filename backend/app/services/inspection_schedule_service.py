"""Automatic periodic technical inspection reminders from country profiles (#211).

The profile of the vehicle's country (`country_profile_service`) says how
often the roadworthiness test recurs: `inspection.schedules`, one cadence per
vehicle type (and, where the law differs, per fuel). This module turns that
into one `MaintenanceRule` of type ``state_inspection`` with
``source='inspection'`` per vehicle, and keeps its pending reminder in step
with what the owner records, through the same lifecycle every other rule
uses: a typed service of the type completes the reminder and the successor
counts from it (`maintenance_service.reconcile_rule`).

Two parts:

- the pure part (`schedule_for`, `grid_dates`, `plan_cycle`) computes the
  cycle a vehicle is in from its first registration date, its inspection
  history (one `InspectionEvent` per day), the deadline its registration
  certificate prints (field X.1) and today, with no database;
- the database part (`sync_vehicle`, `pause_vehicle`, `sync_all`) applies
  that plan under the vehicle lock the caller holds, writing only what
  differs, so every hook that calls it twice changes nothing the second time.

When the engine has nothing to say (no country, a country without a profile
or without a schedule for this vehicle type, no first registration date, the
owner's preference off, the vehicle archived or sold) it pauses its own rule,
writes down why (``inspection_pause_reason``) and dismisses the reminder it
produced; a rule a person made is never touched. The engine only manages
rules with ``source='inspection'``: when the owner has a rule of the type
(made by hand, by a pack or from a service), the engine stands down
(``owner_rule``) and never adopts it, and a person who changes the engine's
own rule's intervals or type takes it over (`maintenance_service._take_over`).
A rename doesn't: the rule stays the engine's, keeping the owner's title.

Any sync that finds the cause gone wakes the engine's own pause: a type
corrected back, a fuel with a schedule, a release that adds one (F-6). An
inactive rule with no reason is the owner's stop (dismissing the reminder
stops the repeat, and so does switching the rule off), and a routine sync
keeps it off, type and fuel edits included. Only the owner's own edits that
could turn the engine back on (a country, a date, a sale or the X.1
deadline, the preference, an unarchive, switching the rule back on) pass
``force_reactivate``, which overrides a stop too.

Dates are indicative: the profile's cadence is the legal minimum for the
common case, the `note` of each schedule says what it leaves out, and the
owner can edit the rule's interval like any other.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, cast, get_args

from dateutil.relativedelta import relativedelta
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.maintenance_rule import MaintenanceRule
from app.models.reminder import Reminder
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.country_profile import CountryProfile, InspectionRules, InspectionSchedule
from app.schemas.maintenance import AnchorKind, RecurrenceSpec
from app.services import maintenance_service
from app.services.country_profile_service import inspection_names, profile_for_vehicle
from app.services.maintenance_recurrence import Anchor, add_interval
from app.services.settings_service import SettingsService
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils.household_time import household_today
from app.utils.logging_utils import sanitize_for_log

logger = logging.getLogger(__name__)

#: The maintenance type the engine schedules (`app.utils.maintenance_types`).
INSPECTION_TYPE = maintenance_service.ENGINE_RULE_TYPE
#: `vehicle_maintenance_rules.source` / `vehicle_reminders.source` of what it writes.
INSPECTION_SOURCE = maintenance_service.ENGINE_RULE_SOURCE
#: The instance fallback for a vehicle whose owner has no preference.
INSPECTION_AUTO_SCHEDULE_SETTING = "inspection_auto_schedule"
#: Safety net on the theoretical cadence walk (a vehicle older than this
#: many cycles is not a car anyone schedules).
_MAX_CYCLES = 400

PauseReason = Literal[
    "archived", "disabled", "no_profile", "no_schedule", "no_first_registration_date"
]
_PAUSE_REASONS = frozenset(get_args(PauseReason))
SyncAction = Literal["scheduled", "paused", "skipped", "kept"]


# ============================================================================
#  Pure part
# ============================================================================


@dataclass(frozen=True)
class InspectionEvent:
    """One inspection day on record: when, and whether the test failed."""

    on: date
    failed: bool = False


@dataclass(frozen=True)
class RecordedTest:
    """One inspection on record, before the day it's on is decided (D-F).

    A service line item has its visit and line item ids; a completion with no
    service record has neither, and `retest_done` says its reminder was the
    engine's re-test.
    """

    on: date
    failed: bool
    visit_id: int | None = None
    line_item_id: int | None = None
    retest_done: bool = False


def inspection_days(tests: Sequence[RecordedTest]) -> list[InspectionEvent]:
    """One event per day, oldest first, each day decided by D-F:

    1. A re-test ticked off without a service record passes the day.
    2. Else the day's newest line item decides: the newest visit, then its
       newest item, which is the row `best_anchor` reads first. An item added
       later to an older visit can't outvote a newer one (R1-H6).
    3. Else (only plain completions) the day passed. A plain completion on a
       day with a line item says nothing: it was ticked off before the visit
       was logged.
    """
    by_day: dict[date, list[RecordedTest]] = {}
    for test in tests:
        by_day.setdefault(test.on, []).append(test)
    days: list[InspectionEvent] = []
    for day in sorted(by_day):
        recorded = by_day[day]
        items = [t for t in recorded if t.line_item_id is not None]
        if any(t.retest_done for t in recorded) or not items:
            days.append(InspectionEvent(day))
            continue
        decider = max(items, key=lambda t: (t.visit_id or 0, t.line_item_id or 0))
        days.append(InspectionEvent(day, failed=decider.failed))
    return days


@dataclass(frozen=True)
class CyclePlan:
    """The cycle the vehicle is in: what the reminder counts from and when it is due."""

    #: What the next due date counts from: the newest inspection day, else the
    #: last grid date (or the first registration on the first cycle).
    anchor_date: date
    #: 'service' when counted from a recorded inspection, 'baseline' when
    #: computed from the first registration date alone.
    anchor_kind: AnchorKind
    #: The rule's interval in months; None for a re-test the law counts in
    #: days. The anchor plus the interval can fall short of `due_date` or
    #: overshoot it; `offset_from` gives the difference.
    interval_months: int | None
    due_date: date
    #: No inspection is due yet: the vehicle has never reached its first one.
    first_cycle: bool
    #: The newest inspection day failed, so the pending reminder is the
    #: re-test's, with a retest window or without one (D-D).
    retest: bool
    #: Days before `due_date` from which the inspection may be done, or None
    #: (no lead window, or a re-test with its own window).
    lead_days: int | None
    #: The rule's interval in days, for a re-test window the law counts in days.
    interval_days: int | None = None

    def offset_from(self, anchor_date: date) -> int:
        """The days to add to `anchor_date` plus the interval to land on
        `due_date`: an NL test on 2026-05-20 carried over to 2027-06-15 is
        12 months and 26 days."""
        counted = add_interval(anchor_date, self.interval_months, self.interval_days)
        return (self.due_date - counted).days

    @property
    def due_offset_days(self) -> int:
        """`offset_from` the plan's own anchor."""
        return self.offset_from(self.anchor_date)


def schedule_for(
    profile: CountryProfile,
    vehicle_type: str | None,
    fuel_type: str | None = None,
    fuel_type_secondary: str | None = None,
) -> InspectionSchedule | None:
    """The schedule of the profile that applies to this vehicle.

    A schedule names its vehicle types; one that also names fuel types applies
    only to a vehicle running on one of them, primary or secondary. When two
    apply (a Dutch petrol car on LPG or CNG matches both grids) the one with
    the earliest first test wins, the way the stricter fuel's rule reads it.
    A tie goes to the schedule listed first.
    """
    if profile.inspection is None or not vehicle_type:
        return None
    fuels = {f for f in (fuel_type, fuel_type_secondary) if f}
    best: InspectionSchedule | None = None
    for schedule in profile.inspection.schedules:
        if vehicle_type not in schedule.vehicle_types:
            continue
        if schedule.fuel_types and not fuels.intersection(schedule.fuel_types):
            continue
        if best is None or (schedule.steps[0].first_after_years or 0) < (
            best.steps[0].first_after_years or 0
        ):
            best = schedule
    return best


def age_in_years(first_registration: date, on: date) -> int:
    """Whole years between the first registration and `on`, birthday style.

    A 29 February car has its birthday on the 28th in common years, the same
    clamp `add_interval` uses for the dates themselves.
    """
    years = on.year - first_registration.year
    if on < first_registration + relativedelta(years=years):
        years -= 1
    return years


def every_years_at(schedule: InspectionSchedule, age_years: int) -> int:
    """How many years the cycle that starts at `age_years` lasts.

    The first step whose `until_age_years` is null or above the age applies;
    the profile schema guarantees a last step without an age limit.
    """
    for step in schedule.steps[1:]:
        if step.every_years is None:
            continue
        if step.until_age_years is None or step.until_age_years > age_years:
            return step.every_years
    last = schedule.steps[-1].every_years
    assert last is not None
    return last


def theoretical_due_dates(
    schedule: InspectionSchedule, first_registration: date, until: date
) -> list[date]:
    """Every due date from the first registration, up to and including the
    first one after `until`, assuming each inspection was done on its due date.

    France, car registered 2023-03-12, until 2026-10-07: [2027-03-12].
    Luxembourg, 2020-01-15, until 2026-10-07: [2024-01-15, 2026-01-15,
    2027-01-15] (4 years, then 2 until age 5, then yearly).
    """
    return _walk(schedule, first_registration, lambda due: due > until, anniversaries=False)


def _first_years(schedule: InspectionSchedule) -> int:
    """`first_after_years` of the first step, which the profile schema requires."""
    first = schedule.steps[0].first_after_years
    assert first is not None
    return first


def _first_due(schedule: InspectionSchedule, first_registration: date) -> date:
    """The first grid date: `first_after_years` after the first registration."""
    return first_registration + relativedelta(years=_first_years(schedule))


def _first_two_dates(schedule: InspectionSchedule, first_registration: date) -> tuple[date, date]:
    """The first two theoretical dates, which bound Luxembourg's first cycle
    (L6): 2022-05-01 and 2024-05-01 for a car registered 2018-05-01."""
    until = _first_due(schedule, first_registration)
    # The walk stops at the first date after `until`, so that's exactly two.
    g1, g2 = theoretical_due_dates(schedule, first_registration, until)
    return g1, g2


def _walk(
    schedule: InspectionSchedule,
    first_registration: date,
    done: Callable[[date], bool],
    *,
    anniversaries: bool,
) -> list[date]:
    """The cadence from the first registration, up to and including the first
    date `done` says yes to. Chained (each date from the one before) or
    counted from the registration (`anniversaries`)."""
    # Count the age along the walk instead of reading it off the date: a
    # chained 28 February due in a leap year is still the car's birthday.
    # A test recorded on that day reads a year younger, but that's only ever
    # a multiple of 4 and no shipped `until_age_years` is one.
    age = _first_years(schedule)
    due = _first_due(schedule, first_registration)
    dates = [due]
    while not done(due) and len(dates) < _MAX_CYCLES:
        step = every_years_at(schedule, age)
        age += step
        if anniversaries:
            due = first_registration + relativedelta(years=age)
        else:
            due = due + relativedelta(years=step)
        dates.append(due)
    return dates


def window_start(rules: InspectionRules, due: date) -> date | None:
    """The first day the test for `due` may be done, inclusive; None when the
    country has no lead window.

    Calendar-exact: two months before 2026-04-30 is 2026-02-28, and a window
    in days counts days (ES: 30 days before 2026-06-01 is 2026-05-02).
    """
    if rules.lead_window_days is not None:
        return due - timedelta(days=rules.lead_window_days)
    if rules.lead_window_months:
        return due - relativedelta(months=rules.lead_window_months)
    return None


def window_end(rules: InspectionRules, on: date) -> date | None:
    """The latest due date whose window holds `on`; None with no lead window.

    ES, 30 days: a test on 2026-05-02 can answer an expiry up to 2026-06-01.
    NL, 2 months: a test on 2026-02-28 can answer one up to 2026-04-30.
    """
    if rules.lead_window_days is not None:
        return on + timedelta(days=rules.lead_window_days)
    if rules.lead_window_months:
        end = add_interval(on, rules.lead_window_months, None)
        if on + relativedelta(day=31) == on:
            # A month-end test answers the whole target month: counting back
            # from any later day there clamps to `on` too.
            return end + relativedelta(day=31)
        return end
    return None


def lead_days_for(rules: InspectionRules, due: date) -> int | None:
    """How many days before `due` its window opens, or None with no window.

    Six calendar months before 2027-03-12 is 181 days, not 180.
    """
    start = window_start(rules, due)
    return (due - start).days if start is not None else None


def _window_opens(rules: InspectionRules, due: date) -> date:
    """The first day the test for `due` may be done: its window's start, or
    with no window the date itself."""
    start = window_start(rules, due)
    return start if start is not None else due


def _opens_after(rules: InspectionRules, due: date, until: date) -> bool:
    """Whether the test for `due` can't be done yet on `until`: its window
    opens after it, or with no window the date itself is after it."""
    return _window_opens(rules, due) > until


def anniversary_dates(
    schedule: InspectionSchedule, first_registration: date, until: date, rules: InspectionRules
) -> list[date]:
    """The due dates counted from the first registration's day and month (PT),
    up to and including the first one whose window opens after `until`.

    A 29 February car keeps the 29th in leap years: 2020-02-29, 2022-02-28,
    2024-02-29. The chained walk would drift to 2024-02-28.
    """
    return _walk(
        schedule,
        first_registration,
        lambda due: _opens_after(rules, due, until),
        anniversaries=True,
    )


def grid_dates(
    rules: InspectionRules, schedule: InspectionSchedule, first_registration: date, until: date
) -> list[date]:
    """The registration grid: anniversaries where the law keeps them, else the
    chained cadence (validity counts from the issue day in NL, ES and LU).

    Either way it walks up to and including the first date whose window opens
    after `until`, so a test inside a window still finds the date after it.
    The grid is the baseline's, and Portugal's for every test; it never stands
    in for an expiry the app doesn't know (F-2).
    """
    if rules.cycle_start == "anniversary":
        return anniversary_dates(schedule, first_registration, until, rules)
    return _walk(
        schedule,
        first_registration,
        lambda due: _opens_after(rules, due, until),
        anniversaries=False,
    )


def _months_between(start: date, end: date) -> int:
    """Whole calendar months from `start` to `end`, as `add_interval` counts
    them: 2024-02-29 to 2027-02-28 is 36, because 2024-02-29 plus 36 months
    lands on 2027-02-28 (month-end clamped), which is what the rule's
    interval must reproduce."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if add_interval(start, months, None) > end:
        months -= 1
    return max(months, 1)


def _count_from(
    schedule: InspectionSchedule,
    first_registration: date,
    day: date,
    *,
    aged: date | None = None,
) -> tuple[date, int]:
    """`day` plus the cycle for the vehicle's age on `aged` (`day` itself by
    default), and that cycle in months."""
    age_day = aged if aged is not None else day
    months = every_years_at(schedule, age_in_years(first_registration, age_day)) * 12
    return add_interval(day, months, None), months


def earliest_due(
    rules: InspectionRules, schedule: InspectionSchedule, first_registration: date, on: date
) -> tuple[date, int]:
    """The earliest expiry the law gives a pass on `on` that answered nothing
    the app knows, and the months that count it from `on`.

    That's the test date plus the cycle at its age: carrying over to any
    expiry after it only lands later. With `age_on: cycle_start` (ES) the
    cycle is read at the expiry, so a birthday inside the window where the
    cycle drops comes out earlier: ES, registered 2016-06-01, a pass on
    2026-05-15 gives (2027-06-01, 12), not 2028-05-15.
    """
    due, months = _count_from(schedule, first_registration, on)
    if rules.age_on == "cycle_start":
        end = window_end(rules, on)
        assert end is not None  # cycle_start comes with carry_over, which has a window
        # The next birthday is always after `on`; it counts if the window reaches it.
        age = age_in_years(first_registration, on)
        birthday = first_registration + relativedelta(years=age + 1)
        if birthday <= end:
            cut, cut_months = _count_from(schedule, first_registration, birthday)
            if cut < due:
                return cut, cut_months
    return due, months


def known_expiry(
    rules: InspectionRules,
    schedule: InspectionSchedule,
    first_registration: date,
    on: date,
    deadline: date | None,
) -> date | None:
    """The expiry the first logged test, on `on`, answered, when the app
    knows it; None when it doesn't.

    1. The X.1 `deadline`, when it's before the earliest date this test could
       give and less than a cycle behind the test. That's the certificate this
       test renewed, early or late. One on or after that earliest date may be
       this test's own result, and one a cycle old is a cycle the owner is
       assumed to have passed. In a carry-over country whose first test
       doesn't carry over (LU, ES), one on or before the first grid date is
       no full-term certificate (D8a), so it's no expiry either. It still
       holds the baseline (`plan_cycle`).
    2. The first grid date, when the first test carries over to it (NL, L1
       15(2)) and the test came on or before it. On it, the test runs from
       that day (15(1)): the same date, and just as exact.
    3. Otherwise nothing. The registration grid isn't a known expiry: a car
       whose real dates drifted off it would inherit the drift late (F-2).
    """
    first_date = _first_due(schedule, first_registration)
    # A new car's X.1 is just its first date: nothing to carry over to (D8a).
    # Test-date and anniversary countries never carry over, so it stays known
    # there, where it can hold a no-window failure's due date.
    no_certificate = (
        deadline is not None
        and deadline <= first_date
        and rules.cycle_start == "carry_over"
        and not rules.first_test_carries_over
    )
    if deadline is not None and not no_certificate:
        earliest, _months = earliest_due(rules, schedule, first_registration, on)
        cycle_end, _cycle = _count_from(schedule, first_registration, deadline)
        if deadline < earliest and on < cycle_end:
            return deadline
    if rules.first_test_carries_over and on <= first_date:
        return first_date
    return None


def _next_anniversary(
    rules: InspectionRules, schedule: InspectionSchedule, first_registration: date, on: date
) -> tuple[date, int]:
    """Portugal: a pass on `on` is due again on the first anniversary whose
    window hasn't opened yet, early or late, and the months from the one
    before it. Before the first window that's the first anniversary, with
    the cycle after it: the offset carries the date, and a plain count from
    the first real test needs the regular cycle, not the four years (F-2)."""
    grid = grid_dates(rules, schedule, first_registration, on)
    if len(grid) > 1:
        return grid[-1], _months_between(grid[-2], grid[-1])
    first, after = grid_dates(rules, schedule, first_registration, grid[0])[:2]
    return first, _months_between(first, after)


def _carry_over(
    rules: InspectionRules,
    schedule: InspectionSchedule,
    first_registration: date,
    on: date,
    expiry: date,
) -> tuple[date, int]:
    """The expiry a pass on `on` sets when the one before it is known, and its
    months: carried over from `expiry` inside its window, else counted from
    the test (late, early before the window, or a test-date country)."""
    if rules.cycle_start == "carry_over":
        start = window_start(rules, expiry)
        assert start is not None  # carry_over needs a lead window
        if start <= on < expiry:
            aged = expiry if rules.age_on == "cycle_start" else on
            return _count_from(schedule, first_registration, expiry, aged=aged)
    return _count_from(schedule, first_registration, on)


def _passed(
    rules: InspectionRules,
    schedule: InspectionSchedule,
    first_registration: date,
    on: date,
    expiry: date | None,
    known: bool,
) -> tuple[date, int, bool]:
    """What a pass on `on` leaves (D-D): the expiry, its months, and whether
    that expiry is known from here on. `expiry` and `known` are the fold's so
    far. Portugal's anniversary goes on its own (the flags below need
    `carry_over`); otherwise first match wins:

    1. `first_cycle_on_grid` and before the first date's window: due on the
       first date, with the months of the cycle after it (F-2). That
       certificate only runs to it, so it isn't one for the law's full term
       and `known` stays as it was.
    2. `first_cycle_on_grid`, nothing known, from the first date up to the
       second's window: a late first test. Due on the second date, or a full
       cycle at the second date's cadence when that's later.
    3. `early_test_keeps_expiry` and before a known expiry's window: a
       voluntary test, never due before that expiry. Its cycle is the second
       date's before the second date with `first_cycle_on_grid` (only the
       first test gets two years, L6), else the one for the age on `on`.
    4. Otherwise the carry-over from a known expiry.
    5. Nothing known, without `early_test_keeps_expiry`, and either by the
       first date (no full-term certificate to answer, D8a) or before the
       window of the expiry the fold has so far (the real one's window is
       later still): counted from the test, and known, since no unlogged
       history changes it (b1, b2).
    6. Otherwise `earliest_due`. That's an estimate, the earliest of the
       expiries the test could have set, so it stays unknown (R1-H1): read
       as known, an underestimate opens its carry-over window early and a
       test in the gap carries over late. Luxembourg's first test before the
       first date is exact (nothing before it holds a full-term certificate,
       L6, L7), so that one is known.

    So the chain gets exact only from a start no unlogged history moves: an
    X.1, the first Dutch APK date, Spain's first ITV by its date,
    Luxembourg's first cycle, Portugal's anniversaries, or a pass before
    every window it could have answered.

    Known limits (D3): with nothing logged before it, a test in row 2's band
    reads as a late first test, even if an on-time one went unlogged. An X.1
    that is a late first test's own result reads as known (it's before
    `earliest_due`), so the test takes row 3: same date on LU's grid, but 12
    months instead of 24.
    """
    if rules.cycle_start == "anniversary":
        due, months = _next_anniversary(rules, schedule, first_registration, on)
        return due, months, True
    g2: date | None = None
    exact = False
    if rules.first_cycle_on_grid:
        g1, g2 = _first_two_dates(schedule, first_registration)
        if on < _window_opens(rules, g1):
            # Only good until the first date, so it doesn't count as a known
            # expiry for the next test (L6, L7). The months are the next
            # cycle's: the offset carries the date, and a plain count from the
            # first compulsory test needs the two years (F-2).
            return g1, _months_between(g1, g2), known
        exact = on < g1
        if not known and g1 <= on < _window_opens(rules, g2):
            counted, months = _count_from(schedule, first_registration, on, aged=g2)
            if counted >= g2:
                return counted, months, True
            return g2, _months_between(g1, g2), True
    if known:
        assert expiry is not None  # known means there's an expiry
        if rules.early_test_keeps_expiry and on < _window_opens(rules, expiry):
            # A voluntary test never cuts the certificate short (L6). Months
            # stay the cycle's even when the expiry wins, or a pass logged
            # while the sync is down would count late.
            aged = g2 if g2 is not None and on < g2 else on
            counted, months = _count_from(schedule, first_registration, on, aged=aged)
            return max(counted, expiry), months, True
        due, months = _carry_over(rules, schedule, first_registration, on, expiry)
        return due, months, True
    if not rules.early_test_keeps_expiry:
        # Nothing unlogged changes these, so they're known (b1, b2). By the
        # first date there's no full-term certificate to answer (D8a; NL's
        # first test never gets here, `known_expiry` has it). Before even the
        # estimate's window, the real expiry's window is later still. A
        # test-date country counts every pass from its day anyway.
        by_first_date = on <= _first_due(schedule, first_registration)
        if by_first_date or (expiry is not None and on < _window_opens(rules, expiry)):
            due, months = _count_from(schedule, first_registration, on)
            return due, months, True
    due, months = earliest_due(rules, schedule, first_registration, on)
    return due, months, exact


def _has_retest_window(rules: InspectionRules) -> bool:
    """Whether the law gives a failed test a re-test window, in months or days."""
    return rules.retest_window_months is not None or rules.retest_window_days is not None


def _retest_due(rules: InspectionRules, failed_on: date) -> date:
    """The last day of the re-test window a failure on `failed_on` opens."""
    return add_interval(failed_on, rules.retest_window_months, rules.retest_window_days)


@dataclass(frozen=True)
class _Folded:
    """Where the history leaves the cycle (D-D)."""

    #: The current expiry: what the last pass set, the known one, or with
    #: neither the first failed day of the run.
    expiry: date
    #: The months of the row that set `expiry` on a pass; 0 before any pass.
    months: int
    #: The day the re-test window counts from with `retest_from:
    #: first_failure`: the first failure since the last pass, or the one that
    #: started a new run past the deadline. None when no failure is pending.
    first_fail: date | None


def _fold(
    rules: InspectionRules,
    schedule: InspectionSchedule,
    first_registration: date,
    history: Sequence[InspectionEvent],
    deadline: date | None,
) -> _Folded:
    """Fold the history, oldest first, into the cycle it leaves (D-D).

    The first day reads what it answered from `known_expiry`. A pass with
    nothing known counts from itself (`earliest_due`), so it's never later
    than the law. What it sets is only the earliest expiry it could have set,
    so the pass after it counts from itself too: the chain gets exact only
    from a start no unlogged history moves (an X.1, the first Dutch APK
    date, Spain's first ITV by its date, Luxembourg's first cycle,
    Portugal's anniversaries, a pass before every window it could have
    answered; `_passed`, R1-H1). A failed day never
    moves a known expiry (D-E). With none it stands in for one, so a run of
    failures stays due on its first day, but it isn't known: the pass after
    it still counts like a first one.
    """
    expiry = known_expiry(rules, schedule, first_registration, history[0].on, deadline)
    known = expiry is not None
    months = 0
    first_fail: date | None = None
    for event in history:
        if event.failed:
            # The first failure after a pass opens a run. With first_failure one
            # past the deadline opens a new run too (Spain's full ITV, L13 11.4).
            if first_fail is None or (
                rules.retest_from == "first_failure" and event.on > _retest_due(rules, first_fail)
            ):
                first_fail = event.on
            if expiry is None:
                expiry = event.on
            continue
        expiry, months, known = _passed(
            rules, schedule, first_registration, event.on, expiry, known
        )
        first_fail = None
    assert expiry is not None  # history is never empty here
    return _Folded(expiry, months, first_fail)


def plan_cycle(
    profile: CountryProfile,
    schedule: InspectionSchedule,
    first_registration: date,
    today: date,
    *,
    history: Sequence[InspectionEvent] = (),
    deadline: date | None = None,
) -> CyclePlan:
    """The cycle the vehicle is in.

    `history` is one event per inspection day on record, oldest first. The
    newest day anchors the plan, and the days fold oldest first (`_fold`).

    1. The newest day failed and the profile has a retest window (months or
       days): the re-test is due that long after the newest failure, or after
       the first of the run with `retest_from: first_failure`, with no lead
       window. Past a Spanish deadline it stays there, overdue.
    2. The newest day failed and there's no retest window: due on the expiry
       the fold ends on, the known one or else the run's first failed day,
       with the cycle for the age on the test day. Overdue when the test came
       after it; a failure never starts a fresh cycle.
    3. The newest day passed: due on the expiry the fold ends on. Where the
       law carries an early test over (NL, ES, LU), keeps the anniversary
       (PT), or keeps the first cycle on the grid and the expiry a voluntary
       test answered (LU), that's not the anchor plus the interval, and
       `due_offset_days` is the difference.
    4. Nothing on record: the registration grid (`grid_dates`). The reminder
       counts from the last grid date (the owner is assumed to have passed
       it) and is due on the next one; before the first one it counts from
       the first registration itself.
    5. Nothing on record but a `deadline` (field X.1 of the registration
       certificate, the date the next test is due by) inside the current
       grid cycle, after its anchor and before the next date: the reminder is
       due on the deadline, past or not, and counts from one cycle before it.
       A later deadline changes nothing. So does one on or before the anchor:
       X.1 is printed when the certificate is issued and isn't reprinted after
       each test, so an old one is a cycle the owner is assumed to have
       passed, like the anchor itself. With a test on record, X.1 only tells
       the first one what it answered (`known_expiry`). Counted back and forth
       by whole months, a deadline on 29 February comes out a day early,
       never late.

    A failed newest day always makes `retest` True: the pending reminder is
    the re-test's in 1 and 2 alike. Apart from 1, which has none, every
    plan's `lead_days` counts back from its own `due_date`.
    """
    rules = profile.inspection
    assert rules is not None

    if history:
        newest = history[-1]
        folded = _fold(rules, schedule, first_registration, history, deadline)
        if newest.failed and _has_retest_window(rules):
            start = folded.first_fail if rules.retest_from == "first_failure" else newest.on
            assert start is not None  # the newest day failed, so a run is open
            # A six-month lead before a two-month re-test is just noise.
            return CyclePlan(
                anchor_date=newest.on,
                anchor_kind="service",
                interval_months=rules.retest_window_months,
                interval_days=rules.retest_window_days,
                due_date=_retest_due(rules, start),
                first_cycle=False,
                retest=True,
                lead_days=None,
            )
        if newest.failed:
            # No re-test window in the law: the expiry stands, overdue when
            # the test came after it, with the cycle for the age on test day.
            _counted, months = _count_from(schedule, first_registration, newest.on)
            return CyclePlan(
                anchor_date=newest.on,
                anchor_kind="service",
                interval_months=months,
                due_date=folded.expiry,
                first_cycle=False,
                retest=True,
                lead_days=lead_days_for(rules, folded.expiry),
            )
        return CyclePlan(
            anchor_date=newest.on,
            anchor_kind="service",
            interval_months=folded.months,
            due_date=folded.expiry,
            first_cycle=False,
            retest=False,
            lead_days=lead_days_for(rules, folded.expiry),
        )

    dues = grid_dates(rules, schedule, first_registration, today)
    past = [d for d in dues if d <= today]
    due = next(d for d in dues if d > today)
    anchor = past[-1] if past else first_registration
    months = _months_between(anchor, due)
    if deadline is not None and anchor < deadline < due:
        start = deadline - relativedelta(months=months)
        held = add_interval(start, months, None)
        return CyclePlan(
            anchor_date=start,
            anchor_kind="baseline",
            interval_months=months,
            due_date=held,
            first_cycle=not past,
            retest=False,
            lead_days=lead_days_for(rules, held),
        )
    return CyclePlan(
        anchor_date=anchor,
        anchor_kind="baseline",
        interval_months=months,
        due_date=due,
        first_cycle=not past,
        retest=False,
        lead_days=lead_days_for(rules, due),
    )


# ============================================================================
#  Database part
# ============================================================================


@dataclass(frozen=True)
class SyncResult:
    """What `sync_vehicle` did, for logs and tests."""

    action: SyncAction
    rule_id: int | None = None
    reminder_id: int | None = None
    reason: str | None = None


def _engine_named(title: str | None) -> bool:
    """Whether a title is one the engine issued: any shipped profile's name
    for the test, or nothing at all. Any other is the owner's, and a rename
    leaves the rule the engine's, so the sync keeps it."""
    return not (title or "").strip() or title in inspection_names()


async def auto_schedule_enabled(db: AsyncSession, vehicle: Vehicle) -> bool:
    """The owner's preference; the instance setting for an ownerless vehicle."""
    if vehicle.user_id is not None:
        owner = await db.get(User, vehicle.user_id)
        if owner is not None:
            return bool(owner.inspection_auto_schedule)
    return await SettingsService.get_bool(db, INSPECTION_AUTO_SCHEDULE_SETTING, default=True)


async def _schedule_or_gap(
    db: AsyncSession, vehicle: Vehicle
) -> tuple[CountryProfile, InspectionSchedule] | str:
    """The profile and schedule the engine plans the vehicle on, else the data
    it lacks, named as `plan_for` names it (`no_profile`, `no_schedule`,
    `no_first_registration_date`, in that order)."""
    profile = await profile_for_vehicle(db, vehicle)
    if profile is None or profile.inspection is None:
        return "no_profile"
    schedule = schedule_for(
        profile, vehicle.vehicle_type, vehicle.fuel_type, vehicle.fuel_type_secondary
    )
    if schedule is None:
        return "no_schedule"
    if vehicle.first_registration_date is None:
        return "no_first_registration_date"
    return profile, schedule


async def regular_cycle(db: AsyncSession, vin: str, on: date) -> tuple[int, InspectionRules] | str:
    """The vehicle's ordinary cycle after a test on `on`, in months, and the
    profile's rules for its window: 24 for a French car of three or eleven.
    Without a profile, a schedule or a first registration date, the data gap
    reason instead, as `plan_for` names it.

    A takeover hands the owner this instead of the engine's current interval
    (a first test's four years, a re-test's weeks), which they never chose.
    """
    vehicle = await db.get(Vehicle, vin)
    assert vehicle is not None  # the caller holds the vehicle's rule
    found = await _schedule_or_gap(db, vehicle)
    if isinstance(found, str):
        return found
    profile, schedule = found
    assert profile.inspection is not None  # _schedule_or_gap checked it
    assert vehicle.first_registration_date is not None  # same
    _due, months = _count_from(schedule, vehicle.first_registration_date, on)
    return months, profile.inspection


async def engine_rule(db: AsyncSession, vin: str) -> MaintenanceRule | None:
    """The engine's own rule on the vehicle, if any."""
    rules = await maintenance_service.rules_of_type(db, vin, INSPECTION_TYPE)
    return next((r for r in rules if maintenance_service.is_engine_rule(r)), None)


async def pause_vehicle(db: AsyncSession, vin: str, *, reason: PauseReason) -> SyncResult:
    """Deactivate the engine's rule, say why, and dismiss its pending reminder.

    Switching an active rule off stores `reason` on it, and the sync that finds
    the cause gone wakes it. On a rule that's off already, an engine pause
    takes the new reason, and a rule with none stays without: that's the
    owner's stop, and waking it would undo a dismissal. A rule a person made
    (any other `source`) is left alone: the engine only takes back what it
    wrote. The caller holds the lock and commits.
    """
    rule = await engine_rule(db, vin)
    if rule is None:
        return SyncResult("skipped", reason=reason)
    changed = False
    if rule.is_active:
        rule.is_active = False
        rule.inspection_pause_reason = reason
        changed = True
    elif rule.inspection_pause_reason is not None and rule.inspection_pause_reason != reason:
        rule.inspection_pause_reason = reason
        changed = True
    pending = await maintenance_service.pending_reminder(db, rule.id)
    if pending is not None:
        pending.status = "dismissed"
        changed = True
    if changed:
        await db.flush()
    return SyncResult(
        "paused" if changed else "skipped",
        rule_id=rule.id,
        reminder_id=pending.id if pending is not None else None,
        reason=reason,
    )


async def inspection_history(
    db: AsyncSession, vin: str, rule: MaintenanceRule | None
) -> list[RecordedTest]:
    """Every inspection on record, the same set `best_anchor` reads: the typed
    line items no other rule owns, and the rule's completions. Unordered;
    `inspection_days` sorts them into days.

    This read is at most three statements, however long the history (R1-F6):
    the typed history, the rule's done reminders, and one read of every line
    item either names. Only this one: the sync's `best_anchor` still reads
    each linked completion on its own, as on main (R1-F1). A completion
    linked to a line item counts as that line item,
    read as it is now; one whose line item is gone counts as a plain
    completion. Work of another type than the rule tracks is skipped, as
    `_latest_completion` skips it.
    """
    typed = await maintenance_service.typed_history(
        db, vin, INSPECTION_TYPE, for_rule_id=rule.id if rule is not None else None
    )
    item_ids = {row.line_item_id for row in typed}
    linked: list[tuple[int, date, bool]] = []
    plain: list[RecordedTest] = []
    if rule is not None:
        done = await db.execute(
            select(
                Reminder.completed_date,
                Reminder.completed_line_item_id,
                Reminder.maintenance_type,
                Reminder.retest,
            ).where(
                Reminder.rule_id == rule.id,
                Reminder.status == "done",
                Reminder.completed_date.isnot(None),
            )
        )
        for completed_on, line_item_id, maintenance_type, retest in done.all():
            assert completed_on is not None  # the query asks for it
            if maintenance_service.of_another_type(rule, maintenance_type):
                continue
            if line_item_id is None:
                plain.append(RecordedTest(completed_on, False, retest_done=retest))
            else:
                linked.append((line_item_id, completed_on, retest))
                item_ids.add(line_item_id)

    read: dict[int, tuple[RecordedTest, str | None]] = {}
    if item_ids:
        result = await db.execute(
            select(
                ServiceLineItem.id,
                ServiceLineItem.visit_id,
                ServiceLineItem.inspection_result,
                ServiceLineItem.maintenance_type,
                ServiceVisit.date,
            )
            .join(ServiceVisit, ServiceLineItem.visit_id == ServiceVisit.id)
            .where(ServiceLineItem.id.in_(item_ids), ServiceVisit.vin == vin)
        )
        for line_item_id, visit_id, inspection_result, maintenance_type, on in result.all():
            test = RecordedTest(on, inspection_result == "failed", visit_id, line_item_id)
            read[line_item_id] = (test, maintenance_type)

    # Keyed by line item: a completion linked to a typed one is the same test.
    tests: dict[int, RecordedTest] = {}
    for row in typed:
        if row.line_item_id in read:
            tests[row.line_item_id] = read[row.line_item_id][0]
        else:
            # Gone between the two reads. Only a writer without the vehicle
            # lock gets here, on PG's read committed.
            logger.warning(
                "Inspection history for %s lost line item %s between reads",
                sanitize_for_log(vin),
                row.line_item_id,
            )
    for line_item_id, completed_on, retest in linked:
        assert rule is not None  # only a rule has completions
        if line_item_id not in read:
            # Gone since, or another vehicle's: the completion's own snapshot stands.
            plain.append(RecordedTest(completed_on, False, retest_done=retest))
        elif not maintenance_service.of_another_type(rule, read[line_item_id][1]):
            tests[line_item_id] = read[line_item_id][0]
    return [*tests.values(), *plain]


def _kept_anchor_date(pending: Reminder | None, newest: Anchor) -> date:
    """The anchor date reconcile will leave the pending reminder on, for the pair.

    The history's newest event, unless the pending reminder counts from a newer
    event of its own, which reconcile keeps over an older one: a re-test ticked
    off and then deleted leaves its successor on the tick (R1-H2). A baseline
    or a service whose line item is gone never holds out.
    """
    held = maintenance_service.anchor_of(pending) if pending is not None else None
    if (
        held is None
        or held.kind == "baseline"
        or (held.kind == "service" and held.line_item_id is None)
        or held.date <= newest.date
    ):
        return newest.date
    return held.date


@dataclass(frozen=True)
class EnginePlan:
    """What the engine would do for a vehicle, with nothing written (PL).

    `reason` says why it would stand down (a pause reason, `two_rules`,
    `owner_rule` or `inactive`), else `plan` is the cycle it would apply.
    """

    reason: str | None = None
    rule: MaintenanceRule | None = None
    profile: CountryProfile | None = None
    history: tuple[InspectionEvent, ...] = ()
    plan: CyclePlan | None = None


async def plan_for(
    db: AsyncSession,
    vehicle: Vehicle,
    *,
    today: date | None = None,
    force_reactivate: bool = False,
    extra: Sequence[RecordedTest] = (),
) -> EnginePlan:
    """The checks and the plan `sync_vehicle` makes, reading only.

    `extra` adds tests to the history as if they were on record: a line item
    a pack or a create is about to make inspection history, or a pass about
    to be recorded today. One of the same line item replaces the stored copy.
    A caller previews with this what the sync it runs later does.
    """
    if today is None:
        today = household_today()
    vin = vehicle.vin
    if vehicle.archived_at is not None or vehicle.sold_date is not None:
        return EnginePlan("archived")
    if not await auto_schedule_enabled(db, vehicle):
        return EnginePlan("disabled")
    found = await _schedule_or_gap(db, vehicle)
    if isinstance(found, str):
        return EnginePlan(found)
    profile, schedule = found
    assert vehicle.first_registration_date is not None  # _schedule_or_gap checked it

    rules = await maintenance_service.rules_of_type(db, vin, INSPECTION_TYPE)
    if len(rules) >= 2:
        return EnginePlan("two_rules")
    rule = rules[0] if rules else None
    if rule is not None and rule.source != INSPECTION_SOURCE:
        # The owner's own rule for the test (manual, a pack, a service): it
        # is theirs, intervals and title included. No adoption (R1-F5).
        return EnginePlan("owner_rule", rule)
    if (
        rule is not None
        and not rule.is_active
        and rule.inspection_pause_reason is None
        and not force_reactivate
    ):
        # No reason means the owner stopped it, so a routine sync keeps its
        # hands off. An engine pause gets here only once none of the checks
        # above holds anymore, and ensure_rule switches it back on.
        return EnginePlan("inactive", rule)

    recorded = await inspection_history(db, vin, rule)
    if extra:
        added = {t.line_item_id for t in extra if t.line_item_id is not None}
        recorded = [t for t in recorded if t.line_item_id not in added] + list(extra)
    history = inspection_days(recorded)
    plan = plan_cycle(
        profile,
        schedule,
        vehicle.first_registration_date,
        today,
        history=history,
        deadline=vehicle.inspection_due_date,
    )
    return EnginePlan(None, rule, profile, tuple(history), plan)


async def sync_vehicle(
    db: AsyncSession,
    vehicle: Vehicle,
    *,
    today: date | None = None,
    force_reactivate: bool = False,
) -> SyncResult:
    """Bring the vehicle's inspection rule and reminder in line with its profile.

    The caller holds `lock_vehicle_for_write` and commits. Idempotent: a
    second call writes nothing. The checks and the plan are `plan_for`'s.
    """
    if today is None:
        today = household_today()
    vin = vehicle.vin

    found = await plan_for(db, vehicle, today=today, force_reactivate=force_reactivate)
    if found.reason in _PAUSE_REASONS:
        return await pause_vehicle(db, vin, reason=cast(PauseReason, found.reason))
    if found.reason == "two_rules":
        logger.warning(
            "Inspection schedule skipped for %s: two %s rules exist",
            sanitize_for_log(vin),
            INSPECTION_TYPE,
        )
        return SyncResult("skipped", reason="two_rules")
    if found.reason == "owner_rule":
        assert found.rule is not None  # owner_rule names it
        return SyncResult("skipped", rule_id=found.rule.id, reason="owner_rule")
    if found.reason == "inactive":
        assert found.rule is not None  # inactive names it
        return SyncResult("kept", rule_id=found.rule.id, reason="inactive")
    plan, history, profile = found.plan, found.history, found.profile
    assert plan is not None and profile is not None  # no reason: a plan
    assert profile.inspection is not None  # plan_for checked it

    resolution = await maintenance_service.ensure_rule(
        db,
        vin,
        maintenance_type=INSPECTION_TYPE,
        title=profile.inspection.name,
        intervals=RecurrenceSpec(
            interval_months=plan.interval_months, interval_days=plan.interval_days
        ),
        source=INSPECTION_SOURCE,
    )
    rule = resolution.rule
    # The test's proper name (« Contrôle technique », « Hauptuntersuchung
    # (HU) ») follows the vehicle's country, unless the owner named it.
    if rule.title != profile.inspection.name and _engine_named(rule.title):
        rule.title = profile.inspection.name
    if rule.lead_days != plan.lead_days:
        rule.lead_days = plan.lead_days
    # Scheduled, so whatever paused it is gone. Left on an active rule, a reason
    # would make the owner's next stop look like a pause the next sync wakes.
    if rule.inspection_pause_reason is not None:
        rule.inspection_pause_reason = None

    # The pair lands the reminder on the plan's date from wherever it counts
    # from (D-A). After ensure_rule, which drops it whenever the intervals move.
    anchor: Anchor | None = None
    anchor_date = plan.anchor_date
    if history:
        anchor = await maintenance_service.best_anchor(db, rule)
        if anchor is not None:
            anchor_date = _kept_anchor_date(
                await maintenance_service.pending_reminder(db, rule.id), anchor
            )
    maintenance_service.write_pair(rule, plan.offset_from(anchor_date), anchor_date)
    await db.flush()

    if history:
        # A real inspection on record: the ordinary lifecycle completes the
        # pending reminder from it (or re-anchors a placeholder) and the
        # successor counts from it, landing on the plan's date.
        reminder = await maintenance_service.reconcile_rule(db, rule, candidate=anchor, today=today)
        if reminder is not None and reminder.anchor_date not in (None, anchor_date):
            # Reconcile ended somewhere `_kept_anchor_date` didn't see coming, so
            # the pair follows it there: anchor, pair and date agree (R1-H2).
            assert reminder.anchor_date is not None  # checked just above
            maintenance_service.write_pair(
                rule, plan.offset_from(reminder.anchor_date), reminder.anchor_date
            )
            held = maintenance_service.anchor_of(reminder)
            if held is not None:
                await maintenance_service.reanchor_pending(db, reminder, rule, held)
    else:
        baseline = Anchor("baseline", plan.anchor_date)
        reminder = await maintenance_service.pending_reminder(db, rule.id)
        if reminder is None:
            reminder = await maintenance_service.create_reminder_for_rule(db, rule, baseline)
        else:
            await maintenance_service.reanchor_pending(db, reminder, rule, baseline)
    if reminder is not None:
        if reminder.source != INSPECTION_SOURCE:
            reminder.source = INSPECTION_SOURCE
        if reminder.title != rule.title:
            reminder.title = rule.title
        # The newest day failed: this is the re-test's reminder (D-F reads it).
        if reminder.retest != plan.retest:
            reminder.retest = plan.retest
    await db.flush()
    return SyncResult(
        "scheduled",
        rule_id=rule.id,
        reminder_id=reminder.id if reminder is not None else None,
    )


async def sync_vehicle_by_vin(
    db: AsyncSession, vin: str, *, force_reactivate: bool = False
) -> SyncResult | None:
    """`sync_vehicle` for a VIN the caller has locked; None for an unknown VIN."""
    vehicle = await db.get(Vehicle, vin)
    if vehicle is None:
        return None
    return await sync_vehicle(db, vehicle, force_reactivate=force_reactivate)


async def pause_vehicle_locked(db: AsyncSession, vin: str) -> None:
    """Lock, pause, commit: the archive hook. A failure is logged, never raised."""
    try:
        await lock_vehicle_for_write(db, vin)
        await pause_vehicle(db, vin, reason="archived")
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - the archive already succeeded
        await db.rollback()
        logger.error(
            "Inspection schedule pause failed for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(exc),
        )


async def resync_vehicle(db: AsyncSession, vin: str, *, force_reactivate: bool = False) -> None:
    """The hook a vehicle or preference write calls after its own commit.

    Goes through `maintenance_service.reconcile_vehicle`, which locks, runs
    every active rule and this engine, commits, and logs a failure instead
    of failing the request that already persisted the change. Either way the
    session is left clean, so a caller reloads what a rollback expired
    (`refresh_if_expired`) and carries on.
    """
    try:
        await maintenance_service.reconcile_vehicle(
            db, vin, inspection_force_reactivate=force_reactivate
        )
    except HTTPException as exc:
        # The lock could not be taken in time: the next hook or the daily
        # sync repairs from the same state.
        logger.warning(
            "Inspection schedule sync deferred for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(exc.detail),
        )
        # On PostgreSQL the timeout also aborted the transaction, so it's
        # rolled back for whatever runs next.
        await db.rollback()


async def resync_user_vehicles(db: AsyncSession, user_id: int) -> None:
    """Every live vehicle of the user, after their country or preference changed."""
    result = await db.execute(
        select(Vehicle.vin).where(Vehicle.user_id == user_id, Vehicle.archived_at.is_(None))
    )
    for vin in result.scalars().all():
        await resync_vehicle(db, vin, force_reactivate=True)


async def sync_all(db: AsyncSession, *, today: date | None = None) -> dict[str, int]:
    """The daily job: every live vehicle, one transaction each.

    Catches up with what no hook sees: an instance setting changed, a profile
    corrected by a release, a vehicle whose owner's preference was set before
    the vehicle existed. Returns the count of each action, for the log.
    """
    result = await db.execute(select(Vehicle.vin).where(Vehicle.archived_at.is_(None)))
    vins = list(result.scalars().all())
    # The listing opened no write transaction on SQLite, but a rollback here
    # keeps the lock below from ever finding one open.
    await db.rollback()
    counts: dict[str, int] = {}
    for vin in vins:
        try:
            await lock_vehicle_for_write(db, vin)
            vehicle = await db.get(Vehicle, vin)
            if vehicle is None:
                await db.rollback()
                continue
            outcome = await sync_vehicle(db, vehicle, today=today)
            await db.commit()
            counts[outcome.action] = counts.get(outcome.action, 0) + 1
        except Exception as exc:  # noqa: BLE001 - one vehicle must not stop the sweep
            await db.rollback()
            counts["failed"] = counts.get("failed", 0) + 1
            logger.error(
                "Inspection schedule sync failed for %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(exc),
            )
    return counts
