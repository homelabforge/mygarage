"""The maintenance lifecycle: rules, anchors, reconciliation, completion, packs.

    MaintenanceRule (WHEN)  ->  typed ServiceLineItem (WHAT HAPPENED)  ->  Reminder (WHAT IS NEXT)

Everything here is idempotent by construction: a reconcile writes only what
differs, so a hook that runs twice, an import replayed, or a pack applied
again changes nothing the second time. The design (with its codex review
record) is `documents/obsidian/builds/mygarage/plans/2026-09-16-v3.5.0-maintenance-lifecycle-design.md`.

Concurrency: `reconcile_vehicle`, `complete_reminder`, `apply_pack` and
`reconcile_duplicates` take `lock_vehicle_for_write` after the route's
authorisation and before their first read, and commit once. Two hooks racing
on one vehicle therefore serialise, and `uq_reminders_rule_pending` is the
backstop.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from fastapi import HTTPException
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import Base, refresh_if_expired
from app.models.maintenance_rule import MaintenanceRule
from app.models.reminder import Reminder
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.schemas.maintenance import (
    AnchorCandidate,
    AnchorChoice,
    AnchorProposal,
    ApplyPackPreview,
    DuplicateGroup,
    IntervalOverride,
    MaintenanceRuleCreate,
    MaintenanceRuleUpdate,
    PackItemPlan,
    ReconcileDuplicatesRequest,
    ReminderCompleteRequest,
)
from app.schemas.reminder import ReminderCompleteResponse, ReminderCreate, ReminderUpdate
from app.schemas.reminder_pack import ReminderPackDetail, ReminderPackItem
from app.services.hours_service import nearest_hours
from app.services.maintenance_recurrence import (
    Anchor,
    HasIntervals,
    Thresholds,
    add_interval,
    has_time_interval,
    next_thresholds,
    pair_fits,
)
from app.services.odometer_service import nearest_odometer
from app.services.reminder_service import (
    enrich_with_estimate,
    get_current_hours,
    get_current_mileage,
    validate_reminder_state,
)
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils.datetime_utils import utc_now
from app.utils.household_time import household_today
from app.utils.logging_utils import sanitize_for_log
from app.utils.maintenance_types import (
    STATE_INSPECTION,
    get_compiled,
    is_valid_code,
    label_for,
    normalise,
    resolve_type,
)

if TYPE_CHECKING:
    from app.services.inspection_schedule_service import CyclePlan, EnginePlan, SyncResult

logger = logging.getLogger(__name__)

ACTIVE_STATUS = "pending"

#: The 422 for a recurrence whose intervals have no reading to count from.
NO_DUE_TARGET = "The recurrence produces no due target from the available readings"
#: A create's start on the automatic inspection reminder (I3, F-3, F-4, OQ6, R1-H3).
START_NEEDS_DATE = (
    "The automatic inspection reminder counts from the inspection date; give the date it was done"
)
START_OUT_OF_ORDER = (
    "The last inspection date has to be after the newest inspection on record, and not in "
    "the future"
)
START_OTHER_TYPE = "That service is recorded as another type of work"
START_OWNED_ELSEWHERE = "That service already belongs to another repeating reminder"
#: The 422 for a pack naming one service for two of its items (R1-H5).
PACK_SHARED_SERVICE = (
    "One service can count for only one of the pack's reminders. Pick it for one of them"
)
#: The 409 for a one-off made repeating beside the engine's stopped rule (OQ7).
ENGINE_ALREADY_TRACKS = (
    "The automatic inspection reminder already tracks this type. Switch its repeat back on, "
    "or add a new repeating reminder of this type instead"
)


# ============================================================================
#  Rules
# ============================================================================


async def rules_of_type(db: AsyncSession, vin: str, maintenance_type: str) -> list[MaintenanceRule]:
    """Every rule of `maintenance_type` on the vehicle, active or not, oldest first."""
    result = await db.execute(
        select(MaintenanceRule)
        .where(MaintenanceRule.vin == vin, MaintenanceRule.maintenance_type == maintenance_type)
        .order_by(MaintenanceRule.id)
    )
    return list(result.scalars().all())


async def list_rules(db: AsyncSession, vin: str) -> list[MaintenanceRule]:
    """Every rule on the vehicle, active first, then by title."""
    result = await db.execute(
        select(MaintenanceRule)
        .where(MaintenanceRule.vin == vin)
        .order_by(MaintenanceRule.is_active.desc(), MaintenanceRule.title, MaintenanceRule.id)
    )
    return list(result.scalars().all())


async def get_rule_or_404(db: AsyncSession, vin: str, rule_id: int) -> MaintenanceRule:
    """A rule scoped to the vehicle, or 404."""
    result = await db.execute(
        select(MaintenanceRule).where(MaintenanceRule.id == rule_id, MaintenanceRule.vin == vin)
    )
    rule = result.scalar_one_or_none()
    if rule is None:
        raise HTTPException(status_code=404, detail="Maintenance rule not found")
    return rule


_INTERVAL_NAMES = ("interval_km", "interval_months", "interval_days", "interval_hours")


def _intervals_of(spec: HasIntervals) -> tuple[Any, ...]:
    """The four intervals of a rule or a request, in one comparable tuple."""
    return tuple(getattr(spec, name) for name in _INTERVAL_NAMES)


def apply_intervals(rule: MaintenanceRule, spec: HasIntervals) -> bool:
    """Copy the intervals of `spec` onto `rule`; True when something changed."""
    changed = False
    for name in _INTERVAL_NAMES:
        value = getattr(spec, name)
        if getattr(rule, name) != value:
            setattr(rule, name, value)
            changed = True
    return changed


#: The `source` of a rule the country-profile inspection engine manages (#211).
ENGINE_RULE_SOURCE = "inspection"
#: The maintenance type the engine schedules (`app.utils.maintenance_types`).
ENGINE_RULE_TYPE = STATE_INSPECTION


def is_engine_rule(rule: MaintenanceRule) -> bool:
    """Whether the inspection engine owns this rule: its source AND its type (EP).

    A stray with the engine's source on another type (an import, an old
    retype) is a person's rule for every check.
    """
    return rule.source == ENGINE_RULE_SOURCE and rule.maintenance_type == ENGINE_RULE_TYPE


def write_pair(rule: MaintenanceRule, offset: int | None, anchor_date: date | None) -> None:
    """Store the rule's kept due offset and the anchor date it's bound to.

    An offset of 0 or None stores NULL for both, and so does one that lands
    off the calendar (`pair_fits`): the importer refuses that pair, so the app
    never writes one either. Only a column that changes is written, so a
    second pass with the same pair issues no UPDATE.
    """
    if (
        offset
        and anchor_date is not None
        and not pair_fits(rule, anchor_date, offset, rule.lead_days)
    ):
        logger.warning(
            "Rule %s: a due offset of %s days from %s lands off the calendar, dropped",
            rule.id,
            offset,
            anchor_date,
        )
        offset = None
    if not offset:
        offset, anchor_date = None, None
    if rule.due_offset_days != offset:
        rule.due_offset_days = offset
    if rule.due_offset_anchor_date != anchor_date:
        rule.due_offset_anchor_date = anchor_date


def _clear_pair(rule: MaintenanceRule) -> None:
    """Drop the rule's kept due offset: the reminder counts plainly from its anchor."""
    write_pair(rule, None, None)


def _due_offset_of(rule: HasIntervals, anchor: Anchor) -> int:
    """The rule's kept due offset for `anchor`: 0 unless the pair is bound to its date.

    Any source counts (a takeover keeps the date it showed, D9a). It's getattr
    because HasIntervals is also IntervalsShape, which has no such columns, and
    pyright flags them on that half.
    """
    if getattr(rule, "due_offset_anchor_date", None) != anchor.date:
        return 0
    return getattr(rule, "due_offset_days", None) or 0


def _rename_engine_pending(rule: MaintenanceRule, pending: Reminder | None, title: str) -> None:
    """A new title on the engine's rule goes onto its pending reminder too.

    The sync copies the rule's title over anyway; this saves the wait. Only
    the engine's: a person's rule never renamed its reminder.
    """
    if is_engine_rule(rule) and pending is not None and pending.title != title:
        pending.title = title


async def _regular_cycle_of(
    db: AsyncSession, vin: str, on: date, *, after_test: bool
) -> tuple[int, int | None] | str:
    """The car's regular inspection cycle at its age on `on`, in months, and
    that cycle's lead days, else the data gap reason (`regular_cycle`).
    `after_test`: `on` is a test, so the window is the one before the due
    date after it; otherwise `on` is that due date."""
    # Lazy: inspection_schedule_service imports this module.
    from app.services.inspection_schedule_service import lead_days_for, regular_cycle

    found = await regular_cycle(db, vin, on)
    if isinstance(found, str):
        return found
    months, rules = found
    due = add_interval(on, months, None) if after_test else on
    return months, lead_days_for(rules, due)


def _takeover_on(keep_due: date | None, pending: Reminder | None) -> date | None:
    """The day a regular-cycle takeover reads the car's age on: the date it
    keeps, else the pending reminder's due date, else None (today, as a test)."""
    return keep_due or (pending.due_date if pending is not None else None)


async def _takeover_cycle(
    db: AsyncSession,
    vin: str,
    keep_due: date | None,
    pending: Reminder | None,
    *,
    start: date | None = None,
) -> tuple[int, int | None] | str:
    """The regular cycle a takeover hands over, in months, with its lead days,
    else the data gap reason.

    One answer for `_take_over` and the pack's preview. A `start` the caller
    records is a test, so the age is the one on it (R1-H3). With no date at
    all (a mileage-only one-off, a dismissed rule) it's the age today, as a test.
    """
    if start is not None:
        return await _regular_cycle_of(db, vin, start, after_test=True)
    on = _takeover_on(keep_due, pending)
    return await _regular_cycle_of(db, vin, on or household_today(), after_test=on is None)


async def _take_over(
    db: AsyncSession,
    rule: MaintenanceRule,
    source: str,
    *,
    engine: bool,
    keep_due: date | None,
    one_off: bool = False,
    regular: bool = False,
    start: date | None = None,
) -> None:
    """A person changed what the engine's rule counts: from now on it is theirs (B7, F-1).

    `engine` is `is_engine_rule` read by the caller BEFORE it changed anything:
    a retype would make it false by the time this runs (R1-F1).

    An interval or a type, or a switch-on the engine can't schedule because
    it's off (`disabled`, `archived`). A title isn't one, and neither is
    switching the rule off. The rule takes the caller's source, and its
    pending reminder loses the engine's mark, so the engine leaves both alone.

    `keep_due` is the pending reminder's due date from before the edit (D9a):
    the kept pair makes the reminder land on it again from its anchor. None
    counts plainly from the anchor instead. A retype keeps the intervals it
    had, and the pending reminder loses its re-test flag either way.
    `one_off`, a stopped repeat with the owner's own due values, keeps those.

    `regular`: the rule still has the engine's intervals, which were its
    cycle's (a first test's four years, a re-test's weeks), not the person's.
    It gets the car's regular cycle instead, at the age on `start` (a test
    the caller records, which leaves no date to keep), else on the date it
    keeps, else on the pending reminder's due date, else with nothing pending
    on the rule's newest event, which the reconcile counts from (F-1), with
    that cycle's window.
    Without the data for one, a switch-on is `EngineDataGap`, raised before
    this writes anything (R1-H1); a caller that wrote first (a PUT, a merge)
    relies on the request's rollback for that. A one-off keeps the intervals
    it had.
    """
    if not engine or source == ENGINE_RULE_SOURCE:
        return
    if start is not None:
        keep_due = None
    pending = await _pending_reminder(db, rule.id)
    if regular and start is None and keep_due is None and pending is None:
        newest = await best_anchor(db, rule)
        start = newest.date if newest is not None else None
    cycle = None
    if regular:
        cycle = await _takeover_cycle(db, rule.vin, keep_due, pending, start=start)
        if isinstance(cycle, str):
            if not one_off:
                raise _gap_error(cycle)
            cycle = None
    rule.source = source
    rule.inspection_pause_reason = None
    anchor = anchor_of(pending) if pending is not None else None
    if cycle is not None:
        rule.interval_months, rule.lead_days = cycle
        # PT and LU count a re-test in days, and add_interval adds both.
        rule.interval_days = None
    if keep_due is not None and anchor is not None and has_time_interval(rule):
        plain = add_interval(anchor.date, rule.interval_months, rule.interval_days)
        write_pair(rule, (keep_due - plain).days, anchor.date)
    else:
        _clear_pair(rule)
    if pending is None:
        return
    if pending.source == ENGINE_RULE_SOURCE:
        pending.source = None
    if pending.retest:
        pending.retest = False
    if anchor is not None and not one_off:
        await _reanchor(db, pending, rule, anchor)


class _SwitchOnNotScheduledError(Exception):
    """The sync didn't schedule the rule, so its savepoint rolls back."""

    def __init__(self, result: SyncResult | None) -> None:
        super().__init__(result.action if result is not None else "no vehicle")
        self.result = result


async def _engine_sync(db: AsyncSession, rule: MaintenanceRule, *rows: Base) -> SyncResult | None:
    """Sync first: the engine's own reminder before a person's re-arm applies (I2).

    Runs the inspection sync with `force_reactivate` in a savepoint, so the
    edit that follows holds the engine's fresh pending reminder (with its
    date and pair) instead of guessing which cycle a dismissed one belonged
    to. Anything but this rule scheduled rolls the savepoint back. Returns
    the `SyncResult` for OT's dispatch (`_switch_on_outcome`), or None when
    the sync raised. `rule` and `rows` are reloaded if the rollback expired them.
    """
    # Lazy: inspection_schedule_service imports this module.
    from app.services.inspection_schedule_service import sync_vehicle_by_vin

    vin = rule.vin
    rule_id = rule.id
    result: SyncResult | None = None
    try:
        # begin_nested flushes first, so what the request wrote before this stays.
        async with db.begin_nested():
            result = await sync_vehicle_by_vin(db, vin, force_reactivate=True)
            if (
                result is None
                or result.action != "scheduled"
                or result.rule_id != rule_id
                or result.reminder_id is None
            ):
                raise _SwitchOnNotScheduledError(result)
        return result
    except _SwitchOnNotScheduledError as outcome:
        logger.info(
            "Inspection rule %s on %s switched on without a sync: %s",
            rule_id,
            sanitize_for_log(vin),
            outcome,
        )
        result = outcome.result
    except Exception as exc:  # noqa: BLE001 - the edit goes on without the engine's reminder
        logger.error(
            "Inspection schedule sync failed for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(exc),
        )
        result = None
    # The rollback expired what the sync touched, and reading that in async
    # raises MissingGreenlet.
    for row in (rule, *rows):
        await refresh_if_expired(db, row)
    return result


async def _engine_switch_on(
    db: AsyncSession, rule: MaintenanceRule, *rows: Base
) -> SyncResult | None:
    """`_engine_sync` for the engine's inactive rule; None for any other rule."""
    if not is_engine_rule(rule) or rule.is_active:
        return None
    return await _engine_sync(db, rule, *rows)


#: The engine is off for this vehicle: a person's re-arm takes the rule over.
_OFF_REASONS = frozenset({"disabled", "archived"})
#: The engine lacks data it needs: a person's re-arm waits for it (R1-Q1).
DataGapReason = Literal["no_profile", "no_schedule", "no_first_registration_date"]
_DATA_GAP_REASONS: frozenset[str] = frozenset(get_args(DataGapReason))

SwitchOnOutcome = Literal["scheduled", "takeover", "gap", "plain"]


def _switch_on_outcome(result: SyncResult | None, rule: MaintenanceRule) -> SwitchOnOutcome:
    """OT: what a person's sync first leads to.

    Read off the reason whenever the engine paused or skipped this very rule
    (an inactive rule comes back `skipped` with the same reason). Anything
    else (an error, another rule's result) goes on plainly, as before.
    """
    if result is None:
        return "plain"
    if result.action == "scheduled" and result.rule_id == rule.id:
        return "scheduled"
    if result.action in ("paused", "skipped") and result.rule_id is not None:
        if result.reason in _OFF_REASONS:
            return "takeover"
        if result.reason in _DATA_GAP_REASONS:
            return "gap"
    return "plain"


#: What a person must add before the engine can schedule the reminder they re-armed.
DATA_GAP_DETAILS = {
    "no_first_registration_date": (
        "The automatic inspection reminder needs the vehicle's first registration date. "
        "Add it to the vehicle, then try again"
    ),
    "no_profile": (
        "The automatic inspection reminder needs a registration country the app has "
        "inspection rules for. Set the vehicle's country, then try again"
    ),
    "no_schedule": (
        "The automatic inspection reminder has no schedule for this vehicle's type and fuel "
        "in its country. Correct the vehicle type or fuel, then try again"
    ),
}


class EngineDataGap(HTTPException):
    """A person re-armed the engine's rule, but the engine lacks data to schedule it.

    A 422 naming what to add; nothing is written (the route never commits).
    A pack skips the item and a line item's follow-up returns no reminder.
    """

    reason: str


def _gap_error(reason: str) -> EngineDataGap:
    """The 422 naming what the engine lacks, with the reason kept for a log line."""
    gap = EngineDataGap(status_code=422, detail=DATA_GAP_DETAILS[reason])
    gap.reason = reason
    return gap


def _data_gap(result: SyncResult | None) -> EngineDataGap:
    """The 422 for a sync first that came back short of data (`_switch_on_outcome` said 'gap')."""
    assert result is not None and result.reason is not None  # a gap has its reason
    return _gap_error(result.reason)


@dataclass(frozen=True)
class RuleResolution:
    """What `ensure_rule` did: 'create', 'reuse' or 'reactivate'."""

    rule: MaintenanceRule
    action: str


def _rule_conflict(maintenance_type: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=(
            f"Two maintenance rules of type '{maintenance_type}' exist on this vehicle; "
            "edit one of them instead of adding a third"
        ),
    )


async def _ensure_engine_rule(
    db: AsyncSession,
    rule: MaintenanceRule,
    rows: tuple[Base, ...],
    *,
    intervals: HasIntervals,
    source: str,
    source_pack_id: str | None,
    source_pack_key: str | None,
    start: date | None,
) -> RuleResolution:
    """ER: a person's caller on the engine's rule.

    Their own intervals (the rule's STORED ones, before any sync): reused
    untouched while it's on (N-2); stopped, sync first and then OT. Other
    intervals make it theirs, counted plainly, with no sync (I4). `start` is
    a test the caller records: OT's regular cycle is the one at its age, and
    the kept reminder's date goes, as the new cycle counts from it (R1-H4).
    """
    was_active = rule.is_active
    if _intervals_of(intervals) != _intervals_of(rule):
        rule.is_active = True
        apply_intervals(rule, intervals)
        _clear_pair(rule)
        await _take_over(db, rule, source, engine=True, keep_due=None)
        if not was_active and source_pack_id is not None:
            rule.source_pack_id = source_pack_id
            rule.source_pack_key = source_pack_key
        return RuleResolution(rule, "reuse" if was_active else "reactivate")
    if was_active:
        return RuleResolution(rule, "reuse")

    result = await _engine_sync(db, rule, *rows)
    outcome = _switch_on_outcome(result, rule)
    if outcome == "scheduled":
        # Back on as the engine's, holding the sync's pending reminder.
        return RuleResolution(rule, "reuse")
    if outcome == "gap":
        raise _data_gap(result)
    if outcome == "takeover":
        # The engine is off here, so the person's switch-on is theirs, on the
        # regular cycle, keeping the date a kept reminder showed (D9a). First,
        # as it refuses without the data for that cycle and a line item's
        # follow-up goes on without it (R1-H1).
        pending = await _pending_reminder(db, rule.id)
        keep = pending.due_date if pending is not None else None
        await _take_over(db, rule, source, engine=True, keep_due=keep, regular=True, start=start)
        if source_pack_id is not None:
            rule.source_pack_id = source_pack_id
            rule.source_pack_key = source_pack_key
    elif await _pending_reminder(db, rule.id) is None:
        # The sync failed: on as the engine's, and the next sync tidies it.
        # Nobody holds the cycle a kept date was for.
        _clear_pair(rule)
    rule.is_active = True
    rule.inspection_pause_reason = None
    return RuleResolution(rule, "reactivate")


async def ensure_rule(
    db: AsyncSession,
    vin: str,
    *rows: Base,
    maintenance_type: str | None,
    title: str,
    intervals: HasIntervals,
    source: str,
    source_pack_id: str | None = None,
    source_pack_key: str | None = None,
    notes: str | None = None,
    start: date | None = None,
) -> RuleResolution:
    """The vehicle's rule for a type, reusing or reactivating before creating.

    Every ordinary path funnels through here so a type acquires a second rule
    only through the explicit rules endpoint (`create_rule`). With two rules
    already present there is no right answer and the caller gets a 409 (a
    pack plans around it first and skips the item).

    `intervals` are the intervals that WILL apply, and they are written
    unconditionally. There used to be an `update_intervals` flag here so a pack
    could leave an active rule's own numbers alone; the caller decides that now,
    because the caller is the only one that knows whether the user typed an
    override. `apply_intervals` compares before assigning, so handing back a
    rule's existing values writes nothing and does not touch `updated_at`.

    The engine's own rule reached by anyone else (the reminder form, a pack,
    a line item's follow-up) goes through `_ensure_engine_rule` (ER), which
    runs the engine's sync first on a switch-on and raises `EngineDataGap`
    when the engine lacks data. `rows` are what the caller holds that a
    rolled-back sync would expire. `start` is a test the caller records (a
    create's last done date, a pack's done today or service), which an
    off-engine takeover counts from. The sync's own call skips it.
    """
    if maintenance_type is not None:
        existing = await rules_of_type(db, vin, maintenance_type)
        if len(existing) >= 2:
            raise _rule_conflict(maintenance_type)
        if existing:
            rule = existing[0]
            if source != ENGINE_RULE_SOURCE and is_engine_rule(rule):
                return await _ensure_engine_rule(
                    db,
                    rule,
                    rows,
                    intervals=intervals,
                    source=source,
                    source_pack_id=source_pack_id,
                    source_pack_key=source_pack_key,
                    start=start,
                )
            if rule.is_active:
                # New intervals drop a kept date. Its own ones change nothing.
                if apply_intervals(rule, intervals):
                    _clear_pair(rule)
                return RuleResolution(rule, "reuse")
            rule.is_active = True
            # Another caller switching it back on starts a new cycle, so a
            # kept date has nothing to hold on to. The engine's sync keeps its own.
            if apply_intervals(rule, intervals) or source != ENGINE_RULE_SOURCE:
                _clear_pair(rule)
            if source_pack_id is not None:
                rule.source_pack_id = source_pack_id
                rule.source_pack_key = source_pack_key
            return RuleResolution(rule, "reactivate")

    rule = MaintenanceRule(
        vin=vin,
        maintenance_type=maintenance_type,
        title=title,
        source=source,
        source_pack_id=source_pack_id,
        source_pack_key=source_pack_key,
        notes=notes,
    )
    apply_intervals(rule, intervals)
    db.add(rule)
    await db.flush()
    return RuleResolution(rule, "create")


async def create_rule(db: AsyncSession, vin: str, data: MaintenanceRuleCreate) -> MaintenanceRule:
    """The explicit path: a new rule even when one of the type exists."""
    rule = MaintenanceRule(
        vin=vin,
        maintenance_type=data.maintenance_type,
        title=data.title,
        source="manual",
        notes=data.notes,
    )
    apply_intervals(rule, data)
    db.add(rule)
    await db.flush()
    await reconcile_rule(db, rule)
    return rule


async def _retype(
    db: AsyncSession,
    rule: MaintenanceRule,
    maintenance_type: str | None,
    *,
    keep_thresholds: bool = False,
) -> None:
    """Change what a rule tracks; its pending reminder follows.

    The pending reminder's anchor was an event of the OLD type, so it is not
    kept forward-only: the reminder re-anchors on this rule's newest event of
    the new type (`best_anchor`), else on a baseline. A kept due date goes too:
    its anchor was an event of the old type.

    `keep_thresholds`: a retype saved with the repeat stopped keeps the due
    values the reminder already holds (the form's, as sent), so only the
    anchor moves (R1-F4).

    A stray with the engine's source retyped INTO the inspection becomes the
    person's in the same step, so the engine never adopts it (Codex R2-H1).
    """
    if rule.maintenance_type == maintenance_type:
        return
    stray = rule.source == ENGINE_RULE_SOURCE and not is_engine_rule(rule)
    rule.maintenance_type = maintenance_type
    if stray and maintenance_type == ENGINE_RULE_TYPE:
        rule.source = "manual"
        rule.inspection_pause_reason = None
    _clear_pair(rule)
    await db.flush()
    pending = await _pending_reminder(db, rule.id)
    if pending is None:
        return
    pending.maintenance_type = maintenance_type
    if stray and pending.source == ENGINE_RULE_SOURCE:
        pending.source = None
    if pending.retest:
        # Counted from the new type's work now, so it's no inspection re-test.
        pending.retest = False
    anchor = await best_anchor(db, rule)
    if anchor is None:
        anchor = await baseline_anchor(db, rule.vin, household_today())
    if keep_thresholds:
        _set_anchor(pending, await resolve_readings(db, rule.vin, anchor, rule))
    else:
        await _reanchor(db, pending, rule, anchor)


async def update_rule(db: AsyncSession, rule: MaintenanceRule, data: MaintenanceRuleUpdate) -> None:
    """Patch a rule and recompute its pending reminder from its own anchor.

    A changed interval or type on the inspection engine's rule makes it the
    person's (F-11); switching it on or off, its title or its notes do not.
    A new title goes onto the engine's pending reminder too. A takeover keeps
    the pending reminder's due date unless the intervals changed (D9a).

    Switching the engine's rule back on runs its sync first. With its own
    intervals and no retype, OT decides the rest: the engine off makes it
    the person's on the regular cycle, missing data is `EngineDataGap`. New
    intervals or a retype make it the person's whatever the sync did (I4).
    Intervals compare with the STORED ones, from before the sync (R1-H1).
    """
    fields = data.model_fields_set
    # Before the sync or the retype changes them (R1-F1, R1-H1).
    engine = is_engine_rule(rule)
    stored = _intervals_of(rule)
    recurrence = data.recurrence if "recurrence" in fields else None
    intervals_changed = recurrence is not None and _intervals_of(recurrence) != stored
    retyped = "maintenance_type" in fields and data.maintenance_type != rule.maintenance_type
    regular_takeover = False
    if "is_active" in fields and data.is_active and not rule.is_active:
        result = await _engine_switch_on(db, rule)
        outcome = _switch_on_outcome(result, rule)
        if engine and not intervals_changed and not retyped:
            if outcome == "gap":
                raise _data_gap(result)
            regular_takeover = outcome == "takeover"
        if outcome != "scheduled" and await _pending_reminder(db, rule.id) is None:
            # Nobody holds the cycle the kept date was for.
            _clear_pair(rule)
    # Before the retype, which moves the pending reminder.
    before = await _pending_reminder(db, rule.id)
    kept = before.due_date if before is not None else None
    if "title" in fields and data.title is not None:
        # Still the engine's: the sync keeps a name it didn't issue.
        rule.title = data.title
        _rename_engine_pending(rule, before, data.title)
    if "maintenance_type" in fields:
        await _retype(db, rule, data.maintenance_type)
    if "notes" in fields:
        rule.notes = data.notes
    if recurrence is not None and intervals_changed:
        # Even when no column moves: the sync rebuilt the rule onto what was sent.
        apply_intervals(rule, recurrence)
        _clear_pair(rule)
    if "is_active" in fields and data.is_active is not None:
        rule.is_active = data.is_active
        rule.inspection_pause_reason = None
    if regular_takeover:
        await _take_over(db, rule, "manual", engine=True, keep_due=kept, regular=True)
    elif intervals_changed or retyped:
        await _take_over(
            db, rule, "manual", engine=engine, keep_due=None if intervals_changed else kept
        )
    await db.flush()
    if rule.is_active:
        await reconcile_rule(db, rule)


async def delete_rule(db: AsyncSession, rule: MaintenanceRule) -> str:
    """Remove a rule nothing references; deactivate one with history.

    Returns 'deleted' or 'deactivated'. A deactivated rule keeps counting as
    a rule of its type on purpose (see `best_anchor`).
    """
    referenced = await db.scalar(select(func.count(Reminder.id)).where(Reminder.rule_id == rule.id))
    if referenced:
        rule.is_active = False
        rule.inspection_pause_reason = None
        await db.flush()
        return "deactivated"
    await db.delete(rule)
    await db.flush()
    return "deleted"


# ============================================================================
#  Anchors
# ============================================================================


def _candidate(row: Any) -> AnchorCandidate:
    return AnchorCandidate(
        line_item_id=row.line_item_id,
        visit_id=row.visit_id,
        date=row.date,
        odometer_km=row.odometer_km,
        engine_hours=row.engine_hours,
        description=row.description,
        maintenance_type=row.maintenance_type,
    )


def _anchor_of_candidate(candidate: AnchorCandidate) -> Anchor:
    """The service anchor a history row stands for."""
    return Anchor(
        "service",
        candidate.date,
        candidate.odometer_km,
        candidate.engine_hours,
        candidate.line_item_id,
    )


def _history_query(vin: str):
    return (
        select(
            ServiceLineItem.id.label("line_item_id"),
            ServiceVisit.id.label("visit_id"),
            ServiceVisit.date.label("date"),
            ServiceVisit.odometer_km.label("odometer_km"),
            ServiceVisit.engine_hours.label("engine_hours"),
            ServiceLineItem.description.label("description"),
            ServiceLineItem.maintenance_type.label("maintenance_type"),
        )
        .join(ServiceVisit, ServiceLineItem.visit_id == ServiceVisit.id)
        .where(ServiceVisit.vin == vin)
        .order_by(ServiceVisit.date.desc(), ServiceVisit.id.desc(), ServiceLineItem.id.desc())
    )


async def typed_history(
    db: AsyncSession,
    vin: str,
    maintenance_type: str,
    *,
    for_rule_id: int | None,
    limit: int | None = None,
) -> list[AnchorCandidate]:
    """Line items of `maintenance_type` on the vehicle, newest first.

    A line item another rule's reminder references (as its anchor or as the
    work that completed it) is left out: a service one rule owns is never
    another rule's anchor.
    """
    other_rule: list[ColumnElement[bool]] = [Reminder.rule_id.isnot(None)]
    if for_rule_id is not None:
        other_rule.append(Reminder.rule_id != for_rule_id)
    # A reference only OWNS the line item while the two still agree on the
    # type. Retype a service and the reminder that used to count from it holds
    # a stale link; without this the service would belong to nobody.
    still_its_work = or_(
        Reminder.maintenance_type.is_(None),
        ServiceLineItem.maintenance_type.is_(None),
        Reminder.maintenance_type == ServiceLineItem.maintenance_type,
    )
    owned_elsewhere = (
        select(Reminder.line_item_id)
        .join(ServiceLineItem, ServiceLineItem.id == Reminder.line_item_id)
        .where(*other_rule, Reminder.line_item_id.isnot(None), still_its_work)
        .union(
            select(Reminder.completed_line_item_id)
            .join(ServiceLineItem, ServiceLineItem.id == Reminder.completed_line_item_id)
            .where(*other_rule, Reminder.completed_line_item_id.isnot(None), still_its_work)
        )
    )
    query = _history_query(vin).where(
        ServiceLineItem.maintenance_type == maintenance_type,
        ServiceLineItem.id.not_in(owned_elsewhere),
    )
    if limit is not None:
        query = query.limit(limit)
    rows = (await db.execute(query)).all()
    return [_candidate(row) for row in rows]


async def owned_by_another_rule(
    db: AsyncSession, line_item_id: int, maintenance_type: str, *, rule_id: int | None
) -> bool:
    """EL: whether another rule's reminder holds the line item as its own work.

    `typed_history`'s `owned_elsewhere`, read as if the item were typed
    `maintenance_type`, the type a pack's or a create's choice gives it: a
    reference whose type disagrees with that goes stale once it's typed.
    """
    hit = await db.scalar(
        select(Reminder.id)
        .where(
            *_held_elsewhere(maintenance_type, rule_id),
            or_(
                Reminder.line_item_id == line_item_id,
                Reminder.completed_line_item_id == line_item_id,
            ),
        )
        .limit(1)
    )
    return hit is not None


def _held_elsewhere(maintenance_type: str, rule_id: int | None) -> list[ColumnElement[bool]]:
    """EL's reminders: another rule's, of no type or of `maintenance_type`."""
    terms: list[ColumnElement[bool]] = [
        Reminder.rule_id.isnot(None),
        or_(Reminder.maintenance_type.is_(None), Reminder.maintenance_type == maintenance_type),
    ]
    if rule_id is not None:
        terms.append(Reminder.rule_id != rule_id)
    return terms


async def untyped_candidates(
    db: AsyncSession, vin: str, maintenance_type: str, *, rule_id: int | None, limit: int = 5
) -> list[AnchorCandidate]:
    """Recent untyped line items the type's own patterns match.

    These are the descriptions the classifier declined because two types
    claimed them ("Oil change and air filter"). The preview offers them so
    the owner can say which one this is; choosing one stamps its type. One
    another rule's reminder holds (EL) is left out in the query, before the
    limit, so held ones can't crowd out a free one (R1-F2).
    """
    compiled = get_compiled(maintenance_type)
    if compiled is None:
        return []
    patterns = compiled.include
    held = (
        select(Reminder.line_item_id)
        .where(*_held_elsewhere(maintenance_type, rule_id), Reminder.line_item_id.isnot(None))
        .union(
            select(Reminder.completed_line_item_id).where(
                *_held_elsewhere(maintenance_type, rule_id),
                Reminder.completed_line_item_id.isnot(None),
            )
        )
    )
    rows = (
        await db.execute(
            _history_query(vin)
            .where(ServiceLineItem.maintenance_type.is_(None), ServiceLineItem.id.not_in(held))
            .limit(200)
        )
    ).all()
    out: list[AnchorCandidate] = []
    for row in rows:
        text = normalise(row.description)
        if any(p.search(text) for p in patterns):
            out.append(_candidate(row))
            if len(out) >= limit:
                break
    return out


def another_type(work_type: str | None, tracked_type: str | None) -> bool:
    """Whether work recorded as `work_type` is another type than `tracked_type`.

    Both have to say: untyped work, or an untyped tracker, is never another type.
    """
    return work_type is not None and tracked_type is not None and work_type != tracked_type


def of_another_type(rule: MaintenanceRule, maintenance_type: str | None) -> bool:
    """Whether work recorded as `maintenance_type` is another type than `rule`
    tracks now, so it isn't the rule's history (the rule was retyped since)."""
    return another_type(maintenance_type, rule.maintenance_type)


async def _latest_completion(db: AsyncSession, rule: MaintenanceRule) -> Anchor | None:
    """The newest completion of this rule.

    A completion that wrote or linked a line item is a SERVICE anchor read
    from that line item's visit as it is now, so correcting the visit's date
    or odometer moves the anchor; the snapshot on the reminder is the fallback
    only when the line item is gone. Work of another type than the rule now
    tracks (the rule was retyped since) is not this rule's history: the done
    reminder's recorded type decides, which covers mark-only completions and
    completions whose line item was deleted, and a surviving line item of
    another type is skipped too.
    """
    result = await db.execute(
        select(Reminder).where(
            Reminder.rule_id == rule.id,
            Reminder.status == "done",
            Reminder.completed_date.isnot(None),
        )
    )
    best: Anchor | None = None
    for done in result.scalars().all():
        assert done.completed_date is not None
        if of_another_type(rule, done.maintenance_type):
            continue
        anchor: Anchor | None = None
        if done.completed_line_item_id is not None:
            found = await _anchor_from_line_item(db, rule.vin, done.completed_line_item_id)
            if found is not None:
                live, line_item = found
                if of_another_type(rule, line_item.maintenance_type):
                    continue
                anchor = live
        if anchor is None:
            anchor = Anchor(
                "completion", done.completed_date, done.completed_odometer_km, done.completed_hours
            )
        if best is None or _newer(anchor, best):
            best = anchor
    return best


def _newer(a: Anchor, b: Anchor) -> bool:
    """Whether `a` is the newer anchor.

    By date; on the same day the higher odometer is the later event (an
    odometer does not run backwards within a day), then a service record
    beats a bare completion, then the higher line item id.
    """
    if a.date != b.date:
        return a.date > b.date
    if a.odometer_km is not None and b.odometer_km is not None and a.odometer_km != b.odometer_km:
        return a.odometer_km > b.odometer_km
    if (a.kind == "service") != (b.kind == "service"):
        return a.kind == "service"
    return (a.line_item_id or 0) > (b.line_item_id or 0)


async def best_anchor(db: AsyncSession, rule: MaintenanceRule) -> Anchor | None:
    """The newest event this rule may count from (design section 5.2)."""
    candidates: list[Anchor] = []
    if rule.maintenance_type is not None:
        siblings = await rules_of_type(db, rule.vin, rule.maintenance_type)
        if len(siblings) == 1:
            history = await typed_history(
                db, rule.vin, rule.maintenance_type, for_rule_id=rule.id, limit=1
            )
            if history:
                candidates.append(_anchor_of_candidate(history[0]))
    completion = await _latest_completion(db, rule)
    if completion is not None:
        candidates.append(completion)
    if not candidates:
        return None
    best = candidates[0]
    for candidate in candidates[1:]:
        if _newer(candidate, best):
            best = candidate
    return best


async def _as_reconciled(
    db: AsyncSession, vin: str, maintenance_type: str | None, own: Anchor
) -> Anchor | None:
    """A reminder's anchor as `reconcile_rule`'s step 0 leaves it: a service
    re-read from its visit, or None when that service is gone or is another
    type's work (`of_another_type`), so it counts from the rule's newest event."""
    if own.kind != "service":
        return own
    if own.line_item_id is None:
        return None
    found = await _anchor_from_line_item(db, vin, own.line_item_id)
    if found is None:
        return own
    fresh, line_item = found
    return None if another_type(line_item.maintenance_type, maintenance_type) else fresh


def _counts_from(own: Anchor, newest: Anchor | None) -> date:
    """The date a pending reminder anchored on `own` counts from once
    `reconcile_rule` has seen the rule's newest event, the same pick as a
    pack's `effective`: a newer event completes it, and any real event
    replaces a placeholder baseline."""
    if newest is not None and (newest.date > own.date or own.kind == "baseline"):
        return newest.date
    return own.date


async def _fill_readings(
    db: AsyncSession,
    vin: str,
    on: date,
    odometer: Decimal | None,
    hours: Decimal | None,
    *,
    need_odometer: bool,
    need_hours: bool,
) -> tuple[Decimal | None, Decimal | None]:
    """A missing reading that is needed comes from the record nearest `on`,
    else from the vehicle's current one. A reading given, or not needed, is
    returned as it came."""
    if odometer is None and need_odometer:
        record = await nearest_odometer(db, vin, on)
        odometer = record.odometer_km if record is not None else await get_current_mileage(vin, db)
    if hours is None and need_hours:
        hours = await nearest_hours(db, vin, on)
        if hours is None:
            hours = await get_current_hours(vin, db)
    return odometer, hours


async def resolve_readings(
    db: AsyncSession, vin: str, anchor: Anchor, rule: HasIntervals
) -> Anchor:
    """Fill a reading the anchor lacks and the rule needs from the nearest record.

    A visit logged without an odometer still anchors a mileage rule on the
    reading closest to its date. A reading the rule does not use is left
    alone: the snapshot records what the service knew.
    """
    odometer, hours = await _fill_readings(
        db,
        vin,
        anchor.date,
        anchor.odometer_km,
        anchor.hours,
        need_odometer=rule.interval_km is not None,
        need_hours=rule.interval_hours is not None,
    )
    if odometer == anchor.odometer_km and hours == anchor.hours:
        return anchor
    return Anchor(anchor.kind, anchor.date, odometer, hours, anchor.line_item_id)


@dataclass(frozen=True)
class CurrentReadings:
    """The vehicle's current odometer and hours, read once and handed around."""

    km: Decimal | None
    hours: Decimal | None


async def current_readings(db: AsyncSession, vin: str) -> CurrentReadings:
    """The vehicle's current odometer (km) and engine hours, either may be None."""
    return CurrentReadings(await get_current_mileage(vin, db), await get_current_hours(vin, db))


async def baseline_anchor(
    db: AsyncSession, vin: str, today: date, readings: CurrentReadings | None = None
) -> Anchor:
    """Nothing on record: today's date and the current readings, stored once.

    Pass `readings` when the caller already has them; otherwise they're read here.
    """
    if readings is None:
        readings = await current_readings(db, vin)
    return Anchor("baseline", today, readings.km, readings.hours)


def anchor_of(reminder: Reminder) -> Anchor | None:
    """The anchor a reminder carries, or None for a legacy one without."""
    if reminder.anchor_kind is None or reminder.anchor_date is None:
        return None
    return Anchor(
        reminder.anchor_kind,
        reminder.anchor_date,
        reminder.anchor_odometer_km,
        reminder.anchor_hours,
        reminder.line_item_id if reminder.anchor_kind == "service" else None,
    )


def _set_anchor(reminder: Reminder, anchor: Anchor) -> bool:
    changed = False
    values = {
        "anchor_kind": anchor.kind,
        "anchor_date": anchor.date,
        "anchor_odometer_km": anchor.odometer_km,
        "anchor_hours": anchor.hours,
        "line_item_id": anchor.line_item_id if anchor.kind == "service" else reminder.line_item_id,
    }
    for name, value in values.items():
        if getattr(reminder, name) != value:
            setattr(reminder, name, value)
            changed = True
    return changed


def _set_thresholds(reminder: Reminder, thresholds: Thresholds) -> bool:
    changed = False
    values = {
        "due_date": thresholds.due_date,
        "due_mileage_km": thresholds.due_mileage_km,
        "due_hours": thresholds.due_hours,
        "reminder_type": thresholds.reminder_type,
    }
    for name, value in values.items():
        if getattr(reminder, name) != value:
            setattr(reminder, name, value)
            changed = True
    return changed


async def _reanchor(
    db: AsyncSession, reminder: Reminder, rule: HasIntervals, anchor: Anchor
) -> Anchor:
    """Point `reminder` at `anchor` (readings filled) and recompute its thresholds.

    The one write path for "this reminder now counts from here"; every
    caller that is not creating or completing a reminder goes through it.
    """
    resolved = await resolve_readings(db, reminder.vin, anchor, rule)
    _set_anchor(reminder, resolved)
    thresholds = next_thresholds(rule, resolved, offset_days=_due_offset_of(rule, resolved))
    if thresholds is not None:
        _set_thresholds(reminder, thresholds)
    return resolved


async def reanchor_pending(
    db: AsyncSession, reminder: Reminder, rule: HasIntervals, anchor: Anchor
) -> Anchor:
    """`_reanchor` for the inspection engine, which computes its own anchor
    (a theoretical due date) rather than reading one off the history."""
    return await _reanchor(db, reminder, rule, anchor)


def _complete(reminder: Reminder, anchor: Anchor) -> None:
    reminder.status = "done"
    reminder.completed_at = utc_now()
    reminder.completed_date = anchor.date
    reminder.completed_odometer_km = anchor.odometer_km
    reminder.completed_hours = anchor.hours
    reminder.completed_line_item_id = anchor.line_item_id
    # The cycle this snooze silenced is over; a rule's successor is a new
    # row and starts un-snoozed either way.
    reminder.snoozed_until = None
    if anchor.line_item_id is not None:
        # The service record says how the re-test went. Done with the flag still
        # on means it was ticked off without one, which counts as the pass (D-F).
        reminder.retest = False


async def _pending_reminder(db: AsyncSession, rule_id: int) -> Reminder | None:
    result = await db.execute(
        select(Reminder)
        .where(Reminder.rule_id == rule_id, Reminder.status == ACTIVE_STATUS)
        .order_by(Reminder.id)
    )
    return result.scalars().first()


async def pending_reminder(db: AsyncSession, rule_id: int) -> Reminder | None:
    """The rule's pending reminder, if any (the inspection engine's read)."""
    return await _pending_reminder(db, rule_id)


async def _anchor_from_line_item(
    db: AsyncSession, vin: str, line_item_id: int
) -> tuple[Anchor, ServiceLineItem] | None:
    """A service anchor from one of the vehicle's own line items."""
    row = (
        await db.execute(
            select(ServiceLineItem, ServiceVisit)
            .join(ServiceVisit, ServiceLineItem.visit_id == ServiceVisit.id)
            .where(ServiceLineItem.id == line_item_id, ServiceVisit.vin == vin)
        )
    ).first()
    if row is None:
        return None
    line_item, visit = row
    return (
        Anchor("service", visit.date, visit.odometer_km, visit.engine_hours, line_item.id),
        line_item,
    )


async def _line_item_anchor_or_raise(
    db: AsyncSession, vin: str, line_item_id: int, *, status: int
) -> tuple[Anchor, ServiceLineItem]:
    """`_anchor_from_line_item`, or an HTTP error for a line item that is not the vehicle's."""
    found = await _anchor_from_line_item(db, vin, line_item_id)
    if found is None:
        raise HTTPException(
            status_code=status,
            detail=f"Line item {line_item_id} does not belong to vehicle {vin}",
        )
    return found


async def create_reminder_for_rule(
    db: AsyncSession,
    rule: MaintenanceRule,
    anchor: Anchor,
    *,
    title: str | None = None,
    notes: str | None = None,
) -> Reminder | None:
    """A pending reminder for `rule` counting from `anchor`, or None if the
    rule produces no threshold from it."""
    anchor = await resolve_readings(db, rule.vin, anchor, rule)
    thresholds = next_thresholds(rule, anchor, offset_days=_due_offset_of(rule, anchor))
    if thresholds is None:
        logger.warning(
            "Rule %s on %s produces no threshold from its anchor; no reminder written",
            rule.id,
            sanitize_for_log(rule.vin),
        )
        return None
    reminder = Reminder(
        vin=rule.vin,
        rule_id=rule.id,
        maintenance_type=rule.maintenance_type,
        title=title or rule.title,
        notes=notes if notes is not None else rule.notes,
        status=ACTIVE_STATUS,
        reminder_type=thresholds.reminder_type,
        due_date=thresholds.due_date,
        due_mileage_km=thresholds.due_mileage_km,
        due_hours=thresholds.due_hours,
    )
    _set_anchor(reminder, anchor)
    db.add(reminder)
    await db.flush()
    return reminder


# ============================================================================
#  Reconciliation
# ============================================================================


async def reconcile_rule(
    db: AsyncSession,
    rule: MaintenanceRule,
    *,
    candidate: Anchor | None = None,
    today: date | None = None,
    readings: CurrentReadings | None = None,
) -> Reminder | None:
    """Bring the rule's pending reminder in line with the history (section 5.3).

    Returns the pending reminder afterwards (None when the rule cannot
    produce one). `candidate` overrides `best_anchor` for a caller that
    already knows the event, e.g. a typeless rule created from a line item.
    `readings` feeds a baseline so a caller looping over rules reads them once.
    Writes only what differs, so calling it again is a no-op.
    """
    if today is None:
        today = household_today()
    pending = await _pending_reminder(db, rule.id)

    # 0. Refresh a service-anchored reminder from its visit. When that service
    #    is no longer this rule's work, because the owner retyped it or deleted
    #    it, the reminder re-anchors on whatever history is left.
    retyped_away = False
    if pending is not None and pending.anchor_kind == "service":
        if pending.line_item_id is None:
            # The service this reminder counted from was deleted (the link is
            # ON DELETE SET NULL), so its snapshot describes a record that no
            # longer exists.
            retyped_away = True
        else:
            refreshed = await _anchor_from_line_item(db, rule.vin, pending.line_item_id)
            if refreshed is not None:
                anchor, line_item = refreshed
                if of_another_type(rule, line_item.maintenance_type):
                    retyped_away = True
                else:
                    _set_anchor(pending, await resolve_readings(db, rule.vin, anchor, rule))

    best = candidate if candidate is not None else await best_anchor(db, rule)

    if retyped_away and pending is not None:
        pending.line_item_id = None
        await _reanchor(
            db,
            pending,
            rule,
            best if best is not None else await baseline_anchor(db, rule.vin, today, readings),
        )
        return pending

    if best is None:
        if pending is None:
            return await create_reminder_for_rule(
                db, rule, await baseline_anchor(db, rule.vin, today, readings)
            )
        current = anchor_of(pending)
        if current is not None:
            # A reading the anchor lacked may exist by now (a pack applied
            # before the first odometer entry); keep the resolved snapshot.
            await _reanchor(db, pending, rule, current)
        return pending

    best = await resolve_readings(db, rule.vin, best, rule)

    if pending is None:
        return await create_reminder_for_rule(db, rule, best)

    current = anchor_of(pending)
    if current is None:
        # A legacy reminder without an anchor: a service newer than its own
        # creation completes it (section 5.3 step 4 with a NULL anchor date);
        # anything else it adopts as its anchor.
        created_on = pending.created_at.date() if pending.created_at else None
        if created_on is not None and best.date > created_on:
            _complete(pending, best)
            if not is_engine_rule(rule):
                # A kept date ends with its cycle. The engine's own rule is left to its sync.
                _clear_pair(rule)
            return await create_reminder_for_rule(db, rule, best)
        await _reanchor(db, pending, rule, best)
        return pending

    same_line_item = (
        best.line_item_id is not None
        and current.line_item_id is not None
        and best.line_item_id == current.line_item_id
    )
    replaces_baseline = current.kind == "baseline" and best.date <= current.date
    if same_line_item or replaces_baseline:
        # The same service seen again (its visit may have been edited), or a
        # placeholder that a real event on or before its date replaces:
        # re-anchor, no completion.
        if replaces_baseline and not is_engine_rule(rule):
            # A real event is a new start: a date kept on the placeholder
            # doesn't carry over to it. The engine's own rule is left to its sync.
            _clear_pair(rule)
        await _reanchor(db, pending, rule, best)
        return pending

    if best.date == current.date:
        # Two events on one day never complete each other. The later one
        # (`_newer`: higher odometer, then a service over a bare completion)
        # is the anchor, so an explicit "done today" at a higher reading keeps
        # precedence over an earlier same-day service, and a service logged at
        # the same reading as a mark-only completion takes over from it.
        picked = current if _newer(current, best) else best
        if (
            not is_engine_rule(rule)
            and current.line_item_id is not None
            and picked.line_item_id is not None
            and picked.line_item_id != current.line_item_id
        ):
            # Another service of the day took over, a new event, so a kept date
            # ends here. A restored anchor has no line item: that's the same
            # service found again, and the date stays.
            _clear_pair(rule)
        await _reanchor(db, pending, rule, picked)
        return pending

    if best.date > current.date:
        _complete(pending, best)
        if not is_engine_rule(rule):
            # A kept date ends with its cycle. The engine's own rule is left
            # to its sync.
            _clear_pair(rule)
        await db.flush()
        return await create_reminder_for_rule(db, rule, best)

    # best is older than the pending reminder's own anchor: nothing to do
    # beyond keeping its thresholds in step with the intervals.
    await _reanchor(db, pending, rule, current)
    return pending


async def reconcile_vehicle_unlocked(
    db: AsyncSession, vin: str, *, inspection_force_reactivate: bool = False
) -> None:
    """Reconcile every active rule; the caller holds the lock and commits.

    Then the country-profile inspection engine (#211) has its turn, so a
    service visit, an import or an explicit reconcile also brings the
    periodic inspection reminder up to date. Its failure is logged, never
    raised: a profile data error must not cost the other rules their
    reconcile.
    """
    result = await db.execute(
        select(MaintenanceRule)
        .where(MaintenanceRule.vin == vin, MaintenanceRule.is_active.is_(True))
        .order_by(MaintenanceRule.id)
    )
    for rule in result.scalars().all():
        await reconcile_rule(db, rule)
    await db.flush()

    from app.services.inspection_schedule_service import sync_vehicle_by_vin

    # Its own savepoint: a service-visit write runs this inside the visit's
    # transaction, so a failed statement here must not abort that transaction
    # on PostgreSQL and take the visit down with it.
    try:
        async with db.begin_nested():
            await sync_vehicle_by_vin(db, vin, force_reactivate=inspection_force_reactivate)
    except Exception as exc:  # noqa: BLE001 - the other rules are already reconciled
        logger.error(
            "Inspection schedule sync failed for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(exc),
        )
    await db.flush()


async def reconcile_vehicle(
    db: AsyncSession, vin: str, *, inspection_force_reactivate: bool = False
) -> None:
    """Lock, reconcile, commit, for the reconcile route and the two imports.

    Service-visit writes don't come through here: they call
    `reconcile_vehicle_unlocked` inside their own transaction. An import runs
    this after its rows are committed, so a failure is logged and the import
    stands; the next write or `POST .../reminders/reconcile` repairs from the
    same state.

    `inspection_force_reactivate` is for the writes that may turn the
    inspection engine back on (a country, a first registration date, the
    owner's preference): see `inspection_schedule_service.sync_vehicle`.
    """
    try:
        await lock_vehicle_for_write(db, vin)
        await reconcile_vehicle_unlocked(
            db, vin, inspection_force_reactivate=inspection_force_reactivate
        )
        await db.commit()
    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        logger.error(
            "Maintenance reconcile failed for %s: %s", sanitize_for_log(vin), sanitize_for_log(exc)
        )


# ============================================================================
#  Reminders created by hand or from a line item
# ============================================================================


async def create_recurring_reminder(db: AsyncSession, vin: str, data: ReminderCreate) -> Reminder:
    """A reminder with a recurrence: its rule, its anchor, its thresholds.

    The rule of the type is reused (intervals updated) or created. The anchor
    is the linked line item's visit, else the caller's `anchor` (a
    completion: "last done then"), else a baseline. If the rule already has a
    pending reminder, that reminder is the result: an explicit anchor moves it
    (a completion anchor is the owner's word), a baseline never does.

    On the engine's own rule with its own intervals a start is history the
    engine reads instead (`_engine_start`, I3), and the rule stays the engine's.
    """
    assert data.recurrence is not None
    # Before the rule lookup: two racing creates would otherwise both read no
    # rule of the type and create one each.
    await lock_vehicle_for_write(db, vin)
    explicit: Anchor | None = None
    line_item: ServiceLineItem | None = None
    if data.line_item_id is not None:
        explicit, line_item = await _line_item_anchor_or_raise(
            db, vin, data.line_item_id, status=400
        )
    elif data.anchor is not None and (
        data.anchor.date is not None
        or data.anchor.odometer_km is not None
        or data.anchor.hours is not None
    ):
        explicit = Anchor(
            "completion",
            data.anchor.date or household_today(),
            data.anchor.odometer_km,
            data.anchor.hours,
        )
    resolution = await ensure_rule(
        db,
        vin,
        maintenance_type=resolve_type(data.maintenance_type, data.title),
        title=data.title,
        intervals=data.recurrence,
        source="manual",
        notes=data.notes,
        start=explicit.date if explicit is not None else None,
    )
    rule = resolution.rule
    if resolution.action == "reuse":
        rule.title = data.title
        if data.notes is not None:
            rule.notes = data.notes

    reminder = await _pending_reminder(db, rule.id)
    if explicit is not None and is_engine_rule(rule):
        dated = line_item is not None or (data.anchor is not None and data.anchor.date is not None)
        if await _engine_start(db, rule, reminder, explicit, line_item, dated=dated):
            reminder = await _pending_reminder(db, rule.id)
            explicit = None
    if explicit is None and reminder is not None:
        # Newer history may complete this reminder and create its
        # successor; the result is whatever is pending afterwards.
        reminder = await reconcile_rule(db, rule)
    elif reminder is not None:
        assert explicit is not None  # the branch above
        await _reanchor(db, reminder, rule, explicit)
    elif explicit is not None:
        reminder = await create_reminder_for_rule(db, rule, explicit)
    else:
        reminder = await reconcile_rule(db, rule)
    anchor = anchor_of(reminder) if reminder is not None else None
    if reminder is not None and anchor is None:
        # An adopted one-off has no start, and the reconcile found none: it
        # counts from today, as switching its repeat on does (N-1).
        baseline = await baseline_anchor(db, vin, household_today())
        anchor = await _reanchor(db, reminder, rule, baseline)
    # A reused pending reminder (the engine's, after a switch-on) can survive
    # a reconcile that had nothing to count from, still on its old thresholds.
    if reminder is None or anchor is None or next_thresholds(rule, anchor) is None:
        raise HTTPException(
            status_code=422,
            detail=NO_DUE_TARGET,
        )
    reminder.title = data.title
    if data.notes is not None:
        reminder.notes = data.notes
    return reminder


async def _engine_start(
    db: AsyncSession,
    rule: MaintenanceRule,
    pending: Reminder | None,
    explicit: Anchor,
    line_item: ServiceLineItem | None,
    *,
    dated: bool,
) -> bool:
    """A create's start on the engine's rule, on its own intervals (C5-C7, C9, C11).

    The engine plans first (PL): missing data is `EngineDataGap`, and with
    the engine off (`disabled`, `archived`) the rule becomes the person's on
    the regular cycle at the start's age, and the start counts as theirs
    (False, Fable F-15, R1-H3).
    Otherwise the start is history: a chosen service is typed and read as it
    is, a date is a pass recorded on that day (RP), and the sync plans from
    it (True). A date has to come after the newest inspection on record of
    any kind, and can't be in the future (F-4).
    """
    # Lazy: inspection_schedule_service imports this module.
    from app.models.vehicle import Vehicle
    from app.services.inspection_schedule_service import plan_for

    vehicle = await db.get(Vehicle, rule.vin)
    assert vehicle is not None  # the route checked access to it
    found = await plan_for(db, vehicle)
    if found.reason in _DATA_GAP_REASONS:
        assert found.reason is not None  # in the set
        raise _gap_error(found.reason)
    if found.reason is not None:
        await _take_over(
            db, rule, "manual", engine=True, keep_due=None, regular=True, start=explicit.date
        )
        return False
    assert rule.maintenance_type is not None  # the engine's rule has its type
    if line_item is not None:
        # The service is the record (OQ6, R1-H3): typed this test, and no other rule's work.
        if of_another_type(rule, line_item.maintenance_type):
            raise HTTPException(status_code=422, detail=START_OTHER_TYPE)
        if await owned_by_another_rule(db, line_item.id, rule.maintenance_type, rule_id=rule.id):
            raise HTTPException(status_code=422, detail=START_OWNED_ELSEWHERE)
        if line_item.maintenance_type is None:
            line_item.maintenance_type = rule.maintenance_type
        await db.flush()
        await _engine_sync(db, rule, line_item)
        return True
    if not dated:
        raise HTTPException(status_code=422, detail=START_NEEDS_DATE)
    newest = found.history[-1].on if found.history else None
    if explicit.date > household_today() or (newest is not None and explicit.date <= newest):
        raise HTTPException(status_code=422, detail=START_OUT_OF_ORDER)
    if pending is None:
        pending = await reconcile_rule(db, rule)
    if pending is None:
        raise HTTPException(status_code=422, detail=NO_DUE_TARGET)
    await _record_pass(
        db, rule, pending, explicit.date, odometer=explicit.odometer_km, hours=explicit.hours
    )
    return True


async def create_reminder_for_line_item(
    db: AsyncSession,
    vin: str,
    line_item: ServiceLineItem,
    visit: ServiceVisit,
    data: ReminderCreate,
) -> Reminder | None:
    """A line item's follow-up reminder, anchored on ITS visit.

    Never on the client's idea of the current odometer, which is what put
    Mirage reminder 4 below its own service. With a recurrence, the line
    item's type gets a rule (or the existing one takes these intervals) and
    reconciliation from the typed history does the rest; a typeless line
    item is anchored explicitly. Without a recurrence it is a one-off with
    the client's thresholds and a service anchor snapshot. On the engine's
    stopped rule, with the engine short of data, there's no follow-up: None,
    and the visit still saves (OT, L3).
    """
    anchor = Anchor("service", visit.date, visit.odometer_km, visit.engine_hours, line_item.id)
    if data.recurrence is None:
        assert data.reminder_type is not None
        validate_reminder_state(
            data.reminder_type, data.due_date, data.due_mileage_km, data.due_hours
        )
        reminder = Reminder(
            vin=vin,
            line_item_id=line_item.id,
            maintenance_type=line_item.maintenance_type,
            title=data.title,
            reminder_type=data.reminder_type,
            due_date=data.due_date,
            due_mileage_km=data.due_mileage_km,
            due_hours=data.due_hours,
            notes=data.notes,
        )
        _set_anchor(reminder, anchor)
        db.add(reminder)
        await db.flush()
        return reminder

    try:
        resolution = await ensure_rule(
            db,
            vin,
            line_item,
            visit,
            maintenance_type=data.maintenance_type or line_item.maintenance_type,
            title=data.title,
            intervals=data.recurrence,
            source="service",
            notes=data.notes,
        )
    except EngineDataGap as gap:
        # The engine's stopped rule can't be scheduled yet. The visit still
        # saves, just with no reminder for this item (OT, L3).
        logger.info(
            "No follow-up for line item %s on %s: %s",
            line_item.id,
            sanitize_for_log(vin),
            gap.reason,
        )
        return None
    rule = resolution.rule
    if rule.maintenance_type is None:
        return await reconcile_rule(db, rule, candidate=anchor)
    return await reconcile_rule(db, rule)


async def update_reminder_recurrence(
    db: AsyncSession, reminder: Reminder, data: ReminderUpdate, *, due_changed: bool = False
) -> None:
    """Apply the recurrence and type parts of a reminder update.

    `recurrence: null` deactivates the rule; the reminder keeps its current
    thresholds as a one-off. A recurrence on a reminder without a rule gives
    it one (reusing the vehicle's rule of the type) and recomputes its
    thresholds from its own anchor. A hand-made one-off has none, so it counts
    from the rule's newest event, else from today, the same fallback a retype
    uses. Changed intervals, or switching the repeat back on, do the same, and
    a 422 refuses one that yields no due target. A done reminder keeps its
    history; the rule's pending reminder is reconciled instead.

    Switching the engine's rule back on runs its sync first, so the edit
    lands on the engine's own pending reminder (`_engine_switch_on`). With the
    rule's own STORED intervals and no retype, OT decides what a sync that
    doesn't schedule leads to (the engine off: the person's, regular cycle;
    missing data: `EngineDataGap`). A takeover keeps that reminder's due date
    unless the intervals changed (D9a).

    A new title alone is no takeover: it goes onto the engine's rule and its
    pending reminder, and the rule stays the engine's. With the repeat
    stopped, a new due value (`due_changed`, R2-H1) or a retype makes the
    pending reminder a one-off of the owner's, on the values it was saved with.
    """
    fields = data.model_fields_set
    rule = reminder.rule
    # Before the sync or a retype changes them (R1-F1, R1-H1).
    engine = rule is not None and is_engine_rule(rule)
    stored = _intervals_of(rule) if rule is not None else None
    recurrence = data.recurrence if "recurrence" in fields else None
    intervals_changed = recurrence is not None and _intervals_of(recurrence) != stored
    retyped = (
        rule is not None
        and "maintenance_type" in fields
        and rule.maintenance_type != data.maintenance_type
    )
    # What the form re-sends after a scheduled switch-on is no edit: it loaded
    # the inactive rule's title, from before the sync rebuilt it.
    same_title = False
    regular_takeover = False
    switch_on = rule is not None and not rule.is_active and recurrence is not None
    if switch_on:
        assert rule is not None  # switch_on checked it
        loaded_title = rule.title
        result = await _engine_switch_on(db, rule, reminder)
        outcome = _switch_on_outcome(result, rule)
        if outcome == "scheduled":
            same_title = data.title == loaded_title
        elif engine and not intervals_changed and not retyped:
            if outcome == "gap":
                raise _data_gap(result)
            regular_takeover = outcome == "takeover"
        if outcome != "scheduled" and await _pending_reminder(db, rule.id) is None:
            # Nobody holds the cycle the kept date was for. A stopped repeat
            # still holds its reminder, and the date is that reminder's.
            _clear_pair(rule)
    # After the switch-on, which can complete this very reminder, and before a
    # retype, which moves the pending one.
    before = await _pending_reminder(db, rule.id) if rule is not None else None
    kept = before.due_date if before is not None else None
    # The owner's own due value on the pending reminder, not a done row's history.
    owns_date = due_changed and before is not None and reminder is before
    # Same for a title or notes: a done or dismissed row keeps its own (N-3).
    # Switching the repeat back on from a row is the owner naming the rule.
    names_rule = switch_on or (
        reminder.status == ACTIVE_STATUS and (before is None or reminder is before)
    )
    # The engine's stopped rule's pending row, saved with no repeat: the form
    # sends no recurrence for it, and the API can send an explicit null (F11,
    # F19). A person's stopped rule keeps its type, as before (F-4).
    stopped_row = (
        engine
        and rule is not None
        and not rule.is_active
        and recurrence is None
        and reminder is before
    )
    stops = "recurrence" in fields and data.recurrence is None
    # A changed interval or type on the inspection engine's rule makes it the
    # person's (F-1); a title, notes or stopping the repeat does not.
    edited = False
    if "maintenance_type" in fields:
        if (
            rule is not None
            and reminder.status == ACTIVE_STATUS
            and (rule.is_active or stopped_row)
        ):
            edited |= retyped
            # The rule's pending reminder and the rule track one type. A save
            # with the repeat stopped keeps the values the form sent (F8, F9).
            await _retype(db, rule, data.maintenance_type, keep_thresholds=stops or stopped_row)
        reminder.maintenance_type = data.maintenance_type
    # The one-off sites hand over the regular cycle only to an inspection: the
    # owner chose a date, not the engine's re-test or first-cycle interval.
    regular_one_off = engine and rule is not None and rule.maintenance_type == ENGINE_RULE_TYPE
    if "recurrence" not in fields:
        if rule is not None and rule.is_active:
            if data.title is not None and names_rule:
                rule.title = data.title
                _rename_engine_pending(rule, before, data.title)
            if "notes" in fields and names_rule:
                rule.notes = data.notes
            if edited:
                await _take_over(db, rule, "manual", engine=engine, keep_due=kept)
        elif rule is not None and (owns_date or (stopped_row and edited)):
            # A stopped repeat's own date or type, typed later: the owner's too.
            await _take_over(
                db,
                rule,
                "manual",
                engine=engine,
                keep_due=None,
                one_off=True,
                regular=regular_one_off,
            )
        return
    if data.recurrence is None:
        if rule is not None:
            if rule.is_active:
                rule.is_active = False
            # "Don't repeat" is the owner's stop, on a rule the engine paused too,
            # so no sync wakes it once the engine's cause is gone.
            if rule.inspection_pause_reason is not None:
                rule.inspection_pause_reason = None
            if owns_date or edited:
                # With a date or a type of their own the one-off is theirs, or a
                # forced reactivation would wake the engine's rule over it
                # (R2-H1, F8). A retype keeps its intervals: it's not an
                # inspection anymore (F-3).
                await _take_over(
                    db,
                    rule,
                    "manual",
                    engine=engine,
                    keep_due=None,
                    one_off=True,
                    regular=regular_one_off,
                )
        return
    # Only starting the repeat or new intervals move an unanchored reminder's
    # target: the form re-sends unchanged intervals on every save, and an adopted
    # loose reminder keeps the target it was typed with until then.
    retarget = False
    if rule is None:
        retarget = True
        # Whether the type's rule was on before the sync first could rebuild
        # its reminder: X1's reminder is real, X2's goes with the rollback.
        siblings = (
            await rules_of_type(db, reminder.vin, reminder.maintenance_type)
            if reminder.maintenance_type is not None
            else []
        )
        was_on = any(r.is_active for r in siblings)
        # An off engine's cycle is read at the event the next cycle counts from:
        # this row's own, or the rule's newer one the next reconcile completes
        # it with (F-1, fix 7). A done row is history.
        own = anchor_of(reminder) if reminder.status == ACTIVE_STATUS else None
        if own is not None:
            # A service retyped away in this edit is step 0's to replace (fix 8).
            own = await _as_reconciled(db, reminder.vin, reminder.maintenance_type, own)
        newest = await best_anchor(db, siblings[0]) if own is not None and siblings else None
        resolution = await ensure_rule(
            db,
            reminder.vin,
            reminder,
            maintenance_type=reminder.maintenance_type,
            title=data.title or reminder.title,
            intervals=data.recurrence,
            source="manual",
            notes=reminder.notes,
            start=_counts_from(own, newest) if own is not None else None,
        )
        rule = resolution.rule
        other = await _pending_reminder(db, rule.id)
        if other is not None and other.id != reminder.id:
            if is_engine_rule(rule) and not was_on:
                # The sync first rebuilt the engine's own reminder, an id the
                # rollback removes again (OQ7, R1-F5). On, it's a real one (F-8).
                raise HTTPException(status_code=409, detail=ENGINE_ALREADY_TRACKS)
            raise HTTPException(
                status_code=409,
                detail=f"Reminder {other.id} already tracks this rule; reconcile the duplicates first",
            )
        reminder.rule_id = rule.id
        reminder.rule = rule
    else:
        if intervals_changed:
            # Even when no column moves: the sync rebuilt the rule onto what was
            # sent. New intervals drop a kept date, on a rule taken over before too.
            apply_intervals(rule, data.recurrence)
            _clear_pair(rule)
        edited |= intervals_changed
        retarget = intervals_changed or not rule.is_active
        rule.is_active = True
        rule.inspection_pause_reason = None
    if data.title is not None and not same_title and names_rule:
        rule.title = data.title
        # The sync named its reminder after the engine's rule.
        _rename_engine_pending(rule, before, data.title)
    if "maintenance_type" in fields:
        edited |= rule.maintenance_type != data.maintenance_type
        await _retype(db, rule, data.maintenance_type)
    if regular_takeover:
        await _take_over(db, rule, "manual", engine=True, keep_due=kept, regular=True)
    elif edited:
        await _take_over(
            db, rule, "manual", engine=engine, keep_due=None if intervals_changed else kept
        )
    if reminder.status != ACTIVE_STATUS:
        # A done reminder is history: the change goes to the rule's pending
        # reminder instead, the way a rule edit does (`update_rule`).
        await db.flush()
        if retarget:
            pending = await reconcile_rule(db, rule)
            # reconcile keeps a successor it can't recompute, so check the rule
            # can count from where that successor starts.
            start = anchor_of(pending) if pending is not None else None
            if pending is None or (start is not None and next_thresholds(rule, start) is None):
                raise HTTPException(status_code=422, detail=NO_DUE_TARGET)
        return
    current = anchor_of(reminder)
    if current is not None and retarget:
        # Where the next reconcile's step 0 would leave it, so it has nothing to move (fix 8).
        current = await _as_reconciled(db, reminder.vin, rule.maintenance_type, current)
        if current is None:
            reminder.line_item_id = None
    if current is None and retarget:
        current = await best_anchor(db, rule) or await baseline_anchor(
            db, reminder.vin, household_today()
        )
    if current is not None:
        resolved = await _reanchor(db, reminder, rule, current)
        # Same refusal as a new recurring reminder: an anchor with no reading for
        # the interval's dimension yields no target, and keeping the old one
        # would leave an anchored reminder counting from somewhere else.
        if retarget and next_thresholds(rule, resolved) is None:
            raise HTTPException(
                status_code=422,
                detail=NO_DUE_TARGET,
            )
    await db.flush()


# ============================================================================
#  Completion
# ============================================================================


#: The line item's own width, read off the model so the two can't drift.
_DESCRIPTION_WIDTH: int | None = getattr(
    ServiceLineItem.__table__.c.description.type, "length", None
)


def _line_item_description(title: str, maintenance_type: str | None) -> str:
    """The text a completion's line item carries for the reminder's title.

    The import stores a title raw, so it can be empty, or on SQLite longer than
    a line item holds. Both modes go through here so they write the same text.
    """
    description = title.strip()[:_DESCRIPTION_WIDTH]
    return description or label_for(maintenance_type) or "Completed reminder"


async def complete_reminder(
    db: AsyncSession, vin: str, reminder_id: int, req: ReminderCompleteRequest
) -> ReminderCompleteResponse:
    """Close a reminder with the real date and readings, in one transaction.

    Lock, read, then (by mode) persist a visit with one typed line item, link
    an existing visit (adding a line item if it has none of the type), or
    record the completion alone. Mark the reminder done, create the successor
    if the rule is active, commit once. Two racing completions serialise on
    the lock and the loser reads `done` and gets 409.
    """
    from app.schemas.service_visit import ServiceLineItemCreate, ServiceVisitCreate
    from app.services.service_visit_service import ServiceVisitService

    await lock_vehicle_for_write(db, vin)
    # populate_existing: a caller (the /done route, the webhook) may already
    # hold this reminder in the session from before the lock, and the identity
    # map would hand back that stale `pending` copy.
    reminder = (
        await db.execute(
            select(Reminder)
            .where(Reminder.id == reminder_id, Reminder.vin == vin)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if reminder is None:
        raise HTTPException(status_code=404, detail="Reminder not found")
    if reminder.status != ACTIVE_STATUS:
        raise HTTPException(status_code=409, detail="Reminder is not pending")

    service = ServiceVisitService(db)
    # A hand edit or an old restore can leave free text ("Oil Change") where a
    # code belongs. The strict line-item schema below would raise on it inside
    # the handler, a 500 (EBR-5), so a non-code falls back to the title's
    # classification, as a reminder with no type does. The reminder keeps it.
    stored_type = reminder.maintenance_type
    if stored_type is not None and not is_valid_code(stored_type):
        logger.warning(
            "Reminder %s has a maintenance type that is not a code; completing it by its title",
            reminder.id,
        )
        stored_type = None
    maintenance_type = resolve_type(stored_type, reminder.title)
    visit_id: int | None = None
    line_item_id: int | None = None
    # The event being recorded. A linked visit IS the service record, so its
    # own date and readings are the anchor, not the request's values.
    completed_on = req.completed_date
    given_odometer = req.odometer_km
    given_hours = req.engine_hours

    if req.mode == "create_visit":
        visit_data = ServiceVisitCreate(
            date=req.completed_date,
            odometer_km=req.odometer_km,
            engine_hours=req.engine_hours,
            vendor_id=req.vendor_id,
            notes=req.notes,
            service_category="Maintenance",
            line_items=[
                ServiceLineItemCreate(
                    description=_line_item_description(reminder.title, maintenance_type),
                    category="Maintenance",
                    maintenance_type=maintenance_type,
                    cost=req.cost,
                )
            ],
        )
        # The completion visit is a real visit: its readings feed the
        # odometer/hours history like one logged from the service form.
        visit, items = await service.persist_visit_rows(vin, visit_data, sync_readings=True)
        visit_id = visit.id
        line_item_id = items[0].id
    elif req.mode == "link_visit":
        assert req.service_visit_id is not None
        visit = (
            await db.execute(
                select(ServiceVisit).where(
                    ServiceVisit.id == req.service_visit_id, ServiceVisit.vin == vin
                )
            )
        ).scalar_one_or_none()
        if visit is None:
            raise HTTPException(status_code=404, detail="Service visit not found")
        visit_id = visit.id
        completed_on = visit.date
        given_odometer = visit.odometer_km
        given_hours = visit.engine_hours
        existing_item = None
        if maintenance_type is not None:
            existing_item = (
                (
                    await db.execute(
                        select(ServiceLineItem)
                        .where(
                            ServiceLineItem.visit_id == visit.id,
                            ServiceLineItem.maintenance_type == maintenance_type,
                        )
                        .order_by(ServiceLineItem.id)
                    )
                )
                .scalars()
                .first()
            )
        if existing_item is None:
            existing_item = ServiceLineItem(
                visit_id=visit.id,
                description=_line_item_description(reminder.title, maintenance_type),
                category="Maintenance",
                maintenance_type=maintenance_type,
                cost=req.cost,
            )
            db.add(existing_item)
            await db.flush()
            visit = await service.price_and_recompute_visit_total(visit.id)
            service.rederive_service_category(visit)
        line_item_id = existing_item.id

    odometer, hours = await _fill_readings(
        db,
        vin,
        completed_on,
        given_odometer,
        given_hours,
        need_odometer=True,
        need_hours=True,
    )
    if line_item_id is not None:
        anchor = Anchor("service", completed_on, odometer, hours, line_item_id)
    else:
        anchor = Anchor("completion", completed_on, odometer, hours)
    _complete(reminder, anchor)
    rule = reminder.rule
    if rule is not None:
        # The owner closed the cycle, so a kept date ends with it, the engine's
        # too: two cycles on one day share the date.
        _clear_pair(rule)
    await db.flush()

    successor: Reminder | None = None
    if rule is not None and rule.is_active:
        successor = await reconcile_rule(db, rule)
    engine_rule = rule is not None and rule.is_active and is_engine_rule(rule)
    if line_item_id is not None or engine_rule:
        # A typed line item is a service like any other, so every active rule
        # reconciles against it (a one-off reminder of a type can sit beside
        # that type's rule). A mark-only done on the inspection reminder needs
        # the engine's sync too: only it knows the next interval at the car's
        # age. The source check just saves the full pass for other rules.
        await reconcile_vehicle_unlocked(db, vin)
        if successor is not None and rule is not None:
            # The sync can re-anchor the successor or pause the rule, which
            # dismisses it, so hand back whatever is actually pending.
            successor = await _pending_reminder(db, rule.id)

    await db.commit()
    await db.refresh(reminder)
    if successor is not None:
        await db.refresh(successor)
    return ReminderCompleteResponse(
        reminder=await enrich_with_estimate(reminder, db),
        next_reminder=await enrich_with_estimate(successor, db) if successor is not None else None,
        service_visit_id=visit_id,
        line_item_id=line_item_id,
    )


async def _record_pass(
    db: AsyncSession,
    rule: MaintenanceRule,
    pending: Reminder,
    on: date,
    *rows: Base,
    odometer: Decimal | None = None,
    hours: Decimal | None = None,
    today: date | None = None,
) -> Reminder | None:
    """RP: the owner's own inspection on `on`, recorded as `/done` records one (I3).

    A mark-only completion of the engine's pending reminder at the readings
    given, else the ones nearest that day, so `inspection_history` reads it as
    a pass (D-F), then the reconcile and the engine's sync, which plans the
    next one from it. The sync runs in a savepoint: a failure is logged and
    the reconcile's successor stands. Returns what is pending afterwards.

    Whether the pass was a re-test is the engine's plan right now, which the
    pack's preview reads too, not the pending row's flag: a done re-test
    retyped away since leaves that flag stale (R1-H2). `today` is the
    caller's, so a pack's own day reads the same plan its preview did.
    """
    # Lazy: inspection_schedule_service imports this module.
    from app.models.vehicle import Vehicle
    from app.services.inspection_schedule_service import plan_for

    vehicle = await db.get(Vehicle, rule.vin)
    assert vehicle is not None  # the rule's vehicle
    found = await plan_for(db, vehicle, today=today, force_reactivate=True)
    if found.plan is not None and pending.retest != found.plan.retest:
        pending.retest = found.plan.retest
    odometer, hours = await _fill_readings(
        db, rule.vin, on, odometer, hours, need_odometer=True, need_hours=True
    )
    _complete(pending, Anchor("completion", on, odometer, hours))
    # The owner closed the cycle, so a kept date ends with it; the sync writes the next.
    _clear_pair(rule)
    await db.flush()
    if rule.is_active:
        await reconcile_rule(db, rule)
    await db.flush()
    await _engine_sync(db, rule, pending, *rows)
    return await _pending_reminder(db, rule.id)


async def mark_done_without_completion(db: AsyncSession, vin: str, reminder_id: int) -> Reminder:
    """`/done` and the webhook on a reminder that isn't pending (K3).

    The stopped engine rule's own dismissed reminder records a pass today,
    the way a pending one would (neither route carries a date), so the engine
    reads it and its next switch-on plans from it. Only that: a row retyped
    away isn't an inspection the engine reads, and a stale one beside a live
    reminder isn't the cycle the engine is in (R1-M2, F-3). Any other row
    just reads done, its completion fields as they were. Locks, writes and
    commits.

    The reconcile after the pass is the engine's sync, which wakes a rule it
    paused for a cause that's gone since (F-7).
    """
    await lock_vehicle_for_write(db, vin)
    reminder = (
        await db.execute(
            select(Reminder)
            .where(Reminder.id == reminder_id, Reminder.vin == vin)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if reminder is None:
        raise HTTPException(status_code=404, detail="Reminder not found")
    rule = reminder.rule
    if (
        reminder.status == "dismissed"
        and reminder.maintenance_type == ENGINE_RULE_TYPE
        and rule is not None
        and is_engine_rule(rule)
        and not rule.is_active
    ):
        today = household_today()
        odometer, hours = await _fill_readings(
            db, vin, today, None, None, need_odometer=True, need_hours=True
        )
        _complete(reminder, Anchor("completion", today, odometer, hours))
        await db.flush()
        await reconcile_vehicle_unlocked(db, vin)
    else:
        reminder.status = "done"
    await db.commit()
    await db.refresh(reminder)
    return reminder


async def delete_reminder(db: AsyncSession, reminder: Reminder) -> None:
    """Delete a reminder; the caller holds the lock and commits.

    Deleting the reminder a rule produced stops the repeat, or the next
    reconcile would recreate it. A done row of the engine's rule is one of
    its inspections, so the engine plans again without it at once (S4).
    """
    vin, rule = reminder.vin, reminder.rule
    resync = reminder.status == "done" and rule is not None and is_engine_rule(rule)
    await stop_repeating(db, reminder)
    await db.delete(reminder)
    if resync:
        await db.flush()
        await reconcile_vehicle_unlocked(db, vin)


async def stop_repeating(db: AsyncSession, reminder: Reminder) -> None:
    """Dismissing or deleting a rule's pending reminder stops the repeat.

    The owner removed the reminder the rule produced, so the rule goes
    inactive: leaving it active would have the next reconcile (any service or
    import write) recreate the reminder with the same thresholds. "Not now" is
    a snooze, which is its own feature; this is "stop". The rule keeps its
    history and the Repeat toggle turns it back on.
    """
    rule = reminder.rule
    if reminder.status == ACTIVE_STATUS and rule is not None and rule.is_active:
        rule.is_active = False
        # The owner stopped it, so it's not the engine's pause.
        rule.inspection_pause_reason = None
        await db.flush()


# ============================================================================
#  Packs
# ============================================================================


@dataclass(frozen=True)
class _Choice:
    """A validated `AnchorChoice`: the line item resolved once, up front."""

    done_today: bool
    anchor: Anchor | None
    line_item: ServiceLineItem | None


def _pack_keeps_pair(
    rule: MaintenanceRule | None, intervals: HasIntervals, choice: _Choice | None
) -> bool:
    """Whether applying a pack item leaves the rule's kept due offset in place.

    One answer for the preview and the apply (R1-M1). Only an active rule on
    the same intervals keeps it; `ensure_rule` drops it otherwise. The engine's
    own rule stays the engine's then, pair and all (N-2). An explicit "done
    today" is a completion, which ends the pair like any other, even on the
    day it's bound to (R1-H5).
    """
    return (
        rule is not None
        and rule.is_active
        and _intervals_of(rule) == _intervals_of(intervals)
        and not (choice is not None and choice.done_today)
    )


async def _loose_candidates(db: AsyncSession, vin: str, maintenance_type: str) -> list[Reminder]:
    """Pending reminders of the type that belong to no rule, newest first."""
    result = await db.execute(
        select(Reminder)
        .where(
            Reminder.vin == vin,
            Reminder.status == ACTIVE_STATUS,
            Reminder.rule_id.is_(None),
            Reminder.maintenance_type == maintenance_type,
        )
        .order_by(Reminder.id.desc())
    )
    return list(result.scalars().all())


def _pick_keeper(candidates: list[Reminder]) -> Reminder:
    """A service-linked candidate (newest anchor) beats a loose one."""
    linked = [r for r in candidates if r.anchor_kind == "service" and r.anchor_date is not None]
    if linked:
        return max(linked, key=lambda r: (r.anchor_date or date.min, r.id))
    return candidates[0]


async def _validate_anchor_choices(
    db: AsyncSession,
    vin: str,
    pack: ReminderPackDetail,
    anchors: dict[str, AnchorChoice | None] | None,
) -> dict[str, _Choice]:
    """Every line item is the vehicle's own; `_by_pack_key` vets the keys.

    One line item for two items is a 422 before anything is read or written:
    the second would retype the service the first just scheduled from (R1-H5).
    """
    choices = _by_pack_key(pack, anchors)
    named = [c.line_item_id for c in choices.values() if c.line_item_id is not None]
    if len(named) != len(set(named)):
        raise HTTPException(status_code=422, detail=PACK_SHARED_SERVICE)
    chosen: dict[str, _Choice] = {}
    for key, choice in choices.items():
        anchor: Anchor | None = None
        line_item: ServiceLineItem | None = None
        if choice.line_item_id is not None:
            anchor, line_item = await _line_item_anchor_or_raise(
                db, vin, choice.line_item_id, status=422
            )
        chosen[key] = _Choice(choice.done_today, anchor, line_item)
    return chosen


def _by_pack_key[T](pack: ReminderPackDetail, values: dict[str, T | None] | None) -> dict[str, T]:
    """A caller's per-item map, checked against the pack and stripped of Nones.

    Anchors and interval overrides are both keyed by pack item key and both owe
    the caller the same answer for a key the pack does not have. Keeping that in
    one place means the 422 message exists once: it used to be written out at two
    call sites with tests asserting the literal on both.

    An item the caller did not name is simply absent, so an untouched form sends
    nothing and behaves exactly as it did before the feature existed.
    """
    if not values:
        return {}
    keys = {item.key for item in pack.reminders}
    chosen: dict[str, T] = {}
    for key, value in values.items():
        if key not in keys:
            raise HTTPException(status_code=422, detail=f"Unknown pack item '{key}'")
        if value is not None:
            chosen[key] = value
    return chosen


def _overridden(item: ReminderPackItem, override: IntervalOverride) -> ReminderPackItem:
    """The pack item as the caller just retyped it.

    A copy, never a mutation: `pack.reminders` is the resolved pack and
    `apply_pack` plans each item after the preview already planned it, so
    editing the item in place would leak one call's override into the next.
    """
    return item.model_copy(
        update={
            "interval_km": override.interval_km,
            "interval_months": override.interval_months,
            "interval_days": override.interval_days,
            "interval_hours": override.interval_hours,
        }
    )


@dataclass
class _StoredIntervals:
    """A rule's intervals as they were stored, for `ensure_rule` to compare (RQ)."""

    interval_km: Decimal | None
    interval_months: int | None
    interval_days: int | None
    interval_hours: Decimal | None

    @staticmethod
    def of(rule: MaintenanceRule) -> _StoredIntervals:
        return _StoredIntervals(
            rule.interval_km, rule.interval_months, rule.interval_days, rule.interval_hours
        )


@dataclass(frozen=True)
class _ItemApply:
    """How `apply_pack` carries out an item `_plan_item` planned."""

    #: What `ensure_rule` gets (RQ): the plan's intervals, or the engine's
    #: rule's stored ones while the plan shows the engine's projection.
    intervals: HasIntervals
    #: The rule stays the engine's: a "done today" is a pass (RP), and the
    #: engine's sync plans the rest in the request.
    engine: bool = False
    #: The engine's ACTIVE rule with the engine off: the pack takes it over
    #: first, on the regular cycle, keeping `keep_due` (OT, Fable F-15).
    take_over: bool = False
    keep_due: date | None = None
    #: A start the pack records (done today, a newer or same-day service): the
    #: takeover's cycle is the one at its age, and no date is kept (R1-H4).
    start: date | None = None


async def _engine_pack_plan(
    db: AsyncSession, vin: str, choice: _Choice | None, today: date
) -> EnginePlan:
    """PL for a pack item left the engine's: what its sync will plan.

    A chosen service counts as the inspection the pack types it as, and a
    "done today" as a pass today, carrying the re-test flag of the plan
    before it, as the done row `_record_pass` writes does (R1-M1).
    """
    # Lazy: inspection_schedule_service imports this module.
    from app.models.vehicle import Vehicle
    from app.services.inspection_schedule_service import RecordedTest, plan_for

    vehicle = await db.get(Vehicle, vin)
    assert vehicle is not None  # the route checked access to it
    extra: list[RecordedTest] = []
    if choice is not None and choice.line_item is not None and choice.anchor is not None:
        item = choice.line_item
        extra.append(
            RecordedTest(
                choice.anchor.date, item.inspection_result == "failed", item.visit_id, item.id
            )
        )
    found = await plan_for(db, vehicle, today=today, force_reactivate=True, extra=extra)
    if found.plan is not None and choice is not None and choice.done_today:
        extra.append(RecordedTest(today, False, retest_done=found.plan.retest))
        found = await plan_for(db, vehicle, today=today, force_reactivate=True, extra=extra)
    return found


async def _plan_item(
    db: AsyncSession,
    vin: str,
    item: ReminderPackItem,
    choice: _Choice | None,
    today: date,
    readings: CurrentReadings,
    *,
    for_preview: bool,
    override: IntervalOverride | None = None,
) -> tuple[PackItemPlan, _ItemApply]:
    """What applying `item` would do. Reads only.

    The second value tells `apply_pack` how to carry it out (`_ItemApply`).
    The engine's rule on its own intervals stays the engine's: the plan
    shows what its sync will do (PL), and missing data skips the item. With
    the engine off it becomes the pack's, on the car's regular cycle.

    `readings` are the vehicle's current ones, read once for the whole pack.
    `for_preview` adds the lists only the dialog shows (the typed history and
    the untyped candidates); `apply_pack` plans without them.

    `override` is intervals the caller typed while applying. It is substituted
    BEFORE anything is planned, because the plan reads the intervals: the anchor
    proposal, a `skip` verdict and the "a newer typed service completes this"
    branch all depend on them, so overriding afterwards would preview one thing
    and do another.

    A chosen service another rule's reminder holds is a 422 here, so the
    preview and the apply refuse it alike (EL).
    """
    key = item.key  # the override's copy keeps it
    assert key is not None
    if override is not None:
        item = _overridden(item, override)
    maintenance_type = resolve_type(item.maintenance_type, item.title) or key
    intervals: HasIntervals = item
    plan = PackItemPlan(
        key=key,
        maintenance_type=maintenance_type,
        title=item.title,
        interval_km=item.interval_km,
        interval_months=item.interval_months,
        interval_days=item.interval_days,
        interval_hours=item.interval_hours,
        rule_action="create",
    )
    rules = await rules_of_type(db, vin, maintenance_type)
    if len(rules) >= 2:
        plan.rule_action = "skip"
        plan.skip_reason = "two rules of this type exist on the vehicle"
        plan.skip_code = "two_rules"
        return plan, _ItemApply(intervals)
    rule = rules[0] if rules else None
    if rule is not None:
        plan.rule_id = rule.id
        plan.rule_action = "reuse" if rule.is_active else "reactivate"
        if rule.is_active and override is None:
            # The vehicle's own intervals win over the pack's, so re-applying a
            # pack does not undo a schedule the owner has tuned.
            #
            # An OVERRIDE is not the pack's value: the caller typed it a moment
            # ago, so it wins over the rule as well and this branch stands down.
            # Without the `override is None` guard the override is substituted
            # above, discarded here, and then previewed and persisted as the old
            # number, which is the failure the reuse-override test exists for.
            plan.interval_km = rule.interval_km
            plan.interval_months = rule.interval_months
            plan.interval_days = rule.interval_days
            plan.interval_hours = rule.interval_hours
            intervals = plan
    if choice is not None and choice.line_item is not None:
        if await owned_by_another_rule(
            db, choice.line_item.id, maintenance_type, rule_id=rule.id if rule else None
        ):
            raise HTTPException(status_code=422, detail=START_OWNED_ELSEWHERE)

    pending = await _pending_reminder(db, rule.id) if rule is not None else None
    how = _ItemApply(intervals)
    engine_plan: CyclePlan | None = None
    # The engine is off here (OT): the pack's now, on the car's regular cycle,
    # keeping the date its reminder shows (D9a) unless the pack records a start.
    off = False
    held: date | None = None
    # The rule's own reminder, before any adoption: none, and the anchor the
    # pack counts from is the start (F-1). An anchorless one still holds a date.
    nothing_pending = False
    if (
        rule is not None
        and is_engine_rule(rule)
        and _intervals_of(rule) == _intervals_of(intervals)
    ):
        found = await _engine_pack_plan(db, vin, choice, today)
        gap = found.reason if found.reason in _DATA_GAP_REASONS else None
        if found.plan is not None:
            engine_plan = found.plan
            plan.interval_months = engine_plan.interval_months
            plan.interval_days = engine_plan.interval_days
            how = _ItemApply(_StoredIntervals.of(rule), engine=True)
        elif gap is None:
            off = True
            held = pending.due_date if pending is not None else None
            nothing_pending = pending is None
            cycle = await _takeover_cycle(db, vin, held, pending)
            if isinstance(cycle, str):
                # The regular cycle needs that data too (R1-H1).
                gap = cycle
            else:
                plan.interval_months = cycle[0]
                plan.interval_days = None
                intervals = plan
        if gap is not None:
            plan.rule_action = "skip"
            plan.skip_reason = DATA_GAP_DETAILS[gap]
            plan.skip_code = cast(DataGapReason, gap)
            return plan, how
    if pending is None:
        loose = await _loose_candidates(db, vin, maintenance_type)
        if loose:
            keeper = _pick_keeper(loose)
            plan.keep_reminder_id = keeper.id
            plan.adopted = True
            plan.supersede_reminder_ids = [r.id for r in loose if r.id != keeper.id]
            pending = keeper
    else:
        plan.keep_reminder_id = pending.id

    history = await typed_history(
        db,
        vin,
        maintenance_type,
        for_rule_id=rule.id if rule else None,
        limit=5 if for_preview else 1,
    )
    if for_preview:
        plan.typed_history = history
        plan.untyped_candidates = await untyped_candidates(
            db, vin, maintenance_type, rule_id=rule.id if rule else None
        )

    # The anchor the reminder would count from after applying. A keeper the
    # engine's rule adopts counts from the rule's newest event instead (KR),
    # so nothing completes it on the way (R1-M1).
    kept_by_engine = engine_plan is not None and plan.adopted
    current = anchor_of(pending) if pending is not None and not kept_by_engine else None
    stale = False
    if current is not None:
        # A keeper retyped from another type's service: apply's reconcile replaces it (fix 8).
        current = await _as_reconciled(db, vin, maintenance_type, current)
        stale = current is None
    newest = history[0] if history else None
    if choice is not None and choice.anchor is not None and choice.line_item is not None:
        # A chosen line item counts as typed history for this plan.
        if newest is None or _newer(choice.anchor, _anchor_of_candidate(newest)):
            newest = AnchorCandidate(
                line_item_id=choice.line_item.id,
                visit_id=choice.line_item.visit_id,
                date=choice.anchor.date,
                odometer_km=choice.anchor.odometer_km,
                engine_hours=choice.anchor.hours,
                description=choice.line_item.description,
                maintenance_type=maintenance_type,
            )
    newest_anchor = _anchor_of_candidate(newest) if newest is not None else None
    # Apply counts from `best_anchor`, which reads the rule's completions too:
    # a pass ticked off with no service after the newest one is the anchor.
    completion = await _latest_completion(db, rule) if rule is not None else None
    if completion is not None and (newest_anchor is None or _newer(completion, newest_anchor)):
        newest, newest_anchor = None, completion

    proposal: Anchor | None
    origin: str
    note: str | None = None
    # A new event the apply's reconcile counts from, which ends a person's kept
    # date there (R1-M1): the same three cases as `reconcile_rule`.
    new_start = False
    # The newest event completes the reminder and the apply counts from it.
    newer = False
    if choice is not None and choice.done_today:
        proposal = Anchor("completion", today, readings.km, readings.hours)
        # Apply marks it done today and counts from that, not its own start (fix 6).
        origin = "completion"
        note = "treated as done today at the current readings"
    elif current is not None:
        proposal = current
        origin = "reminder"
        if (
            newest_anchor is not None
            and newest_anchor.date > current.date
            and not (
                newest_anchor.line_item_id is not None
                and newest_anchor.line_item_id == current.line_item_id
            )
        ):
            plan.newer_service = newest
            if newest is None:
                # A pass marked done since: no service to name (F-4).
                origin = "completion"
                note = "a newer completion completes this reminder and starts the next cycle"
            else:
                # The anchor is that service, not the reminder's start (fix 7). It
                # says so itself, so no note beside it (fix 5).
                origin = "history"
            new_start = newer = True
        elif (
            current.kind == "baseline"
            and newest_anchor is not None
            and newest_anchor.date <= current.date
        ):
            proposal = newest_anchor
            # A pass marked done has no service to name either (F-3).
            origin = "history" if newest is not None else "completion"
            note = f"an older {_event(newest)} replaces the placeholder baseline"
            new_start = True
        elif (
            newest_anchor is not None
            and newest_anchor.date == current.date
            and not _newer(current, newest_anchor)
        ):
            # Two events on one day: the later one is the anchor.
            proposal = newest_anchor
            origin = "history"
            other_service = newest_anchor.line_item_id not in (None, current.line_item_id)
            new_start = current.line_item_id is not None and other_service
            if new_start:
                note = "a later service on the same day replaces this one"
    elif newest_anchor is not None:
        proposal = newest_anchor
        origin = "history"
    elif engine_plan is not None:
        # What the engine's sync anchors on (R1-M1): a pass ticked off with no
        # service, else the law's date off the first registration.
        if engine_plan.anchor_kind == "baseline":
            proposal = Anchor("baseline", engine_plan.anchor_date, None, None)
            origin = "registration"
            note = "nothing on record; the law's schedule from the first registration date"
        else:
            proposal = Anchor("completion", engine_plan.anchor_date, None, None)
            origin = "history"
    elif pending is not None and not stale:
        # A legacy reminder with no anchor. A stale one isn't that: with nothing
        # on record, apply's reconcile counts it from today (fix 9).
        proposal = None
        origin = "reminder"
        note = "keeps its current due values until the first service is logged"
    else:
        proposal = await baseline_anchor(db, vin, today, readings)
        origin = "baseline"
        note = "no matching service on record; counting from today"

    effective = newest_anchor if newer else proposal
    # A start the pack records ends the date the reminder showed: the new
    # cycle counts from it, at the car's age on it (R1-H4).
    start: date | None = None
    if off:
        assert rule is not None  # off is the engine's rule
        if choice is not None and choice.done_today:
            start = today
        elif effective is not None and (new_start or nothing_pending):
            # With nothing pending, whatever the pack counts from is the start:
            # a service picked, the newest one, a pass marked done, or with
            # nothing on record today's baseline (R2-H1, F-1).
            start = effective.date
        if start is not None:
            cycle = await _takeover_cycle(db, vin, None, None, start=start)
            assert not isinstance(cycle, str)  # the data was there for the held date
            plan.interval_months = cycle[0]
            plan.interval_days = None
            intervals = plan
        if rule.is_active:
            how = _ItemApply(intervals, take_over=True, keep_due=held, start=start)
        else:
            # `ensure_rule` switches it on and takes it over itself (ER).
            how = _ItemApply(_StoredIntervals.of(rule), start=start)
    if effective is not None:
        resolved = await resolve_readings(db, vin, effective, intervals)
        filled = resolved.odometer_km != effective.odometer_km or resolved.hours != effective.hours
        if filled and plan.newer_service is None:
            note = (note + "; " if note else "") + "a reading was taken from the nearest record"
        plan.anchor = AnchorProposal(
            kind=resolved.kind,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
            date=resolved.date,
            odometer_km=resolved.odometer_km,
            hours=resolved.hours,
            line_item_id=resolved.line_item_id,
            origin=origin,
            note=note,
        )
        offset = 0
        if off:
            if (
                start is None
                and held is not None
                and current is not None
                and resolved.date == current.date
            ):
                # OT's takeover pair, bound to the pending reminder's anchor. Its
                # due date is `held`, a real one, so `write_pair` keeps it.
                offset = (
                    held - add_interval(resolved.date, plan.interval_months, plan.interval_days)
                ).days
        elif (
            rule is not None
            and _pack_keeps_pair(rule, intervals, choice)
            and not (new_start and not is_engine_rule(rule))
        ):
            offset = _due_offset_of(rule, resolved)
        thresholds = next_thresholds(intervals, resolved, offset_days=offset)
        if thresholds is not None:
            plan.due_date = thresholds.due_date
            plan.due_mileage_km = thresholds.due_mileage_km
            plan.due_hours = thresholds.due_hours
            plan.reminder_type = thresholds.reminder_type
    elif pending is not None:
        plan.due_date = pending.due_date
        plan.due_mileage_km = pending.due_mileage_km
        plan.due_hours = pending.due_hours
        plan.reminder_type = pending.reminder_type
        plan.note = note
    if engine_plan is not None:
        # The engine's sync lands its reminder on the law's date, whatever it
        # counts from, so that's the date to show (PL).
        plan.due_date = engine_plan.due_date
        plan.due_mileage_km = None
        plan.due_hours = None
        plan.reminder_type = "date"
    return plan, how


def _event(newest: AnchorCandidate | None) -> str:
    """What the newest event is in a preview's note: a service, or a pass
    marked done with none (`_plan_item` drops the candidate for it)."""
    return "service" if newest is not None else "completion"


async def plan_pack(
    db: AsyncSession,
    vin: str,
    pack: ReminderPackDetail,
    anchors: dict[str, AnchorChoice | None] | None,
    overrides: dict[str, IntervalOverride | None] | None = None,
    *,
    today: date | None = None,
) -> ApplyPackPreview:
    """The preview: the same decisions `apply_pack` makes, with no writes."""
    if today is None:
        today = household_today()
    chosen = await _validate_anchor_choices(db, vin, pack, anchors)
    typed = _by_pack_key(pack, overrides)
    readings = await current_readings(db, vin)
    items = [
        (
            await _plan_item(
                db,
                vin,
                item,
                chosen.get(item.key or ""),
                today,
                readings,
                for_preview=True,
                override=typed.get(item.key or ""),
            )
        )[0]
        for item in pack.reminders
    ]
    return ApplyPackPreview(pack_id=pack.id, pack_name=pack.name, items=items)


async def _adopt_keeper(
    db: AsyncSession, rule: MaintenanceRule, plan: PackItemPlan, *, engine: bool
) -> Reminder:
    """Step 3: the plan's loose keeper joins the rule; the rest are superseded.

    On the engine's rule it counts from the rule's newest event (KR), so the
    sync's reconcile meets that same event instead of completing it.
    """
    assert plan.keep_reminder_id is not None
    keeper = await db.get(Reminder, plan.keep_reminder_id)
    assert keeper is not None
    keeper.rule_id = rule.id
    keeper.rule = rule
    current = (await best_anchor(db, rule) if engine else None) or anchor_of(keeper)
    if current is not None:
        await _reanchor(db, keeper, rule, current)
    for superseded_id in plan.supersede_reminder_ids:
        superseded = await db.get(Reminder, superseded_id)
        if superseded is not None and superseded.status == ACTIVE_STATUS:
            superseded.status = "dismissed"
            superseded.superseded_by_id = keeper.id
    await db.flush()
    return keeper


async def apply_pack(
    db: AsyncSession,
    vin: str,
    pack: ReminderPackDetail,
    anchors: dict[str, AnchorChoice | None] | None,
    overrides: dict[str, IntervalOverride | None] | None = None,
    *,
    today: date | None = None,
) -> list[Reminder]:
    """Apply a pack under the vehicle lock, one commit (section 5.4).

    Returns the pending reminder of every rule the pack touched, in pack
    order, so the response shape stays the list it always was.
    """
    if today is None:
        today = household_today()
    await lock_vehicle_for_write(db, vin)
    chosen = await _validate_anchor_choices(db, vin, pack, anchors)
    typed = _by_pack_key(pack, overrides)
    # Read once under the lock. Nothing below writes a reading, only rules and reminders.
    readings = await current_readings(db, vin)
    results: list[Reminder] = []
    for item in pack.reminders:
        assert item.key is not None
        choice = chosen.get(item.key)
        override = typed.get(item.key)
        plan, how = await _plan_item(
            db, vin, item, choice, today, readings, for_preview=False, override=override
        )
        if plan.rule_action == "skip":
            continue
        done_today = choice is not None and choice.done_today
        # 1. A chosen untyped line item is typed: that is what makes the choice durable.
        if choice is not None and choice.line_item is not None:
            if choice.line_item.maintenance_type != plan.maintenance_type:
                choice.line_item.maintenance_type = plan.maintenance_type
                await db.flush()
        # 2. The rule, and whether its kept date survives: the preview's answer.
        # The engine's own pair is the sync's to write.
        before = await db.get(MaintenanceRule, plan.rule_id) if plan.rule_id is not None else None
        if before is not None and not how.engine and not _pack_keeps_pair(before, plan, choice):
            _clear_pair(before)
        if how.take_over:
            assert before is not None  # a takeover needs the engine's rule
            await _take_over(
                db,
                before,
                "pack",
                engine=True,
                keep_due=how.keep_due,
                regular=True,
                start=how.start,
            )
        held: tuple[Base, ...] = ()
        if how.engine and before is not None and plan.adopted:
            # 3, early: the keeper is the rule's before its sync, so the sync
            # makes it the engine's reminder (P10).
            held = (await _adopt_keeper(db, before, plan, engine=True),)
        resolution = await ensure_rule(
            db,
            vin,
            *held,
            maintenance_type=plan.maintenance_type,
            title=item.title,
            source="pack",
            source_pack_id=pack.id,
            source_pack_key=item.key,
            notes=item.notes,
            # Not re-derived from `item`: `_plan_item` has already decided whose
            # intervals win (an override's, an active rule's own, or the engine's
            # stored ones). Deciding twice is how an override used to preview
            # correctly and never persist.
            intervals=how.intervals,
            start=how.start,
        )
        rule = resolution.rule
        engine = how.engine and is_engine_rule(rule)
        # 3. Adopt loose reminders of the type when the rule has none.
        pending = await _pending_reminder(db, rule.id)
        if pending is None and plan.keep_reminder_id is not None and not held:
            pending = await _adopt_keeper(db, rule, plan, engine=engine)
        # 4. An explicit "done today" is a completion on the pending reminder.
        # On the engine's rule it's a pass the engine plans from (RP, I3).
        if done_today and engine:
            if pending is None:
                pending = await reconcile_rule(db, rule, today=today, readings=readings)
            if pending is not None:
                await _record_pass(db, rule, pending, today, today=today)
        elif done_today:
            completion = Anchor("completion", today, None, None)
            if pending is None:
                pending = await create_reminder_for_rule(db, rule, completion)
            else:
                await _reanchor(db, pending, rule, completion)
            await db.flush()
        # 5. Reconcile: creates when absent, otherwise only moves forward.
        reminder = await reconcile_rule(db, rule, today=today, readings=readings)
        if engine and not done_today:
            # A chosen service is history now; the sync plans from it (P4).
            await db.flush()
            await _engine_sync(db, rule)
            reminder = await _pending_reminder(db, rule.id)
        if reminder is not None:
            results.append(reminder)
    await db.commit()
    for reminder in results:
        await db.refresh(reminder)
    return results


# ============================================================================
#  Duplicates
# ============================================================================


async def duplicate_groups(db: AsyncSession, vin: str) -> list[DuplicateGroup]:
    """Pending reminders sharing a maintenance type, with a suggested keeper."""
    result = await db.execute(
        select(Reminder)
        .where(
            Reminder.vin == vin,
            Reminder.status == ACTIVE_STATUS,
            Reminder.maintenance_type.isnot(None),
        )
        .order_by(Reminder.id)
    )
    by_type: dict[str, list[Reminder]] = {}
    for reminder in result.scalars().all():
        assert reminder.maintenance_type is not None
        by_type.setdefault(reminder.maintenance_type, []).append(reminder)
    groups: list[DuplicateGroup] = []
    for maintenance_type, reminders in by_type.items():
        if len(reminders) < 2:
            continue
        ruled = [r for r in reminders if r.rule_id is not None]
        keeper = ruled[0] if ruled else _pick_keeper(list(reversed(reminders)))
        groups.append(
            DuplicateGroup(
                maintenance_type=maintenance_type,
                label=label_for(maintenance_type, reminders[0].title) or maintenance_type,
                reminder_ids=[r.id for r in reminders],
                suggested_keep_id=keeper.id,
            )
        )
    return groups


async def _merge_onto_engine_rule(
    db: AsyncSession, rule: MaintenanceRule, keeper: Reminder, losers: list[Reminder]
) -> None:
    """A merge keeping a loose reminder over the engine's own (M1, M2, OQ4).

    The keeper becomes the engine's reminder on the law's date in this
    response. First it counts from the rule's newest event (KR), so the
    sync's reconcile meets that same event and doesn't complete it. Then the
    sync, switching a stopped rule back on, and OT for what it can't do.
    """
    # The rule's own reminder is already dismissed, so the keeper is its pending one.
    # Its date as the owner kept it, before KR moves it.
    held = keeper.due_date
    anchor = await best_anchor(db, rule)
    if anchor is not None:
        await _reanchor(db, keeper, rule, anchor)
    await db.flush()
    result = await _engine_sync(db, rule, keeper, *losers)
    outcome = _switch_on_outcome(result, rule)
    if outcome == "scheduled":
        return
    if outcome == "gap":
        raise _data_gap(result)
    was_active = rule.is_active
    rule.is_active = True
    rule.inspection_pause_reason = None
    if outcome == "takeover":
        # The engine is off here, so the merge makes it the owner's, on the
        # regular cycle, and the reminder they kept keeps its date (D9a).
        await _take_over(db, rule, "manual", engine=True, keep_due=held, regular=True)
    elif not was_active:
        # The sync failed: its own reminder lost, so a kept date belongs to no cycle now.
        _clear_pair(rule)


async def reconcile_duplicates(
    db: AsyncSession, vin: str, req: ReconcileDuplicatesRequest
) -> list[Reminder]:
    """Keep one reminder, supersede the rest, and keep their rules from
    growing the duplicate back (section 5.8). Whole request or nothing."""
    await lock_vehicle_for_write(db, vin)
    ids = [req.keep_id, *req.supersede_ids]
    result = await db.execute(select(Reminder).where(Reminder.id.in_(ids), Reminder.vin == vin))
    found = {r.id: r for r in result.scalars().all()}
    missing = [i for i in ids if i not in found]
    if missing:
        raise HTTPException(
            status_code=404, detail=f"Reminder(s) not found on this vehicle: {missing}"
        )
    keeper = found[req.keep_id]
    losers = [found[i] for i in req.supersede_ids]
    for reminder in [keeper, *losers]:
        if reminder.status != ACTIVE_STATUS:
            raise HTTPException(status_code=409, detail=f"Reminder {reminder.id} is not pending")
    # Only a duplicate GROUP can be reconciled: one maintenance type, named.
    # Without this a stale or hand-made request dismisses unrelated reminders
    # and deactivates their rules.
    types = {reminder.maintenance_type for reminder in [keeper, *losers]}
    if None in types or len(types) != 1:
        raise HTTPException(
            status_code=422,
            detail=(
                "Reminders can only be reconciled as duplicates when they all track "
                "the same maintenance type"
            ),
        )

    loser_rules = [r.rule for r in losers if r.rule is not None and r.rule.id != keeper.rule_id]
    if keeper.rule is None and len(loser_rules) == 1:
        rule = loser_rules[0]
        for loser in losers:
            if loser.rule_id == rule.id:
                loser.status = "dismissed"
                loser.superseded_by_id = keeper.id
        await db.flush()
        keeper.rule_id = rule.id
        keeper.rule = rule
        if is_engine_rule(rule):
            await _merge_onto_engine_rule(db, rule, keeper, losers)
        else:
            if not rule.is_active:
                # Its own reminder lost, so a kept date belongs to no cycle now.
                _clear_pair(rule)
            rule.is_active = True
            rule.inspection_pause_reason = None
    else:
        for rule in loser_rules:
            rule.is_active = False
            rule.inspection_pause_reason = None
    for loser in losers:
        loser.status = "dismissed"
        loser.superseded_by_id = keeper.id
    await db.flush()
    if keeper.rule is not None and keeper.rule.is_active:
        await reconcile_rule(db, keeper.rule)
    await db.commit()
    for reminder in [keeper, *losers]:
        await db.refresh(reminder)
    return [keeper, *losers]
