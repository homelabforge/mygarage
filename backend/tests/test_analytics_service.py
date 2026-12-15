"""Unit tests for analytics service functions."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from app.models import DEFRecord, FinancingRecord, FuelRecord, ServiceLineItem, ServiceVisit
from app.services import analytics_service


def _make_fuel_record(**kwargs) -> FuelRecord:
    """Create a mock FuelRecord-like object with sensible defaults.

    Metric-canonical: ``odometer_km`` and ``liters``. The kwargs aliases
    ``mileage``/``gallons``/``propane_gallons``/``tank_size_lb`` are accepted
    (and quietly converted via mile→km / gal→L / lb→kg) so older test
    fixtures continue to work after the rename.
    """
    # Aliases: convert imperial-named kwargs to metric attributes
    if "mileage" in kwargs:
        miles = kwargs.pop("mileage")
        kwargs["odometer_km"] = (
            None if miles is None else Decimal(str(round(float(miles) * 1.609344, 2)))
        )
    if "gallons" in kwargs:
        gallons = kwargs.pop("gallons")
        kwargs["liters"] = (
            None if gallons is None else Decimal(str(round(float(gallons) * 3.785411784, 2)))
        )
    if "propane_gallons" in kwargs:
        pg = kwargs.pop("propane_gallons")
        kwargs["propane_liters"] = (
            None if pg is None else Decimal(str(round(float(pg) * 3.785411784, 2)))
        )
    if "tank_size_lb" in kwargs:
        lb = kwargs.pop("tank_size_lb")
        # 30 lb tank ≈ 13.61 kg; we want the int-bucketed key to work,
        # so round to whole kg here.
        kwargs["tank_size_kg"] = None if lb is None else Decimal(str(round(float(lb) * 0.45359237)))

    defaults = {
        "id": 1,
        "vin": "1HGCM82633A004352",
        "date": date(2024, 1, 15),
        "odometer_km": Decimal("80467.20"),  # 50000 mi
        "engine_hours": None,
        "liters": Decimal("47.32"),  # 12.5 gal
        "propane_liters": None,
        "tank_size_kg": None,
        "tank_quantity": None,
        "kwh": None,
        "soc_start_pct": None,
        "soc_end_pct": None,
        "charge_level": None,
        "charge_location": None,
        "battery_soh_pct": None,
        "filled_at": None,
        "cost": Decimal("45.00"),
        "price_per_unit": None,
        "fuel_type_used": "gasoline",
        "is_full_tank": True,
        "missed_fillup": False,
        "is_hauling": False,
        "notes": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)  # pyright: ignore[reportReturnType]  # duck-typed fake


@pytest.mark.unit
@pytest.mark.analytics
class TestAnalyticsService:
    """Test analytics service utility functions."""

    def test_calculate_trend_direction_increasing(self):
        """Test trend calculation for increasing values."""
        series = pd.Series([100, 120, 140, 160, 180])
        trend = analytics_service.calculate_trend_direction(series)
        assert trend == "increasing"

    def test_calculate_trend_direction_decreasing(self):
        """Test trend calculation for decreasing values."""
        series = pd.Series([180, 160, 140, 120, 100])
        trend = analytics_service.calculate_trend_direction(series)
        assert trend == "decreasing"

    def test_calculate_trend_direction_stable(self):
        """Test trend calculation for stable values."""
        series = pd.Series([100, 102, 98, 101, 99])
        trend = analytics_service.calculate_trend_direction(series)
        assert trend == "stable"

    def test_calculate_trend_direction_empty_series(self):
        """Test trend calculation with empty series."""
        series = pd.Series([])
        trend = analytics_service.calculate_trend_direction(series)
        assert trend == "stable"

    def test_calculate_rolling_averages(self):
        """Test rolling average calculations."""
        df = pd.DataFrame(
            {
                "year": [2024] * 12 + [2025],
                "month": list(range(1, 13)) + [1],
                "total_cost": [
                    100,
                    200,
                    300,
                    400,
                    500,
                    600,
                    700,
                    800,
                    900,
                    1000,
                    1100,
                    1200,
                    1300,
                ],
            }
        )

        rolling_avgs = analytics_service.calculate_rolling_averages(df)

        assert "rolling_3m" in rolling_avgs
        assert "rolling_6m" in rolling_avgs
        assert "rolling_12m" in rolling_avgs

        # 3-month rolling average of last 3 values: (1100 + 1200 + 1300) / 3 = 1200
        assert rolling_avgs["rolling_3m"] == Decimal("1200.00")

        # 6-month rolling average
        expected_6m = sum([800, 900, 1000, 1100, 1200, 1300]) / 6
        assert rolling_avgs["rolling_6m"] == Decimal(str(round(expected_6m, 2)))

    def test_calculate_rolling_averages_insufficient_data(self):
        """Test rolling averages with insufficient data."""
        df = pd.DataFrame({"year": [2024, 2024], "month": [1, 2], "total_cost": [100, 200]})

        rolling_avgs = analytics_service.calculate_rolling_averages(df)

        assert rolling_avgs["rolling_3m"] is None
        assert rolling_avgs["rolling_6m"] is None
        assert rolling_avgs["rolling_12m"] is None

    def test_detect_anomalies_z_score(self):
        """Test anomaly detection using Z-score method."""
        values = pd.Series([100, 110, 105, 108, 102, 500, 107, 103])

        anomaly_indices = analytics_service.detect_anomalies(values, std_threshold=2.0)

        assert 5 in anomaly_indices
        assert len(anomaly_indices) == 1

    def test_detect_anomalies_no_anomalies(self):
        """Test anomaly detection with no anomalies."""
        values = pd.Series([100, 105, 102, 108, 103, 107, 104])

        anomaly_indices = analytics_service.detect_anomalies(values, std_threshold=2.0)

        assert len(anomaly_indices) == 0

    def test_detect_anomalies_insufficient_data(self):
        """Test anomaly detection with insufficient data."""
        values = pd.Series([100, 200])

        anomaly_indices = analytics_service.detect_anomalies(values, std_threshold=2.0)

        assert len(anomaly_indices) == 0

    def test_calculate_monthly_aggregation(self):
        """Test monthly cost aggregation."""
        dates = pd.date_range(start="2024-01-01", end="2024-03-31", freq="D")
        df = pd.DataFrame(
            {
                "date": dates,
                "type": ["service"] * 31 + ["fuel"] * 29 + ["service"] * 31,
                "cost": [100.0] * len(dates),
            }
        )

        monthly_df = analytics_service.calculate_monthly_aggregation(df)

        assert len(monthly_df) == 3

        assert "year" in monthly_df.columns
        assert "month" in monthly_df.columns
        assert "month_name" in monthly_df.columns
        assert "service_cost" in monthly_df.columns
        assert "fuel_cost" in monthly_df.columns
        assert "total_cost" in monthly_df.columns
        assert "service_count" in monthly_df.columns
        assert "fuel_count" in monthly_df.columns

        jan_row = monthly_df[monthly_df["month"] == 1].iloc[0]
        assert jan_row["service_count"] == 31
        assert jan_row["fuel_count"] == 0


@pytest.mark.unit
@pytest.mark.analytics
class TestCalculateFuelEconomy:
    """Test fuel economy calculation."""

    def test_basic_mpg_calculation(self):
        """Test MPG calculation with valid fill-up sequence."""
        records = [
            _make_fuel_record(
                date=date(2024, 1, 1), mileage=10000, gallons=Decimal("15.0"), cost=Decimal("50.00")
            ),
            _make_fuel_record(
                date=date(2024, 1, 15),
                mileage=10300,
                gallons=Decimal("12.0"),
                cost=Decimal("40.00"),
            ),
            _make_fuel_record(
                date=date(2024, 2, 1), mileage=10600, gallons=Decimal("12.5"), cost=Decimal("42.00")
            ),
        ]

        df, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        # First record is baseline (no diff), so 2 data points
        assert len(df) == 2
        assert "average_l_per_100km" in stats
        assert "best_l_per_100km" in stats
        assert "worst_l_per_100km" in stats
        assert "recent_l_per_100km" in stats
        assert "trend" in stats

        # L/100km: lower is better, so best <= worst
        assert stats["average_l_per_100km"] > Decimal("0")
        assert stats["best_l_per_100km"] <= stats["worst_l_per_100km"]

    def test_insufficient_records(self):
        """Test that fewer than 2 records returns empty."""
        records = [
            _make_fuel_record(date=date(2024, 1, 1), mileage=10000, gallons=Decimal("15.0")),
        ]

        df, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        assert df.empty
        assert stats == {}

    def test_empty_records(self):
        """Test with no records."""
        df, stats = analytics_service.calculate_fuel_economy_with_pandas([])

        assert df.empty
        assert stats == {}

    def test_filters_unrealistic_mpg(self):
        """Test that unrealistic MPG values (>100 or <5) are filtered."""
        records = [
            _make_fuel_record(
                date=date(2024, 1, 1), mileage=10000, gallons=Decimal("15.0"), cost=Decimal("50.00")
            ),
            # Tiny distance = unrealistically low MPG (2/15 = 0.13 MPG)
            _make_fuel_record(
                date=date(2024, 1, 15),
                mileage=10002,
                gallons=Decimal("15.0"),
                cost=Decimal("50.00"),
            ),
            # Normal trip
            _make_fuel_record(
                date=date(2024, 2, 1), mileage=10302, gallons=Decimal("12.0"), cost=Decimal("40.00")
            ),
        ]

        df, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        # Only the normal trip (482.80 km / 45.42 L ≈ 9.41 L/100km) should remain
        assert len(df) == 1
        assert stats["average_l_per_100km"] == Decimal("9.4076")

    def test_orders_by_odometer_not_date(self):
        """Records are sequenced by odometer (the canonical economy model), so a
        chronologically out-of-order odometer is re-sequenced into forward
        intervals rather than producing a negative-distance artifact."""
        records = [
            _make_fuel_record(
                date=date(2024, 1, 1), mileage=10000, gallons=Decimal("12.0"), cost=Decimal("40.00")
            ),
            # Entered earlier by date but with a lower odometer.
            _make_fuel_record(
                date=date(2024, 1, 15), mileage=9500, gallons=Decimal("12.0"), cost=Decimal("40.00")
            ),
            _make_fuel_record(
                date=date(2024, 2, 1), mileage=9800, gallons=Decimal("12.0"), cost=Decimal("40.00")
            ),
        ]

        df, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        # Odometer order 9500 -> 9800 -> 10000 yields two forward intervals
        # (300 mi and 200 mi), both realistic, so two points — no negative diff.
        assert len(df) == 2
        assert stats["best_l_per_100km"] <= stats["worst_l_per_100km"]

    def test_records_missing_mileage_or_gallons(self):
        """Test that records without mileage or gallons are excluded."""
        records = [
            _make_fuel_record(
                date=date(2024, 1, 1), mileage=10000, gallons=Decimal("12.0"), cost=Decimal("40.00")
            ),
            _make_fuel_record(
                date=date(2024, 1, 15), mileage=None, gallons=Decimal("12.0"), cost=Decimal("40.00")
            ),
            _make_fuel_record(
                date=date(2024, 2, 1), mileage=10600, gallons=None, cost=Decimal("40.00")
            ),
        ]

        # Only 1 valid record after filtering → less than 2 data points → empty
        df, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        assert df.empty
        assert stats == {}

    def test_partial_fillups_fold_into_next_full_tank(self):
        """#113 coherence: a partial fill-up between two full tanks gets no point
        of its own; its volume folds into the next full tank's figure — the same
        model as the fuel list, average, garage card, and widget."""
        records = [
            _make_fuel_record(
                date=date(2026, 2, 11),
                odometer_km=Decimal("139530"),
                liters=Decimal("23.52"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 2, 23),
                odometer_km=Decimal("140105"),
                liters=Decimal("24.79"),
                is_full_tank=False,
            ),
            _make_fuel_record(
                date=date(2026, 3, 10),
                odometer_km=Decimal("140354"),
                liters=Decimal("52.95"),
                is_full_tank=True,
            ),
        ]

        df, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        # One point (the second full tank); the partial is not plotted.
        assert len(df) == 1
        # (24.79 + 52.95) / (140354 - 139530) * 100 = 77.74 / 824 * 100 = 9.4345,
        # not the 52.95-only 6.43 the old per-fill-up path produced.
        assert stats["average_l_per_100km"] == Decimal("9.4345")
        assert stats["recent_l_per_100km"] == Decimal("9.4345")

    def test_the_average_is_total_fuel_over_total_distance(self):
        """A 100 km tank at 10 L/100km and a 400 km tank at 5 L/100km burned
        30 L over 500 km: 6.00, not the 7.50 a mean of the two figures gives.
        Best, worst and recent stay per tank."""
        records = [
            _make_fuel_record(
                date=date(2026, 1, 1), odometer_km=Decimal("10000"), liters=Decimal("40")
            ),
            _make_fuel_record(
                date=date(2026, 1, 5), odometer_km=Decimal("10100"), liters=Decimal("10")
            ),
            _make_fuel_record(
                date=date(2026, 1, 20), odometer_km=Decimal("10500"), liters=Decimal("20")
            ),
        ]

        _, stats = analytics_service.calculate_fuel_economy_with_pandas(records)

        assert stats["average_l_per_100km"] == Decimal("6.00")
        assert stats["best_l_per_100km"] == Decimal("5.00")
        assert stats["worst_l_per_100km"] == Decimal("10.00")
        assert stats["recent_l_per_100km"] == Decimal("5.00")


@pytest.mark.unit
@pytest.mark.analytics
class TestCalculateHoursEconomyWithPandas:
    """Hours mirror of TestCalculateFuelEconomy — wraps
    compute_full_tank_hours_economy in the same (df, stats) shape as
    calculate_fuel_economy_with_pandas, one row per full-tank endpoint.
    """

    def test_basic_hours_economy_calculation(self):
        """Two full-tank intervals -> two points, in engine_hours/date order."""
        records = [
            _make_fuel_record(
                date=date(2026, 1, 1),
                engine_hours=Decimal("100.0"),
                liters=Decimal("20.000"),
                cost=Decimal("30.00"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 1, 10),
                engine_hours=Decimal("120.0"),
                liters=Decimal("15.000"),
                cost=Decimal("25.00"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 1, 20),
                engine_hours=Decimal("140.0"),
                liters=Decimal("10.000"),
                cost=Decimal("20.00"),
                is_full_tank=True,
            ),
        ]

        df, stats = analytics_service.calculate_hours_economy_with_pandas(records)

        assert len(df) == 2
        # record2: Δ=20h, l=15/20=0.75, cost=25/20=1.25
        # record3: Δ=20h, l=10/20=0.50, cost=20/20=1.00
        assert list(df["l_per_hr"]) == [Decimal("0.75"), Decimal("0.50")]
        assert list(df["cost_per_hr"]) == [Decimal("1.25"), Decimal("1.00")]
        assert list(df["engine_hours"]) == [Decimal("120.0"), Decimal("140.0")]

        assert stats["best_l_per_hr"] == Decimal("0.50")
        assert stats["worst_l_per_hr"] == Decimal("0.75")
        assert stats["recent_l_per_hr"] == Decimal("0.50")
        assert stats["recent_cost_per_hr"] == Decimal("1.00")

    def test_values_stay_decimal_not_float(self):
        """Constraint: no float round-trip for hours figures (unlike the
        distance path, which downgrades to float for its realistic-range
        filter)."""
        records = [
            _make_fuel_record(
                date=date(2026, 1, 1),
                engine_hours=Decimal("100.0"),
                liters=Decimal("20.000"),
                cost=Decimal("30.00"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 1, 10),
                engine_hours=Decimal("110.0"),
                liters=Decimal("10.000"),
                cost=Decimal("15.00"),
                is_full_tank=True,
            ),
        ]

        df, stats = analytics_service.calculate_hours_economy_with_pandas(records)

        assert isinstance(df.iloc[0]["l_per_hr"], Decimal)
        assert isinstance(df.iloc[0]["cost_per_hr"], Decimal)
        assert isinstance(stats["best_l_per_hr"], Decimal)

    def test_zero_liters_endpoint_keeps_point_with_null_l_per_hr(self):
        """Distance-trend convention: a genuinely no-figure endpoint (partial,
        missed, no-hours, non-increasing meter) is omitted from the series
        entirely by compute_full_tank_hours_economy. A zero-liters endpoint is
        different: cost_per_hr is still real data, so the point is KEPT with
        l_per_hr nulled rather than dropped — and it must not contaminate
        best/worst/recent_l_per_hr/trend, mirroring how
        calculate_average_hours_economy excludes it from the average."""
        records = [
            _make_fuel_record(
                date=date(2026, 1, 1),
                engine_hours=Decimal("100.0"),
                liters=Decimal("20.000"),
                cost=Decimal("30.00"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 1, 10),
                engine_hours=Decimal("120.0"),
                liters=Decimal("0.000"),
                cost=Decimal("15.00"),
                is_full_tank=True,
            ),
        ]

        df, stats = analytics_service.calculate_hours_economy_with_pandas(records)

        assert len(df) == 1, "the zero-liters endpoint is still a point (cost_per_hr is real)"
        row = df.iloc[0]
        assert row["l_per_hr"] is None
        assert row["cost_per_hr"] == Decimal("0.75")  # 15 / 20

        assert stats["best_l_per_hr"] is None
        assert stats["worst_l_per_hr"] is None
        assert stats["recent_l_per_hr"] is None
        assert stats["recent_cost_per_hr"] == Decimal("0.75")
        assert stats["trend"] == "stable"

    def test_records_without_engine_hours_excluded(self):
        """A fill with no engine_hours is off the hours axis and does not
        fold into the surrounding interval (mirrors
        test_records_missing_mileage_or_gallons)."""
        records = [
            _make_fuel_record(
                date=date(2026, 1, 1),
                engine_hours=Decimal("100.0"),
                liters=Decimal("20.000"),
                cost=Decimal("30.00"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 1, 5),
                engine_hours=None,
                liters=Decimal("5.000"),
                cost=Decimal("8.00"),
                is_full_tank=False,
            ),
            _make_fuel_record(
                date=date(2026, 1, 10),
                engine_hours=Decimal("120.0"),
                liters=Decimal("15.000"),
                cost=Decimal("25.00"),
                is_full_tank=True,
            ),
        ]

        df, stats = analytics_service.calculate_hours_economy_with_pandas(records)

        assert len(df) == 1
        row = df.iloc[0]
        assert row["l_per_hr"] == Decimal("0.75")  # 15 / 20, the hours-less partial excluded
        assert row["cost_per_hr"] == Decimal("1.25")  # 25 / 20

    def test_insufficient_records_returns_empty(self):
        records = [
            _make_fuel_record(engine_hours=Decimal("100.0"), liters=Decimal("20.0")),
        ]

        df, stats = analytics_service.calculate_hours_economy_with_pandas(records)

        assert df.empty
        assert stats == {}

    def test_empty_records_returns_empty(self):
        df, stats = analytics_service.calculate_hours_economy_with_pandas([])

        assert df.empty
        assert stats == {}

    def test_no_realistic_range_filter_unlike_distance(self):
        """Unlike L/100km, a very high or very low L/hr is not filtered —
        there is no universal realistic band across engine sizes."""
        records = [
            _make_fuel_record(
                date=date(2026, 1, 1),
                engine_hours=Decimal("100.0"),
                liters=Decimal("500.000"),
                cost=Decimal("700.00"),
                is_full_tank=True,
            ),
            _make_fuel_record(
                date=date(2026, 1, 2),
                engine_hours=Decimal("101.0"),
                liters=Decimal("400.000"),
                cost=Decimal("560.00"),
                is_full_tank=True,
            ),
        ]

        df, stats = analytics_service.calculate_hours_economy_with_pandas(records)

        # Δ=1h, l_per_hr=400.00 — an implausible MPG-equivalent, kept anyway.
        assert len(df) == 1
        assert df.iloc[0]["l_per_hr"] == Decimal("400.00")


@pytest.mark.unit
@pytest.mark.analytics
class TestCalculateSeasonalPatterns:
    """Test seasonal analysis grouping."""

    def test_all_four_seasons(self):
        """Test data spanning all four seasons."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(
                    [
                        "2024-01-15",  # Winter
                        "2024-04-15",  # Spring
                        "2024-07-15",  # Summer
                        "2024-10-15",  # Fall
                    ]
                ),
                "cost": [100.0, 200.0, 300.0, 400.0],
                "type": ["service"] * 4,
            }
        )

        result = analytics_service.calculate_seasonal_patterns(df)

        assert len(result) == 4
        seasons = result["season"].tolist()
        assert "Winter" in seasons
        assert "Spring" in seasons
        assert "Summer" in seasons
        assert "Fall" in seasons

        winter = result[result["season"] == "Winter"].iloc[0]
        assert winter["total_cost"] == 100.0
        assert winter["count"] == 1

        summer = result[result["season"] == "Summer"].iloc[0]
        assert summer["total_cost"] == 300.0

    def test_empty_dataframe(self):
        """Test that empty data returns all seasons with zeros."""
        df = pd.DataFrame(columns=["date", "cost", "type"])

        result = analytics_service.calculate_seasonal_patterns(df)

        assert len(result) == 4
        assert all(result["total_cost"] == 0.0)
        assert all(result["count"] == 0)

    def test_partial_year_still_has_all_seasons(self):
        """Test that data covering only some months still returns all 4 seasons."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-06-01", "2024-07-01", "2024-08-01"]),
                "cost": [100.0, 200.0, 300.0],
                "type": ["service"] * 3,
            }
        )

        result = analytics_service.calculate_seasonal_patterns(df)

        assert len(result) == 4

        summer = result[result["season"] == "Summer"].iloc[0]
        assert summer["total_cost"] == 600.0
        assert summer["count"] == 3

        # Other seasons should be zero
        winter = result[result["season"] == "Winter"].iloc[0]
        assert winter["total_cost"] == 0.0
        assert winter["count"] == 0

    def test_december_is_winter(self):
        """Test that December is classified as Winter."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-12-25"]),
                "cost": [500.0],
                "type": ["service"],
            }
        )

        result = analytics_service.calculate_seasonal_patterns(df)

        winter = result[result["season"] == "Winter"].iloc[0]
        assert winter["total_cost"] == 500.0


@pytest.mark.unit
@pytest.mark.analytics
class TestCalculateVendorAnalysis:
    """Test vendor analysis calculations."""

    def test_multiple_vendors(self):
        """Test vendor breakdown with multiple vendors."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]),
                "cost": [100.0, 200.0, 150.0, 300.0],
                "type": ["service", "service", "service", "service"],
                "vendor": ["Shop A", "Shop B", "Shop A", "Shop B"],
                "service_type": ["Oil Change", "Brake Pad", "Tire Rotation", "Alignment"],
            }
        )

        result = analytics_service.calculate_vendor_analysis(df)

        assert len(result) == 2
        # Sorted by total_spent descending
        assert result.iloc[0]["vendor"] == "Shop B"  # 200 + 300 = 500
        assert result.iloc[0]["total_spent"] == 500.0
        assert result.iloc[0]["service_count"] == 2

        assert result.iloc[1]["vendor"] == "Shop A"  # 100 + 150 = 250
        assert result.iloc[1]["total_spent"] == 250.0

    def test_excludes_fuel_records(self):
        """Test that fuel records are excluded from vendor analysis."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-01-01", "2024-02-01"]),
                "cost": [100.0, 50.0],
                "type": ["service", "fuel"],
                "vendor": ["Shop A", "Fuel Station"],
                "service_type": ["Oil Change", "Fuel"],
            }
        )

        result = analytics_service.calculate_vendor_analysis(df)

        assert len(result) == 1
        assert result.iloc[0]["vendor"] == "Shop A"

    def test_empty_dataframe(self):
        """Test empty data returns empty result."""
        df = pd.DataFrame(columns=["date", "cost", "type", "vendor", "service_type"])

        result = analytics_service.calculate_vendor_analysis(df)

        assert result.empty

    def test_single_vendor(self):
        """Test with a single vendor."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-01-01", "2024-06-01"]),
                "cost": [100.0, 200.0],
                "type": ["service", "service"],
                "vendor": ["Only Shop", "Only Shop"],
                "service_type": ["Oil Change", "Brake Pad"],
            }
        )

        result = analytics_service.calculate_vendor_analysis(df)

        assert len(result) == 1
        assert result.iloc[0]["total_spent"] == 300.0
        assert result.iloc[0]["service_count"] == 2
        assert "service_types" in result.columns


@pytest.mark.unit
@pytest.mark.analytics
class TestCompareTimePeriods:
    """Test time period comparison."""

    def test_basic_comparison(self):
        """Test comparing two time periods with known costs."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(
                    [
                        "2024-01-15",
                        "2024-02-15",
                        "2024-07-15",
                        "2024-08-15",
                    ]
                ),
                "cost": [100.0, 200.0, 300.0, 400.0],
                "type": ["service", "service", "service", "service"],
            }
        )

        result = analytics_service.compare_time_periods(
            df,
            period1_start=date(2024, 1, 1),
            period1_end=date(2024, 3, 31),
            period2_start=date(2024, 7, 1),
            period2_end=date(2024, 9, 30),
        )

        assert result["period1_cost"] == Decimal("300.00")  # 100 + 200
        assert result["period2_cost"] == Decimal("700.00")  # 300 + 400
        assert result["period1_count"] == 2
        assert result["period2_count"] == 2
        # Change: (700-300)/300 * 100 = 133.33%
        assert result["cost_change_pct"] > Decimal("0")

    def test_empty_dataframe(self):
        """Test comparison with empty data."""
        df = pd.DataFrame(columns=["date", "cost", "type"])

        result = analytics_service.compare_time_periods(
            df,
            period1_start=date(2024, 1, 1),
            period1_end=date(2024, 6, 30),
            period2_start=date(2024, 7, 1),
            period2_end=date(2024, 12, 31),
        )

        assert result["period1_cost"] == Decimal("0.00")
        assert result["period2_cost"] == Decimal("0.00")
        assert result["period1_count"] == 0
        assert result["period2_count"] == 0

    def test_no_data_in_period2(self):
        """Test when period 2 has no records."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-01-15"]),
                "cost": [100.0],
                "type": ["service"],
            }
        )

        result = analytics_service.compare_time_periods(
            df,
            period1_start=date(2024, 1, 1),
            period1_end=date(2024, 6, 30),
            period2_start=date(2024, 7, 1),
            period2_end=date(2024, 12, 31),
        )

        assert result["period1_cost"] == Decimal("100.00")
        assert result["period2_cost"] == Decimal("0.00")
        # -100% change
        assert result["cost_change_pct"] == Decimal("-100.0")

    def test_service_count_breakdown(self):
        """Test that service counts are broken out separately."""
        df = pd.DataFrame(
            {
                "date": pd.to_datetime(["2024-01-15", "2024-01-20", "2024-07-15"]),
                "cost": [100.0, 50.0, 200.0],
                "type": ["service", "fuel", "service"],
            }
        )

        result = analytics_service.compare_time_periods(
            df,
            period1_start=date(2024, 1, 1),
            period1_end=date(2024, 6, 30),
            period2_start=date(2024, 7, 1),
            period2_end=date(2024, 12, 31),
        )

        assert result["period1_service_count"] == 1  # 1 service, 1 fuel
        assert result["period2_service_count"] == 1


@pytest.mark.unit
@pytest.mark.analytics
class TestCalculatePropaneCosts:
    """Test propane cost calculation for fifth wheels."""

    def test_basic_propane_tracking(self):
        """Test propane cost aggregation with valid records."""
        records = [
            _make_fuel_record(
                id=1,
                date=date(2024, 1, 15),
                gallons=None,
                propane_gallons=Decimal("7.5"),
                tank_size_lb=Decimal("30"),
                tank_quantity=2,
                cost=Decimal("22.50"),
                price_per_unit=Decimal("3.00"),
            ),
            _make_fuel_record(
                id=2,
                date=date(2024, 2, 15),
                gallons=None,
                propane_gallons=Decimal("8.0"),
                tank_size_lb=Decimal("30"),
                tank_quantity=2,
                cost=Decimal("24.00"),
                price_per_unit=Decimal("3.00"),
            ),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["total_spent"] == Decimal("46.50")
        # 7.5 gal → 28.39 L; 8.0 gal → 30.28 L; total ≈ 58.67 L
        assert result["total_liters"] == Decimal("58.67")
        assert result["record_count"] == 2
        assert result["avg_price_per_liter"] is not None
        assert len(result["monthly_trend"]) == 2
        # 30 lb → 14 kg (rounded)
        assert "14" in result["tank_breakdown"]

    def test_no_propane_records(self):
        """Test with no propane records (only gasoline)."""
        records = [
            _make_fuel_record(gallons=Decimal("12.0"), propane_gallons=None),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["total_spent"] == Decimal("0.00")
        assert result["record_count"] == 0
        assert result["monthly_trend"] == []

    def test_empty_records(self):
        """Test with empty list."""
        result = analytics_service.calculate_propane_costs([])

        assert result["total_spent"] == Decimal("0.00")
        assert result["total_liters"] == Decimal("0.00")
        assert result["record_count"] == 0

    def test_tank_breakdown_multiple_sizes(self):
        """Test tank breakdown with different tank sizes."""
        records = [
            _make_fuel_record(
                id=1,
                date=date(2024, 1, 10),
                gallons=None,
                propane_gallons=Decimal("7.0"),
                tank_size_lb=Decimal("30"),
                cost=Decimal("21.00"),
                price_per_unit=Decimal("3.00"),
            ),
            _make_fuel_record(
                id=2,
                date=date(2024, 2, 10),
                gallons=None,
                propane_gallons=Decimal("10.0"),
                tank_size_lb=Decimal("40"),
                cost=Decimal("30.00"),
                price_per_unit=Decimal("3.00"),
            ),
        ]

        result = analytics_service.calculate_propane_costs(records)

        # 30 lb → 14 kg, 40 lb → 18 kg (rounded)
        assert "14" in result["tank_breakdown"]
        assert "18" in result["tank_breakdown"]
        # 7.0 gal → 26.50 L, 10.0 gal → 37.85 L
        assert result["tank_breakdown"]["14"]["total_liters"] == 26.5
        assert result["tank_breakdown"]["18"]["total_liters"] == 37.85

    def test_refill_frequency(self):
        """Test refill frequency calculation with multiple fills of same tank."""
        records = [
            _make_fuel_record(
                id=1,
                date=date(2024, 1, 1),
                gallons=None,
                propane_gallons=Decimal("7.0"),
                tank_size_lb=Decimal("30"),
                cost=Decimal("21.00"),
                price_per_unit=Decimal("3.00"),
            ),
            _make_fuel_record(
                id=2,
                date=date(2024, 1, 15),
                gallons=None,
                propane_gallons=Decimal("7.0"),
                tank_size_lb=Decimal("30"),
                cost=Decimal("21.00"),
                price_per_unit=Decimal("3.00"),
            ),
            _make_fuel_record(
                id=3,
                date=date(2024, 2, 14),
                gallons=None,
                propane_gallons=Decimal("7.0"),
                tank_size_lb=Decimal("30"),
                cost=Decimal("21.00"),
                price_per_unit=Decimal("3.00"),
            ),
        ]

        result = analytics_service.calculate_propane_costs(records)

        # 30 lb → 14 kg
        assert "14" in result["refill_frequency"]
        freq = result["refill_frequency"]["14"]
        assert freq["avg_days_between"] > 0
        assert freq["min_days"] == 14  # Jan 1 → Jan 15
        assert freq["max_days"] == 30  # Jan 15 → Feb 14

    @staticmethod
    def _bottle(id: int, on: date, cost: Decimal | None) -> FuelRecord:
        return _make_fuel_record(
            id=id,
            date=on,
            liters=None,
            propane_liters=Decimal("20.00"),
            tank_size_kg=Decimal("9"),
            cost=cost,
        )

    def test_a_free_refill_still_counts_its_propane(self):
        """A $0 bottle refill (a swap promo, say) still put propane in the tank (R1)."""
        records = [
            self._bottle(1, date(2024, 1, 10), Decimal("30.00")),
            self._bottle(2, date(2024, 2, 10), Decimal("0.00")),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["total_spent"] == Decimal("30.00")
        assert result["total_liters"] == Decimal("40.00")
        assert result["avg_price_per_liter"] == Decimal("0.75")
        assert [(m["year"], m["month"]) for m in result["monthly_trend"]] == [
            (2024, 1),
            (2024, 2),
        ]
        assert result["tank_breakdown"]["9"]["refill_count"] == 2
        assert result["refill_frequency"]["9"]["min_days"] == 31
        assert len(result["tank_timeline"]) == 2

    def test_free_refills_average_zero_not_unknown(self):
        """Every refill free: the price per litre is 0.00, not missing."""
        records = [
            self._bottle(1, date(2024, 1, 10), Decimal("0.00")),
            self._bottle(2, date(2024, 2, 10), Decimal("0.00")),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["total_liters"] == Decimal("40.00")
        assert result["avg_price_per_liter"] == Decimal("0.00")

    def test_a_refill_with_no_cost_still_stays_out(self):
        """Guard: a missing cost isn't a price, so its litres don't land either."""
        records = [
            self._bottle(1, date(2024, 1, 10), Decimal("30.00")),
            self._bottle(2, date(2024, 2, 10), None),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["total_liters"] == Decimal("20.00")
        assert len(result["monthly_trend"]) == 1
        assert result["tank_breakdown"]["9"]["refill_count"] == 1

    def test_record_count_leaves_out_a_refill_with_no_cost(self):
        """record_count is the refills the totals came from: a $0 one counts, an uncosted one doesn't (R1)."""
        records = [
            self._bottle(1, date(2024, 1, 10), Decimal("30.00")),
            self._bottle(2, date(2024, 2, 10), Decimal("0.00")),
            self._bottle(3, date(2024, 3, 10), None),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["record_count"] == 2
        assert result["record_count"] == len(result["tank_timeline"])

    def test_record_count_is_zero_when_no_refill_has_a_cost(self):
        """Guard: refills with no cost at all leave nothing to count, same as the empty case."""
        records = [
            self._bottle(1, date(2024, 1, 10), None),
            self._bottle(2, date(2024, 2, 10), None),
        ]

        result = analytics_service.calculate_propane_costs(records)

        assert result["record_count"] == 0
        assert result["total_liters"] == Decimal("0.00")
        assert result["tank_timeline"] == []


def _make_line_item(**kwargs) -> ServiceLineItem:
    """Create a mock ServiceLineItem-like object with sensible defaults."""
    defaults = {
        "id": 1,
        "visit_id": 1,
        "description": "Oil Change",
        "cost": Decimal("50.00"),
        "notes": None,
        "is_inspection": False,
        "inspection_result": None,
        "inspection_severity": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)  # pyright: ignore[reportReturnType]  # duck-typed fake


def _make_service_visit(**kwargs) -> ServiceVisit:
    """Create a mock ServiceVisit-like object with computed calculated_total_cost."""
    if "mileage" in kwargs:
        miles = kwargs.pop("mileage")
        kwargs["odometer_km"] = (
            None if miles is None else Decimal(str(round(float(miles) * 1.609344, 2)))
        )
    defaults = {
        "id": 1,
        "vin": "1HGCM82633A004352",
        "date": date(2024, 1, 15),
        "odometer_km": Decimal("80467.20"),
        "total_cost": None,
        "tax_amount": None,
        "shop_supplies": None,
        "misc_fees": None,
        "notes": None,
        "service_category": "Maintenance",
        "line_items": [],
        "vendor": SimpleNamespace(name="AutoShop"),
    }
    defaults.update(kwargs)
    visit = SimpleNamespace(**defaults)

    # Compute calculated_total_cost property as the real model does
    subtotal = sum((li.cost for li in visit.line_items if li.cost), Decimal(0))
    total = subtotal
    if visit.tax_amount:
        total += visit.tax_amount
    if visit.shop_supplies:
        total += visit.shop_supplies
    if visit.misc_fees:
        total += visit.misc_fees
    visit.calculated_total_cost = total

    return visit  # pyright: ignore[reportReturnType]  # duck-typed fake


def _make_def_record(**kwargs) -> DEFRecord:
    """Create a mock DEFRecord-like object."""
    if "mileage" in kwargs:
        miles = kwargs.pop("mileage")
        kwargs["odometer_km"] = (
            None if miles is None else Decimal(str(round(float(miles) * 1.609344, 2)))
        )
    if "gallons" in kwargs:
        gallons = kwargs.pop("gallons")
        kwargs["liters"] = (
            None if gallons is None else Decimal(str(round(float(gallons) * 3.785411784, 2)))
        )
    defaults = {
        "id": 1,
        "vin": "1HGCM82633A004352",
        "date": date(2024, 1, 15),
        "odometer_km": Decimal("80467.20"),
        "liters": Decimal("9.46"),  # 2.5 gal
        "cost": Decimal("18.75"),
        "price_per_unit": Decimal("7.50"),
        "fill_level": 0.85,
        "source": None,
        "brand": None,
        "notes": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)  # pyright: ignore[reportReturnType]  # duck-typed fake


def _make_financing_record(**kwargs) -> FinancingRecord:
    """Create a mock FinancingRecord-like object."""
    defaults = {
        "id": 1,
        "vin": "1HGCM82633A004352",
        "date": date(2024, 1, 1),
        "amount": Decimal("450.00"),
        "category": "lease_payment",
        "notes": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)  # pyright: ignore[reportReturnType]  # duck-typed fake


@pytest.mark.unit
@pytest.mark.analytics
class TestVisitsToDataframe:
    """Test visits_to_dataframe with ServiceVisit objects."""

    def test_one_row_per_visit(self):
        """Verify that a visit with 3 line items produces 1 DataFrame row."""
        items = [
            _make_line_item(id=1, description="Oil Change", cost=Decimal("30.00")),
            _make_line_item(id=2, description="Air Filter", cost=Decimal("15.00")),
            _make_line_item(id=3, description="Cabin Filter", cost=Decimal("20.00")),
        ]
        visit = _make_service_visit(id=1, line_items=items)

        df = analytics_service.visits_to_dataframe([visit], [])

        assert len(df) == 1
        assert df.iloc[0]["cost"] == 65.0  # 30 + 15 + 20
        assert df.iloc[0]["type"] == "service"

    def test_visit_cost_includes_tax_fees(self):
        """Verify tax, shop_supplies, and misc_fees are included in row cost."""
        items = [_make_line_item(cost=Decimal("100.00"))]
        visit = _make_service_visit(
            line_items=items,
            tax_amount=Decimal("8.00"),
            shop_supplies=Decimal("3.50"),
            misc_fees=Decimal("2.00"),
        )

        df = analytics_service.visits_to_dataframe([visit], [])

        assert len(df) == 1
        # 100 + 8 + 3.50 + 2 = 113.50
        assert df.iloc[0]["cost"] == 113.5

    def test_def_records_included(self):
        """Verify DEF records produce type='def' rows."""
        def_records = [
            _make_def_record(id=1, date=date(2024, 1, 10), cost=Decimal("18.75")),
            _make_def_record(id=2, date=date(2024, 2, 10), cost=Decimal("20.00")),
        ]

        df = analytics_service.visits_to_dataframe([], [], def_records=def_records)

        assert len(df) == 2
        assert all(df["type"] == "def")
        assert df["cost"].sum() == 38.75

    def test_mixed_visits_fuel_def(self):
        """Test DataFrame with visits, fuel, and DEF together."""
        items = [_make_line_item(cost=Decimal("50.00"))]
        visit = _make_service_visit(date=date(2024, 1, 15), line_items=items)

        fuel = [_make_fuel_record(date=date(2024, 1, 20), cost=Decimal("45.00"))]
        def_recs = [_make_def_record(date=date(2024, 1, 25), cost=Decimal("18.75"))]

        df = analytics_service.visits_to_dataframe([visit], fuel, def_records=def_recs)

        assert len(df) == 3
        assert set(df["type"]) == {"service", "fuel", "def"}
        # Verify sorted by date
        dates = df["date"].tolist()
        assert dates == sorted(dates)

    def test_empty_visits(self):
        """Test with no data at all."""
        df = analytics_service.visits_to_dataframe([], [])

        assert df.empty
        assert "date" in df.columns
        assert "type" in df.columns
        assert "cost" in df.columns

    def test_visit_without_line_items_skipped_if_zero_cost(self):
        """Visits with no line items and no fees should be skipped."""
        visit = _make_service_visit(line_items=[])

        df = analytics_service.visits_to_dataframe([visit], [])

        assert df.empty

    def test_visit_vendor_name(self):
        """Verify vendor name is correctly mapped."""
        items = [_make_line_item(cost=Decimal("50.00"))]
        visit = _make_service_visit(
            line_items=items,
            vendor=SimpleNamespace(name="Pep Boys"),
        )

        df = analytics_service.visits_to_dataframe([visit], [])

        assert df.iloc[0]["vendor"] == "Pep Boys"

    def test_visit_no_vendor(self):
        """Verify missing vendor defaults to 'Unknown'."""
        items = [_make_line_item(cost=Decimal("50.00"))]
        visit = _make_service_visit(line_items=items, vendor=None)

        df = analytics_service.visits_to_dataframe([visit], [])

        assert df.iloc[0]["vendor"] == "Unknown"


@pytest.mark.unit
@pytest.mark.analytics
class TestFinancingInDataframeAndMonthlyAggregation:
    """Financing records in the cost dataframe and monthly aggregation."""

    def test_financing_records_produce_financing_rows(self):
        records = [
            _make_financing_record(id=1, date=date(2024, 1, 5), amount=Decimal("450.00")),
            _make_financing_record(
                id=2,
                date=date(2024, 1, 1),
                amount=Decimal("1200.00"),
                category="upfront_fee",
            ),
        ]

        df = analytics_service.visits_to_dataframe([], [], financing_records=records)

        assert len(df) == 2
        assert all(df["type"] == "financing")
        assert df["cost"].sum() == 1650.0
        assert list(df["service_type"]) == ["upfront_fee", "lease_payment"]

    def test_financing_omitted_by_default(self):
        visit = _make_service_visit(line_items=[_make_line_item(cost=Decimal("50.00"))])

        df = analytics_service.visits_to_dataframe([visit], [])

        assert list(df["type"]) == ["service"]

    def test_monthly_aggregation_excludes_financing_from_total_cost(self):
        records = [
            _make_financing_record(id=1, date=date(2024, 1, 5), amount=Decimal("450.00")),
            _make_financing_record(id=2, date=date(2024, 3, 5), amount=Decimal("450.00")),
        ]
        fuel = [_make_fuel_record(date=date(2024, 1, 10), cost=Decimal("50.00"))]
        df = analytics_service.visits_to_dataframe([], fuel, financing_records=records)

        monthly = analytics_service.calculate_monthly_aggregation(df)

        assert list(monthly["month"].astype(int)) == [1, 3]
        jan = monthly[monthly["month"] == 1].iloc[0]
        mar = monthly[monthly["month"] == 3].iloc[0]
        assert jan["financing_cost"] == 450.0
        assert jan["financing_count"] == 1
        assert jan["fuel_cost"] == 50.0
        assert jan["total_cost"] == 50.0
        assert mar["financing_cost"] == 450.0
        assert mar["total_cost"] == 0.0

    def test_monthly_aggregation_financing_columns_when_empty(self):
        monthly = analytics_service.calculate_monthly_aggregation(
            analytics_service.visits_to_dataframe([], [])
        )

        assert "financing_cost" in monthly.columns
        assert "financing_count" in monthly.columns

    def test_rolling_average_and_trend_exclude_financing(self):
        records = [
            _make_financing_record(id=i, date=date(2024, i, 1), amount=Decimal(str(100 * i)))
            for i in range(1, 4)
        ]
        df = analytics_service.visits_to_dataframe([], [], financing_records=records)
        monthly = analytics_service.calculate_monthly_aggregation(df)

        rolling = analytics_service.calculate_rolling_averages(monthly)

        assert rolling["rolling_3m"] == Decimal("0.00")
        assert analytics_service.calculate_trend_direction(monthly["total_cost"]) == "stable"
        assert list(monthly["financing_cost"]) == [100.0, 200.0, 300.0]


@pytest.mark.unit
@pytest.mark.analytics
class TestZeroCostRecordsCount:
    """A recorded $0 counts in its month; a missing cost doesn't (R1)."""

    @staticmethod
    def _january(df: pd.DataFrame) -> pd.Series:
        monthly = analytics_service.calculate_monthly_aggregation(df)
        return monthly[(monthly["year"] == 2024) & (monthly["month"] == 1)].iloc[0]

    def test_a_free_fill_up_counts_in_fuel_count(self):
        fuel = [
            _make_fuel_record(id=1, date=date(2024, 1, 5), cost=Decimal("40.00")),
            _make_fuel_record(id=2, date=date(2024, 1, 20), cost=Decimal("0.00")),
        ]

        jan = self._january(analytics_service.visits_to_dataframe([], fuel))

        assert jan["fuel_count"] == 2
        assert jan["fuel_cost"] == 40.0

    def test_a_zero_cost_def_purchase_counts_in_def_count(self):
        fuel = [_make_fuel_record(date=date(2024, 1, 5), cost=Decimal("40.00"))]
        def_records = [_make_def_record(date=date(2024, 1, 12), cost=Decimal("0.00"))]

        jan = self._january(analytics_service.visits_to_dataframe([], fuel, def_records))

        assert jan["def_count"] == 1
        assert jan["def_cost"] == 0.0

    def test_a_zero_financing_record_counts_in_financing_count(self):
        fuel = [_make_fuel_record(date=date(2024, 1, 5), cost=Decimal("40.00"))]
        financing = [_make_financing_record(date=date(2024, 1, 1), amount=Decimal("0.00"))]

        jan = self._january(
            analytics_service.visits_to_dataframe([], fuel, financing_records=financing)
        )

        assert jan["financing_count"] == 1
        assert jan["financing_cost"] == 0.0

    def test_a_missing_cost_still_does_not_count(self):
        """Guard: None isn't a recorded price, so it stays out."""
        fuel = [
            _make_fuel_record(id=1, date=date(2024, 1, 5), cost=Decimal("40.00")),
            _make_fuel_record(id=2, date=date(2024, 1, 20), cost=None),
        ]
        def_records = [_make_def_record(date=date(2024, 1, 12), cost=None)]
        financing = [_make_financing_record(date=date(2024, 1, 1), amount=None)]

        jan = self._january(
            analytics_service.visits_to_dataframe(
                [], fuel, def_records, financing_records=financing
            )
        )

        assert jan["fuel_count"] == 1
        assert jan["def_count"] == 0
        assert jan["financing_count"] == 0
