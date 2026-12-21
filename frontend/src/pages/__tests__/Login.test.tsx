import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render } from '../../__tests__/test-utils'
import commonEn from '../../locales/en/common.json'
import { registeredFieldNames, validationError, whereA422Lands } from '../../__tests__/serverErrors'

// The SSO and signed-out sentences resolve against the real English bundle, so
// these tests read what a person sees and a typo in common.json fails here. Every
// other key stays raw, which is what the older tests below match on. A miss
// returns the key, as i18next does, and that's the leak the unknown-code test
// watches for. A count picks English's _one or _other, like i18next.
vi.mock('react-i18next', () => {
  const t = (key: string, options?: { count?: number }): string => {
    if (!key.startsWith('login.ssoError.') && !key.startsWith('login.signedOut.')) return key
    const count = options?.count
    const lookup = count === undefined ? key : `${key}_${count === 1 ? 'one' : 'other'}`
    const found = lookup.split('.').reduce<unknown>(
      (node, part) => (node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined),
      commonEn,
    )
    if (typeof found !== 'string') return key
    return count === undefined ? found : found.replaceAll('{{count}}', String(count))
  }
  const i18n = { language: 'en', changeLanguage: (): Promise<void> => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

// Bypass AuthProvider by mocking the hook directly. Hoisted so a test can
// make the sign-in fail.
const loginMock = vi.hoisted(() => vi.fn())
const verifyLoginCodeMock = vi.hoisted(() => vi.fn())
const beginRequiredEnrollmentMock = vi.hoisted(() => vi.fn())
const confirmRequiredEnrollmentMock = vi.hoisted(() => vi.fn())
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    login: loginMock,
    verifyLoginCode: verifyLoginCodeMock,
    beginRequiredEnrollment: beginRequiredEnrollmentMock,
    confirmRequiredEnrollment: confirmRequiredEnrollmentMock,
    user: null,
  }),
}))

// Mock axios so api module doesn't error out on import.
vi.mock('axios', () => {
  interface MockAxios {
    post: ReturnType<typeof vi.fn>
    get: ReturnType<typeof vi.fn>
    interceptors: {
      request: { use: ReturnType<typeof vi.fn>; eject: ReturnType<typeof vi.fn> }
      response: { use: ReturnType<typeof vi.fn>; eject: ReturnType<typeof vi.fn> }
    }
    create: ReturnType<typeof vi.fn>
  }
  const mockAxios: MockAxios = {
    post: vi.fn(() => Promise.resolve({ data: {} })),
    get: vi.fn(() => Promise.resolve({ data: {} })),
    interceptors: {
      request: { use: vi.fn(), eject: vi.fn() },
      response: { use: vi.fn(), eject: vi.fn() },
    },
    create: vi.fn(),
  }
  mockAxios.create = vi.fn(() => mockAxios)
  return { default: mockAxios }
})

// jsdom can't make a trusted event or an autofilled field, so the two browser
// signals are stood in for. Every gesture counts as a person's unless a test
// puts it in `untrusted`; a field is autofilled only while it's in `autofilled`.
const { untrusted, autofilled } = vi.hoisted(() => ({
  untrusted: new WeakSet<Event>(),
  autofilled: new Set<Element>(),
}))
vi.mock('../../utils/autofillSignals', () => ({
  isUserGesture: (event: Event): boolean => !untrusted.has(event),
  matchesAutofill: (input: Element): boolean => autofilled.has(input),
}))

import Login from '../Login'

let originalFetch: typeof globalThis.fetch

beforeEach(() => {
  originalFetch = globalThis.fetch
  loginMock.mockReset().mockResolvedValue({
    status: 'authenticated',
    user: { id: 1, username: 'test' },
  })
  verifyLoginCodeMock.mockReset().mockResolvedValue({ id: 1, username: 'test' })
  beginRequiredEnrollmentMock.mockReset().mockResolvedValue({
    secret: 'SECRET',
    otpauthUri: 'otpauth://totp/MyGarage:test',
  })
  confirmRequiredEnrollmentMock.mockReset().mockResolvedValue({
    user: { id: 1, username: 'test' },
    recoveryCodes: ['AAAA-BBBB-CCCC-DDDD'],
  })
})

afterEach(() => {
  cleanup()
  globalThis.fetch = originalFetch
  vi.restoreAllMocks()
})

function mockOidcConfig(config: { enabled: boolean; provider_name?: string }): void {
  globalThis.fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => config,
  }) as unknown as typeof globalThis.fetch
}

function mockOidcError(): void {
  globalThis.fetch = vi
    .fn()
    .mockRejectedValue(new Error('network')) as unknown as typeof globalThis.fetch
}

// i18next returns raw keys in tests (no full config), so every query below
// matches the i18n key rather than the English copy.
const USERNAME_PLACEHOLDER = /^loginPage\.usernamePlaceholder$/
const PASSWORD_PLACEHOLDER = /^loginPage\.passwordPlaceholder$/
const SSO_BUTTON = /login\.oidcSignIn/i // raw key — t() expands {{provider}} into the key template
const TOGGLE_BUTTON = /continueWithPassword/i // raw key

describe('Login Page — progressive disclosure', () => {
  it('with OIDC disabled: password fields render immediately; no SSO', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)

    await waitFor(() => {
      expect(screen.getByPlaceholderText(USERNAME_PLACEHOLDER)).toBeInTheDocument()
    })
    expect(screen.getByPlaceholderText(PASSWORD_PLACEHOLDER)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: TOGGLE_BUTTON })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: SSO_BUTTON })).not.toBeInTheDocument()
  })

  it('with OIDC enabled: SSO + toggle visible; password fields hidden', async () => {
    mockOidcConfig({ enabled: true, provider_name: 'Authentik' })
    render(<Login />)

    // SSO button is present. i18next renders the raw key when translations
    // aren't wired — match on the raw key prefix.
    await waitFor(() => {
      expect(screen.getByRole('button', { name: SSO_BUTTON })).toBeInTheDocument()
    })
    expect(screen.getByRole('button', { name: TOGGLE_BUTTON })).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(USERNAME_PLACEHOLDER)).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(PASSWORD_PLACEHOLDER)).not.toBeInTheDocument()
  })

  it('clicking the toggle reveals the password form', async () => {
    const user = userEvent.setup()
    mockOidcConfig({ enabled: true, provider_name: 'Authentik' })
    render(<Login />)

    const toggle = await screen.findByRole('button', { name: TOGGLE_BUTTON })
    await user.click(toggle)

    expect(screen.getByPlaceholderText(USERNAME_PLACEHOLDER)).toBeInTheDocument()
    expect(screen.getByPlaceholderText(PASSWORD_PLACEHOLDER)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: TOGGLE_BUTTON })).not.toBeInTheDocument()
  })

  it('OIDC check network failure falls back to password-visible', async () => {
    mockOidcError()
    render(<Login />)

    await waitFor(() => {
      expect(screen.getByPlaceholderText(USERNAME_PLACEHOLDER)).toBeInTheDocument()
    })
    expect(screen.getByPlaceholderText(PASSWORD_PLACEHOLDER)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: SSO_BUTTON })).not.toBeInTheDocument()
  })
})

// What each sso_error code should put on the page. The five refusals and
// no_account are the backend's own English messages (SSO_ACCOUNT_DISABLED in
// app/constants/oidc.py, the rest in app/services/oidc/users.py), word for word.
const SSO_SENTENCES: Record<string, string> = {
  account_disabled: 'User account is disabled',
  email_linked_elsewhere:
    'This email belongs to an account that is linked to a different sign-in. Ask an administrator to allow an SSO relink for it.',
  email_no_password:
    'An account with this email exists but has no password to confirm it. Ask an administrator to allow an SSO relink for it.',
  username_linked_elsewhere:
    'This username belongs to an account that is linked to a different sign-in. Ask an administrator to allow an SSO relink for it.',
  username_no_password:
    'An account with this username exists but has no password to confirm it. Ask an administrator to allow an SSO relink for it.',
  no_account:
    'No MyGarage account matches this sign-in, and automatic account creation is off. Ask an administrator to create your account.',
  cancelled: 'Sign-in was cancelled.',
  expired: 'This sign-in took too long or was already used. Please try again.',
  failed: "Single sign-on didn't work. Please try again, or ask an administrator to check the SSO settings.",
  rate_limited: 'Too many sign-in attempts. Wait a minute, then try again.',
}

describe('Login Page: SSO error from the redirect', () => {
  // The helper wraps BrowserRouter, which reads the real window URL.
  function visit(search: string): void {
    window.history.replaceState(null, '', `/login${search}`)
  }

  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it.each(Object.entries(SSO_SENTENCES))('?sso_error=%s shows its sentence', async (code, sentence) => {
    mockOidcConfig({ enabled: true, provider_name: 'Rauthy' })
    visit(`?sso_error=${code}`)
    render(<Login />)

    expect(await screen.findByText(sentence)).toBeInTheDocument()
  })

  it('the banner is an alert, so a screen reader reads it out', async () => {
    mockOidcConfig({ enabled: true, provider_name: 'Rauthy' })
    visit('?sso_error=failed')
    render(<Login />)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(SSO_SENTENCES.failed)
  })

  it('an unknown code shows the generic sentence, never its own text', async () => {
    mockOidcConfig({ enabled: true, provider_name: 'Rauthy' })
    visit('?sso_error=Call%20555')
    render(<Login />)

    await screen.findByRole('button', { name: SSO_BUTTON })
    expect(document.body.textContent).not.toContain('Call 555')
    expect(screen.getByText(SSO_SENTENCES.failed)).toBeInTheDocument()
  })

  it('no sso_error shows no SSO sentence', async () => {
    mockOidcConfig({ enabled: true, provider_name: 'Rauthy' })
    visit('')
    render(<Login />)

    await screen.findByRole('button', { name: SSO_BUTTON })
    for (const sentence of Object.values(SSO_SENTENCES)) {
      expect(screen.queryByText(sentence)).not.toBeInTheDocument()
    }
    expect(document.body.textContent).not.toContain('login.ssoError')
  })

  it('drops sso_error from the URL after mount and keeps the sentence', async () => {
    mockOidcConfig({ enabled: true, provider_name: 'Rauthy' })
    visit('?sso_error=expired')
    render(<Login />)

    expect(await screen.findByText(SSO_SENTENCES.expired)).toBeInTheDocument()
    await waitFor(() => {
      expect(window.location.search).toBe('')
    })
    expect(window.location.pathname).toBe('/login')
    expect(screen.getByText(SSO_SENTENCES.expired)).toBeInTheDocument()
  })
})

// L-1: the step-up miss that arms the lock sends the browser here with a reason.
describe('Login Page: signed out by the server, with a reason', () => {
  const LOCKED_15 = 'Too many failed attempts, so you were signed out. Try again in 15 minutes.'
  const LOCKED_1 = 'Too many failed attempts, so you were signed out. Try again in 1 minute.'
  const LOCKED_60 = 'Too many failed attempts, so you were signed out. Try again in 60 minutes.'
  const LOCKED_NO_WAIT = 'Too many failed attempts, so you were signed out. Try again later.'

  function visit(search: string): void {
    window.history.replaceState(null, '', `/login${search}`)
  }

  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it.each([
    ['?signed_out=step_up_lockout&retry_minutes=15', LOCKED_15],
    ['?signed_out=step_up_lockout&retry_minutes=1', LOCKED_1],
    ['?signed_out=step_up_lockout&retry_minutes=60', LOCKED_60],
    ['?signed_out=step_up_lockout&retry_minutes=61', LOCKED_NO_WAIT],
    ['?signed_out=step_up_lockout', LOCKED_NO_WAIT],
    ['?signed_out=step_up_lockout&retry_minutes=15%20minutes%2C%20call%20555', LOCKED_NO_WAIT],
  ])('%s says why, in its own words', async (search, sentence) => {
    mockOidcConfig({ enabled: false })
    visit(search)
    render(<Login />)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(sentence)
    expect(document.body.textContent).not.toContain('call 555')
  })

  it('an unknown reason shows nothing, never its own text', async () => {
    mockOidcConfig({ enabled: false })
    visit('?signed_out=Call%20555&retry_minutes=15')
    render(<Login />)

    await screen.findByPlaceholderText(USERNAME_PLACEHOLDER)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(document.body.textContent).not.toContain('Call 555')
    expect(document.body.textContent).not.toContain('login.signedOut')
  })

  it('drops both params from the URL after mount and keeps the sentence', async () => {
    mockOidcConfig({ enabled: false })
    visit('?signed_out=step_up_lockout&retry_minutes=15')
    render(<Login />)

    expect(await screen.findByText(LOCKED_15)).toBeInTheDocument()
    await waitFor(() => {
      expect(window.location.search).toBe('')
    })
    expect(window.location.pathname).toBe('/login')
    expect(screen.getByText(LOCKED_15)).toBeInTheDocument()
  })

  it('a new sign-in attempt clears it', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockResolvedValueOnce({ status: 'totp_required' })
    visit('?signed_out=step_up_lockout&retry_minutes=15')
    render(<Login />)
    await screen.findByText(LOCKED_15)

    const user = userEvent.setup()
    await user.type(screen.getByPlaceholderText(USERNAME_PLACEHOLDER), 'jamey')
    await user.type(screen.getByPlaceholderText(PASSWORD_PLACEHOLDER), 'hunter22')
    await user.click(screen.getByRole('button', { name: 'login.submit' }))

    await waitFor(() => expect(screen.queryByText(LOCKED_15)).not.toBeInTheDocument())
  })
})

describe('Login Page: a rejected sign-in', () => {
  const signIn = async (): Promise<void> => {
    const user = userEvent.setup()
    await user.type(await screen.findByPlaceholderText(USERNAME_PLACEHOLDER), 'jamey')
    await user.type(screen.getByPlaceholderText(PASSWORD_PLACEHOLDER), 'hunter22')
    await user.click(screen.getByRole('button', { name: 'login.submit' }))
  }
  // The field messages are alerts too, so the banner is the alert that isn't one of them.
  const banner = (): HTMLElement | null =>
    screen.queryAllByRole('alert').find((el) => el.tagName !== 'P') ?? null

  it('a non-422 failure shows the banner and no field error', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockRejectedValueOnce(new Error('Network Error'))
    render(<Login />)
    await signIn()

    await waitFor(() => expect(banner()).toHaveTextContent('Failed to login.signInAction. Network Error'))
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('a 422 on username shows under username and no banner', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockRejectedValueOnce(validationError({ username: 'String should have at most 100 characters' }))
    render(<Login />)
    await signIn()

    const username = screen.getByPlaceholderText(USERNAME_PLACEHOLDER)
    await waitFor(() =>
      expect(username.parentElement).toHaveTextContent('String should have at most 100 characters')
    )
    expect(banner()).toBeNull()
  })

  // Named controls that aren't payload fields go here. None today.
  const UI_ONLY: string[] = []

  // Guard for knownFields drift and silent fields: a 422 on any field the form
  // registers has to show up under that field. Mutants: drop a name from
  // knownFields (it goes to the banner), or drop a field's error (it goes silent).
  it('guard: a 422 on each field shows under it', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    await signIn()
    await waitFor(() => expect(loginMock).toHaveBeenCalledTimes(1))
    const form = screen.getByPlaceholderText(USERNAME_PLACEHOLDER).closest('form') as HTMLFormElement
    const names = registeredFieldNames(form, UI_ONLY)
    // An empty sweep would pass, so pin the names it must contain.
    expect(names).toEqual(expect.arrayContaining(['username', 'password']))

    const wrong: string[] = []
    for (const name of names) {
      const got = await whereA422Lands(form, loginMock, name, `bad ${name}`, banner)
      if (got !== 'field') wrong.push(`${name}: ${got}`)
    }
    expect(wrong).toEqual([])
  })
})

describe('Login Page: a login filled in by a password manager', () => {
  // What Safari and the Passwords app do: set the value in one input event
  // that carries no typing inputType.
  const fill = (el: HTMLElement, value: string): void => {
    fireEvent.input(el, { target: { value } })
  }
  const fields = async (): Promise<[HTMLElement, HTMLElement]> => [
    await screen.findByPlaceholderText(USERNAME_PLACEHOLDER),
    screen.getByPlaceholderText(PASSWORD_PLACEHOLDER),
  ]
  const nextTask = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0))
  // A person clicking the field, then a task later, so the hook has armed.
  const gesture = async (el: HTMLElement): Promise<void> => {
    fireEvent.pointerDown(el)
    await nextTask()
  }
  // Longer than the hook's settle delay, so "not called" means it never will be.
  const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 300))

  beforeEach(() => {
    autofilled.clear()
  })

  it('signs in without Enter or a click once both fields are filled', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')

    await waitFor(() => expect(loginMock).toHaveBeenCalledWith('jamey', 'hunter22'))
    expect(loginMock).toHaveBeenCalledTimes(1)
  })

  it('a fill seen only as change events signs in too', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fireEvent.change(username, { target: { value: 'jamey' } })
    fireEvent.change(password, { target: { value: 'hunter22' } })

    await waitFor(() => expect(loginMock).toHaveBeenCalledWith('jamey', 'hunter22'))
  })

  it('a typed login, then leaving the field, still waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    const user = userEvent.setup()
    await user.type(username, 'jamey')
    await user.type(password, 'hunter22')
    await user.tab()
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('a typed login still waits for Enter or the button', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    const user = userEvent.setup()
    await user.type(username, 'jamey')
    await user.type(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('a pasted password still waits for Enter or the button', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    const user = userEvent.setup()
    await user.type(username, 'jamey')
    await user.click(password)
    await user.paste('hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('a password filled with no username waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [, password] = await fields()
    await gesture(password)
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('a failed sign-in is not retried by a second fill', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockRejectedValueOnce(new Error('Network Error'))
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await waitFor(() => expect(loginMock).toHaveBeenCalledTimes(1))

    fill(password, '')
    fill(password, 'hunter23')
    await settle()

    expect(loginMock).toHaveBeenCalledTimes(1)
  })

  // Firefox and Bitwarden filling on page load, and Chrome filling right after
  // a logout: nobody touched the form, so it's not a fill anyone asked for.
  it('a fill with no gesture since the page opened waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it("a fill during the gesture's own task waits", async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    fireEvent.pointerDown(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  // Chrome's on-load fill: the fields are marked autofilled before the person
  // clicks, and the value only shows up after that click.
  it('a field the browser autofilled before the gesture waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    autofilled.add(username)
    autofilled.add(password)
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('clearing an autofilled field, then picking a login, signs in', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    autofilled.add(username)
    autofilled.add(password)
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()
    expect(loginMock).not.toHaveBeenCalled()

    const user = userEvent.setup()
    await user.clear(password)
    await user.clear(username)
    autofilled.delete(password)
    autofilled.delete(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')

    await waitFor(() => expect(loginMock).toHaveBeenCalledWith('jamey', 'hunter22'))
  })

  // Bitwarden fakes a click and keystrokes before it fills; none are trusted.
  it("a script's fake keystroke doesn't count as a gesture", async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    const fake = new KeyboardEvent('keydown', { bubbles: true })
    untrusted.add(fake)
    username.dispatchEvent(fake)
    await nextTask()
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('a click outside the login fields does not count', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    fireEvent.pointerDown(document.body)
    await nextTask()
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  // Asking for the password form isn't asking for a fill.
  it('continue with password, then a fill when the fields appear, waits', async () => {
    mockOidcConfig({ enabled: true, provider_name: 'Authentik' })
    render(<Login />)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: TOGGLE_BUTTON }))
    const [username, password] = await fields()
    await nextTask()
    fill(username, 'jamey')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('an undo that refills a field waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fireEvent.input(password, { target: { value: 'hunter22' }, inputType: 'historyUndo' })
    fill(username, 'jamey')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('editing a filled password, then filling the username, waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fill(password, 'hunter22')
    const user = userEvent.setup()
    await user.type(password, 'x')
    fill(username, 'jamey')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  // Safari's list opens on a key press too, so a key in the field arms it.
  it('a key pressed in the field counts as asking for the fill', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    fireEvent.keyDown(username, { key: 'ArrowDown' })
    await nextTask()
    fill(username, 'jamey')
    fill(password, 'hunter22')

    await waitFor(() => expect(loginMock).toHaveBeenCalledWith('jamey', 'hunter22'))
  })

  it("a click on a field's label counts as asking for the fill", async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    fireEvent.pointerDown(screen.getByText('login.usernameOrEmail'))
    await nextTask()
    fill(username, 'jamey')
    fill(password, 'hunter22')

    await waitFor(() => expect(loginMock).toHaveBeenCalledWith('jamey', 'hunter22'))
  })

  // A keyboard that sends no inputType still types one character at a time.
  it('a one-character change waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'h')
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it('editing a field right after a fill cancels the sign-in', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')
    fireEvent.input(username, { target: { value: 'jamey2' }, inputType: 'insertText' })
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })

  it("a sign-in the person starts right after a fill isn't sent twice", async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockRejectedValueOnce(new Error('Network Error'))
    render(<Login />)
    const [username, password] = await fields()
    await gesture(username)
    fill(username, 'jamey')
    fill(password, 'hunter22')
    fireEvent.click(screen.getByRole('button', { name: 'login.submit' }))
    // The person's sign-in fails, so wait for its banner before settling.
    await screen.findByRole('alert')
    await settle()

    expect(loginMock).toHaveBeenCalledTimes(1)
  })

  it("a fill while the person's own sign-in is still going doesn't send another", async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockReturnValue(new Promise(() => {}))
    render(<Login />)
    const [username, password] = await fields()
    const user = userEvent.setup()
    await user.type(username, 'jamey')
    await user.type(password, 'hunter22{Enter}')
    await waitFor(() => expect(loginMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(password).toBeDisabled())

    fill(password, '')
    fill(password, 'hunter22')
    await settle()

    expect(loginMock).toHaveBeenCalledTimes(1)
  })

  it('typing a username after a filled password, then leaving it, waits', async () => {
    mockOidcConfig({ enabled: false })
    render(<Login />)
    const [username, password] = await fields()
    await gesture(password)
    fill(password, 'hunter22')
    await settle()
    const user = userEvent.setup()
    await user.type(username, 'jamey')
    await user.tab()
    await settle()

    expect(loginMock).not.toHaveBeenCalled()
  })
})

describe('Login Page: second-factor sign-in', () => {
  const usernamePlaceholder = /^loginPage\.usernamePlaceholder$/
  const passwordPlaceholder = /^loginPage\.passwordPlaceholder$/

  async function submitPassword(): Promise<void> {
    const user = userEvent.setup()
    await user.type(await screen.findByPlaceholderText(usernamePlaceholder), 'jamey')
    await user.type(screen.getByPlaceholderText(passwordPlaceholder), 'hunter22')
    await user.click(screen.getByRole('button', { name: 'login.submit' }))
  }

  it('asks for a TOTP or recovery code and sends it to the verifier', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockResolvedValueOnce({ status: 'totp_required' })
    render(<Login />)
    await submitPassword()

    const code = await screen.findByLabelText('login.twoFactor.codeLabel')
    expect(screen.getByText('login.twoFactor.prompt')).toBeInTheDocument()
    fireEvent.change(code, { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: 'login.twoFactor.verify' }))

    await waitFor(() => expect(verifyLoginCodeMock).toHaveBeenCalledWith('123456'))
  })

  it('shows the enrollment QR and recovery codes before continuing', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockResolvedValueOnce({ status: 'enrollment_required' })
    render(<Login />)
    await submitPassword()

    await waitFor(() => expect(beginRequiredEnrollmentMock).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('SECRET')).toBeInTheDocument()
    expect(screen.getByTitle('login.twoFactor.qrTitle')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('login.twoFactor.codeLabel'), {
      target: { value: '654321' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'login.twoFactor.confirmEnrollment' }))

    await waitFor(() =>
      expect(confirmRequiredEnrollmentMock).toHaveBeenCalledWith('654321'),
    )
    expect(await screen.findByText('AAAA-BBBB-CCCC-DDDD')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'login.twoFactor.continue' })).toBeInTheDocument()
  })
})

// slowapi's limit and the two-factor lock both answer 429. The limit gets the
// same sentence as a limited SSO attempt; the lock says why in its own detail.
describe('Login Page: a limited or locked sign-in', () => {
  const tooMany = (data: unknown): unknown => ({
    isAxiosError: true,
    message: 'Request failed with status code 429',
    response: { status: 429, data },
  })
  // What the backend sends today, and what slowapi sent before it had a detail.
  const LIMITED = {
    error: 'Rate limit exceeded: 5 per 1 minute',
    detail: 'Too many requests. Try again later.',
    code: 'rate_limited',
  }
  const LIMITED_BARE = { error: 'Rate limit exceeded: 5 per 1 minute' }
  const LOCKED = 'Too many authentication attempts. Try again in 15 minutes.'

  async function submitPassword(): Promise<void> {
    const user = userEvent.setup()
    await user.type(await screen.findByPlaceholderText(USERNAME_PLACEHOLDER), 'jamey')
    await user.type(screen.getByPlaceholderText(PASSWORD_PLACEHOLDER), 'hunter22')
    await user.click(screen.getByRole('button', { name: 'login.submit' }))
  }

  // Waits for the step to finish, so its last state update lands inside the test.
  async function submitCode(): Promise<void> {
    fireEvent.change(await screen.findByLabelText('login.twoFactor.codeLabel'), {
      target: { value: '123456' },
    })
    const verify = screen.getByRole('button', { name: 'login.twoFactor.verify' })
    fireEvent.click(verify)
    await waitFor(() => expect(verifyLoginCodeMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(verify).toBeEnabled())
  }

  it.each([
    ['with its detail and code', LIMITED],
    ['with no detail', LIMITED_BARE],
    ['from a proxy, as plain text', 'Too Many Requests'],
  ])('a limited password step says to wait a minute (%s)', async (_, body) => {
    mockOidcConfig({ enabled: false })
    loginMock.mockRejectedValueOnce(tooMany(body))
    render(<Login />)
    await submitPassword()

    expect(await screen.findByRole('alert')).toHaveTextContent(SSO_SENTENCES.rate_limited)
  })

  it('a limited code step says to wait a minute, and keeps the code form', async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockResolvedValueOnce({ status: 'totp_required' })
    verifyLoginCodeMock.mockRejectedValueOnce(tooMany(LIMITED))
    render(<Login />)
    await submitPassword()
    await submitCode()

    expect(await screen.findByRole('alert')).toHaveTextContent(SSO_SENTENCES.rate_limited)
    // The sign-in is still good, so the next code can go in a minute later.
    expect(screen.getByLabelText('login.twoFactor.codeLabel')).toBeInTheDocument()
  })

  it("a locked factor goes back to the password step with the lock's own words", async () => {
    mockOidcConfig({ enabled: false })
    loginMock.mockResolvedValueOnce({ status: 'totp_required' })
    verifyLoginCodeMock.mockRejectedValueOnce(tooMany({ detail: LOCKED }))
    render(<Login />)
    await submitPassword()
    fireEvent.change(await screen.findByLabelText('login.twoFactor.codeLabel'), {
      target: { value: '123456' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'login.twoFactor.verify' }))

    // The lock outlasts this sign-in, so its code form can't work again.
    expect(await screen.findByPlaceholderText(USERNAME_PLACEHOLDER)).toBeInTheDocument()
    expect(screen.queryByLabelText('login.twoFactor.codeLabel')).not.toBeInTheDocument()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(LOCKED)
    expect(alert).not.toHaveTextContent(SSO_SENTENCES.rate_limited)
    expect(alert).not.toHaveTextContent('An error occurred')
  })
})
