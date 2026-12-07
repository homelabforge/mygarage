"""Read a workshop invoice into a draft service visit (never writes one).

The fuel form reads a fuel slip; this reads the paper a workshop hands over:
a service or tax invoice, a job card, a quote. Two paths, like the document
reader it builds on:

* A PDF with a text layer has its text laid out row by row
  (``document_images.pdf_layout_pages``: PyMuPDF words grouped by line, so a
  table row stays one line with its columns in order) and sent to the text
  model (``llm_model``). A page of it under an image, with next to no text,
  is a scan: OCR'd.
* A photo or scanned PDF is OCR'd (Tesseract keeps a table row on one line)
  and the text goes to the same text model. Measured on a 23-line tax
  invoice: OCR + qwen2.5:7b had the workshop, date, odometer, tax and total
  right and 22 lines exact; gemma3:4b reading the images took the customer
  for the workshop and misread the totals.
* Only when OCR finds no text does the file go to the vision model through
  ``document_reader_service.read_document``.

Both need AI document reading (``llm_document_reading_enabled``) and, for a
model outside the household's network, the person's consent: an invoice
carries a name, an address and a phone number. The route runs the whole read
under ``read_budget``, like every other AI document read.

The model is asked for values as printed. What a small model gets wrong is
which column it copies, so the draft never trusts one column: the lines are
checked against the invoice's own totals (`reconcile`), which says whether
the amounts are before or after tax, and the tax is split back out when the
lines carry it. A draft whose lines don't add up still comes back, with a
warning, for the person to fix before saving.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import chain
from typing import Any, NamedTuple

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.i18n import SUPPORTED_CURRENCIES
from app.models.user import User
from app.models.vendor import Vendor
from app.schemas._money import MONEY_MAX
from app.services import document_reader_service, llm_client
from app.services.document_images import (
    MIN_TEXT_CHARS,
    PageImage,
    PdfBusyError,
    PdfUnreadableError,
    PhotoTooLargeError,
    image_cover,
    is_pdf,
    pdf_layout_pages,
    pdf_page_count,
    to_images,
)
from app.services.document_prompts import prompt_for
from app.services.read_budget import READ_BUDGET_SECONDS, ReadTimedOutError
from app.utils.currency import get_currency_symbol, is_valid_currency_code
from app.utils.date_order import resolve_date_order
from app.utils.household_time import household_today
from app.utils.logging_utils import sanitize_for_log
from app.utils.units import UnitConverter

logger = logging.getLogger(__name__)

KIND = "service_invoice"
#: Enough for a three-page invoice; the rest is terms and banking details.
MAX_TEXT_CHARS = 14_000
#: Less OCR text than this is a photo OCR could not read: try the vision model.
MIN_OCR_CHARS = 150
#: Less text than this on a page of a searchable PDF with an image of its
#: own (not the letterhead every page shows): the page is OCR'd (a scan, a
#: till slip, a photo).
MIN_PAGE_CHARS = 40
#: Such a page that OCR reads no more off is named in a warning when its own
#: images cover this much of it: a till slip does (58 x 80 mm is 7 % of A4),
#: a logo, a signature or a tracking pixel doesn't.
SLIP_COVER = 0.03
#: Under images that cover this much of it, it's a scan: a read that comes to
#: next to nothing but its OCR goes to the vision model.
SCAN_COVER = 0.2
#: The pages read, by text, OCR or the vision model alike.
MAX_PAGES = prompt_for(KIND).max_pages
MAX_LINES = 80
DESCRIPTION_MAX = 200
CENT = Decimal("0.01")

_LINE_KINDS = {"labour", "part", "fee", "other"}
_KIND_ALIASES = {
    "labor": "labour",
    "parts": "part",
    "material": "part",
    "materials": "part",
    "sublet": "other",
}


# --- Values ------------------------------------------------------------------


#: One printed number: digit groups joined by "," or ".", or by a space or an
#: apostrophe before exactly three digits (thousands); or a point with no
#: zero before it (".50"; not the dot of "Rs.500" or the last of a dot
#: leader, "Total.....50.00"). A string holding two ("2 x 45.00",
#: "12 34.00", "1e5", ".5.00") is a misread, not one number.
_NUMBER_TOKEN = re.compile(r"(?<![\w.,])[.,]\d+|\d+(?:(?:[.,]|[\s'’](?=\d{3}(?!\d)))\d+)*")
#: A typeset minus, an en dash, a hyphen: all a "-" to the parser.
_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2212\ufe63\uff0d", "-"))
#: A currency as printed beside a number: "R", "Rs.", "USD", "US$", "€" or none.
_CURRENCY = r"[^\W\d_]{0,3}[^\w\s]?"
#: A minus is the number's own: right before it or its currency ("-50",
#: "R -50", "-R 50"), never a hyphen between two letters ("Non-VAT 50");
#: or right after it, with at most its currency after that ("50.00-",
#: "50.00 - USD", "10,00- EUR"; not "100.00-VAT" or "30-day"); or brackets
#: round it and its currency alone.
_MINUS_BEFORE = re.compile(rf"(?:(?<![^\W\d_])-|-(?![^\W\d_]))\s*{_CURRENCY}\s*$")
_MINUS_AFTER = re.compile(r"\s*-\s*(\S*)\s*")
#: The currencies an invoice prints after a minus: the app's, code or
#: symbol, and as some write them out ("Rs", "Fr.", "руб."); and a credit's CR.
_CURRENCY_WORDS = frozenset(
    word.casefold() for code in SUPPORTED_CURRENCIES for word in (code, get_currency_symbol(code))
) | {"rs", "fr", "sfr", "us$", "руб", "грн", "lei", "tl", "nis", "cr"}
#: A label's dash before a reading: glued to the label ("KM-112625") or on
#: its own after one, whatever it ends in ("Kms: - 112625", "Odometer (km) -
#: 112625", "ODO # - 112625"). One glued to the number ("KM -1200"), or with
#: no label before it (" - 1200"), is a minus.
_LABEL_DASH = re.compile(r"(?:(?<=[^\W\d_])-\s*|(?<=\S)\s+-\s+)$")
_BRACKET_BEFORE = re.compile(rf"\(\s*{_CURRENCY}\s*$")
_BRACKET_AFTER = re.compile(rf"\s*{_CURRENCY}\s*\)")


class _Parsed(NamedTuple):
    number: Decimal
    #: One separator before exactly three digits, and nothing to say which it
    #: is: "1,234" or "112.625", a thousand and more or a fraction.
    ambiguous: bool = False


def _parse(value: Any, *, whole: bool = False, signed: bool = True) -> _Parsed | None:
    """A number the model gave, as a Decimal; "R1 913,00"-style strings too.

    With both separators the last one is the decimal point ("1.234,56",
    "1,234.56"), and so is the one left after a space grouped the thousands
    ("1 913,00"). One used more than once groups thousands ("1.234.567"). One
    used once is the decimal point ("1,5", "181,5"), unless one to three
    digits come before it and three after: "1,234" is a thousand. ``whole``
    is for a reading with no fraction (an odometer), where a lone "." there
    groups them too: "112.625" km. A reading isn't ``signed``: the dash in
    "KM-112625" is the label's, any other sign, or a point before its
    digits, a misread. NaN, an infinity,
    a percentage and anything past what a money column holds (``MONEY_MAX``)
    are misreads, not numbers.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        parsed = _Parsed(Decimal(value))
    elif isinstance(value, float):
        number = Decimal(repr(value))  # "nan" and "inf" too: not finite, below
        if whole and number.as_tuple().exponent == -3 and 1 <= abs(number) < 1000:
            number = number.scaleb(3)
        parsed = _Parsed(number)
    elif isinstance(value, str):
        parsed = _parse_number_text(value, whole=whole, signed=signed)
    else:
        return None
    if parsed is None or not parsed.number.is_finite() or abs(parsed.number) > MONEY_MAX:
        return None
    return None if parsed.number < 0 and not signed else parsed


def _number(value: Any, *, whole: bool = False) -> Decimal | None:
    """``_parse``'s number."""
    return parsed.number if (parsed := _parse(value, whole=whole)) else None


def _minus_after(tail: str) -> bool:
    if (found := _MINUS_AFTER.fullmatch(tail)) is None:
        return False
    word = found[1].rstrip(".,*").casefold()
    return not word or word in _CURRENCY_WORDS


def _parse_number_text(value: str, *, whole: bool, signed: bool) -> _Parsed | None:
    if not signed and "\u2212" in value:
        return None  # a typeset minus is never a reading's label dash
    value = value.translate(_DASHES)
    tokens = list(_NUMBER_TOKEN.finditer(value))
    if len(tokens) != 1:
        return None
    token = tokens[0]
    head, tail = value[: token.start()], value[token.end() :]
    if re.match(r"\s*%", tail) or (not signed and (token[0][0] in ".," or "-" in tail)):
        # A percentage; a reading with a point before it ("Odo .1200") or a
        # dash after it ("1200-", "1200- km").
        return None
    if not signed:
        head = _LABEL_DASH.sub("", head)
    # "85,-" is whole units, not a minus: its tail starts at the comma.
    negative = bool(
        _MINUS_BEFORE.search(head)
        or _minus_after(tail)
        or (_BRACKET_BEFORE.search(head) and _BRACKET_AFTER.match(tail))
    )
    # A space or an apostrophe only ever joins a group of three: it's gone, and
    # what's left before a lone separator then has four digits or more.
    digits = re.sub(r"[\s'’]", "", token[0])
    ambiguous = False
    if "," in digits and "." in digits:
        point = "," if digits.rfind(",") > digits.rfind(".") else "."
        digits = digits.replace("." if point == "," else ",", "").replace(point, ".")
    elif "," in digits or "." in digits:
        sep = "," if "," in digits else "."
        before, _, after = digits.rpartition(sep)
        if digits.count(sep) > 1:
            groups = True
        else:
            ambiguous = len(after) == 3 and len(before) <= 3 and before not in ("", "0")
            groups = ambiguous and (sep == "," or whole)
        digits = digits.replace(sep, "") if groups else digits.replace(sep, ".")
    try:
        number = Decimal(digits)
    except InvalidOperation:
        return None
    return _Parsed(-number if negative else number, ambiguous)


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(CENT, rounding=ROUND_HALF_UP)


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return None


def _fold(text: str) -> str:
    """Casefolded with the accents off: "Décembre", "decembre" and "DÉC." meet."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


#: The months as invoices print them in the app's languages (and Spanish),
#: full, genitive ("3 marca", "3 марта") and abbreviated.
# fmt: off
_MONTH_NAMES: tuple[tuple[str, ...], ...] = (
    ("january", "jan", "janvier", "janv", "januar", "jänner", "gennaio", "gen", "janeiro",
     "enero", "ene", "styczeń", "stycznia", "sty", "januari",
     "январь", "января", "янв", "січень", "січня", "січ"),
    ("february", "feb", "février", "févr", "fév", "februar", "febbraio", "fevereiro",
     "febrero", "luty", "lutego", "lut", "februari",
     "февраль", "февраля", "фев", "лютий", "лютого", "лют"),
    ("march", "mar", "mars", "märz", "mrz", "marzo", "março", "marzec", "marca", "mac",
     "март", "марта", "мар", "березень", "березня", "бер"),
    ("april", "apr", "avril", "avr", "aprile", "abril", "abr", "kwiecień", "kwietnia", "kwi",
     "апрель", "апреля", "апр", "квітень", "квітня", "квіт", "кві"),
    ("may", "mai", "maggio", "mag", "maio", "mayo", "maj", "maja", "mei",
     "май", "мая", "травень", "травня", "трав", "тра"),
    ("june", "jun", "juin", "juni", "giugno", "giu", "junho", "junio", "czerwiec", "czerwca",
     "cze", "июнь", "июня", "июн", "червень", "червня", "черв", "чер"),
    ("july", "jul", "juillet", "juil", "juli", "luglio", "lug", "julho", "julio", "lipiec",
     "lipca", "lip", "julai", "июль", "июля", "июл", "липень", "липня", "лип"),
    ("august", "aug", "août", "agosto", "ago", "sierpień", "sierpnia", "sie", "ogos", "ogo",
     "август", "августа", "авг", "серпень", "серпня", "серп", "сер"),
    ("september", "sep", "sept", "septembre", "settembre", "set", "setembro", "septiembre",
     "wrzesień", "września", "wrz", "сентябрь", "сентября", "сен", "сент",
     "вересень", "вересня", "вер"),
    ("october", "oct", "octobre", "oktober", "okt", "ottobre", "ott", "outubro", "out",
     "octubre", "październik", "października", "paź",
     "октябрь", "октября", "окт", "жовтень", "жовтня", "жовт", "жов"),
    ("november", "nov", "novembre", "novembro", "noviembre", "listopad", "listopada", "lis",
     "ноябрь", "ноября", "ноя", "листопад", "листопада", "лист"),
    ("december", "dec", "décembre", "déc", "dezember", "dez", "dicembre", "dic", "dezembro",
     "diciembre", "grudzień", "grudnia", "gru", "disember", "dis",
     "декабрь", "декабря", "дек", "грудень", "грудня", "груд"),
)
# fmt: on
_MONTHS = {_fold(name): month for month, names in enumerate(_MONTH_NAMES, 1) for name in names}


def _year(value: int, today: date) -> int | None:
    """A printed year: four digits from 1900, or two (this century unless
    that's ahead of next year)."""
    if value >= 1900:
        return value
    if value < 100:
        return 2000 + value if 2000 + value <= today.year + 1 else 1900 + value
    return None


def _date(year: int, month: int, day: int, today: date) -> date | None:
    full = _year(year, today)
    if full is None:
        return None
    try:
        return date(full, month, day)
    except ValueError, OverflowError:  # no such day; a number past any calendar
        return None


class _Found(NamedTuple):
    """A date the text holds. The earliest of the full-year ones is the date;
    a two-digit year is more often a job number ("Job 12-10-56")."""

    two_digit_year: bool
    at: int
    when: date


# One separator throughout: "19.11 2025" isn't a date. A dot may have a
# space after it, as German and Hungarian invoices print it: "19. 11. 2025".
_SEPARATOR = r"(?:(\.) ?|([-/ ]))"
_SAME_SEPARATOR = r"(?(2)\. ?|\3)"
_YEAR_FIRST = re.compile(
    rf"(?<!\d)(\d{{4}}){_SEPARATOR}(\d{{1,2}}){_SAME_SEPARATOR}(\d{{1,2}})(?!\d)"
)
# A lookahead, so candidates overlap: in "10 30 19 11 2025" (OCR lost the
# dots) the time's "30" doesn't eat the date's day.
_DAY_OR_MONTH_FIRST = re.compile(
    rf"(?<!\d)(?=(\d{{1,2}}){_SEPARATOR}(\d{{1,2}}){_SAME_SEPARATOR}(\d{{4}}|\d{{2}})(?!\d))"
)


def _numeric_dates(text: str, month_first: bool, today: date) -> Iterator[_Found]:
    for m in _YEAR_FIRST.finditer(text):
        if found := _date(int(m[1]), int(m[4]), int(m[5]), today):
            yield _Found(False, m.start(), found)
    for m in _DAY_OR_MONTH_FIRST.finditer(text):
        a, b, year = int(m[1]), int(m[4]), int(m[5])
        month, day = (b, a) if a > 12 or (b <= 12 and not month_first) else (a, b)
        if found := _date(year, month, day, today):
            yield _Found(len(m[5]) == 2, m.start(), found)


#: Words and numbers; a clock time is one token, no number: "7:46", "12h03",
#: "14:02:11.25" (not "25:07": 25 is no hour), and a dotted one before am/pm
#: or Uhr ("1.30 pm", "13.30 Uhr"). Without one, "Nov 19.25" is a day and a
#: year; ``_month_name_dates`` reads "7.46 Dec 12, 22" as a time.
_DATE_WORDS = re.compile(
    r"[^\W\d_]+"
    r"|(?<!\d)(?:[01]?\d|2[0-3])[:h][0-5]\d(?::[0-5]\d(?:[.,]\d+)?)?(?!\d)"
    r"|\d{1,2}\.\d{2}(?=\s?(?:[ap]m|uhr)\b)"
    r"|\d+"
)


def _dotted(text: str, tokens: list[tuple[str, int]], pair: list[int]) -> bool:
    """The two numbers at ``pair`` are printed as one, a dot between them, of
    one or two digits and then two: a time ("07.46"), not a day and a year
    ("6.2011")."""
    if len(pair) < 2:
        return False
    (first, at), (second, then) = tokens[pair[0]], tokens[pair[1]]
    return len(first) <= 2 and len(second) == 2 and text[at + len(first) : then] == "."


def _month_name_dates(text: str, today: date) -> Iterator[_Found]:
    """The day and year next to a month name: "19 Nov 2025", "Nov 19, 2025",
    "2025 Nov 19", "7 de mayo de 2026", "1er août 2026". With a day and year
    both of two digits the day comes first: "26 Nov 26". A word that's a month
    in one language and a plain word in another ("out", "set") is passed over
    when no day and year sit next to it: "Date out: 3 Nov 2025"."""
    # A time is one token and no number: "7:46" is neither a day nor a year.
    tokens = [(m[0], m.start()) for m in _DATE_WORDS.finditer(text)]
    words = [word for word, _ in tokens]
    at_months = [i for i, w in enumerate(words) if w in _MONTHS]
    for n, at in enumerate(at_months):
        # Numbers next to this month name, not past the one before or after it.
        start = at_months[n - 1] + 1 if n else 0
        end = at_months[n + 1] if n + 1 < len(at_months) else len(words)
        before = [i for i in range(max(start, at - 2), at) if words[i].isdigit()][-1:]
        if before and re.search(r"\d\.$", text[: tokens[before[0]][1]]):
            before = []  # a dotted time's minutes ("7.46 Dec 12, 22"), no day or year
        after = [i for i in range(at + 1, min(end, at + 4)) if words[i].isdigit()]
        year_first = bool(before) and int(words[before[0]]) > 31  # "2025 Nov 19"
        if before and not year_first and _dotted(text, tokens, after[:2]):
            after = after[2:]  # after the day, a time: "Thu 26 Nov 07.46"
        # (where it starts, the day, the year): before and after the month name
        # both, when both fit; ``parse_date`` ranks them.
        readings: list[tuple[int, int, int]] = []
        if after and year_first:
            readings.append((before[0], after[0], before[0]))
        elif before and after:  # "19 Nov 2025", "26 Nov 26"
            readings.append((before[0], before[0], after[0]))
        if len(after) >= 2:  # "Nov 19, 2025"
            readings.append((at, after[0], after[1]))
        for first, day_at, year_at in readings:
            year = int(words[year_at])
            if found := _date(year, _MONTHS[words[at]], int(words[day_at]), today):
                yield _Found(year < 100, tokens[first][1], found)


def parse_date(value: Any, *, month_first: bool = False, today: date | None = None) -> date | None:
    """A printed date, also behind a label ("Date: 19/11/2025") or with a time
    beside it ("19.11.2025 10.30", "10:30 19.11.2025"). Numeric dates whose order the digits don't
    settle are read day first, or month first when ``month_first``; a date
    more than a week ahead of ``today`` is a misread, not a service."""
    text = _text(value)
    if not text:
        return None
    today = today or household_today()
    text = re.sub(r"\s+", " ", _fold(text)).strip()
    found = [
        f
        for f in chain(_numeric_dates(text, month_first, today), _month_name_dates(text, today))
        if (f.when - today).days <= 7
    ]
    return min(found, key=lambda f: (f.two_digit_year, f.at)).when if found else None


def _normalise_vendor(name: str) -> str:
    name = name.casefold()
    name = re.sub(r"\((pty|pvt)\)", " ", name)
    name = re.sub(r"[^\w\s]", " ", name)
    stop = {"pty", "ltd", "limited", "cc", "inc", "llc", "gmbh", "sarl", "sas", "bv", "co"}
    return " ".join(w for w in name.split() if w not in stop)


def match_vendor(name: str | None, vendors: list[tuple[int, str]]) -> int | None:
    """The address-book vendor this name is, when exactly one fits: the same
    name, or the address book's whole name inside a longer printed one
    ("Foximoto" in "Foximoto Cape Town"). Never the other way round: "Auto
    Service" printed is not "Joe's Auto Service Center"."""
    if not name:
        return None
    wanted = _normalise_vendor(name)
    if len(wanted) < 3:
        return None
    exact = [vid for vid, vname in vendors if _normalise_vendor(vname) == wanted]
    if len(exact) == 1:
        return exact[0]
    padded = f" {wanted} "
    partial = [
        vid
        for vid, vname in vendors
        if (n := _normalise_vendor(vname)) and len(n) >= 4 and f" {n} " in padded
    ]
    return partial[0] if len(partial) == 1 else None


# --- Lines -------------------------------------------------------------------


@dataclass
class DraftLine:
    description: str
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None
    kind: str | None
    cost: Decimal | None = None
    notes: str | None = None

    @property
    def product(self) -> Decimal | None:
        """Quantity × unit price, when both are printed."""
        if self.quantity is None or self.unit_price is None:
            return None
        return self.quantity * self.unit_price


def _kind(value: Any) -> str | None:
    text = (_text(value) or "").casefold()
    text = _KIND_ALIASES.get(text, text)
    return text if text in _LINE_KINDS else None


def _lines(raw: Any) -> list[DraftLine]:
    """The model's lines, with a wrapped description joined to its line and
    the zero lines a job card prints for steps it didn't charge dropped."""
    lines: list[DraftLine] = []
    if not isinstance(raw, list):
        return lines
    for item in raw[: MAX_LINES * 2]:
        if not isinstance(item, dict):
            continue
        description = _text(item.get("description"))
        quantity = _number(item.get("quantity"))
        unit_price = _number(item.get("unit_price"))
        amount = _number(item.get("amount"))
        if not description:
            continue
        if quantity is None and unit_price is None and amount is None and lines:
            # The second line of a description that wrapped.
            lines[-1].description = f"{lines[-1].description} {description}"
            continue
        if (amount is None or amount == 0) and (quantity is None or quantity == 0):
            if not unit_price:
                continue
        lines.append(DraftLine(description, quantity, unit_price, amount, _kind(item.get("kind"))))
    return lines[:MAX_LINES]


def _close(a: Decimal, b: Decimal, lines: int) -> bool:
    """Equal within what a printed invoice can round away: a cent a line, at
    least a rand/dollar (a total rounded to the whole unit)."""
    return abs(a - b) <= max(Decimal(1), CENT * lines)


def _exact(a: Decimal, b: Decimal, lines: int) -> bool:
    """Equal but for a cent a line of rounding."""
    return abs(a - b) <= CENT * lines


@dataclass
class Reconciled:
    costs: list[Decimal | None]
    tax_amount: Decimal | None
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Reading:
    values: list[Decimal | None]
    tax: Decimal | None
    #: The values carry the tax (their sum is the total) rather than being before it.
    gross: bool
    #: How far the reading is from the invoice's total: values (+ tax) - total.
    off: Decimal


def _sum(values: list[Decimal | None]) -> Decimal:
    return sum((v for v in values if v is not None), Decimal(0))


def _mismatch(total: Decimal, off: Decimal) -> str:
    return (
        f"The lines add up to {total + off:.2f} with tax, the invoice says {total:.2f} "
        f"({off:+.2f}). A line was probably misread or missed: check them before saving."
    )


def reconcile(
    lines: list[DraftLine],
    *,
    subtotal: Decimal | None,
    tax: Decimal | None,
    total: Decimal | None,
) -> Reconciled:
    """Each line's cost before tax, and the tax, such that they add up to the
    invoice's total.

    Two readings of the lines: the ``amount`` column as given, and quantity ×
    unit price. Each is before tax (its sum plus the tax is the total) or
    carries the tax (its sum IS the total: each line is scaled back by the
    tax's share). The reading nearest the total wins. Within a cent a line,
    the largest line takes the rounding, so the visit's total stays the
    invoice's to the cent; one further off still comes back, with a warning.

    A tax the model didn't give, where the subtotal is less than the total,
    is trusted only on the lines' word: they add up to the subtotal, or their
    own quantity × unit price shows the tax on top. Lines that add up to the
    total otherwise have no tax, and the warning says to check. Lines whose
    own figures say they're before tax and that add up to the subtotal are
    kept as they are when the total doesn't fit: the total is the misread.
    """
    n = max(len(lines), 1)
    tax = tax if tax and tax > 0 else None
    if total is None and subtotal is not None:
        total = subtotal + (tax or 0)
    if total is None:
        # A quote or job card with no total: nothing to check the lines against.
        costs = _each_line(lines, Decimal(0))
        unchecked = (
            ["No total was read, so the lines could not be checked: check them before saving."]
            if any(c is not None for c in costs)
            else []
        )
        return Reconciled(costs, _money(tax), unchecked)
    amounts = [line.amount for line in lines]
    if tax is not None and tax >= total:
        return Reconciled(
            _each_line(lines, Decimal(0)),
            _money(tax),
            [
                f"The tax ({tax:.2f}) is not less than the total ({total:.2f}), so one of "
                "them was misread: check them before saving."
            ],
        )

    products = [p if (p := line.product) is not None else line.amount for line in lines]
    readings = [amounts, products] if products != amounts else [amounts]
    inferred: Decimal | None = None
    if tax is None and subtotal is not None and 0 < subtotal < total:
        inferred = total - subtotal
        if _tax_vote(lines, inferred / subtotal) is True:
            tax, inferred = inferred, None

    # (tax, carried by the lines), in the order a tie goes.
    options: list[tuple[Decimal | None, bool]] = [(tax, False)]
    if inferred is not None:
        options.append((inferred, False))  # lines that add up to the subtotal
    if tax is not None:
        options.append((tax, True))
    candidates = [
        _Reading(r, t, gross, _sum(r) + (0 if gross else t or 0) - total)
        for t, gross in options
        for r in readings
    ]
    near = [c for c in candidates if _close(c.off, Decimal(0), n)]
    if not near:
        return _line_by_line(lines, total=total, tax=tax)

    best = min(near, key=lambda c: abs(c.off))  # the first of a tie: as given, before tax
    exact = _exact(best.off, Decimal(0), n)
    warnings: list[str] = []
    if not exact:
        warnings.append(_mismatch(total, best.off))
    if best.gross and best.tax is not None:  # a gross reading always has a tax: typing only
        vote = _tax_vote(lines, best.tax / (total - best.tax))
        if vote is False and subtotal is not None and _exact(subtotal, _sum(best.values), n):
            return _misread_total(best.values, tax=best.tax, total=total)
        costs, guessed = _without_tax(best.values, lines, total, best.tax)
        consistent = subtotal is not None and _exact(subtotal + best.tax, total, n)
        if vote is not True and not consistent and (vote is False or subtotal is not None):
            warnings.append(
                f"The lines add up to the total, so the tax ({best.tax:.2f}) was taken out of "
                "each. If the invoice prints them before tax, its total was misread: check "
                "the lines before saving."
            )
        elif guessed:
            warnings.append(
                f"The lines carry the tax ({best.tax:.2f}), so it was taken out of each in "
                "proportion. If some lines are tax-free or taxed at another rate, adjust their "
                "costs before saving."
            )
    else:
        costs = [_money(v) for v in best.values]
        if exact:
            _settle(costs, total - (best.tax or 0))
    # Close enough to settle, but no line could take the rest without going
    # below zero (three 0.01 lines and a total of 0.01).
    if exact and (
        off := (_sum(costs) + (_money(best.tax) or 0) - total).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
    ):
        warnings.append(_mismatch(total, off))
    if inferred is not None and best.tax is None:
        warnings.append(
            f"No tax was read, but the subtotal ({subtotal:.2f}) is less than the total "
            f"({total:.2f}): if the invoice has tax, add it before saving."
        )
    return Reconciled(costs, _money(best.tax), warnings)


def _misread_total(values: list[Decimal | None], *, tax: Decimal, total: Decimal) -> Reconciled:
    """Lines before tax that add up to the subtotal, with a total that's only
    their sum: the total was copied from the subtotal. The lines and the tax
    stay; the visit comes to more than the total read."""
    costs = [_money(v) for v in values]
    return Reconciled(
        costs,
        _money(tax),
        [
            f"The lines add up to the subtotal and are before tax, so the invoice's total "
            f"({total:.2f}) looks misread: with the tax ({tax:.2f}) they come to "
            f"{_sum(costs) + tax:.2f}. Check the total before saving."
        ],
    )


def _settle(costs: list[Decimal | None], net: Decimal) -> None:
    """Put what the costs are short of (or over) ``net`` on the largest line
    that can take it, so they add up to it to the cent. A line keeps its
    sign: a charge never goes below zero, a discount never above. When none
    can take it, it's left, and ``reconcile`` says the lines don't add up."""
    rest = (net - _sum(costs)).quantize(CENT, rounding=ROUND_HALF_UP)
    if not rest:
        return
    fits = {i: c for i, c in enumerate(costs) if c is not None and (c + rest < 0) == (c < 0)}
    if fits:
        target = max(fits, key=fits.__getitem__)
        costs[target] = fits[target] + rest


def _line_by_line(lines: list[DraftLine], *, total: Decimal, tax: Decimal | None) -> Reconciled:
    """Nothing adds up: a line was misread or dropped. Each line on its own
    then: before tax (taken out at the invoice's rate when the amounts carry
    it), or quantity × unit price where that agrees. No line absorbs
    another's difference; the warning says how far off the total is."""
    rate = Decimal(0)
    if tax:
        rate = tax / (total - tax)
        carries = _tax_vote(lines, rate)
        if carries is None:
            # No line tells: whichever reading of the sum is nearer the total.
            amounts = _sum([line.amount for line in lines])
            carries = abs(amounts - total) < abs(amounts + tax - total)
        if not carries:
            rate = Decimal(0)
    costs = _each_line(lines, rate)
    off = _sum(costs) + (tax or 0) - total
    return Reconciled(costs, _money(tax), [_mismatch(total, off)])


def _each_line(lines: list[DraftLine], rate: Decimal) -> list[Decimal | None]:
    costs: list[Decimal | None] = []
    for line in lines:
        base = line.amount / (1 + rate) if line.amount is not None else None
        product = line.product
        if base is None:
            costs.append(_money(product))
        elif product is not None and abs(product - base) <= abs(base) * Decimal("0.01") + CENT:
            costs.append(_money(product))
        else:
            costs.append(_money(base))
    return costs


def _tax_vote(lines: list[DraftLine], rate: Decimal) -> bool | None:
    """What the lines whose quantity × unit price is printed say about the
    ``amount`` column: True when most carry the tax (amount ≈ product with
    tax), False when most don't (amount ≈ product), None when none tell."""
    net = gross = 0
    for line in lines:
        product = line.product
        if line.amount is None or not product:
            continue
        if abs(line.amount - product) <= abs(product) * Decimal("0.01") + CENT:
            net += 1
        elif abs(line.amount - product * (1 + rate)) <= abs(product) * Decimal("0.01") + CENT:
            gross += 1
    if net == gross:
        return None
    return gross > net


def _without_tax(
    reading: list[Decimal | None], lines: list[DraftLine], total: Decimal, tax: Decimal
) -> tuple[list[Decimal | None], bool]:
    """Tax-inclusive line amounts → before tax, summing to ``total - tax``,
    and whether that's a guess.

    A line whose quantity × unit price agrees with its amount less the
    invoice's rate takes that exact figure (its own tax was rounded per
    line). The other lines share what's left in proportion to their amounts,
    to the cent (`_split`). For two or more of them that share is
    a guess unless it's at the rate the exact lines show: nothing printed
    says which of them is exempt, and an exempt one pulls the rate down."""
    net = (total - tax).quantize(CENT, rounding=ROUND_HALF_UP)
    gross = _sum(reading)
    factor = net / gross if gross else Decimal(1)
    costs: list[Decimal | None] = []
    for value, line in zip(reading, lines, strict=True):
        product = line.product
        scaled = None if value is None else value * factor
        exact = (
            scaled is not None
            and product is not None
            and abs(product - scaled) <= abs(scaled) * Decimal("0.001") + CENT
        )
        costs.append(_money(product) if exact else None)
    others = {i: v for i, v in enumerate(reading) if v is not None and costs[i] is None}
    others_gross = sum(others.values(), Decimal(0))
    left = net - _sum(costs)
    share = left / others_gross if others_gross else Decimal(0)

    def scaled_by(by: Decimal) -> dict[int, Decimal]:
        return {i: (v * by).quantize(CENT, rounding=ROUND_HALF_UP) for i, v in others.items()}

    def within(shares: dict[int, Decimal]) -> bool:
        return all(abs(shares[i]) <= abs(v) + CENT for i, v in others.items())

    shares = scaled_by(share)
    # Taking tax off leaves a line its size or less, to the cent. Past that,
    # or nothing left, the rest is the exact lines' own rounding on lines
    # that come to next to nothing (tiny, or cancelling out): they're scaled
    # like every line, and the rounding goes to the largest of all. So it
    # does when the cents the split hands out take one past its size.
    if share <= 0 or not within(shares):
        shares = scaled_by(factor)
    elif within(split := _split(left, others)):
        shares = split
    for i, cost in shares.items():
        costs[i] = cost
    _settle(costs, net)
    priced = [i for i in others if costs[i]]
    if len(priced) < 2:
        return costs, False  # one line takes what's left: no split to guess
    pinned = [i for i, v in enumerate(reading) if v and i not in others]
    # The exact lines set the rate, unless they cancel out (a charge and its
    # reversal).
    if pinned_gross := _sum([reading[i] for i in pinned]):
        expected = (
            _sum([reading[i] for i in priced]) * _sum([costs[i] for i in pinned]) / pinned_gross
        )
        if _exact(_sum([costs[i] for i in priced]), expected, len(priced) + len(pinned)):
            return costs, False
    return costs, True


def _line_note(line: DraftLine, cost: Decimal | None) -> str | None:
    parts: list[str] = []
    if line.kind and line.kind != "other":
        parts.append(line.kind.capitalize())
    if line.quantity is not None and line.quantity not in (0, 1) and line.quantity > 0:
        qty = f"{line.quantity.normalize():f}"
        # Only a quantity the line's own figures agree with: OCR turns a 1 into a 4.
        if line.unit_price is not None and cost is not None:
            if abs(line.quantity * line.unit_price - cost) <= max(
                abs(cost) * Decimal("0.02"), CENT
            ):
                parts.append(f"{qty} × {_money(cost / line.quantity)}")
        else:
            parts.append(f"qty {qty}")
    return ", ".join(parts) or None


@dataclass
class Folded:
    """The lines once their discounts came off: no cost is negative."""

    lines: list[DraftLine]
    costs: list[Decimal | None]
    #: What came off each kept line, for its note.
    discounts: list[Decimal]
    warnings: list[str] = field(default_factory=list)


def fold_discounts(lines: list[DraftLine], costs: Sequence[Decimal | None]) -> Folded:
    """Take every discount line (a negative cost) off the lines it reduces.

    A line item's cost can't be negative, so a discount can't be a line of its
    own. One printed with more items after it is the item's above it: it comes
    off the nearest line above when that line covers it. One at the end of the
    list is the invoice's: it comes off every line in proportion, in whole
    cents (`_split`). Either way the visit's total stays the invoice's.
    """
    kept: list[DraftLine] = []
    kept_costs: list[Decimal | None] = []
    discounts: list[Decimal] = []
    whole: list[tuple[str, Decimal]] = []
    for index, (line, cost) in enumerate(zip(lines, costs, strict=True)):
        if cost is None or cost >= 0:
            kept.append(line)
            kept_costs.append(cost)
            discounts.append(Decimal(0))
            continue
        amount = -cost
        items_after = any(c is not None and c > 0 for c in costs[index + 1 :])
        above = next(
            (j for j in range(len(kept_costs) - 1, -1, -1) if (kept_costs[j] or 0) > 0), None
        )
        above_cost = kept_costs[above] if above is not None else None
        if items_after and above is not None and above_cost is not None and above_cost >= amount:
            kept_costs[above] = above_cost - amount
            discounts[above] += amount
        else:
            whole.append((line.description, amount))

    warnings: list[str] = []
    for description, amount in whole:
        positive = {j: c for j, c in enumerate(kept_costs) if c is not None and c > 0}
        base = sum(positive.values(), Decimal(0))
        if not positive or base < amount:
            warnings.append(
                f"The discount {description!r} ({amount:.2f}) is more than the lines it "
                "could come off, so it was left out: check the costs before saving."
            )
            continue
        for j, share in _split(amount, positive).items():
            kept_costs[j] = positive[j] - share
            discounts[j] += share
        warnings.append(
            f"The discount {description!r} ({amount:.2f}) was taken off the lines in proportion."
        )
    return Folded(kept, kept_costs, discounts, warnings)


def _split(amount: Decimal, weights: dict[int, Decimal]) -> dict[int, Decimal]:
    """``amount`` (whole cents) shared in proportion to ``weights``, in whole
    cents that add up to it: each share rounded down (a negative one away from
    zero), then a cent each to the shares rounded down the most (the larger
    weight first on a tie). No share is more than its weight while ``amount``
    is no more than theirs together, so a discount never takes a line below
    zero, nor puts one up; none changes sign."""
    base = sum(weights.values(), Decimal(0))
    exact = {j: amount * w / base for j, w in weights.items()}
    shares = {j: e.quantize(CENT, rounding=ROUND_FLOOR) for j, e in exact.items()}
    left = int(((amount - sum(shares.values(), Decimal(0))) / CENT).to_integral_value())
    for j in sorted(exact, key=lambda j: (shares[j] - exact[j], -weights[j], j))[:left]:
        shares[j] += CENT
    return shares


# --- Draft -------------------------------------------------------------------

_KM = {"km", "kms", "k", "км", "kilometer", "kilometers", "kilometre", "kilometres"}
_MILES = {"mi", "mis", "mile", "miles", "mls"}
_HOURS = {"h", "hr", "hrs", "hour", "hours", "ч"}


def _odometer_unit(value: Any) -> str | None:
    """ "km", "mi" or "h" for how the model wrote the unit (km when it wrote
    none); None for anything else, "min" and "kg" included."""
    unit = re.sub(r"\W", "", _fold(_text(value) or "km"))
    for name, spellings in (("km", _KM), ("mi", _MILES), ("h", _HOURS)):
        if unit in spellings:
            return name
    return None


def build_draft(
    raw: dict[str, Any],
    *,
    vendors: list[tuple[int, str]],
    month_first: bool = False,
    today: date | None = None,
    currency_code: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """The model's as-printed answer → the draft the form fills from.
    ``currency_code`` is the page's: an invoice in another says its amounts
    were not converted."""
    warnings: list[str] = []
    lines = _lines(raw.get("line_items"))
    total = _number(raw.get("total"))
    tax = _number(raw.get("tax_amount"))
    subtotal = _number(raw.get("subtotal"))
    rec = reconcile(lines, subtotal=subtotal, tax=tax, total=total)
    warnings.extend(rec.warnings)
    printed_currency = (_text(raw.get("currency")) or "").upper()
    # A code, not a word cut to three letters: "Rand" isn't "RAN".
    currency = printed_currency if is_valid_currency_code(printed_currency) else None
    counted_in = page_currency(currency_code, None)
    if currency and counted_in and currency != counted_in:
        warnings.append(
            f"The invoice is in {currency} and this page counts in {counted_in}: its amounts "
            "were filled in as printed, not converted."
        )

    # A km or mile odometer, or the hour meter of a vehicle that counts hours.
    # A whole distance reads "112.625" as thousands; an hour meter has tenths.
    printed_odometer = _text(raw.get("odometer"))
    printed_unit = _text(raw.get("odometer_unit"))
    unit = _odometer_unit(printed_unit)
    parsed = _parse(raw.get("odometer"), whole=unit in ("km", "mi"), signed=False)
    reading, ambiguous = (parsed.number, parsed.ambiguous) if parsed else (None, False)
    odometer: Decimal | None = None
    engine_hours: Decimal | None = None
    if reading is None:
        if printed_odometer:
            warnings.append(f"Could not read the odometer {printed_odometer!r}.")
    elif not reading:
        pass  # "0": no reading, and no unit worth asking about
    elif unit == "mi":
        odometer = (reading * UnitConverter.MILES_TO_KM).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    elif unit == "km":
        odometer = reading.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    elif unit == "h":
        engine_hours = reading.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if ambiguous:  # a thousand hours and more, or a fraction? Both are printed.
            warnings.append(
                f"Check the hour meter: {printed_odometer!r} was read as {engine_hours} hours."
            )
    else:
        warnings.append(
            f"Could not tell the odometer's unit ({printed_unit!r}), so it was left out."
        )

    printed_date = _text(raw.get("date"))
    visit_date = parse_date(printed_date, month_first=month_first, today=today)
    if printed_date and visit_date is None:
        warnings.append(f"Could not read the date {printed_date!r}.")

    vendor_name = _text(raw.get("vendor_name"))
    invoice_number = _text(raw.get("invoice_number"))
    folded = fold_discounts(lines, rec.costs)
    warnings.extend(folded.warnings)
    draft_lines: list[dict[str, Any]] = []
    for line, cost, discount in zip(folded.lines, folded.costs, folded.discounts, strict=True):
        note = _line_note(line, None if cost is None else cost + discount)
        if discount:
            note = ", ".join(filter(None, [note, f"less {discount:.2f} discount"]))
        draft_lines.append(
            {
                "description": line.description[:DESCRIPTION_MAX],
                "cost": cost,
                "kind": line.kind,
                "notes": note,
            }
        )
    if not draft_lines:
        warnings.append("No lines were read from the invoice.")

    # A levy, disposal or call-out fee is a charge on the visit, not a service
    # performed: those go to the visit's Misc fees, unless they're all there is.
    def _is_fee(d: dict[str, Any]) -> bool:
        return d["kind"] == "fee" and d["cost"] is not None

    fee_lines = [d for d in draft_lines if _is_fee(d)]
    services = [d for d in draft_lines if not _is_fee(d)]
    misc_fees: Decimal | None = None
    if fee_lines and services:
        draft_lines = services
        misc_fees = sum((d["cost"] for d in fee_lines), Decimal(0))
    else:
        fee_lines = []

    draft = {
        "date": visit_date,
        "odometer_km": odometer,
        "engine_hours": engine_hours,
        "vendor_name": vendor_name,
        "vendor_id": match_vendor(vendor_name, vendors),
        # The visit's own invoice number field (max 50 chars), not the notes.
        "invoice_number": invoice_number[:50] if invoice_number else None,
        "currency": currency,
        "tax_amount": rec.tax_amount,
        "misc_fees": misc_fees,
        "total": _money(total),
        "notes": None,
        "line_items": draft_lines,
        "fee_lines": fee_lines,
    }
    return draft, warnings


def page_currency(currency_code: str | None, user: User | None) -> str | None:
    """The currency the page counts in, upper case: the one it sent, else the
    account's (a client that sent none)."""
    code = currency_code or (user.currency_code if user is not None else None) or ""
    return code.strip().upper() or None


def reads_month_first(
    date_format: str | None, currency_code: str | None, user: User | None
) -> bool:
    """Whether an ambiguous 05/10/2026 is read month first: only for someone
    who sees month-first dates and counts in dollars. Everywhere else that
    prints invoices this way reads it day first, and an English reader who
    left the date order at its default may still be one of them.

    ``date_format`` and ``currency_code`` are what the page shows and uses,
    the only answer when auth is off (no account to read); the account's
    own values stand in for a client that didn't send them.
    """
    order = resolve_date_order(date_format, user)
    return order == "mdy" and (page_currency(currency_code, user) or "USD") == "USD"


async def _ocr(
    file_bytes: bytes, filename: str | None, content_type: str | None, *, page: int | None = None
) -> str:
    """Tesseract's text for a photo or scan, or for one ``page`` of a PDF;
    "" when OCR is missing or finds nothing.

    The pages go through `document_images` first, the same as for the vision
    model: a phone photo is turned upright (EXIF), a HEIC opened, a scanned
    PDF rasterised. The size is kept higher than for a model, for the print.
    A photo over the pixel budget is not "no text": it goes up to its own
    answer (a busy PDF reader and the read's deadline aren't ValueErrors).
    """
    from app.services.document_ocr import DocumentOCRService

    try:
        images = await to_images(
            file_bytes,
            filename,
            content_type,
            max_pages=MAX_PAGES,
            max_side=2400,
            quality=92,
            max_total_bytes=20_000_000,
            only_page=page,
        )
    except PhotoTooLargeError:
        raise
    except ValueError as exc:
        if page is not None:  # a page too big to render: the rest of the PDF still reads
            logger.info("Invoice page %d not OCR'd (%s)", page + 1, sanitize_for_log(str(exc)))
            return ""
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    ocr = DocumentOCRService()
    pages = [await ocr.extract_text_from_bytes(image, is_pdf=False) for image, _ in images]
    return "\n\n".join(p.strip() for p in pages if p and p.strip())


class _OfflineText(NamedTuple):
    """What was read without a model: the text, where it came from, what the
    person should know about it, whether a scan was OCR'd for it, and the
    PDF's page count when it's known."""

    text: str
    source: str
    warnings: list[str]
    scanned: bool
    page_count: int | None


async def _scan_text(
    file_bytes: bytes, filename: str | None, content_type: str | None, page_count: int | None = None
) -> _OfflineText:
    """A photo's or a scanned PDF's text, OCR'd whole."""
    text = await _ocr(file_bytes, filename, content_type)
    return _OfflineText(text, "ocr", [], scanned=True, page_count=page_count)


def _placed(image: PageImage) -> tuple[object, ...]:
    """A picture and where it's shown, to the point: the same picture
    elsewhere (a receipt's thumbnail on the cover) is another."""
    return image.picture, tuple(round(edge) for edge in image.box)


async def _pdf_text(
    file_bytes: bytes, filename: str | None, content_type: str | None
) -> _OfflineText:
    """A PDF's text page by page, or its OCR whole for a scan (too little
    text in the pages read, or none readable). A page with next to no text
    and an image of its own may hold a scan behind a searchable one (a typed
    cover, the charges scanned, a till slip): it's OCR'd, and the OCR added
    to its text when that reads more; the text layer is never dropped. One
    that stays next to empty is named in a warning. A picture also shown in
    the same place on a page of text is the letterhead (a logo, a banner, a
    background); a short page of text is just short."""
    try:
        layout = await pdf_layout_pages(file_bytes, max_pages=MAX_PAGES)
    except PdfBusyError, ReadTimedOutError:
        raise
    except Exception as exc:  # noqa: BLE001 - a broken PDF falls back to OCR
        logger.info("Invoice text layer unreadable (%s)", sanitize_for_log(str(exc)))
        scan = await _scan_text(file_bytes, filename, content_type)
        # It rendered, so it opens, and the pages past the ones read are named;
        # unless the reader died counting them.
        try:
            page_count = await pdf_page_count(file_bytes)
        except PdfUnreadableError:
            page_count = None
        return scan._replace(page_count=page_count)
    # Less than the other readers' text-layer floor in all: a scan, OCR'd whole.
    if sum(len(page.text) for page in layout.pages) < MIN_TEXT_CHARS:
        return await _scan_text(file_bytes, filename, content_type, layout.page_count)
    texts: list[str] = []
    source = "text"
    warnings: list[str] = []
    scanned = False
    letterhead = {
        _placed(image)
        for page in layout.pages
        if len(page.text) >= MIN_PAGE_CHARS
        for image in page.images
    }
    for index, page in enumerate(layout.pages):
        # A page of text shows only letterhead, by the set's making.
        own = [image for image in page.images if _placed(image) not in letterhead]
        if not own:
            texts.append(page.text)
            continue
        ocr = await _ocr(file_bytes, filename, content_type, page=index)
        if len(ocr) > len(page.text):
            texts.append("\n".join(filter(None, [page.text, ocr])))
            source = "ocr"
        else:
            texts.append(page.text)
        cover = image_cover(own, page.area)
        if len(ocr) < MIN_PAGE_CHARS and cover >= SLIP_COVER:
            warnings.append(
                f"Next to no text could be read from page {index + 1}, which holds an image: "
                "if it has charges, add them before saving."
            )
        scanned = scanned or cover >= SCAN_COVER
    joined = "\n\n".join(t for t in texts if t)
    return _OfflineText(joined, source, warnings, scanned, layout.page_count)


async def _vendors(db: AsyncSession) -> list[tuple[int, str]]:
    result = await db.execute(select(Vendor.id, Vendor.name))
    return [(row[0], row[1]) for row in result.all() if row[1]]


async def read_service_invoice(
    db: AsyncSession,
    *,
    file_bytes: bytes,
    filename: str | None,
    content_type: str | None,
    user: User | None,
    approved_endpoint: str | None = None,
    date_format: str | None = None,
    currency_code: str | None = None,
) -> dict[str, Any]:
    """See the module docstring. Returns ``{draft, source, model, warnings}``.
    ``date_format`` and ``currency_code`` are as for ``reads_month_first``."""
    if not await document_reader_service.reading_enabled(db):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=document_reader_service.AI_READING_NOT_CONFIGURED,
        )

    # Before any work on the file: an endpoint outside the network that the
    # person hasn't said yes to is a 409 now, not after a minute of OCR. The
    # URL consent approved is the one the text or the images go to; reading
    # the setting again would let a change in between send it somewhere unchecked.
    base_url = await llm_client.require_vision_consent(db, approved_endpoint=approved_endpoint)
    prompt = prompt_for(KIND)
    read_offline = _pdf_text if is_pdf(filename, content_type) else _scan_text
    offline = await read_offline(file_bytes, filename, content_type)
    text, source = offline.text, offline.source
    # Next to nothing from OCR in all (a whole scan, or a scan behind a short
    # cover): the vision model gets the pages instead of the scraps. With more
    # than that, a scanned page OCR couldn't read is named in a warning.
    if offline.scanned and len(text) < MIN_OCR_CHARS:
        text = ""

    if text:
        content = await llm_client.chat_completion(
            db,
            system=prompt.system,
            user=f"{prompt.user_text}\n\nDocument text:\n{text[:MAX_TEXT_CHARS]}",
            temperature=0,
            # A long invoice needs more than the default 60 s; the budget still caps it.
            timeout=READ_BUDGET_SECONDS,
            max_tokens=prompt.max_tokens,
            base_url=base_url,
        )
        raw = llm_client.extract_json_object(str(content))
        fields, warnings = document_reader_service.coerce_fields(raw, prompt.keys)
        warnings.extend(offline.warnings)
        model = await llm_client.setting(db, llm_client.LLM_MODEL_SETTING, llm_client.DEFAULT_MODEL)
    else:
        read = await document_reader_service.read_document(
            db,
            kind=KIND,
            file_bytes=file_bytes,
            filename=filename,
            content_type=content_type,
            # The text layer and OCR were tried above and found nothing.
            offline_read_done=True,
            checked_base_url=base_url,
        )
        fields, warnings, source, model = dict(read.fields), list(read.warnings), "llm", read.model

    # The text, OCR and the vision model alike read the first pages only.
    if (offline.page_count or 0) > MAX_PAGES:
        warnings.append(
            f"Only the first {MAX_PAGES} of its {offline.page_count} pages were read: add any "
            "charges from the rest before saving."
        )
    if len(text) > MAX_TEXT_CHARS:
        warnings.append(
            "The invoice's text was too long to read in full, so its end was left out: check "
            "the lines against it before saving."
        )
    counted_in = page_currency(currency_code, user)
    draft, draft_warnings = build_draft(
        fields,
        vendors=await _vendors(db),
        month_first=reads_month_first(date_format, counted_in, user),
        today=household_today(),
        currency_code=counted_in,
    )
    warnings.extend(draft_warnings)
    logger.info(
        "Service invoice read from %s by %s: %d line(s), %d warning(s)",
        source,
        sanitize_for_log(str(model)),
        len(draft["line_items"]),
        len(warnings),
    )
    return {"draft": draft, "source": source, "model": model, "warnings": warnings}
