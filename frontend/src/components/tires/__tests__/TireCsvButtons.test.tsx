import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

const importMutate = vi.fn()
const apiGet = vi.hoisted(() => vi.fn())

vi.mock('../../../hooks/queries/useTires', () => ({
  useImportTiresCSV: () => ({ mutate: importMutate, isPending: false }),
}))
vi.mock('../../../services/api', () => ({ default: { get: apiGet } }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// A t that shows the import keys' values, so the toast's counts and lists are visible.
const i18n = vi.hoisted(() => ({
  t: (key: string, params?: Record<string, unknown>): string => {
    if (key === 'vehicles:detail.misc.importClauseSeparator') return ', '
    return params && key.includes('import') ? `${key} (${Object.values(params).join(' | ')})` : key
  },
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: i18n.t, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }),
  Trans: ({ children }: { children: React.ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))
import { toast } from 'sonner'

import TireCsvButtons from '../TireCsvButtons'
import { installDownloadStubs } from '../../../__tests__/downloadStubs'

type ImportResult = { success_count: number; skipped_count: number; error_count: number; errors: string[]; warnings?: string[] }
type ImportOptions = { onSuccess: (r: ImportResult) => void; onError: (e: unknown) => void; onSettled: () => void }

const pickFile = (container: HTMLElement, file: File): void => {
  const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
  fireEvent.change(input, { target: { files: [file] } })
}

beforeEach(() => {
  vi.resetAllMocks()
})

describe('TireCsvButtons: export', () => {
  const dl = installDownloadStubs()

  it('fetches the tire CSV in the account units and saves it under the server\'s filename', async () => {
    apiGet.mockResolvedValue({
      data: new Blob(['Brand\n']),
      headers: { 'content-disposition': 'attachment; filename="2015_Honda_Fit_tires_20261130.csv"' },
    })
    render(<TireCsvButtons vin="V1" />)
    fireEvent.click(screen.getByRole('button', { name: 'tireList.exportCSV' }))
    await waitFor(() => expect(dl.downloads).toEqual(['2015_Honda_Fit_tires_20261130.csv']))
    // No ?units: the account's own tread and pressure units.
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/tires/csv', { responseType: 'blob' })
  })

  it('toasts the export action when the download fails', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    render(<TireCsvButtons vin="V1" />)
    fireEvent.click(screen.getByRole('button', { name: 'tireList.exportCSV' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('tireList.exportAction')
    expect(dl.downloads).toEqual([])
  })
})

describe('TireCsvButtons: import', () => {
  it('the Import button opens the file picker', () => {
    const { container } = render(<TireCsvButtons vin="V1" />)
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    const picker = vi.spyOn(input, 'click')
    fireEvent.click(screen.getByRole('button', { name: 'tireList.importCSV' }))
    expect(picker).toHaveBeenCalledTimes(1)
  })

  it('posts the chosen file with skip_duplicates on', () => {
    const { container } = render(<TireCsvButtons vin="V1" />)
    const file = new File(['Brand\n'], 'tires.csv')
    pickFile(container, file)
    expect(importMutate).toHaveBeenCalledTimes(1)
    const form = importMutate.mock.calls[0][0] as FormData
    expect(form.get('file')).toBe(file)
    expect(form.get('skip_duplicates')).toBe('true')
  })

  it('says how many tires landed and passes the mounted warning on', () => {
    importMutate.mockImplementation((_form: FormData, options: ImportOptions) =>
      options.onSuccess({
        success_count: 4,
        skipped_count: 1,
        error_count: 0,
        errors: [],
        warnings: ['Row 2: was mounted, imported into storage'],
      }),
    )
    const { container } = render(<TireCsvButtons vin="V1" />)
    pickFile(container, new File(['x'], 'tires.csv'))
    expect(toast.success).toHaveBeenCalledWith(
      'tireList.importWarnings (' +
        'tireList.importCompleted (tireList.importImported (4), tireList.importSkipped (1))' +
        ' | Row 2: was mounted, imported into storage)',
      { duration: 10_000 },
    )
  })

  it('a row error makes it the error toast', () => {
    importMutate.mockImplementation((_form: FormData, options: ImportOptions) =>
      options.onSuccess({ success_count: 1, skipped_count: 0, error_count: 1, errors: ['Row 3: Tread Depth is not a number'] }),
    )
    const { container } = render(<TireCsvButtons vin="V1" />)
    pickFile(container, new File(['x'], 'tires.csv'))
    expect(toast.error).toHaveBeenCalledWith(
      'tireList.importErrors (' +
        'tireList.importCompleted (tireList.importImported (1), tireList.importErrored (1))' +
        ' | Row 3: Tread Depth is not a number)',
      { duration: 10_000 },
    )
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('toasts the import action when the upload fails', () => {
    importMutate.mockImplementation((_form: FormData, options: ImportOptions) => options.onError(new Error('boom')))
    const { container } = render(<TireCsvButtons vin="V1" />)
    pickFile(container, new File(['x'], 'tires.csv'))
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('tireList.importAction')
  })
})
