import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect, type ReactElement } from 'react'
import { act, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import ProtectedRoute from '@/components/ProtectedRoute'
import { AuthProvider, useAuth } from '../AuthContext'

// #332 auth loader: one counter orders every load, login and logout, and only
// the newest one may say who's signed in. Each probe below is a race the old
// loader lost (plan 2026-12-10-auth-loader-332, section 5, Task 3). The line
// marked "red:" is the one that failed on a80442b1.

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

// Which service worker is in charge (utils/swCapability.ts). This release's
// keeps no account data, so a claim never touches Cache Storage; a probe that
// needs a claim to sweep plays an older one.
vi.mock('../../utils/swCapability', () => ({ controllerKeepsNoAccountData: vi.fn() }))

import api, { clearCSRFToken, expireSession, getCSRFToken, setApiAuthMode, setCSRFToken } from '../../services/api'
import { controllerKeepsNoAccountData } from '../../utils/swCapability'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockedApi = api as any

// Whose offline copies these are (utils/offlineData.ts).
const MARKER = 'offline-data-owner'

const A = { id: 1, username: 'alice', is_admin: false, decimal_separator: null }
const B = { id: 2, username: 'bob', is_admin: false }
const C = { id: 3, username: 'carol', is_admin: false }

const LOGIN_USERS: Record<number, object> = { 1: A, 2: B, 3: C }

// A fake server, routed by method and URL. A queued answer goes first, then
// the route's standing one. 'hold' keeps the request out until the test
// answers it, so the order things land in can be picked.
type Reply = { data: unknown } | { error: unknown } | 'hold'
interface Held {
  key: string
  resolve: (data: unknown) => void
  reject: (error: unknown) => void
}
let queues = new Map<string, Reply[]>()
let standing = new Map<string, Reply>()
let held: Held[] = []
let calls: { key: string; config: unknown }[] = []

function answer(key: string, ...replies: Reply[]): void {
  queues.set(key, [...(queues.get(key) ?? []), ...replies])
}

function always(key: string, reply: Reply): void {
  standing.set(key, reply)
}

function respond(key: string, config: unknown): Promise<unknown> {
  calls.push({ key, config })
  const queue = queues.get(key)
  const reply = queue && queue.length > 0 ? queue.shift() : standing.get(key)
  if (reply === undefined) return Promise.reject(new Error(`no answer for ${key}`))
  if (reply === 'hold') {
    return new Promise((resolve, reject) => {
      held.push({ key, resolve: (data) => resolve({ data }), reject })
    })
  }
  if ('error' in reply) return Promise.reject(reply.error)
  return Promise.resolve({ data: reply.data })
}

// The oldest request still held on this route.
async function nextHeld(key: string): Promise<Held> {
  let found: Held | undefined
  await waitFor(() => {
    found = held.find((request) => request.key === key)
    expect(found).toBeDefined()
  })
  held = held.filter((request) => request !== found)
  return found as Held
}

const count = (key: string): number => calls.filter((call) => call.key === key).length

const settings = (mode: string): Reply => ({ data: { settings: [{ key: 'auth_mode', value: mode }] } })
const rowsFor = (mode: string): unknown => ({ settings: [{ key: 'auth_mode', value: mode }] })
const loginData = (id: number): object => ({
  status: 'authenticated',
  user: LOGIN_USERS[id] ?? C,
  csrf_token: `csrf-${id}`,
})
const loginReply = (id: number): Reply => ({
  data: loginData(id),
})
const UNAUTHORIZED = { response: { status: 401 } }
const OFFLINE = Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' })
// A login POST that never answered: no status, so it may still have set a cookie.
const TIMEOUT = Object.assign(new Error('timeout of 15000ms exceeded'), { code: 'ECONNABORTED' })

// The key a preference saved in another tab writes (Task 8). Hearing it, this
// tab reloads who's signed in.
const PING = 'mygarage:personal-prefs-saved'
function ping(): void {
  act(() => {
    window.dispatchEvent(new StorageEvent('storage', { key: PING, newValue: '1766700000000-1', storageArea: localStorage }))
  })
}

// The CSRF store, as the real helpers keep it. expireSession on /login
// clears it and stays put.
let csrf: string | null = null

type Auth = ReturnType<typeof useAuth>
const latest: { auth: Auth | null } = { auth: null }
const auth = (): Auth => {
  if (!latest.auth) throw new Error('not mounted yet')
  return latest.auth
}
// Every committed render's loading and user, so a moment with neither shows up,
// and the same with the mode, which ProtectedRoute reads too.
let seen: string[] = []
let shownWith: string[] = []

function Probe(): ReactElement {
  const value = useAuth()
  const line = `${value.loading}|${value.user?.id ?? 'none'}`
  const withMode = `${value.loading}|${value.authMode}|${value.user?.id ?? 'none'}`
  const owners = `${value.offlineOwner}|${value.currentOwner()}`
  useEffect(() => {
    latest.auth = value
    seen.push(line)
    shownWith.push(withMode)
  })
  return (
    <>
      <span data-testid="state">{line}</span>
      <span data-testid="mode">{value.authMode}</span>
      <span data-testid="decimal">{String(value.user?.decimal_separator ?? 'null')}</span>
      <span data-testid="owner">{owners}</span>
    </>
  )
}

const state = (): string | null => screen.getByTestId('state').textContent

function boot(): void {
  renderWithQueryClient(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  )
}

async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

interface Outcome<T> {
  state: 'pending' | 'resolved' | 'rejected'
  value?: T
  error?: unknown
}

// Starts a call and records how it ends, without awaiting it.
function track<T>(start: () => Promise<T>): Outcome<T> {
  const outcome: Outcome<T> = { state: 'pending' }
  act(() => {
    start().then(
      (value) => {
        outcome.state = 'resolved'
        outcome.value = value
      },
      (error: unknown) => {
        outcome.state = 'rejected'
        outcome.error = error
      },
    )
  })
  return outcome
}

// Each claim's cache sweep waits for the test once `holding` is on, so a claim
// can be kept out. A claim only sweeps when the marker names someone else.
let sweeps: (() => void)[] = []
let holding = false
// What a held sweep finds once it's let go, and every cached response a sweep deletes.
let lateCaches: string[] = []
let cacheDeletes: string[] = []

// An older worker in charge, so a claim for someone new sweeps its cached
// answers, and every sweep waits for the test.
function holdClaims(): void {
  vi.mocked(controllerKeepsNoAccountData).mockResolvedValue(false)
  holding = true
}

const owner = (): string | null => screen.getByTestId('owner').textContent

async function bootAs(user: typeof A): Promise<void> {
  always('GET /settings/public', settings('local'))
  answer('GET /auth/me', { data: user })
  boot()
  await waitFor(() => expect(state()).toBe(`false|${user.id}`))
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  queues = new Map()
  standing = new Map()
  held = []
  calls = []
  seen = []
  shownWith = []
  latest.auth = null
  csrf = null
  sweeps = []
  holding = false
  lateCaches = []
  cacheDeletes = []
  vi.mocked(controllerKeepsNoAccountData).mockResolvedValue(true)
  mockedApi.get.mockImplementation((url: string, config?: unknown) => respond(`GET ${url}`, config))
  mockedApi.post.mockImplementation((url: string, _body?: unknown, config?: unknown) => respond(`POST ${url}`, config))
  vi.mocked(setCSRFToken).mockImplementation((token: string) => {
    csrf = token
  })
  vi.mocked(getCSRFToken).mockImplementation(() => csrf)
  vi.mocked(clearCSRFToken).mockImplementation(() => {
    csrf = null
  })
  vi.mocked(expireSession).mockImplementation(() => {
    csrf = null
  })
  vi.stubGlobal('caches', {
    keys: (): Promise<string[]> =>
      holding ? new Promise((resolve) => sweeps.push(() => resolve(lateCaches))) : Promise.resolve([]),
    open: () =>
      Promise.resolve({
        keys: () => Promise.resolve([{ url: 'http://localhost:3000/api/vehicles' }]),
        delete: (request: { url: string }) => {
          cacheDeletes.push(request.url)
          return Promise.resolve(true)
        },
      }),
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('one loader decides who is signed in', () => {
  // R-4: a null /auth/me reread the settings through a nested load that waited
  // on the refresh waiting on it. Boot never finished.
  it('P1: a null at boot followed by a login still ends loading', async () => {
    answer('GET /settings/public', settings('local'))
    always('GET /settings/public', settings('oidc'))
    answer('GET /auth/me', { data: null }, 'hold', { data: A })
    answer('POST /auth/login', loginReply(1))
    boot()
    const reconcile = await nextHeld('GET /auth/me')

    const login = track(() => auth().login('alice', 'pw'))

    // red: boot's load was stuck, so loading never ended.
    await waitFor(() => expect(state()).toBe('false|1'))
    await act(async () => reconcile.resolve(A))
    await settle()
    expect(state()).toBe('false|1')
    expect(screen.getByTestId('mode')).toHaveTextContent('oidc')
    expect(login.state).toBe('resolved')
  })

  // R-2: a dropped older read ended loading while the newest was still claiming.
  it('P2: an older load whose claim finishes first never shows nobody', async () => {
    localStorage.setItem(MARKER, '9')
    holdClaims()
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { data: A }, { data: A })
    boot()
    // Boot's answer is in and its claim is out...
    await waitFor(() => expect(sweeps).toHaveLength(1))
    // ...then a reload starts, answers and claims too.
    act(() => void auth().refreshUser())
    await waitFor(() => expect(sweeps).toHaveLength(2))

    // The older claim finishes first.
    await act(async () => sweeps[0]())
    await settle()
    // red
    expect(seen).not.toContain('false|none')

    await act(async () => sweeps[1]())
    await waitFor(() => expect(state()).toBe('false|1'))
    expect(seen).not.toContain('false|none')
  })

  // R-3: a form login didn't register its claim, so boot's late answer ended
  // loading with nobody set.
  it('P3: boot answering while a login is still claiming never shows nobody', async () => {
    localStorage.setItem(MARKER, '9')
    holdClaims()
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold', { data: A })
    answer('POST /auth/login', loginReply(1))
    boot()
    const bootRead = await nextHeld('GET /auth/me')
    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(sweeps).toHaveLength(1))

    await act(async () => bootRead.resolve(A))
    await settle()
    // red
    expect(seen).not.toContain('false|none')

    await act(async () => sweeps[0]())
    await waitFor(() => expect(state()).toBe('false|1'))
    expect(login.state).toBe('resolved')
  })

  // R-5: boot's reread after a null landed a stale 'none' after a login and
  // cleared the new user.
  it("P4: a stale 'none' from boot's reread can't undo a login", async () => {
    answer('GET /settings/public', settings('local'), 'hold')
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { data: null }, { data: A })
    answer('POST /auth/login', loginReply(1))
    boot()
    const reread = await nextHeld('GET /settings/public')
    track(() => auth().login('alice', 'pw'))
    // The user only: the old loader kept loading on while boot's reread was out.
    await waitFor(() => expect(state()).toMatch(/\|1$/))

    await act(async () => reread.resolve(rowsFor('none')))
    await settle()

    // red
    expect(state()).toBe('false|1')
    // Boot's null and the login's own: the dropped boot asks nothing more.
    expect(count('GET /auth/me')).toBe(2)
  })

  // R-8: a failing older read ended loading while the newest was mid-claim.
  it('P5: an older read failing while the newest claims never shows nobody', async () => {
    localStorage.setItem(MARKER, '9')
    holdClaims()
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold', 'hold')
    boot()
    const older = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const newer = await nextHeld('GET /auth/me')
    await act(async () => newer.resolve(A))
    await waitFor(() => expect(sweeps).toHaveLength(1))

    await act(async () => older.reject(OFFLINE))
    await settle()
    // red
    expect(seen).not.toContain('false|none')

    await act(async () => sweeps[0]())
    await waitFor(() => expect(state()).toBe('false|1'))
  })

  // R-9: a newest 401 didn't stop a slower older 200 from setting a user.
  it("P6: an older 200 can't bring back a session the newest read found dead", async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold', 'hold')
    boot()
    const older = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const newer = await nextHeld('GET /auth/me')

    await act(async () => newer.reject(UNAUTHORIZED))
    await act(async () => older.resolve(A))
    await settle()

    // red
    expect(state()).toBe('false|none')
    expect(expireSession).toHaveBeenCalledTimes(1)
  })

  // R-10: a load sent while logout's POST was out answered after it.
  it('P7: a load that answers after a logout signs nobody back in', async () => {
    await bootAs(A)
    answer('POST /auth/logout', 'hold')
    answer('GET /auth/me', 'hold')
    const logout = track(() => auth().logout())
    const post = await nextHeld('POST /auth/logout')
    act(() => void auth().refreshUser())
    const me = await nextHeld('GET /auth/me')

    await act(async () => post.resolve({}))
    await act(async () => me.resolve(A))
    await settle()

    // red
    expect(state()).toBe('false|none')
    expect(logout.value).toBe(true)
  })

  // R-11: a refresh whose snapshot said 'none' dropped the user on its word alone.
  it("P8: a stale 'none' from a refresh gets a second look before anyone's dropped", async () => {
    await bootAs(A)
    always('GET /auth/me', { data: A })
    answer('GET /settings/public', settings('none'), settings('local'))

    await act(async () => auth().refreshPublicSettings())
    await settle()

    // red
    expect(state()).toBe('false|1')
    expect(screen.getByTestId('mode')).toHaveTextContent('local')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['local'])
    // Boot, the refresh, and the load's own look.
    expect(count('GET /settings/public')).toBe(3)
  })

  it('P8b: when that second look fails it goes on the mode it already had', async () => {
    await bootAs(A)
    always('GET /auth/me', { data: A })
    answer('GET /settings/public', settings('none'), { error: OFFLINE })

    await act(async () => auth().refreshPublicSettings())
    await settle()

    // red
    expect(state()).toBe('false|1')
    expect(screen.getByTestId('mode')).toHaveTextContent('local')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['local'])
    expect(count('GET /auth/me')).toBe(2)
  })

  // Behaviour kept (exempt from the red check): a real switch to 'none' still lands.
  it("P8c: a refresh that finds 'none' and a second look that agrees signs nobody in", async () => {
    await bootAs(A)
    answer('GET /settings/public', settings('none'), settings('none'))

    await act(async () => auth().refreshPublicSettings())
    await settle()

    expect(state()).toBe('false|none')
    expect(screen.getByTestId('mode')).toHaveTextContent('none')
    expect(localStorage.getItem(MARKER)).toBe('local')
  })

  // D6: a null means sign-in was off when the server answered. Settings still
  // say it's on, so ask once more.
  it('P9: a null with sign-in still on asks again and takes that user', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { data: null }, { data: A })
    boot()

    // red
    await waitFor(() => expect(state()).toBe('false|1'))
    expect(count('GET /auth/me')).toBe(2)
  })

  // Exempt: two nulls in a row are nobody, and it stops there.
  it('P9b: two nulls in a row sign nobody in after exactly two reads', async () => {
    always('GET /settings/public', settings('local'))
    always('GET /auth/me', { data: null })
    boot()

    await waitFor(() => expect(state()).toBe('false|none'))
    await settle()
    expect(count('GET /auth/me')).toBe(2)
  })

  // R-13: a login POST still out when logout succeeded set a fresh cookie after it.
  it('P10: a logout waits for a login POST that is still out', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    always('GET /auth/me', { data: A })
    answer('POST /auth/login', 'hold')
    answer('POST /auth/logout', { data: {} })

    const login = track(() => auth().login('alice', 'pw'))
    const post = await nextHeld('POST /auth/login')
    const logout = track(() => auth().logout())
    await settle()
    // red: the logout POST went out at once.
    expect(calls.filter((call) => call.key.startsWith('POST')).map((call) => call.key)).toEqual(['POST /auth/login'])

    await act(async () => post.resolve(loginData(1)))
    await waitFor(() => expect(logout.state).toBe('resolved'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()

    expect(calls.filter((call) => call.key.startsWith('POST')).map((call) => call.key)).toEqual([
      'POST /auth/login',
      'POST /auth/logout',
    ])
    expect(state()).toBe('false|none')
    expect(csrf).toBeNull()
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  // R-18: a stalled POST would hold that queue forever, so both carry a deadline.
  it('P10b: a login POST that times out still lets the logout behind it through', async () => {
    await bootAs(A)
    answer('POST /auth/login', 'hold')
    answer('POST /auth/logout', { data: {} })
    const login = track(() => auth().login('alice', 'pw'))
    const post = await nextHeld('POST /auth/login')
    const logout = track(() => auth().logout())

    await act(async () =>
      post.reject(Object.assign(new Error('timeout of 15000ms exceeded'), { code: 'ECONNABORTED' })),
    )
    await waitFor(() => expect(logout.state).toBe('resolved'))

    expect(logout.value).toBe(true)
    expect(login.state).toBe('rejected')
    expect(state()).toBe('false|none')
    const posts = calls.filter((call) => call.key.startsWith('POST'))
    expect(posts.map((call) => call.key)).toEqual(['POST /auth/login', 'POST /auth/logout'])
    // red: neither carried a timeout.
    for (const post of posts) expect(post.config).toMatchObject({ timeout: 15_000 })
  })

  // R-14: a login that beat boot's settings read published under the initial 'none'.
  it("P11: a login that beats boot's settings read records the mode from its own", async () => {
    answer('GET /settings/public', 'hold')
    always('GET /settings/public', settings('oidc'))
    answer('GET /auth/me', { data: A })
    answer('POST /auth/login', loginReply(1))
    boot()
    const bootRead = await nextHeld('GET /settings/public')

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('resolved'))

    // red
    expect(screen.getByTestId('mode')).toHaveTextContent('oidc')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['oidc'])
    expect(localStorage.getItem(MARKER)).toBe('1')

    await act(async () => bootRead.resolve(rowsFor('local')))
    await settle()
    expect(state()).toBe('false|1')
    expect(screen.getByTestId('mode')).toHaveTextContent('oidc')
    // Only the login's: boot was dropped before it got that far.
    expect(count('GET /auth/me')).toBe(1)
  })

  // R-15: the saves went on before the claim, so one landing during it was lost.
  it('P12: a save that lands while a reload is claiming survives it', async () => {
    await bootAs(A)
    localStorage.setItem(MARKER, '9')
    holdClaims()
    answer('GET /auth/me', { data: A })
    act(() => void auth().refreshUser())
    await waitFor(() => expect(sweeps).toHaveLength(1))

    act(() => auth().applySaved({ ...A, decimal_separator: ',' } as unknown as Parameters<Auth['applySaved']>[0], 'decimal_separator'))
    await act(async () => sweeps[0]())
    await settle()

    // red
    expect(screen.getByTestId('decimal')).toHaveTextContent(',')
    expect(state()).toBe('false|1')
  })

  it("P12: another account's reload never takes that save", async () => {
    await bootAs(A)
    localStorage.setItem(MARKER, '9')
    holdClaims()
    answer('GET /auth/me', { data: { ...B, decimal_separator: null } })
    act(() => void auth().refreshUser())
    await waitFor(() => expect(sweeps).toHaveLength(1))

    act(() => auth().applySaved({ ...A, decimal_separator: ',' } as unknown as Parameters<Auth['applySaved']>[0], 'decimal_separator'))
    await act(async () => sweeps[0]())
    await settle()

    expect(state()).toBe('false|2')
    expect(screen.getByTestId('decimal')).toHaveTextContent('null')
  })

  // R1-M1: a login overtaken by a mode switch resolved with a user it never set.
  it('P13: a login overtaken by a mode switch waits for it and reports its user', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', 'hold', 'hold')
    const login = track(() => auth().login('alice', 'pw'))
    const own = await nextHeld('GET /auth/me')

    always('GET /settings/public', settings('oidc'))
    act(() => void auth().refreshPublicSettings())
    const winner = await nextHeld('GET /auth/me')

    await act(async () => own.resolve(A))
    await settle()
    // red: it resolved on its own read.
    expect(login.state).toBe('pending')

    await act(async () => winner.resolve(A))
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(login.value).toMatchObject({ status: 'authenticated', user: { id: 1 } })
    expect(state()).toBe('false|1')
  })

  it('P13: a login overtaken by a switch that signs nobody in rejects', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', 'hold')
    const login = track(() => auth().login('alice', 'pw'))
    const own = await nextHeld('GET /auth/me')

    always('GET /settings/public', settings('none'))
    await act(async () => auth().refreshPublicSettings())
    await act(async () => own.resolve(A))
    await waitFor(() => expect(login.state).not.toBe('pending'))

    // red
    expect(login.state).toBe('rejected')
    expect(state()).toBe('false|none')
  })

  // R1-M1/R2: overtaken, its own retry fails, but the winner set the token's account.
  it("P13b: an overtaken login whose own read fails still resolves with the winner's user", async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED }, 'hold', 'hold')
    answer('POST /auth/login', loginReply(1))
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    const login = track(() => auth().login('alice', 'pw'))
    const own = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const winner = await nextHeld('GET /auth/me')

    await act(async () => own.reject(OFFLINE))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 80))
    })
    // red (with the line below): no retry once something newer took over. It
    // has no deadline, so it could only hold the form up.
    expect(count('GET /auth/me')).toBe(3)
    await act(async () => winner.resolve(A))

    // red: the failed retry rejected the login.
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(login.value).toMatchObject({ status: 'authenticated', user: { id: 1 } })
  })

  // R1-M2: login's second failure while boot was overtaken left loading on.
  it('P14: a login whose reads fail while boot is still out ends loading', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold', { error: OFFLINE }, { error: OFFLINE })
    answer('POST /auth/login', loginReply(1))
    boot()
    await nextHeld('GET /auth/me')

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    // red
    await waitFor(() => expect(state()).toBe('false|none'))
  })

  // R-17: signed in as A, a sign-in as B that fails left A up under B's cookie.
  it('P14b: signing in as someone else whose reads 401 leaves nobody, and drops the CSRF token', async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', { error: UNAUTHORIZED }, { error: UNAUTHORIZED })

    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    // red
    expect(state()).toBe('false|none')
    expect(csrf).toBeNull()
    expect(expireSession).toHaveBeenCalledTimes(1)
  })

  it("P14c: and when the second read is a network error, nobody, but B's CSRF token stays", async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', { error: UNAUTHORIZED }, { error: OFFLINE })

    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    // red
    expect(state()).toBe('false|none')
    expect(csrf).toBe('csrf-2')
    expect(expireSession).not.toHaveBeenCalled()
  })

  // R3-H1: a reload that overtook B's login and then failed kept A up.
  it("P14d: A comes off screen the moment B's POST answers, whatever overtakes it", async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', 'hold', 'hold')
    const login = track(() => auth().login('bob', 'pw'))
    const own = await nextHeld('GET /auth/me')

    // red
    expect(state()).toBe('false|none')

    act(() => void auth().refreshUser())
    const winner = await nextHeld('GET /auth/me')
    await act(async () => own.resolve(B))
    await act(async () => winner.reject(OFFLINE))
    await waitFor(() => expect(login.state).toBe('rejected'))
    expect(state()).toBe('false|none')
  })

  // Exempt: signing in again as the same account keeps it on screen.
  it('P14e: signing in again as A keeps A up the whole way', async () => {
    await bootAs(A)
    seen = []
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', { data: A })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('resolved'))

    expect(seen.length).toBeGreaterThan(0)
    expect(seen.every((line) => line.endsWith('|1'))).toBe(true)
  })

  // R3-H2: B's late /auth/me answered for C's cookie, and B took it as its own.
  it("P13c: a login overtaken by another login rejects when the late answer isn't its account", async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED }, 'hold', { data: C })
    answer('POST /auth/login', loginReply(2), loginReply(3))
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    const loginB = track(() => auth().login('bob', 'pw'))
    const late = await nextHeld('GET /auth/me')
    const loginC = track(() => auth().login('carol', 'pw'))
    await waitFor(() => expect(loginC.state).toBe('resolved'))

    await act(async () => late.resolve(C))
    await waitFor(() => expect(loginB.state).not.toBe('pending'))

    // red
    expect(loginB.state).toBe('rejected')
    expect(loginC.value).toMatchObject({ status: 'authenticated', user: { id: 3 } })
    expect(state()).toBe('false|3')
  })

  // D3 + D6: login's own null runs the same reconcile, and the mode comes from that.
  it('P15: a null on login rereads the settings and takes the mode from them', async () => {
    answer('GET /settings/public', settings('local'), settings('local'), settings('none'))
    answer('GET /auth/me', { error: UNAUTHORIZED }, { data: null })
    answer('POST /auth/login', loginReply(1))
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).not.toBe('pending'))

    // red
    expect(screen.getByTestId('mode')).toHaveTextContent('none')
    expect(count('GET /settings/public')).toBe(3)
    expect(login.state).toBe('rejected')
  })

  // R-21: a dropped refreshUser resolved before the newer load set its user.
  it('P16: a refreshUser overtaken by a mode switch resolves only once that switch is done', async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold', 'hold')
    const reload = track(() => auth().refreshUser())
    const first = await nextHeld('GET /auth/me')

    always('GET /settings/public', settings('oidc'))
    act(() => void auth().refreshPublicSettings())
    const second = await nextHeld('GET /auth/me')

    await act(async () => first.resolve(A))
    await settle()
    // red
    expect(reload.state).toBe('pending')

    await act(async () => second.resolve(A))
    await waitFor(() => expect(reload.state).toBe('resolved'))
    expect(screen.getByTestId('mode')).toHaveTextContent('oidc')
  })

  // A dropped refreshUser follows the newest load, even one that starts while it waits.
  it('P16b: a waiting refreshUser keeps waiting when an even newer load starts', async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold', 'hold', 'hold')
    const reload = track(() => auth().refreshUser())
    const first = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const second = await nextHeld('GET /auth/me')
    await act(async () => first.resolve(A))
    act(() => void auth().refreshUser())
    const third = await nextHeld('GET /auth/me')

    await act(async () => second.resolve(A))
    await settle()
    expect(reload.state).toBe('pending')

    await act(async () => third.resolve(A))
    await waitFor(() => expect(reload.state).toBe('resolved'))
  })

  // R-20: clearing A without moving the marker left other tabs showing A.
  it('P17: signing in as B moves the offline marker off A when the POST answers', async () => {
    await bootAs(A)
    expect(localStorage.getItem(MARKER)).toBe('1')
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', 'hold', { error: OFFLINE })
    const login = track(() => auth().login('bob', 'pw'))
    const own = await nextHeld('GET /auth/me')

    // red
    expect(localStorage.getItem(MARKER)).toBeNull()

    await act(async () => own.reject(OFFLINE))
    await waitFor(() => expect(login.state).toBe('rejected'))
  })

  // Exempt (kept behaviour): a dropped load stops at its late answer, even a null.
  it("P18: a dropped load whose late answer is null doesn't go for another look", async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold', { data: A })
    act(() => void auth().refreshUser())
    const stale = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    await waitFor(() => expect(count('GET /auth/me')).toBe(3))
    await settle()
    const before = count('GET /settings/public')

    await act(async () => stale.resolve(null))
    await settle()

    expect(count('GET /settings/public')).toBe(before)
    expect(state()).toBe('false|1')
  })

  // Codex proof list: a caller's promise through a null reconcile, not just boot's spinner.
  // Exempt from the baseline check: the old loader never reconciled a reload.
  it('P1b: a refreshUser whose null reconcile is overtaken by a login still settles', async () => {
    await bootAs(A)
    always('GET /settings/public', settings('oidc'))
    answer('GET /auth/me', { data: null }, 'hold', { data: A })
    answer('POST /auth/login', loginReply(1))
    const reload = track(() => auth().refreshUser())
    const reconcile = await nextHeld('GET /auth/me')
    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('resolved'))

    await act(async () => reconcile.resolve(A))
    await waitFor(() => expect(reload.state).toBe('resolved'))
    expect(state()).toBe('false|1')
  })

  // Exempt (kept behaviour): a null whose reread fails keeps whoever is up.
  it('P9c: a null whose reread fails keeps whoever is up', async () => {
    await bootAs(A)
    answer('GET /auth/me', { data: null })
    answer('GET /settings/public', settings('local'), { error: OFFLINE })

    await act(async () => auth().refreshUser())
    await settle()

    expect(state()).toBe('false|1')
    expect(count('GET /auth/me')).toBe(2)
  })

  // Codex R1-H1: the waiter sat on B, an overtaken load whose request was still
  // out, though C, the newest, had finished. Red on 1d19732a.
  it('P16c: a waiting refreshUser settles once the newest is done, even with an overtaken one still out', async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold', 'hold', { data: A })
    const reload = track(() => auth().refreshUser())
    const first = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const second = await nextHeld('GET /auth/me')
    await act(async () => first.resolve(A))
    act(() => void auth().refreshUser())
    await waitFor(() => expect(count('GET /auth/me')).toBe(4))

    // red
    await waitFor(() => expect(reload.state).toBe('resolved'))
    await act(async () => second.resolve(A))
    await settle()
    expect(state()).toBe('false|1')
  })

  // Codex R1-H2: the old cookie can still go out before the new one's applied,
  // and that /auth/me answers for A. It was put back on screen, marker and all.
  it('P19: a login whose first read still answers for the old account retries and takes its own', async () => {
    await bootAs(A)
    seen = []
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', { data: A }, { data: B })

    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).not.toBe('pending'))

    // red
    expect(login.state).toBe('resolved')
    expect(login.value).toMatchObject({ status: 'authenticated', user: { id: 2 } })
    expect(state()).toBe('false|2')
    expect(localStorage.getItem(MARKER)).toBe('2')
    // A never came back once the POST took it down.
    expect(seen).toContain('false|none')
    expect(seen.slice(seen.indexOf('false|none')).some((line) => line.endsWith('|1'))).toBe(false)
  })

  it("P19b: and when both reads answer for the old account, nobody, and A's marker stays gone", async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', { data: A }, { data: A })

    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    expect(state()).toBe('false|none')
    // red
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  // Codex R1-H3: the CSRF check threw inside the cookie turn, before the epoch
  // moved or A came down, so A stayed up under B's cookie.
  it("P20: a CSRF store that fails after B's POST still takes A down", async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(2))
    vi.mocked(getCSRFToken).mockImplementation(() => 'something else')
    const logged = silenceConsoleError()
    try {
      const login = track(() => auth().login('bob', 'pw'))
      await waitFor(() => expect(login.state).toBe('rejected'))

      // red
      expect(state()).toBe('false|none')
      expect(localStorage.getItem(MARKER)).toBeNull()
      expect((login.error as Error).message).toMatch(/initialize session/)
    } finally {
      logged.mockRestore()
    }
  })

  // Codex R1-M3: logout's Cache Storage sweep sat inside the cookie queue with
  // no bound, so a login behind it never sent its POST. #332 offline-cache
  // plan: logout doesn't wait on the sweep at all now.
  it('P21: a logout whose cache sweep hangs lets a queued login straight through', async () => {
    await bootAs(A)
    holdClaims()
    answer('POST /auth/logout', { data: {} })
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', { data: B })
    const logout = track(() => auth().logout())
    await waitFor(() => expect(sweeps).toHaveLength(1))
    holding = false
    const login = track(() => auth().login('bob', 'pw'))

    // red (983fdd2b): the login waited out the logout's 15 s bound.
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(logout.value).toBe(true)
    expect(state()).toBe('false|2')

    // Codex R2-M3: the logout's sweep wakes up after B's claim. What's
    // cached now is B's, so it deletes nothing.
    lateCaches = ['mygarage-runtime-x']
    await act(async () => sweeps.shift()?.())
    await settle()
    expect(cacheDeletes).toEqual([])
  })

  // Fable F-3, then Codex R3-H1: with Cache Storage stuck for good under an
  // older worker, the login's own claim can't clear A's cached answers. Its
  // bound runs out and B goes up anyway: accepted for the seconds an older
  // worker stays in charge after an upgrade (offline-cache plan, residuals).
  it('P21b: under an older worker, a Cache Storage that never answers holds the login 15 s, then signs B in', async () => {
    await bootAs(A)
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      holdClaims()
      answer('POST /auth/logout', { data: {} })
      answer('POST /auth/login', loginReply(2))
      answer('GET /auth/me', { data: B })
      const logout = track(() => auth().logout())
      await waitFor(() => expect(sweeps).toHaveLength(1))
      const login = track(() => auth().login('bob', 'pw'))
      // B's claim sweeps too, and that one's stuck as well.
      await waitFor(() => expect(sweeps).toHaveLength(2))
      await settle()
      expect(login.state).toBe('pending')

      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000)
      })

      // red (983fdd2b): it gave up and rejected.
      await waitFor(() => expect(login.state).toBe('resolved'))
      expect(logout.value).toBe(true)
      expect(state()).toBe('false|2')
      expect(localStorage.getItem(MARKER)).toBe('2')
    } finally {
      vi.useRealTimers()
    }
  })

  // The same at boot: B's cookie, A's copies still marked, an older worker
  // and a sweep that never finishes. Loading ends with B after the bound.
  it("P27: a boot whose claim can't clear the last account's cached answers shows B once the bound runs out", async () => {
    localStorage.setItem(MARKER, '1')
    holdClaims()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      always('GET /settings/public', settings('local'))
      answer('GET /auth/me', { data: B })
      boot()
      await waitFor(() => expect(sweeps).toHaveLength(1))
      await settle()
      expect(seen).not.toContain('false|2')

      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000)
      })

      // red (983fdd2b): nobody, and the marker gone.
      await waitFor(() => expect(state()).toBe('false|2'))
      expect(localStorage.getItem(MARKER)).toBe('2')
    } finally {
      vi.useRealTimers()
    }
  })

  // #332 offline-cache plan: this release's worker keeps no account data, so
  // nothing about signing in waits on Cache Storage.
  it('P28: with this release\'s worker in charge, a Cache Storage that never answers holds nothing up', async () => {
    localStorage.setItem(MARKER, '1')
    holding = true
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { data: B })
    answer('POST /auth/logout', { data: {} })
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', { data: A })

    // red (983fdd2b): boot's claim waited on the sweep.
    boot()
    await waitFor(() => expect(state()).toBe('false|2'))
    const logout = track(() => auth().logout())
    await waitFor(() => expect(logout.state).toBe('resolved'))
    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('resolved'))

    expect(state()).toBe('false|1')
    expect(sweeps).toEqual([])
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  // Fable F-1: the mode went up before the user, and ProtectedRoute sends an
  // enabled mode with nobody set to /login. An admin switching sign-in back on
  // with a live cookie landed on the login form, signed in.
  it('P22: turning sign-in back on never shows the enabled mode before the user', async () => {
    answer('GET /settings/public', settings('none'))
    boot()
    await waitFor(() => expect(screen.getByTestId('mode')).toHaveTextContent('none'))
    await settle()
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold')
    shownWith = []

    act(() => void auth().refreshUser())
    const me = await nextHeld('GET /auth/me')
    await settle()

    // red
    expect(shownWith).not.toContain('false|local|none')
    await act(async () => me.resolve(A))
    await waitFor(() => expect(state()).toBe('false|1'))
    expect(screen.getByTestId('mode')).toHaveTextContent('local')
    expect(shownWith).not.toContain('false|local|none')
  })

  // Fable confirm F-4: the reverse of P22. Nobody goes up before the mode
  // drops to 'none', so this is safe only while nothing real awaits between.
  it('P22b: turning sign-in off never shows the enabled mode with nobody set', async () => {
    await bootAs(A)
    always('GET /settings/public', settings('none'))
    shownWith = []

    // Not one act() around the lot: that holds every render to the end, and
    // the moment this pins would never show.
    act(() => void auth().refreshPublicSettings())
    await waitFor(() => expect(screen.getByTestId('mode')).toHaveTextContent('none'))
    await settle()

    expect(state()).toBe('false|none')
    expect(shownWith).not.toContain('false|local|none')
  })

  // Fable F-2: logout took the epoch before its POST, so one the server never
  // heard had already dropped the reload in flight.
  it("P23: a sign-out the server never heard drops nothing that's in flight", async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold')
    answer('POST /auth/logout', { error: OFFLINE })
    const reload = track(() => auth().refreshUser())
    const me = await nextHeld('GET /auth/me')
    const logged = silenceConsoleError()
    try {
      const logout = track(() => auth().logout())
      await waitFor(() => expect(logout.state).toBe('resolved'))
      expect(logout.value).toBe(false)
    } finally {
      logged.mockRestore()
    }

    await act(async () => me.resolve({ ...A, decimal_separator: ',' }))
    await waitFor(() => expect(reload.state).toBe('resolved'))

    // red
    expect(screen.getByTestId('decimal')).toHaveTextContent(',')
    expect(state()).toBe('false|1')
  })

  // Fable F-3: login's settings read failed, it guessed 'local' and kept it,
  // though nothing confirmed it. Protected pages then went to /login.
  it("P24: a guessed mode nothing confirmed doesn't stick", async () => {
    answer('GET /settings/public', settings('none'))
    boot()
    await waitFor(() => expect(screen.getByTestId('mode')).toHaveTextContent('none'))
    always('GET /settings/public', { error: OFFLINE })
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', { data: null })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()

    // red
    expect(screen.getByTestId('mode')).toHaveTextContent('none')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['none'])
  })

  // A response that names no account says nothing about whose cookie it is, so
  // a login that then can't confirm anyone takes whoever was up down.
  it('P14f: a login that names no account and whose reads fail leaves nobody', async () => {
    await bootAs(A)
    answer('POST /auth/login', { data: { status: 'authenticated', csrf_token: 'c' } })
    answer('GET /auth/me', { error: OFFLINE }, { error: OFFLINE })

    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    expect(state()).toBe('false|none')
  })

  // Codex R2-H1: login's guess went on record before anything confirmed it,
  // and a reload that overtook it fell back to the guess. A sign-in-off
  // instance then sent everyone to /login.
  it("P25: a login's guessed mode can't stick through a reload that overtakes it", async () => {
    answer('GET /settings/public', settings('none'))
    boot()
    await waitFor(() => expect(screen.getByTestId('mode')).toHaveTextContent('none'))
    await settle()
    always('GET /settings/public', { error: OFFLINE })
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', 'hold', { data: null })

    const login = track(() => auth().login('alice', 'pw'))
    const own = await nextHeld('GET /auth/me')
    const reload = track(() => auth().refreshUser())
    await waitFor(() => expect(reload.state).toBe('resolved'))
    // Sign-in's off, so the server answers nobody.
    await act(async () => own.resolve(null))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()

    // red (13b697ba)
    expect(screen.getByTestId('mode')).toHaveTextContent('none')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['none'])
    expect(state()).toBe('false|none')
  })

  // Fable confirm F-1: the token read sat between begin() and the try, so a
  // 2xx with no body threw past the end and the login never ended. A boot it
  // dropped then kept loading on for good.
  it('P26: a login whose POST answers with no body rejects and loading still ends', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold')
    boot()
    const bootMe = await nextHeld('GET /auth/me')
    answer('POST /auth/login', { data: null })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await act(async () => bootMe.reject(UNAUTHORIZED))
    await settle()

    // red (13b697ba)
    expect(state()).toBe('false|none')
  })

  // R2-H1's other half: a user answering a guessed login means sign-in's on,
  // so that mode goes on record. Without it the user's up under 'none'.
  it('P25b: a guessed mode goes on record once a user answers', async () => {
    always('GET /settings/public', { error: OFFLINE })
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', { data: A })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('resolved'))

    expect(state()).toBe('false|1')
    expect(screen.getByTestId('mode')).toHaveTextContent('local')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['local'])
  })

  // And a guess that a null and the reread correct is a guess no more: the
  // reread's mode goes on record.
  it("P25c: a guessed login that the reread says is off records 'none'", async () => {
    await bootAs(A)
    answer('GET /settings/public', { error: OFFLINE }, settings('none'))
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', { data: null })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()

    expect(state()).toBe('false|none')
    expect(screen.getByTestId('mode')).toHaveTextContent('none')
    expect(vi.mocked(setApiAuthMode).mock.lastCall).toEqual(['none'])
  })

  // #332 offline-cache plan, D4: a login releases the marker when its POST
  // answers unless it names this login's account already, whoever this tab had
  // up. Taking another account off screen is its own rule.
  it('P29: signing in as B over A, with the marker already on B, takes A down and keeps the marker', async () => {
    await bootAs(A)
    // Another tab signed in as B, and this one hasn't heard yet.
    localStorage.setItem(MARKER, '2')
    localStorage.setItem('vehicle-cache-2-VIN1', 'b-copy')
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', 'hold')
    const login = track(() => auth().login('bob', 'pw'))
    const own = await nextHeld('GET /auth/me')

    expect(state()).toMatch(/\|none$/)
    // red (983fdd2b): a different account up here released it.
    expect(localStorage.getItem(MARKER)).toBe('2')

    await act(async () => own.resolve(B))
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(state()).toBe('false|2')
    // B's claim found its own marker, so B's copies stay.
    expect(localStorage.getItem('vehicle-cache-2-VIN1')).toBe('b-copy')
  })

  it('P30: a login that names no account releases the marker, even with nobody up', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    localStorage.setItem(MARKER, '1')
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    answer('POST /auth/login', { data: { status: 'authenticated', csrf_token: 'csrf-x' } })
    answer('GET /auth/me', 'hold')
    const login = track(() => auth().login('who', 'pw'))
    const own = await nextHeld('GET /auth/me')

    // red (983fdd2b): nobody was up here, so nothing released it.
    expect(localStorage.getItem(MARKER)).toBeNull()

    await act(async () => own.resolve(B))
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(localStorage.getItem(MARKER)).toBe('2')
  })

  it('P31: a login with nobody up releases a marker that names someone else', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    localStorage.setItem(MARKER, '1')
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', 'hold')
    const login = track(() => auth().login('bob', 'pw'))
    const own = await nextHeld('GET /auth/me')

    // red (983fdd2b)
    expect(localStorage.getItem(MARKER)).toBeNull()

    await act(async () => own.resolve(B))
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(localStorage.getItem(MARKER)).toBe('2')
  })

  // Preservation (Fable confirm F-4): green on 983fdd2b too. With sign-in off
  // the copies are the open instance's, the same for whoever signs in.
  it("P32: a form login with sign-in off keeps the open instance's copies", async () => {
    always('GET /settings/public', settings('none'))
    boot()
    await waitFor(() => expect(localStorage.getItem(MARKER)).toBe('local'))
    await settle()
    localStorage.setItem('vehicle-cache-local-VIN1', 'open-copy')
    answer('POST /auth/login', loginReply(1))

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).not.toBe('pending'))
    await settle()

    // A release on the POST would have sent the claim after it through a wipe.
    expect(localStorage.getItem(MARKER)).toBe('local')
    expect(localStorage.getItem('vehicle-cache-local-VIN1')).toBe('open-copy')
    // Fable F-2: the login's tail cleared nobody and took the owner with it,
    // so no page read or kept a copy for the rest of the tab's life.
    // red (76355656)
    expect(owner()).toBe('local|local')
  })

  // D4: the pages read whose copies they are from the context. The value and
  // the live getter follow every adopt, a switch taking the last account down,
  // and a logout.
  it('P33: offlineOwner and currentOwner follow sign-in, a switch and logout', async () => {
    await bootAs(A)
    // red (983fdd2b): neither existed.
    expect(owner()).toBe('1|1')
    // Fable F-7: pages put the getter in their load's dependencies, so a new
    // one per render would reload them every time the provider renders.
    const getter = auth().currentOwner

    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', 'hold')
    const login = track(() => auth().login('bob', 'pw'))
    const own = await nextHeld('GET /auth/me')
    expect(owner()).toBe('null|null')
    await act(async () => own.resolve(B))
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(owner()).toBe('2|2')

    answer('POST /auth/logout', { data: {} })
    const logout = track(() => auth().logout())
    await waitFor(() => expect(logout.state).toBe('resolved'))
    expect(owner()).toBe('null|null')
    expect(auth().currentOwner).toBe(getter)
  })

  it("P33b: with sign-in off the owner is 'local'", async () => {
    always('GET /settings/public', settings('none'))
    boot()
    await waitFor(() => expect(owner()).toBe('local|local'))
  })

  it('P33c: a boot that finds nobody signed in has no owner', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    expect(owner()).toBe('null|null')
  })

  // Preservation: green on 983fdd2b. P26 with the body missing outright.
  it('P26b: a login whose POST answers with no data at all rejects and loading still ends', async () => {
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', { error: UNAUTHORIZED })
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    answer('POST /auth/login', { data: undefined })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()
    expect(state()).toBe('false|none')
  })

  // Codex R1-H1: a POST that never answers (the 15 s timeout, a dropped
  // connection) may still have set B's cookie. A stayed up and kept filing
  // whatever the cookie answered under A. Confirm round: a reload to find out
  // who it is could publish an account while a retry's POST was out, so there's
  // none; the form shows the error and a retry settles it.
  it('P34: a login POST that gets no answer takes A down and lets go of the marker', async () => {
    await bootAs(A)
    answer('POST /auth/login', { error: TIMEOUT })
    const reads = count('GET /auth/me')
    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    expect(login.error).toBe(TIMEOUT)
    await settle()

    // red (76355656): A stayed up with the marker on A.
    expect(localStorage.getItem(MARKER)).toBeNull()
    expect(state()).toBe('false|none')
    expect(count('GET /auth/me')).toBe(reads)
  })

  // Preservation: a POST the server answered with an error set no cookie.
  it('P34b: a login the server turns down keeps A up and the marker on A', async () => {
    await bootAs(A)
    answer('POST /auth/login', { error: UNAUTHORIZED })
    const before = count('GET /auth/me')
    const login = track(() => auth().login('bob', 'wrong'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()

    expect(state()).toBe('false|1')
    expect(localStorage.getItem(MARKER)).toBe('1')
    expect(count('GET /auth/me')).toBe(before)
  })

  // Preservation of the open instance: with sign-in off the copies aren't
  // anyone's, so an unanswered login leaves them and the marker be.
  it("P34c: with sign-in off, a login POST that gets no answer keeps the open instance's copies", async () => {
    always('GET /settings/public', settings('none'))
    boot()
    await waitFor(() => expect(localStorage.getItem(MARKER)).toBe('local'))
    await settle()
    localStorage.setItem('vehicle-cache-local-VIN1', 'open-copy')
    answer('POST /auth/login', { error: TIMEOUT })

    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()

    expect(localStorage.getItem(MARKER)).toBe('local')
    expect(localStorage.getItem('vehicle-cache-local-VIN1')).toBe('open-copy')
    expect(owner()).toBe('local|local')
  })

  // Task 8 R1-H1: a preference saved in another tab starts a reload here. Its
  // /auth/me went out under the old cookie, so once a login POST gets no answer
  // it mustn't put the last account back or claim its copies.
  it("P35: a ping's reload that answers after a login POST got no answer never brings A back", async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold')
    ping()
    const late = await nextHeld('GET /auth/me')
    answer('POST /auth/login', { error: TIMEOUT })
    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))
    await settle()
    expect(state()).toBe('false|none')
    expect(localStorage.getItem(MARKER)).toBeNull()

    await act(async () => late.resolve(A))
    await settle()

    // red: the reload was still the newest, so it put A back and claimed the marker.
    expect(state()).toBe('false|none')
    expect(localStorage.getItem(MARKER)).toBeNull()
    expect(screen.getByTestId('mode')).toHaveTextContent('local')
  })

  // Codex R2-M1: taking over from boot before it knew the mode showed sign-in
  // as off, so ProtectedRoute let anyone in. Boot hasn't asked who's in yet
  // then, so it gets to finish.
  it('P35c: a login POST with no answer before boot knows the mode still ends on that mode, behind the login page', async () => {
    answer('GET /settings/public', 'hold')
    always('GET /settings/public', settings('local'))
    always('GET /auth/me', { error: UNAUTHORIZED })
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
        <MemoryRouter>
          <Routes>
            <Route path="/login" element={<p>login page</p>} />
            <Route element={<ProtectedRoute />}>
              <Route path="/" element={<p>garage page</p>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )
    const bootRead = await nextHeld('GET /settings/public')
    answer('POST /auth/login', { error: TIMEOUT })
    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    await act(async () => bootRead.resolve(rowsFor('local')))
    await settle()

    // red: the login took over, boot's answer was dropped, and the mode read none.
    expect(screen.getByTestId('mode')).toHaveTextContent('local')
    expect(state()).toBe('false|none')
    expect(screen.getByText('login page')).toBeInTheDocument()
    expect(screen.queryByText('garage page')).not.toBeInTheDocument()
  })

  // Preservation: a POST the server turned down set no cookie, so the ping's
  // reload still lands, with whatever the other tab changed.
  it("P35b: a ping's reload still lands after a login the server turned down", async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold')
    ping()
    const late = await nextHeld('GET /auth/me')
    answer('POST /auth/login', { error: UNAUTHORIZED })
    const login = track(() => auth().login('bob', 'wrong'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    await act(async () => late.resolve({ ...A, decimal_separator: ',' }))
    await settle()

    expect(state()).toBe('false|1')
    expect(screen.getByTestId('decimal')).toHaveTextContent(',')
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  // Regression guard: a ping during a sign-in as the account already up. The
  // reload is newest and finds the same account, so that's who the login reports.
  it('P36: a ping during a sign-in as the same account ends on that account, its token and its marker', async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', 'hold', 'hold')
    const login = track(() => auth().login('alice', 'pw'))
    const own = await nextHeld('GET /auth/me')
    ping()
    const reload = await nextHeld('GET /auth/me')

    await act(async () => own.resolve(A))
    await act(async () => reload.resolve(A))
    await waitFor(() => expect(login.state).toBe('resolved'))
    await settle()

    expect(state()).toBe('false|1')
    expect(csrf).toBe('csrf-1')
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  // Regression guard: the ping's read went out under the old cookie and comes
  // back 401 after the sign-in. The login is newest, so the session stays.
  it("P36b: a ping's late 401 after a sign-in leaves the new session up", async () => {
    await bootAs(A)
    answer('GET /auth/me', 'hold')
    ping()
    const late = await nextHeld('GET /auth/me')
    answer('POST /auth/login', loginReply(1))
    answer('GET /auth/me', { data: A })
    const login = track(() => auth().login('alice', 'pw'))
    await waitFor(() => expect(login.state).toBe('resolved'))

    await act(async () => late.reject(UNAUTHORIZED))
    await settle()

    expect(state()).toBe('false|1')
    expect(csrf).toBe('csrf-1')
    expect(expireSession).not.toHaveBeenCalled()
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  // Regression guard: a confirmed sign-out takes over from the ping's reload,
  // so neither a late user nor a late 401 changes anything after it.
  it.each([
    ['a late user', { data: A }],
    ['a late 401', { error: UNAUTHORIZED }],
  ] as const)("P37: after a confirmed sign-out, the ping's reload answering with %s changes nothing", async (_name, reply) => {
    await bootAs(A)
    csrf = 'csrf-1'
    answer('GET /auth/me', 'hold')
    ping()
    const late = await nextHeld('GET /auth/me')
    answer('POST /auth/logout', { data: {} })
    const logout = track(() => auth().logout())
    await waitFor(() => expect(logout.state).toBe('resolved'))
    expect(logout.value).toBe(true)

    await act(async () => ('data' in reply ? late.resolve(reply.data) : late.reject(reply.error)))
    await settle()

    expect(state()).toBe('false|none')
    expect(csrf).toBeNull()
    expect(expireSession).not.toHaveBeenCalled()
    expect(localStorage.getItem(MARKER)).toBeNull()
  })
})
