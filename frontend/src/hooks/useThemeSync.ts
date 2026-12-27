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
 * Mount under both ThemeProvider and AuthProvider (see App.tsx).
 */
import { useEffect } from 'react'
import { isThemePreference } from '../constants/theme'
import { useAuth } from '../contexts/AuthContext'
import { useTheme } from '../contexts/ThemeContext'

export function useThemeSync(): void {
  const { user } = useAuth()
  const { setTheme } = useTheme()

  useEffect(() => {
    const dbTheme = user?.theme
    if (isThemePreference(dbTheme)) {
      setTheme(dbTheme)
    }
  }, [user?.theme, setTheme])
}
