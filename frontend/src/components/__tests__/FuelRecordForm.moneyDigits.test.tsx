/**
 * Money boxes on the fill-up form: when the app writes a total, a rebate or a price into a
 * box, it shows the currency's decimals (11.60, not 11.6), and a price per unit one place
 * past them (3.100 a gallon). What the user types stays as typed, and the saves send the
 * same numbers as before. Harness copied from FuelRecordForm.fuelLines.test.tsx.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, fireEvent, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render } from '../../__tests__/test-utils'
import { IMPERIAL_UNITS } from '../../__tests__/factories'
import { setActiveDecimalSeparator } from '../../constants/i18n'
import type { UnitSet } from '../../types/units'
import type { Vehicle } from '../../types/vehicle'
import type { FuelRecord } from '../../types/fuel'
import FuelRecordForm from '../FuelRecordForm'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

const VIN = 'TEST12345678901234'

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn()
const mockedApiPut = vi.fn()

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: (...args: unknown[]) => mockedApiPut(...args),
  },
}))

// Metric unless a case pins a set; system follows the volume, as the real hook does.
const unitState = vi.hoisted(() => ({ units: null as null | UnitSet }))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS: METRIC } = await import('@/__tests__/factories')
  const { binarySystemFor } = await import('@/types/units')
  const preference = () => {
    const units = unitState.units ?? METRIC
    return { system: binarySystemFor(units.volume), showBoth: false, units, gallonStandard: units.secondary_gallon }
  }
  return { useUnitPreference: preference, useAccountUnitPreference: preference }
})

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))
vi.mock('../../hooks/useTankEthanolSuggestion', () => ({
  useTankEthanolSuggestion: () => ({ suggestion: null, dismiss: () => {} }),
}))

// No country profile and no station prices, so nothing else writes a price.
vi.mock('../../hooks/queries/useCountryProfile', () => ({ useCountryProfile: () => ({ data: undefined, isLoading: false }) }))
vi.mock('../../hooks/queries/useFuelPrices', () => ({ useFuelPrices: () => ({ data: undefined, isLoading: false }) }))

let vehicle: Vehicle

function mockVehicle(overrides: Record<string, unknown> = {}): Vehicle {
  return {
    vin: VIN,
    nickname: 'Flexy',
    vehicle_type: 'Car',
    year: 2014,
    make: 'Ford',
    model: 'F-150',
    created_at: '2024-01-15T00:00:00Z',
    archived_visible: true,
    fuel_type: 'gasoline',
    fuel_type_secondary: 'e85',
    is_flex_fuel: true,
    ...overrides,
  } as unknown as Vehicle
}

type StoredLine = [fuel: 'gasoline' | 'e85', liters: string, price: string, cost: string, ethanol?: number]

/** A stored fill-up as the API answers it, money as strings; single fuel unless `lines` says otherwise. */
function record(overrides: Record<string, unknown> = {}, lines: StoredLine[] = []): FuelRecord {
  return {
    id: 5,
    vin: VIN,
    date: '2026-03-01',
    filled_at: '2026-03-01T10:00:00',
    odometer_km: '80467',
    liters: '40.000',
    price_per_unit: '1.5000',
    price_basis: 'per_volume',
    cost: '60.00',
    rebate: null,
    fuel_type_used: 'gasoline',
    is_full_tank: true,
    missed_fillup: false,
    is_hauling: false,
    tank_ethanol_pct: null,
    notes: '',
    attachment_count: 0,
    lines: lines.map(([fuel_type, liters, price_per_unit, cost, ethanol_pct]) => ({
      fuel_type,
      ethanol_pct: ethanol_pct ?? null,
      liters,
      price_per_unit,
      cost,
    })),
    ...overrides,
  } as unknown as FuelRecord
}

/** The fill-up of tests 1, 4 and 5: 8 L at 1.45 for 11.60. */
const elevenSixty = (): FuelRecord => record({ liters: '8.000', price_per_unit: '1.4500', cost: '11.60' })

/** Two fuels, 10 L at 1.80 and 10 L at 1.60, so the lines work out at 1.7 a litre. */
const litreLines = (): FuelRecord =>
  record({ liters: '20.000', price_per_unit: '1.7000', cost: '34.00', fuel_type_used: 'e85' }, [
    ['gasoline', '10.000', '1.8000', '18.00'],
    ['e85', '10.000', '1.6000', '16.00'],
  ])

/** The same in yen: 10 L at 170 for 1700 and 10 L at 150 for 1500, so 160 a litre. */
const yenLines = (): FuelRecord =>
  record({ liters: '20.000', price_per_unit: '160.0000', cost: '3200.00', fuel_type_used: 'e85' }, [
    ['gasoline', '10.000', '170.0000', '1700.00'],
    ['e85', '10.000', '150.0000', '1500.00'],
  ])

const PROPS = { vin: VIN, onClose: vi.fn(), onSuccess: vi.fn() }

// The AI receipt panel, off unless a case turns it on, and the draft a read hands back.
const receipts = { enabled: false }
const RECEIPT_DRAFT = { liters: 18.927, price_per_unit: 0.7397, cost: 14 }

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  unitState.units = null
  receipts.enabled = false
  vehicle = mockVehicle()
  mockedApiPost.mockImplementation((url: string) =>
    Promise.resolve({ data: url.endsWith('/parse-receipt') ? { draft: RECEIPT_DRAFT, source: 'llm', attachable: false } : {} }),
  )
  mockedApiPut.mockResolvedValue({ data: {} })
  mockedApiGet.mockImplementation((url: string) => {
    if (url === '/settings/public') {
      return Promise.resolve({ data: { settings: [{ key: 'llm_receipt_parse_enabled', value: receipts.enabled ? 'true' : 'false' }] } })
    }
    // The create-mode last fill-up list and the towed trailers.
    if (url.includes('/fuel') || url.includes('/towed')) return Promise.resolve({ data: { records: [] } })
    return Promise.resolve({ data: vehicle })
  })
})

// Back to the period, so a comma case can't leak into the next one.
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
})

const field = (id: string): HTMLInputElement | null => document.getElementById(id) as HTMLInputElement | null
const line = (index: number, name: string): HTMLInputElement | null =>
  document.getElementById(`fuel-line-${index}-${name}`) as HTMLInputElement | null
const type = (input: HTMLElement | null, value: string): void => {
  expect(input).not.toBeNull()
  fireEvent.change(input as HTMLElement, { target: { value } })
}
/** One change per key, the way a person types, so a line's auto total is already in before the next key. */
const typeKeys = (input: HTMLElement | null, value: string): void => {
  for (let end = 1; end <= value.length; end++) type(input, value.slice(0, end))
}
const addButton = (): HTMLButtonElement | null =>
  screen.queryByRole('button', { name: 'Add another fuel' }) as HTMLButtonElement | null
const summaryPrice = (): string | null | undefined => document.getElementById('fuel-lines-price')?.textContent
/** A locked line's price as it reads: the figure under its "Price per" label. */
const lockedPrice = (index: number): string | null | undefined =>
  within(document.getElementById(`fuel-line-${index}`) as HTMLElement).getByText(/^Price per /).nextElementSibling?.textContent
const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement
const submitButton = (): HTMLButtonElement =>
  document.querySelector('button[form="fuel-record-form"]') as HTMLButtonElement

const putBody = (): Record<string, unknown> => mockedApiPut.mock.calls.at(-1)?.[1] as Record<string, unknown>
const postBody = (): Record<string, unknown> => mockedApiPost.mock.calls.at(-1)?.[1] as Record<string, unknown>

/** A new fill-up on a flex car offers the button once the vehicle has loaded. */
async function created(): Promise<void> {
  await waitFor(() => expect(addButton()).not.toBeNull())
}

/** An edit's Update waits for the vehicle, so this is "the vehicle has loaded". */
async function editLoaded(): Promise<void> {
  await waitFor(() => expect(submitButton()).toBeEnabled())
}

/** A car that isn't flex any more shows its stored lines locked, with the convert on offer. */
async function lockedLoaded(): Promise<void> {
  await editLoaded()
  await screen.findByRole('button', { name: 'Make it a single fuel' })
}

async function submitAndPut(): Promise<Record<string, unknown>> {
  const before = mockedApiPut.mock.calls.length
  fireEvent.submit(drawerForm())
  await waitFor(() => expect(mockedApiPut.mock.calls.length).toBe(before + 1))
  return putBody()
}

async function submitAndPost(): Promise<Record<string, unknown>> {
  fireEvent.submit(drawerForm())
  await waitFor(() => expect(mockedApiPost).toHaveBeenCalledTimes(1))
  return postBody()
}

describe('money the app writes shows the currency\'s decimals', () => {
  it('1. edit: a stored 11.60 total shows 11.60, and the untouched Update sends 11.6', async () => {
    render(<FuelRecordForm {...PROPS} record={elevenSixty()} />)
    await editLoaded()
    expect(field('cost')?.value).toBe('11.60')
    expect((await submitAndPut()).cost).toBe(11.6)
  })

  it('2. edit: a stored 0.50 rebate and 59.50 total show 0.50 and 59.50, and the Update sends 59.5 and 0.5', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ cost: '59.50', rebate: '0.50' })} />)
    await editLoaded()
    expect(field('rebate')?.value).toBe('0.50')
    expect(field('cost')?.value).toBe('59.50')
    const body = await submitAndPut()
    expect([body.cost, body.rebate]).toEqual([59.5, 0.5])
  })

  it('3. create: the automatic total fills 11.60, the typed 1.45 stays, a total typed as 11.6 stays 11.6, and the POST sends numbers', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    typeKeys(field('liters'), '8')
    typeKeys(field('price_per_unit'), '1.45')
    await waitFor(() => expect(field('cost')?.value).toBe('11.60'))
    // Typed, so it isn't padded.
    expect(field('price_per_unit')?.value).toBe('1.45')
    typeKeys(field('cost'), '11.6')
    expect(field('cost')?.value).toBe('11.6')
    const body = await submitAndPost()
    expect([body.cost, body.price_per_unit]).toEqual([11.6, 1.45])
  })

  it('4. comma set before the form opens: the total shows 11,60 and the stored litre price 1,450, and the Update sends 11.6 and 1.45', async () => {
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    render(<FuelRecordForm {...PROPS} record={elevenSixty()} />)
    await editLoaded()
    expect(field('cost')?.value).toBe('11,60')
    expect(field('price_per_unit')?.value).toBe('1,450')
    // 1,450 is the shape a wrong mark reads as 1450, so the price gets checked too.
    const body = await submitAndPut()
    expect([body.cost, body.price_per_unit]).toEqual([11.6, 1.45])
  })

  it('5. the mark switched to comma with the form open: 11.60 becomes 11,60, and the Update sends 11.6', async () => {
    render(<FuelRecordForm {...PROPS} record={elevenSixty()} />)
    await editLoaded()
    expect(field('cost')?.value).toBe('11.60')
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    expect(field('cost')?.value).toBe('11,60')
    expect((await submitAndPut()).cost).toBe(11.6)
  })

  it('6. a stored 1500.00 shows 1500.00 in dollars and 1500 in yen, and the yen Update sends 1500', async () => {
    const { unmount } = render(<FuelRecordForm {...PROPS} record={record({ cost: '1500.00' })} />)
    await editLoaded()
    expect(field('cost')?.value).toBe('1500.00')
    unmount()
    localStorage.setItem('currency_code', 'JPY')
    render(<FuelRecordForm {...PROPS} record={record({ cost: '1500.00' })} />)
    await editLoaded()
    expect(field('cost')?.value).toBe('1500')
    expect((await submitAndPut()).cost).toBe(1500)
  })

  it('7. US gallons: a stored 0.8189 a litre shows 3.100 a gallon, the untouched Update keeps 0.8189, and a typed 3.1 stays 3.1', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} record={record({ price_per_unit: '0.8189' })} />)
    await editLoaded()
    expect(field('price_per_unit')?.value).toBe('3.100')
    expect((await submitAndPut()).price_per_unit).toBe(0.8189)
    typeKeys(field('price_per_unit'), '3.1')
    expect(field('price_per_unit')?.value).toBe('3.1')
  })

  it('8. metric: a stored 1.7000 shows 1.700 and saves 1.7, and a stored 1.7990 shows 1.799 and saves 1.799', async () => {
    const { unmount } = render(<FuelRecordForm {...PROPS} record={record({ price_per_unit: '1.7000' })} />)
    await editLoaded()
    expect(field('price_per_unit')?.value).toBe('1.700')
    expect((await submitAndPut()).price_per_unit).toBe(1.7)
    unmount()
    // Guard: 1.799 already has its three places, so nothing pads it, on main or here.
    render(<FuelRecordForm {...PROPS} record={record({ price_per_unit: '1.7990' })} />)
    await editLoaded()
    expect(field('price_per_unit')?.value).toBe('1.799')
    expect((await submitAndPut()).price_per_unit).toBe(1.799)
  })

  it('9. US gallons, a lined fill-up: the line totals show 6.20 and 30.00, the E85 price 2.800, and the untouched Update sends no lines', async () => {
    unitState.units = IMPERIAL_UNITS
    render(
      <FuelRecordForm
        {...PROPS}
        record={record({ liters: '24.000', price_per_unit: '1.5083', cost: '36.20' }, [
          ['e85', '20.000', '0.7397', '30.00'],
          ['gasoline', '4.000', '1.5500', '6.20'],
        ])}
      />,
    )
    await editLoaded()
    expect(line(1, 'cost')?.value).toBe('6.20')
    expect(line(0, 'cost')?.value).toBe('30.00')
    expect(line(0, 'price_per_unit')?.value).toBe('2.800')
    // Lines nobody touched don't go out, so the stored ones stand.
    expect(await submitAndPut()).not.toHaveProperty('lines')
  })
})

describe('the price box reads its digits when the app writes it', () => {
  // The receipt flips the basis and writes the price in one go, so a count worked out at
  // render would still be the per tank one and land 2.80.
  it('10. US gallons: per tank picked, then a receipt priced per litre lands 2.800 back on per volume, with a 14.00 total', async () => {
    unitState.units = IMPERIAL_UNITS
    vehicle = mockVehicle({ fuel_type: 'gasoline', is_flex_fuel: false })
    receipts.enabled = true
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    type(field('price_basis'), 'per_tank')
    expect(field('price_basis')?.value).toBe('per_tank')
    type(field('receipt_text'), '5 gal at 2.80 for 14.00')
    fireEvent.click(screen.getByRole('button', { name: 'Parse receipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use draft values' }))
    await waitFor(() => expect(field('price_per_unit')?.value).toBe('2.800'))
    expect(field('price_basis')?.value).toBe('per_volume')
    expect(field('cost')?.value).toBe('14.00')
  })

  // The seed reads the stored basis too. A per tank price is money for the whole tank, so it pads like a total.
  it('12. edit: a stored per tank price shows 45.50, not 45.500, and the untouched Update sends 45.5 per tank', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ price_basis: 'per_tank', price_per_unit: '45.5000', cost: '45.50' })} />)
    await editLoaded()
    expect(field('price_basis')?.value).toBe('per_tank')
    expect(field('price_per_unit')?.value).toBe('45.50')
    const body = await submitAndPut()
    expect([body.price_per_unit, body.price_basis]).toEqual([45.5, 'per_tank'])
  })
})

describe('a price pads one place past the currency', () => {
  it('11. metric: a stored litre price shows 1.700 in dollars and 170.0 in yen, and the yen Update sends 170', async () => {
    // Guard for dollars: min(3, 2 + 1) keeps them at 3.
    const { unmount } = render(<FuelRecordForm {...PROPS} record={record({ price_per_unit: '1.7000' })} />)
    await editLoaded()
    expect(field('price_per_unit')?.value).toBe('1.700')
    unmount()
    localStorage.setItem('currency_code', 'JPY')
    render(<FuelRecordForm {...PROPS} record={record({ price_per_unit: '170.0000' })} />)
    await editLoaded()
    expect(field('price_per_unit')?.value).toBe('170.0')
    expect((await submitAndPut()).price_per_unit).toBe(170)
  })
})

describe("the lines' price figures read like a line's price box (final review F-1)", () => {
  it("13. metric: a summary price of 1.7 a litre reads $1.700, like the line's 1.800 box, and the untouched Update sends no lines", async () => {
    render(<FuelRecordForm {...PROPS} record={litreLines()} />)
    await editLoaded()
    expect(line(0, 'price_per_unit')?.value).toBe('1.800')
    expect(summaryPrice()).toBe('$1.700')
    expect(await submitAndPut()).not.toHaveProperty('lines')
  })

  // 1.4398 and the 1.4862 average have four places of their own and keep them: the figures pad, they never round.
  // Those two are regression guards; the 1.5 line is the one that pads.
  it('14. a car that is not flex any more: the stored line prices read $1.500 and $1.4398, the summary $1.4862, and the untouched Update sends no lines', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(
      <FuelRecordForm
        {...PROPS}
        record={record({ liters: '13.000', price_per_unit: '1.4862', cost: '19.32' }, [
          ['gasoline', '10.000', '1.5000', '15.00'],
          ['e85', '3.000', '1.4398', '4.32'],
        ])}
      />,
    )
    await lockedLoaded()
    expect([lockedPrice(0), lockedPrice(1)]).toEqual(['$1.500', '$1.4398'])
    expect(summaryPrice()).toBe('$1.4862')
    expect(await submitAndPut()).not.toHaveProperty('lines')
  })

  it('15. yen: a summary price of 160 a litre reads ¥160.0, padded like a line box, and the untouched Update sends no lines', async () => {
    localStorage.setItem('currency_code', 'JPY')
    render(<FuelRecordForm {...PROPS} record={yenLines()} />)
    await editLoaded()
    expect(summaryPrice()).toBe('¥160.0')
    expect(await submitAndPut()).not.toHaveProperty('lines')
  })

  // Regression guard: a gallon price converts at 3 places and the box pads to 3, so these read as they always have.
  it('16. US gallons, a car that is not flex any more: the line prices read $2.800 and $5.867, the summary $5.710, and the untouched Update sends no lines', async () => {
    unitState.units = IMPERIAL_UNITS
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(
      <FuelRecordForm
        {...PROPS}
        record={record({ liters: '24.000', price_per_unit: '1.5083', cost: '36.20' }, [
          ['e85', '20.000', '0.7397', '30.00'],
          ['gasoline', '4.000', '1.5500', '6.20'],
        ])}
      />,
    )
    await lockedLoaded()
    expect([lockedPrice(0), lockedPrice(1)]).toEqual(['$2.800', '$5.867'])
    expect(summaryPrice()).toBe('$5.710')
    expect(await submitAndPut()).not.toHaveProperty('lines')
  })
})

describe('yen fuel lines (final review C-2)', () => {
  // Fails the day the lines go back to a dollar count.
  it('17. a yen fill-up of two fuels: the line prices show 170.0 and 150.0, the line totals 1700 and 1500, and the untouched Update sends no lines', async () => {
    localStorage.setItem('currency_code', 'JPY')
    render(<FuelRecordForm {...PROPS} record={yenLines()} />)
    await editLoaded()
    expect([line(0, 'price_per_unit')?.value, line(1, 'price_per_unit')?.value]).toEqual(['170.0', '150.0'])
    expect([line(0, 'cost')?.value, line(1, 'cost')?.value]).toEqual(['1700', '1500'])
    expect(await submitAndPut()).not.toHaveProperty('lines')
  })
})

describe('a pasted total (final review C-3)', () => {
  // Regression guard: a paste is the user's own text, so nothing pads it, on main or here.
  it('18. edit: 11.6 pasted into the total still reads 11.6 once the box loses focus, and the Update sends 11.6', async () => {
    const user = userEvent.setup()
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    const total = field('cost') as HTMLInputElement
    await user.clear(total)
    await user.paste('11.6')
    await user.tab()
    expect(total).not.toHaveFocus()
    expect(total.value).toBe('11.6')
    expect((await submitAndPut()).cost).toBe(11.6)
  })
})
