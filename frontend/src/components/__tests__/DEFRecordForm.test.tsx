import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { boundReads } from '../../__tests__/serverErrors'

const createMock = vi.fn().mockResolvedValue({})
const updateMock = vi.fn().mockResolvedValue({})

vi.mock('../../hooks/queries/useDEFRecords', () => ({
  useCreateDEFRecord: () => ({ mutateAsync: createMock }),
  useUpdateDEFRecord: () => ({ mutateAsync: updateMock }),
}))
const unitPrefMock = vi.hoisted(() => ({
  system: 'metric' as 'metric' | 'imperial',
  showBoth: false,
  // Set to pin an exact resolved set (a `gal_uk` user, say); left null the set
  // follows `system`, the way the real hook derives both on one rung.
  units: null as null | import('@/types/units').UnitSet,
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { IMPERIAL_UNITS, METRIC_UNITS } = await import('@/__tests__/factories')
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({
    system: unitPrefMock.system,
    showBoth: unitPrefMock.showBoth,
    units:
      unitPrefMock.units ??
      (unitPrefMock.system === 'imperial' ? IMPERIAL_UNITS : METRIC_UNITS),
  })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})
vi.mock('../../hooks/useCurrencySymbol', () => ({ useCurrencySymbol: () => '$' }))
// Mutable so the yen test can take the digits down to 0.
const currency = vi.hoisted(() => ({ digits: 2 }))
vi.mock('../../hooks/useCurrencyDigits', () => ({ useCurrencyDigits: () => currency.digits }))

import { UK_IMPERIAL_UNITS } from '../../__tests__/factories'
import DEFRecordForm from '../DEFRecordForm'
import { OVERWRITE_CHECK_MS } from '../ui/NumberInput'

const DEFAULT_PROPS = { vin: 'TEST12345678901234', onClose: vi.fn(), onSuccess: vi.fn() }
const defForm = () => document.getElementById('def-record-form') as HTMLFormElement

beforeEach(() => {
  vi.clearAllMocks()
  unitPrefMock.system = 'metric'
  unitPrefMock.units = null
  currency.digits = 2
})

describe('DEFRecordForm — structure', () => {
  it('renders every field control by id, INCLUDING odometer_km (fails if the restyle drops a field)', () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    for (const id of ['date', 'odometer_km', 'fill_level', 'liters', 'price_per_unit', 'cost', 'source', 'brand', 'notes']) {
      expect(document.getElementById(id), id).not.toBeNull()
    }
  })

  it('★ unreadable text in the fill level hides the bar instead of crashing the form (#332)', () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    const fill = document.getElementById('fill_level') as HTMLInputElement
    const bar = (): Element | null => document.querySelector('.transition-all.rounded-full')

    fireEvent.change(fill, { target: { value: '60' } })
    expect(bar()).toHaveStyle({ width: '60%' })

    fireEvent.change(fill, { target: { value: 'abc' } })
    expect(fill.value).toBe('abc')
    expect(bar()).toBeNull()
  })

  it('a fill-level preset sets the numeric fill_level input (fails if the preset buttons lose their onClick)', () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    // FILL_LEVEL_PRESETS "1/2" → value 50
    fireEvent.click(screen.getByRole('button', { name: '1/2' }))
    expect((document.getElementById('fill_level') as HTMLInputElement).value).toBe('50')
  })

  it('the footer submit button is wired to the form via form= association (fails if it becomes an onClick button)', () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    const create = screen.getByRole('button', { name: 'common:create' })
    expect(create).toHaveAttribute('type', 'submit')
    expect(create).toHaveAttribute('form', 'def-record-form')
  })

  it('renders the edit title + Update label when given a record (fails if isEdit wiring breaks)', () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} record={{ id: 5, vin: DEFAULT_PROPS.vin, date: '2026-02-10' } as never} />)
    expect(screen.getByText('def.editTitle')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'common:update' })).toBeInTheDocument()
  })
})

describe('DEFRecordForm — submit wiring + canonical payload', () => {
  it('CREATE: submitting sends the create mutation a CANONICAL payload — odometer registered + fill_level %→fraction (fails if submit is unwired, odometer loses its RHF register, or the % is sent raw as 50)', async () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    fireEvent.change(document.getElementById('date') as HTMLInputElement, { target: { value: '2026-02-10' } })
    fireEvent.change(document.getElementById('odometer_km') as HTMLInputElement, { target: { value: '55000' } })
    fireEvent.change(document.getElementById('fill_level') as HTMLInputElement, { target: { value: '50' } })
    fireEvent.submit(defForm())
    await waitFor(() => expect(createMock).toHaveBeenCalled())
    // onSubmit canonicalizes odometer + fill_level (DEFRecordForm.tsx:135,139). Metric mode:
    // the distance round trip is identity, so odometer_km stays 55000; fill_level /100.
    expect(createMock).toHaveBeenCalledWith(expect.objectContaining({
      vin: 'TEST12345678901234',
      date: '2026-02-10',
      odometer_km: 55000,   // proves odometer stays RHF-registered + canonicalized — dropping register makes this field vanish
      fill_level: 0.5,      // 50% → 0.5 canonical fraction (onSubmit divides by 100)
    }))
    expect(updateMock).not.toHaveBeenCalled()
  })

  it('EDIT: submitting calls the UPDATE mutation (not create) with the record id + the FULL canonical payload incl. a changed field (fails if edit routes to create OR drops odometer/liters/fill_level)', async () => {
    // Meaningful fixture: odometer/liters/fill_level all populated (fill_level stored as the
    // 0–1 fraction 0.5 → the form displays it as 50). We change fill_level to 75 before submit.
    render(<DEFRecordForm {...DEFAULT_PROPS} record={{ id: 5, vin: DEFAULT_PROPS.vin, date: '2026-02-10', odometer_km: 55000, liters: 5.5, fill_level: 0.5 } as never} />)
    fireEvent.change(document.getElementById('fill_level') as HTMLInputElement, { target: { value: '75' } })
    fireEvent.submit(defForm())
    await waitFor(() => expect(updateMock).toHaveBeenCalled())
    // Metric mode: the distance and volume round trips are identity, so
    // odometer/liters pass through; the changed fill_level 75% → 0.75 (DEFRecordForm.tsx:139).
    expect(updateMock).toHaveBeenCalledWith(expect.objectContaining({
      id: 5,
      vin: 'TEST12345678901234',
      date: '2026-02-10',
      odometer_km: 55000,
      liters: 5.5,
      fill_level: 0.75,   // changed → proves the edit carries the edited value AND every canonical field
    }))
    expect(createMock).not.toHaveBeenCalled()
  })

  // Regression fence for the attached.length===0 gate (Task 9 follow-up): a
  // non-422 failure (network drop, 500, plain throw) carries NO field-level
  // detail at all, so applyServerErrors returns both `attached` and
  // `unhandled` empty. Gating the banner on `unhandled.length > 0` alone
  // silently drops this — the user sees nothing. Verified this fails under
  // that literal gate and passes under `attached.length === 0 ||
  // unhandled.length > 0` by temporarily reverting the source (see
  // task-9-report.md).
  it('shows a banner on a non-422 failure instead of staying silent (fails if the gate regresses to unhandled.length>0)', async () => {
    createMock.mockRejectedValueOnce(new Error('Network Error'))
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    fireEvent.change(document.getElementById('date') as HTMLInputElement, { target: { value: '2026-02-10' } })
    fireEvent.submit(defForm())
    await waitFor(() => expect(createMock).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByText('Failed to def.saveAction. Network Error')).toBeInTheDocument())
  })
})

describe('DEFRecordForm — edit round-trip', () => {
  it('EDIT: a stored cost that is not volume x price survives opening the form (fails if the auto-calc effect fires on mount)', () => {
    // 5.5 L at $8.00/L is $44.00, but the receipt was $46.25 (the pump
    // rounded, or a fee rode along). Opening the record must not "correct" it.
    render(<DEFRecordForm {...DEFAULT_PROPS} record={{
      id: 7, vin: DEFAULT_PROPS.vin, date: '2026-02-10',
      liters: 5.5, price_per_unit: 8.0, cost: 46.25,
    } as never} />)
    expect((document.getElementById('cost') as HTMLInputElement).value).toBe('46.25')
  })

  it('EDIT: changing the volume still recalculates the cost (fails if the mount guard also blocks real user edits)', async () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} record={{
      id: 7, vin: DEFAULT_PROPS.vin, date: '2026-02-10',
      liters: 5.5, price_per_unit: 8.0, cost: 46.25,
    } as never} />)
    fireEvent.change(document.getElementById('liters') as HTMLInputElement, { target: { value: '10' } })
    await waitFor(() => expect((document.getElementById('cost') as HTMLInputElement).value).toBe('80.00'))
  })
})

describe('DEFRecordForm — the gallon comes from the user, not the instance', () => {
  // These used to pin the instance gallon to the other flavour first. That
  // gallon is deleted, so the user's set is the only one a form can read and
  // there's nothing left to pin.
  it('CREATE: a gal_uk user stores volume AND price on the imperial gallon', async () => {
    // Defect L1: `toCanonicalLiters` used UnitConverter's instance-wide factor
    // while `priceToCanonical` used a hardcoded US gallon. Splitting the two
    // writes one payload with two gallons in it.
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    fireEvent.change(document.getElementById('date') as HTMLInputElement, { target: { value: '2026-02-10' } })
    fireEvent.change(document.getElementById('liters') as HTMLInputElement, { target: { value: '10' } })
    fireEvent.change(document.getElementById('price_per_unit') as HTMLInputElement, { target: { value: '6' } })
    fireEvent.submit(defForm())

    await waitFor(() => expect(createMock).toHaveBeenCalled())
    const payload = createMock.mock.calls[0][0] as Record<string, unknown>
    expect(payload.liters).toBe(45.461)             // 10 x 4.54609, at the schema's 3 dp
    expect(payload.price_per_unit).toBe(1.31981548979)  // 6 / 4.54609
    // The row reconciles: the cost the user saw is price x volume in canonical
    // units too, which is only true when both used the same gallon.
    const ratio = (payload.price_per_unit as number) * (payload.liters as number) / (payload.cost as number)
    expect(ratio).toBeCloseTo(1, 4)
  })

  it('★ EDIT: a metric record with three stored decimals survives an untouched save', async () => {
    // ★ THE DISPLAY MOVED AND THE STORED VALUE STOPPED MOVING, which is the
    // whole of plan 3b task 7 on this field. The field used to be seeded with
    // the raw stored litres, so it read '45.461' and every OTHER rendering of
    // the same quantity read '45.46' (the `L` adapter carries two decimals, and
    // so does the backend's table). It now reads what the app reads. What that
    // costs is a digit on screen; what it buys is that the digit is not lost on
    // save, because the origin hands back the value the field was seeded from
    // rather than a re-conversion of the two decimals shown.
    unitPrefMock.system = 'metric'
    unitPrefMock.units = null

    render(<DEFRecordForm {...DEFAULT_PROPS} record={{
      id: 13, vin: DEFAULT_PROPS.vin, date: '2026-02-10', liters: 45.461, cost: 60,
    } as never} />)
    expect((document.getElementById('liters') as HTMLInputElement).value).toBe('45.46')

    fireEvent.submit(defForm())
    await waitFor(() => expect(updateMock).toHaveBeenCalled())
    expect((updateMock.mock.calls[0][0] as Record<string, unknown>).liters).toBe(45.461)
    // Not 45.46: the seeded display reconverted is what the shipped path posted,
    // and it is what this case exists to exclude.
    expect((updateMock.mock.calls[0][0] as Record<string, unknown>).liters).not.toBe(45.46)
  })

  it('★ EDIT: an ORDINARY gal_uk record survives an untouched save, off the entry grid', async () => {
    // ★ THE CASE THE FIXTURE BELOW CANNOT MAKE. 45.461 L and 1.31981548979 $/L
    // are `10 * 4.54609` and `6 / 4.54609`: exact round-trip fixed points, so
    // that test passed on the shipped code too and said nothing about ruling
    // R4. This one is an ordinary stored pair, and the shipped path moved both:
    //
    //   volume  22.712 / 4.54609 = 4.9959... -> two display dp  -> 5.00
    //           5 * 4.54609      = 22.73045  -> 3 wire decimals -> 22.73
    //   price   1.32 * 4.54609   = 6.00084   -> 3 display dp    -> 6.001
    //           6.001 / 4.54609  = 1.32003545904 at 12 significant digits
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(<DEFRecordForm {...DEFAULT_PROPS} record={{
      id: 12, vin: DEFAULT_PROPS.vin, date: '2026-02-10',
      liters: 22.712, price_per_unit: 1.32, cost: 30.01,
    } as never} />)
    // The DISPLAY is quantised, which is what makes the payload meaningful.
    expect((document.getElementById('liters') as HTMLInputElement).value).toBe('5')
    expect((document.getElementById('price_per_unit') as HTMLInputElement).value).toBe('6.001')

    fireEvent.submit(defForm())
    await waitFor(() => expect(updateMock).toHaveBeenCalled())
    const payload = updateMock.mock.calls[0][0] as Record<string, unknown>
    expect(payload.liters).toBe(22.712)
    expect(payload.price_per_unit).toBe(1.32)
    // Named, so this cannot pass on a build where the arithmetic moved instead.
    expect(payload.liters).not.toBe(22.73)
    expect(payload.price_per_unit).not.toBe(1.32003545904)
  })

  it('EDIT: a gal_uk record already on the entry grid is a fixed point too', async () => {
    // The negative control: a pair the naive reconversion gets right on its
    // own, kept so the case above is not the only evidence.
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(<DEFRecordForm {...DEFAULT_PROPS} record={{
      id: 11, vin: DEFAULT_PROPS.vin, date: '2026-02-10',
      liters: 45.461, price_per_unit: 1.31981548979, cost: 60,
    } as never} />)
    // Seeded in the USER's gallon: 45.461 / 4.54609 = 10, not 45.461 / 3.785411784.
    expect((document.getElementById('liters') as HTMLInputElement).value).toBe('10')
    expect((document.getElementById('price_per_unit') as HTMLInputElement).value).toBe('6.000')

    fireEvent.submit(defForm())
    await waitFor(() => expect(updateMock).toHaveBeenCalled())
    const payload = updateMock.mock.calls[0][0] as Record<string, unknown>
    expect(payload.liters).toBe(45.461)
    expect(payload.price_per_unit).toBe(1.31981548979)
  })
})

describe("DEFRecordForm: money the app writes shows the currency's decimals", () => {
  it('yen: a stored litre price of 170 shows 170.0 and a stored total of 1700 shows 1700, and the untouched Update sends 170 and 1700', async () => {
    // Yen has no cents, so the price pads to one place and the total to none.
    // The total half is a guard: main shows 1700 too, but a box stuck at 2 doesn't.
    currency.digits = 0
    render(<DEFRecordForm {...DEFAULT_PROPS} record={{
      id: 15, vin: DEFAULT_PROPS.vin, date: '2026-02-10',
      liters: '10.000', price_per_unit: '170.0000', cost: '1700.00',
    } as never} />)
    expect((document.getElementById('price_per_unit') as HTMLInputElement).value).toBe('170.0')
    expect((document.getElementById('cost') as HTMLInputElement).value).toBe('1700')

    fireEvent.submit(defForm())
    await waitFor(() => expect(updateMock).toHaveBeenCalled())
    const payload = updateMock.mock.calls[0][0] as Record<string, unknown>
    expect([payload.price_per_unit, payload.cost]).toEqual([170, 1700])
  })
})

describe('DEFRecordForm: the NumberInput ambiguity hint reaches a registerDecimal field', () => {
  // The global i18n mock hands back the bare key, so the hint reads as its key here.
  const hintFor = (id: string): HTMLElement | null => {
    const input = document.getElementById(id) as HTMLInputElement
    const ids = (input.getAttribute('aria-describedby') ?? '').split(' ').filter(Boolean)
    return ids.map(d => document.getElementById(d)).find(el => el?.textContent === 'numberInput.groupingHint') ?? null
  }

  it('en "1,234" in the volume shows the hint, linked by aria-describedby, with no change to the form', () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    expect(screen.queryByText('numberInput.groupingHint')).toBeNull()
    fireEvent.change(document.getElementById('liters') as HTMLInputElement, { target: { value: '1,234' } })
    const hint = screen.getByText('numberInput.groupingHint')
    expect(hintFor('liters')).toBe(hint)
  })

  it('a cost the form recalculates drops the hint for the text the user typed there', async () => {
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    const cost = document.getElementById('cost') as HTMLInputElement
    fireEvent.change(cost, { target: { value: '1,234' } })
    expect(hintFor('cost')).not.toBeNull()
    fireEvent.change(document.getElementById('liters') as HTMLInputElement, { target: { value: '5' } })
    fireEvent.change(document.getElementById('price_per_unit') as HTMLInputElement, { target: { value: '2' } })
    await waitFor(() => expect(cost.value).toBe('10.00'))
    // setValue fires no event and no render here, so NumberInput notices on its next check.
    // The timeout follows the interval, so slowing the check can't make this flaky.
    await waitFor(() => expect(screen.queryByText('numberInput.groupingHint')).toBeNull(), {
      timeout: OVERWRITE_CHECK_MS * 4,
    })
  })
})

// The server's bound is canonical. 99999999.99 km is 62137119.2 mi and
// 9999.999 L is 2641.720 gal, floored at the three places the field takes.
describe('DEFRecordForm: a server bound reads in the unit its field shows', () => {
  it('guard: every converted field, for an imperial user', async () => {
    unitPrefMock.system = 'imperial'
    render(<DEFRecordForm {...DEFAULT_PROPS} />)
    fireEvent.change(document.getElementById('date') as HTMLInputElement, { target: { value: '2026-02-10' } })
    const wrong: string[] = []
    for (const [name, le, expected] of [
      ['odometer_km', 99999999.99, 'Must be at most 62,137,119 mi'],
      ['liters', 9999.999, 'Must be at most 2,641.720 gal'],
    ] as const) {
      if (!(await boundReads(defForm(), createMock, name, le, expected))) wrong.push(name)
    }
    expect(wrong).toEqual([])
  })
})
