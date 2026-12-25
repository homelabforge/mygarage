"""Pins for `_pack_keeps_pair`, the one answer a pack's preview and apply share (R1-M1, R1-H5).

A rule's kept due offset survives a pack only on an active rule whose
intervals the pack leaves alone, and never past an explicit "done today".
"""

from datetime import date
from decimal import Decimal

import pytest

from app.models.maintenance_rule import MaintenanceRule
from app.services.maintenance_recurrence import Anchor
from app.services.maintenance_service import _Choice, _pack_keeps_pair


def _rule(**over: object) -> MaintenanceRule:
    values: dict[str, object] = {
        "source": "manual",
        "is_active": True,
        "interval_months": 24,
        "interval_days": None,
        "interval_km": None,
        "interval_hours": None,
        **over,
    }
    return MaintenanceRule(**values)


PICKED = _Choice(False, Anchor("service", date(2026, 6, 1), None, None, 3), None)


@pytest.mark.parametrize(
    ("rule", "intervals", "choice", "keeps"),
    [
        (_rule(), _rule(), None, True),
        (_rule(source="pack"), _rule(), PICKED, True),
        # On its own intervals the engine's rule stays the engine's, pair too (N-2).
        (_rule(source="inspection"), _rule(), None, True),
        (_rule(source="inspection"), _rule(interval_months=12), None, False),
        # Switched back on: a new cycle, nothing to hold on to.
        (_rule(is_active=False), _rule(), None, False),
        # New intervals drop a kept date whoever's rule it is.
        (_rule(), _rule(interval_months=12), None, False),
        (_rule(), _rule(interval_km=Decimal("8000")), None, False),
        # Done today is a completion: it ends the pair even on its own day.
        (_rule(), _rule(), _Choice(True, None, None), False),
        (None, _rule(), None, False),
    ],
)
def test_pack_keeps_pair(rule, intervals, choice, keeps):
    assert _pack_keeps_pair(rule, intervals, choice) is keeps
