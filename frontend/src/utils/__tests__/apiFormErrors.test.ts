import { describe, it, expect, vi } from 'vitest'
import type { Path } from 'react-hook-form'
import {
  applyServerErrors,
  applyControlledFieldErrors,
  editableAt,
  pastBaseline,
  withoutFieldError,
} from '@/utils/apiFormErrors'
import { actionErrorMessage } from '@/utils/httpErrorHandler'
import { makeUnitFormat } from '@/utils/unitFormat'
import { IMPERIAL_UNITS, METRIC_UNITS } from '@/__tests__/factories'

const axios422 = (details: unknown): unknown => ({
  isAxiosError: true,
  message: 'Request failed with status code 422',
  response: { status: 422, data: { error: true, message: 'Validation error', details } },
})

interface TestValues {
  premium_amount?: number
  deductible?: number
}

describe('applyServerErrors', () => {
  it('attaches a known field', () => {
    const setFieldError = vi.fn()
    const knownFields: ReadonlyArray<Path<TestValues>> = ['premium_amount', 'deductible']
    const r = applyServerErrors(setFieldError, axios422([
      { type: 'decimal_parsing', loc: ['body', 'deductible'], msg: 'Input should be a valid decimal' },
    ]), knownFields)

    expect(r.attached.map(p => p.field)).toEqual(['deductible'])
    expect(r.unhandled).toEqual([])
    expect(setFieldError).toHaveBeenCalledWith('deductible', {
      type: 'server', message: 'Input should be a valid decimal',
    })
  })

  it('leaves an unknown field unhandled instead of attaching it somewhere wrong', () => {
    const setFieldError = vi.fn()
    const knownFields: ReadonlyArray<Path<TestValues>> = ['premium_amount']
    const r = applyServerErrors(setFieldError, axios422([
      { type: 'missing', loc: ['query', 'vin'], msg: 'Field required' },
    ]), knownFields)

    expect(r.attached).toEqual([])
    expect(r.unhandled.map(p => p.field)).toEqual(['query.vin'])
    expect(setFieldError).not.toHaveBeenCalled()
  })

  // [rev2] the regression the boolean return hid
  it('reports BOTH attached and unhandled for a mixed payload', () => {
    const setFieldError = vi.fn()
    const knownFields: ReadonlyArray<Path<TestValues>> = ['deductible']
    const r = applyServerErrors(setFieldError, axios422([
      { type: 'decimal_parsing', loc: ['body', 'deductible'], msg: 'bad decimal' },
      { type: 'missing', loc: ['query', 'vin'], msg: 'Field required' },
    ]), knownFields)

    expect(r.attached.map(p => p.field)).toEqual(['deductible'])
    expect(r.unhandled.map(p => p.field)).toEqual(['query.vin'])
  })

  it('does nothing for a non-validation error', () => {
    const setFieldError = vi.fn()
    const knownFields: ReadonlyArray<Path<TestValues>> = ['premium_amount']
    const r = applyServerErrors(setFieldError, new Error('boom'), knownFields)
    expect(r.attached).toEqual([])
    expect(r.unhandled).toEqual([])
    expect(setFieldError).not.toHaveBeenCalled()
  })

  it('rejects a field name the form does not register (compile-time)', () => {
    // Fence for the ReadonlyArray<Path<T>> signature. If someone widens
    // knownFields back to string[], @ts-expect-error becomes an UNUSED
    // suppression and tsc fails — which is the point.
    const setFieldError = vi.fn()
    applyServerErrors<TestValues>(setFieldError, new Error('x'), [
      'premium_amount',
      // @ts-expect-error — not a key of TestValues
      'policy_numbr',
    ])
    expect(setFieldError).not.toHaveBeenCalled()
  })
})

describe('the parsed error the apply functions hand back', () => {
  // So the catch block builds its banner from this parse instead of parsing again.
  it('comes back from applyServerErrors', () => {
    const knownFields: ReadonlyArray<Path<TestValues>> = ['deductible']
    const r = applyServerErrors(vi.fn(), axios422([
      { type: 'decimal_parsing', loc: ['body', 'deductible'], msg: 'bad decimal' },
    ]), knownFields)
    expect(r.parsed.status).toBe(422)
    expect(r.parsed.fieldErrors.map(p => p.field)).toEqual(['deductible'])
  })

  it('comes back from applyControlledFieldErrors, ready for the banner', () => {
    const r = applyControlledFieldErrors({
      isAxiosError: true,
      message: 'Request failed with status code 403',
      response: { status: 403, data: { detail: 'Nope' } },
    }, ['title'])
    expect(r.parsed.status).toBe(403)
    expect(actionErrorMessage(r.parsed, 'save the record')).toBe('Nope')
  })
})

describe("a model's rule no field shows", () => {
  interface VisitValues {
    notes?: string
  }

  it('reads in the banner in its own words, each once', () => {
    const err = axios422([
      { type: 'value_error', loc: ['body', 'line_items', '0', 'reminder'], msg: 'Value error, This reminder needs a due date' },
      { type: 'value_error', loc: ['body', 'line_items', '2', 'reminder'], msg: 'Value error, This reminder needs a due date' },
      { type: 'assertion_error', loc: ['body', 'vehicles', '0', 'coverages', '1'], msg: 'A coverage was given an amount it does not have' },
    ])
    const r = applyControlledFieldErrors(err, ['notes'])
    expect(actionErrorMessage(r.parsed, 'save the visit')).toBe(
      'This reminder needs a due date. A coverage was given an amount it does not have'
    )
  })

  it('stays with its field when the form shows that field, and leaves the banner', () => {
    const err = axios422([
      { type: 'value_error', loc: ['body', 'notes'], msg: 'Value error, Notes are too shouty' },
      { type: 'value_error', loc: ['body', 'line_items', '0'], msg: 'Value error, The line items got mixed up' },
    ])
    const setFieldError = vi.fn()
    const r = applyServerErrors<VisitValues>(setFieldError, err, ['notes'])
    expect(setFieldError).toHaveBeenCalledWith('notes', { type: 'server', message: 'Notes are too shouty' })
    expect(actionErrorMessage(r.parsed, 'save the visit')).toBe('The line items got mixed up')
  })

  it('still says check your input beside one for a problem with no words of its own', () => {
    const err = axios422([
      { type: 'value_error', loc: ['body', 'line_items', '0', 'reminder'], msg: 'Value error, This reminder needs a due date' },
      { type: 'missing', loc: ['body', 'line_items', '0', 'description'], msg: 'Field required' },
    ])
    const r = applyControlledFieldErrors(err, ['notes'])
    expect(actionErrorMessage(r.parsed, 'save the visit')).toBe(
      'This reminder needs a due date. Failed to save the visit. Please check your input.'
    )
  })
})

describe('withoutFieldError', () => {
  // Guard: it passed the day it was written. The form tests can't see this one,
  // so the mutant that kills it is dropping the hasOwn early return (always copy),
  // which re-renders the form on every keystroke of a field that was fine.
  it('hands back the same map when that field has no error', () => {
    const errors = { misc_fees: 'common:mustNotBeNegative' }
    expect(withoutFieldError(errors, 'tax_amount')).toBe(errors)
  })
})

// A bound on a metric field, sent the way the server sends it. Expected numbers
// are worked by hand: 99999999.99 km / 1.609344 = 62137119.2 mi, floored for an
// upper bound; 235.214583 / 999.9999 = 0.2352 MPG, raised for a lower one.
describe('a server bound on a field the form shows in converted units', () => {
  interface OdoValues {
    odometer_km?: number
    notes?: string
  }
  const bound = (type: string, ctx: unknown, field = 'odometer_km'): unknown =>
    axios422([{ type, loc: ['body', field], msg: `Input should be ${type} the km number`, ctx }])
  const miles = makeUnitFormat(IMPERIAL_UNITS)
  const km = makeUnitFormat(METRIC_UNITS)
  const known: ReadonlyArray<Path<OdoValues>> = ['odometer_km', 'notes']

  const placed = (err: unknown, units: Parameters<typeof applyServerErrors<OdoValues>>[3]): string => {
    const setFieldError = vi.fn()
    applyServerErrors<OdoValues>(setFieldError, err, known, units)
    return setFieldError.mock.calls[0][1].message
  }

  it('says an upper bound in miles to a miles user', () => {
    expect(placed(bound('less_than_equal', { le: 99999999.99 }), { odometer_km: miles.distance })).toBe(
      'Must be at most 62,137,119 mi'
    )
  })

  it('says it in km to a km user', () => {
    expect(placed(bound('less_than_equal', { le: 99999999.99 }), { odometer_km: km.distance })).toBe(
      'Must be at most 99,999,999 km'
    )
  })

  it('says each of the four bound kinds', () => {
    const odo = { odometer_km: miles.distance }
    // 100 km is 62.1 mi: 62 is allowed, so "less than" names 63.
    expect(placed(bound('less_than', { lt: 100 }), odo)).toBe('Must be less than 63 mi')
    expect(placed(bound('greater_than_equal', { ge: 0 }), odo)).toBe('Must be at least 0 mi')
    expect(placed(bound('greater_than', { gt: 0 }), odo)).toBe('Must be more than 0 mi')
    // 1 km is 0.62 mi: 1 mi is allowed, so "more than" names 0.
    expect(placed(bound('greater_than', { gt: 1 }), odo)).toBe('Must be more than 0 mi')
  })

  it('rounds an exclusive bound for its wording after turning it round', () => {
    // lt 999.9999 L/100km is gt 0.235 MPG, and 0.3 MPG is allowed, so it names 0.2.
    expect(placed(bound('less_than', { lt: 999.9999 }), { odometer_km: miles.consumption })).toBe(
      'Must be more than 0.2 MPG'
    )
  })

  it("doesn't read a bound unit off the object's prototype", () => {
    const err = axios422([
      { type: 'less_than_equal', loc: ['body', 'constructor'], msg: 'Input should be less than or equal to 5', ctx: { le: 5 } },
    ])
    expect(applyControlledFieldErrors(err, ['constructor'], {}).errorsByField).toEqual({
      constructor: 'Input should be less than or equal to 5',
    })
  })

  it('banners a whole-form message alone when every field problem has its field', () => {
    const err = axios422([
      { type: 'value_error', loc: ['body'], msg: 'Value error, The end date is too early' },
      { type: 'decimal_parsing', loc: ['body', 'odometer_km'], msg: 'Input should be a valid decimal' },
    ])
    const r = applyServerErrors<OdoValues>(vi.fn(), err, known)
    expect(actionErrorMessage(r.parsed, 'save the record')).toBe('The end date is too early')
    const loose = applyServerErrors<OdoValues>(vi.fn(), err, ['notes'])
    expect(actionErrorMessage(loose.parsed, 'save the record')).toBe(
      'The end date is too early. Failed to save the record. Please check your input.'
    )
  })

  it('says a bound at the precision the field takes, not the readout', () => {
    // A fuel volume reads to two places and takes three: 9,999.999 L is a value it sends.
    const volume = { odometer_km: editableAt(km.volume, 3) }
    expect(placed(bound('less_than_equal', { le: 9999.999 }), volume)).toBe('Must be at most 9,999.999 L')
    expect(placed(bound('less_than_equal', { le: 9999.999 }), { odometer_km: km.volume })).toBe(
      'Must be at most 9,999.99 L'
    )
    // In gallons it still floors, so the number quoted converts back under the cap.
    const gallons = { odometer_km: editableAt(miles.volume, 3) }
    expect(placed(bound('less_than_equal', { le: 9999.999 }), gallons)).toBe('Must be at most 2,641.720 gal')
  })

  it('turns the bound round for a unit that runs the other way (MPG)', () => {
    const economy = { odometer_km: miles.consumption }
    expect(placed(bound('less_than_equal', { le: 999.9999 }), economy)).toBe('Must be at least 0.3 MPG')
    // 0 L/100km has no MPG, so the server's own words stay.
    expect(placed(bound('greater_than_equal', { ge: 0 }), economy)).toBe(
      'Input should be greater_than_equal the km number'
    )
  })

  it('follows an offset scale (Fahrenheit)', () => {
    const temp = { odometer_km: miles.temperature }
    expect(placed(bound('greater_than_equal', { ge: -60 }), temp)).toBe('Must be at least -76.0 °F')
    expect(placed(bound('less_than_equal', { le: 70 }), temp)).toBe('Must be at most 158.0 °F')
  })

  it('says a bound on the absolute value as an interval past a baseline', () => {
    // 16093.44 km is 10,000 mi; past a 1,000 mi baseline that leaves 9,000.
    const interval = pastBaseline(miles.distance, 1609.344)
    expect(placed(bound('less_than_equal', { le: 16093.44 }), { odometer_km: interval })).toBe(
      'Must be at most 9,000 mi'
    )
  })

  it("keeps the server's text for a problem that isn't a bound", () => {
    const err = axios422([
      { type: 'decimal_parsing', loc: ['body', 'odometer_km'], msg: 'Input should be a valid decimal' },
    ])
    expect(placed(err, { odometer_km: miles.distance })).toBe('Input should be a valid decimal')
  })

  it("keeps the server's text when the bound isn't a number", () => {
    expect(placed(bound('less_than_equal', "{'le': 5}"), { odometer_km: miles.distance })).toBe(
      'Input should be less_than_equal the km number'
    )
    expect(placed(bound('less_than_equal', { lt: 5 }), { odometer_km: miles.distance })).toBe(
      'Input should be less_than_equal the km number'
    )
  })

  it("keeps the server's text on a field the form shows as typed", () => {
    expect(placed(bound('less_than_equal', { le: 99999999.99 }), undefined)).toBe(
      'Input should be less_than_equal the km number'
    )
  })

  it('does the same for a controlled form', () => {
    const r = applyControlledFieldErrors(bound('less_than_equal', { le: 99999999.99 }), ['odometer_km'], {
      odometer_km: miles.distance,
    })
    expect(r.errorsByField).toEqual({ odometer_km: 'Must be at most 62,137,119 mi' })
    expect(r.attached[0].message).toBe('Must be at most 62,137,119 mi')
  })
})
