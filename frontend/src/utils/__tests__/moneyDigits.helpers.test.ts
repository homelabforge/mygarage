/**
 * Money box decimals: the pad-only box text and the places it writes, a
 * currency's own digits, and the places a price box pads a code-written price to.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { SUPPORTED_CURRENCIES, setActiveDecimalSeparator } from '@/constants/i18n'
import { paddedDigits, toPaddedInputText } from '@/utils/decimalInput'
import { currencyFractionDigits } from '@/utils/currency'
import { priceBoxDigits } from '@/utils/decimalSafe'

afterEach(() => {
  setActiveDecimalSeparator(null)
})

describe('toPaddedInputText', () => {
  // It only pads. 1.005 keeps its third place and 1500.5 its half; 57.99999999999999 reads back as the 58 toInputText makes of it.
  it.each([
    [11.6, 2, '11.60'],
    [14, 2, '14.00'],
    [0, 2, '0.00'],
    [-3, 2, '-3.00'],
    [1500, 0, '1500'],
    [1500.5, 0, '1500.5'],
    [1.005, 2, '1.005'],
    [3.1, 3, '3.100'],
    [57.99999999999999, 2, '58.00'],
    [Number.NaN, 2, 'NaN'],
    [Infinity, 2, 'Infinity'],
    [1.5e-7, 2, '1.5e-7'],
  ])('%s at %s is %s', (n, digits, text) => {
    expect(toPaddedInputText(n, digits)).toBe(text)
  })

  it('under a comma mark, 11.6 at 2 is 11,60', () => {
    setActiveDecimalSeparator('comma')
    expect(toPaddedInputText(11.6, 2)).toBe('11,60')
  })
})

describe('paddedDigits', () => {
  // A number's own places after the 15 significant digits, written out, and never fewer than asked.
  it.each([
    [1.7, 3, 3],
    [1.4398, 3, 4],
    [170, 1, 1],
    [1500.5, 0, 1],
    [57.99999999999999, 2, 2],
    [1.5e-7, 2, 8],
  ])('%s at %s is %s', (n, minDigits, digits) => {
    expect(paddedDigits(n, minDigits)).toBe(digits)
  })
})

describe('currencyFractionDigits', () => {
  // Built from the list, so a currency added later gets checked too.
  it('every supported currency under en-US: 0 for JPY, what Intl says for HUF, 2 for the rest', () => {
    // ICU data decides HUF's digits, not ISO 4217's 2, so the want is whatever this runtime's Intl says.
    const huf = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'HUF' }).resolvedOptions().maximumFractionDigits
    const digits = Object.fromEntries(SUPPORTED_CURRENCIES.map(({ code }) => [code, currencyFractionDigits(code, 'en-US')]))
    const want = Object.fromEntries(SUPPORTED_CURRENCIES.map(({ code }) => [code, code === 'JPY' ? 0 : code === 'HUF' ? huf : 2]))
    expect(digits).toEqual(want)
  })

  it("a code Intl won't build gets 2, as formatCurrency falls back", () => {
    expect(currencyFractionDigits('NOPE', 'en-US')).toBe(2)
  })
})

describe('priceBoxDigits', () => {
  // A per-unit price gets one place past the currency, at most 3. Per tank is a plain amount.
  it.each([
    ['per volume, 2 is 3', 'per_volume', 2, 3],
    ['per weight, 2 is 3', 'per_weight', 2, 3],
    ['per kWh, 2 is 3', 'per_kwh', 2, 3],
    ['no basis, 2 is 3', null, 2, 3],
    ['per volume, 0 (yen) is 1', 'per_volume', 0, 1],
    ['per volume, 3 (a 3-place currency) is 3', 'per_volume', 3, 3],
    ['per tank, 2 is 2', 'per_tank', 2, 2],
    ['per tank, 0 is 0', 'per_tank', 0, 0],
  ] as const)('%s', (_name, basis, currencyDigits, want) => {
    expect(priceBoxDigits(basis, currencyDigits)).toBe(want)
  })
})
