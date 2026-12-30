import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, screen, waitFor, fireEvent, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { toast } from 'sonner'
import { render } from '../../__tests__/test-utils'
import ServiceVisitForm from '../ServiceVisitForm'
import { setActiveDateFormat, setActiveDecimalSeparator } from '../../constants/i18n'

// "Read invoice" fills the new visit from the server's draft, and the file is
// attached to the visit once it's created. Nothing is saved by the read.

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

// The draft's odometer is canonical km; a miles user must see and save it in miles.
const unitPrefMock = vi.hoisted(() => ({ imperial: false }))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS, IMPERIAL_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () =>
    unitPrefMock.imperial
      ? { system: 'imperial', showBoth: false, units: IMPERIAL_UNITS, gallonStandard: 'us' }
      : { system: 'metric', showBoth: false, units: METRIC_UNITS, gallonStandard: 'us' }
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})
vi.mock('../../hooks/useReminders', () => ({
  useMaintenanceTypes: () => ({ data: [] }),
  invalidateMaintenanceQueries: () => {},
}))
// Mutable so the yen read can switch the currency.
const currency = vi.hoisted(() => ({ code: 'USD' }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: currency.code, locale: 'en-US', formatCurrency: () => '$0.00' }),
}))
vi.mock('../../hooks/queries/useSupplies', () => ({
  useSupplies: () => ({ data: { supplies: [], total: 0 }, isSuccess: true, isLoading: false, isError: false }),
  // the create hook's onSuccess calls it (#301); missing, mutateAsync rejects
  invalidateSupplyLedgers: vi.fn(),
}))
// On for the reads; the attach-on-create cases turn it off.
const aiMock = vi.hoisted(() => ({ enabled: true }))
vi.mock('../../hooks/queries/useAiDocumentReading', () => ({
  useAiDocumentReading: () => ({ enabled: aiMock.enabled, isLoading: false }),
}))
vi.mock('../VendorSearch', () => ({
  default: ({ value }: { value?: number }) => <div data-testid="vendor-search" data-value={value ?? ''} />,
}))
// The line items' recall and warranty pickers; nothing to offer here.
vi.mock('../../hooks/queries/useRecallRecords', () => ({ useRecallRecords: () => ({ data: { recalls: [] } }) }))
vi.mock('../../hooks/queries/useWarrantyRecords', () => ({ useWarrantyRecords: () => ({ data: [] }) }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }))
// The upload-failure toast spelled out, so a test sees the file and the action it names.
const i18nMock = vi.hoisted(() => ({
  t: (key: string, opts?: { name?: string; message?: string }): string =>
    key === 'service.visitAttachFailed' && opts ? `${key} ${opts.name}: ${opts.message}` : key,
  i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => i18nMock,
  Trans: ({ children }: { children: React.ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

const VIN = 'TEST12345678901234'

const READ = {
  source: 'text',
  model: 'qwen2.5:7b',
  warnings: [],
  attachable: true,
  draft: {
    date: '2025-11-19',
    odometer_km: '112625',
    vendor_name: 'Unlimited Auto ANGRi',
    vendor_id: 1,
    invoice_number: 'INV18499',
    currency: 'ZAR',
    tax_amount: '15.00',
    total: '115.00',
    notes: null,
    line_items: [
      { description: 'Water Pump', cost: '60.00', kind: 'part', notes: 'Part' },
      { description: 'Fit pump', cost: '40.00', kind: 'labour', notes: 'Labour' },
    ],
  },
}

const input = (id: string) => document.getElementById(id) as HTMLInputElement

// The category label isn't tied to its select, so the select is found under its label.
const category = (index: number): HTMLSelectElement =>
  screen.getAllByText('lineItemEditor.misc.categoryLabel')[index].parentElement?.querySelector('select') as HTMLSelectElement

// Every read answers `read()`; the create answers id 42.
const routePosts = (read: () => Promise<unknown>): void => {
  mockedApiPost.mockImplementation((url: string) => {
    if (url.endsWith('/read-invoice')) return read()
    if (url === `/vehicles/${VIN}/service-visits`) return Promise.resolve({ data: { id: 42 } })
    return Promise.resolve({ data: {} })
  })
}

describe('ServiceVisitForm: read invoice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    unitPrefMock.imperial = false
    aiMock.enabled = true
    setActiveDateFormat('mdy')
    mockedApiGet.mockResolvedValue({ data: { usage_unit: 'distance', secondary_usage_enabled: false } })
    mockedApiPut.mockResolvedValue({ data: {} })
    routePosts(() => Promise.resolve({ data: READ }))
  })

  it('fills the visit, then creates it and attaches the invoice', async () => {
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })

    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(toast.warning).not.toHaveBeenCalled()
    expect(input('service-date').value).toBe('2025-11-19')
    expect(input('service-odometer').value).toBe('112625')
    expect(input('tax-amount').value).toBe('15.00')
    expect(screen.getByTestId('vendor-search').dataset.value).toBe('1')
    expect(screen.getByDisplayValue('Water Pump')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Fit pump')).toBeInTheDocument()
    expect(input('invoice-number').value).toBe('INV18499')
    // Only the read: nothing created yet.
    expect(mockedApiPost).toHaveBeenCalledTimes(1)

    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)

    await waitFor(() =>
      expect(mockedApiPost).toHaveBeenCalledWith('/service-visits/42/attachments', expect.any(FormData), expect.anything())
    )
    const created = mockedApiPost.mock.calls.find(([url]) => url === `/vehicles/${VIN}/service-visits`)?.[1]
    expect(created).toMatchObject({
      date: '2025-11-19',
      vendor_id: 1,
      odometer_km: 112625,
      tax_amount: 15,
      invoice_number: 'INV18499',
    })
    // The blank starting line was replaced, not kept.
    expect(created.line_items.map((l: { description: string; cost?: number }) => [l.description, l.cost])).toEqual([
      ['Water Pump', 60],
      ['Fit pump', 40],
    ])
  })

  it('does not attach the invoice when unticked', async () => {
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())

    fireEvent.click(document.getElementById('attach-file-0') as HTMLInputElement)
    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)

    await waitFor(() =>
      expect(mockedApiPost).toHaveBeenCalledWith(`/vehicles/${VIN}/service-visits`, expect.anything())
    )
    expect(mockedApiPost.mock.calls.some(([url]) => String(url).includes('/attachments'))).toBe(false)
  })

  it('shows a miles user the odometer in miles and saves it back as km', async () => {
    unitPrefMock.imperial = true
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())

    // 112 625 km = 69 981.9 mi
    expect(Math.round(Number(input('service-odometer').value))).toBe(69982)

    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
    await waitFor(() =>
      expect(mockedApiPost).toHaveBeenCalledWith(`/vehicles/${VIN}/service-visits`, expect.anything())
    )
    const created = mockedApiPost.mock.calls.find(([url]) => url === `/vehicles/${VIN}/service-visits`)?.[1]
    // The invoice's own km, not the rounded miles converted back (C-M1).
    expect(created.odometer_km).toBe(112625)
  })

  const readWith = async (file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })): Promise<void> => {
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
  }

  const readParams = (): Record<string, unknown> =>
    mockedApiPost.mock.calls.find(([url]) => String(url).endsWith('/read-invoice'))?.[2]?.params

  it('tells the server the date order and currency the page uses', async () => {
    // Auth off has no account to read them from: 05/10/2026 is May 10 only
    // for a month-first, dollar page.
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(readParams()).toEqual({ date_format: 'mdy', currency_code: 'USD' })
  })

  it('sends day-first for a page that shows day-first dates', async () => {
    setActiveDateFormat('dmy')
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(readParams()).toMatchObject({ date_format: 'dmy' })
  })

  it('puts the fee lines in Misc fees and says which they were', async () => {
    routePosts(() =>
      Promise.resolve({
        data: {
          ...READ,
          draft: {
            ...READ.draft,
            misc_fees: '12.50',
            fee_lines: [{ description: 'Environmental levy', cost: '12.50', kind: 'fee', notes: null }],
          },
        },
      })
    )
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-fees')).toBeInTheDocument())
    expect(input('misc-fees').value).toBe('12.50')
    expect(screen.queryByDisplayValue('Environmental levy')).not.toBeInTheDocument()

    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
    await waitFor(() =>
      expect(mockedApiPost).toHaveBeenCalledWith(`/vehicles/${VIN}/service-visits`, expect.anything())
    )
    const created = mockedApiPost.mock.calls.find(([url]) => url === `/vehicles/${VIN}/service-visits`)?.[1]
    expect(created).toMatchObject({ misc_fees: 12.5, tax_amount: 15 })
  })

  describe('in a currency with no cents', () => {
    afterEach(() => {
      currency.code = 'USD'
    })

    it("yen: an invoice's tax and fees show no cents, and the save sends the same numbers", async () => {
      // Guard: main shows these too, but a box stuck at 2 places doesn't.
      currency.code = 'JPY'
      routePosts(() =>
        Promise.resolve({ data: { ...READ, draft: { ...READ.draft, tax_amount: '1500.00', misc_fees: '300.00' } } })
      )
      await readWith()
      await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
      expect(input('tax-amount').value).toBe('1500')
      expect(input('misc-fees').value).toBe('300')

      fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
      await waitFor(() =>
        expect(mockedApiPost).toHaveBeenCalledWith(`/vehicles/${VIN}/service-visits`, expect.anything())
      )
      const created = mockedApiPost.mock.calls.find(([url]) => url === `/vehicles/${VIN}/service-visits`)?.[1]
      expect(created).toMatchObject({ tax_amount: 1500, misc_fees: 300 })
    })
  })

  const READ_AGAIN = {
    ...READ,
    draft: {
      ...READ.draft,
      tax_amount: '16.00',
      total: '116.00',
      line_items: [{ description: 'Water Pump (re-read)', cost: '100.00', kind: 'part', notes: 'Part' }],
    },
  }

  // The first read answers READ, every later one READ_AGAIN.
  const readsTwice = (): void => {
    let reads = 0
    routePosts(() => Promise.resolve({ data: reads++ === 0 ? READ : READ_AGAIN }))
  }

  const readAgain = async (): Promise<void> => {
    const file = new File(['%PDF-1.4'], 'jeep-2.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('service-invoice-file'), { target: { files: [file] } })
    await waitFor(() => expect(screen.getByTestId('invoice-read-again')).toBeInTheDocument())
  }

  const answer = async (name: string): Promise<void> => {
    fireEvent.click(within(screen.getByTestId('invoice-read-again')).getByRole('button', { name }))
    await waitFor(() => expect(screen.queryByTestId('invoice-read-again')).not.toBeInTheDocument())
  }

  const firstRead = async (): Promise<void> => {
    readsTwice()
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
  }

  const submitted = async (): Promise<
    Record<string, unknown> & { line_items: { description: string; cost?: number; category?: string }[] }
  > => {
    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
    await waitFor(() =>
      expect(mockedApiPost).toHaveBeenCalledWith(`/vehicles/${VIN}/service-visits`, expect.anything())
    )
    return mockedApiPost.mock.calls.find(([url]) => url === `/vehicles/${VIN}/service-visits`)?.[1]
  }

  it('a second read asks first, and Replace takes the first read out', async () => {
    await firstRead()
    await readAgain()
    // Nothing changes until the person answers.
    expect(screen.getByDisplayValue('Water Pump')).toBeInTheDocument()

    await answer('service.invoiceReplace')

    expect(input('tax-amount').value).toBe('16.00')
    const created = await submitted()
    expect(created.line_items.map((l) => [l.description, l.cost])).toEqual([['Water Pump (re-read)', 100]])
    expect(created).toMatchObject({ tax_amount: 16 })
  })

  it('Replace puts back the tax from before the first read, whatever was typed over it', async () => {
    await firstRead()
    fireEvent.change(input('tax-amount'), { target: { value: '14' } })
    await readAgain()

    await answer('service.invoiceReplace')

    expect(input('tax-amount').value).toBe('16.00')
  })

  it('asks even when the first read\'s lines were deleted, so its tax is not counted twice', async () => {
    await firstRead()
    // A visit keeps one line item, so a blank one stays behind.
    fireEvent.click(screen.getByRole('button', { name: 'service.addItem' }))
    for (let i = 0; i < 2; i++) fireEvent.click(screen.getAllByTitle('lineItemEditor.misc.removeLineItem')[0])
    expect(screen.queryByDisplayValue('Water Pump')).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue('Fit pump')).not.toBeInTheDocument()
    await readAgain()

    await answer('service.invoiceReplace')

    expect(input('tax-amount').value).toBe('16.00')
  })

  it('Add keeps both reads, and their tax', async () => {
    await firstRead()
    await readAgain()

    await answer('service.invoiceAdd')

    expect(input('tax-amount').value).toBe('31.00')
    const created = await submitted()
    expect(created.line_items.map((l) => l.description)).toEqual(['Water Pump', 'Fit pump', 'Water Pump (re-read)'])
    expect(created).toMatchObject({ tax_amount: 31 })
  })

  it('Cancel leaves the first read as it is', async () => {
    await firstRead()
    await readAgain()

    await answer('common:cancel')

    expect(input('tax-amount').value).toBe('15.00')
    expect(screen.queryByDisplayValue('Water Pump (re-read)')).not.toBeInTheDocument()
  })

  it("onto a form with no lines, the invoice's tax takes the place of the tax typed (R2-3)", async () => {
    // Typed from the paper, then read: the same tax, not twice.
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('tax-amount').value).toBe('15.00')

    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    cleanup()
    await readWith()
    fireEvent.change(input('tax-amount'), { target: { value: '15' } })
    resolveRead({ data: READ })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('tax-amount').value).toBe('15.00')
    expect(await submitted()).toMatchObject({ tax_amount: 15 })
  })

  it("onto lines already in the form, the invoice's tax adds to theirs, as the form is when the read lands", async () => {
    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    await readWith()
    // Typed while the model reads: the read lands on this, not on the form it started from.
    fireEvent.change(screen.getByPlaceholderText('lineItemEditor.misc.typeOrSelect'), {
      target: { value: 'Oil change' },
    })
    fireEvent.change(input('tax-amount'), { target: { value: '10' } })
    resolveRead({ data: READ })

    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('tax-amount').value).toBe('25.00')
    const created = await submitted()
    expect(created).toMatchObject({ tax_amount: 25 })
    expect(created.line_items.map((l) => l.description)).toEqual(['Oil change', 'Water Pump', 'Fit pump'])
  })

  it('a read with no tax leaves tax text that is not a number for the person to fix', async () => {
    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    await readWith()
    fireEvent.change(input('tax-amount'), { target: { value: 'abc' } })
    resolveRead({ data: { ...READ, draft: { ...READ.draft, tax_amount: null } } })

    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('tax-amount').value).toBe('abc')
  })

  it('the reader waits while a second read asks', async () => {
    await firstRead()
    await readAgain()
    expect(screen.getByRole('button', { name: 'service.readInvoice' })).toBeDisabled()
    await answer('common:cancel')
    expect(screen.getByRole('button', { name: 'service.readInvoice' })).not.toBeDisabled()
  })

  it('Replace and Add treat the misc fees like the tax (R2-2)', async () => {
    const withFees = (read: typeof READ, fees: string) => ({ ...read, draft: { ...read.draft, misc_fees: fees } })
    let reads = 0
    routePosts(() => Promise.resolve({ data: reads++ === 0 ? withFees(READ, '12.50') : withFees(READ_AGAIN, '5.00') }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')
    expect(input('misc-fees').value).toBe('5.00')
    await readAgain()
    await answer('service.invoiceAdd')
    expect(input('misc-fees').value).toBe('10.00')
    expect(await submitted()).toMatchObject({ misc_fees: 10 })
  })

  it('Replace puts back what the first read filled and the second has not (C-H5)', async () => {
    // The date a new visit starts with, before any read.
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const today = input('service-date').value
    cleanup()
    let reads = 0
    const bare = { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, date: null, vendor_id: null, invoice_number: null, odometer_km: null } }
    routePosts(() => Promise.resolve({ data: reads++ === 0 ? READ : bare }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')

    expect(input('service-date').value).toBe(today)
    expect(input('service-odometer').value).toBe('')
    expect(screen.getByTestId('vendor-search').dataset.value).toBe('')
    expect(document.getElementById('invoice-number')).toBeNull()
    const created = await submitted()
    expect(created.invoice_number ?? null).toBeNull()
    expect(created.odometer_km ?? null).toBeNull()
  })

  it('a second Replace still puts back the form from before the first read', async () => {
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const today = input('service-date').value
    cleanup()
    const reads = [
      READ,
      { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, date: '2025-11-20' } },
      { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, date: null, tax_amount: null } },
    ]
    let n = 0
    routePosts(() => Promise.resolve({ data: reads[n++] }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')
    expect(input('tax-amount').value).toBe('16.00')
    await readAgain()
    await answer('service.invoiceReplace')

    // Not the first read's date and tax, which the second only replaced.
    expect(input('service-date').value).toBe(today)
    expect(input('tax-amount').value).toBe('')
    expect((await submitted()).tax_amount ?? null).toBeNull()
  })

  it("Replace takes the second read's invoice number over the first's", async () => {
    let reads = 0
    routePosts(() =>
      Promise.resolve({ data: reads++ === 0 ? READ : { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, invoice_number: 'INV18500' } } })
    )
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')
    expect(input('invoice-number').value).toBe('INV18500')
  })

  it('a Replace that read no lines leaves none of the first read behind', async () => {
    let reads = 0
    routePosts(() => Promise.resolve({ data: reads++ === 0 ? READ : { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, line_items: [] } } }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')
    expect(screen.queryByDisplayValue('Water Pump')).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue('Fit pump')).not.toBeInTheDocument()
    expect(screen.getAllByPlaceholderText('lineItemEditor.misc.typeOrSelect')).toHaveLength(1)
  })

  // Blank, so they follow the visit: a collision repair's labour isn't Maintenance.
  it("a read's lines come in blank, and only the one set to Collision sends a category", async () => {
    await firstRead()
    expect([category(0).value, category(1).value]).toEqual(['', ''])
    fireEvent.change(category(0), { target: { value: 'Collision' } })

    const created = await submitted()
    expect(created.line_items.map((l) => [l.description, l.category ?? null])).toEqual([
      ['Water Pump', 'Collision'],
      ['Fit pump', null],
    ])
  })

  // Only a description, a cost or an id keeps the starting line. A category alone doesn't.
  it('a starting line with only its category changed still goes when a read lands', async () => {
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const picker = await screen.findByTestId('service-invoice-file')
    fireEvent.change(category(0), { target: { value: 'Collision' } })
    fireEvent.change(picker, { target: { files: [new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })] } })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(screen.getAllByText('lineItemEditor.misc.categoryLabel').map((_, i) => category(i).value)).toEqual(['', ''])

    const created = await submitted()
    expect(created.line_items.map((l) => [l.description, l.category ?? null])).toEqual([
      ['Water Pump', null],
      ['Fit pump', null],
    ])
  })

  it("a line typed into before the read keeps its Maintenance, and the read's lines come in blank", async () => {
    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    await readWith()
    fireEvent.change(screen.getByPlaceholderText('lineItemEditor.misc.typeOrSelect'), {
      target: { value: 'Oil change' },
    })
    resolveRead({ data: READ })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())

    const created = await submitted()
    expect(created.line_items.map((l) => [l.description, l.category ?? null])).toEqual([
      ['Oil change', 'Maintenance'],
      ['Water Pump', null],
      ['Fit pump', null],
    ])
  })

  it('the blank line a Replace with no lines leaves starts as Maintenance', async () => {
    let reads = 0
    routePosts(() => Promise.resolve({ data: reads++ === 0 ? READ : { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, line_items: [] } } }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')
    expect(category(0).value).toBe('Maintenance')
  })

  // An empty saved visit is the plainest edit that gets here. Blank, the line follows its stored category.
  it('on a saved visit with no lines, a read with none leaves a blank line that sends no category', async () => {
    mockedApiGet.mockImplementation((url: string) =>
      Promise.resolve({
        data: url.endsWith('/attachments') ? { attachments: [] } : { usage_unit: 'distance', secondary_usage_enabled: false },
      })
    )
    const visit = { id: 4, vin: VIN, date: '2026-02-10T00:00:00', odometer_km: null, notes: '', line_items: [] }
    routePosts(() => Promise.resolve({ data: { ...READ, draft: { ...READ.draft, line_items: [] } } }))
    render(<ServiceVisitForm vin={VIN} visit={visit as never} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(category(0).value).toBe('')
    // The description label is tied to its box. A regex, since the label ends in a required star.
    fireEvent.change(screen.getByLabelText(/lineItemEditor\.misc\.descriptionLabel/), { target: { value: 'Wiper blades' } })

    // An edit refuses to save until it's hydrated, and the update button says when that is. Then one submit.
    await waitFor(() => expect(screen.getByRole('button', { name: 'common:update' })).toBeEnabled())
    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut).toHaveBeenCalledTimes(1)
    const lines = (mockedApiPut.mock.calls[0][1] as { line_items: Record<string, unknown>[] }).line_items
    expect(lines.map((line) => [line.id ?? null, line.category])).toEqual([[null, null]])
  })

  it('a tax typed after a read that had none stays when that read is replaced', async () => {
    let reads = 0
    const noTax = (read: typeof READ) => ({ ...read, draft: { ...read.draft, tax_amount: null } })
    routePosts(() => Promise.resolve({ data: noTax(reads++ === 0 ? READ : READ_AGAIN) }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    fireEvent.change(input('tax-amount'), { target: { value: '15' } })
    await readAgain()
    await answer('service.invoiceReplace')
    expect(input('tax-amount').value).toBe('15')
  })

  it('Replace with no odometer puts back the saved reading exactly (C-M1)', async () => {
    // 72420.5 km shows as 45000 mi; the first read's origin must not convert it back.
    unitPrefMock.imperial = true
    mockedApiGet.mockImplementation((url: string) =>
      Promise.resolve({
        data: url.endsWith('/attachments') ? { attachments: [] } : { usage_unit: 'distance', secondary_usage_enabled: false },
      })
    )
    const visit = { id: 4, vin: VIN, date: '2026-02-10T00:00:00', odometer_km: 72420.5, notes: '', line_items: [] }
    let reads = 0
    routePosts(() =>
      Promise.resolve({ data: reads++ === 0 ? READ : { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, odometer_km: null } } })
    )
    render(<ServiceVisitForm vin={VIN} visit={visit as never} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    await readAgain()
    await answer('service.invoiceReplace')
    expect(input('service-odometer').value).toBe('45000')

    // An edit refuses to save until it's hydrated, and the update button says when that is. Then one submit.
    await waitFor(() => expect(screen.getByRole('button', { name: 'common:update' })).toBeEnabled())
    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
    await waitFor(() => expect(mockedApiPut).toHaveBeenCalled())
    expect(mockedApiPut).toHaveBeenCalledTimes(1)
    expect(mockedApiPut.mock.calls[0][1]).toMatchObject({ odometer_km: 72420.5 })
  })

  // #332 review F-2: the read keeps the box text from before it, for Replace to put
  // back. A Number format switch in between must move that text too.
  describe('a Number format switch between two reads', () => {
    afterEach(() => {
      act(() => {
        setActiveDecimalSeparator(null)
      })
    })

    it('Replace puts the typed odometer back in the new notation', async () => {
      let reads = 0
      routePosts(() =>
        Promise.resolve({ data: reads++ === 0 ? READ : { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, odometer_km: null } } })
      )
      render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
      fireEvent.change(input('service-odometer'), { target: { value: '1.200' } })
      const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
      fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
      await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
      expect(input('service-odometer').value).toBe('112625')
      act(() => {
        setActiveDecimalSeparator('comma')
      })
      await readAgain()
      await answer('service.invoiceReplace')

      expect(input('service-odometer').value).toBe('1,200')
      expect(await submitted()).toMatchObject({ odometer_km: 1.2 })
    })

    // #332 review R1-H1: the read also keeps the number from before it. A tax that
    // reads differently after the switch has to go back as the number it reads now.
    it('Replace puts back a typed tax as the number it reads after the switch', async () => {
      let reads = 0
      routePosts(() =>
        Promise.resolve({ data: reads++ === 0 ? READ : { ...READ_AGAIN, draft: { ...READ_AGAIN.draft, tax_amount: null } } })
      )
      render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
      // Read as 1250 with the hint up, so the switch reads it the new way.
      fireEvent.change(input('tax-amount'), { target: { value: '1,250' } })
      const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
      fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })
      await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
      expect(input('tax-amount').value).toBe('15.00')
      act(() => {
        setActiveDecimalSeparator('comma')
      })
      await readAgain()
      await answer('service.invoiceReplace')

      expect(input('tax-amount').value).toBe('1,250')
      expect(await submitted()).toMatchObject({ tax_amount: 1.25 })
    })
  })

  it('a file unticked stays out while the others attach', async () => {
    await firstRead()
    await readAgain()
    await answer('service.invoiceAdd')
    fireEvent.click(document.getElementById('attach-file-0') as HTMLInputElement)
    await submitted()
    await waitFor(() => expect(attached()).toEqual(['jeep-2.pdf']))
  })

  it('onto lines, a tax box holding no number takes the invoice tax', async () => {
    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    await readWith()
    fireEvent.change(screen.getByPlaceholderText('lineItemEditor.misc.typeOrSelect'), {
      target: { value: 'Oil change' },
    })
    fireEvent.change(input('tax-amount'), { target: { value: 'abc' } })
    resolveRead({ data: READ })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('tax-amount').value).toBe('15.00')
  })

  it('an invoice number typed before the read is kept', async () => {
    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    await readWith()
    fireEvent.click(screen.getByRole('button', { name: 'service.refs.invoice' }))
    fireEvent.change(input('invoice-number'), { target: { value: 'JOB-7' } })
    resolveRead({ data: READ })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('invoice-number').value).toBe('JOB-7')
  })

  const attached = (): string[] =>
    mockedApiPost.mock.calls
      .filter(([url]) => String(url).includes('/attachments'))
      .map(([, form]) => ((form as FormData).get('file') as File).name)

  it('Add attaches both files; Replace only the one that replaced (C-M3)', async () => {
    await firstRead()
    await readAgain()
    await answer('service.invoiceAdd')
    expect(document.getElementById('attach-file-1')).not.toBeNull()
    await submitted()
    await waitFor(() => expect(attached()).toEqual(['jeep.pdf', 'jeep-2.pdf']))

    cleanup()
    vi.clearAllMocks()
    mockedApiGet.mockResolvedValue({ data: { usage_unit: 'distance', secondary_usage_enabled: false } })
    await firstRead()
    await readAgain()
    await answer('service.invoiceReplace')
    await submitted()
    await waitFor(() => expect(attached()).toEqual(['jeep-2.pdf']))
  })

  it('asks before sending to a model outside the network, and the yes names the endpoint (C-H1)', async () => {
    let reads = 0
    routePosts(() =>
      reads++ === 0
        ? Promise.reject({
            response: { status: 409, data: { detail: { code: 'vision_consent_required', host: 'openrouter.ai', endpoint: 'ep-1' } } },
          })
        : Promise.resolve({ data: READ })
    )
    await readWith()
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('service.invoiceConsentBody')
    fireEvent.click(within(dialog).getByRole('button', { name: 'visionConsent.send' }))
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    const retry = mockedApiPost.mock.calls.filter(([url]) => String(url).endsWith('/read-invoice'))[1]
    expect(retry[2].params).toMatchObject({ approved_endpoint: 'ep-1' })
  })

  it('a vehicle that tracks hours takes the hour meter, never an odometer', async () => {
    mockedApiGet.mockResolvedValue({ data: { usage_unit: 'hours', secondary_usage_enabled: false } })
    routePosts(() => Promise.resolve({ data: { ...READ, draft: { ...READ.draft, engine_hours: '1250.5' } } }))
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(document.getElementById('service-odometer')).toBeNull())
    const file = new File(['%PDF-1.4'], 'tractor.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('service-invoice-file'), { target: { files: [file] } })
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())

    expect(input('service-engine-hours').value).toBe('1250.5')
    const created = await submitted()
    expect(created.odometer_km ?? null).toBeNull()
    expect(created).toMatchObject({ engine_hours: 1250.5 })
  })

  it('a distance vehicle leaves the hour meter alone', async () => {
    routePosts(() => Promise.resolve({ data: { ...READ, draft: { ...READ.draft, engine_hours: '1250.5' } } }))
    await readWith()
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect((await submitted()).engine_hours ?? null).toBeNull()
  })

  it('does not offer to attach a file the attachments would refuse', async () => {
    routePosts(() => Promise.resolve({ data: { ...READ, attachable: false } }))
    await readWith(new File(['heic'], 'IMG_0412.HEIC', { type: 'image/heic' }))
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(screen.getByTestId('file-not-attachable')).toBeInTheDocument()
    expect(document.getElementById('attach-file-0')).toBeNull()
    // Said out loud too: the row can sit out of sight on a phone.
    expect(toast.warning).toHaveBeenCalledTimes(1)
    expect(toast.warning).toHaveBeenCalledWith('service.invoiceNotAttachable')

    await submitted()
    expect(mockedApiPost.mock.calls.some(([url]) => String(url).includes('/attachments'))).toBe(false)
  })

  it('reads an untyped photo typed from its name, and attaches it that way', async () => {
    // FormData sends no type as octet-stream, which the read would call unattachable.
    await readWith(new File(['jpeg'], 'invoice.jpg', { type: '' }))
    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    const read = mockedApiPost.mock.calls.find(([url]) => String(url).endsWith('/read-invoice'))?.[1] as FormData
    expect((read.get('file') as File).type).toBe('image/jpeg')

    await submitted()
    await waitFor(() => expect(attached()).toEqual(['invoice.jpg']))
    const sent = mockedApiPost.mock.calls.find(([url]) => String(url).includes('/attachments'))?.[1] as FormData
    expect((sent.get('file') as File).type).toBe('image/jpeg')
  })

  it.each([
    [{ status: 422, data: { detail: 'photo_too_large' } }, 'service.invoicePhotoTooLarge'],
    [{ status: 422, data: { detail: 'read_timed_out' } }, 'common:errors.readTimedOut'],
  ])('says what went wrong with the read (%o)', async (response, message) => {
    mockedApiPost.mockImplementation((url: string) =>
      url.endsWith('/read-invoice') ? Promise.reject({ response }) : Promise.resolve({ data: {} })
    )
    await readWith()
    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(screen.queryByTestId('invoice-summary')).not.toBeInTheDocument()
  })

  it('a failed read says "Failed to" with the action, not a lowercased sentence', async () => {
    mockedApiPost.mockImplementation((url: string) =>
      url.endsWith('/read-invoice')
        ? Promise.reject({
            isAxiosError: true,
            response: { status: 502, data: { detail: 'LLM response did not contain a JSON object' } },
          })
        : Promise.resolve({ data: {} })
    )
    await readWith()
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('service.readInvoiceAction')
    expect(alert.textContent).toContain('LLM response did not contain a JSON object')
  })
})

// A plain picker on both forms, so a file is kept whether or not AI reading is on.
describe('ServiceVisitForm: attach on create', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    unitPrefMock.imperial = false
    aiMock.enabled = true
    mockedApiGet.mockImplementation((url: string) =>
      Promise.resolve({
        data: url.endsWith('/attachments') ? { attachments: [] } : { usage_unit: 'distance', secondary_usage_enabled: false },
      })
    )
    mockedApiPut.mockResolvedValue({ data: {} })
    routePosts(() => Promise.resolve({ data: READ }))
  })

  const postedUrls = (): string[] => mockedApiPost.mock.calls.map(([url]) => String(url))
  const attachedFiles = (): File[] =>
    mockedApiPost.mock.calls
      .filter(([url]) => String(url).includes('/attachments'))
      .map(([, form]) => (form as FormData).get('file') as File)

  it('attaches a picked file on create with AI reading off', async () => {
    aiMock.enabled = false
    const onSuccess = vi.fn()
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={onSuccess} />)
    expect(screen.queryByTestId('service-invoice-file')).toBeNull()

    const pdf = new File(['%PDF-1.4'], 'oil-change.pdf', { type: 'application/pdf' })
    await userEvent.setup().upload(screen.getByLabelText('pendingAttachments.add'), pdf)
    expect((document.getElementById('attach-file-0') as HTMLInputElement).checked).toBe(true)
    fireEvent.change(screen.getByPlaceholderText('lineItemEditor.misc.typeOrSelect'), {
      target: { value: 'Oil change' },
    })
    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)

    await waitFor(() => expect(onSuccess).toHaveBeenCalled())
    expect(postedUrls()).toEqual([`/vehicles/${VIN}/service-visits`, '/service-visits/42/attachments'])
    expect(attachedFiles()).toEqual([pdf])
  })

  it('keeps the visit and names each file whose upload failed', async () => {
    aiMock.enabled = false
    mockedApiPost.mockImplementation((url: string, body: unknown) => {
      if (url === `/vehicles/${VIN}/service-visits`) return Promise.resolve({ data: { id: 42 } })
      const file = (body as FormData).get('file') as File
      return file.name === 'invoice.pdf'
        ? Promise.reject({ isAxiosError: true, message: 'Request failed', response: { status: 503, data: { detail: 'busy' } } })
        : Promise.resolve({ data: {} })
    })
    const onSuccess = vi.fn()
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={onSuccess} />)
    await userEvent.setup().upload(screen.getByLabelText('pendingAttachments.add'), [
      new File(['%PDF-1.4'], 'invoice.pdf', { type: 'application/pdf' }),
      new File(['png'], 'old-part.png', { type: 'image/png' }),
    ])
    fireEvent.change(screen.getByPlaceholderText('lineItemEditor.misc.typeOrSelect'), {
      target: { value: 'Oil change' },
    })
    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)

    await waitFor(() => expect(onSuccess).toHaveBeenCalled())
    expect(attachedFiles().map((file) => file.name)).toEqual(['invoice.pdf', 'old-part.png'])
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(toast.error).toHaveBeenCalledWith(
      'service.visitAttachFailed invoice.pdf: Failed to vehicles:serviceVisitAttachmentUpload.uploadAction. busy'
    )
  })

  it('in edit mode shows a read file with its tick and leaves picking to the upload below', async () => {
    const visit = { id: 4, vin: VIN, date: '2026-02-10T00:00:00', odometer_km: 1000, notes: '', line_items: [] }
    render(<ServiceVisitForm vin={VIN} visit={visit as never} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })

    await waitFor(() => expect(document.getElementById('attach-file-0')).not.toBeNull())
    expect(screen.queryByLabelText('pendingAttachments.add')).toBeNull()
    expect(screen.getByLabelText('serviceVisitAttachmentUpload.chooseFileNoSize')).toBeInTheDocument()
    expect(mockedApiGet).toHaveBeenCalledWith('/service-visits/4/attachments')
  })
})
