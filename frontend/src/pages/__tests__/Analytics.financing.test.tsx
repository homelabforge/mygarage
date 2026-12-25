// Financing on the per-vehicle analytics page: bar series, monthly list suffix, CSV column.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react'
import { stubDownloads, type DownloadRecord } from '../../__tests__/downloadStubs'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import type { ReactNode } from 'react'
import type { MonthlyCostSummary, VehicleAnalytics } from '../../types/analytics'
import { setActiveDateFormat } from '../../constants/i18n'
import { FULL_PAGE_LOAD, silenceSideFetchLogs } from '../../__tests__/analyticsSideFetches'

const captured = vi.hoisted(() => ({
  barCharts: [] as unknown[],
  lineCharts: [] as unknown[],
  // Off by default: when on, every Tooltip renders its content with a fake hover.
  tooltipPayload: null as unknown[] | null,
  lines: {} as Record<string, { stroke?: string; strokeDasharray?: string }>,
}))
vi.mock('recharts', () => {
  const Pass = ({ children }: { children?: ReactNode }) => <>{children}</>
  return {
    ResponsiveContainer: Pass,
    LineChart: ({ data, children }: { data: unknown; children?: ReactNode }) => {
      captured.lineCharts.push(data)
      return <>{children}</>
    },
    BarChart: ({ data, children }: { data: unknown; children?: ReactNode }) => {
      captured.barCharts.push(data)
      return <>{children}</>
    },
    PieChart: Pass,
    RadarChart: Pass,
    Line: ({ dataKey, stroke, strokeDasharray }: { dataKey: string; stroke?: string; strokeDasharray?: string }) => {
      captured.lines[dataKey] = { stroke, strokeDasharray }
      return null
    },
    Bar: ({ name, fill, stroke, strokeWidth }: { name?: string; fill?: string; stroke?: string; strokeWidth?: number }) => (
      <span data-testid="bar-series" data-fill={fill} data-stroke={stroke} data-stroke-width={strokeWidth}>{name}</span>
    ),
    Pie: () => null,
    Cell: () => null,
    Radar: () => null,
    PolarGrid: () => null,
    PolarAngleAxis: () => null,
    PolarRadiusAxis: () => null,
    XAxis: () => null,
    YAxis: () => null,
    CartesianGrid: () => null,
    Tooltip: ({ content }: { content?: (props: unknown) => ReactNode }) =>
      captured.tooltipPayload && content ? (
        <div data-testid="tooltip-host">{content({ active: true, payload: captured.tooltipPayload, label: 'Jan 2026' })}</div>
      ) : null,
    Legend: () => null,
  }
})

vi.mock('../../services/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { headers: { common: {} } },
  },
}))

vi.mock('react-i18next', () => {
  const t = (key: string, options?: Record<string, unknown>): string => {
    if (options?.defaultValue !== undefined) return String(options.defaultValue)
    const values = Object.entries(options ?? {}).map(([, v]) => String(v))
    return values.length > 0 ? `${key} (${values.join(' | ')})` : key
  }
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

import { METRIC_UNITS } from '@/__tests__/factories'

vi.mock('../../hooks/useUnitPreference', () => ({
  useUnitPreference: () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS }),
  useAccountUnitPreference: () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS }),
}))
// The page files its offline copy under the signed-in account.
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 1 }, authMode: 'local', offlineOwner: '1' }) }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US' }),
}))
vi.mock('../../hooks/useCurrencySymbol', () => ({ useCurrencySymbol: () => '$' }))
vi.mock('../../hooks/useDateLocale', () => ({ useDateLocale: () => 'en-US' }))

import api from '../../services/api'
import Analytics from '../Analytics'

const mockedApiGet = vi.mocked(api).get

function month(overrides: Partial<MonthlyCostSummary>): MonthlyCostSummary {
  return {
    year: 2026,
    month: 1,
    month_name: 'January',
    total_service_cost: '0.00',
    total_fuel_cost: '0.00',
    total_def_cost: '0.00',
    total_spot_rental_cost: '0.00',
    total_financing_cost: '0.00',
    total_cost: '0.00',
    service_count: 0,
    fuel_count: 0,
    def_count: 0,
    spot_rental_count: 0,
    financing_count: 0,
    ...overrides,
  }
}

function analyticsWith(monthly: MonthlyCostSummary[], totalFinancing: string): VehicleAnalytics {
  // What the backend derives from the same rows: financing-only months are not tracked and
  // total_cost leaves financing out.
  const tracked = monthly.filter((m) => m.service_count + m.fuel_count + m.def_count + m.spot_rental_count > 0)
  const totalCost = monthly.reduce((sum, m) => sum + parseFloat(m.total_cost), 0).toFixed(2)
  return {
    vehicle_name: 'Test Car',
    vehicle_type: 'Car',
    distance_unit: null,
    vin: 'V1',
    days_owned: 100,
    total_km_driven: null,
    average_km_per_month: null,
    cost_analysis: {
      total_cost: totalCost,
      average_monthly_cost: '10.00',
      months_tracked: tracked.length,
      service_count: 0,
      fuel_count: 2,
      def_count: 0,
      cost_per_km: null,
      rolling_avg_3m: null,
      rolling_avg_6m: null,
      rolling_avg_12m: null,
      trend_direction: 'stable',
      total_service_cost: '0.00',
      total_fuel_cost: '100.00',
      total_def_cost: '0.00',
      total_financing_cost: totalFinancing,
      monthly_breakdown: monthly,
      service_type_breakdown: [],
      service_category_breakdown: [],
      anomalies: [],
    },
    cost_projection: {
      monthly_average: '10.00',
      six_month_projection: '60.00',
      twelve_month_projection: '120.00',
      assumptions: 'Projection assumes spending remains at recent averages.',
    },
    fuel_economy: {
      average_l_per_100km: null,
      best_l_per_100km: null,
      worst_l_per_100km: null,
      recent_l_per_100km: null,
      trend: 'stable',
      data_points: [],
    },
    hours_economy: {
      average_l_per_hr: null,
      average_cost_per_hr: null,
      best_l_per_hr: null,
      worst_l_per_hr: null,
      recent_l_per_hr: null,
      recent_cost_per_hr: null,
      trend: 'stable',
      data_points: [],
    },
    hours_accumulated: [],
    fuel_alerts: [],
    service_history: [],
    predictions: [],
    propane_analysis: null,
    spot_rental_analysis: null,
    def_analysis: null,
  } satisfies VehicleAnalytics
}

const WITH_FINANCING = analyticsWith(
  [
    month({ month: 1, month_name: 'January', total_fuel_cost: '40.00', fuel_count: 1, total_cost: '40.00' }),
    month({
      month: 2,
      month_name: 'February',
      total_fuel_cost: '60.00',
      fuel_count: 1,
      total_financing_cost: '450.00',
      financing_count: 1,
      total_cost: '60.00',
    }),
  ],
  '450.00'
)
const WITHOUT_FINANCING = analyticsWith(
  [month({ month: 1, month_name: 'January', total_fuel_cost: '40.00', fuel_count: 1, total_cost: '40.00' })],
  '0.00'
)

// Fuel in Jan/Mar/May, only a lease payment in Feb/Apr. Main (which had no financing rows) and
// the backend's rolling_avg_3m both put May's 3-month average at (100 + 300 + 500) / 3 = 300.
const WITH_LEASE_ONLY_MONTHS = analyticsWith(
  [
    month({ month: 1, month_name: 'January', total_fuel_cost: '100.00', fuel_count: 1, total_cost: '100.00' }),
    month({ month: 2, month_name: 'February', total_financing_cost: '450.00', financing_count: 1 }),
    month({ month: 3, month_name: 'March', total_fuel_cost: '300.00', fuel_count: 1, total_cost: '300.00' }),
    month({ month: 4, month_name: 'April', total_financing_cost: '450.00', financing_count: 1 }),
    month({ month: 5, month_name: 'May', total_fuel_cost: '500.00', fuel_count: 1, total_cost: '500.00' }),
  ],
  '900.00'
)
const FINANCING_ONLY = analyticsWith(
  [month({ month: 1, month_name: 'January', total_financing_cost: '450.00', financing_count: 1 })],
  '450.00'
)

function respondWith(analytics: VehicleAnalytics): void {
  mockedApiGet.mockImplementation((url: string) => {
    if (url.endsWith('/vendors')) return Promise.reject(new Error('no vendors'))
    if (url.endsWith('/seasonal')) return Promise.reject(new Error('no seasonal'))
    if (url.endsWith('/tires')) return Promise.reject(new Error('no tires'))
    if (url.endsWith('/fuel-blends')) return Promise.reject(new Error('no fuel blends'))
    return Promise.resolve({ data: analytics })
  })
}

function renderAnalytics(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={['/vehicles/V1/analytics']}>
      <Routes>
        <Route path="/vehicles/:vin/analytics" element={<Analytics />} />
      </Routes>
    </MemoryRouter>
  )
}

// The fixtures fail the side fetches, and each test checks the page logged the ones it failed.
const sideFetchesFailed = silenceSideFetchLogs()

beforeEach(() => {
  vi.clearAllMocks()
  captured.barCharts = []
  captured.lineCharts = []
  captured.tooltipPayload = null
  captured.lines = {}
})

afterEach(() => {
  cleanup()
})

describe('Analytics — financing in the monthly cost trend', () => {
  it('adds a Financing series to the stacked monthly chart when the vehicle has financing', async () => {
    respondWith(WITH_FINANCING)
    renderAnalytics()

    await screen.findByText('vehicle.monthlyCostTrend')
    const series = screen.getAllByTestId('bar-series').map((el) => el.textContent)
    expect(series).toContain('vehicle.categoryFinancing')

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('feeds the chart the per-month financing amount so the bars add up to the row totals', async () => {
    respondWith(WITH_FINANCING)
    renderAnalytics()

    await screen.findByText('vehicle.monthlyCostTrend')
    const monthly = captured.barCharts.find(
      (d): d is Array<{ month: string; Fuel: number; Financing?: number }> =>
        Array.isArray(d) && d.length > 0 && typeof d[0] === 'object' && d[0] !== null && 'Fuel' in d[0]
    )
    expect(monthly).toBeDefined()
    const feb = monthly!.find((m) => m.month.startsWith('Feb'))
    expect(feb).toMatchObject({ Fuel: 60, Financing: 450 })

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('omits the Financing series entirely when there is no financing', async () => {
    respondWith(WITHOUT_FINANCING)
    renderAnalytics()

    await screen.findByText('vehicle.monthlyCostTrend')
    const series = screen.getAllByTestId('bar-series').map((el) => el.textContent)
    expect(series).not.toContain('vehicle.categoryFinancing')

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('names financing in the monthly list row, like DEF and spot rental', async () => {
    respondWith(WITH_FINANCING)
    renderAnalytics()

    // "$60.00" also matches the (unrelated) six-month cost-projection figure, so scope to the
    // bold monthly-row total specifically.
    const totals = await screen.findAllByText('$60.00')
    expect(totals.some((el) => el.className.includes('font-bold'))).toBe(true)
    expect(screen.getByText(/vehicle\.monthFinancingSuffix \(\$450\.00\)/)).toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('does not add a financing suffix to months without financing', async () => {
    respondWith(WITH_FINANCING)
    renderAnalytics()

    await screen.findAllByText('$60.00')
    expect(screen.getAllByText(/vehicle\.monthFinancingSuffix/)).toHaveLength(1)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})

describe('Analytics — financing in the CSV export', () => {
  async function exportedCsv(): Promise<string> {
    const dl: DownloadRecord = { downloads: [], blobs: [], revoked: [] }
    const restore = stubDownloads(dl)
    try {
      fireEvent.click(screen.getByRole('button', { name: 'exportMenu.export' }))
      fireEvent.click(await screen.findByRole('menuitem', { name: 'CSV' }))
      await waitFor(() => expect(dl.blobs).toHaveLength(1))
      return await dl.blobs[0].text()
    } finally {
      restore()
    }
  }

  it('carries the financing total and a per-month Financing Cost column', async () => {
    respondWith(WITH_FINANCING)
    renderAnalytics()
    await screen.findByText('vehicle.monthlyCostTrend')

    const csv = await exportedCsv()
    expect(csv).toContain('"Financing Cost"')
    expect(csv).toContain('"Financing Count"')
    expect(csv).toMatch(/"February","2026","0\.00","60\.00","0\.00","450\.00","60\.00"/)
    expect(csv).toContain('"Total Financing","$450.00"')

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})

describe('Analytics — the cost trend line skips financing-only months', () => {
  type TrendPoint = { month: string; rollingAvg3m: number | null; rollingAvg6m: number | null }

  function trendLine(): TrendPoint[] | undefined {
    return captured.lineCharts.find(
      (d): d is TrendPoint[] =>
        Array.isArray(d) && d.length > 0 && typeof d[0] === 'object' && d[0] !== null && 'rollingAvg3m' in d[0]
    )
  }

  it('averages the last three running-cost months, not the last three rows', async () => {
    respondWith(WITH_LEASE_ONLY_MONTHS)
    renderAnalytics()

    await screen.findByText('vehicle.costTrendsTitle')
    // Windowing over the padded rows gives Mar, Apr, May -> (300 + 500) / 2 = 400.
    expect(trendLine()?.find((m) => m.month.startsWith('May'))?.rollingAvg3m).toBe(300)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('leaves lease-only months off the trend line', async () => {
    respondWith(WITH_LEASE_ONLY_MONTHS)
    renderAnalytics()

    await screen.findByText('vehicle.costTrendsTitle')
    expect(trendLine()?.map((m) => m.month)).toEqual(['Jan 2026', 'Mar 2026', 'May 2026'])

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('hides the trend chart when the vehicle only has financing', async () => {
    respondWith(FINANCING_ONLY)
    renderAnalytics()

    await screen.findByText('vehicle.monthlyCostTrend')
    expect(screen.queryByText('vehicle.costTrendsTitle')).not.toBeInTheDocument()
    expect(trendLine()).toBeUndefined()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})

describe('Analytics — PDF export', () => {
  it('asks for the date order the page shows (#278)', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null)
    setActiveDateFormat('dmy')
    try {
      respondWith(WITH_FINANCING)
      renderAnalytics()
      fireEvent.click(await screen.findByRole('button', { name: 'exportMenu.export' }))
      fireEvent.click(await screen.findByRole('menuitem', { name: 'PDF' }))
      expect(open).toHaveBeenCalledTimes(1)
      const url = new URL(String(open.mock.calls[0][0]), 'http://x')
      expect(url.pathname).toBe('/api/analytics/vehicles/V1/export')
      expect(url.searchParams.get('date_format')).toBe('dmy')

      await sideFetchesFailed(...FULL_PAGE_LOAD)
    } finally {
      setActiveDateFormat('mdy')
      open.mockRestore()
    }
  })
})

describe('Analytics: chart tooltips and series use the theme tokens', () => {
  // An RV, so propane and spot rental mount too, with one point in every
  // series: all 10 tooltip charts render.
  const EVERY_CHART: VehicleAnalytics = {
    ...WITH_FINANCING,
    vehicle_type: 'RV',
    cost_analysis: {
      ...WITH_FINANCING.cost_analysis,
      service_type_breakdown: [
        { service_type: 'Oil Change', count: 2, average_cost: '50.00', total_cost: '100.00' },
        { service_type: 'Brakes', count: 1, average_cost: '300.00', total_cost: '300.00' },
      ],
    },
    fuel_economy: {
      ...WITH_FINANCING.fuel_economy,
      data_points: [{ date: '2026-01-10', l_per_100km: '9.5', odometer_km: '1000', liters: '40', cost: '60.00' }],
    },
    hours_economy: {
      ...WITH_FINANCING.hours_economy,
      data_points: [{ date: '2026-01-10', engine_hours: '10', liters: '20', cost: '30.00', cost_per_hr: '3.00', l_per_hr: '2.0' }],
    },
    hours_accumulated: [{ date: '2026-01-10', engine_hours: '10', source: 'fuel' }],
    propane_analysis: {
      total_spent: '40.00',
      total_liters: '20',
      avg_price_per_liter: '2.00',
      record_count: 1,
      monthly_trend: [{ year: 2026, month: 1, month_name: 'January', total_cost: 40, total_liters: 20, avg_price_per_liter: 2 }],
    },
    spot_rental_analysis: {
      total_cost: '500.00',
      billing_count: 1,
      monthly_average: '500.00',
      monthly_trend: [{ year: 2026, month: 1, month_name: 'January', total_cost: 500, monthly_rate: 400, electric: 60, water: 20, waste: 20 }],
    },
  }

  function respondWithEverything(): void {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.endsWith('/vendors')) {
        return Promise.resolve({
          data: {
            total_vendors: 1,
            vendors: [{ vendor_name: 'Shop', total_spent: '100.00', average_cost: '50.00', service_count: 2, service_types: [] }],
          },
        })
      }
      if (url.endsWith('/seasonal')) {
        return Promise.resolve({
          data: {
            annual_average: '100.00',
            seasons: [{ season: 'Winter', total_cost: '100.00', average_cost: '50.00', service_count: 2, common_services: [], variance_from_annual: '0' }],
          },
        })
      }
      if (url.includes('/tires')) return Promise.reject(new Error('no tires'))
      if (url.includes('/fuel-blends')) return Promise.reject(new Error('no fuel blends'))
      return Promise.resolve({ data: EVERY_CHART })
    })
  }

  // One entry that every tooltip's content() can read from.
  const HOVER = [
    {
      name: 'Fuel',
      dataKey: 'Fuel',
      value: 12,
      color: 'var(--color-chart-2)',
      payload: { lPer100km: 9.5, odometer_km: 1000, lPerHr: 2, costPerHr: 3, vendor: 'Shop', spending: 100, services: 2, season: 'Winter', cost: 100, avgCost: 50 },
    },
  ]

  it('renders all 10 tooltip boxes on surface tokens with muted lines as a class', async () => {
    captured.tooltipPayload = HOVER
    respondWithEverything()
    renderAnalytics()
    await screen.findByText('vehicle.seasonalSpendingPatterns')
    await screen.findByText('vehicle.spendingByVendor')

    const hosts = screen.getAllByTestId('tooltip-host')
    expect(hosts).toHaveLength(10)
    for (const host of hosts) {
      const box = host.firstElementChild as HTMLElement
      expect(box).not.toBeNull()
      expect(box.style.backgroundColor).not.toBe('rgb(26, 31, 40)')
      expect(box.className).toContain('bg-surface-2')
      // the old muted grey was an inline #9ca3af
      expect(host.innerHTML).not.toContain('156, 163, 175')
      expect(host.innerHTML.toLowerCase()).not.toContain('#9ca3af')
    }
    // and the muted lines survive as the token class (not just dropped)
    expect(hosts.filter((h) => h.querySelector('.text-text-mute')).length).toBeGreaterThanOrEqual(8)

    // Vendors and seasonal answer here; only the tires and fuel blends fail.
    await sideFetchesFailed('tire', 'fuel blend')
  })

  it('colours the stacked monthly bars by category, Service on Maintenance blue', async () => {
    respondWithEverything()
    renderAnalytics()
    await screen.findByText('vehicle.monthlyCostTrend')
    const fills = Object.fromEntries(
      screen.getAllByTestId('bar-series').map((el) => [el.textContent, el.getAttribute('data-fill')])
    )
    expect(fills).toMatchObject({
      'vehicle.categoryService': 'var(--color-chart-1)',
      'vehicle.categoryFuel': 'var(--color-chart-2)',
      'vehicle.categoryFinancing': 'var(--color-chart-6)',
      'vehicle.categorySpotRental': 'var(--color-chart-4)',
    })

    // Vendors and seasonal answer here; only the tires and fuel blends fail.
    await sideFetchesFailed('tire', 'fuel blend')
  })
})

describe('Analytics: stacked segments get a 2px gap in their panel colour', () => {
  it('strokes the monthly stack with the card surface and the spot-rental stack with the page bg', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.endsWith('/vendors') || url.endsWith('/seasonal') || url.includes('/tires') || url.includes('/fuel-blends')) {
        return Promise.reject(new Error('n/a'))
      }
      return Promise.resolve({
        data: {
          ...WITH_FINANCING,
          vehicle_type: 'RV',
          spot_rental_analysis: {
            total_cost: '500.00',
            billing_count: 1,
            monthly_average: '500.00',
            monthly_trend: [{ year: 2026, month: 1, month_name: 'January', total_cost: 500, monthly_rate: 400, electric: 60, water: 20, waste: 20 }],
          },
        },
      })
    })
    renderAnalytics()
    await screen.findByText('vehicle.monthlySpotRentalCosts')
    const bars = Object.fromEntries(
      screen.getAllByTestId('bar-series').map((el) => [el.textContent, [el.getAttribute('data-stroke'), el.getAttribute('data-stroke-width')]])
    )
    for (const k of ['vehicle.categoryService', 'vehicle.categoryFuel', 'vehicle.categoryFinancing', 'vehicle.categorySpotRental']) {
      expect(bars[k], k).toEqual(['var(--color-surface)', '2'])
    }
    for (const k of ['vehicle.monthlyRate', 'vehicle.electric', 'vehicle.water', 'vehicle.waste']) {
      expect(bars[k], k).toEqual(['var(--color-bg)', '2'])
    }

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})

describe('Analytics: the cost trend key matches its lines', () => {
  it('draws each key swatch with the same colour and dash as its line', async () => {
    respondWith(WITH_LEASE_ONLY_MONTHS)
    renderAnalytics()
    await screen.findByText('vehicle.costTrendsTitle')
    const keys: Array<[string, string]> = [
      ['vehicle.legendLineActual', 'actualCost'],
      ['vehicle.legendLine3m', 'rollingAvg3m'],
      ['vehicle.legendLine6m', 'rollingAvg6m'],
    ]
    const dashes = new Set<string>()
    for (const [label, dataKey] of keys) {
      const line = screen.getByText(label).parentElement!.querySelector('svg line')
      expect(line, label).not.toBeNull()
      expect(line!.getAttribute('stroke'), label).toBe(captured.lines[dataKey].stroke)
      expect(line!.getAttribute('stroke-dasharray') ?? undefined, label).toBe(captured.lines[dataKey].strokeDasharray)
      dashes.add(line!.getAttribute('stroke-dasharray') ?? 'solid')
    }
    // the three keys are tellable apart
    expect(dashes.size).toBe(3)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})

describe('Analytics: service cost by category', () => {
  it('shows service cost by category from the analytics response', async () => {
    respondWith({
      ...WITH_FINANCING,
      cost_analysis: {
        ...WITH_FINANCING.cost_analysis,
        service_category_breakdown: [
          { category: 'Maintenance', amount: '900.00' },
          { category: 'Upgrades', amount: '300.00' },
        ],
      },
    })
    renderAnalytics()

    expect(await screen.findByText('vehicle.serviceCostByCategory')).toBeInTheDocument()
    expect(screen.getAllByTestId('service-category-row')).toHaveLength(2)
    // The card sits above the Cost Breakdown grid.
    const card = screen.getByText('vehicle.serviceCostByCategory')
    const costBreakdown = screen.getByText('vehicle.costByServiceType')
    expect(card.compareDocumentPosition(costBreakdown) & Node.DOCUMENT_POSITION_FOLLOWING).toBe(Node.DOCUMENT_POSITION_FOLLOWING)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('hides the card for a cached copy without the field', async () => {
    // An offline copy saved before the field existed, read back while offline.
    const { service_category_breakdown: _dropped, ...oldCostAnalysis } = WITH_FINANCING.cost_analysis
    localStorage.setItem(
      'analytics-cache-1-V1',
      JSON.stringify({ timestamp: Date.now(), data: { ...WITH_FINANCING, cost_analysis: oldCostAnalysis } }),
    )
    mockedApiGet.mockRejectedValue(new Error('offline'))
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
    try {
      renderAnalytics()

      expect(await screen.findByText('vehicle.offlineCached')).toBeInTheDocument()
      expect(screen.getByText('vehicle.costByServiceType')).toBeInTheDocument()
      expect(screen.queryByText('vehicle.serviceCostByCategory')).not.toBeInTheDocument()

      await sideFetchesFailed(...FULL_PAGE_LOAD)
    } finally {
      Object.defineProperty(navigator, 'onLine', { value: true, configurable: true })
      localStorage.removeItem('analytics-cache-1-V1')
    }
  })
})
