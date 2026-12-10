import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect, type ReactElement } from 'react'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithQueryClient } from '@/__tests__/queryClient'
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

import api, { clearCSRFToken, expireSession, getCSRFToken, setApiAuthMode, setCSRFToken } from '../../services/api'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockedApi = api as any

// Whose offline copies these are (utils/offlineData.ts).
const MARKER = 'offline-data-owner'

const A = { id: 1, username: 'alice', is_admin: false, decimal_separator: null }
const B = { id: 2, username: 'bob', is_admin: false }
const C = { id: 3, username: 'carol', is_admin: false }

// What the backend signs: the subject is the account id.
function jwtFor(id: number): string {
  const encode = (value: unknown): string =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  return `${encode({ alg: 'HS256', typ: 'JWT' })}.${encode({ sub: String(id) })}.sig`
}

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
const loginReply = (id: number): Reply => ({ data: { access_token: jwtFor(id), csrf_token: `csrf-${id}` } })
const UNAUTHORIZED = { response: { status: 401 } }
const OFFLINE = Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' })

// The CSRF store, as the real helpers keep it. expireSession on /login
// clears it and stays put.
let csrf: string | null = null

type Auth = ReturnType<typeof useAuth>
const latest: { auth: Auth | null } = { auth: null }
const auth = (): Auth => {
  if (!latest.auth) throw new Error('not mounted yet')
  return latest.auth
}
// Every committed render's loading and user, so a moment with neither shows up.
let seen: string[] = []

function Probe(): ReactElement {
  const value = useAuth()
  const line = `${value.loading}|${value.user?.id ?? 'none'}`
  useEffect(() => {
    latest.auth = value
    seen.push(line)
  })
  return (
    <>
      <span data-testid="state">{line}</span>
      <span data-testid="mode">{value.authMode}</span>
      <span data-testid="token">{value.token ?? 'null'}</span>
      <span data-testid="decimal">{String(value.user?.decimal_separator ?? 'null')}</span>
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
  latest.auth = null
  csrf = null
  sweeps = []
  holding = false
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
      holding ? new Promise((resolve) => sweeps.push(() => resolve([]))) : Promise.resolve([]),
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
    holding = true
    always('GET /settings/public', settings('local'))
    answer('GET /auth/me', 'hold', 'hold')
    boot()
    const older = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const newer = await nextHeld('GET /auth/me')

    await act(async () => older.resolve(A))
    await act(async () => newer.resolve(A))
    await waitFor(() => expect(sweeps.length).toBeGreaterThan(0))
    // Oldest claim first.
    await act(async () => sweeps[0]())
    await settle()
    await act(async () => sweeps.slice(1).forEach((sweep) => sweep()))

    await waitFor(() => expect(state()).toBe('false|1'))
    // red
    expect(seen).not.toContain('false|none')
  })

  // R-3: a form login didn't register its claim, so boot's late answer ended
  // loading with nobody set.
  it('P3: boot answering while a login is still claiming never shows nobody', async () => {
    localStorage.setItem(MARKER, '9')
    holding = true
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
    expect(screen.getByTestId('token')).toHaveTextContent(jwtFor(1))
    // Boot's null and the login's own: the dropped boot asks nothing more.
    expect(count('GET /auth/me')).toBe(2)
  })

  // R-8: a failing older read ended loading while the newest was mid-claim.
  it('P5: an older read failing while the newest claims never shows nobody', async () => {
    localStorage.setItem(MARKER, '9')
    holding = true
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

    await act(async () => post.resolve(loginReply(1)))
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
    holding = true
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
    holding = true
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
    expect(login.value).toMatchObject({ id: 1 })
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
    answer('GET /auth/me', { error: UNAUTHORIZED }, 'hold', 'hold', { error: OFFLINE })
    answer('POST /auth/login', loginReply(1))
    boot()
    await waitFor(() => expect(state()).toBe('false|none'))
    const login = track(() => auth().login('alice', 'pw'))
    const own = await nextHeld('GET /auth/me')
    act(() => void auth().refreshUser())
    const winner = await nextHeld('GET /auth/me')

    await act(async () => own.reject(OFFLINE))
    // Its retry goes out after 50 ms and fails too.
    await waitFor(() => expect(count('GET /auth/me')).toBe(4))
    await act(async () => winner.resolve(A))

    // red: the failed retry rejected the login.
    await waitFor(() => expect(login.state).toBe('resolved'))
    expect(login.value).toMatchObject({ id: 1 })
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
  it('P14b: signing in as someone else whose reads 401 leaves nobody, and drops the token', async () => {
    await bootAs(A)
    answer('POST /auth/login', loginReply(2))
    answer('GET /auth/me', { error: UNAUTHORIZED }, { error: UNAUTHORIZED })

    const login = track(() => auth().login('bob', 'pw'))
    await waitFor(() => expect(login.state).toBe('rejected'))

    // red
    expect(state()).toBe('false|none')
    expect(screen.getByTestId('token')).toHaveTextContent('null')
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
    expect(screen.getByTestId('token')).toHaveTextContent('null')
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
    expect(loginC.value).toMatchObject({ id: 3 })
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
})
