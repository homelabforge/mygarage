import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useNavigate } from 'react-router-dom'
import { render, screen, fireEvent, waitFor } from '../../__tests__/test-utils'
import type { InsurancePolicy } from '../../types/insurance'

// A ?policy= link (a search hit, a calendar renewal) has to land on its card,
// the first time and every time the param changes while the page is open.

vi.mock('../../services/api', () => ({ default: { get: vi.fn() } }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US', formatCurrency: vi.fn() }),
}))
vi.mock('../../hooks/useDateLocale', () => ({ useDateLocale: () => undefined }))
vi.mock('../../hooks/useInsuranceProfile', () => ({
  useInsuranceProfile: () => ({ country: null, policyTypes: [], coverageKeys: [], noClaims: null }),
}))
const useInsurancePoliciesMock = vi.fn()
vi.mock('@/hooks/queries/useInsuranceRecords', () => ({
  useInsurancePolicies: (status: string) => useInsurancePoliciesMock(status),
  useDeleteInsurancePolicy: () => ({ mutate: vi.fn(), isPending: false, variables: undefined }),
}))

import Insurance from '../Insurance'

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
const OLDER = policy(11, 'Older Co', 'expired')

function Jump(): React.JSX.Element {
  const navigate = useNavigate()
  return (
    <>
      <button type="button" onClick={() => navigate('/insurance?policy=11')}>jump-11</button>
      <button type="button" onClick={() => navigate('/insurance?policy=5')}>jump-5</button>
    </>
  )
}

/** The card wrapper that holds this provider's name. */
function cardOf(provider: string): HTMLElement {
  const card = screen.getByText(provider).closest<HTMLElement>('[tabindex="-1"]')
  if (!card) throw new Error(`no focusable card around ${provider}`)
  return card
}

let scrolled: Element[] = []

beforeEach(() => {
  useInsurancePoliciesMock.mockReset()
  useInsurancePoliciesMock.mockImplementation((status: string) => ({
    data: status === 'all' ? [ACTIVE, EXPIRED, OLDER] : [ACTIVE],
    isLoading: false,
    error: null,
  }))
  scrolled = []
  // jsdom has no scrollIntoView.
  Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
    scrolled.push(this)
  })
})

afterEach(() => {
  window.history.pushState({}, '', '/')
})

const historyButton = (): HTMLElement =>
  screen.getByRole('button', { name: /insurancePolicies\.(show|hide)History/ })

describe('Insurance: a linked policy', () => {
  it('opens an expired link with history on, scrolled to and focused, and follows the param', async () => {
    window.history.pushState({}, '', '/insurance?policy=9')
    render(
      <>
        <Insurance />
        <Jump />
      </>,
    )

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Expired Co')))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'true')
    expect(scrolled).toEqual([cardOf('Expired Co')])
    expect(cardOf('Expired Co')).toHaveAttribute('aria-current', 'true')

    // History off by hand, then another expired link while the page is open.
    fireEvent.click(historyButton())
    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(screen.getByRole('button', { name: 'jump-11' }))

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Older Co')))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'true')
    expect(scrolled.at(-1)).toBe(cardOf('Older Co'))
    expect(cardOf('Older Co')).toHaveAttribute('aria-current', 'true')
    expect(cardOf('Expired Co')).not.toHaveAttribute('aria-current')

    fireEvent.click(screen.getByRole('button', { name: 'jump-5' }))
    await waitFor(() => expect(document.activeElement).toBe(cardOf('Active Co')))
    expect(scrolled.at(-1)).toBe(cardOf('Active Co'))
    expect(scrolled).toHaveLength(3)
  })

  it('a current policy\'s link leaves history off', async () => {
    window.history.pushState({}, '', '/insurance?policy=5')
    render(<Insurance />)

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Active Co')))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
    expect(useInsurancePoliciesMock).not.toHaveBeenCalledWith('all')
  })

  it('once the link is shown, turning history off keeps it off', async () => {
    window.history.pushState({}, '', '/insurance?policy=9')
    render(<Insurance />)
    await waitFor(() => expect(document.activeElement).toBe(cardOf('Expired Co')))

    fireEvent.click(historyButton())

    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByText('Expired Co')).toBeNull()
  })
})
