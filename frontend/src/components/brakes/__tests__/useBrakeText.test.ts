import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

import type { BrakeCorner, BrakeOverview } from '../../../types/brake'
import { formatDateForDisplay } from '../../../utils/dateUtils'
import { formatHours } from '../../../utils/hoursFormat'

// t reads the shipped English and fills {{name}} from the options by name, so a
// wrong option name leaves the placeholder showing. A key that isn't there
// throws, so no assertion can pass on a raw key.
vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

vi.mock('../../../hooks/useUnitFormat', () => ({
  useUnitFormat: () => ({ distance: { format: (v: number | null) => `${v} km` } }),
}))

import { useBrakeText } from '../useBrakeText'

function corner(extra: Partial<BrakeCorner>): BrakeCorner {
  return {
    position: 'FL',
    axle: 'front',
    brake_type: 'disc',
    condition: 'ok',
    wear_status: 'no_measurements',
    surface_past_limit: false,
    on_layout: true,
    measurements: [],
    jobs: [],
    ...extra,
  }
}

function overview(axis: BrakeOverview['usage_axis']): BrakeOverview {
  return { usage_axis: axis, tracks_distance: axis === 'distance', tracks_hours: axis === 'hours', axles: [], corners: [], wheel_layout: 'four', no_brakes_allowed: false }
}

const summary = (c: BrakeCorner, axis: BrakeOverview['usage_axis'] = 'distance'): string => {
  const { result } = renderHook(() => useBrakeText())
  return result.current.wearSummary(c, overview(axis))
}

describe('useBrakeText wearSummary', () => {
  it('names the older measurement that needs the reading, by its date', () => {
    const april = corner({ wear_status: 'no_usage_figures', measured_on: '2026-06-01', measured_odometer_km: '30000.00', measured_hours: '120.0', reading_needed_on: '2026-04-01' })
    const date = formatDateForDisplay('2026-04-01')
    expect(summary(april)).toBe(`Add an odometer reading to the ${date} measurement`)
    expect(summary(april, 'hours')).toBe(`Add an hour meter reading to the ${date} measurement`)
  })

  it('says the latest only when the latest has no reading', () => {
    const latest = corner({ wear_status: 'no_usage_figures', measured_on: '2026-04-01', reading_needed_on: '2026-04-01' })
    expect(summary(latest)).toBe('Add an odometer reading to the latest measurement')
    expect(summary(latest, 'hours')).toBe('Add an hour meter reading to the latest measurement')
  })

  it('names the date when a second check that day has the reading', () => {
    // Apr 1: an inner-only look with no odometer, then an outer-only one with it.
    const sameDay = corner({ wear_status: 'no_usage_figures', measured_on: '2026-04-01', measured_odometer_km: '20000.00', reading_needed_on: '2026-04-01' })
    expect(summary(sameDay)).toBe(`Add an odometer reading to the ${formatDateForDisplay('2026-04-01')} measurement`)
  })

  it("gives the other pad's date when the thinnest has no estimate", () => {
    const fast = corner({ condition: 'due_soon', wear_status: 'not_decreasing', worn_by: '2026-04-29' })
    expect(summary(fast)).toBe(`No wear measured yet · Other pad reaches the minimum around ${formatDateForDisplay('2026-04-29')}`)
    expect(summary(corner({ wear_status: 'not_decreasing' }))).toBe('No wear measured yet')
  })

  it('leaves a projection to its own date', () => {
    const projected = corner({ wear_status: 'projected', projected_usage_remaining: '1333.3', projected_wear_date: '2026-05-06', worn_by: '2026-05-06' })
    expect(summary(projected)).toBe(`~1333.3 km · ${formatDateForDisplay('2026-05-06')}`)
  })
})

describe('useBrakeText labelFor', () => {
  it('names the two-wheeler corners Front and Rear (#272)', () => {
    const { result } = renderHook(() => useBrakeText())
    expect(result.current.labelFor('F')).toBe('Front')
    expect(result.current.labelFor('R')).toBe('Rear')
  })

  it('names the trailer corners', () => {
    const { result } = renderHook(() => useBrakeText())
    expect(result.current.labelFor('SL')).toBe('Left')
    expect(result.current.labelFor('SR')).toBe('Right')
    expect(result.current.labelFor('ML')).toBe('Middle Left')
    expect(result.current.labelFor('MR')).toBe('Middle Right')
  })
})

describe('useBrakeText typeLabel', () => {
  it('names a trailer axle with no brakes', () => {
    const { result } = renderHook(() => useBrakeText())
    expect(result.current.typeLabel('disc')).toBe('Disc')
    expect(result.current.typeLabel('drum')).toBe('Drum')
    expect(result.current.typeLabel('none')).toBe('No brakes')
  })
})

describe('useBrakeText axleLabel', () => {
  it('heads every axle, a lone trailer axle just "Axle"', () => {
    const { result } = renderHook(() => useBrakeText())
    expect(result.current.axleLabel('front')).toBe('Front axle')
    expect(result.current.axleLabel('middle')).toBe('Middle axle')
    expect(result.current.axleLabel('rear')).toBe('Rear axle')
    expect(result.current.axleLabel('single')).toBe('Axle')
  })
})

describe('useBrakeText on a trailer', () => {
  const chip = (c: BrakeCorner) => {
    const { result } = renderHook(() => useBrakeText())
    return result.current.chip(c)
  }

  it('a trailer corner reads no odometer', () => {
    // The chip still follows the thickness band; only the estimate is gone.
    const fine = corner({ wear_status: 'usage_not_tracked', condition: 'ok', shoe_mm: '4.00', thinnest_mm: '4.00' })
    expect(summary(fine)).toBe('No odometer on a trailer, so no wear estimate')
    expect(summary(fine, 'hours')).toBe('No odometer on a trailer, so no wear estimate')
    expect(chip(fine)).toEqual({ label: 'OK', tone: 'success' })
    expect(chip({ ...fine, condition: 'due_soon' })).toEqual({ label: 'Due soon', tone: 'warning' })
  })

  it('a no-brake corner says so', () => {
    const none = corner({ brake_type: 'none', wear_status: 'no_brakes', condition: 'unknown' })
    expect(summary(none)).toBe('This axle has no brakes')
    // Not "Not measured": there's nothing on it to measure.
    expect(chip(none)).toEqual({ label: 'No brakes', tone: 'muted' })
  })

  const measured = (c: BrakeCorner, o: BrakeOverview): string => {
    const { result } = renderHook(() => useBrakeText())
    return result.current.measuredLine(c, o)
  }
  // A reading from back when it was set up as a car, so the reading is there to drop.
  const fromACar = { measured_on: '2026-04-01', measured_odometer_km: '30000.00', measured_hours: '120.0' }

  it.each([
    ['at the minimum', 'at_or_below_minimum'],
    ['in the band', 'usage_not_tracked'],
  ] as const)('a trailer corner %s shows the date without an old odometer', (_, wear_status) => {
    const c = corner({ ...fromACar, wear_status })
    const date = formatDateForDisplay('2026-04-01')
    expect(measured(c, { ...overview('distance'), tracks_distance: false })).toBe(date)
    expect(measured(c, { ...overview('hours'), tracks_hours: false })).toBe(date)
  })

  it('a car, a tractor and a car with an hour meter keep the reading', () => {
    // Guard, passes at t=0. Mutants: drop it on either axis missing.
    const c = corner({ ...fromACar, wear_status: 'at_or_below_minimum' })
    const date = formatDateForDisplay('2026-04-01')
    expect(measured(c, overview('distance'))).toBe(`${date} @ 30000 km`)
    expect(measured(c, overview('hours'))).toBe(`${date} @ ${formatHours('120.0')}`)
    expect(measured(c, { ...overview('distance'), tracks_hours: true })).toBe(`${date} @ 30000 km`)
  })
})
