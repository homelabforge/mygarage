/**
 * Internationalization constants — frontend mirror of backend allowlists.
 * Adding a language/currency = update both this file and backend/app/constants/i18n.py.
 */

import { localeDecimalMark, setDecimalMarkOverride, type DecimalMark } from '@/utils/numberFormatCache'

export type { DecimalMark }

export interface SupportedLanguage {
  code: string
  name: string
  nativeName: string
}

export interface SupportedCurrency {
  code: string
  name: string
}

export const SUPPORTED_LANGUAGES: SupportedLanguage[] = [
  { code: 'en', name: 'English', nativeName: 'English' },
  { code: 'fr', name: 'French', nativeName: 'Français' },
  { code: 'pl', name: 'Polish', nativeName: 'Polski' },
  { code: 'uk', name: 'Ukrainian', nativeName: 'Українська' },
  { code: 'ru', name: 'Russian', nativeName: 'Русский' },
  { code: 'pt-BR', name: 'Brazilian Portuguese', nativeName: 'Português (Brasil)' },
  { code: 'de', name: 'German', nativeName: 'Deutsch' },
  { code: 'ms', name: 'Malay', nativeName: 'Bahasa Melayu' },
  { code: 'it', name: 'Italian', nativeName: 'Italiano' },
]

export const SUPPORTED_CURRENCIES: SupportedCurrency[] = [
  { code: 'USD', name: 'US Dollar' },
  { code: 'EUR', name: 'Euro' },
  { code: 'GBP', name: 'British Pound' },
  { code: 'PLN', name: 'Polish Zloty' },
  { code: 'UAH', name: 'Ukrainian Hryvnia' },
  { code: 'RUB', name: 'Russian Ruble' },
  { code: 'CAD', name: 'Canadian Dollar' },
  { code: 'AUD', name: 'Australian Dollar' },
  { code: 'JPY', name: 'Japanese Yen' },
  { code: 'CHF', name: 'Swiss Franc' },
  { code: 'SEK', name: 'Swedish Krona' },
  { code: 'NOK', name: 'Norwegian Krone' },
  { code: 'DKK', name: 'Danish Krone' },
  { code: 'CZK', name: 'Czech Koruna' },
  { code: 'HUF', name: 'Hungarian Forint' },
  { code: 'BRL', name: 'Brazilian Real' },
  { code: 'INR', name: 'Indian Rupee' },
  { code: 'MYR', name: 'Malaysian Ringgit' },
  { code: 'ZAR', name: 'South African Rand' },
]

const SUPPORTED_CURRENCY_CODES: ReadonlySet<string> = new Set(SUPPORTED_CURRENCIES.map((c) => c.code))

/**
 * The code when the backend would accept it, else null.
 *
 * Exact match, same as the backend's validator. Intl throws on a malformed
 * code and two of the cost formatters don't catch it.
 */
export function supportedCurrencyCode(code: string | null | undefined): string | null {
  return code != null && SUPPORTED_CURRENCY_CODES.has(code) ? code : null
}

/** Map language code to locale for Intl.NumberFormat / Intl.DateTimeFormat */
export function languageToLocale(lang: string): string {
  const map: Record<string, string> = {
    en: 'en-US',
    fr: 'fr-FR',
    pl: 'pl-PL',
    uk: 'uk-UA',
    ru: 'ru-RU',
    'pt-BR': 'pt-BR',
    de: 'de-DE',
    ms: 'ms-MY',
    it: 'it-IT',
  }
  return map[lang] ?? 'en-US'
}

/**
 * The active Intl locale, kept in sync with the i18n language by src/i18n.ts.
 *
 * Non-React code (UnitFormatter and friends) cannot call useDateLocale(), and a
 * bare `toLocaleString()` follows the BROWSER locale, not the language the user
 * picked in the app — so a German user could still get English separators.
 * Reading it from here keeps number formatting tied to the chosen language.
 */
let activeLocale = 'en-US'

export function setActiveLocale(lang: string): void {
  const before = getActiveDecimalMark()
  activeLocale = languageToLocale(lang)
  // With nothing stored the mark follows the language, so a switch can move it.
  announceMark(before)
}

export function getActiveLocale(): string {
  return activeLocale
}

/**
 * This person's decimal mark (`users.decimal_separator`, #332). Null means the
 * language's own: a period for English and Malay, a comma for the rest.
 */
export type DecimalSeparator = 'period' | 'comma'

const SEPARATOR_MARKS: Record<DecimalSeparator, DecimalMark> = { period: '.', comma: ',' }

/**
 * Narrow an unvalidated stored value. Anything else reads as "not chosen".
 *
 * @param value A stored or transmitted preference, possibly absent.
 * @returns The preference, or null.
 */
export function asDecimalSeparator(value: string | null | undefined): DecimalSeparator | null {
  return value === 'period' || value === 'comma' ? value : null
}

let activeDecimalSeparator: DecimalSeparator | null = null
const markListeners = new Set<(mark: DecimalMark, before: DecimalMark) => void>()

/** The decimal mark numbers are written and read with right now. */
export function getActiveDecimalMark(): DecimalMark {
  return activeDecimalSeparator === null
    ? localeDecimalMark(activeLocale)
    : SEPARATOR_MARKS[activeDecimalSeparator]
}

// Tell the listeners if the mark moved. They run after the new mark is in
// place, so a box re-reading its text sees the new one.
function announceMark(before: DecimalMark): boolean {
  const after = getActiveDecimalMark()
  if (after === before) return false
  for (const listener of [...markListeners]) listener(after, before)
  return true
}

/**
 * Publish this person's decimal mark to the formatters and the parser (set by
 * useDecimalSeparatorSync).
 *
 * @param separator The stored choice, or null for the language's own.
 * @returns Whether the mark changed, so the caller knows to re-render. Storing
 *   the mark the language already writes changes nothing on screen.
 */
export function setActiveDecimalSeparator(separator: DecimalSeparator | null): boolean {
  const before = getActiveDecimalMark()
  activeDecimalSeparator = separator
  setDecimalMarkOverride(separator === null ? null : SEPARATOR_MARKS[separator])
  return announceMark(before)
}

/**
 * Hear about every change of the mark, from the setting or from a language
 * switch. Number boxes use it to move what's in them to the new notation.
 *
 * @param listener Called with the new mark and the one it replaced.
 * @returns A function that stops listening.
 */
export function onDecimalMarkChange(listener: (mark: DecimalMark, before: DecimalMark) => void): () => void {
  markListeners.add(listener)
  return () => {
    markListeners.delete(listener)
  }
}

/**
 * The order of day and month in this person's dates (`users.date_format`):
 * 'mdy' is 10/24/2026, 'dmy' is 24/10/2026.
 */
export type DateFormat = 'mdy' | 'dmy'

/**
 * The locale for DATES. It differs from the number locale in one case: English
 * with day-first dates formats them as en-GB (24/10/2026, 24 Oct 2026). Numbers
 * and currency keep `languageToLocale`, so a US dollar amount still reads $5.00
 * rather than en-GB's US$5.00. Every other language is already day-first, so
 * the preference leaves it alone.
 */
export function languageToDateLocale(lang: string, dateFormat: DateFormat): string {
  return toDateLocale(languageToLocale(lang), dateFormat)
}

function toDateLocale(locale: string, dateFormat: DateFormat): string {
  return dateFormat === 'dmy' && locale === 'en-US' ? 'en-GB' : locale
}

let activeDateFormat: DateFormat = 'mdy'

/**
 * Publish this person's date format to non-React formatters (set by
 * useDateFormatSync).
 *
 * @returns Whether it changed, so the caller knows to re-render.
 */
export function setActiveDateFormat(dateFormat: DateFormat): boolean {
  const changed = dateFormat !== activeDateFormat
  activeDateFormat = dateFormat
  return changed
}

/** This person's date format, as useDateFormatSync last published it. */
export function getActiveDateFormat(): DateFormat {
  return activeDateFormat
}

/** The date locale for non-React formatters: the active language and date format. */
export function getActiveDateLocale(): string {
  return toDateLocale(activeLocale, activeDateFormat)
}

/**
 * The order a PDF should print dates in, sent as `date_format`. The PDFs are
 * English for everyone, so this is the order the page shows, not the setting:
 * every language but US English reads day-first.
 */
export function getActiveDateOrder(): DateFormat {
  return getActiveDateLocale() === 'en-US' ? 'mdy' : 'dmy'
}

/**
 * The household time zone, published by `/settings/public` as
 * `effective_timezone` and stored here (same module-level pattern as
 * `activeLocale`) so non-React code like `formatDateForInput` can read it.
 * Null until the payload arrives; the browser zone applies until then.
 */
let householdTimeZone: string | null = null

export function setHouseholdTimeZone(zone: string | null): void {
  householdTimeZone = zone && zone.trim() !== '' ? zone : null
}

export function getHouseholdTimeZone(): string | null {
  return householdTimeZone
}

/**
 * Today's calendar date (YYYY-MM-DD) in the household zone.
 *
 * A date the browser fills in or compares against is a second "today", so it
 * must agree with the server's. Falls back to the browser zone until the
 * store is set, or if the published zone name is one this browser rejects.
 */
export function todayInHousehold(): string {
  const build = (timeZone?: string): string => {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).formatToParts(new Date())
    const get = (type: string): string => parts.find((p) => p.type === type)?.value ?? ''
    return `${get('year')}-${get('month')}-${get('day')}`
  }
  if (householdTimeZone) {
    try {
      return build(householdTimeZone)
    } catch {
      // An invalid zone from the server must not break every form default.
    }
  }
  return build(undefined)
}
