import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
// TaxRecordList calls useQueryClient() (TaxRecordList.tsx:18), so it MUST render inside the QueryClient+Router
// providers test-utils supplies (setup.ts does NOT mock @tanstack/react-query; bare @testing-library/react
// render would throw "No QueryClient set"). test-utils re-exports screen/within/fireEvent — nothing else changes.
import { render, screen, within, fireEvent, waitFor } from '../../__tests__/test-utils'
import { formatCurrency } from '../../utils/formatUtils'
import { formatDateForDisplay } from '../../utils/dateUtils'
import type { TaxRecord } from '../../types/tax'

const useTaxRecordsMock = vi.fn()
const deleteMutate = vi.fn()
vi.mock('../../hooks/queries/useTaxRecords', () => ({
  useTaxRecords: () => useTaxRecordsMock(),
  useDeleteTaxRecord: () => ({ mutate: deleteMutate, isPending: false, variables: undefined }),
}))
vi.mock('../../hooks/useCurrencyPreference', () => ({ useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US', formatCurrency: vi.fn() }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
const apiGet = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))
// The list mounts TaxRecordForm itself; stub it so the internal Add/Edit routing is assertable
// (it echoes whether it is creating or editing which record) without rendering the real form.
vi.mock('../TaxRecordForm', () => ({
  default: ({ record }: { record?: { id: number } }) => <div data-testid="tax-form">{record ? `editing:${record.id}` : 'creating'}</div>,
}))

import TaxRecordList from '../TaxRecordList'
import { toast } from 'sonner'
import { answerConfirm } from '../../__tests__/confirmHelpers'

const recA = { id: 1, date: '2026-03-01', tax_type: 'registration', amount: '85.50', renewal_date: '2027-03-01', notes: 'annual' } as unknown as TaxRecord
const recB = { id: 2, date: '2026-04-01', tax_type: 'inspection', amount: '40.00', renewal_date: null, notes: '' } as unknown as TaxRecord
const money = (v: number | string) => formatCurrency(v, { currencyCode: 'USD', locale: 'en-US' })
// The caption-scoped helper (RED until the DataTable adds <caption>) — RESERVED for the DataTable-SPECIFIC
// column/caption assertions (RED→GREEN across the restyle).
const table = () => screen.getByRole('table', { name: 'taxList.tableCaption' })
// The UNNAMED single-table helper — the current raw <table> AND the post-restyle DataTable both resolve here
// (there is exactly ONE table either way). Used by the pre-existing-behaviour ACTION tests so they run to
// their assertion pre-restyle (GREEN + sabotage-proven) instead of failing on a caption that does not exist
// yet (R2-M1).
const anyTable = () => screen.getByRole('table')

// jsdom has no object URLs, so the export tests define them; put back whatever was there.
const urlProps = ['createObjectURL', 'revokeObjectURL'] as const
const savedUrl = urlProps.map((name) => Object.getOwnPropertyDescriptor(window.URL, name))

beforeEach(() => {
  // A reset, not a clear: a mockImplementation from one test mustn't answer the next.
  vi.resetAllMocks()
  useTaxRecordsMock.mockReturnValue({ data: { records: [recA, recB] }, isLoading: false, error: null })
})

afterEach(() => {
  vi.restoreAllMocks()
  urlProps.forEach((name, i) => {
    const saved = savedUrl[i]
    if (saved) Object.defineProperty(window.URL, name, saved)
    else delete (window.URL as unknown as Record<string, unknown>)[name]
  })
})

describe('TaxRecordList — DataTable cells scoped to the named table', () => {
  it('renders BOTH row amounts INSIDE the named DataTable, and the header total OUTSIDE it (fails if the DataTable/caption is dropped, a row amount vanishes, or the total leaks into the table)', () => {
    render(<TaxRecordList vin="V1" />)
    // Row cells (85.50, 40.00) live inside the table; the header total (125.50) does not.
    expect(within(table()).getByText(money('85.50'))).toBeInTheDocument()
    expect(within(table()).getByText(money('40.00'))).toBeInTheDocument()
    expect(within(table()).queryByText(money(125.5))).not.toBeInTheDocument()
    // The header total renders somewhere on the page (outside the table).
    expect(screen.getByText(money(125.5))).toBeInTheDocument()
  })

  it('renders the tax type inside the table row (fails if the type column is dropped)', () => {
    render(<TaxRecordList vin="V1" />)
    expect(within(table()).getByText('forms:taxTypes.registration')).toBeInTheDocument()
  })

  it('renders EVERY column render-transform inside the named table — date, both amounts, renewal date + its fallback, notes + its fallback, and both types (M2 — fails if any column render is dropped)', () => {
    render(<TaxRecordList vin="V1" />)
    const rowA = within(table()).getByText('forms:taxTypes.registration').closest('tr') as HTMLElement
    const rowB = within(table()).getByText('forms:taxTypes.inspection').closest('tr') as HTMLElement
    // Row A — every field populated. Real formatter output (no dateLocale arg — the column render passes none).
    expect(within(rowA).getByText(formatDateForDisplay('2026-03-01'))).toBeInTheDocument()  // datePaid
    expect(within(rowA).getByText(money('85.50'))).toBeInTheDocument()                       // amount
    expect(within(rowA).getByText(formatDateForDisplay('2027-03-01'))).toBeInTheDocument()   // renewalDate
    expect(within(rowA).getByText('annual')).toBeInTheDocument()                             // notes
    // Row B — null renewal_date + empty notes BOTH fall back to '-'.
    expect(within(rowB).getByText(formatDateForDisplay('2026-04-01'))).toBeInTheDocument()   // datePaid
    expect(within(rowB).getByText(money('40.00'))).toBeInTheDocument()                       // amount
    expect(within(rowB).getAllByText('-')).toHaveLength(2)                                   // renewal + notes fallbacks
  })

  it('exposes EXACTLY ONE table role — the DataTable — so no legacy raw <table> lingers (B6 — fails if the old raw table is left in place beside the DataTable)', () => {
    render(<TaxRecordList vin="V1" />)
    expect(screen.getAllByRole('table')).toHaveLength(1)
  })
})

describe('TaxRecordList — row actions + add', () => {
  it('clicking a row Edit opens the form editing THAT record (fails if edit is unwired or opens the wrong/blank record)', () => {
    render(<TaxRecordList vin="V1" />)
    const firstRow = within(anyTable()).getByText('forms:taxTypes.registration').closest('tr') as HTMLElement
    fireEvent.click(within(firstRow).getByRole('button', { name: 'common:edit' }))
    expect(screen.getByTestId('tax-form')).toHaveTextContent('editing:1')
  })

  it('clicking a row Delete (confirm accepted) calls the delete mutation with the record id (fails if delete is unwired or the confirm gate is dropped)', async () => {
    render(<TaxRecordList vin="V1" />)
    const firstRow = within(anyTable()).getByText('forms:taxTypes.registration').closest('tr') as HTMLElement
    fireEvent.click(within(firstRow).getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'taxList.confirmDelete')
    expect(deleteMutate).toHaveBeenCalledWith(1, expect.anything())
  })

  it('clicking a row Delete with confirm REJECTED does NOT call the delete mutation (B4: fails if the handler ignores a false confirm and deletes anyway)', async () => {
    render(<TaxRecordList vin="V1" />)
    const firstRow = within(anyTable()).getByText('forms:taxTypes.registration').closest('tr') as HTMLElement
    fireEvent.click(within(firstRow).getByRole('button', { name: 'common:delete' }))
    await answerConfirm('cancel', 'taxList.confirmDelete')
    expect(deleteMutate).not.toHaveBeenCalled()
  })

  it('the row Edit/Delete expose a real aria-label via IconButton (fails if IconButton regresses to a title-only <button>)', () => {
    render(<TaxRecordList vin="V1" />)
    const firstRow = within(anyTable()).getByText('forms:taxTypes.registration').closest('tr') as HTMLElement
    expect(within(firstRow).getByRole('button', { name: 'common:edit' })).toHaveAttribute('aria-label', 'common:edit')
    expect(within(firstRow).getByRole('button', { name: 'common:delete' })).toHaveAttribute('aria-label', 'common:delete')
  })

  it('the header Add opens the form in create mode (fails if Add is unwired)', () => {
    render(<TaxRecordList vin="V1" />)
    fireEvent.click(screen.getByRole('button', { name: 'taxList.addRecord' }))
    expect(screen.getByTestId('tax-form')).toHaveTextContent('creating')
  })
})

describe('TaxRecordList — empty state', () => {
  it('with zero records, the empty-state CTA opens the form in create mode (fails if the CTA is unwired or the title text changes)', () => {
    useTaxRecordsMock.mockReturnValue({ data: { records: [] }, isLoading: false, error: null })
    render(<TaxRecordList vin="V1" />)
    expect(screen.getByText('taxList.noRecords')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'taxList.addFirstRecord' }))
    expect(screen.getByTestId('tax-form')).toHaveTextContent('creating')
  })
})

describe('TaxRecordList: CSV export', () => {
  const downloads: string[] = []

  beforeEach(() => {
    downloads.length = 0
    Object.defineProperty(window.URL, 'createObjectURL', { value: vi.fn(() => 'blob:x'), writable: true, configurable: true })
    Object.defineProperty(window.URL, 'revokeObjectURL', { value: vi.fn(), writable: true, configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download)
    })
  })

  it('fetches the tax CSV as a blob and saves it under the server\'s filename', async () => {
    apiGet.mockResolvedValue({
      data: new Blob(['Date\n']),
      headers: { 'content-disposition': 'attachment; filename="2018_Honda_Accord_tax_records_20261130.csv"' },
    })
    render(<TaxRecordList vin="V1" />)
    // main: no export button at all
    fireEvent.click(screen.getByRole('button', { name: 'taxList.exportCSV' }))
    await waitFor(() => expect(downloads).toEqual(['2018_Honda_Accord_tax_records_20261130.csv']))
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/tax/csv', { responseType: 'blob' })
  })

  it('toasts the export action when the download fails', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    render(<TaxRecordList vin="V1" />)
    fireEvent.click(screen.getByRole('button', { name: 'taxList.exportCSV' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('taxList.exportAction')
    expect(downloads).toEqual([])
  })

  it('hides export with nothing to export', () => {
    useTaxRecordsMock.mockReturnValue({ data: { records: [] }, isLoading: false, error: null })
    render(<TaxRecordList vin="V1" />)
    expect(screen.getByText('taxList.noRecords')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'taxList.exportCSV' })).toBeNull()
  })
})
