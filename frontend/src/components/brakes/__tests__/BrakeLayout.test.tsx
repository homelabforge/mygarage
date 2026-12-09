/**
 * The brake screens follow the vehicle's wheel layout (#272): a bike gets a
 * Front and a Rear corner, and a corner the layout doesn't have only shows up
 * when it still has history, flagged, and no drawer offers it.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

const useBrakesMock = vi.fn()
const logMock = vi.fn()
const jobMock = vi.fn()

vi.mock('../../../hooks/queries/useBrakes', () => ({
  useBrakes: () => useBrakesMock(),
  useLogBrakeMeasurements: () => ({ mutate: logMock, isPending: false }),
  useCreateBrakeJob: () => ({ mutate: jobMock, isPending: false }),
  useUpdateBrakeAxle: () => ({ mutateAsync: vi.fn(), isPending: false }),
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
vi.mock('../../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS: units } = await import('../../../__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, gallonStandard: 'us', units })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

import BrakeList from '../BrakeList'
import BrakeJobDrawer from '../BrakeJobDrawer'
import LogBrakeMeasurementsDrawer from '../LogBrakeMeasurementsDrawer'
import { AXLE_OF } from '../../../types/brake'
import {
  brakeAxle,
  brakeCorner,
  brakeOverview,
  type BrakeAxle,
  type BrakeCorner,
  type BrakeOverview,
} from '../../../__tests__/factories'
import { enT } from '../../../__tests__/i18nEn'
import { toast } from 'sonner'
import { withConfirm } from '../../../__tests__/confirmHelpers'

const VIN = '1HGCM82633A004352'

/** A bike: F and R on the layout, plus any off-layout corners the server kept. */
function twoWheels(offLayout: BrakeCorner[] = []): BrakeOverview {
  return brakeOverview({ corners: [brakeCorner('F'), brakeCorner('R'), ...offLayout], wheel_layout: 'two' })
}

// It was a car once: FL kept its pads when the type went to Motorcycle.
const STALE_FL = brakeCorner('FL', {
  on_layout: false,
  condition: 'ok',
  wear_status: 'insufficient_measurements',
  inner_pad_mm: '8.00',
  thinnest_mm: '8.00',
})

const field = (id: string): HTMLInputElement => {
  const el = document.getElementById(id)
  if (!(el instanceof HTMLInputElement)) throw new Error(`no input #${id}`)
  return el
}
const dialog = (): HTMLElement => screen.getByRole('dialog')
const save = (): void => {
  fireEvent.click(within(dialog()).getByRole('button', { name: 'common:save' }))
}
const section = (axleKey: string): HTMLElement => {
  const el = screen.getByText(axleKey).closest('section')
  if (!el) throw new Error(`no section for ${axleKey}`)
  return el
}
// A corner's card is the nearest box around its name that holds a history button;
// every card has exactly one.
const cardOf = (label: string): HTMLElement => {
  let el = screen.getByText(label).parentElement
  while (el && !within(el).queryByRole('button', { name: 'brakes.historyOpen' })) el = el.parentElement
  if (!el) throw new Error(`no card for ${label}`)
  expect(within(el).getAllByRole('button', { name: 'brakes.historyOpen' })).toHaveLength(1)
  return el
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('brake screens on a two-wheel layout', () => {
  it('shows one Front card and logs Front and Rear only', () => {
    useBrakesMock.mockReturnValue({ data: twoWheels(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    const front = section('brakes.frontAxle')
    expect(within(front).getAllByRole('button', { name: 'brakes.historyOpen' })).toHaveLength(1)
    expect(within(front).getByText('tireList.positions.F')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'brakes.logMeasurements' }))
    expect(document.getElementById('brake-log-F-inner_pad_mm')).not.toBeNull()
    expect(document.getElementById('brake-log-R-shoe_mm')).not.toBeNull()
    for (const p of ['FL', 'FR']) expect(document.getElementById(`brake-log-${p}-inner_pad_mm`)).toBeNull()
    for (const p of ['RL', 'RR']) expect(document.getElementById(`brake-log-${p}-shoe_mm`)).toBeNull()

    fireEvent.change(field('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(field('brake-log-F-inner_pad_mm'), { target: { value: '6' } })
    save()
    expect(logMock).toHaveBeenCalledTimes(1)
    expect(logMock.mock.calls[0][0].corners).toEqual([{ position: 'F', inner_pad_mm: 6 }])
  })

  it('the Front axle button sends F, never FL and FR', () => {
    useBrakesMock.mockReturnValue({ data: twoWheels(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    // The header's Brake job comes first, ahead of the cards'.
    fireEvent.click(screen.getAllByRole('button', { name: 'brakes.brakeJob' })[0])

    fireEvent.click(within(dialog()).getByRole('button', { name: 'brakes.frontAxle' }))
    save()
    expect(jobMock).toHaveBeenCalledTimes(1)
    expect(jobMock.mock.calls[0][0].corners).toEqual([{ position: 'F', new_thickness_mm: 10 }])
  })

  it('All corners ticks the layout’s corners', () => {
    useBrakesMock.mockReturnValue({ data: twoWheels(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getAllByRole('button', { name: 'brakes.brakeJob' })[0])

    const chips = within(dialog())
    expect(chips.getByRole('button', { name: 'tireList.positions.F' })).toBeInTheDocument()
    expect(chips.getByRole('button', { name: 'tireList.positions.R' })).toBeInTheDocument()
    expect(chips.queryByRole('button', { name: 'tireList.positions.FL' })).toBeNull()

    fireEvent.click(chips.getByRole('button', { name: 'brakes.allCorners' }))
    save()
    expect(jobMock.mock.calls[0][0].corners).toEqual([
      { position: 'F', new_thickness_mm: 10 },
      { position: 'R', new_thickness_mm: 5 },
    ])
  })
})

describe('an off-layout corner with history', () => {
  it('shows flagged and the log drawer leaves it out', () => {
    useBrakesMock.mockReturnValue({ data: twoWheels([STALE_FL]), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    expect(within(cardOf('tireList.positions.FL')).getByText('tireList.offLayout')).toBeInTheDocument()
    expect(within(cardOf('tireList.positions.F')).queryByText('tireList.offLayout')).toBeNull()
    expect(screen.getAllByText('tireList.offLayout')).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: 'brakes.logMeasurements' }))
    expect(document.getElementById('brake-log-FL-inner_pad_mm')).toBeNull()
    expect(document.getElementById('brake-log-F-inner_pad_mm')).not.toBeNull()
  })

  it('the job drawer leaves it out too', () => {
    useBrakesMock.mockReturnValue({ data: twoWheels([STALE_FL]), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    fireEvent.click(screen.getAllByRole('button', { name: 'brakes.brakeJob' })[0])
    expect(within(dialog()).queryByRole('button', { name: 'tireList.positions.FL' })).toBeNull()
    fireEvent.click(within(dialog()).getByRole('button', { name: 'brakes.allCorners' }))
    save()
    expect(jobMock.mock.calls[0][0].corners.map((c: { position: string }) => c.position)).toEqual(['F', 'R'])
  })

  it('a brake job from the FL card pre-ticks F only', () => {
    useBrakesMock.mockReturnValue({ data: twoWheels([STALE_FL]), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    fireEvent.click(within(cardOf('tireList.positions.FL')).getByRole('button', { name: 'brakes.brakeJob' }))
    save()
    expect(jobMock).toHaveBeenCalledTimes(1)
    expect(jobMock.mock.calls[0][0].corners).toEqual([{ position: 'F', new_thickness_mm: 10 }])
  })

  it('the job drawer never pre-ticks a stale caller’s off-layout corner', () => {
    // FL alone: if the seed kept it, nothing is shown ticked yet the save would
    // go through. Dropped, the drawer has no corner and says so.
    render(<BrakeJobDrawer vin={VIN} overview={twoWheels([STALE_FL])} open onClose={vi.fn()} initialCorners={['FL']} />)
    save()
    expect(jobMock).not.toHaveBeenCalled()
    expect(toast.error).toHaveBeenCalledWith('brakes.pickACorner')
  })
})

/*
 * A trailer's axles come from its Axles field (single, tandem, triple), each
 * one disc, drum or no brakes. A no-brake axle lists only the corners that
 * still have history, and no drawer offers them.
 */
const trailerCorner = (position: BrakeCorner['position'], extra: Partial<BrakeCorner> = {}): BrakeCorner =>
  brakeCorner(position, { brake_type: 'drum', ...extra })

/** The server's own order: the layout's axles front to back, then its corners. */
function trailer(axles: BrakeAxle[], corners: BrakeCorner[], wheel_layout: BrakeOverview['wheel_layout']): BrakeOverview {
  return brakeOverview({ wheel_layout, no_brakes_allowed: true, tracks_distance: false, axles, corners })
}
const TRIPLE_POSITIONS = ['FL', 'FR', 'ML', 'MR', 'RL', 'RR'] as const
const triple = (middle: Partial<BrakeAxle> = {}): BrakeOverview =>
  trailer(
    [brakeAxle('front'), brakeAxle('middle', middle), brakeAxle('rear')],
    TRIPLE_POSITIONS.map((p) => trailerCorner(p, AXLE_OF[p] === 'middle' && middle.brake_type ? { brake_type: middle.brake_type } : {})),
    'trailer_triple'
  )
const single = (extra: Partial<BrakeAxle> = {}): BrakeOverview =>
  trailer(
    [brakeAxle('single', extra)],
    (['SL', 'SR'] as const).map((p) => trailerCorner(p, extra.brake_type ? { brake_type: extra.brake_type } : {})),
    'trailer_single'
  )

// A tandem braked up front only. RL kept a reading from before; RR has none, so the server leaves it out.
const RL_HISTORY = trailerCorner('RL', {
  brake_type: 'none',
  wear_status: 'no_brakes',
  condition: 'unknown',
  measurements: [{ id: 31, position: 'RL', recorded_at: '2026-05-01', shoe_mm: '3.00' }],
})
const frontBrakedOnly = (): BrakeOverview =>
  trailer(
    [brakeAxle('front'), brakeAxle('rear', { brake_type: 'none' })],
    [trailerCorner('FL'), trailerCorner('FR'), RL_HISTORY],
    'trailer_tandem'
  )

const headings = (): (string | null | undefined)[] =>
  screen.getAllByRole('heading', { level: 3 }).map((h) => h.firstChild?.textContent)

describe('brake screens on a trailer', () => {
  it("renders a triple's axles in order", () => {
    useBrakesMock.mockReturnValue({ data: triple(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    expect(headings()).toEqual(['brakes.frontAxle', 'brakes.middleAxle', 'brakes.rearAxle'])
    const middle = section('brakes.middleAxle')
    expect(within(middle).getAllByRole('button', { name: 'brakes.historyOpen' })).toHaveLength(2)
    expect(within(middle).getByText('tireList.positions.ML')).toBeInTheDocument()
    expect(within(middle).getByText('tireList.positions.MR')).toBeInTheDocument()
  })

  it('titles a single axle "Axle"', () => {
    useBrakesMock.mockReturnValue({ data: single(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    expect(headings()).toEqual(['brakes.singleAxle'])
    const axle = section('brakes.singleAxle')
    expect(within(axle).getByText('tireList.positions.SL')).toBeInTheDocument()
    expect(within(axle).getByText('tireList.positions.SR')).toBeInTheDocument()
  })

  it("shows a no-brake axle's history only", () => {
    useBrakesMock.mockReturnValue({ data: frontBrakedOnly(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    const rear = section('brakes.rearAxle')
    const heading = within(rear).getByRole('heading', { level: 3 })
    expect(within(heading).getByText('brakes.none')).toBeInTheDocument()
    expect(within(rear).getAllByRole('button', { name: 'brakes.historyOpen' })).toHaveLength(1)

    // No pads, no limits and no rotor or drum to show; it says why instead.
    const card = cardOf('tireList.positions.RL')
    expect(within(card).getByText('brakes.wear.noBrakes')).toBeInTheDocument()
    expect(within(card).queryByText('brakes.drumLimits')).toBeNull()
    expect(within(card).queryByText('brakes.discLimits')).toBeNull()
    expect(within(card).queryByText('brakes.drum')).toBeNull()
    expect(within(card).queryByText('brakes.rotor')).toBeNull()
  })

  it('the log drawer offers six corners on a triple and none on a no-brake axle', () => {
    useBrakesMock.mockReturnValue({ data: triple(), isLoading: false, error: null })
    const { unmount } = render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.logMeasurements' }))
    for (const p of TRIPLE_POSITIONS) expect(document.getElementById(`brake-log-${p}-shoe_mm`)).not.toBeNull()

    fireEvent.change(field('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(field('brake-log-ML-shoe_mm'), { target: { value: '3.5' } })
    fireEvent.change(field('brake-log-MR-drum_mm'), { target: { value: '305' } })
    save()
    expect(logMock).toHaveBeenCalledTimes(1)
    expect(logMock.mock.calls[0][0]).toEqual({
      recorded_at: '2026-10-01',
      corners: [
        { position: 'ML', shoe_mm: 3.5 },
        { position: 'MR', drum_mm: 305 },
      ],
    })
    unmount()

    // The rear has no brakes: RL lists for its history, but takes no new figures.
    useBrakesMock.mockReturnValue({ data: frontBrakedOnly(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'brakes.logMeasurements' }))
    expect(document.getElementById('brake-log-FL-shoe_mm')).not.toBeNull()
    expect(document.getElementById('brake-log-FR-shoe_mm')).not.toBeNull()
    for (const p of ['RL', 'RR']) {
      for (const name of ['inner_pad_mm', 'shoe_mm']) expect(document.getElementById(`brake-log-${p}-${name}`)).toBeNull()
    }
  })

  it('the log drawer explains a trailer with no braked axle', () => {
    const none = trailer(
      [brakeAxle('front', { brake_type: 'none' }), brakeAxle('rear', { brake_type: 'none' })],
      [],
      'trailer_tandem'
    )
    render(<LogBrakeMeasurementsDrawer vin={VIN} overview={none} open onClose={vi.fn()} />)

    expect(within(dialog()).getByText('brakes.noBrakedAxle')).toBeInTheDocument()
    // Nothing to fill in, so nothing to save.
    expect(document.getElementById('brake-log-date')).toBeNull()
    expect(within(dialog()).queryByRole('button', { name: 'common:save' })).toBeNull()
    expect(within(dialog()).getByRole('button', { name: 'common:cancel' })).toBeInTheDocument()
  })

  it('the job drawer offers only braked corners, by their own axle', () => {
    useBrakesMock.mockReturnValue({ data: frontBrakedOnly(), isLoading: false, error: null })
    const { unmount } = render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getAllByRole('button', { name: 'brakes.brakeJob' })[0])
    const chips = within(dialog())
    expect(chips.getByRole('button', { name: 'tireList.positions.FL' })).toBeInTheDocument()
    expect(chips.queryByRole('button', { name: 'tireList.positions.RL' })).toBeNull()
    // No button for an axle with nothing to pick.
    expect(chips.queryByRole('button', { name: 'brakes.rearAxle' })).toBeNull()
    unmount()

    // A triple picks its middle axle by name.
    useBrakesMock.mockReturnValue({ data: triple(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    fireEvent.click(screen.getAllByRole('button', { name: 'brakes.brakeJob' })[0])
    fireEvent.click(within(dialog()).getByRole('button', { name: 'brakes.middleAxle' }))
    save()
    expect(jobMock).toHaveBeenCalledTimes(1)
    expect(jobMock.mock.calls[0][0].corners).toEqual([
      { position: 'ML', new_thickness_mm: 5 },
      { position: 'MR', new_thickness_mm: 5 },
    ])
  })

  it('the job drawer labels middle and single thickness fields', () => {
    const labelled = (overview: BrakeOverview, corners: BrakeCorner['position'][], key: string): void => {
      const { unmount } = render(
        <BrakeJobDrawer vin={VIN} overview={overview} open onClose={vi.fn()} initialCorners={corners} />
      )
      expect(within(dialog()).getByLabelText(`${key} (mm)`)).toBeInTheDocument()
      unmount()
    }
    labelled(triple({ brake_type: 'disc' }), ['ML'], 'brakes.newPadsMiddle')
    labelled(triple(), ['MR'], 'brakes.newShoesMiddle')
    labelled(single({ brake_type: 'disc' }), ['SL'], 'brakes.newPadsSingle')
    labelled(single(), ['SR'], 'brakes.newShoesSingle')

    // The copy table's words, verbatim.
    const en = enT('vehicles', { strict: true })
    expect(['brakes.newPadsMiddle', 'brakes.newShoesMiddle', 'brakes.newPadsSingle', 'brakes.newShoesSingle'].map((k) => en(k))).toEqual([
      'New middle pad thickness',
      'New middle shoe lining',
      'New pad thickness',
      'New shoe lining',
    ])
  })

  it('the job drawer explains a trailer with no braked axle', () => {
    // RL still lists for its history, but it's no corner to work on.
    const none = trailer(
      [brakeAxle('front', { brake_type: 'none' }), brakeAxle('rear', { brake_type: 'none' })],
      [RL_HISTORY],
      'trailer_tandem'
    )
    render(<BrakeJobDrawer vin={VIN} overview={none} open onClose={vi.fn()} initialCorners={['RL']} />)

    expect(within(dialog()).getByText('brakes.noBrakedAxle')).toBeInTheDocument()
    expect(document.getElementById('brake-job-date')).toBeNull()
    expect(within(dialog()).queryByRole('button', { name: 'brakes.allCorners' })).toBeNull()
    expect(within(dialog()).queryByRole('button', { name: 'common:save' })).toBeNull()
    expect(within(dialog()).getByRole('button', { name: 'common:cancel' })).toBeInTheDocument()
  })

  it('the page says so when no axle has brakes', () => {
    const none = (corners: BrakeCorner[]): BrakeOverview =>
      trailer(
        [brakeAxle('front', { brake_type: 'none' }), brakeAxle('rear', { brake_type: 'none' })],
        corners,
        'trailer_tandem'
      )
    useBrakesMock.mockReturnValue({ data: none([]), isLoading: false, error: null })
    const { unmount } = render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    expect(screen.getByText('brakes.noBrakedAxle')).toBeInTheDocument()
    expect(screen.queryByText('brakes.emptyHint')).toBeNull()
    unmount()

    // Old history doesn't change that: there's still nothing to log.
    useBrakesMock.mockReturnValue({ data: none([RL_HISTORY]), isLoading: false, error: null })
    const again = render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    expect(screen.getByText('brakes.noBrakedAxle')).toBeInTheDocument()
    again.unmount()

    // A braked trailer with nothing logged yet gets the usual hint.
    useBrakesMock.mockReturnValue({ data: triple(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })
    expect(screen.getByText('brakes.emptyHint')).toBeInTheDocument()
    expect(screen.queryByText('brakes.noBrakedAxle')).toBeNull()
  })

  it("a no-brake corner's card offers its history only", () => {
    useBrakesMock.mockReturnValue({ data: frontBrakedOnly(), isLoading: false, error: null })
    render(<BrakeList vin={VIN} />, { wrapper: withConfirm })

    const rl = within(cardOf('tireList.positions.RL'))
    expect(rl.queryByRole('button', { name: 'brakes.logMeasurement' })).toBeNull()
    expect(rl.queryByRole('button', { name: 'brakes.brakeJob' })).toBeNull()
    expect(rl.getByRole('button', { name: 'brakes.history' })).toBeInTheDocument()

    const fl = within(cardOf('tireList.positions.FL'))
    expect(fl.getByRole('button', { name: 'brakes.logMeasurement' })).toBeInTheDocument()
    expect(fl.getByRole('button', { name: 'brakes.brakeJob' })).toBeInTheDocument()
  })
})
