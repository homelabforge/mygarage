import { describe, it, expect, afterEach } from 'vitest'
import {
  SUPPORTED_LANGUAGES,
  getActiveDateLocale,
  getActiveDateOrder,
  getActiveLocale,
  languageToDateLocale,
  setActiveDateFormat,
  setActiveDecimalSeparator,
  setActiveLocale,
} from '@/constants/i18n'
import { formatAtPrecision, formatNumber, makeUnitFormat } from '@/utils/unitFormat'
import { presetUnitsFor } from '@/types/units'
import { formatDateForDisplay, getDateFnsLocale } from '@/utils/dateUtils'
import { formatDateTime } from '@/utils/parseAPITimestamp'

/**
 * Number formatting must follow the language the user picked in the app.
 *
 * A bare `toLocaleString()` follows the BROWSER locale instead, so a German
 * user could still get English separators (and an English user German ones)
 * depending on their browser rather than their setting. UnitFormatter is a
 * static class outside React and cannot call useDateLocale(), so it reads the
 * active locale that src/i18n.ts keeps in sync on languageChanged.
 */
describe('locale-aware number formatting', () => {
  afterEach(() => {
    setActiveDecimalSeparator(null)
    setActiveLocale('en')
  })

  it('maps a language to its Intl locale', () => {
    setActiveLocale('de')
    expect(getActiveLocale()).toBe('de-DE')
    setActiveLocale('pl')
    expect(getActiveLocale()).toBe('pl-PL')
  })

  it('falls back to en-US for an unknown language', () => {
    setActiveLocale('xx')
    expect(getActiveLocale()).toBe('en-US')
  })

  it('formats distance with the separators of the active language', () => {
    // Through the resolved `km` adapter: task 6 deleted the binary
    // `formatDistance`, and the grouping this case is about is the same
    // `Intl.NumberFormat(getActiveLocale())` either way.
    const km = makeUnitFormat(presetUnitsFor('metric', 'us')).distance
    setActiveLocale('en')
    const en = km.format(12345)
    setActiveLocale('de')
    const de = km.format(12345)

    // en-US groups with a comma, de-DE with a period — the point is that the
    // two differ, which is exactly what a bare toLocaleString() failed to do.
    expect(en).toBe('12,345 km')
    expect(de).toBe('12.345 km')
    expect(en).not.toBe(de)
  })

  it('keeps precisions and languages apart when formatters are reused', () => {
    // `formatAtPrecision` caches its `Intl.NumberFormat` instances, so both
    // halves of the cache key have to be asserted: drop the locale and the de
    // lines return English separators, drop the precision and the second line
    // of each pair returns the first line's decimals.
    setActiveLocale('en')
    expect(formatAtPrecision(1234.5, 0)).toBe('1,235')
    expect(formatAtPrecision(1234.5, 2)).toBe('1,234.50')

    setActiveLocale('de')
    expect(formatAtPrecision(1234.5, 0)).toBe('1.235')
    expect(formatAtPrecision(1234.5, 2)).toBe('1.234,50')
  })

  it('formats a plain number with the language and the reader’s mark', () => {
    setActiveLocale('en')
    expect(formatNumber(1234.5)).toBe('1,234.5')
    expect(formatNumber(1234.56789)).toBe('1,234.568')
    setActiveDecimalSeparator('comma')
    expect(formatNumber(1234.5)).toBe('1.234,5')
    setActiveDecimalSeparator(null)
    setActiveLocale('de')
    expect(formatNumber(1234.5)).toBe('1.234,5')
    setActiveDecimalSeparator('period')
    expect(formatNumber(1234.5)).toBe('1,234.5')
    setActiveDecimalSeparator(null)
  })

  it('formats mass with the separators of the active language', () => {
    // Was `UnitFormatter.formatWeight(1500, 'metric')`, a binary method that
    // plan 3b task 2 deleted because no production file called it. The
    // resolved-set formatter reads the same active locale, and the assertion
    // gets stronger on the way across: the original only claimed the two
    // strings differ, which a change of unit would also satisfy.
    const mass = makeUnitFormat(presetUnitsFor('metric', 'us')).mass
    setActiveLocale('en')
    const en = mass.format(1500)
    setActiveLocale('de')
    const de = mass.format(1500)

    expect(en).toBe('1,500.00 kg')
    expect(de).toBe('1.500,00 kg')
    expect(en).not.toBe(de)
  })

  it('formats dates in the active language by default', () => {
    // The default used to be a hardcoded 'en-US', and 26 of 34 call sites omit
    // the argument — so most dates in the UI ignored the chosen language.
    setActiveLocale('en')
    const en = formatDateForDisplay('2026-08-14')
    setActiveLocale('de')
    const de = formatDateForDisplay('2026-08-14')

    expect(en).toContain('Aug')
    expect(en).not.toBe(de)
  })

  it('still honours an explicitly passed locale', () => {
    setActiveLocale('de')
    expect(formatDateForDisplay('2026-08-14', undefined, 'en-US')).toContain('Aug')
  })

  it('maps the active language to a date-fns locale object', () => {
    // date-fns needs a locale OBJECT, not the Intl string, which is why
    // relative times ("3 months ago") stayed English everywhere.
    setActiveLocale('de')
    expect(getDateFnsLocale().code).toBe('de')
    setActiveLocale('en')
    expect(getDateFnsLocale().code).toBe('en-US')
  })

  it.each(SUPPORTED_LANGUAGES.map((l) => l.code))('has a date-fns locale for %s', (code) => {
    // French shipped without one and silently got English relative times.
    // Walking the real list means a new language can't skip this table.
    setActiveLocale(code)
    expect(getDateFnsLocale().code.split('-')[0]).toBe(code.split('-')[0])
  })
})

/**
 * The date format preference: English dates month-first (10/24/2026, the
 * default) or day-first (24/10/2026). Numbers keep the language's locale, and
 * languages that are day-first already are left alone.
 */
describe('date format preference', () => {
  afterEach(() => {
    setActiveDateFormat('mdy')
    setActiveLocale('en')
  })

  it('maps English to en-GB only when day-first is chosen', () => {
    expect(languageToDateLocale('en', 'mdy')).toBe('en-US')
    expect(languageToDateLocale('en', 'dmy')).toBe('en-GB')
    for (const { code } of SUPPORTED_LANGUAGES.filter((l) => l.code !== 'en')) {
      expect(languageToDateLocale(code, 'dmy')).toBe(languageToDateLocale(code, 'mdy'))
    }
  })

  it('reports whether the format changed', () => {
    expect(setActiveDateFormat('mdy')).toBe(false)
    expect(setActiveDateFormat('dmy')).toBe(true)
    expect(setActiveDateFormat('dmy')).toBe(false)
  })

  it('formats English dates day-first once chosen', () => {
    setActiveLocale('en')
    expect(formatDateForDisplay('2026-10-24')).toBe('Oct 24, 2026')

    setActiveDateFormat('dmy')
    expect(getActiveDateLocale()).toBe('en-GB')
    expect(formatDateForDisplay('2026-10-24')).toBe('24 Oct 2026')
    expect(formatDateTime('2026-10-24T12:00:00Z', '24h')).toMatch(/^24\/10\/2026/)
    expect(getDateFnsLocale().code).toBe('en-GB')
  })

  it('leaves numbers on the language locale', () => {
    setActiveLocale('en')
    setActiveDateFormat('dmy')
    expect(getActiveLocale()).toBe('en-US')
    expect(formatAtPrecision(1234.5, 2)).toBe('1,234.50')
  })

  it('tells the PDFs the order the page shows', () => {
    setActiveLocale('en')
    expect(getActiveDateOrder()).toBe('mdy')
    setActiveDateFormat('dmy')
    expect(getActiveDateOrder()).toBe('dmy')
    // The PDFs are English, and a German reader's dates are day-first.
    setActiveDateFormat('mdy')
    setActiveLocale('de')
    expect(getActiveDateOrder()).toBe('dmy')
  })

  it('leaves a day-first language alone', () => {
    setActiveLocale('de')
    setActiveDateFormat('dmy')
    expect(getActiveDateLocale()).toBe('de-DE')
  })
})
