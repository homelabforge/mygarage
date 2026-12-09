/**
 * A trailer's brake corner card, in the English a person reads.
 *
 * A trailer has no odometer, so there's never a wear estimate. The card leaves
 * out a row that only says so, or asks for a measurement to start one, and
 * keeps the lining, the limits, replace now and the no-brakes reason. A car's
 * card is as it was.
 */
import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

import { brakeAxle, brakeCorner, brakeOverview } from '../../../__tests__/factories'
import type { BrakeCorner, BrakeOverview } from '../../../types/brake'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

vi.mock('../../../hooks/useUnitFormat', () => ({
  useUnitFormat: () => ({ distance: { format: (v: number | null) => `${v} km` } }),
}))

import BrakeCornerCard from '../BrakeCornerCard'
import { formatMm } from '../useBrakeText'

const SINGLE = brakeAxle('single')
const TRAILER = brakeOverview({
  tracks_distance: false,
  tracks_hours: false,
  axles: [SINGLE],
  corners: [],
  wheel_layout: 'trailer_single',
})

const measured = (overrides: Partial<BrakeCorner> = {}): BrakeCorner =>
  brakeCorner('SL', {
    brake_type: 'drum',
    condition: 'ok',
    wear_status: 'usage_not_tracked',
    measured_on: '2026-10-01',
    shoe_mm: '4.00',
    thinnest_mm: '4.00',
    ...overrides,
  })

const show = (corner: BrakeCorner, overview: BrakeOverview = TRAILER, axle = SINGLE): void => {
  render(
    <BrakeCornerCard corner={corner} axle={axle} overview={overview} onLog={vi.fn()} onJob={vi.fn()} onHistory={vi.fn()} />
  )
}
const row = (label: string): string | null | undefined => screen.getByText(label).nextElementSibling?.textContent

const LIMITS = `Drum · lining ${formatMm('5.00')} new, ${formatMm('1.50')} minimum`

describe("a trailer's brake corner card", () => {
  it('a measured corner has no wear estimate row, and keeps its lining and limits', () => {
    show(measured())
    expect(screen.queryByText('Wear estimate')).toBeNull()
    expect(screen.queryByText('No odometer on a trailer, so no wear estimate')).toBeNull()
    expect(screen.getAllByText('Shoe lining').length).toBeGreaterThan(0)
    expect(screen.getByText(LIMITS)).toBeInTheDocument()
  })

  it('new shoes never ask to be measured to start an estimate', () => {
    show(measured({ wear_status: 'replaced_not_measured', shoe_mm: null, thinnest_mm: null, measured_on: null }))
    expect(screen.queryByText('Wear estimate')).toBeNull()
    expect(screen.queryByText('New shoes, measure them to start the estimate')).toBeNull()
    expect(screen.getByText(LIMITS)).toBeInTheDocument()
  })

  it('a worn corner still says replace now', () => {
    show(measured({ wear_status: 'at_or_below_minimum', condition: 'replace_now', shoe_mm: '1.20', thinnest_mm: '1.20' }))
    expect(row('Wear estimate')).toBe('Replace now')
  })

  it('a corner with no brakes still says why', () => {
    const none = brakeAxle('single', { brake_type: 'none' })
    show(brakeCorner('SL', { brake_type: 'none', wear_status: 'no_brakes' }), { ...TRAILER, axles: [none] }, none)
    expect(row('Wear estimate')).toBe('This axle has no brakes')
  })

  it("a car's new shoes still ask to be measured", () => {
    // Guard for the anti-goal: the row follows the tracking flags, not the status alone.
    const rear = brakeAxle('rear')
    show(
      brakeCorner('RL', { brake_type: 'drum', condition: 'ok', wear_status: 'replaced_not_measured' }),
      brakeOverview(),
      rear
    )
    expect(row('Wear estimate')).toBe('New shoes, measure them to start the estimate')
  })
})
