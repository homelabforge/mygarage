/**
 * The localStorage key a signed-in preference save writes, so the browser's
 * other open tabs reload the account and show the change too. It only ever
 * holds the time and a random part, no account data. It lives here because
 * AuthContext listens for it and the saving hooks already import AuthContext.
 */
export const PERSONAL_PREFS_SAVED_KEY = 'mygarage:personal-prefs-saved'

// The time plus a random part, so no two saves write the same value, even from
// two tabs in one millisecond (the same value again fires no event).
// getRandomValues, because randomUUID only exists over HTTPS.
function pingValue(): string {
  const noise = crypto.getRandomValues(new Uint32Array(1))[0]
  return `${Date.now()}-${noise.toString(36)}`
}

/** Tell the browser's other open tabs that the account just took a preference. */
export function announcePersonalPrefsSaved(): void {
  try {
    localStorage.setItem(PERSONAL_PREFS_SAVED_KEY, pingValue())
  } catch {
    // Storage blocked: the other tabs catch up on their next reload.
  }
}
