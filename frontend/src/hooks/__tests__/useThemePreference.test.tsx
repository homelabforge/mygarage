import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'

const h = vi.hoisted(() => ({
  setTheme: vi.fn(),
  applySaved: vi.fn(),
  put: vi.fn(),
  state: { theme: 'dark' as 'dark' | 'light' | 'system', authed: true, authMode: 'local' as string, owner: '1' as string | null },
}))

vi.mock('../../contexts/ThemeContext', () => ({
  useTheme: () => ({ preference: h.state.theme, setTheme: h.setTheme }),
}))
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: h.state.authed,
    authMode: h.state.authMode,
    applySaved: h.applySaved,
    currentOwner: () => h.state.owner,
  }),
}))
vi.mock('../../services/api', () => ({ default: { put: h.put } }))

import { useThemePreference } from '../useThemePreference'

// The key a landed save writes and AuthContext in the other tabs listens for.
const PING = 'mygarage:personal-prefs-saved'

/** Let every queued save that can go out do so, so "no PUT" means none was queued. */
async function drainQueue(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

afterEach(() => {
  vi.restoreAllMocks()
})

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  h.state = { theme: 'dark', authed: true, authMode: 'local', owner: '1' }
  h.put.mockImplementation(async (_path: string, payload: { theme: string }) => ({ data: { id: 1, theme: payload.theme } }))
})

describe('useThemePreference', () => {
  it('applies locally and persists to the account when authenticated', async () => {
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    await waitFor(() => expect(h.put).toHaveBeenCalled())
    expect(h.put.mock.calls).toStrictEqual([['/auth/me', { theme: 'light' }]])
    await waitFor(() => expect(h.applySaved).toHaveBeenCalledExactlyOnceWith({ id: 1, theme: 'light' }, 'theme'))
  })

  it('toggle flips the current theme and persists it', async () => {
    h.state.theme = 'dark'
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.toggleTheme())
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    await waitFor(() => expect(h.put.mock.calls).toStrictEqual([['/auth/me', { theme: 'light' }]]))
  })

  it('serializes rapid selections, including System, and applies only the latest reply', async () => {
    let finishFirst!: (reply: { data: { id: number; theme: string } }) => void
    h.put.mockImplementationOnce(() => new Promise<{ data: { id: number; theme: string } }>((resolve) => { finishFirst = resolve }))
    const { result } = renderHook(() => useThemePreference())
    act(() => {
      result.current.setTheme('light')
      result.current.setTheme('system')
    })
    expect(h.setTheme.mock.calls).toStrictEqual([['light'], ['system']])
    await waitFor(() => expect(h.put).toHaveBeenCalledTimes(1))
    finishFirst({ data: { id: 1, theme: 'light' } })
    await waitFor(() => expect(h.applySaved).toHaveBeenCalledExactlyOnceWith({ id: 1, theme: 'system' }, 'theme'))
    expect(h.put.mock.calls).toStrictEqual([
      ['/auth/me', { theme: 'light' }],
      ['/auth/me', { theme: 'system' }],
    ])
  })

  // The owner stays set in both, so only the guard under test stops the save.
  it('does NOT persist when unauthenticated (local-only path)', async () => {
    h.state.authed = false
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    await drainQueue()
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    expect(h.put).not.toHaveBeenCalled()
    expect(h.applySaved).not.toHaveBeenCalled()
    expect(localStorage.getItem(PING)).toBeNull()
  })

  it('does NOT persist when auth is disabled (authMode none)', async () => {
    h.state.authMode = 'none'
    h.state.owner = 'local'
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('dark'))
    await drainQueue()
    expect(h.setTheme.mock.calls).toStrictEqual([['dark']])
    expect(h.put).not.toHaveBeenCalled()
    expect(localStorage.getItem(PING)).toBeNull()
  })

  it('does NOT persist when the session ended after the last render', async () => {
    h.state.owner = null
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    await drainQueue()
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    expect(h.put).not.toHaveBeenCalled()
  })

  it.each([
    ['someone else signs in', '2'],
    ['the account signs out', null],
  ])('drops a queued save when %s behind a slow one', async (_when, nextOwner) => {
    let finishFirst!: (reply: { data: { id: number; theme: string } }) => void
    h.put.mockImplementationOnce(() => new Promise((resolve) => { finishFirst = resolve }))
    const { result } = renderHook(() => useThemePreference())
    act(() => {
      result.current.setTheme('light')
      result.current.setTheme('system')
    })
    await waitFor(() => expect(h.put).toHaveBeenCalledTimes(1))

    h.state.owner = nextOwner
    finishFirst({ data: { id: 1, theme: 'light' } })
    await drainQueue()

    expect(h.put.mock.calls).toStrictEqual([['/auth/me', { theme: 'light' }]])
    expect(h.applySaved).not.toHaveBeenCalled()
  })

  it('a save that lands pings the other tabs, a new value each time', async () => {
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    await drainQueue()
    const first = localStorage.getItem(PING)
    act(() => result.current.setTheme('system'))
    await drainQueue()

    expect(first).toMatch(/^\d+-[0-9a-z]+$/)
    expect(localStorage.getItem(PING)).toMatch(/^\d+-[0-9a-z]+$/)
    expect(localStorage.getItem(PING)).not.toBe(first)
  })

  it('a browser that refuses storage still takes the saved theme, just without the ping', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('The operation is insecure.', 'SecurityError')
    })
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    await drainQueue()
    expect(h.applySaved).toHaveBeenCalledExactlyOnceWith({ id: 1, theme: 'light' }, 'theme')
  })

  it('keeps the local apply when the account save fails', async () => {
    h.put.mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    await waitFor(() => expect(h.put).toHaveBeenCalled())
    await drainQueue()
    // Best-effort: the failure is swallowed, so applySaved is never reached
    // and the other tabs hear nothing.
    expect(h.applySaved).not.toHaveBeenCalled()
    expect(localStorage.getItem(PING)).toBeNull()
  })
})
