import { describe, it, expect, vi, beforeEach, type Mock } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import ServiceVisitForm from '../ServiceVisitForm'
import type { ServiceVisit } from '../../types/serviceVisit'

// A line you add starts as Maintenance, so a new visit splits its cost right
// without anyone picking a category. A line loaded from a saved visit keeps
// what it had, blank included, or an untouched edit would fill it in.

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn()
const mockedApiPut = vi.fn()

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: (...args: unknown[]) => mockedApiPut(...args),
  },
}))

vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({
    system: 'metric',
    showBoth: false,
    units: METRIC_UNITS,
    gallonStandard: 'us',
  })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})
vi.mock('../../hooks/useReminders', () => ({
  useMaintenanceTypes: () => ({ data: [] }),
  invalidateMaintenanceQueries: () => {},
}))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({
    currencyCode: 'USD',
    locale: 'en-US',
    formatCurrency: () => '$0.00',
  }),
}))
vi.mock('../../hooks/queries/useSupplies', () => ({
  useSupplies: () => ({
    data: { supplies: [], total: 0 },
    isSuccess: true,
    isLoading: false,
    isError: false,
  }),
  // the create hook's onSuccess calls it; missing, mutateAsync rejects
  invalidateSupplyLedgers: vi.fn(),
}))
// The line items' recall and warranty pickers; nothing to offer here.
vi.mock('../../hooks/queries/useRecallRecords', () => ({ useRecallRecords: () => ({ data: { recalls: [] } }) }))
vi.mock('../../hooks/queries/useWarrantyRecords', () => ({ useWarrantyRecords: () => ({ data: [] }) }))
vi.mock('../VendorSearch', () => ({
  default: () => <div data-testid="vendor-search" />,
}))
vi.mock('../RecordAttachmentUpload', () => ({
  default: () => <div data-testid="attachment-upload" />,
}))
vi.mock('../RecordAttachmentList', () => ({
  default: () => <div data-testid="attachment-list" />,
}))
vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}))

const VIN = 'TEST12345678901234'

// A saved visit whose one line has no category, like one an old import left.
const blankLineVisit = {
  id: 900,
  vin: VIN,
  date: '2026-07-01',
  created_at: '2026-07-01T00:00:00',
  calculated_total_cost: '0.00',
  has_failed_inspections: false,
  line_item_count: 1,
  subtotal: '0.00',
  vendor_id: null,
  odometer_km: null,
  engine_hours: null,
  notes: null,
  insurance_claim_number: null,
  invoice_number: null,
  po_number: null,
  work_order_number: null,
  tax_amount: null,
  shop_supplies: null,
  misc_fees: null,
  service_category: 'Upgrades',
  total_cost: '0.00',
  updated_at: null,
  vendor: null,
  line_items: [
    {
      id: 501,
      visit_id: 900,
      description: 'Oil change',
      category: null,
      cost: '45.00',
      created_at: '2026-07-01T00:00:00',
      is_failed_inspection: false,
      is_inspection: false,
      needs_followup: false,
      notes: null,
      triggered_by_inspection_id: null,
      supply_usages: [],
    },
  ],
} as unknown as ServiceVisit

const found = <T extends Element>(el: T | null | undefined): T => {
  if (!el) throw new Error('control not found')
  return el
}

// The category label isn't tied to its select, so the select is found under its label.
const category = (index: number): HTMLSelectElement =>
  found(screen.getAllByText('lineItemEditor.misc.categoryLabel')[index].parentElement?.querySelector('select'))

// The description label is tied to its box. A regex, since the label ends in a required star.
const description = (index: number): HTMLInputElement =>
  screen.getAllByLabelText(/lineItemEditor\.misc\.descriptionLabel/)[index] as HTMLInputElement

const addLine = (): void => {
  fireEvent.click(screen.getByRole('button', { name: 'service.addItem' }))
}

async function renderForm(visit?: ServiceVisit): Promise<void> {
  // Dual tracking, so the hours box mounts once the vehicle fetch has landed.
  mockedApiGet.mockResolvedValue({ data: { usage_unit: 'distance', secondary_usage_enabled: true } })
  render(<ServiceVisitForm vin={VIN} visit={visit} onClose={vi.fn()} onSuccess={vi.fn()} />)
  await waitFor(() => expect(document.getElementById('service-engine-hours')).toBeInTheDocument())
}

/** Saves the form and hands back the line items it sent. */
async function sentLines(call: Mock): Promise<Record<string, unknown>[]> {
  fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
  await waitFor(() => expect(call).toHaveBeenCalled())
  return (call.mock.calls.at(-1)?.[1] as { line_items: Record<string, unknown>[] }).line_items
}

describe('ServiceVisitForm: a new line starts as Maintenance', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiPost.mockResolvedValue({ data: {} })
    mockedApiPut.mockResolvedValue({ data: {} })
  })

  it("a new visit's first line starts as Maintenance", async () => {
    await renderForm()
    expect(category(0).value).toBe('Maintenance')
  })

  it('a line added with the button starts as Maintenance', async () => {
    await renderForm()
    addLine()
    expect(category(1).value).toBe('Maintenance')
  })

  it('a new visit saved without touching a category sends Maintenance on every line', async () => {
    await renderForm()
    fireEvent.change(description(0), { target: { value: 'Oil change' } })
    addLine()
    fireEvent.change(description(1), { target: { value: 'Frame sliders' } })

    const lines = await sentLines(mockedApiPost)
    expect(lines.map((line) => [line.description, line.category])).toEqual([
      ['Oil change', 'Maintenance'],
      ['Frame sliders', 'Maintenance'],
    ])
  })

  // The empty option is still there, so a line can still go out with no category.
  it('a new line set back to no category goes out with none', async () => {
    await renderForm()
    fireEvent.change(description(0), { target: { value: 'Oil change' } })
    fireEvent.change(category(0), { target: { value: '' } })

    const [line] = await sentLines(mockedApiPost)
    expect(line.category ?? null).toBeNull()
  })

  // Passes before the default changed too: it pins the edit-consolidation trap.
  it('an edit sends a stored blank line back blank', async () => {
    await renderForm(blankLineVisit)
    expect(category(0).value).toBe('')

    const [line] = await sentLines(mockedApiPut)
    expect(line).toHaveProperty('id', 501)
    expect(line).toHaveProperty('category', null)
  })

  it('a line added on an edit starts as Maintenance, and the stored blank one stays blank', async () => {
    await renderForm(blankLineVisit)
    addLine()
    expect(category(1).value).toBe('Maintenance')
    fireEvent.change(description(1), { target: { value: 'Wiper blades' } })

    const lines = await sentLines(mockedApiPut)
    expect(lines.map((line) => [line.id ?? null, line.category])).toEqual([
      [501, null],
      [null, 'Maintenance'],
    ])
  })

  const failedInspection = (): void => {
    fireEvent.change(description(0), { target: { value: 'Brake inspection' } })
    fireEvent.click(found(document.getElementById('inspection-0')))
    fireEvent.click(screen.getByRole('button', { name: 'inspectionResult.resultFailed' }))
  }

  it("a repair takes its inspection's category, Maintenance when nobody changed it", async () => {
    await renderForm()
    failedInspection()
    fireEvent.click(screen.getByRole('button', { name: 'service.addRepairForInspection' }))
    expect(category(1).value).toBe('Maintenance')
  })

  // The repair copies its inspection, so a blank one stays blank: that path already picks a category.
  it('a repair off an inspection with no category gets none either', async () => {
    await renderForm()
    failedInspection()
    fireEvent.change(category(0), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'service.addRepairForInspection' }))
    expect(category(1).value).toBe('')
  })
})
