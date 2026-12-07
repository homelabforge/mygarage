"""The key remembered service descriptions merge on (#320). It has to fold the way
LineItemEditor's matchKey does, or the form shows two rows the list counts as one."""

import pytest

from app.routes.service_descriptions import fold


@pytest.mark.parametrize(
    ("typed", "saved"),
    [
        ("roof rack", "Roof﻿rack"),  # a zero-width no-break space where the word break was
        ("air filter", "Air ﬁlter"),  # a PDF's ligature
        ("café", "Café"),  # a decomposed accent
        ("stoßstange", "STOSSSTANGE"),
        # NFKC turns ´ into a space and an accent, so the spacing collapses after it.
        ("x´", "x ´"),
    ],
)
def test_reads_spellings_the_way_the_form_does(typed: str, saved: str) -> None:
    assert fold(typed) == fold(saved)


def test_keeps_different_words_apart() -> None:
    assert fold("Oil change") != fold("Oil filter")
