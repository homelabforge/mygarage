import { describe, it, expect } from 'vitest'
import type { TFunction } from 'i18next'
import { makeOdometerRecordSchema } from '../odometer'
import { IMPERIAL_UNITS, METRIC_UNITS } from '@/__tests__/factories'
import { makeUnitFormat } from '@/utils/unitFormat'

// Same shape as the global react-i18next mock in src/__tests__/setup.ts:
// messages come back as their i18n key, which is all these tests need.
const t = ((key: string) => key) as unknown as TFunction

const odometerRecordSchema = makeOdometerRecordSchema(t, makeUnitFormat(METRIC_UNITS).distance)

describe('Odometer Record Schema', () => {
  const validOdometer = {
    date: '2024-03-01',
    odometer_km: 52340,
  }

  it('validates valid odometer record', () => {
    const result = odometerRecordSchema.safeParse(validOdometer)
    expect(result.success).toBe(true)
  })

  it('validates with optional notes', () => {
    const result = odometerRecordSchema.safeParse({
      ...validOdometer,
      notes: 'Recorded at oil change',
    })
    expect(result.success).toBe(true)
  })

  it('requires date', () => {
    const result = odometerRecordSchema.safeParse({ odometer_km: 52340 })
    expect(result.success).toBe(false)
  })

  it('requires mileage', () => {
    const result = odometerRecordSchema.safeParse({ date: '2024-03-01' })
    expect(result.success).toBe(false)
  })

  it('requires date in YYYY-MM-DD format', () => {
    const result = odometerRecordSchema.safeParse({
      ...validOdometer,
      date: 'March 1, 2024',
    })
    expect(result.success).toBe(false)
  })

  it('rejects negative mileage', () => {
    const result = odometerRecordSchema.safeParse({
      ...validOdometer,
      odometer_km: -1,
    })
    expect(result.success).toBe(false)
  })

  it('accepts non-integer odometer_km (canonical km Decimal)', () => {
    // Under metric-canonical, odometer_km is a Decimal in km.
    // Non-integer values are valid (e.g. mile-to-km conversions).
    const result = odometerRecordSchema.safeParse({
      ...validOdometer,
      odometer_km: 52340.5,
    })
    expect(result.success).toBe(true)
  })

  it('rejects mileage exceeding max', () => {
    const result = odometerRecordSchema.safeParse({
      ...validOdometer,
      odometer_km: 100_000_001,
    })
    expect(result.success).toBe(false)
  })

  // The cap is the server's 99,999,999.99 km in the user's unit, not 9,999,999 of whatever the box shows.
  it.each([
    [METRIC_UNITS, 12_345_678, null],
    [METRIC_UNITS, 100_000_001, 'common:httpError.bound.atMost 99,999,999 km'],
    [IMPERIAL_UNITS, 62_137_119, null],
    [IMPERIAL_UNITS, 62_137_120, 'common:httpError.bound.atMost 62,137,119 mi'],
  ])('caps the reading at the server bound in the user unit (%#)', (units, reading, message) => {
    const tWithBound = ((key: string, values?: { bound?: string }) =>
      values?.bound ? `${key} ${values.bound}` : key) as unknown as TFunction
    const result = makeOdometerRecordSchema(tWithBound, makeUnitFormat(units).distance).safeParse({
      ...validOdometer,
      odometer_km: reading,
    })
    const got = result.success ? null : (result.error.issues.find((i) => i.path[0] === 'odometer_km')?.message ?? null)
    expect(got).toBe(message)
  })
})
