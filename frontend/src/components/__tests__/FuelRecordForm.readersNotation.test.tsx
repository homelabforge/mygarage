/**
 * #332 on the fill-up form: seeded numbers show in the reader's notation, so a
 * comma reader can edit a price without saving it 1000x, and switching Number
 * format mid-entry (the hint's own advice, on Quick Entry) reads typed boxes again.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render } from '../../__tests__/test-utils'
import { setActiveDecimalSeparator, type DecimalSeparator } from '@/constants/i18n'
import FuelRecordForm from '../FuelRecordForm'
import type { FuelRecord } from '../../types/fuel'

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

const VIN = 'TEST12345678901234'
const vehicle = {
  vin: VIN, nickname: 'Test', vehicle_type: 'Car', year: 2024, make: 'Toyota', model: 'Camry',
  fuel_type: 'gasoline', created_at: '2024-01-15T00:00:00Z', archived_visible: true,
}

const fillUp = {
  id: 42, vin: VIN, date: '2026-03-01', is_full_tank: true, missed_fillup: false, is_hauling: false,
  odometer_km: 50000, liters: 47.318, price_per_unit: 1.779, price_basis: 'per_volume', cost: 84.18,
} as unknown as FuelRecord

const box = (id: string): HTMLInputElement => document.getElementById(id) as HTMLInputElement
const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement
// The global i18n mock hands back the key, so the hint shows as its key.
const hintShown = (): boolean => screen.queryByText('numberInput.groupingHint') !== null

function switchTo(separator: DecimalSeparator): void {
  act(() => {
    setActiveDecimalSeparator(separator)
  })
}

async function submitted(call: typeof mockedApiPut): Promise<Record<string, unknown>> {
  fireEvent.submit(drawerForm())
  await waitFor(() => expect(call).toHaveBeenCalled())
  return call.mock.calls.at(-1)?.[1] as Record<string, unknown>
}

async function openEdit(): Promise<void> {
  render(<FuelRecordForm vin={VIN} record={fillUp} onClose={vi.fn()} onSuccess={vi.fn()} />)
  await waitFor(() => expect(box('price_per_unit').value).not.toBe(''))
}

/** Quick Entry's fill-up: a new record, with the date and odometer filled in. */
async function openNew(): Promise<void> {
  render(<FuelRecordForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
  await waitFor(() => expect(box('liters')).not.toBeNull())
  fireEvent.change(box('date'), { target: { value: '2026-03-01' } })
  fireEvent.change(box('odometer_km'), { target: { value: '72420' } })
}

beforeEach(() => {
  vi.clearAllMocks()
  mockedApiPost.mockResolvedValue({ data: {} })
  mockedApiPut.mockResolvedValue({ data: {} })
  mockedApiGet.mockImplementation((url: string) =>
    Promise.resolve({ data: String(url).includes('/fuel') ? { records: [] } : vehicle })
  )
  localStorage.clear()
})
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
})

describe('FuelRecordForm: an edit in the reader\'s notation (D6)', () => {
  it('comma: opens showing "1,779" and "47,32", and an untouched save posts what was stored', async () => {
    setActiveDecimalSeparator('comma')
    await openEdit()
    expect(box('price_per_unit')).toHaveValue('1,779')
    // Litres show at the volume precision; the untouched save still posts the stored 47.318.
    expect(box('liters')).toHaveValue('47,32')
    const body = await submitted(mockedApiPut)
    expect(body).toMatchObject({ price_per_unit: 1.779, liters: 47.318, cost: 84.18 })
  })

  it('comma: changing the last price digit to 8 posts 1.778, not 1778', async () => {
    setActiveDecimalSeparator('comma')
    await openEdit()
    const user = userEvent.setup()
    await user.type(box('price_per_unit'), '{Backspace}8')
    expect(box('price_per_unit')).toHaveValue('1,778')
    expect(hintShown()).toBe(false)
    const body = await submitted(mockedApiPut)
    expect(body.price_per_unit).toBe(1.778)
    expect(body.liters).toBe(47.318)
  })

  it('period: the same edit shows "1.779" and posts 1.778, as it always did (guard)', async () => {
    // Guard: passes on main. Mutation: write boxes in comma notation whatever the mark.
    setActiveDecimalSeparator('period')
    await openEdit()
    expect(box('price_per_unit')).toHaveValue('1.779')
    expect(box('liters')).toHaveValue('47.32')
    const user = userEvent.setup()
    await user.type(box('price_per_unit'), '{Backspace}8')
    const body = await submitted(mockedApiPut)
    expect(body.price_per_unit).toBe(1.778)
  })

  it('(a) opened under comma, switched to period: the price reads "1.779" and still posts 1.779', async () => {
    setActiveDecimalSeparator('comma')
    await openEdit()
    expect(box('price_per_unit')).toHaveValue('1,779')
    switchTo('period')
    expect(box('price_per_unit')).toHaveValue('1.779')
    expect(box('liters')).toHaveValue('47.32')
    const body = await submitted(mockedApiPut)
    expect(body).toMatchObject({ price_per_unit: 1.779, liters: 47.318, cost: 84.18 })
  })
})

describe('FuelRecordForm on Quick Entry: Number format switched mid-entry (D6b)', () => {
  it('(b) period: "1,779" reads 1779; switching to comma takes the hint down and posts 1.779, re-totalled', async () => {
    setActiveDecimalSeparator('period')
    await openNew()
    const user = userEvent.setup()
    await user.type(box('liters'), '40')
    await user.type(box('price_per_unit'), '1,779')
    expect(hintShown()).toBe(true)
    expect(box('cost')).toHaveValue('71160.00')
    switchTo('comma')
    expect(hintShown()).toBe(false)
    expect(box('price_per_unit')).toHaveValue('1,779')
    // The price really moved, so the total follows it.
    expect(box('cost')).toHaveValue('71,16')
    const body = await submitted(mockedApiPost)
    expect(body).toMatchObject({ liters: 40, price_per_unit: 1.779, cost: 71.16 })
  })

  it('(e) a total the user typed survives a switch that moves no number (guard)', async () => {
    // Guard: passes on main, which never re-reads. Mutation: re-read every typed box on a
    // switch, which re-totals over the typed 75.00 (a car wash rode along).
    setActiveDecimalSeparator('period')
    await openNew()
    const user = userEvent.setup()
    await user.type(box('liters'), '40')
    await user.type(box('price_per_unit'), '1.85')
    await user.clear(box('cost'))
    await user.type(box('cost'), '75.00')
    switchTo('comma')
    const body = await submitted(mockedApiPost)
    expect(body).toMatchObject({ liters: 40, price_per_unit: 1.85, cost: 75 })
  })

  it('comma: the examples read the reader\'s way, so typing one gives that number', async () => {
    setActiveDecimalSeparator('comma')
    await openNew()
    expect(box('liters')).toHaveAttribute('placeholder', '47,318')
    expect(box('cost')).toHaveAttribute('placeholder', '42,99')
  })
})
