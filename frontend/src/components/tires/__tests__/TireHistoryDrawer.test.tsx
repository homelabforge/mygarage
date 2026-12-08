import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type React from 'react'
import { render, screen, fireEvent, within } from '@testing-library/react'

const useDeleteReadingMock = vi.fn()
vi.mock('../../../hooks/queries/useTires', () => ({
  useDeleteTireReading: () => useDeleteReadingMock(),
}))

const getActionErrorMessageMock = vi.fn()
vi.mock('../../../utils/httpErrorHandler', () => ({
  getActionErrorMessage: (...args: unknown[]) => getActionErrorMessageMock(...args),
}))

const toastSuccess = vi.fn()
const toastError = vi.fn()
vi.mock('sonner', () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}))

vi.mock('../../../hooks/useUnitPreference', () => ({
  useUnitPreference: () => ({
    system: 'metric',
    showBoth: false,
    gallonStandard: 'us',
    units: {
      consumption: 'l_100km',
      distance: 'km',
      length: 'm',
      mass: 'kg',
      pressure: 'kpa',
      secondary_gallon: 'us',
      speed: 'kmh',
      temperature: 'c',
      torque: 'nm',
      tread: 'mm',
      volume: 'L',
    },
  }),
}))

/* The global mock hands back bare keys and drops the values, so a period's
   bounds never reach the page. The trailer tests flip this to the real English
   to read them; every other test still gets bare keys. */
const i18n = vi.hoisted(() => ({ english: false }))
vi.mock('react-i18next', async () => {
  const { enT } = await import('@/__tests__/i18nEn')
  const lang = { language: 'en', changeLanguage: () => Promise.resolve() }
  const bare = (key: string): string => key
  const english = new Map<string, ReturnType<typeof enT>>()
  return {
    useTranslation: (ns = 'common') => {
      if (!i18n.english) return { t: bare, i18n: lang }
      const t = english.get(ns) ?? enT(ns, { strict: true })
      english.set(ns, t)
      return { t, i18n: lang }
    },
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

import TireHistoryDrawer, { needsFix, needsOdometer } from '../TireHistoryDrawer'
import { answerConfirm, escapeConfirm, withConfirm } from '../../../__tests__/confirmHelpers'
import { formatDateForDisplay } from '../../../utils/dateUtils'

const VIN = '1HGCM82633A004352'
const labelFor = (p: string | null | undefined) => (p == null ? 'stored' : `pos-${p}`)

const ASSUMED = {
  id: 1,
  position: 'FL',
  mounted_on: null,
  dismounted_on: '2026-01-15',
  mounted_odometer_km: null,
  dismounted_odometer_km: '3000.00',
  is_assumed: true,
  observed_active_on: '2025-09-04',
  notes: null,
}
const OPEN = {
  id: 2,
  position: 'FL',
  mounted_on: '2026-01-15',
  dismounted_on: null,
  mounted_odometer_km: '3000.00',
  dismounted_odometer_km: null,
  is_assumed: false,
  observed_active_on: null,
  notes: 'winter set',
}
const tire = (overrides: Record<string, unknown> = {}) => ({
  id: 9,
  vin: VIN,
  position: 'FL',
  brand: 'Nokian',
  min_tread_mm: '2.0',
  below_threshold: false,
  installed_date: null,
  blocking_period_ids: [1],
  mount_periods: [ASSUMED, OPEN],
  readings: [],
  created_at: '2026-01-01T00:00:00',
  ...overrides,
})

const drawer = () => within(screen.getByRole('dialog'))

const mutate = vi.fn()
beforeEach(() => {
  mutate.mockReset()
  toastSuccess.mockReset()
  toastError.mockReset()
  useDeleteReadingMock.mockReturnValue({ mutate, isPending: false })
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('TireHistoryDrawer', () => {
  it('lists periods oldest first with the badges each one earns', () => {
    render(<TireHistoryDrawer tire={tire() as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    expect(drawer().getByText('tireList.firstInstalledUnknown')).toBeInTheDocument()
    const rows = drawer().getAllByTestId(/^period-/)
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual(['period-1', 'period-2'])
    const first = within(rows[0])
    expect(first.getByText('tireList.periodRange')).toBeInTheDocument()
    expect(first.getByText('tireList.periodAssumed')).toBeInTheDocument()
    expect(first.getByText('tireList.periodNeedsOdometer')).toBeInTheDocument()
    const second = within(rows[1])
    expect(second.getByText('tireList.periodSince')).toBeInTheDocument()
    expect(second.queryByText('tireList.periodAssumed')).toBeNull()
    expect(second.queryByText(/tireList\.period(NeedsOdometer|Check)/)).toBeNull()
    expect(second.getByText('winter set')).toBeInTheDocument()
  })

  it('a fully bounded blocking period is a fault, not a gap', () => {
    const faulted = { ...OPEN, id: 3, dismounted_on: '2026-02-01', dismounted_odometer_km: '2500.00' }
    render(<TireHistoryDrawer tire={tire({ mount_periods: [faulted], blocking_period_ids: [3] }) as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    expect(drawer().getByText('tireList.periodCheck')).toBeInTheDocument()
    expect(needsOdometer(faulted as never)).toBe(false)
    expect(needsOdometer(ASSUMED as never)).toBe(true)
  })

  it('an open, blocking period with a known mount odometer needs no odometer', () => {
    // Pins the guard's actual job: a currently-mounted tire has no dismount
    // odometer yet by definition (it hasn't come off), and must never be
    // told to supply one just because some other property makes it a
    // blocker. `dismounted_on == null` short-circuits the guard before
    // `dismounted_odometer_km` is ever inspected.
    const openBlocking = { ...OPEN, id: 4 }
    expect(needsOdometer(openBlocking as never)).toBe(false)
  })

  it('a closed period missing its closing odometer needs one', () => {
    // Pins the branch's true outcome directly: a period that closed but
    // never recorded the odometer at that moment genuinely needs one.
    const closedMissingDismountOdometer = {
      ...OPEN,
      id: 5,
      dismounted_on: '2026-02-01',
      dismounted_odometer_km: null,
    }
    expect(needsOdometer(closedMissingDismountOdometer as never)).toBe(true)
  })

  it('names the first installation when it is known', () => {
    render(<TireHistoryDrawer tire={tire({ installed_date: '2024-11-02', mount_periods: [{ ...OPEN, mounted_on: '2024-11-02' }] }) as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    expect(drawer().getByText('tireList.firstInstalled')).toBeInTheDocument()
  })

  it('Edit hands the row\'s period to the caller', () => {
    const onEditPeriod = vi.fn()
    render(<TireHistoryDrawer tire={tire() as never} open onClose={vi.fn()} onEditPeriod={onEditPeriod} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(within(drawer().getByTestId('period-2')).getByText('tireList.periodEdit'))
    expect(onEditPeriod).toHaveBeenCalledWith(expect.objectContaining({ id: 2 }))
  })

  it('Add past period calls the caller', () => {
    const onAddPeriod = vi.fn()
    render(<TireHistoryDrawer tire={tire() as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={onAddPeriod} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(drawer().getByText('tireList.addPastPeriod'))
    expect(onAddPeriod).toHaveBeenCalledTimes(1)
  })

  describe('deleting a reading', () => {
    /* Newest first, as the server sends them. */
    const READINGS = [
      { id: 31, tire_id: 9, recorded_at: '2026-03-01', odometer_km: '150000.00', tread_depth_mm: '7.00', pressure_kpa: null, notes: null },
      { id: 30, tire_id: 9, recorded_at: '2026-01-10', odometer_km: '10500.00', tread_depth_mm: '8.00', pressure_kpa: null, notes: null },
    ]
    const renderWithReadings = (onClose = vi.fn()) =>
      render(<TireHistoryDrawer tire={tire({ readings: READINGS }) as never} open onClose={onClose} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    const deleteIn = (readingId: number) =>
      within(drawer().getByTestId(`reading-${readingId}`)).getByRole('button', { name: 'tireList.readingDeleteLabel' })

    it('sends the row\'s tire and reading ids once the confirm is accepted', async () => {
      renderWithReadings()
      fireEvent.click(deleteIn(30))
      await answerConfirm('confirm', 'tireList.readingConfirmDelete')
      expect(mutate).toHaveBeenCalledTimes(1)
      expect(mutate.mock.calls[0][0]).toEqual({ tireId: 9, readingId: 30 })
    })

    it('sends nothing when the confirm is declined', async () => {
      renderWithReadings()
      fireEvent.click(deleteIn(31))
      await answerConfirm('cancel', 'tireList.readingConfirmDelete')
      expect(mutate).not.toHaveBeenCalled()
    })

    // Regression pin: Escape on the confirm must not close the drawer under it.
    it('Escape closes the delete confirm and leaves the drawer open', async () => {
      const onClose = vi.fn()
      renderWithReadings(onClose)
      fireEvent.click(deleteIn(31))
      await escapeConfirm('tireList.readingConfirmDelete')
      expect(onClose).not.toHaveBeenCalled()
      expect(drawer().getByTestId('reading-31')).toBeInTheDocument()
      expect(mutate).not.toHaveBeenCalled()
    })

    it('reads Delete and is disabled while a delete is in flight', () => {
      useDeleteReadingMock.mockReturnValue({ mutate, isPending: true })
      renderWithReadings()
      const button = deleteIn(31)
      expect(button).toHaveTextContent('common:delete')
      expect(button).toBeDisabled()
    })

    it("disables the row's Edit while a delete is in flight", () => {
      useDeleteReadingMock.mockReturnValue({ mutate, isPending: true })
      renderWithReadings()
      const edit = within(drawer().getByTestId('reading-31')).getByRole('button', { name: 'tireList.readingEditLabel' })
      expect(edit).toHaveTextContent('common:edit')
      expect(edit).toBeDisabled()
    })

    it('reports the outcome through the reading keys', async () => {
      renderWithReadings()
      fireEvent.click(deleteIn(31))
      await answerConfirm('confirm', 'tireList.readingConfirmDelete')
      const callbacks = mutate.mock.calls[0][1]
      callbacks.onSuccess()
      expect(toastSuccess).toHaveBeenCalledWith('tireList.readingDeleted')
      const failure = new Error('boom')
      getActionErrorMessageMock.mockReturnValue('the sentence the user reads')
      callbacks.onError(failure)
      expect(getActionErrorMessageMock).toHaveBeenCalledWith(failure, 'tireList.readingDeleteAction')
      expect(toastError).toHaveBeenCalledWith('the sentence the user reads')
    })
  })

  it("hands the row's own reading to onEditReading, and sends no delete", () => {
    const onEditReading = vi.fn()
    const readings = [
      { id: 31, tire_id: 9, recorded_at: '2026-03-01', odometer_km: null, tread_depth_mm: '7.00', pressure_kpa: null, notes: null },
      { id: 30, tire_id: 9, recorded_at: '2026-01-10', odometer_km: null, tread_depth_mm: '8.00', pressure_kpa: null, notes: null },
    ]
    render(<TireHistoryDrawer tire={tire({ readings }) as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={onEditReading} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    const edit = within(drawer().getByTestId('reading-30')).getByRole('button', { name: 'tireList.readingEditLabel' })
    expect(edit).toHaveTextContent('common:edit')
    expect(onEditReading).not.toHaveBeenCalled()
    fireEvent.click(edit)
    expect(onEditReading).toHaveBeenCalledTimes(1)
    expect(onEditReading.mock.calls[0][0]).toMatchObject({ id: 30, recorded_at: '2026-01-10' })
    expect(mutate).not.toHaveBeenCalled()
  })

  it('badges both periods of a contradiction and shows the reason beneath each', () => {
    const fault = { period_id: 1, code: 'overlapping_dates', counterpart_id: 2, message: 'M' }
    render(
      <TireHistoryDrawer
        tire={tire({ blocking_period_ids: [], history_faults: [fault] }) as never}
        open
        onClose={vi.fn()}
        onEditPeriod={vi.fn()}
        onEditReading={vi.fn()}
        onAddPeriod={vi.fn()}
        labelFor={labelFor}
        vin={VIN}
      />,
      { wrapper: withConfirm },
    )
    const first = within(drawer().getByTestId('period-1'))
    const second = within(drawer().getByTestId('period-2'))
    expect(first.getByText('tireList.periodCheck')).toBeInTheDocument()
    expect(second.getByText('tireList.periodCheck')).toBeInTheDocument()
    expect(first.getByTestId('period-1-fault')).toHaveTextContent('M')
    expect(second.getByTestId('period-2-fault')).toHaveTextContent('M')
  })

  it('asks for an odometer only when a blocking period lacks one; a contradiction alone asks for a check', () => {
    // Period 1 has no mount odometer either way. Flagged only by a
    // contradiction, adding an odometer is not the repair, so it reads "check".
    const fault = { period_id: 1, code: 'overlapping_dates', counterpart_id: 2, message: 'M' }
    const { unmount } = render(
      <TireHistoryDrawer
        tire={tire({ blocking_period_ids: [], history_faults: [fault] }) as never}
        open
        onClose={vi.fn()}
        onEditPeriod={vi.fn()}
        onEditReading={vi.fn()}
        onAddPeriod={vi.fn()}
        labelFor={labelFor}
        vin={VIN}
      />,
      { wrapper: withConfirm },
    )
    const faultOnly = within(drawer().getByTestId('period-1'))
    expect(faultOnly.getByText('tireList.periodCheck')).toBeInTheDocument()
    expect(faultOnly.queryByText('tireList.periodNeedsOdometer')).toBeNull()
    unmount()

    render(
      <TireHistoryDrawer
        tire={tire({ blocking_period_ids: [1], history_faults: [fault] }) as never}
        open
        onClose={vi.fn()}
        onEditPeriod={vi.fn()}
        onEditReading={vi.fn()}
        onAddPeriod={vi.fn()}
        labelFor={labelFor}
        vin={VIN}
      />,
      { wrapper: withConfirm },
    )
    const blocking = within(drawer().getByTestId('period-1'))
    expect(blocking.getByText('tireList.periodNeedsOdometer')).toBeInTheDocument()
    expect(blocking.queryByText('tireList.periodCheck')).toBeNull()
  })

  it('shows only the first reason when several contradictions name one period', () => {
    const faults = [
      { period_id: 2, code: 'overlapping_dates', counterpart_id: 1, message: 'first reason' },
      { period_id: 2, code: 'contradicts_reading', counterpart_id: null, message: 'second reason' },
    ]
    render(
      <TireHistoryDrawer
        tire={tire({ blocking_period_ids: [], history_faults: faults }) as never}
        open
        onClose={vi.fn()}
        onEditPeriod={vi.fn()}
        onEditReading={vi.fn()}
        onAddPeriod={vi.fn()}
        labelFor={labelFor}
        vin={VIN}
      />,
      { wrapper: withConfirm },
    )
    expect(drawer().getByTestId('period-2-fault')).toHaveTextContent(/^first reason$/)
    expect(drawer().getByTestId('period-1-fault')).toHaveTextContent(/^first reason$/)
  })

  it('needsFix is true from history_faults alone, true from blocking alone, false from neither', () => {
    expect(
      needsFix(
        tire({
          blocking_period_ids: [],
          history_faults: [{ period_id: 1, code: 'x', counterpart_id: null, message: 'M' }],
        }) as never
      )
    ).toBe(true)
    expect(needsFix(tire({ blocking_period_ids: [1], history_faults: [] }) as never)).toBe(true)
    expect(needsFix(tire({ blocking_period_ids: [], history_faults: [] }) as never)).toBe(false)
  })

  it('still shows the mount history section, with Add past period, when there is nothing recorded yet', () => {
    // A tire never mounted in MyGarage is the feature's main user: no periods
    // and no readings must not hide the one control that can add either.
    render(<TireHistoryDrawer tire={tire({ mount_periods: [], readings: [], blocking_period_ids: [] }) as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    expect(drawer().getByText('tireList.addPastPeriod')).toBeInTheDocument()
    expect(drawer().getByText('tireList.historyNoPeriods')).toBeInTheDocument()
    expect(drawer().getByText('tireList.historyEmpty')).toBeInTheDocument()
  })

  it('Add past period is reachable even with no history at all', () => {
    const onAddPeriod = vi.fn()
    render(<TireHistoryDrawer tire={tire({ mount_periods: [], readings: [], blocking_period_ids: [] }) as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={onAddPeriod} labelFor={labelFor} vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(drawer().getByText('tireList.addPastPeriod'))
    expect(onAddPeriod).toHaveBeenCalledTimes(1)
  })
})

describe('TireHistoryDrawer on a trailer', () => {
  beforeEach(() => {
    i18n.english = true
  })
  afterEach(() => {
    i18n.english = false
  })

  const day = (iso: string): string => formatDateForDisplay(iso)
  const show = (shown: ReturnType<typeof tire>, tracks = { tracksDistance: false, tracksHours: false }): void => {
    render(<TireHistoryDrawer tire={shown as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} {...tracks} />, { wrapper: withConfirm })
  }
  const period = (id: number, overrides: Record<string, unknown>) => ({
    ...OPEN,
    id,
    mounted_odometer_km: null,
    mounted_hours: null,
    dismounted_hours: null,
    notes: null,
    ...overrides,
  })

  it('a period without an odometer shows its date alone', () => {
    const closed = period(1, { mounted_on: '2026-03-01', dismounted_on: '2026-04-01' })
    const current = period(2, { mounted_on: '2026-04-02' })
    show(tire({ installed_date: '2026-03-01', blocking_period_ids: [], mount_periods: [closed, current] }))
    expect(within(drawer().getByTestId('period-1')).getByText(`${day('2026-03-01')} to ${day('2026-04-01')}`)).toBeInTheDocument()
    expect(within(drawer().getByTestId('period-2')).getByText(`since ${day('2026-04-02')}`)).toBeInTheDocument()
    expect(drawer().getByText(`First installed ${day('2026-03-01')}`)).toBeInTheDocument()
    expect(drawer().queryByText(/@|unknown/)).toBeNull()
  })

  it('a period from back when it was a car keeps its odometer', () => {
    // That reading is history, so it stays. Only a missing one goes quiet.
    show(tire({ installed_date: '2026-01-15', blocking_period_ids: [], mount_periods: [period(2, { mounted_on: '2026-01-15', mounted_odometer_km: '30000.00' })] }))
    expect(drawer().getByText(`since ${day('2026-01-15')} @ 30,000 km`)).toBeInTheDocument()
    expect(drawer().getByText(`First installed ${day('2026-01-15')} @ 30,000 km`)).toBeInTheDocument()
  })

  it('a period from back when it was a tractor keeps its hours and asks for no odometer', () => {
    show(tire({ blocking_period_ids: [], mount_periods: [period(2, { mounted_on: '2026-01-15', mounted_hours: '120.0' })] }))
    expect(drawer().getByText(`since ${day('2026-01-15')} @ 120.0 hr`)).toBeInTheDocument()
    expect(drawer().queryByText(/odometer/i)).toBeNull()
  })

  it('a car still says which bound is unknown', () => {
    // Guard, passes before the change: only a vehicle with nothing to read goes quiet.
    show(tire({ installed_date: '2026-04-02', blocking_period_ids: [], mount_periods: [period(2, { mounted_on: '2026-04-02' })] }), { tracksDistance: true, tracksHours: false })
    expect(drawer().getByText(`since ${day('2026-04-02')} @ odometer unknown`)).toBeInTheDocument()
    expect(drawer().getByText(`First installed ${day('2026-04-02')} @ odometer unknown`)).toBeInTheDocument()
  })
})
