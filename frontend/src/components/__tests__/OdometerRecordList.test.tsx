import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react'
import { makeUnitFormat } from '../../utils/unitFormat'
import { METRIC_UNITS } from '../../__tests__/factories'
import type { OdometerRecord } from '../../types/odometer'

const useOdometerRecordsMock = vi.fn()
const deleteMutate = vi.fn()
const importMutate = vi.fn()
const apiGet = vi.hoisted(() => vi.fn())

vi.mock('../../hooks/queries/useOdometerRecords', () => ({
  useOdometerRecords: () => useOdometerRecordsMock(),
  useDeleteOdometerRecord: () => ({ mutate: deleteMutate, isPending: false, variables: undefined }),
  useImportOdometerCSV: () => ({ mutate: importMutate, isPending: false }),
}))
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))
vi.mock('../../hooks/useUnitPreference', () => ({
  useUnitPreference: () => ({
    system: 'metric',
    showBoth: false,
    gallonStandard: 'us',
    // The RESOLVED set, not just the collapsed system: this component reads
    // its distance through `useUnitFormat()`, which closes over `units`.
    units: METRIC_UNITS,
  }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// A t that shows the import keys' values, so the toast's counts and lists are
// visible. Hoisted so t keeps one identity across renders, like the global mock.
const i18n = vi.hoisted(() => ({
  t: (key: string, params?: Record<string, unknown>): string => {
    // The clause separator reads as the English it ships as.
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

import OdometerRecordList from '../OdometerRecordList'
import { answerConfirm, withConfirm } from '../../__tests__/confirmHelpers'
import { installDownloadStubs } from '../../__tests__/downloadStubs'

const record = {
  id: 1, vin: 'V1', date: '2026-03-01', odometer_km: '80467', notes: 'road trip', source: 'manual', synced: false,
} as unknown as OdometerRecord
const livelink = {
  id: 2, vin: 'V1', date: '2026-03-02', odometer_km: '80500', notes: null, source: 'livelink', synced: false,
} as unknown as OdometerRecord
const fuel = {
  id: 3, vin: 'V1', date: '2026-03-03', odometer_km: '80600', notes: null, source: 'fuel', synced: true,
} as unknown as OdometerRecord
const onAddClick = vi.fn()
const onEditClick = vi.fn()
const PROPS = { vin: 'V1', onAddClick, onEditClick }
const table = () => screen.getByRole('table', { name: 'odometerList.tableCaption' })

/**
 * The rendering oracle, through the SAME resolved adapter the component uses.
 *
 * Task 6 deleted `UnitFormatter.formatDistance`; these cases were never about
 * the binary system, only about which DOM node the value lands in, so the
 * oracle moves to `makeUnitFormat(METRIC_UNITS).distance` and the strings are
 * unchanged (`80,467 km`, `80,500 km`).
 */
const km = (canonical: number): string => makeUnitFormat(METRIC_UNITS).distance.format(canonical)

beforeEach(() => {
  // A reset, not a clear: a mockImplementation from one test mustn't answer the next.
  vi.resetAllMocks()
  // latest (80500) is deliberately DISTINCT from the single row (80467) so the hero
  // test proves the hero binds to latest_odometer_km, not to a row value.
  useOdometerRecordsMock.mockReturnValue({ data: { records: [record], latest_odometer_km: '80500' }, isLoading: false, error: null })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('OdometerRecordList — DataTable rows scoped to the named table', () => {
  it('renders the mileage cell INSIDE the named table and the unit-aware header (fails if the DataTable/caption is dropped or the mileage column vanishes; scoping stops the hero tile from satisfying it)', () => {
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    // the row value renders as "80,467 km"; the hero shows
    // the DISTINCT latest (80500) and lives OUTSIDE the table, so within(table()) proves
    // the row CELL renders (scoping stops the hero tile from satisfying it).
    expect(within(table()).getByText(km(80467))).toBeInTheDocument()
    // The header uses the unit-aware KEY (not a hardcoded "Mileage (km)" literal).
    expect(within(table()).getByRole('columnheader', { name: 'odometerRecordList.mileageColumn' })).toBeInTheDocument()
  })

  it('renders the EXACT latest-mileage value inside the hero card, and the hero lives OUTSIDE the table (fails if the hero value is dropped, wrong, unformatted, or leaks into the table)', () => {
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    // The hero label <p> and its <Mono size="2xl"> value are siblings in one <div>;
    // scope to that container and assert the exact formatted LATEST (80500 ≠ the row's
    // 80467), proving the hero shows the latest value, not merely that a label exists.
    const hero = screen.getByText('odometerList.latestMileage').parentElement as HTMLElement
    expect(within(hero).getByText(km(80500))).toBeInTheDocument()
    // and the hero label never appears inside the table.
    expect(within(table()).queryByText('odometerList.latestMileage')).not.toBeInTheDocument()
  })
})

describe('OdometerRecordList: the source column', () => {
  it('says where each row came from, in its own column', () => {
    useOdometerRecordsMock.mockReturnValue({
      data: { records: [record, livelink, fuel], latest_odometer_km: '80600' },
      isLoading: false,
      error: null,
    })
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    // main: no source column, and the LiveLink badge never showed (the API sent no source)
    expect(within(table()).getByRole('columnheader', { name: 'odometerList.source' })).toBeInTheDocument()
    const ordinaryRow = within(table()).getByText('road trip').closest('tr') as HTMLElement
    const livelinkRow = within(table()).getByText(km(80500)).closest('tr') as HTMLElement
    const fuelRow = within(table()).getByText(km(80600)).closest('tr') as HTMLElement
    expect(within(ordinaryRow).getByText('common:readingSource.manual')).toBeInTheDocument()
    expect(within(livelinkRow).getByText('common:readingSource.livelink')).toBeInTheDocument()
    expect(within(fuelRow).getByText('common:readingSource.fuel')).toBeInTheDocument()
  })
})

describe('OdometerRecordList — row actions + empty state', () => {
  it('clicking row Edit calls onEditClick with THE WHOLE record (fails if edit is unwired or passes a truncated object)', () => {
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(within(table()).getByRole('button', { name: 'common:edit' }))
    expect(onEditClick).toHaveBeenCalledWith(record)
  })

  it('clicking row Delete (confirm accepted) calls the delete mutation with the record id (fails if delete is unwired or the confirm gate is dropped)', async () => {
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(within(table()).getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'odometerList.confirmDelete')
    expect(deleteMutate).toHaveBeenCalledWith(1, expect.anything())
  })

  it('with zero records, the empty-state CTA fires onAddClick (fails if the CTA is unwired or the title text changes)', () => {
    useOdometerRecordsMock.mockReturnValue({ data: { records: [], latest_odometer_km: null }, isLoading: false, error: null })
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    expect(screen.getByText('odometerList.noRecords')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'odometerList.addFirstReading' }))
    expect(onAddClick).toHaveBeenCalled()
  })
})

describe('OdometerRecordList: CSV export', () => {
  const dl = installDownloadStubs()

  it('fetches the odometer CSV as a blob and saves it under the server\'s filename', async () => {
    apiGet.mockResolvedValue({
      data: new Blob(['Date,Odometer (km)\n']),
      headers: { 'content-disposition': 'attachment; filename="2018_Honda_Accord_odometer_records_20261130.csv"' },
    })
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'odometerList.exportCSV' }))
    await waitFor(() => expect(dl.downloads).toEqual(['2018_Honda_Accord_odometer_records_20261130.csv']))
    // No `units` param: the backend exports in the caller's own unit set.
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/odometer/csv', { responseType: 'blob' })
  })

  it('toasts the export action when the download fails', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'odometerList.exportCSV' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('odometerList.exportAction')
    expect(dl.downloads).toEqual([])
  })
})

describe('OdometerRecordList: the CSV import toast', () => {
  it('a clean import toast keeps the default duration (control: passes on c304a690)', () => {
    importMutate.mockImplementation((_form: FormData, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ success_count: 1, skipped_count: 0, error_count: 0, errors: [], warnings: [] }),
    )
    const { container } = render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    fireEvent.change(input, { target: { files: [new File(['Date\n'], 'odometer.csv')] } })
    expect(toast.success).toHaveBeenCalledTimes(1)
    expect(vi.mocked(toast.success).mock.calls[0][1]?.duration).toBeUndefined()
  })

  it('appends the warnings to the summary (J2)', () => {
    importMutate.mockImplementation((_form: FormData, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({
        success_count: 1,
        skipped_count: 0,
        error_count: 0,
        errors: [],
        warnings: ['Row 2: kept as text'],
      }),
    )
    const { container } = render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    fireEvent.change(input, { target: { files: [new File(['Date\n'], 'odometer.csv')] } })
    // main: 'odometerRecordList.importCompleted', the warning dropped
    // c304a690: no options, so sonner's 4s for a list
    expect(toast.success).toHaveBeenCalledWith(
      'odometerRecordList.importWarnings (odometerRecordList.importCompleted (odometerRecordList.importImported (1)) | Row 2: kept as text)',
      { duration: 10_000 },
    )
  })

  it('caps each list at five plus a more-count, errors before warnings', () => {
    importMutate.mockImplementation((_form: FormData, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({
        success_count: 7,
        skipped_count: 0,
        error_count: 1,
        errors: ['Row 9: bad date'],
        warnings: ['w1', 'w2', 'w3', 'w4', 'w5', 'w6', 'w7'],
      }),
    )
    const { container } = render(<OdometerRecordList {...PROPS} />, { wrapper: withConfirm })
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!
    fireEvent.change(input, { target: { files: [new File(['Date\n'], 'odometer.csv')] } })
    // Before: warnings first, and all seven of them.
    expect(toast.error).toHaveBeenCalledWith(
      'odometerRecordList.importWarnings (' +
        'odometerRecordList.importErrors (' +
        'odometerRecordList.importCompleted (odometerRecordList.importImported (7), odometerRecordList.importErrored (1))' +
        ' | Row 9: bad date)' +
        ' | w1, w2, w3, w4, w5, vehicles:detail.misc.importMoreCount (2))',
      { duration: 10_000 },
    )
  })
})
