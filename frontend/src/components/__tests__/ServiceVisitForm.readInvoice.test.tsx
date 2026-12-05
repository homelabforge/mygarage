import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import ServiceVisitForm from '../ServiceVisitForm'
import { setActiveDateFormat } from '../../constants/i18n'

// "Read invoice" fills the new visit from the server's draft, and the file is
// attached to the visit once it's created. Nothing is saved by the read.

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn()

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: vi.fn().mockResolvedValue({ data: {} }),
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
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US', formatCurrency: () => '$0.00' }),
}))
vi.mock('../../hooks/queries/useSupplies', () => ({
  useSupplies: () => ({ data: { supplies: [], total: 0 }, isSuccess: true, isLoading: false, isError: false }),
  // the create hook's onSuccess calls it (#301); missing, mutateAsync rejects
  invalidateSupplyLedgers: vi.fn(),
}))
vi.mock('../../hooks/queries/useAiDocumentReading', () => ({
  useAiDocumentReading: () => ({ enabled: true, isLoading: false }),
}))
vi.mock('../VendorSearch', () => ({
  default: ({ value }: { value?: number }) => <div data-testid="vendor-search" data-value={value ?? ''} />,
}))
// The line items' recall and warranty pickers; nothing to offer here.
vi.mock('../../hooks/queries/useRecallRecords', () => ({ useRecallRecords: () => ({ data: { recalls: [] } }) }))
vi.mock('../../hooks/queries/useWarrantyRecords', () => ({ useWarrantyRecords: () => ({ data: [] }) }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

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
    setActiveDateFormat('mdy')
    mockedApiGet.mockResolvedValue({ data: { usage_unit: 'distance', secondary_usage_enabled: false } })
    routePosts(() => Promise.resolve({ data: READ }))
  })

  it('fills the visit, then creates it and attaches the invoice', async () => {
    render(<ServiceVisitForm vin={VIN} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const file = new File(['%PDF-1.4'], 'jeep.pdf', { type: 'application/pdf' })
    fireEvent.change(await screen.findByTestId('service-invoice-file'), { target: { files: [file] } })

    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('service-date').value).toBe('2025-11-19')
    expect(input('service-odometer').value).toBe('112625')
    expect(input('tax-amount').value).toBe('15')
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

    fireEvent.click(document.getElementById('attach-invoice') as HTMLInputElement)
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
    // Back to km within the displayed precision, not the mile figure sent as km.
    expect(Math.abs(created.odometer_km - 112625)).toBeLessThan(1.7)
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
    expect(input('misc-fees').value).toBe('12.5')
    expect(screen.queryByDisplayValue('Environmental levy')).not.toBeInTheDocument()

    fireEvent.submit(screen.getByRole('dialog').querySelector('form') as HTMLFormElement)
    await waitFor(() =>
      expect(mockedApiPost).toHaveBeenCalledWith(`/vehicles/${VIN}/service-visits`, expect.anything())
    )
    const created = mockedApiPost.mock.calls.find(([url]) => url === `/vehicles/${VIN}/service-visits`)?.[1]
    expect(created).toMatchObject({ misc_fees: 12.5, tax_amount: 15 })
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

  const submitted = async (): Promise<Record<string, unknown> & { line_items: { description: string; cost?: number }[] }> => {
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

    expect(input('tax-amount').value).toBe('16')
    const created = await submitted()
    expect(created.line_items.map((l) => [l.description, l.cost])).toEqual([['Water Pump (re-read)', 100]])
    expect(created).toMatchObject({ tax_amount: 16 })
  })

  it('Replace puts back the tax from before the first read, whatever was typed over it', async () => {
    await firstRead()
    fireEvent.change(input('tax-amount'), { target: { value: '14' } })
    await readAgain()

    await answer('service.invoiceReplace')

    expect(input('tax-amount').value).toBe('16')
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

    expect(input('tax-amount').value).toBe('16')
  })

  it('Add keeps both reads, and their tax', async () => {
    await firstRead()
    await readAgain()

    await answer('service.invoiceAdd')

    expect(input('tax-amount').value).toBe('31')
    const created = await submitted()
    expect(created.line_items.map((l) => l.description)).toEqual(['Water Pump', 'Fit pump', 'Water Pump (re-read)'])
    expect(created).toMatchObject({ tax_amount: 31 })
  })

  it('Cancel leaves the first read as it is', async () => {
    await firstRead()
    await readAgain()

    await answer('common:cancel')

    expect(input('tax-amount').value).toBe('15')
    expect(screen.queryByDisplayValue('Water Pump (re-read)')).not.toBeInTheDocument()
  })

  it("adds the invoice's tax to tax already in the form, which may change during the read", async () => {
    let resolveRead: (value: unknown) => void = () => {}
    routePosts(() => new Promise((resolve) => (resolveRead = resolve)))
    await readWith()
    // Typed while the model reads: the read lands on this, not on the form it started from.
    fireEvent.change(input('tax-amount'), { target: { value: '10' } })
    resolveRead({ data: READ })

    await waitFor(() => expect(screen.getByTestId('invoice-summary')).toBeInTheDocument())
    expect(input('tax-amount').value).toBe('25')
    expect(await submitted()).toMatchObject({ tax_amount: 25 })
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
    expect(screen.getByTestId('invoice-not-attachable')).toBeInTheDocument()
    expect(document.getElementById('attach-invoice')).toBeNull()

    await submitted()
    expect(mockedApiPost.mock.calls.some(([url]) => String(url).includes('/attachments'))).toBe(false)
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
})
