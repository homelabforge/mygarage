/**
 * A tank whose level hasn't been measured since: the sensor is still heard,
 * but every read since the level was rejected (an emptied holding tank gives
 * no echo, and the gateway then publishes no level at all).
 *
 * Read in the shipped English, strict, so the words a screen reader hears are
 * the ones asserted, interpolation and all.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'

import type { LiveSensor, TelemetryLatestValue } from '@/types/livelink'
import { presetUnitsFor } from '@/types/units'
import { makeUnitFormat } from '@/utils/unitFormat'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

import TankCard from '../TankCard'

const UNITS = makeUnitFormat(presetUnitsFor('metric', 'us'))
const K = (suffix: string): string => `PROPANE_T1_${suffix}`
const LEVEL_AT = '2026-09-22T12:00:00Z'
/** A server timestamp `seconds` after the level's. */
const after = (seconds: number): string => new Date(Date.parse(LEVEL_AT) + seconds * 1000).toISOString()

const SENSOR: LiveSensor = {
  device_id: 'mopeka-t1',
  label: 'Grey tank',
  preset_key: 'mopeka',
  online: true,
  last_seen: LEVEL_AT,
  fill_key: K('LEVEL_PCT'),
  stale_key: K('REJECTED'),
  tank_contents: 'grey_water',
  readings: [
    { param_key: K('LEVEL_PCT'), format: 'value', max_value: null },
    { param_key: K('REJECTED'), format: 'count', max_value: null },
  ],
}

const reading = (suffix: string, value: number, timestamp: string, over: Partial<TelemetryLatestValue> = {}) =>
  ({
    param_key: K(suffix),
    value,
    unit: suffix === 'LEVEL_PCT' ? '%' : null,
    display_name: `Grey tank ${suffix}`,
    timestamp,
    in_warning: false,
    show_on_dashboard: true,
    ...over,
  }) satisfies TelemetryLatestValue

const level = (over: Partial<TelemetryLatestValue> = {}) => reading('LEVEL_PCT', 40, LEVEL_AT, over)
const rejected = (count: number, timestamp: string) => reading('REJECTED', count, timestamp)

const card = (values: TelemetryLatestValue[]) => (
  <TankCard sensor={SENSOR} values={new Map(values.map((v) => [v.param_key, v]))} unitFormat={UNITS} />
)

const tank = (): HTMLElement => screen.getByRole('img')
const fill = (container: HTMLElement): Element | null => container.querySelector('rect[clip-path]')
const OLD_LABEL = 'Level 40%, last measured about 1 hour ago'

beforeEach(() => {
  // The browser's clock only words the age; it never decides the marker.
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-09-22T13:00:00Z'))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('TankCard: a level not measured since', () => {
  it('marks the level old once rejected reads come more than 5 minutes after it, grey while past no line', () => {
    const { container } = render(card([level(), rejected(3, after(5 * 60 + 1))]))

    expect(screen.getByText('Old reading')).toBeInTheDocument()
    expect(tank()).toHaveAccessibleName(OLD_LABEL)
    expect(fill(container)).toHaveClass('fill-text-faint')
    // Still heard, so still connected: only the level is old.
    expect(screen.getByText('Connected')).toBeInTheDocument()
  })

  it.each([
    ['critical_high', 'fill-danger', 'Critical'],
    ['critical', 'fill-danger', 'Critical'],
    ['high', 'fill-warning', 'High'],
    ['low', 'fill-warning', 'Low'],
  ] as const)(
    'keeps the %s colour on an old level past a line, and says it is old',
    (band, fillClass, bandWord) => {
      // A black tank that crossed Critical and then lost its echo must not go
      // grey: the last level it measured is still past the line.
      const { container } = render(card([level({ alert_band: band }), rejected(2, after(3600))]))

      expect(screen.getByText('Old reading')).toBeInTheDocument()
      expect(screen.queryByText(bandWord)).not.toBeInTheDocument()
      // The band in words too, for a screen reader: colour alone can't carry an alert.
      expect(tank()).toHaveAccessibleName(`${bandWord}. ${OLD_LABEL}`)
      expect(fill(container)).toHaveClass(fillClass)
      expect(fill(container)).not.toHaveClass('fill-text-faint')
    },
  )

  it('shows no marker while every read since the level is good (guard)', () => {
    // Guard: passes on main, which has no marker. Its pair is the first test: the same
    // gap with a non-zero count marks it.
    render(card([level(), rejected(0, after(3600))]))

    expect(screen.queryByText('Old reading')).not.toBeInTheDocument()
    expect(tank()).toHaveAccessibleName('Level 40%')
  })

  it('shows no marker when the rejected count is older than the level', () => {
    const { rerender } = render(card([level(), rejected(3, after(-3600))]))

    expect(screen.queryByText('Old reading')).not.toBeInTheDocument()
    expect(tank()).toHaveAccessibleName('Level 40%')

    // The same count, after the level instead.
    rerender(card([level(), rejected(3, after(3600))]))
    expect(screen.getByText('Old reading')).toBeInTheDocument()
  })

  it.each([60, 5 * 60 - 1, 5 * 60])(
    'shows no marker when the rejected count is only %ss newer: a sloshing tank must not flicker',
    (seconds) => {
      const { rerender } = render(card([level(), rejected(1, after(seconds))]))

      expect(screen.queryByText('Old reading')).not.toBeInTheDocument()
      expect(tank()).toHaveAccessibleName('Level 40%')

      rerender(card([level(), rejected(1, after(5 * 60 + 1))]))
      expect(screen.getByText('Old reading')).toBeInTheDocument()
    },
  )

  it('shows no marker without a level, which still reads as not reported yet', () => {
    const { rerender } = render(card([rejected(5, after(3600))]))

    expect(screen.queryByText('Old reading')).not.toBeInTheDocument()
    expect(tank()).toHaveAccessibleName('Level not reported yet')

    rerender(card([level(), rejected(5, after(3600))]))
    expect(screen.getByText('Old reading')).toBeInTheDocument()
  })

  it.each([
    ['a day behind', '2026-09-21T13:00:00Z'],
    ['a day ahead', '2026-09-23T13:00:00Z'],
  ])("goes by the server's timestamps alone, with the browser clock %s", (_, now) => {
    vi.setSystemTime(new Date(now))

    const { rerender } = render(card([level(), rejected(3, after(4 * 60))]))
    expect(screen.queryByText('Old reading')).not.toBeInTheDocument()

    rerender(card([level(), rejected(3, after(6 * 60))]))
    expect(screen.getByText('Old reading')).toBeInTheDocument()
  })
})
