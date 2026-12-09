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
    base = line.cost or Decimal(0)
    for usage in line.supply_usages:
        base += usage.cost_snapshot or Decimal(0)
    return base


def split_visit_cost(visit: ServiceVisit) -> list[CostShare]:
    """Split `calculated_total_cost` into one share per line, in line order.

    Tax, shop supplies and misc fees spread over the lines by their base, rounded
    down to the cent, and the leftover cents land on the anchor line: the first
    one in the visit's category, else the first line. The shares always add up to
    the visit total. A visit with no lines is one share in the visit's category.
    Needs `line_items` and their `supply_usages` loaded.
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
        (visit.tax_amount or Decimal(0))
        + (visit.shop_supplies or Decimal(0))
        + (visit.misc_fees or Decimal(0))
    )

    # Bases that sum to zero or less (all $0, or an old negative import) get no
    # proportional share; the anchor takes all the extras instead.
    total_base = sum(bases, Decimal(0))
    if total_base > 0:
        shares = [
            (extras * base / total_base).quantize(_CENT, rounding=ROUND_DOWN) for base in bases
        ]
    else:
        shares = [Decimal(0) for _ in bases]

    anchor = categories.index(category) if category in categories else 0
    shares[anchor] += extras - sum(shares, Decimal(0))

    return [
        CostShare(line_item_id=line.id, category=line_category, amount=base + share)
        for line, line_category, base, share in zip(lines, categories, bases, shares, strict=True)
    ]


def category_totals(visits: Iterable[ServiceVisit]) -> dict[ServiceCategory, Decimal]:
    """Sum the visits' shares per category: every category, in the garage page's order."""
    totals: dict[ServiceCategory, Decimal] = dict.fromkeys(SERVICE_CATEGORY_ORDER, Decimal("0.00"))
    for visit in visits:
        for share in split_visit_cost(visit):
            totals[share.category] += share.amount
    return totals
