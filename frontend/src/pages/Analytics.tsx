/**
 * Analytics Page - Vehicle Reports and Analytics
 */

import { useState, useEffect, useCallback, useLayoutEffect, useRef, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { useParams, Link } from 'react-router-dom'
import { toast } from 'sonner'
import api from '../services/api'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import { useAccountUnitPreference, useUnitPreference } from '../hooks/useUnitPreference'
import { VehicleUnitScope, type VehicleDistanceUnit } from '../contexts/VehicleUnitScope'
import { useUnitFormat } from '../hooks/useUnitFormat'
import {
  costPerDistanceUnitLabel,
  formatAtPrecision,
  formatCostPerDistance,
  formatFuelRate,
  formatVolumePerDistance,
  fuelRateLabel,
  volumePerDistanceLabel,
} from '../utils/unitFormat'
import { NON_MOTORIZED_TYPES } from '../schemas/vehicle'
import { UnitFormatter } from '../utils/units'
import { withBase } from '../utils/basePath'
import { readCachedAnalytics, rememberAnalytics } from '../utils/analyticsCache'
import { useAuth } from '../contexts/AuthContext'
import {
  ArrowLeft,
  TrendingUp,
  TrendingDown,
  Minus,
  Fuel,
  Wrench,
  Calendar,
  BarChart3,
  PieChart,
  LineChart,
  AlertTriangle,
  HelpCircle,
  Droplets,
  Clock,
} from 'lucide-react'
import {
  LineChart as RechartsLineChart,
  Line,
  BarChart as RechartsBarChart,
  Bar,
  PieChart as RechartsPieChart,
  Pie,
  Cell,
  RadarChart,
  Radar,
  PolarGrid,
  PolarAngleAxis,
  PolarRadiusAxis,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
} from 'recharts'
import type { PieLabelRenderProps } from 'recharts'
import type {
  FuelAlertSeverity,
  MonthlyCostSummary,
  VehicleAnalytics,
  VendorAnalyticsSummary,
  SeasonalAnalyticsSummary,
  PeriodComparison,
  PropaneAnalysis,
  SpotRentalAnalysis,
  DEFAnalysis,
} from '../types/analytics'
import { keyForFilename, vinForDisplay } from '../utils/vehicleIdentifier'
import AdvancedStatistics from '../components/AdvancedStatistics'
import AnalyticsHelpModal from '../components/AnalyticsHelpModal'
import TireAnalyticsSection from '../components/TireAnalyticsSection'
import FuelBlendSection from '../components/FuelBlendSection'
import ServiceCategoryBreakdown from '../components/ServiceCategoryBreakdown'
import { CHART_AVG_LONG, CHART_AVG_SHORT, CHART_AXIS, CHART_GAP_BG, CHART_GAP_SURFACE, CHART_GRID, ChartTooltipBox, categoryColor, chartLegendText, chartNumberTick, chartSeries, pieLabelText } from '../components/charts/chartTheme'
import ExportMenu from '../components/ExportMenu'
import { Badge } from '../components/ui'
import { formatCurrencyZero as formatCurrency, RATE_DIGITS } from '../utils/formatUtils'
import { formatDateForDisplay } from '../utils/dateUtils'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import { useCurrencySymbol } from '../hooks/useCurrencySymbol'
import { useDateLocale } from '../hooks/useDateLocale'
import { useStatusAnnouncement } from '../hooks/useStatusAnnouncement'
import { useLatestRequest } from '../hooks/useLatestRequest'
import { formatDateForInput } from '@/utils/dateUtils'
import { getActiveDateLocale, getActiveDateOrder } from '@/constants/i18n'

/**
 * Backend prediction confidence -> translation key.
 *
 * Domain verified against `MaintenancePrediction.confidence` in
 * backend/app/schemas/analytics.py ("high" | "medium" | "low"). Keys are
 * explicit literals, never built by interpolation, so
 * scripts/validate-i18n-usage.ts can resolve them statically. Unmapped values
 * fall back to CONFIDENCE_FALLBACK_KEY rather than rendering blank.
 */
const CONFIDENCE_LEVEL_KEYS: Record<string, string> = {
  high: 'confidenceLevels.high',
  medium: 'confidenceLevels.medium',
  low: 'confidenceLevels.low',
}
const CONFIDENCE_FALLBACK_KEY = 'confidenceLevels.unknown'

type AnomalyRange = '3m' | '6m' | '12m' | 'ytd' | 'all' | 'custom'

/** The window the page opens on, and the only one written to the offline cache. */
const DEFAULT_ANOMALY_RANGE: AnomalyRange = '12m'
/** Its label, for the offline banner when a cached copy stands in for another window. */
const DEFAULT_ANOMALY_RANGE_LABEL = 'vehicle.anomalyRange12m'

/**
 * A month with only financing has no running-cost records. The cost trend line and its
 * rolling averages skip it, the same way the backend's rolling averages do.
 */
const hasRunningCostActivity = (m: MonthlyCostSummary): boolean =>
  m.service_count + m.fuel_count + m.def_count + m.spot_rental_count > 0

/** The odometer unit one vehicle's analytics came back with. */
interface DistanceUnitReport {
  vin: string
  unit: VehicleDistanceUnit
}

/**
 * Scopes the page to the vehicle's odometer unit (#172), read off the analytics
 * response so the page loads once behind one spinner.
 */
export default function Analytics(): ReactElement {
  const { vin } = useParams<{ vin: string }>()
  const [scope, setScope] = useState<DistanceUnitReport | null>(null)
  // A late answer for the vehicle we just left must not set this one's unit.
  // A layout effect, so it's current before the child's fetch effect can answer.
  const vinRef = useRef(vin)
  useLayoutEffect(() => {
    vinRef.current = vin
  }, [vin])
  const report = useCallback((next: DistanceUnitReport): void => {
    setScope((prev) => (next.vin === vinRef.current ? next : prev))
  }, [])

  return (
    <VehicleUnitScope distanceUnit={scope && scope.vin === vin ? scope.unit : undefined}>
      {/* key remounts per vehicle, so no analytics, vendor or comparison state leaks across. */}
      <AnalyticsContent key={vin} onDistanceUnit={report} />
    </VehicleUnitScope>
  )
}

function AnalyticsContent({
  onDistanceUnit,
}: {
  onDistanceUnit: (report: DistanceUnitReport) => void
}): ReactElement {
  const { t } = useTranslation('analytics')
  const { vin } = useParams<{ vin: string }>()
  // ★ No `system` here any more. The last two consumers were
  // `UnitFormatter.getCostPerDistanceLabel(system)` and its formatter, which
  // decided a DISTANCE on a binary collapsed from VOLUME; both now read
  // `units.distance` through `utils/unitFormat.ts`.
  const { showBoth, units } = useUnitPreference()
  // Rates with a distance underneath stay in the ACCOUNT's units (#172 D3),
  // like fuel economy: the vehicle's odometer unit covers its distances and
  // speeds, not its cost or DEF per distance. Label and number share this set.
  const { units: accountUnits } = useAccountUnitPreference()
  const u = useUnitFormat()
  const { currencyCode, locale } = useCurrencyPreference()
  const currencySymbol = useCurrencySymbol()
  const dateLocale = useDateLocale()
  // Whose copies these are: the context's, so it never disagrees with a late answer's check (#332).
  const { offlineOwner: cacheOwner } = useAuth()
  const [analytics, setAnalytics] = useState<VehicleAnalytics | null>(null)
  const [vendorAnalytics, setVendorAnalytics] = useState<VendorAnalyticsSummary | null>(null)
  const [seasonalAnalytics, setSeasonalAnalytics] = useState<SeasonalAnalyticsSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [fromCache, setFromCache] = useState(false)

  // Period comparison state
  const [showComparison, setShowComparison] = useState(false)
  const [period1Start, setPeriod1Start] = useState('')
  const [period1End, setPeriod1End] = useState('')
  const [period2Start, setPeriod2Start] = useState('')
  const [period2End, setPeriod2End] = useState('')
  const [comparisonData, setComparisonData] = useState<PeriodComparison | null>(null)
  const [comparisonLoading, setComparisonLoading] = useState(false)

  // Spending anomalies window (#130) — default 12 months
  const [anomalyRange, setAnomalyRange] = useState<AnomalyRange>(DEFAULT_ANOMALY_RANGE)
  const [anomalyStart, setAnomalyStart] = useState('')
  const [anomalyEnd, setAnomalyEnd] = useState('')

  // Help modal state
  const [showHelpModal, setShowHelpModal] = useState(false)

  // Check if vehicle is motorized (not a trailer, fifth wheel, or travel trailer).
  // A null type is one the app doesn't know, which counts as motorized.
  const isMotorized = analytics != null && (
    analytics.vehicle_type == null ||
    !(NON_MOTORIZED_TYPES as readonly string[]).includes(analytics.vehicle_type)
  )

  // Check if vehicle is a fifth wheel, travel trailer, or RV (for propane and spot rental tracking)
  const hasPropane = analytics?.vehicle_type &&
    ['RV', 'FifthWheel', 'TravelTrailer'].includes(analytics.vehicle_type)

  // Only the newest analytics request gets to touch state, so a slow answer for
  // an older window can't land on top of a newer one.
  const latestAnalytics = useLatestRequest()

  const fetchAnalytics = useCallback(async () => {
    if (!vin) return

    // One cache entry per account and vehicle, not per (vehicle, range, start,
    // end). The per-window key wrote a fresh multi-KB blob on every keystroke in
    // a date input and never evicted any of them. This cache exists for the
    // offline fallback below, so the default window is the only one worth keeping.
    const isDefaultWindow = anomalyRange === DEFAULT_ANOMALY_RANGE
    const isLatest = latestAnalytics.begin()

    try {
      setLoading(true)
      setError(null)
      // fromCache stays put: the cached copy is still on screen until an answer replaces it.
      const params: Record<string, string> = { anomaly_range: anomalyRange }
      if (anomalyRange === 'custom') {
        if (anomalyStart) params.anomaly_start = anomalyStart
        if (anomalyEnd) params.anomaly_end = anomalyEnd
      }
      const response = await api.get(`/analytics/vehicles/${vin}`, { params })
      if (!isLatest()) return
      const data: VehicleAnalytics = response.data
      setAnalytics(data)
      setFromCache(false)
      onDistanceUnit({ vin, unit: data.distance_unit ?? null })
      if (isDefaultWindow) rememberAnalytics(cacheOwner, vin, data)
      setError(null)
    } catch (error) {
      if (!isLatest()) return
      if (!navigator.onLine) {
        // Junk in storage reads as no copy, so it lands on the error panel.
        const cached = readCachedAnalytics(cacheOwner, vin)
        if (cached) {
          setAnalytics(cached)
          // A copy cached before distance_unit rode along has none: account units.
          onDistanceUnit({ vin, unit: cached.distance_unit ?? null })
          // The banner says it's cached. Setting error here hid the whole snapshot
          // behind the error panel.
          setFromCache(true)
          setLoading(false)
          return
        }
      }
      setError(getActionErrorMessage(error, t('vehicle.loadAction')))
    } finally {
      // A stale request leaves loading to the newest one.
      if (isLatest()) setLoading(false)
    }
  }, [vin, t, anomalyRange, anomalyStart, anomalyEnd, onDistanceUnit, cacheOwner, latestAnalytics])

  useEffect(() => {
    fetchAnalytics()
    // Leaving the page or the window makes whatever's still out stale. Without
    // this, A then B then A let the first A's late answer set A's unit and cache.
    return () => {
      latestAnalytics.dropAll()
    }
  }, [fetchAnalytics, latestAnalytics])

  const fetchVendorAnalytics = useCallback(async () => {
    if (!vin) return

    try {
      const response = await api.get(`/analytics/vehicles/${vin}/vendors`)
      setVendorAnalytics(response.data)
    } catch (error) {
      console.error('Failed to fetch vendor analytics:', error)
    }
  }, [vin])

  const fetchSeasonalAnalytics = useCallback(async () => {
    if (!vin) return

    try {
      const response = await api.get(`/analytics/vehicles/${vin}/seasonal`)
      setSeasonalAnalytics(response.data)
    } catch (error) {
      console.error('Failed to fetch seasonal analytics:', error)
    }
  }, [vin])

  useEffect(() => {
    if (vin) {
      fetchVendorAnalytics()
      fetchSeasonalAnalytics()
    }
  }, [vin, fetchVendorAnalytics, fetchSeasonalAnalytics])

  const handleCompare = async () => {
    if (!vin || !period1Start || !period1End || !period2Start || !period2End) {
      toast.error(t('vehicle.fillAllDates'))
      return
    }

    try {
      setComparisonLoading(true)
      const params = new URLSearchParams({
        period1_start: period1Start,
        period1_end: period1End,
        period2_start: period2Start,
        period2_end: period2End,
      })
      const response = await api.get(`/analytics/vehicles/${vin}/compare?${params}`)
      setComparisonData(response.data)
    } catch (error) {
      console.error('Failed to fetch comparison data:', error)
      toast.error(t('vehicle.comparisonFailed'))
    } finally {
      setComparisonLoading(false)
    }
  }

  const exportToCSV = () => {
    if (!analytics) return

    const rows = []

    // Header
    rows.push(['MyGarage Analytics Export'])
    rows.push(['Vehicle:', analytics.vehicle_name])
    if (vinForDisplay(analytics.vin)) rows.push(['VIN:', analytics.vin])
    rows.push(['Export Date:', new Date().toLocaleDateString(getActiveDateLocale())])
    rows.push([]) // Empty row

    // Cost Analysis Summary
    rows.push(['Cost Analysis Summary'])
    rows.push(['Total Cost', formatCurrency(cost_analysis.total_cost, { currencyCode, locale })])
    rows.push(['Average Monthly Cost', formatCurrency(cost_analysis.average_monthly_cost, { currencyCode, locale })])
    rows.push(['Months Tracked', cost_analysis.months_tracked.toString()])
    rows.push(['Service Count', cost_analysis.service_count.toString()])
    rows.push(['Fuel Count', cost_analysis.fuel_count.toString()])
    rows.push(['Total Financing', formatCurrency(cost_analysis.total_financing_cost, { currencyCode, locale })])
    if (cost_analysis.cost_per_km) {
      rows.push([
        t('vehicle.costPerDistance', { unit: costPerDistanceUnitLabel(accountUnits) }),
        formatCostPerDistance(accountUnits, parseFloat(String(cost_analysis.cost_per_km)), currencyCode, locale),
      ])
    }
    rows.push([]) // Empty row

    // Rolling Averages
    if (cost_analysis.rolling_avg_3m || cost_analysis.rolling_avg_6m || cost_analysis.rolling_avg_12m) {
      rows.push(['Rolling Averages'])
      if (cost_analysis.rolling_avg_3m) rows.push(['3-Month', formatCurrency(cost_analysis.rolling_avg_3m, { currencyCode, locale })])
      if (cost_analysis.rolling_avg_6m) rows.push(['6-Month', formatCurrency(cost_analysis.rolling_avg_6m, { currencyCode, locale })])
      if (cost_analysis.rolling_avg_12m) rows.push(['12-Month', formatCurrency(cost_analysis.rolling_avg_12m, { currencyCode, locale })])
      rows.push(['Trend Direction', cost_analysis.trend_direction])
      rows.push([]) // Empty row
    }

    // Monthly Breakdown
    rows.push(['Monthly Breakdown'])
    rows.push(['Month', 'Year', 'Service Cost', 'Fuel Cost', 'DEF Cost', 'Financing Cost', 'Total Cost', 'Service Count', 'Fuel Count', 'DEF Count', 'Financing Count'])
    cost_analysis.monthly_breakdown.forEach(month => {
      rows.push([
        month.month_name,
        month.year.toString(),
        month.total_service_cost,
        month.total_fuel_cost,
        month.total_def_cost,
        month.total_financing_cost,
        month.total_cost,
        month.service_count.toString(),
        month.fuel_count.toString(),
        month.def_count.toString(),
        month.financing_count.toString(),
      ])
    })
    rows.push([]) // Empty row

    // Service Type Breakdown
    if (cost_analysis.service_type_breakdown.length > 0) {
      rows.push(['Service Type Breakdown'])
      rows.push(['Service Type', 'Total Cost', 'Count', 'Average Cost'])
      cost_analysis.service_type_breakdown.forEach(service => {
        rows.push([
          service.service_type,
          service.total_cost,
          service.count.toString(),
          service.average_cost,
        ])
      })
      rows.push([]) // Empty row
    }

    // Vendor Analysis
    if (vendorAnalytics && vendorAnalytics.vendors.length > 0) {
      rows.push(['Vendor Analysis'])
      rows.push(['Total Vendors', vendorAnalytics.total_vendors.toString()])
      if (vendorAnalytics.most_used_vendor) rows.push(['Most Used Vendor', vendorAnalytics.most_used_vendor])
      if (vendorAnalytics.highest_spending_vendor) rows.push(['Highest Spending Vendor', vendorAnalytics.highest_spending_vendor])
      rows.push([]) // Empty row
      rows.push(['Vendor Name', 'Total Spent', 'Service Count', 'Average Cost', 'Service Types', 'Last Service Date'])
      vendorAnalytics.vendors.forEach(vendor => {
        rows.push([
          vendor.vendor_name,
          vendor.total_spent,
          vendor.service_count.toString(),
          vendor.average_cost,
          vendor.service_types.join(', '),
          vendor.last_service_date || 'N/A',
        ])
      })
      rows.push([]) // Empty row
    }

    // Seasonal Analysis
    if (seasonalAnalytics && seasonalAnalytics.seasons.length > 0) {
      rows.push(['Seasonal Analysis'])
      rows.push(['Annual Average', formatCurrency(seasonalAnalytics.annual_average, { currencyCode, locale })])
      if (seasonalAnalytics.highest_cost_season) rows.push(['Highest Cost Season', seasonalAnalytics.highest_cost_season])
      if (seasonalAnalytics.lowest_cost_season) rows.push(['Lowest Cost Season', seasonalAnalytics.lowest_cost_season])
      rows.push([]) // Empty row
      rows.push(['Season', 'Total Cost', 'Average Cost', 'Service Count', 'Variance from Annual', 'Common Services'])
      seasonalAnalytics.seasons.forEach(season => {
        rows.push([
          season.season,
          season.total_cost,
          season.average_cost,
          season.service_count.toString(),
          season.variance_from_annual + '%',
          season.common_services.join(', '),
        ])
      })
    }

    // Convert to CSV string
    const csvContent = rows.map(row =>
      row.map(cell => `"${cell.toString().replace(/"/g, '""')}"`).join(',')
    ).join('\n')

    // Create download
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' })
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `mygarage-analytics-${keyForFilename(analytics.vin)}-${formatDateForInput()}.csv`
    link.click()
  }

  const formatDate = (dateString: string | null): string => {
    if (!dateString) return t('vehicle.notAvailable')
    return formatDateForDisplay(dateString, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    }, dateLocale)
  }

  /**
   * "2025-08" (AnomalyAlert.month) -> a localised "August 2025". Anchored on
   * day 1 so the bare year-month parses; formatDateForDisplay wants a full
   * date. Falls back to the raw string if the shape is ever something else.
   */
  const formatMonthLabel = (month: string): string => {
    if (!/^\d{4}-\d{2}$/.test(month)) return month
    return formatDateForDisplay(`${month}-01`, { year: 'numeric', month: 'long' }, dateLocale)
  }

  const getTrendIcon = (trend: string) => {
    switch (trend) {
      case 'improving':
        return <TrendingUp className="w-5 h-5 text-green-500" />
      case 'declining':
        return <TrendingDown className="w-5 h-5 text-red-500" />
      default:
        return <Minus className="w-5 h-5 text-yellow-500" />
    }
  }

  const getConfidenceBadge = (confidence: string) => {
    const label = t(CONFIDENCE_LEVEL_KEYS[confidence] ?? CONFIDENCE_FALLBACK_KEY)
    // high/medium keep the prototype's raw Tailwind colours (out of scope
    // for P1 Task 25 — swept in the P12 raw-palette purge). low and any
    // unrecognised value re-point the deleted .badge-neutral rule onto
    // <Badge>, matching the old `|| colors.low` fallback.
    const colors = {
      high: 'bg-green-100 text-green-800 border-green-300',
      medium: 'bg-yellow-100 text-yellow-800 border-yellow-300',
    }
    if (confidence === 'high' || confidence === 'medium') {
      return (
        <span className={`px-2 py-1 text-xs font-medium uppercase rounded border ${colors[confidence]}`}>
          {label}
        </span>
      )
    }
    return <Badge className="uppercase">{label}</Badge>
  }

  // Only the first load (and a vehicle switch, which remounts) gets the full-page
  // spinner. A window change keeps the page up and shows loading on its own card.
  const fullPageLoading = loading && !analytics
  // That spinner is up from the first render, so it says so through the app's
  // status region; one that mounts with its text often isn't read out.
  useStatusAnnouncement(fullPageLoading ? t('vehicle.loadingAria') : null)
  if (fullPageLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen">
        <div className="w-12 h-12 border-4 border-primary border-t-transparent rounded-full animate-spin" />
        <span className="sr-only">{t('vehicle.loading')}</span>
      </div>
    )
  }

  if (error || !analytics) {
    return (
      <div className="container mx-auto px-4 py-8">
        <div className="bg-danger/10 border border-danger rounded-lg p-6 text-center">
          <p className="text-danger mb-4">{error || t('vehicle.notFound')}</p>
          <Link
            to={`/vehicles/${vin}`}
            className="inline-flex items-center space-x-2 px-4 py-2 bg-garage-surface border border-garage-border rounded-lg hover:bg-garage-bg transition-colors"
          >
            <ArrowLeft className="w-4 h-4" />
            <span>{t('vehicle.backToVehicle')}</span>
          </Link>
        </div>
      </div>
    )
  }

  const { cost_analysis, cost_projection, fuel_economy, fuel_alerts, service_history, predictions, hours_economy, hours_accumulated } = analytics

  const hasFinancing = parseFloat(cost_analysis.total_financing_cost) > 0
  const runningCostMonths = cost_analysis.monthly_breakdown.filter(hasRunningCostActivity)

  // Type-cast unstructured analysis fields (generated schema types them as { [key: string]: unknown })
  const propane = analytics.propane_analysis as PropaneAnalysis | null | undefined
  const spotRental = analytics.spot_rental_analysis as SpotRentalAnalysis | null | undefined
  const defAnalysis = analytics.def_analysis as DEFAnalysis | null | undefined

  return (
    <div className="container mx-auto px-4 py-8 max-w-7xl">
      {/* Header */}
      <div className="mb-6">
        <Link
          to={`/vehicles/${vin}`}
          className="inline-flex items-center space-x-2 text-(--accent-fg) hover:underline mb-4"
        >
          <ArrowLeft className="w-4 h-4" />
          <span>{t('vehicle.backToVehicle')}</span>
        </Link>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-3xl font-bold text-garage-text mb-2">
              {t('vehicle.title')}
            </h1>
            <p className="text-garage-text-muted">{analytics.vehicle_name}</p>
          </div>
          <div className="flex gap-2">
            <button
              onClick={() => setShowHelpModal(true)}
              className="px-4 py-2 bg-garage-surface border border-garage-border text-garage-text rounded-lg hover:bg-garage-surface-light transition-colors flex items-center gap-2"
            >
              <HelpCircle className="w-4 h-4" />
              {t('vehicle.help')}
            </button>
            <ExportMenu
              onExportCSV={exportToCSV}
              onExportPDF={() => {
                const params = new URLSearchParams({ currency_code: currencyCode, locale, date_format: getActiveDateOrder() })
                window.open(withBase(`/api/analytics/vehicles/${vin}/export?${params.toString()}`), '_blank')
              }}
            />
          </div>
        </div>
        {fromCache && (
          <div className="mt-2 inline-flex items-center gap-2 text-xs text-amber-500">
            <AlertTriangle className="w-4 h-4" />
            {/* Only the default window is ever cached, so say so when another one is picked. */}
            <span>
              {anomalyRange === DEFAULT_ANOMALY_RANGE
                ? t('vehicle.offlineCached')
                : t('vehicle.offlineCachedRange', { range: t(DEFAULT_ANOMALY_RANGE_LABEL) })}
            </span>
          </div>
        )}
      </div>

      {/* Cost Projection & Fuel Alerts */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-8">
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
          <div className="mb-4">
            <h3 className="text-lg font-semibold text-garage-text">{t('vehicle.costProjection')}</h3>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div>
              <p className="text-xs text-garage-text-muted">{t('vehicle.monthlyAvg')}</p>
              <p className="text-xl font-semibold text-garage-text">{formatCurrency(cost_projection.monthly_average, { currencyCode, locale })}</p>
            </div>
            <div>
              <p className="text-xs text-garage-text-muted">{t('vehicle.next6Months')}</p>
              <p className="text-xl font-semibold text-garage-text">{formatCurrency(cost_projection.six_month_projection, { currencyCode, locale })}</p>
            </div>
            <div>
              <p className="text-xs text-garage-text-muted">{t('vehicle.next12Months')}</p>
              <p className="text-xl font-semibold text-garage-text">{formatCurrency(cost_projection.twelve_month_projection, { currencyCode, locale })}</p>
            </div>
          </div>
          <p className="text-xs text-garage-text-muted mt-4">{cost_projection.assumptions}</p>
        </div>

        {isMotorized && (
          <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-lg font-semibold text-garage-text">{t('vehicle.fuelEfficiencyAlerts')}</h3>
              <Fuel className="w-5 h-5 text-garage-text-muted" />
            </div>
            {(!fuel_alerts || fuel_alerts.length === 0) && (
              <p className="text-sm text-garage-text-muted">{t('vehicle.noFuelConcerns')}</p>
            )}
            <div className="space-y-3">
              {fuel_alerts?.map((alert, idx) => (
                <div
                  key={`${alert.title}-${idx}`}
                  className={`border rounded-lg p-4 ${getAlertStyles(alert.severity)}`}
                >
                  <div className="flex items-center justify-between mb-1">
                    {/* Composed here, not taken from `alert.title`/`alert.message`
                        (#131's defect, one card over): the backend writes those as
                        English prose with "L/100km" baked in, so an imperial
                        account saw metric units on a page where everything else
                        respects their setting, and no locale could translate
                        them. `code` identifies the alert; the figures below are
                        already unit-formatted. */}
                    <p className="text-sm font-semibold">
                      {t(`vehicle.fuelAlert.${alert.code}.title`, { defaultValue: alert.title })}
                    </p>
                    <span className="text-xs uppercase tracking-wide">
                      {t(`vehicle.severity.${alert.severity}`, { defaultValue: alert.severity })}
                    </span>
                  </div>
                  <p className="text-sm">
                    {t(`vehicle.fuelAlert.${alert.code}.body`, {
                      percent: alert.percent ?? 0,
                      defaultValue: alert.message,
                    })}
                  </p>
                  {(alert.recent_l_per_100km || alert.baseline_l_per_100km) && (
                    <p className="text-xs mt-2">
                      {t('vehicle.recentBaseline', {
                        recent: alert.recent_l_per_100km ? u.consumption.format(parseFloat(alert.recent_l_per_100km)) : '—',
                        baseline: alert.baseline_l_per_100km ? u.consumption.format(parseFloat(alert.baseline_l_per_100km)) : '—',
                      })}
                    </p>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Spending Anomaly Alerts */}
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between mb-4">
            <div className="flex items-center gap-2">
              <h3 className="text-lg font-semibold text-garage-text">{t('vehicle.spendingAnomalies')}</h3>
              <AlertTriangle className="w-5 h-5 text-garage-text-muted" />
              {/* Always mounted, so the loading line lands in a live region that's
                  already there. Some screen readers skip one that mounts with its text. */}
              <div role="status" className="flex items-center">
                {loading && (
                  <>
                    <div className="w-4 h-4 border-2 border-primary border-t-transparent rounded-full animate-spin" aria-hidden="true" />
                    <span className="sr-only">{t('vehicle.loading')}</span>
                  </>
                )}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor="anomaly-range" className="text-sm text-garage-text-muted">
                {t('vehicle.anomalyRange')}
              </label>
              <select
                id="anomaly-range"
                value={anomalyRange}
                onChange={(e) =>
                  setAnomalyRange(e.target.value as typeof anomalyRange)
                }
                className="px-2 py-1.5 bg-garage-bg border border-garage-border rounded-lg text-sm text-garage-text"
              >
                <option value="3m">{t('vehicle.anomalyRange3m')}</option>
                <option value="6m">{t('vehicle.anomalyRange6m')}</option>
                <option value="12m">{t('vehicle.anomalyRange12m')}</option>
                <option value="ytd">{t('vehicle.anomalyRangeYtd')}</option>
                <option value="all">{t('vehicle.anomalyRangeAll')}</option>
                <option value="custom">{t('vehicle.anomalyRangeCustom')}</option>
              </select>
            </div>
          </div>
          {anomalyRange === 'custom' && (
            <div className="flex flex-wrap gap-3 mb-4">
              <div>
                <label htmlFor="anomaly-start" className="block text-xs text-garage-text-muted mb-1">
                  {t('vehicle.anomalyStart')}
                </label>
                <input
                  id="anomaly-start"
                  type="date"
                  value={anomalyStart}
                  onChange={(e) => setAnomalyStart(e.target.value)}
                  className="px-2 py-1.5 bg-garage-bg border border-garage-border rounded-lg text-sm text-garage-text"
                />
              </div>
              <div>
                <label htmlFor="anomaly-end" className="block text-xs text-garage-text-muted mb-1">
                  {t('vehicle.anomalyEnd')}
                </label>
                <input
                  id="anomaly-end"
                  type="date"
                  value={anomalyEnd}
                  onChange={(e) => setAnomalyEnd(e.target.value)}
                  className="px-2 py-1.5 bg-garage-bg border border-garage-border rounded-lg text-sm text-garage-text"
                />
              </div>
            </div>
          )}
          {/* Only the list is busy. The spinner's status sits outside it, or a
              screen reader could hold it back until the list is done. */}
          <div className="space-y-3" aria-busy={loading}>
            {(!cost_analysis.anomalies || cost_analysis.anomalies.length === 0) && (
              <p className="text-sm text-garage-text-muted">{t('vehicle.noAnomalies')}</p>
            )}
            {cost_analysis.anomalies?.map((alert, idx) => (
              <div
                key={`${alert.month}-${idx}`}
                className={`border rounded-lg p-4 ${
                  alert.severity === 'critical'
                    ? 'bg-red-50 border-red-300 text-red-900'
                    : 'bg-yellow-50 border-yellow-300 text-yellow-900'
                }`}
              >
                <div className="flex items-center justify-between mb-1">
                  <p className="text-sm font-semibold">{formatMonthLabel(alert.month)}</p>
                  <span className="text-xs uppercase tracking-wide">
                    {t(`vehicle.severity.${alert.severity}`, { defaultValue: alert.severity })}
                  </span>
                </div>
                {/* Built here, not from `alert.message` (#131). That sentence is
                    English only and deprecated in the API, and every number it
                    needs is on the payload. It also replaces the old
                    `anomalyStats` line, which said the same three numbers again. */}
                <p className="text-sm">
                  {t(
                    parseFloat(alert.deviation_percent) >= 0
                      ? 'vehicle.anomalyAbove'
                      : 'vehicle.anomalyBelow',
                    {
                      spent: formatCurrency(alert.amount, { currencyCode, locale }),
                      avg: formatCurrency(alert.baseline, { currencyCode, locale }),
                      deviation: formatAtPrecision(Math.abs(parseFloat(alert.deviation_percent)), 1),
                    },
                  )}
                </p>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Summary Stats */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6 mb-8">
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
          <div className="mb-2">
            <h3 className="text-sm font-medium text-garage-text-muted">{t('vehicle.totalCost')}</h3>
          </div>
          <p className="text-2xl font-bold text-garage-text">
            {formatCurrency(cost_analysis.total_cost, { currencyCode, locale })}
          </p>
          <p className="text-xs text-garage-text-muted mt-1">
            {t('vehicle.monthsTracked', { count: cost_analysis.months_tracked })}
          </p>
        </div>

        <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
          <div className="flex items-center justify-between mb-2">
            <h3 className="text-sm font-medium text-garage-text-muted">{t('vehicle.avgMonthly')}</h3>
            <BarChart3 className="w-5 h-5 text-garage-text-muted" />
          </div>
          <p className="text-2xl font-bold text-garage-text">
            {formatCurrency(cost_analysis.average_monthly_cost, { currencyCode, locale })}
          </p>
          <p className="text-xs text-garage-text-muted mt-1">
            {t('vehicle.recordsCount', { count: cost_analysis.service_count + cost_analysis.fuel_count })}
          </p>
        </div>

        {isMotorized && (
          <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-sm font-medium text-garage-text-muted">{t('vehicle.avgFuelEconomy')}</h3>
              <Fuel className="w-5 h-5 text-garage-text-muted" />
            </div>
            <p className="text-2xl font-bold text-garage-text">
              {fuel_economy.average_l_per_100km ? u.consumption.format(parseFloat(fuel_economy.average_l_per_100km)) : t('vehicle.notAvailable')}
            </p>
            <div className="flex items-center gap-2 mt-1">
              {getTrendIcon(fuel_economy.trend)}
              <p className="text-xs text-garage-text-muted capitalize">{fuel_economy.trend}</p>
            </div>
          </div>
        )}

        {isMotorized && (
          <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-sm font-medium text-garage-text-muted">{t('vehicle.costPerDistance', { unit: costPerDistanceUnitLabel(accountUnits) })}</h3>
              <LineChart className="w-5 h-5 text-garage-text-muted" />
            </div>
            <p className="text-2xl font-bold text-garage-text">
              {cost_analysis.cost_per_km ? formatCostPerDistance(accountUnits, parseFloat(String(cost_analysis.cost_per_km)), currencyCode, locale) : t('vehicle.notAvailable')}
            </p>
            {analytics.total_km_driven && (
              <p className="text-xs text-garage-text-muted mt-1">
                {t('vehicle.distanceDriven', { distance: u.distance.format(parseFloat(String(analytics.total_km_driven))) })}
              </p>
            )}
          </div>
        )}
      </div>

      {/* Rolling Averages & Trends */}
      {(cost_analysis.rolling_avg_3m || cost_analysis.rolling_avg_6m || cost_analysis.rolling_avg_12m) && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <TrendingUp className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.spendingTrends')}</h2>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {cost_analysis.rolling_avg_3m && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">
                  {t('vehicle.rollingAvg3Title')}
                </h3>
                <p className="text-2xl font-bold text-garage-text">
                  {formatCurrency(cost_analysis.rolling_avg_3m, { currencyCode, locale })}
                </p>
                <p className="text-xs text-garage-text-muted mt-1">
                  {t('vehicle.rollingAvg3Desc')}
                </p>
              </div>
            )}

            {cost_analysis.rolling_avg_6m && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">
                  {t('vehicle.rollingAvg6Title')}
                </h3>
                <p className="text-2xl font-bold text-garage-text">
                  {formatCurrency(cost_analysis.rolling_avg_6m, { currencyCode, locale })}
                </p>
                <p className="text-xs text-garage-text-muted mt-1">
                  {t('vehicle.rollingAvg6Desc')}
                </p>
              </div>
            )}

            {cost_analysis.rolling_avg_12m && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">
                  {t('vehicle.rollingAvg12Title')}
                </h3>
                <p className="text-2xl font-bold text-garage-text">
                  {formatCurrency(cost_analysis.rolling_avg_12m, { currencyCode, locale })}
                </p>
                <p className="text-xs text-garage-text-muted mt-1">
                  {t('vehicle.rollingAvg12Desc')}
                </p>
              </div>
            )}
          </div>

          <div className="mt-4 p-4 bg-garage-bg border border-garage-border rounded-lg">
            <div className="flex items-center gap-3">
              <div className="flex items-center gap-2">
                {cost_analysis.trend_direction === 'increasing' && (
                  <>
                    <TrendingUp className="w-5 h-5 text-danger" />
                    <span className="font-medium text-danger">{t('vehicle.trendIncreasing')}</span>
                  </>
                )}
                {cost_analysis.trend_direction === 'decreasing' && (
                  <>
                    <TrendingDown className="w-5 h-5 text-success" />
                    <span className="font-medium text-success">{t('vehicle.trendDecreasing')}</span>
                  </>
                )}
                {cost_analysis.trend_direction === 'stable' && (
                  <>
                    <Minus className="w-5 h-5 text-garage-text-muted" />
                    <span className="font-medium text-garage-text-muted">{t('vehicle.trendStable')}</span>
                  </>
                )}
              </div>
              <p className="text-sm text-garage-text-muted">
                {cost_analysis.trend_direction === 'increasing' && t('vehicle.trendIncreasingDesc')}
                {cost_analysis.trend_direction === 'decreasing' && t('vehicle.trendDecreasingDesc')}
                {cost_analysis.trend_direction === 'stable' && t('vehicle.trendStableDesc')}
              </p>
            </div>
          </div>
        </div>
      )}

      {/* Trend Line with Rolling Averages Overlay */}
      {runningCostMonths.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <LineChart className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.costTrendsTitle')}</h2>
          </div>

          <div className="bg-garage-bg rounded-lg p-4">
            <ResponsiveContainer width="100%" height={350}>
              <RechartsLineChart
                data={runningCostMonths.slice(-12).map((month, idx, arr) => {
                  // Calculate 3-month rolling average
                  const start3m = Math.max(0, idx - 2)
                  const slice3m = arr.slice(start3m, idx + 1)
                  const avg3m = slice3m.length > 0
                    ? slice3m.reduce((sum, m) => sum + parseFloat(m.total_cost), 0) / slice3m.length
                    : null

                  // Calculate 6-month rolling average
                  const start6m = Math.max(0, idx - 5)
                  const slice6m = arr.slice(start6m, idx + 1)
                  const avg6m = slice6m.length > 0
                    ? slice6m.reduce((sum, m) => sum + parseFloat(m.total_cost), 0) / slice6m.length
                    : null

                  return {
                    month: `${month.month_name.slice(0, 3)} ${month.year}`,
                    actualCost: parseFloat(month.total_cost),
                    rollingAvg3m: avg3m,
                    rollingAvg6m: avg6m,
                  }
                })}
                margin={{ top: 5, right: 20, left: 10, bottom: 5 }}
              >
                <CartesianGrid stroke={CHART_GRID} />
                <XAxis
                  dataKey="month"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                  angle={-45}
                  textAnchor="end"
                  height={80}
                />
                <YAxis
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: t('vehicle.costAxis', { currency: currencySymbol }), angle: -90, position: 'insideLeft', fill: CHART_AXIS }}
                />
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={(tooltipProps) => {
                    const { active, payload, label } = tooltipProps
                    if (active && payload && payload.length) {
                      return (
                        <ChartTooltipBox title={label}>
                          {payload.map((entry, index) => {
                            const entryName = entry.name?.toString() ?? entry.dataKey?.toString() ?? t('vehicle.value')
                            const rawValue = Array.isArray(entry.value) ? entry.value[0] : entry.value
                            const numericValue = typeof rawValue === 'number' ? rawValue : Number(rawValue ?? 0)
                            if (numericValue === 0 || numericValue === null) return null
                            return (
                              <div key={(entry.dataKey ?? index).toString()} style={{ display: 'flex', alignItems: 'center', gap: '8px', marginTop: index > 0 ? '4px' : '0' }}>
                                <div style={{ width: '12px', height: '12px', borderRadius: '50%', backgroundColor: entry.color || chartSeries(0) }} />
                                <p style={{ fontSize: '14px', margin: 0 }}>
                                  {entryName}: {formatCurrency(numericValue, { currencyCode, locale })}
                                </p>
                              </div>
                            )
                          })}
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
                <Legend
                  formatter={chartLegendText}
                  wrapperStyle={{ paddingTop: '10px', fontSize: '12px' }}
                />
                <Line
                  type="monotone"
                  dataKey="actualCost"
                  stroke={chartSeries(0)}
                  strokeWidth={3}
                  dot={{ fill: chartSeries(0), r: 5 }}
                  activeDot={{ r: 7 }}
                  name={t('vehicle.legendActualCost')}
                />
                <Line
                  type="monotone"
                  dataKey="rollingAvg3m"
                  stroke={CHART_AVG_SHORT}
                  strokeWidth={2}
                  strokeDasharray="5 5"
                  dot={false}
                  name={t('vehicle.legendRollingAvg3')}
                />
                <Line
                  type="monotone"
                  dataKey="rollingAvg6m"
                  stroke={CHART_AVG_LONG}
                  strokeWidth={2}
                  strokeDasharray="3 3"
                  dot={false}
                  name={t('vehicle.legendRollingAvg6')}
                />
              </RechartsLineChart>
            </ResponsiveContainer>
          </div>

          <div className="mt-4 p-4 bg-garage-bg rounded-lg">
            <h3 className="text-sm font-semibold text-garage-text mb-2">{t('vehicle.chartLegend')}</h3>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-sm text-garage-text-muted">
              {/* Little SVG line keys, so the dash lengths match the lines (CSS dashes can't). */}
              <div className="flex items-center gap-2">
                <svg width="24" height="4" aria-hidden="true" className="shrink-0"><line x1="0" y1="2" x2="24" y2="2" stroke={chartSeries(0)} strokeWidth={3} /></svg>
                <span>{t('vehicle.legendLineActual')}</span>
              </div>
              <div className="flex items-center gap-2">
                <svg width="24" height="4" aria-hidden="true" className="shrink-0"><line x1="0" y1="2" x2="24" y2="2" stroke={CHART_AVG_SHORT} strokeWidth={2} strokeDasharray="5 5" /></svg>
                <span>{t('vehicle.legendLine3m')}</span>
              </div>
              <div className="flex items-center gap-2">
                <svg width="24" height="4" aria-hidden="true" className="shrink-0"><line x1="0" y1="2" x2="24" y2="2" stroke={CHART_AVG_LONG} strokeWidth={2} strokeDasharray="3 3" /></svg>
                <span>{t('vehicle.legendLine6m')}</span>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Maintenance Predictions */}
      {predictions.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Calendar className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.maintenancePredictions')}</h2>
          </div>
          <div className="space-y-3">
            {predictions.slice(0, 5).map((prediction, idx) => (
              <div
                key={idx}
                className="flex items-center justify-between p-4 bg-garage-bg border border-garage-border rounded-lg"
              >
                <div className="flex-1 min-w-0">
                  <div className="flex flex-wrap items-center gap-3 mb-2">
                    <h3 className="font-semibold text-garage-text text-lg">{prediction.service_type}</h3>
                    {getConfidenceBadge(prediction.confidence)}
                    {prediction.has_schedule_item && (
                      <span className="px-2 py-1 text-xs rounded bg-purple-100 dark:bg-purple-900 text-purple-800 dark:text-purple-200 border border-purple-300 dark:border-purple-700">
                        {t('vehicle.scheduleSet')}
                      </span>
                    )}
                  </div>
                  <div className="space-y-2">
                    {/* AI Prediction */}
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
                      <span className="font-medium text-blue-600 dark:text-blue-400">{t('vehicle.aiPredicts')}</span>
                      {prediction.predicted_date && (
                        <span className="text-garage-text-muted">{formatDate(prediction.predicted_date)}</span>
                      )}
                      {prediction.predicted_odometer_km && (
                        <span className="text-garage-text-muted">@ {u.distance.formatPrimary(parseFloat(String(prediction.predicted_odometer_km)))}</span>
                      )}
                    </div>
                    {/* Scheduled Maintenance if exists */}
                    {prediction.has_schedule_item && (
                      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
                        <span className="font-medium text-purple-600 dark:text-purple-400">{t('vehicle.scheduled')}</span>
                        {prediction.schedule_item_next_date && (
                          <span className="text-garage-text-muted">{formatDate(prediction.schedule_item_next_date)}</span>
                        )}
                        {prediction.schedule_item_next_odometer_km && (
                          <span className="text-garage-text-muted">@ {u.distance.formatPrimary(parseFloat(String(prediction.schedule_item_next_odometer_km)))}</span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
                <div className="text-right">
                  {prediction.days_until_due != null && (
                    <p className={`text-sm font-medium ${
                      prediction.days_until_due < 30 ? 'text-danger' :
                      prediction.days_until_due < 60 ? 'text-warning' :
                      'text-garage-text-muted'
                    }`}>
                      {prediction.days_until_due < 0 ? t('vehicle.overdue') :
                       prediction.days_until_due === 0 ? t('vehicle.dueToday') :
                       t('vehicle.daysCount', { count: prediction.days_until_due })}
                    </p>
                  )}
                  {prediction.km_until_due != null && (
                    <p className="text-xs text-garage-text-muted mt-1">
                      {parseFloat(prediction.km_until_due) < 0 ? t('vehicle.pastMileage') : u.distance.formatPrimary(parseFloat(prediction.km_until_due))}
                    </p>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Service Cost by Category */}
      <ServiceCategoryBreakdown rows={cost_analysis.service_category_breakdown} />

      {/* Cost Breakdown */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-8 mb-8">
        {/* Service Type Breakdown */}
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
          <div className="flex items-center gap-2 mb-4">
            <PieChart className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.costByServiceType')}</h2>
          </div>

          {/* Pie Chart */}
          <div className="mb-6">
            <ResponsiveContainer width="100%" height={300}>
              <RechartsPieChart>
                <Pie
                  data={cost_analysis.service_type_breakdown.slice(0, 6).map(item => ({
                    name: item.service_type,
                    value: parseFloat(item.total_cost),
                  }))}
                  cx="50%"
                  cy="50%"
                  labelLine={false}
                  label={(props: PieLabelRenderProps) => {
                    const { name, percent } = props
                    if (typeof percent !== 'number') {
                      return pieLabelText(props, name?.toString() ?? '')
                    }
                    const labelName = name?.toString() ?? t('vehicle.other')
                    return pieLabelText(props, `${labelName} ${(percent * 100).toFixed(0)}%`)
                  }}
                  outerRadius={100}
                  dataKey="value"
                >
                  {/* The one rank-coloured chart: service types are free text with no
                      fixed list to pin a slot to, so the top 6 just take slots in order. */}
                  {cost_analysis.service_type_breakdown.slice(0, 6).map((_item, index) => (
                    <Cell key={`cell-${index}`} fill={chartSeries(index)} />
                  ))}
                </Pie>
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={(tooltipProps) => {
                    const { active, payload } = tooltipProps
                    if (active && payload && payload.length) {
                      const dataPoint = payload[0]
                      const dataName = dataPoint.name?.toString() ?? t('vehicle.total')
                      const rawValue = Array.isArray(dataPoint.value) ? dataPoint.value[0] : dataPoint.value
                      const numericValue = typeof rawValue === 'number' ? rawValue : Number(rawValue ?? 0)

                      return (
                        <ChartTooltipBox title={dataName}>
                          <p className="text-sm text-text-mute">{formatCurrency(numericValue, { currencyCode, locale })}</p>
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
              </RechartsPieChart>
            </ResponsiveContainer>
          </div>

          {/* List View */}
          <div className="space-y-3">
            {cost_analysis.service_type_breakdown.slice(0, 8).map((item, idx) => (
              <div key={idx} className="flex items-center justify-between">
                <div className="flex-1">
                  <p className="font-medium text-garage-text">{item.service_type}</p>
                  <p className="text-xs text-garage-text-muted">
                    {t('vehicle.serviceCountAvg', {
                      count: item.count,
                      avg: formatCurrency(item.average_cost, { currencyCode, locale }),
                    })}
                  </p>
                </div>
                <p className="font-bold text-garage-text">{formatCurrency(item.total_cost, { currencyCode, locale })}</p>
              </div>
            ))}
          </div>
        </div>

        {/* Monthly Cost Trend */}
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6">
          <div className="flex items-center gap-2 mb-4">
            <BarChart3 className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.monthlyCostTrend')}</h2>
          </div>

          {/* Bar Chart */}
          <div className="mb-6">
            <ResponsiveContainer width="100%" height={300}>
              <RechartsBarChart
                data={cost_analysis.monthly_breakdown.slice(-12).map(month => ({
                  month: `${month.month_name.slice(0, 3)} ${month.year}`,
                  Service: parseFloat(month.total_service_cost),
                  Fuel: parseFloat(month.total_fuel_cost),
                  ...(parseFloat(month.total_def_cost) > 0 ? { DEF: parseFloat(month.total_def_cost) } : {}),
                  ...(hasFinancing ? { Financing: parseFloat(month.total_financing_cost) } : {}),
                  ...(hasPropane ? { 'Spot Rental': parseFloat(month.total_spot_rental_cost) } : {})
                }))}
                margin={{ top: 5, right: 20, left: 10, bottom: 5 }}
              >
                <CartesianGrid stroke={CHART_GRID} />
                <XAxis
                  dataKey="month"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                  angle={-45}
                  textAnchor="end"
                  height={80}
                />
                <YAxis
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: t('vehicle.costAxis', { currency: currencySymbol }), angle: -90, position: 'insideLeft', fill: CHART_AXIS }}
                />
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={(tooltipProps) => {
                    const { active, payload, label } = tooltipProps
                    if (active && payload && payload.length) {
                      return (
                        <ChartTooltipBox title={label}>
                          {payload.map((entry, index) => {
                            const entryName = entry.name?.toString() ?? entry.dataKey?.toString() ?? t('vehicle.value')
                            const rawValue = Array.isArray(entry.value) ? entry.value[0] : entry.value
                            const numericValue = typeof rawValue === 'number' ? rawValue : Number(rawValue ?? 0)
                            return (
                              <div key={(entry.dataKey ?? index).toString()} style={{ display: 'flex', alignItems: 'center', gap: '8px', marginTop: index > 0 ? '4px' : '0' }}>
                                <div style={{ width: '12px', height: '12px', borderRadius: '50%', backgroundColor: entry.color || chartSeries(0) }} />
                                <p style={{ fontSize: '14px', margin: 0 }}>
                                  {entryName}: {formatCurrency(numericValue, { currencyCode, locale })}
                                </p>
                              </div>
                            )
                          })}
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
                <Legend
                  formatter={chartLegendText}
                  wrapperStyle={{ paddingTop: '10px', fontSize: '12px' }}
                />
                <Bar dataKey="Service" fill={categoryColor('Service')} stackId="a" stroke={CHART_GAP_SURFACE} strokeWidth={2} name={t('vehicle.categoryService')} />
                <Bar dataKey="Fuel" fill={categoryColor('Fuel')} stackId="a" stroke={CHART_GAP_SURFACE} strokeWidth={2} name={t('vehicle.categoryFuel')} />
                {defAnalysis && <Bar dataKey="DEF" fill={categoryColor('DEF')} stackId="a" stroke={CHART_GAP_SURFACE} strokeWidth={2} name={t('vehicle.categoryDef')} />}
                {hasFinancing && <Bar dataKey="Financing" fill={categoryColor('Financing')} stackId="a" stroke={CHART_GAP_SURFACE} strokeWidth={2} name={t('vehicle.categoryFinancing')} />}
                {hasPropane && <Bar dataKey="Spot Rental" fill={categoryColor('Spot Rental')} stackId="a" stroke={CHART_GAP_SURFACE} strokeWidth={2} name={t('vehicle.categorySpotRental')} />}
              </RechartsBarChart>
            </ResponsiveContainer>
          </div>

          {/* List View */}
          <div className="space-y-3">
            {cost_analysis.monthly_breakdown.slice(-6).reverse().map((month, idx) => (
              <div key={idx} className="flex items-center justify-between">
                <div className="flex-1">
                  <p className="font-medium text-garage-text">
                    {month.month_name} {month.year}
                  </p>
                  <p className="text-xs text-garage-text-muted">
                    {t('vehicle.monthServiceFuel', {
                      service: formatCurrency(month.total_service_cost, { currencyCode, locale }),
                      fuel: formatCurrency(month.total_fuel_cost, { currencyCode, locale }),
                    })}
                    {parseFloat(month.total_def_cost) > 0 && t('vehicle.monthDefSuffix', { value: formatCurrency(month.total_def_cost, { currencyCode, locale }) })}
                    {parseFloat(month.total_financing_cost) > 0 && t('vehicle.monthFinancingSuffix', { value: formatCurrency(month.total_financing_cost, { currencyCode, locale }) })}
                    {parseFloat(month.total_spot_rental_cost) > 0 && t('vehicle.monthSpotRentalSuffix', { value: formatCurrency(month.total_spot_rental_cost, { currencyCode, locale }) })}
                  </p>
                </div>
                <p className="font-bold text-garage-text">{formatCurrency(month.total_cost, { currencyCode, locale })}</p>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Fuel Economy Details */}
      {isMotorized && fuel_economy.data_points.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Fuel className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.fuelEconomyAnalysis')}</h2>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.average')}</p>
              <p className="text-2xl font-bold text-garage-text">{fuel_economy.average_l_per_100km ? u.consumption.format(parseFloat(fuel_economy.average_l_per_100km)) : t('vehicle.notAvailable')}</p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.best')}</p>
              <p className="text-2xl font-bold text-green-500">{fuel_economy.best_l_per_100km ? u.consumption.format(parseFloat(fuel_economy.best_l_per_100km)) : t('vehicle.notAvailable')}</p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.worst')}</p>
              <p className="text-2xl font-bold text-red-500">{fuel_economy.worst_l_per_100km ? u.consumption.format(parseFloat(fuel_economy.worst_l_per_100km)) : t('vehicle.notAvailable')}</p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.latestFillUp')}</p>
              <p className="text-2xl font-bold text-(--accent-fg)">{fuel_economy.recent_l_per_100km ? u.consumption.format(parseFloat(fuel_economy.recent_l_per_100km)) : t('vehicle.notAvailable')}</p>
            </div>
          </div>

          {/* Fuel Economy Trend Chart */}
          <div className="mb-6 bg-garage-bg rounded-lg p-4">
            <h3 className="text-sm font-medium text-garage-text-muted mb-4">{t('vehicle.fuelEconomyTrendTitle')}</h3>
            <ResponsiveContainer width="100%" height={300}>
              <RechartsLineChart
                data={fuel_economy.data_points.map(point => {
                  const rawLPer100km = parseFloat(point.l_per_100km);
                  const km = parseFloat(point.odometer_km);
                  return {
                    date: formatDateForDisplay(point.date, { month: 'short', day: 'numeric' }, dateLocale),
                    lPer100km: rawLPer100km,
                    displayFuelEconomy: !isNaN(rawLPer100km) && rawLPer100km > 0
                      ? u.consumption.toDisplay(rawLPer100km)
                      : null,
                    odometer_km: isNaN(km) ? null : km,
                  };
                })}
                margin={{ top: 5, right: 20, left: 10, bottom: 5 }}
              >
                <CartesianGrid stroke={CHART_GRID} />
                <XAxis
                  dataKey="date"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                />
                <YAxis
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: u.consumption.label, angle: -90, position: 'insideLeft', fill: CHART_AXIS }}
                />
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={({ active, payload, label }) => {
                    if (active && payload && payload.length) {
                      return (
                        <ChartTooltipBox title={label}>
                          <p className="text-sm text-text-mute">
                            {u.consumption.format(payload[0].payload.lPer100km as number)}
                          </p>
                          {payload[0].payload.odometer_km != null && (
                            <p className="mt-1 text-xs text-text-mute">
                              {u.distance.formatPrimary(payload[0].payload.odometer_km as number)}
                            </p>
                          )}
                        </ChartTooltipBox>
                      );
                    }
                    return null;
                  }}
                />
                <Legend
                  formatter={chartLegendText}
                  wrapperStyle={{ paddingTop: '10px', fontSize: '12px', color: CHART_AXIS }}
                />
                <Line
                  type="monotone"
                  dataKey="displayFuelEconomy"
                  stroke={chartSeries(0)}
                  strokeWidth={2}
                  dot={{ fill: chartSeries(0), r: 4 }}
                  activeDot={{ r: 6 }}
                  name={t('vehicle.fuelEconomyUnitLabel', { unit: u.consumption.label })}
                  connectNulls
                />
              </RechartsLineChart>
            </ResponsiveContainer>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="border-b border-garage-border">
                  <th className="text-left py-2 px-4 text-sm font-medium text-garage-text-muted">{t('vehicle.table.date')}</th>
                  <th className="text-right py-2 px-4 text-sm font-medium text-garage-text-muted">{t('vehicle.table.fuelEconomy')}</th>
                  <th className="text-right py-2 px-4 text-sm font-medium text-garage-text-muted">{t('vehicle.table.mileage', { unit: u.distance.label })}</th>
                  <th className="text-right py-2 px-4 text-sm font-medium text-garage-text-muted">{t('vehicle.table.volume', { unit: UnitFormatter.getVolumeUnit(units) })}</th>
                  <th className="text-right py-2 px-4 text-sm font-medium text-garage-text-muted">{t('vehicle.table.cost')}</th>
                </tr>
              </thead>
              <tbody>
                {fuel_economy.data_points.slice(-10).reverse().map((point, idx) => (
                  <tr key={idx} className="border-b border-garage-border/50">
                    <td className="py-2 px-4 text-sm text-garage-text">{formatDate(point.date)}</td>
                    <td className="py-2 px-4 text-sm text-garage-text text-right font-medium">{u.consumption.format(parseFloat(point.l_per_100km))}</td>
                    <td className="py-2 px-4 text-sm text-garage-text text-right">{u.distance.formatPrimary(parseFloat(point.odometer_km))}</td>
                    <td className="py-2 px-4 text-sm text-garage-text text-right">{UnitFormatter.formatVolume(parseFloat(point.liters), units, false)}</td>
                    <td className="py-2 px-4 text-sm text-garage-text text-right">{formatCurrency(point.cost, { currencyCode, locale })}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Economy by ethanol blend. A trailer has no engine to compare, so it never
          asks; the section hides itself when the API says there's nothing to show. */}
      {isMotorized && vin && <FuelBlendSection vin={vin} />}

      {/* Hours Efficiency (l/hr + cost/hr trend) — the hours analog of the Fuel
          Economy Details section above. Gated on data presence rather than
          isMotorized/usage_unit: VehicleAnalytics carries no usage_unit/
          secondary_usage_enabled field, and a vehicle with no engine-hours-
          bearing fuel records naturally yields an empty data_points array. */}
      {hours_economy.data_points.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Clock className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.hoursEconomyAnalysis')}</h2>
          </div>

          <div className="bg-garage-bg rounded-lg p-4">
            <h3 className="text-sm font-medium text-garage-text-muted mb-4">{t('vehicle.hoursEconomyTrendTitle')}</h3>
            <ResponsiveContainer width="100%" height={300}>
              <RechartsLineChart
                data={hours_economy.data_points.map(point => {
                  // l_per_hr is nullable (a zero-liters interval still scores a
                  // cost_per_hr) — keep the point but null out its rate, mirroring
                  // the distance trend's no-figure handling; connectNulls bridges
                  // the gap on the line. cost_per_hr is never null for a point
                  // that exists in the series at all.
                  const rawLPerHr = point.l_per_hr != null ? parseFloat(point.l_per_hr) : null
                  const validLPerHr = rawLPerHr !== null && !isNaN(rawLPerHr) ? rawLPerHr : null
                  const costPerHr = parseFloat(point.cost_per_hr)
                  return {
                    date: formatDateForDisplay(point.date, { month: 'short', day: 'numeric' }, dateLocale),
                    lPerHr: validLPerHr,
                    displayFuelRate: validLPerHr !== null
                      ? u.volume.toDisplay(validLPerHr)
                      : null,
                    costPerHr: isNaN(costPerHr) ? null : costPerHr,
                  }
                })}
                margin={{ top: 5, right: 20, left: 10, bottom: 5 }}
              >
                <CartesianGrid stroke={CHART_GRID} />
                <XAxis
                  dataKey="date"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                />
                <YAxis
                  yAxisId="rate"
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: fuelRateLabel(units), angle: -90, position: 'insideLeft', fill: CHART_AXIS }}
                />
                <YAxis
                  yAxisId="cost"
                  orientation="right"
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: t('vehicle.costPerHourAxis', { currency: currencySymbol }), angle: 90, position: 'insideRight', fill: CHART_AXIS }}
                />
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={({ active, payload, label }) => {
                    if (active && payload && payload.length) {
                      const point = payload[0].payload as { lPerHr: number | null; costPerHr: number | null }
                      return (
                        <ChartTooltipBox title={label}>
                          <p className="text-sm text-text-mute">
                            {formatFuelRate(units, point.lPerHr, showBoth)}
                          </p>
                          {point.costPerHr != null && (
                            <p className="mt-1 text-sm text-text-mute">
                              {t('vehicle.costPerHourValue', { value: formatCurrency(point.costPerHr, { currencyCode, locale, fractionDigits: RATE_DIGITS }) })}
                            </p>
                          )}
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
                <Legend
                  formatter={chartLegendText}
                  wrapperStyle={{ paddingTop: '10px', fontSize: '12px', color: CHART_AXIS }}
                />
                <Line
                  yAxisId="rate"
                  type="monotone"
                  dataKey="displayFuelRate"
                  stroke={chartSeries(0)}
                  strokeWidth={2}
                  dot={{ fill: chartSeries(0), r: 4 }}
                  activeDot={{ r: 6 }}
                  name={t('vehicle.fuelRateUnitLabel', { unit: fuelRateLabel(units) })}
                  connectNulls
                />
                <Line
                  yAxisId="cost"
                  type="monotone"
                  dataKey="costPerHr"
                  stroke={chartSeries(1)}
                  strokeWidth={2}
                  dot={{ fill: chartSeries(1), r: 4 }}
                  activeDot={{ r: 6 }}
                  name={t('vehicle.costPerHourLabel')}
                  connectNulls
                />
              </RechartsLineChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

      {/* Tires (spec B, #152). The component self-gates on `tires.length`, so
          a vehicle with none renders nothing at all rather than four empty
          blocks. Deliberately NOT gated on isMotorized here: the constant is
          `NON_MOTORIZED_TYPES = ['Trailer', 'FifthWheel', 'TravelTrailer']`,
          which excludes exactly the vehicles that have tires and blowouts. */}
      {vin && <TireAnalyticsSection vin={vin} />}

      {/* Hours Accumulated — the hours analog of an odometer-over-time series;
          no equivalent point series exists for distance (total_km_driven /
          average_km_per_month on VehicleAnalytics are summary scalars). */}
      {hours_accumulated.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Clock className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.hoursAccumulatedTitle')}</h2>
          </div>

          <div className="bg-garage-bg rounded-lg p-4">
            <ResponsiveContainer width="100%" height={300}>
              <RechartsLineChart
                data={hours_accumulated.map(point => ({
                  date: formatDateForDisplay(point.date, { month: 'short', day: 'numeric' }, dateLocale),
                  engineHours: parseFloat(point.engine_hours),
                }))}
                margin={{ top: 5, right: 20, left: 10, bottom: 5 }}
              >
                <CartesianGrid stroke={CHART_GRID} />
                <XAxis
                  dataKey="date"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                />
                <YAxis
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: t('vehicle.engineHoursAxis'), angle: -90, position: 'insideLeft', fill: CHART_AXIS }}
                />
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={({ active, payload, label }) => {
                    if (active && payload && payload.length) {
                      const value = payload[0].value as number
                      return (
                        <ChartTooltipBox title={label}>
                          <p className="text-sm text-text-mute">
                            {t('vehicle.engineHoursReading', { value: formatAtPrecision(value, 1) })}
                          </p>
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
                <Legend
                  formatter={chartLegendText}
                  wrapperStyle={{ paddingTop: '10px', fontSize: '12px', color: CHART_AXIS }}
                />
                <Line
                  type="monotone"
                  dataKey="engineHours"
                  stroke={chartSeries(0)}
                  strokeWidth={2}
                  dot={{ fill: chartSeries(0), r: 4 }}
                  activeDot={{ r: 6 }}
                  name={t('vehicle.engineHoursAxis')}
                />
              </RechartsLineChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

      {/* Propane Analysis for Fifth Wheels and RVs */}
      {hasPropane && propane && propane.record_count > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Fuel className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.propaneAnalysis')}</h2>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.totalSpent')}</p>
              <p className="text-2xl font-bold text-garage-text">
                {formatCurrency(propane.total_spent, { currencyCode, locale })}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.totalVolume', { unit: UnitFormatter.getVolumeUnit(units) })}</p>
              <p className="text-2xl font-bold text-garage-text">
                {UnitFormatter.formatVolumeShort(parseFloat(propane.total_liters), units)}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.avgPricePerUnit', { unit: UnitFormatter.getVolumeUnit(units) })}</p>
              <p className="text-2xl font-bold text-(--accent-fg)">
                {propane.avg_price_per_liter
                  ? UnitFormatter.formatCostPerVolume(parseFloat(propane.avg_price_per_liter), units, currencyCode, locale)
                  : t('vehicle.notAvailable')}
              </p>
            </div>
          </div>

          {/* Propane Cost Trend Chart */}
          {propane.monthly_trend && propane.monthly_trend.length > 0 && (
            <div className="mb-6 bg-garage-bg rounded-lg p-4">
              <h3 className="text-sm font-medium text-garage-text-muted mb-4">{t('vehicle.monthlyPropaneCosts')}</h3>
              <ResponsiveContainer width="100%" height={300}>
                <RechartsBarChart data={propane.monthly_trend}>
                  <CartesianGrid stroke={CHART_GRID} />
                  <XAxis dataKey="month_name" stroke={CHART_AXIS} />
                  <YAxis stroke={CHART_AXIS} tickFormatter={chartNumberTick} />
                  <Tooltip
                    cursor={false}
                    wrapperStyle={{ outline: 'none' }}
                    content={({ active, payload, label }) => {
                      if (active && payload && payload.length) {
                        return (
                          <ChartTooltipBox title={label}>
                            {payload.map((entry, index) => (
                              <p key={index} className="text-sm text-text-mute">
                                {entry.name}: {formatCurrency(entry.value as number, { currencyCode, locale })}
                              </p>
                            ))}
                          </ChartTooltipBox>
                        )
                      }
                      return null
                    }}
                  />
                  <Legend formatter={chartLegendText} />
                  <Bar dataKey="total_cost" fill={chartSeries(0)} name={t('vehicle.totalCost')} />
                </RechartsBarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      )}

      {/* Spot Rental Analysis for Fifth Wheels and RVs */}
      {hasPropane && spotRental && spotRental.billing_count > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="mb-4">
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.spotRentalAnalysis')}</h2>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.totalCost')}</p>
              <p className="text-2xl font-bold text-garage-text">
                {formatCurrency(spotRental.total_cost, { currencyCode, locale })}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.billingPeriods')}</p>
              <p className="text-2xl font-bold text-garage-text">
                {spotRental.billing_count}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.monthlyAverage')}</p>
              <p className="text-2xl font-bold text-(--accent-fg)">
                {formatCurrency(spotRental.monthly_average, { currencyCode, locale })}
              </p>
            </div>
          </div>

          {/* Spot Rental Cost Trend Chart */}
          {spotRental.monthly_trend && spotRental.monthly_trend.length > 0 && (
            <div className="bg-garage-bg rounded-lg p-4">
              <h3 className="text-sm font-medium text-garage-text-muted mb-4">{t('vehicle.monthlySpotRentalCosts')}</h3>
              <ResponsiveContainer width="100%" height={300}>
                <RechartsBarChart data={spotRental.monthly_trend}>
                  <CartesianGrid stroke={CHART_GRID} />
                  <XAxis dataKey="month_name" stroke={CHART_AXIS} />
                  <YAxis stroke={CHART_AXIS} tickFormatter={chartNumberTick} />
                  <Tooltip
                    cursor={false}
                    wrapperStyle={{ outline: 'none' }}
                    content={({ active, payload, label }) => {
                      if (active && payload && payload.length) {
                        const labels: Record<string, string> = {
                          total_cost: t('vehicle.total'),
                          monthly_rate: t('vehicle.monthlyRate'),
                          electric: t('vehicle.electric'),
                          water: t('vehicle.water'),
                          waste: t('vehicle.waste'),
                        }
                        return (
                          <ChartTooltipBox title={label}>
                            {payload.map((entry, index) => (
                              <p key={index} className="text-sm text-text-mute">
                                {labels[entry.dataKey as string] || entry.name}: {formatCurrency(entry.value as number, { currencyCode, locale })}
                              </p>
                            ))}
                          </ChartTooltipBox>
                        )
                      }
                      return null
                    }}
                  />
                  <Legend formatter={chartLegendText} />
                  <Bar dataKey="monthly_rate" stackId="a" fill={chartSeries(0)} stroke={CHART_GAP_BG} strokeWidth={2} name={t('vehicle.monthlyRate')} />
                  <Bar dataKey="electric" stackId="a" fill={chartSeries(1)} stroke={CHART_GAP_BG} strokeWidth={2} name={t('vehicle.electric')} />
                  <Bar dataKey="water" stackId="a" fill={chartSeries(2)} stroke={CHART_GAP_BG} strokeWidth={2} name={t('vehicle.water')} />
                  <Bar dataKey="waste" stackId="a" fill={chartSeries(3)} stroke={CHART_GAP_BG} strokeWidth={2} name={t('vehicle.waste')} />
                </RechartsBarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      )}

      {/* DEF Analysis for diesel vehicles */}
      {defAnalysis && defAnalysis.record_count > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Droplets className="w-5 h-5 text-teal-500" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.defAnalysis')}</h2>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-4">
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.totalSpent')}</p>
              <p className="text-2xl font-bold text-garage-text">
                {formatCurrency(defAnalysis.total_spent, { currencyCode, locale })}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.totalVolume', { unit: UnitFormatter.getVolumeUnit(units) })}</p>
              <p className="text-2xl font-bold text-garage-text">
                {UnitFormatter.formatVolumeShort(parseFloat(defAnalysis.total_liters), units)}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.avgCostPerVolume', { unit: UnitFormatter.getVolumeUnit(units) })}</p>
              <p className="text-2xl font-bold text-garage-text">
                {defAnalysis.avg_cost_per_liter
                  ? UnitFormatter.formatCostPerVolume(parseFloat(defAnalysis.avg_cost_per_liter), units, currencyCode, locale)
                  : '-'}
              </p>
            </div>
            <div className="text-center p-4 bg-garage-bg rounded-lg">
              <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.consumptionRate')}</p>
              <p className="text-2xl font-bold text-(--accent-fg)">
                {defAnalysis.liters_per_1000_km
                  ? `${formatVolumePerDistance(accountUnits, parseFloat(defAnalysis.liters_per_1000_km))} ${volumePerDistanceLabel(accountUnits)}`
                  : '-'}
              </p>
            </div>
          </div>
        </div>
      )}

      {/* Service History Summary */}
      {service_history.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Wrench className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.serviceHistorySummary')}</h2>
          </div>
          <div className="space-y-3">
            {service_history.slice(0, 10).map((item, idx) => (
              <div key={idx} className="flex items-start justify-between p-4 bg-garage-bg border border-garage-border rounded-lg">
                <div className="flex-1 min-w-0">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 mb-1">
                    <h3 className="font-semibold text-garage-text">{item.service_type}</h3>
                    <span className="text-xs text-garage-text-muted">
                      {formatDate(item.date)}
                    </span>
                  </div>
                  {item.description && (
                    <p className="text-sm text-garage-text-muted mb-2">{item.description}</p>
                  )}
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-garage-text-muted">
                    {item.odometer_km && <span>{u.distance.formatPrimary(parseFloat(item.odometer_km))}</span>}
                    {item.vendor_name && <span>{item.vendor_name}</span>}
                    {item.days_since_last && (
                      <span className="text-(--accent-fg)">
                        {t('vehicle.daysSinceLast', { count: item.days_since_last, type: item.service_type.toLowerCase() })}
                      </span>
                    )}
                    {item.km_since_last && (
                      <span className="text-(--accent-fg)">
                        {t('vehicle.distanceSinceLast', { distance: u.distance.formatPrimary(parseFloat(item.km_since_last)) })}
                      </span>
                    )}
                  </div>
                </div>
                {item.cost && (
                  <p className="font-bold text-garage-text ml-4">{formatCurrency(item.cost, { currencyCode, locale })}</p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Vendor Analysis */}
      {vendorAnalytics && vendorAnalytics.vendors.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Wrench className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.vendorAnalysis')}</h2>
          </div>

          {/* Summary cards */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
            <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
              <h3 className="text-sm font-medium text-garage-text-muted mb-2">{t('vehicle.totalVendors')}</h3>
              <p className="text-2xl font-bold text-garage-text">{vendorAnalytics.total_vendors}</p>
            </div>
            {vendorAnalytics.most_used_vendor && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">{t('vehicle.mostUsed')}</h3>
                <p className="text-lg font-bold text-garage-text">{vendorAnalytics.most_used_vendor}</p>
              </div>
            )}
            {vendorAnalytics.highest_spending_vendor && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">{t('vehicle.highestSpending')}</h3>
                <p className="text-lg font-bold text-garage-text">{vendorAnalytics.highest_spending_vendor}</p>
              </div>
            )}
          </div>

          {/* Vendor Spending Bar Chart */}
          <div className="mb-6 bg-garage-bg rounded-lg p-4">
            <h3 className="text-sm font-medium text-garage-text-muted mb-4">{t('vehicle.spendingByVendor')}</h3>
            <ResponsiveContainer width="100%" height={300}>
              <RechartsBarChart
                data={vendorAnalytics.vendors
                  .slice(0, 10)
                  .map(vendor => ({
                    vendor: vendor.vendor_name.length > 15
                      ? vendor.vendor_name.substring(0, 15) + '...'
                      : vendor.vendor_name,
                    spending: parseFloat(vendor.total_spent),
                    services: vendor.service_count,
                  }))}
                layout="vertical"
                margin={{ top: 5, right: 30, left: 10, bottom: 20 }}
              >
                <CartesianGrid stroke={CHART_GRID} />
                <XAxis
                  type="number"
                  stroke={CHART_AXIS}
                  tickFormatter={chartNumberTick}
                  style={{ fontSize: '12px' }}
                  label={{ value: t('vehicle.totalSpentAxis', { currency: currencySymbol }), position: 'insideBottom', offset: -5, fill: CHART_AXIS }}
                />
                <YAxis
                  type="category"
                  dataKey="vendor"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                  width={120}
                />
                <Tooltip
                  cursor={false}
                  wrapperStyle={{ outline: 'none' }}
                  content={(tooltipProps) => {
                    const { active, payload } = tooltipProps
                    if (active && payload && payload.length) {
                      const data = payload[0].payload
                      return (
                        <ChartTooltipBox title={data.vendor}>
                          <p className="mb-1 text-sm text-text-mute">
                            {t('vehicle.tooltipTotal', { value: formatCurrency(data.spending, { currencyCode, locale }) })}
                          </p>
                          <p className="text-sm text-text-mute">
                            {t('vehicle.tooltipServices', { count: data.services })}
                          </p>
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
                <Bar dataKey="spending" fill={chartSeries(0)} radius={[0, 4, 4, 0]} />
              </RechartsBarChart>
            </ResponsiveContainer>
          </div>

          {/* Vendor list */}
          <div className="space-y-3">
            {vendorAnalytics.vendors.map((vendor, idx) => (
              <div key={idx} className="flex items-center justify-between p-4 bg-garage-bg border border-garage-border rounded-lg">
                <div className="flex-1 min-w-0">
                  <h3 className="font-semibold text-garage-text mb-1">{vendor.vendor_name}</h3>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-garage-text-muted">
                    <span>{t('vehicle.servicesCount', { count: vendor.service_count })}</span>
                    <span>{t('vehicle.avgValue', { value: formatCurrency(vendor.average_cost, { currencyCode, locale }) })}</span>
                    {vendor.last_service_date && (
                      <span>{t('vehicle.lastVisit', { date: formatDate(vendor.last_service_date) })}</span>
                    )}
                  </div>
                  {vendor.service_types.length > 0 && (
                    <div className="flex flex-wrap gap-2 mt-2">
                      {vendor.service_types.map((type, i) => (
                        <span key={i} className="px-2 py-1 text-xs rounded-full bg-garage-surface border border-garage-border text-garage-text">
                          {type}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
                <p className="font-bold text-garage-text ml-4 text-lg">{formatCurrency(vendor.total_spent, { currencyCode, locale })}</p>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Seasonal Analysis */}
      {seasonalAnalytics && seasonalAnalytics.seasons.length > 0 && (
        <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
          <div className="flex items-center gap-2 mb-4">
            <Calendar className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.seasonalSpendingPatterns')}</h2>
          </div>

          {/* Summary */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
            <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
              <h3 className="text-sm font-medium text-garage-text-muted mb-2">{t('vehicle.annualAverage')}</h3>
              <p className="text-2xl font-bold text-garage-text">{formatCurrency(seasonalAnalytics.annual_average, { currencyCode, locale })}</p>
            </div>
            {seasonalAnalytics.highest_cost_season && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">{t('vehicle.highestCostSeason')}</h3>
                <p className="text-lg font-bold text-danger">{seasonalAnalytics.highest_cost_season}</p>
              </div>
            )}
            {seasonalAnalytics.lowest_cost_season && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-sm font-medium text-garage-text-muted mb-2">{t('vehicle.lowestCostSeason')}</h3>
                <p className="text-lg font-bold text-success">{seasonalAnalytics.lowest_cost_season}</p>
              </div>
            )}
          </div>

          {/* Seasonal Pattern Radar Chart */}
          <div className="mb-6 bg-garage-bg rounded-lg p-4">
            <h3 className="text-sm font-medium text-garage-text-muted mb-4">{t('vehicle.seasonalCostDistribution')}</h3>
            <ResponsiveContainer width="100%" height={400}>
              <RadarChart
                data={seasonalAnalytics.seasons.map(season => ({
                  season: season.season,
                  cost: parseFloat(season.total_cost),
                  services: season.service_count,
                  avgCost: parseFloat(season.average_cost),
                }))}
                margin={{ top: 20, right: 80, bottom: 20, left: 80 }}
              >
                <PolarGrid stroke={CHART_GRID} />
                <PolarAngleAxis
                  dataKey="season"
                  stroke={CHART_AXIS}
                  style={{ fontSize: '14px', fontWeight: '600' }}
                />
                <PolarRadiusAxis
                  angle={90}
                  domain={[0, 'auto']}
                  stroke={CHART_AXIS}
                  style={{ fontSize: '12px' }}
                />
                <Radar
                  name={t('vehicle.totalCost')}
                  dataKey="cost"
                  stroke={chartSeries(0)}
                  fill={chartSeries(0)}
                  fillOpacity={0.5}
                  strokeWidth={2}
                />
                <Radar
                  name={t('vehicle.serviceCount')}
                  dataKey="services"
                  stroke={chartSeries(1)}
                  fill={chartSeries(1)}
                  fillOpacity={0.3}
                  strokeWidth={2}
                />
                <Tooltip
                  wrapperStyle={{ outline: 'none' }}
                  content={(tooltipProps) => {
                    const { active, payload } = tooltipProps
                    if (active && payload && payload.length) {
                      const data = payload[0].payload
                      return (
                        <ChartTooltipBox title={data.season}>
                          <p className="mb-1 text-sm text-text-mute">
                            {t('vehicle.tooltipTotalCost', { value: formatCurrency(data.cost, { currencyCode, locale }) })}
                          </p>
                          <p className="mb-1 text-sm text-text-mute">
                            {t('vehicle.tooltipAverageCost', { value: formatCurrency(data.avgCost, { currencyCode, locale }) })}
                          </p>
                          <p className="text-sm text-text-mute">
                            {t('vehicle.tooltipServices', { count: data.services })}
                          </p>
                        </ChartTooltipBox>
                      )
                    }
                    return null
                  }}
                />
                <Legend
                  formatter={chartLegendText}
                  wrapperStyle={{ paddingTop: '20px', fontSize: '12px' }}
                />
              </RadarChart>
            </ResponsiveContainer>
          </div>

          {/* Seasonal breakdown */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {seasonalAnalytics.seasons.map((season, idx) => (
              <div key={idx} className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <div className="flex items-center justify-between mb-3">
                  <h3 className="text-lg font-semibold text-garage-text">{season.season}</h3>
                  <p className="text-xl font-bold text-garage-text">{formatCurrency(season.total_cost, { currencyCode, locale })}</p>
                </div>
                <div className="space-y-2 text-sm text-garage-text-muted">
                  <div className="flex justify-between">
                    <span>{t('vehicle.averageCostLabel')}</span>
                    <span className="font-medium text-garage-text">{formatCurrency(season.average_cost, { currencyCode, locale })}</span>
                  </div>
                  <div className="flex justify-between">
                    <span>{t('vehicle.servicesLabel')}</span>
                    <span className="font-medium text-garage-text">{season.service_count}</span>
                  </div>
                  <div className="flex justify-between">
                    <span>{t('vehicle.vsAnnualAvg')}</span>
                    <span className={`font-medium ${
                      parseFloat(season.variance_from_annual) > 0 ? 'text-danger' : 'text-success'
                    }`}>
                      {parseFloat(season.variance_from_annual) > 0 ? '+' : ''}
                      {season.variance_from_annual}%
                    </span>
                  </div>
                </div>
                {season.common_services.length > 0 && (
                  <div className="mt-3">
                    <p className="text-xs text-garage-text-muted mb-2">{t('vehicle.commonServices')}</p>
                    <div className="flex flex-wrap gap-2">
                      {season.common_services.slice(0, 3).map((service, i) => (
                        <span key={i} className="px-2 py-1 text-xs rounded-full bg-garage-surface border border-garage-border text-garage-text">
                          {service}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Optional, collapsed by default; additive to the cards above */}
      {isMotorized && analytics.statistics && (
        <AdvancedStatistics
          statistics={analytics.statistics}
          statisticsAsPaid={analytics.statistics_as_paid}
        />
      )}

      {/* Period Comparison */}
      <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <div className="flex items-center gap-2">
            <Calendar className="w-5 h-5 text-garage-text-muted" />
            <h2 className="text-xl font-bold text-garage-text">{t('vehicle.periodComparison')}</h2>
          </div>
          <button
            onClick={() => setShowComparison(!showComparison)}
            className="px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary-600 transition-colors"
          >
            {showComparison ? t('vehicle.hide') : t('vehicle.comparePeriods')}
          </button>
        </div>

        {showComparison && (
          <div className="space-y-6">
            {/* Date Range Selectors */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              {/* Period 1 */}
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-lg font-semibold text-garage-text mb-4">{t('vehicle.period1')}</h3>
                <div className="space-y-3">
                  <div>
                    <label className="block text-sm font-medium text-garage-text-muted mb-1">
                      {t('vehicle.startDate')}
                    </label>
                    <input
                      type="date"
                      value={period1Start}
                      onChange={(e) => setPeriod1Start(e.target.value)}
                      className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary"
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-garage-text-muted mb-1">
                      {t('vehicle.endDate')}
                    </label>
                    <input
                      type="date"
                      value={period1End}
                      onChange={(e) => setPeriod1End(e.target.value)}
                      className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary"
                    />
                  </div>
                </div>
              </div>

              {/* Period 2 */}
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <h3 className="text-lg font-semibold text-garage-text mb-4">{t('vehicle.period2')}</h3>
                <div className="space-y-3">
                  <div>
                    <label className="block text-sm font-medium text-garage-text-muted mb-1">
                      {t('vehicle.startDate')}
                    </label>
                    <input
                      type="date"
                      value={period2Start}
                      onChange={(e) => setPeriod2Start(e.target.value)}
                      className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary"
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-garage-text-muted mb-1">
                      {t('vehicle.endDate')}
                    </label>
                    <input
                      type="date"
                      value={period2End}
                      onChange={(e) => setPeriod2End(e.target.value)}
                      className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary"
                    />
                  </div>
                </div>
              </div>
            </div>

            {/* Compare Button */}
            <div className="text-center">
              <button
                onClick={handleCompare}
                disabled={comparisonLoading}
                className="px-6 py-3 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {comparisonLoading ? t('vehicle.comparing') : t('vehicle.runComparison')}
              </button>
            </div>

            {/* Comparison Results */}
            {comparisonData && (
              <div className="mt-6 space-y-6">
                {/* Summary Cards */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                  {/* Period 1 Summary */}
                  <div className="p-6 bg-garage-bg border-2 border-primary rounded-lg">
                    <h3 className="text-lg font-semibold text-garage-text mb-4">
                      {comparisonData.period1_label}
                    </h3>
                    <div className="space-y-3">
                      <div className="flex justify-between">
                        <span className="text-garage-text-muted">{t('vehicle.totalCostLabel')}</span>
                        <span className="font-bold text-garage-text text-xl">
                          {formatCurrency(comparisonData.period1_total_cost, { currencyCode, locale })}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-garage-text-muted">{t('vehicle.servicesLabel')}</span>
                        <span className="font-medium text-garage-text">
                          {comparisonData.period1_service_count}
                        </span>
                      </div>
                      {comparisonData.period1_avg_l_per_100km && (
                        <div className="flex justify-between">
                          <span className="text-garage-text-muted">{t('vehicle.avgFuelEconomyLabel')}</span>
                          <span className="font-medium text-garage-text">
                            {u.consumption.format(parseFloat(comparisonData.period1_avg_l_per_100km))}
                          </span>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Period 2 Summary */}
                  <div className="p-6 bg-garage-bg border-2 border-success rounded-lg">
                    <h3 className="text-lg font-semibold text-garage-text mb-4">
                      {comparisonData.period2_label}
                    </h3>
                    <div className="space-y-3">
                      <div className="flex justify-between">
                        <span className="text-garage-text-muted">{t('vehicle.totalCostLabel')}</span>
                        <span className="font-bold text-garage-text text-xl">
                          {formatCurrency(comparisonData.period2_total_cost, { currencyCode, locale })}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-garage-text-muted">{t('vehicle.servicesLabel')}</span>
                        <span className="font-medium text-garage-text">
                          {comparisonData.period2_service_count}
                        </span>
                      </div>
                      {comparisonData.period2_avg_l_per_100km && (
                        <div className="flex justify-between">
                          <span className="text-garage-text-muted">{t('vehicle.avgFuelEconomyLabel')}</span>
                          <span className="font-medium text-garage-text">
                            {u.consumption.format(parseFloat(comparisonData.period2_avg_l_per_100km))}
                          </span>
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {/* Change Summary */}
                <div className="p-6 bg-garage-bg border border-garage-border rounded-lg">
                  <h3 className="text-lg font-semibold text-garage-text mb-4">{t('vehicle.overallChanges')}</h3>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <div className="text-center p-4 bg-garage-surface rounded-lg">
                      <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.costChange')}</p>
                      <p className={`text-2xl font-bold ${
                        parseFloat(comparisonData.cost_change_percent) > 0
                          ? 'text-danger'
                          : 'text-success'
                      }`}>
                        {parseFloat(comparisonData.cost_change_percent) > 0 ? '+' : ''}
                        {comparisonData.cost_change_percent}%
                      </p>
                      <p className="text-xs text-garage-text-muted mt-1">
                        {formatCurrency(comparisonData.cost_change_amount, { currencyCode, locale })}
                      </p>
                    </div>

                    <div className="text-center p-4 bg-garage-surface rounded-lg">
                      <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.serviceCountChange')}</p>
                      <p className={`text-2xl font-bold ${
                        comparisonData.service_count_change > 0
                          ? 'text-warning'
                          : 'text-garage-text'
                      }`}>
                        {comparisonData.service_count_change > 0 ? '+' : ''}
                        {comparisonData.service_count_change}
                      </p>
                    </div>

                    {comparisonData.l_per_100km_change_percent && (
                      <div className="text-center p-4 bg-garage-surface rounded-lg">
                        <p className="text-sm text-garage-text-muted mb-1">{t('vehicle.fuelEconomyChange')}</p>
                        {/* L/100km: lower is better, so a NEGATIVE change is good (success).
                            Sign flip vs the old MPG-canonical version. */}
                        <p className={`text-2xl font-bold ${
                          parseFloat(comparisonData.l_per_100km_change_percent) < 0
                            ? 'text-success'
                            : 'text-danger'
                        }`}>
                          {parseFloat(comparisonData.l_per_100km_change_percent) > 0 ? '+' : ''}
                          {comparisonData.l_per_100km_change_percent}%
                        </p>
                      </div>
                    )}
                  </div>
                </div>

                {/* Category Breakdown */}
                {comparisonData.category_changes.length > 0 && (
                  <div className="p-6 bg-garage-bg border border-garage-border rounded-lg">
                    <h3 className="text-lg font-semibold text-garage-text mb-4">
                      {t('vehicle.costChangesByCategory')}
                    </h3>
                    <div className="space-y-3">
                      {comparisonData.category_changes.map((category, idx) => (
                        <div key={idx} className="flex items-center justify-between p-4 bg-garage-surface rounded-lg">
                          <div className="flex-1">
                            <h4 className="font-semibold text-garage-text mb-1">
                              {category.category}
                            </h4>
                            <div className="flex items-center gap-4 text-sm text-garage-text-muted">
                              <span>
                                {t('vehicle.period1Value', { value: formatCurrency(category.period1_value, { currencyCode, locale }) })}
                              </span>
                              <span>→</span>
                              <span>
                                {t('vehicle.period2Value', { value: formatCurrency(category.period2_value, { currencyCode, locale }) })}
                              </span>
                            </div>
                          </div>
                          <div className="text-right ml-4">
                            <p className={`text-lg font-bold ${
                              parseFloat(category.change_percent) > 0
                                ? 'text-danger'
                                : 'text-success'
                            }`}>
                              {parseFloat(category.change_percent) > 0 ? '+' : ''}
                              {category.change_percent}%
                            </p>
                            <p className="text-xs text-garage-text-muted">
                              {formatCurrency(category.change_amount, { currencyCode, locale })}
                            </p>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Help Modal */}
      <AnalyticsHelpModal
        isOpen={showHelpModal}
        onClose={() => setShowHelpModal(false)}
      />
    </div>
  )
}
  const getAlertStyles = (severity: FuelAlertSeverity) => {
    switch (severity) {
      case 'critical':
        return 'bg-red-50 border-red-200 text-red-800'
      case 'warning':
        return 'bg-amber-50 border-amber-200 text-amber-800'
      default:
        return 'bg-blue-50 border-blue-200 text-blue-800'
    }
  }
