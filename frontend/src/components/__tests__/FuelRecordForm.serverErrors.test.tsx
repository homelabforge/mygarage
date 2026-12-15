/**
 * A rejected save (G1b-75): a 422 on a field the form shows lands under that
 * field with no banner, and anything else shows the banner. Plus the guard that
 * every field a 422 can name shows it somewhere.
 */
import type { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, fireEvent, cleanup } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { boundReads, registeredFieldNames, validationError, whereA422Lands, type Landing, dropQueuedOnces } from '../../__tests__/serverErrors'
import FuelRecordForm from '../FuelRecordForm'
import type { Vehicle } from '../../types/vehicle'
import { fillReadingAndAmount } from '../../__tests__/fuelForm'

// The global mock hands back the bare key, so a field name passed in as an
// interpolation value never reaches the page. A test that checks no code name
// leaks turns `interpolate` on and gets the values printed after the key.
const i18nMock = vi.hoisted(() => ({ interpolate: false }))
vi.mock('react-i18next', () => {
  const t = (key: string, options?: Record<string, unknown>): string =>
    i18nMock.interpolate && options ? `${key} ${JSON.stringify(options)}` : key
  const i18n = { language: 'en', changeLanguage: (): Promise<void> => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

const drawerForm = (): HTMLFormElement =>
  screen.getByRole('dialog').querySelector('form') as HTMLFormElement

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
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: null }),
}))

vi.mock('../../hooks/useTimeFormat', () => ({
  useTimeFormat: () => ({ timeFormat: '24h' }),
}))

type TestVehicle = Vehicle & { fuel_type_secondary?: string | null }

function mockVehicle(overrides: Partial<TestVehicle> = {}): TestVehicle {
  return {
    vin: 'TEST12345678901234',
    nickname: 'Test Car',
    vehicle_type: 'Car',
    year: 2024,
    make: 'Toyota',
    model: 'Camry',
    created_at: '2024-01-15T00:00:00Z',
    archived_visible: true,
    fuel_type: 'gasoline',
    ...overrides,
  } as TestVehicle
}

/** The vehicle GET drives which fields show; the last-fillup list stays empty. */
function mockGets(vehicle: TestVehicle): void {
  mockedApiGet.mockImplementation((url: string) => {
    if (String(url).includes('/fuel')) return Promise.resolve({ data: { records: [] } })
    return Promise.resolve({ data: vehicle })
  })
}

const DEFAULT_PROPS = {
  vin: 'TEST12345678901234',
  onClose: vi.fn(),
  onSuccess: vi.fn(),
}

const control = (id: string): HTMLInputElement | null => document.getElementById(id) as HTMLInputElement | null
const banner = (): HTMLElement | null => screen.queryByText(/^Failed to fuel\.saveAction\./)

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  i18nMock.interpolate = false
})

// A rejection a failed test queued but never used mustn't reach the next one.
afterEach(dropQueuedOnces(mockedApiGet, mockedApiPost, mockedApiPut))

describe('FuelRecordForm: a rejected save', () => {
  it('a non-422 failure shows the banner and no field error', async () => {
    mockGets(mockVehicle())
    mockedApiPost.mockRejectedValueOnce(new Error('Network Error'))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.change(control('cost')!, { target: { value: '42.00' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('Failed to fuel.saveAction. Network Error')).toBeInTheDocument()
    expect(control('cost-error')).toBeNull()
  })

  it('a 422 on cost shows under cost and no banner', async () => {
    mockGets(mockVehicle())
    mockedApiPost.mockRejectedValueOnce(validationError({ cost: 'Input should be a valid decimal' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.change(control('cost')!, { target: { value: '42.00' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(control('cost-error')).not.toBeNull())
    expect(control('cost-error')).toHaveTextContent('Input should be a valid decimal')
    expect(banner()).toBeNull()
  })

  it('a 422 on an EV charging field shows under it and no banner', async () => {
    mockGets(mockVehicle({ fuel_type: 'electric' }))
    mockedApiPost.mockRejectedValueOnce(validationError({ soc_start_pct: 'Input should be less than or equal to 100' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('soc_start_pct')).not.toBeNull())
    fireEvent.change(control('soc_start_pct')!, { target: { value: '20' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
    await waitFor(() => expect(control('soc_start_pct-error')).not.toBeNull())
    expect(control('soc_start_pct-error')).toHaveTextContent('Input should be less than or equal to 100')
    expect(banner()).toBeNull()
  })

  it('a 422 on the driver shows under the driver field and no banner', async () => {
    localStorage.setItem('fuel_form:more_details_expanded', '1')
    mockGets(mockVehicle())
    mockedApiPost.mockRejectedValueOnce(validationError({ driver_name_freetext: 'String should have at most 100 characters' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('driver_name_freetext')).not.toBeNull())
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
    await waitFor(() => expect(control('driver_name_freetext-error')).not.toBeNull())
    expect(control('driver_name_freetext-error')).toHaveTextContent('String should have at most 100 characters')
    expect(banner()).toBeNull()
  })

  it('a 422 on a checkbox shows the banner, since a checkbox has nowhere to show it', async () => {
    mockGets(mockVehicle())
    mockedApiPost.mockRejectedValueOnce(validationError({ is_full_tank: 'Input should be a valid boolean' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('is_full_tank')).not.toBeNull())
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(banner()).not.toBeNull())
  })
})

// Guard for knownFields drift and for silent fields: a 422 on any field this
// form registers has to show up, under the field or, for the few with nowhere
// to show it, in the banner. One 422 per name, so a stray banner can't hide a
// field that stayed silent. No single vehicle shows every field, so it walks
// four that between them do.
// Mutants: drop a name from knownFields (it banners), or drop a Field's error
// prop (it goes silent).
describe('FuelRecordForm: every field a 422 can name shows it', () => {
  const vehicles: Record<string, TestVehicle> = {
    // EV charging fields, kWh and litres, odometer and engine hours.
    pluginHybridDual: mockVehicle({ fuel_type: 'plugin_hybrid', secondary_usage_enabled: true }),
    // DEF level, diesel grade, and the fuel-dispensed picker.
    dieselMultiFuel: mockVehicle({ fuel_type: 'diesel', fuel_type_secondary: 'gasoline' }),
    gasoline: mockVehicle({ fuel_type: 'gasoline' }),
    propane: mockVehicle({ fuel_type: 'propane_lpg' }),
  }

  // Named controls that aren't payload fields go here. None today: the fill-up
  // time and station search boxes are controlled and carry no name.
  const UI_ONLY: string[] = []
  // Checkboxes have no inline error, so they stay out of knownFields and a 422
  // on one goes to the banner.
  const BANNER_ROUTED = ['is_full_tank', 'missed_fillup', 'is_hauling', 'one_time_visit']
  // In knownFields but nameless: the outside temp box is controlled, and its
  // error shows under that box.
  const CONTROLLED = ['outside_temp_c']


  it('guard: a 422 on each field shows under it, or in the banner for a checkbox', async () => {
    const checked = new Set<string>()
    const wrong: string[] = []
    for (const [shape, vehicle] of Object.entries(vehicles)) {
      vi.clearAllMocks()
      // Open "More details" so the station, driver, payment and OBC fields render.
      localStorage.setItem('fuel_form:more_details_expanded', '1')
      mockGets(vehicle)
      render(<FuelRecordForm {...DEFAULT_PROPS} />)
      await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
      await waitFor(() => expect(control('obc_trip_duration_s')).not.toBeNull())
      // Let the vehicle-driven fields settle before reading the names.
      if (shape === 'pluginHybridDual') await waitFor(() => expect(control('soc_start_pct')).not.toBeNull())
      if (shape === 'dieselMultiFuel') await waitFor(() => expect(control('diesel_grade')).not.toBeNull())
      if (shape === 'gasoline') await waitFor(() => expect(control('octane')).not.toBeNull())
      if (shape === 'propane') await waitFor(() => expect(control('propane_liters')).not.toBeNull())
      fillReadingAndAmount()

      const names = [...registeredFieldNames(drawerForm(), UI_ONLY), ...CONTROLLED].filter((n) => !checked.has(n))
      for (const [i, name] of names.entries()) {
        checked.add(name)
        const want: Landing = BANNER_ROUTED.includes(name) ? 'banner' : 'field'
        // Waits for the save to settle, not a timer, so a slow run can't read as silent.
        const got = await whereA422Lands(drawerForm(), mockedApiPost, name, `bad ${name} ${shape} ${i}`, banner)
        if (got !== want) wrong.push(`${name}: ${got}`)
      }
      cleanup()
    }
    expect(wrong).toEqual([])
    // The fields that drifted or went silent before have to be in the sweep, or it proves nothing.
    expect([...checked]).toEqual(
      expect.arrayContaining([
        'soc_start_pct', 'soc_end_pct', 'battery_soh_pct', 'charge_level', 'charge_location',
        'driver_name_freetext', 'obc_trip_duration_s', ...BANNER_ROUTED, ...CONTROLLED,
      ])
    )
  })
})

// The units guard: each field the form shows converted says a server bound in
// its own unit. Metric here, so the number is the server's and the label says
// which unit the field was handed. Mutant: drop a field from the form's units.
describe('FuelRecordForm: a server bound reads in the unit its field shows', () => {
  const CASES: Array<[shape: 'gasoline' | 'propane', name: string, le: number, expected: string]> = [
    ['gasoline', 'odometer_km', 99999999.99, 'Must be at most 99,999,999 km'],
    ['gasoline', 'liters', 9999.999, 'Must be at most 9,999.999 L'],
    ['gasoline', 'outside_temp_c', 70, 'Must be at most 70.0 °C'],
    ['gasoline', 'obc_l_per_100km', 999.9999, 'Must be at most 999.99 L/100km'],
    ['gasoline', 'obc_avg_speed_kmh', 9999.9, 'Must be at most 9,999 km/h'],
    // Not converted, but typed in seconds, so the bound reads in seconds too.
    ['gasoline', 'obc_trip_duration_s', 36000000, 'Must be at most 36,000,000 s'],
    ['propane', 'propane_liters', 9999.999, 'Must be at most 9,999.999 L'],
  ]

  it('guard: every converted field', async () => {
    const wrong: string[] = []
    for (const shape of ['gasoline', 'propane'] as const) {
      vi.clearAllMocks()
      localStorage.setItem('fuel_form:more_details_expanded', '1')
      mockGets(mockVehicle({ fuel_type: shape === 'propane' ? 'propane_lpg' : 'gasoline' }))
      render(<FuelRecordForm {...DEFAULT_PROPS} />)
      await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
      await waitFor(() => expect(control('obc_trip_duration_s')).not.toBeNull())
      if (shape === 'propane') await waitFor(() => expect(control('propane_liters')).not.toBeNull())
      fillReadingAndAmount()
      for (const [caseShape, name, le, expected] of CASES) {
        if (caseShape !== shape) continue
        if (!(await boundReads(drawerForm(), mockedApiPost, name, le, expected))) wrong.push(name)
      }
      cleanup()
    }
    expect(wrong).toEqual([])
  })
})

// The bound above reads 9,999.999 L because the field takes three places. The
// number it quotes has to be one the form sends as is, or the message lies.
describe('FuelRecordForm: the volume a bound quotes is one the form sends', () => {
  it('9,999.999 L goes out as typed', async () => {
    mockGets(mockVehicle())
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('liters')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
    fireEvent.change(control('liters')!, { target: { value: '9999.999' } })
    fireEvent.submit(drawerForm())

    await waitFor(() =>
      expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true)
    )
    const sent = mockedApiPost.mock.calls.find((c) => String(c[0]).endsWith('/fuel'))![1]
    // The API's own cap, `le=9999.999` in schemas/fuel.py: this is the most it takes.
    expect(sent.liters).toBe(9999.999)
  })
})

// #337 (Fable F-1): the economy reads a missed entry the way the server does, by its
// litres, charge fields, fuel type and price basis. So on a vehicle that takes both
// litres and kWh the user says which one they missed, and the form sends a record the
// server reads that way. Nothing changes the fuel type while the boxes are ticked.
describe('FuelRecordForm: a missed fill-up says which energy it missed', () => {
  const rangeExtender = mockVehicle({ fuel_type: 'electric', fuel_type_secondary: 'gasoline' })
  const plugInWithPetrol = mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'electric' })
  const CHARGE_FIELDS = ['kwh', 'soc_start_pct', 'soc_end_pct', 'charge_level', 'charge_location', 'battery_soh_pct']
  // What the server reads a missed charge by. Propane and the tank pair are a bottle, not either box.
  const reads = (body: Record<string, unknown>): Record<string, unknown> => ({
    missed: body.missed_fillup,
    fuel: body.fuel_type_used ?? null,
    basis: body.price_basis ?? null,
    liters: body.liters ?? null,
    chargeFields: CHARGE_FIELDS.filter((field) => body[field] != null),
  })
  const fillUp = (fuel: string): Record<string, unknown> =>
    ({ missed: true, fuel, basis: 'per_volume', liters: null, chargeFields: [] })
  const charge = { missed: true, fuel: 'electric', basis: 'per_kwh', liters: null, chargeFields: [] }
  const open = async (vehicle: TestVehicle): Promise<void> => {
    mockGets(vehicle)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('liters')).not.toBeNull())
    await waitFor(() => expect(control('kwh')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
  }
  const edit = async (stored: Record<string, unknown>, vehicle: TestVehicle = rangeExtender): Promise<void> => {
    mockGets(vehicle)
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, ...stored } as never} />)
    await waitFor(() => expect(control('missed_charge')).not.toBeNull())
  }
  const plainHybridOnPlug = mockVehicle({ fuel_type: 'hybrid', fuel_type_secondary: 'electric' })
  const posted = (): boolean => mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))
  const sent = async (): Promise<Record<string, unknown>> => {
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(posted()).toBe(true))
    return mockedApiPost.mock.calls.find((c) => String(c[0]).endsWith('/fuel'))![1]
  }
  const put = async (): Promise<Record<string, unknown>> => {
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    return mockedApiPut.mock.calls[0][1]
  }

  it('sends a missed petrol fill-up on a range-extender EV as one', async () => {
    await open(rangeExtender)
    fireEvent.click(control('missed_fillup')!)

    expect(reads(await sent())).toEqual(fillUp('gasoline'))
  })

  it('sends a missed charge on a range-extender EV as one', async () => {
    await open(rangeExtender)
    fireEvent.click(control('missed_charge')!)

    expect(reads(await sent())).toEqual(charge)
  })

  it('sends a missed charge on a plug-in hybrid with no second fuel as one', async () => {
    await open(mockVehicle({ fuel_type: 'plugin_hybrid' }))
    fireEvent.click(control('missed_charge')!)

    expect(reads(await sent())).toEqual(charge)
  })

  it('sends a missed fill-up on a plug-in hybrid with no second fuel as one', async () => {
    await open(mockVehicle({ fuel_type: 'plugin_hybrid' }))
    fireEvent.click(control('missed_fillup')!)

    expect(reads(await sent())).toEqual(fillUp('plugin_hybrid'))
  })

  it('a missed petrol fill-up on a range-extender EV is priced per volume', async () => {
    await open(rangeExtender)
    fireEvent.click(control('missed_fillup')!)

    await waitFor(() => expect(control('price_basis')!.value).toBe('per_volume'))
    fireEvent.change(control('price_per_unit')!, { target: { value: '1.80' } })
    const body = await sent()
    expect(reads(body)).toEqual(fillUp('gasoline'))
    expect(body.price_per_unit).toBe(1.8)
  })

  it('hides the fuel dispensed while a missed box is ticked, so it cannot say another fuel', async () => {
    await open(rangeExtender)
    expect(control('fuel_type_used')!.value).toBe('electric')
    fireEvent.click(control('missed_fillup')!)
    expect(control('fuel_type_used')).toBeNull()
    fireEvent.click(control('missed_fillup')!)

    expect(control('fuel_type_used')!.value).toBe('electric')
  })

  it('a 422 on the fuel dispensed while it hides shows the banner', async () => {
    mockedApiPost.mockRejectedValueOnce(validationError({ fuel_type_used: 'Input should be a known fuel' }))
    await open(rangeExtender)
    fireEvent.click(control('missed_fillup')!)
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(banner()).not.toBeNull())
  })

  it('a plain hybrid that picked electric still sends its missed fill-up as one', async () => {
    await open(plainHybridOnPlug)
    fireEvent.change(control('fuel_type_used')!, { target: { value: 'electric' } })
    fireEvent.click(control('missed_fillup')!)

    expect(control('fuel_type_used')).toBeNull()
    expect(reads(await sent())).toEqual(fillUp('hybrid'))
  })

  it('a plain hybrid\'s missed fill-up with kWh is stopped, and the message offers no charge box', async () => {
    await open(mockVehicle({ fuel_type: 'hybrid' }))
    fireEvent.click(control('missed_fillup')!)
    fireEvent.change(control('kwh')!, { target: { value: '20' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.missedFillupCantHaveChargeDetails')).toBeInTheDocument()
    expect(posted()).toBe(false)
  })

  it('a missed charge leaves out the petrol grades typed before it, and hides them', async () => {
    await open(plugInWithPetrol)
    fireEvent.change(control('octane')!, { target: { value: '95' } })
    fireEvent.click(control('missed_charge')!)

    expect(control('octane')).toBeNull()
    const body = await sent()
    expect(reads(body)).toEqual(charge)
    expect([body.octane, body.octane_scale, body.diesel_grade, body.fuel_grade]).toEqual([null, null, null, null])
  })

  it('an unpriced missed charge keeps a per-tank basis', async () => {
    await open(rangeExtender)
    fireEvent.change(control('price_basis')!, { target: { value: 'per_tank' } })
    fireEvent.click(control('missed_charge')!)

    expect(reads(await sent())).toEqual({ ...charge, basis: 'per_tank' })
  })

  it('names the fill-up box when a new entry on a range-extender EV has no amount', async () => {
    i18nMock.interpolate = true
    await open(rangeExtender)
    fireEvent.submit(drawerForm())

    expect(await screen.findByText(/^fuel\.needsAmount .*"missed":"fuel\.missedFillup"/)).toBeInTheDocument()
    expect(posted()).toBe(false)
  })

  // An edit that leaves the missed boxes alone saves the record as it was stored, even a shape
  // the form wouldn't make now, since the server already reads it as the box shown.
  it.each([
    [{ fuel_type_used: 'gasoline', price_basis: 'per_kwh' }, 'gasoline', 'per_kwh'],
    [{ fuel_type_used: 'gasoline', kwh: '20.000', price_basis: 'per_volume' }, 'gasoline', 'per_volume'],
    [{ fuel_type_used: 'electric', price_basis: 'per_volume' }, 'electric', 'per_volume'],
  ])('an edit that leaves the boxes alone keeps a stored missed charge as it was: %o', async (stored, fuel, basis) => {
    await edit({ missed_fillup: true, ...stored }, plugInWithPetrol)
    fireEvent.change(control('notes')!, { target: { value: 'checked' } })

    const body = await put()
    expect([body.fuel_type_used, body.price_basis, body.notes]).toEqual([fuel, basis, 'checked'])
  })

  it('an edit that turns a stored missed fill-up into a charge sends a charge', async () => {
    await edit({ missed_fillup: true, fuel_type_used: 'gasoline', price_basis: 'per_volume' }, plugInWithPetrol)
    fireEvent.click(control('missed_charge')!)

    expect(reads(await put())).toEqual(charge)
  })

  it('an edit seeded as a charge reads as one before the vehicle loads, and stays one', async () => {
    const waiting: Array<(value: { data: TestVehicle }) => void> = []
    mockedApiGet.mockImplementation((url: string) => {
      if (String(url).includes('/fuel')) return Promise.resolve({ data: { records: [] } })
      return new Promise((resolve) => { waiting.push(resolve) })
    })
    const stored = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, missed_fillup: true, fuel_type_used: 'electric' }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={stored as never} />)
    const early = (await screen.findByLabelText('fuel.missedChargingSession')) as HTMLInputElement
    expect([early.checked, early.disabled]).toEqual([true, true])
    for (const resolve of waiting) resolve({ data: rangeExtender })
    await waitFor(() => expect(control('missed_charge')).not.toBeNull())

    expect([control('missed_fillup')!.checked, control('missed_charge')!.checked]).toEqual([false, true])
    const body = await put()
    expect([body.missed_fillup, body.fuel_type_used]).toEqual([true, 'electric'])
  })

  // A box the vehicle can't show can't be cleared by hand, so a missed box the user ticks clears
  // what in it says the other energy. An edit that leaves the boxes alone keeps it.
  it.each([
    ['kWh on a petrol car', mockVehicle(), 'octane', { fuel_type_used: 'gasoline', kwh: '20.000', soc_end_pct: '80.0' }, ['kwh', 'soc_end_pct']],
    ['litres on a pure EV', mockVehicle({ fuel_type: 'electric' }), 'kwh', { fuel_type_used: 'electric', liters: '30.000' }, ['liters']],
  ])('a re-ticked missed box clears %s the vehicle can\'t show', async (_name, vehicle, loaded, stored, cleared) => {
    mockGets(vehicle)
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, missed_fillup: true, ...stored } as never} />)
    await waitFor(() => expect(control(loaded)).not.toBeNull())
    fireEvent.click(control('missed_fillup')!)
    fireEvent.click(control('missed_fillup')!)

    const body = await put()
    expect([body.missed_fillup, ...cleared.map((field) => body[field])]).toEqual([true, ...cleared.map(() => null)])
  })

  it('an untouched edit keeps a stored kWh the vehicle can\'t show', async () => {
    mockGets(mockVehicle())
    const stored = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, missed_fillup: true, fuel_type_used: 'gasoline', kwh: '20.000' }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={stored as never} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.change(control('notes')!, { target: { value: 'checked' } })

    const body = await put()
    expect([body.kwh, body.notes]).toEqual([20, 'checked'])
  })

  it('a re-ticked box on a vehicle that failed to load clears nothing and is stopped', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (String(url).includes('/fuel')) return Promise.resolve({ data: { records: [] } })
      return Promise.reject(new Error('Network Error'))
    })
    const stored = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, missed_fillup: true, fuel_type_used: 'electric', kwh: '20.000' }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={stored as never} />)
    await waitFor(() => expect(control('missed_fillup')!.disabled).toBe(false))
    fireEvent.click(control('missed_fillup')!)
    fireEvent.click(control('missed_fillup')!)
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.missedFillupCantHaveChargeDetails')).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })

  it('a bad octane hidden by a missed charge doesn\'t stop the save', async () => {
    await open(plugInWithPetrol)
    fireEvent.change(control('octane')!, { target: { value: '999' } })
    fireEvent.click(control('missed_charge')!)

    const body = await sent()
    expect(reads(body)).toEqual(charge)
    expect(body.octane).toBeNull()
  })

  it('an untouched edit of a stored diesel missed charge with no grade sends none', async () => {
    await edit({ missed_fillup: true, fuel_type_used: 'diesel', kwh: '20.000' }, mockVehicle({ fuel_type: 'diesel', fuel_type_secondary: 'electric' }))
    fireEvent.change(control('notes')!, { target: { value: 'checked' } })

    const body = await put()
    expect([body.diesel_grade, body.octane_scale, body.fuel_grade, body.notes]).toEqual([null, null, null, 'checked'])
  })

  it('an untouched edit of a stored missed charge keeps its stored octane', async () => {
    await edit({ missed_fillup: true, fuel_type_used: 'electric', octane: 95, octane_scale: 'ron' }, plugInWithPetrol)
    fireEvent.change(control('notes')!, { target: { value: 'checked' } })

    const body = await put()
    expect([body.octane, body.notes]).toEqual([95, 'checked'])
  })

  it('a 422 on a petrol grade hidden by a missed charge shows the banner', async () => {
    mockedApiPost.mockRejectedValueOnce(validationError({ octane: 'Input should be a known octane' }))
    await open(plugInWithPetrol)
    fireEvent.click(control('missed_charge')!)
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(banner()).not.toBeNull())
  })

  it('sends a missed charge on a pure EV as one', async () => {
    mockGets(mockVehicle({ fuel_type: 'electric' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('kwh')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
    fireEvent.click(control('missed_fillup')!)

    expect(reads(await sent())).toEqual(charge)
  })

  it('an untouched edit saves a stored row the server already reads as the other kind', async () => {
    mockGets(mockVehicle())
    const stored = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, missed_fillup: true, price_basis: 'per_kwh' }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={stored as never} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.change(control('notes')!, { target: { value: 'checked' } })

    const body = await put()
    expect([body.price_basis, body.notes]).toEqual(['per_kwh', 'checked'])
  })

  it('an untouched edit that types kWh into a missed fill-up is stopped', async () => {
    await edit({ missed_fillup: true, fuel_type_used: 'gasoline', price_basis: 'per_volume' }, plugInWithPetrol)
    fireEvent.change(control('kwh')!, { target: { value: '20' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.missedFillupHasChargeDetails')).toBeInTheDocument()
    expect(mockedApiPut).not.toHaveBeenCalled()
  })

  it('switching from the charge to the fill-up sends a fill-up', async () => {
    await open(plugInWithPetrol)
    fireEvent.click(control('missed_charge')!)
    fireEvent.click(control('missed_fillup')!)

    expect(control('missed_charge')!.checked).toBe(false)
    expect(reads(await sent())).toEqual(fillUp('gasoline'))
  })

  it('ticking and unticking the charge leaves the fuel as it was', async () => {
    await open(plugInWithPetrol)
    fireEvent.change(control('octane')!, { target: { value: '95' } })
    fireEvent.click(control('missed_charge')!)
    fireEvent.click(control('missed_charge')!)
    fireEvent.change(control('liters')!, { target: { value: '30' } })

    const body = await sent()
    expect([body.missed_fillup, body.fuel_type_used, body.octane]).toEqual([false, 'gasoline', 95])
  })

  it('ticking and unticking the fill-up leaves a range-extender EV on its own fuel', async () => {
    await open(rangeExtender)
    fireEvent.click(control('missed_fillup')!)
    fireEvent.click(control('missed_fillup')!)
    fireEvent.change(control('kwh')!, { target: { value: '20' } })

    const body = await sent()
    expect([body.missed_fillup, body.fuel_type_used, body.price_basis, body.kwh]).toEqual([false, 'electric', 'per_kwh', 20])
  })

  it('an edit with no fuel type keeps none after a charge is ticked and unticked', async () => {
    await edit({ liters: '30.000', price_basis: 'per_volume' })
    fireEvent.click(control('missed_charge')!)
    fireEvent.click(control('missed_charge')!)

    const body = await put()
    expect([body.missed_fillup, body.fuel_type_used]).toEqual([false, null])
  })

  it.each([
    ['kwh', '20'], ['soc_start_pct', '20'], ['soc_end_pct', '80'], ['battery_soh_pct', '95'], ['charge_level', 'L2'], ['charge_location', 'home'],
  ])('a missed fill-up with %s is stopped and says why', async (field, value) => {
    await open(rangeExtender)
    fireEvent.click(control('missed_fillup')!)
    fireEvent.change(control(field)!, { target: { value } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.missedFillupHasChargeDetails')).toBeInTheDocument()
    expect(posted()).toBe(false)
  })

  it('a missed charge with fuel in it is stopped and says why', async () => {
    await open(rangeExtender)
    fireEvent.click(control('missed_charge')!)
    fireEvent.change(control('liters')!, { target: { value: '30' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.missedChargeHasFuel')).toBeInTheDocument()
    expect(posted()).toBe(false)
  })

  // The vehicle decides what the box means (a pure EV only misses a charge), so it waits for it.
  it('the missed box waits for the vehicle to load', async () => {
    const waiting: Array<(value: { data: TestVehicle }) => void> = []
    mockedApiGet.mockImplementation((url: string) => {
      if (String(url).includes('/fuel')) return Promise.resolve({ data: { records: [] } })
      return new Promise((resolve) => { waiting.push(resolve) })
    })
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('missed_fillup')).not.toBeNull())
    expect(control('missed_fillup')!.disabled).toBe(true)
    for (const resolve of waiting) resolve({ data: rangeExtender })
    await waitFor(() => expect(control('missed_charge')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
    fireEvent.click(control('missed_fillup')!)

    expect(reads(await sent())).toEqual(fillUp('gasoline'))
  })

  it('keeps the one box on a vehicle with one kind of energy, or one that cannot plug in', async () => {
    for (const vehicle of [
      mockVehicle({ fuel_type: 'gasoline' }),
      mockVehicle({ fuel_type: 'hybrid' }),
      mockVehicle({ fuel_type: 'hybrid', fuel_type_secondary: 'electric' }),
    ]) {
      mockGets(vehicle)
      render(<FuelRecordForm {...DEFAULT_PROPS} />)
      // A hybrid shows kWh and no octane, so each waits on the box its own load brings.
      await waitFor(() => expect(control(vehicle.fuel_type === 'gasoline' ? 'octane' : 'kwh')).not.toBeNull())
      expect(control('missed_fillup')).not.toBeNull()
      expect(control('missed_charge')).toBeNull()
      cleanup()
    }

    mockGets(mockVehicle({ fuel_type: 'electric' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('kwh')).not.toBeNull())
    expect(control('missed_fillup')).not.toBeNull()
    expect(control('missed_charge')).toBeNull()
  })

  it('an edit shows each stored missed entry as the server reads it', async () => {
    const asCharge = [
      { fuel_type_used: 'electric' },
      { price_basis: 'per_kwh' },
      { soc_end_pct: '80.0' },
    ]
    const asFillUp = [{}, { fuel_type_used: 'electric', liters: '12.000' }]
    for (const [stored, isCharge] of [...asCharge.map((s) => [s, true] as const), ...asFillUp.map((s) => [s, false] as const)]) {
      await edit({ missed_fillup: true, ...stored })
      expect([control('missed_fillup')!.checked, control('missed_charge')!.checked]).toEqual([!isCharge, isCharge])
      cleanup()
    }
  })

  it('an edit that turns a stored missed charge into a fill-up sends a fill-up', async () => {
    await edit({ missed_fillup: true, fuel_type_used: 'electric', price_basis: 'per_kwh' })
    fireEvent.click(control('missed_fillup')!)

    expect(reads(await put())).toEqual(fillUp('gasoline'))
  })
})

// The server's fill-up rule, said before a new record is sent. Mutant: drop
// the check in onSubmit and the save goes out (and comes back as a 422).
describe('FuelRecordForm: a new fill-up needs a reading and an amount', () => {
  const open = async (vehicle: TestVehicle = mockVehicle()): Promise<void> => {
    mockGets(vehicle)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    await waitFor(() => expect(control('liters')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
  }
  const posted = (): boolean => mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))

  it('says so when there is no reading', async () => {
    await open()
    fireEvent.change(control('cost')!, { target: { value: '42.00' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.needsReading')).toBeInTheDocument()
    expect(posted()).toBe(false)
  })

  it('says so when there is no amount', async () => {
    await open()
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.needsAmount')).toBeInTheDocument()
    expect(posted()).toBe(false)
  })

  it('lets a missed fill-up go without an amount', async () => {
    await open()
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
    fireEvent.click(control('missed_fillup')!)
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(posted()).toBe(true))
  })

  // #337: only a full tank needs a reading. A partial's fuel counts toward the
  // next full tank by date.
  it('sends a partial fill-up with no reading', async () => {
    await open()
    fireEvent.click(control('is_full_tank')!)
    fireEvent.change(control('liters')!, { target: { value: '26.23' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(posted()).toBe(true))
    const sent = mockedApiPost.mock.calls.find((c) => String(c[0]).endsWith('/fuel'))![1]
    expect(sent.is_full_tank).toBe(false)
    expect(sent.odometer_km ?? null).toBeNull()
  })

  it('offers Full Tank on a range-extender EV, not on a pure one', async () => {
    await open(mockVehicle({ fuel_type: 'electric', fuel_type_secondary: 'gasoline' }))
    expect(control('is_full_tank')).not.toBeNull()
    cleanup()

    mockGets(mockVehicle({ fuel_type: 'electric' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('kwh')).not.toBeNull())
    expect(control('is_full_tank')).toBeNull()
  })

  it('lets a propane tank refill go without a reading', async () => {
    await open(mockVehicle({ fuel_type: 'propane_lpg' }))
    await waitFor(() => expect(control('propane_liters')).not.toBeNull())
    fireEvent.change(control('propane_liters')!, { target: { value: '35.7' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(posted()).toBe(true))
  })

  it('leaves an edit to the server, which only holds an old record to it when the reading or amount changes', async () => {
    mockGets(mockVehicle())
    const legacy = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', notes: 'old' }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={legacy as never} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
  })

  it('saves an edit on an hours-only machine whose stored reading is past the old client cap', async () => {
    // An imported 12,345,678 km is inside the server's bound, but the hidden odometer box
    // held it against the old 9,999,999 cap and blocked the save with nothing marked.
    mockGets(mockVehicle({ usage_unit: 'hours' } as Partial<TestVehicle>))
    const imported = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 12345678, engine_hours: 120 }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={imported as never} />)
    await waitFor(() => expect(control('engine_hours')).not.toBeNull())
    expect(control('odometer_km')).toBeNull()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut.mock.calls[0][1]).toMatchObject({ odometer_km: 12345678 })
  })

  // The 422 list was static, so a hidden box "took" the error and nothing showed.
  const hiddenOdometer422 = (type: string, msg: string, ctx?: Record<string, unknown>) => ({
    isAxiosError: true,
    message: 'Request failed with status code 422',
    response: { status: 422, data: { error: true, message: 'Validation error', details: [{ type, loc: ['body', 'odometer_km'], msg, ctx }] } },
  })
  const editHoursOnly = async (): Promise<void> => {
    mockGets(mockVehicle({ usage_unit: 'hours' } as Partial<TestVehicle>))
    const imported = { id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 12345678, engine_hours: 120 }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={imported as never} />)
    await waitFor(() => expect(control('engine_hours')).not.toBeNull())
    expect(control('odometer_km')).toBeNull()
    fireEvent.submit(drawerForm())
  }

  it('a server rule on a field the vehicle hides goes to the banner in its own words', async () => {
    mockedApiPut.mockRejectedValueOnce(hiddenOdometer422('value_error', 'Value error, That reading is lower than the last one'))
    await editHoursOnly()

    // A rule's own words are the whole banner, with no "Failed to" in front.
    expect(await screen.findByText('That reading is lower than the last one')).toBeInTheDocument()
    expect(mockedApiPut).toHaveBeenCalled()
  })

  it('a server bound on a field the vehicle hides still shows the banner', async () => {
    mockedApiPut.mockRejectedValueOnce(
      hiddenOdometer422('less_than_equal', 'Input should be less than or equal to 99999999.99', { le: 99999999.99 })
    )
    await editHoursOnly()

    await waitFor(() => expect(banner()).not.toBeNull())
    expect(banner()).toHaveTextContent('Please check your input.')
  })
})

// More details closes by default and unmounts its fields, but they stay
// registered: an error on one used to land on a field nobody could see.
describe('FuelRecordForm: an error on a More details field opens the panel', () => {
  const toggle = (): HTMLElement => screen.getByRole('button', { name: /fuel\.moreDetails/ })

  it('a server 422 on a closed panel field opens it and shows the message', async () => {
    mockGets(mockVehicle())
    mockedApiPost.mockRejectedValueOnce(validationError({ obc_avg_speed_kmh: 'Too fast for a fill-up' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    expect(toggle()).toHaveAttribute('aria-expanded', 'false')
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(control('obc_avg_speed_kmh-error')).not.toBeNull())
    expect(control('obc_avg_speed_kmh-error')).toHaveTextContent('Too fast for a fill-up')
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
  })

  it('the client check on a closed panel field opens it, shows the message and names no field by code', async () => {
    i18nMock.interpolate = true
    mockGets(mockVehicle())
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.click(toggle())
    fireEvent.change(control('obc_trip_duration_s')!, { target: { value: '36000001' } })
    fireEvent.click(toggle())
    expect(control('obc_trip_duration_s')).toBeNull()
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(control('obc_trip_duration_s-error')).not.toBeNull())
    expect(control('obc_trip_duration_s-error')).toHaveTextContent('common:httpError.bound.atMost')
    expect(mockedApiPost).not.toHaveBeenCalled()
    expect(screen.getByText(/^common:httpError\.actionFailedCheckInput /)).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('obc_trip_duration_s')
  })
})

// The station box is a custom autocomplete, not a Field, so a name over the cap
// used to stop the save with nothing marked anywhere.
describe('FuelRecordForm: a station name over the cap', () => {
  const toggle = (): HTMLElement => screen.getByRole('button', { name: /fuel\.moreDetails/ })

  it('shows its error under the station box, marks the box and posts nothing', async () => {
    mockGets(mockVehicle())
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.click(toggle())
    fireEvent.change(control('station_name_freetext')!, { target: { value: 'x'.repeat(151) } })
    fireEvent.click(toggle())
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(control('station_name_freetext-error')).not.toBeNull())
    expect(control('station_name_freetext-error')).toHaveTextContent('common:validation.fuel.stationNameTooLong')
    expect(control('station_name_freetext')).toHaveAttribute('aria-invalid', 'true')
    expect(control('station_name_freetext')?.getAttribute('aria-describedby')).toContain('station_name_freetext-error')
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('150 characters is still a station name', async () => {
    mockGets(mockVehicle())
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('octane')).not.toBeNull())
    fireEvent.click(toggle())
    fireEvent.change(control('station_name_freetext')!, { target: { value: 'x'.repeat(150) } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
    expect(control('station_name_freetext-error')).toBeNull()
  })
})

// A receipt draft used to land every number it had, shown or not, so an EV got
// litres and a bad one blocked the save from a field nobody could see.
describe('FuelRecordForm: a receipt draft lands only in the fields the vehicle shows', () => {
  function mockReceipt(vehicle: TestVehicle, draft: Record<string, unknown>): void {
    mockedApiGet.mockImplementation((url: string) => {
      if (String(url).includes('/settings/public')) {
        return Promise.resolve({ data: { settings: [{ key: 'llm_receipt_parse_enabled', value: 'true' }] } })
      }
      if (String(url).includes('/fuel')) return Promise.resolve({ data: { records: [] } })
      return Promise.resolve({ data: vehicle })
    })
    mockedApiPost.mockImplementation((url: string) =>
      Promise.resolve({ data: String(url).includes('parse-receipt') ? { draft, source: 'llm' } : {} })
    )
  }
  const saved = (): Record<string, unknown> | undefined =>
    mockedApiPost.mock.calls.find(([url]) => !String(url).includes('parse-receipt'))?.[1] as
      | Record<string, unknown>
      | undefined

  afterEach(() => mockedApiPost.mockReset().mockResolvedValue({ data: {} }))

  it.each([
    ['litres on an EV', mockVehicle({ fuel_type: 'electric' }), { liters: 12345, kwh: 40, cost: 20 }, 'liters'],
    ['kWh on a petrol car', mockVehicle(), { liters: 40, kwh: 999999, cost: 60 }, 'kwh'],
    ['an odometer on an hours-only machine', mockVehicle({ usage_unit: 'hours' } as Partial<TestVehicle>), { odometer_km: 99999999, liters: 40 }, 'odometer_km'],
  ])('%s stays out of the form and the save', async (_name, vehicle, draft, hidden) => {
    mockReceipt(vehicle, draft)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('receipt_text')).not.toBeNull())
    fireEvent.change(control('receipt_text')!, { target: { value: 'a receipt' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    expect(control(hidden)).toBeNull()
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(saved()).toBeDefined())
    expect(saved()?.[hidden]).toBeUndefined()
  })

  // The fields follow both fuels, so the receipt gate above follows them too.
  const acceptReceipt = async (vehicle: TestVehicle, draft: Record<string, unknown>): Promise<void> => {
    mockReceipt(vehicle, draft)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('receipt_text')).not.toBeNull())
    fireEvent.change(control('receipt_text')!, { target: { value: 'a receipt' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
  }

  it('a range-extender EV shows litres and kWh, and saves both from a receipt', async () => {
    // Primary electric, secondary petrol (an i3 REx): litres used to be hidden, so the petrol never landed.
    await acceptReceipt(mockVehicle({ fuel_type: 'electric', fuel_type_secondary: 'gasoline' }), { liters: 30, kwh: 12, cost: 50 })
    expect(control('liters')).not.toBeNull()
    expect(control('kwh')).not.toBeNull()
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(saved()).toBeDefined())
    expect(saved()).toMatchObject({ liters: 30, kwh: 12 })
  })

  it('a petrol plug-in with electric as its second fuel shows kWh and saves it from a receipt', async () => {
    await acceptReceipt(mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'electric' }), { kwh: 12, cost: 5 })
    expect(control('kwh')).not.toBeNull()
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(saved()).toBeDefined())
    expect(saved()).toMatchObject({ kwh: 12 })
  })

  it('a petrol car with no second fuel still hides kWh', async () => {
    await acceptReceipt(mockVehicle({ fuel_type: 'gasoline' }), { liters: 40, kwh: 12, cost: 60 })
    // The receipt waits for the vehicle, so once its litres land the kWh box has had its say.
    await waitFor(() => expect((control('liters') as HTMLInputElement).value).toBe('40'))
    expect(control('kwh')).toBeNull()
  })
})

// The form used to put the car's own fuel on every new fill-up, so a range-extender's
// petrol saved as electric and a petrol plug-in's charge as gasoline. On a car that
// fills and plugs in, Fuel dispensed now follows what was filled until someone picks one.
describe("FuelRecordForm: a plug-in fill-up's fuel follows what was filled", () => {
  const rangeExtender = mockVehicle({ fuel_type: 'electric', fuel_type_secondary: 'gasoline' })
  const plugInWithPetrol = mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'electric' })
  type Last = Record<string, unknown> | undefined
  // The vehicle GET drives the boxes; the fill-up list hands back the last fill-up, now or when
  // released; the settings switch the receipt box on.
  // The promise the form's prefill hangs its callback on, so a test can wait for that callback.
  let lastFillUpGet: Promise<unknown> = Promise.resolve()
  const mockFuelGets = (vehicle: TestVehicle | Error, last?: Last, held?: Promise<void>): void => {
    mockedApiGet.mockImplementation((url: string) => {
      if (String(url).includes('/settings/public')) {
        return Promise.resolve({ data: { settings: [{ key: 'llm_receipt_parse_enabled', value: 'true' }] } })
      }
      if (String(url).includes('/fuel')) {
        const list = (async () => {
          if (held) await held
          return { data: { records: last ? [last] : [] } }
        })()
        if (String(url).endsWith('/fuel')) lastFillUpGet = list
        return list
      }
      if (vehicle instanceof Error) return Promise.reject(vehicle)
      return Promise.resolve({ data: vehicle })
    })
  }
  // The form's callback was queued on that promise first, so it has run once this returns.
  const prefilled = async (release?: () => void): Promise<void> => {
    await act(async () => {
      release?.()
      await lastFillUpGet
    })
  }
  const open = async (vehicle: TestVehicle, last?: Last, held?: Promise<void>): Promise<void> => {
    mockFuelGets(vehicle, last, held)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('kwh')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
  }
  const type = (id: string, value: string): void => {
    fireEvent.change(control(id)!, { target: { value } })
  }
  const saved = (): Record<string, unknown> | undefined =>
    mockedApiPost.mock.calls.find(([url]) => String(url).endsWith('/fuel'))?.[1] as Record<string, unknown> | undefined
  const sent = async (): Promise<Record<string, unknown>> => {
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(saved()).toBeDefined())
    return saved()!
  }
  const selected = (): string => (control('fuel_type_used') as unknown as HTMLSelectElement).value
  const lastPetrol = { octane: 95, octane_scale: 'RON' }

  afterEach(() => mockedApiPost.mockReset().mockResolvedValue({ data: {} }))

  it('litres on a range-extender EV are its petrol', async () => {
    await open(rangeExtender)
    type('liters', '30')

    await waitFor(() => expect(selected()).toBe('gasoline'))
    expect(control('octane')).not.toBeNull()
    expect((await sent()).fuel_type_used).toBe('gasoline')
  })

  it('kWh alone on a petrol plug-in is a charge', async () => {
    await open(plugInWithPetrol)
    type('kwh', '20')

    await waitFor(() => expect(selected()).toBe('electric'))
    expect((await sent()).fuel_type_used).toBe('electric')
  })

  it('litres beside kWh read as the petrol', async () => {
    await open(rangeExtender)
    type('liters', '10')
    type('kwh', '5')

    expect((await sent()).fuel_type_used).toBe('gasoline')
  })

  it("a range-extender's charge doesn't carry the last fill-up's octane", async () => {
    await open(rangeExtender, lastPetrol)
    type('kwh', '20')

    const body = await sent()
    expect([body.fuel_type_used, body.octane, body.octane_scale]).toEqual(['electric', null, null])
  })

  it('nor when the last fill-up arrives after the kWh', async () => {
    let release = (): void => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    await open(rangeExtender, lastPetrol, held)
    type('kwh', '20')
    await prefilled(release)

    const body = await sent()
    expect([body.octane, body.octane_scale]).toEqual([null, null])
  })

  it('an octane typed before the kWh goes with the petrol', async () => {
    await open(plugInWithPetrol)
    type('octane', '91')
    type('kwh', '20')

    const body = await sent()
    expect([body.fuel_type_used, body.octane]).toEqual(['electric', null])
  })

  it("a hidden octane that's out of range doesn't block the charge", async () => {
    await open(plugInWithPetrol)
    type('octane', '999')
    type('kwh', '20')

    const body = await sent()
    expect([body.fuel_type_used, body.octane]).toEqual(['electric', null])
  })

  it('a car saved with capitalised fuels still follows', async () => {
    await open(mockVehicle({ fuel_type: 'Electric', fuel_type_secondary: 'Gasoline' }))
    await waitFor(() => expect(selected()).toBe('electric'))
    type('liters', '30')

    await waitFor(() => expect(selected()).toBe('gasoline'))
    expect((await sent()).fuel_type_used).toBe('gasoline')
  })

  it("an octane kept while the fuel followed doesn't go out with a fuel picked by hand", async () => {
    await open(rangeExtender)
    type('liters', '30')
    await waitFor(() => expect(control('octane')).not.toBeNull())
    type('octane', '95')
    type('liters', '')
    type('kwh', '20')
    await waitFor(() => expect(selected()).toBe('electric'))
    type('fuel_type_used', 'diesel')

    const body = await sent()
    expect([body.fuel_type_used, body.octane, body.octane_scale]).toEqual(['diesel', null, null])
  })

  it('nor a bad one on a missed fill-up while the fuel says electric', async () => {
    await open(plugInWithPetrol)
    type('liters', '30')
    await waitFor(() => expect(control('octane')).not.toBeNull())
    type('octane', '999')
    type('liters', '')
    type('kwh', '20')
    await waitFor(() => expect(selected()).toBe('electric'))
    fireEvent.click(control('missed_fillup')!)
    type('kwh', '')

    const body = await sent()
    expect([body.fuel_type_used, body.missed_fillup, body.octane]).toEqual(['gasoline', true, null])
  })

  it('clearing the litres and typing them again keeps the octane', async () => {
    await open(rangeExtender, lastPetrol)
    type('liters', '30')
    await waitFor(() => expect((control('octane') as HTMLInputElement).value).toBe('95'))
    type('liters', '')
    await waitFor(() => expect(selected()).toBe('electric'))
    type('liters', '30')

    await waitFor(() => expect((control('octane') as HTMLInputElement | null)?.value).toBe('95'))
    const body = await sent()
    expect([body.fuel_type_used, body.octane, body.octane_scale]).toEqual(['gasoline', 95, 'RON'])
  })

  it('a ticked missed fill-up keeps the octane box while kWh is typed', async () => {
    await open(plugInWithPetrol)
    type('octane', '91')
    fireEvent.click(control('missed_fillup')!)
    type('kwh', '5')

    expect((control('octane') as HTMLInputElement | null)?.value).toBe('91')
  })

  it('a cleared amount goes back to the car’s own fuel', async () => {
    await open(rangeExtender)
    type('liters', '30')
    await waitFor(() => expect(selected()).toBe('gasoline'))
    type('liters', '')

    await waitFor(() => expect(selected()).toBe('electric'))
  })

  it('a fuel picked by hand stands', async () => {
    await open(rangeExtender)
    type('liters', '30')
    fireEvent.change(control('fuel_type_used')!, { target: { value: 'electric' } })
    type('liters', '35')

    expect((await sent()).fuel_type_used).toBe('electric')
  })

  it("a receipt's fuel stands", async () => {
    mockFuelGets(rangeExtender)
    mockedApiPost.mockImplementation((url: string) =>
      Promise.resolve({ data: String(url).includes('parse-receipt') ? { draft: { fuel_type_used: 'electric', liters: 30, cost: 50 }, source: 'llm' } : {} })
    )
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('receipt_text')).not.toBeNull())
    type('receipt_text', 'a receipt')
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    await waitFor(() => expect(control('kwh')).not.toBeNull())
    type('date', '2026-03-01')
    type('odometer_km', '72420')

    expect((await sent()).fuel_type_used).toBe('electric')
  })

  it('a flex-fuel car keeps its pick', async () => {
    mockFuelGets(mockVehicle({ fuel_type: 'gasoline', fuel_type_secondary: 'e85' }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('fuel_type_used')).not.toBeNull())
    fireEvent.change(control('fuel_type_used')!, { target: { value: 'e85' } })
    fillReadingAndAmount()

    expect((await sent()).fuel_type_used).toBe('e85')
  })

  it("a second fuel the app doesn't know leaves the fuel alone", async () => {
    await open(mockVehicle({ fuel_type: 'electric', fuel_type_secondary: 'kerosene' }))
    type('liters', '30')

    expect((await sent()).fuel_type_used).toBe('electric')
  })

  it("a plain hybrid that lists electric doesn't follow the kWh", async () => {
    await open(mockVehicle({ fuel_type: 'hybrid', fuel_type_secondary: 'electric' }))
    type('kwh', '5')

    expect((await sent()).fuel_type_used).toBe('hybrid')
  })

  it('a petrol car whose vehicle GET failed still sends its octane', async () => {
    mockFuelGets(new Error('offline'), lastPetrol)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(control('liters')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fillReadingAndAmount()
    await prefilled()

    const body = await sent()
    expect([body.octane, body.octane_scale]).toEqual([95, 'RON'])
  })

  describe('an edit', () => {
    const edit = async (stored: Record<string, unknown>, vehicle: TestVehicle): Promise<Record<string, unknown>> => {
      mockFuelGets(vehicle)
      render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 9, vin: DEFAULT_PROPS.vin, date: '2026-01-05', odometer_km: 72420, is_full_tank: true, ...stored } as never} />)
      await waitFor(() => expect(control('kwh')).not.toBeNull())
      type('notes', 'checked')
      fireEvent.submit(drawerForm())
      await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
      return mockedApiPut.mock.calls[0][1]
    }

    it("doesn't follow the amount", async () => {
      expect((await edit({ liters: '30.000', fuel_type_used: 'electric' }, rangeExtender)).fuel_type_used).toBe('electric')
    })

    it('keeps a stored grade its box hides', async () => {
      expect((await edit({ kwh: '20.000', fuel_type_used: 'electric', octane: 95 }, plugInWithPetrol)).octane).toBe(95)
    })
  })
})
