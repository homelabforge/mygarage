"""Fill the reading owner columns from the sync markers, and drop the markers.

A synced odometer or hours row was tied to its record by a note that was
exactly ``[AUTO-SYNC from <kind> #<id>]``. 166 added a column per owner table;
this moves each marker into its column, per table (odometer, then hours):

- A ``manual`` or sourceless row with exactly one live owner column (one on
  its vin) naming a single kind (fill-up, visit, DEF, set): the old app found
  it by that column alone, so it links as that kind whatever its note says,
  marker or not. Dead columns beside it don't count and are cleared, and the
  note loses any marker text.
- A marker its own kind wrote (``source`` is the kind, and ``service`` counts
  as ``service_visit``; on odometer rows fuel and visit markers, legacy
  ``service`` ones included, also take ``manual``, the pre-035 default, or no
  source at all; hours rows need the kind itself) whose owner is on the row's
  vin: the column gets the owner, ``source`` the kind, the note goes. An owner
  column already set to another live owner on the vin keeps it. On a
  ``manual`` or sourceless row with no live column only the marker says who
  owns it, so it has to sit on its owner's date too: those rows always did.
  On another date it was typed.
- A rotation marker, or a set marker whose set is gone: the note goes, no owner.
- The same marker on a row its kind didn't write, and no column to go by:
  hand-typed, left alone.
- A marker of one kind on a row whose column of another kind is set: when
  ``source`` is that column's kind, the column wins if its owner is on the vin
  and the row is an orphan if not; otherwise the marker rules above decide
  between hand-typed and orphan.
- Anything else that was synced but has no live owner on the vin (a gone or
  other-vin owner, or a kind's ``source`` with that column empty) is an orphan.
  ``tire_set`` rows aren't: a set delete keeps its reading by design.

Orphans are placed in a second pass, so an owner whose own marker row links in
the first is never handed a second one. An odometer orphan goes to a fill-up,
visit or standalone DEF record on the same vin, day and figure that owns no
row (fuel, then visit, then DEF, lowest id first; each owner once). Every other
orphan, and every hours one, becomes a manual reading. Both keep a user's note
with any marker text cut out, and so does every row that ends up linked or that
a sync wrote, owned or not: the same cut an import makes on those sources. A
hand-typed row keeps its note exactly as typed.

Unknown kinds (``def`` on hours included), LiveLink, webhook and any other
manual rows are left alone, bar that cut on a row a sync wrote.
``upgrade(conn)``: the work and the stamp commit together, and a rerun finds
nothing to do. FATAL: the app finds owned rows by these columns, and
``init_db`` won't start without this stamped.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import (
    Connection,
    Date,
    Integer,
    Numeric,
    String,
    TableClause,
    Text,
    column,
    inspect,
    select,
    table,
    update,
)

logger = logging.getLogger(__name__)

FATAL = True

#: A note that is exactly one marker.
_WHOLE_MARKER = re.compile(r"\[AUTO-SYNC from ([a-z_]+) #(\d+)\]")
#: A marker anywhere in a note, closed or not: the opening is enough. An unclosed
#: one ends at its line or at the next bracket, so the lines after it are kept.
#: Stricter than the app's odometer_sync copy on purpose: this cut is one-way.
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
#: between words leaves one space.
#: Stricter than the app's strip on purpose: it keeps lines and words apart.
#: Break and space runs are only tried from their first character and never
#: given back, so long runs stay linear.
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

#: Each kind's owner column. Rotations have no table.
_KIND_COLUMN: dict[str, str | None] = {
    "fuel": "fuel_record_id",
    "service_visit": "service_visit_id",
    "def": "def_record_id",
    "tire": "tire_id",
    "tire_retire": "tire_id",
    "tire_lone_dismount": "tire_id",
    "tire_mount": "tire_mount_period_id",
    "tire_dismount": "tire_mount_period_id",
    "tire_set": "tire_set_id",
    "tire_rotation": None,
}

#: Each column's kinds, the other way round.
_COLUMN_KINDS: dict[str, frozenset[str]] = {
    col: frozenset(k for k, c in _KIND_COLUMN.items() if c == col)
    for col in {c for c in _KIND_COLUMN.values() if c is not None}
}

#: The owner columns each reading table has. Hours rows have no DEF column.
_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "odometer_records": (
        "fuel_record_id",
        "service_visit_id",
        "def_record_id",
        "tire_id",
        "tire_mount_period_id",
        "tire_set_id",
    ),
    "hours_records": (
        "fuel_record_id",
        "service_visit_id",
        "tire_id",
        "tire_mount_period_id",
        "tire_set_id",
    ),
}

#: The sources an odometer marker of each kind may sit on and still be synced.
#: Old fuel and service rows predate `source` and got 035's `manual` (a NULL
#: source reads as manual too).
_ODOMETER_PROVENANCE: dict[str, frozenset[str]] = {
    "fuel": frozenset({"fuel", "manual"}),
    "service_visit": frozenset({"service_visit", "manual"}),
}

#: The columns only one kind writes, so a row with just that column set can only
#: be that kind's.
_SINGLE_KIND: dict[str, str] = {
    col: next(iter(kinds)) for col, kinds in _COLUMN_KINDS.items() if len(kinds) == 1
}

#: Orphan placement order: fill-ups first, then visits, then DEF purchases.
_CANDIDATE_RANK = {"fuel_record_id": 0, "service_visit_id": 1, "def_record_id": 2}
_CANDIDATE_KIND = {
    "fuel_record_id": "fuel",
    "service_visit_id": "service_visit",
    "def_record_id": "def",
}

_CENT = Decimal("0.01")

_fuel = table(
    "fuel_records",
    column("id", Integer),
    column("vin", String),
    column("date", Date),
    column("odometer_km", Numeric(10, 2)),
)
_visits = table(
    "service_visits",
    column("id", Integer),
    column("vin", String),
    column("date", Date),
    column("odometer_km", Numeric(10, 2)),
)
_defs = table(
    "def_records",
    column("id", Integer),
    column("vin", String),
    column("date", Date),
    column("odometer_km", Numeric(10, 2)),
    column("origin_fuel_record_id", Integer),
)
_tires = table("tires", column("id", Integer), column("vin", String))
_periods = table("tire_mount_periods", column("id", Integer), column("tire_id", Integer))
_sets = table("tire_sets", column("id", Integer), column("vin", String))


def _readings(name: str) -> TableClause:
    figure = [column("odometer_km", Numeric(10, 2))] if name == "odometer_records" else []
    return table(
        name,
        column("id", Integer),
        column("vin", String),
        column("date", Date),
        column("notes", Text),
        column("source", String),
        *figure,
        *(column(c, Integer) for c in _TABLE_COLUMNS[name]),
    )


def _canon(kind: str | None) -> str | None:
    """The legacy ``service`` kind is ``service_visit``."""
    return "service_visit" if kind == "service" else kind


def _figure(value: Any) -> Decimal | None:
    return None if value is None else Decimal(value).quantize(_CENT, rounding=ROUND_HALF_UP)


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


def _strip(notes: str | None) -> str | None:
    """`notes` with any marker text cut out, None when nothing else is left.

    A cut can join leftovers into a new opening ("[AUTO-SYNC" + cut + " from"), so
    each join is checked and cut again until none is left, at that join only:
    re-cutting the whole note per pass would be quadratic on a note nested deep.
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


@dataclass
class _Owners:
    """Every owner's vin by column, the dated owners' days, and the orphan candidates."""

    vins: dict[str, dict[int, str]] = field(default_factory=dict[str, dict[int, str]])
    #: Fill-ups, visits and DEF records only: the tire tables have no date.
    dates: dict[str, dict[int, dt.date]] = field(default_factory=dict[str, dict[int, dt.date]])
    #: (vin, date, figure) -> [(rank, id, column)]
    candidates: dict[tuple[str, dt.date, Decimal], list[tuple[int, int, str]]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def on_vin(self, col: str, owner_id: int, vin: str) -> bool:
        return self.vins.get(col, {}).get(owner_id) == vin

    def on_date(self, col: str, owner_id: int, day: dt.date) -> bool:
        return self.dates.get(col, {}).get(owner_id) == day


def _load_owners(conn: Connection, tables: set[str]) -> _Owners:
    """Each parent table's (id, vin) once. A missing table owns nothing."""
    owners = _Owners()
    dated = (
        ("fuel_record_id", _fuel, None),
        ("service_visit_id", _visits, None),
        ("def_record_id", _defs, _defs.c.origin_fuel_record_id),
    )
    for col, parent, origin in dated:
        owners.vins[col] = {}
        owners.dates[col] = {}
        if parent.name not in tables:
            continue
        extra = [origin] if origin is not None else []
        query = select(parent.c.id, parent.c.vin, parent.c.date, parent.c.odometer_km, *extra)
        for row in conn.execute(query).mappings():
            owners.vins[col][row["id"]] = row["vin"]
            owners.dates[col][row["id"]] = row["date"]
            figure = _figure(row["odometer_km"])
            # A DEF record a fill-up made rides on that fill-up's reading.
            standalone = row.get("origin_fuel_record_id") is None
            if figure is not None and standalone:
                owners.candidates[(row["vin"], row["date"], figure)].append(
                    (_CANDIDATE_RANK[col], row["id"], col)
                )
    for group in owners.candidates.values():
        group.sort()

    tire_vins = (
        select(_tires.c.id, _tires.c.vin) if "tires" in tables else None,
        select(_sets.c.id, _sets.c.vin) if "tire_sets" in tables else None,
        # Periods have no vin; it comes through their tire.
        select(_periods.c.id, _tires.c.vin).join(_tires, _periods.c.tire_id == _tires.c.id)
        if {"tires", "tire_mount_periods"} <= tables
        else None,
    )
    for col, query in zip(
        ("tire_id", "tire_set_id", "tire_mount_period_id"), tire_vins, strict=True
    ):
        owners.vins[col] = {} if query is None else {r[0]: r[1] for r in conn.execute(query)}
    return owners


@dataclass(frozen=True)
class _Row:
    id: int
    vin: str
    date: dt.date
    notes: str | None
    source: str | None
    figure: Decimal | None
    owners: dict[str, int | None]


@dataclass(frozen=True)
class _Link:
    """Where pass 1 leaves a row: `source` with `col` = `owner_id`, note as given."""

    source: str
    col: str | None
    owner_id: int | None
    notes: str | None


_ORPHAN = "orphan"
_LEAVE = "leave"
_TYPED = "typed"


def _provenance(table_name: str, kind: str, source: str | None) -> bool:
    """Whether a `kind` marker on a row with `source` is one its kind wrote."""
    source = _canon(source) if source is not None else "manual"
    if source == kind:
        return True
    return table_name == "odometer_records" and source in _ODOMETER_PROVENANCE.get(
        kind, frozenset()
    )


def _marker_row(
    table_name: str, row: _Row, kind: str, marker_id: int, owners: _Owners
) -> _Link | str:
    own_col = _KIND_COLUMN[kind]
    set_cols = {c: v for c, v in row.owners.items() if v is not None}

    # Claimed: another kind's column is set. When the source says that kind wrote
    # the row, the column keeps it or it's an orphan; otherwise the marker's own
    # source rules decide between orphan and hand-typed.
    if set(set_cols) - {own_col}:
        source = _canon(row.source)
        claimers = [c for c in set_cols if source in _COLUMN_KINDS[c]]
        if claimers:
            if len(set_cols) == 1 and source is not None:
                ((col, owner_id),) = set_cols.items()
                if owners.on_vin(col, owner_id, row.vin):
                    return _Link(source, col, owner_id, None)
            return _ORPHAN
        return _ORPHAN if _provenance(table_name, kind, row.source) else _TYPED

    if not _provenance(table_name, kind, row.source):
        return _TYPED
    if own_col is None:
        return _Link(kind, None, None, None)

    current = row.owners[own_col]
    if current is not None and current != marker_id and owners.on_vin(own_col, current, row.vin):
        logger.info(
            "167: %s #%d keeps %s %d over its marker's %d",
            table_name,
            row.id,
            own_col,
            current,
            marker_id,
        )
        return _Link(kind, own_col, current, None)
    if owners.on_vin(own_col, marker_id, row.vin):
        # On a manual row the marker is the only proof, and synced rows always sat
        # on their record's date. Unless the column already says so too.
        alone = current != marker_id and _canon(row.source) != kind
        if alone and not owners.on_date(own_col, marker_id, row.date):
            return _TYPED
        return _Link(kind, own_col, marker_id, None)
    if kind == "tire_set":
        return _Link(kind, None, None, None)
    return _ORPHAN


def _plain_row(table_name: str, row: _Row, owners: _Owners) -> _Link | str:
    """A row whose note isn't a marker this table knows."""
    own_col = _KIND_COLUMN.get(_canon(row.source) or "")
    if (
        own_col is not None
        and own_col != "tire_set_id"
        and own_col in _TABLE_COLUMNS[table_name]
        and row.owners[own_col] is None
    ):
        return _ORPHAN
    set_cols = {c for c, v in row.owners.items() if v is not None}
    bad = {c for c in set_cols if not owners.on_vin(c, row.owners[c] or 0, row.vin)}
    if not bad:
        return _LEAVE
    if bad == set_cols == {"tire_set_id"} and row.source == "tire_set":
        # What a set delete does to it anyway.
        return _Link("tire_set", None, None, _strip(row.notes))
    return _ORPHAN


def _synced(row: _Row) -> bool:
    """Whether a sync wrote the row, the same sources an import cuts markers on."""
    return _canon(row.source) in _KIND_COLUMN


def _live(row: _Row, owners: _Owners) -> dict[str, int | None]:
    """The row's owner columns with any that name nothing on its vin cleared."""
    return {
        c: v if v is None or owners.on_vin(c, v, row.vin) else None for c, v in row.owners.items()
    }


def _column_link(row: _Row, owners: _Owners) -> _Link | None:
    """A manual or sourceless row's link by its one owner column, if that's live and one kind's."""
    if row.source not in (None, "manual"):
        return None
    set_cols = [(c, v) for c, v in row.owners.items() if v is not None]
    if len(set_cols) != 1:
        return None
    ((col, owner_id),) = set_cols
    kind = _SINGLE_KIND.get(col)
    if kind is None or not owners.on_vin(col, owner_id, row.vin):
        return None
    return _Link(kind, col, owner_id, _strip(row.notes))


def _classify(table_name: str, row: _Row, owners: _Owners) -> _Link | str:
    match = _WHOLE_MARKER.fullmatch(row.notes) if row.notes is not None else None
    # The old app owned these by the column alone, so a live one beats whatever the
    # note says. Dead ones don't count and go with the link.
    by_column = _column_link(replace(row, owners=_live(row, owners)), owners)
    if by_column is not None:
        marker_col = _KIND_COLUMN.get(_canon(match[1]) or "") if match is not None else None
        if (
            match is not None
            and marker_col == by_column.col
            and int(match[2]) != by_column.owner_id
        ):
            logger.info(
                "167: %s #%d keeps %s %d over its marker's %d",
                table_name,
                row.id,
                by_column.col,
                by_column.owner_id,
                int(match[2]),
            )
        return by_column
    if match is not None:
        kind = _canon(match[1])
        if kind in _KIND_COLUMN:
            col = _KIND_COLUMN[kind]
            if col is None or col in _TABLE_COLUMNS[table_name]:
                return _marker_row(table_name, row, kind, int(match[2]), owners)
    return _plain_row(table_name, row, owners)


def _place(
    orphans: list[_Row], owners: _Owners, owned: set[tuple[str, int]]
) -> dict[int, tuple[str, int]]:
    """Each odometer orphan's new owner as (column, id), where one is free."""
    placed: dict[int, tuple[str, int]] = {}
    for row in sorted(orphans, key=lambda r: r.id):
        if row.figure is None:
            continue
        for _rank, owner_id, col in owners.candidates.get((row.vin, row.date, row.figure), []):
            if (col, owner_id) not in owned:
                owned.add((col, owner_id))
                placed[row.id] = (col, owner_id)
                break
    return placed


def _tally(counts: Counter[str]) -> str:
    return ", ".join(f"{k} {n}" for k, n in sorted(counts.items())) or "none"


def _backfill(conn: Connection, table_name: str, owners: _Owners) -> None:
    readings = _readings(table_name)
    owner_cols = _TABLE_COLUMNS[table_name]
    has_figure = table_name == "odometer_records"
    rows = [
        _Row(
            id=r["id"],
            vin=r["vin"],
            date=r["date"],
            notes=r["notes"],
            source=r["source"],
            figure=_figure(r["odometer_km"]) if has_figure else None,
            owners={c: r[c] for c in owner_cols},
        )
        for r in conn.execute(select(readings).order_by(readings.c.id)).mappings()
    ]

    # Pass 1: link what can be linked, so pass 2 sees who owns a row.
    final: dict[int, _Link] = {}
    orphans: list[_Row] = []
    orphan_ids: set[int] = set()
    linked: Counter[str] = Counter()
    unowned: Counter[str] = Counter()
    typed = 0
    pruned: dict[int, dict[str, int | None]] = {}
    recut: dict[int, str | None] = {}
    for row in rows:
        decided = _classify(table_name, row, owners)
        if decided == _LEAVE and _synced(row):
            # A sync wrote it, so any marker text in its note is leftover, owner or not.
            notes = _strip(row.notes)
            if notes != row.notes:
                recut[row.id] = notes
        elif decided == _ORPHAN:
            orphans.append(row)
            orphan_ids.add(row.id)
        elif decided == _TYPED:
            typed += 1
            # A typed note stays, but a column naming nothing on this vin doesn't.
            live = _live(row, owners)
            if live != row.owners:
                pruned[row.id] = live
                dead = ", ".join(
                    f"{c} {v}" for c, v in row.owners.items() if v is not None and live[c] is None
                )
                logger.info(
                    "167: %s #%d keeps its typed note, cleared %s", table_name, row.id, dead
                )
        elif isinstance(decided, _Link):
            final[row.id] = decided
            (linked if decided.col is not None else unowned)[decided.source] += 1

    rows = [replace(r, owners=pruned[r.id]) if r.id in pruned else r for r in rows]

    # Every owner some row keeps after pass 1, the untouched rows' included.
    owned = {
        (c, v)
        for row in rows
        if row.id not in final and row.id not in orphan_ids
        for c, v in row.owners.items()
        if v is not None
    } | {
        (link.col, link.owner_id)
        for link in final.values()
        if link.col is not None and link.owner_id is not None
    }

    # Rows each fuel, visit and DEF owner keeps after pass 1, linked or untouched.
    duplicated = Counter(
        (link.col, link.owner_id)
        for link in final.values()
        if link.col in _CANDIDATE_RANK and link.owner_id is not None
    ) + Counter(
        (c, v)
        for row in rows
        if row.id not in final and row.id not in orphan_ids
        for c, v in row.owners.items()
        if c in _CANDIDATE_RANK and v is not None
    )
    for (col, owner_id), n in sorted(duplicated.items()):
        if n > 1:
            logger.warning("167: %s %s %d owns %d rows", table_name, col, owner_id, n)

    # Pass 2: orphans take a rowless owner of their day and figure, else go manual.
    placed = _place(orphans, owners, owned) if has_figure else {}
    reassigned: list[int] = []
    cleared: list[int] = []
    for row in orphans:
        notes = _strip(row.notes)
        if row.id in placed:
            col, owner_id = placed[row.id]
            final[row.id] = _Link(_CANDIDATE_KIND[col], col, owner_id, notes)
            reassigned.append(row.id)
        else:
            final[row.id] = _Link("manual", None, None, notes)
            cleared.append(row.id)

    for row_id, live in pruned.items():
        conn.execute(update(readings).where(readings.c.id == row_id).values(**live))
    for row_id, notes in recut.items():
        conn.execute(update(readings).where(readings.c.id == row_id).values(notes=notes))

    by_id = {row.id: row for row in rows}
    for row_id, link in final.items():
        row = by_id[row_id]
        values: dict[str, Any] = {c: link.owner_id if c == link.col else None for c in owner_cols}
        values |= {"source": link.source, "notes": link.notes}
        if values == {"source": row.source, "notes": row.notes} | row.owners:
            continue
        conn.execute(update(readings).where(readings.c.id == row_id).values(**values))

    logger.info(
        "167: %s: linked %s; unowned %s; reassigned %d %s; cleared %d %s; "
        "hand-typed markers left alone %d; hand-typed, dead owner columns cleared %d",
        table_name,
        _tally(linked),
        _tally(unowned),
        len(reassigned),
        sorted(reassigned),
        len(cleared),
        sorted(cleared),
        typed - len(pruned),
        len(pruned),
    )
    if recut:
        logger.info(
            "167: %s: marker text cut from %d synced notes %s",
            table_name,
            len(recut),
            sorted(recut),
        )


def upgrade(conn: Connection) -> None:
    """Move every marker into its owner column, then place or clear the orphans."""
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    present = [t for t in _TABLE_COLUMNS if t in tables]
    for table_name in present:
        columns = {c["name"] for c in inspector.get_columns(table_name)}
        missing = sorted(set(_TABLE_COLUMNS[table_name]) - columns)
        if missing:
            # 166 is FATAL and runs first, so only a hand run out of order lands here.
            raise RuntimeError(f"167: {table_name} has no {', '.join(missing)}; run 166 first")

    owners = _load_owners(conn, tables)
    for table_name in present:
        _backfill(conn, table_name, owners)
