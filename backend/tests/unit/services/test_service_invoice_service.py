"""`service_invoice_service`: a workshop invoice's as-printed answer → a draft visit.

The model answers are shaped on what qwen2.5:7b returned for a real
23-line South African tax invoice: the totals right, the line ``amount``
copied from the Total column (with VAT) despite the prompt, and one line's
unit price taken from the line below it.
"""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pymupdf
import pytest
from PIL import Image

from app.models.user import User
from app.services import document_images
from app.services import service_invoice_service as svc
from app.services.document_prompts import prompt_for

TODAY = date(2026, 11, 4)
VENDORS = [(1, "Unlimited Auto (ANGRi)"), (4, "Foximoto (Pty) Ltd"), (7, "Shell Ultra City")]


def dec(value: str) -> Decimal:
    return Decimal(value)


def _png(size: tuple[int, int] = (40, 30)) -> bytes:
    """A grey picture; one of another ``size`` is another picture."""
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 200, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def _noise_jpeg() -> bytes:
    """A picture the size of ``_png``'s, stored compressed: its stored size differs."""
    buffer = io.BytesIO()
    Image.effect_noise((40, 30), 50).convert("RGB").save(buffer, format="JPEG")
    return buffer.getvalue()


def _line(desc, qty, price, amount, kind="part"):
    return {
        "description": desc,
        "quantity": qty,
        "unit_price": price,
        "amount": amount,
        "kind": kind,
    }


# Line amounts WITH 15 % VAT, as the model returned them; the third line's
# unit price is the next line's (the model's real mistake).
TAX_INCLUSIVE = {
    "invoice_number": "INV18499",
    "date": "19/11/2025",
    "vendor_name": "Unlimited Auto ANGRi",
    "odometer": "112,625km",
    "odometer_unit": "km",
    "currency": "zar",
    "subtotal": 103804.3,  # wrong on purpose: the model's own subtotal is not used
    "tax_amount": 2310.13,
    "total": 17710.97,
    "line_items": [
        _line("Attend to Engine not Starting", 1, 10000, 11500, "labour"),
        _line("Engine Oil to Spec", 6, 160, 1104),
        _line("Chain kit & sprockets", 1, 730.48, 3887.45),
        _line("Conversion Gasket Set", 1, 730.48, 840.05),
        _line("Spark plug", 6, 52.13, 359.70),
        {
            "description": "Recondition Cylinder Heads",
            "quantity": None,
            "unit_price": None,
            "amount": 19.77,
            "kind": "sublet",
        },
    ],
}


class TestNumbersAndDates:
    def test_numbers_as_printed(self):
        assert svc._number("R1 913.00") == dec("1913.00")
        assert svc._number("112,625km") == dec("112625")
        assert svc._number("1.234,56") == dec("1234.56")
        assert svc._number(0.33) == dec("0.33")
        assert svc._number(True) is None
        assert svc._number("n/a") is None

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            ("1,5", "1.5"),  # one and a half hours, not 15
            ("181,5", "181.5"),
            ("1.234.567", "1234567"),
            ("1,234,567", "1234567"),
            ("1,234", "1234"),
            ("0,125", "0.125"),
            ("1.234,5", "1234.5"),
            ("1,234.56", "1234.56"),
            ("-120,00", "-120.00"),
            ("112.625", "112.625"),  # an amount: three decimals stay decimals
        ],
    )
    def test_separators_either_way(self, printed: str, expected: str):
        assert svc._number(printed) == dec(expected)

    def test_an_odometer_groups_a_lone_dot_before_three_digits(self):
        assert svc._number("112.625", whole=True) == dec("112625")
        assert svc._number(112.625, whole=True) == dec("112625")
        assert svc._number(1234.567, whole=True) == dec("1234.567")  # no thousands group
        assert svc._number("0.625", whole=True) == dec("0.625")
        assert svc._number("112.6", whole=True) == dec("112.6")
        draft, _ = svc.build_draft(
            {"odometer": "112.625 km", "odometer_unit": "km"}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] == dec("112625")

    def test_a_trailing_separator_is_punctuation(self):
        assert svc._number("440.00.") == dec("440.00")
        assert svc._number("1 913,00,") == dec("1913.00")
        assert svc._number("112.625.", whole=True) == dec("112625")

    @pytest.mark.parametrize(
        "misread",
        # Not 245.00, 15, 1234.00 or 45.002: two numbers, or a percentage, aren't one.
        ["1e5", "1/2", "12a34", "2 x 45.00", "15%", "12 34.00", "440-00", "45.00 ea x2"],
    )
    def test_numbers_run_together_are_a_misread(self, misread: str):
        assert svc._number(misread) is None

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            ("1234,567", "1234.567"),  # four digits before it: no thousands group
            ("1 112,625", "1112.625"),  # a space grouped the thousands: the comma is the point
            ("1 913,00", "1913.00"),
        ],
    )
    def test_a_separator_that_cant_group_thousands_is_the_point(self, printed: str, expected: str):
        assert svc._number(printed) == dec(expected)

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            ("(50.00)", "-50.00"),  # an accountant's minus
            ("(R 50.00)", "-50.00"),
            ("50.00-", "-50.00"),
            ("85,-", "85"),  # whole units, as German prices print them
            ("85.-", "85"),
        ],
    )
    def test_a_minus_and_whole_units_as_invoices_print_them(self, printed: str, expected: str):
        assert svc._number(printed) == dec(expected)

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            # Wave 5 F-1: no zero before the point.
            (".50", "0.50"),
            (".5", "0.5"),
            ("$.99", "0.99"),
            ("-.50", "-0.50"),
            ("(.50)", "-0.50"),
            # Wave 6: a dot leader's last dot isn't a point.
            ("....50.00", "50.00"),
            ("Total......50.00", "50.00"),
            ("R ..50.00", "50.00"),
            ("..440", "440"),
            ("...1,234.56", "1234.56"),
            ("R .5.00", None),  # a lone point and a number after it: two numbers
            (",50", "0.50"),
            ("Rs.500", "500"),  # an abbreviation's dot, not the point
            # F-2: a typeset minus, an en dash, a non-breaking hyphen.
            ("\u221210.00", "-10.00"),
            ("\u201310.00", "-10.00"),
            ("\u201110.00", "-10.00"),
            ("R \u221250.00", "-50.00"),
            ("50.00\u2212", "-50.00"),
            # F-3: a minus is the number's own, a hyphen or a bracket further off isn't.
            ("Sub-total 50.00", "50.00"),
            ("VAT-incl 50.00", "50.00"),
            ("Non-VAT 50.00", "50.00"),
            ("Pre-tax 50.00", "50.00"),
            ("50.00 (non-VAT)", "50.00"),
            ("50.00 -VAT", "50.00"),
            ("50.00 - incl. VAT", "50.00"),
            # Wave 7: a minus after the number, then at most its currency.
            ("50.00 - USD", "-50.00"),
            ("50.00- €", "-50.00"),
            ("100.00-VAT", "100.00"),
            ("45.00-hr", "45.00"),
            ("30-day", "30"),
            ("5-L", "5"),
            ("50.00- USD", "-50.00"),
            ("10,00- EUR", "-10.00"),
            ("50.00-EUR", "-50.00"),
            ("50,00-kr", "-50.00"),
            ("(incl. VAT 50.00)", "50.00"),
            ("Total (incl. VAT) 50.00 (ZAR)", "50.00"),
            ("(incl) 50.00", "50.00"),
            ("50.00 (incl)", "50.00"),
            ("R -50.00", "-50.00"),
            ("-R 50.00", "-50.00"),
            ("R-50.00", "-50.00"),
            ("US$-50.00", "-50.00"),
            ("-$50.00", "-50.00"),
            ("-Rs. 50.00", "-50.00"),
            ("Discount: -50.00", "-50.00"),
            ("(50.00 ZAR)", "-50.00"),
            ("50.00 -", "-50.00"),
            # Wave 8: a currency as invoices write it out, a credit's CR, and
            # the punctuation after them.
            ("50.00- Rs", "-50.00"),
            ("50.00- Fr.", "-50.00"),
            ("50.00- SFr.", "-50.00"),
            ("50.00- руб.", "-50.00"),
            ("50.00 - грн", "-50.00"),
            ("50.00- US$", "-50.00"),
            ("50.00- lei", "-50.00"),
            ("50.00- TL", "-50.00"),
            ("50.00- NIS", "-50.00"),
            ("50.00- CR", "-50.00"),
            ("50.00-*", "-50.00"),
            ("50.00- EUR,", "-50.00"),
            ("45.00-hr.", "45.00"),
        ],
    )
    def test_the_sign_and_the_point_as_printed(self, printed: str, expected: str | None):
        assert svc._number(printed) == (None if expected is None else dec(expected))

    def test_a_tax_with_no_zero_before_the_point_adds_up(self):
        # F-1: ".50" was 50, and then nothing added up.
        raw = {
            "line_items": [_line("Oil", None, None, "40.00")],
            "total": "40.50",
            "tax_amount": ".50",
        }
        draft, warnings = svc.build_draft(raw, vendors=[], today=TODAY)
        assert draft["tax_amount"] == dec("0.50")
        assert [line["cost"] for line in draft["line_items"]] == [dec("40.00")]
        assert warnings == []

    @pytest.mark.parametrize(
        "misread", [float("nan"), float("inf"), float("-inf"), 10**30, 1e300, "1" + "0" * 12]
    )
    def test_misreads_are_not_numbers(self, misread: Any):
        assert svc._number(misread) is None

    def test_the_bound_is_what_a_money_column_holds(self):
        assert svc._number("9999999999.99") == dec("9999999999.99")
        assert svc._number("9999999999.995") is None  # would round past the column

    def test_a_misread_number_is_no_server_error(self):
        raw = {
            "total": float("nan"),
            "tax_amount": float("inf"),
            "subtotal": 10**30,
            "odometer": float("nan"),
            "line_items": [_line("A", 10**30, float("inf"), float("nan")), _line("B", 1, 5, 5)],
        }
        draft, _ = svc.build_draft(raw, vendors=[], today=TODAY)
        assert draft["total"] is None
        assert draft["odometer_km"] is None
        assert [line["description"] for line in draft["line_items"]] == ["B"]

    def test_iso_and_month_names(self):
        assert svc.parse_date("2025-11-19", today=TODAY) == date(2025, 11, 19)
        assert svc.parse_date("Oct 13, 2025", today=TODAY) == date(2025, 10, 13)
        assert svc.parse_date("19 November 2025", today=TODAY) == date(2025, 11, 19)

    def test_numeric_dates_settled_by_the_digits(self):
        assert svc.parse_date("19/11/2025", month_first=True, today=TODAY) == date(2025, 11, 19)
        assert svc.parse_date("11/19/2025", today=TODAY) == date(2025, 11, 19)

    def test_ambiguous_numeric_dates_follow_the_order_asked(self):
        assert svc.parse_date("05-10-2026", today=TODAY) == date(2026, 10, 5)
        assert svc.parse_date("05-10-2026", month_first=True, today=TODAY) == date(2026, 5, 10)

    def test_a_date_in_the_future_is_a_misread(self):
        assert svc.parse_date("05-12-2026", today=TODAY) is None
        assert svc.parse_date("rubbish", today=TODAY) is None

    def test_a_two_digit_year_the_same_as_the_day(self):
        assert svc.parse_date("26 Oct 26", today=TODAY) == date(2026, 10, 26)
        assert svc.parse_date("Oct 26, 26", today=TODAY) == date(2026, 10, 26)
        assert svc.parse_date("Oct 5, 26", today=TODAY) == date(2026, 10, 5)

    def test_a_two_digit_year_ahead_of_next_year_is_last_century(self):
        assert svc.parse_date("05/10/98", today=TODAY) == date(1998, 10, 5)
        assert svc.parse_date("05/10/25", today=TODAY) == date(2025, 10, 5)

    @pytest.mark.parametrize(
        "printed",
        [
            "26 Nov 7:46",
            "Nov 26 07:46",
            "26 Nov 07:46:21",
            "5 Dec 14:02:11.25",  # fractional seconds aren't a year
            "19. Nov 13.30 Uhr",
            "Thu 26 Nov 07.46",  # Codex W7 R3-H2: a dotted time after the day
            "Nov 19 1.30 pm",  # or after the month's day, before am/pm or Uhr
            "Nov 19 13.30 Uhr",
        ],
    )
    def test_a_time_is_not_a_year(self, printed: str):
        # A day and a month with a time beside them: no year was printed.
        assert svc.parse_date(printed, today=TODAY) is None

    def test_a_three_digit_year_is_a_misread(self):
        assert svc.parse_date("19 Nov 99999999999", today=TODAY) is None  # past any calendar
        assert svc.parse_date("19/11/202", today=TODAY) is None
        assert svc.parse_date("19 Nov 202", today=TODAY) is None
        assert svc.parse_date("19/11/1025", today=TODAY) is None

    def test_a_month_word_with_no_day_and_year_beside_it_is_passed_over(self):
        # "out" is October in Portuguese.
        assert svc.parse_date("Date out: 3 Nov 2025", today=TODAY) == date(2025, 11, 3)

    def test_a_label_in_front(self):
        assert svc.parse_date("Date: 19/11/2025", today=TODAY) == date(2025, 11, 19)
        assert svc.parse_date("Invoice date 2025-11-19", today=TODAY) == date(2025, 11, 19)
        # A number shaped like a date but not one doesn't hide the real one.
        assert svc.parse_date("Job 12-34-56, 19 November 2025", today=TODAY) == date(2025, 11, 19)

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            # R2-1: a time printed with dots after the date is not a year-first date.
            ("19.11.2025 10.30", date(2025, 11, 19)),
            ("19/11/2025 08.15", date(2025, 11, 19)),
            ("Nov 19, 2025 1.30 pm", date(2025, 11, 19)),
            ("2025.11.19 10.30", date(2025, 11, 19)),
            # Or before it: the time's digits don't take the date's day.
            ("10.30 19.11.2025", date(2025, 11, 19)),
            ("10:30 19.11.2025", date(2025, 11, 19)),
            ("10.30 2025.11.19", date(2025, 11, 19)),
            ("10:30 Nov 19, 2025", date(2025, 11, 19)),
            ("1.30 pm Nov 19, 2025", date(2025, 11, 19)),
            ("21.41 Jul 9, 2025", date(2025, 7, 9)),
            # A number after the year doesn't hide the day before the month.
            ("3 Nov 2025 1430", date(2025, 11, 3)),
            ("2025 Nov 19", date(2025, 11, 19)),
            ("Date: 3 Nov 2025 Job 1234", date(2025, 11, 3)),
            # OCR that lost the dots: the time's digits still don't take the day.
            ("10 30 19 11 2025", date(2025, 11, 19)),
            ("Invoice 3. 19.11.2025", date(2025, 11, 19)),
            # A dotted time isn't the start of a two-digit-year date.
            ("10.30 19/11/25", date(2025, 11, 19)),
            # Dotted with spaces, as German and Hungarian invoices print them.
            ("19. 11. 2025", date(2025, 11, 19)),
            ("2025. 11. 19.", date(2025, 11, 19)),
            # A job number shaped like a two-digit-year date loses to a full date.
            ("Job 12-10-56, 19 November 2025", date(2025, 11, 19)),
            ("Job 12-10-56, 19/11/2025", date(2025, 11, 19)),
            # A slash, then a space: two numbers and a year, no date.
            ("Job 05/10 2026, 3 Nov 2025", date(2025, 11, 3)),
            # Two full dates: the first printed, a month name or not.
            ("Date: 18/11/2025, due 19/11/2025", date(2025, 11, 18)),
            ("19 November 2025, paid 20/11/2025", date(2025, 11, 19)),
            # F-8: a time's minutes aren't a year before the month name.
            ("7:46 Dec 12, 22", date(2022, 12, 12)),
            ("26 Nov 25. 07:46", date(2025, 11, 26)),
            ("7:46:12 Dec 12, 22", date(2022, 12, 12)),
            ("Sat Nov 1 14:02:11 2026", date(2026, 11, 1)),
            ("Wed 12 Dec 22:15:01 2025", date(2025, 12, 12)),
            # A dot between the day and a two-digit year: no time without am/pm.
            ("Nov 19.25", date(2025, 11, 19)),
            ("Nov.19.25", date(2025, 11, 19)),
            # A dotted 24-hour time before the month name is a time.
            ("7.46 Dec 12, 22", date(2022, 12, 12)),
            ("14.30 Dec 3, 25", date(2025, 12, 3)),
            # 25 isn't an hour: a year with a time after it.
            ("19/Nov/25:07:46:21", date(2025, 11, 19)),
            ("11.30 am Nov 5, 26", date(2026, 11, 5)),
            ("11.30 a.m. Nov 5, 26", date(2026, 11, 5)),
            ("Do. 3 März 2026", date(2026, 3, 3)),  # a weekday's dot isn't a time's
            # A number before the month that isn't its day loses to the full date after it.
            ("Job 12 Nov 19, 2025", date(2025, 11, 19)),
            ("Inv 1597 Nov 19, 2025", date(2025, 11, 19)),
            ("Thu 26 Nov 2025 07:46", date(2025, 11, 26)),
            ("Nov. 19. 2025", date(2025, 11, 19)),  # "19.20" there is no time
            # Wave 8: a dotted time after the day and the month, then the year.
            ("26 Nov 07.46 2025", date(2025, 11, 26)),
            ("26 Nov 2025.10.30", date(2025, 11, 26)),  # a year's no hour
            ("26 Nov 22 Job 12", date(2022, 11, 26)),  # no dot, no time
            ("2025 Nov 07.46", date(2025, 11, 7)),  # the year before: its day after
            ("Do.3 März 2026", date(2026, 3, 3)),  # a weekday's dot, the space lost
            # A time before the month isn't its day, nor a day and year after it a time.
            ("5h14 Jan 27.03", date(2003, 1, 27)),
            ("12h03 Jul 6.2011", date(2011, 7, 6)),
            ("0009 Feb 8.2022", date(2022, 2, 8)),
            # Fable W7 F-3: a sentence's full stop before the day isn't a time's.
            ("Invoice no. 4471. 19 Nov 2025", date(2025, 11, 19)),
            ("Job 4471. 19 November 2025", date(2025, 11, 19)),
            ("Seite 1. 3. Dezember 2025", date(2025, 12, 3)),
            ("KW 47. 19. Nov 2025", date(2025, 11, 19)),
            # The dots closed up for a numeric date don't move one with a month
            # name after them: the first printed is still the first.
            ("Ref. A. B. C. D. E. F. G. H. I. J. K. L. 3 Nov 2025 19.11.2025", date(2025, 11, 3)),
        ],
    )
    def test_the_date_and_not_a_time_or_a_number_beside_it(self, printed: str, expected: date):
        assert svc.parse_date(printed, today=TODAY) == expected

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            ("3 März 2026", date(2026, 3, 3)),
            ("3. Mrz. 2026", date(2026, 3, 3)),
            ("1er août 2026", date(2026, 8, 1)),
            ("15 Maj 2026", date(2026, 5, 15)),
            ("5 października 2026", date(2026, 10, 5)),
            ("7 de mayo de 2026", date(2026, 5, 7)),
            ("7 de maio de 2026", date(2026, 5, 7)),
            ("12 ottobre 2026", date(2026, 10, 12)),
            ("12 Ogos 2026", date(2026, 8, 12)),
            ("3 марта 2026 г.", date(2026, 3, 3)),
            ("12 жовтня 2026", date(2026, 10, 12)),
            ("2 травня 2026", date(2026, 5, 2)),
            ("2 мая 2026", date(2026, 5, 2)),
            # Typed without the accents, or in capitals.
            ("1er aout 2026", date(2026, 8, 1)),
            ("15 fevrier 2026", date(2026, 2, 15)),
            ("5 pazdziernika 2026", date(2026, 10, 5)),
            ("12 DÉC. 2025", date(2025, 12, 12)),
        ],
    )
    def test_month_names_in_the_app_languages(self, printed: str, expected: date):
        assert svc.parse_date(printed, today=TODAY) == expected

    def test_no_month_name_means_two_months(self):
        seen: dict[str, int] = {}
        for month, names in enumerate(svc._MONTH_NAMES, 1):
            for name in names:
                key = svc._fold(name)
                assert seen.setdefault(key, month) == month, (name, seen[key], month)


class TestVendor:
    def test_company_suffixes_and_brackets_do_not_matter(self):
        assert svc.match_vendor("FOXIMOTO (PTY) LTD", VENDORS) == 4
        assert svc.match_vendor("Unlimited Auto ANGRi", VENDORS) == 1

    def test_no_match_or_a_tie_is_none(self):
        assert svc.match_vendor("Midas Tokai", VENDORS) is None
        assert svc.match_vendor(None, VENDORS) is None
        assert svc.match_vendor("Auto", [(1, "Auto One"), (2, "Auto Two")]) is None

    def test_the_address_book_name_inside_a_longer_printed_one(self):
        assert svc.match_vendor("Foximoto Cape Town", VENDORS) == 4

    def test_a_shorter_printed_name_or_a_shared_start_is_no_match(self):
        assert svc.match_vendor("The Garage Co", [(1, "The Garage Door Company")]) is None
        assert svc.match_vendor("Auto Service", [(1, "Joe's Auto Service Center")]) is None
        assert svc.match_vendor("Shell Garage", VENDORS) is None


class TestLines:
    def test_a_wrapped_description_joins_its_line(self):
        lines = svc._lines(
            [
                _line(
                    "air filter fitment, brake fluid replacement and bleeding of brakes,",
                    1.5,
                    598,
                    897,
                ),
                {
                    "description": "fitment of chain adjuster bolt",
                    "quantity": None,
                    "unit_price": None,
                    "amount": None,
                },
            ]
        )
        assert len(lines) == 1
        assert lines[0].description.endswith("brakes, fitment of chain adjuster bolt")

    def test_zero_lines_of_a_job_card_are_dropped(self):
        lines = svc._lines([_line("Road Test Vehicle", 0, 0, 0), _line("Oil", 1, 100, 100)])
        assert [line.description for line in lines] == ["Oil"]


class TestReconcile:
    def test_lines_before_tax_are_kept(self):
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", 2, 50, 100)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("230"))
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert rec.tax_amount == dec("30.00")
        assert rec.warnings == []

    def test_no_tax_invoice(self):
        lines = svc._lines(
            [_line("air filter incl. oil", 1, 440, 440), _line("brake fluid", 0.33, 550, 181.5)]
        )
        rec = svc.reconcile(lines, subtotal=dec("621.5"), tax=None, total=dec("621.5"))
        assert rec.costs == [dec("440.00"), dec("181.50")]
        assert rec.tax_amount is None

    def test_quantity_times_price_when_amount_is_the_wrong_column(self):
        lines = svc._lines([_line("A", 2, 50, 999), _line("B", 1, 100, 999)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("230"))
        assert rec.costs == [dec("100.00"), dec("100.00")]

    def test_tax_inclusive_lines_lose_the_tax_to_the_cent(self):
        draft, warnings = svc.build_draft(TAX_INCLUSIVE, vendors=VENDORS, today=TODAY)
        costs = [line["cost"] for line in draft["line_items"]]
        assert warnings == []
        assert draft["tax_amount"] == dec("2310.13")
        assert sum(costs) + draft["tax_amount"] == dec("17710.97")
        # Lines whose quantity × price agrees take it exactly...
        assert costs[0] == dec("10000.00")
        assert costs[1] == dec("960.00")
        assert costs[3] == dec("730.48")
        # ...and the line whose unit price was misread keeps its amount less tax.
        assert costs[2] == dec("3380.39")

    def test_the_rounding_goes_to_a_line_its_own_figures_dont_pin(self):
        # A's quantity × price is exact; the cent scaling leaves goes to B or C, not A.
        lines = svc._lines(
            [_line("A", 1, 100, 115), _line("B", None, None, 10.01), _line("C", None, None, 10.01)]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("17.61"), total=dec("135.02"))
        assert rec.costs[0] == dec("100.00")
        assert sorted(c for c in rec.costs[1:] if c is not None) == [dec("8.70"), dec("8.71")]
        assert rec.warnings == []

    def test_a_unit_price_a_little_off_doesnt_take_its_line_s_place(self):
        # B's 50.25 is half a percent off its amount less tax: a misread price,
        # not per-line rounding, so B keeps its share and A its exact figure.
        lines = svc._lines([_line("A", 1, 100, 115), _line("B", 1, 50.25, 57.5)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("22.5"), total=dec("172.5"))
        assert rec.costs == [dec("100.00"), dec("50.00")]

    def test_the_lines_that_dont_show_their_tax_share_what_is_left(self):
        # The service line's figures pin it; the other two share the rest in
        # proportion (115 : 50), not one of them taking all the difference.
        lines = svc._lines(
            [
                _line("Service", 1, 10000, 11500),
                _line("B", None, None, 115),
                _line("C", None, None, 50),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("1515"), total=dec("11665"))
        assert rec.costs == [dec("10000.00"), dec("104.55"), dec("45.45")]
        assert len(rec.warnings) == 1
        assert "in proportion" in rec.warnings[0]

    def test_a_misread_line_is_a_warning_with_the_difference(self):
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", None, None, 72.5)])  # B is 100
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("230"))
        assert rec.costs == [dec("100.00"), dec("72.50")]
        assert len(rec.warnings) == 1
        assert "(-27.50)" in rec.warnings[0]
        assert rec.tax_amount == dec("30.00")


class TestReconcileTax:
    """Which reading wins, and when the tax the model gave (or didn't) is trusted."""

    def test_a_wrong_subtotal_does_not_invent_a_tax(self):
        # R1-1: a no-tax invoice whose subtotal the model misread as the first line.
        lines = svc._lines(
            [_line("air filter incl. oil", 1, 440, 440), _line("brake fluid", 0.33, 550, 181.5)]
        )
        rec = svc.reconcile(lines, subtotal=dec("440"), tax=None, total=dec("621.5"))
        assert rec.costs == [dec("440.00"), dec("181.50")]
        assert rec.tax_amount is None
        assert len(rec.warnings) == 1
        assert "No tax was read" in rec.warnings[0]

    def test_lines_that_add_up_to_the_subtotal_take_the_difference_as_tax(self):
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", 2, 50, 100)])
        rec = svc.reconcile(lines, subtotal=dec("200"), tax=None, total=dec("230"))
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert rec.tax_amount == dec("30.00")
        assert rec.warnings == []

    def test_lines_that_show_the_tax_on_top_take_it_out(self):
        # The SA invoice with the VAT figure not read: subtotal and total say what it is.
        raw = dict(TAX_INCLUSIVE, tax_amount=None, subtotal=15400.84)
        draft, warnings = svc.build_draft(raw, vendors=VENDORS, today=TODAY)
        assert warnings == []
        assert draft["tax_amount"] == dec("2310.13")
        assert draft["line_items"][0]["cost"] == dec("10000.00")

    def test_no_total_is_the_subtotal_plus_the_tax(self):
        lines = svc._lines([_line("A", 1, 100, 115), _line("B", 1, 100, 115)])
        rec = svc.reconcile(lines, subtotal=dec("200"), tax=dec("30"), total=None)
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert rec.tax_amount == dec("30.00")

    def test_the_nearer_reading_wins(self):
        # R1-2: one tax-inclusive line of 8.64 is within a unit of "before tax" too.
        lines = svc._lines([_line("Wash", None, None, 8.64)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("0.64"), total=dec("8.64"))
        assert rec.costs == [dec("8.00")]
        assert rec.warnings == []

    def test_a_small_tax_with_a_subtotal_that_adds_up_is_no_warning(self):
        lines = svc._lines([_line("Wash", None, None, 8.64)])
        rec = svc.reconcile(lines, subtotal=dec("8.00"), tax=dec("0.64"), total=dec("8.64"))
        assert rec.costs == [dec("8.00")]
        assert rec.warnings == []

    def test_a_reading_off_by_less_than_a_unit_still_warns(self):
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", None, None, 99.10)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("230"))
        assert rec.costs == [dec("100.00"), dec("99.10")]
        assert len(rec.warnings) == 1
        assert "(-0.90)" in rec.warnings[0]

    def test_a_cent_a_line_of_rounding_lands_on_the_largest_line(self):
        # C-H3: 3 x 33.33 twice is 199.98; the invoice's 200.00 is what was paid.
        lines = svc._lines([_line("A", 3, 33.33, 999), _line("B", 4, 33.33, 999)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("263.31"))
        assert rec.costs == [dec("99.99"), dec("133.32")]
        lines = svc._lines([_line("A", 3, 33.33, 999), _line("B", 4, 33.33, 999)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("263.33"))
        assert rec.costs == [dec("99.99"), dec("133.34")]
        assert rec.warnings == []

    def test_rounding_no_line_can_take_is_a_warning(self):
        # R1-H3: 0.03 can't come to 0.01 without a line going below zero.
        lines = svc._lines([_line(f"x{i}", None, None, 0.01) for i in range(3)])
        rec = svc.reconcile(lines, subtotal=None, tax=None, total=dec("0.01"))
        assert rec.costs == [dec("0.01")] * 3
        assert len(rec.warnings) == 1
        assert "(+0.02)" in rec.warnings[0]

    def test_the_rounding_can_land_on_a_discount(self):
        # F-1: the service line's own figures pin it, so the discount takes the cent.
        lines = svc._lines(
            [_line("Service", 1, 41.8, 50.16), _line("Discount", None, None, -46.37)]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("0.63"), total=dec("3.79"))
        assert rec.costs == [dec("41.80"), dec("-38.64")]

    def test_rounding_no_scaled_line_can_take_goes_to_another(self):
        # The two scaled lines are a cent each; the 0.03 the per-line tax
        # rounding left goes to the line its own figures pinned instead.
        lines = svc._lines(
            [
                _line("Service", 1, 100, 115),
                _line("A", None, None, 0.01),
                _line("B", None, None, 0.01),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("15.03"), total=dec("115.02"))
        assert rec.costs == [dec("99.97"), dec("0.01"), dec("0.01")]
        assert rec.warnings == []

    def test_rows_scaled_beside_rows_that_show_their_tax_still_warn(self):
        # R1-M5: two rows show 15 % on top; three don't say, and two of those
        # are exempt. Taking the tax off those three in proportion is a guess.
        lines = svc._lines(
            [
                _line("A", 1, 100, 115),
                _line("B", 1, 100, 115),
                _line("Taxed", None, None, 11.5),
                _line("Exempt", None, None, 2),
                _line("Exempt", None, None, 2),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("31.5"), total=dec("245.5"))
        assert sum(c for c in rec.costs if c is not None) + dec("31.5") == dec("245.5")
        assert len(rec.warnings) == 1
        assert "in proportion" in rec.warnings[0]

    def test_pinned_lines_that_cancel_out_set_no_rate(self):
        # A charge and its goodwill reversal: their tax sums to nothing, so
        # they say nothing about the rate of the lines scaled beside them.
        lines = svc._lines(
            [
                _line("Service", 1, 100, 115),
                _line("Goodwill", 1, -100, -115),
                _line("X", None, None, 11.5),
                _line("Y", None, None, 2),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("1.76"), total=dec("13.5"))
        assert sum(c for c in rec.costs if c is not None) + dec("1.76") == dec("13.5")
        assert any("in proportion" in w for w in rec.warnings)

    def test_lines_that_nearly_cancel_out_are_not_blown_up(self):
        # F-7: the exact line's rounding left 9.01 for two lines that come to
        # 0.01 between them: 901 times their size. They're scaled like every
        # line instead, the rounding on the largest; one rate, nothing guessed.
        lines = svc._lines(
            [
                _line("Service", 1, 9991, 11500),
                _line("Part", None, None, 50),
                _line("Discount", None, None, -49.99),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("1500"), total=dec("11500.01"))
        assert rec.costs == [dec("10000.00"), dec("43.48"), dec("-43.47")]
        assert rec.warnings == []

    def test_lines_that_nearly_cancel_out_are_not_doubled(self):
        # Two cents left for lines that come to a cent: each would double.
        lines = svc._lines(
            [
                _line("Service", 1, 1000, 1150),
                _line("Part", None, None, 50),
                _line("Discount", None, None, -49.99),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("149.99"), total=dec("1150.01"))
        assert rec.costs == [dec("1000.01"), dec("43.48"), dec("-43.47")]

    def test_the_rest_doesnt_take_a_line_past_its_size(self):
        # Codex W6 R2-M1: the cent left after three 1.01s goes to the largest
        # line, not onto one of them as 1.02.
        lines = svc._lines(
            [
                _line("Service", 1, 1000, 1150),
                _line("A", None, None, 1),
                _line("B", None, None, 1),
                _line("C", None, None, 1),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("149.96"), total=dec("1153.00"))
        assert rec.costs == [dec("1000.01"), dec("1.01"), dec("1.01"), dec("1.01")]

    def test_the_rest_lands_on_a_line_a_cent_within_its_size(self):
        # Three exempt 1.00s share 3.01: the cent stays with them, as 1.01.
        lines = svc._lines(
            [
                _line("Service", 1, 1000, 1150),
                _line("A", None, None, 1),
                _line("B", None, None, 1),
                _line("C", None, None, 1),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("149.99"), total=dec("1153.00"))
        assert rec.costs == [dec("1000.00"), dec("1.01"), dec("1.00"), dec("1.00")]

    def test_exempt_lines_a_cent_over_after_rounding_are_kept(self):
        # Codex W5-H3: 1.0133 and 0.5067 round to 1.01 and 0.51, a cent each.
        lines = svc._lines(
            [
                _line("Service", 1, 1000, 1150),
                _line("Exempt", None, None, 1),
                _line("Exempt", None, None, 0.5),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("149.98"), total=dec("1151.50"))
        assert rec.costs == [dec("1000.00"), dec("1.01"), dec("0.51")]

    @pytest.mark.parametrize("price", [999.5, 999.99])
    def test_lines_that_cancel_out_exactly_take_none_of_the_rounding(self, price: float):
        # Fable W5 F-7, W7 F-2: nothing to share among them, so the exact
        # line's rounding goes to the largest line, not to one of the two, a
        # cent of it neither.
        lines = svc._lines(
            [
                _line("Service", 1, price, 1150),
                _line("Sundries", None, None, 2),
                _line("Reversal", None, None, -2),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("150"), total=dec("1150"))
        assert rec.costs == [dec("1000.00"), dec("1.74"), dec("-1.74")]

    def test_a_discount_among_the_lines_shares_the_rounding(self):
        # Rounded down, a discount's share is a cent more off: 43.475 and
        # -8.695 come to 43.47 and -8.70, and the cent left goes to the part.
        lines = svc._lines(
            [
                _line("Service", 1, 1000, 1150),
                _line("Part", None, None, 50),
                _line("Discount", None, None, -10),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("155.22"), total=dec("1190"))
        assert rec.costs == [dec("1000.00"), dec("43.48"), dec("-8.70")]

    def test_the_rounding_goes_a_cent_a_line(self):
        # Codex W7 R3-M1: thirty 1.00s share 28.34. The 14 cents their
        # rounding leaves go a cent each to the lines rounded down the most,
        # not all onto one of them as 1.08.
        lines = svc._lines([_line(f"Part {n}", None, None, 1) for n in range(30)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("1.66"), total=dec("30.00"))
        assert rec.costs == [dec("0.95")] * 14 + [dec("0.94")] * 16

    def test_an_exempt_line_left_its_own_size_to_the_cent(self):
        # The exact line's tax rounded a cent the other way: the exempt line
        # keeps its 1.00 and takes the cent, it isn't scaled with the rest.
        lines = svc._lines([_line("Service", 1, 1000, 1150), _line("Exempt", None, None, 1)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("149.99"), total=dec("1151"))
        assert rec.costs == [dec("1000.00"), dec("1.01")]
        assert rec.warnings == []

    @pytest.mark.parametrize(
        ("net", "settled"),
        [
            ("140.01", ["100.01", "-10", "50", None]),
            # It would take each charge below zero: the discount takes it.
            ("-10.50", ["100", "-160.50", "50", None]),
        ],
    )
    def test_the_rest_lands_on_the_largest_line_that_keeps_its_sign(
        self, net: str, settled: list[str | None]
    ):
        costs: list[Decimal | None] = [dec("100"), dec("-10"), dec("50"), None]
        svc._settle(costs, dec(net))
        assert costs == [None if c is None else dec(c) for c in settled]

    def test_an_exempt_line_beside_lines_that_show_their_tax_is_warned_of(self):
        # The first line shows 15 % on top and takes its exact figure; the two
        # that don't say come to less than 15 % between them (one is exempt).
        lines = svc._lines(
            [
                _line("Service", 1, 1000, 1150),
                _line("Exempt", None, None, 1),
                _line("Taxed", None, None, 11.5),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("151.5"), total=dec("1162.5"))
        assert rec.costs[0] == dec("1000.00")
        assert len(rec.warnings) == 1
        assert "in proportion" in rec.warnings[0]

    def test_rounding_never_takes_a_line_below_zero(self):
        lines = svc._lines([_line("A", None, None, 0.01), _line("B", None, None, 0.01)])
        rec = svc.reconcile(lines, subtotal=None, tax=None, total=dec("0.00"))
        assert all(c is not None and c >= 0 for c in rec.costs)

    def test_net_lines_on_a_total_copied_from_the_subtotal_are_kept(self):
        # R2-5: the lines' own figures say they're before tax and add up to the
        # subtotal: the total is the misread, so the lines and the tax stay.
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", 2, 50, 100)])
        rec = svc.reconcile(lines, subtotal=dec("200"), tax=dec("30"), total=dec("200"))
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert rec.tax_amount == dec("30.00")
        assert len(rec.warnings) == 1
        assert "total (200.00) looks misread" in rec.warnings[0]

    def test_net_lines_with_no_subtotal_to_back_them_are_scaled_with_a_warning(self):
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", 2, 50, 100)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("200"))
        assert sum(c for c in rec.costs if c is not None) + dec("30") == dec("200")
        assert len(rec.warnings) == 1
        assert "its total was misread" in rec.warnings[0]

    @pytest.mark.parametrize(
        ("subtotal", "warning"),
        [(None, "in proportion"), ("200", "in proportion"), ("230", "its total was misread")],
    )
    def test_without_quantities_the_subtotal_decides_the_warning(
        self, subtotal: str | None, warning: str
    ):
        # C-M5: no line says which carry tax, so it comes off each in proportion.
        lines = svc._lines([_line("A", None, None, 115), _line("B", None, None, 115)])
        rec = svc.reconcile(
            lines,
            subtotal=dec(subtotal) if subtotal else None,
            tax=dec("30"),
            total=dec("230"),
        )
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert len(rec.warnings) == 1
        assert warning in rec.warnings[0]

    def test_lines_whose_own_figures_carry_the_tax_need_no_warning(self):
        lines = svc._lines([_line("A", 1, 100, 115), _line("B", 2, 50, 115)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("30"), total=dec("230"))
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert rec.warnings == []

    def test_no_total_prices_a_line_from_its_quantity_and_says_so(self):
        # C-M4: a quote with no total and a line with no amount column.
        lines = svc._lines([_line("Labour", 2, 85, None, "labour"), _line("Oil", 1, 40, 40)])
        rec = svc.reconcile(lines, subtotal=None, tax=None, total=None)
        assert rec.costs == [dec("170.00"), dec("40.00")]
        assert len(rec.warnings) == 1
        assert "No total was read" in rec.warnings[0]
        # A job card with no money on it has nothing to check.
        rec = svc.reconcile(
            svc._lines([_line("Road test", 1, None, None)]), subtotal=None, tax=None, total=None
        )
        assert rec.costs == [None]
        assert rec.warnings == []

    def test_net_lines_that_dont_make_the_subtotal_are_still_scaled(self):
        # The lines say they're before tax, but the subtotal backs the total.
        lines = svc._lines([_line("A", 1, 100, 100), _line("B", 2, 50, 100)])
        rec = svc.reconcile(lines, subtotal=dec("170"), tax=dec("30"), total=dec("200"))
        assert rec.costs == [dec("85.00"), dec("85.00")]
        assert len(rec.warnings) == 1
        assert "in proportion" in rec.warnings[0]

    def test_a_tax_not_less_than_the_total_is_a_misread(self):
        # R1-15: the lines stay as read; nothing is turned into a discount.
        raw = {
            "tax_amount": 300,
            "total": 230,
            "line_items": [_line("A", 1, 100, 100), _line("B", 1, 100, 100)],
        }
        draft, warnings = svc.build_draft(raw, vendors=[], today=TODAY)
        assert [line["cost"] for line in draft["line_items"]] == [dec("100.00"), dec("100.00")]
        assert any("not less than the total" in w for w in warnings)
        assert not any("discount" in w for w in warnings)


class TestReconcileFallback:
    def test_a_missed_line_on_a_tax_inclusive_invoice_moves_no_money(self):
        # 3 × 100 before 15 % VAT; the model copied the Total column and missed C.
        lines = svc._lines([_line("A", 1, 100, 115), _line("B", 2, 50, 115)])
        rec = svc.reconcile(lines, subtotal=None, tax=dec("45"), total=dec("345"))
        assert rec.costs == [dec("100.00"), dec("100.00")]
        assert rec.tax_amount == dec("45.00")
        assert "(-100.00)" in rec.warnings[0]

    def test_a_misread_unit_price_falls_back_to_the_amount_less_tax(self):
        lines = svc._lines(
            [_line("A", 1, 100, 115), _line("B", 1, 100, 115), _line("C", 1, 7, 230)]
        )  # C really 200 before tax; one line (D, 100) missed
        rec = svc.reconcile(lines, subtotal=None, tax=dec("75"), total=dec("575"))
        assert rec.costs == [dec("100.00"), dec("100.00"), dec("200.00")]
        assert "(-100.00)" in rec.warnings[0]

    def test_with_no_line_to_tell_the_sum_says_whether_the_amounts_carry_tax(self):
        # 3 × 100 before 15 % VAT; C misread (100 for 115), no quantities printed.
        # 330 is nearer 345 than 330 + 45 is, so the amounts carry the tax.
        lines = svc._lines(
            [_line("A", None, None, 115), _line("B", None, None, 115), _line("C", None, None, 100)]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=dec("45"), total=dec("345"))
        assert rec.costs == [dec("100.00"), dec("100.00"), dec("86.96")]
        assert len(rec.warnings) == 1


class TestDraft:
    def test_visit_fields(self):
        draft, _ = svc.build_draft(TAX_INCLUSIVE, vendors=VENDORS, today=TODAY)
        assert draft["date"] == date(2025, 11, 19)
        assert draft["odometer_km"] == dec("112625")
        assert draft["vendor_id"] == 1
        assert draft["currency"] == "ZAR"
        assert draft["total"] == dec("17710.97")
        assert draft["invoice_number"] == "INV18499"
        assert draft["notes"] is None

    def test_line_notes_carry_kind_and_a_quantity_that_agrees(self):
        draft, _ = svc.build_draft(TAX_INCLUSIVE, vendors=VENDORS, today=TODAY)
        notes = [line["notes"] for line in draft["line_items"]]
        assert notes[0] == "Labour"
        assert notes[1] == "Part, 6 × 160.00"

    @pytest.mark.parametrize("unit", ["km", "KM", "Km.", "kilometres", "км", None])
    def test_a_distance_odometer(self, unit: str | None):
        draft, warnings = svc.build_draft(
            {"odometer": "112 625", "odometer_unit": unit}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] == dec("112625")
        assert draft["engine_hours"] is None

    @pytest.mark.parametrize("unit", ["h", "hours", "Hrs", "ч"])
    def test_an_hour_meter_is_engine_hours_not_km(self, unit: str):
        draft, _ = svc.build_draft(
            {"odometer": "1250.5", "odometer_unit": unit}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] is None
        assert draft["engine_hours"] == dec("1250.5")

    def test_an_hour_meter_keeps_its_fraction(self):
        # C-H6: three digits after the point are tenths and more, not thousands.
        draft, _ = svc.build_draft(
            {"odometer": "112.625", "odometer_unit": "h"}, vendors=[], today=TODAY
        )
        assert draft["engine_hours"] == dec("112.6")
        draft, _ = svc.build_draft(
            {"odometer": "1,250", "odometer_unit": "h"}, vendors=[], today=TODAY
        )
        assert draft["engine_hours"] == dec("1250.0")

    @pytest.mark.parametrize("printed", ["112,625", "112.625", "1,234"])
    def test_an_hour_meter_either_reading_could_fit_says_so(self, printed: str):
        # R1-H6: one separator before three digits is a thousand or a fraction.
        _, warnings = svc.build_draft(
            {"odometer": printed, "odometer_unit": "h"}, vendors=[], today=TODAY
        )
        assert any("hour meter" in w and repr(printed) in w for w in warnings)

    @pytest.mark.parametrize(
        ("printed", "hours"),
        [("1,234.5", "1234.5"), ("1234,567", "1234.6"), ("1 112,625", "1112.6")],
    )
    def test_an_hour_meter_only_one_reading_fits_says_nothing(self, printed: str, hours: str):
        draft, warnings = svc.build_draft(
            {"odometer": printed, "odometer_unit": "h"}, vendors=[], today=TODAY
        )
        assert draft["engine_hours"] == dec(hours)
        assert warnings == ["No lines were read from the invoice."]

    @pytest.mark.parametrize("unit", ["h", "km"])
    @pytest.mark.parametrize(
        "printed",
        [
            "-1200",
            -1200,
            "(1200)",
            "Odo: -1200",
            "1200-",
            "KM-1200-",
            "KM -1200",
            "Odometer -1200 km",
            "\u22121200",
            "\u20131200",
            ".1200",
            "Odo .1200",
            "Odometer \u2212 1200 km",
            " - 1200",
            "1200- km",  # Codex W7 R3-H3: any dash after it
            "112625-km",
        ],
    )
    def test_a_signed_reading_is_a_misread(self, printed: Any, unit: str):
        # R2-M1: a reading has no sign; only a label's dash ("KM-112625") is allowed.
        draft, warnings = svc.build_draft(
            {"odometer": printed, "odometer_unit": unit}, vendors=[], today=TODAY
        )
        assert (draft["odometer_km"], draft["engine_hours"]) == (None, None)
        assert f"Could not read the odometer {str(printed).strip()!r}." in warnings

    @pytest.mark.parametrize("unit", ["min", "mm", "kg", "hl"])
    def test_a_unit_that_only_starts_like_one_is_not_one(self, unit: str):
        draft, warnings = svc.build_draft(
            {"odometer": "1250", "odometer_unit": unit}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] is None
        assert draft["engine_hours"] is None
        assert any("unit" in w for w in warnings)

    @pytest.mark.parametrize("unit", ["mi", "miles", "Mile", "mls"])
    def test_miles_spelled_out(self, unit: str):
        draft, _ = svc.build_draft(
            {"odometer": "10000", "odometer_unit": unit}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] == dec("16093")

    @pytest.mark.parametrize(
        "printed",
        [
            "KM-112625",
            "KM- 112625",
            "KM - 112625",
            "km\u2013112625",
            "Kms: \u2013 112625",
            "ODO....112625",
            # Fable W7 F-4: a label ending in a bracket, a full stop or a sign.
            "Odometer (km) - 112625",
            "Mileage [km] - 112625",
            "Odo. - 112625",
            "ODO # - 112625",
            "Odometer = - 112625",
        ],
    )
    def test_a_label_stuck_to_the_reading_is_no_minus_sign(self, printed: str):
        # F-4: the label's dash, glued to the label or standing on its own; one
        # glued to the number is a minus (above).
        draft, warnings = svc.build_draft(
            {"odometer": printed, "odometer_unit": "km"}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] == dec("112625")
        assert warnings == ["No lines were read from the invoice."]

    @pytest.mark.parametrize("unit", ["km", "parsecs"])
    def test_a_zero_odometer_is_no_reading(self, unit: str):
        # What a model writes when the invoice has none: not 0 km, and no
        # question about a unit for a reading that isn't there.
        draft, warnings = svc.build_draft(
            {"odometer": "0", "odometer_unit": unit}, vendors=[], today=TODAY
        )
        assert (draft["odometer_km"], draft["engine_hours"]) == (None, None)
        assert warnings == ["No lines were read from the invoice."]

    def test_a_printed_odometer_that_reads_as_nothing_is_a_warning(self):
        draft, warnings = svc.build_draft(
            {"odometer": "n/a", "odometer_unit": "km"}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] is None
        assert "Could not read the odometer 'n/a'." in warnings

    def test_an_invoice_in_another_currency_says_its_amounts_are_not_converted(self):
        # C-H4: a ZAR invoice on a dollar page fills rand amounts as they are.
        draft, warnings = svc.build_draft(
            TAX_INCLUSIVE, vendors=VENDORS, today=TODAY, currency_code="USD"
        )
        assert draft["tax_amount"] == dec("2310.13")
        assert len(warnings) == 1
        assert "ZAR" in warnings[0] and "USD" in warnings[0]
        # The same currency, or one the model didn't name as a code, is no warning.
        _, warnings = svc.build_draft(
            TAX_INCLUSIVE, vendors=VENDORS, today=TODAY, currency_code="zar"
        )
        assert warnings == []
        _, warnings = svc.build_draft(
            dict(TAX_INCLUSIVE, currency="R"), vendors=VENDORS, today=TODAY, currency_code="USD"
        )
        assert warnings == []

    @pytest.mark.parametrize("word", ["Rand", "Dollars", "South African Rand"])
    def test_a_currency_word_is_not_a_code(self, word: str):
        # F-5: not "RAN", "DOL" or "SOU".
        draft, warnings = svc.build_draft(
            dict(TAX_INCLUSIVE, currency=word), vendors=VENDORS, today=TODAY, currency_code="ZAR"
        )
        assert draft["currency"] is None
        assert not any("not converted" in w for w in warnings)

    def test_an_odometer_in_a_unit_it_cannot_tell_is_left_out(self):
        draft, warnings = svc.build_draft(
            {"odometer": "1250", "odometer_unit": "Std"}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] is None
        assert draft["engine_hours"] is None
        assert any("unit" in w for w in warnings)

    def test_miles_are_converted(self):
        draft, _ = svc.build_draft(
            {"odometer": 10000, "odometer_unit": "mi", "line_items": []}, vendors=[], today=TODAY
        )
        assert draft["odometer_km"] == dec("16093")

    def test_nothing_read_is_a_warning_not_an_error(self):
        draft, warnings = svc.build_draft({}, vendors=[], today=TODAY)
        assert draft["line_items"] == []
        assert "No lines were read from the invoice." in warnings

    def test_long_descriptions_fit_the_column(self):
        draft, _ = svc.build_draft(
            {"line_items": [_line("x" * 500, 1, 1, 1)], "total": 1}, vendors=[], today=TODAY
        )
        assert len(draft["line_items"][0]["description"]) == svc.DESCRIPTION_MAX


class TestLayoutText:
    @staticmethod
    def _table_pdf() -> bytes:
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((40, 100), "1", fontsize=10)
        page.insert_text((80, 100), "Water Pump", fontsize=10)
        page.insert_text((300, 100), "R2 795.50", fontsize=10)
        page.insert_text((450, 100), "R3 214.82", fontsize=10)
        page.insert_text((40, 120), "6", fontsize=10)
        page.insert_text((80, 120), "Spark plug", fontsize=10)
        page.insert_text((300, 120), "R273.70", fontsize=10)
        doc.new_page()  # a blank page: no text, no image
        doc.new_page().insert_text((40, 100), "Thank you", fontsize=10)
        scan = doc.new_page()  # a scan: an image, no text layer
        scan.insert_image(scan.rect, stream=_png(), keep_proportion=False)
        data = doc.tobytes()
        doc.close()
        return data

    async def test_a_table_row_stays_on_one_line(self):
        layout = await document_images.pdf_layout_pages(self._table_pdf(), max_pages=4)
        assert layout.pages[0].text.splitlines() == [
            "1  |  Water Pump  |  R2 795.50  |  R3 214.82",
            "6  |  Spark plug  |  R273.70",
        ]

    async def test_a_page_each_and_none_past_the_limit(self):
        layout = await document_images.pdf_layout_pages(self._table_pdf(), max_pages=4)
        assert [p.text for p in layout.pages[1:]] == ["", "Thank you", ""]
        # The pages past the limit are counted, not read.
        layout = await document_images.pdf_layout_pages(self._table_pdf(), max_pages=2)
        assert (len(layout.pages), layout.page_count) == (2, 4)

    async def test_a_page_says_how_much_of_it_images_cover(self):
        # A blank page isn't a scan, nor is a logo; a page-sized image may be.
        pdf = pymupdf.open(stream=self._table_pdf(), filetype="pdf")
        png = _png()
        pdf[2].insert_image(pymupdf.Rect(400, 20, 460, 60), stream=_png((60, 40)))
        # Half off the page: only what's on it counts.
        half = pdf.new_page()
        width, height = half.rect.width, half.rect.height
        half.insert_image(
            pymupdf.Rect(width / 2, 0, width * 1.5, height), stream=png, keep_proportion=False
        )
        # Two images over each other cover the page once; one wholly below
        # the page, none of it.
        twice = pdf.new_page()
        width, height = twice.rect.width, twice.rect.height
        for _ in range(2):
            banner = pymupdf.Rect(0, 0, width, height * 0.12)
            twice.insert_image(banner, stream=png, keep_proportion=False)
        below = pymupdf.Rect(0, height + 50, width, height + 150)
        twice.insert_image(below, stream=png, keep_proportion=False)
        # A page turned on its side: the image is where it's shown.
        turned = pdf.new_page()
        width, height = turned.rect.width, turned.rect.height
        bottom = pymupdf.Rect(0, height * 0.72, width, height)
        turned.insert_image(bottom, stream=png, keep_proportion=False)
        turned.set_rotation(90)
        layout = await document_images.pdf_layout_pages(pdf.tobytes(), max_pages=7)
        pdf.close()
        covers = [document_images.image_cover(p.images, p.area) for p in layout.pages]
        assert covers[:2] == [0, 0]
        assert 0 < covers[2] < 0.01
        assert covers[3:] == [1, pytest.approx(0.5), pytest.approx(0.12), pytest.approx(0.28)]
        # The one picture wherever it's shown is the one picture; the
        # picture off the page isn't shown at all.
        assert len({image.picture for p in layout.pages[2:] for image in p.images}) == 2
        assert len(layout.pages[5].images) == 2

    async def test_a_picture_is_told_apart_without_decoding_it(self, pdf_jobs_in_thread: None):
        # Fable W7 F-1: hashing an image decodes it, every time it's drawn: a
        # small PDF drawing a huge one over and over held the one PDF reader
        # for minutes. What a picture is comes from what its stream says.
        pdf = pymupdf.open()
        page = pdf.new_page()
        for where, picture in [
            ((10, 10, 50, 40), _png()),
            ((100, 100, 300, 250), _png()),
            # Stored as big, but turned on its side; and as wide and high, but
            # stored compressed.
            ((10, 400, 40, 440), _png((30, 40))),
            ((100, 400, 140, 430), _noise_jpeg()),
        ]:
            page.insert_image(pymupdf.Rect(where), stream=picture)
        plain = pymupdf.Page.get_image_info

        def _undecoded(page: pymupdf.Page, hashes: bool = False, xrefs: bool = False) -> list:
            assert not (hashes or xrefs), "that decodes every image drawn"
            return plain(page)

        with patch.object(pymupdf.Page, "get_image_info", _undecoded):
            layout = await document_images.pdf_layout_pages(pdf.tobytes(), max_pages=1)
        pdf.close()
        pictures = [image.picture for image in layout.pages[0].images]
        assert pictures[0] == pictures[1]
        assert len({pictures[0], pictures[2], pictures[3]}) == 3

    def test_many_images_stacked_cover_no_more_than_the_box_round_them(self):
        # Fable W7 F-10: summed, 101 stacked 70 pt squares came to 98 % of the
        # page; they cover what the box round them all does, at most.
        square = document_images.PageImage((40, 30, 3657), (100.0, 100.0, 170.0, 170.0))
        images = [square] * (document_images.MAX_UNION_BOXES + 1)
        assert document_images.image_cover(images, 595 * 842) == pytest.approx(
            70 * 70 / (595 * 842)
        )

    async def test_many_images_are_summed_not_merged(self):
        # Past the cap the exact union isn't worked out: it's quadratic in the
        # images, and the PDF reader is one thread.
        pdf = pymupdf.open()
        page = pdf.new_page()
        png = _png()
        tiles = document_images.MAX_UNION_BOXES + 1
        for n in range(tiles):
            page.insert_image(
                pymupdf.Rect(n * 5, 0, n * 5 + 5, 10), stream=png, keep_proportion=False
            )
        layout = await document_images.pdf_layout_pages(pdf.tobytes(), max_pages=1)
        pdf.close()
        only = layout.pages[0]
        with patch.object(document_images, "_union_area", side_effect=AssertionError):
            cover = document_images.image_cover(only.images, only.area)
        assert cover == pytest.approx(tiles * 50 / only.area)

    async def test_one_page_renders_as_it_does_among_the_rest(self):
        pdf = self._table_pdf()
        every = await document_images.render_pdf_pages(pdf, max_pages=4)
        assert await document_images.render_pdf_pages(pdf, max_pages=4, only_page=2) == [every[2]]
        assert every[2] not in (every[0], every[1])


class TestUnreadablePdf:
    """The text layer won't read, so the invoice is OCR'd; then the PDF reader
    dies counting the pages (a crash, its memory cap)."""

    async def test_the_ocr_stands_with_the_page_count_unknown(self):
        unreadable = document_images.PdfUnreadableError("The PDF reader stopped on this file")
        with (
            patch.object(svc, "pdf_layout_pages", side_effect=unreadable),
            patch.object(svc, "_ocr", return_value="Water Pump  795.50"),
            patch.object(svc, "pdf_page_count", side_effect=unreadable),
        ):
            read = await svc._pdf_text(b"%PDF-1.7", "invoice.pdf", "application/pdf")
        assert (read.text, read.source, read.page_count) == ("Water Pump  795.50", "ocr", None)

    async def test_a_busy_reader_is_still_busy(self):
        unreadable = document_images.PdfUnreadableError("The PDF reader stopped on this file")
        busy = document_images.PdfBusyError("Another document is still being read.")
        with (
            patch.object(svc, "pdf_layout_pages", side_effect=unreadable),
            patch.object(svc, "_ocr", return_value="Water Pump  795.50"),
            patch.object(svc, "pdf_page_count", side_effect=busy),
            pytest.raises(document_images.PdfBusyError),
        ):
            await svc._pdf_text(b"%PDF-1.7", "invoice.pdf", "application/pdf")


class TestPrompt:
    def test_a_line_s_amount_is_asked_for_as_printed(self):
        # Wave 8 smoke test: asked for each line "BEFORE tax" on an invoice
        # whose one amount column carries the VAT, a reasoning model (qwen3)
        # argued with "copy what is printed" until it ran out of tokens.
        # ``reconcile`` takes the tax out; the model copies what's printed.
        system = prompt_for(svc.KIND).system
        assert "the line's amount as printed" in system
        assert "BEFORE tax" not in system


class TestMonthFirst:
    def test_auth_off_follows_what_the_page_sends(self):
        # No account to read: a dollar page that shows 10/24 reads 05/10 as May 10.
        assert svc.reads_month_first("mdy", "USD", None) is True
        assert svc.reads_month_first("mdy", "usd", None) is True
        assert svc.reads_month_first("dmy", "USD", None) is False
        assert svc.reads_month_first("mdy", "ZAR", None) is False

    def test_the_account_stands_in_for_a_page_that_sent_nothing(self):
        us = User(date_format="mdy", language="en", currency_code="USD")
        za = User(date_format="mdy", language="en", currency_code="ZAR")
        german = User(date_format="mdy", language="de", currency_code="USD")
        assert svc.reads_month_first(None, None, us) is True
        assert svc.reads_month_first(None, None, za) is False
        # A German page shows day-first dates whatever the setting says.
        assert svc.reads_month_first(None, None, german) is False
        # What the page sends wins over the account.
        assert svc.reads_month_first("dmy", None, us) is False

    def test_ambiguous_dates_today_default_to_the_household_day(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        # Two days past the household's today is a date, not a misread; the
        # server's own clock (UTC, years behind here) would refuse it.
        monkeypatch.setattr(svc, "household_today", lambda: date(2030, 1, 10))
        assert svc.parse_date("2030-01-12") == date(2030, 1, 12)


class TestDiscounts:
    def test_a_discount_under_an_item_comes_off_that_item(self):
        lines = svc._lines(
            [
                _line("Brake pads", 1, 1200, 1200),
                _line("Less 10% on pads", 1, -120, -120, "other"),
                _line("Fit pads", 1, 300, 300, "labour"),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=None, total=dec("1380"))
        folded = svc.fold_discounts(lines, rec.costs)
        assert [line.description for line in folded.lines] == ["Brake pads", "Fit pads"]
        assert folded.costs == [dec("1080.00"), dec("300.00")]
        assert folded.discounts == [dec("120.00"), dec("0")]
        assert folded.warnings == []

    def test_a_discount_at_the_end_comes_off_every_line_in_proportion(self):
        lines = svc._lines(
            [
                _line("Service", 1, 300, 300, "labour"),
                _line("Oil", 1, 100, 100),
                _line("Loyalty discount", None, None, -40, "other"),
            ]
        )
        rec = svc.reconcile(lines, subtotal=None, tax=None, total=dec("360"))
        folded = svc.fold_discounts(lines, rec.costs)
        assert folded.costs == [dec("270.00"), dec("90.00")]
        assert sum(c for c in folded.costs if c is not None) == dec("360")
        assert "Loyalty discount" in folded.warnings[0]

    def test_rounding_lands_on_the_largest_line(self):
        lines = svc._lines([_line(n, 1, 10, 10) for n in "ABC"] + [_line("D", None, None, -10)])
        rec = svc.reconcile(lines, subtotal=None, tax=None, total=dec("20"))
        folded = svc.fold_discounts(lines, rec.costs)
        assert sum(c for c in folded.costs if c is not None) == dec("20.00")
        assert all(c is not None and c >= 0 for c in folded.costs)

    def test_a_small_discount_never_makes_a_line_negative(self):
        # C-H2: 0.02 off five 0.01 lines: every share rounds to 0.00.
        lines = svc._lines(
            [_line(n, 1, 0.01, 0.01) for n in "ABCDE"] + [_line("Off", None, None, -0.02)]
        )
        folded = svc.fold_discounts(lines, [dec("0.01")] * 5 + [dec("-0.02")])
        assert all(c is not None and c >= 0 for c in folded.costs)
        assert sum(c for c in folded.costs if c is not None) == dec("0.03")
        assert sum(folded.discounts) == dec("0.02")

    def test_a_discount_never_raises_a_line(self):
        # 0.02 off four 1.00 lines: each share of 0.005 rounds up to 0.01, and
        # taking the 0.02 over-count back off one line would raise it to 1.01.
        lines = svc._lines([_line(n, 1, 1, 1) for n in "ABCD"] + [_line("Off", None, None, -0.02)])
        folded = svc.fold_discounts(lines, [dec("1.00")] * 4 + [dec("-0.02")])
        assert all(c is not None and c <= dec("1.00") for c in folded.costs)
        assert sum(c for c in folded.costs if c is not None) == dec("3.98")

    def test_the_rounding_cents_go_where_the_share_was_rounded_down_most(self):
        # Exact shares 0.0833 and 0.0167: the smaller line was rounded down further.
        lines = svc._lines(
            [_line("A", 1, 5, 5), _line("B", 1, 1, 1), _line("Off", None, None, -0.10)]
        )
        folded = svc.fold_discounts(lines, [dec("5.00"), dec("1.00"), dec("-0.10")])
        assert folded.costs == [dec("4.92"), dec("0.98")]

    def test_a_discount_bigger_than_the_lines_is_left_out_with_a_warning(self):
        lines = svc._lines([_line("A", 1, 10, 10), _line("Credit", None, None, -50)])
        folded = svc.fold_discounts(lines, [dec("10"), dec("-50")])
        assert folded.costs == [dec("10")]
        assert "left out" in folded.warnings[0]

    def test_no_draft_line_is_negative(self):
        raw = {
            "total": 1380,
            "line_items": [
                _line("Brake pads", 1, 1200, 1200),
                _line("Less 10% on pads", 1, -120, -120, "other"),
                _line("Fit pads", 1, 300, 300, "labour"),
            ],
        }
        draft, _ = svc.build_draft(raw, vendors=[], today=TODAY)
        assert [line["cost"] for line in draft["line_items"]] == [dec("1080.00"), dec("300.00")]
        assert draft["line_items"][0]["notes"] == "Part, less 120.00 discount"


class TestFees:
    RAW = {
        "total": 535,
        "line_items": [
            _line("Major service", 1, 400, 400, "labour"),
            _line("Oil filter", 1, 100, 100),
            _line("Environmental levy", 1, 25, 25, "fee"),
            _line("Waste disposal", 1, 10, 10, "fee"),
        ],
    }

    def test_fee_lines_go_to_misc_fees(self):
        draft, warnings = svc.build_draft(self.RAW, vendors=[], today=TODAY)
        assert warnings == []
        assert [line["description"] for line in draft["line_items"]] == [
            "Major service",
            "Oil filter",
        ]
        assert draft["misc_fees"] == dec("35.00")
        assert [line["description"] for line in draft["fee_lines"]] == [
            "Environmental levy",
            "Waste disposal",
        ]

    def test_an_invoice_of_only_fees_keeps_them_as_lines(self):
        raw = {"total": 25, "line_items": [_line("Call-out fee", 1, 25, 25, "fee")]}
        draft, _ = svc.build_draft(raw, vendors=[], today=TODAY)
        assert [line["description"] for line in draft["line_items"]] == ["Call-out fee"]
        assert draft["misc_fees"] is None
        assert draft["fee_lines"] == []

    def test_no_fee_lines_leaves_misc_fees_alone(self):
        draft, _ = svc.build_draft(TAX_INCLUSIVE, vendors=VENDORS, today=TODAY)
        assert draft["misc_fees"] is None
        assert draft["fee_lines"] == []
