"""A receipt's OCR words back into lines, minus the mark a logo turns into.

At ``--psm 6`` Tesseract reads the Loves heart as a lone "C" it isn't sure of
(62), so the station came back "C Loves". Only a lone letter or mark at a
line's edge that Tesseract is unsure of goes; real words on the same receipt
score as low ("You" 55), so a word or a number never does.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.document_ocr import STRAY_MARK_CONFIDENCE, receipt_text_from_words


def _words(*paragraphs: list[list[tuple[str, float]]]) -> dict[str, list[Any]]:
    """image_to_data's DICT for paragraphs of lines of (word, confidence),
    with the empty structural rows (conf -1) Tesseract puts before each level."""
    data: dict[str, list[Any]] = {
        k: [] for k in ("block_num", "par_num", "line_num", "text", "conf")
    }

    def row(par: int, line: int, text: str, conf: float) -> None:
        data["block_num"].append(1)
        data["par_num"].append(par)
        data["line_num"].append(line)
        data["text"].append(text)
        data["conf"].append(conf)

    for par, lines in enumerate(paragraphs, start=1):
        row(par, 0, "", -1)
        for line, words in enumerate(lines, start=1):
            row(par, line, "", -1)
            for text, conf in words:
                row(par, line, text, conf)
    return data


def _line(*words: tuple[str, float]) -> str:
    return receipt_text_from_words(_words([list(words)]))


def test_the_loves_heart_read_as_c_comes_off():
    assert _line(("C", 62), ("Loves", 94)) == "Loves"


def test_an_unsure_mark_at_the_end_comes_off():
    assert _line(("Love's", 95), ("Travel", 96), ("Stop", 96), ("®", 40)) == "Love's Travel Stop"


def test_both_ends_lose_their_marks():
    assert _line(("©", 30), ("Loves", 94), ("™", 20)) == "Loves"


def test_a_sure_lone_letter_stays():
    assert _line(("E", 91), ("Leclerc", 95)) == "E Leclerc"


def test_the_threshold_is_where_it_says():
    assert STRAY_MARK_CONFIDENCE == 70
    assert _line(("C", 70), ("Loves", 94)) == "C Loves"
    assert _line(("C", 69.9), ("Loves", 94)) == "Loves"


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        pytest.param([("975", 92), ("E", 40), ("Sabine", 96)], "975 E Sabine", id="mid-line"),
        pytest.param([("Pump:", 96), ("8", 40)], "Pump: 8", id="digit"),
        pytest.param([("$", 40), ("20.29", 90)], "$ 20.29", id="currency"),
        pytest.param([("Total", 90), ("-", 40)], "Total -", id="punctuation"),
        pytest.param([("You", 55), ("saved:", 55), ("0.64", 64)], "You saved: 0.64", id="words"),
    ],
)
def test_anything_but_a_lone_unsure_letter_or_mark_at_an_edge_stays(
    words: list[tuple[str, float]], expected: str
):
    assert _line(*words) == expected


def test_a_line_that_is_only_a_stray_mark_is_gone():
    text = receipt_text_from_words(
        _words([[("Loves", 94)], [("♥", 30)], [("STORE", 96), ("615", 96)]])
    )
    assert text == "Loves\nSTORE 615"


def test_lines_and_paragraphs_keep_their_order():
    text = receipt_text_from_words(
        _words(
            [[("C", 62), ("Loves", 94)], [("STORE", 96), ("615", 96)]],
            [[("Total", 96), ("20.29", 96)]],
        )
    )
    assert text == "Loves\nSTORE 615\n\nTotal 20.29"
