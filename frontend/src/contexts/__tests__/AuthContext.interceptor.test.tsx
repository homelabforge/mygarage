import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect, type ReactElement } from 'react'
import { act, screen, waitFor } from '@testing-library/react'
import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { AuthProvider, useAuth } from '../AuthContext'
import api, { getCSRFToken, setApiAuthMode, setCSRFToken } from '../../services/api'

// #332: the real api module and its real interceptors, so a 401 takes the
// same path it does in the browser. setup.ts stubs axios out; this needs the
// real one. Nothing goes on the wire: every request lands in the fake adapter.
vi.unmock('axios')

const A = { id: 1, username: 'alice', is_admin: false }

function jwtFor(id: number): string {
  const encode = (value: unknown): string =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  return `${encode({ alg: 'HS256', typ: 'JWT' })}.${encode({ sub: String(id) })}.sig`
}

// Routed by method and URL, like the loader probes. A rejection is a real
// AxiosError carrying the request's config, as the real adapter sends.
type Reply = { status: number; data?: unknown } | 'hold'
interface Held {
  key: string
  answer: (status: number, data?: unknown) => void
}
let queues = new Map<string, Reply[]>()
let standing = new Map<string, Reply>()
let held: Held[] = []
let seenRequests: string[] = []

function settleWith(config: InternalAxiosRequestConfig, status: number, data: unknown): Promise<AxiosResponse> {
  const response = { status, statusText: '', headers: {}, config, data } as AxiosResponse
  if (status < 400) return Promise.resolve(response)
  return Promise.reject(new AxiosError('refused', 'ERR_BAD_REQUEST', config, null, response))
}

const fake: AxiosAdapter = (config) => {
  const key = `${(config.method ?? 'get').toUpperCase()} ${config.url}`
  seenRequests.push(key)
  const queue = queues.get(key)
  const reply = queue && queue.length > 0 ? queue.shift() : standing.get(key)
  if (reply === undefined) return settleWith(config, 404, { detail: `no answer for ${key}` })
  if (reply === 'hold') {
    return new Promise((resolve, reject) => {
      held.push({ key, answer: (status, data) => settleWith(config, status, data).then(resolve, reject) })
    })
  }
  return settleWith(config, reply.status, reply.data)
}

async function nextHeld(key: string): Promise<Held> {
  let found: Held | undefined
  await waitFor(() => {
    found = held.find((request) => request.key === key)
    expect(found).toBeDefined()
  })
  held = held.filter((request) => request !== found)
  return found as Held
}

const settings = (mode: string): Reply => ({ status: 200, data: { settings: [{ key: 'auth_mode', value: mode }] } })

type Auth = ReturnType<typeof useAuth>
const latest: { auth: Auth | null } = { auth: null }

function Probe(): ReactElement {
  const value = useAuth()
  useEffect(() => {
    latest.auth = value
  })
  return <span data-testid="state">{`${value.loading}|${value.user?.id ?? 'none'}`}</span>
}

// The route the app is on. The interceptor reads pathname and writes href,
// and the stub is a snapshot, so both are set by hand after the push.
function onPage(pathname: string): { href: string } {
  window.history.pushState({}, '', pathname)
  const page = { ...window.location, pathname, href: `http://localhost${pathname}` }
  vi.stubGlobal('location', page)
  return page
}

function setBase(href: string): void {
  document.head.querySelector('base')?.remove()
  const el = document.createElement('base')
  el.setAttribute('href', href)
  document.head.appendChild(el)
}

async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

const realAdapter = api.defaults.adapter

beforeEach(() => {
  queues = new Map()
  standing = new Map()
  held = []
  seenRequests = []
  latest.auth = null
  localStorage.clear()
  sessionStorage.clear()
  api.defaults.adapter = fake
  // Seeded, so a POST never goes to bare axios for one.
  setCSRFToken('T1')
  standing.set('GET /settings/public', settings('local'))
})

afterEach(() => {
  api.defaults.adapter = realAdapter
  vi.unstubAllGlobals()
  setApiAuthMode(null)
  sessionStorage.clear()
  document.head.querySelector('base')?.remove()
  window.history.pushState({}, '', '/')
})

describe("AuthContext's own /auth/me reads through the real interceptor", () => {
  // R-6 + R-12: boot's late 401 cleared a fresh login's CSRF token and sent the
  // browser to /login, and login's own first 401 cleared the token it had just stored.
  it("I1: boot's late 401 and login's first 401 leave a fresh login alone", async () => {
    const page = onPage('/vehicles')
    queues.set('GET /auth/me', ['hold', { status: 401, data: { detail: 'not yet' } }, { status: 200, data: A }])
    queues.set('POST /auth/login', [{ status: 200, data: { access_token: jwtFor(1), csrf_token: 'T2' } }])
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    const bootRead = await nextHeld('GET /auth/me')

    let outcome = 'pending'
    act(() => {
      latest.auth?.login('alice', 'pw').then(
        () => (outcome = 'resolved'),
        () => (outcome = 'rejected'),
      )
    })
    await waitFor(() => expect(outcome).toBe('resolved'))
    // red: login's own first 401 went through the interceptor and cleared it.
    expect(getCSRFToken()).toBe('T2')

    await act(async () => bootRead.answer(401, { detail: 'expired' }))
    await settle()

    expect(getCSRFToken()).toBe('T2')
    expect(page.href).toBe('http://localhost/vehicles')
    expect(screen.getByTestId('state')).toHaveTextContent('false|1')
    expect(seenRequests).toEqual([
      'GET /settings/public',
      'GET /auth/me',
      'POST /auth/login',
      'GET /settings/public',
      'GET /auth/me',
      'GET /auth/me',
    ])
  })

  // R-6 alone: login's own read works first time, then boot's late 401 lands.
  it("I1b: boot's late 401 after a login neither clears its token nor bounces", async () => {
    const page = onPage('/vehicles')
    queues.set('GET /auth/me', ['hold', { status: 200, data: A }])
    queues.set('POST /auth/login', [{ status: 200, data: { access_token: jwtFor(1), csrf_token: 'T2' } }])
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    const bootRead = await nextHeld('GET /auth/me')
    let outcome = 'pending'
    act(() => {
      latest.auth?.login('alice', 'pw').then(
        () => (outcome = 'resolved'),
        () => (outcome = 'rejected'),
      )
    })
    await waitFor(() => expect(outcome).toBe('resolved'))

    await act(async () => bootRead.answer(401, { detail: 'expired' }))
    await settle()

    // red: the interceptor cleared it and sent the browser to /login.
    expect(getCSRFToken()).toBe('T2')
    expect(page.href).toBe('http://localhost/vehicles')
    expect(screen.getByTestId('state')).toHaveTextContent('false|1')
  })

  // Kept: a dead cookie at boot with nothing newer still signs out and goes to /login.
  it('I2: a boot 401 with nothing newer clears the token and goes to /login', async () => {
    const page = onPage('/vehicles')
    queues.set('GET /auth/me', [{ status: 401, data: { detail: 'expired' } }])
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    await waitFor(() => expect(page.href).toBe('/login'))
    expect(getCSRFToken()).toBeNull()
    expect(screen.getByTestId('state')).toHaveTextContent('false|none')
  })

  // Kept: the SSO pages read /auth/me before the cookie's there, so a 401 on
  // them neither clears the token nor bounces.
  it.each([
    ['', '/auth/oidc/success'],
    ['/mygarage/', '/mygarage/auth/link-account'],
  ])('I3/I4: a boot 401 on an SSO page (base %j, %s) keeps the token and stays', async (base, pathname) => {
    if (base) setBase(base)
    const page = onPage(pathname)
    queues.set('GET /auth/me', [{ status: 401, data: { detail: 'not yet' } }])
    renderWithQueryClient(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('false|none'))
    await settle()
    expect(getCSRFToken()).toBe('T1')
    expect(page.href).toBe(`http://localhost${pathname}`)
  })
})
