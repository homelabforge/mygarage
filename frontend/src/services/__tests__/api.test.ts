import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import axios, { AxiosError, type AxiosAdapter, type AxiosResponse } from 'axios'
import api, {
  AUTH_READ,
  SESSION_WRITE_TIMEOUT_MS,
  expireSession,
  forgetSignedOutRedirect,
  getCSRFToken,
  readSignedOut,
  setApiAuthMode,
  setAuthStaleHandler,
  setCSRFToken,
  shouldRedirectToLogin,
} from '../api'

// setup.ts stubs axios out; the interceptor cases need the real one. Every
// request below brings its own adapter, so nothing goes on the wire.
vi.unmock('axios')

function setBase(href: string) {
  document.head.querySelector('base')?.remove()
  const el = document.createElement('base')
  el.setAttribute('href', href)
  document.head.appendChild(el)
}

describe('shouldRedirectToLogin', () => {
  it('does not redirect to /login when auth_mode is none (bug #98)', () => {
    // In auth_mode='none' there is no login page to land on. A 401 from an
    // endpoint that still requires a user (e.g. /auth/me, widget keys) must
    // not bounce the user to /login — it should surface to the caller, which
    // renders an appropriate disabled state.
    expect(shouldRedirectToLogin('none', '/')).toBe(false)
    expect(shouldRedirectToLogin('none', '/settings')).toBe(false)
  })

  it('redirects to /login on 401 when auth is enabled', () => {
    expect(shouldRedirectToLogin('local', '/')).toBe(true)
    expect(shouldRedirectToLogin('oidc', '/settings')).toBe(true)
  })

  it('does not redirect when already on an auth page', () => {
    expect(shouldRedirectToLogin('local', '/login')).toBe(false)
    expect(shouldRedirectToLogin('local', '/register')).toBe(false)
  })

  it('redirects when auth mode is not yet known (preserves default behavior)', () => {
    // Before AuthContext mirrors the mode into the api module, currentAuthMode
    // is null. Falling back to "redirect" matches pre-fix behavior for
    // authenticated deployments, so an expired session still lands on /login.
    expect(shouldRedirectToLogin(null, '/')).toBe(true)
  })
})

describe('shouldRedirectToLogin under a subpath', () => {
  beforeEach(() => setBase('/mygarage/'))

  it('treats /mygarage/login as the login page (no redirect loop)', () => {
    expect(shouldRedirectToLogin('local', '/mygarage/login')).toBe(false)
  })

  it('still redirects from an app route under the prefix', () => {
    expect(shouldRedirectToLogin('local', '/mygarage/vehicles')).toBe(true)
  })
})

// An adapter that answers every request with this status and body, so the
// real response interceptor sees it.
function answer(status: number, data: unknown, headers: Record<string, string> = {}): AxiosAdapter {
  return (config) => {
    const response = { status, statusText: '', headers, config, data } as AxiosResponse
    return Promise.reject(new AxiosError('refused', 'ERR_BAD_REQUEST', config, null, response))
  }
}

const SIGN_IN = { detail: { detail: 'requires_sign_in', message: 'Sharing requires auth_mode=local or oidc.' } }

describe('a refused write tells a stale tab that auth is off', () => {
  beforeEach(() => {
    // A token on hand, so the write doesn't go looking for one.
    setCSRFToken('token')
  })

  afterEach(() => {
    setAuthStaleHandler(null)
    setApiAuthMode(null)
    sessionStorage.clear()
  })

  it('calls the handler once when this tab still thinks auth is on', async () => {
    const handler = vi.fn()
    setAuthStaleHandler(handler)
    setApiAuthMode('local')

    const write = api.post('/vehicles/1/shares', {}, { adapter: answer(400, SIGN_IN) })

    await expect(write).rejects.toMatchObject({ response: { status: 400, data: SIGN_IN } })
    expect(handler).toHaveBeenCalledTimes(1)
  })

  it('leaves the handler alone when this tab already knows auth is off', async () => {
    const handler = vi.fn()
    setAuthStaleHandler(handler)
    setApiAuthMode('none')

    await expect(api.post('/x', {}, { adapter: answer(400, SIGN_IN) })).rejects.toBeInstanceOf(AxiosError)
    expect(handler).not.toHaveBeenCalled()
  })

  it('ignores any other 400', async () => {
    const handler = vi.fn()
    setAuthStaleHandler(handler)
    setApiAuthMode('local')

    const other = { detail: { detail: 'something_else', message: 'nope' } }
    await expect(api.post('/x', {}, { adapter: answer(400, other) })).rejects.toBeInstanceOf(AxiosError)
    await expect(api.post('/x', {}, { adapter: answer(400, { detail: 'requires_sign_in' }) })).rejects.toBeInstanceOf(AxiosError)
    await expect(api.post('/x', {}, { adapter: answer(422, SIGN_IN) })).rejects.toBeInstanceOf(AxiosError)
    expect(handler).not.toHaveBeenCalled()
  })

  it('still rejects with the original error when no handler is set', async () => {
    setApiAuthMode('local')
    const logged = silenceConsoleError()
    try {
      await expect(api.post('/x', {}, { adapter: answer(400, SIGN_IN) })).rejects.toMatchObject({
        response: { status: 400, data: SIGN_IN },
      })
      // No handler means nothing to call, not a swallowed TypeError.
      expect(logged).not.toHaveBeenCalled()
    } finally {
      logged.mockRestore()
    }
  })

  it('a handler that throws still hands back the original 400', async () => {
    const handler = vi.fn(() => {
      throw new Error('handler blew up')
    })
    setAuthStaleHandler(handler)
    setApiAuthMode('local')
    const logged = silenceConsoleError()
    try {
      await expect(api.post('/x', {}, { adapter: answer(400, SIGN_IN) })).rejects.toMatchObject({
        response: { status: 400, data: SIGN_IN },
      })
      expect(handler).toHaveBeenCalledTimes(1)
      // The catch said what broke, with the handler's own error.
      expect(logged).toHaveBeenCalledTimes(1)
      expect(logged).toHaveBeenCalledWith('[Auth] Stale-auth handler failed:', expect.objectContaining({ message: 'handler blew up' }))
    } finally {
      logged.mockRestore()
    }
  })
})

describe('a stalled CSRF fetch never outlasts the write waiting on it', () => {
  afterEach(() => {
    vi.useRealTimers()
    setApiAuthMode(null)
    sessionStorage.clear()
  })

  it('the write still fails inside its own deadline', async () => {
    vi.useFakeTimers()
    setApiAuthMode('none')
    sessionStorage.clear()
    // The token fetch goes through bare axios. This one never answers, and like
    // the real adapter it only gives up when the request carries a timeout.
    const stall: AxiosAdapter = (config) =>
      new Promise((_resolve, reject) => {
        if (config.timeout) {
          setTimeout(() => reject(new AxiosError('timeout', 'ECONNABORTED', config)), config.timeout)
        }
      })
    const bareAdapter = axios.defaults.adapter
    axios.defaults.adapter = stall
    const logged = silenceConsoleError()
    const noise = vi.spyOn(console, 'log').mockImplementation(() => {})
    try {
      let outcome: unknown = 'pending'
      api
        .patch('/x', {}, { timeout: 30_000, adapter: answer(403, { detail: 'CSRF token missing' }) })
        .then(
          () => (outcome = 'resolved'),
          (error: unknown) => (outcome = error)
        )

      await vi.advanceTimersByTimeAsync(30_000)

      expect(outcome).toMatchObject({ response: { status: 403 } })
    } finally {
      axios.defaults.adapter = bareAdapter
      logged.mockRestore()
      noise.mockRestore()
    }
  })
})

// #332 auth loader: AuthContext tags its own /auth/me reads and decides what a
// 401 there means itself (an old read's 401 mustn't sign out a fresh login).
// Every other 401 still clears the CSRF token and bounces to /login.
describe('a 401 on a tagged auth read is left to AuthContext', () => {
  // The interceptor reads pathname and writes href; the stub is a snapshot, so
  // set both by hand.
  function onPage(pathname: string): { href: string } {
    const page = { ...window.location, pathname, href: `http://localhost${pathname}` }
    vi.stubGlobal('location', page)
    return page
  }

  beforeEach(() => {
    setCSRFToken('T')
    setApiAuthMode('local')
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    setApiAuthMode(null)
    sessionStorage.clear()
    document.head.querySelector('base')?.remove()
  })

  it('a tagged 401 keeps the CSRF token and stays put', async () => {
    const page = onPage('/vehicles')

    const read = api.get('/auth/me', { [AUTH_READ]: true, adapter: answer(401, { detail: 'expired' }) })

    // Pins out the interceptor's 401 branch running on a tagged read.
    await expect(read).rejects.toMatchObject({ response: { status: 401 } })
    expect(getCSRFToken()).toBe('T')
    expect(page.href).toBe('http://localhost/vehicles')
  })

  it('an untagged 401 still clears the token and goes to /login', async () => {
    const page = onPage('/vehicles')

    await expect(api.get('/vehicles', { adapter: answer(401, { detail: 'expired' }) })).rejects.toBeInstanceOf(AxiosError)

    expect(getCSRFToken()).toBeNull()
    expect(page.href).toBe('/login')
  })

  it.each([
    ['', '/auth/oidc/success'],
    ['', '/auth/link-account'],
    ['/mygarage/', '/mygarage/auth/oidc/success'],
    ['/mygarage/', '/mygarage/auth/link-account'],
  ])('an untagged 401 on an SSO page (base %j, %s) does neither', async (base, pathname) => {
    if (base) setBase(base)
    const page = onPage(pathname)

    await expect(api.get('/auth/me', { adapter: answer(401, {}) })).rejects.toBeInstanceOf(AxiosError)

    expect(getCSRFToken()).toBe('T')
    expect(page.href).toBe(`http://localhost${pathname}`)
  })
})

// L-1: the step-up miss that arms the lock signs the browser out on the spot.
// Its 401 says why, so the login page can too, instead of a bare /login.
describe('a 401 that says why it signed the tab out', () => {
  const LOCKOUT = { detail: 'Too many authentication attempts. Try again in 15 minutes.', code: 'step_up_lockout' }

  function onPage(pathname: string): { href: string } {
    const page = { ...window.location, pathname, href: `http://localhost${pathname}` }
    vi.stubGlobal('location', page)
    return page
  }

  beforeEach(() => {
    setCSRFToken('T')
    setApiAuthMode('local')
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    setApiAuthMode(null)
    forgetSignedOutRedirect()
    sessionStorage.clear()
    document.head.querySelector('base')?.remove()
  })

  it('takes the reason and the wait to /login', async () => {
    const page = onPage('/settings')

    await expect(
      api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, { 'retry-after': '900' }) }),
    ).rejects.toBeInstanceOf(AxiosError)

    expect(getCSRFToken()).toBeNull()
    expect(page.href).toBe('/login?signed_out=step_up_lockout&retry_minutes=15')
  })

  it('rounds a part minute up, under the base path too', async () => {
    setBase('/mygarage/')
    const page = onPage('/mygarage/settings')

    await expect(
      api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, { 'retry-after': '61' }) }),
    ).rejects.toBeInstanceOf(AxiosError)

    expect(page.href).toBe('/mygarage/login?signed_out=step_up_lockout&retry_minutes=2')
  })

  it.each([
    ['no Retry-After', {}],
    ['a date', { 'retry-after': 'Wed, 21 Dec 2026 20:35:00 GMT' }],
    ['zero', { 'retry-after': '0' }],
  ])('keeps the reason but drops a wait it cannot read (%s)', async (_label, headers) => {
    const page = onPage('/settings')

    await expect(api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, headers) })).rejects.toBeInstanceOf(
      AxiosError,
    )

    expect(page.href).toBe('/login?signed_out=step_up_lockout')
  })

  it.each([
    ['3600', '/login?signed_out=step_up_lockout&retry_minutes=60'],
    ['3601', '/login?signed_out=step_up_lockout'],
  ])('caps the wait at an hour (Retry-After %s)', async (retryAfter, url) => {
    const page = onPage('/settings')

    await expect(
      api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, { 'retry-after': retryAfter }) }),
    ).rejects.toBeInstanceOf(AxiosError)

    expect(page.href).toBe(url)
  })

  it('a plain 401 right after a reasoned one leaves the reason in the URL', async () => {
    const page = onPage('/settings')

    await expect(
      api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, { 'retry-after': '900' }) }),
    ).rejects.toBeInstanceOf(AxiosError)
    // A poll or a refetch that lands before the page unloads.
    await expect(api.get('/vehicles', { adapter: answer(401, { detail: 'expired' }) })).rejects.toBeInstanceOf(
      AxiosError,
    )

    expect(page.href).toBe('/login?signed_out=step_up_lockout&retry_minutes=15')
  })

  it('a reasoned 401 right after a plain one still gets its reason in', async () => {
    const page = onPage('/settings')

    await expect(api.get('/vehicles', { adapter: answer(401, { detail: 'expired' }) })).rejects.toBeInstanceOf(
      AxiosError,
    )
    await expect(
      api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, { 'retry-after': '900' }) }),
    ).rejects.toBeInstanceOf(AxiosError)

    expect(page.href).toBe('/login?signed_out=step_up_lockout&retry_minutes=15')
  })

  it('a code the login page does not know is a plain 401', async () => {
    const page = onPage('/settings')

    await expect(
      api.get('/vehicles', {
        adapter: answer(401, { detail: 'nope', code: '<b>made up</b>' }, { 'retry-after': '60' }),
      }),
    ).rejects.toBeInstanceOf(AxiosError)

    expect(page.href).toBe('/login')
  })

  it('stays put with auth off, reason or not (bug #98)', async () => {
    setApiAuthMode('none')
    const page = onPage('/settings')

    await expect(
      api.put('/auth/me', {}, { adapter: answer(401, LOCKOUT, { 'retry-after': '900' }) }),
    ).rejects.toBeInstanceOf(AxiosError)

    expect(page.href).toBe('http://localhost/settings')
  })
})

describe('readSignedOut only lets through what it knows', () => {
  const read = (search: string) => readSignedOut(new URLSearchParams(search))

  it('reads a known reason and a whole number of minutes', () => {
    expect(read('signed_out=step_up_lockout&retry_minutes=15')).toEqual({
      reason: 'step_up_lockout',
      retryMinutes: 15,
    })
  })

  it('reads a wait of an hour, the most it keeps', () => {
    expect(read('signed_out=step_up_lockout&retry_minutes=60')).toEqual({
      reason: 'step_up_lockout',
      retryMinutes: 60,
    })
  })

  it('reads a known reason with no wait', () => {
    expect(read('signed_out=step_up_lockout')).toEqual({ reason: 'step_up_lockout' })
  })

  it.each(['0', '-1', '1.5', '1e3', '15abc', ' 15', '0015', '61', '9999', '99999', ''])(
    'drops a wait of %j and keeps the reason',
    (minutes) => {
      expect(read(`signed_out=step_up_lockout&retry_minutes=${encodeURIComponent(minutes)}`)).toEqual({
        reason: 'step_up_lockout',
      })
    },
  )

  it.each(['', 'expired', 'STEP_UP_LOCKOUT', 'step_up_lockout ', '<script>'])('ignores a reason of %j', (reason) => {
    expect(read(`signed_out=${encodeURIComponent(reason)}&retry_minutes=15`)).toBeNull()
  })

  it('is null with no reason at all', () => {
    expect(read('retry_minutes=15')).toBeNull()
  })
})

describe('expireSession is the 401 policy AuthContext calls itself', () => {
  function onPage(pathname: string): { href: string } {
    const page = { ...window.location, pathname, href: `http://localhost${pathname}` }
    vi.stubGlobal('location', page)
    return page
  }

  beforeEach(() => setCSRFToken('T'))

  afterEach(() => {
    vi.unstubAllGlobals()
    setApiAuthMode(null)
    sessionStorage.clear()
    document.head.querySelector('base')?.remove()
  })

  it('clears the token and redirects from an app page', () => {
    setApiAuthMode('local')
    const page = onPage('/vehicles')
    expireSession()
    expect(getCSRFToken()).toBeNull()
    expect(page.href).toBe('/login')
  })

  it('redirects under the base path too', () => {
    setApiAuthMode('oidc')
    setBase('/mygarage/')
    const page = onPage('/mygarage/vehicles')
    expireSession()
    expect(page.href).toBe('/mygarage/login')
  })

  it('clears the token but stays on /login, and with auth off (bug #98)', () => {
    setApiAuthMode('local')
    const login = onPage('/login')
    expireSession()
    expect(getCSRFToken()).toBeNull()
    expect(login.href).toBe('http://localhost/login')

    setCSRFToken('T')
    setApiAuthMode('none')
    const app = onPage('/vehicles')
    expireSession()
    expect(getCSRFToken()).toBeNull()
    expect(app.href).toBe('http://localhost/vehicles')
  })

  it.each(['/auth/oidc/success', '/auth/link-account'])('does nothing on %s', (pathname) => {
    setApiAuthMode('oidc')
    const page = onPage(pathname)
    expireSession()
    expect(getCSRFToken()).toBe('T')
    expect(page.href).toBe(`http://localhost${pathname}`)
  })
})

describe('session writes carry their own deadline', () => {
  it('is 15 seconds', () => {
    // Login and logout queue behind each other in AuthContext, so neither may
    // hang the queue forever.
    expect(SESSION_WRITE_TIMEOUT_MS).toBe(15_000)
  })
})
