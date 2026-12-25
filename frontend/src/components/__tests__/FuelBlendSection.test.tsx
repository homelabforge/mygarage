/**
 * Economy by ethanol blend on the Analytics page.
 *
 * Real unit hooks against a mocked account, and the real English strings, so
 * every figure asserted is the converted one and every label is the shipped
 * copy. A raw L/100km or a bare key can't pass.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'
import type { ReactElement } from 'react'
import type { components } from '@/types/api.generated'
import { IMPERIAL_UNITS, METRIC_UNITS } from '@/__tests__/factories'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { setActiveLocale } from '@/constants/i18n'
import type { UnitSet } from '@/types/units'

const apiGet = vi.fn()
vi.mock('@/services/api', () => ({ default: { get: (...args: unknown[]) => apiGet(...args) } }))

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

// The real unit hooks read the account off this. Swapped per test.
const authValue: { user: Record<string, unknown> | null; isAuthenticated: boolean; defaultUnitPrefs: null; authMode: string } = {
  user: null,
  isAuthenticated: true,
  defaultUnitPrefs: null,
  authMode: 'local',
}
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => authValue }))

import FuelBlendSection from '../FuelBlendSection'
import { VehicleUnitScope, type VehicleDistanceUnit } from '@/contexts/VehicleUnitScope'

type Band = components['schemas']['FuelBlendBand']
type Summary = components['schemas']['FuelBlendSummary']

const VIN = '1FTFW1E50PFA00001'
const BLENDS_URL = `/analytics/vehicles/${VIN}/fuel-blends`

function account(units: UnitSet): Record<string, unknown> {
  return { id: 1, unit_preference: units === METRIC_UNITS ? 'metric' : 'imperial', show_both_units: false, resolved_units: units }
}

/** A band with no tank: every figure null, as the API sends it. */
function emptyBand(min: number, max: number): Band {
  return {
    min_pct: min,
    max_pct: max,
    period_count: 0,
    distance_km: '0',
    liters: '0',
    mean_ethanol_pct: null,
    l_per_100km: null,
    energy_adjusted_l_per_100km: null,
    priced_period_count: 0,
    cost_per_km: null,
  }
}

// 804.672 km is 500 mi; 37.85411784 L is 10 US gal, so 4.7043 L/100km reads 50.0 MPG.
const LOW: Partial<Band> = {
  period_count: 2,
  distance_km: '804.672',
  liters: '37.85411784',
  mean_ethanol_pct: '9.5',
  l_per_100km: '4.7043',
  energy_adjusted_l_per_100km: '4.5590',
  priced_period_count: 2,
  cost_per_km: '0.0621',
}

// 1609.344 km is 1,000 mi. 7.7778 L/100km is 30.2 MPG; 0.1167 per km is $0.188 per mi.
const E85: Partial<Band> = {
  period_count: 3,
  distance_km: '1609.344',
  liters: '125.17',
  mean_ethanol_pct: '74.3',
  l_per_100km: '7.7778',
  energy_adjusted_l_per_100km: '5.8213',
  priced_period_count: 3,
  cost_per_km: '0.1167',
}

/** All four bands, as the API always sends them, with any overrides by lower edge. */
function summary(over: Partial<Summary> = {}, bands: Partial<Record<0 | 16 | 36 | 51, Partial<Band>>> = {}): Summary {
  const edges = [
    [0, 15],
    [16, 35],
    [36, 50],
    [51, 100],
  ] as const
  return {
    show: true,
    is_flex: true,
    reading_count: 6,
    bands: edges.map(([min, max]) => ({ ...emptyBand(min, max), ...bands[min] })),
    untagged_no_reading: 0,
    untagged_mixed: 0,
    excluded: 0,
    ...over,
  }
}

function renderSection(distanceUnit: VehicleDistanceUnit = undefined): ReturnType<typeof render> {
  const tree: ReactElement = (
    <VehicleUnitScope distanceUnit={distanceUnit}>
      <FuelBlendSection vin={VIN} />
    </VehicleUnitScope>
  )
  return render(tree)
}

/** Answers the GET with this summary and waits for it to land. */
async function renderAnswered(answer: Summary, distanceUnit: VehicleDistanceUnit = undefined): Promise<ReturnType<typeof render>> {
  const response = Promise.resolve({ data: answer })
  apiGet.mockReturnValue(response)
  const view = renderSection(distanceUnit)
  await act(async () => {
    await response
  })
  return view
}

function blendRow(label: string): HTMLElement {
  return screen.getByRole('rowheader', { name: new RegExp(`^${label}\\b`) }).closest('tr') as HTMLElement
}

beforeEach(() => {
  apiGet.mockReset()
  authValue.user = account(IMPERIAL_UNITS)
})

afterEach(() => {
  setActiveLocale('en')
})

describe('FuelBlendSection: when it shows', () => {
  it('renders nothing when show is false, even with tanks in a band', async () => {
    const { container } = await renderAnswered(summary({ show: false }, { 51: E85 }))

    expect(apiGet).toHaveBeenCalledWith(BLENDS_URL)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when the fetch fails, and logs it like the tire section', async () => {
    const logged: string[] = []
    const consoleError = silenceConsoleError((args) => logged.push(String(args[0])))
    try {
      apiGet.mockRejectedValue(new Error('boom'))
      const { container } = renderSection()
      // A timer turn, so the rejection has run through the hook's catch.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0))
      })

      expect(apiGet).toHaveBeenCalledWith(BLENDS_URL)
      expect(container).toBeEmptyDOMElement()
      expect(logged).toEqual(['Failed to fetch fuel blend analytics:'])
    } finally {
      consoleError.mockRestore()
    }
  })

  it('shows the empty state with the untagged counts when no band has a tank', async () => {
    await renderAnswered(summary({ untagged_no_reading: 4, untagged_mixed: 2, excluded: 1 }))

    expect(screen.getByRole('heading', { name: 'Economy by ethanol blend' })).toBeInTheDocument()
    expect(screen.getByText('No tanks to compare yet. Add the tank ethanol % on fill-ups.')).toBeInTheDocument()
    // Plural forms, joined by the locale's list format.
    expect(screen.getByText('4 tanks without a reading, 2 with mixed blends, and 1 towing or out of range')).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })
})

describe('FuelBlendSection: the band rows', () => {
  it('renders a row per band with tanks, in the reader units', async () => {
    await renderAnswered(summary({ untagged_no_reading: 1 }, { 0: LOW, 51: E85 }))

    const table = screen.getByRole('table')
    // Header plus the two bands that have tanks.
    expect(within(table).getAllByRole('row')).toHaveLength(3)
    expect(within(table).queryByRole('rowheader', { name: /E16 to E35/ })).not.toBeInTheDocument()
    expect(within(table).queryByRole('rowheader', { name: /E36 to E50/ })).not.toBeInTheDocument()

    const e85 = within(blendRow('E51 to E100'))
    expect(e85.getByText('mean E74.3')).toBeInTheDocument()
    expect(e85.getByText('3')).toBeInTheDocument()
    expect(e85.getByText('1,000 mi')).toBeInTheDocument()
    expect(e85.getByText('33.07 gal')).toBeInTheDocument()
    // Through the MPG adapter: a raw 7.78 L/100km fails here.
    expect(e85.getByText('30.2 MPG')).toBeInTheDocument()
    expect(e85.getByText('40.4 MPG')).toBeInTheDocument()
    expect(e85.getByText('$0.188')).toBeInTheDocument()

    const low = within(blendRow('E0 to E15'))
    expect(low.getByText('mean E9.5')).toBeInTheDocument()
    expect(low.getByText('500 mi')).toBeInTheDocument()
    expect(low.getByText('10.00 gal')).toBeInTheDocument()
    expect(low.getByText('50.0 MPG')).toBeInTheDocument()
    expect(low.getByText('$0.100')).toBeInTheDocument()

    expect(screen.getByRole('columnheader', { name: 'Cost per mi' })).toBeInTheDocument()
    // The estimate is marked on its column and explained under the table.
    // Unit-free, so it reads right beside MPG.
    const hint = 'Estimate: scaled to gasoline energy content'
    expect(screen.getByText(hint)).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Energy adjusted (estimate)' })).toHaveAccessibleDescription(hint)
    expect(screen.getByText('1 tank without a reading')).toBeInTheDocument()
  })

  it('keeps cost per distance in the account units when the vehicle reads km', async () => {
    // A US account on a km vehicle: distance follows the vehicle, the rates the account.
    await renderAnswered(summary({}, { 51: E85 }), 'km')

    const e85 = within(blendRow('E51 to E100'))
    expect(e85.getByText('1,609 km')).toBeInTheDocument()
    expect(e85.getByText('30.2 MPG')).toBeInTheDocument()
    expect(e85.getByText('$0.188')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Cost per mi' })).toBeInTheDocument()
    expect(screen.queryByText('$0.117')).not.toBeInTheDocument()
  })

  it('and the other way round: a metric account on a mi vehicle prices per km', async () => {
    authValue.user = account(METRIC_UNITS)
    await renderAnswered(summary({}, { 51: E85 }), 'mi')

    const e85 = within(blendRow('E51 to E100'))
    expect(e85.getByText('1,000 mi')).toBeInTheDocument()
    expect(e85.getByText('7.78 L/100km')).toBeInTheDocument()
    expect(e85.getByText('125.17 L')).toBeInTheDocument()
    expect(e85.getByText('$0.117')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Cost per km' })).toBeInTheDocument()
  })

  it('shows a zero cost or mean as a figure and a missing one as N/A', async () => {
    await renderAnswered(
      summary({}, {
        0: { ...LOW, cost_per_km: '0', mean_ethanol_pct: '0.0' },
        51: { ...E85, cost_per_km: null, energy_adjusted_l_per_100km: null },
      }),
    )

    expect(within(blendRow('E0 to E15')).getByText('$0.000')).toBeInTheDocument()
    // Straight gasoline is a real mean, not a missing one.
    expect(within(blendRow('E0 to E15')).getByText('mean E0.0')).toBeInTheDocument()
    expect(within(blendRow('E51 to E100')).getAllByText('N/A')).toHaveLength(2)
  })

  it("writes the mean blend in the app's language, not the browser's", async () => {
    setActiveLocale('de')
    await renderAnswered(summary({}, { 51: E85 }))

    expect(within(blendRow('E51 to E100')).getByText('mean E74,3')).toBeInTheDocument()
  })
})

describe('FuelBlendSection: the untagged line', () => {
  /** The footer line, found by any of its three pieces. Null when it isn't there. */
  function untaggedLine(): HTMLElement | null {
    return screen.queryByText(/without a reading|mixed blend|towing or out of range/)
  }

  it('says one reading-less tank in the singular, and nothing about the zero counts', async () => {
    await renderAnswered(summary({ untagged_no_reading: 1 }, { 51: E85 }))

    expect(untaggedLine()).toHaveTextContent(/^1 tank without a reading$/)
  })

  it('joins only the non-zero counts, singular where the count is one', async () => {
    await renderAnswered(summary({ untagged_mixed: 1, excluded: 1 }, { 51: E85 }))

    expect(untaggedLine()).toHaveTextContent(/^1 with a mixed blend and 1 towing or out of range$/)
  })

  it('hides the line when all three counts are 0', async () => {
    const { container } = await renderAnswered(summary({}, { 51: E85 }))

    expect(screen.getByRole('table')).toBeInTheDocument()
    expect(untaggedLine()).not.toBeInTheDocument()
    // No empty paragraph left behind to pad the card either.
    expect(container.querySelector('p:empty')).toBeNull()
  })

  it('hides it in the empty state too', async () => {
    const { container } = await renderAnswered(summary())

    expect(screen.getByText('No tanks to compare yet. Add the tank ethanol % on fill-ups.')).toBeInTheDocument()
    expect(untaggedLine()).not.toBeInTheDocument()
    expect(container.querySelector('p:empty')).toBeNull()
  })

  it("joins the pieces in the app's language, not the browser's", async () => {
    setActiveLocale('de')
    await renderAnswered(summary({ untagged_no_reading: 4, untagged_mixed: 2 }, { 51: E85 }))

    expect(untaggedLine()).toHaveTextContent(/^4 tanks without a reading und 2 with mixed blends$/)
  })
})

describe('FuelBlendSection: no cache across visits (R26)', () => {
  it('asks the server again on every mount, so a figure saved from the list chip shows next visit', async () => {
    const first = await renderAnswered(summary({}, { 51: E85 }))
    expect(within(blendRow('E51 to E100')).getByText('3')).toBeInTheDocument()
    first.unmount()

    // The chip saved a fourth E85 tank in between.
    await renderAnswered(summary({}, { 51: { ...E85, period_count: 4 } }))

    expect(apiGet.mock.calls.filter(([url]) => url === BLENDS_URL)).toHaveLength(2)
    expect(within(blendRow('E51 to E100')).getByText('4')).toBeInTheDocument()
  })
})
