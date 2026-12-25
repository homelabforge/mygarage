/**
 * Tank ethanol % on the fuel form (ethanol blend, Task 7): the flex gate, the
 * payload, and the LiveLink suggestion the form asks for on its own.
 *
 * Reads the shipped English, so the message, the gap and the validation copy
 * are what a reader sees, not keys.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, fireEvent } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { IMPERIAL_UNITS } from '../../__tests__/factories'
import type { UnitSet } from '../../types/units'
import type { Vehicle } from '../../types/vehicle'
import type { FuelRecord, TankEthanolReading } from '../../types/fuel'
import { formatDateTime, formatTime } from '../../utils/parseAPITimestamp'
import { setHouseholdTimeZone } from '../../constants/i18n'
import FuelRecordForm from '../FuelRecordForm'
import { fillReadingAndAmount } from '../../__tests__/fuelForm'
import { validationError } from '../../__tests__/serverErrors'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

const VIN = 'TEST12345678901234'
const SUGGESTION_URL = `/vehicles/${VIN}/fuel/tank-ethanol-suggestion`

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
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const { binarySystemFor } = await import('@/types/units')
  const preference = () => {
    const units = unitState.units ?? METRIC_UNITS
    return { system: binarySystemFor(units.volume), showBoth: false, units, gallonStandard: units.secondary_gallon }
  }
  return { useUnitPreference: preference, useAccountUnitPreference: preference }
})

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))

type Answer = { data: unknown }
type Ask = (params: Record<string, unknown>) => Promise<Answer>

let vehicle: Vehicle
let ask: Ask
// The last answer handed out, so a case can wait for it to land.
let lastAnswer: Promise<Answer> | null = null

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
    ...overrides,
  } as unknown as Vehicle
}

function reading(overrides: Partial<TankEthanolReading> = {}): TankEthanolReading {
  return {
    ethanol_pct: 42,
    first_read_at: '2026-03-01T16:13:00',
    minutes_after_fill: 13,
    reading_count: 5,
    param_key: '52-EthanolFuel',
    same_day_as_fill: true,
    ...overrides,
  }
}

const answers = (data: unknown): Ask => () => Promise.resolve({ data })

function record(overrides: Record<string, unknown> = {}): FuelRecord {
  return {
    id: 5,
    vin: VIN,
    date: '2026-03-01',
    filled_at: '2026-03-01T10:00:00',
    odometer_km: '80467',
    liters: '40',
    is_full_tank: true,
    missed_fillup: false,
    is_hauling: false,
    tank_ethanol_pct: null,
    ...overrides,
  } as unknown as FuelRecord
}

const PROPS = { vin: VIN, onClose: vi.fn(), onSuccess: vi.fn() }

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  unitState.units = null
  vehicle = mockVehicle({ is_flex_fuel: true })
  ask = answers({ suggestion: null })
  lastAnswer = null
  mockedApiPost.mockResolvedValue({ data: {} })
  mockedApiPut.mockResolvedValue({ data: {} })
  mockedApiGet.mockImplementation((url: string, config?: { params?: Record<string, unknown> }) => {
    if (url === SUGGESTION_URL) {
      lastAnswer = ask(config?.params ?? {})
      return lastAnswer
    }
    // The create-mode last fill-up list.
    if (url.includes('/fuel')) return Promise.resolve({ data: { records: [] } })
    return Promise.resolve({ data: vehicle })
  })
})

const box = (): HTMLInputElement | null => document.getElementById('tank_ethanol_pct') as HTMLInputElement | null
const field = (id: string): HTMLInputElement => document.getElementById(id) as HTMLInputElement
const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement
const submitButton = (): HTMLButtonElement =>
  document.querySelector('button[form="fuel-record-form"]') as HTMLButtonElement
const message = (): HTMLElement | null => screen.queryByText(/^LiveLink read about/)
const useButton = (): HTMLElement | null => screen.queryByRole('button', { name: 'Use' })
const boxError = (): HTMLElement | null => document.getElementById('tank_ethanol_pct-error')
const banner = (): HTMLElement | null => screen.queryByText(/^Failed to save the fuel record\./)

type SuggestionCall = { params: Record<string, unknown>; signal?: AbortSignal }
const suggestionCalls = (): SuggestionCall[] =>
  mockedApiGet.mock.calls
    .filter(([url]) => url === SUGGESTION_URL)
    .map(([, config]) => config as SuggestionCall)
const lastParams = (): Record<string, unknown> => suggestionCalls().at(-1)?.params ?? {}

const putBody = (): Record<string, unknown> => mockedApiPut.mock.calls.at(-1)?.[1] as Record<string, unknown>
const postBody = (): Record<string, unknown> => mockedApiPost.mock.calls.at(-1)?.[1] as Record<string, unknown>

/** An edit's Update waits for the vehicle, so this is "the vehicle has loaded". */
async function editLoaded(): Promise<void> {
  await waitFor(() => expect(submitButton()).toBeEnabled())
}

/** Lets the last suggestion answer land, whatever it was. */
async function answerLanded(): Promise<void> {
  await waitFor(() => expect(lastAnswer).not.toBeNull())
  await act(async () => {
    await lastAnswer?.catch(() => undefined)
  })
}

/** A promise the case settles by hand. */
function deferred(): { promise: Promise<Answer>; resolve: (data: unknown) => void } {
  let resolve: (data: unknown) => void = () => {}
  const promise = new Promise<Answer>((settle) => {
    resolve = (data) => settle({ data })
  })
  return { promise, resolve }
}

describe('the box and its flex gate', () => {
  // Regression guard (PF-7: this first case only): a non-flex car and a record
  // with no figure look and save exactly as before.
  it('a non-flex vehicle with no stored figure shows no box, asks nothing and saves no key', async () => {
    vehicle = mockVehicle({ is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()

    expect(box()).not.toBeInTheDocument()
    expect(suggestionCalls()).toHaveLength(0)
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(Object.keys(putBody())).not.toContain('tank_ethanol_pct')
  })

  it('the same non-flex vehicle shows a stored 0 and keeps it on save', async () => {
    vehicle = mockVehicle({ is_flex_fuel: false })
    render(<FuelRecordForm {...PROPS} record={record({ tank_ethanol_pct: 0 })} />)
    await editLoaded()

    expect(box()?.value).toBe('0')
    await answerLanded()
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody().tank_ethanol_pct).toBe(0)
  })

  it('a flex vehicle shows the box on a new fill-up, a missed one included', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())
    expect(screen.getByLabelText('Tank ethanol %')).toBe(box())
    expect(screen.getByText("The tank's blend after this fill-up, not the pump label")).toBeInTheDocument()

    fireEvent.click(field('missed_fillup'))
    await waitFor(() => expect(field('missed_fillup').checked).toBe(true))
    expect(box()).toBeInTheDocument()
    await answerLanded()
  })

  it('a flex vehicle shows the box on a stored missed fill-up', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ missed_fillup: true })} />)
    await editLoaded()
    expect(box()).toBeInTheDocument()
    await answerLanded()
  })

  it('a vehicle answer without is_flex_fuel reads as not flex', async () => {
    // Control: the same new fill-up on a flex answer shows the box.
    const flex = render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())
    await answerLanded()
    flex.unmount()
    mockedApiGet.mockClear()

    vehicle = mockVehicle()
    render(<FuelRecordForm {...PROPS} />)
    // The octane box shows once the vehicle has loaded, so the gate has had its say by then.
    await waitFor(() => expect(field('octane')).toBeInTheDocument())
    expect(box()).not.toBeInTheDocument()
    expect(suggestionCalls()).toHaveLength(0)
  })
})

describe('the suggestion reads on the household clock', () => {
  // Kiritimati is UTC+14, so its day starts while any zone from UTC west (CI's, a
  // dev box's Central) is still on the day before.
  const HOUSEHOLD = 'Pacific/Kiritimati'
  const browserDay = (stamp: string): string => new Date(`${stamp}Z`).toLocaleDateString('en-CA')

  beforeEach(() => setHouseholdTimeZone(HOUSEHOLD))
  afterEach(() => setHouseholdTimeZone(null))

  it("a reading on the fill's household day shows the household's clock, though the browser is still on the day before", async () => {
    // 00:30 on 1 March in the household; the browser has it on 28 February.
    const stamp = '2026-02-28T10:30:00'
    expect(browserDay(stamp)).toBe('2026-02-28')
    expect(formatTime(stamp, '24h')).not.toBe('00:30')
    ask = answers({ suggestion: reading({ first_read_at: stamp, minutes_after_fill: 20, same_day_as_fill: true }) })
    render(<FuelRecordForm {...PROPS} record={record({ date: '2026-03-01', filled_at: '2026-03-01T00:10:00' })} />)
    await editLoaded()

    await waitFor(() => expect(message()).toBeInTheDocument())
    expect(message()?.textContent).toBe('LiveLink read about E42 from 00:30, 20 min after this fill-up')
  })

  it("a reading on the household's next day shows that date, though the browser has it on the fill's", async () => {
    // 00:30 on 2 March in the household; the browser has it on 1 March, the fill's date.
    const stamp = '2026-03-01T10:30:00'
    expect(browserDay(stamp)).toBe('2026-03-01')
    expect(formatDateTime(stamp, '24h')).not.toBe('3/2/2026, 00:30')
    ask = answers({ suggestion: reading({ first_read_at: stamp, minutes_after_fill: 40, same_day_as_fill: false }) })
    render(<FuelRecordForm {...PROPS} record={record({ date: '2026-03-01', filled_at: '2026-03-01T23:50:00' })} />)
    await editLoaded()

    await waitFor(() => expect(message()).toBeInTheDocument())
    expect(message()?.textContent).toBe('LiveLink read about E42 from 3/2/2026, 00:30, 40 min after this fill-up')
  })
})

describe('a charge or a propane bottle', () => {
  // The server's is_non_liquid_fill: the distance walk skips these, so their figure is never read.
  it.each([
    ['a charge by its kWh', { kwh: '30' }],
    ['a charge by its level alone', { charge_level: 'L2' }],
    ['a charge by where it was', { charge_location: 'home' }],
    ['a charge by its starting charge', { soc_start_pct: '20' }],
    ['a charge by its ending charge', { soc_end_pct: '80' }],
    ['a charge by its battery health', { battery_soh_pct: '95' }],
    ['an electric fill-up', { fuel_type_used: 'electric' }],
    ['a per-kWh price', { price_basis: 'per_kwh' }],
    ['a propane bottle by volume', { propane_liters: '20' }],
    ['a propane tank pair', { tank_size_kg: '9', tank_quantity: 2 }],
  ])('%s with no litres shows no box, asks nothing and saves no key', async (_case, signs) => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: null, ...signs })} />)
    await editLoaded()

    expect(box()).not.toBeInTheDocument()
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(Object.keys(putBody())).not.toContain('tank_ethanol_pct')
    expect(suggestionCalls()).toHaveLength(0)
  })

  it('the same signs beside litres are a fill-up, and keep the box', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ kwh: '30', propane_liters: '20', price_basis: 'per_kwh' })} />)
    await editLoaded()

    expect(box()).toBeInTheDocument()
  })

  it('a stored figure on a charge still shows, so it can be cleared, and nothing is offered', async () => {
    ask = answers({ suggestion: reading() })
    render(<FuelRecordForm {...PROPS} record={record({ liters: null, kwh: '30', tank_ethanol_pct: 40 })} />)
    await editLoaded()

    expect(box()?.value).toBe('40')
    expect(suggestionCalls()).toHaveLength(0)
    fireEvent.change(box() as HTMLInputElement, { target: { value: '' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody().tank_ethanol_pct).toBeNull()
  })

  it('an edit ticked from a missed charge to a missed fill-up gets the box, as its save goes out as fuel', async () => {
    // Nothing on the form follows the box on an edit; only the save reshapes it.
    vehicle = mockVehicle({ is_flex_fuel: true, fuel_type_secondary: 'electric' })
    render(
      <FuelRecordForm
        {...PROPS}
        record={record({ liters: null, missed_fillup: true, fuel_type_used: 'electric', price_basis: 'per_kwh' })}
      />,
    )
    await editLoaded()
    expect(box()).not.toBeInTheDocument()

    fireEvent.click(screen.getByLabelText('Missed Fill-up'))
    await waitFor(() => expect(box()).toBeInTheDocument())
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody()).toMatchObject({ fuel_type_used: 'gasoline', price_basis: 'per_volume', tank_ethanol_pct: null })
  })

  it('on a flex car that plugs in, the box goes while the entry reads as a charge', async () => {
    vehicle = mockVehicle({ is_flex_fuel: true, fuel_type_secondary: 'electric' })
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())

    fireEvent.change(field('kwh'), { target: { value: '30' } })
    await waitFor(() => expect(box()).not.toBeInTheDocument())
    fireEvent.change(field('liters'), { target: { value: '20' } })
    await waitFor(() => expect(box()).toBeInTheDocument())
    fireEvent.change(field('liters'), { target: { value: '' } })
    fireEvent.change(field('kwh'), { target: { value: '' } })
    await waitFor(() => expect(box()).toBeInTheDocument())

    // A missed charge goes out electric; a missed fill-up is still fuel.
    fireEvent.click(screen.getByLabelText('Missed Charging Session'))
    await waitFor(() => expect(box()).not.toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Missed Fill-up'))
    await waitFor(() => expect(box()).toBeInTheDocument())
  })
})

describe('a bad figure left in the box when it hides', () => {
  const PLUGS_IN = { is_flex_fuel: true, fuel_type_secondary: 'electric' }
  const TAKES_PROPANE = { is_flex_fuel: true, fuel_type: 'propane', fuel_type_secondary: 'e85' }
  const OUT_OF_RANGE = 'Ethanol must be between 0 and 100%'

  it.each([
    ['a charge', PLUGS_IN, 'kwh'],
    ['a propane bottle', TAKES_PROPANE, 'propane_liters'],
  ] as const)('a new fill-up typed to 101 and then made %s saves, without the key', async (_kind, fuels, amount) => {
    vehicle = mockVehicle(fuels)
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())

    fireEvent.change(box()!, { target: { value: '101' } })
    fireEvent.change(field(amount), { target: { value: '20' } })
    await waitFor(() => expect(box()).not.toBeInTheDocument())
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost).toHaveBeenCalledTimes(1))
    expect(Object.keys(postBody())).not.toContain('tank_ethanol_pct')
  })

  it('a new fill-up typed to 101 and then ticked as a missed charge saves, without the key', async () => {
    vehicle = mockVehicle(PLUGS_IN)
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())

    fireEvent.change(box()!, { target: { value: '101' } })
    fireEvent.click(screen.getByLabelText('Missed Charging Session'))
    await waitFor(() => expect(box()).not.toBeInTheDocument())
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost).toHaveBeenCalledTimes(1))
    expect(Object.keys(postBody())).not.toContain('tank_ethanol_pct')
  })

  it.each([
    ['a charge', PLUGS_IN, 'kwh'],
    ['a propane bottle', TAKES_PROPANE, 'propane_liters'],
  ] as const)('an edit typed to 101 and then made %s saves, without the key', async (_kind, fuels, amount) => {
    vehicle = mockVehicle(fuels)
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await answerLanded()

    fireEvent.change(box()!, { target: { value: '101' } })
    fireEvent.change(field('liters'), { target: { value: '' } })
    fireEvent.change(field(amount), { target: { value: '20' } })
    await waitFor(() => expect(box()).not.toBeInTheDocument())
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(Object.keys(putBody())).not.toContain('tank_ethanol_pct')
  })

  it('brought back by litres, the box still holds the 101 and says why', async () => {
    vehicle = mockVehicle(PLUGS_IN)
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())

    fireEvent.change(box()!, { target: { value: '101' } })
    fireEvent.change(field('kwh'), { target: { value: '20' } })
    await waitFor(() => expect(box()).not.toBeInTheDocument())
    fireEvent.change(field('liters'), { target: { value: '30' } })
    await waitFor(() => expect(box()?.value).toBe('101'))
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())
    expect(await screen.findByText(OUT_OF_RANGE)).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('a stored figure on a charge still shows, so a bad one typed there still says why', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ liters: null, kwh: '30', tank_ethanol_pct: 40 })} />)
    await editLoaded()

    fireEvent.change(box()!, { target: { value: '101' } })
    fireEvent.submit(drawerForm())
    expect(await screen.findByText(OUT_OF_RANGE)).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('what the save sends', () => {
  it('a typed 42 goes out on a new fill-up', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())

    fireEvent.change(box()!, { target: { value: '42' } })
    fillReadingAndAmount()
    await answerLanded()
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost).toHaveBeenCalledTimes(1))
    expect(postBody().tank_ethanol_pct).toBe(42)
  })

  it('clearing a stored figure on an edit sends null', async () => {
    render(<FuelRecordForm {...PROPS} record={record({ tank_ethanol_pct: 42 })} />)
    await editLoaded()
    await answerLanded()
    expect(box()?.value).toBe('42')

    fireEvent.change(box()!, { target: { value: '' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(Object.keys(putBody())).toContain('tank_ethanol_pct')
    expect(putBody().tank_ethanol_pct).toBeNull()
  })

  it('a 422 on the figure lands under the box, not in the banner', async () => {
    mockedApiPut.mockRejectedValueOnce(validationError({ tank_ethanol_pct: 'That blend is not on file' }))
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await answerLanded()

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(boxError()).not.toBeNull())
    expect(boxError()).toHaveTextContent('That blend is not on file')
    expect(banner()).toBeNull()
  })

  it('a 422 on the figure while the box is hidden goes to the banner', async () => {
    vehicle = mockVehicle({ is_flex_fuel: false })
    mockedApiPut.mockRejectedValueOnce(validationError({ tank_ethanol_pct: 'That blend is not on file' }))
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    expect(box()).not.toBeInTheDocument()

    fireEvent.submit(drawerForm())
    // No box to put it under, so it can't land on nothing.
    await waitFor(() => expect(banner()).not.toBeNull())
    expect(boxError()).toBeNull()
  })

  it.each([
    ['101', 'Ethanol must be between 0 and 100%'],
    ['-1', 'Ethanol must be between 0 and 100%'],
    ['42.5', 'Enter a whole-number percentage'],
  ])('%s says why and saves nothing', async (typed, why) => {
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await answerLanded()

    fireEvent.change(box()!, { target: { value: typed } })
    fireEvent.submit(drawerForm())
    expect(await screen.findByText(why)).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })
})

describe('the LiveLink suggestion', () => {
  it('shows the figure and the gap; Use puts it in the box and the save carries it', async () => {
    ask = answers({ suggestion: reading() })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()

    await waitFor(() => expect(message()).toBeInTheDocument())
    expect(message()).toHaveTextContent(
      `LiveLink read about E42 from ${formatTime('2026-03-01T16:13:00', '24h')}, 13 min after this fill-up`,
    )
    fireEvent.click(useButton()!)
    await waitFor(() => expect(box()?.value).toBe('42'))
    // The box holds it now, so there's nothing left to offer.
    expect(message()).not.toBeInTheDocument()

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody().tank_ethanol_pct).toBe(42)
  })

  it('a save without Use leaves the figure out', async () => {
    ask = answers({ suggestion: reading() })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await waitFor(() => expect(message()).toBeInTheDocument())

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody().tank_ethanol_pct).toBeNull()
  })

  it('a suggestion of 0 shows E0 and Use sets 0', async () => {
    ask = answers({ suggestion: reading({ ethanol_pct: 0 }) })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()

    await waitFor(() => expect(message()).toHaveTextContent(/^LiveLink read about E0 from /))
    fireEvent.click(useButton()!)
    await waitFor(() => expect(box()?.value).toBe('0'))
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody().tank_ethanol_pct).toBe(0)
  })

  it('Dismiss puts it away', async () => {
    ask = answers({ suggestion: reading() })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await waitFor(() => expect(message()).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(message()).not.toBeInTheDocument()
    expect(box()?.value).toBe('')
  })

  it.each([
    ['a null suggestion', answers({ suggestion: null })],
    ['an error', (() => Promise.reject(new Error('boom'))) as Ask],
    ['an answer of something else', answers({ records: [] })],
    ['a suggestion with no figure', answers({ suggestion: { minutes_after_fill: 13 } })],
  ])('%s shows nothing', async (_case, answer) => {
    ask = answer
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await waitFor(() => expect(suggestionCalls()).toHaveLength(1))
    await answerLanded()

    expect(message()).not.toBeInTheDocument()
    expect(useButton()).not.toBeInTheDocument()
  })

  it('a new time clears the old suggestion at once and asks again with the new time', async () => {
    localStorage.setItem('fuel_form:more_details_expanded', '1')
    ask = answers({ suggestion: reading() })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await waitFor(() => expect(message()).toBeInTheDocument())
    expect(lastParams().filled_at).toBe('2026-03-01T10:00')

    const second = deferred()
    ask = () => second.promise
    fireEvent.change(field('filled_at_time'), { target: { value: '11:30' } })

    // Gone before the new answer is in.
    await waitFor(() => expect(lastParams().filled_at).toBe('2026-03-01T11:30'))
    expect(message()).not.toBeInTheDocument()

    await act(async () => second.resolve({ suggestion: reading({ ethanol_pct: 40 }) }))
    await waitFor(() => expect(message()).toHaveTextContent(/^LiveLink read about E40 from /))
  })

  it('a date-only fill asks again for a new date, and drops the old offer at once', async () => {
    ask = answers({ suggestion: reading({ minutes_after_fill: null, first_read_at: '2026-03-01T15:20:00' }) })
    render(<FuelRecordForm {...PROPS} record={record({ filled_at: null })} />)
    await editLoaded()
    await waitFor(() => expect(message()).toHaveTextContent(/^LiveLink read about E42 from /))
    expect(lastParams().fill_date).toBe('2026-03-01')

    const second = deferred()
    ask = () => second.promise
    fireEvent.change(field('date'), { target: { value: '2026-03-02' } })

    await waitFor(() => expect(lastParams().fill_date).toBe('2026-03-02'))
    expect(lastParams()).not.toHaveProperty('filled_at')
    expect(message()).not.toBeInTheDocument()

    await act(async () => second.resolve({ suggestion: reading({ ethanol_pct: 40, minutes_after_fill: null }) }))
    await waitFor(() => expect(message()).toHaveTextContent(/^LiveLink read about E40 from /))
  })

  it('a request still out when the inputs change is aborted, and its late answer ignored', async () => {
    localStorage.setItem('fuel_form:more_details_expanded', '1')
    const first = deferred()
    ask = () => first.promise
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()
    await waitFor(() => expect(suggestionCalls()).toHaveLength(1))
    const firstSignal = suggestionCalls()[0].signal

    ask = answers({ suggestion: reading({ ethanol_pct: 40 }) })
    fireEvent.change(field('filled_at_time'), { target: { value: '11:30' } })
    await waitFor(() => expect(message()).toHaveTextContent(/^LiveLink read about E40 from /))
    expect(firstSignal?.aborted).toBe(true)

    // The first answer turns up late, for a time the form no longer holds.
    await act(async () => first.resolve({ suggestion: reading({ ethanol_pct: 99 }) }))
    expect(message()).toHaveTextContent(/^LiveLink read about E40 from /)
    expect(screen.queryByText(/E99/)).not.toBeInTheDocument()
  })

  it('a new fill-up with no time sends no filled_at and no record_id, and does send is_full_tank', async () => {
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(suggestionCalls().length).toBeGreaterThan(0))
    await answerLanded()

    const params = lastParams()
    expect(params.fill_date).toBe(field('date').value)
    expect(params.fill_date).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(params).not.toHaveProperty('filled_at')
    expect(params).not.toHaveProperty('record_id')
    expect(params).not.toHaveProperty('odometer_km')
    // Unsent reads as a partial on the server, so a create sends its full tank too.
    expect(params.is_full_tank).toBe(true)

    fireEvent.click(field('is_full_tank'))
    await waitFor(() => expect(lastParams().is_full_tank).toBe(false))
    await answerLanded()
  })

  it('an edit sends its id, its time to the minute, its full-tank flag and the canonical odometer the save sends', async () => {
    unitState.units = IMPERIAL_UNITS
    // 72420.5 km reads as 45000 mi, and 45000 mi converts back to 72420.48.
    render(
      <FuelRecordForm
        {...PROPS}
        record={record({ odometer_km: 72420.5, filled_at: '2026-03-01T10:00:40', is_full_tank: false })}
      />,
    )
    await editLoaded()
    await answerLanded()
    expect(field('odometer_km').value).toBe('45000')

    const params = lastParams()
    expect(params.fill_date).toBe('2026-03-01')
    expect(params.filled_at).toBe('2026-03-01T10:00')
    expect(params.record_id).toBe(5)
    expect(params.is_full_tank).toBe(false)
    // The stored km, not the shown miles and not their reconversion.
    expect(params.odometer_km).toBe(72420.5)

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalledTimes(1))
    expect(putBody().odometer_km).toBe(params.odometer_km)
    expect(putBody().is_full_tank).toBe(params.is_full_tank)
  })

  it('a typed odometer asks in canonical km, as the save sends it', async () => {
    unitState.units = IMPERIAL_UNITS
    render(<FuelRecordForm {...PROPS} />)
    await waitFor(() => expect(box()).toBeInTheDocument())

    fireEvent.change(field('odometer_km'), { target: { value: '45000' } })
    await waitFor(() => expect(lastParams().odometer_km).toBe(72420.48))
    await answerLanded()

    fillReadingAndAmount()
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost).toHaveBeenCalledTimes(1))
    expect(postBody().odometer_km).toBe(72420.48)
  })

  it('a reading 50 hours on, on another day, shows its date and "2 days", not a bare clock or minutes', async () => {
    ask = answers({
      suggestion: reading({ first_read_at: '2026-03-03T18:00:00', minutes_after_fill: 3000, same_day_as_fill: false }),
    })
    render(<FuelRecordForm {...PROPS} record={record()} />)
    await editLoaded()

    await waitFor(() => expect(message()).toBeInTheDocument())
    const when = formatDateTime('2026-03-03T18:00:00', '24h')
    expect(when).not.toBe(formatTime('2026-03-03T18:00:00', '24h'))
    expect(message()).toHaveTextContent(`LiveLink read about E42 from ${when}, 2 days after this fill-up`)
    expect(message()?.textContent).not.toMatch(/min/)
  })

  it.each([
    ['the same day', true, formatTime],
    ['a later day', false, formatDateTime],
  ])('a fill-up with no time reads from when it was, on %s, with no gap', async (_case, sameDay, format) => {
    ask = answers({
      suggestion: reading({ first_read_at: '2026-03-02T15:20:00', minutes_after_fill: null, same_day_as_fill: sameDay }),
    })
    render(<FuelRecordForm {...PROPS} record={record({ filled_at: null })} />)
    await editLoaded()
    await waitFor(() => expect(message()).toBeInTheDocument())
    expect(lastParams()).not.toHaveProperty('filled_at')
    expect(message()?.textContent).toBe(`LiveLink read about E42 from ${format('2026-03-02T15:20:00', '24h')}`)
  })
})
