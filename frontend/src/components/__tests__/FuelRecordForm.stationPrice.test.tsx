/**
 * The station's pump price hint (#211): it shows whenever the litres box does, so a
 * range-extender gets it and a pure EV doesn't, and using a price saves it per volume.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, fireEvent } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import FuelRecordForm from '../FuelRecordForm'
import type { Vehicle } from '../../types/vehicle'

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn().mockResolvedValue({ data: {} })
const mockedApiPut = vi.fn().mockResolvedValue({ data: {} })

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: (...args: unknown[]) => mockedApiPut(...args),
  },
}))

vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))

// A country whose profile names a pump price source, and one station reporting E10 (1.80 unless a test says).
const pump = vi.hoisted(() => ({ price: '1.80' }))
vi.mock('../../hooks/useResolvedCountry', () => ({ useResolvedCountry: () => 'FR' }))
vi.mock('../../hooks/queries/useCountryProfile', () => ({
  useCountryProfile: () => ({
    data: {
      country: 'FR',
      fuel: { octane_scale: 'RON', diesel_dyed_distinction: false, grades: [] },
      data_sources: { recalls: [], fuel_prices: 'prix-carburants' },
    },
    isLoading: false,
  }),
}))
vi.mock('../../hooks/queries/useFuelPrices', () => ({
  useFuelPrices: () => ({
    data: {
      provider: 'prix-carburants',
      country: 'FR',
      currency: 'EUR',
      stations: [
        {
          external_id: '1',
          name: 'Station',
          prices: [{ grade: 'E10', octane: null, price: pump.price, currency: 'EUR', updated_at: null }],
        },
      ],
      warnings: [],
    },
    isLoading: false,
  }),
}))

const VIN = 'TEST12345678901234'
const rex = {
  vin: VIN, nickname: 'REx', vehicle_type: 'Car', year: 2019, make: 'BMW', model: 'i3',
  created_at: '2024-01-15T00:00:00Z', archived_visible: true,
  fuel_type: 'electric', fuel_type_secondary: 'gasoline',
} as Vehicle & { fuel_type_secondary: string }
const ev = { ...rex, nickname: 'EV', fuel_type_secondary: '' }
/** The vehicle the GET hands back, after `gate` resolves when there is one. */
let served: Vehicle = rex
let gate: Promise<void> | null = null
const priceButton = (): HTMLElement | null => screen.queryByRole('button', { name: 'fuel.pricesUseThisPrice' })

const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  served = rex
  gate = null
  mockedApiGet.mockImplementation(async (url: string) => {
    if (String(url).includes('/fuel')) return { data: { records: [] } }
    if (gate) await gate
    return { data: served }
  })
})

afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
  pump.price = '1.80'
})

describe('FuelRecordForm: the station price on a range-extender', () => {
  it('comma: the pump price goes in the box as "1,800" and saves 1.8 (#332)', async () => {
    setActiveDecimalSeparator('comma')
    const stored = {
      id: 3, vin: VIN, date: '2026-01-05', odometer_km: 1000, liters: 30,
      price_per_unit: 0.4, price_basis: 'per_kwh', station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('kwh')).not.toBeNull())
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.pricesUseThisPrice' }))
    expect(document.getElementById('price_per_unit')).toHaveValue('1,800')
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut.mock.calls[0][1]).toMatchObject({ price_basis: 'per_volume', price_per_unit: 1.8 })
  })

  it('comma: a three-decimal pump price goes in as "1,779", survives a blur, and saves 1.779 (#332)', async () => {
    // 1.80 only gets its third place from padding; 1.779 has three of its own, and a wrong mark makes it 1779.
    pump.price = '1.779'
    setActiveDecimalSeparator('comma')
    const stored = {
      id: 3, vin: VIN, date: '2026-01-05', odometer_km: 1000, liters: 30,
      price_per_unit: 0.4, price_basis: 'per_kwh', station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('kwh')).not.toBeNull())
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.pricesUseThisPrice' }))
    const price = document.getElementById('price_per_unit') as HTMLInputElement
    expect(price).toHaveValue('1,779')
    fireEvent.focus(price)
    fireEvent.blur(price)
    expect(price).toHaveValue('1,779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut.mock.calls[0][1]).toMatchObject({ price_basis: 'per_volume', price_per_unit: 1.779 })
  })

  it('shows the pump price and saves it per volume', async () => {
    // Keyed on "not an EV", a REx never saw its station's petrol price.
    const stored = {
      id: 3, vin: VIN, date: '2026-01-05', odometer_km: 1000, liters: 30,
      price_per_unit: 0.4, price_basis: 'per_kwh', station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('kwh')).not.toBeNull())
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.pricesUseThisPrice' }))
    expect((document.getElementById('price_basis') as HTMLSelectElement).value).toBe('per_volume')
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut.mock.calls[0][1]).toMatchObject({ price_basis: 'per_volume', price_per_unit: 1.8 })
  })

  it('a pump price goes when the basis moves off per volume', async () => {
    // It's a price per litre; under per kWh the per-litre number would read as a kWh rate.
    const stored = {
      id: 3, vin: VIN, date: '2026-01-05', odometer_km: 1000, liters: 30, kwh: 10,
      price_per_unit: 0.4, price_basis: 'per_kwh', cost: 4, station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('kwh')).not.toBeNull())
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.pricesUseThisPrice' }))
    const price = document.getElementById('price_per_unit') as HTMLInputElement
    expect(price.value).not.toBe('')
    fireEvent.change(document.getElementById('price_basis') as HTMLSelectElement, { target: { value: 'per_kwh' } })
    expect(price.value).toBe('')
    // Let what the switch set off finish inside act, not after the test.
    await act(async () => {})
  })

  it('a pure EV gets no pump price', async () => {
    // A per-litre pump price on a charge is what saved per volume before; no litres box, no hint.
    served = ev
    const stored = {
      id: 4, vin: VIN, date: '2026-01-05', odometer_km: 1000, kwh: 40,
      price_per_unit: 0.35, price_basis: 'per_kwh', station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('kwh')).not.toBeNull())
    expect(document.getElementById('liters')).toBeNull()
    expect(priceButton()).toBeNull()
  })

  it('a pure EV gets no pump price while it loads either', async () => {
    // Every vehicle has the litres box until the GET comes back, so the hint waits for it.
    served = ev
    let release = (): void => {}
    gate = new Promise<void>((resolve) => { release = resolve })
    const stored = {
      id: 4, vin: VIN, date: '2026-01-05', odometer_km: 1000, kwh: 40,
      price_per_unit: 0.35, price_basis: 'per_kwh', station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('liters')).not.toBeNull())
    expect(priceButton()).toBeNull()
    release()
    await waitFor(() => expect(document.getElementById('kwh')).not.toBeNull())
    expect(priceButton()).toBeNull()
  })

  it('a range-extender gets its pump price once it loads', async () => {
    let release = (): void => {}
    gate = new Promise<void>((resolve) => { release = resolve })
    const stored = {
      id: 3, vin: VIN, date: '2026-01-05', odometer_km: 1000, liters: 30,
      price_per_unit: 1.8, price_basis: 'per_volume', station_address_book_id: 5, station_name: 'Station',
    }
    render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} record={stored as never} />)
    await waitFor(() => expect(document.getElementById('liters')).not.toBeNull())
    expect(priceButton()).toBeNull()
    release()
    expect(await screen.findByRole('button', { name: 'fuel.pricesUseThisPrice' })).toBeInTheDocument()
  })
})
