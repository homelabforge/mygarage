import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ChangeEvent } from 'react'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// A t that shows its params, so the toast text says what went into it.
const i18n = vi.hoisted(() => ({
  t: (key: string, params?: Record<string, unknown>): string => {
    if (key === 'vehicles:detail.misc.importClauseSeparator') return ', '
    return params ? `${key} (${Object.values(params).join(' | ')})` : key
  },
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: i18n.t, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }),
}))

import { toast } from 'sonner'
import { useCsvImportHandler, type CsvImportCallbacks } from '../useCsvImportHandler'
import type { CsvImportResult } from '../../utils/importSummary'

const LIST_KEYS = { errors: 'x.importErrors', warnings: 'x.importWarnings' }
const CLEAN: CsvImportResult = { success_count: 2, skipped_count: 0, error_count: 0, errors: [], warnings: [] }

type Sent = { form: FormData; callbacks: CsvImportCallbacks<CsvImportResult> }

function setup() {
  const sent: Sent[] = []
  const send = vi.fn((form: FormData, callbacks: CsvImportCallbacks<CsvImportResult>) => {
    sent.push({ form, callbacks })
  })
  const { result } = renderHook(() =>
    useCsvImportHandler({
      send,
      summarize: (r) => `summary ${r.success_count}`,
      listKeys: LIST_KEYS,
      action: 'import things',
    }),
  )
  return { sent, send, handler: () => result.current }
}

const picked = (files: File[]): ChangeEvent<HTMLInputElement> =>
  ({ target: { files } }) as unknown as ChangeEvent<HTMLInputElement>

beforeEach(() => {
  vi.resetAllMocks()
})

describe('useCsvImportHandler', () => {
  it('posts the file with skip_duplicates on, then any extra fields in order', () => {
    const run = setup()
    const file = new File(['x'], 'a.csv')
    act(() => run.handler().post(file, { odometer_unit: 'mi', decimal_separator: ',' }))
    expect(run.sent).toHaveLength(1)
    expect([...run.sent[0].form.entries()]).toEqual([
      ['file', file],
      ['skip_duplicates', 'true'],
      ['odometer_unit', 'mi'],
      ['decimal_separator', ','],
    ])
  })

  it('the picker posts what was picked, and nothing when nothing was', () => {
    const run = setup()
    act(() => run.handler().onFileChange(picked([])))
    expect(run.send).not.toHaveBeenCalled()
    const file = new File(['x'], 'a.csv')
    act(() => run.handler().onFileChange(picked([file])))
    expect(run.sent[0].form.get('file')).toBe(file)
  })

  it('a clean result is the success toast with the summary, at the default duration', () => {
    const run = setup()
    act(() => run.handler().post(new File(['x'], 'a.csv')))
    run.sent[0].callbacks.onSuccess(CLEAN)
    expect(toast.success).toHaveBeenCalledWith('summary 2', { duration: undefined })
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('a row error makes it the error toast, listing the row, for 10 seconds', () => {
    const run = setup()
    act(() => run.handler().post(new File(['x'], 'a.csv')))
    run.sent[0].callbacks.onSuccess({ ...CLEAN, error_count: 1, errors: ['Row 3: bad'] })
    expect(toast.error).toHaveBeenCalledWith('x.importErrors (summary 2 | Row 3: bad)', { duration: 10_000 })
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('a failed upload toasts the action', () => {
    const run = setup()
    act(() => run.handler().post(new File(['x'], 'a.csv')))
    run.sent[0].callbacks.onError(new Error('boom'))
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('import things')
  })

  it('settling empties the picker so the same file can go again', () => {
    const run = setup()
    const input = document.createElement('input')
    input.value = 'a.csv'
    run.handler().fileInputRef.current = input
    act(() => run.handler().post(new File(['x'], 'a.csv')))
    run.sent[0].callbacks.onSettled()
    expect(input.value).toBe('')
  })

  it('openPicker clicks the input', () => {
    const run = setup()
    const input = document.createElement('input')
    const click = vi.spyOn(input, 'click')
    run.handler().fileInputRef.current = input
    run.handler().openPicker()
    expect(click).toHaveBeenCalledTimes(1)
  })
})
