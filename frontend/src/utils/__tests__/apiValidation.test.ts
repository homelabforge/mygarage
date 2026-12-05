import { describe, it, expect } from 'vitest'
import { parseValidationErrors, isFieldValidationIssueArray } from '@/utils/apiValidation'

describe('parseValidationErrors', () => {
  it('maps a body field to a bare field name', () => {
    // verbatim shape from the issue #140 container log
    const detail = [
      { type: 'decimal_parsing', loc: ['body', 'premium_amount'], msg: 'Input should be a valid decimal', input: '528,25' },
      { type: 'decimal_parsing', loc: ['body', 'deductible'], msg: 'Input should be a valid decimal', input: '' },
    ]
    expect(parseValidationErrors(detail)).toEqual([
      { field: 'premium_amount', message: 'Input should be a valid decimal', type: 'decimal_parsing' },
      { field: 'deductible', message: 'Input should be a valid decimal', type: 'decimal_parsing' },
    ])
  })

  it('renders nested and indexed locs in react-hook-form path syntax', () => {
    const detail = [{ type: 'missing', loc: ['body', 'items', 0, 'qty'], msg: 'Field required' }]
    expect(parseValidationErrors(detail)[0].field).toBe('items.0.qty')
  })

  it('keeps non-body locs distinguishable rather than colliding with form fields', () => {
    const detail = [{ type: 'missing', loc: ['query', 'vin'], msg: 'Field required' }]
    expect(parseValidationErrors(detail)[0].field).toBe('query.vin')
  })

  it('keeps a bare body loc as a form-level problem, without "Value error, "', () => {
    // A model validator: the whole body broke a rule, so no field owns it.
    const detail = [{ type: 'value_error', loc: ['body'], msg: 'Value error, end date must be after start date' }]
    expect(parseValidationErrors(detail)).toEqual([
      { field: '', message: 'end date must be after start date', type: 'value_error' },
    ])
  })

  it('reads an empty loc as form-level too', () => {
    // The topic map PATCH re-raises its model's own error with no loc at all.
    const detail = [{ type: 'value_error', loc: [], msg: 'Value error, A telemetry topic needs a parameter key' }]
    expect(parseValidationErrors(detail)).toEqual([
      { field: '', message: 'A telemetry topic needs a parameter key', type: 'value_error' },
    ])
  })

  it('drops "Value error, " from a field-level message too', () => {
    const detail = [{ type: 'value_error', loc: ['body', 'title'], msg: 'Value error, Title is blank' }]
    expect(parseValidationErrors(detail)[0].message).toBe('Title is blank')
  })

  it('carries an object ctx, so a bound can be read as a number', () => {
    const detail = [{ type: 'less_than_equal', loc: ['body', 'odometer_km'], msg: 'Input should be less than or equal to 99999999.99', ctx: { le: 99999999.99 } }]
    expect(parseValidationErrors(detail)[0].ctx).toEqual({ le: 99999999.99 })
  })

  it('leaves out a ctx that is not an object', () => {
    const detail = [{ type: 'less_than_equal', loc: ['body', 'odometer_km'], msg: 'no', ctx: "{'le': 5}" }]
    expect(parseValidationErrors(detail)[0]).not.toHaveProperty('ctx')
  })

  it('returns empty for shapes that are not validation arrays', () => {
    expect(parseValidationErrors('Not found')).toEqual([])
    expect(parseValidationErrors(undefined)).toEqual([])
    expect(parseValidationErrors({ detail: 'oops' })).toEqual([])
    expect(parseValidationErrors([{ nope: true }])).toEqual([])
  })
})

describe('isFieldValidationIssueArray', () => {
  it('accepts a well-formed array and rejects a string detail', () => {
    expect(isFieldValidationIssueArray([{ type: 'missing', loc: ['body', 'x'], msg: 'r' }])).toBe(true)
    expect(isFieldValidationIssueArray('Vehicle not found')).toBe(false)
  })

  it('rejects an empty array, which carries no problem to show', () => {
    expect(isFieldValidationIssueArray([])).toBe(false)
  })

  it('rejects a loc holding anything but strings and numbers', () => {
    expect(isFieldValidationIssueArray([{ type: 'missing', loc: ['body', { x: 1 }], msg: 'r' }])).toBe(false)
    expect(isFieldValidationIssueArray([{ type: 'missing', loc: ['body', null], msg: 'r' }])).toBe(false)
    // Indexed paths stay legal.
    expect(isFieldValidationIssueArray([{ type: 'missing', loc: ['body', 'items', 0], msg: 'r' }])).toBe(true)
  })
})
