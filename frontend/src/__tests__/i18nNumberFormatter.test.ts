/**
 * Numbers that go through a translation string (#332). The app's own i18n
 * instance is the one under test, so a formatter that exists but never got
 * wired in (no `.use()`, no `alwaysFormat`) fails here too.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { setActiveDecimalSeparator, setActiveLocale } from '../constants/i18n'

const sessions = (count?: number): string =>
  i18n.t('vehicles:livelink.sessions.sessionCount', count === undefined ? {} : { count })
const spent = (amount: unknown, count = 3): string =>
  i18n.t('common:addressBook.stationSpent', { amount, count })
const parked = (count: number): string => i18n.t('vehicles:livelink.sessions.stationaryHiddenDesc', { count })

beforeAll(async () => {
  await i18n.changeLanguage('en')
  setActiveLocale('en')
})

afterEach(() => {
  setActiveDecimalSeparator(null)
})

afterAll(() => {
  i18n.removeResourceBundle('en', 'test')
})

describe('{{count, number}}', () => {
  it('groups with the reader’s marks', () => {
    expect(sessions(1234)).toBe('1,234 sessions recorded')
    setActiveDecimalSeparator('comma')
    expect(sessions(1234)).toBe('1.234 sessions recorded')
  })

  it('writes a fraction with the reader’s mark', () => {
    expect(sessions(1234.5)).toBe('1,234.5 sessions recorded')
    setActiveDecimalSeparator('comma')
    expect(sessions(1234.5)).toBe('1.234,5 sessions recorded')
  })

  it('still picks the plural on the count', () => {
    setActiveDecimalSeparator('comma')
    expect(parked(1)).toContain(' 1 earlier session was ')
    expect(parked(1234)).toContain(' 1.234 earlier sessions were ')
  })

  it('leaves a missing count showing, as before', () => {
    expect(sessions()).toBe('{{count, number}} sessions recorded')
  })
})

describe('{{name}} with no format', () => {
  it('writes a decimal with the reader’s mark', () => {
    expect(spent(12.5)).toBe('Spent 12.5 over 3 fill-ups')
    setActiveDecimalSeparator('comma')
    expect(spent(12.5)).toBe('Spent 12,5 over 3 fill-ups')
  })

  it('never groups a whole number, so years and ids stay as they are', () => {
    setActiveDecimalSeparator('comma')
    expect(spent(2026)).toBe('Spent 2026 over 3 fill-ups')
    expect(spent(9007199254740991)).toBe('Spent 9007199254740991 over 3 fill-ups')
  })

  it('leaves forms that aren’t plain decimals as String(n)', () => {
    setActiveDecimalSeparator('comma')
    for (const n of [-0, Infinity, -Infinity, 1e21, 1.5e-7, Number.NaN]) {
      expect(spent(n)).toBe(`Spent ${String(n)} over 3 fill-ups`)
    }
  })

  it('passes text through untouched, even text that looks like a decimal', () => {
    setActiveDecimalSeparator('comma')
    expect(spent('€12.50')).toBe('Spent €12.50 over 3 fill-ups')
    expect(spent('12.5')).toBe('Spent 12.5 over 3 fill-ups')
  })

  it('leaves a missing value showing, as before', () => {
    expect(i18n.t('common:addressBook.stationSpent', { count: 3 })).toBe('Spent {{amount}} over 3 fill-ups')
  })

  it('still blanks a null value, as before', () => {
    expect(spent(null)).toBe('Spent  over 3 fill-ups')
  })
})

describe('a format name other than number', () => {
  it('hands the value back and warns once', () => {
    i18n.addResource('en', 'test', 'currency', '{{x, currency}}')
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    try {
      expect(i18n.t('test:currency', { x: 12.5 })).toBe('12.5')
      expect(i18n.t('test:currency', { x: 7 })).toBe('7')
      expect(warn.mock.calls.filter((call) => String(call[0]).includes('currency'))).toHaveLength(1)
    } finally {
      warn.mockRestore()
    }
  })
})

describe('the en test mock (i18nEn)', () => {
  it('formats numbers the same way as the app', async () => {
    const { enT } = await import('./i18nEn')
    const vehicles = enT('vehicles', { strict: true })
    const common = enT('common', { strict: true })
    setActiveDecimalSeparator('comma')
    for (const count of [1, 1234, 1234.5]) {
      expect(vehicles('livelink.sessions.sessionCount', { count })).toBe(sessions(count))
    }
    for (const amount of [12.5, 2026, '€12.50', 1.5e-7]) {
      expect(common('addressBook.stationSpent', { amount, count: 3 })).toBe(spent(amount))
    }
  })
})
