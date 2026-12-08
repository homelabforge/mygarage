/**
 * "Quick Entry first on mobile" with sign-in off. There's no account to hold
 * it, so each browser keeps its own, off until someone turns it on. Storage
 * throws in a private window or with site data blocked, so every access is
 * guarded.
 */

const KEY = 'mygarage:quick-entry-first'

export function deviceQuickEntryFirst(): boolean {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return false
  }
}

/** False when the browser wouldn't keep it, so the toggle can say so. */
export function rememberDeviceQuickEntryFirst(enabled: boolean): boolean {
  try {
    localStorage.setItem(KEY, enabled ? '1' : '0')
    return true
  } catch {
    return false
  }
}

/**
 * The sessionStorage flag that says this session already went to Quick Entry,
 * so Dashboard works after. Per account, or this browser's with sign-in off.
 */
export function quickEntryRedirectKey(userId: number | null | undefined): string {
  return userId == null ? 'qe_redirected:device' : `qe_redirected:${userId}`
}

/** Sets that flag. A browser that won't keep it just doesn't remember the trip. */
export function markQuickEntryVisited(userId: number | null | undefined): void {
  try {
    sessionStorage.setItem(quickEntryRedirectKey(userId), '1')
  } catch {
    // Nothing to keep it in.
  }
}

/**
 * Whether this session already went to Quick Entry. Storage that can't be read
 * can't be written either, so it counts as yes: otherwise every trip back to
 * Dashboard would bounce the phone to Quick Entry again.
 */
export function visitedQuickEntry(userId: number | null | undefined): boolean {
  try {
    return sessionStorage.getItem(quickEntryRedirectKey(userId)) !== null
  } catch {
    return true
  }
}
