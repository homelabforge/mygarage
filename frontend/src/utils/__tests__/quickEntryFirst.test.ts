/**
 * With sign-in off there's no account to hold "Quick Entry first", so each
 * browser keeps its own, off until someone turns it on.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  deviceQuickEntryFirst,
  quickEntryRedirectKey,
  rememberDeviceQuickEntryFirst,
} from '../quickEntryFirst'

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('the device setting', () => {
  it('is off until turned on', () => {
    expect(deviceQuickEntryFirst()).toBe(false)
  })

  it('reads back what was saved', () => {
    expect(rememberDeviceQuickEntryFirst(true)).toBe(true)
    expect(deviceQuickEntryFirst()).toBe(true)

    expect(rememberDeviceQuickEntryFirst(false)).toBe(true)
    expect(deviceQuickEntryFirst()).toBe(false)
  })

  it('reads as off when storage is blocked', () => {
    localStorage.setItem('mygarage:quick-entry-first', '1')
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    expect(deviceQuickEntryFirst()).toBe(false)
  })

  it('says so when it could not be saved', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    expect(rememberDeviceQuickEntryFirst(true)).toBe(false)
  })
})

describe('the once-a-session flag', () => {
  it("is the account's when someone is signed in", () => {
    expect(quickEntryRedirectKey(42)).toBe('qe_redirected:42')
  })

  it("is this browser's with sign-in off", () => {
    expect(quickEntryRedirectKey(null)).toBe('qe_redirected:device')
    expect(quickEntryRedirectKey(undefined)).toBe('qe_redirected:device')
  })
})
