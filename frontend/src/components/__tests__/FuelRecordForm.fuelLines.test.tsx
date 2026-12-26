/**
 * Fuel lines on the fill-up form (#344, Tasks 7 and 8): the lines editor, the payload on
 * create and edit, promoting a single fuel to lines and collapsing it back, the hidden-box
 * rule in lines mode, a car that isn't flex any more and its convert, the pumped blend,
 * the receipt and a rejected save in lines mode.
 *
 * Reads the shipped English, so the copy a reader sees is what's asserted.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { IMPERIAL_UNITS, METRIC_UNITS, UK_IMPERIAL_UNITS } from '../../__tests__/factories'
import type { UnitSet } from '../../types/units'
import type { Vehicle } from '../../types/vehicle'
import type { FuelRecord } from '../../types/fuel'
import FuelRecordForm from '../FuelRecordForm'
import { pumpedBlendPct } from '../FuelLinesEditor'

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

// What the form asks LiveLink for, without the network: the case reads `enabled` off the last call.
const suggestionHook = vi.hoisted(() => vi.fn((_args: { enabled: boolean }) => ({ suggestion: null, dismiss: () => {} })))
vi.mock('../../hooks/useTankEthanolSuggestion', () => ({ useTankEthanolSuggestion: suggestionHook }))

// No country profile unless a case asks for France's, whose pump prices give the station hint.
const station = vi.hoisted(() => ({ prices: false }))
vi.mock('../../hooks/queries/useCountryProfile', () => ({
  useCountryProfile: () => ({
    data: station.prices
      ? {
          country: 'FR',
          fuel: { octane_scale: 'RON', diesel_dyed_distinction: false, grades: [] },
          data_sources: { recalls: [], fuel_prices: 'prix-carburants' },
        }
      : undefined,
    isLoading: false,
  }),
}))
vi.mock('../../hooks/queries/useFuelPrices', () => ({
  useFuelPrices: () => ({
    data: station.prices
      ? {
          provider: 'prix-carburants',
          country: 'FR',
          currency: 'EUR',
          stations: [{ external_id: '1', name: 'Station', prices: [{ grade: 'E10', octane: null, price: '1.80', currency: 'EUR', updated_at: null }] }],
          warnings: [],
        }
      : undefined,
    isLoading: false,
  }),
}))

/** The nine parent fields the server works out from the lines (fuel_lines.DERIVED_FIELDS). */
const DERIVED = [
  'liters',
  'price_per_unit',
  'cost',
  'price_basis',
  'fuel_type_used',
  'fuel_grade',
  'octane',
  'octane_scale',
  'diesel_grade',
]
const BLOCKED = 'To add another fuel, clear any charge, propane or missed fill-up details and price it per volume.'
const US_GALLON_L = 3.785411784
const UK_GALLON_L = 4.54609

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

/** A stored fill-up as the API answers it; single fuel unless `lines` says otherwise. */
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

/** What Task 4 test 8 stores for the gross and net POST: 50.000 L, gross 72.00, rebate 2.00. */
const grossAndNet = (): FuelRecord =>
  record(
    { liters: '50.000', price_per_unit: '1.4400', cost: '70.00', rebate: '2.00', fuel_type_used: 'e85' },
    [
      ['gasoline', '40.000', '1.5000', '60.00'],
      ['e85', '10.000', '1.2000', '12.00'],
    ],
  )

const PROPS = { vin: VIN, onClose: vi.fn(), onSuccess: vi.fn() }

// The AI receipt panel, off unless a case turns it on, and the draft a read hands back.
const receipts = { enabled: false }
const RECEIPT_DRAFT = { cost: 30, liters: 20, price_per_unit: 1.5, fuel_type_used: 'gasoline' }

/** The vehicle GET as a case wants it: answered, never answered, or failed. */
function vehicleAnswers(answer: () => Promise<unknown>): void {
  mockedApiGet.mockImplementation((url: string) => {
    if (url === '/settings/public') {
      return Promise.resolve({ data: { settings: [{ key: 'llm_receipt_parse_enabled', value: receipts.enabled ? 'true' : 'false' }] } })
    }
    // The create-mode last fill-up list and the towed trailers.
    if (url.includes('/fuel') || url.includes('/towed')) return Promise.resolve({ data: { records: [] } })
    return answer()
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  unitState.units = null
  station.prices = false
  receipts.enabled = false
  vehicle = mockVehicle()
  mockedApiPost.mockImplementation((url: string) =>
    Promise.resolve({ data: url.endsWith('/parse-receipt') ? { draft: RECEIPT_DRAFT, source: 'llm', attachable: false } : {} }),
  )
  mockedApiPut.mockResolvedValue({ data: {} })
  vehicleAnswers(() => Promise.resolve({ data: vehicle }))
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
const removeButton = (n: number): HTMLElement => screen.getByRole('button', { name: `Remove fuel ${n}` })
const summary = (name: 'volume' | 'total' | 'price'): string | null | undefined =>
  document.getElementById(`fuel-lines-${name}`)?.textContent
const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement
const submitButton = (): HTMLButtonElement =>
  document.querySelector('button[form="fuel-record-form"]') as HTMLButtonElement
const tankBox = (): HTMLInputElement | null => field('tank_ethanol_pct')

const putBody = (): Record<string, unknown> => mockedApiPut.mock.calls.at(-1)?.[1] as Record<string, unknown>
const postBody = (): Record<string, unknown> => mockedApiPost.mock.calls.at(-1)?.[1] as Record<string, unknown>
const lastSuggestionAsk = (): { enabled: boolean } | undefined => suggestionHook.mock.calls.at(-1)?.[0]

/** A new fill-up on a flex car offers the button once the vehicle has loaded. */
async function created(): Promise<void> {
  await waitFor(() => expect(addButton()).not.toBeNull())
}

/** An edit's Update waits for the vehicle, so this is "the vehicle has loaded". */
async function editLoaded(): Promise<void> {
  await waitFor(() => expect(submitButton()).toBeEnabled())
}

async function addFuel(): Promise<void> {
  await waitFor(() => expect(addButton()).toBeEnabled())
  const lines = document.querySelectorAll('[id^="fuel-line-"][id$="-liters"]').length
  fireEvent.click(addButton() as HTMLButtonElement)
  await waitFor(() => expect(line(Math.max(lines, 1), 'liters')).not.toBeNull())
}

function fillLine(index: number, fuel: 'gasoline' | 'e85', liters: string, price: string): void {
  type(line(index, 'fuel_type'), fuel)
  type(line(index, 'liters'), liters)
  type(line(index, 'price_per_unit'), price)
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

describe('1. who gets "Add another fuel"', () => {
  it.each([
    ['a gasoline and E85 car', {}],
    ['an E85-only car', { fuel_type: 'e85', fuel_type_secondary: null }],
  ])('%s that the server calls flex gets it', async (_case, fuels) => {
    vehicle = mockVehicle(fuels)
    render(<FuelRecordForm {...PROPS} />)
    await created()
    expect(addButton()).toBeEnabled()
    expect(screen.queryByText(BLOCKED)).not.toBeInTheDocument()
  })

  // Regression guard: passes before Task 7's code, since there was no button to show.
  it('a car the server says is not flex never gets it', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} />)
    // The octane box shows once the vehicle has loaded, so the gate has had its say by then.
    await waitFor(() => expect(field('octane')).not.toBeNull())
    expect(addButton()).toBeNull()
  })

  it('a missed fill-up blocks it, and says why', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    fireEvent.click(field('missed_fillup') as HTMLInputElement)
    await waitFor(() => expect(addButton()).toBeDisabled())
    expect(screen.getByText(BLOCKED)).toBeInTheDocument()
    fireEvent.click(field('missed_fillup') as HTMLInputElement)
    await waitFor(() => expect(addButton()).toBeEnabled())
    expect(screen.queryByText(BLOCKED)).not.toBeInTheDocument()
  })

  it('a kWh figure on a flex car that plugs in blocks it until it is cleared', async () => {
    vehicle = mockVehicle({ fuel_type: 'e85', fuel_type_secondary: 'electric' })
    render(<FuelRecordForm {...PROPS} />)
    await created()
    // Litres first, so the basis stays per volume and only the kWh can block.
    type(field('liters'), '20')
    type(field('kwh'), '30')
    await waitFor(() => expect(addButton()).toBeDisabled())
    expect(screen.getByText(BLOCKED)).toBeInTheDocument()
    type(field('kwh'), '')
    await waitFor(() => expect(addButton()).toBeEnabled())
  })

  it('a charge level with no kWh on an electric and E85 car blocks it until it is cleared', async () => {
    vehicle = mockVehicle({ fuel_type: 'e85', fuel_type_secondary: 'electric' })
    render(<FuelRecordForm {...PROPS} />)
    await created()
    expect(field('kwh')?.value).toBe('')
    type(field('charge_level'), 'L2')
    await waitFor(() => expect(addButton()).toBeDisabled())
    expect(screen.getByText(BLOCKED)).toBeInTheDocument()
    type(field('charge_level'), '')
    await waitFor(() => expect(addButton()).toBeEnabled())
  })

  it('propane in the box blocks it until it is cleared', async () => {
    vehicle = mockVehicle({ fuel_type: 'propane_lpg', fuel_type_secondary: 'e85' })
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('propane_liters'), '12')
    await waitFor(() => expect(addButton()).toBeDisabled())
    expect(screen.getByText(BLOCKED)).toBeInTheDocument()
    type(field('propane_liters'), '')
    await waitFor(() => expect(addButton()).toBeEnabled())
  })

  it('a price per tank blocks it until the basis is per volume', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('price_basis'), 'per_tank')
    await waitFor(() => expect(addButton()).toBeDisabled())
    expect(screen.getByText(BLOCKED)).toBeInTheDocument()
    type(field('price_basis'), 'per_volume')
    await waitFor(() => expect(addButton()).toBeEnabled())
  })
})

describe('2. adding a fuel', () => {
  it('the typed fill becomes fuel 1 and fuel 2 starts empty, with a read-only summary in place of the top boxes', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '7')
    type(field('price_per_unit'), '3.019')
    type(field('fuel_type_used'), 'e85')
    // Today's total, 7 x 3.019.
    await waitFor(() => expect(field('cost')?.value).toBe('21.13'))

    await addFuel()
    expect(line(0, 'fuel_type')?.value).toBe('e85')
    expect(line(0, 'liters')?.value).toBe('7')
    expect(line(0, 'price_per_unit')?.value).toBe('3.019')
    expect(line(0, 'cost')?.value).toBe('21.13')
    expect(line(1, 'fuel_type')?.value).toBe('')
    expect(line(1, 'liters')?.value).toBe('')
    expect(line(1, 'price_per_unit')?.value).toBe('')
    expect(line(1, 'cost')?.value).toBe('')
    expect(screen.getByText('Fuel 1')).toBeInTheDocument()
    expect(screen.getByText('Fuel 2')).toBeInTheDocument()

    expect(field('liters')).toBeNull()
    expect(field('price_per_unit')).toBeNull()
    expect(field('cost')).toBeNull()
    expect(summary('volume')).toBe('7.00 L')
    expect(summary('total')).toBe('$21.13')
    expect(summary('price')).toBe('$3.0186')
    expect(screen.getByText('Adds up the fuels below, less the rebate')).toBeInTheDocument()

    // A third fits, a fourth doesn't.
    await addFuel()
    expect(line(2, 'liters')).not.toBeNull()
    expect(addButton()).toBeNull()
  })

  it.each([
    ['a gasoline and E85 car', {}, ['fuel_type_used', 'octane', 'octane_scale', 'price_basis', 'missed_fillup']],
    [
      'an E85 car that plugs in',
      { fuel_type: 'e85', fuel_type_secondary: 'electric' },
      ['kwh', 'soc_start_pct', 'soc_end_pct', 'battery_soh_pct', 'charge_level', 'charge_location', 'missed_fillup', 'missed_charge'],
    ],
    ['a propane and E85 car', { fuel_type: 'propane_lpg', fuel_type_secondary: 'e85' }, ['propane_liters']],
    ['a diesel and E85 car', { fuel_type: 'diesel', fuel_type_secondary: 'e85' }, ['diesel_grade']],
  ])('on %s the single-fuel boxes go in lines mode', async (_case, fuels, ids) => {
    vehicle = mockVehicle(fuels)
    render(<FuelRecordForm {...PROPS} />)
    await created()
    for (const id of ids) expect(field(id), id).not.toBeNull()
    await addFuel()
    for (const id of ids) expect(field(id), id).toBeNull()
  })

  it("the station's price hint goes in lines mode, since it writes the top price", async () => {
    station.prices = true
    render(<FuelRecordForm {...PROPS} record={record({ station_address_book_id: 5, station_name: 'Station' })} />)
    await editLoaded()
    expect(await screen.findByRole('button', { name: 'Use this price' })).toBeInTheDocument()
    expect(field('fuel_grade')).not.toBeNull()

    await addFuel()
    expect(screen.queryByRole('button', { name: 'Use this price' })).not.toBeInTheDocument()
    expect(field('fuel_grade')).toBeNull()
  })
})

describe('3. line totals', () => {
  it('a line totals itself through pumpTotal, keeps a typed total, and the summary follows', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()

    // 1 x 1.005 is 1.00 in float toFixed; the pump says 1.01.
    type(line(0, 'liters'), '1')
    type(line(0, 'price_per_unit'), '1.005')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('1.01'))

    type(line(1, 'liters'), '10')
    type(line(1, 'price_per_unit'), '1.2')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('12.00'))
    expect(summary('total')).toBe('$13.01')

    // A typed total stays when the price moves after it.
    type(line(0, 'cost'), '2')
    type(line(0, 'price_per_unit'), '1.5')
    expect(line(0, 'cost')?.value).toBe('2')
    await waitFor(() => expect(summary('total')).toBe('$14.00'))
    expect(summary('volume')).toBe('11.00 L')
  })
})

describe('4 to 6. the create payload', () => {
  it('4. two lines post the lines and the rebate, and none of the derived fields', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '30', '1')
    fillLine(1, 'e85', '20', '1.25')
    type(line(1, 'ethanol_pct'), '70')
    type(field('rebate'), '2')

    const body = await submitAndPost()
    expect(body.lines).toEqual([
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 30, price_per_unit: 1, cost: 30 },
      { fuel_type: 'e85', ethanol_pct: 70, liters: 20, price_per_unit: 1.25, cost: 25 },
    ])
    expect(body.rebate).toBe(2)
    for (const key of DERIVED) expect(Object.keys(body), key).not.toContain(key)
  })

  it('5. US gallons go out as litres and per-litre prices, each line totalled as the pump reads', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '7.0', '3.019')
    fillLine(1, 'e85', '4.5', '3.019')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('13.59'))
    // 34.72 over 43.532 L is 0.7976 a litre, shown per gallon at the price box's 3 places.
    expect(summary('price')).toBe('$3.019')

    const body = await submitAndPost()
    const lines = body.lines as Array<Record<string, number>>
    expect(lines.map((l) => l.liters)).toEqual([26.498, 17.034])
    for (const l of lines) expect(l.price_per_unit).toBeCloseTo(3.019 / US_GALLON_L, 6)
    expect(lines[0].cost).toBe(21.13)
    expect(lines[1].cost).toBe(13.59)
  })

  // Regression guard: passes before Task 7's code; it pins that a single fuel posts as today.
  it('6. a single fuel on a flex car posts its litres as today and no lines key', async () => {
    render(<FuelRecordForm {...PROPS} />)
    // The octane box shows once the vehicle has loaded; the button would need Task 7.
    await waitFor(() => expect(field('octane')).not.toBeNull())
    type(field('odometer_km'), '1000')
    type(field('liters'), '40')
    type(field('price_per_unit'), '1.5')

    const body = await submitAndPost()
    expect(body).toMatchObject({ liters: 40, price_per_unit: 1.5, cost: 60, price_basis: 'per_volume', fuel_type_used: 'gasoline' })
    expect(Object.keys(body)).not.toContain('lines')
  })
})

describe('7 and 8. the edit payload', () => {
  it('7. a notes-only edit of a lined fill sends the single-fuel keys less the derived nine, never as null, and no lines', async () => {
    const single = render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    type(field('notes'), 'washed it')
    const singleKeys = Object.keys(await submitAndPut())
    single.unmount()

    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('notes'), 'washed it')
    const body = await submitAndPut()

    expect(Object.keys(body).sort()).toEqual(singleKeys.filter((key) => !DERIVED.includes(key)).sort())
    expect(Object.keys(body)).not.toContain('lines')
    // F4-1: on Keep an explicit null on a derived field is a 422, so none goes out at all.
    const wire = JSON.parse(JSON.stringify(body)) as Record<string, unknown>
    for (const key of DERIVED) expect(key in wire, key).toBe(false)
    expect(wire.notes).toBe('washed it')
  })

  // Regression guard: the metric case above is the red one; this pins that the gallon seeds read back as untouched.
  it('7. in US gallons, a notes-only edit of a lined fill sends no lines and none of the derived nine', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('notes'), 'washed it')
    const body = await submitAndPut()

    const wire = JSON.parse(JSON.stringify(body)) as Record<string, unknown>
    expect('lines' in wire).toBe(false)
    for (const key of DERIVED) expect(key in wire, key).toBe(false)
    expect(wire.notes).toBe('washed it')
  })

  it('8. editing one line sends both lines, the untouched one at its stored litres, and re-totals the edited one', async () => {
    unitState.units = IMPERIAL_UNITS
    const stored = record({ liters: '37.034', price_per_unit: '1.0420', cost: '38.59', fuel_type_used: 'e85' }, [
      ['e85', '20.000', '1.2500', '25.00'],
      ['gasoline', '17.034', '0.7975', '13.59'],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    // 17.034 L is 4.50 gal at 3.019 a gallon.
    expect(line(1, 'liters')?.value).toBe('4.5')
    expect(line(1, 'price_per_unit')?.value).toBe('3.019')
    expect(line(1, 'cost')?.value).toBe('13.59')

    type(line(1, 'liters'), '6.0')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('18.11'))
    let body = await submitAndPut()
    expect(body.lines).toEqual([
      { fuel_type: 'e85', ethanol_pct: null, liters: 20, price_per_unit: 1.25, cost: 25 },
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 22.712, price_per_unit: 0.7975, cost: 18.11 },
    ])
    for (const key of DERIVED) expect(Object.keys(body), key).not.toContain(key)

    // A total typed this session stays through the next volume edit.
    type(line(1, 'cost'), '20.00')
    type(line(1, 'liters'), '6.5')
    body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[1]).toMatchObject({ cost: 20 })
  })

  // Check first (Task 7 step 1): a line removed and typed back the same is the stored line,
  // so it reads as kept, the way RHF's dirty check reads a value back at its default.
  it('8. a line removed and typed back the same is read the way RHF reads it', async () => {
    const stored = record({ liters: '25.000', price_per_unit: '1.0800', cost: '27.00' }, [
      ['gasoline', '10.000', '1.0000', '10.00'],
      ['e85', '10.000', '1.2000', '12.00'],
      ['gasoline', '5.000', '1.0000', '5.00'],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(3))
    await waitFor(() => expect(line(2, 'liters')).toBeNull())
    await addFuel()
    fillLine(2, 'gasoline', '5', '1')
    await waitFor(() => expect(line(2, 'cost')?.value).toBe('5.00'))

    // Same values, same count: nothing goes out and the server keeps the lines it has.
    let body = await submitAndPut()
    expect(Object.keys(body)).not.toContain('lines')

    // Typed back different, it's a change.
    type(line(2, 'liters'), '6')
    body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[2]).toEqual({
      fuel_type: 'gasoline',
      ethanol_pct: null,
      liters: 6,
      price_per_unit: 1,
      cost: 6,
    })
  })

  it('8. a stored line edited and typed back keeps the total it shows, not the stored one', async () => {
    // The stored total took a car wash along, so it isn't the pump total of the litres.
    const stored = record({ liters: '20.000', price_per_unit: '1.1250', cost: '22.50' }, [
      ['gasoline', '10.000', '1.0000', '10.50'],
      ['e85', '10.000', '1.2000', '12.00'],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    // 10.5 L totals to the stored 10.50, so when the litres go back nothing else reads as changed.
    type(line(0, 'liters'), '10.5')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('10.50'))
    type(line(0, 'liters'), '10')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('10.00'))

    // The litres read clean again, but the total on screen is new, so the lines go out with it.
    const body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[0]).toEqual({
      fuel_type: 'gasoline',
      ethanol_pct: null,
      liters: 10,
      price_per_unit: 1,
      cost: 10,
    })
  })

  it('8. the last of three lines removed sends the two left', async () => {
    const stored = record({ liters: '25.000', price_per_unit: '1.0800', cost: '27.00' }, [
      ['gasoline', '10.000', '1.0000', '10.00'],
      ['e85', '10.000', '1.2000', '12.00'],
      ['gasoline', '5.000', '1.0000', '5.00'],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(3))
    await waitFor(() => expect(line(2, 'liters')).toBeNull())

    const body = await submitAndPut()
    expect(body.lines).toEqual([
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 10, price_per_unit: 1, cost: 10 },
      { fuel_type: 'e85', ethanol_pct: null, liters: 10, price_per_unit: 1.2, cost: 12 },
    ])
  })

  it('8. a line removed from three, with the same count never seeded, sends the two left', async () => {
    const stored = record({ liters: '25.000', price_per_unit: '1.0800', cost: '27.00' }, [
      ['gasoline', '10.000', '1.0000', '10.00'],
      ['e85', '10.000', '1.2000', '12.00'],
      ['gasoline', '5.000', '1.0000', '5.00'],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(line(2, 'liters')).toBeNull())

    const body = await submitAndPut()
    expect(body.lines).toEqual([
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 10, price_per_unit: 1, cost: 10 },
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 5, price_per_unit: 1, cost: 5 },
    ])
  })
})

describe('8. removing the middle of three lines in US gallons', () => {
  // Regression guard: Task 7 keyed origins by field id from the start. An index-keyed origin
  // would read fuel 3's gallons against fuel 2's seed and send a converted 22.701 L.
  it("each line left sends its own stored litres and price, not the removed line's", async () => {
    unitState.units = IMPERIAL_UNITS
    const stored = record({ liters: '49.734', price_per_unit: '0.8432', cost: '41.75' }, [
      ['gasoline', '17.034', '0.7975', '13.59'],
      ['e85', '10.000', '1.0000', '10.00'],
      ['gasoline', '22.700', '0.8000', '18.16'],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(line(2, 'liters')).toBeNull())

    const body = await submitAndPut()
    expect(body.lines).toEqual([
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 17.034, price_per_unit: 0.7975, cost: 13.59 },
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 22.7, price_per_unit: 0.8, cost: 18.16 },
    ])
  })
})

describe('9. removing back to one fuel', () => {
  it('the fuel left lands in the top boxes, its total less the rebate clamped at 0, and the edit collapses', async () => {
    const stored = record(
      { liters: '30.000', price_per_unit: '1.2333', cost: '7.00', rebate: '30.00', fuel_type_used: 'e85' },
      [
        ['e85', '10.000', '1.2000', '12.00'],
        ['gasoline', '20.000', '1.2500', '25.00'],
      ],
    )
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    expect(field('liters')).toBeNull()

    fireEvent.click(removeButton(1))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    expect(line(0, 'liters')).toBeNull()
    expect(field('liters')?.value).toBe('20')
    expect(field('price_per_unit')?.value).toBe('1.250')
    expect(field('fuel_type_used')?.value).toBe('gasoline')
    // 25.00 less a 30.00 rebate is 0, as totalFor clamps it.
    expect(field('cost')?.value).toBe('0.00')

    const body = await submitAndPut()
    expect(body).toMatchObject({
      lines: [],
      liters: 20,
      price_per_unit: 1.25,
      price_basis: 'per_volume',
      cost: 0,
      rebate: 30,
      fuel_type_used: 'gasoline',
    })
  })
})

describe('9. removing back to one fuel on a car that also plugs in', () => {
  it("the fuel left is a pick, so the plug-in's fill rule doesn't swap it", async () => {
    vehicle = mockVehicle({ fuel_type: 'e85', fuel_type_secondary: 'electric' })
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'e85', '20', '1')
    fillLine(1, 'gasoline', '10', '1.5')
    fireEvent.click(removeButton(1))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    expect(field('fuel_type_used')?.value).toBe('gasoline')

    const body = await submitAndPost()
    expect(body).toMatchObject({ liters: 10, price_per_unit: 1.5, cost: 15, fuel_type_used: 'gasoline' })
    expect(Object.keys(body)).not.toContain('lines')
  })
})

describe('10 and 14. line validation', () => {
  it('10. a line with nothing in it says what it needs, and an ethanol over 100 is out of range', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    type(line(0, 'ethanol_pct'), '101')
    fireEvent.submit(drawerForm())

    // Fuel 1 took the fill's own fuel, the car's gasoline; fuel 2 has none.
    expect(await screen.findAllByText('Pick the fuel')).toHaveLength(1)
    expect(document.getElementById('fuel-line-1-fuel_type-error')?.textContent).toBe('Pick the fuel')
    expect(screen.getAllByText('Enter how much of this fuel went in')).toHaveLength(2)
    expect(screen.getAllByText('Enter a price or a total for this fuel')).toHaveLength(2)
    expect(screen.getByText('Ethanol must be between 0 and 100%')).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('14. a line volume of 0 has to be more than 0', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '0', '1')
    fillLine(1, 'e85', '10', '1')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText('The volume has to be more than 0')).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('14. a line price is capped where the API caps it, per litre', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    // 3.7 billion a gallon is under the per-litre cap; 3.8 billion is over it.
    fillLine(0, 'gasoline', '1', '3700000000')
    fillLine(1, 'e85', '1', '3800000000')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText('Price too large')).toBeInTheDocument()
    expect(document.getElementById('fuel-line-1-price_per_unit-error')?.textContent).toBe('Price too large')
    expect(document.getElementById('fuel-line-0-price_per_unit-error')).toBeNull()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it("14. a rebate can't be more than the fuels cost", async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '10', '1')
    fillLine(1, 'e85', '10', '1')
    type(field('rebate'), '20.01')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText("The rebate can't be more than the fuels cost")).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()

    type(field('rebate'), '20')
    const body = await submitAndPost()
    expect(body.rebate).toBe(20)
  })

  it('14. a line priced 0 with a total of 0 still saves', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '10', '0')
    type(line(0, 'cost'), '0')
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPost()
    expect((body.lines as Array<Record<string, unknown>>)[0]).toMatchObject({ price_per_unit: 0, cost: 0 })
  })
})

describe('11. the tank box in lines mode', () => {
  it('shows on a flex car and its value is sent', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    expect(tankBox()).not.toBeNull()
    fillLine(0, 'gasoline', '30', '1')
    fillLine(1, 'e85', '20', '1.25')
    type(tankBox(), '42')

    const body = await submitAndPost()
    expect(body.tank_ethanol_pct).toBe(42)
  })

  it('shows on an electric and E85 car promoted from empty top boxes, and LiveLink is asked', async () => {
    vehicle = mockVehicle({ fuel_type: 'electric', fuel_type_secondary: 'e85' })
    render(<FuelRecordForm {...PROPS} />)
    await created()
    // The empty top boxes read as a charge here: the fuel follows the car's own, electric.
    expect(field('fuel_type_used')?.value).toBe('electric')
    expect(tankBox()).toBeNull()
    expect(lastSuggestionAsk()?.enabled).toBe(false)
    // A new fill on an electric car starts per kWh, which blocks the split until it's per volume.
    expect(addButton()).toBeDisabled()
    type(field('price_basis'), 'per_volume')

    await addFuel()
    await waitFor(() => expect(tankBox()).not.toBeNull())
    expect(lastSuggestionAsk()?.enabled).toBe(true)
    type(field('odometer_km'), '1000')
    fillLine(0, 'gasoline', '30', '1')
    fillLine(1, 'e85', '20', '1.25')
    type(tankBox(), '30')

    const body = await submitAndPost()
    expect(body.tank_ethanol_pct).toBe(30)
    expect(body.lines).toHaveLength(2)
  })
})

describe('16. the create pre-checks in lines mode', () => {
  it('a full lined fill needs a reading, and the lines count as the amount', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    fillLine(0, 'gasoline', '30', '1')
    fillLine(1, 'e85', '20', '1.25')
    fireEvent.submit(drawerForm())
    expect(
      await screen.findByText('Enter a reading for a full tank: the odometer, or engine hours on a vehicle tracked by hours'),
    ).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()

    type(field('odometer_km'), '1000')
    await submitAndPost()
    expect(screen.queryByText(/^Enter the amount, or check/)).not.toBeInTheDocument()
    expect(screen.queryByText(/needs the amount filled/)).not.toBeInTheDocument()
  })
})

describe('17. a hidden incompatible value', () => {
  it("a stored kWh of 0 with no kWh box doesn't block the split and goes out as null", async () => {
    render(<FuelRecordForm {...PROPS} record={record({ kwh: '0' })} />)
    await editLoaded()
    expect(field('kwh')).toBeNull()
    await addFuel()
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    expect(body.kwh).toBeNull()
    expect(body.lines).toHaveLength(2)
  })
})

const LOCKED = "This vehicle isn't flex fuel any more, so these fuels can't be edited."
const convertButton = (): HTMLElement | null => screen.queryByRole('button', { name: 'Make it a single fuel' })
/** Every box the lines render, read-only or not. */
const lineControls = (): HTMLElement[] =>
  Array.from(document.querySelectorAll<HTMLElement>('input[id^="fuel-line-"], select[id^="fuel-line-"]'))
/** The line boxes someone could type in or pick from. */
const editableLineControls = (): HTMLElement[] =>
  lineControls().filter((el) => (el instanceof HTMLSelectElement ? !el.disabled : !(el as HTMLInputElement).readOnly && !(el as HTMLInputElement).disabled))
/** Leaves the wire as JSON has it, so an undefined key reads as absent. */
const wire = (body: Record<string, unknown>): Record<string, unknown> => JSON.parse(JSON.stringify(body)) as Record<string, unknown>

/** "Make it a single fuel", then the fuel named. */
async function convertTo(fuel: 'Gasoline' | 'Not sure'): Promise<void> {
  fireEvent.click(convertButton() as HTMLElement)
  const ask = await screen.findByRole('group', { name: 'Which fuel was it?' })
  fireEvent.click(within(ask).getByRole('button', { name: fuel }))
  await waitFor(() => expect(field('liters')).not.toBeNull())
}

describe('T8 1. a lined record before the vehicle settles', () => {
  // Regression guards, these two: there was no locked copy or convert before Task 8. They kill
  // one gated on !isFlexFuel alone, which is false before the vehicle answers and after it fails.
  it('before the vehicle answers, the lines are read-only, and nothing says locked or offers the convert', async () => {
    vehicleAnswers(() => new Promise(() => {}))
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await waitFor(() => expect(line(0, 'liters')).not.toBeNull())
    await act(async () => {})
    expect(line(0, 'liters')?.value).toBe('40')
    expect(lineControls().length).toBeGreaterThan(0)
    expect(editableLineControls()).toEqual([])
    expect(screen.queryByText(LOCKED)).not.toBeInTheDocument()
    expect(convertButton()).toBeNull()
    // The save waits for the vehicle.
    expect(submitButton()).toBeDisabled()
  })

  it('after the vehicle fails, the same, and a notes-only save keeps the lines', async () => {
    vehicleAnswers(() => Promise.reject(new Error('Network Error')))
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    expect(lineControls().length).toBeGreaterThan(0)
    expect(editableLineControls()).toEqual([])
    expect(screen.queryByText(LOCKED)).not.toBeInTheDocument()
    expect(convertButton()).toBeNull()
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    for (const key of DERIVED) expect(key in body, key).toBe(false)
    expect(body.notes).toBe('washed it')
  })
})

describe('T8 1. a lined record on a car that is not flex any more', () => {
  const SETS: Array<[string, UnitSet]> = [
    ['metric', METRIC_UNITS],
    ['US gallons', IMPERIAL_UNITS],
    ['UK gallons', UK_IMPERIAL_UNITS],
  ]

  beforeEach(() => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
  })

  it('shows the lines with no boxes and the sums in place of the top boxes, says why, and a notes-only save keeps the lines', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    expect(await screen.findByText(LOCKED)).toBeInTheDocument()
    expect(lineControls()).toEqual([])
    expect(screen.getByText('Fuel 1')).toBeInTheDocument()
    expect(screen.getByText('Fuel 2')).toBeInTheDocument()
    expect(document.getElementById('fuel-line-0')).toHaveTextContent('40.00 L')
    expect(document.getElementById('fuel-line-1')).toHaveTextContent('10.00 L')
    expect(document.getElementById('fuel-line-0')).toHaveTextContent('Gasoline')
    expect(document.getElementById('fuel-line-1')).toHaveTextContent('E85 / Flex fuel')
    // The top boxes stay away: the read-only sums stand in for them.
    expect(field('liters')).toBeNull()
    expect(field('price_per_unit')).toBeNull()
    expect(field('cost')).toBeNull()
    expect(summary('volume')).toBe('50.00 L')
    expect(summary('total')).toBe('$70.00')
    expect(addButton()).toBeNull()
    expect(screen.queryByRole('button', { name: 'Remove fuel 1' })).toBeNull()
    type(field('notes'), 'washed it')

    // F4-1: a Keep sends none of the derived nine, not even as null.
    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    for (const key of DERIVED) expect(key in body, key).toBe(false)
    expect(body.notes).toBe('washed it')
  })

  it('"Make it a single fuel" asks which fuel; gasoline puts the stored fill-up in editable top boxes, and the save collapses', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    fireEvent.click(convertButton() as HTMLElement)
    const ask = await screen.findByRole('group', { name: 'Which fuel was it?' })
    // F-2: the fill's own two fuels, though the car lists only gasoline now.
    expect(within(ask).getAllByRole('button').map((button) => button.textContent)).toEqual(['Gasoline', 'E85 / Flex fuel', 'Not sure'])

    fireEvent.click(within(ask).getByRole('button', { name: 'Gasoline' }))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    expect(field('liters')?.value).toBe('50')
    expect(field('price_per_unit')?.value).toBe('1.440')
    expect(field('cost')?.value).toBe('70.00')
    for (const id of ['liters', 'price_per_unit', 'cost']) expect(field(id), id).toBeEnabled()
    expect(screen.queryByText(LOCKED)).not.toBeInTheDocument()
    expect(document.getElementById('fuel-line-0')).toBeNull()

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 50, price_per_unit: 1.44, cost: 70, rebate: 2, fuel_type_used: 'gasoline' })
  })

  // Nothing in the table holds a line to gasoline or E85, so a hand-edited row can carry anything.
  it("leaves a stored fuel it doesn't know unnamed rather than guess", async () => {
    const stored = grossAndNet()
    const lines = stored.lines.map((line, index) => (index === 1 ? { ...line, fuel_type: 'kerosene' } : line))
    render(<FuelRecordForm {...PROPS} record={{ ...stored, lines }} />)
    await editLoaded()
    expect(await screen.findByText(LOCKED)).toBeInTheDocument()
    expect(document.getElementById('fuel-line-1')).toHaveTextContent('10.00 L')
    expect(document.getElementById('fuel-line-1')).not.toHaveTextContent(/Gasoline|E85/)
  })

  // The lines are gasoline or E85 litres, so the chooser offers the fill's own, never the car's other fuels.
  it("on a car that still plugs in, the chooser has no electric, only the fill's own fuels", async () => {
    vehicle = mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'electric', is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    fireEvent.click(convertButton() as HTMLElement)
    const ask = await screen.findByRole('group', { name: 'Which fuel was it?' })
    expect(within(ask).getAllByRole('button').map((button) => button.textContent)).toEqual(['Gasoline', 'E85 / Flex fuel', 'Not sure'])
  })

  it('on a car that is diesel only now, the chooser offers both line fuels, and E85 goes out as e85', async () => {
    vehicle = mockVehicle({ fuel_type: 'diesel', fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    fireEvent.click(convertButton() as HTMLElement)
    const ask = await screen.findByRole('group', { name: 'Which fuel was it?' })
    expect(within(ask).getAllByRole('button').map((button) => button.textContent)).toEqual(['Gasoline', 'E85 / Flex fuel', 'Not sure'])
    fireEvent.click(within(ask).getByRole('button', { name: 'E85 / Flex fuel' }))
    await waitFor(() => expect(field('liters')).not.toBeNull())

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 50, price_per_unit: 1.44, cost: 70, rebate: 2, fuel_type_used: 'e85' })
  })

  it('a rebate over the stored fuels takes the total to 0, never below', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('rebate'), '80')
    await waitFor(() => expect(summary('total')).toBe('$0.00'))
    await convertTo('Gasoline')
    expect(field('cost')?.value).toBe('0.00')

    const body = await submitAndPut()
    expect(body.cost).toBe(0)
    expect(body.rebate).toBe(80)
  })

  it('"Not sure" sends the fuel as null', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    await convertTo('Not sure')

    const body = wire(await submitAndPut())
    expect(body.lines).toEqual([])
    expect('fuel_type_used' in body).toBe(true)
    expect(body.fuel_type_used).toBeNull()
  })

  it.each(SETS)('%s: converted and saved untouched, it sends the stored litres, price, total and rebate exactly', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    await convertTo('Gasoline')

    const body = await submitAndPut()
    expect(body.liters).toBe(50)
    expect(body.price_per_unit).toBe(1.44)
    expect(body.cost).toBe(70)
    expect(body.rebate).toBe(2)
  })

  it.each(SETS)('%s: a rebate changed to 5.00 before the convert takes the net to 67, and the litres and price stay exact', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('rebate'), '5.00')
    await waitFor(() => expect(summary('total')).toBe('$67.00'))
    await convertTo('Gasoline')
    expect(field('cost')?.value).toBe('67.00')

    const body = await submitAndPut()
    expect(body.liters).toBe(50)
    expect(body.price_per_unit).toBe(1.44)
    expect(body.cost).toBe(67)
    expect(body.rebate).toBe(5)
  })
})

describe('17. a stored tank pair', () => {
  it('goes out as null with the lines, which the server would refuse otherwise', async () => {
    vehicle = mockVehicle({ fuel_type: 'propane_lpg', fuel_type_secondary: 'e85' })
    render(<FuelRecordForm {...PROPS} record={record({ tank_size_kg: '9.07', tank_quantity: 1 })} />)
    await editLoaded()
    await addFuel()
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    expect(body).toMatchObject({ tank_size_kg: null, tank_quantity: null })
    expect(body.lines).toHaveLength(2)
  })

  it('stays out of a lined save when none is stored, as a single save leaves it', async () => {
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await addFuel()
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    expect(Object.keys(body)).not.toContain('tank_size_kg')
    expect(Object.keys(body)).not.toContain('tank_quantity')
  })
})

describe('2. the hidden top boxes in lines mode', () => {
  it("aren't checked, so unreadable text left in one can't block the save", async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    type(field('liters'), 'abc')
    type(field('cost'), 'abc')
    await addFuel()
    expect(line(0, 'liters')?.value).toBe('')
    fillLine(0, 'gasoline', '30', '1')
    fillLine(1, 'e85', '20', '1.25')

    const body = await submitAndPost()
    expect(body.lines).toHaveLength(2)
  })
})

describe('12. gross and net, the proof checklist (metric, gasoline and E85)', () => {
  it('create: the net total promotes to a gross line, and the POST carries gross lines and the rebate', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    type(field('liters'), '40')
    type(field('price_per_unit'), '1.5')
    type(field('rebate'), '2.00')
    await waitFor(() => expect(field('cost')?.value).toBe('58.00'))

    await addFuel()
    expect(line(0, 'fuel_type')?.value).toBe('gasoline')
    expect(line(0, 'liters')?.value).toBe('40')
    expect(line(0, 'price_per_unit')?.value).toBe('1.500')
    expect(line(0, 'cost')?.value).toBe('60.00')
    fillLine(1, 'e85', '10', '1.2')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('12.00'))
    expect(summary('volume')).toBe('50.00 L')
    expect(summary('total')).toBe('$70.00')
    expect(summary('price')).toBe('$1.4400')

    const body = await submitAndPost()
    expect(body.lines).toEqual([
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 40, price_per_unit: 1.5, cost: 60 },
      { fuel_type: 'e85', ethanol_pct: null, liters: 10, price_per_unit: 1.2, cost: 12 },
    ])
    expect(body.rebate).toBe(2)
    for (const key of DERIVED) expect(Object.keys(body), key).not.toContain(key)
  })

  it('edit: a rebate change moves only the summary and goes out alone; removing fuel 2 collapses to the net', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    expect(summary('total')).toBe('$70.00')
    type(field('rebate'), '5.00')
    await waitFor(() => expect(summary('total')).toBe('$67.00'))
    expect(line(0, 'cost')?.value).toBe('60.00')

    let body = await submitAndPut()
    expect(body.rebate).toBe(5)
    expect(Object.keys(body)).not.toContain('cost')
    expect(Object.keys(body)).not.toContain('lines')

    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')).not.toBeNull())
    expect(field('cost')?.value).toBe('55.00')
    body = await submitAndPut()
    expect(body).toMatchObject({
      lines: [],
      liters: 40,
      price_per_unit: 1.5,
      cost: 55,
      rebate: 5,
      fuel_type_used: 'gasoline',
    })
  })
})

describe('R21. promoting a total the rebate clamped to 0', () => {
  const REBATE_ERROR = "The rebate can't be more than the fuels cost"

  it('a 25.00 fill with a 30.00 rebate promotes at the pump total, and the rebate check flags the overrun', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    type(field('liters'), '10')
    type(field('price_per_unit'), '2.5')
    type(field('rebate'), '30.00')
    await waitFor(() => expect(field('cost')?.value).toBe('0.00'))

    await addFuel()
    // grossFromNet(0, 30) would say 30.00 and hide the 5.00 the rebate is over by.
    expect(line(0, 'cost')?.value).toBe('25.00')
    fillLine(1, 'e85', '1', '1')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('1.00'))
    fireEvent.submit(drawerForm())
    expect(await screen.findByText(REBATE_ERROR)).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it("test 9's fill, collapsed and added back, promotes the fuel left at its pump total", async () => {
    const stored = record(
      { liters: '30.000', price_per_unit: '1.2333', cost: '7.00', rebate: '30.00', fuel_type_used: 'e85' },
      [
        ['e85', '10.000', '1.2000', '12.00'],
        ['gasoline', '20.000', '1.2500', '25.00'],
      ],
    )
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(1))
    await waitFor(() => expect(field('cost')?.value).toBe('0.00'))

    await addFuel()
    expect(line(0, 'fuel_type')?.value).toBe('gasoline')
    expect(line(0, 'cost')?.value).toBe('25.00')
    fillLine(1, 'e85', '1', '1')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('1.00'))
    fireEvent.submit(drawerForm())
    expect(await screen.findByText(REBATE_ERROR)).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })

  // Regression guards, these three: they pass before the fix and pin the edges of its branch.
  it('a net above 0 still promotes as net plus rebate, not the pump total', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '2.5')
    type(field('rebate'), '2')
    // A typed total the pump math doesn't give, so the two rules read different.
    type(field('cost'), '24')

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('26.00')
  })

  it('a typed total of 0 with no rebate promotes as 0', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '2.5')
    type(field('cost'), '0')

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('0.00')
  })

  it('a 0 total with a rebate and no volume keeps net plus rebate', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('price_per_unit'), '2.5')
    type(field('cost'), '0')
    type(field('rebate'), '30')

    await addFuel()
    expect(line(0, 'liters')?.value).toBe('')
    expect(line(0, 'cost')?.value).toBe('30.00')
  })
})

describe('13. canonical origins', () => {
  const SETS: Array<[string, UnitSet]> = [
    ['metric', METRIC_UNITS],
    ['US gallons', IMPERIAL_UNITS],
    ['UK gallons', UK_IMPERIAL_UNITS],
  ]
  const singleFill = (overrides: Record<string, unknown> = {}): FuelRecord =>
    record({ liters: '17.034', price_per_unit: '0.7975', cost: '13.59', ...overrides })
  const twoLines = (): FuelRecord =>
    record({ liters: '27.034', price_per_unit: '0.8726', cost: '23.59', fuel_type_used: 'e85' }, [
      ['gasoline', '17.034', '0.7975', '13.59'],
      ['e85', '10.000', '1.0000', '10.00'],
    ])

  it.each(SETS)('(a) %s: a promoted single fill sends fuel 1 at its stored litres and price', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={singleFill()} />)
    await editLoaded()
    await addFuel()
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[0]).toMatchObject({ liters: 17.034, price_per_unit: 0.7975 })
  })

  it.each(SETS)('(b) %s: removing fuel 2 sends fuel 1 at its stored litres and price', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={twoLines()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('liters')).not.toBeNull())

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 17.034, price_per_unit: 0.7975 })
  })

  it.each(SETS)('(c) %s: a stored line with only its total retyped keeps its litres and price', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={twoLines()} />)
    await editLoaded()
    type(line(0, 'cost'), '14')

    const body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[0]).toEqual({
      fuel_type: 'gasoline',
      ethanol_pct: null,
      liters: 17.034,
      price_per_unit: 0.7975,
      cost: 14,
    })
  })

  it.each([
    ['US gallons', IMPERIAL_UNITS],
    ['UK gallons', UK_IMPERIAL_UNITS],
  ] as const)('(d) %s: a NULL-basis price promoted untouched stays per litre', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={singleFill({ price_basis: null })} />)
    await editLoaded()
    await addFuel()
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[0].price_per_unit).toBe(0.7975)
  })

  // Regression guard: a row stored with a price and no litres still opens raw, so the promote is
  // what reads it per litre. Litres rows open per volume now, and never reach this.
  it.each([
    ['US gallons', IMPERIAL_UNITS, '3.019'],
    ['UK gallons', UK_IMPERIAL_UNITS, '3.626'],
  ] as const)('(d) %s: a NULL-basis price with no litres stored is read per litre on the promote', async (_set, units, shown) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={singleFill({ liters: null, price_basis: null })} />)
    await editLoaded()
    expect(field('price_per_unit')?.value).toBe('0.7975')
    await addFuel()
    expect(line(0, 'price_per_unit')?.value).toBe(shown)
    type(line(0, 'liters'), '5')
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>)[0].price_per_unit).toBe(0.7975)
  })

  it.each([
    ['US gallons', IMPERIAL_UNITS, US_GALLON_L],
    ['UK gallons', UK_IMPERIAL_UNITS, UK_GALLON_L],
  ] as const)('(d) %s: a NULL-basis price retyped per gallon before the promote converts per litre', async (_set, units, factor) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={singleFill({ price_basis: null })} />)
    await editLoaded()
    // The box shows 3.019 a US gallon now (R21 follow-up), so 3.5 is the retype.
    type(field('price_per_unit'), '3.5')
    await addFuel()
    fillLine(1, 'e85', '10', '1')

    const body = await submitAndPut()
    const price = (body.lines as Array<Record<string, number>>)[0].price_per_unit
    expect(price).toBeCloseTo(3.5 / factor, 6)
    expect(price).not.toBe(0.7975)
  })
})

describe('T8 2. pumpedBlendPct', () => {
  it('weights each ethanol figure by its litres, half up to a whole percent', () => {
    // 6 and 4 US gallons as the save sends them.
    expect(pumpedBlendPct([{ liters: 22.712, ethanol: 70 }, { liters: 15.142, ethanol: 10 }])).toBe(46)
    expect(pumpedBlendPct([{ liters: 1, ethanol: 85 }, { liters: 1, ethanol: 10 }])).toBe(48)
    // 47.48 is just under the half, so it rounds down.
    expect(pumpedBlendPct([{ liters: 0.999, ethanol: 85 }, { liters: 1, ethanol: 10 }])).toBe(47)
    expect(pumpedBlendPct([{ liters: 10, ethanol: 0 }, { liters: 5, ethanol: 0 }, { liters: 5, ethanol: 100 }])).toBe(25)
  })

  it('has no answer for one fuel, or a fuel missing its litres or a whole-number ethanol figure', () => {
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }])).toBeUndefined()
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: null, ethanol: 10 }])).toBeUndefined()
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: 0, ethanol: 10 }])).toBeUndefined()
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: 10, ethanol: undefined }])).toBeUndefined()
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: 10, ethanol: 10.5 }])).toBeUndefined()
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: 10, ethanol: Symbol('unreadable') }])).toBeUndefined()
    // A line takes 0 to 100, as its schema caps it.
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: 10, ethanol: 101 }])).toBeUndefined()
    expect(pumpedBlendPct([{ liters: 10, ethanol: 85 }, { liters: 10, ethanol: -1 }])).toBeUndefined()
  })
})

const PUMPED_HINT = 'What went in at the pump. The tank also held older fuel, so its blend can differ.'
const pumpedBlend = (): HTMLElement | null => screen.queryByText(/^Pumped blend: E\d+$/)

describe('T8 2. the pumped blend', () => {
  it('6 gal at E70 and 4 gal at E10 read E46 under the tank box, and an empty box saves as none', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'e85', '6', '3')
    type(line(0, 'ethanol_pct'), '70')
    fillLine(1, 'gasoline', '4', '3')
    type(line(1, 'ethanol_pct'), '10')

    expect(await screen.findByText('Pumped blend: E46')).toBeInTheDocument()
    expect(screen.getByText(PUMPED_HINT)).toBeInTheDocument()
    expect(tankBox()?.value).toBe('')

    const body = wire(await submitAndPost())
    expect('tank_ethanol_pct' in body).toBe(false)
  })

  it('weights by the litres the save sends, not the gallons on screen', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    // By the gallons it's exactly 10.5. The save sends 3.785 L and 11.356 L, which is 10.49997.
    fillLine(0, 'gasoline', '1', '3')
    type(line(0, 'ethanol_pct'), '12')
    fillLine(1, 'gasoline', '3', '3')
    type(line(1, 'ethanol_pct'), '10')
    expect(await screen.findByText('Pumped blend: E10')).toBeInTheDocument()
  })

  it('1 L at E85 and 1 L at E10 is 47.5, so E48', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    fillLine(0, 'e85', '1', '1')
    type(line(0, 'ethanol_pct'), '85')
    fillLine(1, 'gasoline', '1', '1')
    type(line(1, 'ethanol_pct'), '10')
    expect(await screen.findByText('Pumped blend: E48')).toBeInTheDocument()
  })

  it('goes while a line has no ethanol figure, and comes back once it has one', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    fillLine(0, 'e85', '1', '1')
    type(line(0, 'ethanol_pct'), '85')
    fillLine(1, 'gasoline', '1', '1')
    await act(async () => {})
    expect(pumpedBlend()).toBeNull()

    type(line(1, 'ethanol_pct'), '10')
    expect(await screen.findByText('Pumped blend: E48')).toBeInTheDocument()
    type(line(1, 'ethanol_pct'), '')
    await waitFor(() => expect(pumpedBlend()).toBeNull())
    // A fraction isn't a figure the line takes, so it reads as none rather than a blend.
    type(line(1, 'ethanol_pct'), '10.5')
    await act(async () => {})
    expect(pumpedBlend()).toBeNull()
    // Nor is one over 100; the line's own check says so on save.
    type(line(1, 'ethanol_pct'), '150')
    await act(async () => {})
    expect(pumpedBlend()).toBeNull()
  })

  it('goes once one fuel is left', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    fillLine(0, 'e85', '1', '1')
    type(line(0, 'ethanol_pct'), '85')
    fillLine(1, 'gasoline', '1', '1')
    type(line(1, 'ethanol_pct'), '10')
    expect(await screen.findByText('Pumped blend: E48')).toBeInTheDocument()

    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    expect(tankBox()).not.toBeNull()
    expect(pumpedBlend()).toBeNull()
  })

  it('on an edit the box saves what it holds, null when empty and the typed figure otherwise, never the blend', async () => {
    const stored = record({ liters: '37.854', price_per_unit: '1.0000', cost: '37.85', fuel_type_used: 'e85' }, [
      ['e85', '22.712', '1.0000', '22.71', 70],
      ['gasoline', '15.142', '1.0000', '15.14', 10],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    expect(screen.getByText('Pumped blend: E46')).toBeInTheDocument()
    type(field('notes'), 'washed it')

    let body = wire(await submitAndPut())
    expect('tank_ethanol_pct' in body).toBe(true)
    expect(body.tank_ethanol_pct).toBeNull()

    type(tankBox(), '30')
    body = wire(await submitAndPut())
    expect(body.tank_ethanol_pct).toBe(30)
  })
})

describe('T8 3. the pumped blend on a car that is not flex any more', () => {
  const LINES: StoredLine[] = [
    ['e85', '22.712', '1.0000', '22.71', 70],
    ['gasoline', '15.142', '1.0000', '15.14', 10],
  ]
  const fill = (tank: number | null): FuelRecord =>
    record({ liters: '37.854', price_per_unit: '1.0000', cost: '37.85', fuel_type_used: 'e85', tank_ethanol_pct: tank }, LINES)

  beforeEach(() => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
  })

  // Regression guard: passes before Task 8, since the box already hid here. It kills a hint that ignores the box.
  it('with no stored tank figure there is no box and no blend, and the save leaves the figure out', async () => {
    render(<FuelRecordForm {...PROPS} record={fill(null)} />)
    await editLoaded()
    expect(tankBox()).toBeNull()
    expect(pumpedBlend()).toBeNull()
    type(field('notes'), 'washed it')

    const body = await submitAndPut()
    expect(Object.keys(body)).not.toContain('tank_ethanol_pct')
  })

  it('with a stored tank figure the box shows it and the blend follows the box', async () => {
    render(<FuelRecordForm {...PROPS} record={fill(40)} />)
    await editLoaded()
    expect(tankBox()?.value).toBe('40')
    expect(screen.getByText('Pumped blend: E46')).toBeInTheDocument()
  })
})

describe('T8 4. the receipt in lines mode', () => {
  const RECEIPT_OFF = 'A receipt fills one fuel. Remove the extra fuels to use it.'
  const accept = (): HTMLButtonElement | null => screen.queryByRole('button', { name: 'Use draft values' }) as HTMLButtonElement | null

  async function readReceipt(): Promise<void> {
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    fireEvent.change(field('receipt_text') as HTMLElement, { target: { value: 'pump 4 20 L 1.50 30.00' } })
    fireEvent.click(screen.getByRole('button', { name: 'Parse receipt' }))
    await waitFor(() => expect(accept()).not.toBeNull())
  }

  beforeEach(() => {
    receipts.enabled = true
  })

  it("can't be used while the form holds two fuels, and says why; down to one it fills the boxes", async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    await readReceipt()
    expect(accept()).toBeDisabled()
    expect(screen.getByText(RECEIPT_OFF)).toBeInTheDocument()

    fireEvent.click(removeButton(2))
    await waitFor(() => expect(accept()).toBeEnabled())
    expect(screen.queryByText(RECEIPT_OFF)).not.toBeInTheDocument()
    fireEvent.click(accept() as HTMLButtonElement)
    await waitFor(() => expect(field('cost')?.value).toBe('30.00'))
    expect(field('liters')?.value).toBe('20')
    expect(field('price_per_unit')?.value).toBe('1.500')
  })

  // Regression guard: one fuel was the only case before Task 8, and it fills the form as it did.
  it('with one fuel it fills the form as before', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await readReceipt()
    expect(accept()).toBeEnabled()
    expect(screen.queryByText(RECEIPT_OFF)).not.toBeInTheDocument()
    fireEvent.click(accept() as HTMLButtonElement)
    await waitFor(() => expect(field('cost')?.value).toBe('30.00'))
    expect(field('liters')?.value).toBe('20')
    expect(field('price_per_unit')?.value).toBe('1.500')
  })
})

/** A 422 as MyGarage's handler sends it: one problem at `loc`. */
function rejected(loc: Array<string | number>, msg: string): unknown {
  return {
    isAxiosError: true,
    message: 'Request failed with status code 422',
    response: { status: 422, data: { error: true, message: 'Validation error', details: [{ type: 'value_error', loc, msg }] } },
  }
}

/** A 422 from one of the server's HTTPExceptions: the rule's own words as a string detail. */
function refusedWith(detail: string): unknown {
  return {
    isAxiosError: true,
    message: 'Request failed with status code 422',
    response: { status: 422, data: { detail } },
  }
}

/** The form's error banner, once it holds `text`. */
const inBanner = (text: string): Promise<HTMLElement> => screen.findByText(text, { selector: '.bg-danger\\/10 p' })

describe('T8 6. a rejected save in lines mode', () => {
  const BOUNDS = 'The fuels add up to more than one fill-up can hold'
  const banner = (text: string): Promise<HTMLElement> => screen.findByText(text, { selector: '.bg-danger\\/10 p' })

  async function editAndSave(): Promise<void> {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('notes'), 'washed it')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
  }

  // R26: those boxes aren't on screen in lines mode, so their message has nowhere else to go.
  it.each(['liters', 'price_per_unit', 'cost', 'price_basis'])('a 422 on %s, which lines mode hides, says so in the banner', async (name) => {
    mockedApiPut.mockRejectedValueOnce(rejected(['body', name], `Value error, ${BOUNDS}`))
    await editAndSave()
    expect(await banner(BOUNDS)).toBeInTheDocument()
    expect(document.getElementById(`${name}-error`)).toBeNull()
  })

  // Regression guards, these two: neither names a field the form lists, so both reached the banner before Task 8.
  it("the helper's own words in a string detail land in the banner", async () => {
    mockedApiPut.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: { status: 422, data: { detail: "The rebate can't be more than the fuels cost" } },
    })
    await editAndSave()
    expect(await banner("The rebate can't be more than the fuels cost")).toBeInTheDocument()
  })

  it("a line's own error lands in the banner", async () => {
    mockedApiPut.mockRejectedValueOnce(rejected(['body', 'lines', 1, 'cost'], 'Value error, Fuel 2 needs a price or a total'))
    await editAndSave()
    expect(await banner('Fuel 2 needs a price or a total')).toBeInTheDocument()
  })
})

const LINE_BOXES = ['fuel_type', 'ethanol_pct', 'liters', 'price_per_unit', 'cost']

describe('C-H1. a fuel added after a remove starts blank', () => {
  it("removing the middle of three and adding one gives a blank fuel 3, not the removed fuel's figures, and the save waits for it", async () => {
    const stored = record({ liters: '30.000', price_per_unit: '1.0000', cost: '30.00', fuel_type_used: 'e85' }, [
      ['gasoline', '10.000', '1.0000', '10.00', 0],
      ['e85', '10.000', '1.0000', '10.00', 70],
      ['gasoline', '10.000', '1.0000', '10.00', 10],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(line(2, 'liters')).toBeNull())
    await addFuel()
    for (const name of LINE_BOXES) expect(line(2, name)?.value, name).toBe('')

    fireEvent.submit(drawerForm())
    expect(await screen.findByText('Pick the fuel')).toBeInTheDocument()
    expect(document.getElementById('fuel-line-2-liters-error')?.textContent).toBe('Enter how much of this fuel went in')
    expect(mockedApiPut).not.toHaveBeenCalled()
  })

  it('collapsed to one fuel and added again, fuel 1 is the fuel left and fuel 2 is blank', async () => {
    const stored = record({ liters: '30.000', price_per_unit: '1.0000', cost: '30.00', fuel_type_used: 'e85' }, [
      ['gasoline', '10.000', '1.0000', '10.00', 0],
      ['e85', '20.000', '1.0000', '20.00', 70],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    fireEvent.click(removeButton(1))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    await addFuel()
    expect(line(0, 'fuel_type')?.value).toBe('e85')
    expect(line(0, 'liters')?.value).toBe('20')
    expect(line(0, 'cost')?.value).toBe('20.00')
    // The top boxes have no ethanol figure, so fuel 1 has none, whatever fuel 1 held before.
    expect(line(0, 'ethanol_pct')?.value).toBe('')
    for (const name of LINE_BOXES) expect(line(1, name)?.value, name).toBe('')

    fireEvent.submit(drawerForm())
    expect(await screen.findByText('Pick the fuel')).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('C-H1. a fuel left with nothing in it, promoted again', () => {
  it('collapsed with every box of the fuel left cleared and added again, both fuels are blank', async () => {
    const stored = record({ liters: '30.000', price_per_unit: '1.0000', cost: '30.00', fuel_type_used: 'e85' }, [
      ['gasoline', '10.000', '1.0000', '10.00', 0],
      ['e85', '20.000', '1.0000', '20.00', 70],
    ])
    render(<FuelRecordForm {...PROPS} record={stored} />)
    await editLoaded()
    for (const name of LINE_BOXES) type(line(1, name), '')
    fireEvent.click(removeButton(1))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    await addFuel()
    for (const name of LINE_BOXES) expect(line(0, name)?.value, `fuel 1 ${name}`).toBe('')
    for (const name of LINE_BOXES) expect(line(1, name)?.value, `fuel 2 ${name}`).toBe('')
  })
})

describe('C-H2. collapsing to one fuel writes what the fuel left holds', () => {
  it('a cleared price stays cleared in the top box, and the save clears it', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(line(0, 'price_per_unit'), '')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('price_per_unit')).not.toBeNull())
    expect(field('price_per_unit')?.value).toBe('')

    const body = wire(await submitAndPut())
    expect(body).toMatchObject({ lines: [], liters: 40, cost: 58 })
    expect('price_per_unit' in body).toBe(true)
    expect(body.price_per_unit).toBeNull()
  })

  // An edit leaves the fill-up rule to the server, and a collapse with no amount fails it.
  it("every amount cleared stays cleared: the blended fill's 50 / 1.44 / 70 never come back", async () => {
    const needsAmount = "A fill-up needs an amount, unless it's marked as missed"
    mockedApiPut.mockRejectedValueOnce(refusedWith(needsAmount))
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(line(0, 'liters'), '')
    type(line(0, 'cost'), '')
    type(line(0, 'price_per_unit'), '')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('liters')).not.toBeNull())
    for (const id of ['liters', 'price_per_unit', 'cost']) expect(field(id)?.value, id).toBe('')

    const body = wire(await submitAndPut())
    expect(body).toMatchObject({ lines: [], liters: null, price_per_unit: null, cost: null })
    expect(await inBanner(needsAmount)).toBeInTheDocument()
  })

  it('a single fill promoted and collapsed again keeps a cleared price cleared, not the stored 1.50', async () => {
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await addFuel()
    fillLine(1, 'e85', '10', '1')
    type(line(0, 'price_per_unit'), '')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('price_per_unit')).not.toBeNull())
    expect(field('price_per_unit')?.value).toBe('')

    // It was a single fill when it opened, so there are no lines to collapse.
    const body = wire(await submitAndPut())
    expect(body).toMatchObject({ liters: 40, price_per_unit: null, cost: 60 })
    expect('lines' in body).toBe(false)
  })

  // Regression guard: a cleared select already held '' and went up as it. Killed by a blank that goes up as undefined.
  it("a fuel the line left blank stays blank, not the stored fill's e85", async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(line(0, 'fuel_type'), '')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('fuel_type_used')).not.toBeNull())
    expect(field('fuel_type_used')?.value).toBe('')

    const body = wire(await submitAndPut())
    expect(body.fuel_type_used).toBeNull()
  })
})

describe('C-H3. "Not sure" on a car that shows the fuel box', () => {
  it('a gasoline and electric car that is no longer flex sends no lines and a null fuel, not the stored e85', async () => {
    vehicle = mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'electric', is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    await convertTo('Not sure')
    expect(field('fuel_type_used')?.value).toBe('')

    const body = wire(await submitAndPut())
    expect(body.lines).toEqual([])
    expect('fuel_type_used' in body).toBe(true)
    expect(body.fuel_type_used).toBeNull()
  })
})

describe('C-H4. a line with no total goes out at the total the form shows', () => {
  // 4.5 US gal at 3.019 is 13.5855, so 13.59. Left to the server it's 17.034 L at 0.7975 a litre, 13.58.
  it('a stored fill with a price and no total, promoted in US gallons, sends fuel 1 at the 13.59 the summary shows', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} record={record({ liters: '17.034', price_per_unit: '0.7975', cost: null })} />)
    await editLoaded()
    await addFuel()
    expect(line(0, 'liters')?.value).toBe('4.5')
    expect(line(0, 'price_per_unit')?.value).toBe('3.019')
    expect(line(0, 'cost')?.value).toBe('')
    fillLine(1, 'e85', '1', '0')
    await waitFor(() => expect(line(1, 'cost')?.value).toBe('0.00'))
    expect(summary('total')).toBe('$13.59')

    const body = await submitAndPut()
    expect((body.lines as Array<Record<string, unknown>>).map((l) => l.cost)).toEqual([13.59, 0])
  })

  it('a typed line total, cleared, sends the total the summary shows, and a rebate of all of it is let through', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '4.5', '3.019')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('13.59'))
    type(line(0, 'cost'), '20')
    type(line(0, 'cost'), '')
    fillLine(1, 'e85', '1', '0')
    await waitFor(() => expect(summary('total')).toBe('$13.59'))
    type(field('rebate'), '13.59')
    await waitFor(() => expect(summary('total')).toBe('$0.00'))

    // The server takes the line totals as sent: 13.59 less 13.59 is 0, which it keeps.
    const body = await submitAndPost()
    expect((body.lines as Array<Record<string, unknown>>).map((l) => l.cost)).toEqual([13.59, 0])
    expect(body.rebate).toBe(13.59)
  })

  it("a cleared line total isn't typed any more, so the next price edit totals the line again", async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    fillLine(0, 'gasoline', '10', '1')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('10.00'))
    type(line(0, 'cost'), '12')
    type(line(0, 'price_per_unit'), '1.1')
    expect(line(0, 'cost')?.value).toBe('12')

    type(line(0, 'cost'), '')
    type(line(0, 'price_per_unit'), '1.2')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('12.00'))
    type(line(0, 'price_per_unit'), '1.3')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('13.00'))
  })
})

describe('C-H5. the top total and the promote work in exact cents', () => {
  it("the single fuel total for 1 L at 1.005 is the pump's 1.01, not float's 1.00", async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '1')
    type(field('price_per_unit'), '1.005')
    await waitFor(() => expect(field('cost')?.value).toBe('1.01'))
  })

  it('promoting 1 L at 1.005 with the automatic total gives fuel 1 a total of 1.01', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    type(field('liters'), '1')
    type(field('price_per_unit'), '1.005')
    await waitFor(() => expect(field('cost')?.value).not.toBe(''))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('1.01')
    fillLine(1, 'e85', '1', '1')
    const body = await submitAndPost()
    expect((body.lines as Array<Record<string, unknown>>)[0].cost).toBe(1.01)
  })

  // A NULL-basis litre price reads per gallon in the top boxes too (R21 follow-up), so the
  // automatic total and fuel 1 agree.
  it.each([
    ['US gallons', IMPERIAL_UNITS, '15.10'],
    ['UK gallons', UK_IMPERIAL_UNITS, '18.13'],
  ] as const)("%s: an automatic total off a NULL-basis litre price promotes at fuel 1's own pump total", async (_set, units, pumped) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={record({ liters: '17.034', price_per_unit: '0.7975', cost: '13.59', price_basis: null })} />)
    await editLoaded()
    type(field('liters'), '5')
    await waitFor(() => expect(field('cost')?.value).toBe(pumped))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe(pumped)
  })

  it('an edit typed before the vehicle answers totals as automatic too, so it promotes at the pump total', async () => {
    unitState.units = IMPERIAL_UNITS
    const waiting: Array<(value: unknown) => void> = []
    vehicleAnswers(() => new Promise((resolve) => waiting.push(resolve)))
    render(<FuelRecordForm {...PROPS} record={record({ liters: '17.034', price_per_unit: '0.7975', cost: '13.59', price_basis: null })} />)
    await waitFor(() => expect(field('liters')).not.toBeNull())
    type(field('liters'), '5')
    expect(field('cost')?.value).toBe('13.59')
    await act(async () => {
      for (const resolve of waiting) resolve({ data: vehicle })
    })
    await waitFor(() => expect(field('cost')?.value).toBe('15.10'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('15.10')
  })

  // Regression guard: the collapse brings fuel 1's typed total down, which isn't the form's own.
  it('an automatic total promoted, retyped on fuel 1 and collapsed, promotes again at the retyped total', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '1')
    await waitFor(() => expect(field('cost')?.value).toBe('10.00'))
    await addFuel()
    type(line(0, 'cost'), '15')
    fillLine(1, 'e85', '1', '1')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('15.00')
  })

  // Regression guards, these two: neither total is the form's own, so each keeps net plus rebate.
  it("a stored total kept on an edit promotes as itself, not the pump's", async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: '10.000', price_per_unit: '1.0050', cost: '12.00' })} />)
    await editLoaded()
    await addFuel()
    expect(line(0, 'cost')?.value).toBe('12.00')
  })

  it("a receipt's total, a car wash on the same swipe, promotes as itself after an automatic one", async () => {
    receipts.enabled = true
    mockedApiPost.mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith('/parse-receipt') ? { draft: { ...RECEIPT_DRAFT, cost: 32 }, source: 'llm', attachable: false } : {} }),
    )
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '1')
    await waitFor(() => expect(field('cost')?.value).toBe('10.00'))
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    fireEvent.change(field('receipt_text') as HTMLElement, { target: { value: 'pump 4 20 L 1.50 32.00' } })
    fireEvent.click(screen.getByRole('button', { name: 'Parse receipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use draft values' }))
    await waitFor(() => expect(field('cost')?.value).toBe('32.00'))
    await waitFor(() => expect(field('liters')?.value).toBe('20'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('32.00')
  })
})

describe('C-H6. a rebate edit after a collapse or convert nets the gross it brought down', () => {
  const SETS = [
    ['metric', METRIC_UNITS],
    ['US gallons', IMPERIAL_UNITS],
    ['UK gallons', UK_IMPERIAL_UNITS],
  ] as const
  // Fuel 1's typed 15.00 isn't its 10 L at 1.00.
  const typedGross = (): FuelRecord =>
    record({ liters: '30.000', price_per_unit: '1.1667', cost: '35.00', fuel_type_used: 'e85' }, [
      ['gasoline', '10.000', '1.0000', '15.00'],
      ['e85', '20.000', '1.0000', '20.00'],
    ])
  // 300 L at 0.3333 is 99.99, a cent off the 100.00 the two fuels cost.
  const centOff = (): FuelRecord =>
    record({ liters: '300.000', price_per_unit: '0.3333', cost: '100.00', fuel_type_used: 'e85' }, [
      ['gasoline', '100.000', '0.3333', '33.34'],
      ['e85', '200.000', '0.3333', '66.66'],
    ])

  it.each(SETS)('%s: collapsed and then a 2.00 rebate, fuel 1 typed at 15.00 goes out at 13.00', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('13.00'))

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 10, price_per_unit: 1, cost: 13, rebate: 2 })
  })

  // Regression guards, the two "then" orders: the collapse and convert already netted a rebate
  // typed first. Killed by either one writing its gross.
  it.each(SETS)('%s: a 2.00 rebate and then collapsed, the same 13.00', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    type(field('rebate'), '2')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('13.00'))

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 10, price_per_unit: 1, cost: 13, rebate: 2 })
  })

  it.each(SETS)('%s: converted and then a 5.00 rebate, the 100.00 the fuels cost goes out at 95.00', async (_set, units) => {
    unitState.units = units
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={centOff()} />)
    await editLoaded()
    await convertTo('Gasoline')
    expect(field('cost')?.value).toBe('100.00')
    type(field('rebate'), '5')
    await waitFor(() => expect(field('cost')?.value).toBe('95.00'))

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 300, price_per_unit: 0.3333, cost: 95, rebate: 5 })
  })

  it.each(SETS)('%s: a 5.00 rebate and then converted, the same 95.00', async (_set, units) => {
    unitState.units = units
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={centOff()} />)
    await editLoaded()
    type(field('rebate'), '5')
    await convertTo('Gasoline')
    expect(field('cost')?.value).toBe('95.00')

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], liters: 300, price_per_unit: 0.3333, cost: 95, rebate: 5 })
  })

  it('a second rebate edit nets the kept gross again, not the last net', async () => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('13.00'))
    type(field('rebate'), '3')
    await waitFor(() => expect(field('cost')?.value).toBe('12.00'))
  })

  // After any of these the box holds the user's own fill again, so volume times price is the gross.
  // Regression guards, these and the receipt: killed by a kept gross that outlives the edit.
  it.each([
    ['the volume', 'liters', ['12'], '10.00'],
    ['the price', 'price_per_unit', ['1.1'], '9.00'],
    ['the total', 'cost', ['14'], '8.00'],
    // Per tank has no total to work out, so the basis goes there and back.
    ['the basis', 'price_basis', ['per_tank', 'per_volume'], '8.00'],
  ])('after a collapse, a change to %s drops the kept gross, and a 2.00 rebate then nets volume times price', async (_what, id, values, net) => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    for (const value of values) {
      type(field(id), value)
      expect(field(id)?.value).toBe(value)
    }
    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe(net))
  })

  it("after a collapse, a receipt's total drops the kept gross too", async () => {
    receipts.enabled = true
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '1')
    await addFuel()
    type(line(0, 'cost'), '15')
    fillLine(1, 'e85', '1', '1')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    fireEvent.change(field('receipt_text') as HTMLElement, { target: { value: 'pump 4 20 L 1.50 30.00' } })
    fireEvent.click(screen.getByRole('button', { name: 'Parse receipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use draft values' }))
    await waitFor(() => expect(field('liters')?.value).toBe('20'))
    expect(field('cost')?.value).toBe('30.00')

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('28.00'))
  })
})

describe('C-M1. a stored line the form reads as 0 or can not name', () => {
  // 0.001 L is 0.000264 gal, which shows as 0.
  const tinyLine = (): FuelRecord =>
    record({ liters: '10.001', price_per_unit: '1.1999', cost: '12.00', fuel_type_used: 'e85' }, [
      ['gasoline', '0.001', '1.0000', '0.00'],
      ['e85', '10.000', '1.2000', '12.00'],
    ])
  const GALLONS = [
    ['US gallons', IMPERIAL_UNITS],
    ['UK gallons', UK_IMPERIAL_UNITS],
  ] as const

  it.each(GALLONS)('%s, flex car: a notes-only save keeps a stored 0.001 L line and sends no lines', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={tinyLine()} />)
    await editLoaded()
    expect(line(0, 'liters')?.value).toBe('0')
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    expect(body.notes).toBe('washed it')
  })

  it.each(GALLONS)('%s, a car that was flex: the same, with the lines read-only', async (_set, units) => {
    unitState.units = units
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={tinyLine()} />)
    await editLoaded()
    expect(await screen.findByText(LOCKED)).toBeInTheDocument()
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    expect(body.notes).toBe('washed it')
  })

  it("a car that was flex: a read-only line with a fuel the form can't name doesn't block a notes-only save", async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    const stored = grossAndNet()
    const lines = stored.lines.map((line, index) => (index === 1 ? { ...line, fuel_type: 'kerosene' } : line))
    render(<FuelRecordForm {...PROPS} record={{ ...stored, lines }} />)
    await editLoaded()
    expect(await screen.findByText(LOCKED)).toBeInTheDocument()
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    expect(body.notes).toBe('washed it')
  })

  it('a car that was flex: a rebate over the read-only fuels is still refused', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('rebate'), '80')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText("The rebate can't be more than the fuels cost")).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })

  // Regression guard: only an untouched volume reads as stored. Killed by one read as stored whatever it holds.
  it('US gallons, flex car: a stored volume typed over with 0 is still refused', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(line(0, 'liters'), '0')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(document.getElementById('fuel-line-0-liters-error')?.textContent).not.toBe(''))
    expect(document.getElementById('fuel-line-0-liters-error')?.textContent).toBe('The volume has to be more than 0')
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('C-M2. the rebate check rounds the rebate to cents, as the server does', () => {
  const REBATE_ERROR = "The rebate can't be more than the fuels cost"

  it('72.004 against the 72.00 the fuels cost is let through', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('rebate'), '72.004')

    const body = await submitAndPut()
    expect(body.rebate).toBe(72.004)
    expect(screen.queryByText(REBATE_ERROR)).not.toBeInTheDocument()
  })

  // Regression guard: a cent over was refused before too. Killed by a check that rounds the rebate down.
  it('72.005 is a cent over and refused', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    type(field('rebate'), '72.005')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText(REBATE_ERROR)).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('C-H4 (Codex check 3). the automatic line total cleared outright', () => {
  it('US gallons: 4.5 gal at 3.019 with the total cleared sends the 13.59 the summary shows, and a rebate of all of it', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('odometer_km'), '1000')
    await addFuel()
    fillLine(0, 'gasoline', '4.5', '3.019')
    await waitFor(() => expect(line(0, 'cost')?.value).toBe('13.59'))
    type(line(0, 'cost'), '')
    fillLine(1, 'e85', '1', '0')
    await waitFor(() => expect(summary('total')).toBe('$13.59'))
    type(field('rebate'), '13.59')
    await waitFor(() => expect(summary('total')).toBe('$0.00'))

    const body = await submitAndPost()
    expect((body.lines as Array<Record<string, unknown>>).map((l) => l.cost)).toEqual([13.59, 0])
    expect(body.rebate).toBe(13.59)
  })
})

describe("F-2. the convert chooser offers the fill's own fuels, not the car's", () => {
  const choices = async (): Promise<Array<string | null>> => {
    fireEvent.click(convertButton() as HTMLElement)
    const ask = await screen.findByRole('group', { name: 'Which fuel was it?' })
    return within(ask).getAllByRole('button').map((button) => button.textContent)
  }
  const twoE85 = (): FuelRecord =>
    record({ liters: '30.000', price_per_unit: '1.0000', cost: '30.00', fuel_type_used: 'e85' }, [
      ['e85', '10.000', '1.0000', '10.00', 85],
      ['e85', '20.000', '1.0000', '20.00', 70],
    ])

  it('two E85 lines on a car that is gasoline only now offer E85 and Not sure, and E85 goes out as e85', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={twoE85()} />)
    await editLoaded()
    expect(await choices()).toEqual(['E85 / Flex fuel', 'Not sure'])
    fireEvent.click(screen.getByRole('button', { name: 'E85 / Flex fuel' }))
    await waitFor(() => expect(field('liters')).not.toBeNull())

    const body = await submitAndPut()
    expect(body).toMatchObject({ lines: [], fuel_type_used: 'e85', cost: 30 })
  })

  it('E85 then gasoline offers both, in the order they were pumped', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    const stored = grossAndNet()
    render(<FuelRecordForm {...PROPS} record={{ ...stored, lines: [...stored.lines].reverse() }} />)
    await editLoaded()
    expect(await choices()).toEqual(['E85 / Flex fuel', 'Gasoline', 'Not sure'])
  })

  it("a fuel the form can't name isn't offered", async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    const stored = grossAndNet()
    const lines = stored.lines.map((line, index) => (index === 0 ? { ...line, fuel_type: 'kerosene' } : line))
    render(<FuelRecordForm {...PROPS} record={{ ...stored, lines }} />)
    await editLoaded()
    expect(await choices()).toEqual(['E85 / Flex fuel', 'Not sure'])
  })

  it('two E85 lines on a car that plugs in now never offer electric', async () => {
    vehicle = mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'electric', is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={twoE85()} />)
    await editLoaded()
    expect(await choices()).toEqual(['E85 / Flex fuel', 'Not sure'])
  })
})

describe('C-H6 follow-up. a promote after a collapse takes the gross the collapse kept', () => {
  // Fuel 1's typed 15.00 isn't its 10 L at 1.00, and a 30.00 rebate clamps the net to 0.
  const typedGross = (): FuelRecord =>
    record({ liters: '30.000', price_per_unit: '1.1667', cost: '35.00', fuel_type_used: 'e85' }, [
      ['gasoline', '10.000', '1.0000', '15.00'],
      ['e85', '20.000', '1.0000', '20.00'],
    ])

  it('a 30.00 rebate, then collapsed and added again, brings fuel 1 back at its 15.00, not the pump total', async () => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    type(field('rebate'), '30')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('0.00'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('15.00')
  })

  it('collapsed, then a 30.00 rebate, then added again, the same 15.00', async () => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    type(field('rebate'), '30')
    await waitFor(() => expect(field('cost')?.value).toBe('0.00'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('15.00')
  })

  // Regression guard: once the price changes the kept gross is gone, and the clamp rule is back.
  it('collapsed, the price retyped, then a 30.00 rebate, fuel 1 comes back at the pump total', async () => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    type(field('price_per_unit'), '1.2')
    await waitFor(() => expect(field('cost')?.value).toBe('12.00'))
    type(field('rebate'), '30')
    await waitFor(() => expect(field('cost')?.value).toBe('0.00'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('12.00')
  })
})

describe('R21 follow-up. a NULL-basis litre price reads per volume in the top boxes too', () => {
  // Storage is metric, so a price with no basis on a litre fill is per litre: 3.019 a US gallon, 3.626 a UK one.
  const nullBasis = (): FuelRecord => record({ liters: '17.034', price_per_unit: '0.7975', cost: '13.59', price_basis: null })
  const GALLONS = [
    ['US gallons', IMPERIAL_UNITS, US_GALLON_L, '3.019', 15.1, 18.927],
    ['UK gallons', UK_IMPERIAL_UNITS, UK_GALLON_L, '3.626', 18.13, 22.73],
  ] as const

  it.each(GALLONS)('%s: the volume edited, the total follows the per-gallon price and the save keeps the per-litre one', async (_set, units, _factor, shown, total, litres) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={nullBasis()} />)
    await editLoaded()
    type(field('liters'), '5')
    await waitFor(() => expect(field('cost')?.value).not.toBe('13.59'))
    const shownTotal = field('cost')?.value

    const body = await submitAndPut()
    expect(body).toMatchObject({ liters: litres, price_per_unit: 0.7975, price_basis: 'per_volume', cost: total })
    expect([field('price_per_unit')?.value, shownTotal]).toEqual([shown, total.toFixed(2)])
  })

  it.each(GALLONS)('%s: a notes-only save keeps the stored per-litre price and names its basis', async (_set, units) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={nullBasis()} />)
    await editLoaded()
    type(field('notes'), 'washed it')

    const body = await submitAndPut()
    expect(body).toMatchObject({ liters: 17.034, price_per_unit: 0.7975, price_basis: 'per_volume', cost: 13.59 })
  })

  it.each(GALLONS)('%s: a price retyped per gallon goes out per litre, never a gallon figure under no basis', async (_set, units, factor) => {
    unitState.units = units
    render(<FuelRecordForm {...PROPS} record={nullBasis()} />)
    await editLoaded()
    type(field('price_per_unit'), '3.5')

    const body = await submitAndPut()
    expect(body.price_basis).toBe('per_volume')
    expect(body.price_per_unit as number).toBeCloseTo(3.5 / factor, 6)
  })
})

describe('Round 3. a kept gross holds only while the top boxes read as it left them', () => {
  // Fuel 1's typed 15.00 isn't its 10 L at 1.00, so only the kept gross knows it.
  const typedGross = (overrides: Record<string, unknown> = {}): FuelRecord =>
    record({ liters: '30.000', price_per_unit: '1.1667', cost: '35.00', fuel_type_used: 'e85', ...overrides }, [
      ['gasoline', '10.000', '1.0000', '15.00'],
      ['e85', '20.000', '1.0000', '20.00'],
    ])

  /** Create mode: fuel 1 typed at 15 on 10 L at 1, then collapsed back to one fuel. */
  const createdAndCollapsed = async (): Promise<void> => {
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '1')
    await addFuel()
    type(line(0, 'cost'), '15')
    fillLine(1, 'e85', '1', '1')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
  }

  /** A receipt read and used, its litres landed. */
  const useReceipt = async (draft: Record<string, unknown>): Promise<void> => {
    mockedApiPost.mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith('/parse-receipt') ? { draft, source: 'llm', attachable: false } : {} }),
    )
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    fireEvent.change(field('receipt_text') as HTMLElement, { target: { value: 'pump 4' } })
    fireEvent.click(screen.getByRole('button', { name: 'Parse receipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use draft values' }))
    await waitFor(() => expect(field('liters')?.value).toBe(String(draft.liters)))
  }
  /** A receipt with no total, for 20 L at 1.50, read and used. */
  const useReceiptWithNoTotal = (): Promise<void> => useReceipt({ ...RECEIPT_DRAFT, cost: null })

  it('R2-H1: a station price taken after a collapse, then a 2.00 rebate, nets the new pump total', async () => {
    station.prices = true
    render(<FuelRecordForm {...PROPS} record={typedGross({ station_address_book_id: 5, station_name: 'Station' })} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    fireEvent.click(await screen.findByRole('button', { name: 'Use this price' }))
    await waitFor(() => expect(field('price_per_unit')?.value).toBe('1.800'))

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('16.00'))
  })

  it("NB2: a receipt with no total after a collapse, then a 2.00 rebate, nets the receipt's pump total", async () => {
    receipts.enabled = true
    await createdAndCollapsed()
    await useReceiptWithNoTotal()

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('28.00'))
  })

  // Regression guard: with no total on the receipt, the top total still reads 15.00, and a promote
  // takes what the top total says, as for any total the form didn't work out.
  it('NB2: a receipt with no total after a collapse, then a promote straight away, takes the 15.00 the top total still shows', async () => {
    receipts.enabled = true
    await createdAndCollapsed()
    await useReceiptWithNoTotal()
    expect(field('cost')?.value).toBe('15.00')

    await addFuel()
    expect(line(0, 'liters')?.value).toBe('20')
    expect(line(0, 'cost')?.value).toBe('15.00')
  })

  it("NB2: a receipt with no total after a collapse, a 2.00 rebate, then a promote, brings fuel 1 back at the receipt's pump total", async () => {
    receipts.enabled = true
    await createdAndCollapsed()
    await useReceiptWithNoTotal()
    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('28.00'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('30.00')
  })

  it("NB2: a rebate over fuel 1, a collapse, a receipt with no total, then a promote, brings fuel 1 back at the receipt's pump total", async () => {
    receipts.enabled = true
    render(<FuelRecordForm {...PROPS} />)
    await created()
    type(field('liters'), '10')
    type(field('price_per_unit'), '1')
    await addFuel()
    type(line(0, 'cost'), '15')
    fillLine(1, 'e85', '1', '1')
    type(field('rebate'), '20')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('0.00'))
    await useReceiptWithNoTotal()

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('30.00')
  })

  // One box at a time, by a receipt, so each of the four counts on its own.
  it('a receipt that moves only the volume drops the kept gross, so a 2.00 rebate nets 20 L at 1.00', async () => {
    receipts.enabled = true
    await createdAndCollapsed()
    await useReceipt({ ...RECEIPT_DRAFT, liters: 20, price_per_unit: 1, cost: null })
    expect([field('price_per_unit')?.value, field('cost')?.value]).toEqual(['1.000', '15.00'])

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('18.00'))
  })

  it('a receipt that moves only the total drops the kept gross, so a 2.00 rebate nets 10 L at 1.00', async () => {
    receipts.enabled = true
    await createdAndCollapsed()
    await useReceipt({ ...RECEIPT_DRAFT, liters: 10, price_per_unit: 1, cost: 12 })
    expect([field('price_per_unit')?.value, field('cost')?.value]).toEqual(['1.000', '12.00'])

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('8.00'))
  })

  // Regression guard: the convert keeps its boxes after it writes the net, so a rebate typed in lines
  // mode and another after still net the fuels' 100.00, not 300 L at 0.3333's 99.99.
  it('a 5.00 rebate, converted, then a 6.00 rebate nets the 100.00 the fuels cost', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={record({ liters: '300.000', price_per_unit: '0.3333', cost: '100.00', fuel_type_used: 'e85' }, [
      ['gasoline', '100.000', '0.3333', '33.34'],
      ['e85', '200.000', '0.3333', '66.66'],
    ])} />)
    await editLoaded()
    type(field('rebate'), '5')
    await convertTo('Gasoline')
    expect(field('cost')?.value).toBe('95.00')
    type(field('rebate'), '6')
    await waitFor(() => expect(field('cost')?.value).toBe('94.00'))
  })

  // Regression guard: dropped means dropped, so a volume typed away and back doesn't bring it back.
  it('a volume typed away and back again still loses the kept gross', async () => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))
    type(field('liters'), '11')
    type(field('liters'), '10')
    type(field('cost'), '15')

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('8.00'))
  })

  // Regression guard: rebate edits alone keep netting the kept gross, each one, and a promote still takes it.
  it('rebate edits alone net the kept gross every time, and a promote after them still takes it', async () => {
    render(<FuelRecordForm {...PROPS} record={typedGross()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('15.00'))

    type(field('rebate'), '2')
    await waitFor(() => expect(field('cost')?.value).toBe('13.00'))
    type(field('rebate'), '5')
    await waitFor(() => expect(field('cost')?.value).toBe('10.00'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('15.00')
  })
})

describe('Round 3. NB1, the automatic total on a promote', () => {
  // Regression guard for the C-H5 auto branch: a NULL-basis row with no litres still opens raw, so
  // 5 gal totals 3.99 at the top, and only the auto rule rebuilds fuel 1 from the pump.
  it('US gallons: a NULL-basis price with no litres, 5 gal typed, totals 3.99 at the top and promotes fuel 1 at 15.10', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} record={record({ liters: null, price_per_unit: '0.7975', cost: '13.59', price_basis: null })} />)
    await editLoaded()
    type(field('liters'), '5')
    await waitFor(() => expect(field('cost')?.value).toBe('3.99'))

    await addFuel()
    expect(line(0, 'price_per_unit')?.value).toBe('3.019')
    expect(line(0, 'cost')?.value).toBe('15.10')
  })

  // Regression guard for the early-edit playback, which marks its total automatic too. Same row, the
  // 5 gal typed before the vehicle answers.
  it('US gallons: the same 5 gal typed before the vehicle answers promotes fuel 1 at 15.10 too', async () => {
    unitState.units = IMPERIAL_UNITS
    const waiting: Array<(value: unknown) => void> = []
    vehicleAnswers(() => new Promise((resolve) => waiting.push(resolve)))
    render(<FuelRecordForm {...PROPS} record={record({ liters: null, price_per_unit: '0.7975', cost: '13.59', price_basis: null })} />)
    await waitFor(() => expect(field('liters')).not.toBeNull())
    type(field('liters'), '5')
    expect(field('cost')?.value).toBe('13.59')
    await act(async () => {
      for (const resolve of waiting) resolve({ data: vehicle })
    })
    await waitFor(() => expect(field('cost')?.value).toBe('3.99'))

    await addFuel()
    expect(line(0, 'cost')?.value).toBe('15.10')
  })
})

describe('Round 3. R2-M1, a stored line the volume cap reads as stored', () => {
  // 9999.998 L shows as 10000.00 in litres, over the 9999.999 cap as typed, though the server took it.
  const nearCap = (): FuelRecord =>
    record({ liters: '9999.999', price_per_unit: '1.0000', cost: '10000.00', fuel_type_used: 'e85' }, [
      ['gasoline', '9999.998', '1.0000', '10000.00'],
      ['e85', '0.001', '1.0000', '0.00'],
    ])

  it('metric, flex car: a notes-only save keeps a stored 9999.998 L line', async () => {
    render(<FuelRecordForm {...PROPS} record={nearCap()} />)
    await editLoaded()
    expect(line(0, 'liters')?.value).toBe('10000')
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    expect(body.notes).toBe('washed it')
  })

  it('metric, a car that was flex: the same, with the lines read-only', async () => {
    vehicle = mockVehicle({ fuel_type_secondary: null, is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={nearCap()} />)
    await editLoaded()
    expect(await screen.findByText(LOCKED)).toBeInTheDocument()
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect('lines' in body).toBe(false)
    expect(body.notes).toBe('washed it')
  })

  // Regression guard: a typed volume goes out as typed, and fuels that add up to the cap save.
  it('metric, flex car: 9999.998 typed over a stored 9999.997 line, with its 0.001 L kept, saves at the 9999.999 L cap', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: '9999.998', price_per_unit: '1.0000', cost: '10000.00', fuel_type_used: 'e85' }, [
      ['gasoline', '9999.997', '1.0000', '10000.00'],
      ['e85', '0.001', '1.0000', '0.00'],
    ])} />)
    await editLoaded()
    expect(line(0, 'liters')?.value).toBe('10000')
    type(line(0, 'liters'), '9999.998')

    expect(wire(await submitAndPut())).toEqual({
      vin: VIN,
      date: '2026-03-01',
      filled_at: '2026-03-01T10:00:00',
      odometer_km: 80467,
      engine_hours: null,
      lines: [
        { fuel_type: 'gasoline', ethanol_pct: null, liters: 9999.998, price_per_unit: 1, cost: 10000 },
        { fuel_type: 'e85', ethanol_pct: null, liters: 0.001, price_per_unit: 1, cost: 0 },
      ],
      rebate: null,
      kwh: null,
      propane_liters: null,
      soc_start_pct: null,
      soc_end_pct: null,
      battery_soh_pct: null,
      charge_level: null,
      charge_location: null,
      is_full_tank: true,
      missed_fillup: false,
      is_hauling: false,
      tank_ethanol_pct: null,
      station_address_book_id: null,
      station_name_freetext: null,
      one_time_visit: false,
      driver_name_freetext: null,
      payment_method: null,
      trip_type: null,
      outside_temp_c: null,
      obc_l_per_100km: null,
      obc_avg_speed_kmh: null,
      obc_trip_duration_s: null,
      notes: '',
    })
  })

  // Regression guard: the form doesn't add the fuels up, so the server's 422 is what says so.
  // derive_parent caps the sum at 9999.999 L and the API sends its words as a string detail.
  it('metric, flex car: 9999.999 typed over the stored line with its 0.001 L kept goes past the cap, and the banner says so', async () => {
    const bounds = 'The fuels add up to more than one fill-up can hold'
    mockedApiPut.mockRejectedValueOnce(refusedWith(bounds))
    render(<FuelRecordForm {...PROPS} record={nearCap()} />)
    await editLoaded()
    type(line(0, 'liters'), '9999.999')

    const body = wire(await submitAndPut())
    expect(body.lines).toEqual([
      { fuel_type: 'gasoline', ethanol_pct: null, liters: 9999.999, price_per_unit: 1, cost: 10000 },
      { fuel_type: 'e85', ethanol_pct: null, liters: 0.001, price_per_unit: 1, cost: 0 },
    ])
    expect(await inBanner(bounds)).toBeInTheDocument()
    expect(document.getElementById('fuel-line-0-liters-error')?.textContent ?? '').toBe('')
  })

  // Regression guard: only an untouched line reads as stored, so a typed volume is capped as typed.
  it('metric, flex car: 10000.01 typed over the stored line is still refused', async () => {
    render(<FuelRecordForm {...PROPS} record={nearCap()} />)
    await editLoaded()
    type(line(0, 'liters'), '10000.01')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(document.getElementById('fuel-line-0-liters-error')?.textContent).not.toBe(''))
    expect(document.getElementById('fuel-line-0-liters-error')?.textContent).toBe('Volume too large')
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('Round 3 (a). the top volume box reads a stored volume as stored', () => {
  // A stored 9999.998 L shows as 10000 in litres, over the 9999.999 cap as typed.
  it('metric: a notes-only save keeps a stored 9999.998 L single fill', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: '9999.998', price_per_unit: '1.0000', cost: '9999.99' })} />)
    await editLoaded()
    expect(field('liters')?.value).toBe('10000')
    type(field('notes'), 'washed it')

    const body = wire(await submitAndPut())
    expect(body).toMatchObject({ liters: 9999.998, notes: 'washed it' })
  })

  it('metric: a near-cap line collapsed back to one fuel saves at its stored 9999.998 L', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: '9999.999', price_per_unit: '1.0000', cost: '10000.00', fuel_type_used: 'e85' }, [
      ['gasoline', '9999.998', '1.0000', '10000.00'],
      ['e85', '0.001', '1.0000', '0.00'],
    ])} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('liters')?.value).toBe('10000'))

    const body = wire(await submitAndPut())
    expect(body).toMatchObject({ lines: [], liters: 9999.998, cost: 10000 })
  })

  // Regression guard: the cap itself is fine on the top box, as it was.
  it('metric: 9999.999 typed over a stored single fill saves', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: '9999.998', price_per_unit: '1.0000', cost: '9999.99' })} />)
    await editLoaded()
    type(field('liters'), '9999.999')

    const body = wire(await submitAndPut())
    expect(body.liters).toBe(9999.999)
  })

  // Regression guard: only an untouched box reads as stored, so a typed volume is capped as typed.
  it('metric: 10000.01 typed over a stored single fill is still refused', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: '9999.998', price_per_unit: '1.0000', cost: '9999.99' })} />)
    await editLoaded()
    type(field('liters'), '10000.01')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(document.getElementById('liters-error')?.textContent ?? '').not.toBe(''))
    expect(document.getElementById('liters-error')?.textContent).toBe('Volume too large')
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('Local test 1. the summary keeps up with a line typed a key at a time', () => {
  // Jamey's fill: 5 gal of E85 at 2.799 and 2 gal of gasoline at 3.099. The summary drew from the
  // copy each key carried, which still had the total from the key before, so it read $20.18.
  it('US gallons: a price typed a key at a time adds up to $20.20 at $2.886', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    type(line(0, 'fuel_type'), 'e85')
    typeKeys(line(0, 'liters'), '5')
    typeKeys(line(0, 'price_per_unit'), '2.799')
    type(line(1, 'fuel_type'), 'gasoline')
    typeKeys(line(1, 'liters'), '2')
    typeKeys(line(1, 'price_per_unit'), '3.099')

    await waitFor(() => expect(line(1, 'cost')?.value).toBe('6.20'))
    expect(line(0, 'cost')?.value).toBe('14.00')
    expect(summary('total')).toBe('$20.20')
    expect(summary('price')).toBe('$2.886')
  })

  // 15 x 2.799 is 41.99 and 12 x 3.099 is 37.19, over 102.206 L.
  it('US gallons: a volume typed a key at a time after its price adds up to $79.18 at $2.933', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    type(line(0, 'fuel_type'), 'e85')
    typeKeys(line(0, 'price_per_unit'), '2.799')
    typeKeys(line(0, 'liters'), '15')
    type(line(1, 'fuel_type'), 'gasoline')
    typeKeys(line(1, 'price_per_unit'), '3.099')
    typeKeys(line(1, 'liters'), '12')

    await waitFor(() => expect(line(1, 'cost')?.value).toBe('37.19'))
    expect(line(0, 'cost')?.value).toBe('41.99')
    expect(summary('total')).toBe('$79.18')
    expect(summary('price')).toBe('$2.933')
  })

  // The rebate comes off the total, and the price stays the pump's, gross over the litres.
  it('US gallons: with a 0.50 rebate the same fill reads $19.70 at $2.886', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    typeKeys(field('rebate'), '0.50')
    type(line(0, 'fuel_type'), 'e85')
    typeKeys(line(0, 'liters'), '5')
    typeKeys(line(0, 'price_per_unit'), '2.799')
    type(line(1, 'fuel_type'), 'gasoline')
    typeKeys(line(1, 'liters'), '2')
    typeKeys(line(1, 'price_per_unit'), '3.099')

    await waitFor(() => expect(line(1, 'cost')?.value).toBe('6.20'))
    expect(line(0, 'cost')?.value).toBe('14.00')
    expect(summary('total')).toBe('$19.70')
    expect(summary('price')).toBe('$2.886')
  })
})

describe('Local test 1 follow-up. the summary keeps up after a remove, a collapse or a re-add', () => {
  // Fuel 3 starts empty, so after fuel 2 goes it's the one typed in as fuel 2.
  it('US gallons: three fuels, the middle one removed, then the new fuel 2 typed a key at a time: $20.20 at $2.886', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    type(line(0, 'fuel_type'), 'e85')
    typeKeys(line(0, 'liters'), '5')
    typeKeys(line(0, 'price_per_unit'), '2.799')
    type(line(1, 'fuel_type'), 'gasoline')
    typeKeys(line(1, 'liters'), '3')
    typeKeys(line(1, 'price_per_unit'), '3.199')
    await addFuel()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(line(2, 'liters')).toBeNull())
    expect(line(1, 'liters')?.value).toBe('')

    type(line(1, 'fuel_type'), 'gasoline')
    typeKeys(line(1, 'liters'), '2')
    typeKeys(line(1, 'price_per_unit'), '3.099')

    await waitFor(() => expect(line(1, 'cost')?.value).toBe('6.20'))
    expect(line(0, 'cost')?.value).toBe('14.00')
    expect(summary('total')).toBe('$20.20')
    expect(summary('price')).toBe('$2.886')
  })

  // The collapse puts the editor away and the re-add mounts it again.
  it('US gallons: collapsed to one fuel, added again, then fuel 2 typed a key at a time: $20.20 at $2.886', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await created()
    await addFuel()
    type(line(0, 'fuel_type'), 'e85')
    typeKeys(line(0, 'liters'), '5')
    typeKeys(line(0, 'price_per_unit'), '2.799')
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('14.00'))
    await addFuel()
    expect(line(0, 'cost')?.value).toBe('14.00')

    type(line(1, 'fuel_type'), 'gasoline')
    typeKeys(line(1, 'liters'), '2')
    typeKeys(line(1, 'price_per_unit'), '3.099')

    await waitFor(() => expect(line(1, 'cost')?.value).toBe('6.20'))
    expect(line(0, 'cost')?.value).toBe('14.00')
    expect(summary('total')).toBe('$20.20')
    expect(summary('price')).toBe('$2.886')
  })

  // An edit's editor mounts with the form, so it only ran behind once a collapse and re-add
  // mounted it again. Fuel 1 keeps its 60.00 gross; 12 x 1.239 is 14.87, over 52 L.
  it('metric edit: a lined record collapsed, added again, then fuel 2 typed a key at a time: $72.87 at $1.4398', async () => {
    render(<FuelRecordForm {...PROPS} record={grossAndNet()} />)
    await editLoaded()
    fireEvent.click(removeButton(2))
    await waitFor(() => expect(field('cost')?.value).toBe('58.00'))
    await addFuel()
    expect(line(0, 'cost')?.value).toBe('60.00')

    type(line(1, 'fuel_type'), 'e85')
    typeKeys(line(1, 'liters'), '12')
    typeKeys(line(1, 'price_per_unit'), '1.239')

    await waitFor(() => expect(line(1, 'cost')?.value).toBe('14.87'))
    expect(line(0, 'cost')?.value).toBe('60.00')
    expect(summary('total')).toBe('$72.87')
    expect(summary('price')).toBe('$1.4398')
  })
})
