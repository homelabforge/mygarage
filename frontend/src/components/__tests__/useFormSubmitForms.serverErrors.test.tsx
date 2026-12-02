import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen } from '@testing-library/react'
import type { ReactElement } from 'react'
import type { Mock } from 'vitest'
import { render } from '../../__tests__/test-utils'
import { boundReads, registeredFieldNames, submitAndSettle, validationError, whereA422Lands, dropQueuedOnces } from '../../__tests__/serverErrors'
import type { WarrantyRecord } from '../../types/warranty'
import type { HoursRecord } from '../../types/hours'
import type { Note } from '../../types/note'
import type { OdometerRecord } from '../../types/odometer'

// The four forms that save through useFormSubmit. A server 422 on one of their
// fields used to end up as "check your input" with the field's own message lost.

const updateWarranty = vi.fn().mockResolvedValue({})
const updateHours = vi.fn().mockResolvedValue({})
const updateNote = vi.fn().mockResolvedValue({})
const updateOdometer = vi.fn().mockResolvedValue({})
vi.mock('../../hooks/queries/useWarrantyRecords', () => ({
  useCreateWarrantyRecord: () => ({ mutateAsync: vi.fn() }),
  useUpdateWarrantyRecord: () => ({ mutateAsync: updateWarranty }),
}))
vi.mock('../../hooks/queries/useHoursRecords', () => ({
  useCreateHoursRecord: () => ({ mutateAsync: vi.fn() }),
  useUpdateHoursRecord: () => ({ mutateAsync: updateHours }),
}))
vi.mock('../../hooks/queries/useNotes', () => ({
  useCreateNote: () => ({ mutateAsync: vi.fn() }),
  useUpdateNote: () => ({ mutateAsync: updateNote }),
}))
vi.mock('../../hooks/queries/useOdometerRecords', () => ({
  useCreateOdometerRecord: () => ({ mutateAsync: vi.fn() }),
  useUpdateOdometerRecord: () => ({ mutateAsync: updateOdometer }),
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { IMPERIAL_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'imperial', showBoth: false, units: IMPERIAL_UNITS, gallonStandard: 'us' })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

import WarrantyForm from '../WarrantyForm'
import HoursRecordForm from '../HoursRecordForm'
import NoteForm from '../NoteForm'
import OdometerRecordForm from '../OdometerRecordForm'

beforeEach(() => vi.clearAllMocks())
afterEach(dropQueuedOnces(updateWarranty, updateHours, updateNote, updateOdometer))

interface FormCase {
  name: string
  formId: string
  action: string
  save: Mock
  fields: string[]
  /** One field to aim the plain case at. */
  field: string
  /** The field the form shows in the user's distance unit, if it has one. */
  distanceField?: string
  ui: () => ReactElement
}

// Each opens an existing record, so it's valid without typing anything.
const CASES: FormCase[] = [
  {
    name: 'WarrantyForm',
    formId: 'warranty-form',
    action: 'warranty.saveAction',
    save: updateWarranty,
    fields: ['warranty_type', 'provider', 'start_date', 'end_date', 'mileage_limit_km', 'policy_number', 'coverage_details', 'notes'],
    field: 'provider',
    distanceField: 'mileage_limit_km',
    ui: () => {
      const record = {
        id: 7, warranty_type: 'Powertrain', provider: 'Honda', start_date: '2025-01-01', end_date: '2029-01-01',
        mileage_limit_km: '96561', coverage_details: 'x', policy_number: 'P-9', notes: '',
      } as unknown as WarrantyRecord
      return <WarrantyForm vin="V1" record={record} onClose={vi.fn()} onSuccess={vi.fn()} />
    },
  },
  {
    name: 'HoursRecordForm',
    formId: 'hours-record-form',
    action: 'hours.saveAction',
    save: updateHours,
    fields: ['date', 'engine_hours', 'notes'],
    field: 'engine_hours',
    ui: () => {
      const record = {
        id: 7, vin: 'V1', date: '2026-01-01', engine_hours: '900.0', notes: '',
        source: 'manual', fuel_record_id: null, service_visit_id: null, created_at: '2026-01-01T00:00:00',
      } as unknown as HoursRecord
      return <HoursRecordForm vin="V1" record={record} onClose={vi.fn()} onSuccess={vi.fn()} />
    },
  },
  {
    name: 'NoteForm',
    formId: 'note-form',
    action: 'note.saveAction',
    save: updateNote,
    fields: ['date', 'title', 'content'],
    field: 'title',
    ui: () => {
      const note = {
        id: 7, vin: 'V1', date: '2026-05-01', title: 'Trip', content: 'Went north',
        created_at: '2026-05-01T00:00:00Z', updated_at: null,
      } as unknown as Note
      return <NoteForm vin="V1" note={note} onClose={vi.fn()} onSuccess={vi.fn()} />
    },
  },
  {
    name: 'OdometerRecordForm',
    formId: 'odometer-record-form',
    action: 'odometer.saveAction',
    save: updateOdometer,
    fields: ['date', 'odometer_km', 'notes'],
    field: 'odometer_km',
    distanceField: 'odometer_km',
    ui: () => {
      const record = { id: 7, vin: 'V1', date: '2026-01-01', odometer_km: '80467', notes: '' } as unknown as OdometerRecord
      return <OdometerRecordForm vin="V1" record={record} onClose={vi.fn()} onSuccess={vi.fn()} />
    },
  },
]

describe.each(CASES)('$name: a rejected save', ({ formId, action, save, fields, field, ui }) => {
  const form = (): HTMLFormElement => document.getElementById(formId) as HTMLFormElement
  const banner = (): HTMLElement | null => screen.queryByText(new RegExp(`^Failed to ${action.replace('.', '\\.')}\\.`))

  it("puts a 422's message under its field, with no banner", async () => {
    save.mockRejectedValueOnce(validationError({ [field]: `server says no to ${field}` }))
    render(ui())
    await submitAndSettle(form())

    expect(document.getElementById(`${field}-error`)).toHaveTextContent(`server says no to ${field}`)
    expect(banner()).toBeNull()
  })

  it('still shows the banner for a problem on a field the form has no control for', async () => {
    save.mockRejectedValueOnce(validationError({ not_on_this_form: 'nowhere to put this' }))
    render(ui())
    await submitAndSettle(form())

    expect(banner()).toHaveTextContent(`Failed to ${action}. Please check your input.`)
  })

  it('keeps the banner for a failure with no field at all', async () => {
    save.mockRejectedValueOnce(new Error('Network Error'))
    render(ui())
    await submitAndSettle(form())

    expect(screen.getByText(`Failed to ${action}. Network Error`)).toBeInTheDocument()
  })

  // Guard for drift between SERVER_FIELDS and what the form renders: drop a
  // name from the list and its 422 goes to the banner instead.
  it('guard: a 422 on each field shows under it', async () => {
    render(ui())
    const names = registeredFieldNames(form())
    expect(names).toEqual([...fields].sort())

    const wrong: string[] = []
    for (const name of names) {
      const got = await whereA422Lands(form(), save, name, `bad ${name}`, banner)
      if (got !== 'field') wrong.push(`${name}: ${got}`)
    }
    expect(wrong).toEqual([])
  })
})

// The user here is on miles. The server's 99999999.99 km is 62137119.2 mi,
// floored so the number is one it takes. Mutant: drop the form's units.
describe.each(CASES.filter((c) => c.distanceField))('$name: a server bound', ({ formId, save, distanceField, ui }) => {
  it('reads in miles under the distance field', async () => {
    render(ui())
    const form = document.getElementById(formId) as HTMLFormElement
    expect(await boundReads(form, save, distanceField!, 99999999.99, 'Must be at most 62,137,119 mi')).toBe(true)
  })
})
