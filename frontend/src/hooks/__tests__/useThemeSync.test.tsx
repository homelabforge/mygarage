import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook } from '@testing-library/react'

const setTheme = vi.fn()
const readStored = vi.fn()
const currentOwner = () => '1'
let user: { theme?: string | null } | null = null
let authMode = 'local'

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user, authMode, currentOwner }) }))
vi.mock('../../contexts/ThemeContext', () => ({ useTheme: () => ({ setTheme, readStored }) }))

import { useThemeSync } from '../useThemeSync'

beforeEach(() => {
  vi.clearAllMocks()
  user = null
  authMode = 'local'
})

/** What a browser fires here when another tab writes `key`. */
function otherTab(key: string, newValue: string, storageArea: Storage = localStorage): void {
  window.dispatchEvent(new StorageEvent('storage', { key, newValue, storageArea }))
}

describe('useThemeSync', () => {
  it.each(['light', 'dark', 'system'])('applies the saved %s preference', (theme) => {
    user = { theme }
    renderHook(() => useThemeSync())
    expect(setTheme.mock.calls).toStrictEqual([[theme]])
  })

  it('leaves an unset (null) theme to the local seed', () => {
    user = { theme: null }
    renderHook(() => useThemeSync())
    expect(setTheme).not.toHaveBeenCalled()
  })

  it('ignores a theme outside the supported set', () => {
    user = { theme: 'solarized' }
    renderHook(() => useThemeSync())
    expect(setTheme).not.toHaveBeenCalled()
  })

  it('does nothing for an unauthenticated (null) user', () => {
    user = null
    renderHook(() => useThemeSync())
    expect(setTheme).not.toHaveBeenCalled()
  })

  it('re-applies only when the DB theme value changes', () => {
    user = { theme: 'dark' }
    const { rerender } = renderHook(() => useThemeSync())
    expect(setTheme.mock.calls).toStrictEqual([['dark']])
    // Same value → effect dep unchanged → no extra apply.
    rerender()
    expect(setTheme.mock.calls).toStrictEqual([['dark']])
    // New value → one more apply.
    user = { theme: 'light' }
    rerender()
    expect(setTheme.mock.calls).toStrictEqual([['dark'], ['light']])
  })

  it("with sign-in off, follows another tab's theme and stops on unmount", () => {
    authMode = 'none'
    const { unmount } = renderHook(() => useThemeSync())
    otherTab('theme', 'light')
    expect(readStored).toHaveBeenCalledTimes(1)
    // Its own key only, and only in localStorage.
    otherTab('accent', 'red')
    otherTab('theme', 'dark', sessionStorage)
    expect(readStored).toHaveBeenCalledTimes(1)
    // Never through setTheme, which would write the value back.
    expect(setTheme).not.toHaveBeenCalled()

    unmount()
    otherTab('theme', 'dark')
    expect(readStored).toHaveBeenCalledTimes(1)
  })

  it('with an account, leaves the theme key to the account reload', () => {
    user = { theme: 'dark' }
    renderHook(() => useThemeSync())
    otherTab('theme', 'light')
    expect(readStored).not.toHaveBeenCalled()
  })
})
