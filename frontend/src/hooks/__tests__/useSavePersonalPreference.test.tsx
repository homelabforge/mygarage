/**
 * The saving half of a personal preference. Signed in, a save that lands pings
 * the browser's other open tabs through localStorage, so they reload the
 * account too; the saving tab reloads itself. With no account the browser copy
 * is the preference, and its own key already reaches the other tabs.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'

const h = vi.hoisted(() => ({
  isAuthenticated: true,
  refreshUser: vi.fn(),
  applySaved: vi.fn(),
}))

vi.mock('@/services/api', () => ({ default: { put: vi.fn() } }))

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: h.isAuthenticated,
    refreshUser: h.refreshUser,
    applySaved: h.applySaved,
  }),
}))

import api from '@/services/api'
import { useSavePersonalPreference } from '../useSavePersonalPreference'

// The key the save writes and AuthContext listens for.
const PING = 'mygarage:personal-prefs-saved'
const NOW = 1_766_700_000_000
// The time and a random part, nothing about the account.
const PING_VALUE = new RegExp(`^${NOW}-[0-9a-z]+$`)

const mockedPut = vi.mocked(api.put)

const save = (): ReturnType<typeof useSavePersonalPreference> =>
  renderHook(() => useSavePersonalPreference()).result.current

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  h.isAuthenticated = true
  h.refreshUser = vi.fn().mockResolvedValue(undefined)
  h.applySaved = vi.fn()
  mockedPut.mockResolvedValue({ data: { id: 1, decimal_separator: 'comma' } })
  vi.spyOn(Date, 'now').mockReturnValue(NOW)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('useSavePersonalPreference', () => {
  it('a signed-in save pings the other tabs with the time, before its own reload settles, and even when that reload fails', async () => {
    let failReload: (error: Error) => void = () => {}
    h.refreshUser = vi.fn(
      () =>
        new Promise<void>((_resolve, reject) => {
          failReload = reject
        })
    )
    // Only the other tabs hear the ping. This one reloads itself, so it fires no event of its own.
    const heard: (string | null)[] = []
    const listen = (event: StorageEvent): void => {
      heard.push(event.key)
    }
    window.addEventListener('storage', listen)

    const saving = save()('decimal_separator', 'comma', 'decimal_separator')
    await waitFor(() => expect(h.refreshUser).toHaveBeenCalledTimes(1))

    const sent = localStorage.getItem(PING)
    expect(sent).toMatch(PING_VALUE)
    // The server holds the value already, so the other tabs still hear about it.
    failReload(new Error('reload down'))
    await expect(saving).rejects.toThrow('reload down')
    window.removeEventListener('storage', listen)
    expect(localStorage.getItem(PING)).toBe(sent)
    expect(heard).not.toContain(PING)
    expect(h.applySaved).toHaveBeenCalledTimes(1)
  })

  it('two saves in the same millisecond write two different pings, so the second one still fires', async () => {
    const pings: (string | null)[] = []

    await save()('decimal_separator', 'comma', 'decimal_separator')
    pings.push(localStorage.getItem(PING))
    await save()('decimal_separator', 'period', 'decimal_separator')
    pings.push(localStorage.getItem(PING))

    expect(pings[1]).not.toBe(pings[0])
    expect(pings[0]).toMatch(PING_VALUE)
    expect(pings[1]).toMatch(PING_VALUE)
  })

  it('two tabs that each make their first save in the same millisecond write different pings', async () => {
    const firstSaves: (string | null)[] = []
    for (let tab = 0; tab < 2; tab++) {
      // A fresh copy of the module stands in for another tab, with nothing
      // carried over from the first one.
      vi.resetModules()
      const { default: tabApi } = await import('@/services/api')
      vi.mocked(tabApi.put).mockResolvedValue({ data: { id: 1, decimal_separator: 'comma' } })
      const { useSavePersonalPreference: tabHook } = await import('../useSavePersonalPreference')
      localStorage.clear()
      await renderHook(() => tabHook()).result.current('decimal_separator', 'comma', 'decimal_separator')
      firstSaves.push(localStorage.getItem(PING))
    }

    expect(firstSaves[1]).not.toBe(firstSaves[0])
    expect(firstSaves[0]).toMatch(PING_VALUE)
    expect(firstSaves[1]).toMatch(PING_VALUE)
  })

  // Regression guard: true before the ping existed, false the day auth mode none pings too.
  it('with no account it writes its own key and no ping', async () => {
    h.isAuthenticated = false

    await save()('decimal_separator', 'comma', 'decimal_separator')

    expect(localStorage.getItem('decimal_separator')).toBe('comma')
    expect(localStorage.getItem(PING)).toBeNull()
    expect(mockedPut).not.toHaveBeenCalled()
  })

  // Regression guard: nothing was saved, so there's nothing to tell the other tabs.
  it('a PUT that fails writes no ping', async () => {
    mockedPut.mockRejectedValue(new Error('save down'))

    await expect(save()('decimal_separator', 'comma', 'decimal_separator')).rejects.toThrow('save down')

    expect(localStorage.getItem(PING)).toBeNull()
    expect(h.applySaved).not.toHaveBeenCalled()
    expect(h.refreshUser).not.toHaveBeenCalled()
  })

  // Regression guard: blocked storage only skips the ping, the save still lands and reloads.
  it('a browser that refuses storage still saves and reloads, just without the ping', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('The operation is insecure.', 'SecurityError')
    })

    await save()('decimal_separator', 'comma', 'decimal_separator')

    expect(h.applySaved).toHaveBeenCalledTimes(1)
    expect(h.refreshUser).toHaveBeenCalledTimes(1)
  })
})
