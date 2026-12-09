import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '../../__tests__/test-utils'
import { fireEvent, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { Reminder } from '../../types/reminder'

const createMock = vi.fn().mockResolvedValue({})
const updateMock = vi.fn().mockResolvedValue({})
vi.mock('../../hooks/useReminders', () => ({
  useCreateReminder: () => ({ mutateAsync: createMock }),
  useUpdateReminder: () => ({ mutateAsync: updateMock }),
}))
// The imperial PRESET, resolved set included: `useUnitFormat` reads `units`,
// and a mock that supplied only the collapsed `system` would hand the form an
// undefined set. Mixed sets, where `system` and `units.distance` disagree, are
// exercised in ReminderForm.mixedUnits.test.tsx.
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
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// Task 15 — ReminderForm now fetches the vehicle for usage_unit/secondary_usage_enabled
// (mirrors FuelRecordForm/ServiceVisitForm). This suite is all date-type reminders on a
// distance-tracking (default) vehicle, so a resolved-but-empty response is enough — the
// ReminderForm.hours.test.tsx suite exercises the hours-specific behavior.
const mockedApiGet = vi.fn().mockResolvedValue({ data: { usage_unit: 'distance', secondary_usage_enabled: false } })
vi.mock('../../services/api', () => ({
  default: { get: (...args: unknown[]) => mockedApiGet(...args) },
}))

import ReminderForm from '../ReminderForm'

const reminder = {
  id: 3, vin: 'V1', title: 'Registration', reminder_type: 'date', status: 'pending',
  due_date: '2026-09-01', due_mileage_km: null, estimated_due_date: null, notes: null,
  line_item_id: null, last_notified_at: null,
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
} as unknown as Reminder

/**
 * Current odometer in canonical km: a fixed baseline, passed directly as a
 * prop rather than computed here. Nothing in this file asserts its own
 * mile display, so its exact value is arbitrary.
 */
const CURRENT_KM = 241363.99

// Saving flips the submit button to "saving" and back once the mutation
// settles. Waiting for it to come back lets the save's last updates land
// inside the test.
const saveSettled = (label: string): Promise<HTMLElement> => screen.findByRole('button', { name: label })

beforeEach(() => vi.clearAllMocks())

describe('ReminderForm — create vs update routing (SDQ-C)', () => {
  it('a valid date-type create fires the create mutation with the EXACT payload and NOT update (fails if create is unwired, misfields the payload, or routes to update)', async () => {
    const user = userEvent.setup()
    const onSuccess = vi.fn()
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={onSuccess} />)
    await user.type(screen.getByLabelText('common:title *'), 'Oil change')  // type defaults to 'date' → due-date field shows
    fireEvent.change(screen.getByLabelText('reminder.dueDate *'), { target: { value: '2026-06-01' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await saveSettled('common:create')
    await vi.waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    // strict payload — a date-type reminder leaves due_mileage_km/due_hours/notes undefined (never objectContaining, LD6)
    expect(createMock.mock.calls[0][0]).toStrictEqual({
      title: 'Oil change', reminder_type: 'date', due_date: '2026-06-01', due_mileage_km: undefined, due_hours: undefined, notes: undefined,
    })
    expect(updateMock).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1))
  })

  it('editing a date-type reminder fires the update mutation with id + the EXACT payload and NOT create (fails if edit is unwired, drops id, or routes to create)', async () => {
    const onSuccess = vi.fn()
    render(<ReminderForm vin="V1" reminder={reminder} currentMileage={null} onClose={vi.fn()} onSuccess={onSuccess} />)
    fireEvent.click(screen.getByRole('button', { name: 'common:update' }))
    await saveSettled('common:update')
    await vi.waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1))
    // The unused targets and the empty notes post null, which on an update is
    // "none"; undefined would keep whatever was stored.
    expect(updateMock.mock.calls[0][0]).toStrictEqual({
      id: 3, title: 'Registration', reminder_type: 'date', due_date: '2026-09-01', due_mileage_km: null, due_hours: null, notes: null,
    })
    expect(createMock).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1))
  })

  it('submitting with an empty title shows the title-required error and calls NEITHER mutation (fails if the required guard is dropped)', () => {
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    expect(screen.getByText('reminder.titleRequired')).toBeInTheDocument()
    expect(createMock).not.toHaveBeenCalled()
    expect(updateMock).not.toHaveBeenCalled()
  })
})

// Task 10 addendum — the coordinator flagged that 10a's catch-block rewrite
// (parseApiError(err).fieldErrors -> fieldErrors map, else setError(...))
// gained real branching (the problems.length>0 test, the fieldErrors state,
// the render wiring) with zero test coverage. This is the same class of gap
// that hid a live bug in Task 7/9 — a non-422 failure showing NOTHING to the
// user — for two more tasks after a reviewer flagged it as Minor and it was
// deferred. Both branches are fenced here on the real create-mutation path.
describe('ReminderForm — server-side error wiring (Task 10 addendum)', () => {
  const fillMinimal = () => {
    fireEvent.change(screen.getByLabelText('common:title *'), { target: { value: 'Oil change' } })
    fireEvent.change(screen.getByLabelText('reminder.dueDate *'), { target: { value: '2026-06-01' } })
  }

  it('a 422 naming "notes" lands its message on the notes field (fails if the fieldErrors map is not wired to the Field)', async () => {
    createMock.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: { error: true, message: 'Validation error', details: [{ type: 'string_too_long', loc: ['body', 'notes'], msg: 'Notes must be 2000 characters or fewer' }] },
      },
    })
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    fillMinimal()
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await saveSettled('common:create')

    await vi.waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Notes must be 2000 characters or fewer')
    expect(alert.id).toBe('reminder-notes-error')
  })

  it('a non-422 failure (network error) still shows the banner instead of staying silent (regression fence for the Task 7/9 silent-failure bug)', async () => {
    createMock.mockRejectedValueOnce(new Error('Network Error'))
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    fillMinimal()
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await saveSettled('common:create')

    await vi.waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => expect(screen.getByText('Failed to reminder.saveAction. Network Error')).toBeInTheDocument())
  })

  // Final-review I4 regression fence: a 422 naming a field with NO render
  // target (reminder_type is a button group, not a Field) used to write to
  // fieldErrors state, render nothing for it, and — because the old gate was
  // `problems.length > 0 ? fieldErrors : setError(...)` — suppress the banner
  // too. The fix (applyControlledFieldErrors's attached/unhandled split) must
  // surface SOMETHING when a problem is left over even though another
  // problem DID attach.
  it('a 422 with one mapped field and one unmapped field still shows the banner for the unmapped one (fails if the silent-failure gate regresses)', async () => {
    createMock.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: {
          error: true, message: 'Validation error', details: [
            { type: 'string_too_long', loc: ['body', 'notes'], msg: 'Notes must be 2000 characters or fewer' },
            { type: 'enum', loc: ['body', 'reminder_type'], msg: 'Invalid reminder type' },
          ],
        },
      },
    })
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    fillMinimal()
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await saveSettled('common:create')

    await vi.waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    // The mapped field still gets its own message...
    await vi.waitFor(() =>
      expect(screen.getByText('Notes must be 2000 characters or fewer')).toBeInTheDocument()
    )
    // ...AND the unmapped reminder_type problem must not vanish silently —
    // it has to surface via the generic action-failed banner.
    expect(screen.getByText('Failed to reminder.saveAction. Please check your input.')).toBeInTheDocument()
  })

  it('a 422 naming ONLY an unmapped field shows the banner, not silence (fails if attached.length===0 check regresses)', async () => {
    createMock.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: {
          error: true, message: 'Validation error', details: [{ type: 'enum', loc: ['body', 'reminder_type'], msg: 'Invalid reminder type' }],
        },
      },
    })
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    fillMinimal()
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await saveSettled('common:create')

    await vi.waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('Failed to reminder.saveAction. Please check your input.')).toBeInTheDocument()
  })
})

describe('ReminderForm — from last service mileage baseline', () => {
  const typeMileage = () =>
    fireEvent.click(screen.getByText('reminderForm.typeMileage').closest('button') as HTMLElement)

  it('From now (default) still submits current + interval as absolute due_mileage_km', async () => {
    const user = userEvent.setup()
    render(
      <ReminderForm
        vin="V1"
        currentMileage={CURRENT_KM}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
      />,
    )
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    await user.type(screen.getByLabelText('common:title *'), 'Oil change')
    typeMileage()
    expect(screen.getByRole('button', { name: 'reminderForm.modeFromNow' })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('reminder.distanceUntilDue * (mi)'), { target: { value: '5000' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    expect(createMock.mock.calls[0][0]).toStrictEqual({
      title: 'Oil change',
      reminder_type: 'mileage',
      due_date: undefined,
      // 241363.99 + (5000 mi x 1.609344 = 8046.72) = 249410.71
      due_mileage_km: 249410.71,
      due_hours: undefined,
      notes: undefined,
    })
  })

  it('a server bound on the target reads as an interval in miles under the field', async () => {
    // The bound is on the absolute target: (99999999.99 - 241363.99) km past
    // the current reading is 61987142.6 mi, floored so the server takes it.
    createMock.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: {
          error: true,
          message: 'Validation error',
          details: [{
            type: 'less_than_equal',
            loc: ['body', 'due_mileage_km'],
            msg: 'Input should be less than or equal to 99999999.99',
            ctx: { le: 99999999.99 },
          }],
        },
      },
    })
    render(<ReminderForm vin="V1" currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    fireEvent.change(screen.getByLabelText('common:title *'), { target: { value: 'Oil change' } })
    typeMileage()
    fireEvent.change(screen.getByLabelText('reminder.distanceUntilDue * (mi)'), { target: { value: '99999999' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(document.getElementById('reminder-mileage-error')).toHaveTextContent('Must be at most 61,987,142 mi')
    )
  })

  const boundOnTarget = {
    isAxiosError: true,
    message: 'Request failed with status code 422',
    response: {
      status: 422,
      data: {
        error: true,
        message: 'Validation error',
        details: [{
          type: 'less_than_equal',
          loc: ['body', 'due_mileage_km'],
          msg: 'Input should be less than or equal to 99999999.99',
          ctx: { le: 99999999.99 },
        }],
      },
    },
  }

  it('from the last service, the bound counts from that reading', async () => {
    // 99999999.99 km is 62137119.2 mi; past the last-done 142965 mi that leaves 61994154.2.
    createMock.mockRejectedValueOnce(boundOnTarget)
    render(<ReminderForm vin="V1" currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    fireEvent.change(screen.getByLabelText('common:title *'), { target: { value: 'Oil change' } })
    typeMileage()
    fireEvent.click(screen.getByRole('button', { name: 'reminderForm.modeFromLast' }))
    fireEvent.change(screen.getByLabelText('reminder.lastDoneMileage * (mi)'), { target: { value: '142965' } })
    fireEvent.change(screen.getByLabelText('reminder.mileageInterval * (mi)'), { target: { value: '99999999' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(document.getElementById('reminder-mileage-error')).toHaveTextContent('Must be at most 61,994,154 mi')
    )
  })

  it('an untouched edit counts the bound from the current reading, as the field shows it', async () => {
    updateMock.mockRejectedValueOnce(boundOnTarget)
    const stored = { ...reminder, reminder_type: 'mileage', due_date: null, due_mileage_km: '250000' } as unknown as Reminder
    render(<ReminderForm vin="V1" reminder={stored} currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())
    fireEvent.click(screen.getByRole('button', { name: 'common:update' }))

    await waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1))
    // The stored target goes back as is, so the save really was untouched.
    expect(updateMock.mock.calls[0][0]).toMatchObject({ due_mileage_km: 250000 })
    await waitFor(() =>
      expect(document.getElementById('reminder-mileage-error')).toHaveTextContent('Must be at most 61,987,142 mi')
    )
  })

  it('a negative distance that still leaves a target above zero saves, as it did before', async () => {
    // A reminder for a mark already passed: 241363.99 km less 500 mi (804.672 km).
    render(<ReminderForm vin="V1" currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    fireEvent.change(screen.getByLabelText('common:title *'), { target: { value: 'Oil change' } })
    typeMileage()
    fireEvent.change(screen.getByLabelText('reminder.distanceUntilDue * (mi)'), { target: { value: '-500' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    expect(createMock.mock.calls[0][0].due_mileage_km).toBeCloseTo(240559.32, 2)
  })

  it('refuses a distance that puts the target at zero or below before it reaches the server', async () => {
    // 241363.99 km is 149,977 mi, so 150,000 mi back is below zero.
    render(<ReminderForm vin="V1" currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    fireEvent.change(screen.getByLabelText('common:title *'), { target: { value: 'Oil change' } })
    typeMileage()
    fireEvent.change(screen.getByLabelText('reminder.distanceUntilDue * (mi)'), { target: { value: '-150000' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    expect(await screen.findByText('reminder.distanceTargetNotPositive')).toBeInTheDocument()
    expect(createMock).not.toHaveBeenCalled()
  })

  it('From last service: last 142965 mi + 5000 → due_mileage_km of 147965 mi (may already be overdue)', async () => {
    const user = userEvent.setup()
    render(
      <ReminderForm
        vin="V1"
        currentMileage={CURRENT_KM}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
      />,
    )
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    await user.type(screen.getByLabelText('common:title *'), 'Oil change')
    typeMileage()
    fireEvent.click(screen.getByRole('button', { name: 'reminderForm.modeFromLast' }))
    fireEvent.change(screen.getByLabelText('reminder.lastDoneMileage * (mi)'), { target: { value: '142965' } })
    fireEvent.change(screen.getByLabelText('reminder.mileageInterval * (mi)'), { target: { value: '5000' } })
    expect(screen.getByText(/reminderForm\.mileageLastOverdueNote/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMock).toHaveBeenCalledTimes(1))
    // 142965 mi x 1.609344 = 230079.86496, + 8046.72 = 238126.58496, and the
    // sum of the two conversions is not itself re-normalised, so the wire
    // value carries IEEE 754's last digits.
    expect(createMock.mock.calls[0][0]).toStrictEqual({
      title: 'Oil change',
      reminder_type: 'mileage',
      due_date: undefined,
      due_mileage_km: 238126.58496,
      due_hours: undefined,
      notes: undefined,
    })
  })

  it('rejects last done mileage greater than current odometer', async () => {
    const user = userEvent.setup()
    render(
      <ReminderForm
        vin="V1"
        currentMileage={CURRENT_KM}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
      />,
    )
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalled())

    await user.type(screen.getByLabelText('common:title *'), 'Oil change')
    typeMileage()
    fireEvent.click(screen.getByRole('button', { name: 'reminderForm.modeFromLast' }))
    fireEvent.change(screen.getByLabelText('reminder.lastDoneMileage * (mi)'), { target: { value: '160000' } })
    fireEvent.change(screen.getByLabelText('reminder.mileageInterval * (mi)'), { target: { value: '5000' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))

    expect(screen.getByText('reminder.lastDoneExceedsCurrentMileage')).toBeInTheDocument()
    expect(createMock).not.toHaveBeenCalled()
  })
})

describe('ReminderForm — baseline mode toggles expose state to assistive tech', () => {
  it('marks the active reminder type with aria-pressed, not colour alone', () => {
    render(<ReminderForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    const group = screen.getByRole('group', { name: 'reminder.reminderType' })
    const pressed = within(group)
      .getAllByRole('button')
      .filter((b) => b.getAttribute('aria-pressed') === 'true')
    // Exactly one type is selected at a time, and it says so.
    expect(pressed).toHaveLength(1)
  })

  it('moves aria-pressed when the mileage baseline mode changes', async () => {
    const user = userEvent.setup()
    render(
      <ReminderForm
        vin="V1"
        currentMileage={CURRENT_KM}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
      />
    )
    // The baseline toggle only renders for mileage-bearing reminder types.
    await user.click(screen.getByText('reminderForm.typeMileage'))

    const group = await screen.findByRole('group', { name: 'reminder.mileageBaseline' })
    const fromNow = within(group).getByText('reminderForm.modeFromNow')
    const fromLast = within(group).getByText('reminderForm.modeFromLast')

    expect(fromNow).toHaveAttribute('aria-pressed', 'true')
    expect(fromLast).toHaveAttribute('aria-pressed', 'false')

    await user.click(fromLast)
    expect(fromLast).toHaveAttribute('aria-pressed', 'true')
    expect(fromNow).toHaveAttribute('aria-pressed', 'false')
  })
})

describe('ReminderForm: clearing on edit', () => {
  it('switching a date-and-mileage reminder to date-only posts null for the mileage target', async () => {
    const user = userEvent.setup()
    const both = { ...reminder, id: 5, reminder_type: 'both', due_mileage_km: '8046.72' } as unknown as Reminder
    render(<ReminderForm vin="V1" reminder={both} currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const group = screen.getByRole('group', { name: 'reminder.reminderType' })
    await user.click(within(group).getByRole('button', { name: /reminderForm\.typeDate\b/ }))
    fireEvent.click(screen.getByRole('button', { name: 'common:update' }))
    await saveSettled('common:update')
    await vi.waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1))
    // Left out, the old target stayed on a date-only reminder, and a smart
    // reminder switched from mileage to hours kept both and got a 422.
    expect(updateMock.mock.calls[0][0]).toMatchObject({ reminder_type: 'date', due_mileage_km: null, due_hours: null })
  })

  it('switching a date-and-mileage reminder to mileage-only posts null for the date', async () => {
    const user = userEvent.setup()
    const both = { ...reminder, id: 6, reminder_type: 'both', due_date: '2026-06-01', due_mileage_km: '8046.72' } as unknown as Reminder
    render(<ReminderForm vin="V1" reminder={both} currentMileage={CURRENT_KM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const group = screen.getByRole('group', { name: 'reminder.reminderType' })
    await user.click(within(group).getByRole('button', { name: /reminderForm\.typeMileage\b/ }))
    fireEvent.click(screen.getByRole('button', { name: 'common:update' }))
    await saveSettled('common:update')
    await vi.waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1))
    // The hidden date field keeps its value across the switch; posted, it left
    // a mileage reminder overdue on a date the user had removed.
    expect(updateMock.mock.calls[0][0]).toMatchObject({ reminder_type: 'mileage', due_date: null })
  })

  it('clearing the notes posts null', async () => {
    const user = userEvent.setup()
    const noted = { ...reminder, notes: 'old note' } as unknown as Reminder
    render(<ReminderForm vin="V1" reminder={noted} currentMileage={null} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.clear(document.getElementById('reminder-notes') as HTMLTextAreaElement)
    fireEvent.click(screen.getByRole('button', { name: 'common:update' }))
    await saveSettled('common:update')
    await vi.waitFor(() => expect(updateMock).toHaveBeenCalledTimes(1))
    expect(updateMock.mock.calls[0][0].notes).toBeNull()
  })
})
