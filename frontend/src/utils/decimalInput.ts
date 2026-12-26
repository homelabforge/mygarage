/**
 * Locale-aware parsing of a hand-typed decimal.
 *
 * Deliberately locale-INDEPENDENT wherever the input allows it, so a Polish
 * user typing "528.25" out of habit and an English user typing "528,25" both
 * get what they meant. Locale is consulted for exactly one shape: a single
 * separator followed by exactly three digits ("1,234"), which is simultaneously
 * a legal thousands group and a legal three-place decimal. That case is
 * resolved by locale AND reported via `ambiguous` so the UI can show its
 * reading — a wrong guess on an odometer is a 1000x error.
 *
 * Returns a discriminated result so callers can tell EMPTY from INVALID. The
 * previous behaviour collapsed both to `undefined`, silently discarding bad
 * input on save.
 */

import { getActiveDecimalMark, type DecimalMark } from '@/constants/i18n'
import { decimalText } from './exactDecimal'

export type DecimalParseResult =
  | { kind: 'empty' }
  | { kind: 'value'; value: number; ambiguous: boolean }
  | { kind: 'invalid' }

/**
 * Grouping characters people type or paste.
 *
 * `\s` already covers NBSP (U+00A0) and narrow NBSP (U+202F) — verified — so do
 * NOT add those as literal characters. Invisible characters in a character
 * class survive neither code review nor copy-paste reliably.
 */
const GROUPING_CHARS = /[\s']/g

/** Anything that is not a digit, separator or sign — currency symbols, stray letters. */
const NON_NUMERIC = /[^\d.,+-]/g

/** A well-formed thousands grouping: first group 1-3 digits, every later group exactly 3. */
const groupingWellFormed = (parts: string[]): boolean =>
  parts[0] !== '' && parts[0].length <= 3 && parts.slice(1).every(p => p.length === 3)

/**
 * Read what someone typed into a number box.
 *
 * Only one shape needs to know the reader's decimal mark: one separator with
 * exactly three digits after it ("1,234"), which is a decimal or a thousands
 * group depending on who typed it. Everything else reads the same either way.
 *
 * @param raw The box's text.
 * @param mark The reader's decimal mark (`getActiveDecimalMark()`).
 * @returns The number, or why there isn't one. `ambiguous` means both readings
 *   were valid and the mark picked one.
 */
export function parseDecimalInput(raw: string, mark: DecimalMark): DecimalParseResult {
  if (typeof raw !== 'string') return { kind: 'invalid' }

  const trimmed = raw.trim()
  if (trimmed === '') return { kind: 'empty' }

  // Reject scientific notation outright: stripping the exponent character would
  // turn "1e5" into "15", and silently wrong is worse than rejected.
  if (/[eE]/.test(trimmed)) return { kind: 'invalid' }

  let s = trimmed.replace(GROUPING_CHARS, '').replace(NON_NUMERIC, '')
  if (s === '') return { kind: 'invalid' }

  let sign = 1
  if (s.startsWith('-')) {
    sign = -1
    s = s.slice(1)
  } else if (s.startsWith('+')) {
    s = s.slice(1)
  }
  if (s === '' || /[+-]/.test(s)) return { kind: 'invalid' }

  const dots = (s.match(/\./g) ?? []).length
  const commas = (s.match(/,/g) ?? []).length

  let normalized: string
  let ambiguous = false

  if (dots === 0 && commas === 0) {
    normalized = s
  } else if (dots > 0 && commas > 0) {
    // Both kinds present: the LAST is the decimal point, the other groups.
    const decimal = s.lastIndexOf('.') > s.lastIndexOf(',') ? '.' : ','
    const grouping = decimal === '.' ? ',' : '.'
    if ((decimal === '.' ? dots : commas) > 1) return { kind: 'invalid' }

    const [intPart, fracPart] = s.split(decimal)
    // [rev2] the grouping character may appear ONLY in the integer part, and
    // only as exact three-digit groups. Without this, "12,34.56" parsed as
    // 1234.56 instead of being rejected.
    if (fracPart.includes(grouping)) return { kind: 'invalid' }
    const groups = intPart.split(grouping)
    if (!groupingWellFormed(groups)) return { kind: 'invalid' }
    normalized = groups.join('') + '.' + fracPart
  } else {
    const separator = dots > 0 ? '.' : ','
    const count = dots > 0 ? dots : commas
    const parts = s.split(separator)

    if (count > 1) {
      // One kind repeated: only a grouping reading is possible.
      if (!groupingWellFormed(parts)) return { kind: 'invalid' }
      normalized = parts.join('')
    } else {
      // Exactly one separator. A grouping reading is possible only if the
      // groups are well formed, which already means a tail of exactly three digits.
      const groupingReadingValid = groupingWellFormed(parts)
      if (groupingReadingValid) {
        // Both readings are legal, so this is the ambiguous shape.
        ambiguous = true
        normalized = mark === separator ? parts.join('.') : parts.join('')
      } else {
        normalized = parts.join('.')
      }
    }
  }

  if (normalized === '' || normalized === '.') return { kind: 'invalid' }
  if (!/^\d*\.?\d*$/.test(normalized)) return { kind: 'invalid' }

  const value = Number(normalized)
  if (!Number.isFinite(value)) return { kind: 'invalid' }

  return { kind: 'value', value: sign * value, ambiguous }
}

/**
 * The value of a controlled numeric field, or `undefined` when it is empty or
 * not a number. For fields whose empty and invalid states both mean "no
 * value" (an optional interval, a cost); a field that must tell them apart
 * calls `parseDecimalInput` itself.
 */
export function parseOptionalDecimal(raw: string): number | undefined {
  const result = parseDecimalInput(raw, getActiveDecimalMark())
  return result.kind === 'value' ? result.value : undefined
}

/**
 * A controlled field's text as the number a form holds: blank is `undefined`,
 * and text that isn't a number is NaN, so the form's own check can say so
 * instead of the entry quietly going away.
 */
export function readTypedNumber(raw: string): number | undefined {
  return readTextWith(raw, getActiveDecimalMark())
}

/** `readTypedNumber` under a given mark, to compare what a text read before a switch with after. */
export function readTextWith(raw: string, mark: DecimalMark): number | undefined {
  const result = parseDecimalInput(raw, mark)
  if (result.kind === 'empty') return undefined
  return result.kind === 'value' ? result.value : Number.NaN
}

/**
 * A controlled box's text as a payload number, read in the user's language.
 * Blank is null, and so is text that isn't a number, so check `firstUnreadable`
 * before the save or that text quietly saves as blank.
 */
export function numberFromField(raw: string): number | null {
  const result = parseDecimalInput(raw, getActiveDecimalMark())
  return result.kind === 'value' ? result.value : null
}

/** A box to check before a save: its label, and its text or `false` when it isn't shown. */
export type LabelledNumberText = readonly [label: string, text: string | false]

/** The label of the first box holding text that isn't a number. Blank is fine. */
export function firstUnreadable(fields: readonly LabelledNumberText[]): string | undefined {
  return fields.find(
    ([, text]) => text !== false && parseDecimalInput(text, getActiveDecimalMark()).kind === 'invalid'
  )?.[0]
}

/** `n` at 15 significant digits, so a computed 57.99999999999999 is 58. */
function significant(n: number): number {
  return Number(n.toPrecision(15))
}

/**
 * A number as the reader would type it into a box: their decimal mark, no
 * grouping. Code writes boxes with this so a German edit form shows `1,779`
 * and reads it back as 1.779, not 1779.
 *
 * Without `digits` it rounds to 15 significant digits first, so a computed
 * seed shows `58` rather than `57.99999999999999`. Exponent forms (`1.5e-7`)
 * come back as `String(n)`: no box holds one and neither mark reads it back.
 *
 * @param n The number.
 * @param digits Fixed decimals, like `toFixed`.
 * @returns The box text.
 */
export function toInputText(n: number, digits?: number): string {
  const text = digits === undefined ? String(significant(n)) : n.toFixed(digits)
  if (/e/i.test(text)) return String(n)
  return getActiveDecimalMark() === ',' ? text.replace('.', ',') : text
}

/**
 * A number as the reader would type it, with at least `minDigits` decimals:
 * 11.6 at 2 is `11.60`, 1500 at 0 is `1500`. It only pads, so 1.005 at 2
 * stays `1.005`. The text reads back as the number toInputText shows after its
 * 15 significant digits, so 57.99999999999999 comes back as 58.
 */
export function toPaddedInputText(n: number, minDigits: number): string {
  const text = toInputText(n)
  if (!Number.isFinite(n) || /e/i.test(text)) return text
  const mark = getActiveDecimalMark()
  const [whole, fraction = ''] = text.split(mark)
  return fraction.length >= minDigits ? text : `${whole}${mark}${fraction.padEnd(minDigits, '0')}`
}

/**
 * The decimals to show `n` at beside a box padded to `minDigits`: its own after
 * the 15 significant digits (written out, so 1.5e-7 counts 8), or `minDigits`
 * if that's more. Formatted at this, the figure reads like the box and never
 * loses a place.
 */
export function paddedDigits(n: number, minDigits: number): number {
  const [, fraction = ''] = decimalText(significant(n)).split('.')
  return Math.max(minDigits, fraction.length)
}

/**
 * The same text with its first separator turned into the other mark: `1.779`
 * is `1,779`. Meant for the shape whose reading depends on the mark (one
 * separator, three digits after it), where it's the same number in the other notation.
 */
export function withOtherMark(text: string): string {
  return text.replace(/[.,]/, (separator) => (separator === '.' ? ',' : '.'))
}

/** A plain decimal written with `mark`, the way code writes a number into a box: `1.5`, `-12.50`. */
export function writtenWith(text: string, mark: DecimalMark): boolean {
  return text.includes(mark) && isPlainDecimal(mark === ',' ? withOtherMark(text) : text)
}

/**
 * Text a box held through a decimal mark switch, moved to the new mark, for
 * text that lives in a form's state where the box can be hidden. A plain
 * decimal written with the old mark (`1.779`, `10.25`) is rewritten with the
 * new one: the same number, and a digit typed later reads right. So is the one
 * shape whose reading depends on the mark (one separator, three digits after)
 * with symbols or spaces around it. That shape written with the new mark was
 * read as grouping by the old one and showed a "Read as" hint, so it stays and
 * reads the new way, like on screen. Anything else reads the same either way.
 *
 * @param text The held text.
 * @param mark The new decimal mark.
 * @param before The mark it replaced.
 * @returns The text to hold from now on.
 */
export function carryText(text: string, mark: DecimalMark, before: DecimalMark): string {
  if (mark === before) return text
  if (writtenWith(text, before)) return withOtherMark(text)
  const result = parseDecimalInput(text, before)
  if (result.kind !== 'value' || !result.ambiguous) return text
  // The ambiguous shape has exactly one separator, so whichever is in the text is it.
  const separator = text.includes(',') ? ',' : '.'
  return separator === before ? withOtherMark(text) : text
}

/** Plain decimal text, the way code writes a number: an optional minus, digits, at most one dot. */
const PLAIN_DECIMAL = /^-?\d+(\.\d+)?$/

/** Whether `text` is plain decimal notation (`45.500`, `-3`, `72420`): no grouping, no comma. */
export function isPlainDecimal(text: string): boolean {
  return PLAIN_DECIMAL.test(text)
}

/**
 * Plain decimal text written the reader's way, digits kept: a `45.500` example
 * reads `45,500` to someone who types a comma, since typing `45.500` would
 * give them 45500. Anything else (a dash, "e.g. 5") comes back as it is.
 */
export function toReadersNotation(text: string): string {
  return isPlainDecimal(text) && getActiveDecimalMark() === ',' ? text.replace('.', ',') : text
}

/**
 * A raw number shown as it is, digits untouched, with the reader's decimal
 * mark: `12.5` reads `12,5` under a comma. Whole numbers never get grouped, so
 * a year or an id comes out as typed, and `Infinity` or `1.5e-7` stay as
 * `String(n)`. For grouping or fixed decimals use `formatNumber` instead.
 *
 * @param n The number.
 * @returns `String(n)`, with the reader's mark if it has a decimal point.
 */
export function toDisplayText(n: number): string {
  return toReadersNotation(String(n))
}
