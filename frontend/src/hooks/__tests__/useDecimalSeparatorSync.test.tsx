/**
 * useDecimalSeparatorSync is the only thing between the saved decimal mark and
 * the formatters, so drop it and every number keeps the language's mark while
 * the control says otherwise.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'

const h = vi.hoisted(() => ({
  isAuthenticated: true,
  user: null as Record<string, string | null> | null,
  emit: vi.fn(),
  changeLanguage: vi.fn(),
}))

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ isAuthenticated: h.isAuthenticated, user: h.user }),
}))

vi.mock('react-i18next', () => {
  const i18n = { language: 'en', emit: h.emit, changeLanguage: h.changeLanguage }
  return { useTranslation: () => ({ t: (k: string) => k, i18n }) }
})

import {
  getActiveDecimalMark,
  onDecimalMarkChange,
  setActiveDecimalSeparator,
  setActiveLocale,
} from '@/constants/i18n'
import { useDecimalSeparatorSync } from '../useDecimalSeparatorSync'

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  h.isAuthenticated = true
  h.user = { decimal_separator: null }
  setActiveLocale('en')
  setActiveDecimalSeparator(null)
})

afterEach(() => {
  setActiveDecimalSeparator(null)
})

describe('useDecimalSeparatorSync', () => {
  it("publishes the account's comma and re-renders the page, language unchanged", () => {
    h.user = { decimal_separator: 'comma' }
    renderHook(() => useDecimalSeparatorSync())

    expect(getActiveDecimalMark()).toBe(',')
    expect(h.emit.mock.calls).toStrictEqual([['languageChanged', 'en']])
    expect(h.changeLanguage).not.toHaveBeenCalled()
  })

  it('stays quiet while the mark is unchanged, and announces a change', () => {
    const { rerender } = renderHook(() => useDecimalSeparatorSync())
    expect(h.emit).not.toHaveBeenCalled()

    // English already writes a period: nothing on screen moves.
    h.user = { decimal_separator: 'period' }
    rerender()
    expect(h.emit).not.toHaveBeenCalled()

    h.user = { decimal_separator: 'comma' }
    rerender()
    expect(getActiveDecimalMark()).toBe(',')
    expect(h.emit).toHaveBeenCalledTimes(1)

    rerender()
    expect(h.emit).toHaveBeenCalledTimes(1)

    h.user = { decimal_separator: null }
    rerender()
    expect(getActiveDecimalMark()).toBe('.')
    expect(h.emit).toHaveBeenCalledTimes(2)
  })

  it('once the account clears its comma, the mark follows a language switch again', () => {
    h.user = { decimal_separator: 'comma' }
    const { rerender } = renderHook(() => useDecimalSeparatorSync())
    expect(getActiveDecimalMark()).toBe(',')

    // What picking "Language" saves on the account.
    h.user = { decimal_separator: null }
    rerender()
    expect(getActiveDecimalMark()).toBe('.')
    act(() => {
      setActiveLocale('de')
    })
    expect(getActiveDecimalMark()).toBe(',')
  })

  it('lets number boxes re-read before the page re-renders', () => {
    const order: string[] = []
    const stop = onDecimalMarkChange(() => order.push('boxes'))
    h.emit.mockImplementation(() => order.push('render'))

    h.user = { decimal_separator: 'comma' }
    renderHook(() => useDecimalSeparatorSync())

    expect(order).toStrictEqual(['boxes', 'render'])
    stop()
  })

  it("follows this browser's copy when there is no account", () => {
    h.isAuthenticated = false
    h.user = null
    renderHook(() => useDecimalSeparatorSync())
    expect(getActiveDecimalMark()).toBe('.')

    act(() => {
      localStorage.setItem('decimal_separator', 'comma')
      window.dispatchEvent(
        new StorageEvent('storage', {
          key: 'decimal_separator',
          newValue: 'comma',
          storageArea: localStorage,
        })
      )
    })

    expect(getActiveDecimalMark()).toBe(',')
    expect(h.emit).toHaveBeenCalledTimes(1)
  })

  it("goes back to the language's own mark when this browser's copy is removed", () => {
    h.isAuthenticated = false
    h.user = null
    setActiveLocale('de')
    localStorage.setItem('decimal_separator', 'period')
    renderHook(() => useDecimalSeparatorSync())
    expect(getActiveDecimalMark()).toBe('.')

    // What picking "Language" sends with no account.
    act(() => {
      localStorage.removeItem('decimal_separator')
      window.dispatchEvent(
        new StorageEvent('storage', { key: 'decimal_separator', newValue: null, storageArea: localStorage })
      )
    })

    expect(getActiveDecimalMark()).toBe(',')
  })
})
