/**
 * The tire check: one reading per mounted tire, saved whole or not at all.
 *
 * The real hook and the real unit hooks run; only api.post and the account are
 * stubbed, so every assertion is about the body that would reach the server.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactElement, ReactNode } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import api from '@/services/api'
import { createTestQueryClient } from '../../../__tests__/queryClient'
import { FOUR_LAYOUT, IMPERIAL_UNITS, METRIC_UNITS } from '../../../__tests__/factories'
import { VehicleUnitScope, type VehicleDistanceUnit } from '../../../contexts/VehicleUnitScope'
import type { Tire, TireListResponse, TirePosition } from '../../../types/tire'
import type { UnitSet } from '../../../types/units'
import { formatDateForInput } from '../../../utils/dateUtils'
import { getActionErrorMessage } from '../../../utils/httpErrorHandler'

// The account's units, per test. The real useUnitPreference reads them.
const account = vi.hoisted(() => ({ units: null as UnitSet | null }))
vi.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { unit_preference: 'custom', show_both_units: false, resolved_units: account.units },
    isAuthenticated: true,
    defaultUnitPrefs: null,
  }),
}))
vi.mock('../../../hooks/queries/useOdometerRecords', () => ({
  useNearestOdometer: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('../../../hooks/queries/useHoursRecords', () => ({
  useNearestHours: () => ({ data: undefined, isSuccess: false }),
}))
const toastError = vi.fn()
const toastSuccess = vi.fn()
vi.mock('sonner', () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}))

import TireCheckDrawer, { mountedInLayoutOrder } from '../TireCheckDrawer'

const VIN = '1HGCM82633A004352'
const LIST_KEY = ['tires', VIN, false]

function tire(id: number, position: TirePosition, overrides: Partial<Tire> = {}): Tire {
  return {
    id,
    vin: VIN,
    position,
    below_threshold: false,
    created_at: '2026-01-01T00:00:00',
    min_tread_mm: '2.00',
    usage_axis: 'distance',
    pressure_kpa: '240.00',
    ...overrides,
  }
}

function list(tires: Tire[], overrides: Partial<TireListResponse> = {}): TireListResponse {
  return {
    tires,
    total: tires.length,
    tracks_distance: true,
    tracks_hours: false,
    usage_axis: 'distance',
    ...FOUR_LAYOUT,
    ...overrides,
  }
}

// Handed out out of corner order, so the drawer's order is its own doing.
const FL = tire(11, 'FL')
const FR = tire(12, 'FR')
const RL = tire(13, 'RL')
const RR = tire(14, 'RR')
const FOUR = list([RR, FL, RL, FR])

interface Rendered {
  client: QueryClient
  onClose: ReturnType<typeof vi.fn>
  rerender: (data: TireListResponse) => void
}

function renderDrawer(data: TireListResponse, distanceUnit: VehicleDistanceUnit = undefined): Rendered {
  const client = createTestQueryClient()
  client.setQueryData(LIST_KEY, data)
  const onClose = vi.fn()
  const wrapper = ({ children }: { children: ReactNode }): ReactElement => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <VehicleUnitScope distanceUnit={distanceUnit}>{children}</VehicleUnitScope>
      </MemoryRouter>
    </QueryClientProvider>
  )
  const view = render(<TireCheckDrawer vin={VIN} data={data} open onClose={onClose} />, { wrapper })
  return {
    client,
    onClose,
    rerender: (next) => view.rerender(<TireCheckDrawer vin={VIN} data={next} open onClose={onClose} />),
  }
}

const dialog = (): HTMLElement => screen.getByRole('dialog')
const fieldsets = (): HTMLElement[] => within(dialog()).getAllByRole('group')
const legendOf = (group: HTMLElement): string => group.querySelector('legend')?.textContent ?? ''
const input = (id: string): HTMLInputElement => document.getElementById(id) as HTMLInputElement
const type = (id: string, value: string): void => {
  fireEvent.change(input(id), { target: { value } })
}
const pressureOf = (tireId: number): string => `tire-check-${tireId}-pressure`
const treadOf = (tireId: number): string => `tire-check-${tireId}-tread`
const save = (): void => {
  fireEvent.click(within(dialog()).getByRole('button', { name: 'common:save' }))
}
const toggleTread = (): void => {
  fireEvent.click(within(dialog()).getByRole('checkbox', { name: 'tireCheck.addTread' }))
}
const posted = (call = 0): Record<string, unknown> => vi.mocked(api.post).mock.calls[call][1] as Record<string, unknown>

const rejection = (status: number, detail: string) => ({
  isAxiosError: true,
  message: `Request failed with status code ${status}`,
  response: { status, data: { detail } },
})

beforeEach(() => {
  account.units = METRIC_UNITS
  toastError.mockReset()
  toastSuccess.mockReset()
  vi.mocked(api.post).mockReset()
  vi.mocked(api.post).mockResolvedValue({ data: FOUR })
})

describe('TireCheckDrawer', () => {
  it('lists mounted tires in layout order and skips stored ones', () => {
    const stored = tire(15, null)
    const retired = tire(16, null, { retired_on: '2026-02-01' })
    renderDrawer(list([RR, stored, FL, retired, RL, FR]))

    expect(fieldsets().map(legendOf)).toEqual([
      'tireList.positions.FL',
      'tireList.positions.FR',
      'tireList.positions.RL',
      'tireList.positions.RR',
    ])
    expect(input(pressureOf(15))).toBeNull()
    expect(input(pressureOf(16))).toBeNull()
  })

  it('sends canonical kPa for psi and km for a km vehicle', async () => {
    // The person reads pressure in psi and distance in miles; this vehicle's odometer is km.
    account.units = IMPERIAL_UNITS
    renderDrawer(FOUR, 'km')

    // The last pressure is a hint, not a value: a blank stays blank.
    expect(input(pressureOf(11)).value).toBe('')
    expect(input(pressureOf(11)).placeholder).toBe('34.8 PSI')

    type(pressureOf(11), '36')
    type('tire-check-odometer', '50000')
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.post).mock.calls[0][0]).toBe(`/vehicles/${VIN}/tires/readings`)
    expect(posted()).toEqual({
      recorded_at: formatDateForInput(),
      odometer_km: 50000,
      // 36 PSI x 6.894757293168361, pinned at TireList.test.tsx:415.
      readings: [{ tire_id: 11, position: 'FL', pressure_kpa: 248.211262554 }],
    })
  })

  it('skips blank tires and sends tread only when the toggle is on', async () => {
    const { client, onClose } = renderDrawer(FOUR)
    expect(input(treadOf(11))).toBeNull()

    type(pressureOf(11), '230')
    type(pressureOf(13), '220')
    toggleTread()
    type(treadOf(11), '6.5')
    type(treadOf(14), '5')
    // Off again: the treads stay typed but hidden, and aren't sent. RR had only a tread.
    toggleTread()
    expect(input(treadOf(11))).toBeNull()
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    expect(posted().readings).toEqual([
      { tire_id: 11, position: 'FL', pressure_kpa: 230 },
      { tire_id: 13, position: 'RL', pressure_kpa: 220 },
    ])
    // Saved: it says so, closes, and the tire views refresh.
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    expect(toastSuccess).toHaveBeenCalledWith('tireCheck.logged')
    expect(client.getQueryState(LIST_KEY)?.isInvalidated).toBe(true)

    toggleTread()
    expect(input(treadOf(11)).value).toBe('6.5')
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2))
    expect(posted(1).readings).toEqual([
      { tire_id: 11, position: 'FL', pressure_kpa: 230, tread_depth_mm: 6.5 },
      { tire_id: 13, position: 'RL', pressure_kpa: 220 },
      { tire_id: 14, position: 'RR', tread_depth_mm: 5 },
    ])
  })

  it('refuses a check with nothing typed', () => {
    renderDrawer(FOUR)
    // A tread behind the closed toggle counts as nothing.
    toggleTread()
    type(treadOf(12), '6')
    toggleTread()
    save()

    expect(api.post).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('tireList.treadOrPressureRequired')
  })

  it('refuses a check with no date', () => {
    renderDrawer(FOUR)
    type('tire-check-date', '')
    type(pressureOf(11), '230')
    save()

    expect(api.post).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('tireList.eventDateRequired')
  })

  it('refuses unreadable text instead of skipping the tire', () => {
    renderDrawer(FOUR)
    type(pressureOf(11), '230')
    type(pressureOf(12), 'abc')
    save()

    expect(api.post).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('numberInput.invalidField')
  })

  it("sends each tire's shown position", async () => {
    // RR's tire sits on a corner this layout doesn't have, and still says where it is.
    const offLayout = tire(17, 'F')
    renderDrawer(list([offLayout, RR, FL, RL, FR]))
    const shown = fieldsets().map((group) => {
      const box = group.querySelector('input') as HTMLInputElement
      fireEvent.change(box, { target: { value: '210' } })
      return { tire_id: Number(box.id.split('-')[2]), position: legendOf(group).replace('tireList.positions.', '') }
    })
    expect(shown.map((entry) => entry.position)).toEqual(['FL', 'FR', 'RL', 'RR', 'F'])
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    expect(posted().readings).toEqual(shown.map((entry) => ({ ...entry, pressure_kpa: 210 })))
  })

  it('refreshes the list and keeps typed values after a stale-tire refusal', async () => {
    for (const [status, detail] of [
      [409, 'RR: tire 14 is no longer at RR'],
      [404, 'A tire in this check is no longer on this vehicle'],
    ] as const) {
      toastError.mockReset()
      toastSuccess.mockReset()
      vi.mocked(api.post).mockReset()
      vi.mocked(api.post).mockRejectedValue(rejection(status, detail))
      const { client, onClose, rerender } = renderDrawer(FOUR)
      type(pressureOf(11), '36')
      type(pressureOf(14), '200')
      save()

      await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1))
      // The server's detail names ids and codes, not corners, so the toast says it plainly.
      expect(toastError).toHaveBeenCalledWith('tireCheck.staleTires')
      expect(client.getQueryState(LIST_KEY)?.isInvalidated).toBe(true)
      expect(onClose).not.toHaveBeenCalled()
      expect(toastSuccess).not.toHaveBeenCalled()

      // The refetch drops RR; what was typed for FL is still there.
      rerender(list([FL, FR, RL]))
      expect(fieldsets().map(legendOf)).toEqual([
        'tireList.positions.FL',
        'tireList.positions.FR',
        'tireList.positions.RL',
      ])
      expect(input(pressureOf(11)).value).toBe('36')
      expect(input(pressureOf(14))).toBeNull()

      // And saving again sends only the tires still on it.
      vi.mocked(api.post).mockResolvedValue({ data: list([FL, FR, RL]) })
      save()
      await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
      expect(posted(1).readings).toEqual([{ tire_id: 11, position: 'FL', pressure_kpa: 36 }])
      expect(toastSuccess).toHaveBeenCalledWith('tireCheck.logged')
      cleanup()
    }
  })

  it('keeps the tires it opened with when the list refreshes behind it', async () => {
    const { rerender } = renderDrawer(FOUR)
    type(pressureOf(11), '230')
    type(pressureOf(14), '200')

    // A background refetch no longer has RR's tire. The check still shows it
    // and sends what was typed; the server says if it's gone.
    rerender(list([FL, FR, RL]))
    expect(fieldsets()).toHaveLength(4)
    expect(input(pressureOf(14)).value).toBe('200')
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    expect(posted().readings).toEqual([
      { tire_id: 11, position: 'FL', pressure_kpa: 230 },
      { tire_id: 14, position: 'RR', pressure_kpa: 200 },
    ])
  })

  it('keeps a figure on its corner when the refreshed list has the tires rotated', async () => {
    vi.mocked(api.post).mockRejectedValueOnce(rejection(409, 'FL: tire 11 is no longer at FL'))
    const { rerender } = renderDrawer(FOUR)
    type(pressureOf(11), '230')
    save()
    await waitFor(() => expect(toastError).toHaveBeenCalledWith('tireCheck.staleTires'))

    // FL and RR swapped: tire 14 is on FL now and tire 11 on RR. The 230 was read off FL.
    rerender(list([tire(11, 'RR'), FR, RL, tire(14, 'FL')]))
    expect(input(pressureOf(14)).value).toBe('230')
    expect(input(pressureOf(11)).value).toBe('')
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2))
    expect(posted(1).readings).toEqual([{ tire_id: 14, position: 'FL', pressure_kpa: 230 }])
  })

  it("names the corner of a refused figure and says the bound in the person's unit", async () => {
    account.units = IMPERIAL_UNITS
    vi.mocked(api.post).mockRejectedValue({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: {
          error: true,
          message: 'Validation error',
          details: [
            {
              type: 'less_than_equal',
              loc: ['body', 'readings', '1', 'pressure_kpa'],
              msg: 'Input should be less than or equal to 1000',
              ctx: { le: 1000 },
            },
            { type: 'date_from_datetime_parsing', loc: ['body', 'recorded_at'], msg: 'Input should be a valid date' },
          ],
        },
      },
    })
    const { onClose } = renderDrawer(FOUR)
    type(pressureOf(11), '36')
    // FR and RL are blank, so RR's reading is the second one sent.
    type(pressureOf(14), '200')
    save()

    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(2))
    expect(toastError).toHaveBeenCalledWith('tireList.positions.RR · tireList.pressureWithUnit: Must be at most 145.0 PSI')
    // The date problem has no tire to name, so it gets the save action's message.
    expect(toastError.mock.calls.some(([text]) => String(text).includes('tireCheck.logAction'))).toBe(true)
    expect(onClose).not.toHaveBeenCalled()
  })

  it('reports any other failure with the save action', async () => {
    const failure = rejection(500, 'boom')
    vi.mocked(api.post).mockRejectedValue(failure)
    const { client, onClose } = renderDrawer(FOUR)
    type(pressureOf(11), '230')
    save()

    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1))
    expect(toastError).toHaveBeenCalledWith(getActionErrorMessage(failure, 'tireCheck.logAction'))
    expect(toastError.mock.calls[0][0]).toContain('tireCheck.logAction')
    expect(client.getQueryState(LIST_KEY)?.isInvalidated).toBe(false)
    expect(onClose).not.toHaveBeenCalled()
  })

  it('sends hours not odometer on an hours vehicle', async () => {
    renderDrawer(list([FL, FR, RL, RR], { tracks_distance: false, tracks_hours: true, usage_axis: 'hours' }))
    expect(input('tire-check-odometer')).toBeNull()

    type('tire-check-hours', '1234.5')
    type(pressureOf(11), '230')
    save()

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    expect(posted().engine_hours).toBe(1234.5)
    expect(posted()).not.toHaveProperty('odometer_km')
  })

  it('shows the no-tires message when nothing is mounted', () => {
    const { onClose } = renderDrawer(list([tire(15, null), tire(16, null, { retired_on: '2026-02-01' })]))

    expect(within(dialog()).getByText('tireCheck.noTires')).toBeInTheDocument()
    expect(within(dialog()).getByRole('link', { name: 'tireCheck.goToTires' })).toHaveAttribute(
      'href',
      `/vehicles/${VIN}?tab=tires`
    )
    expect(within(dialog()).queryAllByRole('group')).toHaveLength(0)
    expect(within(dialog()).queryByRole('button', { name: 'common:save' })).toBeNull()
    expect(within(dialog()).queryByRole('button', { name: 'common:cancel' })).toBeNull()
    expect(within(dialog()).queryByRole('checkbox', { name: 'tireCheck.addTread' })).toBeNull()

    // The footer's one button closes it, like the header's X.
    const closers = within(dialog()).getAllByRole('button', { name: 'common:close' })
    fireEvent.click(closers[closers.length - 1])
    expect(onClose).toHaveBeenCalled()
  })
})

describe('mountedInLayoutOrder', () => {
  it('leaves out a retired tire that still names its corner', () => {
    // An older row kept its corner when it was retired.
    const kept = tire(16, 'RR', { retired_on: '2026-01-01' })
    expect(mountedInLayoutOrder([kept, FL], FOUR.positions).map((each) => each.id)).toEqual([11])
  })
})

// #332 F-4: turning tread off hides its boxes while their text stays in the
// drawer. A Number format switch while they're hidden must not bring 6.500
// back reading as 6500.
describe('TireCheckDrawer: a tread hidden through a Number format switch', () => {
  afterEach(() => {
    act(() => {
      setActiveDecimalSeparator(null)
    })
  })

  it('comes back in the new notation and sends the same number', async () => {
    renderDrawer(FOUR)
    toggleTread()
    type(treadOf(11), '6.500')
    toggleTread()
    expect(input(treadOf(11))).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    toggleTread()

    expect(input(treadOf(11))).toHaveValue('6,500')
    save()
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    expect(posted().readings).toEqual([{ tire_id: 11, position: 'FL', tread_depth_mm: 6.5 }])
  })
})

// #332 review R2-H1: a refresh where the vehicle stops tracking distance or hours
// hides those boxes while the drawer keeps their text.
describe('TireCheckDrawer: an odometer and hours a refresh hid', () => {
  afterEach(() => {
    act(() => {
      setActiveDecimalSeparator(null)
    })
  })

  it('come back in the new notation', () => {
    const both = list([RR, FL, RL, FR], { tracks_hours: true })
    const view = renderDrawer(both)
    type('tire-check-odometer', '1.250')
    type('tire-check-hours', '12.5')
    view.rerender(list([RR, FL, RL, FR], { tracks_distance: false }))
    expect(input('tire-check-odometer')).toBeNull()
    expect(input('tire-check-hours')).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    view.rerender(both)

    expect(input('tire-check-odometer')).toHaveValue('1,250')
    expect(input('tire-check-hours')).toHaveValue('12,5')
  })
})
