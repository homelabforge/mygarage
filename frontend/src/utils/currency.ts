/**
 * Currency symbol resolution helpers.
 *
 * Pure utilities — no React. Use `useCurrencySymbol()` from hooks/ for the
 * React-facing API that pulls from useCurrencyPreference().
 */

import { CURRENCY_DIGITS, cachedCurrencyFormat } from './numberFormatCache'

const symbolCache = new Map<string, string>()
const GENERIC_CURRENCY_SIGN = '¤' // ¤ — Intl emits this for XXX and weak codes.

/**
 * Return the display symbol for a currency code under a locale.
 *
 * Handles three Intl.NumberFormat failure modes:
 *   - Hard-invalid code (e.g. "BADX") throws RangeError → fall back to the code.
 *   - ISO "no currency" code (e.g. "XXX") silently returns `¤` → fall back to the code.
 *   - Unknown-but-well-formed code → Intl returns the code itself, which is fine.
 */
export function getCurrencySymbol(currencyCode: string, locale: string = 'en-US'): string {
  const key = `${locale}|${currencyCode}`
  const cached = symbolCache.get(key)
  if (cached) return cached

  try {
    // Same formatter formatCurrency uses, so this builds nothing extra.
    const part = cachedCurrencyFormat(locale, currencyCode, CURRENCY_DIGITS)
      .formatToParts(0)
      .find((p) => p.type === 'currency')
    const raw = part?.value ?? currencyCode
    const symbol = raw === GENERIC_CURRENCY_SIGN ? currencyCode : raw
    symbolCache.set(key, symbol)
    return symbol
  } catch {
    symbolCache.set(key, currencyCode)
    return currencyCode
  }
}

const digitsCache = new Map<string, number>()

/** Intl's own digits for the currency, or 2 when Intl won't build it, as formatCurrency falls back. */
function readCurrencyDigits(currencyCode: string, locale: string): number {
  try {
    return cachedCurrencyFormat(locale, currencyCode, CURRENCY_DIGITS).resolvedOptions().maximumFractionDigits ?? 2
  } catch {
    return 2
  }
}

/**
 * The fraction digits a currency is written with: 2 for dollars, 0 for yen.
 * Read off the formatter formatCurrency uses, so a box and a formatted amount
 * agree. A code Intl doesn't know gets 2, as formatCurrency's fallback does.
 */
export function currencyFractionDigits(currencyCode: string, locale: string = 'en-US'): number {
  const key = `${locale}|${currencyCode}`
  const cached = digitsCache.get(key)
  if (cached !== undefined) return cached
  const digits = readCurrencyDigits(currencyCode, locale)
  digitsCache.set(key, digits)
  return digits
}
