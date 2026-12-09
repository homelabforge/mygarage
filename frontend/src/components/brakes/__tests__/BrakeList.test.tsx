import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within, cleanup, waitForElementToBeRemoved } from '@testing-library/react'

import type { BrakeAxle, BrakeCorner, BrakeOverview } from '../../../types/brake'

const useBrakesMock = vi.fn()
const logMock = vi.fn()
const jobMock = vi.fn()
const axleMock = vi.fn()

vi.mock('../../../hooks/queries/useBrakes', () => ({
  useBrakes: () => useBrakesMock(),
  useLogBrakeMeasurements: () => ({ mutate: logMock, isPending: false }),
  useCreateBrakeJob: () => ({ mutate: jobMock, isPending: false }),
  useUpdateBrakeAxle: () => ({ mutateAsync: axleMock, isPending: false }),
  useUpdateBrakeMeasurement: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteBrakeMeasurement: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateBrakeJob: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteBrakeJob: () => ({ mutate: vi.fn(), isPending: false }),
}))

vi.mock('../../../hooks/queries/useOdometerRecords', () => ({
  useNearestOdometer: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('../../../hooks/queries/useHoursRecords', () => ({
  useNearestHours: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

// Miles, so the odometer round trip below runs through a real conversion.
vi.mock('../../../hooks/useUnitPreference', () => {
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({
    system: 'imperial',
    showBoth: false,
    gallonStandard: 'us',
    units: {
      distance: 'mi',
      speed: 'mph',
      length: 'ft',
      volume: 'gal_us',
      consumption: 'mpg_us',
      pressure: 'psi',
      temperature: 'f',
      mass: 'lb',
      torque: 'lbft',
      tread: 'in32',
      secondary_gallon: 'us',
    },
  })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})

import { toast } from 'sonner'

import BrakeList from '../BrakeList'
import { formatDateForDisplay } from '../../../utils/dateUtils'
import { brakeAxle, brakeCorner, brakeOverview } from '../../../__tests__/factories'
import { withConfirm } from '../../../__tests__/confirmHelpers'

const VIN = '1HGCM82633A004352'

function overview(corners: Partial<Record<BrakeCorner['position'], Partial<BrakeCorner>>> = {}): BrakeOverview {
  return brakeOverview({ corners: (['FL', 'FR', 'RL', 'RR'] as const).map((p) => brakeCorner(p, corners[p])) })
}

const field = (id: string): HTMLInputElement => {
  const el = document.getElementById(id)
  if (!(el instanceof HTMLInputElement)) throw new Error(`no input #${id}`)
  return el
}

beforeEach(() => {
  vi.clearAllMocks()
})

// A save that goes through closes setup, and the drawer slides out and goes.
// Waiting for that lets the close land inside the test.
const setupClosed = (): Promise<void> => waitForElementToBeRemoved(() => screen.queryByRole('dialog'))

describe('BrakeList', () => {
  it('groups the four corners by axle and shows each condition', () => {
    useBrakesMock.mockReturnValue({
      data: overview({
        FL: {
          condition: 'due_soon',
          wear_status: 'projected',
          inner_pad_mm: '4.20',
          outer_pad_mm: '6.00',
          thinnest_mm: '4.20',
          projected_usage_remaining: '60000.0',
          measured_on: '2026-09-04',
          measured_odometer_km: '80467.20',
          inner_pad_measured_on: '2026-04-01',
          outer_pad_measured_on: '2026-09-04',
        },
        FR: { condition: 'ok', wear_status: 'insufficient_measurements', inner_pad_mm: '8.00', thinnest_mm: '8.00' },
        RL: { condition: 'replace_now', wear_status: 'at_or_below_minimum', shoe_mm: '1.20', thinnest_mm: '1.20' },
      }),
      isLoading: false,
      error: null,
    })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    expect(screen.getByText('brakes.frontAxle')).toBeInTheDocument()
    expect(screen.getByText('brakes.rearAxle')).toBeInTheDocument()
    expect(screen.getByText('brakes.condition.dueSoon')).toBeInTheDocument()
    expect(screen.getByText('brakes.condition.oneMeasurement')).toBeInTheDocument()
    expect(screen.getByText('brakes.condition.replaceNow')).toBeInTheDocument()
    expect(screen.getByText('brakes.condition.unknown')).toBeInTheDocument()

    // Distances come through the reader's unit: 60,000 km left and the
    // 50,000 mi odometer, never kilometres beside a miles odometer field.
    expect(screen.getByText('~37,282 mi')).toBeInTheDocument()
    expect(screen.getByText(/@ 50,000 mi/)).toBeInTheDocument()

    // The inner pad's figure is April's, carried past an outer-only check: it says so.
    expect(screen.getByText('brakes.carriedPad')).toBeInTheDocument()

    // Pads read against the new thickness: 4.2 of 10 mm, in the band.
    const meters = screen.getAllByRole('progressbar')
    const inner = meters.find((m) => m.getAttribute('aria-valuenow') === '42')
    expect(inner).toBeDefined()
    // The shoe at 1.2 of 5 mm is at or below the 1.5 mm minimum.
    expect(meters.some((m) => m.getAttribute('aria-valuenow') === '24')).toBe(true)
  })

  it('logs every corner that has a figure, in canonical units, and skips blank ones', () => {
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.logMeasurements' }))

    fireEvent.change(field('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(field('brake-log-odometer'), { target: { value: '30000' } })
    fireEvent.change(field('brake-log-FL-inner_pad_mm'), { target: { value: '6.5' } })
    fireEvent.change(field('brake-log-FL-outer_pad_mm'), { target: { value: '7' } })
    fireEvent.change(field('brake-log-RR-shoe_mm'), { target: { value: '3.1' } })
    // A drum corner has no pad fields at all.
    expect(document.getElementById('brake-log-RL-inner_pad_mm')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))

    expect(logMock).toHaveBeenCalledTimes(1)
    const payload = logMock.mock.calls[0][0]
    expect(payload.recorded_at).toBe('2026-10-01')
    expect(payload.odometer_km).toBeCloseTo(48280.32, 2)
    expect(payload.corners).toEqual([
      { position: 'FL', inner_pad_mm: 6.5, outer_pad_mm: 7 },
      { position: 'RR', shoe_mm: 3.1 },
    ])
  })

  it('does not send a batch with nothing in it', () => {
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.logMeasurements' }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    expect(logMock).not.toHaveBeenCalled()
  })

  it('a brake job from a card covers its axle and carries the new pad thickness', () => {
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    const card = screen.getAllByRole('button', { name: 'brakes.historyOpen' })[0].closest('.relative') as HTMLElement
    fireEvent.click(within(card).getByRole('button', { name: 'brakes.brakeJob' }))

    fireEvent.change(field('brake-job-new-front'), { target: { value: '11' } })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.surfaceResurfaced' }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))

    expect(jobMock).toHaveBeenCalledTimes(1)
    const payload = jobMock.mock.calls[0][0]
    expect(payload.friction_replaced).toBe(true)
    expect(payload.surface).toBe('resurfaced')
    expect(payload.corners).toEqual([
      { position: 'FL', new_thickness_mm: 11 },
      { position: 'FR', new_thickness_mm: 11 },
    ])
  })

  it('axle setup saves the axle that changed, starting from its new type’s defaults', async () => {
    axleMock.mockResolvedValue({})
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.axleSetup' }))

    // Front axle: disc to drum.
    const drumChips = screen.getAllByRole('button', { name: 'brakes.drum' })
    fireEvent.click(drumChips[0])
    expect(field('brake-setup-front-min').value).toBe('1.5')
    expect(field('brake-setup-front-new').value).toBe('5')
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    await setupClosed()

    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toEqual({
      axle: 'front',
      brake_type: 'drum',
      min_thickness_mm: 1.5,
      new_thickness_mm: 5,
      rotor_min_mm: null,
      drum_max_mm: null,
    })
  })

  it('axle setup checks every axle against the server’s bounds before saving either', async () => {
    axleMock.mockResolvedValue({})
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.axleSetup' }))

    const refused = async (key: string): Promise<void> => {
      fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
      await Promise.resolve()
      expect(toast.error).toHaveBeenCalledWith(key)
      expect(axleMock).not.toHaveBeenCalled()
      vi.mocked(toast.error).mockClear()
    }
    const type = (id: string, value: string): void => {
      fireEvent.change(field(id), { target: { value } })
    }

    // A fine front change, and a rear drum maximum the server would refuse.
    type('brake-setup-front-min', '2.5')
    type('brake-setup-rear-limit', '-1')
    await refused('brakes.drumMaxOutOfRange')
    type('brake-setup-rear-limit', '230')

    // Pad thicknesses past 50 mm or below zero.
    type('brake-setup-front-new', '51')
    await refused('brakes.thicknessOutOfRange')
    type('brake-setup-front-min', '-1')
    type('brake-setup-front-new', '2')
    await refused('brakes.thicknessOutOfRange')
    type('brake-setup-front-min', '2.5')
    type('brake-setup-front-new', '10')

    // A rotor minimum past 100 mm.
    type('brake-setup-front-limit', '101')
    await refused('brakes.rotorMinOutOfRange')
    type('brake-setup-front-limit', '')

    // New only clears the minimum before the server rounds both to 1.50.
    type('brake-setup-front-min', '1.501')
    type('brake-setup-front-new', '1.504')
    await refused('brakes.newAboveMinimum')
  })

  it('axle setup writes nothing when nothing changed', async () => {
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.axleSetup' }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    await Promise.resolve()
    expect(axleMock).not.toHaveBeenCalled()
  })

  it('says which measurement needs an odometer', () => {
    useBrakesMock.mockReturnValue({
      data: overview({
        // The newest has one; the earlier ones don't.
        FL: { condition: 'ok', wear_status: 'no_usage_figures', inner_pad_mm: '8.00', thinnest_mm: '8.00', measured_on: '2026-09-04', measured_odometer_km: '1000.00' },
        // The newest has none.
        FR: { condition: 'ok', wear_status: 'no_usage_figures', inner_pad_mm: '8.00', thinnest_mm: '8.00', measured_on: '2026-09-04', reading_needed_on: '2026-09-04' },
      }),
      isLoading: false,
      error: null,
    })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    expect(screen.getByText('brakes.wear.needsEarlierOdometer')).toBeInTheDocument()
    expect(screen.getByText('brakes.wear.needsOdometer')).toBeInTheDocument()
  })

  it('names an older measurement when that is the one without an odometer', () => {
    useBrakesMock.mockReturnValue({
      data: overview({
        // The thin inner pad was last read in April; June read the outer one.
        FL: { condition: 'ok', wear_status: 'no_usage_figures', inner_pad_mm: '5.00', outer_pad_mm: '6.00', thinnest_mm: '5.00', measured_on: '2026-06-01', measured_odometer_km: '30000.00', reading_needed_on: '2026-04-01' },
      }),
      isLoading: false,
      error: null,
    })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    expect(screen.getByText('brakes.wear.needsOdometerOn')).toBeInTheDocument()
    expect(screen.queryByText('brakes.wear.needsOdometer')).not.toBeInTheDocument()
  })

  it('shows the date alone when the estimate has no distance', () => {
    useBrakesMock.mockReturnValue({
      data: overview({
        FL: { condition: 'due_soon', wear_status: 'projected', inner_pad_mm: '6.00', thinnest_mm: '6.00', projected_wear_date: '2026-06-07' },
      }),
      isLoading: false,
      error: null,
    })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    expect(screen.getByText(formatDateForDisplay('2026-06-07'))).toBeInTheDocument()
  })

  it('opens Log measurements straight away when sent from the Tires page', () => {
    useBrakesMock.mockReturnValue({ data: overview(), isLoading: false, error: null })
    const opened = vi.fn()
    render(<BrakeList vin={VIN} logOnOpen onLogOpened={opened} />, { wrapper: withConfirm })
    expect(screen.getByText('brakes.logTitle')).toBeInTheDocument()
    expect(opened).toHaveBeenCalledTimes(1)
  })
})

/*
 * A trailer's axle setup (no_brakes_allowed): No brakes is offered, and an axle
 * still on its starting guess is saved as shown, so Save keeps what it says.
 * A car's setup works as it always has.
 */
function tandemTrailer(front: Partial<BrakeAxle> = {}, rear: Partial<BrakeAxle> = {}): BrakeOverview {
  return brakeOverview({
    wheel_layout: 'trailer_tandem',
    no_brakes_allowed: true,
    tracks_distance: false,
    axles: [brakeAxle('front', front), brakeAxle('rear', rear)],
    corners: (['FL', 'FR', 'RL', 'RR'] as const).map((p) => brakeCorner(p, { brake_type: 'drum' })),
  })
}
const openSetup = (data: BrakeOverview): void => {
  useBrakesMock.mockReturnValue({ data, isLoading: false, error: null })
  render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
  fireEvent.click(screen.getByRole('button', { name: 'brakes.axleSetup' }))
}
const setupSection = (legend: string): HTMLElement => {
  const el = within(screen.getByRole('dialog')).getByText(legend).closest('section')
  if (!el) throw new Error(`no setup section for ${legend}`)
  return el
}

describe('axle setup on a trailer', () => {
  it('axle setup offers No brakes and saves the current figures', async () => {
    axleMock.mockResolvedValue({})
    openSetup(tandemTrailer({}, { min_thickness_mm: '2.00', new_thickness_mm: '6.50', drum_max_mm: '305.00' }))

    // Typed, then thought better of: no brakes keeps the axle's own figures.
    fireEvent.change(field('brake-setup-rear-min'), { target: { value: '1' } })
    const rear = within(setupSection('brakes.rearAxle'))
    fireEvent.click(rear.getByRole('button', { name: 'brakes.none' }))
    expect(rear.getByRole('button', { name: 'brakes.none' })).toHaveAttribute('aria-pressed', 'true')
    expect(rear.getByRole('button', { name: 'brakes.disc' })).toHaveAttribute('aria-pressed', 'false')
    expect(rear.getByRole('button', { name: 'brakes.drum' })).toHaveAttribute('aria-pressed', 'false')
    for (const name of ['new', 'min', 'limit']) expect(document.getElementById(`brake-setup-rear-${name}`)).toBeNull()
    expect(document.getElementById('brake-setup-front-new')).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    await setupClosed()

    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toEqual({
      axle: 'rear',
      brake_type: 'none',
      min_thickness_mm: 2,
      new_thickness_mm: 6.5,
      rotor_min_mm: null,
      drum_max_mm: null,
    })
  })

  it("axle setup says when a trailer axle isn't set up yet", () => {
    openSetup(tandemTrailer({ configured: false }))
    expect(within(setupSection('brakes.frontAxle')).getByText('brakes.notSetUpHint')).toBeInTheDocument()
    expect(within(setupSection('brakes.rearAxle')).queryByText('brakes.notSetUpHint')).toBeNull()
    cleanup()

    // A car's front is on its defaults (configured false) too, and says nothing.
    openSetup(overview())
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.queryByText('brakes.notSetUpHint')).toBeNull()
  })

  it("axle setup saves a trailer's untouched guess", async () => {
    axleMock.mockResolvedValue({})
    openSetup(tandemTrailer({ configured: false }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    await setupClosed()

    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toEqual({
      axle: 'front',
      brake_type: 'drum',
      min_thickness_mm: 1.5,
      new_thickness_mm: 5,
      rotor_min_mm: null,
      drum_max_mm: null,
    })
  })

  it("a car's axle setup offers no No brakes", () => {
    // Guard, passes at t=0. Mutant: offer No brakes on every vehicle.
    openSetup(overview())
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getAllByRole('button', { name: 'brakes.disc' })).toHaveLength(2)
    expect(dialog.queryByRole('button', { name: 'brakes.none' })).toBeNull()
  })

  it('axle setup offers every axle on a triple, one by one', async () => {
    axleMock.mockResolvedValue({})
    openSetup(
      brakeOverview({
        wheel_layout: 'trailer_triple',
        no_brakes_allowed: true,
        axles: [brakeAxle('front'), brakeAxle('middle'), brakeAxle('rear')],
        corners: [],
      })
    )
    const legends = within(screen.getByRole('dialog'))
      .getAllByRole('group')
      .map((group) => group.querySelector('legend')?.textContent)
    expect(legends).toEqual(['brakes.frontAxle', 'brakes.middleAxle', 'brakes.rearAxle'])

    fireEvent.click(within(setupSection('brakes.middleAxle')).getByRole('button', { name: 'brakes.disc' }))
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))
    await setupClosed()
    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toEqual({
      axle: 'middle',
      brake_type: 'disc',
      min_thickness_mm: 3,
      new_thickness_mm: 10,
      rotor_min_mm: null,
      drum_max_mm: null,
    })
  })

  it('the not-set-up hint goes once No brakes is picked', () => {
    openSetup(tandemTrailer({ configured: false }))
    const front = within(setupSection('brakes.frontAxle'))
    expect(front.getByText('brakes.notSetUpHint')).toBeInTheDocument()

    // No figures left to be the usual ones.
    fireEvent.click(front.getByRole('button', { name: 'brakes.none' }))
    expect(front.queryByText('brakes.notSetUpHint')).toBeNull()

    // Back to drums, back to the usual figures.
    fireEvent.click(front.getByRole('button', { name: 'brakes.drum' }))
    expect(front.getByText('brakes.notSetUpHint')).toBeInTheDocument()
  })

  // "Both axles" only reads right with two of them to fill in.
  it.each([
    ['a single axle', 'single', 'brakes.limitsRequiredEach'],
    ['a triple', 'middle', 'brakes.limitsRequiredEach'],
    ['a tandem braked at one end', 'front', 'brakes.limitsRequiredEach'],
    ['a tandem', 'front', 'brakes.limitsRequired'],
    ['a car', 'front', 'brakes.limitsRequired'],
  ] as const)('a blank new thickness on %s asks for the right axles', async (vehicle, axle, key) => {
    const data: Record<typeof vehicle, BrakeOverview> = {
      'a single axle': brakeOverview({ wheel_layout: 'trailer_single', no_brakes_allowed: true, axles: [brakeAxle('single')], corners: [] }),
      'a triple': brakeOverview({
        wheel_layout: 'trailer_triple',
        no_brakes_allowed: true,
        axles: [brakeAxle('front'), brakeAxle('middle'), brakeAxle('rear')],
        corners: [],
      }),
      'a tandem braked at one end': tandemTrailer({}, { brake_type: 'none' }),
      'a tandem': tandemTrailer(),
      'a car': overview(),
    }
    openSetup(data[vehicle])
    fireEvent.change(field(`brake-setup-${axle}-new`), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'common:save' }))

    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith(key))
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(axleMock).not.toHaveBeenCalled()
  })
})
