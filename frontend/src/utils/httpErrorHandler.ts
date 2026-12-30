/**
 * HTTP Error Handler Utility
 *
 * Maps HTTP status codes to user-friendly error messages.
 * Complements backend error handling standardization (v2.11.0).
 *
 * These functions run outside React (interceptors, service helpers, catch
 * blocks) so there is no component to call useTranslation from. They read the
 * i18next singleton defensively via `tSafe`, mirroring the pattern in
 * components/ErrorBoundary.tsx: a hard English default plus a try/catch, so an
 * error path can never itself throw or render a raw key.
 *
 * Backend-supplied `detail` text is passed through verbatim; only the generic
 * fallbacks below are translated.
 */

import { AxiosError } from 'axios'
import i18next from 'i18next'
import { isRule, parseValidationErrors, isFieldValidationIssueArray } from './apiValidation'
import type { FieldProblem } from './apiValidation'

/**
 * Translate an error string without ever risking a throw.
 *
 * Error handling has to keep working when i18n is the thing that broke (not
 * initialised yet, namespace failed to load). An English message beats an
 * exception inside a catch block.
 */
export function tSafe(key: string, fallback: string, values?: Record<string, unknown>): string {
  try {
    const value = i18next.t(key, { ns: 'common', defaultValue: fallback, ...values })
    return typeof value === 'string' && value.length > 0 ? value : fallback
  } catch {
    return fallback
  }
}

/** A translation key paired with its hard English fallback. */
type Message = readonly [key: string, fallback: string]

/** The `code` on the backend's rate-limit 429 (`rate_limit_exceeded_handler`). */
const RATE_LIMITED = 'rate_limited'

/**
 * HTTP status code to user-friendly message mapping
 */
const STATUS_MESSAGES: Record<number, Message> = {
  400: ['httpError.status.badRequest', 'Invalid request. Please check your input.'],
  401: ['httpError.status.unauthorized', 'Session expired. Please log in again.'],
  403: ['httpError.status.forbidden', 'You do not have permission to perform this action.'],
  404: ['httpError.status.notFound', 'The requested resource was not found.'],
  409: ['httpError.status.conflict', 'This action conflicts with existing data.'],
  // A proxy's 413 is an HTML page, so there's no detail to show. This says what went wrong anyway.
  413: ['httpError.status.payloadTooLarge', 'The file is too large.'],
  422: ['httpError.status.unprocessable', 'The submitted data could not be processed.'],
  // The rate limiter's 429. A blob download or a proxy page never shows its
  // detail, and it said "An error occurred".
  429: ['httpError.status.tooManyRequests', 'Too many requests. Please wait and try again.'],
  500: ['httpError.status.serverError', 'An unexpected server error occurred.'],
  502: ['httpError.status.badGateway', 'Server is temporarily unavailable. Please try again.'],
  503: [
    'httpError.status.serviceUnavailable',
    'Service temporarily unavailable. Please try again shortly.',
  ],
  504: ['httpError.status.gatewayTimeout', 'Request timed out. Please try again.'],
}

/**
 * Context-specific error messages for common operations
 */
const CONTEXT_MESSAGES: Record<string, Record<number, Message>> = {
  database: {
    409: ['httpError.database.conflict', 'A record with this data already exists.'],
    503: ['httpError.database.unavailable', 'Database temporarily unavailable. Please try again.'],
  },
  file: {
    403: ['httpError.file.forbidden', 'Permission denied. Cannot access file.'],
    404: ['httpError.file.notFound', 'File not found.'],
    500: ['httpError.file.serverError', 'Error accessing file.'],
  },
  external_api: {
    503: [
      'httpError.externalApi.unavailable',
      'External service unavailable. Please try again later.',
    ],
    504: ['httpError.externalApi.timeout', 'External service timed out. Please try again.'],
  },
}

const NETWORK_ERROR: Message = [
  'httpError.network',
  'Network error. Please check your connection.',
]
const GENERIC_ERROR: Message = ['httpError.generic', 'An error occurred.']
const UNEXPECTED_ERROR: Message = ['httpError.unexpected', 'An unexpected error occurred.']

/** Messages run together as sentences: ". " between them, never a double period. */
function asSentences(messages: string[]): string {
  return messages.map((m) => m.trim().replace(/\.+$/, '')).join('. ')
}

/**
 * What a banner says for these problems: each of the app's own rules once
 * (two line items missing the same date say it once), or undefined if none is one.
 */
function ruleSentences(problems: FieldProblem[]): string | undefined {
  const messages = [...new Set(problems.filter(isRule).map((p) => p.message))]
  return messages.length > 0 ? asSentences(messages) : undefined
}

/** Resolve a (key, English) pair through i18next. */
const translate = ([key, fallback]: Message): string => tSafe(key, fallback)

// parseApiError stamps what it returns. Handing a parsed error back in then
// gives the same object instead of parsing it as an unknown value, which threw
// away the status and detail and left "An unexpected error occurred".
const PARSED: unique symbol = Symbol('ParsedApiError')

export interface ParsedApiError {
  readonly [PARSED]: true
  /** HTTP status code (0 for network errors) */
  status: number
  /** User-friendly error message */
  message: string
  /** Raw error detail from API response */
  detail?: string
  /** Field-addressable problems from a 422. Empty for every other error. */
  fieldErrors: FieldProblem[]
  /**
   * A 422 problem nothing shows: not a rule the banner says in words, and not
   * under a field. The apply functions narrow it to what their form couldn't place.
   */
  unplacedFieldProblems: boolean
  /** Whether this is a network/connectivity error */
  isNetworkError: boolean
  /** Whether this is a timeout error */
  isTimeout: boolean
  /** Whether user should retry the operation */
  shouldRetry: boolean
}

function isParsedApiError(error: unknown): error is ParsedApiError {
  return typeof error === 'object' && error !== null && PARSED in error
}

const stamp = (fields: Omit<ParsedApiError, typeof PARSED>): ParsedApiError => ({
  [PARSED]: true,
  ...fields,
})

/**
 * Parse an API error into a structured format with user-friendly message.
 *
 * @param error - The error from an API call (typically AxiosError)
 * @param context - Optional context for more specific messages ('database', 'file', 'external_api')
 * @returns Parsed error with user-friendly message
 */
export function parseApiError(error: unknown, context?: string): ParsedApiError {
  if (isParsedApiError(error)) return error

  // Handle Axios errors
  if (isAxiosError(error)) {
    // Network error (no response), so there's no body to read.
    if (!error.response) {
      return stamp({
        status: 0,
        message: translate(NETWORK_ERROR),
        detail: error.message,
        fieldErrors: [],
        unplacedFieldProblems: false,
        isNetworkError: true,
        isTimeout: error.code === 'ECONNABORTED',
        shouldRetry: true,
      })
    }

    const status = error.response.status || 0
    // MyGarage's validation handler sends the 422 list as `details`; FastAPI's
    // default and a raised HTTPException use `detail`. Reading only `detail`
    // meant no 422 ever reached a field, so every form fell back to the banner.
    const data = error.response.data as { detail?: unknown; details?: unknown; code?: unknown } | undefined
    // The limiter's own detail is English, and the status line says the same in the user's language.
    const rawDetail = status === 429 && data?.code === RATE_LIMITED ? undefined : (data?.detail ?? data?.details)
    const fieldErrors = parseValidationErrors(rawDetail)
    // `detail` is human-facing text ONLY. A 422 sends an array, which must never
    // be stringified into a toast; fieldErrors carries that content. Falling
    // back to `error.message` here (axios's own "Request failed with status
    // code NNN") reintroduces the exact opaque string this release exists to
    // remove, and it's the ONLY body shape axios leaves reachable on the 11
    // `responseType: 'blob'` download sites (the error body arrives as an
    // unreadable Blob, so `.detail` never resolves there) plus any non-JSON
    // error page from a proxy. Leave `detail` undefined instead so
    // `getActionErrorMessage` falls through to its translated template.
    // A validator's own rule, at any loc (the whole body, a nested line or a
    // single field), reads as a sentence on its own, so it becomes the detail a
    // banner or toast shows. The backend keeps those plain words (its body
    // message sweep). The apply functions take out what their form attaches.
    const rules = status === 422 ? ruleSentences(fieldErrors) : undefined
    const detail = isFieldValidationIssueArray(rawDetail)
      ? rules
      : typeof rawDetail === 'string'
        ? rawDetail
        : undefined

    // Context-specific message if available, else the general status message
    const entry = CONTEXT_MESSAGES[context || '']?.[status] ?? STATUS_MESSAGES[status]
    let message = entry ? translate(entry) : translate(GENERIC_ERROR)

    // For 409 conflicts, use the API detail if it's more specific
    if (status === 409 && detail && !detail.includes('Exception')) {
      message = detail
    }
    // A 422 that says what's wrong in words beats "could not be processed".
    if (status === 422 && rules) {
      message = rules
    }

    return stamp({
      status,
      message,
      detail,
      fieldErrors,
      unplacedFieldProblems: fieldErrors.some((p) => !isRule(p)),
      isNetworkError: false,
      isTimeout: status === 504,
      shouldRetry: [502, 503, 504].includes(status),
    })
  }

  // Handle standard Error objects
  if (error instanceof Error) {
    return stamp({
      status: 0,
      message: error.message || translate(GENERIC_ERROR),
      detail: error.message,
      fieldErrors: [],
      unplacedFieldProblems: false,
      isNetworkError: false,
      isTimeout: false,
      shouldRetry: false,
    })
  }

  // Handle unknown errors
  return stamp({
    status: 0,
    message: translate(UNEXPECTED_ERROR),
    detail: String(error),
    fieldErrors: [],
    unplacedFieldProblems: false,
    isNetworkError: false,
    isTimeout: false,
    shouldRetry: false,
  })
}

/**
 * The parse once a form has put some of its 422 problems under its own fields,
 * so the banner speaks only for `unplaced`: a rule shown on its field isn't
 * said again up top, and one with no field to go to still is.
 */
export function withUnplacedProblems(parsed: ParsedApiError, unplaced: FieldProblem[]): ParsedApiError {
  const unplacedFieldProblems = unplaced.some((p) => !isRule(p))
  if (parsed.status !== 422 || parsed.fieldErrors.length === 0) {
    return { ...parsed, unplacedFieldProblems }
  }
  const rules = ruleSentences(unplaced)
  return {
    ...parsed,
    detail: rules,
    message: rules ?? translate(STATUS_MESSAGES[422]),
    unplacedFieldProblems,
  }
}

/**
 * Get a user-friendly error message from an API error.
 * Convenience function for simple error display.
 *
 * @param error - The error from an API call
 * @param fallbackMessage - Optional fallback message (already user-ready text)
 * @returns User-friendly error message
 */
export function getErrorMessage(error: unknown, fallbackMessage?: string): string {
  const parsed = parseApiError(error)
  return parsed.message || fallbackMessage || translate(GENERIC_ERROR)
}

/**
 * Get error message with action context.
 *
 * @param error - The error from an API call
 * @param action - The action being performed (e.g., 'save', 'delete', 'load')
 * @returns Contextual error message
 */
export function getActionErrorMessage(error: unknown, action: string): string {
  return actionErrorMessage(parseApiError(error), action)
}

/**
 * {@link getActionErrorMessage} for an error that's already parsed, so a form
 * that parsed it to place field errors doesn't parse it again for the banner.
 *
 * @param parsed - The parsed error, e.g. from `applyServerErrors`
 * @param action - The action being performed (e.g., 'save', 'delete', 'load')
 * @returns Contextual error message
 */
export function actionErrorMessage(parsed: ParsedApiError, action: string): string {
  const failed = (message: string): string =>
    tSafe('httpError.actionFailed', 'Failed to {{action}}. {{message}}', { action, message })

  // A 502/503/504 that says why keeps both the action and the reason: a
  // missing settings key, a busy vehicle lock, AutoRef down. Without one it's
  // the retry line. Status 0 retries too, but its detail is axios's own text.
  if (parsed.shouldRetry) {
    return failed(parsed.status !== 0 && parsed.detail ? parsed.detail : parsed.message)
  }

  const checkInput = (): string =>
    tSafe('httpError.actionFailedCheckInput', 'Failed to {{action}}. Please check your input.', { action })

  // A whole-form rule beside a problem nothing shows says both, or the other one goes silent.
  if (parsed.status === 422 && parsed.detail && parsed.unplacedFieldProblems) {
    return `${parsed.detail}. ${checkInput()}`
  }

  // A backend detail is shown verbatim for these: a 404's "Vehicle not found"
  // beats the generic template, and login's "Incorrect username or password"
  // (401) or "User account is inactive" (403) must not read as "session
  // expired" on a typo. A 413's says what the size limit is. A 429 with a detail is the two-factor lock or AutoRef's
  // quota (the limiter's own has none by now), and "An error occurred" made a
  // locked account look broken.
  if ([400, 401, 403, 404, 413, 422, 429].includes(parsed.status) && parsed.detail) {
    return parsed.detail
  }

  // Without a detail only a 400 or 422 is about the input. A 401, 403 or 404
  // gets its status template below.
  if (parsed.status === 400 || parsed.status === 422) {
    return checkInput()
  }

  // For conflicts, the message is usually descriptive enough
  if (parsed.status === 409) {
    return parsed.message
  }

  return failed(parsed.message)
}

/**
 * Type guard for AxiosError
 */
function isAxiosError(error: unknown): error is AxiosError {
  return (
    typeof error === 'object' &&
    error !== null &&
    'isAxiosError' in error &&
    (error as AxiosError).isAxiosError === true
  )
}

/**
 * For a page that shows the backend's detail as is: that detail, or the
 * translated status line for a rate limit (its own detail is English), else
 * `fallback`. No server answer (a dropped connection, a timeout, a thrown
 * Error) gets `fallback` too.
 *
 * @param error - The error from an API call
 * @param fallback - What to say when the backend said nothing (already user-ready text)
 * @returns The message to show
 */
export function detailOr(error: unknown, fallback: string): string {
  const parsed = parseApiError(error)
  if (isRateLimited(error)) return parsed.message
  // Status 0 means the server never answered, and the detail is axios's or JS's own English.
  return (parsed.status !== 0 && parsed.detail) || fallback
}

/**
 * Determine if an error should trigger a retry attempt.
 *
 * @param error - The error from an API call
 * @returns Whether retry is recommended
 */
export function shouldRetryRequest(error: unknown): boolean {
  const parsed = parseApiError(error)
  return parsed.shouldRetry || parsed.isNetworkError
}

/**
 * Check if error is an authentication error requiring login.
 *
 * @param error - The error from an API call
 * @returns Whether this is an auth error
 */
export function isAuthError(error: unknown): boolean {
  if (isAxiosError(error)) {
    return error.response?.status === 401
  }
  return false
}

/**
 * Check if error is a permission/authorization error.
 *
 * @param error - The error from an API call
 * @returns Whether this is a permission error
 */
export function isPermissionError(error: unknown): boolean {
  if (isAxiosError(error)) {
    return error.response?.status === 403
  }
  return false
}

/**
 * The response's `detail` when it answered with `status`, else undefined.
 * Duck-typed on the response, no axios class check, so a plain object a test
 * rejects with works too.
 */
export function statusDetail(error: unknown, status: number): unknown {
  if (!error || typeof error !== 'object' || !('response' in error)) return undefined
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } }).response
  return response?.status === status ? response.data?.detail : undefined
}

/**
 * The 503 a document read answers when another upload held the PDF reader
 * (`code: pdf_busy`). Nothing was read or saved, so a retry is safe.
 */
export function isPdfBusy(error: unknown): boolean {
  if (!error || typeof error !== 'object' || !('response' in error)) return false
  const response = (error as { response?: { status?: number; data?: { code?: unknown } } }).response
  return response?.status === 503 && response.data?.code === 'pdf_busy'
}

/**
 * A 429 from a rate limit: the backend's own (`code: rate_limited`), or one with
 * no detail at all, like a proxy's or slowapi's before it had one. The
 * two-factor lock's 429 says why in its detail, so it isn't one.
 */
export function isRateLimited(error: unknown): boolean {
  if (!error || typeof error !== 'object' || !('response' in error)) return false
  const response = (error as { response?: { status?: number; data?: unknown } }).response
  if (response?.status !== 429) return false
  const data = response.data
  if (!data || typeof data !== 'object') return true
  const { code, detail } = data as { code?: unknown; detail?: unknown }
  return code === RATE_LIMITED || typeof detail !== 'string'
}

/** The 422 any document read answers for a photo with more pixels than the server reads. */
export function isPhotoTooLarge(error: unknown): boolean {
  return statusDetail(error, 422) === 'photo_too_large'
}

/** The 422 a document read answers when it ran out of its 90 s budget (OCR plus the AI model). */
export function isReadTimedOut(error: unknown): boolean {
  return statusDetail(error, 422) === 'read_timed_out'
}
