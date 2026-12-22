import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render } from '../../__tests__/test-utils'

const h = vi.hoisted(() => ({
  post: vi.fn(),
  get: vi.fn(),
  setCSRFToken: vi.fn(),
}))

vi.mock('../../services/api', () => ({
  default: { post: h.post, get: h.get },
  setCSRFToken: h.setCSRFToken,
}))

import LinkAccount from '../LinkAccount'

// What React Router keeps in history.state. The strip has to leave it alone.
const ROUTER_STATE = { usr: null, key: 'sso', idx: 0 }
const PASSWORD_LABEL = 'login.password'

// Where the callback's 302 lands: the token is in the fragment, never the query.
function arriveAt(url: string): void {
  window.history.replaceState(ROUTER_STATE, '', url)
}

// The link ends in a full-page load, which jsdom can't do, so the href is
// caught on a stand-in. Stubbed only now: the strip above reads the real one.
async function linkWithPassword(): Promise<{ href: string }> {
  const user = userEvent.setup()
  await user.type(screen.getByLabelText(PASSWORD_LABEL), 'testpassword123')
  const page = { ...window.location, href: window.location.href }
  vi.stubGlobal('location', page)
  await user.click(screen.getByRole('button', { name: 'oidc.linkAccount' }))
  await waitFor(() => expect(page.href).toBe('/'))
  return page
}

beforeEach(() => {
  h.post.mockResolvedValue({ data: { csrf_token: 'csrf-after-link' } })
  h.get.mockResolvedValue({ data: {} })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.clearAllMocks()
  window.history.replaceState(null, '', '/')
})

describe('LinkAccount: the pending link token rides in the fragment', () => {
  it('reads the token from the hash and strips it from the address bar', () => {
    arriveAt('/auth/link-account#token=pending-abc')
    const strip = vi.spyOn(window.history, 'replaceState')

    render(<LinkAccount />)

    expect(screen.getByLabelText(PASSWORD_LABEL)).toBeInTheDocument()
    expect(strip).toHaveBeenCalledWith(ROUTER_STATE, '', '/auth/link-account')
    expect(window.location.pathname).toBe('/auth/link-account')
    expect(window.location.hash).toBe('')
    expect(window.history.state).toEqual(ROUTER_STATE)
  })

  it('POSTs the token it read before the strip', async () => {
    arriveAt('/auth/link-account#token=pending-abc')
    render(<LinkAccount />)
    expect(window.location.hash).toBe('')

    await linkWithPassword()

    expect(h.post).toHaveBeenCalledWith('/auth/oidc/link-account', {
      token: 'pending-abc',
      password: 'testpassword123',
    })
  })

  it('keeps the token through StrictMode, which reads and strips twice', async () => {
    arriveAt('/auth/link-account#token=pending-abc')
    // StrictMode wraps the router, as in main.tsx. Nested under a provider that
    // mounts with it, React 19 never runs the effects twice.
    render(<LinkAccount />, { reactStrictMode: true })
    // The second effect pass finds no hash, and it mustn't bounce to login over it.
    expect(window.location.pathname).toBe('/auth/link-account')
    expect(window.location.hash).toBe('')

    await linkWithPassword()

    expect(h.post).toHaveBeenCalledWith('/auth/oidc/link-account', {
      token: 'pending-abc',
      password: 'testpassword123',
    })
  })

  // #332: a new session cookie gets a fresh boot. An in-app navigate after
  // refreshUser() could land under the old account if that read failed.
  it('lands with a full-page load once the link is made', async () => {
    arriveAt('/auth/link-account#token=pending-abc')
    h.get.mockResolvedValue({ data: { mobile_quick_entry_enabled: false } })
    render(<LinkAccount />)

    const page = await linkWithPassword()

    expect(page.href).toBe('/')
    expect(h.setCSRFToken).toHaveBeenCalledWith('csrf-after-link')
  })

  // On purpose: the token shouldn't linger in the address bar, so a reload of the
  // stripped URL has nothing to read and the person starts SSO over. Don't "fix"
  // this by leaving the fragment in place.
  it('reload after the strip goes to login', async () => {
    arriveAt('/auth/link-account#token=pending-abc')
    const first = render(<LinkAccount />)
    expect(screen.getByLabelText(PASSWORD_LABEL)).toBeInTheDocument()
    expect(window.location.hash).toBe('')

    first.unmount()
    render(<LinkAccount />)

    await waitFor(() => expect(window.location.pathname).toBe('/login'))
    expect(screen.queryByLabelText(PASSWORD_LABEL)).not.toBeInTheDocument()
    expect(h.post).not.toHaveBeenCalled()
  })
})

// Same banner as Login's, which already announces itself (C-a11y).
describe('LinkAccount: the error banner is an alert', () => {
  it('a refused link shows in an alert', async () => {
    arriveAt('/auth/link-account#token=pending-abc')
    h.post.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 401',
      response: { status: 401, data: { detail: 'Wrong password' } },
    })
    const user = userEvent.setup()
    render(<LinkAccount />)

    await user.type(screen.getByLabelText(PASSWORD_LABEL), 'nope')
    await user.click(screen.getByRole('button', { name: 'oidc.linkAccount' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Wrong password')
  })
})

describe('LinkAccount: an account with two-factor authentication', () => {
  it('asks for the code, keeps the password, and finishes the link', async () => {
    arriveAt('/auth/link-account#token=pending-abc')
    h.post
      .mockResolvedValueOnce({ data: { requires_two_factor: true } })
      .mockResolvedValueOnce({ data: { csrf_token: 'csrf-after-link' } })
    render(<LinkAccount />)
    const user = userEvent.setup()

    await user.type(screen.getByLabelText(PASSWORD_LABEL), 'testpassword123')
    const page = { ...window.location, href: window.location.href }
    vi.stubGlobal('location', page)
    await user.click(screen.getByRole('button', { name: 'oidc.linkAccount' }))

    const code = await screen.findByLabelText('login.twoFactor.codeLabel')
    expect(h.post).toHaveBeenCalledWith('/auth/oidc/link-account', {
      token: 'pending-abc',
      password: 'testpassword123',
    })
    await user.type(code, '123456')
    await user.click(screen.getByRole('button', { name: 'login.twoFactor.verify' }))

    await waitFor(() => expect(page.href).toBe('/'))
    expect(h.post).toHaveBeenLastCalledWith('/auth/oidc/link-account', {
      token: 'pending-abc',
      password: 'testpassword123',
      two_factor_code: '123456',
    })
  })
})

describe('LinkAccount: a limited or locked link', () => {
  const LOCKED = 'Too many authentication attempts. Try again in 15 minutes.'

  async function refuseWith(data: unknown): Promise<HTMLElement> {
    arriveAt('/auth/link-account#token=pending-abc')
    h.post.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 429',
      response: { status: 429, data },
    })
    const user = userEvent.setup()
    render(<LinkAccount />)
    await user.type(screen.getByLabelText(PASSWORD_LABEL), 'testpassword123')
    await user.click(screen.getByRole('button', { name: 'oidc.linkAccount' }))
    return screen.findByRole('alert')
  }

  it('a rate-limited link gets the sign-in pages\' sentence', async () => {
    const alert = await refuseWith({
      error: 'Rate limit exceeded: 5 per 1 minute',
      detail: 'Too many requests. Try again later.',
      code: 'rate_limited',
    })

    expect(alert).toHaveTextContent('login.ssoError.rate_limited')
  })

  it('a locked factor shows the lock\'s own reason', async () => {
    const alert = await refuseWith({ detail: LOCKED })

    expect(alert).toHaveTextContent(LOCKED)
  })
})
