"""The fuel line helper (#344): count, money, the parent, and the update cases.

Pure, no database. Every amount is a Decimal at its column's scale, so the
anchors compare as text: 13.58, not 13.580 or 13.584615.
"""

from __future__ import annotations

from decimal import Decimal
from typing import get_args

import pytest

from app.models.fuel import FuelRecord, FuelRecordLine
from app.schemas._money import MONEY_MAX
from app.schemas.fuel import FuelLineIn, FuelRecordBase
from app.services.fuel_lines import (
    DERIVED_FIELDS,
    INCOMPATIBLE_FIELDS,
    LINE_FUEL_TYPES,
    LITERS_MAX,
    DerivedParent,
    FuelLinesError,
    LineValues,
    build_lines,
    check_compatible,
    conflict_error,
    derive_parent,
    derived_conflicts,
    require_flex,
    resolve_line_update,
    settle_lines,
    stored_line_values,
)
from tests._fuel_lines import overflow_lines

pytestmark = pytest.mark.unit

BOUNDS = "The fuels add up to more than one fill-up can hold"
LINE_CAP = "works out to a price or total too large to store"


def _in(fuel_type: str = "gasoline", liters: str = "10.000", **fields: object) -> FuelLineIn:
    return FuelLineIn.model_validate({"fuel_type": fuel_type, "liters": liters, **fields})


def _resent(stored: tuple[LineValues, ...]) -> list[FuelLineIn]:
    """Stored lines sent back whole, price and total both."""
    return [
        _in(
            v.fuel_type,
            str(v.liters),
            ethanol_pct=v.ethanol_pct,
            price_per_unit=str(v.price_per_unit),
            cost=str(v.cost),
        )
        for v in stored
    ]


def _refused(lines: list[FuelLineIn], rebate: Decimal | None = None) -> FuelLinesError:
    """The error settling these lines and deriving their parent raises."""
    with pytest.raises(FuelLinesError) as caught:
        derive_parent(settle_lines(lines), rebate)
    return caught.value


# ---------------------------------------------------------------------------
# settle_lines: count, order, a price or a total
# ---------------------------------------------------------------------------


def test_no_lines_settle_to_nothing() -> None:
    assert settle_lines([]) == ()


@pytest.mark.parametrize("count", [1, 4])
def test_one_line_or_four_is_the_count_error(count: int) -> None:
    with pytest.raises(FuelLinesError) as caught:
        settle_lines([_in(cost="10.00") for _ in range(count)])
    assert str(caught.value) == "A fill-up with more than one fuel takes 2 or 3 of them"


@pytest.mark.parametrize("count", [2, 3])
def test_two_or_three_lines_keep_pump_order(count: int) -> None:
    sent = [_in("e85", "30.000", cost="3.00"), _in("gasoline", "10.000", cost="1.00")]
    sent.append(_in("e85", "20.000", cost="2.00"))
    settled = settle_lines(sent[:count])
    assert [(v.fuel_type, v.liters) for v in settled] == [
        ("e85", Decimal("30.000")),
        ("gasoline", Decimal("10.000")),
        ("e85", Decimal("20.000")),
    ][:count]


def test_a_line_with_neither_price_nor_total_is_named_from_one() -> None:
    with pytest.raises(FuelLinesError) as caught:
        settle_lines([_in(cost="10.00"), _in()])
    assert str(caught.value) == "Fuel 2 needs a price or a total"


def test_a_line_is_named_by_the_number_it_was_given() -> None:
    """A CSV row can name its lines by the file's group numbers, which can skip one."""
    with pytest.raises(FuelLinesError) as caught:
        settle_lines([_in(cost="10.00"), _in()], numbers=(1, 3))
    assert str(caught.value) == "Fuel 3 needs a price or a total"


@pytest.mark.parametrize("numbers", [(1,), (1, 2, 3)])
def test_numbers_that_dont_fit_the_lines_are_a_callers_mistake(numbers: tuple[int, ...]) -> None:
    """A TypeError: zip's ValueError would pass for a FuelLinesError and show as a row error."""
    with pytest.raises(TypeError, match="numbers for 2 lines"):
        settle_lines([_in(cost="10.00"), _in(cost="12.00")], numbers=numbers)


# ---------------------------------------------------------------------------
# Money anchors (R6)
# ---------------------------------------------------------------------------


def _first(line: FuelLineIn) -> LineValues:
    """`line` settled next to a plain second line, since one alone is the count error."""
    return settle_lines([line, _in(cost="1.00")])[0]


@pytest.mark.parametrize(
    ("fields", "price", "cost"),
    [
        ({"price_per_unit": "0.7975", "cost": "13.59"}, "0.7975", "13.59"),
        ({"price_per_unit": "0.7975"}, "0.7975", "13.58"),
    ],
    ids=["sent cost kept", "cost worked out"],
)
def test_a_sent_total_is_kept_and_a_missing_one_is_worked_out(
    fields: dict[str, str], price: str, cost: str
) -> None:
    """17.034 x 0.7975 is 13.584615, so 13.58; the pump's 13.59 wins when it's sent."""
    line = _first(_in("gasoline", "17.034", **fields))
    assert (str(line.liters), str(line.price_per_unit), str(line.cost)) == ("17.034", price, cost)


def test_a_cost_only_line_gets_its_price() -> None:
    line = _first(_in("e85", "20.000", cost="30.00"))
    assert (str(line.price_per_unit), str(line.cost)) == ("1.5000", "30.00")


def test_a_zero_price_or_cost_works_out_to_zero_at_scale() -> None:
    assert str(_first(_in(price_per_unit="0")).cost) == "0.00"
    assert str(_first(_in(cost="0")).price_per_unit) == "0.0000"


def test_a_sent_total_rounds_before_it_counts() -> None:
    """OptionalMoney has no decimal_places, so 10.005 has to become 10.01 first (F2-5)."""
    settled = settle_lines([_in(liters="5.000", cost="10.005"), _in(liters="5.000", cost="10.005")])
    assert [str(v.cost) for v in settled] == ["10.01", "10.01"]
    parent = derive_parent(settled, None)
    assert (str(parent.cost), str(parent.price_per_unit)) == ("20.02", "2.0020")


# ---------------------------------------------------------------------------
# derive_parent (R6, R7)
# ---------------------------------------------------------------------------

E85_AND_GAS = [_in("e85", "20.000", cost="30.00"), _in("gasoline", "30.000", cost="30.00")]


def test_the_parent_sums_and_prices_its_lines() -> None:
    parent = derive_parent(settle_lines(E85_AND_GAS), None)
    assert parent.as_columns() == {
        "liters": Decimal("50.000"),
        "price_per_unit": Decimal("1.2000"),
        "cost": Decimal("60.00"),
        "price_basis": "per_volume",
        "fuel_type_used": "e85",
        "fuel_grade": None,
        "octane": None,
        "octane_scale": None,
        "diesel_grade": None,
    }
    assert (str(parent.liters), str(parent.cost), str(parent.price_per_unit)) == (
        "50.000",
        "60.00",
        "1.2000",
    )


@pytest.mark.parametrize(
    ("rebate", "cost"), [("5.00", "55.00"), ("5.005", "54.99"), ("60.00", "0.00")]
)
def test_a_rebate_comes_off_the_parent_once(rebate: str, cost: str) -> None:
    """Lines stay gross; the price is the gross one too.

    A rebate rounds before it comes off: 5.005 is 5.01, so 54.99, where the
    unrounded 54.995 would store as 55.00.
    """
    settled = settle_lines(E85_AND_GAS)
    parent = derive_parent(settled, Decimal(rebate))
    assert str(parent.cost) == cost
    assert str(parent.price_per_unit) == "1.2000"
    assert [str(v.cost) for v in settled] == ["30.00", "30.00"]


def test_a_line_sent_with_the_total_the_form_showed_stores_that_cent() -> None:
    """C-H4: 4.5 US gal at 3.019 shows 13.59 on the form, which sends it as the line's total.

    Regression guard: the server already keeps a sent total. Left out, the total
    is 17.034 L at the 0.7975 the price rounds to, 13.58, so a rebate equal to
    what the form showed is a cent over the fuels and refused.
    """
    shown = _in("gasoline", "17.034", price_per_unit="0.797535426069", cost="13.59")
    free = _in("e85", "3.785", price_per_unit="0", cost="0")
    parent = derive_parent(settle_lines([shown, free]), Decimal("13.59"))
    assert (str(parent.cost), [str(v.cost) for v in settle_lines([shown, free])]) == (
        "0.00",
        ["13.59", "0.00"],
    )
    worked_out = _in("gasoline", "17.034", price_per_unit="0.797535426069")
    assert str(settle_lines([worked_out, free])[0].cost) == "13.58"
    assert str(_refused([worked_out, free], Decimal("13.59"))) == (
        "The rebate can't be more than the fuels cost"
    )


@pytest.mark.parametrize(
    ("rebate", "cost"),
    [("72.004", "0.00"), ("72.005", None)],
)
def test_a_rebate_is_compared_with_the_gross_in_cents_half_up(
    rebate: str, cost: str | None
) -> None:
    """C-M2: 72.004 rounds to the 72.00 the fuels cost, 72.005 to a cent over.

    Regression guard for the form's own check, which now rounds the same way.
    """
    lines = [
        _in("gasoline", "40.000", price_per_unit="1.5"),
        _in("e85", "10.000", price_per_unit="1.2"),
    ]
    if cost is None:
        assert (
            str(_refused(lines, Decimal(rebate))) == "The rebate can't be more than the fuels cost"
        )
    else:
        assert str(derive_parent(settle_lines(lines), Decimal(rebate)).cost) == cost


def test_a_rebate_past_the_fuels_cost_is_refused() -> None:
    error = _refused(E85_AND_GAS, Decimal("60.01"))
    assert str(error) == "The rebate can't be more than the fuels cost"


@pytest.mark.parametrize("fuel_type", ["gasoline", "e85"])
def test_lines_of_one_fuel_give_the_parent_that_fuel(fuel_type: str) -> None:
    """O2: E85 only when gasoline and E85 are mixed."""
    lines = [_in(fuel_type, cost="10.00"), _in(fuel_type, cost="12.00")]
    assert derive_parent(settle_lines(lines), None).fuel_type_used == fuel_type


def test_three_full_lines_hold_more_litres_than_a_fill_up() -> None:
    error = _refused([_in(liters="9999.999", price_per_unit="1") for _ in range(3)])
    assert (str(error), error.field) == (BOUNDS, "liters")


def test_litres_up_to_a_fill_ups_most_pass() -> None:
    lines = [_in(liters="9999.998", cost="1.00"), _in(liters="0.001", cost="1.00")]
    assert derive_parent(settle_lines(lines), None).liters == LITERS_MAX


def test_three_lines_at_most_money_cost_more_than_a_fill_up_holds() -> None:
    """Each works out to 999999999.9990 a litre, under the line cap; the gross is past MONEY_MAX."""
    error = _refused([_in(liters="10.000", cost=str(MONEY_MAX)) for _ in range(3)])
    assert (str(error), error.field) == (BOUNDS, "cost")


def test_a_parent_price_past_its_column_is_refused() -> None:
    """A sent cost isn't checked against its price, so each line fits; the parent is 5000000495.0000."""
    lines = [
        _in(liters="0.001", price_per_unit="1", cost="9999999.99"),
        _in(liters="0.001", price_per_unit="1", cost="1.00"),
    ]
    error = _refused(lines)
    assert (str(error), error.field) == (BOUNDS, "price_per_unit")


def test_no_lines_have_no_parent() -> None:
    """A caller's mistake gets a TypeError saying so, not a 0/0 InvalidOperation."""
    with pytest.raises(TypeError, match="got none"):
        derive_parent((), None)


# ---------------------------------------------------------------------------
# check_compatible
# ---------------------------------------------------------------------------

SET_ON_A_CHARGE_OR_PROPANE_FILL = {
    "kwh": Decimal("0"),
    "propane_liters": Decimal("10.000"),
    "tank_size_kg": Decimal("9.000"),
    "tank_quantity": 1,
    "soc_start_pct": Decimal("20"),
    "soc_end_pct": Decimal("80"),
    "charge_level": "L2",
    "charge_location": "home",
    "battery_soh_pct": Decimal("95"),
}


def test_every_incompatible_field_is_tried() -> None:
    assert set(SET_ON_A_CHARGE_OR_PROPANE_FILL) | {"missed_fillup"} == set(INCOMPATIBLE_FIELDS)


@pytest.mark.parametrize(
    ("field", "value"),
    [*SET_ON_A_CHARGE_OR_PROPANE_FILL.items(), ("missed_fillup", True)],
)
def test_lines_refuse_a_charge_propane_or_missed_field(field: str, value: object) -> None:
    with pytest.raises(FuelLinesError) as caught:
        check_compatible({field: value})
    assert str(caught.value) == (
        "A fill-up with more than one fuel can't also be a charge, a propane fill or a missed fill-up"
    )


@pytest.mark.parametrize("missed", [False, None])
def test_lines_pass_with_those_fields_empty(missed: bool | None) -> None:
    check_compatible({**dict.fromkeys(INCOMPATIBLE_FIELDS), "missed_fillup": missed})
    check_compatible({})


# ---------------------------------------------------------------------------
# resolve_line_update (R9)
# ---------------------------------------------------------------------------

PRICE_ONLY = [
    _in("e85", "20.000", price_per_unit="1.2345"),
    _in("gasoline", "30.000", price_per_unit="0.9876"),
]
STORED = settle_lines(PRICE_ONLY)
CHANGED_LITRE = [
    _in("e85", "20.001", price_per_unit="1.2345"),
    _in("gasoline", "30.000", price_per_unit="0.9876"),
]
REORDERED = [PRICE_ONLY[1], PRICE_ONLY[0]]


@pytest.mark.parametrize(
    ("stored", "sent", "was_sent", "kind", "lines"),
    [
        ((), None, False, "none", ()),
        ((), [], True, "none", ()),
        ((), None, True, "none", ()),
        ((), PRICE_ONLY, True, "set", STORED),
        (STORED, None, False, "keep", ()),
        (STORED, _resent(STORED), True, "keep", ()),
        (STORED, PRICE_ONLY, True, "keep", ()),
        (STORED, CHANGED_LITRE, True, "set", settle_lines(CHANGED_LITRE)),
        (STORED, REORDERED, True, "set", settle_lines(REORDERED)),
        (STORED, [], True, "collapse", ()),
        (STORED, None, True, "collapse", ()),
    ],
    ids=[
        "no stored, omitted",
        "no stored, []",
        "no stored, null",
        "no stored, two lines",
        "stored, omitted",
        "stored, equal",
        "stored computed costs, resent price only",
        "stored, a changed litre",
        "stored, reordered",
        "stored, []",
        "stored, null",
    ],
)
def test_an_update_resolves_to_one_case(
    stored: tuple[LineValues, ...],
    sent: list[FuelLineIn] | None,
    was_sent: bool,
    kind: str,
    lines: tuple[LineValues, ...],
) -> None:
    update = resolve_line_update(stored, sent, was_sent)
    assert (update.kind, update.lines) == (kind, lines)


def test_a_replacement_is_settled_before_it_is_compared() -> None:
    """A replacement with a line missing both price and total is refused, not stored."""
    with pytest.raises(FuelLinesError, match="Fuel 2 needs a price or a total"):
        resolve_line_update(STORED, [PRICE_ONLY[0], _in()], True)


# ---------------------------------------------------------------------------
# derived_conflicts
# ---------------------------------------------------------------------------

PARENT = DerivedParent(
    liters=Decimal("50.000"),
    cost=Decimal("60.00"),
    price_per_unit=Decimal("1.2000"),
    price_basis="per_volume",
    fuel_type_used="e85",
)


@pytest.mark.parametrize(
    ("sent", "named"),
    [
        ({"liters": 50}, []),
        ({"liters": "50.0000"}, []),
        ({"liters": 49}, ["liters"]),
        ({"octane": None}, []),
        ({"price_basis": "per_kwh"}, ["price_basis"]),
        ({"cost": Decimal("60.004"), "notes": "receipt in the glovebox"}, []),
        ({"liters": None}, ["liters"]),
        # 1.2 is 1.2000 at scale, so only the other two differ, in DERIVED_FIELDS order.
        (
            {"fuel_type_used": "gasoline", "cost": "59.99", "price_per_unit": "1.2"},
            ["cost", "fuel_type_used"],
        ),
    ],
)
def test_a_derived_field_sent_is_compared_at_column_scale(
    sent: dict[str, object], named: list[str]
) -> None:
    assert derived_conflicts(sent, PARENT) == named


def test_a_conflict_names_its_field() -> None:
    error = conflict_error("liters")
    assert str(error) == "liters comes from the fill-up's fuels, so it can't be changed on its own"
    assert error.field == "liters"


# ---------------------------------------------------------------------------
# Pins
# ---------------------------------------------------------------------------


def _le(model: type[FuelRecordBase] | type[FuelLineIn], name: str) -> Decimal:
    found = [m.le for m in model.model_fields[name].metadata if getattr(m, "le", None) is not None]
    assert len(found) == 1, found
    return Decimal(str(found[0]))


def test_the_litre_cap_is_a_fill_ups() -> None:
    assert LITERS_MAX == _le(FuelRecordBase, "liters")
    assert LITERS_MAX == _le(FuelLineIn, "liters")


def test_the_line_fuels_are_the_ones_a_line_takes() -> None:
    assert get_args(FuelLineIn.model_fields["fuel_type"].annotation) == LINE_FUEL_TYPES


def test_the_field_lists_name_real_columns() -> None:
    """A misspelt name would never be checked, and nothing else would notice."""
    columns = set(FuelRecord.__table__.c.keys())
    assert set(DERIVED_FIELDS) <= columns
    assert set(INCOMPATIBLE_FIELDS) <= columns


# ---------------------------------------------------------------------------
# Per-line caps (R6, Codex 1 R1-H3)
# ---------------------------------------------------------------------------


def test_a_line_past_its_price_cap_is_refused_before_the_parent() -> None:
    sent = [FuelLineIn.model_validate(line) for line in overflow_lines()]
    with pytest.raises(FuelLinesError) as caught:
        settle_lines(sent)
    assert (str(caught.value), caught.value.field) == (f"Fuel 1 {LINE_CAP}", "lines")
    # The same lines priced as they'd work out make a parent that fits, so
    # only the line cap stops them.
    unchecked = (
        LineValues(
            "e85", None, Decimal("0.001"), Decimal("1000000000.0000"), Decimal("1000000.00")
        ),
        LineValues("gasoline", None, Decimal("10.000"), Decimal("1.0000"), Decimal("10.00")),
    )
    parent = derive_parent(unchecked, None)
    assert (str(parent.liters), str(parent.cost)) == ("10.001", "1000010.00")


def test_a_line_past_its_total_cap_is_refused() -> None:
    sent = [
        _in("e85", "9999.999", price_per_unit="999999999.9999"),
        _in("gasoline", "1.000", price_per_unit="1"),
    ]
    with pytest.raises(FuelLinesError) as caught:
        settle_lines(sent)
    assert (str(caught.value), caught.value.field) == (f"Fuel 1 {LINE_CAP}", "lines")


def test_a_dear_line_inside_its_caps_passes() -> None:
    settled = settle_lines(
        [_in("e85", "0.001", cost="999.99"), _in("gasoline", "1.000", cost="1.00")]
    )
    assert str(settled[0].price_per_unit) == "999990.0000"
    assert str(derive_parent(settled, None).cost) == "1000.99"


# ---------------------------------------------------------------------------
# The flex gate and the stored rows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fuel_type", "secondary"), [("gasoline", "e85"), ("e85", None), ("Flex Fuel", None)]
)
def test_a_flex_vehicle_can_have_lines(fuel_type: str, secondary: str | None) -> None:
    require_flex(fuel_type, secondary)


@pytest.mark.parametrize(("fuel_type", "secondary"), [("gasoline", None), (None, None)])
def test_any_other_vehicle_cant(fuel_type: str | None, secondary: str | None) -> None:
    with pytest.raises(FuelLinesError) as caught:
        require_flex(fuel_type, secondary)
    assert (
        str(caught.value)
        == "Only a flex fuel vehicle (E85) can have more than one fuel on a fill-up"
    )


def test_built_lines_take_positions_in_order_and_read_back_the_same() -> None:
    settled = settle_lines([_in("e85", "30.000", ethanol_pct=70, cost="3.00"), *PRICE_ONLY])
    rows = build_lines(settled)
    assert all(isinstance(row, FuelRecordLine) for row in rows)
    assert [(row.position, row.fuel_type, row.ethanol_pct) for row in rows] == [
        (0, "e85", 70),
        (1, "e85", None),
        (2, "gasoline", None),
    ]
    assert stored_line_values(rows) == settled
