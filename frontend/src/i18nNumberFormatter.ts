/**
 * How numbers come out of a translation string (#332). Registered on the app's
 * i18n instance with `alwaysFormat`, so it sees every `{{value}}`, not only the
 * ones that name a format.
 *
 * - `{{count, number}}` groups and writes the reader's marks (1.234,5).
 * - `{{value}}` with a number goes through `toDisplayText`: a decimal gets the
 *   reader's mark, a whole number stays exactly as it was (no grouping), so a
 *   year or an id passed straight into a string doesn't turn into 2.026.
 * - Anything that isn't a number comes back untouched, `undefined` included, so
 *   a missing variable still shows its `{{name}}` like it always did.
 *
 * `number` is the only format name translations may use (validate-translations
 * refuses the rest). Anything else gets its value back and one warning in dev.
 */
import type { FormatterModule } from 'i18next'
import { toDisplayText } from './utils/decimalInput'
import { formatNumber } from './utils/numberFormat'

const warned = new Set<string>()

/**
 * One interpolated value, the way it should read on screen.
 *
 * @param value Whatever was passed for the placeholder.
 * @param format The text after the comma in `{{name, format}}`, if any.
 * @returns The formatted text for a number, otherwise `value` itself.
 */
export function formatInterpolated(value: unknown, format: string | undefined): unknown {
  if (typeof value !== 'number') return value
  if (!format) return toDisplayText(value)
  if (format === 'number') return formatNumber(value)
  if (import.meta.env.DEV && !warned.has(format)) {
    warned.add(format)
    console.warn(`i18n: unknown format "${format}", only "number" is supported`)
  }
  return value
}

export const numberFormatter: FormatterModule = {
  type: 'formatter',
  init: () => {},
  // Typed as returning a string, but i18next's own formatter hands back
  // whatever it can't format, and the interpolator needs an undefined back to
  // see a missing variable. So the cast is the honest bit.
  format: (value, format) => formatInterpolated(value, format) as string,
  // Nothing registers custom formats; the one we support is built in above.
  add: () => {},
  addCached: () => {},
}
