/**
 * #332 on the DEF and Propane price boxes. A comma reader types `1,778`, the
 * form reads 1.778, and the save has to post 1.778. These forms used to hand
 * the price helper `String(price)`, JS notation, which the reader's mark would
 * read as 1778. The helper takes the number now, so there's nothing to misread.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, waitFor } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { setActiveDecimalSeparator } from '@/constants/i18n'

const createDEF = vi.fn().mockResolvedValue({})
const updateDEF = vi.fn().mockResolvedValue({})
const createPropane = vi.fn().mockResolvedValue({})
const updatePropane = vi.fn().mockResolvedValue({})

vi.mock('../../hooks/queries/useDEFRecords', () => ({
  useCreateDEFRecord: () => ({ mutateAsync: createDEF }),
  useUpdateDEFRecord: () => ({ mutateAsync: updateDEF }),
}))
vi.mock('../../hooks/queries/usePropaneRecords', () => ({
  useCreatePropaneRecord: () => ({ mutateAsync: createPropane }),
  useUpdatePropaneRecord: () => ({ mutateAsync: updatePropane }),
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})
vi.mock('../../hooks/useCurrencySymbol', () => ({ useCurrencySymbol: () => '$' }))
vi.mock('../../hooks/useCurrencyDigits', () => ({ useCurrencyDigits: () => 2 }))

import DEFRecordForm from '../DEFRecordForm'
import PropaneRecordForm from '../PropaneRecordForm'

const VIN = 'TEST12345678901234'
const box = (id: string): HTMLInputElement => document.getElementById(id) as HTMLInputElement

const DEF_RECORD = {
  id: 5, vin: VIN, date: '2026-02-10', odometer_km: 55000, liters: 5.5, price_per_unit: 1.779, cost: 9.78,
} as never
const PROPANE_RECORD = {
  id: 6, vin: VIN, date: '2026-02-10', propane_liters: 34, tank_size_kg: 9.07, tank_quantity: 2,
  price_per_unit: 1.779, price_basis: 'per_volume', cost: 60.49,
} as never

const FORMS = [
  {
    name: 'DEF',
    open: () => render(<DEFRecordForm vin={VIN} record={DEF_RECORD} onClose={vi.fn()} onSuccess={vi.fn()} />),
    formId: 'def-record-form',
    update: updateDEF,
  },
  {
    name: 'Propane',
    open: () => render(<PropaneRecordForm vin={VIN} record={PROPANE_RECORD} onClose={vi.fn()} onSuccess={vi.fn()} />),
    formId: 'propane-record-form',
    update: updatePropane,
  },
]

async function saved(formId: string, update: typeof updateDEF): Promise<Record<string, unknown>> {
  fireEvent.submit(document.getElementById(formId) as HTMLFormElement)
  await waitFor(() => expect(update).toHaveBeenCalled())
  return update.mock.calls.at(-1)?.[0] as Record<string, unknown>
}

beforeEach(() => {
  vi.clearAllMocks()
  setActiveDecimalSeparator('comma')
})
// Inside act: the mounted boxes re-render when the mark changes.
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
})

describe.each(FORMS)('$name price box under a comma (#332)', ({ open, formId, update }) => {
  it('an edit typed the comma way posts the price the reader meant', async () => {
    open()
    await waitFor(() => expect(box('price_per_unit').value).toBe('1,779'))
    fireEvent.change(box('price_per_unit'), { target: { value: '1,778' } })
    const payload = await saved(formId, update)
    expect(payload.price_per_unit).toBe(1.778)
  })

  it('an untouched price posts what was stored', async () => {
    open()
    await waitFor(() => expect(box('price_per_unit').value).toBe('1,779'))
    const payload = await saved(formId, update)
    expect(payload.price_per_unit).toBe(1.779)
  })
})
