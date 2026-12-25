"""The pure half of the inspection engine (#211): which schedule applies, the
theoretical cadence from the first registration, and the cycle a vehicle is
in from what is on record (the fold over its passed tests).

Every expected date below is a hand-written literal against the SHIPPED
profiles, so a cadence typo in a data file fails here with the country's
name in the test id.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.country_profile import InspectionRules, InspectionSchedule, InspectionStep
from app.schemas.maintenance import AnchorCandidate
from app.services import inspection_schedule_service, maintenance_service
from app.services.country_profile_service import load_profile
from app.services.inspection_schedule_service import (
    CyclePlan,
    InspectionEvent,
    RecordedTest,
    age_in_years,
    anniversary_dates,
    earliest_due,
    every_years_at,
    grid_dates,
    inspection_days,
    known_expiry,
    lead_days_for,
    plan_cycle,
    schedule_for,
    theoretical_due_dates,
    window_end,
    window_start,
)

TODAY = date(2026, 10, 7)


def _profile(country: str):
    profile = load_profile(country)
    assert profile is not None and profile.inspection is not None, country
    return profile


def _inspection(country: str) -> InspectionRules:
    rules = _profile(country).inspection
    assert rules is not None, country
    return rules


def _schedule(country: str, vehicle_type: str = "Car", fuel: str | None = None):
    profile = _profile(country)
    schedule = schedule_for(profile, vehicle_type, fuel)
    assert schedule is not None, (country, vehicle_type, fuel)
    return profile, schedule


@pytest.mark.unit
class TestScheduleFor:
    def test_cars_and_motorcycles_have_their_own_schedule_in_france(self):
        profile = _profile("FR")
        car = schedule_for(profile, "Car")
        moto = schedule_for(profile, "Motorcycle")
        assert car is not None and car.steps[0].first_after_years == 4
        assert moto is not None and moto.steps[0].first_after_years == 5

    def test_a_vehicle_type_without_a_schedule_gets_none(self):
        assert schedule_for(_profile("FR"), "Boat") is None
        assert schedule_for(_profile("FR"), None) is None

    def test_portugal_leaves_motorcycles_out(self):
        # Lei n.º 25/2025 revoked the periodic inspection of motorcycles.
        assert schedule_for(_profile("PT"), "Motorcycle") is None

    def test_portugal_trucks_start_two_years_after_registration(self):
        truck = schedule_for(_profile("PT"), "Truck")
        assert truck is not None and truck.steps[0].first_after_years == 2

    def test_the_netherlands_pick_the_grid_by_fuel(self):
        profile = _profile("NL")
        petrol = schedule_for(profile, "Car", "gasoline")
        diesel = schedule_for(profile, "Car", "diesel")
        lpg_secondary = schedule_for(profile, "Car", "gasoline", "propane_lpg")
        assert petrol is not None and petrol.steps[0].first_after_years == 4
        assert diesel is not None and diesel.steps[0].first_after_years == 3
        # A petrol car converted to LPG matches both grids; the stricter one
        # (first inspection earliest) wins, whatever the file order.
        assert lpg_secondary is not None and lpg_secondary.steps[0].first_after_years == 3
        # AutoRef's hybrid and range extender, and a plain EV, stay on petrol (D7).
        for on_petrol in (
            schedule_for(profile, "Car", "hybrid", "electric"),
            schedule_for(profile, "Car", "electric", "gasoline"),
            schedule_for(profile, "Electric", "electric"),
        ):
            assert on_petrol is not None
            assert on_petrol.steps[0].first_after_years == 4
            assert on_petrol.steps[1].every_years == 2
        # Hydrogen and a petrol + CNG car take the gas grid, RDW's "gas of
        # anders (evt. in combinatie met elektriciteit)" row.
        for on_gas in (
            schedule_for(profile, "Car", "hydrogen"),
            schedule_for(profile, "Car", "hydrogen", "electric"),
            schedule_for(profile, "Car", "gasoline", "cng"),
        ):
            assert on_gas is not None
            assert on_gas.steps[0].first_after_years == 3

    def test_a_tie_goes_to_the_schedule_listed_first(self):
        # No shipped profile ties, so two made-up grids with the same first
        # test, tried in both orders.
        two_yearly = InspectionSchedule(
            vehicle_types=["Car"],
            steps=[InspectionStep(first_after_years=4), InspectionStep(every_years=2)],
        )
        yearly = InspectionSchedule(
            vehicle_types=["Car"],
            steps=[InspectionStep(first_after_years=4), InspectionStep(every_years=1)],
        )
        fr = _profile("FR")
        rules = _inspection("FR")
        for first, second in ((two_yearly, yearly), (yearly, two_yearly)):
            profile = fr.model_copy(
                update={"inspection": rules.model_copy(update={"schedules": [first, second]})}
            )
            assert schedule_for(profile, "Car") == first

    def test_a_profile_without_inspection_rules_gets_none(self):
        profile = _profile("FR").model_copy(update={"inspection": None})
        assert schedule_for(profile, "Car") is None


@pytest.mark.unit
class TestAgeAndSteps:
    def test_age_counts_birthdays(self):
        first = date(2020, 1, 15)
        assert age_in_years(first, date(2024, 1, 14)) == 3
        assert age_in_years(first, date(2024, 1, 15)) == 4
        assert age_in_years(first, date(2026, 10, 7)) == 6

    def test_a_leap_day_registration_ages_on_february_28(self):
        # Same clamp as add_interval: no 29th, so the birthday is the 28th.
        first = date(2016, 2, 29)
        assert age_in_years(first, date(2025, 2, 28)) == 9
        assert age_in_years(first, date(2025, 2, 27)) == 8
        assert age_in_years(first, date(2024, 2, 28)) == 7
        assert age_in_years(first, date(2024, 2, 29)) == 8

    def test_luxembourg_steps_by_age(self):
        _profile_, schedule = _schedule("LU")
        assert every_years_at(schedule, 4) == 2
        # 5 on the test day is the second test (done up to 8 weeks early):
        # Luxembourg's law gives every test after the first one year.
        assert every_years_at(schedule, 5) == 1
        assert every_years_at(schedule, 6) == 1
        assert every_years_at(schedule, 12) == 1


@pytest.mark.unit
class TestTheoreticalDueDates:
    def test_a_leap_day_walk_counts_ages_not_dates(self):
        # A made-up limit on a multiple of 4: 2024-02-28 is the car's 8th
        # birthday in the walk even though the date says it's still 7.
        schedule = InspectionSchedule(
            vehicle_types=["Car"],
            steps=[
                InspectionStep(first_after_years=4),
                InspectionStep(every_years=2, until_age_years=8),
                InspectionStep(every_years=1),
            ],
        )
        assert theoretical_due_dates(schedule, date(2016, 2, 29), date(2024, 12, 31)) == [
            date(2020, 2, 29),
            date(2022, 2, 28),
            date(2024, 2, 28),
            date(2025, 2, 28),
        ]

    @pytest.mark.parametrize(
        "country,fuel,first,until,expected",
        [
            ("FR", None, date(2023, 3, 12), TODAY, [date(2027, 3, 12)]),
            (
                "FR",
                None,
                date(2015, 5, 1),
                TODAY,
                [
                    date(2019, 5, 1),
                    date(2021, 5, 1),
                    date(2023, 5, 1),
                    date(2025, 5, 1),
                    date(2027, 5, 1),
                ],
            ),
            (
                "LU",
                None,
                date(2020, 1, 15),
                date(2028, 6, 1),
                [
                    date(2024, 1, 15),
                    date(2026, 1, 15),
                    date(2027, 1, 15),
                    date(2028, 1, 15),
                    date(2029, 1, 15),
                ],
            ),
            (
                "NL",
                "gasoline",
                date(2016, 6, 1),
                date(2026, 6, 1),
                [
                    date(2020, 6, 1),
                    date(2022, 6, 1),
                    date(2024, 6, 1),
                    date(2025, 6, 1),
                    date(2026, 6, 1),
                    date(2027, 6, 1),
                ],
            ),
            (
                "NL",
                "diesel",
                date(2022, 6, 1),
                TODAY,
                [date(2025, 6, 1), date(2026, 6, 1), date(2027, 6, 1)],
            ),
            # L11, L12, D7: CNG and hydrogen take the gas grid, electric
            # stays on petrol, the way RDW registers them.
            (
                "NL",
                "cng",
                date(2020, 5, 1),
                TODAY,
                [
                    date(2023, 5, 1),
                    date(2024, 5, 1),
                    date(2025, 5, 1),
                    date(2026, 5, 1),
                    date(2027, 5, 1),
                ],
            ),
            (
                "NL",
                "hydrogen",
                date(2020, 5, 1),
                TODAY,
                [
                    date(2023, 5, 1),
                    date(2024, 5, 1),
                    date(2025, 5, 1),
                    date(2026, 5, 1),
                    date(2027, 5, 1),
                ],
            ),
            (
                "NL",
                "electric",
                date(2018, 5, 1),
                TODAY,
                [date(2022, 5, 1), date(2024, 5, 1), date(2026, 5, 1), date(2027, 5, 1)],
            ),
            (
                "ES",
                None,
                date(2014, 9, 20),
                date(2026, 10, 7),
                [
                    date(2018, 9, 20),
                    date(2020, 9, 20),
                    date(2022, 9, 20),
                    date(2024, 9, 20),
                    date(2025, 9, 20),
                    date(2026, 9, 20),
                    date(2027, 9, 20),
                ],
            ),
            (
                "PT",
                None,
                date(2016, 5, 1),
                date(2027, 6, 1),
                [
                    date(2020, 5, 1),
                    date(2022, 5, 1),
                    date(2024, 5, 1),
                    date(2025, 5, 1),
                    date(2026, 5, 1),
                    date(2027, 5, 1),
                    date(2028, 5, 1),
                ],
            ),
            # A leap-day registration clamps to the 28th; the walk stops at
            # the first date after `until`.
            ("DE", None, date(2024, 2, 29), date(2027, 1, 1), [date(2027, 2, 28)]),
            (
                "DE",
                None,
                date(2024, 2, 29),
                date(2027, 3, 1),
                [date(2027, 2, 28), date(2029, 2, 28)],
            ),
            # A 29 February car ages in whole years: a chained 28 February
            # due is still its birthday, so the step changes on time.
            (
                "NL",
                "gasoline",
                date(2016, 2, 29),
                date(2026, 3, 1),
                [
                    date(2020, 2, 29),
                    date(2022, 2, 28),
                    date(2024, 2, 28),
                    date(2025, 2, 28),
                    date(2026, 2, 28),
                    date(2027, 2, 28),
                ],
            ),
            (
                "ES",
                None,
                date(2016, 2, 29),
                date(2027, 3, 1),
                [
                    date(2020, 2, 29),
                    date(2022, 2, 28),
                    date(2024, 2, 28),
                    date(2026, 2, 28),
                    date(2027, 2, 28),
                    date(2028, 2, 28),
                ],
            ),
            (
                "LU",
                None,
                date(2016, 2, 29),
                date(2023, 3, 1),
                [date(2020, 2, 29), date(2022, 2, 28), date(2023, 2, 28), date(2024, 2, 28)],
            ),
        ],
    )
    def test_cadence(self, country, fuel, first, until, expected):
        _profile_, schedule = _schedule(country, "Car", fuel)
        assert theoretical_due_dates(schedule, first, until) == expected

    def test_the_last_date_is_always_after_until(self):
        _profile_, schedule = _schedule("BE")
        dates = theoretical_due_dates(schedule, date(1998, 4, 2), TODAY)
        assert dates[-1] > TODAY
        assert all(a < b for a, b in zip(dates, dates[1:], strict=False))


@pytest.mark.unit
class TestWindows:
    def test_window_start_is_calendar_exact(self):
        nl, de, pt = (_inspection(c) for c in ("NL", "DE", "PT"))
        assert window_start(nl, date(2026, 5, 1)) == date(2026, 3, 1)
        assert window_start(nl, date(2026, 4, 30)) == date(2026, 2, 28)
        assert window_start(pt, date(2026, 5, 1)) == date(2026, 2, 1)
        assert window_start(pt, date(2024, 2, 29)) == date(2023, 11, 29)
        assert window_start(de, date(2026, 5, 1)) is None
        # No window means no lead at all, never a zero the import would refuse.
        assert lead_days_for(de, date(2026, 5, 1)) is None

    def test_day_windows_count_days(self):
        es, lu = _inspection("ES"), _inspection("LU")
        assert window_start(es, date(2026, 6, 1)) == date(2026, 5, 2)
        assert window_start(lu, date(2024, 5, 1)) == date(2024, 3, 6)
        assert lead_days_for(es, date(2026, 6, 1)) == 30
        assert lead_days_for(lu, date(2024, 5, 1)) == 56

    def test_window_end_is_the_last_expiry_a_test_can_answer(self):
        es, nl = _inspection("ES"), _inspection("NL")
        assert window_end(es, date(2026, 5, 2)) == date(2026, 6, 1)
        assert window_end(nl, date(2026, 3, 1)) == date(2026, 5, 1)
        assert window_end(_inspection("DE"), date(2026, 3, 1)) is None

    def test_a_month_end_test_answers_the_whole_target_month(self):
        # Two months back from 04-29 and 04-30 both clamp to 02-28, so a test
        # on 02-28 still answers them.
        nl = _inspection("NL")
        assert window_end(nl, date(2026, 2, 28)) == date(2026, 4, 30)
        assert window_end(nl, date(2024, 2, 29)) == date(2024, 4, 30)
        assert window_end(nl, date(2026, 6, 30)) == date(2026, 8, 31)
        # Controls: not a month end, so plain months. 2024-02-28 isn't one in a leap year.
        assert window_end(nl, date(2026, 3, 15)) == date(2026, 5, 15)
        assert window_end(nl, date(2024, 2, 28)) == date(2024, 4, 28)


@pytest.mark.unit
class TestGrid:
    def test_anniversary_dates_count_from_the_registration(self):
        _profile_, schedule = _schedule("PT")
        rules = _inspection("PT")
        assert anniversary_dates(schedule, date(2016, 2, 29), date(2027, 3, 1), rules) == [
            date(2020, 2, 29),
            date(2022, 2, 28),
            date(2024, 2, 29),
            date(2025, 2, 28),
            date(2026, 2, 28),
            date(2027, 2, 28),
            date(2028, 2, 29),
        ]
        # The chained walk loses the 29th after the first common year, which
        # is why Portugal can't use it.
        chained = theoretical_due_dates(schedule, date(2016, 2, 29), date(2027, 3, 1))
        assert chained[2] == date(2024, 2, 28)

    def test_the_grid_walks_to_the_first_window_after_until(self):
        # 2026-05-01's window opened 2026-03-01, so the walk goes one more.
        nl = _inspection("NL")
        _profile_, petrol = _schedule("NL", "Car", "gasoline")
        assert grid_dates(nl, petrol, date(2018, 5, 1), date(2026, 4, 1)) == [
            date(2022, 5, 1),
            date(2024, 5, 1),
            date(2026, 5, 1),
            date(2027, 5, 1),
        ]
        # No window: it stops at the first date after `until`, like the chain.
        de = _inspection("DE")
        _profile_, car = _schedule("DE")
        assert grid_dates(de, car, date(2024, 2, 29), date(2027, 3, 1)) == [
            date(2027, 2, 28),
            date(2029, 2, 28),
        ]
        # Portugal walks anniversaries.
        pt = _inspection("PT")
        _profile_, pt_car = _schedule("PT")
        assert grid_dates(pt, pt_car, date(2016, 2, 29), date(2023, 6, 1)) == [
            date(2020, 2, 29),
            date(2022, 2, 28),
            date(2024, 2, 29),
        ]


@pytest.mark.unit
class TestSeeds:
    def test_known_expiry_reads_x1_within_a_cycle_either_side(self):
        nl = _inspection("NL")
        _profile_, petrol = _schedule("NL", "Car", "gasoline")
        first, x1 = date(2018, 5, 1), date(2026, 4, 10)
        assert known_expiry(nl, petrol, first, date(2026, 3, 5), x1) == date(2026, 4, 10)
        assert known_expiry(nl, petrol, first, date(2027, 4, 9), x1) == date(2026, 4, 10)
        # A full cycle after it: the owner is assumed to have passed it.
        assert known_expiry(nl, petrol, first, date(2027, 4, 10), x1) is None
        # The cycle is the X.1's own: two years at 6, so a late test at 7,
        # 13 months on, still answers it.
        assert known_expiry(nl, petrol, first, date(2025, 9, 1), date(2024, 8, 1)) == date(
            2024, 8, 1
        )
        # A later X.1 says nothing about this test.
        assert known_expiry(nl, petrol, first, date(2026, 3, 5), date(2027, 9, 1)) is None
        # The test's own result: earliest_due is 2027-06-01 too.
        es = _inspection("ES")
        _profile_, es_car = _schedule("ES")
        assert (
            known_expiry(es, es_car, date(2016, 6, 1), date(2026, 5, 15), date(2027, 6, 1)) is None
        )

    def test_known_expiry_is_the_dutch_first_apk_date(self):
        nl = _inspection("NL")
        _profile_, petrol = _schedule("NL", "Car", "gasoline")
        assert known_expiry(nl, petrol, date(2018, 5, 1), date(2022, 3, 15), None) == date(
            2022, 5, 1
        )
        # On G1 it runs from that day (15(1)), the same date: known too.
        assert known_expiry(nl, petrol, date(2018, 5, 1), date(2022, 5, 1), None) == date(
            2022, 5, 1
        )
        assert known_expiry(nl, petrol, date(2018, 5, 1), date(2022, 5, 2), None) is None
        # D8a: Spain's first ITV has no earlier one to carry over to.
        es = _inspection("ES")
        _profile_, es_car = _schedule("ES")
        assert known_expiry(es, es_car, date(2016, 6, 1), date(2020, 5, 15), None) is None

    def test_earliest_due_counts_from_the_test_unless_a_birthday_cuts_it(self):
        es = _inspection("ES")
        _profile_, es_car = _schedule("ES")
        # The 10th birthday 2026-06-01 is inside (2026-05-15, 2026-06-14].
        assert earliest_due(es, es_car, date(2016, 6, 1), date(2026, 5, 15)) == (
            date(2027, 6, 1),
            12,
        )
        # Its window ends 2026-05-31, a day short of the birthday.
        assert earliest_due(es, es_car, date(2016, 6, 1), date(2026, 5, 1)) == (
            date(2028, 5, 1),
            24,
        )
        nl = _inspection("NL")
        _profile_, petrol = _schedule("NL", "Car", "gasoline")
        assert earliest_due(nl, petrol, date(2018, 5, 1), date(2026, 3, 5)) == (
            date(2027, 3, 5),
            12,
        )


def _p(day: date) -> InspectionEvent:
    """A passed day."""
    return InspectionEvent(day)


def _f(day: date) -> InspectionEvent:
    """A failed day."""
    return InspectionEvent(day, failed=True)


def _history_plan(
    country: str,
    first: date,
    *events: InspectionEvent,
    fuel: str | None = None,
    deadline: date | None = None,
) -> CyclePlan:
    profile, schedule = _schedule(country, "Car", fuel)
    return plan_cycle(profile, schedule, first, TODAY, history=list(events), deadline=deadline)


def _assert_plan(
    plan: CyclePlan,
    *,
    anchor: date,
    due: date,
    months: int | None,
    offset: int,
    retest: bool,
    lead: int | None,
    days: int | None = None,
) -> None:
    """Everything a history plan says, failed newest day or not."""
    assert plan.due_date == due
    assert plan.interval_months == months
    assert plan.interval_days == days
    assert plan.due_offset_days == offset
    assert plan.retest is retest
    assert plan.lead_days == lead
    assert plan.anchor_date == anchor
    assert plan.anchor_kind == "service"
    assert plan.first_cycle is False


@pytest.mark.unit
class TestPlanCycle:
    def test_a_leap_day_registration_goes_yearly_on_time(self):
        profile, schedule = _schedule("NL", "Car", "gasoline")
        plan = plan_cycle(profile, schedule, date(2016, 2, 29), date(2024, 6, 1))
        assert plan.anchor_date == date(2024, 2, 28)
        assert plan.due_date == date(2025, 2, 28)
        assert plan.interval_months == 12
        before = plan_cycle(profile, schedule, date(2016, 2, 29), date(2023, 6, 1))
        assert before.anchor_date == date(2022, 2, 28)
        assert before.due_date == date(2024, 2, 28)
        assert before.interval_months == 24

    def test_france_first_cycle_counts_from_the_registration(self):
        profile, schedule = _schedule("FR")
        plan = plan_cycle(profile, schedule, date(2023, 3, 12), TODAY)
        assert plan.anchor_date == date(2023, 3, 12)
        assert plan.anchor_kind == "baseline"
        assert plan.interval_months == 48
        assert plan.due_date == date(2027, 3, 12)
        assert plan.first_cycle is True
        assert plan.retest is False
        # Six calendar months: the window opens 2026-09-12.
        assert plan.lead_days == 181

    def test_france_later_cycle_counts_from_the_last_theoretical_due_date(self):
        profile, schedule = _schedule("FR")
        plan = plan_cycle(profile, schedule, date(2015, 5, 1), TODAY)
        assert plan.anchor_date == date(2025, 5, 1)
        assert plan.anchor_kind == "baseline"
        assert plan.interval_months == 24
        assert plan.due_date == date(2027, 5, 1)
        assert plan.first_cycle is False

    def test_portugal_the_baseline_lands_on_the_29th(self):
        # R1-H3: the anniversary grid keeps the 29th in leap years, so the
        # plan counts a day on from the 28 February anchor.
        profile, schedule = _schedule("PT")
        plan = plan_cycle(profile, schedule, date(2016, 2, 29), date(2023, 6, 1))
        assert plan.due_date == date(2024, 2, 29)
        assert plan.anchor_date == date(2022, 2, 28)
        assert plan.interval_months == 24
        assert plan.due_offset_days == 1
        assert plan.anchor_kind == "baseline"
        later = plan_cycle(profile, schedule, date(2016, 2, 29), date(2027, 6, 1))
        assert later.due_date == date(2028, 2, 29)
        assert later.anchor_date == date(2027, 2, 28)
        assert later.interval_months == 12
        assert later.due_offset_days == 1
        assert later.anchor_kind == "baseline"

    def test_a_recorded_inspection_starts_the_next_cycle_from_the_test_date(self):
        plan = _history_plan("FR", date(2015, 5, 1), _p(date(2026, 2, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 2, 10),
            due=date(2028, 2, 10),
            months=24,
            offset=0,
            retest=False,
            lead=184,
        )

    def test_the_lead_counts_back_from_the_due_date(self):
        # Six months before 2028-05-10 holds 29 February: 182 days. Counted
        # back from the test day it'd be 181, from today 183.
        plan = _history_plan("FR", date(2015, 5, 1), _p(date(2026, 5, 10)))
        assert plan.due_date == date(2028, 5, 10)
        assert plan.lead_days == 182

    def test_an_earlier_x1_deadline_holds_the_reminder_to_it(self):
        """X.1 is the deadline for the NEXT test. Earlier than the theoretical
        2027-05-01 (and here already past), the reminder is due on it: overdue,
        never covered for another cycle."""
        profile, schedule = _schedule("FR")
        plan = plan_cycle(profile, schedule, date(2015, 5, 1), TODAY, deadline=date(2026, 2, 10))
        assert plan.due_date == date(2026, 2, 10)
        assert plan.anchor_kind == "baseline"
        assert plan.anchor_date == date(2024, 2, 10)
        assert plan.interval_months == 24
        assert plan.first_cycle is False
        # The window opens six months before the held date, not the grid's 2027-05-01.
        assert plan.lead_days == 184

    def test_a_later_x1_deadline_changes_nothing(self):
        profile, schedule = _schedule("FR")
        plain = plan_cycle(profile, schedule, date(2015, 5, 1), TODAY)
        later = plan_cycle(profile, schedule, date(2015, 5, 1), TODAY, deadline=date(2028, 1, 1))
        assert later == plain

    @pytest.mark.parametrize(
        ("first_registration", "deadline"),
        [
            # A carte grise reissued in 2020 still prints its 2021 X.1 after
            # the 2021, 2023 and 2025 tests (Fable F-1).
            (date(2015, 5, 1), date(2021, 5, 1)),
            # On the anchor itself: the cycle the owner is assumed to have passed.
            (date(2015, 5, 1), date(2025, 5, 1)),
            # A misread year on a new car: before it was even registered.
            (date(2024, 6, 10), date(2017, 1, 1)),
        ],
    )
    def test_an_x1_deadline_older_than_the_current_cycle_changes_nothing(
        self, first_registration: date, deadline: date
    ):
        """Red on 3.10.0-rc1, which made the reminder due on any earlier
        deadline: five years overdue, notified daily."""
        profile, schedule = _schedule("FR")
        plain = plan_cycle(profile, schedule, first_registration, TODAY)
        stale = plan_cycle(profile, schedule, first_registration, TODAY, deadline=deadline)
        assert stale == plain

    def test_a_recorded_inspection_outranks_the_x1_deadline(self):
        """A test on record is better evidence than a printed sticker, which
        may predate it."""
        plan = _history_plan(
            "FR", date(2015, 5, 1), _p(date(2026, 1, 20)), deadline=date(2026, 2, 10)
        )
        assert plan.anchor_kind == "service"
        assert plan.due_date == date(2028, 1, 20)

    def test_an_x1_deadline_on_a_leap_day_is_never_overshot(self):
        """Counted back two years, 29 February lands on the 28th, and two years
        on from there is the 28th again: a day early, never a day late."""
        profile, schedule = _schedule("FR")
        plan = plan_cycle(
            profile, schedule, date(2015, 5, 1), date(2027, 6, 1), deadline=date(2028, 2, 29)
        )
        assert plan.anchor_date == date(2026, 2, 28)
        assert plan.due_date == date(2028, 2, 28)

    def test_an_offset_counts_the_interval_in_days_too(self):
        # A 28-day re-test from 2026-01-20 lands on its due date exactly.
        plan = CyclePlan(
            anchor_date=date(2026, 1, 20),
            anchor_kind="service",
            interval_months=None,
            due_date=date(2026, 2, 17),
            first_cycle=False,
            retest=True,
            lead_days=None,
            interval_days=28,
        )
        assert plan.due_offset_days == 0
        assert plan.offset_from(date(2026, 1, 10)) == 10

    def test_luxembourg_goes_yearly_from_age_six(self):
        profile, schedule = _schedule("LU")
        plan = plan_cycle(profile, schedule, date(2020, 1, 15), TODAY)
        assert plan.anchor_date == date(2026, 1, 15)
        assert plan.interval_months == 12
        assert plan.due_date == date(2027, 1, 15)
        assert plan.lead_days == 56

    def test_netherlands_diesel_is_overdue_when_the_theoretical_date_passed_this_year(self):
        profile, schedule = _schedule("NL", "Car", "diesel")
        plan = plan_cycle(profile, schedule, date(2022, 6, 1), date(2026, 7, 1))
        # Dues 2025-06-01 and 2026-06-01 are past: the reminder counts from
        # 2026-06-01 and is due 2027-06-01; what the owner did about the one
        # that just passed is theirs to record.
        assert plan.anchor_date == date(2026, 6, 1)
        assert plan.due_date == date(2027, 6, 1)
        assert plan.interval_months == 12
        # Two calendar months: the window opens 2027-04-01.
        assert plan.lead_days == 61

    def test_spain_yearly_after_ten(self):
        profile, schedule = _schedule("ES")
        plan = plan_cycle(profile, schedule, date(2014, 9, 20), TODAY)
        assert plan.anchor_date == date(2026, 9, 20)
        assert plan.due_date == date(2027, 9, 20)
        assert plan.interval_months == 12
        assert plan.lead_days == 30

    def test_french_motorcycle_five_then_three(self):
        profile, schedule = _schedule("FR", "Motorcycle")
        plan = plan_cycle(profile, schedule, date(2020, 6, 1), TODAY)
        assert plan.anchor_date == date(2025, 6, 1)
        assert plan.due_date == date(2028, 6, 1)
        assert plan.interval_months == 36
        # The lead counts back from each due date: 183 days with 29 February
        # 2028 inside the window, 182 without.
        assert plan.lead_days == 183
        early = plan_cycle(profile, schedule, date(2024, 6, 1), TODAY)
        assert early.anchor_date == date(2024, 6, 1)
        assert early.due_date == date(2029, 6, 1)
        assert early.interval_months == 60
        assert early.first_cycle is True
        assert early.lead_days == 182

    @pytest.mark.parametrize("fuel", ["gasoline", "diesel"])
    def test_netherlands_a_car_past_thirty_is_two_yearly_on_schedule(self, fuel):
        profile, schedule = _schedule("NL", "Car", fuel)
        plan = plan_cycle(profile, schedule, date(1994, 6, 1), TODAY)
        assert plan.anchor_date == date(2026, 6, 1)
        assert plan.due_date == date(2028, 6, 1)
        assert plan.interval_months == 24

    def test_germany_three_then_two(self):
        profile, schedule = _schedule("DE")
        plan = plan_cycle(profile, schedule, date(2024, 2, 29), TODAY)
        assert plan.due_date == date(2027, 2, 28)
        assert plan.interval_months == 36
        retest = plan_cycle(
            profile,
            schedule,
            date(2018, 1, 1),
            TODAY,
            history=[_f(date(2026, 9, 1))],
        )
        _assert_plan(
            retest,
            anchor=date(2026, 9, 1),
            due=date(2026, 10, 1),
            months=1,
            offset=0,
            retest=True,
            lead=None,
        )


#: The Dutch petrol car most of the fold's rows use: G1 2022-05-01, then
#: 2024-05-01, 2026-05-01 and yearly from there.
NL_CAR = date(2018, 5, 1)


@pytest.mark.unit
class TestTheFold:
    """Passed days, oldest first. With no known prior expiry a pass counts from
    itself; from then on an early test carries over to the expiry it answered."""

    def test_netherlands_an_early_test_before_eight_is_yearly(self):
        # The #339 example: due 2026-05-01, done a month early at 7. Nothing
        # on record says that was the expiry, so it counts from the test.
        plan = _history_plan("NL", NL_CAR, _p(date(2026, 4, 1)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2026, 4, 1),
            due=date(2027, 4, 1),
            months=12,
            offset=0,
            retest=False,
            lead=59,
        )

    def test_a_first_logged_test_without_a_known_expiry_never_comes_late(self):
        # F-2: seeding from the grid gave 2027-05-01, 52 days late when the
        # real expiry was 2026-03-10.
        plan = _history_plan("NL", NL_CAR, _p(date(2026, 3, 5)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2026, 3, 5),
            due=date(2027, 3, 5),
            months=12,
            offset=0,
            retest=False,
            lead=59,
        )

    def test_netherlands_the_window_opens_two_calendar_months_before(self):
        # The X.1 makes 2024-05-01 the known expiry, so 2026-05-01 is known too.
        # With nothing known 2026-03-01 counts from itself (R1-H1): 2027-03-01.
        inside = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 5, 1)),
            _p(date(2026, 3, 1)),
            fuel="gasoline",
            deadline=date(2024, 5, 1),
        )
        # The lead counts back from the due date: 2027-05-01's window opens
        # 2027-03-01. From the test day plus 12 months it'd be 59.
        _assert_plan(
            inside,
            anchor=date(2026, 3, 1),
            due=date(2027, 5, 1),
            months=12,
            offset=61,
            retest=False,
            lead=61,
        )
        before = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 5, 1)),
            _p(date(2026, 2, 28)),
            fuel="gasoline",
            deadline=date(2024, 5, 1),
        )
        _assert_plan(
            before,
            anchor=date(2026, 2, 28),
            due=date(2027, 2, 28),
            months=12,
            offset=0,
            retest=False,
            lead=62,
        )

    def test_netherlands_two_years_stop_at_seven_on_the_test_date(self):
        plan = _history_plan("NL", NL_CAR, _p(date(2026, 2, 15)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2026, 2, 15),
            due=date(2027, 2, 15),
            months=12,
            offset=0,
            retest=False,
            lead=62,
        )

    def test_a_late_test_counts_its_own_age(self):
        plan = _history_plan("NL", NL_CAR, _p(date(2024, 6, 15)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2024, 6, 15),
            due=date(2026, 6, 15),
            months=24,
            offset=0,
            retest=False,
            lead=61,
        )

    def test_a_first_logged_late_pass_counts_from_itself(self):
        plan = _history_plan("NL", NL_CAR, _p(date(2026, 6, 10)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2026, 6, 10),
            due=date(2027, 6, 10),
            months=12,
            offset=0,
            retest=False,
            lead=61,
        )

    def test_netherlands_a_chain_carries_over_from_the_last_expiry(self):
        # The X.1 says 2024-05-01, so the 2024 test was late and set 2026-06-15;
        # 2026-05-20 is inside its window.
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 6, 15)),
            _p(date(2026, 5, 20)),
            fuel="gasoline",
            deadline=date(2024, 5, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 5, 20),
            due=date(2027, 6, 15),
            months=12,
            offset=26,
            retest=False,
            lead=61,
        )
        # Without it 2026-06-15 is only the earliest the 2024 test gave (a
        # carry-over from up to 2024-08-15 gives later), so 2026-05-20 may be
        # before its window and counts from itself (R1-H1).
        unknown = _history_plan(
            "NL", NL_CAR, _p(date(2024, 6, 15)), _p(date(2026, 5, 20)), fuel="gasoline"
        )
        _assert_plan(
            unknown,
            anchor=date(2026, 5, 20),
            due=date(2027, 5, 20),
            months=12,
            offset=0,
            retest=False,
            lead=61,
        )

    def test_netherlands_an_on_time_chain_stays_on_the_grid(self):
        # On time is only known with the X.1: alone, 2024-05-01 could have
        # carried over to later, and 2026-04-01 gives 2027-04-01 (R1-H1).
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 5, 1)),
            _p(date(2026, 4, 1)),
            fuel="gasoline",
            deadline=date(2024, 5, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 4, 1),
            due=date(2027, 5, 1),
            months=12,
            offset=30,
            retest=False,
            lead=61,
        )

    def test_netherlands_an_early_first_apk_carries_over_to_the_first_date(self):
        # L1 15(2): G1 2022-05-01's window opens 2022-03-01.
        inside = _history_plan("NL", NL_CAR, _p(date(2022, 3, 15)), fuel="gasoline")
        _assert_plan(
            inside,
            anchor=date(2022, 3, 15),
            due=date(2024, 5, 1),
            months=24,
            offset=47,
            retest=False,
            lead=61,
        )
        before = _history_plan("NL", NL_CAR, _p(date(2022, 2, 28)), fuel="gasoline")
        _assert_plan(
            before,
            anchor=date(2022, 2, 28),
            due=date(2024, 2, 28),
            months=24,
            offset=0,
            retest=False,
            lead=62,
        )

    @pytest.mark.parametrize(
        ("first_itv", "second", "due"),
        [
            # On G1 2020-06-01: two years to 2022-06-01, and 2022-05-18 carries over.
            (date(2020, 6, 1), date(2022, 5, 18), date(2024, 6, 1)),
            # A week early it counts from itself (D8a), to 2022-05-25.
            (date(2020, 5, 25), date(2022, 5, 11), date(2024, 5, 25)),
        ],
    )
    def test_spain_a_first_itv_by_its_date_is_a_known_start(self, first_itv, second, due):
        # Follow-up b1. By G1 there's no full-term certificate to answer, so
        # the test counts from its own day whatever went unlogged before it.
        # Read as an estimate, the second would count from itself.
        plan = _history_plan("ES", date(2016, 6, 1), _p(first_itv), _p(second))
        _assert_plan(
            plan,
            anchor=second,
            due=due,
            months=24,
            offset=14,
            retest=False,
            lead=30,
        )

    def test_netherlands_a_pass_before_every_window_is_a_known_start(self):
        # Follow-up b2. Mid-life start: 2024-04-01 gives at least 2026-04-01.
        # 2026-01-01 is before even that window (2026-02-01), so it counts
        # from itself in every world: 2027-01-01, known. 2026-12-01 then
        # carries over to 2028-01-01.
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 4, 1)),
            _p(date(2026, 1, 1)),
            _p(date(2026, 12, 1)),
            fuel="gasoline",
        )
        _assert_plan(
            plan,
            anchor=date(2026, 12, 1),
            due=date(2028, 1, 1),
            months=12,
            offset=31,
            retest=False,
            lead=61,
        )

    def test_netherlands_a_late_first_apk_starts_a_known_chain_before_the_window(self):
        # Follow-up b2. The late first APK (2022-06-15) gives at least
        # 2024-06-15, and 2024-04-01 is before that window: 2026-04-01, known.
        # 2026-02-15 sits in its window and carries over to 2027-04-01.
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2022, 6, 15)),
            _p(date(2024, 4, 1)),
            _p(date(2026, 2, 15)),
            fuel="gasoline",
        )
        _assert_plan(
            plan,
            anchor=date(2026, 2, 15),
            due=date(2027, 4, 1),
            months=12,
            offset=45,
            retest=False,
            lead=59,
        )

    def test_spain_a_pass_before_every_window_counts_at_its_own_age(self):
        # Follow-up b2. 2024-07-01 gives at least 2026-07-01, so 2026-05-15 is
        # before every window: two years at 9, 2028-05-15. As an estimate the
        # 10th birthday in its own window would cut it to 2027-06-01, but no
        # expiry it could answer reaches that far.
        plan = _history_plan("ES", date(2016, 6, 1), _p(date(2024, 7, 1)), _p(date(2026, 5, 15)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 15),
            due=date(2028, 5, 15),
            months=24,
            offset=0,
            retest=False,
            lead=30,
        )

    def test_luxembourg_a_pass_before_the_estimates_window_stays_an_estimate(self):
        # b2 skips Luxembourg: a voluntary test there keeps the certificate it
        # renewed (L6), and the one 2025-03-01 renewed may outlast 2026-03-15.
        # Read as known, 2026-02-01 would carry over to 2027-03-15, which can
        # be late; it counts from itself instead.
        plan = _history_plan(
            "LU",
            date(2018, 5, 1),
            _p(date(2025, 3, 1)),
            _p(date(2025, 3, 15)),
            _p(date(2026, 2, 1)),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 2, 1),
            due=date(2027, 2, 1),
            months=12,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_netherlands_a_pass_inside_the_estimates_window_stays_an_estimate(self):
        # Control for b2. 2026-03-01 is inside 2026-04-01's window, where the
        # real expiry may be later: it counts from itself and stays unknown,
        # so 2027-02-01 counts from itself too (2028-02-01, not 2028-03-01).
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 4, 1)),
            _p(date(2026, 3, 1)),
            _p(date(2027, 2, 1)),
            fuel="gasoline",
        )
        _assert_plan(
            plan,
            anchor=date(2027, 2, 1),
            due=date(2028, 2, 1),
            months=12,
            offset=0,
            retest=False,
            lead=62,
        )

    def test_netherlands_a_first_apk_on_its_date_is_a_known_start(self):
        # L1 15(1): on G1 it runs from that day, the same date a carry-over to
        # G1 gives, so the chain is known from it. 2024-04-01 carries over to
        # 2026-05-01, and 2026-03-15 sits in that window.
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2022, 5, 1)),
            _p(date(2024, 4, 1)),
            _p(date(2026, 3, 15)),
            fuel="gasoline",
        )
        _assert_plan(
            plan,
            anchor=date(2026, 3, 15),
            due=date(2027, 5, 1),
            months=12,
            offset=47,
            retest=False,
            lead=61,
        )

    def test_netherlands_the_first_apk_carry_over_holds_through_the_chain(self):
        # 2022-03-15 carried over to 2024-05-01, and 2024-03-20 sits in that
        # window. Without the first carry-over it'd read as late: 2026-03-20.
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2022, 3, 15)), _p(date(2024, 3, 20)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2024, 3, 20),
            due=date(2026, 5, 1),
            months=24,
            offset=42,
            retest=False,
            lead=61,
        )

    def test_netherlands_an_early_test_can_end_before_the_expiry_it_had(self):
        # No early_test_keeps_expiry here: 2022-04-01 carried over to
        # 2024-05-01, and a re-do 19 days later ends 11 days before that.
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2022, 4, 1)), _p(date(2022, 4, 20)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2022, 4, 20),
            due=date(2024, 4, 20),
            months=24,
            offset=0,
            retest=False,
            lead=60,
        )

    def test_netherlands_reads_the_age_on_the_test_day_when_it_carries_over(self):
        # L2 16(3) counts 30 on the day of issue: still 29 on 2026-05-01, so
        # yearly from the 2026-06-01 expiry, not two years.
        # The X.1 makes 2025-06-01 on time, so 2026-06-01 is known.
        plan = _history_plan(
            "NL",
            date(1996, 6, 1),
            _p(date(2025, 6, 1)),
            _p(date(2026, 5, 1)),
            fuel="gasoline",
            deadline=date(2025, 6, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 5, 1),
            due=date(2027, 6, 1),
            months=12,
            offset=31,
            retest=False,
            lead=61,
        )

    @pytest.mark.parametrize("fuel", ["gasoline", "diesel"])
    def test_netherlands_two_years_again_from_thirty(self, fuel):
        day_before = _history_plan("NL", date(1996, 6, 1), _p(date(2026, 5, 31)), fuel=fuel)
        _assert_plan(
            day_before,
            anchor=date(2026, 5, 31),
            due=date(2027, 5, 31),
            months=12,
            offset=0,
            retest=False,
            lead=61,
        )
        birthday = _history_plan("NL", date(1996, 6, 1), _p(date(2026, 6, 1)), fuel=fuel)
        _assert_plan(
            birthday,
            anchor=date(2026, 6, 1),
            due=date(2028, 6, 1),
            months=24,
            offset=0,
            retest=False,
            lead=61,
        )

    def test_an_x1_date_is_the_old_due_date_for_the_first_logged_test(self):
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2026, 3, 5)), fuel="gasoline", deadline=date(2026, 4, 10)
        )
        _assert_plan(
            plan,
            anchor=date(2026, 3, 5),
            due=date(2027, 4, 10),
            months=12,
            offset=36,
            retest=False,
            lead=59,
        )

    def test_spain_an_x1_on_the_tests_own_result_is_not_a_prior_expiry(self):
        # Read as a prior expiry it would give 2028-05-15, a year late.
        plan = _history_plan(
            "ES", date(2016, 6, 1), _p(date(2026, 5, 15)), deadline=date(2027, 6, 1)
        )
        _assert_plan(
            plan,
            anchor=date(2026, 5, 15),
            due=date(2027, 6, 1),
            months=12,
            offset=17,
            retest=False,
            lead=30,
        )

    def test_luxembourg_an_x1_on_the_first_date_is_nothing_to_carry_over_to(self):
        # D8a: a new car's X.1 is just G1, not a full-term certificate. Read
        # as one it'd carry over to 2024-05-01, offset 42.
        plan = _history_plan(
            "LU", date(2018, 5, 1), _p(date(2022, 3, 20)), deadline=date(2022, 5, 1)
        )
        _assert_plan(
            plan,
            anchor=date(2022, 3, 20),
            due=date(2024, 3, 20),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_spain_an_x1_on_the_first_date_is_nothing_to_carry_over_to(self):
        # D8a, same as LU. Read as a prior ITV it'd be 2022-06-01, offset 17.
        plan = _history_plan(
            "ES", date(2016, 6, 1), _p(date(2020, 5, 15)), deadline=date(2020, 6, 1)
        )
        _assert_plan(
            plan,
            anchor=date(2020, 5, 15),
            due=date(2022, 5, 15),
            months=24,
            offset=0,
            retest=False,
            lead=30,
        )

    def test_luxembourg_an_x1_on_the_first_date_does_not_carry_the_next_test(self):
        # The 2021 test only covers to G1 and the X.1 adds nothing, so the
        # 2022 one is a first test. With the X.1 known it'd be 2024-05-01.
        plan = _history_plan(
            "LU",
            date(2018, 5, 1),
            _p(date(2021, 6, 1)),
            _p(date(2022, 4, 1)),
            deadline=date(2022, 5, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2022, 4, 1),
            due=date(2024, 4, 1),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_netherlands_an_x1_on_or_before_the_first_date_still_carries_over(self):
        # L1 15(2) carries the first APK over, so NL keeps reading the X.1.
        on_g1 = _history_plan(
            "NL", NL_CAR, _p(date(2022, 3, 15)), fuel="gasoline", deadline=date(2022, 5, 1)
        )
        _assert_plan(
            on_g1,
            anchor=date(2022, 3, 15),
            due=date(2024, 5, 1),
            months=24,
            offset=47,
            retest=False,
            lead=61,
        )
        # An X.1 before G1 is believed over the grid too.
        before = _history_plan(
            "NL", NL_CAR, _p(date(2022, 3, 15)), fuel="gasoline", deadline=date(2022, 4, 10)
        )
        _assert_plan(
            before,
            anchor=date(2022, 3, 15),
            due=date(2024, 4, 10),
            months=24,
            offset=26,
            retest=False,
            lead=60,
        )

    def test_luxembourg_a_later_x1_is_still_the_expiry_the_test_answers(self):
        # X.1 on G2 is a real certificate's expiry, so 2024-04-01 carries over.
        # Without it the test counts from itself: 2025-04-01.
        plan = _history_plan(
            "LU", date(2018, 5, 1), _p(date(2024, 4, 1)), deadline=date(2024, 5, 1)
        )
        _assert_plan(
            plan,
            anchor=date(2024, 4, 1),
            due=date(2025, 5, 1),
            months=12,
            offset=30,
            retest=False,
            lead=56,
        )

    def test_spain_an_early_ten_year_itv_goes_yearly(self):
        # D1: the 10th birthday 2026-06-01 is the expiry these tests answer,
        # and the age is read there.
        first = date(2016, 6, 1)
        alone = _history_plan("ES", first, _p(date(2026, 5, 15)))
        _assert_plan(
            alone,
            anchor=date(2026, 5, 15),
            due=date(2027, 6, 1),
            months=12,
            offset=17,
            retest=False,
            lead=30,
        )
        # The first day of the 30: window_end reaches the birthday exactly.
        edge = _history_plan("ES", first, _p(date(2026, 5, 2)))
        _assert_plan(
            edge,
            anchor=date(2026, 5, 2),
            due=date(2027, 6, 1),
            months=12,
            offset=30,
            retest=False,
            lead=30,
        )
        chained = _history_plan("ES", first, _p(date(2024, 6, 1)), _p(date(2026, 5, 15)))
        _assert_plan(
            chained,
            anchor=date(2026, 5, 15),
            due=date(2027, 6, 1),
            months=12,
            offset=17,
            retest=False,
            lead=30,
        )

    def test_spain_the_day_before_the_window_counts_from_the_test(self):
        plan = _history_plan("ES", date(2016, 6, 1), _p(date(2026, 5, 1)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 1),
            due=date(2028, 5, 1),
            months=24,
            offset=0,
            retest=False,
            lead=30,
        )

    def test_spain_a_test_at_nine_stays_two_yearly(self):
        # Months before the 30 days ahead of the 10th birthday: biennial.
        plan = _history_plan("ES", date(2016, 6, 1), _p(date(2025, 8, 10)))
        _assert_plan(
            plan,
            anchor=date(2025, 8, 10),
            due=date(2027, 8, 10),
            months=24,
            offset=0,
            retest=False,
            lead=30,
        )

    def test_spain_an_early_eight_year_itv_carries_over(self):
        # The X.1 makes 2022-06-01 on time. Alone it's an estimate, and
        # 2024-05-20 counts from itself: 2026-05-20 (R1-H1).
        plan = _history_plan(
            "ES",
            date(2016, 6, 1),
            _p(date(2022, 6, 1)),
            _p(date(2024, 5, 20)),
            deadline=date(2022, 6, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2024, 5, 20),
            due=date(2026, 6, 1),
            months=24,
            offset=12,
            retest=False,
            lead=30,
        )

    def test_spain_an_early_itv_without_a_known_expiry_counts_from_itself(self):
        # The 8th birthday is in its window, but the cadence doesn't drop there.
        plan = _history_plan("ES", date(2016, 6, 1), _p(date(2024, 5, 20)))
        _assert_plan(
            plan,
            anchor=date(2024, 5, 20),
            due=date(2026, 5, 20),
            months=24,
            offset=0,
            retest=False,
            lead=30,
        )

    def test_spain_an_estimated_expiry_never_becomes_known(self):
        # R1-H1. Nothing known, so the 2024 pass gives at least 2026-05-15, but a
        # carry-over from 2024-06-01 would give 2026-06-01. The 2026 test can be in
        # that window, and the 10th birthday there makes it yearly. Read as known,
        # 2026-05-15 carried over to 2028-05-15: a year late.
        plan = _history_plan("ES", date(2016, 6, 1), _p(date(2024, 5, 15)), _p(date(2026, 5, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 10),
            due=date(2027, 6, 1),
            months=12,
            offset=22,
            retest=False,
            lead=30,
        )

    def test_netherlands_an_estimated_expiry_opens_no_carry_over_window(self):
        # R1-H1. 2024-04-01 gives at least 2026-04-01, up to 2026-06-01. Read as
        # known, 2026-02-15 sits in 2026-04-01's window and carries over to
        # 2027-04-01. Its real expiry may be later, where 2026-02-15 is early.
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2024, 4, 1)), _p(date(2026, 2, 15)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2026, 2, 15),
            due=date(2027, 2, 15),
            months=12,
            offset=0,
            retest=False,
            lead=62,
        )
        # The 2022-05-01 APK logged too: on its date it makes the chain known,
        # 2024-04-01 carries over to 2026-05-01, and 2026-02-15 is before that
        # window, so it's the same date.
        logged = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2022, 5, 1)),
            _p(date(2024, 4, 1)),
            _p(date(2026, 2, 15)),
            fuel="gasoline",
        )
        _assert_plan(
            logged,
            anchor=date(2026, 2, 15),
            due=date(2027, 2, 15),
            months=12,
            offset=0,
            retest=False,
            lead=62,
        )

    def test_spain_an_early_first_itv_counts_from_itself(self):
        # D8a. Carried over like the Dutch first APK (D8b) it'd be 2022-06-01.
        plan = _history_plan("ES", date(2016, 6, 1), _p(date(2020, 5, 15)))
        _assert_plan(
            plan,
            anchor=date(2020, 5, 15),
            due=date(2022, 5, 15),
            months=24,
            offset=0,
            retest=False,
            lead=30,
        )

    def test_luxembourg_an_early_second_test_is_yearly(self):
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2024, 3, 15)))
        _assert_plan(
            plan,
            anchor=date(2024, 3, 15),
            due=date(2025, 3, 15),
            months=12,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_the_window_is_eight_weeks(self):
        first = date(2018, 5, 1)
        inside = _history_plan("LU", first, _p(date(2022, 5, 1)), _p(date(2024, 3, 6)))
        _assert_plan(
            inside,
            anchor=date(2024, 3, 6),
            due=date(2025, 5, 1),
            months=12,
            offset=56,
            retest=False,
            lead=56,
        )
        before = _history_plan("LU", first, _p(date(2022, 5, 1)), _p(date(2024, 3, 5)))
        _assert_plan(
            before,
            anchor=date(2024, 3, 5),
            due=date(2025, 3, 5),
            months=12,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_an_early_first_test_counts_from_itself(self):
        # D8a. Carried over (D8b) it'd be 2024-05-01.
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 3, 20)))
        _assert_plan(
            plan,
            anchor=date(2022, 3, 20),
            due=date(2024, 3, 20),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_the_first_test_gets_two_years(self):
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 5, 1)))
        _assert_plan(
            plan,
            anchor=date(2022, 5, 1),
            due=date(2024, 5, 1),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_test_before_the_first_window_covers_only_to_it(self):
        # G1 is 2022-05-01 and its window opens 2022-03-06. Anything earlier
        # only holds up to G1 (L6, L7).
        # The months are the cycle after G1 (F-2): the offset carries the date.
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2021, 6, 1)))
        _assert_plan(
            plan,
            anchor=date(2021, 6, 1),
            due=date(2022, 5, 1),
            months=24,
            offset=-396,
            retest=False,
            lead=56,
        )
        # The window's first day is in it, so that's an early first test (D8a).
        opening = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 3, 6)))
        _assert_plan(
            opening,
            anchor=date(2022, 3, 6),
            due=date(2024, 3, 6),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_test_before_the_window_does_not_carry_the_next_one(self):
        # D8a: the first test counts from itself even with G1 on record.
        # Carried over to G1 (D8b) it'd be 2024-05-01, offset 30.
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2021, 6, 1)), _p(date(2022, 4, 1)))
        _assert_plan(
            plan,
            anchor=date(2022, 4, 1),
            due=date(2024, 4, 1),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_late_first_test_expires_at_six_years(self):
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 8, 1)))
        _assert_plan(
            plan,
            anchor=date(2022, 8, 1),
            due=date(2024, 5, 1),
            months=24,
            offset=-92,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_late_first_test_gets_at_least_a_year(self):
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2023, 6, 1)))
        _assert_plan(
            plan,
            anchor=date(2023, 6, 1),
            due=date(2024, 6, 1),
            months=12,
            offset=0,
            retest=False,
            lead=56,
        )
        # A year on lands right on G2: still the yearly count, not G2's 24 months.
        exact = _history_plan("LU", date(2018, 5, 1), _p(date(2023, 5, 1)))
        _assert_plan(
            exact,
            anchor=date(2023, 5, 1),
            due=date(2024, 5, 1),
            months=12,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_voluntary_test_never_ends_before_the_current_expiry(self):
        # Yearly from the second test on, so 12 months even though 2024-05-01 wins.
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 5, 1)), _p(date(2022, 11, 1)))
        _assert_plan(
            plan,
            anchor=date(2022, 11, 1),
            due=date(2024, 5, 1),
            months=12,
            offset=182,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_voluntary_test_keeps_an_early_first_certificate(self):
        # D8a: the early first test runs to 2024-03-20 and the voluntary one
        # keeps it. Carried over to G1 (D8b) it'd be 2024-05-01, offset 182.
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 3, 20)), _p(date(2022, 11, 1)))
        _assert_plan(
            plan,
            anchor=date(2022, 11, 1),
            due=date(2024, 3, 20),
            months=12,
            offset=140,
            retest=False,
            lead=56,
        )

    def test_luxembourg_an_in_window_test_carries_over_from_an_early_first_certificate(self):
        # D8a. With the first test carried over to G1 (D8b) this one would sit
        # before 2024-05-01's window and give 2025-02-25, offset 0.
        plan = _history_plan("LU", date(2018, 5, 1), _p(date(2022, 3, 20)), _p(date(2024, 2, 25)))
        _assert_plan(
            plan,
            anchor=date(2024, 2, 25),
            due=date(2025, 3, 20),
            months=12,
            offset=23,
            retest=False,
            lead=56,
        )

    def test_luxembourg_a_voluntary_test_after_a_carried_over_one_keeps_its_expiry(self):
        # Past the first cycle: 2025-04-01 carries over to 2026-05-01, and a
        # test 19 days later doesn't cut that short. The first test is logged,
        # which makes the chain known; from 2024-05-01 alone it's an estimate
        # and the last test counts from itself, 2026-04-20 (R1-H1).
        plan = _history_plan(
            "LU",
            date(2018, 5, 1),
            _p(date(2022, 5, 1)),
            _p(date(2024, 5, 1)),
            _p(date(2025, 4, 1)),
            _p(date(2025, 4, 20)),
        )
        _assert_plan(
            plan,
            anchor=date(2025, 4, 20),
            due=date(2026, 5, 1),
            months=12,
            offset=11,
            retest=False,
            lead=56,
        )

    def test_luxembourg_takes_the_second_dates_cadence_only_in_the_first_cycle(self):
        # A made-up grid on LU's rules: G2 2024-05-01 is yearly, but ages 5
        # and 7 on are two-yearly, which LU's own grid can't tell apart.
        schedule = InspectionSchedule(
            vehicle_types=["Car"],
            steps=[
                InspectionStep(first_after_years=4),
                InspectionStep(every_years=2, until_age_years=6),
                InspectionStep(every_years=1, until_age_years=7),
                InspectionStep(every_years=2),
            ],
        )
        profile = _profile("LU")
        first = date(2018, 5, 1)
        # G2's window opens 2024-03-06: from there on it's not a late first test.
        opening = plan_cycle(profile, schedule, first, TODAY, history=[_p(date(2024, 3, 6))])
        _assert_plan(
            opening,
            anchor=date(2024, 3, 6),
            due=date(2026, 3, 6),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )
        # Past G2 a voluntary test gets the cycle for its own age, not G2's year.
        later = plan_cycle(
            profile, schedule, first, TODAY, history=[_p(date(2025, 5, 1)), _p(date(2025, 6, 1))]
        )
        _assert_plan(
            later,
            anchor=date(2025, 6, 1),
            due=date(2027, 6, 1),
            months=24,
            offset=0,
            retest=False,
            lead=56,
        )

    def test_portugal_an_early_eight_year_test_is_yearly(self):
        plan = _history_plan("PT", date(2018, 5, 1), _p(date(2026, 3, 15)))
        # Three calendar months before 2027-05-01, not before 2027-03-15 (90).
        _assert_plan(
            plan,
            anchor=date(2026, 3, 15),
            due=date(2027, 5, 1),
            months=12,
            offset=47,
            retest=False,
            lead=89,
        )

    def test_portugal_a_late_test_keeps_the_anniversary(self):
        plan = _history_plan("PT", date(2018, 5, 1), _p(date(2026, 6, 20)))
        _assert_plan(
            plan,
            anchor=date(2026, 6, 20),
            due=date(2027, 5, 1),
            months=12,
            offset=-50,
            retest=False,
            lead=89,
        )

    def test_portugal_a_test_before_the_window_changes_nothing(self):
        plan = _history_plan("PT", date(2018, 5, 1), _p(date(2026, 1, 15)))
        _assert_plan(
            plan,
            anchor=date(2026, 1, 15),
            due=date(2026, 5, 1),
            months=24,
            offset=-624,
            retest=False,
            lead=89,
        )

    def test_portugal_a_test_before_the_first_window_keeps_the_first_anniversary(self):
        # A voluntary test at 3 changes nothing: still due on the 4th
        # anniversary. The months are the two-yearly cycle after it (F-2).
        plan = _history_plan("PT", date(2018, 5, 1), _p(date(2021, 6, 1)))
        _assert_plan(
            plan,
            anchor=date(2021, 6, 1),
            due=date(2022, 5, 1),
            months=24,
            offset=-396,
            retest=False,
            lead=89,
        )

    def test_portugal_a_test_inside_the_window_answers_that_anniversary(self):
        plan = _history_plan("PT", date(2018, 5, 1), _p(date(2024, 2, 10)))
        _assert_plan(
            plan,
            anchor=date(2024, 2, 10),
            due=date(2026, 5, 1),
            months=24,
            offset=80,
            retest=False,
            lead=89,
        )

    def test_portugal_a_leap_day_registration_keeps_the_29th(self):
        # R1-H3: the 8th anniversary is 2024-02-29 and its window opens
        # 2023-11-29. The chained walk would put both a day early.
        first = date(2016, 2, 29)
        inside = _history_plan("PT", first, _p(date(2023, 11, 29)))
        _assert_plan(
            inside,
            anchor=date(2023, 11, 29),
            due=date(2025, 2, 28),
            months=12,
            offset=91,
            retest=False,
            lead=92,
        )
        before = _history_plan("PT", first, _p(date(2023, 11, 28)))
        _assert_plan(
            before,
            anchor=date(2023, 11, 28),
            due=date(2024, 2, 29),
            months=24,
            offset=-638,
            retest=False,
            lead=92,
        )


@pytest.mark.unit
class TestFailedDays:
    """A failed day never moves the expiry the app knows (D-E). With a retest
    window it's due again inside it; without one the expiry stands, overdue
    when the test came after it, and the reminder is still the re-test's."""

    def test_netherlands_a_failed_apk_keeps_the_old_due_date(self):
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2024, 5, 1)), _f(date(2026, 4, 20)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2026, 4, 20),
            due=date(2026, 5, 1),
            months=12,
            offset=-354,
            retest=True,
            lead=61,
        )

    def test_netherlands_a_failed_apk_after_the_due_date_is_overdue(self):
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2024, 5, 1)), _f(date(2026, 6, 10)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2026, 6, 10),
            due=date(2026, 5, 1),
            months=12,
            offset=-405,
            retest=True,
            lead=61,
        )

    def test_netherlands_a_second_failure_keeps_the_overdue_date(self):
        # R1-H1: the pass set 2026-05-01 and no failure moves it.
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 5, 1)),
            _f(date(2026, 6, 10)),
            _f(date(2026, 12, 20)),
            fuel="gasoline",
        )
        _assert_plan(
            plan,
            anchor=date(2026, 12, 20),
            due=date(2026, 5, 1),
            months=12,
            offset=-598,
            retest=True,
            lead=61,
        )

    def test_a_first_logged_failure_without_a_known_expiry_is_due_that_day(self):
        # F-2: nothing says what it answered, so it's due the day it failed.
        plan = _history_plan("NL", NL_CAR, _f(date(2026, 12, 20)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2026, 12, 20),
            due=date(2026, 12, 20),
            months=12,
            offset=-365,
            retest=True,
            lead=61,
        )

    def test_a_run_of_failures_without_a_known_expiry_keeps_the_first_day(self):
        # So a run of failures never pushes the date out.
        plan = _history_plan(
            "NL", NL_CAR, _f(date(2026, 6, 10)), _f(date(2026, 12, 20)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2026, 12, 20),
            due=date(2026, 6, 10),
            months=12,
            offset=-558,
            retest=True,
            lead=61,
        )

    def test_netherlands_a_failed_first_apk_keeps_the_first_date(self):
        # L1 15(2): the first APK date is the law's, failed or not.
        plan = _history_plan("NL", NL_CAR, _f(date(2022, 3, 15)), fuel="gasoline")
        _assert_plan(
            plan,
            anchor=date(2022, 3, 15),
            due=date(2022, 5, 1),
            months=24,
            offset=-684,
            retest=True,
            lead=61,
        )

    def test_netherlands_a_failure_keeps_the_last_pass_expiry(self):
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2024, 6, 15)), _f(date(2026, 6, 1)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2026, 6, 1),
            due=date(2026, 6, 15),
            months=12,
            offset=-351,
            retest=True,
            lead=61,
        )

    def test_netherlands_a_failure_counts_the_cycle_for_its_own_age(self):
        # Failed at 6, before the 7th birthday: two years, though the
        # 2025-06-01 expiry it keeps falls after the birthday.
        plan = _history_plan(
            "NL", NL_CAR, _p(date(2023, 6, 1)), _f(date(2025, 4, 20)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2025, 4, 20),
            due=date(2025, 6, 1),
            months=24,
            offset=-688,
            retest=True,
            lead=61,
        )

    def test_netherlands_a_retest_pass_carries_over(self):
        # The failure left 2026-05-01 standing, and the pass is in its window.
        # Known through the X.1; alone 2026-05-01 is an estimate and the pass
        # counts from itself, 2027-04-25 (R1-H1).
        plan = _history_plan(
            "NL",
            NL_CAR,
            _p(date(2024, 5, 1)),
            _f(date(2026, 4, 20)),
            _p(date(2026, 4, 25)),
            fuel="gasoline",
            deadline=date(2024, 5, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 4, 25),
            due=date(2027, 5, 1),
            months=12,
            offset=6,
            retest=False,
            lead=61,
        )

    def test_a_retest_pass_after_a_first_logged_failure_counts_from_itself(self):
        plan = _history_plan(
            "NL", NL_CAR, _f(date(2026, 4, 20)), _p(date(2026, 4, 25)), fuel="gasoline"
        )
        _assert_plan(
            plan,
            anchor=date(2026, 4, 25),
            due=date(2027, 4, 25),
            months=12,
            offset=0,
            retest=False,
            lead=59,
        )

    def test_spain_a_failed_day_is_not_a_known_expiry(self):
        # The failure's day stands in for an expiry nobody knows, so the pass
        # still counts like a first one and the 10th birthday cuts it. Read
        # as known it'd be 2028-05-15, a year late.
        plan = _history_plan("ES", date(2016, 6, 1), _f(date(2026, 5, 10)), _p(date(2026, 5, 15)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 15),
            due=date(2027, 6, 1),
            months=12,
            offset=17,
            retest=False,
            lead=30,
        )

    def test_an_x1_deadline_stands_after_failed_apks(self):
        # R1-H2: X.1 2026-03-01 is less than a cycle behind 2026-04-20 and
        # before anything that test could give, so it's the expiry they keep.
        one = _history_plan(
            "NL", NL_CAR, _f(date(2026, 4, 20)), fuel="gasoline", deadline=date(2026, 3, 1)
        )
        _assert_plan(
            one,
            anchor=date(2026, 4, 20),
            due=date(2026, 3, 1),
            months=12,
            offset=-415,
            retest=True,
            lead=59,
        )
        two = _history_plan(
            "NL",
            NL_CAR,
            _f(date(2026, 4, 20)),
            _f(date(2026, 6, 10)),
            fuel="gasoline",
            deadline=date(2026, 3, 1),
        )
        _assert_plan(
            two,
            anchor=date(2026, 6, 10),
            due=date(2026, 3, 1),
            months=12,
            offset=-466,
            retest=True,
            lead=59,
        )

    def test_a_pass_after_an_overdue_x1_counts_from_the_test(self):
        plan = _history_plan(
            "NL",
            NL_CAR,
            _f(date(2026, 4, 20)),
            _p(date(2026, 4, 25)),
            fuel="gasoline",
            deadline=date(2026, 3, 1),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 4, 25),
            due=date(2027, 4, 25),
            months=12,
            offset=0,
            retest=False,
            lead=59,
        )

    def test_belgium_an_x1_on_the_first_date_holds_a_failed_first_test(self):
        # No carry-over in BE, so the X.1 only works as the deadline here, and
        # a failure keeps it. Dropped, it'd be due on the failed day, 2026-04-20.
        plan = _history_plan(
            "BE", date(2022, 5, 1), _f(date(2026, 4, 20)), deadline=date(2026, 5, 1)
        )
        _assert_plan(
            plan,
            anchor=date(2026, 4, 20),
            due=date(2026, 5, 1),
            months=12,
            offset=-354,
            retest=True,
            lead=61,
        )

    def test_belgium_a_failure_keeps_the_old_due_date(self):
        plan = _history_plan("BE", date(2015, 5, 1), _p(date(2025, 5, 1)), _f(date(2026, 4, 20)))
        _assert_plan(
            plan,
            anchor=date(2026, 4, 20),
            due=date(2026, 5, 1),
            months=12,
            offset=-354,
            retest=True,
            lead=61,
        )

    def test_the_eu_baseline_failure_keeps_the_old_due_date(self):
        plan = _history_plan("EU", date(2016, 5, 1), _p(date(2024, 5, 1)), _f(date(2026, 4, 20)))
        _assert_plan(
            plan,
            anchor=date(2026, 4, 20),
            due=date(2026, 5, 1),
            months=24,
            offset=-720,
            retest=True,
            lead=None,
        )

    def test_luxembourg_a_failure_is_due_again_within_four_weeks(self):
        plan = _history_plan("LU", date(2020, 1, 15), _f(date(2026, 1, 20)))
        _assert_plan(
            plan,
            anchor=date(2026, 1, 20),
            due=date(2026, 2, 17),
            months=None,
            days=28,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_luxembourg_a_second_failure_counts_four_weeks_from_itself(self):
        # L7: each failed control's certificate is good for 4 weeks and
        # annuls the one before it.
        plan = _history_plan("LU", date(2020, 1, 15), _f(date(2026, 1, 20)), _f(date(2026, 2, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 2, 10),
            due=date(2026, 3, 10),
            months=None,
            days=28,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_portugal_a_failure_is_due_again_within_thirty_days(self):
        plan = _history_plan("PT", date(2018, 5, 1), _f(date(2026, 4, 20)))
        _assert_plan(
            plan,
            anchor=date(2026, 4, 20),
            due=date(2026, 5, 20),
            months=None,
            days=30,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_portugal_a_second_failure_is_also_thirty_days(self):
        # L9's 15 days needs a fact the app doesn't record, so it's 30 again.
        plan = _history_plan("PT", date(2018, 5, 1), _f(date(2026, 4, 20)), _f(date(2026, 5, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 10),
            due=date(2026, 6, 9),
            months=None,
            days=30,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_portugal_a_retest_pass_keeps_the_anniversary(self):
        plan = _history_plan("PT", date(2018, 5, 1), _f(date(2026, 4, 20)), _p(date(2026, 5, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 10),
            due=date(2027, 5, 1),
            months=12,
            offset=-9,
            retest=False,
            lead=89,
        )

    def test_a_failed_inspection_is_due_again_within_the_retest_window(self):
        plan = _history_plan("FR", date(2015, 5, 1), _f(date(2026, 2, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 2, 10),
            due=date(2026, 4, 10),
            months=2,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_the_newest_day_decides_a_retest(self):
        plan = _history_plan("FR", date(2015, 5, 1), _p(date(2024, 2, 10)), _f(date(2026, 2, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 2, 10),
            due=date(2026, 4, 10),
            months=2,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_france_a_second_failure_keeps_the_first_deadline(self):
        # D10a. From the newest failure (D10b) it'd be 2026-05-20, offset 0.
        plan = _history_plan("FR", date(2015, 5, 1), _f(date(2026, 2, 10)), _f(date(2026, 3, 20)))
        _assert_plan(
            plan,
            anchor=date(2026, 3, 20),
            due=date(2026, 4, 10),
            months=2,
            offset=-40,
            retest=True,
            lead=None,
        )

    def test_spain_a_failure_gets_two_months(self):
        plan = _history_plan("ES", date(2016, 6, 1), _f(date(2026, 5, 15)))
        _assert_plan(
            plan,
            anchor=date(2026, 5, 15),
            due=date(2026, 7, 15),
            months=2,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_spain_a_second_failure_keeps_the_first_deadline(self):
        # F-3, L13 11.2: the plazo counts from the first failure since the last pass.
        plan = _history_plan("ES", date(2016, 6, 1), _f(date(2026, 5, 15)), _f(date(2026, 7, 10)))
        _assert_plan(
            plan,
            anchor=date(2026, 7, 10),
            due=date(2026, 7, 15),
            months=2,
            offset=-57,
            retest=True,
            lead=None,
        )

    def test_spain_a_failure_on_the_deadline_day_keeps_it(self):
        # L13 11.2, "no superior a dos meses": the deadline day is still inside.
        plan = _history_plan("ES", date(2016, 6, 1), _f(date(2026, 5, 15)), _f(date(2026, 7, 15)))
        _assert_plan(
            plan,
            anchor=date(2026, 7, 15),
            due=date(2026, 7, 15),
            months=2,
            offset=-62,
            retest=True,
            lead=None,
        )

    def test_spain_a_pass_ends_the_run(self):
        # 2026-06-01 is inside the first failure's plazo, but the pass in
        # between closed that run: this one gets its own two months.
        plan = _history_plan(
            "ES",
            date(2016, 6, 1),
            _f(date(2026, 5, 15)),
            _p(date(2026, 5, 20)),
            _f(date(2026, 6, 1)),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 6, 1),
            due=date(2026, 8, 1),
            months=2,
            offset=0,
            retest=True,
            lead=None,
        )

    def test_spain_a_failure_after_the_deadline_starts_over(self):
        # L13 11.4: past the plazo it's a full ITV with its own two months.
        plan = _history_plan(
            "ES",
            date(2016, 6, 1),
            _f(date(2026, 5, 15)),
            _f(date(2026, 7, 10)),
            _f(date(2026, 7, 20)),
        )
        _assert_plan(
            plan,
            anchor=date(2026, 7, 20),
            due=date(2026, 9, 20),
            months=2,
            offset=0,
            retest=True,
            lead=None,
        )


@pytest.mark.unit
class TestInspectionDays:
    """D-F: one event per day, oldest first, each day decided by what's on it."""

    D = date(2026, 4, 20)

    def test_a_ticked_off_retest_passes_the_failed_day(self):
        days = inspection_days(
            [RecordedTest(self.D, True, 3, 7), RecordedTest(self.D, False, retest_done=True)]
        )
        assert days == [_p(self.D)]

    def test_a_plain_completion_does_not_pass_a_failed_visit(self):
        # Ticked off before the failed visit was logged, so it says nothing.
        days = inspection_days([RecordedTest(self.D, False), RecordedTest(self.D, True, 3, 7)])
        assert days == [_f(self.D)]

    def test_the_newest_visit_decides_then_its_newest_item(self):
        # R1-H6: a failed item added later to the older visit doesn't outvote the newer visit.
        older_item_later = [RecordedTest(self.D, False, 11, 21), RecordedTest(self.D, True, 10, 50)]
        assert inspection_days(older_item_later) == [_p(self.D)]
        same_visit = [RecordedTest(self.D, False, 11, 21), RecordedTest(self.D, True, 11, 22)]
        assert inspection_days(same_visit) == [_f(self.D)]

    def test_a_day_of_plain_completions_passes(self):
        assert inspection_days([RecordedTest(self.D, False)]) == [_p(self.D)]
        assert inspection_days([RecordedTest(self.D, False), RecordedTest(self.D, False)]) == [
            _p(self.D)
        ]

    def test_days_come_out_oldest_first_one_each(self):
        d0, d1 = date(2026, 3, 1), date(2026, 4, 1)
        tests = [
            RecordedTest(d1, True, 9, 9),
            RecordedTest(d0, False, 3, 3),
            RecordedTest(d1, True, 9, 8),
        ]
        assert inspection_days(tests) == [_p(d0), _f(d1)]

    def test_no_tests_no_days(self):
        assert inspection_days([]) == []


class _NoRows:
    """A result with nothing in it."""

    def all(self) -> list[object]:
        return []


class _LineItemGoneSession:
    """A session whose line-item read finds nothing: the row went between reads."""

    async def execute(self, _statement: object) -> _NoRows:
        return _NoRows()


@pytest.mark.unit
class TestInspectionHistoryRace:
    async def test_a_typed_row_gone_before_the_line_item_read_is_skipped(self, monkeypatch, caplog):
        # Only a writer without the vehicle lock gets here, on PG's read committed.
        async def typed(_db, _vin, _maintenance_type, *, for_rule_id, limit=None):
            return [
                AnchorCandidate(
                    line_item_id=7,
                    visit_id=3,
                    date=date(2026, 4, 20),
                    odometer_km=None,
                    engine_hours=None,
                    description="APK",
                    maintenance_type="state_inspection",
                )
            ]

        monkeypatch.setattr(maintenance_service, "typed_history", typed)
        db = cast(AsyncSession, _LineItemGoneSession())
        with caplog.at_level(logging.WARNING, logger=inspection_schedule_service.__name__):
            tests = await inspection_schedule_service.inspection_history(db, "VIN1", None)
        assert tests == []
        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert "line item 7" in caplog.records[0].getMessage()


@pytest.mark.unit
class TestEngineNamed:
    """Which titles the sync may rename: the engine's own, any country's, or none."""

    @pytest.mark.parametrize(
        ("title", "engine_named"),
        [
            ("Contrôle technique", True),
            # Another country's name still came from the engine: a move renames it.
            ("APK", True),
            ("Hauptuntersuchung (HU)", True),
            ("", True),
            ("   ", True),
            (None, True),
            ("Mon CT", False),
            ("apk", False),
        ],
    )
    def test_table(self, title, engine_named):
        assert inspection_schedule_service._engine_named(title) is engine_named
