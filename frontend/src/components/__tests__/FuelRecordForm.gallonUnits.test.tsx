/**
 * Defect L1 at the fuel form's write boundary.
 *
 * The form's volume and its price are ONE decision. `cost` is computed in
 * display units (`volume x price`), so the two conversions have to use the same
 * gallon or the stored row no longer reconciles to the receipt the user was
 * looking at. Before this change they did not: `toCanonicalLiters` went through
 * `UnitConverter`'s instance-wide factor while `priceToCanonical` used a
 * hardcoded US gallon.
 *
 * Every test here used to pin the INSTANCE gallon standard to a flavour
 * DIFFERENT from the user's resolved one: phase 1 gave accounts a per-user
 * `resolved_units`, and swapping in "the dynamic converter" would have left a
 * `gal_uk` user on a US-default instance exactly as broken as before. That
 * instance gallon and the converter are deleted now, so the user's set is the
 * only gallon the form can read and there's nothing left to pin.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor, fireEvent } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { IMPERIAL_UNITS, METRIC_UNITS, UK_IMPERIAL_UNITS } from '../../__tests__/factories'
import { UnitFormatter } from '../../utils/units'
import FuelRecordForm from '../FuelRecordForm'
import type { Vehicle } from '../../types/vehicle'
import { fillReadingAndAmount } from '../../__tests__/fuelForm'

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

const unitPrefMock = vi.hoisted(() => ({
  system: 'imperial' as 'metric' | 'imperial',
  showBoth: false,
  units: null as null | import('@/types/units').UnitSet,
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { IMPERIAL_UNITS: IMP, METRIC_UNITS } = await import('@/__tests__/factories')
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({
    system: unitPrefMock.system,
    showBoth: unitPrefMock.showBoth,
    units: unitPrefMock.units ?? (unitPrefMock.system === 'imperial' ? IMP : METRIC_UNITS),
  })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))

// LOCAL i18n mock that RETAINS the interpolated unit. The global setup.ts mock
// is `t: (key) => key`, which discards it, so a label test against it renders
// the same string whether the unit is right, wrong, or missing entirely.
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { unit?: string }) => (options?.unit ? `${key} (${options.unit})` : key),
    i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
  }),
  Trans: ({ children }: { children: React.ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

const VIN = 'TEST12345678901234'
const DEFAULT_PROPS = { vin: VIN, onClose: vi.fn(), onSuccess: vi.fn() }

const vehicle = { vin: VIN, nickname: 'Test Car', vehicle_type: 'Car', year: 2024, make: 'Toyota', model: 'Camry', created_at: '2024-01-15T00:00:00Z', archived_visible: true, fuel_type: 'gasoline' } as Vehicle
/** The same vehicle on propane, which is what makes the `propane_liters` field render. */
const propaneVehicle = { ...vehicle, fuel_type: 'propane_lpg' } as Vehicle

const field = (id: string): HTMLInputElement => document.getElementById(id) as HTMLInputElement
/**
 * Let the effects of the render that showed a box run. waitFor can see the box before
 * them, and the auto total's handler still holds the pre-load vehicle until they do.
 * React's scheduler queues them with setImmediate, so one more setImmediate runs after.
 */
const settle = (): Promise<void> => act(async () => { await new Promise<void>((resolve) => setImmediate(resolve)) })

/**
 * The body of the CREATE call, found by URL.
 *
 * Not `calls[0]`: the receipt flow posts to `parse-receipt` first, and indexing
 * blindly would assert against the wrong request.
 */
function postedPayload(): Record<string, unknown> {
  const call = mockedApiPost.mock.calls.find(
    (c) => typeof c[0] === 'string' && c[0].endsWith('/fuel')
  )
  expect(call, 'no create POST was made').toBeDefined()
  return call![1] as Record<string, unknown>
}

/** Enter a full-tank fill of `volume` at `price`, in the client's own units. */
function enterFill(volume: string, price: string): void {
  fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
  fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
  fireEvent.change(field('liters'), { target: { value: volume } })
  fireEvent.change(field('price_per_unit'), { target: { value: price } })
}

/** The receipt draft the backend hands back, or null to disable the panel. */
const receipt = { draft: null as Record<string, unknown> | null }

beforeEach(() => {
  vi.clearAllMocks()
  // A fake-timer test that failed part way can't leave its clock behind.
  vi.useRealTimers()
  // Discriminated by URL: the form fetches the vehicle AND /settings/public
  // (which is what gates the receipt panel), and posts to two endpoints.
  mockedApiGet.mockImplementation((url: string) =>
    url.includes('/settings/public')
      ? Promise.resolve({
          data: {
            settings: [
              { key: 'llm_receipt_parse_enabled', value: receipt.draft ? 'true' : 'false' },
            ],
          },
        })
      : Promise.resolve({ data: vehicle })
  )
  mockedApiPost.mockImplementation((url: string) =>
    url.includes('parse-receipt')
      ? Promise.resolve({ data: { draft: receipt.draft, source: 'llm' } })
      : Promise.resolve({ data: {} })
  )
  receipt.draft = null
  mockedApiPut.mockResolvedValue({ data: {} })
  unitPrefMock.system = 'imperial'
  unitPrefMock.units = null
  localStorage.removeItem('fuel_form:more_details_expanded')
})

describe('FuelRecordForm — the gallon comes from the user, not the instance', () => {
  it('CREATE: a gal_uk user stores BOTH halves on the imperial gallon', async () => {
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    enterFill('10', '6')
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
    const payload = postedPayload()
    // 10 x 4.54609 = 45.4609 -> 45.461 at the schema's three decimal places.
    expect(payload.liters).toBe(45.461)
    // 6 / 4.54609 = 1.31981548979. The shipped bug divided by the US gallon,
    // 6 / 3.785411784 = 1.585, 20.1 percent high, against a volume converted
    // on the OTHER gallon.
    expect(payload.price_per_unit).toBe(1.31981548979)
  })

  it('CREATE: a gal_us user stores BOTH halves on the US gallon', async () => {
    unitPrefMock.units = IMPERIAL_UNITS

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    enterFill('10', '6')
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
    const payload = postedPayload()
    expect(payload.liters).toBe(37.854)
    expect(payload.price_per_unit).toBe(1.58503231415)
  })

  it('★ the payload RECONCILES: price x volume equals the gross cost the user saw', async () => {
    // This is what "atomically" buys, and what a half-migration destroys. The
    // form computes cost in DISPLAY units, so price x volume comes back to the
    // gross total only when both conversions used the same gallon. Convert one
    // half and not the other and this ratio lands on 4.54609 / 3.785411784.
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    enterFill('10', '6')
    await waitFor(() => expect(field('cost').value).toBe('60.00'))
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
    const payload = postedPayload()
    expect(payload.cost).toBe(60)
    const ratio = (payload.price_per_unit as number) * (payload.liters as number) / (payload.cost as number)
    expect(ratio).toBeCloseTo(1, 4)
    // And explicitly NOT the mismatch signature, so a test that merely tolerates
    // a wide band cannot pass with the bug present.
    expect(Math.abs(ratio - 1.20095)).toBeGreaterThan(0.1)
  })

  /*
   * ★ THE OBLIGATION THESE TWO RECORDED IS NOW DISCHARGED, and the pair is kept
   * rather than collapsed because it is what says so.
   *
   * They replaced a single test called "saving it untouched changes neither
   * half", whose fixture was `liters: 45.461` and `price_per_unit:
   * 1.31981548979`. Those are `10 * 4.54609` and `6 / 4.54609`: hand-picked
   * values that are already exact round-trip fixed points, so the name claimed
   * a guarantee the body could not exercise. Re-fixtured to an ordinary stored
   * value, the old assertion failed with `expected 22.73 to be 22.712`, and the
   * case was renamed to assert the shift it had found:
   *
   *   volume  22.712 / 4.54609 = 4.9959... -> two display dp   -> 5.00
   *           5 * 4.54609      = 22.73045  -> 3 wire decimals  -> 22.73
   *   price   1.32 * 4.54609   = 6.00084   -> 3 display dp     -> 6.001
   *           6.001 / 4.54609  = 1.32003545904 at 12 significant digits
   *
   * Plan 3b task 7 put both fields on the origin-preserving protocol, so the
   * right-hand column is now what the form does NOT post. The first case
   * asserts that, and asserts the two shifted answers by name so it cannot pass
   * on a build where the conversion arithmetic quietly changed instead. The
   * second keeps a fixture that was ALREADY a fixed point, so the pair still
   * separates "the origin works" from "the arithmetic happens to agree".
   */
  it('★ EDIT: an ordinary gal_uk record no longer shifts onto the entry grid', async () => {
    unitPrefMock.units = UK_IMPERIAL_UNITS
    // ★ Named so the assertions below can say "this MOVED". Without that, the
    // two tests in this pair are distinguished only by their fixtures, and
    // swapping the fixtures leaves both green while they describe the same
    // case: a survivor found by mutating the test rather than the code.
    const STORED_LITERS = 22.712
    const STORED_PRICE = 1.32

    render(
      <FuelRecordForm
        {...DEFAULT_PROPS}
        record={{
          id: 9,
          vin: VIN,
          date: '2026-02-10',
          liters: STORED_LITERS,
          price_per_unit: STORED_PRICE,
          price_basis: 'per_volume',
          cost: 30.01,
        } as never}
      />
    )
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    // ★ The DISPLAY is still quantised onto the grid the input accepts, and
    // that is what makes the payload assertions below mean something: the
    // form is not posting the stored values because it never rounded them.
    expect(field('liters').value).toBe('5')
    expect(field('price_per_unit').value).toBe('6.001')

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    const payload = mockedApiPut.mock.calls[0][1] as Record<string, unknown>
    // The fixture is deliberately NOT on the entry grid, and both values stay
    // put anyway: the origin hands back what the field was seeded from.
    expect(payload.liters).toBe(STORED_LITERS)
    expect(payload.price_per_unit).toBe(STORED_PRICE)
    // And explicitly not the two answers the shipped path gave, named so this
    // case cannot pass on a build where the arithmetic moved instead.
    expect(payload.liters).not.toBe(22.73)
    expect(payload.price_per_unit).not.toBe(1.32003545904)
    // Cost is PRESERVED verbatim on an untouched submit, not recomputed: the form
    // deliberately keeps a stored total because a receipt may include unrelated items.
    // Pinned so nobody "fixes" it into a recomputation.
    expect(payload.cost).toBe(30.01)
  })

  it('EDIT: a gal_uk record already on the entry grid is a fixed point too', async () => {
    // The negative control. This fixture is what the OLD save produced, so the
    // naive reconversion gets it right on its own: it is the case the origin
    // cannot be credited for, kept so the case above is not the only evidence.
    unitPrefMock.units = UK_IMPERIAL_UNITS

    // ★ The other half of the pin: this fixture IS on the entry grid. Swapping
    // the two fixtures no longer flips either case, because both are now
    // preserved; what still separates them is the `not.toBe` pair above, which
    // names the answers only the OFF-grid fixture could have produced.
    const STORED_LITERS = 22.73
    const STORED_PRICE = 1.32003545904

    render(
      <FuelRecordForm
        {...DEFAULT_PROPS}
        record={{
          id: 9,
          vin: VIN,
          date: '2026-02-10',
          liters: STORED_LITERS,
          price_per_unit: STORED_PRICE,
          price_basis: 'per_volume',
          cost: 30.01,
        } as never}
      />
    )
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    expect(field('liters').value).toBe('5')
    expect(field('price_per_unit').value).toBe('6.001')

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    const payload = mockedApiPut.mock.calls[0][1] as Record<string, unknown>
    expect(payload.liters).toBe(STORED_LITERS)
    expect(payload.price_per_unit).toBe(STORED_PRICE)
    expect(payload.cost).toBe(30.01)
  })

  it('the price-basis labels name the units the conversion actually uses', async () => {
    // The `per_weight` denominator now reads `units.mass`, and `system` is
    // D8-collapsed from VOLUME, so a label keyed on it would say "kg" for a
    // user whose price converts to $/lb.
    unitPrefMock.units = { ...UK_IMPERIAL_UNITS, mass: 'lb' }

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    const options = Array.from(field('price_basis').querySelectorAll('option')).map((o) => o.textContent)
    expect(options).toContain('fuel.priceBasisPerVolume (gal (UK))')
    expect(options).toContain('fuel.priceBasisPerWeight (lb)')
    // The same set with kilograms flips only the mass label, proving the two
    // denominators are read independently rather than from one collapsed answer.
    expect(UnitFormatter.getMassUnit({ ...UK_IMPERIAL_UNITS, mass: 'kg' })).toBe('kg')
    expect(UnitFormatter.getVolumeUnit({ ...UK_IMPERIAL_UNITS, mass: 'kg' })).toBe('gal (UK)')
  })

  it('the price field\'s own denominator follows the basis, not the volume unit', async () => {
    // A litre user who prices by weight in pounds: `priceToDisplay` scales by
    // `units.mass`, so a label that keeps naming the volume unit claims $/L
    // over a $/lb number. That was pre-existing for `system`, and reading the
    // mass token independently is what made it reachable.
    unitPrefMock.system = 'metric'
    unitPrefMock.units = { ...UK_IMPERIAL_UNITS, volume: 'L', consumption: 'l_100km', mass: 'lb' }

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    const label = () => document.querySelector('label[for="price_per_unit"]')?.textContent

    fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
    await waitFor(() => expect(label()).toBe('fuel.pricePer L'))
    fireEvent.change(field('price_basis'), { target: { value: 'per_weight' } })
    await waitFor(() => expect(label()).toBe('fuel.pricePer lb'))
  })

  it('★ the RECEIPT path lands both halves in the client\'s gallon, and its payload reconciles', async () => {
    // ★ MEDIUM 2. `acceptReceiptDraft` seeds volume and price through its OWN
    // calls rather than the form's shared seed, which is the tell the ledger
    // names: the two mutations that revert one half of THIS path were the only
    // survivors of the reviewer's twenty. The code was right and the guard was
    // missing, so this drives the flow instead of unit-testing the helpers.
    //
    // The draft is canonical by contract: `receipt_parse_service.py:127` tells
    // the model to "Prefer metric: liters, odometer_km, price per liter".
    unitPrefMock.units = UK_IMPERIAL_UNITS
    receipt.draft = { liters: 45.4609, price_per_unit: 1.31981548979, cost: 60 }

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())

    fireEvent.change(field('receipt_text'), { target: { value: '10.00 gal at 6.00' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    const accept = await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' })
    fireEvent.click(accept)

    // 45.4609 L is 10.00 imperial gallons and 12.01 US ones; $1.31981548979/L
    // is $6.000 per imperial gallon and $4.996 per US one.
    await waitFor(() => expect(field('liters').value).toBe('10'))
    expect(field('price_per_unit').value).toBe('6.000')

    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(postedPayload().liters).toBeDefined())
    const payload = postedPayload()
    expect(payload.liters).toBe(45.461)
    expect(payload.price_per_unit).toBe(1.31981548979)
    const ratio =
      ((payload.price_per_unit as number) * (payload.liters as number)) / (payload.cost as number)
    expect(ratio).toBeCloseTo(1, 4)
  })

  it('★ an accepted receipt draft carries its ORIGIN, so an untouched save keeps it', async () => {
    // ★ The case above cannot see this: its draft is `45.4609` L, ten imperial
    // gallons exactly, so the display reconverts to itself and an accepted
    // draft with NO origin would post the same number. This draft is off the
    // grid, so only a fresh origin gets it back out intact. `acceptUnitField`
    // and `acceptPriceField` are the two calls under test; setting a value
    // without moving its origin is the defect they exist to prevent.
    unitPrefMock.units = UK_IMPERIAL_UNITS
    receipt.draft = { liters: 22.712, price_per_unit: 1.32, cost: 30.01 }

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    fireEvent.change(field('receipt_text'), { target: { value: '5.00 gal at 6.00' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))

    // 22.712 / 4.54609 = 4.9959... at two decimals is 5.00; 1.32 x 4.54609 =
    // 6.00084 at three is 6.001. Both are quantised, which is the point.
    await waitFor(() => expect(field('liters').value).toBe('5'))
    expect(field('price_per_unit').value).toBe('6.001')

    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(postedPayload().liters).toBeDefined())
    const payload = postedPayload()
    expect(payload.liters).toBe(22.712)
    expect(payload.price_per_unit).toBe(1.32)
    // The answers an origin-less accept would have posted.
    expect(payload.liters).not.toBe(22.73)
    expect(payload.price_per_unit).not.toBe(1.32003545904)
  })

  it('★ the PROPANE volume field on this form has an origin too', async () => {
    // ★ FOUND BY MUTATION, not by reading. Reverting `propane_liters` to a
    // straight reconversion killed NOTHING: `PropaneRecordForm` has its own
    // field of the same name and its own cases, and this form's second volume
    // field had no test at all. A fuel record on a propane vehicle renders it,
    // and its round trip is the same one `liters` has.
    unitPrefMock.units = UK_IMPERIAL_UNITS
    mockedApiGet.mockImplementation((url: string) =>
      url.includes('/settings/public')
        ? Promise.resolve({ data: { settings: [] } })
        : Promise.resolve({ data: propaneVehicle })
    )

    render(
      <FuelRecordForm
        {...DEFAULT_PROPS}
        record={{
          id: 22,
          vin: VIN,
          date: '2026-02-10',
          propane_liters: 22.712,
          price_per_unit: 1.32,
          price_basis: 'per_volume',
          cost: 30.01,
        } as never}
      />
    )
    await waitFor(() => expect(field('propane_liters')).not.toBeNull())
    // 22.712 / 4.54609 = 4.9959... at two decimals is 5.00.
    expect(field('propane_liters').value).toBe('5')

    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    const payload = mockedApiPut.mock.calls[0][1] as Record<string, unknown>
    expect(payload.propane_liters).toBe(22.712)
    expect(payload.propane_liters).not.toBe(22.73)
  })

  it('★ moving the price BASIS is an edit, even with the number untouched', async () => {
    // ★ The leg a quantity origin has no place for, driven through the control
    // that moves it. `price_basis` is a <select> on this form: switching
    // per_volume -> per_weight leaves 6.001 in the box and makes it $/lb.
    // Handing back the stored $/L would relabel a gallon price as a pound one.
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(
      <FuelRecordForm
        {...DEFAULT_PROPS}
        record={{
          id: 21,
          vin: VIN,
          date: '2026-02-10',
          liters: 22.712,
          price_per_unit: 1.32,
          price_basis: 'per_volume',
          cost: 30.01,
        } as never}
      />
    )
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    expect(field('price_per_unit').value).toBe('6.001')

    fireEvent.change(field('price_basis'), { target: { value: 'per_weight' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    const payload = mockedApiPut.mock.calls[0][1] as Record<string, unknown>
    // 6.001 / 0.45359237 = 13.2299403537 $/kg at 12 significant digits.
    expect(payload.price_basis).toBe('per_weight')
    expect(payload.price_per_unit).toBe(13.2299403537)
    expect(payload.price_per_unit).not.toBe(1.32)
    // The volume beside it did NOT move: only the field whose denominator
    // changed is treated as edited.
    expect(payload.liters).toBe(22.712)
  })
})

describe('FuelRecordForm: the price cap is in $/L or $/kg, as the basis select says', () => {
  // money-fits (audit §6): the API caps price_per_unit at UNIT_PRICE_MAX in
  // canonical units, and the old form capped the TYPED number at 999.99, so a
  // $/lb price that converts past the API's cap passed the form and came back
  // a 422. The schema now reads the basis off the same form.
  it('refuses a per-pound price that converts past the API max, and posts the same number per gallon', async () => {
    unitPrefMock.units = IMPERIAL_UNITS

    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('price_basis'), { target: { value: 'per_weight' } })
    // 453,592,370 $/lb is just over 1,000,000,000 $/kg.
    fireEvent.change(field('price_per_unit'), { target: { value: '453592370' } })
    // A missed fill-up needs no amount, and any amount at this price is a cost past the cap.
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.click(field('missed_fillup'))
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('common:validation.price.tooLarge')).toBeInTheDocument()
    expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(false)

    // The same characters per gallon are about 119,826,592 $/L: fine.
    fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload().price_basis).toBe('per_volume')
    expect(postedPayload().price_per_unit).toBeCloseTo(453_592_370 / 3.785411784, 2)
  })
})

// The basis select's per-kWh default never took: the vehicle loads after the select
// mounts, so an EV charge was saved as a per-volume price, divided by 3.785 for a
// gallon user. The basis now follows the boxes the vehicle shows until a pick or a
// price-bearing fill sets it.
describe('FuelRecordForm: the price basis follows the boxes the vehicle shows, a pick and a price-bearing fill', () => {
  const ev = { ...vehicle, fuel_type: 'electric' } as Vehicle
  const rex = { ...vehicle, fuel_type: 'electric', fuel_type_secondary: 'gasoline' } as Vehicle
  /** Serve `v` as the vehicle, after `gate` resolves when one is given. */
  function serveVehicle(v: Vehicle, gate?: Promise<void>): void {
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url.includes('/settings/public')) {
        return { data: { settings: [{ key: 'llm_receipt_parse_enabled', value: receipt.draft ? 'true' : 'false' }] } }
      }
      if (url === `/vehicles/${VIN}` && gate) await gate
      return { data: v }
    })
  }
  const priceLabel = (): string => document.querySelector('label[for="price_per_unit"]')?.textContent ?? ''

  it('a pure EV on a US-gallon account saves 0.35 per kWh', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(ev)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('kwh'), { target: { value: '40' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '0.35' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.35, kwh: 40 })
    expect(priceLabel()).toBe('fuel.pricePerKwh')
  })

  it('a range-extender receipt at $1.80/L saves per volume, under a per-gallon label', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    receipt.draft = { liters: 30, price_per_unit: 1.8, cost: 54 }
    serveVehicle(rex)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    fireEvent.change(field('receipt_text'), { target: { value: '30 L at 1.80' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    expect(priceLabel()).toBe(`fuel.pricePer ${UnitFormatter.getVolumeUnit(IMPERIAL_UNITS)}`)
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload().price_basis).toBe('per_volume')
    expect(postedPayload().price_per_unit).toBeCloseTo(1.8, 6)
  })

  it('keeps a basis the user picked before the vehicle loaded', async () => {
    let release = (): void => {}
    serveVehicle(ev, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('price_basis')).not.toBeNull())
    fireEvent.change(field('price_basis'), { target: { value: 'per_tank' } })
    release()
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    expect(field('price_basis').value).toBe('per_tank')
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '12' } })
    fillReadingAndAmount()
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload().price_basis).toBe('per_tank')
  })

  // On create the basis follows what's filled until the user picks one: litres mean per
  // volume, kWh alone means per kWh. Keyed on the vehicle, a REx petrol fill typed by
  // hand saved per kWh and a plug-in hybrid's charge saved per volume.
  const phev = { ...vehicle, fuel_type: 'plugin_hybrid' } as Vehicle
  const accounts = [
    ['litre', METRIC_UNITS],
    ['US gallon', IMPERIAL_UNITS],
    ['UK gallon', UK_IMPERIAL_UNITS],
  ] as const
  /** Create on `v`, fill `amounts` and `price` by hand, save, and hand back the payload. */
  async function fillByHand(
    v: Vehicle,
    amounts: Record<string, string>,
    price: string,
    basis?: string,
    after: Record<string, string> = {}
  ): Promise<Record<string, unknown>> {
    serveVehicle(v)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    await settle()
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    for (const [id, value] of Object.entries(amounts)) fireEvent.change(field(id), { target: { value } })
    fireEvent.change(field('price_per_unit'), { target: { value: price } })
    // Picked last, so the total has to follow the pick and not just the price.
    if (basis) fireEvent.change(field('price_basis'), { target: { value: basis } })
    for (const [id, value] of Object.entries(after)) fireEvent.change(field(id), { target: { value } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    return postedPayload()
  }

  // 30 L at $1.80/L, typed in each account's own units.
  it.each([
    [...accounts[0], '30', '1.80'],
    [...accounts[1], '7.925', '6.814'],
    [...accounts[2], '6.599', '8.183'],
  ] as const)('a range-extender petrol fill typed by hand saves per volume (%s account)', async (_name, units, liters, price) => {
    unitPrefMock.units = units
    const payload = await fillByHand(rex, { liters }, price)
    expect(payload.price_basis).toBe('per_volume')
    expect(payload.price_per_unit).toBeCloseTo(1.8, 3)
    expect(priceLabel()).not.toBe('fuel.pricePerKwh')
  })

  it.each(accounts)('a plug-in hybrid charge of 10 kWh at 0.15 saves per kWh (%s account)', async (_name, units) => {
    unitPrefMock.units = units
    const payload = await fillByHand(phev, { kwh: '10' }, '0.15')
    expect(payload).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.15, kwh: 10 })
    expect(priceLabel()).toBe('fuel.pricePerKwh')
  })

  it.each(accounts)('a pure EV charge still saves per kWh (%s account)', async (_name, units) => {
    unitPrefMock.units = units
    const payload = await fillByHand(ev, { kwh: '40' }, '0.35')
    expect(payload).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.35 })
  })

  it('the basis the user picks wins over what is filled', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(rex)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    fireEvent.change(field('price_basis'), { target: { value: 'per_tank' } })
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('liters'), { target: { value: '7.925' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '55' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: 'per_tank', price_per_unit: 55 })
  })

  /** Accept `draft` on `v` with its GET held or after load, and let it land. */
  async function acceptOn(v: Vehicle, box: string, draft: Record<string, unknown>, held: boolean, between?: () => void): Promise<void> {
    receipt.draft = draft
    let release = (): void => {}
    serveVehicle(v, held ? new Promise<void>((resolve) => { release = resolve }) : undefined)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    if (!held) await waitFor(() => expect(field(box)).not.toBeNull())
    fireEvent.change(field('receipt_text'), { target: { value: 'receipt' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    if (between) {
      await settle()
      between()
    }
    release()
    await waitFor(() => expect(field(box)).not.toBeNull())
    await settle()
  }

  // A receipt price is quoted per its basis, so it goes when the basis moves off it and stays gone.
  const pick = (basis: string) => (): void => { fireEvent.change(field('price_basis'), { target: { value: basis } }) }
  /** Save the form as it stands, with a date, and hand back the payload. */
  async function saveNew(): Promise<Record<string, unknown>> {
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    return postedPayload()
  }

  it.each([
    ['litre', METRIC_UNITS],
    ['US gallon', IMPERIAL_UNITS],
    ['UK gallon', UK_IMPERIAL_UNITS],
  ] as const)('a rebate typed while a per-litre receipt waits for a pure EV never totals its price (%s account)', async (_name, units) => {
    // The landing re-totalled 40 kWh at the per-gallon number before the price was cleared.
    unitPrefMock.units = units
    await acceptOn(ev, 'kwh', { odometer_km: 1000, kwh: 40, price_per_unit: 1.8, price_basis: 'per_volume', cost: 14 }, true, () => {
      fireEvent.change(field('rebate'), { target: { value: '1' } })
    })
    expect(field('price_basis').value).toBe('per_kwh')
    expect(field('price_per_unit').value).toBe('')
    expect(field('cost').value).toBe('14.00')
    const payload = await saveNew()
    expect(payload).toMatchObject({ price_basis: 'per_kwh', kwh: 40, cost: 14 })
    expect(payload.price_per_unit).toBeUndefined()
  })

  it('per kWh picked while a per-litre receipt waits for a pure EV leaves no gallon price', async () => {
    // It used to post the per-gallon 6.81 as dollars per kWh.
    unitPrefMock.units = IMPERIAL_UNITS
    await acceptOn(ev, 'kwh', { odometer_km: 1000, liters: 30, kwh: 40, price_per_unit: 1.8, price_basis: 'per_volume', cost: 14 }, true, pick('per_kwh'))
    expect(field('price_basis').value).toBe('per_kwh')
    expect(field('price_per_unit').value).toBe('')
    expect(field('cost').value).toBe('14.00')
    const payload = await saveNew()
    expect(payload).toMatchObject({ price_basis: 'per_kwh', kwh: 40, cost: 14 })
    expect(payload.price_per_unit).toBeUndefined()
  })

  it('per tank and back to per volume while a receipt waits for a pure EV leaves no price', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    await acceptOn(ev, 'kwh', { odometer_km: 1000, liters: 30, kwh: 40, price_per_unit: 1.8, price_basis: 'per_volume', cost: 14 }, true, () => {
      pick('per_tank')()
      pick('per_volume')()
    })
    expect(field('price_per_unit').value).toBe('')
    const payload = await saveNew()
    expect(payload).toMatchObject({ price_basis: 'per_kwh', cost: 14 })
    expect(payload.price_per_unit).toBeUndefined()
  })

  it('per tank picked while a receipt waits for a pure EV stays per tank', async () => {
    // The pick is the user's, so the load doesn't hand the basis to the fill rule.
    unitPrefMock.units = IMPERIAL_UNITS
    await acceptOn(ev, 'kwh', { odometer_km: 1000, liters: 30, kwh: 40, price_per_unit: 1.8, price_basis: 'per_volume', cost: 14 }, true, pick('per_tank'))
    expect(field('price_basis').value).toBe('per_tank')
    expect(field('price_per_unit').value).toBe('')
  })

  it('a plug-in hybrid receipt switched to per kWh after load drops its per-volume price', async () => {
    unitPrefMock.units = METRIC_UNITS
    await acceptOn(phev, 'kwh', { odometer_km: 1000, liters: 30, kwh: 10, price_per_unit: 1.8, price_basis: 'per_volume', cost: 54 }, false)
    expect(field('price_per_unit').value).toBe('1.800')
    pick('per_kwh')()
    expect(field('price_per_unit').value).toBe('')
    expect(field('cost').value).toBe('54.00')
    // Back to per volume, it stays gone.
    pick('per_volume')()
    expect(field('price_per_unit').value).toBe('')
    await settle()
  })

  it('a receipt price retyped before a switch stays', async () => {
    unitPrefMock.units = METRIC_UNITS
    await acceptOn(phev, 'kwh', { odometer_km: 1000, liters: 30, kwh: 10, price_per_unit: 1.8, price_basis: 'per_volume', cost: 54 }, false)
    fireEvent.change(field('price_per_unit'), { target: { value: '0.3' } })
    pick('per_kwh')()
    expect(field('price_per_unit').value).toBe('0.3')
  })

  it.each([true, false])('a per-volume receipt price on a pure EV is dropped (held: %s)', async (held) => {
    // A pure EV has no litres box, so the price is left for the per-kWh one; the cost stays.
    unitPrefMock.units = IMPERIAL_UNITS
    await acceptOn(ev, 'kwh', { odometer_km: 1000, liters: 30, kwh: 40, price_per_unit: 1.8, price_basis: 'per_volume', cost: 14 }, held)
    expect(field('price_per_unit').value).toBe('')
    expect(field('cost').value).toBe('14.00')
    expect(field('price_basis').value).toBe('per_kwh')
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: 'per_kwh', kwh: 40, cost: 14 })
    expect(postedPayload().price_per_unit).toBeUndefined()
  })

  it.each([true, false])('a per-kWh receipt on a petrol car lands per volume in the select, the label and the save (held: %s)', async (held) => {
    unitPrefMock.units = METRIC_UNITS
    await acceptOn(vehicle, 'octane', { odometer_km: 1000, kwh: 40, price_per_unit: 0.35, price_basis: 'per_kwh', cost: 14 }, held)
    expect(field('price_basis').value).toBe('per_volume')
    expect(priceLabel()).toBe(`fuel.pricePer ${UnitFormatter.getVolumeUnit(METRIC_UNITS)}`)
    expect(field('price_per_unit').value).toBe('')
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('liters'), { target: { value: '30' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: 'per_volume', liters: 30, cost: 14 })
  })

  /** Accept `draft` from the receipt panel on a pure EV, before or after it loads, and submit. */
  async function evReceiptSubmitted(draft: Record<string, unknown>, early: boolean): Promise<{ unmount: () => void }> {
    unitPrefMock.units = IMPERIAL_UNITS
    receipt.draft = draft
    let release = (): void => {}
    serveVehicle(ev, early ? new Promise<void>((resolve) => { release = resolve }) : undefined)
    const view = render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    if (!early) await waitFor(() => expect(field('kwh')).not.toBeNull())
    fireEvent.change(field('receipt_text'), { target: { value: 'charge' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    release()
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    await settle()
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.submit(drawerForm())
    return view
  }

  /** Accept `draft` from the receipt panel on a pure EV, before or after it loads, and save. */
  async function evReceipt(draft: Record<string, unknown>, early: boolean): Promise<Record<string, unknown>> {
    const view = await evReceiptSubmitted(draft, early)
    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    const payload = postedPayload()
    view.unmount()
    mockedApiPost.mockClear()
    return payload
  }

  it('a pure EV receipt accepted before the vehicle loads keeps its kWh', async () => {
    // Before load the form shows litres and no kWh box, so the kWh used to be dropped.
    const payload = await evReceipt({ odometer_km: 1000, kwh: 40, cost: 14 }, true)
    expect(payload).toMatchObject({ kwh: 40, price_basis: 'per_kwh', cost: 14, odometer_km: 1000 })
  })

  it.each([true, false])('a charge receipt saves its price per kWh as printed on a gallon account (before load: %s)', async (early) => {
    // The read says the price is per kWh, so no gallon division. It used to land per volume.
    const payload = await evReceipt({ odometer_km: 1000, kwh: 40, price_per_unit: 0.35, price_basis: 'per_kwh', cost: 14 }, early)
    expect(payload).toMatchObject({ kwh: 40, price_basis: 'per_kwh', price_per_unit: 0.35, cost: 14 })
  })

  it('a receipt with litres keeps its price per volume on a gallon account', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    receipt.draft = { odometer_km: 1000, liters: 30, kwh: 10, price_per_unit: 1.8, price_basis: 'per_volume', cost: 54 }
    serveVehicle(rex)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    fireEvent.change(field('receipt_text'), { target: { value: 'fill' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    await settle()
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload().price_basis).toBe('per_volume')
    expect(postedPayload().price_per_unit).toBeCloseTo(1.8, 3)
  })

  it('a receipt still fills the litres box when the vehicle GET fails', async () => {
    // A failed GET leaves the default layout, so the receipt mustn't wait for a load that never comes.
    unitPrefMock.units = METRIC_UNITS
    receipt.draft = { liters: 30, cost: 54 }
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url.includes('/settings/public')) return { data: { settings: [{ key: 'llm_receipt_parse_enabled', value: 'true' }] } }
      if (url === `/vehicles/${VIN}`) throw new Error('offline')
      return { data: { records: [] } }
    })
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    fireEvent.change(field('receipt_text'), { target: { value: '30 L' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    await waitFor(() => expect(field('liters').value).toBe('30'))
  })

  /** Accept a receipt (1000 km, 30 L) on a petrol car with its GET held, run `between`, then release. */
  async function heldReceipt(between: () => void, before?: () => void): Promise<void> {
    unitPrefMock.units = METRIC_UNITS
    receipt.draft ??= { odometer_km: 1000, liters: 30, cost: 54 }
    let release = (): void => {}
    serveVehicle(vehicle, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    before?.()
    fireEvent.change(field('receipt_text'), { target: { value: '30 L' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    between()
    release()
    // The octane box only shows once the petrol car has loaded.
    await waitFor(() => expect(field('octane')).not.toBeNull())
    await settle()
  }

  it('a receipt held for the vehicle leaves what the user typed after accepting', async () => {
    await heldReceipt(() => {
      fireEvent.change(field('odometer_km'), { target: { value: '1234' } })
      fireEvent.change(field('liters'), { target: { value: '31' } })
    })
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload()).toMatchObject({ odometer_km: 1234, liters: 31 })
  })

  it('a receipt held for the vehicle still replaces what was typed before accepting', async () => {
    // Same as accepting after load, where the receipt lands over the boxes.
    await heldReceipt(() => {}, () => fireEvent.change(field('odometer_km'), { target: { value: '999' } }))
    expect(field('odometer_km').value).toBe('1000')
    expect(field('liters').value).toBe('30')
  })

  it('a price typed while a receipt waits totals the litres that land', async () => {
    // It totalled the 25 L typed before the accept, and the receipt's 30 L then landed under it.
    await heldReceipt(
      () => fireEvent.change(field('price_per_unit'), { target: { value: '2' } }),
      () => fireEvent.change(field('liters'), { target: { value: '25' } })
    )
    expect(field('liters').value).toBe('30')
    expect(field('cost').value).toBe('60.00')
  })

  it.each([
    ['rebate', '1', '59.00'],
  ])('a %s typed while a receipt waits totals the litres that land', async (id, value, cost) => {
    await heldReceipt(
      () => fireEvent.change(field(id), { target: { value } }),
      () => {
        fireEvent.change(field('liters'), { target: { value: '25' } })
        fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
      }
    )
    expect(field('cost').value).toBe(cost)
  })

  it('a basis typed while a receipt waits totals the litres that land', async () => {
    // Per tank kept the total off, and per volume while it waits totals the 25 L, then the 30 L.
    await heldReceipt(
      () => fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } }),
      () => {
        fireEvent.change(field('price_basis'), { target: { value: 'per_tank' } })
        fireEvent.change(field('liters'), { target: { value: '25' } })
        fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
      }
    )
    expect(field('cost').value).toBe('60.00')
  })

  it('a cost typed by hand while a receipt waits stays when the litres land', async () => {
    await heldReceipt(() => {
      fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
      fireEvent.change(field('cost'), { target: { value: '70' } })
    })
    expect(field('liters').value).toBe('30')
    expect(field('cost').value).toBe('70')
  })

  it('a price typed after a hand-typed cost while a receipt waits totals the litres that land', async () => {
    // The price re-totalled over the 70 on the 25 L, and the typed cost then kept that 50.
    await heldReceipt(
      () => {
        fireEvent.change(field('cost'), { target: { value: '70' } })
        fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
      },
      () => fireEvent.change(field('liters'), { target: { value: '25' } })
    )
    expect(field('liters').value).toBe('30')
    expect(field('cost').value).toBe('60.00')
  })

  it('a price typed before the accept leaves the receipt total when the litres land', async () => {
    // An accept after load lands the receipt's total over the box and nothing re-totals it.
    await heldReceipt(() => {}, () => fireEvent.change(field('price_per_unit'), { target: { value: '2' } }))
    expect(field('liters').value).toBe('30')
    expect(field('cost').value).toBe('54.00')
  })

  it('a receipt fuel type accepted before the vehicle loads stays', async () => {
    // The vehicle GET used to put the primary fuel back over it.
    receipt.draft = { odometer_km: 1000, liters: 30, cost: 54, fuel_type_used: 'e85' }
    await heldReceipt(() => {})
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload().fuel_type_used).toBe('e85')
  })

  it('a per-tank basis labels the price box per tank', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(vehicle)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    fireEvent.change(field('price_basis'), { target: { value: 'per_tank' } })
    expect(priceLabel()).toBe('fuel.pricePerTank')
  })

  // Probe A: litres typed into the pre-load layout stay in the form after a pure EV loads
  // and its litres box goes away. They used to price the charge per volume and post beside it.
  /** Type `liters` into the pre-load litres box of a pure EV, then let it load. */
  async function evAfterLateLitres(liters: string): Promise<void> {
    unitPrefMock.units = IMPERIAL_UNITS
    let release = (): void => {}
    serveVehicle(ev, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('liters')).not.toBeNull())
    fireEvent.change(field('liters'), { target: { value: liters } })
    release()
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    await settle()
    expect(field('liters')).toBeNull()
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
  }
  const fuelPosted = (): boolean => mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))

  async function chargeAfterLateLitres(): Promise<Record<string, unknown>> {
    await evAfterLateLitres('7.925')
    fireEvent.change(field('kwh'), { target: { value: '40' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '0.35' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    return postedPayload()
  }

  it('litres typed before a pure EV loads do not price its charge per volume', async () => {
    // The total too: the hidden litres used to price it, 7.925 gal x 0.35 = 2.77 instead of 14.
    expect(await chargeAfterLateLitres()).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.35, kwh: 40, cost: 14 })
  })

  it('litres a pure EV no longer shows stay out of a new record', async () => {
    expect((await chargeAfterLateLitres()).liters).toBeUndefined()
  })

  it('a bad number left in the litres box a pure EV hides does not block the save', async () => {
    // The box is gone after load, so its error had nowhere to show and the save did nothing.
    await evAfterLateLitres('-5')
    fireEvent.change(field('kwh'), { target: { value: '40' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '0.35' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload()).toMatchObject({ kwh: 40, price_basis: 'per_kwh' })
    expect(postedPayload().liters).toBeUndefined()
  })

  it('litres a pure EV hides never count as the amount', async () => {
    // With no kWh, the hidden litres would have let the charge save with no amount at all.
    await evAfterLateLitres('7.925')
    fireEvent.change(field('price_per_unit'), { target: { value: '0.35' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText('fuel.needsAmount')).toBeInTheDocument()
    expect(fuelPosted()).toBe(false)
  })

  it('a 0 in the litres box of a range-extender charge still prices per kWh', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    const payload = await fillByHand(rex, { liters: '0', kwh: '10' }, '0.15')
    // The 0 used to be the amount the total was priced on, so the charge cost nothing.
    expect(payload).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.15, cost: 1.5 })
  })

  it('a range-extender with litres and kWh priced per kWh totals the kWh', async () => {
    // 30 L and 10 kWh on one record, and the price is for the charge.
    unitPrefMock.units = IMPERIAL_UNITS
    const payload = await fillByHand(rex, { liters: '7.925', kwh: '10' }, '0.15', 'per_kwh')
    expect(payload).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.15, kwh: 10, cost: 1.5 })
  })

  it('litres typed last on a range-extender charge move the total to the litres', async () => {
    // The kWh put the basis on per kWh, and the litres move it to per volume after the
    // total is worked out, so the total has to follow the litres already.
    unitPrefMock.units = IMPERIAL_UNITS
    const payload = await fillByHand(rex, { kwh: '10' }, '0.15', undefined, { liters: '7.925' })
    expect(payload).toMatchObject({ price_basis: 'per_volume', cost: 1.19 })
  })

  it('a range-extender price typed before its litres totals the litres', async () => {
    // Nothing filled starts a REx on per kWh, and the litres move it to per volume after
    // the total is worked out, so the total can't wait on the select.
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(rex)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    await settle()
    fireEvent.change(field('price_per_unit'), { target: { value: '6.814' } })
    fireEvent.change(field('liters'), { target: { value: '7.925' } })
    expect(field('cost').value).toBe('54.00')
  })

  it('a pure EV with nothing filled starts on per kWh and saves a missed session that way', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(ev)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    await waitFor(() => expect(field('price_basis').value).toBe('per_kwh'))
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.click(field('missed_fillup'))
    fireEvent.change(field('price_per_unit'), { target: { value: '0.35' } })
    fireEvent.change(field('cost'), { target: { value: '14' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: 'per_kwh', price_per_unit: 0.35 })
  })

  it('propane with kWh on a propane plug-in prices per volume', async () => {
    // A propane primary with an electric second fuel shows both boxes; the propane decides.
    unitPrefMock.units = IMPERIAL_UNITS
    const lpgPlugin = { ...vehicle, fuel_type: 'propane_lpg', fuel_type_secondary: 'electric' } as Vehicle
    serveVehicle(lpgPlugin)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    await waitFor(() => expect(field('propane_liters')).not.toBeNull())
    await settle()
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('propane_liters'), { target: { value: '2.642' } })
    fireEvent.change(field('kwh'), { target: { value: '5' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '11.356' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPost.mock.calls.some((c) => String(c[0]).endsWith('/fuel'))).toBe(true))
    expect(postedPayload().price_basis).toBe('per_volume')
    expect(postedPayload().price_per_unit).toBeCloseTo(3, 2)
    // And the total is the propane's, 2.642 x 11.356, not the 5 kWh's 56.78.
    expect(postedPayload().cost).toBe(30)
  })

  it.each(['per_tank', 'per_weight'])('a %s basis drops the per-volume price example', async (basis) => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(vehicle)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    expect(field('price_per_unit').getAttribute('placeholder')).toBeTruthy()
    fireEvent.change(field('price_basis'), { target: { value: basis } })
    expect(field('price_per_unit').getAttribute('placeholder') ?? '').toBe('')
  })

  // A new record whose basis has an empty box of its own: no total from the other amount, and
  // the save stops under the basis unless there's nothing to price.
  /** Create on `v` once `box` shows, with the date and then each of `steps` typed in order. */
  async function typeNew(v: Vehicle, box: string, steps: Array<[string, string]>): Promise<void> {
    serveVehicle(v)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field(box)).not.toBeNull())
    await settle()
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    for (const [id, value] of steps) fireEvent.change(field(id), { target: { value } })
  }

  const basisError = (): string | null => document.getElementById('price_basis-error')?.textContent ?? null

  it('per kWh picked on a range-extender litres fill neither prices the litres nor saves', async () => {
    unitPrefMock.units = METRIC_UNITS
    await typeNew(rex, 'kwh', [['liters', '30'], ['cost', '20'], ['price_basis', 'per_kwh'], ['price_per_unit', '0.3'], ['odometer_km', '1000']])
    // It used to price the 30 L at the kWh price, 9.
    expect(field('cost').value).toBe('20')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(basisError()).toBe('fuel.priceBasisNeedsKwh'))
    expect(fuelPosted()).toBe(false)
  })

  it.each([
    ['litre', METRIC_UNITS, 'L'],
    ['US gallon', IMPERIAL_UNITS, 'gal'],
    ['UK gallon', UK_IMPERIAL_UNITS, 'gal (UK)'],
  ] as const)('per volume picked on a plug-in hybrid charge neither prices the kWh nor saves (%s account)', async (_name, units, unit) => {
    unitPrefMock.units = units
    await typeNew(phev, 'kwh', [['kwh', '10'], ['cost', '20'], ['price_basis', 'per_volume'], ['price_per_unit', '1.8'], ['odometer_km', '1000']])
    expect(field('cost').value).toBe('20')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(basisError()).toBe(`fuel.priceBasisNeedsVolume (${unit})`))
    expect(fuelPosted()).toBe(false)
  })

  it.each([
    ['30 L and 0 kWh per kWh', rex, [['liters', '30'], ['kwh', '0'], ['price_basis', 'per_kwh']], 'fuel.priceBasisNeedsKwh'],
    ['0 L and 10 kWh per volume', phev, [['liters', '0'], ['kwh', '10'], ['price_basis', 'per_volume']], 'fuel.priceBasisNeedsVolume (L)'],
  ] as const)('a 0 in the basis box counts as empty: %s', async (_name, v, amounts, message) => {
    unitPrefMock.units = METRIC_UNITS
    await typeNew(v, 'kwh', [...amounts, ['cost', '20'], ['price_per_unit', '0.3'], ['odometer_km', '1000']] as Array<[string, string]>)
    expect(field('cost').value).toBe('20')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(basisError()).toBe(message))
    expect(fuelPosted()).toBe(false)
  })

  it.each([
    ['litres 0 on a range-extender', rex, 'liters'],
    ['kWh 0 on a plug-in hybrid', phev, 'kwh'],
  ] as const)('with nothing above 0 the amount message wins: %s', async (_name, v, box) => {
    // The fill rule picks the other box's basis, but the missing amount is the real answer.
    unitPrefMock.units = METRIC_UNITS
    await typeNew(v, 'kwh', [[box, '0'], ['price_per_unit', '0.3'], ['odometer_km', '1000']])
    fireEvent.submit(drawerForm())
    expect(await screen.findByText('fuel.needsAmount')).toBeInTheDocument()
    expect(basisError()).toBeNull()
    expect(fuelPosted()).toBe(false)
  })

  it.each([
    ['the missing amount', (): void => { fireEvent.change(field('liters'), { target: { value: '30' } }) }],
    ['the missed box', (): void => { fireEvent.click(field('missed_fillup')) }],
    ['another basis', (): void => { fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } }) }],
    ['a kWh edit', (): void => { fireEvent.change(field('kwh'), { target: { value: '11' } }) }],
  ] as const)('the basis message goes once %s is given', async (_name, answer) => {
    unitPrefMock.units = METRIC_UNITS
    await typeNew(phev, 'kwh', [['kwh', '10'], ['price_basis', 'per_volume'], ['price_per_unit', '1.8'], ['odometer_km', '1000']])
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(basisError()).toBe('fuel.priceBasisNeedsVolume (L)'))
    answer()
    expect(basisError()).toBeNull()
  })

  it('the basis message goes once the propane is edited', async () => {
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    await typeNew(lpgPlugin, 'propane_liters', [['propane_liters', '20'], ['price_basis', 'per_kwh'], ['price_per_unit', '0.9']])
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(basisError()).toBe('fuel.priceBasisNeedsKwh'))
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect(basisError()).toBeNull()
  })

  // A car that takes fuel and plugs in has a box for each (#337).
  it.each([
    ['a missed fill-up', phev, 'liters', '30', 'per_kwh', 'missed_fillup'],
    ['a missed charging session', rex, 'kwh', '40', 'per_volume', 'missed_charge'],
  ] as const)('%s saves on a basis with an empty box', async (_name, v, box, amount, basis, missedBox) => {
    unitPrefMock.units = METRIC_UNITS
    await typeNew(v, 'kwh', [[box, amount], ['price_basis', basis], ['price_per_unit', '0.3'], ['odometer_km', '1000']])
    fireEvent.click(field(missedBox))
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: basis, missed_fillup: true })
  })

  it('propane priced per kWh is refused like any other basis without its amount', async () => {
    // It used to save as a tank refill with no total at all.
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    await typeNew(lpgPlugin, 'propane_liters', [['propane_liters', '20'], ['cost', '18'], ['price_basis', 'per_kwh'], ['price_per_unit', '0.9']])
    expect(field('cost').value).toBe('18')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(basisError()).toBe('fuel.priceBasisNeedsKwh'))
    expect(fuelPosted()).toBe(false)
  })

  // The select offers a basis only where its amount box shows, plus per tank and per weight.
  const basisOptions = (): string[] => Array.from((field('price_basis') as unknown as HTMLSelectElement).options).map((o) => o.value).sort()
  it.each([
    ['a petrol car', vehicle, 'octane', ['per_tank', 'per_volume', 'per_weight']],
    ['a pure EV', ev, 'kwh', ['per_kwh', 'per_tank', 'per_weight']],
    ['a plug-in hybrid', phev, 'kwh', ['per_kwh', 'per_tank', 'per_volume', 'per_weight']],
  ] as const)('%s is offered only the bases it has a box for', async (_name, v, box, expected) => {
    unitPrefMock.units = METRIC_UNITS
    serveVehicle(v)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field(box)).not.toBeNull())
    await settle()
    expect(basisOptions()).toEqual(expected)
  })

  it('an edit still offers the basis it was stored on after switching away', async () => {
    unitPrefMock.units = METRIC_UNITS
    await editRow(vehicle, { liters: 30, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 9 }, 'liters')
    fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
    expect(basisOptions()).toContain('per_kwh')
  })

  it.each([
    ['per volume on a pure EV', ev, 'kwh', 'per_volume', 'per_kwh'],
    ['per kWh on a petrol car', vehicle, 'octane', 'per_kwh', 'per_volume'],
  ] as const)('a basis picked before load that the vehicle does not offer goes back to the fill rule: %s', async (_name, v, box, pick, after) => {
    // Every basis is offered before load, since the boxes are only a guess then.
    unitPrefMock.units = METRIC_UNITS
    let release = (): void => {}
    serveVehicle(v, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('price_basis')).not.toBeNull())
    expect(basisOptions()).toEqual(['per_kwh', 'per_tank', 'per_volume', 'per_weight'])
    fireEvent.change(field('price_basis'), { target: { value: 'per_tank' } })
    fireEvent.change(field('price_basis'), { target: { value: pick } })
    release()
    await waitFor(() => expect(field(box)).not.toBeNull())
    await waitFor(() => expect(field('price_basis').value).toBe(after))
  })

  it('a petrol fill priced per kWh before load totals per volume once it falls back', async () => {
    // The per-kWh pick had no kWh to price, so the box was empty; the fill rule's basis fills it.
    unitPrefMock.units = METRIC_UNITS
    let release = (): void => {}
    serveVehicle(vehicle, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('price_basis')).not.toBeNull())
    fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } })
    fireEvent.change(field('liters'), { target: { value: '30' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
    expect(field('cost').value).toBe('')
    release()
    await waitFor(() => expect(field('octane')).not.toBeNull())
    await waitFor(() => expect(field('cost').value).toBe('60.00'))
    expect(field('price_basis').value).toBe('per_volume')
  })

  it('an auto total made before a per-kWh pick falls back is redone on the price', async () => {
    // 30 L at 2 totalled 60, then per kWh and a price of 3 had nothing to total; nobody typed the 60.
    unitPrefMock.units = METRIC_UNITS
    let release = (): void => {}
    serveVehicle(vehicle, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('price_basis')).not.toBeNull())
    fireEvent.change(field('liters'), { target: { value: '30' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
    expect(field('cost').value).toBe('60.00')
    fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '3' } })
    release()
    await waitFor(() => expect(field('octane')).not.toBeNull())
    await waitFor(() => expect(field('cost').value).toBe('90.00'))
    fireEvent.change(field('date'), { target: { value: '2026-02-10' } })
    fireEvent.change(field('odometer_km'), { target: { value: '1000' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: 'per_volume', liters: 30, price_per_unit: 3, cost: 90 })
  })

  it('a cost typed before a petrol fill falls back from per kWh stays', async () => {
    unitPrefMock.units = METRIC_UNITS
    let release = (): void => {}
    serveVehicle(vehicle, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('price_basis')).not.toBeNull())
    fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } })
    fireEvent.change(field('liters'), { target: { value: '30' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
    fireEvent.change(field('cost'), { target: { value: '55' } })
    release()
    await waitFor(() => expect(field('octane')).not.toBeNull())
    await waitFor(() => expect(field('price_basis').value).toBe('per_volume'))
    expect(field('cost').value).toBe('55')
  })

  it.each(['per_tank', 'per_weight'])('a plug-in hybrid charge priced %s saves', async (basis) => {
    unitPrefMock.units = METRIC_UNITS
    await typeNew(phev, 'kwh', [['kwh', '10'], ['price_basis', basis], ['price_per_unit', '3'], ['odometer_km', '1000']])
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(fuelPosted()).toBe(true))
    expect(postedPayload()).toMatchObject({ price_basis: basis, kwh: 10 })
  })

  // The auto total, round 13. A price per tank or per lb isn't per the amount, an edit re-totals
  // on the amount the total is priced on, price and rebate, and a row saved on the wrong basis still re-totals.
  const lpg = { ...vehicle, fuel_type: 'propane_lpg' } as Vehicle
  /** Open `stored` for editing on `v` once its first amount box shows, and hand back a submit. */
  async function editRow(v: Vehicle, stored: Record<string, unknown>, box: string): Promise<() => Promise<Record<string, unknown>>> {
    serveVehicle(v)
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 7, vin: VIN, date: '2026-01-05', odometer_km: 1000, ...stored } as never} />)
    await waitFor(() => expect(field(box)).not.toBeNull())
    await settle()
    return async () => {
      fireEvent.submit(drawerForm())
      await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
      return mockedApiPut.mock.calls[0][1] as Record<string, unknown>
    }
  }

  it.each(['per_tank', 'per_weight'])('a propane fill priced %s keeps the total typed', async (basis) => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(lpg)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('propane_liters')).not.toBeNull())
    await settle()
    fireEvent.change(field('price_basis'), { target: { value: basis } })
    fireEvent.change(field('cost'), { target: { value: '25' } })
    fireEvent.change(field('propane_liters'), { target: { value: '5.283' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '25' } })
    expect(field('cost').value).toBe('25')
  })

  it('editing the amount of a per-tank row keeps its stored total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(vehicle, { liters: 40, price_per_unit: 22, price_basis: 'per_tank', cost: 22 }, 'liters')
    fireEvent.change(field('liters'), { target: { value: '45' } })
    expect((await submit()).cost).toBe(22)
  })

  it('editing the price of a per-weight propane row keeps its stored total', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    const submit = await editRow(lpg, { propane_liters: 37.854, price_per_unit: 2.425, price_basis: 'per_weight', cost: 21 }, 'propane_liters')
    fireEvent.change(field('price_per_unit'), { target: { value: '1.10' } })
    expect((await submit()).cost).toBe(21)
  })

  // A propane row stored per volume, 20 L at 0.9 with a hand-typed 19.
  const lpgPerVolume = { propane_liters: 20, price_per_unit: 0.9, price_basis: 'per_volume', cost: 19 }

  it('editing the price of a per-volume propane row re-totals on the propane', async () => {
    // Propane rows used to keep the stored total, so a corrected price kept the old cost.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, lpgPerVolume, 'propane_liters')
    fireEvent.change(field('price_per_unit'), { target: { value: '1' } })
    expect((await submit()).cost).toBe(20)
  })

  it('editing the propane of a per-volume propane row re-totals on it', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, lpgPerVolume, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(18.9)
  })

  it('saving a per-volume propane row with only its notes changed keeps its stored total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, lpgPerVolume, 'propane_liters')
    fireEvent.change(field('notes'), { target: { value: 'fixed a typo' } })
    expect(await submit()).toMatchObject({ cost: 19, notes: 'fixed a typo' })
  })

  it('editing the propane of a per-tank propane row keeps its stored total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { propane_liters: 20, price_per_unit: 25, price_basis: 'per_tank', cost: 25 }, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(25)
  })

  it('editing the propane on a row with litres too keeps its stored total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { liters: 10, propane_liters: 20, price_per_unit: 1, price_basis: 'per_volume', cost: 31 }, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(31)
  })

  it('a propane plug-in edit totals its propane, not the kWh', async () => {
    // The create priced the propane, so the edit does too: 20 x 2 - 1, not the kWh's 10 x 2 - 1.
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    const submit = await editRow(lpgPlugin, { propane_liters: 20, kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 40 }, 'propane_liters')
    fireEvent.change(field('rebate'), { target: { value: '1' } })
    expect((await submit()).cost).toBe(39)
  })

  it('editing the propane of a propane plug-in fill re-totals on it', async () => {
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    const submit = await editRow(lpgPlugin, { propane_liters: 20, kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 41 }, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(42)
  })

  it('editing the propane of a propane plug-in charge priced per kWh keeps its stored total', async () => {
    // The total is the kWh's, and the propane isn't part of it.
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    const submit = await editRow(lpgPlugin, { propane_liters: 20, kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 3.5 }, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(3.5)
  })

  it('a propane plug-in charge stored per kWh still re-totals on its kWh', async () => {
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    const submit = await editRow(lpgPlugin, { propane_liters: 20, kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 3 }, 'propane_liters')
    fireEvent.change(field('price_per_unit'), { target: { value: '0.4' } })
    expect((await submit()).cost).toBe(4)
  })

  it.each(['propane_liters', 'liters'])('a stray %s value in a hidden box does not stop an EV row re-totalling', async (box) => {
    // Only a box the vehicle shows can be the priced one.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(ev, { kwh: 10, [box]: 20, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'kwh')
    fireEvent.change(field('price_per_unit'), { target: { value: '3' } })
    expect((await submit()).cost).toBe(30)
  })

  it.each([
    ['litres on a petrol row', vehicle, 'per_volume', 'liters', '30', 60],
    ['kWh on an EV row', ev, 'per_kwh', 'kwh', '10', 20],
    ['kWh on a plug-in hybrid row stored per kWh', phev, 'per_kwh', 'kwh', '10', 20],
    // Only the basis's own amount is priced; the other one used to price at the wrong unit.
    ['litres on a plug-in hybrid row stored per kWh', phev, 'per_kwh', 'liters', '30', 99],
    ['kWh on an EV row stored per volume', ev, 'per_volume', 'kwh', '10', 99],
    ['litres on a petrol row stored per kWh', vehicle, 'per_kwh', 'liters', '30', 99],
    // With the litres empty, per volume prices the propane, as a create does.
    ['propane on an LPG row', lpg, 'per_volume', 'propane_liters', '30', 60],
  ] as const)('a row that stored no amount prices only its basis box: %s', async (_name, v, basis, box, amount, cost) => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(v, { price_per_unit: 2, price_basis: basis, cost: 99, missed_fillup: true }, box)
    // A plug-in hybrid's missed row stored per kWh reads as a missed charge, and litres need the fill-up box (#337).
    if (v === phev && box === 'liters') fireEvent.click(field('missed_fillup'))
    fireEvent.change(field(box), { target: { value: amount } })
    expect((await submit()).cost).toBe(cost)
  })

  it('a bi-fuel propane row with litres still re-totals on its litres', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { liters: 10, propane_liters: 20, price_per_unit: 1, price_basis: 'per_volume', cost: 31 }, 'propane_liters')
    fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
    expect((await submit()).cost).toBe(20)
  })

  // Round 17b fix 1: an edit totals only on its priced box (the stored basis's own amount, or the
  // other one on a row saved on the wrong basis), the price and the rebate.
  it('a kWh edit on a propane plug-in fill keeps its propane total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    const submit = await editRow(lpgPlugin, { propane_liters: 20, kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 41 }, 'propane_liters')
    fireEvent.change(field('kwh'), { target: { value: '12' } })
    expect((await submit()).cost).toBe(41)
  })

  it('a kWh edit on a plug-in hybrid fill priced per volume keeps its stored total', async () => {
    // The total is the litres'; it used to re-total on any amount, 30 x 2.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(phev, { liters: 30, kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'kwh')
    fireEvent.change(field('kwh'), { target: { value: '12' } })
    expect((await submit()).cost).toBe(99)
  })

  it.each(['', '0'])('clearing the priced litres to "%s" keeps the stored total', async (value) => {
    // It used to fall back to the kWh, 10 x 2.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(rex, { liters: 30, kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'kwh')
    fireEvent.change(field('liters'), { target: { value } })
    expect((await submit()).cost).toBe(99)
  })

  it('clearing the litres of a bi-fuel propane row keeps its stored total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { liters: 10, propane_liters: 20, price_per_unit: 1, price_basis: 'per_volume', cost: 31 }, 'propane_liters')
    fireEvent.change(field('liters'), { target: { value: '' } })
    expect((await submit()).cost).toBe(31)
  })

  it('clearing the kWh of a propane plug-in charge priced per kWh keeps its stored total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const lpgPlugin = { ...lpg, fuel_type_secondary: 'electric' } as Vehicle
    const submit = await editRow(lpgPlugin, { propane_liters: 20, kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 3.5 }, 'propane_liters')
    fireEvent.change(field('kwh'), { target: { value: '' } })
    expect((await submit()).cost).toBe(3.5)
  })

  // A litres edit that hands per volume's pricing from the litres to the propane (or back) re-totals.
  const lpgPlug = { ...vehicle, fuel_type: 'propane_lpg', fuel_type_secondary: 'electric' } as Vehicle
  const typeIn = (id: string, value: string): void => { fireEvent.change(field(id), { target: { value } }) }

  it('clearing the litres on a switched propane plug-in row re-totals on the propane', async () => {
    // It kept the litres' 60 with only 20 L of propane left on the row.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpgPlug, { kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 3 }, 'kwh')
    typeIn('price_basis', 'per_volume')
    typeIn('propane_liters', '20')
    typeIn('liters', '30')
    typeIn('price_per_unit', '2')
    expect(field('cost').value).toBe('60.00')
    typeIn('liters', '')
    expect((await submit()).cost).toBe(40)
  })

  it('clearing stray litres on an empty LPG row re-totals on the propane', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'propane_liters')
    typeIn('propane_liters', '30')
    expect(field('cost').value).toBe('60.00')
    typeIn('liters', '10')
    expect(field('cost').value).toBe('20.00')
    typeIn('liters', '')
    expect((await submit()).cost).toBe(60)
  })

  it.each([
    ['a petrol row with no propane box', vehicle, 'liters'],
    ['an LPG row with an empty propane box', lpg, 'propane_liters'],
  ] as const)('clearing the litres with nothing to fall to keeps the cost: %s', async (_name, v, box) => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(v, { price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, box)
    typeIn('liters', '30')
    expect(field('cost').value).toBe('60.00')
    typeIn('liters', '')
    expect((await submit()).cost).toBe(60)
  })

  it.each([
    ['2', 60],
    ['3', 90],
  ] as const)('litres typed before load and cleared after the propane hand the total to the propane (price %s)', async (price, cost) => {
    // The previous litres have to be kept while the edit waits for the vehicle, or the clear can't tell.
    unitPrefMock.units = METRIC_UNITS
    let release = (): void => {}
    serveVehicle(lpg, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 7, vin: VIN, date: '2026-01-05', odometer_km: 1000, price_per_unit: Number(price), price_basis: 'per_volume', cost: 99 } as never} />)
    await waitFor(() => expect(field('liters')).not.toBeNull())
    typeIn('liters', '10')
    release()
    await waitFor(() => expect(field('propane_liters')).not.toBeNull())
    await settle()
    typeIn('propane_liters', '30')
    typeIn('liters', '')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect((mockedApiPut.mock.calls[0][1] as Record<string, unknown>).cost).toBe(cost)
  })

  it('litres typed and cleared on a row priced by its stored kWh keep the cost', async () => {
    // A wrong-basis propane plug-in row is priced on its kWh, so the litres aren't its amount.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpgPlug, { kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'kwh')
    typeIn('liters', '30')
    typeIn('liters', '')
    expect((await submit()).cost).toBe(99)
  })

  it('a 0 in the litres of a stored propane row keeps a typed cost', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { propane_liters: 30, price_per_unit: 2, price_basis: 'per_volume', cost: 54 }, 'propane_liters')
    typeIn('cost', '55')
    typeIn('liters', '0')
    expect((await submit()).cost).toBe(55)
  })

  it('a 0 in the litres of an empty LPG row leaves the pricing to the propane', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'propane_liters')
    typeIn('liters', '0')
    typeIn('propane_liters', '30')
    expect((await submit()).cost).toBe(60)
  })

  it('a plug-in hybrid charge stored per volume re-totals on the kWh it holds', async () => {
    // Its litres box is empty, so the wrong basis falls back to the kWh, not the empty litres.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(phev, { kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'kwh')
    fireEvent.change(field('price_per_unit'), { target: { value: '3' } })
    expect((await submit()).cost).toBe(30)
  })

  it('a propane row stored per kWh re-totals on its propane', async () => {
    // The wrong basis falls back to the other amount it holds.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { propane_liters: 20, price_per_unit: 0.9, price_basis: 'per_kwh', cost: 19 }, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(18.9)
  })

  it('a row with 0 litres beside its propane re-totals on the propane', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(lpg, { liters: 0, propane_liters: 20, price_per_unit: 0.9, price_basis: 'per_volume', cost: 19 }, 'propane_liters')
    fireEvent.change(field('propane_liters'), { target: { value: '21' } })
    expect((await submit()).cost).toBe(18.9)
  })

  /** Open `stored` on `v` with its vehicle GET held, run `early`, then let it load; hand back the PUT. */
  async function editBeforeLoad(v: Vehicle, stored: Record<string, unknown>, box: string, early: () => void): Promise<Record<string, unknown>> {
    let release = (): void => {}
    serveVehicle(v, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 7, vin: VIN, date: '2026-01-05', odometer_km: 1000, ...stored } as never} />)
    await waitFor(() => expect(field('price_per_unit')).not.toBeNull())
    early()
    release()
    await waitFor(() => expect(field(box)).not.toBeNull())
    await settle()
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    return mockedApiPut.mock.calls[0][1] as Record<string, unknown>
  }

  const updateButton = (): HTMLButtonElement => screen.getByRole('button', { name: 'common:update' }) as HTMLButtonElement

  it('Update waits for the vehicle, then saves the replayed total', async () => {
    unitPrefMock.units = METRIC_UNITS
    let release = (): void => {}
    serveVehicle(vehicle, new Promise<void>((resolve) => { release = resolve }))
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 7, vin: VIN, date: '2026-01-05', odometer_km: 1000, liters: 30, price_per_unit: 1.8, price_basis: 'per_volume', cost: 54 } as never} />)
    await waitFor(() => expect(field('price_per_unit')).not.toBeNull())
    fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
    // A save here used to post the new price with the old 54.
    expect(updateButton().disabled).toBe(true)
    fireEvent.submit(drawerForm())
    await settle()
    expect(mockedApiPut).not.toHaveBeenCalled()
    release()
    await waitFor(() => expect(updateButton().disabled).toBe(false))
    expect(field('cost').value).toBe('60.00')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect((mockedApiPut.mock.calls[0][1] as Record<string, unknown>).cost).toBe(60)
  })

  it('a failed vehicle GET replays on the stored amounts and lets Update save', async () => {
    // The default layout hides the propane box, but the row stored propane, so it's priced.
    unitPrefMock.units = METRIC_UNITS
    let fail = (): void => {}
    const gate = new Promise<void>((_resolve, reject) => { fail = () => reject(new Error('offline')) })
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url.includes('/settings/public')) return { data: { settings: [] } }
      if (url === `/vehicles/${VIN}`) await gate
      return { data: { records: [] } }
    })
    render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 7, vin: VIN, date: '2026-01-05', odometer_km: 1000, ...lpgPerVolume } as never} />)
    await waitFor(() => expect(field('price_per_unit')).not.toBeNull())
    fireEvent.change(field('price_per_unit'), { target: { value: '1' } })
    expect(updateButton().disabled).toBe(true)
    fail()
    await waitFor(() => expect(updateButton().disabled).toBe(false))
    expect(field('cost').value).toBe('20.00')
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect((mockedApiPut.mock.calls[0][1] as Record<string, unknown>).cost).toBe(20)
  })

  it('a vehicle GET that never answers times out after 15 s and lets Update save', async () => {
    // The mock stands in for axios: a request with a timeout rejects once it runs out.
    unitPrefMock.units = METRIC_UNITS
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      mockedApiGet.mockImplementation((url: string, config?: { timeout?: number }) => {
        if (url.includes('/settings/public')) return Promise.resolve({ data: { settings: [] } })
        if (url === `/vehicles/${VIN}`) {
          return new Promise((_resolve, reject) => {
            if (config?.timeout) setTimeout(() => reject(new Error('timeout of 15000ms exceeded')), config.timeout)
          })
        }
        return Promise.resolve({ data: { records: [] } })
      })
      // RTL's waitFor waits on a setTimeout, so this part flushes with act instead.
      render(<FuelRecordForm {...DEFAULT_PROPS} record={{ id: 7, vin: VIN, date: '2026-01-05', odometer_km: 1000, ...lpgPerVolume } as never} />)
      await act(async () => {})
      fireEvent.change(field('price_per_unit'), { target: { value: '1' } })
      await act(async () => { vi.advanceTimersByTime(14_999) })
      expect(updateButton().disabled).toBe(true)
      await act(async () => { vi.advanceTimersByTime(1) })
      await act(async () => {})
      expect(updateButton().disabled).toBe(false)
      expect(field('cost').value).toBe('20.00')
    } finally {
      vi.useRealTimers()
    }
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect((mockedApiPut.mock.calls[0][1] as Record<string, unknown>).cost).toBe(20)
  })

  it('a rebate typed before the vehicle loads replays', async () => {
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(vehicle, { liters: 30, price_per_unit: 2, price_basis: 'per_volume', cost: 61 }, 'octane', () => fireEvent.change(field('rebate'), { target: { value: '4' } }))
    expect(put.cost).toBe(56)
  })

  it('a basis switched before the vehicle loads stays shown and saved', async () => {
    // Per kWh isn't offered on a petrol car once it loads, but the switch was made, as at 57522907.
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(vehicle, { liters: 30, price_per_unit: 2, price_basis: 'per_volume', cost: 60 }, 'octane', () => fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } }))
    expect(field('price_basis').value).toBe('per_kwh')
    expect(put).toMatchObject({ price_basis: 'per_kwh', cost: 60 })
  })

  // The edit total follows the basis on screen; the wrong-basis fallback lasts while it's the stored one.
  it('a switch to per tank stops the per-volume total', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(vehicle, { liters: 30, price_per_unit: 1.8, price_basis: 'per_volume', cost: 54 }, 'liters')
    fireEvent.change(field('price_basis'), { target: { value: 'per_tank' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '25' } })
    // It used to price the 30 L at the tank price, 750.
    expect(await submit()).toMatchObject({ price_basis: 'per_tank', cost: 54 })
  })

  // After a switch the new basis's own box is priced, even when the row didn't hold that amount.
  it.each([
    ['a REx litres row to per kWh', rex, { liters: 30, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'liters', 'per_kwh', 'kwh', '10', '0.3', 3],
    ['a PHEV litres row to per kWh', phev, { liters: 30, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'liters', 'per_kwh', 'kwh', '12', '3', 36],
    ['a PHEV kWh row to per volume', phev, { kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 99 }, 'kwh', 'per_volume', 'liters', '40', '3', 120],
    ['a propane plug-in propane row to per kWh', { ...vehicle, fuel_type: 'propane_lpg', fuel_type_secondary: 'electric' } as Vehicle, { propane_liters: 20, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'propane_liters', 'per_kwh', 'kwh', '12', '3', 36],
    // Per volume's own box is the one create would price: litres when they hold an amount, else propane.
    ['a propane plug-in kWh row to per volume, propane typed', { ...vehicle, fuel_type: 'propane_lpg', fuel_type_secondary: 'electric' } as Vehicle, { kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 3 }, 'kwh', 'per_volume', 'propane_liters', '20', '2', 40],
    ['a propane plug-in kWh row to per volume, litres typed', { ...vehicle, fuel_type: 'propane_lpg', fuel_type_secondary: 'electric' } as Vehicle, { kwh: 10, price_per_unit: 0.3, price_basis: 'per_kwh', cost: 3 }, 'kwh', 'per_volume', 'liters', '20', '2', 40],
  ] as const)('a switch prices the new basis box: %s', async (_name, v, stored, box, basis, newBox, amount, price, cost) => {
    // The stored amount used to be priced at the new basis's price (9, 90, 30, 60).
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(v as Vehicle, stored, box)
    fireEvent.change(field('price_basis'), { target: { value: basis } })
    fireEvent.change(field(newBox), { target: { value: amount } })
    fireEvent.change(field('price_per_unit'), { target: { value: price } })
    expect((await submit()).cost).toBe(cost)
  })

  it('a switch to per kWh prices the kWh', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(rex, { liters: 30, kwh: 10, price_per_unit: 2, price_basis: 'per_volume', cost: 99 }, 'kwh')
    fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '0.3' } })
    expect((await submit()).cost).toBe(3)
  })

  it('a row stored with no basis opens per kWh and prices the kWh it holds', async () => {
    // A kWh-only row with no basis opens per kWh now, as 084 reads it, not per volume.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(phev, { kwh: 10, price_per_unit: 2, price_basis: null, cost: 99 }, 'kwh')
    fireEvent.change(field('price_per_unit'), { target: { value: '3' } })
    expect(await submit()).toMatchObject({ price_basis: 'per_kwh', cost: 30 })
  })

  it('a propane price edited before the vehicle loads re-totals once it does', async () => {
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(lpg, lpgPerVolume, 'propane_liters', () => fireEvent.change(field('price_per_unit'), { target: { value: '1' } }))
    expect(put.cost).toBe(20)
  })

  it('a cost typed after an early price edit stays once the vehicle loads', async () => {
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(lpg, lpgPerVolume, 'propane_liters', () => {
      fireEvent.change(field('price_per_unit'), { target: { value: '1' } })
      fireEvent.change(field('cost'), { target: { value: '25' } })
    })
    expect(put.cost).toBe(25)
  })

  it('a petrol price edited before the vehicle loads re-totals', async () => {
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(vehicle, { liters: 30, price_per_unit: 1.8, price_basis: 'per_volume', cost: 50 }, 'octane', () => fireEvent.change(field('price_per_unit'), { target: { value: '2' } }))
    expect(put.cost).toBe(60)
  })

  it('an early price edit then cleared litres keep the total the price made', async () => {
    // After load the price totals 30 x 2 and the cleared box leaves that alone.
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(vehicle, { liters: 30, price_per_unit: 1.8, price_basis: 'per_volume', cost: 50, missed_fillup: true }, 'octane', () => {
      fireEvent.change(field('price_per_unit'), { target: { value: '2' } })
      fireEvent.change(field('liters'), { target: { value: '' } })
    })
    expect(put.cost).toBe(60)
  })

  it('litres edited before a range-extender loads leave a charge priced per kWh alone', async () => {
    // After load the litres aren't the priced box; before, the hidden kWh made them look like it.
    unitPrefMock.units = METRIC_UNITS
    const put = await editBeforeLoad(rex, { liters: 30, kwh: 10, price_per_unit: 0.15, price_basis: 'per_kwh', cost: 1.5 }, 'kwh', () => fireEvent.change(field('liters'), { target: { value: '31' } }))
    expect(put.cost).toBe(1.5)
  })

  // A pure EV charge stored per volume (the round 8 shape): 0.0925 $/L reads 0.35 per gallon.
  const evPerVolume = { kwh: 40, price_per_unit: 0.0925, price_basis: 'per_volume', cost: 14.37 }

  it('switching the basis on an edit keeps a hand-typed total', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    const submit = await editRow(ev, evPerVolume, 'kwh')
    fireEvent.change(field('price_basis'), { target: { value: 'per_kwh' } })
    expect(await submit()).toMatchObject({ price_basis: 'per_kwh', cost: 14.37 })
  })

  it('an EV charge stored per volume still re-totals on its kWh', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    const submit = await editRow(ev, evPerVolume, 'kwh')
    fireEvent.change(field('kwh'), { target: { value: '45' } })
    expect((await submit()).cost).toBe(15.75)
  })

  it('a range-extender fill stored per kWh still re-totals on its litres', async () => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(rex, { liters: 30, price_per_unit: 1.8, price_basis: 'per_kwh', cost: 54 }, 'kwh')
    fireEvent.change(field('price_per_unit'), { target: { value: '1.9' } })
    expect((await submit()).cost).toBe(57)
  })

  it('an edit with litres and kWh stored per kWh totals the kWh', async () => {
    // The stored basis decides on an edit, not the fill rule, which would pick the litres.
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(rex, { liters: 30, kwh: 10, price_per_unit: 0.15, price_basis: 'per_kwh', cost: 1.5 }, 'kwh')
    fireEvent.change(field('price_per_unit'), { target: { value: '0.2' } })
    expect((await submit()).cost).toBe(2)
  })

  it('a propane price typed before the amount still totals', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    serveVehicle(lpg)
    render(<FuelRecordForm {...DEFAULT_PROPS} />)
    await waitFor(() => expect(field('propane_liters')).not.toBeNull())
    await settle()
    fireEvent.change(field('price_per_unit'), { target: { value: '3' } })
    fireEvent.change(field('propane_liters'), { target: { value: '10' } })
    expect(field('cost').value).toBe('30.00')
  })

  /** Run `before`, accept `draft`, run `between`, with the GET held or after load; read the form back. */
  async function receiptRun(v: Vehicle, draft: Record<string, unknown>, held: boolean, before: () => void, between: () => void): Promise<string> {
    unitPrefMock.units = METRIC_UNITS
    receipt.draft = draft
    let release = (): void => {}
    serveVehicle(v, held ? new Promise<void>((resolve) => { release = resolve }) : undefined)
    const view = render(<FuelRecordForm {...DEFAULT_PROPS} />)
    const loadedBox = (): HTMLInputElement | null => field('octane') ?? field('kwh') ?? field('propane_liters')
    await waitFor(() => expect(field('receipt_text')).not.toBeNull())
    if (!held) {
      await waitFor(() => expect(loadedBox()).not.toBeNull())
      await settle()
    }
    before()
    fireEvent.change(field('receipt_text'), { target: { value: 'receipt' } })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))
    fireEvent.click(await screen.findByRole('button', { name: 'fuel.receiptDraftAccept' }))
    await settle()
    between()
    release()
    await waitFor(() => expect(loadedBox()).not.toBeNull())
    await settle()
    const out = ['liters', 'kwh', 'price_per_unit', 'rebate', 'price_basis', 'cost'].map((id) => `${id}=${field(id)?.value ?? '-'}`).join(' ')
    view.unmount()
    return out
  }
  const type = (id: string, value: string) => (): void => { fireEvent.change(field(id), { target: { value } }) }
  const inOrder = (...steps: Array<() => void>) => (): void => { for (const step of steps) step() }
  const none = (): void => {}
  const draft = { odometer_km: 1000, liters: 30, cost: 54 }

  // Each sequence ends the same whether the receipt waited for the vehicle or came after it.
  it.each([
    ['price', vehicle, draft, type('liters', '25'), type('price_per_unit', '2')],
    ['cost then price', vehicle, draft, type('liters', '25'), inOrder(type('cost', '70'), type('price_per_unit', '2'))],
    ['price then cost', vehicle, draft, type('liters', '25'), inOrder(type('price_per_unit', '2'), type('cost', '70'))],
    ['cost then rebate', vehicle, draft, inOrder(type('liters', '25'), type('price_per_unit', '2')), inOrder(type('cost', '70'), type('rebate', '1'))],
    ['cost then basis', vehicle, draft, inOrder(type('liters', '25'), type('price_per_unit', '2')), inOrder(type('cost', '70'), type('price_basis', 'per_tank'), type('price_basis', 'per_volume'))],
    ['basis per tank', vehicle, draft, inOrder(type('liters', '25'), type('price_per_unit', '2')), type('price_basis', 'per_tank')],
    ['basis per tank, then per volume', vehicle, draft, inOrder(type('liters', '25'), type('price_per_unit', '2'), type('price_basis', 'per_tank')), type('price_basis', 'per_volume')],
    ['rebate on a priced draft', vehicle, { ...draft, price_per_unit: 1.8 }, none, type('rebate', '1')],
    ['price on a draft with no cost', vehicle, { odometer_km: 1000, liters: 30 }, none, type('price_per_unit', '2')],
    ['price then litres', vehicle, draft, none, inOrder(type('price_per_unit', '2'), type('liters', '31'))],
    ['litres alone', vehicle, draft, none, type('liters', '31')],
    ['price before the accept', vehicle, draft, type('price_per_unit', '2'), none],
    ['price before, rebate after', vehicle, draft, type('price_per_unit', '2'), type('rebate', '1')],
    ['an EV charge priced after', ev, { kwh: 40, cost: 20 }, none, type('price_per_unit', '0.3')],
    ['a REx fill priced after', rex, { liters: 30, kwh: 40, cost: 54 }, none, type('price_per_unit', '2')],
    ['an LPG fill priced after', lpg, { liters: 30, cost: 54 }, none, type('price_per_unit', '2')],
    ['cost, price, cost', vehicle, draft, type('liters', '25'), inOrder(type('cost', '70'), type('price_per_unit', '2'), type('cost', '80'))],
  ] as const)('a held receipt ends as one accepted after load: %s', async (_name, v, d, before, between) => {
    const held = await receiptRun(v as Vehicle, d, true, before, between)
    const loaded = await receiptRun(v as Vehicle, d, false, before, between)
    expect(held).toBe(loaded)
  })

  it('an edit keeps the stored basis', async () => {
    serveVehicle(ev)
    const stored = { id: 4, vin: VIN, date: '2026-01-05', kwh: 40, price_per_unit: 0.35, price_basis: 'per_tank', odometer_km: 1000 }
    render(<FuelRecordForm {...DEFAULT_PROPS} record={stored as never} />)
    await waitFor(() => expect(field('kwh')).not.toBeNull())
    expect(field('price_basis').value).toBe('per_tank')
    fireEvent.submit(drawerForm())

    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut.mock.calls[0][1]).toMatchObject({ price_basis: 'per_tank', price_per_unit: 0.35 })
  })

  // A NULL-basis propane price is per litre too, as migration 084 reads it, so it shows per gallon
  // and an untouched one saves as stored. It used to show raw and save divided by the gallon.
  const lpgNullBasis = { propane_liters: 17.034, price_per_unit: 0.7975, price_basis: null, cost: 13.59 }
  it.each([
    ['US gallons', IMPERIAL_UNITS, '3.019', 15.1, 18.927],
    ['UK gallons', UK_IMPERIAL_UNITS, '3.626', 18.13, 22.73],
  ] as const)('%s: a NULL-basis propane price reads per gallon and saves per litre', async (_set, units, shown, total, litres) => {
    unitPrefMock.units = units
    const submit = await editRow(lpg, lpgNullBasis, 'propane_liters')
    const display = field('price_per_unit').value
    fireEvent.change(field('propane_liters'), { target: { value: '5' } })

    expect(await submit()).toMatchObject({ propane_liters: litres, price_per_unit: 0.7975, price_basis: 'per_volume', cost: total })
    expect(display).toBe(shown)
  })

  it('a NULL-basis propane notes-only save keeps the stored per-litre price', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    const submit = await editRow(lpg, lpgNullBasis, 'propane_liters')
    fireEvent.change(field('notes'), { target: { value: 'swapped the tank' } })

    expect(await submit()).toMatchObject({ propane_liters: 17.034, price_per_unit: 0.7975, price_basis: 'per_volume', cost: 13.59 })
  })

  // Regression guard: a charge isn't a litre fill, so that rule leaves its price as stored.
  it('a NULL-basis kWh-only row still shows its price as stored', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    await editRow(phev, { kwh: 10, price_per_unit: 0.35, price_basis: null, cost: 3.5 }, 'kwh')
    expect(field('price_per_unit').value).toBe('0.350')
  })

  // A NULL-basis charge with no litres is priced per kWh, as migration 084 reads it. It opened
  // per volume, so a gallon account's save divided 0.35 by the gallon, even with nothing touched.
  const kwhNullBasis = { kwh: 10, price_per_unit: 0.35, price_basis: null, cost: 3.5 }
  const KWH_UNITS = [
    ['US gallons', IMPERIAL_UNITS],
    ['UK gallons', UK_IMPERIAL_UNITS],
  ] as const

  it.each([
    ['US gallons', 'plug-in hybrid', IMPERIAL_UNITS, phev],
    ['UK gallons', 'plug-in hybrid', UK_IMPERIAL_UNITS, phev],
    ['US gallons', 'EV', IMPERIAL_UNITS, ev],
    ['UK gallons', 'EV', UK_IMPERIAL_UNITS, ev],
  ] as const)('%s, %s: a NULL-basis kWh-only row saved untouched goes out per kWh as stored', async (_set, _kind, units, v) => {
    unitPrefMock.units = units
    const submit = await editRow(v, kwhNullBasis, 'kwh')
    expect(await submit()).toMatchObject({ kwh: 10, price_per_unit: 0.35, price_basis: 'per_kwh', cost: 3.5 })
  })

  it.each(KWH_UNITS)('%s: a NULL-basis kWh-only notes-only save keeps 0.35 per kWh', async (_set, units) => {
    unitPrefMock.units = units
    const submit = await editRow(phev, kwhNullBasis, 'kwh')
    fireEvent.change(field('notes'), { target: { value: 'free charger was busy' } })
    expect(await submit()).toMatchObject({ kwh: 10, price_per_unit: 0.35, price_basis: 'per_kwh', cost: 3.5 })
  })

  it.each(KWH_UNITS)('%s: a NULL-basis kWh-only row with its kWh edited re-totals per kWh', async (_set, units) => {
    unitPrefMock.units = units
    const submit = await editRow(phev, kwhNullBasis, 'kwh')
    const basis = field('price_basis').value
    fireEvent.change(field('kwh'), { target: { value: '20' } })
    await waitFor(() => expect(field('cost').value).toBe('7.00'))
    expect(await submit()).toMatchObject({ kwh: 20, price_per_unit: 0.35, price_basis: 'per_kwh', cost: 7 })
    expect(basis).toBe('per_kwh')
  })

  // Switched off the basis it opened on, the row prices the new basis's box, same as one stored per kWh.
  it.each([null, 'per_kwh'])('a kWh-only row stored with basis %s, switched to per volume, has no litres to price', async (stored) => {
    unitPrefMock.units = METRIC_UNITS
    const submit = await editRow(phev, { ...kwhNullBasis, price_basis: stored }, 'kwh')
    fireEvent.change(field('price_basis'), { target: { value: 'per_volume' } })
    fireEvent.change(field('price_per_unit'), { target: { value: '1' } })
    expect(await submit()).toMatchObject({ kwh: 10, price_basis: 'per_volume', cost: 3.5 })
  })

  // Regression guard: litres beside kWh with no basis stay per volume, 084's second arm, as before.
  it('a NULL-basis row with litres and kWh still opens and saves per volume', async () => {
    unitPrefMock.units = IMPERIAL_UNITS
    const submit = await editRow(phev, { liters: 17.034, kwh: 10, price_per_unit: 0.7975, price_basis: null, cost: 13.59 }, 'kwh')
    expect([field('price_basis').value, field('price_per_unit').value]).toEqual(['per_volume', '3.019'])
    expect(await submit()).toMatchObject({ liters: 17.034, kwh: 10, price_per_unit: 0.7975, price_basis: 'per_volume', cost: 13.59 })
  })
})
