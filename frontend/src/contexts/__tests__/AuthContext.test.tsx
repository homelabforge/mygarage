import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { useEffect, useState, type ReactElement } from 'react'
import { render, screen, waitFor, act } from '@testing-library/react'
import { onlineManager } from '@tanstack/react-query'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { AuthProvider, useAuth } from '../AuthContext'
import { publicSettingsQuery } from '../../hooks/queries/usePublicSettings'

// Mock the api module
vi.mock('../../services/api', () => {
  const mockApi = {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
    interceptors: {
      request: { use: vi.fn() },
      response: { use: vi.fn() },
    },
    defaults: { headers: { common: {} } },
  }
  return {
    default: mockApi,
    setCSRFToken: vi.fn(),
    getCSRFToken: vi.fn(),
    clearCSRFToken: vi.fn(),
    setApiAuthMode: vi.fn(),
    setAuthStaleHandler: vi.fn(),
    // AuthContext tags its /auth/me reads and applies the 401 policy itself (#332).
    AUTH_READ: Symbol('authRead'),
    SESSION_WRITE_TIMEOUT_MS: 15_000,
    expireSession: vi.fn(),
  }
})

// Which service worker is in charge. This release's keeps no account data;
// a test that needs a claim or a logout to sweep Cache Storage plays an older one.
vi.mock('../../utils/swCapability', () => ({ controllerKeepsNoAccountData: vi.fn(() => Promise.resolve(true)) }))

// Re-import after mock
import { controllerKeepsNoAccountData } from '../../utils/swCapability'
import api, { AUTH_READ, setCSRFToken, clearCSRFToken, getCSRFToken, setApiAuthMode } from '../../services/api'
import { getHouseholdTimeZone, setHouseholdTimeZone } from '../../constants/i18n'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockedApi = api as any

// Back to this release's worker before each test: a test playing an older one
// sets it itself, and clearAllMocks keeps implementations.
beforeEach(() => {
  vi.mocked(controllerKeepsNoAccountData).mockResolvedValue(true)
})

// Whose offline copies these are (utils/offlineData.ts).
const MARKER = 'offline-data-owner'

// Test component to expose auth context values
function AuthConsumer() {
  const { user, isAuthenticated, isAdmin, loading, authMode, login, logout, register } = useAuth()
  // Captures whatever login()/register() reject with, unmodified, so tests can
  // inspect its shape (real AxiosError vs a pre-flattened plain Error).
  const [caughtError, setCaughtError] = useState<unknown>(null)
  const [logoutResult, setLogoutResult] = useState<string>('pending')
  return (
    <div>
      <span data-testid="logout-result">{logoutResult}</span>
      <span data-testid="loading">{String(loading)}</span>
      <span data-testid="authenticated">{String(isAuthenticated)}</span>
      <span data-testid="admin">{String(isAdmin)}</span>
      <span data-testid="auth-mode">{authMode}</span>
      <span data-testid="username">{user?.username || 'none'}</span>
      <span data-testid="caught-error-body">
        {JSON.stringify(
          (caughtError as { response?: { data?: unknown } } | null)?.response?.data ?? null
        )}
      </span>
      <span data-testid="caught-error-is-axios">
        {String(Boolean((caughtError as { isAxiosError?: boolean } | null)?.isAxiosError))}
      </span>
      <button onClick={() => login('testuser', 'password123')}>Login</button>
      <button onClick={() => login('testuser', 'wrongpass').catch(setCaughtError)}>
        Login (bad credentials)
      </button>
      <button onClick={() => void logout().then((ok) => setLogoutResult(String(ok)))}>Logout</button>
      <button onClick={() => register('newuser', 'new@test.com', 'pass123')}>Register</button>
      <button onClick={() => register('newuser', 'new@test.com', 'weak').catch(setCaughtError)}>
        Register (weak password)
      </button>
    </div>
  )
}

describe('AuthContext', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    localStorage.clear()
  })

  it('useAuth throws when used outside AuthProvider', () => {
    silenceConsoleError()

    expect(() => render(<AuthConsumer />)).toThrow(
      'useAuth must be used within an AuthProvider'
    )
  })

  it('starts in loading state', () => {
    // Use a never-resolving promise to stay in loading
    mockedApi.get.mockReturnValue(new Promise(() => {}))

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    expect(screen.getByTestId('loading')).toHaveTextContent('true')
  })

  it('loads auth mode from public settings', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({
          data: {
            settings: [{ key: 'auth_mode', value: 'local' }],
          },
        })
      }
      if (url === '/auth/me') {
        return Promise.resolve({
          data: { id: 1, username: 'testuser', email: 'test@test.com', is_admin: true },
        })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
      expect(screen.getByTestId('auth-mode')).toHaveTextContent('local')
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true')
      expect(screen.getByTestId('username')).toHaveTextContent('testuser')
    })
  })

  it('does not call /auth/me when auth mode is none', async () => {
    // Regression guard for bug #98. In auth_mode='none' there is no logged-in
    // user, so /auth/me has nothing to return — with no cookie it 401s, and
    // the global axios response interceptor hard-redirects to /login on any
    // 401. loadUser must therefore decide auth_mode from /settings/public
    // FIRST and never probe /auth/me when auth is disabled. The 401 mock below
    // makes the test fail loudly if /auth/me is reintroduced into this path.
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({
          data: { settings: [{ key: 'auth_mode', value: 'none' }] },
        })
      }
      if (url === '/auth/me') {
        return Promise.reject({ response: { status: 401 } })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
      expect(screen.getByTestId('auth-mode')).toHaveTextContent('none')
      expect(screen.getByTestId('authenticated')).toHaveTextContent('false')
    })

    const requestedUrls = mockedApi.get.mock.calls.map((call: unknown[]) => call[0])
    expect(requestedUrls).toContain('/settings/public')
    expect(requestedUrls).not.toContain('/auth/me')
  })

  it('handles 401 when cookie is expired', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({
          data: { settings: [{ key: 'auth_mode', value: 'local' }] },
        })
      }
      if (url === '/auth/me') {
        return Promise.reject({ response: { status: 401 } })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
      expect(screen.getByTestId('authenticated')).toHaveTextContent('false')
    })
  })

  it('login stores CSRF token and loads user', async () => {
    // Initial load: auth disabled
    mockedApi.get.mockResolvedValueOnce({
      data: { settings: [{ key: 'auth_mode', value: 'local' }] },
    })
    // Initial /auth/me fails
    mockedApi.get.mockRejectedValueOnce({ response: { status: 401 } })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
    })

    // Mock login response
    mockedApi.post.mockResolvedValueOnce({
      data: {
        status: 'authenticated',
        user: { id: 1, username: 'testuser', email: 'test@test.com', is_admin: false },
        csrf_token: 'csrf-abc',
      },
    })
    // Mock getCSRFToken to return the stored token
    vi.mocked(getCSRFToken).mockReturnValue('csrf-abc')
    // Login reads the settings itself, for the mode (#332)
    mockedApi.get.mockResolvedValueOnce({
      data: { settings: [{ key: 'auth_mode', value: 'local' }] },
    })
    // Mock /auth/me after login
    mockedApi.get.mockResolvedValueOnce({
      data: { id: 1, username: 'testuser', email: 'test@test.com', is_admin: false },
    })

    await act(async () => {
      screen.getByText('Login').click()
    })

    await waitFor(() => {
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true')
      expect(screen.getByTestId('username')).toHaveTextContent('testuser')
    })

    expect(setCSRFToken).toHaveBeenCalledWith('csrf-abc')
  })

  it('logout clears user and CSRF token', async () => {
    // Initial load: authenticated
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({
          data: { settings: [{ key: 'auth_mode', value: 'local' }] },
        })
      }
      if (url === '/auth/me') {
        return Promise.resolve({
          data: { id: 1, username: 'testuser', email: 'test@test.com', is_admin: true },
        })
      }
      return Promise.reject(new Error('Not found'))
    })

    const { client } = renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true')
    })
    expect(localStorage.getItem(MARKER)).toBe('1')

    // Mock logout API call
    mockedApi.post.mockResolvedValueOnce({})
    // Offline copies: this account's analytics, an old VIN-only one, a vehicle,
    // and what the pages had in memory.
    localStorage.setItem('analytics-cache-1-V1', '{}')
    localStorage.setItem('analytics-cache-V1', '{}')
    localStorage.setItem('vehicle-cache-V1', '{}')
    client.setQueryData(['vehicles'], [{ vin: 'V1' }])

    await act(async () => {
      screen.getByText('Logout').click()
    })

    await waitFor(() => {
      expect(screen.getByTestId('authenticated')).toHaveTextContent('false')
      expect(screen.getByTestId('username')).toHaveTextContent('none')
      expect(screen.getByTestId('logout-result')).toHaveTextContent('true')
    })

    expect(clearCSRFToken).toHaveBeenCalled()
    // The next account on this browser mustn't read any of it, offline or not.
    expect(localStorage.getItem('analytics-cache-1-V1')).toBeNull()
    expect(localStorage.getItem('analytics-cache-V1')).toBeNull()
    expect(localStorage.getItem('vehicle-cache-V1')).toBeNull()
    expect(client.getQueryData(['vehicles'])).toBeUndefined()
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  it('a logout the server already forgot (401) still signs out and wipes', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
      }
      if (url === '/auth/me') {
        return Promise.resolve({ data: { id: 1, username: 'testuser', is_admin: false } })
      }
      return Promise.reject(new Error('Not found'))
    })
    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )
    await waitFor(() => expect(screen.getByTestId('authenticated')).toHaveTextContent('true'))

    mockedApi.post.mockRejectedValueOnce({ response: { status: 401 } })
    localStorage.setItem('vehicle-cache-V1', '{}')
    await act(async () => {
      screen.getByText('Logout').click()
    })

    // Pins out a logout that treats every failure as "still signed in": the
    // cookie's already dead, so staying would just strand the user.
    await waitFor(() => expect(screen.getByTestId('logout-result')).toHaveTextContent('true'))
    expect(screen.getByTestId('authenticated')).toHaveTextContent('false')
    expect(localStorage.getItem('vehicle-cache-V1')).toBeNull()
  })

  it('a logout the server never heard keeps you signed in and keeps the copies', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
      }
      if (url === '/auth/me') {
        return Promise.resolve({ data: { id: 1, username: 'testuser', is_admin: false } })
      }
      return Promise.reject(new Error('Not found'))
    })
    const { client } = renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )
    await waitFor(() => expect(screen.getByTestId('authenticated')).toHaveTextContent('true'))

    const logged = silenceConsoleError()
    mockedApi.post.mockRejectedValueOnce(new Error('Network Error'))
    localStorage.setItem('vehicle-cache-V1', '{}')
    client.setQueryData(['vehicles'], [{ vin: 'V1' }])
    await act(async () => {
      screen.getByText('Logout').click()
    })

    // Pins out the old carry-on-anyway logout: the HttpOnly cookie is still
    // live, so the browser would be this account again once it's back online.
    await waitFor(() => expect(screen.getByTestId('logout-result')).toHaveTextContent('false'))
    expect(screen.getByTestId('authenticated')).toHaveTextContent('true')
    expect(localStorage.getItem(MARKER)).toBe('1')
    expect(localStorage.getItem('vehicle-cache-V1')).toBe('{}')
    expect(client.getQueryData(['vehicles'])).toEqual([{ vin: 'V1' }])
    expect(clearCSRFToken).not.toHaveBeenCalled()
    expect(logged).toHaveBeenCalled()
  })

  it('register calls API with correct payload', async () => {
    // Initial load
    mockedApi.get.mockResolvedValueOnce({
      data: { settings: [{ key: 'auth_mode', value: 'none' }] },
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
    })

    mockedApi.post.mockResolvedValueOnce({ data: {} })

    await act(async () => {
      screen.getByText('Register').click()
    })

    expect(mockedApi.post).toHaveBeenCalledWith('/auth/register', {
      username: 'newuser',
      email: 'new@test.com',
      password: 'pass123',
    })
  })

  // Regression fence for Task 10c review CRITICAL 1: register()/login() used to
  // catch the AxiosError, collapse it to `new Error(response.data.detail || ...)`,
  // and re-throw — a 422's `detail` is an ARRAY, so the array got string-coerced
  // into "[object Object],[object Object]" and the original AxiosError shape
  // (needed by parseApiError/applyServerErrors downstream in Login.tsx/
  // Register.tsx) was destroyed. Both must now propagate the original error
  // untouched.
  it('register propagates the original AxiosError (validation list intact) instead of collapsing it to a string Error', async () => {
    mockedApi.get.mockResolvedValueOnce({
      data: { settings: [{ key: 'auth_mode', value: 'none' }] },
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
    })

    const problemDetail = [
      { type: 'value_error', loc: ['body', 'password'], msg: 'Password must contain at least one special character' },
    ]
    mockedApi.post.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: { status: 422, data: { error: true, message: 'Validation error', details: problemDetail } },
    })

    await act(async () => {
      screen.getByText('Register (weak password)').click()
    })

    await waitFor(() => {
      expect(screen.getByTestId('caught-error-is-axios')).toHaveTextContent('true')
    })
    // The array survived intact — NOT stringified via `new Error(array)`
    // (which would render as "[object Object],[object Object]"), NOT dropped.
    const rendered = screen.getByTestId('caught-error-body').textContent
    expect(rendered).not.toContain('[object Object]')
    expect(JSON.parse(rendered ?? 'null').details).toEqual(problemDetail)
  })

  it('login propagates the original AxiosError instead of collapsing it to a string Error', async () => {
    mockedApi.get.mockResolvedValueOnce({
      data: { settings: [{ key: 'auth_mode', value: 'none' }] },
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('loading')).toHaveTextContent('false')
    })

    mockedApi.post.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 401',
      response: { status: 401, data: { detail: 'Incorrect username or password' } },
    })

    await act(async () => {
      screen.getByText('Login (bad credentials)').click()
    })

    await waitFor(() => {
      expect(screen.getByTestId('caught-error-is-axios')).toHaveTextContent('true')
    })
    expect(screen.getByTestId('caught-error-body')).toHaveTextContent(
      'Incorrect username or password'
    )
  })

  it('isAdmin reflects user admin status', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return Promise.resolve({
          data: { settings: [{ key: 'auth_mode', value: 'local' }] },
        })
      }
      if (url === '/auth/me') {
        return Promise.resolve({
          data: { id: 1, username: 'admin', email: 'admin@test.com', is_admin: true },
        })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('admin')).toHaveTextContent('true')
    })
  })

  it('asks for public settings before /auth/me, and only once they answer', async () => {
    // Bug #98: probing /auth/me before the mode is known 401s into /login.
    let answerSettings: (value: unknown) => void = () => {}
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        return new Promise((resolve) => {
          answerSettings = resolve
        })
      }
      if (url === '/auth/me') {
        return Promise.resolve({ data: { id: 1, username: 'testuser', is_admin: false } })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => expect(mockedApi.get).toHaveBeenCalledWith('/settings/public'))
    await new Promise((resolve) => setTimeout(resolve, 0))
    // By URL: the real call carries a config, so an exact-args check would pass blind.
    expect(mockedApi.get.mock.calls.map((call: unknown[]) => call[0])).not.toContain('/auth/me')

    await act(async () => {
      answerSettings({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
    })
    await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('testuser'))
    const urls = mockedApi.get.mock.calls.map((call: unknown[]) => call[0])
    expect(urls.indexOf('/settings/public')).toBeLessThan(urls.indexOf('/auth/me'))
  })

  it('boots into the shared public settings query, not a private copy', async () => {
    const rows = [
      { key: 'auth_mode', value: 'none' },
      { key: 'nhtsa_enabled', value: 'false' },
    ]
    mockedApi.get.mockImplementation((url: string) =>
      url === '/settings/public'
        ? Promise.resolve({ data: { settings: rows } })
        : Promise.reject(new Error('Not found')),
    )

    const { client } = renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )

    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(client.getQueryData(['settings', 'public'])).toEqual(rows)
  })
})

// #332 review R1-M2 / R2-M1: a preference save hands over the field it saved, from
// the PUT reply, so it shows even when the reload after it fails (that reload keeps
// the old user). Only that field: the rest of the reply can be older than another
// save's that already landed.
// #332 review R1-H3: /auth/me answers null when sign-in is off. If that lands
// in a mode that has sign-in (it got turned off while the read was out), there's
// still nobody signed in.
describe('AuthContext reads a null /auth/me as nobody', () => {
  it("doesn't sign anybody in on a null answer", async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
      if (url === '/auth/me') return Promise.resolve({ data: null })
      return Promise.reject(new Error('Not found'))
    })
    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    await act(async () => {})

    expect(screen.getByTestId('authenticated')).toHaveTextContent('false')
    expect(screen.getByTestId('username')).toHaveTextContent('none')
  })
})

// #332 review R2: the order /auth/me reads answer in, at boot and around a login.
describe('AuthContext and /auth/me reads that cross', () => {
  const settings = (mode: string): { data: { settings: { key: string; value: string }[] } } => ({
    data: { settings: [{ key: 'auth_mode', value: mode }] },
  })

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    sessionStorage.clear()
  })

  // Codex R2-H1: an older boot read that's dropped mustn't end loading while the
  // newer one is still claiming the offline copies, or a protected page sees
  // nobody signed in and bounces to /login.
  it("keeps loading until the newest read's user is set", async () => {
    // Someone else's copies, so the claim has a sweep to wait on.
    localStorage.setItem(MARKER, '1')
    const answers: ((value: unknown) => void)[] = []
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings('local'))
      if (url === '/auth/me') return new Promise((resolve) => answers.push(resolve))
      return Promise.reject(new Error('Not found'))
    })
    // Every committed render's loading and user, so a moment with neither shows up.
    const seen: string[] = []
    function Probe(): ReactElement {
      const { loading, user, refreshUser } = useAuth()
      useEffect(() => {
        seen.push(`${loading}|${user?.username ?? 'none'}`)
      })
      return (
        <>
          <span data-testid="who">{user?.username ?? 'none'}</span>
          <button onClick={() => void refreshUser()}>Reload</button>
        </>
      )
    }
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    )
    await waitFor(() => expect(answers).toHaveLength(1))
    act(() => screen.getByText('Reload').click())
    await waitFor(() => expect(answers).toHaveLength(2))

    await act(async () => {
      answers[1]({ data: { id: 2, username: 'bob', is_admin: false } })
      answers[0]({ data: { id: 2, username: 'bob', is_admin: false } })
    })

    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('bob'))
    expect(seen).not.toContain('false|none')
  })

  // Codex R2-H1: an older read that landed first can still be claiming the
  // offline copies when a newer one lands. Only the newest gets to set the user.
  it("doesn't let an older read's user land over a newer one's", async () => {
    // User 1's copies: the older read (user 2) has a sweep to wait on, the newer doesn't.
    localStorage.setItem(MARKER, '1')
    const answers: ((value: unknown) => void)[] = []
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings('local'))
      if (url === '/auth/me') return new Promise((resolve) => answers.push(resolve))
      return Promise.reject(new Error('Not found'))
    })
    function Probe(): ReactElement {
      const { user, refreshUser } = useAuth()
      return (
        <>
          <span data-testid="who">{user?.username ?? 'none'}</span>
          <button onClick={() => void refreshUser()}>Reload</button>
        </>
      )
    }
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    )
    await waitFor(() => expect(answers).toHaveLength(1))
    act(() => screen.getByText('Reload').click())
    await waitFor(() => expect(answers).toHaveLength(2))

    await act(async () => {
      answers[0]({ data: { id: 2, username: 'bob', is_admin: false } })
      answers[1]({ data: { id: 1, username: 'alice', is_admin: false } })
    })
    await act(async () => {})

    expect(screen.getByTestId('who')).toHaveTextContent('alice')
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  // Codex R2-M1 / Fable F-4: a null read means sign-in got turned off. The
  // account that was showing goes as soon as the settings say so.
  it('lets go of the account when a reload finds sign-in turned off', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings('local'))
      if (url === '/auth/me') return Promise.resolve({ data: { id: 1, username: 'alice', email: 'a@test.com', is_admin: true } })
      return Promise.reject(new Error('Not found'))
    })
    function Probe(): ReactElement {
      const { user, authMode, refreshUser } = useAuth()
      return (
        <>
          <span data-testid="who">{user?.username ?? 'none'}</span>
          <span data-testid="mode">{authMode}</span>
          <button onClick={() => void refreshUser()}>Reload</button>
        </>
      )
    }
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    )
    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('alice'))
    // Sign-in goes off between the reload's settings read and its user read.
    let off = false
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings(off ? 'none' : 'local'))
      if (url === '/auth/me') {
        off = true
        return Promise.resolve({ data: null })
      }
      return Promise.reject(new Error('Not found'))
    })

    act(() => screen.getByText('Reload').click())

    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('none'))
    expect(screen.getByTestId('mode')).toHaveTextContent('none')
  })

  // Fable F-3: boot's read can still be out when a form login finishes. Its 401
  // is about the session before the login, so it can't sign the new one out.
  it("doesn't sign a fresh login out with boot's late 401", async () => {
    let rejectBoot: (reason: unknown) => void = () => {}
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings('local'))
      if (url === '/auth/me') return new Promise((_, reject) => (rejectBoot = reject))
      return Promise.reject(new Error('Not found'))
    })
    renderWithQueryClient(
      <AuthProvider>
        <AuthConsumer />
      </AuthProvider>
    )
    await waitFor(() => expect(mockedApi.get).toHaveBeenCalledWith('/auth/me', { [AUTH_READ]: true }))
    const bootRejecter = rejectBoot
    mockedApi.post.mockResolvedValueOnce({
      data: {
        status: 'authenticated',
        user: { id: 3, username: 'carol', is_admin: false },
        csrf_token: 'c',
      },
    })
    vi.mocked(getCSRFToken).mockReturnValue('c')
    mockedApi.get.mockImplementation((url: string) =>
      url === '/auth/me'
        ? Promise.resolve({ data: { id: 3, username: 'carol', is_admin: false } })
        : Promise.resolve(settings('local'))
    )
    await act(async () => {
      screen.getByText('Login').click()
    })
    await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('carol'))

    await act(async () => {
      bootRejecter({ response: { status: 401 } })
    })

    expect(screen.getByTestId('username')).toHaveTextContent('carol')
    expect(screen.getByTestId('authenticated')).toHaveTextContent('true')
  })
})

describe('AuthContext applySaved', () => {
  function Applier({ saved }: { saved: { id: number; username: string; email: string } }): ReactElement {
    const { user, applySaved } = useAuth()
    return (
      <div>
        <span data-testid="username">{user?.username ?? 'none'}</span>
        <span data-testid="email">{user?.email ?? 'none'}</span>
        <button onClick={() => applySaved(saved as Parameters<typeof applySaved>[0], 'username')}>Apply</button>
      </div>
    )
  }
  const signedInAs = (id: number, username: string): void => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
      if (url === '/auth/me') return Promise.resolve({ data: { id, username, email: 'u@test.com', is_admin: false } })
      return Promise.reject(new Error('Not found'))
    })
  }

  it("takes the saved field when it's the same account, and only that field", async () => {
    signedInAs(1, 'before')
    renderWithQueryClient(
      <AuthProvider>
        <Applier saved={{ id: 1, username: 'after', email: 'older@test.com' }} />
      </AuthProvider>
    )
    await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
    act(() => screen.getByText('Apply').click())
    expect(screen.getByTestId('username')).toHaveTextContent('after')
    expect(screen.getByTestId('email')).toHaveTextContent('u@test.com')
  })

  it('leaves another account, or nobody, alone', async () => {
    signedInAs(1, 'before')
    renderWithQueryClient(
      <AuthProvider>
        <Applier saved={{ id: 2, username: 'someone else', email: 'x@test.com' }} />
      </AuthProvider>
    )
    await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
    act(() => screen.getByText('Apply').click())
    expect(screen.getByTestId('username')).toHaveTextContent('before')
  })

  // #332 review R3-M1: a reload that went out before a save can answer after it,
  // with what the server held before the save. It mustn't put the old value back.
  describe('a reload that answers after a save', () => {
    function Reloader({ saved }: { saved: { id: number; username: string; email: string } }): ReactElement {
      const { refreshUser } = useAuth()
      return (
        <>
          <Applier saved={saved} />
          <button onClick={() => void refreshUser()}>Reload</button>
        </>
      )
    }
    const meCalls = (): number => mockedApi.get.mock.calls.filter((call: unknown[]) => call[0] === '/auth/me').length

    it('keeps the saved field when the reload went out before the save', async () => {
      signedInAs(1, 'before')
      renderWithQueryClient(
        <AuthProvider>
          <Reloader saved={{ id: 1, username: 'after', email: 'u@test.com' }} />
        </AuthProvider>
      )
      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
      let answerStale: (value: unknown) => void = () => {}
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/settings/public') return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
        if (url === '/auth/me') return new Promise((resolve) => (answerStale = resolve))
        return Promise.reject(new Error('Not found'))
      })
      const before = meCalls()
      act(() => screen.getByText('Reload').click())
      await waitFor(() => expect(meCalls()).toBe(before + 1))

      act(() => screen.getByText('Apply').click())
      expect(screen.getByTestId('username')).toHaveTextContent('after')
      await act(async () => {
        answerStale({ data: { id: 1, username: 'before', email: 'stale@test.com', is_admin: false } })
      })

      expect(screen.getByTestId('username')).toHaveTextContent('after')
      // The rest of the reload still lands.
      expect(screen.getByTestId('email')).toHaveTextContent('stale@test.com')
    })

    it("doesn't put one account's save on another account the reload came back as", async () => {
      signedInAs(1, 'before')
      renderWithQueryClient(
        <AuthProvider>
          <Reloader saved={{ id: 1, username: 'after', email: 'u@test.com' }} />
        </AuthProvider>
      )
      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
      let answerStale: (value: unknown) => void = () => {}
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/settings/public') return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
        if (url === '/auth/me') return new Promise((resolve) => (answerStale = resolve))
        return Promise.reject(new Error('Not found'))
      })
      const before = meCalls()
      act(() => screen.getByText('Reload').click())
      await waitFor(() => expect(meCalls()).toBe(before + 1))

      act(() => screen.getByText('Apply').click())
      await act(async () => {
        answerStale({ data: { id: 2, username: 'someone else', email: 'x@test.com', is_admin: false } })
      })

      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('someone else'))
    })

    it('takes what the server says from a reload that went out after the save', async () => {
      signedInAs(1, 'before')
      renderWithQueryClient(
        <AuthProvider>
          <Reloader saved={{ id: 1, username: 'after', email: 'u@test.com' }} />
        </AuthProvider>
      )
      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
      act(() => screen.getByText('Apply').click())
      signedInAs(1, 'changed elsewhere')
      act(() => screen.getByText('Reload').click())

      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('changed elsewhere'))
    })

    // #332 review R1-M1: reloads answer in any order, and an older one that lands
    // after a newer one has nothing newer to say, saved field or not.
    it('drops a reload that answers after a newer one already did', async () => {
      signedInAs(1, 'before')
      renderWithQueryClient(
        <AuthProvider>
          <Reloader saved={{ id: 1, username: 'after', email: 'u@test.com' }} />
        </AuthProvider>
      )
      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
      const answers: ((value: unknown) => void)[] = []
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/settings/public') return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
        if (url === '/auth/me') return new Promise((resolve) => answers.push(resolve))
        return Promise.reject(new Error('Not found'))
      })
      const before = meCalls()
      act(() => screen.getByText('Reload').click())
      await waitFor(() => expect(meCalls()).toBe(before + 1))
      act(() => screen.getByText('Apply').click())
      act(() => screen.getByText('Reload').click())
      await waitFor(() => expect(meCalls()).toBe(before + 2))

      await act(async () => {
        answers[1]({ data: { id: 1, username: 'changed elsewhere', email: 'u@test.com', is_admin: false } })
      })
      expect(screen.getByTestId('username')).toHaveTextContent('changed elsewhere')
      await act(async () => {
        answers[0]({ data: { id: 1, username: 'before', email: 'u@test.com', is_admin: false } })
      })

      expect(screen.getByTestId('username')).toHaveTextContent('changed elsewhere')
    })

    // #332 review R1-M2: a save from the account before this one can land late.
    // It mustn't push this account's own save out of the way.
    it("keeps this account's save when a late save from another account lands", async () => {
      function TwoAccounts(): ReactElement {
        const { applySaved } = useAuth()
        return (
          <>
            <Reloader saved={{ id: 1, username: 'after', email: 'u@test.com' }} />
            <button
              onClick={() =>
                applySaved({ id: 2, username: 'theirs', email: 'x@test.com' } as Parameters<typeof applySaved>[0], 'username')
              }
            >
              Late
            </button>
          </>
        )
      }
      signedInAs(1, 'before')
      renderWithQueryClient(
        <AuthProvider>
          <TwoAccounts />
        </AuthProvider>
      )
      await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('before'))
      let answerStale: (value: unknown) => void = () => {}
      mockedApi.get.mockImplementation((url: string) => {
        if (url === '/settings/public') return Promise.resolve({ data: { settings: [{ key: 'auth_mode', value: 'local' }] } })
        if (url === '/auth/me') return new Promise((resolve) => (answerStale = resolve))
        return Promise.reject(new Error('Not found'))
      })
      const before = meCalls()
      act(() => screen.getByText('Reload').click())
      await waitFor(() => expect(meCalls()).toBe(before + 1))
      act(() => screen.getByText('Apply').click())
      act(() => screen.getByText('Late').click())
      await act(async () => {
        answerStale({ data: { id: 1, username: 'before', email: 'u@test.com', is_admin: false } })
      })

      expect(screen.getByTestId('username')).toHaveTextContent('after')
    })
  })
})

describe('AuthContext refreshPublicSettings', () => {
  // Not gated on `loading`, so a refresh can land while boot is still out.
  function RefreshProbe() {
    const { refreshPublicSettings, user } = useAuth()
    return (
      <div>
        <span data-testid="username">{user?.username || 'none'}</span>
        <button onClick={() => void refreshPublicSettings()}>refresh</button>
      </div>
    )
  }

  const settings = (mode: string, zone = 'America/Chicago') => ({
    data: {
      settings: [
        { key: 'auth_mode', value: mode },
        { key: 'effective_timezone', value: zone },
      ],
    },
  })
  const calls = (url: string): number =>
    mockedApi.get.mock.calls.filter((call: unknown[]) => call[0] === url).length

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  afterEach(() => {
    onlineManager.setOnline(true)
  })

  it('a refresh that lands during boot leaves loading the user to boot', async () => {
    let answerBoot: (value: unknown) => void = () => {}
    let firstRead = true
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        if (firstRead) {
          firstRead = false
          return new Promise((resolve) => {
            answerBoot = resolve
          })
        }
        return Promise.resolve(settings('local'))
      }
      if (url === '/auth/me') {
        return Promise.resolve({ data: { id: 1, username: 'testuser', is_admin: false } })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <RefreshProbe />
      </AuthProvider>
    )
    await waitFor(() => expect(calls('/settings/public')).toBe(1))

    // The refresh's own read answers 'local' before boot's does.
    screen.getByRole('button').click()
    await waitFor(() => expect(calls('/settings/public')).toBe(2))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })

    await act(async () => {
      answerBoot(settings('local'))
    })
    await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('testuser'))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(calls('/auth/me')).toBe(1)
  })

  it('a refresh after a failed boot still loads the user once sign-in is on', async () => {
    // Boot never learnt a mode, so the refresh is the first answer there is.
    let firstRead = true
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        if (firstRead) {
          firstRead = false
          return Promise.reject(new Error('offline'))
        }
        return Promise.resolve(settings('local'))
      }
      if (url === '/auth/me') {
        return Promise.resolve({ data: { id: 1, username: 'testuser', is_admin: false } })
      }
      return Promise.reject(new Error('Not found'))
    })

    renderWithQueryClient(
      <AuthProvider>
        <RefreshProbe />
      </AuthProvider>
    )
    await waitFor(() => expect(calls('/settings/public')).toBe(1))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(calls('/auth/me')).toBe(0)

    screen.getByRole('button').click()
    await waitFor(() => expect(screen.getByTestId('username')).toHaveTextContent('testuser'))
  })

  it('a read paused offline cannot put its older answer back over a refresh', async () => {
    mockedApi.get.mockResolvedValue(settings('none'))
    const { client } = renderWithQueryClient(
      <AuthProvider>
        <RefreshProbe />
      </AuthProvider>
    )
    await waitFor(() => expect(client.getQueryData(publicSettingsQuery.queryKey)).toBeDefined())

    // A reader's read starts offline, so it waits (paused) instead of fetching...
    onlineManager.setOnline(false)
    void client.fetchQuery({ ...publicSettingsQuery, staleTime: 0 }).catch(() => {})
    await waitFor(() =>
      expect(client.getQueryState(publicSettingsQuery.queryKey)?.fetchStatus).toBe('paused'),
    )

    // ...the save's refresh lands...
    mockedApi.get.mockResolvedValueOnce(settings('none', 'Europe/Warsaw'))
    screen.getByRole('button').click()
    await waitFor(() =>
      expect(client.getQueryData(publicSettingsQuery.queryKey)).toEqual(
        settings('none', 'Europe/Warsaw').data.settings,
      ),
    )

    // ...and then the paused read resumes with the older answer.
    mockedApi.get.mockResolvedValueOnce(settings('none', 'America/Chicago'))
    await act(async () => {
      onlineManager.setOnline(true)
    })
    await waitFor(() =>
      expect(client.getQueryState(publicSettingsQuery.queryKey)?.fetchStatus).toBe('idle'),
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(client.getQueryData(publicSettingsQuery.queryKey)).toEqual(
      settings('none', 'Europe/Warsaw').data.settings,
    )
  })
})

describe('AuthContext reconciles from the freshest public settings', () => {
  // Everything reconciliation feeds, side by side, so a stale read shows up.
  function StateProbe() {
    const { authMode, user, householdTimeZone, defaultCountry, refreshUser, refreshPublicSettings } =
      useAuth()
    return (
      <div>
        <span data-testid="state">
          {`${authMode}|${user?.username ?? 'none'}|${householdTimeZone}|${defaultCountry}`}
        </span>
        <button onClick={() => void refreshUser()}>reload user</button>
        <button onClick={() => void refreshPublicSettings()}>refresh settings</button>
      </div>
    )
  }

  const OLD = [
    { key: 'auth_mode', value: 'none' },
    { key: 'effective_timezone', value: 'America/Chicago' },
    { key: 'default_country', value: 'US' },
  ]
  const NEW = [
    { key: 'auth_mode', value: 'local' },
    { key: 'effective_timezone', value: 'Europe/Warsaw' },
    { key: 'default_country', value: 'PL' },
  ]

  // Each /settings/public read takes the next answer off this list; a held
  // one stays out until the test lets it go.
  type Answer = { rows: typeof OLD; held?: { release: () => void } }
  let answers: Answer[] = []
  const hold = (rows: typeof OLD): Answer => {
    const answer: Answer = { rows, held: { release: () => {} } }
    return answer
  }
  const publicCalls = (): number =>
    mockedApi.get.mock.calls.filter((call: unknown[]) => call[0] === '/settings/public').length
  const meCalls = (): number =>
    mockedApi.get.mock.calls.filter((call: unknown[]) => call[0] === '/auth/me').length

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    setHouseholdTimeZone(null)
    answers = []
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') {
        const answer = answers.shift()
        if (!answer) return Promise.reject(new Error('no answer queued'))
        const response = { data: { settings: answer.rows } }
        if (!answer.held) return Promise.resolve(response)
        const held = answer.held
        return new Promise((resolve) => {
          held.release = () => resolve(response)
        })
      }
      if (url === '/auth/me') {
        return Promise.resolve({ data: { id: 1, username: 'alice', is_admin: true } })
      }
      return Promise.reject(new Error('Not found'))
    })
  })

  afterEach(() => {
    setHouseholdTimeZone(null)
  })

  async function bootOnOld(): Promise<ReturnType<typeof renderWithQueryClient>> {
    answers.push({ rows: OLD })
    const rendered = renderWithQueryClient(
      <AuthProvider>
        <StateProbe />
      </AuthProvider>,
    )
    await waitFor(() =>
      expect(screen.getByTestId('state')).toHaveTextContent('none|none|America/Chicago|US'),
    )
    return rendered
  }

  async function settle(): Promise<void> {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }

  function expectNew(client: ReturnType<typeof renderWithQueryClient>['client']): void {
    expect(screen.getByTestId('state')).toHaveTextContent('local|alice|Europe/Warsaw|PL')
    expect(getHouseholdTimeZone()).toBe('Europe/Warsaw')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['local'])
    expect(client.getQueryData(publicSettingsQuery.queryKey)).toEqual(NEW)
  }

  it("a mode change found by a refresh is not undone by another reader's older read", async () => {
    const { client } = await bootOnOld()

    // Some page's read goes out first and answers with the old settings...
    const older = hold(OLD)
    answers.push(older)
    void client.fetchQuery({ ...publicSettingsQuery, staleTime: 0 }).catch(() => {})
    await waitFor(() => expect(publicCalls()).toBe(2))

    // ...then a refresh reads the new ones and lands first. The mode moved, so
    // the load it starts takes its own look before acting (#332).
    answers.push({ rows: NEW }, { rows: NEW })
    screen.getByText('refresh settings').click()
    await waitFor(() => expect(publicCalls()).toBe(4))
    await settle()

    await act(async () => {
      older.held?.release()
    })
    await settle()
    await waitFor(() => expectNew(client))
    expect(meCalls()).toBeGreaterThan(0)
  })

  it("an older refreshUser read landing after a newer refresh keeps the refresh's answer", async () => {
    const { client } = await bootOnOld()

    // refreshUser's read goes out first and answers with the old settings...
    const older = hold(OLD)
    answers.push(older)
    screen.getByText('reload user').click()
    await waitFor(() => expect(publicCalls()).toBe(2))

    // ...then a refresh reads the new ones and lands first. The mode moved, so
    // the load it starts takes its own look before acting (#332).
    answers.push({ rows: NEW }, { rows: NEW })
    screen.getByText('refresh settings').click()
    await waitFor(() => expect(publicCalls()).toBe(4))
    await settle()

    await act(async () => {
      older.held?.release()
    })
    await settle()
    await waitFor(() => expectNew(client))
    expect(meCalls()).toBeGreaterThan(0)
  })

  // #332: a reload used to join whatever read was out, which could predate a
  // login. It asks for itself now, and the older read still can't undo it.
  it("a refreshUser after a refresh asks for itself, and an older read can't undo either", async () => {
    const { client } = await bootOnOld()

    // Some page's read goes out with the old settings and stays out...
    const older = hold(OLD)
    answers.push(older)
    void client.fetchQuery({ ...publicSettingsQuery, staleTime: 0 }).catch(() => {})
    await waitFor(() => expect(publicCalls()).toBe(2))

    // ...a refresh reads the new ones and lands, and its load looks again...
    answers.push({ rows: NEW }, { rows: NEW })
    screen.getByText('refresh settings').click()
    await waitFor(() => expect(publicCalls()).toBe(4))
    await settle()

    // ...then refreshUser sends its own read instead of joining that older one.
    answers.push({ rows: NEW })
    screen.getByText('reload user').click()
    await waitFor(() => expect(publicCalls()).toBe(5))
    await settle()

    await act(async () => {
      older.held?.release()
    })
    await settle()
    await waitFor(() => expectNew(client))
  })

  it('a slow /auth/me that lands after sign-in was turned off does not bring the user back', async () => {
    answers.push({ rows: NEW })
    const { client } = renderWithQueryClient(
      <AuthProvider>
        <StateProbe />
      </AuthProvider>,
    )
    await waitFor(() =>
      expect(screen.getByTestId('state')).toHaveTextContent('local|alice|Europe/Warsaw|PL'),
    )

    // refreshUser's /auth/me goes out and stays out...
    const base = mockedApi.get.getMockImplementation()
    let answerMe: () => void = () => {}
    mockedApi.get.mockImplementation((url: string) =>
      url === '/auth/me'
        ? new Promise((resolve) => {
            answerMe = () => resolve({ data: { id: 1, username: 'alice', is_admin: true } })
          })
        : base?.(url),
    )
    answers.push({ rows: NEW })
    screen.getByText('reload user').click()
    await waitFor(() => expect(meCalls()).toBe(2))

    // ...a refresh finds sign-in off and drops the user (the refresh's read,
    // then the load's own look before it acts)...
    answers.push({ rows: OLD }, { rows: OLD })
    screen.getByText('refresh settings').click()
    await waitFor(() =>
      expect(screen.getByTestId('state')).toHaveTextContent('none|none|America/Chicago|US'),
    )

    // ...and the late answer changes nothing.
    await act(async () => {
      answerMe()
    })
    await settle()
    expect(screen.getByTestId('state')).toHaveTextContent('none|none|America/Chicago|US')
    expect(client.getQueryData(publicSettingsQuery.queryKey)).toEqual(OLD)
  })
})

describe('AuthContext claims the offline copies before anyone sees the user', () => {
  // Mounts only once there's a user and reads the vehicle copy on that first
  // render, like a page landing straight after sign-in would.
  function FirstSight(): ReactElement {
    const [seen] = useState(() => localStorage.getItem('vehicle-cache-V1') ?? 'gone')
    return <span data-testid="first-sight">{seen}</span>
  }
  function Probe(): ReactElement {
    const { user, login } = useAuth()
    return (
      <div>
        <span data-testid="who">{user?.username ?? 'none'}</span>
        {user ? <FirstSight /> : null}
        <button onClick={() => void login('bob', 'pw').catch(() => {})}>Login</button>
      </div>
    )
  }

  const settings = (mode: string): { data: { settings: { key: string; value: string }[] } } => ({
    data: { settings: [{ key: 'auth_mode', value: mode }] },
  })

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    localStorage.clear()
    // User 1 was here last.
    localStorage.setItem(MARKER, '1')
    localStorage.setItem('vehicle-cache-V1', '{"owner":1}')
  })

  afterEach(() => {
    localStorage.clear()
  })

  it("booting user 2 drops user 1's copies first", async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings('local'))
      if (url === '/auth/me') return Promise.resolve({ data: { id: 2, username: 'bob', is_admin: false } })
      return Promise.reject(new Error('Not found'))
    })
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('bob'))
    // Pins out a claim that runs after the user is set (in an effect, say):
    // the first page to mount would read user 1's vehicle.
    expect(screen.getByTestId('first-sight')).toHaveTextContent('gone')
    expect(localStorage.getItem('vehicle-cache-V1')).toBeNull()
    // Pins out a stale auth mode that files everyone under 'local'.
    expect(localStorage.getItem(MARKER)).toBe('2')
  })

  it("signing in as user 2 drops user 1's copies first", async () => {
    // User 1's session expired, so boot finds nobody and leaves the copies.
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings('local'))
      if (url === '/auth/me') return Promise.reject({ response: { status: 401 } })
      return Promise.reject(new Error('Not found'))
    })
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await waitFor(() => expect(mockedApi.get).toHaveBeenCalledWith('/auth/me', { [AUTH_READ]: true }))
    expect(localStorage.getItem('vehicle-cache-V1')).toBe('{"owner":1}')

    mockedApi.post.mockResolvedValueOnce({
      data: {
        status: 'authenticated',
        user: { id: 2, username: 'bob', is_admin: false },
        csrf_token: 'c',
      },
    })
    vi.mocked(getCSRFToken).mockReturnValue('c')
    mockedApi.get.mockImplementation((url: string) =>
      url === '/auth/me'
        ? Promise.resolve({ data: { id: 2, username: 'bob', is_admin: false } })
        : Promise.reject(new Error('Not found')),
    )
    await act(async () => {
      screen.getByText('Login').click()
    })

    // Pins out a claim on the boot path only: form login sets the user itself.
    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('bob'))
    expect(screen.getByTestId('first-sight')).toHaveTextContent('gone')
    expect(localStorage.getItem('vehicle-cache-V1')).toBeNull()
    expect(localStorage.getItem(MARKER)).toBe('2')
  })

  it("files the copies under 'local' with sign-in off", async () => {
    mockedApi.get.mockImplementation((url: string) =>
      url === '/settings/public' ? Promise.resolve(settings('none')) : Promise.reject(new Error('Not found')),
    )
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    // Pins out a none branch that skips the claim, leaving user 1's copies to
    // whoever uses the open instance next.
    await waitFor(() => expect(localStorage.getItem(MARKER)).toBe('local'))
    expect(localStorage.getItem('vehicle-cache-V1')).toBeNull()
  })
})

describe('AuthContext keeps one account from landing on another', () => {
  function Probe(): ReactElement {
    const { user, login, logout, refreshUser, refreshPublicSettings } = useAuth()
    const [results, setResults] = useState<string>('')
    return (
      <div>
        <span data-testid="who">{user?.username ?? 'none'}</span>
        <span data-testid="results">{results}</span>
        <button onClick={() => void login('bob', 'pw').catch(() => {})}>Login</button>
        <button onClick={() => void refreshUser()}>refresh user</button>
        <button onClick={() => void refreshPublicSettings()}>refresh settings</button>
        <button
          onClick={() => {
            const first = logout()
            const second = logout()
            void Promise.all([first, second]).then((oks) => setResults(oks.join(',')))
          }}
        >
          Logout twice
        </button>
      </div>
    )
  }

  const ALICE = { id: 1, username: 'alice', is_admin: false }
  const BOB = { id: 2, username: 'bob', is_admin: false }
  const settings = (mode: string): { data: { settings: { key: string; value: string }[] } } => ({
    data: { settings: [{ key: 'auth_mode', value: mode }] },
  })
  const meCalls = (): number =>
    mockedApi.get.mock.calls.filter((call: unknown[]) => call[0] === '/auth/me').length

  function serve(mode: string, me: () => Promise<unknown>): void {
    mockedApi.get.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve(settings(mode))
      if (url === '/auth/me') return me()
      return Promise.reject(new Error('Not found'))
    })
  }

  async function bootAsAlice(): Promise<ReturnType<typeof renderWithQueryClient>> {
    serve('local', () => Promise.resolve({ data: ALICE }))
    const rendered = renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('alice'))
    return rendered
  }

  async function settle(): Promise<void> {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    localStorage.clear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('a refresh that lands after logout signs nobody back in', async () => {
    await bootAsAlice()

    // The refresh's /auth/me goes out and stays out...
    let answerMe: () => void = () => {}
    serve('local', () => new Promise((resolve) => (answerMe = () => resolve({ data: ALICE }))))
    screen.getByText('refresh user').click()
    await waitFor(() => expect(meCalls()).toBe(2))

    // ...a logout goes all the way through...
    mockedApi.post.mockResolvedValueOnce({})
    await act(async () => {
      screen.getByText('Logout twice').click()
    })
    await waitFor(() => expect(screen.getByTestId('results')).toHaveTextContent('true,true'))
    expect(localStorage.getItem(MARKER)).toBeNull()

    // ...and the late answer changes nothing. Pins out an adopt that only asks
    // about the auth mode: it reclaimed the marker and put alice back.
    await act(async () => {
      answerMe()
    })
    await settle()
    expect(screen.getByTestId('who')).toHaveTextContent('none')
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  it('a refresh whose claim is still out when logout lands signs nobody back in', async () => {
    await bootAsAlice()
    // An older worker in charge, so the claims sweep its cached answers.
    vi.mocked(controllerKeepsNoAccountData).mockResolvedValue(false)
    const sweeps: (() => void)[] = []
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => sweeps.push(() => resolve([]))),
    })
    // No marker, so the refresh's claim has to sweep and waits on it.
    localStorage.removeItem(MARKER)
    screen.getByText('refresh user').click()
    await waitFor(() => expect(sweeps).toHaveLength(1))

    mockedApi.post.mockResolvedValueOnce({})
    await act(async () => {
      screen.getByText('Logout twice').click()
    })
    await waitFor(() => expect(sweeps).toHaveLength(2))
    expect(screen.getByTestId('who')).toHaveTextContent('none')
    expect(localStorage.getItem(MARKER)).toBeNull()

    // Pins out an adopt that checks for a logout only before its claim, and a
    // claim that writes alice's marker back once its sweep finishes.
    await act(async () => {
      sweeps.forEach((sweep) => sweep())
    })
    await settle()
    expect(screen.getByTestId('who')).toHaveTextContent('none')
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  it('two logouts at once send one POST', async () => {
    await bootAsAlice()
    let finish: () => void = () => {}
    mockedApi.post.mockReturnValueOnce(new Promise((resolve) => (finish = () => resolve({}))))
    mockedApi.post.mockResolvedValue({})

    await act(async () => {
      screen.getByText('Logout twice').click()
    })
    await act(async () => {
      finish()
    })

    await waitFor(() => expect(screen.getByTestId('results')).toHaveTextContent('true,true'))
    // Pins out an uncoalesced logout, which posted once per click.
    expect(mockedApi.post.mock.calls.filter((call: unknown[]) => call[0] === '/auth/logout')).toHaveLength(1)
  })

  it("signing in as someone else drops the last account's queries, a same-user reload keeps them", async () => {
    const { client } = await bootAsAlice()
    client.setQueryData(['vehicles'], [{ vin: 'ALICE1' }])

    // Same account again: nothing to drop.
    screen.getByText('refresh user').click()
    await waitFor(() => expect(meCalls()).toBe(2))
    await settle()
    expect(client.getQueryData(['vehicles'])).toEqual([{ vin: 'ALICE1' }])

    // Bob signs in on top, without a logout in between.
    mockedApi.post.mockResolvedValueOnce({
      data: {
        status: 'authenticated',
        user: { id: 2, username: 'bob', is_admin: false },
        csrf_token: 'c',
      },
    })
    vi.mocked(getCSRFToken).mockReturnValue('c')
    serve('local', () => Promise.resolve({ data: BOB }))
    await act(async () => {
      screen.getByText('Login').click()
    })

    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('bob'))
    // Pins out an adopt that never touches the query cache: bob read alice's vehicles.
    expect(client.getQueryData(['vehicles'])).toBeUndefined()
    // Instance settings aren't alice's, so they stay.
    expect(client.getQueryData(publicSettingsQuery.queryKey)).toEqual(settings('local').data.settings)
  })

  it('reloads when another tab signs in as someone else or signs out', async () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    await bootAsAlice()
    expect(localStorage.getItem(MARKER)).toBe('1')

    const fire = (newValue: string | null, storageArea: Storage = localStorage): void => {
      act(() => {
        window.dispatchEvent(
          new StorageEvent('storage', { key: MARKER, oldValue: '1', newValue, storageArea }),
        )
      })
    }

    // Same account, or the other store: nothing to follow.
    fire('1')
    fire('2', sessionStorage)
    expect(reload).not.toHaveBeenCalled()

    // Pins out a tab that never listens: it kept showing alice under bob's marker.
    fire('2')
    expect(reload).toHaveBeenCalledTimes(1)
    fire(null)
    expect(reload).toHaveBeenCalledTimes(2)
  })

  it("a sign-in-off load that lands after sign-in came back on doesn't drop the user", async () => {
    // An older worker in charge, so the claims sweep its cached answers.
    vi.mocked(controllerKeepsNoAccountData).mockResolvedValue(false)
    // Each claim's cache sweep waits on its own answer, so the order can be picked.
    const sweeps: (() => void)[] = []
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => sweeps.push(() => resolve([]))),
    })

    // Boot finds sign-in off and its claim stays out...
    serve('none', () => Promise.reject(new Error('Not found')))
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await waitFor(() => expect(sweeps).toHaveLength(1))

    // ...a refresh finds it on again and alice's claim goes out too...
    serve('local', () => Promise.resolve({ data: ALICE }))
    screen.getByText('refresh settings').click()
    await waitFor(() => expect(sweeps).toHaveLength(2))

    // ...alice's lands first...
    await act(async () => {
      sweeps[1]()
    })
    await waitFor(() => expect(screen.getByTestId('who')).toHaveTextContent('alice'))

    // ...then the sign-in-off one. Pins out the 'none' guard: it nulled alice.
    await act(async () => {
      sweeps[0]()
    })
    await settle()
    expect(screen.getByTestId('who')).toHaveTextContent('alice')
  })
})
