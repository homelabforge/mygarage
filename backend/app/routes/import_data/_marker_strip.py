"""Cut old sync markers out of an imported note.

Synced readings used to carry an ``[AUTO-SYNC from <kind> #<id>]`` note. Migration
167 moved those onto owner columns and cut the markers out, but an export from
before it still carries them as notes, so an import cuts them the same way.
"""

# This mirrors 167's `_strip` on purpose. Migrations are frozen and the app can't
# import one, so it's a copy, and a test keeps the two cutting the same.

import re

#: A marker anywhere in a note, closed or not: the opening is enough. An unclosed
#: one ends at its line or at the next bracket, so the lines after it are kept.
_ANY_MARKER = re.compile(r"\[AUTO-SYNC from[^\[\]\r\n]*\]?")
_H = r"[^\S\r\n]"
#: One line break. A CRLF run could split more than one way, so runs of these
#: are always matched possessively below.
_BREAK = r"(?:\r\n|\r|\n)"
#: One marker, matched atomically: a typed note full of openings can't be split
#: into markers more than one way, so nothing here backtracks exponentially.
_M = rf"(?>{_ANY_MARKER.pattern})"
#: Markers side by side on one line, cut as one.
_RUN = rf"{_M}(?:{_H}*+{_M})*+"
#: Markers filling whole lines, the lines between them included.
_LINES = rf"{_M}(?:\s*+{_M})*"
#: The cut takes the gap with the marker. A marker on lines of its own takes them
#: and keeps the longer break run around it (see `_cut`), one ending a line takes
#: the spaces before it, one mid-line takes the spaces after it, and one wedged
#: between words leaves one space. Break and space runs are only tried from their
#: first character and never given back, so long runs stay linear.
_MARKER_CUT = re.compile(
    rf"(?P<pre>(?<![\r\n]){_BREAK}++|^){_H}*+(?:{_LINES}){_H}*+(?=(?P<post>{_BREAK}++|$))"
    rf"|(?<!{_H}){_H}++(?:{_RUN}){_H}*+(?={_BREAK}|$)"
    rf"|(?:^|(?<=\s))(?:{_RUN}){_H}*+"
    rf"|(?P<bare>{_RUN})"
)
#: Scripts written without spaces between words: a cut between two of their
#: characters adds none.
_NO_SPACE_SCRIPT = re.compile(
    "[\u0e00-\u0e7f\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]"
)


def _cut(match: re.Match[str]) -> str:
    """What one cut (a marker, or markers side by side) leaves behind."""
    if match["pre"] is not None:
        # On a line of its own: the longer break run around it stays, not both.
        before = re.findall(_BREAK, match["pre"])
        after = len(re.findall(_BREAK, match["post"]))
        return "".join(before[: max(len(before) - after, 0)])
    if match["bare"] is not None:
        # Wedged between two words: keep them apart, unless the script uses no spaces.
        text, start, end = match.string, match.start(), match.end()
        if 0 < start and end < len(text):
            left, right = text[start - 1], text[end]
            spaced = not (_NO_SPACE_SCRIPT.match(left) or _NO_SPACE_SCRIPT.match(right))
            if spaced and not left.isspace() and not right.isspace():
                return " "
    return ""


#: The text a marker opens with.
_OPENING = "[AUTO-SYNC from"
#: What a marker takes to its right once it's open: the rest of its body, its
#: bracket, the spaces after it, and the break run the gap rules look at.
_REST = re.compile(r"[^\[\]\r\n]*\]?[^\S\r\n]*+(?:\r\n|\r|\n)*+")
#: Markers that end their line, and the break run after them. Only then can a cut
#: reach back into the gap before them (the own-line and line-end rules).
_ENDS_LINE = re.compile(rf"(?:{_LINES}){_H}*+(?=(?P<post>{_BREAK}++|$))")


def _gap_start(left: list[str], at: int, post: int) -> tuple[int, bool]:
    """Where the gap a line-ending cut reads before `left[at]` starts, and if it's cut short.

    That's the spaces right before it and the line breaks before those. The cut
    keeps all but `post` of those breaks, so only the last `post + 1` are read: a
    long run of them is never walked again and again.
    """
    while at > 0 and left[at - 1].isspace() and left[at - 1] not in "\r\n":
        at -= 1
    taken = 0
    while at > 0 and left[at - 1] in "\r\n" and taken <= post:
        at -= 2 if left[at - 1] == "\n" and at > 1 and left[at - 2] == "\r" else 1
        taken += 1
    return at, at > 0 and left[at - 1] in "\r\n"


def _rejoin(left: list[str], text: str, i: int) -> int:
    """Cut every opening that a cut made by joining `left`'s end to `text[i:]`.

    `left` holds the kept text so far, one character per item. Each opening found
    is cut by `_MARKER_CUT` with the context its rules read: one character before
    it, or the gap before it when it ends its line, then what it takes to its
    right and one character more. Returns how far into `text` the cuts reached.
    """
    while True:
        tail = "".join(left[-(len(_OPENING) - 1) :])
        found = (tail + text[i : i + len(_OPENING)]).find(_OPENING)
        if found < 0 or found >= len(tail):
            return i
        opening = len(left) - len(tail) + found
        inside = len(_OPENING) - (len(left) - opening)
        reach = _REST.match(text, i + inside)
        assert reach is not None  # every part of _REST is optional
        right = text[i : reach.end() + 1]
        start, short = opening, False
        ends = _ENDS_LINE.match("".join(left[opening:]) + right)
        if ends is not None:
            start, short = _gap_start(left, opening, len(re.findall(_BREAK, ends["post"])))
        # A break run cut short goes in with a stand-in before it that isn't a
        # break, so it still reads as a run of its own. The cut keeps the same.
        before = "\x00" if short else left[start - 1] if start > 0 else ""
        context = before + "".join(left[start:]) + right
        match = _MARKER_CUT.search(context, len(before))
        assert match is not None  # the bare rule matches at the opening at least
        i += match.end() - len(before) - (len(left) - start)
        # What's kept of the gap is already in `left`: cut back to the match only.
        del left[start + match.start() - len(before) :]
        left.extend(_cut(match))


def without_sync_marker(notes: str | None) -> str | None:
    """`notes` with any marker text cut out, None when nothing else is left.

    Line breaks and the user's own spacing stay. A cut can join leftovers into a
    new opening ("[AUTO-SYNC" + cut + " from"), so each join is checked and cut
    again until none is left, at that join only: re-cutting the whole note per
    pass would be quadratic on a note nested deep. A note with no marker comes
    back untouched.
    """
    if notes is None or _ANY_MARKER.search(notes) is None:
        return notes
    pieces: list[str] = []
    joins: list[int] = []
    done = size = 0
    for match in _MARKER_CUT.finditer(notes):
        piece = notes[done : match.start()] + _cut(match)
        pieces.append(piece)
        size += len(piece)
        joins.append(size)
        done = match.end()
    pieces.append(notes[done:])
    text = "".join(pieces)

    left: list[str] = []
    i = 0
    for join in joins:
        if join < i:
            continue
        left.extend(text[i:join])
        i = _rejoin(left, text, join)
    left.extend(text[i:])
    return "".join(left).strip() or None


#: A note that's exactly one marker, all an old synced row ever held. Not part of
#: 167's cut: an import uses it to spot those rows among a user's own.
_WHOLE_MARKER = re.compile(r"\[AUTO-SYNC from [a-z_]+ #\d+\]")


def is_whole_sync_marker(notes: str) -> bool:
    """Whether `notes`, trimmed, is exactly one marker and nothing else."""
    return _WHOLE_MARKER.fullmatch(notes.strip()) is not None
