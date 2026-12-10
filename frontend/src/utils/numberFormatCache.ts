/**
 * One cache of `Intl.NumberFormat` instances, shared by every module that
 * formats a number.
 *
 * Constructing a formatter resolves the locale's number data and is the
 * expensive half of formatting; calling `.format` on it is the cheap half. The
 * formatting entry points here run once per rendered quantity, so before this
 * existed a vehicle list or a pack preview built and discarded a formatter per
 * number on screen.
 *
 * ★ IT IMPORTS NOTHING, AND THAT IS THE POINT. This started as a private helper
 * inside `unitFormat.ts`, which cannot be shared: `unitFormat` imports
 * `unitAdapters`, which imports `units`, so `units.ts` reaching back for it
 * would close a cycle. A leaf module with no imports can be depended on by all
 * of them.
 *
 * ★ THE KEY MUST NAME EVERYTHING THE OUTPUT DEPENDS ON, and the locale is the
 * one that is easy to forget. `getActiveLocale()` changes when the reader picks
 * a language, so a key without it would answer the first language's formatter
 * forever and separators would silently stop following the setting.
 * `localeFormatting.test.ts` is the guard for that.
 *
 * The reader's decimal mark (#332) is NOT in the key, on purpose: the base
 * formatter doesn't depend on it. The wrapper reads the override every time it
 * formats, so one cached object answers both marks.
 *
 * ★ THIS IS THE ONLY MODULE THAT BUILDS AN `Intl.NumberFormat`. Everything else
 * goes through `cachedNumberFormat`, which hands back a wrapper that writes the
 * reader's decimal mark, so no formatter can forget the setting. ESLint holds
 * the line (`no-restricted-properties` in eslint.config.js).
 *
 * Callers pass the key rather than having it derived from the options, so no
 * serialization runs on the hot path. Write the key on the line above the
 * options it stands for, so the two cannot drift apart unseen, and never key on
 * something the options do not use or two callers will fight over one entry.
 *
 * ★ WHEN THE RESULT IS SMALL, CACHE THE RESULT INSTEAD. `localeDecimalMark`
 * below reads one character out of a formatter, so it keeps the character and
 * drops the formatter. `currency.getCurrencySymbol` also caches its symbol
 * string, but it reads it from `cachedCurrencyFormat`'s own-digits formatter,
 * the one `formatCurrency` already keeps, so that costs nothing extra.
 */

/** The two decimal marks a reader can pick. */
export type DecimalMark = '.' | ','

/**
 * What the app formats numbers with. Only the parts that ever change are
 * listed, so a caller can't reach for a method that skips the mark.
 */
export interface NumberFormatter {
  format(value: number): string
  formatToParts(value: number): Intl.NumberFormatPart[]
  resolvedOptions(): Intl.ResolvedNumberFormatOptions
}

let markOverride: DecimalMark | null = null

/**
 * Set the decimal mark every formatter writes, or null for each locale's own.
 * Called by `setActiveDecimalSeparator` in constants/i18n.ts.
 *
 * @param mark The reader's mark, or null to leave Intl's alone.
 */
export function setDecimalMarkOverride(mark: DecimalMark | null): void {
  markOverride = mark
}

/**
 * Write `mark` as the decimal point. A `.` or `,` group becomes the other one,
 * so 1,234.56 turns into 1.234,56 and never 1,234,56. Any other group (fr's
 * narrow no-break space, de-CH's apostrophe) stays. When `mark` is already the
 * locale's own, nothing changes.
 */
function withMark(parts: Intl.NumberFormatPart[], mark: DecimalMark): Intl.NumberFormatPart[] {
  const group = mark === ',' ? '.' : ','
  return parts.map((part) => {
    if (part.type === 'decimal') return { ...part, value: mark }
    if (part.type === 'group' && (part.value === '.' || part.value === ',')) {
      return { ...part, value: group }
    }
    return part
  })
}

function joinParts(parts: Intl.NumberFormatPart[]): string {
  return parts.map((part) => part.value).join('')
}

function wrap(base: Intl.NumberFormat): NumberFormatter {
  return {
    format: (value) =>
      markOverride === null ? base.format(value) : joinParts(withMark(base.formatToParts(value), markOverride)),
    formatToParts: (value) =>
      markOverride === null ? base.formatToParts(value) : withMark(base.formatToParts(value), markOverride),
    resolvedOptions: () => base.resolvedOptions(),
  }
}

const formatters = new Map<string, NumberFormatter>()

/**
 * The formatter for `key`, built at most once, writing the reader's mark.
 *
 * @param key Everything the formatter's output depends on, locale included
 *   (the decimal mark excepted, see above).
 * @param locale The locale to format in.
 * @param options The Intl options. Anything Intl throws (an invalid currency
 *   code) propagates and nothing is cached, so a caller guarding it with
 *   try/catch keeps its fallback.
 * @returns The cached or newly built formatter.
 */
export function cachedNumberFormat(
  key: string,
  locale: string,
  options: Intl.NumberFormatOptions
): NumberFormatter {
  let formatter = formatters.get(key)
  if (formatter === undefined) {
    // Bounded by the languages, precisions and currencies actually in use (a
    // handful of each), so there is nothing to evict.
    formatter = wrap(new Intl.NumberFormat(locale, options))
    formatters.set(key, formatter)
  }
  return formatter
}

const ownMarks = new Map<string, DecimalMark>()

/**
 * The decimal mark a locale writes by itself: `.` for en and ms, `,` for the
 * other seven languages. Cached per locale, since the parser asks on every
 * keystroke.
 *
 * @param locale The locale.
 * @returns Its own decimal mark.
 */
export function localeDecimalMark(locale: string): DecimalMark {
  const cached = ownMarks.get(locale)
  if (cached !== undefined) return cached
  const decimal = new Intl.NumberFormat(locale).formatToParts(1.1).find((p) => p.type === 'decimal')
  const mark: DecimalMark = decimal?.value === ',' ? ',' : '.'
  ownMarks.set(locale, mark)
  return mark
}

const labelFormatters = new Map<string, Intl.NumberFormat>()

/**
 * Format with a mark of the caller's choosing, whatever the reader picked. The
 * Number format control uses it to show what each choice looks like.
 *
 * @param value The number.
 * @param locale The locale to format in.
 * @param options The Intl options.
 * @param mark The decimal mark to write.
 * @returns The formatted number.
 */
export function formatWithMark(
  value: number,
  locale: string,
  options: Intl.NumberFormatOptions,
  mark: DecimalMark
): string {
  // Off the hot path (a few labels), so the key can afford to serialize.
  const key = `${locale}|${JSON.stringify(options)}`
  let base = labelFormatters.get(key)
  if (base === undefined) {
    base = new Intl.NumberFormat(locale, options)
    labelFormatters.set(key, base)
  }
  return joinParts(withMark(base.formatToParts(value), mark))
}

/**
 * Ask for the currency's own fraction digits (yen 0, dollars 2) instead of a
 * fixed count. Plain amounts use it; rates keep asking for explicit digits.
 */
export const CURRENCY_DIGITS = 'currency'

/**
 * A currency formatter at a fixed number of decimals, or at the currency's own.
 *
 * ★ IT EXISTS SO THE KEY CANNOT DISAGREE WITH THE OPTIONS. Three call sites want
 * this exact shape, and each spelled its own key beside its own option block.
 * Two of them landed on `locale|cost|currency` while reading their precision
 * from two SEPARATE constants that happen to both be 2 today: the day either
 * moved, one module would silently serve the other's decimals, and which one
 * depends on the order they first ran. Building the key from the same arguments
 * that build the options makes that unrepresentable.
 *
 * @param locale The reader's locale.
 * @param currencyCode ISO code. An invalid one throws from `Intl`, uncached, so
 *   a caller that catches keeps its fallback.
 * @param digits Both the minimum and maximum fraction digits, or
 *   `CURRENCY_DIGITS` to let Intl use the currency's default.
 * @returns The cached or newly built formatter.
 */
export function cachedCurrencyFormat(
  locale: string,
  currencyCode: string,
  digits: number | typeof CURRENCY_DIGITS
): NumberFormatter {
  return cachedNumberFormat(`${locale}|currency|${currencyCode}|${digits}`, locale, {
    style: 'currency',
    currency: currencyCode,
    // Leaving both out is how Intl picks the currency's own digits.
    ...(digits === CURRENCY_DIGITS
      ? {}
      : { minimumFractionDigits: digits, maximumFractionDigits: digits }),
  })
}
