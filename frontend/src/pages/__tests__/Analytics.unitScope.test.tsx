/**
 * The vehicle analytics page scopes itself to the vehicle's odometer unit
 * (#172) from the analytics response, so it loads once behind one spinner.
 * Ported from the old route wrapper's test, which fetched the whole vehicle
 * first just to read `distance_unit`.
 *
 * The account here is metric throughout, and every vehicle that should read in
 * miles is a `mi` vehicle, so a page that falls back to the account shows km
 * and fails.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, cleanup, fireEvent, waitFor, within } from '@testing-library/react'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import type { ReactNode } from 'react'
import type { VehicleAnalytics } from '../../types/analytics'
import { METRIC_UNITS } from '../../__tests__/factories'
import { FULL_PAGE_LOAD, silenceSideFetchLogs } from '../../__tests__/analyticsSideFetches'
import { deferred } from '../../__tests__/deferred'
import { readCachedAnalytics } from '../../utils/analyticsCache'
import { announcer } from '../../__tests__/statusAnnouncer'

vi.mock('recharts', () => {
  const Pass = ({ children }: { children?: ReactNode }) => <>{children}</>
  return {
    ResponsiveContainer: Pass,
    LineChart: Pass,
    BarChart: Pass,
    PieChart: Pass,
    RadarChart: Pass,
    Line: () => null,
    Bar: () => null,
    Pie: () => null,
    Cell: () => null,
    Radar: () => null,
    PolarGrid: () => null,
    PolarAngleAxis: () => null,
    PolarRadiusAxis: () => null,
    XAxis: () => null,
    YAxis: () => null,
    CartesianGrid: () => null,
    Tooltip: () => null,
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

// Keeps interpolated values, so the distance line shows its unit. `t` lives at
// module scope because the page lists it in effect deps.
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

// The real unit hooks run against a metric account. `user` is swapped per test
// for the account-switch case.
const authValue = {
  user: { id: 1, unit_preference: 'metric', show_both_units: false, resolved_units: METRIC_UNITS },
  isAuthenticated: true,
  defaultUnitPrefs: null,
  authMode: 'local',
  offlineOwner: '1',
}
const USER_A = authValue.user
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => authValue }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US' }),
}))
vi.mock('../../hooks/useCurrencySymbol', () => ({ useCurrencySymbol: () => '$' }))
vi.mock('../../hooks/useDateLocale', () => ({ useDateLocale: () => 'en-US' }))

import api from '../../services/api'
import Analytics from '../Analytics'
import StatusAnnouncer from '../../components/StatusAnnouncer'

const mockedApiGet = vi.mocked(api).get

// 160.9344 km is exactly 100 mi, and reads 161 km on the account.
const MI_LINE = 'vehicle.distanceDriven (100 mi)'
const KM_LINE = 'vehicle.distanceDriven (161 km)'

function baseAnalytics(overrides: Partial<VehicleAnalytics> = {}): VehicleAnalytics {
  return {
    vehicle_name: 'Test Car',
    vehicle_type: 'Car',
    distance_unit: null,
    vin: 'V1',
    days_owned: 100,
    total_km_driven: '160.9344',
    average_km_per_month: null,
    cost_analysis: {
      total_cost: '100.00',
      average_monthly_cost: '10.00',
      months_tracked: 10,
      service_count: 0,
      fuel_count: 2,
      def_count: 0,
      cost_per_km: '0.02',
      rolling_avg_3m: null,
      rolling_avg_6m: null,
      rolling_avg_12m: null,
      trend_direction: 'stable',
      total_service_cost: '0.00',
      total_fuel_cost: '100.00',
      total_def_cost: '0.00',
      total_financing_cost: '0.00',
      monthly_breakdown: [],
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
    ...overrides,
  } satisfies VehicleAnalytics
}

/** Answers the analytics request; vendors, seasonal, tires and fuel blends fail, which the page shrugs off. */
function respondWith(analytics: VehicleAnalytics): void {
  mockedApiGet.mockImplementation((url: string) => {
    if (url === `/analytics/vehicles/${analytics.vin}`) return Promise.resolve({ data: analytics })
    return Promise.reject(new Error(`unmocked ${url}`))
  })
}

/** Every path the page requested, exactly as passed to api.get. */
function requestedPaths(): string[] {
  return mockedApiGet.mock.calls.map(([url]) => String(url))
}

function renderAt(vin: string): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[`/vehicles/${vin}/analytics`]}>
      <Link to="/vehicles/B/analytics">go to B</Link>
      <Link to="/vehicles/V1/analytics">go to V1</Link>
      <Routes>
        <Route path="/vehicles/:vin/analytics" element={<Analytics />} />
      </Routes>
    </MemoryRouter>,
  )
}

type AnalyticsAnswer = { data: VehicleAnalytics }

function setOnline(value: boolean): void {
  Object.defineProperty(navigator, 'onLine', { value, configurable: true })
}

// Each test checks the page logged the side fetches its fixture failed.
const sideFetchesFailed = silenceSideFetchLogs()

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  // Copies are only kept while the marker names their account (#332).
  localStorage.setItem('offline-data-owner', '1')
  setOnline(true)
  authValue.user = USER_A
  authValue.offlineOwner = '1'
})

afterEach(() => {
  cleanup()
  setOnline(true)
})

describe('Analytics: the vehicle unit comes from the analytics response', () => {
  it('a mi vehicle reads in miles on a metric account, from one request', async () => {
    respondWith(baseAnalytics({ distance_unit: 'mi' }))
    renderAt('V1')

    expect(screen.getByText('vehicle.loading')).toBeInTheDocument()
    expect(await screen.findByText(MI_LINE)).toBeInTheDocument()
    expect(screen.queryByText(KM_LINE)).not.toBeInTheDocument()

    // Exact paths: the page also asks for /vendors and /seasonal under the same prefix.
    const paths = requestedPaths()
    expect(paths.filter((p) => p === '/analytics/vehicles/V1')).toHaveLength(1)
    expect(paths.filter((p) => p === '/vehicles/V1')).toHaveLength(0)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('says it is loading through the status region until the first answer lands', async () => {
    const answer = deferred<AnalyticsAnswer>()
    mockedApiGet.mockImplementation((url: string) =>
      url === '/analytics/vehicles/V1' ? answer.promise : Promise.reject(new Error(`unmocked ${url}`)),
    )
    render(<StatusAnnouncer />)
    const { container } = renderAt('V1')
    const region = announcer()
    expect(region.textContent).toBe('vehicle.loadingAria')
    // The full-page spinner keeps its text, but isn't a status region itself.
    expect(within(container).getByText('vehicle.loading')).toBeInTheDocument()
    expect(within(container).queryByRole('status')).not.toBeInTheDocument()

    await act(async () => {
      answer.resolve({ data: baseAnalytics() })
    })
    expect(await screen.findByText(KM_LINE)).toBeInTheDocument()
    expect(region).toBeEmptyDOMElement()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('a vehicle with no unit follows the account', async () => {
    respondWith(baseAnalytics({ distance_unit: null }))
    renderAt('V1')

    expect(await screen.findByText(KM_LINE)).toBeInTheDocument()
    expect(screen.queryByText(MI_LINE)).not.toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('offline, the cached copy scopes the page from its own distance_unit', async () => {
    mockedApiGet.mockRejectedValue(new Error('offline'))
    setOnline(false)
    localStorage.setItem(
      'analytics-cache-1-V1',
      JSON.stringify({ timestamp: Date.now(), data: baseAnalytics({ distance_unit: 'mi' }) }),
    )
    renderAt('V1')

    expect(await screen.findByText(MI_LINE)).toBeInTheDocument()
    expect(screen.getByText('vehicle.offlineCached')).toBeInTheDocument()
    expect(screen.queryByText(KM_LINE)).not.toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('offline, a cached copy from before the field existed reads in account units', async () => {
    mockedApiGet.mockRejectedValue(new Error('offline'))
    setOnline(false)
    // Written before distance_unit rode along, so the key is missing outright.
    const { distance_unit: _dropped, ...legacy } = baseAnalytics()
    localStorage.setItem('analytics-cache-1-V1', JSON.stringify({ timestamp: Date.now(), data: legacy }))
    renderAt('V1')

    expect(await screen.findByText(KM_LINE)).toBeInTheDocument()
    // No full-page spinner left. The anomalies card's own status region stays, empty.
    expect(screen.queryByText('vehicle.loading')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
    expect(screen.queryByText(MI_LINE)).not.toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it("A's late response never sets B's unit", async () => {
    // A is km and B is mi on a km account. If A's late report replaced B's scope,
    // B would drop to the account's km and this would fail.
    const deferred = new Map<string, (data: VehicleAnalytics) => void>()
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/analytics/vehicles/A' || url === '/analytics/vehicles/B') {
        return new Promise((resolve) => {
          deferred.set(url, (data) => resolve({ data }))
        })
      }
      return Promise.reject(new Error(`unmocked ${url}`))
    })
    renderAt('A')
    expect(deferred.has('/analytics/vehicles/A')).toBe(true)

    fireEvent.click(screen.getByText('go to B'))
    expect(deferred.has('/analytics/vehicles/B')).toBe(true)

    await act(async () => {
      deferred.get('/analytics/vehicles/B')?.(
        baseAnalytics({ vin: 'B', distance_unit: 'mi', total_km_driven: '160.9344' }),
      )
    })
    expect(await screen.findByText(MI_LINE)).toBeInTheDocument()

    await act(async () => {
      deferred.get('/analytics/vehicles/A')?.(
        baseAnalytics({ vin: 'A', distance_unit: 'km', total_km_driven: '1000' }),
      )
    })
    expect(screen.getByText(MI_LINE)).toBeInTheDocument()
    expect(screen.queryByText(KM_LINE)).not.toBeInTheDocument()
    expect(screen.queryByText(/vehicle\.distanceDriven \(1,000 km\)/)).not.toBeInTheDocument()

    // A's page asked for its vendors and seasonal before the switch, and never got to tires or fuel blends.
    await sideFetchesFailed('vendor', 'seasonal', 'vendor', 'seasonal', 'tire', 'fuel blend')
  })

  it('a late answer for a page we already left sets neither the unit nor the cache', async () => {
    // A (V1) is km. Its first page's request is still out when we go to B and
    // back, and then it answers mi. That answer belongs to a page that's gone.
    const firstA = deferred<AnalyticsAnswer>()
    let aRequests = 0
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/analytics/vehicles/V1') {
        aRequests += 1
        return aRequests === 1 ? firstA.promise : Promise.resolve({ data: baseAnalytics({ distance_unit: 'km' }) })
      }
      if (url === '/analytics/vehicles/B') {
        return Promise.resolve({ data: baseAnalytics({ vin: 'B', distance_unit: 'mi' }) })
      }
      return Promise.reject(new Error(`unmocked ${url}`))
    })
    renderAt('V1')

    fireEvent.click(screen.getByText('go to B'))
    expect(await screen.findByText(MI_LINE)).toBeInTheDocument()
    fireEvent.click(screen.getByText('go to V1'))
    expect(await screen.findByText(KM_LINE)).toBeInTheDocument()
    expect(aRequests).toBe(2)
    expect(readCachedAnalytics('1', 'V1')?.distance_unit).toBe('km')

    await act(async () => {
      firstA.resolve({ data: baseAnalytics({ distance_unit: 'mi' }) })
    })
    expect(screen.getByText(KM_LINE)).toBeInTheDocument()
    expect(screen.queryByText(MI_LINE)).not.toBeInTheDocument()
    // The second A's snapshot stays.
    expect(readCachedAnalytics('1', 'V1')?.distance_unit).not.toBe('mi')

    // The first A page never got to tires or fuel blends; B and the second A both did.
    await sideFetchesFailed('vendor', 'seasonal', 'vendor', 'seasonal', 'tire', 'fuel blend', 'vendor', 'seasonal', 'tire', 'fuel blend')
  })
})

describe('Analytics: the offline copy belongs to one account', () => {
  const ERROR_PANEL = 'vehicle.loadAction'

  function goOffline(): void {
    mockedApiGet.mockRejectedValue(new Error('offline'))
    setOnline(false)
  }

  it("online, the copy is written under the account's own key", async () => {
    respondWith(baseAnalytics({ distance_unit: 'mi' }))
    renderAt('V1')

    expect(await screen.findByText(MI_LINE)).toBeInTheDocument()
    expect(localStorage.getItem('analytics-cache-1-V1')).not.toBeNull()
    expect(localStorage.getItem('analytics-cache-V1')).toBeNull()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it("another account on the same browser doesn't get it", async () => {
    // Account 1 loads it online, which writes the copy.
    respondWith(baseAnalytics({ distance_unit: 'mi' }))
    renderAt('V1')
    expect(await screen.findByText(MI_LINE)).toBeInTheDocument()
    cleanup()

    // Account 2 opens the same VIN offline.
    goOffline()
    authValue.user = { ...USER_A, id: 2 }
    authValue.offlineOwner = '2'
    renderAt('V1')

    expect(await screen.findByText(new RegExp(ERROR_PANEL))).toBeInTheDocument()
    expect(screen.queryByText(MI_LINE)).not.toBeInTheDocument()
    expect(screen.queryByText('vehicle.offlineCached')).not.toBeInTheDocument()

    // Two pages, and the offline one stops at the error panel before any tires or fuel blends.
    await sideFetchesFailed('vendor', 'seasonal', 'tire', 'fuel blend', 'vendor', 'seasonal')
  })

  it('an old copy keyed by VIN alone is never read', async () => {
    goOffline()
    localStorage.setItem(
      'analytics-cache-V1',
      JSON.stringify({ timestamp: Date.now(), data: baseAnalytics({ distance_unit: 'mi' }) }),
    )
    renderAt('V1')

    expect(await screen.findByText(new RegExp(ERROR_PANEL))).toBeInTheDocument()
    expect(screen.queryByText(MI_LINE)).not.toBeInTheDocument()

    // The error panel, so no tire or fuel blend section to load.
    await sideFetchesFailed('vendor', 'seasonal')
  })

  it('a corrupt copy shows the error panel and throws nothing', async () => {
    goOffline()
    localStorage.setItem('analytics-cache-1-V1', '{not json')
    const unhandled = vi.fn()
    window.addEventListener('unhandledrejection', unhandled)
    try {
      renderAt('V1')

      expect(await screen.findByText(new RegExp(ERROR_PANEL))).toBeInTheDocument()
      expect(screen.queryByRole('status')).not.toBeInTheDocument()
      // Give a stray rejection a turn to surface before checking for one.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0))
      })
      expect(unhandled).not.toHaveBeenCalled()

      await sideFetchesFailed('vendor', 'seasonal')
    } finally {
      window.removeEventListener('unhandledrejection', unhandled)
    }
  })

  it('picked away from the cached window, the banner says which window it holds', async () => {
    respondWith(baseAnalytics())
    renderAt('V1')
    expect(await screen.findByText(KM_LINE)).toBeInTheDocument()

    goOffline()
    fireEvent.change(screen.getByLabelText('vehicle.anomalyRange'), { target: { value: '3m' } })

    expect(
      await screen.findByText('vehicle.offlineCachedRange (vehicle.anomalyRange12m)'),
    ).toBeInTheDocument()
    expect(screen.queryByText('vehicle.offlineCached')).not.toBeInTheDocument()

    // The page stays up through the range change, so the tire and fuel blend sections load once.
    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('the cached banner stays while a refetch is out', async () => {
    goOffline()
    localStorage.setItem('analytics-cache-1-V1', JSON.stringify({ timestamp: Date.now(), data: baseAnalytics() }))
    renderAt('V1')
    expect(await screen.findByText('vehicle.offlineCached')).toBeInTheDocument()

    const refetch = deferred<AnalyticsAnswer>()
    mockedApiGet.mockImplementation((url: string) =>
      url === '/analytics/vehicles/V1' ? refetch.promise : Promise.reject(new Error(`unmocked ${url}`)),
    )
    fireEvent.change(screen.getByLabelText('vehicle.anomalyRange'), { target: { value: '3m' } })
    // Still the cached copy on screen, so still the banner (now naming its window).
    expect(screen.getByText(/vehicle\.offlineCached/)).toBeInTheDocument()

    // Back online, a fresh answer replaces the copy and the banner goes.
    setOnline(true)
    await act(async () => {
      refetch.resolve({ data: baseAnalytics() })
    })
    expect(screen.queryByText(/vehicle\.offlineCached/)).not.toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it("a stale answer for an older window doesn't clear the cached banner", async () => {
    goOffline()
    localStorage.setItem('analytics-cache-1-V1', JSON.stringify({ timestamp: Date.now(), data: baseAnalytics() }))
    renderAt('V1')
    expect(await screen.findByText('vehicle.offlineCached')).toBeInTheDocument()

    // 3m is slow, 6m fails offline and falls back to the cached copy.
    const slow = deferred<AnalyticsAnswer>()
    mockedApiGet.mockImplementation((url: string, config?: { params?: unknown }) => {
      const range = (config?.params as { anomaly_range?: string } | undefined)?.anomaly_range
      if (url === '/analytics/vehicles/V1' && range === '3m') return slow.promise
      return Promise.reject(new Error(`unmocked ${url} ${range ?? ''}`))
    })
    const select = screen.getByLabelText('vehicle.anomalyRange')
    fireEvent.change(select, { target: { value: '3m' } })
    fireEvent.change(select, { target: { value: '6m' } })
    // The card's status empties once 6m has landed on the cached copy.
    await waitFor(() => expect(screen.getByRole('status')).toBeEmptyDOMElement())

    // 3m answers fresh, but 6m is the window on screen, so the cached copy and its banner stay.
    await act(async () => {
      slow.resolve({ data: baseAnalytics({ distance_unit: 'mi' }) })
    })
    expect(screen.getByText(/vehicle\.offlineCached/)).toBeInTheDocument()
    expect(screen.getByText(KM_LINE)).toBeInTheDocument()
    expect(screen.queryByText(MI_LINE)).not.toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})
