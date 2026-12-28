"""UI theme constants — the selectable appearance preferences.

The single source of truth for backend-side theme validation. Mirrors the
frontend's ``ThemePreference`` union in ``src/constants/theme.ts``; keep the two in
sync when adding or removing a theme.
"""

SUPPORTED_THEMES: set[str] = {"light", "dark", "system"}

DEFAULT_THEME: str = "dark"
