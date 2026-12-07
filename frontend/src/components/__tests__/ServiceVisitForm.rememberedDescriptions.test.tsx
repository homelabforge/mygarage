/**
 * The form fetches what the household typed before and hands each line its
 * category's list (#320). Nothing outlives the form: a reopen whose fetch
 * fails or hangs offers the built-ins only, never the last list from memory,
 * so a share taken away while the tab was open can't come back from there.
 * The reopens below come straight back, before the closed form's query is
 * even dropped, the way switching from one visit's form to another's does.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { ConfirmProvider } from '../ui/ConfirmDialog'
import { createTestQueryClient } from '../../__tests__/queryClient'
import ServiceVisitForm from '../ServiceVisitForm'

// What GET /service-descriptions answers; every other GET gets an empty object.
const descriptions = vi.hoisted(() => ({ answer: (): Promise<unknown> => Promise.resolve({ data: {} }) }))
type GetConfig = { signal?: AbortSignal } | undefined
const mockedApiGet = vi.fn((url: string, _config?: GetConfig) =>
  url === '/service-descriptions' ? descriptions.answer() : Promise.resolve({ data: { items: [] } })
)

vi.mock('../../services/api', () => ({
  default: {
    get: (url: string, config?: GetConfig) => mockedApiGet(url, config),
    post: vi.fn().mockResolvedValue({ data: {} }),
    put: vi.fn().mockResolvedValue({ data: {} }),
  },
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS, gallonStandard: 'us' })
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
}))
vi.mock('../../hooks/queries/useRecallRecords', () => ({ useRecallRecords: () => ({ data: { recalls: [] } }) }))
vi.mock('../../hooks/queries/useWarrantyRecords', () => ({ useWarrantyRecords: () => ({ data: [] }) }))
vi.mock('../VendorSearch', () => ({ default: () => <div data-testid="vendor-search" /> }))
vi.mock('../ServiceVisitAttachmentUpload', () => ({ default: () => <div /> }))
vi.mock('../ServiceVisitAttachmentList', () => ({ default: () => <div /> }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const OIL = 'lineItemEditor.misc.suggestions.oilChange'
const ROTATION = 'lineItemEditor.misc.suggestions.tireRotation'
const FULL_DETAIL = 'lineItemEditor.misc.suggestions.fullDetail'

const answering = (data: unknown) => (): Promise<unknown> => Promise.resolve({ data })

/** The form, on a client the test can keep across a close and reopen. */
function openForm(client: QueryClient = createTestQueryClient()): () => void {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <ConfirmProvider>{children}</ConfirmProvider>
      </BrowserRouter>
    </QueryClientProvider>
  )
  const { unmount } = render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />, { wrapper })
  return unmount
}

const box = (): HTMLInputElement =>
  screen.getByLabelText(/lineItemEditor\.misc\.descriptionLabel/) as HTMLInputElement

function pick(category: string): void {
  fireEvent.change(screen.getByDisplayValue(/lineItemEditor\.misc\.selectPlaceholder|Maintenance|Detailing/), {
    target: { value: category },
  })
}

/** Open the line's description list and read it, top to bottom. */
function rows(): string[] {
  fireEvent.focus(box())
  const list = screen.queryByRole('listbox')
  return list ? within(list).getAllByRole('option').map((o) => o.textContent ?? '') : []
}

const fetches = (): number => mockedApiGet.mock.calls.filter(([url]) => url === '/service-descriptions').length

beforeEach(() => {
  vi.clearAllMocks()
  descriptions.answer = answering({})
})

describe('ServiceVisitForm remembered descriptions (#320)', () => {
  it("gives each line its own category's list, above the built-ins", async () => {
    descriptions.answer = answering({ by_category: { Maintenance: ['Valve adjustment'], Detailing: ['Clay bar'] } })
    openForm()
    pick('Maintenance')
    await waitFor(() => expect(rows()[0]).toBe('Valve adjustment'))
    expect(rows()).toContain(OIL)
    expect(rows()).not.toContain('Clay bar')

    pick('Detailing')
    expect(rows().slice(0, 2)).toEqual(['Clay bar', FULL_DETAIL])
  })

  it('only takes a list of text, so an odd answer leaves the built-ins and nothing else', async () => {
    descriptions.answer = answering({ by_category: { Maintenance: ['Valve adjustment', 3, null], Detailing: 'Clay bar' } })
    openForm()
    pick('Maintenance')
    await waitFor(() => expect(rows()[0]).toBe('Valve adjustment'))
    expect(rows()[1]).toBe(OIL)

    pick('Detailing')
    expect(rows()[0]).toBe(FULL_DETAIL)
  })

  it.each([
    ['no by_category', { items: [] }],
    ['a null one', { by_category: null }],
    ['an HTML page', '<html>proxy error</html>'],
  ])('%s reads as nothing remembered', async (_name, data) => {
    descriptions.answer = answering(data)
    openForm()
    pick('Maintenance')
    await waitFor(() => expect(fetches()).toBe(1))
    await waitFor(() => expect(rows()[0]).toBe(OIL))
  })

  it('a reopen whose fetch fails shows the built-ins, not the last list', async () => {
    const client = createTestQueryClient()
    descriptions.answer = answering({ by_category: { Maintenance: ['Valve adjustment'] } })
    const close = openForm(client)
    pick('Maintenance')
    await waitFor(() => expect(rows()[0]).toBe('Valve adjustment'))
    close()

    descriptions.answer = () => Promise.reject(new Error('offline'))
    openForm(client)
    pick('Maintenance')
    await waitFor(() => expect(fetches()).toBe(2))
    const open = () => client.getQueryCache().findAll({ queryKey: ['serviceDescriptions'], type: 'active' })
    await waitFor(() => expect(open().map((query) => query.state.status)).toEqual(['error']))
    expect(rows()[0]).toBe(OIL)
  })

  it('a reopen still waiting on its fetch shows the built-ins, not the last list', async () => {
    const client = createTestQueryClient()
    descriptions.answer = answering({ by_category: { Maintenance: ['Valve adjustment'] } })
    const close = openForm(client)
    pick('Maintenance')
    await waitFor(() => expect(rows()[0]).toBe('Valve adjustment'))
    close()

    descriptions.answer = () => new Promise(() => {})
    openForm(client)
    pick('Maintenance')
    await waitFor(() => expect(fetches()).toBe(2))
    expect(rows()[0]).toBe(OIL)
  })

  it('a closed form leaves no list behind', async () => {
    const client = createTestQueryClient()
    descriptions.answer = answering({ by_category: { Maintenance: ['Valve adjustment'] } })
    const close = openForm(client)
    pick('Maintenance')
    await waitFor(() => expect(rows()[0]).toBe('Valve adjustment'))
    close()
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(client.getQueryCache().findAll({ queryKey: ['serviceDescriptions'] })).toEqual([])
  })

  it('closing with the request still out cancels it', async () => {
    descriptions.answer = () => new Promise(() => {})
    const close = openForm()
    pick('Maintenance')
    await waitFor(() => expect(fetches()).toBe(1))
    const [, first] = mockedApiGet.mock.calls.find(([url]) => url === '/service-descriptions') ?? []
    close()
    await waitFor(() => expect(first?.signal?.aborted).toBe(true))
  })

  it('a list landing while a built-in is highlighted drops the highlight', async () => {
    let land: (value: unknown) => void = () => {}
    descriptions.answer = () => new Promise((resolve) => (land = resolve))
    openForm()
    pick('Maintenance')
    fireEvent.focus(box())
    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    expect(box()).toHaveAttribute('aria-activedescendant', screen.getByRole('option', { name: ROTATION }).id)

    land({ data: { by_category: { Maintenance: ['Valve adjustment'] } } })
    await waitFor(() =>
      expect(within(screen.getByRole('listbox')).getAllByRole('option')[0]).toHaveTextContent('Valve adjustment')
    )
    expect(box()).not.toHaveAttribute('aria-activedescendant')
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(box().value).toBe('')
  })
})
