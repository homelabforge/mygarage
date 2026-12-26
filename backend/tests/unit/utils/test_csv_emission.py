"""What a v6 CSV export puts in a header cell and in a value cell.

Issue #152 phase 2b task 3. `app.utils.csv_emission` is the emitting half of
the pair whose reading half is `app.utils.csv_units` (task 2). The two must
agree exactly, so the last class here drives a header this module emits back
through the importer's own context builder and asserts it binds to the same
quantity and the same token.

Every expected header and every expected cell below is a HAND-WRITTEN
literal. Deriving them through `format_label`, `ADAPTERS[token].label` or the
emission table itself would put both sides of the assertion on one
definition, which is this project's most common test defect.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import get_args

import pytest
from fastapi import HTTPException

from app.constants.units import IMPERIAL_PRESET, METRIC_PRESET, UnitSet
from app.utils.csv_emission import (
    EMITTED_COLUMNS,
    BasisPrice,
    apply_unit_set,
    cell_for,
    header_for,
    marker_for,
    price_cell,
    token_for,
)
from app.utils.csv_safe import sanitize_csv_cell
from app.utils.csv_units import (
    _CANONICAL_TOKEN,
    _IMPERIAL_TOKEN,
    DEF_PRICE,
    FUEL_CONSUMPTION,
    FUEL_LINE_PRICE_SPECS,
    FUEL_LINE_PRICES,
    FUEL_LINE_VOLUME_SPECS,
    FUEL_LINE_VOLUMES,
    FUEL_PRICE,
    FUEL_PROPANE_VOLUME,
    FUEL_SPEED,
    FUEL_TANK_SIZE,
    FUEL_TEMPERATURE,
    FUEL_VOLUME,
    MILEAGE_LIMIT_DISTANCE,
    ODOMETER_DISTANCE,
    QUANTITY_TOKENS,
    READING_DISTANCE,
    TIRE_MIN_TREAD,
    TIRE_PRESSURE,
    TIRE_TREAD_DEPTH,
    QuantitySpec,
    build_csv_unit_context,
    mass_factor,
)
from app.utils.unit_adapters import ADAPTERS

# The UK imperial set: imperial with UK gallons. Written out rather than
# imported from `default_unit_prefs`, so this file pins the shape it means.
UK_IMPERIAL = UnitSet.model_validate(
    IMPERIAL_PRESET.model_dump()
    | {"volume": "gal_uk", "consumption": "mpg_uk", "secondary_gallon": "uk"}
)


class TestVocabularyIsBijectiveWithAdapters:
    """Header tokens are the phase-1 vocabulary, and it is a bijection.

    `len(ADAPTERS) == len(set(ADAPTERS))` is vacuous: dict keys are unique by
    construction. The real property is that flattening every physical-unit
    `Literal` on `UnitSet` yields a set with no cross-field duplicates, and
    that this set is exactly `ADAPTERS`' key set. That is what makes a header
    token identify its unit on its own.
    """

    def test_no_token_appears_in_two_quantities(self) -> None:
        """A token shared by two quantities could not identify its unit."""
        flattened: list[str] = []
        for field, info in UnitSet.model_fields.items():
            if field == "secondary_gallon":
                # `us` / `uk` are a gallon-flavour preference, not a unit, and
                # never appear in a header. They are also not adapter keys.
                continue
            flattened.extend(get_args(info.annotation))
        duplicates = sorted({t for t in flattened if flattened.count(t) > 1})
        assert duplicates == []

    def test_the_physical_vocabulary_is_exactly_the_adapter_key_set(self) -> None:
        """Every token has an adapter, and every adapter has a token."""
        flattened: set[str] = set()
        for field, info in UnitSet.model_fields.items():
            if field == "secondary_gallon":
                continue
            flattened.update(get_args(info.annotation))
        assert flattened == set(ADAPTERS)

    def test_secondary_gallon_values_are_not_adapter_keys(self) -> None:
        """Pins the exclusion above rather than leaving it as a comment."""
        assert set(get_args(UnitSet.model_fields["secondary_gallon"].annotation)) == {"us", "uk"}
        assert "us" not in ADAPTERS
        assert "uk" not in ADAPTERS


class TestEmittedHeaders:
    """`Base (token)`, case-significant, one hand-written literal per token."""

    def test_distance_headers(self) -> None:
        column = EMITTED_COLUMNS["Odometer (km)"]
        assert header_for(column, "km") == "Odometer (km)"
        assert header_for(column, "mi") == "Odometer (mi)"

    def test_reading_headers(self) -> None:
        column = EMITTED_COLUMNS["Reading (km)"]
        assert header_for(column, "km") == "Reading (km)"
        assert header_for(column, "mi") == "Reading (mi)"

    def test_volume_headers_distinguish_the_two_gallons(self) -> None:
        """Headers carry the token, never the display label. The UK labels say
        (UK) now, but files exported before that still say `Volume (gal_uk)`,
        so the header can't follow the label around."""
        column = EMITTED_COLUMNS["Liters"]
        assert header_for(column, "L") == "Volume (L)"
        assert header_for(column, "gal_us") == "Volume (gal_us)"
        assert header_for(column, "gal_uk") == "Volume (gal_uk)"
        assert header_for(column, "gal_uk") != f"Volume ({ADAPTERS['gal_uk'].label})"

    def test_fuel_price_headers(self) -> None:
        column = EMITTED_COLUMNS["Price Per Liter"]
        assert header_for(column, "L") == "Price Per Unit (L)"
        assert header_for(column, "gal_us") == "Price Per Unit (gal_us)"
        assert header_for(column, "gal_uk") == "Price Per Unit (gal_uk)"

    def test_def_price_headers_use_the_same_spelling_as_fuel(self) -> None:
        column = EMITTED_COLUMNS["Price Per Unit"]
        assert header_for(column, "L") == "Price Per Unit (L)"
        assert header_for(column, "gal_us") == "Price Per Unit (gal_us)"

    def test_temperature_headers_use_the_lowercase_token(self) -> None:
        """`(c)` and `(f)`, not the `(C)` / `(F)` display labels v5 emitted."""
        column = EMITTED_COLUMNS["Outside Temp (C)"]
        assert header_for(column, "c") == "Outside Temp (c)"
        assert header_for(column, "f") == "Outside Temp (f)"

    def test_consumption_headers_share_one_base_name(self) -> None:
        """v5 changed the BASE name on imperial export (`OBC L/100km` ->
        `OBC MPG`). v6 has one base and a token, so all four fit."""
        column = EMITTED_COLUMNS["OBC L/100km"]
        assert header_for(column, "l_100km") == "OBC Economy (l_100km)"
        assert header_for(column, "km_l") == "OBC Economy (km_l)"
        assert header_for(column, "mpg_us") == "OBC Economy (mpg_us)"
        assert header_for(column, "mpg_uk") == "OBC Economy (mpg_uk)"

    def test_speed_headers_use_the_token_not_the_display_label(self) -> None:
        """`kmh`, not `km/h`."""
        column = EMITTED_COLUMNS["OBC Avg Speed (km/h)"]
        assert header_for(column, "kmh") == "OBC Avg Speed (kmh)"
        assert header_for(column, "mph") == "OBC Avg Speed (mph)"

    @pytest.mark.parametrize(
        ("canonical", "us", "uk"),
        [
            ("Fuel 1 Volume (L)", "Fuel 1 Volume (gal_us)", "Fuel 1 Volume (gal_uk)"),
            ("Fuel 2 Volume (L)", "Fuel 2 Volume (gal_us)", "Fuel 2 Volume (gal_uk)"),
            ("Fuel 3 Volume (L)", "Fuel 3 Volume (gal_us)", "Fuel 3 Volume (gal_uk)"),
            (
                "Fuel 1 Price Per Unit (L)",
                "Fuel 1 Price Per Unit (gal_us)",
                "Fuel 1 Price Per Unit (gal_uk)",
            ),
            (
                "Fuel 2 Price Per Unit (L)",
                "Fuel 2 Price Per Unit (gal_us)",
                "Fuel 2 Price Per Unit (gal_uk)",
            ),
            (
                "Fuel 3 Price Per Unit (L)",
                "Fuel 3 Price Per Unit (gal_us)",
                "Fuel 3 Price Per Unit (gal_uk)",
            ),
        ],
    )
    def test_fuel_line_headers_keep_their_group_and_say_their_gallon(
        self, canonical: str, us: str, uk: str
    ) -> None:
        """Each Fuel group's volume and price spell their own unit (#344, R16)."""
        column = EMITTED_COLUMNS[canonical]
        assert header_for(column, "L") == canonical
        assert header_for(column, "gal_us") == us
        assert header_for(column, "gal_uk") == uk

    def test_token_comes_from_the_units_field_the_column_declares(self) -> None:
        assert token_for(EMITTED_COLUMNS["Odometer (km)"], IMPERIAL_PRESET) == "mi"
        assert token_for(EMITTED_COLUMNS["Liters"], UK_IMPERIAL) == "gal_uk"
        # Price is denominated in a volume, so it follows `volume`.
        assert token_for(EMITTED_COLUMNS["Price Per Liter"], UK_IMPERIAL) == "gal_uk"
        assert token_for(EMITTED_COLUMNS["Outside Temp (C)"], METRIC_PRESET) == "c"


class TestEmittedPrecision:
    """The per-column decimal places, as hand-written expected cells.

    Sentinels: 500.00 km, 40.000 L, 1.500 per litre, 20.0 C, 8.00 L/100km,
    100.0 km/h. The metric cells reproduce the stored `Numeric` scale exactly;
    the non-metric cells carry at least as much information as the metric one.
    """

    def test_distance(self) -> None:
        column = EMITTED_COLUMNS["Odometer (km)"]
        assert cell_for(column, "km", Decimal("500.00")) == "500.00"
        # 500 / 1.609344 = 310.68560...; 3 dp because 0.01 mi is 16.1 m, which
        # cannot round-trip the 10 m half-step of NUMERIC(10, 2) kilometres.
        assert cell_for(column, "mi", Decimal("500.00")) == "310.686"

    def test_reading_matches_odometer(self) -> None:
        column = EMITTED_COLUMNS["Reading (km)"]
        assert cell_for(column, "km", Decimal("500.00")) == "500.00"
        assert cell_for(column, "mi", Decimal("500.00")) == "310.686"

    def test_volume(self) -> None:
        column = EMITTED_COLUMNS["Liters"]
        assert cell_for(column, "L", Decimal("40.000")) == "40.000"
        # 40 / 3.785411784 = 10.566882...; 4 dp because 0.001 gal is 3.79 mL
        # and the litre cell carries 1 mL.
        assert cell_for(column, "gal_us", Decimal("40.000")) == "10.5669"
        # 40 / 4.54609 = 8.798770...
        assert cell_for(column, "gal_uk", Decimal("40.000")) == "8.7988"

    def test_price_is_denominator_aware(self) -> None:
        """A price per gallon is a price per litre MULTIPLIED by the litres in
        a gallon: the bigger the unit you buy, the more it costs. Scaling it
        the way a volume scales (dividing) is the classic sign error, and it
        is off by 14x for US gallons."""
        column = EMITTED_COLUMNS["Price Per Liter"]
        assert cell_for(column, "L", Decimal("1.5000")) == "1.5000"
        # 1.5 * 3.785411784 = 5.678118 (rounds to 5.6781)
        assert cell_for(column, "gal_us", Decimal("1.5000")) == "5.6781"
        # 1.5 * 4.54609 = 6.819135
        assert cell_for(column, "gal_uk", Decimal("1.5000")) == "6.8191"

    def test_def_price_matches_fuel_price(self) -> None:
        column = EMITTED_COLUMNS["Price Per Unit"]
        assert cell_for(column, "L", Decimal("1.5000")) == "1.5000"
        assert cell_for(column, "gal_us", Decimal("1.5000")) == "5.6781"

    @pytest.mark.parametrize("n", [1, 2, 3])
    def test_a_fuel_line_writes_like_the_fill_ups_own_volume_and_price(self, n: int) -> None:
        """A line's price is per a volume too, so it's multiplied by the gallon, not divided."""
        volume = EMITTED_COLUMNS[f"Fuel {n} Volume (L)"]
        assert cell_for(volume, "L", Decimal("40.000")) == "40.000"
        assert cell_for(volume, "gal_us", Decimal("40.000")) == "10.5669"
        assert cell_for(volume, "gal_uk", Decimal("40.000")) == "8.7988"
        price = EMITTED_COLUMNS[f"Fuel {n} Price Per Unit (L)"]
        assert cell_for(price, "L", Decimal("1.5000")) == "1.5000"
        assert cell_for(price, "gal_us", Decimal("1.5000")) == "5.6781"
        assert cell_for(price, "gal_uk", Decimal("1.5000")) == "6.8191"

    def test_temperature(self) -> None:
        column = EMITTED_COLUMNS["Outside Temp (C)"]
        assert cell_for(column, "c", Decimal("22.33")) == "22.33"
        # 22.33 C = 72.194 F. Two decimals in Fahrenheit are FINER than two in
        # Celsius, so the metric precision survives without gaining a place.
        assert cell_for(column, "f", Decimal("22.33")) == "72.19"

    def test_consumption(self) -> None:
        column = EMITTED_COLUMNS["OBC L/100km"]
        assert cell_for(column, "l_100km", Decimal("8.0000")) == "8.0000"
        # 100 / 8 = 12.5
        assert cell_for(column, "km_l", Decimal("8.0000")) == "12.500000"
        # 235.2145833... / 8 = 29.4018229 (rounds to 29.40182)
        assert cell_for(column, "mpg_us", Decimal("8.0000")) == "29.40182"
        # 282.4809363... / 8 = 35.310117 (rounds to 35.31012)
        assert cell_for(column, "mpg_uk", Decimal("8.0000")) == "35.31012"

    def test_speed(self) -> None:
        column = EMITTED_COLUMNS["OBC Avg Speed (km/h)"]
        assert cell_for(column, "kmh", Decimal("100.0")) == "100.0"
        # 100 / 1.609344 = 62.13712...
        assert cell_for(column, "mph", Decimal("100.0")) == "62.14"

    def test_none_is_an_empty_cell_in_every_unit(self) -> None:
        for canonical, column in EMITTED_COLUMNS.items():
            token = token_for(column, METRIC_PRESET)
            assert cell_for(column, token, None) == "", canonical

    def test_a_reciprocal_adapter_renders_zero_as_an_empty_cell(self) -> None:
        """0 L/100km has no MPG. The linear form still prints 0."""
        column = EMITTED_COLUMNS["OBC L/100km"]
        assert cell_for(column, "l_100km", Decimal("0")) == "0.0000"
        assert cell_for(column, "mpg_us", Decimal("0")) == ""


class TestPriceCellByBasis:
    """A fuel price goes out by its basis (K9), whatever its header's volume says.

    Sentinels: 2.2047 a kg, 0.3000 a kWh, 25.0000 a tank, 1.5000 a litre.
    """

    def test_per_weight_on_a_kg_account_keeps_all_four_places(self) -> None:
        price = BasisPrice(Decimal("2.2047"), "per_weight")
        assert price_cell(price, "L", METRIC_PRESET) == "2.2047"

    def test_per_weight_on_a_lb_account_carries_five(self) -> None:
        # 2.2047 * 0.45359237 = 1.0000351; at four it'd come back 2.2046.
        price = BasisPrice(Decimal("2.2047"), "per_weight")
        assert price_cell(price, "gal_us", IMPERIAL_PRESET) == "1.00004"

    def test_per_kwh_and_per_tank_go_out_as_stored(self) -> None:
        assert price_cell(BasisPrice(Decimal("0.3"), "per_kwh"), "gal_us", IMPERIAL_PRESET) == (
            "0.3000"
        )
        assert price_cell(BasisPrice(Decimal("25"), "per_tank"), "gal_uk", UK_IMPERIAL) == (
            "25.0000"
        )

    def test_per_volume_and_no_basis_are_per_the_headers_volume(self) -> None:
        # 1.5 * 3.785411784 = 5.678118
        for basis in ("per_volume", None):
            price = BasisPrice(Decimal("1.5000"), basis)
            assert price_cell(price, "gal_us", IMPERIAL_PRESET) == "5.6781", basis
            assert price_cell(price, "L", METRIC_PRESET) == "1.5000", basis

    def test_no_price_is_an_empty_cell_on_every_basis(self) -> None:
        for basis in ("per_volume", "per_weight", "per_tank", "per_kwh", None):
            assert price_cell(BasisPrice(None, basis), "gal_us", IMPERIAL_PRESET) == "", basis


class TestAPerWeightPriceNeedsItsMassUnit:
    def test_without_a_tank_size_column_the_reader_names_the_cause(self) -> None:
        """The import refuses this row first; the reader still says why if anything else asks."""
        context = build_csv_unit_context(
            ["units_version", "unit_system", "Price Per Unit (L)"],
            [{"units_version": "8", "unit_system": "metric"}],
            (FUEL_PRICE, FUEL_TANK_SIZE),
        )
        with pytest.raises(ValueError, match="a per_weight price needs a Tank Size column"):
            context.price_to_canonical(Decimal("1"), "per_weight")
        # And a litre is no weight, though ADAPTERS has a factor for it.
        with pytest.raises(ValueError, match="'L' is not a mass token"):
            mass_factor("L")


class TestRoundingIsHalfUp:
    """One rounding mode, stated once and applied everywhere.

    Python's default for `Decimal` is ROUND_HALF_EVEN, so a cell sitting
    exactly on a half-step is the discriminator: 1.005 km at two decimals is
    "1.01" half-up and "1.00" half-even.
    """

    def test_a_distance_on_the_half_step_rounds_away_from_zero(self) -> None:
        column = EMITTED_COLUMNS["Odometer (km)"]
        assert cell_for(column, "km", Decimal("1.005")) == "1.01"

    def test_a_volume_on_the_half_step_rounds_away_from_zero(self) -> None:
        column = EMITTED_COLUMNS["Liters"]
        assert cell_for(column, "L", Decimal("1.0005")) == "1.001"

    def test_a_temperature_on_the_half_step_rounds_away_from_zero(self) -> None:
        column = EMITTED_COLUMNS["Outside Temp (C)"]
        assert cell_for(column, "c", Decimal("0.125")) == "0.13"


class TestCellsAreNumericOnly:
    """No `adapter.format()` output ever reaches a cell.

    `format()` adds a thousands separator and a unit label, both of which turn
    a numeric CSV cell into text a spreadsheet will not sum.
    """

    def test_a_large_value_carries_no_thousands_separator(self) -> None:
        column = EMITTED_COLUMNS["Odometer (km)"]
        assert cell_for(column, "km", Decimal("1234567.89")) == "1234567.89"
        # What the primitive formatter would have produced instead.
        assert ADAPTERS["km"].format(Decimal("1234567.89")) == "1,234,568 km"

    def test_a_negative_value_stays_a_plain_number(self) -> None:
        """`-` is one of the CSV formula-injection lead characters.

        `sanitize_csv_cell` exempts strings that parse as a number, so a
        sub-zero temperature must reach the file as `-10.00` and not as
        `'-10.00`. Asserted through the sanitiser the export actually applies,
        because a cell this module made non-numeric would be quoted there and
        stop being a number in the spreadsheet.
        """
        column = EMITTED_COLUMNS["Outside Temp (C)"]
        assert cell_for(column, "c", Decimal("-10.00")) == "-10.00"
        # -10 C = 14 F
        assert cell_for(column, "f", Decimal("-10.00")) == "14.00"
        assert sanitize_csv_cell(cell_for(column, "c", Decimal("-10.00"))) == "-10.00"

    def test_no_cell_contains_a_letter_or_a_comma(self) -> None:
        for canonical, column in EMITTED_COLUMNS.items():
            for token in column.decimals:
                cell = cell_for(column, token, Decimal("1234.5"))
                assert "," not in cell, (canonical, token, cell)
                assert not any(ch.isalpha() for ch in cell), (canonical, token, cell)


class TestMarker:
    """`metric | imperial | custom`, decided by the RESOLVED set only.

    `marker = user.unit_preference` passes the four obvious cases and fails
    both of the discriminating ones below.
    """

    def test_the_metric_preset_is_metric(self) -> None:
        assert marker_for(METRIC_PRESET) == "metric"

    def test_the_imperial_preset_is_imperial(self) -> None:
        assert marker_for(IMPERIAL_PRESET) == "imperial"

    def test_a_set_resolving_to_metric_is_metric_however_it_was_stored(self) -> None:
        """A `custom` account whose eleven columns spell out the metric preset
        is metric. Reading `unit_preference` would say `custom` here."""
        rebuilt = UnitSet.model_validate(METRIC_PRESET.model_dump())
        assert marker_for(rebuilt) == "metric"

    def test_one_override_off_a_preset_is_custom(self) -> None:
        """Reading `unit_preference` would say `metric` here."""
        one_off = UnitSet.model_validate(METRIC_PRESET.model_dump() | {"volume": "gal_uk"})
        assert marker_for(one_off) == "custom"

    def test_uk_imperial_is_custom_because_imperial_uk_is_no_longer_emitted(self) -> None:
        """v6 stops emitting the `imperial_uk` marker: the gallon flavour now
        travels in the header token. It is still ACCEPTED on import forever."""
        assert marker_for(UK_IMPERIAL) == "custom"

    def test_the_marker_is_never_imperial_uk(self) -> None:
        assert marker_for(UK_IMPERIAL) != "imperial_uk"


class TestApplyUnitSet:
    """The whole-table rewrite: headers renamed, unit cells converted, every
    other cell passed through untouched."""

    def test_dimensionless_columns_pass_through(self) -> None:
        headers = ["Date", "Odometer (km)", "Notes"]
        rows: list[list[object]] = [["2026-05-18", Decimal("500.00"), "hello, world"]]
        out_headers, out_rows = apply_unit_set(headers, rows, IMPERIAL_PRESET)
        assert out_headers == ["Date", "Odometer (mi)", "Notes"]
        assert out_rows == [["2026-05-18", "310.686", "hello, world"]]

    def test_a_table_with_no_unit_columns_is_unchanged(self) -> None:
        headers = ["Date", "Engine Hours", "Notes", "Source"]
        rows: list[list[object]] = [["2026-04-03", "200.1", "Manual reading", "manual"]]
        out_headers, out_rows = apply_unit_set(headers, rows, IMPERIAL_PRESET)
        assert out_headers == headers
        assert out_rows == rows


class TestEmissionMeetsTheImporter:
    """The join between the two halves of phase 2b, asserted behaviourally.

    Task 2 shipped the reader before this task shipped the writer, so nothing
    structural forces them to agree. Every header this module can emit is
    driven back through the importer's own context builder here, and must bind
    to the same quantity and the same token.
    """

    # Hand-written: which importer spec consumes each emitted column.
    SPECS: dict[str, tuple[QuantitySpec, str]] = {
        "Odometer (km)": (ODOMETER_DISTANCE, "distance"),
        "Reading (km)": (READING_DISTANCE, "distance"),
        "Mileage Limit (km)": (MILEAGE_LIMIT_DISTANCE, "distance"),
        "Liters": (FUEL_VOLUME, "volume"),
        "Price Per Liter": (FUEL_PRICE, "price_per_volume"),
        "Price Per Unit": (DEF_PRICE, "price_per_volume"),
        "Outside Temp (C)": (FUEL_TEMPERATURE, "temperature"),
        "OBC L/100km": (FUEL_CONSUMPTION, "consumption"),
        "OBC Avg Speed (km/h)": (FUEL_SPEED, "speed"),
        "Propane Volume (L)": (FUEL_PROPANE_VOLUME, "propane_volume"),
        "Tank Size (kg)": (FUEL_TANK_SIZE, "mass"),
        "Tread Depth (mm)": (TIRE_TREAD_DEPTH, "tread_depth"),
        "Min Tread (mm)": (TIRE_MIN_TREAD, "min_tread"),
        "Pressure (kpa)": (TIRE_PRESSURE, "pressure"),
        # A fill-up's fuels (#344): each group's volume and price is its own quantity.
        "Fuel 1 Volume (L)": (FUEL_LINE_VOLUME_SPECS[0], "fuel_1_volume"),
        "Fuel 2 Volume (L)": (FUEL_LINE_VOLUME_SPECS[1], "fuel_2_volume"),
        "Fuel 3 Volume (L)": (FUEL_LINE_VOLUME_SPECS[2], "fuel_3_volume"),
        "Fuel 1 Price Per Unit (L)": (FUEL_LINE_PRICE_SPECS[0], "fuel_1_price_per_volume"),
        "Fuel 2 Price Per Unit (L)": (FUEL_LINE_PRICE_SPECS[1], "fuel_2_price_per_volume"),
        "Fuel 3 Price Per Unit (L)": (FUEL_LINE_PRICE_SPECS[2], "fuel_3_price_per_volume"),
    }

    def test_every_emitted_column_is_declared_here(self) -> None:
        assert set(self.SPECS) == set(EMITTED_COLUMNS)

    @pytest.mark.parametrize("canonical", sorted(SPECS))
    def test_every_emitted_header_parses_back_to_its_own_token(self, canonical: str) -> None:
        column = EMITTED_COLUMNS[canonical]
        spec, quantity = self.SPECS[canonical]
        for token in column.decimals:
            header = header_for(column, token)
            context = build_csv_unit_context(
                ["Date", header],
                [{"Date": "2026-05-18", "unit_system": "custom", "units_version": "6"}],
                (spec,),
            )
            assert context.column(quantity) == header, (canonical, token)
            assert context.token(quantity) == token, (canonical, token)

    def test_a_v6_price_cell_round_trips_through_the_importers_own_converter(self) -> None:
        """Emission multiplies by the litres in a gallon; the importer divides
        by the same factor. A sign error on either side shows up here."""
        column = EMITTED_COLUMNS["Price Per Liter"]
        emitted = cell_for(column, "gal_uk", Decimal("1.5000"))
        assert emitted == "6.8191"
        context = build_csv_unit_context(
            ["Date", "Price Per Unit (gal_uk)"],
            [{"Date": "2026-05-18", "unit_system": "custom", "units_version": "6"}],
            (FUEL_PRICE,),
        )
        back = context.to_canonical("price_per_volume", Decimal(emitted))
        assert back is not None
        assert back.quantize(Decimal("0.0001")) == Decimal("1.5000")

    @pytest.mark.parametrize(
        ("n", "header", "quantity"),
        [
            (1, "Fuel 1 Price Per Unit (gal_uk)", "fuel_1_price_per_volume"),
            (2, "Fuel 2 Price Per Unit (gal_uk)", "fuel_2_price_per_volume"),
            (3, "Fuel 3 Price Per Unit (gal_uk)", "fuel_3_price_per_volume"),
        ],
    )
    def test_a_fuel_line_price_cell_round_trips_through_the_importers_own_converter(
        self, n: int, header: str, quantity: str
    ) -> None:
        """The same denominator rule on both sides for a line's price as for the fill-up's."""
        emitted = cell_for(
            EMITTED_COLUMNS[f"Fuel {n} Price Per Unit (L)"], "gal_uk", Decimal("1.5")
        )
        assert emitted == "6.8191"
        context = build_csv_unit_context(
            ["Date", header],
            [{"Date": "2026-05-18", "unit_system": "custom", "units_version": "10"}],
            FUEL_LINE_PRICE_SPECS,
        )
        back = context.to_canonical(quantity, Decimal(emitted))
        assert back is not None
        assert back.quantize(Decimal("0.0001")) == Decimal("1.5000")

    def test_a_uk_gallon_price_survives_a_litre_export_and_reimport(self) -> None:
        """6.000/gal UK is stored as 1.3198/L. At 3 places the litre cell went
        out as 1.320, came back 1.320, and the UI showed 6.001."""
        stored = Decimal("1.3198")
        emitted = cell_for(EMITTED_COLUMNS["Price Per Liter"], "L", stored)
        context = build_csv_unit_context(
            ["Date", "Price Per Unit (L)"],
            [{"Date": "2026-05-18", "unit_system": "custom", "units_version": "6"}],
            (FUEL_PRICE,),
        )
        back = context.to_canonical("price_per_volume", Decimal(emitted))
        assert back is not None
        # What the reimported row stores, at the column's 4 places.
        assert back.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) == stored

    def test_a_thirsty_km_l_cell_round_trips_at_the_columns_four_places(self) -> None:
        """km_l at five places only carried 0.0001 L/100km down to 3.16 km/L
        (31.6 L/100km), so an RV or a loaded truck came back 1E-4 off. At six it
        holds to 1 km/L."""
        column = EMITTED_COLUMNS["OBC L/100km"]
        context = build_csv_unit_context(
            ["Date", header_for(column, "km_l")],
            [{"Date": "2026-05-18", "unit_system": "custom", "units_version": "6"}],
            (FUEL_CONSUMPTION,),
        )
        drifted: list[Decimal] = []
        # 31.7 to 99.9 L/100km in odd steps, so no shared digit pattern hides a miss.
        for step in range(317000, 999000, 997):
            stored = Decimal(step).scaleb(-4)
            back = context.to_canonical("consumption", Decimal(cell_for(column, "km_l", stored)))
            assert back is not None
            if back.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) != stored:
                drifted.append(stored)
        assert drifted == []


class TestFuelLineColumnsBindOnTheirOwn:
    """Each Fuel group's volume and price binds as its own quantity (#344, R16).

    A file binds one column per quantity, so a line volume sharing the fill-up's
    Volume quantity would be refused as a second volume column.
    """

    _ROW = {"Date": "2026-05-18", "unit_system": "custom", "units_version": "10"}

    def test_a_line_volume_binds_beside_the_fill_ups_own_in_its_own_unit(self) -> None:
        context = build_csv_unit_context(
            ["Date", "Volume (L)", "Fuel 1 Volume (gal_us)"],
            [self._ROW],
            (FUEL_VOLUME, *FUEL_LINE_VOLUME_SPECS),
        )
        assert (context.column("volume"), context.token("volume")) == ("Volume (L)", "L")
        assert (context.column("fuel_1_volume"), context.token("fuel_1_volume")) == (
            "Fuel 1 Volume (gal_us)",
            "gal_us",
        )
        assert context.column("fuel_2_volume") is None

    @pytest.mark.parametrize(
        ("header", "detail"),
        [
            ("Fuel 1 Volume", "Fuel 1 Volume needs a unit, like Fuel 1 Volume (L)."),
            (
                "Fuel 3 Price Per Unit",
                "Fuel 3 Price Per Unit needs a unit, like Fuel 3 Price Per Unit (L).",
            ),
        ],
    )
    def test_a_line_column_with_no_unit_is_refused(self, header: str, detail: str) -> None:
        """A bare header can't say litres or gallons, and lines are new: nothing to guess from."""
        with pytest.raises(HTTPException) as caught:
            build_csv_unit_context(
                ["Date", header], [self._ROW], (*FUEL_LINE_VOLUME_SPECS, *FUEL_LINE_PRICE_SPECS)
            )
        assert caught.value.status_code == 400
        assert caught.value.detail == detail

    def test_every_quantity_has_its_canonical_and_imperial_token(self) -> None:
        """The reader's three tables cover the same quantities, so no bound column can miss one."""
        assert set(_CANONICAL_TOKEN) == set(QUANTITY_TOKENS) == set(_IMPERIAL_TOKEN)
        for quantity in (*FUEL_LINE_VOLUMES, *FUEL_LINE_PRICES):
            assert QUANTITY_TOKENS[quantity] == {"L", "gal_us", "gal_uk"}, quantity
            assert _CANONICAL_TOKEN[quantity] == "L", quantity
            assert _IMPERIAL_TOKEN[quantity] == ("gal_us", "gal_uk"), quantity
