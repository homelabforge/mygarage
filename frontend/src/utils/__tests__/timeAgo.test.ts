import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { setActiveLocale } from '@/constants/i18n'
import { timeAgo } from '@/utils/dateUtils'

const NOW = new Date('2026-12-29T12:00:00Z')

describe('timeAgo', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW)
  })

  afterEach(() => {
    vi.useRealTimers()
    setActiveLocale('en')
  })

  it('says how long ago, with the suffix, from a Date or epoch ms', () => {
    setActiveLocale('en')
    const fiveMinutesAgo = NOW.getTime() - 5 * 60_000

    expect(timeAgo(new Date(fiveMinutesAgo))).toBe('5 minutes ago')
    expect(timeAgo(fiveMinutesAgo)).toBe('5 minutes ago')
  })

  it('speaks the selected language, not the browser one', () => {
    setActiveLocale('de')

    expect(timeAgo(NOW.getTime() - 5 * 60_000)).toBe('vor 5 Minuten')
  })
})
