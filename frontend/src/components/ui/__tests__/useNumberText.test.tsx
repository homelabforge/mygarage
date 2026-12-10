/**
 * useNumberText: a controlled number box seeded by code shows the number the
 * reader's way and hands the seeded number back while nobody touches it (#332).
 */
import { describe, it, expect, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { setActiveDecimalSeparator, type DecimalSeparator } from '@/constants/i18n'
import { useNumberText } from '../useNumberText'

function switchTo(separator: DecimalSeparator | null): void {
  act(() => {
    setActiveDecimalSeparator(separator)
  })
}

afterEach(() => switchTo(null))

describe('useNumberText', () => {
  it('shows the seed the reader\'s way', () => {
    expect(renderHook(() => useNumberText(1.779)).result.current.text).toBe('1.779')
    switchTo('comma')
    expect(renderHook(() => useNumberText(1.779)).result.current.text).toBe('1,779')
  })

  it('an empty seed is an empty box', () => {
    expect(renderHook(() => useNumberText(null)).result.current.text).toBe('')
    expect(renderHook(() => useNumberText(undefined)).result.current.value()).toBeUndefined()
  })

  it('an untouched seed reads as the stored number under either mark', () => {
    const { result } = renderHook(() => useNumberText(1.779))
    expect(result.current.value()).toBe(1.779)
    switchTo('comma')
    expect(result.current.text).toBe('1,779')
    expect(result.current.value()).toBe(1.779)
  })

  it('shows a computed seed without float noise but keeps the exact number', () => {
    const seed = 57.99999999999999
    const { result } = renderHook(() => useNumberText(seed))
    expect(result.current.text).toBe('58')
    expect(result.current.value()).toBe(seed)
  })

  it('with digits, shows and keeps the rounded number', () => {
    switchTo('comma')
    const { result } = renderHook(() => useNumberText(12.345, 1))
    expect(result.current.text).toBe('12,3')
    expect(result.current.value()).toBe(12.3)
  })

  it('typed text reads with the live mark', () => {
    const { result } = renderHook(() => useNumberText(1.779))
    act(() => result.current.setText('1,5'))
    expect(result.current.value()).toBe(1.5)
    switchTo('comma')
    act(() => result.current.setText('1.779'))
    expect(result.current.value()).toBe(1779)
  })

  it('moves typed text to the new mark itself, so a box hidden through the switch keeps its number', () => {
    const { result } = renderHook(() => useNumberText(1.779))
    // Typed back to the seed's own characters: still the user's text.
    act(() => result.current.setText('1.7799'))
    act(() => result.current.setText('1.779'))
    switchTo('comma')
    expect(result.current.text).toBe('1,779')
    expect(result.current.value()).toBe(1.779)
    // Still typed, so a later change reads with the live mark.
    act(() => result.current.setText('1,78'))
    expect(result.current.value()).toBe(1.78)
  })

  it('leaves typed text the old mark read as grouping, so it reads the new way', () => {
    switchTo('comma')
    const { result } = renderHook(() => useNumberText(null))
    act(() => result.current.setText('1.779'))
    expect(result.current.value()).toBe(1779)
    switchTo('period')
    expect(result.current.text).toBe('1.779')
    expect(result.current.value()).toBe(1.779)
  })

  it('a change that leaves an untouched box showing its own number keeps the exact number', () => {
    // NumberInput hands an untouched box its text in the new notation on a mark switch.
    const seed = 0.1 + 1.679
    const { result } = renderHook(() => useNumberText(seed))
    expect(result.current.text).toBe('1.779')
    switchTo('comma')
    act(() => result.current.setText('1,779'))
    expect(result.current.value()).toBe(seed)
    act(() => result.current.setText('1,78'))
    expect(result.current.value()).toBe(1.78)
  })

  it('blank and unreadable text read as nothing', () => {
    const { result } = renderHook(() => useNumberText(4))
    act(() => result.current.setText(''))
    expect(result.current.value()).toBeUndefined()
    act(() => result.current.setText('abc'))
    expect(result.current.value()).toBeUndefined()
  })

  it('write puts a code number in the box the reader\'s way', () => {
    switchTo('comma')
    const { result } = renderHook(() => useNumberText(null))
    act(() => result.current.write(2.5))
    expect(result.current.text).toBe('2,5')
    expect(result.current.value()).toBe(2.5)
    act(() => result.current.write(null))
    expect(result.current.text).toBe('')
    expect(result.current.value()).toBeUndefined()
  })
})
