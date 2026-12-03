import type { FieldValues, UseFormSetError, Path } from 'react-hook-form'
import { parseApiError, tSafe, withUnplacedProblems } from './httpErrorHandler'
import type { ParsedApiError } from './httpErrorHandler'
import type { FieldProblem } from './apiValidation'
import { formatAtPrecision, withUnitLabel, type QuantityFormat } from './unitFormat'

/**
 * How a form shows one converted field. Pass the formatter the form already
 * converts and labels that field with (`u.distance`); a field shown some other
 * way (an interval past a baseline, a supply's own unit) passes its own three.
 */
export type DisplayUnit = Pick<QuantityFormat, 'label' | 'precision' | 'toDisplay'>

/** The fields a form shows in converted units, each with its DisplayUnit. */
export type FieldUnits<K extends string = string> = Partial<Record<K, DisplayUnit>>

/**
 * A field that shows how far past a baseline the value is (a reminder's
 * mileage interval), so a bound on the absolute value reads as an interval.
 */
export function pastBaseline(unit: DisplayUnit, baseline: number): DisplayUnit {
  return {
    label: unit.label,
    precision: unit.precision,
    toDisplay: (canonical) => (canonical == null ? null : unit.toDisplay(canonical - baseline)),
  }
}

/**
 * A field that takes more places than its readout shows (a fuel volume takes
 * three, its readout two), so a bound on it reads at the precision it accepts.
 */
export function editableAt(unit: DisplayUnit, precision: number): DisplayUnit {
  return { label: unit.label, precision, toDisplay: (canonical) => unit.toDisplay(canonical) }
}

interface BoundRule {
  /** Where Pydantic puts the number in `ctx`. */
  key: 'le' | 'lt' | 'ge' | 'gt'
  upper: boolean
  inclusive: boolean
}

const BOUND_RULES: Readonly<Record<string, BoundRule>> = {
  less_than_equal: { key: 'le', upper: true, inclusive: true },
  less_than: { key: 'lt', upper: true, inclusive: false },
  greater_than_equal: { key: 'ge', upper: false, inclusive: true },
  greater_than: { key: 'gt', upper: false, inclusive: false },
}

const BOUND_COPY = {
  atMost: ['httpError.bound.atMost', 'Must be at most {{bound}}'],
  lessThan: ['httpError.bound.lessThan', 'Must be less than {{bound}}'],
  atLeast: ['httpError.bound.atLeast', 'Must be at least {{bound}}'],
  moreThan: ['httpError.bound.moreThan', 'Must be more than {{bound}}'],
} as const

// Float dust from a conversion shouldn't push a whole number over the next step.
const ROUNDING_SLACK = 1e-9

/** Whether a bigger canonical value reads smaller in this unit (MPG against L/100km). */
function runsBackwards(unit: DisplayUnit): boolean {
  const one = unit.toDisplay(1)
  const two = unit.toDisplay(2)
  return one !== null && two !== null && two < one
}

/**
 * A server bound said in the unit the field shows, or null to keep the
 * server's own text. The server's number is canonical (km, L, °C), so it reads
 * wrong under a field in miles. The number is rounded at the precision the
 * field takes (see `editableAt`), the way that keeps it a number the server accepts.
 */
function boundMessage(problem: FieldProblem, unit: DisplayUnit | undefined): string | null {
  const rule = BOUND_RULES[problem.type]
  if (!unit || !rule) return null
  const bound = problem.ctx?.[rule.key]
  if (typeof bound !== 'number' || !Number.isFinite(bound)) return null
  const display = unit.toDisplay(bound)
  if (display === null || !Number.isFinite(display)) return null

  const upper = rule.upper !== runsBackwards(unit)
  const step = 10 ** unit.precision
  // "At most" floors and "at least" ceils, so the number is one it takes.
  // "Less than" ceils and "more than" floors, so the next step in is one it takes.
  const roundUp = upper !== rule.inclusive
  const rounded = roundUp
    ? Math.ceil(display * step - ROUNDING_SLACK) / step
    : Math.floor(display * step + ROUNDING_SLACK) / step
  // + 0 turns a -0 from the rounding into 0, or a zero bound reads "-0".
  const text = withUnitLabel(formatAtPrecision(rounded + 0, unit.precision), unit.label)
  const [key, fallback] = upper
    ? rule.inclusive ? BOUND_COPY.atMost : BOUND_COPY.lessThan
    : rule.inclusive ? BOUND_COPY.atLeast : BOUND_COPY.moreThan
  return tSafe(key, fallback, { bound: text })
}

interface FieldSplit {
  /** Problems attached to a control the user can see. */
  attached: FieldProblem[]
  /** Problems with nowhere to go: the caller MUST surface these itself. */
  unhandled: FieldProblem[]
}

export interface ApplyResult extends FieldSplit {
  /**
   * The failed request, parsed once. Build the banner from it with
   * `actionErrorMessage` rather than parsing the error a second time.
   */
  parsed: ParsedApiError
}

/**
 * Split a failed request's field problems into ones matching a rendered
 * control ("attached") vs everything else ("unhandled"). Shared by the two
 * split-application paths below (react-hook-form's `setFieldError` and a
 * controlled form's own `Record<field, message>` state), so both use the
 * exact same matching rule instead of two independently-maintained copies.
 *
 * Matching is exact-string on the field name. Nested react-hook-form paths
 * like `items.0.qty` will only attach if the caller enumerates that exact
 * expanded path; otherwise they route to `unhandled` for the caller's toast.
 * A bound on a field listed in `units` is said in that field's unit.
 */
function splitFieldProblems(
  fieldErrors: FieldProblem[],
  knownFields: readonly string[],
  units: FieldUnits = {}
): FieldSplit {
  const attached: FieldProblem[] = []
  const unhandled: FieldProblem[] = []
  for (const problem of fieldErrors) {
    if (knownFields.includes(problem.field)) {
      const unit = Object.hasOwn(units, problem.field) ? units[problem.field] : undefined
      const converted = boundMessage(problem, unit)
      attached.push(converted === null ? problem : { ...problem, message: converted })
    } else {
      unhandled.push(problem)
    }
  }
  return { attached, unhandled }
}

/** The parse, told which problems this form left unplaced, for the banner's wording. */
function placed(parsed: ParsedApiError, unhandled: FieldProblem[]): ParsedApiError {
  return withUnplacedProblems(parsed, unhandled)
}

/**
 * Attach a failed request's field problems to the controls that caused them.
 *
 * Only fields the form actually registers are attached. A problem addressed to
 * anything else (a query parameter, a field this form does not render) is
 * returned as `unhandled`, because react-hook-form silently keeps an error for
 * an unregistered name and the user would never see it.
 *
 * [rev2] Callers must surface `unhandled`. The previous boolean return caused a
 * mixed payload to suppress the toast and lose the unmapped problem entirely.
 *
 * `units` names the fields the form shows in converted units, so a server
 * bound under one reads in that unit instead of canonical km or L.
 */
export function applyServerErrors<T extends FieldValues>(
  setFieldError: UseFormSetError<T>,
  error: unknown,
  knownFields: ReadonlyArray<Path<T>>,
  units?: FieldUnits<Path<T>>
): ApplyResult {
  const parsed = parseApiError(error)
  const result = splitFieldProblems(parsed.fieldErrors, knownFields, units)
  for (const problem of result.attached) {
    setFieldError(problem.field as Path<T>, { type: 'server', message: problem.message })
  }
  return { ...result, parsed: placed(parsed, result.unhandled) }
}

/**
 * Same split as {@link applyServerErrors}, for the handful of controlled
 * (non-react-hook-form) forms that track field errors as a plain
 * `Record<field, message>` instead of calling an RHF `setFieldError`.
 *
 * The caller owns showing the banner: `attached.length === 0 ||
 * unhandled.length > 0` mirrors the RHF-side gate: a 422 that
 * matches nothing, or leaves a problem unmapped, must still surface
 * SOMETHING, or it writes to state, renders nothing, and suppresses the
 * banner too (the exact silent-failure bug this function exists to close).
 */
export function applyControlledFieldErrors(
  error: unknown,
  knownFields: readonly string[],
  units?: FieldUnits
): ApplyResult & { errorsByField: Record<string, string> } {
  const parsed = parseApiError(error)
  const result = splitFieldProblems(parsed.fieldErrors, knownFields, units)
  const errorsByField = Object.fromEntries(result.attached.map((p) => [p.field, p.message]))
  return { ...result, parsed: placed(parsed, result.unhandled), errorsByField }
}

/**
 * Drop one field's error from a controlled form's error map, for its change
 * handler: once the user edits the field, the old message is stale. Use it as
 * `setFieldErrors((prev) => withoutFieldError(prev, key))`.
 *
 * Hands back the same object when the map has no entry for the key, so React
 * skips the re-render on every keystroke of a field that was fine all along.
 */
export function withoutFieldError<T extends Partial<Record<string, string>>>(errors: T, key: string): T {
  if (!Object.hasOwn(errors, key)) return errors
  const next = { ...errors }
  delete next[key]
  return next
}
