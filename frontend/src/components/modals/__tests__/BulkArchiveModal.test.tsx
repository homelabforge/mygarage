import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import { render } from '../../../__tests__/test-utils'

const post = vi.fn().mockResolvedValue({ data: {} })
vi.mock('@/services/api', () => ({ default: { post: (...a: unknown[]) => post(...a) } }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

import { toast } from 'sonner'
import BulkArchiveModal from '../BulkArchiveModal'

const PROPS = {
  isOpen: true,
  vins: ['VIN00000000000001', 'VIN00000000000002'],
  onClose: vi.fn(),
  onConfirm: vi.fn(),
}

beforeEach(() => vi.clearAllMocks())

describe('BulkArchiveModal', () => {
  it('archives as VISIBLE by default, matching the single-vehicle flow', async () => {
    // VehicleRemoveModal defaults visible to true and the backend's
    // VehicleArchiveRequest declares visible=True. Defaulting to false here
    // meant archiving one sold car left it on the dashboard while bulk-archiving
    // three made them vanish: same action, opposite result, decided only by
    // which entry point the user happened to use.
    render(<BulkArchiveModal {...PROPS} />)

    fireEvent.click(screen.getByRole('button', { name: /archive/i }))

    await waitFor(() => expect(post).toHaveBeenCalled())
    for (const call of post.mock.calls) {
      expect((call[1] as { visible?: boolean }).visible).toBe(true)
    }
  })

  it('is still VISIBLE by default after a cancel and reopen', async () => {
    // resetForm put visible back to false, so only the first bulk archive of a
    // session got the default the test above pins.
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: 'common:cancel' }))
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))

    await waitFor(() => expect(post).toHaveBeenCalled())
    expect((post.mock.calls[0][1] as { visible?: boolean }).visible).toBe(true)
  })

  // money-fits: the API takes a sale price from 0 to MONEY_MAX
  // (9,999,999,999.99). The field is optional; blank posts null.
  it.each([
    ['10000000000', 'common:validation.amount.tooLarge'],
    ['-5', 'common:validation.amount.negative'],
    ['abc', 'common:validation.amount.invalid'],
  ])('refuses a sale price of %s on the field and posts nothing', async (typed, message) => {
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.change(screen.getByLabelText(/modal\.salePrice/), { target: { value: typed } })
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))

    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(post).not.toHaveBeenCalled()
  })

  it('the sale price error clears when the price is edited', async () => {
    render(<BulkArchiveModal {...PROPS} />)
    const price = screen.getByLabelText(/modal\.salePrice/)
    fireEvent.change(price, { target: { value: '-5' } })
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))
    expect(await screen.findByText('common:validation.amount.negative')).toBeInTheDocument()

    fireEvent.change(price, { target: { value: '25000' } })
    expect(screen.queryByText('common:validation.amount.negative')).not.toBeInTheDocument()
    expect(price).not.toHaveAttribute('aria-invalid')
    expect(post).not.toHaveBeenCalled()
  })

  const refuse = (status: number, data: unknown): unknown => ({
    isAxiosError: true,
    message: `Request failed with status code ${status}`,
    response: { status, data },
  })

  it("a rate-limited archive says to wait in the user's language, not the limiter's English", async () => {
    post.mockRejectedValueOnce(
      refuse(429, {
        error: 'Rate limit exceeded: 200 per 1 minute',
        detail: 'Too many requests. Try again later.',
        code: 'rate_limited',
      }),
    )
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Too many requests. Please wait and try again.'))
  })

  it.each([
    ['a dropped connection', { isAxiosError: true, message: 'Network Error', code: 'ERR_NETWORK' }],
    ['a client timeout', { isAxiosError: true, message: 'timeout of 30000ms exceeded', code: 'ECONNABORTED' }],
    ['a plain error', new Error('boom')],
  ])("an archive with no server answer (%s) says it failed, not the client's English", async (_, error) => {
    post.mockRejectedValueOnce(error)
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('modal.failedToArchive'))
  })

  it("a refused archive still shows the backend's own reason, or its own fallback", async () => {
    post.mockRejectedValueOnce(refuse(404, { detail: 'Vehicle not found' }))
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Vehicle not found'))

    post.mockRejectedValueOnce(refuse(500, {}))
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))
    await waitFor(() => expect(toast.error).toHaveBeenLastCalledWith('modal.failedToArchive'))
  })

  it('posts a typed sale price as a number', async () => {
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.change(screen.getByLabelText(/modal\.salePrice/), { target: { value: '25000' } })
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))
    await waitFor(() => expect(post).toHaveBeenCalled())
    expect((post.mock.calls[0][1] as { sale_price: unknown }).sale_price).toBe(25000)
  })

  it('posts no sale price or date once the reason hides them', async () => {
    // What was typed under Sold stays in state after a switch to Totaled. The
    // check skipped the hidden field but the post still sent it, so -5 was a 422.
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.change(screen.getByLabelText(/modal\.salePrice/), { target: { value: '-5' } })
    fireEvent.change(document.querySelector('input[type="date"]')!, { target: { value: '2026-01-15' } })
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Totaled' } })
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    const body = post.mock.calls[0][1] as { reason: unknown; sale_price: unknown; sale_date: unknown }
    expect(body.reason).toBe('Totaled')
    expect(body.sale_price).toBeNull()
    expect(body.sale_date).toBeNull()
    expect(screen.queryByText('common:validation.amount.negative')).not.toBeInTheDocument()
  })

  it('renders over a translucent backdrop, not an opaque one', () => {
    // bg-opacity-50 was removed in Tailwind v4 and this project is on v4, so it
    // emitted no CSS at all and bg-black painted a solid sheet over the page.
    render(<BulkArchiveModal {...PROPS} />)
    const backdrop = screen.getByRole('dialog').parentElement

    expect(backdrop?.className).toContain('bg-black/50')
    expect(backdrop?.className).not.toContain('bg-opacity-')
  })
})

describe('BulkArchiveModal as a dialog', () => {
  let root: HTMLElement
  beforeEach(() => {
    root = document.body.appendChild(document.createElement('div'))
    root.id = 'root'
  })
  afterEach(() => root.remove())

  it('is a named dialog outside #root', () => {
    render(<BulkArchiveModal {...PROPS} />, { container: root })
    const dialog = screen.getByRole('dialog', { name: 'modal.bulkArchiveTitle' })
    expect(root.contains(dialog)).toBe(false)
  })
})

// #332 F-4: a reason without a sale hides the price while its text stays in the
// dialog. A Number format switch while it's hidden must not bring 1.250 back
// reading as 1250.
describe('BulkArchiveModal: the sale price hidden through a Number format switch', () => {
  afterEach(() => {
    act(() => {
      setActiveDecimalSeparator(null)
    })
  })

  it('comes back in the new notation and posts the same number', async () => {
    render(<BulkArchiveModal {...PROPS} />)
    fireEvent.change(screen.getByLabelText(/modal\.salePrice/), { target: { value: '1.250' } })
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Totaled' } })
    expect(screen.queryByLabelText(/modal\.salePrice/)).not.toBeInTheDocument()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Sold' } })

    expect(screen.getByLabelText(/modal\.salePrice/)).toHaveValue('1,250')
    fireEvent.click(screen.getByRole('button', { name: /archive/i }))
    await waitFor(() => expect(post).toHaveBeenCalled())
    expect((post.mock.calls[0][1] as { sale_price: unknown }).sale_price).toBe(1.25)
  })
})
