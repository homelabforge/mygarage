import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render, screen } from '../../__tests__/test-utils'
import type { Supply } from '../../types/supplies'
import { setActiveLocale } from '../../constants/i18n'
import { boundReads, registeredFieldNames, submitAndSettle, validationError, whereA422Lands, dropQueuedOnces } from '../../__tests__/serverErrors'

// Mock the supplies query hooks so this stays a unit test — no real network
// calls needed. The api layer itself is already mocked globally (setup.ts
// mocks axios), so any hook we don't mock here still resolves harmlessly.
const useSupplyHistoryMock = vi.fn()
const mutationStub = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false, variables: undefined })
// Stable across renders so a test can read back what the form posted.
const addPurchaseMock = vi.fn()
const addAdjustmentMock = vi.fn()
const deleteAdjustmentMock = vi.fn()
const uploadReceiptMock = vi.fn()

vi.mock('../../hooks/queries/useSupplies', () => ({
  useSupplyHistory: () => useSupplyHistoryMock(),
  useAddPurchase: () => ({ ...mutationStub(), mutateAsync: addPurchaseMock }),
  useDeletePurchase: () => mutationStub(),
  useAddAdjustment: () => ({ ...mutationStub(), mutateAsync: addAdjustmentMock }),
  useDeleteAdjustment: () => ({ ...mutationStub(), mutate: deleteAdjustmentMock }),
  useUploadReceipt: () => ({ ...mutationStub(), mutate: uploadReceiptMock, mutateAsync: uploadReceiptMock }),
  useDeleteReceipt: () => mutationStub(),
}))

// Same mock pattern as Supplies.test.tsx — these hooks need AuthProvider
// otherwise, and it's not under test here.
const unitMock = vi.hoisted(() => ({ system: 'metric' as 'metric' | 'imperial' }))
vi.mock('../../hooks/useUnitPreference', () => {
  // UnitSession reads the account half too; same answer, nothing to pin here.
  const unitPreference = () => ({ system: unitMock.system, showBoth: false })
  return {
    useUnitPreference: unitPreference,
    useAccountUnitPreference: unitPreference,
  }
})
// The REAL currency hook runs, so a rate option has to survive it. Only the
// signed-in user is faked, and the rate-digits test flips them to yen.
const currencyMock = vi.hoisted(() => ({ code: 'USD' }))
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { currency_code: currencyMock.code } }),
}))

// The global mock hands back the bare key, so a toast's file name and reason
// never show. A test that checks them turns `interpolate` on.
const i18nMock = vi.hoisted(() => ({ interpolate: false }))
vi.mock('react-i18next', () => {
  const t = (key: string, options?: Record<string, unknown>): string =>
    i18nMock.interpolate && options ? `${key} ${JSON.stringify(options)}` : key
  const i18n = { language: 'en', changeLanguage: (): Promise<void> => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

const publicSettings = vi.hoisted(() => ({ values: {} as Record<string, string> }))
vi.mock('../../hooks/queries/usePublicSettings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/queries/usePublicSettings')>()),
  usePublicSettings: () => publicSettings.values,
}))

import SupplyHistoryModal from '../SupplyHistoryModal'
import { answerConfirm, escapeConfirm } from '../../__tests__/confirmHelpers'
import { installDownloadStubs } from '../../__tests__/downloadStubs'
import api from '../../services/api'
import { toast } from 'sonner'

const mockSupply: Supply = {
  id: 1,
  name: 'Motor Oil 5W-30',
  unit_type: 'volume',
  category: 'Fluids',
  part_number: 'MO-530',
  vin: null,
  notes: null,
  on_hand: '3.500',
  avg_unit_cost: '5.25',
  is_active: true,
  is_negative: false,
  created_at: '2026-01-01T00:00:00',
  updated_at: null,
} as Supply

// Chronological ledger: purchase (+5.000) then two usages (-1.000, -0.500),
// running balance climbing/falling in order, matching the backend's
// forward-accumulated ledger (see supply_service.get_supply_history).
const mockEntries = [
  {
    entry_type: 'purchase',
    id: 10,
    at: '2026-01-05T00:00:00',
    ledger_date: '2026-01-05',
    quantity: '5.000',
    running_balance: '5.000',
    cost: '25.00',
    receipt: null,
    supplier_id: null,
  },
  {
    entry_type: 'usage',
    id: 20,
    at: '2026-01-10T00:00:00',
    ledger_date: '2026-01-10',
    quantity: '-1.000',
    running_balance: '4.000',
    cost: '5.25',
    service_line_item_id: 3,
    service_visit_id: 7,
    service_visit_date: '2026-01-10',
  },
  {
    entry_type: 'usage',
    id: 21,
    at: '2026-01-12T00:00:00',
    ledger_date: '2026-01-12',
    quantity: '-0.500',
    running_balance: '3.500',
    cost: null,
    service_line_item_id: null,
    service_visit_id: null,
    service_visit_date: null,
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  i18nMock.interpolate = false
  currencyMock.code = 'USD'
  unitMock.system = 'metric'
  publicSettings.values = { upload_max_bytes: String(10 * 1024 * 1024) }
  uploadReceiptMock.mockResolvedValue({})
  useSupplyHistoryMock.mockReturnValue({
    data: { supply_id: 1, on_hand: '3.500', avg_unit_cost: '5.25', entries: mockEntries },
    isLoading: false,
    error: null,
  })
  addPurchaseMock.mockResolvedValue({ id: 99 })
  addAdjustmentMock.mockResolvedValue({ id: 98 })
  // The purchase form's supplier picker reads the address book. The global
  // mock's `{}` has no `entries`, and react-query logs that as undefined data.
  vi.mocked(api.get).mockImplementation(((url: string) =>
    Promise.resolve({ data: url === '/address-book' ? { entries: [], total: 0 } : {} })) as typeof api.get)
})

// A rejection a failed test queued but never used mustn't reach the next one.
afterEach(dropQueuedOnces(addPurchaseMock, addAdjustmentMock))

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SupplyHistoryModal initialForm', () => {
  // The Drawer under FormModalWrapper portals the dialog out of `container`,
  // so these go through document, like the page tests do.
  it('initialForm="purchase" shows the purchase form immediately', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} initialForm="purchase" />)
    expect(document.getElementById('purchase-date')).not.toBeNull()
  })

  it('initialForm="adjustment" shows the adjustment form immediately', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} initialForm="adjustment" />)
    expect(document.getElementById('adjustment-quantity')).not.toBeNull()
  })

  it('omitted keeps both forms closed', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
    expect(document.getElementById('purchase-date')).toBeNull()
    expect(document.getElementById('adjustment-quantity')).toBeNull()
  })
})

describe('SupplyHistoryModal', () => {
  it('renders the ledger entries from useSupplyHistory with dates and running balances', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
    const dialogText = screen.getByRole('dialog').textContent ?? ''

    // Purchase entry: date, signed quantity, running balance.
    expect(dialogText).toContain('Jan 5, 2026')
    expect(dialogText).toContain('+5.00 L')

    // Job-tied usage entry: date, signed (negative) quantity, running balance.
    expect(dialogText).toContain('Jan 10, 2026')
    expect(dialogText).toContain('-1.00 L')
    expect(dialogText).toContain('4.00 L')

    // Standalone adjustment entry: date, signed quantity, running balance.
    expect(dialogText).toContain('Jan 12, 2026')
    expect(dialogText).toContain('-0.50 L')
    expect(dialogText).toContain('3.50 L')
  })

  it('dates an entry by its household ledger_date, not the text of its timestamp', () => {
    // 19:00Z on Sep 1 is 00:30 on Sep 2 in a Kolkata household. Splitting
    // the timestamp at T showed the UTC day.
    useSupplyHistoryMock.mockReturnValue({
      data: {
        supply_id: 1,
        on_hand: '0',
        avg_unit_cost: null,
        entries: [
          {
            entry_type: 'usage',
            id: 30,
            at: '2026-09-01T19:00:00Z',
            ledger_date: '2026-09-02',
            quantity: '-1.000',
            running_balance: '0',
            cost: null,
            service_line_item_id: null,
            service_visit_id: null,
            service_visit_date: null,
          },
        ],
      },
      isLoading: false,
      error: null,
    })
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
    const dialogText = screen.getByRole('dialog').textContent ?? ''

    expect(dialogText).toContain('Sep 2, 2026')
    expect(dialogText).not.toContain('Sep 1, 2026')
  })

  it('labels a job-tied usage as a job and a standalone usage as an adjustment', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getAllByText('supplies.history.job')).toHaveLength(1)
    expect(screen.getAllByText('supplies.history.adjustment')).toHaveLength(1)
    expect(screen.getAllByText('supplies.history.purchase')).toHaveLength(1)
  })

  it('marks a usage whose cost the server flagged as an estimate, and says why (#307)', () => {
    useSupplyHistoryMock.mockReturnValue({
      data: {
        supply_id: 1,
        on_hand: '3.500',
        avg_unit_cost: '5.25',
        entries: mockEntries.map((e) => (e.id === 20 ? { ...e, cost_estimated: true } : { ...e, cost_estimated: false })),
      },
      isLoading: false,
      error: null,
    })
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getAllByText('supplies.estimated')).toHaveLength(1)
    // On the job usage's row (id 20), not the adjustment's (id 21).
    expect(within(screen.getByTestId('ledger-usage-20')).getByText('supplies.estimated')).toBeInTheDocument()
    expect(within(screen.getByTestId('ledger-usage-21')).queryByText('supplies.estimated')).not.toBeInTheDocument()
    expect(screen.getByText('supplies.estimatedHint')).toBeInTheDocument()
  })

  it('marks nothing when no cost is an estimate (regression control)', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
    expect(screen.queryByText('supplies.estimated')).not.toBeInTheDocument()
    expect(screen.queryByText('supplies.estimatedHint')).not.toBeInTheDocument()
  })

  it('only shows a delete action for the standalone adjustment, not the job-tied usage', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    // One delete-adjustment button (standalone, id 21) + one delete-purchase button (id 10).
    expect(screen.getAllByLabelText('supplies.history.deleteAdjustment')).toHaveLength(1)
    expect(screen.getAllByLabelText('supplies.history.deletePurchase')).toHaveLength(1)
  })

  it('shows an upload control (not a download link) for a purchase without a receipt', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getByLabelText('supplies.history.chooseReceipt')).toBeInTheDocument()
    expect(screen.queryByLabelText('supplies.history.downloadReceipt')).not.toBeInTheDocument()
  })

  describe('a purchase with a receipt', () => {
    const dl = installDownloadStubs()
    const withReceipt = () =>
      useSupplyHistoryMock.mockReturnValue({
        data: {
          supply_id: 1,
          on_hand: '3.500',
          avg_unit_cost: '5.25',
          entries: [{ ...mockEntries[0], receipt: { file_name: 'scan.png', file_type: 'image/png' } }],
        },
        isLoading: false,
        error: null,
      })

    it('downloads the receipt under a name built from the purchase, not the server\'s', async () => {
      withReceipt()
      const get = vi.spyOn(api, 'get').mockResolvedValue({
        data: new Blob(['png']),
        headers: { 'content-disposition': 'attachment; filename="stored_10.png"' },
      })
      render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
      fireEvent.click(screen.getByLabelText('supplies.history.downloadReceipt'))
      await waitFor(() => expect(dl.downloads).toEqual(['receipt-10.png']))
      expect(get).toHaveBeenCalledWith('/supplies/1/purchases/10/receipt', { responseType: 'blob' })
    })

    it('toasts the download action when it fails', async () => {
      withReceipt()
      vi.spyOn(api, 'get').mockRejectedValue(new Error('boom'))
      const toastError = vi.spyOn(toast, 'error').mockImplementation(() => 0)
      render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
      fireEvent.click(screen.getByLabelText('supplies.history.downloadReceipt'))
      await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1))
      expect(toastError.mock.calls[0][0]).toContain('supplies.history.downloadAction')
      expect(dl.downloads).toEqual([])
    })
  })

  it('shows the on-hand and average unit cost header', () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getByText('3.50 L')).toBeInTheDocument()
    expect(screen.getAllByText('$5.25').length).toBeGreaterThan(0)
  })

  it('shows a yen average unit cost with its decimals, and ledger costs as whole yen', () => {
    // The average unit cost is a rate; the ledger costs are totals.
    currencyMock.code = 'JPY'
    useSupplyHistoryMock.mockReturnValue({
      data: { supply_id: 1, on_hand: '3.500', avg_unit_cost: '170.5', entries: mockEntries },
      isLoading: false,
      error: null,
    })
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getByText('¥170.50')).toBeInTheDocument()
    expect(screen.queryByText('¥171')).not.toBeInTheDocument()
    expect(screen.getByRole('dialog').textContent ?? '').toContain('¥25')
  })

  it('prices a quart in the header for an imperial user', () => {
    // 5 qt for $25 is stored as 4.732 L, so the API's average is $5.2832 per litre.
    unitMock.system = 'imperial'
    useSupplyHistoryMock.mockReturnValue({
      data: { supply_id: 1, on_hand: '4.732', avg_unit_cost: String(25 / 4.732), entries: mockEntries },
      isLoading: false,
      error: null,
    })
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getByText('5.00 qt')).toBeInTheDocument()
    expect(screen.getByText('$5.00')).toBeInTheDocument()
    expect(screen.queryByText('$5.28')).not.toBeInTheDocument()
    expect(screen.getByText('supplies.avgCostPerUnit')).toBeInTheDocument()
  })

  it('shows the loading state while history is fetching', () => {
    useSupplyHistoryMock.mockReturnValue({ data: undefined, isLoading: true, error: null })
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getByText('supplies.history.loading')).toBeInTheDocument()
  })

  it('shows the empty state when there are no ledger entries', () => {
    useSupplyHistoryMock.mockReturnValue({
      data: { supply_id: 1, on_hand: '0.000', avg_unit_cost: null, entries: [] },
      isLoading: false,
      error: null,
    })
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    expect(screen.getByText('supplies.history.empty')).toBeInTheDocument()
  })

  it('calls onClose when the modal close button is clicked', () => {
    const onClose = vi.fn()
    render(<SupplyHistoryModal supply={mockSupply} onClose={onClose} />)

    fireEvent.click(screen.getByLabelText('common:close'))
    expect(onClose).toHaveBeenCalled()
  })

  it('deletes a standalone adjustment once the confirm is accepted', async () => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    fireEvent.click(screen.getByLabelText('supplies.history.deleteAdjustment'))
    await answerConfirm('confirm', 'supplies.history.confirmDeleteAdjustment')

    expect(deleteAdjustmentMock).toHaveBeenCalledWith(21, expect.anything())
  })

  // Regression pin: Escape on the confirm must not close the history drawer.
  it('Escape closes the delete confirm and leaves the history open', async () => {
    const onClose = vi.fn()
    render(<SupplyHistoryModal supply={mockSupply} onClose={onClose} />)

    fireEvent.click(screen.getByLabelText('supplies.history.deleteAdjustment'))
    await escapeConfirm('supplies.history.confirmDeleteAdjustment')

    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: 'supplies.history.title' })).toBeInTheDocument()
    expect(deleteAdjustmentMock).not.toHaveBeenCalled()
  })

  // Task 8: the adjustment/purchase quantity fields keep RHF's native
  // `required`/`min` rules (no zod resolver on these two inline forms), while
  // the field itself now runs through `registerDecimal`, whose `setValueAs`
  // can hand RHF the `INVALID_NUMBER` symbol for unparseable text. RHF's
  // built-in min/max check coerces the field value with unary `+`, which
  // throws a TypeError on a Symbol — so unparseable text must never reach
  // that check. These prove it doesn't crash and surfaces a real message.
  it('rejects unparseable text in the adjustment quantity field without crashing', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    await user.click(screen.getByText('supplies.history.logAdjustment'))
    const quantityInput = screen.getByLabelText(/supplies\.history\.quantity/)
    await user.type(quantityInput, 'abc')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('supplies.history.quantityRequired')).toBeInTheDocument()
    })
  })

  it('rejects unparseable text in the purchase quantity field without crashing', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    await user.click(screen.getByText('supplies.history.logPurchase'))
    const quantityInput = screen.getByLabelText(/supplies\.history\.quantity/)
    await user.type(quantityInput, 'abc')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('supplies.history.quantityRequired')).toBeInTheDocument()
    })
  })

  // IMPORTANT (review response): total_cost is optional, so it never had a
  // `required` rule — but it DID rely on the native `min="0"` HTML attribute
  // (dropped in Task 8, since it's inert on the migrated type="text" field)
  // with nothing to replace it, so a negative total_cost silently reached
  // the API with no client-side error. Now uses the same validate-function
  // treatment as quantity above (a literal `min` rule would crash the same
  // way on unparseable text).
  it('rejects a negative total_cost with a field error instead of letting it reach the API', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    await user.click(screen.getByText('supplies.history.logPurchase'))
    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '2')
    await user.type(screen.getByLabelText('totalCost'), '-5')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('common:validation.amount.negative')).toBeInTheDocument()
    })
  })

  // money-fits: the API caps a purchase total at MONEY_MAX (9,999,999,999.99).
  it('rejects a total_cost past MONEY_MAX with a field error', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    await user.click(screen.getByText('supplies.history.logPurchase'))
    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '2')
    await user.type(screen.getByLabelText('totalCost'), '10000000000')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('common:validation.amount.tooLarge')).toBeInTheDocument()
    })
  })

  // Text that isn't a number says so. It used to get the "cannot be negative"
  // message, which is wrong for "abc"; moneyError gives the invalid one.
  it('rejects unparseable text in the purchase total_cost field without crashing', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)

    await user.click(screen.getByText('supplies.history.logPurchase'))
    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '2')
    await user.type(screen.getByLabelText('totalCost'), 'abc')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('common:validation.amount.invalid')).toBeInTheDocument()
    })
  })
})

describe('SupplyHistoryModal: the supply keeps its own unit', () => {
  // The metric mock alone would give L, so every mL below comes from the token.
  const mlSupply = { ...mockSupply, volume_unit: 'mL' } as Supply

  it('the purchase quantity label carries the supply unit', () => {
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} initialForm="purchase" />)

    expect(screen.getByLabelText(/supplies\.history\.quantity \(mL\)/)).toBe(
      document.getElementById('purchase-quantity'),
    )
  })

  it('the header and ledger rows read in whole mL', () => {
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} />)
    const dialogText = screen.getByRole('dialog').textContent ?? ''

    expect(screen.getByText('3,500 mL')).toBeInTheDocument()
    expect(dialogText).toContain('+5,000 mL')
    expect(dialogText).toContain('-1,000 mL')
    expect(dialogText).toContain('-500 mL')
    expect(dialogText).not.toContain('+5.00 L')
  })

  it('header and ledger follow the picked language', () => {
    setActiveLocale('de')
    try {
      render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} />)
      const dialogText = screen.getByRole('dialog').textContent ?? ''

      expect(screen.getByText('3.500 mL')).toBeInTheDocument()
      expect(dialogText).toContain('+5.000 mL')
    } finally {
      setActiveLocale('en')
    }
  })

  it('a few mL in litres read as 0.00x L, header and ledger', () => {
    useSupplyHistoryMock.mockReturnValue({
      data: {
        supply_id: 1,
        on_hand: '0.003',
        avg_unit_cost: '5.25',
        entries: [
          { ...mockEntries[0], quantity: '0.004', running_balance: '0.004' },
          { ...mockEntries[2], quantity: '-0.001', running_balance: '0.003' },
        ],
      },
      isLoading: false,
      error: null,
    })
    render(<SupplyHistoryModal supply={{ ...mockSupply, on_hand: '0.003' }} onClose={vi.fn()} />)
    const dialogText = screen.getByRole('dialog').textContent ?? ''

    expect(dialogText).toContain('+0.004 L')
    expect(dialogText).toContain('-0.001 L')
    expect(dialogText).toContain('0.003 L')
    expect(dialogText).not.toContain('0.00 L')
  })

  it('the header prices per mL to four places', () => {
    // History says $5.25/L, which is $0.00525/mL.
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} />)

    expect(screen.getByText('$0.0053')).toBeInTheDocument()
    expect(screen.queryByText('$0.01')).not.toBeInTheDocument()
  })

  it('a purchase under 1 mL is refused as too small to store', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} initialForm="purchase" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '0.4')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('supplies.history.quantityTooSmall')).toBeInTheDocument()
    })
    expect(addPurchaseMock).not.toHaveBeenCalled()
  })

  it('zero still asks for a quantity above 0, not the too-small message', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} initialForm="purchase" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '0')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('supplies.history.quantityRequired')).toBeInTheDocument()
    })
    expect(screen.queryByText('supplies.history.quantityTooSmall')).not.toBeInTheDocument()
    expect(addPurchaseMock).not.toHaveBeenCalled()
  })

  it('250 mL posts 0.25 L', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} initialForm="purchase" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '250')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(addPurchaseMock).toHaveBeenCalledTimes(1)
    })
    expect(addPurchaseMock.mock.calls[0][0].quantity).toBeCloseTo(0.25, 9)
  })

  it('a 500 mL adjustment posts 0.5 L', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mlSupply} onClose={vi.fn()} initialForm="adjustment" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '500')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(addAdjustmentMock).toHaveBeenCalledTimes(1)
    })
    expect(addAdjustmentMock.mock.calls[0][0].quantity).toBeCloseTo(0.5, 9)
  })
})

// S-frac: a counted supply takes whole numbers, so 2.5 oil filters never reaches the API.
describe('SupplyHistoryModal: counted supplies take whole numbers', () => {
  const countSupply = { ...mockSupply, unit_type: 'count', volume_unit: null } as Supply

  it('refuses a fractional quantity for a count supply', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={countSupply} onClose={vi.fn()} initialForm="purchase" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '2.5')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('supplies.history.quantityWholeNumber')).toBeInTheDocument()
    })
    expect(addPurchaseMock).not.toHaveBeenCalled()
  })

  it('refuses a fractional adjustment for a count supply', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={countSupply} onClose={vi.fn()} initialForm="adjustment" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '1.5')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(screen.getByText('supplies.history.quantityWholeNumber')).toBeInTheDocument()
    })
    expect(addAdjustmentMock).not.toHaveBeenCalled()
  })

  it('a whole count goes through', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={countSupply} onClose={vi.fn()} initialForm="purchase" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '3')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(addPurchaseMock).toHaveBeenCalledTimes(1)
    })
    expect(addPurchaseMock.mock.calls[0][0].quantity).toBe(3)
  })

  it('keeps fractions for a volume supply', async () => {
    const user = userEvent.setup()
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} initialForm="purchase" />)

    await user.type(screen.getByLabelText(/supplies\.history\.quantity/), '2.5')
    await user.click(screen.getByRole('button', { name: 'save' }))

    await waitFor(() => {
      expect(addPurchaseMock).toHaveBeenCalledTimes(1)
    })
    expect(screen.queryByText('supplies.history.quantityWholeNumber')).not.toBeInTheDocument()
  })
})

// The two log forms each keep their own banner, so every query is scoped to the
// form under test.
const logForm = (heading: string): HTMLFormElement =>
  screen.getByRole('heading', { name: heading }).closest('form') as HTMLFormElement

describe('SupplyHistoryModal: the receipt', () => {
  const purchaseForm = (): HTMLFormElement => logForm('supplies.history.logPurchase')
  const receiptInput = (): HTMLInputElement => purchaseForm().querySelector<HTMLInputElement>('input[type="file"]')!
  const openFilled = (onClose = vi.fn()): void => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={onClose} initialForm="purchase" />)
    fireEvent.change(document.getElementById('purchase-quantity')!, { target: { value: '2' } })
  }
  const pdf = (name = 'receipt.pdf'): File => new File(['%PDF-1.4'], name, { type: 'application/pdf' })

  const purchaseHeading = (): HTMLElement | null => screen.queryByRole('heading', { name: 'supplies.history.logPurchase' })

  it('a receipt that fails is one warning with its name and reason, and the logged form is retired', async () => {
    i18nMock.interpolate = true
    const toastWarning = vi.spyOn(toast, 'warning')
    const toastSuccess = vi.spyOn(toast, 'success')
    const toastError = vi.spyOn(toast, 'error')
    uploadReceiptMock.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 413',
      response: { status: 413, data: { detail: 'File size exceeds maximum of 10.0MB' } },
    })
    openFilled()
    fireEvent.change(receiptInput(), { target: { files: [pdf()] } })
    fireEvent.submit(purchaseForm())

    await waitFor(() => expect(toastWarning).toHaveBeenCalledTimes(1))
    expect(toastWarning).toHaveBeenCalledWith('supplies.history.receiptNotUploaded', {
      description: `supplies.history.receiptNotUploadedDetail ${JSON.stringify({ name: 'receipt.pdf', reason: 'File size exceeds maximum of 10.0MB' })}`,
    })
    // A success toast after it covered it up, so there's none.
    expect(toastSuccess).not.toHaveBeenCalled()
    expect(toastError).not.toHaveBeenCalled()
    expect(addPurchaseMock).toHaveBeenCalledTimes(1)
    // The form is gone, so the same purchase can't be submitted again.
    expect(purchaseHeading()).toBeNull()
    expect(screen.queryByText(/supplies\.history\.logPurchaseAction/)).toBeNull()
  })

  it('a receipt that goes up is the one success toast, and the form is retired', async () => {
    const toastWarning = vi.spyOn(toast, 'warning')
    const toastSuccess = vi.spyOn(toast, 'success')
    openFilled()
    fireEvent.change(receiptInput(), { target: { files: [pdf()] } })
    fireEvent.submit(purchaseForm())

    await waitFor(() => expect(toastSuccess).toHaveBeenCalledTimes(1))
    expect(toastSuccess).toHaveBeenCalledWith('supplies.history.purchaseLogged')
    expect(toastWarning).not.toHaveBeenCalled()
    expect(uploadReceiptMock).toHaveBeenCalledWith(expect.objectContaining({ purchaseId: 99 }))
    expect(purchaseHeading()).toBeNull()
  })

  it('refuses a receipt over the limit when it is picked, and does not send it', async () => {
    openFilled()
    const big = pdf('big.pdf')
    Object.defineProperty(big, 'size', { value: 10 * 1024 * 1024 + 1 })
    fireEvent.change(receiptInput(), { target: { files: [big] } })
    expect(within(purchaseForm()).getByRole('alert')).toHaveTextContent('vehicles:serviceVisitAttachmentUpload.errorTooLarge')

    fireEvent.submit(purchaseForm())
    await waitFor(() => expect(addPurchaseMock).toHaveBeenCalledTimes(1))
    expect(uploadReceiptMock).not.toHaveBeenCalled()
  })

  it('a logged purchase offers its receipt from a real button that names the types and size', () => {
    i18nMock.interpolate = true
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
    const choose = screen.getByRole('button', { name: 'supplies.history.chooseReceipt' })
    // The types aren't only in a tooltip: a screen reader hears them too.
    expect(choose).toHaveAccessibleDescription(`vehicles:serviceVisitAttachmentUpload.supportedFormats ${JSON.stringify({ size: 10 })}`)
    const input = document.getElementById('receipt-upload-10') as HTMLInputElement
    const opened = vi.spyOn(input, 'click')
    fireEvent.click(choose)
    expect(opened).toHaveBeenCalledTimes(1)
  })

  it('refuses a type the server does not take on a logged purchase, with a toast', () => {
    const toastError = vi.spyOn(toast, 'error')
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} />)
    fireEvent.change(document.getElementById('receipt-upload-10')!, {
      target: { files: [new File(['x'], 'IMG_1.HEIC', { type: 'image/heic' })] },
    })
    expect(toastError).toHaveBeenCalledWith('vehicles:serviceVisitAttachmentUpload.errorInvalidType', { description: 'IMG_1.HEIC' })
    expect(screen.queryByRole('button', { name: 'supplies.history.uploadReceipt' })).toBeNull()
  })
})

describe('SupplyHistoryModal: a rejected purchase', () => {
  const purchaseForm = (): HTMLFormElement => logForm('supplies.history.logPurchase')
  const banner = (): HTMLElement | null =>
    within(purchaseForm()).queryByText(/^Failed to supplies\.history\.logPurchaseAction\./)
  const openFilled = (): void => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} initialForm="purchase" />)
    fireEvent.change(document.getElementById('purchase-quantity')!, { target: { value: '2' } })
  }

  it('a non-422 failure shows the banner and no field error', async () => {
    addPurchaseMock.mockRejectedValueOnce(new Error('Network Error'))
    openFilled()
    await submitAndSettle(purchaseForm())

    expect(within(purchaseForm()).getByText('Failed to supplies.history.logPurchaseAction. Network Error')).toBeInTheDocument()
    expect(within(purchaseForm()).queryAllByRole('alert')).toEqual([])
  })

  it('a 422 on quantity shows under quantity and no banner', async () => {
    addPurchaseMock.mockRejectedValueOnce(validationError({ quantity: 'Input should be less than or equal to 99999' }))
    openFilled()
    await submitAndSettle(purchaseForm())

    expect(within(purchaseForm()).getByRole('alert')).toHaveTextContent('Input should be less than or equal to 99999')
    expect(banner()).toBeNull()
  })

  it('a 422 on the part number shows under it and no banner', async () => {
    addPurchaseMock.mockRejectedValueOnce(validationError({ part_number: 'String should have at most 60 characters' }))
    openFilled()
    await submitAndSettle(purchaseForm())

    expect(within(purchaseForm()).queryByText('String should have at most 60 characters')).toBeInTheDocument()
    expect(banner()).toBeNull()
  })

  it('a 422 on the date shows under the date and no banner', async () => {
    addPurchaseMock.mockRejectedValueOnce(validationError({ date: 'Input should be a valid date' }))
    openFilled()
    await submitAndSettle(purchaseForm())

    expect(within(purchaseForm()).queryByText('Input should be a valid date')).toBeInTheDocument()
    expect(banner()).toBeNull()
  })

  it('an emptied date says so under the date instead of blocking the save silently', async () => {
    openFilled()
    fireEvent.change(document.getElementById('purchase-date')!, { target: { value: '' } })
    await submitAndSettle(purchaseForm())

    expect(within(purchaseForm()).getByRole('alert')).toHaveTextContent('required')
    expect(addPurchaseMock).not.toHaveBeenCalled()
  })

  it('a 422 on the supplier shows under the supplier and no banner', async () => {
    addPurchaseMock.mockRejectedValueOnce(validationError({ supplier_id: 'Input should be a valid integer' }))
    openFilled()
    await submitAndSettle(purchaseForm())

    expect(within(purchaseForm()).queryByText('Input should be a valid integer')).toBeInTheDocument()
    expect(banner()).toBeNull()
  })

  // Named controls that aren't payload fields go here. None today: the receipt
  // picker is uploaded separately and carries no name.
  const UI_ONLY: string[] = []

  // Guard for knownFields drift and silent fields: a 422 on any field the form
  // registers has to show under that field. Mutants: drop a name from
  // knownFields (it banners), or drop a field's FormError (it goes silent).
  it('guard: a 422 on each field shows under it', async () => {
    openFilled()
    const names = registeredFieldNames(purchaseForm(), UI_ONLY)
    // The fields that drifted or went silent before have to be in the sweep, or it proves nothing.
    expect(names).toEqual(expect.arrayContaining(['date', 'quantity', 'total_cost', 'supplier_id', 'part_number']))

    const wrong: string[] = []
    for (const name of names) {
      const got = await whereA422Lands(purchaseForm(), addPurchaseMock, name, `bad ${name}`, banner)
      if (got !== 'field') wrong.push(`${name}: ${got}`)
    }
    expect(wrong).toEqual([])
  })

  it("says a server bound in the supply's own unit", async () => {
    // The cap is in litres: 1e12 L / 0.946352946 L per qt = 1056688209432.59 qt.
    render(<SupplyHistoryModal supply={{ ...mockSupply, volume_unit: 'qt_us' }} onClose={vi.fn()} initialForm="purchase" />)
    fireEvent.change(document.getElementById('purchase-quantity')!, { target: { value: '2' } })
    expect(await boundReads(purchaseForm(), addPurchaseMock, 'quantity', 1e12, 'Must be at most 1,056,688,209,432.59 qt')).toBe(true)
  })
})

describe('SupplyHistoryModal: a rejected adjustment', () => {
  const adjustmentForm = (): HTMLFormElement => logForm('supplies.history.logAdjustment')
  const banner = (): HTMLElement | null =>
    within(adjustmentForm()).queryByText(/^Failed to supplies\.history\.logAdjustmentAction\./)
  const openFilled = (): void => {
    render(<SupplyHistoryModal supply={mockSupply} onClose={vi.fn()} initialForm="adjustment" />)
    fireEvent.change(document.getElementById('adjustment-quantity')!, { target: { value: '1' } })
  }

  it('a non-422 failure shows the banner and no field error', async () => {
    addAdjustmentMock.mockRejectedValueOnce(new Error('Network Error'))
    openFilled()
    await submitAndSettle(adjustmentForm())

    expect(within(adjustmentForm()).getByText('Failed to supplies.history.logAdjustmentAction. Network Error')).toBeInTheDocument()
    expect(within(adjustmentForm()).queryAllByRole('alert')).toEqual([])
  })

  it('a 422 on quantity shows under quantity and no banner', async () => {
    addAdjustmentMock.mockRejectedValueOnce(validationError({ quantity: 'Not enough on hand' }))
    openFilled()
    await submitAndSettle(adjustmentForm())

    expect(within(adjustmentForm()).getByRole('alert')).toHaveTextContent('Not enough on hand')
    expect(banner()).toBeNull()
  })

  // Named controls that aren't payload fields go here. None today.
  const UI_ONLY: string[] = []

  // Guard for knownFields drift: quantity is the form's only field today, so
  // this catches the next one added without an error slot. Mutant: drop
  // quantity from knownFields and it banners.
  it('guard: a 422 on each field shows under it', async () => {
    openFilled()
    const names = registeredFieldNames(adjustmentForm(), UI_ONLY)
    expect(names).toEqual(expect.arrayContaining(['quantity']))

    const wrong: string[] = []
    for (const name of names) {
      const got = await whereA422Lands(adjustmentForm(), addAdjustmentMock, name, `bad ${name}`, banner)
      if (got !== 'field') wrong.push(`${name}: ${got}`)
    }
    expect(wrong).toEqual([])
  })

  it("says a server bound in the supply's own unit", async () => {
    render(<SupplyHistoryModal supply={{ ...mockSupply, volume_unit: 'qt_us' }} onClose={vi.fn()} initialForm="adjustment" />)
    fireEvent.change(document.getElementById('adjustment-quantity')!, { target: { value: '1' } })
    expect(await boundReads(adjustmentForm(), addAdjustmentMock, 'quantity', 1e12, 'Must be at most 1,056,688,209,432.59 qt')).toBe(true)
  })
})
