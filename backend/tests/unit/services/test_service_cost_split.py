"""Splitting a service visit's cost across its line items' categories.

Visits are built in memory, no database: the split only reads the visit, its
lines and their supply usages.
"""

from decimal import Decimal
from typing import get_args

import pytest

from app.constants.service_vocab import ServiceCategory
from app.models import ServiceLineItem, ServiceVisit, SupplyUsage
from app.services.analytics_service.categories import (
    SERVICE_CATEGORY_ORDER,
    CostShare,
    category_totals,
    split_visit_cost,
    visit_category,
)


def money(value: str | None) -> Decimal | None:
    """A Decimal, or None for a blank field."""
    return Decimal(value) if value is not None else None


def line(category: str | None, cost: str | None, *snapshots: str | None) -> ServiceLineItem:
    """A line item with one supply usage per cost snapshot."""
    item = ServiceLineItem(description="work", category=category, cost=money(cost))
    for snapshot in snapshots:
        item.supply_usages.append(SupplyUsage(cost_snapshot=money(snapshot)))
    return item


def make_visit(
    category: str | None,
    *lines: ServiceLineItem,
    tax: str | None = None,
    shop: str | None = None,
    misc: str | None = None,
) -> ServiceVisit:
    """A visit holding `lines`, numbered 1, 2, ... so shares can be told apart."""
    visit = ServiceVisit(
        service_category=category,
        tax_amount=money(tax),
        shop_supplies=money(shop),
        misc_fees=money(misc),
    )
    for n, item in enumerate(lines, start=1):
        item.id = n
        visit.line_items.append(item)
    return visit


def amounts(visit: ServiceVisit) -> list[tuple[str, Decimal]]:
    """Each share as (category, amount), in line order."""
    return [(s.category, s.amount) for s in split_visit_cost(visit)]


def single_category_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance",
        line("Maintenance", "49.99"),
        line("Maintenance", "0.00"),
        line("Maintenance", None),
        tax="4.01",
    )


def mixed_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance", line("Maintenance", "10.00"), line("Upgrades", "20.00"), tax="1.00"
    )


def mixed_upgrades_visit() -> ServiceVisit:
    return make_visit(
        "Upgrades", line("Maintenance", "10.00"), line("Upgrades", "20.00"), tax="1.00"
    )


def mixed_collision_visit() -> ServiceVisit:
    return make_visit(
        "Collision", line("Maintenance", "10.00"), line("Upgrades", "20.00"), tax="1.00"
    )


def unknown_line_category_visit() -> ServiceVisit:
    return make_visit("Upgrades", line(None, "100.00"), line("Bodywork", "50.00"))


def stale_category_visit() -> ServiceVisit:
    return make_visit("Maintenance", line("Upgrades", "100.00"))


def null_category_visit() -> ServiceVisit:
    return make_visit(None, line(None, "12.00"))


def supply_snapshot_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance",
        line("Maintenance", None, "12.50"),
        line("Upgrades", "37.50"),
        misc="2.00",
    )


def unpriced_supply_visit() -> ServiceVisit:
    return make_visit("Maintenance", line("Maintenance", "20.00", None), tax="1.00")


def all_fees_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance",
        line("Maintenance", "30.00"),
        line("Upgrades", "10.00"),
        tax="1.00",
        shop="2.00",
        misc="1.00",
    )


def all_zero_bases_visit() -> ServiceVisit:
    return make_visit("Upgrades", line("Maintenance", "0.00"), line("Upgrades", None), misc="5.00")


def zero_line_in_category_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance",
        line("Maintenance", "0.00"),
        line("Upgrades", "1.00"),
        line("Upgrades", "1.00"),
        tax="0.01",
    )


def penny_lines_visit() -> ServiceVisit:
    # Each line's share is exactly 0.005, so half-up would round every one up.
    return make_visit("Maintenance", *(line("Maintenance", "0.01") for _ in range(6)), tax="0.03")


def costless_category_line_visit() -> ServiceVisit:
    # The only Upgrades line is a $0 freebie, so it can't be the anchor.
    return make_visit(
        "Upgrades",
        line("Upgrades", "0.00"),
        line("Maintenance", "10.00"),
        line("Maintenance", "20.00"),
        tax="1.00",
    )


def lineless_upgrades_visit() -> ServiceVisit:
    return make_visit("Upgrades", misc="15.00")


def lineless_zero_visit() -> ServiceVisit:
    return make_visit(None)


def cancelling_bases_visit() -> ServiceVisit:
    # An old import can hold a negative cost.
    return make_visit(
        "Maintenance", line("Maintenance", "10.00"), line("Upgrades", "-10.00"), tax="5.00"
    )


def negative_base_total_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance", line("Maintenance", "5.00"), line("Upgrades", "-10.00"), tax="1.00"
    )


def near_cancelling_bases_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance", line("Maintenance", "10.00"), line("Upgrades", "-9.99"), tax="5.00"
    )


def mixed_sign_visit() -> ServiceVisit:
    return make_visit(
        "Maintenance",
        line("Maintenance", "10.00"),
        line("Upgrades", "10.00"),
        line("Upgrades", "-19.99"),
        tax="2.00",
    )


def two_upgrades_lines_visit() -> ServiceVisit:
    return make_visit(
        "Upgrades",
        line("Maintenance", "10.00"),
        line("Upgrades", "10.00"),
        line("Upgrades", "10.00"),
        tax="1.00",
    )


def blank_line_visit() -> ServiceVisit:
    return make_visit("Maintenance", line("Maintenance", None))


ALL_VISITS = [
    single_category_visit,
    mixed_visit,
    mixed_upgrades_visit,
    mixed_collision_visit,
    unknown_line_category_visit,
    stale_category_visit,
    null_category_visit,
    supply_snapshot_visit,
    unpriced_supply_visit,
    all_fees_visit,
    all_zero_bases_visit,
    zero_line_in_category_visit,
    penny_lines_visit,
    costless_category_line_visit,
    lineless_upgrades_visit,
    lineless_zero_visit,
    cancelling_bases_visit,
    negative_base_total_visit,
    near_cancelling_bases_visit,
    mixed_sign_visit,
    two_upgrades_lines_visit,
    blank_line_visit,
]


def test_single_category_visit_gets_its_whole_total() -> None:
    v = single_category_visit()
    assert sum(s.amount for s in split_visit_cost(v)) == v.calculated_total_cost == Decimal("54.00")
    assert {s.category for s in split_visit_cost(v)} == {"Maintenance"}


def test_leftover_cent_goes_to_the_first_line_in_the_visit_category() -> None:
    v = mixed_visit()
    assert amounts(v) == [("Maintenance", Decimal("10.34")), ("Upgrades", Decimal("20.66"))]


def test_anchor_follows_the_visit_category_not_line_order() -> None:
    v = mixed_upgrades_visit()
    assert amounts(v) == [("Maintenance", Decimal("10.33")), ("Upgrades", Decimal("20.67"))]


def test_anchor_falls_back_to_the_first_line() -> None:
    v = mixed_collision_visit()
    assert amounts(v) == [("Maintenance", Decimal("10.34")), ("Upgrades", Decimal("20.66"))]


def test_a_blank_or_unknown_line_category_inherits_the_visits() -> None:
    v = unknown_line_category_visit()
    assert amounts(v) == [("Upgrades", Decimal("100.00")), ("Upgrades", Decimal("50.00"))]


def test_lines_win_over_a_stale_stored_category() -> None:
    v = stale_category_visit()
    assert amounts(v) == [("Upgrades", Decimal("100.00"))]


def test_a_null_visit_category_reads_as_maintenance() -> None:
    v = null_category_visit()
    assert visit_category(v) == "Maintenance"
    assert amounts(v) == [("Maintenance", Decimal("12.00"))]


def test_an_unknown_visit_category_reads_as_maintenance() -> None:
    # The CHECK keeps this out of the DB, but the split shouldn't trust it.
    assert visit_category(make_visit("Bodywork")) == "Maintenance"


def test_supply_snapshots_count_in_the_line_base() -> None:
    # shares: 2.00*12.50/50 = 0.50, 2.00*37.50/50 = 1.50
    v = supply_snapshot_visit()
    assert amounts(v) == [("Maintenance", Decimal("13.00")), ("Upgrades", Decimal("39.00"))]


def test_a_supply_with_no_snapshot_adds_nothing() -> None:
    v = unpriced_supply_visit()
    assert amounts(v) == [("Maintenance", Decimal("21.00"))]


def test_tax_shop_supplies_and_misc_fees_all_spread() -> None:
    # extras 4.00 split 30:10
    v = all_fees_visit()
    assert amounts(v) == [("Maintenance", Decimal("33.00")), ("Upgrades", Decimal("11.00"))]


def test_all_zero_bases_put_the_extras_on_the_anchor() -> None:
    v = all_zero_bases_visit()
    assert amounts(v) == [("Maintenance", Decimal("0.00")), ("Upgrades", Decimal("5.00"))]


def test_no_line_ends_up_negative() -> None:
    # Half-up rounds each 0.005 share up, hands out 0.06 of a 0.03 tax and leaves the
    # anchor at -0.01, though it costs something. Rounded down, it takes the 3 cents.
    v = penny_lines_visit()
    assert amounts(v) == [
        ("Maintenance", Decimal("0.04")),
        *[("Maintenance", Decimal("0.01"))] * 5,
    ]


def test_extras_round_down_and_the_stray_cent_goes_to_a_paying_line() -> None:
    # Half-up would hand out 0.01 + 0.01, a cent too many. Rounded down, the stray
    # cent goes to the first line that costs something, not the $0 one.
    v = zero_line_in_category_visit()
    assert amounts(v) == [
        ("Maintenance", Decimal("0.00")),
        ("Upgrades", Decimal("1.01")),
        ("Upgrades", Decimal("1.00")),
    ]


def test_the_anchor_skips_a_costless_line_in_the_visit_category() -> None:
    # The $0 LED line keeps its $0, so it never picks up a cent or a PDF row.
    v = costless_category_line_visit()
    assert amounts(v) == [
        ("Upgrades", Decimal("0.00")),
        ("Maintenance", Decimal("10.34")),
        ("Maintenance", Decimal("20.66")),
    ]


def test_a_lineless_visit_is_one_visit_level_share() -> None:
    v = lineless_upgrades_visit()
    assert split_visit_cost(v) == [
        CostShare(line_item_id=None, category="Upgrades", amount=Decimal("15.00"))
    ]


def test_a_lineless_zero_visit_still_has_its_share() -> None:
    v = lineless_zero_visit()
    assert split_visit_cost(v) == [
        CostShare(line_item_id=None, category="Maintenance", amount=Decimal("0"))
    ]


def test_bases_that_cancel_out_do_not_divide_by_zero() -> None:
    v = cancelling_bases_visit()
    assert sum(s.amount for s in split_visit_cost(v)) == v.calculated_total_cost == Decimal("5.00")
    assert amounts(v) == [("Maintenance", Decimal("15.00")), ("Upgrades", Decimal("-10.00"))]


def test_a_negative_line_gets_none_of_the_extras() -> None:
    # Only lines that cost something carry the extras, whatever the signed total is.
    v = negative_base_total_visit()
    assert amounts(v) == [("Maintenance", Decimal("6.00")), ("Upgrades", Decimal("-10.00"))]


def test_bases_that_nearly_cancel_do_not_blow_up_the_shares() -> None:
    # Weighting by the signed total (0.01) used to hand out thousands each way.
    v = near_cancelling_bases_visit()
    assert amounts(v) == [("Maintenance", Decimal("15.00")), ("Upgrades", Decimal("-9.99"))]
    assert sum(s.amount for s in split_visit_cost(v)) == v.calculated_total_cost == Decimal("5.01")


def test_extras_spread_over_the_positive_lines_only() -> None:
    # Two positive lines, so the anchor's leftover can't hide a bad denominator.
    v = mixed_sign_visit()
    assert amounts(v) == [
        ("Maintenance", Decimal("11.00")),
        ("Upgrades", Decimal("11.00")),
        ("Upgrades", Decimal("-19.99")),
    ]


def test_the_anchor_is_the_first_of_several_lines_in_the_visit_category() -> None:
    # Each line gets 0.33 and the leftover cent goes to line 2, not line 3.
    shares = split_visit_cost(two_upgrades_lines_visit())
    assert [(s.line_item_id, s.category, s.amount) for s in shares] == [
        (1, "Maintenance", Decimal("10.33")),
        (2, "Upgrades", Decimal("10.34")),
        (3, "Upgrades", Decimal("10.33")),
    ]


def test_zero_amounts_keep_their_cents() -> None:
    assert [str(s.amount) for s in split_visit_cost(blank_line_visit())] == ["0.00"]


def test_shares_carry_their_line_ids_in_line_order() -> None:
    assert [s.line_item_id for s in split_visit_cost(zero_line_in_category_visit())] == [1, 2, 3]


@pytest.mark.parametrize(
    "visit", [pytest.param(build(), id=build.__name__) for build in ALL_VISITS]
)
def test_shares_always_add_up_to_the_visit_total(visit: ServiceVisit) -> None:
    assert sum(s.amount for s in split_visit_cost(visit)) == visit.calculated_total_cost


def test_category_totals_has_every_category_in_order() -> None:
    totals = category_totals([mixed_visit(), lineless_upgrades_visit()])
    assert list(totals) == ["Maintenance", "Upgrades", "Inspection", "Collision", "Detailing"]
    assert totals["Upgrades"] == Decimal("20.66") + Decimal("15.00")
    assert totals["Inspection"] == Decimal("0.00")


def test_the_category_order_covers_the_vocabulary_once_each() -> None:
    # A new category without a spot here would KeyError in category_totals.
    assert set(SERVICE_CATEGORY_ORDER) == set(get_args(ServiceCategory))
    assert len(SERVICE_CATEGORY_ORDER) == len(set(SERVICE_CATEGORY_ORDER))
