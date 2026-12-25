"""Pydantic schemas for Analytics and Reports."""

from datetime import date as date_type
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.constants.service_vocab import ServiceCategory
from app.schemas.tire import TireResponse
from app.schemas.vehicle import LenientVehicleType
from app.utils.unit_resolution import LenientDistanceUnit


class MonthlyCostSummary(BaseModel):
    """Monthly cost summary."""

    year: int
    month: int
    month_name: str
    total_service_cost: Decimal = Field(default=Decimal("0.00"))
    total_fuel_cost: Decimal = Field(default=Decimal("0.00"))
    total_def_cost: Decimal = Field(default=Decimal("0.00"))
    total_spot_rental_cost: Decimal = Field(default=Decimal("0.00"))
    total_financing_cost: Decimal = Field(default=Decimal("0.00"))
    total_cost: Decimal = Field(default=Decimal("0.00"))
    service_count: int = 0
    fuel_count: int = 0
    def_count: int = 0
    spot_rental_count: int = 0
    financing_count: int = 0

    model_config = {"from_attributes": True}


class ServiceTypeCostBreakdown(BaseModel):
    """Cost breakdown by service type."""

    service_type: str
    total_cost: Decimal
    count: int
    average_cost: Decimal
    last_service_date: date_type | None = None

    model_config = {"from_attributes": True}


class ServiceCategoryCost(BaseModel):
    """One service category's share of a vehicle's service cost."""

    category: ServiceCategory
    amount: Decimal

    model_config = {"from_attributes": True}


class FuelEconomyDataPoint(BaseModel):
    """Single fuel economy data point (metric canonical)."""

    date: date_type
    l_per_100km: Decimal
    odometer_km: Decimal
    liters: Decimal
    cost: Decimal

    model_config = {"from_attributes": True}


class FuelEconomyTrend(BaseModel):
    """Fuel economy trend analysis (metric canonical — lower L/100km is better)."""

    average_l_per_100km: Decimal | None = None
    best_l_per_100km: Decimal | None = None
    worst_l_per_100km: Decimal | None = None
    recent_l_per_100km: Decimal | None = None  # The last full tank
    trend: str = "stable"  # "improving", "declining", "stable"
    data_points: list[FuelEconomyDataPoint] = []

    model_config = {"from_attributes": True}


class HoursEconomyDataPoint(BaseModel):
    """Single engine-hours fuel-economy data point (dimensionless — no unit
    conversion; canonical and display units are the same for hours).

    The hours mirror of :class:`FuelEconomyDataPoint`. ``l_per_hr`` is
    nullable: a full-tank interval with zero liters (a $0 top-off logged
    purely for the hours reading) still scores a valid ``cost_per_hr``, so
    the point is kept rather than dropped — see
    :func:`app.services.fuel_service.calculate_hours_economy`. ``cost_per_hr``
    is never null for a point that exists in the series at all.
    """

    date: date_type
    engine_hours: Decimal
    l_per_hr: Decimal | None = None
    cost_per_hr: Decimal
    liters: Decimal
    cost: Decimal

    model_config = {"from_attributes": True}


class HoursEconomyTrend(BaseModel):
    """Engine-hours fuel economy trend (canonical L/hr + cost/hr; lower L/hr
    is better, mirroring the L/100km convention — less fuel burned per hour
    of engine operation).

    The hours mirror of :class:`FuelEconomyTrend`. Every figure, the two
    averages included, comes from the tanks the trend plots, towing tanks too.
    Unlike the distance side, which drops implausible tanks before plotting and
    averaging, there's no plausibility filter here: every scored tank counts.
    The vehicle card and dashboard averages leave hauling out, so they can
    differ. All are ``None`` for a vehicle with no ``engine_hours``-bearing fuel
    records (pure-distance vehicle).
    """

    average_l_per_hr: Decimal | None = None
    average_cost_per_hr: Decimal | None = None
    best_l_per_hr: Decimal | None = None
    worst_l_per_hr: Decimal | None = None
    recent_l_per_hr: Decimal | None = None  # Last full-tank hours-economy endpoint
    recent_cost_per_hr: Decimal | None = None
    trend: str = "stable"  # "improving", "declining", "stable"
    data_points: list[HoursEconomyDataPoint] = []

    model_config = {"from_attributes": True}


class HoursAccumulatedDataPoint(BaseModel):
    """Single (date, engine_hours) reading from ``hours_records`` history.

    The hours analog of an odometer-over-time series — no such point series
    is currently exposed for distance in Analytics (``total_km_driven`` /
    ``average_km_per_month`` on :class:`VehicleAnalytics` are summary
    scalars, not a series), so this is a new, clearly-named series rather
    than a literal mirror. Every ``hours_records`` row is a real observation
    (manual, fuel-synced, or service-synced); neither field is nullable —
    a row with a null reading cannot exist in the table.
    """

    date: date_type
    engine_hours: Decimal
    # Plain text, as on HoursRecordResponse: manual, fuel or service_visit.
    source: str = Field(default="manual", description="Where the reading came from")

    model_config = {"from_attributes": True}


class ServiceHistoryItem(BaseModel):
    """Service history timeline item."""

    date: date_type
    service_type: str
    description: str | None = None
    odometer_km: Decimal | None = None
    cost: Decimal | None = None
    vendor_name: str | None = None
    days_since_last: int | None = None
    km_since_last: Decimal | None = None

    model_config = {"from_attributes": True}


class MaintenancePrediction(BaseModel):
    """Predicted maintenance item."""

    service_type: str
    predicted_date: date_type | None = None
    predicted_odometer_km: Decimal | None = None
    days_until_due: int | None = None
    km_until_due: Decimal | None = None
    average_interval_days: int | None = None
    average_interval_km: Decimal | None = None
    confidence: str = "low"  # "high", "medium", "low"

    # Fields to integrate schedule items with AI predictions
    has_schedule_item: bool = False
    schedule_item_next_date: date_type | None = None
    schedule_item_next_odometer_km: Decimal | None = None

    model_config = {"from_attributes": True}


class AnomalyAlert(BaseModel):
    """Alert for detected spending anomalies."""

    month: str  # e.g., "2024-01"
    amount: Decimal
    baseline: Decimal
    deviation_percent: Decimal
    severity: Literal["warning", "critical"] = "warning"
    # Still required and still sent, so nothing reading it breaks (#131).
    message: str = Field(
        ...,
        deprecated="English only; build the sentence from amount, baseline and deviation_percent.",
        description=(
            "English-only sentence, kept until the next API version. "
            "Build your own from amount, baseline and deviation_percent."
        ),
    )

    model_config = {"from_attributes": True}


class CostAnalysis(BaseModel):
    """Overall cost analysis."""

    total_service_cost: Decimal = Field(default=Decimal("0.00"))
    total_fuel_cost: Decimal = Field(default=Decimal("0.00"))
    total_def_cost: Decimal = Field(default=Decimal("0.00"))
    total_financing_cost: Decimal = Field(default=Decimal("0.00"))
    total_cost: Decimal = Field(default=Decimal("0.00"))
    average_monthly_cost: Decimal = Field(default=Decimal("0.00"))
    service_count: int = 0
    fuel_count: int = 0
    def_count: int = 0
    months_tracked: int = 0
    # Odometer span cost_per_km divides by; ownership statistics reuse it.
    km_driven: Decimal | None = None
    cost_per_km: Decimal | None = None

    # Rolling averages
    rolling_avg_3m: Decimal | None = None
    rolling_avg_6m: Decimal | None = None
    rolling_avg_12m: Decimal | None = None
    trend_direction: str = "stable"  # "increasing", "decreasing", "stable"

    monthly_breakdown: list[MonthlyCostSummary] = []
    service_type_breakdown: list[ServiceTypeCostBreakdown] = []
    # Each category with a non-zero amount, in the garage page's order. A mixed
    # visit splits by its lines, and the amounts add up to total_service_cost.
    service_category_breakdown: list[ServiceCategoryCost] = []

    # Anomaly detection
    anomalies: list[AnomalyAlert] = []

    model_config = {"from_attributes": True}


class CostProjection(BaseModel):
    """Forward-looking cost projection based on historical averages."""

    monthly_average: Decimal = Field(default=Decimal("0.00"))
    six_month_projection: Decimal = Field(default=Decimal("0.00"))
    twelve_month_projection: Decimal = Field(default=Decimal("0.00"))
    assumptions: str = "Projection assumes spending remains at recent averages."

    model_config = {"from_attributes": True}


class FuelEfficiencyAlert(BaseModel):
    """Alert describing changes in fuel efficiency."""

    # Machine-readable identity so the client can render its own localised,
    # unit-aware copy. `title`/`message` are English prose with L/100km baked
    # in, which is wrong for an imperial account and untranslatable for
    # everyone — same defect as the spending-anomaly message (#131). They are
    # retained because removing response fields is a breaking API change.
    code: Literal["economy_dropping", "trend_declining", "insufficient_data"]
    #: Percent worse than baseline; only set for `economy_dropping`.
    percent: int | None = None
    title: str
    severity: Literal["info", "warning", "critical"] = "info"
    message: str
    recent_l_per_100km: Decimal | None = None
    baseline_l_per_100km: Decimal | None = None

    model_config = {"from_attributes": True}


class OwnershipStatistics(BaseModel):
    """At-a-glance ownership statistics (Overall / Fuel-Ups / Services & Expenses).

    Metric canonical, like the rest of analytics: distances in km, volumes in
    litres, money per km / per litre. The client converts to the reader's units.
    Money is in the account currency, like the rest of analytics. Insurance is
    accrued over each policy's elapsed days (cost to date), or, in the
    `statistics_as_paid` copy, counted in full for each billing period that has
    begun.
    """

    # Overall
    total_running_cost: Decimal = Field(default=Decimal("0.00"))  # all-in, no purchase
    purchase_price: Decimal | None = None
    sold_price: Decimal | None = None
    total_ownership_cost: Decimal | None = None  # all-in + purchase - sold
    days_owned: int | None = None
    km_driven: Decimal | None = None
    km_per_day: Decimal | None = None
    running_cost_per_day: Decimal | None = None
    running_cost_per_km: Decimal | None = None
    ownership_cost_per_day: Decimal | None = None
    ownership_cost_per_km: Decimal | None = None

    # Fuel-ups
    fuel_count: int = 0
    avg_l_per_100km: Decimal | None = None
    best_l_per_100km: Decimal | None = None
    worst_l_per_100km: Decimal | None = None
    recent_l_per_100km: Decimal | None = None
    avg_price_per_liter: Decimal | None = None
    min_price_per_liter: Decimal | None = None
    max_price_per_liter: Decimal | None = None
    last_price_per_liter: Decimal | None = None
    fuel_total_cost: Decimal = Field(default=Decimal("0.00"))
    fuel_total_liters: Decimal | None = None
    fuel_cost_per_km: Decimal | None = None
    fuel_cost_per_day: Decimal | None = None
    km_per_currency_unit: Decimal | None = None
    avg_cost_per_fillup: Decimal | None = None
    avg_liters_per_fillup: Decimal | None = None
    avg_km_per_fillup: Decimal | None = None
    avg_days_per_fillup: Decimal | None = None
    liters_per_day: Decimal | None = None

    # Services & expenses (everything that is not fuel)
    expenses_total_cost: Decimal = Field(default=Decimal("0.00"))
    expenses_cost_per_day: Decimal | None = None
    expenses_cost_per_km: Decimal | None = None

    model_config = {"from_attributes": True}


class VehicleAnalytics(BaseModel):
    """Complete vehicle analytics."""

    vin: str
    vehicle_name: str  # e.g., "2021 Honda Accord"
    vehicle_type: LenientVehicleType
    # Rides along so the page can scope itself without fetching the vehicle too.
    distance_unit: LenientDistanceUnit = Field(
        default=None,
        description=(
            "The unit this vehicle's odometer reads (km or mi); null follows the "
            "viewer's account. The analytics page shows the vehicle's distances in it."
        ),
    )

    # Cost Analysis
    cost_analysis: CostAnalysis
    cost_projection: CostProjection

    # Fuel Economy
    fuel_economy: FuelEconomyTrend
    fuel_alerts: list[FuelEfficiencyAlert] = []

    # Engine-Hours Economy (hours-usage-model Phase 7) — mirrors fuel_economy.
    # Always present; individual fields are null/empty for a pure-distance
    # vehicle rather than the whole object being omitted.
    hours_economy: HoursEconomyTrend

    # Hours accumulated over time (date, engine_hours) — the hours analog of
    # an odometer-over-time series. Empty for a pure-distance vehicle.
    hours_accumulated: list[HoursAccumulatedDataPoint] = []

    # Service History
    service_history: list[ServiceHistoryItem] = []

    # Maintenance Predictions
    predictions: list[MaintenancePrediction] = []

    # Summary Stats
    total_km_driven: Decimal | None = None
    average_km_per_month: Decimal | None = None
    days_owned: int | None = None

    # Ownership statistics block (motorized vehicles; None otherwise)
    statistics: OwnershipStatistics | None = None
    # Same block with insurance counted in full for each term that has started
    statistics_as_paid: OwnershipStatistics | None = None

    # Fifth Wheel / RV Specific (optional)
    propane_analysis: dict[str, Any] | None = None  # For fifth wheels with propane tracking
    spot_rental_analysis: dict[str, Any] | None = None  # For fifth wheels with spot rentals

    # DEF Specific (optional - diesel vehicles)
    def_analysis: dict[str, Any] | None = None

    model_config = {"from_attributes": True}


class GarageCostTotals(BaseModel):
    """Total costs across the garage."""

    total_garage_value: Decimal = Field(default=Decimal("0.00"))
    # Service category breakdowns
    total_maintenance: Decimal = Field(default=Decimal("0.00"))
    total_upgrades: Decimal = Field(default=Decimal("0.00"))
    total_inspection: Decimal = Field(default=Decimal("0.00"))
    total_collision: Decimal = Field(default=Decimal("0.00"))
    total_detailing: Decimal = Field(default=Decimal("0.00"))
    # Other costs
    total_fuel: Decimal = Field(default=Decimal("0.00"))
    total_def: Decimal = Field(default=Decimal("0.00"))
    total_insurance: Decimal = Field(default=Decimal("0.00"))
    total_taxes: Decimal = Field(default=Decimal("0.00"))
    total_financing: Decimal = Field(default=Decimal("0.00"))
    # Running costs = all five service categories + fuel + DEF. Same thing the
    # per-vehicle Total counts, so it's the sum of those.
    total_running_cost: Decimal = Field(default=Decimal("0.00"))

    model_config = {"from_attributes": True}


class GarageCostByCategory(BaseModel):
    """Cost breakdown by category across garage."""

    category: str
    amount: Decimal

    model_config = {"from_attributes": True}


class GarageVehicleCost(BaseModel):
    """Cost breakdown for a single vehicle in garage view."""

    vin: str
    name: str
    nickname: str
    purchase_price: Decimal = Field(default=Decimal("0.00"))
    # Service category breakdowns
    total_maintenance: Decimal = Field(default=Decimal("0.00"))
    total_upgrades: Decimal = Field(default=Decimal("0.00"))
    total_inspection: Decimal = Field(default=Decimal("0.00"))
    total_collision: Decimal = Field(default=Decimal("0.00"))
    total_detailing: Decimal = Field(default=Decimal("0.00"))
    # Other costs
    total_fuel: Decimal = Field(default=Decimal("0.00"))
    total_def: Decimal = Field(default=Decimal("0.00"))
    # This vehicle's share of the household's insurance, accrued to date. Shown
    # beside the running costs, not folded into them.
    total_insurance: Decimal = Field(default=Decimal("0.00"))
    # This vehicle's financing payments and fees. Shown beside the running
    # costs, not folded into them.
    total_financing: Decimal = Field(default=Decimal("0.00"))
    # Running costs = all service categories + fuel + DEF (excludes purchase price)
    total_cost: Decimal = Field(default=Decimal("0.00"))

    model_config = {"from_attributes": True}


class GarageMonthlyTrend(BaseModel):
    """Monthly spending trend across garage."""

    month: str
    service: Decimal = Field(default=Decimal("0.00"))
    fuel: Decimal = Field(default=Decimal("0.00"))
    def_cost: Decimal = Field(default=Decimal("0.00"))
    insurance: Decimal = Field(default=Decimal("0.00"))
    financing: Decimal = Field(default=Decimal("0.00"))
    # Service + fuel + DEF, the page's Total. Insurance and financing sit beside it.
    total: Decimal = Field(default=Decimal("0.00"))

    model_config = {"from_attributes": True}


class GarageAnalytics(BaseModel):
    """Complete garage-wide analytics."""

    total_costs: GarageCostTotals
    cost_breakdown_by_category: list[GarageCostByCategory] = []
    cost_by_vehicle: list[GarageVehicleCost] = []
    monthly_trends: list[GarageMonthlyTrend] = []
    vehicle_count: int = 0

    model_config = {"from_attributes": True}


# New analytics schemas


class VendorAnalysis(BaseModel):
    """Analysis of costs and services by vendor."""

    vendor_name: str
    total_spent: Decimal = Field(default=Decimal("0.00"))
    service_count: int = 0
    average_cost: Decimal = Field(default=Decimal("0.00"))
    service_types: list[str] = []
    last_service_date: date_type | None = None

    model_config = {"from_attributes": True}


class VendorAnalyticsSummary(BaseModel):
    """Summary of all vendor analytics for a vehicle."""

    vendors: list[VendorAnalysis] = []
    total_vendors: int = 0
    most_used_vendor: str | None = None
    highest_spending_vendor: str | None = None

    model_config = {"from_attributes": True}


class SeasonalAnalysis(BaseModel):
    """Analysis of spending patterns by season."""

    season: str  # "Winter", "Spring", "Summer", "Fall"
    total_cost: Decimal = Field(default=Decimal("0.00"))
    average_cost: Decimal = Field(default=Decimal("0.00"))
    service_count: int = 0
    variance_from_annual: Decimal = Field(default=Decimal("0.00"))  # Percentage
    common_services: list[str] = []

    model_config = {"from_attributes": True}


class SeasonalAnalyticsSummary(BaseModel):
    """Summary of seasonal analytics for a vehicle."""

    seasons: list[SeasonalAnalysis] = []
    highest_cost_season: str | None = None
    lowest_cost_season: str | None = None
    annual_average: Decimal = Field(default=Decimal("0.00"))

    model_config = {"from_attributes": True}


class CategoryChange(BaseModel):
    """Change in a specific category between periods."""

    category: str
    period1_value: Decimal = Field(default=Decimal("0.00"))
    period2_value: Decimal = Field(default=Decimal("0.00"))
    change_amount: Decimal = Field(default=Decimal("0.00"))
    change_percent: Decimal = Field(default=Decimal("0.00"))

    model_config = {"from_attributes": True}


class PeriodComparison(BaseModel):
    """Comparison between two time periods."""

    period1_label: str
    period2_label: str
    period1_start: date_type
    period1_end: date_type
    period2_start: date_type
    period2_end: date_type

    # Overall metrics
    period1_total_cost: Decimal = Field(default=Decimal("0.00"))
    period2_total_cost: Decimal = Field(default=Decimal("0.00"))
    cost_change_amount: Decimal = Field(default=Decimal("0.00"))
    cost_change_percent: Decimal = Field(default=Decimal("0.00"))

    # Service counts
    period1_service_count: int = 0
    period2_service_count: int = 0
    service_count_change: int = 0

    # Category breakdowns
    category_changes: list[CategoryChange] = []

    # Fuel economy (if applicable; lower L/100km is better)
    period1_avg_l_per_100km: Decimal | None = None
    period2_avg_l_per_100km: Decimal | None = None
    l_per_100km_change_percent: Decimal | None = None

    model_config = {"from_attributes": True}


class TireReadiness(BaseModel):
    """How many of a vehicle's live tires can answer each question.

    Retired tires are counted in none of these (B10). The three capabilities
    are INDEPENDENT and so are the four prompts: a tire can have a perfectly
    good distance and no projection, and telling that owner to add odometers to
    their tread readings would be advice about the wrong data.

    The prompts are what the readiness block is for. A page that only said
    "0 of 2" would be an apology; these say which number to go and write down.
    """

    #: Non-retired tires on this vehicle.
    total: int = 0
    #: Has two or more tread-bearing readings, so a trend line exists.
    can_trend: int = 0
    #: `wear_status` carries an actual figure (`projected` or the
    #: at-or-below-minimum safety case).
    can_project: int = 0
    #: `distance_status` is `complete`. A partial history counts as a prompt,
    #: not as an answer, even though it does report its measurable part. On an
    #: hours vehicle that's hours on the tire, hence usage.
    can_report_usage: int = 0
    #: Below `min_tread_mm` today. Surfaced as an action rather than a chart.
    under_minimum: int = 0

    #: Fewer than two tread-bearing readings, unless the tire already carries
    #: a wear figure regardless (a worn tire resolved by `at_or_below_minimum`
    #: needs no second reading to answer the question, and counting it here
    #: too would double it against `can_project`). One reading is a point.
    needs_second_reading: int = 0
    #: Two readings, but one of the newest pair carries no odometer (no hour
    #: meter on an hours vehicle).
    needs_reading_usage: int = 0
    #: `min_tread_mm` is null, so nothing can be projected against it. There is
    #: no 2.0 fallback: that is a column default applied at insert.
    needs_minimum_tread: int = 0
    #: Distance is blocked on a mount period's odometer bound. Excludes
    #: `spare_only` (a state, not a gap) and `odometer_rollback` (bad data,
    #: repaired by correcting a number rather than supplying one).
    needs_mount_odometer: int = 0


class TireAnalyticsSummary(BaseModel):
    """Tire wear and life for one vehicle.

    `tires` are the SAME `TireResponse` objects the tire card renders, computed
    once by `TireService`. Analytics deliberately adds no second serialisation
    of distance or wear: a copy that can disagree with the card is worse than
    no copy, and the tread trend is derivable from each tire's own readings,
    which are already on the wire.
    """

    readiness: TireReadiness = Field(default_factory=TireReadiness)
    #: Every tire, retired ones included. The retired ones carry `retired_on`
    #: and belong in the history blocks only.
    tires: list[TireResponse] = Field(default_factory=list)
    #: False when the vehicle has no `OdometerRecord` at all, which makes every
    #: OPEN mount period unbounded however complete its history is. Its own
    #: empty state, explained once rather than per tire.
    has_odometer_record: bool = False
    #: The axis every tire figure here runs on (#217).
    usage_axis: Literal["distance", "hours"] = "distance"
    #: False when the vehicle has no reading at all on `usage_axis`. The page reads this one.
    has_usage_record: bool = False
    #: Which readings the vehicle takes, as on the tire list. A trailer takes
    #: neither, and its tires can't always say so through their statuses.
    tracks_distance: bool = True
    tracks_hours: bool = False


class FuelBlendBand(BaseModel):
    """One ethanol band's full tanks, summed (metric canonical).

    A tank lands in the band of the blend it burned, which is the tank after
    the fill that started it, never the fill that closed it. The figures are
    None while the band has no tank.
    """

    #: Inclusive bounds, in percent ethanol.
    min_pct: int
    max_pct: int
    period_count: int
    distance_km: Decimal
    liters: Decimal
    #: Litres-weighted mean of the readings, rounded to 0.1.
    mean_ethanol_pct: Decimal | None
    l_per_100km: Decimal | None
    #: An estimate: the litres scaled to petrol's energy (AFDC figures, straight volume mix).
    energy_adjusted_l_per_100km: Decimal | None
    #: Tanks whose start stop and during fills all carry a cost and litres.
    priced_period_count: int
    #: Priced cost over priced distance only, unrounded.
    cost_per_km: Decimal | None


class FuelBlendSummary(BaseModel):
    """Fuel economy by ethanol blend for one vehicle, from the tank blend on its fill-ups.

    `show` is false for a trailer whatever it carries; otherwise it's true on a
    flex vehicle or once any fill-up has a reading. Towing and implausible
    tanks go in no band and count as `excluded`, as the vehicle average leaves
    them out.
    """

    show: bool
    is_flex: bool
    #: Fill-ups with a tank blend from 0 to 100. A stored figure outside that isn't one.
    reading_count: int
    #: Always all four bands, lowest first.
    bands: list[FuelBlendBand]
    untagged_no_reading: int
    #: Tanks whose start and during fills span more than one band.
    untagged_mixed: int
    excluded: int
