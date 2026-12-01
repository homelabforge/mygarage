import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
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
