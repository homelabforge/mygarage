import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useFormSubmit } from '../useFormSubmit'
import { parseApiError } from '@/utils/httpErrorHandler'

// Real axios AxiosError instances extend Error (unlike the plain-object
// fakes used elsewhere in this suite for parseApiError, which only checks
// the `isAxiosError` property). The pre-fix hook branched on `err instanceof
// Error`, so the fake here must ALSO be a genuine Error instance or the old
// buggy branch and the new one would coincidentally produce the same output
// and the regression would go undetected.
function fakeAxiosError(status: number, data: unknown): Error & { isAxiosError: true; response: unknown } {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    isAxiosError: true as const,
    response: { status, data },
  })
}

// Regression fence for the final-review I3 finding: useFormSubmit powers the
// submit banner of WarrantyForm, HoursRecordForm, OdometerRecordForm and
// NoteForm. The pre-fix hook branched on whether the caught value was an
// Error instance and, if so, read its `.message` directly — which for an
// AxiosError returns the raw status line ("Request failed with status code
// 422") instead of the backend's actual field-validation detail — the #140
// opaque-string class this whole release exists to remove, still reachable
// through the ONE component this branch's own numeric-input migration
// touched most (two of the four forms had fields migrated).
describe('useFormSubmit error surfacing', () => {
  const onSuccess = vi.fn()
  const onClose = vi.fn()

  beforeEach(() => {
    onSuccess.mockClear()
    onClose.mockClear()
  })

  it('surfaces a 422 AxiosError detail through getActionErrorMessage, not the raw axios status line', async () => {
    const axiosError = fakeAxiosError(422, {
      error: true,
      message: 'Validation error',
      details: [{ type: 'greater_than_equal', loc: ['body', 'hours'], msg: 'Input should be >= 0' }],
    })
    const submitFn = vi.fn().mockRejectedValue(axiosError)

    const { result } = renderHook(() =>
      useFormSubmit(submitFn, { onSuccess, onClose, action: 'save the hours record' }),
    )

    await act(async () => {
      await result.current.handleSubmit({} as never)
    })

    // Not the axios status line — that's the exact bug being fenced.
    expect(result.current.error).not.toBe('Request failed with status code 422')
    // The hook only hands back a banner, so a field list becomes "check your input".
    expect(result.current.error).toBe('Failed to save the hours record. Please check your input.')
    // And the field problem is read from `details`, ready for a form that places it.
    expect(parseApiError(axiosError).fieldErrors).toEqual([
      { field: 'hours', message: 'Input should be >= 0', type: 'greater_than_equal' },
    ])
    expect(onSuccess).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('surfaces a 404 detail string verbatim (not the axios status line)', async () => {
    const axiosError = fakeAxiosError(404, { detail: 'Hours record not found' })
    const submitFn = vi.fn().mockRejectedValue(axiosError)

    const { result } = renderHook(() =>
      useFormSubmit(submitFn, { onSuccess, onClose, action: 'save the hours record' }),
    )

    await act(async () => {
      await result.current.handleSubmit({} as never)
    })

    expect(result.current.error).toBe('Hours record not found')
  })

  it('clears the error and calls onSuccess/onClose on a successful submit', async () => {
    const submitFn = vi.fn().mockResolvedValue(undefined)
    const { result } = renderHook(() =>
      useFormSubmit(submitFn, { onSuccess, onClose, action: 'save the hours record' }),
    )

    await act(async () => {
      await result.current.handleSubmit({} as never)
    })

    expect(result.current.error).toBeNull()
    expect(onSuccess).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  describe('with the form\'s fields', () => {
    const envelope = (field: string, msg: string): Error =>
      fakeAxiosError(422, {
        error: true,
        message: 'Validation error',
        details: [{ type: 'greater_than_equal', loc: ['body', field], msg }],
      })

    it('puts a 422 on a known field under that field, with no banner', async () => {
      const setFieldError = vi.fn()
      const submitFn = vi.fn().mockRejectedValue(envelope('engine_hours', 'Input should be >= 0'))
      const { result } = renderHook(() =>
        useFormSubmit<{ engine_hours: number }>(submitFn, {
          onSuccess,
          onClose,
          action: 'save the hours record',
          fields: { setError: setFieldError, known: ['engine_hours'] },
        }),
      )

      await act(async () => {
        await result.current.handleSubmit({ engine_hours: -1 })
      })

      expect(setFieldError).toHaveBeenCalledWith('engine_hours', { type: 'server', message: 'Input should be >= 0' })
      expect(result.current.error).toBeNull()
    })

    it('banners a 422 on a field the form does not have', async () => {
      const setFieldError = vi.fn()
      const submitFn = vi.fn().mockRejectedValue(envelope('vin', 'Bad key'))
      const { result } = renderHook(() =>
        useFormSubmit<{ engine_hours: number }>(submitFn, {
          onSuccess,
          onClose,
          action: 'save the hours record',
          fields: { setError: setFieldError, known: ['engine_hours'] },
        }),
      )

      await act(async () => {
        await result.current.handleSubmit({ engine_hours: 1 })
      })

      expect(setFieldError).not.toHaveBeenCalled()
      expect(result.current.error).toBe('Failed to save the hours record. Please check your input.')
    })
  })
})
