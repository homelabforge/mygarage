/**
 * Numbers on screen follow the reader's decimal mark (#332). Each of these
 * helpers used to format with `toFixed`, `toLocaleString` or a formatter of its
 * own, so a comma reader saw 47.32 L next to boxes that wanted 47,32.
 */
import type { TFunction } from 'i18next'
import { afterEach, describe, expect, it } from 'vitest'
import { makeUnitSet } from '@/__tests__/factories'
import { formatMm } from '@/components/brakes/useBrakeText'
import { chartNumberTick } from '@/components/charts/chartTheme'
import { setActiveDecimalSeparator, setActiveLocale } from '@/constants/i18n'
import { attachmentSize } from '../attachmentFile'
import { toDisplayText } from '../decimalInput'
import { formatCurrency } from '../formatUtils'
import { formatHours } from '../hoursFormat'
import { formatSupplyAmount } from '../supplyUnits'
import { UnitFormatter } from '../units'

const METRIC = makeUnitSet()
const UK = makeUnitSet({ volume: 'gal_uk', secondary_gallon: 'uk' })
// Hands back the size it was given, so the number is all that's compared.
const sizeOnly = ((_key: string, options?: { size?: unknown }) => String(options?.size)) as unknown as TFunction

afterEach(() => {
  setActiveDecimalSeparator(null)
  setActiveLocale('en')
})

describe('toDisplayText', () => {
  it('swaps the mark in a decimal and nothing else', () => {
    expect(toDisplayText(12.5)).toBe('12.5')
    setActiveDecimalSeparator('comma')
    expect(toDisplayText(12.5)).toBe('12,5')
    expect(toDisplayText(-0.25)).toBe('-0,25')
    expect(toDisplayText(2026)).toBe('2026')
    expect(toDisplayText(1.5e-7)).toBe('1.5e-7')
    expect(toDisplayText(Infinity)).toBe('Infinity')
  })
})

describe('chartNumberTick', () => {
  it('writes a tick the reader’s way and leaves whole numbers alone', () => {
    expect(chartNumberTick(0.5)).toBe('0.5')
    setActiveDecimalSeparator('comma')
    expect(chartNumberTick(0.5)).toBe('0,5')
    expect(chartNumberTick(1000)).toBe('1000')
    expect(chartNumberTick('Shell')).toBe('Shell')
  })
})

describe('helpers that used toFixed or their own formatter', () => {
  it('formats volumes with the reader’s mark', () => {
    setActiveDecimalSeparator('comma')
    expect(UnitFormatter.formatVolume(47.317625, METRIC, true)).toBe('47,32 L (12,50 gal)')
    expect(UnitFormatter.formatVolume(47.317625, UK, true)).toBe('10,41 gal (UK) (47,32 L)')
    expect(UnitFormatter.formatVolumeShort(47.3, METRIC)).toBe('47,3 L')
  })

  it('formats hours and brake millimetres with the reader’s mark', () => {
    setActiveDecimalSeparator('comma')
    expect(formatHours(1234.5)).toBe('1.234,5 hr')
    expect(formatMm(3.25)).toBe('3,25 mm')
  })

  it('formats an attachment size with the reader’s mark', () => {
    setActiveDecimalSeparator('comma')
    expect(attachmentSize(1536, sizeOnly)).toBe('1,5')
    expect(attachmentSize(5 * 1024 * 1024 + 512 * 1024, sizeOnly)).toBe('5,5')
  })

  it('formats a supply amount with the reader’s mark, in the locale passed', () => {
    setActiveDecimalSeparator('comma')
    expect(formatSupplyAmount(4.5, 'L', 'en-US')).toBe('4,50')
    setActiveDecimalSeparator('period')
    expect(formatSupplyAmount(4.5, 'L', 'de-DE')).toBe('4.50')
  })

  it('writes an unknown currency’s fallback with the reader’s mark', () => {
    setActiveDecimalSeparator('comma')
    expect(formatCurrency(1170.5, { currencyCode: 'BADX', fractionDigits: 3 })).toBe('BADX 1.170,500')
  })
})
