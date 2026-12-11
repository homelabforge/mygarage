/**
 * Plain numbers on screen: grouped, in the reader's language and decimal mark
 * (#332). A leaf on purpose, importing only the locale and the formatter cache,
 * so `units.ts` and `formatUtils.ts`, which sit below `unitFormat.ts` and can't
 * import it, write numbers the same way. `unitFormat.ts` re-exports both.
 */
import { getActiveLocale } from '@/constants/i18n'
import { cachedNumberFormat } from './numberFormatCache'

/**
 * Render a number at a fixed precision, grouped for the active locale.
 *
 * Exported because a value OUTSIDE the unit system still has to be rendered the
 * same way: LiveLink's RPM, voltage and percentage gauges carry a precision but
 * no adapter, and formatting them locally is how `telemetryUnits.ts` grew a
 * second implementation of this function.
 *
 * @param value The already-converted display value.
 * @param precision Decimal places.
 * @returns The grouped string, e.g. `'1,000'`.
 */
export function formatAtPrecision(value: number, precision: number): string {
  const locale = getActiveLocale()
  return cachedNumberFormat(`${locale}|${precision}`, locale, {
    minimumFractionDigits: precision,
    maximumFractionDigits: precision,
  }).format(value)
}

/**
 * A plain number the way Intl writes it by default: grouped, up to three
 * decimals, in the reader's language and decimal mark. For a fixed number of
 * decimals use `formatAtPrecision`.
 *
 * @param value The number.
 * @returns The grouped string, e.g. `'1,234.5'` or `'1.234,5'`.
 */
export function formatNumber(value: number): string {
  const locale = getActiveLocale()
  return cachedNumberFormat(`${locale}|default`, locale, {}).format(value)
}
