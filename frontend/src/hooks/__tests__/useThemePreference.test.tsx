import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'

const h = vi.hoisted(() => ({
  setTheme: vi.fn(),
  applySaved: vi.fn(),
  put: vi.fn(),
  state: { theme: 'dark' as 'dark' | 'light' | 'system', authed: true, authMode: 'local' as string },
}))

vi.mock('../../contexts/ThemeContext', () => ({
  useTheme: () => ({ preference: h.state.theme, setTheme: h.setTheme }),
}))
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: h.state.authed,
    authMode: h.state.authMode,
    applySaved: h.applySaved,
  }),
}))
vi.mock('../../services/api', () => ({ default: { put: h.put } }))

import { useThemePreference } from '../useThemePreference'

beforeEach(() => {
  vi.clearAllMocks()
  h.state = { theme: 'dark', authed: true, authMode: 'local' }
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

  it('does NOT persist when unauthenticated (local-only path)', () => {
    h.state.authed = false
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    expect(h.put).not.toHaveBeenCalled()
    expect(h.applySaved).not.toHaveBeenCalled()
  })

  it('does NOT persist when auth is disabled (authMode none)', () => {
    h.state.authMode = 'none'
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('dark'))
    expect(h.setTheme).toHaveBeenCalledWith('dark')
    expect(h.put).not.toHaveBeenCalled()
  })

  it('keeps the local apply when the account save fails', async () => {
    h.put.mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useThemePreference())
    act(() => result.current.setTheme('light'))
    expect(h.setTheme.mock.calls).toStrictEqual([['light']])
    await waitFor(() => expect(h.put).toHaveBeenCalled())
    // Best-effort: the failure is swallowed, so applySaved is never reached.
    expect(h.applySaved).not.toHaveBeenCalled()
  })
})
