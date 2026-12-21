import axios from 'axios'
import {
  parseApiError,
  getErrorMessage,
  getActionErrorMessage,
  shouldRetryRequest,
  isAuthError,
  isPermissionError,
} from '../utils/httpErrorHandler'
import { basePath, withBase } from '../utils/basePath'

const api = axios.create({
  baseURL: withBase('/api'),
  headers: {
    'Content-Type': 'application/json',
  },
  withCredentials: true, // Required for cookie-based authentication
})

// Re-export error utilities for convenience
export {
  parseApiError,
  getErrorMessage,
  getActionErrorMessage,
  shouldRetryRequest,
  isAuthError,
  isPermissionError,
}

// Auth mode mirror — the response interceptor lives outside React and cannot
// read AuthContext, so AuthContext pushes the resolved auth_mode here via
// setApiAuthMode(). It governs whether a 401 should redirect to /login.
let currentAuthMode: string | null = null

export const setApiAuthMode = (mode: string | null): void => {
  currentAuthMode = mode
}

// AuthContext tags its own /auth/me reads with this. A 401 on one of those is
// AuthContext's to judge (an old boot read mustn't sign out a fresh login), so
// the interceptor below leaves it alone and AuthContext calls expireSession()
// itself when the 401 is still the newest word.
export const AUTH_READ: unique symbol = Symbol('mygarage.authRead')

declare module 'axios' {
  interface AxiosRequestConfig {
    [AUTH_READ]?: true
  }
}

// Login and logout POSTs queue behind each other in AuthContext, so one that
// never answers would hold the other forever.
export const SESSION_WRITE_TIMEOUT_MS = 15_000

// Called when a write comes back requires_sign_in while this tab still thinks
// auth is on: somebody turned it off, so AuthContext rereads the public settings.
let authStaleHandler: (() => void) | null = null

export const setAuthStaleHandler = (handler: (() => void) | null): void => {
  authStaleHandler = handler
}

// The server's 400 for a write that needs a signed-in user, with auth off.
function isRequiresSignIn(data: unknown): boolean {
  const detail = (data as { detail?: unknown } | null | undefined)?.detail
  return (
    typeof detail === 'object' &&
    detail !== null &&
    (detail as { detail?: unknown }).detail === 'requires_sign_in'
  )
}

/**
 * Decide whether a 401 response should redirect the browser to /login.
 *
 * In auth_mode='none' there is no login flow, so a 401 — which here means "this
 * endpoint still requires a user" (e.g. /auth/me, widget keys), not "your
 * session expired" — must NOT bounce the user to /login. Doing so stranded
 * auth-disabled users on the login page (bug #98); instead the error surfaces
 * to the caller, which renders an appropriate disabled state. When auth is
 * enabled, an expired/invalid session still redirects, except when already on
 * an auth page.
 */
export function shouldRedirectToLogin(authMode: string | null, pathname: string): boolean {
  if (authMode === 'none') {
    return false
  }
  const base = basePath()
  const p = base && pathname.startsWith(base) ? pathname.slice(base.length) || '/' : pathname
  return p !== '/login' && p !== '/register'
}

// CSRF Token Management (Security Enhancement v2.10.0)
const CSRF_TOKEN_KEY = 'csrf_token'

export const setCSRFToken = (token: string) => {
  sessionStorage.setItem(CSRF_TOKEN_KEY, token)
}

export const getCSRFToken = (): string | null => {
  return sessionStorage.getItem(CSRF_TOKEN_KEY)
}

export const clearCSRFToken = () => {
  sessionStorage.removeItem(CSRF_TOKEN_KEY)
}

// Why the server signed this tab out, from its 401's `code` (STEP_UP_LOCKOUT_CODE
// in app/routes/auth.py). The login page has a sentence for each; any other 401
// goes to a bare /login.
const SIGNED_OUT_REASON_LIST = ['step_up_lockout'] as const
export type SignedOutReason = (typeof SIGNED_OUT_REASON_LIST)[number]
const SIGNED_OUT_REASONS: ReadonlySet<string> = new Set(SIGNED_OUT_REASON_LIST)

const isSignedOutReason = (value: unknown): value is SignedOutReason =>
  typeof value === 'string' && SIGNED_OUT_REASONS.has(value)

/** The login page's params for why it was sent there. */
export const SIGNED_OUT_PARAM = 'signed_out'
export const RETRY_MINUTES_PARAM = 'retry_minutes'

/** Why a 401 signed this tab out, and how long until signing in can work again. */
export interface SignedOut {
  reason: SignedOutReason
  /** Whole minutes; absent when the server didn't say, or said something odd. */
  retryMinutes?: number
}

// The lock is 15 minutes, so a longer wait than an hour is somebody's made-up link.
const MAX_RETRY_MINUTES = 60

const toRetryMinutes = (minutes: number): number | undefined =>
  Number.isInteger(minutes) && minutes >= 1 && minutes <= MAX_RETRY_MINUTES ? minutes : undefined

/** The reason a 401 gives, if it's one the login page knows, with its Retry-After in minutes. */
function signedOutBy(response: { data?: unknown; headers?: unknown } | undefined): SignedOut | undefined {
  const code = (response?.data as { code?: unknown } | null | undefined)?.code
  if (!isSignedOutReason(code)) return undefined
  // Seconds only; the HTTP-date form isn't worth a parser for one header we send ourselves.
  const header = (response?.headers as Record<string, unknown> | undefined)?.['retry-after']
  const seconds = typeof header === 'string' && /^\d+$/.test(header) ? Number(header) : 0
  const retryMinutes = toRetryMinutes(Math.ceil(seconds / 60))
  return retryMinutes === undefined ? { reason: code } : { reason: code, retryMinutes }
}

/**
 * The login page's ?signed_out= reason, checked against the known set, with
 * its minutes when they're a plain whole number. Null for anything else, so
 * nothing a hand-typed URL carries reaches the page.
 */
export function readSignedOut(params: URLSearchParams): SignedOut | null {
  const reason = params.get(SIGNED_OUT_PARAM)
  if (!isSignedOutReason(reason)) return null
  const minutes = params.get(RETRY_MINUTES_PARAM)
  const retryMinutes = minutes !== null && /^[1-9]\d*$/.test(minutes) ? toRetryMinutes(Number(minutes)) : undefined
  return retryMinutes === undefined ? { reason } : { reason, retryMinutes }
}

function loginUrl(signedOut?: SignedOut): string {
  const login = withBase('/login')
  if (!signedOut) return login
  const params = new URLSearchParams({ [SIGNED_OUT_PARAM]: signedOut.reason })
  if (signedOut.retryMinutes !== undefined) params.set(RETRY_MINUTES_PARAM, String(signedOut.retryMinutes))
  return `${login}?${params.toString()}`
}

// Set once a redirect that says why is on its way. A plain 401 landing before
// the page unloads (a poll, a refetch) mustn't swap it for a bare /login.
let leavingWithReason = false

/** Forget a reasoned redirect in flight. A real page unloads instead; tests need this. */
export function forgetSignedOutRedirect(): void {
  leavingWithReason = false
}

/**
 * What a dead session means for this tab: drop the CSRF token and go to /login,
 * saying why when the 401 did (`signedOut`). A reasoned redirect beats a bare one
 * either way round.
 *
 * Skipped entirely mid-SSO (the success and link-account pages read /auth/me
 * before the cookie is there). With auth off there's no login page, so the
 * redirect is suppressed (bug #98) and the 401 surfaces to the caller.
 */
export function expireSession(signedOut?: SignedOut): void {
  const base = basePath()
  const raw = window.location.pathname
  const p = base && raw.startsWith(base) ? raw.slice(base.length) || '/' : raw
  if (p === '/auth/oidc/success' || p === '/auth/link-account') return

  clearCSRFToken()
  if (!shouldRedirectToLogin(currentAuthMode, raw)) return
  if (signedOut) {
    leavingWithReason = true
  } else if (leavingWithReason) {
    return
  }
  window.location.href = loginUrl(signedOut)
}

// A write waits on this fetch before its own timeout even starts, so an
// unanswered one held the write (and a drawer waiting on it) forever. Two of
// these still fit inside the shortest write deadline (30 s).
const CSRF_TIMEOUT_MS = 10_000

// Track CSRF refresh state to prevent multiple simultaneous refreshes
let isRefreshingCSRF = false
let csrfRefreshPromise: Promise<string | null> | null = null

/**
 * Refresh CSRF token from server.
 * This allows recovery when sessionStorage loses the token without requiring re-login.
 * Requires a live session cookie to be present.
 */
const refreshCSRFToken = async (): Promise<string | null> => {
  try {
    // Use a fresh axios instance to avoid interceptor recursion
    const response = await axios.get(withBase('/api/auth/csrf-token'), {
      withCredentials: true,
      timeout: CSRF_TIMEOUT_MS,
    })
    const token = response.data.csrf_token
    if (token) {
      setCSRFToken(token)
      console.log('[CSRF] Token refreshed successfully')
      return token
    }
    return null
  } catch (error) {
    console.error('[CSRF] Failed to refresh token:', error)
    return null
  }
}

// Export for use in response interceptor
export { refreshCSRFToken }

// Request interceptor - Add CSRF token to state-changing requests with auto-recovery
api.interceptors.request.use(
  async (config) => {
    // Add CSRF token to POST/PUT/PATCH/DELETE requests
    if (config.method && ['post', 'put', 'patch', 'delete'].includes(config.method.toLowerCase())) {
      let csrfToken = getCSRFToken()

      // If token is missing, try to refresh it (the session may still be valid)
      if (!csrfToken) {
        console.log('[CSRF] Token missing, attempting refresh...')

        // Prevent multiple simultaneous refresh requests
        if (!isRefreshingCSRF) {
          isRefreshingCSRF = true
          csrfRefreshPromise = refreshCSRFToken()
        }

        // Wait for the refresh to complete
        if (csrfRefreshPromise) {
          csrfToken = await csrfRefreshPromise
        }
        isRefreshingCSRF = false
        csrfRefreshPromise = null
      }

      if (csrfToken) {
        config.headers['X-CSRF-Token'] = csrfToken
      }
    }
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

// Response interceptor - Handle 401/403 errors with CSRF recovery
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config

    // This tab thinks auth is on, the server says it's off. Let AuthContext catch up.
    if (
      error.response?.status === 400 &&
      currentAuthMode !== 'none' &&
      isRequiresSignIn(error.response.data)
    ) {
      // A broken handler must not swap the caller's 400 for its own error.
      try {
        authStaleHandler?.()
      } catch (handlerError) {
        console.error('[Auth] Stale-auth handler failed:', handlerError)
      }
    }

    // Handle 403 CSRF errors with retry
    if (error.response?.status === 403) {
      // `detail` drives CSRF auto-retry, not user-facing text — never route
      // it through getActionErrorMessage. A 422 sends an array here, so
      // guard the type before the substring test; on an array this just
      // means the CSRF path isn't taken, never a throw.
      const detail: unknown = error.response?.data?.detail

      // CSRF error - try to recover once before redirecting
      if (typeof detail === 'string' && detail.includes('CSRF') && !originalRequest._csrfRetried) {
        originalRequest._csrfRetried = true
        console.log('[CSRF] Token invalid/expired, attempting recovery...')

        // Try to get a fresh CSRF token
        const newToken = await refreshCSRFToken()

        if (newToken) {
          // Retry the original request with new token
          originalRequest.headers['X-CSRF-Token'] = newToken
          return api(originalRequest)
        }

        // Recovery failed - redirect to login. Suppressed in auth_mode='none'
        // (same reasoning as the 401 path, bug #98) via shouldRedirectToLogin.
        console.log('[CSRF] Recovery failed, redirecting to login')
        clearCSRFToken()
        if (shouldRedirectToLogin(currentAuthMode, window.location.pathname)) {
          window.location.href = withBase('/login')
        }
      }
    }

    // Handle 401 errors. AuthContext's own reads are its call (AUTH_READ above).
    if (error.response?.status === 401 && !originalRequest?.[AUTH_READ]) {
      expireSession(signedOutBy(error.response))
    }

    return Promise.reject(error)
  }
)

export default api
