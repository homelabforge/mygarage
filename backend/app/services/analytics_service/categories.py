"""Splits a service visit's cost across its line items' categories.

One split, and every per-category rollup reads it, so the figures can't drift apart.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from app.constants.service_vocab import ServiceCategory, is_service_category
from app.models import ServiceLineItem, ServiceVisit

#: The garage page's order, used by every category list and total.
SERVICE_CATEGORY_ORDER: tuple[ServiceCategory, ...] = (
    "Maintenance",
    "Upgrades",
    "Inspection",
    "Collision",
    "Detailing",
)

_CENT = Decimal("0.01")
_ZERO = Decimal("0.00")


@dataclass(frozen=True)
class CostShare:
    """One line's slice of a visit's cost. `line_item_id` is None for a visit with no lines."""

    line_item_id: int | None
    category: ServiceCategory
    amount: Decimal


def visit_category(visit: ServiceVisit) -> ServiceCategory:
    """The visit's stored category, or Maintenance when it's blank or not one we know."""
    stored = visit.service_category
    return stored if is_service_category(stored) else "Maintenance"


def _line_base(line: ServiceLineItem) -> Decimal:
    """The line's own cost plus what its supplies cost at the time."""
    base = line.cost or _ZERO
    for usage in line.supply_usages:
        base += usage.cost_snapshot or _ZERO
    return base


def split_visit_cost(visit: ServiceVisit) -> list[CostShare]:
    """Split `calculated_total_cost` into one share per line, in line order.

    Tax, shop supplies and misc fees spread over the lines that cost more than
    zero, by their base, rounded down to the cent. The leftover cents land on the
    anchor line: the first one in the visit's category that costs more than zero,
    else the first that does. When none does, it's the first in the visit's
    category, else the first line. The shares always add up to the visit total.
    A visit with no lines is one share in the visit's category. Needs `line_items`
    and their `supply_usages` loaded.
    """
    category = visit_category(visit)
    lines = visit.line_items
    if not lines:
        return [CostShare(line_item_id=None, category=category, amount=visit.calculated_total_cost)]

    categories: list[ServiceCategory] = [
        line.category if is_service_category(line.category) else category for line in lines
    ]
    bases = [_line_base(line) for line in lines]
    extras = (
        (visit.tax_amount or _ZERO) + (visit.shop_supplies or _ZERO) + (visit.misc_fees or _ZERO)
    )

    # Only lines that cost something carry the extras, so an old negative import
    # can't blow the shares up. Nothing positive at all? The anchor takes the lot.
    weights = [max(base, _ZERO) for base in bases]
    positive_total = sum(weights, _ZERO)
    if positive_total > 0:
        shares = [
            (extras * weight / positive_total).quantize(_CENT, rounding=ROUND_DOWN)
            for weight in weights
        ]
    else:
        shares = [_ZERO for _ in bases]

    # The leftover cents go to the first line in the visit's category that costs
    # something, else the first that does, so a $0 line never grabs a stray cent.
    # With none that does, it's the first in the category, else the first line.
    paying = [i for i, base in enumerate(bases) if base > 0] or list(range(len(bases)))
    anchor = next((i for i in paying if categories[i] == category), paying[0])
    shares[anchor] += extras - sum(shares, _ZERO)

    return [
        CostShare(line_item_id=line.id, category=line_category, amount=base + share)
        for line, line_category, base, share in zip(lines, categories, bases, shares, strict=True)
    ]


def category_totals(visits: Iterable[ServiceVisit]) -> dict[ServiceCategory, Decimal]:
    """Sum the visits' shares per category: every category, in the garage page's order."""
    totals: dict[ServiceCategory, Decimal] = dict.fromkeys(SERVICE_CATEGORY_ORDER, _ZERO)
    for visit in visits:
        for share in split_visit_cost(visit):
            totals[share.category] += share.amount
    return totals
