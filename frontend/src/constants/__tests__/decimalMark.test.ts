/**
 * The reader's decimal mark (#332): the stored choice wins, otherwise the
 * language's own. Every formatter and the parser read it from here, so a wrong
 * answer here is a wrong number everywhere.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  asDecimalSeparator,
  getActiveDecimalMark,
  onDecimalMarkChange,
  setActiveDecimalSeparator,
  setActiveLocale,
} from '../i18n'
import { cachedNumberFormat } from '@/utils/numberFormatCache'

const plain = (): string => cachedNumberFormat('en-US|test-plain', 'en-US', {}).format(1234.5)

beforeEach(() => {
  setActiveLocale('en')
  setActiveDecimalSeparator(null)
})

afterEach(() => {
  setActiveLocale('en')
  setActiveDecimalSeparator(null)
})

describe('asDecimalSeparator', () => {
  it('keeps the two stored values and drops everything else', () => {
    expect(asDecimalSeparator('period')).toBe('period')
    expect(asDecimalSeparator('comma')).toBe('comma')
    for (const junk of [null, undefined, '', 'Comma', ',', '.', 'semicolon']) {
      expect(asDecimalSeparator(junk)).toBeNull()
    }
  })
})

describe('getActiveDecimalMark', () => {
  it('follows the language when nothing is stored', () => {
    expect(getActiveDecimalMark()).toBe('.')
    setActiveLocale('de')
    expect(getActiveDecimalMark()).toBe(',')
    setActiveLocale('ms')
    expect(getActiveDecimalMark()).toBe('.')
  })

  it('takes the stored choice over the language, both ways', () => {
    setActiveDecimalSeparator('comma')
    expect(getActiveDecimalMark()).toBe(',')
    setActiveLocale('fr')
    setActiveDecimalSeparator('period')
    expect(getActiveDecimalMark()).toBe('.')
  })
})

describe('setActiveDecimalSeparator', () => {
  it('drives every cached formatter', () => {
    expect(plain()).toBe('1,234.5')
    setActiveDecimalSeparator('comma')
    expect(plain()).toBe('1.234,5')
    setActiveDecimalSeparator(null)
    expect(plain()).toBe('1,234.5')
  })

  it('reports a change of the mark, not of the stored value', () => {
    // English already writes a period, so storing it changes nothing on screen.
    expect(setActiveDecimalSeparator('period')).toBe(false)
    expect(setActiveDecimalSeparator('comma')).toBe(true)
    expect(setActiveDecimalSeparator('comma')).toBe(false)
    expect(setActiveDecimalSeparator(null)).toBe(true)
  })
})

describe('onDecimalMarkChange', () => {
  it('hears each change of the mark once, with the new mark and the old one, and nothing else', () => {
    const heard = vi.fn()
    const stop = onDecimalMarkChange(heard)

    setActiveDecimalSeparator('period')
    expect(heard).not.toHaveBeenCalled()

    setActiveDecimalSeparator('comma')
    setActiveDecimalSeparator('comma')
    expect(heard.mock.calls).toStrictEqual([[',', '.']])

    stop()
    setActiveDecimalSeparator('period')
    expect(heard).toHaveBeenCalledTimes(1)
  })

  it('hears a language switch that moves the mark when nothing is stored', () => {
    const heard = vi.fn()
    const stop = onDecimalMarkChange(heard)

    setActiveLocale('de')
    setActiveLocale('pl')
    setActiveLocale('en')
    expect(heard.mock.calls).toStrictEqual([[',', '.'], ['.', ',']])

    // A stored choice holds the mark still across languages.
    setActiveDecimalSeparator('period')
    setActiveLocale('de')
    expect(heard).toHaveBeenCalledTimes(2)
    stop()
  })

  it('has the new mark in place when a listener runs', () => {
    let seen: string | null = null
    const stop = onDecimalMarkChange(() => {
      seen = `${getActiveDecimalMark()} ${plain()}`
    })
    setActiveDecimalSeparator('comma')
    expect(seen).toBe(', 1.234,5')
    stop()
  })
})
