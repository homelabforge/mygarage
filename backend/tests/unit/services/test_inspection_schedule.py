"""The pure half of the inspection engine (#211): which schedule applies, the
theoretical cadence from the first registration, and the cycle a vehicle is
in from what is on record.

Every expected date below is a hand-written literal against the SHIPPED
profiles, so a cadence typo in a data file fails here with the country's
name in the test id.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.schemas.country_profile import InspectionRules, InspectionSchedule, InspectionStep
from app.services.country_profile_service import load_profile
from app.services.inspection_schedule_service import (
    age_in_years,
    every_years_at,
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

    def test_a_recorded_inspection_starts_the_next_cycle_from_the_test_date(self):
        profile, schedule = _schedule("FR")
        plan = plan_cycle(
            profile, schedule, date(2015, 5, 1), TODAY, last_inspection=date(2026, 2, 10)
        )
        assert plan.anchor_date == date(2026, 2, 10)
        assert plan.anchor_kind == "service"
        assert plan.interval_months == 24
        assert plan.due_date == date(2028, 2, 10)
        assert plan.retest is False

    def test_the_lead_counts_back_from_the_due_date(self):
        # Six months before 2028-05-10 holds 29 February: 182 days. Counted
        # back from the test day it'd be 181, from today 183.
        profile, schedule = _schedule("FR")
        plan = plan_cycle(
            profile, schedule, date(2015, 5, 1), TODAY, last_inspection=date(2026, 5, 10)
        )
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
        profile, schedule = _schedule("FR")
        plan = plan_cycle(
            profile,
            schedule,
            date(2015, 5, 1),
            TODAY,
            last_inspection=date(2026, 1, 20),
            deadline=date(2026, 2, 10),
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

    def test_a_failed_inspection_is_due_again_within_the_retest_window(self):
        profile, schedule = _schedule("FR")
        plan = plan_cycle(
            profile,
            schedule,
            date(2015, 5, 1),
            TODAY,
            last_inspection=date(2026, 2, 10),
            last_failed=True,
        )
        assert plan.interval_months == 2
        assert plan.due_date == date(2026, 4, 10)
        assert plan.retest is True
        assert plan.lead_days is None

    def test_a_failure_without_a_retest_window_is_an_ordinary_cycle(self):
        profile, schedule = _schedule("LU")
        plan = plan_cycle(
            profile,
            schedule,
            date(2020, 1, 15),
            TODAY,
            last_inspection=date(2026, 1, 20),
            last_failed=True,
        )
        assert plan.retest is False
        assert plan.interval_months == 12
        assert plan.due_date == date(2027, 1, 20)
        # No statutory re-test window, so it keeps the country's lead.
        assert plan.lead_days == 56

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

    def test_netherlands_two_years_stop_at_seven_on_the_test_date(self):
        profile, schedule = _schedule("NL", "Car", "gasoline")
        plan = plan_cycle(
            profile, schedule, date(2018, 5, 1), TODAY, last_inspection=date(2026, 2, 15)
        )
        assert plan.interval_months == 12
        assert plan.due_date == date(2027, 2, 15)

    def test_netherlands_an_early_test_before_eight_is_yearly(self):
        # The #339 example: due 2026-05-01, done a month early at 7.
        profile, schedule = _schedule("NL", "Car", "gasoline")
        plan = plan_cycle(
            profile, schedule, date(2018, 5, 1), TODAY, last_inspection=date(2026, 4, 1)
        )
        assert plan.anchor_kind == "service"
        assert plan.interval_months == 12
        assert plan.due_date == date(2027, 4, 1)

    @pytest.mark.parametrize("fuel", ["gasoline", "diesel"])
    def test_netherlands_two_years_again_from_thirty(self, fuel):
        profile, schedule = _schedule("NL", "Car", fuel)
        day_before = plan_cycle(
            profile, schedule, date(1996, 6, 1), TODAY, last_inspection=date(2026, 5, 31)
        )
        assert day_before.interval_months == 12
        assert day_before.due_date == date(2027, 5, 31)
        birthday = plan_cycle(
            profile, schedule, date(1996, 6, 1), TODAY, last_inspection=date(2026, 6, 1)
        )
        assert birthday.interval_months == 24
        assert birthday.due_date == date(2028, 6, 1)

    @pytest.mark.parametrize("fuel", ["gasoline", "diesel"])
    def test_netherlands_a_car_past_thirty_is_two_yearly_on_schedule(self, fuel):
        profile, schedule = _schedule("NL", "Car", fuel)
        plan = plan_cycle(profile, schedule, date(1994, 6, 1), TODAY)
        assert plan.anchor_date == date(2026, 6, 1)
        assert plan.due_date == date(2028, 6, 1)
        assert plan.interval_months == 24

    def test_luxembourg_an_early_second_test_is_yearly(self):
        profile, schedule = _schedule("LU")
        plan = plan_cycle(
            profile, schedule, date(2018, 5, 1), TODAY, last_inspection=date(2024, 3, 15)
        )
        assert plan.interval_months == 12
        assert plan.due_date == date(2025, 3, 15)

    def test_luxembourg_the_first_test_gets_two_years(self):
        profile, schedule = _schedule("LU")
        plan = plan_cycle(
            profile, schedule, date(2018, 5, 1), TODAY, last_inspection=date(2022, 5, 1)
        )
        assert plan.interval_months == 24
        assert plan.due_date == date(2024, 5, 1)

    def test_portugal_an_early_eight_year_test_is_yearly(self):
        profile, schedule = _schedule("PT")
        plan = plan_cycle(
            profile, schedule, date(2018, 5, 1), TODAY, last_inspection=date(2026, 3, 15)
        )
        assert plan.interval_months == 12
        assert plan.due_date == date(2027, 3, 15)

    def test_spain_a_test_at_nine_stays_two_yearly(self):
        # Spain's decree doesn't say which day the age is read on, so a test
        # at 9 stays biennial (see docs/country-profiles.md).
        profile, schedule = _schedule("ES")
        plan = plan_cycle(
            profile, schedule, date(2016, 6, 1), TODAY, last_inspection=date(2025, 8, 10)
        )
        assert plan.interval_months == 24
        assert plan.due_date == date(2027, 8, 10)

    def test_a_late_test_counts_its_own_age(self):
        profile, schedule = _schedule("NL", "Car", "gasoline")
        plan = plan_cycle(
            profile, schedule, date(2018, 5, 1), TODAY, last_inspection=date(2024, 6, 15)
        )
        assert plan.interval_months == 24
        assert plan.due_date == date(2026, 6, 15)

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
            last_inspection=date(2026, 9, 1),
            last_failed=True,
        )
        assert retest.due_date == date(2026, 10, 1)
        assert retest.interval_months == 1
