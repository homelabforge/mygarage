"""An import cuts old sync markers out of a note the way migration 167 did.

The import's strip is a copy of 167's (the app can't import a migration), so a
generated corpus holds the two to the same output, and the cases an import
meets are pinned against the copy directly.
"""

import random
import subprocess
import sys
from collections import Counter
from types import ModuleType

import pytest

import app.routes.import_data._marker_strip as marker_strip
from app.routes.import_data._marker_strip import without_sync_marker
from app.routes.import_data._readings import _without_sync_marker
from tests.migrations._loader import load_migration

_M = "[AUTO-SYNC from fuel #3]"
_OPEN = "[AUTO-SYNC from "


@pytest.fixture(scope="module")
def m167() -> ModuleType:
    return load_migration("167_backfill_reading_owners", "m167_strip_equivalence")


# --- what an import meets ----------------------------------------------------


@pytest.mark.parametrize(
    ("notes", "kept"),
    [
        # The old strip ran an unclosed marker to the end of the note.
        ("oil change [AUTO-SYNC from fuel #3\nSecond line", "oil change\nSecond line"),
        ("[AUTO-SYNC from fuel #3\nkeep me", "keep me"),
        # It also left a space before a paragraph break, and glued words together.
        (f"oil {_M}\n\nSecond para", "oil\n\nSecond para"),
        (f"oil{_M}filter", "oil filter"),
        (f"a\r\n{_M}\r\nb", "a\r\nb"),
    ],
)
def test_an_imported_note_keeps_its_lines_and_words(notes: str, kept: str) -> None:
    assert without_sync_marker(notes) == kept


@pytest.mark.parametrize("notes", [_M, f"  {_M}  ", f"{_M}\n{_M}", "[AUTO-SYNC from fuel #3"])
def test_a_marker_only_note_becomes_none(notes: str) -> None:
    assert without_sync_marker(notes) is None


@pytest.mark.parametrize("notes", [None, "", "  oil  change ", "a\n\nb", "[kept] AUTO-SYNC"])
def test_a_note_with_no_marker_comes_back_untouched(notes: str | None) -> None:
    assert without_sync_marker(notes) == notes


def test_the_import_helper_cuts_with_the_copy() -> None:
    assert _without_sync_marker(f"  oil {_M}\n\nSecond para ") == "oil\n\nSecond para"
    assert _without_sync_marker("   ") is None
    assert _without_sync_marker(42) == 42


# --- the copy can't drift from 167 --------------------------------------------

#: Pieces a generated note is built from: words, scripts written with and without
#: spaces, every kind of gap and break, closed and unclosed markers, side-by-side
#: ones, and the halves a cut can join into a new opening.
_PIECES = (
    "oil",
    "filter",
    "x",
    "[kept]",
    "]",
    "[",
    "日本",
    "語",
    "ไทย",
    "한국",
    "カナ",
    " ",
    "  ",
    "\t",
    "\n",
    "\n\n",
    "\r\n",
    "\r",
    "\r\n\r\n",
    _M,
    "[AUTO-SYNC from service #12]",
    "[AUTO-SYNC from tire_mount #7]",
    f"{_M}{_M}",
    f"{_M} {_M}",
    f"{_M}\n{_M}",
    "[AUTO-SYNC from fuel #3",
    _OPEN,
    "[AUTO-SYNC from",
    "[AUTO-SYNC",
    " from]",
    " from fuel #4]",
    f"[AUTO-SYNC{_M} from",
    f"[AUTO-SYNC{_M} from fuel #4]",
    "[AUTO-SYNC" * 3 + _M + " from]" * 3,
)
_CJK = ("日", "語", "ไ", "カ")


def _corpus(size: int) -> list[str]:
    """`size` notes, the same every run."""
    rng = random.Random(167)
    notes = [rng.choice(_PIECES) for _ in range(len(_PIECES))] + list(_PIECES)
    while len(notes) < size:
        notes.append("".join(rng.choice(_PIECES) for _ in range(rng.randint(1, 14))))
    return notes


def _shapes(notes: list[str]) -> Counter[str]:
    """How many notes of each shape the corpus holds, so a thin corpus fails loudly."""
    seen: Counter[str] = Counter()
    for note in notes:
        lines = note.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        seen["crlf"] += "\r\n" in note
        seen["bare cr"] += "\r" in note.replace("\r\n", "")
        seen["cjk next to a marker"] += any(f"{c}{_M}" in note or f"{_M}{c}" in note for c in _CJK)
        seen["unclosed"] += "[AUTO-SYNC from fuel #3\n" in note or note.endswith(_OPEN)
        seen["side by side"] += f"{_M}{_M}" in note or f"{_M} {_M}" in note
        seen["nested"] += f"[AUTO-SYNC{_M} from" in note
        seen["own line"] += any(line.strip() == _M for line in lines[1:-1])
        seen["line end"] += any(line.endswith(_M) and line != _M for line in lines[:-1])
        seen["mid-line"] += any(f"{_M} " in line and not line.startswith(_M) for line in lines)
    return seen


def test_the_copy_cuts_every_note_the_way_167_does(m167: ModuleType) -> None:
    notes = _corpus(6000)
    shapes = _shapes(notes)
    assert min(shapes.values()) >= 50, shapes
    assert len(shapes) == 9, shapes
    differ = [n for n in notes if without_sync_marker(n) != m167._strip(n)]
    assert differ == [], [(repr(n), without_sync_marker(n), m167._strip(n)) for n in differ[:5]]
    # The corpus has to tell a looser strip apart: most of it holds a marker.
    assert sum(m167._ANY_MARKER.search(n) is not None for n in notes) > 4000


# --- a hostile note can't hang an import ---------------------------------------

#: A few of 167's hostile shapes. Each one hangs or takes seconds on a looser cut:
#: markers that split many ways, a break or space run tried from every character,
#: a whole-note re-cut per pass, and a gap read whole before every re-formed opening.
_HOSTILE = {
    "unclosed then a bracket": _OPEN * 5000 + "] x",
    "crlf run": _M + "\r\n" * 20000 + "x",
    "space run": _M + " " * 200000 + "x",
    "nested openings": "[AUTO-SYNC" * 8000 + _M + " from]" * 8000,
    "breaks then unit lines": "x" + "\n" * 65536 + ("[AUTO-SYNC" + _M + " from]\n") * 2000 + "y",
}

#: Cuts one note read from stdin in a child and prints how long the cut took.
#: Bytes in, so CRLFs reach it as they are.
_TIMED_CUT = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("marker_strip", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
note = sys.stdin.buffer.read().decode()
started = time.perf_counter()
module.without_sync_marker(note)
print(time.perf_counter() - started)
"""


@pytest.mark.parametrize("note", list(_HOSTILE.values()), ids=list(_HOSTILE))
def test_a_hostile_note_is_cut_fast(note: str) -> None:
    # An import is a request carrying a user's file, so a note mustn't stall it.
    # In a child we can kill: a regex holds the GIL, so a hang here would hang CI.
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", _TIMED_CUT, marker_strip.__file__],
            input=note.encode(),
            capture_output=True,
            timeout=20,
            check=True,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("the cut was still running after 20s")
    assert float(done.stdout) < 1.0
