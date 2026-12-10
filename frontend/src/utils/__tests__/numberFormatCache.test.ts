/**
 * The cached formatters follow the reader's decimal mark (#332). With no
 * override they must be byte-identical to Intl, or every user who never
 * touches the setting sees their numbers change.
 */
import { afterEach, describe, expect, it } from 'vitest'
import {
  cachedCurrencyFormat,
  cachedNumberFormat,
  CURRENCY_DIGITS,
  formatWithMark,
  localeDecimalMark,
  setDecimalMarkOverride,
} from '../numberFormatCache'

const LOCALES = ['en-US', 'de-DE', 'fr-FR', 'pl-PL'] as const

const OPTION_SETS: Array<[string, Intl.NumberFormatOptions]> = [
  ['plain', {}],
  ['fixed2', { minimumFractionDigits: 2, maximumFractionDigits: 2 }],
  ['usd', { style: 'currency', currency: 'USD' }],
  ['eur', { style: 'currency', currency: 'EUR' }],
  ['jpy', { style: 'currency', currency: 'JPY' }],
  ['nogroup', { useGrouping: false, maximumFractionDigits: 3 }],
  ['percent', { style: 'percent', maximumFractionDigits: 1 }],
]

const VALUES = [0, 1234.56, -1234.56, 1234567.891, 0.5, -0.004, 12]

afterEach(() => setDecimalMarkOverride(null))

describe('cachedNumberFormat with no override', () => {
  for (const locale of LOCALES) {
    for (const [name, options] of OPTION_SETS) {
      it(`matches Intl exactly for ${locale} ${name}`, () => {
        const ours = cachedNumberFormat(`test|${locale}|${name}`, locale, options)
        const intl = new Intl.NumberFormat(locale, options)
        for (const v of VALUES) {
          expect(ours.format(v)).toBe(intl.format(v))
          expect(ours.formatToParts(v)).toStrictEqual(intl.formatToParts(v))
        }
        expect(ours.resolvedOptions()).toStrictEqual(intl.resolvedOptions())
      })
    }
  }
})

describe('cachedNumberFormat with an override', () => {
  it('swaps both marks for en-US under a comma', () => {
    setDecimalMarkOverride(',')
    expect(cachedNumberFormat('t|en|plain', 'en-US', {}).format(1234.56)).toBe('1.234,56')
    const eur = cachedCurrencyFormat('en-US', 'EUR', 2).format(1234.56)
    const intl = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'EUR' }).format(
      1234.56
    )
    // Whatever en-US's layout is, with the two marks traded.
    expect(eur).toBe(intl.replace(/[.,]/g, (c) => (c === '.' ? ',' : '.')))
    expect(eur).toBe('€1.234,56')
  })

  it('swaps both marks for de-DE under a period', () => {
    setDecimalMarkOverride('.')
    expect(cachedNumberFormat('t|de|plain', 'de-DE', {}).format(1234.56)).toBe('1,234.56')
  })

  it("keeps fr-FR's narrow no-break space group under a period", () => {
    setDecimalMarkOverride('.')
    const out = cachedNumberFormat('t|fr|plain', 'fr-FR', {}).format(1234.56)
    expect(out).toBe('1 234.56')
  })

  it("is the identity when the override is the locale's own mark", () => {
    for (const [locale, mark] of [
      ['en-US', '.'],
      ['de-DE', ','],
      ['fr-FR', ','],
      ['pl-PL', ','],
    ] as const) {
      setDecimalMarkOverride(mark)
      for (const [name, options] of OPTION_SETS) {
        const ours = cachedNumberFormat(`t|id|${locale}|${name}`, locale, options)
        const intl = new Intl.NumberFormat(locale, options)
        for (const v of VALUES) expect(ours.format(v)).toBe(intl.format(v))
      }
    }
  })

  it('formatToParts agrees with format', () => {
    setDecimalMarkOverride(',')
    const f = cachedNumberFormat('t|en|parts', 'en-US', { minimumFractionDigits: 2 })
    for (const v of VALUES) {
      expect(
        f
          .formatToParts(v)
          .map((p) => p.value)
          .join('')
      ).toBe(f.format(v))
    }
  })

  it('reads the override at call time: one cached object, two answers', () => {
    const f = cachedNumberFormat('t|en|live', 'en-US', {})
    expect(f.format(1.5)).toBe('1.5')
    setDecimalMarkOverride(',')
    expect(cachedNumberFormat('t|en|live', 'en-US', {})).toBe(f)
    expect(f.format(1.5)).toBe('1,5')
  })

  it('leaves a currency symbol alone', () => {
    setDecimalMarkOverride('.')
    const parts = cachedCurrencyFormat('de-DE', 'EUR', CURRENCY_DIGITS).formatToParts(5)
    expect(parts.find((p) => p.type === 'currency')?.value).toBe('€')
  })
})

describe('localeDecimalMark', () => {
  it("reads each locale's own mark", () => {
    expect(localeDecimalMark('en-US')).toBe('.')
    expect(localeDecimalMark('ms-MY')).toBe('.')
    for (const l of ['de-DE', 'fr-FR', 'pl-PL', 'ru-RU', 'uk-UA', 'pt-BR', 'it-IT']) {
      expect(localeDecimalMark(l)).toBe(',')
    }
  })
})

describe('formatWithMark', () => {
  it('uses the mark it is given, whatever the override says', () => {
    setDecimalMarkOverride('.')
    expect(formatWithMark(1234.56, 'en-US', {}, ',')).toBe('1.234,56')
    expect(formatWithMark(1234.56, 'en-US', {}, '.')).toBe('1,234.56')
    expect(formatWithMark(1234.56, 'fr-FR', {}, '.')).toBe('1 234.56')
  })
})
