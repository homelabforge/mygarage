import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { fireEvent } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import api from '../../services/api'
import type { InsurancePolicy } from '../../types/insurance'

// A search hit for a policy made or renewed in another session, opened while
// this tab still holds lists cached before it existed. The real query hook,
// a cache as fresh as the app keeps it.

vi.mock('../../services/api', () => ({ default: { get: vi.fn() } }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US', formatCurrency: vi.fn() }),
}))
vi.mock('../../hooks/useDateLocale', () => ({ useDateLocale: () => undefined }))
vi.mock('../../hooks/useInsuranceProfile', () => ({
  useInsuranceProfile: () => ({ country: null, policyTypes: [], coverageKeys: [], noClaims: null }),
}))

import Insurance from '../Insurance'

const getMock = api.get as unknown as ReturnType<typeof vi.fn>

function policy(id: number, provider: string, status: InsurancePolicy['status']): InsurancePolicy {
  return {
    id,
    provider,
    policy_number: `P-${id}`,
    start_date: '2025-01-01',
    end_date: status === 'expired' ? '2025-07-01' : '2027-01-01',
    premium_amount: '600.00',
    premium_frequency: 'Semi-Annual',
    notes: null,
    status,
    previous_policy_id: null,
    has_successor: false,
    created_by_user_id: 1,
    created_at: null,
    fields: [],
    vehicles: [],
    other_vehicle_count: 0,
    can_edit: true,
  }
}

const ACTIVE = policy(5, 'Active Co', 'active')
const EXPIRED = policy(9, 'Expired Co', 'expired')
const RENEWED = policy(21, 'Renewed Co', 'active')

function cardOf(provider: string): HTMLElement {
  const card = screen.getByText(provider).closest('article')?.parentElement
  if (!card) throw new Error(`no card around ${provider}`)
  return card
}

beforeEach(() => {
  getMock.mockReset()
  Element.prototype.scrollIntoView = vi.fn()
})

describe('Insurance: a link newer than the cached lists', () => {
  it('asks the server again and lands on the card, history still off', async () => {
    // The app's staleTime: lists fetched a moment ago aren't refetched on mount.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } })
    client.setQueryData(['insurance', 'policies', 'current'], [ACTIVE])
    client.setQueryData(['insurance', 'policies', 'all'], [ACTIVE, EXPIRED])
    await new Promise((resolve) => setTimeout(resolve, 5))
    getMock.mockImplementation(async (_url: string, config?: { params?: { status?: string } }) => ({
      data: config?.params?.status === 'all' ? [ACTIVE, EXPIRED, RENEWED] : [ACTIVE, RENEWED],
    }))

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/insurance?policy=21']}>
          <ConfirmProvider>
            <Routes>
              <Route path="/insurance" element={<Insurance />} />
            </Routes>
          </ConfirmProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Renewed Co')))
    expect(screen.getByRole('button', { name: /insurancePolicies\.(show|hide)History/ })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
    expect(getMock.mock.calls.map(([, config]) => config?.params?.status)).toEqual(['current'])
  })
})

const FORMER = policy(30, 'Former Co', 'active')
const FORMER_NOW = { ...FORMER, status: 'expired' as const, end_date: '2026-11-01' }

/** The app's cache, fetched a moment ago: nothing is refetched on mount by itself. */
async function warmClient(current: InsurancePolicy[], all: InsurancePolicy[]): Promise<QueryClient> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } })
  client.setQueryData(['insurance', 'policies', 'current'], current)
  client.setQueryData(['insurance', 'policies', 'all'], all)
  await new Promise((resolve) => setTimeout(resolve, 5))
  return client
}

function serverNow(current: InsurancePolicy[], all: InsurancePolicy[]): void {
  getMock.mockImplementation(async (_url: string, config?: { params?: { status?: string } }) => ({
    data: config?.params?.status === 'all' ? all : current,
  }))
}

function JumpTo({ id }: { id: number }): React.JSX.Element {
  const navigate = useNavigate()
  return <button type="button" onClick={() => navigate(`/insurance?policy=${id}`)}>{`jump-${id}`}</button>
}

function renderAt(client: QueryClient, url: string): void {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <ConfirmProvider>
          <Routes>
            <Route
              path="/insurance"
              element={
                <>
                  <Insurance />
                  <JumpTo id={5} />
                </>
              }
            />
          </Routes>
        </ConfirmProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const historyButton = (): HTMLElement =>
  screen.getByRole('button', { name: /insurancePolicies\.(show|hide)History/ })
const statuses = (): unknown[] => getMock.mock.calls.map(([, config]) => config?.params?.status)

describe('Insurance: a link resolved against fresh lists', () => {
  it('a policy that was current when cached and has expired since opens history and lands', async () => {
    const client = await warmClient([ACTIVE, FORMER], [ACTIVE, FORMER])
    serverNow([ACTIVE], [ACTIVE, FORMER_NOW])

    renderAt(client, '/insurance?policy=30')

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Former Co')))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'true')
    expect(statuses()).toContain('current')
    expect(statuses()).toContain('all')
  })

  it("a policy you can't see anywhere doesn't open history", async () => {
    const client = await warmClient([ACTIVE], [ACTIVE, EXPIRED])
    serverNow([ACTIVE], [ACTIVE, EXPIRED])

    renderAt(client, '/insurance?policy=404')

    // The full list was asked, and said no.
    await waitFor(() => expect(statuses()).toContain('all'))
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByText('Expired Co')).toBeNull()
  })

  it("a link to a current policy after an expired one doesn't keep the history the first one opened", async () => {
    const client = await warmClient([ACTIVE], [ACTIVE, EXPIRED])
    serverNow([ACTIVE], [ACTIVE, EXPIRED])

    renderAt(client, '/insurance?policy=9')
    await waitFor(() => expect(document.activeElement).toBe(cardOf('Expired Co')))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'jump-5' }))

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Active Co')))
    await waitFor(() => expect(historyButton()).toHaveAttribute('aria-pressed', 'false'))
    expect(screen.queryByText('Expired Co')).toBeNull()
  })
})
