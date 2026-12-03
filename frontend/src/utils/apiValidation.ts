/**
 * One field problem out of a 422. MyGarage's own handler sends the list as
 * `details` inside `{ error, message, details }`; FastAPI's default sends it as
 * a `detail` array. Either way each item looks like:
 *
 *   { type: 'decimal_parsing', loc: ['body','premium_amount'], msg: '…', input: '528,25' }
 *
 * Named apart from the generated `ValidationProblem`, which is the whole envelope.
 */

export interface FieldValidationIssue {
  type: string
  loc: (string | number)[]
  msg: string
  input?: unknown
  /** The rule's own values, e.g. `{ le: 99999999.99 }` for a bound. */
  ctx?: unknown
}

/** The `field` of a problem about the whole body (a model validator), which no control owns. */
export const FORM_LEVEL = ''

export interface FieldProblem {
  /** react-hook-form field path, e.g. `premium_amount` or `items.0.qty`; FORM_LEVEL for the whole body. */
  field: string
  message: string
  type: string
  /** The rule's values when the server sent them as an object. */
  ctx?: Readonly<Record<string, unknown>>
}

// Pydantic puts this in front of a validator's own message. Nobody wants to read it.
const VALUE_ERROR_PREFIX = 'Value error, '

// A validator's own rule, the only kind of problem worth showing as words when
// no field shows it. A missing or malformed body is a client bug, so it stays generic.
const RULE_TYPES: ReadonlySet<string> = new Set(['value_error', 'assertion_error'])

/** Whether a problem is one of the app's own rules, said in words. */
export function isRule(problem: FieldProblem): boolean {
  return RULE_TYPES.has(problem.type)
}

/** Whether a problem is one of the form's own rules about the whole body, said in words. */
export function isFormRule(problem: FieldProblem): boolean {
  return problem.field === FORM_LEVEL && isRule(problem)
}

/** A loc is a path, so only names and list indexes belong in it. */
const isLocSegment = (segment: unknown): segment is string | number =>
  typeof segment === 'string' || typeof segment === 'number'

export function isFieldValidationIssueArray(detail: unknown): detail is FieldValidationIssue[] {
  // An empty list has no problem to show, so it's not one of these.
  return (
    Array.isArray(detail) &&
    detail.length > 0 &&
    detail.every(
      p =>
        typeof p === 'object' &&
        p !== null &&
        Array.isArray((p as FieldValidationIssue).loc) &&
        (p as FieldValidationIssue).loc.every(isLocSegment) &&
        typeof (p as FieldValidationIssue).msg === 'string' &&
        typeof (p as FieldValidationIssue).type === 'string'
    )
  )
}

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

/**
 * Flatten problems into field-addressable form.
 *
 * A leading `body` segment is dropped so the remainder matches the form field
 * name. Any other prefix (`query`, `path`, `header`) is KEPT so it can never be
 * mistaken for a form field, and will fall through to a toast. A loc of just
 * `body` (or nothing) is the whole body: it comes back as FORM_LEVEL. Every
 * message loses Pydantic's "Value error, " in front.
 */
export function parseValidationErrors(detail: unknown): FieldProblem[] {
  if (!isFieldValidationIssueArray(detail)) return []

  return detail.map((p) => {
    const segments = p.loc[0] === 'body' ? p.loc.slice(1) : p.loc
    const message = p.msg.startsWith(VALUE_ERROR_PREFIX) ? p.msg.slice(VALUE_ERROR_PREFIX.length) : p.msg
    const field = segments.length === 0 ? FORM_LEVEL : segments.join('.')
    const problem: FieldProblem = { field, message, type: p.type }
    if (isPlainObject(p.ctx)) problem.ctx = p.ctx
    return problem
  })
}
