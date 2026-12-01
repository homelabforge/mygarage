import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { render, screen, fireEvent, waitFor, act } from '../../__tests__/test-utils'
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
// Each status starts cold like a real useQuery: loading with no data, the
// answer a tick later, and cached after that. `refetch` answers again a tick
// later with a newer dataUpdatedAt, like the real one.
const useInsurancePoliciesMock = vi.fn()
const refetches: string[] = []
function useFakePolicies(status: string): unknown {
  useInsurancePoliciesMock(status)
  const [landedAt, setLandedAt] = useState<Record<string, number>>({})
  const land = (): void => setLandedAt((done) => ({ ...done, [status]: Date.now() }))
  useEffect(() => {
    if (landedAt[status] !== undefined) return
    const id = setTimeout(land, 0)
    return () => clearTimeout(id)
  }, [status]) // eslint-disable-line react-hooks/exhaustive-deps
  if (landedAt[status] === undefined) return { data: undefined, isLoading: true, error: null }
  const refetch = async (): Promise<void> => {
    refetches.push(status)
    await new Promise((resolve) => setTimeout(resolve, 0))
    land()
  }
  return { ...answers[status], dataUpdatedAt: landedAt[status], isFetching: false, refetch }
}
vi.mock('@/hooks/queries/useInsuranceRecords', () => ({
  useInsurancePolicies: (status: string) => useFakePolicies(status),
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
      <button type="button" onClick={() => navigate('/insurance')}>bare</button>
      <button type="button" onClick={() => navigate(-1)}>back</button>
    </>
  )
}

/** The board's wrapper around this provider's card. */
function cardOf(provider: string): HTMLElement {
  const card = screen.getByText(provider).closest('article')?.parentElement
  if (!card) throw new Error(`no card around ${provider}`)
  return card
}

type Answer = { data: InsurancePolicy[] | undefined; isLoading: boolean; error: unknown }
let answers: Record<string, Answer> = {}
let scrolled: Element[] = []

beforeEach(() => {
  useInsurancePoliciesMock.mockReset()
  refetches.length = 0
  answers = {
    current: { data: [ACTIVE], isLoading: false, error: null },
    all: { data: [ACTIVE, EXPIRED, OLDER], isLoading: false, error: null },
  }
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

  it('a list that failed to load doesn\'t flip history on', async () => {
    answers.current = { data: undefined, isLoading: false, error: new Error('boom') }
    window.history.pushState({}, '', '/insurance?policy=9')
    render(<Insurance />)

    await screen.findByText(/insuranceList\.loadAction/)
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
    })
    expect(useInsurancePoliciesMock).not.toHaveBeenCalledWith('all')
  })

  it('only the linked card takes focus', async () => {
    window.history.pushState({}, '', '/insurance?policy=5')
    render(<Insurance />)
    await waitFor(() => expect(document.activeElement).toBe(cardOf('Active Co')))
    expect(cardOf('Active Co')).toHaveAttribute('tabindex', '-1')

    fireEvent.click(historyButton())

    expect(await screen.findByText('Expired Co')).toBeInTheDocument()
    expect(cardOf('Expired Co')).not.toHaveAttribute('tabindex')
  })

  it('once the link is shown, turning history off keeps it off', async () => {
    window.history.pushState({}, '', '/insurance?policy=9')
    render(<Insurance />)
    await waitFor(() => expect(document.activeElement).toBe(cardOf('Expired Co')))

    fireEvent.click(historyButton())

    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByText('Expired Co')).toBeNull()
  })

  it('Back to an expired link after a bare visit opens history and lands again', async () => {
    window.history.pushState({}, '', '/insurance?policy=9')
    render(
      <>
        <Insurance />
        <Jump />
      </>,
    )
    await waitFor(() => expect(document.activeElement).toBe(cardOf('Expired Co')))

    fireEvent.click(screen.getByRole('button', { name: 'bare' }))
    fireEvent.click(historyButton())
    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
    ;(document.activeElement as HTMLElement | null)?.blur()
    fireEvent.click(screen.getByRole('button', { name: 'back' }))

    await waitFor(() => expect(document.activeElement).toBe(cardOf('Expired Co')))
    expect(historyButton()).toHaveAttribute('aria-pressed', 'true')
    expect(scrolled).toHaveLength(2)
  })

  it('history that failed to load for an expired link can still be turned off', async () => {
    answers.all = { data: undefined, isLoading: false, error: new Error('boom') }
    window.history.pushState({}, '', '/insurance?policy=9')
    render(<Insurance />)
    // The toggle stays on the page while history can't load, so there's a way back.
    await screen.findByText(/insuranceList\.loadAction/)
    expect(historyButton()).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(historyButton())
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
    })

    expect(historyButton()).toHaveAttribute('aria-pressed', 'false')
  })
})
