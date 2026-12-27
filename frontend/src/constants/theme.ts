export type Theme = 'light' | 'dark'
export type ThemePreference = Theme | 'system'

export const SYSTEM_THEME_QUERY = '(prefers-color-scheme: dark)'

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'light' || value === 'dark' || value === 'system'
}

const NEXT_THEME: Record<ThemePreference, ThemePreference> = {
  dark: 'light',
  light: 'system',
  system: 'dark',
}

export function nextTheme(preference: ThemePreference): ThemePreference {
  return NEXT_THEME[preference]
}
