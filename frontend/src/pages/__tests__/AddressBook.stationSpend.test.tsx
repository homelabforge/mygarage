import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '../../__tests__/test-utils'
import type { AddressBookEntry } from '../../types/addressBook'
import type { UnitSet } from '../../__tests__/factories'

const { get, prefs } = vi.hoisted(() => ({
  get: vi.fn(),
  prefs: { units: null as UnitSet | null },
}))
vi.mock('../../services/api', () => ({ default: { get, post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn())
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US' }),
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('../../__tests__/factories')
  const pref = () => ({ system: 'metric', showBoth: false, gallonStandard: 'us', units: prefs.units ?? METRIC_UNITS })
  return { useUnitPreference: pref, useAccountUnitPreference: pref }
})

import AddressBook from '../AddressBook'
import { IMPERIAL_UNITS, METRIC_UNITS } from '../../__tests__/factories'

type FuelStats = NonNullable<AddressBookEntry['fuel_stats']>

function station(fuel_stats: FuelStats | null, over: Partial<AddressBookEntry> = {}): Partial<AddressBookEntry> {
  return { id: 7, business_name: 'Corner Fuel', category: 'Gas Station', poi_category: null, fuel_stats, ...over }
}

const TWO_FILLS: FuelStats = {
  fill_count: 2,
  total_spent: '80.00',
  kinds: [{ kind: 'liquid', quantity: '50.000', spent: '80.00' }],
}

async function showPage(entry: Partial<AddressBookEntry>): Promise<void> {
  get.mockResolvedValue({ data: { entries: [entry] } })
  render(<AddressBook />)
  await screen.findByText(entry.business_name ?? '')
}

beforeEach(() => {
  vi.clearAllMocks()
  prefs.units = METRIC_UNITS
})

describe('AddressBook page: station spend', () => {
  it('shows the total and a per-litre average from spend over quantity', async () => {
    await showPage(station(TWO_FILLS))

    expect(screen.getByText('Spent $80.00 over 2 fill-ups')).toBeInTheDocument()
    // $80 / 50 L, not the mean of the fill prices.
    expect(screen.getByText('Fuel: $1.60/L')).toBeInTheDocument()
  })

  it('shows the average per gallon in an imperial account', async () => {
    prefs.units = IMPERIAL_UNITS
    await showPage(station(TWO_FILLS))

    // $1.60/L times 3.785 L in a US gallon.
    expect(screen.getByText('Fuel: $6.06/gal')).toBeInTheDocument()
  })

  it('keeps a charge per kWh in an imperial account, with one line per kind', async () => {
    prefs.units = IMPERIAL_UNITS
    await showPage(
      station({
        fill_count: 3,
        total_spent: '75.00',
        kinds: [
          { kind: 'gasoline', quantity: '40.000', spent: '60.00' },
          { kind: 'electric', quantity: '50.000', spent: '15.00' },
        ],
      }),
    )

    expect(screen.getByText('Spent $75.00 over 3 fill-ups')).toBeInTheDocument()
    expect(screen.getByText('Gasoline: $5.68/gal')).toBeInTheDocument()
    expect(screen.getByText('Electric: $0.30/kWh')).toBeInTheDocument()
  })

  it('names propane and diesel by their fuel type', async () => {
    await showPage(
      station({
        fill_count: 3,
        total_spent: '160.00',
        kinds: [
          { kind: 'diesel', quantity: '50.000', spent: '90.00' },
          { kind: 'propane', quantity: '20.000', spent: '40.00' },
        ],
      }),
    )

    expect(screen.getByText('Diesel: $1.80/L')).toBeInTheDocument()
    expect(screen.getByText('Propane / LPG: $2.00/L')).toBeInTheDocument()
  })

  it('reads a fuel type it does not know as plain fuel, not the stored string', async () => {
    await showPage(
      station({ fill_count: 1, total_spent: '30.00', kinds: [{ kind: 'kerosene', quantity: '20.000', spent: '30.00' }] }),
    )

    expect(screen.getByText('Fuel: $1.50/L')).toBeInTheDocument()
  })

  it('shows free charging as $0.00, not a dash', async () => {
    await showPage(
      station({ fill_count: 1, total_spent: '0.00', kinds: [{ kind: 'electric', quantity: '20.000', spent: '0.00' }] }),
    )

    expect(screen.getByText('Electric: $0.00/kWh')).toBeInTheDocument()
  })

  it('says one fill-up in the singular', async () => {
    await showPage(station({ fill_count: 1, total_spent: '0.00', kinds: [] }))

    expect(screen.getByText('Spent $0.00 over 1 fill-up')).toBeInTheDocument()
  })

  it('shows nothing on a station with no fills', async () => {
    await showPage(station(null))

    expect(screen.queryByText(/^Spent /)).not.toBeInTheDocument()
  })

  it('shows nothing on an entry that is not a station, even with fills', async () => {
    await showPage(station(TWO_FILLS, { category: 'Service' }))

    expect(screen.queryByText(/^Spent /)).not.toBeInTheDocument()
    expect(screen.queryByText(/^Fuel: /)).not.toBeInTheDocument()
  })

  it('shows it on a station filed under Service that the fill-up picker still offers', async () => {
    // The backend counts a gas_station POI type as a station whatever the chip says.
    await showPage(station(TWO_FILLS, { category: 'Service', poi_category: 'gas_station' }))

    expect(screen.getByText('Spent $80.00 over 2 fill-ups')).toBeInTheDocument()
  })

  it('shows it on a hand-typed category in another case', async () => {
    await showPage(station(TWO_FILLS, { category: ' gas station ', poi_category: null }))

    expect(screen.getByText('Spent $80.00 over 2 fill-ups')).toBeInTheDocument()
  })

  it('shows it on a station the POI Finder saved by type alone', async () => {
    await showPage(station(TWO_FILLS, { category: null, poi_category: 'gas_station' }))

    expect(screen.getByText('Spent $80.00 over 2 fill-ups')).toBeInTheDocument()
  })
})
