/**
 * Applies the authenticated user's saved theme preference to the ThemeContext.
 *
 * The server→client half of per-account theme persistence (the write half lives
 * in useThemePreference, which PUTs /auth/me and applies only the latest
 * saved theme from the reply). Precedence mirrors useAccentSync /
 * useLanguageSync: the DB preference wins over the localStorage seed
 * ThemeProvider starts from, and NULL ("never picked") leaves it untouched.
 *
 * Deliberately depends ONLY on `user.theme`, not on the current `theme`: it
 * re-applies when the DB value changes (login, refreshUser) and stays quiet
 * while the user toggles locally. Only the latest queued save publishes its
 * reply to the account, so earlier saves cannot restore an outdated choice.
 * Applying the same value twice is a no-op (setTheme is idempotent) and never
 * triggers a write (setTheme is local).
 *
 * A pick that's still being saved wins over the account's value: a reload
 * another tab asked for can carry an earlier pick, and it would stay if the
 * newer save then failed.
 *
 * With sign-in off there's no account to reload, so this follows the other
 * tabs' `theme` key instead.
 *
 * Mount under both ThemeProvider and AuthProvider (see App.tsx).
 */
import { useEffect } from 'react'
import { isThemePreference } from '../constants/theme'
import { useAuth } from '../contexts/AuthContext'
import { useTheme } from '../contexts/ThemeContext'
import { hasPendingThemePick } from '../utils/pendingThemePick'

export function useThemeSync(): void {
  const { user, authMode, currentOwner } = useAuth()
  const { setTheme, readStored } = useTheme()

  useEffect(() => {
    const dbTheme = user?.theme
    if (isThemePreference(dbTheme) && !hasPendingThemePick(currentOwner())) {
      setTheme(dbTheme)
    }
  }, [user?.theme, setTheme, currentOwner])

  useEffect(() => {
    if (authMode !== 'none') return
    const onStorage = (event: StorageEvent): void => {
      if (event.key === 'theme' && event.storageArea === localStorage) readStored()
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [authMode, readStored])
}
