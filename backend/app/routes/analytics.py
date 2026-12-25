"""Analytics and reporting routes."""

import calendar
import logging
from collections import defaultdict
from datetime import date as date_type
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

logger = logging.getLogger(__name__)

from app.config import settings
from app.constants.ethanol import band_for
from app.constants.fuel import is_flex_vehicle
from app.database import get_db
from app.models import (
    DEFRecord,
    FuelRecord,
    HoursRecord,
    OdometerRecord,
    ServiceVisit,
    SpotRentalBilling,
    Vehicle,
)
from app.models.financing import FinancingRecord
from app.models.insurance import InsurancePolicy, InsurancePolicyVehicle
from app.models.service_line_item import ServiceLineItem
from app.models.spot_rental import SpotRental
from app.models.tax import TaxRecord
from app.models.user import User
from app.schemas.analytics import (
    AnomalyAlert,
    CategoryChange,
    CostAnalysis,
    CostProjection,
    FuelBlendBand,
    FuelBlendSummary,
    FuelEconomyDataPoint,
    FuelEconomyTrend,
    FuelEfficiencyAlert,
    GarageAnalytics,
    GarageCostByCategory,
    GarageCostTotals,
    GarageMonthlyTrend,
    GarageVehicleCost,
    HoursAccumulatedDataPoint,
    HoursEconomyDataPoint,
    HoursEconomyTrend,
    MaintenancePrediction,
    MonthlyCostSummary,
    OwnershipStatistics,
    PeriodComparison,
    SeasonalAnalysis,
    SeasonalAnalyticsSummary,
    ServiceCategoryCost,
    ServiceHistoryItem,
    ServiceTypeCostBreakdown,
    TireAnalyticsSummary,
    VehicleAnalytics,
    VendorAnalysis,
    VendorAnalyticsSummary,
)
from app.schemas.vehicle import NON_MOTORIZED_VEHICLE_TYPES
from app.services import analytics_service
from app.services.analytics_service.tires import tire_readiness
from app.services.auth import get_vehicle_or_403, require_auth, visible_vehicles_filter
from app.services.def_service import DEFRecordService
from app.services.fuel_blend import BlendBand, blend_breakdown
from app.services.fuel_service import (
    L_PER_100KM_PLACES,
    _vehicle_fill_ups,
    calculate_average_hours_economy,
    economy_periods,
)
from app.services.hours_service import latest_engine_hours_and_date
from app.services.odometer_service import latest_odometer_km_and_date
from app.services.service_visit_service import service_visit_cost_load_options
from app.services.tire_service import TireService
from app.utils.date_order import DATE_ORDER_PATTERN, resolve_date_order
from app.utils.household_time import household_now, household_today
from app.utils.insurance_cost import accrued_cost, monthly_costs, paid_cost
from app.utils.insurance_shares import effective_shares
from app.utils.logging_utils import sanitize_for_log
from app.utils.render_context import render_context_for_request, with_vehicle
from app.utils.vehicle_key import download_tag, identifier_text

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

# Initialize rate limiter for export endpoints
limiter = Limiter(key_func=get_remote_address)


def _load_service_visits_query(vin: str):
    """Build a ServiceVisit query with line_items (+ supply usages) + vendor eager-loaded.

    Uses service_visit_cost_load_options: this route only ever reads
    calculated_total_cost (needs cost_snapshot), never a usage's Supply row,
    so the chain stops at supply_usages.
    """
    return (
        select(ServiceVisit)
        .options(*service_visit_cost_load_options())
        .where(ServiceVisit.vin == vin)
        .order_by(ServiceVisit.date)
    )


def _anomaly_amount(amount: Decimal, currency_code: str | None) -> str:
    """An amount for the anomaly message: bare, plus the reader's currency code.

    Records carry no currency, so there's no symbol to pick. Same shape as the
    toll CSV's amounts; with no reader (auth off) it's just the number.
    """
    return f"{amount:.2f} {currency_code}" if currency_code else f"{amount:.2f}"


def build_anomalies_from_monthly_df(
    monthly_df: Any, currency_code: str | None = None
) -> list[AnomalyAlert]:
    """Detect spending anomalies from a monthly aggregation DataFrame.

    `currency_code` is the reader's, for the message text only.
    """
    anomalies: list[AnomalyAlert] = []
    if monthly_df is None or getattr(monthly_df, "empty", True) or len(monthly_df) < 3:
        return anomalies

    monthly_costs = monthly_df["total_cost"]
    anomaly_indices = analytics_service.detect_anomalies(monthly_costs, std_threshold=2.0)
    if not anomaly_indices:
        return anomalies

    mean_cost = monthly_costs.mean()
    for idx in anomaly_indices:
        row = monthly_df.iloc[idx]
        amount = Decimal(str(row["total_cost"]))
        baseline = Decimal(str(mean_cost))
        deviation_percent = (
            ((amount - baseline) / baseline * 100) if baseline > 0 else Decimal("0.00")
        )
        severity = "critical" if abs(deviation_percent) >= 50 else "warning"
        direction = "above" if amount > baseline else "below"
        message = (
            f"Spending in {row['month_name']} {int(row['year'])} was "
            f"{_anomaly_amount(amount, currency_code)}, {abs(deviation_percent):.1f}% "
            f"{direction} your average of {_anomaly_amount(baseline, currency_code)}."
        )
        anomalies.append(
            AnomalyAlert(
                month=f"{int(row['year'])}-{int(row['month']):02d}",
                amount=amount,
                baseline=baseline,
                deviation_percent=deviation_percent,
                severity=severity,
                message=message,
            )
        )
    return anomalies


def _anomaly_month_start(month: str) -> date_type:
    """Parse AnomalyAlert.month ('YYYY-MM') to the first day of that month."""
    year_s, month_s = month.split("-", 1)
    return date_type(int(year_s), int(month_s), 1)


def filter_anomalies_to_window(
    anomalies: list[AnomalyAlert],
    anomaly_range: str,
    anomaly_start: date_type | None,
    anomaly_end: date_type | None,
) -> list[AnomalyAlert]:
    """Filter already-detected anomalies to the requested display window.

    Detection must run on full history first. Filtering the monthly DataFrame
    before z-score detection shrinks mean/std so short ranges (3m/6m/ytd)
    can never fire (#130 / PR #144 review).
    """
    if anomaly_range == "all":
        return list(anomalies)

    today = household_today()
    start: date_type | None = None
    end: date_type | None = today

    if anomaly_range == "3m":
        start = today - timedelta(days=90)
    elif anomaly_range == "6m":
        start = today - timedelta(days=180)
    elif anomaly_range == "12m":
        start = today - timedelta(days=365)
    elif anomaly_range == "ytd":
        start = date_type(today.year, 1, 1)
    elif anomaly_range == "custom":
        start = anomaly_start
        end = anomaly_end or today
    else:
        start = today - timedelta(days=365)

    end_exclusive: date_type | None = None
    if end is not None:
        # Include the full end month
        if end.month == 12:
            end_exclusive = date_type(end.year + 1, 1, 1)
        else:
            end_exclusive = date_type(end.year, end.month + 1, 1)

    filtered: list[AnomalyAlert] = []
    for alert in anomalies:
        period = _anomaly_month_start(alert.month)
        if start is not None and period < start:
            continue
        if end_exclusive is not None and period >= end_exclusive:
            continue
        filtered.append(alert)
    return filtered


def _cover_counts_until(vehicle: Vehicle, today: date_type) -> date_type:
    """Insurance counts up to today, or up to the sale once it has passed.

    A sold vehicle stops costing the household anything on the day it leaves,
    even if nobody ended its policy link. A sale entered ahead of time doesn't
    count days that haven't happened yet.
    """
    sold = vehicle.sold_date or vehicle.archive_sale_date
    return min(sold, today) if sold else today


async def _insurance_for_vin(
    db: AsyncSession, vin: str, as_of: date_type
) -> tuple[Decimal, Decimal]:
    """Insurance cost for one vehicle on two bases: (accrued, as paid), up to `as_of`.

    Accrued is the single-vehicle form of the loop in the garage analytics: same
    shares, same `accrued_cost`, same `effective_to` handling, same cutoff
    (`_cover_counts_until`), so the two agree.
    As paid counts each billing period in full once it has begun, the way an
    expense logged whole on the day it is paid reads in other trackers: a monthly
    policy counts the months that have begun, not the whole term, and a policy
    that has not started counts nothing. `effective_to` still ends a vehicle's
    cover early on both bases. `as_of` comes from `_cover_counts_until`.
    """
    policies = (
        (
            await db.execute(
                select(InsurancePolicy)
                .join(InsurancePolicyVehicle)
                .where(InsurancePolicyVehicle.vin == vin)
                .options(
                    selectinload(InsurancePolicy.vehicle_links).raiseload(
                        InsurancePolicyVehicle.coverages
                    )
                )
            )
        )
        .scalars()
        .unique()
        .all()
    )
    accrued = Decimal("0.00")
    as_paid = Decimal("0.00")
    for policy in policies:
        shares = effective_shares(
            policy.premium_amount, [(link.id, link.premium_share) for link in policy.vehicle_links]
        )
        for link in policy.vehicle_links:
            if link.vin != vin:
                continue
            share = shares.get(link.id)
            accrued += accrued_cost(
                share,
                policy.premium_frequency,
                policy.start_date,
                policy.end_date,
                as_of,
                link.effective_to,
            )
            as_paid += paid_cost(
                share,
                policy.premium_frequency,
                policy.start_date,
                policy.end_date,
                as_of,
                link.effective_to,
            )
    return accrued, as_paid


async def get_cost_analysis(
    db: AsyncSession, vin: str, *, currency_code: str | None
) -> CostAnalysis:
    """Calculate cost analysis for a vehicle.

    `currency_code` is the reader's (None with auth off), for the anomaly text.
    """

    # Get vehicle to check type for spot rental filtering
    vehicle_result = await db.execute(select(Vehicle).where(Vehicle.vin == vin))
    vehicle = vehicle_result.scalar_one_or_none()

    if not vehicle:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    # Determine if vehicle has spot rentals (only RVs, FifthWheels, TravelTrailers)
    has_spot_rentals = vehicle.vehicle_type in ["FifthWheel", "RV", "TravelTrailer"]

    # Get all service visits with line items + vendor
    visit_result = await db.execute(_load_service_visits_query(vin))
    service_visits = list(visit_result.scalars().all())

    # Get all fuel records with costs
    fuel_result = await db.execute(
        select(FuelRecord)
        .where(FuelRecord.vin == vin, FuelRecord.cost.isnot(None))
        .order_by(FuelRecord.date)
    )
    fuel_records = fuel_result.scalars().all()

    # Get all DEF records with costs
    def_result = await db.execute(
        select(DEFRecord)
        .where(DEFRecord.vin == vin, DEFRecord.cost.isnot(None))
        .order_by(DEFRecord.date)
    )
    def_records = list(def_result.scalars().all())

    # Get all financing records
    financing_result = await db.execute(
        select(FinancingRecord).where(FinancingRecord.vin == vin).order_by(FinancingRecord.date)
    )
    financing_records = list(financing_result.scalars().all())

    # Get spot rental billings via spot_rentals (only if vehicle type supports it)
    spot_rental_billings = []
    if has_spot_rentals:
        spot_rental_result = await db.execute(
            select(SpotRentalBilling)
            .join(SpotRental)
            .where(SpotRental.vin == vin, SpotRentalBilling.total.isnot(None))
            .order_by(SpotRentalBilling.billing_date)
        )
        spot_rental_billings = spot_rental_result.scalars().all()

    # Calculate totals — use visit-level calculated_total_cost for financial accuracy
    total_service_cost = sum(
        (v.calculated_total_cost for v in service_visits if v.calculated_total_cost is not None),
        Decimal("0.00"),
    )
    total_fuel_cost = sum((r.cost for r in fuel_records if r.cost is not None), Decimal("0.00"))
    total_def_cost = sum((r.cost for r in def_records if r.cost is not None), Decimal("0.00"))
    total_spot_rental_cost = sum(
        (r.total for r in spot_rental_billings if r.total is not None), Decimal("0.00")
    )
    total_financing_cost = sum(
        (r.amount for r in financing_records if r.amount is not None), Decimal("0.00")
    )
    total_cost = total_service_cost + total_fuel_cost + total_def_cost + total_spot_rental_cost

    # A mixed visit splits by its lines. Zero categories stay off the list, a
    # negative one from an old import stays on it.
    service_category_breakdown = [
        ServiceCategoryCost(category=category, amount=amount)
        for category, amount in analytics_service.category_totals(service_visits).items()
        if amount != 0
    ]

    # Use pandas for monthly aggregation (one row per visit)
    df = analytics_service.visits_to_dataframe(
        service_visits,
        fuel_records,
        def_records,
        spot_rental_billings,
        financing_records,
    )
    monthly_df = analytics_service.calculate_monthly_aggregation(df)

    # Convert monthly DataFrame to Pydantic models
    monthly_breakdown = []
    for _, row in monthly_df.iterrows():
        monthly_breakdown.append(
            MonthlyCostSummary(
                year=int(row["year"]),
                month=int(row["month"]),
                month_name=row["month_name"],
                total_service_cost=Decimal(str(row["service_cost"])),
                total_fuel_cost=Decimal(str(row["fuel_cost"])),
                total_def_cost=Decimal(str(row.get("def_cost", 0))),
                total_spot_rental_cost=Decimal(str(row["spot_rental_cost"])),
                total_financing_cost=Decimal(str(row["financing_cost"])),
                total_cost=Decimal(str(row["total_cost"])),
                service_count=int(row["service_count"]),
                fuel_count=int(row["fuel_count"]),
                def_count=int(row.get("def_count", 0)),
                spot_rental_count=int(row["spot_rental_count"]),
                financing_count=int(row["financing_count"]),
            )
        )

    # Months with no running-cost activity (financing-only) don't count toward
    # months tracked, averages, rolling averages, trend or anomalies — they
    # would otherwise dilute those figures. They still appear in
    # monthly_breakdown for the chart.
    running_cost_df = monthly_df[
        (
            monthly_df["service_count"]
            + monthly_df["fuel_count"]
            + monthly_df["def_count"]
            + monthly_df["spot_rental_count"]
        )
        > 0
    ]

    # Calculate average monthly cost
    months_tracked = len(running_cost_df)
    average_monthly_cost = total_cost / months_tracked if months_tracked > 0 else Decimal("0.00")

    # Calculate rolling averages and trend
    rolling_avgs = analytics_service.calculate_rolling_averages(running_cost_df)
    trend_direction = (
        analytics_service.calculate_trend_direction(running_cost_df["total_cost"])
        if not running_cost_df.empty
        else "stable"
    )

    # Group service costs by type — iterate line items directly (not DataFrame)
    service_type_data: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "total": Decimal("0.00"),
            "count": 0,
            "last_date": None,
        }
    )

    # A $0 line (warranty, freebie) still counts and still moves the last date.
    for visit in service_visits:
        for item in visit.line_items:
            if item.description and item.cost is not None:
                service_type_data[item.description]["total"] += item.cost
                service_type_data[item.description]["count"] += 1
                if (
                    not service_type_data[item.description]["last_date"]
                    or visit.date > service_type_data[item.description]["last_date"]
                ):
                    service_type_data[item.description]["last_date"] = visit.date

    service_type_breakdown = []
    for service_type, data in sorted(
        service_type_data.items(), key=lambda x: x[1]["total"], reverse=True
    ):
        service_type_breakdown.append(
            ServiceTypeCostBreakdown(
                service_type=service_type,
                total_cost=data["total"],
                count=data["count"],
                average_cost=data["total"] / data["count"]
                if data["count"] > 0
                else Decimal("0.00"),
                last_service_date=data["last_date"],
            )
        )

    # Calculate cost per km
    all_odometers: list[Decimal] = []

    # Get odometer readings
    odometer_result = await db.execute(
        select(OdometerRecord.odometer_km)
        .where(OdometerRecord.vin == vin)
        .order_by(OdometerRecord.date)
    )
    all_odometers.extend([r for r in odometer_result.scalars().all()])

    # Get odometer_km from fuel records
    for record in fuel_records:
        if record.odometer_km:
            all_odometers.append(record.odometer_km)

    # Get odometer_km from service visits
    for visit in service_visits:
        if visit.odometer_km:
            all_odometers.append(visit.odometer_km)

    km_driven: Decimal | None = None
    cost_per_km = None
    if len(all_odometers) >= 2:
        span = max(all_odometers) - min(all_odometers)
        if span > 0:
            km_driven = span
            cost_per_km = total_cost / Decimal(str(span))

    # Detect cost anomalies against the full monthly history. Display
    # windows are applied in get_vehicle_analytics via filter_anomalies_to_window.
    anomalies = build_anomalies_from_monthly_df(running_cost_df, currency_code)

    return CostAnalysis(
        total_service_cost=total_service_cost,
        total_fuel_cost=total_fuel_cost,
        total_def_cost=total_def_cost,
        total_financing_cost=total_financing_cost,
        total_cost=total_cost,
        average_monthly_cost=average_monthly_cost,
        service_count=len(service_visits),
        fuel_count=len(fuel_records),
        def_count=len(def_records),
        months_tracked=months_tracked,
        km_driven=km_driven,
        cost_per_km=cost_per_km,
        rolling_avg_3m=rolling_avgs.get("rolling_3m"),
        rolling_avg_6m=rolling_avgs.get("rolling_6m"),
        rolling_avg_12m=rolling_avgs.get("rolling_12m"),
        trend_direction=trend_direction,
        monthly_breakdown=monthly_breakdown,
        service_type_breakdown=service_type_breakdown,
        service_category_breakdown=service_category_breakdown,
        anomalies=anomalies,
    )


def build_cost_projection(cost_analysis: CostAnalysis) -> CostProjection:
    """Create simple projections based on recent averages."""
    avg = cost_analysis.average_monthly_cost or Decimal("0.00")
    six_month_projection = (avg * Decimal(6)).quantize(Decimal("0.01"))
    twelve_month_projection = (avg * Decimal(12)).quantize(Decimal("0.01"))

    return CostProjection(
        monthly_average=avg,
        six_month_projection=six_month_projection,
        twelve_month_projection=twelve_month_projection,
        assumptions="Projection assumes spending remains at recent averages.",
    )


async def get_fuel_economy_trend(db: AsyncSession, vin: str) -> FuelEconomyTrend:
    """Calculate fuel economy trends using pandas."""

    # Get all fuel records
    result = await db.execute(
        select(FuelRecord).where(FuelRecord.vin == vin).order_by(FuelRecord.date)
    )
    fuel_records = list(result.scalars().all())

    if not fuel_records:
        return FuelEconomyTrend()

    # Use pandas for fuel economy calculation (metric L/100km)
    fuel_df, stats = analytics_service.calculate_fuel_economy_with_pandas(fuel_records)

    if fuel_df.empty or not stats:
        return FuelEconomyTrend()

    # Convert DataFrame to data points
    data_points = []
    for _, row in fuel_df.iterrows():
        data_points.append(
            FuelEconomyDataPoint(
                date=row["date"].date(),
                l_per_100km=Decimal(str(round(row["l_per_100km"], L_PER_100KM_PLACES))),
                odometer_km=Decimal(str(round(row["odometer_km"], 2))),
                liters=Decimal(str(round(row["liters"], 3))),
                cost=Decimal(str(round(row["cost"], 2))),
            )
        )

    return FuelEconomyTrend(
        average_l_per_100km=stats.get("average_l_per_100km"),
        best_l_per_100km=stats.get("best_l_per_100km"),
        worst_l_per_100km=stats.get("worst_l_per_100km"),
        recent_l_per_100km=stats.get("recent_l_per_100km"),
        trend=stats.get("trend", "stable"),
        data_points=data_points,
    )


async def get_hours_economy_trend(db: AsyncSession, vin: str) -> HoursEconomyTrend:
    """Calculate engine-hours fuel economy trend (L/hr + cost/hr) using pandas.

    The hours mirror of :func:`get_fuel_economy_trend`. Every figure here,
    the averages included, comes from the same tanks the chart plots, towing
    tanks too. The distance trend also averages what it plots, but it drops
    implausible tanks first; hours has no plausibility filter, so it plots and
    averages every scored tank. The vehicle card and dashboard averages leave
    hauling out. Null/empty for a pure-distance vehicle (no ``engine_hours``
    fill-ups).
    """
    # Same tanks as the points, hauling included, unlike the card's average.
    average_l_per_hr, average_cost_per_hr = await calculate_average_hours_economy(
        db, vin, exclude_hauling=False
    )

    # Get all fuel records
    result = await db.execute(
        select(FuelRecord).where(FuelRecord.vin == vin).order_by(FuelRecord.date)
    )
    fuel_records = list(result.scalars().all())

    if not fuel_records:
        return HoursEconomyTrend(
            average_l_per_hr=average_l_per_hr,
            average_cost_per_hr=average_cost_per_hr,
        )

    # Use pandas for hours economy calculation (canonical L/hr + cost/hr)
    hours_df, stats = analytics_service.calculate_hours_economy_with_pandas(fuel_records)

    if hours_df.empty or not stats:
        return HoursEconomyTrend(
            average_l_per_hr=average_l_per_hr,
            average_cost_per_hr=average_cost_per_hr,
        )

    # Convert DataFrame to data points. Values are already Decimal (see
    # calculate_hours_economy_with_pandas) — no float round-trip needed.
    data_points = []
    for _, row in hours_df.iterrows():
        data_points.append(
            HoursEconomyDataPoint(
                date=row["date"].date(),
                engine_hours=row["engine_hours"],
                l_per_hr=row["l_per_hr"],
                cost_per_hr=row["cost_per_hr"],
                liters=row["liters"],
                cost=row["cost"],
            )
        )

    return HoursEconomyTrend(
        average_l_per_hr=average_l_per_hr,
        average_cost_per_hr=average_cost_per_hr,
        best_l_per_hr=stats.get("best_l_per_hr"),
        worst_l_per_hr=stats.get("worst_l_per_hr"),
        recent_l_per_hr=stats.get("recent_l_per_hr"),
        recent_cost_per_hr=stats.get("recent_cost_per_hr"),
        trend=stats.get("trend", "stable"),
        data_points=data_points,
    )


async def get_hours_accumulated_series(
    db: AsyncSession, vin: str
) -> list[HoursAccumulatedDataPoint]:
    """(date, engine_hours) points from ``hours_records``, ordered by date.

    The hours analog of an odometer-over-time series — no such point series
    is currently exposed for distance in Analytics, so this is new rather
    than a literal mirror (see :class:`HoursAccumulatedDataPoint`). Every
    ``hours_records`` row for the vehicle (manual + fuel-synced +
    service-synced) is included; ties on date break to insertion order
    (``id``) for determinism across SQLite and PostgreSQL. Naturally
    empty for a pure-distance vehicle.
    """
    result = await db.execute(
        select(HoursRecord.date, HoursRecord.engine_hours, HoursRecord.source)
        .where(HoursRecord.vin == vin)
        .order_by(HoursRecord.date, HoursRecord.id)
    )
    return [
        HoursAccumulatedDataPoint(
            date=row.date, engine_hours=row.engine_hours, source=row.source or "manual"
        )
        for row in result.all()
    ]


def build_fuel_alerts(fuel_economy: FuelEconomyTrend) -> list[FuelEfficiencyAlert]:
    """Generate alert messages based on fuel economy trends.

    Metric semantics: lower L/100km = better. Recent value *higher* than the
    baseline means consumption is up (efficiency dropping).
    """
    alerts: list[FuelEfficiencyAlert] = []

    avg = fuel_economy.average_l_per_100km
    recent = fuel_economy.recent_l_per_100km

    if avg and recent and Decimal(str(avg)) > 0:
        avg_dec = Decimal(str(avg))
        recent_dec = Decimal(str(recent))
        # Positive rise_percent ⇒ consumption increased ⇒ efficiency dropped.
        rise_percent = (recent_dec - avg_dec) / avg_dec

        severity = None
        if rise_percent >= Decimal("0.20"):
            severity = "critical"
        elif rise_percent >= Decimal("0.10"):
            severity = "warning"

        if severity:
            percent_value = int(rise_percent * 100)
            alerts.append(
                FuelEfficiencyAlert(
                    code="economy_dropping",
                    percent=percent_value,
                    title="Fuel economy dropping",
                    severity=severity,
                    message=(
                        f"Recent consumption ({recent_dec:.1f} L/100km) is {percent_value}% "
                        f"higher than your baseline ({avg_dec:.1f} L/100km)."
                    ),
                    recent_l_per_100km=recent_dec,
                    baseline_l_per_100km=avg_dec,
                )
            )

    if fuel_economy.trend == "declining" and not alerts:
        alerts.append(
            FuelEfficiencyAlert(
                code="trend_declining",
                title="Efficiency trend declining",
                severity="info",
                message=(
                    "Recent fill-ups show rising L/100km consumption. Consider checking "
                    "tire pressure or air filters."
                ),
                recent_l_per_100km=fuel_economy.recent_l_per_100km,
                baseline_l_per_100km=fuel_economy.average_l_per_100km,
            )
        )

    if not fuel_economy.data_points or len(fuel_economy.data_points) < 3:
        alerts.append(
            FuelEfficiencyAlert(
                code="insufficient_data",
                title="Insufficient fuel data",
                severity="info",
                message=(
                    "Log at least three full-tank fuel entries to unlock detailed "
                    "fuel-economy insights."
                ),
                recent_l_per_100km=None,
                baseline_l_per_100km=None,
            )
        )

    return alerts


async def get_service_history_timeline(db: AsyncSession, vin: str) -> list[ServiceHistoryItem]:
    """Get service history with timeline context from ServiceVisit line items."""

    result = await db.execute(
        select(ServiceVisit)
        .options(selectinload(ServiceVisit.line_items))
        .options(selectinload(ServiceVisit.vendor))
        .where(ServiceVisit.vin == vin)
        .order_by(ServiceVisit.date.desc())
    )
    visits = list(result.scalars().all())

    # Flatten to (visit, line_item) pairs sorted by date desc
    items: list[tuple[ServiceVisit, ServiceLineItem]] = []
    for visit in visits:
        for li in visit.line_items:
            items.append((visit, li))

    timeline = []
    for i, (visit, item) in enumerate(items):
        days_since_last = None
        km_since_last: Decimal | None = None

        # Find previous item with matching description
        for prev_visit, prev_item in items[i + 1 :]:
            if prev_item.description == item.description:
                if visit.date and prev_visit.date:
                    days_since_last = (visit.date - prev_visit.date).days
                if visit.odometer_km and prev_visit.odometer_km:
                    km_since_last = visit.odometer_km - prev_visit.odometer_km
                break

        timeline.append(
            ServiceHistoryItem(
                date=visit.date,
                service_type=item.description,
                description=visit.notes,
                odometer_km=visit.odometer_km,
                cost=item.cost,
                vendor_name=visit.vendor.name if visit.vendor else None,
                days_since_last=days_since_last,
                km_since_last=km_since_last,
            )
        )

    return timeline


async def get_maintenance_predictions(
    db: AsyncSession, vin: str, current_odometer_km: Decimal | None = None
) -> list[MaintenancePrediction]:
    """Predict upcoming maintenance based on service visit line items."""

    # Get service visits with line items
    result = await db.execute(
        select(ServiceVisit)
        .options(selectinload(ServiceVisit.line_items))
        .where(ServiceVisit.vin == vin)
        .order_by(ServiceVisit.date)
    )
    visits = list(result.scalars().all())

    # Get current odometer_km if not provided
    if not current_odometer_km:
        odometer_result = await db.execute(
            select(OdometerRecord.odometer_km)
            .where(OdometerRecord.vin == vin)
            .order_by(
                OdometerRecord.date.desc(),
                OdometerRecord.odometer_km.desc(),
                OdometerRecord.id.desc(),
            )
            .limit(1)
        )
        current_odometer_km = odometer_result.scalar_one_or_none()

    # Flatten visits → line items as (date, odometer_km, description)
    flat_items: list[tuple[date_type, Decimal | None, str]] = []
    for visit in visits:
        for li in visit.line_items:
            if li.description:
                flat_items.append((visit.date, visit.odometer_km, li.description))

    # Group by description and calculate intervals
    service_intervals: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # Sort flat_items by date for interval calculation
    flat_items.sort(key=lambda x: x[0])

    for i in range(len(flat_items) - 1):
        curr_date, curr_km_val, curr_desc = flat_items[i + 1]
        prev_date, prev_km_val, prev_desc = flat_items[i]

        if curr_desc == prev_desc:
            interval_data: dict[str, Any] = {}

            if curr_date and prev_date:
                interval_data["days"] = (curr_date - prev_date).days
                interval_data["date"] = curr_date

            if curr_km_val and prev_km_val:
                interval_data["km"] = curr_km_val - prev_km_val
                interval_data["odometer_km"] = curr_km_val

            if interval_data:
                service_intervals[curr_desc].append(interval_data)

    # Generate predictions
    predictions = []
    today = household_today()

    for service_type, intervals in service_intervals.items():
        if not intervals:
            continue

        # Calculate average intervals
        day_intervals = [i["days"] for i in intervals if "days" in i]
        km_intervals = [i["km"] for i in intervals if "km" in i]

        if not day_intervals and not km_intervals:
            continue

        avg_days = int(sum(day_intervals) / len(day_intervals)) if day_intervals else None
        avg_km: Decimal | None = (
            sum(km_intervals, Decimal("0")) / Decimal(len(km_intervals)) if km_intervals else None
        )

        # Find most recent service of this type
        most_recent_date = None
        most_recent_km: Decimal | None = None
        for item_date, item_km, item_desc in reversed(flat_items):
            if item_desc == service_type:
                most_recent_date = item_date
                most_recent_km = item_km
                break

        if not most_recent_date:
            continue

        # Predict next service
        predicted_date = None
        days_until_due = None
        if avg_days:
            predicted_date = most_recent_date + timedelta(days=avg_days)
            days_until_due = (predicted_date - today).days

        predicted_odometer_km: Decimal | None = None
        km_until_due: Decimal | None = None
        if avg_km and most_recent_km and current_odometer_km:
            predicted_odometer_km = most_recent_km + avg_km
            km_until_due = predicted_odometer_km - current_odometer_km

        # Determine confidence based on consistency of intervals
        confidence = "low"
        if len(intervals) >= 3:
            if day_intervals and avg_days:
                variance = sum((x - avg_days) ** 2 for x in day_intervals) / len(day_intervals)
                std_dev = variance**0.5
                if std_dev < avg_days * 0.2:
                    confidence = "high"
                elif std_dev < avg_days * 0.4:
                    confidence = "medium"

        predictions.append(
            MaintenancePrediction(
                service_type=service_type,
                predicted_date=predicted_date,
                predicted_odometer_km=predicted_odometer_km,
                days_until_due=days_until_due,
                km_until_due=km_until_due,
                average_interval_days=avg_days,
                average_interval_km=avg_km,
                confidence=confidence,
                has_schedule_item=False,
                schedule_item_next_date=None,
                schedule_item_next_odometer_km=None,
            )
        )

    # Sort by urgency (sooner first)
    predictions.sort(key=lambda p: p.days_until_due if p.days_until_due is not None else 999999)

    return predictions


def _ratio(numerator: Decimal | None, denominator: Decimal | int | None) -> Decimal | None:
    """numerator / denominator, or None when either is missing or the divisor is 0."""
    if numerator is None or not denominator:
        return None
    return Decimal(numerator) / Decimal(denominator)


async def build_vehicle_statistics(
    db: AsyncSession,
    vehicle: Vehicle,
    cost_analysis: CostAnalysis,
    fuel_economy: FuelEconomyTrend,
) -> tuple[OwnershipStatistics, OwnershipStatistics]:
    """Ownership statistics in the shape of an at-a-glance summary screen.

    Distance is ``cost_analysis.km_driven``, the cost card's own odometer span, so
    every per-distance figure here agrees with the card. Running costs come
    straight from ``cost_analysis`` (financing is left out, as it is there);
    insurance and every tax record (registration, inspection, property tax,
    tolls) are added on top, and purchase minus sale price for ownership.

    Fuel-up figures (count, volume, prices, per fill-up) cover purchases of fuel
    by volume, not charging or propane; totals stay on the card's all-energy fuel
    cost. A fill-up with no cost still counts; prices skip it.

    Returns the block twice: insurance accrued over the days in force, and
    insurance counted in full for each term that has started. Everything else
    is identical, so the client only chooses which one to show.
    """
    vin = vehicle.vin
    today = household_today()

    # Fuel-ups that are a purchase of fuel by volume (not charging or propane).
    fuel_result = await db.execute(
        select(FuelRecord.date, FuelRecord.liters, FuelRecord.cost)
        .where(
            FuelRecord.vin == vin,
            FuelRecord.liters.isnot(None),
            FuelRecord.liters > 0,
            FuelRecord.kwh.is_(None),
            FuelRecord.propane_liters.is_(None),
        )
        .order_by(FuelRecord.date, FuelRecord.id)
    )
    fills = list(fuel_result.all())
    priced = [f for f in fills if f.cost is not None]

    km_driven = cost_analysis.km_driven

    # A vehicle archived as sold carries its sale on the archive fields.
    sold = vehicle.sold_price if vehicle.sold_price is not None else vehicle.archive_sale_price

    # Ownership period: purchase (else the earliest record) to sale or today.
    start = vehicle.purchase_date
    if start is None:
        firsts = (
            await db.execute(
                select(
                    select(func.min(FuelRecord.date))
                    .where(FuelRecord.vin == vin)
                    .scalar_subquery(),
                    select(func.min(ServiceVisit.date))
                    .where(ServiceVisit.vin == vin)
                    .scalar_subquery(),
                    select(func.min(OdometerRecord.date))
                    .where(OdometerRecord.vin == vin)
                    .scalar_subquery(),
                )
            )
        ).one()
        start = min((d for d in firsts if d is not None), default=None)
    end = _cover_counts_until(vehicle, today)
    days_owned = (end - start).days if start and (end - start).days > 0 else None

    # Money. Running costs come from the cost card's own figures; insurance
    # (same helper as the garage page, stopped at the sale) and taxes are added
    # here so the existing cost card is left untouched.
    accrued_insurance, paid_insurance = await _insurance_for_vin(db, vin, end)
    tax_result = await db.execute(
        select(TaxRecord.amount).where(TaxRecord.vin == vin, TaxRecord.amount.isnot(None))
    )
    tax_cost = sum(tax_result.scalars().all(), Decimal("0.00"))
    fuel_total = cost_analysis.total_fuel_cost
    purchase = vehicle.purchase_price

    # Per-fill-up prices (net cost over litres), in litres so the client converts.
    prices = [f.cost / f.liters for f in priced]
    fill_count = len(fills)
    priced_cost = sum((f.cost for f in priced), Decimal("0.00"))
    fuel_span_days = (fills[-1].date - fills[0].date).days if fill_count > 1 else 0
    total_liters = sum((f.liters for f in fills), Decimal("0"))
    # `liters_per_day` divides ALL the litres, the first fill-up's included, by the
    # days BETWEEN the first and last fill-up. That is intended: the first tank
    # was burned before it was logged, so counting it against the interval keeps
    # the figure in step with `avg_days_per_fillup`. Don't "fix" it to skip the
    # first fill.

    def build(insurance_cost: Decimal) -> OwnershipStatistics:
        all_in = cost_analysis.total_cost + insurance_cost + tax_cost
        ownership_total = None
        if purchase is not None:
            ownership_total = all_in + purchase - (sold or Decimal("0.00"))
        expenses_total = all_in - fuel_total
        return OwnershipStatistics(
            total_running_cost=all_in,
            purchase_price=purchase,
            sold_price=sold,
            total_ownership_cost=ownership_total,
            days_owned=days_owned,
            km_driven=km_driven,
            km_per_day=_ratio(km_driven, days_owned),
            running_cost_per_day=_ratio(all_in, days_owned),
            running_cost_per_km=_ratio(all_in, km_driven),
            ownership_cost_per_day=_ratio(ownership_total, days_owned),
            ownership_cost_per_km=_ratio(ownership_total, km_driven),
            fuel_count=fill_count,
            avg_l_per_100km=fuel_economy.average_l_per_100km,
            best_l_per_100km=fuel_economy.best_l_per_100km,
            worst_l_per_100km=fuel_economy.worst_l_per_100km,
            recent_l_per_100km=fuel_economy.recent_l_per_100km,
            avg_price_per_liter=(sum(prices, Decimal("0")) / len(prices)) if prices else None,
            min_price_per_liter=min(prices) if prices else None,
            max_price_per_liter=max(prices) if prices else None,
            last_price_per_liter=prices[-1] if prices else None,
            fuel_total_cost=fuel_total,
            fuel_total_liters=total_liters if fill_count else None,
            fuel_cost_per_km=_ratio(fuel_total, km_driven),
            fuel_cost_per_day=_ratio(fuel_total, days_owned),
            km_per_currency_unit=_ratio(km_driven, fuel_total),
            avg_cost_per_fillup=_ratio(priced_cost, len(priced)),
            avg_liters_per_fillup=_ratio(total_liters, fill_count) if fill_count else None,
            avg_km_per_fillup=_ratio(km_driven, fill_count),
            avg_days_per_fillup=_ratio(Decimal(fuel_span_days), fill_count - 1)
            if fill_count > 1
            else None,
            liters_per_day=_ratio(total_liters, fuel_span_days) if fuel_span_days else None,
            expenses_total_cost=expenses_total,
            expenses_cost_per_day=_ratio(expenses_total, days_owned),
            expenses_cost_per_km=_ratio(expenses_total, km_driven),
        )

    return build(accrued_insurance), build(paid_insurance)


@router.get("/vehicles/{vin}", response_model=VehicleAnalytics)
async def get_vehicle_analytics(
    vin: str,
    anomaly_range: str = Query(
        "all",
        pattern="^(3m|6m|12m|ytd|all|custom)$",
        description="Window used for spending anomaly detection (issue #130).",
    ),
    anomaly_start: date_type | None = Query(
        None, description="Custom anomaly window start (YYYY-MM-DD); used with anomaly_range=custom"
    ),
    anomaly_end: date_type | None = Query(
        None, description="Custom anomaly window end (YYYY-MM-DD); used with anomaly_range=custom"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get comprehensive analytics for a vehicle.
    """
    # Verify vehicle access (owner, admin, or shared)
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    # Detect if this is a fifth wheel
    is_fifth_wheel = vehicle.vehicle_type == "FifthWheel"

    # Get cost analysis
    cost_analysis = await get_cost_analysis(
        db, vin, currency_code=current_user.currency_code if current_user else None
    )
    # Detect on full history (already done inside get_cost_analysis), then
    # filter alerts to the display window so short ranges keep a stable
    # baseline (#130 / PR #144 review).
    cost_analysis = cost_analysis.model_copy(
        update={
            "anomalies": filter_anomalies_to_window(
                cost_analysis.anomalies,
                anomaly_range,
                anomaly_start,
                anomaly_end,
            )
        }
    )
    cost_projection = build_cost_projection(cost_analysis)

    # Get fuel economy trends (skip for fifth wheels - they don't track L/100km)
    if is_fifth_wheel:
        fuel_economy = FuelEconomyTrend(
            data_points=[],
            average_l_per_100km=None,
            best_l_per_100km=None,
            worst_l_per_100km=None,
            recent_l_per_100km=None,
            trend="stable",
        )
        fuel_alerts = []
    else:
        fuel_economy = await get_fuel_economy_trend(db, vin)
        fuel_alerts = build_fuel_alerts(fuel_economy)

    # Get engine-hours economy trend + accumulated-hours series. Always
    # computed (no is_fifth_wheel-style branch) — naturally null/empty for a
    # pure-distance vehicle since it has no engine_hours-bearing fuel records
    # or hours_records rows, same "derive at read, no cache" convention the
    # dashboard's hours figures already use.
    hours_economy = await get_hours_economy_trend(db, vin)
    hours_accumulated = await get_hours_accumulated_series(db, vin)

    # Get service history timeline
    service_history = await get_service_history_timeline(db, vin)

    # Calculate summary stats - get odometer records first to get current odometer_km.
    # Ascending, and within a day by odometer: the last row is the highest reading
    # on the latest date (the current odometer) and the first is the lowest on the
    # earliest, since an odometer does not run backwards within a day.
    odometer_result = await db.execute(
        select(OdometerRecord.odometer_km, OdometerRecord.date)
        .where(OdometerRecord.vin == vin)
        .order_by(OdometerRecord.date, OdometerRecord.odometer_km, OdometerRecord.id)
    )
    odometer_records = list(odometer_result.all())

    # Get current odometer_km from latest odometer record
    current_odometer_km = odometer_records[-1][0] if odometer_records else None

    # Get maintenance predictions
    predictions = await get_maintenance_predictions(db, vin, current_odometer_km)

    total_km_driven: Decimal | None = None
    average_km_per_month: Decimal | None = None
    days_owned = None

    if len(odometer_records) >= 2:
        first_reading, first_date = odometer_records[0]
        last_reading, last_date = odometer_records[-1]

        total_km_driven = last_reading - first_reading
        days_owned = (last_date - first_date).days

        if days_owned > 0:
            average_km_per_month = (total_km_driven / Decimal(str(days_owned))) * Decimal("30")
    elif vehicle.purchase_date:
        days_owned = (household_today() - vehicle.purchase_date).days

    vehicle_name = f"{vehicle.year} {vehicle.make} {vehicle.model}"

    # Fifth wheel specific analytics
    propane_analysis = None
    spot_rental_analysis = None
    if is_fifth_wheel:
        # Get all fuel records for propane analysis
        fuel_result = await db.execute(
            select(FuelRecord).where(FuelRecord.vin == vin).order_by(FuelRecord.date)
        )
        all_fuel_records = list(fuel_result.scalars().all())
        propane_analysis = analytics_service.calculate_propane_costs(all_fuel_records)

        # Get spot rental costs
        spot_rental_analysis = await analytics_service.calculate_spot_rental_costs(db, vin)

    # DEF analysis — single source of truth is DEFRecordService.get_def_analytics
    # (min 3 purchases with odometer+liters, >=800 km span, fence-post-correct
    # consumption). This route previously carried its own formula that mixed
    # purchase liters with the odometer span of ALL records (auto observations
    # included) and asserted a rate from just 2 points — it disagreed with the
    # DEF tab's "insufficient data" verdict on the same records.
    def_analysis = None
    def_stats = await DEFRecordService(db).get_def_analytics(vin, current_user)
    if def_stats.record_count > 0:
        def_analysis = {
            "total_spent": str(def_stats.total_cost or Decimal("0.00")),
            "total_liters": str(def_stats.total_liters or Decimal("0.00")),
            "avg_cost_per_liter": (
                str(def_stats.avg_cost_per_liter) if def_stats.avg_cost_per_liter else None
            ),
            "liters_per_1000_km": (
                f"{def_stats.liters_per_1000_km:.1f}" if def_stats.liters_per_1000_km else None
            ),
            "record_count": def_stats.record_count,
            "data_confidence": def_stats.data_confidence,
        }

    statistics = None
    statistics_as_paid = None
    if vehicle.vehicle_type not in NON_MOTORIZED_VEHICLE_TYPES:
        statistics, statistics_as_paid = await build_vehicle_statistics(
            db, vehicle, cost_analysis, fuel_economy
        )

    return VehicleAnalytics(
        vin=vin,
        vehicle_name=vehicle_name,
        vehicle_type=vehicle.vehicle_type,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
        distance_unit=vehicle.distance_unit,  # pyright: ignore[reportArgumentType]  # lenient vocab reads the stored str
        statistics=statistics,
        statistics_as_paid=statistics_as_paid,
        cost_analysis=cost_analysis,
        cost_projection=cost_projection,
        fuel_economy=fuel_economy,
        fuel_alerts=fuel_alerts,
        hours_economy=hours_economy,
        hours_accumulated=hours_accumulated,
        service_history=service_history,
        predictions=predictions,
        total_km_driven=total_km_driven,
        average_km_per_month=average_km_per_month,
        days_owned=days_owned,
        propane_analysis=propane_analysis,
        spot_rental_analysis=spot_rental_analysis,
        def_analysis=def_analysis,
    )


def _empty_garage_month() -> dict[str, Decimal]:
    """One garage trend month with nothing in it yet."""
    return {
        "service": Decimal("0.00"),
        "fuel": Decimal("0.00"),
        "def": Decimal("0.00"),
        "insurance": Decimal("0.00"),
        "financing": Decimal("0.00"),
    }


@router.get("/garage", response_model=GarageAnalytics)
async def get_garage_analytics(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Get comprehensive analytics aggregated across all vehicles in the garage.
    """
    # Build vehicle query with eager loading
    query = select(Vehicle).options(
        # cost_snapshot only — this route never reads a usage's Supply row.
        selectinload(Vehicle.service_visits)
        .selectinload(ServiceVisit.line_items)
        .selectinload(ServiceLineItem.supply_usages),
        selectinload(Vehicle.service_visits).selectinload(ServiceVisit.vendor),
        selectinload(Vehicle.fuel_records),
        selectinload(Vehicle.def_records),
        selectinload(Vehicle.tax_records),
        selectinload(Vehicle.financing_records),
    )

    scope = visible_vehicles_filter(current_user)
    if scope is not None:
        query = query.where(scope)

    vehicles_result = await db.execute(query)
    vehicles = vehicles_result.scalars().all()

    if not vehicles:
        return GarageAnalytics(
            total_costs=GarageCostTotals(),
            cost_breakdown_by_category=[],
            cost_by_vehicle=[],
            monthly_trends=[],
            vehicle_count=0,
        )

    # Initialize totals
    total_garage_value = Decimal("0.00")
    total_maintenance = Decimal("0.00")
    total_upgrades = Decimal("0.00")
    total_inspection = Decimal("0.00")
    total_collision = Decimal("0.00")
    total_detailing = Decimal("0.00")
    total_fuel = Decimal("0.00")
    total_def = Decimal("0.00")
    total_insurance = Decimal("0.00")
    total_taxes = Decimal("0.00")
    total_financing = Decimal("0.00")

    vehicle_costs = []

    # Track monthly trends across garage
    monthly_data: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(_empty_garage_month)

    # Insurance is a household record: a policy's premium divides among ALL the
    # vehicles it covers, so the shares are computed over every link, and only
    # then narrowed to the vehicles this caller may see.
    today = household_today()
    garage_vins = {v.vin for v in vehicles}
    counts_until = {v.vin: _cover_counts_until(v, today) for v in vehicles}
    insurance_by_vin: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    policies = (
        (
            await db.execute(
                select(InsurancePolicy)
                .join(InsurancePolicyVehicle)
                .where(InsurancePolicyVehicle.vin.in_(garage_vins))
                # This loop reads each link's id, vin, share and end date and
                # nothing else. Without the raiseload, the links' `selectin`
                # coverages fetch every coverage row of every policy in the
                # garage, on the heaviest endpoint the app has.
                .options(
                    selectinload(InsurancePolicy.vehicle_links).raiseload(
                        InsurancePolicyVehicle.coverages
                    )
                )
            )
        )
        .scalars()
        .unique()
        .all()
    )
    for policy in policies:
        shares = effective_shares(
            policy.premium_amount, [(link.id, link.premium_share) for link in policy.vehicle_links]
        )
        for link in policy.vehicle_links:
            if link.vin not in garage_vins:
                continue
            args = (
                shares.get(link.id),
                policy.premium_frequency,
                policy.start_date,
                policy.end_date,
            )
            until = counts_until[link.vin]
            insurance_by_vin[link.vin] += accrued_cost(*args, until, link.effective_to)
            for month_key, amount in monthly_costs(
                *args, until + timedelta(days=1), link.effective_to
            ).items():
                monthly_data[month_key]["insurance"] += amount

    for vehicle in vehicles:
        vin = vehicle.vin
        vehicle_name = f"{vehicle.year} {vehicle.make} {vehicle.model}"

        purchase_price = vehicle.purchase_price or Decimal("0.00")
        total_garage_value += purchase_price

        vehicle_insurance = insurance_by_vin[vin]
        total_insurance += vehicle_insurance

        for tax_record in vehicle.tax_records:
            if tax_record.amount is not None:
                total_taxes += tax_record.amount

        vehicle_financing = Decimal("0.00")
        for financing_record in vehicle.financing_records:
            if financing_record.amount is not None:
                vehicle_financing += financing_record.amount
                if financing_record.date:
                    key = (financing_record.date.year, financing_record.date.month)
                    monthly_data[key]["financing"] += financing_record.amount
        total_financing += vehicle_financing

        # Use eager-loaded service visits
        service_visits = list(vehicle.service_visits)
        service_visits.sort(key=lambda v: v.date)

        fuel_records = [r for r in vehicle.fuel_records if r.cost is not None]
        fuel_records.sort(key=lambda r: r.date)

        # Same split as the vehicle page, so a mixed visit lands in each of its categories.
        by_category = analytics_service.category_totals(service_visits)
        vehicle_maintenance = by_category["Maintenance"]
        vehicle_upgrades = by_category["Upgrades"]
        vehicle_inspection = by_category["Inspection"]
        vehicle_collision = by_category["Collision"]
        vehicle_detailing = by_category["Detailing"]

        # Already filtered; the repeat narrows `cost` for pyright.
        vehicle_fuel = sum((r.cost for r in fuel_records if r.cost is not None), Decimal("0.00"))

        def_records = [r for r in vehicle.def_records if r.cost is not None]
        def_records.sort(key=lambda r: r.date)

        # Already filtered; the repeat narrows `cost` for pyright.
        vehicle_def = sum((r.cost for r in def_records if r.cost is not None), Decimal("0.00"))

        vehicle_total = (
            vehicle_maintenance
            + vehicle_upgrades
            + vehicle_inspection
            + vehicle_collision
            + vehicle_detailing
            + vehicle_fuel
            + vehicle_def
        )

        total_maintenance += vehicle_maintenance
        total_upgrades += vehicle_upgrades
        total_inspection += vehicle_inspection
        total_collision += vehicle_collision
        total_detailing += vehicle_detailing
        total_fuel += vehicle_fuel
        total_def += vehicle_def

        vehicle_costs.append(
            GarageVehicleCost(
                vin=vin,
                name=vehicle_name,
                nickname=vehicle.nickname,
                purchase_price=purchase_price,
                total_maintenance=vehicle_maintenance,
                total_upgrades=vehicle_upgrades,
                total_inspection=vehicle_inspection,
                total_collision=vehicle_collision,
                total_detailing=vehicle_detailing,
                total_fuel=vehicle_fuel,
                total_def=vehicle_def,
                total_insurance=vehicle_insurance,
                total_financing=vehicle_financing,
                total_cost=vehicle_total,
            )
        )

        # Add to monthly trends — service uses visit.calculated_total_cost
        for visit in service_visits:
            cost = visit.calculated_total_cost
            if visit.date and cost is not None:
                key = (visit.date.year, visit.date.month)
                monthly_data[key]["service"] += cost

        for record in fuel_records:
            if record.date and record.cost is not None:
                key = (record.date.year, record.date.month)
                monthly_data[key]["fuel"] += record.cost

        for record in def_records:
            if record.date and record.cost is not None:
                key = (record.date.year, record.date.month)
                monthly_data[key]["def"] += record.cost

    vehicle_costs.sort(key=lambda x: x.total_cost, reverse=True)

    cost_breakdown = []
    if total_maintenance > 0:
        cost_breakdown.append(
            GarageCostByCategory(category="Maintenance", amount=total_maintenance)
        )
    if total_upgrades > 0:
        cost_breakdown.append(GarageCostByCategory(category="Upgrades", amount=total_upgrades))
    if total_inspection > 0:
        cost_breakdown.append(GarageCostByCategory(category="Inspection", amount=total_inspection))
    if total_collision > 0:
        cost_breakdown.append(GarageCostByCategory(category="Collision", amount=total_collision))
    if total_detailing > 0:
        cost_breakdown.append(GarageCostByCategory(category="Detailing", amount=total_detailing))
    if total_fuel > 0:
        cost_breakdown.append(GarageCostByCategory(category="Fuel", amount=total_fuel))
    if total_def > 0:
        cost_breakdown.append(GarageCostByCategory(category="DEF", amount=total_def))
    if total_insurance > 0:
        cost_breakdown.append(GarageCostByCategory(category="Insurance", amount=total_insurance))
    if total_taxes > 0:
        cost_breakdown.append(GarageCostByCategory(category="Taxes", amount=total_taxes))
    if total_financing > 0:
        cost_breakdown.append(GarageCostByCategory(category="Financing", amount=total_financing))

    # The 12 calendar months ending this month, oldest first, quiet ones as zeros.
    # A record dated in a later month still counts in the totals above, just not here.
    # One dated later this month lands in this month's bucket.
    monthly_trends = []
    for back in range(11, -1, -1):
        year, month_index = divmod(today.year * 12 + today.month - 1 - back, 12)
        month = month_index + 1
        data = monthly_data.get((year, month), _empty_garage_month())
        monthly_trends.append(
            GarageMonthlyTrend(
                month=f"{calendar.month_abbr[month]} {year}",
                service=data["service"],
                fuel=data["fuel"],
                def_cost=data["def"],
                insurance=data["insurance"],
                financing=data["financing"],
                # Running costs only, what the page and its CSV call Total.
                total=data["service"] + data["fuel"] + data["def"],
            )
        )

    return GarageAnalytics(
        total_costs=GarageCostTotals(
            total_garage_value=total_garage_value,
            total_maintenance=total_maintenance,
            total_upgrades=total_upgrades,
            total_inspection=total_inspection,
            total_collision=total_collision,
            total_detailing=total_detailing,
            total_fuel=total_fuel,
            total_def=total_def,
            total_insurance=total_insurance,
            total_taxes=total_taxes,
            total_financing=total_financing,
            total_running_cost=(
                total_maintenance
                + total_upgrades
                + total_inspection
                + total_collision
                + total_detailing
                + total_fuel
                + total_def
            ),
        ),
        cost_breakdown_by_category=cost_breakdown,
        cost_by_vehicle=vehicle_costs,
        monthly_trends=monthly_trends,
        vehicle_count=len(vehicles),
    )


@router.get("/garage/export")
@limiter.limit(settings.rate_limit_exports)
async def export_garage_analytics_pdf(
    request: Request,
    currency_code: str = Query("USD", description="ISO 4217 code; defaults to USD."),
    locale: str = Query("en-US", description="BCP 47 locale; defaults to en-US."),
    date_format: str | None = Query(
        None, pattern=DATE_ORDER_PATTERN, description="'mdy' or 'dmy'; defaults to the account's."
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Export garage analytics as PDF report.
    """
    from app.utils.currency import normalize_pdf_currency_params
    from app.utils.pdf_garage_report import generate_garage_analytics_pdf

    safe_code, safe_locale = normalize_pdf_currency_params(currency_code, locale)

    # Get garage analytics first
    garage_data = await get_garage_analytics(db, current_user)

    if garage_data.vehicle_count == 0:
        raise HTTPException(status_code=404, detail="No vehicles found in garage")

    # Use model_dump() to pass all fields through (fixes data flow bug)
    pdf_buffer = generate_garage_analytics_pdf(
        garage_data.model_dump(),
        currency_code=safe_code,
        locale=safe_locale,
        date_order=resolve_date_order(date_format, current_user),
    )

    # Return as file download
    return StreamingResponse(
        pdf_buffer,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="garage-analytics-{household_now():%Y%m%d-%H%M%S}.pdf"'
            )
        },
    )


# New endpoints for advanced analytics


@router.get("/vehicles/{vin}/vendors", response_model=VendorAnalyticsSummary)
async def get_vendor_analytics(
    vin: str,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_auth),
):
    """Get vendor analysis for a specific vehicle."""

    # Verify access (owner, admin, or shared)
    await get_vehicle_or_403(vin, user, db)

    # Get service visits with line items + vendor
    visit_result = await db.execute(_load_service_visits_query(vin))
    service_visits = list(visit_result.scalars().all())

    if not service_visits:
        return VendorAnalyticsSummary()

    # Use visits_to_dataframe for financial totals per vendor
    df = analytics_service.visits_to_dataframe(service_visits, [])
    vendor_df = analytics_service.calculate_vendor_analysis(df)

    if vendor_df.empty:
        return VendorAnalyticsSummary()

    # Derive service_types per vendor from line items directly
    vendor_service_types: dict[str, set[str]] = defaultdict(set)
    for visit in service_visits:
        vendor_name = visit.vendor.name if visit.vendor else "Unknown"
        for item in visit.line_items:
            if item.description:
                vendor_service_types[vendor_name].add(item.description)

    # Convert to Pydantic models
    vendors = []
    for _, row in vendor_df.iterrows():
        vendor_name = row["vendor"]
        vendors.append(
            VendorAnalysis(
                vendor_name=vendor_name,
                total_spent=Decimal(str(round(row["total_spent"], 2))),
                service_count=int(row["service_count"]),
                average_cost=Decimal(str(round(row["avg_cost"], 2))),
                service_types=sorted(vendor_service_types.get(vendor_name, set())),
                last_service_date=row["last_service_date"].date()
                if row["last_service_date"]
                else None,
            )
        )

    most_used = max(vendors, key=lambda v: v.service_count) if vendors else None
    highest_spending = max(vendors, key=lambda v: v.total_spent) if vendors else None

    return VendorAnalyticsSummary(
        vendors=vendors,
        total_vendors=len(vendors),
        most_used_vendor=most_used.vendor_name if most_used else None,
        highest_spending_vendor=highest_spending.vendor_name if highest_spending else None,
    )


@router.get("/vehicles/{vin}/seasonal", response_model=SeasonalAnalyticsSummary)
async def get_seasonal_analytics(
    vin: str,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_auth),
):
    """Get seasonal spending analysis for a specific vehicle."""

    # Verify access (owner, admin, or shared)
    await get_vehicle_or_403(vin, user, db)

    # Get service visits with line items + vendor
    visit_result = await db.execute(_load_service_visits_query(vin))
    service_visits = list(visit_result.scalars().all())

    fuel_result = await db.execute(
        select(FuelRecord)
        .where(FuelRecord.vin == vin, FuelRecord.cost.isnot(None))
        .order_by(FuelRecord.date)
    )
    fuel_records = list(fuel_result.scalars().all())

    # Get spot rental billings
    spot_rental_result = await db.execute(
        select(SpotRentalBilling)
        .join(SpotRental)
        .where(SpotRental.vin == vin, SpotRentalBilling.total.isnot(None))
        .order_by(SpotRentalBilling.billing_date)
    )
    spot_rental_billings = list(spot_rental_result.scalars().all())

    if not service_visits and not fuel_records and not spot_rental_billings:
        return SeasonalAnalyticsSummary()

    # Use visits_to_dataframe for financial totals per season
    df = analytics_service.visits_to_dataframe(
        service_visits, fuel_records, spot_rental_billings=spot_rental_billings
    )
    seasonal_df = analytics_service.calculate_seasonal_patterns(df)

    if seasonal_df.empty:
        return SeasonalAnalyticsSummary()

    annual_average = seasonal_df["total_cost"].mean()

    # Derive top_service_types per season from line items directly
    season_months = {
        "Winter": [12, 1, 2],
        "Spring": [3, 4, 5],
        "Summer": [6, 7, 8],
        "Fall": [9, 10, 11],
    }
    season_service_types: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for visit in service_visits:
        month = visit.date.month
        for season_name, months in season_months.items():
            if month in months:
                for item in visit.line_items:
                    if item.description:
                        season_service_types[season_name][item.description] += 1
                break

    seasons = []
    for _, row in seasonal_df.iterrows():
        variance = (
            ((row["total_cost"] - annual_average) / annual_average * 100)
            if annual_average > 0
            else 0
        )

        # Get common services from line items
        season_name = row["season"]
        type_counts = season_service_types.get(season_name, {})
        common_services = [
            k for k, _ in sorted(type_counts.items(), key=lambda x: x[1], reverse=True)[:3]
        ]

        seasons.append(
            SeasonalAnalysis(
                season=season_name,
                total_cost=Decimal(str(round(row["total_cost"], 2))),
                average_cost=Decimal(str(round(row["avg_cost"], 2))),
                service_count=int(row["count"]),
                variance_from_annual=Decimal(str(round(variance, 2))),
                common_services=common_services,
            )
        )

    highest_season = max(seasons, key=lambda s: s.total_cost) if seasons else None
    lowest_season = min(seasons, key=lambda s: s.total_cost) if seasons else None

    return SeasonalAnalyticsSummary(
        seasons=seasons,
        highest_cost_season=highest_season.season if highest_season else None,
        lowest_cost_season=lowest_season.season if lowest_season else None,
        annual_average=Decimal(str(round(annual_average, 2))),
    )


@router.get("/vehicles/{vin}/tires", response_model=TireAnalyticsSummary)
async def get_tire_analytics(
    vin: str,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_auth),
) -> TireAnalyticsSummary:
    """Tire wear and life for one vehicle, plus what is missing to compute it.

    Read-only and computes nothing of its own: the tires come from
    `TireService.list_tires`, so this page and the tire card cannot disagree
    about a distance or a projection. What analytics adds is the readiness
    block, which is the part worth shipping on an instance that has no tire
    data yet.

    Retired tires are INCLUDED (B10). Their final figures are the most complete
    data the app will ever hold about them, and they are excluded from the
    readiness counts rather than from the response.
    """
    await get_vehicle_or_403(vin, user, db)
    listed = await TireService(db).list_tires(vin, user, include_retired=True)
    normalized = vin.upper().strip()
    odometer_km, _ = await latest_odometer_km_and_date(db, normalized)
    engine_hours, _ = await latest_engine_hours_and_date(db, normalized)
    current = engine_hours if listed.usage_axis == "hours" else odometer_km
    return TireAnalyticsSummary(
        readiness=tire_readiness(
            listed.tires,
            listed.usage_axis,
            usage_tracked=listed.tracks_distance or listed.tracks_hours,
        ),
        tires=listed.tires,
        has_odometer_record=odometer_km is not None,
        usage_axis=listed.usage_axis,
        has_usage_record=current is not None,
        tracks_distance=listed.tracks_distance,
        tracks_hours=listed.tracks_hours,
    )


#: The blend mean goes out to a tenth of a percent; the unrounded one is noise.
_MEAN_ETHANOL_GRAIN = Decimal("0.1")


def _fuel_blend_band(band: BlendBand) -> FuelBlendBand:
    mean = band.mean_ethanol_pct
    return FuelBlendBand(
        min_pct=band.min_pct,
        max_pct=band.max_pct,
        period_count=band.period_count,
        distance_km=band.distance_km,
        liters=band.liters,
        mean_ethanol_pct=(
            None if mean is None else mean.quantize(_MEAN_ETHANOL_GRAIN, rounding=ROUND_HALF_UP)
        ),
        l_per_100km=band.l_per_100km,
        energy_adjusted_l_per_100km=band.energy_adjusted_l_per_100km,
        priced_period_count=band.priced_period_count,
        # Left unrounded, like the other analytics cost per km; the page formats it.
        cost_per_km=band.cost_per_km,
    )


@router.get("/vehicles/{vin}/fuel-blends", response_model=FuelBlendSummary)
async def get_fuel_blend_analytics(
    vin: str,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_auth),
) -> FuelBlendSummary:
    """Fuel economy by ethanol blend: each full tank in the band of the blend it burned.

    Read-only. Its own endpoint, like tires, so the vehicle analytics payload
    stays as it was and a failure here can't break the page. The PDF report
    and the widget leave it out.
    """
    vehicle = await get_vehicle_or_403(vin, user, db)
    # The stored VIN, not whatever the path said.
    fill_ups = await _vehicle_fill_ups(db, vehicle.vin)
    breakdown = blend_breakdown(economy_periods(fill_ups))
    is_flex = is_flex_vehicle(vehicle.fuel_type, vehicle.fuel_type_secondary)
    # A stored figure outside 0 to 100 got in around the API and isn't a reading.
    reading_count = sum(
        1
        for fill in fill_ups
        if fill.tank_ethanol_pct is not None and band_for(fill.tank_ethanol_pct) is not None
    )
    # A trailer has no engine to compare, whatever its readings say.
    motorized = vehicle.vehicle_type not in NON_MOTORIZED_VEHICLE_TYPES
    return FuelBlendSummary(
        show=motorized and (is_flex or reading_count > 0),
        is_flex=is_flex,
        reading_count=reading_count,
        bands=[_fuel_blend_band(band) for band in breakdown.bands],
        untagged_no_reading=breakdown.untagged_no_reading,
        untagged_mixed=breakdown.untagged_mixed,
        excluded=breakdown.excluded,
    )


@router.get("/vehicles/{vin}/compare", response_model=PeriodComparison)
async def compare_periods(
    vin: str,
    period1_start: date_type,
    period1_end: date_type,
    period2_start: date_type,
    period2_end: date_type,
    period1_label: str | None = None,
    period2_label: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_auth),
):
    """Compare costs and metrics between two time periods."""

    # Verify access (owner, admin, or shared)
    await get_vehicle_or_403(vin, user, db)

    # Get service visits with line items + vendor
    visit_result = await db.execute(_load_service_visits_query(vin))
    service_visits = list(visit_result.scalars().all())

    # Every fill-up, priced or not: an unpriced partial still burned fuel. The
    # money side leaves unpriced ones out on its own (visits_to_dataframe).
    fuel_result = await db.execute(
        select(FuelRecord).where(FuelRecord.vin == vin).order_by(FuelRecord.date)
    )
    fuel_records = list(fuel_result.scalars().all())

    # Get spot rental billings
    spot_rental_result = await db.execute(
        select(SpotRentalBilling)
        .join(SpotRental)
        .where(SpotRental.vin == vin, SpotRentalBilling.total.isnot(None))
        .order_by(SpotRentalBilling.billing_date)
    )
    spot_rental_billings = list(spot_rental_result.scalars().all())

    # Use visits_to_dataframe for financial period totals
    df = analytics_service.visits_to_dataframe(
        service_visits, fuel_records, spot_rental_billings=spot_rental_billings
    )
    comparison = analytics_service.compare_time_periods(
        df, period1_start, period1_end, period2_start, period2_end
    )

    # Calculate L/100km for both periods if fuel records exist
    period1_l_per_100km = None
    period2_l_per_100km = None
    l_per_100km_change_pct = None

    if fuel_records:
        period1_fuel = [r for r in fuel_records if period1_start <= r.date <= period1_end]
        period2_fuel = [r for r in fuel_records if period2_start <= r.date <= period2_end]

        if period1_fuel:
            _, p1_stats = analytics_service.calculate_fuel_economy_with_pandas(period1_fuel)
            if p1_stats:
                period1_l_per_100km = p1_stats.get("average_l_per_100km")

        if period2_fuel:
            _, p2_stats = analytics_service.calculate_fuel_economy_with_pandas(period2_fuel)
            if p2_stats:
                period2_l_per_100km = p2_stats.get("average_l_per_100km")

        if period1_l_per_100km and period2_l_per_100km:
            l_per_100km_change_pct = (
                (period2_l_per_100km - period1_l_per_100km) / period1_l_per_100km * 100
            )

    if not period1_label:
        period1_label = f"{period1_start.strftime('%b %Y')} - {period1_end.strftime('%b %Y')}"
    if not period2_label:
        period2_label = f"{period2_start.strftime('%b %Y')} - {period2_end.strftime('%b %Y')}"

    # Derive category_changes from line items directly
    category_changes = []

    # Group line items by period
    p1_types: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    p2_types: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))

    for visit in service_visits:
        for item in visit.line_items:
            if item.description and item.cost:
                if period1_start <= visit.date <= period1_end:
                    p1_types[item.description] += item.cost
                elif period2_start <= visit.date <= period2_end:
                    p2_types[item.description] += item.cost

    all_types = set(p1_types.keys()) | set(p2_types.keys())
    for service_type in all_types:
        p1_cost = p1_types.get(service_type, Decimal("0.00"))
        p2_cost = p2_types.get(service_type, Decimal("0.00"))
        change_amount = p2_cost - p1_cost
        change_percent = ((p2_cost - p1_cost) / p1_cost * 100) if p1_cost > 0 else Decimal("0.00")

        category_changes.append(
            CategoryChange(
                category=service_type,
                period1_value=p1_cost,
                period2_value=p2_cost,
                change_amount=change_amount,
                change_percent=change_percent,
            )
        )

    return PeriodComparison(
        period1_label=period1_label,
        period2_label=period2_label,
        period1_start=period1_start,
        period1_end=period1_end,
        period2_start=period2_start,
        period2_end=period2_end,
        period1_total_cost=comparison["period1_cost"],
        period2_total_cost=comparison["period2_cost"],
        cost_change_amount=comparison["period2_cost"] - comparison["period1_cost"],
        cost_change_percent=comparison["cost_change_pct"],
        period1_service_count=comparison["period1_service_count"],
        period2_service_count=comparison["period2_service_count"],
        service_count_change=comparison["period2_service_count"]
        - comparison["period1_service_count"],
        category_changes=category_changes,
        period1_avg_l_per_100km=period1_l_per_100km,
        period2_avg_l_per_100km=period2_l_per_100km,
        l_per_100km_change_percent=l_per_100km_change_pct,
    )


@router.get("/vehicles/{vin}/export")
@limiter.limit(settings.rate_limit_exports)
async def export_analytics_pdf(
    request: Request,
    vin: str,
    currency_code: str = Query("USD", description="ISO 4217 code; defaults to USD."),
    locale: str = Query("en-US", description="BCP 47 locale; defaults to en-US."),
    date_format: str | None = Query(
        None, pattern=DATE_ORDER_PATTERN, description="'mdy' or 'dmy'; defaults to the account's."
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
):
    """
    Export vehicle analytics as PDF report.

    Returns a PDF file with comprehensive analytics data including:
    - Cost analysis summary
    - Rolling averages and spending trends
    - Cost projections
    - Monthly breakdown
    - Service type breakdown
    - Vendor analysis (if available)
    - Seasonal patterns (if available)
    - Upcoming reminders (if any are pending)
    """
    from fastapi.responses import StreamingResponse

    from app.utils.currency import normalize_pdf_currency_params
    from app.utils.pdf_vehicle_report import generate_vehicle_analytics_pdf

    safe_code, safe_locale = normalize_pdf_currency_params(currency_code, locale)

    # Verify vehicle access
    vehicle = await get_vehicle_or_403(vin, current_user, db)

    if not vehicle:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    # Fetch analytics data
    # anomaly_range MUST be passed explicitly: this is a direct function call, not
    # an HTTP request, so an omitted argument binds the fastapi Query object rather
    # than its default string. Every `== "3m"` test then fails and
    # filter_anomalies_to_window silently falls through to its 12-month else branch,
    # dropping older anomalies from the report with no indication.
    analytics = await get_vehicle_analytics(
        vin, anomaly_range="all", db=db, current_user=current_user
    )

    # Fetch vendor analytics
    try:
        vendor_analytics = await get_vendor_analytics(vin, db, current_user)
        vendor_data = vendor_analytics.model_dump()
    except Exception as e:
        logger.error(
            "Error fetching vendor analytics for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(str(e)),
        )
        vendor_data = None

    # Fetch seasonal analytics
    try:
        seasonal_analytics = await get_seasonal_analytics(vin, db, current_user)
        seasonal_data = seasonal_analytics.model_dump()
    except Exception as e:
        logger.error(
            "Error fetching seasonal analytics for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(str(e)),
        )
        seasonal_data = None

    # Fetch pending reminders for the "Upcoming Reminders" section
    try:
        from app.services import reminder_service

        reminders = await reminder_service.list_reminders(vin, db, status="pending")
        reminders_data = [r.model_dump() for r in reminders]
    except Exception as e:
        logger.error(
            "Error fetching reminders for %s: %s",
            sanitize_for_log(vin),
            sanitize_for_log(str(e)),
        )
        reminders_data = None

    # Convert analytics to dict for PDF generator
    analytics_data = analytics.model_dump()
    # The banner prints the VIN, or a tractor's serial; never a generated key (#226).
    analytics_data["identifier_text"] = identifier_text(vehicle)

    # Generate PDF. Distances follow the vehicle's odometer unit; the
    # cost-per-distance cell keeps the account's units (#172 D3), so the PDF
    # gets both.
    account_ctx = await render_context_for_request(current_user, db)
    pdf_buffer = generate_vehicle_analytics_pdf(
        analytics_data=analytics_data,
        vendor_data=vendor_data,
        seasonal_data=seasonal_data,
        currency_code=safe_code,
        locale=safe_locale,
        reminders_data=reminders_data,
        render_context=with_vehicle(account_ctx, vehicle),
        rate_context=account_ctx,
        date_order=resolve_date_order(date_format, current_user),
    )

    # Return PDF as streaming response
    filename = f"mygarage-analytics-{download_tag(vehicle, vehicle.nickname)}-{household_today().strftime('%Y%m%d')}.pdf"

    return StreamingResponse(
        pdf_buffer,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
