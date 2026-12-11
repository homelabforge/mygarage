import { afterEach, describe, expect, it, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import { setActiveDecimalSeparator } from '@/constants/i18n'

import type { BrakeCorner, BrakeOverview } from '../../../types/brake'

const updateMeasurementMock = vi.fn()
const updateJobMock = vi.fn()
const deleteMeasurementMock = vi.fn()
const deleteJobMock = vi.fn()

vi.mock('../../../hooks/queries/useBrakes', () => ({
  useUpdateBrakeMeasurement: () => ({ mutate: updateMeasurementMock, isPending: false }),
  useUpdateBrakeJob: () => ({ mutate: updateJobMock, isPending: false }),
  useDeleteBrakeMeasurement: () => ({ mutate: deleteMeasurementMock, isPending: false }),
  useDeleteBrakeJob: () => ({ mutate: deleteJobMock, isPending: false }),
}))
vi.mock('../../../hooks/queries/useOdometerRecords', () => ({
  useNearestOdometer: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('../../../hooks/queries/useHoursRecords', () => ({
  useNearestHours: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../../hooks/useUnitPreference', () => {
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({
    system: 'metric',
    showBoth: false,
    gallonStandard: 'us',
    units: {
      distance: 'km',
      speed: 'kmh',
      length: 'm',
      volume: 'L',
      consumption: 'l_100km',
      pressure: 'kpa',
      temperature: 'c',
      mass: 'kg',
      torque: 'nm',
      tread: 'mm',
      secondary_gallon: 'us',
    },
  })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})

import BrakeHistoryDrawer from '../BrakeHistoryDrawer'
import { JobEditor, MeasurementEditor } from '../BrakeEditors'
import { answerConfirm, escapeConfirm, withConfirm } from '../../../__tests__/confirmHelpers'

const VIN = '1HGCM82633A004352'

const JOB = {
  id: 7,
  position: 'FL' as const,
  brake_type: 'disc' as const,
  performed_on: '2026-09-10',
  odometer_km: '47000.00',
  friction_replaced: true,
  surface: 'resurfaced' as const,
}
const NEW_PADS = {
  id: 11,
  position: 'FL' as const,
  recorded_at: '2026-09-10',
  odometer_km: '47000.00',
  inner_pad_mm: '10.00',
  outer_pad_mm: '10.00',
  brake_job_id: 7,
}
const OLD_PADS = {
  id: 10,
  position: 'FL' as const,
  recorded_at: '2026-09-10',
  odometer_km: '47000.00',
  inner_pad_mm: '2.50',
}

const OVERVIEW: BrakeOverview = {
  usage_axis: 'distance',
  tracks_distance: true,
  tracks_hours: false,
  axles: [],
  corners: [],
  wheel_layout: 'four',
  no_brakes_allowed: false,
}

const CORNER: BrakeCorner = {
  position: 'FL',
  axle: 'front',
  brake_type: 'disc',
  condition: 'ok',
  wear_status: 'insufficient_measurements',
  surface_past_limit: false,
  on_layout: true,
  jobs: [JOB],
  measurements: [NEW_PADS, OLD_PADS],
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('BrakeHistoryDrawer', () => {
  it('lists the day of a brake job newest first: the new pads, the job, then the old pads', () => {
    render(
      <BrakeHistoryDrawer
        vin={VIN}
        overview={OVERVIEW}
        corner={CORNER}
        open
        onClose={vi.fn()}
        onEditMeasurement={vi.fn()}
        onEditJob={vi.fn()}
      />,
      { wrapper: withConfirm },
    )
    const text = document.body.textContent ?? ''
    const newPads = text.indexOf('brakes.newPartsBadge')
    const job = text.indexOf('brakes.padsReplaced')
    const oldPads = text.lastIndexOf('brakes.figureInner')
    expect(newPads).toBeGreaterThan(-1)
    expect(newPads).toBeLessThan(job)
    expect(job).toBeLessThan(oldPads)
  })

  it('deletes only after a confirm', async () => {
    render(
      <BrakeHistoryDrawer
        vin={VIN}
        overview={OVERVIEW}
        corner={CORNER}
        open
        onClose={vi.fn()}
        onEditMeasurement={vi.fn()}
        onEditJob={vi.fn()}
      />,
      { wrapper: withConfirm },
    )
    const deletes = screen.getAllByRole('button', { name: 'common:delete' })
    fireEvent.click(deletes[0])
    await answerConfirm('cancel', 'brakes.confirmDeleteMeasurement')
    expect(deleteMeasurementMock).not.toHaveBeenCalled()
    fireEvent.click(deletes[0])
    await answerConfirm('confirm', 'brakes.confirmDeleteMeasurement')
    expect(deleteMeasurementMock).toHaveBeenCalledWith(11, expect.anything())
  })

  // Regression pin: Escape on the confirm must not close the drawer under it.
  it('Escape closes the delete confirm and leaves the drawer open', async () => {
    const onClose = vi.fn()
    render(
      <BrakeHistoryDrawer
        vin={VIN}
        overview={OVERVIEW}
        corner={CORNER}
        open
        onClose={onClose}
        onEditMeasurement={vi.fn()}
        onEditJob={vi.fn()}
      />,
      { wrapper: withConfirm },
    )
    fireEvent.click(screen.getAllByRole('button', { name: 'common:delete' })[0])
    await escapeConfirm('brakes.confirmDeleteMeasurement')
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: 'brakes.historyTitle' })).toBeInTheDocument()
    expect(deleteMeasurementMock).not.toHaveBeenCalled()
  })
})

describe('MeasurementEditor', () => {
  it('a measurement a job wrote sends its figures only, never a date or odometer', () => {
    render(
      <MeasurementEditor vin={VIN} overview={OVERVIEW} measurement={NEW_PADS} brakeType="disc" open onClose={vi.fn()} />,
      { wrapper: withConfirm },
    )
    expect(document.getElementById('brake-measurement-edit-date')).toBeNull()
    fireEvent.change(document.getElementById('brake-measurement-edit-inner_pad_mm') as HTMLInputElement, {
      target: { value: '11' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    const payload = updateMeasurementMock.mock.calls[0][0]
    expect(payload).toMatchObject({ id: 11, inner_pad_mm: 11, outer_pad_mm: 10, rotor_mm: null })
    expect(payload).not.toHaveProperty('recorded_at')
    expect(payload).not.toHaveProperty('odometer_km')
  })

  it('an ordinary measurement sends its date and odometer back', () => {
    render(
      <MeasurementEditor vin={VIN} overview={OVERVIEW} measurement={OLD_PADS} brakeType="disc" open onClose={vi.fn()} />,
      { wrapper: withConfirm },
    )
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    expect(updateMeasurementMock.mock.calls[0][0]).toMatchObject({
      id: 10,
      recorded_at: '2026-09-10',
      odometer_km: 47000,
      inner_pad_mm: 2.5,
      outer_pad_mm: null,
    })
  })

  it('a blank wire figure seeds a blank field and saves as null, not 0', () => {
    render(
      <MeasurementEditor
        vin={VIN}
        overview={OVERVIEW}
        measurement={{ ...OLD_PADS, outer_pad_mm: '' }}
        brakeType="disc"
        open
        onClose={vi.fn()}
      />,
      { wrapper: withConfirm },
    )
    expect((document.getElementById('brake-measurement-edit-outer_pad_mm') as HTMLInputElement).value).toBe('')
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    expect(updateMeasurementMock.mock.calls[0][0]).toMatchObject({ id: 10, inner_pad_mm: 2.5, outer_pad_mm: null })
  })
})

describe('JobEditor', () => {
  it('refuses a job that does nothing', () => {
    render(<JobEditor vin={VIN} overview={OVERVIEW} job={JOB} open onClose={vi.fn()} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: 'brakes.surfaceNone' }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    expect(updateJobMock).not.toHaveBeenCalled()
  })

  it('sends the corrected job', () => {
    render(<JobEditor vin={VIN} overview={OVERVIEW} job={JOB} open onClose={vi.fn()} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.surfaceReplaced' }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    expect(updateJobMock.mock.calls[0][0]).toMatchObject({
      id: 7,
      performed_on: '2026-09-10',
      friction_replaced: true,
      surface: 'replaced',
      odometer_km: 47000,
    })
  })
})

describe('MeasurementEditor on an axle with no brakes', () => {
  // A trailer: no odometer, and the rear set to no brakes after these readings.
  const TRAILER: BrakeOverview = { ...OVERVIEW, tracks_distance: false, wheel_layout: 'trailer_tandem', no_brakes_allowed: true }
  const DRUMS = { id: 21, position: 'RL' as const, recorded_at: '2026-05-01', shoe_mm: '3.00', drum_mm: '230.00', notes: 'before' }
  const DISCS = { id: 22, position: 'RL' as const, recorded_at: '2026-05-01', inner_pad_mm: '6.00', rotor_mm: '24.00', notes: 'before' }
  const FIGURES = ['inner_pad_mm', 'outer_pad_mm', 'rotor_mm', 'shoe_mm', 'drum_mm']

  it.each([
    ['drum', DRUMS],
    ['disc', DISCS],
  ])("editing a no-brake axle's measurement does not crash (%s figures from before)", (_type, measurement) => {
    render(
      <MeasurementEditor vin={VIN} overview={TRAILER} measurement={measurement} brakeType="none" open onClose={vi.fn()} />,
      { wrapper: withConfirm },
    )
    // Date and notes only: the server takes no figure on a no-brake axle.
    expect(document.getElementById('brake-measurement-edit-date')).not.toBeNull()
    for (const name of FIGURES) expect(document.getElementById(`brake-measurement-edit-${name}`)).toBeNull()
    expect(screen.queryAllByText('brakes.otherTypeFigure')).toHaveLength(0)

    fireEvent.change(document.getElementById('brake-measurement-edit-notes') as HTMLInputElement, {
      target: { value: 'pulled the drums' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    expect(updateMeasurementMock).toHaveBeenCalledTimes(1)
    const payload = updateMeasurementMock.mock.calls[0][0]
    expect(payload).toEqual({ id: measurement.id, notes: 'pulled the drums', recorded_at: '2026-05-01' })
    for (const name of FIGURES) expect(payload).not.toHaveProperty(name)
  })
})

// #332 review R2-H1: a refresh can hide an editor's boxes (the axle set to no brakes,
// or the vehicle no longer tracking distance or hours) while the editor keeps their
// text. A switch then must still move it to the new notation.
describe('brake editors: text kept for boxes a refresh hid', () => {
  afterEach(() => {
    act(() => {
      setActiveDecimalSeparator(null)
    })
  })
  const box = (id: string) => document.getElementById(id) as HTMLInputElement | null
  const untracked: BrakeOverview = { ...OVERVIEW, tracks_distance: false, tracks_hours: false }
  const withHours: BrakeOverview = { ...OVERVIEW, tracks_hours: true }

  it('MeasurementEditor: its figures and odometer come back in the new notation', () => {
    const editor = (overview: BrakeOverview, brakeType: 'disc' | 'none') => (
      <MeasurementEditor vin={VIN} overview={overview} measurement={OLD_PADS} brakeType={brakeType} open onClose={vi.fn()} />
    )
    const view = render(editor(withHours, 'disc'), { wrapper: withConfirm })
    expect(box('brake-measurement-edit-inner_pad_mm')).toHaveValue('2.5')
    fireEvent.change(box('brake-measurement-edit-odometer') as HTMLInputElement, { target: { value: '1.250' } })
    fireEvent.change(box('brake-measurement-edit-hours') as HTMLInputElement, { target: { value: '12.5' } })
    view.rerender(editor(untracked, 'none'))
    expect(box('brake-measurement-edit-inner_pad_mm')).toBeNull()
    expect(box('brake-measurement-edit-odometer')).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    view.rerender(editor(withHours, 'disc'))

    expect(box('brake-measurement-edit-inner_pad_mm')).toHaveValue('2,5')
    expect(box('brake-measurement-edit-odometer')).toHaveValue('1,250')
    expect(box('brake-measurement-edit-hours')).toHaveValue('12,5')
  })

  it('JobEditor: its odometer and hours come back in the new notation', () => {
    const editor = (overview: BrakeOverview) => <JobEditor vin={VIN} overview={overview} job={JOB} open onClose={vi.fn()} />
    const view = render(editor(withHours), { wrapper: withConfirm })
    fireEvent.change(box('brake-job-edit-odometer') as HTMLInputElement, { target: { value: '1.250' } })
    fireEvent.change(box('brake-job-edit-hours') as HTMLInputElement, { target: { value: '12.5' } })
    view.rerender(editor(untracked))
    expect(box('brake-job-edit-odometer')).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    view.rerender(editor(withHours))

    expect(box('brake-job-edit-odometer')).toHaveValue('1,250')
    expect(box('brake-job-edit-hours')).toHaveValue('12,5')
  })
})
