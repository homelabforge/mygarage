/**
 * The newest theme pick whose account save hasn't finished, for this tab.
 *
 * useThemePreference marks it and useThemeSync reads it: a reload another tab
 * asked for can answer with an earlier pick's theme while a newer one is still
 * on its way, and the newer one has to stay on screen. Filed under the account
 * that made the pick, so it never holds back the next account's own theme.
 */
import type { AnalyticsCacheOwner } from './analyticsCache'

let newest: { owner: string } | null = null

/**
 * Mark a pick as waiting on its save.
 *
 * @param owner The account that made it.
 * @returns Call once the save has ended, either way. A newer pick's mark stays.
 */
export function markThemePickPending(owner: string): () => void {
  const pick = { owner }
  newest = pick
  return () => {
    if (newest === pick) newest = null
  }
}

/** Whether `owner` has a pick that's still being saved. */
export function hasPendingThemePick(owner: AnalyticsCacheOwner): boolean {
  return newest !== null && newest.owner === owner
}
