import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import type { ReactNode } from 'react'
import type { VehicleAnalytics, AnomalyAlert } from '../../types/analytics'
import { METRIC_UNITS } from '../../__tests__/factories'
import { FULL_PAGE_LOAD, silenceSideFetchLogs } from '../../__tests__/analyticsSideFetches'
import { deferred, type Deferred } from '../../__tests__/deferred'

// ─────────────────────────────────────────────────────────────────────────────
// Issue #131 regression: the vehicle Analytics page rendered `alert.message`,
// an English-only sentence the backend composes (now deprecated in the API).
// With PLN selected every other value on the page formatted as zł and that one
// line still said "$3400.00". The fixtures' messages carry a "$", so rendering
// one would put a "$" on the page.
//
// This file needs its own react-i18next mock: the global one in
// __tests__/setup.ts is `t: key => key` and DISCARDS interpolation, so under it
// the currency-formatted values never reach the DOM and an assertion about
// them cannot fail. Here `t` appends the options, so the test can see exactly
// what was interpolated. vi.mock is file-scoped, so this does not disturb
// Analytics.hours.test.tsx.
// ─────────────────────────────────────────────────────────────────────────────
// t and i18n keep one identity, like the real hook's: the page lists t in its
// fetch's deps, and a fresh t every render re-fetched the analytics forever.
vi.mock('react-i18next', () => {
  const t = (key: string, opts?: Record<string, unknown>) =>
    opts ? `${key}|${JSON.stringify(opts)}` : key
  const i18n = { language: 'pl', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

vi.mock('recharts', () => {
  const Pass = ({ children }: { children?: ReactNode }) => <>{children}</>
  return {
    ResponsiveContainer: Pass, LineChart: Pass, BarChart: Pass, PieChart: Pass,
    RadarChart: Pass, Line: () => null, Bar: () => null, Pie: () => null,
    Cell: () => null, Radar: () => null, PolarGrid: () => null,
    PolarAngleAxis: () => null, PolarRadiusAxis: () => null, XAxis: () => null,
    YAxis: () => null, CartesianGrid: () => null, Tooltip: () => null, Legend: () => null,
  }
})

vi.mock('../../services/api', () => ({
  default: {
    get: vi.fn(), post: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { headers: { common: {} } },
  },
}))

vi.mock('../../hooks/useUnitPreference', () => {
  const pref = () => ({
    system: 'metric',
    showBoth: false,
    gallonStandard: 'us',
    // The RESOLVED set, not just the collapsed system: this component reads
    // its distance through `useUnitFormat()`, which closes over `units`.
    units: METRIC_UNITS,
  })
  return { useUnitPreference: pref, useAccountUnitPreference: pref }
})
// The reporter's configuration: Polish złoty.
// The page files its offline copy under the signed-in account.
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 1 }, authMode: 'local', offlineOwner: '1' }) }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'PLN', locale: 'pl-PL' }),
}))
vi.mock('../../hooks/useCurrencySymbol', () => ({ useCurrencySymbol: () => 'zł' }))
vi.mock('../../hooks/useDateLocale', () => ({ useDateLocale: () => 'pl-PL' }))

import api from '../../services/api'
import Analytics from '../Analytics'

const mockedApiGet = vi.mocked(api).get

/** The shape analytics.py emits. The message carries a "$" so rendering it would show one. */
const ABOVE: AnomalyAlert = {
  month: '2025-08',
  amount: '3400.00',
  baseline: '1028.62',
  deviation_percent: '230.53',
  severity: 'critical',
  message: 'Spending in August 2025 was $3400.00, 230.5% above your average of $1028.62.',
} as unknown as AnomalyAlert

const BELOW: AnomalyAlert = {
  month: '2025-03',
  amount: '120.00',
  baseline: '1028.62',
  deviation_percent: '-88.33',
  severity: 'warning',
  message: 'Spending in March 2025 was $120.00, 88.3% below your average of $1028.62.',
} as unknown as AnomalyAlert

function analyticsWith(anomalies: AnomalyAlert[]): VehicleAnalytics {
  return {
    vehicle_name: 'Ram', vehicle_type: 'Truck', distance_unit: null, vin: 'V1', days_owned: 100,
    total_km_driven: null, average_km_per_month: null,
    cost_analysis: {
      total_cost: '0.00', average_monthly_cost: '0.00', months_tracked: 0,
      service_count: 0, fuel_count: 0, def_count: 0, cost_per_km: null,
      rolling_avg_3m: null, rolling_avg_6m: null, rolling_avg_12m: null,
      trend_direction: 'stable', total_service_cost: '0.00',
      total_fuel_cost: '0.00', total_def_cost: '0.00',
      monthly_breakdown: [], service_type_breakdown: [], service_category_breakdown: [], anomalies,
    },
    cost_projection: {
      monthly_average: '0.00', six_month_projection: '0.00',
      twelve_month_projection: '0.00', assumptions: '',
    },
    fuel_economy: {
      average_l_per_100km: null, best_l_per_100km: null, worst_l_per_100km: null,
      recent_l_per_100km: null, trend: 'stable', data_points: [],
    },
    hours_economy: {
      average_l_per_hr: null, average_cost_per_hr: null, best_l_per_hr: null,
      worst_l_per_hr: null, recent_l_per_hr: null, recent_cost_per_hr: null,
      trend: 'stable', data_points: [],
    },
    hours_accumulated: [], fuel_alerts: [], service_history: [], predictions: [],
    propane_analysis: null, spot_rental_analysis: null, def_analysis: null,
  } as unknown as VehicleAnalytics
}

function renderPage(): void {
  render(
    <MemoryRouter initialEntries={['/vehicles/V1/analytics']}>
      <Routes>
        <Route path="/vehicles/:vin/analytics" element={<Analytics />} />
      </Routes>
    </MemoryRouter>,
  )
}

/** Fails the four side fetches, which the page logs and carries on from. Null for any other path. */
function failSideFetch(url: string): Promise<never> | null {
  if (url.endsWith('/vendors')) return Promise.reject(new Error('no vendors'))
  if (url.endsWith('/seasonal')) return Promise.reject(new Error('no seasonal'))
  if (url.endsWith('/tires')) return Promise.reject(new Error('no tires'))
  if (url.endsWith('/fuel-blends')) return Promise.reject(new Error('no fuel blends'))
  return null
}

function renderWith(anomalies: AnomalyAlert[]): void {
  mockedApiGet.mockImplementation(
    (url: string) => failSideFetch(url) ?? Promise.resolve({ data: analyticsWith(anomalies) }),
  )
  renderPage()
}

type AnalyticsAnswer = { data: VehicleAnalytics }

/**
 * Answers the analytics request by its anomaly_range, so each window can be
 * slow, quick or failing on its own. Side fetches fail, as in renderWith.
 */
function respondByRange(answers: Partial<Record<string, () => Promise<AnalyticsAnswer>>>): void {
  mockedApiGet.mockImplementation((url: string, config?: { params?: unknown }) => {
    const sideFetch = failSideFetch(url)
    if (sideFetch) return sideFetch
    const range = (config?.params as { anomaly_range?: string } | undefined)?.anomaly_range ?? ''
    const answer = answers[range]
    return answer ? answer() : Promise.reject(new Error(`no answer for window ${range}`))
  })
}

/** The anomaly list, found from one of its sentences. It's the part that carries aria-busy. */
function anomalyListOf(sentence: RegExp): Element | null {
  return screen.getByText(sentence).closest('[aria-busy]')
}

// The fixture fails all four side fetches, and each test checks the page logged them.
const sideFetchesFailed = silenceSideFetchLogs()

beforeEach(() => vi.clearAllMocks())
afterEach(() => cleanup())

describe('Analytics — spending anomalies (issue #131)', () => {
  it('never renders the backend-composed message', async () => {
    renderWith([ABOVE])
    await waitFor(() => expect(screen.getByText('vehicle.spendingAnomalies')).toBeInTheDocument())

    // The literal defect: this sentence must not reach the DOM.
    expect(screen.queryByText(/Spending in August 2025 was/)).not.toBeInTheDocument()
    expect(document.body.textContent).not.toContain('$')

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('formats the anomaly figures in the configured currency', async () => {
    renderWith([ABOVE])
    const sentence = await screen.findByText(/vehicle\.anomalyAbove/)

    // formatCurrency(PLN, pl-PL) — assert on the symbol, not exact spacing:
    // pl-PL uses a non-breaking space as the group separator.
    expect(sentence.textContent).toMatch(/zł/)
    expect(sentence.textContent).not.toMatch(/\$/)
    // Both figures come through, not just the total.
    expect(sentence.textContent).toMatch(/3400/)
    expect(sentence.textContent).toMatch(/1028/)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('picks the above/below variant from the sign and interpolates an absolute deviation', async () => {
    renderWith([ABOVE, BELOW])
    await waitFor(() => expect(screen.getByText('vehicle.spendingAnomalies')).toBeInTheDocument())

    const above = screen.getByText(/vehicle\.anomalyAbove/)
    expect(above.textContent).toMatch(/"deviation":"230\.5"/)

    // Negative deviation must select `anomalyBelow` AND drop the sign — the
    // direction is carried by the wording, so "-88.3% below" would double it.
    const below = screen.getByText(/vehicle\.anomalyBelow/)
    expect(below.textContent).toMatch(/"deviation":"88\.3"/)
    expect(below.textContent).not.toMatch(/-88/)

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('localises the month heading and translates the severity chip', async () => {
    renderWith([ABOVE])
    await waitFor(() => expect(screen.getByText('vehicle.spendingAnomalies')).toBeInTheDocument())

    // "2025-08" -> a localised month/year, never the raw ISO fragment.
    expect(screen.queryByText('2025-08')).not.toBeInTheDocument()
    expect(screen.getByText(/2025/)).toBeInTheDocument()
    // Severity goes through t() rather than rendering the raw enum. Regex,
    // not exact text: this file's `t` mock appends the options object, so the
    // node reads `vehicle.severity.critical|{"defaultValue":"critical"}`.
    expect(screen.getByText(/^vehicle\.severity\.critical/)).toBeInTheDocument()
    expect(screen.queryByText('critical')).not.toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})

describe('Analytics: changing the anomalies window', () => {
  const quick = (anomalies: AnomalyAlert[]) => (): Promise<AnalyticsAnswer> =>
    Promise.resolve({ data: analyticsWith(anomalies) })

  it('a window change keeps the page up and shows loading on the anomalies card', async () => {
    const pending = deferred<AnalyticsAnswer>()
    respondByRange({ '12m': quick([ABOVE]), '3m': () => pending.promise })
    renderPage()

    await screen.findByText(/vehicle\.anomalyAbove/)
    const select = screen.getByLabelText('vehicle.anomalyRange')
    const list = anomalyListOf(/vehicle\.anomalyAbove/)
    // The card's status region is there and empty before anything loads, so
    // screen readers see the loading line arrive in it.
    const status = screen.getByRole('status')
    expect(status).toBeEmptyDOMElement()
    fireEvent.change(select, { target: { value: '3m' } })
    expect(screen.getByLabelText('vehicle.anomalyRange')).toBe(select) // never unmounted
    expect(screen.getByText(/vehicle\.anomalyAbove/)).toBeInTheDocument()
    expect(list).toHaveAttribute('aria-busy', 'true')
    // The card's own spinner by its heading, not the full-page one. It sits
    // outside the busy list, or a screen reader could hold it back.
    expect(screen.getByRole('status')).toBe(status)
    expect(status).toHaveTextContent('vehicle.loading')
    expect(screen.getByText('vehicle.spendingAnomalies').parentElement).toContainElement(status)
    expect(status.closest('[aria-busy="true"]')).toBeNull()

    await act(async () => {
      pending.resolve({ data: analyticsWith([BELOW]) })
    })
    expect(await screen.findByText(/vehicle\.anomalyBelow/)).toBeInTheDocument()
    expect(list).toHaveAttribute('aria-busy', 'false')
    expect(status).toBeEmptyDOMElement()

    // One tire line and one fuel blend line: neither section remounted.
    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('the custom date boxes stay put while their window loads', async () => {
    const customs: Array<Deferred<AnalyticsAnswer>> = []
    respondByRange({
      '12m': quick([ABOVE]),
      custom: () => {
        const answer = deferred<AnalyticsAnswer>()
        customs.push(answer)
        return answer.promise
      },
    })
    renderPage()
    await screen.findByText(/vehicle\.anomalyAbove/)

    fireEvent.change(screen.getByLabelText('vehicle.anomalyRange'), { target: { value: 'custom' } })
    fireEvent.change(screen.getByLabelText('vehicle.anomalyStart'), { target: { value: '2025-01-01' } })
    expect(screen.getByLabelText('vehicle.anomalyStart')).toHaveValue('2025-01-01')

    await act(async () => {
      for (const answer of customs) answer.resolve({ data: analyticsWith([BELOW]) })
    })
    expect(await screen.findByText(/vehicle\.anomalyBelow/)).toBeInTheDocument()
    expect(screen.getByLabelText('vehicle.anomalyStart')).toHaveValue('2025-01-01')

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('a slow answer for an older window never replaces a newer one', async () => {
    const slow = deferred<AnalyticsAnswer>()
    respondByRange({ '12m': quick([ABOVE]), '3m': () => slow.promise, '6m': quick([BELOW]) })
    renderPage()
    await screen.findByText(/vehicle\.anomalyAbove/)
    const select = screen.getByLabelText('vehicle.anomalyRange')

    fireEvent.change(select, { target: { value: '3m' } })
    fireEvent.change(select, { target: { value: '6m' } })
    expect(await screen.findByText(/vehicle\.anomalyBelow/)).toBeInTheDocument()

    await act(async () => {
      slow.resolve({ data: analyticsWith([ABOVE]) })
    })
    expect(screen.queryByText(/vehicle\.anomalyAbove/)).not.toBeInTheDocument()
    expect(screen.getByText(/vehicle\.anomalyBelow/)).toBeInTheDocument()
    expect(anomalyListOf(/vehicle\.anomalyBelow/)).toHaveAttribute('aria-busy', 'false')

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })

  it('an older window failing while the newest is out sets no error and keeps the list busy', async () => {
    const older = deferred<AnalyticsAnswer>()
    const newest = deferred<AnalyticsAnswer>()
    respondByRange({ '12m': quick([ABOVE]), '3m': () => older.promise, '6m': () => newest.promise })
    renderPage()
    await screen.findByText(/vehicle\.anomalyAbove/)
    const select = screen.getByLabelText('vehicle.anomalyRange')

    fireEvent.change(select, { target: { value: '3m' } })
    fireEvent.change(select, { target: { value: '6m' } })
    await act(async () => {
      older.reject(new Error('boom'))
    })
    expect(screen.getByLabelText('vehicle.anomalyRange')).toBe(select) // no error panel
    expect(anomalyListOf(/vehicle\.anomalyAbove/)).toHaveAttribute('aria-busy', 'true')

    await act(async () => {
      newest.resolve({ data: analyticsWith([BELOW]) })
    })
    expect(await screen.findByText(/vehicle\.anomalyBelow/)).toBeInTheDocument()

    await sideFetchesFailed(...FULL_PAGE_LOAD)
  })
})
