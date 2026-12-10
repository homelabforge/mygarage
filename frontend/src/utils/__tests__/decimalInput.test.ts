import { afterEach, describe, it, expect } from 'vitest'
import { carryText, isPlainDecimal, parseDecimalInput, toInputText, toReadersNotation } from '@/utils/decimalInput'
import { setActiveDecimalSeparator, type DecimalMark } from '@/constants/i18n'

// en wrote '.', pl/de/fr write ','; the parser only ever needed the mark.
const val = (raw: string, mark: DecimalMark = '.'): number | string => {
  const r = parseDecimalInput(raw, mark)
  return r.kind === 'value' ? r.value : r.kind
}
const amb = (raw: string, mark: DecimalMark = '.'): boolean => {
  const r = parseDecimalInput(raw, mark)
  return r.kind === 'value' && r.ambiguous
}

describe('parseDecimalInput', () => {
  it('treats a lone separator as the decimal point, either character', () => {
    expect(val('528,25')).toBe(528.25)
    expect(val('528.25')).toBe(528.25)
  })

  it('uses the LAST separator when both kinds appear', () => {
    expect(val('1.234,56')).toBe(1234.56)
    expect(val('1,234.56')).toBe(1234.56)
    expect(val('1,234,567.89')).toBe(1234567.89)
    expect(val('1.234.567,89')).toBe(1234567.89)
  })

  // [rev2] regression: these were silently accepted as numbers
  it('rejects mixed separators whose groups are not exactly three digits', () => {
    expect(val('12,34.56')).toBe('invalid')
    expect(val('1.23,45')).toBe('invalid')
    expect(val('1,2.3')).toBe('invalid')
    expect(val('12345,67.89')).toBe('invalid')
    expect(val('1,23,456.78')).toBe('invalid')
  })

  it('treats one repeated separator as thousands grouping', () => {
    expect(val('1,234,567')).toBe(1234567)
    expect(val('1.234.567')).toBe(1234567)
    expect(val('1,23,456')).toBe('invalid')
  })

  it('resolves the three-digit ambiguity by the decimal mark and FLAGS it', () => {
    expect(val('1,234', '.')).toBe(1234)
    expect(val('1,234', ',')).toBe(1.234)
    expect(val('12.345', ',')).toBe(12345)
    expect(val('1.234', '.')).toBe(1.234)
    expect(amb('1,234', '.')).toBe(true)
    expect(amb('12,345', ',')).toBe(true)
  })

  it('flags the ambiguous shape whichever reading the mark picked (#332)', () => {
    // Both readings were valid, so the hint and the box agree it was a choice.
    expect(parseDecimalInput('1,234', ',')).toStrictEqual({ kind: 'value', value: 1.234, ambiguous: true })
    expect(parseDecimalInput('1,234', '.')).toStrictEqual({ kind: 'value', value: 1234, ambiguous: true })
    expect(parseDecimalInput('1.234', ',')).toStrictEqual({ kind: 'value', value: 1234, ambiguous: true })
    expect(parseDecimalInput('1.779', ',')).toStrictEqual({ kind: 'value', value: 1779, ambiguous: true })
  })

  it('reads every unambiguous shape the same under either mark', () => {
    for (const raw of ['528,25', '528.25', '1.234,56', '1,234.56', '1,234,567', '1.234.567', '1,23', '12345,678', '.5', '1,']) {
      expect(val(raw, ',')).toBe(val(raw, '.'))
    }
  })

  it('is NOT ambiguous when only one reading is well formed', () => {
    expect(val('1,23')).toBe(1.23)
    expect(amb('1,23')).toBe(false)
    expect(val('1,2345')).toBe(1.2345)
    expect(amb('1,2345')).toBe(false)
    // first group too long to be a thousands group -> plain decimal
    expect(val('12345,678')).toBe(12345.678)
    expect(amb('12345,678')).toBe(false)
  })

  it('tolerates grouping whitespace, apostrophes, symbols and sign', () => {
    expect(val('1 234,56')).toBe(1234.56)
    expect(val("1'234.56")).toBe(1234.56)
    expect(val('$528.25')).toBe(528.25)
    expect(val('-528,25')).toBe(-528.25)
    expect(val('+528.25')).toBe(528.25)
  })

  it('accepts bare leading and trailing separators', () => {
    expect(val('.5')).toBe(0.5)
    expect(val('1.')).toBe(1)
    expect(val('1,')).toBe(1)
  })

  it('reports empty for blank input', () => {
    expect(val('')).toBe('empty')
    expect(val('   ')).toBe('empty')
  })

  it('reports invalid rather than coercing', () => {
    for (const bad of ['abc', '1,2,3', '1..2', '5-3', ',', '.', '-', '+', '..5', '1.2.3', '1.-2']) {
      expect(val(bad)).toBe('invalid')
    }
  })

  it('rejects scientific notation instead of mangling it', () => {
    // stripping the 'e' would silently turn 1e5 into 15
    expect(val('1e5')).toBe('invalid')
    expect(val('1E5')).toBe('invalid')
  })

  it('rejects non-ASCII digit systems rather than guessing', () => {
    expect(val('１２３')).toBe('invalid')
    expect(val('١٢٣')).toBe('invalid')
  })
})

describe('toInputText', () => {
  afterEach(() => setActiveDecimalSeparator(null))

  it('writes a number the way the reader types it, with no grouping', () => {
    expect(toInputText(1.779)).toBe('1.779')
    expect(toInputText(47318.5)).toBe('47318.5')
    setActiveDecimalSeparator('comma')
    expect(toInputText(1.779)).toBe('1,779')
    expect(toInputText(47318.5)).toBe('47318,5')
    expect(toInputText(-0.5)).toBe('-0,5')
    expect(toInputText(2026)).toBe('2026')
  })

  it('fixes the decimals when asked', () => {
    expect(toInputText(12.3, 2)).toBe('12.30')
    expect(toInputText(0.125, 1)).toBe(Number(0.125).toFixed(1))
    setActiveDecimalSeparator('comma')
    expect(toInputText(12.3, 2)).toBe('12,30')
    expect(toInputText(7, 0)).toBe('7')
  })

  it('drops the binary noise a computed seed carries', () => {
    expect(toInputText(0.58 * 100)).toBe('58')
    expect(toInputText(0.1 + 0.2)).toBe('0.3')
    setActiveDecimalSeparator('comma')
    expect(toInputText(0.1 + 0.2)).toBe('0,3')
  })

  it('leaves exponent forms alone, since neither mark reads them back', () => {
    setActiveDecimalSeparator('comma')
    expect(toInputText(1.5e-7)).toBe('1.5e-7')
    expect(toInputText(1e21)).toBe('1e+21')
  })

  it('reads back as the number it wrote, under either mark', () => {
    const values = [0, 1, -1, 0.5, 1.779, 47.318, 1234.5678, 0.001, 99999.999, -12.75, 0.1 + 0.2, 57.99999999999999]
    for (const separator of ['period', 'comma'] as const) {
      setActiveDecimalSeparator(separator)
      const mark: DecimalMark = separator === 'comma' ? ',' : '.'
      for (const n of values) {
        const back = parseDecimalInput(toInputText(n), mark)
        expect(back.kind === 'value' && back.value).toBe(Number(n.toPrecision(15)))
        for (const digits of [0, 1, 2, 3]) {
          const fixed = parseDecimalInput(toInputText(n, digits), mark)
          expect(fixed.kind === 'value' && fixed.value).toBe(Number(n.toFixed(digits)))
        }
      }
    }
  })
})

describe('isPlainDecimal', () => {
  it('is the text code writes for a number: digits, an optional minus, at most one dot', () => {
    for (const text of ['0', '72420', '45.500', '-3', '-0.125']) expect(isPlainDecimal(text)).toBe(true)
  })

  it('is not grouped text, a comma, a sign alone, or anything else', () => {
    for (const text of ['', '1,5', '1.234.5', '1 234', '.5', '5.', '+5', '-', '1e5', 'e.g. 1.5', '—']) {
      expect(isPlainDecimal(text)).toBe(false)
    }
  })
})

describe('toReadersNotation', () => {
  afterEach(() => setActiveDecimalSeparator(null))

  it('swaps the dot for a comma reader and keeps every digit', () => {
    setActiveDecimalSeparator('comma')
    expect(toReadersNotation('45.500')).toBe('45,500')
    expect(toReadersNotation('-0.125')).toBe('-0,125')
    expect(toReadersNotation('72420')).toBe('72420')
  })

  it('leaves text for a period reader as it is', () => {
    expect(toReadersNotation('45.500')).toBe('45.500')
  })

  it('leaves text that is not plain decimal alone, whatever the mark', () => {
    setActiveDecimalSeparator('comma')
    for (const text of ['e.g. 1.5', '1.234.567', '—', '']) expect(toReadersNotation(text)).toBe(text)
  })
})

describe('carryText', () => {
  it('moves the one shape whose reading depends on the mark to the new mark', () => {
    expect(carryText('1.250', ',', '.')).toBe('1,250')
    expect(carryText('1,250', '.', ',')).toBe('1.250')
    expect(carryText('-0.125', ',', '.')).toBe('-0,125')
  })

  it('keeps its number: the carried text reads under the new mark what it read under the old', () => {
    for (const [text, before, mark] of [
      ['1.250', '.', ','],
      ['1,250', ',', '.'],
      ['999.001', '.', ','],
    ] as const) {
      expect(val(carryText(text, mark, before), mark)).toBe(val(text, before))
    }
  })

  it('leaves text the old mark read as grouping: its hint was up, so it reads the new way, like on screen', () => {
    expect(carryText('1,250', ',', '.')).toBe('1,250')
    expect(carryText('1.250', '.', ',')).toBe('1.250')
  })

  it('moves a plain decimal written with the old mark to the new notation too, same number', () => {
    expect(carryText('1.25', ',', '.')).toBe('1,25')
    expect(carryText('-10.5', ',', '.')).toBe('-10,5')
    expect(carryText('0,5', '.', ',')).toBe('0.5')
    // So a digit typed later reads right: 10,255 is 10.255, where 10.255 would read 10255.
    expect(val(carryText('10.25', ',', '.') + '5', ',')).toBe(10.255)
  })

  it('leaves text already in the new notation, and anything that is not a plain decimal', () => {
    for (const text of ['12', '', 'abc', '1.234.567', '1,234.56', '1 234,5']) {
      expect(carryText(text, ',', '.')).toBe(text)
      expect(carryText(text, '.', ',')).toBe(text)
    }
    expect(carryText('1,25', ',', '.')).toBe('1,25')
    expect(carryText('1.25', '.', ',')).toBe('1.25')
  })

  it('changes nothing when the mark is the same', () => {
    expect(carryText('1.250', '.', '.')).toBe('1.250')
  })
})
