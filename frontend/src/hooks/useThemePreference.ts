/**
 * Theme setter that also persists the choice to the signed-in account
 * (PUT /auth/me { theme }) so it follows the user across devices — the write
 * half of per-account theme, mirroring the accent picker's selectAccent.
 *
 * The local apply + localStorage always happen (via ThemeContext.setTheme); the
 * account sync is best-effort and skipped when signed out or auth is disabled.
 * A failed save keeps the local apply — the theme still works on this device.
 *
 * Saves go out one at a time, each only while the account that made the pick is
 * still the one signed in. One that lands tells the browser's other open tabs,
 * the same way useSavePersonalPreference does.
 *
 * Must be used INSIDE AuthProvider (ThemeProvider itself sits outside it, so
 * ThemeContext stays auth-agnostic — the DB read lives in useThemeSync and the
 * DB write lives here). RightCluster uses this instead of the raw useTheme
 * setters.
 */
import { useCallback, useRef } from 'react'
import api from '../services/api'
import { useTheme } from '../contexts/ThemeContext'
import { useAuth } from '../contexts/AuthContext'

import { nextTheme, type ThemePreference } from '../constants/theme'
import type { components } from '../types/api.generated'
import { markThemePickPending } from '../utils/pendingThemePick'
import { announcePersonalPrefsSaved } from '../utils/personalPrefsPing'

type User = components['schemas']['UserResponse']

export function useThemePreference() {
  const { preference, setTheme } = useTheme()
  const { isAuthenticated, authMode, applySaved, currentOwner } = useAuth()

  const pendingSave = useRef(Promise.resolve())

  const persist = useCallback(
    (next: ThemePreference): void => {
      if (authMode === 'none' || !isAuthenticated) return
      // Read live: the session can end between this render and the click.
      const owner = currentOwner()
      if (owner === null) return
      const pickSettled = markThemePickPending(owner)
      // A quick cycle must not let an older request finish after the latest
      // selection or publish an intermediate preference. The PUT reply avoids a
      // separate reload that could land after another local selection.
      const save = pendingSave.current.then(async () => {
        try {
          // The PUT goes out under whoever is signed in when it's sent, so a
          // pick that waited out a sign-out or a switch would land on them.
          if (currentOwner() !== owner) return
          const { data } = await api.put<User>('/auth/me', { theme: next })
          announcePersonalPrefsSaved()
          if (pendingSave.current === save) applySaved(data, 'theme')
        } catch {
          // Local apply already happened; account sync is best-effort.
        } finally {
          pickSettled()
        }
      })
      pendingSave.current = save
    },
    [authMode, isAuthenticated, applySaved, currentOwner],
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
