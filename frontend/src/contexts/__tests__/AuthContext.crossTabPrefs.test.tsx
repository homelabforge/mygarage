/**
 * A preference saved while signed in pings the browser's other open tabs
 * through localStorage, and each signed-in tab reloads its user, so Number
 * Format and the rest show up everywhere without a page reload. jsdom never
 * fires `storage` in the window that wrote it, so each test plays the other
 * tab's event by hand.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useLayoutEffect, useState, type ReactElement } from 'react'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { useForm } from 'react-hook-form'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import NumberInput, { registerDecimal } from '@/components/ui/NumberInput'
import ProtectedRoute from '@/components/ProtectedRoute'
import { useCurrencyDigits } from '@/hooks/useCurrencyDigits'
import { useDecimalSeparatorSync } from '@/hooks/useDecimalSeparatorSync'
import { AuthProvider, useAuth } from '../AuthContext'

vi.mock('../../services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
  setCSRFToken: vi.fn(),
  getCSRFToken: vi.fn(),
  clearCSRFToken: vi.fn(),
  setApiAuthMode: vi.fn(),
  setAuthStaleHandler: vi.fn(),
  AUTH_READ: Symbol('authRead'),
  SESSION_WRITE_TIMEOUT_MS: 15_000,
  expireSession: vi.fn(),
}))

// Whether the service worker keeps account data. A held answer keeps a claim
// out, so a test can catch the moment between a mode change and the user it drops.
vi.mock('../../utils/swCapability', () => ({ controllerKeepsNoAccountData: vi.fn() }))

// The global mock's i18n has no emit, and the decimal mark sync announces a
// change through it. This t never changes. The real one hands out a new t on
// every languageChanged; the settings tab tests cover what that reruns.
vi.mock('react-i18next', () => {
  const t = (key: string): string => key
  const i18n = { language: 'en', emit: () => true, changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

import api from '../../services/api'
import { controllerKeepsNoAccountData } from '../../utils/swCapability'

const mockedApi = vi.mocked(api)
const claims = vi.mocked(controllerKeepsNoAccountData)

// The key a signed-in save writes in the other tab.
const PING = 'mygarage:personal-prefs-saved'
const ALICE = { id: 1, username: 'alice', is_admin: false, currency_code: 'USD', decimal_separator: null as string | null }

// What /auth/me answers right now; null is a dead cookie (401).
let me: typeof ALICE | null = null

function serve(mode: string): void {
  mockedApi.get.mockImplementation((url: string) => {
    if (url === '/settings/public') {
      return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: mode }] } })
    }
    if (url === '/auth/me') {
      return me === null ? Promise.reject({ response: { status: 401 } }) : Promise.resolve({ data: me })
    }
    return Promise.resolve({ data: {} })
  })
}

const reads = (url: string): number => mockedApi.get.mock.calls.filter(([u]) => u === url).length

/** Another tab writes localStorage, and this one hears it the way a browser tells it. */
function otherTab(key: string, newValue: string | null): void {
  act(() => {
    if (newValue === null) localStorage.removeItem(key)
    else localStorage.setItem(key, newValue)
    window.dispatchEvent(new StorageEvent('storage', { key, newValue, storageArea: localStorage }))
  })
}

async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

// Every committed render's loading, so a spinner moment shows up. A layout
// effect, so it's written in the same commit the screen changes in.
let loadingSeen: boolean[] = []

function Probe(): ReactElement {
  const { user, loading, refreshUser } = useAuth()
  useLayoutEffect(() => {
    loadingSeen.push(loading)
  })
  return (
    <>
      <span data-testid="state">{`${loading}|${user?.id ?? 'nobody'}|${user?.decimal_separator ?? 'null'}`}</span>
      <button type="button" onClick={() => void refreshUser()}>Reload</button>
    </>
  )
}

const state = (): string | null => screen.getByTestId('state').textContent

let mounts = 0

/** A page with something half typed, under the real route gate. */
function OpenPage(): ReactElement {
  const { user } = useAuth()
  const [note, setNote] = useState('')
  useLayoutEffect(() => {
    mounts += 1
  }, [])
  return (
    <>
      <label htmlFor="note">Note</label>
      <input id="note" value={note} onChange={(event) => setNote(event.target.value)} />
      <output aria-label="Mark">{user?.decimal_separator ?? 'null'}</output>
    </>
  )
}

function renderApp(): void {
  renderWithQueryClient(
    <AuthProvider>
      <Probe />
      <MemoryRouter>
        <Routes>
          <Route element={<ProtectedRoute />}>
            <Route path="/" element={<OpenPage />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  )
}

const onSubmit = vi.fn()

/** The decimal mark sync App runs, beside an open money box. */
function MoneyPage(): ReactElement {
  useDecimalSeparatorSync()
  const moneyDigits = useCurrencyDigits()
  const { register, handleSubmit } = useForm<{ cost?: number }>({ defaultValues: { cost: 92.7 } })
  return (
    <form onSubmit={handleSubmit((values) => onSubmit(values))}>
      <label htmlFor="cost">Cost</label>
      <NumberInput id="cost" {...registerDecimal(register, 'cost', { minFractionDigits: moneyDigits })} />
      <button type="submit">Save</button>
    </form>
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  me = { ...ALICE }
  loadingSeen = []
  mounts = 0
  claims.mockResolvedValue(true)
})

afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
})

describe('AuthContext follows a preference saved in another tab', () => {
  it("a ping reloads the user, and useAuth shows the other tab's Number Format", async () => {
    serve('local')
    renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|1|null'))
    const before = reads('/auth/me')

    me = { ...ALICE, decimal_separator: 'comma' }
    otherTab(PING, '1766700000000')

    await waitFor(() => expect(state()).toBe('false|1|comma'))
    expect(reads('/auth/me')).toBe(before + 1)
  })

  it('the reload keeps loading false, so an open page stays mounted with its typed text', async () => {
    serve('local')
    renderApp()
    const note = await screen.findByLabelText('Note')
    await userEvent.type(note, 'half done')
    expect(mounts).toBe(1)
    loadingSeen = []

    me = { ...ALICE, decimal_separator: 'comma' }
    otherTab(PING, '1766700000000')

    await waitFor(() => expect(screen.getByLabelText('Mark')).toHaveTextContent('comma'))
    expect(screen.getByLabelText('Note')).toBe(note)
    expect(note).toHaveValue('half done')
    expect(mounts).toBe(1)
    expect(loadingSeen.length).toBeGreaterThan(0)
    expect(loadingSeen).not.toContain(true)
  })

  // Regression guard: nobody's signed in, so there's no user to reload.
  it('a ping while signed out asks the server nothing', async () => {
    me = null
    serve('local')
    renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|nobody|null'))
    const settings = reads('/settings/public')
    const meReads = reads('/auth/me')

    otherTab(PING, '1766700000000')
    await settle()

    expect(reads('/auth/me')).toBe(meReads)
    expect(reads('/settings/public')).toBe(settings)
  })

  // Regression guard: with sign-in off the browser copy syncs through its own key.
  it('a ping with sign-in off asks the server nothing', async () => {
    serve('none')
    renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|nobody|null'))
    const settings = reads('/settings/public')

    otherTab(PING, '1766700000000')
    await settle()

    expect(reads('/auth/me')).toBe(0)
    expect(reads('/settings/public')).toBe(settings)
  })

  // Regression guard: sign-in just got turned off and the user is still up while
  // the reload drops it. A ping then would only send a second load after it.
  it('a ping while a switch to sign-in off is still dropping the user asks the server nothing more', async () => {
    serve('local')
    renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|1|null'))
    let finishClaim: (keeps: boolean) => void = () => {}
    claims.mockImplementation(
      () =>
        new Promise<boolean>((resolve) => {
          finishClaim = resolve
        }),
    )
    const claimsBefore = claims.mock.calls.length
    serve('none')

    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    await waitFor(() => expect(claims.mock.calls.length).toBe(claimsBefore + 1))
    expect(state()).toBe('false|1|null')
    const settings = reads('/settings/public')

    otherTab(PING, '1766700000000')
    await settle()

    expect(reads('/settings/public')).toBe(settings)
    await act(async () => finishClaim(true))
    await waitFor(() => expect(state()).toBe('false|nobody|null'))
  })

  // Regression guard: only the ping's own key, and only a write of it.
  it("another key's change, or the ping key's removal, reloads nothing", async () => {
    serve('local')
    renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|1|null'))
    const settings = reads('/settings/public')
    const meReads = reads('/auth/me')

    otherTab('decimal_separator', 'comma')
    otherTab(PING, null)
    await settle()

    expect(reads('/auth/me')).toBe(meReads)
    expect(reads('/settings/public')).toBe(settings)
  })

  // Regression guard: the ping lives in localStorage. A frame writing the same key
  // to sessionStorage isn't another tab's save.
  it('the ping key changing in sessionStorage reloads nothing', async () => {
    serve('local')
    renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|1|null'))
    const settings = reads('/settings/public')
    const meReads = reads('/auth/me')

    act(() => {
      sessionStorage.setItem(PING, '1766700000000-1')
      window.dispatchEvent(
        new StorageEvent('storage', { key: PING, newValue: '1766700000000-1', storageArea: sessionStorage }),
      )
    })
    await settle()

    expect(reads('/auth/me')).toBe(meReads)
    expect(reads('/settings/public')).toBe(settings)
  })

  // Regression guard: a provider that's gone stops listening.
  it('after unmounting, a ping reloads nothing', async () => {
    serve('local')
    const { unmount } = renderWithQueryClient(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(state()).toBe('false|1|null'))
    const settings = reads('/settings/public')
    unmount()

    otherTab(PING, '1766700000000')
    await settle()

    expect(reads('/settings/public')).toBe(settings)
  })

  it("an open money box showing 92.70 reads 92,70 once a ping brings the other tab's comma, and still saves 92.7", async () => {
    serve('local')
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
        <MoneyPage />
      </AuthProvider>,
    )
    await waitFor(() => expect(state()).toBe('false|1|null'))
    expect(screen.getByLabelText('Cost')).toHaveValue('92.70')

    me = { ...ALICE, decimal_separator: 'comma' }
    otherTab(PING, '1766700000000')

    await waitFor(() => expect(screen.getByLabelText('Cost')).toHaveValue('92,70'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenCalledWith({ cost: 92.7 })
  })
})
