import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react'
import type { HoursRecord } from '../../types/hours'

const useHoursRecordsMock = vi.fn()
const deleteMutate = vi.fn()
const importMutate = vi.fn()
const apiGet = vi.hoisted(() => vi.fn())

vi.mock('../../hooks/queries/useHoursRecords', () => ({
  useHoursRecords: () => useHoursRecordsMock(),
  useDeleteHoursRecord: () => ({ mutate: deleteMutate, isPending: false, variables: undefined }),
  useImportHoursCSV: () => ({ mutate: importMutate, isPending: false }),
}))
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// A t that shows the import keys' values, so the toast's counts and lists are
// visible. Hoisted so t keeps one identity across renders, like the global mock.
const i18n = vi.hoisted(() => ({
  t: (key: string, params?: Record<string, unknown>): string =>
    params && key.includes('import') ? `${key} (${Object.values(params).join(' | ')})` : key,
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: i18n.t, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }),
  Trans: ({ children }: { children: React.ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))
import { toast } from 'sonner'

import HoursRecordList from '../HoursRecordList'
import { answerConfirm, withConfirm } from '../../__tests__/confirmHelpers'

const record = {
  id: 1, vin: 'V1', date: '2026-03-01', engine_hours: '812.4', notes: 'oil change',
  source: 'manual', fuel_record_id: null, service_visit_id: null, synced: false,
  created_at: '2026-03-01T00:00:00',
} as unknown as HoursRecord
const fuelSourced = {
  id: 2, vin: 'V1', date: '2026-03-02', engine_hours: '820.0', notes: null,
  source: 'fuel', fuel_record_id: 9, service_visit_id: null, synced: true,
  created_at: '2026-03-02T00:00:00',
} as unknown as HoursRecord
const onAddClick = vi.fn()
const onEditClick = vi.fn()
const PROPS = { vin: 'V1', onAddClick, onEditClick }
const table = () => screen.getByRole('table', { name: 'hoursList.tableCaption' })

// jsdom has no object URLs, so the export tests define them; put back whatever was there.
const urlProps = ['createObjectURL', 'revokeObjectURL'] as const
const savedUrl = urlProps.map((name) => Object.getOwnPropertyDescriptor(window.URL, name))

beforeEach(() => {
  // A reset, not a clear: a mockImplementation from one test mustn't answer the next.
  vi.resetAllMocks()
  // latest (820.0) is deliberately DISTINCT from the single row (812.4) so the
  // hero test proves the hero binds to latest_engine_hours, not to a row value.
  useHoursRecordsMock.mockReturnValue({ data: { records: [record], latest_engine_hours: '820.0' }, isLoading: false, error: null })
})

afterEach(() => {
  vi.restoreAllMocks()
  urlProps.forEach((name, i) => {
    const saved = savedUrl[i]
    if (saved) Object.defineProperty(window.URL, name, saved)
    else delete (window.URL as unknown as Record<string, unknown>)[name]
  })
})

describe('HoursRecordList — DataTable rows scoped to the named table', () => {
  it('renders the engine-hours cell INSIDE the named table, formatted as "{n} hr" (fails if the DataTable/caption is dropped or the column vanishes; scoping stops the hero tile from satisfying it)', () => {
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    expect(within(table()).getByText('812.4 hr')).toBeInTheDocument()
  })

  it('renders the EXACT latest-hours value inside the hero card, and the hero lives OUTSIDE the table (fails if the hero value is dropped, wrong, unformatted, or leaks into the table)', () => {
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    // The hero label <p> and its <Mono size="2xl"> value are siblings in one <div>;
    // scope to that container and assert the exact formatted LATEST (820.0 ≠ the
    // row's 812.4), proving the hero shows the latest value, not merely a label.
    const hero = screen.getByText('hoursList.latestReading').parentElement as HTMLElement
    expect(within(hero).getByText('820.0 hr')).toBeInTheDocument()
    // and the hero label never appears inside the table.
    expect(within(table()).queryByText('hoursList.latestReading')).not.toBeInTheDocument()
  })
})

describe('HoursRecordList — source column', () => {
  it('renders the translated source label per row (manual vs fuel), inside the table (fails if the source column is dropped or shows the raw untranslated string)', () => {
    useHoursRecordsMock.mockReturnValue({ data: { records: [record, fuelSourced], latest_engine_hours: '820.0' }, isLoading: false, error: null })
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    const manualRow = within(table()).getByText('oil change').closest('tr') as HTMLElement
    const fuelRow = within(table()).getByText('820.0 hr').closest('tr') as HTMLElement
    // main: hoursList.sourceManual and hoursList.sourceFuel
    expect(within(manualRow).getByText('common:readingSource.manual')).toBeInTheDocument()
    expect(within(fuelRow).getByText('common:readingSource.fuel')).toBeInTheDocument()
  })
})

describe('HoursRecordList — row actions + empty state', () => {
  it('clicking row Edit calls onEditClick with THE WHOLE record (fails if edit is unwired or passes a truncated object)', () => {
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(within(table()).getByRole('button', { name: 'common:edit' }))
    expect(onEditClick).toHaveBeenCalledWith(record)
  })

  it('clicking row Delete (confirm accepted) calls the delete mutation with the record id (fails if delete is unwired or the confirm gate is dropped)', async () => {
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(within(table()).getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'hoursList.confirmDelete')
    expect(deleteMutate).toHaveBeenCalledWith(1, expect.anything())
  })

  it('with zero records, the empty-state CTA fires onAddClick (fails if the CTA is unwired or the title text changes)', () => {
    useHoursRecordsMock.mockReturnValue({ data: { records: [], latest_engine_hours: null }, isLoading: false, error: null })
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    expect(screen.getByText('hoursList.noRecords')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'hoursList.addFirstReading' }))
    expect(onAddClick).toHaveBeenCalled()
  })
})

describe('HoursRecordList: rows a tire published (#217)', () => {
  it('calls a tire row a tire, not manual', () => {
    // A tire event owns its row by column and writes no note.
    const tireRow = {
      ...record,
      id: 3,
      source: 'tire_mount',
      notes: null,
      synced: true,
    } as unknown as HoursRecord
    useHoursRecordsMock.mockReturnValue({
      data: { records: [tireRow], latest_engine_hours: '812.4' },
      isLoading: false,
      error: null,
    })
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    const row = within(table()).getByText('812.4 hr').closest('tr') as HTMLElement
    // main: hoursList.sourceTire
    expect(within(row).getByText('common:readingSource.tire')).toBeInTheDocument()
    expect(within(row).queryByText('common:readingSource.manual')).toBeNull()
  })
})

describe('HoursRecordList: CSV export', () => {
  const downloads: string[] = []

  beforeEach(() => {
    downloads.length = 0
    Object.defineProperty(window.URL, 'createObjectURL', { value: vi.fn(() => 'blob:x'), writable: true, configurable: true })
    Object.defineProperty(window.URL, 'revokeObjectURL', { value: vi.fn(), writable: true, configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download)
    })
  })

  it('fetches the hours CSV as a blob and saves it under the server\'s filename', async () => {
    apiGet.mockResolvedValue({
      data: new Blob(['Date,Engine Hours\n']),
      headers: { 'content-disposition': 'attachment; filename="atv_hours_records_20261130.csv"' },
    })
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    // main: no export button at all
    fireEvent.click(screen.getByRole('button', { name: 'hoursList.exportCSV' }))
    await waitFor(() => expect(downloads).toEqual(['atv_hours_records_20261130.csv']))
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/hours/csv', { responseType: 'blob' })
  })

  it('toasts the export action when the download fails', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'hoursList.exportCSV' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('hoursList.exportAction')
    expect(downloads).toEqual([])
  })

  it('hides export with nothing to export, but still offers import', () => {
    useHoursRecordsMock.mockReturnValue({ data: { records: [], latest_engine_hours: null }, isLoading: false, error: null })
    render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    expect(screen.queryByRole('button', { name: 'hoursList.exportCSV' })).toBeNull()
    expect(screen.getByRole('button', { name: 'hoursList.importCSV' })).toBeInTheDocument()
  })
})

describe('HoursRecordList: CSV import', () => {
  type ImportResult = { success_count: number; skipped_count: number; error_count: number; errors: string[]; warnings?: string[] }
  type ImportOptions = { onSuccess: (r: ImportResult) => void; onError: (e: unknown) => void; onSettled: () => void }

  const pickFile = (container: HTMLElement, file: File): void => {
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    fireEvent.change(input, { target: { files: [file] } })
  }

  it('the Import button opens the file picker', () => {
    const { container } = render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    const picker = vi.spyOn(input, 'click')
    fireEvent.click(screen.getByRole('button', { name: 'hoursList.importCSV' }))
    expect(picker).toHaveBeenCalledTimes(1)
  })

  it('posts the chosen file with skip_duplicates on', () => {
    const { container } = render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    const file = new File(['Date,Engine Hours\n'], 'hours.csv')
    pickFile(container, file)
    // main: no file input, so nothing posts
    expect(importMutate).toHaveBeenCalledTimes(1)
    const form = importMutate.mock.calls[0][0] as FormData
    expect(form.get('file')).toBe(file)
    expect(form.get('skip_duplicates')).toBe('true')
  })

  it('a clean import says how many landed, at the default duration', () => {
    importMutate.mockImplementation((_form: FormData, options: ImportOptions) =>
      options.onSuccess({ success_count: 2, skipped_count: 0, error_count: 0, errors: [], warnings: [] }),
    )
    const { container } = render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    pickFile(container, new File(['x'], 'hours.csv'))
    expect(toast.success).toHaveBeenCalledWith('hoursList.importCompleted (hoursList.importImported (2))', { duration: undefined })
  })

  it('counts imported and skipped apart, then five errors and five warnings at most', () => {
    importMutate.mockImplementation((_form: FormData, options: ImportOptions) =>
      options.onSuccess({
        success_count: 3,
        skipped_count: 1,
        error_count: 1,
        errors: ['Row 9: Engine Hours is required'],
        warnings: ['w1', 'w2', 'w3', 'w4', 'w5', 'w6', 'w7'],
      }),
    )
    const { container } = render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    pickFile(container, new File(['x'], 'hours.csv'))
    expect(toast.error).toHaveBeenCalledWith(
      'hoursList.importWarnings (' +
        'hoursList.importErrors (' +
        'hoursList.importCompleted (hoursList.importImported (3), hoursList.importSkipped (1), hoursList.importErrored (1))' +
        ' | Row 9: Engine Hours is required)' +
        ' | w1, w2, w3, w4, w5, vehicles:detail.misc.importMoreCount (2))',
      { duration: 10_000 },
    )
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('toasts the import action when the upload fails', () => {
    importMutate.mockImplementation((_form: FormData, options: ImportOptions) => options.onError(new Error('boom')))
    const { container } = render(<HoursRecordList {...PROPS} />, { wrapper: withConfirm })
    pickFile(container, new File(['x'], 'hours.csv'))
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('hoursList.importAction')
  })
})
