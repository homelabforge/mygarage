/**
 * Theme setter that also persists the choice to the signed-in account
 * (PUT /auth/me { theme }) so it follows the user across devices — the write
 * half of per-account theme, mirroring the accent picker's selectAccent.
 *
 * The local apply + localStorage always happen (via ThemeContext.setTheme); the
 * account sync is best-effort and skipped when signed out or auth is disabled.
 * A failed save keeps the local apply — the theme still works on this device.
 *
 * Must be used INSIDE AuthProvider (ThemeProvider itself sits outside it, so
 * ThemeContext stays auth-agnostic — the DB read lives in useThemeSync and the
 * DB write lives here). Use this at every theme-toggle site (RightCluster,
 * Settings) instead of the raw useTheme setters.
 */
import { useCallback, useRef } from 'react'
import api from '../services/api'
import { useTheme } from '../contexts/ThemeContext'
import { useAuth } from '../contexts/AuthContext'

import { nextTheme, type ThemePreference } from '../constants/theme'

export function useThemePreference() {
  const { preference, setTheme } = useTheme()
  const { isAuthenticated, authMode, refreshUser } = useAuth()

  const pendingSave = useRef(Promise.resolve())

  const persist = useCallback(
    (next: ThemePreference): void => {
      if (authMode === 'none' || !isAuthenticated) return
      // A quick cycle must not let an older request finish after the latest
      // selection or refresh the account with an intermediate preference.
      const save = pendingSave.current.then(async () => {
        await api.put('/auth/me', { theme: next })
        if (pendingSave.current === save) await refreshUser()
      }).catch(() => {
        // Local apply already happened; account sync is best-effort.
      })
      pendingSave.current = save
    },
    [authMode, isAuthenticated, refreshUser],
  )

  const setThemePreference = useCallback(
    (next: ThemePreference): void => {
      setTheme(next)
      persist(next)
    },
    [setTheme, persist],
  )

  const toggleThemePreference = useCallback((): void => {
    setThemePreference(nextTheme(preference))
  }, [preference, setThemePreference])

  return { preference, setTheme: setThemePreference, toggleTheme: toggleThemePreference }
}
