import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import type { OdometerRecord } from '../../types/odometer'

const createMutateAsync = vi.fn().mockResolvedValue({})
const updateMutateAsync = vi.fn().mockResolvedValue({})
vi.mock('../../hooks/queries/useOdometerRecords', () => ({
  useCreateOdometerRecord: () => ({ mutateAsync: createMutateAsync }),
  useUpdateOdometerRecord: () => ({ mutateAsync: updateMutateAsync }),
}))
// The imperial PRESET, resolved set included: `useUnitFormat` reads `units`,
// and a mock that supplied only the collapsed `system` would hand the form an
// undefined set. Mixed sets, where `system` and `units.distance` disagree, are
// exercised in OdometerRecordForm.mixedUnits.test.tsx.
vi.mock('../../hooks/useUnitPreference', async () => {
  const { IMPERIAL_UNITS } = await import('@/__tests__/factories')
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({
    system: 'imperial',
    showBoth: false,
    units: IMPERIAL_UNITS,
    gallonStandard: 'us',
  })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})

import OdometerRecordForm from '../OdometerRecordForm'

beforeEach(() => vi.clearAllMocks())

describe('OdometerRecordForm — routing + canonical conversion + exact payload', () => {
  it('create submits the COMPLETE canonical payload (vin+date+km+notes), converting miles→km, and NEVER calls update (fails if any field is dropped, the raw display value is stored, or it misroutes)', async () => {
    render(<OdometerRecordForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    fireEvent.change(document.getElementById('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(document.getElementById('odometer_km')!, { target: { value: '50000' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    // 50000 mi x 1.609344 = 80467.2 km, NOT the raw 50000.
    expect(createMutateAsync).toHaveBeenCalledWith({
      vin: 'V1',
      date: '2026-03-01',
      odometer_km: 80467.2,
      notes: '',
    })
    expect(updateMutateAsync).not.toHaveBeenCalled()
  })

  it('edit submits the COMPLETE update payload — routing id + the edited field + canonical km — and NEVER calls create (fails if any field is dropped or it misroutes)', async () => {
    const record = { id: 7, vin: 'V1', date: '2026-01-01', odometer_km: '80467', notes: '' } as unknown as OdometerRecord
    render(<OdometerRecordForm vin="V1" record={record} onClose={vi.fn()} onSuccess={vi.fn()} />)
    fireEvent.change(document.getElementById('date')!, { target: { value: '2026-04-01' } }) // change a field to observe it lands in the payload
    fireEvent.click(screen.getByRole('button', { name: 'common:update' }))
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    // The edit seeds from the stored 80467 km, shown as 50000 mi
    // (80467 / 1.609344 = 49999.8757258, at the mi adapter's zero decimals).
    // The reading was never touched, so the ORIGIN is posted back rather than
    // a re-conversion of the display.
    expect(updateMutateAsync).toHaveBeenCalledWith({
      id: 7,
      vin: 'V1',
      date: '2026-04-01',
      odometer_km: 80467,
      notes: '',
    })
    expect(createMutateAsync).not.toHaveBeenCalled()
  })

  it('preserves the #date and #odometer_km ids (fails if the Field/Input migration drops the id pass-through)', () => {
    render(<OdometerRecordForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(document.getElementById('date')).toBeInTheDocument()
    expect(document.getElementById('odometer_km')).toBeInTheDocument()
  })
})

describe('OdometerRecordForm: a synced reading says what owns it', () => {
  const reading = (source: string, synced: boolean): OdometerRecord =>
    ({
      id: 7, vin: 'V1', date: '2026-01-01', odometer_km: '80467', notes: 'mine', source, synced,
    }) as unknown as OdometerRecord

  it('shows the hint for a fill-up row and keeps its note editable', () => {
    render(<OdometerRecordForm vin="V1" record={reading('fuel', true)} onClose={vi.fn()} onSuccess={vi.fn()} />)
    // main: no hint
    expect(screen.getByText('common:readingSource.syncedHint')).toBeInTheDocument()
    expect(document.getElementById('notes')).toBeEnabled()
  })

  it.each([
    ['manual', false],
    // A rotation has a tire source but no record to edit it from.
    ['tire_rotation', false],
  ])('shows no hint for a %s row (synced=%s)', (source, synced) => {
    render(<OdometerRecordForm vin="V1" record={reading(source, synced)} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.queryByText('common:readingSource.syncedHint')).toBeNull()
  })
})
