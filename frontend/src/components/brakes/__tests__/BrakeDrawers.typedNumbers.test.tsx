/**
 * Brake figures are typed text read in the user's language (G1b-21). They
 * were native number boxes read with Number(), so a German "6,5" mm pad read
 * as blank and the corner was skipped.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'

import type { BrakeAxle, BrakeCorner, BrakeOverview } from '../../../types/brake'
import { setActiveDecimalSeparator, setActiveLocale } from '@/constants/i18n'

const logMock = vi.fn()
const axleMock = vi.fn()
const jobMock = vi.fn()
vi.mock('../../../hooks/queries/useBrakes', () => ({
  useLogBrakeMeasurements: () => ({ mutate: logMock, isPending: false }),
  useUpdateBrakeAxle: () => ({ mutateAsync: axleMock, isPending: false }),
  useCreateBrakeJob: () => ({ mutate: jobMock, isPending: false }),
}))
// Bare keys, like everywhere else, until a test flips on the shipped English to read a toast word for word.
const lang = vi.hoisted(() => ({ english: false }))
vi.mock('react-i18next', async () => {
  const { reactI18nextEn } = await import('@/__tests__/i18nEn')
  const en = reactI18nextEn({ strict: true }) as { useTranslation: (ns?: string) => unknown }
  const keys = { t: (key: string) => key, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }
  return {
    ...en,
    useTranslation: (ns?: string) => (lang.english ? en.useTranslation(ns) : keys),
  }
})
vi.mock('../../../hooks/queries/useOdometerRecords', () => ({
  useNearestOdometer: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('../../../hooks/queries/useHoursRecords', () => ({
  useNearestHours: () => ({ data: undefined, isSuccess: false }),
}))
const toastError = vi.fn()
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: (...args: unknown[]) => toastError(...args) },
}))
vi.mock('../../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS: units } = await import('../../../__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, gallonStandard: 'us', units })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

import LogBrakeMeasurementsDrawer from '../LogBrakeMeasurementsDrawer'
import AxleSetupDrawer from '../AxleSetupDrawer'
import BrakeJobDrawer from '../BrakeJobDrawer'
import { brakeAxle, brakeCorner, brakeOverview } from '../../../__tests__/factories'

const VIN = '1HGCM82633A004352'
const AXLES: BrakeAxle[] = [
  { axle: 'front', brake_type: 'disc', min_thickness_mm: '3.00', new_thickness_mm: '10.00', configured: true, due_soon_mm: '4.75' },
  { axle: 'rear', brake_type: 'drum', min_thickness_mm: '1.50', new_thickness_mm: '5.00', drum_max_mm: '230.00', configured: true, due_soon_mm: '2.38' },
] as BrakeAxle[]
// A car's four corners against this file's own axles.
const OVERVIEW: BrakeOverview = brakeOverview({ axles: AXLES })

const input = (id: string) => document.getElementById(id) as HTMLInputElement
const save = () => fireEvent.click(within(screen.getByRole('dialog')).getByText('common:save'))

beforeEach(() => {
  logMock.mockReset()
  axleMock.mockReset()
  jobMock.mockReset()
  toastError.mockReset()
})
// In act: the drawers' seeds move to the new notation when the mark resets.
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
    setActiveLocale('en')
  })
})

describe('brake drawers: numbers read in the user language', () => {
  it('de: a 6,5 mm pad saves as 6.5', () => {
    setActiveLocale('de')
    render(<LogBrakeMeasurementsDrawer vin={VIN} overview={OVERVIEW} open onClose={vi.fn()} />)
    fireEvent.change(input('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(input('brake-log-FL-inner_pad_mm'), { target: { value: '6,5' } })
    save()

    expect(logMock).toHaveBeenCalledTimes(1)
    expect(logMock.mock.calls[0][0].corners).toEqual([{ position: 'FL', inner_pad_mm: 6.5 }])
  })

  it('refuses a figure that is not a number instead of skipping it', () => {
    render(<LogBrakeMeasurementsDrawer vin={VIN} overview={OVERVIEW} open onClose={vi.fn()} />)
    fireEvent.change(input('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(input('brake-log-FL-inner_pad_mm'), { target: { value: '6.5' } })
    fireEvent.change(input('brake-log-FR-inner_pad_mm'), { target: { value: 'abc' } })
    save()

    expect(logMock).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('numberInput.invalidField')
  })

  it('de: an axle limit of 25,4 mm saves as 25.4', async () => {
    setActiveLocale('de')
    render(<AxleSetupDrawer vin={VIN} axles={AXLES} open onClose={vi.fn()} />)
    fireEvent.change(input('brake-setup-front-limit'), { target: { value: '25,4' } })
    save()

    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toMatchObject({ axle: 'front', rotor_min_mm: 25.4 })
  })
})

// #332: a Number format switch hands a seeded figure back in the new notation,
// which is the same number, so it isn't an edit.
describe('Axle setup on a Number format switch', () => {
  // The front axle's minimum is the one shape a switch rewrites.
  const axles = [{ ...AXLES[0], min_thickness_mm: '1.234' }, AXLES[1]] as BrakeAxle[]

  it('an untouched axle with a 1.234 mm minimum still has nothing to save after a switch', async () => {
    const onClose = vi.fn()
    render(<AxleSetupDrawer vin={VIN} axles={axles} open onClose={onClose} />)
    expect(input('brake-setup-front-min')).toHaveValue('1.234')
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    expect(input('brake-setup-front-min')).toHaveValue('1,234')
    save()
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(axleMock).not.toHaveBeenCalled()
  })

  it('a changed figure after the switch still saves, read in the new notation', async () => {
    render(<AxleSetupDrawer vin={VIN} axles={axles} open onClose={vi.fn()} />)
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    fireEvent.change(input('brake-setup-front-min'), { target: { value: '1,235' } })
    save()
    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toMatchObject({ axle: 'front', min_thickness_mm: 1.235 })
  })
})

// The drawer has no field to put a server problem under, so everything it
// shows is the toast. A field validator's rule reads in its own words there.
describe('brake drawers: what the toast says for a 422', () => {
  const rejected = (type: string, msg: string) => ({
    isAxiosError: true,
    message: 'Request failed with status code 422',
    response: {
      status: 422,
      data: { error: true, message: 'Validation error', details: [{ type, loc: ['body', 'recorded_at'], msg }] },
    },
  })

  const failSaveWith = (error: unknown): void => {
    render(<LogBrakeMeasurementsDrawer vin={VIN} overview={OVERVIEW} open onClose={vi.fn()} />)
    fireEvent.change(input('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(input('brake-log-FL-inner_pad_mm'), { target: { value: '6.5' } })
    save()
    expect(logMock).toHaveBeenCalledTimes(1)
    logMock.mock.calls[0][1].onError(error)
  }

  it("a field rule on one leaf toasts the rule's own words", () => {
    failSaveWith(rejected('value_error', "Value error, That date can't be in the future"))
    expect(toastError).toHaveBeenCalledWith("That date can't be in the future")
  })

  it('a plain field check on one leaf still toasts check your input', () => {
    failSaveWith(rejected('string_too_long', 'String should have at most 10 characters'))
    expect(toastError).toHaveBeenCalledTimes(1)
    expect(toastError.mock.calls[0][0]).not.toContain('String should have')
    expect(toastError.mock.calls[0][0]).toContain('check your input')
  })
})

// A trailer's labels name its own axles: middle, or a single axle's plain ones.
describe('brake drawers: a trailer names its axle when a figure is not a number', () => {
  beforeEach(() => {
    lang.english = true
  })
  afterEach(() => {
    lang.english = false
  })
  const saveEn = () => fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Save' }))
  const trailer = (axles: BrakeAxle[], positions: BrakeCorner['position'][], wheel_layout: BrakeOverview['wheel_layout']) =>
    brakeOverview({
      wheel_layout,
      no_brakes_allowed: true,
      tracks_distance: false,
      axles,
      corners: positions.map((p) => brakeCorner(p, { brake_type: 'drum' })),
    })

  it('Axle setup names the middle axle', () => {
    const axles = [brakeAxle('front'), brakeAxle('middle', { brake_type: 'disc' }), brakeAxle('rear')]
    render(<AxleSetupDrawer vin={VIN} axles={axles} open onClose={vi.fn()} noBrakesAllowed />)
    fireEvent.change(input('brake-setup-middle-new'), { target: { value: 'abc' } })
    saveEn()

    expect(axleMock).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('Middle axle · New pad: enter a valid number')
  })

  it("the job drawer names a single axle's lining", () => {
    const overview = trailer([brakeAxle('single')], ['SL', 'SR'], 'trailer_single')
    render(<BrakeJobDrawer vin={VIN} overview={overview} open onClose={vi.fn()} initialCorners={['SL', 'SR']} />)
    fireEvent.change(input('brake-job-new-single'), { target: { value: 'abc' } })
    saveEn()

    expect(jobMock).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('New shoe lining: enter a valid number')
  })

  it('the log drawer names a middle corner', () => {
    const overview = trailer(
      [brakeAxle('front'), brakeAxle('middle'), brakeAxle('rear')],
      ['FL', 'FR', 'ML', 'MR', 'RL', 'RR'],
      'trailer_triple'
    )
    render(<LogBrakeMeasurementsDrawer vin={VIN} overview={overview} open onClose={vi.fn()} />)
    fireEvent.change(input('brake-log-date'), { target: { value: '2026-10-01' } })
    fireEvent.change(input('brake-log-ML-shoe_mm'), { target: { value: 'abc' } })
    saveEn()

    expect(logMock).not.toHaveBeenCalled()
    expect(toastError).toHaveBeenCalledWith('Middle Left · Shoe lining: enter a valid number')
  })
})

// #332 F-4: the friction toggle hides the new lining boxes while their text
// stays in the drawer. A Number format switch while they're hidden must not
// bring 10.500 back reading as 10500.
describe('Brake job: a new lining hidden through a Number format switch', () => {
  it('comes back in the new notation and saves the same number', () => {
    render(<BrakeJobDrawer vin={VIN} overview={OVERVIEW} open onClose={vi.fn()} initialCorners={['FL', 'FR']} />)
    fireEvent.change(input('brake-job-new-front'), { target: { value: '10.500' } })
    const friction = input('brake-job-friction')
    fireEvent.click(friction)
    expect(input('brake-job-new-front')).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    fireEvent.click(friction)

    expect(input('brake-job-new-front')).toHaveValue('10,500')
    save()
    expect(jobMock).toHaveBeenCalledTimes(1)
    const corners = (jobMock.mock.calls[0][0] as { corners: { new_thickness_mm: unknown }[] }).corners
    expect(corners.map((corner) => corner.new_thickness_mm)).toStrictEqual([10.5, 10.5])
  })
})

// #332 review R1-H3: a refresh can drop an axle from the overview while the
// drawer keeps its typed lining; a switch then must still carry it.
describe('Brake job: a lining kept for an axle the overview dropped', () => {
  it('comes back in the new notation when the axle does', () => {
    const view = render(<BrakeJobDrawer vin={VIN} overview={OVERVIEW} open onClose={vi.fn()} initialCorners={['FL', 'FR']} />)
    fireEvent.change(input('brake-job-new-front'), { target: { value: '10.500' } })
    const rearOnly = brakeOverview({ axles: [AXLES[1]] })
    view.rerender(<BrakeJobDrawer vin={VIN} overview={rearOnly} open onClose={vi.fn()} initialCorners={['FL', 'FR']} />)
    expect(input('brake-job-new-front')).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    view.rerender(<BrakeJobDrawer vin={VIN} overview={OVERVIEW} open onClose={vi.fn()} initialCorners={['FL', 'FR']} />)

    expect(input('brake-job-new-front')).toHaveValue('10,500')
  })
})

// #332 review R2-H1: a refresh can hide every box in a drawer (no braked corner left)
// or one corner's, while the drawer keeps their text. A switch then must still move it.
describe('brake drawers: text kept for boxes a refresh hid', () => {
  const withHours = brakeOverview({ axles: AXLES, tracks_hours: true })
  const noBrakes = brakeOverview({
    axles: AXLES,
    tracks_hours: true,
    corners: (['FL', 'FR', 'RL', 'RR'] as const).map((position) => brakeCorner(position, { brake_type: 'none' })),
  })
  const frontDropped = brakeOverview({
    axles: AXLES,
    corners: (['FL', 'FR', 'RL', 'RR'] as const).map((position) =>
      brakeCorner(position, position.startsWith('F') ? { brake_type: 'none' } : {})
    ),
  })
  const toComma = (): void => {
    act(() => {
      setActiveDecimalSeparator('comma')
    })
  }

  it('Brake job: the odometer and hours come back in the new notation', () => {
    const job = (overview: BrakeOverview) => (
      <BrakeJobDrawer vin={VIN} overview={overview} open onClose={vi.fn()} initialCorners={['FL', 'FR']} />
    )
    const view = render(job(withHours))
    fireEvent.change(input('brake-job-odometer'), { target: { value: '1.250' } })
    fireEvent.change(input('brake-job-hours'), { target: { value: '12.5' } })
    view.rerender(job(noBrakes))
    expect(input('brake-job-odometer')).toBeNull()
    toComma()
    view.rerender(job(withHours))

    expect(input('brake-job-odometer')).toHaveValue('1,250')
    expect(input('brake-job-hours')).toHaveValue('12,5')
  })

  it('Log measurements: the odometer, hours and a dropped corner come back in the new notation', () => {
    const log = (overview: BrakeOverview) => (
      <LogBrakeMeasurementsDrawer vin={VIN} overview={overview} open onClose={vi.fn()} />
    )
    const view = render(log(withHours))
    fireEvent.change(input('brake-log-odometer'), { target: { value: '1.250' } })
    fireEvent.change(input('brake-log-hours'), { target: { value: '12.5' } })
    fireEvent.change(input('brake-log-FL-inner_pad_mm'), { target: { value: '6.500' } })
    view.rerender(log(frontDropped))
    expect(input('brake-log-FL-inner_pad_mm')).toBeNull()
    view.rerender(log(noBrakes))
    expect(input('brake-log-odometer')).toBeNull()
    toComma()
    view.rerender(log(withHours))

    expect(input('brake-log-odometer')).toHaveValue('1,250')
    expect(input('brake-log-hours')).toHaveValue('12,5')
    expect(input('brake-log-FL-inner_pad_mm')).toHaveValue('6,500')
  })

  it('Axle setup: an axle set to no brakes still saves its own figures after a switch', async () => {
    // Its 1.234 mm minimum and 11.234 mm new pad are kept (and sent) while the boxes are hidden.
    const axles = [{ ...AXLES[0], min_thickness_mm: '1.234', new_thickness_mm: '11.234' }, AXLES[1]] as BrakeAxle[]
    // A trailer's axle can have no brakes.
    render(<AxleSetupDrawer vin={VIN} axles={axles} open onClose={vi.fn()} noBrakesAllowed />)
    fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('button', { name: 'brakes.none' })[0])
    expect(input('brake-setup-front-min')).toBeNull()
    toComma()
    save()

    await vi.waitFor(() => expect(axleMock).toHaveBeenCalledTimes(1))
    expect(axleMock.mock.calls[0][0]).toMatchObject({
      axle: 'front',
      brake_type: 'none',
      min_thickness_mm: 1.234,
      new_thickness_mm: 11.234,
    })
  })

  it('Axle setup: a no-brakes axle with a rotor figure still stored has nothing to save after a switch', async () => {
    // Its limit box is hidden, but the figure the server still holds is in the box's text.
    const axles = [{ ...AXLES[0], brake_type: 'none', rotor_min_mm: '21.234' }, AXLES[1]] as BrakeAxle[]
    const onClose = vi.fn()
    render(<AxleSetupDrawer vin={VIN} axles={axles} open onClose={onClose} noBrakesAllowed />)
    expect(input('brake-setup-front-limit')).toBeNull()
    toComma()
    save()

    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(axleMock).not.toHaveBeenCalled()
  })
})
